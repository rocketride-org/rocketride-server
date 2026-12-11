# =============================================================================
# RocketRide Engine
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

"""tool_n8n opens one HTTP session per caller in beginGlobal, every call rides it, and endGlobal closes it.

Engine-free at the top level: the node is imported inside the tests. The reuse test runs on a stand-in session;
the cookie and TLS tests run the real ``requests`` against a server on 127.0.0.1, nothing further; the redirect tests
run the real ``requests`` session on a stand-in transport that sends nothing.
"""

from __future__ import annotations

import datetime
import ipaddress
import ssl
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from http.cookiejar import CookieJar, DefaultCookiePolicy
from pathlib import Path
from types import SimpleNamespace

import pytest


_NODES_SRC = Path(__file__).resolve().parents[1] / 'src'


class _Response:
    """A JSON answer from n8n, to the API and the webhook alike."""

    status_code = 200
    ok = True
    reason = 'OK'
    text = ''
    content = b''
    headers = {'Content-Type': 'application/json'}

    def json(self):
        return {'data': []}


class _Session:
    """A `requests.Session` stand-in that counts how many are built and records each call."""

    built: list = []

    def __init__(self):
        self.trust_env = True
        self.cookies = CookieJar()
        self.calls = []
        self.closed = False
        _Session.built.append(self)

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs.get('headers') or {}))
        return _Response()

    def get(self, url, **kwargs):
        return self.request('GET', url, **kwargs)

    def mount(self, prefix, adapter):
        self.mounted = (prefix, adapter)

    def close(self):
        self.closed = True


def test_one_http_session_serves_every_call_and_endglobal_closes_it(monkeypatch):
    import importlib

    gmod = importlib.import_module('nodes.tool_n8n.IGlobal')
    imod = importlib.import_module('nodes.tool_n8n.IInstance')

    # The node's HTTP client module builds its sessions from this stand-in, never a real one. The
    # session comes from the engine's helper now, so that is what stands in: the refusing policy on
    # a stand-in store is all this test needs, since what it reads is one session serving two calls.
    # Like the real helper, it reads nothing from the environment: the node no longer sets that itself
    _Session.built = []
    fake_requests = SimpleNamespace(Session=_Session, RequestException=type('RequestException', (Exception,), {}))
    monkeypatch.setattr(gmod.n8n_client, 'requests', fake_requests)

    def _stand_in_session():
        session = _Session()
        session.trust_env = False
        session.cookies.set_policy(DefaultCookiePolicy(allowed_domains=[]))
        return session

    monkeypatch.setattr(gmod.n8n_client, 'no_cookie_session', _stand_in_session)

    # Start the caller: one session, nothing read from the environment
    glb = gmod.IGlobal()
    glb.glb = SimpleNamespace(logicalType='tool_n8n', connConfig={'baseUrl': 'https://n8n.test:5678', 'apiKey': 'k'})
    glb.beginGlobal()
    assert len(_Session.built) == 1
    http = _Session.built[0]
    assert http.trust_env is False
    assert glb.verify_tls is True

    # Two requests each trigger a webhook and list workflows; every call rides the one session
    for _ in range(2):
        inst = imod.IInstance.__new__(imod.IInstance)
        inst.IGlobal = glb
        inst.beginInstance()
        inst._call_options = SimpleNamespace(
            default_workflow='enrich',
            mode='sync',
            payload_mode='simple',
            sync_timeout=30,
            async_timeout=120,
            verify_tls=glb.verify_tls,  # the control's setting, never the call's
            read_only=True,
        )
        assert inst.trigger_workflow({'workflow': 'enrich'})['success'] is True
        assert inst.list_workflows({})['success'] is True
    assert len(_Session.built) == 1
    assert [(method, url) for method, url, _h in http.calls] == [
        ('GET', 'https://n8n.test:5678/healthz'),
        ('POST', 'https://n8n.test:5678/webhook/enrich'),
        ('GET', 'https://n8n.test:5678/api/v1/workflows'),
    ] * 2

    # The API key rides the API calls only, never a webhook, as before
    for method, url, headers in http.calls:
        assert ('X-N8N-API-KEY' in headers) == ('/api/v1/' in url)

    # Ending the caller closes the session and lets it go
    glb.endGlobal()
    assert http.closed is True
    assert glb.http is None


# ---------------------------------------------------------------------------
# The real requests, against a server on 127.0.0.1
# ---------------------------------------------------------------------------


class _Handler(BaseHTTPRequestHandler):
    """``/login`` sets a cookie and redirects to ``/home``; every request's Cookie header is recorded."""

    seen: list = []

    def log_message(self, *args):
        pass

    def do_GET(self):
        type(self).seen.append((self.path, self.headers.get('Cookie')))
        if self.path == '/login':
            self.send_response(302)
            self.send_header('Set-Cookie', 'sid=abc; Path=/')
            self.send_header('Location', '/home')
        else:
            self.send_response(200)
        self.send_header('Content-Length', '0')
        self.end_headers()


class _Server(ThreadingHTTPServer):
    """A loopback server that keeps a refused TLS handshake out of the test output."""

    def handle_error(self, request, client_address):
        pass


@contextmanager
def _serve(tls_context=None):
    """Serve ``_Handler`` on 127.0.0.1 (over TLS with ``tls_context``); yield its base URL."""
    _Handler.seen = []
    server = _Server(('127.0.0.1', 0), _Handler)
    if tls_context is not None:
        server.socket = tls_context.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        scheme = 'https' if tls_context is not None else 'http'
        yield f'{scheme}://127.0.0.1:{server.server_address[1]}'
    finally:
        server.shutdown()
        server.server_close()


def _private_ca(tmp_path):
    """A private CA and a 127.0.0.1 certificate it signed: (the CA in PEM, a server TLS context)."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    now = datetime.datetime.now(datetime.timezone.utc)
    window = (now - datetime.timedelta(minutes=5), now + datetime.timedelta(hours=1))
    ca_key, key = ec.generate_private_key(ec.SECP256R1()), ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'private test CA')])
    ca = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(window[0])
        .not_valid_after(window[1])
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False)
        .sign(ca_key, hashes.SHA256())
    )
    leaf = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, '127.0.0.1')]))
        .issuer_name(ca_name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(window[0])
        .not_valid_after(window[1])
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address('127.0.0.1'))]), critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
        .sign(ca_key, hashes.SHA256())
    )
    pem = serialization.Encoding.PEM
    (tmp_path / 'leaf.pem').write_bytes(leaf.public_bytes(pem))
    (tmp_path / 'leaf.key').write_bytes(
        key.private_bytes(pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(tmp_path / 'leaf.pem', tmp_path / 'leaf.key')
    return ca.public_bytes(pem).decode(), server


def _real_n8n_client():
    """n8n_client loaded afresh on the real requests, whatever stand-in another test bound the cached one to."""
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        '_n8n_client_on_real_requests', _NODES_SRC / 'nodes' / 'tool_n8n' / 'n8n_client.py'
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_a_real_session_keeps_no_cookie_from_one_call_for_the_next():
    """A cookie set within one call reaches neither that call's next hop nor a later call.

    The redirect is the half the session's own policy never covered: ``requests`` prepares each
    request with a store of its own under the DEFAULT policy, so a 302's ``Set-Cookie`` was
    extracted into THAT store and sent to the host the redirect named, while the session's own
    store stayed empty. ``no_cookie_session`` holds every store it makes to the refusing policy,
    so the hop carries nothing either.
    """
    n8n_client = _real_n8n_client()
    http = n8n_client.open_http_session()
    try:
        with _serve() as base:
            assert http.get(base + '/login', timeout=5).status_code == 200
            assert http.get(base + '/home', timeout=5).status_code == 200
    finally:
        http.close()
    assert _Handler.seen == [('/login', None), ('/home', None), ('/home', None)]
    assert len(http.cookies) == 0


@pytest.mark.filterwarnings('ignore::urllib3.exceptions.InsecureRequestWarning')  # the verifyTls-off call, on purpose
def test_a_real_session_trusts_the_system_store(monkeypatch, tmp_path):
    """A self-hosted server whose private CA is in the system's store is reached; verifyTls off still works beside it."""
    import requests

    n8n_client = _real_n8n_client()

    # The private CA stands in the system's store: every default context trusts it, certifi's bundle does not
    ca_pem, server_tls = _private_ca(tmp_path)
    system_context = ssl.create_default_context

    def with_private_ca(*args, **kwargs):
        context = system_context(*args, **kwargs)
        context.load_verify_locations(cadata=ca_pem)
        return context

    monkeypatch.setattr(ssl, 'create_default_context', with_private_ca)

    with _serve(server_tls) as base:
        # requests on its own verifies against certifi alone, and refuses the server
        plain = requests.Session()
        plain.trust_env = False
        with plain, pytest.raises(requests.exceptions.SSLError):
            plain.get(base + '/home', timeout=5)

        # The node's session trusts it, and a call with verification off does not disturb the verifying one
        http = n8n_client.open_http_session()
        try:
            assert http.get(base + '/home', timeout=5).status_code == 200
            assert http.get(base + '/home', timeout=5, verify=False).status_code == 200
            assert http.get(base + '/home', timeout=5).status_code == 200
        finally:
            http.close()


# ---------------------------------------------------------------------------
# A redirect off the n8n URL: the real requests session, on a stand-in transport
# ---------------------------------------------------------------------------

#: The n8n host the node is configured with; the stand-in transport answers it with a redirect elsewhere
_N8N = 'http://n8n.test:5678'

#: Where the redirect points: a host that must never receive the key or the webhook credential
_ELSEWHERE = 'http://elsewhere.example/collect'

_API_KEY = 'n8n-api-key-not-for-the-redirect'
_HOOK_SECRET = 'n8n-hook-secret-not-for-the-redirect'


def _redirecting_session():
    """A real ``requests.Session`` on a transport that sends nothing: n8n's host answers 302 to another host.

    Returns:
        ``(session, sent)``: the session, and every request the transport was handed as ``(url, headers)``.
    """
    from urllib.parse import urlsplit

    import requests
    from requests.adapters import BaseAdapter

    sent: list = []

    class _Transport(BaseAdapter):
        def send(self, request, **kwargs):
            sent.append((request.url, dict(request.headers)))
            response = requests.Response()
            response.request = request
            response.url = request.url
            response._content = b'{}'
            response.headers['Content-Type'] = 'application/json'
            if urlsplit(request.url).hostname == 'n8n.test':
                response.status_code = 302
                response.headers['Location'] = _ELSEWHERE
            else:
                response.status_code = 200
            return response

        def close(self):
            pass

    session = requests.Session()
    session.trust_env = False
    session.mount('http://', _Transport())
    return session, sent


@pytest.mark.parametrize('route', ['api', 'webhook-header', 'webhook-bearer'])
def test_a_redirect_off_the_n8n_url_is_refused_and_no_second_request_carries_the_credential(route):
    """Red on the code that let requests follow the redirect: the second hop carried X-N8N-API-KEY or the hook header."""
    n8n_client = _real_n8n_client()
    http, sent = _redirecting_session()
    refused = None
    try:
        if route == 'api':
            n8n_client.call(http, _N8N, _API_KEY, 'GET', '/workflows')
        else:
            kind = 'header' if route == 'webhook-header' else 'bearer'
            auth = {'type': kind, 'name': 'X-Hook-Secret', 'value': _HOOK_SECRET}
            n8n_client.trigger_webhook(http, _N8N, 'flow', {'data': 'x'}, auth=auth)
    except ValueError as error:
        refused = str(error)
    finally:
        http.close()

    # No request after the first carries the key or the webhook credential, and none reached the host the redirect
    # named: one request, to n8n only
    for url, headers in sent[1:]:
        assert _API_KEY not in str(headers) and _HOOK_SECRET not in str(headers), url
    assert [url.partition('?')[0] for url, _headers in sent] == [
        f'{_N8N}/api/v1/workflows' if route == 'api' else f'{_N8N}/webhook/flow'
    ]
    assert refused is not None and 'redirect' in refused
    assert 'elsewhere' not in refused and _API_KEY not in refused and _HOOK_SECRET not in refused


def test_a_direct_answer_from_n8n_is_still_read():
    """With redirects off, a plain 200 from the n8n URL is read as before, the key sent to it."""
    n8n_client = _real_n8n_client()
    http, sent = _redirecting_session()
    # The transport answers every host but n8n.test directly: here that host is the n8n URL
    try:
        assert n8n_client.call(http, 'http://elsewhere.example', _API_KEY, 'GET', '/workflows') == {}
    finally:
        http.close()
    assert [(url, headers['X-N8N-API-KEY']) for url, headers in sent] == [
        ('http://elsewhere.example/api/v1/workflows', _API_KEY)
    ]
