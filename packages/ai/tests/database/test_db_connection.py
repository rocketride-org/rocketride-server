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

"""Tests for ai.common.database.db_connection: the statement helpers and one pipe's connection.

The result shaping, the aborted-transaction check and the savepoint mapping are the statement layer every raw-SQL
path shares; the binding of ``$1..$n`` is tested in ``test_db_connection_binds.py``. ``PipeConnection`` is tested
here on recording stand-ins (what it asks of SQLAlchemy) and on a real SQLite file (what the database ends up
holding).
"""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.pool import NullPool

from ai.common.database import db_connection as db_connection_module
from ai.common.database.db_connection import (
    PipeConnection,
    TransactionAbortedError,
    _transaction_aborted,
    shape_execute_result,
)


# ---------------------------------------------------------------------------
# Result shaping
# ---------------------------------------------------------------------------


def _engine_with_rows():
    """Return an in-memory SQLite engine holding table t with two rows.

    Returns:
        The engine.
    """
    # One shared connection, so the table survives from setup to the test's own connect
    engine = create_engine('sqlite://')
    with engine.begin() as conn:
        conn.execute(text('CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT)'))
        conn.execute(text("INSERT INTO t (id, v) VALUES (1, 'x'), (2, 'y')"))
    return engine


def test_shape_execute_result_array_mode():
    """row_mode='array' keeps column order and duplicate names: positional rows."""
    with _engine_with_rows().connect() as conn:
        shaped = shape_execute_result(conn.execute(text('SELECT id, v FROM t ORDER BY id')), 10, row_mode='array')
    assert shaped == {'rows': [[1, 'x'], [2, 'y']], 'affected_rows': 0}


def test_shape_execute_result_default_stays_object():
    """The default shape is one dict per row."""
    with _engine_with_rows().connect() as conn:
        shaped = shape_execute_result(conn.execute(text('SELECT id, v FROM t ORDER BY id')), 10)
    assert shaped == {'rows': [{'id': 1, 'v': 'x'}, {'id': 2, 'v': 'y'}], 'affected_rows': 0}


def test_shape_execute_result_reports_an_overflow_as_none():
    """One row past the cap is enough to know the result overflows."""
    with _engine_with_rows().connect() as conn:
        assert shape_execute_result(conn.execute(text('SELECT id FROM t')), 1) is None


def test_sanitize_value_reads_a_bytea_memoryview_as_its_bytes():
    """Failing first: psycopg2's bytea is a memoryview, whose str() was '<memory at 0x...>'.

    The data was lost and a heap address shown to the model; it is decoded as a ``bytes`` value is. The mutation
    pair: ``bytes`` and ``bytearray`` read the same, and every other type is as before.
    """
    sanitize_value = db_connection_module.sanitize_value
    assert sanitize_value(memoryview(b'hi\xff')) == sanitize_value(b'hi\xff') == 'hi�'
    assert sanitize_value(bytearray(b'ok')) == 'ok'
    assert '<memory at' not in str(db_connection_module.sanitize_row({'b': memoryview(b'x'), 'n': 1}))
    assert sanitize_value({'a': [1]}) == '{"a": [1]}' and sanitize_value('s') == 's'


# ---------------------------------------------------------------------------
# The aborted-transaction check
# ---------------------------------------------------------------------------


def test_transaction_aborted_reads_the_driver_status():
    """Psycopg reports an aborted transaction block as transaction_status 3."""
    conn = MagicMock()
    conn.connection.dbapi_connection.info.transaction_status = 3
    assert _transaction_aborted(conn) is True

    # INTRANS: a healthy open transaction
    conn.connection.dbapi_connection.info.transaction_status = 2
    assert _transaction_aborted(conn) is False


def test_transaction_aborted_is_false_when_the_driver_cannot_say():
    """MySQL/SQLite drivers expose no transaction status; committing is legitimate."""
    conn = MagicMock()
    del conn.connection.dbapi_connection.info
    assert _transaction_aborted(conn) is False


# ---------------------------------------------------------------------------
# PipeConnection on recording stand-ins: what it asks of SQLAlchemy
# ---------------------------------------------------------------------------


class _FakeNested:
    """Recording stand-in for a SQLAlchemy NestedTransaction (SAVEPOINT)."""

    def __init__(self, name):
        """Active, neither committed nor rolled back.

        Args:
            name: The savepoint's name in the database, as SQLAlchemy keeps it on the handle.
        """
        self._savepoint = name
        self.committed = False
        self.rolled_back = False
        self.is_active = True

    def commit(self):
        """RELEASE: record it and deactivate."""
        self.committed = True
        self.is_active = False

    def rollback(self):
        """ROLLBACK TO: record it and deactivate."""
        self.rolled_back = True
        self.is_active = False


class _FakeTrans:
    """Recording stand-in for the root SQLAlchemy transaction."""

    def __init__(self):
        """Neither committed nor rolled back."""
        self.committed = False
        self.rolled_back = False

    def commit(self):
        """Record the commit."""
        self.committed = True

    def rollback(self):
        """Record the rollback."""
        self.rolled_back = True


class _FakeDialect:
    """Recording stand-in for the dialect: the savepoints released by name, outside any handle."""

    def __init__(self):
        """Nothing released yet."""
        self.released = []

    def do_release_savepoint(self, conn, name):
        """Record a RELEASE SAVEPOINT sent by name."""
        self.released.append(name)


class _FakeConn:
    """Recording stand-in for a SQLAlchemy Connection: begin, begin_nested, close; no execute.

    With no ``execute``, a statement that falls through to raw execution raises AttributeError, which is how the
    savepoint tests tell an intercepted statement from one sent to the database.
    """

    def __init__(self):
        """Open, no transaction, no savepoint taken."""
        self.invalidated = False
        self.closed = False
        self.trans = None
        self.nested = []
        self.dialect = _FakeDialect()

    def begin(self):
        """Open the root transaction."""
        self.trans = _FakeTrans()
        return self.trans

    def begin_nested(self):
        """Take a savepoint, named as SQLAlchemy names its own."""
        nested = _FakeNested(f'sa_savepoint_{len(self.nested) + 1}')
        self.nested.append(nested)
        return nested

    def in_transaction(self):
        """No implicit transaction is ever left open on the stand-in."""
        return False

    def rollback(self):
        """Nothing to roll back implicitly."""

    def close(self):
        """Record the close."""
        self.closed = True


class _FakeEngine:
    """Recording stand-in for an engine; keeps the connections it handed out."""

    def __init__(self):
        """No connection yet."""
        self.connections = []

    def connect(self):
        """Hand out a new recording connection.

        Returns:
            The connection.
        """
        conn = _FakeConn()
        self.connections.append(conn)
        return conn


@pytest.fixture
def faked():
    """A PipeConnection over a recording engine, with a transaction open.

    Returns:
        ``(pipe_connection, engine)``.
    """
    engine = _FakeEngine()
    pc = PipeConnection(engine)
    pc.begin()
    return pc, engine


def test_nothing_connects_until_a_call_needs_the_database():
    """Constructing the holder opens nothing; a commit with no transaction opens nothing either."""
    engine = _FakeEngine()
    pc = PipeConnection(engine)
    with pytest.raises(ValueError, match='No transaction is open on this pipe'):
        pc.finish(commit=True)
    assert engine.connections == [] and not pc.is_open


def test_savepoint_statement_is_intercepted(faked):
    """SAVEPOINT becomes a nested transaction, not raw SQL."""
    pc, engine = faked
    assert pc.execute('savepoint sp1', None, 'object', 10) == {'rows': [], 'affected_rows': 0}
    assert len(engine.connections[0].nested) == 1


def test_release_savepoint_commits_nested(faked):
    """RELEASE SAVEPOINT commits the nested transaction."""
    pc, engine = faked
    pc.execute('savepoint sp1', None, 'object', 10)
    pc.execute('release savepoint sp1', None, 'object', 10)
    assert engine.connections[0].nested[0].committed


def test_rollback_to_savepoint_rolls_back_nested(faked):
    """ROLLBACK TO SAVEPOINT rolls the nested transaction back."""
    pc, engine = faked
    pc.execute('savepoint sp1', None, 'object', 10)
    pc.execute('ROLLBACK TO SAVEPOINT sp1;', None, 'object', 10)
    assert engine.connections[0].nested[0].rolled_back


def test_rollback_to_unknown_savepoint_raises(faked):
    """A savepoint this transaction never took is named in the error, which carries the refused statement's code."""
    pc, _engine = faked
    with pytest.raises(ValueError, match='unknown savepoint') as refused:
        pc.execute('rollback to savepoint nope', None, 'object', 10)
    assert refused.value.code == 'INVALID_STATEMENT'


def test_nested_savepoints_unwind_lifo(faked):
    """ROLLBACK TO an outer savepoint rolls back every later one as well."""
    pc, engine = faked
    pc.execute('savepoint sp1', None, 'object', 10)
    pc.execute('savepoint sp2', None, 'object', 10)
    pc.execute('rollback to savepoint sp1', None, 'object', 10)
    nested = engine.connections[0].nested
    assert nested[1].rolled_back and nested[0].rolled_back


@pytest.mark.parametrize('commit', [True, False], ids=['commit', 'rollback'])
def test_finish_ends_open_savepoints_with_the_transaction_and_keeps_the_connection(faked, commit):
    """One COMMIT or ROLLBACK ends the transaction and its savepoints: none is released or rolled back on its own.

    The pipe forgets them and keeps its connection for the next begin.
    """
    # A savepoint the caller took and left open
    pc, engine = faked
    pc.execute('savepoint sp1', None, 'object', 10)
    pc.finish(commit=commit)

    # The root alone was ended; the savepoint saw no statement of its own
    conn = engine.connections[0]
    assert (conn.trans.committed, conn.trans.rolled_back) == (commit, not commit)
    assert not conn.nested[0].committed and not conn.nested[0].rolled_back
    assert not conn.closed and pc.is_open and not pc.in_transaction and pc._savepoints == []


def test_rollback_to_savepoint_keeps_target_rerollbackable(faked):
    """Postgres keeps the target after ROLLBACK TO: a repeated one runs against a freshly taken savepoint.

    The savepoint each rollback left in place is released before the target is taken again, so repeated rollbacks
    to one name do not pile up savepoints in the database.
    """
    pc, engine = faked
    pc.execute('savepoint sp1', None, 'object', 10)
    pc.execute('rollback to savepoint sp1', None, 'object', 10)
    pc.execute('rollback to savepoint sp1', None, 'object', 10)
    conn = engine.connections[0]
    nested = conn.nested
    assert len(nested) == 3  # the original and one re-take per rollback
    assert nested[0].rolled_back and nested[1].rolled_back
    assert conn.dialect.released == ['sa_savepoint_1', 'sa_savepoint_2']


def test_a_release_in_an_aborted_transaction_is_refused_and_keeps_the_savepoint(faked, monkeypatch):
    """PostgreSQL refuses RELEASE in an aborted transaction and keeps the savepoint; the pipe refuses it unsent.

    The ROLLBACK TO that recovers the transaction then finds the savepoint where the caller left it.
    """
    # A savepoint, then a transaction the driver reports aborted, as psycopg does after a failed statement
    pc, engine = faked
    pc.execute('savepoint sp1', None, 'object', 10)
    monkeypatch.setattr(db_connection_module, '_transaction_aborted', lambda conn: True)

    # The RELEASE is refused, saying how to recover, and the savepoint is neither released nor forgotten
    with pytest.raises(TransactionAbortedError, match='roll back to a savepoint'):
        pc.execute('release savepoint sp1', None, 'object', 10)
    nested = engine.connections[0].nested
    assert not nested[0].committed and [name for name, _ in pc._savepoints] == ['sp1']

    # The recovery rolls back to it
    pc.execute('rollback to savepoint sp1', None, 'object', 10)
    assert nested[0].rolled_back


def test_rollback_to_then_release_succeeds(faked):
    """The re-taken target releases cleanly."""
    pc, engine = faked
    pc.execute('savepoint sp1', None, 'object', 10)
    pc.execute('rollback to savepoint sp1', None, 'object', 10)
    pc.execute('release savepoint sp1', None, 'object', 10)
    nested = engine.connections[0].nested
    assert nested[0].rolled_back and nested[1].committed


def test_rollback_to_destroys_descendants_but_keeps_target(faked):
    """ROLLBACK TO sp1 forgets sp2 but sp1 survives."""
    pc, _engine = faked
    pc.execute('savepoint sp1', None, 'object', 10)
    pc.execute('savepoint sp2', None, 'object', 10)
    pc.execute('rollback to savepoint sp1', None, 'object', 10)
    with pytest.raises(ValueError, match='unknown savepoint: sp2'):
        pc.execute('rollback to savepoint sp2', None, 'object', 10)
    pc.execute('release savepoint sp1', None, 'object', 10)


def test_release_without_the_savepoint_keyword_is_intercepted(faked):
    """Postgres accepts `RELEASE sp1`; it must not fall through to raw SQL."""
    pc, engine = faked
    pc.execute('savepoint sp1', None, 'object', 10)
    pc.execute('release sp1', None, 'object', 10)
    assert engine.connections[0].nested[0].committed is True


def test_rollback_to_without_the_savepoint_keyword_is_intercepted(faked):
    """Postgres accepts `ROLLBACK TO sp1`, and keeps the target re-rollbackable."""
    pc, engine = faked
    pc.execute('savepoint sp1', None, 'object', 10)
    pc.execute('ROLLBACK TO sp1;', None, 'object', 10)
    nested = engine.connections[0].nested
    assert nested[0].rolled_back is True and len(nested) == 2


@pytest.mark.parametrize('sql', ['ROLLBACK WORK TO SAVEPOINT sp1', 'rollback transaction to sp1;'])
def test_rollback_work_or_transaction_to_a_savepoint_is_intercepted(faked, sql):
    """`ROLLBACK WORK TO` and `ROLLBACK TRANSACTION TO` roll back the managed savepoint and keep it, as ROLLBACK TO."""
    pc, engine = faked
    pc.execute('savepoint sp1', None, 'object', 10)
    pc.execute(sql, None, 'object', 10)
    nested = engine.connections[0].nested
    assert nested[0].rolled_back is True and len(nested) == 2


def test_a_quoted_savepoint_name_is_the_same_savepoint_as_the_bare_one(faked):
    """`SAVEPOINT sp1` and `ROLLBACK TO SAVEPOINT "sp1"` name one managed savepoint, as the database folds names."""
    # The bare name is folded to lower case; the quoted one matches it as written
    pc, engine = faked
    pc.execute('SAVEPOINT SP1', None, 'object', 10)
    pc.execute('ROLLBACK TO SAVEPOINT "sp1"', None, 'object', 10)
    pc.execute('release "sp1"', None, 'object', 10)
    nested = engine.connections[0].nested
    assert nested[0].rolled_back and nested[1].committed

    # A quoted name keeps its case, its spaces and its doubled quotes: "SP1" is not sp1
    with pytest.raises(ValueError, match='unknown savepoint: SP1'):
        pc.execute('rollback to savepoint "SP1"', None, 'object', 10)
    pc.execute('SAVEPOINT "Sp ""1"""', None, 'object', 10)
    pc.execute('RELEASE SAVEPOINT "Sp ""1"""', None, 'object', 10)
    assert engine.connections[0].nested[2].committed and pc._savepoints == []


def test_a_backtick_quoted_savepoint_name_is_sent_as_written(faked):
    """MySQL's backtick-quoted name is not a form the pipe maps: the statement falls through to raw execution."""
    pc, engine = faked
    with pytest.raises(AttributeError):
        pc.execute('SAVEPOINT `sp1`', None, 'object', 10)
    assert engine.connections[0].nested == []


def test_bare_rollback_is_not_treated_as_a_savepoint(faked):
    """`ROLLBACK` alone is not `ROLLBACK TO <name>`: it falls through to raw execution."""
    pc, engine = faked
    with pytest.raises(AttributeError):
        pc.execute('rollback', None, 'object', 10)
    assert engine.connections[0].nested == []


@pytest.mark.parametrize('commit', [True, False], ids=['commit', 'rollback'])
def test_a_commit_or_rollback_the_database_fails_discards_the_connection(faked, commit):
    """A failed COMMIT or ROLLBACK may leave the database's transaction open: the connection goes, and it with it.

    The database's own error is raised, and the pipe's next call connects anew.
    """
    # The root transaction's end fails, as a deferred constraint fails a COMMIT
    pc, engine = faked
    conn = engine.connections[0]

    def fail():
        """Fail the end of the transaction in the database's words."""
        raise RuntimeError('FOREIGN KEY constraint failed')

    setattr(conn.trans, 'commit' if commit else 'rollback', fail)

    # The failure is the database's; the connection is closed and the pipe holds none
    with pytest.raises(RuntimeError, match='FOREIGN KEY constraint failed'):
        pc.finish(commit=commit)
    assert conn.closed and not pc.is_open and not pc.in_transaction

    # The next begin opens a connection of its own
    pc.begin()
    assert len(engine.connections) == 2 and not engine.connections[1].closed
    pc.close()


def test_close_ends_the_connection_and_forgets_the_transaction(faked):
    """close() closes the connection (SQLAlchemy rolls back what is open) and the pipe holds nothing after."""
    pc, engine = faked
    pc.close()
    assert engine.connections[0].closed
    assert not pc.is_open and not pc.in_transaction
    # A second close is harmless: endInstance may race nothing, but it must never raise
    pc.close()


def test_a_close_that_fails_still_discards_the_connection(monkeypatch):
    """A close the driver refuses (a dead socket) is logged, and the DBAPI connection is invalidated, not kept."""
    engine = _FakeEngine()
    pc = PipeConnection(engine)
    pc.begin()
    conn = engine.connections[0]
    invalidated = []
    warnings = []

    def refuse():
        """Fail the way a dead socket fails a close."""
        raise RuntimeError('socket closed')

    # The close fails, the invalidate is recorded, the warning captured
    conn.close = refuse
    conn.invalidate = lambda: invalidated.append(True)
    monkeypatch.setattr(db_connection_module, 'warning', warnings.append)
    pc.close()

    assert invalidated == [True]
    assert 'discarding it' in warnings[0]
    assert not pc.is_open


# ---------------------------------------------------------------------------
# PipeConnection on a real SQLite file: what the database holds
# ---------------------------------------------------------------------------


@pytest.fixture
def engine(tmp_path):
    """A SQLite file with table t, behind an engine that pools nothing, as the nodes' do.

    Returns:
        The engine.
    """
    # check_same_thread off: a pipe's calls arrive on worker threads
    eng = create_engine(
        f'sqlite:///{tmp_path / "pipe.db"}', poolclass=NullPool, connect_args={'check_same_thread': False}
    )
    with eng.begin() as conn:
        conn.execute(text('CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT)'))
    return eng


def _committed(eng):
    """Return what another connection sees in t: committed rows only.

    Args:
        eng: The engine.

    Returns:
        The values of v, in id order.
    """
    with eng.connect() as conn:
        return [row[0] for row in conn.execute(text('SELECT v FROM t ORDER BY id'))]


def test_commit_refused_on_an_aborted_transaction(engine, monkeypatch):
    """PostgreSQL degrades COMMIT to ROLLBACK after a failed statement; the commit is refused and nothing is written.

    The refusal carries no code: statements were sent in the transaction, and the pipe does not read from their
    text whether one committed by itself. The pipe keeps its connection and can begin again.
    """
    pc = PipeConnection(engine)
    pc.begin()
    pc.execute('INSERT INTO t (v) VALUES ($1)', ['doomed'], 'object', 10)
    with pytest.raises(Exception):
        pc.execute('INSERT INTO nonexistent_table (v) VALUES ($1)', ['boom'], 'object', 10)

    # The driver reports the transaction aborted, as psycopg would
    monkeypatch.setattr(db_connection_module, '_transaction_aborted', lambda conn: True)
    with pytest.raises(TransactionAbortedError, match='aborted this transaction') as refused:
        pc.finish(commit=True)
    assert getattr(refused.value, 'code', None) is None
    monkeypatch.undo()

    # Nothing written, no transaction left, and the pipe begins again on the same connection
    assert _committed(engine) == []
    assert not pc.in_transaction and pc.is_open
    pc.begin()
    pc.finish(commit=False)
    pc.close()


def test_after_a_transaction_is_lost_with_its_connection_nothing_runs_until_it_is_acknowledged(engine):
    """A statement sent after the loss was reported is refused; it never runs on a new connection and saves alone."""
    pc = PipeConnection(engine)
    pc.begin()
    pc.execute('INSERT INTO t (v) VALUES ($1)', ['first'], 'object', 10)

    # The database goes away under the transaction, and the next statement is told so
    pc._conn.invalidate()
    with pytest.raises(RuntimeError, match='connection to the database was lost'):
        pc.execute('INSERT INTO t (v) VALUES ($1)', ['second'], 'object', 10)

    # The rest of the batch is refused: nothing of it is in the database
    refusals = []
    for value in ('third', 'fourth'):
        try:
            pc.execute('INSERT INTO t (v) VALUES ($1)', [value], 'object', 10)
        except TransactionAbortedError as refused:
            refusals.append(str(refused))
    assert _committed(engine) == []
    assert len(refusals) == 2 and refusals[0] == refusals[1] and 'rolled back' in refusals[0]
    assert not pc.in_transaction

    # A rollback acknowledges it, and the pipe works again
    pc.finish(commit=False)
    pc.execute('INSERT INTO t (v) VALUES ($1)', ['after'], 'object', 10)
    assert _committed(engine) == ['after']
    pc.close()


def test_a_commit_of_a_transaction_a_failure_ended_is_refused_once_and_a_begin_opens_a_new_one(engine):
    """The commit says the transaction was rolled back and acknowledges it; a begin acknowledges it too."""
    pc = PipeConnection(engine)
    pc.begin()
    pc._conn.invalidate()
    with pytest.raises(RuntimeError, match='connection to the database was lost'):
        pc.execute('SELECT 1', None, 'object', 10)

    # Nothing was written in it, so the refused commit says nothing was committed, with the code
    with pytest.raises(TransactionAbortedError, match='rolled back; no changes were committed') as refused:
        pc.finish(commit=True)
    assert getattr(refused.value, 'code', None) == 'TRANSACTION_NOT_COMMITTED'
    pc.execute('INSERT INTO t (v) VALUES ($1)', ['alone'], 'object', 10)
    assert _committed(engine) == ['alone']

    # A begin in the ended state opens a new transaction
    pc.begin()
    pc._conn.invalidate()
    with pytest.raises(RuntimeError, match='connection to the database was lost'):
        pc.execute('SELECT 1', None, 'object', 10)
    pc.begin()
    pc.execute('INSERT INTO t (v) VALUES ($1)', ['held'], 'object', 10)
    assert pc.in_transaction and _committed(engine) == ['alone']
    pc.finish(commit=True)
    assert _committed(engine) == ['alone', 'held']
    pc.close()


def test_a_transaction_the_database_ended_under_a_failed_statement_refuses_what_follows(faked):
    """PostgreSQL idle after a failed statement in a transaction: the database ended it, so nothing more joins it."""
    pc, engine = faked
    conn = engine.connections[0]
    # psycopg's own record of the session: 2 is in a transaction, 0 is idle
    info = SimpleNamespace(transaction_status=2)
    conn.dialect.name = 'postgresql'
    conn.connection = SimpleNamespace(dbapi_connection=SimpleNamespace(info=info))

    # A failed statement whose transaction is still open (3, aborted) leaves it for the caller to roll back
    with pytest.raises(LookupError):
        with pc.connection():
            info.transaction_status = 3
            raise LookupError('the statement failed')
    assert pc.in_transaction

    # A failed statement after which the session is idle: the transaction is over, and the pipe says so
    with pytest.raises(LookupError):
        with pc.connection():
            info.transaction_status = 0
            raise LookupError('the statement failed')
    with pytest.raises(TransactionAbortedError, match='rolled back'):
        with pc.connection():
            pass
    assert not pc.in_transaction and conn.trans.rolled_back
    pc.finish(commit=False)
    with pc.connection():
        pass


class _DriverError(Exception):
    """A driver's own exception, as SQLAlchemy keeps it on ``.orig``: its arguments are the driver's."""


# The text pyodbc gives SQL Server's deadlock victim: the SQLSTATE, then the server's sentence ending in its number
_ODBC_DEADLOCK = (
    '[40001] [Microsoft][ODBC Driver 18 for SQL Server][SQL Server]Transaction (Process ID 52) was deadlocked on '
    'lock resources with another process and has been chosen as the deadlock victim. Rerun the transaction. '
    '(1205) (SQLExecDirectW)'
)


@pytest.mark.parametrize(
    'dialect, args, ends',
    [
        pytest.param('mysql', (1213, 'Deadlock found when trying to get lock'), True, id='mysql-deadlock'),
        pytest.param('mariadb', (1213, 'Deadlock found when trying to get lock'), True, id='mariadb-deadlock'),
        pytest.param('mssql', (1205, b'Transaction was deadlocked'), True, id='mssql-pymssql-deadlock'),
        pytest.param('mssql', ('40001', _ODBC_DEADLOCK), True, id='mssql-pyodbc-deadlock'),
        # MySQL's lock wait timeout rolls back only the statement (innodb_rollback_on_timeout is off by default)
        pytest.param('mysql', (1205, 'Lock wait timeout exceeded'), False, id='mysql-lock-wait-timeout'),
        pytest.param('mysql', (1062, "Duplicate entry '1' for key 'PRIMARY'"), False, id='mysql-duplicate'),
        pytest.param('mssql', (2627, b'Violation of PRIMARY KEY constraint'), False, id='mssql-duplicate'),
        pytest.param('postgresql', (1213, 'not a MySQL error'), False, id='postgresql-same-number'),
    ],
)
def test_a_deadlock_that_rolled_the_whole_transaction_back_ends_the_pipes(faked, dialect, args, ends):
    """MySQL's and MariaDB's deadlock (1213) and SQL Server's deadlock victim (1205) roll the whole transaction back.

    Their drivers keep no transaction state the pipe can read, so the error's own number says it. Left open, the
    pipe's transaction would be a fresh implicit one by then, and the caller's commit would save only what followed.
    """
    from sqlalchemy.exc import OperationalError

    pc, engine = faked
    conn = engine.connections[0]
    conn.dialect.name = dialect
    failure = OperationalError('UPDATE t SET v = 1', None, _DriverError(*args))
    with pytest.raises(OperationalError):
        with pc.connection():
            raise failure
    assert pc.in_transaction is not ends and pc.ended_by_failure is ends
    assert conn.trans.rolled_back is ends


def test_the_drivers_transaction_record_is_none_when_the_driver_cannot_be_read():
    """sqlite3 raises on a closed connection's ``in_transaction``: the probe answers None instead of raising.

    The probe runs while a failed statement's error is being raised, where its own error would replace that one.
    """
    import sqlite3

    raw = sqlite3.connect(':memory:')
    raw.close()
    conn = SimpleNamespace(
        invalidated=False,
        closed=False,
        dialect=SimpleNamespace(name='sqlite'),
        connection=SimpleNamespace(dbapi_connection=raw),
    )
    try:
        answer = db_connection_module._database_in_transaction(conn)
    except Exception as e:
        answer = e
    assert answer is None


def test_a_statement_whose_connection_closed_under_it_keeps_its_own_error(faked):
    """The statement's error reaches the caller, not the probe's of a driver connection that closed meanwhile."""
    import sqlite3

    pc, engine = faked
    conn = engine.connections[0]
    conn.dialect.name = 'sqlite'
    # A driver connection with a transaction open as the block starts, closed by the time the block fails
    raw = sqlite3.connect(':memory:', isolation_level=None)
    raw.execute('BEGIN')
    conn.connection = SimpleNamespace(dbapi_connection=raw)
    with pytest.raises(LookupError, match='the statement failed'):
        with pc.connection():
            raw.close()
            raise LookupError('the statement failed')


def test_failed_statement_leaves_the_transaction_committable_on_non_aborting_dialects(engine):
    """MySQL and SQLite keep a transaction usable after a failed statement: commit persists the work before it."""
    pc = PipeConnection(engine)
    pc.begin()
    pc.execute('INSERT INTO t (v) VALUES ($1)', ['before-error'], 'object', 10)
    with pytest.raises(Exception):
        pc.execute('INSERT INTO nonexistent_table (v) VALUES ($1)', ['boom'], 'object', 10)

    # The transaction survived the failure and commits what preceded it
    assert pc.in_transaction
    pc.finish(commit=True)
    assert _committed(engine) == ['before-error']
    pc.close()


def test_client_can_recover_a_failed_statement_with_rollback_to_savepoint(engine):
    """The documented recovery: roll back to a savepoint, then carry on and commit."""
    pc = PipeConnection(engine)
    pc.begin()
    pc.execute('INSERT INTO t (v) VALUES ($1)', ['keep'], 'object', 10)
    pc.execute('savepoint sp1', None, 'object', 10)
    with pytest.raises(Exception):
        pc.execute('INSERT INTO nonexistent_table (v) VALUES ($1)', ['boom'], 'object', 10)

    # Back to the savepoint, more work, then the commit
    pc.execute('rollback to savepoint sp1', None, 'object', 10)
    pc.execute('INSERT INTO t (v) VALUES ($1)', ['after-recovery'], 'object', 10)
    pc.finish(commit=True)
    assert _committed(engine) == ['keep', 'after-recovery']
    pc.close()


def test_a_savepoint_the_database_ended_does_not_fail_the_commit_of_later_work(engine):
    """The database ends a savepoint the pipe still lists; the commit keeps the work sent after it.

    A COMMIT sent as SQL stands in for MySQL's implicit commit (DDL after a SAVEPOINT): the database's transaction
    and its savepoints end, and the next statement runs in a new one. The pipe's commit sends one COMMIT, never a
    RELEASE of the savepoint the database no longer has, so the later row is committed and the connection stays.
    """
    # A write, a savepoint, the database's transaction ended behind the pipe, then more work
    pc = PipeConnection(engine)
    pc.begin()
    pc.execute('INSERT INTO t (v) VALUES ($1)', ['before'], 'object', 10)
    pc.execute('savepoint sp1', None, 'object', 10)
    pc.execute('COMMIT', None, 'object', 10)
    pc.execute('INSERT INTO t (v) VALUES ($1)', ['after'], 'object', 10)

    # The commit succeeds, both rows are in, and the pipe keeps its connection
    pc.finish(commit=True)
    assert _committed(engine) == ['before', 'after']
    assert pc.is_open and not pc.in_transaction
    pc.close()


def test_repeated_rollbacks_to_one_savepoint_leave_no_savepoint_behind(engine):
    """Each ROLLBACK TO releases the savepoint it left in place before taking the target again.

    Rolling back to one name twice and then releasing it releases every savepoint the pipe took, so a retry loop
    holds one savepoint in the database, never one per attempt.
    """
    # Every statement sent, from a write and a savepoint rolled back to twice, then released
    sent = []
    event.listen(engine, 'before_cursor_execute', lambda conn, cursor, statement, *rest: sent.append(statement))
    pc = PipeConnection(engine)
    pc.begin()
    pc.execute('INSERT INTO t (v) VALUES ($1)', ['keep'], 'object', 10)
    pc.execute('savepoint retry', None, 'object', 10)
    pc.execute('rollback to savepoint retry', None, 'object', 10)
    pc.execute('rollback to savepoint retry', None, 'object', 10)
    pc.execute('release savepoint retry', None, 'object', 10)

    # One savepoint per take, each released in turn, and the transaction commits as usual
    taken = [statement.split()[-1] for statement in sent if statement.startswith('SAVEPOINT')]
    released = [statement.split()[-1] for statement in sent if statement.startswith('RELEASE')]
    assert len(taken) == 3 and released == taken
    pc.finish(commit=True)
    assert _committed(engine) == ['keep']
    pc.close()


@pytest.mark.parametrize('end', ['release savepoint b', 'rollback to savepoint b'])
def test_a_savepoint_sql_sent_as_written_discarded_fails_once_and_leaves_the_pipe_usable(engine, end):
    """A savepoint the pipe holds, discarded by SQL it sent as written, fails when named and is then forgotten.

    A savepoint statement carrying a comment is not one the pipe recognises, so it reaches the database as
    written: here a ROLLBACK TO a savepoint taken the same way discards the pipe's own, taken after it. Naming that
    one fails in the database's words, as it would on the database itself; a repeat is refused as unknown rather
    than answering for a savepoint that is gone, and the pipe's next statement and its commit run as usual.
    """
    # A write, a savepoint the pipe does not manage, one it does, and a rollback to the first sent as written
    pc = PipeConnection(engine)
    pc.begin()
    pc.execute('INSERT INTO t (v) VALUES ($1)', ['keep'], 'object', 10)
    pc.execute('SAVEPOINT /* as written */ a', None, 'object', 10)
    pc.execute('savepoint b', None, 'object', 10)
    pc.execute('INSERT INTO t (v) VALUES ($1)', ['undone'], 'object', 10)
    pc.execute('ROLLBACK /* as written */ TO a', None, 'object', 10)

    # The discarded savepoint fails in the database's words, then is unknown to the pipe
    with pytest.raises(Exception, match='no such savepoint'):
        pc.execute(end, None, 'object', 10)
    with pytest.raises(ValueError, match='unknown savepoint: b'):
        pc.execute(end, None, 'object', 10)

    # Nothing is left refusing the pipe's statements: a write runs, and the commit keeps what the transaction holds
    pc.execute('INSERT INTO t (v) VALUES ($1)', ['after'], 'object', 10)
    pc.finish(commit=True)
    assert _committed(engine) == ['keep', 'after']
    pc.close()


def test_a_unit_outside_a_transaction_commits_and_a_failing_one_rolls_back(engine):
    """Outside a transaction each statement is a unit: committed when it succeeds, rolled back when it overflows."""
    pc = PipeConnection(engine)
    pc.execute("INSERT INTO t (v) VALUES ('kept')", None, 'object', 10)
    assert _committed(engine) == ['kept']

    # An INSERT ... RETURNING whose one row overflows a cap of 0 fails and leaves nothing behind
    with pytest.raises(RuntimeError, match='max_execute_rows=0'):
        pc.execute("INSERT INTO t (v) VALUES ('dropped') RETURNING v", None, 'object', 0)
    assert _committed(engine) == ['kept']
    pc.close()


def test_begin_twice_on_one_pipe_is_refused(engine):
    """One transaction per pipe at a time; a nested one is a savepoint."""
    pc = PipeConnection(engine)
    pc.begin()
    with pytest.raises(ValueError, match='already open on this pipe'):
        pc.begin()
    pc.close()
