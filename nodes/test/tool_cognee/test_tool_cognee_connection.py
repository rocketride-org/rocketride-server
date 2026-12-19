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

from .._operator_ca import client_context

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
    iglobal.glb = types.SimpleNamespace(logicalType='rocketride.tool_cognee', connConfig={})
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
    # A connection naming its private CA is pinned to it: the client checks the server against a context of its own
    assert isinstance(client_context(client.kwargs), ssl.SSLContext) and 'verify' not in client.kwargs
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
        assert 'ai.credentials' not in path.read_text(encoding='utf-8'), path.name


def test_a_connection_naming_its_ca_refuses_a_public_certificate_with_the_sentence(monkeypatch, tmp_path):
    """The client the node builds trusts only the connection's CA (and the operator's): a public one is refused, in words."""
    from ai.common.utils import outbound

    from .._operator_ca import private_ca, public_stand_in_server

    real_client = httpx.Client
    monkeypatch.setattr(outbound, '_current', None)
    url, server = public_stand_in_server(monkeypatch, tmp_path)
    try:
        for ca, reached in ((private_ca('Cognee connection CA'), False), ('', True)):
            fields = {'url': url, 'apikey': KEY, **({'caCertificate': ca} if ca else {})}
            iglobal = _iglobal(monkeypatch, StandInServer({'cognee': fields}))
            iglobal.beginGlobal()
            sent = {
                name: value
                for name, value in iglobal.client.kwargs.items()
                if name in ('trust_env', 'transport', 'verify')
            }
            with real_client(**sent) as client:
                if reached:
                    assert client.get(url).status_code == 200
                else:
                    with pytest.raises(httpx.ConnectError) as refused:
                        client.get(url)
                    assert str(refused.value) == outbound.PINNED_REFUSAL
    finally:
        server.shutdown()
