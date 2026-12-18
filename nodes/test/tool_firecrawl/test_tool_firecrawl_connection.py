# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The Firecrawl tool fetches its ``firecrawl`` key when the pipeline starts and builds its own client from it."""

import importlib
from pathlib import Path

import httpx
import pytest
from rocketlib.testing.credentials import CredentialRefused, StandInServer

NODE = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'tool_firecrawl'

#: The key of the node's Firecrawl connection, as the stand-in server serves it
KEY = 'fc-test-connection-key'  # gitleaks:allow


class _Client:
    """Stand-in for httpx.Client: no network, records what it was built with and its close."""

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.closed = False

    def close(self):
        self.closed = True


def _iglobal(monkeypatch, server):
    """An IGlobal of the node whose ``self.server`` is ``server`` and whose httpx client is the stand-in."""
    module = importlib.import_module('nodes.tool_firecrawl.IGlobal')
    monkeypatch.setattr(httpx, 'Client', _Client)
    # ``server`` is a property of the engine's base class: the node's own class shadows it
    monkeypatch.setattr(module.IGlobal, 'server', server)
    return module.IGlobal()


def test_the_key_is_fetched_once_reaches_the_client_and_the_client_is_closed_at_the_end(monkeypatch):
    server = StandInServer({'firecrawl': {'apikey': KEY}})
    iglobal = _iglobal(monkeypatch, server)

    iglobal.beginGlobal()
    client = iglobal.client
    iglobal.endGlobal()

    assert server.fetches == [('firecrawl', ())]
    kwargs = dict(client.kwargs)
    # The shared cookie store every node client is given; what it keeps is proved in ai.common.utils
    # The store the node is given keeps none: its policy admits no domain
    assert kwargs.pop('cookies')._policy.allowed_domains() == ()
    assert kwargs == {
        'trust_env': False,
        'base_url': 'https://api.firecrawl.dev',
        'headers': {'authorization': f'Bearer {KEY}'},
    }
    assert client.closed and iglobal.client is None


def test_a_refused_fetch_fails_the_start(monkeypatch):
    server = StandInServer({'firecrawl': {'apikey': KEY}})
    server.refuse('firecrawl', 'not_chosen', 'No connection is chosen for this node')
    iglobal = _iglobal(monkeypatch, server)

    with pytest.raises(CredentialRefused, match='No connection is chosen'):
        iglobal.beginGlobal()
    assert iglobal.client is None


def test_the_node_imports_nothing_of_the_egress_proxy():
    for path in NODE.glob('*.py'):
        assert 'ai.credentials' not in path.read_text(encoding='utf-8'), path.name
