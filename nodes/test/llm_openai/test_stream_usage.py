# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""A streamed OpenAI answer carries the token counts OpenAI reported for it.

OpenAI puts a stream's token usage on its last chunk only when the request asks
for it (``stream_options.include_usage``), and usage is what a request is billed
by. These tests drive the real ``llm_openai`` chat through ``LLMBase`` as the
engine does (every question streams), with the chat's own HTTP client answered
by a mock transport that behaves as OpenAI does: the usage chunk is sent only
when the request body asked for it. The answer's counters must hold the numbers
the provider sent, not a local estimate and not nothing.

Two ways ask for usage: the engine's stream adapter passes ``stream_usage`` on
each call, and the chat's ``ChatOpenAI`` is built with it on, so a stream of the
model that names no flag of its own asks too. LangChain turns it on by itself
only for a model built with no HTTP client and no base URL, and this one has both.
"""

import json
import sys
from pathlib import Path

import httpx
import pytest
import rocketlib
from rocketlib.config import resolveConfig

from ai.common.llm_base import LLMBase
from ai.common.schema import Question

NODES_SRC = Path(__file__).resolve().parents[2] / 'src' / 'nodes'
while str(NODES_SRC) in sys.path:
    sys.path.remove(str(NODES_SRC))
sys.path.insert(0, str(NODES_SRC))

from llm_openai import openai_client  # noqa: E402

_LOGICAL_TYPE = 'rocketride.llm_openai'
_MODEL = 'gpt-4o'  # no reasoning constant on its branch: the LangChain stream serves it

#: The key of the node's OpenAI connection.
_KEY = 'sk-test-connection-key'  # gitleaks:allow

#: The counts the provider reports on the stream's usage chunk: far from any local estimate of the short text.
_INPUT_TOKENS = 1234
_OUTPUT_TOKENS = 567


def _chunk(delta=None, finish=None, usage=None):
    """One chat.completion.chunk event, as OpenAI streams it."""
    body = {
        'id': 'chatcmpl-1',
        'object': 'chat.completion.chunk',
        'created': 0,
        'model': _MODEL,
        'choices': [] if delta is None else [{'index': 0, 'delta': delta, 'finish_reason': finish}],
    }
    if usage is not None:
        body['usage'] = usage
    return f'data: {json.dumps(body)}\n\n'


def _openai(bodies):
    """A transport that answers a chat completion as OpenAI does, usage chunk only when asked for."""

    def answer(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        bodies.append(body)
        assert body.get('stream') is True, 'the answer was not streamed'
        events = [
            _chunk({'role': 'assistant', 'content': 'Hello'}),
            _chunk({'content': ' there.'}),
            _chunk({}, finish='stop'),
        ]
        if (body.get('stream_options') or {}).get('include_usage'):
            usage = {
                'prompt_tokens': _INPUT_TOKENS,
                'completion_tokens': _OUTPUT_TOKENS,
                'total_tokens': _INPUT_TOKENS + _OUTPUT_TOKENS,
            }
            events.append(_chunk(usage=usage))
        events.append('data: [DONE]\n\n')
        return httpx.Response(200, headers={'content-type': 'text/event-stream'}, content=''.join(events).encode())

    return httpx.MockTransport(answer)


class _Inner:
    """The LLM node's engine instance: keeps the answers it is given."""

    def __init__(self):
        self.answers = []

    def writeAnswers(self, answer):
        """Keep the answer the node wrote."""
        self.answers.append(answer)

    def sendSSE(self, *args, **kwargs):
        """No UI here."""


@pytest.fixture
def chat(monkeypatch):
    """The chat as the IGlobal builds it (the control's view and the connection's key), on a mocked transport."""
    bodies = []
    monkeypatch.setattr(openai_client, 'DefaultHttpxClient', lambda **kw: httpx.Client(transport=_openai(bodies)))
    schema = rocketlib.getServiceSchema(_LOGICAL_TYPE)
    assert schema is not None, f'{_LOGICAL_TYPE} is not registered with the engine'
    view = resolveConfig(schema, {'model': _MODEL})
    built = openai_client.Chat(_LOGICAL_TYPE, view.restricted(refuse_params=True), {}, _KEY)
    yield built, view, bodies
    built.close()


def _ask(chat, view, text):
    """Ask one plain question through LLMBase, as the engine does, and return the answer it wrote."""
    inner = _Inner()
    ig = type('G', (), {'_chat': chat})()
    cls = type('Node', (LLMBase,), {'IGlobal': ig, 'settings': view})
    node = cls.__new__(cls)
    node.instance = inner
    question = Question()
    question.addQuestion(text)
    node.writeQuestions(question)
    assert len(inner.answers) == 1
    return inner.answers[0]


def test_a_streamed_answer_carries_the_providers_token_counts(chat):
    """The stream asks for usage, and the counts on the usage chunk land on the answer."""
    built, view, bodies = chat

    answer = _ask(built, view, 'Say hello.')

    assert answer.getText() == 'Hello there.'
    assert len(bodies) == 1, 'the answer was not served by the one streamed request'
    assert bodies[0]['stream_options'] == {'include_usage': True}
    assert answer.tokens is not None, 'the answer carries no token counts'
    assert answer.tokens['input'] == _INPUT_TOKENS
    assert answer.tokens['output'] == _OUTPUT_TOKENS


def test_the_chat_model_itself_asks_for_usage(chat):
    """A stream of the chat's model that names no usage flag of its own still asks for usage and reports it."""
    built, view, bodies = chat

    with built.calling(built.resolve_call(view)):
        chunks = list(built.bound_llm().stream('Say hello.'))

    usage = [c.usage_metadata for c in chunks if c.usage_metadata]
    assert bodies[0]['stream_options'] == {'include_usage': True}
    assert usage, 'the stream reported no token usage'
    assert usage[-1]['input_tokens'] == _INPUT_TOKENS
    assert usage[-1]['output_tokens'] == _OUTPUT_TOKENS
