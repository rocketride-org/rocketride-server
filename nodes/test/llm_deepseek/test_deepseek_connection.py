# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The node's DeepSeek connection: fetched once in beginGlobal, its key on the client, the client closed at the end.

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

from llm_deepseek import IGlobal as node_global  # noqa: E402
from llm_deepseek import deepseek as node_chat  # noqa: E402

_LOGICAL_TYPE = 'rocketride.llm_deepseek'
_TYPE = 'deepseek'
_CONFIG = {'model': 'deepseek-chat'}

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
    node = _node(monkeypatch, StandInServer({_TYPE: {'apikey': _KEY}}, scopes={_TYPE: {'model': '*'}}))
    monkeypatch.setattr(node_chat, 'ChatOpenAI', _FailingChatOpenAI)

    with pytest.raises(RuntimeError, match='could not be built'):
        node.beginGlobal()

    (llm,) = _ChatOpenAI.built
    assert llm.kwargs['http_client'].is_closed, 'the failed start left its client open'
    assert llm.kwargs['http_async_client'].is_closed, 'the failed start left its async client open'


def test_a_turn_sends_the_reasoning_back_and_its_output_limit():
    """DeepSeek refuses tools when an earlier reply lacks ``reasoning_content``, and reads only ``max_tokens``."""
    pytest.importorskip('langchain_openai.chat_models.base')
    from langchain_core.messages import AIMessage, AIMessageChunk

    llm = node_chat._TurnChatOpenAI(model='deepseek-flash', api_key=_KEY, base_url=node_chat.DEEPSEEK_URL)
    chunks = [
        llm._convert_chunk_to_generation_chunk({'choices': [{'delta': delta}]}, AIMessageChunk, None).message
        for delta in (
            {'role': 'assistant', 'content': None, 'reasoning_content': ''},
            {'reasoning_content': 'I '},
            {'reasoning_content': 'think'},
            {'content': 'Hi'},
        )
    ]
    reply = chunks[0] + chunks[1] + chunks[2] + chunks[3]

    sent = llm._get_request_payload(
        [AIMessage(content=reply.content), AIMessage(content='thinking was off')], max_tokens=9000
    )

    assert [m['reasoning_content'] for m in sent['messages']] == ['I think', '']
    assert sent['max_tokens'] == 9000 and 'max_completion_tokens' not in sent
    assert sent['temperature'] == 0, 'without tools (an image question) it is sent at 0, as a text call is'
    assert 'temperature' not in llm._get_request_payload('Hi', tools=[{'type': 'function'}])


def test_reasoning_effort_none_turns_thinking_off_and_any_other_is_passed_through():
    chat = node_chat.Chat.__new__(node_chat.Chat)
    settings = {'model': 'deepseek-flash', 'modelTotalTokens': 128000, 'modelOutputTokens': 4096}

    chat._control_call = chat.resolve_call({**settings, 'reasoning_effort': 'none'})
    off = chat.call_kwargs()
    assert off['extra_body'] == {'thinking': {'type': 'disabled'}} and 'reasoning_effort' not in off

    chat._control_call = chat.resolve_call({**settings, 'reasoning_effort': 'high'})
    passed = chat.call_kwargs()
    assert passed['reasoning_effort'] == 'high' and 'extra_body' not in passed
