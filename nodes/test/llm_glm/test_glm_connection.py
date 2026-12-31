# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The node's Z.ai connection: fetched once in beginGlobal, its key on the client, the client closed at the end.

The IGlobal runs on the test stand-in server (``rocketlib.testing.credentials``),
with LangChain's ``ChatOpenAI`` replaced by a recorder, so nothing is sent.
"""

import sys
import types
from pathlib import Path

import pytest
from rocketlib.testing.credentials import StandInServer

NODES_SRC = Path(__file__).resolve().parents[2] / 'src' / 'nodes'
while str(NODES_SRC) in sys.path:
    sys.path.remove(str(NODES_SRC))
sys.path.insert(0, str(NODES_SRC))

from llm_glm import IGlobal as node_global  # noqa: E402
from llm_glm import glm as node_chat  # noqa: E402

_LOGICAL_TYPE = 'rocketride.llm_glm'
_TYPE = 'zai'
_CONFIG = {'model': 'glm-5.2'}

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


class _FailingChatOpenAI(_ChatOpenAI):
    """Stand-in for a ``ChatOpenAI`` whose construction fails once it has been given the chat's clients."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        raise RuntimeError('the chat could not be built')


def test_a_failed_start_closes_both_clients(monkeypatch):
    """The chat fails to build after its clients exist: no endGlobal follows a failed start, so the chat closes them."""
    node = _node(
        monkeypatch, StandInServer({_TYPE: {'apikey': _KEY, 'region': 'china'}}, scopes={_TYPE: {'model': '*'}})
    )
    monkeypatch.setattr(node_chat, 'ChatOpenAI', _FailingChatOpenAI)

    with pytest.raises(RuntimeError, match='could not be built'):
        node.beginGlobal()

    (llm,) = _ChatOpenAI.built
    assert llm.kwargs['http_client'].is_closed, 'the failed start left its client open'
    assert llm.kwargs['http_async_client'].is_closed, 'the failed start left its async client open'


def test_a_sync_close_that_fails_still_closes_the_async_client_and_the_start_error_goes_up(monkeypatch):
    """The sync client's close raises: the async client is closed anyway, the close logs the type alone, and the
    error that ended the failed start is the one raised.
    """
    real_sync = node_chat.DefaultHttpxClient
    warned = []

    def failing_close(**kwargs):
        """The SDK's sync client, whose close raises with a provider-like text."""
        client = real_sync(**kwargs)

        def close():
            raise OSError('reset by https://open.bigmodel.cn/?api_key=sk-leaked-0123456789abcdef')  # gitleaks:allow

        client.close = close
        return client

    node = _node(
        monkeypatch, StandInServer({_TYPE: {'apikey': _KEY, 'region': 'china'}}, scopes={_TYPE: {'model': '*'}})
    )
    monkeypatch.setattr(node_chat, 'DefaultHttpxClient', failing_close)
    monkeypatch.setattr(node_chat, 'ChatOpenAI', _FailingChatOpenAI)
    monkeypatch.setattr(node_chat, 'warning', lambda message, *a, **kw: warned.append(str(message)), raising=False)

    with pytest.raises(RuntimeError, match='could not be built'):
        node.beginGlobal()

    (llm,) = _ChatOpenAI.built
    assert llm.kwargs['http_async_client'].is_closed, 'a failing sync close left the async client open'
    assert warned == ['Closing an HTTP client failed: OSError']


def test_an_unknown_region_is_refused_in_words_before_any_client_is_built(monkeypatch):
    """A region the node has no API for is refused by name, and no client is left behind: none was built."""
    built = []
    real_sync, real_async = node_chat.DefaultHttpxClient, node_chat.DefaultAsyncHttpxClient

    def recorded(real):
        """A client factory that keeps every client it builds."""

        def build(**kwargs):
            client = real(**kwargs)
            built.append(client)
            return client

        return build

    monkeypatch.setattr(node_chat, 'DefaultHttpxClient', recorded(real_sync))
    monkeypatch.setattr(node_chat, 'DefaultAsyncHttpxClient', recorded(real_async))
    node = _node(
        monkeypatch, StandInServer({_TYPE: {'apikey': _KEY, 'region': 'atlantis'}}, scopes={_TYPE: {'model': '*'}})
    )

    with pytest.raises(ValueError, match="region 'atlantis'"):
        node.beginGlobal()

    assert built == [], 'a client was built for a region with no API'
    assert _ChatOpenAI.built == []
