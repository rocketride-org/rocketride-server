# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Integration: chat_string streams the LangChain path through the normalized adapter."""

import pytest

from ai.common.chat import ChatBase


class _Piece:
    def __init__(self, content, response_metadata=None):
        self.content = content
        self.response_metadata = response_metadata


class _FakeLLM:
    def __init__(self, pieces):
        self._pieces = pieces
        self.kwargs = None
        self.bound = None

    def bind(self, **kwargs):
        # The call's values (model, max_tokens); the request kwargs stay in self.kwargs
        self.bound = kwargs
        return self

    def stream(self, messages, **kwargs):
        self.kwargs = kwargs
        yield from self._pieces

    def invoke(self, messages, **kwargs):
        self.kwargs = kwargs
        return self._pieces[0]


class _Chat(ChatBase):
    # A chat whose model is config (a plain dict: no param flags), so its one
    # call shape is resolved at construction; wire only what chat_string reads.
    def __init__(self, llm):
        super().__init__('test', {'model': 'test-model', 'modelTotalTokens': 100000, 'modelOutputTokens': 4096}, {})
        self._llm = llm
        self._raw_client = None

    def getTokens(self, value):
        return len(value)


def test_streams_text_and_reasoning_via_adapter():
    llm = _FakeLLM(
        [
            _Piece([{'type': 'thinking', 'thinking': 'cot'}, {'type': 'text', 'text': 'the answer'}]),
        ]
    )
    chat = _Chat(llm)
    chunks, thinks, finishes = [], [], []

    result = chat.chat_string('hi', on_chunk=chunks.append, on_finish=finishes.append, on_reasoning_chunk=thinks.append)

    assert result == 'the answer'
    assert ''.join(chunks) == 'the answer'
    assert ''.join(thinks) == 'cot'


def test_stop_sequences_reach_the_model():
    from ai.common.llm_native_stream import STOP_SEQUENCES_VAR

    llm = _FakeLLM([_Piece('plain answer here')])
    chat = _Chat(llm)
    token = STOP_SEQUENCES_VAR.set(['\nObservation:'])
    try:
        chat.chat_string('hi', on_chunk=lambda t: None)
    finally:
        STOP_SEQUENCES_VAR.reset(token)
    assert llm.kwargs == {'stop': ['\nObservation:']}
    # The call's model and output window ride on the binding, not on the object
    assert llm.bound == {'model': 'test-model', 'max_tokens': 4096}


def test_chat_nonstreaming_invokes_via_adapter():
    # _chat drains via collect() → invoke() (a different mechanism than stream(), so the
    # streaming fallback can recover); content is normalized (thinking dropped) and stop passes.
    from ai.common.llm_native_stream import STOP_SEQUENCES_VAR

    llm = _FakeLLM([_Piece([{'type': 'thinking', 'thinking': 'x'}, {'type': 'text', 'text': 'plain answer'}])])
    chat = _Chat(llm)
    token = STOP_SEQUENCES_VAR.set(['\nObservation:'])
    try:
        assert chat._chat('q') == 'plain answer'
    finally:
        STOP_SEQUENCES_VAR.reset(token)
    assert llm.kwargs == {'stop': ['\nObservation:']}


def test_responses_no_text_falls_back_to_invoke():
    # response.failed with no text → the no-text guard raises → non-streaming invoke fallback.
    class _FailEvent:
        type = 'response.failed'

    class _Responses:
        def create(self, **kwargs):
            return iter([_FailEvent()])

    class _RawClient:
        responses = _Responses()

    chat = _Chat(_FakeLLM([_Piece('fallback answer')]))
    chat._raw_client = _RawClient()
    result = chat._chat_string_responses('q', on_chunk=lambda t: None, emitted={'any': False})
    assert result == 'fallback answer'


def _out_of_budget_chat():
    """A chat whose Responses stream ends at max_output_tokens with no text, and whose fallback answers."""

    class _Details:
        reason = 'max_output_tokens'

    class _Response:
        status = 'incomplete'
        incomplete_details = _Details()
        usage = None

    class _IncompleteEvent:
        type = 'response.incomplete'
        response = _Response()

    class _Responses:
        def create(self, **kwargs):
            return iter([_IncompleteEvent()])

    class _RawClient:
        responses = _Responses()

    llm = _FakeLLM([_Piece('fallback answer')])
    chat = _Chat(llm)
    chat._raw_client = _RawClient()
    return chat, llm


def test_responses_out_of_budget_json_call_does_not_pay_for_a_second_call():
    """For a JSON call, a reply cut off by max_output_tokens before any text gets no non-streaming retry.

    The fallback exists for a failed stream. Here the stream worked and the model ran out of
    budget; resending the same request with the same budget gets the same nothing, so
    ChatBase.chat gets '' and names the cause.
    """
    from ai.common.chat import _EXPECT_JSON_VAR

    chat, llm = _out_of_budget_chat()
    finishes = []
    token = _EXPECT_JSON_VAR.set(True)
    try:
        result = chat._chat_string_responses('q', on_finish=finishes.append, emitted={'any': False})
    finally:
        _EXPECT_JSON_VAR.reset(token)

    assert result == ''
    assert llm.kwargs is None, 'the fallback invoke ran'
    assert finishes == ['max_output_tokens']


def test_responses_out_of_budget_plain_call_keeps_the_fallback():
    """A plain-text call is unchanged: it still gets the fallback's answer."""
    chat, _ = _out_of_budget_chat()

    assert chat._chat_string_responses('q', emitted={'any': False}) == 'fallback answer'


class _ProviderDown(Exception):
    """What the chat's own map_exception makes of a provider failure, as a node's driver maps one."""


class _MappingChat(_Chat):
    """A chat whose driver maps a provider failure (``map_exception``), counting its non-streamed requests."""

    def __init__(self, llm):
        super().__init__(llm)
        self.invoked = 0
        self.retry_wait = lambda seconds: None

    def map_exception(self, error):
        return _ProviderDown(f'mapped {type(error).__name__}')

    def _chat(self, prompt):
        self.invoked += 1
        return super()._chat(prompt)


class _FailingStream(_FakeLLM):
    """A model whose stream yields ``pieces`` and then raises ``error``."""

    def __init__(self, pieces, error):
        super().__init__(pieces)
        self.error = error

    def stream(self, messages, **kwargs):
        yield from super().stream(messages, **kwargs)
        raise self.error


def test_a_stream_that_fails_after_its_first_text_raises_the_mapped_error_and_is_not_sent_again():
    """Text has reached the caller: the failure is the call's, through map_exception, with no second request."""
    import pytest

    chat = _MappingChat(_FailingStream([_Piece('The first words')], TimeoutError('read timed out')))
    chunks, finishes = [], []

    with pytest.raises(_ProviderDown, match='mapped TimeoutError'):
        chat.chat_string('hi', on_chunk=chunks.append, on_finish=finishes.append)

    # The adapter's tag parser holds a piece's tail back until the next one: the start reached the caller
    assert chunks and 'The first words'.startswith(''.join(chunks))
    assert finishes == ['error']
    assert chat.invoked == 0


def test_a_stream_that_fails_before_any_text_is_sent_again_without_streaming():
    """Nothing reached the caller: the request is sent again, non-streamed, as before."""
    chat = _MappingChat(_FailingStream([], TimeoutError('read timed out')))
    chat._llm.invoke = lambda messages, **kwargs: _Piece('the retried answer')
    chunks = []

    assert chat.chat_string('hi', on_chunk=chunks.append) == 'the retried answer'
    assert chunks == []
    assert chat.invoked == 1


def test_a_native_stream_that_fails_after_its_first_text_raises_the_mapped_error_and_is_not_sent_again():
    """A reasoning model of an OpenAI-compatible driver (its own handler): the same, through the native stream."""
    import pytest
    from types import SimpleNamespace

    def create(**kwargs):
        yield SimpleNamespace(
            usage=None,
            choices=[
                SimpleNamespace(
                    delta=SimpleNamespace(content='The first words', reasoning_content=None), finish_reason=None
                )
            ],
        )
        raise ConnectionError('connection reset by peer')

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))

    class _Compat(_MappingChat):
        def native_stream_key(self):
            return 'openai_compat_reasoning'

        def raw_openai_client(self):
            return client

    chat = _Compat(_FakeLLM([_Piece('a second answer')]))
    chunks, finishes = [], []

    with pytest.raises(_ProviderDown, match='mapped ConnectionError'):
        chat.chat_string('hi', on_chunk=chunks.append, on_finish=finishes.append)

    assert chunks == ['The first words']
    assert finishes == ['error']
    assert chat.invoked == 0 and chat._llm.kwargs is None


def test_a_responses_stream_that_fails_after_its_first_text_raises_the_mapped_error():
    """The OpenAI Responses path: text reached the caller, so the failure is the call's, through map_exception."""
    import pytest
    from types import SimpleNamespace

    def create(**kwargs):
        yield SimpleNamespace(type='response.output_text.delta', delta='The first words', response=None)
        raise ConnectionError('connection reset by peer')

    chat = _MappingChat(_FakeLLM([_Piece('a second answer')]))
    chat._raw_client = SimpleNamespace(responses=SimpleNamespace(create=create))
    chunks, finishes = [], []
    emitted = {'any': False}

    def on_chunk(text):
        emitted['any'] = True
        chunks.append(text)

    with pytest.raises(_ProviderDown, match='mapped ConnectionError'):
        chat._chat_string_responses('hi', on_chunk=on_chunk, on_finish=finishes.append, emitted=emitted)

    assert chunks == ['The first words']
    assert finishes == ['error']
    assert chat._llm.kwargs is None


def test_a_conversation_stream_that_fails_after_its_first_text_raises_the_mapped_error():
    """The turn and item path (``_converse``): text reached the caller, so the failure is mapped as its retry's would be."""
    import pytest

    # _converse streams real langchain messages; stand-ins for the two classes would prove nothing about it
    messages = pytest.importorskip(
        'langchain_core.messages',
        reason='langchain_core is not installed (a node dependency; the saas Server Tests job does not carry it)',
    )
    AIMessageChunk, HumanMessage = messages.AIMessageChunk, messages.HumanMessage

    pieces = [AIMessageChunk(content='The first words of it. '), AIMessageChunk(content='More')]
    chat = _MappingChat(_FailingStream(pieces, TimeoutError('read')))
    chunks = []

    with pytest.raises(_ProviderDown, match='mapped TimeoutError'):
        chat._converse(chat._llm, [HumanMessage(content='hi')], [], chunks.append, None)

    assert ''.join(chunks).startswith('The first words')
    assert chat._llm.kwargs is not None


def test_chat_marks_only_json_calls():
    """chat() publishes expectJson to the model path for exactly the duration of its calls."""
    from ai.common.chat import _EXPECT_JSON_VAR
    from ai.common.schema import Question

    seen = []

    class _Recording(_Chat):
        def chat_string(self, prompt, **kwargs):
            seen.append(_EXPECT_JSON_VAR.get())
            return '{"a": 1}'

    json_q, text_q = Question(expectJson=True), Question()
    json_q.addQuestion('x')
    text_q.addQuestion('x')
    chat = _Recording(_FakeLLM([_Piece('')]))
    chat.chat(json_q)
    chat.chat(text_q)

    assert seen == [True, False]
    assert _EXPECT_JSON_VAR.get() is False


def test_a_stream_the_output_limit_ended_before_any_text_fails_without_a_second_request():
    import pytest

    from ai.common.util import EmptyResponseError

    class _Counting(_FakeLLM):
        invoked = 0

        def invoke(self, messages, **kwargs):
            self.invoked += 1
            return super().invoke(messages, **kwargs)

    llm = _Counting([_Piece('<think>still thinking', {'finish_reason': 'length'})])
    chunks, finishes = [], []

    with pytest.raises(EmptyResponseError, match=r'modelOutputTokens \(now 4096\)'):
        _Chat(llm).chat_string('hi', on_chunk=chunks.append, on_finish=finishes.append)
    assert (chunks, finishes, llm.invoked) == ([], ['length'], 0)


def test_the_responses_fallback_reports_the_finish_reason_of_its_reply():
    class _FailEvent:
        type = 'response.failed'

    class _Responses:
        def create(self, **kwargs):
            return iter([_FailEvent()])

    class _RawClient:
        responses = _Responses()

    chat = _Chat(_FakeLLM([_Piece('', {'finish_reason': 'length'})]))
    chat._raw_client = _RawClient()
    finishes = []
    chat._chat_string_responses('q', on_chunk=lambda t: None, on_finish=finishes.append, emitted={'any': False})
    assert finishes == ['length']


class _Counted(_FakeLLM):
    requests = 0

    def stream(self, messages, **kwargs):
        self.requests += 1
        yield from super().stream(messages, **kwargs)

    def invoke(self, messages, **kwargs):
        self.requests += 1
        return super().invoke(messages, **kwargs)


def _ask(chat, mode):
    from ai.common.schema import Question

    if mode == 'stream':
        return chat.chat_string('hi', on_chunk=lambda t: None)
    if mode == 'text':
        return chat.chat_string('hi')
    question = Question(expectJson=True)
    question.addQuestion('x')
    return chat.chat(question)


# Claude and Bedrock Converse report the limit as finish_reason max_tokens; ChatBedrock (InvokeModel) only as stop_reason
@pytest.mark.parametrize('meta', [{'finish_reason': 'max_tokens'}, {'stop_reason': 'max_tokens'}])
@pytest.mark.parametrize('mode', ['text', 'stream', 'json'])
def test_a_reply_ended_on_max_tokens_fails_on_the_output_limit_after_one_request(meta, mode):
    from ai.common.util import EmptyResponseError

    llm = _Counted([_Piece([{'type': 'thinking', 'thinking': 'still thinking'}], meta)])
    with pytest.raises(EmptyResponseError, match='output limit'):
        _ask(_Chat(llm), mode)
    assert llm.requests == 1


@pytest.mark.parametrize('reason', ['content_filter', 'refusal'])
def test_a_refused_json_call_is_not_sent_again(reason):
    from ai.common.util import EmptyResponseError

    llm = _Counted([_Piece('', {'finish_reason': reason})])
    with pytest.raises(EmptyResponseError):
        _ask(_Chat(llm), 'json')
    assert llm.requests == 1
