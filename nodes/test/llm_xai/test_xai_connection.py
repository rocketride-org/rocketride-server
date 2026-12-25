# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The node's xAI connection: fetched once in beginGlobal, its key on the client, the client closed at the end.

The IGlobal runs on the test stand-in server (``rocketlib.testing.credentials``),
with LangChain's ``ChatXAI`` replaced by a recorder, so nothing is sent.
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

from llm_xai import IGlobal as node_global  # noqa: E402
from llm_xai import xai as node_chat  # noqa: E402

_LOGICAL_TYPE = 'rocketride.llm_xai'
_TYPE = 'xai'
_CONFIG = {'model': 'grok-4-1-fast-reasoning'}

#: The key of the node's connection, as the stand-in serves it
_KEY = 'xai-test-connection-key'  # gitleaks:allow


class _ChatXAI:
    """Stand-in for LangChain's ``ChatXAI``: records what it was built with."""

    built: list = []

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        _ChatXAI.built.append(self)


def _node(monkeypatch, server):
    """The node's IGlobal on the stand-in server, with the recorder for the SDK."""
    _ChatXAI.built = []
    monkeypatch.setitem(sys.modules, 'depends', types.SimpleNamespace(depends=lambda requirements: None))
    monkeypatch.setattr(node_chat, 'ChatXAI', _ChatXAI)
    monkeypatch.setattr(node_global.IGlobal, 'server', server)
    node = node_global.IGlobal()
    node.glb = types.SimpleNamespace(logicalType=_LOGICAL_TYPE, connConfig=dict(_CONFIG))
    node.IEndpoint = types.SimpleNamespace(endpoint=types.SimpleNamespace(bag={}))
    return node


class _FailingChatXAI(_ChatXAI):
    """Stand-in for a ``ChatXAI`` whose construction fails once it has been given the chat's clients."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        raise RuntimeError('the chat could not be built')


def test_a_failed_start_closes_both_clients(monkeypatch):
    """The chat fails to build after its clients exist: no endGlobal follows a failed start, so the chat closes them."""
    node = _node(monkeypatch, StandInServer({_TYPE: {'apikey': _KEY}}, scopes={_TYPE: {'model': '*'}}))
    monkeypatch.setattr(node_chat, 'ChatXAI', _FailingChatXAI)

    with pytest.raises(RuntimeError, match='could not be built'):
        node.beginGlobal()

    (llm,) = _ChatXAI.built
    assert llm.kwargs['http_client'].is_closed, 'the failed start left its client open'
    assert llm.kwargs['http_async_client'].is_closed, 'the failed start left its async client open'
