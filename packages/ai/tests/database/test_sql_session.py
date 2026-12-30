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

"""The SqlSession seam: every database call of ``DatabaseInstanceBase`` goes through one session.

Three layers:

- The instance reaches its database only through ``_openSqlSession``: a fake session stands in for one and every
  tool and lane is seen to call it, so no site still reaches ``PipeConnection`` or the IGlobal's engine itself.
- ``EngineSqlSession`` is R10's ``PipeConnection`` unchanged: the R10 suites (``test_pipe_transactions``,
  ``test_pipe_exits``, ``test_db_execute_errors``, ``test_read_only_connection``) run through it now; here are the
  points the seam itself adds (lazy connection, schema publication, the generated-query refusal under its lock).
- The helpers the egress proxy's database door imports are module-level, with the methods as their callers.
"""

import json
import os
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import Column, Integer, MetaData, String, Table, create_engine, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.pool import NullPool

import ai.common.database as database_package
from ai.common.database import db_connection as db_connection_module
from ai.common.database import db_global_base as db_global_base_module
from ai.common.database.db_connection import (
    GENERATED_QUERY_IN_TRANSACTION,
    GeneratedQueryInTransactionError,
    PipeConnection,
)
from ai.common.database.db_global_base import DEFAULT_MAX_EXECUTE_ROWS, execute_settings, table_from_data
from ai.common.database.db_instance_base import DatabaseInstanceBase
from ai.common.database.sql_session import (
    DatabaseStatementError,
    DoorRefusalError,
    EngineSqlSession,
    SqlSession,
    _isDbFailure,
    catch_up_sequences,
    contiguous_runs,
    insert_values,
)
from ai.common.schema import Answer, Question

from ._pipe_harness import committed as _committed
from ._pipe_harness import SqliteGlobal, make_global
from ._pipe_harness import pipe as _pipe


@pytest.fixture
def glb(tmp_path):
    """The shared IGlobal over a SQLite file holding an empty table t."""
    return make_global(tmp_path)


# ---------------------------------------------------------------------------
# The three helpers the database door imports: module-level, the methods their callers
# ---------------------------------------------------------------------------


def test_the_door_helpers_are_module_level_and_exported_from_the_package():
    """The doors gateway imports them by these names; before, they were methods only (ImportError)."""
    from ai.common.database.db_connection import sanitize_row
    from ai.common.database.db_global_base import format_db_error, read_only_connection

    assert database_package.format_db_error is format_db_error
    assert database_package.read_only_connection is read_only_connection
    assert database_package.sanitize_row is sanitize_row


def test_format_db_error_words_a_failure_without_the_statement_and_the_method_calls_it(monkeypatch):
    """The method delegates: a change to the module function is what every node's method answers."""
    failure = OperationalError('SELECT secret FROM t WHERE x = 1', {'x': 'value'}, Exception('no such table: t'))
    assert db_global_base_module.format_db_error(failure) == 'no such table: t'

    monkeypatch.setattr(db_global_base_module, 'format_db_error', lambda exc: 'from the module')
    node = _Global.__new__(_Global)
    assert node._format_db_error(failure) == 'from the module'


def test_sanitize_row_lives_beside_the_connection_and_the_instance_calls_it(monkeypatch):
    """Rows reach a node in one shape whichever side ran the statement; the instance's helpers delegate."""
    row = {'n': Decimal('1.5'), 'when': date(2026, 12, 4), 'raw': b'ok', 'doc': {'a': 1}}
    assert db_connection_module.sanitize_row(row) == {'n': 1.5, 'when': '2026-12-04', 'raw': 'ok', 'doc': '{"a": 1}'}
    assert db_connection_module.sanitize_row([1, None]) == [1, None]

    monkeypatch.setattr('ai.common.database.db_instance_base.sanitize_row', lambda row: 'from the module')
    assert DatabaseInstanceBase._sanitize_row({'a': 1}) == 'from the module'


def test_read_only_connection_at_module_level_refuses_writes_and_puts_the_session_back():
    """The gateway calls it with a connection and its dialect name; SQLite's query_only is restored after."""
    engine = create_engine('sqlite://', poolclass=NullPool)
    with engine.connect() as conn:
        conn.exec_driver_sql('CREATE TABLE t (v TEXT)')
        conn.commit()
        with db_global_base_module.read_only_connection(conn, 'sqlite', timeout=5) as read_only:
            with pytest.raises(OperationalError, match='readonly'):
                read_only.execute(text("INSERT INTO t VALUES ('x')"))
        assert conn.exec_driver_sql('PRAGMA query_only').scalar() == 0


def test_read_only_connection_refuses_a_dialect_without_a_read_only_mode():
    """No helper for the dialect: nothing runs (ClickHouse's needs a node, so only the method serves it)."""
    with pytest.raises(RuntimeError, match='No read-only mode for the clickhouse dialect'):
        with db_global_base_module.read_only_connection(SimpleNamespace(), 'clickhouse'):
            pass


def test_the_method_runs_the_module_rule_with_the_nodes_own_helpers_and_timeout(monkeypatch):
    """A node's override and its READ_QUERY_TIMEOUT reach the module function through the method."""
    seen = {}

    def spy(conn, dialect, *, timeout, statements):
        seen.update(dialect=dialect, timeout=timeout, clickhouse=statements['clickhouse'])

        class _Block:
            def __enter__(self):
                return conn

            def __exit__(self, *exc):
                return False

        return _Block()

    monkeypatch.setattr(db_global_base_module, 'read_only_connection', spy)
    node = _Global.__new__(_Global)
    node.READ_QUERY_TIMEOUT = 7
    conn = SimpleNamespace(dialect=SimpleNamespace(name='postgresql'))
    with node.read_only_connection(conn) as read_only:
        assert read_only is conn
    assert seen['dialect'] == 'postgresql' and seen['timeout'] == 7
    assert seen['clickhouse'] == node._clickhouse_read_only_statements


def test_execute_settings_reads_the_gate_and_the_cap_as_every_node_does():
    """One reading for DatabaseGlobalBase and for the door node's IGlobal."""
    assert execute_settings({}) == (False, DEFAULT_MAX_EXECUTE_ROWS)
    assert execute_settings({'allow_execute': 'yes', 'max_execute_rows': '7'}) == (True, 7)
    assert execute_settings({'allow_execute': 'false', 'max_execute_rows': 0}) == (False, 1)
    assert execute_settings({'max_execute_rows': 'lots'}) == (False, DEFAULT_MAX_EXECUTE_ROWS)


def test_table_from_data_builds_the_create_without_sending_it():
    """The insert lane's table: an id key first, types inferred from every row, all its columns as its map."""
    built = table_from_data('w', [{'n': 1, 'label': 'a', 'when': '2026-12-04'}, {'n': 2.5, 'label': None}])
    sql_table, columns = built
    assert [column.name for column in sql_table.columns] == ['id', 'n', 'label', 'when']
    assert columns == {
        'id': ('INTEGER', ''),
        'n': ('FLOAT', ''),
        'label': ('VARCHAR(255)', ''),
        'when': ('DATETIME', ''),
    }
    assert table_from_data('w', []) is None and table_from_data('w', [['a']]) is None


# ---------------------------------------------------------------------------
# The rows the insert lane binds: one rule for both sessions
# ---------------------------------------------------------------------------


def test_insert_values_leaves_to_the_database_what_it_fills_and_binds_the_rest():
    """A filled column omitted or null is left out; a key nothing fills is left out; a plain missing column is NULL."""
    rows = insert_values(
        [{'ID': None, 'Label': 'a', 'doc': {'k': 1}, 'flag': True}, 'not a row', {'label': 'b', 'code': 'x'}],
        ['id', 'label', 'doc', 'flag', 'code', 'created'],
        db_filled={'id', 'created'},
        pk_names={'id', 'code'},
    )
    assert rows == [
        {'label': 'a', 'doc': json.dumps({'k': 1}), 'flag': 1},
        {'label': 'b', 'doc': None, 'flag': None, 'code': 'x'},
    ]


def test_contiguous_runs_keep_the_batch_order():
    """Rows are grouped only while their key sets match, so generated ids follow the batch's order."""
    rows = [{'a': 1}, {'a': 2}, {'b': 3}, {'a': 4}, {}]
    assert contiguous_runs(rows) == [[{'a': 1}, {'a': 2}], [{'b': 3}], [{'a': 4}], [{}]]


def test_a_door_statement_error_is_a_database_failure_and_a_refusal_is_not():
    """The door's database refusal is formatted like a driver's; a scope refusal passes through untouched."""
    assert _isDbFailure(DatabaseStatementError('no such table: t'))
    assert not _isDbFailure(DoorRefusalError('you are not a member of Dev'))


# ---------------------------------------------------------------------------
# The instance reaches its database only through its session
# ---------------------------------------------------------------------------


class _Global(db_global_base_module.DatabaseGlobalBase):
    """A DatabaseGlobalBase with nothing of its own to connect to."""

    def _connection_params(self, config):
        """Not used."""
        return {}

    def _build_connection_url(self, params):
        """Not used."""
        return ''


class _RecordingSession(SqlSession):
    """A session that records every call the instance makes, and answers like a small database."""

    def __init__(self):
        self.calls = []
        self.open = False

    @property
    def database(self):
        return 'recorded'

    @property
    def in_transaction(self):
        return self.open

    def dialect(self):
        self.calls.append(('dialect',))
        return 'sqlite'

    def execute(self, sql, params, row_mode, max_rows):
        self.calls.append(('execute', sql, params, row_mode, max_rows))
        return {'rows': [{'v': Decimal('2.5')}], 'affected_rows': 0}

    def read(self, sql, max_rows=None):
        self.calls.append(('read', sql))
        return [{'n': 1}]

    def explain(self, sql):
        self.calls.append(('explain', sql))
        return True, ''

    def schema(self, *, refresh=False):
        self.calls.append(('schema', refresh))
        return {'t': {'columns': [('v', 'TEXT')], 'primary_key': [], 'foreign_keys': []}}

    def insert_rows(self, table, rows):
        self.calls.append(('insert_rows', table, rows))

    def begin(self):
        self.calls.append(('begin',))
        self.open = True

    def finish(self, *, commit):
        self.calls.append(('finish', commit))
        self.open = False

    def close(self):
        self.calls.append(('close',))

    def format_error(self, exc):
        return f'formatted: {exc}'


class _SessionInstance(DatabaseInstanceBase):
    """A node whose session is the recording one."""

    def _db_display_name(self):
        return 'Recorded'

    def _db_dialect(self):
        return 'recorded'

    def _openSqlSession(self):
        self.made = getattr(self, 'made', 0) + 1
        return self.session


def _recorded():
    """An instance on an open pipe, with settings on its IGlobal and the recording session behind it."""
    inst = _SessionInstance.__new__(_SessionInstance)
    # A connection that may write: the insert lane goes through the session too
    inst.IGlobal = SimpleNamespace(
        allow_execute=True, max_execute_rows=9, max_validation_attempts=1, table='t', may_write=True
    )
    inst.instance = SimpleNamespace(pipe=SimpleNamespace(currentObject=object()))
    inst.session = _RecordingSession()
    return inst


def test_every_tool_and_lane_reaches_the_database_through_the_session():
    """Before the seam the instance called PipeConnection and the IGlobal's engine itself; now one session serves all."""
    inst = _recorded()
    assert inst.execute({'sql': 'SELECT $1', 'params': [1], 'row_mode': 'array'}) == {
        'rows': [{'v': 2.5}],
        'affected_rows': 0,
    }
    inst.begin({})
    inst.commit({})
    inst.begin({})
    inst.rollback({})
    assert inst.get_schema({}) == {
        'database': 'recorded',
        'tables': {'t': {'columns': [{'column': 'v', 'type': 'TEXT'}]}},
    }
    assert inst.refresh_schema({})['database'] == 'recorded'
    inst._insertData([{'v': 'a'}])
    assert inst._executeSQLQuery('SELECT 1') == [{'n': 1}]
    assert inst._explain('SELECT 1') == (True, '')
    inst.endInstance()

    kinds = [call[0] for call in inst.session.calls]
    assert kinds == [
        'execute',
        'begin',
        'finish',
        'begin',
        'finish',
        'schema',
        'schema',
        'insert_rows',
        'read',
        'explain',
        'close',
    ]
    assert inst.session.calls[0] == ('execute', 'SELECT $1', [1], 'array', 9)
    assert ('finish', True) in inst.session.calls and ('finish', False) in inst.session.calls
    assert ('schema', True) in inst.session.calls
    assert ('insert_rows', 't', [{'v': 'a'}]) in inst.session.calls
    # One session per pipe, made by the first call that needed it and let go of at the end
    assert inst.made == 1 and inst._session is None


def test_a_database_failure_is_worded_by_the_session():
    """The instance asks the session to word a failure: a door's arrives worded, a node's own by _format_db_error."""
    inst = _recorded()

    def refuse(*args):
        raise DatabaseStatementError('no such table: t')

    inst.session.execute = refuse
    with pytest.raises(RuntimeError, match='SQL execution failed: formatted: no such table: t'):
        inst.execute({'sql': 'SELECT * FROM t'})


def test_a_generated_question_is_refused_before_the_llm_while_the_session_holds_a_transaction():
    """The instance reads the session's own record of begin; the LLM is never asked."""
    inst = _recorded()
    inst.begin({})
    inst._buildSQLQueryOnce = lambda *a, **kw: pytest.fail('the LLM must not be asked')
    with pytest.raises(GeneratedQueryInTransactionError, match='A generated query cannot run'):
        inst.get_sql({'question': 'how many?'})


def test_a_refusal_the_server_wrote_reaches_the_questions_lane_as_it_is():
    """A DoorRefusalError is a sentence for the person, like the node's own messages, never replaced by a generic one."""
    inst = _recorded()

    def refused(question_text):
        """The door refused the scope when the question first reached the database."""
        raise DoorRefusalError('you have no default team')

    inst._buildSQLQuery = refused
    written = {}
    inst.instance = SimpleNamespace(
        getListeners=lambda: ['text'],
        writeText=lambda text: written.update(text=text),
        pipe=SimpleNamespace(currentObject=object()),
    )
    question = Question()
    question.addQuestion('anything')
    inst.writeQuestions(question)
    assert written['text'] == 'you have no default team'


def test_the_schema_the_llm_is_told_comes_from_the_session():
    """describe_schema reads the session's schema, not the IGlobal's: through the door there is none on it."""
    inst = _recorded()
    # The LLM node's reply to a JSON question: an Answer holding one JSON item
    reply = Answer(expectJson=True)
    reply.setAnswer({'isValid': True, 'query': 'SELECT v FROM t'})
    inst.instance = SimpleNamespace(
        getControllerNodeIds=lambda kind: ['llm_1'],
        invoke=lambda ask: reply,
    )
    inst.IGlobal.db_description = ''
    inst._buildSQLQueryOnce('values?')
    assert ('schema', False) in inst.session.calls


# ---------------------------------------------------------------------------
# EngineSqlSession: R10 on the node's own connection
# ---------------------------------------------------------------------------


def test_the_default_session_is_r10s_pipe_connection_made_lazily(glb):
    """A customer database node gets EngineSqlSession; it connects on the first call that needs the database."""
    pipe = _pipe(glb)
    pipe.get_schema({})
    assert isinstance(pipe._session, EngineSqlSession)
    assert pipe._session._pipe is None and glb.connections.opened == 0

    pipe.execute({'sql': "INSERT INTO t (v) VALUES ('a')"})
    assert isinstance(pipe._session.pipe_connection, PipeConnection) and glb.connections.opened == 1
    pipe.endInstance()
    assert pipe._session is None and glb.connections.open == 0


def test_the_engine_session_refuses_a_generated_query_under_its_lock(glb):
    """A begin that lands after the instance's own check still keeps the query out: the session refuses it too."""
    pipe = _pipe(glb)
    pipe.begin({})
    with pytest.raises(GeneratedQueryInTransactionError, match=GENERATED_QUERY_IN_TRANSACTION[:30]):
        pipe._session.read('SELECT 1')
    with pytest.raises(GeneratedQueryInTransactionError):
        pipe._session.explain('SELECT 1')
    pipe.endInstance()


def test_the_engine_session_refresh_publishes_both_caches_for_every_caller(glb):
    """A refresh reads on a connection of its own and republishes db_schema and the table's map, all at once."""
    with glb.engine.connect() as conn:
        conn.exec_driver_sql('ALTER TABLE t ADD COLUMN extra INTEGER')
        conn.commit()
    pipe = _pipe(glb)

    refreshed = pipe._sqlSession().schema(refresh=True)
    assert [name for name, _ in refreshed['t']['columns']] == ['id', 'v', 'extra']
    assert glb.db_schema is refreshed
    assert set(glb.schema) == {'id', 'v', 'extra'}
    pipe.endInstance()


def test_the_engine_session_inserts_the_lanes_batch_as_before(glb):
    """The answers lane through the seam: one committed unit, the generated key left to SQLite."""
    pipe = _pipe(glb)
    answer = Answer()
    answer.setAnswer(json.dumps([{'v': 'one'}, {'id': None, 'v': 'two'}]))
    pipe.writeAnswers(answer)
    assert _committed(glb) == ['one', 'two']
    pipe.endInstance()


def test_a_later_batch_keeps_its_id_after_a_first_batch_of_null_ids(tmp_path):
    """The table the first batch created keeps a later row's own id (was: replaced by a generated one)."""
    glb = SqliteGlobal(tmp_path / 'new.db', table='n')
    glb.beginGlobal()
    pipe = _pipe(glb)
    for rows in ([{'id': None, 'name': 'a'}], [{'id': 7, 'name': 'b'}]):
        answer = Answer()
        answer.setAnswer(json.dumps(rows))
        pipe.writeAnswers(answer)
    pipe.endInstance()
    with glb.engine.connect() as conn:
        assert conn.execute(text('SELECT id, name FROM n ORDER BY id')).fetchall() == [(1, 'a'), (7, 'b')]


def test_a_batch_that_binds_its_own_ids_moves_the_postgresql_sequence_to_the_highest():
    """On PostgreSQL the generated key's sequence is moved up to the batch's highest own id; elsewhere nothing runs."""
    table = Table('n', MetaData(), Column('id', Integer, primary_key=True), Column('name', String(10)))
    rows = [{'id': 2, 'name': 'a'}, {'name': 'b'}, {'id': 9, 'name': 'c'}]
    # The third case: a key the database does not fill is the caller's, and no sequence is touched
    cases = (
        ('postgresql', {'id'}, [{'top': 9, 'tab': 'n', 'col': 'id'}]),
        ('sqlite', {'id'}, []),
        ('postgresql', set(), []),
    )
    for dialect, generated, expected in cases:
        sent = []
        conn = SimpleNamespace(dialect=SimpleNamespace(name=dialect), execute=lambda s, params: sent.append(params))
        catch_up_sequences(conn, table, rows, generated)
        assert sent == expected
    # An id sent as text counts; a text key with a long number never reaches setval
    sent = []
    conn = SimpleNamespace(dialect=SimpleNamespace(name='postgresql'), execute=lambda s, params: sent.append(params))
    catch_up_sequences(conn, table, rows + [{'id': ' 12 ', 'name': 'd'}, {'id': True, 'name': 'e'}], {'id'})
    text_key = Table('k', MetaData(), Column('id', String(30), primary_key=True))
    catch_up_sequences(conn, text_key, [{'id': '99999999999999999999'}], {'id'})
    assert sent == [{'top': 12, 'tab': 'n', 'col': 'id'}]


def test_live_postgres_a_batch_without_ids_after_one_with_its_own_gets_free_ids(tmp_path):
    """Generated key, then a batch giving id 2, then one giving none: the sequence skips 2 (was: duplicate key)."""
    dsn = os.environ.get('RR_TEST_PG_DSN')
    if not dsn:
        pytest.skip('Set RR_TEST_PG_DSN to run against a live PostgreSQL server')
    table = f'rr_own_id_{uuid4().hex[:12]}'
    glb = SqliteGlobal(tmp_path / 'unused.db', url=dsn, table=table)
    glb.beginGlobal()
    try:
        pipe = _pipe(glb)
        for rows in ([{'name': 'a'}], [{'id': 2, 'name': 'b'}], [{'name': 'c'}]):
            answer = Answer()
            answer.setAnswer(json.dumps(rows))
            pipe.writeAnswers(answer)
        pipe.endInstance()
        with glb.engine.connect() as conn:
            got = conn.execute(text(f'SELECT id, name FROM {table} ORDER BY id')).fetchall()
        assert got == [(1, 'a'), (2, 'b'), (3, 'c')]
    finally:
        with glb.engine.begin() as conn:
            conn.exec_driver_sql(f'DROP TABLE IF EXISTS {table}')
        glb.engine.dispose()


def _live_batches(tmp_path, setup, batches, name='rr_own_id'):
    """Run ``setup`` on a fresh table, send each batch through the insert lane, and return the stored (id, name)."""
    dsn = os.environ.get('RR_TEST_PG_DSN')
    if not dsn:
        pytest.skip('Set RR_TEST_PG_DSN to run against a live PostgreSQL server')
    table = f'{name}_{uuid4().hex[:12]}'
    engine = create_engine(dsn, poolclass=NullPool)
    try:
        with engine.begin() as conn:
            for statement in setup:
                conn.execute(text(statement.format(t=table)))
        glb = SqliteGlobal(tmp_path / 'unused.db', url=dsn, table=table)
        glb.beginGlobal()
        pipe = _pipe(glb)
        for rows in batches:
            answer = Answer()
            answer.setAnswer(json.dumps(rows))
            pipe.writeAnswers(answer)
        pipe.endInstance()
        glb.engine.dispose()
        with engine.connect() as conn:
            return conn.execute(text(f'SELECT id, name FROM "{table}" ORDER BY id')).fetchall()
    finally:
        with engine.begin() as conn:
            conn.execute(text(f'DROP TABLE IF EXISTS "{table}"'))
        engine.dispose()


def test_live_postgres_an_own_id_above_the_sequences_maximum_is_stored(tmp_path):
    """A SERIAL key changed to BIGINT keeps an int sequence: id 3000000000 is stored (was: setval out of bounds)."""
    setup = ['CREATE TABLE "{t}" (id SERIAL PRIMARY KEY, name TEXT)', 'ALTER TABLE "{t}" ALTER COLUMN id TYPE BIGINT']
    got = _live_batches(tmp_path, setup, [[{'id': 3000000000, 'name': 'a'}], [{'name': 'b'}]])
    assert got == [(1, 'b'), (3000000000, 'a')]


def test_live_postgres_a_set_but_unused_sequence_is_not_moved_down(tmp_path):
    """Ids 1, 2, 4, 5 and the sequence set to 6: id 3 leaves it there (was: moved down to 3, then a duplicate key)."""
    setup = [
        'CREATE TABLE "{t}" (id SERIAL PRIMARY KEY, name TEXT)',
        "INSERT INTO \"{t}\" (id, name) VALUES (1, 'p'), (2, 'q'), (4, 'r'), (5, 's')",
        "SELECT setval(pg_get_serial_sequence('\"{t}\"', 'id'), 6, false)",
    ]
    got = _live_batches(tmp_path, setup, [[{'id': 3, 'name': 'a'}], [{'name': 'b'}]])
    assert [row[1] for row in got] == ['p', 'q', 'a', 'r', 's', 'b'] and got[-1][0] > 5


def test_live_postgres_an_own_id_at_the_sequences_maximum_does_not_end_it(tmp_path):
    """Id 2147483647 leaves an int sequence as it was (was: moved to its end, so every later nextval failed)."""
    got = _live_batches(tmp_path, [], [[{'name': 'a'}], [{'id': 2147483647, 'name': 'b'}], [{'name': 'c'}]])
    assert got == [(1, 'a'), (2, 'c'), (2147483647, 'b')]


def test_live_postgres_an_own_id_sent_as_text_moves_the_sequence(tmp_path):
    """PostgreSQL casts "2" to the key's integer, so the sequence skips it too (was: duplicate key)."""
    got = _live_batches(tmp_path, [], [[{'name': 'a'}], [{'id': '2', 'name': 'b'}], [{'name': 'c'}]])
    assert got == [(1, 'a'), (2, 'b'), (3, 'c')]


def test_live_postgres_a_table_named_with_a_percent_and_capitals_moves_its_sequence(tmp_path):
    """The table's name reaches pg_get_serial_sequence quoted, as it is (was: % doubled, lookup failed, batch lost)."""
    got = _live_batches(tmp_path, [], [[{'name': 'a'}], [{'id': 2, 'name': 'b'}], [{'name': 'c'}]], name='RR_own%id')
    assert got == [(1, 'a'), (2, 'b'), (3, 'c')]


def test_the_engine_session_words_a_failure_as_the_node_does(glb, monkeypatch):
    """A node's own _format_db_error (db_clickhouse overrides it) words what the session reports."""
    monkeypatch.setattr(type(glb), '_format_db_error', lambda self, exc: 'the node words it')
    pipe = _pipe(glb)
    with pytest.raises(RuntimeError, match='SQL execution failed: the node words it'):
        pipe.execute({'sql': 'SELECT * FROM missing'})
    pipe.endInstance()
