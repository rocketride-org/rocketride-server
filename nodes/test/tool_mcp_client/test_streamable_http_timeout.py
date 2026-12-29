# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The streamable HTTP MCP client enforces ``timeout_s`` as a total response deadline, including headers, redirects, and slow-drip bodies."""

from __future__ import annotations

import json
import os
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest

_NODE_SRC = os.path.join(os.path.dirname(__file__), '..', '..', 'src', 'nodes', 'tool_mcp_client')
sys.path.insert(0, _NODE_SRC)

from mcp_streamable_http_client import McpHttpStatusError, McpStreamableHttpClient  # noqa: E402

#: How long a test waits for something that must happen, and the timeout of a request that must not time out:
#: a catcher for a hang, never a measure of speed
_HANG_GUARD_S = 60.0


def _start_server(mode_ref: dict, closed: threading.Event, stop: threading.Event) -> tuple[ThreadingHTTPServer, str]:
    """Start a local HTTP/1.1 MCP server controlled by ``mode_ref['mode']``."""

    class Handler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'

        def log_message(self, *args):
            pass

        def _drip(self, data: bytes, *, interval: float) -> None:
            try:
                for i in range(len(data)):
                    self.wfile.write(data[i : i + 1])
                    self.wfile.flush()
                    if stop.wait(interval):
                        return
            except OSError:
                closed.set()

        def do_POST(self):
            req = json.loads(self.rfile.read(int(self.headers.get('Content-Length') or 0)) or b'{}')
            mid = req.get('id')
            mode = mode_ref['mode']

            if mode == 'json_drip':
                body = json.dumps({'jsonrpc': '2.0', 'id': mid, 'result': {'tools': [], 'pad': 'x' * 200}}).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self._drip(body, interval=0.08)
            elif mode == 'sse_drip_no_newline':
                body = b'data: ' + b'x' * 200
                self.send_response(200)
                self.send_header('Content-Type', 'text/event-stream')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self._drip(body, interval=0.08)
            elif mode == 'late_headers_then_stall':
                body = json.dumps({'jsonrpc': '2.0', 'id': mid, 'result': {'tools': []}}).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                # Told before the headers leave, so every read the client starts after them knows of it
                mode_ref['headers_sent'].set()
                self.end_headers()
                # The body never comes: only the client's deadline ends this request
                stop.wait()
            elif mode == 'header_drip':
                raw_headers = (
                    b'HTTP/1.1 200 OK\r\n'
                    b'Content-Type: application/json\r\n'
                    + b''.join(f'X-Pad-{i}: {"a" * 16}\r\n'.encode() for i in range(20))
                    + b'Content-Length: 2\r\n\r\n{}'
                )
                self._drip(raw_headers, interval=0.05)
            elif mode == 'redirect_body_drip':
                body = b'r' * 200
                self.send_response(307)
                self.send_header('Location', '/mcp-final')
                self.send_header('Content-Type', 'text/plain')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self._drip(body, interval=0.08)
            elif mode == 'redirect_chain_slow':
                stop.wait(0.2)
                if self.path == '/mcp':
                    body = b'redirecting'
                    self.send_response(307)
                    self.send_header('Location', '/mcp-hop2')
                    self.send_header('Content-Length', str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    self.wfile.flush()
                else:
                    stop.wait(0.3)
                    body = json.dumps({'jsonrpc': '2.0', 'id': mid, 'result': {'tools': []}}).encode()
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json')
                    self.send_header('Content-Length', str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    self.wfile.flush()
            elif mode == 'error_drip':
                body = b'e' * 200
                self.send_response(500)
                self.send_header('Content-Type', 'text/plain')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self._drip(body, interval=0.08)
            elif mode == 'sse_ok':
                payload = json.dumps({'jsonrpc': '2.0', 'id': mid, 'result': {'tools': []}}).encode()
                body = b': keepalive\n\ndata: ' + payload + b'\n\n'
                self.send_response(200)
                self.send_header('Content-Type', 'text/event-stream')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                self.wfile.flush()
            else:
                body = json.dumps({'jsonrpc': '2.0', 'id': mid, 'result': {'tools': []}}).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                self.wfile.flush()

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f'http://127.0.0.1:{server.server_address[1]}/mcp'


@pytest.fixture()
def mcp_server():
    mode_ref = {'mode': 'ok'}
    closed = threading.Event()
    stop = threading.Event()
    server, url = _start_server(mode_ref, closed, stop)
    try:
        yield url, mode_ref, closed
    finally:
        stop.set()
        server.shutdown()
        server.server_close()


@pytest.fixture()
def read_waits(monkeypatch):
    """Every wait this thread gave a socket (``settimeout``), in order: what a clamped read was allowed, with no clock read."""
    waits: list[float] = []
    me = threading.get_ident()
    real = socket.socket.settimeout

    def recording(sock, value):
        if value is not None and threading.get_ident() == me:
            waits.append(value)
        real(sock, value)

    monkeypatch.setattr(socket.socket, 'settimeout', recording)
    return waits


def _cut_off_mid_drip(closed: threading.Event) -> bool:
    """Whether the server found its socket closed while it still had bytes of the drip to write.

    A drip is 200 bytes or more, one each 0.05 to 0.08 seconds, and each byte arrives well inside the
    request's timeout: only a deadline over the whole response ends the request before the drip does.
    That the drip was cut is the proof, with no clock read; the wait is a hang guard.
    """
    return closed.wait(_HANG_GUARD_S)


def _recovers(http: httpx.Client, url: str, mode_ref: dict) -> None:
    """The pool serves a clean request after it dropped the timed-out connection (under a timeout that is a hang guard)."""
    mode_ref['mode'] = 'ok'
    assert McpStreamableHttpClient(endpoint=url, http_client=http, timeout_s=_HANG_GUARD_S).list_tools() == []


@pytest.mark.parametrize('mode', ['json_drip', 'sse_drip_no_newline'])
def test_slow_drip_times_out_closes_socket_and_pool_recovers(mcp_server, mode):
    url, mode_ref, closed = mcp_server
    mode_ref['mode'] = mode
    with httpx.Client() as http:
        client = McpStreamableHttpClient(endpoint=url, http_client=http, timeout_s=0.35)
        with pytest.raises(TimeoutError, match='timed out'):
            client.list_tools()
        assert _cut_off_mid_drip(closed), 'the server wrote its whole drip: no deadline cut the request'
        _recovers(http, url, mode_ref)


def test_late_headers_share_total_deadline(mcp_server, monkeypatch, read_waits):
    """The body's reads are given what the headers left of the deadline, not the timeout afresh.

    The client's clock is the test's: once the server has sent its headers, all of the timeout but a
    tenth of a second is spent. The body never comes, so a read was then allowed that tenth at most; a
    body read given the timeout afresh would be allowed all of it.
    """
    from types import SimpleNamespace

    import mcp_streamable_http_client as mod

    url, mode_ref, _ = mcp_server
    mode_ref['mode'] = 'late_headers_then_stall'
    headers_sent = mode_ref['headers_sent'] = threading.Event()
    left = 0.1
    real = time.monotonic

    def clock() -> float:
        return real() + (_HANG_GUARD_S - left if headers_sent.is_set() else 0.0)

    monkeypatch.setattr(mod, 'time', SimpleNamespace(monotonic=clock))
    with httpx.Client() as http:
        client = McpStreamableHttpClient(endpoint=url, http_client=http, timeout_s=_HANG_GUARD_S)
        with pytest.raises(TimeoutError, match='timed out'):
            client.list_tools()
    assert headers_sent.is_set()
    assert min(read_waits) < 1.0, f'no read was held to what was left of the deadline: {read_waits}'


def test_slow_drip_error_body_does_not_hang(mcp_server):
    url, mode_ref, closed = mcp_server
    mode_ref['mode'] = 'error_drip'
    with httpx.Client() as http:
        client = McpStreamableHttpClient(endpoint=url, http_client=http, timeout_s=0.35)
        with pytest.raises(McpHttpStatusError) as exc_info:
            client.list_tools()
        assert exc_info.value.status == 500
        assert _cut_off_mid_drip(closed), 'the client read the whole dripped error body'


def test_normal_sse_and_json_succeed_and_restore_stream_read(mcp_server):
    url, mode_ref, _ = mcp_server
    with httpx.Client() as http:
        client = McpStreamableHttpClient(endpoint=url, http_client=http, timeout_s=2.0)
        assert client.list_tools() == []
        mode_ref['mode'] = 'sse_ok'
        assert client.list_tools() == []
        for conn in http._transport._pool.connections:
            assert 'read' not in conn._network_stream.__dict__


@pytest.mark.parametrize('timeout_s', [0.0, -1.0])
def test_non_positive_timeout_raises_immediately(timeout_s):
    with httpx.Client() as http:
        client = McpStreamableHttpClient(endpoint='http://127.0.0.1:1/mcp', http_client=http, timeout_s=timeout_s)
        with pytest.raises(TimeoutError, match='timed out'):
            client.list_tools()


def test_stream_read_restored_before_pool_release(mcp_server, monkeypatch):
    from httpcore._sync.http11 import HTTP11Connection
    import mcp_streamable_http_client as mod

    url, _, _ = mcp_server
    released = []
    parsed = []
    orig_response_closed = HTTP11Connection._response_closed
    orig_parse = mod._parse_jsonrpc_response_body

    def sentinel(max_bytes, timeout=None):
        return b''

    def spy_response_closed(conn_self):
        assert 'read' not in conn_self._network_stream.__dict__
        orig_response_closed(conn_self)
        released.append(conn_self._network_stream)
        # Simulate another pooled request immediately reusing the socket and patching read.
        conn_self._network_stream.read = sentinel

    def spy_parse(*, body, req_id):
        assert released and released[-1].read is sentinel
        parsed.append(req_id)
        return orig_parse(body=body, req_id=req_id)

    monkeypatch.setattr(HTTP11Connection, '_response_closed', spy_response_closed)
    monkeypatch.setattr(mod, '_parse_jsonrpc_response_body', spy_parse)

    with httpx.Client() as http:
        client = McpStreamableHttpClient(endpoint=url, http_client=http, timeout_s=2.0)
        assert client.list_tools() == []
    assert len(released) == 1
    assert len(parsed) == 1
    assert released[0].read is sentinel


@pytest.mark.parametrize('mode', ['header_drip', 'redirect_body_drip', 'redirect_chain_slow'])
def test_total_deadline_covers_slow_headers_and_redirects(mcp_server, mode):
    """Slow-drip headers, slow-drip redirect bodies, and slow redirect hops all obey ``timeout_s``."""
    url, mode_ref, closed = mcp_server
    mode_ref['mode'] = mode
    with httpx.Client(follow_redirects=True) as http:
        client = McpStreamableHttpClient(endpoint=url, http_client=http, timeout_s=0.35)
        # A chain of two hops, 0.2 and 0.3 seconds: each is inside the timeout, so only a deadline over
        # both ends the request. The drips are proved cut below
        with pytest.raises(TimeoutError, match='timed out'):
            client.list_tools()
        if mode != 'redirect_chain_slow':
            assert _cut_off_mid_drip(closed), 'the server wrote its whole drip: no deadline cut the request'
        _recovers(http, url, mode_ref)


def test_missing_httpcore_internals_logs_warning_and_request_still_completes(mcp_server, monkeypatch):
    """When httpcore._backends.sync cannot be imported, a warning is logged once and requests still succeed."""
    import builtins

    import mcp_streamable_http_client as mod

    url, _, _ = mcp_server
    warned: list[str] = []
    real_import = builtins.__import__

    def fail_httpcore_sync(name, globals=None, locals=None, fromlist=(), level=0):
        if name == 'httpcore._backends.sync':
            raise ImportError('simulated httpcore private module move')
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(mod, '_HTTPCORE_DEADLINE_HOOKED', False)
    monkeypatch.setattr(mod, '_HTTPCORE_SYNC_STREAM_TYPE', None)
    monkeypatch.setattr(mod, 'warning', warned.append)
    monkeypatch.setattr(builtins, '__import__', fail_httpcore_sync)

    with httpx.Client() as http:
        client = McpStreamableHttpClient(endpoint=url, http_client=http, timeout_s=2.0)
        assert client.list_tools() == []
        assert client.list_tools() == []

    assert warned == ['MCP streamable HTTP: httpcore internals not found; the total deadline covers the body only']
    assert mod._HTTPCORE_DEADLINE_HOOKED is True


@pytest.fixture()
def hooked_sync_stream():
    """Install the process-wide httpcore deadline hooks and hand back a connected ``SyncStream`` and its peer socket."""
    import socket

    import mcp_streamable_http_client as mod
    from httpcore._backends.sync import SyncStream

    mod._install_httpcore_deadline_hooks()
    assert mod._HTTPCORE_SYNC_STREAM_TYPE is SyncStream
    ours, peer = socket.socketpair()
    try:
        yield mod, SyncStream(ours), peer
    finally:
        ours.close()
        peer.close()


def test_hooked_read_takes_timeout_by_position(hooked_sync_stream, read_waits):
    """The HTTP/2 reads in httpcore call ``read(n, timeout)``: no TypeError, and the thread deadline still cuts it."""
    import httpcore

    mod, stream, peer = hooked_sync_stream
    peer.sendall(b'hello')
    assert stream.read(5, _HANG_GUARD_S) == b'hello'

    del read_waits[:]
    with mod._enforce_total_deadline(time.monotonic() + 0.3, req_id='pos-read'):
        with pytest.raises(httpcore.ReadTimeout):
            stream.read(5, _HANG_GUARD_S)
    # The socket was allowed what the deadline left (0.3 seconds, give or take a rounding), not the minute passed by position
    assert read_waits and max(read_waits) < 1.0, read_waits


def test_hooked_start_tls_takes_timeout_by_position(hooked_sync_stream, read_waits):
    """The proxy tunnel in httpcore calls ``start_tls(ctx, host, timeout)``: no TypeError, and the thread deadline still cuts it."""
    import ssl

    import httpcore

    mod, stream, _peer = hooked_sync_stream
    ctx = ssl.create_default_context()
    with mod._enforce_total_deadline(time.monotonic() + 0.3, req_id='pos-tls'):
        # The peer never answers the ClientHello, so only the deadline can end the handshake.
        with pytest.raises(httpcore.ConnectTimeout):
            stream.start_tls(ctx, 'example.invalid', _HANG_GUARD_S)
    # The handshake was allowed what the deadline left (0.3 seconds, give or take a rounding), not the minute passed by position
    assert read_waits and max(read_waits) < 1.0, read_waits


def test_hooked_connect_tcp_takes_timeout_by_position(mcp_server):
    """``connect_tcp(host, port, timeout)`` by position connects, and a spent deadline refuses it."""
    import httpcore
    from httpcore._backends.sync import SyncBackend

    import mcp_streamable_http_client as mod

    mod._install_httpcore_deadline_hooks()
    url, _, _ = mcp_server
    port = int(url.rsplit(':', 1)[1].split('/', 1)[0])
    SyncBackend().connect_tcp('127.0.0.1', port, 2.0).close()
    with mod._enforce_total_deadline(time.monotonic() - 1.0, req_id='pos-tcp'):
        with pytest.raises(httpcore.ConnectTimeout):
            SyncBackend().connect_tcp('127.0.0.1', port, 2.0)


def test_https_through_proxy_tunnel_after_hooks_reaches_tls():
    """Once the hooks are in, a sync HTTPS request through an HTTP proxy still reaches the TLS handshake."""
    import socket

    import mcp_streamable_http_client as mod

    mod._install_httpcore_deadline_hooks()
    listener = socket.create_server(('127.0.0.1', 0))
    port = listener.getsockname()[1]

    def proxy() -> None:
        # Answer CONNECT with 200, then hang up so the TLS handshake fails at once.
        conn, _ = listener.accept()
        with conn:
            data = b''
            while b'\r\n\r\n' not in data:
                chunk = conn.recv(4096)
                if not chunk:
                    return
                data += chunk
            conn.sendall(b'HTTP/1.1 200 Connection established\r\n\r\n')

    worker = threading.Thread(target=proxy, daemon=True)
    worker.start()
    try:
        with httpx.Client(proxy=f'http://127.0.0.1:{port}', timeout=5.0) as http:
            with pytest.raises(httpx.TransportError):
                http.get('https://example.invalid/')
    finally:
        worker.join(5.0)
        listener.close()
