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
ClickHouse on its ClickHouse connection: the node logs in with the host and login the server holds.

The node asks the server for its ``clickhouse`` connection when the control starts, holds it on the IGlobal
instance, and builds its DSN from the connection's host, port, user, password, TLS and database. Its own settings
hold no host, no login and no database. The config is resolved by the real resolver against the real services.json,
as test_clickhouse_dsn resolves it; the engine is a recording stand-in, so nothing reaches a network.
"""

import contextlib
import json
from pathlib import Path

import pytest
from rocketlib.config import ConfigError
from rocketlib.testing.credentials import StandInServer

from .test_clickhouse_dsn import _load_node, _resolve

SERVICES = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'db_clickhouse' / 'services.json'

#: The password every connection in these tests holds: no error may name it
SECRET = 'conn-secret-placeholder'

#: A ClickHouse Cloud connection: TLS on, its native TLS port given, and the database the node signs in to
CLOUD = {
    'host': 'abc123.example.clickhouse.cloud',
    'port': 9440,
    'user': 'reader',
    'password': SECRET,
    'tls': True,
    'database': 'analytics',
}

#: The node's stored config: its own table
STORED = {'table': 'events'}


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


def _node(IGlobal, stored: dict, served: StandInServer, engines: list, resolved: dict = None):
    """The real IGlobal on ``stored``, resolved as the engine resolves it (or on ``resolved`` as given), not started."""

    class _Node(IGlobal):
        config = _resolve(stored) if resolved is None else resolved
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


def test_the_service_declares_a_clickhouse_connection_the_node_always_takes():
    """Red on the services file that took the connection only for Sign in with "connection"."""
    services = _services()
    block = services['credentials']
    assert block['type'] == 'clickhouse' and block['label'] == 'ClickHouse' and block['description']
    # No "when": the node always takes its connection
    assert 'when' not in block
    assert block['properties'] == [
        'clickhouse_connection.host',
        'clickhouse_connection.port',
        'clickhouse_connection.user',
        'clickhouse_connection.password',
        'clickhouse_connection.tls',
        'clickhouse_connection.database',
    ]
    definitions = services['propertyDefinitions']
    # ClickHouse's own default database, as the node's setting defaulted before the database moved to the connection
    assert definitions['clickhouse_connection.database']['default'] == 'default'
    assert definitions['clickhouse_connection.password']['secret'] is True
    assert definitions['clickhouse_connection.password']['trim'] is False
    assert definitions['clickhouse_connection.host']['required'] is True
    # The node's own settings hold no host, no login, no database and no sign-in choice
    for gone in ('authMode', 'host', 'user', 'password', 'tls', 'database'):
        assert f'clickhouse.{gone}' not in definitions, gone
        assert f'clickhouse.{gone}' not in services['properties'], gone
    assert services['properties'] == [
        'clickhouse.db_description',
        'clickhouse.table',
        'clickhouse.max_attempts',
        'clickhouse.allow_execute',
    ]


def test_the_connection_carries_no_database_list():
    """Red on the connection that listed allowed databases and checked only the one signed in to.

    A statement naming another database (``SELECT 1 FROM other.t``) was sent as written while the connection's
    form promised a limit. The connection now names the one database the node signs in to and promises no list;
    the database user's grants decide what a statement may reach.
    """
    assert 'scopes' not in _services()['credentials']


@pytest.mark.parametrize(
    'stored',
    [
        {'authMode': 'settings'},
        {'host': 'own.example.com'},
        {'password': 'own-pw'},
        {'user': 'me'},
        {'tls': True},
        {'database': 'analytics'},
    ],
)
def test_a_stored_login_or_database_of_the_nodes_own_is_refused_by_the_schema(stored):
    """Red for ``database`` on the node that took its own database: the key is the connection's, unknown here."""
    with pytest.raises(ConfigError):
        _resolve(stored)


# ==== The node logs in with its connection ================================================


def test_the_node_fetches_its_connection_once_and_logs_in_with_it(IGlobal, engines):
    """Red on the code that took the connection only on Sign in with "connection": the default made no fetch."""
    served = StandInServer({'clickhouse': CLOUD})
    node = _node(IGlobal, STORED, served, engines)

    node.beginGlobal()

    assert served.fetches == ['clickhouse']
    assert engines == [
        f'clickhouse+native://reader:{SECRET}@abc123.example.clickhouse.cloud:9440/analytics?secure=true'
    ]
    # The database is the connection's; the table is still the node's own
    assert (node.database, node.table) == ('analytics', 'events')
    assert node.login is not None

    node.endGlobal()
    assert node.login is None


def test_the_started_node_keeps_the_base_connection_free_so_its_statements_are_checked(IGlobal, engines):
    """The login is held apart from the base's ``connection``, which ``check_databases`` reads for a Credential."""
    node = _node(IGlobal, STORED, StandInServer({'clickhouse': CLOUD}), engines)
    node.beginGlobal()
    try:
        assert node.connection is None
        # A node with no Credential is not checked: the statement passes
        node.check_databases('SELECT 1')
    finally:
        node.endGlobal()


# ==== The database: the connection's ================================================


@pytest.mark.parametrize('database', ['analytics', '  analytics  '])
def test_the_node_signs_in_to_its_connections_database(IGlobal, engines, database):
    """Red on the code that signed in to the node's own database: the connection's field was not read."""
    served = StandInServer({'clickhouse': {**CLOUD, 'database': database}})
    node = _node(IGlobal, STORED, served, engines)
    node.beginGlobal()

    assert node.database == 'analytics'
    assert engines == [
        f'clickhouse+native://reader:{SECRET}@abc123.example.clickhouse.cloud:9440/analytics?secure=true'
    ]
    node.endGlobal()


@pytest.mark.parametrize('database', [None, '', '   '])
def test_a_connection_with_no_database_signs_in_to_clickhouses_default(IGlobal, engines, database):
    """An empty database is ClickHouse's ``default``, as the node's own setting defaulted to before."""
    fields = {key: value for key, value in CLOUD.items() if key != 'database'}
    if database is not None:
        fields['database'] = database
    served = StandInServer({'clickhouse': fields})
    node = _node(IGlobal, STORED, served, engines)
    node.beginGlobal()

    assert node.database == 'default'
    assert engines == [f'clickhouse+native://reader:{SECRET}@abc123.example.clickhouse.cloud:9440/default?secure=true']
    node.endGlobal()


def test_the_node_has_no_code_path_for_a_host_login_or_database_of_its_own(IGlobal, engines):
    """Red on the code that logged in with the node's own settings and asked for no connection."""
    served = StandInServer({'clickhouse': CLOUD})
    # The resolved config written by hand: the schema holds none of these fields, so no resolution could carry them
    resolved = {
        **_resolve(STORED),
        'authMode': 'settings',
        'host': 'own.example.com',
        'user': 'me',
        'password': 'own-pw',
        'tls': False,
        'database': 'own_db',
    }
    _node(IGlobal, STORED, served, engines, resolved=resolved).beginGlobal()

    assert served.fetches == ['clickhouse']
    assert engines == [
        f'clickhouse+native://reader:{SECRET}@abc123.example.clickhouse.cloud:9440/analytics?secure=true'
    ]


def test_a_connection_with_no_port_user_or_password_uses_the_drivers_defaults(IGlobal, engines):
    served = StandInServer({'clickhouse': {'host': 'ch.internal', 'user': '', 'password': '', 'tls': False}})
    node = _node(IGlobal, {}, served, engines)

    node.beginGlobal()

    assert engines == ['clickhouse+native://default:@ch.internal/default']


def test_a_connection_with_tls_and_no_port_takes_the_native_tls_port(IGlobal, engines):
    served = StandInServer({'clickhouse': {'host': 'ch.example.com', 'user': 'u', 'password': SECRET, 'tls': True}})
    _node(IGlobal, {}, served, engines).beginGlobal()

    assert engines == [f'clickhouse+native://u:{SECRET}@ch.example.com:9440/default?secure=true']


def test_a_bare_ipv6_host_is_bracketed_beside_its_port(IGlobal, engines):
    served = StandInServer({'clickhouse': {'host': '::1', 'port': 9000, 'user': 'u', 'password': ''}})
    _node(IGlobal, {}, served, engines).beginGlobal()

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
    _node(IGlobal, {}, served, engines).beginGlobal()

    assert engines == [expected]


@pytest.mark.parametrize(('tls', 'secure'), [('true', True), (1, True), ('1', True), ('false', False), ('0', False)])
def test_a_tls_flag_saved_as_a_string_or_a_number_is_read_as_a_flag(IGlobal, engines, tls, secure):
    """Red on the code that read the flag by identity: "true", 1 and "1" connected in plain text."""
    served = StandInServer({'clickhouse': {'host': 'ch.example.com', 'user': 'u', 'password': SECRET, 'tls': tls}})
    _node(IGlobal, {}, served, engines).beginGlobal()

    expected = (
        f'clickhouse+native://u:{SECRET}@ch.example.com:9440/default?secure=true'
        if secure
        else f'clickhouse+native://u:{SECRET}@ch.example.com/default'
    )
    assert engines == [expected]


def test_the_save_time_probe_fetches_nothing_and_opens_nothing(IGlobal, engines):
    # The host and login are the connection's, which only a start fetches
    served = StandInServer({'clickhouse': CLOUD})
    _node(IGlobal, STORED, served, engines).validateConfig()

    assert served.fetches == []
    assert engines == []


# ==== Refusals ================================================================


def test_a_refused_fetch_reaches_the_person_in_the_servers_words_and_builds_no_engine(IGlobal, engines):
    served = StandInServer({'clickhouse': CLOUD})
    served.refuse('clickhouse', 'unavailable', 'the connection chosen for this node is inactive')
    node = _node(IGlobal, STORED, served, engines)

    with pytest.raises(ValueError, match='the connection chosen for this node is inactive') as raised:
        node.beginGlobal()

    assert 'Settings > Agent Connections' in str(raised.value)
    assert engines == []
    assert node.login is None


def test_no_connection_in_the_run_is_refused_in_the_servers_words(IGlobal, engines):
    node = _node(IGlobal, STORED, StandInServer(), engines)

    with pytest.raises(ValueError, match='the node has no connection of this type in this run'):
        node.beginGlobal()
    assert engines == []


@pytest.mark.parametrize(
    'host',
    ['http://ch.example.com:8123', 'https://ch.example.com:8443', 'http://localhost:8123', f'reader:{SECRET}@ch'],
)
def test_a_connection_host_written_as_a_url_is_refused_in_words(IGlobal, engines, host):
    """The login goes over ClickHouse's native protocol: an http(s) address there names the wrong interface."""
    served = StandInServer({'clickhouse': {**CLOUD, 'host': host, 'port': None}})
    node = _node(IGlobal, STORED, served, engines)

    with pytest.raises(ValueError, match='native protocol') as raised:
        node.beginGlobal()

    assert SECRET not in str(raised.value)
    assert engines == []
    assert node.login is None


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
    node = _node(IGlobal, STORED, served, engines)

    with pytest.raises(ValueError, match='must be a host name or address') as raised:
        node.beginGlobal()

    assert SECRET not in str(raised.value)
    assert 'evil.example' not in str(raised.value)
    assert engines == []
    assert node.login is None


def test_a_plain_native_host_on_this_machine_is_allowed_with_a_password(IGlobal, engines):
    """A native host:port with TLS off is not refused: whether the login is encrypted is the TLS switch."""
    served = StandInServer({'clickhouse': {'host': 'localhost', 'port': 9000, 'user': 'u', 'password': SECRET}})
    _node(IGlobal, {}, served, engines).beginGlobal()

    assert engines == [f'clickhouse+native://u:{SECRET}@localhost:9000/default']


@pytest.mark.parametrize('host', ['', '   ', 'ch.example.com:9440', '[::1]:9000'])
def test_an_empty_host_or_a_port_given_twice_is_refused(IGlobal, engines, host):
    served = StandInServer({'clickhouse': {**CLOUD, 'host': host}})
    node = _node(IGlobal, STORED, served, engines)

    with pytest.raises(ValueError, match="ClickHouse connection's host") as raised:
        node.beginGlobal()

    assert SECRET not in str(raised.value)
    assert engines == []


def test_a_start_that_fails_after_the_fetch_lets_the_login_go(IGlobal, engines):
    served = StandInServer({'clickhouse': CLOUD})
    node = _node(IGlobal, STORED, served, engines)

    def unreachable(conn):
        raise ConnectionError('the server could not be reached')

    node._getDatabaseSchema = unreachable
    with pytest.raises(ConnectionError):
        node.beginGlobal()

    assert node.login is None
