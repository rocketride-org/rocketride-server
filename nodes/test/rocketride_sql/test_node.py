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

"""rocketride_sql on the database door (R7 §7.6), no server required.

The node's tools and lanes run over a fake ``NodeDatabase``: ``SqliteDatabase`` serves each door operation the way
the gateway does, on R10's ``PipeConnection`` over a SQLite file (OSS without a broker is exactly that), with
``$n`` placeholders and R10's refusals sent back as ``DoorQueryError`` of their kind. Its ``scope`` records the word
the node asks for. Also: the IGlobal holds only settings, nothing reads a DSN or the environment, the ``scope``
setting's schema, and the save-time validator.

The door classes come from ``rocketlib``; this module needs that build of rocketlib.
"""

import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
import rocketlib

from ai.common import door_scope_words
from rocketlib import DoorQueryError, DoorRefused
from rocketlib.config import ConfigError, resolveConfig
from sqlalchemy import create_engine, event, inspect
from sqlalchemy.pool import NullPool

from ai.common.database.db_connection import GeneratedQueryInTransactionError, PipeConnection, _run_statement
from ai.common.database.db_global_base import _sqlite_begin, _sqlite_driver_leaves_transactions
from ai.common.database.door_session import DoorSqlSession
from ai.common.database.sql_session import DoorRefusalError
from ai.common.schema import Answer, Question

import nodes.rocketride_sql.IValidator as validator
from nodes.rocketride_sql.IGlobal import IGlobal
from nodes.rocketride_sql.IInstance import IInstance

NODE_DIR = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'rocketride_sql'
REPO = Path(__file__).resolve().parents[3]

TOOLS = ('get_data', 'get_schema', 'get_sql', 'execute', 'begin', 'commit', 'rollback', 'dialect', 'refresh_schema')


def _resolved(conn_config):
    """Resolve a stored rocketride_sql config exactly as the node's IGlobal does."""
    return resolveConfig(rocketlib.getServiceSchema('rocketride_sql'), conn_config)


def _query_error(kind, message):
    """Build a DoorQueryError of ``kind`` whatever its constructor takes (rocketlib's; the kind is the contract)."""
    try:
        exc = DoorQueryError(message, kind=kind)
    except TypeError:
        exc = DoorQueryError(message)
    exc.kind = kind
    return exc


# ---------------------------------------------------------------------------
# A fake door: the gateway's operations on SQLite
# ---------------------------------------------------------------------------


class _Pages(list):
    """The gateway's cursor as the node sees it: its pages, iterable, and a context manager that closes it."""

    columns: list = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _OverflowingPages:
    """A cursor the gateway opened and then cannot serve: its first page holds a row over the 64 MiB page cap."""

    columns: list = []

    def __init__(self, sentence):
        self.sentence = sentence

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def __iter__(self):
        raise _query_error('overflow', self.sentence)


def _raises(exc):
    """A callable that raises ``exc`` whatever it is called with."""

    def raise_it(*args, **kwargs):
        raise exc

    return raise_it


class SqliteDatabase:
    """A scoped NodeDatabase over a SQLite file, run as the gateway runs it."""

    def __init__(self, engine, word):
        self.engine = engine
        self.word = word
        self.pipe = PipeConnection(engine)
        self.closed = 0

    def _run(self, fn):
        """Run one operation; R10's refusals and database errors come back as the door's."""
        try:
            return fn()
        except GeneratedQueryInTransactionError as e:
            raise _query_error('generated_in_transaction', str(e)) from None
        except RuntimeError as e:
            if 'exceeded max_execute_rows' in str(e):
                raise _query_error('overflow', str(e)) from None
            raise _query_error('query', str(e)) from None
        except Exception as e:
            raise _query_error('query', str(getattr(e, 'orig', e))) from None

    @property
    def in_transaction(self):
        return self.pipe.in_transaction

    def dialect(self):
        return 'sqlite'

    def execute(self, sql, params=None, *, row_mode='object', max_rows=25000, timeout=300):
        return {'columns': [], **self._run(lambda: self.pipe.execute(sql, params, row_mode, max_rows))}

    def read(self, sql, params=None, *, max_rows=250, timeout=30, generated=False):
        def run():
            if generated and self.pipe.in_transaction:
                raise GeneratedQueryInTransactionError('refused')
            with self.pipe.discarded() as conn:
                return _run_statement(conn, sql, params, 'object', max_rows)

        return {'columns': [], **self._run(run)}

    def cursor(self, sql, params=None, *, generated=False, row_mode='object', timeout=30, page_rows=25000):
        """The gateway's cursor: one statement read once, handed back in pages of ``page_rows``."""

        def run():
            if generated and self.pipe.in_transaction:
                raise GeneratedQueryInTransactionError('refused')
            with self.pipe.discarded() as conn:
                return _run_statement(conn, sql, params, row_mode, 10**9)['rows']

        rows = self._run(run)
        return _Pages([rows[i : i + page_rows] for i in range(0, len(rows), page_rows)])

    def explain(self, sql, *, generated=False):
        return {'valid': True, 'error': None}

    def schema(self, tables=None, *, refresh=False):
        with self.engine.connect() as conn:
            found = inspect(conn)
            return {
                'tables': {
                    name: [
                        {'name': c['name'], 'type': str(c['type']), 'nullable': c['nullable']}
                        for c in found.get_columns(name)
                    ]
                    for name in found.get_table_names()
                }
            }

    def begin(self):
        self._run(self.pipe.begin)

    def commit(self):
        self._run(lambda: self.pipe.finish(commit=True))

    def rollback(self):
        self._run(lambda: self.pipe.finish(commit=False))

    def close(self):
        self.closed += 1
        self.pipe.close()


class Door:
    """``self.database``: the unscoped door, whose ``scope(word)`` gives the scoped one and records the word."""

    def __init__(self, path):
        self.engine = create_engine(f'sqlite:///{path}', poolclass=NullPool, connect_args={'check_same_thread': False})
        event.listen(self.engine, 'connect', _sqlite_driver_leaves_transactions)
        event.listen(self.engine, 'begin', _sqlite_begin)
        self.words = []
        self.scoped = []

    def scope(self, word):
        self.words.append(word)
        scoped = SqliteDatabase(self.engine, word)
        self.scoped.append(scoped)
        return scoped

    def committed(self, table):
        with self.engine.connect() as conn:
            return [tuple(row) for row in conn.exec_driver_sql(f'SELECT * FROM {table} ORDER BY 1')]


class _Node(IInstance):
    """The node, with its door handed in as the engine's ``self.database`` would be."""

    database = None


class _Global(IGlobal):
    """The node's IGlobal, its configuration handed in as the resolver's view would be."""

    config = None


class _Config(dict):
    """The resolver's view, as far as the node reads it: keys, and the node's identity."""

    def __init__(self, values):
        super().__init__(values)
        self.node = SimpleNamespace(id='rocketride_sql_1')


def _node(door, **config):
    """One pipe's instance of rocketride_sql on ``door``, its IGlobal read from ``config`` as beginGlobal reads it."""
    settings = {'scope': '@org', 'table': 't', 'max_attempts': 2, 'db_description': '', 'allow_execute': True, **config}
    glb = _Global.__new__(_Global)
    glb.config = _Config(settings)
    glb.beginGlobal()
    inst = _Node.__new__(_Node)
    inst.IGlobal = glb
    inst.database = door
    inst.instance = SimpleNamespace(pipe=SimpleNamespace(currentObject=object()))
    return inst


@pytest.fixture
def door(tmp_path):
    """A door on a SQLite file holding table t (id INTEGER PRIMARY KEY, v TEXT)."""
    door = Door(tmp_path / 'node.db')
    with door.engine.connect() as conn:
        conn.exec_driver_sql('CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT)')
        conn.commit()
    return door


# ---------------------------------------------------------------------------
# The IGlobal holds only settings; nothing reads a DSN or the environment
# ---------------------------------------------------------------------------


def test_the_iglobal_holds_only_the_settings():
    """Before the database door it built an engine from the env DSN and reflected the schema; now the settings alone."""
    glb = IGlobal.__new__(IGlobal)
    glb.glb = SimpleNamespace(
        logicalType='rocketride_sql',
        connConfig={'table': ' widgets ', 'max_attempts': 3, 'db_description': ' sales ', 'allow_execute': True},
    )
    glb.beginGlobal()
    settings = {'allow_execute', 'max_execute_rows', 'max_validation_attempts', 'db_description', 'table'}
    assert settings <= vars(glb).keys()
    assert (glb.allow_execute, glb.max_validation_attempts, glb.db_description, glb.table) == (
        True,
        3,
        'sales',
        'widgets',
    )
    for gone in ('engine', 'schema', 'db_schema', 'database', '_dsn', 'reflect_lock'):
        assert not hasattr(glb, gone)
    # Nothing it holds is a database's: no engine, connection or session of any kind
    assert not any(type(value).__module__.startswith('sqlalchemy') for value in vars(glb).values())


def test_nothing_in_the_node_reads_a_dsn_or_the_environment():
    """No ai.common.rocketride_db, no environment, no driver: the node names a scope and the server does the rest."""
    for name in ('IGlobal.py', 'IInstance.py', 'IValidator.py', '__init__.py'):
        source = (NODE_DIR / name).read_text(encoding='utf-8')
        for banned in ('rocketride_db', 'os.environ', 'getenv', 'psycopg2', 'resolve_rocketride_dsn', 'depends('):
            assert banned not in source, f'{name} still mentions {banned}'
    assert not (NODE_DIR / 'requirements.txt').exists()


# ---------------------------------------------------------------------------
# The session: one per instance, the door scoped by the configuration
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    'scope, word',
    [('@org', '@org'), ('@team', '@team'), ('@Development', '@Development'), ('', '@org')],
)
def test_the_session_is_the_door_scoped_by_the_configuration(door, scope, word):
    """The configured word goes to self.database.scope(), an empty one as @org (never the caller's own database);
    one session per instance, made on first use.
    """
    inst = _node(door, scope=scope)
    session = inst._sqlSession()
    assert isinstance(session, DoorSqlSession) and session.database == word
    assert inst._sqlSession() is session and door.words == [word]


def test_the_pipe_ending_closes_the_door_it_scoped(door):
    """EndInstance closes the session, and the door with it (the engine also closes every door it built)."""
    inst = _node(door)
    inst.get_schema({})
    inst.endInstance()
    assert door.scoped[0].closed == 1 and inst._session is None


# ---------------------------------------------------------------------------
# The tools and lanes, unchanged, over the door
# ---------------------------------------------------------------------------


def test_the_tools_and_their_descriptions_are_the_shared_nodes():
    """The same nine tools, named for RocketRide SQL as before."""
    inst = _Node.__new__(_Node)
    for tool in TOOLS:
        assert hasattr(_Node, tool)
    assert inst._db_display_name() == 'RocketRide SQL'
    assert 'RocketRide SQL' in _Node.execute.__tool_meta__['description'](inst)


def test_execute_and_a_transaction_across_tool_calls(door):
    """begin, execute, commit as tool calls on one pipe: the door's transaction holds the writes until the commit."""
    inst = _node(door)
    inst.begin({})
    inst.execute({'sql': 'INSERT INTO t (v) VALUES ($1)', 'params': ['kept']})
    assert door.committed('t') == []
    inst.commit({})
    inst.begin({})
    inst.execute({'sql': "INSERT INTO t (v) VALUES ('dropped')"})
    inst.rollback({})
    assert door.committed('t') == [(1, 'kept')]
    assert inst.execute({'sql': 'SELECT v FROM t', 'row_mode': 'array'}) == {'rows': [['kept']], 'affected_rows': 0}


def test_a_failed_statement_reads_as_on_a_customer_database(door):
    """The database's own sentence, without the statement, behind the same prefix."""
    inst = _node(door)
    with pytest.raises(RuntimeError, match='SQL execution failed: no such table: missing'):
        inst.execute({'sql': 'SELECT * FROM missing'})


def test_the_dialect_tool_names_the_doors_dialect(door):
    """SQLite on OSS without a broker; PostgreSQL is still called postgres."""
    assert _node(door).dialect({}) == {'dialect': 'sqlite'}
    pg = _node(door)
    pg._session = DoorSqlSession(SimpleNamespace(dialect=lambda: 'postgresql', in_transaction=False), name='@org')
    assert pg.dialect({}) == {'dialect': 'postgres'}


def test_the_dialect_tool_asks_the_server_and_can_be_refused(door):
    """``dialect`` names the target's real dialect, so it opens the door, and a scope the run cannot reach refuses it.

    Before the door it was the constant 'postgres'; that is not faked back, since a self-hosted server without a
    broker is SQLite. The refusal is the server's sentence, as at any other call (the README says so).
    """
    inst = _node(door, scope='@Ghosts')
    refused = SimpleNamespace(dialect=_raises(DoorRefused('no team named Ghosts in this organization')))
    refused.in_transaction = False
    inst._session = DoorSqlSession(refused, name='@Ghosts')
    with pytest.raises(DoorRefusalError, match='no team named Ghosts'):
        inst.dialect({})


def test_the_schema_tools_say_their_database_field_is_the_scope_word(door):
    """The database field is the scope word (the node never learns the name), and both descriptions say so."""
    inst = _node(door, scope='@team')
    assert inst.get_schema({})['database'] == '@team'
    assert inst.refresh_schema({})['database'] == '@team'
    for tool in (_Node.get_schema, _Node.refresh_schema):
        description = tool.__tool_meta__['description'](inst)
        assert 'The database field is the scope this node reaches' in description
        assert 'not a database name' in description


def test_get_schema_and_refresh_schema_read_the_door(door):
    """The schema comes from the door; refresh_schema reads it again and stamps the time."""
    inst = _node(door)
    assert inst.get_schema({}) == {
        'database': '@org',
        'tables': {'t': {'columns': [{'column': 'id', 'type': 'INTEGER'}, {'column': 'v', 'type': 'TEXT'}]}},
    }
    with door.engine.connect() as conn:
        conn.exec_driver_sql('CREATE TABLE u (n INTEGER)')
        conn.commit()
    refreshed = inst.refresh_schema({})
    assert set(refreshed['tables']) == {'t', 'u'} and refreshed['refreshed_at']


def test_get_data_runs_the_generated_query_through_the_door(door):
    """The question lane's path: the LLM's SQL planned and run read-only, the rows back."""
    with door.engine.connect() as conn:
        conn.exec_driver_sql("INSERT INTO t (v) VALUES ('a'), ('b')")
        conn.commit()
    inst = _node(door)
    inst._buildSQLQueryOnce = lambda question_text, **kwargs: {'isValid': True, 'query': 'SELECT v FROM t ORDER BY v'}
    assert inst.get_data({'question': 'values?'}) == {
        'valid': True,
        'rows': [{'v': 'a'}, {'v': 'b'}],
        'sql': 'SELECT v FROM t ORDER BY v',
        'row_limit': 250,
        'truncated': False,
    }


def test_the_tools_answer_typed_door_rows_as_they_did_on_the_nodes_own_connection(door):
    """The door now hands rows over with their types, and the tool layer shapes them, as on develop.

    Failing first, at the gateway: rows were sanitized there, so the node got '<memory at 0x...>' for a bytea, a
    float for a numeric, strings for dates and text for json. Now ``self.database`` rows carry bytes, Decimal,
    dates, dicts and lists (what rocketlib decodes), and the execute and get_data tools answer what they answered
    on the node's own connection: R10's ``sanitize_row``, a bytea's bytes as text (never a heap address).
    """
    from datetime import date, datetime, timezone
    from decimal import Decimal

    typed = {
        'raw': b'hi\x00',
        'view': memoryview(b'ok'),
        'n': Decimal('1.10'),
        'd': date(2026, 1, 2),
        'ts': datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc),
        'j': {'a': [1, 2]},
        'arr': [1, 2],
        'none': None,
    }
    expected = {
        'raw': 'hi\x00',
        'view': 'ok',
        'n': 1.1,
        'd': '2026-01-02',
        'ts': '2026-01-02T03:04:05+00:00',
        'j': '{"a": [1, 2]}',
        'arr': '[1, 2]',
        'none': None,
    }
    stub = SimpleNamespace(
        in_transaction=False,
        dialect=lambda: 'postgresql',
        execute=lambda sql, params=None, **kwargs: {'columns': list(typed), 'rows': [dict(typed)], 'affected_rows': 0},
        cursor=lambda sql, params=None, **kwargs: _Pages([[dict(typed)]]),
        explain=lambda sql, **kwargs: {'valid': True, 'error': None},
    )
    inst = _node(door)
    inst._session = DoorSqlSession(stub, name='@org')
    assert inst.execute({'sql': 'SELECT * FROM typed'}) == {'rows': [expected], 'affected_rows': 0}
    inst._buildSQLQueryOnce = lambda question_text, **kwargs: {'isValid': True, 'query': 'SELECT * FROM typed'}
    answer = inst.get_data({'question': 'everything?'})
    assert answer['valid'] is True and answer['rows'] == [expected]
    assert '<memory at' not in json.dumps(answer)


def test_get_data_returns_its_limit_of_a_result_the_model_left_unlimited_and_says_it_was_cut(door):
    """``get_data {"question":"list all orders","limit":25000}`` on 30,000 rows, the model writing no LIMIT.

    The tool's limit is applied whatever the query says: 25,000 rows come back and ``truncated`` says there were
    more. The door's cursor is read only to one row past the limit, then closed: its pages are at most 25,000 rows,
    so the second is read and cut.
    """
    with door.engine.connect() as conn:
        conn.exec_driver_sql('CREATE TABLE orders (id INTEGER PRIMARY KEY, item TEXT)')
        conn.exec_driver_sql('INSERT INTO orders (item) VALUES (?)', [(f'item {n}',) for n in range(1, 30001)])
        conn.commit()
    inst = _node(door, table='orders')
    inst._sqlSession()
    database = door.scoped[0]
    served = []
    real_cursor = database.cursor

    def paging_cursor(*args, **kwargs):
        pages = real_cursor(*args, **kwargs)
        served.extend(len(page) for page in pages)
        return pages

    database.cursor = paging_cursor
    inst._buildSQLQueryOnce = lambda question_text, **kwargs: {
        'isValid': True,
        'query': 'SELECT id, item FROM orders ORDER BY id',
    }

    result = inst.get_data({'question': 'list all orders', 'limit': 25000})

    assert result['valid'] is True and result['row_limit'] == 25000 and result['truncated'] is True
    assert len(result['rows']) == 25000
    assert result['rows'][0] == {'id': 1, 'item': 'item 1'} and result['rows'][-1] == {
        'id': 25000,
        'item': 'item 25000',
    }
    assert served == [25000, 5000]


def test_get_data_answers_a_result_the_door_cannot_page_as_a_failed_query(door):
    """One row over the cursor's 64 MiB page cap gives {valid: false, error: <the gateway's sentence>}.

    A database failure answers get_data with {valid: false}; the overflow now does too, in its own words. Fails
    before this change: the overflow was a bare RuntimeError, not a database failure, so get_data raised.
    """
    sentence = 'a row of this result is over the 64 MiB page limit'
    inst = _node(door)
    inst._sqlSession()
    door.scoped[0].cursor = lambda *args, **kwargs: _OverflowingPages(sentence)
    inst._buildSQLQueryOnce = lambda question_text, **kwargs: {'isValid': True, 'query': 'SELECT v FROM t'}
    assert inst.get_data({'question': 'everything'}) == {
        'valid': False,
        'error': sentence,
        'sql': 'SELECT v FROM t',
        'rows': [],
    }


def test_the_questions_lane_writes_the_overflow_sentence(door):
    """On the questions lane the overflow is written as the failed question's message, never a raise."""
    sentence = 'a row of this result is over the 64 MiB page limit'
    inst = _node(door)
    inst._sqlSession()
    door.scoped[0].cursor = lambda *args, **kwargs: _OverflowingPages(sentence)
    inst._buildSQLQueryOnce = lambda question_text, **kwargs: {'isValid': True, 'query': 'SELECT v FROM t'}
    written = {}
    inst.instance = SimpleNamespace(
        getListeners=lambda: ['text'],
        writeText=lambda text: written.update(text=text),
        pipe=SimpleNamespace(currentObject=object()),
    )
    question = Question()
    question.addQuestion('everything')
    inst.writeQuestions(question)
    assert written['text'] == sentence


def test_a_question_is_refused_while_the_pipes_transaction_is_open(door):
    """R10: no generated query inside a transaction, refused before the LLM is asked."""
    inst = _node(door)
    inst.begin({})
    inst._buildSQLQueryOnce = lambda *a, **kw: pytest.fail('the LLM must not be asked')
    with pytest.raises(GeneratedQueryInTransactionError):
        inst.get_sql({'question': 'values?'})
    inst.rollback({})


def test_the_questions_lane_writes_the_result(door):
    """The questions lane: the answer on the text lane, as a customer database writes it."""
    with door.engine.connect() as conn:
        conn.exec_driver_sql("INSERT INTO t (v) VALUES ('a')")
        conn.commit()
    inst = _node(door)
    inst._buildSQLQueryOnce = lambda question_text, **kwargs: {'isValid': True, 'query': 'SELECT v FROM t'}
    written = {}
    inst.instance = SimpleNamespace(
        getListeners=lambda: ['text'],
        writeText=lambda text: written.update(text=text),
        pipe=SimpleNamespace(currentObject=object()),
    )
    question = Question()
    question.addQuestion('values?')
    inst.writeQuestions(question)
    assert written['text'] == str([{'v': 'a'}])


def test_the_answers_lane_creates_its_table_and_inserts(door):
    """A table the door's database lacks is created from the batch's shape, then filled."""
    inst = _node(door, table='orders')
    answer = Answer()
    answer.setAnswer(json.dumps([{'item': 'pen', 'qty': 2}, {'item': 'ink', 'qty': None}]))
    inst.writeAnswers(answer)
    assert door.committed('orders') == [(1, 'pen', 2), (2, 'ink', None)]


def test_the_table_lane_inserts_a_markdown_table(door):
    """The table lane's markdown rows go to the configured table."""
    inst = _node(door)
    inst.writeTable('| v |\n| --- |\n| x |\n| y |')
    assert door.committed('t') == [(1, 'x'), (2, 'y')]


def test_an_insert_batch_inside_a_transaction_joins_it(door):
    """The answers lane inside the pipe's transaction: its rows go with the rollback."""
    inst = _node(door)
    inst.begin({})
    inst._insertData([{'v': 'in the transaction'}])
    assert inst.execute({'sql': 'SELECT v FROM t'})['rows'] == [{'v': 'in the transaction'}]
    inst.rollback({})
    assert door.committed('t') == []


# ---------------------------------------------------------------------------
# The scope setting: its schema, and the validator
# ---------------------------------------------------------------------------


def _services():
    """The node's services.json, read with the node lint's JSONC reader."""
    import importlib.util

    spec = importlib.util.spec_from_file_location('_lint_node_code_rr_sql', REPO / 'scripts' / 'lint-node-code.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return json.loads(module.strip_jsonc((NODE_DIR / 'services.json').read_text(encoding='utf-8')))


def test_the_scope_setting_takes_only_the_resolvers_words():
    """One string, default @org, a pattern that admits '', @me, @team, @org and @<team name> in any case."""
    services = _services()
    scope = services['propertyDefinitions']['rocketridesql.scope']
    assert scope['type'] == 'string' and scope['default'] == '@org' and 'enum' not in scope
    pattern = re.compile(scope['pattern'])
    # A team by its id too: before, =team/t1 was refused
    for word in ('', '@org', '@ORG', '@team', '@me', '@Development', '@Data Science', '=team/t1', '=Team/t-1'):
        assert pattern.fullmatch(word), word
    for word in (
        'org',
        'team',
        'user',
        '@spec',
        '@Public',
        '@user',
        '@a/b',
        'everyone',
        '@',
        '=team/',
        '=team/a/b',
        '=team/.x',
        '=team/@x',
        '=user/u1',
        '=org/o1',
    ):
        assert not pattern.fullmatch(word), word
    assert scope['pattern'] == door_scope_words.SCOPE_PATTERN


def test_target_is_gone():
    """The node has no target setting: the scope names the database on its own.

    The legacy `doorScope` assertion that was here went with the pipeline conversion, which is
    removed: nothing rewrites a stored value, so what the rule named is no longer a thing to hold
    the schema to. What the node itself promises -- that there is no target setting, in either the
    definitions or the properties -- is still checked.
    """
    services = _services()
    assert 'rocketridesql.target' not in services['propertyDefinitions']
    assert 'rocketridesql.target' not in services['properties']


def test_the_resolver_defaults_the_scope_and_refuses_a_target():
    """An absent scope is @org, the database every older pipe used; a stored target names no setting."""
    assert _resolved({})['scope'] == '@org'
    with pytest.raises(ConfigError, match='target'):
        _resolved({'scope': '@team', 'target': 't-1'})


@pytest.mark.parametrize(
    'scope', ['', '@org', '@team', '@me', '@Development', '@ Development', '=team/t1', '=TEAM/t-1']
)
def test_the_validator_accepts_every_scope_word(scope):
    """A scope word draws no warning: whether the run may reach it the server decides at the first call."""
    assert validator.scope_problem(scope) is None


@pytest.mark.parametrize(
    'scope',
    [
        'org',
        'team',
        'nonsense',
        '=user/u1',
        '=org/o1',
        '=team/',
        '=team/a/b',
        '@a/b',
        '@',
        '@spec',
        '@Public',
        '@user',
        '@.',
        '@..',
        '@  ',
        '@a\x01b',
        '@ spec',
    ],
)
def test_the_validator_names_what_is_no_scope_word(scope):
    """The door would refuse it (the server's grammar: @spec, @public and @user too); the person learns it at save.

    A team name is read trimmed, so '.', '..', a blank name, a control character and a reserved word with spaces
    around it are refused here as the server's team-name check refuses them.
    """
    assert 'is not a scope word' in validator.scope_problem(scope)


@pytest.mark.parametrize('old', ['org', ' Team ', 'user'])
def test_a_value_from_before_the_doors_is_refused_like_any_other(old):
    """No rewriting and no advice of its own: it is refused, and the sentence names every form.

    These three used to be told which word replaced them. Nothing converts a stored value any more,
    so they are simply not scope words -- and the sentence they get names @org, which is what the
    commonest of them has to become.
    """
    problem = validator.scope_problem(old)

    assert problem is not None and 'is not a scope word' in problem
    assert '@org' in problem, 'the sentence must still name the word most of these have to become'
    assert 'it is now written' not in problem


@pytest.mark.parametrize('syntax_only', [False, True])
def test_a_scope_the_door_would_refuse_is_a_validation_error(syntax_only):
    """Saving ``{"scope":"nonsense"}`` is an error, as it was when the setting was an enum the resolver checked.

    Fails before this change: a bad word was only a warning, and the pipe saved. Checked in both modes, as the
    resolver's enum check was; nothing connects either way.

    The sentence is the resolver's, not this validator's: the leaf's schema carries the pattern, and the
    resolver holds a value to it while resolving the config -- which happens before a validator is asked
    anything. So what the person reads is the leaf's ``patternDescription``, and the validator is reached only
    by a value the pattern takes.
    """
    v = validator.IValidator()
    v.glb = SimpleNamespace(logicalType='rocketride_sql', connConfig={'scope': 'nonsense'})
    with pytest.raises(ConfigError, match=r'"scope" must be @org \(the default\)'):
        v.validateConfig(syntax_only)

    # A validator of its own: a control's config is resolved once and kept (IGlobalBase.config), so a second glb
    # on the same validator would be judged by the first one's view
    v = validator.IValidator()
    v.glb = SimpleNamespace(logicalType='rocketride_sql', connConfig={'scope': 'org'})
    with pytest.raises(ConfigError, match=r'"scope" must be @org \(the default\)'):
        v.validateConfig(syntax_only)

    # A name one character too long is refused by the VALIDATOR's own rule, in its own words. The leaf
    # carries no maxLength: a length on the leaf bounds the raw value, while the rule is about the
    # trimmed name, so the two disagreed about a padded name (below) until the leaf's length was taken
    # off. The resolver's own 1,024-character cap still bounds what a pattern is searched over.
    v = validator.IValidator()
    v.glb = SimpleNamespace(logicalType='rocketride_sql', connConfig={'scope': '@' + 'a' * 65})
    with pytest.raises(ConfigError, match='at most 64 characters'):
        v.validateConfig(syntax_only)

    # And the value that regressed: a valid 64-character name padded with whitespace the server trims.
    # 86 raw code points, so the leaf's old maxLength of 65 refused it before the name rule could trim
    # it -- a configuration that resolved before this PR and must still resolve.
    v = validator.IValidator()
    v.glb = SimpleNamespace(logicalType='rocketride_sql', connConfig={'scope': '@' + ' ' * 20 + 'a' * 64 + '	'})
    v.validateConfig(syntax_only)

    # A value past the resolver's search cap is refused on its length, which is the only length left
    v = validator.IValidator()
    v.glb = SimpleNamespace(logicalType='rocketride_sql', connConfig={'scope': '@' + 'a' * 1100})
    with pytest.raises(ConfigError, match='at most 1024 characters'):
        v.validateConfig(syntax_only)


@pytest.mark.parametrize('scope', ['@Development', '@org', ''])
def test_the_validator_checks_the_config_and_never_connects(scope):
    """Config only: a scope word passes, and no driver or DSN is touched."""
    v = validator.IValidator()
    v.glb = SimpleNamespace(logicalType='rocketride_sql', connConfig={'scope': scope})
    v.validateConfig()
