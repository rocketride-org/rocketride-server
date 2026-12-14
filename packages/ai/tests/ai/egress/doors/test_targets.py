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
Unit tests for ai.egress.doors.targets: which physical database a resolved scope reaches (R7 §7.3, §7.7).

The OSS files land in a temporary directory; the provisioner is a fake
account whose ``resolve_db_dsn`` records its calls.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any, List, Tuple

import pytest

from ai.common.server_env import check_server_environment
from ai.egress.doors.backend import DoorRefusal
from ai.egress.doors.targets import (
    DSN_TTL,
    STORE_ROOT_QUERY_REFUSAL,
    TargetNotCreated,
    TargetResolver,
    TargetRetired,
    broker_configured,
    provisioner_key,
    store_root,
    to_sqlalchemy_url,
)
from ai.modules.task.door_scope import DoorScope

BROKER = {'RR_DB_BROKER_URL': 'https://broker.example/provision', 'RR_DB_BROKER_TOKEN': 'broker-token'}


#: What an older provisioner answers the look-only call: it has no such route
NO_LOOKUP_ROUTE = RuntimeError('DB broker rejected provision for this account (HTTP 404)')


class FakeProvisioner:
    """The account's ``resolve_db_dsn``: a DSN per call, or a raise; and its ``lookup_db_dsn``: ``lookup``."""

    def __init__(self, error: Exception = None, lookup: Any = NO_LOOKUP_ROUTE) -> None:
        self.calls: List[Tuple[str, str, str]] = []
        self.error = error
        self.lookup = lookup
        self.lookups: List[Tuple[str, str, str]] = []

    async def lookup_db_dsn(self, client_id: str, scope: str = 'org', owner_id: str = '') -> Any:
        self.lookups.append((client_id, scope, owner_id))
        if isinstance(self.lookup, Exception):
            raise self.lookup
        return self.lookup

    async def resolve_db_dsn(self, client_id: str, scope: str = 'org', owner_id: str = '') -> str:
        self.calls.append((client_id, scope, owner_id))
        if self.error is not None:
            raise self.error
        return f'postgresql://role:pw{len(self.calls)}@pooler:5432/t_{scope}?sslmode=require'


class Clock:
    def __init__(self) -> None:
        self.now = 50.0

    def __call__(self) -> float:
        return self.now


def _resolve(resolver: TargetResolver, account: Any, owner: str, org: str = 'org-1'):
    return asyncio.run(resolver.target_for(account, DoorScope(org, owner)))


# ==== to_sqlalchemy_url ==========================================================


@pytest.mark.parametrize(
    'dsn, url',
    [
        ('postgresql://u:p@h/db', 'postgresql+psycopg2://u:p@h/db'),
        ('postgres://u:p@h/db', 'postgresql+psycopg2://u:p@h/db'),
        ('postgresql+psycopg2://u:p@h/db', 'postgresql+psycopg2://u:p@h/db'),
        ('host=h dbname=db', 'host=h dbname=db'),
    ],
)
def test_to_sqlalchemy_url_names_the_driver(dsn, url):
    assert to_sqlalchemy_url(dsn) == url


# ==== OSS: one SQLite file per owner =============================================


def test_oss_files_are_one_per_owner_and_kind_under_the_store_root(tmp_path):
    resolver = TargetResolver(environ={}, root=lambda: tmp_path)
    user = _resolve(resolver, None, '=user/local', org='local')
    team = _resolve(resolver, None, '=team/local', org='local')
    org = _resolve(resolver, None, '=org/local', org='local')
    folder = tmp_path / '.node-db' / 'local'
    # The kind is in every name: three files though every id is 'local'
    assert [Path(t.key) for t in (user, team, org)] == [
        folder / 'user-local.sqlite',
        folder / 'team-local.sqlite',
        folder / 'org.sqlite',
    ]
    assert len({t.key for t in (user, team, org)}) == 3
    assert folder.is_dir()
    assert user.dialect == 'sqlite' and user.url == 'sqlite:///' + (folder / 'user-local.sqlite').as_posix()
    assert (user.kind, user.owner_id, user.org_id) == ('user', 'local', 'local')


def test_oss_users_of_two_orgs_never_share_a_file(tmp_path):
    resolver = TargetResolver(environ={}, root=lambda: tmp_path)
    a = _resolve(resolver, None, '=user/u1', org='org-a')
    b = _resolve(resolver, None, '=user/u1', org='org-b')
    assert a.key != b.key


@pytest.mark.parametrize('owner, org', [('=user/u1', ''), ('=user/..', 'org-1'), ('=team/t1', '..')])
def test_a_scope_with_no_org_or_an_id_that_cannot_name_a_file_is_refused(tmp_path, owner, org):
    resolver = TargetResolver(environ={}, root=lambda: tmp_path)
    with pytest.raises(DoorRefusal):
        _resolve(resolver, None, owner, org=org)
    assert not (tmp_path / '.node-db').exists() or not any((tmp_path / '.node-db').rglob('*.sqlite'))


@pytest.mark.parametrize('url', ['s3://bucket/store', 'azureblob://account/container', 'azure://account/c'])
def test_a_bucket_store_with_no_broker_is_refused_with_its_sentence(monkeypatch, url):
    from ai.account.store import Store

    monkeypatch.setattr(
        Store, 'instance', classmethod(lambda cls: SimpleNamespace(raw_store=lambda: SimpleNamespace(_url=url)))
    )
    with pytest.raises(DoorRefusal) as refused:
        store_root()
    assert 'not a local disk' in str(refused.value) and 'RR_DB_BROKER_URL' in str(refused.value)

    resolver = TargetResolver(environ={})
    with pytest.raises(DoorRefusal):
        _resolve(resolver, None, '=org/org-1')


def test_the_store_root_is_the_filesystem_stores_own(monkeypatch, tmp_path):
    from ai.account.store import Store

    backend = SimpleNamespace(_url=f'filesystem://{tmp_path.as_posix()}', _root_path=tmp_path)
    monkeypatch.setattr(Store, 'instance', classmethod(lambda cls: SimpleNamespace(raw_store=lambda: backend)))
    assert store_root() == tmp_path


@pytest.mark.parametrize('resolved', [True, False], ids=['root path', 'url only'])
def test_a_store_root_holding_a_question_mark_is_refused_naming_rr_store_url(monkeypatch, tmp_path, resolved):
    # Failing first: the root was answered as it is, and every owner's sqlite:///<root>/... URL read what follows the
    # '?' as its query: every scope's file was one file, and one scope's DELETE reached another's rows
    from ai.account.store import Store

    root = tmp_path / 'a?b'
    backend = SimpleNamespace(_url=f'filesystem://{root.as_posix()}', _root_path=root if resolved else None)
    monkeypatch.setattr(Store, 'instance', classmethod(lambda cls: SimpleNamespace(raw_store=lambda: backend)))
    with pytest.raises(DoorRefusal) as refused:
        store_root()
    assert str(refused.value) == STORE_ROOT_QUERY_REFUSAL and 'RR_STORE_URL' in str(refused.value)
    # The operator's path is not in the words a node is answered with
    assert 'a?b' not in str(refused.value) and tmp_path.name not in str(refused.value)

    resolver = TargetResolver(environ={})
    with pytest.raises(DoorRefusal):
        _resolve(resolver, None, '=org/org-1')


def test_two_scopes_under_a_plain_root_are_two_sqlite_databases(tmp_path):
    # The mutation pair, read the way the engine reads each target's URL: the database is the scope's own file
    from sqlalchemy.engine import make_url

    resolver = TargetResolver(environ={}, root=lambda: tmp_path)
    user = _resolve(resolver, None, '=user/u1', org='org-1')
    team = _resolve(resolver, None, '=team/t1', org='org-1')
    assert make_url(user.url).database != make_url(team.url).database
    assert Path(make_url(user.url).database) == Path(user.key)


# ==== create=False: the probe's resolver creates nothing ==========================


def test_without_create_a_missing_oss_file_is_not_created_and_no_folder_is_made(tmp_path):
    resolver = TargetResolver(environ={}, root=lambda: tmp_path)
    with pytest.raises(TargetNotCreated) as missing:
        asyncio.run(resolver.target_for(None, DoorScope('org-1', '=team/t1'), create=False))
    assert missing.value.known is True
    assert missing.value.target.key == str(tmp_path / '.node-db' / 'org-1' / 'team-t1.sqlite')
    assert missing.value.target.dialect == 'sqlite'
    assert list(tmp_path.iterdir()) == []
    # The pair: with create (a door's open) the folder is made; a file already there is answered without create
    _resolve(resolver, None, '=team/t1')
    assert (tmp_path / '.node-db' / 'org-1').is_dir()
    (tmp_path / '.node-db' / 'org-1' / 'team-t1.sqlite').touch()
    target = asyncio.run(resolver.target_for(None, DoorScope('org-1', '=team/t1'), create=False))
    assert target.key == str(tmp_path / '.node-db' / 'org-1' / 'team-t1.sqlite')


def test_without_create_a_broker_target_is_answered_from_the_cache_only(tmp_path):
    account = FakeProvisioner()
    clock = Clock()
    resolver = TargetResolver(environ=BROKER, clock=clock, root=lambda: tmp_path)
    scope = DoorScope('org-1', '=org/org-1')
    # Not cached, and the provisioner has no look-only call: its create call is never made, and whether the
    # database exists is not known
    with pytest.raises(TargetNotCreated) as missing:
        asyncio.run(resolver.target_for(account, scope, create=False))
    assert missing.value.known is False and missing.value.target.url == '' and missing.value.target.key == 'org-1'
    assert account.calls == []
    # The pair: once an open cached its DSN, it is answered from the cache, still with no call
    opened = _resolve(resolver, account, '=org/org-1')
    assert asyncio.run(resolver.target_for(account, scope, create=False)).url == opened.url
    assert len(account.calls) == 1
    # Past its time in the cache, it is not known again
    clock.now += DSN_TTL + 1
    with pytest.raises(TargetNotCreated):
        asyncio.run(resolver.target_for(account, scope, create=False))
    assert len(account.calls) == 1


def _looked_up(lookup: Any, tmp_path: Any) -> Tuple[Any, FakeProvisioner]:
    """An uncached broker target asked for with ``create=False``: what came back, and the account."""
    account = FakeProvisioner(lookup=lookup)
    resolver = TargetResolver(environ=BROKER, clock=Clock(), root=lambda: tmp_path)
    try:
        target = asyncio.run(resolver.target_for(account, DoorScope('org-1', '=team/t1'), create=False))
    except TargetNotCreated as missing:
        return ('not created', missing.known), account
    except DoorRefusal as refused:
        return ('refused', type(refused).__name__), account
    return ('target', target.url, target.dialect), account


def test_without_create_an_uncached_broker_target_that_exists_is_looked_up_and_answered(tmp_path):
    dsn = 'postgresql://role:pw@pooler:5432/t_team?sslmode=require'
    outcome, account = _looked_up(dsn, tmp_path)
    assert outcome == ('target', to_sqlalchemy_url(dsn), 'postgresql')
    # The look-only call, with /provision's body; the call that creates is never made
    assert account.lookups == [('org-1', 'team', 't1')] and account.calls == []


def test_without_create_an_uncached_broker_target_the_provisioner_does_not_have_is_known_not_created(tmp_path):
    outcome, account = _looked_up(None, tmp_path)
    assert outcome == ('not created', True)
    assert account.calls == []


@pytest.mark.parametrize(
    'failure',
    [NO_LOOKUP_ROUTE, RuntimeError('DB broker unreachable: timed out'), NotImplementedError('no /provision URL')],
)
def test_without_create_a_provisioner_that_cannot_say_leaves_it_not_known(tmp_path, failure):
    # An older provisioner, an unreachable one, or a broker URL with no sibling route: not checked, as before
    outcome, account = _looked_up(failure, tmp_path)
    assert outcome == ('not created', False)
    assert account.calls == []


def test_without_create_a_retired_broker_target_is_refused_as_an_open_refuses_it(tmp_path):
    retired = RuntimeError('this RocketRide cloud database has been retired and cannot be used (HTTP 409: retained)')
    outcome, account = _looked_up(retired, tmp_path)
    assert outcome == ('refused', 'TargetRetired')
    assert account.calls == []


# ==== With a broker ==============================================================


def test_broker_targets_carry_the_provisioners_keys(tmp_path):
    account = FakeProvisioner()
    resolver = TargetResolver(environ=BROKER, root=lambda: tmp_path)
    user = _resolve(resolver, account, '=user/u1')
    team = _resolve(resolver, account, '=team/t1')
    org = _resolve(resolver, account, '=org/org-1')
    assert [t.key for t in (user, team, org)] == ['user:org-1:u1', 'team:t1', 'org-1']
    assert account.calls == [('org-1', 'user', 'u1'), ('org-1', 'team', 't1'), ('org-1', 'org', '')]
    assert user.dialect == 'postgresql' and user.url.startswith('postgresql+psycopg2://')
    # Nothing was written on disk
    assert not (tmp_path / '.node-db').exists()


def test_a_dsn_is_kept_five_minutes_per_target_then_asked_again(tmp_path):
    account = FakeProvisioner()
    clock = Clock()
    resolver = TargetResolver(environ=BROKER, clock=clock)
    first = _resolve(resolver, account, '=team/t1')
    clock.now += DSN_TTL - 1
    assert _resolve(resolver, account, '=team/t1').url == first.url
    assert len(account.calls) == 1
    clock.now += 2
    assert _resolve(resolver, account, '=team/t1').url != first.url
    assert len(account.calls) == 2


def test_forget_drops_a_targets_dsn(tmp_path):
    account = FakeProvisioner()
    resolver = TargetResolver(environ=BROKER, clock=Clock())
    target = _resolve(resolver, account, '=user/u1')
    resolver.forget(target.key)
    _resolve(resolver, account, '=user/u1')
    assert len(account.calls) == 2


def test_a_retired_target_is_refused_and_its_dsn_dropped():
    clock = Clock()
    resolver = TargetResolver(environ=BROKER, clock=clock)
    _resolve(resolver, FakeProvisioner(), '=team/t1')
    # The cache expired, and the provisioner now answers 409
    clock.now += DSN_TTL + 1
    retired = FakeProvisioner(
        RuntimeError('this RocketRide cloud database has been retired and cannot be used (HTTP 409: dropping)')
    )
    with pytest.raises(DoorRefusal) as refused:
        _resolve(resolver, retired, '=team/t1')
    assert 'retired' in str(refused.value) and 'team database' in str(refused.value)
    with pytest.raises(DoorRefusal):
        _resolve(resolver, retired, '=team/t1')
    assert len(retired.calls) == 2


class _HeldProvisioner(FakeProvisioner):
    """A provisioner whose answer is held after it is made, until the test lets it through."""

    def __init__(self) -> None:
        super().__init__()
        self.answered = asyncio.Event()
        self.release = asyncio.Event()

    async def resolve_db_dsn(self, client_id: str, scope: str = 'org', owner_id: str = '') -> str:
        dsn = await super().resolve_db_dsn(client_id, scope, owner_id)
        self.answered.set()
        await self.release.wait()
        return dsn


def test_a_409_also_refuses_an_earlier_answer_for_the_same_target_still_in_flight():
    # Failing first: two opens of one target; the first got its DSN and waited to cache it, the second met the
    # provisioner's 409. The 409 dropped only the cached DSN, so the first answer then cached the retired one for
    # DSN_TTL, and later opens reached the retired database without asking
    async def run():
        resolver = TargetResolver(environ=BROKER, clock=Clock())
        held = _HeldProvisioner()
        retired = FakeProvisioner(RuntimeError('retired (HTTP 409: dropping)'))
        first = asyncio.ensure_future(resolver.target_for(held, DoorScope('org-1', '=team/t1')))
        await held.answered.wait()
        with pytest.raises(TargetRetired):
            await resolver.target_for(retired, DoorScope('org-1', '=team/t1'))
        held.release.set()
        with pytest.raises(TargetRetired):
            await first
        return resolver

    resolver = asyncio.run(run())
    assert 'team:t1' not in resolver._dsns and resolver._retired == {}


def test_a_retirement_while_the_provisioner_answers_is_neither_cached_nor_used():
    # Failing first: an answer the provisioner gave before the account retired the target, but not yet cached when
    # the retirement came, was cached for DSN_TTL, so opens reached the retired database until it expired
    async def run(retire: bool):
        resolver = TargetResolver(environ=BROKER, clock=Clock())
        held = _HeldProvisioner()
        opening = asyncio.ensure_future(resolver.target_for(held, DoorScope('org-1', '=team/t1')))
        await held.answered.wait()
        if retire:
            resolver.retire('team:t1')
        held.release.set()
        try:
            target = await opening
        except TargetRetired as refused:
            return None, refused, resolver
        return target, None, resolver

    target, refused, resolver = asyncio.run(run(True))
    assert target is None and refused.key == 'team:t1' and 'retired' in str(refused)
    assert 'team:t1' not in resolver._dsns
    # The record of it lasts only while answers are in flight
    assert resolver._retired == {} and resolver._asking == 0
    # The mutation pair: the same answer with no retirement is cached and used
    target, refused, resolver = asyncio.run(run(False))
    assert refused is None and target.key == 'team:t1' and 'team:t1' in resolver._dsns
    # A retirement with nothing in flight drops the DSN and records nothing
    resolver.retire('team:t1')
    assert 'team:t1' not in resolver._dsns and resolver._retired == {}


def test_another_provisioner_failure_is_raised_as_the_servers_own():
    resolver = TargetResolver(environ=BROKER, clock=Clock())
    with pytest.raises(RuntimeError):
        _resolve(resolver, FakeProvisioner(RuntimeError('DB broker unreachable: timed out')), '=org/org-1')


# ==== The provisioner's key ======================================================


@pytest.mark.parametrize(
    'kind, org, owner, key',
    [
        pytest.param('user', 'org-1', 'u1', 'user:org-1:u1', id='user'),
        pytest.param('team', 'org-1', 't1', 'team:t1', id='team'),
        pytest.param('team', '', 't1', 'team:t1', id='team-without-its-org'),
        pytest.param('org', 'org-1', '', 'org-1', id='org'),
        pytest.param('org', 'org-1', 'not-read', 'org-1', id='org-owner-not-read'),
    ],
)
def test_the_provisioner_key_of_each_kind(kind, org, owner, key):
    assert provisioner_key(kind, org, owner) == key


@pytest.mark.parametrize(
    'kind, org, owner',
    [
        pytest.param('user', '', 'u1', id='user-without-its-org'),
        pytest.param('user', 'org-1', '', id='user-without-its-id'),
        pytest.param('team', 'org-1', '', id='team-without-its-id'),
        pytest.param('org', '', 'x', id='org-without-its-id'),
        pytest.param('group', 'org-1', 'g1', id='unknown-kind'),
        pytest.param('', 'org-1', 'u1', id='no-kind'),
    ],
)
def test_the_provisioner_key_refuses_an_unknown_kind_or_a_missing_id(kind, org, owner):
    with pytest.raises(ValueError):
        provisioner_key(kind, org, owner)


@pytest.mark.parametrize(
    'owner, kind, owner_id',
    [
        pytest.param('=user/u1', 'user', 'u1', id='user'),
        pytest.param('=team/t1', 'team', 't1', id='team'),
        pytest.param('=org/org-1', 'org', '', id='org'),
    ],
)
def test_a_broker_target_is_named_by_the_one_key_rule_a_retirement_uses(tmp_path, owner, kind, owner_id):
    # The key an open caches its DSN under, and the key the account's retirement ends the handles of, are one
    resolver = TargetResolver(environ=BROKER, root=lambda: tmp_path)
    target = _resolve(resolver, FakeProvisioner(), owner)
    assert target.kind == kind
    assert target.key == provisioner_key(kind, 'org-1', owner_id)


@pytest.mark.parametrize(
    'environ, configured',
    [
        ({}, False),
        (BROKER, True),
        ({'RR_DB_BROKER_URL': ' ', 'RR_DB_BROKER_TOKEN': ''}, False),
    ],
)
def test_the_broker_is_configured_by_both_rr_settings(environ, configured):
    assert broker_configured(environ) is configured


@pytest.mark.parametrize(
    'environ, missing',
    [
        ({'RR_DB_BROKER_URL': 'https://b'}, 'RR_DB_BROKER_TOKEN'),
        ({'RR_DB_BROKER_TOKEN': 't'}, 'RR_DB_BROKER_URL'),
    ],
)
def test_a_half_configured_broker_is_refused_naming_what_is_missing(environ, missing):
    with pytest.raises(DoorRefusal) as refused:
        broker_configured(environ)
    assert missing in str(refused.value)


def test_the_retired_broker_names_are_not_read():
    environ = {'ROCKETRIDE_DB_BROKER_URL': 'https://b', 'ROCKETRIDE_DB_BROKER_TOKEN': 't'}
    assert broker_configured(environ) is False


# ==== C27: the server refuses the retired names ==================================


@pytest.mark.parametrize(
    'old, new', [('ROCKETRIDE_DB_BROKER_URL', 'RR_DB_BROKER_URL'), ('ROCKETRIDE_DB_BROKER_TOKEN', 'RR_DB_BROKER_TOKEN')]
)
def test_the_server_refuses_to_start_with_a_retired_broker_name(old, new):
    with pytest.raises(EnvironmentError) as refused:
        check_server_environment({old: 'set'})
    assert old in str(refused.value) and new in str(refused.value)
    check_server_environment({new: 'set'})
