# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""A failure our own code explains reaches the caller in its own sentence; a provider's raw error only by its type.

``ExplainedError`` is the one type for a failed call whose message is our sentence, written
for the person calling: ``LLMBase.writeQuestions`` answers it with its code and the sentence
as written. ``EmptyResponseError`` and ``ThinkTruncatedError`` are two of them. Any other
exception is answered ``provider_error`` with its type alone, as its text is the provider's
and can hold request ids, organization names or an echo of the key.
"""

import contextlib

import httpx
import pytest

from ai.common.chat import JSON_ATTEMPTS, ChatBase, ChatCall
from ai.common.llm_base import LLMBase
from ai.common.provider_errors import first_use_error
from ai.common.schema import Question
from ai.common.util import EmptyResponseError, ExplainedError, ThinkTruncatedError

openai = pytest.importorskip('openai')

#: What a provider's error body holds that must reach no answer: part of the key, a request id, an organization.
MASKED = 'sk-abc***xyz'
REQUEST_ID = 'req_7f3a9c2e'
ORGANIZATION = 'Acme Holdings'

FIX = 'check the connection chosen for this node in Agent Connections'


def _status(status, words):
    """The error the openai SDK makes of an answer whose body carries ``words``, a request id and an organization."""
    request = httpx.Request('POST', 'https://api.provider.example/v1/chat/completions')
    message = f'{words} (request {REQUEST_ID}, organization {ORGANIZATION})'
    response = httpx.Response(status, request=request, json={'error': {'message': message}})
    client = openai.OpenAI(api_key='sk-test-placeholder', base_url='http://127.0.0.1:9/v1')
    return client._make_status_error_from_response(response)


class _Failing:
    """A node's chat whose every call fails as the shared retry loop raises: the node's ``map_exception`` of ``raw``."""

    supports_tools = False

    def __init__(self, raw):
        self.raw = raw

    def resolve_call(self, settings):
        return ChatCall(settings=settings, model='test-model', total_tokens=1, output_tokens=1, reasoning=False)

    @contextlib.contextmanager
    def calling(self, call):
        yield call

    def chat(self, question, on_chunk=None, on_finish=None, on_reasoning_chunk=None):
        try:
            raise self.raw
        except Exception as e:
            raise first_use_error(e, 'Test Node', 'Test Service') or e


class _Inner:
    """The instance a node writes its answers to."""

    def __init__(self):
        self.written = []

    def writeAnswers(self, answer):
        self.written.append(answer)

    def sendSSE(self, *args, **kwargs):
        pass


def _answer(raw):
    """The answer LLMBase writes for a plain question whose call fails with ``raw``."""
    cls = type('Node', (LLMBase,), {'IGlobal': type('G', (), {'_chat': _Failing(raw)})(), 'settings': {}})
    node = cls.__new__(cls)
    node.instance = _Inner()
    question = Question()
    question.addQuestion('Say hello.')
    node.writeQuestions(question)
    (answer,) = node.instance.written
    return answer


def _shows_nothing_of_the_provider(text):
    return [part for part in (MASKED, REQUEST_ID, ORGANIZATION, 'provider.example') if part in text] == []


def test_a_refused_key_is_answered_with_its_sentence_and_not_the_key_it_echoed():
    answer = _answer(_status(401, f'Incorrect API key provided: {MASKED}'))

    assert (answer.error.code, answer.error.message) == (
        'provider_error',
        f'Test Node: Test Service refused the key: {FIX}',
    )
    assert _shows_nothing_of_the_provider(answer.error.message)
    assert answer.items() == [] and answer.stopReason is None


def test_a_rate_limit_is_answered_with_its_sentence():
    answer = _answer(_status(429, 'Your balance is exhausted'))

    assert (answer.error.code, answer.error.message) == (
        'provider_error',
        'Test Node: Test Service is limiting requests (rate limit): try again later, or check the '
        "account's quota and balance; the run log holds its message",
    )
    assert _shows_nothing_of_the_provider(answer.error.message)


def test_a_missing_model_is_answered_with_its_sentence():
    answer = _answer(_status(404, 'Model glm-9 not found'))

    assert answer.error.message == "Test Node: the model does not exist at Test Service: check the node's Model"
    assert _shows_nothing_of_the_provider(answer.error.message)


def test_a_raw_provider_error_is_answered_with_its_type_alone():
    answer = _answer(RuntimeError(f'upstream refused {MASKED} for {ORGANIZATION}, {REQUEST_ID}'))

    assert (answer.error.code, answer.error.message) == (
        'provider_error',
        'the model provider call failed (RuntimeError)',
    )


def test_the_code_of_an_explained_error_is_the_answers():
    refused = _answer(ExplainedError('Node: the Region names no profile: check the Region.', code='invalid_request'))
    failed = _answer(ExplainedError('Node: the provider failed: try again.'))

    assert (refused.error.code, refused.error.message) == (
        'invalid_request',
        'Node: the Region names no profile: check the Region.',
    )
    assert (failed.error.code, failed.error.message) == ('provider_error', 'Node: the provider failed: try again.')


def test_a_reply_that_never_reads_as_json_is_answered_with_our_sentence_and_none_of_it():
    """The repair loop's last failure (``ChatBase._json_reply``) is our sentence; the reply it could not read is not in it."""
    chat = ChatBase('test', {'model': 'test-model', 'modelOutputTokens': 4096}, {})
    chat.chat_string = lambda _prompt, **_kwargs: 'Sure! Here is my plan for Acme Holdings.'
    question = Question(expectJson=True)
    question.addQuestion('Plan it.')
    with pytest.raises(ValueError) as raised:
        chat.chat(question)

    answer = _answer(raised.value)

    assert (answer.error.code, answer.error.message) == (
        'provider_error',
        f"the model's reply could not be read as JSON after {JSON_ATTEMPTS} attempts",
    )
    assert _shows_nothing_of_the_provider(answer.error.message) and 'Sure' not in answer.error.message


@pytest.mark.parametrize('kind', [EmptyResponseError, ThinkTruncatedError])
def test_a_reply_with_no_answer_in_it_is_an_explained_provider_error(kind):
    answer = _answer(kind('model returned no text: raise modelOutputTokens'))

    assert issubclass(kind, ExplainedError) and issubclass(kind, ValueError)
    assert (answer.error.code, answer.error.message) == (
        'provider_error',
        'model returned no text: raise modelOutputTokens',
    )
