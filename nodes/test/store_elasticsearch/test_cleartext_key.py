# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
An Elastic Cloud connection's API key goes over plain http:// only to a cluster on this machine.

``connection_client`` builds the Elasticsearch client of the two Elastic Cloud deployment types from the
connection's URL and key, the key riding every request as ``Authorization: ApiKey``. The client is replaced by a
recorder, so nothing is sent: a key bound for another machine over http:// is refused before any client is
built, and every other URL builds the client as before. The connection's key is required, so there is no keyless
case; a self-managed cluster sends no key, and OpenSearch keeps its own rule (``backend.normalize_opensearch_host``).
"""

from unittest.mock import MagicMock

import pytest

#: The connection's key, which no sentence may name
KEY = 'ZXMtY2xlYXJ0ZXh0LWtleS1pZDplcy1jbGVhcnRleHQta2V5'  # gitleaks:allow (a fixture, not a key)

#: A cluster that is not this machine
REMOTE_HOST = 'search.example.net'


@pytest.fixture
def built(monkeypatch):
    """The recorder standing in for ``Elasticsearch`` while ``connection_client`` builds the client."""
    # The driver's own requirement, which the engine installs for a run and a test environment may lack
    pytest.importorskip('elasticsearch')
    recorder = MagicMock(name='Elasticsearch')
    monkeypatch.setattr('nodes.store_elasticsearch.elasticsearch_store.Elasticsearch', recorder)
    return recorder


def _connect(url):
    """Build the Elastic Cloud client from a connection holding ``url`` and the key."""
    from rocketlib.testing.credentials import Credential

    from nodes.store_elasticsearch.elasticsearch_store import connection_client

    return connection_client(Credential({'type': 'elasticsearch', 'fields': {'url': url, 'apikey': KEY}}))


def test_a_key_over_http_to_another_machine_is_refused_before_any_client_is_built(built):
    with pytest.raises(ValueError) as refused:
        _connect(f'http://{REMOTE_HOST}:9200/')

    message = str(refused.value)
    assert 'clear text' in message
    assert 'URL' in message, 'the sentence names the setting'
    assert KEY not in message, 'the sentence never carries the key'
    assert REMOTE_HOST not in message, 'the sentence never carries the address'
    assert not built.called, 'no client was built holding the key'


@pytest.mark.parametrize('host', ['localhost', '127.0.0.1'])
def test_a_key_over_http_to_this_machine_reaches_the_client(built, host):
    _connect(f'http://{host}:9200/')

    assert built.call_args.args[0][0]['host'] == host
    assert built.call_args.kwargs['headers'] == {'authorization': f'ApiKey {KEY}'}


def test_a_key_over_https_to_another_machine_reaches_the_client(built):
    _connect(f'https://{REMOTE_HOST}:9243/')

    host = built.call_args.args[0][0]
    assert (host['scheme'], host['host']) == ('https', REMOTE_HOST)
    assert built.call_args.kwargs['headers'] == {'authorization': f'ApiKey {KEY}'}
