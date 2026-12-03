# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The Cohere rerank node reaches Cohere through its connection at the egress proxy, never with a key of its own.

The node's service declares a ``cohere`` credential and no key, so its config
holds none. ``IGlobal.beginGlobal`` hands the rerank client
``self.server.credential()``, and the Cohere SDK is built on the connection's
proxy URL with a placeholder key and an httpx client carrying the proxy's
hooks. These tests run the real SDK against a stand-in proxy on a local port
and check what reached it: Cohere's path under the connection's URL, the
label and the engine's token the hooks add, no key but the placeholder, and
the SDK's own request timeout (the proxy's client has none of its own).
"""

import importlib.util
import json
from pathlib import Path

import pytest

pytest.importorskip('cohere')

import rocketlib  # noqa: E402
from rocketlib.config import ConfigError, resolveConfig  # noqa: E402

from ai.egress.client import PLACEHOLDER_KEY  # noqa: E402
from ai.egress.http_relay import CREDENTIAL_HEADER, ENGINE_HEADER  # noqa: E402

from test._egress import ENGINE_TOKEN, LABEL, StandInProxy, egress_credential  # noqa: E402
from test.framework.discovery import _parse_service_json  # noqa: E402

NODE = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'rerank_cohere'

#: The connection's path at the proxy: the type's name (it has no clientBase).
_BASE = '/h/cohere'

#: What the stand-in answers a rerank with: the second document first.
_RERANKED = {
    'id': 'rerank-1',
    'results': [{'index': 1, 'relevance_score': 0.91}, {'index': 0, 'relevance_score': 0.12}],
    'meta': {'api_version': {'version': '2'}, 'billed_units': {'search_units': 1}},
}


def _module():
    """The node's rerank_client.py, loaded standalone with the real cohere SDK."""
    spec = importlib.util.spec_from_file_location('_rerank_cohere_egress_test', NODE / 'rerank_client.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _view(**config):
    """The node's config resolved through the engine's schema."""
    schema = rocketlib.getServiceSchema('rerank_cohere')
    assert schema is not None, 'rerank_cohere is not registered with the engine'
    return resolveConfig(schema, config)


def _reranker(proxy: StandInProxy):
    """The rerank client as the IGlobal builds it, on a connection whose proxy URL is the stand-in's."""
    return _module().RerankClient('rerank_cohere', {}, egress_credential(proxy.url(_BASE)))


def _assert_through_the_proxy(request):
    """One request reached the connection's URL with the label, the engine's token and the placeholder key only."""
    headers = request['headers']
    assert request['path'] == f'{_BASE}/v2/rerank'
    assert headers[CREDENTIAL_HEADER] == LABEL
    assert headers[ENGINE_HEADER] == ENGINE_TOKEN
    assert headers['authorization'] == f'Bearer {PLACEHOLDER_KEY}'


# =============================================================================
# The declaration
# =============================================================================


def test_the_service_declares_a_cohere_credential_and_no_key():
    service = _parse_service_json(str(NODE / 'services.json'))

    assert service['credentials'] == {'type': 'cohere'}
    assert 'apikey' not in json.dumps([service['properties'], service['propertyDefinitions']])
    # A pipe written with a key converts: the key is dropped, never refused
    assert 'apikey' in service['legacy']['dropped']
    assert all('apikey' not in profile for profile in service['legacy']['profiles'].values())


def test_the_config_holds_no_key():
    with pytest.raises(ConfigError, match='apikey'):
        _view(apikey='REAL-cohere-key')


# =============================================================================
# The client, through a stand-in proxy
# =============================================================================


def test_a_rerank_goes_to_the_connections_url_with_the_label_and_no_key():
    with StandInProxy(_RERANKED) as proxy:
        reranker = _reranker(proxy)
        results = reranker.rerank('What is ML?', ['a recipe', 'machine learning'], top_n=2, model='rerank-v3.5')

    assert [(r['index'], r['document']) for r in results] == [(1, 'machine learning'), (0, 'a recipe')]
    (request,) = proxy.requests
    _assert_through_the_proxy(request)
    assert request['body']['model'] == 'rerank-v3.5'
    assert request['body']['documents'] == ['a recipe', 'machine learning']


def test_a_rerank_is_sent_with_the_sdks_own_timeout_not_httpxs_default():
    """The proxy's client sets no timeout: the node gives the SDK Cohere's own 300 s, sent with each request."""
    sent = []
    with StandInProxy(_RERANKED) as proxy:
        reranker = _reranker(proxy)
        reranker._http_client.event_hooks['request'].append(lambda request: sent.append(request.extensions['timeout']))
        reranker.rerank('q', ['a', 'b'], top_n=1, model='rerank-v3.5')

    assert sent == [{'connect': 300.0, 'read': 300.0, 'write': 300.0, 'pool': 300.0}]


def test_closing_the_client_closes_the_client_the_sdk_sends_through():
    with StandInProxy(_RERANKED) as proxy:
        reranker = _reranker(proxy)
        reranker.close()

    assert reranker._http_client.is_closed
