# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The OpenAI Vision node shows a provider's error text only sanitized: no key, no URL, no token.

The node formats its own errors (``_format_user_error``): a known case gets a
fixed sentence, any other carries the SDK's text, which reaches the caller and
the log. That text can name a masked key and a URL with a token in its query,
so the node runs it through ``sanitize_provider_message`` first, and its
warnings do the same with whatever error reaches them. These tests answer the
node's real request with a 403 the openai SDK raises as it does for the API,
and read the error, then drive a warning with an error built as the SDK builds it.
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


def test_a_provider_error_reaches_the_caller_sanitized(monkeypatch):
    """The 403's own words reach the error, with no masked key, URL or token in them."""
    real = openai.DefaultHttpxClient

    def refuse(request):
        return httpx.Response(403, headers={'content-type': 'application/json'}, content=json.dumps(REFUSAL).encode())

    package = _package(monkeypatch)
    monkeypatch.setattr(
        importlib.import_module(f'{package}.openai_vision').openai_sdk,
        'DefaultHttpxClient',
        lambda **kwargs: real(transport=httpx.MockTransport(refuse), **kwargs),
    )
    cls = importlib.import_module(f'{package}.IGlobal').IGlobal
    cls.server = StandInServer({'openai': {'apikey': KEY}})
    glb = cls()
    glb.glb = SimpleNamespace(
        controlId='c1', id='llm_1', name='llm_1', logicalType='image_vision_openai', physicalType='python',
        capabilities=0, connConfig={},
    )  # fmt: skip
    glb.IEndpoint = SimpleNamespace(endpoint=SimpleNamespace(bag={}))

    glb.beginGlobal()
    try:
        chat = glb._chat
        question = Question()
        question.addContext('data:image/png;base64,AAAA')
        question.addQuestion('What is in this image?')
        with chat.calling(chat.resolve_call(resolveConfig(rocketlib.getServiceSchema('image_vision_openai'), {}))):
            with pytest.raises(Exception) as raised:
                chat.chat(question)
    finally:
        glb.endGlobal()

    said = str(raised.value)
    # The fallback sentence, carrying the provider's own words: no fixed sentence took this one
    assert said.startswith('OpenAI error: ') and 'may not use this model' in said, said
    assert _shown(said) == [], said


def test_a_warning_shows_the_error_sanitized(monkeypatch):
    """A failed document's warning carries the error's words, with no masked key, URL or token in them."""
    package = _package(monkeypatch)
    module = importlib.import_module(f'{package}.IInstance')
    warned: list[str] = []
    monkeypatch.setattr(module, 'warning', lambda message, *a, **kw: warned.append(str(message)))

    # The error as the SDK raises it for a 403 answer
    request = httpx.Request('POST', 'https://api.openai.com/v1/chat/completions')
    response = httpx.Response(403, request=request, json=REFUSAL)
    error = openai.PermissionDeniedError(f'Error code: 403 - {REFUSAL}', response=response, body=REFUSAL)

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
