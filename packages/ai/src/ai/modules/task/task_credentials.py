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

The ``.pipe`` names no credential, and a node's config binds none. Each
LEVEL (a person, a team, the org) chooses, per node of a pipeline, one of its
OWN keyring rows, kept by the keyring as ``(level, pipeline, node id)``. A
run resolves a node for its person by the ladder: their own choice, else
their home team's, else the org's. :func:`select_account` is the one function
that walks it, and :func:`resolve_credentials` resolves every such node when
a spec is put on a control: its row, its scopes and the value its config
carries under the reserved key ``credential``, kept together as one
:class:`NodeCredential` per node (``TaskControl.credentials``). Nodes no
level chose a row for are refused together, in one ``TASK_AUTH_REQUIRED``.

What each credentialed node needs (its type and scopes) is recorded in the
keyring as the pipeline's REQUIREMENTS (:func:`record_requirements`): when a
control's credentials are resolved, a run that is then refused included, and
when a dev pipeline is validated (``rrext_validate``). ``rrext_credentials``
``agents`` lists them, so a person can choose before a run or after one failed.
A dev pipeline's are recorded for the person who validated or ran it
(``recorded_by``) and listed to them alone; a published pipeline's are the
org's.

The keyring is synchronous and may block, so every call to it runs on a
worker thread; service definitions and schemas are read on the server's loop,
where a call's custom services are in scope.
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable, Dict, Iterable, List, Mapping, Optional, Set, Tuple, Union

from rocketlib import warning
from rocketlib.config import CREDENTIAL_KEY, _enum_values, _index_schema, _param_paths

from ai.common import node_config
from ai.egress.credential_types import CredentialType, CredentialTypes, allowed_scopes, credential_types
from ai.egress.keyring import AccountRef, keyring_backend

from .pipeline import PLACEHOLDER, resolve_pipeline_env
from .types import TaskError

if TYPE_CHECKING:
    from .task_control import TaskControl

#: The ``services.json`` top-level block a node declares its credential in.
CREDENTIALS_BLOCK = 'credentials'

#: A credential type, a fixed scope name and a map's scope name: short names,
#: the label's scope rule (``ai.egress.label``), since they travel in it.
SHORT_NAME = re.compile(r'[a-z0-9_]{1,64}')

#: What a dev pipeline's key starts with (:func:`dev_pipeline_key`): one
#: person's unpublished work, whose requirements are recorded for them.
DEV_KEY_PREFIX = 'dev:'

#: Why a node cannot run, as a refusal's ``missing`` entry says it.
REASON_NOT_CHOSEN = 'no connection chosen'
REASON_CHOICE_UNUSABLE = 'chosen connection no longer usable'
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


def _unresolved(value: Any) -> bool:
    """
    Whether a field's value still holds a ``${NAME}`` reference once the env was filled in: a variable no layer sets.

    :func:`~.pipeline.resolve_pipeline_env` keeps such a reference as
    written; it is found with the resolver's own pattern
    (:data:`~.pipeline.PLACEHOLDER`), in the value or any text of a list.
    """
    found = value if isinstance(value, (list, tuple)) else [value]
    return any(isinstance(item, str) and PLACEHOLDER.search(item) for item in found)


def node_scopes(
    decl: CredentialDecl, values: Mapping[str, Any], node_id: str, *, skip_unresolved: bool = False
) -> NodeScopes:
    """
    A node's scopes: names in declaration order, targets in declaration order, each without repeats.

    A scope field that reads an environment variable no layer sets (its
    value still holds the ``${NAME}`` reference) gives no scope: the
    reference is not a collection to allow. A run refuses the node as a
    configuration error naming the field; a validation leaves that scope out
    and keeps the ones it can read. A reference that resolved is its value.

    Args:
        decl: The node's declaration.
        values: The node's resolved config, its env filled in.
        node_id: The node's id, for the refusal.
        skip_unresolved: Leave out a scope whose field holds an unresolved
            reference instead of refusing the node: a validation's
            requirements, read from a pipeline being edited.

    Returns:
        The scopes.

    Raises:
        TaskError: TASK_INVALID_ARGUMENT for a scope field the node's config
            does not hold or holds empty, one that reads an environment
            variable that is not set (unless ``skip_unresolved``), a target
            that is not text, or a mapped field's value the map lists
            nothing for.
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

            # Step 3: a reference the env did not fill names no scope. The
            # field, never the reference: what surrounds it may be a value
            # another variable filled, which the caller may run with but not read
            if _unresolved(value):
                if skip_unresolved:
                    continue
                raise refuse(
                    f'{scope.field} reads an environment variable that is not set, '
                    "and the node's credential scope is read from it: set the variable"
                )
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


# ==== The choice ================================================================


class CredentialMissing(Exception):
    """
    One node a run cannot start: one entry of its ``TASK_AUTH_REQUIRED``.

    Attributes:
        entry: ``{node, type, reason}``, as the refusal's ``missing`` lists
            it; for ``needs additional access``, also ``scopes`` (the names
            and targets its connection does not allow) and ``credentialId``
            (the connection, which ``rrext_credentials`` ``allow`` takes).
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
    The key a dev pipeline's choices and requirements are kept under: :func:`pipeline_key`'s dev form.

    One function for both ends: a control's run reads its choices under it,
    and ``rrext_validate`` records the pipeline's requirements under it, so
    the agent ``rrext_credentials`` ``agents`` lists is the one the run reads.

    Args:
        project_id: The pipeline's project id.

    Returns:
        ``dev:<project id>``.
    """
    return f'{DEV_KEY_PREFIX}{project_id}'


def is_dev_key(key: Any) -> bool:
    """
    Whether a pipeline key is a dev pipeline's: one person's unpublished work.

    Args:
        key: A pipeline key (:func:`pipeline_key`).

    Returns:
        True for the dev form (``dev:...``).
    """
    return isinstance(key, str) and key.startswith(DEV_KEY_PREFIX)


def pipeline_key(control: 'TaskControl') -> str:
    """
    The pipeline its choices and requirements are kept under: the one rule.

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

    The display name is never part of a key, so a rename keeps every choice.

    Args:
        control: The control.

    Returns:
        The key.
    """
    if control.run_kind == 'deploy':
        return f'{control.developer_id}.{control.project_id}'
    return dev_pipeline_key(control.project_id)


def _ladder(control: 'TaskControl') -> List[Tuple[str, str]]:
    """
    The levels a control's run reads its choices from, in order: the person, their home team, the org.

    The person is the control's user (the caller, or the publisher of an
    unattended ``@me`` run); the team is the environment's team layer (the
    caller's home team; a run with no caller: the publication's team). A
    level the run has none of (no person, no team) is left out.

    Args:
        control: The control, its caller set.

    Returns:
        ``(owner kind, owner id)`` per level.
    """
    levels = (('user', control.userId), ('team', control.env_team), ('org', control.orgId))
    return [(kind, owner) for kind, owner in levels if owner]


async def select_account(control: 'TaskControl', node_id: str, decl: CredentialDecl) -> AccountRef:
    """
    The keyring row one node of a control runs on: the one function that decides it.

    The ladder (:func:`_ladder`): the person's own choice for this node, else
    their home team's, else the org's. Each level chooses only among its own
    rows (the keyring refuses any other when the choice is kept), and nothing
    is chosen for anyone: no automatic choice of an only row, none borrowed
    from another node. The first level that chose decides: a choice whose
    row is gone, disabled or of another type is that level's to change, never
    passed over for a lower level's behind its back, so the node is one
    entry of the run's refusal.

    Args:
        control: The control, its caller and pipeline set.
        node_id: The node's id.
        decl: The node's declaration.

    Returns:
        The row.

    Raises:
        CredentialMissing: No level chose a usable row, a server with no keyring included.
    """
    backend = keyring_backend()
    if backend is None:
        raise CredentialMissing(node_id, decl.type, REASON_NO_KEYRING)
    key = pipeline_key(control)
    ladder = _ladder(control)

    def walk() -> AccountRef:
        # Step 1: the first level that chose a row for this node
        for kind, owner in ladder:
            row_id = backend.choice(
                org_id=control.orgId, owner_kind=kind, owner_id=owner, pipeline_key=key, node_id=node_id
            )
            if row_id is None:
                continue
            ref = backend.get(row_id)
            if ref is None or ref.scope != kind or ref.provider != decl.type:
                raise CredentialMissing(node_id, decl.type, REASON_CHOICE_UNUSABLE)
            return ref

        # Step 2: no level chose. Whether any connection of the type is open
        # to the person tells the two refusals apart: choose one, or add one
        usable = backend.usable(
            org_id=control.orgId,
            user_id=control.userId or None,
            team_id=control.env_team or None,
            provider=decl.type,
        )
        if any(ref.provider == decl.type for ref in usable):
            raise CredentialMissing(node_id, decl.type, REASON_NOT_CHOSEN)
        raise CredentialMissing(node_id, decl.type, REASON_NONE)

    # The keyring may block: the whole walk runs off the loop
    return await asyncio.to_thread(walk)


# ==== The requirements ==========================================================


def requirement(node_id: str, decl: CredentialDecl, scopes: NodeScopes, title: Any, pipeline: Any) -> Dict[str, Any]:
    """
    One node's requirement, as :meth:`~ai.egress.keyring.KeyringBackend.put_requirements` takes it.

    Args:
        node_id: The node's id.
        decl: Its declaration.
        scopes: Its resolved scopes.
        title: The node's display title (its component's ``name``); anything but text is none.
        pipeline: The pipeline's display name; anything but text is none.

    Returns:
        ``{node_id, type, scopes, title, pipeline}``: the scopes are the
        names, then the targets.
    """
    return {
        'node_id': node_id,
        'type': decl.type,
        'scopes': [*scopes.names, *scopes.targets],
        'title': _display(title),
        'pipeline': _display(pipeline),
    }


def _display(value: Any) -> str:
    """A display name as a requirement keeps it: printable text of at most 256 characters, else ``''``."""
    if not isinstance(value, str):
        return ''
    value = value.strip()[:256]
    return value if value.isprintable() else ''


def pipeline_requirements(pipeline: Mapping[str, Any], env: Mapping[str, Any]) -> List[Dict[str, Any]]:
    """
    The requirements of a pipeline as submitted (``rrext_validate``): one per node whose service declares a credential.

    Read on the server's loop, as :func:`resolve_credentials` reads a
    control's. A node whose declaration or config cannot be read yet (a
    pipeline being edited) is recorded with the scopes that can: its fixed
    names, or none. A scope field that reads an environment variable the
    caller's environment does not set is left out, the node's other scopes kept.

    Args:
        pipeline: The pipeline, ``components`` each with its stored ``config``.
        env: The caller's merged environment, for the config's placeholders.

    Returns:
        The requirements, in pipeline order; a node id is listed once.
    """
    found: Dict[str, Dict[str, Any]] = {}
    for component in pipeline.get('components') or []:
        if not isinstance(component, Mapping):
            continue
        node_id = component.get('id')
        provider = component.get('provider')
        if not isinstance(node_id, str) or not node_id or not isinstance(provider, str) or node_id in found:
            continue
        try:
            decl = service_credential(provider)
        except ValueError:
            continue
        if decl is None:
            continue
        stored = component.get('config')
        try:
            resolved = node_config.resolve_node_config(provider, stored if isinstance(stored, dict) else {}).to_dict()
            filled = resolve_pipeline_env({'config': resolved}, dict(env))['config']
            scopes = node_scopes(decl, filled, node_id, skip_unresolved=True)
        except Exception:
            # A config that does not resolve yet: the type is still what the node needs
            scopes = NodeScopes(tuple(scope for scope in decl.scopes if isinstance(scope, str)))
        found[node_id] = requirement(node_id, decl, scopes, component.get('name'), pipeline.get('name'))
    return list(found.values())


async def record_requirements(org_id: str, key: str, nodes: List[Dict[str, Any]], user_id: Any = None) -> None:
    """
    Record a pipeline's requirements in the keyring, when they differ from what it holds.

    Read first, so a run of a pipeline that did not change writes nothing:
    the same nodes, in the same order, needing the same. Never raises: the requirements are what the Agent Connections screens
    list, and neither a run nor a validation fails over them.

    A dev pipeline's (:func:`is_dev_key`) are recorded for the person
    (``recorded_by``), beside any another person recorded for the same key,
    and ``rrext_credentials`` ``agents`` shows them to that person alone;
    with no person they are not recorded, since nobody would be shown them.
    A published pipeline's are recorded for nobody: they are the org's.

    Args:
        org_id: The org; with none, nothing is recorded.
        key: The pipeline's key (:func:`pipeline_key`).
        nodes: Its requirements (:func:`requirement`), in pipeline order;
            none removes what was recorded.
        user_id: The person who validated or ran the pipeline; read only for a dev key.
    """
    backend = keyring_backend()
    if backend is None or not org_id:
        return
    recorder: Optional[str] = None
    if is_dev_key(key):
        if not isinstance(user_id, str) or not user_id:
            return
        recorder = user_id

    def record() -> None:
        # Compared on what the store answers for this recorder: another's rows
        # are theirs. The store answers them in the order recorded (pipeline
        # order), which ``agents`` lists them in, so the same nodes in another
        # order are a change; a display field the store does not keep is none
        held = [
            row
            for row in backend.requirements(org_id=org_id, pipeline_key=key)
            if (row.get('recorded_by') or None) == recorder
        ]
        if [row.get('node_id') for row in held] == [node['node_id'] for node in nodes] and all(
            all(row[name] == value for name, value in node.items() if name in row) for row, node in zip(held, nodes)
        ):
            return
        backend.put_requirements(org_id=org_id, pipeline_key=key, nodes=nodes, recorded_by=recorder)

    try:
        await asyncio.to_thread(record)
    except Exception as exc:
        # The type only: a keyring's error may name a row
        warning(f'The requirements of {key!r} were not recorded: {type(exc).__name__}')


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
    scopes. Every node no level chose a row for, and every node whose needs
    its connection does not allow, is named in one refusal. What each node
    needs is recorded as the pipeline's requirements first
    (:func:`record_requirements`), so a refused run's nodes can be chosen for.

    Args:
        control: The control, its env, config and caller set.
        value_of: Computes a node's resolved value (the egress service's
            ``credential_value``), or None when no egress proxy runs.

    Raises:
        TaskError: TASK_INVALID_ARGUMENT for a pipeline that writes the
            reserved ``credential`` key, or a scope its node's config cannot
            give (a scope field reading an environment variable that is not
            set included: never asked for as access); TASK_AUTH_REQUIRED (``missing``: ``{node, type, reason}``
            per node, with ``scopes`` and ``credentialId`` for one that needs
            additional access) for the nodes that cannot run.
        ValueError: A ``credentials`` block that breaks a loader rule, no
            egress proxy to reach, or a node id or type the proxy cannot serve.
    """
    credentials: Dict[str, NodeCredential] = {}
    missing: List[Dict[str, Any]] = []
    needs: List[Dict[str, Any]] = []
    resolved_nodes: List[Tuple[str, CredentialDecl, NodeScopes, Dict[str, Any]]] = []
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
        # filled in, as the node reads it; a scope field whose variable is
        # not set refuses the node here, before any access is asked for
        resolved = node_config.resolve_node_config(provider, stored).to_dict()
        filled = resolve_pipeline_env({'config': resolved}, control.env)['config']
        scopes = node_scopes(decl, filled, node_id)

        # Step 4: the value it will carry, computed before any row is read,
        # so a node the proxy cannot serve is refused first
        if value_of is None:
            raise ValueError(f'Node "{node_id}" needs a {decl.type} credential, and this server runs no egress proxy')
        try:
            value = value_of(control.control_id, node_id, decl.type, scopes.names)
        except ValueError as exc:
            raise ValueError(f'Node "{node_id}" cannot use a credential: {exc}') from None

        needs.append(requirement(node_id, decl, scopes, component.get('name'), (control.pipeline or {}).get('name')))
        resolved_nodes.append((node_id, decl, scopes, value))

    # Step 5: what the pipeline's nodes need, recorded before any refusal, so
    # the nodes of a run that cannot start are there to choose for
    await record_requirements(control.orgId, pipeline_key(control), needs, control.userId)

    for node_id, decl, scopes, value in resolved_nodes:
        # Step 6: the row the ladder gives the person for it, kept with its
        # scopes and value as one record; a node with none joins the refusal
        try:
            account = await select_account(control, node_id, decl)
        except CredentialMissing as exc:
            missing.append(exc.entry)
            continue

        # Every name and target it needs within what that connection allows
        # (the proxy grants no more at a request); a node that needs more
        # joins the refusal with what is missing, so a client can offer to
        # allow it (``rrext_credentials`` ``allow``)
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
