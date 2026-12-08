"""The SSE client opens a new session after its stream ends, and a call waiting on a closed stream fails at once (#3853).

A local SSE server: GET opens a stream that sends the ``endpoint`` event, POSTs
answer 202 and their responses go out on the session's stream. The server can
stay silent (the stream idles out on the client's read timeout) or close a
stream while a call waits.
"""

import http.server
import json
import os
import queue
import sys
import threading
import time

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src', 'nodes', 'tool_mcp_client'))

from mcp_sse_client import McpSseClient, McpSseStreamClosed


class _Process:
    """Stand-in for the node's ``process``: runs the reader on a plain thread."""

    def thread(self, target, name=None, daemon=True):
        t = threading.Thread(target=target, name=name, daemon=daemon)
        t.start()
        return t


class _SseServer:
    """One SSE session per GET; ``answer_calls`` False leaves tools/call unanswered and closes the stream instead."""

    def __init__(self):
        self.sessions = {}  # session id -> queue of SSE frames (None closes the stream)
        self.initialized = []
        self.calls = []
        self.answer_calls = True
        self.fail_init = False
        server = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def log_message(self, *args):
                pass

            def do_GET(self):
                sid = f's-{len(server.sessions) + 1}'
                frames = server.sessions.setdefault(sid, queue.Queue())
                self.send_response(200)
                self.send_header('Content-Type', 'text/event-stream')
                self.end_headers()
                self.wfile.write(f'event: endpoint\ndata: /messages?session={sid}\n\n'.encode())
                self.wfile.flush()
                while True:
                    frame = frames.get()
                    if frame is None:
                        return
                    self.wfile.write(frame.encode())
                    self.wfile.flush()

            def do_POST(self):
                sid = self.path.split('session=', 1)[1]
                msg = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                if msg.get('method') == 'initialize' and server.fail_init:
                    self.send_response(500)
                    self.send_header('Content-Length', '0')
                    self.end_headers()
                    return
                self.send_response(202)
                self.send_header('Content-Length', '0')
                self.end_headers()
                if 'id' not in msg:
                    return
                frames = server.sessions[sid]
                if msg['method'] == 'initialize':
                    server.initialized.append(sid)
                    result = {'protocolVersion': '2025-11-25', 'capabilities': {}}
                else:
                    server.calls.append(sid)
                    if not server.answer_calls:
                        frames.put(None)
                        return
                    result = {'content': [{'type': 'text', 'text': sid}]}
                body = json.dumps({'jsonrpc': '2.0', 'id': msg['id'], 'result': result})
                frames.put(f'event: message\ndata: {body}\n\n')

        self.httpd = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.httpd.daemon_threads = True
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.url = f'http://127.0.0.1:{self.httpd.server_address[1]}/sse'

    def close(self):
        for frames in self.sessions.values():
            frames.put(None)
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def server():
    srv = _SseServer()
    yield srv
    srv.close()


def test_a_call_after_the_stream_idled_out_runs_on_a_new_session(server):
    client = McpSseClient(process=_Process(), sse_endpoint=server.url, timeout_s=0.5)
    client.start()
    try:
        # The server sends nothing past the read timeout: the first stream ends
        time.sleep(1.0)
        result = client.call_tool(name='echo', arguments={})
        assert result['content'][0]['text'] == 's-2'
        assert server.initialized == ['s-1', 's-2']
    finally:
        client.stop()


def test_a_call_whose_stream_closes_fails_before_its_timeout(server):
    client = McpSseClient(process=_Process(), sse_endpoint=server.url, timeout_s=5.0)
    client.start()
    try:
        server.answer_calls = False
        began = time.monotonic()
        with pytest.raises(McpSseStreamClosed, match='closed before its response'):
            client.call_tool(name='echo', arguments={})
        assert time.monotonic() - began < 2.0
        # Sent once: the server may have run it, so the reconnect does not resend it
        assert server.calls == ['s-1']

        # The next call opens a new session
        server.answer_calls = True
        assert client.call_tool(name='echo', arguments={})['content'][0]['text'] == 's-2'
    finally:
        client.stop()


def test_a_reconnect_whose_initialize_fails_is_not_used_by_the_next_call(server):
    client = McpSseClient(process=_Process(), sse_endpoint=server.url, timeout_s=1.0)
    client.start()
    try:
        # The first stream ends; the new session's initialize then fails with a server error
        server.sessions['s-1'].put(None)
        deadline = time.monotonic() + 2.0
        while not client._stream_closed.is_set() and time.monotonic() < deadline:
            time.sleep(0.01)
        server.fail_init = True
        with pytest.raises(RuntimeError, match='status=500'):
            client.call_tool(name='echo', arguments={})

        # The next call opens and initializes a third session; s-2 never got an initialize
        server.fail_init = False
        assert client.call_tool(name='echo', arguments={})['content'][0]['text'] == 's-3'
        assert server.initialized == ['s-1', 's-3']
        assert server.calls == ['s-3']
    finally:
        client.stop()


def test_a_response_queued_just_before_the_stream_closed_is_returned():
    client = McpSseClient(process=_Process(), sse_endpoint='http://127.0.0.1:1/sse', timeout_s=5.0)

    class _AnswerThenClose(queue.Queue):
        """The reader queues the answer and closes between the caller's empty read and its closed check."""

        def get(self, block=True, timeout=None):
            if self.empty() and not client._stream_closed.is_set():
                self.put({'jsonrpc': '2.0', 'id': 1, 'result': {'ok': True}})
                client._stream_closed.set()
                raise queue.Empty
            return super().get(block, timeout)

    client._incoming = _AnswerThenClose()
    assert client._recv_response(req_id=1) == {'ok': True}
