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
Tests for the vector and graph doors' use of the PostgreSQL gate.

A statement whose rows the gate NULLed is refused in the door's existing
words before a row is read; a pool wait past its bound answers busy before
any row of the operation moved and timeout after (inside the vector
handle's own transaction: the operation undone alone, or the transaction
aborted, in the pool's words); no operation is cancelled for memory; a
cancel is the gate's, and the sever closes the gate with the socket.
"""

from __future__ import annotations

import threading
from typing import Any, List, Optional

import pytest

from ai.egress.doors import graph, vector
from ai.egress.doors.backend import (
    KIND_ABORTED,
    KIND_BUSY,
    KIND_OVERFLOW,
    KIND_TIMEOUT,
    MAX_RESULT_BYTES,
    DoorMemoryFailure,
    DoorQueryFailure,
    Target,
)
from ai.egress.doors.graph import GraphBackend, Operation, PoolWaitFailure, gate_check, sever
from ai.egress.doors.memory import DoorMemory, Holder
from ai.egress.doors.pg_gate import FLAG_MEMORY, FLAG_OVER_CAP, memory_words


class StubGate:
    """A gate's surface as the doors use it, with a flag (and the rows forwarded before it) the test sets."""

    def __init__(self, flag: Optional[str] = None, rows: int = 0) -> None:
        self.flag = flag
        self.rows = rows
        # The limit its latest refused reservation recorded (pg_gate.Gate.memory_limit); None: none recorded
        self.limit: Optional[str] = None
        self.cancels = 0
        self.closed = False
        self.severed = False
        self.defaults: List[Any] = []
        self.settled: List[int] = []

    def flagged(self) -> Optional[str]:
        return self.flag

    def flagged_rows(self) -> int:
        return self.rows

    def memory_limit(self) -> Optional[str]:
        return self.limit

    def settle(self, held: int) -> None:
        self.settled.append(held)

    def cancel(self) -> None:
        self.cancels += 1

    def close(self) -> None:
        self.closed = True

    def sever(self) -> None:
        self.severed = True

    def release(self) -> None:
        pass

    def arm_default(self, reply_bytes_left=None, *, deadline=None) -> None:
        self.defaults.append((reply_bytes_left, deadline))


def _over() -> DoorQueryFailure:
    return DoorQueryFailure(KIND_OVERFLOW, 'over')


def test_gate_check_refuses_a_flagged_statement_in_the_doors_words():
    with pytest.raises(DoorQueryFailure) as info:
        gate_check(StubGate(FLAG_OVER_CAP), _over, door='graph')
    assert (info.value.kind, str(info.value)) == (KIND_OVERFLOW, 'over')
    # The mutation pair: no flag, or no gate, checks nothing
    gate_check(StubGate(None), _over, door='graph')
    gate_check(None, _over, door='graph')


def test_a_pool_wait_before_any_row_moved_is_busy():
    # The call is rolled back either way; before any row of it moved nothing changed
    with pytest.raises(PoolWaitFailure) as info:
        gate_check(StubGate(FLAG_MEMORY, rows=0), _over, door='graph')
    assert (info.value.kind, str(info.value)) == (KIND_BUSY, memory_words('graph'))
    assert str(info.value).startswith('the server is short of memory for graph door results, so the rows')
    assert 'RR_DOORS_POOL_WAIT' in str(info.value)


@pytest.mark.parametrize('rows, moved', [(1, False), (0, True), (3, True)])
def test_the_mutation_pair_a_pool_wait_after_rows_moved_is_a_timeout(rows, moved):
    # Rows forwarded before the flag (the gate's count), or an earlier batch kept (the door's): timeout
    with pytest.raises(PoolWaitFailure) as info:
        gate_check(StubGate(FLAG_MEMORY, rows=rows), _over, door='graph', moved=moved)
    assert (info.value.kind, str(info.value)) == (KIND_TIMEOUT, memory_words('graph', moved=True))
    assert str(info.value).startswith('the server was short of memory for graph door results while the rows')


@pytest.mark.parametrize(
    'limit, head',
    [
        ('owner', "this pipeline's share of the server's memory for vector door results"),
        ('org', "your organization's share of the server's memory for vector door results"),
        ('person', "your share of the server's memory for vector door results"),
        ('pool', 'the server is short of memory for vector door results'),
    ],
)
def test_a_pool_wait_is_a_memory_refusal_naming_the_limit_its_gate_recorded(limit, head):
    # The class memory (a DoorMemoryFailure) and the limit's words; never a number
    gate = StubGate(FLAG_MEMORY, rows=0)
    gate.limit = limit
    with pytest.raises(DoorMemoryFailure) as info:
        gate_check(gate, _over, door='vector')
    assert info.value.error_class == 'memory' and info.value.kind == KIND_BUSY
    assert str(info.value) == memory_words('vector', limit) and str(info.value).startswith(head)
    assert not any(ch.isdigit() for ch in str(info.value))
    # The mutation pair: a gate with no limit recorded (a stand-in with none) is the pool's words
    with pytest.raises(DoorMemoryFailure) as info:
        gate_check(StubGate(FLAG_MEMORY, rows=0), _over, door='vector')
    assert str(info.value) == memory_words('vector')


class StubCursor:
    def __init__(self) -> None:
        self.sent: List[str] = []

    def execute(self, statement: str, params: Any = None) -> None:
        self.sent.append(statement)


def test_the_vector_cursor_reads_the_gates_flag_after_each_statement():
    op = vector._operation()
    gate = StubGate(FLAG_OVER_CAP)
    cursor = vector._BoundedCursor(StubCursor(), op, gate)
    with pytest.raises(DoorQueryFailure) as info:
        cursor.execute('SELECT 1')
    assert info.value.kind == KIND_OVERFLOW
    assert str(info.value) == f'the result is over the vector door cap of {MAX_RESULT_BYTES} bytes'
    # The mutation pair: unflagged, the statement stands; the bound alone sends no rows and is never checked
    gate.flag = None
    cursor.execute('SELECT 1')
    gate.flag = FLAG_OVER_CAP
    cursor.bound()


def test_the_graph_doors_statement_reads_the_flag_before_a_row_is_used():
    # Every plan's rows come on the plain cursor (AGE refuses cypher() under DECLARE CURSOR), whose whole result
    # libpq holds once the statement returns: the flag is read then, before any row is taken
    backend = GraphBackend(
        Target(key='o1', kind='org', owner_id='o1', org_id='o1', dialect='postgresql', url='postgresql://u@h/d')
    )
    backend._gate = StubGate(FLAG_OVER_CAP)
    cursor = StubCursor()
    with pytest.raises(DoorQueryFailure) as info:
        backend._send(cursor, 'SELECT 1')
    assert info.value.kind == KIND_OVERFLOW and str(info.value) == str(graph._over_bytes())
    # The mutation pair: unflagged, the statement stands
    backend._gate.flag = None
    backend._send(cursor, 'SELECT 1')
    assert cursor.sent[-1].endswith('; SELECT 1')


def test_a_graph_read_without_params_answers_its_gates_flag_before_a_row_is_taken(monkeypatch):
    # The same flag end to end, through GraphBackend.call: the gate flags the select's rows over the cap as they pass
    # it, so the flag is up when the statement returns; the call answers overflow in the door's words, rolled back,
    # and the reader takes no row
    from .test_graph import _pooled

    backend = GraphBackend(
        Target(key='o1', kind='org', owner_id='o1', org_id='o1', dialect='postgresql', url='postgresql://u@h/d')
    )

    def flagged(conn):
        backend._gate.flag = FLAG_OVER_CAP
        return [('"Ann"',), ('"Bob"',)]

    made = _pooled(monkeypatch, DoorMemory(10 * 1024 * 1024, 1.0), ('cypher(', flagged))
    with pytest.raises(DoorQueryFailure) as info:
        backend.call('query', {'cypher': 'MATCH (n:Person) RETURN n.name AS name'}, None)
    assert info.value.kind == KIND_OVERFLOW and str(info.value) == str(graph._over_bytes())
    assert made[0].taken == 0 and made[0].log[-1] == 'ROLLBACK'


def test_a_cancelled_operation_answers_its_own_timeout_never_a_memory_word():
    # A cancel is only ever the operation's own time (or the door's cancel), never memory
    op = Operation(lambda seconds: f'over {seconds}', lambda: 30.0)
    released = threading.Event()
    op.attach(released.set, None)
    op.start(30.0)
    op.cancel()
    assert released.wait(5)
    assert op.cancelled and str(op.timeout()) == 'over 30.0' and op.timeout().kind == KIND_TIMEOUT
    op.end()


class _SavepointCursor:
    def __init__(self) -> None:
        self.sent: List[str] = []

    def execute(self, statement: str, params: Any = None) -> None:
        self.sent.append(statement)


def test_a_busy_pool_wait_in_the_vector_transaction_undoes_the_operation_alone():
    # Before any row moved: the savepoint undoes this operation and the handle's transaction goes on
    store = vector._PgStore('postgresql://u@h/d', 'k', vector._operation(), party='o1')
    cur = _SavepointCursor()
    with pytest.raises(PoolWaitFailure) as info:
        store._fail_in_outer(cur, PoolWaitFailure(KIND_BUSY, memory_words('vector')))
    assert info.value.kind == KIND_BUSY and not store._aborted
    assert any(text.startswith('ROLLBACK TO SAVEPOINT') for text in cur.sent)


def test_the_mutation_pair_a_pool_wait_after_rows_moved_aborts_the_vector_transaction_in_the_pools_words():
    store = vector._PgStore('postgresql://u@h/d', 'k', vector._operation(), party='o1')
    cur = _SavepointCursor()
    words = memory_words('vector', 'owner', moved=True)
    with pytest.raises(DoorQueryFailure) as info:
        store._fail_in_outer(cur, PoolWaitFailure(KIND_TIMEOUT, words))
    assert info.value.kind == KIND_ABORTED and store._aborted
    assert str(info.value) == f'{words}; {vector.TRANSACTION_ABORTED_NOW}'
    # Still a memory refusal (class memory), in the owner's words
    assert isinstance(info.value, DoorMemoryFailure) and info.value.error_class == 'memory'
    # Never the statement timeout's words
    assert vector._timeout_message() not in str(info.value)
    assert cur.sent == []


def test_the_sever_shuts_the_socket_then_severs_the_gate_never_closing_it(monkeypatch):
    # The gate ends keeping its reservation (Gate.sever); its close, which gives the bytes back, is the worker's own
    shut: List[Any] = []
    monkeypatch.setattr(graph, 'shut_socket', shut.append)
    gate = StubGate()
    sever('conn', gate)
    assert shut == ['conn'] and gate.severed and not gate.closed
    sever('conn', None)
    assert shut == ['conn', 'conn']


def test_a_vector_store_with_a_gate_cancels_through_it_and_severs_both_sides(monkeypatch):
    shut: List[Any] = []
    monkeypatch.setattr(graph, 'shut_socket', shut.append)
    op = vector._operation()
    store = vector._PgStore('postgresql://u@h/d', 'k', op, party='o1')
    gate = StubGate()
    store._gate = gate
    store._attach('conn')
    op.start(5.0)
    assert gate.defaults and gate.defaults[-1][0] == MAX_RESULT_BYTES
    monkeypatch.setattr(graph, 'CANCEL_GRACE', 0.1)
    op.cancel()
    op.end()
    # The gate's CancelRequest first, then (the operation not ending in the grace) the socket and the gate's sever
    assert gate.cancels == 1 and shut == ['conn'] and gate.severed and not gate.closed


def test_a_vector_store_opens_its_gate_under_the_targets_three_parties(monkeypatch):
    # Org, person and owner reach the gate
    opened: List[dict] = []

    def fake_gate(dsn, *, connect_timeout, party, person='', owner=''):
        opened.append(dict(party=party, person=person, owner=owner))
        raise RuntimeError('stop here')

    monkeypatch.setattr(vector, '_open_gate', fake_gate)
    target = Target(
        key='k',
        kind='org',
        owner_id='o',
        org_id='o',
        dialect='postgresql',
        url='postgresql://u@h/d',
        person='user/alice',
        owner='team/t',
    )
    backend = vector.VectorBackend(target)
    with pytest.raises(Exception):
        backend._store._connect()
    assert opened == [dict(party='o', person='user/alice', owner='team/t')]


# ==== A vector reply's charge ====================================================


def _pooled_store(pool, held):
    """A Postgres vector store whose gate counts in ``pool`` and holds ``held`` (what its read kept, settled)."""
    from .test_graph import PoolGate

    store = vector._PgStore('postgresql://u@h/d', 'k', vector._operation(), party='o1')
    gate = PoolGate(pool, 'dsn', connect_timeout=1, party='o1', person='user/a', owner='team/t')
    assert gate.reserve(held)
    store._gate = gate
    return store, gate


def test_a_small_read_reply_is_topped_up_to_its_whole_charge():
    # Failing first: a reply under a page was handed over at what the gate held (its rows' JSON), up to 1.25 times its
    # size uncounted while it was framed and written
    pool = DoorMemory(10 * 1024 * 1024, 1.0)
    store, gate = _pooled_store(pool, 100_000)
    store._kept = 100_000
    size = int(vector.CHARGE_VECTOR * 100_000)
    charge = store.hand_reply(size, False)
    assert charge is not None and charge.size == size and pool.used == size and gate.held == 0
    charge.release()
    assert pool.used == 0


def test_a_small_reply_of_a_write_is_handed_what_the_gate_holds_and_never_refused():
    # The mutation pair: a write's reply (no rows read) is a few bytes; on a full pool it is never refused after its
    # commit, nor waits
    pool = DoorMemory(1000, 1.0)
    store, gate = _pooled_store(pool, 0)
    assert pool.try_reserve(Holder('other'), 1000)
    assert store.hand_reply(int(vector.CHARGE_VECTOR * 40), False) is None
    assert pool.used == 1000


def test_a_read_reply_the_pool_cannot_top_up_is_refused_and_a_closed_gate_answers_nothing_uncounted():
    # A read on a full pool, and a read whose gate the cancel closed (sever: its holder dead, nothing held): its
    # reply is refused as a memory timeout, never sent with its bytes uncounted
    pool = DoorMemory(150_000, 1.0)
    store, gate = _pooled_store(pool, 100_000)
    store._kept = 100_000
    assert pool.try_reserve(Holder('other'), 50_000)
    with pytest.raises(PoolWaitFailure) as info:
        store.hand_reply(int(vector.CHARGE_VECTOR * 100_000), False)
    assert info.value.kind == KIND_TIMEOUT
    closed_pool = DoorMemory(10 * 1024 * 1024, 1.0)
    store, gate = _pooled_store(closed_pool, 100_000)
    store._kept = 100_000
    gate.close()
    with pytest.raises(PoolWaitFailure):
        store.hand_reply(int(vector.CHARGE_VECTOR * 100_000), False)
    assert closed_pool.used == 0
