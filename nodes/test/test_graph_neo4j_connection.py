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
Neo4j on a Neo4j connection: a node on the "connection" authentication method signs in with what the server holds.

Such a node asks the server for its ``neo4j`` connection when the control starts, holds it on the IGlobal instance,
and opens its Bolt driver on the connection's URI with the connection's user and password or token; the database is
still the node's own. The username-and-password method (an empty password included: a server with authentication
off) and the token method ask for no connection and run exactly as before. The node is loaded as test_graph_neo4j
loads it, its config resolved by the engine's schema; its driver is a recording stand-in, so nothing reaches a
network.
"""

from __future__ import annotations

import json
import types
from pathlib import Path

import pytest
from rocketlib.testing.credentials import CredentialRefused, StandInServer

from .test_graph_neo4j import _FakeDriver, _glb_mod, _unstarted

SERVICES = Path(__file__).resolve().parents[1] / 'src' / 'nodes' / 'graph_neo4j' / 'services.json'

#: The connection's password, which no error may quote
PASSWORD = 'neo4j-CONNECTION-password'

#: The connection's token, which no error may quote
TOKEN = 'neo4j-CONNECTION-token'

#: The node's own password and token, which a node on its own login sends as before
OWN_PASSWORD = 'neo4j-OWN-password'
OWN_TOKEN = 'neo4j-OWN-token'

#: A Neo4j server that is not this machine, which no refusal may name
REMOTE_HOST = 'graph.remote.example'

#: The connection's URI: another machine, over TLS
REMOTE = f'neo4j+s://{REMOTE_HOST}:7687'

#: The node's own URI, which the connection method does not use
OWN_URI = 'bolt://127.0.0.1:7687'

#: The node's stored config on the connection method: its own URI left as stored, its database its own
ON_CONNECTION = {'auth_method': 'connection', 'uri': OWN_URI, 'database': 'movies'}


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


def _node(monkeypatch, served: StandInServer, stored: dict):
    """The node's IGlobal on ``stored`` (the pipe's config), served by ``served``: not yet started."""
    monkeypatch.setattr(_glb_mod.IGlobal, 'server', served)
    return _unstarted(stored)


# ==== The service file ================================================================


def test_the_service_declares_a_neo4j_connection_for_the_connection_method_only():
    services = _services()
    block = services['credentials']
    assert block['type'] == 'neo4j' and block['label'] == 'Neo4j' and block['description']
    assert block['properties'] == [
        'graph_neo4j_connection.uri',
        'graph_neo4j_connection.user',
        'graph_neo4j_connection.password',
        'graph_neo4j_connection.token',
    ]
    assert block['oneOf'] == [['password'], ['token']]
    # The password and token sit in the selector's branches, and "when" reads root settings only
    assert block['when'] == {'auth_method': ['connection']}
    definitions = services['propertyDefinitions']
    uri = definitions['graph_neo4j_connection.uri']
    assert uri['required'] is True and uri['format'] == 'url' and 'secret' not in uri
    for name in ('password', 'token'):
        field = definitions[f'graph_neo4j_connection.{name}']
        # A field of a oneOf group is never required
        assert field['secret'] is True and 'required' not in field, name
    assert definitions['graph_neo4j_connection.password']['trim'] is False
    # The node keeps its own settings, and the selector lists the connection beside its two branches
    for own in ('uri', 'user', 'password', 'token', 'database'):
        assert f'graph_neo4j.{own}' in definitions, own
    [selector] = [prop for prop in services['properties'] if isinstance(prop, dict)]
    assert selector['name'] == 'auth_method' and selector['default'] == 'userpass'
    assert list(selector['enum']) == ['userpass', 'token', 'connection']
    assert selector['enum']['userpass']['properties'] == ['graph_neo4j.user', 'graph_neo4j.password']
    assert selector['enum']['token']['properties'] == ['graph_neo4j.token']
    assert 'properties' not in selector['enum']['connection']


# ==== The connection method =============================================================


def test_the_connection_method_fetches_once_and_signs_in_with_the_connections_password(monkeypatch, opened):
    served = StandInServer({'neo4j': {'uri': f'  {REMOTE}  ', 'user': 'reader', 'password': PASSWORD}})
    node = _node(monkeypatch, served, ON_CONNECTION)
    node.beginGlobal()
    try:
        assert served.fetches == [('neo4j', ())], 'one fetch, in beginGlobal'
        # The connection's URI and login, never the node's own URI; the node's database
        assert [(uri, auth) for uri, auth, _ in opened] == [(REMOTE, ('reader', PASSWORD))]
        assert node.uri == REMOTE and node.database == 'movies'
        assert {'database': 'movies'} in opened[0][2].session_kwargs
    finally:
        node.endGlobal()


def test_the_connection_method_signs_in_with_the_connections_token(monkeypatch, opened):
    served = StandInServer({'neo4j': {'uri': REMOTE, 'user': 'ignored', 'token': f' {TOKEN} '}})
    node = _node(monkeypatch, served, ON_CONNECTION)
    node.beginGlobal()
    try:
        assert served.fetches == [('neo4j', ())]
        assert [(uri, auth) for uri, auth, _ in opened] == [(REMOTE, ('bearer', TOKEN))]
    finally:
        node.endGlobal()


def test_a_connection_with_no_user_signs_in_as_neo4j(monkeypatch, opened):
    served = StandInServer({'neo4j': {'uri': REMOTE, 'user': ' ', 'password': PASSWORD}})
    node = _node(monkeypatch, served, ON_CONNECTION)
    node.beginGlobal()
    try:
        assert [auth for _, auth, _ in opened] == [('neo4j', PASSWORD)]
    finally:
        node.endGlobal()


def test_the_connections_login_is_held_on_the_instance_and_let_go_at_the_end(monkeypatch, opened):
    served = StandInServer({'neo4j': {'uri': REMOTE, 'password': PASSWORD}})
    node = _node(monkeypatch, served, ON_CONNECTION)
    node.beginGlobal()
    assert node.__dict__['connection']['password'] == PASSWORD
    # The class holds nothing of it
    assert _glb_mod.IGlobal.connection is None
    node.endGlobal()
    assert node.connection is None and node.driver is None
    assert opened[0][2].closed is True


def test_the_save_time_probe_skips_the_connection_method(monkeypatch, opened):
    warnings: list = []
    monkeypatch.setattr(_glb_mod, 'warning', lambda msg, *a, **kw: warnings.append(str(msg)))
    served = StandInServer({'neo4j': {'uri': REMOTE, 'password': PASSWORD}})
    node = _node(monkeypatch, served, ON_CONNECTION)
    node._probe_connection({'auth_method': 'connection', 'uri': OWN_URI})
    assert warnings == [] and opened == [] and served.fetches == []


# ==== The node's own login runs as before ===============================================


def test_a_node_with_its_own_password_asks_for_no_connection(monkeypatch, opened):
    served = StandInServer({'neo4j': {'uri': REMOTE, 'password': PASSWORD}})
    stored = {'uri': OWN_URI, 'auth_method': 'userpass', 'userpass': {'user': 'me', 'password': OWN_PASSWORD}}
    node = _node(monkeypatch, served, stored)
    node.beginGlobal()
    try:
        assert served.fetches == []
        assert node.connection is None
        assert [(uri, auth) for uri, auth, _ in opened] == [(OWN_URI, ('me', OWN_PASSWORD))]
    finally:
        node.endGlobal()


def test_a_node_with_its_own_token_asks_for_no_connection(monkeypatch, opened):
    served = StandInServer({'neo4j': {'uri': REMOTE, 'password': PASSWORD}})
    node = _node(monkeypatch, served, {'uri': OWN_URI, 'auth_method': 'token', 'token': {'token': OWN_TOKEN}})
    node.beginGlobal()
    try:
        assert served.fetches == []
        assert [(uri, auth) for uri, auth, _ in opened] == [(OWN_URI, ('bearer', OWN_TOKEN))]
    finally:
        node.endGlobal()


def test_a_node_with_an_empty_password_of_its_own_still_signs_in_on_its_own(monkeypatch, opened):
    """An empty password is a working setup (a server with authentication off): it asks for no connection."""
    served = StandInServer({'neo4j': {'uri': REMOTE, 'password': PASSWORD}})
    node = _node(monkeypatch, served, {})
    node.beginGlobal()
    try:
        assert served.fetches == []
        [(uri, auth, _)] = opened
        assert uri == 'neo4j://localhost:7687'
        assert auth[0] == 'neo4j' and not auth[1]
    finally:
        node.endGlobal()


# ==== Refusals ============================================================================


def test_a_refused_fetch_reaches_the_person_in_the_servers_words_and_builds_no_driver(monkeypatch, opened):
    served = StandInServer({'neo4j': {'uri': REMOTE, 'password': PASSWORD}})
    served.refuse('neo4j', 'unavailable', 'No connection is chosen for this node')
    node = _node(monkeypatch, served, ON_CONNECTION)

    with pytest.raises(ValueError) as refused:
        node.beginGlobal()

    message = str(refused.value)
    assert 'No connection is chosen for this node' in message
    assert 'Settings > Agent Connections' in message
    assert not isinstance(refused.value, CredentialRefused)
    assert PASSWORD not in message
    assert served.fetches == [('neo4j', ())]
    assert opened == [] and node.driver is None and node.connection is None


@pytest.mark.parametrize(
    'fields, said',
    [
        ({'uri': ' ', 'password': PASSWORD}, "connection's URI is empty"),
        ({'uri': REMOTE}, 'neither a password nor a token'),
        ({'uri': REMOTE, 'password': PASSWORD, 'token': TOKEN}, 'both a password and a token'),
    ],
    ids=['no-uri', 'no-login', 'two-logins'],
)
def test_a_connection_with_no_usable_login_is_refused_without_quoting_it(monkeypatch, opened, fields, said):
    node = _node(monkeypatch, StandInServer({'neo4j': fields}), ON_CONNECTION)

    with pytest.raises(ValueError, match=said) as refused:
        node.beginGlobal()

    message = str(refused.value)
    assert PASSWORD not in message and TOKEN not in message and REMOTE_HOST not in message
    assert opened == [] and node.driver is None and node.connection is None


# ==== The http rule on the connection's URI ================================================


@pytest.mark.parametrize('login', ['password', 'token'])
def test_a_connections_login_to_a_remote_http_uri_is_refused_in_words(monkeypatch, opened, login):
    secret = TOKEN if login == 'token' else PASSWORD
    served = StandInServer({'neo4j': {'uri': f'http://{REMOTE_HOST}:7474', login: secret}})
    node = _node(monkeypatch, served, ON_CONNECTION)

    with pytest.raises(ValueError) as refused:
        node.beginGlobal()

    message = str(refused.value)
    assert message.startswith(f'This Neo4j connection would send its {login} in clear text'), message
    assert 'its URI is http://' in message
    assert secret not in message and REMOTE_HOST not in message
    assert opened == [] and node.driver is None and node.connection is None


@pytest.mark.parametrize('uri', ['http://localhost:7474', 'http://127.0.0.1:7474'])
def test_a_connections_login_to_a_server_on_this_machine_is_not_refused(monkeypatch, opened, uri):
    served = StandInServer({'neo4j': {'uri': uri, 'password': PASSWORD}})
    node = _node(monkeypatch, served, ON_CONNECTION)
    node.beginGlobal()
    try:
        assert [(built, auth) for built, auth, _ in opened] == [(uri, ('neo4j', PASSWORD))]
    finally:
        node.endGlobal()


def test_the_nodes_own_password_to_a_remote_http_uri_is_refused_in_words(monkeypatch, opened):
    served = StandInServer({'neo4j': {'uri': REMOTE, 'password': PASSWORD}})
    stored = {
        'uri': f'http://{REMOTE_HOST}:7474',
        'auth_method': 'userpass',
        'userpass': {'user': 'me', 'password': OWN_PASSWORD},
    }
    node = _node(monkeypatch, served, stored)

    with pytest.raises(ValueError) as refused:
        node.beginGlobal()

    message = str(refused.value)
    assert message.startswith('The Neo4j node would send its password in clear text'), message
    assert OWN_PASSWORD not in message and REMOTE_HOST not in message
    assert served.fetches == [] and opened == [] and node.driver is None


# ==== No message quotes a secret ===========================================================


@pytest.mark.parametrize(
    'fields',
    [
        {'uri': '', 'password': PASSWORD},
        {'uri': REMOTE},
        {'uri': REMOTE, 'password': PASSWORD, 'token': TOKEN},
        {'uri': f'http://{REMOTE_HOST}:7474', 'password': PASSWORD},
        {'uri': f'http://{REMOTE_HOST}:7474', 'token': TOKEN},
    ],
    ids=['no-uri', 'neither', 'both', 'http-password', 'http-token'],
)
def test_no_error_names_a_secret_value(monkeypatch, opened, fields):
    node = _node(monkeypatch, StandInServer({'neo4j': fields}), ON_CONNECTION)
    with pytest.raises(Exception) as refused:
        node.beginGlobal()
    message = str(refused.value)
    assert PASSWORD not in message and TOKEN not in message
    assert opened == []


# ==== A login written into the URI ========================================================

#: A user name and password written into a URI, which no refusal may quote
URL_USER, URL_PASSWORD = 'url-user-not-for-the-message', 'url-password-not-for-the-message'

#: A Bolt URI that carries a login before its host
URI_WITH_LOGIN = f'neo4j+s://{URL_USER}:{URL_PASSWORD}@{REMOTE_HOST}:7687'


@pytest.mark.parametrize(
    'served, stored, words',
    [
        ({'neo4j': {'uri': URI_WITH_LOGIN, 'password': PASSWORD}}, ON_CONNECTION, "This Neo4j connection's URI"),
        (
            {},
            {'uri': URI_WITH_LOGIN, 'auth_method': 'userpass', 'userpass': {'user': 'me', 'password': OWN_PASSWORD}},
            "The Neo4j node's Connection URI",
        ),
    ],
    ids=['connection', 'own settings'],
)
def test_a_uri_with_a_login_before_its_host_is_refused_naming_neither(monkeypatch, opened, served, stored, words):
    """Red on the code before the check: the driver was built on the URI, its login included."""
    node = _node(monkeypatch, StandInServer(served), stored)

    with pytest.raises(ValueError) as refused:
        node.beginGlobal()

    message = str(refused.value)
    assert message.startswith(words) and 'user name or password' in message, message
    assert URL_USER not in message and URL_PASSWORD not in message and REMOTE_HOST not in message
    assert opened == [] and node.driver is None and node.connection is None
