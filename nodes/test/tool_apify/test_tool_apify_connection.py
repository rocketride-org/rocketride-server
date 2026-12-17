# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The Apify tool fetches its ``apify`` token when the pipeline starts and builds its own ApifyClient from it."""

import importlib
import sys
from pathlib import Path
from types import ModuleType

import pytest
from rocketlib.testing.credentials import CredentialRefused, StandInServer

from ..framework.controls import control_config

pytest.importorskip('apify_client')

NODE = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'tool_apify'

#: The token of the node's Apify connection, as the stand-in server serves it
TOKEN = 'apify_api_test-connection-token'  # gitleaks:allow


class _Transport:
    """Stand-in for the SDK's HTTP client: records its close."""

    closed = False

    def close(self):
        self.closed = True


class _ApifyClient:
    """Stand-in for apify_client.ApifyClient: no network, records what it was built with."""

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.http_client = _Transport()


def _iglobal(monkeypatch, server):
    """An IGlobal of the node, imported with ``depends`` a no-op, its SDK client the stand-in."""
    depends = ModuleType('depends')
    depends.depends = lambda *args, **kwargs: None
    monkeypatch.setitem(sys.modules, 'depends', depends)
    monkeypatch.delitem(sys.modules, 'nodes.tool_apify.IGlobal', raising=False)
    module = importlib.import_module('nodes.tool_apify.IGlobal')
    monkeypatch.setattr(module, 'ApifyClient', _ApifyClient)
    # ``server`` is a property of the engine's base class: the node's own class shadows it
    monkeypatch.setattr(module.IGlobal, 'server', server)
    iglobal = module.IGlobal()
    # The control's resolved config, which beginGlobal reads its run bounds from
    iglobal._config_restricted = control_config('rocketride.tool_apify', {})
    return iglobal


def test_the_token_is_fetched_once_reaches_the_client_and_the_client_is_closed_at_the_end(monkeypatch):
    server = StandInServer({'apify': {'apikey': TOKEN}})
    iglobal = _iglobal(monkeypatch, server)

    iglobal.beginGlobal()
    client = iglobal.client
    iglobal.endGlobal()

    assert server.fetches == [('apify', ())]
    assert client.kwargs == {'token': TOKEN}
    assert client.http_client.closed and iglobal.client is None


def test_a_refused_fetch_fails_the_start(monkeypatch):
    server = StandInServer({'apify': {'apikey': TOKEN}})
    server.refuse('apify', 'not_chosen', 'No connection is chosen for this node')
    iglobal = _iglobal(monkeypatch, server)

    with pytest.raises(CredentialRefused, match='No connection is chosen'):
        iglobal.beginGlobal()
    assert iglobal.client is None


def test_the_node_imports_nothing_of_the_egress_proxy():
    for path in NODE.glob('*.py'):
        assert 'ai.credentials' not in path.read_text(encoding='utf-8'), path.name
