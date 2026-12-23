# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The OpenAI embedding node fetches its ``openai`` connection once, in beginGlobal, and builds its embedders."""

import importlib
import importlib.util
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from rocketlib.testing.credentials import CredentialRefused, StandInServer

from ai.common.schema import Doc, Question

NODE_DIR = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'embedding_openai'

#: The key of the node's OpenAI connection, as the stand-in server serves it
KEY = 'sk-test-connection-key'  # gitleaks:allow

#: Every embedder the node built
BUILT: list = []

#: What the connection allows: every model
EVERY_MODEL = {'openai': {'model': '*'}}


class _Embeddings:
    """Stand-in for langchain_openai's OpenAIEmbeddings: records its arguments and the close of its OpenAI client."""

    embedding_ctx_length = 8191

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.closed = False
        self.client = SimpleNamespace(_client=self)
        self.http_async_client = kwargs.get('http_async_client')
        BUILT.append(self)

    def embed_query(self, text):
        return [0.0, 1.0, 2.0]

    def close(self):
        self.closed = True


def _iglobal(monkeypatch, server):
    """The node's IGlobal, loaded as a package of its own, with ``server`` as its server."""
    monkeypatch.setitem(sys.modules, 'depends', SimpleNamespace(depends=lambda *_: None))
    package = f'_embedding_openai_{uuid.uuid4().hex[:8]}'
    spec = importlib.util.spec_from_file_location(
        package, NODE_DIR / '__init__.py', submodule_search_locations=[str(NODE_DIR)]
    )
    monkeypatch.setitem(sys.modules, package, importlib.util.module_from_spec(spec))
    spec.loader.exec_module(sys.modules[package])
    monkeypatch.setattr(importlib.import_module(f'{package}.OpenAIEmbeddingWrapper'), 'OpenAIEmbeddings', _Embeddings)
    cls = importlib.import_module(f'{package}.IGlobal').IGlobal
    cls.server = server
    glb = cls()
    glb.glb = SimpleNamespace(
        controlId='c1', id='embedding_1', name='embedding_1', logicalType='rocketride.embedding_openai', physicalType='python',
        capabilities=0, connConfig={},
    )  # fmt: skip
    glb.IEndpoint = SimpleNamespace(endpoint=SimpleNamespace(bag={}))
    BUILT.clear()
    return glb


def test_the_key_is_fetched_once_and_the_clients_closed_at_the_end(monkeypatch):
    server = StandInServer({'openai': {'apikey': KEY}}, scopes=EVERY_MODEL)
    glb = _iglobal(monkeypatch, server)

    glb.beginGlobal()
    assert glb.embedding.getVectorSize('text-embedding-3-small') == 3
    assert server.fetches == ['openai'], 'one fetch, in beginGlobal'
    assert [embedder.kwargs['openai_api_key'] for embedder in BUILT] == [KEY]
    assert [embedder.kwargs['base_url'] for embedder in BUILT] == ['https://api.openai.com/v1']

    # The embedder's async client is its own, and reads nothing from the environment either
    async_client = BUILT[0].kwargs['http_async_client']
    assert async_client.trust_env is False and not async_client.is_closed

    glb.endGlobal()
    assert BUILT[0].closed, 'endGlobal closed the client'
    assert async_client.is_closed, 'endGlobal closed the async client'


def test_a_failed_probe_closes_its_embedder_and_a_later_success_is_cached(monkeypatch):
    glb = _iglobal(monkeypatch, StandInServer({'openai': {'apikey': KEY}}, scopes=EVERY_MODEL))
    glb.beginGlobal()

    def refused(_text):
        raise RuntimeError('the provider refused the probe')

    monkeypatch.setattr(_Embeddings, 'embed_query', lambda self, text: refused(text))
    with pytest.raises(RuntimeError, match='refused the probe'):
        glb.embedding.getVectorSize('text-embedding-3-small')
    [failed] = BUILT
    assert failed.closed, 'the embedder the failed probe built is closed'
    assert failed.http_async_client.is_closed, 'and its async client'

    monkeypatch.setattr(_Embeddings, 'embed_query', lambda self, text: [0.0, 1.0])
    assert glb.embedding.getVectorSize('text-embedding-3-small') == 2
    assert glb.embedding.getVectorSize('text-embedding-3-small') == 2
    assert len(BUILT) == 2 and not BUILT[1].closed, 'the successful embedder is built once and kept'

    glb.endGlobal()
    assert BUILT[1].closed


def test_the_key_goes_to_openai_whatever_the_engine_environment_names(monkeypatch):
    """An OPENAI_BASE_URL (or OPENAI_API_BASE) in the engine's environment never redirects the connection's key."""
    real = pytest.importorskip('langchain_openai').OpenAIEmbeddings
    for name in ('OPENAI_BASE_URL', 'OPENAI_API_BASE'):
        monkeypatch.setenv(name, 'https://elsewhere.example/v1')
    glb = _iglobal(monkeypatch, StandInServer({'openai': {'apikey': KEY}}, scopes=EVERY_MODEL))
    # The real embedder, its probe answered here so nothing is sent
    wrapper = importlib.import_module(type(glb).__module__.rsplit('.', 1)[0] + '.OpenAIEmbeddingWrapper')
    monkeypatch.setattr(wrapper, 'OpenAIEmbeddings', real)
    monkeypatch.setattr(real, 'embed_query', lambda self, text: [0.0, 1.0])
    glb.beginGlobal()
    try:
        embedding = glb.embedding._model('text-embedding-3-small')['embedding']
        assert str(embedding.client._client.base_url) == 'https://api.openai.com/v1/'
        assert str(embedding.async_client._client.base_url) == 'https://api.openai.com/v1/'
    finally:
        glb.endGlobal()


def test_a_refused_fetch_fails_begin_global(monkeypatch):
    server = StandInServer({'openai': {'apikey': KEY}}, scopes=EVERY_MODEL)
    server.refuse('openai', 'not_chosen', 'No connection is chosen for this node')
    glb = _iglobal(monkeypatch, server)

    with pytest.raises(CredentialRefused, match='No connection is chosen'):
        glb.beginGlobal()
    assert glb.embedding is None


def test_the_node_imports_nothing_of_the_egress_proxy():
    for path in NODE_DIR.glob('*.py'):
        source = path.read_text(encoding='utf-8')
        assert 'ai.credentials' not in source and 'egress_chat' not in source, path.name


def test_a_model_the_connection_does_not_allow_is_refused_before_an_embedder_is_built(monkeypatch):
    server = StandInServer({'openai': {'apikey': KEY}}, scopes={'openai': {'model': ['text-embedding-3-small']}})
    glb = _iglobal(monkeypatch, server)
    glb.beginGlobal()

    with pytest.raises(CredentialRefused) as refused:
        glb.embedding.getVectorSize('text-embedding-3-large')
    assert refused.value.code == 'not_allowed'
    assert 'text-embedding-3-large' in str(refused.value)

    question = Question()
    question.addQuestion('What is 2+2?')
    with pytest.raises(CredentialRefused):
        glb.embedding.encodeQuestion(question, 'text-embedding-3-large')
    with pytest.raises(CredentialRefused):
        glb.embedding.encodeChunks([Doc(page_content='a chunk')], 'text-embedding-3-large')
    assert BUILT == [], 'an embedder was built, and its probe sent, for a model the connection does not allow'

    # The model it allows is embedded
    assert glb.embedding.getVectorSize('text-embedding-3-small') == 3
    assert len(BUILT) == 1
    glb.endGlobal()
