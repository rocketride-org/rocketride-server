# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The Gemini Vision request leaves a thinking model room to answer after it thinks.

Every current Gemini model thinks, and its thinking counts against
``max_output_tokens`` ("including thought tokens", https://aistudio.google.com/docs/thinking):
a cap the thinking fills returns a cut-off or empty answer. Each current model's
branch in the node's services.json pins its declared output window (65,536); the
request sends that window. A retired Gemini 2.5 keeps the
node's default of 4,096. The test reads what the node passes to google-genai.
"""

import base64
import importlib
import importlib.util
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
import rocketlib
from rocketlib.config import resolveConfig

from rocketlib.testing.credentials import StandInServer

NODE_DIR = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'llm_vision_gemini'
KEY = 'AIza-test-connection-key'  # gitleaks:allow

#: The arguments of every generate_content call the node made
SENT: list = []


class _Aio:
    """Stand-in for the client's async side."""

    async def aclose(self):
        pass


class _Client:
    """Stand-in for google-genai's Client: records what each request is sent with."""

    def __init__(self, **kwargs):
        self.aio = _Aio()
        self.models = SimpleNamespace(generate_content=self._generate)

    @staticmethod
    def _generate(**kwargs):
        SENT.append(kwargs)
        return SimpleNamespace(text='seen')

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def _sent(monkeypatch, model):
    """The config the node sends google-genai for one image question on ``model`` (None: the node's default)."""
    from rocketlib.process import ProcessApi
    from ai.common.schema import Question

    monkeypatch.setitem(sys.modules, 'depends', SimpleNamespace(depends=lambda *_: None))
    package = f'_llm_vision_gemini_cap_{uuid.uuid4().hex[:8]}'
    spec = importlib.util.spec_from_file_location(
        package, NODE_DIR / '__init__.py', submodule_search_locations=[str(NODE_DIR)]
    )
    monkeypatch.setitem(sys.modules, package, importlib.util.module_from_spec(spec))
    spec.loader.exec_module(sys.modules[package])
    monkeypatch.setattr(importlib.import_module(f'{package}.gemini_vision'), 'genai', SimpleNamespace(Client=_Client))
    cls = importlib.import_module(f'{package}.IGlobal').IGlobal
    cls.server = StandInServer(
        {'google': {'credentialMode': 'apiKey', 'apikey': KEY}}, scopes={'google': {'model': '*'}}
    )
    glb = cls()
    glb.glb = SimpleNamespace(
        controlId='c1', id='llm_1', name='llm_1', logicalType='rocketride.image_vision_gemini', physicalType='python',
        capabilities=0, connConfig={},
    )  # fmt: skip
    glb.IEndpoint = SimpleNamespace(endpoint=SimpleNamespace(bag={}))
    monkeypatch.setattr(type(glb), 'process', ProcessApi(), raising=False)
    glb.beginGlobal()
    SENT.clear()
    try:
        chat = glb._chat
        question = Question()
        question.addContext('data:image/png;base64,' + base64.b64encode(b'image').decode('ascii'))
        question.addQuestion('Describe this image.')
        schema = rocketlib.getServiceSchema('rocketride.image_vision_gemini')
        settings = resolveConfig(schema, {'model': model} if model else {})
        with chat.calling(chat.resolve_call(settings)):
            assert chat.chat(question).getText() == 'seen'
    finally:
        glb.endGlobal()
    (sent,) = SENT
    return sent


def test_the_default_model_has_room_to_think_and_answer(monkeypatch):
    """The default (Gemini Helium) is sent its whole output window."""
    sent = _sent(monkeypatch, None)

    assert sent['model'] == 'models/gemini-helium'
    assert sent['config']['max_output_tokens'] == 65536


@pytest.mark.parametrize(
    'model',
    [
        'models/gemini-4-neon',
        'models/gemini-4-hydrogen',
        'models/gemini-4-carbon',
        'models/gemini-3.8-flash',
        'models/gemini-3.6-flash',
        'models/gemini-3.5-flash-lite',
        'models/gemini-2.5-flash-lite',
    ],
)
def test_every_current_model_has_room_to_think_and_answer(monkeypatch, model):
    """Every other current model thinks too, and gets the same room."""
    assert _sent(monkeypatch, model)['config']['max_output_tokens'] == 65536


def test_a_retired_model_keeps_the_cap_it_had(monkeypatch):
    """A pipeline still on Gemini 2.5 Flash keeps the node's default cap."""
    assert _sent(monkeypatch, 'models/gemini-2.5-flash')['config']['max_output_tokens'] == 4096
