# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Token metering for the Perplexity driver.

``llm_perplexity`` takes the shared path: ``ChatBase.chat`` builds the answer, and its
``_chat`` sends the prompt through ``LangChainAdapter.collect``, the capture point that
meters every provider. The node's own retry rule (``is_retryable_error``) and wording
(``map_exception``) are used by the shared retry loop. These tests pin the metering
on that path.

The node is built with ``__new__`` so the tests never touch the engine ``Config`` /
``ChatOpenAI`` plumbing: only the chat path is under test.

Run with::

    pytest nodes/test/llm_perplexity/test_perplexity_token_metrics.py -v
"""

import importlib.util
import os
import sys
import types
from typing import Any, Optional

import pytest

from ai.web.metrics.metrics import metrics

_HERE = os.path.dirname(os.path.abspath(__file__))
_MOD_PATH = os.path.join(_HERE, '..', '..', 'src', 'nodes', 'llm_perplexity', 'perplexity.py')

_MODEL = 'sonar-pro'


def _load_node_module():
    """Load perplexity.py standalone, stubbing the langchain_openai client."""
    saved = sys.modules.get('langchain_openai')
    stub = types.ModuleType('langchain_openai')
    stub.ChatOpenAI = type('ChatOpenAI', (), {'__init__': lambda self, **kw: None})
    sys.modules['langchain_openai'] = stub
    try:
        spec = importlib.util.spec_from_file_location('_llm_perplexity_node', _MOD_PATH)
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
    def __init__(self, content: str, usage: Optional[dict]) -> None:
        self.content = content
        self.usage_metadata = usage


def _question() -> Any:
    """A text question, as the shared chat path reads one."""
    from ai.common.schema import Question

    question = Question()
    question.addQuestion('q')
    return question


def _make_chat(usage: Optional[dict], *, fail_times: int = 0) -> Any:
    """A Chat whose ChatOpenAI answers after ``fail_times`` transient failures."""

    class _LLM:
        model = _MODEL

        def __init__(self) -> None:
            self.calls = 0

        def bind(self, **_call):
            return self

        def invoke(self, prompt, **_kwargs):
            self.calls += 1
            if self.calls <= fail_times:
                # is_retryable_error (the node's _shouldRetry) matches on the message, not the type.
                raise TimeoutError('connection timed out')
            return _Result('answer', usage)

    chat = _node.Chat.__new__(_node.Chat)
    chat._llm = _LLM()
    # Built without __init__: its one call, as a node whose model is config has
    chat._control_call = chat.resolve_call({'model': _MODEL, 'modelTotalTokens': 100000})
    # The shared retry loop waits seconds between attempts; the metering is what is under test
    chat.retry_wait = lambda _seconds: None
    return chat


def test_chat_reports_the_usage_the_adapter_would_have():
    chat = _make_chat({'input_tokens': 240, 'output_tokens': 60})

    answer = chat.chat(_question())

    assert answer.getText() == 'answer'
    c = _counters()
    assert c['llm_input_tokens'] == 240
    assert c['llm_output_tokens'] == 60


def test_cached_input_is_split_off_the_fresh_input():
    """Same split the shared helper applies everywhere: the four counters stay disjoint."""
    usage = {'input_tokens': 500, 'output_tokens': 20, 'input_token_details': {'cache_read': 400}}
    chat = _make_chat(usage)

    chat.chat(_question())

    c = _counters()
    assert c['llm_input_tokens'] == 100
    assert c['llm_cache_read_tokens'] == 400


def test_only_the_attempt_that_answered_is_metered():
    """A retried turn must not bill the attempts that raised before returning usage."""
    chat = _make_chat({'input_tokens': 10, 'output_tokens': 5}, fail_times=1)

    chat.chat(_question())

    assert chat._llm.calls == 2
    assert _counters()['llm_input_tokens'] == 10


def test_no_usage_metadata_is_a_no_op():
    chat = _make_chat(None)

    assert chat.chat(_question()).getText() == 'answer'
    assert _counters() == {}


def test_a_turn_that_never_answers_meters_nothing():
    chat = _make_chat({'input_tokens': 10, 'output_tokens': 5}, fail_times=99)

    with pytest.raises(Exception):
        chat.chat(_question())

    assert _counters() == {}


def test_a_corrupt_usage_count_never_costs_the_answer():
    """The retry loop reads any raise as a provider error: a metering failure would
    turn a paid, successful response into 'Perplexity API error' for the user.
    """
    chat = _make_chat({'input_tokens': 'n/a', 'output_tokens': 5})

    assert chat.chat(_question()).getText() == 'answer'
    assert _counters() == {}


def test_the_answer_is_built_by_the_shared_path_as_items():
    """The shared chat() builds the node's Answer: one text item with a stop reason."""
    chat = _make_chat({'input_tokens': 1, 'output_tokens': 1})

    answer = chat.chat(_question())

    assert [(item.type, item.value) for item in answer.items()] == [('text', 'answer')]
    assert answer.stopReason is not None and answer.error is None


def test_a_call_that_never_answers_raises_the_nodes_own_sentence():
    """The shared retry loop raises the node's wording (map_exception), not the provider's raw error."""
    chat = _make_chat({'input_tokens': 1, 'output_tokens': 1}, fail_times=99)

    with pytest.raises(Exception) as raised:
        chat.chat(_question())

    assert str(raised.value).startswith('Request timed out.'), str(raised.value)


def test_a_stream_that_fails_after_its_first_text_raises_the_nodes_own_sentence_and_is_not_sent_again():
    """Streamed, as the node's writeQuestions asks: text reached the caller, then the connection dropped.

    The call raises the node's wording (map_exception), which writeQuestions makes the Answer's
    error, and the request is not sent again non-streamed on top of the text already out.
    """
    from ai.common.util import ExplainedError

    chat = _make_chat({'input_tokens': 1, 'output_tokens': 1})

    def stream(prompt, **_kwargs):
        yield _Result('The first words of the answer. ', None)
        yield _Result('More', None)
        raise TimeoutError('connection timed out')

    chat._llm.stream = stream
    chunks = []

    with pytest.raises(ExplainedError) as raised:
        chat.chat(_question(), on_chunk=chunks.append)

    assert str(raised.value).startswith('Request timed out.'), str(raised.value)
    assert ''.join(chunks).startswith('The first words')
    assert chat._llm.calls == 0
