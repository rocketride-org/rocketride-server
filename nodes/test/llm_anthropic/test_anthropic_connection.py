# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The Anthropic node fetches its ``anthropic`` connection once, in beginGlobal, and builds its client from the key."""

import importlib
import importlib.util
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from rocketlib.testing.credentials import CredentialRefused, StandInServer

NODE_DIR = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'llm_anthropic'

#: The key of the node's Anthropic connection, as the stand-in server serves it
KEY = 'sk-ant-test-connection-key'  # gitleaks:allow

#: Every client the node built
BUILT: list = []


class _ChatAnthropic:
    """Stand-in for the node's ChatAnthropic: records its arguments."""

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        BUILT.append(self)


def _iglobal(monkeypatch, server):
    """The node's IGlobal, loaded as a package of its own, with ``server`` as its server."""
    monkeypatch.setitem(sys.modules, 'depends', SimpleNamespace(depends=lambda *_: None))
    package = f'_llm_anthropic_{uuid.uuid4().hex[:8]}'
    spec = importlib.util.spec_from_file_location(
        package, NODE_DIR / '__init__.py', submodule_search_locations=[str(NODE_DIR)]
    )
    monkeypatch.setitem(sys.modules, package, importlib.util.module_from_spec(spec))
    spec.loader.exec_module(sys.modules[package])
    monkeypatch.setattr(importlib.import_module(f'{package}.anthropic'), '_ChatAnthropic', _ChatAnthropic)
    cls = importlib.import_module(f'{package}.IGlobal').IGlobal
    cls.server = server
    glb = cls()
    glb.glb = SimpleNamespace(
        controlId='c1', id='llm_1', name='llm_1', logicalType='rocketride.llm_anthropic', physicalType='python',
        capabilities=0, connConfig={'model': 'claude-sonnet-4-6'},
    )  # fmt: skip
    glb.IEndpoint = SimpleNamespace(endpoint=SimpleNamespace(bag={}))
    BUILT.clear()
    return glb


def test_the_key_is_fetched_once_and_the_client_closed_at_the_end(monkeypatch):
    server = StandInServer({'anthropic': {'apikey': KEY}}, scopes={'anthropic': {'model': '*'}})
    glb = _iglobal(monkeypatch, server)

    glb.beginGlobal()
    assert server.fetches == ['anthropic'], 'one fetch, in beginGlobal'
    assert [client.kwargs['api_key'] for client in BUILT] == [KEY]

    glb.endGlobal()
    assert BUILT[0].kwargs['http_client'].is_closed, "endGlobal closed the chat's own HTTP client"
    async_client = BUILT[0].kwargs['http_async_client']
    assert async_client.trust_env is False and async_client.is_closed, 'its own async client, closed with it'


def test_a_refused_fetch_fails_begin_global(monkeypatch):
    server = StandInServer({'anthropic': {'apikey': KEY}}, scopes={'anthropic': {'model': '*'}})
    server.refuse('anthropic', 'not_chosen', 'No connection is chosen for this node')
    glb = _iglobal(monkeypatch, server)

    with pytest.raises(CredentialRefused, match='No connection is chosen'):
        glb.beginGlobal()
    assert BUILT == []


def _chat_module(glb):
    """The node's chat module, from the package its IGlobal was loaded as."""
    return importlib.import_module(f'{type(glb).__module__.rpartition(".")[0]}.anthropic')


class _FailingChatAnthropic(_ChatAnthropic):
    """Stand-in for a ChatAnthropic whose construction fails once it has been given the chat's clients."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        raise RuntimeError('the chat could not be built')


def test_a_failed_start_closes_both_clients(monkeypatch):
    """The chat fails to build after its clients exist: no endGlobal follows a failed start, so the chat closes them."""
    glb = _iglobal(monkeypatch, StandInServer({'anthropic': {'apikey': KEY}}, scopes={'anthropic': {'model': '*'}}))
    monkeypatch.setattr(_chat_module(glb), '_ChatAnthropic', _FailingChatAnthropic)

    with pytest.raises(RuntimeError, match='could not be built'):
        glb.beginGlobal()

    (llm,) = BUILT
    assert llm.kwargs['http_client'].is_closed, 'the failed start left its client open'
    assert llm.kwargs['http_async_client'].is_closed, 'the failed start left its async client open'


def test_a_failed_async_client_closes_the_client_built_before_it(monkeypatch):
    """The async client fails to build after the sync one exists: the failed start closes the sync client."""
    glb = _iglobal(monkeypatch, StandInServer({'anthropic': {'apikey': KEY}}, scopes={'anthropic': {'model': '*'}}))
    module = _chat_module(glb)
    built = []
    real = module.DefaultHttpxClient

    def recorded(**kwargs):
        """The SDK's client factory, keeping every client it builds."""
        client = real(**kwargs)
        built.append(client)
        return client

    def refused(**kwargs):
        """An async client that cannot be built."""
        raise RuntimeError('the async client could not be built')

    monkeypatch.setattr(module, 'DefaultHttpxClient', recorded)
    monkeypatch.setattr(module, 'DefaultAsyncHttpxClient', refused)

    with pytest.raises(RuntimeError, match='async client could not be built'):
        glb.beginGlobal()

    (client,) = built
    assert client.is_closed, 'the failed start left its client open'
    assert BUILT == [], 'a chat was built without its async client'


def test_the_node_imports_nothing_of_the_egress_proxy():
    for path in NODE_DIR.glob('*.py'):
        source = path.read_text(encoding='utf-8')
        assert 'ai.credentials' not in source and 'egress_chat' not in source, path.name
