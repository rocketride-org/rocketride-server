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
The server's keyring seam.

Every credential is a row of the server's keyring: a database in the cloud, a
file on OSS. A node is handed its connection's fields, secrets included, by
the server's credential fetch (``node_credentials``). This module is the one
door between the server and that store:

- :class:`AccountRef`: what the server holds of a row. Not secret: a control
  keeps one per node that has a credential (the ``account`` of each
  ``NodeCredential`` in ``TaskControl.credentials``), and the UI renders from it.
- :class:`KeyringBackend`: what a store implements. The SaaS extension
  registers its database backend; on OSS the server registers a file-backed
  one (``ai.credentials.credentials_file.FileKeyringBackend``) unless one is
  already registered. With none registered, no node can have a credential:
  every one fails closed.
- :class:`KeyringAdmin`: what a store implements beside :class:`KeyringBackend`
  so people can manage their credentials in it: add, change, delete and list
  (``rrext_credentials`` ``create``, ``update``, ``delete`` and ``list``; the
  Add connection form is ``create``). Optional, and checked per subcommand:
  each management subcommand whose calls the registered backend lacks is
  refused.
- :func:`set_keyring_backend` and :func:`keyring_backend`: registration. The
  backend may be registered after the server starts, so every caller reads it
  at the moment it needs it.
- :func:`secret_fields`: the one form a credential's secret is kept in. A
  backend checks a secret with it before sealing it, and the credential fetch
  (``node_credentials``) reads :meth:`KeyringBackend.secret`'s answer with it,
  so the two ends agree.
- :func:`clean_name` and :func:`name_key`: the one rule for a connection's
  name. Every backend stores a name as :func:`clean_name` gives it and
  compares names by :func:`name_key`.

Every backend method is synchronous and may block on a database or a file.
Server code calls them off its event loop (``asyncio.to_thread``). Only
:meth:`KeyringBackend.secret` returns plaintext. The credential fetch calls it
to hand a node its connection's fields; the credentials commands only to read
a credential's secret fields (``rrext_credentials`` ``update``, a client
certificate's check), dropping the text at once.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import threading
from dataclasses import dataclass, field
from datetime import datetime
from types import MappingProxyType
from typing import (
    TYPE_CHECKING,
    Any,
    Callable,
    Dict,
    Iterable,
    List,
    Mapping,
    Optional,
    Protocol,
    Sequence,
    Tuple,
    Union,
    runtime_checkable,
)

from ai.common.scopes import frozen_map

if TYPE_CHECKING:
    from .origins import KeyGuard


class CredentialsError(Exception):
    """Every error a keyring backend raises. Its message names files, ids and fields, never a secret or key."""


class CredentialsFileError(CredentialsError):
    """The keyring file or its key file cannot be used: unreadable, corrupt, missing or the wrong key."""


@dataclass(frozen=True)
class AccountRef:
    """
    One keyring row, as the server holds it: everything but the secret.

    Attributes:
        row_id: The row's id in the keyring.
        scope: Whose row it is: ``user``, ``team`` or ``org``.
        provider: The credential type (``qdrant``, ``openai``): the type's
            name, which a node's credential declaration names.
        name: The name its owner gave it, for people to choose by.
        origin: The upstream origin the row names (``https://host[:port]``),
            or ``''``. A node is handed it as its ``url`` only when the type
            has a ``url`` field the row leaves empty (``origins.effective_fields``).
        fields: The row's other non-secret fields (host, region, tenant,
            database user), read-only.
        scopes: What the row allows, by the name of the node setting it
            narrows (``{"model": "*"}``, ``{"database": ["sales"]}``), read-only
            all the way down (``ai.common.scopes``). A setting it names nothing
            for allows nothing.
        revision: Which write of the row this is: a text that changes on every write of the row (its fields,
            secret, status or scopes), never derived from the secret; ``''`` when the backend keeps none. The
            server folds it into the node's resolved credential value, so a rotated or edited connection changes
            the key a node's IGlobal is shared by and the next start builds a fresh one (``task_credentials``).
        status: ``active``, ``disabled`` or ``auth_required``. Only :meth:`KeyringBackend.named` answers a row
            that is not active; every other read answers active rows alone.
    """

    row_id: str
    scope: str
    provider: str
    name: str
    origin: str
    # Not hashed: a mapping is not hashable, and the row id already tells two refs apart
    fields: Mapping[str, Any] = field(hash=False)
    scopes: Mapping[str, Any] = field(hash=False)
    # Last and defaulted, so a backend that builds refs without it (one that keeps no revision) still builds them
    revision: str = field(default='', compare=False)
    # The row's status: ``active``, ``disabled`` or ``auth_required``. Not compared, as ``revision`` is not
    status: str = field(default='active', compare=False)

    def __post_init__(self) -> None:
        """
        Freeze the fields and the scopes, so a ref shared between threads cannot change under it.

        Raises:
            TypeError: The scopes are not a map (a backend reads a stored list with ``scopes.read_map``).
        """
        if self.scopes is not None and not isinstance(self.scopes, Mapping):
            raise TypeError('AccountRef.scopes is a map of setting name to what the row allows there')
        object.__setattr__(self, 'fields', MappingProxyType(dict(self.fields or {})))
        object.__setattr__(self, 'scopes', frozen_map(self.scopes))


#: The most characters a connection's name holds
NAME_MAX = 64

# The characters a cleaned name may hold, and its length
_NAME = re.compile(r'[A-Za-z0-9 ._-]{1,%d}' % NAME_MAX)

# A run of spaces, which a name keeps as one
_SPACES = re.compile(r' +')


def _spaced(value: str) -> str:
    """
    A name's spaces as it is kept: none leading or trailing, and each run of them one.

    Args:
        value: The name as given.

    Returns:
        The name with its spaces tidied.
    """
    return _SPACES.sub(' ', value.strip(' '))


def clean_name(value: Any) -> str:
    """
    A connection's name as it is stored, from the name a person or a client gives.

    Leading and trailing spaces are removed and a run of spaces becomes one.
    What remains must be 1 to :data:`NAME_MAX` characters of ``A-Z``,
    ``a-z``, ``0-9``, space, ``-``, ``_`` and ``.``. Both keyrings check a
    name with this, so a name one accepts the other accepts too.

    Args:
        value: The name as given.

    Returns:
        The name as stored.

    Raises:
        ValueError: The name is not text, or what remains is not 1 to 64 of those characters.
    """
    cleaned = _spaced(value) if isinstance(value, str) else None
    if cleaned is None or not _NAME.fullmatch(cleaned):
        raise ValueError(f'A connection name is 1 to 64 letters, digits, spaces, "-", "_" or ".", not {value!r}')
    return cleaned


def name_key(name: str) -> str:
    """
    The form two connection names are compared in: their spaces as :func:`clean_name` keeps them, then case-folded.

    Two names with one key are one name: an owner holds at most one connection
    of a type under it, and a lookup by name finds the connection whose key
    matches. It never raises. A name that could never be stored may still
    fold to a stored name's key (``STRAßE`` folds to ``strasse``), so a
    lookup checks the name with :func:`clean_name` first and finds nothing
    for one it refuses (:meth:`KeyringBackend.named`).

    Args:
        name: A name, stored or looked up.

    Returns:
        The key; ``''``, which no stored name has, for a value that is not text.
    """
    return _spaced(name).casefold() if isinstance(name, str) else ''


# A character the name rule refuses
_NOT_IN_NAME = re.compile(r'[^A-Za-z0-9 ._-]')


def standard_name(label: str) -> str:
    """
    A credential type's standard name: its label made a name the name rule keeps.

    Each character :func:`clean_name` refuses becomes a space, then the result is
    cleaned as a stored name is: ``SharePoint (app)`` gives ``SharePoint app``.

    Args:
        label: The type's label, as its node declares it.

    Returns:
        The name, as stored.

    Raises:
        ValueError: The label is not text, or what remains is not 1 to 64 characters.
    """
    return clean_name(_NOT_IN_NAME.sub(' ', label) if isinstance(label, str) else label)


def default_connection_name(label: str, fields: Any = None, credential_modes: Any = None) -> str:
    """
    The name a node's connection is given by default and looked up by: its type's standard name, or that and a mode.

    A node whose credentials block lists exactly one of its type's credential
    modes (``credentialModes``) names its connection the type's standard name
    then that mode's title, made a name as :func:`standard_name` makes one: a
    Gemini node takes a Google connection in its API key mode alone, so its
    connection is ``Google API key``, and never the name of a Google sign-in
    (``Google``), which one owner cannot hold twice for one type. The bare
    standard name is the name of the type's default mode: a node whose one mode
    is that default (Excel takes a Microsoft 365 connection's sign-in alone)
    names it, so one sign-in serves it and the nodes that take every mode.
    Every other node (no list, several modes, a type without modes) names the
    bare standard name too. The title is the one the type's :data:`~ai.credentials.credential_types.MODE_FIELD`
    selector gives the mode's branch, the mode itself when the branch has none. The
    clients make the same name (``connectionNameFor`` in the shell).

    Args:
        label: The type's label, as its node declares it.
        fields: The type's fields as the engine resolved them (its ``properties``; the ``types`` answer's
            ``fields``); None when unknown, which reads as a type without modes.
        credential_modes: The modes the node takes (its block's ``credentialModes``); None or empty: every one.

    Returns:
        The name, as stored.

    Raises:
        ValueError: The label is not text, or what remains is not 1 to 64 characters, alone or with the mode's title.
    """
    from .credential_types import MODE_FIELD

    name = standard_name(label)
    if not isinstance(credential_modes, (list, tuple)) or len(credential_modes) != 1:
        return name
    (mode,) = credential_modes
    selector = next(
        (
            prop
            for prop in fields or ()
            if isinstance(prop, Mapping) and MODE_FIELD in (prop.get('path'), prop.get('name'))
        ),
        None,
    )
    branches = selector.get('enum') if selector is not None else None
    branch = branches.get(mode) if isinstance(branches, Mapping) and isinstance(mode, str) else None
    if not isinstance(branch, Mapping):
        # A type without modes, or a mode it does not have (the server refuses that node at load)
        return name
    if selector.get('default') == mode:
        # The type's default mode keeps the bare name
        return name
    title = branch.get('title')
    return standard_name(f'{name} {title if isinstance(title, str) and title else mode}')


class SecretChanged(Exception):
    """
    A conditional secret edit (:attr:`SecretEdit.expect`) met a row that holds something else at the write.

    Raised by :meth:`SecretEdit.apply` inside :meth:`KeyringAdmin.update`'s one write, and raised by the store as it
    came: nothing is written. Its message names no field's value.
    """


@dataclass(frozen=True)
class SecretEdit:
    """
    One edit of a row's secret fields, from an update that gives some of them: each given field replaces the one held, and every other held field is kept.

    A connection's secret fields are sealed together (a database login's
    password beside its read-only user's and its client key's), and a form
    sends only the ones a person typed. A store applies this edit to the
    secret it holds AT the write, inside :meth:`KeyringAdmin.update`'s one
    write, so a field another save set meanwhile is kept too. An update that moves where the connection's key
    goes never comes as an edit: the held fields would reach the new place
    (``origins.KeyGuard``), so it replaces the secret whole (``secret``).

    An edit may also be conditional on what the row holds at the write (``expect``): a sign-in's refresh stores
    its renewed grant only while the row still holds the grant it renewed, so a sign-in or a Disconnect made while
    the provider answered is kept. Applying such an edit to a row that holds something else raises
    :class:`SecretChanged` inside the store's write, and the store writes nothing.

    Attributes:
        fields: The secret fields given, by name, each non-empty text.
        clear: The held optional secret fields the update removes, by name; never one of ``fields``. One the
            row does not hold removes nothing.
        expect: The held secret fields the edit is conditional on, by name: each must be held with exactly this
            value at the write, or not held at all when the value is None.
    """

    fields: Tuple[Tuple[str, str], ...] = ()
    clear: Tuple[str, ...] = ()
    expect: Tuple[Tuple[str, Optional[str]], ...] = ()

    @classmethod
    def of(
        cls, given: Mapping[str, str], clear: Iterable[str] = (), expect: Optional[Mapping[str, Optional[str]]] = None
    ) -> 'SecretEdit':
        """
        The edit an update's secret fields, the ones it removes and the held ones it is conditional on, make.

        Args:
            given: The secret fields given, by name.
            clear: The secret fields removed, by name.
            expect: The held secret fields the edit applies only with, by name (None: not held); None for none.

        Returns:
            The edit, its fields, removed names and expected fields each in name order.
        """
        return cls(
            fields=tuple(sorted(given.items())),
            clear=tuple(sorted(set(clear))),
            expect=tuple(sorted((expect or {}).items())),
        )

    def apply(self, held: Mapping[str, str]) -> Dict[str, str]:
        """
        The secret fields a row holds after this edit: the held ones less those removed, each given one replacing its own.

        Args:
            held: The fields the row holds at the write (``secret_fields`` of its secret).

        Returns:
            The fields after the edit.

        Raises:
            SecretChanged: A field the edit expects is not held as it expects; the message names no value.
        """
        if any(held.get(name) != value for name, value in self.expect):
            raise SecretChanged('the connection changed since it was read')
        removed = set(self.clear)
        return {**{name: value for name, value in held.items() if name not in removed}, **dict(self.fields)}


class KeyringOff(Exception):
    """
    The registered keyring is switched off: it holds no connection, so a lookup by name cannot be answered.

    Raised by :meth:`KeyringBackend.named` of a keyring that is registered and off (a hosted server with no usable
    master key), so the server says the node has no keyring rather than that the name finds nothing. Its message
    says why the keyring is off.
    """


class KeyringBackend(Protocol):
    """
    A keyring store: the server's database in the cloud, a file on OSS.

    Every method is synchronous. A store holds connections alone: a node
    names its connection in its own settings, and the server finds it by
    that name (:meth:`named`).
    """

    def get(self, row_id: str) -> Optional[AccountRef]:
        """
        One row, by its id.

        Args:
            row_id: The row's id.

        Returns:
            The row, or None when it is gone or no longer active.
        """
        ...

    def named(
        self,
        *,
        org_id: str,
        levels: Sequence[Tuple[str, str]],
        provider: str,
        name: str,
    ) -> Optional[AccountRef]:
        """
        The connection of one type a name finds: at the first level that holds one, whatever its status.

        Names compare by :func:`name_key`. A connection that is not active is
        answered, with its ``status``, and the levels after it are not read:
        the caller refuses the run on it. A name :func:`clean_name` refuses
        finds nothing, and so does an internal type (:func:`is_internal_type`).

        Args:
            org_id: The org.
            levels: The levels to look in, in order, each ``(kind, id)`` with
                kind ``user``, ``team`` or ``org`` (an org's id is ``org_id``):
                for a person their own, their home team's and their org's; a
                run with no person passes fewer.
            provider: The credential type.
            name: The name looked up.

        Returns:
            The connection, or None when no level holds one of that name.

        Raises:
            KeyringOff: The keyring is switched off.
        """
        ...

    def secret(self, row_id: str) -> str:
        """
        A row's secret, decrypted: the only plaintext.

        The credential fetch (``node_credentials``) calls it to hand a node
        its connection's fields. The credentials commands call it only to read
        the row's secret fields (so an ``update`` never leaves a field both
        secret and not, or to check a client certificate); they keep no value.
        The fetch reads :meth:`get` and then this, and a change between the
        two reads is read whole at the node's next IGlobal build, so a backend
        need not read the row and its secret in one transaction.

        Args:
            row_id: The row's id.

        Returns:
            Every ``secret: true`` field of the credential, sealed together,
            as one JSON object's text (``{"apikey": "..."}``): the form
            :func:`secret_fields` reads, which a backend checks a secret
            against before it seals it.

        Raises:
            KeyError: No such row.
        """
        ...

    def connection_id(self, row_id: str) -> str:
        """
        A stable, non-secret id of a row, a node is told it runs on (R377): its own state keyed by it.

        An HMAC-SHA-256 of the row's id under a key derived from the backend's
        own master key (never the master key itself, never the row's id): the
        same for the row whatever its secret or fields become (a rotation, an
        edit), different for two rows holding one key, and computable only by
        a server holding the backend's key, so a node learns nothing from it
        that reaches another connection or another org.

        Args:
            row_id: The row's id.

        Returns:
            32 lowercase hex digits.
        """
        ...


class CreatedRow(Protocol):
    """What :meth:`KeyringAdmin.create` answers with: at least the new row's id, which :meth:`KeyringBackend.get` reads."""

    @property
    def id(self) -> str:
        """The new row's id."""
        ...


class StoredRow(CreatedRow, Protocol):
    """
    One row as :meth:`KeyringAdmin.update` and :meth:`KeyringAdmin.list` answer it: everything but its secret, whatever its status.

    The OSS file keyring's ``StoredAccount`` and the SaaS store's
    ``KeyringAccount`` are both this shape.
    """

    @property
    def org_id(self) -> str:
        """The org the row lives in, whatever its scope."""
        ...

    @property
    def scope_kind(self) -> str:
        """``user``, ``team`` or ``org``."""
        ...

    @property
    def scope_id(self) -> str:
        """The user's, team's or org's id (an org row's is ``org_id``)."""
        ...

    @property
    def provider(self) -> str:
        """The credential type."""
        ...

    @property
    def name(self) -> str:
        """The name its owner gave it."""
        ...

    @property
    def origin(self) -> str:
        """The upstream origin it names, or ``''``; read as ``url`` by a type whose ``url`` the row leaves empty."""
        ...

    @property
    def fields(self) -> Mapping[str, Any]:
        """Its non-secret fields."""
        ...

    @property
    def scopes(self) -> Mapping[str, Any]:
        """What it allows, by setting name (``ai.common.scopes``)."""
        ...

    @property
    def status(self) -> str:
        """``active``, ``disabled`` or ``auth_required``."""
        ...

    @property
    def created_at(self) -> Union[str, datetime, None]:
        """When it was added: ISO 8601 text in UTC, a datetime (UTC when naive), or None when not known."""
        ...

    @property
    def updated_at(self) -> Union[str, datetime, None]:
        """When it last changed, in the same forms as ``created_at``."""
        ...

    @property
    def revision(self) -> str:
        """Which write of the row this is, as :attr:`AccountRef.revision`: what an editor loaded and saves against."""
        ...


class RevisionStale(ValueError):
    """An update carried the revision its editor loaded, and the row has been written since: nothing is written."""

    #: The argument the refusal names
    field = 'revision'


#: A check an update is held to inside the keyring's own write (``rrext_credentials`` ``update``): called with the
#: row as it will be stored (its fields, scopes and status after the change) and a
#: reader of the secret fields it will hold (a rotation's new ones, else those it keeps), which opens the secret only
#: when the check asks. It raises to refuse the update, and the store then writes nothing. What a form saw when it
#: loaded may be stale by the time it saves; this sees what the write is about to keep.
RowCheck = Callable[[StoredRow, Callable[[], Dict[str, str]]], None]


@runtime_checkable
class KeyringAdmin(Protocol):
    """
    A keyring people can manage credentials in: implemented beside :class:`KeyringBackend` by the same store.

    Four calls: :meth:`create`, :meth:`update`, :meth:`delete` and
    :meth:`list`. The server checks, per subcommand, for the calls that
    subcommand makes (``create``; ``list``; ``list`` and ``update``; ``list``
    and ``delete``), so a store with ``create`` alone still adds credentials.
    The server calls them with keyword arguments only (``row_id`` aside), off
    its event loop. :meth:`list` is asked for everything the caller can see
    in their org (their own, their home team's and the org's), with no role
    check; the command, not the store, decides each row's ``canEdit``.
    :meth:`create`, :meth:`update` and :meth:`delete` are called once the command has
    checked that the caller may change at that scope (and, for a row, that
    they see it), under the roles of
    ``account.credential_scope_refusal``. The store checks no role: it checks
    the arguments' form and refuses a name already taken. Every call takes
    ``org_id``, the caller's org, and never reaches a row of another org. No
    call returns a secret, and no error quotes one.
    """

    def create(
        self,
        org_id: str,
        scope_kind: str,
        scope_id: str,
        provider: str,
        name: str,
        secret: str,
        origin: str = '',
        fields: Optional[Mapping[str, Any]] = None,
        scopes: Optional[Mapping[str, Any]] = None,
        created_by: Optional[str] = None,
    ) -> CreatedRow:
        """
        Add a row, active, with its secret sealed.

        Args:
            org_id: The org it lives in, whatever its scope.
            scope_kind: ``user``, ``team`` or ``org``.
            scope_id: The user's, team's or org's id (an org row's is ``org_id``).
            provider: The credential type.
            name: The name its owner gives it, unique for that scope and type.
            secret: Every secret field of the credential as one JSON
                object's text: the form :func:`secret_fields` reads, ``{}``
                for a connection whose type's key is optional and left
                empty. It may hold several fields (a login's password and its
                read-only user's, an S3 session token): a node is handed every
                one, except that a login with a read-only user is handed its
                write login only when the row's ``mayWrite`` field is true.
            origin: The upstream origin it names, or ``''``; read as ``url``
                by a type whose ``url`` the row leaves empty.
            fields: Its non-secret fields.
            scopes: What it allows, by setting name; None allows nothing.
                Held to ``ai.common.scopes.map_problem``.
            created_by: The user adding it, for a store that records who
                added a row (the SaaS keyring does; the file keyring keeps
                no creator), or None when no person is known.

        Returns:
            The new row (its ``id`` at least).

        Raises:
            ValueError: An argument is not well formed (a secret that is not
                one JSON object's text, say), or the name is taken.
        """
        ...

    def update(
        self,
        row_id: str,
        *,
        org_id: str,
        name: Optional[str] = None,
        secret: Optional[str] = None,
        origin: Optional[str] = None,
        fields: Optional[Mapping[str, Any]] = None,
        scopes: Optional[Mapping[str, Any]] = None,
        status: Optional[str] = None,
        key_guard: Optional[KeyGuard] = None,
        row_check: Optional[RowCheck] = None,
        secret_edit: Optional[SecretEdit] = None,
        revision: Optional[str] = None,
    ) -> StoredRow:
        """
        Change a row. Each argument left as None keeps its value.

        A row never moves to another org, scope or type: those are created
        there and this one deleted. A new name, origin or fields seal the
        current secret again when the store binds them into its seal.

        Args:
            row_id: The row's id.
            org_id: The caller's org: a row of another org is not found.
            name: A new name, unique for the row's scope and type.
            secret: New secret fields replacing the held ones whole, as one
                JSON object's text in :meth:`create`'s form: an update that
                moves where the key goes. Never given with ``secret_edit``.
            secret_edit: Some secret fields, each replacing the one held,
                and the optional ones it names in ``clear`` removed, every
                other held field kept (:meth:`SecretEdit.apply`),
                applied to the secret stored at the write, in this same write,
                and sealed in :meth:`create`'s form. The held secret must open,
                and must be that form. With ``key_guard``, refused as
                ``origins.KeyNotCarried`` when the update moves a sending
                field on the row as stored then: the held fields would reach
                the new place. An edit that gives no field and removes every
                held one keeps no key, so it is not refused so (a connection
                leaving a credential mode for one that holds no secret). An
                edit with ``expect`` that meets a row
                holding something else raises :class:`SecretChanged` as it
                came, and nothing is written. Never given with ``secret``.
            origin: A new origin; ``''`` clears it.
            fields: New non-secret fields, replacing the old; ``{}`` clears them.
            scopes: What it allows, by setting name, replacing the whole map;
                ``{}`` allows nothing. The last write wins.
            status: A new status: ``active``, ``disabled`` or ``auth_required``.
            key_guard: The rules the update is held to (T1,
                :class:`~ai.credentials.origins.KeyGuard`): a fields update without
                a new key moves no stored key, and a key carried or cleared goes
                where its stated destination says. Checked inside this same
                write against the row's fields and secret as stored then
                (``key_guard.check(row, bool(secret_fields(current)))``; the
                destination alone, needing no secret,
                ``key_guard.check_destination(row)``), before anything is
                written. Never given with ``origin``: the guard reads where
                the key goes with the origin the row was saved with, so a
                store refuses the two together (``ValueError``).
            row_check: A check of the row as this write will store it
                (:data:`RowCheck`), called inside this same write after the
                change is applied (fields, scopes, a new secret) and before
                anything is written: the row it would
                keep, and a reader of the secret fields it would hold. What
                it raises is raised as it came, and nothing is written.
            revision: The row's revision the editor loaded (:attr:`StoredRow.revision`). Compared inside this
                same write with the revision the row holds then; another means the row was written since, and
                :class:`RevisionStale` is raised with nothing written. None writes whatever the row holds.

        Returns:
            The row as it is now.

        Raises:
            KeyError: No row of that org has this id.
            RevisionStale: ``revision`` is not the row's revision at the write. Nothing is written.
            ValueError: An argument is not well formed, the new name is
                taken, ``secret`` and ``secret_edit`` are both given, a
                ``secret_edit`` meets a held secret that is not fields (with
                ``field`` ``secretFields``), ``origin`` and ``key_guard`` are
                both given (with ``field`` ``origin``), the scopes are not a
                map a keyring stores (with ``field`` ``scopes``), or ``key_guard`` refuses the update
                (``origins.KeyNotCarried`` or ``origins.KeyElsewhere``, raised
                as it came). Nothing is written.
        """
        ...

    def delete(self, row_id: str, *, org_id: str) -> None:
        """
        Remove a row.

        Args:
            row_id: The row's id.
            org_id: The caller's org: a row of another org is left alone.

        Raises:
            KeyError: No row of that org has this id.
        """
        ...

    def list(
        self,
        *,
        org_id: str,
        scope_kind: Optional[str] = None,
        scope_id: Optional[str] = None,
        provider: Optional[str] = None,
    ) -> List[StoredRow]:
        """
        One org's rows that match every filter given, whatever their status, never with a secret.

        Args:
            org_id: The org; nothing of another org is listed.
            scope_kind: Only rows of this scope kind.
            scope_id: Only rows of this user, team or org.
            provider: Only rows of this credential type.

        Returns:
            The rows, in any order.
        """
        ...


def secret_fields(sealed: Any) -> Optional[Dict[str, str]]:
    """
    A credential's secret fields, read from the one form every keyring keeps them in.

    Every ``secret: true`` field of a credential is sealed together as one
    JSON object's text, each member non-empty text that UTF-8 can carry
    (``{"apikey": "..."}``). ``{}`` is that form too: a connection holding
    no secret, whose type's key is optional (a keyless local server's). A
    bare key is not that form, and neither is a secret that is itself JSON
    (a service account's key file): it is one member's value. A backend
    checks a secret with this before it seals it, and the credential fetch
    reads what :meth:`KeyringBackend.secret` returns with it, so a secret one end
    accepts is one the other can use. Whether a type may go without its
    key is the type's (``required``), checked where a connection is saved.

    Args:
        sealed: The text.

    Returns:
        The fields by name (``{}`` for none), or None when the text is not
        that form. Nothing says why: any reason would describe the secret.
    """
    if not isinstance(sealed, str):
        return None
    try:
        members = json.loads(sealed)
    except (ValueError, RecursionError):
        # A parse error's message can quote the text, so it goes nowhere;
        # deep nesting is refused by recursion, not by a parse error
        return None
    if not isinstance(members, dict):
        return None
    if not all(name and isinstance(value, str) and value for name, value in members.items()):
        return None

    # What the text decodes to: a JSON escape (\ud800) spells an unpaired
    # surrogate in plain ASCII, which no request can carry
    try:
        for name, value in members.items():
            name.encode('utf-8')
            value.encode('utf-8')
    except UnicodeEncodeError:
        return None
    return members


# The one registered backend. Written by the server's start and the SaaS
# extension's load, read from the server's loop and its worker threads
_lock = threading.Lock()
_backend: Optional[KeyringBackend] = None


def set_keyring_backend(backend: Optional[KeyringBackend]) -> None:
    """
    Register the keyring store, replacing any earlier one.

    Args:
        backend: The store, or None to remove it (every credential then fails closed).
    """
    global _backend
    with _lock:
        _backend = backend


#: What a connection id's key is derived with from a backend's master key, so it is never that key.
CONNECTION_ID_CONTEXT = b'rocketride egress connection id v1'

#: The credential type of the server's own internal rows: an org's run-log key, one row per generation, its secret
#: the key (``ai.modules.task.run_log_seal``). A row of it is the server's alone: never listed or shown to a caller,
#: never made, changed or deleted through the credentials commands, never found by name, and never handed to a node,
#: whatever a node's services file declares (:func:`is_internal_type`). No node declares it; the leading underscore keeps it
#: apart from every declared type's name.
RUN_LOG_KEY_TYPE = '_rocketride_run_log_key'

#: Every internal type (:data:`RUN_LOG_KEY_TYPE` today)
INTERNAL_TYPES = frozenset({RUN_LOG_KEY_TYPE})


def is_internal_type(provider: Any) -> bool:
    """
    Whether ``provider`` is one of the server's own internal row types: a row of it is never a caller's or a node's.

    Every reader of the keyring outside the server's own users of a type (the run-log writer and replay) skips or
    refuses such a row: the credentials commands' listing (``cmd_credentials._visible``), ``create``, the lookup by
    name (:meth:`KeyringBackend.named`) and the node fetch (``node_credentials``).

    Args:
        provider: A row's credential type, or a type a request names.

    Returns:
        True for an internal type.
    """
    return isinstance(provider, str) and provider in INTERNAL_TYPES


def connection_id_from(master_key: bytes, row_id: str) -> str:
    """
    A row's connection id from a backend's master key (:meth:`KeyringBackend.connection_id`).

    One function, so every backend computes the same form: the key is
    derived (HMAC of :data:`CONNECTION_ID_CONTEXT` under the master key),
    then the row's id is HMACed under it and the first 32 hex digits kept.

    Args:
        master_key: The backend's own secret key.
        row_id: The row's id.

    Returns:
        32 lowercase hex digits.
    """
    return connection_id_with(connection_id_key(master_key), row_id)


def connection_id_key(master_key: bytes) -> bytes:
    """
    The key connection ids are computed under, derived from a backend's master key (never that key itself).

    A backend that keeps no key bytes after its start (the hosted keyring) derives it once there
    and computes each id with :func:`connection_id_with`; :func:`connection_id_from` is the two together.

    Args:
        master_key: The backend's own secret key (or a key it keeps for ids alone, never rotated).

    Returns:
        32 bytes.
    """
    return hmac.new(master_key, CONNECTION_ID_CONTEXT, hashlib.sha256).digest()


def connection_id_with(key: bytes, row_id: str) -> str:
    """
    A row's connection id under the key :func: derived.

    Args:
        key: The derived key.
        row_id: The row's id.

    Returns:
        32 lowercase hex digits.
    """
    return hmac.new(key, row_id.encode('utf-8'), hashlib.sha256).hexdigest()[:32]


def keyring_backend() -> Optional[KeyringBackend]:
    """
    The registered keyring store.

    Returns:
        The store, or None when none is registered.
    """
    with _lock:
        return _backend
