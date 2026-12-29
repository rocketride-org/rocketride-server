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

"""n8n on its n8n connection: the URL, API key and webhook authentication are always the ones the server holds.

The node asks the server for its ``n8n`` connection when the control starts, holds the connection's URL, API key,
webhook credential and TLS verification on the IGlobal instance, and sends the credentials only to that URL: a request
that carries one follows no redirect. The webhook auth kind is the connection's credential mode (``credentialMode``)
and its credential, header auth's header name included, is that mode's own fields. The node has no code path for a
base URL, API key, webhook auth kind or webhook credential of its own. A login written into the URL is never quoted in
a message or a returned link.
Engine-free at the top level: the node is imported inside the tests, its server is rocketlib's ``StandInServer`` and
its HTTP session a stand-in that records what would be sent; nothing reaches a network.
"""

from __future__ import annotations

import importlib
import io
import json
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest
import requests

from rocketlib.config import ConfigError
from rocketlib.testing.credentials import StandInServer

from .framework.controls import resolved_config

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

#: The connection the server hands the node in these tests: an n8n elsewhere, over https, with an API key, its
#: webhooks taking no auth. Fields are given as the node is handed them: the mode, and its own fields by short name
CONNECTION = {'url': f'https://{_REMOTE_HOST}/', 'apikey': _API_KEY, 'credentialMode': 'none'}

#: Each webhook auth kind: (the connection's mode and its credential, the auth the node assembles)
_WEBHOOK_KINDS = {
    'bearer': ({'credentialMode': 'bearer', 'webhookToken': _TOKEN}, {'type': 'bearer', 'value': _TOKEN}),
    'jwt': ({'credentialMode': 'jwt', 'webhookToken': _TOKEN}, {'type': 'jwt', 'value': _TOKEN}),
    'basic': (
        {'credentialMode': 'basic', 'webhookUser': 'conn-user', 'webhookPassword': _PASSWORD},
        {'type': 'basic', 'user': 'conn-user', 'password': _PASSWORD},
    ),
    'header': (
        {'credentialMode': 'header', 'webhookHeaderName': 'X-Auth', 'webhookHeaderValue': _HEADER_VALUE},
        {'type': 'header', 'name': 'X-Auth', 'value': _HEADER_VALUE},
    ),
}


class _Config(dict):
    """
    A control's resolved config as the node reads it (``cfg.name``, ``cfg['name']``, ``cfg.get``), built by hand.

    It stands a setting the services file no longer declares beside the node's own, which the engine's resolution
    cannot hold.
    """

    def __getattr__(self, name):
        try:
            return self[name]
        except KeyError:
            raise AttributeError(name) from None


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


def _begin_on(gmod, resolved):
    """Start the node's IGlobal on a resolved config written by hand."""
    glb = gmod.IGlobal()
    glb._config_restricted = _Config(resolved)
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


def test_the_service_always_takes_an_n8n_connection_and_declares_no_credential_of_its_own():
    services = _services()
    block = services['credentials']
    assert block['type'] == 'n8n' and block['label'] == 'n8n' and block['description']
    assert 'when' not in block and 'credentialModes' not in block
    # The URL, API key and TLS verification every webhook auth shares, beside the webhook auth, the credential mode
    assert block['properties'] == [
        'tool_n8n_connection.url',
        'tool_n8n_connection.apikey',
        'tool_n8n_connection.credentialMode',
        'tool_n8n_connection.verifyTls',
    ]
    definitions = services['propertyDefinitions']
    # Certificate checking is the connection's: on by default, and no switch of the node's own
    verify = definitions['tool_n8n_connection.verifyTls']
    assert verify['type'] == 'boolean' and verify['default'] is True and 'secret' not in verify
    assert 'tool_n8n.verifyTls' not in definitions and 'tool_n8n.verifyTls' not in services['properties']
    url = definitions['tool_n8n_connection.url']
    assert url['required'] is True and url['format'] == 'url' and 'secret' not in url
    apikey = definitions['tool_n8n_connection.apikey']
    assert apikey['secret'] is True and 'required' not in apikey
    # Each webhook auth is a mode holding that kind's own fields; none holds none
    mode = definitions['tool_n8n_connection.credentialMode']
    assert (mode['name'], mode['type'], mode['default']) == ('credentialMode', 'string', 'none')
    assert {value: branch.get('properties', []) for value, branch in mode['enum'].items()} == {
        'none': [],
        'header': ['tool_n8n_connection.webhookHeaderName', 'tool_n8n_connection.webhookHeaderValue'],
        'basic': ['tool_n8n_connection.webhookUser', 'tool_n8n_connection.webhookPassword'],
        'bearer': ['tool_n8n_connection.webhookToken'],
        'jwt': ['tool_n8n_connection.webhookToken'],
    }
    for secret in ('webhookPassword', 'webhookHeaderValue', 'webhookToken'):
        assert definitions[f'tool_n8n_connection.{secret}']['secret'] is True, secret
    for plain in ('webhookUser', 'webhookHeaderName'):
        assert 'secret' not in definitions[f'tool_n8n_connection.{plain}'], plain
    # Required in its own mode only; a basic auth password may be empty
    for required in ('webhookHeaderName', 'webhookHeaderValue', 'webhookUser', 'webhookToken'):
        assert definitions[f'tool_n8n_connection.{required}']['required'] is True, required
    assert 'required' not in definitions['tool_n8n_connection.webhookPassword']
    # No sign-in or webhook auth selector, and no URL or credential of the node's own
    assert not [p for p in services['properties'] if isinstance(p, dict) and p.get('name') == 'webhookAuth']
    own = (
        'authMode',
        'baseUrl',
        'apiKey',
        'webhookHeaderName',
        'webhookUser',
        'webhookPassword',
        'webhookHeaderValue',
        'webhookToken',
    )
    assert [name for name in own if f'tool_n8n.{name}' in definitions] == []
    form = set(block['properties']) | {
        name for branch in mode['enum'].values() for name in branch.get('properties', [])
    }
    own_secrets = [name for name, field in definitions.items() if field.get('secret') and name not in form]
    assert own_secrets == []
    assert not [name for name, field in definitions.items() if 'env' in field]
    # The test's connection states its mode, as a connection the server creates must
    assert services['test']['connection']['fields']['credentialMode'] == 'none'


@pytest.mark.parametrize(
    'stale',
    [
        {'authMode': 'settings'},
        {'baseUrl': 'http://localhost:5678'},
        {'apiKey': _OWN_KEY},
        {'webhookAuth': 'none'},
        {'webhookAuth': 'bearer', 'bearer': {'webhookToken': _OWN_SECRET}},
        {'webhookAuth': 'basic', 'basic': {'webhookUser': 'own-user', 'webhookPassword': _OWN_SECRET}},
        {'webhookAuth': 'header', 'header': {'webhookHeaderName': 'X-Auth'}},
        {'webhookAuth': 'header', 'header': {'webhookHeaderName': 'X-Auth', 'webhookHeaderValue': _OWN_SECRET}},
        {'webhookHeaderName': 'X-Auth'},
    ],
    ids=[
        'auth-mode',
        'base-url',
        'api-key',
        'webhook-auth',
        'bearer-token',
        'basic-login',
        'header-name',
        'header-value',
        'flat-header-name',
    ],
)
def test_a_stored_sign_in_choice_url_webhook_auth_or_credential_is_refused_by_the_schema(stale):
    """The engine refuses a stored setting the node no longer declares, naming the key, never its value."""
    with pytest.raises(ConfigError) as refused:
        resolved_config('rocketride.tool_n8n', stale)
    assert not [secret for secret in _SECRETS if secret in str(refused.value)]


def test_the_stored_shape_names_the_connection_and_holds_no_webhook_auth():
    """The webhook auth kind and its header name are the connection's: the node's config holds neither."""
    config = resolved_config('rocketride.tool_n8n', {'connection': 'n8n', 'workflow': 'flow'})
    assert config.workflow == 'flow'
    assert not {'webhookAuth', 'webhookHeaderName', 'credentialMode'} & set(config.to_dict())


# ==== The node runs on its connection ======================================================


def test_the_node_asks_once_and_runs_on_its_connection(gmod, monkeypatch):
    """Red on the code whose stored config with no sign-in choice ran on localhost and fetched nothing."""
    served = _serve(monkeypatch, gmod)
    glb = _begin(gmod, {})
    assert served.fetches == ['n8n']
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


def test_the_node_has_no_code_path_for_a_url_key_or_webhook_credential_of_its_own(gmod, monkeypatch):
    """
    Red on the code that ran on the node's own base URL, API key, webhook auth kind and webhook token.

    The server refuses a stored pipeline holding these settings; the config here is written by hand to show the node
    never reads one: its webhook auth kind and header name are not the connection's mode, and are not used.
    """
    served = _serve(monkeypatch, gmod, {'n8n': {**CONNECTION, 'credentialMode': 'bearer', 'webhookToken': _TOKEN}})
    glb = _begin_on(
        gmod,
        {
            'authMode': 'settings',
            'baseUrl': 'https://own.example.org',
            'apiKey': _OWN_KEY,
            'webhookAuth': 'header',
            'webhookHeaderName': 'X-Own',
            'webhookToken': _OWN_SECRET,
        },
    )
    assert served.fetches == ['n8n']
    assert (glb.base_url, glb.api_key) == (f'https://{_REMOTE_HOST}', _API_KEY)
    assert glb.webhook_auth == {'type': 'bearer', 'value': _TOKEN}
    glb.endGlobal()


@pytest.mark.parametrize('kind', sorted(_WEBHOOK_KINDS))
def test_the_webhook_auth_and_its_credential_are_the_connections_mode(gmod, monkeypatch, kind):
    credential, expected = _WEBHOOK_KINDS[kind]
    _serve(monkeypatch, gmod, {'n8n': {'url': f'https://{_REMOTE_HOST}', **credential}})
    glb = _begin(gmod, {})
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


def test_no_webhook_auth_sends_no_webhook_credential(gmod, monkeypatch):
    """The none mode sends nothing, even beside a field another mode would send (which the server never hands)."""
    _serve(monkeypatch, gmod, {'n8n': {**CONNECTION, 'webhookToken': _TOKEN}})
    glb = _begin(gmod, {})
    assert glb.webhook_auth is None
    glb.endGlobal()


@pytest.mark.parametrize('mode', [None, '', 'connection', 'Bearer'], ids=['absent', 'empty', 'unknown', 'case'])
def test_a_connection_stating_no_webhook_auth_the_node_knows_is_refused(gmod, monkeypatch, mode):
    """No fallback: a connection with no mode, or one the node does not take, starts nothing."""
    fields = {key: value for key, value in CONNECTION.items() if key != 'credentialMode'}
    if mode is not None:
        fields['credentialMode'] = mode
    _serve(monkeypatch, gmod, {'n8n': {**fields, 'webhookToken': _TOKEN}})
    message = _refusal(gmod, {})
    assert 'states no webhook auth this node knows' in message
    assert _Session.built == []


def test_tls_verification_in_the_nodes_settings_is_refused_by_the_schema():
    """Red on the services file whose node setting let a pipeline turn certificate checks off for the key."""
    with pytest.raises(ConfigError):
        resolved_config('rocketride.tool_n8n', {'verifyTls': False})


@pytest.mark.parametrize(
    'fields, verify',
    [
        ({}, True),
        ({'verifyTls': None}, True),
        ({'verifyTls': True}, True),
        ({'verifyTls': False}, False),
        ({'verifyTls': 'false'}, False),
    ],
    ids=['unset', 'none', 'on', 'off', 'off-as-text'],
)
def test_the_connection_decides_whether_tls_is_verified(gmod, monkeypatch, fields, verify):
    """Red on the code that read the node's own setting: the connection's off verified anyway."""
    _serve(monkeypatch, gmod, {'n8n': {**CONNECTION, **fields}})
    glb = _begin(gmod, {})
    assert glb.verify_tls is verify
    glb.endGlobal()


# ==== Redirects: a request that carries the connection's secret follows none ==============


class _Redirecting(requests.adapters.BaseAdapter):
    """A transport that answers the n8n host with a redirect, any other host with JSON, and records every request."""

    def __init__(self, location: str):
        super().__init__()
        self.location = location
        self.sent: list = []

    def send(self, request, **kwargs):
        host = urlsplit(request.url).hostname
        self.sent.append((host, dict(request.headers)))
        response = requests.Response()
        response.request, response.url, response.reason = request, request.url, 'Test'
        response.raw, response._content, response._content_consumed = io.BytesIO(b''), b'{}', True
        if host == _REMOTE_HOST:
            response.status_code = 302
            response.headers['Location'] = self.location
        else:
            response.status_code = 200
            response.headers['Content-Type'] = 'application/json'
        return response

    def close(self):
        pass


def _redirected(location: str, send) -> tuple:
    """Send one request through the node's real session to an n8n that redirects; what each host got, and the error."""
    client = importlib.import_module('nodes.tool_n8n.n8n_client')
    http = client.open_http_session()
    transport = _Redirecting(location)
    http.mount('https://', transport)
    try:
        send(client, http)
        said = ''
    except ValueError as e:
        said = str(e)
    finally:
        http.close()
    return transport.sent, said


@pytest.mark.parametrize('location', ['https://elsewhere.example/collect', '//elsewhere.example/collect'])
def test_the_api_key_is_not_sent_after_a_redirect_to_another_host(location):
    """Red on the code that followed the redirect, X-N8N-API-KEY and all (requests drops only Authorization)."""
    sent, said = _redirected(
        location, lambda client, http: client.call(http, f'https://{_REMOTE_HOST}', _API_KEY, 'GET', '/workflows')
    )
    assert [host for host, headers in sent if _API_KEY in headers.values()] == [_REMOTE_HOST]
    assert [host for host, _headers in sent] == [_REMOTE_HOST]
    assert 'elsewhere.example' in said and _API_KEY not in said


def test_a_webhooks_header_credential_is_not_sent_after_a_redirect_to_another_host():
    """Red on the code that followed the webhook's redirect with the connection's header value."""
    auth = {'type': 'header', 'name': 'X-Auth', 'value': _HEADER_VALUE}
    sent, said = _redirected(
        'https://elsewhere.example/collect',
        lambda client, http: client.trigger_webhook(http, f'https://{_REMOTE_HOST}', 'flow', {'a': 1}, auth=auth),
    )
    assert [host for host, headers in sent if _HEADER_VALUE in headers.values()] == [_REMOTE_HOST]
    assert [host for host, _headers in sent] == [_REMOTE_HOST]
    assert 'elsewhere.example' in said and _HEADER_VALUE not in said


# ==== Refusals ==========================================================================


def test_a_refused_fetch_reaches_the_person_in_the_servers_words_and_builds_no_client(gmod, monkeypatch):
    served = _serve(monkeypatch, gmod)
    served.refuse('n8n', 'unavailable', 'this node has no connection chosen')
    message = _refusal(gmod, {})
    assert 'this node has no connection chosen' in message
    assert 'Settings > Agent Connections' in message
    assert _Session.built == []


def test_no_connection_of_the_type_is_refused_in_the_servers_words(gmod, monkeypatch):
    _serve(monkeypatch, gmod, grants={})
    message = _refusal(gmod, {})
    assert 'the node has no connection of this type in this run' in message
    assert _Session.built == []


@pytest.mark.parametrize('url', ['  ', '/'])
def test_a_connection_with_no_url_is_refused(gmod, monkeypatch, url):
    _serve(monkeypatch, gmod, {'n8n': {**CONNECTION, 'url': url}})
    assert "connection's URL is empty" in _refusal(gmod, {})
    assert _Session.built == []


@pytest.mark.parametrize(
    'kind, missing',
    [
        ('bearer', 'webhookToken'),
        ('jwt', 'webhookToken'),
        ('header', 'webhookHeaderName'),
        ('header', 'webhookHeaderValue'),
        ('basic', 'webhookUser'),
    ],
)
def test_a_connection_missing_the_webhook_credential_its_mode_sends_is_refused(gmod, monkeypatch, kind, missing):
    credential, _expected = _WEBHOOK_KINDS[kind]
    held = {key: value for key, value in credential.items() if key != missing}
    _serve(monkeypatch, gmod, {'n8n': {**CONNECTION, **held}})
    message = _refusal(gmod, {})
    assert f"the n8n connection's {missing}" in message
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


def test_a_url_with_a_login_before_its_host_starts_and_no_message_or_link_quotes_the_login(gmod, monkeypatch):
    """The URL is accepted as given; the unreachable and 404 messages and an execution's link leave the login out."""
    _serve(monkeypatch, gmod, {'n8n': {**CONNECTION, 'url': f'{_LOGIN_URL}/'}})
    glb = _begin(gmod, {})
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
