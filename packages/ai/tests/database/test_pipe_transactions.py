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

"""A database connection per pipe, and transactions as tool calls on it.

Each test builds one real ``DatabaseGlobalBase`` over a SQLite file and runs its ``beginGlobal``, as the engine
does: the IGlobal that every caller of one configuration shares. A pipe is an instance on it (``_pipe``), whose
``instance.pipe.currentObject`` is what the engine shows a node on a pipe its caller opened (an object open on the
head of the chain) or on a standalone tool call's own binding (none). Its ``endInstance`` is what the engine runs
when the pipe ends; ``test_pipe_exits.py`` drives that through every way a pipe ends.

Every connection the engine opens or closes is counted through its pool events (``_Connections``): with no pool
behind the engine, an open there is a DBAPI connection made, and a close is one closed.

SQLite takes one writer at a time, so the two-caller test never holds two uncommitted writes at once; the live
test at the end does, on PostgreSQL or MySQL, when their DSN is set.
"""

import json
import os
import sqlite3
import threading
import time
from contextlib import contextmanager
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Connection, NestedTransaction
from sqlalchemy.exc import DBAPIError
from sqlalchemy.pool import NullPool

from ai.common.database import db_connection as db_connection_module
from ai.common.database import db_global_base as db_global_base_module
from ai.common.database.db_connection import (
    GENERATED_QUERY_IN_TRANSACTION,
    TRANSACTION_NOT_COMMITTED,
    GeneratedQueryInTransactionError,
    PipeConnection,
    TransactionAbortedError,
    TransactionLostError,
)
from ai.common.database.db_global_base import DatabaseGlobalBase
from ai.common.database.db_instance_base import DatabaseInstanceBase
from ai.common.schema import Answer, Question

from ._pipe_harness import Connections as _Connections
from ._pipe_harness import SqliteGlobal as _SqliteGlobal
from ._pipe_harness import committed as _committed
from ._pipe_harness import make_global
from ._pipe_harness import pipe as _pipe


# ---------------------------------------------------------------------------
# A real global over a SQLite file, and pipes on it (see _pipe_harness)
# ---------------------------------------------------------------------------


@pytest.fixture
def glb(tmp_path):
    """The shared IGlobal over a SQLite file holding an empty table t, after beginGlobal.

    Returns:
        The global, with ``connections`` counting from the end of beginGlobal.
    """
    return make_global(tmp_path)


class _WatchedLock:
    """A pipe connection's lock that says when a thread first tries to take it, then takes the real lock."""

    def __init__(self, lock):
        """
        Wrap the connection's lock.

        Args:
            lock: The connection's real (reentrant) lock.
        """
        self._lock = lock
        self.attempted = threading.Event()

    def __enter__(self):
        """Record the attempt, then wait for the real lock as the connection would."""
        self.attempted.set()
        return self._lock.__enter__()

    def __exit__(self, *exc):
        """Release the real lock."""
        return self._lock.__exit__(*exc)


def _values(pipe):
    """Return what ``pipe`` sees in t, through its own connection.

    Args:
        pipe: The instance.

    Returns:
        The values of v, in id order.
    """
    return [row['v'] for row in pipe.execute({'sql': 'SELECT v FROM t ORDER BY id'})['rows']]


# ---------------------------------------------------------------------------
# A transaction spans tool calls on one pipe
# ---------------------------------------------------------------------------


def test_a_transaction_spans_several_tool_calls_on_one_pipe_and_commits(glb):
    """begin, statements, commit: separate tool calls on one pipe, one connection, one transaction."""
    pipe = _pipe(glb)

    # Begin, then two statements as separate calls; the transaction sees its own rows
    assert pipe.begin({}) == {'ok': True}
    pipe.execute({'sql': 'INSERT INTO t (v) VALUES ($1)', 'params': ['a']})
    pipe.execute({'sql': "INSERT INTO t (v) VALUES ('b')"})
    assert _values(pipe) == ['a', 'b']

    # Nobody else sees them until the commit
    assert _committed(glb) == []
    assert pipe.commit({}) == {'ok': True}
    assert _committed(glb) == ['a', 'b']

    # Any number of cycles on one pipe; this one is rolled back
    pipe.begin({})
    pipe.execute({'sql': "INSERT INTO t (v) VALUES ('c')"})
    assert pipe.rollback({}) == {'ok': True}
    assert _committed(glb) == ['a', 'b']

    # One connection served every call of the pipe (the reads above open their own and close them)
    pipe.endInstance()
    assert glb.connections.open == 0
    assert glb.connections.opened == 1 + 3  # the pipe's, and _committed's three reads


def test_an_uncommitted_transaction_is_gone_after_the_pipe_closes(glb):
    """Closing the pipe closes its connection; the open transaction is rolled back, with no explicit rollback sent."""
    pipe = _pipe(glb)
    pipe.begin({})
    pipe.execute({'sql': "INSERT INTO t (v) VALUES ('never')"})

    # The pipe ends: endInstance is all the engine runs
    pipe.endInstance()

    assert _committed(glb) == []
    assert glb.connections.open == 0
    assert pipe._session is None


def test_the_failure_path_rolls_back_when_the_pipe_ends(glb):
    """A failed statement leaves the transaction open; the pipe ending (after a failure, as after any exit) rolls it back."""
    pipe = _pipe(glb)
    pipe.begin({})
    pipe.execute({'sql': "INSERT INTO t (v) VALUES ('before the failure')"})

    # The failure is reported in the database's words, and the transaction stays open for recovery
    with pytest.raises(RuntimeError, match='SQL execution failed: no such table: missing'):
        pipe.execute({'sql': 'INSERT INTO missing (v) VALUES (1)'})
    assert pipe._session.in_transaction

    # The client never recovers; the pipe ends
    pipe.endInstance()
    assert _committed(glb) == []
    assert glb.connections.open == 0


def test_a_lost_connection_is_reported_and_replaced(glb):
    """A connection SQLAlchemy invalidated mid-transaction is reported as lost; once acknowledged, the pipe connects anew."""
    pipe = _pipe(glb)
    pipe.begin({})
    pipe.execute({'sql': "INSERT INTO t (v) VALUES ('lost')"})

    # The database goes away under the transaction
    pipe._session.pipe_connection._conn.invalidate()
    with pytest.raises(RuntimeError, match='connection to the database was lost'):
        pipe.execute({'sql': 'SELECT 1'})

    # Nothing of it was committed and no transaction is left; the rest of the batch is refused, never run alone
    assert not pipe._session.in_transaction
    with pytest.raises(TransactionAbortedError, match='ended in a failure and was rolled back'):
        pipe.execute({'sql': "INSERT INTO t (v) VALUES ('after the loss')"})
    assert _committed(glb) == []

    # A rollback acknowledges the loss, and the next statement runs on a fresh connection
    assert pipe.rollback({}) == {'ok': True}
    assert pipe.execute({'sql': 'SELECT 1 AS one'})['rows'] == [{'one': 1}]
    assert _committed(glb) == []
    pipe.endInstance()
    assert glb.connections.open == 0


@pytest.mark.full
def test_end_instance_waits_for_a_statement_in_flight(glb, monkeypatch):
    """The pipe's close waits for its connection's statement in flight instead of closing it underneath."""
    pipe = _pipe(glb)
    running, release = threading.Event(), threading.Event()
    real_run = db_connection_module._run_statement

    def slow_run(conn, sql, params, row_mode, max_rows, **kwargs):
        """Hold the statement until released."""
        running.set()
        assert release.wait(timeout=10)
        return real_run(conn, sql, params, row_mode, max_rows, **kwargs)

    # A statement holds the pipe's connection on one thread
    monkeypatch.setattr(db_connection_module, '_run_statement', slow_run)
    worker = threading.Thread(target=pipe.execute, args=({'sql': "INSERT INTO t (v) VALUES ('in flight')"},))
    worker.start()
    assert running.wait(timeout=10)

    # The connection's guard says when the close reaches it, so the check below runs after the close tried it
    guard = _WatchedLock(pipe._session.pipe_connection._lock)
    pipe._session.pipe_connection._lock = guard

    # The close on another thread reaches the guard and waits there for the statement
    closer = threading.Thread(target=pipe.endInstance)
    closer.start()
    assert guard.attempted.wait(timeout=10), 'the close never reached the connection guard'
    closer.join(timeout=0.2)
    assert closer.is_alive(), 'the close did not wait for the statement in flight'
    release.set()
    for thread in (worker, closer):
        thread.join(timeout=10)

    # The statement finished as a unit of its own, then the connection closed
    assert _committed(glb) == ['in flight']
    assert glb.connections.open == 0


def test_concurrent_tool_calls_on_one_pipe_run_one_at_a_time(glb, monkeypatch):
    """A pipe has one connection, so calls that arrive on it together take turns on it."""
    pipe = _pipe(glb)
    active, most = [0], [0]
    real_run = db_connection_module._run_statement

    def counting_run(conn, sql, params, row_mode, max_rows, **kwargs):
        """Record how many statements run on the pipe at once."""
        active[0] += 1
        most[0] = max(most[0], active[0])
        time.sleep(0.02)
        try:
            return real_run(conn, sql, params, row_mode, max_rows, **kwargs)
        finally:
            active[0] -= 1

    # Eight inserts on one pipe from eight threads
    monkeypatch.setattr(db_connection_module, '_run_statement', counting_run)
    threads = [
        threading.Thread(target=pipe.execute, args=({'sql': f"INSERT INTO t (v) VALUES ('{n}')"},)) for n in range(8)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    assert most[0] == 1
    assert sorted(_committed(glb)) == [str(n) for n in range(8)]
    pipe.endInstance()


# ---------------------------------------------------------------------------
# Two callers, one shared IGlobal
# ---------------------------------------------------------------------------


def test_two_pipes_on_one_shared_iglobal_have_their_own_connections_and_transactions(glb):
    """Two callers' pipes on one IGlobal: separate connections, separate transactions, neither sees the other's work.

    SQLite takes one writer at a time, so the two uncommitted writes come one after the other here; the live test
    below holds both at once on a server.
    """
    a, b = _pipe(glb), _pipe(glb)

    # Caller A writes inside a transaction; caller B, on its own connection, does not see it
    a.begin({})
    a.execute({'sql': "INSERT INTO t (v) VALUES ('from a')"})
    assert _values(b) == []
    assert a._session.pipe_connection._conn is not b._session.pipe_connection._conn
    assert (
        a._session.pipe_connection._conn.connection.dbapi_connection
        is not b._session.pipe_connection._conn.connection.dbapi_connection
    )

    # B begins its own transaction; A's rollback leaves it open
    b.begin({})
    a.rollback({})
    assert b._session.in_transaction and not a._session.in_transaction

    # B writes; A does not see the uncommitted row, then sees it once B commits
    b.execute({'sql': "INSERT INTO t (v) VALUES ('from b')"})
    assert _values(a) == []
    b.commit({})
    assert _values(a) == ['from b']
    assert _committed(glb) == ['from b']

    # Both pipes end; no connection of either remains
    a.endInstance()
    b.endInstance()
    assert glb.connections.open == 0


def test_nothing_per_caller_is_kept_on_the_iglobal(glb):
    """The IGlobal holds only what the configuration determines; every connection and transaction is a pipe's."""
    before = dict(vars(glb))

    # What beginGlobal leaves: settings, the engine (no pool), the reflection lock and the reflected schema
    assert set(before) - {'_path', '_url', '_config', 'connections'} == {
        'reflect_lock',
        'max_validation_attempts',
        'db_description',
        'allow_execute',
        'max_execute_rows',
        'database',
        'table',
        'engine',
        'db_schema',
        'schema',
    }
    assert isinstance(glb.engine.pool, NullPool)
    for gone in ('tx_registry', 'tx_max_sessions', 'tx_idle_timeout', 'POOL_SIZE', 'MAX_OVERFLOW'):
        assert not hasattr(glb, gone)

    # Two callers' pipes and a standalone call do transactional work (the standalone write first: SQLite takes
    # one writer at a time, and A's write stays uncommitted)
    a, b, s = _pipe(glb), _pipe(glb), _pipe(glb, opened=False)
    s.execute({'sql': "INSERT INTO t (v) VALUES ('s')"})
    a.begin({})
    a.execute({'sql': "INSERT INTO t (v) VALUES ('a')"})
    b.execute({'sql': 'SELECT count(*) FROM t'})
    b.begin({})

    # The IGlobal is exactly as it was: no attribute added, none replaced, nothing holding a connection
    assert vars(glb) == before
    assert not any(isinstance(value, (Connection, PipeConnection)) for value in vars(glb).values())
    assert isinstance(a._session.pipe_connection, PipeConnection) and a._session is not b._session

    # Clean up the open transactions with the pipes
    for pipe in (a, b, s):
        pipe.endInstance()
    assert glb.connections.open == 0


# ---------------------------------------------------------------------------
# A standalone tool call: its own binding, one committed unit
# ---------------------------------------------------------------------------


def test_a_standalone_call_auto_commits(glb):
    """A call without a pipe connects, runs as one committed unit, and its binding's end disconnects it."""
    call = _pipe(glb, opened=False)
    call.execute({'sql': "INSERT INTO t (v) VALUES ('standalone')"})

    # Committed before the binding even ends
    assert _committed(glb) == ['standalone']
    call.endInstance()
    assert glb.connections.open == 0


def test_a_standalone_write_that_overflows_rolls_back(glb):
    """The unit is all or nothing: an INSERT ... RETURNING over the row cap commits nothing."""
    glb.max_execute_rows = 0
    call = _pipe(glb, opened=False)
    with pytest.raises(RuntimeError, match='max_execute_rows=0'):
        call.execute({'sql': "INSERT INTO t (v) VALUES ('rollback_me') RETURNING v"})
    glb.max_execute_rows = 1000
    assert _committed(glb) == []
    call.endInstance()


def test_a_commit_the_database_refuses_leaves_the_pipe_usable(glb):
    """A standalone write whose commit fails reports the database's words; the pipe's next statement still runs."""
    # A child table whose key SQLite checks only at commit, with key checks on for every connection
    raw = sqlite3.connect(glb._path)
    raw.execute('CREATE TABLE parent (id INTEGER PRIMARY KEY)')
    raw.execute(
        'CREATE TABLE child (id INTEGER PRIMARY KEY, p INTEGER REFERENCES parent(id) DEFERRABLE INITIALLY DEFERRED)'
    )
    raw.commit()
    raw.close()
    event.listen(
        glb.engine, 'connect', lambda dbapi_connection, record: dbapi_connection.execute('PRAGMA foreign_keys = ON')
    )
    pipe = _pipe(glb)

    # The statement runs; its commit is refused, in the database's words
    with pytest.raises(RuntimeError, match='FOREIGN KEY constraint failed'):
        pipe.execute({'sql': 'INSERT INTO child (p) VALUES (99)'})

    # The next statement on the same pipe runs, and nothing of the refused write was kept
    assert pipe.execute({'sql': 'SELECT count(*) AS n FROM child'})['rows'] == [{'n': 0}]
    pipe.endInstance()
    assert glb.connections.open == 0


@pytest.mark.parametrize('tool', ['begin', 'commit', 'rollback'])
def test_transaction_tools_without_an_open_pipe_are_refused(glb, tool):
    """begin, commit and rollback on a binding that ends with the call are refused, and connect nothing."""
    call = _pipe(glb, opened=False)
    with pytest.raises(ValueError, match=f'{tool} needs an open pipe'):
        getattr(call, tool)({})
    assert glb.connections.opened == 0
    call.endInstance()


def test_an_instance_the_engine_wired_no_pipe_into_is_refused_too(glb):
    """With no binding at all (a bare fixture) there is no pipe to keep a transaction on."""
    call = _pipe(glb)
    call.instance = None
    with pytest.raises(ValueError, match='begin needs an open pipe'):
        call.begin({})


def test_commit_on_an_open_pipe_without_begin_is_refused(glb):
    """A commit with nothing begun says so, and costs no connection."""
    pipe = _pipe(glb)
    with pytest.raises(ValueError, match='No transaction is open on this pipe'):
        pipe.commit({})
    assert glb.connections.opened == 0


def test_the_allow_execute_gate_comes_first(glb):
    """With raw SQL off, every raw-SQL tool refuses before anything else is checked or connected."""
    glb.allow_execute = False
    pipe = _pipe(glb)
    for tool, args in (('execute', {'sql': 'SELECT 1'}), ('begin', {}), ('commit', {}), ('rollback', {})):
        with pytest.raises(ValueError, match='allow_execute'):
            getattr(pipe, tool)(args)
    assert glb.connections.opened == 0


@pytest.mark.parametrize(
    ('tool', 'args'),
    [
        ('execute', {'sql': 'SELECT 1', 'session_id': 'abc'}),
        ('begin', {'session_id': 'abc'}),
        ('commit', {'session_id': 'abc'}),
        ('rollback', {'session_id': 'abc'}),
    ],
)
def test_the_removed_session_id_is_refused_not_ignored(glb, tool, args):
    """An ignored session_id would auto-commit a statement its caller believed inside a transaction."""
    pipe = _pipe(glb)
    with pytest.raises(ValueError, match='"session_id" is no longer accepted'):
        getattr(pipe, tool)(args)
    assert glb.connections.opened == 0


# ---------------------------------------------------------------------------
# Connections: one per pipe, none left when it ends
# ---------------------------------------------------------------------------


def test_no_connection_remains_open_after_the_pipes_end(glb, monkeypatch):
    """Every path a pipe takes to the database uses its one connection, and the pipe's end closes it."""
    pipe = _pipe(glb)
    pipe._buildSQLQueryOnce = lambda question_text, *, limit, previous_sql, error: {
        'isValid': True,
        'query': 'SELECT v FROM t',
    }
    pipe.instance.getControllerNodeIds = lambda kind: ['llm_1']

    # Raw SQL in and out of a transaction, a generated query (EXPLAIN and the read), the insert lane
    pipe.execute({'sql': "INSERT INTO t (v) VALUES ('one')"})
    pipe.begin({})
    pipe.execute({'sql': "INSERT INTO t (v) VALUES ('two')"})
    pipe.commit({})
    assert pipe.get_data({'question': 'all values'})['rows'] == [{'v': 'one'}, {'v': 'two'}]
    answer = Answer()
    answer.setAnswer('[{"v": "three"}]')
    pipe.writeAnswers(answer)
    assert glb.connections.opened == 1, 'the pipe used one connection for all of it'

    # refresh_schema reads through a connection of its own, closed as soon as the walk ends
    pipe.refresh_schema({})
    assert glb.connections.open == 1

    # A standalone call next to it, then both end
    call = _pipe(glb, opened=False)
    call.execute({'sql': 'SELECT 1'})
    pipe.endInstance()
    call.endInstance()
    assert glb.connections.open == 0
    assert _committed(glb) == ['one', 'two', 'three']


def test_begin_global_closes_the_connection_it_reflected_through(tmp_path, monkeypatch):
    """The global's start opens one connection to reflect the schema and closes it before it returns."""
    counts = []
    real_create = db_global_base_module.create_engine

    def counted_create(url, **kwargs):
        """Build the engine and count its connections from the first one on."""
        engine = real_create(url, **kwargs)
        counts.append(_Connections(engine))
        return engine

    # The table to reflect, then the global, counted from its engine's creation
    path = tmp_path / 'begin.db'
    raw = sqlite3.connect(path)
    raw.execute('CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT)')
    raw.commit()
    raw.close()
    monkeypatch.setattr(db_global_base_module, 'create_engine', counted_create)
    glb = _SqliteGlobal(path)
    glb.beginGlobal()

    assert counts[0].opened == 1 and counts[0].open == 0
    assert 't' in glb.db_schema and set(glb.schema) == {'id', 'v'}


# ---------------------------------------------------------------------------
# The insert lanes join an open transaction; a generated query is refused inside one
# ---------------------------------------------------------------------------


def _generating(pipe, query):
    """Make ``pipe``'s LLM answer every question with ``query``, counting the questions it is asked.

    Args:
        pipe: The instance.
        query: The SQL the stand-in LLM writes.

    Returns:
        The list each question asked is appended to.
    """
    asked = []

    def answer(question_text, *, limit, previous_sql, error):
        """The stand-in LLM: record the question, then write the same query."""
        asked.append(question_text)
        return {'isValid': True, 'query': query}

    # The LLM is the one part not under test: it always writes the same query
    pipe._buildSQLQueryOnce = answer
    return asked


class _Lanes:
    """The engine side of a pipe's text and answers lanes, keeping what the node writes to them."""

    def __init__(self, pipe, lanes):
        """Wire ``lanes`` into ``pipe``'s engine side.

        Args:
            pipe: The instance.
            lanes: The lanes a listener is on.
        """
        # What each lane received, and the listeners the node asks about
        self.text, self.answers = [], []
        pipe.instance.getListeners = lambda: list(lanes)
        pipe.instance.writeText = self.text.append
        pipe.instance.writeAnswers = lambda answer: self.answers.append(answer.getJson())


def _question(text):
    """A Question carrying ``text``, as the questions lane delivers one.

    Args:
        text: The question.

    Returns:
        The Question.
    """
    # One question, nothing else on it
    question = Question()
    question.addQuestion(text)
    return question


def _answers(rows):
    """An Answer carrying ``rows`` as the JSON the insert lanes take.

    Args:
        rows: The rows.

    Returns:
        The Answer.
    """
    # The lanes read the answer's JSON back as the rows
    answer = Answer()
    answer.setAnswer(json.dumps(rows))
    return answer


class _Statements:
    """Every statement the engine sends, with whether SQLite had a transaction open when it was sent.

    A transaction's own commit and rollback go to the driver, not through a cursor, so they are recorded from
    the connection events as ``COMMIT`` and ``ROLLBACK``.
    """

    def __init__(self, engine):
        """Start recording.

        Args:
            engine: The engine to watch.
        """
        # Statements through a cursor, and the transactions' own ends through the connection events
        self.sent = []
        event.listen(engine, 'before_cursor_execute', self._before)
        event.listen(engine, 'commit', self._commit)
        event.listen(engine, 'rollback', self._rollback)

    def _before(self, conn, cursor, statement, parameters, context, executemany):
        """Record one statement and the driver's transaction state at that moment."""
        self.sent.append((statement.strip(), conn.connection.dbapi_connection.in_transaction))

    def _commit(self, conn):
        """Record a transaction's commit."""
        self.sent.append(('COMMIT', True))

    def _rollback(self, conn):
        """Record a transaction's rollback."""
        self.sent.append(('ROLLBACK', True))

    def texts(self):
        """The statements alone, in order."""
        return [statement for statement, _ in self.sent]


def _ask_get_data(pipe):
    """Ask the get_data tool for every value, raising its refusal when there is one.

    Args:
        pipe: The instance.
    """
    # The tool whose generated query reads and returns rows
    pipe.get_data({'question': 'all values'})


def _ask_get_sql(pipe):
    """Ask the get_sql tool for every value, raising its refusal when there is one.

    Args:
        pipe: The instance.
    """
    # The tool that only writes and plans the query
    pipe.get_sql({'question': 'all values'})


def _ask_the_lane_with_nowhere_to_write(pipe):
    """Ask on the questions lane of a pipe with no text or answers listener, which raises the refusal itself.

    Args:
        pipe: The instance.
    """
    # A table-only pipeline: the failure goes through the engine's error path, as the exception
    _Lanes(pipe, ['table'])
    pipe.writeQuestions(_question('all values'))


@pytest.mark.parametrize('transactional', [True, False], ids=['transactional', 'no-transactions'])
@pytest.mark.parametrize(
    'ask',
    [_ask_get_data, _ask_get_sql, _ask_the_lane_with_nowhere_to_write],
    ids=['get_data', 'get_sql', 'questions-lane'],
)
def test_a_generated_query_is_refused_inside_a_transaction(glb, ask, transactional):
    """Every generated-query entry point refuses while begin's transaction is open: no LLM call, no statement.

    The same on a database without transactions (ClickHouse), where begin opens none but the pipe is in one all
    the same, so no dialect lets a generated query run between begin and commit.
    """
    # A transaction holding one write, an LLM that would answer, and every statement the engine sends recorded
    pipe = _pipe(glb, transactional=transactional)
    asked = _generating(pipe, 'SELECT v FROM t')
    pipe.begin({})
    pipe.execute({'sql': "INSERT INTO t (v) VALUES ('held')"})
    statements = _Statements(glb.engine)

    # The entry point is refused in the base's one wording, before the LLM is asked or anything is sent
    with pytest.raises(GeneratedQueryInTransactionError) as refused:
        ask(pipe)
    assert str(refused.value) == GENERATED_QUERY_IN_TRANSACTION
    assert asked == [] and statements.sent == []

    # The transaction is the caller's as it was; with transactions, nobody else sees its write
    assert pipe._session.in_transaction and _values(pipe) == ['held']
    if transactional:
        assert _committed(glb) == []
    pipe.rollback({})
    pipe.endInstance()


def test_the_questions_lane_writes_the_refusal_to_its_lanes(glb):
    """A questions lane with listeners gets the refusal on text and as an answers-lane error, never a query result."""
    # A transaction open on a pipe whose text and answers lanes are wired
    pipe = _pipe(glb)
    asked = _generating(pipe, 'SELECT v FROM t')
    lanes = _Lanes(pipe, ['text', 'answers'])
    pipe.begin({})

    # The question is answered with the refusal on both lanes, and the LLM is never asked
    pipe.writeQuestions(_question('all values'))
    assert lanes.text == [GENERATED_QUERY_IN_TRANSACTION]
    assert lanes.answers == [{'error': GENERATED_QUERY_IN_TRANSACTION}]
    assert asked == []
    pipe.rollback({})
    pipe.endInstance()


@pytest.mark.parametrize(
    'step',
    [lambda pipe: pipe._explain('SELECT v FROM t'), lambda pipe: pipe._executeSQLQuery('SELECT v FROM t')],
    ids=['plan', 'query'],
)
def test_the_plan_and_the_query_refuse_a_transaction_that_opened_after_the_question(glb, step):
    """A begin that lands after the question was taken still keeps its plan and its query out of the transaction.

    The check runs under the pipe connection's lock, before the connection is touched, so nothing is sent and the
    caller's transaction, with its write, is as it was.
    """
    # A transaction holding a write, opened as though after the question passed the entry check
    pipe = _pipe(glb)
    pipe.begin({})
    pipe.execute({'sql': "INSERT INTO t (v) VALUES ('held')"})
    statements = _Statements(glb.engine)

    # The step is refused in the same words and sends nothing
    with pytest.raises(GeneratedQueryInTransactionError, match='cannot run inside a transaction'):
        step(pipe)
    assert statements.sent == []

    # The transaction still holds its write and takes more
    pipe.execute({'sql': "INSERT INTO t (v) VALUES ('also')"})
    assert _values(pipe) == ['held', 'also'] and _committed(glb) == []
    pipe.rollback({})
    pipe.endInstance()


@pytest.mark.parametrize('end', ['commit', 'rollback'])
def test_after_commit_or_rollback_a_generated_query_runs_again_read_only(glb, end):
    """Once the transaction ends, the generated query runs as it does on any pipe without one: read-only."""
    # A transaction that refuses a question, then ends
    pipe = _pipe(glb)
    asked = _generating(pipe, 'SELECT v FROM t ORDER BY id')
    pipe.begin({})
    pipe.execute({'sql': "INSERT INTO t (v) VALUES ('written')"})
    with pytest.raises(GeneratedQueryInTransactionError):
        pipe.get_data({'question': 'all values'})
    getattr(pipe, end)({})

    # The same question runs now, and reads what the end left committed
    expected = [{'v': 'written'}] if end == 'commit' else []
    assert pipe.get_data({'question': 'all values'})['rows'] == expected
    assert asked == ['all values']

    # Still read-only: a generated write fails as a query, and nothing of it stays
    assert pipe._executeSQLQuery('DELETE FROM t') is None
    assert _committed(glb) == [row['v'] for row in expected]
    pipe.endInstance()


def test_direct_sql_and_the_insert_lanes_still_join_the_transaction(glb):
    """A refused generated query changes nothing for the SQL the caller writes or for the insert lanes."""
    # A transaction that has just refused a generated query
    pipe = _pipe(glb)
    _generating(pipe, 'SELECT v FROM t')
    pipe.begin({})
    with pytest.raises(GeneratedQueryInTransactionError):
        pipe.get_sql({'question': 'all values'})

    # A statement and a lane batch both run inside it: visible on the pipe, committed nowhere
    pipe.execute({'sql': "INSERT INTO t (v) VALUES ('direct')"})
    pipe.writeAnswers(_answers([{'v': 'lane'}]))
    assert _values(pipe) == ['direct', 'lane'] and _committed(glb) == []

    # And they commit together with it
    pipe.commit({})
    assert _committed(glb) == ['direct', 'lane']
    pipe.endInstance()


def test_a_joined_read_that_fails_rolls_back_only_its_own_savepoint(glb):
    """The insert lane's reads run in a savepoint nested in the caller's real transaction; a failed one undoes itself alone."""
    # A write the transaction holds, every statement after it recorded
    pipe = _pipe(glb)
    pipe.begin({})
    pipe.execute({'sql': "INSERT INTO t (v) VALUES ('before')"})
    statements = _Statements(glb.engine)

    # A read the database refuses, inside the transaction
    with pytest.raises(DBAPIError, match='missing_column'):
        with pipe._session.pipe_connection.discarded() as conn:
            conn.execute(text('SELECT missing_column FROM t'))

    # It ran between a savepoint and the rollback to it, then the savepoint was released; nothing ended the
    # transaction, and SQLite was already in it when the savepoint was taken
    sent = statements.texts()
    name = sent[0].split()[-1]
    assert sent[0].startswith('SAVEPOINT') and statements.sent[0][1]
    assert sent[-2:] == [f'ROLLBACK TO SAVEPOINT {name}', f'RELEASE SAVEPOINT {name}']
    assert not [statement for statement in sent if statement in ('COMMIT', 'ROLLBACK')]

    # The transaction is usable and holds the earlier write; a later one joins it and both commit together
    pipe.execute({'sql': "INSERT INTO t (v) VALUES ('after')"})
    assert _values(pipe) == ['before', 'after'] and _committed(glb) == []
    pipe.commit({})
    assert _committed(glb) == ['before', 'after']
    pipe.endInstance()


def test_a_lane_batch_that_is_the_transactions_first_write_goes_with_its_rollback(glb):
    """On the base's SQLite engine a begin opens the transaction at once, so a batch written first nests in it.

    Left to the sqlite3 driver, nothing would be open until the first write: the batch's savepoint would open a
    transaction of its own, and its release would commit the rows out of the reach of the caller's rollback.
    """
    # A begin, then the lane's batch as the transaction's first write
    pipe = _pipe(glb)
    pipe.begin({})
    pipe.writeAnswers(_answers([{'v': 'lane'}]))

    # Visible inside, committed nowhere, and gone with the rollback
    assert _values(pipe) == ['lane'] and _committed(glb) == []
    pipe.rollback({})
    assert _committed(glb) == []
    pipe.endInstance()


def test_the_insert_lanes_rows_are_part_of_the_transaction_and_go_with_its_rollback(glb):
    """The answers lane writes into the open transaction: visible inside, committed nowhere, gone on rollback."""
    # A transaction holding one write, then a batch through the answers lane
    pipe = _pipe(glb)
    pipe.begin({})
    pipe.execute({'sql': "INSERT INTO t (v) VALUES ('first')"})
    pipe.writeAnswers(_answers([{'v': 'lane-1'}, {'v': 'lane-2'}]))

    # The transaction holds the batch beside its own write; the rollback takes all of it
    assert _values(pipe) == ['first', 'lane-1', 'lane-2'] and _committed(glb) == []
    pipe.rollback({})
    assert _values(pipe) == [] and _committed(glb) == []
    pipe.endInstance()


def test_a_refused_insert_batch_inside_a_transaction_undoes_only_itself(glb, monkeypatch):
    """A row the database refuses rolls the batch back to its savepoint; the caller's earlier write stays."""
    # The lane's logged errors, and a transaction holding the row with key 1
    errors = []
    monkeypatch.setattr('ai.common.database.db_instance_base.error', errors.append)
    pipe = _pipe(glb)
    pipe.begin({})
    pipe.execute({'sql': "INSERT INTO t (id, v) VALUES (1, 'earlier')"})

    # The second row repeats the key: the whole batch is undone, the first row of it included, and the lane says so
    with pytest.raises(RuntimeError, match='UNIQUE constraint failed'):
        pipe.writeAnswers(_answers([{'id': 2, 'v': 'batch'}, {'id': 1, 'v': 'duplicate'}]))

    # The database's words are logged; the transaction is usable and holds its own write alone
    assert any('UNIQUE constraint failed' in message for message in errors)
    assert _values(pipe) == ['earlier'] and pipe._session.in_transaction
    pipe.commit({})
    assert _committed(glb) == ['earlier']
    pipe.endInstance()


def test_a_refused_insert_batch_outside_a_transaction_fails_the_lane(glb):
    """Outside a transaction a refused batch fails the lane with the database's sentence; nothing of it is kept."""
    pipe = _pipe(glb)
    pipe.execute({'sql': "INSERT INTO t (id, v) VALUES (1, 'kept')"})

    with pytest.raises(RuntimeError, match='Insert into "t" failed: .*UNIQUE constraint failed'):
        pipe.writeAnswers(_answers([{'id': 2, 'v': 'batch'}, {'id': 1, 'v': 'duplicate'}]))
    with pytest.raises(RuntimeError, match='Insert into "t" failed: .*UNIQUE constraint failed'):
        pipe.writeTable('| id | v |\n| --- | --- |\n| 1 | again |\n')

    assert _committed(glb) == ['kept']
    pipe.endInstance()


def test_a_connect_that_fails_fails_the_lane_and_its_text_stays_in_the_log(glb, monkeypatch):
    """A connect that fails fails the lane in a fixed sentence; the driver's text is logged, not raised."""
    errors = []
    monkeypatch.setattr('ai.common.database.db_instance_base.error', errors.append)
    pipe = _pipe(glb)
    # The database is gone when the lane connects: a directory stands where SQLite's file was
    glb._path.unlink()
    glb._path.mkdir()

    with pytest.raises(RuntimeError, match='Insert into "t" failed') as failed:
        pipe.writeAnswers(_answers([{'v': 'x'}]))

    # SQLite's own words for the failed connect are logged and are no part of what the caller gets
    driver_text = 'unable to open database file'
    assert any(driver_text in message for message in errors)
    assert driver_text not in str(failed.value)
    assert failed.value.__cause__ is None and failed.value.__suppress_context__
    monkeypatch.undo()
    pipe.endInstance()


def test_a_table_the_lane_creates_inside_a_transaction_is_the_transactions(tmp_path):
    """Created inside the transaction (SQLite's DDL is transactional), never published, gone with the rollback."""
    # A node configured for a table the database does not have yet
    path = tmp_path / 'fresh.db'
    sqlite3.connect(path).close()
    glb = _SqliteGlobal(path, table='fresh')
    glb.beginGlobal()
    pipe = _pipe(glb)

    # The first batch arrives inside a transaction
    pipe.begin({})
    pipe.writeAnswers(_answers([{'v': 'in the new table'}]))

    # The transaction sees the table and its row; the shared column map names nothing of it
    assert pipe.execute({'sql': 'SELECT v FROM fresh'})['rows'] == [{'v': 'in the new table'}]
    assert glb.schema == {}

    # The rollback takes the table with it
    pipe.rollback({})
    with pytest.raises(RuntimeError, match='no such table: fresh'):
        pipe.execute({'sql': 'SELECT v FROM fresh'})
    pipe.endInstance()


def test_where_ddl_would_commit_the_transaction_the_table_is_created_on_a_connection_of_its_own(glb, monkeypatch):
    """On MySQL a CREATE TABLE commits the open transaction, so the lane creates it elsewhere and publishes its map."""
    # A transaction holding a write, and the connections the DDL stand-in is handed
    pipe = _pipe(glb)
    pipe.begin({})
    pipe.execute({'sql': "INSERT INTO t (v) VALUES ('caller')"})
    handed = []

    def create(conn, table, sample):
        """The DDL stand-in: record the connection it was handed, and the map the table would have."""
        handed.append(conn)
        return {'v': ('TEXT', '')}

    # The table reads as missing until it is created, on a database whose DDL ends transactions
    missing = iter([False])
    monkeypatch.setattr(glb, '_ddl_ends_transaction', lambda conn: True)
    monkeypatch.setattr(glb, '_tableExists', lambda conn, table: next(missing, True))
    monkeypatch.setattr(glb, '_createTableFromData', create)
    pipe.writeAnswers(_answers([{'v': 'lane'}]))

    # Not the pipe's connection; the committed table's map is published; the rows joined the transaction
    assert len(handed) == 1 and handed[0] is not pipe._session.pipe_connection._conn
    assert glb.schema == {'v': ('TEXT', '')}
    assert _values(pipe) == ['caller', 'lane'] and _committed(glb) == []
    pipe.endInstance()


@pytest.mark.parametrize('in_transaction', [False, True], ids=['unit', 'transaction'])
def test_a_table_another_pipe_created_after_the_lane_looked_takes_the_batch(tmp_path, monkeypatch, in_transaction):
    """The lane found no table, and another pipe created it before the lane's CREATE TABLE: the batch goes in.

    The CREATE fails because the table exists. The batch reads that table's columns and binds them, one its first
    row lacks included, and publishes no map of its own, since it created nothing.
    """
    # A node whose table was missing at its start, created since by another pipe with a column of its own
    path = tmp_path / 'fresh.db'
    sqlite3.connect(path).close()
    glb = _SqliteGlobal(path, table='fresh')
    glb.beginGlobal()
    raw = sqlite3.connect(path)
    raw.execute('CREATE TABLE fresh (id INTEGER PRIMARY KEY, v TEXT, size INTEGER)')
    raw.commit()
    raw.close()

    # The lane's look ran before that creation: it reads the table as missing, once
    looks = []
    real_exists = glb._tableExists

    def looked_too_early(conn, table):
        """Answer the lane's first look as missing, and every later one as the database does."""
        looks.append(table)
        return len(looks) > 1 and real_exists(conn, table)

    monkeypatch.setattr(glb, '_tableExists', looked_too_early)
    pipe = _pipe(glb)
    if in_transaction:
        pipe.begin({})
    pipe._insertData([{'v': 'a'}, {'v': 'b', 'size': 7}])

    # Both rows are in, the second with its size, and the shared map is still the one the node started with
    assert pipe.execute({'sql': 'SELECT v, size FROM fresh ORDER BY id'})['rows'] == [
        {'v': 'a', 'size': None},
        {'v': 'b', 'size': 7},
    ]
    assert glb.schema == {}
    if in_transaction:
        pipe.commit({})
    pipe.endInstance()


def test_a_table_that_could_not_be_created_fails_the_batch(tmp_path, monkeypatch):
    """A CREATE TABLE that created nothing, with the table still missing after it, fails the batch."""
    # A node whose table is missing, and a DDL that creates nothing
    path = tmp_path / 'fresh.db'
    sqlite3.connect(path).close()
    glb = _SqliteGlobal(path, table='fresh')
    glb.beginGlobal()
    monkeypatch.setattr(glb, '_createTableFromData', lambda conn, table, items: None)
    pipe = _pipe(glb)

    # The batch fails, naming the table
    with pytest.raises(RuntimeError, match='"fresh" does not exist and could not be created'):
        pipe._insertData([{'v': 'a'}])
    pipe.endInstance()


def test_an_aborted_transaction_refuses_the_insert_lanes_batch_in_its_own_words(glb, monkeypatch):
    """PostgreSQL refuses every statement of an aborted transaction: the lane's batch is refused saying how to recover."""
    # The lane's logged errors, and a transaction the driver reports aborted, as psycopg does after a failed statement
    errors = []
    monkeypatch.setattr('ai.common.database.db_instance_base.error', errors.append)
    pipe = _pipe(glb)
    pipe.begin({})
    monkeypatch.setattr(db_connection_module, '_transaction_aborted', lambda conn: True)

    # The batch never runs: the lane raises the refusal, which names the way out, and logs it
    with pytest.raises(TransactionAbortedError, match='roll it back'):
        pipe.writeAnswers(_answers([{'v': 'lane'}]))
    assert any('roll it back' in message for message in errors)
    monkeypatch.undo()
    pipe.rollback({})
    assert _committed(glb) == []
    pipe.endInstance()


def test_a_joined_read_whose_savepoint_rollback_fails_fails_itself(glb, monkeypatch):
    """The rollback to the read's savepoint fails: the connection goes, and the read says so instead of answering."""
    # A transaction holding a write, and savepoint rollbacks that fail
    pipe = _pipe(glb)
    pipe.begin({})
    pipe.execute({'sql': "INSERT INTO t (v) VALUES ('lost')"})

    def failing_rollback(self):
        """A savepoint rollback the database never answers."""
        raise RuntimeError('the database went away')

    monkeypatch.setattr(NestedTransaction, 'rollback', failing_rollback)

    # The read, as the insert lane makes one inside the transaction, is not answered
    with pytest.raises(RuntimeError, match='connection to the database was lost'):
        with pipe._session.pipe_connection.discarded() as conn:
            conn.execute(text('SELECT v FROM t'))

    # The pipe's next call reports the transaction lost as well
    monkeypatch.undo()
    with pytest.raises(RuntimeError, match='connection to the database was lost'):
        pipe.execute({'sql': 'SELECT 1'})
    assert _committed(glb) == []
    pipe.endInstance()


def test_a_lane_batch_binds_a_column_the_open_transaction_added(glb):
    """A column added inside the transaction is in no shared map: the batch binds it from what the transaction sees."""
    # The shared map is built (committed state: id and v), then the transaction adds a column
    pipe = _pipe(glb)
    assert set(glb.schema) == {'id', 'v'}
    pipe.begin({})
    pipe.execute({'sql': 'ALTER TABLE t ADD COLUMN size INTEGER'})

    # The lane's row carries the new column; its value is bound, and the shared map still names committed columns only
    pipe.writeAnswers(_answers([{'v': 'a', 'size': 7}]))
    assert pipe.execute({'sql': 'SELECT v, size FROM t'})['rows'] == [{'v': 'a', 'size': 7}]
    assert set(glb.schema) == {'id', 'v'}
    pipe.commit({})
    pipe.endInstance()


def _begin_before_first(monkeypatch, pipe, method, *statements):
    """Make the caller's begin (and ``statements``) land on the pipe just before the lane's first ``method`` scope.

    The begin stands for another tool call on the same pipe, arriving between the lane's start and the scope in
    which it acts on whether a transaction is open: the window a read taken outside that scope would miss. It runs
    on the batch's own thread, which the pipe's reentrant lock lets in; a call from another thread waits for the
    whole batch (``test_a_call_on_the_pipe_waits_for_the_whole_insert_batch``), so this keeps each scope's own
    read of the transaction honest rather than showing an interleaving another thread could reach.

    Args:
        monkeypatch: pytest's monkeypatch.
        pipe: The instance.
        method: The ``PipeConnection`` scope the lane enters (``'work'`` or ``'discarded'``).
        *statements: SQL the transaction runs right after its begin.
    """
    real = getattr(PipeConnection, method)
    began = []

    @contextmanager
    def begin_first(self):
        """The lane's scope, with the caller's begin and its statements arriving just before the first one."""
        # Step 1: the first scope only: the caller's calls land before the lane's work takes the pipe's lock
        if not began:
            began.append(True)
            pipe.begin({})
            for sql in statements:
                pipe.execute({'sql': sql})
        # Step 2: the lane's own scope, as it would have run
        with real(self) as conn:
            yield conn

    monkeypatch.setattr(PipeConnection, method, begin_first)


def test_a_begin_landing_before_the_lanes_column_read_keeps_the_transactions_columns_out_of_the_shared_map(
    glb, monkeypatch
):
    """The lane reads the columns itself (the shared map is empty); a transaction that added one opened just before.

    The read sees the transaction it runs in, so it binds the new column for this batch and publishes nothing: the
    column exists only in the transaction, and the shared map is committed state for every caller.
    """
    # An empty shared map (a refresh that found no table leaves it so), and a begin with an ALTER TABLE just ahead
    pipe = _pipe(glb)
    glb.schema = {}
    _begin_before_first(monkeypatch, pipe, 'discarded', 'ALTER TABLE t ADD COLUMN size INTEGER')

    pipe.writeAnswers(_answers([{'v': 'a', 'size': 7}]))

    # The batch bound the transaction's column; the shared map names nothing the transaction alone sees
    assert pipe.execute({'sql': 'SELECT v, size FROM t'})['rows'] == [{'v': 'a', 'size': 7}]
    assert 'size' not in glb.schema
    pipe.rollback({})
    pipe.endInstance()


def test_a_begin_landing_before_the_lanes_table_creation_keeps_the_new_table_the_transactions(tmp_path, monkeypatch):
    """A table the lane creates after a begin landed is created in that transaction and never published."""
    # A node configured for a table the database does not have, and a begin just ahead of the lane's work
    path = tmp_path / 'fresh.db'
    sqlite3.connect(path).close()
    glb = _SqliteGlobal(path, table='fresh')
    glb.beginGlobal()
    pipe = _pipe(glb)
    _begin_before_first(monkeypatch, pipe, 'work')

    pipe.writeAnswers(_answers([{'v': 'in the new table'}]))

    # The transaction holds the table and its row; the shared map names neither, and the rollback takes both
    assert pipe.execute({'sql': 'SELECT v FROM fresh'})['rows'] == [{'v': 'in the new table'}]
    assert glb.schema == {}
    pipe.rollback({})
    with pytest.raises(RuntimeError, match='no such table: fresh'):
        pipe.execute({'sql': 'SELECT v FROM fresh'})
    pipe.endInstance()


def test_a_call_on_the_pipe_waits_for_the_whole_insert_batch(glb, monkeypatch):
    """A begin and an ALTER TABLE from another call on the pipe land after the lane's batch, never between its steps.

    The batch is stopped between two of its scopes: the reflection its INSERT is built from has ended, and the
    INSERT's scope has not begun, so no scope holds the pipe's lock and only the batch's hold on the pipe keeps
    another call out. Another thread cannot take the lock there. Were the other call let in, the INSERT would join a
    transaction whose table has a column the batch never read; it waits for the batch instead, which commits as the
    unit it began as.
    """
    # The lane's scopes, and another call on the same pipe sent from another thread between two of them
    pipe = _pipe(glb)
    real_work = PipeConnection.work
    works, free, caller = [], [], []

    def other_call():
        """Another tool call on the same pipe: a begin, then a column added in its transaction."""
        pipe.begin({})
        pipe.execute({'sql': 'ALTER TABLE t ADD COLUMN size INTEGER'})

    def try_the_lock():
        """Take the pipe's lock without waiting, as another call would, and let it go at once if that worked."""
        # Record whether the lock was free, and leave it as it was found
        lock = pipe._session.pipe_connection._lock
        free.append(lock.acquire(blocking=False))
        if free[-1]:
            lock.release()

    @contextmanager
    def work_after_the_gap(self):
        """The lane's work; before the INSERT's scope (the batch's second), the gap after the reflection is tried."""
        # Step 1: the table check took the first scope; before the INSERT's, another thread tries the lock
        works.append(True)
        if len(works) == 2:
            probe = threading.Thread(target=try_the_lock)
            probe.start()
            probe.join(timeout=10)
            # Step 2: the other call starts, and is seen waiting on the pipe before the batch goes on
            guard = _WatchedLock(pipe._session.pipe_connection._lock)
            pipe._session.pipe_connection._lock = guard
            caller.append(threading.Thread(target=other_call))
            caller[0].start()
            assert guard.attempted.wait(timeout=10), 'the other call never reached the pipe'
        # Step 3: the work as the lane runs it
        with real_work(self) as conn:
            yield conn

    monkeypatch.setattr(PipeConnection, 'work', work_after_the_gap)
    pipe._insertData([{'v': 'a', 'size': 7}])
    caller[0].join(timeout=10)

    # The lock was held between the scopes; the batch committed by itself, before the begin; the column came after
    assert free == [False]
    assert not caller[0].is_alive()
    assert _committed(glb) == ['a']
    assert pipe._session.in_transaction
    assert pipe.execute({'sql': 'SELECT v, size FROM t'})['rows'] == [{'v': 'a', 'size': None}]
    pipe.rollback({})
    pipe.endInstance()


def test_a_map_published_after_the_lanes_create_table_is_not_replaced_by_its_own(tmp_path, monkeypatch):
    """Another caller adds a column and refreshes after the lane's CREATE TABLE committed: its column is bound.

    The auto-create takes its columns from the batch's first row and publishes its map only over the one published
    before its DDL; over any other it empties the map, and the batch rebuilds it from the table, so the batch binds
    the column the refresh found, which a later row carries, instead of dropping that row's value.
    """
    # A node configured for a table the database does not have yet, and another caller's pipe on it
    path = tmp_path / 'fresh.db'
    sqlite3.connect(path).close()
    glb = _SqliteGlobal(path, table='fresh')
    glb.beginGlobal()
    pipe, other = _pipe(glb), _pipe(glb)
    real_work = PipeConnection.work
    altered = []

    @contextmanager
    def work_then_alter(self):
        """The lane's work; once the table's creation has committed, the other caller adds a column and refreshes."""
        # Step 1: the work as the lane runs it
        with real_work(self) as conn:
            yield conn
        # Step 2: after the first work only, the creation's, before its map is published
        if not altered:
            altered.append(True)
            other.execute({'sql': 'ALTER TABLE fresh ADD COLUMN size INTEGER'})
            other.refresh_schema({})

    monkeypatch.setattr(PipeConnection, 'work', work_then_alter)
    pipe._insertData([{'v': 'a'}, {'v': 'b', 'size': 7}])

    # The refresh's map stayed, so the batch bound the column it names
    assert altered and set(glb.schema) == {'id', 'v', 'size'}
    assert pipe.execute({'sql': 'SELECT v, size FROM fresh ORDER BY id'})['rows'] == [
        {'v': 'a', 'size': None},
        {'v': 'b', 'size': 7},
    ]
    pipe.endInstance()
    other.endInstance()


def test_a_map_of_the_dropped_table_published_after_the_lanes_create_table_is_not_kept(tmp_path, monkeypatch):
    """A refresh that walked the table before it was dropped publishes after the lane created it again: not kept.

    The refresh's map names the old table's columns and lacks a column of the new one. The lane cannot tell it from
    a newer read, so it empties the map instead of keeping it, and the batch rebuilds it from the table it created:
    the row's value for the new column is bound, and the shared map names it.
    """
    # A node configured for a table the database does not have (dropped), and the work that creates it
    path = tmp_path / 'fresh.db'
    sqlite3.connect(path).close()
    glb = _SqliteGlobal(path, table='fresh')
    glb.beginGlobal()
    pipe = _pipe(glb)
    real_work = PipeConnection.work
    published = []

    @contextmanager
    def work_then_publish_the_old_table(self):
        """The lane's work; once the creation has committed, a refresh publishes the dropped table's columns."""
        # Step 1: the work as the lane runs it
        with real_work(self) as conn:
            yield conn
        # Step 2: after the first work only, the creation's, before the lane publishes its own map
        if not published:
            published.append(True)
            glb.schema = {'id': ('INTEGER', ''), 'v': ('TEXT', '')}

    monkeypatch.setattr(PipeConnection, 'work', work_then_publish_the_old_table)
    pipe._insertData([{'v': 'a', 'size': 7}])

    # The new column was bound, and the shared map is the created table's
    assert published and set(glb.schema) == {'id', 'v', 'size'}
    assert pipe.execute({'sql': 'SELECT v, size FROM fresh'})['rows'] == [{'v': 'a', 'size': 7}]
    pipe.endInstance()


def test_begin_names_the_node_that_holds_the_transaction(glb):
    """The answer to begin carries the node's id as the engine's dispatch matches it, so a caller can pin the transaction."""
    # A pipe whose node the engine names db_1
    pipe = _pipe(glb)
    pipe.instance.pipeType = SimpleNamespace(id='db_1')

    assert pipe.begin({}) == {'ok': True, 'nodeId': 'db_1'}
    pipe.rollback({})
    pipe.endInstance()


def test_outside_a_transaction_the_generated_queries_and_lanes_run_as_units(glb):
    """With no transaction open nothing changed: each read and each batch is a unit of its own."""
    pipe = _pipe(glb)
    _generating(pipe, 'SELECT v FROM t')

    # The batch commits by itself, the reads see committed rows, and no transaction is left open
    pipe.writeAnswers(_answers([{'v': 'lane'}]))
    assert _committed(glb) == ['lane']
    assert pipe.get_sql({'question': 'all values'}) == {'sql': 'SELECT v FROM t', 'valid': True}
    assert pipe.get_data({'question': 'all values'})['rows'] == [{'v': 'lane'}]
    assert not pipe._session.in_transaction
    pipe.endInstance()


# ---------------------------------------------------------------------------
# The shared schema: one refresh at a time, never half-built
# ---------------------------------------------------------------------------


def test_concurrent_schema_refresh_is_safe(glb, monkeypatch):
    """Refreshes from several callers' pipes run one at a time, and a reader only ever holds a whole schema."""
    setup = _pipe(glb, opened=False)
    for n in range(4):
        setup.execute({'sql': f'CREATE TABLE w{n} (a INTEGER, b TEXT, c TEXT)'})
    setup.endInstance()

    walking, most, seen = [0], [0], {}
    real_walk = DatabaseGlobalBase._getDatabaseSchema

    def counting_walk(self, conn):
        """Record how many walks run at once, slowly enough for them to overlap if they could."""
        walking[0] += 1
        most[0] = max(most[0], walking[0])
        time.sleep(0.02)
        try:
            return real_walk(self, conn)
        finally:
            walking[0] -= 1

    # Eight refreshes from four callers' pipes, while a reader samples the published schema
    monkeypatch.setattr(DatabaseGlobalBase, '_getDatabaseSchema', counting_walk)
    pipes = [_pipe(glb) for _ in range(4)]
    stop = threading.Event()

    def read():
        """Sample the published map until the refreshes are done, keeping each distinct map once."""
        while not stop.is_set():
            schema = glb.db_schema
            seen[id(schema)] = schema
            time.sleep(0.0005)

    reader = threading.Thread(target=read)
    reader.start()
    threads = [threading.Thread(target=pipes[n % 4].refresh_schema, args=({},)) for n in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    stop.set()
    reader.join(timeout=10)

    # One walk at a time; every map a reader saw was whole: the start-up one, or one with every table complete
    assert most[0] == 1
    startup_tables = {'t'}
    full_tables = {'t', 'w0', 'w1', 'w2', 'w3'}
    assert seen, 'the reader sampled nothing'
    for schema in seen.values():
        assert set(schema) in (startup_tables, full_tables)
        for name in set(schema) - {'t'}:
            assert [column for column, _type in schema[name]['columns']] == ['a', 'b', 'c']
    assert set(glb.db_schema) == full_tables
    assert glb.connections.open == 0


def test_a_refresh_in_progress_leaves_the_old_schema_published(glb, monkeypatch):
    """While a walk is under way, readers keep the previous map object; the new one appears whole, in one assignment."""
    pipe = _pipe(glb)
    pipe.execute({'sql': 'CREATE TABLE later (x INTEGER)'})
    before = glb.db_schema
    entered, release = threading.Event(), threading.Event()
    real_walk = DatabaseGlobalBase._getDatabaseSchema

    def paused_walk(self, conn):
        """Walk, then hold the result back until released."""
        result = real_walk(self, conn)
        entered.set()
        assert release.wait(timeout=10)
        return result

    # The refresh is held after its walk, before it publishes
    monkeypatch.setattr(DatabaseGlobalBase, '_getDatabaseSchema', paused_walk)
    refresher = threading.Thread(target=pipe.refresh_schema, args=({},))
    refresher.start()
    assert entered.wait(timeout=10)
    assert glb.db_schema is before and 'later' not in glb.db_schema

    # Released, it publishes the whole new map
    release.set()
    refresher.join(timeout=10)
    assert glb.db_schema is not before and 'later' in glb.db_schema
    pipe.endInstance()


def test_a_refresh_leaves_another_callers_open_transaction_alone(glb):
    """The walk runs on a connection of its own: a refresh from one caller neither joins nor ends another's transaction.

    (SQLite commits DDL as it runs, so the uncommitted work here is a row; on PostgreSQL the same separation is what
    keeps a caller's uncommitted CREATE TABLE out of the schema every caller shares.)
    """
    a, b = _pipe(glb), _pipe(glb)

    # Caller A inserts in an open transaction; caller B's refresh reads only what is committed
    a.begin({})
    a.execute({'sql': "INSERT INTO t (v) VALUES ('uncommitted')"})
    refreshed = b.refresh_schema({})
    assert 't' in refreshed['tables']
    assert _committed(glb) == []

    # A's transaction was never touched by the refresh
    assert a._session.in_transaction
    a.rollback({})
    a.endInstance()
    b.endInstance()


# ---------------------------------------------------------------------------
# One error contract inside a transaction and outside one
# ---------------------------------------------------------------------------


class _FakeDriverError(Exception):
    """Stand-in for a DBAPI driver exception (psycopg2 / pymysql shapes)."""


def _postgres_duplicate_key():
    """A psycopg2-shaped unique violation, wrapped as SQLAlchemy would wrap it."""
    orig = _FakeDriverError(
        'duplicate key value violates unique constraint "users_email_key"\n'
        'DETAIL:  Key (email)=(ada@example.com) already exists.\n'
    )
    orig.diag = SimpleNamespace(message_primary='duplicate key value violates unique constraint "users_email_key"')
    orig.pgcode = '23505'
    return DBAPIError.instance(
        'INSERT INTO users (email) VALUES (%(email)s)', {'email': 'ada@example.com'}, orig, dbapi_base_err=Exception
    )


def _mysql_duplicate_entry():
    """A pymysql-shaped duplicate entry, wrapped as SQLAlchemy would wrap it."""
    orig = _FakeDriverError(1062, "Duplicate entry 'ada@example.com' for key 'users.email'")
    return DBAPIError.instance(
        'INSERT INTO users (email) VALUES (%s)', ('ada@example.com',), orig, dbapi_base_err=Exception
    )


class _StandInServerException(Exception):
    """Stand-in for clickhouse_driver.errors.ServerException."""

    def __init__(self, code, message, trailer=''):
        """Carry the driver's code and message."""
        super().__init__(message)
        self.code = code
        self.message = message
        self._trailer = trailer

    def __str__(self):
        """Render the driver's ``Code: N.`` form, stack trace included."""
        return f'Code: {self.code}.\n{self.message}{self._trailer}. Stack trace:\n\n0. DB::Exception::Exception(...)\n'


class _StandInDatabaseException(Exception):
    """Stand-in for clickhouse_sqlalchemy.exceptions.DatabaseException: not a SQLAlchemyError, the driver's on .orig."""

    def __init__(self, orig):
        """Wrap the driver error."""
        super().__init__(orig)
        self.orig = orig

    def __str__(self):
        """Prefix the wrapped driver error, as the real class does."""
        return f'Orig exception: {self.orig}'


def _clickhouse_syntax_error():
    """A ClickHouse syntax error, wrapped the way its connector wraps one."""
    return _StandInDatabaseException(
        _StandInServerException(62, 'Syntax error', trailer=": failed at position 21 ('hunter2') (line 1, col 21)")
    )


@pytest.mark.parametrize(
    ('build_error', 'expected'),
    [
        (
            _postgres_duplicate_key,
            'SQL execution failed: Error 23505: duplicate key value violates unique constraint "users_email_key"',
        ),
        (
            _mysql_duplicate_entry,
            "SQL execution failed: Error 1062: Duplicate entry 'ada@example.com' for key 'users.email'",
        ),
        (_clickhouse_syntax_error, 'SQL execution failed: Error 62: Syntax error'),
    ],
    ids=['postgres', 'mysql', 'clickhouse-unwrapped'],
)
def test_a_driver_failure_reads_the_same_inside_a_transaction_and_outside_one(glb, monkeypatch, build_error, expected):
    """One tool, one gate, one error contract: the statement echo and the bound values never reach the caller."""
    pipe = _pipe(glb)

    def fail(conn, sql, params, row_mode, max_rows, **kwargs):
        """Fail the way the driver fails."""
        raise build_error()

    # The same failure outside a transaction and inside one
    monkeypatch.setattr(db_connection_module, '_run_statement', fail)
    args = {'sql': 'INSERT INTO users (email) VALUES ($1)', 'params': ['ada@example.com']}
    with pytest.raises(RuntimeError) as outside:
        pipe.execute(dict(args))
    pipe.begin({})
    with pytest.raises(RuntimeError) as inside:
        pipe.execute(dict(args))

    assert str(outside.value) == str(inside.value)
    assert str(outside.value).startswith(expected)
    for message in (str(outside.value), str(inside.value)):
        for leak in ('[SQL:', '[parameters:', 'sqlalche.me', 'DETAIL', 'Stack trace', 'Orig exception', 'hunter2'):
            assert leak not in message
    # The transaction stays open after the failure, for the caller to recover
    assert pipe._session.in_transaction
    pipe.endInstance()


@pytest.mark.parametrize('in_transaction', [False, True], ids=['unit', 'transaction'])
def test_an_exception_that_is_not_a_database_failure_passes_through_unchanged(glb, monkeypatch, in_transaction):
    """A programming error in a driver is not a statement failure: it reaches the caller as it was raised."""
    pipe = _pipe(glb)

    def fail(conn, sql, params, row_mode, max_rows, **kwargs):
        """Raise what a buggy driver raises."""
        raise ValueError('driver bug, not a database error')

    monkeypatch.setattr(db_connection_module, '_run_statement', fail)
    if in_transaction:
        pipe.begin({})
    with pytest.raises(ValueError, match='^driver bug, not a database error$'):
        pipe.execute({'sql': 'SELECT 1'})
    pipe.endInstance()


def test_a_real_sqlite_error_reads_the_same_inside_and_outside(glb):
    """The real driver: the primary sentence, without the bound value or SQLAlchemy's tail, both ways."""
    pipe = _pipe(glb)
    args = {'sql': 'SELECT * FROM no_such_table WHERE v = $1', 'params': ['ada@example.com']}
    with pytest.raises(RuntimeError) as outside:
        pipe.execute(dict(args))
    pipe.begin({})
    with pytest.raises(RuntimeError) as inside:
        pipe.execute(dict(args))

    assert str(outside.value) == str(inside.value) == 'SQL execution failed: no such table: no_such_table'
    pipe.endInstance()


def test_an_overflow_inside_a_transaction_keeps_it_open(glb):
    """Inside the caller's transaction an overflowing write stays pending there, for the caller to roll back."""
    glb.max_execute_rows = 0
    pipe = _pipe(glb)
    pipe.begin({})
    with pytest.raises(RuntimeError, match='max_execute_rows=0'):
        pipe.execute({'sql': "INSERT INTO t (v) VALUES ('x') RETURNING v"})
    assert pipe.rollback({}) == {'ok': True}
    glb.max_execute_rows = 1000
    assert _committed(glb) == []
    pipe.endInstance()


def test_a_refused_commit_is_reported_and_the_pipe_begins_again(glb, monkeypatch):
    """A commit PostgreSQL would turn into a rollback is refused with its own message; nothing is committed."""
    pipe = _pipe(glb)
    pipe.begin({})
    pipe.execute({'sql': "INSERT INTO t (v) VALUES ('doomed')"})

    # The driver says the transaction aborted
    monkeypatch.setattr(db_connection_module, '_transaction_aborted', lambda conn: True)
    with pytest.raises(TransactionAbortedError, match='aborted this transaction. It has been rolled back'):
        pipe.commit({})
    monkeypatch.undo()

    assert _committed(glb) == []
    assert pipe.begin({}) == {'ok': True}
    pipe.endInstance()


def _abort(pipe, monkeypatch):
    """The driver reports the open transaction aborted, as psycopg does after a failed statement."""
    monkeypatch.setattr(db_connection_module, '_transaction_aborted', lambda conn: True)


def _lose_the_connection(pipe, monkeypatch):
    """The database goes away under the open transaction: SQLAlchemy invalidates the pipe's connection."""
    pipe._session.pipe_connection._conn.invalidate()


@pytest.mark.parametrize(
    'before_commit',
    [_abort, _lose_the_connection, None],
    ids=['aborted', 'connection-lost', 'nothing-begun'],
)
def test_a_commit_refused_before_it_reached_the_database_says_nothing_was_committed(glb, monkeypatch, before_commit):
    """Refused before COMMIT was sent, nothing written: the error carries the code read as "nothing was committed".

    The engine's data path copies a string ``code`` onto the error the client receives; the SDKs end the
    transaction as rolled back on this code alone. A savepoint statement writes nothing, so it keeps the code.
    """
    # A transaction holding a savepoint and no write (or, for the last case, none begun), then what happens
    # before the commit
    pipe = _pipe(glb)
    if before_commit is not None:
        pipe.begin({})
        pipe.execute({'sql': 'SAVEPOINT sp1'})
        before_commit(pipe, monkeypatch)

    # The commit is refused with the code, before anything reaches the database
    with pytest.raises((RuntimeError, ValueError)) as refused:
        pipe.commit({})
    assert refused.value.code == TRANSACTION_NOT_COMMITTED
    monkeypatch.undo()
    assert _committed(glb) == []
    pipe.endInstance()


def test_a_commit_the_database_itself_fails_carries_no_code(glb):
    """COMMIT reached the database and failed: the server does not claim to know it applied nothing.

    A database's refusal at COMMIT and a connection lost while COMMIT was answered both reach the node as the
    driver's error; only the first means nothing was committed, so neither carries the code. SQLite keeps the
    transaction open after a COMMIT a deferred key refused, so the connection goes with it: the pipe begins again
    on a new one and commits valid work there.
    """
    # A child table whose key SQLite checks only at commit, with key checks on for every connection
    raw = sqlite3.connect(glb._path)
    raw.execute('CREATE TABLE parent (id INTEGER PRIMARY KEY)')
    raw.execute(
        'CREATE TABLE child (id INTEGER PRIMARY KEY, p INTEGER REFERENCES parent(id) DEFERRABLE INITIALLY DEFERRED)'
    )
    raw.commit()
    raw.close()
    event.listen(
        glb.engine, 'connect', lambda dbapi_connection, record: dbapi_connection.execute('PRAGMA foreign_keys = ON')
    )
    pipe = _pipe(glb)
    pipe.begin({})
    pipe.execute({'sql': 'INSERT INTO child (p) VALUES (99)'})

    # The COMMIT fails in the database's words, with no code
    with pytest.raises(RuntimeError, match='commit failed: .*FOREIGN KEY constraint failed') as failed:
        pipe.commit({})
    assert getattr(failed.value, 'code', None) is None

    # The same pipe begins again, on a connection of its own, and commits valid work
    pipe.begin({})
    pipe.execute({'sql': 'INSERT INTO parent (id) VALUES (1)'})
    pipe.execute({'sql': 'INSERT INTO child (p) VALUES (1)'})
    assert pipe.commit({}) == {'ok': True}
    assert glb.connections.opened == 2
    raw = sqlite3.connect(glb._path)
    try:
        assert raw.execute('SELECT p FROM child').fetchall() == [(1,)]
    finally:
        raw.close()
    pipe.endInstance()
    assert glb.connections.open == 0


@pytest.mark.parametrize('write', ['execute', 'lane'])
@pytest.mark.parametrize('before_commit', [_abort, _lose_the_connection], ids=['aborted', 'connection-lost'])
def test_a_refused_commit_of_a_transaction_that_wrote_carries_no_code(glb, monkeypatch, before_commit, write):
    """Once anything is written in a transaction, no refusal of its commit says nothing was committed.

    Whether a statement committed by itself (a COMMIT sent as SQL, DDL on MySQL) or a table kept a write its
    rollback cannot undo (MySQL's MyISAM) is not read from the SQL: a plain INSERT, sent through execute or by an
    insert lane, marks the transaction on every database. SQLite stands in for all of them.
    """
    # A plain write in the transaction, then what happens before the commit
    pipe = _pipe(glb)
    pipe.begin({})
    if write == 'execute':
        pipe.execute({'sql': "INSERT INTO t (v) VALUES ('written')"})
    else:
        pipe._insertData([{'v': 'written'}])
    before_commit(pipe, monkeypatch)

    # The commit is refused with no code, so a client reads its outcome as unknown
    with pytest.raises(RuntimeError) as refused:
        pipe.commit({})
    assert getattr(refused.value, 'code', None) is None
    monkeypatch.undo()
    assert _committed(glb) == []
    pipe.endInstance()


@pytest.mark.parametrize('binding', ['refused', 'connection-lost'])
def test_a_binding_that_fails_before_the_statement_is_sent_leaves_the_code(glb, monkeypatch, binding):
    """A bound statement whose binding fails was never sent, so the transaction still says nothing was committed.

    A refused binding sends nothing. A MySQL session lookup that loses the connection loses it before the caller's
    statement is sent (the binding stands in for it here, on SQLite). Neither marks the transaction as one whose work
    may be in the database: its commit is refused with the code.
    """
    pipe = _pipe(glb)
    pipe.begin({})
    if binding == 'refused':
        # $2 names a value past the end of params: refused before anything is sent
        with pytest.raises(Exception, match=r'placeholder \$2 out of range'):
            pipe.execute({'sql': 'INSERT INTO t (v) VALUES ($2)', 'params': ['never sent']})
    else:
        # The binding loses the connection, as the MySQL session lookup does on a disconnect
        def lose(statement, params):
            """Lose the connection while binding."""
            pipe._session.pipe_connection._conn.invalidate()
            raise RuntimeError('Lost connection to MySQL server during query')

        monkeypatch.setattr(db_connection_module, '_placeholders_in_range', lose)
        with pytest.raises(RuntimeError, match='Lost connection'):
            pipe.execute({'sql': 'INSERT INTO t (v) VALUES ($1)', 'params': ['never sent']})
        monkeypatch.undo()
    _lose_the_connection(pipe, monkeypatch)

    # The commit is refused with the code: nothing of the transaction can be in the database
    with pytest.raises(RuntimeError) as refused:
        pipe.commit({})
    assert refused.value.code == TRANSACTION_NOT_COMMITTED
    assert _committed(glb) == []
    pipe.endInstance()


@pytest.mark.parametrize('ended', ['committed', 'commit-failed', 'lost'])
def test_after_a_transaction_that_wrote_ends_a_commit_without_begin_carries_no_code(glb, ended):
    """Until the next begin, a commit with no transaction open says work of the last one may be in the database.

    The last commit's answer may not have reached a caller that sends commit again (committed), the database may
    have applied a COMMIT it then failed (commit-failed), or a statement met the transaction's loss after work was
    written in it (lost): none of these lets the next refusal say nothing was committed. A begin clears that, and a
    transaction lost with nothing written in it is refused with the code again.
    """
    # A child table whose key SQLite checks only at commit, so a COMMIT can reach the database and fail there
    raw = sqlite3.connect(glb._path)
    raw.execute('CREATE TABLE parent (id INTEGER PRIMARY KEY)')
    raw.execute(
        'CREATE TABLE child (id INTEGER PRIMARY KEY, p INTEGER REFERENCES parent(id) DEFERRABLE INITIALLY DEFERRED)'
    )
    raw.commit()
    raw.close()
    event.listen(
        glb.engine, 'connect', lambda dbapi_connection, record: dbapi_connection.execute('PRAGMA foreign_keys = ON')
    )

    # A transaction that wrote, ended as the case says
    pipe = _pipe(glb)
    pipe.begin({})
    if ended == 'committed':
        pipe.execute({'sql': "INSERT INTO t (v) VALUES ('kept')"})
        assert pipe.commit({}) == {'ok': True}
    elif ended == 'commit-failed':
        pipe.execute({'sql': 'INSERT INTO child (p) VALUES (99)'})
        with pytest.raises(RuntimeError, match='FOREIGN KEY constraint failed'):
            pipe.commit({})
    else:
        pipe.execute({'sql': "INSERT INTO t (v) VALUES ('lost')"})
        pipe._session.pipe_connection._conn.invalidate()
        with pytest.raises(TransactionLostError, match='connection to the database was lost') as lost:
            pipe.execute({'sql': 'SELECT 1'})
        assert getattr(lost.value, 'code', None) is None

    # A commit sent with no transaction open is refused without the code: as no transaction open, or, of the
    # transaction the loss ended, as a commit of one already rolled back
    refusal = TransactionAbortedError if ended == 'lost' else ValueError
    with pytest.raises(refusal, match='may be in the database') as again:
        pipe.commit({})
    assert getattr(again.value, 'code', None) is None

    # After a begin, a transaction lost with nothing written in it is refused with the code
    pipe.begin({})
    pipe._session.pipe_connection._conn.invalidate()
    with pytest.raises(RuntimeError) as coded:
        pipe.commit({})
    assert coded.value.code == TRANSACTION_NOT_COMMITTED
    pipe.endInstance()
    assert glb.connections.open == 0


@pytest.mark.parametrize('write', ['execute', 'lane'])
def test_without_transactions_a_lost_begin_that_ran_work_carries_no_code(glb, write):
    """A database without transactions applies every statement when it is sent: a loss after work says no code."""
    # A begin that opens nothing on such a database, work sent after it, then the connection goes
    pipe = _pipe(glb, transactional=False)
    pipe.begin({})
    if write == 'execute':
        pipe.execute({'sql': "INSERT INTO t (v) VALUES ('applied')"})
    else:
        pipe._insertData([{'v': 'applied'}])
    pipe._session.pipe_connection._conn.invalidate()

    # The commit's refusal carries no code
    with pytest.raises(TransactionLostError, match='connection to the database was lost') as refused:
        pipe.commit({})
    assert getattr(refused.value, 'code', None) is None
    pipe.endInstance()


@pytest.mark.parametrize('in_transaction', [False, True], ids=['unit', 'transaction'])
def test_params_and_row_mode_are_checked_both_ways(glb, in_transaction):
    """The argument checks run before anything is sent, inside a transaction or not."""
    pipe = _pipe(glb)
    if in_transaction:
        pipe.begin({})

    # A JSON object for params, too few values, a bad row mode
    with pytest.raises(ValueError, match='"params" must be an array'):
        pipe.execute({'sql': 'SELECT * FROM t WHERE v = $1', 'params': {'v': 'x'}})
    with pytest.raises(ValueError, match=r'placeholder \$2 out of range'):
        pipe.execute({'sql': 'SELECT * FROM t WHERE v = $1 OR v = $2', 'params': ['only-one']})
    for row_mode in ('csv', ''):
        with pytest.raises(ValueError, match='row_mode'):
            pipe.execute({'sql': 'SELECT 1', 'row_mode': row_mode})

    # A literal $5 is not a placeholder, and array rows keep their order
    assert pipe.execute({'sql': "SELECT '$5' AS v", 'params': ['x']})['rows'] == [{'v': '$5'}]
    assert pipe.execute({'sql': 'SELECT 1 AS a, 2 AS b', 'row_mode': 'array'})['rows'] == [[1, 2]]
    pipe.endInstance()


# ---------------------------------------------------------------------------
# What the tools tell an agent
# ---------------------------------------------------------------------------


def _describe(inst, name):
    """Return the description an agent reads for one tool.

    Args:
        inst: The instance.
        name: The tool.

    Returns:
        The description.
    """
    return getattr(DatabaseInstanceBase, name).__tool_meta__['description'](inst)


def test_the_tools_describe_transactions_on_a_pipe(glb):
    """On a transactional database the tools say a transaction is pipe-bound, and how a failure inside it recovers."""
    inst = _pipe(glb)
    execute = _describe(inst, 'execute')
    assert 'rolls nothing back and leaves the transaction open' in execute
    assert 'rollback to savepoint' in execute and 'commit is refused' in execute
    # A result over the row cap ran in the transaction: it does not abort it, and a commit would keep the write
    assert 'over the row cap' in execute and 'a commit keeps what that statement wrote' in execute
    assert 'Closing the pipe without commit rolls the transaction back' in execute
    assert _describe(inst, 'begin').startswith("Begin a transaction on this pipe's connection to the TestDB database.")
    assert 'Needs an open pipe' in _describe(inst, 'begin')
    assert _describe(inst, 'commit').startswith('Commit the transaction begin opened on this pipe.')
    assert _describe(inst, 'rollback').startswith('Roll back the transaction begin opened on this pipe.')

    # No tool takes a session id any more, and begin returns none
    for name in ('execute', 'begin', 'commit', 'rollback'):
        meta = getattr(DatabaseInstanceBase, name).__tool_meta__
        assert 'session_id' not in meta['input_schema'].get('properties', {})
        assert 'session_id' not in meta['output_schema'].get('properties', {})
        assert 'session' not in _describe(inst, name)


def test_a_node_without_transactions_promises_no_rollback(glb):
    """db_clickhouse's wording: nothing is undone, ever, and that is what every tool says."""
    inst = _pipe(glb, transactional=False)
    execute = _describe(inst, 'execute')
    assert 'TestDB has no transactions' in execute
    assert 'rollback discards nothing' in execute and 'savepoints do not exist' in execute
    assert 'rollback to savepoint' not in execute
    assert _describe(inst, 'begin').startswith('TestDB has no transactions: begin opens none.')
    assert _describe(inst, 'commit').startswith('End what begin started on this pipe. It commits nothing')
    assert _describe(inst, 'rollback').startswith('End what begin started on this pipe. This undoes nothing')
    for name in ('begin', 'commit', 'rollback'):
        assert 'Roll back the' not in _describe(inst, name)


# ---------------------------------------------------------------------------
# Live servers: two uncommitted writers at once (run when the DSN is set)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize('env', ['RR_TEST_PG_DSN', 'RR_TEST_MYSQL_DSN'])
def test_live_two_pipes_hold_two_uncommitted_transactions_at_once(tmp_path, env):
    """On a server both callers write at once; each sees only its own rows, and a rollback of one leaves the other.

    Uses its own table and drops it, as the read-only connection's live tests do.
    """
    dsn = os.environ.get(env)
    if not dsn:
        pytest.skip(f'Set {env} to run against a live server')
    table = f'rr_pipe_tx_{uuid4().hex[:12]}'
    admin = create_engine(dsn, poolclass=NullPool)
    with admin.begin() as conn:
        conn.exec_driver_sql(f'CREATE TABLE {table} (id INTEGER PRIMARY KEY, v VARCHAR(40))')
    try:
        # The node's global on the server, configured for the test table
        glb = _SqliteGlobal(tmp_path / 'unused.db', url=dsn, table=table)
        glb.beginGlobal()
        connections = _Connections(glb.engine)
        a, b = _pipe(glb), _pipe(glb)
        try:
            # Both write inside their own transactions at the same time; neither sees the other's row
            a.begin({})
            b.begin({})
            a.execute({'sql': f"INSERT INTO {table} (id, v) VALUES (1, 'a')"})
            b.execute({'sql': f"INSERT INTO {table} (id, v) VALUES (2, 'b')"})
            assert [r['v'] for r in a.execute({'sql': f'SELECT v FROM {table} ORDER BY id'})['rows']] == ['a']
            assert [r['v'] for r in b.execute({'sql': f'SELECT v FROM {table} ORDER BY id'})['rows']] == ['b']

            # A rolls back, B commits
            a.rollback({})
            b.commit({})
        finally:
            # Both pipes end, a failed assertion above included: an open transaction's locks would make the
            # table's drop below wait instead of the failure being reported
            a.endInstance()
            b.endInstance()

        # A's pipe closing left nothing of A
        with admin.connect() as conn:
            assert [row[0] for row in conn.exec_driver_sql(f'SELECT v FROM {table} ORDER BY id')] == ['b']
        assert connections.open == 0
    finally:
        with admin.begin() as conn:
            conn.exec_driver_sql(f'DROP TABLE IF EXISTS {table}')
        admin.dispose()
