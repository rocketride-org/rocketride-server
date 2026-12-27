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
        "scopes": [{"field": "collection"}]
    }

Every node that names the same type declares the same fields. The engine is the one parser of a type; this module
reads only the block's ``type``, which must be one the server knows
(``ai.credentials.credential_types``), and ``scopes``: the node's own settings
a connection may narrow, each ``{"field": "<setting>"}``. The connection holds
what it allows for each, by the setting's name (``ai.common.scopes``); a start
and a validation compare the value the ``.pipe`` stores with it, and the node
compares every value it uses (``Credential.require``), so a scoped setting may
be a parameter. :func:`credential_decl` is the one place that reads the block
and enforces its loader rules.

A block may carry ``"when": {"<root setting>": ["value", ...]}``: the
declaration then applies only to a node whose resolved config holds, for
every listed setting, one of its values, so one auth mode of a node runs on a
connection while its other modes need none. :func:`node_credential` is the
one door to that decision (:func:`applies`), for a validation, a start and
a credential fetch: a node it rules out is a node whose service declares no
credential, and names no connection.

A scoped setting's value is read from the ``.pipe`` as stored: the same for
every caller, and validate computes it from the ``.pipe`` alone. Nothing
fills a ``${...}``: it is text like any other, so every value read here is
the ``.pipe``'s own, as written.

A node that takes a connection NAMES it at the root of its config
(``"connection": "Sales DB"``, ``rocketlib.config.CONNECTION_KEY``). The name
is looked up for whoever runs (:func:`look_up`, the one rule): a person's run
looks in their own connections, then their home team's, then their
organization's, whoever published the pipeline; a run with no person starts at
the level its publication is on, and a personal publication's run with no
person uses its publisher's levels (:func:`run_levels`), and does not start
once they are no longer a member (:func:`require_publisher`). The first level that holds a connection of the node's
type by that name answers, names compared without regard to case. A connection
found there that is disabled, needs signing in again, is for another value
than the node's (``matches``) or does not allow the value the node stores for
a scoped setting refuses the node: the lookup never falls through to the next
level. A node that stores no value for a scoped setting passes when its
connection allows exactly one exact value there, which the node then uses.

A start (:func:`resolve_credentials`), a validation
(:func:`check_credentials`) and another caller's credential fetch
(``node_credentials``) use the same lookup. A start resolves every
credentialed node when a spec is put on a control: its connection, its scopes
and the value its config carries under the reserved key ``credential``, kept
together as one :class:`NodeCredential` per node (``TaskControl.credentials``).
Every node that cannot run is one entry of one ``TASK_AUTH_REQUIRED``, by a
reason code of :data:`REASON_CODES` and a sentence naming the node's
connection (:func:`missing_text`). A connection is identified, and what it
lacks said, only to a person whose own credentials ``list`` shows it
(:func:`levels_seen`); anyone else is told its level alone.

The keyring is synchronous and may block, so every call to it runs on a
worker thread; service definitions and schemas are read on the server's loop,
where a call's custom services are in scope.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import re
from dataclasses import dataclass, field
from typing import (
    TYPE_CHECKING,
    Any,
    Callable,
    Dict,
    FrozenSet,
    Iterable,
    List,
    Mapping,
    Optional,
    Sequence,
    Set,
    Tuple,
)

from rocketlib import warning
from rocketlib.config import CONNECTION_KEY, CREDENTIAL_KEY, _enum_values, _index_schema, _param_paths, default_of

from ai.account.audience import parse_audience
from ai.account.roots import KIND_USER
from ai.common import node_config
from ai.credentials.credential_types import (
    LOGIN_TYPES,
    MODE_FIELD,
    CredentialTypes,
    credential_types,
    load_credential_types,
)
from ai.credentials.keyring import (
    AccountRef,
    CredentialsError,
    CredentialsFileError,
    KeyringOff,
    clean_name,
    is_internal_type,
    keyring_backend,
)
from ai.common.scopes import (
    allows,
    allows_some,
    is_scope_pattern,
    only,
    setting_words,
    text_value_ok,
    value_refusal,
)

from .connection_scopes import NUMBER, TEXT, setting_of, typed_field
from .state_key import PIN_REFUSED, pin_store, store_holds, store_pattern
from .types import ADMIN_CONSENT_NEEDED, CONSENT_NEEDED, TaskError

if TYPE_CHECKING:
    from .task_control import TaskControl

#: The ``services.json`` top-level block a node declares its credential in.
CREDENTIALS_BLOCK = 'credentials'

#: A credential type's name: a short name, as the engine reads it.
SHORT_NAME = re.compile(r'[a-z0-9_]{1,64}')

#: Why a node cannot run, by the code a refusal's ``missing`` entry and a validation's entry carry.
#: The node names no connection, or an empty name
NO_CONNECTION_NAME = 'no_connection_name'
#: No level looked in holds a connection of the node's type by its name, or the name is one no connection can have
NAME_NOT_FOUND = 'name_not_found'
#: The connection the name finds is disabled
CONNECTION_DISABLED = 'connection_disabled'
#: The connection the name finds needs its owner to sign in again
SIGN_IN_NEEDED = 'sign_in_needed'
#: The connection the name finds does not allow the value the node stores for a scoped setting
NOT_ALLOWED = 'not_allowed'
#: The connection the name finds is for another value than the node's own (``matches``), is in a credential
#: mode the node does not take (``credentialModes``), or states none of its type's modes
CONNECTION_MISMATCH = 'connection_mismatch'
#: The server has no keyring, its keyring is switched off (``KeyringOff``), or it did not answer
NO_KEYRING = 'no_keyring'
#: The run is another person's: the one reason given, whatever their lookup found, so none tells what they hold
UNAVAILABLE = 'unavailable'

#: Every reason code a refusal's ``missing`` entry or a validation's entry may carry: a lookup's, and the two a
#: refusal for consent carries (``task_consent``).
REASON_CODES = frozenset(
    {
        NO_CONNECTION_NAME,
        NAME_NOT_FOUND,
        CONNECTION_DISABLED,
        SIGN_IN_NEEDED,
        NOT_ALLOWED,
        CONNECTION_MISMATCH,
        NO_KEYRING,
        UNAVAILABLE,
        CONSENT_NEEDED,
        ADMIN_CONSENT_NEEDED,
    }
)

#: The reason a run's refusal carries, with no ``missing`` entry, when a personal publication's run with no person
#: finds its publisher no longer a member of the organization (:func:`require_publisher`).
PUBLISHER_LEFT = 'publisher_left'

#: The validation status of each reason; every other reason is ``unbound``.
_STATUS_OF = {NOT_ALLOWED: 'insufficient', CONNECTION_MISMATCH: 'insufficient', NO_KEYRING: 'unchecked'}

#: What a refusal says of a node on another person's run: the words ``credential.get`` refuses a node with
UNAVAILABLE_TEXT = 'the node has no connection of this type in this run'

#: What a refusal says when the server has no keyring
NO_KEYRING_TEXT = 'no keyring on this server'

#: What a start and a credential fetch say of a connection of a type with credential modes that states none of
#: them (one saved before the type had modes), after the words naming it: its owner saves it again
NO_MODE_TEXT = 'states no credential mode: save it again with one'

#: Whose a connection is, as a sentence names it, by the level that owns it.
_WHOSE = {'user': 'yours', 'team': "your team's", 'org': "the organization's"}

#: The levels a lookup reads, in order: each ``(kind, owner id)``.
Levels = Tuple[Tuple[str, str], ...]


# ==== The declaration ===========================================================


@dataclass(frozen=True)
class ScopeField:
    """
    One of the node's settings a connection may narrow (``{"field": "model"}``).

    Attributes:
        field: The setting's short name, as ``self.config`` reads it and as a
            connection's map keys what it allows there.
        kind: How the node declares it (``connection_scopes``): ``choice``,
            ``number`` or ``text``. A text value is held to the text rule
            (``ai.common.scopes.text_value_ok``); a choice's is the node's own.
        segment: Declared ``"segment": true``: the value goes into a URL as one
            path segment (a bucket, a container, a collection), so it holds no
            ``/`` and a pattern's ``*`` never matches one.
    """

    field: str
    kind: str = TEXT
    segment: bool = False


@dataclass(frozen=True)
class CredentialDecl:
    """
    What a node's service says of its credential: the type it references or declares, and what it asks of it.

    Attributes:
        type: The credential type: one the server knows.
        scopes: The settings a connection may narrow, in declaration order.
        login: True for a login type (a database: postgres, mysql, mariadb),
            whose database value is stripped as its node strips it.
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
        credential_modes: The credential modes of the type the node takes a
            connection in (``credentialModes``): a Gemini node takes a Google
            connection's ``apiKey`` mode alone. None takes every mode.
    """

    type: str
    scopes: Tuple[ScopeField, ...] = ()
    login: bool = field(default=False, compare=False)
    matches: Tuple[Tuple[str, str], ...] = ()
    needs: Tuple[str, ...] = field(default=(), compare=False)
    when: Tuple[Tuple[str, Tuple[Optional[str], ...]], ...] = ()
    credential_modes: Tuple[str, ...] = ()


def _short_name(value: Any, what: str) -> str:
    """
    Check one name that travels in a label.

    Raises:
        ValueError: It is not 1 to 64 lowercase letters, digits or "_".
    """
    if not isinstance(value, str) or not SHORT_NAME.fullmatch(value):
        raise ValueError(f'{what} is 1 to 64 lowercase letters, digits or "_", not {value!r}')
    return value


def _check_field(field: str, schema: Mapping[str, Any]) -> None:
    """
    Check a scoped setting is one of the node's own: a leaf of that short name, in any branch.

    It may be a parameter, and may lie under a selector that is one: the node
    checks every value it uses against its connection (``Credential.require``).

    Args:
        field: The setting's short name.
        schema: The node's engine-resolved schema.

    Raises:
        ValueError: The node has no such setting.
    """
    index = _index_schema(schema if isinstance(schema, dict) else dict(schema))
    if not any(leaf.name == field for leaf in index.leaves.values()):
        raise ValueError(f'a scope names "{field}", which is no setting of the node')


def credential_decl(
    service: Optional[Mapping[str, Any]],
    schema: Optional[Mapping[str, Any]] = None,
    types: Optional[CredentialTypes] = None,
    schemas: Optional[Mapping[str, Any]] = None,
    *,
    types_known: bool = True,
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
            for the rules about the node's own settings and each scoped
            setting's kind; None skips them, and reads each as text.
        types: The credential types the type must be one of; the engine's when None.
        schemas: The types as the engine resolved them, for the ``matches``
            fields; the engine's when None.
        types_known: False in a process that has not read its nodes'
            credential declarations (a seed): a type the table does not hold
            may be one only those declarations hold, so it is not refused
            there, and its ``matches``, which need the type, are not read.
            Every other rule is checked.

    Returns:
        The declaration, or None when the service declares no credential.

    Raises:
        ValueError: The block breaks a rule: not one object (a node has at
            most one credential), a type the server does not know (with
            the reason, for a declared type it cannot read, and with the
            node store's, while its credential declarations could not be
            read), a type name that is not a short name, ``scopes`` that is
            not a list of ``{"field": "<setting>"}`` (a bare word, a member
            other than ``field``, ``segment`` and ``title``, a ``segment``
            that is not true or false, a ``title`` that is not non-blank
            text), a setting named twice or that is no
            setting of the node. A ``when`` that is not a non-empty object
            of root setting to a non-empty list of distinct entries, each
            non-empty text or null, or that names a setting or a value the
            node's schema does not have (:func:`read_when`). ``credentialModes``
            that are not a list of the type's credential modes, each once
            (:func:`_read_modes`).
    """
    # Step 1: no block, no credential; one block, an object (two credentials is open item O3)
    block = (service or {}).get(CREDENTIALS_BLOCK)
    if block is None:
        return None
    if not isinstance(block, Mapping):
        raise ValueError(f'"{CREDENTIALS_BLOCK}" is one object (a node has at most one credential)')

    # Step 2: the type, which the server must know
    kind = _short_name(block.get('type'), f'"{CREDENTIALS_BLOCK}.type"')
    table = types if types is not None else credential_types()
    held = kind in table
    if not held:
        refusal = table.refusal(kind)
        if refusal is not None:
            raise ValueError(f'"{CREDENTIALS_BLOCK}.type" is {kind!r}, which the server cannot read: {refusal}')
        if types_known:
            # A type only a node of the rail declares is unknown while its declarations could not be read: say why
            from . import node_store

            unserved = node_store.unavailable()
            why = f"; the server's node credential types are not known: {unserved}" if unserved else ''
            raise ValueError(
                f'"{CREDENTIALS_BLOCK}.type" is {kind!r}, which is no credential type the server knows{why}'
            )

    # Step 3: the scopes, each one of the node's own settings. Omitted is none; present, a list: a string would
    # iterate as its letters, and a number would fail outside the loader's own refusal
    declared = block.get('scopes', [])
    if not isinstance(declared, list):
        raise ValueError(f'"{CREDENTIALS_BLOCK}.scopes" is a list of {{"field": "<setting>"}}')
    scopes: List[ScopeField] = []
    for scope in declared:
        if not isinstance(scope, Mapping) or not isinstance(scope.get('field'), str) or not scope['field']:
            raise ValueError(f'A "{CREDENTIALS_BLOCK}.scopes" entry is {{"field": "<setting>"}}, not {scope!r}')
        field_name = scope['field']
        unknown = sorted(str(member) for member in scope if member not in ('field', 'segment', 'title'))
        if unknown:
            raise ValueError(f'The scope of "{field_name}" has the unknown member "{unknown[0]}"')
        segment = scope.get('segment', False)
        if not isinstance(segment, bool):
            raise ValueError(f'The scope of "{field_name}": "segment" is true or false')
        if 'title' in scope and (not isinstance(scope['title'], str) or not scope['title'].strip()):
            raise ValueError(f'The scope of "{field_name}": "title" is text')
        if any(held.field == field_name for held in scopes):
            raise ValueError(f'The scope of "{field_name}" is declared twice')
        if schema is not None:
            _check_field(field_name, schema)
        scopes.append(ScopeField(field_name, setting_of(field_name, schema).kind, segment))
    login = kind in LOGIN_TYPES
    resolved = (schemas if schemas is not None else load_credential_types()).get(kind)
    # A type this process cannot know has no fields to read the matches against
    matches = _read_matches(block.get('matches'), kind, table.get(kind), resolved) if held or types_known else ()
    needs = _read_needs(block.get('needs'), kind)
    # No member is no when; an explicit null is refused by read_when, as the engine's checkWhen refuses it
    when = read_when(block['when'], schema) if 'when' in block else ()
    # A type this process cannot know has no modes to read the node's against
    modes = _read_modes(block['credentialModes'], kind, table.get(kind)) if 'credentialModes' in block else ()
    return CredentialDecl(kind, tuple(scopes), login, matches, needs, when, modes)


def _read_modes(raw: Any, kind: str, ctype: Any) -> Tuple[str, ...]:
    """
    A block's ``credentialModes``: the credential modes of its type the node takes a connection in.

    Args:
        raw: The block's ``credentialModes`` as authored.
        kind: The credential type.
        ctype: The type as the server's table holds it, for its modes; None for a type this process cannot know,
            whose modes are then not checked.

    Returns:
        The mode names, in the block's order.

    Raises:
        ValueError: Not a non-empty list of mode names, each once; a type with no credential modes; or a name
            that is none of the type's modes.
    """
    if not isinstance(raw, list) or not raw or not all(isinstance(mode, str) and mode for mode in raw):
        raise ValueError(f'"{CREDENTIALS_BLOCK}.credentialModes" is a list of the credential modes the node takes')
    if len(set(raw)) != len(raw):
        raise ValueError(f'"{CREDENTIALS_BLOCK}.credentialModes" names a credential mode twice')
    if ctype is not None:
        known = tuple(getattr(ctype, 'modes', ()) or ())
        if not known:
            raise ValueError(
                f'"{CREDENTIALS_BLOCK}.credentialModes" is given for the {kind} type, which has no credential modes'
            )
        unknown = [mode for mode in raw if mode not in known]
        if unknown:
            raise ValueError(
                f'"{CREDENTIALS_BLOCK}.credentialModes" names "{unknown[0]}", which is no credential mode of the '
                f'{kind} type: {", ".join(known)}'
            )
    return tuple(raw)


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

    A credentials block's ``when`` says where its declaration applies.
    Equality against a list, of root settings only: no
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
            (a boolean, number, array or object). An explicit null (``"when": null``) is
            refused, as the engine's checkWhen refuses it; a block with no
            ``when`` member is read by its caller as none.
    """
    if not isinstance(raw, Mapping) or not raw:
        raise ValueError(f"{where} is an object of the node's root setting to the values it holds for")
    index = _index_schema(schema if isinstance(schema, dict) else dict(schema)) if schema is not None else None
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


@dataclass(frozen=True)
class Mismatch:
    """
    How a connection differs from the value a node's config names (``matches``).

    Attributes:
        field: The connection's field.
        path: The node config's path.
        held: The node config's value there.
        wanted: The connection's value of the field.
    """

    field: str
    path: str
    held: str
    wanted: str


def _type_modes(kind: str) -> Tuple[str, ...]:
    """
    A credential type's credential modes, as the engine declares them.

    Args:
        kind: The type's name.

    Returns:
        Its modes in declaration order; none for a type with no modes, or one this process does not know.
    """
    return tuple(getattr(credential_types().get(kind), 'modes', None) or ())


def match_problem(decl: CredentialDecl, account: AccountRef, config: Mapping[str, Any]) -> Optional[Mismatch]:
    """
    How the connection a node's name finds differs from the value its config names (``matches``), or None.

    A connection whose credential mode is none of those the node takes
    (``credentialModes``; a node that lists none takes every mode of its
    type) differs first: its field is the mode, its wanted value the
    connection's mode and its held value the modes the node takes. So a
    connection of a type with modes that states none of them (one saved
    before the type had modes) differs for every node of the type, as its
    fetch refuses it. Each pair compares the connection's field with the node config's value at
    its path. A side that holds no text is not compared: the node refuses a
    missing value itself, and a connection saved before its type had the
    field is the type's to require. A mismatch refuses the node; the lookup
    never goes on to another level for it.

    Args:
        decl: The node's declaration.
        account: The connection the node's name finds.
        config: Its config as the ``.pipe`` stores it.

    Returns:
        The first pair that differs, or None when every pair agrees.
    """
    # A connection in a credential mode the node does not take: the node's own value is the modes it takes, every
    # mode of its type when it lists none
    taken = decl.credential_modes or _type_modes(decl.type)
    if taken:
        mode = (account.fields or {}).get(MODE_FIELD)
        if mode not in taken:
            return Mismatch(MODE_FIELD, '', ' or '.join(taken), str(mode or ''))
    for field_name, path in decl.matches:
        wanted = (account.fields or {}).get(field_name)
        held = _config_value(config, path)
        if not isinstance(wanted, str) or not wanted or not isinstance(held, str) or not held:
            continue
        if held != wanted:
            return Mismatch(field_name, path, held, wanted)
    return None


_SERVICE_CREDENTIAL_CACHE: contextvars.ContextVar[
    Optional[Dict[str, Tuple[Optional[CredentialDecl], Optional[ValueError]]]]
] = contextvars.ContextVar('task_credentials_service_cache', default=None)


@contextlib.contextmanager
def _service_credential_scope():
    """Memoize ``service_credential(provider)`` across a single pipeline pass."""
    token = _SERVICE_CREDENTIAL_CACHE.set({})
    try:
        yield
    finally:
        _SERVICE_CREDENTIAL_CACHE.reset(token)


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
    cache = _SERVICE_CREDENTIAL_CACHE.get()
    cache_key = provider.lower() if isinstance(provider, str) else provider
    if cache is not None and cache_key in cache:
        cached_decl, cached_error = cache[cache_key]
        if cached_error is not None:
            raise cached_error
        return cached_decl

    # Imported here: tests and a custom-services scope replace these. A node the
    # engine does not have is one the request being served resolved (node_store.use)
    from rocketlib import getServiceDefinition

    from . import node_store

    service = getServiceDefinition(provider) or node_store.served(provider)
    if not service or CREDENTIALS_BLOCK not in service:
        if cache is not None:
            cache[cache_key] = (None, None)
        return None
    try:
        decl = credential_decl(service, node_config.node_schema(provider))
    except ValueError as exc:
        if cache is not None:
            cache[cache_key] = (None, exc)
        raise
    if cache is not None:
        cache[cache_key] = (decl, None)
    return decl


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

    A process that has not read its nodes' credential declarations (a seed,
    whose engine has no node of its own) cannot know a type only they hold:
    no type is reported unknown there, and every other rule still is.

    Args:
        services: Provider -> the service definition as authored.
        schema_of: Provider -> the node's engine-resolved schema, or None.

    Returns:
        One sentence per service that breaks a rule (:func:`declared_wrongly`).
    """
    from . import node_store

    known, _ = node_store.declarations()
    problems: List[str] = []
    for provider, service in services.items():
        if not isinstance(service, Mapping) or CREDENTIALS_BLOCK not in service:
            continue
        try:
            credential_decl(service, schema_of(provider), types_known=known)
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

    The schema default is the resolver's (``rocketlib.config.default_of``): a
    declared default that is a deprecated choice gives way to the first choice
    that is not. A key the schema declares with no default and the config does not set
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
    from rocketlib.config import default_of

    try:
        if schema is None:
            schema = node_config.node_schema(provider)
        index = (
            _index_schema(schema if isinstance(schema, dict) else dict(schema)) if isinstance(schema, Mapping) else None
        )
    except Exception:
        index = None
    values: Dict[str, Any] = {}
    for key, _listed in when:
        value = stored.get(key)
        leaf = index.leaves.get(key) if index is not None else None
        if value is None and leaf is not None:
            value = default_of(leaf.descriptor)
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


def when_holds(when: When, provider: str, stored: Any, schema: Optional[Mapping[str, Any]] = None) -> bool:
    """
    Whether a ``when`` holds on a node's config: the one place that decides one.

    A credentials block's ``when`` (:func:`applies`, whether the node needs
    a connection) is decided here. No ``when`` holds,
    read from nothing, as before ``when`` existed. One holds when the
    node's resolved config (its defaults with the config's values) holds,
    for every key it lists, one of that key's values: a null among them
    (None) is held by a key absent from the resolved config or empty there
    (:func:`_empty`). A config that does not resolve (a pipeline being
    edited) is read as stored: each key's root value, else its schema
    default. Every value is compared as written. A key the schema declares with no default
    that the config does not set is empty, resolved or not. Only a key whose
    value cannot be determined at all (the config does not resolve, holds
    no value for it, and no schema declares it) is unknown: it counts as holding one
    of its values, so the ``when`` holds unless another key's known value
    rules it out, and a node that may need a connection is asked for one,
    a key that may be the connection's secret is dropped (fail closed).

    A key is set only by a value in the config's tree. A ``secureParameters``
    block is not read: the resolver skips one, unopened, so a setting that
    lived only in it is empty here, as it is to the node.

    Args:
        when: The ``when`` pairs (:func:`read_when`).
        provider: The component's provider.
        stored: The component's config as the pipeline stores it.
        schema: The node's resolved schema to resolve against; the engine's
            for ``provider`` when None.

    Returns:
        True when the ``when`` holds; always for none.
    """
    # Step 1: no "when": it holds, nothing resolved
    if not when:
        return True

    # Step 2: the node's resolved config; a key the resolved config does not hold is empty
    config = dict(stored) if isinstance(stored, Mapping) else {}
    missing: Any = None
    try:
        if schema is None:
            view = node_config.resolve_node_config(provider, dict(config))
        else:
            from rocketlib import IJson, resolveConfig

            view = resolveConfig(
                schema if isinstance(schema, dict) else dict(schema), IJson.toDict(dict(config)), provider=provider
            )
        values: Mapping[str, Any] = view.to_dict()
    except Exception:
        # Step 3: a config that does not resolve: each key as stored, else
        # its default; a key with neither cannot be determined
        values, missing = _stored_when_values(when, provider, config, schema), _UNKNOWN

    # Step 4: each key whose value is determined holds one of its values
    for key, listed in when:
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

    The door every per-node reader goes through (a validation, a start and a
    credential fetch), so whether a node needs a connection is decided in one
    place (:func:`applies`). A node whose declaration does not apply is a
    node whose service declares none: no connection is asked of it or
    refused for it, a connection name in its config is an unknown key, and
    its credential call is refused in words.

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
    # A declaration of the server's own internal type (an org's run-log key) is no node's: the node reads as one
    # that declares nothing, so no validation, start or fetch ever names that type for it
    if decl is None or is_internal_type(decl.type) or not applies(decl, provider, stored):
        return None
    return decl


# ==== The scopes ================================================================


@dataclass(frozen=True)
class NodeScopes:
    """
    The values one node stores for its scoped settings, read from its config.

    Kept on the control, where a start checks them against the connection's
    map, and another caller's credential fetch checks them again against that
    caller's own connection.

    Attributes:
        values: ``(setting, value)`` pairs in declaration order; the value is
            None for a setting the node stores no value for.
        segments: The settings whose value is one URL path segment
            (``ScopeField.segment``).
        defaulted: The settings the node stores no value for that take a
            declared default at use, where the node checks it.
    """

    values: Tuple[Tuple[str, Any], ...] = ()
    segments: FrozenSet[str] = frozenset()
    defaulted: FrozenSet[str] = frozenset()


def _empty_value(value: Any) -> bool:
    """Whether a scoped setting's value is none: absent, empty text, or an empty list."""
    return value is None or value == '' or (isinstance(value, (list, tuple)) and not value)


def _declared_default(field_name: str, schema: Optional[Mapping[str, Any]]) -> Any:
    """The value a setting takes when nothing is stored for it (``rocketlib.config.default_of``), or None."""
    if not isinstance(schema, Mapping):
        return None
    try:
        index = _index_schema(schema if isinstance(schema, dict) else dict(schema))
    except Exception:
        return None
    leaf = next((leaf for leaf in index.leaves.values() if leaf.name == field_name), None)
    return default_of(leaf.descriptor) if leaf is not None else None


def node_scopes(
    decl: CredentialDecl, values: Mapping[str, Any], node_id: str, schema: Optional[Mapping[str, Any]] = None
) -> NodeScopes:
    """
    The values a node uses for its scoped settings, in declaration order.

    Read from the node's config as the ``.pipe`` stores it, so they are the
    same for every caller. A setting with no value stored is kept as None,
    whatever its declared default: the node checks the value it uses on each
    use (``Credential.require``), and only a connection that allows nothing
    there refuses it now (:func:`not_allowed`). Its declared default
    (``rocketlib.config.default_of``, never a deprecated choice) still picks
    a selector's branch: a branch that takes a typed value
    (``connection_scopes.typed_field``) is read as the value typed in its
    field, as the node reads it.

    Args:
        decl: The node's declaration.
        values: The node's resolved config, as the ``.pipe`` stores it.
        node_id: The node's id, for the refusal.
        schema: The node's resolved schema, for the declared defaults; None reads none.

    Returns:
        The values.

    Raises:
        TaskError: TASK_INVALID_ARGUMENT naming the node and the setting,
            never its value: a text setting's value that is not text, or that
            its rule refuses (``scopes.value_refusal``: a "\\", "%", a dot
            segment, a control character, a pattern character "*", "?", "["
            or "]", and a "/" for a setting declared one path segment); a
            number setting's value that is no number. A choice's value is the
            node's own, so it may hold "/".
    """

    def refuse(message: str) -> TaskError:
        return TaskError(TaskError.INVALID_ARGUMENT, f'Node "{node_id}": {message}', field=node_id)

    found: List[Tuple[str, Any]] = []
    defaulted: Set[str] = set()
    for scope in decl.scopes:
        value = values.get(scope.field)
        # Nothing stored: the declared default picks the branch, and the node checks the value at use
        default = _declared_default(scope.field, schema) if _empty_value(value) else None
        # A selector's branch that takes a typed value: the node uses what is typed there, and so does the check
        typed = typed_field(scope.field, schema, value if default is None else default)
        if typed is not None:
            value = values.get(typed)
        elif not _empty_value(default):
            # An empty default gives the node nothing to use: still a choice the person must make
            defaulted.add(scope.field)
        # A login type's database is stripped as its node strips it before login
        if decl.login and isinstance(value, str):
            value = value.strip()
        if _empty_value(value):
            found.append((scope.field, None))
            continue
        members = list(value) if isinstance(value, (list, tuple)) else [value]
        if scope.kind == TEXT:
            if not all(isinstance(member, str) and member for member in members):
                raise refuse(f'{scope.field} holds a value that is not a name')
            kept = all(
                text_value_ok(member, segment=scope.segment) and not is_scope_pattern(member) for member in members
            )
            if not kept:
                raise refuse(value_refusal(scope.field, segment=scope.segment))
        elif scope.kind == NUMBER:
            if not all(isinstance(member, (int, float)) and not isinstance(member, bool) for member in members):
                raise refuse(f'{scope.field} holds a value that is not a number')
        found.append((scope.field, tuple(value) if isinstance(value, list) else value))
    segments = frozenset(scope.field for scope in decl.scopes if scope.segment)
    return NodeScopes(tuple(found), segments, frozenset(defaulted))


# ==== The refusal ===============================================================


def shortfall(scopes: NodeScopes) -> List[Dict[str, Any]]:
    """
    Every scoped value a node stores, as a refusal lists it: ``[{field, value}]``.

    Read from the ``.pipe`` alone, never from a row: the list a refusal gives
    anyone who may not see the node's connection.

    Args:
        scopes: The node's values.

    Returns:
        The list; a list value as a list, an absent one as None.
    """
    return [{'field': setting, 'value': _shown_value(value)} for setting, value in scopes.values]


def _shown_value(value: Any) -> Any:
    """A stored value as a refusal carries it: a list for a list, anything else as it is."""
    return list(value) if isinstance(value, tuple) else value


def not_allowed(allowed: Mapping[str, Any], scopes: NodeScopes) -> List[Dict[str, Any]]:
    """
    The scoped values a connection does not allow: ``[{field, value}]``, in the node's order.

    A value is allowed when the connection's entry for its setting admits it
    (``ai.common.scopes.allows``, the comparison the node makes too). A
    setting the node stores no value for is refused only when the connection
    allows nothing there (``ai.common.scopes.allows_some``), whatever its
    declared default: the value may arrive with each call (a chat node's
    model), and the node checks every value it uses (``Credential.require``),
    its declared default included, taking the one exact value when the
    connection allows exactly one and it declares no default
    (``Credential.only``).

    Args:
        allowed: The connection's map (``AccountRef.scopes``).
        scopes: The node's values.

    Returns:
        What is not allowed; empty when everything is.
    """
    lacks: List[Dict[str, Any]] = []
    for setting, value in scopes.values:
        entry = (allowed or {}).get(setting)
        held = allows_some(entry) if value is None else allows(entry, value, segment=setting in scopes.segments)
        if not held:
            lacks.append({'field': setting, 'value': _shown_value(value)})
    return lacks


def unchosen_text(name: str, setting: str) -> str:
    """
    A validation's warning for a node that stores no value where its connection allows several.

    Args:
        name: The connection's name.
        setting: The setting's short name.

    Returns:
        The sentence.
    """
    noun = setting_words(setting)
    return f'{name} allows more than one {noun}: choose one for this node, or each call must name one'


def unchosen(allowed: Mapping[str, Any], scopes: NodeScopes) -> List[str]:
    """
    The scoped settings a node stores no value for where its connection allows more than one: a validation's warning.

    A setting with a declared default is not listed: the node uses that default
    where a call names no value, and checks it there.

    Args:
        allowed: The connection's map (``AccountRef.scopes``).
        scopes: The node's values.

    Returns:
        The settings' names, in the node's order.
    """
    return [
        setting
        for setting, value in scopes.values
        if value is None
        and setting not in scopes.defaulted
        and allows_some((allowed or {}).get(setting))
        and only((allowed or {}).get(setting)) is None
    ]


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


def _lacking(lacks: Sequence[Mapping[str, Any]]) -> str:
    """
    What a connection does not allow, in words: each value after its setting's name.

    Args:
        lacks: ``[{field, value}]`` (:func:`not_allowed`).

    Returns:
        The words, for example ``model claude-opus-4-6, any database``.
    """
    words = []
    for lack in lacks:
        noun, value = setting_words(str(lack.get('field') or '')), lack.get('value')
        if _empty_value(value):
            words.append(f'any {noun}')
        elif isinstance(value, (list, tuple)):
            words.append(f'{noun} {", ".join(str(member) for member in value)}')
        else:
            words.append(f'{noun} {value}')
    return ', '.join(words)


def _no_mode(decl: CredentialDecl, mismatch: Mismatch) -> bool:
    """
    Whether a connection that differs by its credential mode states none of its type's: none, or one the type lacks.

    Args:
        decl: The node's declaration.
        mismatch: How the connection differs: by its mode (``MODE_FIELD``), its wanted value the mode it states.

    Returns:
        True when its owner must save it again with a mode, rather than pick a connection in a mode the node takes;
        a mode stated where the type's modes are not known here is read as one of them.
    """
    if not mismatch.wanted:
        return True
    modes = _type_modes(decl.type)
    return bool(modes) and mismatch.wanted not in modes


def missing_text(
    decl: CredentialDecl,
    reason: str,
    *,
    name: Optional[str] = None,
    level: Optional[str] = None,
    shown: bool = False,
    lacks: Sequence[Mapping[str, Any]] = (),
    mismatch: Optional[Mismatch] = None,
) -> str:
    """
    Why one node cannot start, as one short sentence: a ``missing`` entry's and a validation entry's ``text``.

    The sentence names no node (a client prints it after the node's id) and the refusal's message wraps it
    (:func:`node_refusal`), so a run's ``TASK_AUTH_REQUIRED`` and a validation's error say the same. It names the node's
    connection by the name the node gives and whose it is; what a connection lacks, or the value it is for, is
    said only to a person who can view it (``shown``). It names no place to fix it: where connections live
    differs between the web app, VS Code and the desktop.

    Args:
        decl: The node's declaration.
        reason: One of :data:`REASON_CODES` but the two consent reasons.
        name: The name the node gives its connection.
        level: Whose connection the name found: ``user``, ``team`` or ``org``.
        shown: The person told can view that connection.
        lacks: For :data:`NOT_ALLOWED`, what the connection does not allow (``[{field, value}]``).
        mismatch: For :data:`CONNECTION_MISMATCH`, how the connection differs.

    Returns:
        The sentence.
    """
    whose = _WHOSE.get(level or '', 'whose it is not said')
    if reason == NO_CONNECTION_NAME:
        sentence = 'has no connection yet: pick one in its settings, or add one'
    elif reason == NAME_NOT_FOUND:
        sentence = f'no {_type_label(decl.type)} connection called "{name}" is available to you'
    elif reason == CONNECTION_DISABLED:
        sentence = f'{name} ({whose}) is disabled'
    elif reason == SIGN_IN_NEEDED:
        sentence = f'{name} ({whose}) needs signing in again'
    elif reason == NOT_ALLOWED:
        what = _lacking(lacks) if shown else 'everything the node needs'
        sentence = f'{name} ({whose}) does not allow {what}'
    elif reason == CONNECTION_MISMATCH and mismatch is not None and mismatch.field == MODE_FIELD:
        # A connection stating none of its type's modes is saved again with one; one in another mode is replaced
        if _no_mode(decl, mismatch):
            sentence = f'{name} ({whose}) {NO_MODE_TEXT}'
        else:
            sentence = f'{name} ({whose}) is not in a credential mode this node takes ({mismatch.held})'
    elif reason == CONNECTION_MISMATCH and mismatch is not None and shown:
        sentence = f'{name} ({whose}) is for the {mismatch.field} "{mismatch.wanted}", not "{mismatch.held}"'
    elif reason == CONNECTION_MISMATCH and mismatch is not None:
        sentence = f'{name} ({whose}) is for another {mismatch.field}'
    elif reason == NO_KEYRING:
        sentence = NO_KEYRING_TEXT
    else:
        sentence = UNAVAILABLE_TEXT
    return sentence


def node_refusal(entry: Mapping[str, Any]) -> str:
    """
    How one node a run cannot start is named in a refusal's message: ``"<node>" (<type>: <sentence>)``.

    Args:
        entry: A ``missing`` entry (:class:`CredentialMissing`).

    Returns:
        The words the message joins for the node.
    """
    return f'"{entry["node"]}" ({entry["type"]}: {entry["text"]})'


class CredentialMissing(Exception):
    """
    One node a run cannot start: one entry of its ``TASK_AUTH_REQUIRED``, and why.

    Attributes:
        code: The reason, one of :data:`REASON_CODES` but the two consent reasons.
        account: The connection the node's name found, or None when it found none.
        shown: The person told can view that connection.
        entry: ``{node, type, label, name?, reason, level?, credentialId?, scopes?, text}``, as the refusal's
            ``missing`` lists it. ``name`` is the name the node gives (none for :data:`NO_CONNECTION_NAME`);
            ``level`` is whose connection the name found; ``credentialId`` names it only to a person who can
            view it; ``scopes`` is, for :data:`NOT_ALLOWED`, ``[{field, value}]``: what it does not allow (to
            a person who cannot view it, every scoped value the node stores, read from the ``.pipe``);
            ``text`` is :func:`missing_text`.
    """

    def __init__(
        self,
        node_id: str,
        decl: CredentialDecl,
        reason: str,
        *,
        name: Optional[str] = None,
        account: Optional[AccountRef] = None,
        shown: bool = False,
        lacks: Sequence[Mapping[str, Any]] = (),
        scopes: Optional[NodeScopes] = None,
        mismatch: Optional[Mismatch] = None,
    ) -> None:
        """
        Args:
            node_id: The node's id.
            decl: Its declaration.
            reason: Why, one of :data:`REASON_CODES` but the two consent reasons.
            name: The name the node gives its connection.
            account: The connection the name found.
            shown: The person told can view that connection.
            lacks: For :data:`NOT_ALLOWED`, what the connection does not allow (``[{field, value}]``).
            scopes: The node's values, listed whole to a person who cannot view the connection.
            mismatch: For :data:`CONNECTION_MISMATCH`, how the connection differs.
        """
        super().__init__(f'{node_id}: {reason}')
        self.code = reason
        self.account = account
        self.shown = shown
        level = account.scope if account is not None else None
        entry: Dict[str, Any] = {'node': node_id, 'type': decl.type, 'label': _type_label(decl.type)}
        if name is not None:
            entry['name'] = name
        entry['reason'] = reason
        if level is not None:
            entry['level'] = level
        if account is not None and shown:
            entry['credentialId'] = account.row_id
        if reason == NOT_ALLOWED:
            listed = shortfall(scopes) if scopes is not None else []
            entry['scopes'] = [dict(lack) for lack in lacks] if shown else listed
        entry['text'] = missing_text(
            decl,
            reason,
            name=name,
            level=level,
            shown=shown,
            lacks=lacks,
            mismatch=mismatch,
        )
        self.entry = entry


def unavailable(node_id: str, decl: CredentialDecl, name: Optional[str]) -> Dict[str, Any]:
    """
    The one entry a refusal gives for a node on another person's run, whatever their lookup found.

    The same for no connection, a disabled one, one for another value and one that does not allow enough, so no
    entry tells one from another: the node, its type, the name its ``.pipe`` gives and :data:`UNAVAILABLE`. No
    connection id, level or scope.

    Args:
        node_id: The node's id.
        decl: Its declaration.
        name: The name the node gives its connection.

    Returns:
        The entry.
    """
    return CredentialMissing(node_id, decl, UNAVAILABLE, name=name).entry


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


# ==== The lookup ================================================================


def connection_name(node_id: str, stored: Mapping[str, Any]) -> Optional[str]:
    """
    The name a node's config gives its connection (:data:`~rocketlib.config.CONNECTION_KEY`), as written.

    Args:
        node_id: The node's id, for the refusal.
        stored: The node's config as the ``.pipe`` stores it.

    Returns:
        The name; None when the config gives none, or an empty or blank one.

    Raises:
        TaskError: TASK_INVALID_ARGUMENT for a value that is not text.
    """
    value = stored.get(CONNECTION_KEY)
    if value is None:
        return None
    if not isinstance(value, str):
        raise TaskError(
            TaskError.INVALID_ARGUMENT,
            f'Node "{node_id}": "{CONNECTION_KEY}" is the name of a connection, written as text',
            field=node_id,
        )
    return value if value.strip() else None


def node_title(component: Mapping[str, Any], provider: str) -> str:
    """
    A node's title for people: the name the pipeline gives the component, else its service's title.

    Args:
        component: The component as the pipeline writes it.
        provider: Its provider.

    Returns:
        The title; the provider when neither gives one.
    """
    name = component.get('name')
    if isinstance(name, str) and name.strip():
        return name
    # Imported here: tests replace the engine's lookup on the module
    from rocketlib import IJson, getServiceDefinition

    from . import node_store

    definition = getServiceDefinition(provider)
    definition = IJson.toDict(definition) if definition is not None else node_store.served(provider)
    title = definition.get('title') if isinstance(definition, Mapping) else None
    return title if isinstance(title, str) and title.strip() else provider


def stray_connection(node_id: str, stored: Any) -> Optional[str]:
    """
    Why a node that takes no connection here holds a connection name: the resolver's words for an unknown key.

    For a node whose service declares no credential, or whose declaration's ``when`` does not hold on its config
    (:func:`node_credential`).

    Args:
        node_id: The node's id.
        stored: The node's config as the ``.pipe`` stores it.

    Returns:
        The refusal, or None when the config holds no connection name.
    """
    if not isinstance(stored, Mapping) or CONNECTION_KEY not in stored:
        return None
    return f'Node "{node_id}": unknown config key "{CONNECTION_KEY}": the node takes no connection here'


def person_levels(user_id: Any, team_id: Any, org_id: Any) -> Levels:
    """
    The levels a lookup reads for a person, in order: their own, their home team's, their organization's.

    Args:
        user_id: The person; '' for a run with no person.
        team_id: Their home team (a team publication's run with no person: that team); '' for none.
        org_id: The organization.

    Returns:
        ``(kind, owner id)`` for each level that has an owner.
    """
    pairs = (('user', user_id), ('team', team_id), ('org', org_id))
    return tuple((kind, str(owner)) for kind, owner in pairs if owner)


def unattended_personal(control: 'TaskControl') -> bool:
    """
    Whether a control runs a personal publication with no person behind it (a schedule, a webhook, a run-now).

    Args:
        control: The control, its identity and publication set.

    Returns:
        True for a publication's run with no caller whose audience is a person.
    """
    if control.caller_id or control.deployment is None:
        return False
    return parse_audience(control.deployment.team_id).kind == KIND_USER


async def require_publisher(control: 'TaskControl') -> None:
    """
    Refuse a personal publication's run with no person once its publisher has left the organization.

    Asked at every start and restart of such a run, whatever its nodes (``TaskServer._build_spec``). Any other run
    is not asked about. Membership is read now, from the account (``AccountBase.is_org_member``): the run carries no
    session of its publisher. A member in no team, who is no admin, is a member.

    Args:
        control: The control, its identity and publication set.

    Raises:
        TaskError: TASK_AUTH_REQUIRED with ``reason`` :data:`PUBLISHER_LEFT` and no ``missing`` entry.
        NoAccountCheck: An account that cannot say; the run does not start.
    """
    if not unattended_personal(control):
        return
    from ai.account import account

    if not await account.is_org_member(str(control.orgId or ''), str(control.userId or '')):
        raise TaskError(
            TaskError.AUTH_REQUIRED,
            'The pipeline was published by a person who is no longer a member of the organization, '
            'so it does not run without a person',
            reason=PUBLISHER_LEFT,
            missing=[],
        )


async def run_levels(control: 'TaskControl') -> Levels:
    """
    The levels a control's run looks its nodes' names up in.

    A person's run: theirs, their home team's (the control's team layer) and their organization's, whoever
    published the pipeline. A run with no person: the levels of the publication it runs (a team's: the team and
    the organization; an organization's or a public one: the organization). A personal publication's run with no
    person uses its publisher's levels: theirs, the home team they have now (``AccountBase.member_home_team``),
    never the team stamped on the publication, and their organization's (whether they are still a member of the
    organization is :func:`require_publisher`'s, asked before).

    Args:
        control: The control, its identity and publication set.

    Returns:
        The levels.

    Raises:
        NoAccountCheck: An account that cannot say a publisher's home team; the run does not start.
    """
    if not unattended_personal(control):
        return person_levels(control.userId, control.env_team, control.orgId)

    # Read now, from the account: the run carries no session of its publisher
    from ai.account import account

    home = await account.member_home_team(str(control.orgId or ''), str(control.userId or ''))
    return person_levels(control.userId, home or '', control.orgId)


async def look_up(
    node_id: str,
    decl: CredentialDecl,
    stored: Mapping[str, Any],
    scopes: Optional[NodeScopes],
    *,
    org_id: str,
    levels: Levels,
    seen: FrozenSet[Tuple[str, str]] = frozenset(),
) -> AccountRef:
    """
    The connection one node runs on: its name, looked up at the first level that holds it (the one rule).

    A start, a validation and another caller's credential fetch all ask this. The name is the node config's
    own; the levels are the run's (:func:`run_levels`) or the person's (:func:`person_levels`), never a request's.
    The first level holding a connection of the node's type by that name answers, names compared without regard
    to case, and nothing falls through to the next level: a connection there that is disabled, needs signing in
    again, is for another value than the node's (``matches``) or does not allow a value the node stores for a
    scoped setting (:func:`not_allowed`) refuses the node.

    Args:
        node_id: The node's id.
        decl: The node's declaration (:func:`node_credential`).
        stored: The node's config as the ``.pipe`` stores it.
        scopes: The node's scoped values; None when they cannot be read (a validation of a config that does not
            resolve), which leaves out the check of what the connection allows.
        org_id: The organization the levels are in.
        levels: The levels to look in, in order.
        seen: The levels whose connections the person told can view (:func:`levels_seen`): a refusal identifies a
            connection, and says what it lacks, only at one of them.

    Returns:
        The connection.

    Raises:
        CredentialMissing: Every reason of :data:`REASON_CODES` but :data:`UNAVAILABLE` and the two consent reasons.
        TaskError: TASK_INVALID_ARGUMENT for a connection name that is not text.
    """
    # Step 1: the name, from the node's own config
    name = connection_name(node_id, stored)
    if name is None:
        raise CredentialMissing(node_id, decl, NO_CONNECTION_NAME)
    backend = keyring_backend()
    if backend is None:
        raise CredentialMissing(node_id, decl, NO_KEYRING, name=name)

    # Step 2: a name no connection can have finds nothing, and is never sent to the keyring
    try:
        clean_name(name)
    except ValueError:
        raise CredentialMissing(node_id, decl, NAME_NOT_FOUND, name=name) from None

    # Step 3: the first level that holds it; the keyring may block, so it is asked off the loop
    account = None
    if org_id and levels:
        try:
            account = await asyncio.to_thread(
                backend.named, org_id=org_id, levels=list(levels), provider=decl.type, name=name
            )
        except KeyringOff:
            raise CredentialMissing(node_id, decl, NO_KEYRING, name=name) from None
    if account is None or account.provider != decl.type or is_internal_type(account.provider):
        raise CredentialMissing(node_id, decl, NAME_NOT_FOUND, name=name)

    # Step 4: the connection found refuses for itself; nothing falls through
    shown = (account.scope, dict(levels).get(account.scope, '')) in seen
    found = {'name': name, 'account': account, 'shown': shown}
    if account.status == 'auth_required':
        raise CredentialMissing(node_id, decl, SIGN_IN_NEEDED, **found)
    if account.status != 'active':
        raise CredentialMissing(node_id, decl, CONNECTION_DISABLED, **found)
    # A connection whose sealed secret no longer opens (a seal copied from another row, or damaged) cannot run
    # the node: refused here, at start, rather than when the node first asks for its secret. Its owner fixes it
    # by entering the secret again, so it is said as SIGN_IN_NEEDED: the connection is not disabled. The check is
    # looked up on the backend's class, so an object that answers every name (a recording fake) is not taken for
    # a backend that can open a seal
    seal_opens = getattr(type(backend), 'seal_opens', None)
    if callable(seal_opens) and not await asyncio.to_thread(seal_opens, backend, account.row_id):
        raise CredentialMissing(node_id, decl, SIGN_IN_NEEDED, **found)
    mismatch = match_problem(decl, account, stored)
    if mismatch is not None:
        raise CredentialMissing(node_id, decl, CONNECTION_MISMATCH, mismatch=mismatch, **found)

    # Step 5: every value the node stores for a scoped setting within what the connection allows there
    if scopes is None:
        return account
    lacks = not_allowed(account.scopes, scopes)
    if lacks:
        raise CredentialMissing(node_id, decl, NOT_ALLOWED, lacks=lacks, scopes=scopes, **found)
    return account


def declared_wrongly(provider: str, error: Exception) -> str:
    """The one text for a node whose services.json breaks a loader rule (spec §6, V1), a run's and a validation's."""
    return f'The services.json of {provider} declares its credential wrongly: {error}'


def read_scopes(decl: CredentialDecl, provider: str, stored: Mapping[str, Any], node_id: str) -> NodeScopes:
    """
    A node's scopes from its config as the ``.pipe`` stores it, resolved as the node resolves it.

    The one reading a run and a validation make.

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
    return node_scopes(decl, view.to_dict(), node_id, node_config.node_schema(provider))


# ==== The validation ============================================================


#: A validation's warning when the keyring did not answer a lookup: the
#: connections were not all checked, which a reply with no finding would not say
KEYRING_SILENT = 'Connections could not be checked: the keyring did not answer'

#: The sentence of a validation entry whose lookup the keyring did not answer
_SILENT_ENTRY = 'The keyring did not answer, so this connection was not looked up'


@dataclass
class CredentialCheck:
    """
    What a validation's credential checks found (:func:`check_credentials`).

    Attributes:
        errors: Error entries as validation lists them, ``{id, message}``:
            the node's id and why, the run's own text.
        warnings: Warning entries as validation lists them, ``{message}``:
            :data:`KEYRING_SILENT` when a lookup failed; and ``{id, message}``
            for a node that stores no value for a scoped setting its
            connection allows several values of (:func:`unchosen_text`).
        bindings: One entry per node whose declaration applies (so it needs a
            connection now), in the pipeline's order: ``{node, title, type,
            label, name, status, reason?, message?, level?, connection?,
            missing?}``. ``title`` is the node's title for people
            (:func:`node_title`). ``name`` is the name the node gives, or
            None. ``message`` is the refusal entry's own sentence
            (:func:`missing_text`), naming no node. ``status`` is
            ``bound`` (found, active, allowed), ``insufficient``
            (:data:`NOT_ALLOWED` or :data:`CONNECTION_MISMATCH`),
            ``unchecked`` (:data:`NO_KEYRING`) or ``unbound`` (every other
            reason). ``level`` is whose connection the name found;
            ``connection`` ``{id, name}`` only for one the person's own
            credentials ``list`` shows them; ``missing`` what a
            :data:`NOT_ALLOWED` one does not allow. Empty when no person is
            looked up for.
    """

    errors: List[Dict[str, Any]] = field(default_factory=list)
    warnings: List[Dict[str, Any]] = field(default_factory=list)
    bindings: List[Dict[str, Any]] = field(default_factory=list)


def _binding(exc: CredentialMissing) -> Dict[str, Any]:
    """
    A validation entry's findings for a node its lookup refused: its status, reason, sentence and connection.

    The sentence is the refusal entry's own (:func:`missing_text`), naming no node: a screen shows it at the node.
    """
    found: Dict[str, Any] = {
        'status': _STATUS_OF.get(exc.code, 'unbound'),
        'reason': exc.code,
        'message': exc.entry['text'],
    }
    if exc.account is not None:
        found['level'] = exc.account.scope
        if exc.shown:
            found['connection'] = {'id': exc.account.row_id, 'name': exc.account.name}
    if exc.code == NOT_ALLOWED:
        found['missing'] = list(exc.entry.get('scopes') or [])
    return found


async def check_credentials(
    components: Iterable[Any],
    *,
    org_id: str = '',
    user_id: str = '',
    team_id: str = '',
    current: Callable[[], bool] = lambda: True,
    told: Any = None,
) -> CredentialCheck:
    """
    A validation's credential checks, for the person validating (spec §6): what a run of theirs would refuse.

    From the ``.pipe`` and the services alone, for each node: a connection
    name on a node that takes none (an unknown key); for each node whose
    declaration applies, its block well formed (V1) and each scoped text
    value one plain name (:func:`node_scopes`). Then, for a
    person in an organization, the connection each node's name finds on
    their levels (:func:`look_up`, the start's own rule and words). A whole
    pipeline and a single component are checked alike, and nothing is
    written. A keyring that does not answer stops the lookups and adds a
    warning (:data:`KEYRING_SILENT`), the findings of the lookups made before
    it kept. A component whose config does not fit its schema is the config
    check's error, not repeated here; its connection is still looked up.

    Args:
        components: The pipeline's components as submitted.
        org_id: The person's organization; '' looks nothing up.
        user_id: The person; '' looks nothing up.
        team_id: Their home team ('' for none).
        current: Whether the session is still that person's, asked before
            and after each lookup: once it is not, no lookup is made and none
            is answered, only the checks of the ``.pipe`` alone.
        told: The validating person's session (``AccountInfo``): a connection
            their credentials ``list`` does not show them (:func:`levels_seen`)
            is named by its level alone. None names none.

    Returns:
        The errors, the warnings, and each credentialed node's entry (``bindings``).
        With no person, or a session that changed, the ``.pipe``'s own errors alone.
    """
    check = CredentialCheck()
    pipe_errors: List[Dict[str, Any]] = []
    # Each node to look up, with the entry its lookup's result goes to: its own, or, for a
    # second component of an id, one the answer never holds (so it cannot reach the first's)
    nodes: List[Tuple[str, CredentialDecl, Mapping[str, Any], Optional[NodeScopes], Dict[str, Any]]] = []
    entries: Dict[str, Dict[str, Any]] = {}

    with _service_credential_scope():
        for component in components:
            if not isinstance(component, Mapping):
                continue
            node_id, provider = component.get('id'), component.get('provider')
            if not isinstance(node_id, str) or not node_id or not isinstance(provider, str) or not provider:
                continue
            stored = component.get('config')
            if stored is not None and not isinstance(stored, Mapping):
                continue
            stored = stored or {}

            # Step 1: the block (V1), when it applies to this node (``when``); a node it does not apply to names no
            # connection
            try:
                decl = node_credential(provider, stored)
            except ValueError as exc:
                pipe_errors.append({'id': node_id, 'message': declared_wrongly(provider, exc)})
                continue
            if decl is None:
                stray = stray_connection(node_id, stored)
                if stray is not None:
                    pipe_errors.append({'id': node_id, 'message': stray})
                continue

            # Step 2: the name, as text
            try:
                name = connection_name(node_id, stored)
            except TaskError as exc:
                pipe_errors.append({'id': node_id, 'message': str(exc)})
                name = None
            entry: Dict[str, Any] = {
                'node': node_id,
                'title': node_title(component, provider),
                'type': decl.type,
                'label': _type_label(decl.type),
                'name': name,
            }
            # A second component of the same id (the engine's structural error names it): its own checks still run,
            # and the answer keeps one entry per id, the first's, which this one's lookup never writes to
            if node_id not in entries:
                entries[node_id] = entry
                check.bindings.append(entry)

            # Step 3: its scoped values from the .pipe
            scopes: Optional[NodeScopes] = None
            try:
                scopes = read_scopes(decl, provider, stored, node_id)
            except TaskError as exc:
                pipe_errors.append({'id': node_id, 'message': str(exc)})
            except Exception:
                # A config that does not fit its schema: the config check's error
                scopes = None
            nodes.append((node_id, decl, stored, scopes, entry))

    # Step 4: with no person, or a session no longer theirs, the .pipe's own checks alone
    check.errors.extend(pipe_errors)
    if not (org_id and user_id) or not current():
        check.bindings = []
        return check

    # Step 5: the connection each node's name finds on the person's levels, and what it allows
    levels = person_levels(user_id, team_id, org_id)
    seen = await levels_seen(told)
    found: List[Dict[str, Any]] = []
    choose: List[Dict[str, Any]] = []
    looked: Dict[int, Dict[str, Any]] = {}
    silent = False
    for index, (node_id, decl, stored, scopes, _entry) in enumerate(nodes):
        if not current():
            check.bindings = []
            return check
        try:
            account = await look_up(node_id, decl, stored, scopes, org_id=org_id, levels=levels, seen=seen)
        except CredentialMissing as exc:
            looked[index] = _binding(exc)
            if exc.code != NO_KEYRING:
                found.append({'id': node_id, 'message': looked[index]['message']})
            continue
        except TaskError:
            # A name that is not text: the .pipe's own error above, and nothing to look up
            looked[index] = {'status': 'unbound', 'reason': NAME_NOT_FOUND}
            continue
        except Exception as exc:
            # A keyring that cannot answer makes no more of these checks: a validation does not fail over it,
            # and says the connections were not all checked. The type only: its error may name a row
            warning(f'The connections of a validated pipeline were not checked: {type(exc).__name__}')
            silent = True
            break
        bound: Dict[str, Any] = {'status': 'bound', 'level': account.scope}
        if (account.scope, dict(levels).get(account.scope, '')) in seen:
            bound['connection'] = {'id': account.row_id, 'name': account.name}
        looked[index] = bound
        # A setting the node stores no value for where the connection allows several: each call must name one
        for setting in unchosen(account.scopes, scopes) if scopes is not None else ():
            choose.append({'id': node_id, 'message': unchosen_text(account.name, setting)})

    # Every way out, a keyring that failed included: what the lookups found is answered only while the session
    # is still this person's
    if not current():
        check.bindings = []
        return check
    check.errors.extend(found)
    check.warnings.extend(choose)
    if silent:
        check.warnings.append({'message': KEYRING_SILENT})
    for index, (*_, entry) in enumerate(nodes):
        entry.update(looked.get(index) or {'status': 'unchecked', 'reason': NO_KEYRING, 'message': _SILENT_ENTRY})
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
        account: The keyring row the node runs on: the connection its name found.
        scopes: The values the node stores for its scoped settings, which
            another caller's fetch is checked against again.
        value: What the node's config carries under the reserved key
            ``credential``; never changed in place (a copy that names
            another control is a new record).
    """

    account: AccountRef
    scopes: NodeScopes
    # Not hashed: a dict is not hashable, and the row and scopes already tell two apart
    value: Dict[str, Any] = field(hash=False)


#: A connection-field placeholder of a pinned endpoint key (``state_key.STATE_KEY_FIELD``).
_STATE_FIELD = re.compile(r'\{=([^{}|]+)\}')

#: The connection fields a pinned endpoint key may hold: the S3 access key ID, which the key held and every object
#: URL showed. A pin naming any other field gives no key: the pin is in the node's config, which a pipe's author can
#: write, so it is held to the node's own rule (its services file's ``stateKeyRule``)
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


#: The connection field a store node's connection keeps its store's address in.
_STORE_FIELD = 'endpoint'


def fill_state_key(pin: Any, account: AccountRef, rule: Any) -> Optional[str]:
    """
    The endpoint key a store node runs with, from its pin and its run's connection.

    A store node that keeps an endpoint key from before it keyed by its
    connection holds it as a pin (``state_key``): the key named the node's
    delta state and the authority of every object URL it produced, so with it
    the node neither scans in full again nor makes new URLs. The pin holds
    while the run's connection is for the store the key belongs to: the host
    (and a port other than 80 or 443, and a base path:
    ``state_key.store_pattern``, the one normalisation both sides use) of the
    connection's store (its ``endpoint`` field, else its saved origin) matches
    one of the pin's ``store`` patterns, exactly or as a ``.suffix``; on AWS's
    own domains a suffix holds only for an S3 service endpoint
    (``state_key.store_holds``). A connection for another store gets no key,
    so the node keys by its connection and scans in full once.

    A ``{=field}`` placeholder is filled from the connection's fields. THE
    ONE EXCEPTION to "the engine never sees the connection": the S3 key held
    the pipe's access key ID, so the key the engine gets holds the
    connection's accessKeyId, a PLAIN field of the type, exactly what the
    engine held and what every object URL showed. Nothing else of the
    connection goes with it: a placeholder naming any other field
    (:data:`_STATE_FIELDS`), or a field the type declares ``"secret": true``,
    is never filled, and the pin then gives no key.

    The pin itself must be one the node's rule makes (``state_key.pin_store``
    against the services file's ``stateKeyRule``): it sits in the node's
    config, which a pipe's author can write, and the key it fills is the
    endpoint's subkey: the authority of every object URL the node makes and
    the service's ``key`` (``IServiceEndpoint::getConfig``). The store nodes
    with a rule (objstore, azure) declare no ``sync`` capability, so the
    engine never opens its key store under that subkey (endpoint.cpp, only
    for SYNC endpoints): a key reaches no state another caller holds. A pin
    of the author's own making (another store's key, store patterns wider
    than the key's own store) still gives no key, and a log line says so.

    A pin with no ``store`` takes the store the rule makes from its key
    (``state_key.pin_store``).

    Args:
        pin: The node's pin: ``{"key": template, "store": [patterns]}``, or
            ``{"key": template}`` with no store.
        account: The keyring row the node runs on (its non-secret fields only).
        rule: The node's ``stateKeyRule`` (``state_key.state_key_rule``).

    Returns:
        The key, or None when the pin is malformed or not one the rule
        makes, the connection is for another store, or a placeholder names a field that is not the access
        key ID, or is secret, unknown or empty.
    """
    if not isinstance(pin, Mapping):
        return None
    template = pin.get('key')
    if not isinstance(template, str) or not template:
        return None
    patterns = pin_store(rule, pin)
    if patterns is None:
        warning(PIN_REFUSED)
        return None

    # Step 1: the store the key belongs to: the connection's endpoint field (both store
    # types with a rule, s3 and azure_blob, keep their address there), else its saved origin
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


def with_connection(value: Mapping[str, Any], connection: str, account: AccountRef) -> Dict[str, Any]:
    """
    A node's resolved credential value with its connection's id and, when the keyring keeps one, the row's revision.

    The revision moves on every write of the row (a rotation, a field edit, a scope edit, a status change) and is
    never a secret. The value is part of what the global key hashes (``TaskControl.resolved_caller_config``), so a
    start after a write builds its IGlobals under a new key, whose credential fetch reads the row as it is now. A
    control already running is reached by the release on edit instead (``TaskServer.connection_changed``).

    Args:
        value: The value as resolved (``node``, ``control``, ``type``).
        connection: The connection's id.
        account: The row; its ``revision`` is read.

    Returns:
        A new dict. A backend that keeps no revision (``AccountRef.revision`` empty) adds none, and the value is the
        one it was before revisions existed: the connection's edits then reach its nodes through the release on edit
        alone.
    """
    marked = {**value, 'connection': connection}
    revision = getattr(account, 'revision', '') or ''
    if revision:
        marked['revision'] = revision
    return marked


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


def _auth_required(missing: List[Dict[str, Any]]) -> TaskError:
    """Build the ``TASK_AUTH_REQUIRED`` refusal naming every node that cannot run (each entry's ``text``)."""
    nodes = ', '.join(node_refusal(entry) for entry in missing)
    return TaskError(TaskError.AUTH_REQUIRED, f'The pipeline needs a credential for {nodes}', missing=missing)


async def resolve_credentials(control: 'TaskControl', told: Any = None) -> None:
    """
    Resolve every node with a credential: its connection, its scopes and the value its config carries (spec §5).

    Sets ``control.credentials`` (``{node id: NodeCredential}``) to a new
    dict in one assignment, so a reader never sees it half built nor one
    node's connection beside another spec's scopes. Each node's name is
    looked up on the run's levels (:func:`run_levels`, :func:`look_up`), and
    every node that cannot run is named in one refusal.

    A refusal identifies a node's connection (``credentialId``) and says what
    it lacks only to a person who can view it: ``told``, when their own
    credentials ``list`` shows it (:func:`levels_seen`) and the run is their
    own. A team's or the organization's connection they cannot view, or one
    on a run no one is told of, is named by its level alone. A person's own
    connection no one told may view, and every outcome on another person's
    run (a restart by someone other than the run's person), is ONE entry
    (:func:`unavailable`), so none tells whether that person holds a
    connection. A node that names no connection, and a server with no
    keyring, are said to anyone.

    Args:
        control: The control, its identity, config and publication set.
        told: The person the refusal goes to (``AccountInfo``): the caller
            on a start, the restarting person on a restart; None for a run
            no person is told of as it starts (a run-now, a schedule).

    Raises:
        TaskError: TASK_INVALID_ARGUMENT for a pipeline that writes the
            reserved ``credential`` key, a connection name on a node that
            takes none, a name that is not text, or a scope its node's config
            cannot give; TASK_AUTH_REQUIRED for the nodes that cannot run
            (``missing``, one :class:`CredentialMissing` entry each, with the
            node's ``title``, :func:`node_title`).
        ValueError: A ``credentials`` block that breaks a loader rule.
    """
    credentials: Dict[str, NodeCredential] = {}
    missing: List[Dict[str, Any]] = []
    # Another person's run when the person told is not the run's person; their own only when someone is told and
    # is that person IN the run's org. The same person signed into another org (a user-owned run's access survives
    # an org switch) lists that org's connections, never the run's org's, so to them it is another's run too
    others = told is not None and (
        str(getattr(told, 'userId', '') or '') != str(control.userId or '') or _org_of(told) != str(control.orgId or '')
    )
    own = told is not None and not others
    resolved_nodes: List[Tuple[str, CredentialDecl, NodeScopes, Dict[str, Any], Dict[str, Any]]] = []
    # Each credentialed node's title, which its refusal entry carries beside its id
    titles: Dict[str, str] = {}
    components = control.index_map.order((control.pipeline or {}).get('components', []) or [])

    with _service_credential_scope():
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

            # Step 2: only a node whose service declares a credential, that applies to it, has one; any other node
            # names none
            try:
                decl = node_credential(provider, stored)
            except ValueError as exc:
                raise ValueError(declared_wrongly(provider, exc)) from None
            if decl is None:
                stray = stray_connection(node_id, stored)
                if stray is not None:
                    raise TaskError(TaskError.INVALID_ARGUMENT, stray, field=node_id)
                continue
            connection_name(node_id, stored)

            # Step 3: its scoped values, from its config as the .pipe stores it, read before any keyring is
            scopes = read_scopes(decl, provider, stored, node_id)

            # Step 4: the value its config carries: it names the control, so a node with a credential gets an IGlobal
            # of its own control (the global key hashes it), never one another control's caller built
            value = {'node': node_id, 'control': control.control_id, 'type': decl.type}
            resolved_nodes.append((node_id, decl, scopes, value, stored))
            titles[node_id] = node_title(component, provider)

    # Step 5: for a run with a node that takes a connection, the levels its names are looked up on, and the levels
    # whose connections the person told may view, read once; none on another person's run
    levels = await run_levels(control) if resolved_nodes else ()
    seen = await levels_seen(told) if own and resolved_nodes else frozenset()

    keyring_warned = False

    def _warn_keyring(exc: CredentialsError) -> None:
        nonlocal keyring_warned
        if keyring_warned:
            return
        keyring_warned = True
        detail = str(exc) if isinstance(exc, CredentialsFileError) else type(exc).__name__
        warning(f'Server keyring unavailable while starting {control.control_id!r}: {detail}')

    def keyring_fault(exc: CredentialsError, node_id: str, decl: CredentialDecl, stored: Mapping[str, Any]) -> None:
        # A keyring that cannot be read (its file or its key file) is the server's fault, said to anyone as
        # NO_KEYRING ("did not answer"); the fault's own words, which name host paths, go to the server log only
        _warn_keyring(exc)
        entry = CredentialMissing(node_id, decl, NO_KEYRING, name=connection_name(node_id, stored)).entry
        missing.append({'node': node_id, 'title': titles[node_id], **entry})

    for node_id, decl, scopes, value, stored in resolved_nodes:
        # Step 6: the connection the node's name finds, kept with its scopes and value as one record. On another
        # person's run every outcome but what the .pipe or the server says to anyone is the one entry, and so is a
        # person's own connection no one told may view
        try:
            account = await look_up(node_id, decl, stored, scopes, org_id=control.orgId, levels=levels, seen=seen)
        except CredentialMissing as exc:
            hidden_person = exc.account is not None and not exc.shown and exc.account.scope == 'user'
            if (others and exc.code not in (NO_CONNECTION_NAME, NO_KEYRING)) or hidden_person:
                entry = unavailable(node_id, decl, connection_name(node_id, stored))
            else:
                entry = dict(exc.entry)
            missing.append({'node': node_id, 'title': titles[node_id], **entry})
            continue
        except CredentialsError as exc:
            keyring_fault(exc, node_id, decl, stored)
            continue
        credentials[node_id] = NodeCredential(account, scopes, value)

    # Step 7: one refusal naming every node that cannot run, so a client asks for them together. Each entry
    # carries its own sentence (``text``), the very words the message joins
    if missing:
        raise _auth_required(missing)

    # The connection each node runs on, by an id that is the row's alone and no secret (R377):
    # a node keys its own state by it (db_hotdata's scratch database per connection). Asked
    # once no node is missing, so a keyring that cannot say (a file keyring whose key cannot
    # be read) never hides the refusal above; it fails the run on its own
    declared = {node_id: (decl, stored) for node_id, decl, _, _, stored in resolved_nodes}
    for node_id, resolved in list(credentials.items()):
        try:
            connection = await connection_id_of(resolved.account.row_id)
        except CredentialsError as exc:
            keyring_fault(exc, node_id, *declared[node_id])
            continue
        if connection is not None:
            value = with_connection(resolved.value, connection, resolved.account)
            credentials[node_id] = NodeCredential(resolved.account, resolved.scopes, value)
    if missing:
        raise _auth_required(missing)

    # Step 8: every node's record at once, as a new dict. Each node's scopes lie within what the connection its
    # name found allows (Step 6, ``look_up``)
    control.credentials = credentials
