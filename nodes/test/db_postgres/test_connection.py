# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""db_postgres fetches its PostgreSQL connection when the pipeline starts and opens its engine on that login."""

import importlib
import os
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from rocketlib.testing.credentials import CredentialRefused, StandInServer

NODE = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'db_postgres'
PACKAGE = '_db_postgres_connection'
PASSWORD = 'pg-test-password'  # gitleaks:allow


@pytest.fixture
def module(monkeypatch):
    """The node's IGlobal module, loaded from source under a package of its own, with ``depends`` stood in."""
    package = types.ModuleType(PACKAGE)
    package.__path__ = [str(NODE)]
    monkeypatch.setitem(sys.modules, PACKAGE, package)
    monkeypatch.setitem(sys.modules, 'depends', MagicMock())
    monkeypatch.delitem(sys.modules, f'{PACKAGE}.IGlobal', raising=False)
    loaded = importlib.import_module(f'{PACKAGE}.IGlobal')
    monkeypatch.setitem(sys.modules, f'{PACKAGE}.IGlobal', loaded)
    return loaded


def _node(module, server):
    """The node's IGlobal with the stand-in as its server."""

    class _Global(module.IGlobal):
        def _create_engine(self, url, **kwargs):
            self.recorded = kwargs
            return super()._create_engine(url, **kwargs)

        @property
        def server(self):
            return server

    return _Global.__new__(_Global)


def _served(grants, allowed=('sales',)):
    """A stand-in server serving ``grants``, each connection allowing the databases ``allowed``."""
    return StandInServer(
        grants, scopes={kind: {'database': list(allowed)} for kind in grants}, names={'postgres': 'Sales DB'}
    )


FIELDS = {
    'host': 'db.example.com',
    'port': '5433',
    'user': 'writer',
    'password': PASSWORD,
    'sslmode': 'verify-full',
    'sslrootcert': '-----BEGIN CERTIFICATE-----\nCA\n-----END CERTIFICATE-----\n',
}


def test_the_engine_opens_on_the_fetched_login_and_end_global_removes_its_files(module):
    server = _served({'postgres': FIELDS})
    node = _node(module, server)

    node.engine = node._open_engine({'database': 'sales', 'table': 'orders'})

    assert server.fetches == ['postgres'], 'one fetch, when the engine opens'
    url = node.engine.url
    assert (url.username, url.password, url.database) == ('writer', PASSWORD, 'sales')
    args = node.recorded['connect_args']
    # The host and its port reach libpq as its own lists
    assert (args['host'], args['port']) == ('db.example.com', '5433')
    root = node.__dict__['_pem_files'][0]
    assert open(root, encoding='utf-8').read() == FIELDS['sslrootcert']
    assert args['sslmode'] == 'verify-full'
    assert args['passfile'] == os.devnull and args['gssencmode'] == 'disable'

    node.endGlobal()
    assert node.engine is None and not os.path.exists(root)


def test_the_login_has_a_finite_timeout_that_the_caller_can_shorten(module):
    node = _node(module, _served({'postgres': FIELDS}))

    node._open_engine({'database': 'sales', 'table': 'orders'})
    assert node.recorded['connect_args']['connect_timeout'] == module.CONNECT_TIMEOUT

    node._open_engine({'database': 'sales', 'table': 'orders'}, connect_args={'connect_timeout': 5})
    assert node.recorded['connect_args']['connect_timeout'] == 5
    node.endGlobal()


def test_a_failed_start_removes_the_files_it_wrote(module, monkeypatch):
    node = _node(module, _served({'postgres': FIELDS}))

    written = []

    def failing_start(self):
        self.engine = self._open_engine({'database': 'sales', 'table': 'orders'})
        written.extend(self._pem_files)
        raise ConnectionError('the first connection failed')

    monkeypatch.setattr(module.DatabaseGlobalBase, 'beginGlobal', failing_start)

    with pytest.raises(ConnectionError):
        node.beginGlobal()

    assert written and not any(os.path.exists(path) for path in written)
    assert node.engine is None


def test_the_save_time_probe_disposes_of_its_engine_and_removes_its_files(module, monkeypatch):
    node = _node(module, _served({'postgres': FIELDS}))
    monkeypatch.setattr(
        type(node), 'config', property(lambda self: {'database': 'sales', 'table': 'orders'}), raising=False
    )

    # The probe's engine fails to connect, as an unreachable server does; nothing is dialled
    engines = []

    def unreachable(self, url, **kwargs):
        engine = MagicMock()
        engine.connect.side_effect = ConnectionError('the database cannot be reached')
        engines.append(engine)
        return engine

    monkeypatch.setattr(type(node), '_create_engine', unreachable)
    warned = []
    monkeypatch.setattr(importlib.import_module('ai.common.database.db_global_base'), 'warning', warned.append)
    written = []
    pem_file = node._pem_file

    def recorded(pem):
        written.append(pem_file(pem))
        return written[-1]

    node._pem_file = recorded

    node.validateConfig()

    assert warned, 'the failed probe is reported'
    [engine] = engines
    engine.dispose.assert_called_once_with()
    assert written and not any(os.path.exists(path) for path in written), 'no certificate file is left on disk'


def test_a_refused_fetch_fails_the_start_with_its_code(module):
    server = _served({'postgres': FIELDS})
    server.refuse('postgres', 'not_chosen', 'No connection is chosen for this node')

    with pytest.raises(CredentialRefused) as refused:
        _node(module, server)._open_engine({'database': 'sales', 'table': 'orders'})

    assert refused.value.code == 'not_chosen'


def test_the_node_imports_nothing_of_the_egress_proxy():
    for name in ('IGlobal.py', 'IInstance.py'):
        assert 'ai.credentials' not in (NODE / name).read_text(encoding='utf-8'), name


def test_a_host_with_its_own_port_and_several_hosts_reach_libpq_as_lists(module):
    server = _served({'postgres': {**FIELDS, 'host': 'db1.example.com,db2.example.com:5434', 'sslrootcert': ''}})
    node = _node(module, server)

    node.engine = node._open_engine({'database': 'sales', 'table': 'orders'})

    args = node.recorded['connect_args']
    assert (args['host'], args['port']) == ('db1.example.com,db2.example.com', '5433,5434')
    node.endGlobal()


# =============================================================================
# The database and the login the connection allows
# =============================================================================


def test_a_node_naming_no_database_opens_the_one_its_connection_allows(module):
    node = _node(module, _served({'postgres': FIELDS}))
    params = {'database': '', 'table': 'orders'}

    node.engine = node._open_engine(params)

    assert node.engine.url.database == 'sales'
    assert params['database'] == 'sales', 'the node reads the database it opened from its params'
    node.endGlobal()


def test_a_database_the_connection_does_not_allow_is_refused_before_an_engine_is_opened(module):
    node = _node(module, _served({'postgres': FIELDS}))

    with pytest.raises(CredentialRefused) as refused:
        node._open_engine({'database': 'hr', 'table': 'orders'})

    assert refused.value.code == 'not_allowed'
    assert str(refused.value) == 'Sales DB (yours) does not allow hr'
    assert not hasattr(node, 'recorded'), 'an engine was created for a database the connection does not allow'


def test_a_node_naming_no_database_on_a_connection_allowing_several_is_refused(module):
    node = _node(module, _served({'postgres': FIELDS}, allowed=('sales', 'hr')))

    with pytest.raises(CredentialRefused) as refused:
        node._open_engine({'database': '', 'table': 'orders'})

    assert str(refused.value) == 'Sales DB (yours) allows more than one database: choose one'


#: A connection without May write, as the server serves it: the read-only login alone.
READ_ONLY = {key: value for key, value in FIELDS.items() if key not in ('user', 'password')} | {
    'readUser': 'reader',
    'readPassword': 'read-password',
}


def test_a_connection_that_may_not_write_logs_in_as_its_read_only_user(module):
    node = _node(module, _served({'postgres': READ_ONLY}))

    node.engine = node._open_engine({'database': 'sales', 'table': 'orders'})

    url = node.engine.url
    assert (url.username, url.password) == ('reader', 'read-password')
    assert node.may_write is False
    node.endGlobal()


def test_a_connection_that_may_write_logs_in_as_its_user(module):
    fields = {**FIELDS, 'readUser': 'reader', 'readPassword': 'read-password', 'mayWrite': True}
    node = _node(module, _served({'postgres': fields}))

    node.engine = node._open_engine({'database': 'sales', 'table': 'orders'})

    assert node.engine.url.username == 'writer'
    assert node.may_write is True
    node.endGlobal()


def test_a_connection_that_may_write_keeps_its_read_only_user_for_the_reads(module):
    fields = {**FIELDS, 'readUser': 'reader', 'readPassword': 'read-password', 'mayWrite': True}
    node = _node(module, _served({'postgres': fields}))
    params = {'database': 'sales', 'table': 'orders'}

    node.engine = node._open_engine(params)
    node.read_engine = node._engine_on(node.read_login, params)

    assert (node.engine.url.username, node.read_engine.url.username) == ('writer', 'reader')
    assert node.read_engine.url.password == 'read-password' and node.read_engine.url.database == 'sales'
    node.endGlobal()
    assert node.read_engine is None


def test_a_connection_with_no_read_only_user_reads_as_its_user_and_may_not_write(module):
    node = _node(module, _served({'postgres': FIELDS}))

    node.engine = node._open_engine({'database': 'sales', 'table': 'orders'})

    assert node.engine.url.username == 'writer' and node.may_write is False and node.read_login is None
    node.endGlobal()
