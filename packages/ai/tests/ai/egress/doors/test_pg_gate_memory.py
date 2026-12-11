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
Tests for ai.egress.doors.memory: the doors' byte pool (hard caps, one short ceiling).

Each rule has its mutation pair: the case the rule decides, and the case
next to it that it must leave alone. Waits run on the test's own loop with
small real times.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import logging
import threading
import time
from types import SimpleNamespace
from typing import List

import pytest

from ai.egress.doors import memory as memory_module
from ai.egress.doors import pg_gate
from ai.egress.doors.backend import MAX_RESULT_BYTES
from ai.egress.doors.memory import (
    DEFAULT_MEMORY_BYTES,
    DEFAULT_ORG_SHARE,
    DEFAULT_POOL_WAIT_SECONDS,
    MAX_MEMORY_BYTES,
    MIN_MEMORY_BYTES,
    OPERATION_CEILING,
    OPS_PER_MINUTE,
    DoorMemory,
    Holder,
    fit_share,
    memory_bytes,
    org_share,
    org_share_named,
    pool_wait,
)


def _pool(capacity: int = 100, share: float = 1.0, *, wait: float = 5.0) -> DoorMemory:
    """A small pool: each party capped at ``share`` of it, every wait at most ``wait`` seconds."""
    return DoorMemory(capacity, share, pool_wait=wait)


def _later(seconds: float) -> float:
    """A deadline ``seconds`` from now, on the pool's clock."""
    return time.monotonic() + seconds


def _ops(caplog) -> List[str]:
    """The [doors][ops] messages logged so far."""
    return [record.getMessage() for record in caplog.records if record.getMessage().startswith('[doors][ops]')]


# ==== The settings ===============================================================


_BAD_EVERYWHERE = ('lots', '-1', 'nan', 'inf', '0')


@pytest.mark.parametrize(
    'reader, name, good, default, bad',
    [
        (
            memory_bytes,
            'RR_DOORS_MEMORY_BYTES',
            [(str(2 * MIN_MEMORY_BYTES), 2 * MIN_MEMORY_BYTES), (str(MAX_MEMORY_BYTES), MAX_MEMORY_BYTES)],
            DEFAULT_MEMORY_BYTES,
            ('16GiB', '2e9', '17179869184.0', '1.5', '1_000', str(MAX_MEMORY_BYTES + 1), '9' * 309, '9' * 5000),
        ),
        (
            org_share,
            'RR_DOORS_ORG_SHARE',
            [('0.5', 0.5), ('0.03125', 1 / 32), ('1', 1.0)],
            DEFAULT_ORG_SHARE,
            ('1/32', '25', '1.5', '12.5%'),
        ),
        (
            pool_wait,
            'RR_DOORS_POOL_WAIT',
            [('2.5', 2.5), ('0.5', 0.5), ('60', 60.0)],
            DEFAULT_POOL_WAIT_SECONDS,
            ('0.4', '61', '3600', '10s', '1e9'),
        ),
    ],
)
def test_each_setting_is_read_and_an_unusable_value_refuses_the_start_naming_it(reader, name, good, default, bad):
    # Failing first: a value that is not usable was the default, silently; now the server does not start, and
    # the sentence names the variable and its range (as every RR_ setting with a range does)
    for text, value in good:
        assert reader({name: text}) == value, text
    # The mutation pair: unset or empty is the default, never a refusal
    assert reader({}) == default and reader({name: ''}) == default and reader({name: '  '}) == default
    for text in (*_BAD_EVERYWHERE, *bad):
        with pytest.raises(SystemExit) as refused:
            reader({name: text})
        sentence = str(refused.value)
        assert sentence.startswith(f'{name} is ') and 'must be' in sentence, text
        # Never the whole of an absurd value
        assert len(sentence) < 400, text


def test_an_absurd_pool_size_is_refused_in_words_never_an_overflow_at_import():
    # Failing first: 309 digits parsed as an int, then int(capacity * share) raised OverflowError building MEMORY
    for environ in ({'RR_DOORS_MEMORY_BYTES': '9' * 309}, {'RR_DOORS_ORG_SHARE': '1/32'}, {'RR_DOORS_POOL_WAIT': '0'}):
        with pytest.raises(SystemExit):
            DoorMemory.from_environ(environ)
    # The mutation pair: the largest pool allowed builds, its cap within it
    largest = DoorMemory.from_environ({'RR_DOORS_MEMORY_BYTES': str(MAX_MEMORY_BYTES)})
    assert largest.capacity == MAX_MEMORY_BYTES and largest.cap == MAX_MEMORY_BYTES // 4


def test_a_share_is_named_only_when_set():
    assert org_share_named({}) is False and org_share_named({'RR_DOORS_ORG_SHARE': ''}) is False
    assert org_share_named({'RR_DOORS_ORG_SHARE': '0.5'}) is True
    with pytest.raises(SystemExit):
        org_share_named({'RR_DOORS_ORG_SHARE': '1/32'})


def test_the_pool_from_the_environment_carries_its_three_settings():
    size = 2 * MIN_MEMORY_BYTES
    pool = DoorMemory.from_environ(
        {'RR_DOORS_MEMORY_BYTES': str(size), 'RR_DOORS_ORG_SHARE': '0.5', 'RR_DOORS_POOL_WAIT': '3'}
    )
    assert (pool.capacity, pool.share, pool.pool_wait, pool.cap) == (size, 0.5, 3.0, size // 2)
    defaults = DoorMemory.from_environ({})
    assert (defaults.capacity, defaults.cap, defaults.pool_wait) == (DEFAULT_MEMORY_BYTES, 512 * 1024 * 1024, 10.0)


def test_a_pool_size_below_the_floor_is_raised_to_it_with_a_warning(caplog):
    caplog.set_level(logging.WARNING, logger=memory_module.__name__)
    # The floor: four operations at their largest, a full page and one row past it at json's 3.0 each
    assert MIN_MEMORY_BYTES == 4 * OPERATION_CEILING == 4 * 2 * 3 * MAX_RESULT_BYTES == 1536 * 1024 * 1024
    assert memory_bytes({'RR_DOORS_MEMORY_BYTES': '1000'}) == MIN_MEMORY_BYTES
    assert 'RR_DOORS_MEMORY_BYTES' in caplog.text and str(MIN_MEMORY_BYTES) in caplog.text
    # The mutation pair: the default and a value at or above the floor are kept, with no warning
    caplog.clear()
    assert memory_bytes({}) == DEFAULT_MEMORY_BYTES
    assert memory_bytes({'RR_DOORS_MEMORY_BYTES': str(MIN_MEMORY_BYTES)}) == MIN_MEMORY_BYTES
    assert caplog.text == ''


def test_the_ceiling_is_one_operations_largest_reservation_the_door_cursors_page_and_the_row_past_it():
    # A cursor's fetch holds a full page and the one row past it, each at the largest factor a row is
    # charged without a content top-up (json's 3.0): 384 MiB, above the gate's own largest (288 MiB)
    from ai.egress.doors.charge import CHARGE_JSON, CHARGE_TEXT

    assert OPERATION_CEILING == int(2 * CHARGE_JSON * MAX_RESULT_BYTES) == 384 * 1024 * 1024
    assert OPERATION_CEILING >= int(pg_gate.RESERVE_FACTOR * pg_gate.WIRE_FACTOR * MAX_RESULT_BYTES)
    assert CHARGE_JSON >= CHARGE_TEXT
    # The default pool gives each party 512 MiB: one operation at its largest, and 128 MiB beside it
    assert DoorMemory.from_environ({}).cap - OPERATION_CEILING == 128 * 1024 * 1024


# ==== Rule 1: the caps fit one operation at its largest (start-up) ===============


def test_a_share_whose_cap_is_below_one_operation_is_raised_to_fit_with_a_warning_naming_both_knobs(caplog):
    caplog.set_level(logging.WARNING, logger=memory_module.__name__)
    pool = DoorMemory.from_environ({'RR_DOORS_MEMORY_BYTES': str(MIN_MEMORY_BYTES), 'RR_DOORS_ORG_SHARE': '0.01'})
    # Raised so the cap holds the largest operation: no large row is refused by the cap itself
    assert pool.cap >= OPERATION_CEILING and pool.share > 0.01
    for word in ('RR_DOORS_ORG_SHARE', 'RR_DOORS_MEMORY_BYTES', 'MIN_MEMORY_BYTES', str(OPERATION_CEILING)):
        assert word in caplog.text, word
    # The smallest share that fits, at the floor: a quarter at most
    assert fit_share(MIN_MEMORY_BYTES, 0.01) <= 0.25
    assert int(MIN_MEMORY_BYTES * fit_share(MIN_MEMORY_BYTES, 0.01)) >= OPERATION_CEILING


def test_the_mutation_pair_a_share_whose_cap_fits_is_kept_with_no_warning(caplog):
    caplog.set_level(logging.WARNING, logger=memory_module.__name__)
    assert fit_share(DEFAULT_MEMORY_BYTES, 0.25) == 0.25
    # The recommended hosted values: 16 GiB at 1/32 is a 512 MiB cap
    assert fit_share(8 * DEFAULT_MEMORY_BYTES, 1 / 32) == 1 / 32
    assert DoorMemory.from_environ({}).share == DEFAULT_ORG_SHARE
    assert caplog.text == ''


# ==== Reserving and releasing ====================================================


def test_a_reservation_that_fits_is_taken_at_once_and_released_whole():
    pool = _pool()
    holder = Holder('a')
    assert pool.try_reserve(holder, 30) and pool.try_reserve(holder, 20)
    assert (holder.held, pool.held('a'), pool.used) == (50, 50, 50)
    assert pool.release(holder) == 50
    assert (holder.held, pool.held('a'), pool.used) == (0, 0, 0)
    # Idempotent
    assert pool.release(holder) == 0


def test_a_reservation_that_does_not_fit_is_not_taken_by_try_reserve():
    pool = _pool()
    assert pool.try_reserve(Holder('a'), 90)
    holder = Holder('b')
    assert not pool.try_reserve(holder, 20) and holder.held == 0
    # The mutation pair: one that fits is
    assert pool.try_reserve(holder, 10)


def test_a_request_larger_than_the_cap_is_refused_at_once_as_oversize_never_shrunk():
    # Failing first: a request past the party's cap (or the pool) was held to the cap and granted: the pool then counted
    # less than the process held. It is refused at once, never waited for, and names its own limit
    async def run():
        pool = _pool(100, 0.5)
        holder = Holder('a')
        started = time.monotonic()
        assert await pool.reserve(holder, 51, _later(5)) is False
        assert time.monotonic() - started < 0.1 and holder.held == 0 and pool.used == 0
        assert holder.limit == memory_module.LIMIT_OVERSIZE and memory_module.LIMIT_OVERSIZE in memory_module.LIMITS
        assert memory_module.gate_limit(SimpleNamespace(memory_limit=lambda: holder.limit)) == 'oversize'
        assert pool.try_reserve(holder, 10**9) is False and holder.held == 0
        # Past the pool too, on the single-tenant edition (the cap is the pool)
        whole = _pool(100, 1.0)
        assert whole.try_reserve(Holder('b'), 101) is False and whole.used == 0
        # The mutation pair: exactly the cap is granted
        assert await pool.reserve(holder, 50, _later(1)) is True and holder.held == 50

    asyncio.run(run())


def test_a_holder_given_no_parties_is_its_own_and_never_merges():
    one, two = Holder(''), Holder('')
    assert one.party != two.party and one.person != two.person and one.owner != two.owner
    assert one.party.startswith('holder/')


def test_a_waiter_is_served_when_bytes_are_released():
    async def run():
        pool = _pool()
        first = Holder('a')
        assert pool.try_reserve(first, 100)
        waiter = Holder('b')
        task = asyncio.ensure_future(pool.reserve(waiter, 40, _later(5)))
        await asyncio.sleep(0.05)
        assert not task.done() and pool.waiting() == 1
        pool.release(first)
        assert await asyncio.wait_for(task, 2) and waiter.held == 40

    asyncio.run(run())


@pytest.mark.parametrize('shared', ['party', 'person', 'owner'])
def test_waiters_are_served_in_arrival_order_and_nothing_of_its_party_jumps_one_that_does_not_fit(shared):
    async def run():
        pool = _pool()
        holder = Holder('a')
        assert pool.try_reserve(holder, 95)
        big = Holder('b', person='pb', owner='ob')
        # A later request sharing one of the big one's three parties (org, person or owner), and no other
        fields = {'party': 'c', 'person': 'pc', 'owner': 'oc'}
        fields[shared] = {'party': 'b', 'person': 'pb', 'owner': 'ob'}[shared]
        small = Holder(fields.pop('party'), **fields)
        first = asyncio.ensure_future(pool.reserve(big, 50, _later(5)))
        await asyncio.sleep(0.02)
        second = asyncio.ensure_future(pool.reserve(small, 5, _later(5)))
        await asyncio.sleep(0.05)
        if shared == 'owner':
            # The owner is no such party: another org on the same pipeline flows past the large waiter
            assert await asyncio.wait_for(second, 1) and small.held == 5 and not first.done()
            pool.release(holder)
            assert await asyncio.wait_for(first, 2) and big.held == 50
            return
        # 5 would fit (95 + 5), but it came after its own party's 50 that does not: it waits its turn
        assert not first.done() and not second.done()
        assert not pool.try_reserve(Holder(small.party, person=small.person, owner=small.owner), 5)
        pool.release(holder)
        assert await asyncio.wait_for(first, 2) and await asyncio.wait_for(second, 2)
        assert (big.held, small.held) == (50, 5)

    asyncio.run(run())


def test_a_large_waiter_that_does_not_fit_never_holds_back_another_partys_rows():
    # Failing first: one identity's large row on a nearly full pool stalled every tenant's rows up to the ceiling
    async def run():
        pool = _pool(100, 0.5, wait=0.4)
        a, b = Holder('a', person='pa', owner='oa'), Holder('b', person='pb', owner='ob')
        assert pool.try_reserve(a, 45) and pool.try_reserve(b, 45)
        # x's 20 is within its caps but not the pool's free 10: it waits
        big = Holder('x', person='px', owner='ox')
        started = time.monotonic()
        task = asyncio.ensure_future(pool.reserve(big, 20, _later(30)))
        await asyncio.sleep(0.02)
        assert not task.done() and pool.waiting() == 1
        # Another org's rows keep flowing while it waits, both at once and from the queue ...
        flowing, queued_org = Holder('y', person='py', owner='oy'), Holder('z', person='pz', owner='oz')
        grants = 0
        while not task.done():
            assert pool.try_reserve(flowing, 5)
            grants += 1
            # ... while x's own party's later row waits behind it, though it would fit
            assert not pool.try_reserve(Holder('x', person='p2', owner='o2'), 5)
            # A waiter of a third org that does not fit yet (95 + 10), each its own operation (rule 3's budget) ...
            pool.begin(queued_org)
            queued = asyncio.ensure_future(pool.reserve(queued_org, 10, _later(5)))
            await asyncio.sleep(0.01)
            assert not queued.done()
            # ... is served past x once room for it (not for x) appears
            pool.release(flowing)
            assert await asyncio.wait_for(queued, 1) is True
            pool.release(queued_org)
            await asyncio.sleep(0.01)
        # ... and the big one is refused at the ceiling, not served late
        assert await task is False
        assert 0.35 <= time.monotonic() - started < 2.0 and grants >= 5
        assert big.held == 0 and pool.waiting() == 0
        # The mutation pair: when room appears it is served (x's next operation, with a wait of its own: rule 3)
        pool.begin(big)
        again = asyncio.ensure_future(pool.reserve(big, 20, _later(30)))
        await asyncio.sleep(0.05)
        assert not again.done()
        pool.release(a)
        assert await asyncio.wait_for(again, 1) is True and big.held == 20

    asyncio.run(run())


def test_another_orgs_small_rows_on_the_same_pipeline_flow_past_a_large_waiter():
    # Failing first: one published pipeline (one owner) called from many orgs; org B's large waiter held back every
    # other org's rows through the shared owner, up to the ceiling, again on each retry
    async def run():
        pool = _pool(100, 0.5, wait=0.4)
        assert pool.try_reserve(Holder('f', person='pf', owner='of'), 45)
        assert pool.try_reserve(Holder('g', person='pg', owner='og'), 40)
        big = Holder('b', person='pb', owner='team/deployer')
        task = asyncio.ensure_future(pool.reserve(big, 20, _later(30)))
        await asyncio.sleep(0.02)
        assert not task.done() and pool.waiting() == 1
        # Org C calls the same pipeline (same owner): its small rows are taken at once and from the queue
        other = Holder('c', person='pc', owner='team/deployer')
        assert pool.try_reserve(other, 5)
        queued = Holder('d', person='pd', owner='team/deployer')
        waiting = asyncio.ensure_future(pool.reserve(queued, 15, _later(5)))
        await asyncio.sleep(0.01)
        assert not waiting.done()
        pool.release(other)
        assert await asyncio.wait_for(waiting, 1) is True and queued.held == 15
        # The mutation pair: B's own org's later row still waits behind B (arrival order within the org)
        assert not pool.try_reserve(Holder('b', person='p2', owner='o2'), 1)
        # The owner's cap still bounds the pipeline as one: 50 at most under team/deployer
        assert pool.held(owner='team/deployer') == 15 <= pool.cap
        pool.release(queued)
        task.cancel()

    asyncio.run(run())


def test_a_mid_statement_holder_of_the_waiters_own_org_finishes_and_the_waiter_is_then_served():
    # Failing first: a holder of the large waiter's own party that needs a few bytes to finish its statement was queued
    # behind the waiter; it could not finish, so it never freed what the waiter waited for: both ended at their
    # ceilings. One that holds bytes already is never held back
    async def run():
        pool = _pool(100, 1.0, wait=2.0)
        running = Holder('a', person='pa', owner='oa')
        assert pool.try_reserve(running, 60)
        big = Holder('a', person='pa2', owner='oa2')
        task = asyncio.ensure_future(pool.reserve(big, 50, _later(30)))
        await asyncio.sleep(0.02)
        assert not task.done()
        # Its next row (the same org, mid-statement) is taken at once, though the waiter is ahead of it ...
        assert pool.try_reserve(running, 5) and running.held == 65
        # ... and served from the queue too, ahead of the waiter, when room for it (not for the waiter) appears
        filler = Holder('z')
        assert pool.try_reserve(filler, 30)
        more = asyncio.ensure_future(pool.reserve(running, 10, _later(5)))
        await asyncio.sleep(0.02)
        assert not more.done()
        pool.release(filler)
        assert await asyncio.wait_for(more, 1) is True and running.held == 75
        assert not task.done()
        # The statement finishes and gives everything back: the waiter is then served
        pool.release(running)
        assert await asyncio.wait_for(task, 1) is True and big.held == 50
        # The mutation pair: a holder of that org holding nothing yet still waits behind a waiter that does not fit
        assert pool.try_reserve(Holder('q'), 45)
        later = asyncio.ensure_future(pool.reserve(Holder('w', person='pw', owner='ow'), 10, _later(5)))
        await asyncio.sleep(0.02)
        assert not later.done()
        assert not pool.try_reserve(Holder('w', person='px', owner='ox'), 1)
        later.cancel()

    asyncio.run(run())


def test_one_operations_waits_on_every_holder_draw_on_one_budget():
    # The budget is the operation's, not the holder's: a connection opened mid-operation shares it
    async def run():
        pool = _pool(100, 1.0, wait=0.4)
        assert pool.try_reserve(Holder('full'), 100)
        budget = memory_module.WaitBudget()
        first, second = Holder('a'), Holder('a')
        pool.begin(first, budget)
        assert await pool.reserve(first, 10, _later(5)) is False
        assert budget.waited >= 0.35 and first.waited == budget.waited and budget.limit == 'pool'
        # A second connection of the same operation has nothing left to wait: refused at once
        pool.begin(second, budget)
        started = time.monotonic()
        assert await pool.reserve(second, 10, _later(5)) is False
        assert time.monotonic() - started < 0.1 and second.waited == budget.waited
        # The mutation pair: a holder begun with no budget of the operation's waits its own whole ceiling
        third = Holder('a')
        pool.begin(third)
        started = time.monotonic()
        assert await pool.reserve(third, 10, _later(5)) is False
        assert time.monotonic() - started >= 0.35 and third.budget is not budget

    asyncio.run(run())


def test_a_timeout_is_the_pools_only_when_its_waits_took_half_the_statements_time():
    # Failing first: a 5 ms wait then a slow statement to its own timeout was told "short of memory"
    assert memory_module.waits_took_timeout(5.0, 10.0) is True
    assert memory_module.waits_took_timeout(6.0, 10.0) is True
    assert memory_module.waits_took_timeout(4.99, 10.0) is False
    assert memory_module.waits_took_timeout(0.005, 10.0) is False
    assert memory_module.waits_took_timeout(0.0, 0.0) is False
    budget = memory_module.WaitBudget()
    budget.waited = 3.0
    assert budget.took_timeout(5.0) is True and budget.took_timeout(7.0) is False


def test_the_mutation_pair_of_arrival_order_one_alone_that_fits_is_served_at_once():
    async def run():
        pool = _pool()
        assert pool.try_reserve(Holder('a'), 95)
        small = Holder('c')
        assert await asyncio.wait_for(pool.reserve(small, 5, _later(5)), 1) and small.held == 5

    asyncio.run(run())


# ==== Rule 1: hard caps on the org, the person and the owner ======================


@pytest.mark.parametrize('dimension', ['party', 'person', 'owner'])
def test_each_party_is_held_to_its_cap_whatever_is_free(dimension):
    # Rule 1: a quarter of 100 each; 25 taken by the one identity, it gets nothing more though 75 are free
    pool = _pool(100, 0.25)
    shared = {'party': dict(party='org-a'), 'person': dict(person='user/u'), 'owner': dict(owner='team/t')}[dimension]

    def holder(index: int) -> Holder:
        fields = dict(party=f'org-{index}', person=f'user/{index}', owner=f'owner/{index}')
        fields.update(shared)
        return Holder(fields.pop('party'), **fields)

    assert pool.try_reserve(holder(1), 25)
    assert not pool.try_reserve(holder(2), 1)
    assert pool.used == 25
    # The mutation pair: a holder sharing none of the three is granted from the free 75
    assert pool.try_reserve(Holder('org-x', person='user/x', owner='owner/x'), 25)


def test_one_pipeline_called_from_four_orgs_is_one_owner():
    # Callers from four orgs and four persons, one control's owner: bounded as one
    pool = _pool(100, 0.25)
    callers = [Holder(f'org-{index}', person=f'user/{index}', owner='team/deployer') for index in range(4)]
    assert pool.try_reserve(callers[0], 15) and pool.try_reserve(callers[1], 10)
    assert not pool.try_reserve(callers[2], 1) and not pool.try_reserve(callers[3], 1)
    assert pool.held(owner='team/deployer') == 25
    # The mutation pair: four pipelines (four owners) for the same callers each get their own cap
    other = _pool(100, 0.25)
    for index in range(4):
        assert other.try_reserve(Holder(f'org-{index}', person=f'user/{index}', owner=f'team/{index}'), 25)


def test_one_person_acting_in_five_orgs_gets_one_cap():
    pool = _pool(100, 0.25)
    holders = [Holder(f'org-{index}', person='user/mallory', owner=f'owner/{index}') for index in range(5)]
    taken = sum(25 if pool.try_reserve(holder, 25) else 0 for holder in holders)
    assert taken == 25 and pool.held(person='user/mallory') == 25
    # The mutation pair: five persons in five orgs get a cap each (until the pool is full)
    other = _pool(100, 0.25)
    assert (
        sum(
            25 if other.try_reserve(Holder(f'org-{index}', person=f'user/{index}', owner=f'o/{index}'), 25) else 0
            for index in range(5)
        )
        == 100
    )


def test_a_lone_tenant_never_holds_more_than_its_cap():
    # No holder alone takes the whole pool
    async def run():
        pool = _pool(100, 0.25, wait=0.2)
        holder = Holder('org-a', person='user/a', owner='user/a')
        assert pool.try_reserve(holder, 25)
        assert not await pool.reserve(holder, 10, _later(5))
        assert pool.used == 25

    asyncio.run(run())


def test_the_cap_does_not_depend_on_how_many_parties_hold_or_wait():
    # The cap is capacity x share at all times, however many hold or wait
    # Asserted by grants and refusals: a cap that shrank with the holders or the waiters would refuse
    # a's last 50 below
    async def run():
        pool = _pool(1000, 0.25, wait=0.3)
        a = Holder('a', person='pa', owner='oa')
        assert pool.try_reserve(a, 200)
        for index in range(30):
            assert pool.try_reserve(Holder(f'h{index}'), 20)
        waits = [asyncio.ensure_future(pool.reserve(Holder(f'w{index}'), 250, _later(5))) for index in range(20)]
        await asyncio.sleep(0.05)
        # Thirty-one holders and twenty waiters of other parties (none fits the free 200)
        assert pool.used == 800 and pool.waiting() == 20
        # a is granted up to its cap of 250, and refused one byte past it though the pool has 150 free
        assert pool.try_reserve(a, 50) and a.held == 250
        assert not pool.try_reserve(a, 1)
        assert await pool.reserve(Holder('a', person='px', owner='ox'), 1, _later(5)) is False
        # The mutation pair: one sharing none of a's parties is granted from the same free bytes
        assert pool.try_reserve(Holder('b', person='pb', owner='ob'), 100)
        for task in waits:
            task.cancel()
        await asyncio.gather(*waits, return_exceptions=True)
        assert pool.waiting() == 0

    asyncio.run(run())


def test_a_waiter_its_own_cap_holds_back_never_blocks_another_partys_waiter():
    async def run():
        pool = _pool(100, 0.5)
        a = Holder('a', person='pa', owner='oa')
        assert pool.try_reserve(a, 50) and pool.try_reserve(Holder('b', person='pb', owner='ob'), 40)
        # a waits for more of its own (its cap holds it back); c, behind it, fits the free 10
        a_more = asyncio.ensure_future(pool.reserve(Holder('a', person='pa', owner='oa'), 10, _later(0.5)))
        await asyncio.sleep(0.02)
        c = Holder('c', person='pc', owner='oc')
        assert await asyncio.wait_for(pool.reserve(c, 10, _later(5)), 1) and c.held == 10
        assert await asyncio.wait_for(a_more, 2) is False

    asyncio.run(run())


def test_the_mutation_pair_a_waiter_the_pool_holds_back_does_stop_the_walk_for_its_own_party():
    async def run():
        pool = _pool(100, 0.5)
        assert pool.try_reserve(Holder('a', person='pa', owner='oa'), 45)
        assert pool.try_reserve(Holder('b', person='pb', owner='ob'), 45)
        # d's 20 is within its cap but not the pool: it waits, and a 10 of d's own org (which would fit) waits
        # behind it (rule 2); one of another org, person and owner does not
        d = asyncio.ensure_future(pool.reserve(Holder('d', person='pd', owner='od'), 20, _later(0.3)))
        await asyncio.sleep(0.02)
        assert not pool.try_reserve(Holder('d', person='pc', owner='oc'), 10)
        assert pool.try_reserve(Holder('c', person='pc', owner='oc'), 10)
        assert await asyncio.wait_for(d, 2) is False

    asyncio.run(run())


def test_the_single_tenant_edition_caps_at_the_whole_pool():
    pool = _pool(100, 0.25)
    pool.single_tenant = True
    assert pool.cap == 100
    holder = Holder('org', person='user/u', owner='user/u')
    assert pool.try_reserve(holder, 90)
    # The mutation pair: a share the operator set binds there too; and the hosted edition caps at the share
    named = DoorMemory(100, 0.25, single_tenant=True, share_named=True)
    held = Holder('org')
    assert named.cap == 25 and named.try_reserve(held, 20) and not named.try_reserve(held, 10)
    assert _pool(100, 0.25).cap == 25


# ==== Rule 3: one short ceiling ==================================================


def test_every_wait_ends_at_the_pool_ceiling_whatever_the_callers_deadline():
    async def run():
        pool = _pool(100, 1.0, wait=0.2)
        assert pool.try_reserve(Holder('a'), 100)
        waiter = Holder('b')
        started = time.monotonic()
        assert not await pool.reserve(waiter, 10, _later(30))
        took = time.monotonic() - started
        assert 0.15 <= took < 2.0
        assert waiter.held == 0 and pool.waiting() == 0 and pool.held('b') == 0

    asyncio.run(run())


def test_the_mutation_pair_a_deadline_before_the_ceiling_ends_the_wait_first():
    async def run():
        pool = _pool(100, 1.0, wait=30.0)
        assert pool.try_reserve(Holder('a'), 100)
        started = time.monotonic()
        assert not await pool.reserve(Holder('b'), 10, _later(0.2))
        assert time.monotonic() - started < 2.0

    asyncio.run(run())


def test_a_holder_waiting_for_its_own_next_row_is_held_to_the_same_ceiling():
    # Waiters that hold bytes cannot hold each other past the ceiling
    async def run():
        pool = _pool(100, 1.0, wait=0.2)
        one, two = Holder('a'), Holder('b')
        assert pool.try_reserve(one, 50) and pool.try_reserve(two, 50)
        started = time.monotonic()
        first = asyncio.ensure_future(pool.reserve(one, 30, _later(60)))
        second = asyncio.ensure_future(pool.reserve(two, 30, _later(60)))
        assert await asyncio.wait_for(first, 5) is False and await asyncio.wait_for(second, 5) is False
        assert time.monotonic() - started < 2.0
        assert (one.held, two.held, pool.waiting()) == (50, 50, 0)

    asyncio.run(run())


def _release_later(pool: DoorMemory, hog: Holder, size: int, seconds: float) -> threading.Timer:
    """Give back ``size`` of what ``hog`` holds ``seconds`` from now, on a thread of its own (a holder settling)."""
    timer = threading.Timer(seconds, pool.release_some, args=(hog, size))
    timer.daemon = True
    timer.start()
    return timer


#: How long a wait in the ceiling tests below takes to be served. Every ceiling and bound there is a multiple of it,
#: with half a step between a wait that is served and one that is refused: a thread woken late on a loaded machine
#: (0.1 s and more seen in CI) must not decide which side a wait falls on
_STEP = 1.0


def test_one_operations_waits_share_one_ceiling_so_the_third_is_refused_when_it_runs_out():
    # Rule 3, per operation: a FETCH that reserves a row and then its parts waits at most the ceiling in all. Each
    # wait here would be served after one step; the ceiling of 2.5 steps covers two of them, and the third has half
    # a step left. A bound per call (the defect) served all three: 3 steps of waiting in one operation
    async def run():
        pool = _pool(100, 1.0, wait=2.5 * _STEP)
        hog = Holder('a')
        assert pool.try_reserve(hog, 100)
        op = Holder('b')
        pool.begin(op)
        results = []
        started = time.monotonic()
        for _ in range(3):
            _release_later(pool, hog, 10, _STEP)
            results.append(await pool.reserve(op, 10, _later(30)))
        took = time.monotonic() - started
        assert results == [True, True, False], results
        assert 2.25 * _STEP <= op.waited <= 3 * _STEP, op.waited
        assert took < 3.5 * _STEP, took
        assert op.limit == op.wait_limit == 'pool' and op.held == 20

    asyncio.run(run())


def test_the_mutation_pair_each_operation_gets_a_whole_ceiling_of_its_own():
    # Rule 3's reset: the door begins each operation, so what an earlier one waited never shortens the next. Two
    # operations each wait the whole ceiling of 1.5 steps (neither is refused at once); three operations of one
    # step's wait each are served
    async def run():
        pool = _pool(100, 1.0, wait=1.5 * _STEP)
        hog = Holder('a')
        assert pool.try_reserve(hog, 100)
        op = Holder('b')
        for _ in range(2):
            pool.begin(op)
            started = time.monotonic()
            assert not await pool.reserve(op, 10, _later(30))
            assert 1.25 * _STEP <= time.monotonic() - started < 5 * _STEP
            assert 1.25 * _STEP <= op.waited < 5 * _STEP
        pool = _pool(100, 1.0, wait=1.5 * _STEP)
        hog = Holder('a')
        assert pool.try_reserve(hog, 100)
        results = []
        for _ in range(3):
            pool.begin(op)
            assert op.waited == 0.0 and op.wait_limit is None
            _release_later(pool, hog, 10, _STEP)
            results.append(await pool.reserve(op, 10, _later(30)))
        assert results == [True, True, True], results

    asyncio.run(run())


def test_a_reservation_served_at_once_waits_nothing_and_a_wait_served_keeps_the_limit_that_held_it():
    async def run():
        pool = _pool(100, 0.5, wait=2.0)
        op = Holder('b', person='pb', owner='shared')
        pool.begin(op)
        assert await pool.reserve(op, 10, _later(5))
        assert op.waited == 0.0 and op.wait_limit is None
        # The owner's cap held by another org's caller of the same pipeline: the wait is the owner's, though served
        other = Holder('c', person='pc', owner='shared')
        assert pool.try_reserve(other, 40)
        _release_later(pool, other, 40, 0.1)
        assert await pool.reserve(op, 20, _later(5))
        assert op.waited >= 0.05 and op.wait_limit == 'owner'
        # A refusal is still the only thing that records Holder.limit (rule 8)
        assert op.limit is None
        pool.begin(op)
        assert op.waited == 0.0 and op.wait_limit is None

    asyncio.run(run())


def _thread_loop() -> asyncio.AbstractEventLoop:
    """An event loop running on a daemon thread of its own: a gate's thread."""
    loop = asyncio.new_event_loop()
    threading.Thread(target=loop.run_forever, name='test-gate-loop', daemon=True).start()
    return loop


def _bare_gate(pool: DoorMemory, holder: Holder, loop: asyncio.AbstractEventLoop) -> 'pg_gate.Gate':
    """A gate with no listener or upstream: its pool, its holder and its thread's loop."""
    gate = pg_gate.Gate.__new__(pg_gate.Gate)
    gate._memory = pool
    gate._holder = holder
    gate._loop = loop
    gate._runner = SimpleNamespace(dead=False)
    return gate


def test_a_gates_door_reservation_and_its_relays_waits_share_the_operations_ceiling():
    # The two reserve paths of one FETCH of a chunked row: the door's whole-row reservation (Gate.reserve, on the
    # door's thread) and the relay's part reservations once the row's credit ran out (Gate._reserve, on the gate's
    # loop). Each wait here is served after one step; with a ceiling of 2.5 steps the third, the door's again, is
    # refused
    loop = _thread_loop()
    try:
        pool = _pool(100, 1.0, wait=2.5 * _STEP)
        hog = Holder('a')
        assert pool.try_reserve(hog, 100)
        gate = _bare_gate(pool, Holder('b'), loop)
        gate.begin_operation()
        started = time.monotonic()
        _release_later(pool, hog, 10, _STEP)
        assert gate.reserve(10, _later(30)) is True
        _release_later(pool, hog, 10, _STEP)
        cycle = pg_gate._Cycle(10, 'keep', _later(30))
        assert asyncio.run_coroutine_threadsafe(gate._reserve(cycle, 10, lambda: None), loop).result(5) is True
        late = _release_later(pool, hog, 10, _STEP)
        assert gate.reserve(10, _later(30)) is False
        took = time.monotonic() - started
        assert took < 3.5 * _STEP, took
        assert 2.25 * _STEP <= gate.pool_waited() <= 3 * _STEP
        assert gate.wait_limit() == gate.memory_limit() == 'pool'
        # What the refused wait would have been served from comes back too late; the pool is full again
        late.join(5)
        assert pool.try_reserve(hog, 10)

        # The mutation pair: the door's next operation has a whole ceiling again, and a wait in it is served
        gate.begin_operation()
        assert gate.pool_waited() == 0.0
        _release_later(pool, hog, 10, _STEP)
        assert gate.reserve(10, _later(30)) is True
        assert 0.75 * _STEP <= gate.pool_waited() < 2.5 * _STEP
    finally:
        loop.call_soon_threadsafe(loop.stop)


def test_no_operation_is_ever_cancelled_for_memory():
    # Rule 4: a holder idle for ever keeps what it holds, however many wait and however long; each waiter's wait
    # ends at the ceiling, refused, and nothing of the idle holder is taken, ended or settled to serve it. A pool
    # that reclaimed from an idle or the largest holder to serve a waiter would serve these waiters and fail here
    async def run():
        pool = _pool(100, 1.0, wait=0.2)
        idle = Holder('a')
        assert pool.try_reserve(idle, 100)
        started = time.monotonic()
        waiters = [Holder(f'w{index}') for index in range(5)]
        results = await asyncio.gather(*(pool.reserve(waiter, 10, _later(30)) for waiter in waiters))
        assert results == [False] * 5 and all(waiter.held == 0 for waiter in waiters)
        assert 0.15 <= time.monotonic() - started < 2.0
        assert idle.held == 100 and not idle.dead and pool.held('a') == 100 == pool.used
        # Still its own, all of it: what it gives back is what it held, and it may reserve again
        assert pool.release(idle) == 100 and pool.try_reserve(idle, 10)

    asyncio.run(run())


# ==== Rule 7: the stated limit, told to the operator =============================


def test_a_wait_the_full_pool_ended_is_told_once_naming_the_holding_orgs(caplog):
    caplog.set_level(logging.WARNING, logger=memory_module.__name__)

    async def run():
        pool = _pool(100, 0.5, wait=0.1)
        assert pool.try_reserve(Holder('org-big', person='p1', owner='o1'), 50)
        assert pool.try_reserve(Holder('org-mid', person='p2', owner='o2'), 30)
        assert pool.try_reserve(Holder('org-small', person='p3', owner='o3'), 20)
        assert not await pool.reserve(Holder('org-w', person='pw', owner='ow'), 40, _later(5))
        # The same org again within the minute: not told again
        assert not await pool.reserve(Holder('org-w', person='pw', owner='ow'), 40, _later(5))

    asyncio.run(run())
    messages = _ops(caplog)
    assert len(messages) == 1
    text = messages[0]
    for word in ('org-w', 'org-big', 'org-mid', 'org-small', '100', 'RR_DOORS_MEMORY_BYTES'):
        assert word in text, word
    assert text.index('org-big') < text.index('org-mid') < text.index('org-small')


def test_the_mutation_pair_a_wait_its_own_cap_ended_is_not_told(caplog):
    caplog.set_level(logging.WARNING, logger=memory_module.__name__)

    async def run():
        pool = _pool(100, 0.25, wait=0.1)
        holder = Holder('org-a', person='pa', owner='oa')
        assert pool.try_reserve(holder, 25)
        assert not await pool.reserve(holder, 10, _later(5))

    asyncio.run(run())
    assert _ops(caplog) == []


def test_the_ops_message_is_rate_bound_in_all(caplog):
    caplog.set_level(logging.WARNING, logger=memory_module.__name__)

    async def run():
        pool = _pool(100, 1.0, wait=0.01)
        assert pool.try_reserve(Holder('holder'), 100)
        for index in range(OPS_PER_MINUTE + 5):
            assert not await pool.reserve(Holder(f'org-{index}'), 10, _later(5))

    asyncio.run(run())
    assert len(_ops(caplog)) == OPS_PER_MINUTE


# ==== Parked pages (under all three parties) =====================================


def test_parked_pages_reserve_at_once_or_not_at_all_and_give_their_bytes_back():
    pool = _pool(100)
    assert pool.reserve_parked('a', 60, person='p', owner='o')
    assert (pool.held('a'), pool.held(person='p'), pool.held(owner='o')) == (60, 60, 60)
    assert not pool.reserve_parked('a', 50, person='p', owner='o')
    pool.release_parked('a', 60, person='p', owner='o')
    assert (pool.used, pool.held(person='p'), pool.held(owner='o')) == (0, 0, 0)
    # The mutation pair: once there is room, they are kept
    assert pool.reserve_parked('a', 50, person='p', owner='o')


@pytest.mark.parametrize('dimension', ['party', 'person', 'owner'])
def test_parked_pages_keep_to_each_partys_cap(dimension):
    pool = _pool(100, 0.25)
    shared = {'party': ('org', 'p1', 'o1', 'org', 'p2', 'o2'), 'person': ('a', 'p', 'o1', 'b', 'p', 'o2')}.get(
        dimension, ('a', 'p1', 'o', 'b', 'p2', 'o')
    )
    assert pool.try_reserve(Holder(shared[0], person=shared[1], owner=shared[2]), 20)
    assert not pool.reserve_parked(shared[3], 10, person=shared[4], owner=shared[5])
    # The mutation pair: pages of three other parties are kept
    assert pool.reserve_parked('c', 10, person='pc', owner='oc')


# ==== Rule 9: a small request always gets in =====================================


def test_the_request_reserve_takes_small_frames_beside_a_full_pool_and_keeps_each_org_to_its_part():
    from ai.egress.doors.memory import REQUEST_RESERVE_BYTES, REQUEST_RESERVE_FRAME_BYTES, REQUEST_RESERVE_SHARE

    pool = _pool(100)
    assert pool.try_reserve(Holder('hog'), 100) and not pool.reserve_parked('a', 1)
    # The pool full, a small frame still gets in, beside the pool: the pool's count is untouched
    assert pool.reserve_request('a', 5000)
    assert (pool.used, pool.request_reserve_used) == (100, 5000)
    # A frame larger than one may take is refused whatever is free
    assert not pool.reserve_request('b', REQUEST_RESERVE_FRAME_BYTES + 1)
    # One org holds at most its part of the reserve; the mutation pair: another org still gets in
    part = int(REQUEST_RESERVE_BYTES * REQUEST_RESERVE_SHARE)
    taken = 5000
    while taken + REQUEST_RESERVE_FRAME_BYTES <= part:
        assert pool.reserve_request('a', REQUEST_RESERVE_FRAME_BYTES)
        taken += REQUEST_RESERVE_FRAME_BYTES
    assert not pool.reserve_request('a', part - taken + 1)
    assert pool.reserve_request('b', REQUEST_RESERVE_FRAME_BYTES)
    # Given back, the reserve is empty again
    pool.release_request('a', taken)
    pool.release_request('b', REQUEST_RESERVE_FRAME_BYTES)
    assert pool.request_reserve_used == 0 and pool._reserve_orgs == {}


def test_the_request_reserve_is_bounded_in_all_whatever_the_count_of_orgs():
    from ai.egress.doors.memory import REQUEST_RESERVE_BYTES, REQUEST_RESERVE_FRAME_BYTES

    pool = _pool(100)
    granted = 0
    for org in range(REQUEST_RESERVE_BYTES // REQUEST_RESERVE_FRAME_BYTES + 8):
        granted += pool.reserve_request(f'org-{org}', REQUEST_RESERVE_FRAME_BYTES)
    assert granted == REQUEST_RESERVE_BYTES // REQUEST_RESERVE_FRAME_BYTES
    assert pool.request_reserve_used == REQUEST_RESERVE_BYTES


# ==== Rule 5: a short pool sweeps expired pages first ============================


def test_a_short_reserve_drops_expired_pages_before_it_waits():
    async def run():
        pool = _pool(100, 1.0)
        calls: List[str] = []
        assert pool.try_reserve(Holder('a'), 50) and pool.reserve_parked('p', 50)

        def sweep() -> None:
            # The listener's sweep: the page is past PAGE_TTL, so its bytes go back
            calls.append('swept')
            pool.release_parked('p', 50)

        pool.on_short = sweep
        started = time.monotonic()
        assert await pool.reserve(Holder('b'), 40, _later(5))
        # Served at once from what the sweep gave back: nobody waited
        assert time.monotonic() - started < 0.5
        assert calls == ['swept'] and pool.held('p') == 0

    asyncio.run(run())


def test_the_sweep_runs_on_the_executor_given_never_the_loops_default():
    # LOW: the gate passes its own daemon threads; the loop's default executor is never used
    async def run():
        pool = _pool(100, 1.0)
        assert pool.reserve_parked('p', 100)
        threads: List[str] = []

        def sweep() -> None:
            threads.append(threading.current_thread().name)
            pool.release_parked('p', 100)

        pool.on_short = sweep
        own = concurrent.futures.ThreadPoolExecutor(1, thread_name_prefix='gate-own')
        loop = asyncio.get_running_loop()
        loop.set_default_executor(concurrent.futures.ThreadPoolExecutor(1, thread_name_prefix='loop-default'))
        try:
            assert await pool.reserve(Holder('b'), 40, _later(5), executor=own)
        finally:
            own.shutdown(wait=False)
        assert len(threads) == 1 and threads[0].startswith('gate-own')

    asyncio.run(run())


def test_the_gate_passes_its_own_daemon_threads_to_the_pool():
    calls = []

    class Recorder(DoorMemory):
        async def reserve(self, holder, size, deadline, *, executor=None):
            calls.append(executor)
            return True

    pool = Recorder(100, 1.0)
    gate = pg_gate.Gate.__new__(pg_gate.Gate)
    gate._memory = pool
    gate._holder = Holder('a')
    pool.try_reserve(Holder('full'), 100)
    cycle = pg_gate._Cycle(10, 'keep', _later(5))
    assert asyncio.run(gate._reserve(cycle, 10, lambda: None))
    assert calls == [pg_gate._EXECUTOR]


def test_a_short_reserve_leaves_an_unexpired_page_untouched():
    # The mutation pair: a sweep that finds nothing expired gives nothing back, and the wait goes on as before
    async def run():
        pool = _pool(100, 1.0, wait=0.3)
        calls: List[str] = []
        assert pool.reserve_parked('p', 100)
        pool.on_short = lambda: calls.append('swept')
        assert not await pool.reserve(Holder('b'), 40, _later(5))
        assert calls == ['swept'] and pool.held('p') == 100

    asyncio.run(run())


def test_parked_pages_about_to_be_refused_sweep_first():
    pool = _pool(100)
    assert pool.reserve_parked('old', 80)
    pool.on_short = lambda: pool.release_parked('old', 80)
    assert pool.reserve_parked('new', 50) and pool.held('old') == 0
    # The mutation pair: nothing expired, nothing given back, refused
    other = _pool(100)
    assert other.reserve_parked('old', 80)
    other.on_short = lambda: None
    assert not other.reserve_parked('new', 50) and other.held('old') == 80


def test_the_sweep_on_a_short_pool_runs_at_most_once_a_second():
    pool = _pool(100)
    calls: List[str] = []
    assert pool.reserve_parked('old', 100)
    pool.on_short = lambda: calls.append('swept')
    assert not pool.reserve_parked('new', 10)
    assert not pool.reserve_parked('new', 10)
    assert calls == ['swept']
    time.sleep(memory_module.SHORT_SWEEP_SECONDS + 0.05)
    assert not pool.reserve_parked('new', 10)
    assert calls == ['swept', 'swept']


def test_a_failing_sweep_never_fails_the_reservation():
    pool = _pool(100)
    assert pool.reserve_parked('old', 100)

    def broken() -> None:
        raise RuntimeError('the listener is gone')

    pool.on_short = broken
    assert not pool.reserve_parked('new', 10)


# ==== Settling to what is held ===================================================


def test_release_some_and_settle_give_back_part_never_below_zero_and_never_raise():
    pool = _pool()
    holder = Holder('a', person='p', owner='o')
    assert pool.try_reserve(holder, 60)
    assert pool.release_some(holder, 20) == 20 and (holder.held, pool.held('a'), pool.used) == (40, 40, 40)
    assert pool.release_some(holder, 100) == 40 and (holder.held, pool.held('a'), pool.used) == (0, 0, 0)
    assert pool.release_some(holder, 5) == 0 and holder.held == 0
    assert pool.try_reserve(holder, 50)
    # settle lowers to what is held, never raises it
    assert pool.settle(holder, 80) == 0 and holder.held == 50 and pool.used == 50
    assert pool.settle(holder, 20) == 30 and (holder.held, pool.held(person='p'), pool.held(owner='o')) == (20, 20, 20)
    assert pool.settle(holder, -5) == 20 and (holder.held, pool.used) == (0, 0)


def test_what_settle_gives_back_serves_a_waiter():
    async def run():
        pool = _pool()
        blocker = Holder('a')
        assert pool.try_reserve(blocker, 100)
        waiter = Holder('b')
        task = asyncio.ensure_future(pool.reserve(waiter, 30, _later(5)))
        await asyncio.sleep(0.05)
        assert not task.done()
        assert pool.settle(blocker, 70) == 30
        assert await asyncio.wait_for(task, 2) and waiter.held == 30 and pool.used == 100

    asyncio.run(run())


# ==== Rule 6: an ended holder ====================================================


def test_ending_a_holder_whose_waiter_is_queued_grants_it_nothing_and_it_holds_nothing():
    async def run():
        pool = _pool()
        gate, other = Holder('a'), Holder('b')
        assert pool.try_reserve(gate, 60) and pool.try_reserve(other, 40)
        # The gate's pump waits for 30 more; then the gate ends
        task = asyncio.ensure_future(pool.reserve(gate, 30, _later(5)))
        await asyncio.sleep(0.05)
        assert not task.done() and pool.waiting() == 1
        assert pool.end(gate) == 60
        # Its own waiter was not served from the 60 it gave back: it holds nothing, and its wait ends False
        assert await asyncio.wait_for(task, 2) is False
        assert (gate.held, pool.held('a'), pool.used, pool.waiting()) == (0, 0, 40, 0)
        # Nothing is granted to it later either, whatever frees
        pool.release(other)
        assert pool.used == 0 and gate.held == 0
        assert not pool.try_reserve(gate, 10)
        assert await pool.reserve(gate, 10, _later(1)) is False and gate.held == 0
        # Idempotent
        assert pool.end(gate) == 0 and pool.used == 0

    asyncio.run(run())


def test_the_mutation_pair_release_leaves_a_holders_own_waiter_to_be_served():
    # Release is not an end: the same holder's waiter still in the queue is served from what it frees
    async def run():
        pool = _pool()
        gate, other = Holder('a'), Holder('b')
        assert pool.try_reserve(gate, 60) and pool.try_reserve(other, 40)
        task = asyncio.ensure_future(pool.reserve(gate, 30, _later(5)))
        await asyncio.sleep(0.05)
        assert pool.release(gate) == 60
        assert await asyncio.wait_for(task, 2) is True and gate.held == 30

    asyncio.run(run())


def test_a_waiter_on_a_closed_loop_is_never_granted_and_nothing_leaks():
    pool = _pool()
    blocker = Holder('a')
    assert pool.try_reserve(blocker, 100)
    gone = Holder('b')
    other = asyncio.new_event_loop()
    # A waiter queued on a loop that then closes (a gate thread's loop that died)
    other.create_task(pool.reserve(gone, 30, _later(30)))
    other.run_until_complete(asyncio.sleep(0.05))
    assert pool.waiting() == 1
    other.close()
    pool.release(blocker)
    assert (gone.held, pool.held('b'), pool.used, pool.waiting()) == (0, 0, 0, 0)


# ==== A gate loop that stopped ===================================================


def _stopped_loop() -> asyncio.AbstractEventLoop:
    """A loop that ran and stopped, never closed: what a gate thread's loop is once run_forever raised."""
    loop = asyncio.new_event_loop()
    loop.run_until_complete(asyncio.sleep(0))
    assert not loop.is_running() and not loop.is_closed()
    return loop


def _closable_gate(pool: DoorMemory, holder: Holder, loop: asyncio.AbstractEventLoop, runner: object) -> 'pg_gate.Gate':
    """A bare gate with what its close and its death touch: no sockets, no listener."""
    gate = _bare_gate(pool, holder, loop)
    gate._runner = runner
    gate._ended = False
    gate.alive = True
    gate._closing = False
    gate._token = b't'
    gate._config = None
    gate._down_writer = gate._up_writer = None
    gate._strangers = {}
    gate._listen_sock = None
    return gate


def _on_thread(fn) -> tuple:
    """Run ``fn`` on a daemon thread for at most 5 s: (whether it returned, its result, the seconds it took)."""
    out: list = []

    def run() -> None:
        started = time.monotonic()
        out.append(fn())
        out.append(time.monotonic() - started)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(5)
    return (True, out[0], out[1]) if len(out) == 2 else (False, None, None)


@pytest.mark.timeout(30)
def test_a_reservation_on_a_stopped_gate_loop_is_refused_at_once_and_never_hangs():
    # Failing first: the loop stopped (run_forever raised) and was never closed, its runner not yet marked dead. The
    # wait queued on it never ran and nothing raised: the door thread blocked for ever on future.result()
    pool = _pool(100, 1.0, wait=5.0)
    assert pool.try_reserve(Holder('a'), 100)
    gate = _bare_gate(pool, Holder('b'), _stopped_loop())
    returned, granted, took = _on_thread(lambda: gate.reserve(10, _later(30)))
    assert returned, 'Gate.reserve hung on a stopped loop'
    assert granted is False and took < 1.0, took
    assert gate._holder.held == 0 and pool.waiting() == 0
    # The mutation pair: a reservation that fits is granted at once, whatever the loop
    free = _pool(100, 1.0, wait=5.0)
    assert _bare_gate(free, Holder('c'), _stopped_loop()).reserve(10, _later(30)) is True
    assert free.held('c') == 10


@pytest.mark.timeout(30)
def test_a_reservation_the_gate_loop_never_answers_is_refused_at_its_bound_and_never_granted_later():
    # The loop runs but answers nothing (a callback holds its thread): the door thread waits the wait's own bound
    # and RESERVE_GRACE, then the wait is cancelled; the loop, once free, grants nothing to it
    loop = _thread_loop()
    held = threading.Event()
    loop.call_soon_threadsafe(held.wait, 10)
    try:
        pool = _pool(100, 1.0, wait=5.0)
        hog = Holder('a')
        assert pool.try_reserve(hog, 100)
        gate = _bare_gate(pool, Holder('b'), loop)
        returned, granted, took = _on_thread(lambda: gate.reserve(10, _later(0.3)))
        assert returned, 'Gate.reserve outlived its bound on a loop that never answered'
        assert granted is False and 0.25 <= took < 0.3 + pg_gate.RESERVE_GRACE + 1.0, took
        # The loop, freed, runs the wait and its cancel: out of the line, so the bytes freed after serve no one
        held.set()
        time.sleep(0.2)
        assert pool.waiting() == 0
        pool.release(hog)
        time.sleep(0.1)
        assert gate._holder.held == 0 and pool.waiting() == 0 and pool.used == 0
    finally:
        held.set()
        loop.call_soon_threadsafe(loop.stop)


def test_closing_a_gate_on_a_stopped_loop_gives_its_bytes_back_on_the_calling_thread():
    # Failing first: close() queued _let_go on the stopped loop (call_soon_threadsafe raises nothing there) and it never
    # ran
    pool = _pool(100)
    holder = Holder('b')
    assert pool.try_reserve(holder, 40)
    gate = _closable_gate(pool, holder, _stopped_loop(), SimpleNamespace(dead=False))
    gate.close()
    assert (holder.held, pool.held('b'), pool.used) == (0, 0, 0) and holder.dead


@pytest.mark.timeout(30)
def test_a_gate_closed_just_before_its_loop_dies_gives_its_bytes_back():
    # The race: close() found the loop running and queued _let_go; the loop then died before running it, and its
    # thread ended every gate keeping what it held for a door that had already let it go: never given back
    pool = _pool(100)
    holder = Holder('b')
    assert pool.try_reserve(holder, 40)
    runner = pg_gate._Runner()
    gate = _closable_gate(pool, holder, runner.loop, runner)
    runner.add(gate)
    held = threading.Event()

    def die() -> None:
        raise SystemExit('the loop dies')

    runner.loop.call_soon_threadsafe(held.wait, 10)
    runner.loop.call_soon_threadsafe(die)
    gate.close()
    held.set()
    runner.thread.join(5)
    assert runner.dead and not runner.thread.is_alive()
    assert (holder.held, pool.held('b'), pool.used) == (0, 0, 0)

    # The mutation pair: a gate its door has not closed keeps what it holds for its door when the loop dies
    other_pool = _pool(100)
    kept = Holder('c')
    assert other_pool.try_reserve(kept, 40)
    other = pg_gate._Runner()
    still = _closable_gate(other_pool, kept, other.loop, other)
    other.add(still)
    other.loop.call_soon_threadsafe(die)
    other.thread.join(5)
    assert other.dead and kept.held == 40 and other_pool.used == 40
    still.close()
    assert (kept.held, other_pool.used) == (0, 0)


# ==== The arm's clamp ============================================================


def test_the_clamp_keeps_one_operation_under_its_cap():
    pool = _pool(300, 0.5)
    holder = Holder('a')
    assert pool.arm_ceiling(holder) == 50
    assert pool.try_reserve(holder, 60)
    assert pool.arm_ceiling(holder) == 30
    # The mutation pair: with the defaults the clamp lowers no budget of 1.5 x the reply cap
    assert DoorMemory().arm_ceiling(Holder('b')) >= int(1.5 * MAX_RESULT_BYTES)


def test_with_the_defaults_the_cap_is_independent_of_other_holders():
    # Against the stated 512 MiB, not pool.cap (comparing with pool.cap holds whatever cap does): four
    # other orgs hold 1.6 GiB of the 2 GiB, and a's cap and arm ceiling are what they are on an empty pool
    mib = 1024 * 1024
    pool = DoorMemory()
    for index in range(4):
        assert pool.try_reserve(Holder(f'org-{index}', person=f'p{index}', owner=f'o{index}'), 400 * mib)
    assert pool.used == 1600 * mib
    a = Holder('a', person='pa', owner='oa')
    assert pool.cap == 512 * mib and pool.arm_ceiling(a) == 512 * mib // 3
    # The mutation pair: a's own holding lowers its ceiling, and nothing else does
    assert pool.try_reserve(a, 128 * mib)
    assert pool.arm_ceiling(a) == 384 * mib // 3


# ==== Threads: the production path ===============================================


def test_a_release_on_another_thread_wakes_a_waiter_on_its_loop_at_once():
    # The door settles and releases on its worker thread while the gate's pump waits on the gate's loop: the wake
    # goes through the loop's own thread-safe call, so the loop wakes now, not at the wait's timeout
    async def run():
        pool = _pool(100, 1.0, wait=5.0)
        blocker, waiter = Holder('a'), Holder('b')
        assert pool.try_reserve(blocker, 100)
        task = asyncio.ensure_future(pool.reserve(waiter, 40, _later(30)))
        await asyncio.sleep(0.05)
        assert not task.done()

        def door_worker() -> None:
            # A moment later, so the loop is asleep in its wait when the release comes
            time.sleep(0.2)
            pool.release(blocker)

        started = time.monotonic()
        worker = threading.Thread(target=door_worker)
        worker.start()
        assert await asyncio.wait_for(task, 4) is True
        assert time.monotonic() - started < 1.0 and waiter.held == 40
        worker.join(2)

    asyncio.run(run())


def test_the_caps_hold_under_real_thread_contention():
    # Eight threads, each with its own loop (as gate threads are), reserve and release under one org at once; their
    # waits are woken from each other's threads. The org never holds past its cap
    pool = _pool(1000, 0.1, wait=0.5)
    cap, size = pool.cap, 30
    errors: List[BaseException] = []
    peaks: List[int] = []
    grants: List[int] = []
    start = threading.Barrier(8)

    def work(index: int) -> None:
        async def run() -> None:
            holder = Holder('org-a', person=f'p{index}', owner=f'o{index}')
            peak = granted = 0
            for _ in range(150):
                if pool.try_reserve(holder, size) or await pool.reserve(holder, size, _later(5)):
                    granted += 1
                    peak = max(peak, pool.held('org-a'))
                    # Held a moment, so another thread's grant meets it
                    time.sleep(0.0005)
                    peak = max(peak, pool.held('org-a'))
                pool.release(holder)
            peaks.append(peak)
            grants.append(granted)

        start.wait()
        try:
            asyncio.run(run())
        except BaseException as error:  # noqa: BLE001 - reported below
            errors.append(error)

    threads = [threading.Thread(target=work, args=(index,)) for index in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    assert errors == [] and len(peaks) == 8
    assert max(peaks) <= cap and sum(grants) >= 8 * 150 // 2
    assert (pool.used, pool.waiting(), pool.held('org-a')) == (0, 0, 0)


def test_a_cancel_after_its_grant_leaves_the_bytes_on_the_holder_for_release_to_find():
    async def run():
        pool = _pool()
        blocker, holder = Holder('a'), Holder('b')
        assert pool.try_reserve(blocker, 100)
        task = asyncio.ensure_future(pool.reserve(holder, 40, _later(5)))
        await asyncio.sleep(0.05)
        assert pool.waiting() == 1
        # Granted (its wake only scheduled), then cancelled before its task runs again
        pool.release(blocker)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        # The grant stands, counted once and on the holder, out of the queue: release finds all of it
        assert (holder.held, pool.held('b'), pool.used, pool.waiting()) == (40, 40, 40, 0)
        assert pool.release(holder) == 40 and (pool.used, pool.held('b')) == (0, 0)

    asyncio.run(run())


def test_the_mutation_pair_a_cancel_before_its_grant_takes_nothing_and_leaves_the_queue():
    async def run():
        pool = _pool()
        blocker, holder = Holder('a'), Holder('b')
        assert pool.try_reserve(blocker, 100)
        task = asyncio.ensure_future(pool.reserve(holder, 40, _later(5)))
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert pool.waiting() == 0
        pool.release(blocker)
        assert (holder.held, pool.used) == (0, 0)

    asyncio.run(run())


def test_a_pumps_wait_ends_at_its_bound_while_every_gate_thread_is_parked_in_a_lookup(monkeypatch):
    # The gate's threads also run getaddrinfo and SCRAM's PBKDF2. With every one parked in a lookup
    # that does not answer, a short pool's sweep queued behind them must not hold the pump past its bound
    threads = pg_gate._DaemonExecutor(2, 'parked-gate')
    monkeypatch.setattr(pg_gate, '_EXECUTOR', threads)
    let_go = threading.Event()
    parked: List[str] = []

    def lookup(host: str, port: int) -> list:
        # getaddrinfo's stand-in: a resolver that does not answer until let go
        parked.append(host)
        let_go.wait(30)
        return []

    for _ in range(2):
        threads.submit(lookup, 'slow.example', 5432)
    until = time.monotonic() + 5
    while len(parked) < 2 and time.monotonic() < until:
        time.sleep(0.01)
    assert len(parked) == 2

    pool = _pool(100, 1.0, wait=0.3)
    assert pool.try_reserve(Holder('a'), 100)
    swept: List[str] = []
    pool.on_short = lambda: swept.append('swept')
    gate = pg_gate.Gate.__new__(pg_gate.Gate)
    gate._memory = pool
    gate._holder = Holder('b')
    # The lookups are let go after 3 s: a pump that waited for the sweep would come back then, past its bound
    timer = threading.Timer(3.0, let_go.set)
    timer.start()
    try:
        started = time.monotonic()
        assert asyncio.run(gate._reserve(pg_gate._Cycle(10, 'keep', _later(30)), 10, lambda: None)) is False
        assert 0.25 <= time.monotonic() - started < 2.0
        assert swept == [] and pool.waiting() == 0 and gate._holder.held == 0
    finally:
        let_go.set()
        timer.cancel()
    # The mutation pair: once a thread is free, the sweep queued behind the lookups runs, once
    until = time.monotonic() + 5
    while not swept and time.monotonic() < until:
        time.sleep(0.01)
    assert swept == ['swept']


def test_the_sweep_a_waiter_queued_serves_it_in_line():
    # Rule 5 with the gate's threads: the waiter queues first, and the bytes the sweep gives back serve it
    async def run():
        pool = _pool(100, 1.0, wait=2.0)
        assert pool.reserve_parked('p', 100)
        order: List[str] = []

        def sweep() -> None:
            order.append(f'swept with {pool.waiting()} waiting')
            pool.release_parked('p', 100)

        pool.on_short = sweep
        threads = pg_gate._DaemonExecutor(1, 'sweep-gate')
        started = time.monotonic()
        assert await pool.reserve(Holder('b'), 40, _later(5), executor=threads)
        assert time.monotonic() - started < 1.0 and order == ['swept with 1 waiting']

    asyncio.run(run())


# ==== Which limit held a refused reservation (the words a refusal names) =========


def _held_by(limit: str) -> tuple:
    """
    A pool of 100 (each party capped at 25) and a holder whose request of 10 the named limit refuses, and no other.

    ``owner``, ``org`` and ``person``: another holder sharing that one party holds 20 of its 25; ``pool``: four
    holders of other parties hold the whole pool, each within its cap. ``owner+org+person`` and ``org+person``:
    the holder shares those parties with one holding 20, so the order the limits are named in decides.
    """
    pool = _pool(100, 0.25, wait=0.05)
    others = {
        'owner': [Holder('org-1', person='user/1', owner='team/t')],
        'org': [Holder('org-a', person='user/1', owner='owner/1')],
        'person': [Holder('org-1', person='user/u', owner='owner/1')],
        'owner+org+person': [Holder('org-a', person='user/u', owner='team/t')],
        'org+person': [Holder('org-a', person='user/u', owner='owner/1')],
        'pool': [Holder(f'org-{n}', person=f'user/{n}', owner=f'owner/{n}') for n in range(4)],
    }[limit]
    for other in others:
        assert pool.try_reserve(other, 25 if limit == 'pool' else 20)
    holder = {
        'owner': Holder('org-2', person='user/2', owner='team/t'),
        'org': Holder('org-a', person='user/2', owner='owner/2'),
        'person': Holder('org-2', person='user/u', owner='owner/2'),
        'owner+org+person': Holder('org-a', person='user/u', owner='team/t'),
        'org+person': Holder('org-a', person='user/u', owner='owner/2'),
        'pool': Holder('org-w', person='user/w', owner='owner/w'),
    }[limit]
    return pool, holder


#: Each case, and the limit a refusal of it records: the owner first, then the org, then the person, else the pool.
_LIMIT_CASES = [
    ('owner', 'owner'),
    ('org', 'org'),
    ('person', 'person'),
    ('pool', 'pool'),
    ('owner+org+person', 'owner'),
    ('org+person', 'org'),
]


def test_a_holder_records_no_limit_until_a_reservation_of_it_is_refused():
    pool = _pool(100, 0.25)
    holder = Holder('org-a', person='user/a', owner='owner/a')
    assert holder.limit is None
    assert pool.try_reserve(holder, 10)
    assert holder.limit is None


@pytest.mark.parametrize('case, limit', _LIMIT_CASES)
def test_a_refused_try_reserve_records_the_limit_that_held_it(case, limit):
    pool, holder = _held_by(case)
    assert not pool.try_reserve(holder, 10)
    assert holder.limit == limit
    # The mutation pair: a request the limit leaves room for is granted (none for the full pool)
    if case != 'pool':
        assert pool.try_reserve(Holder(holder.party, person=holder.person, owner=holder.owner), 5)


@pytest.mark.parametrize('case, limit', _LIMIT_CASES)
def test_a_reserve_that_ends_at_its_bound_records_the_limit_that_held_it(case, limit):
    async def run():
        pool, holder = _held_by(case)
        assert not await pool.reserve(holder, 10, _later(5))
        assert holder.limit == limit and holder.held == 0
        assert pool.limit_of(holder.party, 10, person=holder.person, owner=holder.owner) == limit

    asyncio.run(run())


def test_a_holder_ended_while_it_waits_records_no_limit():
    async def run():
        pool, holder = _held_by('owner')
        waiting = asyncio.ensure_future(pool.reserve(holder, 10, _later(5)))
        await asyncio.sleep(0.01)
        pool.end(holder)
        assert await asyncio.wait_for(waiting, 2) is False
        assert holder.limit is None

    asyncio.run(run())


def test_a_waiter_held_behind_an_earlier_waiter_of_its_own_org_records_the_pool():
    # Rule 2: e's 5 fits the pool and its caps, but d (its own org), ahead of it, does not fit the pool: e waits
    # behind d for the pool, never for a cap of its own
    async def run():
        pool = _pool(100, 0.5, wait=0.5)
        assert pool.try_reserve(Holder('b', person='pb', owner='ob'), 45)
        assert pool.try_reserve(Holder('c', person='pc', owner='oc'), 45)
        d = Holder('d', person='pd', owner='od')
        ahead = asyncio.ensure_future(pool.reserve(d, 20, _later(5)))
        await asyncio.sleep(0.02)
        e = Holder('d', person='pe', owner='oe')
        assert not pool.try_reserve(e, 5)
        assert e.limit == 'pool'
        e.limit = None
        # Its own wait ends before d's, so d never leaves the line in front of it first
        assert not await pool.reserve(e, 5, _later(0.1))
        assert e.limit == 'pool'
        assert await asyncio.wait_for(ahead, 2) is False
        assert d.limit == 'pool'
        # The mutation pair: one of another org, person and owner is served at once from the same free 10
        assert pool.try_reserve(Holder('x', person='px', owner='ox'), 5)

    asyncio.run(run())


def test_a_cap_that_is_the_whole_pool_names_the_pool():
    # The single-tenant edition (or a share of 1): no party has a share smaller than the server's, so a refusal
    # names the server's memory even when one owner holds all of it
    pool = _pool(100, 1.0, wait=0.05)
    assert pool.try_reserve(Holder('org-a', person='user/a', owner='team/t'), 95)
    holder = Holder('org-a', person='user/a', owner='team/t')
    assert not pool.try_reserve(holder, 10)
    assert holder.limit == 'pool'
    # The mutation pair: the same holdings under a quarter's share name the owner
    shared = _pool(400, 0.25, wait=0.05)
    assert shared.try_reserve(Holder('org-a', person='user/a', owner='team/t'), 95)
    holder = Holder('org-a', person='user/a', owner='team/t')
    assert not shared.try_reserve(holder, 10)
    assert holder.limit == 'owner'


def test_parked_pages_larger_than_the_pool_name_the_pool():
    # Parked pages are never held to the cap: pages the pool itself could never hold name the pool, not a share
    pool = _pool(100, 0.25)
    assert not pool.reserve_parked('org-a', 101, person='user/a', owner='team/t')
    assert pool.limit_of('org-a', 101, person='user/a', owner='team/t') == 'pool'
    # The mutation pair: pages over the owner's share but within the pool name the owner
    assert pool.limit_of('org-a', 30, person='user/a', owner='team/t') == 'owner'


def test_the_ops_message_still_comes_only_for_a_wait_its_own_caps_allowed(caplog):
    # Rule 7 unchanged by rule 8: a cap of the whole pool that held a wait is still the cap working, never told
    caplog.set_level(logging.WARNING, logger=memory_module.__name__)

    async def run():
        pool = _pool(100, 1.0, wait=0.05)
        holder = Holder('org-a', person='pa', owner='oa')
        assert pool.try_reserve(holder, 100)
        assert not await pool.reserve(holder, 10, _later(5))
        assert holder.limit == 'pool'

    asyncio.run(run())
    assert _ops(caplog) == []


@pytest.mark.parametrize('case, limit', _LIMIT_CASES)
def test_parked_pages_refused_are_told_the_limit_that_held_them(case, limit):
    pool, holder = _held_by(case)
    assert not pool.reserve_parked(holder.party, 10, person=holder.person, owner=holder.owner)
    assert pool.limit_of(holder.party, 10, person=holder.person, owner=holder.owner) == limit
