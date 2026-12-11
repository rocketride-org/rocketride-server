# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The connection's key goes over plain http:// only to a server on this machine.

The IGlobal runs on the test stand-in server (``rocketlib.testing.credentials``), with LangChain's ``ChatOpenAI``
replaced by a recorder, so nothing is sent: a key bound for another machine over http:// is refused before any client
is built, and every other case builds the chat as before.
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

from llm_openai_api import IGlobal as node_global  # noqa: E402
from llm_openai_api import openai_client as node_chat  # noqa: E402

_LOGICAL_TYPE = 'llm_openai_api'
_TYPE = 'openai_compatible'
_CONFIG = {'model': 'any-model', 'modelTotalTokens': 200000, 'modelOutputTokens': 4096}

#: The key of the node's connection, as the stand-in serves it
_KEY = 'sk-test-cleartext-key'  # gitleaks:allow

#: A server that is not this machine
_REMOTE_HOST = 'llm.example.net'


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
    server = StandInServer({_TYPE: {'apikey': _KEY, 'url': f'http://{_REMOTE_HOST}:8000/v1'}})
    node = _node(monkeypatch, server)

    with pytest.raises(ValueError) as refused:
        node.beginGlobal()

    message = str(refused.value)
    assert 'clear text' in message
    assert 'URL' in message, 'the sentence names the setting'
    assert _KEY not in message, 'the sentence never carries the key'
    assert _REMOTE_HOST not in message, 'the sentence never carries the address'
    assert _ChatOpenAI.built == [], 'no client was built holding the key'


@pytest.mark.parametrize('url', ['http://localhost:1234/v1', 'http://127.0.0.1:8000/v1'])
def test_a_key_over_http_to_this_machine_reaches_the_client(monkeypatch, url):
    node = _node(monkeypatch, StandInServer({_TYPE: {'apikey': _KEY, 'url': url}}))

    node.beginGlobal()
    (llm,) = _ChatOpenAI.built
    node.endGlobal()

    assert llm.kwargs['api_key'] == _KEY
    assert llm.kwargs['base_url'] == url


def test_a_server_that_takes_no_key_may_be_another_machine_over_http(monkeypatch):
    url = f'http://{_REMOTE_HOST}:8000/v1'
    node = _node(monkeypatch, StandInServer({_TYPE: {'url': url}}))

    node.beginGlobal()
    (llm,) = _ChatOpenAI.built
    node.endGlobal()

    assert llm.kwargs['api_key'] == node_chat.KEYLESS_API_KEY
    assert llm.kwargs['base_url'] == url


def test_a_key_over_https_to_another_machine_reaches_the_client(monkeypatch):
    url = f'https://{_REMOTE_HOST}/v1'
    node = _node(monkeypatch, StandInServer({_TYPE: {'apikey': _KEY, 'url': url}}))

    node.beginGlobal()
    (llm,) = _ChatOpenAI.built
    node.endGlobal()

    assert llm.kwargs['api_key'] == _KEY
    assert llm.kwargs['base_url'] == url
