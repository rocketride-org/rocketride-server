# MIT License
#
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""
A node's credential: what its service declares, which keyring row it runs on, and the value it reads.

The format is the credentials add-on spec (``credentials-addon-spec.md``) on
the egress proxy plan §4, as Appendix M.3.3 settles it. A node that reaches an
outside service with a key says so in its ``services.json``, in a top-level
block beside ``properties``, which references a shared credential type
(``nodes/src/nodes/core/services.credentials.json``)::

    "credentials": {
        "type": "qdrant",
        "scopes": ["read", {"field": "collection"},
                   {"field": "access", "map": {"readonly": ["calendar_readonly"], "write": ["calendar"]}}]
    }

or declares a type only that node uses: the same block with the type's own
members (``label``, ``properties``, ``origin``, ``auth`` ...) beside
``type`` and ``scopes``. The engine is the one parser of a type; this module
reads only the block's ``type``, which must be one the egress proxy serves
(``ai.egress.credential_types``), and ``scopes``: fixed names, field values
(a collection) and field maps (the names listed for an enum field's current
value). Fixed names and map values are short names and travel in the label;
a field value (a target) never does, it is kept on the control, where the
proxy reads it for the type's rules. :func:`credential_decl` is the one place
that reads the block and enforces the spec's loader rules for scopes (§2).

Every name and target a node needs must be among its connection's scopes (a
type with no scopes allows none): a node whose needs are not is one entry of
the run's refusal, ``needs additional access``, naming what is missing and the
connection, so a client can offer to allow it.

The ``.pipe`` names no credential. A person picks a keyring row per node,
kept by the keyring as ``(person, pipeline, node id)``. :func:`select_account`
is the one function that decides which row a control's node runs on, and
:func:`resolve_credentials` resolves every such node when a spec is put on a
control: its row, its scopes and the value its config carries under the
reserved key ``credential``, kept together as one :class:`NodeCredential`
per node (``TaskControl.credentials``). Nodes no row can be chosen for are
refused together, in one ``TASK_AUTH_REQUIRED``.

The keyring is synchronous and may block, so every call to it runs on a
worker thread; service definitions and schemas are read on the server's loop,
where a call's custom services are in scope.
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable, Dict, Iterable, List, Mapping, Optional, Set, Tuple, Union

from rocketlib.config import CREDENTIAL_KEY, _enum_values, _index_schema, _param_paths

from ai.common import node_config
from ai.egress.credential_types import CredentialType, CredentialTypes, allowed_scopes, credential_types
from ai.egress.keyring import AccountRef, KeyringBackend, keyring_backend

from .pipeline import resolve_pipeline_env
from .types import TaskError

if TYPE_CHECKING:
    from .task_control import TaskControl

#: The ``services.json`` top-level block a node declares its credential in.
CREDENTIALS_BLOCK = 'credentials'

#: A credential type, a fixed scope name and a map's scope name: short names,
#: the label's scope rule (``ai.egress.label``), since they travel in it.
SHORT_NAME = re.compile(r'[a-z0-9_]{1,64}')

#: Why a node cannot run, as a refusal's ``missing`` entry says it.
REASON_NOT_PICKED = 'no credential picked'
REASON_PICK_UNUSABLE = 'picked credential no longer usable'
REASON_NONE = 'no credential of this type'
REASON_NO_KEYRING = 'no keyring on this server'
REASON_NEEDS_ACCESS = 'needs additional access'

#: ``(control_id, node_id, credential type, label scopes) -> the node's
#: resolved value``: the server's egress service computes it (``credential_value``).
CredentialValue = Callable[[str, str, str, Tuple[str, ...]], Dict[str, Any]]


# ==== The declaration ===========================================================


def _map_key(value: Any) -> str:
    """
    The key a scope map lists one value of its field under.

    A boolean is its JSON text (``"true"``, ``"false"``), so the key matches
    both a literal ``true`` in the config and the text a whole
    ``${ROCKETRIDE_*}`` placeholder expands to; any other value is its text.
    """
    if isinstance(value, bool):
        return 'true' if value else 'false'
    return str(value)


@dataclass(frozen=True)
class ScopeField:
    """
    Scopes read from one of the node's config fields: its value, a collection's name (``{"field": "collection"}``).

    Attributes:
        field: The field's short name, as ``self.config`` reads it.
    """

    field: str


@dataclass(frozen=True)
class ScopeMap:
    """
    Scopes listed for an enum field's current value (``{"field": "access", "map": {...}}``).

    Attributes:
        field: The field's short name, as ``self.config`` reads it.
        map: Each value of the field (its :func:`_map_key`) to its catalog short names.
    """

    field: str
    map: Tuple[Tuple[str, Tuple[str, ...]], ...]

    def names_for(self, value: Any) -> Optional[Tuple[str, ...]]:
        """The names listed for one value of the field, or None when the map lists none."""
        return dict(self.map).get(_map_key(value))


Scope = Union[str, ScopeField, ScopeMap]


@dataclass(frozen=True)
class CredentialDecl:
    """
    What a node's service says of its credential: the type it references or declares, and what it asks of it.

    Attributes:
        type: The credential type: one the egress proxy serves.
        scopes: Fixed names, field values and field maps, in declaration order.
    """

    type: str
    scopes: Tuple[Scope, ...] = ()


def _short_name(value: Any, what: str) -> str:
    """
    Check one name that travels in a label.

    Raises:
        ValueError: It is not 1 to 64 lowercase letters, digits or "_".
    """
    if not isinstance(value, str) or not SHORT_NAME.fullmatch(value):
        raise ValueError(f'{what} is 1 to 64 lowercase letters, digits or "_", not {value!r}')
    return value


def _check_field(field: str, schema: Mapping[str, Any], *, needs_enum: Optional[Iterable[str]] = None) -> None:
    """
    Check a field a scope names against the node's resolved schema (spec §2 rules 1 and 4).

    Args:
        field: The field's short name.
        schema: The node's engine-resolved schema.
        needs_enum: For a field map, the values it lists: the field must be an
            enum whose every value is among them.

    Raises:
        ValueError: The node has no such field, the field or a selector
            above it is a parameter, or a map does not cover the field's enum.
    """
    # Step 1: a leaf of the node of that short name, in any branch
    index = _index_schema(dict(schema))
    leaves = [leaf for leaf in index.leaves.values() if leaf.name == field]
    if not leaves:
        raise ValueError(f'a scope names "{field}", which is no field of the node')

    # Step 2: a scope cannot change per call, so its field is no parameter (D3)
    params = _param_paths(schema.get('params'))
    if any(leaf.path in params for leaf in leaves):
        raise ValueError(f'a scope names "{field}", which is a parameter: a scope field must be configuration')

    # Step 3: nor is any selector above it: a per-call branch would switch
    # which leaf of that name the call reads (a.collection or b.collection)
    # while the control keeps the scope it read from the stored branch
    for leaf in leaves:
        seen: Set[str] = set()
        owner = index.branch_of(leaf.path)
        while owner is not None and owner[0].path not in seen:
            selector = owner[0]
            if selector.path in params:
                raise ValueError(
                    f'a scope names "{field}", which lies under "{selector.path}", a parameter: '
                    'a scope field and every selector above it must be configuration'
                )
            seen.add(selector.path)
            owner = index.branch_of(selector.path)

    # Step 4: a map covers every value of the field's enum
    if needs_enum is not None:
        listed = set(needs_enum)
        for leaf in leaves:
            values = _enum_values(leaf.descriptor.get('enum'))
            if values is None:
                raise ValueError(f'a scope maps "{field}", which is not an enum')
            uncovered = sorted(_map_key(value) for value in values if _map_key(value) not in listed)
            if uncovered:
                raise ValueError(f'the scope map of "{field}" lists nothing for {", ".join(uncovered)}')


def credential_decl(
    service: Optional[Mapping[str, Any]],
    schema: Optional[Mapping[str, Any]] = None,
    types: Optional[CredentialTypes] = None,
) -> Optional[CredentialDecl]:
    """
    Read a service definition's ``credentials`` block, enforcing the spec's loader rules for scopes (§2).

    The block references a shared type (``{type, scopes?}``) or declares one
    of the node's own (the type's members beside ``type`` and ``scopes``).
    The engine reads the type's members and refuses a block that breaks its
    rules; here only ``type`` and ``scopes`` are read: the one place that
    knows the scopes' shape.

    Args:
        service: The service definition as authored (``getServiceDefinition``), or None.
        schema: The node's engine-resolved schema (``node_config.node_schema``),
            for the rules about the node's own fields; None skips them.
        types: The credential types the type must be one of; the engine's when None.

    Returns:
        The declaration, or None when the service declares no credential.

    Raises:
        ValueError: The block breaks a rule: not one object (a node has at
            most one credential), a type the egress proxy does not serve
            (with the reason, for a declared type it cannot), a name that
            cannot travel in a label, or a scope field that is missing, a
            parameter or under a selector that is one, or a map that does
            not cover its enum.
    """
    # Step 1: no block, no credential; one block, an object (two credentials is open item O3)
    block = (service or {}).get(CREDENTIALS_BLOCK)
    if block is None:
        return None
    if not isinstance(block, Mapping):
        raise ValueError(f'"{CREDENTIALS_BLOCK}" is one object (a node has at most one credential)')

    # Step 2: the type, which the egress proxy must serve. TODO: check each
    # fixed name and map value is a scope that type knows, once the types
    # list their scopes (spec §2 rule 3)
    kind = _short_name(block.get('type'), f'"{CREDENTIALS_BLOCK}.type"')
    table = types if types is not None else credential_types()
    if kind not in table:
        refusal = table.refusal(kind)
        if refusal is not None:
            raise ValueError(f'"{CREDENTIALS_BLOCK}.type" is {kind!r}, which the egress proxy cannot serve: {refusal}')
        raise ValueError(f'"{CREDENTIALS_BLOCK}.type" is {kind!r}, which is no credential type the egress proxy knows')

    # Step 3: the scopes, each a fixed name, a field value or a field map.
    # Omitted is none; present, a list: a string would iterate as its
    # letters, and a number would fail outside the loader's own refusal
    declared = block.get('scopes', [])
    if not isinstance(declared, list):
        raise ValueError(f'"{CREDENTIALS_BLOCK}.scopes" is a list of scopes')
    scopes: List[Scope] = []
    for scope in declared:
        if isinstance(scope, str):
            scopes.append(_short_name(scope, 'A fixed scope name'))
            continue
        if not isinstance(scope, Mapping) or not isinstance(scope.get('field'), str) or not scope['field']:
            raise ValueError(f'A "{CREDENTIALS_BLOCK}.scopes" entry is a name or names a "field", not {scope!r}')
        field = scope['field']
        if 'map' not in scope:
            if schema is not None:
                _check_field(field, schema)
            scopes.append(ScopeField(field))
            continue
        listed = scope['map']
        if not isinstance(listed, Mapping) or not listed:
            raise ValueError(f'The scope map of "{field}" is an object of value -> names')
        pairs = []
        for value, names in listed.items():
            if not isinstance(names, list):
                raise ValueError(f'The scope map of "{field}" lists names for {value!r} as a list')
            pairs.append((str(value), tuple(_short_name(name, f'A scope name of "{field}"') for name in names)))
        if schema is not None:
            _check_field(field, schema, needs_enum=[value for value, _ in pairs])
        scopes.append(ScopeMap(field, tuple(pairs)))
    return CredentialDecl(kind, tuple(scopes))


def service_credential(provider: str) -> Optional[CredentialDecl]:
    """
    What one node's service declares of its credential, read on the server's loop.

    Args:
        provider: The component's provider.

    Returns:
        The declaration, or None when the service declares none or is unknown
        (an unknown service is refused by the config check, not here).

    Raises:
        ValueError: The service's block breaks a loader rule.
    """
    # Imported here: tests and a custom-services scope replace these, and the
    # node store is loaded only in a process that started it
    from rocketlib import getServiceDefinition

    from . import node_store

    service = getServiceDefinition(provider) or node_store.served(provider)
    if not service or CREDENTIALS_BLOCK not in service:
        return None
    return credential_decl(service, node_config.node_schema(provider))


# ==== The scopes ================================================================


@dataclass(frozen=True)
class NodeScopes:
    """
    One node's scopes, resolved from its config.

    Attributes:
        names: Short names (fixed names and map values): they travel in the
            label, and the node's credential value carries them.
        targets: Names read from the node's config (a collection): never in
            the label; kept on the control, where the egress proxy reads them
            for the type's rules (``$scopes``).
    """

    names: Tuple[str, ...] = ()
    targets: Tuple[str, ...] = ()


def node_scopes(decl: CredentialDecl, values: Mapping[str, Any], node_id: str) -> NodeScopes:
    """
    A node's scopes: names in declaration order, targets in declaration order, each without repeats.

    Args:
        decl: The node's declaration.
        values: The node's resolved config, its env filled in.
        node_id: The node's id, for the refusal.

    Returns:
        The scopes.

    Raises:
        TaskError: TASK_INVALID_ARGUMENT for a scope field the node's config
            does not hold or holds empty, a target that is not text, or a
            mapped field's value the map lists nothing for.
    """
    names: List[str] = []
    targets: List[str] = []

    def refuse(message: str) -> TaskError:
        return TaskError(TaskError.INVALID_ARGUMENT, f'Node "{node_id}": {message}', field=node_id)

    for scope in decl.scopes:
        # Step 1: a fixed name is itself
        if isinstance(scope, str):
            found, into = [scope], names
        else:
            # Step 2: a field's value, which the node's config must hold
            value = values.get(scope.field)
            if value in (None, '', [], ()):
                raise refuse(f"{scope.field} is empty, and the node's credential scope is read from it")
            if isinstance(scope, ScopeMap):
                listed = scope.names_for(value)
                # The field, never its value: an env expansion may fill it
                # with a value the caller may run with but not read
                if listed is None:
                    raise refuse(f'{scope.field} holds a value for which the node declares no credential scope')
                found, into = list(listed), names
            else:
                found = list(value) if isinstance(value, (list, tuple)) else [value]
                if not all(isinstance(name, str) and name for name in found):
                    raise refuse(f'{scope.field} holds a value that is not a name')
                into = targets
        for name in found:
            if name not in into:
                into.append(name)
    return NodeScopes(tuple(names), tuple(targets))


# ==== The pick ==================================================================


class CredentialMissing(Exception):
    """
    One node a run cannot start: one entry of its ``TASK_AUTH_REQUIRED``.

    Attributes:
        entry: ``{node, type, reason}``, as the refusal's ``missing`` lists
            it; for ``needs additional access``, also ``scopes`` (the names
            and targets its connection does not allow) and ``credentialId``
            (the connection, which ``rrext_credentials`` ``update`` takes).
    """

    def __init__(
        self,
        node_id: str,
        kind: str,
        reason: str,
        *,
        scopes: Optional[Iterable[str]] = None,
        credential_id: Optional[str] = None,
    ) -> None:
        """
        Args:
            node_id: The node's id.
            kind: The credential type.
            reason: Why, one of the ``REASON_*`` texts.
            scopes: For ``needs additional access``, what the connection does not allow.
            credential_id: For ``needs additional access``, the connection's id.
        """
        super().__init__(f'{node_id}: {reason}')
        self.entry: Dict[str, Any] = {'node': node_id, 'type': kind, 'reason': reason}
        if scopes is not None:
            self.entry['scopes'] = list(scopes)
        if credential_id is not None:
            self.entry['credentialId'] = credential_id


def needs_beyond(ctype: CredentialType, allowed: Iterable[str], scopes: NodeScopes) -> List[str]:
    """
    What a node needs that its connection does not allow: names first, then targets, each once.

    The egress proxy grants the same intersection at each request
    (``task_identity.granted_scopes``); this is the run's start saying so first.

    Args:
        ctype: The connection's type; a connection of one with no scopes allows nothing.
        allowed: The connection's scopes.
        scopes: The node's resolved scopes.

    Returns:
        The names and targets beyond the connection, in the node's order.
    """
    allows = allowed_scopes(ctype, allowed)
    beyond: List[str] = []
    for need in (*scopes.names, *scopes.targets):
        if need not in allows and need not in beyond:
            beyond.append(need)
    return beyond


def dev_pipeline_key(project_id: Optional[str]) -> str:
    """
    The key a person's picks for a dev pipeline are kept under: :func:`pipeline_key`'s dev form.

    One function for both ends: a control's run reads its picks under it,
    and the picker's subcommands (``rrext_credentials`` ``state`` and ``pick``)
    keep them under it, so a pick made in the editor is the one the run uses.

    Args:
        project_id: The pipeline's project id.

    Returns:
        ``dev:<project id>``.
    """
    return f'dev:{project_id}'


def pipeline_key(control: 'TaskControl') -> str:
    """
    The pipeline a person's picks are kept under: the one rule.

    - A standalone registered or published pipe: its registry name,
      ``<developerId>.<pipeId>``, the same on every rung and every version.
      A control knows its pipe is one when it runs a publication
      (``run_kind`` ``deploy``: it resolved through a deployment).
    - An app's pipe: ``app:<developerId>.<appSlug>/<pipe project_id>``,
      since an app's pipes have no registry name of their own and node ids
      repeat across them. Nothing on a control says yet that its pipe runs
      inside an app (an app's ``.use`` arrives as a plain run of the
      pipeline), so such a pipe falls to the dev form below until one does.
    - A dev pipeline: ``dev:<project id>/<pipeline source path>``. No source
      path reaches a control (a client sends the parsed pipeline, not where
      it came from), so the form is ``dev:<project id>`` until one does.

    The display name is never part of a key, so a rename keeps every pick.

    Args:
        control: The control.

    Returns:
        The key.
    """
    if control.run_kind == 'deploy':
        return f'{control.developer_id}.{control.project_id}'
    return dev_pipeline_key(control.project_id)


def _siblings(control: 'TaskControl', node_id: str, kind: str) -> List[str]:
    """The other nodes of the control's pipeline whose credential is of one type, in pipeline order."""
    found = []
    for component in (control.pipeline or {}).get('components', []) or []:
        other = str(component.get('id') or '')
        if other and other != node_id:
            decl = service_credential(str(component.get('provider') or ''))
            if decl is not None and decl.type == kind:
                found.append(other)
    return found


#: How many times one node's row is chosen again when the keyring changed
#: under an automatic choice, before the person is asked to pick.
_SELECT_ROUNDS = 3


class _Reselect(Exception):
    """The keyring changed under an automatic choice (its row deleted, another pick kept): choose again on what it holds now."""


async def _keep(backend: KeyringBackend, control: 'TaskControl', node_id: str, ref: AccountRef) -> None:
    """
    Keep an automatic choice as the person's pick, so the next run asks nothing; a run with no person keeps none.

    The keyring protocol has no insert-if-absent, so the pick is read again
    after the write, and the node runs on the pick kept then: one another
    session kept since is the person's, used on a fresh read (rule 1) and
    never undone here. TODO: a pick kept between the selection's read and
    this write is still replaced; a conditional ``set_pick`` in the
    protocol (``keyring.py``) closes that window.

    Args:
        backend: The keyring.
        control: The control, its caller set.
        node_id: The node's id.
        ref: The row chosen for it.

    Raises:
        _Reselect: The row is gone (deleted since ``usable`` listed it), or
            the pick kept now is not this row.
    """
    if not control.userId:
        return
    where = {
        'org_id': control.orgId,
        'user_id': control.userId,
        'pipeline_key': pipeline_key(control),
        'node_id': node_id,
    }

    # Step 1: keep it. A row deleted since usable() listed it is the
    # protocol's KeyError (no such row): choose again, so the node gets
    # another row or joins the run's refusal. A storage failure is no
    # KeyError: it propagates, never counted as a missing credential
    try:
        await asyncio.to_thread(backend.set_pick, row_id=ref.row_id, **where)
    except KeyError:
        raise _Reselect() from None

    # Step 2: the node runs on the pick kept now, which another session may
    # have written since this one
    if await asyncio.to_thread(backend.pick, **where) != ref.row_id:
        raise _Reselect()


async def select_account(control: 'TaskControl', node_id: str, decl: CredentialDecl) -> AccountRef:
    """
    The keyring row one node of a control runs on: the one function that decides it.

    The person is the control's user: the caller, or the publisher of an
    unattended ``@me`` run. The rows open to them are their own, their home
    team's (a run with no caller: the publication's team) and the org's, of
    the node's credential type. In order (spec §4):

    1. the row the person picked for this node, which must still be open to
       them: a pick that is not is never replaced behind their back, and the
       node is one entry of the run's refusal;
    2. else the only row open to them, picked and kept for them, so a second
       row added later does not undo a pipeline that ran;
    3. else the row they picked for another node of this pipeline with a
       credential of the same type, while it is open to them, picked and
       kept for this node too;
    4. else none: the node is one entry of the run's refusal.

    Only a row open to the person is ever kept as their pick. A run with no
    person has no picks: only the second rule applies, and nothing is kept.
    An automatic choice (rules 2 and 3) never stands over a pick kept since:
    when its row is deleted before it is kept, or the pick read back after
    keeping it is another (``_keep``), the rules run again on what the
    keyring holds then.

    Args:
        control: The control, its caller and pipeline set.
        node_id: The node's id.
        decl: The node's declaration.

    Returns:
        The row.

    Raises:
        CredentialMissing: No row can be chosen, a server with no keyring included.
    """
    backend = keyring_backend()
    if backend is None:
        raise CredentialMissing(node_id, decl.type, REASON_NO_KEYRING)
    for _ in range(_SELECT_ROUNDS):
        try:
            return await _choose(backend, control, node_id, decl)
        except _Reselect:
            continue
    # The keyring changed under every automatic choice: the person picks
    raise CredentialMissing(node_id, decl.type, REASON_NOT_PICKED)


async def _usable_by_id(backend: KeyringBackend, control: 'TaskControl', kind: str) -> Dict[str, AccountRef]:
    """
    The rows of one type open to the control's person (their own, their home team's, the org's), read off the loop.

    Args:
        backend: The keyring.
        control: The control, its caller set.
        kind: The credential type; a row of another type is left out.

    Returns:
        The rows by id, in the keyring's order.
    """
    usable = await asyncio.to_thread(
        backend.usable,
        org_id=control.orgId,
        user_id=control.userId or None,
        team_id=control.env_team or None,
        provider=kind,
    )
    return {ref.row_id: ref for ref in usable if ref.provider == kind}


async def _choose(backend: KeyringBackend, control: 'TaskControl', node_id: str, decl: CredentialDecl) -> AccountRef:
    """
    One round of :func:`select_account`'s rules, on the keyring as it reads now.

    Args:
        backend: The keyring.
        control: The control, its caller and pipeline set.
        node_id: The node's id.
        decl: The node's declaration.

    Returns:
        The row.

    Raises:
        CredentialMissing: No row can be chosen.
        _Reselect: The keyring changed under an automatic choice.
    """
    # Step 1: the rows open to the person, of this type
    user_id = control.userId or None
    by_id = await _usable_by_id(backend, control, decl.type)
    key = pipeline_key(control)

    # Step 2: the person's own pick for this node; one no longer open to them
    # is theirs to change, never replaced here. A pick of a row the list
    # above lacks may be newer than the list (another session added the row
    # and picked it since), so the rows are read again before it is refused
    if user_id:
        picked = await asyncio.to_thread(
            backend.pick, org_id=control.orgId, user_id=user_id, pipeline_key=key, node_id=node_id
        )
        if picked is not None:
            if picked not in by_id:
                by_id = await _usable_by_id(backend, control, decl.type)
            if picked in by_id:
                return by_id[picked]
            raise CredentialMissing(node_id, decl.type, REASON_PICK_UNUSABLE)
    if not by_id:
        raise CredentialMissing(node_id, decl.type, REASON_NONE)

    # Step 3: the only row there is
    if len(by_id) == 1:
        ref = next(iter(by_id.values()))
        await _keep(backend, control, node_id, ref)
        return ref

    # Step 4: the pick of another node of this pipeline with the same type
    if user_id:
        for sibling in _siblings(control, node_id, decl.type):
            picked = await asyncio.to_thread(
                backend.pick, org_id=control.orgId, user_id=user_id, pipeline_key=key, node_id=sibling
            )
            if picked in by_id:
                await _keep(backend, control, node_id, by_id[picked])
                return by_id[picked]

    # Step 5: several rows and nothing to choose by
    raise CredentialMissing(node_id, decl.type, REASON_NOT_PICKED)


# ==== The control's credentials =================================================


@dataclass(frozen=True)
class NodeCredential:
    """
    One credentialed node's resolution, kept on its control as one unit (``TaskControl.credentials``).

    The egress proxy reads it from its own thread. The row, its scopes and
    the value are one record, replaced whole with the map that holds it, so a
    reader never pairs one spec's row with another spec's scopes.

    Attributes:
        account: The keyring row the node runs on.
        scopes: The node's scopes: the names its label carries, the targets
            kept for the approval.
        value: What the node's config carries under the reserved key
            ``credential``; never changed in place (a copy that names
            another control is a new record).
    """

    account: AccountRef
    scopes: NodeScopes
    # Not hashed: a dict is not hashable, and the row and scopes already tell two apart
    value: Dict[str, Any] = field(hash=False)


async def resolve_credentials(control: 'TaskControl', value_of: Optional[CredentialValue]) -> None:
    """
    Resolve every node with a credential: its keyring row, its scopes and the value its config carries (spec §5).

    Sets ``control.credentials`` (``{node id: NodeCredential}``) to a new
    dict in one assignment, so a reader on another thread (the egress proxy)
    never sees it half built nor one node's row beside another spec's
    scopes. Every node no row can be chosen for, and every node whose needs
    its connection does not allow, is named in one refusal.

    Args:
        control: The control, its env, config and caller set.
        value_of: Computes a node's resolved value (the egress service's
            ``credential_value``), or None when no egress proxy runs.

    Raises:
        TaskError: TASK_INVALID_ARGUMENT for a pipeline that writes the
            reserved ``credential`` key, or a scope its node's config cannot
            give; TASK_AUTH_REQUIRED (``missing``: ``{node, type, reason}``
            per node, with ``scopes`` and ``credentialId`` for one that needs
            additional access) for the nodes that cannot run.
        ValueError: A ``credentials`` block that breaks a loader rule, no
            egress proxy to reach, or a node id or type the proxy cannot serve.
    """
    credentials: Dict[str, NodeCredential] = {}
    missing: List[Dict[str, Any]] = []
    types = credential_types()
    components = control.index_map.order((control.pipeline or {}).get('components', []) or [])
    for component, stored in zip(components, control.config):
        node_id = str(component.get('id') or '')
        provider = str(component.get('provider') or '')
        stored = stored if isinstance(stored, dict) else {}

        # Step 1: the key is the server's alone; a pipeline that writes it is refused
        if CREDENTIAL_KEY in stored:
            raise TaskError(
                TaskError.INVALID_ARGUMENT,
                f'Node "{node_id}" sets "{CREDENTIAL_KEY}" in its config: that key is the server\'s',
                field=node_id,
            )

        # Step 2: only a node whose service declares a credential has one
        try:
            decl = service_credential(provider)
        except ValueError as exc:
            raise ValueError(f'The services.json of {provider} declares its credential wrongly: {exc}') from None
        if decl is None:
            continue

        # Step 3: its scopes, from its resolved config with the control's env
        # filled in, as the node reads it
        resolved = node_config.resolve_node_config(provider, stored).to_dict()
        filled = resolve_pipeline_env({'config': resolved}, control.env)['config']
        scopes = node_scopes(decl, filled, node_id)

        # Step 4: the value it will carry, computed before any row is chosen,
        # so a node the proxy cannot serve keeps no pick behind
        if value_of is None:
            raise ValueError(f'Node "{node_id}" needs a {decl.type} credential, and this server runs no egress proxy')
        try:
            value = value_of(control.control_id, node_id, decl.type, scopes.names)
        except ValueError as exc:
            raise ValueError(f'Node "{node_id}" cannot use a credential: {exc}') from None

        # Step 5: the row the person runs it on, kept with its scopes and
        # value as one record; a node with none joins the refusal
        try:
            account = await select_account(control, node_id, decl)
        except CredentialMissing as exc:
            missing.append(exc.entry)
            continue

        # Step 6: every name and target it needs within what that connection
        # allows (the proxy grants no more at a request); a node that needs
        # more joins the refusal with what is missing, so a client can offer
        # to allow it
        ctype = types.get(decl.type)
        if ctype is None:
            raise ValueError(f'Node "{node_id}" needs a {decl.type} credential, which the egress proxy does not serve')
        beyond = needs_beyond(ctype, account.scopes, scopes)
        if beyond:
            missing.append(
                CredentialMissing(
                    node_id, decl.type, REASON_NEEDS_ACCESS, scopes=beyond, credential_id=account.row_id
                ).entry
            )
            continue
        credentials[node_id] = NodeCredential(account, scopes, value)

    # Step 7: one refusal naming every node that cannot run, so a client asks for them together
    if missing:
        nodes = ', '.join(f'"{entry["node"]}" ({entry["type"]}: {entry["reason"]})' for entry in missing)
        raise TaskError(TaskError.AUTH_REQUIRED, f'The pipeline needs a credential for {nodes}', missing=missing)

    # Step 8: every node's record at once, as a new dict.
    # TODO(E7): check each node's scopes also lie within the caller's
    # approval for that node (spec §6 run rule 2)
    control.credentials = credentials
