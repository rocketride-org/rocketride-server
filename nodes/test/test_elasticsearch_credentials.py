# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
# =============================================================================

"""
An OpenSearch connection's password is sent as written, a ${...} in it included; the node holds no credential.

OpenSearch on basic authentication signs in with its OpenSearch connection's
login (store_elasticsearch/test_opensearch_connection.py): nothing fills a
${...} in the connection's password, and no check refuses one, so it reaches
the client as its text. The node's own config holds no password. Elasticsearch's
two Elastic Cloud types hold no key (their cluster's URL and key are the node's
Elasticsearch connection's, tested in store_elasticsearch/test_connection.py),
and a self-managed cluster is reached with no key, as before.
"""

import sys
import types
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import rocketlib
from rocketlib.config import ConfigError, resolveConfig

from nodes.store_elasticsearch.IGlobal import IGlobal

PLACEHOLDER = '${ROCKETRIDE_SEARCH_SECRET}'


def _resolve(logical_type, conn_config):
    """Resolve a node config exactly as IGlobal.beginGlobal() would."""
    return resolveConfig(rocketlib.getServiceSchema(logical_type), conn_config)


def _iglobal(logical_type, conn_config=None):
    glb = IGlobal.__new__(IGlobal)
    glb.glb = SimpleNamespace(logicalType=logical_type, connConfig=conn_config or {})
    glb.IEndpoint = MagicMock()
    return glb


@pytest.fixture
def opensearch_client(monkeypatch):
    """A stand-in OpenSearchClient class, installed where the node imports it."""
    client = MagicMock()
    module = types.ModuleType('nodes.store_elasticsearch.opensearch_client')
    module.OpenSearchClient = client
    monkeypatch.setitem(sys.modules, 'nodes.store_elasticsearch.opensearch_client', module)
    return client


def test_opensearch_sends_a_connection_password_holding_dollar_brace_as_written(opensearch_client, monkeypatch):
    """On basic authentication the connection's password reaches the client as its text."""
    fields = {'url': 'https://search.example:9200', 'username': 'svc', 'password': PLACEHOLDER}
    served = SimpleNamespace(credentials=lambda kind, scopes=(): SimpleNamespace(type=kind, fields=fields))
    monkeypatch.setattr(IGlobal, 'server', served, raising=False)
    stored = {'auth': 'basic'}
    config = _resolve('rocketride.opensearch', stored)

    try:
        _iglobal('rocketride.opensearch', stored)._begin_opensearch(config)
    except ValueError as refused:
        pytest.fail(f'the store refused the password: {refused}')

    assert opensearch_client.call_args.kwargs['password'] == PLACEHOLDER


def test_opensearch_without_basic_auth_has_no_password(opensearch_client):
    """Without basic auth the password is not part of the config, so the client gets none."""
    config = _resolve('rocketride.opensearch', {'auth': 'none'})

    _iglobal('rocketride.opensearch')._begin_opensearch(config)

    assert 'password' not in config
    assert opensearch_client.call_args.kwargs['password'] is None


def test_a_password_the_opensearch_node_holds_does_not_resolve():
    """The node holds no password: a stored one is refused, named by the resolver."""
    with pytest.raises(ConfigError, match='password'):
        _resolve('rocketride.opensearch', {'basic': {'password': PLACEHOLDER}})


def test_the_self_managed_elasticsearch_store_sends_no_key(monkeypatch):
    """A self-managed cluster is reached at the node's own host and port, with no key, as before."""
    elasticsearch = types.ModuleType('elasticsearch')
    elasticsearch.Elasticsearch = MagicMock()
    helpers = types.ModuleType('elasticsearch.helpers')
    helpers.bulk, helpers.scan = MagicMock(), MagicMock()
    helpers.BulkIndexError = type('BulkIndexError', (Exception,), {})

    import nodes.store_elasticsearch as package

    # Importing the module below also binds it as an attribute of the package.
    # monkeypatch restores the sys.modules entries but not that attribute, so
    # restore it too, or a later test could get this stand-in-backed module from
    # the package.
    monkeypatch.setattr(package, 'elasticsearch_store', getattr(package, 'elasticsearch_store', None), raising=False)
    monkeypatch.setitem(sys.modules, 'elasticsearch', elasticsearch)
    monkeypatch.setitem(sys.modules, 'elasticsearch.helpers', helpers)
    store_module = 'nodes.store_elasticsearch.elasticsearch_store'
    monkeypatch.setitem(sys.modules, store_module, sys.modules.get(store_module))
    sys.modules.pop(store_module, None)
    from nodes.store_elasticsearch.elasticsearch_store import Store

    # The store holds the stand-in client, so the check of how it was built
    # below is a real check.
    assert sys.modules[store_module].Elasticsearch is elasticsearch.Elasticsearch

    config = _resolve(
        'rocketride.elasticsearch', {'profile': 'self-managed', 'self-managed': {'host': 'es.internal', 'port': 9201}}
    )
    Store('elasticsearch', config, {})

    elasticsearch.Elasticsearch.assert_called_once()
    args, kwargs = elasticsearch.Elasticsearch.call_args
    assert args == (['http://es.internal:9201'],)
    assert 'api_key' not in kwargs
