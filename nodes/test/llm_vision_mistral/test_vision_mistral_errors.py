# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The Mistral Vision node answers a failed call with its own sentence; the provider's text reaches only the log.

The node words its own errors (``_format_user_error``): the provider's text only
chooses the sentence, an ``ExplainedError``, which ``LLMBase`` answers as the
caller's ``error.message``. The text can hold a request id, an organization or an
echo of the key, so it is written to the run log sanitized and nowhere else.
These tests run the real Mistral SDK on the node's own ``httpx2`` client, its
transport answering as the Mistral API does (a 401, a 429, a status no sentence
covers), and drive the question through ``LLMBase.writeQuestions`` as the engine
does. Needs the engine's Python (the node's settings are resolved from its schema).
"""

import importlib
import importlib.util
import json
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
import rocketlib
from rocketlib.config import resolveConfig

from ai.common.llm_base import LLMBase
from ai.common.schema import Question
from rocketlib.testing.credentials import StandInServer

httpx2 = pytest.importorskip('httpx2')

NODE_DIR = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'llm_vision_mistral'
LOGICAL_TYPE = 'rocketride.image_vision_mistral'

#: The key of the node's Mistral connection, as the stand-in server serves it
KEY = 'mistral-test-connection-key'  # gitleaks:allow

#: What a provider's error body holds that must reach no answer: part of the key, a request id, an organization.
MASKED = 'abc***xyz'
REQUEST_ID = 'req_7f3a9c2e'
ORGANIZATION = 'Acme Holdings'


def _body(message):
    """The Mistral API's error body: its message, a request id and an organization."""
    return {'message': message, 'request_id': REQUEST_ID, 'organization': ORGANIZATION}


def _begun(monkeypatch, status, body):
    """The node's IGlobal, begun, its requests answered with ``status`` and ``body``; its module's warnings."""
    real = httpx2.Client

    def answer(request):
        return httpx2.Response(status, headers={'content-type': 'application/json'}, content=json.dumps(body).encode())

    monkeypatch.setattr(httpx2, 'Client', lambda **kwargs: real(transport=httpx2.MockTransport(answer), **kwargs))
    monkeypatch.setitem(sys.modules, 'depends', SimpleNamespace(depends=lambda *_: None))
    package = f'_vision_mistral_errors_{uuid.uuid4().hex[:8]}'
    spec = importlib.util.spec_from_file_location(
        package, NODE_DIR / '__init__.py', submodule_search_locations=[str(NODE_DIR)]
    )
    monkeypatch.setitem(sys.modules, package, importlib.util.module_from_spec(spec))
    spec.loader.exec_module(sys.modules[package])
    warned: list[str] = []
    module = importlib.import_module(f'{package}.mistral_vision')
    monkeypatch.setattr(module, 'warning', lambda message, *a, **kw: warned.append(str(message)))
    cls = importlib.import_module(f'{package}.IGlobal').IGlobal
    cls.server = StandInServer({'mistral': {'apikey': KEY}}, scopes={'mistral': {'model': '*'}})
    glb = cls()
    glb.glb = SimpleNamespace(
        controlId='c1', id='llm_1', name='llm_1', logicalType=LOGICAL_TYPE, physicalType='python',
        capabilities=0, connConfig={},
    )  # fmt: skip
    glb.IEndpoint = SimpleNamespace(endpoint=SimpleNamespace(bag={}))
    glb.beginGlobal()
    return glb, warned


def _answered(monkeypatch, status, body):
    """The answer ``LLMBase.writeQuestions`` writes for a question about an image the API fails; the warnings."""
    glb, warned = _begun(monkeypatch, status, body)
    written = []
    try:
        settings = resolveConfig(rocketlib.getServiceSchema(LOGICAL_TYPE), {})
        node_class = type('Node', (LLMBase,), {'IGlobal': glb, 'settings': settings})
        node = node_class.__new__(node_class)
        node.instance = SimpleNamespace(writeAnswers=written.append, sendSSE=lambda *a, **kw: None)
        question = Question()
        question.addContext('data:image/png;base64,AAAA')
        question.addQuestion('What is in this image?')
        node.writeQuestions(question)
    finally:
        glb.endGlobal()
    (answer,) = written
    return answer, warned


@pytest.mark.parametrize(
    'status, message, sentence',
    [
        (
            401,
            f'Unauthorized: key sk-{MASKED}',
            "Authentication failed. Please check the Mistral AI API key of the node's Mistral connection.",
        ),
        (429, 'Requests rate limit exceeded', 'Rate limit exceeded. Please wait a moment before trying again.'),
        (418, 'I am a teapot', 'Mistral Vision API error: the run log holds its message.'),
    ],
)
def test_a_failed_call_is_answered_with_the_nodes_sentence_and_nothing_of_the_providers(
    monkeypatch, status, message, sentence
):
    """A refused key, a rate limit and an answer no sentence covers reach ``error.message`` as the node words them."""
    answer, warned = _answered(monkeypatch, status, _body(message))

    assert (answer.error.code, answer.error.message) == ('provider_error', sentence)
    assert answer.items() == []
    shown = [part for part in (MASKED, REQUEST_ID, ORGANIZATION, message) if part in answer.error.message]
    assert shown == []
    # The provider's words are in the run log alone, sanitized: the request id is there, the key is not
    (logged,) = [line for line in warned if 'the call failed' in line]
    assert REQUEST_ID in logged and MASKED not in logged, logged
