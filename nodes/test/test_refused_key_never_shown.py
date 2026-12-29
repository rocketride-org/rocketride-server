# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""A refused key never shows the provider's text, masked key included, in a warning, the log or the answer.

A provider's 401 body often echoes part of the key it refused (OpenAI's
``Incorrect API key provided: sk-abc***xyz``). Every question streams, so a
refused key fails first in the stream, then in the non-streaming fallback,
and each failure is written to a warning (the UI's Errors tab) and the debug
log before the node's own sentence is shown. These tests drive one node of
each provider family through ``LLMBase.writeQuestions`` as the engine does,
with the chat's own HTTP client answered by a mock transport that refuses
the key, and read every warning, every debug line and the answer's text.
"""

import importlib
import importlib.util
import json
import sys
from pathlib import Path

import httpx
import pytest
import rocketlib
from rocketlib.config import resolveConfig

from ai.common import chat as chat_module
from ai.common import llm_adapter, llm_base, llm_native_stream
from ai.common.llm_base import LLMBase
from ai.common.schema import Question
from nodes.core import gemini_http

NODES_SRC = Path(__file__).resolve().parents[1] / 'src' / 'nodes'
while str(NODES_SRC) in sys.path:
    sys.path.remove(str(NODES_SRC))
sys.path.insert(0, str(NODES_SRC))

#: The part of the refused key the provider echoes back; it must reach nothing the engine writes.
MASKED = 'abc***xyz'

#: The key of the node's connection.
KEY = 'sk-test-connection-key'  # gitleaks:allow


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
def lines(monkeypatch):
    """Every warning and debug line the chat, the adapters and the LLM base write."""
    written = []

    def keep(*args, **kwargs):
        written.append(' '.join(str(arg) for arg in args))

    for module in (chat_module, llm_base, llm_adapter, llm_native_stream, rocketlib):
        for name in ('warning', 'debug'):
            if hasattr(module, name):
                monkeypatch.setattr(module, name, keep)
    # No backoff between the chat's own retries
    monkeypatch.setattr(chat_module.time, 'sleep', lambda seconds: None)
    return written


def _ask(chat, settings):
    """Ask one plain question through LLMBase, as the engine does, and return the answer it wrote."""
    inner = _Inner()
    ig = type('G', (), {'_chat': chat})()
    cls = type('Node', (LLMBase,), {'IGlobal': ig, 'settings': settings})
    node = cls.__new__(cls)
    node.instance = inner
    question = Question()
    question.addQuestion('Say hello.')
    node.writeQuestions(question)
    assert len(inner.answers) == 1
    return inner.answers[0]


def _view(logical_type, config):
    """The node's config resolved through the engine's schema."""
    schema = rocketlib.getServiceSchema(logical_type)
    assert schema is not None, f'{logical_type} is not registered with the engine'
    return resolveConfig(schema, config)


def _refusal(lib, body):
    """A transport that refuses every request with a 401 whose body echoes the masked key."""

    def answer(request):
        return lib.Response(401, headers={'content-type': 'application/json'}, content=json.dumps(body).encode())

    return lib.MockTransport(answer)


#: OpenAI's own 401 body, the shape every OpenAI-compatible provider copies.
OPENAI_REFUSAL = {
    'error': {
        'message': f'Incorrect API key provided: sk-{MASKED}',
        'type': 'invalid_request_error',
        'code': 'invalid_api_key',
    }
}


def _openai_compatible(monkeypatch, logical_type, module_name, config, *args):
    """A chat of an OpenAI-compatible node, its own HTTP client refusing the key."""
    module = importlib.import_module(module_name)
    monkeypatch.setattr(
        module, 'DefaultHttpxClient', lambda **kw: httpx.Client(transport=_refusal(httpx, OPENAI_REFUSAL))
    )
    view = _view(logical_type, config)
    return module.Chat(logical_type, view.restricted(refuse_params=True), {}, KEY, *args), view


def _anthropic(monkeypatch):
    """llm_anthropic's chat, its own HTTP client refusing the key."""
    lca = pytest.importorskip('langchain_anthropic.chat_models')
    client = type(lca._get_default_httpx_client(base_url=None))
    lib = importlib.import_module(
        next(c.__module__ for c in client.__mro__ if c.__module__.startswith('httpx')).split('.')[0]
    )
    body = {'type': 'error', 'error': {'type': 'authentication_error', 'message': f'invalid x-api-key: sk-{MASKED}'}}
    spec = importlib.util.spec_from_file_location(
        '_refused_llm_anthropic', NODES_SRC / 'llm_anthropic' / 'anthropic.py'
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, 'DefaultHttpxClient', lambda **kw: lib.Client(transport=_refusal(lib, body)))
    view = _view('rocketride.llm_anthropic', {'model': 'claude-sonnet-4-6'})
    return module.Chat('rocketride.llm_anthropic', view.restricted(refuse_params=True), {}, KEY), view


def _gemini(monkeypatch):
    """llm_gemini's chat, the SDK's HTTP client (built from the node's options) refusing the key."""
    monkeypatch.delenv('GOOGLE_GENAI_HTTP_CLIENT', raising=False)
    module = importlib.import_module('llm_gemini.gemini')
    body = {'error': {'code': 401, 'message': f'API key not valid: sk-{MASKED}', 'status': 'UNAUTHENTICATED'}}
    options = dict(gemini_http.HTTP_OPTIONS)
    options['client_args'] = {**options['client_args'], 'transport': _refusal(httpx, body)}
    monkeypatch.setattr(gemini_http, 'HTTP_OPTIONS', options)
    view = _view('rocketride.llm_gemini', {})
    return module.Chat('rocketride.llm_gemini', view.restricted(refuse_params=True), {}, KEY), view


CHATS = {
    'llm_kimi': lambda mp: _openai_compatible(
        mp, 'rocketride.llm_kimi', 'llm_kimi.kimi', {'model': 'kimi-k2.6'}, 'china'
    ),
    'llm_openai': lambda mp: _openai_compatible(
        mp, 'rocketride.llm_openai', 'llm_openai.openai_client', {'model': 'gpt-4o'}
    ),
    'llm_anthropic': _anthropic,
    'llm_gemini': _gemini,
}


@pytest.mark.parametrize('node', list(CHATS))
def test_a_refused_key_shows_no_part_of_it_anywhere(monkeypatch, lines, node):
    """No warning, no debug line and not the answer carries the masked key the provider echoed."""
    chat, view = CHATS[node](monkeypatch)
    try:
        answer = _ask(chat, view)
    finally:
        chat.close()

    assert lines, 'the refused key wrote nothing: the failure path was not reached'
    shown = [line for line in lines if MASKED in line]
    assert shown == [], f'{node} wrote the masked key: {shown}'
    assert MASKED not in answer.getText()
