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
The pooled session's clear: what the three PostgreSQL doors send, where, and that it costs no round trip.

Behind PgBouncer in transaction mode a server connection's session objects
(a held cursor, a temporary table, a prepared statement, a LISTEN, a session
advisory lock) reached the next client of the same database. Every unit and
transaction a door opens now clears the session in the message it already
sends first, after the session pins; a COMMIT the door bounds anyway is
preceded by the clear in that message too. Inside the node's own transaction
nothing is cleared, so what the node makes there lives for that transaction.

The stand-in tests pin the messages. The live tests (``RR_TEST_PG_DSN``, a
direct tenant DSN; skipped without it) prove on a real server that each
statement of the clear runs inside a transaction block, a READ ONLY one
included, that DISCARD ALL does not, and the behaviour the nodes' READMEs
state: such an object lives for one unit or transaction. The cross-client
proof behind the pooler is the audit's (``audit/test_time_and_state.py``).
"""

from __future__ import annotations

import json
import os
from contextlib import contextmanager
from types import SimpleNamespace
from uuid import uuid4

import pytest

from ai.common.database.statements import (
    POOLER_TRACKED,
    SESSION_CLEAR,
    SESSION_RESET,
    parse_statement,
    refuse_statement,
    session_reset,
    transaction_head,
)
from ai.egress.doors.charge import release_reply
from ai.egress.doors import database
from ai.egress.doors.database import DatabaseBackend, _leaves_session_objects
from ai.egress.doors.graph import GraphBackend, Operation, commits_cleared, opens_transaction
from ai.egress.doors.vector import _BoundedCursor

#: libpq's transaction statuses (PQtransactionStatus): no transaction, inside one, inside a failed one.
IDLE, INTRANS, INERROR = 0, 2, 3

#: What libpq holds for the stand-ins' client session (``get_parameter_status``).
TRACKED = {
    'client_encoding': 'UTF8',
    'DateStyle': 'ISO, MDY',
    'TimeZone': 'Asia/Tokyo',
    'standard_conforming_strings': 'on',
    'application_name': 'rr_app',
    'IntervalStyle': 'postgres',
}

#: The session reset the stand-ins' opening messages start with: RESETs, then the tracked settings set back.
RESET = session_reset(TRACKED.get)

#: After the committed reset and clear (R498: UNLISTEN * takes effect only at a commit), a unit's or a begin's own
#: transaction: read-write first, then its isolation.
RW_OPENED = f'{database._PG_RECOMMIT}; {database._PG_READ_WRITE}; {transaction_head()}'

#: The statements of the clear, in order.
CLEAR_STATEMENTS = [
    'CLOSE ALL',
    'DEALLOCATE ALL',
    'UNLISTEN *',
    'SELECT FROM pg_catalog.pg_advisory_unlock_all() AS rr_unlock(v) WHERE rr_unlock.v IS NULL',
    'DISCARD TEMP',
    'DISCARD SEQUENCES',
]


# ==== Stand-ins ==============================================================


class _Conn:
    """A SQLAlchemy connection over psycopg2, stood in: records every message the door sends, in order."""

    def __init__(self, status=IDLE):
        self.sent = []
        self.connection = SimpleNamespace(
            dbapi_connection=SimpleNamespace(
                info=SimpleNamespace(transaction_status=status), get_parameter_status=TRACKED.get
            )
        )

    def exec_driver_sql(self, statement, parameters=None, execution_options=None):
        self.sent.append(statement)
        return None


def _backend(conn, *, in_transaction=False):
    """A database door speaking PostgreSQL over ``conn``; every PipeConnection scope yields ``conn``."""

    @contextmanager
    def scope():
        yield conn

    @contextmanager
    def held():
        yield

    backend = DatabaseBackend.__new__(DatabaseBackend)
    backend.dialect = 'postgresql'
    backend._key = backend._slot_key = 'pg-clear-target'
    backend._init_operation_state()
    backend._pc = SimpleNamespace(
        held=held,
        connection=scope,
        unit=scope,
        generated=scope,
        discarded=scope,
        in_transaction=in_transaction,
        begin=lambda: None,
        finish=lambda *, commit: None,
    )
    backend._deadline = None
    backend._interrupted = False
    backend._timeout = (0.0, 0.0)
    backend._cursors = {}
    backend._node_cursors = {}
    backend._server_versions = {}
    backend._aborted = False
    backend._holds_slot = False
    backend._ddl_in_transaction = False
    return backend


class _Cursor:
    """A psycopg2 cursor, stood in: its connection reports libpq's transaction status; every message is recorded."""

    def __init__(self, status):
        self.connection = SimpleNamespace(
            info=SimpleNamespace(transaction_status=status), get_parameter_status=TRACKED.get
        )
        self.sent = []

    def execute(self, statement, params=None):
        self.sent.append(statement if params is None else statement % tuple(params))


def _graph():
    """A graph door with a running operation and no gate."""
    backend = GraphBackend.__new__(GraphBackend)
    backend._op = Operation(lambda seconds: 'over', lambda: 30.0)
    backend._op.start(30.0)
    backend._gate = None
    backend._kept = 0
    return backend


def _operation():
    """A running operation clock of 30 s, as the vector door's."""
    op = Operation(lambda seconds: 'over', lambda: 30.0)
    op.start(30.0)
    return op


# ==== The clear itself =========================================================


def test_the_clear_is_discard_all_less_what_a_transaction_block_refuses_or_the_door_keeps():
    # The statements, in order; DISCARD ALL itself is never sent (PostgreSQL refuses it in a transaction block)
    assert [part.strip() for part in SESSION_CLEAR.split(';')] == CLEAR_STATEMENTS
    assert 'DISCARD ALL' not in SESSION_CLEAR and 'DISCARD PLANS' not in SESSION_CLEAR
    assert 'RESET' not in SESSION_CLEAR and 'AUTHORIZATION' not in SESSION_CLEAR
    # Its one function is pg_catalog's (the node owns the search_path), called so it returns no row
    assert 'FROM pg_catalog.pg_advisory_unlock_all() AS rr_unlock(v) WHERE rr_unlock.v IS NULL' in SESSION_CLEAR
    # Each part is one statement the scanner reads whole
    for part in CLEAR_STATEMENTS:
        assert parse_statement(part, 'postgresql').text == part


def test_the_reset_returns_every_setting_and_sets_the_pooler_tracked_ones_back():
    # RESET ALL skips role and session_authorization (GUC_NO_RESET_ALL): both are named
    assert SESSION_RESET == 'RESET SESSION AUTHORIZATION; RESET ROLE; RESET ALL'
    # Headed by the transaction's own isolation and DEFERRABLE, whatever the session's defaults
    head = 'SET TRANSACTION ISOLATION LEVEL READ COMMITTED, NOT DEFERRABLE'
    assert transaction_head() == head
    assert RESET == f'{head}; {SESSION_RESET}' + ''.join(f"; SET {name} = '{TRACKED[name]}'" for name in POOLER_TRACKED)
    # Nothing to read: the RESETs alone; a value it cannot write as a plain literal is left as RESET ALL made it
    assert session_reset() == f'{head}; {SESSION_RESET}'
    odd = {'application_name': "x'; DROP TABLE t; --", 'TimeZone': '50%', 'DateStyle': 'a\\b'}
    assert session_reset(odd.get) == f'{head}; {SESSION_RESET}'
    assert session_reset(lambda name: 1 / 0) == f'{head}; {SESSION_RESET}'
    assert '%' not in RESET


@pytest.mark.parametrize(
    'sql',
    [
        'SET ROLE other',
        'SET SESSION ROLE other',
        'RESET ROLE',
        'SET SESSION AUTHORIZATION other',
        'RESET SESSION AUTHORIZATION',
        "SELECT pg_catalog.set_config('role', 'other', false)",
        "SELECT set_config('session_authorization', 'other', false)",
    ],
)
def test_a_node_cannot_change_its_role_in_its_own_words(sql):
    # The door's rules refuse it on every path; only a function body (never scanned) can, hence RESET ROLE in the reset
    statement = parse_statement(sql, 'postgresql')
    with pytest.raises(ValueError):
        refuse_statement(statement, read_path=False, in_transaction=False)


# ==== The database door ========================================================


def test_a_unit_of_execute_resets_and_clears_committed_then_bounds_in_one_message():
    conn = _Conn()
    _backend(conn)._set_pg_bounds(conn, 5)
    assert conn.sent == [f'{RESET}; {SESSION_CLEAR}; {RW_OPENED}; {database._pg_bounds(5)}']


def test_a_begin_resets_and_clears_committed_then_pins_in_one_message(monkeypatch):
    monkeypatch.setattr(database, '_take_slot', lambda key: True)
    conn = _Conn()
    backend = _backend(conn)
    backend._begin({})
    backend._holds_slot = False
    assert conn.sent == [f'{RESET}; {SESSION_CLEAR}; {RW_OPENED}; {database._PG_PINNED}']


def test_a_read_explain_or_cursor_opens_read_only_then_resets_bounds_and_clears():
    # One message, two transactions: the reset and the clear committed, so the read's rollback never
    # undoes them; then the read's own, READ COMMITTED, READ ONLY and NOT DEFERRABLE whatever the session's defaults,
    # and its bounds (reads, explains and generated reads through read_only_connection; the door's cursors through
    # _declare, which adds its own after it)
    assert database._pg_read_only_statements(5, reset=RESET) == [
        f'{RESET}; {SESSION_CLEAR}; COMMIT; BEGIN; SET TRANSACTION ISOLATION LEVEL READ COMMITTED, READ ONLY, '
        f'NOT DEFERRABLE; {database._pg_bounds(5)}'
    ]
    assert database._pg_read_only_statements(5) == database._pg_read_only_statements(5, reset=session_reset())
    conn = _Conn()
    assert database._read_only_statements(5)['postgresql'](conn, 5) == (
        database._pg_read_only_statements(5, reset=RESET),
        [],
    )


def test_nothing_is_cleared_inside_the_nodes_own_transaction():
    # Before each statement of the node's transaction and in a read's savepoint, only the bounds: a held cursor the
    # node declared there and FETCHes, or its temporary table, or its own SET, lives for the transaction
    assert 'CLOSE ALL' not in database._pg_bounds(5, True) and 'RESET' not in database._pg_bounds(5, True)
    for statement in database._pg_joined_read_only_statements(5, True):
        assert 'CLOSE ALL' not in statement and 'RESET' not in statement
    conn = _Conn(status=INTRANS)
    with _backend(conn, in_transaction=True)._read_only_joined(conn, 5):
        pass
    assert conn.sent == database._pg_joined_read_only_statements(5)


def test_a_commit_clears_in_the_message_that_bounds_it():
    conn = _Conn(status=INTRANS)
    backend = _backend(conn, in_transaction=True)
    backend._finish(commit=True)
    assert conn.sent == [f'{database._pg_timeout_statement(database.COMMIT_TIMEOUT)}; {SESSION_CLEAR}']


def test_an_aborted_commit_and_a_rollback_send_nothing_more():
    # A failed transaction takes no statement, and its rollback ends what it made
    conn = _Conn(status=INERROR)
    _backend(conn, in_transaction=True)._finish(commit=True)
    assert conn.sent == []
    conn = _Conn(status=INTRANS)
    _backend(conn, in_transaction=True)._finish(commit=False)
    assert conn.sent == []


@pytest.mark.parametrize(
    'sql, leaves',
    [
        ('DECLARE c CURSOR WITH HOLD FOR SELECT 1', True),
        ('DECLARE c NO SCROLL CURSOR WITH HOLD FOR SELECT 1', True),
        ('DECLARE c CURSOR FOR SELECT 1', False),
        ('DECLARE c CURSOR WITHOUT HOLD FOR SELECT 1', False),
        ('CREATE TEMP TABLE t (a int)', True),
        ('CREATE TEMPORARY TABLE t AS SELECT 1 AS a', True),
        ('CREATE GLOBAL TEMPORARY TABLE t (a int)', True),
        ('CREATE OR REPLACE TEMP VIEW v AS SELECT 1', True),
        ('CREATE TEMP SEQUENCE s', True),
        ('CREATE TABLE t (a int)', False),
        ('PREPARE p AS SELECT 1', True),
        ('LISTEN ch', True),
        ('SELECT 1', False),
        ('INSERT INTO t VALUES (1)', False),
    ],
)
def test_which_unit_statements_clear_again_before_their_commit(sql, leaves):
    assert _leaves_session_objects(parse_statement(sql, 'postgresql')) is leaves


def _unit(sql, monkeypatch):
    """Run ``sql`` as an execute unit whose statement and rows are stood in; return what the door sent."""
    conn = _Conn()
    backend = _backend(conn)
    monkeypatch.setattr(backend, '_run', lambda *args, **kwargs: None)
    monkeypatch.setattr(backend, '_collect', lambda *args, **kwargs: {'columns': [], 'rows': [], 'affectedRows': 0})
    backend._unit_once(parse_statement(sql, 'postgresql'), None, 'object', 10, 5, wrap=True)
    return conn.sent


def test_a_unit_that_holds_a_cursor_clears_before_its_commit_one_round_trip_more(monkeypatch):
    opened = f'{RESET}; {SESSION_CLEAR}; {RW_OPENED}; {database._pg_bounds(5)}'
    assert _unit('DECLARE c CURSOR WITH HOLD FOR SELECT 1', monkeypatch) == [opened, SESSION_CLEAR]
    assert _unit('CREATE TEMP TABLE t (a int)', monkeypatch) == [opened, SESSION_CLEAR]
    # Every other unit: the opening message only, no round trip more
    assert _unit('UPDATE t SET a = 1', monkeypatch) == [opened]


def test_a_held_cursor_is_forgotten_when_its_unit_ends():
    backend = _backend(_Conn())
    backend._node_cursors = {
        'held': database._NodeCursor(guarded=True, hold=True),
        'plain': database._NodeCursor(guarded=True, hold=False),
    }
    backend._settle()
    assert backend._node_cursors == {}
    # Inside the node's transaction both stay: it is still open
    backend = _backend(_Conn(), in_transaction=True)
    backend._node_cursors = {'held': database._NodeCursor(guarded=True, hold=True)}
    backend._settle()
    assert list(backend._node_cursors) == ['held']


def test_a_schema_reflection_of_its_own_clears_with_its_first_bound_only():
    conn = _Conn()
    limit = _backend(conn)._schema_limit(conn, clear=True)
    limit(30.5)
    limit(500)
    # The reset and the clear committed, then the reflection's own READ COMMITTED transaction
    assert conn.sent == [
        f'{RESET}; {SESSION_CLEAR}; COMMIT; BEGIN; {transaction_head()}; SET LOCAL statement_timeout = 30500',
        'SET LOCAL statement_timeout = 60000',
    ]
    # In the node's transaction (a savepoint): no clear
    conn = _Conn(status=INTRANS)
    _backend(conn)._schema_limit(conn)(30.5)
    assert conn.sent == ['SET LOCAL statement_timeout = 30500']


# ==== The graph and vector doors ===============================================


def test_the_status_rules_read_libpqs_transaction_status():
    def conn(status):
        return SimpleNamespace(info=SimpleNamespace(transaction_status=status))

    assert opens_transaction(conn(IDLE)) and not opens_transaction(conn(INTRANS))
    assert commits_cleared(conn(INTRANS)) and not commits_cleared(conn(INERROR)) and not commits_cleared(conn(IDLE))
    # A connection that cannot say is never cleared: nothing is sent that its state does not call for
    assert not opens_transaction(None) and not commits_cleared(SimpleNamespace())
    assert not opens_transaction(SimpleNamespace(info=SimpleNamespace(transaction_status=True)))


def _opening(sent, head=''):
    """An opening message read as (what comes before the reset, the bound's ms, what follows the bound)."""
    assert sent.startswith(f'{head}{RESET}; SET LOCAL statement_timeout = '), sent
    rest = sent[len(f'{head}{RESET}; SET LOCAL statement_timeout = ') :]
    ms, after = rest.split('; ', 1)
    return int(ms), after


def test_the_graph_doors_first_statement_resets_then_bounds_then_clears():
    cur = _Cursor(IDLE)
    _graph()._send(cur, 'SELECT 1')
    assert len(cur.sent) == 1
    ms, after = _opening(cur.sent[0])
    assert ms > 0 and after == f'{SESSION_CLEAR}; SELECT 1'
    # Inside the transaction: the bound and the statement only
    cur = _Cursor(INTRANS)
    _graph()._send(cur, 'SELECT 2')
    assert cur.sent[0].endswith('; SELECT 2') and 'CLOSE ALL' not in cur.sent[0] and 'RESET' not in cur.sent[0]


def test_the_graph_doors_read_only_opening_and_its_commit_bound_carry_the_clear():
    cur = _Cursor(IDLE)
    _graph()._read_only(cur)
    assert _opening(cur.sent[0], head='SET TRANSACTION READ ONLY; ')[1] == SESSION_CLEAR
    cur = _Cursor(IDLE)
    _graph()._bound(cur)
    assert _opening(cur.sent[0])[1] == SESSION_CLEAR
    cur = _Cursor(INTRANS)
    graph = _graph()
    graph._bound(cur)
    graph._bound(cur, commit=True)
    # Before a FETCH the bound alone (the clear would close the cursor read); before the COMMIT, the clear with it,
    # and no reset (it would undo nothing the next opening does not)
    assert 'CLOSE ALL' not in cur.sent[0] and cur.sent[1].endswith(f'; {SESSION_CLEAR}')
    assert 'RESET' not in cur.sent[1]
    # A failed transaction's commit is a rollback: nothing more is sent with its bound
    cur = _Cursor(INERROR)
    _graph()._bound(cur, commit=True)
    assert 'CLOSE ALL' not in cur.sent[0]


def test_the_vector_doors_first_statement_and_commit_bound_carry_the_clear():
    cur = _Cursor(IDLE)
    _BoundedCursor(cur, _operation()).execute('SAVEPOINT rr_vector_op')
    # Before the SAVEPOINT, so no rollback to it undoes the reset or the clear
    assert _opening(cur.sent[0])[1] == f'{SESSION_CLEAR}; SAVEPOINT rr_vector_op'
    cur = _Cursor(INTRANS)
    bounded = _BoundedCursor(cur, _operation())
    bounded.execute('SELECT 1')
    bounded.bound()
    bounded.bound(commit=True)
    assert 'CLOSE ALL' not in cur.sent[0] and 'CLOSE ALL' not in cur.sent[1]
    assert cur.sent[2].endswith(f'; {SESSION_CLEAR}') and 'RESET' not in cur.sent[2]
    # A read that opens its transaction with a server-side cursor: the bound before its DECLARE resets and clears
    cur = _Cursor(IDLE)
    _BoundedCursor(cur, _operation()).bound()
    assert _opening(cur.sent[0])[1] == SESSION_CLEAR


# ==== Live: PostgreSQL itself =================================================


def _dsn():
    dsn = os.environ.get('RR_TEST_PG_DSN')
    if not dsn:
        pytest.skip('Set RR_TEST_PG_DSN')
    return dsn


def _connect(dsn):
    psycopg2 = pytest.importorskip('psycopg2')
    from sqlalchemy.engine import make_url

    url = make_url(dsn)
    return psycopg2.connect(
        host=url.host,
        port=url.port or 5432,
        user=url.username,
        password=url.password,
        dbname=url.database,
        connect_timeout=10,
    )


def _leave_objects(cur, name, key):
    """Make every kind of session object on the session, in a committed transaction of its own."""
    cur.execute(f'DECLARE {name}_c CURSOR WITH HOLD FOR SELECT 1')
    cur.execute(f'CREATE TEMP TABLE {name}_t (a int)')
    cur.execute(f'PREPARE {name}_p AS SELECT 1')
    cur.execute(f'LISTEN {name}_l')
    cur.execute('SELECT pg_catalog.pg_advisory_lock(%s)', (key,))
    # And session-level settings: a search_path above all (it would send an unqualified name elsewhere)
    cur.execute("SET work_mem = '7777kB'")
    cur.execute(f'SET search_path = pg_catalog, {name}_nowhere')
    # A role set from a function body, which the door's rules cannot see (the role's own: the tenant has no other)
    cur.execute("DO $$BEGIN PERFORM pg_catalog.set_config('role', current_user, false); END$$")


def _lock_held_elsewhere(other, key):
    """
    Whether another session holds the session advisory lock ``key``, asked from ``other`` (autocommit).

    The tenant role may not read pg_locks, so the lock is tried instead, and let go at once when taken.
    """
    with other.cursor() as cur:
        cur.execute('SELECT pg_catalog.pg_try_advisory_lock(%s)', (key,))
        taken = cur.fetchone()[0]
        if taken:
            cur.execute('SELECT pg_catalog.pg_advisory_unlock(%s)', (key,))
    return not taken


def _objects_left(cur, name, key, other):
    """What of :func:`_leave_objects` the session still holds, by kind."""
    cur.execute(
        'SELECT (SELECT count(*) FROM pg_catalog.pg_cursors WHERE name = %(c)s), '
        '(SELECT count(*) FROM pg_catalog.pg_prepared_statements WHERE name = %(p)s), '
        '(SELECT count(*) FROM pg_catalog.pg_listening_channels() l WHERE l = %(l)s), '
        '(pg_catalog.to_regclass(%(t)s) IS NOT NULL)::int, '
        "(pg_catalog.current_setting('work_mem') = '7777kB')::int, "
        "(pg_catalog.strpos(pg_catalog.current_setting('search_path'), %(s)s) > 0)::int, "
        "(pg_catalog.current_setting('role') <> 'none')::int",
        {'c': f'{name}_c', 'p': f'{name}_p', 'l': f'{name}_l', 't': f'pg_temp.{name}_t', 's': f'{name}_nowhere'},
    )
    held, prepared, listening, temp, work_mem, search_path, role = cur.fetchone()
    locks = int(_lock_held_elsewhere(other, key))
    return {
        'held': held,
        'prepared': prepared,
        'listening': listening,
        'locks': locks,
        'temp': temp,
        'work_mem': work_mem,
        'search_path': search_path,
        'role': role,
    }


@pytest.mark.parametrize('read_only', [False, True])
@pytest.mark.live_pg
def test_live_each_statement_of_the_clear_runs_inside_a_transaction_block(read_only):
    """PostgreSQL allows every statement of the clear inside a transaction block, a READ ONLY one too."""
    conn = _connect(_dsn())
    try:
        with conn.cursor() as cur:
            for statement in CLEAR_STATEMENTS:
                if read_only:
                    cur.execute('SET TRANSACTION READ ONLY')
                cur.execute(statement)
                # No statement of the clear sends a row: nothing of it waits on the gate's byte pool
                assert cur.description is None or cur.fetchall() == [], statement
                cur.execute('SELECT pg_catalog.current_setting(%s)', ('transaction_read_only',))
                assert cur.fetchone()[0] == ('on' if read_only else 'off')
                conn.commit()
    finally:
        conn.close()


@pytest.mark.live_pg
def test_live_discard_all_is_refused_inside_a_transaction_block():
    """The reason the clear is not DISCARD ALL: 25001 active_sql_transaction."""
    psycopg2 = pytest.importorskip('psycopg2')
    conn = _connect(_dsn())
    try:
        with conn.cursor() as cur, pytest.raises(psycopg2.Error) as refused:
            cur.execute('DISCARD ALL')
        assert refused.value.pgcode == '25001'
    finally:
        conn.close()


@pytest.mark.parametrize('opening', ['unit', 'begin', 'read'])
@pytest.mark.live_pg
def test_live_the_doors_opening_message_clears_what_an_earlier_client_left(opening):
    """The exact message each door path sends first, on a session another client left objects on."""
    conn = _connect(_dsn())
    other = _connect(_dsn())
    other.autocommit = True
    name = f'rr_clear_{uuid4().hex[:6]}'
    key = int(uuid4().hex[:12], 16)
    try:
        reset = session_reset(conn.get_parameter_status)
        message = {
            'unit': f'{reset}; {SESSION_CLEAR}; {RW_OPENED}; {database._pg_bounds(5)}',
            'begin': f'{reset}; {SESSION_CLEAR}; {RW_OPENED}; {database._PG_PINNED}',
            'read': database._pg_read_only_statements(5, reset=reset)[0],
        }[opening]
        with conn.cursor() as cur:
            _leave_objects(cur, name, key)
            conn.commit()
            before = _objects_left(cur, name, key, other)
            conn.commit()
            cur.execute(message)
            left = _objects_left(cur, name, key, other)
            # UNLISTEN takes effect at its transaction's COMMIT (PostgreSQL has no other form): every opening commits
            # its reset and clear before the node's own transaction begins, so the node's first statement sees no
            # channel an earlier client listened to, and a rollback (a read's, a failed unit's) leaves it ended
            # (R498; failing first: a unit's and a begin's first statement saw the channel, and their rollback kept it)
            conn.rollback()
            after = _objects_left(cur, name, key, other)
            conn.rollback()
        assert set(before.values()) == {1}, before
        assert set(left.values()) == {0}, left
        assert set(after.values()) == {0}, after
    finally:
        conn.close()
        other.close()


@pytest.mark.live_pg
def test_live_a_unit_opens_read_write_before_the_clear_whatever_the_roles_default():
    """transaction_read_only = off must come first in the unit's own transaction, which begins after the clear's."""
    conn = _connect(_dsn())
    try:
        with conn.cursor() as cur:
            cur.execute('SET SESSION default_transaction_read_only = on')
            conn.commit()
            # The reset's RESET ALL puts default_transaction_read_only back, but never transaction_read_only itself
            reset = session_reset(conn.get_parameter_status)
            cur.execute(f'{reset}; {SESSION_CLEAR}; {RW_OPENED}; {database._pg_bounds(5)}')
            cur.execute('CREATE TEMP TABLE rr_clear_rw (a int)')
            cur.execute('SELECT pg_catalog.current_setting(%s)', ('transaction_read_only',))
            assert cur.fetchone()[0] == 'off'
            conn.rollback()
    finally:
        conn.close()


def _door(dsn):
    from ai.egress.doors.targets import Target

    return DatabaseBackend(
        Target(key='clear:live', kind='org', owner_id='o', org_id='o', dialect='postgresql', url=dsn)
    )


def _rows(body):
    """A reply's rows as Python values (a row kept as its reply bytes is read back from them)."""
    return [json.loads(row) if isinstance(row, (bytes, bytearray)) else row for row in body['rows']]


@pytest.mark.live_pg
def test_live_a_temp_table_or_held_cursor_of_a_unit_is_gone_at_the_next_unit():
    """The stated behaviour change: such an object lives for its one unit, on any server connection."""
    door = _door(_dsn())
    name = f'rr_clear_{uuid4().hex[:6]}'
    try:
        door.call('execute', {'sql': f'CREATE TEMP TABLE {name} AS SELECT 1 AS v'}, None)
        with pytest.raises(Exception, match='does not exist'):
            door.call('read', {'sql': f'SELECT v FROM {name}'}, None)
        door.call('execute', {'sql': f'DECLARE {name}_c CURSOR WITH HOLD FOR SELECT 1 AS v'}, None)
        with pytest.raises(Exception, match='does not exist'):
            door.call('execute', {'sql': f'FETCH 1 FROM {name}_c'}, None)
        body, _ = door.call(
            'read', {'sql': f"SELECT count(*) AS n FROM pg_catalog.pg_cursors WHERE name = '{name}_c'"}, None
        )
        assert _rows(body) == [{'n': 0}]
        # Called past the listener: its reply's charge is given back here, as the listener's write would
        release_reply(body)
    finally:
        door.close()


@pytest.mark.live_pg
def test_live_inside_the_nodes_transaction_a_held_cursor_and_a_temp_table_work_to_its_end():
    """Nothing is cleared between the node's statements: its held cursor keeps its identity and its rows."""
    door = _door(_dsn())
    name = f'rr_clear_{uuid4().hex[:6]}'
    try:
        door.call('begin', {}, None)
        door.call('execute', {'sql': f'CREATE TEMP TABLE {name} AS SELECT 7 AS v'}, None)
        door.call(
            'execute',
            {'sql': f'DECLARE {name}_c CURSOR WITH HOLD FOR SELECT g AS v FROM pg_catalog.generate_series(1, 3) g'},
            None,
        )
        first, _ = door.call('execute', {'sql': f'FETCH 2 FROM {name}_c'}, None)
        rest, _ = door.call('execute', {'sql': f'FETCH ALL FROM {name}_c'}, None)
        temp, _ = door.call('read', {'sql': f'SELECT v FROM {name}'}, None)
        door.call('commit', {}, None)
        assert _rows(first) == [{'v': 1}, {'v': 2}] and _rows(rest) == [{'v': 3}]
        assert _rows(temp) == [{'v': 7}]
        # Nothing of the transaction's held cursor is left after its commit
        after, _ = door.call(
            'read', {'sql': f"SELECT count(*) AS n FROM pg_catalog.pg_cursors WHERE name = '{name}_c'"}, None
        )
        assert _rows(after) == [{'n': 0}]
    finally:
        door.close()


# ==== Live: behind PgBouncer (transaction mode) =================================


def _pooled():
    dsn = os.environ.get('RR_AUDIT_PG_DSN_POOLED')
    if not dsn:
        pytest.skip('Set RR_AUDIT_PG_DSN_POOLED')
    return dsn


def _tracked(conn):
    """The pooler-tracked settings as libpq holds them, and as the server shows them, for ``conn``."""
    held = {name: conn.get_parameter_status(name) for name in POOLER_TRACKED}
    with conn.cursor() as cur:
        shown = {}
        for name in POOLER_TRACKED:
            cur.execute(f'SHOW {name}')
            shown[name] = cur.fetchone()[0]
    conn.commit()
    return held, shown


@pytest.mark.parametrize('pooled', [False, True])
@pytest.mark.live_pg
def test_live_the_reset_puts_the_settings_a_pooler_tracks_back_to_the_connections_own(pooled):
    """
    A node's session SET of TimeZone or application_name lasts one unit, and the pooler agrees.

    Each unit's reset sets the pooler-tracked settings back to the values the
    connection opened with (``DatabaseBackend._session_reset``): what libpq
    holds, what the pooler holds for the client and what the server shows are
    those again after the unit, a pool client between units or not.
    """
    conn = _connect(_pooled() if pooled else _dsn())
    try:
        opened = {name: conn.get_parameter_status(name) for name in POOLER_TRACKED}
        connected = _tracked(conn)
        with conn.cursor() as cur:
            # The node's own session values, unlike the connection's: PgBouncer tracks them for the client
            cur.execute("SET TimeZone = 'Asia/Tokyo'; SET application_name = 'rr_clear_app'")
        conn.commit()
        assert _tracked(conn)[0]['TimeZone'] == 'Asia/Tokyo' != connected[0]['TimeZone']
        for _ in range(3):
            with conn.cursor() as cur:
                reset = session_reset(opened.get)
                cur.execute(f'{reset}; {SESSION_CLEAR}; {RW_OPENED}; {database._pg_bounds(5)}')
            conn.commit()
            # Another client of the same pool between two units
            other = _connect(_pooled() if pooled else _dsn())
            other.close()
            assert _tracked(conn) == connected
    finally:
        conn.close()


@pytest.mark.live_pg
def test_live_nothing_one_handle_leaves_on_a_pooled_server_connection_reaches_the_next_handle():
    """
    Behind PgBouncer: handle A leaves a temporary table and session settings past its unit; handle B never sees them.

    A's unit calls a function of the tenant's, made on a direct connection since the door makes none on PostgreSQL
    (no pre-COMMIT clear: only B's opening clears it), that records its server process id in a table of the tenant's, so a match with B's process id proves B's unit ran on the very server connection A's
    left them on, which had them until B's opening message.
    """
    dsn = _pooled()
    pids = f'rr_clear_pids_{uuid4().hex[:6]}'
    setup = _door(dsn)
    setup.call('execute', {'sql': f'CREATE TABLE {pids} (i int, pid int)'}, None)
    import psycopg2

    direct = psycopg2.connect(dsn)
    direct.autocommit = True
    with direct.cursor() as cur:
        cur.execute(
            f'CREATE FUNCTION public.{pids}_leave(n text, i int) RETURNS void LANGUAGE plpgsql AS $$BEGIN '
            "EXECUTE pg_catalog.format('CREATE TEMP TABLE %I AS SELECT %L AS v', n, 'node-a-temp'); "
            "PERFORM pg_catalog.set_config('work_mem', '7777kB', false); "
            "PERFORM pg_catalog.set_config('search_path', 'pg_catalog, ' || n || '_nowhere', false); "
            f"EXECUTE pg_catalog.format('INSERT INTO public.%I VALUES (%s, pg_catalog.pg_backend_pid())', '{pids}', i); "
            'END$$'
        )
    direct.close()
    seen = []
    try:
        for i in range(10):
            name = f'rr_clear_t_{uuid4().hex[:6]}'
            a = _door(dsn)
            a.call('execute', {'sql': f"SELECT public.{pids}_leave('{name}', {i})"}, None)
            a.close()
            b = _door(dsn)
            body, _ = b.call(
                'read',
                {
                    'sql': (
                        'SELECT pg_catalog.pg_backend_pid() AS pid, '
                        f"(pg_catalog.to_regclass('pg_temp.{name}') IS NOT NULL) AS seen, "
                        '(pg_catalog.pg_my_temp_schema() <> 0) AS had_temp, '
                        "pg_catalog.current_setting('work_mem') AS work_mem, "
                        "pg_catalog.current_setting('search_path') AS search_path, "
                        f'(SELECT pid FROM public.{pids} WHERE i = {i}) AS a_pid'
                    )
                },
                None,
            )
            b.close()
            seen.append(_rows(body)[0])
    finally:
        setup.call('execute', {'sql': f'DROP TABLE IF EXISTS {pids}'}, None)
        setup.call('execute', {'sql': f'DROP FUNCTION IF EXISTS public.{pids}_leave(text, int)'}, None)
        setup.close()
    same = [row for row in seen if row['pid'] == row['a_pid']]
    print(f'\n{len(same)} of {len(seen)} B units ran on the server connection A left its objects on: {seen}')
    for row in seen:
        assert row['seen'] is False and row['work_mem'] != '7777kB' and '_nowhere' not in row['search_path'], row
    # The proof needs B on A's server connection; PgBouncer hands the most recently used one back (LIFO)
    assert same, 'B never ran on the server connection A used: nothing was proven'
    assert all(row['had_temp'] for row in same), 'A left no temporary namespace on its server connection'
