# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The OpenAI Vision node fetches its ``openai`` connection once, in beginGlobal, and builds its clients."""

import importlib
import importlib.util
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
import rocketlib
from rocketlib.config import resolveConfig

from ai.common.schema import Question
from rocketlib.testing.credentials import CredentialRefused, StandInServer

NODE_DIR = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'llm_vision_openai'

#: The key of the node's OpenAI connection, as the stand-in server serves it
KEY = 'sk-test-connection-key'  # gitleaks:allow

#: Every client the node built
BUILT: list = []


class _Client:
    """Stand-in for the openai client: records its arguments and its close, and answers every completion."""

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.closed = False
        reply = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='seen'))])
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=lambda **_: reply))
        BUILT.append(self)

    def close(self):
        self.closed = True


def _iglobal(monkeypatch, server):
    """The node's IGlobal, loaded as a package of its own, with ``server`` as its server."""
    monkeypatch.setitem(sys.modules, 'depends', SimpleNamespace(depends=lambda *_: None))
    package = f'_llm_vision_openai_{uuid.uuid4().hex[:8]}'
    spec = importlib.util.spec_from_file_location(
        package, NODE_DIR / '__init__.py', submodule_search_locations=[str(NODE_DIR)]
    )
    monkeypatch.setitem(sys.modules, package, importlib.util.module_from_spec(spec))
    spec.loader.exec_module(sys.modules[package])
    monkeypatch.setattr(importlib.import_module(f'{package}.openai_vision').openai_sdk, 'OpenAI', _Client)
    cls = importlib.import_module(f'{package}.IGlobal').IGlobal
    cls.server = server
    glb = cls()
    glb.glb = SimpleNamespace(
        controlId='c1', id='llm_1', name='llm_1', logicalType='rocketride.image_vision_openai', physicalType='python',
        capabilities=0, connConfig={},
    )  # fmt: skip
    glb.IEndpoint = SimpleNamespace(endpoint=SimpleNamespace(bag={}))
    BUILT.clear()
    return glb


def test_the_key_is_fetched_once_and_each_attempt_closes_its_client(monkeypatch):
    server = StandInServer({'openai': {'apikey': KEY}}, scopes={'openai': {'model': '*'}})
    glb = _iglobal(monkeypatch, server)

    glb.beginGlobal()
    assert server.fetches == ['openai'], 'one fetch, in beginGlobal'

    chat = glb._chat
    question = Question()
    question.addContext('data:image/png;base64,AAAA')
    question.addQuestion('What is in this image?')
    with chat.calling(
        chat.resolve_call(resolveConfig(rocketlib.getServiceSchema('rocketride.image_vision_openai'), {}))
    ):
        assert chat.chat(question).getText() == 'seen'
    glb.endGlobal()

    assert server.fetches == ['openai'], 'none per request'
    assert [client.kwargs['api_key'] for client in BUILT] == [KEY]
    assert BUILT[0].closed, 'the attempt closed its client'


def test_a_refused_fetch_fails_begin_global(monkeypatch):
    server = StandInServer({'openai': {'apikey': KEY}}, scopes={'openai': {'model': '*'}})
    server.refuse('openai', 'not_chosen', 'No connection is chosen for this node')
    glb = _iglobal(monkeypatch, server)

    with pytest.raises(CredentialRefused, match='No connection is chosen'):
        glb.beginGlobal()
    assert getattr(glb, '_chat', None) is None


def test_the_node_imports_nothing_of_the_egress_proxy():
    """Nothing of the egress proxy; from ``egress_chat`` only the provider-message sanitizer."""
    for path in NODE_DIR.glob('*.py'):
        source = path.read_text(encoding='utf-8')
        assert 'ai.credentials' not in source, path.name
        named = [line.strip() for line in source.splitlines() if 'egress_chat' in line]
        assert all(line == 'from ai.common.egress_chat import sanitize_provider_message' for line in named), path.name
