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
Tests for ai.egress.doors.graph: the graph door's AGE backend.

No Postgres: a fake psycopg2 connection records every statement, and the
expected statements are the translation layer's own plan, run in the order
``rocketride_graph/IGlobal.py`` ran it before R7 (``_execute_plan``:
``SET TRANSACTION READ ONLY`` first on the safe path, then the plan's
statements, the EXECUTE inside a savepoint, the row cap before the commit).
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import os
import re
import sys
import threading
import time
from types import SimpleNamespace
from typing import List
from uuid import uuid4

import pytest

from ai.common.graph.age import FirewallConfig, TranslateMode, translate
from ai.egress.doors import RawJSON, agtype_json, graph
from ai.egress.doors.backend import (
    KIND_BUSY,
    KIND_OVERFLOW,
    KIND_QUERY,
    KIND_TIMEOUT,
    DoorConnectFailure,
    DoorMemoryFailure,
    DoorQueryFailure,
    DoorRefusal,
    Target,
)
from ai.egress.doors.charge import Charge, Reply, release_reply
from ai.egress.doors.graph import SCHEMAS, GraphBackend, libpq_url
from ai.egress.doors.memory import (
    DEFAULT_ORG_SHARE,
    LIMIT_ORG,
    LIMIT_OVERSIZE,
    LIMIT_POOL,
    MIN_MEMORY_BYTES,
    OPERATION_CEILING,
    DoorMemory,
    Holder,
    fit_share,
    short_of,
)
from ai.egress.doors.pg_gate import FLAG_MEMORY, memory_words, waited_words
from ai.egress.doors.values import decode_value
from ai.egress.identity import EngineRef

SECRET = 'pa55word'
URL = f'postgresql+psycopg2://tenant_user:{SECRET}@db.example:5432/tenant'
TARGET = Target(
    key='o1',
    kind='org',
    owner_id='o1',
    org_id='o1',
    dialect='postgresql',
    url=URL,
    person='user/alice',
    owner='team/deployers',
)
OTHER = Target(key='team:t1', kind='team', owner_id='t1', org_id='o1', dialect='postgresql', url=URL)

AGE_VERSION = '1.5.0'
CONNECTED = ["SELECT extversion FROM pg_catalog.pg_extension WHERE extname OPERATOR(pg_catalog.=) 'age'", 'COMMIT']
READ_ONLY = 'SET TRANSACTION READ ONLY'
DEFAULT_TIMEOUT = "SET LOCAL statement_timeout = '30000ms'"
#: The door's bound before each statement and COMMIT: the operation's time left
BOUND = 'SET LOCAL statement_timeout = %s'
#: The same bound sent in a statement's own string (graph.BOUND_PREFIX), and its milliseconds
_BOUND_PREFIX = re.compile(r'SET LOCAL statement_timeout = (\d+); ')
GRAPH_EXISTS = 'SELECT 1 FROM ag_catalog.ag_graph WHERE name OPERATOR(pg_catalog.=) %s'

#: The byte guard's random suffix, fixed for the tests (autouse fixture below)
SUFFIX = 'feed'


def _wrap(select, columns=('c0',), cap=None):
    """The byte guard around ``select``, written out here so the tests hold the exact text the door sends."""
    cap = graph.MAX_RESULT_BYTES if cap is None else cap
    # agtype is sized by its own output function: AGE's ::text cast refuses a vertex, an edge and a path
    size = ' OPERATOR(pg_catalog.+) '.join(
        f'COALESCE(pg_catalog.octet_length(pg_catalog.textin(ag_catalog.agtype_out(rr_src_feed.{c})))'
        '::pg_catalog.int8, 0)'
        for c in columns
    )
    picked = ', '.join(f'rr_src_feed.{c}' for c in columns)
    values = ', '.join(
        f'CASE WHEN (rr_total_feed OPERATOR(pg_catalog.<=) {cap}) THEN rr_run_feed.{c} END AS {c}' for c in columns
    )
    return (
        f'SELECT {values}, (rr_total_feed OPERATOR(pg_catalog.>) {cap}) AS rr_over_feed '
        'FROM (SELECT rr_sized_feed.*, pg_catalog.sum(rr_row_feed) OVER (ROWS BETWEEN UNBOUNDED PRECEDING AND '
        'CURRENT ROW) AS rr_total_feed '
        f'FROM (SELECT {picked}, ({size}) AS rr_row_feed FROM ({select}) AS rr_src_feed OFFSET 0) AS rr_sized_feed) '
        'AS rr_run_feed'
    )


def _sent(plan, columns=('c0',)):
    """The plan's statements as the door sends them: its result select (or its PREPARE's select) byte-guarded."""
    statements = list(plan.statements)
    if plan.prepared_name:
        head = f'PREPARE {plan.prepared_name}(agtype) AS '
        prepare = statements[plan.result_index - 1]
        statements[plan.result_index - 1] = head + _wrap(prepare[len(head) :], columns)
    else:
        statements[plan.result_index] = _wrap(statements[plan.result_index], columns)
    return statements


@pytest.fixture(autouse=True)
def _fixed_guard_suffix(monkeypatch):
    monkeypatch.setattr(graph, '_guard_suffix', lambda: SUFFIX)


# ==== The fake driver ========================================================

#: The byte guard's flag, and the cap it holds the running total to
_GUARD_CAP = re.compile(r'\(rr_total_(\w+) OPERATOR\(pg_catalog\.>\) (\d+)\) AS rr_over_\1 ')


def _serve(rows, cap, served):
    """
    What PostgreSQL sends of ``rows`` under the byte guard's SQL: each row's values sized as text and summed;
    every row is sent, from the one whose running total passes ``cap`` on as NULLs flagged over. ``served``
    collects every row sent, as it went on the wire.
    """
    sent, total = [], 0
    for row in rows:
        total += sum(len(str(value).encode('utf-8')) for value in row if value is not None)
        sent.append((None,) * len(row) + (True,) if total > cap else tuple(row) + (False,))
    served.extend(sent)
    return sent


class FakePgError(Exception):
    """A driver error shaped as psycopg2's: ``args[0]`` the full text, ``pgcode`` and ``diag``."""

    def __init__(self, message: str, pgcode=None, primary=None) -> None:
        super().__init__(message)
        self.pgcode = pgcode
        self.diag = SimpleNamespace(message_primary=primary)


#: What AGE answers a cypher() call under DECLARE CURSOR (XX000)
AGE_DECLARE_REFUSAL = 'unhandled cypher(cstring) function call'


class Seq:
    """Answers for successive statements that match one rule."""

    def __init__(self, *answers) -> None:
        self.answers = list(answers)

    def __call__(self, conn):
        return self.answers.pop(0)


def _text(stmt) -> str:
    """Render a statement: text as it is, a psycopg2 ``sql`` composition with its identifiers quoted."""
    if isinstance(stmt, str):
        return stmt
    from psycopg2 import sql

    parts = []
    for part in stmt.seq:
        if isinstance(part, sql.Identifier):
            parts.append('.'.join(f'"{s}"' for s in part.strings))
        else:
            parts.append(part.string)
    return ''.join(parts)


class FakeCursor:
    """
    A psycopg2 cursor: a plain one receives its whole result at ``execute`` (libpq buffers it); a named
    (server-side) one is refused ``cypher()`` as AGE refuses it under ``DECLARE CURSOR``. ``conn.received``
    counts the rows that reached the client, per statement.
    """

    def __init__(self, conn, name=None) -> None:
        self.conn = conn
        self.name = name
        self.description = None
        self._rows = []
        self._text = ''

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def _receive(self, count):
        self.conn.received[self._text] = self.conn.received.get(self._text, 0) + count

    def execute(self, stmt, binds=None):
        text = _text(stmt)
        # One round trip as sent; a statement sent after its bound in the same string is logged as the bound (as
        # the bound sent alone is) and then the statement, so the log reads the same either way
        self.conn.round_trips.append(text)
        prefixed = _BOUND_PREFIX.match(text)
        if prefixed:
            bound = (BOUND, (int(prefixed.group(1)),))
            self.conn.log.append(BOUND)
            self.conn.calls.append(bound)
            self.conn.trail.append(bound)
            text = text[prefixed.end() :]
        self._text = text
        self.conn.log.append(text)
        self.conn.calls.append((text, binds))
        self.conn.trail.append((text, binds))
        if self.name is not None and 'cypher(' in text:
            # psycopg2 sends a named cursor's execute as DECLARE ... CURSOR FOR <statement>, under which AGE (1.5.0,
            # 1.6.0) refuses cypher()
            raise FakePgError(AGE_DECLARE_REFUSAL, pgcode='XX000', primary=AGE_DECLARE_REFUSAL)
        answer = None
        for needle, value in self.conn.script:
            if needle in text:
                answer = value
                break
        if callable(answer):
            answer = answer(self.conn)
        if isinstance(answer, BaseException):
            raise answer
        # The byte guard, as the server runs it: on the guarded select itself, or on the EXECUTE of a guarded PREPARE
        guard = _GUARD_CAP.search(text)
        if text.startswith('PREPARE '):
            self.conn.prepared_cap = int(guard.group(2)) if guard else None
        cap = int(guard.group(2)) if guard else (self.conn.prepared_cap if text.startswith('EXECUTE ') else None)
        if answer is None:
            self.description, self._rows = None, []
        else:
            rows = list(answer)
            if cap is not None:
                rows = _serve(rows, cap, self.conn.served)
            self.description, self._rows = [('c',)], rows
        self._receive(len(self._rows))

    def fetchone(self):
        return self._rows.pop(0) if self._rows else None

    def fetchall(self):
        rows, self._rows = self._rows, []
        return rows

    def fetchmany(self, size):
        rows, self._rows = self._rows[:size], self._rows[size:]
        # Rows the reader took out of libpq's buffer, and how many it asked for
        self.conn.taken += len(rows)
        self.conn.fetched.extend(rows)
        self.conn.fetches.append(size)
        return rows


class FakeConnection:
    def __init__(self, script, dsn, kwargs) -> None:
        self.script = script
        self.dsn = dsn
        self.kwargs = kwargs
        self.log = []
        self.calls = []
        self.closed = 0
        self.autocommit = True
        self.fail_close = False
        self.fetches = []
        self.received = {}
        self.taken = 0
        # The cap of the last guarded PREPARE, and every row the guard sent, as it went on the wire
        self.prepared_cap = None
        self.served = []
        self.fetched = []
        # Every statement with its binds and every COMMIT, in order
        self.trail = []
        # Every string sent on a cursor, as sent: one round trip each
        self.round_trips = []
        # psycopg2's connection.cancel(), called from the canceller's thread (Backend.cancel)
        self.cancels = 0
        self.on_cancel = None

    def cursor(self, name=None):
        return FakeCursor(self, name)

    def received_rows(self, needle='cypher('):
        """Rows the client received from the statements holding ``needle``."""
        return sum(count for text, count in self.received.items() if needle in text)

    def commit(self):
        self.log.append('COMMIT')
        self.trail.append(('COMMIT', None))

    def rollback(self):
        self.log.append('ROLLBACK')

    def close(self):
        self.log.append('CLOSE')
        self.closed = 1
        if self.fail_close:
            raise RuntimeError('close failed')

    def cancel(self):
        self.cancels += 1
        if self.on_cancel is not None:
            self.on_cancel()

    def sent(self):
        """The log less the door's bounds of the time left."""
        return [text for text in self.log if text != BOUND]

    def ops(self):
        """The statements after the connect's AGE check, less the door's bounds of the time left."""
        sent = self.sent()
        assert sent[:2] == CONNECTED
        return sent[2:]

    def bounds(self):
        """The time left each bound sent, in milliseconds, in order."""
        return [binds[0] for text, binds in self.trail if text == BOUND]


@pytest.fixture(autouse=True)
def _fresh_schema_cache():
    SCHEMAS.clear()
    yield
    SCHEMAS.clear()


class FakeGate:
    """
    The doors' PostgreSQL gate, stood in: what the backend asked of it, its cancel reaching the connection.

    The real gate's own behaviour is pinned in test_pg_gate*.py; here the
    cancel lands on the fake connection, as the gate's CancelRequest lands on
    the database, so ``cancels`` still counts a cancel that reached it.
    """

    def __init__(self, dsn, *, connect_timeout, party, person='', owner=''):
        self.dsn, self.connect_timeout, self.party, self.person = dsn, connect_timeout, party, person
        self.owner = owner
        self.connect_seconds = float(connect_timeout)
        self.conn = None
        self.closed = False
        self.released = 0
        self.defaults = []
        self.flag = None
        self.rows = 0
        self.settles = []

    def libpq_params(self):
        return {
            'host': '127.0.0.1',
            'port': '1',
            'user': 'tenant_user',
            'dbname': 'tenant',
            'password': 'one-time-token',
            'sslmode': 'disable',
            'gssencmode': 'disable',
        }

    def arm_default(self, reply_bytes_left=None, *, deadline=None):
        self.defaults.append((reply_bytes_left, deadline))

    def flagged(self):
        return self.flag

    def flagged_rows(self):
        return self.rows

    def release(self):
        self.released += 1

    def settle(self, kept_reply_bytes):
        self.settles.append(kept_reply_bytes)

    def cancel(self):
        # Counted here, so a test tells the gate's CancelRequest from a driver cancel sent past the gate
        self.cancels = getattr(self, 'cancels', 0) + 1
        if self.conn is not None:
            self.conn.cancel()

    def sever(self):
        # A cancel past its grace (graph.sever): ended, what it holds kept for the worker to give back
        self.severed = True

    def close(self):
        self.closed = True


@pytest.fixture
def connect(monkeypatch):
    """Install a fake driver (and gate) answering by the given rules; returns the list of connections it made."""

    def install(*rules):
        made = []
        gates = []

        def fake_gate(dsn, **kwargs):
            gate = FakeGate(dsn, **kwargs)
            gates.append(gate)
            return gate

        def fake_connect(dsn, **kwargs):
            conn = FakeConnection(list(rules) + [('extversion', [(AGE_VERSION,)])], dsn, kwargs)
            made.append(conn)
            if gates:
                conn.gate = gates[-1]
                gates[-1].conn = conn
            return conn

        monkeypatch.setattr(graph, '_open_gate', fake_gate)
        monkeypatch.setattr(graph, '_driver_connect', fake_connect)
        return made

    return install


def _plan(cypher, *, mode=TranslateMode.SAFE, limit=None, params=None, timeout_ms=30000, graph_name='rocketride'):
    """The plan rocketride_graph's ``_translate`` built for the same call."""
    return translate(
        cypher,
        params=params,
        limit=limit,
        mode=mode,
        graph_name=graph_name,
        age_version=AGE_VERSION,
        firewall=FirewallConfig(statement_timeout_ms=timeout_ms),
    )


# ==== Opening ================================================================


def test_sqlite_target_is_refused_with_the_c26_sentence(connect):
    made = connect()
    target = Target(
        key='/data/.node-db/local/org.db',
        kind='org',
        owner_id='local',
        org_id='local',
        dialect='sqlite',
        url='sqlite:////data/.node-db/local/org.db',
    )
    with pytest.raises(DoorRefusal) as info:
        GraphBackend(target)
    assert str(info.value) == (
        'the graph door needs Postgres with Apache AGE; set RR_DB_BROKER_URL and RR_DB_BROKER_TOKEN'
    )
    assert made == []


def test_opening_connects_lazily_and_answers_the_protocol(connect):
    made = connect()
    backend = GraphBackend(TARGET)
    assert made == []
    assert backend.dialect == 'postgresql'
    assert backend.in_transaction is False
    assert SECRET not in repr(backend) and 'db.example' not in repr(backend)


def test_info_connects_bounded_with_a_libpq_url_and_reports_the_version(connect):
    made = connect()
    body, data = GraphBackend(TARGET).call('info', {}, None)
    assert body == {'engine': 'age', 'version': AGE_VERSION}
    assert data is None
    conn = made[0]
    # Through the PostgreSQL gate: the gate gets the libpq URL and the connect bound, libpq the gate's
    # loopback with its one-time token (never the DSN's password) and a timeout that covers the gate's login
    assert conn.gate.dsn == f'postgresql://tenant_user:{SECRET}@db.example:5432/tenant'
    assert conn.gate.connect_timeout == 3 and conn.gate.party == TARGET.org_id
    # Its reservations count under the org, the person the binding acts for and the pipeline's owner
    assert conn.gate.person == TARGET.person == 'user/alice'
    assert conn.gate.owner == TARGET.owner == 'team/deployers'
    assert conn.dsn is None
    assert conn.kwargs == dict(conn.gate.libpq_params(), connect_timeout=graph.libpq_timeout(conn.gate))
    assert SECRET not in str(conn.kwargs)
    # Each operation's statements held to the cap and its deadline; its reservation given back at its end
    assert conn.gate.defaults[0][0] == graph.MAX_RESULT_BYTES and conn.gate.defaults[-1] == (None, None)
    assert conn.gate.released == 1
    assert conn.autocommit is False
    assert conn.sent() == CONNECTED
    # The AGE check and its COMMIT are bounded by the operation's time left too
    assert conn.log == [BOUND, CONNECTED[0], BOUND, 'COMMIT']


def test_a_pool_wait_before_any_row_of_the_operation_moved_is_busy(connect):
    # The graph call is rolled back either way; before any row moved nothing changed
    made = connect()
    backend = GraphBackend(TARGET)
    backend.call('info', {}, None)
    gate = made[0].gate
    gate.flag = FLAG_MEMORY
    backend._kept = 0
    with pytest.raises(DoorQueryFailure) as info:
        backend._check_gate()
    assert (info.value.kind, str(info.value)) == (KIND_BUSY, memory_words('graph'))
    # The mutation pair: rows kept already (an earlier batch), or forwarded before the flag: a timeout
    backend._kept = 10
    with pytest.raises(DoorQueryFailure) as info:
        backend._check_gate()
    assert (info.value.kind, str(info.value)) == (KIND_TIMEOUT, memory_words('graph', moved=True))
    backend._kept, gate.rows = 0, 2
    with pytest.raises(DoorQueryFailure) as info:
        backend._check_gate()
    assert info.value.kind == KIND_TIMEOUT
    gate.flag = None
    backend._check_gate()


def test_a_plans_rows_settle_its_gate_to_the_reply_bytes_kept(connect):
    # Once a plan's result is let go the gate's reservation is set down to what the rows the operation keeps
    # cost: their reply bytes with each row's overhead and the slice the listener joins to write them (_cost)
    made = connect(('cypher(', [('"Ann"',), ('"Bob"',)]))
    backend = GraphBackend(TARGET)
    body, _ = backend.call('query', {'cypher': 'MATCH (n:Person) RETURN n.name AS name'}, None)
    settles = made[0].gate.settles
    kept = _cost(body['rows'])
    assert kept > sum(len(row) + 1 for row in body['rows'])
    assert settles == [kept] and kept > 0
    # The mutation pair: the next operation starts from nothing kept, never from the last one's bytes
    del settles[:]
    backend.call('query', {'cypher': 'MATCH (n:Person) RETURN n.name AS name'}, None)
    assert settles == [kept]


# ==== A reply's bytes, counted until its frame is written ==========


class PoolGate(FakeGate):
    """
    The gate stood in with a real byte pool behind its door side: ``held``, ``reserve``, ``settle``, ``release``,
    ``hand_over`` and ``close`` as pg_gate.Gate's are, one Holder under the target's three parties.

    No relay: the rows' wire bytes are not reserved here, only what the door itself reserves and hands over.
    """

    def __init__(self, pool, dsn, **kwargs):
        super().__init__(dsn, **kwargs)
        self.pool = pool
        self.holder = Holder(kwargs['party'], person=kwargs.get('person', ''), owner=kwargs.get('owner', ''))

    @property
    def held(self):
        return self.holder.held

    def reserve(self, size, deadline=None):
        return self.pool.try_reserve(self.holder, size)

    def settle(self, kept_reply_bytes):
        super().settle(kept_reply_bytes)
        self.pool.settle(self.holder, kept_reply_bytes)

    def release(self):
        super().release()
        self.pool.release(self.holder)

    def hand_over(self, size):
        moved = self.pool.hand_over(self.holder, size)
        holder = self.holder
        return Charge(self.pool, holder.party, holder.person, holder.owner, moved) if moved > 0 else None

    def memory_limit(self):
        # As pg_gate.Gate's: the limit the pool recorded for the holder's latest refused reservation
        return self.holder.limit or LIMIT_POOL

    def sever(self):
        # As pg_gate.Gate.sever: the holder ended, what it holds kept counted (memory.end keep=True)
        super().sever()
        self.pool.end(self.holder, keep=True)

    def close(self):
        super().close()
        self.pool.end(self.holder)


#: A large graph read's rows: 40 values of 20,000 characters, about 800 KB of reply
_LARGE = [('"' + 'g' * 20000 + '"',) for _ in range(40)]

_READ = {'cypher': 'MATCH (n:Person) RETURN n.name AS name'}


def _rows(body):
    """A reply's rows as the node reads them: each RawJSON row decoded (the listener writes it verbatim)."""
    return [json.loads(row) if isinstance(row, bytes) else row for row in body['rows']]


def _pooled(monkeypatch, pool, *rules):
    """Graph connections whose gate counts in ``pool``; returns the list of connections made."""
    made = []

    def fake_gate(dsn, **kwargs):
        return PoolGate(pool, dsn, **kwargs)

    def fake_connect(dsn, **kwargs):
        conn = FakeConnection(list(rules) + [('extversion', [(AGE_VERSION,)])], dsn, kwargs)
        made.append(conn)
        return conn

    monkeypatch.setattr(graph, '_open_gate', fake_gate)
    monkeypatch.setattr(graph, '_driver_connect', fake_connect)
    return made


def _cost(rows):
    """What a reply's rows (RawJSON) cost the pool until written: each with its overhead, and the slice joined."""
    return sum(len(row) + graph.ROW_OVERHEAD for row in rows) + graph._framing(sum(len(row) + 1 for row in rows))


def test_a_graph_reply_keeps_its_rows_cost_counted_after_its_operation_ends(monkeypatch):
    # Failing first: call returned the plain body and its finally released the gate's whole reservation, so the reply
    # was counted at zero from the operation's end to its frame's write
    pool = DoorMemory(256 * 1024 * 1024, 1.0)
    _pooled(monkeypatch, pool, ('cypher(', _LARGE))
    backend = GraphBackend(TARGET)
    body, _ = backend.call('query', _READ, None)
    cost = _cost(body['rows'])
    json_bytes = sum(len(row) + 1 for row in body['rows'])
    # Each row kept as its JSON (its objects let go), the reply counted at it until written
    assert all(row.__class__ is RawJSON for row in body['rows'])
    assert _rows(body) == [{'name': 'g' * 20000}] * len(_LARGE)
    assert body.__class__ is Reply and body.charge is not None and body.charge.size == cost
    assert pool.used == cost >= json_bytes
    assert pool.held(TARGET.org_id) == pool.held(person=TARGET.person) == pool.held(owner=TARGET.owner) == cost
    # Written: given back, nothing left of the operation
    assert release_reply(body) == cost
    assert pool.used == 0


def test_a_graph_reply_through_the_plain_cursor_is_counted_the_same(monkeypatch):
    # A plan with $params (its EXECUTE) is counted as one without: libpq holds the whole result, reserved as its
    # rows are kept, the reservation set down only once the result is let go, then handed to the reply
    pool = DoorMemory(256 * 1024 * 1024, 1.0)
    made = _pooled(monkeypatch, pool, ('EXECUTE ', _LARGE))
    backend = GraphBackend(TARGET)
    body, _ = backend.call(
        'query', {**_READ, 'params': {'x': 1}, 'cypher': 'MATCH (n {v: $x}) RETURN n.name AS name'}, None
    )
    assert len(body['rows']) == len(_LARGE), made[0].log
    cost = _cost(body['rows'])
    assert body.charge.size == pool.used == cost
    release_reply(body)
    assert pool.used == 0


def test_a_graph_reply_the_pool_cannot_hold_is_refused_before_its_commit(monkeypatch):
    # The rows' cost is reserved as they are kept, before the commit: a pool that cannot hold the reply refuses the
    # operation with nothing committed (a write is never committed and then refused), and nothing stays counted
    probe = DoorMemory(256 * 1024 * 1024, 1.0)
    _pooled(monkeypatch, probe, ('cypher(', _LARGE))
    full = _cost(GraphBackend(TARGET).call('query', _READ, None)[0]['rows'])
    # Room for half the reply: another holder has the rest of the pool
    pool = DoorMemory(10 * full, 1.0)
    other = Holder('o-other', person='user/b', owner='team/b')
    assert pool.try_reserve(other, 10 * full - full // 2)
    made = _pooled(monkeypatch, pool, ('cypher(', _LARGE))
    backend = GraphBackend(TARGET)
    with pytest.raises(DoorQueryFailure) as info:
        backend.call('query', _READ, None)
    assert info.value.error_class == 'memory' and info.value.kind in (KIND_BUSY, KIND_TIMEOUT)
    assert 'COMMIT' not in made[-1].ops() and 'ROLLBACK' in made[-1].ops()
    assert pool.used == other.held
    # The mutation pair: a pool that holds it answers the same read whole
    roomy = DoorMemory(full * 2, 1.0)
    _pooled(monkeypatch, roomy, ('cypher(', _LARGE))
    body, _ = GraphBackend(TARGET).call('query', _READ, None)
    assert len(body['rows']) == len(_LARGE) and roomy.used == full
    release_reply(body)
    assert roomy.used == 0


def _age_list(n):
    return '[' + ', '.join(str(i) for i in range(100_000, 100_000 + n)) + ']'


def _age_map(n):
    return '{' + ', '.join(f'"k{i}": {100_000 + i}' for i in range(n)) + '}'


def _age_vertex(i):
    return f'{{"id": {844424930131969 + i}, "label": "Person", "properties": {{"age": {i}, "name": "P {i}"}}}}::vertex'


#: Three shapes of large graph rows, scaled down: a collect() list of ints, a wide map, many small rows
_SHAPES = {
    'collect list': (['c'], [[_age_list(100_000)]]),
    'wide map': (['m'], [[_age_map(20_000)]]),
    'small rows': (['n'], [[_age_vertex(i)] for i in range(2_000)]),
}


@pytest.mark.parametrize('shape', sorted(_SHAPES))
def test_what_the_door_reserves_covers_what_shaping_and_the_reply_hold(shape):
    # Measured: tracemalloc's peak while the rows are shaped is within what the door has reserved then
    # (the rows kept, what each row's shaping reserved in its steps, and the row's text, which the gate's reservation
    # of its wire bytes holds), and the peak while the reply is framed and written is within its charge
    import gc
    import tracemalloc

    from ai.egress.doors import encode_parts
    from ai.egress.doors.service import _write_slices

    columns, wire_rows = _SHAPES[shape]
    plan = SimpleNamespace(columns=columns)
    masters = [[text.encode('utf-8') for text in row] for row in wire_rows]
    # The row's text, held on the gate's reservation of its wire bytes while it is shaped
    wire = max(sum(sys.getsizeof(b.decode('utf-8')) for b in row) for row in masters)
    # The agtype grammar's caches (one per process) warmed first: not a reply's memory
    for row in wire_rows:
        graph.decode_row(plan, list(row))
    queue = list(range(len(masters)))
    most = [0]
    row_reserved = [0]

    def fetch(count):
        taken, queue[:] = queue[:count], queue[count:]
        return [tuple(b.decode('utf-8') for b in masters[i]) + (False,) for i in taken]

    def shaping(bound, kept, cost):
        if not cost:
            row_reserved[0] += bound
            most[0] = max(most[0], kept + row_reserved[0] + wire)
        else:
            row_reserved[0] = 0

    tracemalloc.start()
    try:
        base = tracemalloc.get_traced_memory()[0]
        rows, more = graph._collect_rows(fetch, plan, 100_000, shaping=shaping, raw=True)
        shaped = tracemalloc.get_traced_memory()[1] - base
        charge = _cost(rows)
        held = sys.getsizeof(rows) + sum(sys.getsizeof(row) for row in rows)
        # What shaping left beside the reply: the annotated parse's cycles the collector has not reached yet
        left = tracemalloc.get_traced_memory()[0] - base - held
        tracemalloc.reset_peak()
        header = {'seq': 1, 'success': True, 'message': '', 'body': {'columns': columns, 'rows': rows, 'more': more}}
        for piece in _write_slices(encode_parts(header)):
            del piece
        framed = tracemalloc.get_traced_memory()[1] - base - left
        gc.collect()
        kept = tracemalloc.get_traced_memory()[0] - base - held
    finally:
        tracemalloc.stop()
    assert shaped <= most[0], (shape, shaped, most[0])
    assert framed <= charge, (shape, framed, charge)
    # Shaping keeps nothing but the reply: what it left is garbage, gone at the next collection
    assert kept < 32 * 1024, (shape, left, kept)


def _never_written(monkeypatch) -> List[int]:
    """Count the plain values the text writer starts on (what a refusal before writing must leave at zero)."""
    started: List[int] = []
    real = agtype_json._plain
    monkeypatch.setattr(agtype_json, '_plain', lambda *a, **k: started.append(1) or real(*a, **k))
    return started


def test_a_row_whose_shaping_the_pool_cannot_hold_is_refused_before_it_is_written(monkeypatch):
    # Each step of a row's shaping is reserved before it is written (twice what it writes, first its text's
    # length): a pool with room for the reply but not for the first step refuses it busy, nothing of it written,
    # and nothing stays counted
    big = [(_age_list(50_000),)]
    roomy = DoorMemory(256 * 1024 * 1024, 1.0)
    _pooled(monkeypatch, roomy, ('cypher(', big))
    body, _ = GraphBackend(TARGET).call('query', _READ, None)
    cost = _cost(body['rows'])
    release_reply(body)
    first = 2 * len(big[0][0])
    assert first > cost
    # Room for the reply (cost), not for the first step: another holder has the rest of the pool
    capacity = 10 * (cost + first)
    pool = DoorMemory(capacity, 1.0)
    other = Holder('o-other', person='user/b', owner='team/b')
    assert pool.try_reserve(other, capacity - (cost + (first - cost) // 2))
    _pooled(monkeypatch, pool, ('cypher(', big))
    started = _never_written(monkeypatch)
    with pytest.raises(DoorQueryFailure) as info:
        GraphBackend(TARGET).call('query', _READ, None)
    assert info.value.error_class == 'memory' and info.value.kind == KIND_BUSY
    assert started == [] and pool.used == other.held


# ==== A large value is answered; the too-large refusal stays only for what cannot fit ======


def _floor_pool() -> DoorMemory:
    """The pool at its floor (MIN_MEMORY_BYTES), each party's cap fitted to one operation at its largest."""
    return DoorMemory(MIN_MEMORY_BYTES, fit_share(MIN_MEMORY_BYTES, DEFAULT_ORG_SHARE))


class _WatchedGate(PoolGate):
    """A pool-backed gate that remembers the most it held."""

    most = 0

    def reserve(self, size, deadline=None):
        granted = super().reserve(size, deadline)
        _WatchedGate.most = max(_WatchedGate.most, self.holder.held)
        return granted


def _watched(monkeypatch, pool, *rules):
    """Graph connections through a _WatchedGate on ``pool``."""
    _WatchedGate.most = 0
    monkeypatch.setattr(graph, '_open_gate', lambda dsn, **kwargs: _WatchedGate(pool, dsn, **kwargs))
    monkeypatch.setattr(
        graph,
        '_driver_connect',
        lambda dsn, **kwargs: FakeConnection(list(rules) + [('extversion', [(AGE_VERSION,)])], dsn, kwargs),
    )


def test_four_million_ints_at_the_floor_pool_are_answered_within_what_is_held(monkeypatch):
    # UNWIND range(1, 4000000) AS i RETURN collect(i), as AGE writes it. On the old path its
    # shaping bound passed one operation's largest reservation and it was refused; written from its text it is
    # answered at the floor pool, and what shaping really holds (tracemalloc, beside the text the gate's wire
    # reservation holds) stays within what the pool counted, with 32 MiB to spare at most
    import gc
    import tracemalloc

    text = '[' + ', '.join(str(i) for i in range(1, 4_000_000)) + ']'
    assert graph._shaping_bound([text]) > OPERATION_CEILING
    pool = _floor_pool()
    assert pool.cap == OPERATION_CEILING
    _watched(monkeypatch, pool, ('cypher(', [(text,)]))
    backend = GraphBackend(TARGET)
    gc.collect()
    tracemalloc.start()
    try:
        base = tracemalloc.get_traced_memory()[0]
        body, _ = backend.call('query', {'cypher': 'UNWIND range(1, 4000000) AS i RETURN collect(i) AS c'}, None)
        held = tracemalloc.get_traced_memory()[1] - base
    finally:
        tracemalloc.stop()
    (row,) = body['rows']
    assert bytes(row[:16]) == b'{"c":[1,2,3,4,5,' and bytes(row[-10:]) == b',3999999]}'
    assert held <= _WatchedGate.most + 32 * 1024 * 1024, (held, _WatchedGate.most)
    assert _WatchedGate.most < OPERATION_CEILING // 2
    assert body.charge.size == pool.used == _cost(body['rows'])
    release_reply(body)
    assert pool.used == 0


@pytest.mark.slow
def test_a_forty_mib_ascii_property_holding_a_windows_path_is_answered_at_the_floor_pool(monkeypatch):
    # A ~40 MiB ASCII string holding C:\\users (an escaped backslash before a u, no \u escape) is answered by the old
    # path's bound at the floor pool. The writer charged 8 bytes a character for any text with the two characters \u
    # in it, so it refused the value as too large to shape; it now charges what it holds (3 bytes a character), the
    # value is answered, and what shaping really holds (tracemalloc, beside the text the gate's wire reservation
    # holds) stays within what the pool counted, with 32 MiB to spare at most. Allocates about 200 MiB
    import gc
    import tracemalloc

    text = '"' + 'a' * (40 * 1024 * 1024) + ' C:\\\\users"'
    assert agtype_json._widths(text) == agtype_json._ASCII
    pool = _floor_pool()
    _watched(monkeypatch, pool, ('cypher(', [(text,)]))
    backend = GraphBackend(TARGET)
    gc.collect()
    tracemalloc.start()
    try:
        base = tracemalloc.get_traced_memory()[0]
        body, _ = backend.call('query', _READ, None)
        held = tracemalloc.get_traced_memory()[1] - base
    finally:
        tracemalloc.stop()
    (row,) = body['rows']
    tail = b' C:\\\\users"}'
    assert bytes(row[-len(tail) :]) == tail and len(row) == len(text) + len('{"name":}')
    assert held <= _WatchedGate.most + 32 * 1024 * 1024, (held, _WatchedGate.most)
    release_reply(body)
    assert pool.used == 0


class _OwnCapGate(PoolGate):
    """A pool-backed gate whose every reservation past half the pool is refused as the org's cap: a wait that ran out."""

    def reserve(self, size, deadline=None):
        if size > self.pool.capacity // 2:
            self.holder.limit = LIMIT_ORG
            return False
        return super().reserve(size, deadline)


@pytest.mark.parametrize('pool_answer', ['refused past the cap', 'refused, its own cap'])
def test_a_shaping_step_past_the_partys_cap_is_refused_before_writing_however_the_pool_answers(
    monkeypatch, pool_answer
):
    # A row's shaping step past this pool's cap is refused by the pool as oversize
    # (memory.LIMIT_OVERSIZE, which it never grants), and the door answers it as too large to shape, before writing,
    # with nothing held. The mutation pair: a refusal held by an ordinary limit is a wait that ran out (busy), never
    # "too large"
    big = [(_age_list(50_000),)]
    pool = DoorMemory(len(big[0][0]), 1.0)
    gate_class = PoolGate if pool_answer == 'refused past the cap' else _OwnCapGate
    monkeypatch.setattr(graph, '_open_gate', lambda dsn, **kwargs: gate_class(pool, dsn, **kwargs))
    monkeypatch.setattr(
        graph,
        '_driver_connect',
        lambda dsn, **kwargs: FakeConnection([('cypher(', big), ('extversion', [(AGE_VERSION,)])], dsn, kwargs),
    )
    started = _never_written(monkeypatch)
    with pytest.raises(DoorQueryFailure) as info:
        GraphBackend(TARGET).call('query', _READ, None)
    assert started == [] and pool.used == 0
    if pool_answer == 'refused, its own cap':
        assert isinstance(info.value, graph.PoolWaitFailure) and info.value.kind == KIND_BUSY, repr(info.value)
        assert str(info.value) == memory_words('graph', 'org')
        return
    assert isinstance(info.value, DoorMemoryFailure) and info.value.kind == KIND_OVERFLOW, repr(info.value)
    assert str(info.value) == graph.SHAPE_TOO_LARGE.format(held_by=short_of(LIMIT_OVERSIZE, 'graph'))


class _AtOnceGate(PoolGate):
    """A pool-backed gate that can also ask without waiting, as pg_gate.Gate.try_reserve does."""

    def try_reserve(self, size):
        return self.pool.try_reserve(self.holder, size)


@pytest.mark.parametrize('gate_class', [_AtOnceGate, PoolGate], ids=['asks at once', 'cannot ask without waiting'])
def test_a_row_the_writer_charges_past_the_old_bound_is_written_when_the_pool_grants_it_at_once(
    monkeypatch, gate_class
):
    # An ASCII text with one emoji escaped: the writer charges it more than the old path's bound. Past that bound the
    # door asks the pool only at once (never waiting longer than the old path would): granted, the writer writes the
    # row; a gate that cannot ask without waiting leaves it to the old path. Both answer the same row
    text = '"' + 'a' * (256 * 1024) + '\\ud83d\\ude00"'
    assert agtype_json._widths(text) == agtype_json._ASTRAL
    pool = DoorMemory(256 * 1024 * 1024, 1.0)
    monkeypatch.setattr(graph, '_open_gate', lambda dsn, **kwargs: gate_class(pool, dsn, **kwargs))
    monkeypatch.setattr(
        graph,
        '_driver_connect',
        lambda dsn, **kwargs: FakeConnection([('cypher(', [(text,)]), ('extversion', [(AGE_VERSION,)])], dsn, kwargs),
    )
    decoded: List[int] = []
    real = graph.decode_row
    monkeypatch.setattr(graph, 'decode_row', lambda *a, **k: decoded.append(1) or real(*a, **k))
    body, _ = GraphBackend(TARGET).call('query', _READ, None)
    assert _rows(body) == [{'name': 'a' * (256 * 1024) + '\U0001f600'}]
    assert decoded == ([] if gate_class is _AtOnceGate else [1])
    release_reply(body)
    assert pool.used == 0


def test_a_value_that_falls_back_keeps_the_old_bound_and_its_refusal_at_the_floor_pool(monkeypatch):
    # The refusal stays only for what truly cannot fit: a value the writer is not sure of (here a large map out of
    # AGE's order with a repeated key) takes the old path, whose shaping bound passes one operation's largest
    # reservation at the floor pool: refused as too large before it is decoded, nothing held. Its twin in AGE's
    # order, which the writer is sure of, is answered
    entries = 1_500_000
    repeated = '{' + ', '.join(f'"k{i}": {i}' for i in range(entries)) + ', "k0": 0}'
    assert graph._shaping_bound([repeated]) > OPERATION_CEILING
    pool = _floor_pool()
    _watched(monkeypatch, pool, ('cypher(', [(repeated,)]))
    decoded = []
    real = graph.decode_row
    monkeypatch.setattr(graph, 'decode_row', lambda *a, **k: decoded.append(1) or real(*a, **k))
    with pytest.raises(DoorQueryFailure) as info:
        GraphBackend(TARGET).call('query', _READ, None)
    assert isinstance(info.value, DoorMemoryFailure) and info.value.kind == KIND_OVERFLOW, repr(info.value)
    assert str(info.value) == graph.SHAPE_TOO_LARGE.format(held_by=short_of(LIMIT_OVERSIZE, 'graph'))
    assert decoded == [] and pool.used == 0
    del repeated
    ordered = '{' + ', '.join(f'"k{i}": {i}' for i in range(entries)) + '}'
    _watched(monkeypatch, pool, ('cypher(', [(ordered,)]))
    # A map of 1,500,000 entries is shaped near the door's largest: the call takes the door's longest deadline
    body, _ = GraphBackend(TARGET).call('query', {**_READ, 'timeout': graph.MAX_GRAPH_TIMEOUT}, None)
    (row,) = body['rows']
    assert bytes(row[:20]) == b'{"name":{"k0":0,"k1"' and decoded == []
    release_reply(body)
    assert pool.used == 0


def test_an_annotated_value_at_its_token_bound_is_held_within_what_is_charged(monkeypatch):
    # The annotated bound: a ::vertex whose properties hold nested one-element lists up to the token bound, the shape
    # the ANTLR parse holds most for. Its shaping bound counted the objects only; it now counts the parse, and what the
    # whole process holds over the call stays within what the door reserved and the gate's reservation of its wire
    # bytes, with 32 MiB to spare
    import gc

    import psutil

    from ai.common.graph.age.decode import MAX_AGTYPE_TOKENS

    count = (MAX_AGTYPE_TOKENS - 4096) // 4
    props = '{"l": [' + ', '.join('[1]' for _ in range(count)) + ']}'
    text = f'{{"id": 1, "label": "Person", "properties": {props}}}::vertex'
    del props
    wire = len(text.encode('utf-8'))
    pool = _floor_pool()
    _watched(monkeypatch, pool, ('cypher(', [(text,)]))
    decoded: List[int] = []
    real = graph.decode_row
    monkeypatch.setattr(graph, 'decode_row', lambda *a, **k: decoded.append(1) or real(*a, **k))
    backend = GraphBackend(TARGET)
    backend.call('info', {}, None)
    gc.collect()
    process = psutil.Process()
    before = process.memory_info().rss
    high = [before]
    done = threading.Event()

    def sample() -> None:
        while not done.is_set():
            high[0] = max(high[0], process.memory_info().rss)
            time.sleep(0.001)

    sampler = threading.Thread(target=sample, daemon=True)
    sampler.start()
    try:
        # The door's longest deadline, as above: the parse of a value at the token bound takes about half the default
        body, _ = backend.call('query', {**_READ, 'timeout': graph.MAX_GRAPH_TIMEOUT}, None)
    finally:
        done.set()
        sampler.join()
    held = max(high[0], process.memory_info().rss) - before
    charged = _WatchedGate.most + 3 * wire
    # The writer answers it itself: a regression to the old path's parse could hold within its own larger charge
    assert decoded == [], 'the value took the old path'
    assert held <= charged + 32 * 1024 * 1024, (held, charged)
    (row,) = _rows(body)
    assert len(row['name']['properties']['l']) == count
    release_reply(body)
    assert pool.used == 0


def test_an_annotated_value_that_falls_back_at_its_token_bound_is_held_within_what_is_charged(monkeypatch):
    # The annotated bound, on the writer's fallback: a ::vertex whose properties hold nested one-element lists close
    # enough to the token bound that the writer's parse leaves it to the old path, whose ANTLR parse holds most for this
    # shape (about 340 MiB of the process for 0.6 MiB of text). The fallback's bound counts the parse, and what the
    # whole process holds over the call stays within what the door reserved and the gate's reservation of its wire
    # bytes, with 32 MiB to spare
    import gc

    import psutil

    from ai.common.graph.age.decode import MAX_AGTYPE_TOKENS

    count = (MAX_AGTYPE_TOKENS - 512) // 4
    props = '{"l": [' + ', '.join('[1]' for _ in range(count)) + ']}'
    text = f'{{"id": 1, "label": "Person", "properties": {props}}}::vertex'
    del props
    wire = len(text.encode('utf-8'))
    pool = _floor_pool()
    _watched(monkeypatch, pool, ('cypher(', [(text,)]))
    fell: List[int] = []
    real = graph.decode_row
    monkeypatch.setattr(graph, 'decode_row', lambda *a, **k: fell.append(1) or real(*a, **k))
    backend = GraphBackend(TARGET)
    backend.call('info', {}, None)
    gc.collect()
    process = psutil.Process()
    before = process.memory_info().rss
    high = [before]
    done = threading.Event()

    def sample() -> None:
        while not done.is_set():
            high[0] = max(high[0], process.memory_info().rss)
            time.sleep(0.001)

    sampler = threading.Thread(target=sample, daemon=True)
    sampler.start()
    try:
        # The door's longest deadline, as the test above: the parse at the token bound takes about half the default
        body, _ = backend.call('query', {**_READ, 'timeout': graph.MAX_GRAPH_TIMEOUT}, None)
    finally:
        done.set()
        sampler.join()
    held = max(high[0], process.memory_info().rss) - before
    charged = _WatchedGate.most + 3 * wire
    assert fell == [1], 'the value did not take the old path'
    assert held <= charged + 32 * 1024 * 1024, (held, charged)
    (row,) = _rows(body)
    assert len(row['name']['properties']['l']) == count
    release_reply(body)
    assert pool.used == 0


def test_a_row_that_falls_back_checks_the_time_after_the_old_bound_and_before_it_is_decoded(monkeypatch):
    # Failing first: the old path's bound for a row the writer is not sure of (here a map with a repeated key) is
    # asked for after the writer gives back what it held, and that ask may wait in the pool's line. The time was
    # checked before the writer only, so a deadline that passed in that wait went unseen: the row was decoded and
    # the rows returned. Before the writer, the time was checked after that bound; it is again, nothing decoded
    plan = SimpleNamespace(columns=['name'])
    batches = iter([[('{"a": 1, "a": 2}', False)]])
    fell, over, decoded = [], [], []
    real_writer = graph.row_json

    def writer(*args, **kwargs):
        try:
            return real_writer(*args, **kwargs)
        except agtype_json.Fallback:
            fell.append(1)
            raise

    def shaping(bound, kept, cost):
        # The old path's bound, asked for once the writer fell back: the deadline passes in its wait
        if not cost and fell:
            over.append(1)

    def check():
        if over:
            raise DoorQueryFailure(KIND_TIMEOUT, 'the time is over')

    monkeypatch.setattr(graph, 'row_json', writer)
    real_decode = graph.decode_row
    monkeypatch.setattr(graph, 'decode_row', lambda *a, **k: decoded.append(1) or real_decode(*a, **k))
    with pytest.raises(DoorQueryFailure) as info:
        graph._collect_rows(lambda count: next(batches, []), plan, 10, check=check, shaping=shaping, raw=True)
    assert info.value.kind == KIND_TIMEOUT
    assert fell == [1] and over and decoded == []


class _StoppedReader:
    """A node's connection that stopped reading: every drain waits until the test lets it go."""

    def __init__(self) -> None:
        self.go = asyncio.Event()
        self.waiting = asyncio.Event()
        self.data = bytearray()

    def write(self, piece) -> None:
        self.data += bytes(piece)

    async def drain(self) -> None:
        self.waiting.set()
        await self.go.wait()

    def close(self) -> None:
        pass


def test_graph_replies_behind_a_node_that_stopped_reading_stay_counted_until_written(tmp_path, monkeypatch):
    # Through the listener: a node sends four large graph reads on one connection and stops reading its
    # socket. Each operation ends; its reply waits on the connection's write lock. Every reply's rows stay counted
    # in the pool until its frame is written, and the pool is back at its baseline once they are
    from .test_service import Rig

    pool = DoorMemory(256 * 1024 * 1024, 1.0)
    _pooled(monkeypatch, pool, ('cypher(', _LARGE))
    reads = 4

    async def run():
        rig = Rig(tmp_path, page_bytes=64 * 1024 * 1024, memory=pool)
        rig.service._backends['graph'] = lambda target: GraphBackend(
            dataclasses.replace(target, dialect='postgresql', url=URL)
        )
        handles = [await rig.open(door='graph', instance=f'i{n}') for n in range(reads)]
        baseline = pool.used
        writer, written = _StoppedReader(), asyncio.Lock()
        tasks = [
            asyncio.ensure_future(
                rig.service._serve_one(
                    EngineRef('e1'),
                    {
                        'seq': n,
                        'command': 'gw.graph.query',
                        'arguments': {'correlationId': 'c1', 'handle': handle, **_READ},
                    },
                    None,
                    writer,
                    written,
                )
            )
            for n, handle in enumerate(handles)
        ]
        await asyncio.wait_for(writer.waiting.wait(), 10)
        await rig.until(lambda: rig.service.running('e1') == 0, 10)
        await asyncio.sleep(0.1)
        assert not any(task.done() for task in tasks)
        # Every operation ended; one frame is stuck in its write, three wait for the lock: all four counted
        row = RawJSON(json.dumps({'name': 'g' * 20000}, separators=(',', ':')).encode('utf-8'))
        each = _cost([row] * len(_LARGE))
        json_bytes = (len(row) + 1) * len(_LARGE)
        assert pool.used - baseline == reads * each
        assert pool.used - baseline >= reads * json_bytes
        # The node reads again: each frame written gives its reply's bytes back
        writer.go.set()
        await asyncio.wait_for(asyncio.gather(*tasks), 10)
        assert pool.used == baseline
        assert writer.data.count(b'"seq":') == reads

    asyncio.run(run())


def test_an_age_version_without_rules_is_warned_in_the_reply_on_info_and_the_first_query(connect):
    # rocketride_graph gave this warning to the pipeline through rocketlib's warning(); the door answers it in
    # the reply, never only in the server log
    made = connect(('extversion', [('1.4.0',)]), ('cypher(', [('"Ann"',)]))
    backend = GraphBackend(TARGET)
    text = 'no Cypher rules for Apache AGE 1.4.0; using the strict AGE 1.5.0 rules'
    assert graph.AGE_VERSION_WARNING.format(version='1.4.0', default='1.5.0') == text

    body, _ = backend.call('info', {}, None)
    assert body == {'engine': 'age', 'version': '1.4.0', 'warnings': [text]}
    assert backend.call('info', {}, None)[0]['warnings'] == [text]

    first, _ = backend.call('query', {'cypher': READ}, None)
    assert first['warnings'] == [text]
    second, _ = backend.call('query', {'cypher': READ}, None)
    assert 'warnings' not in second
    assert len(made) == 1


def test_a_failed_first_query_leaves_the_warning_for_the_next(connect):
    made = connect(('extversion', [('1.4.0',)]), ('cypher(', Seq(FakePgError('boom'), [('"Ann"',)])))
    backend = GraphBackend(TARGET)
    with pytest.raises(DoorQueryFailure):
        backend.call('query', {'cypher': READ}, None)
    body, _ = backend.call('query', {'cypher': READ}, None)
    assert body['warnings'] and len(made) == 1


def test_an_age_version_with_rules_carries_no_warnings(connect):
    # The mutation pair: 1.5.0 and 1.6.0 have their own rules
    connect(('cypher(', [('"Ann"',)]))
    backend = GraphBackend(TARGET)
    assert 'warnings' not in backend.call('info', {}, None)[0]
    assert 'warnings' not in backend.call('query', {'cypher': READ}, None)[0]


def test_a_database_without_age_is_refused(connect):
    made = connect(('extversion', []))
    with pytest.raises(DoorRefusal) as info:
        GraphBackend(TARGET).call('info', {}, None)
    assert 'Apache AGE' in str(info.value)
    assert made[0].closed


def test_a_connect_failure_names_no_host_user_or_password(connect, monkeypatch, caplog):
    def refuse(dsn, **kwargs):
        raise Exception(
            f'connection to server at "db.example" (10.0.0.1), port 5432 failed: '
            f'password authentication failed for user "tenant_user" ({SECRET})'
        )

    monkeypatch.setattr(graph, '_driver_connect', refuse)
    with caplog.at_level(logging.DEBUG, logger='ai.egress.doors.graph'):
        # A connect or login failure is a DoorConnectFailure, so the listener drops the cached DSN
        with pytest.raises(DoorConnectFailure) as info:
            GraphBackend(TARGET).call('info', {}, None)
    assert str(info.value) == 'cannot connect to the graph database' == graph.CONNECT_FAILED
    for leak in ('db.example', '10.0.0.1', '5432', 'tenant_user', 'tenant', SECRET):
        assert leak not in str(info.value)
        assert leak not in caplog.text
    assert info.value.__cause__ is None and info.value.__suppress_context__


def test_an_unknown_operation_is_refused(connect):
    connect()
    with pytest.raises(DoorRefusal):
        GraphBackend(TARGET).call('begin', {}, None)


def test_libpq_url_drops_the_driver_name():
    assert libpq_url('postgresql+psycopg2://u:p@h/db') == 'postgresql://u:p@h/db'
    assert libpq_url('postgres://u:p@h/db') == 'postgresql://u:p@h/db'
    assert libpq_url('postgresql://u:p@h/db?sslmode=require') == 'postgresql://u:p@h/db?sslmode=require'


# ==== graphs and ensure ======================================================


def test_graphs_lists_names_in_a_read_only_transaction(connect):
    made = connect(('ORDER BY name', [('g1',), ('rocketride',)]))
    body, _ = GraphBackend(TARGET).call('graphs', {}, None)
    assert body == {'graphs': ['g1', 'rocketride']}
    # The door's own statements are bounded by the operation's time left, no longer by a fixed 30 s each
    assert made[0].ops() == [
        READ_ONLY,
        'SELECT name FROM ag_catalog.ag_graph ORDER BY name',
        'COMMIT',
    ]
    assert made[0].log[-5:] == [READ_ONLY, BOUND, 'SELECT name FROM ag_catalog.ag_graph ORDER BY name', BOUND, 'COMMIT']


def test_ensure_creates_a_missing_graph_with_bound_names(connect):
    made = connect((GRAPH_EXISTS, []))
    body, _ = GraphBackend(TARGET).call('ensure', {'graph': 'g1'}, None)
    assert body == {'created': True}
    conn = made[0]
    # ag_catalog first on the path: AGE 1.8's create_graph needs its graphid_ops (live: 42704 without it)
    assert conn.ops() == [
        'SET LOCAL search_path = ag_catalog,"$user",public',
        GRAPH_EXISTS,
        'SELECT ag_catalog.create_graph(%s)',
        'COMMIT',
    ]
    assert ('SELECT ag_catalog.create_graph(%s)', ('g1',)) in conn.calls


def test_ensure_leaves_an_existing_graph(connect):
    made = connect((GRAPH_EXISTS, [(1,)]))
    body, _ = GraphBackend(TARGET).call('ensure', {'graph': 'g1'}, None)
    assert body == {'created': False}
    assert not any('create_graph' in s for s in made[0].log)


def test_ensure_losing_a_race_answers_not_created(connect):
    made = connect(
        (GRAPH_EXISTS, Seq([], [(1,)])),
        ('create_graph', FakePgError('graph "g1" already exists', pgcode='42P06')),
    )
    body, _ = GraphBackend(TARGET).call('ensure', {'graph': 'g1'}, None)
    assert body == {'created': False}
    assert 'ROLLBACK' in made[0].log


def test_ensure_needs_a_graph(connect):
    connect()
    with pytest.raises(ValueError):
        GraphBackend(TARGET).call('ensure', {}, None)


# ==== query ==================================================================

READ = 'MATCH (n:Person) RETURN n.name AS name'
WRITE = "CREATE (n:Person {name: 'Ann'})"


def test_a_read_runs_the_safe_plan_in_a_read_only_transaction(connect):
    made = connect(('cypher(', [('"Ann"',), ('"Bob"',)]))
    body, _ = GraphBackend(TARGET).call('query', {'cypher': READ}, None)
    assert {**body, 'rows': _rows(body)} == {
        'columns': ['name'],
        'rows': [{'name': 'Ann'}, {'name': 'Bob'}],
        'more': False,
    }

    # One row past the cap is asked for, to tell a cut result; the select is byte-guarded
    plan = _plan(READ, limit=1001)
    assert made[0].ops() == [READ_ONLY, *_sent(plan), 'COMMIT']
    assert plan.statements[0] == 'SET LOCAL search_path = ag_catalog,"$user",public'
    assert plan.statements[1] == DEFAULT_TIMEOUT
    assert plan.statements[2].endswith(' LIMIT 1001')
    # The pooler is in transaction mode: every SET is LOCAL or the transaction's own
    for stmt in made[0].log:
        if stmt.startswith('SET '):
            assert stmt.startswith('SET LOCAL ') or stmt == READ_ONLY
    assert not any(s.upper().startswith('LOAD') for s in made[0].log)


#: A write of graph data that calls only listed Cypher functions: allowed on the write path
WRITE_WITH_FUNCTIONS = "CREATE (n:Person {name: toUpper('ann'), at: timestamp()}) SET n.n = size(keys(n))"


def test_a_graph_write_runs_the_raw_plan_limited_to_its_cap_plus_one_and_commits(connect):
    # A write of graph data still runs and commits; what it may call is the list both plans share. Its rows come on
    # the plain cursor (AGE refuses cypher() under DECLARE CURSOR), so its select carries the outer limit cap + 1
    for cypher in (WRITE, WRITE_WITH_FUNCTIONS):
        made = connect(('cypher(', None))
        body, _ = GraphBackend(TARGET).call('query', {'cypher': cypher, 'readOnly': False}, None)
        assert body == {'columns': [], 'rows': [], 'more': False}
        plan = _plan(cypher, mode=TranslateMode.RAW, limit=1001)
        assert made[-1].ops() == [*_sent(plan, columns=('v',)), 'COMMIT']
        assert READ_ONLY not in made[-1].log
        assert plan.statements[-1].endswith(' AS (v agtype) LIMIT 1001')


#: query_to_xml, then one per family the reach rules refuse by name on both plans
POSTGRES_REACH = [
    "RETURN pg_catalog.query_to_xml('<any SQL>',true,false,'')",
    "RETURN query_to_xml('SELECT 1',true,false,'')",
    "RETURN query_to_xml_and_xmlschema('SELECT 1',true,false,'')",
    "RETURN cursor_to_xml('c',1,true,false,'')",
    "RETURN table_to_xml('public.t',true,false,'')",
    "RETURN dblink('host=x','SELECT 1')",
    "RETURN dblink_exec('host=x','DROP TABLE t')",
    "RETURN lo_import('/etc/passwd')",
    "RETURN pg_read_file('postgresql.conf')",
    "RETURN pg_ls_dir('.')",
    "RETURN set_config('work_mem','2GB',false)",
    'RETURN pg_advisory_lock(1)',
    "RETURN pg_notify('c','x')",
    'RETURN pg_sleep(60)',
    'RETURN pg_terminate_backend(1)',
    'RETURN pg_cancel_backend(1)',
    "RETURN nextval('rocketride._ag_label_vertex_id_seq')",
    "RETURN setval('s',1)",
    # inside a write, and back-quoted
    "CREATE (n:P {x: query_to_xml('DELETE FROM public.t',true,false,'')})",
    "MATCH (n) SET n.x = `pg_catalog`.`set_config`('work_mem','2GB',false)",
    # AGE passes only agtype arguments and parses no '::' cast, so the calls above fail in
    # AGE anyway; what DID run on the raw plan were zero-argument functions whose result casts from agtype. Each is
    # refused here, schema-qualified or not, on both plans
    'RETURN pg_catalog.pg_backend_pid()',
    'RETURN pg_catalog.txid_current()',
    'RETURN pg_catalog.random()',
    'RETURN pg_catalog.inet_server_port()',
    'RETURN pg_backend_pid()',
    'RETURN txid_current()',
    'RETURN inet_server_port()',
]


@pytest.mark.parametrize('read_only', [True, False])
@pytest.mark.parametrize('cypher', POSTGRES_REACH)
def test_a_postgres_function_is_refused_before_the_database_on_both_plans(connect, cypher, read_only):
    # The refusal is the door's own firewall, whatever AGE would have done with the text: no statement of the
    # query (not even its search_path or timeout) is sent, only the connect's own AGE check
    made = connect(('cypher(', [('"leaked"',)]))
    with pytest.raises(DoorQueryFailure) as info:
        GraphBackend(TARGET).call('query', {'cypher': cypher, 'readOnly': read_only}, None)
    assert info.value.kind == KIND_QUERY
    assert str(info.value).startswith('Query rejected by firewall (')
    assert re.search(r'\((function_refused|schema_qualified_function|function_not_allowed)\)', str(info.value))
    assert made[0].ops() == []
    assert made[0].received_rows() == 0


@pytest.mark.parametrize('read_only', [True, False])
def test_a_call_is_refused_before_the_database_on_both_plans(connect, read_only):
    made = connect(('cypher(', [('"leaked"',)]))
    with pytest.raises(DoorQueryFailure) as info:
        GraphBackend(TARGET).call('query', {'cypher': 'CALL db.labels()', 'readOnly': read_only}, None)
    assert '(procedure_call)' in str(info.value)
    assert made[0].ops() == []


def test_a_write_on_the_read_only_path_is_refused_before_the_database(connect):
    made = connect()
    with pytest.raises(DoorQueryFailure) as info:
        GraphBackend(TARGET).call('query', {'cypher': WRITE}, None)
    assert info.value.kind == KIND_QUERY
    assert made[0].ops() == []


@pytest.mark.parametrize(
    'cypher',
    [
        # Three inputs that each ran in the READ ONLY transaction, which refuses none of them
        "RETURN pg_catalog.query_to_xml('SELECT * FROM public.t',true,false,'')",
        "RETURN pg_catalog.set_config('work_mem','2GB',false)",
        "RETURN pg_catalog.pg_advisory_lock(pg_catalog.hashtext('rocketride.vector:docs'))",
        # unqualified, a Postgres function is still off the list
        "RETURN set_config('work_mem','2GB',false)",
    ],
)
def test_a_postgres_function_on_the_read_only_path_is_refused_before_the_database(connect, cypher):
    made = connect(('cypher(', [('"leaked"',)]))
    backend = GraphBackend(TARGET)
    with pytest.raises(DoorQueryFailure) as info:
        backend.call('query', {'cypher': cypher}, None)
    assert info.value.kind == KIND_QUERY
    assert 'Cypher functions' in str(info.value)
    assert made[0].ops() == []

    body, _ = backend.call('explain', {'cypher': cypher}, None)
    assert body['valid'] is False and 'Cypher functions' in body['error']
    assert made[0].ops() == []


def test_cypher_functions_still_run_on_the_read_only_path(connect):
    # The mutation pair: the node's own functions pass the list
    made = connect(('cypher(', [('3', '"Ann"')]))
    body, _ = GraphBackend(TARGET).call(
        'query', {'cypher': 'MATCH (n:Person) RETURN count(n) AS c, toUpper(n.name) AS u'}, None
    )
    assert _rows(body) == [{'c': 3, 'u': 'Ann'}]
    assert made[0].log[-1] == 'COMMIT'


def test_a_read_is_cut_at_its_cap_as_the_node_read_it_and_says_so(connect):
    # rocketride_graph's read path limited and cut a read at its cap; only a write over its cap failed. The
    # door reads one row past the cap and answers more: true, so the node asks for its cap
    made = connect(('cypher(', [('"a"',), ('"b"',), ('"c"',), ('"d"',)]))
    body, _ = GraphBackend(TARGET).call('query', {'cypher': READ, 'maxRows': 2}, None)
    assert _rows(body) == [{'name': 'a'}, {'name': 'b'}]
    assert body['more'] is True
    log = made[0].ops()
    assert log[-1] == 'COMMIT' and 'ROLLBACK' not in log
    assert any(' LIMIT 3) AS rr_src_feed ' in s for s in log)
    assert made[0].taken == 3


def test_a_read_that_fits_its_cap_answers_no_more(connect):
    # The mutation pair of the one above: exactly maxRows rows is not a cut result
    connect(('cypher(', [('"a"',), ('"b"',)]))
    body, _ = GraphBackend(TARGET).call('query', {'cypher': READ, 'maxRows': 2}, None)
    assert _rows(body) == [{'name': 'a'}, {'name': 'b'}]
    assert body['more'] is False


def test_a_write_is_limited_to_its_cap_plus_one_then_rolled_back(connect):
    # Failing first: UNWIND range(1,100000000) AS i RETURN i as a write had limit=None on a plain
    # cursor, so libpq held every row before the cap was checked. Its select now carries the outer limit cap + 1,
    # as a write with $params does, so the server sends cap + 1 rows at most; the reader takes them, and the write
    # over its cap is rolled back as before
    cypher = 'UNWIND range(1, 100000000) AS i RETURN i'
    made = connect(('cypher(', [(str(i),) for i in range(1, 51)]))
    with pytest.raises(DoorQueryFailure) as info:
        GraphBackend(TARGET).call('query', {'cypher': cypher, 'readOnly': False, 'maxRows': 3}, None)
    assert info.value.kind == KIND_OVERFLOW
    assert any(' AS (c0 agtype) LIMIT 4) AS rr_src_feed ' in s for s in made[0].log)
    assert made[0].taken == 4
    assert made[0].log[-1] == 'ROLLBACK' and 'COMMIT' not in made[0].ops()


def test_a_read_is_fetched_only_to_the_row_that_passes_the_byte_cap(connect, monkeypatch):
    # Each row is {"name":"<40 x>"}: 51 bytes as JSON, 52 with its comma; the result starts at 2 ("[]"), so
    # row 20 is the first past 1000 bytes. The reading stops at it: the reader never takes row 21
    made = connect(('cypher(', [('"' + 'x' * 40 + '"',) for _ in range(100)]))
    monkeypatch.setattr(graph, 'MAX_RESULT_BYTES', 1000)
    with pytest.raises(DoorQueryFailure) as info:
        GraphBackend(TARGET).call('query', {'cypher': READ}, None)
    assert info.value.kind == KIND_OVERFLOW
    assert made[0].taken == 20
    assert made[0].log[-1] == 'ROLLBACK'


def test_a_read_just_under_the_byte_cap_is_whole(connect, monkeypatch):
    # The mutation pair of the one above: 19 such rows are 990 bytes, under the cap
    made = connect(('cypher(', [('"' + 'x' * 40 + '"',) for _ in range(19)]))
    monkeypatch.setattr(graph, 'MAX_RESULT_BYTES', 1000)
    body, _ = GraphBackend(TARGET).call('query', {'cypher': READ}, None)
    assert len(body['rows']) == 19 and body['more'] is False
    assert made[0].log[-1] == 'COMMIT'


def test_fetch_batches_grow_with_the_room_left_and_never_pass_the_batch_cap(connect):
    made = connect(('cypher(', [('1',) for _ in range(1200)]))
    body, _ = GraphBackend(TARGET).call('query', {'cypher': 'MATCH (n) RETURN 1 AS x', 'maxRows': 1100}, None)
    assert len(body['rows']) == 1100 and body['more'] is True
    fetches = made[0].fetches
    assert fetches[0] == 1 and max(fetches) == graph.FETCH_BATCH
    assert made[0].taken == 1101


def test_a_write_with_params_is_limited_to_its_cap_plus_one(connect):
    # A plan with $params gets its rows from EXECUTE on the plain cursor, as every plan does, so the PREPAREd select
    # carries the outer limit cap + 1 (a write cut by it is over its cap and rolled back anyway)
    cypher = 'UNWIND $rows AS r CREATE (n:P {x: r}) RETURN n.x AS x'
    made = connect(('EXECUTE _rr_age_', [(str(i),) for i in range(1, 4)]))
    with pytest.raises(DoorQueryFailure) as info:
        GraphBackend(TARGET).call(
            'query', {'cypher': cypher, 'params': {'rows': [1, 2, 3]}, 'readOnly': False, 'maxRows': 2}, None
        )
    assert info.value.kind == KIND_OVERFLOW
    assert str(info.value) == 'the query returned more than 2 rows; nothing was committed'
    prepare = next(s for s in made[0].log if s.startswith('PREPARE _rr_age_'))
    assert ' AS (c0 agtype) LIMIT 3) AS rr_src_feed ' in prepare
    assert 'COMMIT' not in made[0].ops()


# The audit's input, scaled: UNWIND range(1,$n) AS i RETURN range(1,1000000) with n = 25001, every row megabytes
AUDIT_PARAMS = 'UNWIND range(1, $n) AS i RETURN range(1, 1000000) AS r'


def test_the_byte_guard_is_this_text():
    # The exact text: the size once per row under OFFSET 0, the running total over a window with no
    # ORDER BY, values only within the cap, the flag last. No WHERE on the running total: it let
    # no row past the crossing through, so a FETCH holding the crossing row scanned the rest of the result to
    # fill itself, up to the statement timeout; every row is sent, past the crossing as NULLs and the flag
    select = "SELECT * FROM cypher('g', $$RETURN 1$$) AS (c0 agtype, c1 agtype) LIMIT 3"
    assert graph.byte_guard(select, ['c0', 'c1'], 'feed', cap=1000) == (
        'SELECT CASE WHEN (rr_total_feed OPERATOR(pg_catalog.<=) 1000) THEN rr_run_feed.c0 END AS c0, '
        'CASE WHEN (rr_total_feed OPERATOR(pg_catalog.<=) 1000) THEN rr_run_feed.c1 END AS c1, '
        '(rr_total_feed OPERATOR(pg_catalog.>) 1000) AS rr_over_feed '
        'FROM (SELECT rr_sized_feed.*, pg_catalog.sum(rr_row_feed) OVER (ROWS BETWEEN UNBOUNDED PRECEDING AND '
        'CURRENT ROW) AS rr_total_feed '
        'FROM (SELECT rr_src_feed.c0, rr_src_feed.c1, '
        '(COALESCE(pg_catalog.octet_length((ROW(rr_src_feed.c0))::pg_catalog.text)::pg_catalog.int8, 0) '
        'OPERATOR(pg_catalog.+) '
        'COALESCE(pg_catalog.octet_length((ROW(rr_src_feed.c1))::pg_catalog.text)::pg_catalog.int8, 0)) '
        'AS rr_row_feed '
        f'FROM ({select}) AS rr_src_feed OFFSET 0) AS rr_sized_feed) AS rr_run_feed'
    )
    assert 'WHERE' not in graph.byte_guard('SELECT a FROM t', ['a'], 'feed', cap=1000)
    # The graph door's own form differs only in how a value becomes text
    agtype = graph.byte_guard(select, ['c0', 'c1'], 'feed', cap=1000, text_of=graph.AGTYPE_TEXT)
    assert agtype == _wrap(select, ('c0', 'c1'), 1000)


def test_an_agtype_value_is_sized_by_agtypes_own_output_function():
    # On AGE 1.8.0 (failing first): octet_length(c0::text) sent every RETURN of a node, an edge or a path to
    # agtype_to_text, which refuses them ("agtype_value_to_text: unsupported argument agtype 6"). The size is now the
    # length of agtype_out's text, the type's output function, which writes every agtype value; the cast is gone
    plan = _plan('MATCH (n:P) RETURN n', limit=11)
    sent = graph._size_guarded(plan, 'feed')
    assert graph.AGTYPE_TEXT == 'pg_catalog.textin(ag_catalog.agtype_out({}))'
    assert (
        '(COALESCE(pg_catalog.octet_length(pg_catalog.textin(ag_catalog.agtype_out(rr_src_feed.c0)))'
        '::pg_catalog.int8, 0)) AS rr_row_feed' in sent
    )
    assert '::pg_catalog.text' not in sent
    # The $params PREPARE is sized the same way
    plan = _plan('MATCH (n:P) WHERE n.k = $k RETURN n', params={'k': 1}, limit=11)
    prepare = graph._size_guarded(plan, 'feed')
    assert 'ag_catalog.agtype_out(rr_src_feed.c0)' in prepare and '::pg_catalog.text' not in prepare


def test_the_byte_guard_per_row_and_with_a_keep_condition():
    # The vector door's two other forms: render holds each row to the cap alone; a search sends only the rows it
    # keeps. The per-row form has no window and no WHERE
    assert graph.byte_guard('SELECT a FROM t', ['a'], 's1', cap=9, running=False, keep='a > 0') == (
        'SELECT CASE WHEN (rr_row_s1 OPERATOR(pg_catalog.<=) 9) THEN rr_sized_s1.a END AS a, '
        '(rr_row_s1 OPERATOR(pg_catalog.>) 9) AS rr_over_s1 '
        'FROM (SELECT rr_src_s1.a, (COALESCE(pg_catalog.octet_length((ROW(rr_src_s1.a))::pg_catalog.text)'
        '::pg_catalog.int8, 0)) AS rr_row_s1 FROM (SELECT a FROM t) AS rr_src_s1 WHERE a > 0 OFFSET 0) AS rr_sized_s1'
    )


def test_a_column_is_sized_as_its_row_text_which_no_users_cast_can_shrink():
    # Failing first: the vector door sized col::text, and the owner of a type (a composite a tenant
    # made, a column altered to it) can CREATE CAST it to text with a function answering '', so a value of any size
    # counted 0 and passed the cap. A one-column ROW is written by record_out with the type's own output function,
    # the one the wire uses, and only a superuser can cast a record
    text = graph.byte_guard('SELECT a FROM t', ['a'], 's1', cap=9)
    assert 'pg_catalog.octet_length((ROW(rr_src_s1.a))::pg_catalog.text)' in text
    assert 'rr_src_s1.a::pg_catalog.text' not in text
    # The mutation pair: a caller's own text_of (the graph door's agtype output function) is kept as it is
    agtype = graph.byte_guard('SELECT a FROM t', ['a'], 's1', cap=9, text_of=graph.AGTYPE_TEXT)
    assert 'pg_catalog.textin(ag_catalog.agtype_out(rr_src_s1.a))' in agtype and 'ROW(' not in agtype


def test_every_internal_name_carries_the_calls_random_suffix(monkeypatch):
    # Two calls, two suffixes: no column of the select can be called an internal name
    monkeypatch.undo()
    first, second = graph._guard_suffix(), graph._guard_suffix()
    assert first != second and re.fullmatch(r'[0-9a-f]{8}', first)
    text = graph.byte_guard('SELECT 1 AS a', ['a'], first, cap=5)
    assert {f'rr_{part}_{first}' for part in ('src', 'sized', 'run', 'row', 'total', 'over')} <= set(
        re.findall(r'rr_[a-z]+_[0-9a-f]{8}', text)
    )


def test_a_read_is_bounded_in_bytes_on_the_server_through_the_cursor(connect):
    # Failing first: the select was sent as the layer wrote it, so the cursor could bring back rows of any size. It
    # is now the select wrapped in the byte guard, on the plain cursor
    made = connect(('cypher(', [('"Ann"',)]))
    GraphBackend(TARGET).call('query', {'cypher': READ}, None)
    plan = _plan(READ, limit=1001)
    assert _wrap(plan.statements[plan.result_index]) in made[0].log
    assert plan.statements[plan.result_index] not in made[0].log


def test_the_cursor_receives_no_value_past_the_byte_cap(connect, monkeypatch):
    # One small row ({"name":"a"}, 13 bytes with its comma), then 100 rows of 600 bytes, under a 1000-byte cap. The
    # plain cursor's whole result is in libpq's buffer: without the guard all 100 large ones, 60 KB. Under the guard
    # it holds one 600-byte row, then the row that crosses the cap and every row after it as NULLs and the flag (a
    # few bytes each): no more than the cap of values ever reaches the door. A 14-byte threshold lets the second
    # fetch ask for (1000 - 15) // 14 = 70 rows
    monkeypatch.setattr(graph, 'MAX_RESULT_BYTES', 1000)
    monkeypatch.setattr(graph, 'FETCH_ROW_THRESHOLD', 14)
    big = '"' + 'x' * 598 + '"'
    made = connect(('cypher(', [('"a"',)] + [(big,)] * 100))
    with pytest.raises(DoorQueryFailure) as info:
        GraphBackend(TARGET).call('query', {'cypher': READ}, None)
    assert info.value.kind == KIND_OVERFLOW
    served = made[0].served
    assert served[:2] == [('"a"', False), (big, False)]
    assert served[2:] == [(None, True)] * 99
    assert sum(len(value or '') for value, _ in made[0].fetched) <= 1000
    # The reader refuses at the first flagged row and takes nothing more: two fetches. libpq holds the whole result,
    # past the crossing NULLs and the flag only
    assert made[0].fetches == [1, 70] and made[0].taken == 71
    assert made[0].received_rows() == 101
    assert made[0].log[-1] == 'ROLLBACK'


def test_one_row_over_the_cap_never_reaches_the_door(connect, monkeypatch):
    # A row over the cap by itself is sent NULL with the flag, never its value, and so
    # is every row after it; the reader stops at the first
    monkeypatch.setattr(graph, 'MAX_RESULT_BYTES', 1000)
    made = connect(('cypher(', [('"' + 'x' * 5000 + '"',), ('"b"',)]))
    with pytest.raises(DoorQueryFailure) as info:
        GraphBackend(TARGET).call('query', {'cypher': READ}, None)
    assert info.value.kind == KIND_OVERFLOW
    assert made[0].served == [(None, True)] * 2
    assert made[0].fetches == [1]


def test_the_cursor_under_the_byte_cap_is_whole_and_its_flag_is_not_a_column(connect, monkeypatch):
    # The mutation pair of the two above: within the cap every row comes back, in order, without the flag
    monkeypatch.setattr(graph, 'MAX_RESULT_BYTES', 1000)
    made = connect(('cypher(', [('"a"',), ('"' + 'x' * 600 + '"',), ('"c"',)]))
    body, _ = GraphBackend(TARGET).call('query', {'cypher': READ}, None)
    assert _rows(body) == [{'name': 'a'}, {'name': 'x' * 600}, {'name': 'c'}]
    assert all(over is False for *_, over in made[0].served)
    assert made[0].log[-1] == 'COMMIT'


def test_a_params_plan_is_bounded_in_bytes_on_the_server(connect, monkeypatch):
    # The EXECUTE result is buffered whole by libpq, and the LIMIT bounds its rows, not its bytes. The
    # PREPARE's select is the layer's own, envelope, $1 and LIMIT unchanged, wrapped in the same byte guard as a
    # select without $params: from the crossing row on every row is sent NULL with its flag
    monkeypatch.setattr(graph, 'MAX_RESULT_BYTES', 1000)
    made = connect(('EXECUTE _rr_age_', []))
    GraphBackend(TARGET).call('query', {'cypher': AUDIT_PARAMS, 'params': {'n': 25001}, 'maxRows': 25000}, None)
    prepare = next(s for s in made[0].log if s.startswith('PREPARE _rr_age_'))
    name = prepare.split('(', 1)[0][len('PREPARE ') :]
    plan = _plan(AUDIT_PARAMS, params={'n': 25001}, limit=25001)
    select = plan.statements[plan.result_index - 1].split(' AS ', 1)[1]
    assert select.startswith("SELECT * FROM cypher('rocketride', ") and ', $1) AS (c0 agtype) LIMIT 25001' in select
    assert prepare == f'PREPARE {name}(agtype) AS ' + _wrap(select, cap=1000)


def test_a_params_plan_whose_rows_pass_the_byte_cap_is_refused_as_they_arrive(connect, monkeypatch):
    # The audit's 25001 rows of 302 bytes as agtype text: the server sends three, then the fourth (past 1000
    # bytes) and every row after it NULL and flagged. libpq's buffer holds the LIMIT's rows, but at most 1000
    # bytes of values (the rest a NULL and a flag each), never the 7.5 MB; the reader refuses the first flagged
    # row without decoding it, and takes no row past it
    monkeypatch.setattr(graph, 'MAX_RESULT_BYTES', 1000)
    made = connect(('EXECUTE _rr_age_', [('"' + 'x' * 300 + '"',)] * 25001))
    with pytest.raises(DoorQueryFailure) as info:
        GraphBackend(TARGET).call('query', {'cypher': AUDIT_PARAMS, 'params': {'n': 25001}, 'maxRows': 25000}, None)
    assert info.value.kind == KIND_OVERFLOW
    served = made[0].served
    assert len(served) == made[0].received_rows('EXECUTE') == 25001
    assert all(over is False for _, over in served[:3]) and served[3:] == [(None, True)] * 24998
    assert sum(len(value or '') for value, _ in served) <= 1000
    assert made[0].taken == 4
    assert made[0].log[-1] == 'ROLLBACK' and 'COMMIT' not in made[0].ops()
    # A prepared statement survives ROLLBACK: the refusal frees it in the same transaction, as a failed EXECUTE does
    log = made[0].ops()
    assert log.index(next(s for s in log if s.startswith('DEALLOCATE _rr_age_'))) == len(log) - 2


def test_a_params_plan_over_the_cap_by_the_doors_own_measure_is_refused_at_that_row(connect, monkeypatch):
    # The client's JSON measure holds too: the third row (402 bytes as agtype text, 409 as JSON) passes 1000 by
    # the door's measure (2 + 3 * 409) before the server's (3 * 402 = 1206 is over too, so it is also the flagged
    # one): the reader refuses at the third row either way, and takes no row past it
    monkeypatch.setattr(graph, 'MAX_RESULT_BYTES', 1000)
    made = connect(('EXECUTE _rr_age_', [('"' + 'x' * 400 + '"',)] * 10))
    with pytest.raises(DoorQueryFailure) as info:
        GraphBackend(TARGET).call('query', {'cypher': AUDIT_PARAMS, 'params': {'n': 10}}, None)
    assert info.value.kind == KIND_OVERFLOW
    assert made[0].taken == 3


def test_the_doors_own_measure_refuses_before_the_servers_when_json_is_larger(connect, monkeypatch):
    # Rows the server's text measure keeps under the cap (31 bytes each: 30 rows are 930) but JSON grows past it
    # ({"r":"..."} is 38 bytes with its comma): the reader's own check refuses at the 27th row, no flag needed
    monkeypatch.setattr(graph, 'MAX_RESULT_BYTES', 1000)
    made = connect(('EXECUTE _rr_age_', [('"' + 'x' * 29 + '"',)] * 30))
    with pytest.raises(DoorQueryFailure) as info:
        GraphBackend(TARGET).call('query', {'cypher': AUDIT_PARAMS, 'params': {'n': 30}}, None)
    assert info.value.kind == KIND_OVERFLOW
    assert not any(over for *_, over in made[0].served)
    assert made[0].taken == 27


def test_a_params_plan_under_the_byte_cap_is_whole_and_its_flag_is_not_a_column(connect, monkeypatch):
    # The mutation pair of the two above: two such rows fit, and come back without the guard's flag
    monkeypatch.setattr(graph, 'MAX_RESULT_BYTES', 1000)
    made = connect(('EXECUTE _rr_age_', [('"' + 'x' * 400 + '"',)] * 2))
    body, _ = GraphBackend(TARGET).call('query', {'cypher': AUDIT_PARAMS, 'params': {'n': 2}}, None)
    assert {**body, 'rows': _rows(body)} == {'columns': ['r'], 'rows': [{'r': 'x' * 400}] * 2, 'more': False}
    assert made[0].log[-1] == 'COMMIT'


def _no_limit(select):
    """The select without its outer limit: on the plain cursor libpq would hold every row of it."""
    return select[: select.rindex(' LIMIT ')]


@pytest.mark.parametrize('reshape', [lambda s: s.replace(' AS (c0 agtype)', ' AS (c0 agtype, c1 agtype)'), _no_limit])
def test_a_params_plan_the_guard_cannot_bound_is_never_sent(connect, monkeypatch, reshape):
    # Fail closed: a PREPARE not of the translation layer's shape would be buffered whole, its bytes unbounded, and
    # one without its outer LIMIT with its rows unbounded, so nothing is run
    real = graph.translate

    def reshaped(*args, **kwargs):
        plan = real(*args, **kwargs)
        plan.statements[plan.result_index - 1] = reshape(plan.statements[plan.result_index - 1])
        return plan

    monkeypatch.setattr(graph, 'translate', reshaped)
    made = connect(('EXECUTE _rr_age_', [('1',)]))
    with pytest.raises(DoorQueryFailure) as info:
        GraphBackend(TARGET).call('query', {'cypher': AUDIT_PARAMS, 'params': {'n': 1}}, None)
    assert info.value.kind == KIND_QUERY and str(info.value) == graph.GUARD_SHAPE
    assert made[0].ops() == []


@pytest.mark.parametrize(
    'reshape, read_only',
    [
        (lambda s: s.replace(' AS (c0 agtype)', ' AS (c0 agtype, c1 agtype)'), True),
        (lambda s: s.replace('SELECT * FROM cypher(', 'SELECT c0 FROM cypher('), True),
        (lambda s: s + ' ORDER BY 1', True),
        (_no_limit, True),
        (_no_limit, False),
    ],
)
def test_a_plan_without_params_the_guard_cannot_bound_is_never_sent(connect, monkeypatch, reshape, read_only):
    # A plan without $params fails closed too: a select not of the layer's shape would be sent with its bytes
    # unbounded, one without its outer LIMIT with its rows unbounded (a write's too: it gets the LIMIT as a read does)
    real = graph.translate

    def reshaped(*args, **kwargs):
        plan = real(*args, **kwargs)
        plan.statements[plan.result_index] = reshape(plan.statements[plan.result_index])
        return plan

    monkeypatch.setattr(graph, 'translate', reshaped)
    made = connect(('cypher(', [('"Ann"',)]))
    with pytest.raises(DoorQueryFailure) as info:
        GraphBackend(TARGET).call('query', {'cypher': READ, 'readOnly': read_only}, None)
    assert info.value.kind == KIND_QUERY and str(info.value) == graph.GUARD_SHAPE
    assert made[0].ops() == []


def test_a_write_without_return_with_params_is_guarded_on_its_one_column(connect):
    made = connect(('EXECUTE _rr_age_', []))
    cypher = 'UNWIND $rows AS r CREATE (n:P {x: r})'
    GraphBackend(TARGET).call('query', {'cypher': cypher, 'params': {'rows': [1]}, 'readOnly': False}, None)
    prepare = next(s for s in made[0].log if s.startswith('PREPARE _rr_age_'))
    # The select inside the guard's FROM ( ... ) AS rr_src_feed: up to the wrapper's own closing parenthesis, which
    # is not the select's (the old pattern ended its group on that one, so the select seemed to end in "LIMIT 1001)")
    select = re.search(r'FROM \((SELECT \* FROM cypher\(.*?)\) AS rr_src_feed ', prepare).group(1)
    assert select.endswith(') AS (v agtype) LIMIT 1001')
    assert select.count('(') == select.count(')')
    assert prepare == prepare.split(' AS ', 1)[0] + ' AS ' + _wrap(select, columns=('v',))


def test_after_one_large_row_every_fetch_takes_one_row(connect, monkeypatch):
    # Failing first: the batch followed the largest row so far, so a 209-byte first row let the next fetch take 500
    # rows of any size. Once a row passes FETCH_ROW_THRESHOLD every fetch takes one, so no batch holds two such rows
    monkeypatch.setattr(graph, 'FETCH_ROW_THRESHOLD', 100)
    made = connect(('cypher(', [('"' + 'x' * 200 + '"',)] + [('"' + 'y' * 50 + '"',)] * 600))
    body, _ = GraphBackend(TARGET).call('query', {'cypher': READ, 'maxRows': 50}, None)
    assert len(body['rows']) == 50 and body['more'] is True
    assert made[0].fetches == [1] * 51
    assert made[0].taken == 51


def test_batches_below_the_threshold_are_bounded_by_the_room_left(connect, monkeypatch):
    # The mutation pair: rows under the threshold batch, as many as fit the room left at the threshold's size each
    monkeypatch.setattr(graph, 'FETCH_ROW_THRESHOLD', 100)
    monkeypatch.setattr(graph, 'MAX_RESULT_BYTES', 1000)
    made = connect(('cypher(', [('1',)] * 600))
    body, _ = GraphBackend(TARGET).call('query', {'cypher': 'MATCH (n) RETURN 1 AS x', 'maxRows': 50}, None)
    assert len(body['rows']) == 50 and body['more'] is True
    # {"x":1} is 8 bytes with its comma: after one row (10 bytes kept) 9 more fit at 100 bytes each, and so on
    fetches = made[0].fetches
    assert fetches[0] == 1 and fetches[1] == (1000 - 10) // 100
    assert all(f * 100 <= 1000 for f in fetches)


def test_a_write_over_the_row_cap_saves_nothing(connect):
    made = connect(('cypher(', [('1',), ('2',)]))
    with pytest.raises(DoorQueryFailure) as info:
        GraphBackend(TARGET).call(
            'query', {'cypher': 'CREATE (n:P) RETURN n.x AS x', 'readOnly': False, 'maxRows': 1}, None
        )
    assert info.value.kind == KIND_OVERFLOW
    assert 'COMMIT' not in made[0].ops()


def test_a_write_within_the_row_cap_answers_its_rows_and_commits(connect):
    # The mutation pair of the one above: a write whose rows fit its cap
    made = connect(('cypher(', [('1',)]))
    body, _ = GraphBackend(TARGET).call(
        'query', {'cypher': 'CREATE (n:P) RETURN n.x AS x', 'readOnly': False, 'maxRows': 1}, None
    )
    assert _rows(body) == [{'x': 1}] and body['more'] is False
    assert made[0].log[-1] == 'COMMIT'


def test_a_result_over_the_size_cap_is_an_overflow(connect, monkeypatch):
    made = connect(('cypher(', [('"a long enough value"',)]))
    monkeypatch.setattr(graph, 'MAX_RESULT_BYTES', 10)
    with pytest.raises(DoorQueryFailure) as info:
        GraphBackend(TARGET).call('query', {'cypher': READ}, None)
    assert info.value.kind == KIND_OVERFLOW
    assert made[0].log[-1] == 'ROLLBACK'


@pytest.mark.parametrize('value', [0, -1, True, '5', 2.5])
def test_max_rows_must_be_a_positive_whole_number(connect, value):
    made = connect()
    with pytest.raises(ValueError):
        GraphBackend(TARGET).call('query', {'cypher': READ, 'maxRows': value}, None)
    assert made == []


def test_max_rows_over_the_door_cap_is_an_overflow_before_anything_runs(connect):
    made = connect()
    with pytest.raises(DoorQueryFailure) as info:
        GraphBackend(TARGET).call('query', {'cypher': READ, 'maxRows': 25001}, None)
    assert info.value.kind == KIND_OVERFLOW
    assert made == []


@pytest.mark.parametrize(
    'timeout, expected',
    [(5, '5000ms'), (0.5, '500ms'), (300, '300000ms'), (600, '600000ms'), (601, '600000ms'), (3600, '600000ms')],
)
def test_the_timeout_is_a_local_statement_timeout(connect, timeout, expected):
    made = connect(('cypher(', []))
    GraphBackend(TARGET).call('query', {'cypher': READ, 'timeout': timeout}, None)
    assert f"SET LOCAL statement_timeout = '{expected}'" in made[0].log


@pytest.mark.parametrize('timeout', [0, -1, True, '30', float('nan'), 10**400])
def test_a_timeout_that_is_not_a_positive_number_is_refused(connect, timeout):
    # 10**400 is valid JSON; float() of it raised OverflowError, answered as a transport failure
    made = connect()
    with pytest.raises(ValueError):
        GraphBackend(TARGET).call('query', {'cypher': READ, 'timeout': timeout}, None)
    assert made == []


def test_a_statement_over_its_timeout_is_a_timeout(connect):
    made = connect(('cypher(', FakePgError('canceling statement due to statement timeout', pgcode='57014')))
    with pytest.raises(DoorQueryFailure) as info:
        GraphBackend(TARGET).call('query', {'cypher': READ}, None)
    assert info.value.kind == KIND_TIMEOUT
    assert made[0].log[-1] == 'ROLLBACK'


def test_a_timeout_after_the_operations_rows_waited_for_the_pool_is_a_memory_refusal_naming_the_limit(
    connect, monkeypatch
):
    # memory rule 3: the waits took half the operation's time, so its timeout is the pool's (class memory),
    # its kind still timeout, the limit that held the wait named, then the door's own timeout words
    begun = []
    monkeypatch.setattr(FakeGate, 'begin_operation', lambda self, budget=None: begun.append(budget), raising=False)
    monkeypatch.setattr(FakeGate, 'pool_waited', lambda self: 6.0, raising=False)
    monkeypatch.setattr(FakeGate, 'wait_limit', lambda self: 'person', raising=False)
    connect(('cypher(', FakePgError('canceling statement due to statement timeout', pgcode='57014')))
    backend = GraphBackend(TARGET)
    with pytest.raises(DoorQueryFailure) as info:
        backend.call('query', {'cypher': READ, 'timeout': 12}, None)
    failure = info.value
    assert isinstance(failure, graph.PoolWaitFailure) and failure.error_class == 'memory', repr(failure)
    assert failure.kind == KIND_TIMEOUT
    assert str(failure) == waited_words('graph', 'person', graph.TIME_OVER.format(seconds=12)), str(failure)
    assert str(failure).startswith("your share of the server's memory for graph door results was in use")
    # The gate began the operation (at its connect) on the call's own budget: one for every gate of it
    assert begun == [backend._wait_budget] and begun[0] is not None
    # Waits that took less than half the time leave a slow statement's own words, class query
    monkeypatch.setattr(FakeGate, 'pool_waited', lambda self: 5.9, raising=False)
    connect(('cypher(', FakePgError('canceling statement due to statement timeout', pgcode='57014')))
    with pytest.raises(DoorQueryFailure) as info:
        GraphBackend(TARGET).call('query', {'cypher': READ, 'timeout': 12}, None)
    assert not isinstance(info.value, graph.PoolWaitFailure) and info.value.error_class == 'query'
    # The budget's own count decides as the gate's does: waits on the call's budget past half are the pool's
    monkeypatch.setattr(FakeGate, 'pool_waited', lambda self: 0.0, raising=False)
    connect(('cypher(', FakePgError('canceling statement due to statement timeout', pgcode='57014')))
    budgeted = GraphBackend(TARGET)
    real_arm = budgeted._arm_gate

    def arm_and_wait() -> None:
        real_arm()
        budgeted._wait_budget.waited, budgeted._wait_budget.limit = 7.0, 'owner'

    budgeted._arm_gate = arm_and_wait
    with pytest.raises(DoorQueryFailure) as info:
        budgeted.call('query', {'cypher': READ, 'timeout': 12}, None)
    assert isinstance(info.value, graph.PoolWaitFailure)
    assert str(info.value) == waited_words('graph', 'owner', graph.TIME_OVER.format(seconds=12))
    # The mutation pair: an operation that never waited keeps the database's own words, class query
    monkeypatch.setattr(FakeGate, 'pool_waited', lambda self: 0.0, raising=False)
    connect(('cypher(', FakePgError('canceling statement due to statement timeout', pgcode='57014')))
    with pytest.raises(DoorQueryFailure) as info:
        GraphBackend(TARGET).call('query', {'cypher': READ}, None)
    assert not isinstance(info.value, graph.PoolWaitFailure) and info.value.error_class == 'query'
    assert info.value.kind == KIND_TIMEOUT and 'statement timeout' in str(info.value)


@pytest.mark.parametrize(
    'answer',
    [
        FakePgError('canceling statement due to statement timeout', pgcode='57014'),
        FakePgError('canceling statement due to user request', pgcode='57014'),
        FakePgError('column "x" does not exist', pgcode='42703'),
    ],
)
def test_a_failed_or_cancelled_query_gives_its_gate_reservation_back(connect, answer):
    # Failing first if the release ran on success only: every operation's end, failed or cancelled,
    # gives the byte pool its reservation back and sets the gate's default to the cap again
    made = connect(('cypher(', answer))
    backend = GraphBackend(TARGET)
    with pytest.raises(DoorQueryFailure):
        backend.call('query', {'cypher': READ}, None)
    gate = made[0].gate
    # One release for the operation (its connect included), though it failed
    assert gate.released == 1 and gate.defaults[-1] == (None, None)
    # A refusal before anything is sent ends the operation the same way
    with pytest.raises(DoorQueryFailure):
        backend.call('query', {'cypher': 'RETURN pg_catalog.pg_backend_pid()'}, None)
    assert gate.released == 2 and gate.defaults[-1] == (None, None)


# ==== One deadline per operation, and its cancel ==============================


def _jump(now, seconds, answer=None):
    """A script answer that moves the fake clock on by ``seconds`` when its statement runs."""

    def run(conn):
        now[0] += seconds
        return answer

    return run


def _in_thread(fn):
    """Run ``fn`` on a thread of its own; returns the thread and a box for its result or its exception."""
    box = {}

    def run():
        try:
            box['value'] = fn()
        except BaseException as e:  # noqa: BLE001 - handed back to the test
            box['error'] = e

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread, box


def test_every_statement_and_commit_is_bounded_by_the_time_left(connect, monkeypatch):
    # Failing first: the plan's own SET LOCAL statement_timeout gave every statement after it the whole timeout
    # again. Now each statement and the COMMIT is sent after the bound of the time left: 10 s of a 30 s query pass
    # at the plan's search_path, and the select and the COMMIT get the 20 s left, not the plan's 30 s
    now = [1000.0]
    monkeypatch.setattr(graph, '_now', lambda: now[0])
    made = connect(('search_path', _jump(now, 10.0)), ('cypher(', [('1',)] * 3))
    body, _ = GraphBackend(TARGET).call('query', {'cypher': 'MATCH (n) RETURN 1 AS x', 'timeout': 30}, None)
    assert len(body['rows']) == 3 and made[0].log[-1] == 'COMMIT'
    trail = made[0].trail
    # Every statement but SET TRANSACTION READ ONLY, and every COMMIT, comes right after a bound
    for index, (text, _) in enumerate(trail):
        if text not in (BOUND, READ_ONLY):
            assert trail[index - 1][0] == BOUND, text
    # The plan's reset to its whole timeout bounds nothing: the next bound is the time left
    reset = trail.index((DEFAULT_TIMEOUT, None))
    assert trail[reset + 1] == (BOUND, (20000,))
    select = next(index for index, (text, _) in enumerate(trail) if 'cypher(' in text)
    assert trail[select - 1] == (BOUND, (20000,))
    assert trail[-2:] == [(BOUND, (20000,)), ('COMMIT', None)]


def test_a_statement_carries_its_bound_in_the_same_round_trip(connect):
    # The bound must not double the round trips. Each statement goes as one string, its bound first (the guarded
    # select too); the bound goes alone only before connection.commit()
    made = connect(('cypher(', [('"Ann"',)]))
    GraphBackend(TARGET).call('query', {'cypher': READ}, None)
    trips = made[0].round_trips
    for text in trips:
        assert _BOUND_PREFIX.match(text) or text in (BOUND, READ_ONLY), text
    # Alone: before the connect's COMMIT and the query's COMMIT
    assert trips.count(BOUND) == 2
    assert sum(1 for text in trips if _BOUND_PREFIX.match(text)) == 4


def test_a_fast_call_is_untouched_by_its_bounds(connect, monkeypatch):
    # The mutation pair: within its time a call runs as before, every bound its whole timeout
    now = [1000.0]
    monkeypatch.setattr(graph, '_now', lambda: now[0])
    made = connect(('cypher(', [('"Ann"',)]))
    body, _ = GraphBackend(TARGET).call('query', {'cypher': READ}, None)
    assert {**body, 'rows': _rows(body)} == {'columns': ['name'], 'rows': [{'name': 'Ann'}], 'more': False}
    assert made[0].log[-1] == 'COMMIT' and set(made[0].bounds()) == {30000}


def test_nothing_is_sent_once_the_operations_time_is_over(connect, monkeypatch):
    # The deadline passes during the plan's first statement: the next one is never sent, the transaction is rolled
    # back, and the call answers timeout in the door's words
    now = [1000.0]
    monkeypatch.setattr(graph, '_now', lambda: now[0])
    made = connect(('search_path', _jump(now, 31.0)), ('cypher(', [('1',)]))
    with pytest.raises(DoorQueryFailure) as info:
        GraphBackend(TARGET).call('query', {'cypher': READ}, None)
    assert info.value.kind == KIND_TIMEOUT
    assert str(info.value) == 'the graph operation ran over its timeout of 30 s and was stopped'
    assert not any('cypher(' in text for text in made[0].log)
    assert made[0].log[-1] == 'ROLLBACK'


def test_decoding_rows_stops_when_the_operations_time_is_over(connect, monkeypatch):
    # The rows are decoded by a pure-Python parser with no budget of its own. The decoding is held to the
    # operation's time row by row: past it no further row is decoded, and the prepared statement is still freed
    now = [1000.0]
    monkeypatch.setattr(graph, '_now', lambda: now[0])
    made = connect(('EXECUTE _rr_age_', _jump(now, 31.0, [('1',)] * 5)))
    with pytest.raises(DoorQueryFailure) as info:
        GraphBackend(TARGET).call('query', {'cypher': AUDIT_PARAMS, 'params': {'n': 5}}, None)
    assert info.value.kind == KIND_TIMEOUT
    assert made[0].taken == 1
    trail = made[0].trail
    free = next(index for index, (text, _) in enumerate(trail) if text.startswith('DEALLOCATE _rr_age_'))
    assert trail[free - 1] == (BOUND, (graph.CLEANUP_TIMEOUT_MS,))
    assert made[0].log[-1] == 'ROLLBACK'


def test_a_schema_cut_short_by_the_clock_is_a_timeout_not_an_empty_entry(connect, monkeypatch):
    # A sample failing past the deadline was answered as an empty entry, and the cut schema cached as whole
    now = [1000.0]
    monkeypatch.setattr(graph, '_now', lambda: now[0])
    connect(*_schema_rules(('SELECT properties FROM', _jump(now, 31.0, [('{"name": "Ann"}',)]))))
    backend = GraphBackend(TARGET)
    with pytest.raises(DoorQueryFailure) as info:
        backend.call('schema', {}, None)
    assert info.value.kind == KIND_TIMEOUT
    assert SCHEMAS.get((TARGET.key, 'rocketride')) is None


def test_cancel_from_another_thread_ends_a_blocked_query_promptly(connect, monkeypatch):
    # Failing first: a statement blocked on the server held its worker and the handle's lock for as
    # long as it ran, and nothing could reach it. cancel() runs psycopg2's cancel from a thread of its own: the
    # statement fails, the call answers timeout at once, no socket is shut, and the connection is closed. A second
    # cancel does nothing more
    shut = []
    monkeypatch.setattr(graph, 'shut_socket', shut.append)
    entered, released = threading.Event(), threading.Event()

    def blocked(conn):
        conn.on_cancel = released.set
        entered.set()
        released.wait(10)
        return FakePgError('canceling statement due to user request', pgcode='57014')

    made = connect(('cypher(', blocked))
    backend = GraphBackend(TARGET)
    thread, box = _in_thread(lambda: backend.call('query', {'cypher': READ}, None))
    assert entered.wait(5)
    backend.cancel()
    backend.cancel()
    thread.join(5)
    assert not thread.is_alive()
    assert isinstance(box.get('error'), DoorQueryFailure) and box['error'].kind == KIND_TIMEOUT
    assert made[0].cancels == 1 and shut == []
    # The cancel went through the gate (its CancelRequest carries the database's own key; libpq knows only the
    # gate's), never as a driver cancel to the gate's loopback
    assert made[0].gate.cancels == 1
    assert made[0].log[-2:] == ['ROLLBACK', 'CLOSE']
    # The next call opens a new connection
    backend.call('info', {}, None)
    assert len(made) == 2


def test_cancel_shuts_the_socket_when_the_drivers_cancel_does_not_end_the_call(connect, monkeypatch):
    # Behind a pooler a cancel request can be lost: after CANCEL_GRACE the socket is shut under the blocked
    # statement (psycopg2's close would wait for it), which returns as a lost connection, answered timeout
    monkeypatch.setattr(graph, 'CANCEL_GRACE', 0.2)
    entered, released = threading.Event(), threading.Event()
    shut = []

    def blocked(conn):
        entered.set()
        released.wait(10)
        conn.closed = 2
        return FakePgError('server closed the connection unexpectedly')

    def fake_shut(conn):
        shut.append(conn)
        released.set()

    monkeypatch.setattr(graph, 'shut_socket', fake_shut)
    made = connect(('cypher(', blocked))
    backend = GraphBackend(TARGET)
    thread, box = _in_thread(lambda: backend.call('query', {'cypher': READ}, None))
    assert entered.wait(5)
    backend.cancel()
    thread.join(5)
    assert not thread.is_alive()
    assert shut == [made[0]] and made[0].cancels == 1
    assert box['error'].kind == KIND_TIMEOUT
    backend.call('info', {}, None)
    assert len(made) == 2


def test_a_cancels_sever_keeps_the_rows_reservation_until_the_worker_lets_the_row_go(monkeypatch):
    # Failing first: the sever closed the gate, and the close gave the operation's whole reservation back after the
    # grace while the worker still held the row it was shaping (the old path's copy, which no check stops)
    monkeypatch.setattr(graph, 'CANCEL_GRACE', 0.05)
    monkeypatch.setattr(graph, 'shut_socket', lambda conn: None)
    pool = DoorMemory(256 * 1024 * 1024, 1.0)
    _pooled(monkeypatch, pool, ('cypher(', [(_age_list(50_000),)]))

    def old_path(*args, **kwargs):
        raise agtype_json.Fallback('the old path, for the test')

    entered, release = threading.Event(), threading.Event()
    held = []
    real = graph.encode_rows

    def blocked(rows):
        held.append(pool.used)
        entered.set()
        release.wait(10)
        return real(rows)

    monkeypatch.setattr(graph, 'row_json', old_path)
    monkeypatch.setattr(graph, 'encode_rows', blocked)
    backend = GraphBackend(TARGET)
    thread, box = _in_thread(lambda: backend.call('query', dict(_READ), None))
    try:
        assert entered.wait(5)
        bound = held[0]
        assert bound > 0
        # Returns after the grace and the sever: the worker is still in the row
        backend.cancel()
        assert pool.used >= bound
    finally:
        release.set()
        thread.join(5)
    assert not thread.is_alive()
    assert box['error'].kind == KIND_TIMEOUT
    # The worker's own finally gave it all back
    assert pool.used == 0


def test_cancel_with_nothing_running_does_nothing_and_a_fast_call_is_untouched(connect):
    # The mutation pair of the two above: a cancel with no operation running reaches nothing, and calls that end
    # in time keep their connection
    made = connect(('cypher(', [('"Ann"',)]))
    backend = GraphBackend(TARGET)
    backend.cancel()
    body, _ = backend.call('query', {'cypher': READ}, None)
    backend.cancel()
    backend.cancel()
    assert _rows(body) == [{'name': 'Ann'}]
    assert _rows(backend.call('query', {'cypher': READ}, None)[0]) == [{'name': 'Ann'}]
    assert len(made) == 1 and made[0].cancels == 0 and not made[0].closed


def test_params_bind_through_the_prepared_statement(connect):
    cypher = 'MATCH (n:Person) WHERE n.name = $name RETURN n'
    made = connect(('EXECUTE _rr_age_', [('{"id": 1, "label": "Person", "properties": {"name": "Ann"}}::vertex',)]))
    body, _ = GraphBackend(TARGET).call('query', {'cypher': cypher, 'params': {'name': 'Ann'}}, None)
    assert {**body, 'rows': _rows(body)} == {
        'columns': ['n'],
        'rows': [{'n': {'id': 1, 'label': 'Person', 'properties': {'name': 'Ann'}}}],
        'more': False,
    }
    log = made[0].ops()
    assert log[0] == READ_ONLY
    assert log[3].startswith('PREPARE _rr_age_') and '$1' in log[3]
    assert log[4] == 'SAVEPOINT rr_age_execute'
    assert log[5].startswith('EXECUTE _rr_age_') and log[5].endswith('(%s::agtype)')
    assert log[6].startswith('DEALLOCATE _rr_age_')
    assert log[7] == 'COMMIT'
    # The value travels as the bound JSON document, never in the query text
    assert (log[5], ('{"name": "Ann"}',)) in made[0].calls
    assert not any('Ann' in s for s in log)


def test_a_tagged_param_decodes_and_meets_the_age_json_rule(connect):
    cypher = 'MATCH (n) WHERE n.blob = $blob RETURN n'
    made = connect()
    with pytest.raises(DoorQueryFailure) as info:
        GraphBackend(TARGET).call('query', {'cypher': cypher, 'params': {'blob': {'$bytes': 'AAE='}}}, None)
    assert info.value.kind == KIND_QUERY
    assert 'JSON' in str(info.value) and 'AAE=' not in str(info.value)
    assert made[0].ops() == []


def test_a_property_that_looks_like_a_tag_comes_back_as_that_object(connect):
    # Failing first: a property {"$date": "x"} (the MongoDB export shape) went back as it was, and the
    # node's reader took it for a tag: a ValueError for every query returning it. It now travels escaped, and reads
    # back as the object it is
    vertex = '{"id": 1, "label": "P", "properties": {"d": {"$date": "x"}, "e": {"$decimal": "1"}}}::vertex'
    connect(('cypher(', [(vertex,)]))
    body, _ = GraphBackend(TARGET).call('query', {'cypher': 'MATCH (n:P) RETURN n'}, None)
    (row,) = _rows(body)
    assert row['n']['properties'] == {'d': {'$object': {'$date': 'x'}}, 'e': {'$object': {'$decimal': '1'}}}
    assert decode_value(row) == {
        'n': {'id': 1, 'label': 'P', 'properties': {'d': {'$date': 'x'}, 'e': {'$decimal': '1'}}}
    }


def test_a_param_that_looks_like_a_tag_binds_as_that_object(connect):
    # {'$decimal': '1'} sent escaped binds as the map it is (JSON), never as a Decimal
    cypher = 'MATCH (n) WHERE n.d = $p RETURN n'
    made = connect(('EXECUTE _rr_age_', []))
    GraphBackend(TARGET).call('query', {'cypher': cypher, 'params': {'p': {'$object': {'$decimal': '1'}}}}, None)
    execute = next(s for s in made[0].log if s.startswith('EXECUTE _rr_age_'))
    assert (execute, ('{"p": {"$decimal": "1"}}',)) in made[0].calls


def test_params_must_be_an_object(connect):
    connect()
    with pytest.raises(ValueError):
        GraphBackend(TARGET).call('query', {'cypher': READ, 'params': ['Ann']}, None)


def test_a_failed_execute_frees_its_prepared_statement_and_strips_the_echo(connect):
    cypher = 'MATCH (n:Person) WHERE n.name = $name RETURN n'
    made = connect(
        (
            'EXECUTE _rr_age_',
            FakePgError('invalid input syntax for type agtype\nLINE 1: EXECUTE x(\'{"name": "Ann"}\')'),
        ),
    )
    with pytest.raises(DoorQueryFailure) as info:
        GraphBackend(TARGET).call('query', {'cypher': cypher, 'params': {'name': 'Ann'}}, None)
    assert info.value.kind == KIND_QUERY
    assert str(info.value) == 'invalid input syntax for type agtype'
    log = made[0].ops()
    assert 'ROLLBACK TO SAVEPOINT rr_age_execute' in log
    assert any(s.startswith('DEALLOCATE _rr_age_') for s in log)
    assert log[-1] == 'ROLLBACK' and 'COMMIT' not in log


def test_a_row_that_will_not_decode_frees_its_prepared_statement(connect, monkeypatch):
    # Failing first: only DoorQueryFailure freed it, so a decode failure left _rr_age_<hex> prepared on the
    # session until the next door transaction's reset
    cypher = 'MATCH (n:Person) WHERE n.name = $name RETURN n'
    # A value that is not agtype: neither path decodes it (the writer falls back to the old one, which refuses it)
    made = connect(('EXECUTE _rr_age_', [('{"bad"',)]))
    with pytest.raises(DoorQueryFailure):
        GraphBackend(TARGET).call('query', {'cypher': cypher, 'params': {'name': 'Ann'}}, None)
    log = made[0].ops()
    execute = next(i for i, s in enumerate(log) if s.startswith('EXECUTE _rr_age_'))
    assert any(s.startswith('DEALLOCATE _rr_age_') for s in log[execute + 1 :])
    assert log[-1] == 'ROLLBACK' and 'COMMIT' not in log


def test_a_database_error_keeps_its_primary_sentence_only(connect):
    made = connect(
        (
            'cypher(',
            FakePgError(
                'syntax error at or near "x"\nLINE 1: SELECT secret',
                pgcode='42601',
                primary='syntax error at or near "x"',
            ),
        ),
    )
    with pytest.raises(DoorQueryFailure) as info:
        GraphBackend(TARGET).call('query', {'cypher': READ}, None)
    assert str(info.value) == 'Error 42601: syntax error at or near "x"'
    assert 'secret' not in str(info.value)
    assert info.value.__cause__ is None and info.value.__suppress_context__
    assert made[0].log[-1] == 'ROLLBACK'


def test_a_lost_connection_is_replaced_on_the_next_call(connect):
    def drop(conn):
        conn.closed = 2
        return FakePgError('server closed the connection unexpectedly')

    made = connect(('cypher(', drop))
    backend = GraphBackend(TARGET)
    with pytest.raises(DoorQueryFailure):
        backend.call('query', {'cypher': READ}, None)
    backend.call('info', {}, None)
    assert len(made) == 2


@pytest.mark.parametrize('name', ['bad-name', "x'); DROP TABLE t; --", 'a' * 64, '1abc', '', '   ', 5])
def test_graph_names_are_identifiers(connect, name):
    made = connect()
    backend = GraphBackend(TARGET)
    for op, args in (
        ('query', {'cypher': READ, 'graph': name}),
        ('explain', {'cypher': READ, 'graph': name}),
        ('schema', {'graph': name}),
        ('ensure', {'graph': name}),
    ):
        with pytest.raises(ValueError):
            backend.call(op, args, None)
    assert made == []


def test_a_graph_name_is_stripped_as_rocketride_graph_stripped_it(connect):
    made = connect(('cypher(', []))
    GraphBackend(TARGET).call('query', {'cypher': READ, 'graph': '  g1 '}, None)
    assert any("cypher('g1'," in s for s in made[0].log)


# ==== explain ================================================================


def test_explain_runs_nothing_and_rolls_back(connect):
    made = connect(('EXPLAIN ', []))
    body, _ = GraphBackend(TARGET).call('explain', {'cypher': READ}, None)
    assert body == {'valid': True, 'error': None}
    plan = _plan(READ)
    assert made[0].ops() == [
        READ_ONLY,
        plan.statements[0],
        plan.statements[1],
        'EXPLAIN ' + plan.statements[2],
        'ROLLBACK',
    ]


def test_explain_answers_a_database_error_stripped(connect):
    made = connect(('EXPLAIN ', FakePgError('column "x" does not exist\nLINE 1: EXPLAIN SELECT secret')))
    body, _ = GraphBackend(TARGET).call('explain', {'cypher': READ}, None)
    assert body == {'valid': False, 'error': 'column "x" does not exist'}
    assert made[0].log[-1] == 'ROLLBACK' and 'COMMIT' not in made[0].ops()


@pytest.mark.parametrize('cypher', ['MATCH (n RETURN n', WRITE])
def test_explain_answers_a_translation_error_without_the_database(connect, cypher):
    made = connect()
    body, _ = GraphBackend(TARGET).call('explain', {'cypher': cypher}, None)
    assert body['valid'] is False and body['error']
    assert made[0].ops() == []


# ==== schema =================================================================

LABELS = 'ag_catalog.ag_label'
SCHEMA = {
    'nodes': {'Person': [['name', 'str']]},
    'edges': [{'type': 'KNOWS', 'start': 'Person', 'end': 'Company'}],
}


def _schema_rules(*extra):
    return (
        *extra,
        (GRAPH_EXISTS, [(1,)]),
        (LABELS, [('Person', 'v'), ('KNOWS', 'e')]),
        ('SELECT properties FROM', [('{"name": "Ann"}',)]),
        ('label(a)', [('"Person"', '"Company"')]),
    )


def test_schema_reflects_nodes_and_edges(connect):
    made = connect(*_schema_rules())
    body, _ = GraphBackend(TARGET).call('schema', {}, None)
    assert body == SCHEMA
    log = made[0].log
    assert 'SELECT properties FROM "rocketride"."Person" LIMIT 1' in log
    assert (
        'SELECT l.name, l.kind FROM ag_catalog.ag_label l JOIN ag_catalog.ag_graph g ON l.graph = g.graphid '
        "WHERE (g.name OPERATOR(pg_catalog.=) %s) AND (l.name OPERATOR(pg_catalog.!~~) '\\_ag\\_%%')",
        ('rocketride',),
    ) in made[0].calls
    edge = _plan('MATCH (a)-[r:KNOWS]->(b) RETURN label(a) AS s, label(b) AS e', limit=1)
    assert _sent(edge, columns=('c0', 'c1'))[-1] in log
    assert 'COMMIT' in log and not any(s == 'ROLLBACK' for s in log)


def test_a_failed_label_listing_gives_an_empty_schema_that_is_not_cached(connect):
    # Best effort, as rocketride_graph's reflection was: the node sees an empty schema, and the next call tries again
    made = connect((GRAPH_EXISTS, [(1,)]), (LABELS, FakePgError('permission denied for table ag_label')))
    backend = GraphBackend(TARGET)
    assert backend.call('schema', {}, None)[0] == {'nodes': {}, 'edges': []}
    before = len([s for s in made[0].log if LABELS in s])
    backend.call('schema', {}, None)
    assert len([s for s in made[0].log if LABELS in s]) == before + 1


def test_schema_is_cached_per_target_and_graph(connect):
    made = connect(*_schema_rules())
    backend = GraphBackend(TARGET)
    backend.call('schema', {}, None)
    before = len(made[0].log)
    assert backend.call('schema', {'graph': 'rocketride'}, None)[0] == SCHEMA
    assert len(made[0].log) == before

    # Another target has its own entry
    GraphBackend(OTHER).call('schema', {}, None)
    assert len(made) == 2 and len(made[1].log) > 2


def test_refresh_drops_the_entry(connect):
    made = connect(*_schema_rules())
    backend = GraphBackend(TARGET)
    backend.call('schema', {}, None)
    before = len(made[0].log)
    backend.call('schema', {'refresh': True}, None)
    assert len(made[0].log) > before


def test_a_write_drops_the_entry_and_a_read_keeps_it(connect):
    made = connect(*_schema_rules(('CREATE', None)))
    backend = GraphBackend(TARGET)
    backend.call('schema', {}, None)

    before = len(made[0].log)
    backend.call('query', {'cypher': 'MATCH (n:Person) RETURN n.name AS name'}, None)
    backend.call('schema', {}, None)
    assert not any(LABELS in s for s in made[0].log[before:])

    backend.call('query', {'cypher': WRITE, 'readOnly': False}, None)
    before = len(made[0].log)
    backend.call('schema', {}, None)
    assert any(LABELS in s for s in made[0].log[before:])


def test_an_entry_expires_after_sixty_seconds(connect, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(SCHEMAS, 'clock', lambda: now[0])
    made = connect(*_schema_rules())
    backend = GraphBackend(TARGET)
    backend.call('schema', {}, None)
    before = len(made[0].log)
    now[0] += 59.0
    backend.call('schema', {}, None)
    assert len(made[0].log) == before
    now[0] += 2.0
    backend.call('schema', {}, None)
    assert len(made[0].log) > before


def test_a_missing_graph_is_a_failure_and_not_cached(connect):
    made = connect((GRAPH_EXISTS, []))
    backend = GraphBackend(TARGET)
    for _ in range(2):
        with pytest.raises(DoorQueryFailure) as info:
            backend.call('schema', {'graph': 'g1'}, None)
        assert info.value.kind == KIND_QUERY and 'ensure' in str(info.value)
    assert sum(1 for s in made[0].log if s == GRAPH_EXISTS) == 2


def test_a_failed_sample_leaves_its_entry_empty(connect):
    connect(*_schema_rules(('SELECT properties FROM', FakePgError('permission denied for table Person'))))
    body, _ = GraphBackend(TARGET).call('schema', {}, None)
    assert body['nodes'] == {'Person': []}
    assert body['edges'] == SCHEMA['edges']


def test_a_failed_sample_is_logged_in_its_primary_sentence_alone(connect, caplog):
    # Every sample failure goes through _failure: the log carries the database's first sentence, never the driver's
    # detail lines (the edge sample logged the raw exception)
    error = FakePgError('permission denied for table Person\nDETAIL:  the row holds rr-secret-detail')
    connect(*_schema_rules(('SELECT properties FROM', error), ('label(a)', error)))
    with caplog.at_level('WARNING', logger='ai.egress.doors.graph'):
        GraphBackend(TARGET).call('schema', {}, None)
    sampled = [record.getMessage() for record in caplog.records if 'cannot sample' in record.getMessage()]
    assert any('cannot sample label' in message for message in sampled)
    assert any('cannot sample edge' in message for message in sampled)
    assert all('rr-secret-detail' not in message for message in sampled)


def test_a_non_identifier_edge_label_is_never_spliced(connect):
    made = connect(*_schema_rules((LABELS, [('weird label', 'e')])))
    body, _ = GraphBackend(TARGET).call('schema', {}, None)
    assert body == {'nodes': {}, 'edges': [{'type': 'weird label', 'start': '', 'end': ''}]}
    assert not any('weird' in s for s in made[0].log)


def _properties(count, *, key=lambda i: f'p{i}'):
    """One vertex's properties map as the sample's agtype text: ``count`` int properties."""
    return '{' + ', '.join(f'"{key(i)}": {i}' for i in range(count)) + '}'


def _sampled(text, *labels):
    """Schema rules whose every vertex label samples ``text``; no edge labels."""
    return (
        (GRAPH_EXISTS, [(1,)]),
        (LABELS, [(label, 'v') for label in labels or ('Person',)]),
        ('SELECT properties FROM', [(text,)]),
    )


def test_a_schema_sample_is_reserved_before_it_is_decoded_and_given_back_after(monkeypatch):
    # Failing first: _sample_properties decoded the sample with no reservation (the pool held nothing at the decode)
    # and with no check, so a large properties map was held uncounted and could not be stopped by the clock
    text = '{"k": [' + ','.join(str(i) for i in range(200_000)) + ']}'
    pool = DoorMemory(256 * 1024 * 1024, 1.0)
    _pooled(monkeypatch, pool, *_sampled(text))
    seen = []
    real = graph.decode_agtype

    def watched(value, **kwargs):
        seen.append((pool.used, kwargs.get('check')))
        return real(value, **kwargs)

    monkeypatch.setattr(graph, 'decode_agtype', watched)
    body, _ = GraphBackend(TARGET).call('schema', {}, None)
    assert body == {'nodes': {'Person': [['k', 'list']]}, 'edges': []}
    ((used, check),) = seen
    assert used >= graph._shaping_bound([text]) > 0
    assert callable(check)
    # Nothing of the sample is a reply's: the reservation went back with the pairs built
    assert pool.used == 0


def test_a_schema_sample_its_operation_could_never_hold_is_refused_before_it_is_decoded(monkeypatch):
    # Failing first: the sample was decoded whatever its size, and the schema answered and cached
    text = _properties(2_000)
    pool = DoorMemory(256 * 1024 * 1024, 1.0)
    _pooled(monkeypatch, pool, *_sampled(text))
    monkeypatch.setattr(graph, 'OPERATION_CEILING', graph._shaping_bound([text]) // 2)
    decoded = []
    monkeypatch.setattr(graph, 'decode_agtype', lambda value, **kwargs: decoded.append(value))
    with pytest.raises(DoorMemoryFailure) as info:
        GraphBackend(TARGET).call('schema', {}, None)
    assert info.value.error_class == 'memory' and info.value.kind == KIND_OVERFLOW
    assert decoded == []
    assert SCHEMAS.get((TARGET.key, 'rocketride')) is None
    assert pool.used == 0


def test_each_schema_sample_gives_back_its_wire_bytes_before_the_next_label_is_sampled(monkeypatch):
    # Failing first: a sample gave back only its shaping bound, so each label's sampled row stayed reserved and the
    # next label's ceiling check counted every earlier sample: a schema of more labels than the ceiling holds
    # samples for was refused, though the operation never kept one of them
    text = '{"k": "' + 'x' * 20_000 + '"}'
    pool = DoorMemory(256 * 1024 * 1024, 1.0)
    _pooled(monkeypatch, pool, *_sampled(text, 'A', 'B', 'C', 'D'))
    wire = 3 * len(text)
    real = GraphBackend._catalog

    def relayed(self, statement, binds=()):
        rows = real(self, statement, binds)
        # As the relay does (PoolGate has none): a fetched row's wire bytes stay reserved after its statement
        if rows and rows[0][0] == text:
            assert self._gate.reserve(wire)
        return rows

    monkeypatch.setattr(GraphBackend, '_catalog', relayed)
    # Room for one sample's wire bytes and its shaping bound beside two more samples, never three
    monkeypatch.setattr(graph, 'OPERATION_CEILING', graph._shaping_bound([text]) + 2 * wire)
    try:
        body, _ = GraphBackend(TARGET).call('schema', {}, None)
    except DoorMemoryFailure as e:
        body = e.kind
    assert body == {'nodes': {label: [['k', 'str']] for label in 'ABCD'}, 'edges': []}
    assert pool.used == 0


def test_a_wide_label_lists_at_most_the_cap_and_the_reply_says_it_was_cut(connect):
    # Failing first: every property of the sample was listed (100,000 pairs for one label, kept in the cache too),
    # and nothing said the schema was cut
    connect(*_sampled(_properties(100_000), 'Wide'))
    body, _ = GraphBackend(TARGET).call('schema', {}, None)
    pairs = body['nodes']['Wide']
    assert pairs == [[f'p{i}', 'int'] for i in range(graph.SCHEMA_PROPERTY_LIMIT)]
    # The query's convention for a cut answer (``more``), with the full count kept per cut label
    assert body['more'] is True
    assert body['propertyCounts'] == {'Wide': 100_000}
    assert len(json.dumps(body)) < 1024 * 1024
    # The same cut answer is what the cache serves
    assert SCHEMAS.get((TARGET.key, 'rocketride')) == body


def test_a_schema_lists_at_most_its_pair_cap_in_all_and_each_cut_label_keeps_its_count(connect):
    full = graph.SCHEMA_PAIR_LIMIT // graph.SCHEMA_PROPERTY_LIMIT
    labels = [f'L{i}' for i in range(full + 3)]
    connect(*_sampled(_properties(graph.SCHEMA_PROPERTY_LIMIT), *labels))
    body, _ = GraphBackend(TARGET).call('schema', {}, None)
    assert sum(len(pairs) for pairs in body['nodes'].values()) == graph.SCHEMA_PAIR_LIMIT
    assert all(len(body['nodes'][label]) == graph.SCHEMA_PROPERTY_LIMIT for label in labels[:full])
    assert body['more'] is True
    assert body['propertyCounts'] == {label: graph.SCHEMA_PROPERTY_LIMIT for label in labels[full:]}


def test_a_property_name_over_the_key_cap_is_not_listed_and_the_cut_is_told(connect):
    long_name = 'n' * (graph.SCHEMA_KEY_CHARS + 1)
    connect(*_sampled(_properties(2, key=lambda i: long_name if i else 'name')))
    body, _ = GraphBackend(TARGET).call('schema', {}, None)
    assert body['nodes'] == {'Person': [['name', 'int']]}
    assert body['more'] is True and body['propertyCounts'] == {'Person': 2}


def test_a_schema_within_every_cap_carries_no_cut_keys(connect):
    connect(*_sampled(_properties(graph.SCHEMA_PROPERTY_LIMIT)))
    body, _ = GraphBackend(TARGET).call('schema', {}, None)
    assert set(body) == {'nodes', 'edges'}
    assert len(body['nodes']['Person']) == graph.SCHEMA_PROPERTY_LIMIT


def _wide_schema(label, count):
    return {'nodes': {label: [[f'p{i}', 'int'] for i in range(count)]}, 'edges': []}


def test_the_schema_cache_byte_cap_is_named_and_is_the_process_caches():
    assert graph.SCHEMA_CACHE_BYTES == 16 * 1024 * 1024
    assert SCHEMAS.max_bytes == graph.SCHEMA_CACHE_BYTES


def test_the_schema_cache_stops_growing_at_its_byte_cap_and_still_answers():
    # Failing first: the cache was bounded by entries only (1,024 of any size): it had no byte cap to hold to
    one = graph._schema_bytes(_wide_schema('L0', 200))
    cache = graph._SchemaCache(60.0, 1024, clock=lambda: 0.0, max_bytes=3 * one + one // 2)
    for i in range(10):
        cache.put(('t', f'g{i}'), _wide_schema(f'L{i}', 200))
        assert cache.bytes <= cache.max_bytes
    assert len(cache) == 3
    # The latest are answered as stored; the first went, so its next read reflects it again
    assert cache.get(('t', 'g9')) == _wide_schema('L9', 200)
    assert cache.get(('t', 'g0')) is None
    # A schema larger than the whole cap is never kept, and pushes nothing out
    cache.put(('t', 'huge'), _wide_schema('H', 4000))
    assert cache.get(('t', 'huge')) is None and len(cache) == 3
    cache.drop(('t', 'g9'))
    cache.clear()
    assert cache.bytes == 0 and len(cache) == 0


def test_the_schema_cache_sweeps_expired_entries_when_it_keeps_a_new_one():
    now = [0.0]
    cache = graph._SchemaCache(60.0, 1024, clock=lambda: now[0])
    cache.put(('t', 'a'), _wide_schema('A', 10))
    now[0] += 61.0
    cache.put(('t', 'b'), _wide_schema('B', 10))
    assert len(cache) == 1 and cache.bytes == graph._schema_bytes(_wide_schema('B', 10))


def test_a_schema_the_cache_let_go_for_its_byte_cap_is_reflected_again_and_answered_whole(connect, monkeypatch):
    made = connect(*_schema_rules())
    backend = GraphBackend(TARGET)
    assert backend.call('schema', {}, None)[0] == SCHEMA
    # A cap of exactly the one schema it holds; another target's schema takes the whole cap, so the first one goes
    assert SCHEMAS.bytes > 0
    monkeypatch.setattr(SCHEMAS, 'max_bytes', SCHEMAS.bytes)
    assert GraphBackend(OTHER).call('schema', {}, None)[0] == SCHEMA
    assert SCHEMAS.bytes <= SCHEMAS.max_bytes and len(SCHEMAS) == 1
    before = len([s for s in made[0].log if LABELS in s])
    assert backend.call('schema', {}, None)[0] == SCHEMA
    assert len([s for s in made[0].log if LABELS in s]) == before + 1


# ==== close ==================================================================


def test_close_is_idempotent_and_never_raises(connect):
    made = connect()
    backend = GraphBackend(TARGET)
    backend.close()
    backend.call('info', {}, None)
    made[0].fail_close = True
    backend.close()
    backend.close()
    assert made[0].closed
    assert made[0].log[-2:] == ['ROLLBACK', 'CLOSE']

    # A call after close opens a new connection
    backend.call('info', {}, None)
    assert len(made) == 2


# ==== Live: the byte guard on a real PostgreSQL with Apache AGE ====================


@pytest.fixture
def live_age():
    """A graph backend on ``RR_TEST_PG_DSN`` and a fresh graph; skipped without it or without Apache AGE."""
    dsn = os.environ.get('RR_TEST_PG_DSN')
    if not dsn:
        pytest.skip('Set RR_TEST_PG_DSN to run the graph door against a live PostgreSQL server')
    psycopg2 = pytest.importorskip('psycopg2')
    admin = psycopg2.connect(libpq_url(dsn))
    admin.autocommit = True
    with admin.cursor() as cur:
        cur.execute("SELECT extversion FROM pg_extension WHERE extname = 'age'")
        row = cur.fetchone()
    if row is None:
        admin.close()
        pytest.skip('The live PostgreSQL server has no Apache AGE extension')
    name = f'rr_live_{uuid4().hex[:12]}'
    backend = GraphBackend(
        Target(key=f'live:{name}', kind='org', owner_id='org-1', org_id='org-1', dialect='postgresql', url=dsn)
    )
    backend.call('ensure', {'graph': name}, None)
    try:
        yield backend, admin, name, str(row[0])
    finally:
        backend.close()
        with admin.cursor() as cur:
            cur.execute('SELECT ag_catalog.drop_graph(%s, true)', (name,))
        admin.close()


def _live_rows(admin, plan, statement, binds=None):
    """Run a plan's settings, then ``statement``, on the admin connection in one transaction; every row it sent."""
    with admin.cursor() as cur:
        cur.execute('BEGIN')
        try:
            for stmt in plan.statements[:2]:
                cur.execute(stmt)
            cur.execute(statement, binds)
            return cur.fetchall()
        finally:
            cur.execute('ROLLBACK')


def test_live_age_keeps_an_order_by_through_the_guard_on_both_paths(live_age):
    # AGE takes cypher() inside the guard's subqueries, in a plain select and inside a PREPARE with $1, and the
    # window adds no sort: ORDER BY ... DESC holds
    backend, _, name, _ = live_age
    body, _ = backend.call(
        'query', {'graph': name, 'cypher': 'UNWIND range(1, 40) AS i RETURN i ORDER BY i DESC'}, None
    )
    assert [row['i'] for row in _rows(body)] == list(range(40, 0, -1))
    body, _ = backend.call(
        'query',
        {'graph': name, 'cypher': 'UNWIND range(1, $n) AS i RETURN i ORDER BY i DESC', 'params': {'n': 40}},
        None,
    )
    assert [row['i'] for row in _rows(body)] == list(range(40, 0, -1))


def test_live_age_sends_no_value_past_the_row_that_crosses_the_cap(live_age, monkeypatch):
    # The server itself, under a 10-byte cap: 1..9 are one byte each as agtype text (9 together), 10 is two and
    # crosses it. Nine rows are sent whole, the tenth and the forty after it as NULL and the flag
    backend, admin, name, version = live_age
    monkeypatch.setattr(graph, 'MAX_RESULT_BYTES', 10)
    expected = [(str(i), False) for i in range(1, 10)] + [(None, True)] * 41
    # The door's own outer limit (maxRows + 1): the guard refuses a select without one
    plan = translate(
        'UNWIND range(1, 50) AS i RETURN i ORDER BY i',
        limit=1001,
        mode=TranslateMode.SAFE,
        graph_name=name,
        age_version=version,
    )
    assert _live_rows(admin, plan, graph._size_guarded(plan, 'live')) == expected

    # The $params path: the PREPARE's select is guarded the same way
    plan = translate(
        'UNWIND range(1, $n) AS i RETURN i ORDER BY i',
        params={'n': 50},
        limit=1001,
        mode=TranslateMode.SAFE,
        graph_name=name,
        age_version=version,
    )
    with admin.cursor() as cur:
        cur.execute('BEGIN')
        try:
            for stmt in plan.statements[:2]:
                cur.execute(stmt)
            cur.execute(graph._size_guarded(plan, 'live'))
            cur.execute(plan.statements[plan.result_index], plan.binds[plan.result_index])
            assert cur.fetchall() == expected
        finally:
            cur.execute('ROLLBACK')

    # One row over the cap alone is sent as NULL too, never its value: range(1, 100) is far past 10 bytes
    plan = translate(
        'RETURN range(1, 100) AS r', limit=1001, mode=TranslateMode.SAFE, graph_name=name, age_version=version
    )
    assert _live_rows(admin, plan, graph._size_guarded(plan, 'live')) == [(None, True)]

    # Through the door both paths are refused at that row
    for args in (
        {'graph': name, 'cypher': 'UNWIND range(1, 50) AS i RETURN i ORDER BY i'},
        {'graph': name, 'cypher': 'UNWIND range(1, $n) AS i RETURN i ORDER BY i', 'params': {'n': 50}},
    ):
        with pytest.raises(DoorQueryFailure) as info:
            backend.call('query', args, None)
        assert info.value.kind == KIND_OVERFLOW


#: Every kind of agtype value a RETURN gives, without and with $params: a vertex, an edge, a path, a list of
#: vertices and a scalar (on AGE 1.8.0 the first three failed under the ::text size)
LIVE_SHAPES = [
    ('MATCH (n:P) RETURN n ORDER BY n.k', 'MATCH (n:P) WHERE n.k >= $lo RETURN n ORDER BY n.k'),
    ('MATCH ()-[r:R]->() RETURN r', 'MATCH ()-[r:R]->() WHERE r.w >= $lo RETURN r'),
    ('MATCH p = ()-[:R]->() RETURN p', 'MATCH p = (a)-[:R]->() WHERE a.k >= $lo RETURN p'),
    ('MATCH (n:P) RETURN collect(n) AS ns', 'MATCH (n:P) WHERE n.k >= $lo RETURN collect(n) AS ns'),
    ('MATCH (n:P) RETURN n.k AS k ORDER BY n.k', 'MATCH (n:P) WHERE n.k >= $lo RETURN n.k AS k ORDER BY n.k'),
]


def _live_prepared(admin, plan, prepare):
    """Run a $params plan's settings, ``prepare`` in place of its PREPARE, and its EXECUTE; every row it sent."""
    with admin.cursor() as cur:
        cur.execute('BEGIN')
        try:
            for stmt in plan.statements[:2]:
                cur.execute(stmt)
            cur.execute(prepare)
            cur.execute(plan.statements[plan.result_index], plan.binds[plan.result_index])
            rows = cur.fetchall()
            cur.execute(f'DEALLOCATE {plan.prepared_name}')
            return rows
        finally:
            cur.execute('ROLLBACK')


@pytest.mark.parametrize('plain, with_params', LIVE_SHAPES, ids=['vertex', 'edge', 'path', 'collect', 'scalar'])
def test_live_age_the_guard_returns_every_agtype_value_as_unwrapped(live_age, plain, with_params):
    # Each RETURN through the guard, in a plain select and on the $params PREPARE, sends the same rows as the
    # select unwrapped, each with its flag false, and the door answers it
    backend, admin, name, version = live_age
    backend.call(
        'query', {'graph': name, 'cypher': 'CREATE (:P {k: 1})-[:R {w: 2}]->(:P {k: 2})', 'readOnly': False}, None
    )

    plan = translate(plain, limit=11, mode=TranslateMode.SAFE, graph_name=name, age_version=version)
    unwrapped = _live_rows(admin, plan, plan.statements[plan.result_index])
    guarded = _live_rows(admin, plan, graph._size_guarded(plan, 'live'))
    assert unwrapped and [row[:-1] for row in guarded] == unwrapped
    assert all(row[-1] is False for row in guarded)

    plan = translate(
        with_params, params={'lo': 0}, limit=11, mode=TranslateMode.SAFE, graph_name=name, age_version=version
    )
    prepare = plan.statements[plan.result_index - 1]
    unwrapped = _live_prepared(admin, plan, prepare)
    guarded = _live_prepared(admin, plan, graph._size_guarded(plan, 'live'))
    assert unwrapped and [row[:-1] for row in guarded] == unwrapped
    assert all(row[-1] is False for row in guarded)

    for args in ({'cypher': plain}, {'cypher': with_params, 'params': {'lo': 0}}):
        body, _ = backend.call('query', dict(args, graph=name), None)
        assert len(body['rows']) == len(unwrapped)


def test_live_age_a_vertex_over_the_cap_is_refused_not_broken(live_age, monkeypatch):
    # The mutation pair of the shapes above: a vertex whose text passes the cap is the flagged row, NULL, on both
    # paths; the door answers overflow, not the database's agtype_value_to_text error
    backend, admin, name, version = live_age
    backend.call('query', {'graph': name, 'cypher': "CREATE (:P {k: 1, s: 'x'})", 'readOnly': False}, None)
    monkeypatch.setattr(graph, 'MAX_RESULT_BYTES', 10)
    plan = translate('MATCH (n:P) RETURN n', limit=11, mode=TranslateMode.SAFE, graph_name=name, age_version=version)
    assert _live_rows(admin, plan, graph._size_guarded(plan, 'live')) == [(None, True)]
    for args in (
        {'cypher': 'MATCH (n:P) RETURN n'},
        {'cypher': 'MATCH (n:P) WHERE n.k >= $lo RETURN n', 'params': {'lo': 0}},
    ):
        with pytest.raises(DoorQueryFailure) as info:
            backend.call('query', dict(args, graph=name), None)
        assert info.value.kind == KIND_OVERFLOW


def test_live_age_a_large_write_over_the_cap_answers_overflow_at_once_not_timeout(live_age, monkeypatch):
    # A write's select carries the outer LIMIT maxRows + 1 (1001), as a read's does: its rows come on the plain
    # cursor, so the server computes 1001 rows of the billion-row UNWIND, never the rest. Each row is [0, 0, ..., 0]
    # (ten zeros): 30 bytes as agtype text, 28 as the door's JSON, so the server's running total crosses the
    # 1000-byte cap at row 34, before the door's own measure would (row 36); that row and every one after it come as
    # NULLs and the flag, and the call answers overflow well inside the 5 s timeout
    backend, _, name, _ = live_age
    monkeypatch.setattr(graph, 'MAX_RESULT_BYTES', 1000)
    cypher = (
        'UNWIND range(1, 1000) AS a UNWIND range(1, 1000) AS b UNWIND range(1, 1000) AS c '
        'RETURN [0, 0, 0, 0, 0, 0, 0, 0, 0, 0] AS i'
    )
    started = time.monotonic()
    with pytest.raises(DoorQueryFailure) as info:
        backend.call('query', {'graph': name, 'cypher': cypher, 'readOnly': False, 'timeout': 5}, None)
    assert info.value.kind == KIND_OVERFLOW
    assert time.monotonic() - started < 4


# ==== A connection that received a large row is dropped (libpq's input buffer) ==================

#: A list of ints AGE writes past DROP_CONNECTION_AFTER_ROW_BYTES as one row (about 2.6 MB of text).
_LARGE_ROW_CYPHER = 'RETURN [x IN range(1, 400000) | x] AS c'


def test_each_row_received_is_told_before_anything_can_refuse_it():
    # libpq received a row before the door refused it, so a refused row counts toward the drop too
    plan = SimpleNamespace(columns=['v'])
    batches = iter([[('"a"', False)], [('"' + 'x' * 3000 + '"', True)]])
    sizes = []
    with pytest.raises(DoorQueryFailure):
        graph._collect_rows(lambda count: next(batches, []), plan, 10, raw=True, on_received=sizes.append)
    assert sizes == [3, 3002]


def test_the_drop_threshold_is_a_mebibyte_and_a_buffer_below_it_stays_at_most_twice_it():
    from ai.egress.doors.backend import DROP_CONNECTION_AFTER_ROW_BYTES, retained_buffer, wire_length

    assert DROP_CONNECTION_AFTER_ROW_BYTES == 1024 * 1024
    assert retained_buffer(DROP_CONNECTION_AFTER_ROW_BYTES - 2048) <= 2 * DROP_CONNECTION_AFTER_ROW_BYTES
    assert retained_buffer(35_000_000) == 64 * 1024 * 1024
    # An upper bound, never less than the wire: four bytes a character past ASCII, no copy made
    assert wire_length(['ab', 'é', None, b'xyz']) == 2 + 4 + 16 + 3


#: A message past DROP_CONNECTION_AFTER_ROW_BYTES, as the gate counts it (wire bytes)
_LARGE_MESSAGE = 2 * 1024 * 1024 + 7


def _counted(monkeypatch, largest):
    """Every gate opened from now on says libpq received a message of ``largest[0]`` wire bytes through it."""
    opened = graph._open_gate

    def counted(dsn, **kwargs):
        gate = opened(dsn, **kwargs)
        gate.largest_message = lambda: largest[0]
        return gate

    monkeypatch.setattr(graph, '_open_gate', counted)


@pytest.mark.parametrize('params', [False, True], ids=['plain', 'execute'])
def test_a_row_past_the_cut_that_the_door_never_read_drops_the_connection_by_the_gates_count(
    connect, monkeypatch, params
):
    # Failing first: the row past maxRows returned before it was noted, and on the EXECUTE path libpq held the
    # rows after the cut that nobody looked at; the door's own note stayed small and the connection was kept with
    # its grown buffer. The gate counts what libpq received (Gate.largest_message, pinned in test_pg_gate.py)
    big = '"' + 'b' * 2_000_000 + '"'
    made = connect(('EXECUTE ' if params else 'cypher(', [('"a"',), (big,)]))
    largest = [_LARGE_MESSAGE]
    _counted(monkeypatch, largest)
    backend = GraphBackend(TARGET)
    args = {'cypher': 'MATCH (n {v: $x}) RETURN n.name AS name', 'params': {'x': 1}} if params else dict(_READ)
    body, _ = backend.call('query', {**args, 'maxRows': 1}, None)
    assert body['more'] is True and len(body['rows']) == 1
    assert made[0].closed and backend._conn is None
    # The mutation pair: a gate that counted nothing past the size keeps the connection
    largest[0] = 1000
    backend.call('query', {**args, 'maxRows': 1}, None)
    assert len(made) == 2 and not made[1].closed and backend._conn is made[1]


@pytest.mark.parametrize('size, dropped', [(_LARGE_MESSAGE, True), (1000, False)], ids=['large', 'small'])
def test_a_flagged_select_whose_forwarded_row_the_door_never_noted_drops_the_connection_by_the_gates_count(
    connect, monkeypatch, size, dropped
):
    # The gate forwarded one row whole to libpq before it flagged the select for memory: the call is refused before
    # the reader notes a row, so only the gate's count can drop the connection. The mutation pair: a small row keeps it
    largest = [0]

    def flagged(conn):
        backend._gate.flag, backend._gate.rows = FLAG_MEMORY, 1
        largest[0] = size
        return [('"a"',)]

    made = connect(('cypher(', flagged))
    _counted(monkeypatch, largest)
    backend = GraphBackend(TARGET)
    with pytest.raises(graph.PoolWaitFailure):
        backend.call('query', dict(_READ), None)
    assert made[0].taken == 0
    assert bool(made[0].closed) is dropped and (backend._conn is None) is dropped


def _rows_of(body):
    """A query reply's rows as plain values and whether it was cut, read first, then its charge given back."""
    rows, more = [json.loads(bytes(row)) for row in body['rows']], body.get('more')
    release_reply(body)
    return rows, more


def test_live_age_a_connection_that_received_a_large_row_is_dropped_and_the_next_query_is_a_first_ones(live_age):
    # Answered: the connection that received the large row is closed at the operation's end, and the next query
    # reconnects exactly as a fresh handle's first query does (the gate's login, the session's settings, AGE's LOAD)
    backend, _, name, _ = live_age
    small = {'cypher': 'RETURN 1 AS n, "x" AS s', 'graph': name}
    _rows_of(backend.call('query', small, None)[0])
    before = backend._conn
    assert before is not None
    rows, _ = _rows_of(backend.call('query', {'cypher': _LARGE_ROW_CYPHER, 'graph': name}, None)[0])
    assert len(rows[0]['c']) == 400000
    assert backend._conn is None and before.closed
    after = _rows_of(backend.call('query', small, None)[0])
    fresh_backend = GraphBackend(backend._target)
    try:
        fresh = _rows_of(fresh_backend.call('query', small, None)[0])
    finally:
        fresh_backend.close()
    assert after == fresh
    assert backend._conn is not None and backend._conn is not before
    # A small result keeps the connection
    kept = backend._conn
    _rows_of(backend.call('query', small, None)[0])
    assert backend._conn is kept


def test_live_age_a_large_row_the_door_refused_drops_its_connection_too(live_age, monkeypatch):
    # Refused after libpq received it (here: its shaping bound made too large to reserve): the buffer grew all the
    # same, so the connection goes, and the handle answers its next query
    backend, _, name, _ = live_age
    _rows_of(backend.call('query', {'cypher': 'RETURN 1 AS n', 'graph': name}, None)[0])
    before = backend._conn
    real = graph._shaping_bound
    monkeypatch.setattr(graph, '_shaping_bound', lambda values, **kw: 10**15)
    with pytest.raises(DoorMemoryFailure):
        backend.call('query', {'cypher': _LARGE_ROW_CYPHER, 'graph': name}, None)
    monkeypatch.setattr(graph, '_shaping_bound', real)
    assert backend._conn is None and before.closed
    assert _rows_of(backend.call('query', {'cypher': 'RETURN 2 AS n', 'graph': name}, None)[0])[0] == [{'n': 2}]


def test_live_age_a_failed_reconnect_after_a_drop_is_the_connect_failure_and_the_handle_retries(live_age, monkeypatch):
    # The reconnect after a drop fails as a first connect fails (the existing connect words), and the next
    # operation tries again and is answered
    backend, _, name, _ = live_age
    _rows_of(backend.call('query', {'cypher': _LARGE_ROW_CYPHER, 'graph': name}, None)[0])
    assert backend._conn is None
    real = graph._driver_connect

    def refused(*args, **kwargs):
        raise OSError('connection refused')

    monkeypatch.setattr(graph, '_driver_connect', refused)
    with pytest.raises(DoorConnectFailure) as failed:
        backend.call('query', {'cypher': 'RETURN 1 AS n', 'graph': name}, None)
    assert str(failed.value) == graph.CONNECT_FAILED
    monkeypatch.setattr(graph, '_driver_connect', real)
    assert _rows_of(backend.call('query', {'cypher': 'RETURN 3 AS n', 'graph': name}, None)[0])[0] == [{'n': 3}]


def test_vertex_labels_past_the_label_cap_are_told_with_their_full_count(connect, monkeypatch):
    # Failing first: labels past SCHEMA_LABEL_LIMIT were dropped silently, and the schema read as whole
    monkeypatch.setattr(graph, 'SCHEMA_LABEL_LIMIT', 3)
    labels = [f'L{i}' for i in range(5)]
    connect(*_sampled(_properties(1), *labels))
    body, _ = GraphBackend(TARGET).call('schema', {}, None)
    assert list(body['nodes']) == labels[:3]
    assert body['more'] is True
    assert body['labelCounts'] == {'nodes': 5}
    assert 'propertyCounts' not in body


def test_edge_labels_past_the_relationship_cap_are_told_with_their_full_count(connect, monkeypatch):
    # Failing first: edge labels past SCHEMA_REL_LIMIT were dropped silently, and the schema read as whole
    monkeypatch.setattr(graph, 'SCHEMA_REL_LIMIT', 2)
    monkeypatch.setattr(GraphBackend, '_sample_edge_endpoints', lambda self, graph_name, etype: ('A', 'B'))
    connect(
        (GRAPH_EXISTS, [(1,)]),
        (LABELS, [('Person', 'v')] + [(f'E{i}', 'e') for i in range(4)]),
        ('SELECT properties FROM', [(_properties(1),)]),
    )
    body, _ = GraphBackend(TARGET).call('schema', {}, None)
    assert [edge['type'] for edge in body['edges']] == ['E0', 'E1']
    assert body['more'] is True
    assert body['labelCounts'] == {'edges': 4}


def test_labels_within_both_label_caps_carry_no_label_counts(connect, monkeypatch):
    monkeypatch.setattr(GraphBackend, '_sample_edge_endpoints', lambda self, graph_name, etype: ('A', 'B'))
    connect(
        (GRAPH_EXISTS, [(1,)]),
        (LABELS, [('Person', 'v'), ('KNOWS', 'e')]),
        ('SELECT properties FROM', [(_properties(1),)]),
    )
    body, _ = GraphBackend(TARGET).call('schema', {}, None)
    assert set(body) == {'nodes', 'edges'}
