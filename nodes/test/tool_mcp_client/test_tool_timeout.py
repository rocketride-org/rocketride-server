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

"""The MCP Client's Tool time limit: a tool call waits as long as the call's setting, and one past it is cancelled.

The real httpx against an MCP server on 127.0.0.1, over Streamable HTTP and the legacy SSE transport. A held server
answers neither a tool call nor its cancellation until the test ends, so the limit is what ends the wait; nothing here
sleeps.
"""

from __future__ import annotations

import contextlib
import importlib
import json
import queue
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import httpx
import pytest

_TOOL = {'name': 'slow', 'description': '', 'inputSchema': {'type': 'object', 'properties': {}}}


class _Handler(BaseHTTPRequestHandler):
    """``/mcp`` answers Streamable HTTP; ``/sse`` is a legacy stream whose requests are POSTed to ``/messages``."""

    protocol_version = 'HTTP/1.1'

    def log_message(self, *args):
        pass

    def _reply(self, status, body=b'', ctype='application/json'):
        self.send_response(status)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        # Each stream has its own queue: a session's answers go to its stream, the newest one
        stream = queue.Queue()
        self.server.streams.append(stream)
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream')
        self.end_headers()
        self.wfile.write(b'event: endpoint\ndata: /messages?session=1\n\n')
        self.wfile.flush()
        while (event := stream.get()) is not None:
            self.wfile.write(event)
            self.wfile.flush()
        self.close_connection = True

    def do_DELETE(self):
        self._reply(200)

    def do_POST(self):
        message = json.loads(self.rfile.read(int(self.headers.get('Content-Length') or 0)))
        self.server.received.put(message)
        if self.server.hold and message.get('method') == 'notifications/cancelled':
            # A wedged server takes the cancellation and never answers it
            self.server.released.wait()
        held = message.get('method') == 'tools/call' and self.server.hold
        answer = None
        if 'id' in message and not held:
            result = {'tools': [_TOOL]} if message['method'] == 'tools/list' else {'content': [], 'capabilities': {}}
            answer = json.dumps({'jsonrpc': '2.0', 'id': message['id'], 'result': result}).encode()
        if self.path.startswith('/messages'):
            if answer is not None:
                self.server.streams[-1].put(b'event: message\ndata: ' + answer + b'\n\n')
            self._reply(202)
        elif held:
            # The tool runs until the test ends; the client's limit is what ends its wait
            self.server.released.wait()
            self._reply(200, b'{}')
        else:
            self._reply(200 if answer else 202, answer or b'')


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, hold):
        super().__init__(('127.0.0.1', 0), _Handler)
        self.hold, self.received, self.streams, self.released = hold, queue.Queue(), [], threading.Event()
        self.base = f'http://127.0.0.1:{self.server_address[1]}'

    def handle_error(self, request, client_address):
        pass

    def wait_for(self, method):
        """The next message of ``method`` the server receives, the ones before it passed over."""
        while (message := self.received.get(timeout=10)).get('method') != method:
            pass
        return message

    def methods(self):
        """Every JSON-RPC message the server received and not yet passed over."""
        seen = []
        while not self.received.empty():
            seen.append(self.received.get())
        return seen


@contextlib.contextmanager
def _server(hold=False):
    server = _Server(hold)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield server
    finally:
        server.released.set()
        for stream in server.streams:
            stream.put(None)
        server.shutdown()
        server.server_close()


class _Recording(httpx.Client):
    """The real httpx client, noting each request's JSON-RPC method (or HTTP method), connect and read timeouts."""

    sent: list = []

    def send(self, request, **kwargs):
        body = json.loads(request.content) if request.content else {}
        timeout = request.extensions['timeout']
        _Recording.sent.append((body.get('method', request.method), timeout['connect'], timeout['read']))
        return super().send(request, **kwargs)


class _Config(dict):
    def __getattr__(self, name):
        try:
            return self[name]
        except KeyError as e:
            raise AttributeError(name) from e


def _thread(target, name, daemon):
    reader = threading.Thread(target=target, name=name, daemon=daemon)
    reader.start()
    return reader


@contextlib.contextmanager
def _request(server, transport, tool_timeout):
    """One caller's request on a started node: (the request, the node's global)."""
    iglobal = importlib.import_module('nodes.tool_mcp_client.IGlobal')
    iinstance = importlib.import_module('nodes.tool_mcp_client.IInstance')
    glb = type('IGlobalUnderTest', (iglobal.IGlobal,), {'config': None, 'process': None})()
    glb.process = SimpleNamespace(thread=_thread)
    endpoint = (
        {'endpoint': server.base + '/mcp'} if transport == 'streamable-http' else {'sse_endpoint': server.base + '/sse'}
    )
    glb.config = _Config(transport=transport, sessionKeepMinutes=0, **endpoint)
    glb.beginGlobal()
    inst = type('IInstanceUnderTest', (iinstance.IInstance,), {'settings': None, 'state': None})()
    inst.IGlobal = glb
    inst.settings = SimpleNamespace(serverName='srv', allowedTools=None, toolTimeout=tool_timeout)
    inst.beginInstance()
    try:
        yield inst
    finally:
        inst.endInstance()
        glb.endGlobal()


@pytest.mark.parametrize(
    'transport, waits',
    [
        # Streamable HTTP: the tool call's own POST waits the limit for its answer; connecting to send it, and
        # starting the session, keep 20 s
        (
            'streamable-http',
            [('initialize', 20.0, 20.0), ('notifications/initialized', 20.0, 20.0), ('tools/call', 20.0, 90.0)],
        ),
        # Legacy SSE: answers arrive on the stream, so the stream stays open as long as a tool call may wait;
        # each POST is only accepted (202), within 20 s
        (
            'sse',
            [
                ('GET', 20.0, 90.0),
                ('initialize', 20.0, 20.0),
                ('notifications/initialized', 20.0, 20.0),
                ('tools/call', 20.0, 20.0),
            ],
        ),
    ],
)
def test_the_tool_time_limit_is_how_long_a_tool_call_waits(monkeypatch, transport, waits):
    _Recording.sent = []
    monkeypatch.setattr(httpx, 'Client', _Recording)
    with _server() as server:
        with _request(server, transport, tool_timeout=90) as inst:
            _Recording.sent = []  # the startup catalog read is not this request's
            assert inst._tool_invoke_dynamic(tool_name='srv.slow', input_obj={}) == {'content': [], 'capabilities': {}}
    assert _Recording.sent == waits


@pytest.mark.parametrize('transport', ['streamable-http', 'sse'])
def test_a_tool_call_past_its_limit_fails_at_its_limit_and_the_server_is_told_to_stop_it(transport):
    # A wedged server: it answers neither the tool call nor the cancellation until the test ends
    with _server(hold=True) as server:
        with _request(server, transport, tool_timeout=1) as inst:
            started = time.monotonic()
            with pytest.raises(TimeoutError) as raised:
                inst._tool_invoke_dynamic(tool_name='srv.slow', input_obj={})
            waited = time.monotonic() - started
            call = server.wait_for('tools/call')
            cancel = server.wait_for('notifications/cancelled')
        later = server.methods()

    # The caller has the timeout at its 1 s limit, not after the 20 s the unanswered cancellation's own POST may take
    assert waited < 10
    assert str(raised.value) == (
        "The MCP server gave no answer to tools/call within 1 s (a tool call waits as long as the node's Tool time limit)"
    )
    # The server was asked once to stop that very call
    assert cancel['params'] == {'requestId': call['id'], 'reason': 'no answer within 1 s'}
    assert [m for m in later if m.get('method') == 'notifications/cancelled'] == []
