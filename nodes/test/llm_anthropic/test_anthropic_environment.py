# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The engine's environment never moves the Anthropic node's key to another address.

LangChain's ``ChatAnthropic`` takes its address from ``ANTHROPIC_API_URL``,
then ``ANTHROPIC_BASE_URL``, then ``LANGSMITH_GATEWAY`` when it is given none.
The node sends to its connection's base URL, or to the Anthropic API when the
connection names none, and builds its own HTTP client, which reads no proxy
from the environment. These tests set every one of those variables to a dead
local address, build the chat through the node's own IGlobal, send one request
through a mock transport, and check where it went.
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

NODE_DIR = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'llm_anthropic'

KEY = 'sk-ant-test-connection-key'  # gitleaks:allow

#: A dead local address: a request the environment moved there is refused, never sent anywhere real.
DEAD = 'http://127.0.0.1:9'

#: A Messages API answer.
REPLY = {
    'id': 'msg_1',
    'type': 'message',
    'role': 'assistant',
    'model': 'claude-sonnet-4-6',
    'content': [{'type': 'text', 'text': 'hello'}],
    'stop_reason': 'end_turn',
    'stop_sequence': None,
    'usage': {'input_tokens': 3, 'output_tokens': 1},
}


def _http_library():
    """The httpx flavour the anthropic SDK is built on (``httpx`` or ``httpx2``)."""
    lca = pytest.importorskip('langchain_anthropic.chat_models')
    client = type(lca._get_default_httpx_client(base_url=None))
    return importlib.import_module(
        next(c.__module__ for c in client.__mro__ if c.__module__.startswith('httpx')).split('.')[0]
    )


#: A model gateway in front of the Anthropic API, at a path of its own.
GATEWAY = 'https://gateway.example.test/anthropic'


@pytest.fixture
def connection():
    """The fields of the node's connection: its key, and no base URL."""
    return {'apikey': KEY}


@pytest.fixture
def node(monkeypatch, connection):
    """The node's IGlobal, begun on its connection, its HTTP client answering from a mock transport."""
    for name in ('ANTHROPIC_API_URL', 'ANTHROPIC_BASE_URL', 'LANGSMITH_GATEWAY'):
        monkeypatch.setenv(name, DEAD)
    lib = _http_library()
    record = SimpleNamespace(requests=[], clients=[])

    def answer(request):
        record.requests.append(request)
        return lib.Response(200, headers={'content-type': 'application/json'}, content=json.dumps(REPLY).encode())

    monkeypatch.setitem(sys.modules, 'depends', SimpleNamespace(depends=lambda *_: None))
    package = f'_anthropic_environment_{uuid.uuid4().hex[:8]}'
    spec = importlib.util.spec_from_file_location(
        package, NODE_DIR / '__init__.py', submodule_search_locations=[str(NODE_DIR)]
    )
    monkeypatch.setitem(sys.modules, package, importlib.util.module_from_spec(spec))
    spec.loader.exec_module(sys.modules[package])
    module = importlib.import_module(f'{package}.anthropic')
    real = module.DefaultHttpxClient

    def client(**kwargs):
        record.clients.append(kwargs)
        return real(transport=lib.MockTransport(answer), **kwargs)

    monkeypatch.setattr(module, 'DefaultHttpxClient', client)
    cls = importlib.import_module(f'{package}.IGlobal').IGlobal
    cls.server = StandInServer({'anthropic': connection})
    glb = cls()
    glb.glb = SimpleNamespace(
        controlId='c1', id='llm_1', name='llm_1', logicalType='llm_anthropic', physicalType='python',
        capabilities=0, connConfig={'model': 'claude-sonnet-4-6'},
    )  # fmt: skip
    glb.IEndpoint = SimpleNamespace(endpoint=SimpleNamespace(bag={}))
    glb.beginGlobal()
    yield glb, record
    glb.endGlobal()


def test_the_key_goes_to_the_anthropic_api_whatever_the_environment_names(node):
    """With every address variable set, the request still goes to api.anthropic.com on the node's own client."""
    glb, record = node

    reply = glb._chat._llm.bind(model='claude-sonnet-4-6', max_tokens=16).invoke('Say hello.')

    assert reply.content == 'hello'
    (request,) = record.requests
    assert request.url.host == 'api.anthropic.com'
    # The installed anthropic SDK sends the key as a bearer token
    assert request.headers['authorization'] == f'Bearer {KEY}'


def test_the_chat_names_the_anthropic_api_and_builds_a_client_that_trusts_no_environment(node):
    """The arguments behind the destination: the fixed base URL and the node's own client, built without the environment."""
    glb, record = node

    assert glb._chat._llm.anthropic_api_url == 'https://api.anthropic.com'
    # One client, built with no environment and a cookie store that keeps nothing (every domain refused)
    (built,) = record.clients
    assert set(built) == {'trust_env', 'cookies'}
    assert built['trust_env'] is False
    assert built['cookies']._policy.allowed_domains() == ()


@pytest.mark.parametrize('connection', [{'apikey': KEY, 'base_url': GATEWAY}])
def test_the_key_goes_to_the_base_url_the_connection_names(node):
    """A connection that names a gateway's base URL sends there, path kept, whatever the environment names."""
    glb, record = node

    reply = glb._chat._llm.bind(model='claude-sonnet-4-6', max_tokens=16).invoke('Say hello.')

    assert reply.content == 'hello'
    (request,) = record.requests
    assert str(request.url) == f'{GATEWAY}/v1/messages'
    assert request.headers['authorization'] == f'Bearer {KEY}'


@pytest.mark.parametrize('connection', [{'apikey': KEY, 'base_url': ''}])
def test_a_connection_with_an_empty_base_url_sends_to_the_anthropic_api(node):
    """An empty base URL is none: the request goes to api.anthropic.com, not to the environment's address."""
    glb, record = node

    glb._chat._llm.bind(model='claude-sonnet-4-6', max_tokens=16).invoke('Say hello.')

    (request,) = record.requests
    assert str(request.url) == 'https://api.anthropic.com/v1/messages'
