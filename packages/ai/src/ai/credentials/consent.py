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
The server's consent seam: where a connection owner's answers are kept.

A connection's owner (a person for their own, an admin for a team's or the organization's) allows an agent from
outside their organization, or a node that is not a platform node, to use it. Each answer is one record
(:class:`ConsentRecord`): who gave it (``owner_kind``, ``owner_id``), what for (a pipeline, an app, or the whole
publisher, the publisher always by its organization id), which uses (:data:`USE_KEYS`), and whether it is granted or
a member's request waiting for that level's admins.

- :class:`ConsentBackend`: what a store implements. The hosted account registers its database store; the
  open-source server registers none, and a server with none never asks (``task_consent``).
- :func:`set_consent_backend` and :func:`consent_backend`: registration, read at the moment of each call.
- :func:`subject_key`, :func:`use_key`, :func:`stored_use`, :func:`within`, :func:`merged` and :func:`without`: the
  one way every store keys a record's subject, tells two uses apart, compares their settings and adds or takes uses,
  so two stores keep the same records.
- :func:`iso_time`: a record's time as the wire carries it.

Every backend method is synchronous and may block on a database. Server code calls them off its event loop
(``asyncio.to_thread``). What covers a use, who may answer and what a refusal says live in
``ai.modules.task.task_consent``; a store only keeps and answers records.
"""

from __future__ import annotations

import hashlib
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from types import MappingProxyType
from typing import Any, Dict, Iterable, List, Mapping, Optional, Protocol, Sequence, Tuple, Union, runtime_checkable

#: What a subject is: one publication of a pipeline, or one app.
PIPELINE = 'pipeline'
APP = 'app'

#: The subject of a "trust this publisher" record: every agent of one publishing organization.
PUBLISHER = 'publisher'

#: Every kind of subject a record can have.
SUBJECT_KINDS = (PIPELINE, APP, PUBLISHER)

#: A record's state: an owner's answer, or a member's request waiting for that level's admins.
GRANTED = 'granted'
WAITING = 'waiting'

#: Whose a record is: the level of the connections it answers for.
OWNER_KINDS = ('user', 'team', 'org')

#: The keys of one use a record keeps, as the server describes it (``task_consent``): the connection's type, its
#: type's label and the name the node gives it, the connection's id, the scoped settings the node stores, the
#: node's id, title and provider, whether it is a platform node, for a node that is not a platform node the level of
#: the node store that serves it (``task_consent.node_level``), and, for an app, the pipeline file it is in.
USE_KEYS = (
    'type',
    'label',
    'name',
    'connectionId',
    'settings',
    'node',
    'title',
    'provider',
    'platformNode',
    'nodeLevel',
    'pipe',
)


@dataclass(frozen=True)
class ConsentSubject:
    """
    What a person is asked to allow: one pipeline publication, or one app, of one publisher.

    Attributes:
        kind: :data:`PIPELINE` or :data:`APP`.
        publisher_org_id: The publishing organization's id: who it is, whatever its developer id is or becomes.
        publisher: How the publisher is shown: its developer id, the namespace of ``name``.
        name: The registry name (``developerId.pipeId``), the app's id, or, for a pipeline the person sent, its
            project id.
        version: The version the person meets, or None when it has none (a pipeline they sent).
    """

    kind: str
    publisher_org_id: str
    publisher: str
    name: str
    version: Optional[int] = None


@dataclass(frozen=True)
class ConsentRecord:
    """
    One owner's answer for one subject, or a member's request waiting for that owner's admins.

    Attributes:
        id: The record's id.
        org_id: The organization the owner is in.
        owner_kind: ``user``, ``team`` or ``org``: whose connections it answers for.
        owner_id: The user's, team's or organization's id.
        subject_kind: :data:`PIPELINE`, :data:`APP` or :data:`PUBLISHER`.
        publisher_org_id: The publishing organization's id.
        publisher: How the publisher was shown when the record was written.
        subject_name: The pipeline's or app's name; ``''`` for a publisher.
        version: The version the answer or request was made at, or None.
        grants: The uses it holds (:func:`stored_use` each), read-only.
        state: :data:`GRANTED` or :data:`WAITING`.
        requested_by: The member who asked, for a waiting request or a grant that answered one; ``''`` for none.
        answered_by: The person who granted it; ``''`` for a waiting request.
        requested_by_name: How the member who asked is shown: their display name, else their email; ``''`` when
            nobody asked or the store cannot say.
        created_at: When it was first written.
        updated_at: When it last changed.
    """

    id: str
    org_id: str
    owner_kind: str
    owner_id: str
    subject_kind: str
    publisher_org_id: str
    publisher: str
    subject_name: str
    version: Optional[int]
    # Not hashed: mappings are not hashable, and the id already tells two records apart
    grants: Tuple[Mapping[str, Any], ...] = field(hash=False)
    state: str = GRANTED
    requested_by: str = ''
    answered_by: str = ''
    requested_by_name: str = field(default='', compare=False)
    created_at: Union[str, datetime, None] = field(default=None, compare=False)
    updated_at: Union[str, datetime, None] = field(default=None, compare=False)

    def __post_init__(self) -> None:
        """Freeze the uses, so a record shared between threads cannot change under it."""
        frozen = tuple(MappingProxyType(dict(entry)) for entry in self.grants or ())
        object.__setattr__(self, 'grants', frozen)


def subject_key(subject_kind: str, subject_name: str) -> str:
    """
    The key a store keeps a record's subject under, beside its publisher's organization: never NULL, the same case.

    A publisher's record has no name; its key is still a value, so a unique key over it never meets a NULL. The
    key is a SHA-256, so a name in other capitals is another subject on every database, whatever its collation.

    Args:
        subject_kind: :data:`PIPELINE`, :data:`APP` or :data:`PUBLISHER`.
        subject_name: The pipeline's or app's name; ``''`` for a publisher.

    Returns:
        64 lowercase hex digits.
    """
    return hashlib.sha256(f'{subject_kind}\0{subject_name}'.encode('utf-8')).hexdigest()


def iso_time(value: Any) -> Optional[str]:
    """
    A record's time as the wire carries it: ISO 8601 in UTC.

    Args:
        value: A store's time: a datetime (one without a zone is UTC, as the databases keep it) or text.

    Returns:
        ``YYYY-MM-DDTHH:MM:SSZ`` for a datetime, text as it is, None for anything else.
    """
    if isinstance(value, datetime):
        moment = value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
        return moment.astimezone(timezone.utc).isoformat().replace('+00:00', 'Z')
    return value if isinstance(value, str) else None


def use_key(use: Mapping[str, Any]) -> Tuple[str, str, str, str]:
    """
    What tells two uses apart in one record, beside their settings: the connection's type and id, and, for a node
    that is not a platform node, which node it is (``task_consent.node_level``: its provider and the node store's
    level that serves it).

    Args:
        use: A use, as the server describes it or a record keeps it.

    Returns:
        ``(type, connection id, provider, node level)``; the provider and the level are ``''`` for a platform
        node, and the level is ``''`` for a node the node store serves no row of.
    """
    platform = bool(use.get('platformNode'))
    provider = '' if platform else str(use.get('provider') or '')
    level = '' if platform else str(use.get('nodeLevel') or '')
    return str(use.get('type') or ''), str(use.get('connectionId') or ''), provider, level


def stored_use(use: Mapping[str, Any]) -> Dict[str, Any]:
    """
    A use as a record keeps it: the keys of :data:`USE_KEYS` it holds, and nothing else.

    Args:
        use: A use, as the server describes it.

    Returns:
        A new dict; ``settings`` a copy of the node's scoped settings.
    """
    kept = {key: use[key] for key in USE_KEYS if key in use}
    kept['settings'] = dict(use.get('settings') or {})
    kept['platformNode'] = bool(use.get('platformNode'))
    return kept


def within(asked: Mapping[str, Any], granted: Mapping[str, Any]) -> bool:
    """
    Whether a use's settings are equal to or narrower than a grant's: every value it stores, the grant held.

    A value is compared as it is stored: one value (a choice, a text, a number) must be among the granted values,
    and each member of a list must be. So a different value, a value added to a list, and a number other than the
    granted one (no range is compared) are wider. A setting the node stores that the grant was not given for is
    wider, and so is a granted setting the node now leaves to its default: the default is not known to be among the
    granted values.

    Args:
        asked: The settings the node stores, by setting.
        granted: The settings the grant was given for.

    Returns:
        True when the node stores exactly the settings that were granted, and each of its values is among the
        granted ones.
    """
    if any(setting not in asked for setting in granted):
        return False
    for setting, value in asked.items():
        if setting not in granted:
            return False
        held = granted[setting]
        allowed = list(held) if isinstance(held, (list, tuple)) else [held]
        values = list(value) if isinstance(value, (list, tuple)) else [value]
        if any(member not in allowed for member in values):
            return False
    return True


def _covers(wide: Mapping[str, Any], narrow: Mapping[str, Any]) -> bool:
    """Whether one use covers another: the same :func:`use_key`, and settings equal or wider (:func:`within`)."""
    return use_key(wide) == use_key(narrow) and within(narrow.get('settings') or {}, wide.get('settings') or {})


def merged(held: Iterable[Mapping[str, Any]], given: Iterable[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """
    A record's uses after some are added: one use per settings variant, none that another variant covers.

    A use approved with other settings than a held one of the same :func:`use_key` is kept beside it, so each
    variant stays approved. A given use replaces each held one it covers (equal or narrower settings); a given use a
    held or another given one covers is not kept.

    Args:
        held: The uses the record holds.
        given: The uses added.

    Returns:
        The held uses not covered, in their order, then the given ones not covered (:func:`stored_use` each).
    """
    added: List[Dict[str, Any]] = []
    for use in given:
        kept = stored_use(use)
        if any(_covers(other, kept) for other in added):
            continue
        added = [other for other in added if not _covers(kept, other)] + [kept]
    kept_held = [stored_use(use) for use in held if not any(_covers(other, use) for other in added)]
    added = [use for use in added if not any(_covers(other, use) for other in kept_held)]
    return [*kept_held, *added]


def without(held: Iterable[Mapping[str, Any]], taken: Iterable[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """
    A waiting request's uses once some are answered: those an answered use covers go (equal or narrower settings).

    Args:
        held: The uses the request holds.
        taken: The uses answered.

    Returns:
        The uses left, in their order.
    """
    answered = list(taken)
    return [stored_use(use) for use in held if not any(_covers(other, use) for other in answered)]


@runtime_checkable
class ConsentBackend(Protocol):
    """
    A consent store: the hosted account's database. Every method is synchronous.

    A store keeps records; it decides nothing. The server checks who may write each record before it calls.
    """

    def covering(
        self,
        *,
        org_id: str,
        owners: Sequence[Tuple[str, str]],
        publisher_org_id: str,
        subject_kind: str,
        subject_name: str,
    ) -> List[ConsentRecord]:
        """
        The granted records that may cover a subject's uses: each owner's for the subject, and for its publisher.

        Args:
            org_id: The organization the owners are in.
            owners: ``(kind, id)`` of each owner asked about.
            publisher_org_id: The subject's publishing organization.
            subject_kind: :data:`PIPELINE` or :data:`APP`.
            subject_name: The subject's name.

        Returns:
            The records, granted only; none of another organization or another publisher.
        """
        ...

    def grant(
        self,
        *,
        org_id: str,
        owner_kind: str,
        owner_id: str,
        subject: ConsentSubject,
        scope: str,
        uses: Sequence[Mapping[str, Any]],
        by: str,
    ) -> ConsentRecord:
        """
        Record an owner's answer: the uses added to their granted record for the subject or its publisher.

        In the same write, the same uses leave that owner's waiting request for the subject, and a request left
        with no use goes.

        Args:
            org_id: The organization the owner is in.
            owner_kind: ``user``, ``team`` or ``org``.
            owner_id: The owner's id.
            subject: What is allowed.
            scope: ``subject`` for the subject alone, :data:`PUBLISHER` for every agent of its publisher.
            uses: The uses allowed (:func:`merged` into what the record holds).
            by: The person answering.

        Returns:
            The granted record as it now is.
        """
        ...

    def request(
        self,
        *,
        org_id: str,
        owner_kind: str,
        owner_id: str,
        subject: ConsentSubject,
        uses: Sequence[Mapping[str, Any]],
        by: str,
    ) -> ConsentRecord:
        """
        Record a member's request for an owner's admins: the uses added to that owner's waiting record for the subject.

        The record's ``updated_at`` becomes now, also when it held every use already: a second request for the same
        use refreshes the one waiting and never writes a second record.

        Args:
            org_id: The organization the owner is in.
            owner_kind: ``team`` or ``org``.
            owner_id: The owner's id.
            subject: What is asked for.
            uses: The uses asked for (:func:`merged` into what the request holds).
            by: The member asking.

        Returns:
            The waiting record as it now is.
        """
        ...

    def listing(self, *, org_id: str, owners: Sequence[Tuple[str, str]]) -> List[ConsentRecord]:
        """
        Every record, granted and waiting, of some owners.

        Args:
            org_id: The organization the owners are in.
            owners: ``(kind, id)`` of each owner.

        Returns:
            The records, the newest change first.
        """
        ...

    def revoke(self, *, org_id: str, record_id: str) -> bool:
        """
        Delete a granted record.

        Args:
            org_id: The organization it must be in.
            record_id: The record.

        Returns:
            True when a granted record of that organization had that id.
        """
        ...

    def refuse(self, *, org_id: str, record_id: str) -> bool:
        """
        Delete a waiting request.

        Args:
            org_id: The organization it must be in.
            record_id: The record.

        Returns:
            True when a waiting record of that organization had that id.
        """
        ...


# The one registered backend, written by the hosted account's start and read from the server's loop and its
# worker threads
_lock = threading.Lock()
_backend: Optional[ConsentBackend] = None


def set_consent_backend(backend: Optional[ConsentBackend]) -> None:
    """
    Register the consent store, replacing any earlier one.

    Args:
        backend: The store, or None to remove it (no run is then asked about).
    """
    global _backend
    with _lock:
        _backend = backend


def consent_backend() -> Optional[ConsentBackend]:
    """
    The registered consent store.

    Returns:
        The store, or None when none is registered.
    """
    with _lock:
        return _backend
