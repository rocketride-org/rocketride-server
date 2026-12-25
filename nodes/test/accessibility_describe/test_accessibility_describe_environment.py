# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The engine's environment never moves the accessibility node's key, nor chooses its proxy or its CA bundle.

google-genai takes its address from ``GOOGLE_GEMINI_BASE_URL`` when it is
given none, and its own HTTP clients read the environment's proxy and CA
bundle (``SSL_CERT_FILE`` / ``SSL_CERT_DIR``, for its websocket and aiohttp
contexts too). The node gives the SDK its options (``HTTP_OPTIONS``): the
Gemini API by name, clients that trust no environment, and a CA context of
its own. These tests build the chat through the node's own IGlobal with the
real SDK, its HTTP transport replaced by a mock, and check where a request
goes and what the SDK built.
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

from rocketlib.testing.credentials import StandInServer

pytest.importorskip('google.genai')

NODE_DIR = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'accessibility_describe'
MODULE = 'accessibility_vision'
LOGICAL_TYPE = 'rocketride.accessibility_describe'
CHAT = 'chat'

KEY = 'gemini-test-connection-key'  # gitleaks:allow

#: A dead local address: a request the environment moved there is refused, never sent anywhere real.
DEAD = 'http://127.0.0.1:9'

#: A generateContent answer.
REPLY = {
    'candidates': [{'content': {'parts': [{'text': 'hello'}], 'role': 'model'}, 'finishReason': 'STOP'}],
    'usageMetadata': {'promptTokenCount': 3, 'candidatesTokenCount': 1, 'totalTokenCount': 4},
}


@pytest.fixture
def node(monkeypatch):
    """The node's IGlobal, begun on its connection, the SDK's HTTP client answering from a mock transport."""
    monkeypatch.setenv('GOOGLE_GEMINI_BASE_URL', DEAD)
    monkeypatch.delenv('GOOGLE_GENAI_HTTP_CLIENT', raising=False)
    requests = []

    def answer(request):
        requests.append(request)
        return httpx.Response(200, headers={'content-type': 'application/json'}, content=json.dumps(REPLY).encode())

    monkeypatch.setitem(sys.modules, 'depends', SimpleNamespace(depends=lambda *_: None))
    package = f'_{NODE_DIR.name}_environment_{uuid.uuid4().hex[:8]}'
    spec = importlib.util.spec_from_file_location(
        package, NODE_DIR / '__init__.py', submodule_search_locations=[str(NODE_DIR)]
    )
    monkeypatch.setitem(sys.modules, package, importlib.util.module_from_spec(spec))
    spec.loader.exec_module(sys.modules[package])
    module = importlib.import_module(f'{package}.{MODULE}')
    # The node's own options, with the mock transport added to the client the SDK builds from them
    options = dict(module.HTTP_OPTIONS)
    options['client_args'] = {**options['client_args'], 'transport': httpx.MockTransport(answer)}
    monkeypatch.setattr(module, 'HTTP_OPTIONS', options)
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
    return glb, requests


def test_the_key_goes_to_the_gemini_api_whatever_the_environment_names(node):
    """With GOOGLE_GEMINI_BASE_URL set, the request still goes to the Gemini API, carrying the connection's key."""
    glb, requests = node
    glb.beginGlobal()
    try:
        reply = getattr(glb, CHAT)._client.models.generate_content(model='gemini-2.5-flash', contents='Say hello.')
    finally:
        glb.endGlobal()

    assert reply.text == 'hello'
    (request,) = requests
    assert request.url.host == 'generativelanguage.googleapis.com'
    assert request.headers['x-goog-api-key'] == KEY


def test_the_sdk_is_given_the_api_and_clients_that_trust_no_environment(node):
    """The options behind the destination: the Gemini API by name, and both SDK clients built with trust_env off."""
    glb, _requests = node
    glb.beginGlobal()
    try:
        api = getattr(glb, CHAT)._client._api_client
        assert api._http_options.base_url == 'https://generativelanguage.googleapis.com/'
        assert api._httpx_client.trust_env is False
        assert api._async_httpx_client.trust_env is False
    finally:
        glb.endGlobal()


def test_the_client_builds_whatever_ca_bundle_the_environment_names(monkeypatch, node):
    """An SSL_CERT_FILE or SSL_CERT_DIR naming nothing does not stop the client: the node gives the SDK its CA context."""
    glb, _requests = node
    monkeypatch.setenv('SSL_CERT_FILE', '/nonexistent/ca.pem')
    monkeypatch.setenv('SSL_CERT_DIR', '/nonexistent/certs')
    glb.beginGlobal()
    try:
        assert getattr(glb, CHAT)._client is not None
    finally:
        glb.endGlobal()
