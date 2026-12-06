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
Doors Audit: one door operation waits in the byte pool's line at most ``RR_DOORS_POOL_WAIT`` seconds in all (Round 4).

On a full pool at its floor (:data:`~ai.egress.doors.memory.MIN_MEMORY_BYTES`,
what ``RR_DOORS_MEMORY_BYTES=1`` is raised to), seven of eleven callers the
pool could not serve were told "The statement ran longer than its 30 s timeout
and was cancelled": one FETCH of a chunked row reserved the row whole at its
first part (the door's ``Gate.reserve``) and its parts once the row's prepaid
credit ran out (the relay's ``Gate._reserve``), each wait bounded by the
ceiling on its own, so the statement spent its time in the pool's line until
its own timeout cut it.

Here the pool is the floor's, a pool of the test's own (``pg_gate.MEMORY``
stood in for), its wait shortened to the least ``RR_DOORS_POOL_WAIT`` takes.
A crowd of other orgs keeps it full (:class:`_Crowd`): whenever nothing
waits, they take what is free; a waiter that has waited
:data:`_SERVE_AFTER` seconds is served by one of them giving back just what
it asked for. So each wait of the door's operation is served after
:data:`_SERVE_AFTER` seconds, until the operation's ceiling runs out.

- A chunked row's FETCH: two waits are served, the next is refused when the
  ceiling runs out; the waits come to the ceiling, never more, and the node is
  told the memory refusal naming the pool (class ``memory``), never the
  statement's timeout. With a bound per wait (the defect) every wait is
  served, and the fetch runs into its own timeout.
- A statement whose rows waited and which then ran past its own timeout: the
  memory refusal naming the limit that held the wait, of the timeout's kind,
  in words that still say what happened to the statement or the cursor.

Live: ``RR_TEST_PG_DSN``; skipped without it.
"""

from __future__ import annotations

import os
import threading
import time
from typing import Any, Iterator, List, Optional, Tuple

import pytest

from ai.egress.doors import pg_gate
from ai.egress.doors.backend import KIND_CURSOR_GONE, MAX_TIMEOUT, DoorMemoryFailure, DoorQueryFailure
from ai.egress.doors.database import _CURSOR_FAILED, DatabaseBackend, _memory_words, _timeout_words
from ai.egress.doors.memory import (
    DEFAULT_ORG_SHARE,
    LIMIT_POOL,
    MIN_MEMORY_BYTES,
    POOL_WAIT_RANGE_SECONDS,
    DoorMemory,
    Holder,
    fit_share,
)
from ai.egress.doors.targets import Target

PG_DSN = os.environ.get('RR_TEST_PG_DSN')

#: The module's tests replace the gate's pool for their door: one worker runs them, one at a time.
pytestmark = [
    pytest.mark.skipif(not PG_DSN, reason='Set RR_TEST_PG_DSN to run the pool-wait audit on PostgreSQL'),
    pytest.mark.xdist_group('doors_pool_wait'),
]

#: The ceiling every test pool waits: the least ``RR_DOORS_POOL_WAIT`` takes.
_WAIT = POOL_WAIT_RANGE_SECONDS[0]

#: Seconds after which the crowd serves a waiter: two such waits fit the ceiling, the third does not.
_SERVE_AFTER = 0.2

#: What the clock's and the threads' slack may add to the ceiling.
_SLACK = 0.15

#: The door's org: the party its gate's waits are recorded under.
_ORG = 'audit-pool-wait'

#: One row of 512 KiB of text: it comes in sixteen parts of 32 KiB, the first read as the cursor opens, the other
#: fifteen in one FETCH of the first fetch. The door reserves the row whole at its first part (2.0 x the row, and
#: 64 KiB), and each part costs the gate three times its wire bytes, so the row's prepaid credit runs dry five parts
#: before its end: those wait in the pool's line, in the same FETCH as the row's own reservation.
_CHUNKED_ROW = "SELECT pg_catalog.repeat('k', 524288) AS v"

#: The page the fetch asks for: one source row, its parts as many to a FETCH as the door allows.
_PAGE_ROWS = 1000

#: Rows of 30,000 bytes (each sent whole), then a row the server sleeps 5 s for. PostgreSQL answers a FETCH whole
#: (its result kept in the portal's store), and the door sizes each FETCH by the largest row seen (BATCH_WIRE_BYTES),
#: so the fetch's first FETCH brings rows whose first waits in the pool's line, and a later FETCH of the same fetch
#: reaches the sleep and runs past the fetch's timeout.
_WAIT_THEN_SLEEP = (
    "SELECT CASE WHEN i <= 40 THEN pg_catalog.repeat('k', 30000) ELSE pg_catalog.pg_sleep(5)::text END AS v "
    'FROM pg_catalog.generate_series(1, 45) AS i'
)

#: The timeout the cursor of the second case runs under: past the served wait, short of the sleep.
_TIMEOUT = 1.5


class _TimedPool(DoorMemory):
    """The floor's pool, its wait at :data:`_WAIT`, recording each wait of the door's org: (seconds, granted)."""

    def __init__(self) -> None:
        super().__init__(MIN_MEMORY_BYTES, fit_share(MIN_MEMORY_BYTES, DEFAULT_ORG_SHARE), pool_wait=_WAIT)
        self.waits: List[Tuple[float, bool]] = []

    async def reserve(self, holder: Holder, size: int, deadline: float, *, executor: Any = None) -> bool:
        """The pool's own wait, timed when it is the door's."""
        started = self.clock()
        granted = await super().reserve(holder, size, deadline, executor=executor)
        if holder.party == _ORG:
            self.waits.append((self.clock() - started, granted))
        return granted

    def waited(self) -> List[Tuple[float, bool]]:
        """The door's waits that were waits (not served at once by a race with the crowd)."""
        return [(seconds, granted) for seconds, granted in self.waits if seconds > 0.05]


class _Crowd:
    """
    Other orgs keeping the pool full, each within its cap: they take what is free while nothing waits, and serve a
    waiter that has waited :data:`_SERVE_AFTER` seconds by giving back what it asked for. ``once``: after the first
    waiter is served they leave, giving back all they hold, so nothing waits again.
    """

    def __init__(self, pool: DoorMemory, *, once: bool = False) -> None:
        self.pool = pool
        self.hogs = [Holder(f'audit-crowd-{n}', person=f'audit-crowd-{n}', owner=f'audit-crowd-{n}') for n in range(8)]
        self.once = once
        self.served = 0
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name='audit-crowd', daemon=True)

    def start(self) -> '_Crowd':
        """Fill the pool, then keep it full."""
        self._fill()
        assert self.pool.used == self.pool.capacity, 'the crowd could not fill the pool'
        self._thread.start()
        return self

    def stop(self) -> None:
        """Stop and give back everything the crowd holds."""
        self._stop.set()
        self._thread.join(10)
        for hog in self.hogs:
            self.pool.end(hog)

    def _fill(self) -> None:
        """Take what the pool has free, hog by hog, each to its cap."""
        for hog in self.hogs:
            free = self.pool.capacity - self.pool.used
            if free <= 0:
                return
            room = self.pool.cap - hog.held
            if room > 0:
                self.pool.try_reserve(hog, min(free, room))

    def _head(self) -> Optional[Tuple[float, int]]:
        """The waiter at the head of the pool's line: when it queued and its size; None when nothing waits."""
        with self.pool._lock:
            for waiter in self.pool._queue:
                if not waiter.granted:
                    return waiter.since, waiter.size
        return None

    def _run(self) -> None:
        while not self._stop.is_set():
            head = self._head()
            if head is None:
                self._fill()
            elif self.pool.clock() - head[0] >= _SERVE_AFTER:
                since, size = head
                for hog in self.hogs:
                    if hog.held >= size:
                        self.pool.release_some(hog, size)
                        self.served += 1
                        break
                if self.once:
                    for hog in self.hogs:
                        self.pool.end(hog)
                    return
                # Wait for the head to change, so one waiter is served once
                until = time.monotonic() + 1.0
                while time.monotonic() < until and self._head() == (since, size):
                    time.sleep(0.001)
            time.sleep(0.002)


@pytest.fixture
def pool(monkeypatch) -> Iterator[_TimedPool]:
    """The test's own floor pool, the one every gate opened during the test reserves from."""
    own = _TimedPool()
    monkeypatch.setattr(pg_gate, 'MEMORY', own)
    yield own


@pytest.fixture
def door(pool) -> Iterator[DatabaseBackend]:
    """A database door on the live database, under its own org, its handle's connection opened while the pool is free."""
    backend = DatabaseBackend(
        Target(key=f'audit:{_ORG}', kind='org', owner_id=_ORG, org_id=_ORG, dialect='postgresql', url=PG_DSN or '')
    )
    backend.call('read', {'sql': 'SELECT 1 AS one'}, None)
    try:
        yield backend
    finally:
        backend.close()


def _refusal(call: Any) -> Tuple[DoorQueryFailure, float]:
    """The failure an operation raised, and the seconds it took."""
    started = time.monotonic()
    with pytest.raises(DoorQueryFailure) as failed:
        call()
    return failed.value, time.monotonic() - started


def test_one_fetch_of_a_chunked_row_waits_at_most_the_ceiling_in_all_and_is_refused_as_memory(pool, door):
    """
    The door's whole-row reservation and the gate's part reservations of one FETCH share one ceiling: two waits are
    served, the next is refused when the ceiling runs out, and the cursor is refused in the memory words.
    """
    opened, _ = door.call('cursor_open', {'sql': _CHUNKED_ROW, 'timeout': 5}, None)
    crowd = _Crowd(pool).start()
    try:
        failure, took = _refusal(
            lambda: door.call('cursor_fetch', {'cursorId': opened['cursorId'], 'maxRows': _PAGE_ROWS}, None)
        )
    finally:
        crowd.stop()

    waits = pool.waited()
    total = sum(seconds for seconds, _ in waits)
    print(
        f'\nchunked row: {len(waits)} waits, {total:.2f} s in all ({[round(s, 2) for s, _ in waits]}), '
        f'{crowd.served} served; refused after {took:.2f} s: {failure}'
    )
    # More than one reservation of the one FETCH waited, and the waits came to the ceiling, never more
    assert sum(1 for _, granted in waits if granted) >= 2, waits
    assert waits and waits[-1][1] is False, waits
    assert total <= _WAIT + _SLACK, f'one operation waited {total:.2f} s in the pool, past its {_WAIT} s ceiling'
    # The memory refusal naming the pool, never a statement timeout or a cursor failure
    assert isinstance(failure, DoorMemoryFailure) and failure.error_class == 'memory', repr(failure)
    assert failure.kind == KIND_CURSOR_GONE, repr(failure)
    assert str(failure) == _memory_words('cursor', LIMIT_POOL), str(failure)
    assert 'timeout' not in str(failure) and 'failed while reading' not in str(failure)
    assert took < 5.0


def _fetch_until_refused(door: DatabaseBackend, cursor_id: str) -> Tuple[List[Any], DoorQueryFailure]:
    """
    Fetch a cursor until it is refused: the rows answered before (a page whose fetch failed after rows it read whole
    answers them, and the next fetch is told why), and the refusal.
    """
    rows: List[Any] = []
    for _ in range(3):
        try:
            page, _ = door.call('cursor_fetch', {'cursorId': cursor_id, 'maxRows': 100}, None)
        except DoorQueryFailure as failure:
            return rows, failure
        rows.extend(page.get('rows') or [])
        assert page.get('done') is False, 'the cursor read to its end'
    raise AssertionError('the cursor was never refused')


def test_a_fetch_whose_rows_waited_briefly_and_then_ran_past_its_timeout_keeps_the_timeouts_own_words(pool, door):
    """
    A fetch whose row waited in the pool's line (served after 0.2 s, then the pool is free) and which then ran past
    its 1.5 s timeout: the wait took less than half the statement's time, so the statement was slow, not starved
    (327j L1): the cursor failure's own words and class, as a fetch that never waited gets. A timeout is the pool's
    only when its waits took at least half the time the statement had (memory.waits_took_timeout, pinned in
    test_database and test_pg_gate_memory).
    """
    opened, _ = door.call('cursor_open', {'sql': _WAIT_THEN_SLEEP, 'timeout': _TIMEOUT}, None)
    crowd = _Crowd(pool, once=True).start()
    try:
        rows, failure = _fetch_until_refused(door, opened['cursorId'])
    finally:
        crowd.stop()
    waits = pool.waited()
    print(f'\ncursor: {len(waits)} waits {[round(s, 2) for s, _ in waits]}; {len(rows)} rows; refused: {failure}')
    assert len(waits) == 1 and waits[0][1] is True and waits[0][0] < _TIMEOUT / 2, waits
    assert len(rows) <= 40, len(rows)
    assert not isinstance(failure, DoorMemoryFailure) and failure.error_class == 'query', repr(failure)
    assert failure.kind == KIND_CURSOR_GONE, repr(failure)
    assert str(failure) == _CURSOR_FAILED.format(words=_timeout_words(_TIMEOUT, MAX_TIMEOUT)), str(failure)
    # The cursor is gone, and a fetch after it is told why, in the same class and words
    with pytest.raises(DoorQueryFailure) as late:
        door.call('cursor_fetch', {'cursorId': opened['cursorId'], 'maxRows': 3}, None)
    assert not isinstance(late.value, DoorMemoryFailure) and late.value.kind == KIND_CURSOR_GONE
    assert str(late.value) == str(failure)


def test_the_mutation_pair_a_fetch_that_never_waited_keeps_the_timeouts_own_words(pool, door):
    """With the pool free, the same fetch's timeout is today's: class ``query``, the cursor failure's words."""
    opened, _ = door.call('cursor_open', {'sql': _WAIT_THEN_SLEEP, 'timeout': _TIMEOUT}, None)
    _, failure = _fetch_until_refused(door, opened['cursorId'])
    assert pool.waited() == []
    assert not isinstance(failure, DoorMemoryFailure) and failure.error_class == 'query', repr(failure)
    assert failure.kind == KIND_CURSOR_GONE, repr(failure)
    assert str(failure) == _CURSOR_FAILED.format(words=_timeout_words(_TIMEOUT, MAX_TIMEOUT)), str(failure)
