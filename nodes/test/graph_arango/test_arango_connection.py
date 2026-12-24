# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
ArangoDB on its ArangoDB connection: the node always signs in with the endpoint and login the server holds.

The node asks the server for its ``arangodb`` connection once, when the control starts, and opens python-arango on
the connection's endpoint with the connection's login: a user's password (HTTP Basic) or a token (a bearer header),
the connection holding exactly one of the two. The node's Database is its own. The login is held on the IGlobal
instance and let go at endGlobal. The node declares no endpoint and no login of its own, and a stored pipeline that
still holds one is refused, naming the setting.

A refused fetch reaches the person in the server's words, and no client is built. No error quotes a password or a
token.

The node starts through ``IGlobal.beginGlobal`` with the real python-arango and requests, as its other start tests
start it: every request is answered in the process (``wire``), and a socket connect fails the test.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from rocketlib.config import ConfigError
from rocketlib.credentials import CredentialRefused
from rocketlib.testing.credentials import StandInServer

# The node's module and the in-process wire are the fixtures the node's other start tests use
from .test_arango_no_environment import _token, node, wire  # noqa: F401 - pytest fixtures, used by name

SERVICES = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'graph_arango' / 'services.json'

#: The connection's password, which no error may quote.
PASSWORD = 'arango-CONNECTION-password'

#: A password a pipeline stored in the node's own settings, which no refusal may quote.
OWN_PASSWORD = 'arango-OWN-password'

#: The connection's endpoint: another machine, over https.
REMOTE = 'https://arango.remote.example:8529'

#: An ArangoDB that is not this machine, which no refusal may name.
REMOTE_HOST = 'arango.remote.example'

#: What the connection allows for the database: every one.
ALL = {'arangodb': {'database': ['*']}}


def _services() -> dict:
    """The node's services.json: JSON with ``//`` comment lines."""
    lines = [line for line in SERVICES.read_text(encoding='utf-8').splitlines() if not line.strip().startswith('//')]
    return json.loads('\n'.join(lines))


def _unstarted(node, monkeypatch, served, **config):  # noqa: F811 - the fixture's value
    """The node's global on ``served``, naming its connection, with ``config`` as stored, before the start."""
    monkeypatch.setattr(node.IGlobal, 'server', served)
    glb = node.IGlobal.__new__(node.IGlobal)
    glb.glb = SimpleNamespace(
        logicalType='rocketride.db_arango', connConfig={'connection': 'ArangoDB', 'database': 'app', **config}
    )
    return glb


def _basic(user: str, password: str) -> str:
    """The Authorization header python-arango sends for a user and password."""
    return 'Basic ' + base64.b64encode(f'{user}:{password}'.encode('utf-8')).decode('ascii')


# ==== The service file ================================================================


def test_the_service_always_takes_an_arangodb_connection():
    services = _services()
    block = services['credentials']
    assert block['type'] == 'arangodb' and block['label'] == 'ArangoDB' and block['description']
    assert 'when' not in block
    assert block['properties'] == [
        'arangodb_connection.endpoint',
        'arangodb_connection.user',
        'arangodb_connection.password',
        'arangodb_connection.token',
        'arangodb_connection.noLogin',
    ]
    # A "oneOf" cannot say "neither": a server with no password is the No password switch, set on purpose
    assert 'oneOf' not in block
    # The database is a scoped setting with no default: the connection narrows it and gives it when it is empty
    # The name goes unquoted into the URL path (/_db/<name>/): one segment, so no pattern admits a "/"
    assert block['scopes'] == [{'field': 'database', 'segment': True}]
    definitions = services['propertyDefinitions']
    assert 'default' not in definitions['arangodb.database']
    assert not definitions['arangodb.database'].get('required')
    endpoint = definitions['arangodb_connection.endpoint']
    assert endpoint['required'] is True and endpoint['format'] == 'url' and 'secret' not in endpoint
    no_login = definitions['arangodb_connection.noLogin']
    assert no_login['type'] == 'boolean' and no_login['default'] is False and 'secret' not in no_login
    for name in ('password', 'token'):
        field = definitions[f'arangodb_connection.{name}']
        assert field['secret'] is True and 'required' not in field
    # The endpoint and the login are the connection's only: the node declares none of its own, and no secret
    for own in ('endpoint', 'user', 'password', 'token', 'noLogin'):
        assert f'arangodb.{own}' not in definitions, own
    own_secrets = [
        name for name, field in definitions.items() if field.get('secret') and name not in block['properties']
    ]
    assert own_secrets == []
    # No setting reads the engine's environment
    assert 'ROCKETRIDE_' not in SERVICES.read_text(encoding='utf-8')


def test_the_settings_are_the_database_and_the_query_settings_at_the_root():
    """No authentication selector is left: the node's own settings sit at the root, as they were stored."""
    assert _services()['properties'] == [
        'arangodb.db_description',
        'arangodb.database',
        'arangodb.max_attempts',
        'arangodb.max_execute_rows',
        'arangodb.allow_execute',
    ]


# ==== The connection ======================================================================


def test_the_node_fetches_once_and_signs_in_with_the_connections_password(node, wire, monkeypatch):  # noqa: F811
    """Red on the code that signed in with the node's own login unless its authentication method named the connection."""
    served = StandInServer({'arangodb': {'endpoint': REMOTE, 'user': 'reader', 'password': PASSWORD}}, scopes=ALL)
    glb = _unstarted(node, monkeypatch, served)
    glb.beginGlobal()
    try:
        assert served.fetches == ['arangodb'], 'one fetch, in beginGlobal'
        assert glb.endpoint == REMOTE
        assert wire.sent, 'beginGlobal sent nothing'
        # The node's database, on the connection's endpoint
        assert any('/_db/app/' in sent.request.url for sent in wire.sent)
        for sent in wire.sent:
            # The connection's endpoint, with the connection's login
            assert sent.request.url.startswith(REMOTE), sent.request.url
            assert sent.request.headers.get('Authorization') == _basic('reader', PASSWORD), sent.request.path_url
    finally:
        glb.endGlobal()


@pytest.mark.parametrize(
    'endpoint',
    [
        f'https://url-user:url-password-not-sent@{REMOTE_HOST}:8529',
        f'{REMOTE},https://url-user:url-password-not-sent@{REMOTE_HOST}:8530',
    ],
    ids=['one-host', 'second-host'],
)
def test_a_login_in_the_endpoint_is_refused_at_start_and_nothing_is_sent(node, wire, monkeypatch, endpoint):  # noqa: F811
    """Red on the code that left the login out of the address and signed in with the connection's token."""
    served = StandInServer({'arangodb': {'endpoint': endpoint, 'token': _token()}}, scopes=ALL)
    glb = _unstarted(node, monkeypatch, served)
    with pytest.raises(ValueError, match="ArangoDB: the ArangoDB connection's endpoint holds a login") as refused:
        glb.beginGlobal()
    assert 'url-password-not-sent' not in str(refused.value) and REMOTE_HOST not in str(refused.value)
    assert wire.sent == [] and glb.client is None and glb.connection is None


def test_the_node_signs_in_with_the_connections_token(node, wire, monkeypatch):  # noqa: F811
    token = _token()
    served = StandInServer({'arangodb': {'endpoint': REMOTE, 'user': 'ignored', 'token': token}}, scopes=ALL)
    glb = _unstarted(node, monkeypatch, served)
    glb.beginGlobal()
    try:
        assert served.fetches == ['arangodb']
        assert wire.sent, 'beginGlobal sent nothing'
        for sent in wire.sent:
            assert sent.request.url.startswith(REMOTE), sent.request.url
            assert sent.request.headers.get('Authorization') == f'bearer {token}', sent.request.path_url
    finally:
        glb.endGlobal()


def test_a_connection_with_no_user_signs_in_as_root(node, wire, monkeypatch):  # noqa: F811
    served = StandInServer({'arangodb': {'endpoint': REMOTE, 'user': ' ', 'password': PASSWORD}}, scopes=ALL)
    glb = _unstarted(node, monkeypatch, served)
    glb.beginGlobal()
    try:
        assert all(sent.request.headers.get('Authorization') == _basic('root', PASSWORD) for sent in wire.sent)
    finally:
        glb.endGlobal()


def test_the_connections_login_is_held_on_the_instance_and_let_go_at_the_end(node, wire, monkeypatch):  # noqa: F811
    served = StandInServer({'arangodb': {'endpoint': REMOTE, 'password': PASSWORD}}, scopes=ALL)
    glb = _unstarted(node, monkeypatch, served)
    glb.beginGlobal()
    assert glb.__dict__['connection']['password'] == PASSWORD
    # The class holds nothing of it
    assert node.IGlobal.connection is None
    glb.endGlobal()
    assert glb.connection is None and glb.client is None


# ==== A stored endpoint or login of the node's own ========================================


@pytest.mark.parametrize(
    'stored, name',
    [
        ({'endpoint': 'http://127.0.0.1:8529'}, 'endpoint'),
        ({'auth_method': 'userpass', 'userpass': {'user': 'root', 'password': OWN_PASSWORD}}, 'userpass'),
        ({'auth_method': 'token', 'token': {'token': _token()}}, 'token'),
        ({'auth_method': 'connection'}, 'auth_method'),
    ],
    ids=['endpoint', 'userpass', 'token', 'auth-method'],
)
def test_a_stored_endpoint_or_login_of_the_nodes_own_is_refused_by_name(node, wire, monkeypatch, stored, name):  # noqa: F811
    """Red on the code that took the node's own endpoint and login: the settings are gone, and the resolver names them."""
    served = StandInServer({'arangodb': {'endpoint': REMOTE, 'password': PASSWORD}}, scopes=ALL)
    glb = _unstarted(node, monkeypatch, served, **stored)
    try:
        with pytest.raises(ConfigError, match=name) as refused:
            glb.beginGlobal()
        assert OWN_PASSWORD not in str(refused.value)
        assert wire.sent == [] and served.fetches == []
    finally:
        glb.endGlobal()


# ==== Refusals ============================================================================


def test_a_refused_fetch_reaches_the_person_in_the_servers_words_and_builds_no_client(node, wire, monkeypatch):  # noqa: F811
    served = StandInServer({'arangodb': {'endpoint': REMOTE, 'password': PASSWORD}}, scopes=ALL)
    served.refuse('arangodb', 'unavailable', 'No connection is chosen for this node')
    glb = _unstarted(node, monkeypatch, served)

    with pytest.raises(ValueError) as refused:
        glb.beginGlobal()

    message = str(refused.value)
    assert 'No connection is chosen for this node' in message
    assert 'Settings > Agent Connections' in message
    assert PASSWORD not in message
    assert served.fetches == ['arangodb']
    assert wire.sent == []
    assert glb.client is None and glb.connection is None


def _start(glb):
    """Start the node; what the start raised, or None when it started."""
    try:
        glb.beginGlobal()
    except Exception as e:
        return e
    return None


@pytest.mark.parametrize('no_login', [True, 'true'], ids=['switch', 'switch-as-text'])
def test_no_password_signs_in_as_the_user_with_an_empty_password(node, wire, monkeypatch, no_login):  # noqa: F811
    """Red on the code that refused a connection holding neither a password nor a token.

    A server with authentication off, or a user whose password is empty: python-arango always sends a login, so the
    node sends the user (root when empty) with an empty password, to the connection's endpoint only.
    """
    served = StandInServer({'arangodb': {'endpoint': REMOTE, 'noLogin': no_login}}, scopes=ALL)
    glb = _unstarted(node, monkeypatch, served)
    try:
        assert _start(glb) is None
        assert wire.sent, 'beginGlobal sent nothing'
        for sent in wire.sent:
            assert sent.request.url.startswith(REMOTE), sent.request.url
            assert sent.request.headers.get('Authorization') == _basic('root', ''), sent.request.path_url
    finally:
        glb.endGlobal()


@pytest.mark.parametrize('held', ['password', 'token'])
def test_no_password_with_a_password_or_token_held_is_refused(node, wire, monkeypatch, held):  # noqa: F811
    """Red on the code that signed in with what the connection held: which one it means is not said."""
    token = _token()
    login = {'password': PASSWORD} if held == 'password' else {'token': token}
    glb = _unstarted(
        node, monkeypatch, StandInServer({'arangodb': {'endpoint': REMOTE, 'noLogin': True, **login}}, scopes=ALL)
    )
    with pytest.raises(ValueError, match='No password is on') as refused:
        glb.beginGlobal()
    assert PASSWORD not in str(refused.value) and token not in str(refused.value)
    assert wire.sent == [] and glb.client is None


@pytest.mark.parametrize(
    'fields, said',
    [
        ({'endpoint': ' ', 'password': PASSWORD}, "connection's endpoint is empty"),
        ({'endpoint': REMOTE}, 'neither a password nor a token: set one, or turn on No password'),
        ({'endpoint': REMOTE, 'noLogin': False}, 'neither a password nor a token: set one, or turn on No password'),
        ({'endpoint': REMOTE, 'password': PASSWORD, 'token': 'a-token-value'}, 'both a password and a token'),
    ],
    ids=['no-endpoint', 'no-login', 'no-login-switch-off', 'two-logins'],
)
def test_a_connection_with_no_usable_login_is_refused_without_quoting_it(node, wire, monkeypatch, fields, said):  # noqa: F811
    glb = _unstarted(node, monkeypatch, StandInServer({'arangodb': fields}, scopes=ALL))

    with pytest.raises(ValueError, match=said) as refused:
        glb.beginGlobal()

    message = str(refused.value)
    assert PASSWORD not in message and 'a-token-value' not in message and REMOTE_HOST not in message
    assert wire.sent == [] and glb.client is None


def test_an_unreachable_connection_endpoint_names_the_connection_not_the_host(node, wire, monkeypatch):  # noqa: F811
    wire.unreachable = True
    served = StandInServer({'arangodb': {'endpoint': REMOTE, 'password': PASSWORD}}, scopes=ALL)
    glb = _unstarted(node, monkeypatch, served)

    with pytest.raises(ValueError) as raised:
        glb.beginGlobal()

    said = str(raised.value)
    assert said.startswith('ArangoDB: the server could not be reached'), said
    assert "the ArangoDB connection's endpoint" in said
    assert REMOTE_HOST not in said and PASSWORD not in said
    assert glb.client is None and glb.connection is None


# ==== The database: the node's, or the one its connection allows ===========================


def test_a_node_that_names_no_database_opens_the_one_its_connection_allows(node, wire, monkeypatch):  # noqa: F811
    served = StandInServer(
        {'arangodb': {'endpoint': REMOTE, 'password': PASSWORD}}, scopes={'arangodb': {'database': ['sales']}}
    )
    glb = _unstarted(node, monkeypatch, served, database=None)
    glb.beginGlobal()
    try:
        assert glb.database == 'sales'
        assert any('/_db/sales/' in sent.request.url for sent in wire.sent)
    finally:
        glb.endGlobal()


@pytest.mark.parametrize(
    ('database', 'allowed', 'words'),
    [
        pytest.param(None, ['a', 'b'], 'allows more than one database', id='none-named-several-allowed'),
        pytest.param(None, ['*'], 'allows more than one database', id='none-named-every-one-allowed'),
        pytest.param(None, [], 'does not allow any database', id='none-named-none-allowed'),
        pytest.param('app', ['sales'], 'does not allow app', id='named-not-allowed'),
    ],
)
def test_a_database_the_connection_does_not_give_is_refused_before_anything_is_sent(
    node,  # noqa: F811
    wire,  # noqa: F811
    monkeypatch,
    database,
    allowed,
    words,
):
    served = StandInServer(
        {'arangodb': {'endpoint': REMOTE, 'password': PASSWORD}},
        scopes={'arangodb': {'database': allowed}},
        names={'arangodb': 'Arango prod'},
    )
    glb = _unstarted(node, monkeypatch, served, database=database)

    with pytest.raises(CredentialRefused, match=f'^Arango prod .*{words}') as refused:
        glb.beginGlobal()

    assert refused.value.code == 'not_allowed'
    assert wire.sent == [] and glb.client is None and glb.connection is None


def _segments() -> dict:
    """The scoped settings the service declares one URL path segment, as the server names them to the node."""
    scopes = _services()['credentials']['scopes']
    return {'arangodb': [scope['field'] for scope in scopes if scope.get('segment') is True]}


def test_a_database_a_pattern_allows_only_by_leaving_its_segment_is_refused_before_anything_is_sent(
    node,  # noqa: F811
    wire,  # noqa: F811
    monkeypatch,
):
    """Red on the scope without ``"segment": true``: ``tenant-*`` took ``tenant-a/../secret``.

    python-arango puts the name into the URL path unquoted, so the request went to ``/_db/secret/`` with the
    connection's login.
    """
    served = StandInServer(
        {'arangodb': {'endpoint': REMOTE, 'password': PASSWORD}},
        scopes={'arangodb': {'database': ['tenant-*']}},
        segments=_segments(),
        names={'arangodb': 'Arango prod'},
    )
    glb = _unstarted(node, monkeypatch, served, database='tenant-a/../secret')

    with pytest.raises(CredentialRefused, match='^Arango prod .*does not allow') as refused:
        glb.beginGlobal()

    assert refused.value.code == 'not_allowed'
    assert wire.sent == [] and glb.client is None and glb.connection is None


def test_a_database_the_pattern_allows_is_opened(node, wire, monkeypatch):  # noqa: F811
    served = StandInServer(
        {'arangodb': {'endpoint': REMOTE, 'password': PASSWORD}},
        scopes={'arangodb': {'database': ['tenant-*']}},
        segments=_segments(),
    )
    glb = _unstarted(node, monkeypatch, served, database='tenant-a')
    glb.beginGlobal()
    try:
        assert glb.database == 'tenant-a'
        assert wire.sent and all(
            '/_db/tenant-a/' in sent.request.url for sent in wire.sent if '/_db/' in sent.request.url
        )
    finally:
        glb.endGlobal()


# ==== Plain http ==========================================================================


@pytest.mark.parametrize('endpoint', [f'http://{REMOTE_HOST}:8529', 'http://localhost:8529'])
def test_a_connections_login_is_sent_over_plain_http_to_any_server(node, wire, monkeypatch, endpoint):  # noqa: F811
    served = StandInServer({'arangodb': {'endpoint': endpoint, 'password': PASSWORD}}, scopes=ALL)
    glb = _unstarted(node, monkeypatch, served)
    glb.beginGlobal()
    try:
        assert wire.sent, 'beginGlobal sent nothing'
        for sent in wire.sent:
            assert sent.request.url.startswith(endpoint), sent.request.url
            assert sent.request.headers.get('Authorization') == _basic('root', PASSWORD), sent.request.path_url
    finally:
        glb.endGlobal()
