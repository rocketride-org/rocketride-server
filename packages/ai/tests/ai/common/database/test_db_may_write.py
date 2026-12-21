# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
A database node writes only on a connection that may write, and reads as its read-only user when it has one.

Reads use the read-only login when the connection gives one and the main login otherwise; writes use the main
login and need May write (``ai.common.database.logins``). A node refuses its own writes on a connection that may
not write before anything is sent, naming the connection, rather than leaving the database to refuse them in words
that name none (or, with no read-only user, to let them through).
"""

from types import SimpleNamespace

import pytest
from rocketlib.credentials import CredentialRefused
from rocketlib.testing.credentials import StandInServer

from ai.common.database.db_connection import TransactionAbortedError
from ai.common.database.db_global_base import DatabaseGlobalBase
from ai.common.database.db_instance_base import DatabaseInstanceBase
from ai.common.database.logins import login_of
from ai.common.database.sql_session import EngineSqlSession


class _Node(DatabaseInstanceBase):
    """A database node's instance with no engine: a session it opens fails the test."""

    def _db_display_name(self) -> str:
        return 'Test'

    def _db_dialect(self) -> str:
        return 'postgresql'

    def _sqlSession(self):
        raise AssertionError('a session was opened: the write reached the database')


def _node(may_write: bool):
    node = _Node.__new__(_Node)
    node.IGlobal = SimpleNamespace(may_write=may_write, connection=SimpleNamespace(name='Sales DB'), table='orders')
    return node


def test_a_node_without_a_write_login_inserts_nothing():
    with pytest.raises(CredentialRefused) as refused:
        _node(False)._insertData([{'id': 1}])

    assert refused.value.code == 'not_allowed'
    assert str(refused.value) == 'Sales DB does not allow writing: turn on May write on the connection'


def test_a_node_with_a_write_login_reaches_its_session():
    with pytest.raises(AssertionError, match='a session was opened'):
        _node(True)._insertData([{'id': 1}])


def _connection(fields):
    return StandInServer({'postgres': fields}, names={'postgres': 'Sales DB'}).credentials('postgres')


def test_the_write_login_is_taken_when_the_connection_may_write():
    login = login_of(
        _connection({'user': 'writer', 'password': 'w', 'readUser': 'reader', 'readPassword': 'r', 'mayWrite': True})
    )

    assert login == ('writer', 'w', True)


@pytest.mark.parametrize('may_write', [None, False])
def test_the_main_login_reads_without_writing_on_a_connection_with_no_read_only_user(may_write):
    fields = {'user': 'owner', 'password': 'o'}
    if may_write is not None:
        fields['mayWrite'] = may_write

    assert login_of(_connection(fields)) == ('owner', 'o', False)


def test_a_raw_write_on_a_connection_that_may_not_write_is_refused_before_it_is_sent():
    node = _node(False)
    node.IGlobal.allow_execute = True

    refused = None
    try:
        node.execute({'sql': 'DELETE FROM orders'})
    except Exception as error:  # noqa: BLE001 - the test reads whatever came out
        refused = error

    assert isinstance(refused, CredentialRefused) and refused.code == 'not_allowed'
    assert str(refused) == 'Sales DB does not allow writing: turn on May write on the connection'


def test_a_raw_read_on_a_connection_that_may_not_write_reaches_its_session():
    node = _node(False)
    node.IGlobal.allow_execute = True

    with pytest.raises(AssertionError, match='a session was opened'):
        node.execute({'sql': 'SELECT * FROM orders'})


def test_the_read_only_login_is_taken_when_the_connection_may_not_write():
    login = login_of(_connection({'readUser': 'reader', 'readPassword': 'r'}))

    assert login == ('reader', 'r', False)


def test_a_connection_handing_no_login_is_refused():
    with pytest.raises(CredentialRefused) as refused:
        login_of(_connection({'host': 'db.example.com'}))

    assert refused.value.code == 'not_allowed' and refused.value.args[0].startswith('Sales DB has no login')


class _Sent(Exception):
    """Raised by a stand-in engine when anything would reach the database."""


class _Engine:
    """An engine that counts its connects and sends nothing."""

    def __init__(self):
        self.dialect = SimpleNamespace(name='mysql')
        self.connects = 0

    def connect(self):
        self.connects += 1
        raise _Sent('reached the database')


class _Global(DatabaseGlobalBase):
    def _connection_params(self, config):
        return dict(config)

    def _build_connection_url(self, params):
        raise AssertionError('never built')


def _sales(fields):
    """A connection allowing the database sales, holding ``fields``."""
    return StandInServer(
        {'postgres': fields}, scopes={'postgres': {'database': ['sales']}}, names={'postgres': 'Sales DB'}
    ).credentials('postgres')


def test_a_node_whose_connection_may_write_keeps_the_read_only_login_for_its_reads():
    glb = _Global.__new__(_Global)
    connection = _sales(
        {'user': 'writer', 'password': 'w', 'readUser': 'reader', 'readPassword': 'r', 'mayWrite': True}
    )

    login = glb._follow_connection(connection, {'database': 'sales', 'table': 't'})

    assert login == ('writer', 'w', True)
    assert getattr(glb, 'read_login', None) == ('reader', 'r', False)


@pytest.mark.parametrize(
    'fields',
    [
        {'user': 'writer', 'password': 'w', 'mayWrite': True},
        {'readUser': 'reader', 'readPassword': 'r'},
        {'user': 'owner', 'password': 'o'},
    ],
)
def test_a_node_with_one_login_has_no_other_to_read_with(fields):
    glb = _Global.__new__(_Global)

    glb._follow_connection(_sales(fields), {'database': 'sales', 'table': 't'})

    assert getattr(glb, 'read_login', None) is None


@pytest.mark.parametrize('call', ['read', 'explain'])
def test_a_generated_query_runs_on_the_read_only_login_when_the_node_holds_one(call):
    glb = _Global.__new__(_Global)
    glb.connection = None
    glb.engine, glb.read_engine = _Engine(), _Engine()
    session = EngineSqlSession(glb)

    try:
        getattr(session, call)('SELECT 1')
    except _Sent:
        pass

    assert (glb.engine.connects, glb.read_engine.connects) == (0, 1)


@pytest.mark.parametrize('call', ['read', 'explain'])
def test_a_generated_query_on_the_read_only_login_is_refused_after_an_unacknowledged_failed_transaction(call):
    glb = _Global.__new__(_Global)
    glb.connection = None
    glb.engine, glb.read_engine = _Engine(), _Engine()
    session = EngineSqlSession(glb)
    session.pipe_connection._ended = True

    with pytest.raises(TransactionAbortedError):
        getattr(session, call)('SELECT 1')

    assert (glb.engine.connects, glb.read_engine.connects) == (0, 0)


def test_a_raw_statement_runs_on_the_write_login():
    glb = _Global.__new__(_Global)
    glb.connection = None
    glb.engine, glb.read_engine = _Engine(), _Engine()

    try:
        EngineSqlSession(glb).execute('INSERT INTO t VALUES (1)', None, 'object', 10)
    except _Sent:
        pass

    assert (glb.engine.connects, glb.read_engine.connects) == (1, 0)


# ---- Raw statements on a connection that may not write run read only, or are refused in a transaction ----


class _DriverConn:
    """A connection of a stand-in driver: every statement it is sent is recorded, and none returns rows."""

    def __init__(self, dialect: str, sent: list):
        self.dialect = SimpleNamespace(name=dialect, driver='')
        self.connection = SimpleNamespace(dbapi_connection=None)
        self.sent = sent
        self.invalidated = False
        self.closed = False

    def exec_driver_sql(self, text, *args, **kwargs):
        self.sent.append(text)
        return SimpleNamespace(returns_rows=False, rowcount=0)

    def begin(self):
        return SimpleNamespace(commit=lambda: None, rollback=lambda: None)

    def commit(self):
        pass

    def rollback(self):
        pass

    def in_transaction(self):
        return False

    def close(self):
        self.closed = True


class _DriverEngine:
    """An engine handing out recording connections of one dialect."""

    def __init__(self, dialect: str):
        self.dialect = SimpleNamespace(name=dialect)
        self.sent: list = []

    def connect(self):
        return _DriverConn(self.dialect.name, self.sent)


def _raw_session(dialect: str, may_write: bool = False):
    """A database node's pipe session on a stand-in driver, its connection named Sales DB."""
    glb = SimpleNamespace(
        engine=_DriverEngine(dialect),
        may_write=may_write,
        connection=SimpleNamespace(name='Sales DB'),
        check_databases=lambda sql: None,
    )
    return EngineSqlSession(glb, transactional=dialect != 'clickhouse'), glb.engine.sent


@pytest.mark.parametrize(
    'dialect, opening',
    [
        ('postgresql', 'SET TRANSACTION READ ONLY'),
        ('mysql', 'START TRANSACTION READ ONLY'),
        ('mariadb', 'START TRANSACTION READ ONLY'),
    ],
)
def test_a_raw_statement_outside_a_transaction_runs_in_a_read_only_one_where_the_database_has_it(dialect, opening):
    session, sent = _raw_session(dialect)

    session.execute('SELECT 1', None, 'object', 10)

    assert sent == [opening, 'SELECT 1']


def test_a_raw_statement_in_an_open_postgresql_transaction_makes_it_read_only_first():
    session, sent = _raw_session('postgresql')
    session.begin()

    session.execute('SELECT 1', None, 'object', 10)
    session.execute('SELECT 2', None, 'object', 10)

    assert sent == ['SET TRANSACTION READ ONLY', 'SELECT 1', 'SET TRANSACTION READ ONLY', 'SELECT 2']


@pytest.mark.parametrize('dialect', ['mysql', 'mariadb'])
def test_a_mysql_transaction_on_a_connection_that_may_not_write_opens_read_only(dialect):
    session, sent = _raw_session(dialect)
    session.begin()

    session.execute('SELECT 1', None, 'object', 10)

    assert sent == ['START TRANSACTION READ ONLY', 'SELECT 1']


@pytest.mark.parametrize('dialect', ['clickhouse', 'sqlite', 'mssql'])
def test_on_any_other_database_a_raw_statement_in_a_transaction_is_refused_and_outside_one_is_sent(dialect):
    session, sent = _raw_session(dialect)
    session.begin()

    with pytest.raises(CredentialRefused) as refused:
        session.execute('SELECT 1', None, 'object', 10)

    assert refused.value.code == 'not_allowed'
    assert str(refused.value) == 'Sales DB does not allow writing: turn on May write on the connection'
    assert sent == []
    session.finish(commit=False)
    if dialect != 'clickhouse':
        session.execute('SELECT 1', None, 'object', 10)
        assert sent == ['SELECT 1']


@pytest.mark.parametrize('dialect', ['postgresql', 'mysql'])
def test_a_connection_that_may_write_sends_its_raw_statements_as_they_are(dialect):
    session, sent = _raw_session(dialect, may_write=True)

    session.execute('SELECT 1', None, 'object', 10)
    session.begin()
    session.execute('SELECT 2', None, 'object', 10)

    assert sent == ['SELECT 1', 'SELECT 2']
