# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Pins NativeAnthropicAdapter: native Messages stream → Events, same payload path."""

from types import SimpleNamespace

import pytest

from ai.common.llm_adapter import Event
from ai.common.llm_native_stream import (
    NativeAnthropicAdapter,
    build_anthropic_thinking_kwargs,
    try_anthropic_native_chat_stream,
)
from ai.web.metrics.metrics import metrics


class _Delta:
    def __init__(self, type, thinking='', text='', stop_reason=None):
        self.type = type
        self.thinking = thinking
        self.text = text
        self.stop_reason = stop_reason


class _RawEvent:
    def __init__(self, type, delta=None):
        self.type = type
        self.delta = delta


class _Messages:
    def __init__(self, events):
        self._events = events
        self.seen = None

    def create(self, **kwargs):
        self.seen = kwargs
        return iter(self._events)


class _Client:
    def __init__(self, events):
        self.messages = _Messages(events)


class _LLM:
    def __init__(self, payload, client):
        self._payload = payload
        self._client = client

    def _get_request_payload(self, prompt, stop=None, stream=False, **kwargs):
        # The call's values (model, max_tokens) merge over the object's own, as ChatAnthropic's do
        return {**self._payload, **kwargs, 'messages': [{'role': 'user', 'content': prompt}]}


class _Chat:
    """The chat surface the adapter reads: the call, its request values, its object, its thinking."""

    def __init__(self, llm, thinking_mode=None, call_kwargs=None):
        self._llm = llm
        self._thinking = thinking_mode or {}
        self._call_kwargs = call_kwargs or {}
        self.call = SimpleNamespace(model=self._call_kwargs.get('model') or llm._payload.get('model'))

    def _llm_for(self):
        return self._llm

    def call_kwargs(self):
        return dict(self._call_kwargs)

    def thinking_kwargs(self):
        return dict(self._thinking)


#: A thinking call: the native handler serves only those
_THINKING = {'thinking': {'type': 'adaptive', 'display': 'summarized'}}


def _chat_with(events, payload=None):
    return _Chat(_LLM(payload or {'model': 'claude-sonnet-4-6', 'max_tokens': 1000}, _Client(events)), _THINKING)


def test_native_adapter_yields_events_and_maps_finish():
    events = [
        _RawEvent('content_block_delta', _Delta('thinking_delta', thinking='cot')),
        _RawEvent('content_block_delta', _Delta('text_delta', text='answer')),
        _RawEvent('message_delta', _Delta('message_delta', stop_reason='end_turn')),
    ]
    adapter = NativeAnthropicAdapter(_chat_with(events))
    out = list(adapter.stream('q'))

    assert Event('thinking', 'cot') in out
    assert Event('text', 'answer') in out
    assert out[-1].type == 'done'
    assert out[-1].items == [{'role': 'assistant', 'content': 'answer'}]
    assert adapter.finish_reason == 'stop'


def test_handler_drives_adapter_and_reports_finish():
    events = [
        _RawEvent('content_block_delta', _Delta('text_delta', text='hi')),
        _RawEvent('message_delta', _Delta('message_delta', stop_reason='max_tokens')),
    ]
    finishes = []
    text = try_anthropic_native_chat_stream(
        _chat_with(events), 'q', on_chunk=lambda t: None, on_finish=finishes.append, on_reasoning_chunk=lambda t: None
    )
    assert text == 'hi'
    assert finishes == ['length']  # max_tokens → length


def test_thinking_mode_injected_into_payload_per_call():
    client = _Client([_RawEvent('content_block_delta', _Delta('text_delta', text='ok'))])
    chat = _Chat(
        _LLM({'model': 'claude-sonnet-4-6', 'max_tokens': 1000}, client),
        thinking_mode={'thinking': {'type': 'adaptive', 'display': 'summarized'}},
    )
    list(NativeAnthropicAdapter(chat).stream('q'))
    assert client.messages.seen['thinking'] == {'type': 'adaptive', 'display': 'summarized'}


def test_no_thinking_in_payload_when_mode_empty():
    client = _Client([_RawEvent('content_block_delta', _Delta('text_delta', text='ok'))])
    chat = _Chat(_LLM({'model': 'm', 'max_tokens': 10}, client))  # no thinking mode
    list(NativeAnthropicAdapter(chat).stream('q'))
    assert 'thinking' not in client.messages.seen


def test_the_request_carries_the_calls_model_and_window():
    """The object is built from the environment; the model and max_tokens are the call's."""
    client = _Client([_RawEvent('content_block_delta', _Delta('text_delta', text='ok'))])
    llm = _LLM({'model': 'model-is-bound-per-call', 'max_tokens': 1024}, client)
    chat = _Chat(llm, call_kwargs={'model': 'claude-opus-4-1', 'max_tokens': 32000})
    list(NativeAnthropicAdapter(chat).stream('q'))
    assert client.messages.seen['model'] == 'claude-opus-4-1'
    assert client.messages.seen['max_tokens'] == 32000


def test_the_handler_declines_a_call_without_thinking():
    """A call that does not think goes the LangChain way: the native handler returns None."""
    client = _Client([_RawEvent('content_block_delta', _Delta('text_delta', text='ok'))])
    chat = _Chat(_LLM({'model': 'm', 'max_tokens': 10}, client))
    assert (
        try_anthropic_native_chat_stream(chat, 'q', on_chunk=lambda t: None, on_finish=None, on_reasoning_chunk=None)
        is None
    )
    assert client.messages.seen is None


def _breaking_chat(events, error):
    """A thinking call whose Messages stream sends ``events`` and then fails, as a dropped connection does."""

    def create(**_kwargs):
        yield from events
        raise error

    chat = _chat_with([])
    chat._llm._client.messages.create = create
    return chat


def test_the_handler_raises_a_failure_after_its_first_text():
    """Text reached the caller: the failure is raised (chat_string maps it), not handed to the LangChain path."""
    error = ConnectionError('connection reset by peer')
    chat = _breaking_chat([_RawEvent('content_block_delta', _Delta('text_delta', text='The first words'))], error)
    chunks, finishes = [], []

    with pytest.raises(ConnectionError) as raised:
        try_anthropic_native_chat_stream(
            chat, 'q', on_chunk=chunks.append, on_finish=finishes.append, on_reasoning_chunk=lambda t: None
        )

    assert raised.value is error
    assert ''.join(chunks).startswith('The first')
    assert finishes == []


def test_the_handler_falls_back_on_a_failure_after_reasoning_alone():
    """No text reached the caller, only thinking: as before, None, and chat_string's LangChain path answers."""
    chat = _breaking_chat(
        [_RawEvent('content_block_delta', _Delta('thinking_delta', thinking='cot'))],
        ConnectionError('connection reset by peer'),
    )
    thinks = []

    result = try_anthropic_native_chat_stream(
        chat, 'q', on_chunk=lambda t: None, on_finish=None, on_reasoning_chunk=thinks.append
    )

    assert result is None
    assert ''.join(thinks) == 'cot'


def test_haiku_45_gets_extended_thinking():
    kw = build_anthropic_thinking_kwargs('claude-haiku-4-5', 8192)
    assert kw.get('thinking', {}).get('type') == 'enabled'
    assert kw['thinking']['budget_tokens'] >= 1024


def test_legacy_claude3_haiku_has_no_thinking():
    assert build_anthropic_thinking_kwargs('claude-3-haiku', 8192) == {}


def test_reports_usage_even_when_stream_raises_midway():
    """A mid-stream failure must still record the usage already reported by the provider."""
    metrics._reset()

    class _Usage:
        input_tokens = 50
        cache_creation_input_tokens = 5
        cache_read_input_tokens = 8

    class _Msg:
        usage = _Usage()

    class _MsgStart:
        type = 'message_start'
        message = _Msg()

    def _raising_create(**_kwargs):
        def gen():
            yield _MsgStart()
            raise RuntimeError('stream broke mid-way')

        return gen()

    client = _Client([])
    client.messages.create = _raising_create
    adapter = NativeAnthropicAdapter(_Chat(_LLM({'model': 'm', 'max_tokens': 10}, client)))

    with pytest.raises(RuntimeError):
        list(adapter.stream('q'))

    counters = metrics._take_snapshot()['counters']
    assert counters.get('llm_input_tokens') == 50
    assert counters.get('llm_cache_creation_tokens') == 5
    assert counters.get('llm_cache_read_tokens') == 8
