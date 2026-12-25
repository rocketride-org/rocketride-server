# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The node's GMI Cloud connection: fetched once in beginGlobal, its key on the client, the client closed at the end.

The IGlobal runs on the test stand-in server (``rocketlib.testing.credentials``),
with LangChain's ``ChatOpenAI`` replaced by a recorder, so nothing is sent.
"""

import sys
import types
from pathlib import Path

import pytest
from rocketlib.testing.credentials import CredentialRefused, StandInServer

NODES_SRC = Path(__file__).resolve().parents[2] / 'src' / 'nodes'
while str(NODES_SRC) in sys.path:
    sys.path.remove(str(NODES_SRC))
sys.path.insert(0, str(NODES_SRC))

from llm_gmi_cloud import IGlobal as node_global  # noqa: E402
from llm_gmi_cloud import gmi_cloud as node_chat  # noqa: E402

_LOGICAL_TYPE = 'rocketride.llm_gmi_cloud'
_TYPE = 'gmi'
_CONFIG = {'model': 'deepseek-ai/DeepSeek-V3-0324'}

#: The key of the node's connection, as the stand-in serves it
_KEY = 'sk-test-connection-key'  # gitleaks:allow


class _ChatOpenAI:
    """Stand-in for LangChain's ``ChatOpenAI``: records what it was built with."""

    built: list = []

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        _ChatOpenAI.built.append(self)


def _node(monkeypatch, server):
    """The node's IGlobal on the stand-in server, with the recorder for the SDK."""
    _ChatOpenAI.built = []
    monkeypatch.setitem(sys.modules, 'depends', types.SimpleNamespace(depends=lambda requirements: None))
    monkeypatch.setattr(node_chat, 'ChatOpenAI', _ChatOpenAI)
    monkeypatch.setattr(node_global.IGlobal, 'server', server)
    node = node_global.IGlobal()
    node.glb = types.SimpleNamespace(logicalType=_LOGICAL_TYPE, connConfig=dict(_CONFIG))
    node.IEndpoint = types.SimpleNamespace(endpoint=types.SimpleNamespace(bag={}))
    return node


def test_the_key_is_fetched_once_reaches_the_client_and_the_client_is_closed_at_the_end(monkeypatch):
    server = StandInServer({_TYPE: {'apikey': _KEY, 'deployment': 'my-deployment'}}, scopes={_TYPE: {'model': '*'}})
    node = _node(monkeypatch, server)

    node.beginGlobal()
    (llm,) = _ChatOpenAI.built
    node.endGlobal()

    assert server.fetches == [_TYPE], 'one fetch, in beginGlobal'
    assert llm.kwargs['api_key'] == _KEY
    assert llm.kwargs['base_url'] == 'https://my-deployment.gmi-serving.com/v1'
    assert llm.kwargs['http_client'].is_closed, 'endGlobal closed the client'
    async_client = llm.kwargs['http_async_client']
    assert async_client.trust_env is False and async_client.is_closed, 'its own async client, closed with it'


@pytest.mark.parametrize('deployment', ['', '   '])
def test_an_empty_or_blank_deployment_is_the_serverless_api(monkeypatch, deployment):
    server = StandInServer({_TYPE: {'apikey': _KEY, 'deployment': deployment}}, scopes={_TYPE: {'model': '*'}})
    node = _node(monkeypatch, server)

    node.beginGlobal()
    (llm,) = _ChatOpenAI.built
    node.endGlobal()

    assert llm.kwargs['base_url'] == 'https://api.gmi-serving.com/v1'


@pytest.mark.parametrize('deployment', ['attacker.example/', 'a.b.c.d', 'host:8443', 'user@host', 'x#'])
def test_a_deployment_that_would_move_the_host_is_refused_before_any_client_is_built(monkeypatch, deployment):
    server = StandInServer({_TYPE: {'apikey': _KEY, 'deployment': deployment}}, scopes={_TYPE: {'model': '*'}})
    node = _node(monkeypatch, server)

    with pytest.raises(ValueError, match='refused'):
        node.beginGlobal()
    assert _ChatOpenAI.built == []


def test_a_refused_fetch_fails_begin_global(monkeypatch):
    server = StandInServer({_TYPE: {'apikey': _KEY, 'deployment': 'my-deployment'}}, scopes={_TYPE: {'model': '*'}})
    server.refuse(_TYPE, 'not_chosen', 'No connection is chosen for this node')
    node = _node(monkeypatch, server)

    with pytest.raises(CredentialRefused, match='No connection is chosen'):
        node.beginGlobal()
    assert _ChatOpenAI.built == []


class _FailingChatOpenAI(_ChatOpenAI):
    """Stand-in for a ``ChatOpenAI`` whose construction fails once it has been given the chat's clients."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        raise RuntimeError('the chat could not be built')


def test_a_failed_start_closes_both_clients(monkeypatch):
    """The chat fails to build after its clients exist: no endGlobal follows a failed start, so the chat closes them."""
    node = _node(
        monkeypatch,
        StandInServer({_TYPE: {'apikey': _KEY, 'deployment': 'my-deployment'}}, scopes={_TYPE: {'model': '*'}}),
    )
    monkeypatch.setattr(node_chat, 'ChatOpenAI', _FailingChatOpenAI)

    with pytest.raises(RuntimeError, match='could not be built'):
        node.beginGlobal()

    (llm,) = _ChatOpenAI.built
    assert llm.kwargs['http_client'].is_closed, 'the failed start left its client open'
    assert llm.kwargs['http_async_client'].is_closed, 'the failed start left its async client open'


def test_a_failed_async_client_closes_the_client_built_before_it(monkeypatch):
    """The async client fails to build after the sync one exists: the failed start closes the sync client."""
    built = []
    real = node_chat.DefaultHttpxClient

    def recorded(**kwargs):
        """The SDK's client factory, keeping every client it builds."""
        client = real(**kwargs)
        built.append(client)
        return client

    def refused(**kwargs):
        """An async client that cannot be built."""
        raise RuntimeError('the async client could not be built')

    monkeypatch.setattr(node_chat, 'DefaultHttpxClient', recorded)
    monkeypatch.setattr(node_chat, 'DefaultAsyncHttpxClient', refused)
    node = _node(
        monkeypatch,
        StandInServer({_TYPE: {'apikey': _KEY, 'deployment': 'my-deployment'}}, scopes={_TYPE: {'model': '*'}}),
    )

    with pytest.raises(RuntimeError, match='async client could not be built'):
        node.beginGlobal()

    (client,) = built
    assert client.is_closed, 'the failed start left its client open'
    assert _ChatOpenAI.built == [], 'a chat was built without its async client'


def test_the_node_imports_nothing_of_the_egress_proxy():
    for path in (NODES_SRC / 'llm_gmi_cloud').glob('*.py'):
        source = path.read_text(encoding='utf-8')
        assert 'ai.credentials' not in source and 'egress_chat' not in source, path.name
