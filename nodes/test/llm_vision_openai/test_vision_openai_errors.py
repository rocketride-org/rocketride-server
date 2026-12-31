# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The OpenAI Vision node answers a failed call with its own sentence; the provider's text reaches only the log, sanitized.

The node words its own errors (``_format_user_error``): the provider's text only
chooses the sentence, an ``ExplainedError``, which ``LLMBase`` answers as the
caller's ``error.message``. That text can name a masked key and a URL with a
token in its query, so it is written to the run log sanitized and nowhere else,
and the node's warnings do the same with whatever error reaches them. These
tests answer the node's real request as the API does (a 401, a 429, a 403 no
sentence covers) through the openai SDK, and read the answer, the error and its
whole traceback, then drive the warnings of both lanes with an error built as
the SDK builds it.
"""

import importlib
import importlib.util
import json
import sys
import traceback
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
import rocketlib
from rocketlib.config import resolveConfig

from ai.common.llm_base import LLMBase
from ai.common.schema import Doc, Question
from rocketlib.testing.credentials import StandInServer

openai = pytest.importorskip('openai')
httpx = pytest.importorskip('httpx')

NODE_DIR = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'llm_vision_openai'

KEY = 'sk-test-connection-key'  # gitleaks:allow

#: The part of a key the provider echoes back; it must reach nothing the node shows.
MASKED = 'abc***xyz'

#: The token in the query of the URL the provider names; it must reach nothing the node shows.
TOKEN = 'tok3nVALUE9'

#: A 403 no fixed sentence covers, its message naming a masked key and a URL with a token in its query.
REFUSAL = {
    'error': {
        'message': (
            f'Project proj_Ab12Cd may not use this model with key sk-{MASKED}. See '
            f'https://platform.openai.com/settings/organization/limits?token={TOKEN} for details.'
        ),
        'type': 'permission_error',
        'param': None,
        'code': 'model_access',
    }
}


#: A refused key: OpenAI's 401 echoes part of it.
REFUSED_KEY = {
    'error': {
        'message': f'Incorrect API key provided: sk-{MASKED}. See https://platform.openai.com/account/api-keys?token={TOKEN}.',
        'type': 'invalid_request_error',
        'param': None,
        'code': 'invalid_api_key',
    }
}

#: A rate limit: OpenAI's 429 names the organization and a URL.
RATE_LIMITED = {
    'error': {
        'message': (
            'Rate limit reached for gpt-image in organization org-Acme1234 on requests per min. '
            f'See https://platform.openai.com/account/rate-limits?token={TOKEN}.'
        ),
        'type': 'requests',
        'param': None,
        'code': 'rate_limit_exceeded',
    }
}


def _shown(text):
    """The parts of the provider's key, URL or token that ``text`` still carries."""
    return [part for part in (MASKED, TOKEN, 'platform.openai.com') if part in text]


def _package(monkeypatch):
    """The node loaded as a package of its own; its name."""
    monkeypatch.setitem(sys.modules, 'depends', SimpleNamespace(depends=lambda *_: None))
    package = f'_vision_openai_errors_{uuid.uuid4().hex[:8]}'
    spec = importlib.util.spec_from_file_location(
        package, NODE_DIR / '__init__.py', submodule_search_locations=[str(NODE_DIR)]
    )
    monkeypatch.setitem(sys.modules, package, importlib.util.module_from_spec(spec))
    spec.loader.exec_module(sys.modules[package])
    return package


def _traceback(error):
    """The whole traceback a renderer would print for ``error``, its chained errors included."""
    return ''.join(traceback.format_exception(type(error), error, error.__traceback__))


def _sdk_error():
    """The error the openai SDK raises for the 403 answer."""
    request = httpx.Request('POST', 'https://api.openai.com/v1/chat/completions')
    response = httpx.Response(403, request=request, json=REFUSAL)
    return openai.PermissionDeniedError(f'Error code: 403 - {REFUSAL}', response=response, body=REFUSAL)


def _begun(monkeypatch, status, body):
    """The node's IGlobal, begun, its requests answered by the API with ``status`` and ``body``; its module's warnings."""
    real = openai.DefaultHttpxClient

    def answer(request):
        # retry-after 0: the node honours the header before its one retry of a 429, and a test does not wait
        headers = {'content-type': 'application/json', 'retry-after': '0'}
        return httpx.Response(status, headers=headers, content=json.dumps(body).encode())

    package = _package(monkeypatch)
    module = importlib.import_module(f'{package}.openai_vision')
    monkeypatch.setattr(
        module.openai_sdk,
        'DefaultHttpxClient',
        lambda **kwargs: real(transport=httpx.MockTransport(answer), **kwargs),
    )
    warned: list[str] = []
    monkeypatch.setattr(module, 'warning', lambda message, *a, **kw: warned.append(str(message)))
    cls = importlib.import_module(f'{package}.IGlobal').IGlobal
    cls.server = StandInServer({'openai': {'apikey': KEY}}, scopes={'openai': {'model': '*'}})
    glb = cls()
    glb.glb = SimpleNamespace(
        controlId='c1', id='llm_1', name='llm_1', logicalType='rocketride.image_vision_openai', physicalType='python',
        capabilities=0, connConfig={},
    )  # fmt: skip
    glb.IEndpoint = SimpleNamespace(endpoint=SimpleNamespace(bag={}))
    glb.beginGlobal()
    return glb, warned


def _image_question():
    """A question about one image, as the node's lanes build it."""
    question = Question()
    question.addContext('data:image/png;base64,AAAA')
    question.addQuestion('What is in this image?')
    return question


def _settings():
    """The node's settings at their defaults."""
    return resolveConfig(rocketlib.getServiceSchema('rocketride.image_vision_openai'), {})


def _refused_call(monkeypatch):
    """The error the node raises when the API answers its request with the 403."""
    glb, _warned = _begun(monkeypatch, 403, REFUSAL)
    try:
        chat = glb._chat
        with chat.calling(chat.resolve_call(_settings())):
            with pytest.raises(Exception) as raised:
                chat.chat(_image_question())
    finally:
        glb.endGlobal()
    return raised.value


def _answered(monkeypatch, status, body):
    """The answer ``LLMBase.writeQuestions`` writes when the API answers with ``status`` and ``body``; the warnings."""
    glb, warned = _begun(monkeypatch, status, body)
    written = []
    try:
        node_class = type('Node', (LLMBase,), {'IGlobal': glb, 'settings': _settings()})
        node = node_class.__new__(node_class)
        node.instance = SimpleNamespace(writeAnswers=written.append, sendSSE=lambda *a, **kw: None)
        node.writeQuestions(_image_question())
    finally:
        glb.endGlobal()
    (answer,) = written
    return answer, warned


@pytest.mark.parametrize(
    'status, body, words, sentence',
    [
        (401, REFUSED_KEY, 'Incorrect API key provided', 'Authentication failed. Please check your OpenAI API key.'),
        (429, RATE_LIMITED, 'org-Acme1234', 'Rate limit exceeded. Please wait a moment before trying again.'),
        (403, REFUSAL, 'may not use this model', 'OpenAI API error: the run log holds its message.'),
    ],
)
def test_a_failed_call_is_answered_with_the_nodes_sentence_and_nothing_of_the_providers(
    monkeypatch, status, body, words, sentence
):
    """A refused key, a rate limit and an answer no sentence covers reach ``error.message`` as the node words them."""
    answer, warned = _answered(monkeypatch, status, body)

    assert (answer.error.code, answer.error.message) == ('provider_error', sentence)
    assert answer.items() == []
    assert words not in answer.error.message and _shown(answer.error.message) == []
    # The provider's words are in the run log alone, sanitized
    (logged,) = [line for line in warned if 'the call failed' in line]
    assert words in logged and _shown(logged) == [], logged


def test_a_provider_error_reaches_the_caller_as_the_nodes_sentence(monkeypatch):
    """The 403's own words reach no part of the error: it is the node's fallback sentence."""
    said = str(_refused_call(monkeypatch))

    assert said == 'OpenAI API error: the run log holds its message.', said
    assert 'may not use this model' not in said and _shown(said) == [], said


def test_a_provider_error_is_raised_unchained_so_no_traceback_shows_the_raw_one(monkeypatch):
    """The SDK's raw error is not the node error's cause or context: its traceback names no key, URL or token."""
    error = _refused_call(monkeypatch)

    assert error.__cause__ is None and error.__suppress_context__ is True
    assert _shown(_traceback(error)) == [], _traceback(error)


def test_a_warning_shows_the_error_sanitized(monkeypatch):
    """A failed document's warning carries the error's words, with no masked key, URL or token in them."""
    package = _package(monkeypatch)
    module = importlib.import_module(f'{package}.IInstance')
    warned: list[str] = []
    monkeypatch.setattr(module, 'warning', lambda message, *a, **kw: warned.append(str(message)))

    # The error as the SDK raises it for a 403 answer
    error = _sdk_error()

    def fail(question):
        """The node's question failing with the SDK's error."""
        raise error

    node_class = type(
        'Node',
        (module.IInstance,),
        {'settings': SimpleNamespace(prompt='What is in this image?'), 'preventDefault': lambda self: None},
    )
    node = node_class.__new__(node_class)
    written = []
    node.instance = SimpleNamespace(writeDocuments=written.append)
    node._question = fail

    node.writeDocuments([Doc(type='Image', page_content='AAAA')])

    assert written == [], 'a failed document wrote an answer'
    assert len(warned) == 1 and 'may not use this model' in warned[0], warned
    assert _shown(warned[0]) == [], warned[0]


def test_an_image_lane_warning_shows_the_error_sanitized(monkeypatch):
    """A failed frame on the image lane warns with the error's words, with no masked key, URL or token in them."""
    package = _package(monkeypatch)
    module = importlib.import_module(f'{package}.IInstance')
    warned: list[str] = []
    monkeypatch.setattr(module, 'warning', lambda message, *a, **kw: warned.append(str(message)))

    # The error as the SDK raises it for a 403 answer
    error = _sdk_error()

    def fail(question):
        """The node's question failing with the SDK's error."""
        raise error

    node_class = type(
        'Node',
        (module.IInstance,),
        {'settings': SimpleNamespace(prompt='What is in this image?'), 'preventDefault': lambda self: None},
    )
    node = node_class.__new__(node_class)
    written = []
    node.instance = SimpleNamespace(writeText=written.append)
    node._question = fail

    # One whole frame: its begin, its bytes, its end, where the node asks its question
    node.writeImage(module.AVI_ACTION.BEGIN, 'image/png', b'')
    node.writeImage(module.AVI_ACTION.WRITE, 'image/png', b'\x89PNG')
    node.writeImage(module.AVI_ACTION.END, 'image/png', b'')

    assert written == [], 'a failed frame wrote an answer'
    assert len(warned) == 1 and 'may not use this model' in warned[0], warned
    assert _shown(warned[0]) == [], warned[0]


def test_documents_lane_first_each_frame_gets_its_own_answer(monkeypatch):
    """Documents lane before image lane, as frame_grabber sends: each frame's answer names that frame, one call each."""
    import base64

    module = importlib.import_module(f'{_package(monkeypatch)}.IInstance')
    asked = []

    def question(q):
        """The model: answers with the frame its data URL carries."""
        asked.append(base64.b64decode(q.context[0].split(',', 1)[1]).decode())
        return SimpleNamespace(getText=lambda: f'about {asked[-1]}')

    node_class = type(
        'Node',
        (module.IInstance,),
        {'settings': SimpleNamespace(prompt='Describe'), 'preventDefault': lambda self: None},
    )
    node = node_class.__new__(node_class)
    texts, docs = [], []
    node.instance = SimpleNamespace(writeText=texts.append, writeDocuments=docs.extend)
    node._question = question
    node.open(None)

    frames = ['frame-1', 'frame-2']
    for frame in frames:
        node.writeDocuments([Doc(type='Image', page_content=base64.b64encode(frame.encode()).decode())])
        node.writeImage(module.AVI_ACTION.BEGIN, 'image/png', b'')
        node.writeImage(module.AVI_ACTION.WRITE, 'image/png', frame.encode())
        node.writeImage(module.AVI_ACTION.END, 'image/png', b'')

    assert [doc.page_content for doc in docs] == texts == ['about frame-1', 'about frame-2']
    assert asked == frames


@pytest.mark.parametrize('image_first', [False, True], ids=['documents-first', 'image-first'])
def test_an_answer_is_reused_only_for_the_frame_it_was_made_for(monkeypatch, image_first):
    """A failed first call leaves frame 1's answer cached; frame 2 on either lane must not take it."""
    import base64

    module = importlib.import_module(f'{_package(monkeypatch)}.IInstance')
    monkeypatch.setattr(module, 'warning', lambda *a, **kw: None)
    asked = []

    def question(q):
        """The model: the first call fails, every other answers with the frame its data URL carries."""
        asked.append(base64.b64decode(q.context[0].split(',', 1)[1]).decode())
        if len(asked) == 1:
            raise RuntimeError('provider unavailable')
        return SimpleNamespace(getText=lambda: f'about {asked[-1]}')

    node_class = type(
        'Node',
        (module.IInstance,),
        {'settings': SimpleNamespace(prompt='Describe'), 'preventDefault': lambda self: None},
    )
    node = node_class.__new__(node_class)
    texts, docs = [], []
    node.instance = SimpleNamespace(writeText=texts.append, writeDocuments=docs.extend)
    node._question = question
    node.open(None)

    def document(frame):
        """The frame on the documents lane, as frame_grabber sends it."""
        node.writeDocuments([Doc(type='Image', page_content=base64.b64encode(frame.encode()).decode())])

    def image(frame):
        """The frame on the image lane: its begin, its bytes, its end."""
        node.writeImage(module.AVI_ACTION.BEGIN, 'image/png', b'')
        node.writeImage(module.AVI_ACTION.WRITE, 'image/png', frame.encode())
        node.writeImage(module.AVI_ACTION.END, 'image/png', b'')

    for frame in ['frame-1', 'frame-2']:
        for lane in (image, document) if image_first else (document, image):
            lane(frame)

    # The first lane lost frame 1; every answer either lane wrote names its own frame
    answered = [doc.page_content for doc in docs]
    first, second = (texts, answered) if image_first else (answered, texts)
    assert first == ['about frame-2']
    assert second == ['about frame-1', 'about frame-2']
    assert asked == ['frame-1', 'frame-1', 'frame-2']


def test_a_downstream_failure_on_the_image_lane_passes_through_unchanged(monkeypatch):
    """The next node failing on the image lane reaches the engine as it was raised, not as an inference warning."""
    module = importlib.import_module(f'{_package(monkeypatch)}.IInstance')
    warned: list[str] = []
    monkeypatch.setattr(module, 'warning', lambda message, *a, **kw: warned.append(str(message)))
    downstream = Exception('Exception: injected downstream failure at (downstream.py:7)')

    def fail_downstream(text):
        """The image-lane write failing as it does when the next node fails."""
        raise downstream

    node_class = type(
        'Node',
        (module.IInstance,),
        {'settings': SimpleNamespace(prompt='Describe'), 'preventDefault': lambda self: None},
    )
    node = node_class.__new__(node_class)
    node.instance = SimpleNamespace(writeText=fail_downstream)
    node._question = lambda q: SimpleNamespace(getText=lambda: 'an answer')
    node.open(None)

    node.writeImage(module.AVI_ACTION.BEGIN, 'image/png', b'')
    node.writeImage(module.AVI_ACTION.WRITE, 'image/png', b'\x89PNG')
    with pytest.raises(Exception) as caught:
        node.writeImage(module.AVI_ACTION.END, 'image/png', b'')

    assert caught.value is downstream
    assert warned == []
