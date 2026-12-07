# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
db_mysql (and its MariaDB entry) fetches its connection when the pipeline starts and opens its engine on that login.

The engine is a stand-in that records what it was given, so no MySQL driver
is needed. The stand-in server and the node are imported inside the tests,
so the module collects without the engine's library.
"""

import importlib
import os
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock

import pytest

NODE = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'db_mysql'
PACKAGE = '_db_mysql_connection'
PASSWORD = 'mysql-test-password'  # gitleaks:allow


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


class _Engine:
    """Stand-in for the SQLAlchemy engine: its URL and its dispose."""

    def __init__(self, url):
        self.url = url
        self.disposed = False

    def dispose(self):
        self.disposed = True


def _node(module, server, logical_type='db_mysql'):
    """The node's IGlobal for one entry, with the stand-in as its server and a stand-in engine."""

    class _Global(module.IGlobal):
        def _create_engine(self, url, **kwargs):
            self.recorded = kwargs
            return _Engine(url)

        @property
        def server(self):
            return server

        @property
        def config(self):
            return types.SimpleNamespace(node=types.SimpleNamespace(provider=logical_type))

    return _Global.__new__(_Global)


FIELDS = {
    'host': 'db.example.com',
    'port': '3307',
    'user': 'writer',
    'password': PASSWORD,
    'sslmode': 'verify-full',
    'sslrootcert': '-----BEGIN CERTIFICATE-----\nCA\n-----END CERTIFICATE-----\n',
}


@pytest.mark.parametrize(('logical_type', 'kind'), [('db_mysql', 'mysql'), ('db_mariadb', 'mariadb')])
def test_the_engine_opens_on_the_fetched_login_and_end_global_removes_its_files(module, logical_type, kind):
    from rocketlib.testing.credentials import StandInServer

    server = StandInServer({kind: FIELDS})
    node = _node(module, server, logical_type)

    node.engine = node._open_engine({'database': 'sales', 'table': 'orders'})

    assert server.fetches == [(kind, ())], 'one fetch, of the entry own type, when the engine opens'
    url = node.engine.url
    assert url.drivername == f'{kind}+pymysql'
    assert (url.username, url.password, url.host, url.port, url.database) == (
        'writer',
        PASSWORD,
        'db.example.com',
        3307,
        'sales',
    )
    args = node.recorded['connect_args']
    root = node.__dict__['_pem_files'][0]
    assert open(root, encoding='utf-8').read() == FIELDS['sslrootcert']
    assert args['ssl_ca'] == root and args['ssl_verify_cert'] is True and args['ssl_verify_identity'] is True

    node.endGlobal()
    assert node.engine is None and not os.path.exists(root)


def test_a_connection_with_no_tls_mode_connects_without_tls(module):
    from rocketlib.testing.credentials import StandInServer

    server = StandInServer({'mysql': {**FIELDS, 'sslmode': '', 'sslrootcert': ''}})
    node = _node(module, server)

    node.engine = node._open_engine({'database': 'sales', 'table': 'orders'})

    args = node.recorded['connect_args']
    assert not {'ssl', 'ssl_ca', 'ssl_verify_cert'} & set(args)
    node.endGlobal()


def test_a_refused_fetch_fails_the_start_with_its_code(module):
    from rocketlib.testing.credentials import CredentialRefused, StandInServer

    server = StandInServer({'mysql': FIELDS})
    server.refuse('mysql', 'not_chosen', 'No connection is chosen for this node')

    with pytest.raises(CredentialRefused) as refused:
        _node(module, server)._open_engine({'database': 'sales', 'table': 'orders'})

    assert refused.value.code == 'not_chosen'


def test_the_node_imports_nothing_of_the_egress_proxy():
    for name in ('IGlobal.py', 'IInstance.py'):
        assert 'ai.egress' not in (NODE / name).read_text(encoding='utf-8'), name
