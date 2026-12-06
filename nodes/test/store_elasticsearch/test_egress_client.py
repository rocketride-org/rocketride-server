# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
An Elastic Cloud deployment's real elasticsearch-py client goes to the egress proxy only, with its hooks and no key.

The client is the node's own (``elasticsearch_store.connection_client``),
built on a connection at a stand-in for the proxy: a local HTTP server that
answers the calls the node makes and records each request (method, path,
query, headers). Every request reaches it with the connection's label and the
engine's token, and with no ``Authorization``: the proxy writes the
connection's key. The client keeps elasticsearch-py's urllib3 transport,
which reads no ``HTTP(S)_PROXY`` and follows no redirect, so the label and
the token reach the proxy and nothing else. The proxy's refusal stops the
start in its own words. elasticsearch-py refuses a 2xx answer without
``X-Elastic-Product: Elasticsearch``, so the proxy must relay that header
(http_relay's ``_response_headers`` drops only hop-by-hop headers, its own
``x-rr-proxy*`` and any that hold the key).

The ``elasticsearch`` type is the engine's own answer, read from this tree's
``services.credentials.json``: every call the node makes is one its rules let
through, and the calls the node never makes are refused.
"""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from typing import Any, Dict, List
from unittest.mock import MagicMock
from urllib.parse import parse_qsl, urlsplit

import pytest

pytest.importorskip('elasticsearch')

from elasticsearch import UnsupportedProductError  # noqa: E402
from elasticsearch.helpers import bulk, scan  # noqa: E402
from rocketlib import IJson, getCredentialTypes  # noqa: E402

from ai.egress.client import REFUSAL_REASON_HEADER, REFUSED_HEADER  # noqa: E402
from ai.egress.credential_types import CredentialTypes  # noqa: E402
from ai.egress.label import CREDENTIAL_HEADER, ENGINE_HEADER  # noqa: E402
from ai.egress.rules import query_pairs  # noqa: E402

from nodes.store_elasticsearch import elasticsearch_store  # noqa: E402
from nodes.store_elasticsearch.elasticsearch_store import Store, connection_client  # noqa: E402
from nodes.store_elasticsearch.IGlobal import IGlobal  # noqa: E402

from .._egress import ENGINE_TOKEN, LABEL, egress_credential  # noqa: E402

#: The prefix the proxy serves the elasticsearch type under; the rest of a path is what goes upstream.
PREFIX = '/h/elasticsearch'

#: The proxy's refusal sentence, as http_relay.refusal writes it.
REFUSAL = 'the elasticsearch connection does not allow this request'

#: The node's index.
INDEX = 'docs'


# =============================================================================
# The stand-in
# =============================================================================


class _StandIn:
    """
    A local HTTP server standing in for the proxy and the Elastic Cloud cluster behind it.

    It answers the calls the node makes with what Elasticsearch 8 answers,
    with ``X-Elastic-Product: Elasticsearch`` unless ``product`` is off; a
    path in ``refused`` gets the proxy's refusal instead, and ``redirect``
    sends every request elsewhere with a 302. ``requests`` lists
    ``{method, path, query, headers}``, the path as it would go upstream
    (the ``/h/elasticsearch`` prefix taken off).
    """

    def __init__(self) -> None:
        self.requests: List[Dict[str, Any]] = []
        self.refused: set = set()
        self.product = True
        self.redirect = None
        self._httpd = None

    def _answer(self, method: str, path: str, query: Dict[str, str], body: Any) -> Any:
        """The JSON Elasticsearch answers a call with (None for a HEAD), or ``...`` for a path it does not serve."""
        shards = {'total': 1, 'successful': 1, 'skipped': 0, 'failed': 0}
        hit = {'_index': INDEX, '_id': '1', '_score': 1.0, '_source': {'content': 'Paris'}}
        if (method, path) == ('GET', '/'):
            return {
                'name': 'node-1',
                'cluster_name': 'cloud',
                'version': {'number': '8.19.0'},
                'tagline': 'You Know, for Search',
            }
        if (method, path) == ('HEAD', f'/{INDEX}'):
            return None
        if path == f'/{INDEX}' and method in ('PUT', 'DELETE'):
            return {'acknowledged': True, 'index': INDEX}
        if (method, path) == ('POST', f'/{INDEX}/_count'):
            return {'count': 1, '_shards': shards}
        if (method, path) == ('POST', f'/{INDEX}/_search'):
            if 'scroll' in query:
                return {'_scroll_id': 'scroll-1', 'hits': {'hits': [hit]}, '_shards': shards}
            return {'hits': {'total': {'value': 1, 'relation': 'eq'}, 'hits': [hit]}, '_shards': shards}
        if (method, path) == ('POST', '/_search/scroll'):
            return {'_scroll_id': 'scroll-1', 'hits': {'hits': []}, '_shards': shards}
        if (method, path) == ('DELETE', '/_search/scroll'):
            return {'succeeded': True, 'num_freed': 1}
        if (method, path) == ('POST', f'/{INDEX}/_doc'):
            return {'_index': INDEX, '_id': 'new-1', 'result': 'created'}
        if (method, path) == ('PUT', '/_bulk'):
            lines = [json.loads(line) for line in body.decode().splitlines() if line.strip()]
            actions = [line for line in lines if 'index' in line]
            return {
                'errors': False,
                'items': [{'index': {'_id': str(i), 'status': 201}} for i, _ in enumerate(actions)],
            }
        if method == 'POST' and path in (f'/{INDEX}/_delete_by_query', f'/{INDEX}/_update_by_query'):
            return {'total': 0, 'deleted': 0, 'updated': 0, 'failures': []}
        return ...

    def __enter__(self) -> '_StandIn':
        standin = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def _serve(self, method: str) -> None:
                body = (
                    self.rfile.read(int(self.headers['content-length'])) if self.headers.get('content-length') else b''
                )
                parts = urlsplit(self.path)
                path = parts.path[len(PREFIX) :] if parts.path.startswith(PREFIX) else parts.path
                query = dict(parse_qsl(parts.query))
                standin.requests.append(
                    {
                        'method': method,
                        'path': path or '/',
                        'query': parts.query,
                        'headers': {name.lower(): value for name, value in self.headers.items()},
                    }
                )
                extra: Dict[str, str] = {}
                if standin.redirect is not None:
                    status, answer, extra = 302, {}, {'location': standin.redirect}
                elif path in standin.refused:
                    status, answer = 403, {'error': 'not_allowed', 'message': REFUSAL}
                    extra = {REFUSED_HEADER: 'refused', REFUSAL_REASON_HEADER: f'not_allowed: {REFUSAL}'}
                else:
                    answer = standin._answer(method, path or '/', query, body)
                    status = 404 if answer is ... else 200
                    if answer is ...:
                        answer = {'error': {'type': 'index_not_found_exception'}, 'status': 404}
                    if standin.product:
                        extra['x-elastic-product'] = 'Elasticsearch'
                data = b'' if method == 'HEAD' or answer is None else json.dumps(answer).encode()
                self.send_response(status)
                self.send_header('content-type', 'application/vnd.elasticsearch+json;compatible-with=8')
                for name, value in extra.items():
                    self.send_header(name, value)
                self.send_header('content-length', str(len(data)))
                self.end_headers()
                if method != 'HEAD':
                    self.wfile.write(data)

            def do_GET(self) -> None:
                self._serve('GET')

            def do_HEAD(self) -> None:
                self._serve('HEAD')

            def do_POST(self) -> None:
                self._serve('POST')

            def do_PUT(self) -> None:
                self._serve('PUT')

            def do_DELETE(self) -> None:
                self._serve('DELETE')

        self._httpd = ThreadingHTTPServer(('127.0.0.1', 0), _Handler)
        threading.Thread(target=self._httpd.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc: Any) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()

    @property
    def url(self) -> str:
        """The proxy's URL for the connection, as ``self.server.credential().url`` gives it."""
        return f'http://127.0.0.1:{self._httpd.server_address[1]}{PREFIX}'


@pytest.fixture
def standin(monkeypatch):
    """A stand-in, with an environment that would send a client trusting it elsewhere."""
    # A proxy that does not answer: a client that followed it would never reach the stand-in
    for name in ('HTTP_PROXY', 'http_proxy', 'HTTPS_PROXY', 'https_proxy', 'ALL_PROXY', 'all_proxy'):
        monkeypatch.setenv(name, 'http://127.0.0.1:9')
    for name in ('NO_PROXY', 'no_proxy'):
        monkeypatch.delenv(name, raising=False)
    with _StandIn() as server:
        yield server


def _store(standin) -> Store:
    """The node's store on an Elastic Cloud deployment type, on a connection at the stand-in."""
    config = {'profile': 'cloud-hosted', 'index': INDEX, 'score': 0.5, 'mode': 'vstore', 'search': False}
    return Store('elasticsearch', config, {}, egress_credential(standin.url))


def _node_calls(client) -> None:
    """Every call the node's store makes, made as the store makes it (elasticsearch_store.py)."""
    client.info()
    client.indices.exists(index=INDEX)
    client.indices.delete(index=INDEX)
    client.indices.create(index=INDEX, body={'mappings': {'properties': {'content': {'type': 'text'}}}})
    client.indices.create(index=INDEX, body={'mappings': {}}, ignore=[400])
    client.count(index=INDEX)
    client.search(index=INDEX, body={'query': {'match_all': {}}, 'size': 10})
    client.delete_by_query(index=INDEX, body={'query': {'match_all': {}}})
    client.delete_by_query(index=INDEX, body={'query': {'match_all': {}}}, wait_for_completion=True)
    client.update_by_query(index=INDEX, body={'script': {'source': 'ctx._source.x=1'}}, wait_for_completion=True)
    client.index(index=INDEX, id=None, body={'content': 'Paris'}, refresh=False)
    bulk(client, [{'_index': INDEX, '_id': 'a', '_source': {'content': 'Paris'}}])
    list(
        scan(
            client,
            index=INDEX,
            query={'query': {'match': {'content': 'Paris'}}, 'size': 500},
            scroll='1m',
            size=500,
            _source=['content'],
        )
    )


#: Every call the node makes, as it reaches the proxy: (method, path, query parameter names).
NODE_CALLS = [
    ('GET', '/', ()),
    ('HEAD', f'/{INDEX}', ()),
    ('DELETE', f'/{INDEX}', ()),
    ('PUT', f'/{INDEX}', ()),
    ('PUT', f'/{INDEX}', ()),
    ('POST', f'/{INDEX}/_count', ()),
    ('POST', f'/{INDEX}/_search', ()),
    ('POST', f'/{INDEX}/_delete_by_query', ()),
    ('POST', f'/{INDEX}/_delete_by_query', ('wait_for_completion',)),
    ('POST', f'/{INDEX}/_update_by_query', ('wait_for_completion',)),
    ('POST', f'/{INDEX}/_doc', ('refresh',)),
    ('PUT', '/_bulk', ()),
    ('POST', f'/{INDEX}/_search', ('scroll',)),
    ('POST', '/_search/scroll', ()),
    ('DELETE', '/_search/scroll', ()),
]


# =============================================================================
# The client
# =============================================================================


def test_every_request_goes_to_the_proxy_with_its_hooks_and_no_key(standin):
    store = _store(standin)

    # A HEAD answers a HeadApiResponse, true for a 200
    assert bool(store._doesCollectionExist()) is True
    store.client.info()

    assert [(r['method'], r['path']) for r in standin.requests] == [('HEAD', f'/{INDEX}'), ('GET', '/')]
    for request in standin.requests:
        headers = request['headers']
        # The proxy's hooks: the connection's label and the engine's token
        assert headers[CREDENTIAL_HEADER] == LABEL
        assert headers[ENGINE_HEADER] == ENGINE_TOKEN
        # No key of the node's own: the proxy writes the connection's
        assert 'authorization' not in headers
        assert headers['user-agent'].startswith('elasticsearch-py/')


def test_the_store_holds_no_host_port_or_key_on_an_elastic_cloud_type(standin):
    store = _store(standin)

    assert (store.host, store.port) == ('', 0)
    assert not hasattr(store, 'apikey')


def test_the_calls_the_node_makes_reach_the_proxy_as_the_table_lists_them(standin):
    _node_calls(_store(standin).client)

    seen = [
        (r['method'], r['path'], tuple(sorted(name for name, _ in query_pairs(r['query'])))) for r in standin.requests
    ]
    assert seen == NODE_CALLS
    for request in standin.requests:
        assert request['headers'][CREDENTIAL_HEADER] == LABEL and 'authorization' not in request['headers']


def test_the_environments_proxy_is_not_followed(standin):
    """The fixture points HTTP(S)_PROXY nowhere: urllib3's pool connects to the host it was given."""
    connection_client(egress_credential(standin.url)).info()

    assert [r['path'] for r in standin.requests] == ['/']


def test_a_redirect_is_not_followed_so_the_hooks_never_leave_the_proxy(standin):
    with _StandIn() as elsewhere:
        standin.redirect = f'{elsewhere.url}/'
        client = connection_client(egress_credential(standin.url))

        with pytest.raises(Exception):
            client.info()

        assert len(standin.requests) == 1
        assert elsewhere.requests == []


def test_an_answer_without_the_product_header_is_refused_by_the_client(standin):
    """Why the proxy must relay X-Elastic-Product: without it every 2xx fails in the client."""
    standin.product = False

    with pytest.raises(UnsupportedProductError):
        connection_client(egress_credential(standin.url)).info()


def test_an_https_hop_is_given_the_credentials_tls_context_and_an_http_one_none(monkeypatch):
    built = MagicMock()
    monkeypatch.setattr(elasticsearch_store, 'Elasticsearch', built)

    secure = egress_credential('https://rr-egress-proxy:8443/h/elasticsearch')
    connection_client(secure)
    plain = egress_credential('http://127.0.0.1:7480/h/elasticsearch')
    connection_client(plain)

    (secure_hosts,), secure_options = built.call_args_list[0]
    assert secure_hosts == [
        {'scheme': 'https', 'host': 'rr-egress-proxy', 'port': 8443, 'path_prefix': '/h/elasticsearch'}
    ]
    assert secure_options['ssl_context'] is secure.verify
    (plain_hosts,), plain_options = built.call_args_list[1]
    assert plain_hosts == [{'scheme': 'http', 'host': '127.0.0.1', 'port': 7480, 'path_prefix': '/h/elasticsearch'}]
    assert 'ssl_context' not in plain_options
    for options in (secure_options, plain_options):
        assert 'api_key' not in options and 'basic_auth' not in options
        assert options['headers'] == {CREDENTIAL_HEADER: LABEL, ENGINE_HEADER: ENGINE_TOKEN}


def test_a_proxy_url_with_no_port_takes_its_schemes(monkeypatch):
    built = MagicMock()
    monkeypatch.setattr(elasticsearch_store, 'Elasticsearch', built)

    connection_client(egress_credential('https://rr-egress-proxy/h/elasticsearch'))

    assert built.call_args.args[0][0]['port'] == 443


# =============================================================================
# The start
# =============================================================================


class _Global(IGlobal):
    """The node's IGlobal with ``server`` settable: the engine's base makes it a read-only property."""

    server = None


def _begin(standin):
    glb = _Global.__new__(_Global)
    glb.glb = SimpleNamespace(logicalType='elasticsearch', connConfig={})
    glb.IEndpoint = MagicMock()
    glb.server = SimpleNamespace(credential=lambda: egress_credential(standin.url))
    config = {'profile': 'cloud-serverless', 'index': INDEX, 'score': 0.5, 'mode': 'vstore', 'search': False}
    glb._begin_elasticsearch(config, {})
    return glb


def test_the_start_check_reaches_the_cluster_through_the_proxy(standin):
    glb = _begin(standin)

    assert [(r['method'], r['path']) for r in standin.requests] == [('GET', '/')]
    assert standin.requests[0]['headers'][CREDENTIAL_HEADER] == LABEL
    assert glb.store is not None


def test_the_proxys_refusal_of_the_start_check_is_named_in_its_own_words(standin):
    standin.refused.add('/')

    with pytest.raises(RuntimeError) as raised:
        _begin(standin)

    assert str(raised.value) == (
        f"Elasticsearch: the egress proxy refused the request ({REFUSAL}): check the node's Elasticsearch connection"
    )
    assert standin.url not in str(raised.value) and '127.0.0.1' not in str(raised.value)
    # One attempt: a refusal is never retried
    assert len(standin.requests) == 1


# =============================================================================
# The type
# =============================================================================


def _elasticsearch_type():
    """The engine's elasticsearch type, as the proxy serves it."""
    engine = IJson.toDict(getCredentialTypes([]))
    assert 'elasticsearch' in engine, 'the engine reads another services.credentials.json'
    return CredentialTypes.from_mapping({'elasticsearch': engine['elasticsearch']}, strict=True).get('elasticsearch')


def _permits(ctype, method, path, query=''):
    return ctype.rules.matcher(()).permits(method, path, lambda name: [], query_pairs(query))


def test_the_engines_elasticsearch_type_writes_the_key_as_an_api_key():
    ctype = _elasticsearch_type()

    assert ctype.origin_field == 'url'
    assert [(p.kind, p.name, p.value.text) for p in ctype.auth] == [('header', 'authorization', 'ApiKey $apikey')]
    assert not ctype.rules.scoped


@pytest.mark.parametrize('method, path, names', NODE_CALLS)
def test_the_type_lets_through_every_call_the_node_makes(method, path, names):
    assert _permits(_elasticsearch_type(), method, path, '&'.join(f'{name}=x' for name in names))


@pytest.mark.parametrize(
    'method, path, query',
    [
        # Another index's, or many indices', by wildcard, list or _all
        ('POST', '/logs-*/_search', ''),
        ('POST', '/docs,secrets/_search', ''),
        ('POST', '/_all/_search', ''),
        ('POST', '/_search', ''),
        ('DELETE', '/_all', ''),
        # Hidden and system indices
        ('POST', '/.security-7/_search', ''),
        ('HEAD', '/.kibana', ''),
        # The cluster, security and snapshots
        ('PUT', '/_cluster/settings', ''),
        ('GET', '/_cat/indices', ''),
        ('POST', '/_security/api_key', ''),
        ('PUT', '/_snapshot/repo', ''),
        ('GET', '/_nodes', ''),
        # An index's settings, mapping or alias changed; a document read or deleted by id
        ('PUT', '/docs/_settings', ''),
        ('PUT', '/docs/_mapping', ''),
        ('POST', '/_aliases', ''),
        ('DELETE', '/docs/_doc/1', ''),
        # A clear of every scroll at once
        ('DELETE', '/_search/scroll/_all', ''),
        # A query parameter the node never sends
        ('POST', '/docs/_search', 'q=*'),
        ('POST', '/docs/_doc', 'pipeline=x'),
    ],
)
def test_the_type_refuses_the_calls_the_node_never_makes(method, path, query):
    assert not _permits(_elasticsearch_type(), method, path, query)
