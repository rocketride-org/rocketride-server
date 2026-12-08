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
Which physical database a resolved scope reaches (R7, plan Appendix K §7.3, §7.7).

One physical database per owner backs all three doors, and only the server
creates it, on first use. The owner is a :class:`~ai.modules.task.door_scope.DoorScope`
the resolver already decided; this module maps it to a :class:`~.backend.Target`:

======================  ======================================  ===============================================
owner                   with a broker (the provisioner's key)   without one (OSS): the SQLite file
======================  ======================================  ===============================================
``=user/<uid>`` in org  ``user:<oid>:<uid>``                    ``<store root>/.node-db/<oid>/user-<uid>.sqlite``
``=team/<tid>``         ``team:<tid>``                          ``<store root>/.node-db/<oid>/team-<tid>.sqlite``
``=org/<oid>``          ``<oid>`` (body ``{"tenant_id": oid}``) ``<store root>/.node-db/<oid>/org.sqlite``
======================  ======================================  ===============================================

The kind is part of every key and every file name, so a user, a team and an
org with the same id (``local`` on OSS) never share a database, and the user's
key carries the org, so nothing crosses an org.

A broker is configured when both ``RR_DB_BROKER_URL`` and ``RR_DB_BROKER_TOKEN``
are set: its DSNs come from ``AccountBase.resolve_db_dsn`` and are kept for
:data:`DSN_TTL` seconds per target, dropped by :func:`forget` (a login failure)
and on a 409 (a retired target). Without one the files live under the store's
own root, which must be a local disk. A DSN never leaves the server process
and is never logged.

**Creating nothing** (``create=False``, the doors' probe). A
door's open creates its database on first use: the OSS folder and file, or
the provisioner's database (``resolve_db_dsn`` calls ``/provision``, which
creates a database that does not exist yet). Asked with ``create=False``,
:meth:`TargetResolver.target_for` creates nothing. On OSS a missing file
raises :class:`TargetNotCreated` (:data:`WHY_NO_FILE`). With a broker a DSN
still in the cache is answered as always; otherwise the account is asked
``db_exists``, which looks and never creates: True, and ``resolve_db_dsn``
is called (on an active database the provisioner creates nothing); False
raises :data:`WHY_NOT_PROVISIONED` (never created, or retired); None or a raise
is :data:`WHY_NOT_CACHED`, since whether it exists cannot be told without
creating it. ``resolve_db_dsn`` is never called with ``create=False``
unless ``db_exists`` answered True.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Dict, Mapping, Optional, Tuple

from .backend import DoorRefusal, Target

if TYPE_CHECKING:
    from ai.modules.task.door_scope import DoorScope

# ==== Constants ==================================================================

#: Seconds a target's DSN is kept (C12).
DSN_TTL = 300.0

#: The broker's two settings; both set means the provisioner serves every target.
BROKER_URL = 'RR_DB_BROKER_URL'
BROKER_TOKEN = 'RR_DB_BROKER_TOKEN'

#: The folder under the store's root that holds the OSS files, outside every org tree (C24).
NODE_DB = '.node-db'

#: An id that may name a file: the provisioner's owner-id shape, never ``..`` or a separator.
_SAFE_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9._@-]{0,127}')

#: The sentence for a store the files cannot live on (§7.7).
BUCKET_REFUSAL = (
    "the database and vector doors keep one SQLite file per owner on the server's own disk, and this "
    "server's store is {scheme}://, not a local disk; set RR_DB_BROKER_URL and RR_DB_BROKER_TOKEN to serve "
    'them from Postgres'
)

#: The sentence for a retired target (§7.3: HTTP 409 from the provisioner).
RETIRED_REFUSAL = (
    'the {kind} database this scope names has been retired (its team was deleted, or its user left the '
    'organization) and cannot be used'
)

#: Why a target is not there (:attr:`TargetNotCreated.why`): the OSS file is not there yet.
WHY_NO_FILE = 'no_file'

#: Why: the account said the broker's database is not active (never created, or retired or being dropped).
WHY_NOT_PROVISIONED = 'not_provisioned'

#: Why: the broker's DSN is not cached and the account could not say whether the database exists.
WHY_NOT_CACHED = 'not_cached'

_log = logging.getLogger(__name__)


class TargetRetired(DoorRefusal):
    """
    The provisioner answered 409 for a target: it is retired (its team was deleted, or its user left the organization).

    Refused in :data:`RETIRED_REFUSAL`'s words. The doors' listener ends every
    handle still open on the target when it sees one, so a team's
    retirement reaches the handles already open on its database, not only
    the next open.

    Attributes:
        key: The retired target's key (:attr:`Target.key`).
    """

    def __init__(self, key: str, kind: str) -> None:
        """
        Args:
            key: The retired target's key.
            kind: ``user``, ``team`` or ``org``, for the words.
        """
        super().__init__(RETIRED_REFUSAL.format(kind=kind))
        self.key = key


class TargetNotCreated(Exception):
    """
    ``target_for(..., create=False)``: the target is not there to reach without creating it.

    Never raised to a door's open, which always creates; only the probe asks with ``create=False``.

    Attributes:
        target: The target the scope names; its ``url`` is '' for a broker target.
        why: :data:`WHY_NO_FILE`, :data:`WHY_NOT_PROVISIONED` or :data:`WHY_NOT_CACHED`.
        known: True when the target is known not to be usable now (:data:`WHY_NO_FILE`,
            :data:`WHY_NOT_PROVISIONED`); False when that cannot be told without
            creating it (:data:`WHY_NOT_CACHED`).
    """

    def __init__(self, target: Target, why: str) -> None:
        """
        Args:
            target: The target the scope names.
            why: Why it is not there.
        """
        super().__init__(
            'not cached' if why == WHY_NOT_CACHED else f'the {target.kind} database of this scope is not created yet'
        )
        self.target = target
        self.why = why
        self.known = why != WHY_NOT_CACHED


# ==== The SQLAlchemy URL =========================================================


def to_sqlalchemy_url(dsn: str) -> str:
    """
    Normalise a libpq URL DSN to a SQLAlchemy psycopg2 URL.

    ``psycopg2.connect`` accepts a bare ``postgresql://`` / ``postgres://`` URL,
    but SQLAlchemy's ``create_engine`` needs an explicit driver in the scheme.
    A DSN that already names a driver (``postgresql+psycopg2://``) or is a
    key/value libpq string (``host=... dbname=...``) is passed through
    unchanged.

    Args:
        dsn: The DSN.

    Returns:
        The SQLAlchemy URL.
    """
    if '+' in dsn.split(':', 1)[0]:
        # The scheme already carries a driver (postgresql+psycopg2://)
        return dsn
    for prefix in ('postgresql://', 'postgres://'):
        if dsn.startswith(prefix):
            return 'postgresql+psycopg2://' + dsn[len(prefix) :]
    return dsn


# ==== Where the server's files live ==============================================


def broker_configured(environ: Optional[Mapping[str, str]] = None) -> bool:
    """
    Whether the provisioner serves the targets: both broker settings set.

    Args:
        environ: The environment to read (default: this process's).

    Returns:
        True when both are set to something other than blanks.

    Raises:
        DoorRefusal: Exactly one of the two is set: a half-configured broker
            is refused rather than quietly served from SQLite.
    """
    environ = os.environ if environ is None else environ
    url = str(environ.get(BROKER_URL) or '').strip()
    token = str(environ.get(BROKER_TOKEN) or '').strip()
    if url and token:
        return True
    if url or token:
        missing = BROKER_TOKEN if url else BROKER_URL
        raise DoorRefusal(
            f'this server names a database broker but not its {missing}; the doors serve no database until '
            f'both {BROKER_URL} and {BROKER_TOKEN} are set'
        )
    return False


def _plain_path(text: str) -> str:
    """
    A path without Windows' long-path prefix, which SQLite's URL does not take.

    Args:
        text: The path as the store holds it.

    Returns:
        The path, ``\\\\?\\UNC\\host\\share`` as ``\\\\host\\share`` and ``\\\\?\\C:\\x`` as ``C:\\x``.
    """
    if text.startswith('\\\\?\\UNC\\'):
        return '\\\\' + text[len('\\\\?\\UNC\\') :]
    if text.startswith('\\\\?\\'):
        return text[len('\\\\?\\') :]
    return text


def store_root() -> Path:
    """
    The local directory the server's store lives in: where the OSS files go.

    Read from the server's own store (``Store.instance()``, built from
    ``RR_STORE_URL``), so the files sit beside what the server already keeps.

    Returns:
        The store's root directory.

    Raises:
        DoorRefusal: The store is a bucket (``s3://``, ``azure://``): the
            files need a local disk or a broker (§7.7).
    """
    from ai.account.store import Store

    # Step 1: the backend the server runs on; its URL is what RR_STORE_URL resolved to
    backend = Store.instance().raw_store()
    url = str(getattr(backend, '_url', '') or '')
    scheme = url.split('://', 1)[0].lower() if '://' in url else ''

    # Step 2: a local disk only
    if scheme != 'filesystem':
        raise DoorRefusal(BUCKET_REFUSAL.format(scheme=scheme or 'an unknown'))

    # Step 3: the root the filesystem backend resolved (expanded and absolute)
    root = getattr(backend, '_root_path', None)
    return Path(_plain_path(str(root))) if root is not None else Path(url[len('filesystem://') :])


# ==== The owner ==================================================================


def _owner(scope: 'DoorScope') -> Tuple[str, str]:
    """
    The kind and id of a resolved scope's owner.

    Args:
        scope: The resolved scope.

    Returns:
        ``(kind, id)``: ``user``, ``team`` or ``org``, and its id.

    Raises:
        DoorRefusal: The owner is not a user, a team or an org.
    """
    from ai.account.audience import AudienceError, parse_owner

    try:
        owner = parse_owner(scope.owner)
    except AudienceError:
        raise DoorRefusal('this scope resolved to no user, team or organization the doors serve') from None
    if owner.kind not in ('user', 'team', 'org') or not owner.id:
        raise DoorRefusal('this scope resolved to no user, team or organization the doors serve')
    return owner.kind, owner.id


def _safe(value: str, what: str) -> str:
    """
    An id that may name a file.

    Args:
        value: The id.
        what: What it is, for the refusal.

    Returns:
        The id.

    Raises:
        DoorRefusal: Not one: empty, too long, a separator or ``..`` in it.
    """
    if not _SAFE_ID.fullmatch(value or '') or '..' in value:
        raise DoorRefusal(f'the {what} of this scope cannot name a database file')
    return value


# ==== The provisioner's key ======================================================


def provisioner_key(kind: str, org_id: str, owner_id: str) -> str:
    """
    The key of an owner's database the provisioner serves: the one rule, for an open and for a retirement alike.

    ``user:<org>:<uid>`` for a user (the org in it, so nothing crosses an
    org), ``team:<tid>`` for a team, and the org's own id for an org.
    :meth:`TargetResolver._provisioned` names its targets by it, and the
    account's retirement of a database names the handles to end by it
    (``deploy_events.retire_door_targets``), so the two never drift.

    Args:
        kind: ``user``, ``team`` or ``org``.
        org_id: The org; required for a user and an org.
        owner_id: The user's or team's id; required for a user and a team,
            not read for an org.

    Returns:
        The target's key (:attr:`Target.key` of a broker target).

    Raises:
        ValueError: The kind is none of the three, or an id the key needs is empty.
    """
    if kind == 'user':
        if not org_id or not owner_id:
            raise ValueError('a user database is named by its org and its user')
        return f'user:{org_id}:{owner_id}'
    if kind == 'team':
        if not owner_id:
            raise ValueError('a team database is named by its team')
        return f'team:{owner_id}'
    if kind == 'org':
        if not org_id:
            raise ValueError('an org database is named by its org')
        return org_id
    raise ValueError('a database belongs to a user, a team or an org')


async def _db_exists(account: Any, client_id: str, scope: str, owner_id: str) -> Optional[bool]:
    """
    The account's ``db_exists``: whether a broker's database exists, asked without creating it.

    Args:
        account: The account layer.
        client_id: The org.
        scope: ``org``, ``team`` or ``user``.
        owner_id: The team or user id; '' for the org.

    Returns:
        True or False as the account answered; None for any other answer or
        a raise (logged by its type, never its text).
    """
    try:
        answer = await account.db_exists(client_id, scope, owner_id)
    except asyncio.CancelledError:
        raise
    except Exception as error:  # noqa: BLE001 - the probe answers "not checked"; its type is logged
        _log.warning('The doors could not ask whether a database exists: %s', type(error).__name__)
        return None
    return answer if isinstance(answer, bool) else None


# ==== The resolver ===============================================================


class TargetResolver:
    """
    The owner-to-target map, and the DSN cache of the broker's targets.

    Its cache is read on the server's loop (``target_for``) and dropped from
    the egress core's (``forget``), so it takes a lock.
    """

    def __init__(
        self,
        *,
        clock: Callable[[], float] = time.monotonic,
        environ: Optional[Mapping[str, str]] = None,
        root: Optional[Callable[[], Path]] = None,
    ) -> None:
        """
        Args:
            clock: A monotonic clock, injectable for tests.
            environ: The environment the broker is read from (default: this process's, read at each call).
            root: Where the OSS files live (default: :func:`store_root`).
        """
        self._clock = clock
        self._environ = environ
        self._root = root or store_root
        self._lock = threading.Lock()
        self._dsns: Dict[str, Tuple[float, str]] = {}
        # Retirements recorded for the provisioner answers still in flight (see :meth:`retire`): an epoch a key, and
        # the count of answers in flight; the record is cleared whenever none is, so it never grows past them
        self._epoch = 0
        self._asking = 0
        self._retired: Dict[str, int] = {}

    def forget(self, target_key: str) -> None:
        """
        Drop a target's cached DSN: its next open asks the provisioner again.

        Args:
            target_key: The target's key (:attr:`Target.key`).
        """
        with self._lock:
            self._dsns.pop(target_key, None)

    def retire(self, target_key: str) -> None:
        """
        The account retired a target: drop its cached DSN, and refuse the provisioner answers for it still in flight.

        An answer the provisioner gave before the retirement but that is not
        cached yet would otherwise be cached for :data:`DSN_TTL`, so opens
        would reach the retired database until it expired. Such an answer
        is not cached and its open is refused as retired (:class:`TargetRetired`).

        Args:
            target_key: The target's key (:attr:`Target.key`).
        """
        with self._lock:
            self._dsns.pop(target_key, None)
            if self._asking:
                self._epoch += 1
                self._retired[target_key] = self._epoch

    async def target_for(self, account: Any, scope: 'DoorScope', *, create: bool = True) -> Target:
        """
        The physical database a resolved scope reaches.

        Args:
            account: The account layer (``resolve_db_dsn``, and with ``create``
                False ``db_exists``, are called on it with a broker).
            scope: The resolved scope.
            create: False to create nothing (the doors' probe): no OSS
                folder or file is made, and ``resolve_db_dsn``, which creates,
                is called only after ``db_exists`` answered True.

        Returns:
            The target.

        Raises:
            DoorRefusal: The scope has no organization, an id cannot name a
                target, the store is a bucket with no broker, the broker is
                half configured, or the target is retired (409).
            RuntimeError: The provisioner failed otherwise (unreachable, 403,
                a bad answer); its message names no DSN, but is the server's
                own, not a user's sentence.
            TargetNotCreated: ``create`` is False, and the OSS file is not
                there (:data:`WHY_NO_FILE`), or the broker target's DSN is not
                cached and the account said it is not active
                (:data:`WHY_NOT_PROVISIONED`) or could not say (:data:`WHY_NOT_CACHED`).
        """
        # Step 1: the owner, and the org every target lives in
        kind, owner_id = _owner(scope)
        org_id = str(scope.org_id or '')
        if not org_id:
            raise DoorRefusal(f'this {kind} scope belongs to no organization, so it has no database')

        # Step 2: the broker's target, or the OSS file
        if broker_configured(self._environ):
            return await self._provisioned(account, kind, owner_id, org_id, create=create)
        return await self._file(kind, owner_id, org_id, create=create)

    async def _provisioned(self, account: Any, kind: str, owner_id: str, org_id: str, *, create: bool = True) -> Target:
        """
        A target the provisioner serves: its key, and its DSN from the cache or ``resolve_db_dsn``.

        Args:
            account: The account layer.
            kind: ``user``, ``team`` or ``org``.
            owner_id: The user, team or org id.
            org_id: The org.
            create: False to create nothing: ``resolve_db_dsn`` calls
                ``/provision``, which creates a database that does not exist
                yet, so with no fresh DSN cached it is called only after the
                account's ``db_exists``, which only looks, answered True.

        Returns:
            The target.

        Raises:
            DoorRefusal: The target is retired (HTTP 409: :class:`TargetRetired`), or the provisioner refused its ids.
            RuntimeError: The provisioner failed otherwise.
            TargetNotCreated: ``create`` is False, no fresh DSN is cached, and
                ``db_exists`` answered False (:data:`WHY_NOT_PROVISIONED`), or
                None or raised (:data:`WHY_NOT_CACHED`).
        """
        # Step 1: the provisioner's key and the call that names it (provisioner.py:214-224); the key by
        # the one rule a retirement names its target by too
        key = provisioner_key(kind, org_id, owner_id)
        scope, owner = kind, ('' if kind == 'org' else owner_id)

        # Step 2: a DSN still fresh in the cache
        now = self._clock()
        with self._lock:
            cached = self._dsns.get(key)
        if cached is not None and cached[0] > now:
            return Target(key, kind, owner_id, org_id, 'postgresql', cached[1])
        if not create:
            # Step 3: resolving would create the database were it not there, so the account is asked first
            # whether it exists, which only looks: only True goes on to resolve (an active database's
            # /provision creates nothing)
            exists = await _db_exists(account, org_id, scope, owner)
            if exists is not True:
                why = WHY_NOT_PROVISIONED if exists is False else WHY_NOT_CACHED
                raise TargetNotCreated(Target(key, kind, owner_id, org_id, 'postgresql', ''), why)

        # Step 4: the provisioner, through the account; a 409 is a retired target,
        # and drops whatever was cached for it. A retirement the account records meanwhile (retire) is seen in step 5
        with self._lock:
            self._asking += 1
            started = self._epoch
        try:
            try:
                dsn = await account.resolve_db_dsn(org_id, scope, owner)
            except RuntimeError as error:
                if 'HTTP 409' in str(error):
                    # The provisioner says it is retired: as the account's own retirement does, the cached DSN goes
                    # and so does every answer for it still in flight (an earlier one, asked before, would cache it)
                    self.retire(key)
                    raise TargetRetired(key, kind) from None
                raise
            except (ValueError, NotImplementedError) as error:
                # The account's own sentence on the ids or the configuration: never a DSN
                raise DoorRefusal(f'this {kind} database cannot be resolved: {error}') from None

            # Step 5: kept for DSN_TTL, never logged; unless the account retired the target while the provisioner
            # answered, whose DSN is then neither cached nor used
            url = to_sqlalchemy_url(dsn)
            with self._lock:
                retired = self._retired.get(key, 0) > started
                if not retired:
                    self._dsns[key] = (self._clock() + DSN_TTL, url)
            if retired:
                raise TargetRetired(key, kind)
            return Target(key, kind, owner_id, org_id, 'postgresql', url)
        finally:
            with self._lock:
                self._asking -= 1
                if not self._asking:
                    self._retired.clear()

    async def _file(self, kind: str, owner_id: str, org_id: str, *, create: bool = True) -> Target:
        """
        The OSS target: one SQLite file per owner under ``<store root>/.node-db/<org>/``.

        Args:
            kind: ``user``, ``team`` or ``org``.
            owner_id: The user, team or org id.
            org_id: The org.
            create: False to make no folder, and to answer only a file already there.

        Returns:
            The target, its key the file's path.

        Raises:
            DoorRefusal: An id cannot name a file, or the store is a bucket.
            TargetNotCreated: ``create`` is False and the file is not there (``known``).
        """
        # Step 1: the file's name, the kind in it so equal ids of two kinds never meet
        folder = _safe(org_id, 'organization')
        if kind == 'user':
            name = f'user-{_safe(owner_id, "user")}.sqlite'
        elif kind == 'team':
            name = f'team-{_safe(owner_id, "team")}.sqlite'
        else:
            name = 'org.sqlite'

        # Step 2: the folder, made on first use (off the loop: it touches the disk). With create False
        # nothing is made, and a file not there yet is said so: its first connection would create it
        path = self._root() / NODE_DB / folder / name
        target = Target(str(path), kind, owner_id, org_id, 'sqlite', 'sqlite:///' + path.as_posix())
        if not create:
            if not await asyncio.to_thread(path.is_file):
                raise TargetNotCreated(target, WHY_NO_FILE)
            return target
        await asyncio.to_thread(path.parent.mkdir, parents=True, exist_ok=True)

        # Step 3: the file is created by its first connection
        return target


# ==== The process's resolver =====================================================

_resolver = TargetResolver()


async def target_for(account: Any, scope: 'DoorScope', *, create: bool = True) -> Target:
    """
    The physical database a resolved scope reaches, through the process's resolver.

    Args:
        account: The account layer.
        scope: The resolved scope.
        create: False to create nothing (see :meth:`TargetResolver.target_for`).

    Returns:
        The target.

    Raises:
        DoorRefusal: See :meth:`TargetResolver.target_for`.
        RuntimeError: The provisioner failed otherwise.
        TargetNotCreated: ``create`` is False and the target is not there to reach without creating it.
    """
    return await _resolver.target_for(account, scope, create=create)


def forget(target_key: str) -> None:
    """
    Drop a target's cached DSN from the process's resolver (a login failure).

    Args:
        target_key: The target's key.
    """
    _resolver.forget(target_key)


__all__ = [
    'BROKER_TOKEN',
    'BROKER_URL',
    'BUCKET_REFUSAL',
    'DSN_TTL',
    'NODE_DB',
    'RETIRED_REFUSAL',
    'WHY_NOT_CACHED',
    'WHY_NOT_PROVISIONED',
    'WHY_NO_FILE',
    'TargetNotCreated',
    'TargetRetired',
    'TargetResolver',
    'broker_configured',
    'forget',
    'provisioner_key',
    'store_root',
    'target_for',
    'to_sqlalchemy_url',
]
