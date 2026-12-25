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
the cookie and TLS tests run the real ``requests`` against a server on 127.0.0.1, nothing further.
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

    # Start the caller on its n8n connection (its webhooks take no auth): one session, nothing read from the environment
    from rocketlib.testing.credentials import StandInServer

    served = StandInServer({'n8n': {'url': 'https://n8n.test:5678', 'apikey': 'k', 'credentialMode': 'none'}})
    monkeypatch.setattr(gmod.IGlobal, 'server', served, raising=False)
    glb = gmod.IGlobal()
    glb.glb = SimpleNamespace(logicalType='rocketride.tool_n8n', connConfig={})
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
            verify_tls=glb.verify_tls,  # the connection's, held on the control, never the call's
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


@pytest.mark.full
def test_trigger_webhook_enforces_total_wall_clock_timeout_on_dripping_body():
    """Total wall-clock timeout bounds dripping Content-Length, multi-byte chunked, and gzip bodies (R15-C05-07-b1)."""
    import gzip
    import time

    n8n_client = _real_n8n_client()
    gz_payload = gzip.compress(b'{"gzip": true}')

    def _drip(handler, data: bytes, gap: float = 0.2) -> None:
        for byte in data:
            try:
                handler.wfile.write(bytes([byte]))
                handler.wfile.flush()
            except OSError:
                return
            time.sleep(gap)

    class _DripHandler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'

        def log_message(self, *args):
            pass

        def do_GET(self):
            body = b'{"data": []}'
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            _drip(self, body)

        def do_POST(self):
            self.rfile.read(int(self.headers.get('Content-Length') or 0))
            if self.path.endswith(('/drip-len', '/activate')):
                body = b'"' + b'x' * 8 + b'"'
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                _drip(self, body)
            elif self.path.endswith('/drip-chunk-multi'):
                chunk = b'"' + b'x' * 14 + b'"'
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Transfer-Encoding', 'chunked')
                self.end_headers()
                try:
                    self.wfile.write(f'{len(chunk):x}\r\n'.encode())
                    self.wfile.flush()
                except OSError:
                    return
                _drip(self, chunk)
                try:
                    self.wfile.write(b'\r\n0\r\n\r\n')
                    self.wfile.flush()
                except OSError:
                    return
            elif self.path.endswith('/drip-gzip'):
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Encoding', 'gzip')
                self.send_header('Content-Length', str(len(gz_payload)))
                self.end_headers()
                _drip(self, gz_payload)
            elif self.path.endswith('/drip-chunk-ext'):
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Transfer-Encoding', 'chunked')
                self.end_headers()
                try:
                    self.wfile.write(b'c;ext=')
                    self.wfile.flush()
                except OSError:
                    return
                _drip(self, b'a' * 20)
                try:
                    self.wfile.write(b'\r\n{"ok": true}\r\n0\r\n\r\n')
                    self.wfile.flush()
                except OSError:
                    return
            elif self.path.endswith('/drip-chunk-trailer'):
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Transfer-Encoding', 'chunked')
                self.end_headers()
                try:
                    self.wfile.write(b'c\r\n{"ok": true}\r\n0\r\n')
                    self.wfile.flush()
                except OSError:
                    return
                for _ in range(20):
                    time.sleep(0.08)
                    try:
                        self.wfile.write(b'X-Drip: a\r\n')
                        self.wfile.flush()
                    except OSError:
                        return
                try:
                    self.wfile.write(b'\r\n')
                    self.wfile.flush()
                except OSError:
                    return
            elif self.path.endswith('/drip-close'):
                body = b'"' + b'x' * 8 + b'"'
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Connection', 'close')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.close_connection = True
                time.sleep(0.35)
                try:
                    self.wfile.write(body[:1])
                    self.wfile.flush()
                except OSError:
                    return
                time.sleep(1.0)
            elif self.path.endswith('/fast-gzip'):
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Encoding', 'gzip')
                self.send_header('Content-Length', str(len(gz_payload)))
                self.end_headers()
                self.wfile.write(gz_payload)
            elif self.path.endswith('/fast-chunked-gzip'):
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Encoding', 'gzip')
                self.send_header('Transfer-Encoding', 'chunked')
                self.end_headers()
                mid = len(gz_payload) // 2
                for part in (gz_payload[:mid], gz_payload[mid:]):
                    self.wfile.write(f'{len(part):x}\r\n'.encode() + part + b'\r\n')
                self.wfile.write(b'0\r\n\r\n')
                self.wfile.flush()
            else:
                out = b'{"ok": true}'
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(out)))
                self.end_headers()
                self.wfile.write(out)

    server = _Server(('127.0.0.1', 0), _DripHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f'http://127.0.0.1:{server.server_address[1]}'
    http = n8n_client.open_http_session()
    try:
        for path in ('drip-len', 'drip-chunk-multi', 'drip-gzip', 'drip-chunk-ext', 'drip-chunk-trailer'):
            t0 = time.monotonic()
            with pytest.raises(ValueError, match='ReadTimeout'):
                n8n_client.trigger_webhook(http, base, path, {'data': 'hi'}, timeout=0.6)
            elapsed = time.monotonic() - t0
            assert elapsed < 1.4, f'{path} took {elapsed:.2f}s for timeout=0.6s'

        # Connection: close detaches raw._connection.sock; fallback to _fp socket still enforces the cap
        t0 = time.monotonic()
        with pytest.raises(ValueError, match='ReadTimeout'):
            n8n_client.trigger_webhook(http, base, 'drip-close', {'data': 'hi'}, timeout=0.6)
        elapsed = time.monotonic() - t0
        assert elapsed < 0.85, f'drip-close took {elapsed:.2f}s for timeout=0.6s'

        # Siblings call() and preflight() enforce the same wall-clock cap
        t0 = time.monotonic()
        with pytest.raises(ValueError, match='ReadTimeout'):
            n8n_client.call(http, base, 'k', 'POST', '/workflows/1/activate', timeout=0.6)
        assert time.monotonic() - t0 < 1.4

        t0 = time.monotonic()
        with pytest.raises(ValueError, match='ReadTimeout'):
            n8n_client.preflight(http, base, timeout=0.6)
        assert time.monotonic() - t0 < 1.4

        # Fast compressed, chunked+compressed, and plain responses decode cleanly on the reused session
        assert n8n_client.trigger_webhook(http, base, 'fast-gzip', {'data': 'hi'}, timeout=2.0) == {'gzip': True}
        assert n8n_client.trigger_webhook(http, base, 'fast-chunked-gzip', {'data': 'hi'}, timeout=2.0) == {
            'gzip': True
        }
        assert n8n_client.trigger_webhook(http, base, 'fast', {'data': 'hi'}, timeout=2.0) == {'ok': True}
    finally:
        http.close()
        server.shutdown()
        server.server_close()
