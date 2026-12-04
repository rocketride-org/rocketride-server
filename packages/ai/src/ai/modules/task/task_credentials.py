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
that reads the block and enforces the spec's loader rules for scopes (§2),
every fixed name and map value one the type's scopes field takes included.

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
connection, so a client can offer to allow it. :func:`check_credentials` makes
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
import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import (
    TYPE_CHECKING,
    Any,
    Callable,
    Dict,
    FrozenSet,
    Iterable,
    Iterator,
    List,
    Mapping,
    Optional,
    Set,
    Tuple,
    Union,
)

from rocketlib import warning
from rocketlib.config import CREDENTIAL_KEY, _enum_values, _flatten_conn_config, _index_schema, _param_paths

from ai.common import node_config
from ai.egress.credential_types import (
    CredentialType,
    CredentialTypes,
    allowed_scopes,
    credential_types,
    load_credential_types,
)
from ai.egress.keyring import AccountRef, keyring_backend, secret_fields
from ai.egress.label import CONTROL_ID_PREFIX, Label, LabelError
from ai.egress.origins import origin_problem
from ai.egress.rules import (
    RuleError,
    compile_pattern,
    is_scope_pattern,
    scope_pattern_problem,
    scopes_admit,
    target_refusal,
    usable_target,
)
from ai.egress.login.lane import LOGIN_TIER_REFUSAL, LOGIN_TIERS

from .pipeline import PLACEHOLDER
from .types import TaskError

if TYPE_CHECKING:
    from .task_control import TaskControl

#: The ``services.json`` top-level block a node declares its credential in.
CREDENTIALS_BLOCK = 'credentials'

#: Why a node that needs a credential cannot run, as a code: the server's
#: egress proxy is turned off by its operator (``egress.enabled`` false), the
#: only way a server runs without one (R344 L11: a proxy that is enabled and
#: cannot start stops the boot, ``task_server.EgressStartError``). Validate's
#: per-node credentials answer carries it as the reason.
EGRESS_OFF = 'egress_off'

#: The same, in words: what the refusal of such a node says after its id and type.
EGRESS_OFF_MESSAGE = (
    "this server's egress proxy is turned off (egress.enabled is false); nodes that need a credential cannot run here"
)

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
        per_call: Declared ``"perCall": true``: the field is a parameter
            the caller sets on each call (a bucket an agent chooses), so its
            value takes no part in the grant: the node is granted every
            target its connection lists, and the egress proxy judges each
            request's target against that list (D3 amended). Never a value
            from the request widens the grant.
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
        type: The credential type: one the egress proxy serves.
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
        patterns: The type takes patterns (``scopePatterns``): a target the
            node's config names may be one (``logs-*``), checked as a
            pattern and not against ``rule``.
        needs: What the node needs of its database (``needs``,
            :data:`KNOWN_NEEDS`): a connection's Test run for the node fails
            a database that lacks it.
        carry: What the node keys its own state by besides its connection
            (``carry``, R379, :class:`CarryDecl`); None when it declares none.
    """

    type: str
    scopes: Tuple[Scope, ...] = ()
    rule: Optional[ScopeRule] = field(default=None, compare=False)
    # A login type (E6): its tier names and its databases share one scopes list
    login: bool = field(default=False, compare=False)
    matches: Tuple[Tuple[str, str], ...] = ()
    patterns: bool = field(default=False, compare=False)
    needs: Tuple[str, ...] = field(default=(), compare=False)
    carry: Optional[CarryDecl] = field(default=None, compare=False)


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
            most one credential), a type the egress proxy does not serve
            (with the reason, for a declared type it cannot), a name that
            cannot travel in a label, a fixed name or map value the type's
            scopes field does not take (rule 3), a scope field on a type
            with no scopes field (its targets could never be allowed), or a
            scope field that is missing, a parameter or under a selector
            that is one, or a map that does not cover its enum. A block
            asking no scope of a type with no scopes field is valid. A
            ``carry`` that breaks its rules (:func:`_read_carry`).
    """
    # Step 1: no block, no credential; one block, an object (two credentials is open item O3)
    block = (service or {}).get(CREDENTIALS_BLOCK)
    if block is None:
        return None
    if not isinstance(block, Mapping):
        raise ValueError(f'"{CREDENTIALS_BLOCK}" is one object (a node has at most one credential)')

    # Step 2: the type, which the egress proxy must serve, and what its
    # scopes field takes: each fixed name and map value is checked against it
    kind = _short_name(block.get('type'), f'"{CREDENTIALS_BLOCK}.type"')
    table = types if types is not None else credential_types()
    if kind not in table:
        refusal = table.refusal(kind)
        if refusal is not None:
            raise ValueError(f'"{CREDENTIALS_BLOCK}.type" is {kind!r}, which the egress proxy cannot serve: {refusal}')
        raise ValueError(f'"{CREDENTIALS_BLOCK}.type" is {kind!r}, which is no credential type the egress proxy knows')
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
                if bool(getattr(table.get(kind), 'protocol', None)):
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
    login = bool(getattr(table.get(kind), 'protocol', None))
    resolved = (schemas if schemas is not None else load_credential_types()).get(kind)
    matches = _read_matches(block.get('matches'), kind, table.get(kind), resolved)
    ctype = table.get(kind)
    patterns = ctype is not None and ctype.scope_patterns
    needs = _read_needs(block.get('needs'), kind, ctype)
    # The node's provider, as the node store and the engine read it off its
    # protocol ("db_hotdata://" is db_hotdata), for the carry's closed list
    provider = str((service or {}).get('protocol') or '').split(':')[0].lower()
    carry = _read_carry(block, provider, kind, ctype, resolved, schema)
    return CredentialDecl(kind, tuple(scopes), rule, login, matches, patterns, needs, carry)


#: What a node may declare it needs of its database, and the login protocol that can meet each.
KNOWN_NEEDS = {'pgvector': 'postgres'}


def _read_needs(raw: Any, kind: str, ctype: Any) -> Tuple[str, ...]:
    """
    A block's ``needs``: what the node needs of its database (``["pgvector"]``), which its connection's Test checks.

    The engine checks the list's shape (services.cpp, checkCredentialsBlock);
    whether the type can meet a need is the server's check, which sees the type.

    Args:
        raw: The block's ``needs`` as authored, or None.
        kind: The credential type.
        ctype: The type as the proxy serves it.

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
        if getattr(ctype, 'protocol', None) != protocol:
            raise ValueError(
                f'"{CREDENTIALS_BLOCK}.needs" names {need}, which only a {protocol} connection has, not a {kind} one'
            )
    return tuple(raw)


# ==== What a node keys its own state by (R379: "carry") ===========================

#: The most items a carry's digest names, and the lengths its value may be cut
#: to: at most 16 hex digits (64 bits), enough to key a node's state apart and
#: short of a fingerprint a node could match a key against.
CARRY_MAX_ITEMS = 8
CARRY_MIN_LENGTH = 8
CARRY_MAX_LENGTH = 16

#: The nodes that may declare a carry, by provider (their services file's
#: protocol, "://" off): a closed list, since a carry hands a node a digest
#: of its connection's key. The engine holds the same list (services.cpp,
#: CarryProviders): a change to one is a change to both.
CARRY_PROVIDERS = frozenset({'db_hotdata'})


def _joined(names: Iterable[str]) -> str:
    """Names for a message, sorted: "a", "a and b", "a, b and c" (the engine's joinNames)."""
    listed = sorted(names)
    return listed[0] if len(listed) < 2 else f'{", ".join(listed[:-1])} and {listed[-1]}'


#: A digest item: ``$<field>``, a field of the connection's type by short name,
#: or ``<key>``, a key of the node's resolved config (a short name, as the
#: node's config keys are). The engine's checkCarry takes the same.
_CARRY_ITEM = re.compile(r'\$?[A-Za-z_][A-Za-z0-9_]*')

#: Why a block's ``carry`` is refused, in the engine's words (services.cpp,
#: checkCarry): both parsers refuse each shape alike, after the block's name
#: (here ``"credentials"``, there "The credentials block of <node>").
CARRY_FORM = 'has a "carry" that is not an object of "digest", "length" and, optionally, "defaults"'
CARRY_DIGEST = (
    f'has a "carry" whose "digest" is not a list of 1 to {CARRY_MAX_ITEMS} items, each once: '
    '"$field", a field of the connection, or "key", a key of the node\'s config'
)
CARRY_DEFAULTS = 'has a "carry" whose "defaults" is not an object of its digest\'s items to text'
CARRY_LENGTH = f'has a "carry" whose "length" is not a whole number from {CARRY_MIN_LENGTH} to {CARRY_MAX_LENGTH}'
CARRY_PROVIDER = f'has a "carry", which only {_joined(CARRY_PROVIDERS)} may declare'

#: Why a carry that reads only secret fields is refused: the server's check
#: alone, since the engine does not see which of the type's fields are secret.
CARRY_BARE_SECRET = (
    'has a "carry" whose digest reads only secret fields: it reads a plain field or a key of the '
    "node's config too, so it is never a fingerprint of a key alone"
)


@dataclass(frozen=True)
class CarryDecl:
    """
    A node's ``carry``: the values it keys its own state by beside its connection, as one short digest (R379).

    The server computes the digest when it resolves the node's credential
    (:func:`node_carry`) and puts it in the node's resolved value as
    ``carry``, so a node keys state that belonged to a connection and some of
    its config (a scratch database per key, workspace and lifetime) without
    ever holding the connection's key.

    Attributes:
        digest: The items, in order: ``$<field>`` (a field of the
            connection, plain or secret) or ``<key>`` (a key of the node's
            resolved config).
        defaults: ``(item, text)`` for each item that takes a text when its
            value is missing or empty.
        length: How many hex digits of the SHA-256 the value keeps.
    """

    digest: Tuple[str, ...]
    defaults: Tuple[Tuple[str, str], ...]
    length: int

    def default_of(self, item: str) -> Optional[str]:
        """The text an item takes when its value is missing or empty, or None when it declares none."""
        return dict(self.defaults).get(item)


def _type_props(resolved: Any) -> Iterator[Mapping[str, Any]]:
    """
    Every field of a credential type as the engine resolved it: inside groups and selector branches too.

    Args:
        resolved: The type as the engine resolved it (one value of ``load_credential_types``), or None.

    Yields:
        Each field object, in no particular order.
    """
    pending = list(resolved.get('properties') or []) if isinstance(resolved, Mapping) else []
    while pending:
        prop = pending.pop()
        if not isinstance(prop, Mapping):
            continue
        yield prop
        pending.extend(prop.get('properties') or [])
        branches = prop.get('enum')
        if isinstance(branches, Mapping):
            for branch in branches.values():
                if isinstance(branch, Mapping):
                    pending.extend(branch.get('properties') or [])


def _secret_names(resolved: Any) -> FrozenSet[str]:
    """The short names of a resolved type's fields declared ``"secret": true``."""
    return frozenset(
        prop['name']
        for prop in _type_props(resolved)
        if prop.get('secret') is True and isinstance(prop.get('name'), str)
    )


def _carry_field_problem(item: str, kind: str, ctype: Any, resolved: Any) -> Optional[str]:
    """
    Why a carry may not read one ``$<field>`` of its connection, or None when it may.

    A carry may read a plain field, and a secret one whose value is one line
    the connection's form trims, as the digest strips it. Not a secret kept
    untrimmed (``"trim": false``: its spaces are part of it) nor one of many
    lines (``"format": "textarea"``: a key file or a certificate), whose text
    a strip would change; and never a login type's password or read-only
    password, which a short digest would let a node test guesses against.

    Args:
        item: The digest item, ``$<field>``.
        kind: The credential type.
        ctype: The type as the proxy serves it, for its fields and its login.
        resolved: The type as the engine resolved it, for each field's members.

    Returns:
        The refusal, or None.
    """
    name = item[1:]
    said = f'"{CREDENTIALS_BLOCK}" has a "carry" whose digest names "{item}"'
    if name not in set(getattr(ctype, 'fields', ()) or ()):
        return f'{said}, which is no field of the {kind} type'

    # A login type's passwords, by the fields its login and read tier name
    if getattr(ctype, 'protocol', None):
        for tier, which in ((getattr(ctype, 'login', None), 'login'), (getattr(ctype, 'read_tier', None), 'read-only')):
            if tier is not None and name in tier.password.names:
                return f"{said}, the {kind} type's {which} password, which a carry never reads"

    # A secret one: one line, trimmed. "trim" may be absent (every secret is
    # trimmed then); one declared false is refused all the same
    props = [prop for prop in _type_props(resolved) if prop.get('name') == name]
    if not any(prop.get('secret') is True for prop in props):
        return None
    if any(prop.get('trim') is False for prop in props):
        return f'{said}, a secret field of the {kind} type kept untrimmed ("trim": false), which a carry never reads'
    if any(prop.get('format') == 'textarea' for prop in props):
        return (
            f'{said}, a secret field of the {kind} type of many lines ("format": "textarea"), which a carry never reads'
        )
    return None


def _read_carry(
    block: Mapping[str, Any],
    provider: str,
    kind: str,
    ctype: Any,
    resolved: Any,
    schema: Optional[Mapping[str, Any]],
) -> Optional[CarryDecl]:
    """
    A block's ``carry`` (R379): ``{"digest": [items], "defaults": {item: text}, "length": n}``.

    The engine checks the same provider list and shape in the same words
    (services.cpp, checkCarry); which fields a ``$<field>`` may name, and
    that the digest reads more than secret fields, are the server's checks,
    which see the type's fields, and so is whether a ``<key>`` is a field of
    the node, when its schema is given. A carry rides a referencing block,
    as ``needs`` does: the engine refuses one in a block that declares a type.

    Args:
        block: The node's ``credentials`` block.
        provider: The node's provider (its protocol, "://" off), in lower case.
        kind: The credential type.
        ctype: The type as the proxy serves it.
        resolved: The type as the engine resolved it.
        schema: The node's engine-resolved schema, or None to skip the checks of its keys.

    Returns:
        The carry; None when the block declares none.

    Raises:
        ValueError: A node not in :data:`CARRY_PROVIDERS`; not an object of
            ``digest``, ``length`` and optionally ``defaults``; a digest that
            is not 1 to 8 items, each once, each ``$<field>`` or ``<key>``;
            defaults that are not text for the digest's items; a length that
            is not a whole number from 8 to 16; a field the carry may not
            read (:func:`_carry_field_problem`); a digest of secret fields
            alone; a key that is no field of the node, or a parameter.
    """
    if 'carry' not in block:
        return None
    raw = block['carry']

    # Step 0: only a node the closed list names, whatever the carry's shape
    if provider not in CARRY_PROVIDERS:
        raise ValueError(f'"{CREDENTIALS_BLOCK}" {CARRY_PROVIDER}')

    # Step 1: the shape, in the engine's order and words
    if not isinstance(raw, Mapping) or not set(raw) <= {'digest', 'defaults', 'length'}:
        raise ValueError(f'"{CREDENTIALS_BLOCK}" {CARRY_FORM}')
    digest = raw.get('digest')
    if (
        not isinstance(digest, list)
        or not 1 <= len(digest) <= CARRY_MAX_ITEMS
        or not all(isinstance(item, str) and _CARRY_ITEM.fullmatch(item) for item in digest)
        or len(set(digest)) != len(digest)
    ):
        raise ValueError(f'"{CREDENTIALS_BLOCK}" {CARRY_DIGEST}')
    defaults = raw.get('defaults', {})
    if not isinstance(defaults, Mapping) or not all(
        item in digest and isinstance(text, str) for item, text in defaults.items()
    ):
        raise ValueError(f'"{CREDENTIALS_BLOCK}" {CARRY_DEFAULTS}')
    length = raw.get('length')
    if not isinstance(length, int) or isinstance(length, bool) or not CARRY_MIN_LENGTH <= length <= CARRY_MAX_LENGTH:
        raise ValueError(f'"{CREDENTIALS_BLOCK}" {CARRY_LENGTH}')

    # Step 2: each field it reads, one a carry may read
    for item in digest:
        if item.startswith('$'):
            problem = _carry_field_problem(item, kind, ctype, resolved)
            if problem is not None:
                raise ValueError(problem)

    # Step 2b: at least one input that is no secret (a plain field or a key
    # of the node's config), so a carry is never a fingerprint of a key alone
    secret = _secret_names(resolved)
    if all(item.startswith('$') and item[1:] in secret for item in digest):
        raise ValueError(f'"{CREDENTIALS_BLOCK}" {CARRY_BARE_SECRET}')

    # Step 3: each key, a field of the node that is configuration: a key no
    # field holds would read nothing forever, and a parameter's value is the
    # call's, not the one the server reads once for the control
    if schema is not None:
        index = _index_schema(dict(schema))
        params = _param_paths(schema.get('params'))
        for item in digest:
            if item.startswith('$'):
                continue
            leaves = [leaf for leaf in index.leaves.values() if leaf.name == item]
            said = f'"{CREDENTIALS_BLOCK}" has a "carry" whose digest names "{item}"'
            if not leaves:
                raise ValueError(f'{said}, which is no field of the node')
            if any(leaf.path in params for leaf in leaves):
                raise ValueError(f"{said}, which is a parameter: a carry reads the node's configuration")
    return CarryDecl(tuple(digest), tuple((item, text) for item, text in defaults.items()), length)


def carry_value(
    carry: CarryDecl, fields: Mapping[str, Any], secrets: Mapping[str, Any], config: Mapping[str, Any]
) -> str:
    """
    A carry's value: the SHA-256 of its digest's values, as JSON, cut to its length.

    Each item's value, in the digest's order: a ``$<field>`` from the
    connection (its secret fields, else its plain ones), a ``<key>`` from the
    node's resolved config. Text is stripped; a value that is missing, None
    or empty after the strip takes the item's default when it declares one,
    else ``''`` for a field and None for a key; any other config value keeps
    its JSON type. The list is written by ``json.dumps`` with its default
    separators. The value says nothing a node can read the key back from; it
    is still never logged nor put in an error text.

    Args:
        carry: The node's carry.
        fields: The connection's plain fields, by short name.
        secrets: The connection's secret fields, by short name: only those
            the digest reads, or none when it reads none.
        config: The node's resolved config, by key.

    Returns:
        ``length`` lowercase hex digits.
    """
    values: List[Any] = []
    for item in carry.digest:
        if item.startswith('$'):
            name = item[1:]
            value = secrets[name] if name in secrets else fields.get(name)
            empty: Any = ''
        else:
            value = config.get(item)
            empty = None
        if isinstance(value, str):
            value = value.strip()
        if value is None or value == '':
            default = carry.default_of(item)
            value = default if default is not None else empty
        values.append(value)
    return hashlib.sha256(json.dumps(values).encode('utf-8')).hexdigest()[: carry.length]


async def node_carry(node_id: str, decl: CredentialDecl, account: AccountRef, config: Mapping[str, Any]) -> str:
    """
    One node's carry on the connection it runs on (R379): :func:`carry_value` over its fields and its config.

    The row's secret is read only when the digest names a secret field, off
    the event loop, for this one computation: nothing of it is kept, logged or
    put in an error. A secret that cannot be read refuses the run, saying so
    and nothing of it.

    Args:
        node_id: The node's id.
        decl: Its declaration, which declares a carry.
        account: The keyring row it runs on.
        config: Its resolved config, filled for its control.

    Returns:
        The carry.

    Raises:
        ValueError: The row's secret could not be read (no keyring, a keyring
            error, or a secret not in the form every keyring keeps).
    """
    carry = decl.carry
    assert carry is not None
    reads = {item[1:] for item in carry.digest if item.startswith('$')}
    secrets: Dict[str, str] = {}
    if reads & _secret_names(load_credential_types().get(decl.type)):
        backend = keyring_backend()
        sealed: Any = None
        if backend is not None:
            try:
                sealed = await asyncio.to_thread(backend.secret, account.row_id)
            except Exception:
                # The error's text may quote the secret: it goes nowhere, and
                # the refusal is raised outside this block, chaining nothing
                sealed = None
        members = secret_fields(sealed)
        if members is None:
            raise ValueError(
                f'Node "{node_id}": the secret of its {decl.type} connection could not be read for its carry'
            )
        # Only the fields the digest reads, for this computation alone
        secrets = {name: members[name] for name in reads if name in members}
        del sealed, members
    return carry_value(carry, account.fields or {}, secrets, config)


def _read_matches(raw: Any, kind: str, ctype: Any, resolved: Any) -> Tuple[Tuple[str, str], ...]:
    """
    A block's ``matches``: each of the connection's fields whose value a node config path must equal.

    Args:
        raw: The block's ``matches`` as authored, or None.
        kind: The credential type.
        ctype: The type as the proxy serves it, for its fields.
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


def match_problem(node_id: str, decl: CredentialDecl, account: AccountRef, config: Mapping[str, Any]) -> Optional[str]:
    """
    Why a node's chosen connection is not the one its config names (``matches``), or None.

    Each pair compares the connection's field with the node config's value at
    its path; both are non-secret (a connection's shown field, a config
    value of the person's own ``.pipe``), so the sentence names both. A side
    that holds no text is not compared: the node refuses a missing value
    itself, and a connection saved before its type had the field is the
    type's to require.

    Args:
        node_id: The node's id.
        decl: Its declaration.
        account: The connection the ladder chose for it.
        config: Its config as the ``.pipe`` stores it.

    Returns:
        The refusal's sentence, or None when every pair agrees.
    """
    for field_name, path in decl.matches:
        wanted = (account.fields or {}).get(field_name)
        held = _config_value(config, path)
        if not isinstance(wanted, str) or not wanted or not isinstance(held, str) or not held:
            continue
        if held != wanted:
            return (
                f'Node "{node_id}": its {path} is "{held}", but its {decl.type} connection "{account.name}" is for '
                f'the {field_name} "{wanted}": choose a {decl.type} connection for "{held}", or set {path} to "{wanted}"'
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
        ValueError: The service's block breaks a loader rule (a ``carry``
            on a node :data:`CARRY_PROVIDERS` does not name included).
    """
    # Imported here: tests and a custom-services scope replace these, and the
    # node store is loaded only in a process that started it
    from rocketlib import getServiceDefinition

    from . import node_store

    service = getServiceDefinition(provider) or node_store.served(provider)
    if not service or CREDENTIALS_BLOCK not in service:
        return None
    # A carry (R379) is read like any other member here. Where a definition came from cannot be
    # told at this point (the node store serves the server's own release nodes, and a team's
    # deployed node is registered exactly as a shipped one), so which nodes may declare one is a
    # closed list by provider, CARRY_PROVIDERS, checked by both parsers (Status, option c)
    return credential_decl(service, node_config.node_schema(provider))


def declared_names(type_name: str, providers: Iterable[str]) -> FrozenSet[str]:
    """
    Every scope name a node of these services declares for one credential type: its fixed names and its maps' names.

    A connection's scopes hold names (``read``, ``points_read``) beside
    targets (collections, buckets); only a node's declaration tells them
    apart. A connection's Test (R344 group 4b) runs its type's request for
    targets only, so it leaves these out, as a per-call node's grant does
    (``task_identity.granted_scopes``).

    Args:
        type_name: The credential type.
        providers: The services to read (the catalog's).

    Returns:
        The names; a service whose block breaks a loader rule is skipped (it is refused where it is used).
    """
    names: Set[str] = set()
    for provider in providers:
        try:
            decl = service_credential(provider)
        except ValueError:
            continue
        if decl is None or decl.type != type_name:
            continue
        for scope in decl.scopes:
            if isinstance(scope, str):
                names.add(scope)
            elif isinstance(scope, ScopeMap):
                names.update(name for _value, listed in scope.map for name in listed)
    return frozenset(names)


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
            decl = service_credential(provider)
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
            holds empty (V2), a target that is not text, that the egress
            proxy could never match (``rules.target_refusal``: a "/", "\\",
            "%", a dot segment or a control character) or that the type's
            scopes field does not take (V3), or a mapped field's value the
            map lists nothing for. Fixed names and map values are short
            names (``[a-z0-9_]``), which the proxy always matches.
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
                # A target the proxy would never match ("/", "\", "%", a dot
                # segment, a control character: the service could read the
                # path another way) refused here, with the proxy's and the
                # keyring's one message, never later as access no connection gets
                if not all(usable_target(name) for name in found):
                    raise refuse(target_refusal(scope.field))
                # A login type's tiers and databases share one scopes list (E6
                # D1): a database named as a tier would grant that tier too
                if decl.login and any(name in LOGIN_TIERS for name in found):
                    raise refuse(f'{scope.field}: {LOGIN_TIER_REFUSAL}')
                # A pattern (a converted pipe's path) where the type takes them: one
                # the proxy reads, never one matching nothing; else each a name
                literal = found
                if decl.patterns:
                    for name in found:
                        reason = scope_pattern_problem(name) if is_scope_pattern(name) else None
                        if reason is not None:
                            raise refuse(f'{scope.field} holds a pattern where {reason}')
                    literal = [name for name in found if not is_scope_pattern(name)]
                if decl.rule is not None and not all(decl.rule.takes(name) for name in literal):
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
            self.entry['scopes'] = [*scopes.names, *scopes.targets, *([PER_CALL_SCOPE] if scopes.per_call else [])]
        return self.entry


def missing_text(entry: Mapping[str, Any]) -> str:
    """
    How one node a run cannot start is named in the refusal's message: ``"<node>" (<type>: <reason>)``.

    The one text the run's ``TASK_AUTH_REQUIRED`` and a validation's error both use.

    Args:
        entry: A ``missing`` entry (:class:`CredentialMissing`).

    Returns:
        The text.
    """
    return f'"{entry["node"]}" ({entry["type"]}: {entry["reason"]})'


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
    for need in scopes.names:
        if need not in allows and need not in beyond:
            beyond.append(need)
    # A target, as the proxy grants it: by name, or by a pattern on a type that takes them
    for need in scopes.targets:
        if not scopes_admit(allows, need, patterns=ctype.scope_patterns) and need not in beyond:
            beyond.append(need)
    return beyond


def lists_no_target(ctype: CredentialType, allowed: Iterable[str], scopes: NodeScopes) -> bool:
    """
    Whether a per-call node's connection lists no target at all, so every call would be refused.

    Such a node is granted every target its connection lists
    (``task_identity.granted_scopes``); with none, it is refused at start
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
    row is gone, disabled, of another type, or saved with an address of its
    own its type's fixed origin is not (``origins.origin_problem``) is that
    level's to change, never passed over for a lower level's behind its back, so the node is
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
    ctype = credential_types().get(decl.type)

    def walk() -> AccountRef:
        # Step 1: the first level that chose a row for this node. A row saved
        # before its type, with an address of its own the type's fixed origin
        # is not (``origins.origin_problem``), is that level's to replace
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
            if ctype is not None and origin_problem(ref, ctype) is not None:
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


def cannot_use(node_id: str, error: Exception) -> str:
    """The one text for a node the proxy cannot serve (its id or scopes no label can carry), a run's and a validation's."""
    return f'Node "{node_id}" cannot use a credential: {error}'


#: A control id any label check can name: a validation has no control, and the
#: check it makes is of the node's id and scope names, the parts a run's own
#: label (``Label.for_control``, in the egress service) refuses
_ANY_CONTROL = f'{CONTROL_ID_PREFIX}{"0" * 32}'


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
        try:
            decl = service_credential(provider)
        except ValueError:
            continue
        if decl is None:
            continue
        stored = component.get('config')
        try:
            scopes = read_scopes(decl, provider, stored if isinstance(stored, dict) else {}, node_id)
        except Exception:
            # A config that does not resolve yet: the type is still what the node needs
            scopes = NodeScopes(tuple(scope for scope in decl.scopes if isinstance(scope, str)))
        found[node_id] = requirement(node_id, decl, scopes, component.get('name'), pipeline.get('name'))
    return list(found.values())


async def record_requirements(org_id: str, key: str, nodes: List[Dict[str, Any]], user_id: Any = None) -> None:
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
    """
    backend = keyring_backend()
    if backend is None or not org_id:
        return
    if not is_dev_key(key):
        from .served_requirements import on_run

        try:
            await on_run(org_id, key)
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
            ``{id, name}``, and an insufficient one ``missing``, the scopes
            it needs beyond the connection's; an unbound or unchecked one
            adds ``reason``, a code of :data:`BINDING_REASONS`, and
            ``message``, a sentence. Only what the caller may already list:
            the ladder's levels are the person's own, their home team's and
            their org's, each of which their connection list shows, and the
            scopes are literals of their own ``.pipe``.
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

    Returns:
        The errors, the warnings, whether a scope field is set from the
        environment, and each credentialed node's binding (``bindings``:
        what the run would find, or why it was not looked up). The errors
        and the warnings are the same with or without the bindings.
    """
    check = CredentialCheck()
    errors = check.errors
    readable: List[Tuple[str, CredentialDecl, NodeScopes, Mapping[str, Any]]] = []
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
                decl = service_credential(provider)
            except ValueError:
                decl = None
            if decl is not None and node_id not in entries:
                _unchecked(binding(node_id, provider, decl), 'scope_from_environment')
            continue

        # Step 1: the block (V1)
        try:
            decl = service_credential(provider)
        except ValueError as exc:
            errors.append({'id': node_id, 'message': declared_wrongly(provider, exc)})
            continue
        if decl is None:
            continue
        if node_id in entries:
            # A second component of the same id (the engine's structural error names
            # it): its own checks still run, so the errors are what they always were,
            # and the answer keeps one entry per id, the first's (R357)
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

        # Step 3: a node id and scope names a label can carry, as a run's
        # label refuses them (the egress service's ``Label.for_control``)
        try:
            Label.for_control(_ANY_CONTROL, node_id, scopes.names)
        except LabelError as exc:
            errors.append({'id': node_id, 'message': cannot_use(node_id, exc)})
            continue
        readable.append((node_id, decl, scopes, stored or {}))

    # Step 4: the person's connection for each node, and what it allows (V4):
    # only for a person in an org, of a pipeline whose run has a key to read
    # under, and none at all when a scope field is set from the environment
    # (rule 6 refuses the whole pipeline before any keyring is read). A key
    # longer than a keyring keeps is the run's refusal, on each node that
    # needs a connection, and no keyring is read under it either
    def none_looked_up(code: str) -> CredentialCheck:
        """Every looked-for node's entry says why no connection was looked up; the check as it stands."""
        for node_id, *_ in readable:
            _unchecked(entries[node_id], code)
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
    # What each lookup found, for the node's entry: kept apart until the end, so a
    # session that changed meanwhile is answered none of it, as the errors are not
    looked: Dict[str, Dict[str, Any]] = {}
    silent = False
    for node_id, decl, scopes, stored in readable:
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
            looked[node_id] = {'status': 'unbound', 'reason': exc.code, 'message': message}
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
        # The level is whose row it is, the level that chose it (each chooses only among its own)
        chosen = {'level': account.scope, 'connection': {'id': account.row_id, 'name': account.name}}
        # A connection other than the one the config names (``matches``, R344 A2): the start's
        # own refusal, and the entry keeps the connection, so the person sees which one it is
        mismatch = match_problem(node_id, decl, account, stored)
        if mismatch is not None:
            found.append({'id': node_id, 'message': mismatch})
            looked[node_id] = {'status': 'unbound', **chosen, 'reason': 'connection_mismatch', 'message': mismatch}
            continue
        # A per-call node whose connection lists no target of its own: unbound for that
        # reason (the start's refusal), never "insufficient", since it has no targets to miss
        if ctype is not None and lists_no_target(ctype, account.scopes, scopes):
            entry = CredentialMissing(node_id, decl.type, REASON_LISTS_NOTHING, scopes=[PER_CALL_SCOPE]).entry
            message = f'The pipeline needs a credential for {missing_text(entry)}'
            found.append({'id': node_id, 'message': message})
            looked[node_id] = {
                'status': 'unbound',
                **chosen,
                'reason': REASON_CODES[REASON_LISTS_NOTHING],
                'message': message,
            }
            continue
        beyond = needs_beyond(ctype, account.scopes, scopes) if ctype is not None else []
        if beyond:
            entry = CredentialMissing(node_id, decl.type, REASON_NEEDS_ACCESS, scopes=beyond).entry
            found.append(
                {
                    'id': node_id,
                    'message': f'The pipeline needs a credential for {missing_text(entry)}: {", ".join(beyond)}',
                }
            )
            looked[node_id] = {'status': 'insufficient', **chosen, 'missing': list(beyond)}
        else:
            looked[node_id] = {'status': 'bound', **chosen}
    # Every way out, a keyring that failed included: what the lookups found,
    # and that one failed, is answered only while the session is still this person's
    if not current():
        return none_looked_up('session_changed')
    errors.extend(found)
    if silent:
        check.warnings.append({'message': KEYRING_SILENT})
    for node_id, *_ in readable:
        entry = entries[node_id]
        if node_id in looked:
            for stale in ('reason', 'message'):
                entry.pop(stale, None)
            entry.update(looked[node_id])
        else:
            _unchecked(entry, 'keyring_silent')
    return check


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


#: A connection-field placeholder of a pinned endpoint key (``task_convert.STATE_KEY_FIELD``).
_STATE_FIELD = re.compile(r'\{=([^{}|]+)\}')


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
    found = [prop for prop in _type_props(resolved) if name in (prop.get('path'), prop.get('name'))]
    return bool(found) and not any(prop.get('secret') is True for prop in found)


def fill_state_key(pin: Any, account: AccountRef) -> Optional[str]:
    """
    The old endpoint key a converted store node runs with, from its pin and its run's connection (O14/A9).

    The conversion pinned the node's OLD endpoint key (``task_convert``
    ``_Component.state_key``), which named the node's delta state and the
    authority of every object URL it produced. The pin holds while the run's
    connection is for the store the key belongs to: its origin's host (and a
    port other than 80 or 443) matches one of the pin's ``store`` patterns,
    exactly or as a ``.suffix``. A connection for another store gets no key,
    so the node keys by its connection and scans in full once, as a change of
    the old url did.

    A ``{=field}`` placeholder is filled from the connection's fields. THE
    ONE EXCEPTION to "the engine never sees the connection": the S3 key held
    the pipe's access key ID, so the key the engine gets holds the
    connection's accessKeyId, a PLAIN field of the type, exactly what the
    engine held and what every object URL showed before the conversion.
    Nothing else of the connection goes with it, and a field the type
    declares ``"secret": true`` is never filled: the pin then gives no key.

    Args:
        pin: The node's stored pin: ``{"key": template, "store": [patterns]}``.
        account: The keyring row the node runs on (its non-secret fields only).

    Returns:
        The key, or None when the pin is malformed, the connection is for
        another store, or a placeholder names a field that is secret, unknown
        or empty.
    """
    if not isinstance(pin, Mapping):
        return None
    template, patterns = pin.get('key'), pin.get('store')
    if not isinstance(template, str) or not template or not isinstance(patterns, list):
        return None

    # Step 1: the store the key belongs to
    from .task_convert import store_pattern

    store = store_pattern(account.origin)
    if not store or not any(
        isinstance(pattern, str)
        and pattern
        and (store == pattern or (pattern.startswith('.') and store.endswith(pattern)))
        for pattern in patterns
    ):
        return None

    # Step 2: the connection's plain fields the key holds; a secret one never
    missing = False

    def fill(match: 're.Match[str]') -> str:
        nonlocal missing
        name = match.group(1)
        value = account.fields.get(name) if _plain_field(account.provider, name) else None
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


def _resolved_configs(control: 'TaskControl') -> Dict[str, Mapping[str, Any]]:
    """
    Each node's config as it resolves it, filled for this control, by node id: what a carry's keys read (R379).

    The control's own ``resolved_caller_config`` (defaults applied, the
    active branch only, under the node's short names, the control's
    ``${ROCKETRIDE_*}`` values filled in and typed), so a carry reads each
    key exactly as the node's ``self.config`` will.

    Args:
        control: The control, its env and config set.

    Returns:
        ``{node id: resolved config}``; a component stored with no config object has none.

    Raises:
        TaskError: TASK_INVALID_ARGUMENT for an env value that does not fit
            its typed leaf, as the start's own refusal of it words it.
    """
    from .task_control import CallerConfigError

    components = control.index_map.order((control.pipeline or {}).get('components', []) or [])
    try:
        entries = control.resolved_caller_config()
    except CallerConfigError as exc:
        # The refusal the start gives the same config right after (its global key)
        raise TaskError(TaskError.INVALID_ARGUMENT, f'The pipeline cannot start: {exc}', field=exc.path) from exc
    return {
        str(component.get('id') or ''): entry
        for component, entry in zip(components, entries)
        if isinstance(entry, Mapping)
    }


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
            reserved ``credential`` key, a scope field the ``.pipe`` sets
            from the environment (``a scope field must be a literal``,
            :class:`ScopeFromEnvironment`: looked for in every node first,
            before any node's values are checked and any keyring is read),
            or a scope its node's config cannot give; TASK_AUTH_REQUIRED (``missing``: ``{node,
            type, reason, scopes}`` per node, and ``credentialId`` for one
            that needs additional access) for the nodes that cannot run.
        ValueError: A ``credentials`` block that breaks a loader rule, no
            egress proxy to reach, a node id or type the proxy cannot serve,
            or a connection secret a node's carry reads that cannot be read.
    """
    credentials: Dict[str, NodeCredential] = {}
    missing: List[Dict[str, Any]] = []
    needs: List[Dict[str, Any]] = []
    resolved_nodes: List[Tuple[str, CredentialDecl, NodeScopes, Dict[str, Any], Dict[str, Any]]] = []
    # Each node's resolved config by id, read once and only for a node with a carry
    configs: Optional[Dict[str, Mapping[str, Any]]] = None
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

        # Step 2: only a node whose service declares a credential has one
        try:
            decl = service_credential(provider)
        except ValueError as exc:
            raise ValueError(declared_wrongly(provider, exc)) from None
        if decl is None:
            continue

        # Step 3: its scopes, from its config as the .pipe stores it, never
        # with the control's env filled in: a scope field set from the
        # environment is refused here (rule 6), before any keyring is read,
        # so no requirement row or refusal below holds a caller's value
        scopes = read_scopes(decl, provider, stored, node_id)

        # Step 4: the value it will carry, computed before any row is read,
        # so a node the proxy cannot serve is refused first
        if value_of is None:
            raise ValueError(f'Node "{node_id}" needs a {decl.type} credential: {EGRESS_OFF_MESSAGE}')
        try:
            value = value_of(control.control_id, node_id, decl.type, scopes.names)
        except ValueError as exc:
            raise ValueError(cannot_use(node_id, exc)) from None

        needs.append(requirement(node_id, decl, scopes, component.get('name'), (control.pipeline or {}).get('name')))
        resolved_nodes.append((node_id, decl, scopes, value, stored))

    # Step 5: what the pipeline's nodes need, recorded before any refusal, so
    # the nodes of a run that cannot start are there to choose for. A key no
    # keyring keeps could hold no choice: refused first, nothing read
    key = pipeline_key(control)
    overlong = overlong_key(key)
    if resolved_nodes and overlong:
        raise TaskError(TaskError.INVALID_ARGUMENT, overlong, field='project_id')
    await record_requirements(control.orgId, key, needs, control.userId)

    for node_id, decl, scopes, value, stored in resolved_nodes:
        # Step 6: the row the ladder gives the person for it, kept with its
        # scopes and value as one record; a node with none joins the
        # refusal, saying what it needs
        try:
            account = await select_account(control, node_id, decl)
        except CredentialMissing as exc:
            missing.append(exc.asking(scopes))
            continue

        # The connection is the one the node's config names (``matches``): a
        # node labelled for one account never runs on another's connection
        # (R344 A2), refused naming both
        problem = match_problem(node_id, decl, account, stored)
        if problem is not None:
            raise TaskError(TaskError.INVALID_ARGUMENT, problem, field=node_id)

        # Every name and target it needs within what that connection allows
        # (the proxy grants no more at a request); a node that needs more
        # joins the refusal with what is missing, so a client can offer to
        # allow it (``rrext_credentials`` ``allow``)
        ctype = types.get(decl.type)
        if ctype is None:
            raise ValueError(f'Node "{node_id}" needs a {decl.type} credential, which the egress proxy does not serve')
        if lists_no_target(ctype, account.scopes, scopes):
            missing.append(
                CredentialMissing(
                    node_id, decl.type, REASON_LISTS_NOTHING, scopes=[PER_CALL_SCOPE], credential_id=account.row_id
                ).entry
            )
            continue
        beyond = needs_beyond(ctype, account.scopes, scopes)
        if beyond:
            missing.append(
                CredentialMissing(
                    node_id, decl.type, REASON_NEEDS_ACCESS, scopes=beyond, credential_id=account.row_id
                ).entry
            )
            continue
        # The connection it runs on, by an id that is the row's alone and no secret (R377):
        # a node keys its own state by it (db_hotdata's scratch database per connection)
        connection = await connection_id_of(account.row_id)
        if connection is not None:
            value = {**value, 'connection': connection}
        # What it keys its own state by beside the connection, as one digest
        # (R379): only a node that declares a carry gets one; never logged
        if decl.carry is not None:
            if configs is None:
                configs = _resolved_configs(control)
            value = {**value, 'carry': await node_carry(node_id, decl, account, configs.get(node_id) or {})}
        credentials[node_id] = NodeCredential(account, scopes, value)

    # Step 7: one refusal naming every node that cannot run, so a client asks
    # for them together; the agent's key lets it open that agent's choices
    if missing:
        nodes = ', '.join(missing_text(entry) for entry in missing)
        raise TaskError(
            TaskError.AUTH_REQUIRED,
            f'The pipeline needs a credential for {nodes}',
            missing=missing,
            pipelineKey=key,
        )

    # Step 8: every node's record at once, as a new dict. Each node's scopes
    # lie within what its connection allows (Step 6, ``needs_beyond``), the
    # connection its level chose for it (spec §6 run rule 2)
    control.credentials = credentials
