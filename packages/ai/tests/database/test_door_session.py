# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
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

"""``DoorSqlSession``: rocketride_sql's side of the seam, over a fake ``NodeDatabase``.

``SqliteDoor`` stands in for the door as the interface (§1.4) describes it, and runs each operation the way the
gateway does: on R10's ``PipeConnection`` over a SQLite file, with ``$n`` placeholders, R10's refusals sent back as
``DoorQueryError`` of their kind. So the insert lane's compiled DDL and INSERTs really run, and a transaction joined
by a batch really holds or loses it. ``RecordingDoor`` answers from a script, for what only the request shows (the
PostgreSQL statements, the arguments sent) and for each error kind.

The door errors come from ``rocketlib``; this module needs that build of rocketlib.
"""

import json
import os
import threading
from contextlib import contextmanager, suppress
from datetime import date, datetime, time
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from rocketlib import DoorError, DoorMemoryError, DoorQueryError, DoorRefused
from rocketlib.doors import _encode_value
from sqlalchemy import create_engine, event, inspect
from sqlalchemy.pool import NullPool
from sqlalchemy.schema import CreateTable

from ai.common.database.db_connection import (
    EXECUTE_OVERFLOW,
    GENERATED_QUERY_IN_TRANSACTION,
    NO_TRANSACTION_WORK,
    AbortedCommitError,
    GeneratedQueryInTransactionError,
    NoTransactionOpenError,
    PipeConnection,
    TransactionAbortedError,
    TransactionLostError,
    TransactionNotCommittedError,
    _run_statement,
)
from ai.common.database.db_global_base import _sqlite_begin, _sqlite_driver_leaves_transactions, table_from_data
from ai.common.database.door_session import DoorSqlSession, compile_statement, compiler, map_schema
from ai.doors.backend import MAX_REQUEST_BYTES
from ai.common.database.sql_session import (
    DatabaseBusyError,
    DatabaseStatementError,
    DoorRefusalError,
    ResultOverflowError,
    _isDbFailure,
)

from ._pipe_harness import pipe as make_pipe


def _query_error(kind, message='refused'):
    """Build a DoorQueryError of ``kind`` whatever its constructor takes (rocketlib defines it; the kind is the
    contract).

    Args:
        kind: The §1.1 kind.
        message: Its sentence.

    Returns:
        The error.
    """
    try:
        exc = DoorQueryError(message, kind=kind)
    except TypeError:
        exc = DoorQueryError(message)
    exc.kind = kind
    return exc


# ---------------------------------------------------------------------------
# The doors
# ---------------------------------------------------------------------------


class SqliteDoor:
    """A NodeDatabase whose operations run as the gateway runs them: R10's PipeConnection over a SQLite file."""

    def __init__(self, path):
        """Open nothing yet; the engine pools nothing, as the gateway's does.

        Args:
            path: The SQLite file.
        """
        self.engine = create_engine(f'sqlite:///{path}', poolclass=NullPool, connect_args={'check_same_thread': False})
        # The base engine's SQLite setup: the transaction is SQLAlchemy's, so savepoints nest in it
        event.listen(self.engine, 'connect', _sqlite_driver_leaves_transactions)
        event.listen(self.engine, 'begin', _sqlite_begin)
        self.pipe = PipeConnection(self.engine)
        self.calls = []
        self.closed = 0

    @contextmanager
    def _gateway(self):
        """R10's exceptions back as the door's, as the gateway's error replies carry them."""
        try:
            yield
        except AbortedCommitError as e:
            raise _query_error('aborted_commit', str(e)) from None
        except TransactionAbortedError as e:
            raise _query_error('aborted', str(e)) from None
        except NoTransactionOpenError as e:
            raise _query_error('no_transaction', str(e)) from None
        except GeneratedQueryInTransactionError as e:
            raise _query_error('generated_in_transaction', str(e)) from None
        except RuntimeError as e:
            if 'exceeded max_execute_rows' in str(e):
                raise _query_error('overflow', str(e)) from None
            raise
        except Exception as e:
            raise _query_error('query', str(getattr(e, 'orig', e))) from None

    @property
    def in_transaction(self):
        return self.pipe.in_transaction

    def dialect(self):
        return 'sqlite'

    def execute(self, sql, params=None, *, row_mode='object', max_rows=25000, timeout=300):
        self.calls.append(('execute', sql, params))
        with self._gateway():
            result = self.pipe.execute(sql, params, row_mode, max_rows)
        return {'columns': [], **result}

    def read(self, sql, params=None, *, max_rows=250, timeout=30, generated=False, cut=False):
        self.calls.append(('read', sql, params, generated))
        with self._gateway():
            if generated and self.pipe.in_transaction:
                raise GeneratedQueryInTransactionError(GENERATED_QUERY_IN_TRANSACTION)
            with self.pipe.discarded() as conn:
                # cut: a longer result is answered as its first max_rows rows, as the gateway does
                result = _run_statement(conn, sql, params, 'object', 10**9 if cut else max_rows)
        if cut:
            result = {**result, 'rows': result['rows'][:max_rows]}
        return {'columns': [], **result}

    def explain(self, sql, *, generated=False):
        self.calls.append(('explain', sql, generated))
        return {'valid': True, 'error': None}

    def schema(self, tables=None, *, refresh=False):
        self.calls.append(('schema', refresh))
        with self.engine.connect() as conn:
            reflected = inspect(conn)
            names = reflected.get_table_names()
            return {
                'tables': {
                    name: [
                        {'name': c['name'], 'type': str(c['type']), 'nullable': c['nullable']}
                        for c in reflected.get_columns(name)
                    ]
                    for name in names
                },
                'primary_key': {
                    name: (reflected.get_pk_constraint(name) or {}).get('constrained_columns', []) for name in names
                },
                'foreign_keys': {
                    name: [
                        {
                            'columns': fk['constrained_columns'],
                            'referred_table': fk['referred_table'],
                            'referred_columns': fk['referred_columns'],
                        }
                        for fk in reflected.get_foreign_keys(name)
                    ]
                    for name in names
                },
            }

    def begin(self):
        self.calls.append(('begin',))
        with self._gateway():
            self.pipe.begin()

    def commit(self):
        self.calls.append(('commit',))
        with self._gateway():
            self.pipe.finish(commit=True)

    def rollback(self):
        self.calls.append(('rollback',))
        with self._gateway():
            self.pipe.finish(commit=False)

    def close(self):
        self.closed += 1
        self.pipe.close()

    def committed(self, table='t'):
        """What another connection sees in ``table``: committed rows only."""
        with self.engine.connect() as conn:
            return [tuple(row) for row in conn.exec_driver_sql(f'SELECT * FROM {table} ORDER BY 1')]


class PostgresDoor(SqliteDoor):
    """The same door over a live PostgreSQL database: R10's PipeConnection on an engine of its own."""

    def __init__(self, dsn):
        """Open nothing yet; the engine pools nothing, as the gateway's does.

        Args:
            dsn: The PostgreSQL database's URL.
        """
        self.engine = create_engine(dsn, poolclass=NullPool)
        self.pipe = PipeConnection(self.engine)
        self.calls = []
        self.closed = 0

    def dialect(self):
        return 'postgresql'


class RecordingDoor:
    """A NodeDatabase that records each request and answers from ``replies``; an exception in it is raised."""

    def __init__(self, dialect='postgresql', **replies):
        self._dialect = dialect
        self.replies = replies
        self.calls = []
        self.in_transaction = False

    def _answer(self, name, *args, **kwargs):
        self.calls.append((name, args, kwargs))
        reply = self.replies.get(name)
        if isinstance(reply, BaseException):
            raise reply
        if callable(reply):
            return reply(*args, **kwargs)
        return reply if reply is not None else {}

    def dialect(self):
        return self._dialect

    def execute(self, sql, params=None, **kwargs):
        return self._answer('execute', sql, params, **kwargs)

    def read(self, sql, params=None, **kwargs):
        return self._answer('read', sql, params, **kwargs)

    def explain(self, sql, **kwargs):
        return self._answer('explain', sql, **kwargs)

    def schema(self, tables=None, **kwargs):
        return self._answer('schema', tables, **kwargs)

    def begin(self):
        self._answer('begin')
        self.in_transaction = True

    def commit(self):
        self._end('commit')

    def rollback(self):
        self._end('rollback')

    def _end(self, name):
        """End the transaction as the real door does: whatever the answer, except busy, which never ran.

        Args:
            name: ``commit`` or ``rollback``.
        """
        try:
            self._answer(name)
        except BaseException as e:
            if getattr(e, 'kind', None) != 'busy':
                self.in_transaction = False
            raise
        self.in_transaction = False

    def close(self):
        self._answer('close')


@pytest.fixture
def door(tmp_path):
    """A SQLite-backed door holding table t (id INTEGER PRIMARY KEY, v TEXT)."""
    door = SqliteDoor(tmp_path / 'door.db')
    with door.engine.connect() as conn:
        conn.exec_driver_sql('CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT)')
        conn.commit()
    yield door
    door.pipe.close()


@pytest.fixture
def pg_door():
    """A door over the live PostgreSQL database ``RR_TEST_PG_DSN`` names, and a table name of the test's own.

    The table is dropped afterwards; the test creates it.
    """
    dsn = os.environ.get('RR_TEST_PG_DSN')
    if not dsn:
        pytest.skip('Set RR_TEST_PG_DSN to run against a live PostgreSQL server')
    door = PostgresDoor(dsn)
    table = f'rr_door_session_{uuid4().hex[:12]}'
    try:
        yield door, table
    finally:
        door.pipe.close()
        with door.engine.begin() as conn:
            conn.exec_driver_sql(f'DROP TABLE IF EXISTS {table}')
        door.engine.dispose()


# ---------------------------------------------------------------------------
# Errors: each kind is R10's own exception
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    'kind, expected',
    [
        ('aborted', TransactionAbortedError),
        ('aborted_commit', AbortedCommitError),
        ('not_committed', TransactionNotCommittedError),
        ('lost', TransactionLostError),
        ('no_transaction', NoTransactionOpenError),
        ('query', DatabaseStatementError),
        ('timeout', DatabaseStatementError),
        ('a kind not yet known', DatabaseStatementError),
    ],
)
def test_each_door_query_kind_is_raised_as_r10s_exception(kind, expected):
    """The transaction tools answer exactly as on a customer database, codes included."""
    session = DoorSqlSession(RecordingDoor(execute=_query_error(kind, 'the gateway sentence')), name='@org')
    with pytest.raises(expected, match='the gateway sentence') as raised:
        session.execute('SELECT 1', None, 'object', 10)
    if kind == 'aborted_commit':
        assert raised.value.code == 'TRANSACTION_NOT_COMMITTED'


@pytest.mark.parametrize('call', ['execute', 'commit', 'rollback'])
def test_a_busy_door_is_retryable_and_never_a_database_or_transaction_failure(call):
    """Kind 'busy' means the request waited out its turn and never ran, so the transaction is unchanged.

    It is its own exception: the gateway's sentence, not a database failure (``_isDbFailure`` is False, so the
    insert lane never reads it as a lost CREATE race or an undone batch) and no transaction error.

    Fails before this change: an unknown kind was raised as ``DatabaseStatementError``, a database failure.
    """
    door = RecordingDoor(**{call: _query_error('busy', 'the gateway sentence')})
    door.in_transaction = True
    session = DoorSqlSession(door, name='@org')
    with pytest.raises(DatabaseBusyError, match='the gateway sentence') as raised:
        if call == 'execute':
            session.execute('SELECT 1', None, 'object', 10)
        else:
            session.finish(commit=call == 'commit')
    assert not isinstance(raised.value, (DatabaseStatementError, TransactionAbortedError, TransactionNotCommittedError))
    assert not _isDbFailure(raised.value)
    # It never ran, so the transaction is still open, as the real door keeps it
    assert session.in_transaction
    assert session.format_error(raised.value) == 'the gateway sentence'


_HELD = "The server's memory for door results is held by other work; ask again shortly."


@pytest.mark.parametrize('kind', ['timeout', 'cursor_gone'])
@pytest.mark.parametrize('call', ['execute', 'read', 'explain'])
def test_a_memory_refusal_keeps_its_class_and_is_never_a_statement_error(kind, call):
    """The server's memory held the statement back, which says nothing of the statement.

    Fails before this change: a memory ``timeout`` or ``cursor_gone`` was raised as ``DatabaseStatementError``, a
    database failure (``_isDbFailure``), so a generated query answered ``{valid: false}``, an explain fed the
    repair loop, and the insert lane read a CREATE's as a lost race.
    """
    held = DoorMemoryError(_HELD, kind)
    door = RecordingDoor(**{call: held})
    session = DoorSqlSession(door, name='@org')
    with pytest.raises(DoorMemoryError) as raised:
        if call == 'execute':
            session.execute('SELECT 1', None, 'object', 10)
        elif call == 'read':
            session.read('SELECT 1')
        else:
            session.explain('SELECT 1')
    assert raised.value is held and raised.value.kind == kind and str(raised.value) == _HELD
    assert not isinstance(raised.value, DatabaseStatementError) and not _isDbFailure(raised.value)
    assert session.format_error(raised.value) == _HELD


@pytest.mark.parametrize('kind, expected', [('busy', DatabaseBusyError), ('aborted', TransactionAbortedError)])
def test_a_memory_refusal_whose_kind_r10_names_keeps_r10s_meaning(kind, expected):
    """busy: nothing ran, ask again; aborted: the node's transaction is aborted and must be rolled back."""
    session = DoorSqlSession(RecordingDoor(execute=DoorMemoryError(_HELD, kind)), name='@org')
    with pytest.raises(expected, match='held by other work') as raised:
        session.execute('SELECT 1', None, 'object', 10)
    assert not isinstance(raised.value, DatabaseStatementError)


def test_an_execute_over_its_row_cap_fails_in_r10s_words_naming_the_cap():
    """The door's overflow on execute is R10's own RuntimeError, worded as R10 words it, with the call's cap.

    Fails before this change: the gateway's sentence was raised as it came.
    """
    session = DoorSqlSession(RecordingDoor(execute=_query_error('overflow', 'the gateway sentence')), name='@org')
    with pytest.raises(RuntimeError) as raised:
        session.execute('SELECT 1', None, 'object', 10)
    assert type(raised.value) is RuntimeError
    assert str(raised.value) == EXECUTE_OVERFLOW.format(max_rows=10)


def test_an_overflow_off_execute_keeps_the_gateways_words():
    """Only execute has R10 words for an overflow; elsewhere the gateway's sentence stays, still a RuntimeError."""
    session = DoorSqlSession(RecordingDoor(read=_query_error('overflow', 'the gateway sentence')), name='@org')
    with pytest.raises(RuntimeError, match='the gateway sentence'):
        session.read('SELECT 1')


def test_no_transaction_with_work_in_the_database_is_r10s_uncoded_refusal():
    """The gateway's own kind for R10's second "no transaction" outcome: its exact sentence, and no code.

    Fails before this change: the kind was unknown, so it read as a plain database failure.
    """
    session = DoorSqlSession(
        RecordingDoor(commit=_query_error('no_transaction_work', 'the gateway sentence')), name='@org'
    )
    with pytest.raises(ValueError) as raised:
        session.finish(commit=True)
    assert type(raised.value) is ValueError
    assert str(raised.value) == NO_TRANSACTION_WORK
    assert not isinstance(raised.value, NoTransactionOpenError)


def test_a_generated_query_refused_by_the_gateway_is_r10s_refusal():
    """The gateway's refusal under the handle's lock reads as R10's own sentence."""
    session = DoorSqlSession(RecordingDoor(read=_query_error('generated_in_transaction')), name='@org')
    with pytest.raises(GeneratedQueryInTransactionError, match='A generated query cannot run inside a transaction'):
        session.read('SELECT 1')


def test_a_refusal_is_the_servers_sentence_and_a_transport_failure_a_database_one():
    """DoorRefused reaches the person as written; a lost gateway reads like a lost connection."""
    refused = DoorSqlSession(
        RecordingDoor(begin=DoorRefused('3 transactions are open on @org: the limit')), name='@org'
    )
    with pytest.raises(DoorRefusalError, match='the limit'):
        refused.begin()

    unreachable = DoorSqlSession(
        RecordingDoor(schema=DoorError('db.schema: this process has no data channel')), name='@org'
    )
    with pytest.raises(DatabaseStatementError, match='no data channel'):
        unreachable.schema()


def test_a_commit_of_an_aborted_transaction_is_refused_and_rolled_back(door):
    """R10's aborted commit through the door: the gateway rolled back, and the node says nothing was committed."""
    door.pipe.finish = _raising(AbortedCommitError('commit refused: rolled back'))
    session = DoorSqlSession(door, name='@org')
    with pytest.raises(AbortedCommitError, match='rolled back'):
        session.finish(commit=True)


def _raising(exc):
    """A callable that raises ``exc`` whatever it is called with."""

    def raise_it(*args, **kwargs):
        raise exc

    return raise_it


# ---------------------------------------------------------------------------
# Statements: what each operation sends
# ---------------------------------------------------------------------------


def test_execute_sends_the_statement_its_values_and_the_caps():
    """The row mode, the row cap and execute's timeout go to the gateway; the rows come back as sent."""
    recording = RecordingDoor(execute={'columns': ['n'], 'rows': [[1]], 'affected_rows': 0})
    session = DoorSqlSession(recording, name='@org')
    assert session.execute('SELECT $1', [Decimal('1.10')], 'array', 7) == {'rows': [[1]], 'affected_rows': 0}
    assert recording.calls == [
        ('execute', ('SELECT $1', [Decimal('1.10')]), {'row_mode': 'array', 'max_rows': 7, 'timeout': 300})
    ]


def test_a_generated_query_is_marked_generated_and_refused_while_a_transaction_is_open():
    """The read and the explain carry generated=True; with the door's begin recorded nothing is sent at all."""
    recording = RecordingDoor(read={'rows': [{'n': 1}]}, explain={'valid': False, 'error': 'no such column: x'})
    session = DoorSqlSession(recording, name='@org')
    assert session.read('SELECT n FROM t') == [{'n': 1}]
    assert session.explain('SELECT x FROM t') == (False, 'no such column: x')
    assert recording.calls[0][2]['generated'] is True and recording.calls[1][2] == {'generated': True}

    session.begin()
    sent = len(recording.calls)
    with pytest.raises(GeneratedQueryInTransactionError):
        session.read('SELECT 1')
    with pytest.raises(GeneratedQueryInTransactionError):
        session.explain('SELECT 1')
    assert len(recording.calls) == sent


def test_begin_while_one_is_open_is_refused_as_on_a_nodes_own_connection():
    """One transaction per pipe: the second begin is refused before anything is sent."""
    recording = RecordingDoor()
    session = DoorSqlSession(recording, name='@org')
    session.begin()
    with pytest.raises(ValueError, match='already open'):
        session.begin()
    assert [call[0] for call in recording.calls] == ['begin']


def test_the_schema_is_shaped_as_the_schema_tools_read_it():
    """The door's tables, primary keys and foreign keys become _getDatabaseSchema's shape; refresh drops the cache.

    Fails before this change: the keys were dropped, every table carrying empty lists.
    """
    recording = RecordingDoor(
        schema={
            'tables': {
                'w': [{'name': 'id', 'type': 'INTEGER', 'nullable': False}],
                'v': [{'name': 'w_id', 'type': 'INTEGER', 'nullable': True}],
            },
            'primary_key': {'w': ['id'], 'v': []},
            'foreign_keys': {
                'w': [],
                'v': [{'columns': ['w_id'], 'referred_table': 'w', 'referred_columns': ['id']}],
            },
        }
    )
    session = DoorSqlSession(recording, name='@team')
    assert session.schema(refresh=True) == {
        'w': {'columns': [('id', 'INTEGER')], 'primary_key': ['id'], 'foreign_keys': []},
        'v': {
            'columns': [('w_id', 'INTEGER')],
            'primary_key': [],
            'foreign_keys': [{'columns': ['w_id'], 'referred_table': 'w', 'referred_columns': ['id']}],
        },
    }
    assert recording.calls == [('schema', (None,), {'refresh': True})]
    assert map_schema({}) == {} and session.database == '@team'


def test_a_table_the_key_maps_leave_out_has_no_keys():
    """A reply without the key maps (or a table missing from them) shapes as before: empty key lists."""
    assert map_schema({'tables': {'w': [{'name': 'id', 'type': 'INTEGER'}]}}) == {
        'w': {'columns': [('id', 'INTEGER')], 'primary_key': [], 'foreign_keys': []}
    }


def test_a_generated_query_over_the_reply_limit_is_a_failed_query_not_a_bare_runtime_error():
    """A result the gateway will not answer in one reply fails the generated query as a database failure does.

    Fails before this change: ``read`` raised the overflow as a bare ``RuntimeError``, which ``_isDbFailure`` does
    not count, so ``get_data`` raised instead of answering ``{valid: false}``.
    """
    sentence = 'the result is larger than one reply may hold'
    session = DoorSqlSession(RecordingDoor(read=_query_error('overflow', sentence)), name='@org')
    with pytest.raises(ResultOverflowError) as raised:
        session.read('SELECT doc FROM blobs')
    assert str(raised.value) == sentence and _isDbFailure(raised.value)


def test_a_capped_read_asks_for_its_rows_and_a_cut_and_a_whole_read_for_neither():
    # get_data asks for one row past its limit: one request, capped there, a longer result cut and not refused.
    # With no cap the result must fit whole: the door's row cap, and a longer result is an overflow
    recording = RecordingDoor(read={'rows': [{'n': n} for n in range(7)]})
    session = DoorSqlSession(recording, name='@org')

    assert len(session.read('SELECT n FROM t', max_rows=7)) == 7
    session.read('SELECT n FROM t')

    capped, whole = recording.calls
    assert capped[0] == 'read' and capped[1] == ('SELECT n FROM t', None)
    assert capped[2] == {'generated': True, 'timeout': 60, 'max_rows': 7, 'cut': True}
    assert whole[2] == {'generated': True, 'timeout': 60, 'max_rows': 25000, 'cut': False}


def test_a_generated_query_through_the_real_door_returns_its_rows_once_and_is_cut_at_its_cap(door):
    """On SQLite through the door: one statement, its rows in order; with a cap, its first rows."""
    with door.engine.connect() as conn:
        conn.exec_driver_sql('INSERT INTO t (id, v) VALUES ' + ', '.join(f"({n}, 'v')" for n in range(1, 1201)))
        conn.commit()
    session = DoorSqlSession(door, name='@org')
    rows = session.read('SELECT id FROM t ORDER BY id')
    assert [row['id'] for row in rows] == list(range(1, 1201))
    assert [row['id'] for row in session.read('SELECT id FROM t ORDER BY id', max_rows=5)] == [1, 2, 3, 4, 5]
    assert door.calls[-1][0] == 'read' and door.calls[-1][3] is True


def test_close_never_raises():
    """The pipe is ending: a failing close is logged, not raised."""
    DoorSqlSession(RecordingDoor(close=DoorError('gone')), name='@org').close()


# ---------------------------------------------------------------------------
# DDL and inserts: compiled for the door's dialect with $n placeholders
# ---------------------------------------------------------------------------


@pytest.mark.parametrize('dialect, key', [('postgresql', 'id SERIAL NOT NULL'), ('sqlite', 'id INTEGER NOT NULL')])
def test_the_create_table_is_compiled_for_each_dialect(dialect, key):
    """The auto-created table's DDL, as each target writes it."""
    ddl, params = compile_statement(CreateTable(table_from_data('w', [{'n': 1, 's': 'x'}])[0]), compiler(dialect))
    assert ddl.strip().startswith('CREATE TABLE w') and key in ddl and params == []


def test_a_dialect_the_node_cannot_write_for_is_refused():
    """Only the door's two dialects are compiled for."""
    with pytest.raises(RuntimeError, match='cannot write SQL for'):
        compiler('mysql')


def _postgres_door(columns):
    """A recording PostgreSQL door whose catalog read answers ``columns`` for table w."""
    return RecordingDoor(
        'postgresql',
        read=lambda sql, params, **kwargs: {'rows': columns},
        execute={'rows': [], 'affected_rows': 1},
    )


def test_the_insert_is_compiled_with_numbered_placeholders_and_typed_values():
    """One multi-row INSERT per run, $1..$n, the values as given: the door converts bytes, decimals and times."""
    recording = _postgres_door(
        [
            {'name': 'id', 'filled': True, 'pk': True, 'type': None},
            {'name': 'raw', 'filled': False, 'pk': False, 'type': None},
            {'name': 'amount', 'filled': False, 'pk': False, 'type': None},
            {'name': 'at', 'filled': False, 'pk': False, 'type': None},
        ]
    )
    when, day, clock = datetime(2026, 12, 4, 9, 30), date(2026, 12, 4), time(9, 30)
    rows = [
        {'id': None, 'raw': b'\x00\x01', 'amount': Decimal('1.10'), 'at': when},
        {'raw': b'', 'amount': Decimal('2'), 'at': day},
        {'raw': None, 'amount': None, 'at': clock},
    ]
    DoorSqlSession(recording, name='@org').insert_rows('w', rows)

    catalog = recording.calls[0]
    assert catalog[0] == 'read' and 'information_schema.columns' in catalog[1][0] and catalog[1][1] == ['w']
    inserts = [call for call in recording.calls if call[0] == 'execute']
    assert len(inserts) == 1
    sql, params = inserts[0][1]
    assert sql == 'INSERT INTO w (raw, amount, at) VALUES ($1, $2, $3), ($4, $5, $6), ($7, $8, $9)'
    assert params == [b'\x00\x01', Decimal('1.10'), when, b'', Decimal('2'), day, None, None, clock]
    # One statement outside a transaction is its own unit: no begin of the batch's own
    assert not any(call[0] == 'begin' for call in recording.calls)


def test_a_json_bool_reaches_a_postgresql_boolean_column_as_a_bool():
    """``[{"name":"a","active":true}]`` into ``flags(name text, active boolean)`` binds ``True``, as before.

    The insert lane turns a bool into 1/0 (``_prepare_value``); before the door SQLAlchemy's Boolean bind
    processor, on the reflected table, turned it back. Fails before this change: ``True`` was bound as ``1``
    under an untyped placeholder, and PostgreSQL refused the batch ("column "active" is of type boolean but
    expression is of type integer"), which the answers lane only logged.
    """
    recording = _postgres_door(
        [
            {'name': 'name', 'filled': False, 'pk': False, 'type': 'text'},
            {'name': 'active', 'filled': False, 'pk': False, 'type': 'boolean'},
        ]
    )
    DoorSqlSession(recording, name='@org').insert_rows('flags', [{'name': 'a', 'active': True}])

    catalog_sql = recording.calls[0][1][0]
    assert 'format_type' in catalog_sql and '%' not in catalog_sql
    sql, params = [call[1] for call in recording.calls if call[0] == 'execute'][0]
    assert sql == 'INSERT INTO flags (name, active) VALUES ($1, $2)'
    # 1 == True in Python: the type is what PostgreSQL sees
    assert params == ['a', True] and type(params[1]) is bool


def test_the_other_postgresql_values_bind_as_the_reflected_table_bound_them():
    """Every other type keeps the base's binding: JSON encoded by its column's processor, the rest as given.

    The base JSON-encoded a list or dict for the insert (``_prepare_value``) and JSON's processor encoded that
    text again, so a json or jsonb column stored a JSON string; a None into one was stored as JSON null. Both are
    kept as the base had them (reported for a decision). Numeric, timestamps, text and a type SQLAlchemy does not
    name (an enum) bind as given.
    """
    recording = _postgres_door(
        [
            {'name': 'doc', 'filled': False, 'pk': False, 'type': 'jsonb'},
            {'name': 'note', 'filled': False, 'pk': False, 'type': 'json'},
            {'name': 'amount', 'filled': False, 'pk': False, 'type': 'numeric(10,2)'},
            {'name': 'at', 'filled': False, 'pk': False, 'type': 'timestamp(3) with time zone'},
            {'name': 'mood', 'filled': False, 'pk': False, 'type': 'mood'},
            {'name': 'n', 'filled': False, 'pk': False, 'type': 'integer'},
        ]
    )
    when = datetime(2026, 12, 4, 9, 30)
    row = {'doc': {'a': 1}, 'note': None, 'amount': Decimal('1.10'), 'at': when, 'mood': 'happy', 'n': 7}
    DoorSqlSession(recording, name='@org').insert_rows('w', [row])

    _, params = [call[1] for call in recording.calls if call[0] == 'execute'][0]
    assert params == ['"{\\"a\\": 1}"', 'null', Decimal('1.10'), when, 'happy', 7]


def test_a_value_its_postgresql_column_refuses_fails_the_batch_as_before():
    """A value Boolean's processor refuses (2) failed the base's INSERT as a database failure; so it does here.

    Nothing is sent, and the batch fails with the insert lane's own sentence and the processor's words.
    """
    recording = _postgres_door([{'name': 'active', 'filled': False, 'pk': False, 'type': 'boolean'}])
    with pytest.raises(RuntimeError, match=r'Insert into "flags" failed: Value 2 is not None, True, or False'):
        DoorSqlSession(recording, name='@org').insert_rows('flags', [{'active': 2}])
    assert not any(call[0] == 'execute' for call in recording.calls)


def test_sqlite_values_bind_as_the_insert_lane_prepares_them():
    """No base to restore on SQLite (the node reached PostgreSQL only): a bool binds as 1, untouched by its type."""
    recording = RecordingDoor(
        'sqlite',
        read=lambda sql, params, **kwargs: {'rows': [{'name': 'active', 'filled': 0, 'pk': 0, 'type': 'BOOLEAN'}]},
        execute={'rows': [], 'affected_rows': 1},
    )
    DoorSqlSession(recording, name='@org').insert_rows('flags', [{'active': True}])
    _, params = [call[1] for call in recording.calls if call[0] == 'execute'][0]
    assert params == [1] and type(params[0]) is int


def test_rows_with_nothing_to_bind_are_default_values_and_several_statements_one_unit():
    """Every column the database's: DEFAULT VALUES; more than one statement: one transaction of the batch's own."""
    recording = _postgres_door([{'name': 'id', 'filled': True, 'pk': True, 'type': None}])
    DoorSqlSession(recording, name='@org').insert_rows('w', [{}, {'id': None}])
    kinds = [call[0] for call in recording.calls]
    assert kinds == ['read', 'begin', 'execute', 'execute', 'commit']
    assert [call[1][0] for call in recording.calls if call[0] == 'execute'] == ['INSERT INTO w DEFAULT VALUES'] * 2


def test_a_batch_over_the_doors_request_limit_is_several_inserts_each_within_it():
    """Rows that bind few values but many bytes are split by bytes: every INSERT is a request the door takes.

    Each row is about 1.4 MiB on the wire: 100,000 non-ASCII characters (six bytes each, as the server's JSON
    escapes them) and 600,000 bytes (800,000 characters of base64). Forty of them are about 56 MiB.

    Fails before this change: a run was split by bind values alone, so the forty rows were one INSERT, which the
    door refuses whole (a request holds ``MAX_REQUEST_BYTES`` at most) and nothing of the batch was written.
    """
    recording = _postgres_door(
        [
            {'name': 'body', 'filled': False, 'pk': False, 'type': 'text'},
            {'name': 'raw', 'filled': False, 'pk': False, 'type': None},
        ]
    )
    rows = [{'body': 'é' * 100_000, 'raw': bytes(600_000)} for _ in range(40)]
    DoorSqlSession(recording, name='@org').insert_rows('w', rows)

    kinds = [call[0] for call in recording.calls]
    executes = [call[1] for call in recording.calls if call[0] == 'execute']
    assert len(executes) > 1 and kinds == ['read', 'begin', *['execute'] * len(executes), 'commit']
    # Each request as the server measures it (ai.doors.service): the JSON of its arguments, the values as sent
    for sql, params in executes:
        arguments = {'correlationId': '', 'sql': sql, 'params': [_encode_value(value) for value in params]}
        assert len(json.dumps(arguments, default=str)) <= MAX_REQUEST_BYTES
    # Every row is in one INSERT, in the batch's order
    assert sum(len(params) for _, params in executes) == 2 * len(rows)


def test_a_row_over_the_request_limit_goes_alone_and_the_doors_refusal_is_raised():
    """One row larger than a request cannot be split: it is sent by itself and the door's sentence reaches the node."""
    sentence = 'this request is larger than one door request holds: nothing of it ran. Send less at once.'
    recording = _postgres_door([{'name': 'body', 'filled': False, 'pk': False, 'type': 'text'}])

    def execute(sql, params, **kwargs):
        # The door's own rule: only a request over its limit is refused
        if len(json.dumps([_encode_value(value) for value in params], default=str)) > MAX_REQUEST_BYTES:
            raise DoorRefused(sentence)
        return {'rows': [], 'affected_rows': 1}

    recording.replies['execute'] = execute
    rows = [{'body': 'small'}, {'body': 'x' * (MAX_REQUEST_BYTES + 1)}, {'body': 'small'}]
    with pytest.raises(Exception, match='Send less at once'):
        DoorSqlSession(recording, name='@org').insert_rows('w', rows)

    # The first row went by itself and was taken; the oversized row went alone and was refused; the third was never
    # sent, and the batch's own transaction was rolled back, never committed
    sent = [call[1][1] for call in recording.calls if call[0] == 'execute']
    assert sent[0] == ['small'] and len(sent) == 2
    assert len(sent[1]) == 1 and len(sent[1][0]) == MAX_REQUEST_BYTES + 1
    assert [call[0] for call in recording.calls] == ['read', 'begin', 'execute', 'execute', 'rollback']


def test_a_batch_whose_own_commit_is_answered_busy_is_rolled_back_and_the_next_begins_its_own():
    """A busy commit never ran, so the batch's own transaction is still open: it is rolled back, not left open.

    Fails before this change: the transaction stayed open, so the next batch joined it in a savepoint, reported
    success and was never committed.
    """
    recording = _postgres_door([{'name': 'id', 'filled': True, 'pk': True, 'type': None}])
    recording.replies['commit'] = _query_error('busy', 'the gateway sentence')
    session = DoorSqlSession(recording, name='@org')
    with pytest.raises(DatabaseBusyError, match='the gateway sentence'):
        session.insert_rows('w', [{}, {}])
    assert [call[0] for call in recording.calls][-2:] == ['commit', 'rollback']
    assert not session.in_transaction

    del recording.replies['commit']
    recording.calls.clear()
    session.insert_rows('w', [{}, {}])
    assert [call[0] for call in recording.calls] == ['read', 'begin', 'execute', 'execute', 'commit']


def test_a_generated_column_the_row_leaves_out_is_left_to_postgresql(pg_door):
    """A ``GENERATED ALWAYS`` column is the database's to fill, omitted or sent as null, as on the engine path.

    Fails before this change: the catalog read named no generated column as filled, so the batch bound it as NULL
    and PostgreSQL refused the INSERT ("cannot insert a non-DEFAULT value into column").
    """
    door, table = pg_door
    with door.engine.begin() as conn:
        conn.exec_driver_sql(
            f'CREATE TABLE {table} (id serial PRIMARY KEY, a int, b int GENERATED ALWAYS AS (a * 2) STORED)'
        )
    DoorSqlSession(door, name='@org').insert_rows(table, [{'a': 1}, {'a': 2, 'b': None}])
    assert door.committed(table) == [(1, 1, 2), (2, 2, 4)]


def test_a_missing_table_is_created_and_then_filled(door):
    """The insert lane on a target without its table: the CREATE and the INSERT both run, the id left to SQLite."""
    session = DoorSqlSession(door, name='@org')
    session.insert_rows('fresh', [{'n': 1, 's': 'a'}, {'n': 2, 's': None}])
    assert door.committed('fresh') == [(1, 1, 'a'), (2, 2, None)]


def test_a_batch_outside_a_transaction_commits_and_a_refused_one_leaves_nothing(door):
    """The batch is one unit: a row SQLite refuses undoes every row of it, and the message is the database's."""
    session = DoorSqlSession(door, name='@org')
    session.insert_rows('t', [{'v': 'a'}])
    with pytest.raises(RuntimeError, match='Insert into "t" failed: UNIQUE constraint failed'):
        session.insert_rows('t', [{'v': 'b'}, {'id': 1, 'v': 'dup'}])
    assert door.committed() == [(1, 'a')]


def test_a_batch_inside_a_transaction_joins_it_and_a_refused_one_undoes_only_itself(door):
    """The savepoint keeps the caller's earlier write; the transaction stays usable and commits it."""
    session = DoorSqlSession(door, name='@org')
    session.begin()
    session.execute("INSERT INTO t (v) VALUES ('earlier')", None, 'object', 10)
    with pytest.raises(RuntimeError, match='UNIQUE constraint failed'):
        session.insert_rows('t', [{'v': 'batch'}, {'id': 1, 'v': 'dup'}])
    session.insert_rows('t', [{'v': 'kept'}])
    assert door.committed() == []
    session.finish(commit=True)
    assert door.committed() == [(1, 'earlier'), (2, 'kept')]
    sent = [call[1] for call in door.calls if call[0] == 'execute']
    assert 'SAVEPOINT rocketride_insert_batch' in sent and 'ROLLBACK TO SAVEPOINT rocketride_insert_batch' in sent


def test_a_failed_batch_whose_undo_is_refused_rolls_the_whole_transaction_back(door):
    """The savepoint's undo answered busy: the transaction is rolled back and said so, never kept half a batch.

    Fails before this change: the refused undo was only logged, so the caller's commit kept the batch's first row
    beside its own, of a batch reported failed.
    """
    real_execute = door.execute

    def undo_answered_busy(sql, params=None, **kwargs):
        if sql.startswith('ROLLBACK TO SAVEPOINT'):
            door.calls.append(('execute', sql, params))
            raise _query_error('busy', 'waited out its turn')
        return real_execute(sql, params, **kwargs)

    door.execute = undo_answered_busy
    session = DoorSqlSession(door, name='@org')
    session.begin()
    session.execute("INSERT INTO t (v) VALUES ('earlier')", None, 'object', 10)
    with pytest.raises(RuntimeError) as raised:
        session.insert_rows('t', [{'v': 'batch'}, {'id': 1, 'v': 'dup'}])
    # No transaction is open now, so the caller's commit is refused (the test door words the pipe connection's refusal as a query's)
    with suppress(ValueError, DatabaseStatementError):
        session.finish(commit=True)
    assert door.committed() == []
    assert isinstance(raised.value, TransactionAbortedError) and 'rolled back' in str(raised.value)
    assert ('rollback',) in door.calls and not session.in_transaction


def test_a_batch_whose_release_is_refused_rolls_the_whole_transaction_back(door):
    """The savepoint's release answered busy: the transaction is rolled back and said so, never kept the batch.

    Fails before this change: the refused release was raised as busy (nothing ran, retry) while the batch's rows
    stayed in the open transaction, so the caller's commit kept a batch it was told had failed.
    """
    real_execute = door.execute

    def release_answered_busy(sql, params=None, **kwargs):
        if sql == 'RELEASE SAVEPOINT rocketride_insert_batch':
            door.calls.append(('execute', sql, params))
            raise _query_error('busy', 'waited out its turn')
        return real_execute(sql, params, **kwargs)

    door.execute = release_answered_busy
    session = DoorSqlSession(door, name='@org')
    session.begin()
    session.execute("INSERT INTO t (v) VALUES ('earlier')", None, 'object', 10)
    with pytest.raises(Exception) as raised:
        session.insert_rows('t', [{'v': 'batch'}, {'v': 'more'}])
    # No transaction is open now, so the caller's commit is refused (the test door words that refusal as a query's)
    with suppress(ValueError, DatabaseStatementError):
        session.finish(commit=True)
    assert door.committed() == []
    assert isinstance(raised.value, TransactionAbortedError) and 'rolled back' in str(raised.value)
    assert ('rollback',) in door.calls and not session.in_transaction


def test_a_table_created_inside_a_transaction_goes_with_its_rollback(door):
    """SQLite runs DDL inside the transaction: the batch's table is the transaction's until it commits."""
    session = DoorSqlSession(door, name='@org')
    session.begin()
    session.insert_rows('fresh', [{'n': 1}])
    assert session.execute('SELECT n FROM fresh', None, 'object', 10)['rows'] == [{'n': 1}]
    session.finish(commit=False)
    with pytest.raises(DatabaseStatementError, match='no such table: fresh'):
        session.execute('SELECT n FROM fresh', None, 'object', 10)


def test_a_table_that_cannot_be_created_fails_the_batch_naming_it(door):
    """A batch whose shape makes no table, on a target without one: refused with the lane's own sentence."""
    with pytest.raises(RuntimeError, match='"absent" does not exist and could not be created'):
        DoorSqlSession(door, name='@org').insert_rows('absent', [['not', 'a', 'row']])


def test_a_failure_the_gateway_worded_before_the_insert_fails_the_lane_in_its_own_words():
    """The catalog read ahead of the INSERT is refused: the lane raises the gateway's sentence, not a fixed one."""
    lane = make_pipe(SimpleNamespace(table='t', may_write=True))
    lane._session = DoorSqlSession(
        RecordingDoor(read=_query_error('query', 'permission denied for schema pg_catalog')), name='@org'
    )

    with pytest.raises(DatabaseStatementError, match='^permission denied for schema pg_catalog$'):
        lane._insertData([{'v': 'x'}])


@pytest.mark.full
def test_calls_on_one_pipe_never_interleave_with_a_batch(door):
    """The session's lock holds the batch's catalog read, CREATE and INSERT together, as PipeConnection.held does."""
    session = DoorSqlSession(door, name='@org')
    entered, release = threading.Event(), threading.Event()
    real_read = door.read

    def slow_read(*args, **kwargs):
        entered.set()
        release.wait(5)
        return real_read(*args, **kwargs)

    door.read = slow_read
    batch = threading.Thread(target=session.insert_rows, args=('t', [{'v': 'a'}]))
    batch.start()
    entered.wait(5)
    began = threading.Thread(target=session.begin)
    began.start()
    began.join(0.2)
    assert began.is_alive()
    release.set()
    batch.join(5)
    began.join(5)
    assert door.committed() == [(1, 'a')] and session.in_transaction
    session.finish(commit=False)
