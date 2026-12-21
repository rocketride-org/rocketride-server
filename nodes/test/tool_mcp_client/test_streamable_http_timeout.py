# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The streamable HTTP MCP client enforces ``timeout_s`` as a total response deadline, including headers, redirects, and slow-drip bodies."""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest

_NODE_SRC = os.path.join(os.path.dirname(__file__), '..', '..', 'src', 'nodes', 'tool_mcp_client')
sys.path.insert(0, _NODE_SRC)

from mcp_streamable_http_client import McpHttpStatusError, McpStreamableHttpClient  # noqa: E402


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
                stop.wait(0.45)
                body = json.dumps({'jsonrpc': '2.0', 'id': mid, 'result': {'tools': []}}).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                stop.wait(5.0)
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


@pytest.mark.parametrize('mode', ['json_drip', 'sse_drip_no_newline'])
def test_slow_drip_times_out_closes_socket_and_pool_recovers(mcp_server, mode):
    url, mode_ref, closed = mcp_server
    mode_ref['mode'] = mode
    with httpx.Client() as http:
        client = McpStreamableHttpClient(endpoint=url, http_client=http, timeout_s=0.35)
        started = time.monotonic()
        with pytest.raises(TimeoutError, match='timed out'):
            client.list_tools()
        elapsed = time.monotonic() - started
        assert elapsed < 1.5
        assert closed.wait(1.0)

        # The pooled client still serves a clean request after dropping the timed-out connection.
        mode_ref['mode'] = 'ok'
        assert client.list_tools() == []


def test_late_headers_share_total_deadline(mcp_server):
    url, mode_ref, _ = mcp_server
    mode_ref['mode'] = 'late_headers_then_stall'
    with httpx.Client() as http:
        client = McpStreamableHttpClient(endpoint=url, http_client=http, timeout_s=0.8)
        started = time.monotonic()
        with pytest.raises(TimeoutError, match='timed out'):
            client.list_tools()
        assert time.monotonic() - started < 1.05


def test_slow_drip_error_body_does_not_hang(mcp_server):
    url, mode_ref, _ = mcp_server
    mode_ref['mode'] = 'error_drip'
    with httpx.Client() as http:
        client = McpStreamableHttpClient(endpoint=url, http_client=http, timeout_s=0.35)
        started = time.monotonic()
        with pytest.raises(McpHttpStatusError) as exc_info:
            client.list_tools()
        assert exc_info.value.status == 500
        assert time.monotonic() - started < 1.5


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
        started = time.monotonic()
        with pytest.raises(TimeoutError, match='timed out'):
            client.list_tools()
        elapsed = time.monotonic() - started
        assert elapsed < 1.2
        if mode != 'redirect_chain_slow':
            assert closed.wait(1.0)

        # Pool recovers cleanly after aborting the timed-out connection.
        mode_ref['mode'] = 'ok'
        assert client.list_tools() == []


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
