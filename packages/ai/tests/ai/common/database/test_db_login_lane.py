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

"""
DatabaseGlobalBase on the egress proxy's login lane (E6a).

A node whose service declares a database credential has a login under
``credential`` in its config, and ``self.server`` is bound to it: the base
opens its engine with ``self.server.db_engine`` for the node's database and
never asks the node for a DSN. A node that reaches its database only through
its connection has no DSN to fall back on (D4): with none chosen it is
refused. ``self.server`` is the engine's own (rocketlib's ``IGlobalBase``),
fed through the control's config; the gateway behind it is the real
``NodeGateway`` or a recorder handing back a SQLite engine, so ``beginGlobal``
runs whole.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from rocketlib.config import CREDENTIAL_KEY
from rocketlib.gateway import _test_gateway, setNodeGateway
from sqlalchemy import create_engine
from sqlalchemy.pool import NullPool

from ai.common.database import NO_CONNECTION
from ai.common.database import db_global_base as db_global_base_module
from ai.common.database.db_global_base import DatabaseGlobalBase
from ai.egress.client import LOGIN_DRIVERS, NodeGateway, ProxyEndpoints, set_binding_source
from ai.egress.label import NO_BINDING

HEX = '0123456789abcdef0123456789abcdef'
TOKEN = 'per-launch-token'
BINDING = 'b' * 32
PORTS = {'postgres': 7481, 'mysql': 7482, 'mariadb': 7483}


def _login(protocol='postgres'):
    """A login type's resolved value, as the server writes it under ``credential``."""
    return {
        'node': 'db_1',
        'control': f'=control/{HEX}',
        'url': '',
        'host': '127.0.0.1',
        'port': PORTS[protocol],
        'user': f'{protocol}/{HEX}~db_1~write',
        'verify': None,
        'scopes': ['write'],
        'protocol': protocol,
        'type': protocol,
    }


class _LaneGlobal(DatabaseGlobalBase):
    """A node that reaches its database only through its connection, as db_postgres and db_mysql do."""

    def __init__(self, conn_config, **config):
        """
        Args:
            conn_config: The control's config, as the engine hands it over (``credential`` included).
            **config: The node's resolved settings over the defaults.
        """
        self.glb = SimpleNamespace(connConfig=conn_config, logicalType='db_test')
        self._settings = {'database': 'sales', 'table': 't', **config}
        self.dsn_asked = 0

    @property
    def config(self):
        """The node's configuration, as the resolver would hand it over."""
        return self._settings

    def _connection_params(self, config):
        """The database and the table: the rest is the connection's."""
        return {'database': config['database'], 'table': config['table']}

    def _build_connection_url(self, params):
        """No DSN of its own: the node runs with no connection."""
        self.dsn_asked += 1
        raise RuntimeError(NO_CONNECTION)


class _DsnGlobal(_LaneGlobal):
    """A node with a DSN of its own (db_clickhouse, rocketride_sql): SQLite here."""

    def _build_connection_url(self, params):
        """The SQLite DSN."""
        self.dsn_asked += 1
        return 'sqlite:///:memory:'


class _RecordingGateway:
    """Stands in for the data server's gateway: records ``db_engine`` and hands back a SQLite engine."""

    def __init__(self):
        self.calls = []
        self.engine = create_engine('sqlite:///:memory:', poolclass=NullPool)

    def db_engine(self, account, database, **kwargs):
        self.calls.append((account, database, kwargs))
        return self.engine


@pytest.fixture
def recorder():
    """Install the recording gateway; removed after."""
    gateway = _RecordingGateway()
    setNodeGateway(gateway)
    yield gateway
    _test_gateway(None, unset=True)
    gateway.engine.dispose()


def _install(runtime='spawn'):
    """Install the real gateway, for an engine of ``runtime``; removed by the caller."""
    setNodeGateway(
        NodeGateway(
            ProxyEndpoints.from_task_file(
                {'runtime': runtime, 'host': '127.0.0.1', 'ports': {'http': 7480, **PORTS}, 'token': TOKEN}
            )
        )
    )


class _Stop(Exception):
    """Raised by the stand-in driver ``connect``."""


def _handed_to_the_driver(engine):
    """The keyword arguments the engine's driver ``connect`` is handed, after the ``do_connect`` listeners."""
    seen = {}

    def connect(*cargs, **cparams):
        seen.update(cparams)
        raise _Stop

    engine.dialect.connect = connect
    with pytest.raises(_Stop):
        engine.connect()
    return seen


# =============================================================================
# On a login: the lane, for the node's database
# =============================================================================


@pytest.mark.parametrize('protocol', ['postgres', 'mysql', 'mariadb'])
def test_a_login_opens_the_engine_on_the_lane_with_no_password_in_it(protocol):
    _install()
    try:
        node = _LaneGlobal({CREDENTIAL_KEY: _login(protocol)})
        engine = node._open_engine(node._connection_params(node.config))
    finally:
        _test_gateway(None, unset=True)

    # The driver the connection's protocol greets as, the login the server resolved, the node's database
    assert engine.url.drivername == LOGIN_DRIVERS[protocol]
    assert engine.url.username == f'{protocol}/{HEX}~db_1~write'
    assert (engine.url.host, engine.url.port, engine.url.database) == ('127.0.0.1', PORTS[protocol], 'sales')
    assert engine.url.password is None and TOKEN not in engine.url.render_as_string(hide_password=False)
    # It pools nothing, like the base's own engines, and the node was never asked for a DSN
    assert isinstance(engine.pool, NullPool)
    assert node.dsn_asked == 0


def test_under_spawn_each_connection_opens_with_the_token_as_its_password():
    _install()
    try:
        node = _LaneGlobal({CREDENTIAL_KEY: _login()})
        engine = node._open_engine(node._connection_params(node.config))
    finally:
        _test_gateway(None, unset=True)

    assert _handed_to_the_driver(engine)['password'] == TOKEN


def test_under_docker_no_password_and_no_token_is_sent_and_the_user_names_the_binding_part():
    _install('docker')
    try:
        node = _LaneGlobal({CREDENTIAL_KEY: _login()})
        engine = node._open_engine(node._connection_params(node.config))
    finally:
        _test_gateway(None, unset=True)

    # The engine's one listener names the binding part (R396) and nothing else: the proxy knows the engine by its address
    assert len(engine.dialect.dispatch.do_connect) == 1
    handed = _handed_to_the_driver(engine)
    assert 'password' not in handed and 'passwd' not in handed and TOKEN not in repr(handed)
    assert handed['user'] == f'postgres/{HEX}~db_1~write/{NO_BINDING}'

    # A request current where the connection opens is named by its binding
    set_binding_source(lambda: BINDING)
    try:
        handed = _handed_to_the_driver(engine)
    finally:
        set_binding_source(None)
    assert 'password' not in handed and TOKEN not in repr(handed)
    assert handed['user'] == f'postgres/{HEX}~db_1~write/{BINDING}'


def test_begin_global_on_a_login_takes_the_lanes_engine_and_never_asks_for_a_dsn(recorder):
    node = _LaneGlobal({CREDENTIAL_KEY: _login()})

    node.beginGlobal()

    assert recorder.calls == [(_login(), 'sales', {'poolclass': NullPool})]
    assert node.engine is recorder.engine
    assert (node.database, node.table, node.dsn_asked) == ('sales', 't', 0)


def test_validate_config_probes_on_the_lane_with_a_short_connect_timeout(recorder, monkeypatch):
    warnings = []
    monkeypatch.setattr(db_global_base_module, 'warning', warnings.append)
    node = _LaneGlobal({CREDENTIAL_KEY: _login('mysql')})

    node.validateConfig()

    assert recorder.calls == [
        (_login('mysql'), 'sales', {'poolclass': NullPool, 'connect_args': {'connect_timeout': 5}})
    ]
    assert warnings == [] and node.dsn_asked == 0


# =============================================================================
# With none: no fallback (D4)
# =============================================================================


@pytest.mark.parametrize('conn_config', [{}, None, {CREDENTIAL_KEY: 'not a value'}])
def test_a_node_on_its_connection_with_none_chosen_is_refused(recorder, conn_config):
    node = _LaneGlobal(conn_config)

    with pytest.raises(RuntimeError, match='no connection chosen'):
        node.beginGlobal()
    assert recorder.calls == [] and node.engine is None


def test_an_http_credential_is_no_database_login(recorder):
    # A login type's value names its protocol; an HTTP type's does not
    http_value = {k: v for k, v in _login().items() if k not in ('protocol', 'type')}
    node = _LaneGlobal({CREDENTIAL_KEY: http_value})

    assert node._login_credential() is None
    with pytest.raises(RuntimeError, match='no connection chosen'):
        node.beginGlobal()
    assert recorder.calls == []


def test_validate_config_says_the_node_has_no_connection(recorder, monkeypatch):
    warnings = []
    monkeypatch.setattr(db_global_base_module, 'warning', warnings.append)

    _LaneGlobal({}).validateConfig()

    assert warnings == [NO_CONNECTION] and recorder.calls == []


# =============================================================================
# A node with a DSN of its own keeps it
# =============================================================================


def test_a_node_with_a_dsn_of_its_own_opens_it_and_never_reaches_the_lane(recorder):
    node = _DsnGlobal({})

    node.beginGlobal()

    assert node.engine.url.drivername == 'sqlite' and node.dsn_asked == 1
    assert recorder.calls == []
