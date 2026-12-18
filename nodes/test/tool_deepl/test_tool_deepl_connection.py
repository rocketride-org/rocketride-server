# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The DeepL tool fetches its ``deepl`` key when the pipeline starts and builds its own client from it."""

import importlib

import httpx
from rocketlib.testing.credentials import StandInServer


#: The key of the node's DeepL connection, as the stand-in server serves it
KEY = 'deepl-test-connection-key:fx'  # gitleaks:allow


class _Client:
    """Stand-in for httpx.Client: no network, records what it was built with and its close."""

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.closed = False

    def close(self):
        self.closed = True


def _iglobal(monkeypatch, server):
    """An IGlobal of the node whose ``self.server`` is ``server`` and whose httpx client is the stand-in."""
    module = importlib.import_module('nodes.tool_deepl.IGlobal')
    monkeypatch.setattr(httpx, 'Client', _Client)
    # ``server`` is a property of the engine's base class: the node's own class shadows it
    monkeypatch.setattr(module.IGlobal, 'server', server)
    return module.IGlobal()


def test_the_key_is_fetched_once_reaches_the_client_and_the_client_is_closed_at_the_end(monkeypatch):
    server = StandInServer({'deepl': {'apikey': KEY, 'region': 'free'}})
    iglobal = _iglobal(monkeypatch, server)

    iglobal.beginGlobal()
    client = iglobal.client
    iglobal.endGlobal()

    assert server.fetches == [('deepl', ())]
    kwargs = dict(client.kwargs)
    # The shared cookie store every node client is given; what it keeps is proved in ai.common.utils
    # The store the node is given keeps none: its policy admits no domain
    assert kwargs.pop('cookies')._policy.allowed_domains() == ()
    assert kwargs == {
        'trust_env': False,
        'base_url': 'https://api-free.deepl.com',
        'headers': {'Authorization': f'DeepL-Auth-Key {KEY}'},
    }
    assert client.closed and iglobal.client is None


def test_a_connection_with_no_region_reaches_deepl_api_pro(monkeypatch):
    iglobal = _iglobal(monkeypatch, StandInServer({'deepl': {'apikey': KEY}}))
    iglobal.beginGlobal()
    assert iglobal.client.kwargs['base_url'] == 'https://api.deepl.com'
