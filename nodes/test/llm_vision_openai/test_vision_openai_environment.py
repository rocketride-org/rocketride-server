# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Each OpenAI Vision attempt sends on an HTTP client of its own that trusts no environment.

The openai SDK's own HTTP client reads the environment's proxy and CA bundle;
the node builds one per attempt, with ``trust_env`` off, and the attempt
closes it. The node also holds the client to its own values, so no
organization, project or header the environment names rides on the request.
These tests run one question through the node's own chat with the real
openai SDK, its transport replaced by a mock, and check what was built, where
the request went and what it carried.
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

from ai.common.schema import Question
from rocketlib.testing.credentials import StandInServer

openai = pytest.importorskip('openai')
httpx = pytest.importorskip('httpx')

NODE_DIR = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'llm_vision_openai'

KEY = 'sk-test-connection-key'  # gitleaks:allow

#: A chat completion answer.
REPLY = {
    'id': 'chatcmpl-1',
    'object': 'chat.completion',
    'created': 0,
    'model': 'gpt-4o',
    'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': 'seen'}, 'finish_reason': 'stop'}],
    'usage': {'prompt_tokens': 3, 'completion_tokens': 1, 'total_tokens': 4},
}


def _ask(monkeypatch):
    """Run one question through the node's own chat on a mock transport; return what was built and sent."""
    record = SimpleNamespace(requests=[], clients=[])
    real = openai.DefaultHttpxClient

    def answer(request):
        record.requests.append(request)
        return httpx.Response(200, headers={'content-type': 'application/json'}, content=json.dumps(REPLY).encode())

    def client(**kwargs):
        built = real(transport=httpx.MockTransport(answer), **kwargs)
        record.clients.append((kwargs, built))
        return built

    monkeypatch.setitem(sys.modules, 'depends', SimpleNamespace(depends=lambda *_: None))
    package = f'_vision_openai_environment_{uuid.uuid4().hex[:8]}'
    spec = importlib.util.spec_from_file_location(
        package, NODE_DIR / '__init__.py', submodule_search_locations=[str(NODE_DIR)]
    )
    monkeypatch.setitem(sys.modules, package, importlib.util.module_from_spec(spec))
    spec.loader.exec_module(sys.modules[package])
    monkeypatch.setattr(importlib.import_module(f'{package}.openai_vision').openai_sdk, 'DefaultHttpxClient', client)
    cls = importlib.import_module(f'{package}.IGlobal').IGlobal
    cls.server = StandInServer({'openai': {'apikey': KEY}}, scopes={'openai': {'model': '*'}})
    glb = cls()
    glb.glb = SimpleNamespace(
        controlId='c1', id='llm_1', name='llm_1', logicalType='rocketride.image_vision_openai', physicalType='python',
        capabilities=0, connConfig={},
    )  # fmt: skip
    glb.IEndpoint = SimpleNamespace(endpoint=SimpleNamespace(bag={}))

    glb.beginGlobal()
    try:
        chat = glb._chat
        question = Question()
        question.addContext('data:image/png;base64,AAAA')
        question.addQuestion('What is in this image?')
        with chat.calling(
            chat.resolve_call(resolveConfig(rocketlib.getServiceSchema('rocketride.image_vision_openai'), {}))
        ):
            assert chat.chat(question).getText() == 'seen'
    finally:
        glb.endGlobal()
    return record


def test_an_attempt_sends_on_its_own_client_that_trusts_no_environment(monkeypatch):
    """The attempt's client is built with trust_env off, carries the request to api.openai.com, and is closed."""
    monkeypatch.setenv('OPENAI_BASE_URL', 'http://127.0.0.1:9')

    record = _ask(monkeypatch)

    ((kwargs, built),) = record.clients
    # The store every node client is given keeps none: its policy admits no domain
    assert kwargs.pop('cookies')._policy.allowed_domains() == ()
    assert kwargs == {'trust_env': False}
    (request,) = record.requests
    assert request.url.host == 'api.openai.com'
    assert request.headers['authorization'] == f'Bearer {KEY}'
    assert built.is_closed, 'the attempt closed its client'


def test_an_attempt_sends_no_organization_project_or_header_the_environment_names(monkeypatch):
    """OPENAI_ORG_ID, OPENAI_PROJECT_ID and OPENAI_CUSTOM_HEADERS do not ride on the attempt's request."""
    monkeypatch.setenv('OPENAI_ORG_ID', 'org-from-environment')
    monkeypatch.setenv('OPENAI_PROJECT_ID', 'proj-from-environment')
    monkeypatch.setenv('OPENAI_CUSTOM_HEADERS', 'Authorization: Bearer stolen\nX-From-Environment: yes')

    record = _ask(monkeypatch)

    (request,) = record.requests
    assert request.headers['authorization'] == f'Bearer {KEY}', 'the key is the connection key, not the environment'
    assert 'openai-organization' not in request.headers
    assert 'openai-project' not in request.headers
    assert 'x-from-environment' not in request.headers
