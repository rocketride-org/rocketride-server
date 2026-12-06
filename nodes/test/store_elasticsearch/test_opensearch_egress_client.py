# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
OpenSearch on its connection: the real opensearch-py client goes to the egress proxy only, with its hooks and no credential.

The client is the node's own (``opensearch_client.connection_client``),
built on a connection at a stand-in for the proxy: a local HTTP server that
answers the calls the node makes as OpenSearch 2 answers them and records
each request (method, path, query, headers). Every request reaches it with
the connection's label and the engine's token, and with no
``Authorization``: the proxy writes the connection's Basic user and
password. The client keeps opensearch-py's urllib3 connection, which reads
no ``HTTP(S)_PROXY`` and follows no redirect, so the label and the token
reach the proxy and nothing else. The proxy's refusal, which opensearch-py
raises without the answer's headers, carries them on the error
(``answer_headers``), so the start names it in the proxy's words.

The ``opensearch`` type is the engine's own answer, read from this tree's
``services.credentials.json``: every call the node makes is one its rules let
through, and the calls the node never makes are refused.

Basic authentication, the old path, is checked against the same stand-in
playing the cluster itself: its requests still carry the node's own
``Authorization: Basic`` and no hook, as before the connection was added.
"""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from typing import Any, Dict, List
from unittest.mock import MagicMock
from urllib.parse import parse_qsl, urlsplit

import pytest

pytest.importorskip('opensearchpy')

from rocketlib import IJson, getCredentialTypes  # noqa: E402

from ai.egress.client import REFUSAL_REASON_HEADER, REFUSED_HEADER  # noqa: E402
from ai.egress.credential_types import CredentialTypes  # noqa: E402
from ai.egress.label import CREDENTIAL_HEADER, ENGINE_HEADER  # noqa: E402
from ai.egress.rules import query_pairs  # noqa: E402

from nodes.store_elasticsearch import opensearch_client  # noqa: E402
from nodes.store_elasticsearch.constants import VECTOR_FIELD  # noqa: E402
from nodes.store_elasticsearch.IGlobal import IGlobal, _proxy_refusal  # noqa: E402
from nodes.store_elasticsearch.opensearch_client import connection_client  # noqa: E402

from .._egress import ENGINE_TOKEN, LABEL, egress_credential  # noqa: E402

#: The prefix the proxy serves the opensearch type under; the rest of a path is what goes upstream.
PREFIX = '/h/opensearch'

#: The proxy's refusal sentence, as http_relay.refusal writes it.
REFUSAL = 'the opensearch connection does not allow this request'

#: The node's collection.
INDEX = 'docs'

#: A vector document's id, as the node builds it: objectId.chunkId.
DOC_ID = 'obj-1.0'


# =============================================================================
# The stand-in
# =============================================================================


class _StandIn:
    """
    A local HTTP server standing in for the proxy and the OpenSearch cluster behind it.

    It answers the calls the node makes with what OpenSearch 2 answers,
    keeping whether the index exists and its mapping; a path in ``refused``
    gets the proxy's refusal instead, and ``redirect`` sends every request
    elsewhere with a 302. ``requests`` lists ``{method, path, query,
    headers}``, the path as it would go upstream (the ``/h/opensearch``
    prefix taken off).
    """

    def __init__(self) -> None:
        self.requests: List[Dict[str, Any]] = []
        self.refused: set = set()
        self.redirect = None
        self.exists = False
        self.properties: Dict[str, Any] = {}
        self._httpd = None

    def _answer(self, method: str, path: str, query: Dict[str, str], body: Any) -> Any:
        """The JSON OpenSearch answers a call with (None for a HEAD), or ``...`` for an answer of 404."""
        shards = {'total': 1, 'successful': 1, 'skipped': 0, 'failed': 0}
        hit = {'_index': INDEX, '_id': '1', '_score': 1.0, '_source': {'content': 'Paris'}}
        if (method, path) == ('GET', '/'):
            return {
                'name': 'node-1',
                'cluster_name': 'os',
                'version': {'distribution': 'opensearch', 'number': '2.17.0'},
            }
        if (method, path) == ('HEAD', f'/{INDEX}'):
            return None if self.exists else ...
        if (method, path) == ('PUT', f'/{INDEX}'):
            self.exists = True
            self.properties = (json.loads(body or b'{}').get('mappings') or {}).get('properties') or {}
            return {'acknowledged': True, 'index': INDEX}
        if (method, path) == ('DELETE', f'/{INDEX}'):
            self.exists, self.properties = False, {}
            return {'acknowledged': True}
        if (method, path) == ('GET', f'/{INDEX}/_mapping'):
            return {INDEX: {'mappings': {'properties': self.properties}}}
        if (method, path) == ('POST', f'/{INDEX}/_doc'):
            return {'_index': INDEX, '_id': 'new-1', 'result': 'created'}
        if (method, path) == ('PUT', f'/{INDEX}/_doc/{DOC_ID}'):
            return {'_index': INDEX, '_id': DOC_ID, 'result': 'created'}
        if (method, path) == ('POST', f'/{INDEX}/_search'):
            if 'scroll' in query:
                return {'_scroll_id': 'scroll-1', 'hits': {'hits': [hit]}, '_shards': shards}
            return {'hits': {'total': {'value': 1, 'relation': 'eq'}, 'hits': [hit]}, '_shards': shards}
        if (method, path) == ('POST', '/_search/scroll'):
            return {'_scroll_id': 'scroll-1', 'hits': {'hits': []}, '_shards': shards}
        if (method, path) == ('DELETE', '/_search/scroll'):
            return {'succeeded': True, 'num_freed': 1}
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
                data = b'' if method == 'HEAD' or answer is None else json.dumps(answer).encode()
                self.send_response(status)
                self.send_header('content-type', 'application/json; charset=UTF-8')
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


def _node_calls(client) -> None:
    """Every call the node's OpenSearch path makes, through the node's own client (IInstance.py's order)."""
    client.client.info()
    # The text lane: the index created when missing, the text indexed with a generated id
    client.ensure_index_text(index=INDEX)
    client.upsert_document(index=INDEX, doc_id=None, body={'content': 'Paris'}, refresh=False)
    # The documents lane: a text mapping is no knn_vector, so the index is deleted and recreated
    client.ensure_index_vector(index=INDEX, dimension=3)
    client.upsert_vector_document(
        index=INDEX, doc_id=DOC_ID, vector=[0.1, 0.2, 0.3], content='Paris', metadata={'objectId': 'obj-1'}
    )
    # The questions lane: a vector search, and the text path's scan (scroll, next page, clear)
    client.search_vector(index=INDEX, vector=[0.1, 0.2, 0.3], k=10)
    assert [hit['_id'] for hit in client.search_text_all(index=INDEX, query='Paris')] == ['1']


#: Every call the node makes, as it reaches the proxy: (method, path, query parameter names).
NODE_CALLS = [
    ('GET', '/', ()),
    ('HEAD', f'/{INDEX}', ()),
    ('PUT', f'/{INDEX}', ()),
    ('POST', f'/{INDEX}/_doc', ('refresh',)),
    ('HEAD', f'/{INDEX}', ()),
    ('GET', f'/{INDEX}/_mapping', ()),
    ('DELETE', f'/{INDEX}', ()),
    ('PUT', f'/{INDEX}', ()),
    ('GET', f'/{INDEX}/_mapping', ()),
    ('PUT', f'/{INDEX}/_doc/{DOC_ID}', ('refresh',)),
    ('POST', f'/{INDEX}/_search', ()),
    ('POST', f'/{INDEX}/_search', ('scroll', 'size')),
    ('POST', '/_search/scroll', ()),
    ('DELETE', '/_search/scroll', ()),
]


# =============================================================================
# The client
# =============================================================================


def test_every_request_goes_to_the_proxy_with_its_hooks_and_no_credential(standin):
    client = connection_client(egress_credential(standin.url))

    assert client.client.indices.exists(index=INDEX) is False
    client.client.info()

    assert [(r['method'], r['path']) for r in standin.requests] == [('HEAD', f'/{INDEX}'), ('GET', '/')]
    for request in standin.requests:
        headers = request['headers']
        # The proxy's hooks: the connection's label and the engine's token
        assert headers[CREDENTIAL_HEADER] == LABEL
        assert headers[ENGINE_HEADER] == ENGINE_TOKEN
        # No user or password of the node's own: the proxy writes the connection's
        assert 'authorization' not in headers
        assert headers['user-agent'].startswith('opensearch-py/')


def test_the_calls_the_node_makes_reach_the_proxy_as_the_table_lists_them(standin):
    _node_calls(connection_client(egress_credential(standin.url)))

    seen = [
        (r['method'], r['path'], tuple(sorted(name for name, _ in query_pairs(r['query'])))) for r in standin.requests
    ]
    assert seen == NODE_CALLS
    # The vector index was recreated as a knn_vector of the node's dimension
    assert standin.properties[VECTOR_FIELD] == {
        'type': 'knn_vector',
        'dimension': 3,
        'method': {'name': 'hnsw', 'engine': 'faiss', 'space_type': 'cosinesimil'},
    }
    for request in standin.requests:
        assert request['headers'][CREDENTIAL_HEADER] == LABEL and 'authorization' not in request['headers']


def test_the_environments_proxy_is_not_followed(standin):
    """The fixture points HTTP(S)_PROXY nowhere: urllib3's pool connects to the host it was given."""
    connection_client(egress_credential(standin.url)).client.info()

    assert [r['path'] for r in standin.requests] == ['/']


def test_a_redirect_is_not_followed_so_the_hooks_never_leave_the_proxy(standin):
    with _StandIn() as elsewhere:
        standin.redirect = f'{elsewhere.url}/'
        client = connection_client(egress_credential(standin.url), max_retries=0)

        with pytest.raises(Exception):
            client.client.info()

        assert len(standin.requests) == 1
        assert elsewhere.requests == []


@pytest.mark.parametrize('call', ['info', 'exists'], ids=['body', 'head'])
def test_the_proxys_refusal_keeps_its_headers_on_the_error(standin, call):
    """opensearch-py drops a failed answer's headers; the node's connection keeps them, a HEAD's sentence included."""
    standin.refused.update({'/', f'/{INDEX}'})
    client = connection_client(egress_credential(standin.url), max_retries=0)

    with pytest.raises(Exception) as raised:
        client.client.info() if call == 'info' else client.client.indices.exists(index=INDEX)

    assert raised.value.status_code == 403
    assert raised.value.answer_headers[REFUSED_HEADER] == 'refused'
    assert _proxy_refusal(raised.value) == REFUSAL


def test_a_clusters_own_error_is_never_read_as_the_proxys(standin):
    """A 404 from the cluster carries no x-rr-proxy: the headers ride along, and no refusal is read from them."""
    client = connection_client(egress_credential(standin.url), max_retries=0)

    with pytest.raises(Exception) as raised:
        client.client.indices.get_mapping(index='missing')

    assert raised.value.status_code == 404 and REFUSED_HEADER not in raised.value.answer_headers
    assert _proxy_refusal(raised.value) is None


def test_an_https_hop_is_given_the_credentials_tls_context_and_an_http_one_none(monkeypatch):
    built = MagicMock()
    monkeypatch.setattr(opensearch_client, 'OpenSearch', built)

    secure = egress_credential('https://rr-egress-proxy:8443/h/opensearch')
    connection_client(secure)
    plain = egress_credential('http://127.0.0.1:7480/h/opensearch')
    connection_client(plain)

    secure_call, plain_call = built.call_args_list
    assert secure_call.kwargs['hosts'] == [
        {'scheme': 'https', 'host': 'rr-egress-proxy', 'port': 8443, 'url_prefix': '/h/opensearch'}
    ]
    assert secure_call.kwargs['use_ssl'] is True and secure_call.kwargs['ssl_context'] is secure.verify
    assert plain_call.kwargs['hosts'] == [
        {'scheme': 'http', 'host': '127.0.0.1', 'port': 7480, 'url_prefix': '/h/opensearch'}
    ]
    assert 'ssl_context' not in plain_call.kwargs and 'use_ssl' not in plain_call.kwargs
    for call in (secure_call, plain_call):
        # No credential, and the cluster's certificate is the proxy's to check
        assert call.kwargs['http_auth'] is None
        assert not {'api_key', 'verify_certs', 'ssl_show_warn'} & set(call.kwargs)
        assert call.kwargs['headers'] == {CREDENTIAL_HEADER: LABEL, ENGINE_HEADER: ENGINE_TOKEN}
        assert call.kwargs['connection_class'] is opensearch_client._proxy_connection_class()


def test_a_proxy_url_with_no_port_takes_its_schemes(monkeypatch):
    """opensearch-py takes 9200 for a host with none: the scheme's port is named."""
    built = MagicMock()
    monkeypatch.setattr(opensearch_client, 'OpenSearch', built)

    connection_client(egress_credential('https://rr-egress-proxy/h/opensearch'))
    connection_client(egress_credential('http://rr-egress-proxy/h/opensearch'))

    assert [call.kwargs['hosts'][0]['port'] for call in built.call_args_list] == [443, 80]


# =============================================================================
# The start
# =============================================================================


class _Global(IGlobal):
    """The node's IGlobal with ``server`` settable: the engine's base makes it a read-only property."""

    server = None


def _begin(standin):
    glb = _Global.__new__(_Global)
    glb.glb = SimpleNamespace(logicalType='opensearch', connConfig={})
    glb.IEndpoint = MagicMock()
    glb.server = SimpleNamespace(credential=lambda: egress_credential(standin.url))
    config = {
        'auth': 'connection',
        'host': 'http://never-read:1',
        'collection': INDEX,
        'mode': 'index',
        'search': False,
    }
    glb._begin_opensearch(config)
    return glb


def test_the_start_check_reaches_the_cluster_through_the_proxy(standin):
    glb = _begin(standin)

    assert [(r['method'], r['path']) for r in standin.requests] == [('GET', '/')]
    assert standin.requests[0]['headers'][CREDENTIAL_HEADER] == LABEL
    assert 'authorization' not in standin.requests[0]['headers']
    assert glb.client is not None and glb.host == ''


def test_the_proxys_refusal_of_the_start_check_is_named_in_its_own_words(standin):
    standin.refused.add('/')

    with pytest.raises(RuntimeError) as raised:
        _begin(standin)

    assert str(raised.value) == (
        f"OpenSearch: the egress proxy refused the request ({REFUSAL}): check the node's OpenSearch connection"
    )
    assert standin.url not in str(raised.value) and '127.0.0.1' not in str(raised.value)
    # One attempt: a refusal is never retried
    assert len(standin.requests) == 1


def test_the_connections_client_holds_no_credential(standin):
    """No user, password or Authorization anywhere in the client the node keeps: the proxy holds them."""
    glb = _begin(standin)

    connection = glb.client.client.transport.get_connection()
    assert connection.http_auth is None
    assert 'authorization' not in {name.lower() for name in connection.headers}
    assert connection.headers[CREDENTIAL_HEADER] == LABEL


# =============================================================================
# The old path: basic authentication, unchanged
# =============================================================================

#: The user and password a pipe in basic authentication holds.
USER, PASSWORD = 'admin', 'os-basic-password-0123'  # gitleaks:allow (a fixture: a basic-auth pipe's password)


def test_basic_authentication_still_sends_its_own_credential_to_its_own_host(standin):
    """The field set: the node's client goes straight to its host with Authorization: Basic, as on the tip."""
    import base64

    glb = _Global.__new__(_Global)
    glb.glb = SimpleNamespace(logicalType='opensearch', connConfig={})
    glb.IEndpoint = MagicMock()
    glb.server = MagicMock()
    host = standin.url[: -len(PREFIX)]
    config = {
        'auth': 'none',
        'host': host,
        'collection': INDEX,
        'mode': 'index',
        'search': False,
    }
    # No authentication first: plain http, no Authorization
    glb._begin_opensearch(config)
    (plain,) = standin.requests
    assert 'authorization' not in plain['headers'] and CREDENTIAL_HEADER not in plain['headers']

    # Basic authentication's own client, built as _begin_opensearch builds it but on the plain http
    # stand-in (the start upgrades its host to https, which the stand-in does not serve; that upgrade
    # is pinned in test_opensearch_connection.py): the user and password as opensearch-py's
    # http_auth writes them, and no hook
    from nodes.store_elasticsearch.opensearch_client import OpenSearchClient

    client = OpenSearchClient(host=host, username=USER, password=PASSWORD, verify_certs=False, ssl_show_warn=False)
    client.client.info()
    basic = standin.requests[-1]['headers']
    assert basic['authorization'] == 'Basic ' + base64.b64encode(f'{USER}:{PASSWORD}'.encode()).decode()
    assert CREDENTIAL_HEADER not in basic and ENGINE_HEADER not in basic
    glb.server.credential.assert_not_called()


# =============================================================================
# The type
# =============================================================================


def _opensearch_type():
    """The engine's opensearch type, as the proxy serves it."""
    engine = IJson.toDict(getCredentialTypes([]))
    assert 'opensearch' in engine, 'the engine reads another services.credentials.json'
    return CredentialTypes.from_mapping({'opensearch': engine['opensearch']}, strict=True).get('opensearch')


def _permits(ctype, method, path, query=''):
    return ctype.rules.matcher(()).permits(method, path, lambda name: [], query_pairs(query))


def test_the_engines_opensearch_type_writes_basic_from_the_user_and_password():
    ctype = _opensearch_type()

    assert ctype.origin_field == 'url'
    (placement,) = ctype.auth
    assert (placement.kind, placement.name, placement.basic.names) == (
        'header',
        'authorization',
        ('username', 'password'),
    )
    assert (ctype.tls.ca, ctype.tls.verify) == ('caCertificate', '')
    assert not ctype.rules.scoped


@pytest.mark.parametrize('method, path, names', NODE_CALLS)
def test_the_type_lets_through_every_call_the_node_makes(method, path, names):
    assert _permits(_opensearch_type(), method, path, '&'.join(f'{name}=x' for name in names))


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
        ('POST', '/.opendistro_security/_search', ''),
        ('HEAD', '/.kibana', ''),
        # Bulk, which the node never sends
        ('PUT', '/_bulk', ''),
        ('POST', '/_bulk', ''),
        # The cluster, the security plugin's other calls and snapshots
        ('PUT', '/_cluster/settings', ''),
        ('GET', '/_cat/indices', ''),
        ('GET', '/_plugins/_security/api/internalusers', ''),
        ('PUT', '/_snapshot/repo', ''),
        # An index's settings, mapping or alias changed; a document read or deleted by id
        ('PUT', '/docs/_settings', ''),
        ('PUT', '/docs/_mapping', ''),
        ('POST', '/_aliases', ''),
        ('GET', '/docs/_doc/1', ''),
        ('DELETE', '/docs/_doc/1', ''),
        # A clear of every scroll at once
        ('DELETE', '/_search/scroll/_all', ''),
        # A query parameter the node never sends
        ('POST', '/docs/_search', 'q=*'),
        ('POST', '/docs/_doc', 'pipeline=x'),
        ('PUT', '/docs/_doc/1', 'pipeline=x'),
    ],
)
def test_the_type_refuses_the_calls_the_node_never_makes(method, path, query):
    assert not _permits(_opensearch_type(), method, path, query)
