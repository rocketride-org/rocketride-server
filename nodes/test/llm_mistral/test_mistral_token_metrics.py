# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Token metering for the Mistral driver.

``llm_mistral`` overrides ``ChatBase._chat`` and calls the Mistral SDK directly, so it
never reaches ``LangChainAdapter``, the capture point that meters every other provider.
The usage read lives in the override, and these tests pin it, through the shared
``ChatBase.chat`` (its retry loop included) that builds the answer. The same chat
sends a question with an image through its own encoding (``reply_items``), pinned at
the end, as the SDK receives it.

The node is built with ``__new__`` so the tests never touch the engine ``Config`` /
Mistral SDK plumbing: only the chat path is under test.

Run with::

    pytest nodes/test/llm_mistral/test_mistral_token_metrics.py -v
"""

import importlib.util
import os
import sys
import types
from typing import Any, Optional

import pytest

from ai.web.metrics.metrics import metrics

_HERE = os.path.dirname(os.path.abspath(__file__))
_MOD_PATH = os.path.join(_HERE, '..', '..', 'src', 'nodes', 'llm_mistral', 'mistral.py')

_MODEL = 'mistral-large-4-0'


def _load_node_module():
    """Load mistral.py standalone, stubbing the Mistral SDK (both import layouts)."""
    names = ['mistralai', 'mistralai.client']
    saved = {name: sys.modules.get(name) for name in names}
    client_mod = types.ModuleType('mistralai.client')
    client_mod.Mistral = type('Mistral', (), {'__init__': lambda self, **kw: None})
    pkg = types.ModuleType('mistralai')
    pkg.Mistral = client_mod.Mistral
    pkg.client = client_mod
    sys.modules['mistralai'] = pkg
    sys.modules['mistralai.client'] = client_mod
    try:
        spec = importlib.util.spec_from_file_location('_llm_mistral_node', _MOD_PATH)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        for name in names:
            if saved[name] is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = saved[name]


_node = _load_node_module()


def setup_function(_):
    metrics._reset()


def _counters():
    return metrics._take_snapshot()['counters']


class _Usage:
    """``UsageInfo`` — every field is Optional in the SDK."""

    def __init__(self, prompt: Optional[int] = 0, completion: Optional[int] = 0) -> None:
        self.prompt_tokens = prompt
        self.completion_tokens = completion
        # The node never reads this; kept only so the double matches the SDK's shape.
        self.total_tokens = None


class _Response:
    def __init__(self, usage: Any, content: Any = 'answer') -> None:
        self.usage = usage
        self.choices = [type('_C', (), {'message': type('_M', (), {'content': content})()})()]


def _question() -> Any:
    """A text question, as the shared chat path reads one."""
    from ai.common.schema import Question

    question = Question()
    question.addQuestion('q')
    return question


def _make_chat(response: _Response, *, fail_times: int = 0) -> Any:
    """A Chat whose SDK answers after ``fail_times`` transient failures."""

    class _Completions:
        def __init__(self) -> None:
            self.calls = 0
            self.requests = []

        def complete(self, **kwargs):
            self.calls += 1
            self.requests.append(kwargs)
            if self.calls <= fail_times:
                # is_retryable_error (the node's _shouldRetry) matches on the message, not the type.
                raise RuntimeError('connection timed out')
            return response

    completions = _Completions()
    chat = _node.Chat.__new__(_node.Chat)
    chat._client = type('_Client', (), {'chat': completions})()
    # The node's name on its usage counters, as __init__ sets it from the provider name 'llm_mistral'
    chat.usage_provider = 'mistral'
    # Built without __init__: its one call, as a node whose model is config has
    chat._control_call = chat.resolve_call({'model': _MODEL, 'modelTotalTokens': 100000})
    chat._completions = completions
    # The shared retry loop waits seconds between attempts; the metering is what is under test
    chat.retry_wait = lambda _seconds: None
    return chat


def test_chat_reports_input_and_output():
    chat = _make_chat(_Response(_Usage(prompt=310, completion=90)))

    answer = chat.chat(_question())

    assert answer.getText() == 'answer'
    c = _counters()
    assert c['llm_input_tokens'] == 310
    assert c['llm_output_tokens'] == 90
    # The same counts per provider and model, for the request's own status
    assert c[f'llm.input:mistral:{_MODEL}'] == 310
    assert c[f'llm.output:mistral:{_MODEL}'] == 90
    # The SDK's UsageInfo carries no cache detail, so those counters stay absent.
    assert 'llm_cache_read_tokens' not in c
    assert 'llm_cache_creation_tokens' not in c


def test_only_the_attempt_that_answered_is_metered():
    """A retried turn must not bill the attempts that raised before returning usage."""
    chat = _make_chat(_Response(_Usage(prompt=12, completion=3)), fail_times=1)

    chat.chat(_question())

    assert chat._completions.calls == 2
    assert _counters()['llm_input_tokens'] == 12


def test_no_usage_on_the_response_is_a_no_op():
    chat = _make_chat(_Response(usage=None))

    assert chat.chat(_question()).getText() == 'answer'
    assert _counters() == {}


def test_none_counts_read_as_zero():
    """Both fields are Optional in the SDK; a None must not raise mid-turn."""
    chat = _make_chat(_Response(_Usage(prompt=None, completion=None)))

    assert chat.chat(_question()).getText() == 'answer'
    assert _counters() == {}


def test_a_turn_that_never_answers_meters_nothing():
    chat = _make_chat(_Response(_Usage(prompt=12, completion=3)), fail_times=99)

    with pytest.raises(Exception):
        chat.chat(_question())

    assert _counters() == {}


def test_a_corrupt_usage_count_never_costs_the_answer():
    """The retry loop reads any raise as a provider error: a metering failure would
    turn a paid, successful response into 'Mistral API error' for the user.
    """
    chat = _make_chat(_Response(_Usage(prompt='n/a', completion=5)))

    assert chat.chat(_question()).getText() == 'answer'
    assert _counters() == {}


def test_the_answer_is_built_by_the_shared_path_as_items():
    """The shared chat() builds the node's Answer: one text item with a stop reason."""
    chat = _make_chat(_Response(_Usage(prompt=1, completion=1)))

    answer = chat.chat(_question())

    assert [(item.type, item.value) for item in answer.items()] == [('text', 'answer')]
    assert answer.stopReason is not None and answer.error is None


def test_a_reply_in_chunks_answers_with_its_text_chunks_only():
    """A reasoning model replies in chunks: the text chunks are the answer, its thinking is not."""
    chunks = [
        types.SimpleNamespace(type='thinking', thinking=[types.SimpleNamespace(text='let me think')]),
        types.SimpleNamespace(type='text', text='the '),
        types.SimpleNamespace(type='text', text='answer'),
    ]
    chat = _make_chat(_Response(_Usage(prompt=1, completion=1), content=chunks))

    assert chat.chat(_question()).getText() == 'the answer'


def test_the_replys_finish_reason_is_the_answers_stop_reason():
    """A reply cut off at its output window ('length') is answered with stopReason max_tokens."""
    response = _Response(_Usage(prompt=1, completion=1), content='cut off')
    response.choices[0].finish_reason = 'length'
    chat = _make_chat(response)

    answer = chat.chat(_question())

    assert answer.getText() == 'cut off'
    assert answer.stopReason == 'max_tokens'


# ---------------------------------------------------------------------------
# A question with an image: Mistral's own encoding
# ---------------------------------------------------------------------------

#: The image's bytes, as the caller uploaded them to its .tmp
_PNG = b'\x89PNG\r\n\x1a\n' + bytes(range(32))


def _picture_question() -> Any:
    """A question with an image, given by its path in the caller's .tmp."""
    from ai.common.schema import ImageItem, MediaValue, Question

    question = Question()
    question.addQuestion('What is in this picture?')
    question.addItem(ImageItem(value=MediaValue(mimeType='image/png', path='.tmp/2026-12/cat.png')))
    return question


def _taking_images(chat: Any) -> Any:
    """The chat with its model's branch constant saying it takes images (``mediaInput``)."""
    chat._control_call = chat.resolve_call({'model': _MODEL, 'modelTotalTokens': 100000, 'mediaInput': ['image']})
    return chat


def test_an_image_is_sent_as_mistrals_base64_data_url_chunk_read_once():
    import base64

    from ai.common.llm_tools import MEDIA_READER_VAR

    response = _Response(_Usage(prompt=40, completion=4), content='A cat.')
    response.choices[0].finish_reason = 'model_length'
    chat = _taking_images(_make_chat(response))
    reads = []

    def read(value, max_size):
        reads.append((value.path, max_size))
        return _PNG

    token = MEDIA_READER_VAR.set(read)
    try:
        answer = chat.chat(_picture_question())
    finally:
        MEDIA_READER_VAR.reset(token)

    (request,) = chat._completions.requests
    assert request['model'] == _MODEL
    assert request['messages'][-1] == {
        'role': 'user',
        'content': [
            {'type': 'text', 'text': 'What is in this picture?'},
            {'type': 'image_url', 'image_url': f'data:image/png;base64,{base64.b64encode(_PNG).decode("ascii")}'},
        ],
    }
    assert reads == [('.tmp/2026-12/cat.png', 16 * 1024 * 1024)]
    assert (answer.getText(), answer.stopReason) == ('A cat.', 'max_tokens')
    assert _counters()['llm_input_tokens'] == 40


def test_an_image_to_a_model_that_takes_none_is_refused_with_nothing_sent():
    from ai.common.llm_tools import MediaInputUnsupported

    chat = _make_chat(_Response(_Usage(prompt=1, completion=1)))

    with pytest.raises(MediaInputUnsupported, match=f"'{_MODEL}' does not take image"):
        chat.chat(_picture_question())

    assert chat._completions.requests == []
