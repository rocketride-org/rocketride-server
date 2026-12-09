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

"""tool_n8n sends its API key or webhook credential over plain http:// only to an n8n on this machine.

beginGlobal refuses, in words, a base URL that is http:// to another machine while any credential is set, before
the caller's HTTP session is opened. Engine-free at the top level: the node is imported inside the tests, and its
session is a stand-in that records what would be sent; nothing reaches a network.
"""

from __future__ import annotations

import importlib
from types import SimpleNamespace

import pytest

_REMOTE_HOST = 'n8n.example.com'

_API_KEY = 'n8n-api-key-not-for-the-message'
_TOKEN = 'n8n-webhook-token-not-for-the-message'
_PASSWORD = 'n8n-webhook-password-not-for-the-message'
_HEADER_VALUE = 'n8n-header-value-not-for-the-message'

# Each credential the node sends to its base URL, as the stored config holds it: (stored fields, the secret value)
_CREDENTIALS = {
    'api key': ({'apiKey': _API_KEY}, _API_KEY),
    'bearer token': ({'webhookAuth': 'bearer', 'bearer': {'webhookToken': _TOKEN}}, _TOKEN),
    'jwt token': ({'webhookAuth': 'jwt', 'jwt': {'webhookToken': _TOKEN}}, _TOKEN),
    'basic password': (
        {'webhookAuth': 'basic', 'basic': {'webhookUser': 'user', 'webhookPassword': _PASSWORD}},
        _PASSWORD,
    ),
    'header value': (
        {'webhookAuth': 'header', 'header': {'webhookHeaderName': 'X-Auth', 'webhookHeaderValue': _HEADER_VALUE}},
        _HEADER_VALUE,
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
    """A ``requests.Session`` stand-in that counts how many are built and records each call's URL and headers."""

    built: list = []

    def __init__(self):
        self.calls = []
        _Session.built.append(self)

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs.get('headers') or {}, kwargs.get('auth')))
        return _Response()

    def mount(self, prefix, adapter):
        pass

    def close(self):
        pass


@pytest.fixture
def gmod(monkeypatch):
    """The node's IGlobal module, its HTTP sessions built as stand-ins."""
    module = importlib.import_module('nodes.tool_n8n.IGlobal')
    _Session.built = []
    monkeypatch.setattr(module.n8n_client, 'no_cookie_session', _Session)
    return module


def _begin(gmod, stored):
    """Start the node's IGlobal on a stored config; ``self.config`` resolves it through the engine's schema."""
    glb = gmod.IGlobal()
    glb.glb = SimpleNamespace(logicalType='tool_n8n', connConfig=stored)
    glb.beginGlobal()
    return glb


@pytest.mark.parametrize('credential', sorted(_CREDENTIALS))
@pytest.mark.parametrize('base_url', [f'http://{_REMOTE_HOST}:5678', 'http://0.0.0.0:5678'])
def test_a_credential_over_http_to_another_machine_is_refused(gmod, credential, base_url):
    """Each credential the node sends is refused over http:// to another machine, before a session is opened."""
    fields, secret = _CREDENTIALS[credential]

    with pytest.raises(ValueError) as caught:
        _begin(gmod, {'baseUrl': base_url, **fields})

    message = str(caught.value)
    assert 'clear text' in message
    assert 'base URL' in message
    assert secret not in message
    assert _REMOTE_HOST not in message
    assert '0.0.0.0' not in message
    # Refused before anything could be sent: no session was opened
    assert _Session.built == []


@pytest.mark.parametrize('credential', sorted(_CREDENTIALS))
@pytest.mark.parametrize('base_url', ['http://localhost:5678', 'http://127.0.0.1:5678', 'http://[::1]:5678'])
def test_a_credential_over_http_to_this_machine_is_sent(gmod, credential, base_url):
    """An n8n on this machine (how the node runs in development) still gets the credential over http://."""
    fields, secret = _CREDENTIALS[credential]

    glb = _begin(gmod, {'baseUrl': base_url, **fields})

    assert glb.base_url == base_url
    assert glb.http is _Session.built[0]
    if credential == 'api key':
        answer = gmod.n8n_client.call(glb.http, glb.base_url, glb.api_key, 'GET', '/workflows')
        assert answer == {'data': []}
        _method, url, headers, _auth = glb.http.calls[-1]
        assert url == f'{base_url}/api/v1/workflows'
        assert headers['X-N8N-API-KEY'] == secret
    else:
        assert secret in glb.webhook_auth.values()


def test_no_credential_over_http_to_another_machine_is_allowed(gmod):
    """With no key and no webhook credential there is nothing to refuse."""
    glb = _begin(gmod, {'baseUrl': f'http://{_REMOTE_HOST}:5678'})

    assert glb.base_url == f'http://{_REMOTE_HOST}:5678'
    assert glb.api_key == ''
    assert glb.webhook_auth is None
    assert glb.http is _Session.built[0]


@pytest.mark.parametrize('credential', sorted(_CREDENTIALS))
def test_a_credential_over_https_to_another_machine_is_sent(gmod, credential):
    """https:// to another machine is allowed with every credential."""
    fields, secret = _CREDENTIALS[credential]
    base_url = f'https://{_REMOTE_HOST}'

    glb = _begin(gmod, {'baseUrl': base_url, **fields})

    assert glb.base_url == base_url
    assert glb.http is _Session.built[0]
    if credential == 'api key':
        assert glb.api_key == secret
    else:
        assert secret in glb.webhook_auth.values()
