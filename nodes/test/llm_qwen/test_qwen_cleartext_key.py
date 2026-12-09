# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The DashScope connection's key goes over plain http:// only to a server on this machine.

The IGlobal runs on the test stand-in server (``rocketlib.testing.credentials``), with LangChain's ``ChatOpenAI``
replaced by a recorder, so nothing is sent: a key bound for another machine over http:// is refused before any client
is built, and every other case builds the chat as before. The connection's key is required, so there is no keyless
case here.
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

from llm_qwen import IGlobal as node_global  # noqa: E402
from llm_qwen import qwen_client as node_chat  # noqa: E402

_LOGICAL_TYPE = 'llm_qwen'
_TYPE = 'dashscope'
_CONFIG = {'model': 'qwen-flash'}

#: The key of the node's connection, as the stand-in serves it
_KEY = 'sk-test-cleartext-key'  # gitleaks:allow

#: A server that is not this machine
_REMOTE_HOST = 'dashscope.example.net'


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


def test_a_key_over_http_to_another_machine_is_refused_before_any_client_is_built(monkeypatch):
    server = StandInServer({_TYPE: {'apikey': _KEY, 'url': f'http://{_REMOTE_HOST}'}})
    node = _node(monkeypatch, server)

    with pytest.raises(ValueError) as refused:
        node.beginGlobal()

    message = str(refused.value)
    assert 'clear text' in message
    assert 'URL' in message, 'the sentence names the setting'
    assert _KEY not in message, 'the sentence never carries the key'
    assert _REMOTE_HOST not in message, 'the sentence never carries the address'
    assert _ChatOpenAI.built == [], 'no client was built holding the key'


@pytest.mark.parametrize('url', ['http://localhost:8080', 'http://127.0.0.1:8080/'])
def test_a_key_over_http_to_this_machine_reaches_the_client(monkeypatch, url):
    node = _node(monkeypatch, StandInServer({_TYPE: {'apikey': _KEY, 'url': url}}))

    node.beginGlobal()
    (llm,) = _ChatOpenAI.built
    node.endGlobal()

    assert llm.kwargs['api_key'] == _KEY
    assert llm.kwargs['base_url'] == url.rstrip('/') + node_chat.DASHSCOPE_PATH


def test_a_key_over_https_to_another_machine_reaches_the_client(monkeypatch):
    node = _node(monkeypatch, StandInServer({_TYPE: {'apikey': _KEY, 'url': f'https://{_REMOTE_HOST}'}}))

    node.beginGlobal()
    (llm,) = _ChatOpenAI.built
    node.endGlobal()

    assert llm.kwargs['api_key'] == _KEY
    assert llm.kwargs['base_url'] == f'https://{_REMOTE_HOST}/compatible-mode/v1'
