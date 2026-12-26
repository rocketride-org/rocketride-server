# =============================================================================
# MIT License
# Copyright (c) 2024 RocketRide Inc.
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
# =============================================================================

"""
Credential types: the form of a connection of each type, as the engine resolves it.

The engine is the only parser of a type: the one a node declares in its own
``credentials`` block. It hands the server ``{type: resolved type}`` (``rocketlib.getCredentialTypes``),
which :func:`load_credential_types` asks for and keeps from its first answer
that holds a type (the engine reads its services once, as it starts). This
module reads from each type what the connection commands need and builds its
table once: :func:`credential_types`, one object every holder keeps. A type it
cannot read is kept out of the table with its reason.

A resolved type holds:

- ``type``: its name. ``label`` and ``description``: text for people.
- ``properties``: the connection's fields, expanded (``name``, ``path``,
  ``type``, ``title``, ``secret``, ``required``, ``format``, ``trim`` ...), in
  declaration order. None is at ``scopes``: what a connection allows is kept
  beside its fields, by the node settings the type's services scope
  (``ai.modules.task.connection_scopes``).

A type whose connection can log in more than one way holds one selector among
its fields, ``credentialMode`` (:data:`MODE_FIELD`): its value is the credential
mode the connection states and stores, and each of its branches holds the
fields of that mode alone, each kept under its path (``app.privateKey``). A
connection holds its mode, the fields every mode shares and its own mode's
fields, never another mode's (:func:`mode_problem`). A node is handed them by
short name (:func:`served_fields`).

Any other member (a cached answer of an older engine may carry some) is
ignored: a node reaches its provider itself with the fields it is handed.
"""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Dict, FrozenSet, Iterable, Iterator, List, Mapping, Optional, Set, Tuple

#: A type's name, as a node's block names it.
TYPE_NAME = re.compile(r'[a-z0-9_]{1,64}')

#: The name no field of a connection's form may have: what a connection allows is kept beside its fields.
RESERVED_FIELD = 'scopes'

#: The types whose connections log in to a database (its wire protocol is the type's name).
LOGIN_TYPES: FrozenSet[str] = frozenset({'postgres', 'mysql', 'mariadb'})

#: A field whose value is many lines (a PEM key or certificate, a service account's JSON): kept exactly as given.
UNTRIMMED_FORMAT = 'textarea'

#: What is taken off either end of a text value: spaces, tabs, CR and LF.
BLANKS = ' \t\r\n'

#: The one selector a connection's form may hold: its value is the connection's credential mode.
MODE_FIELD = 'credentialMode'

#: The type of a field that holds a sign-in's grant.
SIGN_IN_FIELD_TYPE = 'oauth2'


class CredentialTypeError(ValueError):
    """A credential type that cannot be read, or a name no type has; the message says why, never a secret."""


class ConnectionFieldError(ValueError):
    """
    A connection's field its type cannot take.

    Attributes:
        field: The field's path; the message names it, never its value.
    """

    def __init__(self, field: str, message: str) -> None:
        """
        Args:
            field: The field's path.
            message: Why, naming the field and never its value.
        """
        super().__init__(message)
        self.field = field


@dataclass(frozen=True)
class CredentialType:
    """
    One credential type: the form of its connection.

    Attributes:
        name: The type's name: what a node's block names.
        label: Its name for people.
        description: A sentence for people.
        fields: Its fields' paths, in declaration order: a top-level
            field's is its short name, a credential mode's own field's is
            ``<mode>.<short name>``.
        secret: The fields marked ``"secret": true``: kept in the keyring's seal.
        required: The fields marked ``"required": true``.
        untrimmed: The fields whose value is kept exactly as given: a
            multi-line one (``"format": "textarea"``: a PEM key, a service
            account's JSON) and one declaring ``"trim": false`` (a password).
        defaults: The value each field declaring a ``default`` takes when
            none is entered, by path: what the form fills in, so a
            saved value equal to it was not chosen.
        unsending: The plain fields declaring ``"sending": false``: they
            decide nothing about where a key goes or how safely (a database
            connection's "May write"), so changing one needs no key again.
        modes: Its credential modes (the values of its
            :data:`MODE_FIELD` selector), in declaration order; empty for a
            type with no such selector.
        mode_of: The mode each mode's own field belongs to, by path. A
            field every mode shares is not in it.
        short: Each field's short name, by path: what a node reads it by.
        sign_in: The fields that hold a sign-in's grant (type ``oauth2``).
    """

    name: str
    label: str = ''
    description: str = ''
    fields: Tuple[str, ...] = ()
    secret: FrozenSet[str] = frozenset()
    required: FrozenSet[str] = frozenset()
    untrimmed: FrozenSet[str] = frozenset()
    defaults: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}), hash=False)
    unsending: FrozenSet[str] = frozenset()
    modes: Tuple[str, ...] = ()
    mode_of: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}), hash=False)
    short: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}), hash=False)
    sign_in: FrozenSet[str] = frozenset()


def trimmed_fields(ctype: Optional[CredentialType], values: Mapping[str, Any]) -> Dict[str, Any]:
    """
    A connection's fields with the spaces, tabs, CRs and LFs around each text value taken off.

    The one rule for every field, plain and secret: a value pasted with a
    trailing newline or a space is the value without them, except a field the
    type keeps exactly (its ``untrimmed``): a multi-line one and one declaring
    ``"trim": false``, a password, whose whitespace is its own.

    Args:
        ctype: The connection's type; None (a type the server does not know)
            trims nothing.
        values: The fields by path.

    Returns:
        A copy of the fields, each text value trimmed; a value left empty
        stays empty, for the caller to refuse as any empty one.
    """
    if ctype is None:
        return dict(values)
    return {
        name: value.strip(BLANKS) if isinstance(value, str) and name not in ctype.untrimmed else value
        for name, value in values.items()
    }


def sending_fields(ctype: CredentialType) -> FrozenSet[str]:
    """
    The fields a change to which needs the key entered again: every non-secret field of the form but those declaring ``"sending": false``.

    A connection update that changes any of them needs the key entered
    again: the node reads every field beside the key, so any of them may
    decide where the key goes. The credential mode (:data:`MODE_FIELD`) is
    not one of them: it says which of the type's fields the connection
    holds, and a key of another mode is never kept beside it
    (:func:`mode_problem`). A field the type declares ``"sending":
    false`` decides nothing of that (a database connection's "May write",
    which says only whether a node is handed the write login). The name and
    what the connection allows are not fields.

    Args:
        ctype: The credential type.

    Returns:
        The fields' paths.
    """
    return frozenset(
        name for name in ctype.fields if name not in ctype.secret and name not in ctype.unsending and name != MODE_FIELD
    )


def held_fields(values: Mapping[str, Any]) -> FrozenSet[str]:
    """
    The fields a connection holds: those with a value that is not empty.

    Args:
        values: Its fields, plain and secret, by path.

    Returns:
        The names of those holding something other than None, ``''``, ``[]`` or ``{}``.
    """
    return frozenset(str(name) for name, value in values.items() if value not in (None, '', [], {}))


def in_mode(ctype: CredentialType, path: str, mode: Any) -> bool:
    """
    Whether a connection in a credential mode holds a field: one every mode shares, or the mode's own.

    Args:
        ctype: The connection's type.
        path: The field's path.
        mode: The connection's credential mode; anything that is none of the type's holds only the shared fields.

    Returns:
        True for a field the connection may hold.
    """
    owner = ctype.mode_of.get(path)
    return owner is None or owner == mode


def mode_problem(ctype: CredentialType, fields: Mapping[str, Any], held: Iterable[str]) -> Optional[str]:
    """
    Why a connection does not hold what its credential mode says, as a sentence; None when it does.

    A connection of a type with credential modes states one of them
    (:data:`MODE_FIELD`), holds every field that mode requires, and holds no
    field of another mode.

    Args:
        ctype: The connection's type.
        fields: Its plain fields, by path: where its mode is.
        held: The paths of the fields the connection holds, plain and secret (:func:`held_fields`).

    Returns:
        ``The github connection states no credential mode: one of pat or
        app``, ``... holds app.appId, a field of the app credential mode: its
        own is pat``, or ``... needs pat.token in the pat credential mode``;
        names its fields, never a value. None for a type with no modes.
    """
    if not ctype.modes:
        return None
    mode = fields.get(MODE_FIELD)
    every = ' or '.join(ctype.modes)
    if not isinstance(mode, str) or not mode:
        return f'The {ctype.name} connection states no credential mode: one of {every}'
    if mode not in ctype.modes:
        return f"The {ctype.name} connection states a credential mode that is none of its type's: one of {every}"
    names = set(held)
    for path in ctype.fields:
        owner = ctype.mode_of.get(path)
        if owner is not None and owner != mode and path in names:
            return (
                f'The {ctype.name} connection holds {path}, a field of the {owner} credential mode: its own is {mode}'
            )
    missing = [
        path
        for path in ctype.fields
        if ctype.mode_of.get(path) == mode and path in ctype.required and path not in names
    ]
    if missing:
        return f'The {ctype.name} connection needs {", ".join(missing)} in the {mode} credential mode'
    return None


def served_fields(ctype: Optional[CredentialType], fields: Mapping[str, Any]) -> Dict[str, Any]:
    """
    A connection's fields as a node is handed them: each by its short name.

    The node reads ``fields['privateKey']`` whatever mode holds it: the
    connection's mode (:data:`MODE_FIELD`), the fields every mode shares and
    the chosen mode's own, the last under their short names. A field of
    another mode is never handed over, and neither is one the type does not
    declare (a row saved before its type had modes may hold one, a sign-in's
    grant among them, which would otherwise reach the node as stored).

    Args:
        ctype: The connection's type; None, or one with no modes, hands the fields as they are.
        fields: The row's fields, plain and secret, by path.

    Returns:
        The fields by short name.
    """
    if ctype is None or not ctype.modes:
        return dict(fields)
    mode = fields.get(MODE_FIELD)
    served: Dict[str, Any] = {}
    for path, value in fields.items():
        if path not in ctype.short:
            continue
        owner = ctype.mode_of.get(path)
        if owner is None:
            served[path] = value
        elif owner == mode:
            served[ctype.short[path]] = value
    return served


def grant_field(ctype: Optional[CredentialType], fields: Mapping[str, Any]) -> Optional[str]:
    """
    The path of the field a connection keeps its sign-in's grant in, or None for one that signs in to nothing.

    A sign-in connection is one whose credential mode holds a field of type
    ``oauth2``: a type with no modes that declares one, or a connection
    whose stated mode does. One of the same type in another mode (a service
    account's key) is no sign-in.

    Args:
        ctype: The connection's type; None is no sign-in.
        fields: The connection's plain fields, by path: where its mode is.

    Returns:
        The grant field's path.
    """
    if ctype is None:
        return None
    mode = fields.get(MODE_FIELD)
    for path in ctype.fields:
        if path in ctype.sign_in and in_mode(ctype, path, mode):
            return path
    return None


def form_fields(resolved: Any) -> List[Tuple[Mapping[str, Any], Optional[str]]]:
    """
    Every field of a resolved type with the credential mode it belongs to.

    The top-level fields, and under the :data:`MODE_FIELD` selector each
    mode's fields. A field every mode lists is expanded once beside the
    selector (its path is its name) and belongs to no mode; it is listed
    once.

    Args:
        resolved: The type as the engine resolved it.

    Returns:
        ``(field, mode)`` pairs in declaration order, ``mode`` None for a
        field every mode shares; only fields with a ``path``.
    """
    found: List[Tuple[Mapping[str, Any], Optional[str]]] = []
    seen: Set[str] = set()

    def add(prop: Any, mode: Optional[str]) -> None:
        path = prop.get('path') if isinstance(prop, Mapping) else None
        if not isinstance(path, str) or not path or path in seen:
            return
        seen.add(path)
        found.append((prop, mode))

    properties = resolved.get('properties') if isinstance(resolved, Mapping) else None
    for prop in properties or []:
        add(prop, None)
        branches = prop.get('enum') if isinstance(prop, Mapping) and prop.get('name') == MODE_FIELD else None
        if not isinstance(branches, Mapping):
            continue
        for mode, branch in branches.items():
            children = branch.get('properties') if isinstance(branch, Mapping) else None
            for child in children or []:
                path = child.get('path') if isinstance(child, Mapping) else None
                own = isinstance(path, str) and path.startswith(f'{mode}.')
                add(child, str(mode) if own else None)
    return found


# ==== Reading a type ==================================================================


def _text(schema: Mapping[str, Any], key: str, where: str) -> str:
    """A type's optional text member, a list of lines joined; ``''`` when absent."""
    value = schema.get(key, '')
    if isinstance(value, list) and all(isinstance(line, str) for line in value):
        value = ' '.join(value)
    if not isinstance(value, str):
        raise CredentialTypeError(f'{where}: {key} is text')
    return value


def parse_type(name: Any, schema: Any) -> CredentialType:
    """
    Read one type as the engine hands it over: its label, description and properties.

    Any other member is ignored.

    Args:
        name: The type's name.
        schema: The resolved type.

    Returns:
        The type.

    Raises:
        CredentialTypeError: A type that cannot be read; the message names
            the type and what is wrong.
    """
    # Step 1: a name, and an object that names itself if it names a type
    if not isinstance(name, str) or not TYPE_NAME.fullmatch(name):
        raise CredentialTypeError(
            f'A credential type is named by 1 to 64 lowercase letters, digits or "_", not {name!r}'
        )
    where = f'Credential type {name!r}'
    if not isinstance(schema, Mapping):
        raise CredentialTypeError(f'{where} is an object')
    if schema.get('type', name) != name:
        raise CredentialTypeError(f'{where} names itself {schema.get("type")!r}')

    # Step 2: its credential modes, when it has the selector that states one
    properties = schema.get('properties')
    if not isinstance(properties, list) or not properties:
        raise CredentialTypeError(f"{where}: properties lists the connection's fields")
    modes: List[str] = []
    for prop in properties:
        if not isinstance(prop, Mapping):
            raise CredentialTypeError(f'{where}: properties lists the expanded fields as objects')
        if prop.get('name') == MODE_FIELD:
            branches = prop.get('enum')
            if not isinstance(branches, Mapping) or not branches:
                raise CredentialTypeError(f"{where}: {MODE_FIELD} is a selector of the type's credential modes")
            modes = [str(mode) for mode in branches]

    # Step 3: its fields, the top-level ones and each mode's own: secret, required, kept exactly; none at scopes
    fields: List[str] = []
    secret: Set[str] = set()
    required: Set[str] = set()
    untrimmed: Set[str] = set()
    unsending: Set[str] = set()
    defaults: Dict[str, Any] = {}
    mode_of: Dict[str, str] = {}
    short_of: Dict[str, str] = {}
    sign_in: Set[str] = set()
    for prop, mode in form_fields(schema):
        path = prop['path']
        short = prop.get('name')
        if not isinstance(short, str) or not short:
            raise CredentialTypeError(f'{where}: a field has a path and no name')
        fields.append(path)
        short_of[path] = short
        if mode is not None:
            mode_of[path] = mode
        if prop.get('secret') is True:
            secret.add(path)
        if prop.get('required') is True:
            required.add(path)
        if prop.get('trim') is False or prop.get('format') == UNTRIMMED_FORMAT:
            untrimmed.add(path)
        if 'default' in prop:
            defaults[path] = prop['default']
        if prop.get('sending') is False and prop.get('secret') is not True:
            unsending.add(path)
        if prop.get('type') == SIGN_IN_FIELD_TYPE:
            sign_in.add(path)
        if path == RESERVED_FIELD:
            raise CredentialTypeError(
                f'{where}: scopes is no field of a connection: what a connection allows is kept beside its fields'
            )

    # A node reads a mode's field by its short name beside the shared ones, so the two never share one,
    # whichever the form lists first
    for path, mode in mode_of.items():
        if short_of[path] in short_of and short_of[path] not in mode_of:
            raise CredentialTypeError(
                f'{where}: {short_of[path]} is a field of the {mode} credential mode and one every mode shares'
            )

    return CredentialType(
        name=name,
        label=_text(schema, 'label', where),
        description=_text(schema, 'description', where),
        fields=tuple(fields),
        secret=frozenset(secret),
        required=frozenset(required),
        untrimmed=frozenset(untrimmed),
        defaults=MappingProxyType(defaults),
        unsending=frozenset(unsending),
        modes=tuple(modes),
        mode_of=MappingProxyType(mode_of),
        short=MappingProxyType(short_of),
        sign_in=frozenset(sign_in),
    )


class CredentialTypes:
    """The table of credential types by name, and why each declared type it cannot read is left out."""

    def __init__(self, types: Iterable[CredentialType] = (), refused: Optional[Mapping[str, str]] = None) -> None:
        """
        Args:
            types: The types; a name may appear once.
            refused: Declared types left out, each with its reason.

        Raises:
            CredentialTypeError: A name appears twice.
        """
        self._types: Dict[str, CredentialType] = {}
        for ctype in types:
            if ctype.name in self._types:
                raise CredentialTypeError(f'Credential type {ctype.name!r} is declared twice')
            self._types[ctype.name] = ctype
        self._refused: Dict[str, str] = dict(refused or {})

    @classmethod
    def from_mapping(cls, raw: Any, *, strict: bool = False) -> 'CredentialTypes':
        """
        Build the table from ``{type: resolved type}``, as the engine hands it over.

        Args:
            raw: The resolved types by name.
            strict: Raise at the first type that cannot be read, rather than
                leave it out with its reason.

        Returns:
            The table.

        Raises:
            CredentialTypeError: ``raw`` is not an object; with ``strict``, a type that cannot be read.
        """
        if not isinstance(raw, Mapping):
            raise CredentialTypeError('The credential types are an object of resolved types by name')
        types: List[CredentialType] = []
        refused: Dict[str, str] = {}
        for name, schema in raw.items():
            try:
                types.append(parse_type(name, schema))
            except CredentialTypeError as error:
                if strict:
                    raise
                refused[str(name)] = str(error)
        return cls(types, refused)

    def get(self, name: str) -> Optional[CredentialType]:
        """
        The type of that name, or None when it is unknown or cannot be read.

        Args:
            name: The type's name.

        Returns:
            The type, or None.
        """
        return self._types.get(name)

    def refusal(self, name: str) -> Optional[str]:
        """
        Why a declared type is left out of the table, or None when it is in it or not declared.

        Args:
            name: The type's name.

        Returns:
            The reason.
        """
        return self._refused.get(name)

    def __contains__(self, name: object) -> bool:
        """Whether the table holds the type."""
        return name in self._types

    def __iter__(self) -> Iterator[CredentialType]:
        """The types, in the order they were declared."""
        return iter(self._types.values())


# ==== The engine's types ==============================================================

# The engine reads its services, the shared types' file and each node's own,
# as it starts (``IServices::init``, in ``engine::init``, before any Python
# script runs) and never again, so its answer and the table built from it
# stand until the node store reads the rail's declarations again (a node
# version published or withdrawn on the public rung), which drops them. An
# empty answer is never kept: it is what a process
# with no engine gets, or one whose registry is not filled, and it is asked
# again at the next lookup, so a table taken too early can never stand for
# the process. Reentrant: building the table reads the answer under the same lock
_cache_lock = threading.RLock()
_answer: Optional[Mapping[str, Any]] = None
_built: Optional[CredentialTypes] = None


def _served() -> Tuple[bool, List[Dict[str, Any]]]:
    """
    Whether this process knows the credential declarations of the nodes the server serves, and the declarations.

    An engine starts with no node: the types the platform's nodes declare
    exist only when the engine is asked with their declarations, the least
    of each definition the engine settles a type from, read from the rail's
    rows (``ai.modules.task.node_store.declarations``). A node the engine has
    itself (a server started ``--nodes=<folder>``) declares its type in the
    engine, and its declaration is not among them.

    Returns:
        ``(known, declarations)``: ``known`` is False until the declarations
        have been read in this process; ``(True, [])`` where there is no node
        store (the credentials package run on its own).
    """
    try:
        from ai.modules.task import node_store
    except ImportError:
        return True, []
    return node_store.declarations()


def _ask_engine(custom: List[Dict[str, Any]]) -> Mapping[str, Any]:
    """
    Ask the engine for its credential types: the one place that does.

    The declarations are asked together. Only when the engine refuses that
    call (two declarations of one type whose forms differ) are they asked
    again a declaration at a time, each one added to the set accepted so
    far; a declaration the engine refuses with that set is left out, named
    in a warning with the engine's sentence, and the types are the set's.

    Args:
        custom: The declarations, the engine's custom services for the call:
            the types they declare settle with the registered ones as a walk
            of every node would settle them.

    Returns:
        ``rocketlib.getCredentialTypes(custom)`` as plain dicts; ``{}`` in a
        process with no engine (the credentials package run on its own).
    """
    # Imported here: the credentials package stands alone, and rocketlib's binding
    # exists only inside the engine's process
    try:
        from rocketlib import IJson, getCredentialTypes, warning
    except ImportError:
        return {}
    try:
        return IJson.toDict(getCredentialTypes(custom))
    except Exception:  # noqa: BLE001 - asked again a declaration at a time, each refusal named
        if not custom:
            raise
    accepted: List[Dict[str, Any]] = []
    for declaration in custom:
        try:
            getCredentialTypes(accepted + [declaration])
        except Exception as e:  # noqa: BLE001 - the engine's sentence goes to the warning
            warning(f'NODE_CREDENTIALS_REFUSED: {declaration.get("protocol")} declares no type here: {e}')
            continue
        accepted.append(declaration)
    return IJson.toDict(getCredentialTypes(accepted))


def load_credential_types() -> Mapping[str, Any]:
    """
    The credential types the engine declares, ``{type: resolved type}``, asked for once per process.

    Asked with the credential declarations of the nodes the server serves
    (the node store's, read from the rail), so a server whose engine has no
    node sees every type they declare. Kept beside the table, so a caller
    that reads a type as the engine resolved it costs a lookup, not an
    engine call; kept only once the node store has read the declarations in
    this process (an answer asked before then is used and not kept), and an
    empty answer is never kept: the engine is asked again next time. The
    node store drops it (:func:`forget_credential_types`) each time it reads
    the declarations again.

    Returns:
        The resolved types by name, shared by every caller: a read-only
        mapping whose types are read, never changed. Empty in a process
        with no engine, so every credential fails closed there.
    """
    global _answer
    with _cache_lock:
        if _answer is not None:
            return _answer
        known, custom = _served()
        answer = MappingProxyType(dict(_ask_engine(custom)))
        if answer and known:
            _answer = answer
        return answer


def _engine_table() -> CredentialTypes:
    """
    The table built from the engine's answer: once, from the first answer that holds a type.

    Returns:
        The table; built afresh (and not kept) while the engine answers none.
    """
    global _built
    with _cache_lock:
        if _built is not None:
            return _built
        answer = load_credential_types()
        table = CredentialTypes.from_mapping(answer)
        # Kept only when the answer it was built from was kept (load_credential_types)
        if answer and _answer is not None:
            _built = table
        return table


class _EngineTypes(CredentialTypes):
    """
    The engine's table as :func:`credential_types` hands it out: one object for the process, read at each lookup.

    A holder built as the server starts keeps this object, never a copy of
    the table, so it reads what the engine declares however early it was
    built: each lookup reads the table :func:`_engine_table` holds, built
    once from the first answer that holds a type.
    """

    def __init__(self) -> None:
        """Hold no types of its own: every lookup reads the engine's table."""
        super().__init__()

    def get(self, name: str) -> Optional[CredentialType]:
        """
        The type of that name in the engine's table, or None when it is unknown or cannot be read.

        Args:
            name: The type's name.

        Returns:
            The type, or None.
        """
        return _engine_table().get(name)

    def refusal(self, name: str) -> Optional[str]:
        """
        Why the engine's table leaves a declared type out, or None.

        Args:
            name: The type's name.

        Returns:
            The reason.
        """
        return _engine_table().refusal(name)

    def __contains__(self, name: object) -> bool:
        """Whether the engine's table holds the type."""
        return name in _engine_table()

    def __iter__(self) -> Iterator[CredentialType]:
        """The engine's types, in the order they were declared."""
        return iter(_engine_table())


#: The one table object every holder keeps.
_ENGINE_TYPES = _EngineTypes()


def credential_types() -> CredentialTypes:
    """
    The engine's credential types: one object for the process, built once from :func:`load_credential_types`.

    Returns:
        The table: the same object for the life of the process, which reads
        the engine's types at each lookup until they hold one, and keeps
        them from then on.
    """
    return _ENGINE_TYPES


def forget_credential_types() -> None:
    """Drop the engine's answer and the table built from it, so the next lookup asks the engine again."""
    global _answer, _built
    with _cache_lock:
        _answer = None
        _built = None
