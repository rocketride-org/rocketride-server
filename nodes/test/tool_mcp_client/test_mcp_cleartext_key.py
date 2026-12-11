# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The MCP Client's own credential (bearer token, credential header, Butterbase API key) goes over http:// only locally.

On the node's own settings, a Streamable HTTP endpoint or a legacy SSE endpoint on http:// to another machine is
refused when the control starts, before the HTTP client holding the credential is built, whenever the request would
carry one: the bearer token, or a configured header whose name says it holds a credential (Authorization,
Proxy-Authorization, Cookie, or a name whose whole words say so: X-API-Key, X-Auth-Token, never Idempotency-Key or
X-Author). An MCP server on this machine,
https://, and a node that sends no credential start as before. The connection mode (already https:// only) and the
stdio transport (nothing over a network) are not judged here.

Engine-free at the top level, as the node's other tests: the startup runs on the stand-in HTTP client of
test_one_http_client_per_caller, so nothing leaves the process.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from test_mcp_connection import _authorization, _server, _started
from test_one_http_client_per_caller import _Client

#: The node's own bearer token, which no refusal may quote
TOKEN = 'own-token-9'

#: The remote host no refusal may name
REMOTE_HOST = 'mcp.example.com'

#: The Butterbase preset's node, as the engine names its provider
BUTTERBASE = SimpleNamespace(provider='tool_butterbase')


def _no_connection():
    """A server that must not be asked for a connection: every case here is on the node's own settings."""
    return _server(refusal=AssertionError('no connection may be asked for'))


def _refused(monkeypatch, config: dict, field: str, secret: str) -> str:
    """Start on ``config``, which must be refused in words before any HTTP client is built; returns the sentence."""
    with pytest.raises(ValueError) as refused:
        _started(monkeypatch, config, _no_connection())
    message = str(refused.value)
    assert 'clear text' in message and f'its {field} is http://' in message
    assert secret not in message and REMOTE_HOST not in message
    assert _Client.built == []
    return message


# ==== (a) http:// to another machine with an Authorization value is refused ==============


def test_a_bearer_token_on_an_http_endpoint_on_another_machine_is_refused(monkeypatch):
    config = {'transport': 'streamable-http', 'endpoint': f'http://{REMOTE_HOST}/mcp', 'bearer': TOKEN}
    message = _refused(monkeypatch, config, 'endpoint', TOKEN)
    assert message.startswith('The MCP Client node would send its bearer token')


def test_a_bearer_token_on_an_http_sse_endpoint_on_another_machine_is_refused(monkeypatch):
    config = {'transport': 'sse', 'sse_endpoint': f'http://{REMOTE_HOST}:8000/sse', 'bearer': TOKEN}
    _refused(monkeypatch, config, 'SSE endpoint', TOKEN)


@pytest.mark.parametrize(
    'name',
    [
        'Authorization',
        'authorization',
        'Proxy-Authorization',
        'Cookie',
        'X-API-Key',
        'x-auth-token',
        'X-Client-Secret',
        'X-Password',
        'Api-Key',
    ],
)
def test_a_credential_header_on_an_http_endpoint_on_another_machine_is_refused(monkeypatch, name):
    """A configured header carries a credential when its name says so (ai.common.utils.is_credential_header)."""
    config = {
        'transport': 'streamable-http',
        'endpoint': f'http://{REMOTE_HOST}/mcp',
        'headers': {name: f'Bearer {TOKEN}', 'X-Trace': '1'},
    }
    message = _refused(monkeypatch, config, 'endpoint', TOKEN)
    assert f'its {name} header' in message


def test_a_butterbase_key_on_an_http_endpoint_on_another_machine_is_refused(monkeypatch):
    config = {
        'transport': 'streamable-http',
        'endpoint': f'http://{REMOTE_HOST}/mcp',
        'bearer': TOKEN,
        'node': BUTTERBASE,
    }
    message = _refused(monkeypatch, config, 'endpoint', TOKEN)
    assert message.startswith('The Butterbase MCP Client node would send its API key')


# ==== (b) an MCP server on this machine gets the Authorization value over http:// ========


@pytest.mark.parametrize(
    'endpoint', ['http://localhost:8000/mcp', 'http://127.0.0.1:8000/mcp', 'http://[::1]:8000/mcp']
)
def test_a_bearer_token_on_an_http_endpoint_on_this_machine_starts(monkeypatch, endpoint):
    config = {'transport': 'streamable-http', 'endpoint': endpoint, 'bearer': TOKEN}
    glb, http = _started(monkeypatch, config, _no_connection())
    assert http is not None and _authorization(glb) == f'Bearer {TOKEN}'
    glb.endGlobal()


def test_an_authorization_header_on_an_http_endpoint_on_this_machine_starts(monkeypatch):
    config = {
        'transport': 'streamable-http',
        'endpoint': 'http://127.0.0.1:8000/mcp',
        'headers': {'Authorization': f'Bearer {TOKEN}'},
    }
    glb, http = _started(monkeypatch, config, _no_connection())
    assert http is not None and _authorization(glb) == f'Bearer {TOKEN}'
    glb.endGlobal()


# ==== (c) with no Authorization value, http:// to another machine is not refused ==========


@pytest.mark.parametrize(
    'headers',
    [
        None,
        {},
        {'X-Trace': '1'},
        {'X-Tenant': 'acme', 'Accept': 'application/json'},
        {'X-API-Key': '  '},
        # key and auth inside a word of the name are not a credential's name
        {'Idempotency-Key': 'req-1', 'X-Author': 'ada'},
    ],
)
def test_an_http_endpoint_on_another_machine_with_no_token_starts(monkeypatch, headers):
    """No credential header with a value (a header whose name holds none of the words, or an empty one): no refusal."""
    config = {'transport': 'streamable-http', 'endpoint': f'http://{REMOTE_HOST}/mcp', 'headers': headers}
    glb, http = _started(monkeypatch, config, _no_connection())
    assert http is not None and _authorization(glb) == ''
    glb.endGlobal()


# ==== (d) https:// to another machine gets the Authorization value ======================


@pytest.mark.parametrize('node', [None, BUTTERBASE])
def test_a_token_on_an_https_endpoint_on_another_machine_starts(monkeypatch, node):
    config = {'transport': 'streamable-http', 'endpoint': f'https://{REMOTE_HOST}/mcp', 'bearer': TOKEN}
    if node is not None:
        config['node'] = node
    glb, http = _started(monkeypatch, config, _no_connection())
    assert http is not None and _authorization(glb) == f'Bearer {TOKEN}'
    glb.endGlobal()
