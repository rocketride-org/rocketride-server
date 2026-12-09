# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Oura on an Oura connection: a node with no access token of its own runs on the token the server holds.

A node whose token is absent, or empty once resolved, asks the server for its ``oura`` connection when the control
starts, keeps the connection's token on the IGlobal instance, and sends it only to the Oura API. Every stored
configuration with a token of its own asks for no connection and runs exactly as before. Nothing reaches a network:
requests are built, never sent.
"""

from __future__ import annotations

import json
import types
from pathlib import Path

import pytest

from .test_tool_oura import _begin, glb_mod

SERVICES = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'tool_oura' / 'services.json'

#: The connection the server hands the node in these tests
CONNECTION = {'token': 'oura-connection-token-placeholder'}


def _services() -> dict:
    """The node's services.json: JSON with ``//`` comment lines."""
    lines = [line for line in SERVICES.read_text(encoding='utf-8').splitlines() if not line.strip().startswith('//')]
    return json.loads('\n'.join(lines))


def _server(monkeypatch, fields=None, *, refusal=None):
    """The node's server: hands ``fields`` as its connection (or raises ``refusal``); returns the types it was asked."""
    asked: list = []

    def credentials(type, scopes=()):  # noqa: A002 - rocketlib's own name
        asked.append(type)
        if refusal is not None:
            raise refusal
        return types.SimpleNamespace(type=type, fields=dict(fields if fields is not None else CONNECTION))

    monkeypatch.setattr(glb_mod.IGlobal, 'server', types.SimpleNamespace(credentials=credentials), raising=False)
    return asked


# ==== The service file ================================================================


def test_the_service_declares_an_oura_connection_for_a_node_with_no_token_only():
    services = _services()
    block = services['credentials']
    assert block['type'] == 'oura' and block['label'] and block['description']
    assert block['when'] == {'token': [None]}
    assert block['properties'] == ['oura_connection.token']
    definitions = services['propertyDefinitions']
    assert definitions['oura_connection.token']['secret'] is True
    assert definitions['oura_connection.token']['required'] is True
    # The node keeps its own token, secret, with its environment name; optional now, so it can be left empty
    own = definitions['oura.token']
    assert own['secret'] is True and own['env'] == 'ROCKETRIDE_OURA_TOKEN'
    assert own.get('optional') is True and 'required' not in own
    assert services['properties'] == ['type', 'oura.token']


# ==== Every stored configuration with a token runs as before ==============================


def test_a_node_with_its_own_token_asks_for_no_connection_and_starts_as_before(monkeypatch):
    asked = _server(monkeypatch, refusal=AssertionError('no connection may be asked for'))
    glb = _begin({'token': 'cfg-token'})
    assert asked == []
    assert glb.token == 'cfg-token'
    assert glb.client.headers['Authorization'] == 'Bearer cfg-token'
    glb.endGlobal()


# ==== The connection mode ===============================================================


@pytest.mark.parametrize('stored', [{}, {'token': ''}, {'token': '   '}])
def test_a_node_with_no_token_asks_once_and_holds_the_connection_on_the_instance(monkeypatch, stored):
    asked = _server(monkeypatch)
    glb = _begin(stored)
    assert asked == ['oura']
    assert glb.__dict__['token'] == CONNECTION['token']
    # The class holds nothing of it, and the control's end lets it go
    assert glb_mod.IGlobal.token == '' and glb_mod.IGlobal.client is None
    glb.endGlobal()
    assert glb.token == '' and glb.client is None


def test_a_request_goes_to_the_oura_api_carrying_the_connections_token(monkeypatch):
    _server(monkeypatch)
    glb = _begin({})
    request = glb.client.build_request('GET', 'usercollection/personal_info')
    assert str(request.url) == 'https://api.ouraring.com/v2/usercollection/personal_info'
    assert request.headers['Authorization'] == f'Bearer {CONNECTION["token"]}'
    glb.endGlobal()


def test_no_connection_is_refused_naming_the_remedy(monkeypatch):
    _server(monkeypatch, refusal=RuntimeError('this node has no connection chosen'))
    with pytest.raises(Exception) as refused:
        _begin({})
    message = str(refused.value)
    assert 'no connection chosen' in message and 'Settings > Agent Connections' in message


def test_a_connection_with_an_empty_token_is_refused(monkeypatch):
    _server(monkeypatch, {'token': '  '})
    with pytest.raises(Exception, match="connection's access token is empty"):
        _begin({})
