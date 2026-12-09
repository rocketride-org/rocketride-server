# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The index search node keeps the caller's question out of its log and verifies the server's certificate.

- A text search logs the question's length, never its text: the question is
  the caller's, and the log is the engine's.
- OpenSearch is built with certificate verification on, for the node's client
  and the start's probe alike. Nothing turns it off, and the node takes no CA
  certificate of its own: a cluster with a private or self-signed certificate
  needs its CA trusted by the server.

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

from ai.common.utils import outbound

import nodes.store_elasticsearch.IInstance as search_instance
from nodes.store_elasticsearch.constants import BACKEND_ELASTICSEARCH, BACKEND_OPENSEARCH, MODE_INDEX
from nodes.store_elasticsearch.IGlobal import IGlobal

#: The caller's question: no log line may carry it, or a word of it.
QUESTION = 'what is the merger code name for project nightingale'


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
    _iglobal('opensearch', stored)._begin_opensearch(_resolve('opensearch', stored))

    # The node's client, then the start's probe
    assert opensearchpy.OpenSearch.call_count == 2
    for call in opensearchpy.OpenSearch.call_args_list:
        assert call.kwargs['verify_certs'] is True
        assert call.kwargs['hosts'][0].startswith('https://')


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
    _iglobal('opensearch', stored)._begin_opensearch(_resolve('opensearch', stored))

    assert opensearchpy.OpenSearch.call_count == 2
    for call in opensearchpy.OpenSearch.call_args_list:
        assert _carries(call.kwargs['ssl_context'], operator_ca)
        assert 'verify_certs' not in call.kwargs


def test_a_self_managed_elasticsearch_trusts_the_operators_ca(monkeypatch, operator_ca):
    elasticsearch, module = _elasticsearch_py(monkeypatch)

    config = {**_resolve('elasticsearch', {}).to_dict(), 'host': 'https://es.internal'}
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

    config = {**_resolve('elasticsearch', {}).to_dict(), 'host': 'http://es.internal'}
    module.Store('elasticsearch', config, {})

    assert 'ssl_context' not in elasticsearch.Elasticsearch.call_args.kwargs
