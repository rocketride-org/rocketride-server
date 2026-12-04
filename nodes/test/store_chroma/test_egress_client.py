# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
store_chroma's real chromadb client goes to the egress proxy only, with the proxy's hooks and no key (R121).

The client is built by the node's own code (``client.connect``) on a
connection at a stand-in for the proxy: a local HTTP server that answers the
Chroma calls the client makes and records each request (method, path,
headers). Every request reaches it with the connection's label and the
engine's token, and with no token of its own: the proxy writes the
connection's. Both of chromadb's servers (the client's and its admin
client's) send through the node's one httpx client, which never follows the
environment's ``HTTP_PROXY``. The proxy's refusal is named in its own words,
and a failed open names the tenant, the database and why, never the proxy's
address. The variables that changed chromadb's TLS or credential before are
named in a warning and change nothing.

The chroma type is the engine's own answer, read from this tree's
``services.credentials.json``: every request the client made is one its
rules let through for the node's tenant and database, and the calls the node
never makes are refused.
"""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List
from urllib.parse import urlsplit

import pytest

pytest.importorskip('chromadb')

from rocketlib import IJson, getCredentialTypes  # noqa: E402

from ai.egress.client import REFUSAL_REASON_HEADER, REFUSED_HEADER  # noqa: E402
from ai.egress.credential_types import CredentialTypes  # noqa: E402
from ai.egress.label import CREDENTIAL_HEADER, ENGINE_HEADER  # noqa: E402
from ai.egress.rules import query_pairs  # noqa: E402

from .._egress import ENGINE_TOKEN, LABEL, egress_credential  # noqa: E402

import nodes.store_chroma.client as chroma_client  # noqa: E402
from nodes.store_chroma.chroma import Store  # noqa: E402

#: The prefix the proxy serves the chroma type under; the rest of a path is what goes upstream.
PREFIX = '/h/chroma'

#: The node's tenant and database: its scopes, which the connection lists.
TENANT, DATABASE = 'default_tenant', 'default_database'
TARGETS = (TENANT, DATABASE)

#: The base of every call the client makes under the node's tenant and database.
BASE = f'/api/v2/tenants/{TENANT}/databases/{DATABASE}'

#: What the proxy refuses with, as http_relay.refusal writes it.
REFUSAL = 'the chroma connection does not allow this request'


# =============================================================================
# The stand-in
# =============================================================================


class _StandIn:
    """
    A local HTTP server standing in for the proxy and the Chroma server behind it.

    It answers the calls chromadb's client makes to open, read the version
    and list the collections; a path in ``refused`` gets the proxy's refusal
    instead. ``requests`` lists ``{method, path, query, headers}``, the path
    as it would go upstream (the ``/h/chroma`` prefix taken off).
    """

    def __init__(self) -> None:
        self.requests: List[Dict[str, Any]] = []
        self.refused: set = set()
        self._httpd = None

    def _answer(self, method: str, path: str) -> Any:
        """The JSON a Chroma server answers a call with, or None for a path it does not serve."""
        routes = {
            ('GET', '/api/v2/auth/identity'): {'user_id': '', 'tenant': TENANT, 'databases': [DATABASE]},
            ('GET', f'/api/v2/tenants/{TENANT}'): {'name': TENANT},
            ('GET', BASE): {'id': '00000000-0000-4000-8000-000000000001', 'name': DATABASE, 'tenant': TENANT},
            ('GET', '/api/v2/version'): '1.0.0',
            ('GET', f'{BASE}/collections'): [],
        }
        return routes.get((method, path))

    def __enter__(self) -> '_StandIn':
        standin = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def _serve(self, method: str) -> None:
                if self.headers.get('content-length'):
                    self.rfile.read(int(self.headers['content-length']))
                parts = urlsplit(self.path)
                path = parts.path[len(PREFIX) :] if parts.path.startswith(PREFIX) else parts.path
                standin.requests.append(
                    {
                        'method': method,
                        'path': path,
                        'query': parts.query,
                        'headers': {name.lower(): value for name, value in self.headers.items()},
                    }
                )
                if path in standin.refused:
                    status, extra = 403, {REFUSED_HEADER: 'refused', REFUSAL_REASON_HEADER: f'not_allowed: {REFUSAL}'}
                    body: Any = {'error': 'not_allowed', 'message': REFUSAL}
                else:
                    body = standin._answer(method, path)
                    status, extra = (200, {}) if body is not None else (404, {})
                    if body is None:
                        body = {'error': 'NotFoundError', 'message': f'{path} not found'}
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header('content-type', 'application/json')
                for name, value in extra.items():
                    self.send_header(name, value)
                self.send_header('content-length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self) -> None:
                self._serve('GET')

            def do_POST(self) -> None:
                self._serve('POST')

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
    """A stand-in, with an environment that would send a client trusting it elsewhere, and no Chroma variables."""
    # A proxy that does not answer: a client that followed it would never reach the stand-in
    for name in ('HTTP_PROXY', 'http_proxy', 'ALL_PROXY', 'all_proxy'):
        monkeypatch.setenv(name, 'http://127.0.0.1:9')
    for name in ('NO_PROXY', 'no_proxy'):
        monkeypatch.delenv(name, raising=False)
    for name in (
        'CHROMA_SERVER_SSL_VERIFY',
        'CHROMA_CLIENT_AUTH_PROVIDER',
        'CHROMA_CLIENT_AUTH_CREDENTIALS',
        'CHROMA_AUTH_TOKEN_TRANSPORT_HEADER',
        'CHROMA_OVERWRITE_SINGLETON_TENANT_DATABASE_ACCESS_FROM_AUTH',
        'CHROMA_SERVER_API_DEFAULT_PATH',
        'CHROMA_SERVER_HOST',
        'CHROMA_SERVER_HTTP_PORT',
    ):
        monkeypatch.delenv(name, raising=False)
    with _StandIn() as server:
        yield server


@pytest.fixture
def warnings(monkeypatch):
    """The warnings the node's client writes."""
    written: List[str] = []
    monkeypatch.setattr(chroma_client, 'warning', written.append)
    return written


def _chroma_type():
    """The engine's chroma type, as the proxy serves it."""
    engine = IJson.toDict(getCredentialTypes([]))
    assert 'chroma' in engine, 'the engine reads another services.credentials.json'
    return CredentialTypes.from_mapping({'chroma': engine['chroma']}, strict=True).get('chroma')


def _permits(ctype, method, path, query='', targets=TARGETS):
    return ctype.rules.matcher(targets).permits(method, path, lambda name: [], query_pairs(query))


# =============================================================================
# The client
# =============================================================================


def test_every_request_goes_to_the_proxy_with_its_hooks_and_no_token(standin, warnings):
    client = chroma_client.connect(egress_credential(standin.url), TENANT, DATABASE)
    try:
        store = Store('chroma', {'collection': 'docs', 'score': 0.5}, {}, client)
        assert store._doesCollectionExist() is False
    finally:
        client.close()

    # The client opened (identity, tenant, database), read the version and listed the collections
    assert [(r['method'], r['path']) for r in standin.requests] == [
        ('GET', '/api/v2/auth/identity'),
        ('GET', f'/api/v2/tenants/{TENANT}'),
        ('GET', BASE),
        ('GET', '/api/v2/version'),
        ('GET', f'{BASE}/collections'),
    ]
    for request in standin.requests:
        headers = request['headers']
        # The proxy's hooks: the connection's label and the engine's token
        assert headers[CREDENTIAL_HEADER] == LABEL
        assert headers[ENGINE_HEADER] == ENGINE_TOKEN
        # No token of the node's own: the proxy writes the connection's
        assert 'x-chroma-token' not in headers and 'authorization' not in headers
        assert headers['user-agent'].startswith('Chroma Python Client')
    assert warnings == []


def test_both_of_chromadbs_servers_send_through_the_nodes_one_client(standin, warnings):
    client = chroma_client.connect(egress_credential(standin.url), TENANT, DATABASE)
    try:
        session = client._server._session
        assert session is client._admin_client._server._session
        # It never follows the environment's HTTP_PROXY (which the stand-in's fixture points nowhere)
        assert session.trust_env is False
    finally:
        client.close()
    assert session.is_closed


def test_every_request_the_client_made_is_one_the_type_lets_through(standin, warnings):
    ctype = _chroma_type()
    client = chroma_client.connect(egress_credential(standin.url), TENANT, DATABASE)
    try:
        client.get_version()
        client.list_collections()
    finally:
        client.close()

    assert standin.requests
    for request in standin.requests:
        assert _permits(ctype, request['method'], request['path'], request['query']), request


def test_the_proxys_refusal_is_named_in_its_own_words(standin, warnings):
    client = chroma_client.connect(egress_credential(standin.url), TENANT, DATABASE)
    standin.refused.add('/api/v2/version')
    try:
        with pytest.raises(chroma_client.ChromaRefused, match=REFUSAL):
            client.get_version()
    finally:
        client.close()


def test_a_failed_open_names_the_tenant_the_database_and_why_never_the_proxy(standin, warnings):
    standin.refused.add(BASE)

    with pytest.raises(Exception) as caught:
        chroma_client.connect(egress_credential(standin.url), TENANT, DATABASE)

    message = str(caught.value)
    assert f'tenant {TENANT}, database {DATABASE}' in message
    assert "the node's Chroma connection" in message
    assert REFUSAL in message
    assert standin.url not in message and '127.0.0.1' not in message


@pytest.mark.parametrize(
    'refused',
    [
        # chromadb answers any failure of its tenant check with "Could not connect to tenant ..."
        f'/api/v2/tenants/{TENANT}',
        # and any failure of its identity call with ValueError(str(e))
        '/api/v2/auth/identity',
    ],
)
def test_a_tenant_the_connection_does_not_list_is_the_proxys_refusal_not_chromadbs_guess(standin, warnings, refused):
    standin.refused.add(refused)

    with pytest.raises(Exception) as caught:
        chroma_client.connect(egress_credential(standin.url), TENANT, DATABASE)

    message = str(caught.value)
    assert f'tenant {TENANT}, database {DATABASE}' in message
    assert f'the egress proxy refused the request: {REFUSAL}' in message
    assert 'Are you sure it exists' not in message
    assert standin.url not in message and '127.0.0.1' not in message


def test_the_refusal_behind_chromadbs_own_error_is_found_through_its_context():
    refusal = chroma_client.ChromaRefused('the egress proxy refused the request: no')
    try:
        try:
            raise refusal
        except Exception:
            raise ValueError('Could not connect to tenant t. Are you sure it exists?')
    except ValueError as e:
        wrapped = e

    assert chroma_client._refusal_behind(wrapped) is refusal
    assert chroma_client._refusal_behind(ValueError('Could not connect to tenant t.')) is None


def test_the_variables_that_changed_tls_or_the_credential_are_named_and_change_nothing(standin, warnings, monkeypatch):
    secret = 'token-from-the-environment'  # gitleaks:allow (a fixture: a token no request may carry)
    monkeypatch.setenv('CHROMA_SERVER_SSL_VERIFY', 'false')
    monkeypatch.setenv('CHROMA_CLIENT_AUTH_PROVIDER', 'chromadb.auth.token_authn.TokenAuthClientProvider')
    monkeypatch.setenv('CHROMA_CLIENT_AUTH_CREDENTIALS', secret)
    monkeypatch.setenv('CHROMA_AUTH_TOKEN_TRANSPORT_HEADER', 'X-Chroma-Token')

    client = chroma_client.connect(egress_credential(standin.url), TENANT, DATABASE)
    client.close()

    named = ' '.join(warnings)
    for name in (
        'CHROMA_SERVER_SSL_VERIFY',
        'CHROMA_CLIENT_AUTH_PROVIDER',
        'CHROMA_CLIENT_AUTH_CREDENTIALS',
        'CHROMA_AUTH_TOKEN_TRANSPORT_HEADER',
    ):
        assert name in named
    assert secret not in named
    for request in standin.requests:
        assert secret not in json.dumps(request['headers'])
        assert 'x-chroma-token' not in request['headers'] and 'authorization' not in request['headers']


def test_the_settings_pin_what_the_environment_could_redirect(monkeypatch):
    monkeypatch.setenv('CHROMA_SERVER_API_DEFAULT_PATH', '/api/v1')
    monkeypatch.setenv('CHROMA_OVERWRITE_SINGLETON_TENANT_DATABASE_ACCESS_FROM_AUTH', 'true')
    monkeypatch.setenv('CHROMA_SERVER_HOST', 'elsewhere.example.com')

    settings = chroma_client.settings_for('http://127.0.0.1:7480/h/chroma')

    assert settings.chroma_server_host == 'http://127.0.0.1:7480/h/chroma'
    assert settings.chroma_server_api_default_path == '/api/v2'
    assert settings.chroma_overwrite_singleton_tenant_database_access_from_auth is False
    assert settings.chroma_client_auth_provider is None and settings.chroma_server_headers is None
    assert settings.chroma_api_impl == 'chromadb.api.fastapi.FastAPI'


# =============================================================================
# The type
# =============================================================================


def test_the_engines_chroma_type_takes_an_optional_token_two_ways_and_a_ca():
    ctype = _chroma_type()

    assert ctype.origin_field == 'url'
    assert [(p.kind, p.name, p.value.text, p.optional) for p in ctype.auth] == [
        ('header', 'x-chroma-token', '$apikey', True),
        ('header', 'authorization', 'Bearer $bearerToken', True),
    ]
    assert (ctype.tls.ca, ctype.tls.verify) == ('caCertificate', '')
    assert ctype.rules.scoped


#: Every call store_chroma's client makes, under the node's tenant and database.
NODE_CALLS = [
    ('GET', '/api/v2/auth/identity', ''),
    ('GET', '/api/v2/version', ''),
    ('GET', '/api/v2/pre-flight-checks', ''),
    ('GET', f'/api/v2/tenants/{TENANT}', ''),
    ('GET', BASE, ''),
    ('GET', f'{BASE}/collections', ''),
    ('POST', f'{BASE}/collections', ''),
    ('GET', f'{BASE}/collections/docs', ''),
    ('GET', f'{BASE}/collections/0f8fad5b-d9cb-469f-a165-70867728950e/count', 'read_level=index_and_wal'),
    ('POST', f'{BASE}/collections/0f8fad5b-d9cb-469f-a165-70867728950e/get', ''),
    ('POST', f'{BASE}/collections/0f8fad5b-d9cb-469f-a165-70867728950e/query', ''),
    ('POST', f'{BASE}/collections/0f8fad5b-d9cb-469f-a165-70867728950e/upsert', ''),
    ('POST', f'{BASE}/collections/0f8fad5b-d9cb-469f-a165-70867728950e/update', ''),
    ('POST', f'{BASE}/collections/0f8fad5b-d9cb-469f-a165-70867728950e/delete', ''),
]


@pytest.mark.parametrize('method, path, query', NODE_CALLS)
def test_the_type_lets_through_every_call_the_node_makes(method, path, query):
    assert _permits(_chroma_type(), method, path, query)


@pytest.mark.parametrize('method, path, query', [call for call in NODE_CALLS if TENANT in call[1]])
def test_the_type_refuses_every_call_under_a_tenant_or_database_the_connection_does_not_list(method, path, query):
    ctype = _chroma_type()

    assert not _permits(ctype, method, path.replace(TENANT, 'other_tenant'), query)
    if DATABASE in path:
        assert not _permits(ctype, method, path.replace(DATABASE, 'payroll'), query)


@pytest.mark.parametrize(
    'method, path',
    [
        # Tenants and databases created, listed or deleted
        ('POST', '/api/v2/tenants'),
        ('POST', f'/api/v2/tenants/{TENANT}/databases'),
        ('GET', f'/api/v2/tenants/{TENANT}/databases'),
        ('DELETE', BASE),
        # A collection deleted, renamed, forked or given a function
        ('DELETE', f'{BASE}/collections/docs'),
        ('PUT', f'{BASE}/collections/0f8fad5b-d9cb-469f-a165-70867728950e'),
        ('POST', f'{BASE}/collections/0f8fad5b-d9cb-469f-a165-70867728950e/fork'),
        ('POST', f'{BASE}/collections/0f8fad5b-d9cb-469f-a165-70867728950e/functions/attach'),
        ('POST', f'{BASE}/collections/0f8fad5b-d9cb-469f-a165-70867728950e/add'),
        # The server reset, and the v1 API
        ('POST', '/api/v2/reset'),
        ('GET', '/api/v1/heartbeat'),
    ],
)
def test_the_type_refuses_the_calls_the_node_never_makes(method, path):
    assert not _permits(_chroma_type(), method, path)


def test_the_type_refuses_a_query_parameter_the_node_never_sends():
    ctype = _chroma_type()

    assert not _permits(ctype, 'GET', f'{BASE}/collections', 'tenant=other')
    assert not _permits(ctype, 'GET', f'{BASE}/collections/x/count', 'read_level=index_only&extra=1')
