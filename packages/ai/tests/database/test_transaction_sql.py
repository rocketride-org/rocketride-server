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

"""A transaction's start or end sent as SQL through the ``execute`` tool.

On a call with no open pipe it is refused as the begin, commit and rollback tools are. On an open pipe of a node that
keeps its own connection (Postgres, MySQL) a plain BEGIN, COMMIT or ROLLBACK is the pipe's own begin or finish, so
ROLLBACK undoes what followed BEGIN. Everything else runs as it did before.

The tests run on a real node over a SQLite file, rocketride_sql's side on the stand-in door of
``test_door_session``, and the last ones on PostgreSQL or MySQL when their DSN is set.
"""

import os
import sys
from contextlib import contextmanager
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import create_engine
from sqlalchemy.pool import NullPool

from ai.common.database import db_connection as db_connection_module
from ai.common.database.db_connection import TRANSACTION_NOT_COMMITTED, TransactionAbortedError
from ai.common.database.door_session import DoorSqlSession
from ai.common.database.sql_session import several_with_an_end, transaction_control

from ._pipe_harness import SqliteGlobal, committed, make_global, pipe
from .test_door_session import SqliteDoor

#: What a plain BEGIN, COMMIT or ROLLBACK sent as SQL answers, as it did before
NO_ROWS = {'rows': [], 'affected_rows': 0}

#: Read as a transaction's start or end: the dialects that take the text, its tool, and whether it is the plain form
PG, MYSQL, SQLITE = 'postgresql', 'mysql', 'sqlite'
ALL = (PG, MYSQL, SQLITE)
STARTS_AND_ENDS = [
    ('BEGIN', ALL, 'begin', True),
    ('begin;', ALL, 'begin', True),
    ('  Begin Work ; ', (PG, MYSQL), 'begin', True),
    ('BEGIN TRANSACTION', (PG, SQLITE), 'begin', True),
    ('START TRANSACTION', (PG, MYSQL), 'begin', True),
    ('COMMIT', ALL, 'commit', True),
    ('commit work', (PG, MYSQL), 'commit', True),
    ('END', (PG, SQLITE), 'commit', True),
    ('END TRANSACTION;', (PG, SQLITE), 'commit', True),
    ('ROLLBACK', ALL, 'rollback', True),
    ('rollback transaction', (PG, SQLITE), 'rollback', True),
    ('ABORT', (PG,), 'rollback', True),
    # Comments and empty statements
    ('-- first\nBEGIN', ALL, 'begin', True),
    ('-- first\rBEGIN', (PG,), 'begin', True),
    ('--first\nBEGIN', (PG, SQLITE), 'begin', True),
    ('/* first */ BEGIN /* last */;', ALL, 'begin', True),
    ('BEGIN -- last', ALL, 'begin', True),
    ('BEGIN/**/WORK', (PG, MYSQL), 'begin', True),
    ('/* one /* in */ another */ BEGIN', (PG,), 'begin', True),
    ('/* one /* in */ BEGIN', (MYSQL, SQLITE), 'begin', True),
    ('# first\nCOMMIT', (MYSQL,), 'commit', True),
    (';BEGIN', (PG, SQLITE), 'begin', True),
    ('BEGIN;;', ALL, 'begin', True),
    # A comment MySQL or MariaDB runs, and PostgreSQL does not
    ('/*! note */ BEGIN', (PG, SQLITE), 'begin', True),
    ('/*!50000 BEGIN */', (MYSQL,), 'begin', False),
    ('/*M! COMMIT */', (MYSQL,), 'commit', False),
    # With options
    ('BEGIN ISOLATION LEVEL SERIALIZABLE', (PG,), 'begin', False),
    ('BEGIN ISOLATION LEVEL READ COMMITTED, READ ONLY, NOT DEFERRABLE', (PG,), 'begin', False),
    ('START TRANSACTION READ ONLY', (PG, MYSQL), 'begin', False),
    ('START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY', (MYSQL,), 'begin', False),
    ('BEGIN IMMEDIATE', (SQLITE,), 'begin', False),
    ('BEGIN EXCLUSIVE TRANSACTION', (SQLITE,), 'begin', False),
    ('COMMIT AND CHAIN', (PG, MYSQL), 'commit', False),
    ('COMMIT AND NO CHAIN', (PG, MYSQL), 'commit', False),
    ('ROLLBACK AND CHAIN', (PG, MYSQL), 'rollback', False),
    ('ROLLBACK WORK AND NO CHAIN RELEASE', (MYSQL,), 'rollback', False),
]

ANYTHING_ELSE = [
    '',
    ';',
    '-- BEGIN',
    'SELECT 1',
    "SELECT 'BEGIN'",
    "INSERT INTO t (v) VALUES ('COMMIT')",
    'BEGIN; INSERT INTO t (v) VALUES (1); COMMIT',
    'BEGIN; COMMIT',
    'COMMIT; SELECT 1',
    # Two statements whose words together would read as one start or end
    'BEGIN; TRANSACTION',
    'COMMIT; AND CHAIN',
    'BEGIN ISOLATION LEVEL SERIALIZABLE; SELECT 1; COMMIT',
    "BEGIN NOT ATOMIC INSERT INTO t (v) VALUES ('a'); END",
    'BEGIN NOT ATOMIC SELECT 1',
    'SAVEPOINT s',
    'RELEASE SAVEPOINT s',
    'ROLLBACK TO s',
    'ROLLBACK TO SAVEPOINT s',
    'ROLLBACK WORK TO SAVEPOINT s',
    'SET TRANSACTION ISOLATION LEVEL SERIALIZABLE',
    "PREPARE TRANSACTION 'x'",
    "COMMIT PREPARED 'x'",
    "ROLLBACK PREPARED 'x'",
    'START REPLICA',
    'START',
    'beginning',
    'CREATE TABLE commit (v INTEGER)',
    '/* never closed BEGIN',
    'BEGIN /* never closed',
    # What every database refuses stays the database's to refuse
    'COMMIT,',
    ',COMMIT',
    'COMMIT */',
    'COMMIT now',
    'BEGIN 1',
]


@pytest.fixture
def glb(tmp_path):
    """The shared IGlobal over a SQLite file holding an empty table t."""
    return make_global(tmp_path)


def _insert(value):
    """One insert into t."""
    return f"INSERT INTO t (v) VALUES ('{value}')"


def _run(instance, sql):
    """Send ``sql`` with the execute tool."""
    return instance.execute({'sql': sql})


# ---------------------------------------------------------------------------
# What counts as a transaction's start or end
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(('sql', 'dialects', 'tool', 'plain'), STARTS_AND_ENDS)
@pytest.mark.parametrize('dialect', ALL)
def test_a_start_or_an_end_is_read_as_its_database_reads_it(sql, dialects, tool, plain, dialect):
    """Case, comments and options do not hide it, and a text only another database takes is not one here."""
    assert transaction_control(sql, dialect) == ((tool, plain) if dialect in dialects else None)


@pytest.mark.parametrize('sql', ANYTHING_ELSE)
@pytest.mark.parametrize('dialect', ALL)
def test_everything_else_is_not_read_as_one(sql, dialect):
    """Several statements, savepoints, SET TRANSACTION, MariaDB's block and a prepared transaction are not."""
    assert transaction_control(sql, dialect) is None


def test_mariadb_is_read_as_mysql_and_an_unknown_database_as_postgresql():
    """``START TRANSACTION WITH CONSISTENT SNAPSHOT`` is MySQL's and MariaDB's alone, ``END`` is not theirs."""
    assert transaction_control('START TRANSACTION WITH CONSISTENT SNAPSHOT', 'mariadb') == ('begin', False)
    assert transaction_control('END', 'mariadb') is None
    assert transaction_control('END', 'cockroachdb') == ('commit', True)


def _steps(read, text):
    """The Python lines run while ``read(text)`` runs, in every function it calls: its work, counted, not timed.

    The count is the same on any machine. A refusal is part of the work and is counted too.
    """
    count = 0

    def trace(frame, event, arg):
        nonlocal count
        count += event == 'line'
        return trace

    before = sys.gettrace()
    sys.settrace(trace)
    try:
        read(text)
    except ValueError:
        pass
    finally:
        sys.settrace(before)
    return count


def _grows_linearly(read, text_of):
    """Twice the text costs at most 2.5 times the steps, at two sizes: a reader that read it again per part would
    cost 4 times (quadratic). Returns the step counts for the assertion message.
    """
    counts = [_steps(read, text_of(size)) for size in (10_000, 20_000, 40_000)]
    return all(large <= 2.5 * small + 200 for small, large in zip(counts, counts[1:])), counts


@pytest.mark.parametrize('dialect', ALL)
@pytest.mark.parametrize('shape', ['/*', '/* /* */', '-- \n', '/*!', '/**/', 'begin ', ' ', '#\n', ';'])
def test_reading_a_long_text_takes_linear_time(shape, dialect):
    """A long text costs its length, whatever its shape: the steps grow with the text, never with its square."""
    linear, counts = _grows_linearly(
        lambda text: transaction_control(text, dialect), lambda size: 'begin ' + shape * (size // len(shape)) + '!'
    )
    assert linear, counts


# ---------------------------------------------------------------------------
# A call with no open pipe
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ('sql', 'tool'), [(sql, tool) for sql, dialects, tool, _plain in STARTS_AND_ENDS if SQLITE in dialects]
)
def test_without_an_open_pipe_it_is_refused_as_the_tool_is_and_nothing_is_sent(glb, sql, tool):
    """BEGIN answered as a success here held nothing: each statement after it was saved at once."""
    with pytest.raises(ValueError) as by_tool:
        getattr(pipe(glb, opened=False), tool)({})
    with pytest.raises(ValueError) as by_sql:
        _run(pipe(glb, opened=False), sql)

    assert str(by_sql.value) == str(by_tool.value)
    assert str(by_sql.value).startswith(f'{tool} needs an open pipe')
    assert glb.connections.opened == 0


@pytest.mark.parametrize('control', ['BEGIN', 'COMMIT', 'ROLLBACK'])
@pytest.mark.parametrize('around', ['\u00a0{}', '{}\u00a0', '\u2003{};\u3000', '\x1f{}\x85'])
def test_a_space_the_database_never_sees_hides_nothing(glb, control, around):
    """The text is sent trimmed of every Unicode space, so it is read trimmed: BEGIN after one answered a success."""
    with pytest.raises(ValueError, match=f'^{control.lower()} needs an open pipe'):
        _run(pipe(glb, opened=False), around.format(control))
    assert glb.connections.opened == 0


def test_without_an_open_pipe_everything_else_still_reaches_the_database(glb):
    """A row is saved by a call with no pipe, and a savepoint is the database's to answer, as before."""
    assert _run(pipe(glb, opened=False), _insert('a'))['affected_rows'] == 1
    _run(pipe(glb, opened=False), 'SAVEPOINT s')
    assert committed(glb) == ['a']


def test_the_switch_and_the_argument_checks_still_come_first(tmp_path, glb):
    """Raw SQL switched off, a removed argument and a wrong row_mode are refused in their own words."""
    off = SqliteGlobal(tmp_path / 'pipes.db', allow_execute=False)
    off.beginGlobal()
    with pytest.raises(ValueError, match='allow_execute|[Dd]irect query execution'):
        _run(pipe(off, opened=False), 'BEGIN')
    with pytest.raises(ValueError, match='session_id'):
        pipe(glb, opened=False).execute({'sql': 'BEGIN', 'session_id': 'x'})
    with pytest.raises(ValueError, match='row_mode'):
        pipe(glb, opened=False).execute({'sql': 'BEGIN', 'row_mode': 'table'})


# ---------------------------------------------------------------------------
# An open pipe of a node with its own connection
# ---------------------------------------------------------------------------


def test_on_an_open_pipe_rollback_undoes_what_followed_begin(glb):
    """The bug: ROLLBACK answered a success and the row stayed."""
    a = pipe(glb)
    assert _run(a, 'BEGIN') == NO_ROWS
    _run(a, _insert('undone'))
    assert committed(glb) == []
    assert _run(a, 'ROLLBACK') == NO_ROWS
    a.endInstance()
    assert committed(glb) == []


def test_on_an_open_pipe_commit_keeps_what_followed_begin(glb):
    """Nothing is saved before COMMIT, and all of it after."""
    a = pipe(glb)
    _run(a, 'BEGIN TRANSACTION')
    _run(a, _insert('a'))
    _run(a, _insert('b'))
    assert committed(glb) == []
    assert _run(a, 'COMMIT;') == NO_ROWS
    assert committed(glb) == ['a', 'b']
    a.endInstance()


def test_closing_the_pipe_undoes_what_was_not_committed(glb):
    """A caller that goes away after BEGIN leaves nothing behind."""
    a = pipe(glb)
    _run(a, 'BEGIN')
    _run(a, _insert('undone'))
    a.endInstance()
    assert committed(glb) == []


@pytest.mark.parametrize('begin_as', ['tool', 'sql'])
@pytest.mark.parametrize('end_as', ['tool', 'sql'])
@pytest.mark.parametrize(('end', 'kept'), [('commit', ['a']), ('rollback', [])])
def test_the_sql_and_the_tools_are_one_transaction(glb, begin_as, end_as, end, kept):
    """One begun with either ends with either."""
    a = pipe(glb)
    a.begin({}) if begin_as == 'tool' else _run(a, 'BEGIN')
    _run(a, _insert('a'))
    getattr(a, end)({}) if end_as == 'tool' else _run(a, end.upper())
    a.endInstance()
    assert committed(glb) == kept


def test_a_second_begin_is_refused_and_the_first_goes_on(glb):
    """It answered a success before; the open transaction keeps its work."""
    a = pipe(glb)
    _run(a, 'BEGIN')
    _run(a, _insert('a'))
    with pytest.raises(ValueError, match='already'):
        _run(a, 'BEGIN')
    _run(a, 'COMMIT')
    assert committed(glb) == ['a']
    a.endInstance()


@pytest.mark.parametrize('end', ['COMMIT', 'ROLLBACK'])
def test_an_end_with_no_transaction_open_is_refused(glb, end):
    """In the tools' own words and with their code, also after one that wrote was ended."""
    a = pipe(glb)
    for code in (TRANSACTION_NOT_COMMITTED, None):
        with pytest.raises(ValueError) as by_tool:
            getattr(a, end.lower())({})
        with pytest.raises(ValueError) as by_sql:
            _run(a, end)
        assert (type(by_sql.value), str(by_sql.value)) == (type(by_tool.value), str(by_tool.value))
        assert getattr(by_sql.value, 'code', None) == getattr(by_tool.value, 'code', None) == code
        # What was written and committed takes the code away: some of it may be in the database
        _run(a, 'BEGIN')
        _run(a, _insert('a'))
        _run(a, 'COMMIT')
    a.endInstance()


@pytest.mark.parametrize('end', ['COMMIT', 'ROLLBACK'])
def test_a_write_after_an_end_sent_as_sql_takes_the_code_away(glb, end):
    """An SDK transaction handle's sequence: an end sent as SQL, an INSERT, then the commit tool.

    The handle still takes statements after the end, and the INSERT is committed by itself, so no refusal after it
    may carry the code an SDK reads as "nothing was committed".
    """
    a = pipe(glb)
    _run(a, 'BEGIN')
    _run(a, end)
    # With nothing sent after it, a rollback ended a transaction that wrote nothing: the code stays
    if end == 'ROLLBACK':
        with pytest.raises(ValueError) as nothing:
            a.commit({})
        assert nothing.value.code == TRANSACTION_NOT_COMMITTED
    _run(a, _insert('kept'))
    assert committed(glb) == ['kept']
    for finish in ('commit', 'rollback'):
        with pytest.raises(ValueError, match='may be in the database') as refused:
            getattr(a, finish)({})
        assert getattr(refused.value, 'code', None) is None
    # The next begin clears it: after a transaction that wrote nothing and was ended by the tool, which ends an SDK
    # handle with it, the refusal carries the code again, as before
    a.begin({})
    a.rollback({})
    _run(a, _insert('tool'))
    with pytest.raises(ValueError) as again:
        a.commit({})
    assert again.value.code == TRANSACTION_NOT_COMMITTED
    a.endInstance()


@pytest.mark.parametrize('end', ['COMMIT', 'ROLLBACK'])
def test_a_read_only_begin_that_fails_after_an_end_sent_as_sql_keeps_what_the_pipe_knows(glb, monkeypatch, end):
    """No transaction opened, so the last one's record stands: a refusal after it never says nothing was committed."""
    a = pipe(glb)
    _run(a, 'BEGIN')
    _run(a, _insert('a'))
    _run(a, end)
    # The file is SQLite, which has no read-only opening: a statement it refuses stands in for one the server refuses
    monkeypatch.setitem(db_connection_module._READ_ONLY_OPENING, 'sqlite', 'NOT A STATEMENT')
    pc = a._sqlSession().pipe_connection
    with pytest.raises(Exception):
        pc.begin(read_only=True)
    assert not pc.in_transaction
    # A write after it is a unit of its own, committed by itself, as after the end
    _run(a, _insert('b'))
    for finish in ('commit', 'rollback'):
        with pytest.raises(ValueError, match='may be in the database') as refused:
            getattr(a, finish)({})
        assert getattr(refused.value, 'code', None) is None
    a.endInstance()


@pytest.mark.parametrize('lost_at', ['rollback', 'statement'])
def test_a_rollback_sent_as_sql_after_a_lost_connection_still_ends_the_transaction_as_sql(glb, lost_at):
    """The connection went before the ROLLBACK, or under a statement before it: a write after it is a unit."""
    a = pipe(glb)
    _run(a, 'BEGIN')
    a._sqlSession().pipe_connection._conn.invalidate()
    if lost_at == 'rollback':
        with pytest.raises(RuntimeError, match='lost'):
            _run(a, 'ROLLBACK')
    else:
        # The statement meets the loss and sends nothing; the ROLLBACK acknowledges the transaction it ended
        with pytest.raises(RuntimeError, match='lost'):
            _run(a, 'SELECT 1')
        assert _run(a, 'ROLLBACK') == NO_ROWS
    _run(a, _insert('kept'))
    assert committed(glb) == ['kept']
    with pytest.raises(ValueError, match='may be in the database') as refused:
        a.commit({})
    assert getattr(refused.value, 'code', None) is None
    a.endInstance()


@pytest.mark.parametrize(
    ('sql', 'dialect', 'advice'),
    [
        ('BEGIN ISOLATION LEVEL SERIALIZABLE', PG, 'SET TRANSACTION'),
        ('START TRANSACTION READ ONLY', MYSQL, 'SET TRANSACTION'),
        ('COMMIT AND CHAIN', PG, 'plain COMMIT'),
        ('ROLLBACK AND CHAIN', MYSQL, 'plain ROLLBACK'),
    ],
)
@pytest.mark.parametrize('in_transaction', [False, True], ids=['none-open', 'one-open'])
def test_a_form_with_options_is_refused_and_changes_nothing(glb, monkeypatch, sql, dialect, advice, in_transaction):
    """The answer says what to send, and an open transaction is still there to commit."""
    a = pipe(glb)
    # The file's database is SQLite, which has none of these forms: only the reading is the server's
    monkeypatch.setattr(a._sqlSession(), 'dialect', lambda: dialect)
    if in_transaction:
        _run(a, 'BEGIN')
        _run(a, _insert('a'))
    with pytest.raises(ValueError, match=advice):
        _run(a, sql)
    assert a._sqlSession().in_transaction is in_transaction
    if in_transaction:
        assert committed(glb) == []
        _run(a, 'COMMIT')
        assert committed(glb) == ['a']
    a.endInstance()


#: Texts of several statements, one of which starts or ends a transaction as PostgreSQL reads them
SEVERAL_WITH_AN_END = [
    "INSERT INTO t (v) VALUES ('b'); COMMIT",
    "INSERT INTO t (v) VALUES ('b'); ROLLBACK",
    "COMMIT; INSERT INTO t (v) VALUES ('b')",
    "BEGIN; INSERT INTO t (v) VALUES ('b'); COMMIT",
    'SELECT 1; END',
    'SELECT 1; abort work',
    'SELECT 1; /* a comment */ commit AND CHAIN;',
    'SELECT 1; START TRANSACTION',
    "SELECT 1; PREPARE TRANSACTION 'x'",
    'SELECT 1; ROLLBACK PREPARED $$x$$',
    'SELECT 1;\nEND TRANSACTION -- last',
    # A function body of PostgreSQL 14 holds its own statements: the END after it is a statement of its own
    'CREATE FUNCTION f() RETURNS int LANGUAGE sql BEGIN ATOMIC SELECT 1; END; COMMIT',
    # A parameter named begin opens no body: only the BEGIN outside the parentheses does
    'CREATE FUNCTION f(begin int) RETURNS int LANGUAGE sql BEGIN ATOMIC SELECT 1; END; COMMIT',
    # Nor does a function or a column named begin: only BEGIN ATOMIC opens a body, as the server reads it
    'CREATE FUNCTION begin() RETURNS int LANGUAGE sql AS $$SELECT 1$$; COMMIT',
    'CREATE FUNCTION pg_temp.begin() RETURNS int LANGUAGE sql BEGIN /* c */ ATOMIC SELECT 1; END; COMMIT',
    'CREATE FUNCTION f() RETURNS int LANGUAGE sql BEGIN ATOMIC SELECT begin FROM t; END; COMMIT',
    # Inside a body, begin atomic is a column and its alias: it opens no second body for the END to leave open
    'CREATE FUNCTION f(begin int) RETURNS int LANGUAGE sql BEGIN ATOMIC SELECT begin atomic; END; COMMIT',
]

#: Texts of several statements that start and end no transaction: each is sent as written, as before
SEVERAL_WITHOUT_ONE = [
    "INSERT INTO t (v) VALUES ('b'); SELECT 1",
    "SAVEPOINT s; INSERT INTO t (v) VALUES ('b'); ROLLBACK TO SAVEPOINT s; RELEASE s",
    'SELECT 1; ROLLBACK WORK TO s',
    "SELECT 'x; COMMIT'; SELECT 2",
    'SELECT 1; SELECT $$; COMMIT$$',
    'SELECT 1; /* COMMIT */ SELECT 2 -- ; COMMIT',
    'SET TRANSACTION READ ONLY; SELECT 1',
    'SELECT 1; SELECT "end"',
    'DO $$ BEGIN COMMIT; END $$; SELECT 1',
    # A function body of PostgreSQL 14: the END inside it closes BEGIN ATOMIC (or a CASE), never a transaction
    'CREATE FUNCTION f() RETURNS int LANGUAGE sql BEGIN ATOMIC SELECT 1; END; SELECT 2',
    'CREATE OR REPLACE PROCEDURE p() LANGUAGE sql BEGIN ATOMIC SELECT CASE WHEN true THEN 1 END; SELECT 2; END',
    # One statement: a plain end is the tool's own, and anything else is the database's to answer
    "INSERT INTO t (v) VALUES ('b');",
    'COMMIT,',
    # What the scanner cannot read is the database's to refuse, before it runs any of it
    "SELECT 1; COMMIT; SELECT 'never closed",
]


def _postgres_pipe(glb, monkeypatch):
    """A pipe whose session reads as PostgreSQL, and the texts its connection was sent."""
    a = pipe(glb)
    session = a._sqlSession()
    monkeypatch.setattr(session, 'dialect', lambda: PG)
    sent = []
    send = session.pipe_connection.execute

    def record(text, *rest, **named):
        sent.append(text)
        # The file is SQLite, which runs one statement a call: only the test's own write runs there
        return send(text, *rest, **named) if text == _insert('a') else NO_ROWS

    monkeypatch.setattr(session.pipe_connection, 'execute', record)
    return a, sent


@pytest.mark.parametrize('sql', SEVERAL_WITH_AN_END)
def test_inside_a_transaction_a_text_that_would_end_it_is_refused_and_changes_nothing(glb, monkeypatch, sql):
    """The bug: on PostgreSQL its COMMIT saved the pipe's whole transaction, and a rollback after it undid nothing."""
    a, sent = _postgres_pipe(glb, monkeypatch)
    _run(a, 'BEGIN')
    _run(a, _insert('a'))
    del sent[:]
    with pytest.raises(ValueError, match='several statements') as refused:
        _run(a, sql)
    assert 'Nothing was sent' in str(refused.value)
    assert sent == []
    # The transaction is as it was: still open, and the rollback undoes its write
    assert a._sqlSession().in_transaction
    _run(a, 'ROLLBACK')
    assert committed(glb) == []
    a.endInstance()


#: Read with standard_conforming_strings on, the last string never closes; off, its \' is an escaped quote, the
#: text is three statements, and the server runs the COMMIT
ESCAPED_QUOTE_END = "SELECT 1; COMMIT; SELECT 'a\\'b'"


#: Read with standard_conforming_strings off, as the server reads them then: True for several statements with an end
NOT_CONFORMING = [
    (ESCAPED_QUOTE_END, True),
    # N'' takes escapes as '' does: off, the string closes after b and the COMMIT is a statement of its own
    ("SELECT N'a\\'b'; COMMIT", True),
    # One statement: a ; and a backslash inside a dollar quote, an E'' string, a comment or a '' string
    ('SELECT $$C:\\tmp;a$$', False),
    ("SELECT E'C:\\\\tmp;a'", False),
    ('SELECT 1 /* C:\\tmp; COMMIT */', False),
    ('SELECT 1 -- C:\\tmp; COMMIT', False),
    ("SELECT 'a\\'; COMMIT; SELECT 1'", False),
    ("INSERT INTO t (v) VALUES ('a\\'b');", False),
    # Several statements, none of which starts or ends a transaction
    ("SELECT 'C:\\tmp'; SELECT 1", False),
]


@pytest.mark.parametrize(('sql', 'ends'), NOT_CONFORMING)
def test_the_reader_follows_standard_conforming_strings_off(sql, ends):
    """Off, a backslash in a '' or N'' string escapes the next character; nowhere else does the setting matter."""
    assert several_with_an_end(sql, conforming=False) is ends


@pytest.mark.parametrize('setting', ['off', None, 'on'])
@pytest.mark.parametrize(('sql', 'ends'), NOT_CONFORMING)
def test_inside_a_transaction_a_text_is_read_by_the_sessions_string_setting(glb, monkeypatch, setting, sql, ends):
    """A caller can SET standard_conforming_strings off on the pipe: the text is read as the server then reads it.

    Unknown, it is read both ways; on, as always.
    """
    a, sent = _postgres_pipe(glb, monkeypatch)
    _run(a, 'BEGIN')
    session = a._sqlSession()
    monkeypatch.setattr(session.pipe_connection, 'parameter_status', lambda name: setting, raising=False)
    del sent[:]
    refused = several_with_an_end(sql) or (setting != 'on' and ends)
    if refused:
        with pytest.raises(ValueError, match='several statements') as refusal:
            _run(a, sql)
        assert 'Nothing was sent' in str(refusal.value)
        assert sent == []
        assert session.in_transaction
    else:
        _run(a, sql)
        assert sent == [sql]
    a.endInstance()


@pytest.mark.parametrize('sql', SEVERAL_WITHOUT_ONE)
def test_inside_a_transaction_any_other_text_is_sent_as_written(glb, monkeypatch, sql):
    """Savepoints, strings, comments, dollar quotes and function bodies hide no end."""
    a, sent = _postgres_pipe(glb, monkeypatch)
    _run(a, 'BEGIN')
    del sent[:]
    _run(a, sql)
    assert sent == [sql]
    a.endInstance()


@pytest.mark.parametrize('sql', SEVERAL_WITH_AN_END)
@pytest.mark.parametrize('opened', [True, False], ids=['open-pipe', 'no-pipe'])
def test_outside_a_transaction_a_whole_text_is_sent_as_written(glb, monkeypatch, sql, opened):
    """With no transaction open there is none to end: the text runs as it is written, as before."""
    a = pipe(glb, opened=opened)
    session = a._sqlSession()
    monkeypatch.setattr(session, 'dialect', lambda: PG)
    sent = []
    monkeypatch.setattr(session.pipe_connection, 'execute', lambda text, *rest, **named: sent.append(text) or NO_ROWS)
    _run(a, sql)
    assert sent == [sql]
    a.endInstance()


@pytest.mark.parametrize('dialect', [MYSQL, SQLITE])
def test_on_other_databases_several_statements_are_the_databases_to_refuse(glb, monkeypatch, dialect):
    """MySQL, MariaDB and SQLite run one statement a call: the text is sent, and the database refuses it."""
    a = pipe(glb)
    session = a._sqlSession()
    monkeypatch.setattr(session, 'dialect', lambda: dialect)
    _run(a, 'BEGIN')
    sent = []
    monkeypatch.setattr(session.pipe_connection, 'execute', lambda text, *rest, **named: sent.append(text) or NO_ROWS)
    _run(a, SEVERAL_WITH_AN_END[0])
    assert sent == [SEVERAL_WITH_AN_END[0]]
    a.endInstance()


@pytest.mark.parametrize('shape', ['SELECT 1;', 'BEGIN ATOMIC ', '/* ; */', "'x;'", 'CASE ', 'END; '])
def test_reading_a_long_text_for_an_end_takes_linear_time(glb, monkeypatch, shape):
    """Inside a transaction, the whole of execute's reading costs steps that grow with the text, never its square."""
    a, sent = _postgres_pipe(glb, monkeypatch)
    _run(a, 'BEGIN')
    session = a._sqlSession()
    linear, counts = _grows_linearly(
        lambda text: session.execute(text, None, 'object', 10),
        lambda size: 'CREATE FUNCTION f() ' + shape * (size // len(shape)) + ' SELECT 1',
    )
    assert linear, counts
    a.endInstance()


def test_savepoints_inside_the_transaction_work_as_before(glb):
    """ROLLBACK TO undoes its part only, and the transaction stays open."""
    a = pipe(glb)
    _run(a, 'BEGIN')
    _run(a, _insert('kept'))
    _run(a, 'SAVEPOINT s')
    _run(a, _insert('undone'))
    _run(a, 'ROLLBACK TO SAVEPOINT s')
    _run(a, 'RELEASE SAVEPOINT s')
    _run(a, 'COMMIT')
    assert committed(glb) == ['kept']
    a.endInstance()


@pytest.mark.parametrize('opened', [True, False], ids=['open-pipe', 'no-pipe'])
@pytest.mark.parametrize('sql', ['BEGIN', 'COMMIT', 'ROLLBACK', 'COMMIT AND CHAIN'])
def test_a_database_without_transactions_is_sent_the_text_as_before(glb, monkeypatch, opened, sql):
    """ClickHouse has none: the statement goes to the database, which answers for itself."""
    a = pipe(glb, opened=opened, transactional=False)
    sent = []
    monkeypatch.setattr(
        a._sqlSession().pipe_connection,
        'execute',
        lambda text, *rest, **named: sent.append(text) or {'rows': [], 'affected_rows': 0},
    )
    _run(a, sql)
    assert sent == [sql]
    a.endInstance()


# ---------------------------------------------------------------------------
# rocketride_sql, whose transactions the server's door keeps
# ---------------------------------------------------------------------------


@contextmanager
def _door_pipe(tmp_path, opened):
    """A pipe of a node on the stand-in door, and the statements the door was sent."""
    glb = make_global(tmp_path)
    door = SqliteDoor(tmp_path / 'pipes.db')
    instance = pipe(glb, opened=opened)
    instance._openSqlSession = lambda: DoorSqlSession(door, name='@org')
    yield instance, door, glb


@pytest.mark.parametrize(
    ('sql', 'dialect', 'tool'),
    [
        (sql, dialect, tool)
        for sql, dialects, tool, _plain in STARTS_AND_ENDS
        for dialect in (PG, SQLITE)
        if dialect in dialects
    ],
)
def test_through_the_door_a_call_with_no_pipe_is_refused_before_it_is_sent(tmp_path, monkeypatch, sql, dialect, tool):
    """The door kept the transaction for the length of the call only, and answered BEGIN as a success."""
    with _door_pipe(tmp_path, opened=False) as (instance, door, _glb):
        monkeypatch.setattr(door, 'dialect', lambda: dialect)
        with pytest.raises(ValueError, match=f'^{tool} needs an open pipe'):
            _run(instance, sql)
        assert door.calls == []


# PostgreSQL's block comments nest and SQLite's do not, so each reads one of these as BEGIN and the other not
ONE_DIALECTS_BEGIN = {PG: '/* /* */ SELECT 1 -- */ BEGIN', SQLITE: '/* /* */ BEGIN /* */'}


@pytest.mark.parametrize('dialect', [PG, SQLITE])
def test_through_the_door_a_text_is_read_in_the_doors_own_dialect(tmp_path, monkeypatch, dialect):
    """On a SQLite door the first text is a SELECT, which ran; it was refused for PostgreSQL's reading of it."""
    with _door_pipe(tmp_path, opened=False) as (instance, door, _glb):
        asked = []
        monkeypatch.setattr(door, 'dialect', lambda: asked.append(1) or dialect)
        sent = []
        monkeypatch.setattr(
            door, 'execute', lambda text, *rest, **named: sent.append(text) or {'rows': [], 'affected_rows': 0}
        )
        # The door's own dialect's BEGIN is refused; the other's is sent, for the database to answer
        with pytest.raises(ValueError, match='^begin needs an open pipe'):
            _run(instance, ONE_DIALECTS_BEGIN[dialect])
        other = ONE_DIALECTS_BEGIN[SQLITE if dialect == PG else PG]
        _run(instance, other)
        assert sent == [other]
        # Only a text the two dialects read apart asks the door which it speaks
        del asked[:]
        with pytest.raises(ValueError, match='^commit needs an open pipe'):
            _run(instance, 'COMMIT')
        _run(instance, 'SELECT 1')
        assert asked == []


def test_through_a_sqlite_door_the_select_runs(tmp_path):
    """The case as it was found: a valid SELECT behind nested-looking comments, refused before it reached SQLite."""
    with _door_pipe(tmp_path, opened=False) as (instance, door, _glb):
        (row,) = _run(instance, ONE_DIALECTS_BEGIN[PG])['rows']
        assert list(row.values()) == [1]
        assert [call[0] for call in door.calls] == ['execute']


@pytest.mark.parametrize('sql', ['BEGIN', 'COMMIT AND CHAIN', 'BEGIN ISOLATION LEVEL SERIALIZABLE'])
def test_through_the_door_an_open_pipes_text_is_the_doors_to_read(tmp_path, monkeypatch, sql):
    """The door reads these itself, and refuses the forms it does not take: each is sent as written."""
    with _door_pipe(tmp_path, opened=True) as (instance, door, _glb):
        sent = []
        monkeypatch.setattr(
            door.pipe, 'execute', lambda text, *rest: sent.append(text) or {'rows': [], 'affected_rows': 0}
        )
        _run(instance, sql)
        assert sent == [sql]


# ---------------------------------------------------------------------------
# Real servers
# ---------------------------------------------------------------------------


@contextmanager
def _live(env, tmp_path):
    """A node on a live server with a table of its own, and a reader of its committed rows."""
    dsn = os.environ.get(env)
    if not dsn:
        pytest.skip(f'Set {env} to run against a live server')
    table = f'rr_tx_sql_{uuid4().hex[:12]}'
    admin = create_engine(dsn, poolclass=NullPool)
    with admin.begin() as conn:
        conn.exec_driver_sql(f'CREATE TABLE {table} (v VARCHAR(40))')
    try:
        glb = SqliteGlobal(tmp_path / 'unused.db', url=dsn, table=table)
        glb.beginGlobal()

        def rows():
            with admin.connect() as conn:
                return [row[0] for row in conn.exec_driver_sql(f'SELECT v FROM {table} ORDER BY v')]

        yield SimpleNamespace(
            pipe=lambda opened=True: pipe(glb, opened=opened),
            insert=lambda value: f"INSERT INTO {table} (v) VALUES ('{value}')",
            rows=rows,
        )
    finally:
        with admin.begin() as conn:
            conn.exec_driver_sql(f'DROP TABLE IF EXISTS {table}')
        admin.dispose()


LIVE = ['RR_TEST_PG_DSN', 'RR_TEST_MYSQL_DSN']


@pytest.mark.parametrize('env', LIVE)
@pytest.mark.parametrize(('end', 'kept'), [('COMMIT', ['a']), ('ROLLBACK', [])])
def test_live_begin_and_its_end_hold_on_a_server(env, tmp_path, end, kept):
    """What followed BEGIN is kept by COMMIT and undone by ROLLBACK, and a call with no pipe is refused."""
    with _live(env, tmp_path) as db:
        with pytest.raises(ValueError, match='^begin needs an open pipe'):
            _run(db.pipe(opened=False), 'BEGIN')
        a = db.pipe()
        try:
            _run(a, 'BEGIN')
            _run(a, db.insert('a'))
            assert db.rows() == []
            _run(a, end)
            assert db.rows() == kept
        finally:
            a.endInstance()


@pytest.mark.parametrize('env', LIVE)
def test_live_set_transaction_is_taken_first_after_begin(env, tmp_path):
    """What the refusal of BEGIN with options tells the caller to send works, for that transaction only."""
    with _live(env, tmp_path) as db:
        a = db.pipe()
        try:
            with pytest.raises(ValueError, match='SET TRANSACTION'):
                _run(a, 'START TRANSACTION READ ONLY')
            _run(a, 'BEGIN')
            _run(a, 'SET TRANSACTION READ ONLY')
            with pytest.raises(Exception, match='(?i)read.only'):
                _run(a, db.insert('refused'))
            _run(a, 'ROLLBACK')
            _run(a, 'BEGIN')
            _run(a, db.insert('a'))
            _run(a, 'COMMIT')
            assert db.rows() == ['a']
        finally:
            a.endInstance()


def test_live_after_a_failed_statement_only_rollback_helps_on_postgres(tmp_path):
    """COMMIT is refused, never answered as a success that saved nothing."""
    with _live('RR_TEST_PG_DSN', tmp_path) as db:
        a = db.pipe()
        try:
            for end in ('COMMIT', 'ROLLBACK'):
                _run(a, 'BEGIN')
                _run(a, db.insert('a'))
                with pytest.raises(Exception, match='SQL execution failed'):
                    _run(a, 'SELEC 1')
                if end == 'COMMIT':
                    with pytest.raises(TransactionAbortedError, match='commit refused'):
                        _run(a, end)
                else:
                    _run(a, end)
                assert db.rows() == []
        finally:
            a.endInstance()


@pytest.mark.parametrize('opened', [True, False], ids=['open-pipe', 'no-pipe'])
def test_live_one_text_with_a_whole_transaction_runs_whole_on_postgres_only(tmp_path, opened):
    """As before: PostgreSQL runs the text, MySQL refuses several statements in one call."""
    ran = 0
    for env in LIVE:
        if not os.environ.get(env):
            continue
        ran += 1
        with _live(env, tmp_path) as db:
            a = db.pipe(opened)
            script = f'BEGIN; {db.insert("a")}; COMMIT'
            try:
                if env == 'RR_TEST_PG_DSN':
                    _run(a, script)
                    assert db.rows() == ['a']
                else:
                    with pytest.raises(Exception, match='SQL execution failed'):
                        _run(a, script)
                    assert db.rows() == []
            finally:
                a.endInstance()
    if not ran:
        pytest.skip(f'Set {" or ".join(LIVE)} to run against a live server')


@pytest.mark.parametrize('env', LIVE)
@pytest.mark.parametrize(
    'sql',
    ['END', 'ABORT', '# x\nCOMMIT', '/*!50000 COMMIT */', 'COMMIT,', ',COMMIT', 'COMMIT TRANSACTION', 'COMMIT */'],
)
def test_live_a_text_the_server_refuses_never_ends_the_transaction(env, tmp_path, sql):
    """END is MySQL's in a stored program only: cut out of one, it must not save the open transaction."""
    with _live(env, tmp_path) as db:
        a = db.pipe()
        try:
            _run(a, 'BEGIN')
            _run(a, db.insert('a'))
            ends = transaction_control(sql, a._sqlSession().dialect())
            if ends and ends[1]:
                _run(a, sql)
                assert db.rows() == (['a'] if ends[0] == 'commit' else [])
            else:
                with pytest.raises(Exception):
                    _run(a, sql)
                assert db.rows() == []
        finally:
            a.endInstance()


def test_live_inside_a_transaction_a_text_that_would_end_it_is_refused_on_postgres(tmp_path):
    """The case as it was found: INSERT b; COMMIT saved the pipe's transaction, and the rollback after it undid nothing.

    A text that ends nothing still runs whole, a function body of PostgreSQL 14 among them.
    """
    with _live('RR_TEST_PG_DSN', tmp_path) as db:
        a = db.pipe()
        routine = f'rr_tx_sql_{uuid4().hex[:12]}'
        try:
            _run(a, 'BEGIN')
            _run(a, db.insert('a'))
            with pytest.raises(ValueError, match='several statements'):
                _run(a, f'{db.insert("b")}; COMMIT')
            # A function named begin opens no body: the COMMIT after it is a statement of its own
            with pytest.raises(ValueError, match='several statements'):
                _run(a, 'CREATE FUNCTION pg_temp.begin() RETURNS int LANGUAGE sql AS $$SELECT 1$$; COMMIT')
            # Nor does a column named begin with the alias atomic inside a body
            with pytest.raises(ValueError, match='several statements'):
                _run(
                    a,
                    'CREATE FUNCTION pg_temp.f(begin int) RETURNS int LANGUAGE sql BEGIN ATOMIC SELECT begin atomic; '
                    'END; COMMIT',
                )
            # With standard_conforming_strings off, \' closes no string: the server would run the COMMIT
            _run(a, 'SET standard_conforming_strings = off')
            with pytest.raises(ValueError, match='several statements'):
                _run(a, ESCAPED_QUOTE_END)
            # One statement still runs, as the server reads it with the setting off
            assert _run(a, 'SELECT $$C:\\tmp;a$$ AS v')['rows'] == [{'v': 'C:\\tmp;a'}]
            assert _run(a, "SELECT 'a\\'; COMMIT; SELECT 1' AS v")['rows'] == [{'v': "a'; COMMIT; SELECT 1"}]
            _run(a, 'SET standard_conforming_strings = on')
            # Back on, the pipe reads the server's setting: a backslash in a string is an ordinary character again
            _run(a, "SELECT 'a\\b' AS v; SELECT 1")
            _run(a, f'{db.insert("c")}; SELECT 1')
            _run(a, f'CREATE FUNCTION {routine}() RETURNS int LANGUAGE sql BEGIN ATOMIC SELECT 1; SELECT 2; END')
            assert _run(a, f'SELECT {routine}() AS v')['rows'] == [{'v': 2}]
            assert db.rows() == []
            _run(a, 'ROLLBACK')
            assert db.rows() == []
            # Outside one, the same text runs as it is written
            _run(a, f'{db.insert("b")}; COMMIT')
            assert db.rows() == ['b']
        finally:
            a.endInstance()


@pytest.mark.parametrize(
    ('text', 'ends'),
    [
        ('CREATE FUNCTION pg_temp.begin() RETURNS int LANGUAGE sql AS $$SELECT 1$$; ROLLBACK', True),
        ('CREATE FUNCTION pg_temp.begin() RETURNS int LANGUAGE sql BEGIN ATOMIC SELECT 1; END; ROLLBACK', True),
        (
            'CREATE FUNCTION pg_temp.f(begin int) RETURNS int LANGUAGE sql BEGIN ATOMIC SELECT begin atomic; END; '
            'ROLLBACK',
            True,
        ),
        (
            'CREATE FUNCTION pg_temp.f() RETURNS int LANGUAGE sql BEGIN ATOMIC SELECT CASE WHEN true THEN 1 END; END',
            False,
        ),
    ],
)
def test_live_postgres_splits_a_routine_as_the_reader_does(text, ends):
    """What the reader follows: the server opens a body at BEGIN ATOMIC only, so it runs an end after a function
    named begin and leaves the transaction; the reader says so for the same text.
    """
    dsn = os.environ.get('RR_TEST_PG_DSN')
    if not dsn:
        pytest.skip('Set RR_TEST_PG_DSN to run against a live server')
    engine = create_engine(dsn, poolclass=NullPool)
    try:
        with engine.connect() as conn:
            raw = conn.connection.dbapi_connection
            cursor = raw.cursor()
            cursor.execute('SELECT 1')
            cursor.execute(text)
            # psycopg2's status: 0 is idle (no transaction open), 2 is inside one
            assert (raw.get_transaction_status() == 0) is ends
            raw.rollback()
    finally:
        engine.dispose()
    assert several_with_an_end(text) is ends
