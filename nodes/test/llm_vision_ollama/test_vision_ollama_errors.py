# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Ollama Vision answers a failed call with its own sentence; the server's text reaches only the log.

The node words its own errors (``_format_user_error``): the server's text only
chooses the sentence, an ``ExplainedError``, which ``LLMBase`` answers as the
caller's ``error.message``. The text can name an address, a token a proxy in
front of the server refused or anything else the server says, so it is written
to the run log sanitized and nowhere else; no sentence names the connection's
address. The chat is built as its IGlobal builds it, on the real httpx, openai
and langchain-openai, its HTTP transport answering as a server does (a refused
key at a gateway, a rate limit, a refused connection), and the question goes
through ``LLMBase.writeQuestions`` as the engine sends it.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest

#: The node's driver module, loaded from its file over the real libraries.
_DRIVER = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'llm_vision_ollama' / 'ollama_vision.py'

#: The Ollama connection's server, as the chat addresses it.
_SERVER = 'http://ollama.acme.internal:11434/v1'

#: What a server's error holds that must reach no answer: a token, an address.
TOKEN = 'tok3nVALUE9'
ADDRESS = '10.1.2.3'


def _driver(monkeypatch):
    """The node's driver module over the real libraries, its warnings recorded; never cached in ``sys.modules``."""
    pytest.importorskip('langchain_openai')
    spec = importlib.util.spec_from_file_location('_vision_ollama_errors', _DRIVER)
    driver = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(driver)
    warned: list[str] = []
    monkeypatch.setattr(driver, 'warning', lambda message, *a, **kw: warned.append(str(message)))
    return driver, warned


def _answered(monkeypatch, server):
    """The answer ``LLMBase.writeQuestions`` writes when every request is answered by ``server``; the warnings."""
    import httpx
    import rocketlib
    from rocketlib.config import resolveConfig
    from rocketlib.process import ProcessApi

    from ai.common.llm_base import LLMBase
    from ai.common.schema import Question

    from ..framework.controls import control_config

    driver, warned = _driver(monkeypatch)
    chat = driver.Chat(
        'llm_vision_ollama',
        control_config('rocketride.image_vision_ollama'),
        {},
        process=ProcessApi(),
        serverbase=_SERVER,
    )
    written = []
    try:
        # The real client, its transport replaced by a server in this process
        chat._http_client._transport = httpx.MockTransport(server)
        settings = resolveConfig(rocketlib.getServiceSchema('rocketride.image_vision_ollama'), {})
        node_class = type('Node', (LLMBase,), {'IGlobal': SimpleNamespace(_chat=chat), 'settings': settings})
        node = node_class.__new__(node_class)
        node.instance = SimpleNamespace(writeAnswers=written.append, sendSSE=lambda *a, **kw: None)
        question = Question()
        question.addContext('data:image/png;base64,AAAA')
        question.addQuestion('What is in this image?')
        node.writeQuestions(question)
    finally:
        chat.close()
    (answer,) = written
    return answer, warned


def _status(status, message):
    """A server answering every request with ``status`` and an OpenAI-shaped error body holding ``message``."""
    import httpx

    def server(request):
        # retry-after 0: the SDK honours it before its own retries, and a test does not wait
        return httpx.Response(status, headers={'retry-after': '0'}, json={'error': {'message': message}})

    return server


def _refused(request):
    """A server that cannot be reached: the connection is refused."""
    import httpx

    raise httpx.ConnectError(f'[Errno 111] Connection refused to {ADDRESS}', request=request)


@pytest.mark.parametrize(
    'server, words, sentence',
    [
        (
            _status(401, f'unauthorized: the gateway refused token {TOKEN} from {ADDRESS}'),
            'the gateway refused',
            'Ollama Vision error: the run log holds its message.',
        ),
        (
            _status(429, f'server busy: too many requests from {ADDRESS}'),
            'server busy',
            'Too many requests to Ollama. Please wait a moment and try again.',
        ),
        (
            _refused,
            'Connection error',
            "Cannot connect to the Ollama server: check that Ollama is running, and the LLM URL of the node's Ollama "
            'connection.',
        ),
    ],
    ids=['refused key', 'rate limit', 'unreachable'],
)
def test_a_failed_call_is_answered_with_the_nodes_sentence_and_nothing_of_the_servers(
    monkeypatch, server, words, sentence
):
    """A refused key, a rate limit and an unreachable server reach ``error.message`` as the node words them."""
    answer, warned = _answered(monkeypatch, server)

    assert (answer.error.code, answer.error.message) == ('provider_error', sentence)
    assert answer.items() == []
    shown = [part for part in (TOKEN, ADDRESS, 'ollama.acme.internal', words) if part in answer.error.message]
    assert shown == []
    # The server's words are in the run log alone, sanitized: no token and no address
    (logged,) = [line for line in warned if 'the call failed' in line]
    assert TOKEN not in logged and ADDRESS not in logged, logged
