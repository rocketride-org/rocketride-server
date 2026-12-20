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

Every credential is a row in the server's database, never a value in an
engine. This module is the one door between the server and that store:

- :class:`AccountRef`: what the server holds of a row. Not secret: a control
  keeps one per node that has a credential (the ``account`` of each
  ``NodeCredential`` in ``TaskControl.credentials``), and the UI renders from it.
- :class:`KeyringBackend`: what a store implements. The SaaS extension
  registers its database backend; on OSS the server registers a file-backed
  one (``ai.credentials.credentials_file.FileKeyringBackend``) unless one is
  already registered. With none registered, no node can have a credential:
  every one fails closed.
- :class:`KeyringAdmin`: what a store implements beside :class:`KeyringBackend`
  so people can manage their credentials in it: add, change, allow more on,
  delete and list (``rrext_credentials`` ``create``, ``update``, ``allow``,
  ``delete`` and ``list``; the Add connection form is ``create``). Optional,
  and checked per subcommand: a registered backend serves ``overview``,
  ``use`` and ``test`` with none of the five, and each management subcommand
  whose calls it lacks is refused.
- :func:`set_keyring_backend` and :func:`keyring_backend`: registration. The
  backend may be registered after the server starts, so every caller reads it
  at the moment it needs it.
- :func:`secret_fields`: the one form a credential's secret is kept in. A
  backend checks a secret with it before sealing it, and the credential fetch
  (``node_credentials``) reads :meth:`KeyringBackend.secret`'s answer with it,
  so the two ends agree.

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

if TYPE_CHECKING:
    from .origins import KeyGuard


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
        scopes: The scopes the row holds (an OAuth grant's, a key's tier).
        revision: Which write of the row this is: a text that changes on every write of the row (its fields,
            secret, status or scopes), never derived from the secret; ``''`` when the backend keeps none. The
            server folds it into the node's resolved credential value, so a rotated or edited connection changes
            the key a node's IGlobal is shared by and the next start builds a fresh one (``task_credentials``).
    """

    row_id: str
    scope: str
    provider: str
    name: str
    origin: str
    # Not hashed: a mapping is not hashable, and the row id already tells two refs apart
    fields: Mapping[str, Any] = field(hash=False)
    scopes: Tuple[str, ...]
    # Last and defaulted, so a backend that builds refs without it (one that keeps no revision) still builds them
    revision: str = field(default='', compare=False)

    def __post_init__(self) -> None:
        """Freeze the fields and the scopes, so a ref shared between threads cannot change under it."""
        object.__setattr__(self, 'fields', MappingProxyType(dict(self.fields or {})))
        object.__setattr__(self, 'scopes', tuple(self.scopes or ()))


@dataclass(frozen=True)
class ScopeEdit:
    """
    One edit of what a row allows, from a form: the scopes it took away and those it added (R254).

    The form sends the list it loaded beside the list it saves, and the
    difference is this edit. A store applies it to the scopes it holds AT
    the write, inside :meth:`KeyringAdmin.update`'s one write, so a scope
    another call allowed after the form loaded stays allowed, and one it
    removed stays removed: only what this edit changed changes.

    Attributes:
        added: The scopes the edit added, each once.
        removed: The scopes the edit took away, each once.
        limit: The most the row may allow once the edit is applied.
    """

    added: Tuple[str, ...] = ()
    removed: Tuple[str, ...] = ()
    limit: int = 256

    @classmethod
    def between(cls, loaded: Iterable[str], saved: Iterable[str], limit: int = 256) -> 'ScopeEdit':
        """
        The edit that turns the list a form loaded into the list it saves.

        Args:
            loaded: What the form loaded.
            saved: What it saves.
            limit: The most the row may allow once the edit is applied.

        Returns:
            The edit: the saved names not loaded, and the loaded names not saved.
        """
        loaded, saved = list(dict.fromkeys(loaded)), list(dict.fromkeys(saved))
        return cls(
            added=tuple(name for name in saved if name not in loaded),
            removed=tuple(name for name in loaded if name not in saved),
            limit=limit,
        )

    def apply(self, stored: Iterable[str]) -> List[str]:
        """
        The scopes a row allows after this edit: the stored ones it did not remove, then the ones it added, each once.

        Args:
            stored: What the row allows at the write.

        Returns:
            The new list (a store keeps it in its own canonical order).

        Raises:
            ValueError: The list would hold more than :attr:`limit`.
        """
        removed = set(self.removed)
        result = list(dict.fromkeys([*(name for name in stored if name not in removed), *self.added]))
        if len(result) > self.limit:
            raise ValueError(f'A connection allows at most {self.limit} scopes, and this would make it {len(result)}')
        return result


@dataclass(frozen=True)
class SecretEdit:
    """
    One edit of a row's secret fields, from an update that gives some of them: each given field replaces the one held, and every other held field is kept.

    A connection's secret fields are sealed together (a database login's
    password beside its read-only user's and its client key's), and a form
    sends only the ones a person typed. A store applies this edit to the
    secret it holds AT the write, inside :meth:`KeyringAdmin.update`'s one
    write, as it applies a :class:`ScopeEdit`, so a field another save set
    meanwhile is kept too. An update that moves where the connection's key
    goes never comes as an edit: the held fields would reach the new place
    (``origins.KeyGuard``), so it replaces the secret whole (``secret``).

    Attributes:
        fields: The secret fields given, by name, each non-empty text.
        clear: The held optional secret fields the update removes, by name; never one of ``fields``. One the
            row does not hold removes nothing.
    """

    fields: Tuple[Tuple[str, str], ...] = ()
    clear: Tuple[str, ...] = ()

    @classmethod
    def of(cls, given: Mapping[str, str], clear: Iterable[str] = ()) -> 'SecretEdit':
        """
        The edit an update's secret fields, and the ones it removes, make.

        Args:
            given: The secret fields given, by name.
            clear: The secret fields removed, by name.

        Returns:
            The edit, its fields and the removed names each in name order.
        """
        return cls(fields=tuple(sorted(given.items())), clear=tuple(sorted(set(clear))))

    def apply(self, held: Mapping[str, str]) -> Dict[str, str]:
        """
        The secret fields a row holds after this edit: the held ones less those removed, each given one replacing its own.

        Args:
            held: The fields the row holds at the write (``secret_fields`` of its secret).

        Returns:
            The fields after the edit.
        """
        removed = set(self.clear)
        return {**{name: value for name, value in held.items() if name not in removed}, **dict(self.fields)}


class KeyringBackend(Protocol):
    """
    A keyring store: the server's database in the cloud, a file on OSS.

    Every method is synchronous. A choice is one level's (a person's, a
    team's or the org's) row under a pipeline key and a node id; each level
    chooses only among its own rows. The server keeps two kinds: a person's
    choice for one node of one pipeline, and a level's default per type
    (``task_credentials.DEFAULT_KEY`` with the type as the node id). A store
    keeps both alike and needs to know neither. A requirement is what one
    node of a pipeline needs: its credential type and scopes.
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

    def usable(self, *, org_id: str, user_id: Optional[str], team_id: Optional[str], provider: str) -> List[AccountRef]:
        """
        The active rows of one credential type that a person may use.

        Args:
            org_id: The org.
            user_id: The person, or None for a run with no person.
            team_id: The person's home team (a run with no caller: the
                publication's team), or None.
            provider: The credential type.

        Returns:
            Their own rows first, then their home team's, then the org's;
            within each level OLDEST FIRST (creation order, ties by a stable
            key of the store's): a level with no default set defaults to its
            first row here (``task_credentials.level_default``).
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

    def choice(self, *, org_id: str, owner_kind: str, owner_id: str, pipeline_key: str, node_id: str) -> Optional[str]:
        """
        The row one level chose for one node of one pipeline.

        One level only: the ladder that reads a person's choice and each
        level's default is the caller's (``task_credentials.TypeLadder``).

        Args:
            org_id: The org.
            owner_kind: The level: ``user``, ``team`` or ``org``.
            owner_id: That user's, team's or org's id (an org's is ``org_id``).
            pipeline_key: The pipeline (``task_credentials.pipeline_key``).
            node_id: The node's id in that pipeline.

        Returns:
            The row's id as stored (the row may since have been disabled:
            :meth:`get` says whether it is usable), or None when that level
            chose none.
        """
        ...

    def set_choice(
        self,
        *,
        org_id: str,
        owner_kind: str,
        owner_id: str,
        pipeline_key: str,
        node_id: str,
        row_id: Optional[str],
    ) -> None:
        """
        Keep, or clear, the row one level chose for one node of one pipeline, replacing an earlier choice.

        A level chooses only its own rows: the row must be in ``org_id``, of
        this owner (its scope kind and id are ``owner_kind`` and ``owner_id``)
        and active, checked in the same write that keeps it. Whether the
        caller may choose for this level (the person themselves, a team's
        admin, an org admin) is the server's check, made before this call.

        Args:
            org_id: The org.
            owner_kind: The level: ``user``, ``team`` or ``org``.
            owner_id: That user's, team's or org's id (an org's is ``org_id``).
            pipeline_key: The pipeline (``task_credentials.pipeline_key``).
            node_id: The node's id in that pipeline.
            row_id: The row chosen, or None to clear the choice (clearing a
                choice never made does nothing).

        Raises:
            ValueError: The owner, pipeline key or node id is not well formed.
            KeyError: No such row of this owner (another owner's, another
                org's and a missing one read the same), or the row is not
                active.
        """
        ...

    def choices_of(self, *, org_id: str, row_id: str, except_pipeline: str = '') -> int:
        """
        How many choices name one row: every level's, under every pipeline key but ``except_pipeline``.

        A default (``task_credentials.DEFAULT_KEY``) is a choice too: the
        server names that key in ``except_pipeline`` to count uses alone, in
        the one read.

        Args:
            org_id: The caller's org: a row of another org counts none.
            row_id: The row.
            except_pipeline: A pipeline key whose choices are not counted
                ('' = every key counts).

        Returns:
            The number of (level, pipeline, node) choices that name it.
        """
        ...

    def put_requirements(
        self,
        *,
        org_id: str,
        pipeline_key: str,
        nodes: Iterable[Mapping[str, Any]],
        recorded_by: Optional[str] = None,
    ) -> None:
        """
        Record what each credentialed node of one pipeline needs, replacing what the same recorder recorded for it.

        Rows are unique per ``(org_id, pipeline_key, recorded_by, node_id)``
        and replaced per ``(org_id, pipeline_key, recorded_by)``: two people
        who send copies of the same pipeline (one key, ``<developerId>.<projectId>``)
        each keep their own rows, neither's call removes the other's, and
        neither touches the rows recorded for nobody under that key (the
        org's, of the pipe's publication), nor does a write of those touch theirs.

        Args:
            org_id: The org.
            pipeline_key: The pipeline (``task_credentials.pipeline_key``).
            nodes: One mapping per node that needs a credential: ``node_id``,
                ``type`` (the credential type), ``scopes`` (a list: the
                fixed names and targets the node needs, each a printable
                text the store keeps as given: the server marks a fixed
                name, ``task_credentials.NAME_MARK``), ``title`` (the
                node's display title, ``''`` for none) and ``pipeline`` (the
                pipeline's display name, ``''`` for none). A store keeps all
                five and answers them from :meth:`requirements`: the Agent
                Connections screens show the two names. Empty removes this
                recorder's rows of the pipeline.
            recorded_by: The person the rows are recorded for: the server
                sends the caller's id for a pipeline the caller sent, whose
                rows only that person is shown, and None for a published
                one (or an app's own pipe), whose rows everyone in the org is shown.

        Raises:
            ValueError: The pipeline key, the recorder or a node is not well
                formed, or a node id is given twice. Nothing is written.
        """
        ...

    def requirements(self, *, org_id: str, pipeline_key: Optional[str] = None) -> List[Dict[str, Any]]:
        """
        What the credentialed nodes of one pipeline, or of every pipeline of the org, need.

        Args:
            org_id: The org.
            pipeline_key: Only this pipeline; None for all of the org's.

        Returns:
            One dict per row, by pipeline key and then in the order recorded
            (pipeline order): ``pipeline_key``, ``node_id``, ``type``,
            ``scopes``, ``title``, ``pipeline``, ``recorded_by`` (the
            person's id, or None for rows nobody recorded) and
            ``updated_at``. Every recorder's rows are answered: who is shown
            which is the server's rule (``rrext_credentials`` ``overview``),
            not the store's.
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
    def scopes(self) -> Sequence[str]:
        """The scopes it holds."""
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


#: A check an update is held to inside the keyring's own write (``rrext_credentials`` ``update``): called with the
#: row as it will be stored (its fields, scopes and status after the change, the scopes after a scope edit) and a
#: reader of the secret fields it will hold (a rotation's new ones, else those it keeps), which opens the secret only
#: when the check asks. It raises to refuse the update, and the store then writes nothing. What a form saw when it
#: loaded may be stale by the time it saves; this sees what the write is about to keep.
RowCheck = Callable[[StoredRow, Callable[[], Dict[str, str]]], None]


@runtime_checkable
class KeyringAdmin(Protocol):
    """
    A keyring people can manage credentials in: implemented beside :class:`KeyringBackend` by the same store.

    Five calls: :meth:`create`, :meth:`update`, :meth:`add_scopes`,
    :meth:`delete` and :meth:`list`. The server checks, per subcommand, for
    the calls that subcommand makes (``create``; ``list``; ``list`` and
    ``update``; ``list`` and ``add_scopes``; ``list`` and ``delete``), so a
    store with ``create`` alone still adds credentials. The server calls them
    with keyword arguments only (``row_id`` aside, but for
    :meth:`add_scopes`), off its event loop. :meth:`list` is asked for
    everything the caller can see in their org (their own, their home team's
    and the org's), with no role check; the command, not the store, decides
    each row's ``canEdit``. :meth:`create`, :meth:`update`,
    :meth:`add_scopes` and :meth:`delete` are called once the command has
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
        scopes: Iterable[str] = (),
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
                one, except that a login with a read-only user is handed a
                tier's user and password only when the row's scopes grant that
                tier (``write``, ``read``).
            origin: The upstream origin it names, or ``''``; read as ``url``
                by a type whose ``url`` the row leaves empty.
            fields: Its non-secret fields.
            scopes: The scopes it holds.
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
        scopes: Optional[Iterable[str]] = None,
        status: Optional[str] = None,
        scope_edit: Optional[ScopeEdit] = None,
        key_guard: Optional[KeyGuard] = None,
        row_check: Optional[RowCheck] = None,
        secret_edit: Optional[SecretEdit] = None,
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
                the new place. Never given with ``secret``.
            origin: A new origin; ``''`` clears it.
            fields: New non-secret fields, replacing the old; ``{}`` clears them.
            scopes: New scopes, replacing the old.
            status: A new status: ``active``, ``disabled`` or ``auth_required``.
            scope_edit: An edit of the scopes, applied to those stored at the
                write, in this same write (:meth:`ScopeEdit.apply`); never
                given with ``scopes``.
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
                change is applied (fields, scopes, a scope edit, a new
                secret) and before anything is written: the row it would
                keep, and a reader of the secret fields it would hold. What
                it raises is raised as it came, and nothing is written.

        Returns:
            The row as it is now.

        Raises:
            KeyError: No row of that org has this id.
            ValueError: An argument is not well formed, the new name is
                taken, ``secret`` and ``secret_edit`` are both given, a
                ``secret_edit`` meets a held secret that is not fields (with
                ``field`` ``secretFields``), ``scopes`` and ``scope_edit`` are both given,
                ``origin`` and ``key_guard`` are both given (with ``field``
                ``origin``), or the edit would hold more than its limit (with
                ``field`` ``scopes``), or ``key_guard`` refuses the update
                (``origins.KeyNotCarried`` or ``origins.KeyElsewhere``, raised
                as it came). Nothing is written.
        """
        ...

    def add_scopes(self, org_id: str, row_id: str, scopes: Sequence[str], max_scopes: int = 256) -> StoredRow:
        """
        Add scopes to what a row allows, in ONE write no other write can interleave with.

        Inside that write the row's scopes as they are stored then are merged
        with the given ones: the stored first, then the new, each once, in
        that order. So a scope another call removed meanwhile stays removed,
        and two calls at once both land. ``rrext_credentials`` ``allow`` is
        this call; ``update`` with ``scopes`` replaces them instead.

        Args:
            org_id: The caller's org: a row of another org is not found.
            row_id: The row's id.
            scopes: The names and targets to add, each in :meth:`update`'s form.
            max_scopes: The most the row may allow once they are added.

        Returns:
            The row as it is now, as :meth:`update` returns it.

        Raises:
            KeyError: No row of that org has this id (the file keyring's ``AccountNotFound``).
            ValueError: With ``field`` ``scopes``: a scope is not well
                formed, or the merge would hold more than ``max_scopes``.
                Nothing is written.
        """
        ...

    def delete(self, row_id: str, *, org_id: str) -> None:
        """
        Remove a row and every choice of it.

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
#: never made, changed, chosen or deleted through the credentials commands, and never handed to a node, whatever a
#: node's services file declares (:func:`is_internal_type`). No node declares it; the leading underscore keeps it
#: apart from every declared type's name.
RUN_LOG_KEY_TYPE = '_rocketride_run_log_key'

#: Every internal type (:data:`RUN_LOG_KEY_TYPE` today)
INTERNAL_TYPES = frozenset({RUN_LOG_KEY_TYPE})


def is_internal_type(provider: Any) -> bool:
    """
    Whether ``provider`` is one of the server's own internal row types: a row of it is never a caller's or a node's.

    Every reader of the keyring outside the server's own users of a type (the run-log writer and replay) skips or
    refuses such a row: the credentials commands' listing (``cmd_credentials._visible``), ``create``, ``choose`` and
    the node fetch (``node_credentials``).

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
