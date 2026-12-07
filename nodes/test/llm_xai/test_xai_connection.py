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
from rocketlib.testing.credentials import CredentialRefused, StandInServer

NODES_SRC = Path(__file__).resolve().parents[2] / 'src' / 'nodes'
while str(NODES_SRC) in sys.path:
    sys.path.remove(str(NODES_SRC))
sys.path.insert(0, str(NODES_SRC))

from llm_xai import IGlobal as node_global  # noqa: E402
from llm_xai import xai as node_chat  # noqa: E402

_LOGICAL_TYPE = 'llm_xai'
_TYPE = 'xai'
_CONFIG = {'model': 'grok-4-1-fast-reasoning'}

#: The key of the node's connection, as the stand-in serves it
_KEY = 'xai-test-connection-key'  # gitleaks:allow


class _Client:
    """The SDK client a recorded ``ChatXAI`` holds: records its close."""

    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True


class _ChatXAI:
    """Stand-in for LangChain's ``ChatXAI``: records what it was built with."""

    built: list = []

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.root_client = _Client()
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


def test_the_key_is_fetched_once_reaches_the_client_and_the_client_is_closed_at_the_end(monkeypatch):
    server = StandInServer({_TYPE: {'apikey': _KEY}})
    node = _node(monkeypatch, server)

    node.beginGlobal()
    (llm,) = _ChatXAI.built
    node.endGlobal()

    assert server.fetches == [(_TYPE, ())], 'one fetch, in beginGlobal'
    assert llm.kwargs['api_key'] == _KEY
    assert llm.root_client.closed, 'endGlobal closed the client'


def test_a_refused_fetch_fails_begin_global(monkeypatch):
    server = StandInServer({_TYPE: {'apikey': _KEY}})
    server.refuse(_TYPE, 'not_chosen', 'No connection is chosen for this node')
    node = _node(monkeypatch, server)

    with pytest.raises(CredentialRefused, match='No connection is chosen'):
        node.beginGlobal()
    assert _ChatXAI.built == []


def test_the_node_imports_nothing_of_the_egress_proxy():
    for path in (NODES_SRC / _LOGICAL_TYPE).glob('*.py'):
        source = path.read_text(encoding='utf-8')
        assert 'ai.egress' not in source and 'egress_chat' not in source, path.name
