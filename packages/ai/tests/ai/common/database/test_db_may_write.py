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

    try:
        getattr(session, call)('SELECT 1')
    except _Sent:
        pass
    except Exception as refused:  # noqa: BLE001 - the refusal is what the test reads
        assert type(refused).__name__ == 'TransactionAbortedError'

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
