# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The OpenAI Vision request leaves a reasoning model room to answer after it reasons.

The current OpenAI models reason before they answer, and the reasoning counts
against ``max_completion_tokens``: a cap the reasoning fills returns no visible text.
OpenAI asks for at least 25,000 tokens of room for reasoning and output
(https://developers.openai.com/api/docs/guides/reasoning). Each current model's
branch in the node's services.json pins its declared output window (128,000); the
request sends that window. A retired GPT-4.1 keeps the
node's default of 4,096. The test reads the request the node's chat sends, through
the real openai SDK on a transport that answers at once.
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

openai = pytest.importorskip('openai')
httpx = pytest.importorskip('httpx')

NODE_DIR = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'llm_vision_openai'
LOGICAL_TYPE = 'rocketride.image_vision_openai'
KEY = 'sk-test-connection-key'  # gitleaks:allow

#: A chat completion answer.
REPLY = {
    'id': 'chatcmpl-1',
    'object': 'chat.completion',
    'created': 0,
    'model': 'gpt-6-luna',
    'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': 'seen'}, 'finish_reason': 'stop'}],
    'usage': {'prompt_tokens': 3, 'completion_tokens': 1, 'total_tokens': 4},
}


def _sent_body(monkeypatch, model):
    """The JSON body the node's chat sends for one image question on ``model``."""
    sent = []
    real = openai.DefaultHttpxClient

    def answer(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200, headers={'content-type': 'application/json'}, content=json.dumps(REPLY).encode())

    monkeypatch.setitem(sys.modules, 'depends', SimpleNamespace(depends=lambda *_: None))
    package = f'_vision_openai_cap_{uuid.uuid4().hex[:8]}'
    spec = importlib.util.spec_from_file_location(
        package, NODE_DIR / '__init__.py', submodule_search_locations=[str(NODE_DIR)]
    )
    monkeypatch.setitem(sys.modules, package, importlib.util.module_from_spec(spec))
    spec.loader.exec_module(sys.modules[package])
    vision = importlib.import_module(f'{package}.openai_vision')
    monkeypatch.setattr(
        vision.openai_sdk, 'DefaultHttpxClient', lambda **kwargs: real(transport=httpx.MockTransport(answer), **kwargs)
    )
    cls = importlib.import_module(f'{package}.IGlobal').IGlobal
    cls.server = StandInServer({'openai': {'apikey': KEY}}, scopes={'openai': {'model': '*'}})
    glb = cls()
    glb.glb = SimpleNamespace(
        controlId='c1', id='llm_1', name='llm_1', logicalType=LOGICAL_TYPE, physicalType='python',
        capabilities=0, connConfig={},
    )  # fmt: skip
    glb.IEndpoint = SimpleNamespace(endpoint=SimpleNamespace(bag={}))
    glb.beginGlobal()
    outcome = SimpleNamespace(error=None)

    def ask():
        question = Question()
        question.addContext('data:image/png;base64,AAAA')
        question.addQuestion('What is in this image?')
        chat = glb._chat
        settings = resolveConfig(rocketlib.getServiceSchema(LOGICAL_TYPE), {'model': model} if model else {})
        with chat.calling(chat.resolve_call(settings)):
            try:
                chat.chat(question)
            except Exception as e:
                outcome.error = e

    try:
        asker = threading.Thread(target=ask, daemon=True)
        asker.start()
        asker.join(10)
        assert outcome.error is None, outcome.error
    finally:
        glb.endGlobal()
    (body,) = sent
    return body


def test_the_default_model_has_room_to_reason_and_answer(monkeypatch):
    """The default (gpt-6.1-terra) is sent its whole output window, well above OpenAI's 25,000."""
    body = _sent_body(monkeypatch, None)

    assert body['model'] == 'gpt-6.1-terra'
    assert body['max_completion_tokens'] == 128000


@pytest.mark.parametrize('model', ['gpt-6-luna', 'gpt-6.2-sol', 'gpt-6.3-astra'])
def test_every_current_model_has_room_to_reason_and_answer(monkeypatch, model):
    """The other current models reason too, and get the same room."""
    assert _sent_body(monkeypatch, model)['max_completion_tokens'] == 128000


def test_a_retired_model_keeps_the_cap_it_had(monkeypatch):
    """A pipeline still on GPT-4.1 keeps the node's default cap."""
    assert _sent_body(monkeypatch, 'gpt-4.1')['max_completion_tokens'] == 4096
