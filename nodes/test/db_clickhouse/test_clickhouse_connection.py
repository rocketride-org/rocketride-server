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
instance, and builds its DSN from the connection's host, port, user, password and TLS, with its own database, or
the one database the connection allows when it names none. Its own settings hold no host and no login. The config is resolved by the real resolver against the real services.json,
as test_clickhouse_dsn resolves it; the engine is a recording stand-in, so nothing reaches a network.
"""

import contextlib
import json
import types
from pathlib import Path

import pytest
from rocketlib.config import ConfigError
from rocketlib.credentials import CredentialRefused
from rocketlib.testing.credentials import StandInServer

from .test_clickhouse_dsn import _load_node, _resolve

SERVICES = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'db_clickhouse' / 'services.json'

#: The password every connection in these tests holds: no error may name it
SECRET = 'conn-secret-placeholder'

#: A ClickHouse Cloud connection: TLS on, its native TLS port given
CLOUD = {'host': 'abc123.example.clickhouse.cloud', 'port': 9440, 'user': 'reader', 'password': SECRET, 'tls': True}

#: The node's stored config: its own database and table
STORED = {'database': 'analytics', 'table': 'events'}

#: What the connection allows for the database: every one, or only ``default``, which a node naming none takes
ALL = {'clickhouse': {'database': ['*']}}
ONE = {'clickhouse': {'database': ['default']}}


@pytest.fixture(scope='module')
def IGlobal():
    """The real db_clickhouse IGlobal, loaded under a synthetic package as test_clickhouse_dsn loads it."""
    with _load_node() as IGlobal:
        yield IGlobal


class _Engine:
    """An engine that opens a connection to nothing: the start's schema reflection runs on it."""

    disposed = False

    #: The dialect ``check_databases`` reads statements by, as clickhouse-sqlalchemy names it
    dialect = types.SimpleNamespace(name='clickhouse')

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
    ]
    # The database is a scoped setting with no default: the connection narrows it and gives it when it is empty
    assert block['scopes'] == [{'field': 'database'}]
    definitions = services['propertyDefinitions']
    assert 'default' not in definitions['clickhouse.database']
    assert not definitions['clickhouse.database'].get('required')
    assert definitions['clickhouse_connection.password']['secret'] is True
    assert definitions['clickhouse_connection.password']['trim'] is False
    assert definitions['clickhouse_connection.host']['required'] is True
    # The node's own settings hold no host, no login and no sign-in choice
    for gone in ('authMode', 'host', 'user', 'password', 'tls'):
        assert f'clickhouse.{gone}' not in definitions, gone
        assert f'clickhouse.{gone}' not in services['properties'], gone
    assert services['properties'] == [
        'clickhouse.db_description',
        'clickhouse.database',
        'clickhouse.table',
        'clickhouse.max_attempts',
        'clickhouse.allow_execute',
    ]


@pytest.mark.parametrize(
    'stored',
    [{'authMode': 'settings'}, {'host': 'own.example.com'}, {'password': 'own-pw'}, {'user': 'me'}, {'tls': True}],
)
def test_a_stored_login_of_the_nodes_own_is_refused_by_the_schema(stored):
    with pytest.raises(ConfigError):
        _resolve(stored)


# ==== The node logs in with its connection ================================================


def test_the_node_fetches_its_connection_once_and_logs_in_with_it(IGlobal, engines):
    """Red on the code that took the connection only on Sign in with "connection": the default made no fetch."""
    served = StandInServer({'clickhouse': CLOUD}, scopes=ALL)
    node = _node(IGlobal, STORED, served, engines)

    node.beginGlobal()

    assert served.fetches == ['clickhouse']
    assert engines == [
        f'clickhouse+native://reader:{SECRET}@abc123.example.clickhouse.cloud:9440/analytics?secure=true'
    ]
    # The database and the table are still the node's own
    assert (node.database, node.table) == ('analytics', 'events')
    assert node.login is not None

    node.endGlobal()
    assert node.login is None


def test_the_started_node_keeps_the_base_connection_free_so_its_statements_are_not_checked(IGlobal, engines):
    """The Credential never becomes the base's ``connection``, which ``check_databases`` reads for a Credential.

    The connection's database list decides the database the node signs in to; ClickHouse statements are not read
    for the databases they name (no reader for the dialect), so they are not checked one by one.
    """
    node = _node(IGlobal, STORED, StandInServer({'clickhouse': CLOUD}, scopes=ALL), engines)
    node.beginGlobal()
    try:
        assert node.connection is None
        # The Credential was held only for the start's database check
        assert node._database_scope is None
        node.check_databases('SELECT 1')
    finally:
        node.endGlobal()


def test_a_connection_that_allows_one_database_runs_statements(IGlobal, engines):
    """The main case: a connection allowing exactly one database starts the node, and its statements are sent."""
    served = StandInServer({'clickhouse': CLOUD}, scopes={'clickhouse': {'database': ['analytics']}})
    node = _node(IGlobal, STORED, served, engines)
    node.beginGlobal()
    try:
        assert node.database == 'analytics'
        # Neither statement is refused before it is sent: only the database signed in to is the connection's
        node.check_databases('SELECT count() FROM events')
        node.check_databases('SELECT 1 FROM other.t')
    finally:
        node.endGlobal()


# ==== The database: the node's, or the one its connection allows ===========================


def test_a_node_that_names_no_database_opens_the_one_its_connection_allows(IGlobal, engines):
    served = StandInServer({'clickhouse': CLOUD}, scopes={'clickhouse': {'database': ['analytics']}})
    node = _node(IGlobal, {'table': 'events'}, served, engines)
    node.beginGlobal()

    assert node.database == 'analytics'
    assert engines == [
        f'clickhouse+native://reader:{SECRET}@abc123.example.clickhouse.cloud:9440/analytics?secure=true'
    ]
    node.endGlobal()


@pytest.mark.parametrize(
    ('stored', 'allowed', 'words'),
    [
        pytest.param({}, ['a', 'b'], 'allows more than one database', id='none-named-several-allowed'),
        pytest.param({}, [], 'does not allow any database', id='none-named-none-allowed'),
        pytest.param({'database': 'other'}, ['analytics'], 'does not allow other', id='named-not-allowed'),
    ],
)
def test_a_database_the_connection_does_not_give_is_refused_before_any_engine(IGlobal, engines, stored, allowed, words):
    served = StandInServer(
        {'clickhouse': CLOUD}, scopes={'clickhouse': {'database': allowed}}, names={'clickhouse': 'Analytics CH'}
    )
    node = _node(IGlobal, stored, served, engines)

    with pytest.raises(CredentialRefused, match=f'^Analytics CH .*{words}') as raised:
        node.beginGlobal()

    assert raised.value.code == 'not_allowed'
    assert engines == []
    assert node.login is None and node.connection is None and node._database_scope is None


def test_the_node_has_no_code_path_for_a_host_or_login_of_its_own(IGlobal, engines):
    """Red on the code that logged in with the node's own settings and asked for no connection."""
    served = StandInServer({'clickhouse': CLOUD}, scopes=ALL)
    # The resolved config written by hand: the schema holds none of these fields, so no resolution could carry them
    resolved = {
        **_resolve(STORED),
        'authMode': 'settings',
        'host': 'own.example.com',
        'user': 'me',
        'password': 'own-pw',
        'tls': False,
    }
    _node(IGlobal, STORED, served, engines, resolved=resolved).beginGlobal()

    assert served.fetches == ['clickhouse']
    assert engines == [
        f'clickhouse+native://reader:{SECRET}@abc123.example.clickhouse.cloud:9440/analytics?secure=true'
    ]


def test_a_connection_with_no_port_user_or_password_uses_the_drivers_defaults(IGlobal, engines):
    served = StandInServer(
        {'clickhouse': {'host': 'ch.internal', 'user': '', 'password': '', 'tls': False}}, scopes=ONE
    )
    node = _node(IGlobal, {}, served, engines)

    node.beginGlobal()

    assert engines == ['clickhouse+native://default:@ch.internal/default']


def test_a_connection_with_tls_and_no_port_takes_the_native_tls_port(IGlobal, engines):
    served = StandInServer(
        {'clickhouse': {'host': 'ch.example.com', 'user': 'u', 'password': SECRET, 'tls': True}}, scopes=ONE
    )
    _node(IGlobal, {}, served, engines).beginGlobal()

    assert engines == [f'clickhouse+native://u:{SECRET}@ch.example.com:9440/default?secure=true']


def test_a_bare_ipv6_host_is_bracketed_beside_its_port(IGlobal, engines):
    served = StandInServer({'clickhouse': {'host': '::1', 'port': 9000, 'user': 'u', 'password': ''}}, scopes=ONE)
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
    served = StandInServer(
        {'clickhouse': {'host': '::1', 'port': None, 'user': 'u', 'password': '', 'tls': tls}}, scopes=ONE
    )
    _node(IGlobal, {}, served, engines).beginGlobal()

    assert engines == [expected]


@pytest.mark.parametrize(('tls', 'secure'), [('true', True), (1, True), ('1', True), ('false', False), ('0', False)])
def test_a_tls_flag_saved_as_a_string_or_a_number_is_read_as_a_flag(IGlobal, engines, tls, secure):
    """Red on the code that read the flag by identity: "true", 1 and "1" connected in plain text."""
    served = StandInServer(
        {'clickhouse': {'host': 'ch.example.com', 'user': 'u', 'password': SECRET, 'tls': tls}}, scopes=ONE
    )
    _node(IGlobal, {}, served, engines).beginGlobal()

    expected = (
        f'clickhouse+native://u:{SECRET}@ch.example.com:9440/default?secure=true'
        if secure
        else f'clickhouse+native://u:{SECRET}@ch.example.com/default'
    )
    assert engines == [expected]


def test_the_save_time_probe_fetches_nothing_and_opens_nothing(IGlobal, engines):
    # The host and login are the connection's, which only a start fetches
    served = StandInServer({'clickhouse': CLOUD}, scopes=ALL)
    _node(IGlobal, STORED, served, engines).validateConfig()

    assert served.fetches == []
    assert engines == []


# ==== Refusals ================================================================


def test_a_refused_fetch_reaches_the_person_in_the_servers_words_and_builds_no_engine(IGlobal, engines):
    served = StandInServer({'clickhouse': CLOUD}, scopes=ALL)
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
    served = StandInServer({'clickhouse': {**CLOUD, 'host': host, 'port': None}}, scopes=ALL)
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
    served = StandInServer({'clickhouse': {**CLOUD, 'host': host, 'port': None}}, scopes=ALL)
    node = _node(IGlobal, STORED, served, engines)

    with pytest.raises(ValueError, match='must be a host name or address') as raised:
        node.beginGlobal()

    assert SECRET not in str(raised.value)
    assert 'evil.example' not in str(raised.value)
    assert engines == []
    assert node.login is None


def test_a_plain_native_host_on_this_machine_is_allowed_with_a_password(IGlobal, engines):
    """A native host:port with TLS off is not refused: whether the login is encrypted is the TLS switch."""
    served = StandInServer(
        {'clickhouse': {'host': 'localhost', 'port': 9000, 'user': 'u', 'password': SECRET}}, scopes=ONE
    )
    _node(IGlobal, {}, served, engines).beginGlobal()

    assert engines == [f'clickhouse+native://u:{SECRET}@localhost:9000/default']


@pytest.mark.parametrize('host', ['', '   ', 'ch.example.com:9440', '[::1]:9000'])
def test_an_empty_host_or_a_port_given_twice_is_refused(IGlobal, engines, host):
    served = StandInServer({'clickhouse': {**CLOUD, 'host': host}}, scopes=ALL)
    node = _node(IGlobal, STORED, served, engines)

    with pytest.raises(ValueError, match="ClickHouse connection's host") as raised:
        node.beginGlobal()

    assert SECRET not in str(raised.value)
    assert engines == []


def test_a_start_that_fails_after_the_fetch_lets_the_login_go(IGlobal, engines):
    served = StandInServer({'clickhouse': CLOUD}, scopes=ALL)
    node = _node(IGlobal, STORED, served, engines)

    def unreachable(conn):
        raise ConnectionError('the server could not be reached')

    node._getDatabaseSchema = unreachable
    with pytest.raises(ConnectionError):
        node.beginGlobal()

    assert node.login is None
