# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The Exa search tool fetches its ``exa`` key when the pipeline starts and builds its own client from it."""

import importlib

import httpx
from rocketlib.testing.credentials import StandInServer


#: The key of the node's Exa connection, as the stand-in server serves it
KEY = 'exa-test-connection-key'  # gitleaks:allow


class _Client:
    """Stand-in for httpx.Client: no network, records what it was built with and its close."""

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.closed = False

    def close(self):
        self.closed = True


def _iglobal(monkeypatch, server):
    """An IGlobal of the node whose ``self.server`` is ``server`` and whose httpx client is the stand-in."""
    module = importlib.import_module('nodes.tool_exa_search.IGlobal')
    monkeypatch.setattr(httpx, 'Client', _Client)
    # ``server`` is a property of the engine's base class: the node's own class shadows it
    monkeypatch.setattr(module.IGlobal, 'server', server)
    return module.IGlobal()


def test_the_key_is_fetched_once_reaches_the_client_and_the_client_is_closed_at_the_end(monkeypatch):
    server = StandInServer({'exa': {'apikey': KEY}})
    iglobal = _iglobal(monkeypatch, server)

    iglobal.beginGlobal()
    client = iglobal.client
    iglobal.endGlobal()

    assert server.fetches == [('exa', ())]
    kwargs = dict(client.kwargs)
    # The shared cookie store every node client is given; what it keeps is proved in ai.common.utils
    # The store the node is given keeps none: its policy admits no domain
    assert kwargs.pop('cookies')._policy.allowed_domains() == ()
    assert kwargs == {'trust_env': False, 'base_url': 'https://api.exa.ai', 'headers': {'x-api-key': KEY}}
    assert client.closed and iglobal.client is None
