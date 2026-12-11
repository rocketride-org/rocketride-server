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
ClickHouse on a ClickHouse connection: Sign in with "connection" logs in with the host and login the server holds.

Such a node asks the server for its ``clickhouse`` connection when the control starts, holds it on the IGlobal
instance, and builds its DSN from the connection's host, port, user, password and TLS, with its own database. The
settings mode (an empty password included: ClickHouse lets a user in without one), and a stored configuration with
no authMode, ask for no connection and run exactly as before. The config is resolved by the real resolver against
the real services.json, as test_clickhouse_dsn resolves it; the engine is a recording stand-in, so nothing reaches a
network.
"""

import contextlib
import json
from pathlib import Path

import pytest
from rocketlib.testing.credentials import StandInServer

from .test_clickhouse_dsn import _load_node, _resolve

SERVICES = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'db_clickhouse' / 'services.json'

#: The password every connection in these tests holds: no error may name it
SECRET = 'conn-secret-placeholder'

#: A ClickHouse Cloud connection: TLS on, its native TLS port given
CLOUD = {'host': 'abc123.example.clickhouse.cloud', 'port': 9440, 'user': 'reader', 'password': SECRET, 'tls': True}

#: The node's stored config on the connection mode: no password of its own, its own database
ON_CONNECTION = {'authMode': 'connection', 'database': 'analytics', 'table': 'events'}


@pytest.fixture(scope='module')
def IGlobal():
    """The real db_clickhouse IGlobal, loaded under a synthetic package as test_clickhouse_dsn loads it."""
    with _load_node() as IGlobal:
        yield IGlobal


class _Engine:
    """An engine that opens a connection to nothing: the start's schema reflection runs on it."""

    disposed = False

    def connect(self):
        return contextlib.nullcontext(object())

    def dispose(self):
        self.disposed = True


@pytest.fixture
def engines():
    """Every DSN the node opened an engine on, in order."""
    return []


def _node(IGlobal, stored: dict, served: StandInServer, engines: list):
    """The real IGlobal on ``stored``, resolved as the engine resolves it, served by ``served``: not yet started."""

    class _Node(IGlobal):
        config = _resolve(stored)
        server = served

        def _create_engine(self, url, **kwargs):
            engines.append(url)
            return _Engine()

        def _getDatabaseSchema(self, conn):
            return {}

        def _getTableSchema(self, conn, table, *, publish=True):
            return []

    return _Node()


def _services() -> dict:
    """The node's services.json: JSON with ``//`` comment lines."""
    lines = [line for line in SERVICES.read_text(encoding='utf-8').splitlines() if not line.strip().startswith('//')]
    return json.loads('\n'.join(lines))


# ==== The service file ================================================================


def test_the_service_declares_a_clickhouse_connection_for_the_connection_mode_only():
    services = _services()
    block = services['credentials']
    assert block['type'] == 'clickhouse' and block['label'] == 'ClickHouse' and block['description']
    assert block['when'] == {'authMode': ['connection']}
    assert block['properties'] == [
        'clickhouse_connection.host',
        'clickhouse_connection.port',
        'clickhouse_connection.user',
        'clickhouse_connection.password',
        'clickhouse_connection.tls',
    ]
    definitions = services['propertyDefinitions']
    assert definitions['clickhouse_connection.password']['secret'] is True
    assert definitions['clickhouse_connection.password']['trim'] is False
    assert definitions['clickhouse_connection.host']['required'] is True
    # Sign in with is a root setting, "settings" unless a pipeline says otherwise
    assert 'clickhouse.authMode' in services['properties']
    assert definitions['clickhouse.authMode']['default'] == 'settings'
    assert [choice[0] for choice in definitions['clickhouse.authMode']['enum']] == ['settings', 'connection']
    # The node keeps its own settings
    for own in ('host', 'user', 'password', 'tls', 'database', 'table'):
        assert f'clickhouse.{own}' in definitions, own


def test_a_stored_configuration_with_no_sign_in_choice_uses_its_own_settings():
    assert _resolve({})['authMode'] == 'settings'


# ==== The connection mode ================================================================


def test_on_the_connection_the_node_fetches_its_type_once_and_logs_in_with_it(IGlobal, engines):
    """Red on the code before the connection mode: no fetch, and the DSN is the node's own localhost default."""
    served = StandInServer({'clickhouse': CLOUD})
    node = _node(IGlobal, ON_CONNECTION, served, engines)

    node.beginGlobal()

    assert served.fetches == [('clickhouse', ())]
    assert engines == [
        f'clickhouse+native://reader:{SECRET}@abc123.example.clickhouse.cloud:9440/analytics?secure=true'
    ]
    # The database and the table are still the node's own
    assert (node.database, node.table) == ('analytics', 'events')
    assert node.connection is not None

    node.endGlobal()
    assert node.connection is None


def test_a_connection_with_no_port_user_or_password_uses_the_drivers_defaults(IGlobal, engines):
    served = StandInServer({'clickhouse': {'host': 'ch.internal', 'user': '', 'password': '', 'tls': False}})
    node = _node(IGlobal, {'authMode': 'connection'}, served, engines)

    node.beginGlobal()

    assert engines == ['clickhouse+native://default:@ch.internal/default']


def test_a_connection_with_tls_and_no_port_takes_the_native_tls_port(IGlobal, engines):
    served = StandInServer({'clickhouse': {'host': 'ch.example.com', 'user': 'u', 'password': SECRET, 'tls': True}})
    _node(IGlobal, {'authMode': 'connection'}, served, engines).beginGlobal()

    assert engines == [f'clickhouse+native://u:{SECRET}@ch.example.com:9440/default?secure=true']


def test_a_bare_ipv6_host_is_bracketed_beside_its_port(IGlobal, engines):
    served = StandInServer({'clickhouse': {'host': '::1', 'port': 9000, 'user': 'u', 'password': ''}})
    _node(IGlobal, {'authMode': 'connection'}, served, engines).beginGlobal()

    assert engines == ['clickhouse+native://u:@[::1]:9000/default']


@pytest.mark.parametrize(
    ('tls', 'expected'),
    [
        (False, 'clickhouse+native://u:@[::1]/default'),
        (True, 'clickhouse+native://u:@[::1]:9440/default?secure=true'),
    ],
)
def test_a_bare_ipv6_host_with_no_port_is_bracketed_too(IGlobal, engines, tls, expected):
    """Red on the code that bracketed only beside a port: the DSN read ``@::1/``, which SQLAlchemy cannot parse."""
    served = StandInServer({'clickhouse': {'host': '::1', 'port': None, 'user': 'u', 'password': '', 'tls': tls}})
    _node(IGlobal, {'authMode': 'connection'}, served, engines).beginGlobal()

    assert engines == [expected]


@pytest.mark.parametrize(('tls', 'secure'), [('true', True), (1, True), ('1', True), ('false', False), ('0', False)])
def test_a_tls_flag_saved_as_a_string_or_a_number_is_read_as_a_flag(IGlobal, engines, tls, secure):
    """Red on the code that read the flag by identity: "true", 1 and "1" connected in plain text."""
    served = StandInServer({'clickhouse': {'host': 'ch.example.com', 'user': 'u', 'password': SECRET, 'tls': tls}})
    _node(IGlobal, {'authMode': 'connection'}, served, engines).beginGlobal()

    expected = (
        f'clickhouse+native://u:{SECRET}@ch.example.com:9440/default?secure=true'
        if secure
        else f'clickhouse+native://u:{SECRET}@ch.example.com/default'
    )
    assert engines == [expected]


# ==== The node's own settings ================================================================


def test_the_default_settings_with_no_password_fetch_nothing_and_run_as_before(IGlobal, engines):
    served = StandInServer({'clickhouse': CLOUD})
    _node(IGlobal, {}, served, engines).beginGlobal()

    assert served.fetches == []
    assert engines == ['clickhouse+native://default:@localhost/default']


def test_the_nodes_own_login_fetches_nothing_and_is_used(IGlobal, engines):
    served = StandInServer({'clickhouse': CLOUD})
    stored = {'authMode': 'settings', 'host': 'own.example.com', 'user': 'me', 'password': 'own-pw', 'tls': True}
    _node(IGlobal, stored, served, engines).beginGlobal()

    assert served.fetches == []
    assert engines == ['clickhouse+native://me:own-pw@own.example.com:9440/default?secure=true']


def test_the_save_time_probe_skips_the_connection_mode(IGlobal, engines):
    served = StandInServer({'clickhouse': CLOUD})
    _node(IGlobal, ON_CONNECTION, served, engines).validateConfig()

    assert served.fetches == []
    assert engines == []


# ==== Refusals ================================================================


def test_a_refused_fetch_reaches_the_person_in_the_servers_words_and_builds_no_engine(IGlobal, engines):
    served = StandInServer({'clickhouse': CLOUD})
    served.refuse('clickhouse', 'unavailable', 'the connection chosen for this node is inactive')
    node = _node(IGlobal, ON_CONNECTION, served, engines)

    with pytest.raises(ValueError, match='the connection chosen for this node is inactive') as raised:
        node.beginGlobal()

    assert 'Settings > Agent Connections' in str(raised.value)
    assert engines == []
    assert node.connection is None


def test_no_connection_in_the_run_is_refused_in_the_servers_words(IGlobal, engines):
    node = _node(IGlobal, ON_CONNECTION, StandInServer(), engines)

    with pytest.raises(ValueError, match='the node has no connection of this type in this run'):
        node.beginGlobal()
    assert engines == []


def test_a_password_of_the_nodes_own_beside_the_connection_is_refused_before_any_fetch(IGlobal, engines):
    served = StandInServer({'clickhouse': CLOUD})
    node = _node(IGlobal, {**ON_CONNECTION, 'password': 'own-secret-placeholder'}, served, engines)

    with pytest.raises(ValueError, match='its own Password must be empty') as raised:
        node.beginGlobal()

    assert 'own-secret-placeholder' not in str(raised.value)
    assert served.fetches == []
    assert engines == []


@pytest.mark.parametrize(
    'host',
    ['http://ch.example.com:8123', 'https://ch.example.com:8443', 'http://localhost:8123', f'reader:{SECRET}@ch'],
)
def test_a_connection_host_written_as_a_url_is_refused_in_words(IGlobal, engines, host):
    """The login goes over ClickHouse's native protocol: an http(s) address there names the wrong interface."""
    served = StandInServer({'clickhouse': {**CLOUD, 'host': host, 'port': None}})
    node = _node(IGlobal, ON_CONNECTION, served, engines)

    with pytest.raises(ValueError, match='native protocol') as raised:
        node.beginGlobal()

    assert SECRET not in str(raised.value)
    assert engines == []
    assert node.connection is None


@pytest.mark.parametrize(
    'host',
    [
        'safe.example?alt_hosts=evil.example:9000&x=',
        'safe.example?secure=false',
        'safe.example#frag',
        'safe.example\\evil.example',
        'safe.example evil.example',
        'safe.example\tx',
    ],
)
def test_a_connection_host_holding_dsn_delimiters_is_refused_before_any_engine(IGlobal, engines, host):
    """Red on the code that refused only '/' and '@': the host's query became the driver's options in the DSN."""
    served = StandInServer({'clickhouse': {**CLOUD, 'host': host, 'port': None}})
    node = _node(IGlobal, ON_CONNECTION, served, engines)

    with pytest.raises(ValueError, match='must be a host name or address') as raised:
        node.beginGlobal()

    assert SECRET not in str(raised.value)
    assert 'evil.example' not in str(raised.value)
    assert engines == []
    assert node.connection is None


def test_a_plain_native_host_on_this_machine_is_allowed_with_a_password(IGlobal, engines):
    """The plain-http rule judges http(s) addresses only; a native host:port with TLS off is not refused here."""
    served = StandInServer({'clickhouse': {'host': 'localhost', 'port': 9000, 'user': 'u', 'password': SECRET}})
    _node(IGlobal, {'authMode': 'connection'}, served, engines).beginGlobal()

    assert engines == [f'clickhouse+native://u:{SECRET}@localhost:9000/default']


@pytest.mark.parametrize('host', ['', '   ', 'ch.example.com:9440', '[::1]:9000'])
def test_an_empty_host_or_a_port_given_twice_is_refused(IGlobal, engines, host):
    served = StandInServer({'clickhouse': {**CLOUD, 'host': host}})
    node = _node(IGlobal, ON_CONNECTION, served, engines)

    with pytest.raises(ValueError, match="ClickHouse connection's host") as raised:
        node.beginGlobal()

    assert SECRET not in str(raised.value)
    assert engines == []


def test_a_start_that_fails_after_the_fetch_lets_the_login_go(IGlobal, engines):
    served = StandInServer({'clickhouse': CLOUD})
    node = _node(IGlobal, ON_CONNECTION, served, engines)

    def unreachable(conn):
        raise ConnectionError('the server could not be reached')

    node._getDatabaseSchema = unreachable
    with pytest.raises(ConnectionError):
        node.beginGlobal()

    assert node.connection is None
