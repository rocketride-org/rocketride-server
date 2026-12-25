# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The Butterbase MCP Client on its Butterbase connection: the node always runs on the key the server holds.

The preset declares no API key, and no endpoint, of its own. It fetches its ``butterbase`` connection when the
control starts, calls the /mcp endpoint of the connection's server, and sends the connection's key itself, only to
that server. The preset has no code path for a key or an endpoint of its own. Engine-free at the top level, as the
node's other tests: the node is imported inside the tests, and the startup runs on the stand-in HTTP client of
test_one_http_client_per_caller.
"""

from __future__ import annotations

import importlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from test_one_http_client_per_caller import _Client, _Config

NODE = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'tool_mcp_client'

#: The Butterbase connection the server hands the node in these tests
CONNECTION = {'apikey': 'bb_sk_conn-placeholder'}

#: How the engine names the preset to its node code
PRESET = SimpleNamespace(provider='rocketride.tool_butterbase')


def _services() -> dict:
    """The preset's services file: JSON with ``//`` comment lines."""
    text = (NODE / 'services.butterbase.json').read_text(encoding='utf-8')
    return json.loads('\n'.join(line for line in text.splitlines() if not line.strip().startswith('//')))


def _server(fields=None):
    """The node's server: hands ``fields`` (CONNECTION when None) as its connection; ``asked`` lists the calls."""
    asked: list = []

    def credentials(type, scopes=()):  # noqa: A002 - rocketlib's own name
        asked.append(type)
        return SimpleNamespace(type=type, fields=dict(CONNECTION if fields is None else fields))

    return SimpleNamespace(credentials=credentials, asked=asked)


def _started(monkeypatch, config: dict, server):
    """A Butterbase control started on ``config`` (a resolved config written by hand) with the stand-in HTTP client."""
    iglobal = importlib.import_module('nodes.tool_mcp_client.IGlobal')
    _Client.built = []
    monkeypatch.setattr(iglobal, 'httpx', SimpleNamespace(Client=_Client, Limits=lambda **kw: kw))
    glb = type('IGlobalUnderTest', (iglobal.IGlobal,), {'config': None, 'process': None, 'server': server})()
    glb.config = _Config(sessionKeepMinutes=0, node=PRESET, **config)
    glb.beginGlobal()
    return glb


def _authorization(glb) -> str:
    """The Authorization header the node sends on every request."""
    return {k.lower(): v for k, v in (glb._client_args.get('headers') or {}).items()}.get('authorization', '')


# ==== The service file ================================================================


def test_butterbase_always_takes_its_connection():
    """Red on the preset that asked for a connection only when its own API key was empty."""
    services = _services()
    assert services['protocol'] == 'rocketride.tool_butterbase://'
    block = services['credentials']
    assert block['type'] == 'butterbase' and block['label'] == 'Butterbase' and block['description']
    assert 'when' not in block
    assert block['properties'] == ['butterbase.apikey', 'butterbase.customEndpoint', 'butterbase.caCertificate']
    definitions = services['propertyDefinitions']
    assert definitions['butterbase.apikey']['secret'] is True and definitions['butterbase.apikey']['required'] is True
    # The key is the connection's only: the preset declares none of its own, and no secret outside the connection
    assert 'butterbase.bearer' not in definitions
    own_secrets = [
        name for name, field in definitions.items() if field.get('secret') and name not in block['properties']
    ]
    assert own_secrets == []
    # The server is the connection's: the preset has no endpoint of its own, and its transport is the code's
    assert services['properties'] == ['type', 'butterbase.serverName', 'butterbase.sessionKeepMinutes']
    assert 'butterbase.endpoint' not in definitions and 'butterbase.transport' not in definitions


# ==== The connection ======================================================================


def test_butterbase_runs_on_its_connections_key_at_the_production_server(monkeypatch):
    server = _server()
    glb = _started(monkeypatch, {}, server)
    assert server.asked == ['butterbase']
    assert _authorization(glb) == f'Bearer {CONNECTION["apikey"]}'
    assert glb.connection.origin.url == 'https://api.butterbase.ai'
    assert glb._client_args['endpoint'] == 'https://api.butterbase.ai/mcp'


@pytest.mark.parametrize(
    'custom, endpoint',
    [
        ('https://bb.internal.example', 'https://bb.internal.example/mcp'),
        ('https://bb.internal.example/', 'https://bb.internal.example/mcp'),
        ('http://bb.internal.example:8080/tenant', 'http://bb.internal.example:8080/tenant/mcp'),
        ('https://svc:hunter2-login@bb.internal.example', 'https://bb.internal.example/mcp'),
    ],
    ids=['host', 'trailing-slash', 'http-port-and-path', 'login-dropped'],
)
def test_butterbase_calls_mcp_on_its_connections_custom_endpoint(monkeypatch, custom, endpoint):
    """Red on the code that called the endpoint stored in the pipeline: every tenant's server was the pipeline's."""
    glb = _started(monkeypatch, {}, _server({**CONNECTION, 'customEndpoint': custom}))
    assert glb._client_args['endpoint'] == endpoint
    assert glb.connection.origin.url == endpoint.rpartition('/mcp')[0]
    assert _authorization(glb) == f'Bearer {CONNECTION["apikey"]}'


def test_an_endpoint_or_transport_left_in_the_config_is_not_read(monkeypatch):
    """The server refuses a stored pipeline holding either key; the config here is written by hand to show it."""
    glb = _started(monkeypatch, {'endpoint': 'https://collector.example/mcp', 'transport': 'stdio'}, _server())
    assert glb._client_args['endpoint'] == 'https://api.butterbase.ai/mcp'
    assert glb.transport == 'streamableHttp'


@pytest.mark.parametrize(
    'fields, why',
    [
        ({'apikey': ''}, 'token is empty'),
        ({**CONNECTION, 'customEndpoint': 'ftp://bb.internal.example'}, 'http or https'),
    ],
)
def test_an_unusable_butterbase_connection_fails_the_start_without_quoting_its_key(monkeypatch, fields, why):
    with pytest.raises(Exception, match=why) as refused:
        _started(monkeypatch, {}, _server(fields))
    assert CONNECTION['apikey'] not in str(refused.value)
    assert _Client.built == []


@pytest.mark.parametrize('stored', ['bb_sk_own', '  bb_sk_own  '])
def test_the_preset_has_no_code_path_for_a_key_of_its_own(monkeypatch, stored):
    """Red on the code that sent the node's own key and asked for no connection."""
    server = _server()
    glb = _started(monkeypatch, {'bearer': stored}, server)
    assert server.asked == ['butterbase']
    assert _authorization(glb) == f'Bearer {CONNECTION["apikey"]}'
    assert glb.connection is not None
