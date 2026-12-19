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

"""n8n signing in with an n8n connection: ``authMode`` "connection" runs on the connection the server holds.

Such a node asks the server for its ``n8n`` connection when the control starts, holds the connection's URL, API key
and webhook credential on the IGlobal instance, and sends them only to that URL; the webhook auth mode, its header
name and TLS verification stay the node's, and its own base URL is not used. An API key or webhook credential of the
node's own beside the connection is refused. A stored configuration with no ``authMode`` (or "settings") asks for no
connection and runs exactly as before, its missing webhook credential refused in the schema's words as before. A
login written into the URL is never quoted in a message or a returned link. Engine-free at the top level: the node is
imported inside the tests, its server is rocketlib's ``StandInServer`` and its HTTP session a stand-in that records
what would be sent; nothing reaches a network.
"""

from __future__ import annotations

import importlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from rocketlib.config import ConfigError
from rocketlib.testing.credentials import StandInServer

_SERVICES_PATH = Path(__file__).resolve().parents[1] / 'src' / 'nodes' / 'tool_n8n' / 'services.json'

_REMOTE_HOST = 'n8n.example.com'

_API_KEY = 'n8n-connection-api-key-not-for-the-message'
_TOKEN = 'n8n-connection-token-not-for-the-message'
_PASSWORD = 'n8n-connection-password-not-for-the-message'
_HEADER_VALUE = 'n8n-connection-header-value-not-for-the-message'
_OWN_KEY = 'n8n-own-api-key-not-for-the-message'
_OWN_SECRET = 'n8n-own-secret-not-for-the-message'

#: Every secret value these tests hand the node: none may appear in an error
_SECRETS = (_API_KEY, _TOKEN, _PASSWORD, _HEADER_VALUE, _OWN_KEY, _OWN_SECRET)

#: The connection the server hands the node in these tests: an n8n elsewhere, over https, with an API key
CONNECTION = {'url': f'https://{_REMOTE_HOST}/', 'apikey': _API_KEY}

#: Signing in with the connection
_ON_CONNECTION = {'authMode': 'connection'}

#: Each webhook auth kind on a connection: (the node's stored settings, the connection's credential, the auth the
#: node assembles from them)
_WEBHOOK_KINDS = {
    'bearer': ({'webhookAuth': 'bearer'}, {'webhookToken': _TOKEN}, {'type': 'bearer', 'value': _TOKEN}),
    'jwt': ({'webhookAuth': 'jwt'}, {'webhookToken': _TOKEN}, {'type': 'jwt', 'value': _TOKEN}),
    'basic': (
        {'webhookAuth': 'basic'},
        {'webhookUser': 'conn-user', 'webhookPassword': _PASSWORD},
        {'type': 'basic', 'user': 'conn-user', 'password': _PASSWORD},
    ),
    'header': (
        {'webhookAuth': 'header', 'header': {'webhookHeaderName': 'X-Auth'}},
        {'webhookHeaderValue': _HEADER_VALUE},
        {'type': 'header', 'name': 'X-Auth', 'value': _HEADER_VALUE},
    ),
}


class _Response:
    """A JSON answer from n8n."""

    status_code = 200
    ok = True
    reason = 'OK'
    text = ''
    content = b''
    headers = {'Content-Type': 'application/json'}

    def json(self):
        return {'data': []}


class _Session:
    """A ``requests.Session`` stand-in that records every one built and each call's URL, headers and auth."""

    built: list = []

    def __init__(self):
        self.calls = []
        self.closed = False
        _Session.built.append(self)

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs.get('headers') or {}, kwargs.get('auth')))
        return _Response()

    def mount(self, prefix, adapter):
        pass

    def close(self):
        self.closed = True


def _services() -> dict:
    """The node's services.json, without its // comment lines."""
    text = _SERVICES_PATH.read_text(encoding='utf-8')
    return json.loads('\n'.join(line for line in text.splitlines() if not line.lstrip().startswith('//')))


@pytest.fixture
def gmod(monkeypatch):
    """The node's IGlobal module, its HTTP sessions built as stand-ins."""
    module = importlib.import_module('nodes.tool_n8n.IGlobal')
    _Session.built = []
    monkeypatch.setattr(module.n8n_client, 'no_cookie_session', _Session)
    return module


def _serve(monkeypatch, gmod, grants=None) -> StandInServer:
    """Give the node's IGlobal a server that serves ``grants`` (the n8n connection by default)."""
    served = StandInServer({'n8n': CONNECTION} if grants is None else grants)
    # ``server`` is a read-only property on the base: replaced on the class, which monkeypatch undoes
    monkeypatch.setattr(gmod.IGlobal, 'server', served, raising=False)
    return served


def _begin(gmod, stored):
    """Start the node's IGlobal on a stored config; ``self.config`` resolves it through the engine's schema."""
    glb = gmod.IGlobal()
    glb.glb = SimpleNamespace(logicalType='rocketride.tool_n8n', connConfig=stored)
    glb.beginGlobal()
    return glb


def _refusal(gmod, stored) -> str:
    """Start the node, which must refuse; the refusal's words, checked to name no secret value."""
    with pytest.raises(ValueError) as caught:
        _begin(gmod, stored)
    message = str(caught.value)
    assert not [secret for secret in _SECRETS if secret in message], message
    return message


# ==== The service file ================================================================


def test_the_service_declares_an_n8n_connection_for_the_connection_mode_only():
    services = _services()
    block = services['credentials']
    assert block['type'] == 'n8n' and block['label'] == 'n8n' and block['description']
    assert block['when'] == {'authMode': ['connection']}
    assert block['properties'] == [
        'tool_n8n_connection.url',
        'tool_n8n_connection.apikey',
        'tool_n8n_connection.webhookUser',
        'tool_n8n_connection.webhookPassword',
        'tool_n8n_connection.webhookHeaderValue',
        'tool_n8n_connection.webhookToken',
    ]
    definitions = services['propertyDefinitions']
    url = definitions['tool_n8n_connection.url']
    assert url['required'] is True and url['format'] == 'url' and 'secret' not in url
    for secret in ('apikey', 'webhookPassword', 'webhookHeaderValue', 'webhookToken'):
        field = definitions[f'tool_n8n_connection.{secret}']
        assert field['secret'] is True and 'required' not in field, secret
    assert 'secret' not in definitions['tool_n8n_connection.webhookUser']
    # The mode is a root setting, the node's own settings by default; the base URL keeps its default
    mode = definitions['tool_n8n.authMode']
    assert mode['default'] == 'settings' and [value for value, _title in mode['enum']] == ['settings', 'connection']
    assert 'tool_n8n.authMode' in services['properties']
    assert definitions['tool_n8n.baseUrl']['default'] == 'http://localhost:5678'
    assert not [name for name, field in definitions.items() if 'env' in field]


# ==== The connection mode ===============================================================


def test_a_node_signing_in_with_a_connection_asks_once_and_runs_on_it(gmod, monkeypatch):
    """Fails before the connection mode existed: no authMode setting, so the config does not resolve."""
    served = _serve(monkeypatch, gmod)
    glb = _begin(gmod, dict(_ON_CONNECTION))
    assert served.fetches == [('n8n', ())]
    assert glb.base_url == f'https://{_REMOTE_HOST}'
    assert glb.api_key == _API_KEY

    # Every API call carries the connection's key to the connection's URL, on the one session
    assert gmod.n8n_client.call(glb.http, glb.base_url, glb.api_key, 'GET', '/workflows') == {'data': []}
    assert len(_Session.built) == 1
    _method, url, headers, _auth = glb.http.calls[-1]
    assert url == f'https://{_REMOTE_HOST}/api/v1/workflows'
    assert headers['X-N8N-API-KEY'] == _API_KEY

    # Held on this instance, not the class; the control's end lets it go
    assert glb.__dict__['api_key'] == _API_KEY and gmod.IGlobal.api_key == ''
    http = glb.http
    glb.endGlobal()
    assert http.closed and glb.http is None and glb.api_key == '' and glb.webhook_auth is None


def test_the_nodes_own_base_url_is_not_used_on_a_connection(gmod, monkeypatch):
    _serve(monkeypatch, gmod)
    glb = _begin(gmod, {**_ON_CONNECTION, 'baseUrl': 'https://other.example.org'})
    assert glb.base_url == f'https://{_REMOTE_HOST}'
    glb.endGlobal()


@pytest.mark.parametrize('kind', sorted(_WEBHOOK_KINDS))
def test_the_webhook_credential_is_the_connections_under_the_nodes_auth_mode(gmod, monkeypatch, kind):
    stored, credential, expected = _WEBHOOK_KINDS[kind]
    _serve(monkeypatch, gmod, {'n8n': {'url': f'https://{_REMOTE_HOST}', **credential}})
    glb = _begin(gmod, {**_ON_CONNECTION, **stored})
    assert glb.webhook_auth == expected
    # No API key on this connection: only the webhook credential is sent, and only to the connection's URL
    assert glb.api_key == ''
    gmod.n8n_client.trigger_webhook(glb.http, glb.base_url, 'flow', {'data': 'x'}, auth=glb.webhook_auth)
    _method, url, headers, auth = glb.http.calls[-1]
    assert url == f'https://{_REMOTE_HOST}/webhook/flow'
    if kind == 'basic':
        assert auth == ('conn-user', _PASSWORD)
    elif kind == 'header':
        assert headers['X-Auth'] == _HEADER_VALUE
    else:
        assert headers['Authorization'] == f'Bearer {_TOKEN}'
    glb.endGlobal()


def test_the_nodes_own_tls_setting_holds_on_the_connection(gmod, monkeypatch):
    _serve(monkeypatch, gmod)
    assert _begin(gmod, {**_ON_CONNECTION, 'verifyTls': False}).verify_tls is False
    assert _begin(gmod, dict(_ON_CONNECTION)).verify_tls is True


# ==== Every stored configuration on its own settings runs as before ========================


def test_a_stored_config_with_no_auth_mode_and_no_base_url_or_key_runs_on_localhost_as_before(gmod, monkeypatch):
    served = _serve(monkeypatch, gmod)
    glb = _begin(gmod, {})
    assert served.fetches == []
    assert (glb.base_url, glb.api_key, glb.webhook_auth) == ('http://localhost:5678', '', None)
    assert glb.http is _Session.built[0]
    glb.endGlobal()


@pytest.mark.parametrize(
    'stored, base_url, api_key',
    [
        ({'baseUrl': f'https://{_REMOTE_HOST}/', 'apiKey': _OWN_KEY}, f'https://{_REMOTE_HOST}', _OWN_KEY),
        ({'authMode': 'settings', 'baseUrl': 'http://n8n:5678'}, 'http://n8n:5678', ''),
        ({'apiKey': _OWN_KEY}, 'http://localhost:5678', _OWN_KEY),
    ],
)
def test_a_node_on_its_own_settings_asks_for_no_connection(gmod, monkeypatch, stored, base_url, api_key):
    served = _serve(monkeypatch, gmod)
    glb = _begin(gmod, stored)
    assert served.fetches == []
    assert (glb.base_url, glb.api_key) == (base_url, api_key)
    glb.endGlobal()


def test_a_node_on_its_own_settings_sends_its_own_webhook_token(gmod, monkeypatch):
    served = _serve(monkeypatch, gmod)
    glb = _begin(
        gmod, {'baseUrl': f'https://{_REMOTE_HOST}', 'webhookAuth': 'bearer', 'bearer': {'webhookToken': _OWN_SECRET}}
    )
    assert served.fetches == []
    assert glb.webhook_auth == {'type': 'bearer', 'value': _OWN_SECRET}
    glb.endGlobal()


@pytest.mark.parametrize(
    'stored, words',
    [
        ({'webhookAuth': 'bearer'}, '"bearer.webhookToken" is required'),
        ({'webhookAuth': 'jwt', 'jwt': {'webhookToken': ''}}, '"jwt.webhookToken" is required'),
        (
            {'webhookAuth': 'header', 'header': {'webhookHeaderName': 'X-Auth'}},
            '"header.webhookHeaderValue" is required',
        ),
        ({'webhookAuth': 'basic', 'basic': {'webhookPassword': _OWN_SECRET}}, '"basic.webhookUser" is required'),
    ],
)
def test_a_missing_own_webhook_credential_is_refused_in_the_schemas_words_as_before(gmod, monkeypatch, stored, words):
    """The schema no longer requires it (a node on a connection holds none); the start refuses it as the schema did."""
    served = _serve(monkeypatch, gmod)
    with pytest.raises(ConfigError) as caught:
        _begin(gmod, stored)
    assert str(caught.value) == words
    assert served.fetches == [] and _Session.built == []


# ==== Refusals ==========================================================================


def test_a_refused_fetch_reaches_the_person_in_the_servers_words_and_builds_no_client(gmod, monkeypatch):
    served = _serve(monkeypatch, gmod)
    served.refuse('n8n', 'unavailable', 'this node has no connection chosen')
    message = _refusal(gmod, dict(_ON_CONNECTION))
    assert 'this node has no connection chosen' in message
    assert 'Settings > Agent Connections' in message
    assert _Session.built == []


def test_no_connection_of_the_type_is_refused_in_the_servers_words(gmod, monkeypatch):
    _serve(monkeypatch, gmod, grants={})
    message = _refusal(gmod, dict(_ON_CONNECTION))
    assert 'the node has no connection of this type in this run' in message
    assert _Session.built == []


def test_an_api_key_of_the_nodes_own_beside_the_connection_is_refused(gmod, monkeypatch):
    served = _serve(monkeypatch, gmod)
    message = _refusal(gmod, {**_ON_CONNECTION, 'apiKey': _OWN_KEY})
    assert 'apiKey must be empty' in message
    # Refused before the connection was asked for or anything was sent
    assert served.fetches == [] and _Session.built == []


@pytest.mark.parametrize(
    'kind, own',
    [
        ('bearer', {'webhookToken': _OWN_SECRET}),
        ('jwt', {'webhookToken': _OWN_SECRET}),
        ('header', {'webhookHeaderValue': _OWN_SECRET}),
        ('basic', {'webhookUser': 'own-user'}),
        ('basic', {'webhookPassword': _OWN_SECRET}),
    ],
)
def test_a_webhook_credential_of_the_nodes_own_beside_the_connection_is_refused(gmod, monkeypatch, kind, own):
    stored, credential, _expected = _WEBHOOK_KINDS[kind]
    served = _serve(monkeypatch, gmod, {'n8n': {**CONNECTION, **credential}})
    message = _refusal(gmod, {**_ON_CONNECTION, **stored, kind: {**stored.get(kind, {}), **own}})
    (name,) = own
    assert f'{name} must be empty' in message and 'own-user' not in message
    assert served.fetches == [] and _Session.built == []


def test_a_connection_with_no_url_is_refused(gmod, monkeypatch):
    _serve(monkeypatch, gmod, {'n8n': {'url': '  ', 'apikey': _API_KEY}})
    assert "connection's URL is empty" in _refusal(gmod, dict(_ON_CONNECTION))
    assert _Session.built == []


@pytest.mark.parametrize('kind', ['bearer', 'header', 'basic'])
def test_a_connection_missing_the_webhook_credential_the_mode_sends_is_refused(gmod, monkeypatch, kind):
    stored, _credential, _expected = _WEBHOOK_KINDS[kind]
    _serve(monkeypatch, gmod)
    message = _refusal(gmod, {**_ON_CONNECTION, **stored})
    assert "the n8n connection's" in message
    assert _Session.built == []


# ==== A login written into the URL ====================================================

#: A user name and password written into a URL: requests sends them as Basic auth, and no message may print them
_URL_USER, _URL_PASSWORD = 'url-user-not-for-the-message', 'url-password-not-for-the-message'
_LOGIN_URL = f'https://{_URL_USER}:{_URL_PASSWORD}@{_REMOTE_HOST}'


class _NotFound(_Response):
    """n8n's answer to a webhook that does not exist."""

    status_code = 404
    ok = False
    reason = 'Not Found'


@pytest.mark.parametrize(
    'stored, grants',
    [
        (dict(_ON_CONNECTION), {'n8n': {'url': f'{_LOGIN_URL}/', 'apikey': _API_KEY}}),
        ({'baseUrl': f'{_LOGIN_URL}/'}, None),
    ],
    ids=['connection', 'own settings'],
)
def test_a_url_with_a_login_before_its_host_starts_and_no_message_or_link_quotes_the_login(
    gmod, monkeypatch, stored, grants
):
    """The URL is accepted as given; the unreachable and 404 messages and an execution's link leave the login out."""
    _serve(monkeypatch, gmod, grants)
    glb = _begin(gmod, stored)
    assert glb.base_url == _LOGIN_URL
    client = gmod.n8n_client

    unreachable = client._unreachable_message(glb.base_url, ConnectionError())
    assert f'https://{_REMOTE_HOST}' in unreachable

    monkeypatch.setattr(glb.http, 'request', lambda method, url, **kwargs: _NotFound())
    with pytest.raises(ValueError) as caught:
        client.trigger_webhook(glb.http, glb.base_url, 'flow')
    not_found = str(caught.value)
    assert f'https://{_REMOTE_HOST}/webhook/flow' in not_found

    link = client.clean_execution({'id': '7', 'workflowId': 'w1'}, base_url=glb.base_url)['url']
    assert link == f'https://{_REMOTE_HOST}/workflow/w1/executions/7'

    for shown in (unreachable, not_found, link):
        assert _URL_USER not in shown and _URL_PASSWORD not in shown, shown
    glb.endGlobal()


def test_a_request_error_naming_a_url_with_a_login_never_shows_the_login(gmod):
    """Failing first: requests' InvalidSchema quotes the whole URL, and the tool result carried its text."""
    client = gmod.n8n_client
    bad = f'htps://{_URL_USER}:{_URL_PASSWORD}@{_REMOTE_HOST}'

    class _Refuses:
        def request(self, method, url, **kwargs):
            raise client.requests.exceptions.InvalidSchema(f"No connection adapters were found for '{url}'")

    calls = (
        lambda: client.call(_Refuses(), bad, 'key', 'POST', '/workflows/1/activate'),
        lambda: client.trigger_webhook(_Refuses(), bad, 'flow'),
    )
    for attempt in calls:
        with pytest.raises(ValueError) as caught:
            attempt()
        shown = str(caught.value)
        assert _URL_PASSWORD not in shown and _URL_USER not in shown, shown
        assert 'InvalidSchema' in shown


def test_the_preflights_error_chains_no_request_error(gmod):
    """Failing first: it chained the requests error, whose text quotes the whole URL; the two request errors do not."""
    client = gmod.n8n_client
    bad = f'htps://{_URL_USER}:{_URL_PASSWORD}@{_REMOTE_HOST}'

    class _Refuses:
        def get(self, url, **kwargs):
            raise client.requests.exceptions.InvalidSchema(f"No connection adapters were found for '{url}'")

    with pytest.raises(ValueError) as caught:
        client.preflight(_Refuses(), bad)
    assert caught.value.__cause__ is None and caught.value.__suppress_context__
    assert _URL_PASSWORD not in str(caught.value), str(caught.value)
