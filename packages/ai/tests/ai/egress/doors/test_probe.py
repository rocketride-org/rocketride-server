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
Unit tests for ai.egress.doors.probe: the doors' on-demand probe (R7).

The probe runs against a real :class:`DoorsService` made current with
``install``: its target resolver is the real OSS one (the SQLite files land
in ``tmp_path``), and the account is a fake that records what it was asked.
The SQLite checks run the real backends; the Postgres checks run fake
backends scripted per operation, except the unreachable-target test, which
runs the real ones against a port nothing listens on.

The probe creates nothing, so a test that checks a target
makes it first as a run would: an OSS file (``_existing``), or a broker
target's DSN cached by an open (``opened``). Every test gets a fresh
per-person gate.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Tuple

import pytest

from ai.account.base import AccountBase, DbDecision
from ai.account.models import AccountInfo
from ai.egress.doors import probe as probe_module
from ai.egress.doors.authorize import AUDIT_UNWRITTEN
from ai.egress.doors.backend import DoorConnectFailure, DoorQueryFailure, DoorRefusal, Target
from ai.egress.doors.graph import CONNECT_FAILED as GRAPH_CONNECT_FAILED
from ai.egress.doors.graph import GRAPH_NEEDS_AGE, NO_AGE_EXTENSION
from ai.egress.doors.probe import (
    MAX_USER_PROBES,
    MAX_USER_PROBES_PER_MINUTE,
    NO_AGE,
    NO_PGVECTOR,
    NO_SERVICE,
    NO_TURN,
    NOT_CHECKED,
    NOT_CREATED,
    NOT_PROVISIONED,
    PGVECTOR_SQL,
    PROBE_CONTROL,
    PROBE_WINDOW,
    SERVER_FAILURE,
    TOO_MANY_PROBES,
    _ProbeGate,
    probe,
)
from ai.egress.doors.service import MAX_PROBE_OPERATIONS, PROBE_LANE, DoorsService, install
from ai.egress.doors.targets import TargetResolver
from ai.egress.doors.vector import PG_CONNECT_FAILED
from ai.modules.task.door_scope import DoorScope

# ==== Fakes ======================================================================

#: The broker's two settings: the targets come from the provisioner (Postgres).
BROKER = {'RR_DB_BROKER_URL': 'https://broker.example/provision', 'RR_DB_BROKER_TOKEN': 'broker-token'}

#: What a DSN carries that no answer may: the password, the role, the host and the database.
SECRETS = ('s3cret', 't_role', 'pg-tenant.internal', 't_org', '6432')

ALICE = AccountInfo(
    userId='alice',
    organization={
        'id': 'org-1',
        'name': 'org-1',
        'permissions': [],
        'teams': [{'id': 'team-dev', 'name': 'Development', 'permissions': ['task.data']}],
    },
    teamOrder=['team-dev'],
)


def _person(user_id: str) -> AccountInfo:
    """Another member of alice's org and team."""
    return AccountInfo(userId=user_id, organization=dict(ALICE.organization), teamOrder=['team-dev'])


def _existing(tmp_path: Any, name: str = 'org.sqlite') -> Any:
    """An OSS file of org-1 made as a run's first open makes it (an empty file is an empty SQLite database)."""
    path = tmp_path / '.node-db' / 'org-1' / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()
    return path


@pytest.fixture(autouse=True)
def _fresh_gate(monkeypatch):
    """Every test its own per-person gate, so no test's probes count against another's."""
    monkeypatch.setattr(probe_module, '_gate', _ProbeGate())


class FakeAccount:
    """The account layer: a fixed decision, a DSN per target and a db_exists answer, every question recorded."""

    def __init__(
        self,
        allowed: bool = True,
        reason: str = 'single_tenant',
        limits: Any = None,
        dsn: str = 'postgresql://t_role:s3cret@pg-tenant.internal:6432/t_org',
        exists: Any = None,
    ) -> None:
        self.allowed = allowed
        self.reason = reason
        self.limits = {'kind': 'session'} if limits is None else limits
        self.dsn = dsn
        self.exists = exists
        self.limit_calls: List[Tuple[str, bool]] = []
        self.targets: List[Dict[str, Any]] = []
        self.audits: List[Dict[str, Any]] = []
        self.dsn_calls: List[Tuple[str, str, str]] = []
        self.exists_calls: List[Tuple[str, str, str]] = []

    async def resolve_db_dsn(self, client_id: str, scope: str = 'org', owner_id: str = '') -> str:
        self.dsn_calls.append((client_id, scope, owner_id))
        return self.dsn

    async def db_exists(self, client_id: str, scope: str = 'org', owner_id: str = '') -> Optional[bool]:
        self.exists_calls.append((client_id, scope, owner_id))
        if isinstance(self.exists, Exception):
            raise self.exists
        return self.exists

    async def credential_limits(self, info: AccountInfo, *, deploy: bool) -> Dict[str, Any]:
        self.limit_calls.append((info.userId, deploy))
        if isinstance(self.limits, Exception):
            raise self.limits
        return dict(self.limits)

    async def authorize_door_target(self, target: Dict[str, Any]) -> DbDecision:
        self.targets.append(target)
        return DbDecision(self.allowed, self.reason)

    async def audit(self, user_id, source, reason, request_data=None, response_data=None, org_id=None) -> None:
        self.audits.append({'user_id': user_id, 'reason': reason, 'request': request_data})


class RecordingResolver(TargetResolver):
    """The real owner-to-target map, recording every DSN it is told to forget."""

    def __init__(self, **options: Any) -> None:
        super().__init__(**options)
        self.forgotten: List[str] = []

    def forget(self, target_key: str) -> None:
        self.forgotten.append(target_key)
        super().forget(target_key)


class FakeBackend:
    """A backend whose operations answer from a script: a body, or an exception to raise."""

    def __init__(self, door: str, target: Target, script: Dict[str, Any], made: List['FakeBackend']) -> None:
        self.door = door
        self.target = target
        self.dialect = target.dialect
        self.script = script
        self.calls: List[Tuple[str, Dict[str, Any]]] = []
        self.closed = False
        self.thread = threading.current_thread().name
        made.append(self)

    @property
    def in_transaction(self) -> bool:
        return False

    def call(self, op: str, args: Dict[str, Any], data: Optional[bytes]) -> Tuple[Dict[str, Any], Optional[bytes]]:
        self.calls.append((op, args))
        answer = self.script.get(op, {})
        if isinstance(answer, BaseException):
            raise answer
        return answer, None

    def close(self) -> None:
        self.closed = True


def _fakes(made: List[FakeBackend], **scripts: Dict[str, Any]) -> Dict[str, Any]:
    """A backend class per door named, each built on its own script."""
    return {
        door: (lambda target, door=door, script=script: FakeBackend(door, target, script, made))
        for door, script in scripts.items()
    }


def _probe(
    tmp_path: Any,
    door: str,
    scope: str = '@org',
    *,
    graph: Optional[str] = None,
    account: Optional[FakeAccount] = None,
    backends: Optional[Dict[str, Any]] = None,
    environ: Optional[Dict[str, str]] = None,
    info: Any = ALICE,
    stop_pool: bool = False,
    opened: bool = True,
    root: Any = None,
    resolver: Any = None,
) -> SimpleNamespace:
    """
    Probe through a listener made current for the call; its pools are stopped after it.

    With a broker and ``opened``, a run's open of the org's target comes first, so its DSN is cached as a run
    leaves it (the probe then reaches it from the cache, as a run would).
    """
    account = account or FakeAccount()
    resolver = (resolver or RecordingResolver)(environ=environ or {}, root=root or (lambda: tmp_path))
    if environ and opened:
        asyncio.run(resolver.target_for(account, DoorScope('org-1', '=org/org-1')))
    service = DoorsService(
        identity=None,
        engine_of=lambda engine_id: None,
        account=account,
        resolver=resolver,
        backends=backends,
        workers=2,
        close_workers=1,
    )
    if stop_pool:
        service._workers.shutdown(wait=True)

    async def run() -> Dict[str, Any]:
        install(service, asyncio.get_running_loop())
        try:
            return await probe(info, door, scope, graph=graph)
        finally:
            install(None)

    try:
        answer = asyncio.run(run())
    finally:
        service._workers.shutdown(wait=True)
        service._closers.shutdown(wait=True)
    return SimpleNamespace(answer=answer, account=account, resolver=resolver)


def _rows(answer: Dict[str, Any]) -> List[Tuple[bool, str]]:
    """The rows as (ok, message)."""
    return [(row['ok'], row['message']) for row in answer['results']]


def _assert_shape(answer: Dict[str, Any], scope: str) -> None:
    """The credential Test's shape: ok the AND of the rows, every row of the one scope word."""
    assert set(answer) == {'ok', 'available', 'message', 'results'}
    assert answer['available'] is True
    assert answer['ok'] == all(row['ok'] for row in answer['results'])
    for row in answer['results']:
        assert set(row) == {'scope', 'ok', 'message'}
        assert row['scope'] == scope
    assert '\n' not in answer['message']


# ==== Each door on SQLite, for real ==============================================


def test_the_database_door_on_sqlite_reaches_its_file_and_reads_select_1(tmp_path):
    _existing(tmp_path)
    probed = _probe(tmp_path, 'database')
    _assert_shape(probed.answer, '@org')
    assert _rows(probed.answer) == [(True, 'reached (sqlite): SELECT 1 answered')]
    assert probed.answer['ok'] is True
    assert probed.answer['message'] == 'The database door reaches the @org database: 1 check passed'


def test_the_unscoped_database_door_reaches_the_persons_own_file(tmp_path):
    _existing(tmp_path, 'user-alice.sqlite')
    probed = _probe(tmp_path, 'database', '')
    _assert_shape(probed.answer, '')
    assert _rows(probed.answer) == [(True, 'reached (sqlite): SELECT 1 answered')]


def test_a_scope_word_in_any_case_answers_in_the_doors_own_word(tmp_path):
    _existing(tmp_path, 'team-team-dev.sqlite')
    probed = _probe(tmp_path, 'database', '@Team')
    _assert_shape(probed.answer, '@team')
    assert _rows(probed.answer) == [(True, 'reached (sqlite): SELECT 1 answered')]


def test_the_vector_door_on_sqlite_needs_no_extension(tmp_path):
    _existing(tmp_path)
    probed = _probe(tmp_path, 'vector')
    _assert_shape(probed.answer, '@org')
    assert _rows(probed.answer) == [
        (True, 'reached (sqlite)'),
        (True, 'brute-force search, no extension needed'),
    ]
    assert probed.answer['message'] == 'The vector door reaches the @org database: 2 checks passed'


@pytest.mark.parametrize('made', [False, True])
def test_the_graph_door_on_sqlite_is_refused_as_the_reach_row(tmp_path, made):
    # Whether or not the file is there: the graph door refuses SQLite whatever it holds (C26)
    if made:
        _existing(tmp_path)
    probed = _probe(tmp_path, 'graph', graph='kg')
    _assert_shape(probed.answer, '@org')
    # C26's sentence, one row: no AGE row and no graph row after it
    assert _rows(probed.answer) == [(False, GRAPH_NEEDS_AGE)]
    assert probed.answer['ok'] is False
    assert probed.answer['message'] == GRAPH_NEEDS_AGE
    assert (tmp_path / '.node-db').exists() is made


# ==== It creates nothing =========================================================


@pytest.mark.parametrize('door', ['database', 'vector'])
@pytest.mark.parametrize('scope', ['', '@team', '@org'])
def test_a_probe_on_a_fresh_oss_person_creates_no_file_or_folder_and_says_the_door_is_usable(tmp_path, door, scope):
    # Failing first: the probe's target_for made the .node-db folder and the checks' first connection made the
    # SQLite file
    probed = _probe(tmp_path, door, scope)
    assert not (tmp_path / '.node-db').exists()
    assert list(tmp_path.iterdir()) == []
    label = scope.lower()
    _assert_shape(probed.answer, label)
    # The decision ran in full, and the row passes: the door is usable, and its first run creates the file
    assert len(probed.account.targets) == 1
    assert _rows(probed.answer) == [(True, NOT_CREATED)]
    assert NOT_CREATED == 'not created yet: the first run that uses this door creates it'
    assert probed.answer['ok'] is True
    assert probed.answer['message'] == f"The {door} door's {label or 'unscoped'} database: {NOT_CREATED}"


def test_once_a_run_made_the_file_the_probe_reaches_it_and_still_creates_nothing_else(tmp_path):
    # The pair: the same probe after a run's open (create=True, as the listener opens) reaches and checks the file
    asyncio.run(TargetResolver(environ={}, root=lambda: tmp_path).target_for(None, DoorScope('org-1', '=org/org-1')))
    folder = tmp_path / '.node-db' / 'org-1'
    assert folder.is_dir() and list(folder.iterdir()) == []
    _existing(tmp_path)
    probed = _probe(tmp_path, 'database')
    assert _rows(probed.answer) == [(True, 'reached (sqlite): SELECT 1 answered')]
    # No other owner's file appeared
    assert sorted(p.name for p in folder.iterdir() if p.suffix == '.sqlite') == ['org.sqlite']


class RemovingResolver(RecordingResolver):
    """The real resolver, and the file it found removed right after it looked: the race a probe must not lose."""

    async def target_for(self, account: Any, scope: Any, *, create: bool = True) -> Target:
        target = await super().target_for(account, scope, create=create)
        Path(target.key).unlink()
        return target


@pytest.mark.parametrize('door', ['database', 'vector'])
def test_a_file_removed_between_the_check_and_the_connect_is_not_created_and_is_said_not_there(tmp_path, door):
    # Failing first: the resolver's is_file() said the file was there, and the backend's sqlite3.connect then
    # created it again, empty, and set it to WAL; the probe now opens it by a mode=rw URI, which never creates
    folder = tmp_path / '.node-db' / 'org-1'
    _existing(tmp_path)
    probed = _probe(tmp_path, door, resolver=RemovingResolver)
    assert list(folder.iterdir()) == []
    _assert_shape(probed.answer, '@org')
    assert _rows(probed.answer) == [(True, NOT_CREATED)]
    assert probed.resolver.forgotten == []


@pytest.mark.parametrize('door', ['database', 'vector'])
def test_a_probe_leaves_an_existing_files_journal_mode_and_no_other_file(tmp_path, door):
    # Failing first: the probe's connection set journal_mode = WAL, so a file in rollback-journal mode came out
    # of a probe in WAL mode (each door's own pragmas, run for a run's connection)
    path = _existing(tmp_path)
    with closing(sqlite3.connect(path)) as conn:
        conn.execute('CREATE TABLE t (x INTEGER)')
        conn.commit()
        assert conn.execute('PRAGMA journal_mode').fetchone() == ('delete',)
    probed = _probe(tmp_path, door)
    assert probed.answer['ok'] is True
    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute('PRAGMA journal_mode').fetchone() == ('delete',)
    assert sorted(p.name for p in path.parent.iterdir()) == ['org.sqlite']


def test_a_probe_of_a_wal_file_reads_it_and_leaves_no_wal_or_shm_file_behind(tmp_path):
    # The probe opens with mode=rw, not mode=ro: a read-only connection cannot remove the -wal and -shm files
    # it opens on a WAL database, so it would leave two files behind
    path = _existing(tmp_path)
    with closing(sqlite3.connect(path)) as conn:
        conn.execute('PRAGMA journal_mode = WAL')
        conn.execute('CREATE TABLE t (x INTEGER)')
        conn.commit()
    for door in ('database', 'vector'):
        probed = _probe(tmp_path, door)
        assert probed.answer['ok'] is True, door
        assert sorted(p.name for p in path.parent.iterdir()) == ['org.sqlite'], door


def test_with_a_broker_an_uncached_target_the_account_cannot_tell_of_is_never_provisioned_and_is_not_checked(
    tmp_path,
):
    # The provisioner's /provision creates a database that is not there; an account whose db_exists cannot
    # tell (None, the default) leaves a target no run cached as one passing row saying it was not reached
    made: List[FakeBackend] = []
    backends = _fakes(made, database={'read': {'rows': [{'x': 1}]}})
    account = FakeAccount()
    probed = _probe(tmp_path, 'database', account=account, backends=backends, environ=BROKER, opened=False)
    assert account.exists_calls == [('org-1', 'org', '')]
    assert account.dsn_calls == [] and made == []
    assert _rows(probed.answer) == [(True, NOT_CHECKED)]
    assert probed.answer['ok'] is True and 'could not be told without creating it' in probed.answer['message']
    assert len(account.targets) == 1

    # The pair: once a run opened it (its DSN cached), the probe reaches it from the cache: db_exists is not
    # asked, and the one resolve is the run's open
    account = FakeAccount()
    probed = _probe(tmp_path, 'database', account=account, backends=backends, environ=BROKER)
    assert len(account.dsn_calls) == 1 and account.exists_calls == []
    assert _rows(probed.answer) == [(True, 'reached (postgresql): SELECT 1 answered')]


# ==== With a broker and no DSN cached: db_exists first =============================

#: Each door's fake backends on an active Postgres database, and the rows they answer.
_ACTIVE = {
    'database': (
        {'database': {'read': {'rows': [{'x': 1}]}}},
        [(True, 'reached (postgresql): SELECT 1 answered')],
    ),
    'vector': (
        {
            'vector': {'info': {'exists': False}},
            'database': {'read': {'columns': ['?column?'], 'rows': [{'?column?': 1}], 'affectedRows': 0}},
        },
        [(True, 'reached (postgresql)'), (True, 'pgvector is installed')],
    ),
    'graph': (
        {'graph': {'info': {'engine': 'age', 'version': '1.5.0'}}},
        [(True, 'reached (postgresql)'), (True, 'Apache AGE 1.5.0 is installed')],
    ),
}


@pytest.mark.parametrize('door', ['database', 'vector', 'graph'])
def test_a_cached_dsn_is_probed_without_asking_whether_the_database_exists(tmp_path, door):
    made: List[FakeBackend] = []
    scripts, rows = _ACTIVE[door]
    account = FakeAccount(exists=False)
    probed = _probe(tmp_path, door, account=account, backends=_fakes(made, **scripts), environ=BROKER)
    # The cache is the first look: db_exists, which would have said False, is never asked
    assert account.exists_calls == []
    assert len(account.dsn_calls) == 1
    assert _rows(probed.answer) == rows
    assert all(backend.closed for backend in made)


@pytest.mark.parametrize('door', ['database', 'vector', 'graph'])
def test_an_uncached_database_the_account_says_exists_is_resolved_and_probed(tmp_path, door):
    made: List[FakeBackend] = []
    scripts, rows = _ACTIVE[door]
    account = FakeAccount(exists=True)
    probed = _probe(tmp_path, door, account=account, backends=_fakes(made, **scripts), environ=BROKER, opened=False)
    # Asked first, then resolved (an active database's /provision creates nothing), then reached
    assert account.exists_calls == [('org-1', 'org', '')]
    assert account.dsn_calls == [('org-1', 'org', '')]
    _assert_shape(probed.answer, '@org')
    assert _rows(probed.answer) == rows
    assert probed.answer['ok'] is True
    assert made and all(backend.target.url.startswith('postgresql+psycopg2://') for backend in made)
    assert all(backend.closed for backend in made)
    assert not any(secret in json.dumps(probed.answer) for secret in SECRETS)


@pytest.mark.parametrize('door', ['database', 'vector', 'graph'])
def test_an_uncached_database_the_account_says_is_not_active_is_neither_created_nor_reached(tmp_path, door):
    made: List[FakeBackend] = []
    scripts, _ = _ACTIVE[door]
    account = FakeAccount(exists=False)
    probed = _probe(tmp_path, door, account=account, backends=_fakes(made, **scripts), environ=BROKER, opened=False)
    assert account.exists_calls == [('org-1', 'org', '')]
    # Never resolved (which would create it) and never connected
    assert account.dsn_calls == [] and made == []
    _assert_shape(probed.answer, '@org')
    assert _rows(probed.answer) == [(True, NOT_PROVISIONED)]
    assert probed.answer['ok'] is True
    assert probed.answer['message'] == f"The {door} door's @org database: {NOT_PROVISIONED}"
    assert NOT_PROVISIONED.startswith('not created yet, or retired: ')


@pytest.mark.parametrize('exists', [None, RuntimeError('broker down: https://broker.example s3cret'), 'yes', 1])
def test_an_uncached_database_the_account_cannot_tell_of_is_not_checked_and_never_resolved(tmp_path, exists):
    # None, a raise, and any answer that is not a bool: the probe cannot tell, and says so
    made: List[FakeBackend] = []
    account = FakeAccount(exists=exists)
    probed = _probe(
        tmp_path,
        'database',
        account=account,
        backends=_fakes(made, database={'read': {'rows': [{'x': 1}]}}),
        environ=BROKER,
        opened=False,
    )
    assert account.exists_calls == [('org-1', 'org', '')]
    assert account.dsn_calls == [] and made == []
    assert _rows(probed.answer) == [(True, NOT_CHECKED)]
    assert not any(secret in json.dumps(probed.answer) for secret in ('s3cret', 'broker.example'))


@pytest.mark.parametrize(
    ('scope', 'asked'), [('@team', ('org-1', 'team', 'team-dev')), ('', ('org-1', 'user', 'alice'))]
)
def test_db_exists_is_asked_with_the_same_arguments_resolve_db_dsn_takes(tmp_path, scope, asked):
    made: List[FakeBackend] = []
    account = FakeAccount(exists=True)
    _probe(
        tmp_path,
        'database',
        scope,
        account=account,
        backends=_fakes(made, database={'read': {'rows': [{'x': 1}]}}),
        environ=BROKER,
        opened=False,
    )
    assert account.exists_calls == [asked]
    assert account.dsn_calls == [asked]


@pytest.mark.parametrize('door', ['database', 'vector'])
def test_on_oss_the_account_is_never_asked_and_a_missing_file_is_not_created(tmp_path, door):
    # Without a broker the doors look for the owner's SQLite file themselves: the account's db_exists (None on
    # OSS) and resolve_db_dsn are never called, whether the file is there or not
    account = FakeAccount(exists=False)
    probed = _probe(tmp_path, door, account=account)
    assert account.exists_calls == [] and account.dsn_calls == []
    assert _rows(probed.answer) == [(True, NOT_CREATED)]
    _existing(tmp_path)
    account = FakeAccount(exists=False)
    probed = _probe(tmp_path, door, account=account)
    assert account.exists_calls == [] and account.dsn_calls == []
    assert probed.answer['ok'] is True and probed.answer['results'][0]['message'].startswith('reached (sqlite)')


def test_the_oss_account_cannot_tell_whether_a_broker_database_exists():
    # The open-source account inherits the default: None, so with a broker on OSS the probe says "not checked"
    from ai.account.oss import Account as OssAccount

    assert OssAccount.db_exists is AccountBase.db_exists
    assert asyncio.run(object.__new__(OssAccount).db_exists('org-1', 'team', 't1')) is None


# ==== The decision: one row, in the refusal's own words ===========================


def test_a_refused_scope_is_one_row_and_nothing_is_authorized(tmp_path):
    # A person's id is no scope (C16); a team's id is one (door_scope.WORD_TEAM_ID)
    probed = _probe(tmp_path, 'database', '=user/u-other')
    _assert_shape(probed.answer, '=user/u-other')
    [(ok, message)] = _rows(probed.answer)
    assert ok is False
    assert message.startswith('the database door, =user/u-other: ')
    assert 'names an identity no door reaches by id' in message
    assert probed.account.targets == [] and probed.account.limit_calls == []
    assert not (tmp_path / '.node-db').exists()


def test_a_team_the_person_is_no_member_of_is_one_row(tmp_path):
    probed = _probe(tmp_path, 'vector', '@Research')
    [(ok, message)] = _rows(probed.answer)
    assert ok is False and message.startswith('the vector door, @Research: ')
    assert not (tmp_path / '.node-db').exists()


def test_an_authorization_denial_is_one_row_and_is_audited(tmp_path):
    probed = _probe(tmp_path, 'database', account=FakeAccount(allowed=False, reason='not_a_member'))
    _assert_shape(probed.answer, '@org')
    assert _rows(probed.answer) == [
        (False, 'the database door may not reach the org database of this scope (not_a_member)')
    ]
    assert [audit['reason'] for audit in probed.account.audits] == ['door_denied']
    # Nothing is provisioned or reached for a denied target
    assert not (tmp_path / '.node-db').exists()


class UnauditedAccount(FakeAccount):
    """The fakes' account whose audit store cannot be reached: every entry fails."""

    async def audit(self, user_id, source, reason, request_data=None, response_data=None, org_id=None) -> None:
        raise RuntimeError('audit store unreachable')


class ResolvingResolver(RecordingResolver):
    """The recording resolver, recording every scope it is asked for a target of."""

    def __init__(self, **options: Any) -> None:
        super().__init__(**options)
        self.asked: List[DoorScope] = []

    async def target_for(self, account: Any, scope: DoorScope, *, create: bool = True) -> Target:
        self.asked.append(scope)
        return await super().target_for(account, scope, create=create)


def test_a_named_team_allow_whose_audit_fails_is_refused_before_any_target(tmp_path):
    # An open refuses an allow on another team's data it cannot record; the probe does the same, and reaches
    # nothing. Before: the failed audit was ignored and the probe went on to that team's database
    probed = _probe(tmp_path, 'database', '@Development', account=UnauditedAccount(), resolver=ResolvingResolver)
    _assert_shape(probed.answer, '@Development')
    assert [target['how'] for target in probed.account.targets] == ['named_team']
    assert _rows(probed.answer) == [(False, f'the database door: {AUDIT_UNWRITTEN}')]
    assert probed.resolver.asked == []
    assert not (tmp_path / '.node-db').exists()


def test_unreadable_credential_limits_are_one_row(tmp_path):
    account = FakeAccount(limits=RuntimeError('key lookup failed: rr_live_secret'))
    probed = _probe(tmp_path, 'graph', account=account)
    assert _rows(probed.answer) == [(False, "the graph door: the caller's credential limits could not be read")]
    assert 'rr_live_secret' not in json.dumps(probed.answer)
    assert account.targets == []


class EditionAccount(FakeAccount):
    """The fakes' account with the base Account's own two doors hooks, on an edition's ``capabilities`` tag."""

    _single_tenant = AccountBase._single_tenant

    def __init__(self, capabilities: Tuple[str, ...]) -> None:
        super().__init__()
        self.capabilities = capabilities

    async def credential_limits(self, info: AccountInfo, *, deploy: bool) -> Dict[str, Any]:
        self.limit_calls.append((info.userId, deploy))
        return await AccountBase.credential_limits(self, info, deploy=deploy)

    async def authorize_door_target(self, target: Dict[str, Any]) -> DbDecision:
        self.targets.append(target)
        return await AccountBase.authorize_door_target(self, target)


def test_a_multi_tenant_account_with_no_override_refuses_the_probe(tmp_path):
    # The server fails closed by itself; the probe asks the same hooks an open does.
    # Before: the base hooks allowed the target and the probe reached the person's file
    probed = _probe(tmp_path, 'database', account=EditionAccount(('saas',)))
    assert _rows(probed.answer) == [(False, "the database door: the caller's credential limits could not be read")]
    assert probed.account.targets == []
    assert not (tmp_path / '.node-db').exists()


def test_the_single_tenant_account_probes_as_today(tmp_path):
    # The pair: OSS's own tag allows, with no limits, and the org's file answers SELECT 1
    _existing(tmp_path)
    probed = _probe(tmp_path, 'database', account=EditionAccount(('oss',)))
    assert _rows(probed.answer) == [(True, 'reached (sqlite): SELECT 1 answered')]
    assert [target['limits'] for target in probed.account.targets] == [{}]


def test_the_probe_is_decided_as_the_persons_own_spec_run(tmp_path):
    probed = _probe(tmp_path, 'vector', '@org')
    assert probed.account.limit_calls == [('alice', False)]
    assert probed.account.targets == [
        {
            'org_id': 'org-1',
            'kind': 'org',
            'id': 'org-1',
            'how': 'org',
            'actor_user_id': 'alice',
            'door': 'vector',
            'control_id': PROBE_CONTROL,
            'rung': '@spec',
            'limits': {'kind': 'session'},
            'owner_kind': 'user',
            'owner_id': 'alice',
        }
    ]


def test_a_target_that_cannot_be_had_is_one_row_in_fixed_words(tmp_path):
    # The resolver's own failure (here the store's root) is the server's: the row is fixed words, never its text.
    # The provisioner is never asked by a probe, so its failures cannot reach here
    def broken_root() -> Any:
        raise RuntimeError('store at https://broker.example/store answered HTTP 500')

    probed = _probe(tmp_path, 'database', root=broken_root)
    [(ok, message)] = _rows(probed.answer)
    assert ok is False
    assert message == 'the database door: the database of this scope could not be had; the server log names the cause'
    assert 'broker.example' not in json.dumps(probed.answer)


# ==== Postgres, on scripted backends =============================================


def test_the_vector_door_on_postgres_reads_pgvector_through_the_database_door(tmp_path):
    made: List[FakeBackend] = []
    backends = _fakes(
        made,
        vector={'info': {'exists': False}},
        database={'read': {'columns': ['?column?'], 'rows': [{'?column?': 1}], 'affectedRows': 0}},
    )
    probed = _probe(tmp_path, 'vector', backends=backends, environ=BROKER)
    assert _rows(probed.answer) == [(True, 'reached (postgresql)'), (True, 'pgvector is installed')]
    vector, database = made
    assert vector.calls[0][0] == 'info'
    assert database.calls == [('read', {'sql': PGVECTOR_SQL, 'maxRows': 1, 'timeout': 10.0})]
    assert vector.closed and database.closed


def test_a_postgres_vector_target_without_pgvector_fails_its_extension_row(tmp_path):
    made: List[FakeBackend] = []
    backends = _fakes(made, vector={}, database={'read': {'columns': ['?column?'], 'rows': [], 'affectedRows': 0}})
    probed = _probe(tmp_path, 'vector', backends=backends, environ=BROKER)
    _assert_shape(probed.answer, '@org')
    assert _rows(probed.answer) == [(True, 'reached (postgresql)'), (False, NO_PGVECTOR)]
    assert probed.answer['ok'] is False and probed.answer['message'] == NO_PGVECTOR
    assert all(backend.closed for backend in made)


def test_a_graph_target_without_age_is_reached_and_fails_its_extension_row(tmp_path):
    made: List[FakeBackend] = []
    backends = _fakes(made, graph={'info': DoorRefusal(NO_AGE_EXTENSION)})
    probed = _probe(tmp_path, 'graph', graph='kg', backends=backends, environ=BROKER)
    assert _rows(probed.answer) == [
        (True, 'reached (postgresql)'),
        (False, 'The tenant database does not have the Apache AGE extension installed'),
    ]
    assert NO_AGE == 'The tenant database does not have the Apache AGE extension installed'
    # The graph is not looked for once AGE is missing
    assert [op for op, _ in made[0].calls] == ['info']
    assert made[0].closed


def test_a_graph_not_yet_created_fails_the_graph_row(tmp_path):
    made: List[FakeBackend] = []
    backends = _fakes(made, graph={'info': {'engine': 'age', 'version': '1.5.0'}, 'graphs': {'graphs': ['other']}})
    probed = _probe(tmp_path, 'graph', graph='kg', backends=backends, environ=BROKER)
    _assert_shape(probed.answer, '@org')
    assert _rows(probed.answer) == [
        (True, 'reached (postgresql)'),
        (True, 'Apache AGE 1.5.0 is installed'),
        (False, "AGE graph 'kg' does not exist yet in the tenant database"),
    ]
    assert made[0].closed


def test_a_graph_that_exists_passes_every_row(tmp_path):
    made: List[FakeBackend] = []
    backends = _fakes(made, graph={'info': {'engine': 'age', 'version': '1.5.0'}, 'graphs': {'graphs': ['kg']}})
    probed = _probe(tmp_path, 'graph', graph='kg', backends=backends, environ=BROKER)
    assert probed.answer['ok'] is True
    assert _rows(probed.answer)[-1] == (True, "AGE graph 'kg' exists")


def test_no_graph_named_checks_no_graph(tmp_path):
    made: List[FakeBackend] = []
    backends = _fakes(made, graph={'info': {'engine': 'age', 'version': '1.5.0'}})
    probed = _probe(tmp_path, 'graph', backends=backends, environ=BROKER)
    assert len(probed.answer['results']) == 2 and probed.answer['ok'] is True
    assert [op for op, _ in made[0].calls] == ['info']


# ==== Failures: one row, no driver text, the backend always closed ===============


@pytest.mark.parametrize(
    'door, sentence',
    [('vector', PG_CONNECT_FAILED), ('graph', GRAPH_CONNECT_FAILED)],
)
def test_a_real_unreachable_target_is_one_row_with_no_driver_text(tmp_path, door, sentence):
    pytest.importorskip('psycopg2')
    # A port nothing listens on: the driver's own text would name the host, the port, the role and the database
    account = FakeAccount(dsn='postgresql://t_role:s3cret@127.0.0.1:1/t_org')
    probed = _probe(tmp_path, door, account=account, environ=BROKER)
    assert _rows(probed.answer) == [(False, f'the database could not be reached: {sentence}')]
    text = json.dumps(probed.answer)
    assert '127.0.0.1' not in text and 's3cret' not in text and 't_role' not in text and 't_org' not in text
    # The DSN is dropped, so the next open resolves it again
    assert probed.resolver.forgotten == ['org-1']


def test_the_real_database_door_unreachable_is_one_row_with_no_driver_text(tmp_path):
    pytest.importorskip('psycopg2')
    from ai.egress.doors import database

    account = FakeAccount(dsn='postgresql://t_role:s3cret@127.0.0.1:1/t_org')
    probed = _probe(tmp_path, 'database', account=account, environ=BROKER)
    # The row's reason starts lowercase inside its sentence (probe.py's UNREACHABLE, reason[:1].lower())
    reason = database._CONNECT_FAILED[:1].lower() + database._CONNECT_FAILED[1:]
    assert _rows(probed.answer) == [(False, f'the database could not be reached: {reason}')]
    text = json.dumps(probed.answer)
    assert '127.0.0.1' not in text and 's3cret' not in text and 't_role' not in text
    assert probed.resolver.forgotten == ['org-1']


def test_a_connect_failure_drops_the_dsn_and_closes_the_backend(tmp_path):
    made: List[FakeBackend] = []
    backends = _fakes(made, database={'read': DoorConnectFailure('the fixed connect sentence')})
    probed = _probe(tmp_path, 'database', backends=backends, environ=BROKER)
    assert _rows(probed.answer) == [(False, 'the database could not be reached: the fixed connect sentence')]
    assert probed.resolver.forgotten == ['org-1']
    assert made[0].closed
    for secret in SECRETS:
        assert secret not in json.dumps(probed.answer)


def test_a_database_failure_is_its_check_row_and_drops_no_dsn(tmp_path):
    made: List[FakeBackend] = []
    backends = _fakes(made, database={'read': DoorQueryFailure('query', 'permission denied for schema public')})
    probed = _probe(tmp_path, 'database', backends=backends, environ=BROKER)
    assert _rows(probed.answer) == [(False, 'permission denied for schema public')]
    assert probed.resolver.forgotten == []
    assert made[0].closed


def test_a_server_failure_is_fixed_words_and_the_backends_still_close(tmp_path):
    made: List[FakeBackend] = []
    crash = RuntimeError('could not connect to postgresql://t_role:s3cret@pg-tenant.internal:6432/t_org')
    backends = _fakes(made, vector={}, database={'read': crash})
    probed = _probe(tmp_path, 'vector', backends=backends, environ=BROKER)
    assert _rows(probed.answer) == [(True, 'reached (postgresql)'), (False, SERVER_FAILURE.format(door='vector'))]
    for secret in SECRETS:
        assert secret not in json.dumps(probed.answer)
    assert len(made) == 2 and all(backend.closed for backend in made)


def test_a_backend_that_cannot_be_built_is_the_reach_row(tmp_path):
    def broken(target: Target) -> Any:
        raise RuntimeError('postgresql://t_role:s3cret@pg-tenant.internal:6432/t_org')

    probed = _probe(tmp_path, 'database', backends={'database': broken}, environ=BROKER)
    assert _rows(probed.answer) == [(False, SERVER_FAILURE.format(door='database'))]
    for secret in SECRETS:
        assert secret not in json.dumps(probed.answer)


# ==== Where it runs, and when there is nothing to run ============================


def test_the_checks_run_on_the_doors_worker_pool(tmp_path):
    _existing(tmp_path)
    made: List[FakeBackend] = []
    probed = _probe(tmp_path, 'database', backends=_fakes(made, database={'read': {'rows': [{'x': 1}]}}))
    assert probed.answer['ok'] is True
    assert made[0].thread.startswith('rr-doors-work')


def test_a_stopped_pool_runs_the_checks_on_a_thread_of_their_own(tmp_path):
    _existing(tmp_path)
    made: List[FakeBackend] = []
    backends = _fakes(made, database={'read': {'rows': [{'x': 1}]}})
    probed = _probe(tmp_path, 'database', backends=backends, stop_pool=True)
    assert probed.answer['ok'] is True
    assert made[0].thread == 'rr-doors-probe' and made[0].closed


class BlockingBackend(FakeBackend):
    """A database backend whose reach (``read``) waits on a gate, each one recorded as it starts."""

    def __init__(self, target: Target, made: List[FakeBackend], gate: threading.Event) -> None:
        super().__init__('database', target, {'read': {'rows': [{'x': 1}]}}, made)
        self.gate = gate
        self.reading = threading.Event()

    def call(self, op: str, args: Dict[str, Any], data: Optional[bytes]) -> Tuple[Dict[str, Any], Optional[bytes]]:
        self.reading.set()
        self.gate.wait(10)
        return super().call(op, args, data)


def _probes(
    tmp_path: Any,
    count: int,
    check: Any,
    *,
    people: Optional[List[AccountInfo]] = None,
    account: Optional[FakeAccount] = None,
    **options: Any,
) -> List[Dict[str, Any]]:
    """
    Run ``count`` probes at once through one listener, its backends held at the gate until ``check`` has looked.

    Each probe is a person of its own unless ``people`` names them (one person runs at most MAX_USER_PROBES at
    once), on the org's file, made first as a run makes it. ``check(service, made, probes)`` is awaited while the
    probes wait; then the gate opens and every answer is returned.
    """
    _existing(tmp_path)
    people = people or [_person(f'person-{n}') for n in range(count)]
    made: List[FakeBackend] = []
    gate = threading.Event()
    service = DoorsService(
        identity=None,
        engine_of=lambda engine_id: None,
        account=account or FakeAccount(),
        resolver=RecordingResolver(environ={}, root=lambda: tmp_path),
        backends={'database': lambda target: BlockingBackend(target, made, gate)},
        **options,
    )

    async def run() -> List[Dict[str, Any]]:
        install(service, asyncio.get_running_loop())
        try:
            probes = [asyncio.ensure_future(probe(person, 'database', '@org')) for person in people]
            try:
                await check(service, made, probes)
            finally:
                gate.set()
            return list(await asyncio.gather(*probes))
        finally:
            install(None)

    try:
        return asyncio.run(run())
    finally:
        service._workers.shutdown(wait=True)
        service._closers.shutdown(wait=True)


async def _until(condition: Any, seconds: float = 5.0) -> None:
    for _ in range(int(seconds / 0.01)):
        if condition():
            return
        await asyncio.sleep(0.01)
    raise AssertionError('the condition never held')


def test_a_probe_takes_its_turn_and_counts_as_a_running_operation(tmp_path):
    # Failing first: the checks were submitted to the doors' workers outside the operation line, so a running
    # probe was not counted and the line's free-worker count read low
    async def check(service: DoorsService, made: List[FakeBackend], probes: Any) -> None:
        await _until(lambda: made and made[0].reading.is_set())
        assert service.running() == 1 and service.running(PROBE_LANE) == 1

    [answer] = _probes(tmp_path, 1, check, workers=4)
    assert answer['ok'] is True


def test_a_burst_of_probes_runs_at_most_its_share_of_the_workers(tmp_path):
    # Failing first: every probe took a worker of its own, so a burst took the pool from the engines. All probes
    # together are one share, MAX_PROBE_OPERATIONS; the rest wait their turn
    async def check(service: DoorsService, made: List[FakeBackend], probes: Any) -> None:
        await _until(lambda: len(made) == 2 and all(b.reading.is_set() for b in made))
        await _until(lambda: len(service._waiting) == 3)
        await asyncio.sleep(0.1)
        assert len(made) == 2 and service.running(PROBE_LANE) == 2 and len(service._waiting) == 3
        # The pool's other workers stay free for the engines
        assert service._may_start('e1')

    answers = _probes(tmp_path, 5, check, workers=8, max_probe_operations=2)
    assert [answer['ok'] for answer in answers] == [True] * 5


def test_the_probes_share_is_max_probe_operations_by_default(tmp_path):
    service = DoorsService(identity=None, engine_of=lambda engine_id: None)
    try:
        assert service._max_probes == MAX_PROBE_OPERATIONS
    finally:
        service._workers.shutdown(wait=True)
        service._closers.shutdown(wait=True)


def test_a_probe_that_waits_out_its_turn_never_runs_and_says_so(tmp_path, monkeypatch):
    # Past PROBE_WAIT_SECONDS without its turn it is one failing row naming the wait,
    # and its backend is never built
    monkeypatch.setattr(probe_module, 'PROBE_WAIT_SECONDS', 0.2)

    made_before: List[int] = []

    async def check(service: DoorsService, made: List[FakeBackend], probes: Any) -> None:
        await _until(lambda: made and made[0].reading.is_set())
        await asyncio.sleep(0.5)
        made_before.append(len(made))

    answers = _probes(tmp_path, 2, check, workers=4, max_probe_operations=1)
    assert sorted(answer['ok'] for answer in answers) == [False, True]
    [waited] = [answer for answer in answers if not answer['ok']]
    [(ok, message)] = _rows(waited)
    assert message == NO_TURN.format(seconds=0.2, limit=1)
    assert 'MAX_PROBE_OPERATIONS' in message
    # Only the probe whose turn came built a backend
    assert made_before == [1]


# ==== The bound per person =======================================================


def test_a_persons_probe_past_max_user_probes_in_flight_is_refused_at_once_and_decides_nothing(tmp_path):
    # Failing first: every probe ran the decision, its credential limits, the account's hook and the target,
    # however many one person sent at once
    account = FakeAccount()
    seen: Dict[str, Any] = {}

    async def check(service: DoorsService, made: List[FakeBackend], probes: Any) -> None:
        # Alice's first and bob's are in flight, held at the gate (bob's is not alice's: it runs, the pair);
        # alice's second was answered while they still wait: it never queued
        await _until(lambda: len(made) == 2 and all(b.reading.is_set() for b in made))
        assert probes[1].done() and not any(p.done() for i, p in enumerate(probes) if i != 1)
        seen['second'] = probes[1].result()
        seen['decided'] = len(account.targets)

    assert MAX_USER_PROBES == 1
    bob = _person('bob')
    # The server's default share of probes, so one person's bound is tested against it
    answers = _probes(
        tmp_path, 3, check, people=[ALICE, ALICE, bob], account=account, workers=8, max_probe_operations=2
    )
    [(ok, message)] = _rows(seen['second'])
    assert ok is False and message.startswith('too many connection tests at once; try again in a moment')
    assert message == TOO_MANY_PROBES.format(running=1, per_minute=MAX_USER_PROBES_PER_MINUTE)
    assert 'MAX_USER_PROBES' in message
    # The refused probe asked the account nothing
    assert seen['decided'] == 2
    assert [answer['ok'] for answer in answers] == [True, False, True]


def test_one_person_never_holds_the_whole_probe_share():
    # Failing first: MAX_USER_PROBES was 2, the whole server-wide MAX_PROBE_OPERATIONS, so one person's two
    # probes held every probe turn and everyone else's waited behind them
    assert MAX_USER_PROBES == max(1, MAX_PROBE_OPERATIONS // 2)
    assert MAX_USER_PROBES < MAX_PROBE_OPERATIONS


def test_a_persons_probes_past_max_user_probes_per_minute_are_refused_until_the_window_passes(tmp_path, monkeypatch):
    # One person starts at most MAX_USER_PROBES_PER_MINUTE a minute; refused ones are not counted
    class Clock:
        now = 100.0

        def __call__(self) -> float:
            return self.now

    clock = Clock()
    monkeypatch.setattr(probe_module, '_gate', _ProbeGate(clock=clock))
    account = FakeAccount()
    resolver = RecordingResolver(environ={}, root=lambda: tmp_path)
    service = DoorsService(identity=None, engine_of=lambda engine_id: None, account=account, resolver=resolver)

    async def run() -> List[Dict[str, Any]]:
        install(service, asyncio.get_running_loop())
        try:
            answers = [await probe(ALICE, 'database', '@org') for _ in range(MAX_USER_PROBES_PER_MINUTE + 2)]
            # Another person is not held by alice's count (the pair)
            answers.append(await probe(_person('bob'), 'database', '@org'))
            # Once the window passed, alice is served again
            clock.now += PROBE_WINDOW
            answers.append(await probe(ALICE, 'database', '@org'))
            return answers
        finally:
            install(None)

    try:
        answers = asyncio.run(run())
    finally:
        service._workers.shutdown(wait=True)
        service._committers.shutdown(wait=True)
        service._closers.shutdown(wait=True)
    assert MAX_USER_PROBES_PER_MINUTE == 10 and PROBE_WINDOW == 60.0
    oks = [answer['ok'] for answer in answers]
    assert oks == [True] * 10 + [False, False] + [True, True]
    assert answers[10]['results'][0]['message'].startswith('too many connection tests at once')
    # Only the probes within the bound were decided: ten of alice's, bob's, and alice's after the window
    assert len(account.targets) == 12
    # And none created anything
    assert not (tmp_path / '.node-db').exists()


def test_the_gate_counts_a_probe_out_when_it_ends_and_keeps_its_records_bounded():
    gate = _ProbeGate(running=1, per_minute=100)
    assert gate.enter('alice') and not gate.enter('alice')
    gate.leave('alice')
    assert gate.enter('alice')
    gate.leave('alice')
    assert gate._in_flight == {}


def test_no_doors_service_is_not_available():
    async def run() -> Dict[str, Any]:
        install(None)
        return await probe(ALICE, 'database', '@org')

    assert asyncio.run(run()) == {'ok': False, 'available': False, 'message': NO_SERVICE, 'results': []}


def test_an_unknown_door_is_one_row_and_never_raises(tmp_path):
    probed = _probe(tmp_path, 'files')
    assert _rows(probed.answer) == [(False, 'door is one of database, vector, graph')]
    assert probed.account.targets == []


def test_no_person_is_one_row(tmp_path):
    probed = _probe(tmp_path, 'database', info=None)
    [(ok, message)] = _rows(probed.answer)
    assert ok is False and 'signed-in person' in message
    assert probed.account.targets == []


def test_a_team_id_is_labelled_as_the_server_writes_it_back():
    # =team/<tid> is a scope word, its kind in any case, written back lowercase, the id exactly
    from ai.egress.doors.probe import _display_word

    assert _display_word('=Team/t-Dev') == '=team/t-Dev'
    # the pair: a team by name keeps its @ label, and a person's id (no scope) is shown as written
    assert _display_word('@Development') == '@Development'
    assert _display_word('=user/u1') == '=user/u1'


# ==== What a failed check holds =================================================


class _HoldingBackend:
    """
    A backend whose first operation fails while its frame holds a large value and the failure itself.

    The frame keeping its own failure is the cycle a real door's failure forms (its future, held by a frame of its
    own traceback): freed only when the cycle collector runs, unless the probe lets the frames go.
    """

    def __init__(self, target: Target, size: int) -> None:
        self.target, self.dialect, self.size = target, target.dialect, size

    @property
    def in_transaction(self) -> bool:
        return False

    def call(self, op: str, args: Dict[str, Any], data: Optional[bytes]) -> Tuple[Dict[str, Any], Optional[bytes]]:
        held = bytearray(self.size)
        failure = DoorQueryFailure('query', f'failed holding {len(held)} bytes')
        kept = [failure]
        raise kept[0]

    def close(self) -> None:
        pass


@pytest.mark.parametrize('door', ['database', 'vector', 'graph'])
def test_a_failed_check_keeps_nothing_its_frames_held_with_the_cycle_collector_off(door):
    """
    On the probe's own path: a failed check keeps nothing its frames held.

    The probe calls a backend past the listener, so it lets a failure's frames
    go itself (forget_frames), as the listener's answer does.
    """
    import gc
    import tracemalloc

    from ai.egress.doors.probe import run_checks

    held = 32 * 1024 * 1024
    target = Target(
        key='probe:org-1', kind='org', owner_id='org-1', org_id='org-1', dialect='postgresql', url='postgresql://x/y'
    )

    def factory(_door):
        return lambda built_target: _HoldingBackend(built_target, held)

    run_checks(door, target, '@org', None, factory)
    enabled = gc.isenabled()
    gc.collect()
    gc.disable()
    tracemalloc.start()
    try:
        before, _ = tracemalloc.get_traced_memory()
        for _ in range(3):
            rows, _ = run_checks(door, target, '@org', None, factory)
            assert rows and rows[-1]['ok'] is False, rows
        after, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
        if enabled:
            gc.enable()
    assert peak - before >= held
    assert after - before < 4 * 1024 * 1024, f'{(after - before) / 2**20:.1f} MiB still held after 3 probes'
