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
Tests for the doors listener's share of 327: parked pages in the byte pool, and the commit's own watchdog.

Parked pages reserve their bytes in the pool while kept (read, dropped,
expired or closed: given back). A database commit is watched under the
commit's own bound, ``database.COMMIT_TIMEOUT`` plus the grace (Egres round
12, F2: PostgreSQL turns statement_timeout off before it commits, so a
deferred trigger at COMMIT is bounded by nothing else). The stand-in
service is ``test_service.Rig``'s; one live case runs a deferred trigger
on ``RR_TEST_PG_DSN``.
"""

from __future__ import annotations

import asyncio
import dataclasses
import os
import secrets
import time
import warnings
from typing import Any

import pytest

from ai.egress.doors import database as database_module
from ai.egress.doors import service as service_module
from ai.egress.doors.charge import release_reply
from ai.egress.doors.memory import DoorMemory
from ai.egress.doors.service import (
    LANE_COMMIT,
    PAGE_TTL,
    DoorsService,
    _run_seconds,
    parked_memory_refusal,
)
from ai.egress.identity import EngineRef

from .test_service import (
    ALICE,
    FakeAccount,
    FakeEngine,
    FakeIdentity,
    RecordingResolver,
    Rig,
    _control,
    _error,
)

# ==== Parked pages in the byte pool ==============================================


def _execute(rig: Rig, handle: str, **args: Any):
    return rig.ask('e1', 'gw.db.execute', {'correlationId': 'c1', 'handle': handle, **args})


def test_parked_pages_reserve_their_bytes_until_read(tmp_path):
    async def run():
        pool = DoorMemory(10 * 1024 * 1024)
        rig = Rig(tmp_path, page_bytes=1000, memory=pool)
        handle = await rig.open()
        body, _ = await _execute(rig, handle, count=20, width=200)
        assert 'cursor' in body
        parked = rig.service.parked_bytes('e1', 'c1')
        assert parked > 0 and pool.used == parked
        # Each page read leaves the parked pages, and its bytes stay counted until its frame is written (327j M1); the
        # in-process answer writes no frame, so the test lets each page go as _write does. The last leaves nothing
        cursor = body['cursor']
        while cursor:
            page, _ = await rig.ask('e1', 'gw.page', {'correlationId': 'c1', 'handle': handle, 'cursor': cursor})
            cursor = page.get('cursor')
            assert page.charge is not None and page.charge.size > 0
            assert pool.used == rig.service.parked_bytes('e1', 'c1') + page.charge.size
            release_reply(page)
            assert pool.used == rig.service.parked_bytes('e1', 'c1')
        assert pool.used == 0

    asyncio.run(run())


class _HeldWriter:
    """A connection whose reader has stopped: every drain waits until the test lets it go; what was written is kept."""

    def __init__(self) -> None:
        self.go = asyncio.Event()
        self.waiting = asyncio.Event()
        self.data = bytearray()

    def write(self, piece: Any) -> None:
        self.data += bytes(piece)

    async def drain(self) -> None:
        self.waiting.set()
        await self.go.wait()

    def close(self) -> None:
        pass


def test_a_page_keeps_its_bytes_counted_until_its_frame_is_written(tmp_path):
    # Review 327j M1: gw.page gave a page's bytes back to the pool when it took the page off the handle, before its
    # frame was written; a node that stopped reading held every page it asked for in memory with none of it counted
    async def run():
        pool = DoorMemory(10 * 1024 * 1024)
        rig = Rig(tmp_path, page_bytes=1000, memory=pool)
        handle = await rig.open()
        body, _ = await _park(rig, handle, 'c1')
        release_reply(body)
        page_bytes = rig.service.parked_bytes('e1', 'c1')
        assert page_bytes == pool.used == 872
        writer = _HeldWriter()
        request = {'seq': 7, 'command': 'gw.page', 'arguments': {'correlationId': 'c1', 'handle': handle}}
        request['arguments']['cursor'] = body['cursor']
        task = asyncio.ensure_future(rig.service._serve_one(EngineRef('e1'), request, None, writer, asyncio.Lock()))
        await asyncio.wait_for(writer.waiting.wait(), 5)
        # Off the handle's unread pages, still counted under the same parties while its frame waits on the reader
        assert rig.service.parked_bytes('e1', 'c1') == 0
        target = next(iter(rig.service._handles.values())).target
        assert pool.used == pool.held(target.org_id) == pool.held(person=target.person) == page_bytes
        assert pool.held(owner=target.owner) == page_bytes
        # Written: given back, the page was the result's last, nothing is held
        writer.go.set()
        await asyncio.wait_for(task, 5)
        assert pool.used == 0 and b'"seq":7' in writer.data

    asyncio.run(run())


def test_a_page_whose_frame_fails_gives_its_bytes_back_all_the_same(tmp_path):
    # The mutation pair: a connection that drops under the page's frame gives the page's bytes back at once
    class _Dropped(_HeldWriter):
        async def drain(self) -> None:
            raise ConnectionResetError('gone')

    async def run():
        pool = DoorMemory(10 * 1024 * 1024)
        rig = Rig(tmp_path, page_bytes=1000, memory=pool)
        handle = await rig.open()
        body, _ = await _park(rig, handle, 'c1')
        release_reply(body)
        request = {'seq': 8, 'command': 'gw.page', 'arguments': {'correlationId': 'c1', 'handle': handle}}
        request['arguments']['cursor'] = body['cursor']
        await rig.service._serve_one(EngineRef('e1'), request, None, _Dropped(), asyncio.Lock())
        assert pool.used == 0 and rig.service.parked_bytes('e1', 'c1') == 0

    asyncio.run(run())


def test_parked_pages_reserve_under_the_targets_org_person_and_owner(tmp_path):
    # 327 Round 4 (LOW: they had no person): each of the three parties counts them, so each cap binds them
    async def run():
        pool = DoorMemory(10 * 1024 * 1024)
        rig = Rig(tmp_path, page_bytes=1000, memory=pool)
        handle = await rig.open()
        await _execute(rig, handle, count=20, width=200)
        parked = rig.service.parked_bytes('e1', 'c1')
        target = next(iter(rig.service._handles.values())).target
        assert target.org_id and target.person == 'user/alice' and target.owner == service_module.door_owner(_control())
        assert pool.held(target.org_id) == pool.held(person=target.person) == pool.held(owner=target.owner) == parked
        await rig.ask('e1', 'gw.close', {'correlationId': 'c1', 'handle': handle})
        assert pool.held(person=target.person) == pool.held(owner=target.owner) == 0

    asyncio.run(run())


def test_parked_pages_past_the_owners_cap_are_refused_whatever_the_pool_has_free(tmp_path):
    async def run():
        pool = DoorMemory(1_000_000, 0.001)
        rig = Rig(tmp_path, page_bytes=1000, memory=pool)
        handle = await rig.open()
        owner = service_module.door_owner(_control())
        # Another binding of the same pipeline holds the owner's whole cap (1,000 bytes); the pool is nearly empty
        assert pool.reserve_parked('org-elsewhere', pool.cap, person='user/bob', owner=owner)
        body, _ = await _execute(rig, handle, count=20, width=200)
        # A memory refusal of no kind, naming the pipeline's share, never the server's memory: the pool is nearly
        # empty
        error = _error(body)
        assert error['class'] == 'memory' and 'kind' not in error
        assert error['message'] == parked_memory_refusal('database', 'owner')
        assert error['message'].startswith(
            "the result of this database operation was not kept: this pipeline's share of the server's memory for "
            'database door results is in use, so its unread result pages could not be held.'
        )
        # The mutation pair: with the owner's cap free again, the same result is kept
        pool.release_parked('org-elsewhere', pool.cap, person='user/bob', owner=owner)
        body, _ = await _execute(rig, handle, count=4, width=200)
        assert 'error' not in body

    asyncio.run(run())


def test_the_pool_learns_the_single_tenant_edition_from_the_accounts_capabilities(tmp_path):
    # 327 Round 4: on OSS the caps are the whole pool; the edition is the account's own 'oss' tag, never the env
    async def run(capabilities):
        pool = DoorMemory(1_000_000, 0.25)
        account = FakeAccount()
        account.capabilities = capabilities
        rig = Rig(tmp_path, page_bytes=1000, memory=pool, account=account)
        await rig.open()
        return pool

    assert asyncio.run(run(('oss',))).single_tenant is True
    assert asyncio.run(run(('oss',))).cap == 1_000_000
    # The mutation pair: any other edition (or none named) keeps the caps at the share
    assert asyncio.run(run(('saas',))).single_tenant is False
    assert asyncio.run(run(())).cap == 250_000


@pytest.mark.parametrize('how', ['expiry', 'next_operation', 'close'])
def test_parked_pages_give_their_bytes_back_when_dropped(tmp_path, how):
    async def run():
        pool = DoorMemory(10 * 1024 * 1024)
        rig = Rig(tmp_path, page_bytes=1000, memory=pool)
        handle = await rig.open()
        await _execute(rig, handle, count=20, width=200)
        assert pool.used > 0
        if how == 'expiry':
            rig.clock.now += PAGE_TTL + 1
            await rig.service.sweep()
        elif how == 'next_operation':
            await _execute(rig, handle, count=1)
        else:
            await rig.ask('e1', 'gw.close', {'correlationId': 'c1', 'handle': handle})
        assert pool.used == 0

    asyncio.run(run())


def test_a_result_the_pool_has_no_room_for_is_refused_and_one_it_has_room_for_is_kept(tmp_path):
    async def run():
        # The pool's room, not a cap, is under test: each party may hold the whole 1,000 bytes (Round 4 caps a
        # party at the pool x RR_DOORS_ORG_SHARE; the caps have their own tests)
        pool = DoorMemory(1000, 1.0)
        rig = Rig(tmp_path, page_bytes=1000, memory=pool)
        handle = await rig.open()
        body, _ = await _execute(rig, handle, count=20, width=200)
        error = _error(body)
        assert error['class'] == 'memory' and 'kind' not in error
        assert error['message'] == parked_memory_refusal('database')
        assert error['message'].startswith(
            'the result of this database operation was not kept: the server is short of memory for database door '
            'results, so its unread result pages could not be held.'
        )
        assert pool.used == 0 and rig.service.parked_bytes('e1', 'c1') == 0
        # The mutation pair: a result whose pages fit is kept and paged (8 rows of 218 bytes: 4 answered, 4 kept)
        body, _ = await _execute(rig, handle, count=8, width=200)
        assert 'cursor' in body and 0 < pool.used <= 1000

    asyncio.run(run())


def _park(rig: Rig, handle: str, cid: str):
    """A result of 8 rows of 218 bytes on a 1000-byte page: 4 answered, 872 bytes kept."""
    return rig.ask('e1', 'gw.db.execute', {'correlationId': cid, 'handle': handle, 'count': 8, 'width': 200})


def test_an_expired_page_is_dropped_when_the_pool_is_short_before_any_refusal(tmp_path):
    # Status: a short pool drops expired pages at once, not at the sweep's 30 s timer
    async def run():
        pool = DoorMemory(1000, 1.0)
        rig = Rig(tmp_path, page_bytes=1000, memory=pool)
        first = await rig.open(cid='c1')
        second = await rig.open(cid='c2')
        body, _ = await _park(rig, first, 'c1')
        assert 'cursor' in body and pool.used == 872
        # Past PAGE_TTL, with no sweep run since
        rig.clock.now += PAGE_TTL + 1
        kept, _ = await _park(rig, second, 'c2')
        assert 'cursor' in kept, kept
        assert pool.used == 872 and rig.service.parked_bytes('e1', 'c1') == 0

    asyncio.run(run())


def test_an_unexpired_page_is_untouched_when_the_pool_is_short(tmp_path):
    # The mutation pair: the first result's pages are within PAGE_TTL, so the second is refused and they stay
    async def run():
        pool = DoorMemory(1000, 1.0)
        rig = Rig(tmp_path, page_bytes=1000, memory=pool)
        first = await rig.open(cid='c1')
        second = await rig.open(cid='c2')
        body, _ = await _park(rig, first, 'c1')
        refused, _ = await _park(rig, second, 'c2')
        assert _error(refused)['message'] == parked_memory_refusal('database')
        page, _ = await rig.ask('e1', 'gw.page', {'correlationId': 'c1', 'handle': first, 'cursor': body['cursor']})
        # The page keeps its bytes until its frame is written (327j M1), then nothing is held
        assert page['rows'] and pool.used == page.charge.size > 0
        release_reply(page)
        assert pool.used == 0

    asyncio.run(run())


def test_the_binding_count_stays_true_when_the_short_pools_sweep_drops_the_same_bindings_pages(tmp_path):
    # Review 327i, M3: the binding's count was read before reserve_parked, whose sweep dropped that binding's own
    # expired pages; the stale count was written back, and the binding's parked budget shrank for good
    async def run():
        pool = DoorMemory(1000, 1.0)
        rig = Rig(tmp_path, page_bytes=1000, memory=pool)
        first = await rig.open(cid='c1', instance='i1')
        second = await rig.open(cid='c1', instance='i2')
        assert first != second
        body, _ = await _park(rig, first, 'c1')
        assert 'cursor' in body and rig.service.parked_bytes('e1', 'c1') == 872
        # The first handle's pages pass PAGE_TTL with no sweep since; the same binding's next result finds the pool
        # short, the sweep drops them, and the result is kept
        rig.clock.now += PAGE_TTL + 1
        kept, _ = await _park(rig, second, 'c1')
        assert 'cursor' in kept, kept
        assert rig.service.parked_bytes('e1', 'c1') == pool.used == 872
        # Read to its end, the binding holds nothing, and its count is gone
        cursor = kept['cursor']
        while cursor:
            page, _ = await rig.ask('e1', 'gw.page', {'correlationId': 'c1', 'handle': second, 'cursor': cursor})
            cursor = page.get('cursor')
            # Each page's frame written (327j M1: counted until then), as _write lets it go
            release_reply(page)
        assert rig.service.parked_bytes('e1', 'c1') == pool.used == 0
        assert ('e1', 'c1') not in rig.service._parked

    asyncio.run(run())


def test_a_gates_short_reserve_drops_expired_pages_on_the_services_loop(tmp_path):
    # A gate waits on its own loop: the sweep it asks for runs on the service's loop, and the gate's worker
    # waits for it (at most SHORT_SWEEP_WAIT), so the retry sees the bytes given back
    async def run():
        pool = DoorMemory(1000, 1.0)
        rig = Rig(tmp_path, page_bytes=1000, memory=pool)
        first = await rig.open(cid='c1')
        await _park(rig, first, 'c1')
        rig.clock.now += PAGE_TTL + 1
        assert pool.on_short == rig.service._drop_expired_now
        await asyncio.get_running_loop().run_in_executor(None, pool.on_short)
        assert pool.used == 0

    asyncio.run(run())


# ==== The commit's own watchdog (Egres round 12, F2) =============================


def test_a_commits_deadline_is_the_commits_own_bound_read_at_each_call(monkeypatch):
    monkeypatch.setattr(database_module, 'COMMIT_TIMEOUT', 7)
    assert _run_seconds('database', 'commit', {}, LANE_COMMIT) == 7.0
    # A bare COMMIT through execute is the commit lane too, whatever timeout the node names
    assert _run_seconds('database', 'execute', {'sql': 'COMMIT', 'timeout': 1}, LANE_COMMIT) == 7.0
    # The mutation pair: a read keeps its own timeout
    assert _run_seconds('database', 'read', {'timeout': 3}) == 3.0


def test_a_commit_that_blocks_past_its_bound_is_cancelled_as_a_commits_cancel_answers(tmp_path, monkeypatch):
    monkeypatch.setattr(database_module, 'COMMIT_TIMEOUT', 0.2)

    async def run():
        rig = Rig(tmp_path, watchdog_grace=0.1)
        handle = await rig.open()
        await rig.ask('e1', 'gw.db.begin', {'correlationId': 'c1', 'handle': handle})
        rig.stuck.add(rig.made[0])
        started = time.monotonic()
        body, _ = await asyncio.wait_for(rig.ask('e1', 'gw.db.commit', {'correlationId': 'c1', 'handle': handle}), 5)
        error = _error(body)
        assert error['kind'] == 'timeout' and 'whether the commit was applied is not known' in error['message']
        assert rig.made[0].cancels == 1
        assert time.monotonic() - started < 3
        await rig.until(lambda: rig.made[0].closed)

    asyncio.run(run())


def test_a_fast_commit_is_untouched(tmp_path, monkeypatch):
    # The mutation pair: a commit that returns inside its bound is never cancelled, its backend kept
    monkeypatch.setattr(database_module, 'COMMIT_TIMEOUT', 0.2)

    async def run():
        rig = Rig(tmp_path, watchdog_grace=0.1)
        handle = await rig.open()
        await rig.ask('e1', 'gw.db.begin', {'correlationId': 'c1', 'handle': handle})
        body, _ = await rig.ask('e1', 'gw.db.commit', {'correlationId': 'c1', 'handle': handle})
        assert body == {'inTransaction': False}
        await asyncio.sleep(0.5)
        assert rig.made[0].cancels == 0 and not rig.made[0].closed

    asyncio.run(run())


# ==== Live: a deferred trigger at COMMIT =========================================


@pytest.fixture
def live_dsn():
    """``RR_TEST_PG_DSN``; skipped without it."""
    dsn = os.environ.get('RR_TEST_PG_DSN')
    if not dsn:
        pytest.skip('Set RR_TEST_PG_DSN to run the commit watchdog against a live PostgreSQL server')
    return dsn


def test_live_a_deferred_trigger_at_commit_is_cut_at_the_commits_bound_and_its_backend_ends(
    live_dsn, tmp_path, monkeypatch
):
    psycopg2 = pytest.importorskip('psycopg2')
    from ai.egress.doors.database import DatabaseBackend

    monkeypatch.setattr(database_module, 'COMMIT_TIMEOUT', 3)
    grace = 1.0
    schema = f'rr_commit_{secrets.token_hex(4)}'
    admin = psycopg2.connect(live_dsn)
    admin.autocommit = True
    with admin.cursor() as cur:
        cur.execute(f'CREATE SCHEMA {schema}')
        cur.execute(f'CREATE TABLE {schema}.t (x int)')
        cur.execute(
            f'CREATE FUNCTION {schema}.slow() RETURNS trigger LANGUAGE plpgsql AS '
            '$$ BEGIN PERFORM pg_catalog.pg_sleep(30); RETURN NULL; END $$'
        )
        cur.execute(
            f'CREATE CONSTRAINT TRIGGER slow AFTER INSERT ON {schema}.t DEFERRABLE INITIALLY DEFERRED '
            f'FOR EACH ROW EXECUTE FUNCTION {schema}.slow()'
        )
    try:

        async def run() -> int:
            engines = {'e1': FakeEngine()}
            engines['e1'].admit('c1', _control(), ALICE)

            def build(target):
                return DatabaseBackend(dataclasses.replace(target, dialect='postgresql', url=live_dsn))

            service = DoorsService(
                identity=FakeIdentity(),
                engine_of=engines.get,
                account=FakeAccount(),
                resolver=RecordingResolver(environ={}, root=lambda: tmp_path),
                backends={'database': build, 'vector': build, 'graph': build},
                watchdog_grace=grace,
            )

            async def ask(command: str, **arguments: Any):
                body, _ = await service.answer(EngineRef('e1'), command, {'correlationId': 'c1', **arguments}, None)
                return body

            opened = await ask('gw.open', door='database', scope='', instance='i1')
            handle = opened['handle']
            await ask('gw.db.begin', handle=handle)
            found = await ask('gw.db.execute', handle=handle, sql='SELECT pg_catalog.pg_backend_pid() AS pid')
            first = found['rows'][0]
            pid = first['pid'] if isinstance(first, dict) else first[0]
            await ask('gw.db.execute', handle=handle, sql=f'INSERT INTO {schema}.t VALUES (1)')
            started = time.monotonic()
            answer = await ask('gw.db.commit', handle=handle)
            elapsed = time.monotonic() - started
            assert answer['error']['kind'] == 'timeout', answer
            # Cut at about the commit's bound and the grace (the cancel's own grace after it), never its 30 s
            assert 3 <= elapsed < 3 + grace + 6, elapsed
            return int(pid)

        pid = asyncio.run(run())
        # The trigger's backend ends: the cancel, then the sever. pg_stat_activity is read on the ADMIN DSN: a tenant
        # role's catalogs are hardened (R417) and do not show it; without one that check is skipped, and said so
        admin_dsn = os.environ.get('RR_TEST_PG_ADMIN_DSN')
        if not admin_dsn:
            warnings.warn(
                'RR_TEST_PG_ADMIN_DSN is unset: whether the trigger backend ended (pg_stat_activity) was not read'
            )
        else:
            stats = psycopg2.connect(admin_dsn)
            stats.autocommit = True
            try:
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline:
                    with stats.cursor() as cur:
                        cur.execute('SELECT count(*) FROM pg_catalog.pg_stat_activity WHERE pid = %s', (pid,))
                        if cur.fetchone()[0] == 0:
                            break
                    time.sleep(0.2)
                else:
                    raise AssertionError('the deferred trigger is still running on the server')
            finally:
                stats.close()
        with admin.cursor() as cur:
            cur.execute(f'SELECT count(*) FROM {schema}.t')
            assert cur.fetchone()[0] == 0
    finally:
        with admin.cursor() as cur:
            cur.execute(f'DROP SCHEMA {schema} CASCADE')
        admin.close()
