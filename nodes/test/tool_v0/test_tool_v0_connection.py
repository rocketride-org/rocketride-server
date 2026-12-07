# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
tool_v0 fetches its v0 key when the pipeline starts and builds its own HTTP client from it.

On the stand-in server: one fetch in beginGlobal, the key in the client's
constructor, a refused fetch fails beginGlobal, endGlobal closes the client,
the node imports nothing of ``ai.credentials``, and a generation that times
out is sent to v0 once.
"""

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from rocketlib.testing.credentials import CredentialRefused, StandInServer

NODE = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'tool_v0'

#: The package name the node is loaded under here
_PACKAGE = '_tool_v0_connection_test'

#: The key of the node's v0 connection, as the stand-in server serves it
KEY = 'v0-test-connection-key'  # gitleaks:allow

#: The real httpx.Client, kept before the fixture records its constructor
_HTTPX_CLIENT = httpx.Client


class _Client:
    """Stand-in for httpx.Client: records what it was built with and its close."""

    built: list = []

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.closed = False
        _Client.built.append(self)

    def close(self):
        self.closed = True


@pytest.fixture
def node(monkeypatch):
    """The node's IGlobal module, loaded as a package, with httpx.Client recorded."""
    for cached in [name for name in sys.modules if name.startswith(_PACKAGE)]:
        sys.modules.pop(cached, None)
    spec = importlib.util.spec_from_file_location(
        _PACKAGE, NODE / '__init__.py', submodule_search_locations=[str(NODE)]
    )
    package = importlib.util.module_from_spec(spec)
    sys.modules[_PACKAGE] = package
    spec.loader.exec_module(package)
    _Client.built = []
    monkeypatch.setattr(httpx, 'Client', _Client)
    try:
        yield importlib.import_module(f'{_PACKAGE}.IGlobal')
    finally:
        for cached in [name for name in sys.modules if name.startswith(_PACKAGE)]:
            sys.modules.pop(cached, None)


def _iglobal(node, monkeypatch, server):
    """An IGlobal whose ``self.server`` is ``server`` (the engine's property, shadowed on the class)."""
    monkeypatch.setattr(node.IGlobal, 'server', server)
    return node.IGlobal()


def test_the_key_is_fetched_once_and_the_client_closed_at_the_end(node, monkeypatch):
    server = StandInServer({'v0': {'apikey': KEY}})
    iglobal = _iglobal(node, monkeypatch, server)

    iglobal.beginGlobal()
    assert server.fetches == [('v0', ())], 'one fetch, in beginGlobal'
    [client] = _Client.built
    kwargs = dict(client.kwargs)
    # The shared cookie store every node client is given; what it keeps is proved in ai.common.utils
    # The store the node is given keeps none: its policy admits no domain
    assert kwargs.pop('cookies')._policy.allowed_domains() == ()
    assert kwargs == {
        'trust_env': False,
        'base_url': 'https://api.v0.dev/v1',
        'headers': {'Authorization': f'Bearer {KEY}'},
    }

    iglobal.endGlobal()
    assert client.closed and iglobal.client is None


def test_a_refused_fetch_fails_begin_global(node, monkeypatch):
    server = StandInServer({'v0': {'apikey': KEY}})
    server.refuse('v0', 'not_chosen', 'No connection is chosen for this node')
    iglobal = _iglobal(node, monkeypatch, server)

    with pytest.raises(CredentialRefused, match='No connection is chosen'):
        iglobal.beginGlobal()
    assert _Client.built == []


def test_the_node_imports_nothing_of_the_egress_proxy():
    for path in NODE.glob('*.py'):
        assert 'ai.credentials' not in path.read_text(encoding='utf-8'), path.name


def test_a_generation_that_times_out_is_sent_to_v0_once(node, monkeypatch):
    # v0 may still be generating: sent again it would start another chat
    sent = []

    def v0(request):
        sent.append(request.url.path)
        raise httpx.ReadTimeout('read timed out', request=request)

    monkeypatch.setattr('tenacity.nap.time.sleep', lambda _: None)
    instance_module = importlib.import_module(f'{_PACKAGE}.IInstance')
    instance = instance_module.IInstance()
    with _HTTPX_CLIENT(base_url='https://api.v0.dev/v1', transport=httpx.MockTransport(v0)) as client:
        instance.IGlobal = SimpleNamespace(client=client)
        with pytest.raises(RuntimeError, match='v0 request failed: ReadTimeout'):
            instance._call_v0('/chats', 'a pricing page')

    assert sent == ['/v1/chats']
