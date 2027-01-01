# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Pins try_openai_compat_reasoning_stream: the OpenAI-compatible reasoning capture point.

Covers the three behaviours this handler adds and that no other test reached: the
``stream_options.include_usage`` injection, reading ``usage`` off the final chunk BEFORE
the empty-``choices`` guard skips it, and the ``prompt_tokens - cached_tokens`` split
(Chat Completions names it ``prompt_tokens_details.cached_tokens``, not the Responses
field). Plus the retry-without-the-flag path for an endpoint that 400s on it.
"""

from types import SimpleNamespace

import pytest

from ai.common.llm_native_stream import try_openai_compat_reasoning_stream
from ai.web.metrics.metrics import metrics


def setup_function(_):
    metrics._reset()


def _counters():
    return metrics._take_snapshot()['counters']


class _Delta:
    def __init__(self, content=None, reasoning_content=None):
        self.content = content
        self.reasoning_content = reasoning_content


class _Choice:
    def __init__(self, content=None, reasoning_content=None, finish_reason=None):
        self.delta = _Delta(content, reasoning_content)
        self.finish_reason = finish_reason


class _Chunk:
    def __init__(self, choices=(), usage=None):
        self.choices = list(choices)
        self.usage = usage


class _PromptDetails:
    def __init__(self, cached_tokens):
        self.cached_tokens = cached_tokens


class _Usage:
    def __init__(self, prompt_tokens, completion_tokens, cached=0):
        self.prompt_tokens = prompt_tokens
        self.completion_tokens = completion_tokens
        self.prompt_tokens_details = _PromptDetails(cached) if cached else None


class _Completions:
    """Fake ``client.chat.completions``. Records each create() call's kwargs; optionally
    raises (with a status_code) when asked with ``stream_options`` and serves a different
    chunk set on retry.
    """

    def __init__(self, chunks, *, raise_status=None, retry_chunks=None):
        self._chunks = chunks
        self._raise_status = raise_status
        self._retry_chunks = retry_chunks
        self.calls: list = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if self._raise_status is not None and 'stream_options' in kwargs:
            err = RuntimeError(f'{self._raise_status} stream error')
            err.status_code = self._raise_status
            raise err
        chunks = self._chunks if 'stream_options' in kwargs else (self._retry_chunks or self._chunks)
        return iter(chunks)


class _ChatNS:
    def __init__(self, completions):
        self.completions = completions


class _Client:
    def __init__(self, completions):
        self.chat = _ChatNS(completions)


class _Chat:
    def __init__(self, completions):
        self._raw_openai_client = _Client(completions)
        self.call = SimpleNamespace(model='deepseek-reasoner')

    def raw_openai_client(self):
        return self._raw_openai_client

    def call_kwargs(self):
        return {'model': self.call.model, 'max_tokens': 4096}


def _run(chat):
    text_out: list = []
    reasoning_out: list = []
    finish: list = []
    result = try_openai_compat_reasoning_stream(
        chat,
        'q',
        on_chunk=text_out.append,
        on_finish=finish.append,
        on_reasoning_chunk=reasoning_out.append,
    )
    return result, ''.join(text_out), ''.join(reasoning_out), finish


def test_streams_content_and_reasoning_and_asks_for_usage():
    comp = _Completions(
        [
            _Chunk([_Choice(reasoning_content='thinking')]),
            _Chunk([_Choice(content='Hello')]),
            _Chunk([_Choice(content=' world', finish_reason='stop')]),
            # Final usage-only chunk: choices is empty, so usage must be read before the guard.
            _Chunk(choices=[], usage=_Usage(prompt_tokens=90, completion_tokens=20, cached=30)),
        ]
    )
    result, text, reasoning, finish = _run(_Chat(comp))

    assert result == 'Hello world'
    assert text == 'Hello world'
    assert reasoning == 'thinking'
    assert finish == ['stop']
    # The usage flag was injected.
    assert comp.calls[0]['stream_options'] == {'include_usage': True}
    # And the prompt/cache split lands on the right counters (Chat Completions naming).
    c = _counters()
    assert c['llm_input_tokens'] == 60  # 90 prompt - 30 cached
    assert c['llm_output_tokens'] == 20
    assert c['llm_cache_read_tokens'] == 30


def test_a_stream_without_usage_reports_nothing():
    comp = _Completions(
        [
            _Chunk([_Choice(content='hi', finish_reason='stop')]),
        ]
    )
    result, text, _, _ = _run(_Chat(comp))

    assert result == 'hi'
    # No usage chunk -> the `if usage is not None` skip fires, nothing billed.
    assert _counters() == {}


@pytest.mark.parametrize('status', [400, 422])
def test_retries_without_stream_options_on_a_client_rejection(status):
    # 400 is the openai SDK's BadRequestError; vLLM's OpenAI-compatible server is FastAPI,
    # so it answers the same unknown-field rejection with 422. Both must retry — gating on
    # 400 alone left every such endpoint without token-by-token streaming.
    comp = _Completions(
        [],  # never served: the flagged call raises
        raise_status=status,
        retry_chunks=[_Chunk([_Choice(content='hi', finish_reason='stop')])],
    )
    result, text, _, finish = _run(_Chat(comp))

    # The stream survived on the retry.
    assert result == 'hi'
    assert text == 'hi'
    assert finish == ['stop']
    # First call carried the flag, retry dropped it.
    assert 'stream_options' in comp.calls[0]
    assert 'stream_options' not in comp.calls[1]
    # No usage without the flag: that endpoint goes unmetered.
    assert _counters() == {}


def test_does_not_retry_a_429():
    # A rate limit is not the flag rejection: don't retry without the flag (that would cost a
    # third+fourth provider round trip via the non-streaming fallback). Fall straight through.
    comp = _Completions([], raise_status=429)
    result, *_ = _run(_Chat(comp))

    assert result is None  # falls back to non-streaming, which meters itself
    assert len(comp.calls) == 1  # one attempt only — no retry_drain
    assert 'stream_options' in comp.calls[0]


def test_reasoning_only_stream_reports_usage_and_returns_empty_not_none():
    # A turn that spends its budget on reasoning (no content) is a real completion: the user
    # already watched the reasoning stream, so the empty answer is returned rather than
    # re-issuing the request behind their back.
    comp = _Completions(
        [
            _Chunk([_Choice(reasoning_content='thinking hard', finish_reason='length')]),
            _Chunk(choices=[], usage=_Usage(prompt_tokens=40, completion_tokens=100)),
        ]
    )
    result, text, reasoning, finish = _run(_Chat(comp))

    assert result == ''  # returned, NOT None -> no fallback, no double bill
    assert text == ''
    assert reasoning == 'thinking hard'
    assert finish == ['length']
    c = _counters()
    assert c['llm_input_tokens'] == 40
    assert c['llm_output_tokens'] == 100


def test_empty_stream_with_usage_still_falls_back_and_meters():
    # The case include_usage makes the common one: a proxy that strips delta.reasoning_content
    # hits max_tokens while reasoning, so nothing is emitted but the final usage chunk arrives.
    # There is nothing for the user to keep, so the handler must return None and let the caller
    # re-issue non-streaming — while this request, which the provider does bill, stays metered.
    comp = _Completions(
        [
            _Chunk([_Choice(finish_reason='length')]),
            _Chunk(choices=[], usage=_Usage(prompt_tokens=40, completion_tokens=100)),
        ]
    )
    result, text, reasoning, _ = _run(_Chat(comp))

    assert result is None  # falls back — an empty string would be served as the answer
    assert text == ''
    assert reasoning == ''
    c = _counters()
    assert c['llm_input_tokens'] == 40
    assert c['llm_output_tokens'] == 100


class _BreakingCompletions(_Completions):
    """A ``client.chat.completions`` whose stream serves its chunks and then fails, as a dropped connection does."""

    def __init__(self, chunks, error):
        super().__init__(chunks)
        self.error = error

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return self._serve()

    def _serve(self):
        yield from self._chunks
        raise self.error


def test_a_stream_that_fails_after_its_first_text_raises():
    """Text reached the caller: the failure is raised (chat_string maps it), not handed to a second request."""
    error = ConnectionError('connection reset by peer')
    comp = _BreakingCompletions([_Chunk([_Choice(content='The first words')])], error)

    with pytest.raises(ConnectionError) as raised:
        _run(_Chat(comp))

    assert raised.value is error
    assert len(comp.calls) == 1


def test_a_stream_that_fails_after_reasoning_alone_still_falls_back():
    """No text reached the caller, only reasoning: as before, None, and the caller's non-streaming path answers."""
    comp = _BreakingCompletions(
        [_Chunk([_Choice(reasoning_content='thinking')])], ConnectionError('connection reset by peer')
    )

    result, text, reasoning, finish = _run(_Chat(comp))

    assert result is None
    assert (text, reasoning, finish) == ('', 'thinking', [])
    assert len(comp.calls) == 1


def test_truly_empty_stream_falls_back():
    # No content, no reasoning, no usage: nothing to keep or meter, so fall back.
    comp = _Completions([_Chunk(choices=[])])
    result, *_ = _run(_Chat(comp))

    assert result is None


def test_a_think_block_in_content_goes_to_reasoning_not_the_answer():
    comp = _Completions(
        [
            _Chunk([_Choice(content='<thi')]),
            _Chunk([_Choice(content='nk>cot</think>\n\nans')]),
            _Chunk([_Choice(content='wer', finish_reason='stop')]),
        ]
    )
    result, text, reasoning, _ = _run(_Chat(comp))

    assert (result, text, reasoning) == ('answer', 'answer', 'cot')


def test_a_retry_keeps_nothing_the_failed_attempt_held_back():
    """'<th' may open a block, so it is held back; the attempt that held it fails, and the retry starts clean."""

    class _HoldsThenFails(_Completions):
        def create(self, **kwargs):
            self.calls.append(kwargs)
            if 'stream_options' in kwargs:

                def fail():
                    yield _Chunk([_Choice(content='<th')])
                    err = RuntimeError('400 stream_options')
                    err.status_code = 400
                    raise err

                return fail()
            return iter([_Chunk([_Choice(content='answer', finish_reason='stop')])])

    result, text, _, _ = _run(_Chat(_HoldsThenFails([])))

    assert (result, text) == ('answer', 'answer')
