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

The format is the credentials add-on spec (``credentials-addon-spec.md``),
as Appendix M.3.3 settles it. A node that reaches an
outside service with a key says so in its ``services.json``, in a top-level
block beside ``properties``, which names a credential type and declares its form::

    "credentials": {
        "type": "qdrant",
        "label": "Qdrant",
        "properties": ["store_qdrant.url", "store_qdrant.apikey"],
        "scopes": ["read", {"field": "collection"},
                   {"field": "access", "map": {"readonly": ["calendar_readonly"], "write": ["calendar"]}}]
    }

Every node that names the same type declares the same fields. The engine is the one parser of a type; this module
reads only the block's ``type``, which must be one the server knows
(``ai.egress.credential_types``), and ``scopes``: fixed names, field values
(a collection) and field maps (the names listed for an enum field's current
value). Fixed names and map values are short names and travel in the label;
a field value (a target) never does, it is kept on the control, where a
start checks it against the connection's list (a credential fetch checks it
again only for a caller other than the control's own).
:func:`credential_decl` is the one place
that reads the block and enforces the spec's loader rules for scopes (§2),
every fixed name and map value one the type's scopes field takes included.

A block may carry ``"when": {"<root setting>": ["value", ...]}``: the
declaration then applies only to a node whose resolved config holds, for
every listed setting, one of its values, so one auth mode of a node runs on a
connection while its other modes need none. :func:`node_credential` is the
one door to that decision (:func:`applies`), for rule 6's scan, a run's
requirements, a validation and a start: a node it rules out is a node whose
service declares no credential.

A field a scope reads holds a literal value in the ``.pipe``, never
``${...}`` (§2 rule 6): a scope is what the ``.pipe`` says, the same for every
caller and every call, and validate computes it from the ``.pipe`` alone. A
start, a restart and a validation refuse a pipeline that sets one from the
environment (``a scope field must be a literal``) before any keyring is read;
a field no scope reads may still come from the environment. So no requirement
row and no refusal ever holds a value a caller's environment filled.

Every name and target a node needs must be among its connection's scopes (a
type with no scopes allows none): a node whose needs are not is one entry of
the run's refusal, ``needs additional access``, naming what is missing and the
connection, so a client can offer to allow it: to a person whose own
credentials ``list`` shows that connection (:func:`levels_seen`). Anyone else
is told the level that chose it and everything the node needs, never what the
row holds (:func:`missing_text`). :func:`check_credentials` makes
the same checks for a person validating (spec §6, V1 to V4).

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
from typing import TYPE_CHECKING, Any, Callable, Dict, FrozenSet, Iterable, List, Mapping, Optional, Set, Tuple, Union

from rocketlib import warning
from rocketlib.config import CREDENTIAL_KEY, _enum_values, _flatten_conn_config, _index_schema, _param_paths

from ai.common import node_config
from ai.egress.credential_types import (
    LOGIN_TYPES,
    CredentialType,
    CredentialTypes,
    allowed_scopes,
    credential_types,
    load_credential_types,
)
from ai.egress.keyring import AccountRef, keyring_backend
from ai.common.scopes import (
    RuleError,
    compile_pattern,
    scopes_admit,
    target_refusal,
    usable_target,
)
from ai.egress.login.lane import LOGIN_TIER_REFUSAL, LOGIN_TIERS

from .address import SEGMENT_PATTERN
from .pipeline import PLACEHOLDER
from .types import TaskError

if TYPE_CHECKING:
    from .task_control import TaskControl

#: The ``services.json`` top-level block a node declares its credential in.
CREDENTIALS_BLOCK = 'credentials'

#: A credential type, a fixed scope name and a map's scope name: short names,
#: the label's scope rule (``ai.egress.label``), since they travel in it.
SHORT_NAME = re.compile(r'[a-z0-9_]{1,64}')

#: What a dev pipeline's key starts with (:func:`pipeline_key_for`): one
#: person's unpublished work, whose requirements are recorded for them.
DEV_KEY_PREFIX = 'dev:'

#: What an app's own pipe's key starts with (:func:`app_key_for`): the
#: pipe the server loaded from a version of the app (R252), whose choices
#: and requirements are the org's, as a published pipeline's are.
APP_KEY_PREFIX = 'app:'

#: The longest pipeline key a keyring keeps: the SaaS store's column (the
#: file keyring keeps 512). A choice or requirement under a longer one could
#: never be kept, so a run whose key is longer is refused (``rrext_credentials``
#: holds a key it is given to the same length).
MAX_PIPELINE_KEY = 255

#: Why a node cannot run, as a refusal's ``missing`` entry says it.
REASON_NOT_CHOSEN = 'no connection chosen'
REASON_CHOICE_UNUSABLE = 'chosen connection no longer usable'
REASON_NONE = 'no credential of this type'
REASON_NO_KEYRING = 'no keyring on this server'
REASON_NEEDS_ACCESS = 'needs additional access'
REASON_LISTS_NOTHING = 'chosen connection lists no target for a per-call scope'
#: The one reason a refusal gives for a node whose ladder is not the person told's (another person's run, or a
#: run no person is told of), whatever the ladder found: none chosen, none at all, a choice no longer usable, a
#: connection for another value, or one that does not allow enough. Never in a validation (its ladder is always
#: the validating person's own), so it has no code there
REASON_UNAVAILABLE = 'no connection in this run'

#: What a refusal says of such a node: the words ``credential.get`` answers a node with no usable connection with
UNAVAILABLE_TEXT = 'the node has no connection of this type in this run'

#: What a per-call node's requirement and its refusal's scopes hold in place of
#: its targets: "any target its connection lists". It can never be a target
#: (every target is refused with a "/", ``rules.usable_target``), so an
#: ``allow`` handed it adds nothing; a client shows it as "any <bucket> its
#: connection lists".
PER_CALL_SCOPE = '/per-call'

#: The code a validation's ``credentials`` answer names each reason by (R344 group 4a): a closed set
#: beside the reason's text, which the errors keep word for word. ``disabled`` is the chosen
#: connection gone or disabled (the keyring tells the two apart for no one); ``chosen_unusable``
#: the chosen one moved level, changed type, or names an address its type no longer takes
REASON_CODES: Dict[str, str] = {
    REASON_NOT_CHOSEN: 'none_chosen',
    REASON_CHOICE_UNUSABLE: 'chosen_unusable',
    REASON_NONE: 'no_connection_of_type',
    REASON_NO_KEYRING: 'no_keyring',
    REASON_NEEDS_ACCESS: 'needs_access',
    # A per-call node's chosen connection lists no target beyond the node's names
    REASON_LISTS_NOTHING: 'lists_no_target',
}

#: Why a validation did not look a node's connection up, by code, with its sentence (R344 group 4a).
UNCHECKED_REASONS: Dict[str, str] = {
    'no_project_id': 'The pipeline names no project_id, so it has no key its run reads its connections under',
    'single_component': 'A single component is validated without its pipeline, so its connection is not looked up',
    'signed_out': 'No one is signed in to an org, so no connection is looked up',
    'keyring_silent': 'The keyring did not answer, so this connection was not looked up',
    'session_changed': 'The session changed during the validation, so its connections are not answered',
    'scope_from_environment': 'A scope field is set from the environment, so the pipeline is refused before any connection is looked up',
    'pipeline_key_too_long': 'The pipeline key is longer than a keyring keeps, so no connection is looked up',
    'node_error': "The node's own credential settings are refused above, so its connection is not looked up",
}

#: Every reason code a ``credentials`` entry may carry: a connection not bound, or not looked up.
BINDING_REASONS = frozenset(
    {
        *(code for code in REASON_CODES.values() if code != 'needs_access'),
        'disabled',
        # A chosen connection other than the one the node's config names (``matches``, R344 A2)
        'connection_mismatch',
        *UNCHECKED_REASONS,
    }
)


def _unchecked(entry: Dict[str, Any], code: str) -> None:
    """Mark a ``credentials`` entry as not looked up, for the reason the code names (:data:`UNCHECKED_REASONS`)."""
    for key in ('level', 'connection', 'missing', 'reason', 'message'):
        entry.pop(key, None)
    entry.update(status='unchecked', reason=code, message=UNCHECKED_REASONS[code])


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
        per_call: Declared ``"perCall": true``: the field is a parameter
            the caller sets on each call (a bucket an agent chooses), so its
            value takes no part in the grant: the node is granted every
            target its connection lists, and the credential fetch hands the
            node that list (``scopes``). Never a value from the request widens
            the grant.
    """

    field: str
    per_call: bool = False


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
class ScopeRule:
    """
    What a credential type's scopes field takes: the values its item lists, and the pattern its item declares.

    A connection keeps what it allows in that field (``<type>.scopes``), so
    a scope a node asks of the type is one the field can hold: a fixed name
    or map value when the loader reads the node's block, a target (a
    collection) when a run or a validation reads the node's config (spec §6,
    V3).

    Attributes:
        values: The values the item lists (its ``enum``), or None for any.
        pattern: The item's ``pattern``, compiled with RE2 (linear time:
            the pattern is the type's, the value the pipeline's), or None.
    """

    values: Optional[FrozenSet[str]] = None
    # Not compared: two rules of one pattern text are the same rule
    pattern: Any = field(default=None, compare=False)

    def takes(self, name: str) -> bool:
        """Whether the scopes field can hold ``name``: listed when the item lists values, matching its pattern if any."""
        if self.values is not None and name not in self.values:
            return False
        return self.pattern is None or self.pattern.search(name) is not None


@dataclass(frozen=True)
class CredentialDecl:
    """
    What a node's service says of its credential: the type it references or declares, and what it asks of it.

    Attributes:
        type: The credential type: one the server knows.
        scopes: Fixed names, field values and field maps, in declaration order.
        rule: What the type's scopes field takes, which every target the
            node's config names must fit; None when the type has no scopes
            field or the declaration was built without its type.
        login: True for a login type (a database: postgres, mysql, mariadb),
            whose scopes list holds the tiers read and write beside
            the databases it allows, so no database may be named as a tier.
        matches: ``(the connection's field, the node config's path)`` pairs
            whose values must be equal (``matches``): azure's account label
            and its connection's account (R344 A2), compared at a start and a
            validation, never derived one from the other.
        needs: What the node needs of its database (``needs``,
            :data:`KNOWN_NEEDS`): a connection's Test run for the node fails
            a database that lacks it.
        when: ``(root config key, its values)`` pairs (``when``): the
            declaration applies only to a node whose resolved config holds,
            for every key, one of its values, None standing for a key that
            is absent or empty (:func:`applies`); none applies it to every
            node of the service, as a block without ``when`` always did.
    """

    type: str
    scopes: Tuple[Scope, ...] = ()
    rule: Optional[ScopeRule] = field(default=None, compare=False)
    # A login type (E6): its tier names and its databases share one scopes list
    login: bool = field(default=False, compare=False)
    matches: Tuple[Tuple[str, str], ...] = ()
    needs: Tuple[str, ...] = field(default=(), compare=False)
    when: Tuple[Tuple[str, Tuple[Optional[str], ...]], ...] = ()


def _short_name(value: Any, what: str) -> str:
    """
    Check one name that travels in a label.

    Raises:
        ValueError: It is not 1 to 64 lowercase letters, digits or "_".
    """
    if not isinstance(value, str) or not SHORT_NAME.fullmatch(value):
        raise ValueError(f'{what} is 1 to 64 lowercase letters, digits or "_", not {value!r}')
    return value


def scope_rule(resolved: Any, kind: str) -> Optional[ScopeRule]:
    """
    What one credential type's scopes field takes, read from the type as the engine resolved it.

    Args:
        resolved: The type as the engine resolved it (one value of
            ``load_credential_types``), or None for a type it does not declare.
        kind: The type's name, for the refusal.

    Returns:
        The rule: the field's item's ``enum`` and ``pattern``, each when
        declared. None when the type has no scopes field, so takes no scope.

    Raises:
        ValueError: The item's pattern is not one RE2 runs.
    """
    properties = resolved.get('properties') if isinstance(resolved, Mapping) else None
    for prop in properties or []:
        if not isinstance(prop, Mapping) or prop.get('path') != 'scopes':
            continue
        item = prop.get('item') or prop.get('items')
        item = item if isinstance(item, Mapping) else {}
        listed = _enum_values(item.get('enum'))
        pattern = item.get('pattern')
        compiled = None
        if isinstance(pattern, str) and pattern:
            try:
                compiled = compile_pattern(pattern)
            except RuleError as error:
                raise ValueError(f"The {kind} type's scopes pattern cannot be used: {error}") from None
        return ScopeRule(None if listed is None else frozenset(str(value) for value in listed), compiled)
    return None


def _known(name: str, rule: Optional[ScopeRule], kind: str, what: str) -> str:
    """
    Check a fixed name or map value is a scope the type knows: one its scopes field takes (spec §2 rule 3).

    Raises:
        ValueError: The type has no scopes field, or its field does not take the name.
    """
    if rule is None:
        raise ValueError(f'{what} names {name!r}, but the {kind} type holds no scopes')
    if not rule.takes(name):
        raise ValueError(f'{what} names {name!r}, which is no scope the {kind} type knows')
    return name


def _check_field(
    field: str, schema: Mapping[str, Any], *, needs_enum: Optional[Iterable[str]] = None, per_call: bool = False
) -> None:
    """
    Check a field a scope names against the node's resolved schema (spec §2 rules 1 and 4).

    Args:
        field: The field's short name.
        schema: The node's engine-resolved schema.
        needs_enum: For a field map, the values it lists: the field must be an
            enum whose every value is among them.
        per_call: A per-call scope's field: it must exist, and may be a
            parameter (its value takes no part in the grant).

    Raises:
        ValueError: The node has no such field, the field or a selector
            above it is a parameter, or a map does not cover the field's enum.
    """
    # Step 1: a leaf of the node of that short name, in any branch
    index = _index_schema(dict(schema))
    leaves = [leaf for leaf in index.leaves.values() if leaf.name == field]
    if not leaves:
        raise ValueError(f'a scope names "{field}", which is no field of the node')
    if per_call:
        return

    # Step 2: a scope cannot change per call, so its field is no parameter (D3),
    # unless it is declared per call, when its value takes no part in the grant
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
    schemas: Optional[Mapping[str, Any]] = None,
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
        schemas: The types as the engine resolved them, for what the type's
            scopes field takes (:func:`scope_rule`); the engine's when None.

    Returns:
        The declaration, or None when the service declares no credential.

    Raises:
        ValueError: The block breaks a rule: not one object (a node has at
            most one credential), a type the server does not know (with
            the reason, for a declared type it cannot read, and with the
            node store's, while it serves no nodes), a name that
            cannot travel in a label, a fixed name or map value the type's
            scopes field does not take (rule 3), a scope field on a type
            with no scopes field (its targets could never be allowed), or a
            scope field that is missing, a parameter or under a selector
            that is one, or a map that does not cover its enum. A block
            asking no scope of a type with no scopes field is valid. A
            ``when`` that is not a non-empty object of root setting to a
            non-empty list of distinct entries, each non-empty text or null,
            or that names a setting or a value the node's schema does not
            have (:func:`read_when`).
    """
    # Step 1: no block, no credential; one block, an object (two credentials is open item O3)
    block = (service or {}).get(CREDENTIALS_BLOCK)
    if block is None:
        return None
    if not isinstance(block, Mapping):
        raise ValueError(f'"{CREDENTIALS_BLOCK}" is one object (a node has at most one credential)')

    # Step 2: the type, which the server must know, and what its
    # scopes field takes: each fixed name and map value is checked against it
    kind = _short_name(block.get('type'), f'"{CREDENTIALS_BLOCK}.type"')
    table = types if types is not None else credential_types()
    if kind not in table:
        refusal = table.refusal(kind)
        if refusal is not None:
            raise ValueError(f'"{CREDENTIALS_BLOCK}.type" is {kind!r}, which the server cannot read: {refusal}')
        # A type only a served node declares is unknown while the node store serves nothing: say why
        from . import node_store

        unserved = node_store.unavailable()
        why = f'; the node store serves no nodes in this process: {unserved}' if unserved else ''
        raise ValueError(f'"{CREDENTIALS_BLOCK}.type" is {kind!r}, which is no credential type the server knows{why}')
    rule = scope_rule((schemas if schemas is not None else load_credential_types()).get(kind), kind)

    # Step 3: the scopes, each a fixed name, a field value or a field map.
    # Omitted is none; present, a list: a string would iterate as its
    # letters, and a number would fail outside the loader's own refusal
    declared = block.get('scopes', [])
    if not isinstance(declared, list):
        raise ValueError(f'"{CREDENTIALS_BLOCK}.scopes" is a list of scopes')
    scopes: List[Scope] = []
    for scope in declared:
        if isinstance(scope, str):
            scopes.append(_known(_short_name(scope, 'A fixed scope name'), rule, kind, 'A fixed scope'))
            continue
        if not isinstance(scope, Mapping) or not isinstance(scope.get('field'), str) or not scope['field']:
            raise ValueError(f'A "{CREDENTIALS_BLOCK}.scopes" entry is a name or names a "field", not {scope!r}')
        field = scope['field']
        per_call = scope.get('perCall', False)
        if not isinstance(per_call, bool) or (per_call and 'map' in scope):
            raise ValueError(f'The scope of "{field}" takes "perCall": true or false, and never with a map')
        if 'map' not in scope:
            # A target no connection of the type could hold: every run and
            # validation would ask for access nothing can allow
            if rule is None:
                raise ValueError(
                    f'A scope reads the field "{field}", but the {kind} type holds no scopes for its value to be one of'
                )
            if per_call:
                # D3 amended: a per-call scope's field may be a parameter, since
                # its value takes no part in the grant (the connection's whole list)
                if kind in LOGIN_TYPES:
                    raise ValueError(
                        f'The scope of "{field}" is per call, which a database login type cannot take: '
                        'its scopes hold its tiers beside its databases'
                    )
                if schema is not None:
                    _check_field(field, schema, per_call=True)
            elif schema is not None:
                _check_field(field, schema)
            scopes.append(ScopeField(field, per_call))
            continue
        listed = scope['map']
        if not isinstance(listed, Mapping) or not listed:
            raise ValueError(f'The scope map of "{field}" is an object of value -> names')
        pairs = []
        for value, names in listed.items():
            if not isinstance(names, list):
                raise ValueError(f'The scope map of "{field}" lists names for {value!r} as a list')
            pairs.append(
                (
                    str(value),
                    tuple(
                        _known(
                            _short_name(name, f'A scope name of "{field}"'), rule, kind, f'The scope map of "{field}"'
                        )
                        for name in names
                    ),
                )
            )
        if schema is not None:
            _check_field(field, schema, needs_enum=[value for value, _ in pairs])
        scopes.append(ScopeMap(field, tuple(pairs)))
    # A per-call scope is the node's only field scope: its grant is the
    # connection's whole list, which another field's targets would only narrow
    fields_read = [scope for scope in scopes if isinstance(scope, ScopeField)]
    if any(scope.per_call for scope in fields_read) and len(fields_read) > 1:
        raise ValueError('A per-call scope is the only scope a node reads from a field')
    login = kind in LOGIN_TYPES
    resolved = (schemas if schemas is not None else load_credential_types()).get(kind)
    matches = _read_matches(block.get('matches'), kind, table.get(kind), resolved)
    needs = _read_needs(block.get('needs'), kind)
    # No member is no when; an explicit null is refused by read_when, as the engine's checkWhen refuses it
    when = read_when(block['when'], schema) if 'when' in block else ()
    return CredentialDecl(kind, tuple(scopes), rule, login, matches, needs, when)


#: What a node may declare it needs of its database, and the login protocol that can meet each.
KNOWN_NEEDS = {'pgvector': 'postgres'}


def _read_needs(raw: Any, kind: str) -> Tuple[str, ...]:
    """
    A block's ``needs``: what the node needs of its database (``["pgvector"]``), which its connection's Test checks.

    The engine checks the list's shape (services.cpp, checkCredentialsBlock);
    whether the type can meet a need is the server's check, which sees the type.

    Args:
        raw: The block's ``needs`` as authored, or None.
        kind: The credential type: a login type's name is its wire protocol.

    Returns:
        The needs, in the block's order; none when absent.

    Raises:
        ValueError: Not a list of :data:`KNOWN_NEEDS`, each once; or a need
            the type cannot meet (pgvector on a connection that is not postgres).
    """
    if raw is None:
        return ()
    if (
        not isinstance(raw, list)
        or not all(isinstance(need, str) and need in KNOWN_NEEDS for need in raw)
        or len(set(raw)) != len(raw)
    ):
        raise ValueError(
            f'"{CREDENTIALS_BLOCK}.needs" is a list of what the node needs of its database, each once: pgvector'
        )
    for need in raw:
        protocol = KNOWN_NEEDS[need]
        if kind != protocol:
            raise ValueError(
                f'"{CREDENTIALS_BLOCK}.needs" names {need}, which only a {protocol} connection has, not a {kind} one'
            )
    return tuple(raw)


def read_when(
    raw: Any, schema: Optional[Mapping[str, Any]], where: str = f'"{CREDENTIALS_BLOCK}.when"'
) -> Tuple[Tuple[str, Tuple[Optional[str], ...]], ...]:
    """
    A ``when``: the root settings, and the values of each, under which it holds.

    A credentials block's (its declaration applies) and a conditional
    ``legacy.dropped`` entry's (its key is dropped, ``task_convert``) are
    read here alike. Equality against a list, of root settings only: no
    expression, no nesting. A null in a list (None) is one more value: the
    setting absent or empty once resolved (:func:`when_holds`). The engine
    checks a credentials block's shape (services.cpp, checkWhen); whether
    each key is a root setting of the node, and each text one its enum
    lists, is the server's check, which sees the node's schema.

    Args:
        raw: The ``when`` as authored.
        schema: The node's engine-resolved schema; None checks the shape only.
        where: What the refusal names it as.

    Returns:
        ``(key, values)`` pairs, in the block's order.

    Raises:
        ValueError: Not a non-empty object; a key with no name; a value that
            is not a non-empty list of distinct entries, each non-empty text
            or null; a key that is no setting of the node, one that is not
            at its root, or one that is a parameter (a call could switch the
            mode after the connection was decided); a text its setting's
            enum does not list; a text for a setting that never holds one
            (a boolean, number, array or object); any list but ``[null]``
            for a secret setting. An explicit null (``"when": null``) is
            refused, as the engine's checkWhen refuses it; a block with no
            ``when`` member is read by its caller as none.
    """
    if not isinstance(raw, Mapping) or not raw:
        raise ValueError(f"{where} is an object of the node's root setting to the values it holds for")
    index = _index_schema(dict(schema)) if schema is not None else None
    pairs: List[Tuple[str, Tuple[Optional[str], ...]]] = []
    for key, values in raw.items():
        if not isinstance(key, str) or not key:
            raise ValueError(f'{where} names a setting with no name')
        if (
            not isinstance(values, list)
            or not values
            or not all(value is None or (isinstance(value, str) and value) for value in values)
            or len(set(values)) != len(values)
        ):
            raise ValueError(f'{where} gives "{key}" no list of values, each non-empty text or null, and each once')
        if index is not None:
            # A root leaf: declared at the root, under no selector's branch
            leaf = index.leaves.get(key)
            if leaf is None or key not in index.children.get('', set()) or index.branch_of(key) is not None:
                if any(other.name == key for other in index.leaves.values()):
                    raise ValueError(
                        f'{where} names "{key}", which is not at the root of the node\'s settings: '
                        'when reads root settings only'
                    )
                raise ValueError(f'{where} names "{key}", which is no setting of the node')
            # Decided from the node's config at a validation and a start: a call's
            # value would switch the mode after the connection was decided
            if key in _param_paths(schema.get('params')):
                raise ValueError(
                    f'{where} names "{key}", which is a parameter: '
                    'a when setting must be configuration, which no call can set'
                )
            # A secret setting is lifted into the pipe's encrypted secureParameters once it is
            # saved, and the server never decrypts: only whether it is set can be read
            if leaf.descriptor.get('secret') is True and values != [None]:
                raise ValueError(
                    f'{where} gives "{key}" {values!r}, but "{key}" is a secret setting, which a saved pipe '
                    'keeps encrypted: only [null] (whether it is set) can be listed'
                )
            # A setting that never holds text never equals one
            kind = leaf.descriptor.get('type')
            if isinstance(kind, str) and kind in _NO_TEXT_TYPES and any(value is not None for value in values):
                raise ValueError(
                    f'{where} gives "{key}" a text, but "{key}" is {"an" if kind[0] in "aeiou" else "a"} {kind} setting, which never holds one: '
                    'only null (whether it is set) can be listed'
                )
            listed = _enum_values(leaf.descriptor.get('enum'))
            if listed is not None:
                # A null is the setting left empty, which no enum lists
                for value in values:
                    if value is not None and value not in listed:
                        raise ValueError(f'{where} gives "{key}" {value!r}, which is not one of its values')
        pairs.append((key, tuple(values)))
    return tuple(pairs)


#: The setting types whose value is never text: a ``when`` lists only null for them.
_NO_TEXT_TYPES = frozenset({'boolean', 'number', 'integer', 'array', 'object'})


def _read_matches(raw: Any, kind: str, ctype: Any, resolved: Any) -> Tuple[Tuple[str, str], ...]:
    """
    A block's ``matches``: each of the connection's fields whose value a node config path must equal.

    Args:
        raw: The block's ``matches`` as authored, or None.
        kind: The credential type.
        ctype: The type as the server's table holds it (``credential_types``), for its fields.
        resolved: The type as the engine resolved it, for which fields are secret.

    Returns:
        ``(field, path)`` pairs, in the block's order; none when absent.

    Raises:
        ValueError: Not an object of field to path; a field the type does
            not have, or one it keeps secret (a connection shows only the
            others, which is all a start or a validation may compare); a path
            that is no text.
    """
    if raw is None:
        return ()
    if not isinstance(raw, Mapping) or not raw:
        raise ValueError(
            f'"{CREDENTIALS_BLOCK}.matches" is an object of the connection\'s field to the node config\'s path'
        )
    properties = (resolved or {}).get('properties') if isinstance(resolved, Mapping) else None
    secret = {prop.get('name') for prop in properties or [] if isinstance(prop, Mapping) and prop.get('secret') is True}
    fields = set(getattr(ctype, 'fields', ()) or ())
    pairs: List[Tuple[str, str]] = []
    for name, path in raw.items():
        if name not in fields:
            raise ValueError(f'"{CREDENTIALS_BLOCK}.matches" names "{name}", which is no field of the {kind} type')
        if name in secret:
            raise ValueError(
                f'"{CREDENTIALS_BLOCK}.matches" names "{name}", a secret field of the {kind} type: '
                'only a field a connection shows can be compared'
            )
        if not isinstance(path, str) or not path.strip():
            raise ValueError(f'"{CREDENTIALS_BLOCK}.matches" gives "{name}" no node config path')
        pairs.append((name, path.strip()))
    return tuple(pairs)


def _config_value(config: Mapping[str, Any], path: str) -> Any:
    """The value at a dotted path of a node's config as stored, or None."""
    value: Any = config
    for part in path.split('.'):
        if not isinstance(value, Mapping):
            return None
        value = value.get(part)
    return value


def match_problem(
    node_id: str,
    decl: CredentialDecl,
    account: AccountRef,
    config: Mapping[str, Any],
    *,
    shown: bool = True,
) -> Optional[str]:
    """
    Why a node's chosen connection is not the one its config names (``matches``), or None.

    Each pair compares the connection's field with the node config's value at
    its path. A side that holds no text is not compared: the node refuses a
    missing value itself, and a connection saved before its type had the
    field is the type's to require.

    To a person who can view the connection (``shown``) the sentence names
    both values and the connection: it is their own row, their home team's,
    a team's they administer or the org's. To anyone else it names the
    level that chose it alone, and nothing the row holds: not its name, not
    its value. The config's own value is the person's own ``.pipe``, so it
    is named either way. A user-level row no one may view has no such
    sentence: its run's refusal gives :data:`UNAVAILABLE_TEXT` instead.

    Args:
        node_id: The node's id.
        decl: Its declaration.
        account: The connection the ladder chose for it.
        config: Its config as the ``.pipe`` stores it.
        shown: The person told can view the connection.

    Returns:
        The refusal's sentence, or None when every pair agrees.
    """
    for field_name, path in decl.matches:
        wanted = (account.fields or {}).get(field_name)
        held = _config_value(config, path)
        if not isinstance(wanted, str) or not wanted or not isinstance(held, str) or not held:
            continue
        if held == wanted:
            continue
        if shown:
            return (
                f'Node "{node_id}": its {path} is "{held}", but its {decl.type} connection "{account.name}" is for '
                f'the {field_name} "{wanted}": choose a {decl.type} connection for "{held}", or set {path} to "{wanted}"'
            )
        if account.scope not in _LEVEL_CHOOSER:
            return f'Node "{node_id}": {UNAVAILABLE_TEXT}'
        chooser, ask = _LEVEL_CHOOSER[account.scope]
        label = _type_label(decl.type)
        return (
            f'Node "{node_id}": its {path} is "{held}", but the {label} connection {chooser} chose for it is for '
            f'another {field_name}: {ask} to change it, or choose a {label} connection of your own for "{held}"'
        )
    return None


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


def declaration_problems(services: Mapping[str, Any], schema_of: Callable[[str], Any]) -> List[str]:
    """
    Each service whose credentials block breaks a loader rule, checked when the services are loaded.

    The engine checks a block's shape when it loads a definition; the rules
    that need the node's schema (a ``when`` key a root setting that is no
    parameter, its values of the setting's enum and type, a scope's field)
    are this module's (:func:`credential_decl`). The loaders (the catalog,
    the node store) run them here once per load and log each problem, so a
    bad declaration is reported when it arrives, not only by the validation
    or the start of a pipeline that uses it.

    Args:
        services: Provider -> the service definition as authored.
        schema_of: Provider -> the node's engine-resolved schema, or None.

    Returns:
        One sentence per service that breaks a rule (:func:`declared_wrongly`).
    """
    problems: List[str] = []
    for provider, service in services.items():
        if not isinstance(service, Mapping) or CREDENTIALS_BLOCK not in service:
            continue
        try:
            credential_decl(service, schema_of(provider))
        except ValueError as exc:
            problems.append(declared_wrongly(provider, exc))
        except Exception:
            # The credential types could not be read (no egress catalogue here): a run reads them again
            continue
    return problems


#: A ``when``: ``(root setting, its values)`` pairs (:func:`read_when`).
When = Tuple[Tuple[str, Tuple[Optional[str], ...]], ...]


def _stored_when_values(
    when: When, provider: str, stored: Mapping[str, Any], schema: Optional[Mapping[str, Any]] = None
) -> Dict[str, Any]:
    """
    Each key ``when`` reads, for a config that does not resolve: its root value as stored, else its schema default.

    A key the schema declares with no default and the config does not set
    is empty, as the resolver would read it (None). A key the config holds
    as an explicit null is empty too, with no schema to read: the config
    says it is empty. Only a key neither the config nor the schema says
    anything of (absent from the config, no schema to read) is left out: it
    cannot be determined.

    Args:
        when: The ``when`` pairs.
        provider: The component's provider.
        stored: The component's config as the pipeline stores it.
        schema: The node's resolved schema; the engine's for ``provider`` when None.

    Returns:
        ``{key: value}`` for each key the config or the schema determines.
    """
    try:
        if schema is None:
            schema = node_config.node_schema(provider)
        index = _index_schema(dict(schema)) if isinstance(schema, Mapping) else None
    except Exception:
        index = None
    values: Dict[str, Any] = {}
    for key, _listed in when:
        value = stored.get(key)
        leaf = index.leaves.get(key) if index is not None else None
        if value is None and leaf is not None:
            value = leaf.descriptor.get('default')
        # An explicit null in the config is known empty even with no schema; only an absent key is unknown
        if value is not None or leaf is not None or key in stored:
            values[key] = value
    return values


#: A ``when`` key's value that cannot be known before the run (:func:`when_holds`).
_UNKNOWN = object()


def _empty(value: Any) -> bool:
    """
    Whether a resolved setting's value is empty, as a null in ``when`` names it.

    None, an empty object or list, and text that is empty or whitespace
    only: the resolver keeps a string as stored (only a ``secret`` field of
    a credential type is trimmed, R376), and a node reads whitespace as no
    value, so whitespace is empty here too.
    """
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, (list, tuple, Mapping)):
        return len(value) == 0
    return False


def applies(decl: CredentialDecl, provider: str, stored: Any) -> bool:
    """
    Whether a node's declaration applies to it: its ``when`` holds on the node's config (:func:`when_holds`).

    Args:
        decl: The node's declaration (:func:`service_credential`).
        provider: The component's provider.
        stored: The component's config as the pipeline stores it.

    Returns:
        True when the declaration applies to the node; always for one without ``when``.
    """
    return when_holds(decl.when, provider, stored)


def secured_paths(config: Any) -> FrozenSet[str]:
    """
    The paths a stored config holds encrypted: its ``secureParameters.secure`` list (plain text, never decrypted).

    Args:
        config: A component's config as stored.

    Returns:
        The dotted paths; none when the config holds no well-formed block.
    """
    block = config.get('secureParameters') if isinstance(config, Mapping) else None
    listed = block.get('secure') if isinstance(block, Mapping) else None
    return frozenset(path for path in listed if isinstance(path, str)) if isinstance(listed, list) else frozenset()


def _secret_settings(provider: str, schema: Optional[Mapping[str, Any]], keys: Iterable[str]) -> FrozenSet[str]:
    """
    The keys among ``keys`` that the node's schema declares ``"secret": true`` at the root.

    Only such a setting's path is listed in ``secureParameters.secure`` by the engine's
    encrypt, so only its listing says the setting is set.

    Args:
        provider: The component's provider.
        schema: The node's resolved schema; the engine's for ``provider`` when None.
        keys: The ``when``'s keys.

    Returns:
        Those keys; none when no schema can be read (a listing then counts for nothing, so
        the declaration applies: fail closed).
    """
    if schema is None:
        try:
            schema = node_config.node_schema(provider)
        except Exception:
            schema = None
    if not isinstance(schema, Mapping):
        return frozenset()
    index = _index_schema(dict(schema))
    found = set()
    for key in keys:
        leaf = index.leaves.get(key)
        if leaf is not None and leaf.descriptor.get('secret') is True:
            found.add(key)
    return frozenset(found)


def when_holds(when: When, provider: str, stored: Any, schema: Optional[Mapping[str, Any]] = None) -> bool:
    """
    Whether a ``when`` holds on a node's config: the one place that decides one.

    A credentials block's ``when`` (:func:`applies`, whether the node needs
    a connection) and a conditional ``legacy.dropped`` entry's (whether the
    converter drops its key) are decided here alike. No ``when`` holds,
    read from nothing, as before ``when`` existed. One holds when the
    node's resolved config (its defaults with the config's values, the
    environment not filled in) holds, for every key it lists, one of that
    key's values: a null among them (None) is held by a key absent from the
    resolved config or empty there (:func:`_empty`). A config that does not
    resolve (a pipeline being edited, or an old one the converter reads as
    the old node did) is read as stored: each key's root value, else its
    schema default. A value the config sets from the environment
    (``${ROCKETRIDE_X}``, kept unexpanded) is a set value like any other,
    compared as its text: never empty, so a null does not hold for it, and
    no enum value is it (a Slack pipe reading its webhook URL from a
    variable is in webhook mode). A key the schema declares with no default
    that the config does not set is empty, resolved or not. Only a key whose
    value cannot be determined at all (the config does not resolve, holds
    no value for it, and no schema declares it) is unknown: it counts as holding one
    of its values, so the ``when`` holds unless another key's known value
    rules it out, and a node that may need a connection is asked for one,
    a key that may be the connection's secret is dropped (fail closed).

    A key a saved pipe holds encrypted (a ``"secret": true`` setting the
    engine lifted into ``secureParameters``: named in its ``secure`` list,
    absent from the tree) is PRESENT: an opaque set value, never null or
    empty, equal to no text. The server never decrypts, and the node reads
    the decrypted value, so a Slack pipe saved with its webhook URL stays in
    webhook mode. :func:`read_when` lets a secret setting list only null. A
    key the schema does not declare secret is never read so (the engine lists
    none: a hand-edited list cannot turn a declaration off), and the engine
    leaves an EMPTY secret in the tree unlisted, so the server reads it empty
    as the node does.

    Args:
        when: The ``when`` pairs (:func:`read_when`).
        provider: The component's provider.
        stored: The component's config: as the pipeline stores it, or as the converter reads an old one.
        schema: The node's resolved schema to resolve against (the
            converter's); the engine's for ``provider`` when None.

    Returns:
        True when the ``when`` holds; always for none.
    """
    # Step 1: no "when": it holds, nothing resolved
    if not when:
        return True

    # Step 2: the node's resolved config, the environment not filled in (a
    # ${...} is its text); a key the resolved config does not hold is empty
    config = dict(stored) if isinstance(stored, Mapping) else {}
    missing: Any = None
    try:
        if schema is None:
            view = node_config.resolve_node_config(provider, dict(config))
        else:
            from rocketlib import IJson, resolveConfig

            view = resolveConfig(dict(schema), IJson.toDict(dict(config)))
        values: Mapping[str, Any] = view.to_dict()
    except Exception:
        # Step 3: a config that does not resolve: each key as stored, else
        # its default; a key with neither cannot be determined
        values, missing = _stored_when_values(when, provider, config, schema), _UNKNOWN

    # Step 4: each key whose value is determined holds one of its values. A secret key
    # the config holds encrypted (named in secureParameters.secure, its tree holding none,
    # as the engine's decrypt restores it) is set: opaque, never empty, no text. Only a
    # key the schema declares secret: the engine lists no other, so a list naming one
    # was edited by hand, and never turns a declaration off
    secured = secured_paths(config) & _secret_settings(provider, schema, [key for key, _listed in when])
    for key, listed in when:
        if key in secured and key not in config:
            return False
        value = values.get(key, missing)
        if value is _UNKNOWN:
            continue
        if _empty(value):
            if None not in listed:
                return False
        elif value not in listed:
            return False
    return True


def node_credential(provider: str, stored: Any) -> Optional[CredentialDecl]:
    """
    What one node of a pipeline declares of its credential: its service's declaration, when it applies to the node.

    The door every per-node reader goes through (rule 6's scan, a run's
    requirements, a validation and a start), so whether a node needs a
    connection is decided in one place (:func:`applies`). A node whose
    declaration does not apply is a node whose service declares none: no
    connection is asked of it or refused for it, it is in no requirement,
    and its credential call is refused in words.

    Args:
        provider: The component's provider.
        stored: The component's config as the pipeline stores it.

    Returns:
        The declaration, or None when the service declares none, is unknown,
        or its ``when`` rules the node out.

    Raises:
        ValueError: The service's block breaks a loader rule.
    """
    decl = service_credential(provider)
    if decl is None or not applies(decl, provider, stored):
        return None
    return decl


# ==== The scopes ================================================================


@dataclass(frozen=True)
class NodeScopes:
    """
    One node's scopes, resolved from its config.

    Attributes:
        names: Short names (fixed names and map values): they travel in the
            label, and the node's credential value carries them.
        targets: Names read from the node's config (a collection): never in
            the label; kept on the control, where a start checks them against
            the connection's list (a credential fetch checks them again only
            for a caller other than the control's own).
        per_call: The node's target is chosen per call: it is granted every
            target its connection lists (``targets`` is empty).
    """

    names: Tuple[str, ...] = ()
    targets: Tuple[str, ...] = ()
    per_call: bool = False


#: The rule a field a scope reads breaks when the ``.pipe`` sets it from the environment (spec §2 rule 6).
LITERAL_RULE = 'a scope field must be a literal'


class ScopeFromEnvironment(TaskError):
    """
    A field a scope reads that the ``.pipe`` sets from the environment (rule 6): ``TASK_INVALID_ARGUMENT``.

    Its own class so a validation tells it from the other refusals: it
    refuses the whole pipeline before any keyring is read, as a start does.
    """


def _placeholder(value: Any) -> bool:
    """
    Whether a config value holds a ``${...}`` reference: in the text, or in any text of a list.

    Found with the env resolver's own pattern (:data:`~.pipeline.PLACEHOLDER`),
    so a name outside ``ROCKETRIDE_*``, which the resolver never fills, is one too.
    """
    found = value if isinstance(value, (list, tuple)) else [value]
    return any(isinstance(item, str) and PLACEHOLDER.search(item) for item in found)


def _env_scope_refusal(
    decl: CredentialDecl, values: Mapping[str, Any], node_id: str, env_keys: Iterable[str]
) -> Optional[ScopeFromEnvironment]:
    """
    The rule-6 refusal of a node whose ``.pipe`` sets a field a scope reads from the environment, or None.

    Every field a scope reads (a plain one or a mapped one) is looked at,
    and nothing else of any: the first set from the environment names the
    node and that field, never its value.

    Args:
        decl: The node's declaration.
        values: The node's resolved config, as the ``.pipe`` stores it.
        node_id: The node's id.
        env_keys: The keys the resolved config sets from the environment (``ConfigView.env_keys``).

    Returns:
        The refusal, or None when every field a scope reads is a literal.
    """
    from_env = frozenset(env_keys)
    for scope in decl.scopes:
        # A per-call scope's value takes no part in the grant: it may come from anywhere
        if isinstance(scope, ScopeField) and scope.per_call:
            continue
        if not isinstance(scope, str) and (scope.field in from_env or _placeholder(values.get(scope.field))):
            return ScopeFromEnvironment(
                TaskError.INVALID_ARGUMENT,
                f'Node "{node_id}": {scope.field} is set from the environment, and {LITERAL_RULE}',
                field=node_id,
            )
    return None


def _stored_scope_values(decl: CredentialDecl, provider: str, stored: Mapping[str, Any]) -> Dict[str, Any]:
    """
    Each field a scope reads, by its short name, as the ``.pipe`` stores it: no value validated.

    For a config that does not fit its node's schema (an invalid value in
    any field): read through the schema index, as the resolver walks the
    stored tree before it checks a value, so a ``${...}`` in a scope field is
    seen however the rest of the config is wrong. Every leaf of the field's
    name is read, in any branch.

    Args:
        decl: The node's declaration.
        provider: The component's provider.
        stored: The component's config as the pipeline stores it.

    Returns:
        ``{field: stored value}`` for each field holding one; empty when the node has no schema.
    """
    schema = node_config.node_schema(provider)
    if not isinstance(schema, Mapping):
        return {}
    indexed = _index_schema(dict(schema))
    by_path: Dict[str, Any] = {}
    _flatten_conn_config(dict(stored), '', indexed, by_path, [])
    fields = {
        scope.field
        for scope in decl.scopes
        if not isinstance(scope, str) and not (isinstance(scope, ScopeField) and scope.per_call)
    }
    values: Dict[str, Any] = {}
    for path, leaf in indexed.leaves.items():
        if leaf.name in fields and path in by_path and (leaf.name not in values or _placeholder(by_path[path])):
            values[leaf.name] = by_path[path]
    return values


def env_scope_refusals(nodes: Iterable[Tuple[str, Any, Any]]) -> Dict[str, ScopeFromEnvironment]:
    """
    Rule 6 over a whole pipeline: each node whose ``.pipe`` sets a field a scope reads from the environment.

    The first pass a start and a validation make, before any node's values
    are checked and before any keyring is read, so a scope set from the
    environment anywhere refuses the pipeline as that, whatever else is
    wrong with it (another node's bad target, an empty field, a config that
    does not fit its schema, whose scope fields are then read as stored). A
    node whose block cannot be read is left to the checks after it.

    Args:
        nodes: ``(node id, provider, stored config)`` per component, in pipeline order.

    Returns:
        ``{node id: its refusal}``, in pipeline order; empty when every scope field is a literal.
    """
    refused: Dict[str, ScopeFromEnvironment] = {}
    for node_id, provider, stored in nodes:
        if not isinstance(node_id, str) or not isinstance(provider, str) or node_id in refused:
            continue
        try:
            decl = node_credential(provider, stored)
        except ValueError as exc:
            # The checks after this scan refuse it; never skipped in silence
            warning(declared_wrongly(provider, exc))
            continue
        except Exception:
            continue
        if decl is None or all(isinstance(scope, str) for scope in decl.scopes):
            continue
        config = dict(stored) if isinstance(stored, Mapping) else {}
        try:
            view = node_config.resolve_node_config(provider, config)
            refusal = _env_scope_refusal(decl, view.to_dict(), node_id, view.env_keys)
        except Exception:
            # A config that does not fit its schema: its scope fields as stored
            try:
                refusal = _env_scope_refusal(decl, _stored_scope_values(decl, provider, config), node_id, ())
            except Exception:
                continue
        if refusal is not None:
            refused[node_id] = refusal
    return refused


def node_scopes(
    decl: CredentialDecl, values: Mapping[str, Any], node_id: str, *, env_keys: Iterable[str] = ()
) -> NodeScopes:
    """
    A node's scopes: names in declaration order, targets in declaration order, each without repeats.

    Read from the node's config as the ``.pipe`` stores it, never with an
    environment filled in: a field a scope reads must hold a literal (spec
    §2 rule 6), so the scopes are the same for every caller and every call.

    Args:
        decl: The node's declaration.
        values: The node's resolved config, as the ``.pipe`` stores it (no
            environment filled in).
        node_id: The node's id, for the refusal.
        env_keys: The keys the resolved config sets from the environment
            (``ConfigView.env_keys``).

    Returns:
        The scopes.

    Raises:
        TaskError: TASK_INVALID_ARGUMENT naming the node and the field, never
            its value: a scope field set from the environment
            (:data:`LITERAL_RULE`), one the node's config does not hold or
            holds empty (V2), a target that is not text, that is not one
            plain name (``rules.target_refusal``: a "/", "\\",
            "%", a dot segment or a control character) or that the type's
            scopes field does not take (V3), or a mapped field's value the
            map lists nothing for. Fixed names and map values are short
            names (``[a-z0-9_]``), which that rule always takes.
    """
    names: List[str] = []
    targets: List[str] = []
    from_env = frozenset(env_keys)

    def refuse(message: str) -> TaskError:
        return TaskError(TaskError.INVALID_ARGUMENT, f'Node "{node_id}": {message}', field=node_id)

    # Step 1: every field a scope reads a literal (rule 6), before anything
    # else is read of any of them: one set from the environment would be each
    # caller's own, and refuses the node as that whatever another field holds,
    # so a validation stops every keyring read as a start does
    refusal = _env_scope_refusal(decl, values, node_id, from_env)
    if refusal is not None:
        raise refusal

    per_call = False
    for scope in decl.scopes:
        # A per-call scope: no value read; the grant is the connection's whole list
        if isinstance(scope, ScopeField) and scope.per_call:
            per_call = True
            continue
        # Step 2: a fixed name is itself
        if isinstance(scope, str):
            found, into = [scope], names
        else:
            # Step 3: a value, which the node's config must hold (V2)
            value = values.get(scope.field)
            if value in (None, '', [], ()):
                raise refuse(f"{scope.field} is empty, and the node's credential scope is read from it")
            if isinstance(scope, ScopeMap):
                listed = scope.names_for(value)
                if listed is None:
                    raise refuse(f'{scope.field} holds a value for which the node declares no credential scope')
                found, into = list(listed), names
            else:
                # Step 4: names its type's scopes field can hold (V3)
                found = list(value) if isinstance(value, (list, tuple)) else [value]
                # A login type's database is stripped as its node strips it
                # before login, so the scope is the database the login opens
                if decl.login:
                    found = [name.strip() if isinstance(name, str) else name for name in found]
                if not all(isinstance(name, str) and name for name in found):
                    raise refuse(f'{scope.field} holds a value that is not a name')
                # A target that is not one plain name ("/", "\", "%", a dot
                # segment, a control character: the service could read the
                # path another way) refused here, with the keyring's one
                # message, never later as access no connection gets
                if not all(usable_target(name) for name in found):
                    raise refuse(target_refusal(scope.field))
                # A login type's tiers and databases share one scopes list (E6
                # D1): a database named as a tier would grant that tier too
                if decl.login and any(name in LOGIN_TIERS for name in found):
                    raise refuse(f'{scope.field}: {LOGIN_TIER_REFUSAL}')
                if decl.rule is not None and not all(decl.rule.takes(name) for name in found):
                    raise refuse(f'{scope.field} holds a value a {decl.type} connection cannot allow')
                into = targets
        for name in found:
            if name not in into:
                into.append(name)
    return NodeScopes(tuple(names), tuple(targets), per_call)


# ==== The choice ================================================================


class CredentialMissing(Exception):
    """
    One node a run cannot start: one entry of its ``TASK_AUTH_REQUIRED``.

    Attributes:
        entry: ``{node, type, reason, scopes}``, as the refusal's ``missing``
            lists it. ``scopes`` is what the node still needs: every name
            and target it asks for (:meth:`asking`), or for ``needs
            additional access`` those its connection does not allow, beside
            ``credentialId`` (the connection, which ``rrext_credentials``
            ``allow`` takes). Every scope is a literal of the ``.pipe`` or
            of the node's service (rule 6), never a caller's value.
    """

    def __init__(
        self,
        node_id: str,
        kind: str,
        reason: str,
        *,
        scopes: Optional[Iterable[str]] = None,
        credential_id: Optional[str] = None,
        code: Optional[str] = None,
    ) -> None:
        """
        Args:
            node_id: The node's id.
            kind: The credential type.
            reason: Why, one of the ``REASON_*`` texts.
            scopes: For ``needs additional access``, what the connection does not allow.
            credential_id: For ``needs additional access``, the connection's id.
            code: The reason's code (:data:`REASON_CODES`) when it says more
                than the text does (``disabled``); the text's own otherwise.
                Never in ``entry``: a run's refusal lists what it always has.
        """
        super().__init__(f'{node_id}: {reason}')
        self.code = code or REASON_CODES.get(reason, 'unbound')
        self.entry: Dict[str, Any] = {'node': node_id, 'type': kind, 'reason': reason}
        if scopes is not None:
            self.entry['scopes'] = list(scopes)
        if credential_id is not None:
            self.entry['credentialId'] = credential_id

    def asking(self, scopes: NodeScopes) -> Dict[str, Any]:
        """
        The entry, carrying the node's scopes when it carries none of its own: every entry says what the node needs.

        Args:
            scopes: The node's scopes.

        Returns:
            The entry (a ``needs additional access`` one keeps what its connection does not allow).
        """
        if 'scopes' not in self.entry:
            self.entry['scopes'] = _needs(scopes)
        return self.entry


def _needs(scopes: NodeScopes) -> List[str]:
    """
    Everything a node needs, as a refusal lists it: its names, its targets, and the per-call mark.

    Read from the ``.pipe`` and the node's service alone, never from a row: the list a refusal gives
    anyone who may not see the node's connection.

    Args:
        scopes: The node's scopes.

    Returns:
        The list.
    """
    return [*scopes.names, *scopes.targets, *([PER_CALL_SCOPE] if scopes.per_call else [])]


def _type_label(kind: Any) -> str:
    """
    A credential type's name for people (its ``label``), or the type's own name when it has none or is unknown.

    Args:
        kind: The type's name, as a ``missing`` entry carries it.

    Returns:
        The label.
    """
    try:
        ctype = credential_types().get(kind)
    except Exception:
        ctype = None
    label = getattr(ctype, 'label', None)
    return label if isinstance(label, str) and label.strip() else str(kind)


#: Whose connection a sentence names, by the level that owns it, when the person told may see it.
_LEVEL_OWNER = {'user': 'your', 'team': "your team's", 'org': "the organization's"}

#: Who chose a connection the person told may not see, and whom they ask to change it, by its level.
_LEVEL_CHOOSER = {
    'team': ('your team', "ask that team's admin"),
    'org': ('your organization', 'ask an organization admin'),
}


@dataclass(frozen=True)
class MissingDetail:
    """
    What the sentence of one ``needs additional access`` or per-call entry says beyond its reason.

    Attributes:
        level: Whose row the node's connection is: ``user``, ``team`` or ``org``.
        shown: The person the refusal is told to can view that row (their credentials ``list`` shows it): the
            sentence then says what it lacks. Otherwise it names the level alone.
        tiers: What the row does not allow of the node's names (``read``, ``write``), for a shown row.
        targets: What the row does not list of the node's targets (a database), for a shown row.
        noun: What one of the node's targets is (``database``, ``collection``): its scope field's name in
            words, or ``target`` when it reads more than one field.
    """

    level: str
    shown: bool = False
    tiers: Tuple[str, ...] = ()
    targets: Tuple[str, ...] = ()
    noun: str = 'target'


def unavailable(node_id: str, decl: 'CredentialDecl', scopes: NodeScopes) -> Dict[str, Any]:
    """
    The one entry a refusal gives for a node whose ladder is not the told person's own, whatever it found.

    The same for none chosen, none at all, a choice no longer usable, a connection for another value and
    one that does not allow enough, so no entry tells one from another: the node, its type, the reason
    :data:`REASON_UNAVAILABLE` and everything the node needs, read from the ``.pipe``. No connection id,
    level, name or value.

    Args:
        node_id: The node's id.
        decl: Its declaration.
        scopes: Its scopes.

    Returns:
        The entry.
    """
    return CredentialMissing(node_id, decl.type, REASON_UNAVAILABLE).asking(scopes)


def target_noun(decl: 'CredentialDecl') -> str:
    """
    What one of a node's targets is called in a sentence: its one scope field's name in words.

    A field named ``bucketName`` or ``bucket_name`` reads "bucket name"; a node that reads targets
    from more than one field, or none, reads "target".

    Args:
        decl: The node's declaration.

    Returns:
        The noun, singular and lower case.
    """
    fields = [scope.field for scope in decl.scopes if isinstance(scope, ScopeField)]
    if len(fields) != 1:
        return 'target'
    words = re.sub(r'(?<=[a-z0-9])([A-Z])', r' \1', fields[0]).replace('_', ' ')
    return ' '.join(words.lower().split()) or 'target'


def missing_detail(
    decl: 'CredentialDecl', scopes: NodeScopes, beyond: Iterable[str], level: str, *, shown: bool
) -> MissingDetail:
    """
    The detail of one entry: what the row lacks split into tiers and targets, kept only for a shown row.

    Args:
        decl: The node's declaration.
        scopes: The node's scopes: a missing name among its names is a tier, any other a target.
        beyond: What the row does not allow (:func:`needs_beyond`).
        level: Whose row it is.
        shown: The person told can view the row.

    Returns:
        The detail.
    """
    missing = list(beyond) if shown else []
    return MissingDetail(
        level=level,
        shown=shown,
        tiers=tuple(name for name in missing if name in scopes.names),
        targets=tuple(name for name in missing if name not in scopes.names),
        noun=target_noun(decl),
    )


def _access_text(entry: Mapping[str, Any], detail: MissingDetail) -> str:
    """
    The sentence for a node whose chosen connection does not allow what it needs, or lists no target for it.

    Args:
        entry: The entry (:data:`REASON_NEEDS_ACCESS` or :data:`REASON_LISTS_NOTHING`).
        detail: What may be said of the connection.

    Returns:
        The sentence, which names no place: a client adds where connections are changed.
    """
    label = _type_label(entry['type'])

    # Step 1: a person's own row the one told may not see: nothing of it (a run gives the
    # :func:`unavailable` entry instead; this keeps any other caller to the same words)
    if not detail.shown and detail.level not in _LEVEL_CHOOSER:
        return UNAVAILABLE_TEXT

    # Step 2: a team's or the org's row the one told may not see: its level only
    if not detail.shown:
        chooser, ask = _LEVEL_CHOOSER[detail.level]
        return (
            f'the {label} connection {chooser} chose for it does not allow everything the node needs; '
            f'{ask} to change it, or choose a connection of your own'
        )

    # Step 3: a row they see: what it lacks
    subject = f'{_LEVEL_OWNER.get(detail.level, "the")} {label} connection chosen for it'
    if entry['reason'] == REASON_LISTS_NOTHING:
        return (
            f'{subject} lists no {detail.noun}, and the node uses only the {detail.noun}s its connection lists; '
            'add one to it, or choose another connection'
        )
    lacks = []
    if detail.tiers:
        lacks.append(f'does not allow {", ".join(detail.tiers)}')
    if detail.targets:
        lacks.append(f'does not list {detail.noun} {", ".join(detail.targets)}')
    if len(detail.tiers) + len(detail.targets) > 1:
        fix = 'add them to it, or choose another connection'
    else:
        fix = 'add it to that connection, or choose another'
    return f'{subject} {" and ".join(lacks)}; {fix}'


def missing_text(entry: Mapping[str, Any], detail: Optional[MissingDetail] = None) -> str:
    """
    How one node a run cannot start is named in the refusal's message: ``"<node>" (<type>: <reason>)``.

    The one text the run's ``TASK_AUTH_REQUIRED`` and a validation's error both use. The entry's ``reason`` is
    machine-readable and stays as it is; the sentence says what to do for the two reasons a person fixes by
    choosing or creating a connection, naming the type by its label ("choose a Neo4J connection"), and, with a
    ``detail``, for a chosen connection that does not allow what the node needs: what it lacks when the person
    told can view it, its level alone when they cannot. :data:`REASON_UNAVAILABLE`, the one entry on another
    person's ladder, reads :data:`UNAVAILABLE_TEXT`. It names no place to do it: where connections live differs
    between the web app, VS Code and the desktop.

    Args:
        entry: A ``missing`` entry (:class:`CredentialMissing`).
        detail: For a ``needs additional access`` or per-call entry, what may be said of its connection;
            None leaves its reason as it is.

    Returns:
        The text.
    """
    reason = entry['reason']
    if reason == REASON_NOT_CHOSEN:
        reason = f'{REASON_NOT_CHOSEN}: choose a {_type_label(entry["type"])} connection'
    elif reason == REASON_NONE:
        reason = f'no {_type_label(entry["type"])} connection yet: create one'
    elif reason == REASON_UNAVAILABLE:
        reason = UNAVAILABLE_TEXT
    elif detail is not None and reason in (REASON_NEEDS_ACCESS, REASON_LISTS_NOTHING):
        reason = _access_text(entry, detail)
    return f'"{entry["node"]}" ({entry["type"]}: {reason})'


def _org_of(session: Any) -> str:
    """The org a session acts in ('' for none): its ``organization`` id, a mapping's or an object's."""
    organization = getattr(session, 'organization', None) or {}
    if isinstance(organization, Mapping):
        return str(organization.get('id') or '')
    return str(getattr(organization, 'id', '') or '')


async def levels_seen(told: Any) -> FrozenSet[Tuple[str, str]]:
    """
    The levels whose connections a person's credentials ``list`` shows them: ``(kind, owner id)`` each.

    The ``list`` command's own reach, never a second rule: its caller and its reach are read from the
    person's session by ``CredentialsCommands`` (``_credentials_caller``, ``_credentials_reach``), and
    ``list`` shows exactly the rows of ``_Reach.layers()``: their own, their home team's, each team they
    administer, and their org's. A person with no org, or a reach that cannot be read, sees none, and so
    does a key whose endpoints scope may not send ``rrext_credentials`` at all (``task_conn``'s command
    gate, ``scoped_key_commands``): it can list nothing.

    Args:
        told: The person's session (``AccountInfo``), or None for none.

    Returns:
        The levels, empty for no person.
    """
    if told is None:
        return frozenset()
    # Imported here: cmd_credentials (and task_conn through it) imports this module
    from .commands.cmd_credentials import CredentialsCommands
    from .task_conn import scoped_key_commands

    # A key whose endpoints scope may not send rrext_credentials cannot list anything: the dispatch's own
    # command gate, so a refusal names no connection to it, however its session would reach
    allowed = scoped_key_commands(told)
    if allowed is not None and 'rrext_credentials' not in allowed:
        return frozenset()

    # A stand-in holding the session is enough: account.credential_scope_refusal reads only the connection's
    # _account_info on every account implementation (the open-source base and the hosted one), so it answers
    # this exactly as it answers the person's own credentials list
    class _Session:
        """The person's session as ``rrext_credentials`` reads a connection's, with its own methods."""

        _credentials_caller = CredentialsCommands._credentials_caller
        _credentials_acts_for = CredentialsCommands._credentials_acts_for
        _credentials_reach = CredentialsCommands._credentials_reach

        def __init__(self, info: Any) -> None:
            self._account_info = info

    session = _Session(told)
    try:
        caller = session._credentials_caller()
        reach = await session._credentials_reach(caller)
    except PermissionError:
        return frozenset()
    except Exception as exc:
        # The type only; the refusal then names no connection, which is the safe side
        warning(f'The connections a refusal may name were not read: {type(exc).__name__}')
        return frozenset()
    return frozenset((kind, owner) for kind, owner in reach.layers() if owner)


def needs_beyond(ctype: CredentialType, allowed: Iterable[str], scopes: NodeScopes) -> List[str]:
    """
    What a node needs that its connection does not allow: names first, then targets, each once.

    The node's credential call grants the same intersection; this is the
    run's start saying so first.

    Args:
        ctype: The connection's type; a connection of one with no scopes allows nothing.
        allowed: The connection's scopes.
        scopes: The node's resolved scopes.

    Returns:
        The names and targets beyond the connection, in the node's order.
    """
    allows = allowed_scopes(ctype, allowed)
    beyond: List[str] = []
    for need in scopes.names:
        if need not in allows and need not in beyond:
            beyond.append(need)
    # A target: by name, or by a pattern the connection lists (scopes_admit, the one rule)
    for need in scopes.targets:
        if not scopes_admit(allows, need) and need not in beyond:
            beyond.append(need)
    return beyond


def lists_no_target(ctype: CredentialType, allowed: Iterable[str], scopes: NodeScopes) -> bool:
    """
    Whether a per-call node's connection lists no target at all, so every call would be refused.

    Such a node is granted every target its connection lists; with none, it is refused at start
    (:data:`REASON_LISTS_NOTHING`), never left to fail at each call.

    Args:
        ctype: The connection's type.
        allowed: The connection's scopes.
        scopes: The node's resolved scopes.

    Returns:
        True for a per-call node whose connection lists nothing beyond the names it asks for.
    """
    if not scopes.per_call:
        return False
    return not [scope for scope in allowed_scopes(ctype, allowed) if scope not in scopes.names]


def pipeline_key_for(project_id: Optional[str], publisher: Optional[str] = None) -> str:
    """
    The pipeline its choices and requirements are kept under: the one rule, for a run and a validation alike.

    The first form that applies:

    - A standalone registered or published pipe: its registry name,
      ``<developerId>.<pipeId>``, the same on every rung and every version.
      Only a run that resolved through a deployment names its ``publisher``
      (:func:`pipeline_key`).
    - Any other pipeline: ``dev:<project id>/<pipeline source path>``, one
      person's unpublished work. No source path reaches the server (a client
      sends the parsed pipeline, not where it came from), so the form is
      ``dev:<project id>`` until one does.

    A run for an app (a spec call naming ``appId``) keys as any other
    unpublished run: the app id is the caller's word, checked only for its
    grammar, and the pipeline is the body the caller sent, so keying on the
    app would let any member who names an app run their own pipeline on the
    choices made for the app's. An app's own key (:func:`app_key_for`) is
    given only to a run of the app's pipe the server loaded itself, from a
    version it serves the caller (:func:`pipeline_key`, R252).

    One function for both ends: a control's run reads its choices under it
    and ``rrext_validate`` records a pipeline's requirements under it, so the
    agent ``rrext_credentials`` ``agents`` lists is the one the run reads.
    The display name is never part of a key, so a rename keeps every choice.
    A key longer than a keyring keeps (:data:`MAX_PIPELINE_KEY`) is refused
    where the credentials are resolved, before any keyring is read.

    Args:
        project_id: The pipeline's project id.
        publisher: The developer id a deployment resolved the pipe under;
            None for every run that did not resolve through one.

    Returns:
        The key.
    """
    if publisher:
        return f'{publisher}.{project_id}'
    return f'{DEV_KEY_PREFIX}{project_id}'


def app_key_for(app_id: str, project_id: Optional[str]) -> str:
    """
    The key an app's OWN pipe keeps its choices and requirements under: ``app:<appId>/<project id>`` (R252).

    Only for a pipe the server loaded from a version of the app it serves
    the caller (a control's ``by_reference``; a validation of the same
    ``app`` form), never for a body a caller sent naming the app
    (:func:`pipeline_key_for` says why). The same on every version of the
    app, so a redeploy keeps every choice. Like a published pipeline's key
    it is the org's: its requirements are recorded for nobody and every
    member of the org is shown them (:func:`is_dev_key` is False for it).
    A key longer than a keyring keeps is refused as any other
    (:func:`overlong_key`).

    Args:
        app_id: The app's registry name.
        project_id: The pipe's project id.

    Returns:
        The key.
    """
    return f'{APP_KEY_PREFIX}{app_id}/{project_id}'


def overlong_key(key: str) -> Optional[str]:
    """
    Why no choice can be kept under a key: longer than a keyring keeps (:data:`MAX_PIPELINE_KEY`).

    One text for a run's refusal and a validation's, both made before any keyring is read.

    Args:
        key: A pipeline key (:func:`pipeline_key_for`).

    Returns:
        The refusal's text, or None for a key a keyring keeps.
    """
    if len(key) <= MAX_PIPELINE_KEY:
        return None
    return (
        f"The pipeline's project id makes a key of {len(key)} characters for its connection choices, "
        f'longer than the {MAX_PIPELINE_KEY} a keyring keeps: use a shorter project id'
    )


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
    The key a control's run reads its choices under: :func:`pipeline_key_for` for the control.

    A control's pipe is a publication when it runs one (``run_kind``
    ``deploy``: it resolved through a deployment, under ``developer_id``).
    A control the server's resolver marked by-reference (``by_reference``,
    set on the trusted side only, R252) runs the app's own pipe and keys
    by the app (:func:`app_key_for`); any other control's ``app_id`` never
    takes part (:func:`pipeline_key_for` says why).

    Args:
        control: The control.

    Returns:
        The key.
    """
    if control.by_reference is not None:
        return app_key_for(control.by_reference.app_id, control.project_id)
    publisher = control.developer_id if control.run_kind == 'deploy' else None
    return pipeline_key_for(control.project_id, publisher)


async def select_account(control: 'TaskControl', node_id: str, decl: CredentialDecl) -> AccountRef:
    """
    The keyring row one node of a control runs on: :func:`ladder_account` for the control's person.

    The person is the control's user (the caller, or the publisher of an
    unattended ``@me`` run); the team is the environment's team layer (the
    caller's home team; a run with no caller: the publication's team).

    Args:
        control: The control, its caller and pipeline set.
        node_id: The node's id.
        decl: The node's declaration.

    Returns:
        The row.

    Raises:
        CredentialMissing: No level chose a usable row, a server with no keyring included.
    """
    return await ladder_account(
        org_id=control.orgId,
        user_id=control.userId,
        team_id=control.env_team,
        key=pipeline_key(control),
        node_id=node_id,
        decl=decl,
    )


async def ladder_account(
    *, org_id: str, user_id: Optional[str], team_id: Optional[str], key: str, node_id: str, decl: CredentialDecl
) -> AccountRef:
    """
    The keyring row one node runs on for one person: the one function that decides it.

    The ladder: the person's own choice for this node, else their home
    team's, else the org's; a level the person has none of (no person, no
    team) is left out. Each level chooses only among its own rows (the
    keyring refuses any other when the choice is kept), and nothing is
    chosen for anyone: no automatic choice of an only row, none borrowed
    from another node. The first level that chose decides: a choice whose
    row is gone, disabled or of another type is that level's to change,
    never passed over for a lower level's behind its back, so the node is
    one entry of the run's refusal. A run (:func:`select_account`) and a
    validation (:func:`check_credentials`) walk it alike.

    Args:
        org_id: The org.
        user_id: The person, or None for a run with no person.
        team_id: Their home team (a run with no caller: the publication's team), or None.
        key: The pipeline's key (:func:`pipeline_key`).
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
    ladder = [(kind, owner) for kind, owner in (('user', user_id), ('team', team_id), ('org', org_id)) if owner]

    def walk() -> AccountRef:
        # Step 1: the first level that chose a row for this node
        for kind, owner in ladder:
            row_id = backend.choice(org_id=org_id, owner_kind=kind, owner_id=owner, pipeline_key=key, node_id=node_id)
            if row_id is None:
                continue
            ref = backend.get(row_id)
            if ref is None:
                # Gone or no longer active: one text for the run, the code says which kind
                raise CredentialMissing(node_id, decl.type, REASON_CHOICE_UNUSABLE, code='disabled')
            if ref.scope != kind or ref.provider != decl.type:
                raise CredentialMissing(node_id, decl.type, REASON_CHOICE_UNUSABLE)
            return ref

        # Step 2: no level chose. Whether any connection of the type is open
        # to the person tells the two refusals apart: choose one, or add one
        usable = backend.usable(org_id=org_id, user_id=user_id or None, team_id=team_id or None, provider=decl.type)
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
        # A per-call node needs "any target its connection lists" (PER_CALL_SCOPE)
        'scopes': [*scopes.names, *scopes.targets, *([PER_CALL_SCOPE] if scopes.per_call else [])],
        'title': _display(title),
        'pipeline': _display(pipeline),
    }


def _display(value: Any) -> str:
    """A display name as a requirement keeps it: printable text of at most 256 characters, else ``''``."""
    if not isinstance(value, str):
        return ''
    value = value.strip()[:256]
    return value if value.isprintable() else ''


def declared_wrongly(provider: str, error: Exception) -> str:
    """The one text for a node whose services.json breaks a loader rule (spec §6, V1), a run's and a validation's."""
    return f'The services.json of {provider} declares its credential wrongly: {error}'


def read_scopes(decl: CredentialDecl, provider: str, stored: Mapping[str, Any], node_id: str) -> NodeScopes:
    """
    A node's scopes from its config as the ``.pipe`` stores it, resolved as the node resolves it, no environment filled in.

    The one reading a run, a validation and the requirements make: the
    resolved view says which keys the ``.pipe`` sets from the environment
    (``env_keys``), and :func:`node_scopes` refuses a scope field among them.

    Args:
        decl: The node's declaration.
        provider: The component's provider.
        stored: The component's config as the pipeline stores it.
        node_id: The node's id.

    Returns:
        The scopes: literals of the ``.pipe`` and of the node's service only.

    Raises:
        ConfigError: The config does not fit the node's schema.
        TaskError: TASK_INVALID_ARGUMENT, as :func:`node_scopes` refuses.
    """
    view = node_config.resolve_node_config(provider, dict(stored))
    return node_scopes(decl, view.to_dict(), node_id, env_keys=view.env_keys)


def pipeline_requirements(pipeline: Mapping[str, Any]) -> List[Dict[str, Any]]:
    """
    The requirements of a pipeline as submitted (``rrext_validate``): one per node whose service declares a credential.

    A node whose declaration does not apply to it (``when``,
    :func:`node_credential`) needs none and is not listed.

    Read on the server's loop, as :func:`resolve_credentials` reads a
    control's, from the ``.pipe`` alone: a scope field is a literal (rule 6),
    so no caller's environment is read. A node whose declaration or config
    cannot be read yet (a pipeline being edited, a scope field set from the
    environment, which the validation refuses) is recorded with the scopes
    that can: its fixed names, or none.

    Args:
        pipeline: The pipeline, ``components`` each with its stored ``config``.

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
        stored = component.get('config')
        try:
            decl = node_credential(provider, stored)
        except ValueError as exc:
            # No requirement can be read from it: said in the validation's and the start's words
            warning(declared_wrongly(provider, exc))
            continue
        if decl is None:
            continue
        try:
            scopes = read_scopes(decl, provider, stored if isinstance(stored, dict) else {}, node_id)
        except Exception:
            # A config that does not resolve yet: the type is still what the node needs
            scopes = NodeScopes(tuple(scope for scope in decl.scopes if isinstance(scope, str)))
        found[node_id] = requirement(node_id, decl, scopes, component.get('name'), pipeline.get('name'))
    return list(found.values())


async def record_requirements(
    org_id: str, key: str, nodes: List[Dict[str, Any]], user_id: Any = None, served_org: str = ''
) -> None:
    """
    Record a pipeline's requirements in the keyring, when they differ from what it holds.

    Read first, so a run of a pipeline that did not change writes nothing:
    the same nodes, in the same order, needing the same. Never raises: the
    requirements are what the Agent Connections screens list, and neither a
    run nor a validation fails over them.

    A dev pipeline's (:func:`is_dev_key`) are recorded for the person
    (``recorded_by``), beside any another person recorded for the same key,
    and ``rrext_credentials`` ``agents`` shows them to that person alone;
    with no person they are not recorded, since nobody would be shown them.
    A published pipeline's, and an app's own pipe's (:func:`app_key_for`),
    are NOT written here (R76 gap 1, R301): they are the org's, a function of
    the versions actually served, which ``served_requirements`` recomputes
    whole on every serve change. A run or validation of such a key asks for
    that recompute once per key per process (bounded, never failing the
    run), so a key published before this server has rows and an older
    server's run-written rows are replaced. A run of an old version never
    replaces the org's rows (R301).

    Args:
        org_id: The org; with none, nothing is recorded.
        key: The pipeline's key (:func:`pipeline_key`).
        nodes: Its requirements (:func:`requirement`), in pipeline order;
            none removes what was recorded. Read for a dev key only.
        user_id: The person who validated or ran the pipeline; read only for a dev key.
        served_org: The org that PUBLISHES a published key, when it is not the
            run's own (a member of org B running org A's public pipe: the
            deployment's org). Its served versions are read there, and the
            rows written for ``org_id`` (review M1). Empty: the run's own org.
    """
    backend = keyring_backend()
    if backend is None or not org_id:
        return
    if not is_dev_key(key):
        from .served_requirements import on_run

        try:
            await on_run(org_id, key, served_org)
        except Exception as exc:
            # The type only: a keyring's error may name a row
            warning(f'The requirements of {key!r} were not recomputed: {type(exc).__name__}')
        return
    if not isinstance(user_id, str) or not user_id:
        return
    recorder: Optional[str] = user_id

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


# ==== The validation ============================================================


#: A validation's warning when the keyring did not answer a lookup: the
#: connections were not all checked, which a reply with no finding would not say
KEYRING_SILENT = 'Connections could not be checked: the keyring did not answer'


@dataclass
class CredentialCheck:
    """
    What a validation's credential checks found (:func:`check_credentials`).

    Attributes:
        errors: Error entries as validation lists them, ``{id, message}``:
            the node's id and why, the run's own text.
        warnings: Warning entries as validation lists them, ``{message}``:
            :data:`KEYRING_SILENT` when a lookup failed.
        from_env: A field a scope reads is set from the environment (rule
            6): the whole pipeline is refused before any keyring is read, so
            no connection was looked up and no requirement may be recorded.
        bindings: One entry per node whose service needs a credential, in
            the pipeline's order (R344 group 4a): ``{id, provider, type,
            status}``, ``status`` one of ``bound``, ``unbound``,
            ``insufficient`` or ``unchecked``. A bound or insufficient one
            adds ``level`` (``user``, ``team``, ``org``) and ``connection``
            ``{id, name}`` when the caller may see it, and an insufficient one
            ``missing``, what the node still needs (what the connection lacks
            when ``connection`` is named, else everything the node needs); an unbound or unchecked one
            adds ``reason``, a code of :data:`BINDING_REASONS`, and
            ``message``, a sentence. Only what the caller may already list:
            ``connection`` only for a row their own credentials ``list``
            shows them (a team reached as their dev team may not be), and
            otherwise ``missing`` is everything the node needs, never what
            the row lacks; the scopes are literals of their own ``.pipe``.
    """

    errors: List[Dict[str, Any]] = field(default_factory=list)
    warnings: List[Dict[str, Any]] = field(default_factory=list)
    from_env: bool = False
    bindings: List[Dict[str, Any]] = field(default_factory=list)


async def check_credentials(
    components: Iterable[Any],
    *,
    org_id: str = '',
    user_id: str = '',
    team_id: str = '',
    key: str = '',
    current: Callable[[], bool] = lambda: True,
    single: bool = False,
    unchecked: Optional[str] = None,
    told: Any = None,
) -> CredentialCheck:
    """
    A validation's credential checks, for the person validating (spec §6): what a run of theirs would refuse.

    From the ``.pipe`` and the services alone: first every node's scope
    fields, for one set from the environment (rule 6, as a start looks
    first: :func:`env_scope_refusals`); then for each other node whose
    service declares a credential: its block well formed (V1); each field a
    scope reads non-empty (V2) and a value its type's scopes
    field takes (V3); its id and scope names ones a label carries (a run's
    egress label refuses any other). Then, for a person in an org and a
    pipeline with a key, and only when no scope field is set from the
    environment (rule 6 refuses the pipeline before any keyring read, as a
    start does): the connection their ladder gives each node (V4: "no
    connection chosen" and the run's other reasons) and whether it allows
    what the node needs ("needs additional access", with what is missing).
    Each is refused with the run's own text. A keyring that does not answer
    stops the lookups and adds a warning (:data:`KEYRING_SILENT`), the
    findings of the lookups made before it kept. A component whose config
    does not fit its schema is the config check's error, not repeated here.
    V5 (an OAuth type's grant) and V6 (whether a named target exists) are
    not made yet.

    Args:
        components: The pipeline's components as submitted, the environment not filled in.
        org_id: The person's org; '' makes no keyring check.
        user_id: The person; '' makes no keyring check.
        team_id: Their home team, the ladder's team level ('' for none).
        key: The key the pipeline's run reads its choices under (:func:`pipeline_key`); '' makes no keyring check.
        current: Whether the session is still that person's, asked before
            and after each keyring lookup: once it is not, no lookup is
            made and none's result is answered, only the checks of the
            ``.pipe`` alone.
        single: The single-component form is validated (its ``credentials``
            entries say ``single_component`` when no key is given).
        unchecked: Why no keyring is looked up at all, when the caller
            knows better than the arguments do (``session_changed``).
        told: The validating person's session (``AccountInfo``): a chosen
            connection their credentials ``list`` does not show them
            (:func:`levels_seen`: a team reached as their dev team, which
            they neither have as home nor administer) is named by its level
            alone, its entry with no ``connection`` and ``missing`` the
            node's whole needs. None: no person, so no connection is named
            (fail closed); a validation always passes the validating session.

    Returns:
        The errors, the warnings, whether a scope field is set from the
        environment, and each credentialed node's binding (``bindings``:
        what the run would find, or why it was not looked up). The errors
        and the warnings are the same with or without the bindings.
    """
    check = CredentialCheck()
    errors = check.errors
    # Each readable node with the entry its lookup's result goes to: its own, or, for a
    # second component of an id, one the answer never holds (so it cannot reach the first's)
    readable: List[Tuple[str, CredentialDecl, NodeScopes, Mapping[str, Any], Dict[str, Any]]] = []
    listed = [component for component in components if isinstance(component, Mapping)]
    entries: Dict[str, Dict[str, Any]] = {}

    def binding(node_id: str, provider: str, decl: CredentialDecl) -> Dict[str, Any]:
        """A node's ``credentials`` entry, in the pipeline's order; not looked up until Step 4 says otherwise."""
        entry: Dict[str, Any] = {'id': node_id, 'provider': provider, 'type': decl.type}
        _unchecked(entry, 'node_error')
        check.bindings.append(entry)
        entries[node_id] = entry
        return entry

    # Step 0: rule 6 over the whole pipeline first, as a start makes it: a
    # scope field any node sets from the environment refuses the pipeline as
    # that, ahead of every other node's checks, and no keyring is read
    refused = env_scope_refusals(
        (component.get('id'), component.get('provider'), component.get('config')) for component in listed
    )
    check.from_env = bool(refused)
    errors.extend({'id': node_id, 'message': str(refusal)} for node_id, refusal in refused.items())

    for component in listed:
        node_id, provider = component.get('id'), component.get('provider')
        if not isinstance(node_id, str) or not node_id or not isinstance(provider, str) or not provider:
            continue
        if node_id in refused:
            # Refused for a scope set from the environment (rule 6); its entry, if its
            # service needs a credential, says so, with no error beyond rule 6's
            try:
                decl = node_credential(provider, component.get('config'))
            except ValueError:
                decl = None
            if decl is not None and node_id not in entries:
                _unchecked(binding(node_id, provider, decl), 'scope_from_environment')
            continue

        # Step 1: the block (V1), when it applies to this node (``when``)
        try:
            decl = node_credential(provider, component.get('config'))
        except ValueError as exc:
            errors.append({'id': node_id, 'message': declared_wrongly(provider, exc)})
            continue
        if decl is None:
            continue
        if node_id in entries:
            # A second component of the same id (the engine's structural error names
            # it): its own checks still run, so the errors are what they always were,
            # and the answer keeps one entry per id, the first's, which this one's
            # lookup never writes to (R357)
            entry = {'id': node_id, 'provider': provider, 'type': decl.type}
        else:
            entry = binding(node_id, provider, decl)

        # Step 2: its scopes from the .pipe: literal, non-empty, taken by the type (rule 6, V2, V3)
        stored = component.get('config')
        if stored is not None and not isinstance(stored, Mapping):
            continue
        try:
            scopes = read_scopes(decl, provider, stored or {}, node_id)
        except ScopeFromEnvironment as exc:
            # The scan above finds these first; never counted as another refusal
            check.from_env = True
            errors.append({'id': node_id, 'message': str(exc)})
            continue
        except TaskError as exc:
            errors.append({'id': node_id, 'message': str(exc)})
            continue
        except Exception:
            # A config that does not fit its schema: the config check's error
            continue

        # Step 3: an id a run's address refuses (one dot-free segment) is the
        # conversion's to refuse, in its own words; its connection is never looked up
        if not SEGMENT_PATTERN.fullmatch(node_id):
            continue

        readable.append((node_id, decl, scopes, stored or {}, entry))

    # Step 4: the person's connection for each node, and what it allows (V4):
    # only for a person in an org, of a pipeline whose run has a key to read
    # under, and none at all when a scope field is set from the environment
    # (rule 6 refuses the whole pipeline before any keyring is read). A key
    # longer than a keyring keeps is the run's refusal, on each node that
    # needs a connection, and no keyring is read under it either
    def none_looked_up(code: str) -> CredentialCheck:
        """Every looked-for node's entry says why no connection was looked up; the check as it stands."""
        for *_, entry in readable:
            _unchecked(entry, code)
        return check

    if unchecked:
        return none_looked_up(unchecked)
    if check.from_env:
        return none_looked_up('scope_from_environment')
    if not (org_id and user_id):
        return none_looked_up('signed_out')
    if not key:
        return none_looked_up('single_component' if single else 'no_project_id')
    overlong = overlong_key(key)
    if overlong:
        errors.extend({'id': node_id, 'message': overlong} for node_id, *_ in readable)
        return none_looked_up('pipeline_key_too_long')
    types = credential_types()
    found: List[Dict[str, Any]] = []
    # What each lookup found, by its place in readable, for that lookup's own entry: kept
    # apart until the end, so a session that changed meanwhile is answered none of it, as
    # the errors are not
    looked: Dict[int, Dict[str, Any]] = {}
    silent = False
    # The levels the validating person's own list shows: a connection of any other is named by its level alone
    seen = await levels_seen(told)
    owners = {'user': user_id, 'team': team_id, 'org': org_id}
    for index, (node_id, decl, scopes, stored, _entry) in enumerate(readable):
        # Each lookup awaits the keyring, so the session may be replaced
        # meanwhile: none is made, and none answered, once it is not this
        # person's (the last node's included); what the lookups found is dropped
        if not current():
            return none_looked_up('session_changed')
        try:
            account = await ladder_account(
                org_id=org_id, user_id=user_id, team_id=team_id or None, key=key, node_id=node_id, decl=decl
            )
        except CredentialMissing as exc:
            if not current():
                return none_looked_up('session_changed')
            message = f'The pipeline needs a credential for {missing_text(exc.entry)}'
            found.append({'id': node_id, 'message': message})
            looked[index] = {'status': 'unbound', 'reason': exc.code, 'message': message}
            continue
        except Exception as exc:
            # A keyring that cannot answer makes no more of these checks: a
            # validation does not fail over it, and says the connections were
            # not all checked. The type only: its error may name a row
            warning(f'The connections of a validated pipeline were not checked: {type(exc).__name__}')
            silent = True
            break
        if not current():
            return none_looked_up('session_changed')
        ctype = types.get(decl.type)
        # The level is whose row it is, the level that chose it (each chooses only among its own);
        # the connection is named only to a person whose own list shows it
        shown = (account.scope, owners.get(account.scope, '')) in seen
        chosen: Dict[str, Any] = {'level': account.scope}
        if shown:
            chosen['connection'] = {'id': account.row_id, 'name': account.name}
        # A connection other than the one the config names (``matches``, R344 A2): the start's own
        # refusal, which names the connection and its value only to a person who can view it
        mismatch = match_problem(node_id, decl, account, stored, shown=shown)
        if mismatch is not None:
            found.append({'id': node_id, 'message': mismatch})
            looked[index] = {'status': 'unbound', **chosen, 'reason': 'connection_mismatch', 'message': mismatch}
            continue
        # A per-call node whose connection lists no target of its own: unbound for that
        # reason (the start's refusal), never "insufficient", since it has no targets to miss.
        # Only for a row the person can view: for one they cannot, whether it lists a target is
        # the row's to keep, so it is answered as any hidden row short of the node's needs below
        nothing = ctype is not None and lists_no_target(ctype, account.scopes, scopes)
        if shown and nothing:
            entry = CredentialMissing(node_id, decl.type, REASON_LISTS_NOTHING, scopes=[PER_CALL_SCOPE]).entry
            detail = missing_detail(decl, scopes, (), account.scope, shown=shown)
            message = f'The pipeline needs a credential for {missing_text(entry, detail)}'
            found.append({'id': node_id, 'message': message})
            looked[index] = {
                'status': 'unbound',
                **chosen,
                'reason': REASON_CODES[REASON_LISTS_NOTHING],
                'message': message,
            }
            continue
        beyond = needs_beyond(ctype, account.scopes, scopes) if ctype is not None else []
        # A hidden row that lists no target joins here too (``nothing``), told as one short of the node's needs
        if beyond or nothing:
            entry = CredentialMissing(node_id, decl.type, REASON_NEEDS_ACCESS, scopes=beyond).entry
            detail = missing_detail(decl, scopes, beyond, account.scope, shown=shown)
            found.append(
                {'id': node_id, 'message': f'The pipeline needs a credential for {missing_text(entry, detail)}'}
            )
            # What the row lacks only to a person who can view it; to anyone else, all the node needs
            missing = list(beyond) if shown else _needs(scopes)
            looked[index] = {'status': 'insufficient', **chosen, 'missing': missing}
        else:
            looked[index] = {'status': 'bound', **chosen}
    # Every way out, a keyring that failed included: what the lookups found,
    # and that one failed, is answered only while the session is still this person's
    if not current():
        return none_looked_up('session_changed')
    errors.extend(found)
    if silent:
        check.warnings.append({'message': KEYRING_SILENT})
    for index, (*_, entry) in enumerate(readable):
        if index in looked:
            for stale in ('reason', 'message'):
                entry.pop(stale, None)
            entry.update(looked[index])
        else:
            _unchecked(entry, 'keyring_silent')
    return check


# ==== The control's credentials =================================================


@dataclass(frozen=True)
class NodeCredential:
    """
    One credentialed node's resolution, kept on its control as one unit (``TaskControl.credentials``).

    The credential fetch (``node_credentials``) reads it. The row, its scopes
    and the value are one record, replaced whole with the map that holds it, so a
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


#: A connection-field placeholder of a pinned endpoint key (``task_convert.STATE_KEY_FIELD``).
_STATE_FIELD = re.compile(r'\{=([^{}|]+)\}')

#: The connection fields a pinned endpoint key may hold: the S3 access key ID, which the old key held and every
#: object URL showed. A pin naming any other field gives no key: the pin is in the node's config, which a pipe's
#: author can write, so it is held to the rule the conversion writes it by (``legacy.stateKey``)
_STATE_FIELDS = frozenset({'accessKeyId'})


def _plain_field(type_name: str, name: str) -> bool:
    """
    Whether ``name`` is a field of the credential type, declared without ``"secret": true``.

    Args:
        type_name: The credential type.
        name: The field's path or short name.

    Returns:
        True for a declared plain field; False for a secret one, an unknown one, or an unknown type.
    """
    resolved = load_credential_types().get(type_name)
    if not isinstance(resolved, Mapping):
        return False
    found: List[Mapping[str, Any]] = []
    pending = list(resolved.get('properties') or [])
    while pending:
        prop = pending.pop()
        if not isinstance(prop, Mapping):
            continue
        if name in (prop.get('path'), prop.get('name')):
            found.append(prop)
        pending.extend(prop.get('properties') or [])
        branches = prop.get('enum')
        if isinstance(branches, Mapping):
            for branch in branches.values():
                if isinstance(branch, Mapping):
                    pending.extend(branch.get('properties') or [])
    return bool(found) and not any(prop.get('secret') is True for prop in found)


#: The connection field a converted store node's connection keeps its store's address in.
_STORE_FIELD = 'endpoint'


def fill_state_key(pin: Any, account: AccountRef, rule: Any) -> Optional[str]:
    """
    The old endpoint key a converted store node runs with, from its pin and its run's connection (O14/A9).

    The conversion pinned the node's OLD endpoint key (``task_convert``
    ``_Component.state_key``), which named the node's delta state and the
    authority of every object URL it produced. The pin holds while the run's
    connection is for the store the key belongs to: the host (and a port
    other than 80 or 443, and a base path: ``task_convert.store_pattern``,
    the one normalisation both sides use) of the connection's store (its
    ``endpoint`` field, else its saved origin) matches one of the pin's
    ``store`` patterns, exactly or as a ``.suffix``; on AWS's own domains a
    suffix holds only for an S3 service endpoint (``task_convert.store_holds``).
    A connection for another store gets no key, so the node keys by its
    connection and scans in full once, as a change of the old url did.

    A ``{=field}`` placeholder is filled from the connection's fields. THE
    ONE EXCEPTION to "the engine never sees the connection": the S3 key held
    the pipe's access key ID, so the key the engine gets holds the
    connection's accessKeyId, a PLAIN field of the type, exactly what the
    engine held and what every object URL showed before the conversion.
    Nothing else of the connection goes with it: a placeholder naming any
    other field (:data:`_STATE_FIELDS`), or a field the type declares
    ``"secret": true``, is never filled, and the pin then gives no key.

    The pin itself must be one the conversion makes (:func:`~.task_convert.converter_pin`
    against the node's own ``legacy.stateKey`` rule): it sits in the node's
    config, which a pipe's author can write, and the key it fills is the
    endpoint's subkey: the authority of every object URL the node makes and
    the service's ``key`` (``IServiceEndpoint::getConfig``). The converted
    store nodes (objstore, azure) declare no ``sync`` capability, so the
    engine never opens its key store under that subkey (endpoint.cpp, only
    for SYNC endpoints): a key reaches no state another caller holds. A pin
    of the author's own making (another store's key, store patterns wider
    than the key's own store) still gives no key, and a log line says so.

    A pin with no ``store`` was kept from a ``${ROCKETRIDE_*}`` variable
    (``task_convert._Component.state_key_deferred``). It arrives filled by
    the run's own substitution, as every node's config is, and its store is
    the one the rule makes from that key (``task_convert.pin_store``): while
    the variable holds the value the old node ran with, the key is the old
    one; an unset variable gives no key.

    Args:
        pin: The node's pin as the run filled it: ``{"key": template, "store": [patterns]}``,
            or ``{"key": template}`` for one kept from a variable.
        account: The keyring row the node runs on (its non-secret fields only).
        rule: The node's ``legacy.stateKey`` rule (``task_convert.state_key_rule``).

    Returns:
        The key, or None when the pin is malformed or not one the conversion
        makes, the connection is for another store, or a placeholder names a field that is not the access
        key ID, or is secret, unknown or empty.
    """
    if not isinstance(pin, Mapping):
        return None
    template = pin.get('key')
    if not isinstance(template, str) or not template:
        return None
    # A pin kept from a variable (no store) reaches here as the run's own substitution filled it
    # (TaskControl.caller_config): a reference still in it names a variable this run does not set
    if '${' in template:
        warning('A stored endpoint key pin names a variable this run does not set; the node keys by its connection')
        return None
    from .task_convert import PIN_NOT_CONVERTERS, pin_store

    patterns = pin_store(rule, pin)
    if patterns is None:
        warning(PIN_NOT_CONVERTERS)
        return None

    # Step 1: the store the key belongs to: the connection's endpoint field (both converted
    # store types, s3 and azure_blob, keep their address there), else its saved origin
    from .task_convert import store_holds, store_pattern

    endpoint = (account.fields or {}).get(_STORE_FIELD)
    address = endpoint.strip() if isinstance(endpoint, str) and endpoint.strip() else (account.origin or '')
    store = store_pattern(address)
    if not store or not any(store_holds(store, pattern) for pattern in patterns):
        return None

    # Step 2: the connection's plain fields the key holds; a secret one never
    missing = False

    def fill(match: 're.Match[str]') -> str:
        nonlocal missing
        name = match.group(1)
        allowed = name in _STATE_FIELDS and _plain_field(account.provider, name)
        value = account.fields.get(name) if allowed else None
        if not isinstance(value, str) or not value:
            missing = True
            return ''
        return value

    key = _STATE_FIELD.sub(fill, template)
    return None if missing else key


async def connection_id_of(row_id: str) -> Optional[str]:
    """
    The id of the connection a node runs on, as its resolved value carries it (R377); None with no keyring able to say.

    The keyring computes it (``KeyringBackend.connection_id``: an HMAC of the
    row's id under a key derived from the keyring's own master key: the OSS
    file keyring's ``credentials.key``, the hosted keyring's master key), so it
    is the same across the row's edits and key rotations, different for two
    rows holding one key, and tells a node nothing that reaches another
    connection or org. It travels only in the node's own config entry
    (``credential``), never in an event.

    Args:
        row_id: The keyring row the node runs on.

    Returns:
        32 hex digits, or None when no keyring runs or it offers no ids.
    """
    backend = keyring_backend()
    method = getattr(backend, 'connection_id', None) if backend is not None else None
    if method is None:
        return None
    # A file keyring reads its key file: off the event loop
    return await asyncio.get_running_loop().run_in_executor(None, method, row_id)


async def resolve_credentials(control: 'TaskControl', told: Any = None, *, record: bool = True) -> None:
    """
    Resolve every node with a credential: its keyring row, its scopes and the value its config carries (spec §5).

    Sets ``control.credentials`` (``{node id: NodeCredential}``) to a new
    dict in one assignment, so a reader never sees it half built nor one node's row beside another spec's
    scopes. Every node no level chose a row for, and every node whose needs
    its connection does not allow, is named in one refusal. What each node
    needs is recorded as the pipeline's requirements first
    (:func:`record_requirements`), so a refused run's nodes can be chosen for.

    The refusal names a node's connection only to a person who can view it:
    ``told``, when their own credentials ``list`` shows its row
    (:func:`levels_seen`) and the ladder walked is their own. Then its entry
    carries ``credentialId`` and, in ``scopes``, what the row lacks, and its
    sentence says so (a connection for another value: both values and its
    name). A team's or the org's row they cannot view (their dev team), or
    on a run no one is told of, is named by its level alone: no
    ``credentialId``, and in ``scopes`` the node's whole needs from the
    ``.pipe``, never anything of the row.

    On another person's ladder (a restart by someone other than the run's
    person), every outcome is ONE entry (:func:`unavailable`): none chosen,
    none at all, a choice no longer usable, a connection for another value,
    and one that does not allow enough read the same, in the same
    ``TASK_AUTH_REQUIRED``, so none tells whether that person holds or chose
    a connection. A run no one is told of gives the same entry for the three
    outcomes with no usable choice, and for a person's own row. A server
    with no keyring says so to anyone.

    Args:
        control: The control, its env, config and caller set.
        told: The person the refusal goes to (``AccountInfo``): the caller
            on a start, the restarting person on a restart; None for a run
            no person is told of as it starts (a run-now, a schedule).
        record: Whether the pipeline's needs are recorded as its requirements
            (:func:`record_requirements`). False for another person's restart
            of the run's own pipeline: its requirements cannot change, and a
            restart refused later (the run's person restarted it meanwhile)
            must leave the person's requirements as they are.

    Raises:
        TaskError: TASK_INVALID_ARGUMENT for a pipeline that writes the
            reserved ``credential`` key, a scope field the ``.pipe`` sets
            from the environment (``a scope field must be a literal``,
            :class:`ScopeFromEnvironment`: looked for in every node first,
            before any node's values are checked and any keyring is read),
            or a scope its node's config cannot give; TASK_AUTH_REQUIRED (``missing``: ``{node,
            type, reason, scopes}`` per node, and ``credentialId`` for one
            that needs additional access whose connection the person told
            can view) for the nodes that cannot run.
        ValueError: A ``credentials`` block that breaks a loader rule, or a type the server does not know.
    """
    credentials: Dict[str, NodeCredential] = {}
    missing: List[Dict[str, Any]] = []
    # The sentence's detail of each entry that has one, by its place in missing
    details: Dict[int, MissingDetail] = {}
    # The ladder walked is someone else's when the person told is not the run's person; it is the
    # told person's own only when someone is told and is that person IN the run's org. The same person
    # signed into another org (a user-owned run's access survives an org switch) lists that org's
    # connections, never the run's org's, so to them it is another's ladder too
    others = told is not None and (
        str(getattr(told, 'userId', '') or '') != str(control.userId or '') or _org_of(told) != str(control.orgId or '')
    )
    own = told is not None and not others
    owners = {'user': control.userId, 'team': control.env_team, 'org': control.orgId}
    seen: Optional[FrozenSet[Tuple[str, str]]] = None
    needs: List[Dict[str, Any]] = []
    resolved_nodes: List[Tuple[str, CredentialDecl, NodeScopes, Dict[str, Any], Dict[str, Any]]] = []
    types = credential_types()
    components = control.index_map.order((control.pipeline or {}).get('components', []) or [])

    # Step 0: rule 6 over the whole pipeline first: a scope field any node
    # sets from the environment refuses it as that, ahead of every other
    # node's checks and before any keyring is read
    refused = env_scope_refusals(
        (str(component.get('id') or ''), str(component.get('provider') or ''), stored)
        for component, stored in zip(components, control.config)
    )
    if refused:
        raise next(iter(refused.values()))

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

        # Step 2: only a node whose service declares a credential, that applies to it, has one
        try:
            decl = node_credential(provider, stored)
        except ValueError as exc:
            raise ValueError(declared_wrongly(provider, exc)) from None
        if decl is None:
            continue

        # Step 3: its scopes, from its config as the .pipe stores it, never
        # with the control's env filled in: a scope field set from the
        # environment is refused here (rule 6), before any keyring is read,
        # so no requirement row or refusal below holds a caller's value
        scopes = read_scopes(decl, provider, stored, node_id)

        # Step 4: the value its config carries: it names the control, so a
        # node with a credential gets an IGlobal of its own control (the
        # global key hashes it), never one another control's caller built
        value = {'node': node_id, 'control': control.control_id, 'type': decl.type, 'scopes': list(scopes.names)}

        needs.append(requirement(node_id, decl, scopes, component.get('name'), (control.pipeline or {}).get('name')))
        resolved_nodes.append((node_id, decl, scopes, value, stored))

    # Step 5: what the pipeline's nodes need, recorded before any refusal, so
    # the nodes of a run that cannot start are there to choose for. A key no
    # keyring keeps could hold no choice: refused first, nothing read
    key = pipeline_key(control)
    overlong = overlong_key(key)
    if resolved_nodes and overlong:
        raise TaskError(TaskError.INVALID_ARGUMENT, overlong, field='project_id')
    # The run's org gets the rows; a published pipe's served versions are its publisher's (review M1).
    # A by-reference app run is a spec run with no deployment: its publisher is the org whose store
    # tree served the version (AppPipeRef.org_id), so another org's public app pipe gets rows too
    if control.deployment is not None:
        publisher = control.deployment.org_id
    elif control.by_reference is not None:
        publisher = control.by_reference.org_id
    else:
        publisher = ''
    if record:
        await record_requirements(control.orgId, key, needs, control.userId, served_org=publisher)

    async def shown_to_told(account: AccountRef) -> bool:
        """Whether the person told can view the row: their own list's reach, read once, and never on another's ladder."""
        nonlocal seen
        if seen is None:
            seen = await levels_seen(told) if own else frozenset()
        return own and (account.scope, owners.get(account.scope) or '') in seen

    for node_id, decl, scopes, value, stored in resolved_nodes:
        # Step 6: the row the ladder gives the person for it, kept with its
        # scopes and value as one record; a node with none joins the
        # refusal, saying what it needs. To anyone but the run's own person
        # every outcome of the ladder is one entry (:func:`unavailable`), so
        # none tells whether that ladder holds or chose a connection. A
        # server with no keyring says so to anyone: it is no one's ladder
        try:
            account = await select_account(control, node_id, decl)
        except CredentialMissing as exc:
            own_word = own or exc.entry.get('reason') == REASON_NO_KEYRING
            missing.append(exc.asking(scopes) if own_word else unavailable(node_id, decl, scopes))
            continue

        # The connection is the one the node's config names (``matches``): a
        # node labelled for one account never runs on another's connection
        # (R344 A2). Refused naming both to a person who can view it; naming
        # the level alone for a team's or the org's row they cannot (their dev
        # team, or a run no one is told of); on another person's ladder, or a
        # person's own row no one may view, it is the one entry and the run
        # goes on to the next node
        if match_problem(node_id, decl, account, stored) is not None:
            shown = await shown_to_told(account)
            if others or (not shown and account.scope not in _LEVEL_CHOOSER):
                missing.append(unavailable(node_id, decl, scopes))
                continue
            problem = match_problem(node_id, decl, account, stored, shown=shown)
            raise TaskError(TaskError.INVALID_ARGUMENT, problem, field=node_id)

        # Every name and target it needs within what that connection allows
        # (the credential call grants no more); a node that needs more
        # joins the refusal with what is missing, so a client can offer to
        # allow it (``rrext_credentials`` ``allow``)
        ctype = types.get(decl.type)
        if ctype is None:
            raise ValueError(f'Node "{node_id}" needs a {decl.type} credential, which the server does not know')
        nothing = lists_no_target(ctype, account.scopes, scopes)
        beyond = [] if nothing else needs_beyond(ctype, account.scopes, scopes)
        if nothing or beyond:
            shown = await shown_to_told(account)
            if others or (not shown and account.scope not in _LEVEL_CHOOSER):
                # Another person's ladder, or a person's own row no one may view: the one entry
                missing.append(unavailable(node_id, decl, scopes))
                continue
            if shown:
                reason = REASON_LISTS_NOTHING if nothing else REASON_NEEDS_ACCESS
                lacks = [PER_CALL_SCOPE] if nothing else beyond
                entry = CredentialMissing(node_id, decl.type, reason, scopes=lacks, credential_id=account.row_id).entry
            else:
                # The level alone: no connection, the node's whole needs from the .pipe, and the general reason,
                # so not even whether the row lists a target is told: nothing of the row
                entry = CredentialMissing(node_id, decl.type, REASON_NEEDS_ACCESS).asking(scopes)
            details[len(missing)] = missing_detail(decl, scopes, beyond, account.scope, shown=shown)
            missing.append(entry)
            continue
        credentials[node_id] = NodeCredential(account, scopes, value)

    # Step 7: one refusal naming every node that cannot run, so a client asks
    # for them together; the agent's key lets it open that agent's choices
    if missing:
        # Each entry carries its own sentence (``text``), the very words the message joins, built from the same
        # entry, so a client shows it per node and a collapsed entry's text holds nothing the entry does not
        for index, entry in enumerate(missing):
            entry['text'] = missing_text(entry, details.get(index))
        nodes = ', '.join(entry['text'] for entry in missing)
        raise TaskError(
            TaskError.AUTH_REQUIRED,
            f'The pipeline needs a credential for {nodes}',
            missing=missing,
            pipelineKey=key,
        )

    # The connection each node runs on, by an id that is the row's alone and no secret (R377):
    # a node keys its own state by it (db_hotdata's scratch database per connection). Asked
    # once no node is missing, so a keyring that cannot say (a file keyring whose key cannot
    # be read) never hides the refusal above; it fails the run on its own
    for node_id, resolved in list(credentials.items()):
        connection = await connection_id_of(resolved.account.row_id)
        if connection is not None:
            value = {**resolved.value, 'connection': connection}
            credentials[node_id] = NodeCredential(resolved.account, resolved.scopes, value)

    # Step 8: every node's record at once, as a new dict. Each node's scopes
    # lie within what its connection allows (Step 6, ``needs_beyond``), the
    # connection its level chose for it (spec §6 run rule 2)
    control.credentials = credentials
