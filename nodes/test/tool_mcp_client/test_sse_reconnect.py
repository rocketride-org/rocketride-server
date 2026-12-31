# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The SSE client opens a new session after its stream ends, and a call waiting on a closed stream fails at once (#3853).

A local SSE server: GET opens a stream that sends the ``endpoint`` event, POSTs
answer 202 and their responses go out on the session's stream. The server can
stay silent (the stream stays open past the client's timeout) or close a
stream while a call waits.
"""

import http.server
import json
import os
import queue
import sys
import threading
import time

import httpx
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src', 'nodes', 'tool_mcp_client'))

from mcp_sse_client import McpSseClient, McpSseStreamClosed, _SseStream


class _Process:
    """Stand-in for the node's ``process``: runs the reader on a plain thread."""

    def thread(self, target, name=None, daemon=True):
        t = threading.Thread(target=target, name=name, daemon=daemon)
        t.start()
        return t


class _SseServer:
    """One SSE session per GET; ``answer_calls`` False leaves tools/call unanswered and closes the stream instead.

    ``answer_calls`` None leaves tools/call unanswered on an open stream.
    """

    def __init__(self):
        self.sessions = {}  # session id -> queue of SSE frames (None closes the stream)
        self.initialized = []
        self.calls = []
        self.answer_calls = True
        self.fail_init = False
        self.muted = set()  # sessions whose stream stays open and carries nothing more (a half-open connection)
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
                        # The body has no length: only closing the connection ends it
                        self.close_connection = True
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
                if 'id' not in msg or sid in server.muted:
                    return
                frames = server.sessions[sid]
                if msg['method'] == 'initialize':
                    server.initialized.append(sid)
                    result = {'protocolVersion': '2025-11-25', 'capabilities': {}}
                else:
                    server.calls.append(sid)
                    if server.answer_calls is None:
                        return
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


@pytest.fixture
def http_client():
    with httpx.Client() as client:
        yield client


def test_a_stream_idle_past_the_timeout_keeps_its_session(server, http_client):
    client = McpSseClient(process=_Process(), sse_endpoint=server.url, http_client=http_client, timeout_s=0.5)
    client.start()
    try:
        # The server sends nothing for three timeouts: the stream stays open and the call runs on the same session
        assert not client._stream.closed.wait(1.5)
        assert client.call_tool(name='echo', arguments={})['content'][0]['text'] == 's-1'
        assert server.initialized == ['s-1']
    finally:
        client.stop()


def test_a_call_whose_stream_closes_fails_before_its_timeout(server, http_client):
    client = McpSseClient(process=_Process(), sse_endpoint=server.url, http_client=http_client, timeout_s=5.0)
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


def test_a_reconnect_whose_initialize_fails_is_not_used_by_the_next_call(server, http_client):
    client = McpSseClient(process=_Process(), sse_endpoint=server.url, http_client=http_client, timeout_s=1.0)
    client.start()
    try:
        # The first stream ends; the new session's initialize then fails with a server error
        server.sessions['s-1'].put(None)
        assert client._stream.closed.wait(2.0)
        server.fail_init = True
        with pytest.raises(RuntimeError, match='HTTP status 500'):
            client.call_tool(name='echo', arguments={})

        # The next call opens and initializes a third session; s-2 never got an initialize
        server.fail_init = False
        assert client.call_tool(name='echo', arguments={})['content'][0]['text'] == 's-3'
        assert server.initialized == ['s-1', 's-3']
        assert server.calls == ['s-3']
    finally:
        client.stop()


def test_a_response_queued_just_before_the_stream_closed_is_returned():
    client = McpSseClient(process=_Process(), sse_endpoint='http://127.0.0.1:1/sse', http_client=None, timeout_s=5.0)
    stream = _SseStream()

    class _AnswerThenClose(queue.Queue):
        """The reader queues the answer and closes between the caller's empty read and its closed check."""

        def get(self, block=True, timeout=None):
            if self.empty() and not stream.closed.is_set():
                self.put({'jsonrpc': '2.0', 'id': 1, 'result': {'ok': True}})
                stream.closed.set()
                raise queue.Empty
            return super().get(block, timeout)

    client._incoming = _AnswerThenClose()
    assert client._recv_response(req_id=1, stream=stream) == {'ok': True}


def test_a_call_waiting_on_a_closed_stream_fails_although_another_call_reconnected(server, http_client):
    client = McpSseClient(process=_Process(), sse_endpoint=server.url, http_client=http_client, timeout_s=3.0)
    client.start()
    reconnected = []

    class _ReconnectWhileWaiting(queue.Queue):
        """On the waiter's first empty read, its stream closes and another call opens a new session."""

        def get(self, block=True, timeout=None):
            if not reconnected and threading.current_thread() is waiter:
                reconnected.append(True)
                old = client._stream
                server.sessions['s-1'].put(None)
                assert old.closed.wait(2.0)
                client._ensure_stream()
                assert not client._stream.closed.is_set()
                raise queue.Empty
            return super().get(block, timeout)

    client._incoming = _ReconnectWhileWaiting()
    server.answer_calls = None  # tools/call is accepted and never answered
    outcome = []

    def call():
        began = time.monotonic()
        try:
            client.call_tool(name='echo', arguments={})
        except Exception as e:
            outcome.append((e, time.monotonic() - began))

    waiter = threading.Thread(target=call)
    try:
        waiter.start()
        waiter.join(5.0)
        error, took = outcome[0]
        assert isinstance(error, McpSseStreamClosed)
        assert took < 2.0
        assert server.initialized == ['s-1', 's-2']
    finally:
        client.stop()


def test_a_stream_the_client_gave_up_hands_on_no_endpoint():
    class _Response:
        status_code = 200

        def iter_bytes(self):
            yield b'event: endpoint\ndata: /messages?session=stale\n\n'

        def close(self):
            pass

    class _Http:
        def build_request(self, *args, **kwargs):
            return None

        def send(self, request, stream):
            return _Response()

    client = McpSseClient(process=_Process(), sse_endpoint='http://127.0.0.1:1/sse', http_client=_Http())
    # A failed reconnect closed this stream before its response arrived
    stream = _SseStream()
    stream.closed.set()
    client._reader_loop(stream)
    assert client._endpoint_url is None


def test_a_response_another_call_read_off_the_stream_reaches_its_caller():
    client = McpSseClient(process=_Process(), sse_endpoint='http://127.0.0.1:1/sse', http_client=None, timeout_s=2.0)
    stream = _SseStream()
    results = {}

    class _CallTwoReadsEverything(queue.Queue):
        """Parallel calls share one queue: here call 2 happens to take both answers off it."""

        def get(self, block=True, timeout=None):
            if threading.current_thread() is one:
                time.sleep(timeout or 0)
                raise queue.Empty
            return super().get(block, timeout)

    def wait_for_one():
        try:
            results[1] = client._recv_response(req_id=1, stream=stream)
        except Exception as e:
            results[1] = e

    client._incoming = _CallTwoReadsEverything()
    one = threading.Thread(target=wait_for_one)
    one.start()
    time.sleep(0.3)  # call 1 is waiting past its first look at the stashed answers
    client._incoming.put({'jsonrpc': '2.0', 'id': 1, 'result': {'for': 1}})
    client._incoming.put({'jsonrpc': '2.0', 'id': 2, 'result': {'for': 2}})
    assert client._recv_response(req_id=2, stream=stream) == {'for': 2}
    one.join(5.0)
    assert results[1] == {'for': 1}


def test_a_stop_during_a_reconnect_leaves_no_stream_open(server, http_client):
    client = McpSseClient(process=_Process(), sse_endpoint=server.url, http_client=http_client, timeout_s=2.0)
    client.start()
    server.sessions['s-1'].put(None)
    assert client._stream.closed.wait(2.0)
    caller = threading.current_thread()
    stopped = []

    class _StopAfterTheCheck(threading.Event):
        """The request ends (stop) right after the call's reconnect saw the client still running."""

        def is_set(self):
            was = super().is_set()
            if not was and threading.current_thread() is caller and not stopped:
                stopped.append(True)
                client.stop()
            return was

    client._stop = _StopAfterTheCheck()
    with pytest.raises(RuntimeError, match='stopped'):
        client.call_tool(name='echo', arguments={})
    assert client._stream.closed.is_set()
    assert server.calls == []


def test_a_call_that_times_out_on_an_open_stream_makes_the_next_call_reconnect(server, http_client):
    client = McpSseClient(process=_Process(), sse_endpoint=server.url, http_client=http_client, timeout_s=0.5)
    client.start()
    try:
        # The stream stays open but nothing more arrives on it, as on a connection whose peer is gone
        server.muted.add('s-1')
        with pytest.raises(TimeoutError):
            client.call_tool(name='echo', arguments={})
        assert client.call_tool(name='echo', arguments={})['content'][0]['text'] == 's-2'
    finally:
        client.stop()
