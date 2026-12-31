# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Token metering and ``<think>`` handling for the MiniMax driver.

``llm_minimax`` has no ``_chat`` of its own: its calls go through the shared chat, so
``LangChainAdapter.collect()`` meters them and the shared splitter takes its ``<think>``
blocks out of the answer. These tests pin the metering, the splitting on ``ask`` and on
the ``questions`` lane, and the error for a reply the output limit ended before any answer.

Run with::

    pytest nodes/test/llm_minimax/test_minimax_token_metrics.py -v
"""

import importlib.util
import os
import sys
import types
from typing import Any, Optional

import pytest

from ai.common.util import EmptyResponseError
from ai.web.metrics.metrics import metrics

_HERE = os.path.dirname(os.path.abspath(__file__))
_MOD_PATH = os.path.join(_HERE, '..', '..', 'src', 'nodes', 'llm_minimax', 'minimax.py')

_MODEL = 'MiniMax-M2'


def _load_node_module():
    """Load minimax.py standalone, stubbing the langchain_openai client."""
    saved = sys.modules.get('langchain_openai')
    stub = types.ModuleType('langchain_openai')
    stub.ChatOpenAI = type('ChatOpenAI', (), {'__init__': lambda self, **kw: None})
    sys.modules['langchain_openai'] = stub
    try:
        spec = importlib.util.spec_from_file_location('_llm_minimax_node', _MOD_PATH)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        if saved is None:
            sys.modules.pop('langchain_openai', None)
        else:
            sys.modules['langchain_openai'] = saved


_node = _load_node_module()


def setup_function(_):
    metrics._reset()


def _counters():
    return metrics._take_snapshot()['counters']


class _Result:
    def __init__(self, content: str, usage: Optional[dict], finish_reason: str = 'stop') -> None:
        self.content = content
        self.usage_metadata = usage
        self.response_metadata = {'finish_reason': finish_reason}


def _make_chat(content: Any, usage: Optional[dict], finish_reason: str = 'stop', reasoning: bool = False) -> Any:
    """A Chat whose ChatOpenAI answers ``content`` (or each of a list in turn), with no __init__ plumbing."""
    replies = list(content) if isinstance(content, list) else [content]

    class _LLM:
        model = _MODEL
        prompts: list = []

        def bind(self, **_call):
            return self

        def invoke(self, prompt, **_kwargs):
            self.prompts.append(prompt)
            return _Result(replies[min(len(self.prompts), len(replies)) - 1], usage, finish_reason)

    chat = _node.Chat.__new__(_node.Chat)
    llm = _LLM()
    # Built without __init__: its one call, and the client of its one endpoint
    chat._control_call = chat.resolve_call({'model': _MODEL, 'reasoning': reasoning})
    chat._llm_for = lambda: llm
    chat.getTokens = len
    chat.llm = llm
    return chat


def _stream_client(chunks: list) -> Any:
    """A raw openai client whose chat completion streams ``chunks``: (content, reasoning_content, finish_reason)."""
    from types import SimpleNamespace

    def create(**_kwargs):
        for content, reasoning, finish in chunks:
            delta = SimpleNamespace(content=content, reasoning_content=reasoning)
            yield SimpleNamespace(choices=[SimpleNamespace(delta=delta, finish_reason=finish)], usage=None)

    return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))


def test_chat_reports_the_usage_the_adapter_would_have():
    chat = _make_chat('answer', {'input_tokens': 90, 'output_tokens': 25})

    assert chat._chat('q') == 'answer'

    c = _counters()
    assert c['llm_input_tokens'] == 90
    assert c['llm_output_tokens'] == 25


def test_cached_input_is_split_off_the_fresh_input():
    """Same split the shared helper applies everywhere: the four counters stay disjoint."""
    usage = {'input_tokens': 1000, 'output_tokens': 10, 'input_token_details': {'cache_read': 700}}
    chat = _make_chat('answer', usage)

    chat._chat('q')

    c = _counters()
    assert c['llm_input_tokens'] == 300
    assert c['llm_cache_read_tokens'] == 700


def test_a_think_block_is_still_stripped_and_the_call_still_meters():
    """Metering must not disturb what the override exists to do."""
    chat = _make_chat('<think>weighing it up</think>the answer', {'input_tokens': 5, 'output_tokens': 2})

    assert chat._chat('q') == 'the answer'
    assert _counters()['llm_input_tokens'] == 5


def test_a_reply_cut_off_while_reasoning_on_the_questions_lane_is_an_error():
    """The lane streams: an unclosed <think> goes to the reasoning sink, never to the answer, and the limit is named."""
    chat = _make_chat('unused', None, reasoning=True)
    chat.raw_openai_client = lambda: _stream_client([('<think>still weig', None, None), ('hing it up', None, 'length')])
    chunks: list = []
    thinks: list = []

    with pytest.raises(EmptyResponseError, match='Custom model and raise its Output Tokens'):
        chat.chat_string('q', on_chunk=chunks.append, on_reasoning_chunk=thinks.append)
    assert chunks == []
    assert ''.join(thinks) == 'still weighing it up'


@pytest.mark.parametrize('path', ['questions lane', 'ask'])
def test_empty_content_ended_by_the_output_limit_is_an_error(path):
    """Current models put their thinking in reasoning_content: an empty content with length is the same failure."""
    chat = _make_chat('', None, finish_reason='length', reasoning=True)
    chat.raw_openai_client = lambda: _stream_client([(None, 'thinking', None), ('', None, 'length')])
    on_chunk = (lambda _t: None) if path == 'questions lane' else None

    with pytest.raises(EmptyResponseError, match='output limit'):
        chat.chat_string('q', on_chunk=on_chunk, on_reasoning_chunk=lambda _t: None)


def test_a_think_block_cut_off_on_ask_is_an_error_not_the_answer():
    chat = _make_chat('<think>still weighing it up', None, finish_reason='length')

    with pytest.raises(EmptyResponseError, match='ask for a shorter answer'):
        chat.chat_string('q')


def test_a_missing_closing_tag_is_not_blamed_on_the_output_limit():
    """The reply ended on its own (stop): no limit error, the JSON call is repaired as before."""
    from ai.common.schema import Question

    chat = _make_chat(['<think>listing the fields\n{"a": 1}', '{"a": 1}'], None, finish_reason='stop')
    question = Question(expectJson=True)
    question.addQuestion('fields?')

    assert chat.chat(question).getJson() == {'a': 1}
    assert len(chat.llm.prompts) == 2


def test_a_literal_think_tag_in_the_answer_is_kept():
    chat = _make_chat('<think>reasoning</think>\n\nThe opening tag is <think>.', None)

    assert chat.chat_string('q') == 'The opening tag is <think>.'


def test_no_usage_metadata_is_a_no_op():
    chat = _make_chat('answer', None)

    assert chat._chat('q') == 'answer'
    assert _counters() == {}


def test_a_corrupt_usage_count_never_costs_the_answer():
    """Metering is best-effort: a raise here would lose a response already paid for."""
    chat = _make_chat('answer', {'input_tokens': 'n/a', 'output_tokens': 5})

    assert chat._chat('q') == 'answer'
    assert _counters() == {}


def test_the_providers_finish_reason_is_the_answers_stop_reason():
    """A reply cut off at its output window ('length') comes back as one text item with stopReason max_tokens."""
    from ai.common.schema import Question

    chat = _make_chat('cut off', None)
    result = _Result('cut off', None)
    result.response_metadata = {'finish_reason': 'length'}
    llm = chat._llm_for()
    llm.invoke = lambda prompt, **_kwargs: result
    # The shared path counts the prompt's tokens with the model's tokenizer
    llm.get_num_tokens = lambda value: len(value.split())
    question = Question()
    question.addQuestion('q')

    answer = chat.chat(question)

    assert [(item.type, item.value) for item in answer.items()] == [('text', 'cut off')]
    assert answer.stopReason == 'max_tokens'
