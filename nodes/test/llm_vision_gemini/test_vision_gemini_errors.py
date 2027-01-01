# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The Gemini Vision node answers a failed call with its own sentence; the provider's text reaches only the log.

The node words its own errors (``_format_user_error``): the provider's text only
chooses the sentence, an ``ExplainedError``, which ``LLMBase`` answers as the
caller's ``error.message``. The text can hold a project, a request id or an echo
of the key, so it is written to the run log sanitized and nowhere else, and the
sentence is not chained to the SDK's raw error. These tests run the real
google-genai SDK on the Gemini nodes' options, its HTTP transport answering as
the Gemini API does (a refused key, a rate limit, a status no sentence covers),
and drive the question through ``LLMBase.writeQuestions`` as the engine does.
Needs the engine's Python (the node's settings are resolved from its schema).
"""

import importlib
import importlib.util
import json
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import rocketlib
from rocketlib.config import resolveConfig

from ai.common.llm_base import LLMBase
from ai.common.schema import Doc, Question
from nodes.core import gemini_http
from rocketlib.testing.credentials import StandInServer

pytest.importorskip('google.genai')
errors = pytest.importorskip('google.genai.errors')

NODE_DIR = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'llm_vision_gemini'
LOGICAL_TYPE = 'rocketride.image_vision_gemini'

KEY = 'gemini-test-connection-key'  # gitleaks:allow

#: What a provider's error body holds that must reach no answer: part of the key, a project.
MASKED = 'AIza****1234'
PROJECT = 'projects/acme-prod-42'

#: A refused key, as the Gemini API answers one: a 400 whose detail names the reason API_KEY_INVALID.
REFUSED_KEY = {
    'error': {
        'code': 400,
        'message': f'API key not valid ({MASKED}). Please pass a valid API key.',
        'status': 'INVALID_ARGUMENT',
        'details': [{'@type': 'type.googleapis.com/google.rpc.ErrorInfo', 'reason': 'API_KEY_INVALID'}],
    }
}

#: A rate limit, as the Gemini API answers one.
RATE_LIMITED = {
    'error': {
        'code': 429,
        'message': f'Resource has been exhausted (e.g. check quota) for {PROJECT}.',
        'status': 'RESOURCE_EXHAUSTED',
    }
}

#: An answer no sentence covers.
TEAPOT = {'error': {'code': 418, 'message': f'I am a teapot in {PROJECT}.', 'status': 'TEAPOT'}}


def _begun(monkeypatch, status, body):
    """The node's IGlobal, begun, its requests answered with ``status`` and ``body``; its module's warnings."""
    monkeypatch.delenv('GOOGLE_GENAI_HTTP_CLIENT', raising=False)

    def answer(request):
        return httpx.Response(status, headers={'content-type': 'application/json'}, content=json.dumps(body).encode())

    monkeypatch.setitem(sys.modules, 'depends', SimpleNamespace(depends=lambda *_: None))
    package = f'_vision_gemini_errors_{uuid.uuid4().hex[:8]}'
    spec = importlib.util.spec_from_file_location(
        package, NODE_DIR / '__init__.py', submodule_search_locations=[str(NODE_DIR)]
    )
    monkeypatch.setitem(sys.modules, package, importlib.util.module_from_spec(spec))
    spec.loader.exec_module(sys.modules[package])
    # The Gemini nodes' options, with the mock transport added to the client the SDK builds from them
    options = dict(gemini_http.HTTP_OPTIONS)
    options['client_args'] = {**options['client_args'], 'transport': httpx.MockTransport(answer)}
    monkeypatch.setattr(gemini_http, 'HTTP_OPTIONS', options)
    warned: list[str] = []
    module = importlib.import_module(f'{package}.gemini_vision')
    monkeypatch.setattr(module, 'warning', lambda message, *a, **kw: warned.append(str(message)))
    cls = importlib.import_module(f'{package}.IGlobal').IGlobal
    cls.server = StandInServer(
        {'google': {'credentialMode': 'apiKey', 'apikey': KEY}}, scopes={'google': {'model': '*'}}
    )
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
    'status, body, words, sentence',
    [
        (
            400,
            REFUSED_KEY,
            'API key not valid',
            "Authentication failed. Please check the Gemini API key of the node's Google connection.",
        ),
        (
            429,
            RATE_LIMITED,
            'Resource has been exhausted',
            'Rate limit exceeded. Please wait a moment before trying again.',
        ),
        (418, TEAPOT, 'I am a teapot', 'Google AI error: the run log holds its message.'),
    ],
)
def test_a_failed_call_is_answered_with_the_nodes_sentence_and_nothing_of_the_providers(
    monkeypatch, status, body, words, sentence
):
    """A refused key, a rate limit and an answer no sentence covers reach ``error.message`` as the node words them."""
    answer, warned = _answered(monkeypatch, status, body)

    assert (answer.error.code, answer.error.message) == ('provider_error', sentence)
    assert answer.items() == []
    assert [part for part in (words, MASKED, PROJECT) if part in answer.error.message] == []
    # The provider's words are in the run log alone, sanitized: its sentence is there, the key is not
    (logged,) = [line for line in warned if 'the call failed' in line]
    assert words in logged and MASKED not in logged, logged


#: The part of a key and the token in a URL's query a provider error names; no warning may show them.
ECHOED = 'abc***xyz'
TOKEN = 'tok3nVALUE9'

#: A 403 as google-genai raises it, its message naming a masked key and a URL with a token in its query.
REFUSAL = {
    'error': {
        'code': 403,
        'message': (
            f'Project proj_Ab12Cd may not use this model with key AIza{ECHOED}. See '
            f'https://generativelanguage.googleapis.com/v1beta/models?token={TOKEN} for details.'
        ),
        'status': 'PERMISSION_DENIED',
    }
}


def _shown(text):
    """The parts of the provider's key, URL or token that ``text`` still carries."""
    return [part for part in (ECHOED, TOKEN, 'generativelanguage.googleapis.com') if part in text]


def _failing_node(monkeypatch, warned, **instance):
    """A node whose question fails with the SDK's 403, its warnings collected in ``warned``; and its module."""
    monkeypatch.setitem(sys.modules, 'depends', SimpleNamespace(depends=lambda *_: None))
    package = f'_vision_gemini_errors_{uuid.uuid4().hex[:8]}'
    spec = importlib.util.spec_from_file_location(
        package, NODE_DIR / '__init__.py', submodule_search_locations=[str(NODE_DIR)]
    )
    monkeypatch.setitem(sys.modules, package, importlib.util.module_from_spec(spec))
    spec.loader.exec_module(sys.modules[package])
    module = importlib.import_module(f'{package}.IInstance')
    monkeypatch.setattr(module, 'warning', lambda message, *a, **kw: warned.append(str(message)))

    def fail(question):
        """The node's question failing with the SDK's error."""
        raise errors.ClientError(403, REFUSAL)

    node_class = type(
        'Node',
        (module.IInstance,),
        {'settings': SimpleNamespace(prompt='What is in this image?'), 'preventDefault': lambda self: None},
    )
    node = node_class.__new__(node_class)
    node.instance = SimpleNamespace(**instance)
    node._question = fail
    return module, node


def test_a_warning_shows_the_error_sanitized(monkeypatch):
    """A failed document's warning carries the error's words, with no masked key, URL or token in them."""
    warned: list[str] = []
    written = []
    _, node = _failing_node(monkeypatch, warned, writeDocuments=written.append)

    node.writeDocuments([Doc(type='Image', page_content='AAAA')])

    assert written == [], 'a failed document wrote an answer'
    assert len(warned) == 1 and 'may not use this model' in warned[0], warned
    assert _shown(warned[0]) == [], warned[0]


def test_an_image_lane_warning_shows_the_error_sanitized(monkeypatch):
    """A failed frame on the image lane warns with the error's words, with no masked key, URL or token in them."""
    warned: list[str] = []
    written = []
    module, node = _failing_node(monkeypatch, warned, writeText=written.append)

    # One whole frame: its begin, its bytes, its end, where the node asks its question
    node.writeImage(module.AVI_ACTION.BEGIN, 'image/png', b'')
    node.writeImage(module.AVI_ACTION.WRITE, 'image/png', b'\x89PNG')
    node.writeImage(module.AVI_ACTION.END, 'image/png', b'')

    assert written == [], 'a failed frame wrote an answer'
    assert len(warned) == 1 and 'may not use this model' in warned[0], warned
    assert _shown(warned[0]) == [], warned[0]
