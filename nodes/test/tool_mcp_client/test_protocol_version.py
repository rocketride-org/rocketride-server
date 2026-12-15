# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The MCP client agrees a protocol version with the server and names it on every later HTTP request.

The streamable HTTP and SSE clients run the real httpx against a server on 127.0.0.1 that answers initialize with a
version of its choosing and records the ``MCP-Protocol-Version`` header of every request; the stdio client runs
``stub_mcp_server.py``, which answers with the version it was offered.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import types
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest

_NODE_SRC = os.path.join(os.path.dirname(__file__), '..', '..', 'src', 'nodes', 'tool_mcp_client')
sys.path.insert(0, _NODE_SRC)

from mcp_stdio_client import McpStdioClient  # noqa: E402
from mcp_streamable_http_client import McpProtocolError, McpStreamableHttpClient  # noqa: E402

STUB_SERVER = os.path.join(os.path.dirname(__file__), 'stub_mcp_server.py')
_PROCESS = types.SimpleNamespace(popen=subprocess.Popen)


class _Handler(BaseHTTPRequestHandler):
    """A streamable HTTP MCP server: initialize answers ``server.answer`` and opens session s-1."""

    protocol_version = 'HTTP/1.1'

    def log_message(self, *args):
        pass

    def do_POST(self):
        message = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        self.server.seen.append((message['method'], self.headers.get('MCP-Protocol-Version')))
        if 'id' not in message:
            self.send_response(202)
            self.send_header('Content-Length', '0')
            self.end_headers()
            return
        if message['method'] == 'initialize':
            result = {'protocolVersion': self.server.answer, 'capabilities': {'tools': {}}, 'serverInfo': {'name': 's'}}
        else:
            result = {'tools': []}
        body = json.dumps({'jsonrpc': '2.0', 'id': message['id'], 'result': result}).encode()
        content_type = 'application/json'
        if self.server.priming and message['method'] != 'initialize':
            # A 2025-11-25 server with an event store opens each answer stream with a priming event: an id, no data
            body = b'id: 1\nretry: 1000\ndata: \n\nid: 2\ndata: ' + body + b'\n\n'
            content_type = 'text/event-stream'
        self.send_response(200)
        self.send_header('Content-Type', content_type)
        self.send_header('Mcp-Session-Id', 's-1')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def server():
    srv = ThreadingHTTPServer(('127.0.0.1', 0), _Handler)
    srv.seen, srv.answer, srv.priming = [], '2025-11-25', False
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        yield srv
    finally:
        srv.shutdown()
        srv.server_close()


def _client(srv, http):
    return McpStreamableHttpClient(endpoint=f'http://127.0.0.1:{srv.server_address[1]}/mcp', http_client=http)


def test_every_request_after_initialize_names_the_version_the_server_chose(server):
    """A server that answers an older version it supports: every later request carries that version."""
    server.answer = '2025-06-18'
    with httpx.Client() as http:
        client = _client(server, http)
        client.start()
        client.list_tools()
    assert server.seen == [
        ('initialize', None),
        ('notifications/initialized', '2025-06-18'),
        ('tools/list', '2025-06-18'),
    ]


def test_an_answer_stream_that_opens_with_a_priming_event_is_read(server):
    """The 2025-11-25 priming event (an id and empty data) before the answer is skipped, and the answer is read."""
    server.priming = True
    with httpx.Client() as http:
        client = _client(server, http)
        client.start()
        assert client.list_tools() == []
    assert server.seen[-1] == ('tools/list', '2025-11-25')


def test_a_rejoined_session_names_its_version(server):
    """A client that rejoins a kept session sends the version that session agreed."""
    with httpx.Client() as http:
        client = _client(server, http)
        client.attach('s-1', '2025-06-18')
        client.list_tools()
    assert server.seen == [('tools/list', '2025-06-18')]


def test_a_version_the_client_does_not_speak_fails_the_start(server):
    """A server that answers a version the client does not support is refused at initialize, naming the version."""
    server.answer = '2099-01-01'
    with httpx.Client() as http:
        client = _client(server, http)
        with pytest.raises(McpProtocolError, match='2099-01-01'):
            client.start()
    assert [method for method, _ in server.seen] == ['initialize']


def test_stdio_offers_the_latest_version():
    """The stdio client offers the newest initialize version, as the HTTP clients do."""
    client = McpStdioClient(process=_PROCESS, command=sys.executable, args=[STUB_SERVER])
    client.start()
    try:
        assert client.agreed_protocol_version == '2025-11-25'
    finally:
        client.stop()
