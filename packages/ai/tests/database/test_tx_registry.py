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

import re
import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock
from sqlalchemy import create_engine, text
from sqlalchemy.pool import StaticPool
import pytest
from ai.common.database import tx_registry as tx_registry_mod
from ai.common.database.tx_registry import (
    TransactionAbortedError,
    TransactionRegistry,
    _transaction_aborted,
    shape_execute_result,
    to_driver_sql,
)


def _engine_shared():
    e = create_engine(
        'sqlite://',
        connect_args={'check_same_thread': False},
        poolclass=StaticPool,
    )
    with e.begin() as c:
        c.execute(text('CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT)'))
    return e


def test_commit_persists_rows():
    reg = TransactionRegistry(_engine_shared(), max_rows=1000)
    sid = reg.begin()
    reg.execute(sid, 'INSERT INTO t (v) VALUES ($1)', ['hello'])
    reg.commit(sid)
    # new session sees the committed row
    sid2 = reg.begin()
    out = reg.execute(sid2, 'SELECT v FROM t')
    reg.commit(sid2)
    assert out['rows'] == [{'v': 'hello'}]


def test_rollback_discards_rows():
    reg = TransactionRegistry(_engine_shared(), max_rows=1000)
    sid = reg.begin()
    reg.execute(sid, 'INSERT INTO t (v) VALUES ($1)', ['x'])
    reg.rollback(sid)
    sid2 = reg.begin()
    out = reg.execute(sid2, 'SELECT count(*) AS n FROM t')
    reg.commit(sid2)
    assert out['rows'][0]['n'] == 0


def test_unknown_session_raises():
    reg = TransactionRegistry(_engine_shared(), max_rows=1000)
    with pytest.raises(KeyError):
        reg.execute('nope', 'SELECT 1')


def test_max_sessions_enforced():
    reg = TransactionRegistry(_engine_shared(), max_sessions=1, max_rows=1000)
    reg.begin()
    with pytest.raises(RuntimeError):
        reg.begin()


def test_reap_idle_rolls_back():
    t = {'now': 0.0}
    reg = TransactionRegistry(
        _engine_shared(),
        idle_timeout=10,
        max_rows=1000,
        clock=lambda: t['now'],
    )
    sid = reg.begin()
    reg.execute(sid, 'INSERT INTO t (v) VALUES ($1)', ['y'])
    t['now'] = 100.0
    assert reg.reap_idle() == 1
    with pytest.raises(KeyError):
        reg.execute(sid, 'SELECT 1')


def test_reaper_skips_in_flight_session():
    """The idle reaper must not drop a session whose per-session lock is held."""
    t = {'now': 0.0}
    reg = TransactionRegistry(
        _engine_shared(),
        idle_timeout=10,
        max_rows=1000,
        clock=lambda: t['now'],
    )
    sid = reg.begin()
    held = reg._sessions[sid]
    t['now'] = 100.0  # session is now past the idle timeout
    # Simulate an in-flight execute by holding the session lock.
    held.lock.acquire()
    try:
        assert reg.reap_idle() == 0  # skipped, not blocked on
        assert sid in reg._sessions
    finally:
        held.lock.release()
    # Once free, the same idle session is reaped.
    assert reg.reap_idle() == 1
    assert sid not in reg._sessions


def test_failed_statement_still_refreshes_last_used():
    """A failed statement leaves the session in a recoverable state (the caller
    can roll back or retry), so it must not age toward the idle reaper the same
    way a session with no activity at all does.
    """
    t = {'now': 0.0}
    reg = TransactionRegistry(
        _engine_shared(),
        idle_timeout=10,
        max_rows=1000,
        clock=lambda: t['now'],
    )
    sid = reg.begin()
    t['now'] = 5.0
    with pytest.raises(Exception):
        reg.execute(sid, 'SELECT * FROM nonexistent_table')
    assert reg._sessions[sid].last_used == 5.0
    t['now'] = 12.0  # 7s since the failed statement — still under idle_timeout=10
    assert reg.reap_idle() == 0
    assert sid in reg._sessions
    reg.rollback(sid)


class _ModeConn:
    """A connection stand-in that reports its dialect, the driver's paramstyle and the server's quoting modes."""

    def __init__(self, dialect, paramstyle='pyformat', scs='on', server_status=0, version=(8, 4, 7), mariadb=False):
        """Report these.

        Args:
            dialect: The SQLAlchemy dialect name.
            paramstyle: The driver's paramstyle.
            scs: PostgreSQL's ``standard_conforming_strings`` as psycopg2 reports it, or None when the driver
                cannot say.
            server_status: pymysql's ``server_status`` flags, or None when the driver cannot say.
            version: The server version the dialect reports.
            mariadb: Whether the server is MariaDB.
        """
        self.dialect = SimpleNamespace(
            name=dialect, paramstyle=paramstyle, server_version_info=version, is_mariadb=mariadb
        )
        info = SimpleNamespace(parameter_status={'standard_conforming_strings': scs}.get) if scs else None
        self.connection = SimpleNamespace(dbapi_connection=SimpleNamespace(info=info, server_status=server_status))


_PG = _ModeConn('postgresql')
_PG_BACKSLASH = _ModeConn('postgresql', scs='off')
_PG_UNKNOWN = _ModeConn('postgresql', scs=None)
_MY = _ModeConn('mysql')
_MY_NO_BACKSLASH = _ModeConn('mysql', server_status=512)
_MARIADB = _ModeConn('mariadb', version=(11, 4, 5), mariadb=True)
_CH = _ModeConn('clickhouse')
E = chr(0xE9)
NBSP = chr(0xA0)
EMOJI = chr(0x1F600)


@pytest.mark.parametrize(
    ('conn', 'sql', 'expected'),
    [
        # The three examples of issue #3099
        (_PG, 'SELECT col$1 FROM t WHERE id = $1', 'SELECT col$1 FROM t WHERE id = %(b1)s'),
        (_PG, f'SELECT ${E}$ costs $1 ${E}$, $1', f'SELECT ${E}$ costs $1 ${E}$, %(b1)s'),
        (_PG, 'SELECT a$$x$, $1', 'SELECT a$$x$, %(b1)s'),
        # PostgreSQL (scan.l): names, numbers, casts, strings, comments
        (_PG, f'SELECT x$1, {E}$1, _$1, $1', f'SELECT x$1, {E}$1, _$1, %(b1)s'),
        (_PG, 'SELECT 1$1, 1a$1', 'SELECT 1%(b1)s, 1a$1'),
        (_PG, 'SELECT $1x, $1_0', 'SELECT %(b1)sx, %(b1)s_0'),
        (_PG, 'SELECT $1::int', 'SELECT %(b1)s::int'),
        (_PG, "SELECT ':b1', 'a :x', $1", "SELECT ':b1', 'a :x', %(b1)s"),
        (_PG, 'SELECT $1 -- $1\r$1', 'SELECT %(b1)s -- $1\r%(b1)s'),
        (_PG, 'SELECT $1 /* $1 /* $1 */ $1 */ $1', 'SELECT %(b1)s /* $1 /* $1 */ $1 */ %(b1)s'),
        (_PG, "SELECT 'x\\' , $1", "SELECT 'x\\' , %(b1)s"),
        (_PG_BACKSLASH, "SELECT 'x\\' , $1", "SELECT 'x\\' , $1"),
        (_PG, "SELECT E'x\\' , $1'", "SELECT E'x\\' , $1'"),
        (_PG, "SELECT time'x\\' , $1", "SELECT time'x\\' , %(b1)s"),
        (_PG, 'SELECT "a""$1", $1', 'SELECT "a""$1", %(b1)s'),
        (_PG, "SELECT U&\"$1\", U&'$1', B'01', X'1F', $1", "SELECT U&\"$1\", U&'$1', B'01', X'1F', %(b1)s"),
        (_PG, "SELECT 'abc $1", "SELECT 'abc $1"),
        (_PG, f'SELECT{NBSP}$1', f'SELECT{NBSP}$1'),
        (_PG, "SELECT '100%', $01", "SELECT '100%%', %(b1)s"),
        # MySQL: $1 is a name; only a name that is exactly $ and digits is a placeholder
        (_MY, 'SELECT col$1, $1x, 1$1, $1 FROM t', 'SELECT col$1, $1x, 1$1, %(b1)s FROM t'),
        (_MY, "SELECT 'a\\' , $1', $1", "SELECT 'a\\' , $1', %(b1)s"),
        (_MY_NO_BACKSLASH, "SELECT 'a\\' , $1', $1", "SELECT 'a\\' , %(b1)s', $1"),
        (_MY, 'SELECT `$1`, "$1", $1', 'SELECT `$1`, "$1", %(b1)s'),
        (_MY, 'SELECT $1 # $1\n, $1 -- $1\n, 1--$1', 'SELECT %(b1)s # $1\n, %(b1)s -- $1\n, 1--%(b1)s'),
        (_MY, 'SELECT /*! $1 */ 1, /* $1 */ $1', 'SELECT /*! %(b1)s */ 1, /* $1 */ %(b1)s'),
        (_MY, 'SELECT ‘$1’, $1', 'SELECT ‘$1’, %(b1)s'),
        # A variable's name is part of it, dots included
        (_MY, 'SELECT @$1, @a.$1, @@b.$1, $1', 'SELECT @$1, @a.$1, @@b.$1, %(b1)s'),
        (_MY, f'SELECT {EMOJI}$1, @{EMOJI}.$1, $1', f'SELECT {EMOJI}$1, @{EMOJI}.$1, %(b1)s'),
        # After -- only an ASCII space or control character starts a comment
        (_MY, f"SELECT 1 --{NBSP}' $1 '", f"SELECT 1 --{NBSP}' $1 '"),
        (_MY, 'SELECT 1 --\x7f$1\n, $1', 'SELECT 1 --\x7f$1\n, %(b1)s'),
        # A versioned /*! body runs only on a server at least that new; /*M! only on MariaDB
        (_MY, 'SELECT /*!50000 $1 */ 1, /*!90000 $1 */ $1', 'SELECT /*!50000 %(b1)s */ 1, /*!90000 $1 */ %(b1)s'),
        (_MY, 'SELECT /*M!100100 $1 */ $1', 'SELECT /*M!100100 $1 */ %(b1)s'),
        (_MARIADB, 'SELECT /*M!100100 $1 */ $1', 'SELECT /*M!100100 %(b1)s */ %(b1)s'),
        # MariaDB skips /*! bodies for MySQL 5.7 to 9.x, not /*M! ones; MySQL 8.4 runs those up to its own version
        (_MARIADB, 'SELECT /*!80000 $1 */ $1', 'SELECT /*!80000 $1 */ %(b1)s'),
        (_MARIADB, 'SELECT /*!50699 $1 */ /*M!80000 $1 */ 1', 'SELECT /*!50699 %(b1)s */ /*M!80000 %(b1)s */ 1'),
        (_MY, 'SELECT /*!80407 $1 */ /*!080407 $1 */ 1', 'SELECT /*!80407 %(b1)s */ /*!080407 %(b1)s */ 1'),
        (_MY, 'SELECT /*!80408 $1 */ $1', 'SELECT /*!80408 $1 */ %(b1)s'),
        # A skipped versioned comment holds a comment one level deep, a plain one holds none, and the first */ ends
        # every body that runs
        (_MY, 'SELECT 1 /*!90000 a /* b */ $1 */, $1', 'SELECT 1 /*!90000 a /* b */ $1 */, %(b1)s'),
        (_MY, 'SELECT 1 /* a /* b */, $1', 'SELECT 1 /* a /* b */, %(b1)s'),
        (_MY, 'SELECT 1 /*! , 2 /*! , $1 */ , $1', 'SELECT 1 /*! , 2 /*! , %(b1)s */ , %(b1)s'),
        (_MY, "SELECT 1 /*! /*! , ' */ , $1 , ' */", "SELECT 1 /*! /*! , ' */ , $1 , ' */"),
        # ClickHouse (Lexer.cpp): bare words, heredocs, curly quotes, its comments, its whitespace
        (_CH, 'SELECT col$1, $1x, $1$2, 1$1, $1', 'SELECT col$1, $1x, $1$2, 1%(b1)s, %(b1)s'),
        (_CH, 'SELECT ‘$1’, “$1”, $1', 'SELECT ‘$1’, “$1”, %(b1)s'),
        (_CH, 'SELECT $1$ x $1$, $1', 'SELECT $1$ x $1$, %(b1)s'),
        (_CH, "SELECT 'a\\' , $1', $1", "SELECT 'a\\' , $1', %(b1)s"),
        (_CH, 'SELECT $1 // $1\n, $1 # $1\n, $1', 'SELECT %(b1)s // $1\n, %(b1)s # $1\n, %(b1)s'),
        (_CH, f'SELECT{NBSP}$1', f'SELECT{NBSP}%(b1)s'),
        # A word right after a number holds no $ (5col$1 is 5col and $1); $$1 is a $ and $1
        (_CH, 'SELECT 5col$1, 1_$1, $$1', 'SELECT 5col%(b1)s, 1_%(b1)s, $%(b1)s'),
        # .5 after an operator is a number and _col$1 a name; after a name, x.5 reads an element and $1 follows
        (_CH, 'SELECT +.5_col$1, x.5$1', 'SELECT +.5_col$1, x.5%(b1)s'),
    ],
)
def test_only_the_placeholders_the_database_reads_are_bound(conn, sql, expected):
    """Each database's own lexer decides where a ``$n`` is a placeholder; one in a string, name or comment is text.

    Args:
        conn: The connection stand-in: dialect and server modes.
        sql: The statement.
        expected: The statement as the driver gets it, ``%`` doubled, without the separators around a marker.
    """
    statement, binds = to_driver_sql(conn, sql, [5])

    assert re.sub(r'(?:/\*\*/| )?(%\(b1\)s)(?:/\*\*/| )', r'\1', statement) == expected
    assert binds == ({'b1': 5} if '%(b1)s' in expected else {})


@pytest.mark.parametrize(
    ('conn', 'sql', 'expected'),
    [
        (_PG, 'SELECT -$1', 'SELECT -/**/%(b1)s/**/'),
        (_PG, "SELECT E'a'\n$1", "SELECT E'a'\n/**/%(b1)s/**/"),
        (_PG, "SELECT $1\n'a'", "SELECT /**/%(b1)s/**/\n'a'"),
        (_MY, 'SELECT -$1', 'SELECT - %(b1)s '),
        (_MY, "SELECT 'a'$1", "SELECT 'a' %(b1)s "),
        (_MY, 'SELECT 5--$1, 5---$1', 'SELECT 5--%(b1)s , 5---%(b1)s '),
        (_CH, 'SELECT -$1', 'SELECT - %(b1)s '),
        (_CH, 'SELECT 1 #$1', 'SELECT 1 #%(b1)s '),
    ],
)
def test_a_value_is_kept_apart_from_the_text_beside_it(conn, sql, expected):
    """No value joins a token beside it, and the separator itself starts no comment.

    Args:
        conn: The connection stand-in.
        sql: The statement.
        expected: The statement as the driver gets it.
    """
    assert to_driver_sql(conn, sql, [5]) == (expected, {'b1': 5})


def test_to_driver_sql_maps_placeholders_by_number():
    """``$1`` .. ``$11`` each get their own value; ``$10`` and ``$11`` are not read as ``$1``."""
    cols = ', '.join(f'c{i}' for i in range(1, 12))
    vals = ', '.join(f'${i}' for i in range(1, 12))
    statement, binds = to_driver_sql(_PG, f'INSERT INTO t ({cols}) VALUES ({vals}, $1)', list(range(1, 12)))

    assert binds == {f'b{i}': i for i in range(1, 12)}
    assert statement.endswith(', '.join(f'/**/%(b{i})s/**/' for i in range(1, 12)) + ', /**/%(b1)s/**/)')


@pytest.mark.parametrize(
    ('paramstyle', 'expected', 'values'),
    [
        ('qmark', "SELECT '100%',  ? ,  ? ,  ? ", (2, 1, 2)),
        ('format', "SELECT '100%%',  %s ,  %s ,  %s ", (2, 1, 2)),
    ],
)
def test_positional_paramstyles_get_the_values_in_order(paramstyle, expected, values):
    """A positional driver gets one value per marker, in the order the markers stand.

    Args:
        paramstyle: The driver's paramstyle.
        expected: The statement as the driver gets it.
        values: The values it gets.
    """
    conn = _ModeConn('sqlite', paramstyle=paramstyle)

    assert to_driver_sql(conn, "SELECT '100%', $2, $1, $2", [1, 2]) == (expected, values)


def test_without_values_the_text_runs_as_it_is():
    """No values: nothing is bound, ``$1`` included; only ``%`` is doubled for the driver's own ``%`` pass."""
    assert to_driver_sql(_PG, "SELECT '100%', $1", None) == ("SELECT '100%%', $1", {})
    assert to_driver_sql(_ModeConn('sqlite', paramstyle='qmark'), "SELECT '100%'", []) == ("SELECT '100%'", ())


@pytest.mark.parametrize(('sql', 'missing'), [('SELECT $0', '$0'), ('SELECT $1, $3', '$3')])
def test_a_placeholder_without_a_value_raises(sql, missing):
    """``$0`` and a number past the values are refused, naming the placeholder.

    Args:
        sql: The statement.
        missing: The placeholder the message names.
    """
    with pytest.raises(ValueError, match=re.escape(missing)):
        to_driver_sql(_PG, sql, [1, 2])


@pytest.mark.parametrize(
    ('conn', 'sql', 'mode'),
    [
        (_MY, 'SELECT "a\\" , $1", $1', 'ANSI_QUOTES'),
        (_ModeConn('mysql', server_status=None), "SELECT 'a\\' , $1', $1", 'NO_BACKSLASH_ESCAPES'),
        (_PG_UNKNOWN, "SELECT 'x\\' , $1", 'standard_conforming_strings'),
    ],
)
def test_a_reading_that_depends_on_an_unknown_mode_is_refused(conn, sql, mode):
    """Where the node cannot read a mode and the placeholders move with it, it binds nothing and names the mode.

    Args:
        conn: The connection stand-in.
        sql: The statement.
        mode: The mode the message names.
    """
    with pytest.raises(ValueError, match=mode):
        to_driver_sql(conn, sql, [1])


def test_a_reading_that_does_not_depend_on_the_mode_binds():
    """``ANSI_QUOTES`` is never known, but most statements read the same either way and bind as usual."""
    assert to_driver_sql(_MY, 'SELECT "x $1", $1', [7]) == ('SELECT "x $1",  %(b1)s ', {'b1': 7})


def test_an_unknown_paramstyle_is_refused():
    """Only the three paramstyles of the shipped drivers and sqlite3 are spelled out."""
    with pytest.raises(ValueError, match='named'):
        to_driver_sql(_ModeConn('postgresql', paramstyle='named'), 'SELECT $1', [1])


def test_begin_conn_leak_on_begin_failure():
    """If conn.begin() raises, conn.close() must be called and nothing stored."""
    boom = RuntimeError('begin failed')

    fake_conn = MagicMock()
    fake_conn.begin.side_effect = boom

    fake_engine = MagicMock()
    fake_engine.connect.return_value = fake_conn

    reg = TransactionRegistry(fake_engine, max_rows=1000)

    with pytest.raises(RuntimeError, match='begin failed'):
        reg.begin()

    # connection must have been returned to the pool
    fake_conn.close.assert_called_once()
    # registry must be empty — no leak
    assert reg._sessions == {}


def test_global_creates_and_closes_registry():
    """endGlobal() calls tx_registry.close_all() before engine.dispose()."""
    from unittest.mock import MagicMock
    from ai.common.database.db_global_base import DatabaseGlobalBase

    # Minimal concrete subclass — only the two abstract methods are implemented.
    class _ConcreteDB(DatabaseGlobalBase):
        def _connection_params(self, config):
            return {}

        def _build_connection_url(self, params):
            return ''

    instance = _ConcreteDB.__new__(_ConcreteDB)

    call_order = []

    mock_registry = MagicMock()
    mock_registry.close_all.side_effect = lambda: call_order.append('close_all')

    mock_engine = MagicMock()
    mock_engine.dispose.side_effect = lambda: call_order.append('dispose')

    instance.tx_registry = mock_registry
    instance.engine = mock_engine

    instance.endGlobal()

    mock_registry.close_all.assert_called_once()
    mock_engine.dispose.assert_called_once()
    assert call_order == ['close_all', 'dispose'], f'Expected close_all before dispose, got: {call_order}'


def _engine_with_rows():
    e = _engine_shared()
    with e.begin() as c:
        c.execute(text("INSERT INTO t (id, v) VALUES (1, 'x'), (2, 'y')"))
    return e


def test_shape_execute_result_array_mode():
    engine = _engine_with_rows()
    with engine.connect() as conn:
        result = conn.execute(text('SELECT id, v FROM t ORDER BY id'))
        shaped = shape_execute_result(result, 10, row_mode='array')
    assert shaped == {'rows': [[1, 'x'], [2, 'y']], 'affected_rows': 0}


def test_shape_execute_result_default_stays_object():
    engine = _engine_with_rows()
    with engine.connect() as conn:
        result = conn.execute(text('SELECT id, v FROM t ORDER BY id'))
        shaped = shape_execute_result(result, 10)
    assert shaped == {'rows': [{'id': 1, 'v': 'x'}, {'id': 2, 'v': 'y'}], 'affected_rows': 0}


def test_registry_execute_array_mode():
    reg = TransactionRegistry(_engine_with_rows(), max_rows=100)
    sid = reg.begin()
    try:
        shaped = reg.execute(sid, 'SELECT id, v FROM t ORDER BY id', row_mode='array')
        assert shaped['rows'] == [[1, 'x'], [2, 'y']]
    finally:
        reg.rollback(sid)


class _FakeNestedTx:
    """Recording stand-in for a SQLAlchemy NestedTransaction (SAVEPOINT)."""

    def __init__(self):
        self.committed = False
        self.rolled_back = False
        self.is_active = True

    def commit(self):
        self.committed = True
        self.is_active = False

    def rollback(self):
        self.rolled_back = True
        self.is_active = False


class _FakeTrans:
    """Recording stand-in for the root SQLAlchemy transaction."""

    def __init__(self):
        self.committed = False
        self.rolled_back = False

    def commit(self):
        self.committed = True

    def rollback(self):
        self.rolled_back = True


class _FakeConn:
    """Recording stand-in for a SQLAlchemy Connection, tracking begin_nested()."""

    def __init__(self):
        self.begin_nested_calls = 0
        self.nested = []
        self.closed = False

    def begin(self):
        return _FakeTrans()

    def begin_nested(self):
        self.begin_nested_calls += 1
        nested = _FakeNestedTx()
        self.nested.append(nested)
        return nested

    def close(self):
        self.closed = True


class _FakeEngine:
    """Recording stand-in for a SQLAlchemy Engine; exposes the last connection."""

    def __init__(self):
        self.last_conn = None

    def connect(self):
        self.last_conn = _FakeConn()
        return self.last_conn


@pytest.fixture
def registry_and_engine():
    eng = _FakeEngine()
    reg = TransactionRegistry(eng, max_rows=1000)
    return reg, eng


def test_savepoint_statement_is_intercepted(registry_and_engine):
    reg, eng = registry_and_engine
    sid = reg.begin()
    out = reg.execute(sid, 'savepoint sp1')
    assert out == {'rows': [], 'affected_rows': 0}
    assert eng.last_conn.begin_nested_calls == 1  # not executed as raw SQL


def test_release_savepoint_commits_nested(registry_and_engine):
    reg, eng = registry_and_engine
    sid = reg.begin()
    reg.execute(sid, 'savepoint sp1')
    reg.execute(sid, 'release savepoint sp1')
    assert eng.last_conn.nested[0].committed


def test_rollback_to_savepoint_rolls_back_nested(registry_and_engine):
    reg, eng = registry_and_engine
    sid = reg.begin()
    reg.execute(sid, 'savepoint sp1')
    reg.execute(sid, 'ROLLBACK TO SAVEPOINT sp1;')
    assert eng.last_conn.nested[0].rolled_back


def test_rollback_to_unknown_savepoint_raises(registry_and_engine):
    reg, _ = registry_and_engine
    sid = reg.begin()
    with pytest.raises(ValueError, match='unknown savepoint'):
        reg.execute(sid, 'rollback to savepoint nope')


def test_nested_savepoints_unwind_lifo(registry_and_engine):
    reg, eng = registry_and_engine
    sid = reg.begin()
    reg.execute(sid, 'savepoint sp1')
    reg.execute(sid, 'savepoint sp2')
    reg.execute(sid, 'rollback to savepoint sp1')
    assert eng.last_conn.nested[1].rolled_back and eng.last_conn.nested[0].rolled_back


def test_session_rollback_resolves_open_savepoints(registry_and_engine):
    reg, eng = registry_and_engine
    sid = reg.begin()
    reg.execute(sid, 'savepoint sp1')
    reg.rollback(sid)  # must not raise; nested resolved before root rollback
    assert eng.last_conn.closed
    assert eng.last_conn.nested[0].rolled_back


def test_rollback_to_savepoint_keeps_target_rerollbackable(registry_and_engine):
    # Postgres keeps the target savepoint after ROLLBACK TO: a repeated
    # rollback-to must succeed against a freshly re-minted nested transaction.
    reg, eng = registry_and_engine
    sid = reg.begin()
    reg.execute(sid, 'savepoint sp1')
    reg.execute(sid, 'rollback to savepoint sp1')
    reg.execute(sid, 'rollback to savepoint sp1')
    assert eng.last_conn.begin_nested_calls == 3  # original + one re-mint per rollback
    assert eng.last_conn.nested[0].rolled_back and eng.last_conn.nested[1].rolled_back


def test_rollback_to_then_release_succeeds(registry_and_engine):
    reg, eng = registry_and_engine
    sid = reg.begin()
    reg.execute(sid, 'savepoint sp1')
    reg.execute(sid, 'rollback to savepoint sp1')
    reg.execute(sid, 'release savepoint sp1')
    assert eng.last_conn.nested[0].rolled_back
    assert eng.last_conn.nested[1].committed  # the re-minted target releases cleanly


def test_rollback_to_destroys_descendants_but_keeps_target(registry_and_engine):
    reg, eng = registry_and_engine
    sid = reg.begin()
    reg.execute(sid, 'savepoint sp1')
    reg.execute(sid, 'savepoint sp2')
    reg.execute(sid, 'rollback to savepoint sp1')
    with pytest.raises(ValueError, match='unknown savepoint: sp2'):
        reg.execute(sid, 'rollback to savepoint sp2')
    reg.execute(sid, 'release savepoint sp1')  # target survived the rollback


def test_transaction_aborted_reads_the_driver_status():
    """Psycopg reports an aborted transaction block as transaction_status 3."""
    conn = MagicMock()
    conn.connection.dbapi_connection.info.transaction_status = 3
    assert _transaction_aborted(conn) is True

    conn.connection.dbapi_connection.info.transaction_status = 2  # INTRANS
    assert _transaction_aborted(conn) is False


def test_transaction_aborted_is_false_when_the_driver_cannot_say():
    """MySQL/SQLite drivers expose no transaction status; committing is legitimate."""
    conn = MagicMock()
    del conn.connection.dbapi_connection.info  # attribute access raises
    assert _transaction_aborted(conn) is False


def test_commit_refused_on_an_aborted_transaction(monkeypatch):
    """Postgres degrades COMMIT to ROLLBACK after a failed statement, and the
    driver raises nothing — so the caller would be told a discarded write
    succeeded. The registry must refuse the commit instead.
    """
    reg = TransactionRegistry(_engine_shared(), max_rows=1000)
    sid = reg.begin()
    reg.execute(sid, 'INSERT INTO t (v) VALUES ($1)', ['doomed'])
    with pytest.raises(Exception):
        reg.execute(sid, 'INSERT INTO nonexistent_table (v) VALUES ($1)', ['boom'])

    monkeypatch.setattr(tx_registry_mod, '_transaction_aborted', lambda conn: True)
    with pytest.raises(TransactionAbortedError):
        reg.commit(sid)

    # The session is gone and the write was discarded, not committed.
    assert sid not in reg._sessions
    monkeypatch.undo()  # the verification session is a healthy one
    sid2 = reg.begin()
    out = reg.execute(sid2, 'SELECT count(*) AS n FROM t')
    reg.commit(sid2)
    assert out['rows'][0]['n'] == 0


def test_rollback_of_an_aborted_transaction_does_not_raise():
    """Only commit is refused; an explicit rollback is the documented recovery."""
    reg = TransactionRegistry(_engine_shared(), max_rows=1000)
    sid = reg.begin()
    with pytest.raises(Exception):
        reg.execute(sid, 'SELECT * FROM nonexistent_table')
    reg.rollback(sid)
    assert sid not in reg._sessions


# ---------------------------------------------------------------------------
# Short savepoint forms (RELEASE / ROLLBACK TO without the SAVEPOINT keyword)
# ---------------------------------------------------------------------------


def test_release_without_the_savepoint_keyword_is_intercepted(registry_and_engine):
    """Postgres accepts `RELEASE sp1`; it must not fall through to raw SQL.

    _FakeConn has no execute(), so raw fall-through raises AttributeError.
    """
    reg, eng = registry_and_engine
    sid = reg.begin()
    reg.execute(sid, 'savepoint sp1')
    reg.execute(sid, 'release sp1')
    assert eng.last_conn.nested[0].committed is True
    assert reg._sessions[sid].savepoints == []


def test_rollback_to_without_the_savepoint_keyword_is_intercepted(registry_and_engine):
    """Postgres accepts `ROLLBACK TO sp1`, and keeps the target re-rollbackable."""
    reg, eng = registry_and_engine
    sid = reg.begin()
    reg.execute(sid, 'savepoint sp1')
    reg.execute(sid, 'ROLLBACK TO sp1;')
    assert eng.last_conn.nested[0].rolled_back is True
    # Target re-minted via a fresh begin_nested(), not left desynced.
    assert eng.last_conn.begin_nested_calls == 2
    assert [name for name, _ in reg._sessions[sid].savepoints] == ['sp1']


def test_bare_rollback_is_not_treated_as_a_savepoint(registry_and_engine):
    """`ROLLBACK` alone is a session rollback, not `ROLLBACK TO <name>`."""
    reg, eng = registry_and_engine
    sid = reg.begin()
    with pytest.raises(AttributeError):  # falls through to raw execute(), as it should
        reg.execute(sid, 'rollback')
    assert eng.last_conn.begin_nested_calls == 0


# ---------------------------------------------------------------------------
# Background idle sweeper
# ---------------------------------------------------------------------------


def test_sweeper_starts_on_first_begin_and_is_retired_by_close_all():
    reg = TransactionRegistry(_engine_shared(), max_rows=1000)
    assert reg._sweeper is None  # no sessions yet, nothing to sweep
    reg.begin()
    assert reg._sweeper is not None and reg._sweeper.is_alive()
    reg.close_all()
    reg._sweeper.join(timeout=5)
    assert not reg._sweeper.is_alive()
    assert reg._sessions == {}


def test_sweeper_reaps_an_abandoned_session_without_further_traffic():
    """The whole point of the fix: no begin() call is needed to trigger a sweep."""
    reg = TransactionRegistry(_engine_shared(), idle_timeout=0.05, max_rows=1000)
    sid = reg.begin()
    reg.execute(sid, 'INSERT INTO t (v) VALUES ($1)', ['abandoned'])
    try:
        deadline = time.monotonic() + 5.0
        while sid in reg._sessions and time.monotonic() < deadline:
            time.sleep(0.05)
        assert sid not in reg._sessions, 'sweeper did not reap the idle session'
    finally:
        reg.close_all()

    # The abandoned work was rolled back, not committed.
    sid2 = reg.begin()
    out = reg.execute(sid2, 'SELECT count(*) AS n FROM t')
    reg.commit(sid2)
    assert out['rows'][0]['n'] == 0


class _SlowRollback:
    """Wraps a transaction so its rollback blocks at a checkpoint the test releases."""

    def __init__(self, trans):
        self._trans = trans
        self.started = threading.Event()
        self.release = threading.Event()
        self.done = []

    def rollback(self):
        self.started.set()
        # Held until the test has seen close_all() still pending; the timeout only
        # keeps a failing test from hanging the run.
        self.release.wait(timeout=10.0)
        self._trans.rollback()
        self.done.append(True)

    def __getattr__(self, name):
        return getattr(self._trans, name)


def _in_thread(target, *args):
    """Start target on a thread; return it with a list that collects anything it raised."""
    errors = []

    def body():
        try:
            target(*args)
        except BaseException as exc:  # reported by the test, not lost with the thread
            errors.append(exc)

    thread = threading.Thread(target=body)
    thread.start()
    return thread, errors


class _ReportingLock:
    """Wraps a session lock: sets `reached` just before an acquire that may block."""

    def __init__(self, lock, reached):
        self._lock = lock
        self._reached = reached

    def __enter__(self):
        self._reached.set()
        return self._lock.__enter__()

    def __exit__(self, *exc):
        return self._lock.__exit__(*exc)


def _close_all_waits_for(reg, slow, *, on_session=None):
    """close_all() must block where it should until the rollback is released.

    The checkpoint is where close_all() waits: joining the sweeper, or, with
    `on_session`, that session's lock. A signal there, not a sleep, proves it
    got that far before the rollback is let go.
    """
    reached = threading.Event()
    if on_session is not None:
        on_session.lock = _ReportingLock(on_session.lock, reached)
    else:
        sweeper = reg._sweeper
        join = sweeper.join

        def reporting_join(timeout=None):
            reached.set()
            return join(timeout)

        sweeper.join = reporting_join

    closer, errors = _in_thread(reg.close_all)
    assert reached.wait(timeout=5.0), 'close_all() never reached the point where it waits'
    assert closer.is_alive(), 'close_all() returned while the rollback was still in flight'
    assert slow.done == []

    slow.release.set()
    closer.join(timeout=5.0)
    assert not closer.is_alive(), 'close_all() did not return once the rollback finished'
    assert errors == [], f'close_all() raised: {errors!r}'
    assert slow.done == [True]


def test_close_all_waits_for_an_in_flight_sweep_to_finish_its_rollback():
    """close_all() must not return while the sweeper is still rolling a reaped session back."""
    reg = TransactionRegistry(_engine_shared(), idle_timeout=0.05, max_rows=1000)
    slow = None
    try:
        sid = reg.begin()
        reg.execute(sid, 'INSERT INTO t (v) VALUES ($1)', ['abandoned'])
        slow = reg._sessions[sid].trans = _SlowRollback(reg._sessions[sid].trans)

        # The sweeper is inside its rollback: the window close_all() must wait out.
        assert slow.started.wait(timeout=5.0), 'sweeper did not reap the idle session'

        _close_all_waits_for(reg, slow)
        assert sid not in reg._sessions
    finally:
        if slow is not None:
            slow.release.set()
        reg.close_all()


def test_close_all_waits_for_an_in_flight_rollback_on_another_thread():
    """Same window as the sweeper, but from a caller's rollback(): the session stays
    registered until its connection is closed, so close_all() waits on its lock.
    """
    reg = TransactionRegistry(_engine_shared(), max_rows=1000)
    slow = None
    caller = None
    try:
        sid = reg.begin()
        reg.execute(sid, 'INSERT INTO t (v) VALUES ($1)', ['in flight'])
        held = reg._sessions[sid]
        slow = held.trans = _SlowRollback(held.trans)

        caller, caller_errors = _in_thread(reg.rollback, sid)
        assert slow.started.wait(timeout=5.0), 'rollback() never reached the transaction'
        assert sid in reg._sessions  # still registered mid-rollback, and held there by the checkpoint

        _close_all_waits_for(reg, slow, on_session=held)
        assert sid not in reg._sessions
        caller.join(timeout=5.0)
        assert not caller.is_alive()
        assert caller_errors == [], f'rollback() raised: {caller_errors!r}'
    finally:
        if slow is not None:
            slow.release.set()
        if caller is not None:
            caller.join(timeout=5.0)
        reg.close_all()


# ---------------------------------------------------------------------------
# Session-after-error contract on non-aborting dialects
# ---------------------------------------------------------------------------


def test_failed_statement_leaves_the_session_committable_on_non_aborting_dialects():
    """A failed statement no longer rolls the session back; the client owns recovery.

    Postgres aborts the whole transaction and the registry refuses the later
    commit (see test_commit_refused_on_an_aborted_transaction). MySQL and SQLite
    do not: the transaction stays usable, so a commit persists the work that
    preceded the error. SQLite stands in for that dialect class here — it is not
    MySQL, but it shares the non-aborting behaviour this test pins.

    Before this change the node rolled the session back and closed it on any
    failed statement, so a later commit raised `unknown or expired transaction
    session`. Committing pre-error work is now reachable, which is what makes
    savepoint recovery possible at all.
    """
    reg = TransactionRegistry(_engine_shared(), max_rows=1000)
    sid = reg.begin()
    reg.execute(sid, 'INSERT INTO t (v) VALUES ($1)', ['before-error'])
    with pytest.raises(Exception):
        reg.execute(sid, 'INSERT INTO nonexistent_table (v) VALUES ($1)', ['boom'])

    # The session survives the failure rather than being rolled back and dropped.
    assert sid in reg._sessions
    reg.commit(sid)

    sid2 = reg.begin()
    out = reg.execute(sid2, 'SELECT v FROM t')
    reg.commit(sid2)
    assert [r['v'] for r in out['rows']] == ['before-error']


def test_client_can_recover_a_failed_statement_with_rollback_to_savepoint():
    """The documented recovery path: roll back to a savepoint, then carry on."""
    reg = TransactionRegistry(_engine_shared(), max_rows=1000)
    sid = reg.begin()
    reg.execute(sid, 'INSERT INTO t (v) VALUES ($1)', ['keep'])
    reg.execute(sid, 'savepoint sp1')
    with pytest.raises(Exception):
        reg.execute(sid, 'INSERT INTO nonexistent_table (v) VALUES ($1)', ['boom'])
    reg.execute(sid, 'rollback to savepoint sp1')
    reg.execute(sid, 'INSERT INTO t (v) VALUES ($1)', ['after-recovery'])
    reg.commit(sid)

    sid2 = reg.begin()
    out = reg.execute(sid2, 'SELECT v FROM t ORDER BY v')
    reg.commit(sid2)
    assert [r['v'] for r in out['rows']] == ['after-recovery', 'keep']
