# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Local TLS servers for transport tests: a throwaway self-signed cert for 127.0.0.1.

No engine imports, so node tests can load it by path as well
(``nodes/test/scraper_beautifulsoup/test_fetch.py``).
"""

from __future__ import annotations

import contextlib
import datetime
import ipaddress
import socket
import ssl
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Iterator, Tuple

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID


def make_cert(directory: Path, common_name: str = '127.0.0.1') -> Tuple[str, str]:
    """Write a self-signed cert and key for ``127.0.0.1`` into ``directory``; returns (cert, key) paths.

    ``common_name`` is its subject (and issuer): two certificates trusted side by side need names of their own, since
    a trust store finds an issuer by its name and two of one name are one issuer to it.
    """
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(hours=1))
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address('127.0.0.1'))]), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    cert_path = directory / 'cert.pem'
    key_path = directory / 'key.pem'
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    return str(cert_path), str(key_path)


@contextlib.contextmanager
def os_trust_store(machine_cert: str) -> Iterator[None]:
    """
    Switch this process to the OS trust store, as an engine's entry point does, with one more root in that store.

    The switch is truststore's own (``inject_into_ssl``), undone on exit (``extract_from_ssl``, and the context
    requests preloads, which the switch replaces and does not put back). The machine's store is the real one plus
    ``machine_cert`` (a certificate file), standing for a public CA every machine trusts: a test cannot add a root to
    the real store, and needs a server whose certificate the OS store alone vouches for. On Windows and macOS
    truststore asks the platform through ``truststore._api._verify_peercerts_impl`` after each handshake; that call
    is wrapped so a chain whose leaf is ``machine_cert`` is trusted, and every other chain goes to the platform as
    before. On Linux truststore's store is OpenSSL's default paths, which ``SSL_CERT_FILE`` names: it names
    ``machine_cert`` while the switch is on (the default directory is still read).

    Start the test servers BEFORE entering: built under the switch, a server's context asks every client for a
    certificate chain and refuses it (truststore checks peers on both ends).

    Args:
        machine_cert: The PEM file of the certificate the machine's store trusts beside its own roots.
    """
    import os
    import sys

    import requests.adapters
    import truststore
    import truststore._api as platform_check

    trusted = ssl.PEM_cert_to_DER_cert(Path(machine_cert).read_text(encoding='ascii'))
    original = ssl.SSLContext
    asked_platform = platform_check._verify_peercerts_impl
    preloaded = getattr(requests.adapters, '_preloaded_ssl_context', None)
    cert_file = os.environ.get('SSL_CERT_FILE')

    def machine_store(context, chain, server_hostname=None):
        """The platform's check, with ``machine_cert`` among its roots."""
        if chain and chain[0] == trusted:
            return
        asked_platform(context, chain, server_hostname=server_hostname)

    # Every change inside the try, so a switch that fails partway is undone too
    try:
        platform_check._verify_peercerts_impl = machine_store
        if sys.platform not in ('win32', 'darwin'):
            os.environ['SSL_CERT_FILE'] = machine_cert
        truststore.inject_into_ssl()
        assert ssl.SSLContext is truststore.SSLContext
        yield
    finally:
        truststore.extract_from_ssl()
        platform_check._verify_peercerts_impl = asked_platform
        if preloaded is not None:
            requests.adapters._preloaded_ssl_context = preloaded
        if cert_file is None:
            os.environ.pop('SSL_CERT_FILE', None)
        else:
            os.environ['SSL_CERT_FILE'] = cert_file
        assert ssl.SSLContext is original


class TrickleHandler(BaseHTTPRequestHandler):
    """``/slow-headers``: one header byte per 100 ms. ``/slow-body``: one body byte per 100 ms.

    Sets the server's ``trickling`` event once the response starts trickling.
    """

    def log_message(self, *args):
        pass

    def do_GET(self):
        try:
            if self.path == '/slow-headers':
                self.wfile.write(b'HTTP/1.1 200 OK\r\nX-Pad: ')
                self.wfile.flush()
                self.server.trickling.set()
                for _ in range(300):
                    self.wfile.write(b'a')
                    self.wfile.flush()
                    time.sleep(0.1)
            else:
                self.send_response(200)
                self.send_header('Content-Length', '300')
                self.end_headers()
                self.server.trickling.set()
                for _ in range(300):
                    self.wfile.write(b'x')
                    self.wfile.flush()
                    time.sleep(0.1)
        except OSError:
            pass  # the client gave up
        self.close_connection = True


class TrickleServer(ThreadingHTTPServer):
    """Serves :class:`TrickleHandler` on 127.0.0.1; ``trickling`` is set once a response starts trickling."""

    def __init__(self) -> None:
        super().__init__(('127.0.0.1', 0), TrickleHandler)
        self.trickling = threading.Event()


def serve_https(cert: str, key: str) -> Tuple[TrickleServer, int]:
    """Serve :class:`TrickleHandler` over TLS on 127.0.0.1; returns (server, port). Call ``shutdown()``."""
    httpd = TrickleServer()
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    httpd.socket = context.wrap_socket(httpd.socket, server_side=True)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, httpd.server_address[1]


class SlowHandshakeServer:
    """A TCP server that answers a TLS ClientHello with a record header, then one byte per 100 ms.

    The client's handshake blocks reading that record; ``stalled`` is set once
    the header is sent. :meth:`close` (or leaving the ``with`` block) stops the
    accept loop and every trickle, and joins their threads.
    """

    def __init__(self) -> None:
        self._listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._listener.bind(('127.0.0.1', 0))
        self._listener.listen()
        # Bounded, so the accept loop sees ``_stop`` without a wake-up
        # connection (closing a socket does not wake ``accept`` on Linux).
        self._listener.settimeout(0.1)
        self.port = self._listener.getsockname()[1]
        self.stalled = threading.Event()
        self._stop = threading.Event()
        self._acceptor = threading.Thread(target=self._serve, daemon=True)
        self._trickles = []
        self._acceptor.start()

    def _serve(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self._listener.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            trickle = threading.Thread(target=self._trickle, args=(conn,), daemon=True)
            self._trickles.append(trickle)
            trickle.start()

    def _hello(self, conn: socket.socket) -> bytes:
        """The ClientHello, or nothing once the server stops or the client leaves.

        The wait is bounded like the accept's: a client that connects and
        never speaks must not hold its worker, and neither a shutdown nor a
        close from another thread wakes a blocked ``recv`` on every platform.
        """
        conn.settimeout(0.1)
        while not self._stop.is_set():
            try:
                return conn.recv(4096)
            except socket.timeout:
                continue
        return b''

    def _trickle(self, conn: socket.socket) -> None:
        try:
            if not self._hello(conn):
                return
            conn.settimeout(None)
            conn.sendall(b'\x16\x03\x03\x40\x00')  # a 16 KB handshake record follows...
            self.stalled.set()
            for _ in range(300):
                conn.sendall(b'\x00')  # ...very slowly
                if self._stop.wait(0.1):
                    return
        except OSError:
            pass
        finally:
            conn.close()

    def close(self) -> None:
        """Stop accepting and trickling; join the threads (bounded) and close the listener."""
        self._stop.set()
        self._acceptor.join(5)
        for trickle in self._trickles:
            trickle.join(5)
        self._listener.close()

    def __enter__(self) -> 'SlowHandshakeServer':
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()


def serve_slow_handshake() -> SlowHandshakeServer:
    """Start a :class:`SlowHandshakeServer` on 127.0.0.1; close it when done (it is a context manager)."""
    return SlowHandshakeServer()


# ---- An https:// proxy, for the urllib tunnel's tests --------------------------------------------------------------


def _serve_target(cert: str, key: str, body: bytes) -> Tuple[ThreadingHTTPServer, int]:
    """A TLS server on 127.0.0.1 answering every GET with ``body``; returns (server, port). Call ``shutdown()``."""

    class Target(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            self.send_response(200)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    httpd = ThreadingHTTPServer(('127.0.0.1', 0), Target)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    httpd.socket = context.wrap_socket(httpd.socket, server_side=True)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, httpd.server_address[1]


def _pump(source, sink, record=None) -> None:
    """Copy ``source`` to ``sink`` until either ends; each chunk also into ``record`` when given."""
    try:
        while True:
            chunk = source.recv(65536)
            if not chunk:
                break
            if record is not None:
                record.extend(chunk)
            sink.sendall(chunk)
    except OSError:
        pass
    finally:
        for end in (source, sink):
            try:
                end.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


class TunnelProxy:
    """
    An https:// proxy on 127.0.0.1 that answers ``CONNECT`` and tunnels to the request's target, with a relay in front.

    The client is given the relay's port: the relay records every byte the client sends as it crosses the wire
    (``wire``), then hands it to the proxy, which speaks TLS with its own certificate (``cert``/``key``), records each
    request head it read inside that TLS (``heads``), answers a plain ``GET http://...`` itself (``proxied``),
    answers ``status`` to a ``CONNECT`` (200 by default) and pipes the tunnel to the target. ``wire`` shows what an
    onlooker saw; ``heads`` what the proxy was told.
    """

    def __init__(self, cert: str, key: str, status: int = 200) -> None:
        """Start the proxy and its relay; ``status`` is the answer to every CONNECT."""
        self.status = status
        self.heads: list = []
        self.wire = bytearray()
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        self._context = context
        self._proxy = socket.create_server(('127.0.0.1', 0))
        self._relay = socket.create_server(('127.0.0.1', 0))
        # Bounded, so each accept loop sees ``_stop`` without a wake-up connection (closing a socket does not wake
        # ``accept`` on Linux), as SlowHandshakeServer's does
        for listener in (self._proxy, self._relay):
            listener.settimeout(0.1)
        self._stop = threading.Event()
        self.port = self._relay.getsockname()[1]
        self._threads = [
            threading.Thread(target=self._accept, args=(self._proxy, self._serve), daemon=True),
            threading.Thread(target=self._accept, args=(self._relay, self._forward), daemon=True),
        ]
        for thread in self._threads:
            thread.start()

    def _accept(self, listener: socket.socket, serve) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = listener.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            # A connection taken from a listener with a timeout keeps none of its own: it blocks as a plain socket
            conn.setblocking(True)
            threading.Thread(target=serve, args=(conn,), daemon=True).start()

    def _forward(self, client: socket.socket) -> None:
        """The relay: the client's bytes, recorded, to the proxy; the proxy's back."""
        upstream = socket.create_connection(self._proxy.getsockname()[:2])
        back = threading.Thread(target=_pump, args=(upstream, client), daemon=True)
        back.start()
        _pump(client, upstream, self.wire)
        back.join(5)

    def _serve(self, raw: socket.socket) -> None:
        """The proxy: TLS, one request head, then the tunnel or the refusal."""
        try:
            conn = self._context.wrap_socket(raw, server_side=True)
        except (OSError, ssl.SSLError):
            raw.close()
            return
        head = b''
        try:
            while b'\r\n\r\n' not in head:
                chunk = conn.recv(4096)
                if not chunk:
                    return
                head += chunk
            text = head.split(b'\r\n\r\n', 1)[0].decode('latin-1')
            self.heads.append(text)
            method, target = text.split(' ', 2)[:2]
            if method == 'GET' and target.startswith('http://'):
                # A plain http:// request sent to the proxy as it is (absolute form): answered here, not forwarded
                conn.sendall(b'HTTP/1.1 200 OK\r\nContent-Length: 7\r\nConnection: close\r\n\r\nproxied')
                return
            if method != 'CONNECT':
                conn.sendall(b'HTTP/1.1 405 Method Not Allowed\r\nContent-Length: 0\r\n\r\n')
                return
            if self.status != 200:
                reason = {407: 'Proxy Authentication Required', 403: 'Forbidden'}.get(self.status, 'Refused')
                conn.sendall(f'HTTP/1.1 {self.status} {reason}\r\nContent-Length: 0\r\n\r\n'.encode())
                return
            host, port = target.rsplit(':', 1)
            upstream = socket.create_connection((host, int(port)))
            conn.sendall(b'HTTP/1.1 200 Connection established\r\n\r\n')
            back = threading.Thread(target=_pump, args=(upstream, conn), daemon=True)
            back.start()
            _pump(conn, upstream)
            back.join(5)
        except OSError:
            pass
        finally:
            conn.close()

    def close(self) -> None:
        """Stop both accept loops, join them (bounded), and close both listeners."""
        self._stop.set()
        for thread in self._threads:
            thread.join(5)
        for listener in (self._relay, self._proxy):
            listener.close()

    def __enter__(self) -> 'TunnelProxy':
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()


def serve_tunnel(directory: Path, body: bytes = b'target-ok', status: int = 200):
    """
    A TLS target and an https:// :class:`TunnelProxy` in front of it, each with its own self-signed certificate.

    Returns:
        ``(proxy, target_port, proxy_pem, target_pem, stop)``: the proxy (its relay's ``port`` is what a client
        dials), the target's port, each certificate's PEM text (what an operator CA file would hold), and a function
        that stops both.
    """
    proxy_dir, target_dir = directory / 'proxy', directory / 'target'
    proxy_dir.mkdir(parents=True, exist_ok=True)
    target_dir.mkdir(parents=True, exist_ok=True)
    proxy_cert, proxy_key = make_cert(proxy_dir, 'Tunnel test proxy')
    target_cert, target_key = make_cert(target_dir, 'Tunnel test target')
    target, target_port = _serve_target(target_cert, target_key, body)
    proxy = TunnelProxy(proxy_cert, proxy_key, status)

    def stop() -> None:
        proxy.close()
        target.shutdown()
        target.server_close()

    return (
        proxy,
        target_port,
        Path(proxy_cert).read_text(encoding='ascii'),
        Path(target_cert).read_text(encoding='ascii'),
        stop,
    )
