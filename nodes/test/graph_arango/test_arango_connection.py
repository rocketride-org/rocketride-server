# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
ArangoDB on an ArangoDB connection: the connection method signs in with the endpoint and login the server holds.

A node whose authentication method is "connection" asks the server for its ``arangodb`` connection once, when the
control starts, and opens python-arango on the connection's endpoint with the connection's login: a user's password
(HTTP Basic) or a token (a bearer header), the connection holding exactly one of the two. The node's Database is
still its own, and its Endpoint is not used. The login is held on the IGlobal instance and let go at endGlobal. The
user/password and token methods ask for no connection and run exactly as before.

A refused fetch reaches the person in the server's words, and no client is built. The connection's password or token
goes over plain http:// only to a server on this machine, each host of a comma-separated endpoint checked. No error
quotes a password or a token.

The node starts through ``IGlobal.beginGlobal`` with the real python-arango and requests, as its other start tests
start it: every request is answered in the process (``wire``), and a socket connect fails the test.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from rocketlib.testing.credentials import StandInServer

# The node's module and the in-process wire are the fixtures the node's other start tests use
from .test_arango_no_environment import _token, node, wire  # noqa: F401 - pytest fixtures, used by name

SERVICES = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'graph_arango' / 'services.json'

#: The connection's password, which no error may quote.
PASSWORD = 'arango-CONNECTION-password'

#: The node's own password, which a node on its own login sends as before.
OWN_PASSWORD = 'arango-OWN-password'

#: The connection's endpoint: another machine, over https.
REMOTE = 'https://arango.remote.example:8529'

#: An ArangoDB that is not this machine, which no refusal may name.
REMOTE_HOST = 'arango.remote.example'

#: The node's own endpoint, which the connection method does not use.
OWN_ENDPOINT = 'http://127.0.0.1:8529'


def _services() -> dict:
    """The node's services.json: JSON with ``//`` comment lines."""
    lines = [line for line in SERVICES.read_text(encoding='utf-8').splitlines() if not line.strip().startswith('//')]
    return json.loads('\n'.join(lines))


def _unstarted(node, monkeypatch, served, **config):  # noqa: F811 - the fixture's value
    """The node's global on ``served``, with ``config`` as stored, as the engine builds it before the start."""
    monkeypatch.setattr(node.IGlobal, 'server', served)
    glb = node.IGlobal.__new__(node.IGlobal)
    glb.glb = SimpleNamespace(logicalType='db_arango', connConfig={'database': 'app', **config})
    return glb


def _on_connection(node, monkeypatch, served):  # noqa: F811 - the fixture's value
    """The node on the connection method, its own Endpoint left as stored."""
    return _unstarted(node, monkeypatch, served, endpoint=OWN_ENDPOINT, auth_method='connection')


def _basic(user: str, password: str) -> str:
    """The Authorization header python-arango sends for a user and password."""
    return 'Basic ' + base64.b64encode(f'{user}:{password}'.encode('utf-8')).decode('ascii')


# ==== The service file ================================================================


def test_the_service_declares_an_arangodb_connection_for_the_connection_method_only():
    services = _services()
    block = services['credentials']
    assert block['type'] == 'arangodb' and block['label'] == 'ArangoDB' and block['description']
    assert block['properties'] == [
        'arangodb_connection.endpoint',
        'arangodb_connection.user',
        'arangodb_connection.password',
        'arangodb_connection.token',
    ]
    assert block['oneOf'] == [['password'], ['token']]
    # The password and token sit in the selector's branches, and "when" reads root settings only
    assert block['when'] == {'auth_method': ['connection']}
    definitions = services['propertyDefinitions']
    endpoint = definitions['arangodb_connection.endpoint']
    assert endpoint['required'] is True and endpoint['format'] == 'url' and 'secret' not in endpoint
    for name in ('password', 'token'):
        field = definitions[f'arangodb_connection.{name}']
        assert field['secret'] is True and 'required' not in field
    # The node keeps its own login, and the selector lists the connection beside its two branches
    [selector] = [prop for prop in services['properties'] if isinstance(prop, dict)]
    assert selector['name'] == 'auth_method' and selector['default'] == 'userpass'
    assert list(selector['enum']) == ['userpass', 'token', 'connection']
    assert selector['enum']['userpass']['properties'] == ['arangodb.user', 'arangodb.password']
    assert selector['enum']['token']['properties'] == ['arangodb.token']
    assert 'properties' not in selector['enum']['connection']
    # No setting reads the engine's environment
    assert 'ROCKETRIDE_' not in SERVICES.read_text(encoding='utf-8')


# ==== The connection method =============================================================


def test_the_connection_method_fetches_once_and_signs_in_with_the_connections_password(node, wire, monkeypatch):  # noqa: F811
    served = StandInServer({'arangodb': {'endpoint': REMOTE, 'user': 'reader', 'password': PASSWORD}})
    glb = _on_connection(node, monkeypatch, served)
    glb.beginGlobal()
    try:
        assert served.fetches == [('arangodb', ())], 'one fetch, in beginGlobal'
        assert glb.endpoint == REMOTE
        assert wire.sent, 'beginGlobal sent nothing'
        # The node's database, on the connection's endpoint
        assert any('/_db/app/' in sent.request.url for sent in wire.sent)
        for sent in wire.sent:
            # The connection's endpoint, never the node's own, with the connection's login
            assert sent.request.url.startswith(REMOTE), sent.request.url
            assert sent.request.headers.get('Authorization') == _basic('reader', PASSWORD), sent.request.path_url
    finally:
        glb.endGlobal()


def test_the_connection_method_signs_in_with_the_connections_token(node, wire, monkeypatch):  # noqa: F811
    token = _token()
    served = StandInServer({'arangodb': {'endpoint': REMOTE, 'user': 'ignored', 'token': token}})
    glb = _on_connection(node, monkeypatch, served)
    glb.beginGlobal()
    try:
        assert served.fetches == [('arangodb', ())]
        assert wire.sent, 'beginGlobal sent nothing'
        for sent in wire.sent:
            assert sent.request.url.startswith(REMOTE), sent.request.url
            assert sent.request.headers.get('Authorization') == f'bearer {token}', sent.request.path_url
    finally:
        glb.endGlobal()


def test_a_connection_with_no_user_signs_in_as_root(node, wire, monkeypatch):  # noqa: F811
    served = StandInServer({'arangodb': {'endpoint': REMOTE, 'user': ' ', 'password': PASSWORD}})
    glb = _on_connection(node, monkeypatch, served)
    glb.beginGlobal()
    try:
        assert all(sent.request.headers.get('Authorization') == _basic('root', PASSWORD) for sent in wire.sent)
    finally:
        glb.endGlobal()


def test_the_connections_login_is_held_on_the_instance_and_let_go_at_the_end(node, wire, monkeypatch):  # noqa: F811
    served = StandInServer({'arangodb': {'endpoint': REMOTE, 'password': PASSWORD}})
    glb = _on_connection(node, monkeypatch, served)
    glb.beginGlobal()
    assert glb.__dict__['connection']['password'] == PASSWORD
    # The class holds nothing of it
    assert node.IGlobal.connection is None
    glb.endGlobal()
    assert glb.connection is None and glb.client is None


# ==== The node's own login runs as before ===============================================


def test_a_node_with_its_own_password_asks_for_no_connection(node, wire, monkeypatch):  # noqa: F811
    served = StandInServer({'arangodb': {'endpoint': REMOTE, 'password': PASSWORD}})
    glb = _unstarted(
        node,
        monkeypatch,
        served,
        endpoint=OWN_ENDPOINT,
        auth_method='userpass',
        userpass={'user': 'root', 'password': OWN_PASSWORD},
    )
    glb.beginGlobal()
    try:
        assert served.fetches == []
        assert glb.connection is None
        for sent in wire.sent:
            assert sent.request.url.startswith(OWN_ENDPOINT), sent.request.url
            assert sent.request.headers.get('Authorization') == _basic('root', OWN_PASSWORD), sent.request.path_url
    finally:
        glb.endGlobal()


def test_a_node_with_its_own_token_asks_for_no_connection(node, wire, monkeypatch):  # noqa: F811
    token = _token()
    served = StandInServer({'arangodb': {'endpoint': REMOTE, 'password': PASSWORD}})
    glb = _unstarted(node, monkeypatch, served, endpoint=OWN_ENDPOINT, auth_method='token', token={'token': token})
    glb.beginGlobal()
    try:
        assert served.fetches == []
        for sent in wire.sent:
            assert sent.request.url.startswith(OWN_ENDPOINT), sent.request.url
            assert sent.request.headers.get('Authorization') == f'bearer {token}', sent.request.path_url
    finally:
        glb.endGlobal()


def test_a_node_with_an_empty_password_of_its_own_still_signs_in_on_its_own(node, wire, monkeypatch):  # noqa: F811
    """An empty password is a login ArangoDB accepts (root on a local server): it asks for no connection, as before."""
    served = StandInServer({'arangodb': {'endpoint': REMOTE, 'password': PASSWORD}})
    glb = _unstarted(node, monkeypatch, served, endpoint=OWN_ENDPOINT)
    glb.beginGlobal()
    try:
        assert served.fetches == []
        assert all(sent.request.headers.get('Authorization') == _basic('root', '') for sent in wire.sent)
    finally:
        glb.endGlobal()


# ==== Refusals ============================================================================


def test_a_refused_fetch_reaches_the_person_in_the_servers_words_and_builds_no_client(node, wire, monkeypatch):  # noqa: F811
    served = StandInServer({'arangodb': {'endpoint': REMOTE, 'password': PASSWORD}})
    served.refuse('arangodb', 'unavailable', 'No connection is chosen for this node')
    glb = _on_connection(node, monkeypatch, served)

    with pytest.raises(ValueError) as refused:
        glb.beginGlobal()

    message = str(refused.value)
    assert 'No connection is chosen for this node' in message
    assert 'Settings > Agent Connections' in message
    assert PASSWORD not in message
    assert served.fetches == [('arangodb', ())]
    assert wire.sent == []
    assert glb.client is None and glb.connection is None


@pytest.mark.parametrize(
    'fields, said',
    [
        ({'endpoint': ' ', 'password': PASSWORD}, "connection's endpoint is empty"),
        ({'endpoint': REMOTE}, 'neither a password nor a token'),
        ({'endpoint': REMOTE, 'password': PASSWORD, 'token': 'a-token-value'}, 'both a password and a token'),
    ],
    ids=['no-endpoint', 'no-login', 'two-logins'],
)
def test_a_connection_with_no_usable_login_is_refused_without_quoting_it(node, wire, monkeypatch, fields, said):  # noqa: F811
    glb = _on_connection(node, monkeypatch, StandInServer({'arangodb': fields}))

    with pytest.raises(ValueError, match=said) as refused:
        glb.beginGlobal()

    message = str(refused.value)
    assert PASSWORD not in message and 'a-token-value' not in message and REMOTE_HOST not in message
    assert wire.sent == [] and glb.client is None


def test_an_unreachable_connection_endpoint_names_the_connection_not_the_host(node, wire, monkeypatch):  # noqa: F811
    wire.unreachable = True
    served = StandInServer({'arangodb': {'endpoint': REMOTE, 'password': PASSWORD}})
    glb = _on_connection(node, monkeypatch, served)

    with pytest.raises(ValueError) as raised:
        glb.beginGlobal()

    said = str(raised.value)
    assert said.startswith('ArangoDB: the server could not be reached'), said
    assert "the ArangoDB connection's endpoint" in said
    assert REMOTE_HOST not in said and PASSWORD not in said
    assert glb.client is None and glb.connection is None


# ==== The http rule on the connection's endpoint ===========================================


@pytest.mark.parametrize('login', ['password', 'token'])
@pytest.mark.parametrize(
    'endpoint',
    [f'http://{REMOTE_HOST}:8529', f'http://localhost:8529,http://{REMOTE_HOST}:8529'],
    ids=['remote', 'one-remote-host-of-two'],
)
def test_a_connections_login_to_a_remote_http_endpoint_is_refused_in_words(node, wire, monkeypatch, login, endpoint):  # noqa: F811
    secret = _token() if login == 'token' else PASSWORD
    served = StandInServer({'arangodb': {'endpoint': endpoint, login: secret}})
    glb = _on_connection(node, monkeypatch, served)

    with pytest.raises(ValueError) as refused:
        glb.beginGlobal()

    message = str(refused.value)
    assert message.startswith(f'This ArangoDB connection would send its {login} in clear text'), message
    assert 'its endpoint is http://' in message
    assert secret not in message and REMOTE_HOST not in message
    assert wire.sent == []
    assert glb.client is None and glb.connection is None


@pytest.mark.parametrize('password', [' ', '   ', '\t'])
def test_a_connections_whitespace_password_to_a_remote_http_endpoint_is_refused(node, wire, monkeypatch, password):  # noqa: F811
    """Red on the code that stripped before deciding: the refusal was skipped and the whitespace password sent."""
    served = StandInServer({'arangodb': {'endpoint': f'http://{REMOTE_HOST}:8529', 'password': password}})
    glb = _on_connection(node, monkeypatch, served)

    with pytest.raises(ValueError) as refused:
        glb.beginGlobal()

    message = str(refused.value)
    assert message.startswith('This ArangoDB connection would send its password in clear text'), message
    assert REMOTE_HOST not in message
    assert wire.sent == []
    assert glb.client is None and glb.connection is None


@pytest.mark.parametrize('endpoint', ['http://localhost:8529', 'http://127.0.0.1:8529'])
def test_a_connections_login_to_a_server_on_this_machine_is_sent_over_http(node, wire, monkeypatch, endpoint):  # noqa: F811
    served = StandInServer({'arangodb': {'endpoint': endpoint, 'password': PASSWORD}})
    glb = _on_connection(node, monkeypatch, served)
    glb.beginGlobal()
    try:
        assert wire.sent, 'beginGlobal sent nothing'
        for sent in wire.sent:
            assert sent.request.url.startswith(endpoint), sent.request.url
            assert sent.request.headers.get('Authorization') == _basic('root', PASSWORD), sent.request.path_url
    finally:
        glb.endGlobal()


#: A user name and password written into an endpoint, which no refusal may quote
URL_USER, URL_PASSWORD = 'url-user-not-for-the-message', 'url-password-not-for-the-message'


@pytest.mark.parametrize(
    'endpoint',
    [
        f'https://{URL_USER}:{URL_PASSWORD}@{REMOTE_HOST}:8529',
        f'http://localhost:8529,https://{URL_USER}:{URL_PASSWORD}@{REMOTE_HOST}:8529',
    ],
    ids=['one-host', 'second-host-of-two'],
)
@pytest.mark.parametrize('path', ['connection', 'own settings'])
def test_an_endpoint_with_a_login_before_its_host_is_refused_naming_neither(node, wire, monkeypatch, endpoint, path):  # noqa: F811
    """Red on the code before the check: the start signed in, and its debug line printed the endpoint's login."""
    if path == 'connection':
        glb = _on_connection(
            node, monkeypatch, StandInServer({'arangodb': {'endpoint': endpoint, 'password': PASSWORD}})
        )
        words = "This ArangoDB connection's endpoint"
    else:
        glb = _unstarted(
            node,
            monkeypatch,
            StandInServer({}),
            endpoint=endpoint,
            auth_method='userpass',
            userpass={'user': 'root', 'password': OWN_PASSWORD},
        )
        words = "The ArangoDB node's connection endpoint"

    with pytest.raises(ValueError) as refused:
        glb.beginGlobal()

    message = str(refused.value)
    assert message.startswith(words) and 'user name or password' in message, message
    assert URL_USER not in message and URL_PASSWORD not in message and REMOTE_HOST not in message
    assert wire.sent == []
    assert glb.client is None and glb.connection is None
