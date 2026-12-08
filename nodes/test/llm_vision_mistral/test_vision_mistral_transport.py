# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The Mistral Vision node's requests go through its own HTTP client, to the Mistral API it names.

mistralai 3 is built on ``httpx2``: the node builds an ``httpx2`` client that
reads nothing from the environment, gives it to the SDK, names the API it
reaches, and closes the client when the chat ends. These tests run the real
Mistral SDK (``chat.complete``) on the node's own client, its transport
replaced by an ``httpx2.MockTransport``, so nothing is sent. The SDK reads no
variable for its server (only ``MISTRAL_API_KEY``, and only when no key is
given), so the host is checked as the node names it.
"""

import importlib
import importlib.util
import json
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from rocketlib.testing.credentials import StandInServer

httpx2 = pytest.importorskip('httpx2')

NODE_DIR = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'llm_vision_mistral'
LOGICAL_TYPE = 'image_vision_mistral'

#: The key of the node's Mistral connection, as the stand-in server serves it
KEY = 'mistral-test-connection-key'  # gitleaks:allow

#: A chat completion as the Mistral API answers it.
REPLY = {
    'id': 'cmpl-1',
    'object': 'chat.completion',
    'created': 0,
    'model': 'mistral-small-latest',
    'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': 'hello'}, 'finish_reason': 'stop'}],
    'usage': {'prompt_tokens': 3, 'completion_tokens': 1, 'total_tokens': 4},
}


@pytest.fixture
def sent(monkeypatch):
    """Every request the node's client sent, and every httpx2 client built with its arguments."""
    record = SimpleNamespace(requests=[], clients=[])
    real = httpx2.Client

    def answer(request):
        record.requests.append(request)
        return httpx2.Response(200, headers={'content-type': 'application/json'}, content=json.dumps(REPLY).encode())

    def client(**kwargs):
        built = real(transport=httpx2.MockTransport(answer), **kwargs)
        record.clients.append((kwargs, built))
        return built

    monkeypatch.setattr(httpx2, 'Client', client)
    return record


def _chat(monkeypatch):
    """The chat the node's IGlobal builds on its connection, with the real Mistral SDK."""
    monkeypatch.setitem(sys.modules, 'depends', SimpleNamespace(depends=lambda *_: None))
    package = f'_vision_mistral_transport_{uuid.uuid4().hex[:8]}'
    spec = importlib.util.spec_from_file_location(
        package, NODE_DIR / '__init__.py', submodule_search_locations=[str(NODE_DIR)]
    )
    monkeypatch.setitem(sys.modules, package, importlib.util.module_from_spec(spec))
    spec.loader.exec_module(sys.modules[package])
    cls = importlib.import_module(f'{package}.IGlobal').IGlobal
    cls.server = StandInServer({'mistral': {'apikey': KEY}})
    glb = cls()
    glb.glb = SimpleNamespace(
        controlId='c1', id='llm_1', name='llm_1', logicalType=LOGICAL_TYPE, physicalType='python',
        capabilities=0, connConfig={},
    )  # fmt: skip
    glb.IEndpoint = SimpleNamespace(endpoint=SimpleNamespace(bag={}))
    glb.beginGlobal()
    return glb


def test_the_sdk_sends_through_the_nodes_own_httpx2_client_to_the_mistral_api(monkeypatch, sent):
    """chat.complete goes out on the node's httpx2 client (no environment read), to api.mistral.ai, with the key."""
    glb = _chat(monkeypatch)
    try:
        sdk = glb._chat._client
        # Before anything is sent: the SDK holds the node's own client, so nothing can leave on one of the SDK's
        assert len(sent.clients) == 1, 'the node built no httpx2 client'
        kwargs, built = sent.clients[0]
        assert sdk.sdk_configuration.client is built
        assert kwargs.get('trust_env') is False
        # The store this client keeps no cookie with: its policy admits no domain
        assert kwargs['cookies']._policy.allowed_domains() == ()
        assert sdk.sdk_configuration.server_url == 'https://api.mistral.ai'

        reply = sdk.chat.complete(model='mistral-small-latest', messages=[{'role': 'user', 'content': 'Say hello.'}])
    finally:
        glb.endGlobal()

    assert reply.choices[0].message.content == 'hello'
    (request,) = sent.requests
    assert request.url.host == 'api.mistral.ai'
    assert request.headers['authorization'] == f'Bearer {KEY}'
    assert built.is_closed, 'endGlobal closed the node client'


def test_the_http_client_is_closed_even_when_the_sdk_fails_to_close(monkeypatch, sent):
    """close() closes the node's own client even when leaving the SDK's context raises."""
    glb = _chat(monkeypatch)
    chat = glb._chat
    _kwargs, built = sent.clients[0]

    def fail(*args):
        raise RuntimeError('the SDK failed to close')

    chat._client.__exit__ = fail
    with pytest.raises(RuntimeError, match='failed to close'):
        chat.close()
    assert built.is_closed
