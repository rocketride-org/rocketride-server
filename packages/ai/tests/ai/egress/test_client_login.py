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
Tests for the node side of the egress proxy's login lane in ai.egress.client (E6a).

A database node logs in at the proxy's listener for its protocol as the
connection's login (``<type>/<label>``, resolved by the server) with no
password of its own: under spawn the engine's token is the password, added
as each connection opens. These tests build real SQLAlchemy engines and stop
each connection at the driver's ``connect``, so what the driver would be
handed is checked without a database.
"""

from __future__ import annotations

import os

import pytest

from ai.egress.client import (
    LISTENERS,
    LOGIN_DRIVERS,
    EgressConfigError,
    NodeGateway,
    ProxyEndpoints,
    db_connect,
    db_engine,
    db_params,
)

HEX = '0123456789abcdef0123456789abcdef'
CONTROL_ID = f'=control/{HEX}'
TOKEN = 'per-launch-token'

#: The proxy's listener port per login protocol in these tests.
PORTS = {'postgres': 7481, 'mysql': 7482, 'mariadb': 7483}


def _endpoints(runtime='spawn', **overrides):
    """This engine's proxy, with a listener per login protocol."""
    section = {
        'runtime': runtime,
        'host': '127.0.0.1',
        'ports': {'http': 7480, **PORTS},
        'token': TOKEN,
        **({'ca': '/etc/rr/egress-ca.pem'} if runtime == 'k8s' else {}),
    }
    section.update(overrides)
    return ProxyEndpoints.from_task_file(section)


def _login(protocol='postgres', **overrides):
    """A login type's resolved value, as the server's ``credential_value`` computes it."""
    value = {
        'node': 'db_1',
        'control': CONTROL_ID,
        'url': '',
        'host': '127.0.0.1',
        'port': PORTS[protocol],
        'user': f'{protocol}/{HEX}~db_1~write',
        'verify': None,
        'scopes': ['write'],
        'protocol': protocol,
        'type': protocol,
    }
    value.update(overrides)
    return value


class _Stop(Exception):
    """Raised by the stand-in driver ``connect``: nothing past it runs."""


def _handed_to_the_driver(engine):
    """
    Open a connection on ``engine`` and return the keyword arguments its driver's ``connect`` was handed.

    The dialect's ``connect`` is replaced on this engine only, after the
    ``do_connect`` listeners ran, so the password the hook added is seen.
    """
    seen = {}

    def connect(*cargs, **cparams):
        seen.update(cparams)
        raise _Stop

    engine.dialect.connect = connect
    with pytest.raises(_Stop):
        engine.connect()
    return seen


# =============================================================================
# The listener
# =============================================================================


def test_the_mariadb_listener_is_one_an_engine_may_reach():
    assert 'mariadb' in LISTENERS
    assert _endpoints().address('mariadb') == '127.0.0.1:7483'


# =============================================================================
# db_params
# =============================================================================


def test_a_localhost_listener_is_pinned_to_the_loopback_address():
    """A loopback bind hands engines ``localhost``: hostaddr pins 127.0.0.1, so PGHOSTADDR cannot redirect the login."""
    params = db_params(_endpoints(), {**_login(), 'host': 'localhost'}, 'sales')
    assert (params['host'], params['hostaddr']) == ('localhost', '127.0.0.1')


def test_postgres_params_name_the_listener_the_login_and_the_database_and_no_password():
    params = db_params(_endpoints(), _login(), 'sales')

    assert params == {
        'host': '127.0.0.1',
        'port': 7481,
        'user': f'postgres/{HEX}~db_1~write',
        'dbname': 'sales',
        # Every libpq parameter the engine's environment could set to change
        # where it connects or how it logs in is given, since explicit wins:
        # PGHOSTADDR, PGSSLMODE (the hop is loopback, no TLS), PGGSSENCMODE,
        # PGOPTIONS and PGPASSFILE
        'hostaddr': '127.0.0.1',
        'sslmode': 'disable',
        'gssencmode': 'disable',
        'options': '',
        'passfile': os.devnull,
    }
    assert 'password' not in params and TOKEN not in repr(params)


@pytest.mark.parametrize('protocol', ['mysql', 'mariadb'])
def test_mysql_and_mariadb_params_take_the_database_by_its_pymysql_name_and_no_sslmode(protocol):
    params = db_params(_endpoints(), _login(protocol), 'crm', protocol=protocol)

    assert params == {
        'host': '127.0.0.1',
        'port': PORTS[protocol],
        'user': f'{protocol}/{HEX}~db_1~write',
        'database': 'crm',
    }


def test_a_port_given_as_text_is_read_as_a_number():
    assert db_params(_endpoints(), _login(port='7481'), 'sales')['port'] == 7481


@pytest.mark.parametrize(
    'value, protocol, match',
    [
        (dict(_login(), protocol=None), None, 'no database login'),
        (dict(_login(), protocol='redis'), None, 'no database login'),
        (_login('mysql'), 'postgres', 'a mysql login, not a postgres one'),
        ({k: v for k, v in _login().items() if k != 'port'}, None, 'no usable listener'),
        (_login(port='not a port'), None, 'no usable listener'),
        (_login(user=''), None, 'no listener host or login user'),
        (_login(host=''), None, 'no listener host or login user'),
    ],
)
def test_a_value_that_is_no_usable_login_is_refused(value, protocol, match):
    with pytest.raises(EgressConfigError, match=match):
        db_params(_endpoints(), value, 'sales', protocol=protocol)


def test_the_tls_hop_of_k8s_is_refused_rather_than_sent_in_plain_text():
    with pytest.raises(EgressConfigError, match='k8s'):
        db_params(_endpoints('k8s'), _login(), 'sales')


# =============================================================================
# db_engine
# =============================================================================


@pytest.mark.parametrize('protocol', ['postgres', 'mysql', 'mariadb'])
def test_an_engine_takes_the_driver_of_its_protocol_and_no_password(protocol):
    engine = db_engine(_endpoints(), _login(protocol), 'sales')

    assert engine.url.drivername == LOGIN_DRIVERS[protocol]
    assert engine.url.username == f'{protocol}/{HEX}~db_1~write'
    assert (engine.url.host, engine.url.port, engine.url.database) == ('127.0.0.1', PORTS[protocol], 'sales')
    assert engine.url.password is None
    assert TOKEN not in engine.url.render_as_string(hide_password=False)


def test_the_drivers_are_the_ones_each_listener_greets_as():
    assert LOGIN_DRIVERS == {'postgres': 'postgresql+psycopg2', 'mysql': 'mysql+pymysql', 'mariadb': 'mariadb+pymysql'}


def test_a_postgres_engine_asks_for_no_tls_on_the_loopback_hop_and_a_mysql_one_sets_nothing():
    assert dict(db_engine(_endpoints(), _login(), 'sales').url.query) == {
        'hostaddr': '127.0.0.1',
        'sslmode': 'disable',
        'gssencmode': 'disable',
        'options': '',
        'passfile': os.devnull,
    }
    assert dict(db_engine(_endpoints(), _login('mysql'), 'sales').url.query) == {}


def test_the_login_survives_the_url_whole_its_slash_escaped():
    engine = db_engine(_endpoints(), _login(), 'sales db')
    rendered = engine.url.render_as_string()

    # "/" in the user part would end the authority: it is escaped there, and the driver gets it back as it was
    assert rendered.startswith(f'postgresql+psycopg2://postgres%2F{HEX}~db_1~write@127.0.0.1:7481/')
    assert _handed_to_the_driver(engine)['user'] == f'postgres/{HEX}~db_1~write'


def test_an_explicit_driver_wins():
    engine = db_engine(_endpoints(), _login('mariadb'), 'crm', driver='mysql+pymysql')
    assert engine.url.drivername == 'mysql+pymysql'


def test_create_engine_arguments_pass_through():
    from sqlalchemy.pool import NullPool

    engine = db_engine(_endpoints(), _login(), 'sales', poolclass=NullPool)
    assert isinstance(engine.pool, NullPool)


@pytest.mark.parametrize('protocol', ['postgres', 'mysql', 'mariadb'])
def test_under_spawn_the_token_is_the_password_of_each_connection_as_it_opens(protocol):
    handed = _handed_to_the_driver(db_engine(_endpoints(), _login(protocol), 'sales'))

    assert handed['password'] == TOKEN
    assert handed['user'] == f'{protocol}/{HEX}~db_1~write'
    assert handed['host'] == '127.0.0.1' and handed['port'] == PORTS[protocol]


def test_under_docker_no_hook_is_installed_and_no_password_is_sent():
    engine = db_engine(_endpoints('docker'), _login(), 'sales')

    assert not engine.dialect.dispatch.do_connect
    assert 'password' not in _handed_to_the_driver(engine)


def test_under_spawn_the_hook_is_the_engines_one_do_connect_listener():
    assert len(db_engine(_endpoints(), _login(), 'sales').dialect.dispatch.do_connect) == 1


# =============================================================================
# db_connect
# =============================================================================


def _recording_connect(calls):
    """A driver ``connect`` that records its keyword arguments and returns a stand-in connection."""

    def connect(**kwargs):
        calls.append(kwargs)
        return 'connection'

    return connect


def test_a_raw_connection_gets_the_params_and_under_spawn_the_token_as_password():
    calls = []

    assert db_connect(_endpoints(), _login(), _recording_connect(calls), 'sales', connect_timeout=3) == 'connection'
    assert calls == [
        {
            'host': '127.0.0.1',
            'port': 7481,
            'user': f'postgres/{HEX}~db_1~write',
            'dbname': 'sales',
            'hostaddr': '127.0.0.1',
            'sslmode': 'disable',
            'gssencmode': 'disable',
            'options': '',
            'passfile': os.devnull,
            'connect_timeout': 3,
            'password': TOKEN,
        }
    ]


def test_under_docker_a_raw_connection_sends_no_password():
    calls = []
    db_connect(_endpoints('docker'), _login('mysql'), _recording_connect(calls), 'crm')

    assert calls == [{'host': '127.0.0.1', 'port': 7482, 'user': f'mysql/{HEX}~db_1~write', 'database': 'crm'}]


@pytest.mark.parametrize(
    'key',
    ['host', 'port', 'user', 'password', 'passwd', 'dbname', 'sslmode', 'hostaddr', 'dsn', 'service', 'unix_socket'],
)
def test_the_caller_cannot_set_what_the_lane_sets(key):
    calls = []
    with pytest.raises(EgressConfigError, match='sets'):
        db_connect(_endpoints(), _login(), _recording_connect(calls), 'sales', **{key: 'x'})
    assert calls == []


# =============================================================================
# NodeGateway
# =============================================================================


def test_the_gateway_builds_the_engine_and_the_raw_connection_from_its_endpoints():
    gateway = NodeGateway(_endpoints())
    calls = []

    engine = gateway.db_engine(_login('mariadb'), 'crm')
    gateway.db_connect(_login(), _recording_connect(calls), 'sales')

    assert engine.url.drivername == 'mariadb+pymysql'
    assert _handed_to_the_driver(engine)['password'] == TOKEN
    assert calls[0]['password'] == TOKEN and calls[0]['dbname'] == 'sales'
    assert TOKEN not in repr(gateway)


@pytest.mark.parametrize('method', ['db_engine', 'db_connect'])
def test_the_gateway_refuses_a_bare_name_without_repeating_it(method):
    gateway = NodeGateway(_endpoints())
    args = ('secret-looking-name', 'sales') if method == 'db_engine' else ('secret-looking-name', print, 'sales')
    with pytest.raises(EgressConfigError) as raised:
        getattr(gateway, method)(*args)
    assert 'secret-looking-name' not in str(raised.value)
