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
An OpenSearch credential written as a ${...} placeholder never reaches the server; Elasticsearch holds none.

The node reads the resolved config: the OpenSearch password is on the
basic-auth branch. Nothing fills a placeholder, so one stops the store before
the client is built, naming it, and a save (which never contacts the server,
R418) warns with the same sentence. Elasticsearch's two Elastic Cloud types hold
no key (their cluster's URL and key are the node's Elasticsearch connection's,
tested in store_elasticsearch/test_connection.py), and a self-managed cluster
is reached with no key, as before.
"""

import re
import sys
import types
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import rocketlib
from rocketlib.config import ConfigError, resolveConfig

from ai.common import config as config_module
from ai.common.config import UnresolvedCredentialError

import nodes.store_elasticsearch.IValidator as validator
from nodes.store_elasticsearch.IGlobal import IGlobal

PLACEHOLDER = '${ROCKETRIDE_SEARCH_SECRET}'
MISSING = (
    f'is set to {PLACEHOLDER}, a placeholder that is never filled. '
    'Enter the key itself in the node settings or in its connection.'
)


def _resolve(logical_type, conn_config):
    """Resolve a node config exactly as IGlobal.beginGlobal() would."""
    return resolveConfig(rocketlib.getServiceSchema(logical_type), conn_config)


def _iglobal(logical_type, conn_config=None):
    glb = IGlobal.__new__(IGlobal)
    glb.glb = SimpleNamespace(logicalType=logical_type, connConfig=conn_config or {})
    glb.IEndpoint = MagicMock()
    return glb


def _validator(logical_type, conn_config):
    v = validator.IValidator()
    v.glb = SimpleNamespace(logicalType=logical_type, connConfig=conn_config)
    return v


@pytest.fixture
def opensearch_client(monkeypatch):
    """A stand-in OpenSearchClient class, installed where the node imports it."""
    client = MagicMock()
    module = types.ModuleType('nodes.store_elasticsearch.opensearch_client')
    module.OpenSearchClient = client
    monkeypatch.setitem(sys.modules, 'nodes.store_elasticsearch.opensearch_client', module)
    return client


@pytest.fixture
def warnings(monkeypatch):
    """Warnings from the save-time helper, which logs through ai.common.config."""
    captured = []
    monkeypatch.setattr(config_module, 'warning', captured.append)
    return captured


def test_opensearch_with_basic_auth_stops_on_an_unfilled_password(opensearch_client):
    """With basic auth on, a placeholder password stops the node before the client is built."""
    stored = {'basic': {'password': PLACEHOLDER}}
    config = _resolve('opensearch', stored)

    with pytest.raises(UnresolvedCredentialError, match=re.escape(MISSING)):
        _iglobal('opensearch', stored)._begin_opensearch(config)

    opensearch_client.assert_not_called()


def test_opensearch_without_basic_auth_has_no_password(opensearch_client):
    """Without basic auth the password is not part of the config, so the client gets none."""
    config = _resolve('opensearch', {'auth': 'none'})

    _iglobal('opensearch')._begin_opensearch(config)

    assert 'password' not in config
    assert opensearch_client.call_args.kwargs['password'] is None


def test_the_opensearch_password_is_required_with_basic_auth():
    """The basic-auth branch requires the password: the resolver names it."""
    with pytest.raises(ConfigError, match='password'):
        _resolve('opensearch', {})


def test_the_opensearch_save_time_ping_is_not_sent_with_an_unfilled_password(opensearch_client, warnings):
    """The save-time ping is not sent with a placeholder password; a warning names the placeholder."""
    _validator('opensearch', {'basic': {'password': PLACEHOLDER}}).validateConfig()

    assert any(MISSING in line for line in warnings)
    opensearch_client.assert_not_called()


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
        'elasticsearch', {'profile': 'self-managed', 'self-managed': {'host': 'es.internal', 'port': 9201}}
    )
    Store('elasticsearch', config, {})

    elasticsearch.Elasticsearch.assert_called_once()
    args, kwargs = elasticsearch.Elasticsearch.call_args
    assert args == (['http://es.internal:9201'],)
    assert 'api_key' not in kwargs
