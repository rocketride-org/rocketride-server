# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The index search node keeps the caller's question out of its log, verifies the server's certificate, and closes what it opened.

- A text search logs the question's length, never its text: the question is
  the caller's, and the log is the engine's.
- OpenSearch is built with certificate verification on, for the node's client
  and the start's probe alike. Nothing turns it off, and the node takes no CA
  certificate of its own: a cluster with a private or self-signed certificate
  needs its CA trusted by the server.
- ``endGlobal`` closes the Elasticsearch store's client (it used to drop the
  store with its client open) and the OpenSearch client. A start that fails
  after the client is built closes it before the failure goes up: the engine
  drops a node global whose ``beginGlobal`` failed without ending it.

The node's own IInstance, IGlobal, Store and OpenSearch wrapper run; only the
vendor clients (or the node's store module, where the start is what is
checked) are stood in, so neither elasticsearch nor opensearch-py is needed.
"""

import importlib
import importlib.util
import ssl
import sys
import types
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import rocketlib
from rocketlib.config import resolveConfig

from ai.common.schema import Doc, DocMetadata
from ai.common.utils import outbound

import nodes.store_elasticsearch.IInstance as search_instance
from nodes.store_elasticsearch.constants import BACKEND_ELASTICSEARCH, BACKEND_OPENSEARCH, MODE_INDEX
from nodes.store_elasticsearch.IGlobal import IGlobal

#: The caller's question: no log line may carry it, or a word of it.
QUESTION = 'what is the merger code name for project nightingale'


class _ConnectionError(Exception):
    """Stands in for the transports' refused connection."""


def _resolve(logical_type, conn_config):
    """Resolve a node config exactly as IGlobal.beginGlobal() would."""
    return resolveConfig(rocketlib.getServiceSchema(logical_type), conn_config)


def _iglobal(logical_type, conn_config):
    """The node's IGlobal over a stored config, as the engine sets ``glb``."""
    glb = IGlobal.__new__(IGlobal)
    glb.glb = SimpleNamespace(logicalType=logical_type, connConfig=conn_config)
    glb.IEndpoint = MagicMock()
    return glb


# =============================================================================
# The question in the log
# =============================================================================


@pytest.mark.parametrize('backend', [BACKEND_ELASTICSEARCH, BACKEND_OPENSEARCH])
def test_a_text_search_logs_the_questions_length_never_its_text(monkeypatch, backend):
    """A text search on either backend logs the question's length and never its text."""
    lines = []
    monkeypatch.setattr(search_instance, 'debug', lines.append)
    # The Elasticsearch store or the OpenSearch client: both search through search_text_all
    searcher = MagicMock(name='searcher', index='docs')
    searcher.search_text_all.return_value = []
    instance = search_instance.IInstance.__new__(search_instance.IInstance)
    instance.IGlobal = SimpleNamespace(
        backend=backend,
        mode=MODE_INDEX,
        store=searcher if backend == BACKEND_ELASTICSEARCH else None,
        client=searcher if backend == BACKEND_OPENSEARCH else None,
        collection='docs',
        search_match_operator='or',
        search_exact_slop=0,
        search_highlight_enabled=False,
        search_highlight_fragment_size=250,
    )
    instance.instance = MagicMock()

    instance.writeQuestions(SimpleNamespace(questions=[SimpleNamespace(text=QUESTION)]))

    # The control: the search itself still got the question
    assert searcher.search_text_all.call_args.kwargs['query'] == QUESTION
    assert any(f'query_len={len(QUESTION)}' in line for line in lines)
    assert not [line for line in lines if QUESTION in line or 'nightingale' in line]


# =============================================================================
# Certificate verification
# =============================================================================


def _opensearch_py(monkeypatch):
    """
    Stand in opensearch-py for the node's own OpenSearch wrapper, imported afresh over it.

    Returns:
        The stand-in ``opensearchpy`` module: its ``OpenSearch`` records how each client was built.
    """
    opensearchpy = types.ModuleType('opensearchpy')
    opensearchpy.OpenSearch = MagicMock(name='OpenSearch')
    opensearchpy.helpers = MagicMock(name='helpers')

    import nodes.store_elasticsearch as package

    # Importing the wrapper binds it as an attribute of the package, which
    # monkeypatch does not restore with sys.modules: it is restored here too
    monkeypatch.setattr(package, 'opensearch_client', getattr(package, 'opensearch_client', None), raising=False)
    monkeypatch.setitem(sys.modules, 'opensearchpy', opensearchpy)
    wrapper = 'nodes.store_elasticsearch.opensearch_client'
    monkeypatch.setitem(sys.modules, wrapper, sys.modules.get(wrapper))
    sys.modules.pop(wrapper, None)
    return opensearchpy


def test_opensearch_is_built_with_certificate_verification_on(monkeypatch):
    """
    The node's OpenSearch client and the start's probe are both built with ``verify_certs=True``.

    The node's own OpenSearch wrapper runs over a stand-in ``opensearchpy``, so
    what is checked is what reaches opensearch-py's ``OpenSearch``.
    """
    opensearchpy = _opensearch_py(monkeypatch)

    stored = {'basic': {'password': 'pw'}}
    _iglobal('rocketride.opensearch', stored)._begin_opensearch(_resolve('rocketride.opensearch', stored))

    # The node's client, then the start's probe
    assert opensearchpy.OpenSearch.call_count == 2
    for call in opensearchpy.OpenSearch.call_args_list:
        assert call.kwargs['verify_certs'] is True
        assert call.kwargs['hosts'][0].startswith('https://')


# =============================================================================
# Closing the clients
# =============================================================================


def _begin_elasticsearch(monkeypatch, error=None):
    """
    Start the Elasticsearch backend with the store stood in; its first call raises ``error`` when one is given.

    Returns:
        ``(glb, store)``: the IGlobal and the stand-in store it opened.
    """
    stub = types.ModuleType('nodes.store_elasticsearch.elasticsearch_store')
    stub.Store = MagicMock()
    if error is not None:
        stub.Store.return_value.client.options.return_value.info.side_effect = error
    monkeypatch.setitem(sys.modules, 'nodes.store_elasticsearch.elasticsearch_store', stub)
    glb = _iglobal('rocketride.elasticsearch', {})
    glb.backend = BACKEND_ELASTICSEARCH
    if error is None:
        glb._begin_elasticsearch(_resolve('rocketride.elasticsearch', {}), {})
    else:
        with pytest.raises(RuntimeError, match='could not reach Elasticsearch'):
            glb._begin_elasticsearch(_resolve('rocketride.elasticsearch', {}), {})
    return glb, stub.Store.return_value


def _begin_opensearch(monkeypatch, error=None):
    """
    Start the OpenSearch backend with the wrapper stood in; the probe's first call raises ``error`` when one is given.

    Returns:
        ``(glb, client, probe)``: the IGlobal, the node's client and the start's probe client.
    """
    wrapper = MagicMock()
    client, probe = MagicMock(name='client'), MagicMock(name='probe')
    wrapper.side_effect = [client, probe]
    if error is not None:
        probe.client.info.side_effect = error
    module = types.ModuleType('nodes.store_elasticsearch.opensearch_client')
    module.OpenSearchClient = wrapper
    monkeypatch.setitem(sys.modules, 'nodes.store_elasticsearch.opensearch_client', module)
    glb = _iglobal('rocketride.opensearch', {'auth': 'none'})
    glb.backend = BACKEND_OPENSEARCH
    if error is None:
        glb._begin_opensearch(_resolve('rocketride.opensearch', {'auth': 'none'}))
    else:
        with pytest.raises(RuntimeError, match='could not reach OpenSearch'):
            glb._begin_opensearch(_resolve('rocketride.opensearch', {'auth': 'none'}))
    return glb, client, probe


def test_end_global_closes_the_elasticsearch_store_client(monkeypatch):
    """The end (endGlobal) closes the Elasticsearch store's client."""
    glb, store = _begin_elasticsearch(monkeypatch)
    store.close.assert_not_called()

    glb.endGlobal()

    store.close.assert_called_once_with()
    assert glb.store is None


def _elasticsearch_py(monkeypatch):
    """
    Stand in elasticsearch-py for the node's own store module, imported afresh over it.

    Returns:
        ``(elasticsearch, store_module)``: the stand-in ``elasticsearch`` module, whose ``Elasticsearch``
        records how each client was built, and the node's store module.
    """
    elasticsearch = types.ModuleType('elasticsearch')
    elasticsearch.Elasticsearch = MagicMock(name='Elasticsearch')
    helpers = types.ModuleType('elasticsearch.helpers')
    helpers.bulk, helpers.scan = MagicMock(), MagicMock()
    helpers.BulkIndexError = type('BulkIndexError', (Exception,), {})

    import nodes.store_elasticsearch as package

    # As for the OpenSearch wrapper: the package attribute the import binds is restored with sys.modules
    monkeypatch.setattr(package, 'elasticsearch_store', getattr(package, 'elasticsearch_store', None), raising=False)
    monkeypatch.setitem(sys.modules, 'elasticsearch', elasticsearch)
    monkeypatch.setitem(sys.modules, 'elasticsearch.helpers', helpers)
    store_module = 'nodes.store_elasticsearch.elasticsearch_store'
    monkeypatch.setitem(sys.modules, store_module, sys.modules.get(store_module))
    sys.modules.pop(store_module, None)
    return elasticsearch, importlib.import_module(store_module)


def test_the_store_closes_its_elasticsearch_client(monkeypatch):
    """The store's close closes the Elasticsearch client it built."""
    elasticsearch, module = _elasticsearch_py(monkeypatch)

    store = module.Store('elasticsearch', _resolve('rocketride.elasticsearch', {}), {})
    store.close()

    elasticsearch.Elasticsearch.return_value.close.assert_called_once_with()
    assert store.client is None


def test_a_second_batch_before_a_refresh_keeps_the_first_batch(monkeypatch):
    """The second batch finds the setup record (searchable only once refreshed, `_score: null`), so the index stays."""
    _elasticsearch, module = _elasticsearch_py(monkeypatch)
    store = module.Store('elasticsearch', _resolve('elasticsearch', {}), {})
    client, searchable = store.client, []
    client.indices.exists.return_value = False
    client.indices.create.side_effect = lambda **_: setattr(client.indices.exists, 'return_value', True)
    client.search.side_effect = lambda **_: {'hits': {'hits': [{'_source': s, '_score': None} for s in searchable]}}
    client.count.side_effect = lambda **_: {'count': len(searchable)}

    def bulk(_client, actions, refresh=None):
        """Elasticsearch before its periodic refresh: only a write sent with refresh='wait_for' is searchable."""
        if refresh == 'wait_for':
            searchable.extend(action['_source'] for action in actions)

    monkeypatch.setattr(module, 'bulk', bulk)

    for object_id in ('first', 'second'):
        doc = Doc(page_content='text', metadata=DocMetadata(objectId=object_id, chunkId=0, isDeleted=False))
        doc.embedding, doc.embedding_model = [1.0, 0.0, 0.0], 'model'
        store.addChunks([doc])

    client.indices.delete.assert_not_called()


def test_end_global_closes_the_opensearch_client(monkeypatch):
    """The control: endGlobal closed the OpenSearch client before, and still does."""
    glb, client, _probe = _begin_opensearch(monkeypatch)
    client.close.assert_not_called()

    glb.endGlobal()

    client.close.assert_called_once_with()
    assert glb.client is None


def test_a_failed_elasticsearch_start_closes_the_store_client(monkeypatch):
    """A failed start closes the store's client: the engine calls no endGlobal after it."""
    glb, store = _begin_elasticsearch(monkeypatch, _ConnectionError('Connection refused'))

    store.close.assert_called_once_with()
    assert glb.store is None


def test_a_failed_opensearch_start_closes_the_client_and_the_probe(monkeypatch):
    """A failed OpenSearch start closes both the probe and the node's own client."""
    glb, client, probe = _begin_opensearch(monkeypatch, _ConnectionError('Connection refused'))

    probe.close.assert_called_once_with()
    client.close.assert_called_once_with()
    assert glb.client is None


# =============================================================================
# The operator's CA, through the shared outbound helper
# =============================================================================

#: The shared outbound helper's own certificate maker, loaded from its test folder by file
_TLS_HELPER = (
    Path(__file__).resolve().parents[3] / 'packages' / 'ai' / 'tests' / 'ai' / 'common' / 'utils' / 'tls_test_server.py'
)


@pytest.fixture
def operator_ca(tmp_path):
    """The operator's outbound CA setting in this process: a self-signed certificate's PEM text."""
    spec = importlib.util.spec_from_file_location('_es_tls_test_server', _TLS_HELPER)
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    cert, _key = helper.make_cert(tmp_path)
    pem = Path(cert).read_text(encoding='ascii')
    outbound.set_current(outbound.Outbound(ca_pem=pem))
    try:
        yield pem
    finally:
        outbound.set_current(None)


def _carries(context, pem):
    """Whether ``context`` verifies the certificate and its name, trusting ``pem`` among its roots."""
    one = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    one.load_verify_locations(cadata=pem)
    return (
        isinstance(context, ssl.SSLContext)
        and context.verify_mode == ssl.CERT_REQUIRED
        and context.check_hostname is True
        and one.get_ca_certs()[0] in context.get_ca_certs()
    )


def test_opensearch_trusts_the_operators_ca_and_keeps_verifying(monkeypatch, operator_ca):
    """Both OpenSearch clients get a context of the usual roots plus the operator's CA; verification stays on."""
    opensearchpy = _opensearch_py(monkeypatch)

    stored = {'basic': {'password': 'pw'}}
    _iglobal('rocketride.opensearch', stored)._begin_opensearch(_resolve('rocketride.opensearch', stored))

    assert opensearchpy.OpenSearch.call_count == 2
    for call in opensearchpy.OpenSearch.call_args_list:
        assert _carries(call.kwargs['ssl_context'], operator_ca)
        assert 'verify_certs' not in call.kwargs


def test_without_an_operator_ca_opensearch_keeps_its_own_verification(monkeypatch):
    """With no outbound CA set, the clients keep verify_certs on and are given no context of the node's."""
    outbound.set_current(None)
    opensearchpy = _opensearch_py(monkeypatch)

    stored = {'basic': {'password': 'pw'}}
    _iglobal('rocketride.opensearch', stored)._begin_opensearch(_resolve('rocketride.opensearch', stored))

    for call in opensearchpy.OpenSearch.call_args_list:
        assert call.kwargs['verify_certs'] is True and 'ssl_context' not in call.kwargs


def test_a_self_managed_elasticsearch_trusts_the_operators_ca(monkeypatch, operator_ca):
    elasticsearch, module = _elasticsearch_py(monkeypatch)

    config = {**_resolve('rocketride.elasticsearch', {}).to_dict(), 'host': 'https://es.internal'}
    module.Store('elasticsearch', config, {})

    assert _carries(elasticsearch.Elasticsearch.call_args.kwargs['ssl_context'], operator_ca)


def test_an_elastic_cloud_connection_trusts_the_operators_ca(monkeypatch, operator_ca):
    elasticsearch, module = _elasticsearch_py(monkeypatch)

    creds = SimpleNamespace(fields={'url': 'https://my-deployment.es.example.io:9243/', 'apikey': 'the-key'})
    module.connection_client(creds)

    assert _carries(elasticsearch.Elasticsearch.call_args.kwargs['ssl_context'], operator_ca)


def test_over_http_no_context_is_passed(monkeypatch, operator_ca):
    """A cluster over http has no certificate: no context is passed, the operator's CA set or not."""
    elasticsearch, module = _elasticsearch_py(monkeypatch)

    config = {**_resolve('rocketride.elasticsearch', {}).to_dict(), 'host': 'http://es.internal'}
    module.Store('elasticsearch', config, {})

    assert 'ssl_context' not in elasticsearch.Elasticsearch.call_args.kwargs
