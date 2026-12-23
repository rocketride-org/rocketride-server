# =============================================================================
# RocketRide Engine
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
Neo4j on its Neo4j connection: the node always signs in with what the server holds.

The node asks the server for its ``neo4j`` connection when the control starts, holds it on the IGlobal instance, and
opens its Bolt driver on the connection's URI with the connection's user and password or token; the database is the
node's own. The node declares no URI and no login of its own, and a stored pipeline that still holds one is refused,
naming the setting. The node is loaded as test_graph_neo4j loads it, its config resolved by the engine's schema; its
driver is a recording stand-in, so nothing reaches a network.
"""

from __future__ import annotations

import json
import types
from pathlib import Path

import pytest
from rocketlib.config import ConfigError
from rocketlib.testing.credentials import CredentialRefused, StandInServer

from .test_graph_neo4j import _FakeDriver, _glb_mod, _unstarted

SERVICES = Path(__file__).resolve().parents[1] / 'src' / 'nodes' / 'graph_neo4j' / 'services.json'

#: The connection's password, which no error may quote
PASSWORD = 'neo4j-CONNECTION-password'

#: The connection's token, which no error may quote
TOKEN = 'neo4j-CONNECTION-token'

#: A Neo4j server that is not this machine, which no refusal may name
REMOTE_HOST = 'graph.remote.example'

#: The connection's URI: another machine, over TLS
REMOTE = f'neo4j+s://{REMOTE_HOST}:7687'

#: The node's stored config: the connection it names and its own database
ON_CONNECTION = {'connection': 'Neo4j', 'database': 'movies'}

#: A password a pipeline stored in the node's own settings, which no refusal may quote
OWN_PASSWORD = 'neo4j-OWN-password'


def _services() -> dict:
    """The node's services.json: JSON with ``//`` comment lines."""
    lines = [line for line in SERVICES.read_text(encoding='utf-8').splitlines() if not line.strip().startswith('//')]
    return json.loads('\n'.join(lines))


class _RecordedDriver(_FakeDriver):
    """A Bolt driver that answers every start query with no rows, and records that it was closed."""

    closed = False

    def close(self):
        self.closed = True


@pytest.fixture
def opened(monkeypatch):
    """Every Bolt driver the node builds, as ``(uri, auth, driver)``."""
    record: list = []

    def driver(uri, **kwargs):
        built = _RecordedDriver()
        record.append((uri, kwargs.get('auth'), built))
        return built

    monkeypatch.setattr(_glb_mod.neo4j, 'GraphDatabase', types.SimpleNamespace(driver=driver))
    return record


# ==== The service file ================================================================


def test_the_service_always_takes_a_neo4j_connection():
    services = _services()
    block = services['credentials']
    assert block['type'] == 'neo4j' and block['label'] == 'Neo4j' and block['description']
    assert 'when' not in block
    assert block['properties'] == [
        'graph_neo4j_connection.uri',
        'graph_neo4j_connection.user',
        'graph_neo4j_connection.password',
        'graph_neo4j_connection.token',
        'graph_neo4j_connection.noLogin',
    ]
    # A "oneOf" cannot say "neither": a server with authentication off is the No authentication switch, set on purpose
    assert 'oneOf' not in block
    definitions = services['propertyDefinitions']
    uri = definitions['graph_neo4j_connection.uri']
    assert uri['required'] is True and uri['format'] == 'url' and 'secret' not in uri
    no_login = definitions['graph_neo4j_connection.noLogin']
    assert no_login['type'] == 'boolean' and no_login['default'] is False and 'secret' not in no_login
    for name in ('password', 'token'):
        field = definitions[f'graph_neo4j_connection.{name}']
        # Neither is required: a connection holds one of them, or No authentication
        assert field['secret'] is True and 'required' not in field, name
    assert definitions['graph_neo4j_connection.password']['trim'] is False
    # The URI and the login are the connection's only: the node declares none of its own, and no secret
    for own in ('uri', 'user', 'password', 'token', 'noLogin'):
        assert f'graph_neo4j.{own}' not in definitions, own
    own_secrets = [
        name for name, field in definitions.items() if field.get('secret') and name not in block['properties']
    ]
    assert own_secrets == []


def test_the_settings_are_the_database_and_the_query_settings_at_the_root():
    """No authentication selector is left: the node's own settings sit at the root, as they were stored."""
    assert _services()['properties'] == [
        'graph_neo4j.db_description',
        'graph_neo4j.database',
        'graph_neo4j.max_attempts',
        'graph_neo4j.allow_execute',
        'graph_neo4j.max_execute_rows',
        'graph_neo4j.extra_read_procedures',
    ]


# ==== The connection ======================================================================


def test_the_node_fetches_once_and_signs_in_with_the_connections_password(opened):
    """Red on the code that signed in with the node's own login unless its authentication method named the connection."""
    served = StandInServer({'neo4j': {'uri': f'  {REMOTE}  ', 'user': 'reader', 'password': PASSWORD}})
    node = _unstarted(ON_CONNECTION, served)
    node.beginGlobal()
    try:
        assert served.fetches == ['neo4j'], 'one fetch, in beginGlobal'
        # The connection's URI and login; the node's database
        assert [(uri, auth) for uri, auth, _ in opened] == [(REMOTE, ('reader', PASSWORD))]
        assert node.uri == REMOTE and node.database == 'movies'
        assert {'database': 'movies'} in opened[0][2].session_kwargs
    finally:
        node.endGlobal()


def test_a_node_with_nothing_stored_signs_in_with_its_connection(opened):
    """Red on the code that signed in to its default URI as neo4j with an empty password and asked for nothing."""
    served = StandInServer({'neo4j': {'uri': REMOTE, 'password': PASSWORD}})
    node = _unstarted({}, served)
    node.beginGlobal()
    try:
        assert served.fetches == ['neo4j']
        assert [(uri, auth) for uri, auth, _ in opened] == [(REMOTE, ('neo4j', PASSWORD))]
        assert node.database == 'neo4j'
    finally:
        node.endGlobal()


def test_the_node_signs_in_with_the_connections_token(opened):
    served = StandInServer({'neo4j': {'uri': REMOTE, 'user': 'ignored', 'token': f' {TOKEN} '}})
    node = _unstarted(ON_CONNECTION, served)
    node.beginGlobal()
    try:
        assert served.fetches == ['neo4j']
        assert [(uri, auth) for uri, auth, _ in opened] == [(REMOTE, ('bearer', TOKEN))]
    finally:
        node.endGlobal()


def test_a_connection_with_no_user_signs_in_as_neo4j(opened):
    served = StandInServer({'neo4j': {'uri': REMOTE, 'user': ' ', 'password': PASSWORD}})
    node = _unstarted(ON_CONNECTION, served)
    node.beginGlobal()
    try:
        assert [auth for _, auth, _ in opened] == [('neo4j', PASSWORD)]
    finally:
        node.endGlobal()


def test_the_connections_login_is_held_on_the_instance_and_let_go_at_the_end(opened):
    served = StandInServer({'neo4j': {'uri': REMOTE, 'password': PASSWORD}})
    node = _unstarted(ON_CONNECTION, served)
    node.beginGlobal()
    assert node.__dict__['connection']['password'] == PASSWORD
    # The class holds nothing of it
    assert _glb_mod.IGlobal.connection is None
    node.endGlobal()
    assert node.connection is None and node.driver is None
    assert opened[0][2].closed is True


def test_the_save_time_probe_opens_no_driver(monkeypatch, opened):
    """Red on the code that probed the node's own URI: the URI is the connection's, which only a start fetches."""
    warnings: list = []
    monkeypatch.setattr(_glb_mod, 'warning', lambda msg, *a, **kw: warnings.append(str(msg)))
    served = StandInServer({'neo4j': {'uri': REMOTE, 'password': PASSWORD}})
    node = _unstarted(ON_CONNECTION, served)
    node._probe_connection({'database': 'movies'})
    assert warnings == [] and opened == [] and served.fetches == []


# ==== A stored URI or login of the node's own =============================================


@pytest.mark.parametrize(
    'stored, name',
    [
        ({'uri': 'bolt://127.0.0.1:7687'}, 'uri'),
        ({'auth_method': 'userpass', 'userpass': {'user': 'me', 'password': OWN_PASSWORD}}, 'userpass'),
        ({'auth_method': 'token', 'token': {'token': OWN_PASSWORD}}, 'token'),
        ({'auth_method': 'connection'}, 'auth_method'),
    ],
    ids=['uri', 'userpass', 'token', 'auth-method'],
)
def test_a_stored_uri_or_login_of_the_nodes_own_is_refused_by_name(opened, stored, name):
    """Red on the code that took the node's own URI and login: the settings are gone, and the resolver names them."""
    served = StandInServer({'neo4j': {'uri': REMOTE, 'password': PASSWORD}})
    node = _unstarted({'database': 'movies', **stored}, served)
    with pytest.raises(ConfigError, match=name) as refused:
        node.beginGlobal()
    assert OWN_PASSWORD not in str(refused.value)
    assert opened == [] and served.fetches == []


# ==== Refusals ============================================================================


def test_a_refused_fetch_reaches_the_person_in_the_servers_words_and_builds_no_driver(opened):
    served = StandInServer({'neo4j': {'uri': REMOTE, 'password': PASSWORD}})
    served.refuse('neo4j', 'unavailable', 'No connection is chosen for this node')
    node = _unstarted(ON_CONNECTION, served)

    with pytest.raises(ValueError) as refused:
        node.beginGlobal()

    message = str(refused.value)
    assert 'No connection is chosen for this node' in message
    assert 'Settings > Agent Connections' in message
    assert not isinstance(refused.value, CredentialRefused)
    assert PASSWORD not in message
    assert served.fetches == ['neo4j']
    assert opened == [] and node.driver is None and node.connection is None


def _start(node):
    """Start the node; what the start raised, or None when it started."""
    try:
        node.beginGlobal()
    except Exception as e:
        return e
    return None


@pytest.mark.parametrize('no_login', [True, 'true'], ids=['switch', 'switch-as-text'])
def test_no_authentication_opens_the_driver_with_no_login(opened, no_login):
    """Red on the code that refused a connection holding neither a password nor a token."""
    served = StandInServer({'neo4j': {'uri': REMOTE, 'noLogin': no_login}})
    node = _unstarted(ON_CONNECTION, served)
    try:
        assert _start(node) is None
        # The driver's "none" scheme: no user, password or token reaches the server
        assert [(uri, auth) for uri, auth, _ in opened] == [(REMOTE, None)]
    finally:
        node.endGlobal()


@pytest.mark.parametrize(
    'fields',
    [{'uri': REMOTE, 'noLogin': True, 'password': PASSWORD}, {'uri': REMOTE, 'noLogin': True, 'token': TOKEN}],
    ids=['password', 'token'],
)
def test_no_authentication_with_a_password_or_token_held_is_refused(opened, fields):
    """Red on the code that signed in with what the connection held: which one it means is not said."""
    node = _unstarted(ON_CONNECTION, StandInServer({'neo4j': fields}))
    with pytest.raises(ValueError, match='No authentication is on') as refused:
        node.beginGlobal()
    assert PASSWORD not in str(refused.value) and TOKEN not in str(refused.value)
    assert opened == [] and node.driver is None


@pytest.mark.parametrize(
    'uri',
    [f'neo4j+s://neo4j:{PASSWORD}@{REMOTE_HOST}:7687', f'bolt://reader@{REMOTE_HOST}:7687'],
    ids=['user-and-password', 'user-only'],
)
def test_a_login_in_the_uri_is_refused_at_start_and_no_driver_is_opened(opened, uri):
    """The driver's own refusal of a login in a URI quotes the whole URI, password and all."""
    node = _unstarted(ON_CONNECTION, StandInServer({'neo4j': {'uri': uri, 'password': 'another'}}))
    with pytest.raises(ValueError, match="Neo4j: the Neo4j connection's URI holds a login") as refused:
        node.beginGlobal()
    assert PASSWORD not in str(refused.value) and REMOTE_HOST not in str(refused.value)
    assert opened == [] and node.driver is None


@pytest.mark.parametrize(
    'fields, said',
    [
        ({'uri': ' ', 'password': PASSWORD}, "connection's URI is empty"),
        ({'uri': REMOTE}, 'neither a password nor a token: set one, or turn on No authentication'),
        ({'uri': REMOTE, 'noLogin': False}, 'neither a password nor a token: set one, or turn on No authentication'),
        ({'uri': REMOTE, 'password': PASSWORD, 'token': TOKEN}, 'both a password and a token'),
    ],
    ids=['no-uri', 'no-login', 'no-login-switch-off', 'two-logins'],
)
def test_a_connection_with_no_usable_login_is_refused_without_quoting_it(opened, fields, said):
    node = _unstarted(ON_CONNECTION, StandInServer({'neo4j': fields}))

    with pytest.raises(ValueError, match=said) as refused:
        node.beginGlobal()

    message = str(refused.value)
    assert PASSWORD not in message and TOKEN not in message and REMOTE_HOST not in message
    assert opened == [] and node.driver is None and node.connection is None


# ==== Plain http ==========================================================================


@pytest.mark.parametrize('uri', [f'http://{REMOTE_HOST}:7474', 'http://localhost:7474'])
def test_a_connections_login_is_sent_over_plain_http_to_any_server(opened, uri):
    served = StandInServer({'neo4j': {'uri': uri, 'password': PASSWORD}})
    node = _unstarted(ON_CONNECTION, served)
    node.beginGlobal()
    try:
        assert [(built, auth) for built, auth, _ in opened] == [(uri, ('neo4j', PASSWORD))]
    finally:
        node.endGlobal()


# ==== No message quotes a secret ===========================================================


@pytest.mark.parametrize(
    'fields',
    [
        {'uri': '', 'password': PASSWORD},
        {'uri': REMOTE},
        {'uri': REMOTE, 'password': PASSWORD, 'token': TOKEN},
    ],
    ids=['no-uri', 'neither', 'both'],
)
def test_no_error_names_a_secret_value(opened, fields):
    node = _unstarted(ON_CONNECTION, StandInServer({'neo4j': fields}))
    with pytest.raises(Exception) as refused:
        node.beginGlobal()
    message = str(refused.value)
    assert PASSWORD not in message and TOKEN not in message
    assert opened == []
