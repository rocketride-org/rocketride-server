# MIT License
#
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""The model layer starts no further model call for a request whose run was stopped, and goes on for every other one."""

import pytest

from ai.common import chat as chat_module
from ai.common.chat import ChatBase
from ai.common.llm_adapter import LangChainAdapter
from ai.common.schema import Question
from ai.common.stopped_requests import STOPPED_TRACES, RequestStopped, refuse_stopped
from ai.web.metrics import metrics

from .test_chat_fallback import _Piece

# No other test's tree: the metrics book nothing to one that has ended in this process
TREE = 4_633_031


@pytest.fixture(autouse=True)
def request_of_this_thread():
    """This thread works for request tree ``TREE``."""
    STOPPED_TRACES.clear()
    before = metrics._set_current_trace(TREE)
    yield
    metrics._set_current_trace(before)
    STOPPED_TRACES.clear()


def _stop():
    STOPPED_TRACES.add(TREE)


def test_only_a_stopped_request_is_refused():
    refuse_stopped()
    STOPPED_TRACES.add(TREE + 1)
    refuse_stopped()
    _stop()
    with pytest.raises(RequestStopped):
        refuse_stopped()

    # Work that belongs to no request (a node global being built) is nobody's to refuse
    metrics._set_current_trace(None)
    refuse_stopped()


class _Model:
    """A model whose run is stopped while its first call waits, which then fails."""

    def __init__(self, error):
        self.calls, self.error = [], error

    def _answer(self, kind):
        self.calls.append(kind)
        if len(self.calls) == 1:
            _stop()
            raise self.error
        return _Piece('late answer')

    def invoke(self, *_, **__):
        return self._answer('invoke')

    def stream(self, *_, **__):
        yield self._answer('stream')


def _chat():
    return ChatBase('test', {'model': 'test-model', 'modelOutputTokens': 4096}, {})


def test_a_failed_call_is_not_repeated(monkeypatch):
    """Before: up to five attempts, each a call to the provider."""
    monkeypatch.setattr(chat_module.time, 'sleep', lambda _: None)
    chat, model = _chat(), _Model(ConnectionError('connection reset'))
    monkeypatch.setattr(chat, 'is_retryable_error', lambda error: True)
    with pytest.raises(RequestStopped):
        chat._with_retries(lambda: model.invoke())
    assert model.calls == ['invoke']


def test_a_stream_that_failed_is_not_followed_by_a_call_without_streaming(monkeypatch):
    model = _Model(RuntimeError('the stream broke'))
    with pytest.raises(RuntimeError, match='the stream broke'):
        list(LangChainAdapter(model).stream('hello'))
    with pytest.raises(RequestStopped):
        LangChainAdapter(model).collect('hello')
    assert model.calls == ['stream']


def test_a_stream_refused_for_an_option_is_not_asked_again():
    """The provider refuses ``stop``: the adapter would ask once more without it."""
    model = _Model(ValueError("unsupported_parameter: 'stop'"))
    with pytest.raises(ValueError, match='unsupported_parameter'):
        list(LangChainAdapter(model, stream_kwargs={'stop': ['END']}).stream('hello'))
    assert model.calls == ['stream']


def test_no_way_of_calling_a_model_is_tried_for_a_stopped_request():
    """A provider's own stream is another client, which asks nobody first: the call is refused before one is chosen."""
    _stop()
    with pytest.raises(RequestStopped):
        _chat().chat_string('hello', on_chunk=lambda text: None)


def test_an_answer_that_is_no_json_is_not_asked_for_again(monkeypatch):
    chat, asked = _chat(), []

    def _chat_once(prompt, *_, **__):
        asked.append(prompt)
        _stop()
        return 'no json'

    monkeypatch.setattr(chat, '_chat', _chat_once)
    monkeypatch.setattr(chat, 'getTokens', len)
    question = Question(expectJson=True)
    question.addQuestion('summarize this')
    with pytest.raises(RequestStopped):
        chat.chat(question)
    assert len(asked) == 1
