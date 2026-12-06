# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The OpenAI embedding node reaches OpenAI through its connection at the egress proxy, never with a key of its own.

The node's service declares an ``openai`` credential and no key, so its
config holds none. ``IGlobal.beginGlobal`` hands the wrapper
``self.server.credential()``; every ``OpenAIEmbeddings`` it builds (one per
model a call asks for) is aimed at the connection's proxy URL with a
placeholder key and sends through the same two httpx clients, which carry
the proxy's hooks (``ai.egress.sdk.sdk_http_clients``). These tests run the
real LangChain and ``openai`` clients against a stand-in proxy on a local
port and check what reached it. An embedding request never streams.
"""

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import rocketlib
from rocketlib import gateway
from rocketlib.config import ConfigError, resolveConfig
from rocketlib.gateway import GatewayError

from ai.common.schema import Doc, Question
from ai.egress.client import PLACEHOLDER_KEY
from ai.egress.http_relay import CREDENTIAL_HEADER, ENGINE_HEADER
from ai.modules.task.task_convert import convert_pipeline

from test._egress import ENGINE_TOKEN, LABEL, StandInProxy, egress_credential
from test.framework.discovery import _parse_service_json

NODES_SRC = Path(__file__).resolve().parents[2] / 'src' / 'nodes'
while str(NODES_SRC) in sys.path:
    sys.path.remove(str(NODES_SRC))
sys.path.insert(0, str(NODES_SRC))

from embedding_openai import OpenAIEmbeddingWrapper as wrapper_module  # noqa: E402
from embedding_openai.IGlobal import IGlobal  # noqa: E402

_LOGICAL_TYPE = 'embedding_openai'

#: The connection's path at the proxy: the type's name and its clientBase.
_BASE = '/h/openai/v1'

#: What the stand-in answers an embedding request (one input) with.
_EMBEDDING = {
    'object': 'list',
    'data': [{'object': 'embedding', 'index': 0, 'embedding': [0.1, 0.2, 0.3]}],
    'model': 'text-embedding-3-small',
    'usage': {'prompt_tokens': 1, 'total_tokens': 1},
}


def _wrapper(url: str):
    """The wrapper as the IGlobal builds it, on a connection whose proxy URL is ``url``."""
    view = resolveConfig(rocketlib.getServiceSchema(_LOGICAL_TYPE), {})
    return wrapper_module.OpenAIEmbeddingWrapper(
        _LOGICAL_TYPE, view.restricted(refuse_params=True), {}, egress_credential(url)
    )


def _assert_through_the_proxy(request):
    """One request reached the connection's URL with the label, the engine's token and the placeholder key only."""
    headers = request['headers']
    assert request['path'] == f'{_BASE}/embeddings'
    assert headers[CREDENTIAL_HEADER] == LABEL
    assert headers[ENGINE_HEADER] == ENGINE_TOKEN
    assert headers['authorization'] == f'Bearer {PLACEHOLDER_KEY}'


# =============================================================================
# The declaration
# =============================================================================


def test_the_service_declares_an_openai_credential_and_no_key():
    service = _parse_service_json(str(NODES_SRC / _LOGICAL_TYPE / 'services.json'))

    assert service['credentials'] == {'type': 'openai'}
    assert 'apikey' not in json.dumps([service['properties'], service['propertyDefinitions']])
    # A pipe written with a key converts: the key is dropped, never refused
    assert 'apikey' in service['legacy']['dropped']
    assert all('apikey' not in profile for profile in service['legacy']['profiles'].values())


def test_the_config_holds_no_key():
    with pytest.raises(ConfigError, match='apikey'):
        resolveConfig(rocketlib.getServiceSchema(_LOGICAL_TYPE), {'apikey': 'sk-REAL-key'})


def test_a_pipe_saved_with_a_key_converts_with_one_warning():
    stored = {'model': 'text-embedding-3-large', 'apikey': '${ROCKETRIDE_EMBEDDING_OPENAI_APIKEY}'}
    pipeline = {
        'name': 'T',
        'project_id': 't',
        'components': [{'id': 'c1', 'provider': _LOGICAL_TYPE, 'name': 'E', 'config': stored}],
    }

    result = convert_pipeline(pipeline)

    assert not result.errors and result.touched
    assert result.pipeline['components'][0]['config'] == {'model': 'text-embedding-3-large'}
    assert [w['message'] for w in result.warnings] == [
        f'removed apikey, which {_LOGICAL_TYPE} no longer takes; the rest of its config is kept as written'
    ]


# =============================================================================
# The embedders, through a stand-in proxy
# =============================================================================


def test_an_openai_proxy_in_the_environment_does_not_break_the_embedder(monkeypatch):
    # LangChain reads OPENAI_PROXY when none is given and refuses a model with both a proxy
    # and the clients: the wrapper passes None, so the variable cannot stop the node
    monkeypatch.setenv('OPENAI_PROXY', 'http://proxy.example:3128')
    with StandInProxy(_EMBEDDING) as proxy:
        wrapper = _wrapper(proxy.url(_BASE))
        assert wrapper.getVectorSize('text-embedding-3-small') == 3
    (request,) = proxy.requests
    _assert_through_the_proxy(request)


def test_the_probe_and_a_question_go_to_the_connections_url_with_the_label_and_no_key():
    with StandInProxy(_EMBEDDING) as proxy:
        wrapper = _wrapper(proxy.url(_BASE))
        size = wrapper.getVectorSize('text-embedding-3-small')
        question = Question()
        question.addQuestion('what is it?')
        wrapper.encodeQuestion(question, 'text-embedding-3-small')

    assert size == 3
    assert question.questions[0].embedding == [0.1, 0.2, 0.3]
    probe, asked = proxy.requests
    for request in (probe, asked):
        _assert_through_the_proxy(request)
        assert request['body']['model'] == 'text-embedding-3-small'


def test_document_chunks_go_through_the_proxy_too():
    with StandInProxy(_EMBEDDING) as proxy:
        wrapper = _wrapper(proxy.url(_BASE))
        chunks = [Doc(page_content='RocketRide moves data through pipelines.')]
        wrapper.encodeChunks(chunks, 'text-embedding-3-small')

    assert chunks[0].embedding == [0.1, 0.2, 0.3]
    # The probe that sized the model, then the chunk
    assert len(proxy.requests) == 2
    for request in proxy.requests:
        _assert_through_the_proxy(request)


def test_every_models_embedder_sends_through_the_same_egress_clients():
    with StandInProxy(_EMBEDDING) as proxy:
        wrapper = _wrapper(proxy.url(_BASE))
        wrapper.getVectorSize('text-embedding-3-small')
        wrapper.getVectorSize('text-embedding-3-large')

    embedders = [wrapper._models[model]['embedding'] for model in ('text-embedding-3-small', 'text-embedding-3-large')]
    for embedder in embedders:
        assert embedder.openai_api_base == proxy.url(_BASE)
        assert embedder.openai_api_key.get_secret_value() == PLACEHOLDER_KEY
        assert embedder.http_client is wrapper._http_client
        assert embedder.http_async_client is wrapper._http_async_client
    assert [r['body']['model'] for r in proxy.requests] == ['text-embedding-3-small', 'text-embedding-3-large']


def test_a_request_keeps_the_sdks_own_timeout_not_httpxs_default():
    """
    The egress clients set no timeout; OpenAIEmbeddings sends its own with each request, as before the proxy.

    LangChain builds its openai client with ``timeout=request_timeout`` (None
    unless set) and openai's ``_build_request`` passes that timeout on every
    request, so no request falls back to httpx's 5 s default.
    """
    sent = []
    with StandInProxy(_EMBEDDING) as proxy:
        wrapper = _wrapper(proxy.url(_BASE))
        wrapper._http_client.event_hooks['request'].append(lambda request: sent.append(request.extensions['timeout']))
        wrapper.getVectorSize('text-embedding-3-small')

    assert sent == [{'connect': None, 'read': None, 'write': None, 'pool': None}]


def test_closing_the_wrapper_closes_the_client_every_embedder_sends_through():
    with StandInProxy(_EMBEDDING) as proxy:
        wrapper = _wrapper(proxy.url(_BASE))
        wrapper.close()

    assert wrapper._http_client.is_closed


# =============================================================================
# The IGlobal: an embedder on the node's connection, or none
# =============================================================================


class _Gateway:
    """The engine's installed gateway, as far as the IGlobal reads it: a connection's proxy URL."""

    def __init__(self, url: str) -> None:
        self.url = url
        self.accounts = []

    def credential(self, account, scopes=()):
        self.accounts.append(account)
        return egress_credential(self.url)


def _iglobal(conn_config):
    """The node's IGlobal as the engine sets it up: its config and its endpoint's bag."""
    glb = IGlobal()
    glb.glb = SimpleNamespace(logicalType=_LOGICAL_TYPE, connConfig=conn_config, id='embed_1', name='embed_1')
    glb.IEndpoint = SimpleNamespace(endpoint=SimpleNamespace(bag={}))
    return glb


def test_the_iglobal_builds_the_embedder_on_the_nodes_connection(monkeypatch):
    account = {'provider': 'openai', 'node': 'embed_1'}
    monkeypatch.setattr(gateway, '_gateway', _Gateway('http://127.0.0.1:7480' + _BASE))
    glb = _iglobal({'credential': account})

    glb.beginGlobal()
    embedding = glb.embedding
    glb.endGlobal()

    assert gateway._gateway.accounts == [account]
    assert embedding._credential.url == 'http://127.0.0.1:7480' + _BASE
    assert embedding._http_client.is_closed and glb.embedding is None


def test_a_node_with_no_connection_is_refused(monkeypatch):
    """No connection was chosen, so the control's config carries none: no embedder is built, with no key to fall back to."""
    monkeypatch.setattr(gateway, '_gateway', _Gateway('http://127.0.0.1:7480' + _BASE))
    glb = _iglobal({})

    with pytest.raises(GatewayError, match='has no connection'):
        glb.beginGlobal()
    assert glb.embedding is None
