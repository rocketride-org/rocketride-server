# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Oura on its Oura connection: the node always runs on the access token the server holds.

The node asks the server for its ``oura`` connection when the control starts, keeps the connection's token on the
IGlobal instance, and sends it only to the Oura API. The node has no code path for a token of its own. Nothing reaches a network: requests are built, never sent.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from rocketlib.testing.credentials import StandInServer

from .test_tool_oura import _begin, glb_mod

SERVICES = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'tool_oura' / 'services.json'

#: The connection the server hands the node in these tests
CONNECTION = {'token': 'oura-connection-token-placeholder'}


def _services() -> dict:
    """The node's services.json: JSON with ``//`` comment lines."""
    lines = [line for line in SERVICES.read_text(encoding='utf-8').splitlines() if not line.strip().startswith('//')]
    return json.loads('\n'.join(lines))


def _served(monkeypatch, fields=None) -> StandInServer:
    """The node's server, serving ``fields`` (CONNECTION when None) as its ``oura`` connection; records each fetch."""
    served = StandInServer({'oura': CONNECTION if fields is None else fields})
    # server is a read-only property on the base: replaced on the class, which monkeypatch restores
    monkeypatch.setattr(glb_mod.IGlobal, 'server', served, raising=False)
    return served


class _Config(dict):
    """
    A control's resolved config as the node reads it (``config.token``), built by hand.

    It stands a setting the services file no longer declares, which the engine's resolution cannot hold.
    """

    def __getattr__(self, name):
        try:
            return self[name]
        except KeyError:
            raise AttributeError(name) from None


# ==== The service file ================================================================


def test_the_service_always_takes_an_oura_connection():
    """Red on the service that asked for a connection only when the node had no token of its own."""
    services = _services()
    block = services['credentials']
    assert block['type'] == 'oura' and block['label'] == 'Oura' and block['description']
    assert 'when' not in block
    assert block['properties'] == ['oura_connection.token']
    definitions = services['propertyDefinitions']
    assert definitions['oura_connection.token']['secret'] is True
    assert definitions['oura_connection.token']['required'] is True
    # The token is the connection's only: the node declares none of its own, and no other setting
    assert 'oura.token' not in definitions
    assert services['properties'] == ['type']


# ==== The connection ======================================================================


def test_the_node_asks_once_and_holds_the_connection_on_the_instance(monkeypatch):
    served = _served(monkeypatch)
    glb = _begin({'connection': 'Oura'})
    assert served.fetches == ['oura']
    assert glb.__dict__['token'] == CONNECTION['token']
    # The class holds nothing of it, and the control's end lets it go
    assert glb_mod.IGlobal.token == '' and glb_mod.IGlobal.client is None
    glb.endGlobal()
    assert glb.token == '' and glb.client is None


@pytest.mark.parametrize('stored', ['cfg-token', '  cfg-token  '])
def test_the_node_has_no_code_path_for_a_token_of_its_own(monkeypatch, stored):
    """Red on the code that started on the node's own token and asked for no connection."""
    served = _served(monkeypatch)
    glb = glb_mod.IGlobal.__new__(glb_mod.IGlobal)
    # A resolved config written by hand
    glb._config_restricted = _Config(token=stored)
    with patch.dict(sys.modules, {'depends': MagicMock(load_depends=lambda *a, **kw: None)}):
        glb.beginGlobal()
    assert served.fetches == ['oura']
    assert glb.token == CONNECTION['token']
    assert glb.client.headers['Authorization'] == f'Bearer {CONNECTION["token"]}'
    glb.endGlobal()


def test_a_request_goes_to_the_oura_api_carrying_the_connections_token(monkeypatch):
    _served(monkeypatch)
    glb = _begin({})
    request = glb.client.build_request('GET', 'usercollection/personal_info')
    assert str(request.url) == 'https://api.ouraring.com/v2/usercollection/personal_info'
    assert request.headers['Authorization'] == f'Bearer {CONNECTION["token"]}'
    glb.endGlobal()


# ==== Refusals ==========================================================================


def test_no_connection_is_refused_naming_the_remedy(monkeypatch):
    served = _served(monkeypatch)
    served.refuse('oura', 'unavailable', 'this node has no connection chosen')
    with pytest.raises(Exception) as refused:
        _begin({})
    message = str(refused.value)
    assert 'no connection chosen' in message and 'Settings > Agent Connections' in message


@pytest.mark.parametrize('held', ['', '  ', None])
def test_a_connection_with_an_empty_token_is_refused(monkeypatch, held):
    _served(monkeypatch, {'token': held})
    with pytest.raises(Exception, match="connection's access token is empty"):
        _begin({})
