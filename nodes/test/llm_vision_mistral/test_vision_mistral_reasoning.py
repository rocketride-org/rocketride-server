# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The Mistral Vision request leaves a reasoning model room to answer, and the answer is its text.

Mistral Large 4 reasons, at ``reasoning_effort`` "high" when the request names none,
and takes ``low``, ``medium`` or ``high`` (https://docs.mistral.ai/capabilities/reasoning).
With reasoning on, ``message.content`` is a list of chunks: a ``thinking`` chunk with the
reasoning trace and a ``text`` chunk with the answer (same page). Input and output tokens
share the model's context window (https://docs.mistral.ai/resources/known-limitations).
The model's branch in the node's services.json pins its output window, its ``reasoning``
flag and the effort the node asks for; the request sends them, and the answer is the text
chunks alone. A model whose branch pins none of them keeps the node's 4,096 and sends no
effort. The test reads the request the node's chat sends and the answer it returns,
through the real Mistral SDK on a transport that answers at once.
"""

import importlib
import importlib.util
import json
import sys
import threading
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
import rocketlib
from rocketlib.config import resolveConfig

from ai.common.schema import Question
from rocketlib.testing.credentials import StandInServer

httpx2 = pytest.importorskip('httpx2')
pytest.importorskip('mistralai')

NODE_DIR = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'llm_vision_mistral'
LOGICAL_TYPE = 'rocketride.image_vision_mistral'
KEY = 'mistral-test-connection-key'  # gitleaks:allow

#: The answer a reasoning model writes after its reasoning trace.
ANSWER = 'A cat asleep on a red mat.'


def _reply(content):
    """A chat completion as the Mistral API answers it, with ``content`` as the message."""
    return {
        'id': 'cmpl-1',
        'object': 'chat.completion',
        'created': 0,
        'model': 'mistral-large-4-0',
        'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': content}, 'finish_reason': 'stop'}],
        'usage': {'prompt_tokens': 3, 'completion_tokens': 9, 'total_tokens': 12},
    }


#: A reasoning model's message: its trace, then its answer.
REASONED = [
    {'type': 'thinking', 'thinking': [{'type': 'text', 'text': 'The image shows an animal on fabric.'}]},
    {'type': 'text', 'text': ANSWER},
]


def _ask(monkeypatch, model, content):
    """The JSON body the node's chat sends for one image question on ``model``, and what it answers."""
    sent = []
    real = httpx2.Client

    def answer(request):
        sent.append(json.loads(request.content))
        body = json.dumps(_reply(content)).encode()
        return httpx2.Response(200, headers={'content-type': 'application/json'}, content=body)

    monkeypatch.setattr(httpx2, 'Client', lambda **kwargs: real(transport=httpx2.MockTransport(answer), **kwargs))
    monkeypatch.setitem(sys.modules, 'depends', SimpleNamespace(depends=lambda *_: None))
    package = f'_vision_mistral_reasoning_{uuid.uuid4().hex[:8]}'
    spec = importlib.util.spec_from_file_location(
        package, NODE_DIR / '__init__.py', submodule_search_locations=[str(NODE_DIR)]
    )
    monkeypatch.setitem(sys.modules, package, importlib.util.module_from_spec(spec))
    spec.loader.exec_module(sys.modules[package])
    cls = importlib.import_module(f'{package}.IGlobal').IGlobal
    cls.server = StandInServer({'mistral': {'apikey': KEY}}, scopes={'mistral': {'model': '*'}})
    glb = cls()
    glb.glb = SimpleNamespace(
        controlId='c1', id='llm_1', name='llm_1', logicalType=LOGICAL_TYPE, physicalType='python',
        capabilities=0, connConfig={},
    )  # fmt: skip
    glb.IEndpoint = SimpleNamespace(endpoint=SimpleNamespace(bag={}))
    glb.beginGlobal()
    outcome = SimpleNamespace(text=None)

    def ask():
        question = Question()
        question.addContext('data:image/png;base64,AAAA')
        question.addQuestion('What is in this image?')
        chat = glb._chat
        settings = resolveConfig(rocketlib.getServiceSchema(LOGICAL_TYPE), {'model': model} if model else {})
        with chat.calling(chat.resolve_call(settings)):
            # A refusal is read as the answer it replaces, so each case fails on what it checks
            try:
                outcome.text = chat.chat(question).getText()
            except Exception as e:
                outcome.text = f'raised {type(e).__name__}: {e}'

    try:
        asker = threading.Thread(target=ask, daemon=True)
        asker.start()
        asker.join(10)
    finally:
        glb.endGlobal()
    (body,) = sent
    return body, outcome.text


def test_the_default_model_has_room_to_reason_and_answer(monkeypatch):
    """Mistral Large 4 (the default) is sent its output window and the lower effort its branch names."""
    body, _text = _ask(monkeypatch, None, REASONED)

    assert body['model'] == 'mistral-large-4-0'
    assert body['max_tokens'] == 128000
    assert body.get('reasoning_effort') == 'low'


def test_the_answer_of_a_reasoning_model_is_its_text_without_the_trace(monkeypatch):
    """A reply of a thinking chunk and a text chunk answers the text chunk's words alone."""
    _body, text = _ask(monkeypatch, None, REASONED)

    assert text == ANSWER


def test_a_model_that_pins_no_reasoning_keeps_the_nodes_cap_and_sends_no_effort(monkeypatch):
    """Ministral 3 (14B): the node's 4,096, no effort, and its plain string answer as it is."""
    body, text = _ask(monkeypatch, 'ministral-14b-2512', ANSWER)

    assert body['max_tokens'] == 4096
    assert 'reasoning_effort' not in body
    assert text == ANSWER
