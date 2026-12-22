# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The engine's environment never chooses the OpenAI embedder's proxy or its address.

LangChain's ``OpenAIEmbeddings`` reads ``OPENAI_PROXY`` when it is given no
proxy, and the openai SDK's own HTTP client reads the environment's proxy and
CA bundle. The node gives each embedder an HTTP client of its own that trusts
no environment, and ``openai_proxy=None``. These tests build the embedder
through the node's own IGlobal with the real LangChain and openai classes,
the HTTP transport replaced by a mock, and check what was built and where
the embedder's first request went.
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

openai = pytest.importorskip('openai')
langchain_openai = pytest.importorskip('langchain_openai')
httpx = pytest.importorskip('httpx')

NODE_DIR = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'embedding_openai'

KEY = 'sk-test-connection-key'  # gitleaks:allow

#: A dead local address: a request the environment moved there is refused, never sent anywhere real.
DEAD = 'http://127.0.0.1:9'

#: An embeddings answer.
REPLY = {
    'object': 'list',
    'data': [{'object': 'embedding', 'index': 0, 'embedding': [0.0, 1.0, 2.0]}],
    'model': 'text-embedding-3-small',
    'usage': {'prompt_tokens': 1, 'total_tokens': 1},
}


@pytest.fixture
def node(monkeypatch):
    """The node's IGlobal, begun, its embedders' HTTP clients answering from a mock transport."""
    monkeypatch.setenv('OPENAI_PROXY', DEAD)
    record = SimpleNamespace(requests=[], clients=[])

    def answer(request):
        record.requests.append(request)
        return httpx.Response(200, headers={'content-type': 'application/json'}, content=json.dumps(REPLY).encode())

    monkeypatch.setitem(sys.modules, 'depends', SimpleNamespace(depends=lambda *_: None))
    package = f'_embedding_openai_environment_{uuid.uuid4().hex[:8]}'
    spec = importlib.util.spec_from_file_location(
        package, NODE_DIR / '__init__.py', submodule_search_locations=[str(NODE_DIR)]
    )
    monkeypatch.setitem(sys.modules, package, importlib.util.module_from_spec(spec))
    spec.loader.exec_module(sys.modules[package])
    wrapper = importlib.import_module(f'{package}.OpenAIEmbeddingWrapper')

    def client(**kwargs):
        built = openai.DefaultHttpxClient(transport=httpx.MockTransport(answer), **kwargs)
        record.clients.append((kwargs, built))
        return built

    monkeypatch.setattr(wrapper, 'DefaultHttpxClient', client)
    # The probe embeds one word through the embedder's own openai client, without LangChain's tokenizer
    monkeypatch.setattr(
        langchain_openai.OpenAIEmbeddings,
        'embed_query',
        lambda self, text: (
            self.client.create(input=[text], model=self.model, encoding_format='float').data[0].embedding
        ),
    )
    cls = importlib.import_module(f'{package}.IGlobal').IGlobal
    cls.server = StandInServer({'openai': {'apikey': KEY}}, scopes={'openai': {'model': '*'}})
    glb = cls()
    glb.glb = SimpleNamespace(
        controlId='c1', id='embedding_1', name='embedding_1', logicalType='rocketride.embedding_openai', physicalType='python',
        capabilities=0, connConfig={},
    )  # fmt: skip
    glb.IEndpoint = SimpleNamespace(endpoint=SimpleNamespace(bag={}))
    glb.beginGlobal()
    yield glb, record
    glb.endGlobal()


def test_the_embedder_sends_to_openai_on_its_own_client_whatever_openai_proxy_names(node):
    """With OPENAI_PROXY set, the embedder still builds, and its probe goes to api.openai.com on the node's client."""
    glb, record = node

    entry = glb.embedding._model('text-embedding-3-small')

    assert entry['vectorSize'] == 3
    (request,) = record.requests
    assert request.url.host == 'api.openai.com'
    assert request.headers['authorization'] == f'Bearer {KEY}'


def test_the_embedder_is_given_its_own_client_that_trusts_no_environment_and_no_proxy(node):
    """The arguments behind it: a client built with trust_env off, handed to the embedder, and openai_proxy None."""
    glb, record = node

    embedding = glb.embedding._model('text-embedding-3-small')['embedding']

    ((kwargs, built),) = record.clients
    # The store every node client is given keeps none: its policy admits no domain
    assert kwargs.pop('cookies')._policy.allowed_domains() == ()
    assert kwargs == {'trust_env': False}
    assert embedding.http_client is built
    assert embedding.openai_proxy is None
