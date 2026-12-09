# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The Cognee tool fetches its ``cognee`` connection when the pipeline starts and builds its own client from it."""

import importlib
import ssl
import types
from pathlib import Path

import certifi
import httpx
import pytest
from rocketlib.testing.credentials import CredentialRefused, StandInServer

NODE = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'tool_cognee'

#: The connection's server and key, as the stand-in server serves them
URL = 'https://cognee.example'
KEY = 'cognee-test-connection-key'  # gitleaks:allow

#: A real CA certificate (the first of certifi's bundle), standing in for a private CA's
CA = certifi.contents().split('-----END CERTIFICATE-----')[0] + '-----END CERTIFICATE-----\n'


class _Client:
    """Stand-in for httpx.Client: no network, records what it was built with and its close."""

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.closed = False

    def close(self):
        self.closed = True


def _iglobal(monkeypatch, server):
    """An IGlobal of the node on an empty config, whose ``self.server`` is ``server`` and whose client is the stand-in."""
    module = importlib.import_module('nodes.tool_cognee.IGlobal')
    monkeypatch.setattr(httpx, 'Client', _Client)
    # ``server`` is a property of the engine's base class: the node's own class shadows it
    monkeypatch.setattr(module.IGlobal, 'server', server)
    iglobal = module.IGlobal()
    iglobal.glb = types.SimpleNamespace(logicalType='tool_cognee', connConfig={})
    return iglobal


def test_the_connection_is_fetched_once_reaches_the_client_and_the_client_is_closed_at_the_end(monkeypatch):
    server = StandInServer({'cognee': {'url': URL, 'apikey': KEY, 'caCertificate': CA}})
    iglobal = _iglobal(monkeypatch, server)

    iglobal.beginGlobal()
    client = iglobal.client
    iglobal.endGlobal()

    assert server.fetches == [('cognee', ())]
    assert client.kwargs['base_url'] == URL
    assert client.kwargs['headers'] == {'X-Api-Key': KEY}
    # The private CA is trusted beside the usual roots
    assert isinstance(client.kwargs['verify'], ssl.SSLContext)
    assert client.closed and iglobal.client is None


def test_a_keyless_connection_sends_no_key_and_keeps_the_usual_roots(monkeypatch):
    iglobal = _iglobal(monkeypatch, StandInServer({'cognee': {'url': URL, 'apikey': ''}}))
    iglobal.beginGlobal()
    kwargs = dict(iglobal.client.kwargs)
    # The shared cookie store every node client is given; what it keeps is proved in ai.common.utils
    # The store the node is given keeps none: its policy admits no domain
    assert kwargs.pop('cookies')._policy.allowed_domains() == ()
    assert kwargs == {'trust_env': False, 'base_url': URL, 'headers': {}, 'verify': True}


def test_a_refused_fetch_fails_the_start(monkeypatch):
    server = StandInServer({'cognee': {'url': URL}})
    server.refuse('cognee', 'not_chosen', 'No connection is chosen for this node')
    iglobal = _iglobal(monkeypatch, server)

    with pytest.raises(CredentialRefused, match='No connection is chosen'):
        iglobal.beginGlobal()
    assert iglobal.client is None


def test_the_node_imports_nothing_of_the_egress_proxy():
    for path in NODE.glob('*.py'):
        assert 'ai.egress' not in path.read_text(encoding='utf-8'), path.name
