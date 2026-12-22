# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The Butterbase MCP Client on its Butterbase connection: the node always runs on the key the server holds.

The preset declares no API key of its own. It fetches its ``butterbase`` connection when the control starts and sends
the connection's key itself, only to the connection's server. The preset has no code path for a key of its own.
Engine-free at the top level, as the node's other tests: the node is imported inside the
tests, and the startup runs on the stand-in HTTP client of test_one_http_client_per_caller.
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
    glb.config = _Config(
        sessionKeepMinutes=0,
        transport='streamable-http',
        endpoint='https://api.butterbase.ai/mcp',
        node=PRESET,
        **config,
    )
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
    assert services['properties'] == [
        'type',
        'butterbase.transport',
        'butterbase.endpoint',
        'butterbase.serverName',
        'butterbase.sessionKeepMinutes',
    ]


# ==== The connection ======================================================================


def test_butterbase_runs_on_its_connections_key_at_the_production_server(monkeypatch):
    server = _server()
    glb = _started(monkeypatch, {}, server)
    assert server.asked == ['butterbase']
    assert _authorization(glb) == f'Bearer {CONNECTION["apikey"]}'
    assert glb.connection.origin.url == 'https://api.butterbase.ai'


@pytest.mark.parametrize('stored', ['bb_sk_own', '  bb_sk_own  '])
def test_the_preset_has_no_code_path_for_a_key_of_its_own(monkeypatch, stored):
    """Red on the code that sent the node's own key and asked for no connection."""
    server = _server()
    glb = _started(monkeypatch, {'bearer': stored}, server)
    assert server.asked == ['butterbase']
    assert _authorization(glb) == f'Bearer {CONNECTION["apikey"]}'
    assert glb.connection is not None
