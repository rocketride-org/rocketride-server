# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Each LLM node's own sentence for a failed call reaches the caller as the answer's error, and nothing of the provider's.

A node words a failure it can classify (a refused key, a rate limit, a model it lacks, ...)
in a sentence of its own, an ``ExplainedError``: ``LLMBase.writeQuestions`` answers it with
its code and that sentence as written. The provider's raw error, whose body can echo the key
and holds request ids and organization names, never reaches the answer; an error the node
does not classify is answered with its exception type alone.

Each case drives the node's real retry rule and wording through the shared retry loop
(``ChatBase._with_retries``) and ``LLMBase.writeQuestions``, as the engine does. The driver
is built with ``__new__``: only the failure path is under test, and nothing is sent.
"""

import contextlib
import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from ai.common.chat import ChatCall
from ai.common.llm_base import LLMBase
from ai.common.schema import Question

openai = pytest.importorskip('openai')

NODES = Path(__file__).resolve().parents[1] / 'src' / 'nodes'

#: What a provider's error body holds that must reach no answer: part of the key, a request id, an organization.
MASKED = 'sk-abc***xyz'
REQUEST_ID = 'req_7f3a9c2e'
ORGANIZATION = 'Acme Holdings'

#: Where a refused key is fixed, as the shared sentence names it.
FIX = 'check the connection chosen for this node in Agent Connections'

#: Where a sentence sends the person for the provider's words.
SEE_THE_LOG = 'the run log holds its message'

REQUEST = httpx.Request('POST', 'https://api.provider.example/v1/chat/completions')


def _status(status, words):
    """The error the openai SDK makes of an answer whose body carries ``words``, a request id and an organization."""
    message = f'{words} (request {REQUEST_ID}, organization {ORGANIZATION})'
    response = httpx.Response(status, request=REQUEST, json={'error': {'message': message}})
    client = openai.OpenAI(api_key='sk-test-placeholder', base_url='http://127.0.0.1:9/v1')
    return client._make_status_error_from_response(response)


def _refused():
    """A 401 whose body echoes the refused key, as OpenAI's does."""
    return _status(401, f'Invalid API key: {MASKED}')


def _limited():
    """A 429."""
    return _status(429, 'Too many requests')


def _first_use(node, service):
    """The shared sentences (``first_use_error``) of a node of the OpenAI-compatible family."""
    return {
        'refused key': (_refused, f'{node}: {service} refused the key: {FIX}'),
        'rate limit': (
            _limited,
            f'{node}: {service} is limiting requests (rate limit): try again later, or check the '
            f"account's quota and balance; {SEE_THE_LOG}",
        ),
        'other answer': (
            lambda: _status(400, 'temperature must be between 0 and 1'),
            f'{node}: {service} answered with an error (HTTP 400): {SEE_THE_LOG}',
        ),
        'raw': (lambda: RuntimeError(f'socket closed for {MASKED} {REQUEST_ID}'), None),
    }


def _mistral_error(status, body):
    """The Mistral SDK's error text for an answer: its status and its body."""
    return RuntimeError(f'API error occurred: Status {status}. Body: {body}')


#: node folder -> (driver file, {case: (raw error factory, the sentence, or None for the exception type alone)})
CASES = {
    'llm_kimi': ('kimi.py', _first_use('Kimi (Moonshot)', 'Moonshot AI')),
    'llm_minimax': ('minimax.py', _first_use('MiniMax', 'MiniMax')),
    'llm_glm': ('glm.py', _first_use('GLM (Z.ai)', 'Z.ai')),
    'llm_gmi_cloud': (
        'gmi_cloud.py',
        {
            **_first_use('GMI Cloud', 'GMI Cloud'),
            'missing model': (
                lambda: _status(404, 'Model deepseek-ai/DeepSeek-V9 not found'),
                "GMI Cloud: the model does not exist at GMI Cloud: check the node's Model, and that the endpoint "
                'host of the connection chosen for this node in Agent Connections serves it',
            ),
        },
    ),
    'llm_baidu_qianfan': (
        'qianfan_client.py',
        {
            **_first_use('Baidu Qianfan', 'Baidu Qianfan'),
            'missing model': (
                lambda: _status(404, 'Model ernie-9 not found'),
                "Baidu Qianfan: the model does not exist at Baidu Qianfan: check the node's Model, and the region "
                'of the connection chosen for this node in Agent Connections',
            ),
        },
    ),
    'llm_openai': (
        'openai_client.py',
        {
            **_first_use('OpenAI', 'OpenAI'),
            'unreachable': (
                lambda: openai.APIConnectionError(message=f'Connection error for {REQUEST_ID}.', request=REQUEST),
                f'OpenAI: could not reach OpenAI (unreachable): {FIX}',
            ),
        },
    ),
    'llm_openai_api': (
        'openai_client.py',
        {
            **_first_use('OpenAI-Compatible API', 'the endpoint'),
            'timed out': (
                lambda: openai.APITimeoutError(request=REQUEST),
                f'OpenAI-Compatible API: could not reach the endpoint (timed out): {FIX}',
            ),
        },
    ),
    'llm_qwen': (
        'qwen_client.py',
        {
            'refused key': (_refused, 'Invalid DashScope API key.'),
            'rate limit': (_limited, 'Rate limit exceeded. Please try again later.'),
            'server error': (
                lambda: _status(500, 'upstream failed'),
                'An error occurred with the DashScope API.',
            ),
        },
    ),
    'llm_perplexity': (
        'perplexity.py',
        {
            'refused key': (
                _refused,
                "Authentication failed. Please check the API key of the node's Perplexity connection in Agent "
                'Connections.',
            ),
            'rate limit': (
                _limited,
                'Rate limit exceeded. Please wait a moment before trying again or upgrade your Perplexity plan.',
            ),
            'unclassified answer': (
                lambda: _status(418, 'I am a teapot'),
                'Perplexity API error: the run log holds its message. Please try again or contact support if the '
                'issue persists.',
            ),
        },
    ),
    'llm_mistral': (
        'mistral.py',
        {
            'refused key': (
                lambda: _mistral_error(401, f'{{"message":"Unauthorized {MASKED}","request_id":"{REQUEST_ID}"}}'),
                "Authentication failed. Please check the Mistral AI API key of the node's Mistral connection.",
            ),
            'rate limit': (
                lambda: _mistral_error(
                    429, f'{{"message":"Requests rate limit exceeded","request_id":"{REQUEST_ID}"}}'
                ),
                'Rate limit exceeded. Please wait a moment before trying again.',
            ),
            'unclassified answer': (
                lambda: _mistral_error(
                    418, f'{{"message":"I am a teapot","request_id":"{REQUEST_ID}","org":"{ORGANIZATION}"}}'
                ),
                'Mistral AI API error: the run log holds its message.',
            ),
        },
    ),
}


def _load(monkeypatch, node, file):
    """A node's driver module, loaded by file path under a name of its own; its requirements are not installed."""
    monkeypatch.setitem(sys.modules, 'depends', SimpleNamespace(depends=lambda *_: None))
    spec = importlib.util.spec_from_file_location(f'_failure_sentences_{node}', NODES / node / file)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _driver(module):
    """The node's chat, serving one call, its retry backoff not waited."""
    chat = module.Chat.__new__(module.Chat)
    chat._control_call = ChatCall(settings={}, model='test-model', total_tokens=1, output_tokens=1, reasoning=False)
    chat.retry_wait = lambda seconds: None
    return chat


class _Failing:
    """The node's IGlobal chat as LLMBase drives it: every request fails with ``raw`` inside the driver's retry loop."""

    supports_tools = False

    def __init__(self, driver, raw):
        self.driver = driver
        self.raw = raw

    def resolve_call(self, settings):
        return self.driver.call

    @contextlib.contextmanager
    def calling(self, call):
        yield call

    def chat(self, question, on_chunk=None, on_finish=None, on_reasoning_chunk=None):
        def send():
            raise self.raw

        return self.driver._with_retries(send)


def _answer(chat):
    """The answer LLMBase writes for a plain question whose call fails as ``chat`` does."""
    written = []
    inner = SimpleNamespace(writeAnswers=written.append, sendSSE=lambda *a, **k: None)
    cls = type('Node', (LLMBase,), {'IGlobal': SimpleNamespace(_chat=chat), 'settings': {}})
    node = cls.__new__(cls)
    node.instance = inner
    question = Question()
    question.addQuestion('Say hello.')
    node.writeQuestions(question)
    (answer,) = written
    return answer


@pytest.mark.parametrize(
    'node, case',
    [(node, case) for node, (_file, cases) in CASES.items() for case in cases],
)
def test_a_failed_call_is_answered_with_the_nodes_sentence_and_nothing_of_the_providers(monkeypatch, node, case):
    file, cases = CASES[node]
    make, sentence = cases[case]
    raw = make()

    answer = _answer(_Failing(_driver(_load(monkeypatch, node, file)), raw))

    expected = sentence if sentence is not None else f'the model provider call failed ({type(raw).__name__})'
    assert (answer.error.code, answer.error.message) == ('provider_error', expected)
    assert answer.items() == [] and answer.stopReason is None
    shown = [part for part in (MASKED, REQUEST_ID, ORGANIZATION, 'provider.example') if part in answer.error.message]
    assert shown == []


def test_openai_tries_a_rate_limit_again(monkeypatch):
    """A rate limit is retried by the shared loop, and the next attempt's answer is the one returned."""
    driver = _driver(_load(monkeypatch, 'llm_openai', 'openai_client.py'))
    attempts = []

    def send():
        attempts.append(1)
        if len(attempts) == 1:
            raise _limited()
        return 'answer'

    assert driver._with_retries(send) == 'answer'


def test_a_bedrock_failure_is_its_fixed_sentence(monkeypatch):
    """AWS's refusals are each one fixed sentence; AWS's own text stays on the cause."""
    pytest.importorskip('langchain_aws')
    from botocore.exceptions import ClientError

    bedrock = _load(monkeypatch, 'llm_bedrock', 'bedrock.py')
    aws_text = f'https://bedrock-runtime.us-east-1.amazonaws.com/model/x/converse {REQUEST_ID}'
    for code, sentence in (
        ('UnrecognizedClientException', bedrock.FIRST_USE_KEY_REFUSED),
        ('ThrottlingException', bedrock.FIRST_USE_THROTTLED),
        ('AccessDeniedException', bedrock.FIRST_USE_ACCESS_DENIED),
    ):
        raw = ClientError({'Error': {'Code': code, 'Message': aws_text}}, 'Converse')

        answer = _answer(_Failing(_driver(bedrock), raw))

        assert (answer.error.code, answer.error.message) == ('provider_error', sentence), code
        assert REQUEST_ID not in answer.error.message and 'amazonaws' not in answer.error.message


def test_a_bedrock_call_its_settings_cannot_make_is_an_invalid_request(monkeypatch):
    """An ARN whose call names no Model provider is refused before anything is sent: fix the node, do not retry."""
    pytest.importorskip('langchain_aws')
    bedrock = _load(monkeypatch, 'llm_bedrock', 'bedrock.py')
    driver = _driver(bedrock)
    driver._control_call = ChatCall(
        settings={},
        model='arn:aws:bedrock:us-east-1:123456789012:custom-model/x',
        total_tokens=1,
        output_tokens=1,
        reasoning=False,
    )
    driver.region = 'us-east-1'

    class _Refused(_Failing):
        def chat(self, question, on_chunk=None, on_finish=None, on_reasoning_chunk=None):
            return self.driver._with_retries(self.driver.bound_llm)

    answer = _answer(_Refused(driver, None))

    assert (answer.error.code, answer.error.message) == ('invalid_request', bedrock.NO_PROVIDER_FOR_ARN)
