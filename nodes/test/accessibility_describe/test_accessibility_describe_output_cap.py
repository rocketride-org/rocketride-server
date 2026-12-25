# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The Accessibility Describe request leaves a thinking model room to answer after it thinks.

The node asks for a short description and caps a reply at 1,024 tokens. Every
current Gemini model thinks first, and Gemini counts the thinking against
``max_output_tokens`` ("including thought tokens", https://aistudio.google.com/docs/thinking),
so 1,024 can be spent before the description starts. A model whose branch in the
node's services.json carries the ``reasoning`` flag is sent its declared output
window (``modelOutputTokens``, 65,536) instead; a retired Gemini 2.5 keeps 1,024.
The tests answer the node's real google-genai request and read the cap it carries.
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

from ai.common.schema import Question
from rocketlib.testing.credentials import StandInServer

pytest.importorskip('google.genai')

NODE_DIR = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'accessibility_describe'
KEY = 'gemini-test-connection-key'  # gitleaks:allow

#: A generateContent answer.
REPLY = {
    'candidates': [{'content': {'role': 'model', 'parts': [{'text': 'seen'}]}, 'finishReason': 'STOP', 'index': 0}],
}


def _sent(monkeypatch, model):
    """The request body the node sends for one image question on ``model`` (None: the node's default)."""
    monkeypatch.delenv('GOOGLE_GENAI_HTTP_CLIENT', raising=False)
    sent = []

    def answer(request):
        sent.append((request.url.path, json.loads(request.content)))
        return httpx.Response(200, headers={'content-type': 'application/json'}, content=json.dumps(REPLY).encode())

    monkeypatch.setitem(sys.modules, 'depends', SimpleNamespace(depends=lambda *_: None))
    package = f'_accessibility_describe_cap_{uuid.uuid4().hex[:8]}'
    spec = importlib.util.spec_from_file_location(
        package, NODE_DIR / '__init__.py', submodule_search_locations=[str(NODE_DIR)]
    )
    monkeypatch.setitem(sys.modules, package, importlib.util.module_from_spec(spec))
    spec.loader.exec_module(sys.modules[package])
    module = importlib.import_module(f'{package}.accessibility_vision')
    options = dict(module.HTTP_OPTIONS)
    options['client_args'] = {**options['client_args'], 'transport': httpx.MockTransport(answer)}
    monkeypatch.setattr(module, 'HTTP_OPTIONS', options)
    cls = importlib.import_module(f'{package}.IGlobal').IGlobal
    cls.server = StandInServer(
        {'google': {'credentialMode': 'apiKey', 'apikey': KEY}}, scopes={'google': {'model': '*'}}
    )
    glb = cls()
    glb.glb = SimpleNamespace(
        controlId='c1', id='describe_1', name='describe_1', logicalType='rocketride.accessibility_describe', physicalType='python',
        capabilities=0, connConfig={'model': model} if model else {},
    )  # fmt: skip
    glb.IEndpoint = SimpleNamespace(endpoint=SimpleNamespace(bag={}))
    glb.beginGlobal()
    try:
        question = Question()
        question.addContext('data:image/png;base64,AAAA')
        question.addQuestion('Describe the scene.')
        assert glb.chat.chat(question, system_prompt='Describe the scene for a blind person.').getText() == 'seen'
    finally:
        glb.endGlobal()
    (request,) = sent
    return request


def test_the_default_model_has_room_to_think_and_answer(monkeypatch):
    """The default (Gemini 3.5 Flash-Lite) is sent its whole output window, not 1,024."""
    path, body = _sent(monkeypatch, None)

    assert 'gemini-3.5-flash-lite' in path
    assert body['generationConfig']['maxOutputTokens'] == 65536


@pytest.mark.parametrize(
    'model',
    [
        'gemini-helium',
        'gemini-4-neon',
        'gemini-4-hydrogen',
        'gemini-4-carbon',
        'gemini-3.8-flash',
        'gemini-3.6-flash',
    ],
)
def test_every_current_model_has_room_to_think_and_answer(monkeypatch, model):
    """Every other current model thinks too, and gets the same room."""
    assert _sent(monkeypatch, model)[1]['generationConfig']['maxOutputTokens'] == 65536


def test_a_retired_model_keeps_the_short_cap(monkeypatch):
    """A pipeline still on Gemini 2.5 Flash keeps the node's 1,024-token cap."""
    assert _sent(monkeypatch, 'gemini-2.5-flash')[1]['generationConfig']['maxOutputTokens'] == 1024
