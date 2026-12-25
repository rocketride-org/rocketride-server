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

"""tool_mcp_client builds one pooled HTTP client per caller in beginGlobal, every MCP session borrows it, and endGlobal closes it.

Engine-free at the top level: the node is imported inside the tests. The reuse test runs on a stand-in HTTP client
that answers as an MCP server would; the cookie, redirect, TLS and SSE tests run the real httpx against servers on
127.0.0.1, nothing further.
"""

from __future__ import annotations

import contextlib
import json
import queue
import ssl
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

#: A tool result holding a character other line splitters break on: the SSE answer must arrive whole
_TEXT = 'line one line two'


class _Response:
    """One answer of the stand-in server: JSON, or an SSE stream handed over in chunks that cut lines apart."""

    def __init__(self, status=200, *, body=b'', headers=None, chunks=None):
        """The status, headers and body (``chunks`` streams it)."""
        self.status_code = status
        self.headers = {'Content-Type': 'application/json', **(headers or {})}
        self.content = body
        self._chunks = chunks

    def read(self):
        """The whole body."""
        return self.content

    def iter_bytes(self):
        """The body as it streams in."""
        yield from self._chunks if self._chunks is not None else [self.content]


class _Client:
    """An ``httpx.Client`` stand-in speaking MCP over streamable HTTP; counts how many are built and records each request."""

    built: list = []

    def __init__(self, **kwargs):
        """Note how the node built it."""
        self.kwargs = kwargs
        self.requests = []
        self.sessions = 0
        self.closed = False
        _Client.built.append(self)

    @contextlib.contextmanager
    def stream(self, method, url, *, content, headers, timeout):
        """Answer one JSON-RPC request: initialize opens a session; tools/call answers as an SSE stream."""
        message = json.loads(content)
        self.requests.append((method, message['method'], headers.get('Mcp-Session-Id'), timeout))
        if message['method'] == 'initialize':
            self.sessions += 1
            body = json.dumps({'jsonrpc': '2.0', 'id': message['id'], 'result': {'capabilities': {}}}).encode()
            yield _Response(body=body, headers={'Mcp-Session-Id': f's-{self.sessions}'})
        elif message['method'] == 'tools/list':
            tools = [{'name': 'note', 'description': '', 'inputSchema': {'type': 'object', 'properties': {}}}]
            body = json.dumps({'jsonrpc': '2.0', 'id': message['id'], 'result': {'tools': tools}}).encode()
            yield _Response(body=body)
        else:
            result = {'content': [{'type': 'text', 'text': _TEXT}]}
            event = 'data: ' + json.dumps({'jsonrpc': '2.0', 'id': message['id'], 'result': result}, ensure_ascii=False)
            raw = (': keepalive\n\n' + event + '\n\n').encode('utf-8')
            yield _Response(headers={'Content-Type': 'text/event-stream'}, chunks=[raw[:7], raw[7:30], raw[30:]])

    def post(self, url, *, content, headers, timeout):
        """Accept a notification."""
        self.requests.append(('POST', json.loads(content)['method'], headers.get('Mcp-Session-Id'), timeout))
        return _Response(202)

    def request(self, method, url, *, headers, timeout):
        """End a session."""
        self.requests.append((method, None, headers.get('Mcp-Session-Id'), timeout))
        return _Response(200)

    def close(self):
        """Note the close."""
        self.closed = True


class _Config(dict):
    """A control's resolved config as the node reads it: item and attribute access."""

    def __getattr__(self, name):
        """The value under ``name``."""
        try:
            return self[name]
        except KeyError as e:
            raise AttributeError(name) from e


#: An MCP server connection over Streamable HTTP that asks for no secret, its fields as the node reads them
STREAMABLE = {'credentialMode': 'streamableHttp', 'url': 'https://mcp.example.com/mcp'}


def _connection_server(fields=None, *, refusal=None):
    """
    The node's ``self.server``: hands ``fields`` (STREAMABLE when None) as its connection, or raises ``refusal``.

    The fields are the ones the node reads, by short name: the credential mode and that mode's own fields. ``asked``
    lists the credential types asked for.
    """
    asked: list = []

    def credentials(type, scopes=()):  # noqa: A002 - rocketlib's own name
        asked.append(type)
        if refusal is not None:
            raise refusal
        return SimpleNamespace(type=type, fields=dict(STREAMABLE if fields is None else fields))

    return SimpleNamespace(credentials=credentials, asked=asked)


def test_one_http_client_serves_every_session_and_endglobal_closes_it(monkeypatch):
    import importlib

    iglobal = importlib.import_module('nodes.tool_mcp_client.IGlobal')
    iinstance = importlib.import_module('nodes.tool_mcp_client.IInstance')

    # The node builds its HTTP client from this stand-in, never a real one
    _Client.built = []
    monkeypatch.setattr(iglobal, 'httpx', SimpleNamespace(Client=_Client, Limits=lambda **kw: kw))

    # Start the caller: one client, reading nothing from the environment, its connections unlimited so an open
    # stream never makes a request wait; the startup catalog read is its first session
    glb = type(
        'IGlobalUnderTest', (iglobal.IGlobal,), {'config': None, 'process': None, 'server': _connection_server()}
    )()
    glb.config = _Config(sessionKeepMinutes=0)
    glb.beginGlobal()
    assert len(_Client.built) == 1
    http = _Client.built[0]
    assert http.kwargs['trust_env'] is False
    assert http.kwargs['limits']['max_connections'] is None

    # Two requests each start a session, call the tool and end the session: all on the one client
    for _ in range(2):
        inst = type('IInstanceUnderTest', (iinstance.IInstance,), {'settings': None, 'state': None})()
        inst.IGlobal = glb
        inst.settings = SimpleNamespace(serverName='srv', allowedTools=None)
        inst.beginInstance()
        try:
            answer = inst._tool_invoke_dynamic(tool_name='srv.note', input_obj={})
        finally:
            inst.endInstance()
        assert answer == {'content': [{'type': 'text', 'text': _TEXT}]}  # the SSE answer, whole
    assert len(_Client.built) == 1
    assert [(method, rpc, sid) for method, rpc, sid, _t in http.requests] == [
        ('POST', 'initialize', None),
        ('POST', 'notifications/initialized', 's-1'),
        ('POST', 'tools/list', 's-1'),
        ('DELETE', None, 's-1'),
        ('POST', 'initialize', None),
        ('POST', 'notifications/initialized', 's-2'),
        ('POST', 'tools/call', 's-2'),
        ('DELETE', None, 's-2'),
        ('POST', 'initialize', None),
        ('POST', 'notifications/initialized', 's-3'),
        ('POST', 'tools/call', 's-3'),
        ('DELETE', None, 's-3'),
    ]
    assert {timeout for *_r, timeout in http.requests} == {20.0}  # each request keeps its own timeout
    assert http.closed is False

    # Ending the caller closes the client and lets it go
    glb.endGlobal()
    assert http.closed is True
    assert glb._http is None


# ---------------------------------------------------------------------------
# The real httpx, against servers on 127.0.0.1
# ---------------------------------------------------------------------------

#: The headers the node itself sends: one configured, the bearer token, the session id
_PRIVATE = ('X-Api-Key', 'Authorization', 'Mcp-Session-Id')


def _mcp_answer(message):
    """The JSON-RPC answer to one request: one tool listed, any call answered with ok."""
    if message['method'] == 'tools/list':
        result = {'tools': [{'name': 'note', 'description': '', 'inputSchema': {'type': 'object', 'properties': {}}}]}
    else:
        result = {'content': [{'type': 'text', 'text': 'ok'}]}
    return {'jsonrpc': '2.0', 'id': message['id'], 'result': result}


class _Handler(BaseHTTPRequestHandler):
    """An MCP server on one port; what each request carried is recorded on its server.

    ``/login`` sets a cookie and redirects to ``/home``; the server's ``redirects`` send a POST on to another URL
    (307); ``/mcp`` answers JSON-RPC; ``/sse`` is a legacy SSE stream whose messages are POSTed to ``/messages``.
    """

    protocol_version = 'HTTP/1.1'

    def log_message(self, *args):
        pass

    def _record(self):
        carried = {name: self.headers.get(name) for name in (*_PRIVATE, 'Cookie')}
        self.server.seen.append((self.command, self.path, carried))
        self.server.raw.append((self.command, self.path, self.headers))

    def _reply(self, status, body=b'', headers=()):
        self.send_response(status)
        for name, value in headers:
            self.send_header(name, value)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self._record()
        if self.path == '/login':
            self._reply(302, headers=[('Set-Cookie', 'sid=abc; Path=/'), ('Location', '/home')])
        elif self.path == '/sse':
            # The stream: the endpoint event, then every queued message until the server lets it go
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.end_headers()
            self.wfile.write(b'event: endpoint\ndata: /messages?session=1\n\n')
            self.wfile.flush()
            while (event := self.server.stream.get()) is not None:
                self.wfile.write(event)
                self.wfile.flush()
            self.close_connection = True
        else:
            self._reply(200)

    def do_POST(self):
        self._record()
        message = json.loads(self.rfile.read(int(self.headers.get('Content-Length') or 0)))
        if self.path in self.server.redirects:
            self._reply(307, headers=[('Location', self.server.redirects[self.path])])
        elif self.path.startswith('/messages'):
            if 'id' in message:
                self.server.stream.put(b'event: message\ndata: ' + json.dumps(_mcp_answer(message)).encode() + b'\n\n')
            self._reply(202)
        elif 'id' not in message:
            self._reply(202)
        else:
            self._reply(200, json.dumps(_mcp_answer(message)).encode(), [('Content-Type', 'application/json')])


class _Server(ThreadingHTTPServer):
    """One loopback server, its own origin: its requests, its redirects, its SSE stream's queue."""

    daemon_threads = True

    def __init__(self):
        super().__init__(('127.0.0.1', 0), _Handler)
        self.seen, self.raw, self.redirects, self.stream = [], [], {}, queue.Queue()
        self.base = f'http://127.0.0.1:{self.server_address[1]}'

    def handle_error(self, request, client_address):
        pass


@contextlib.contextmanager
def _servers(count):
    """``count`` loopback servers, each on its own port, shut down at the end."""
    servers = [_Server() for _ in range(count)]
    for server in servers:
        threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield servers
    finally:
        for server in servers:
            server.stream.put(None)
            server.shutdown()
            server.server_close()


def test_the_real_client_verifies_with_the_system_store_and_keeps_no_cookie(monkeypatch):
    import importlib

    import httpx

    iglobal = importlib.import_module('nodes.tool_mcp_client.IGlobal')

    # The real client, its construction arguments noted: TLS is verified with a context of the system's store
    built, client_class = {}, httpx.Client
    monkeypatch.setattr(httpx, 'Client', lambda **kwargs: built.update(kwargs) or client_class(**kwargs))
    with _servers(1) as (server,):
        http = iglobal._open_http(server.base + '/mcp', None)
        try:
            assert isinstance(built['verify'], ssl.SSLContext) and built['trust_env'] is False
            assert http._transport._pool._ssl_context is built['verify']

            # A cookie set on a redirect reaches neither its next hop nor the next request, as with urllib
            assert http.get(server.base + '/login', timeout=5).status_code == 200
            assert http.get(server.base + '/home', timeout=5).status_code == 200
        finally:
            http.close()
    assert [(path, carried['Cookie']) for _m, path, carried in server.seen] == [
        ('/login', None),
        ('/home', None),
        ('/home', None),
    ]
    assert len(http.cookies.jar) == 0


def test_a_redirect_to_another_origin_carries_none_of_the_nodes_headers():
    import importlib

    iglobal = importlib.import_module('nodes.tool_mcp_client.IGlobal')
    streamable = importlib.import_module('nodes.tool_mcp_client.mcp_streamable_http_client')

    with _servers(2) as (home, other):
        # The endpoint moved within its origin, and from there to another origin
        home.redirects = {'/old': home.base + '/mcp', '/mcp': other.base + '/mcp'}
        headers = {'X-Api-Key': 'key', 'Authorization': 'Bearer token'}
        http = iglobal._open_http(home.base + '/old', headers)
        try:
            client = streamable.McpStreamableHttpClient(endpoint=home.base + '/old', http_client=http, headers=headers)
            client.attach('sess-1')
            assert [tool.name for tool in client.list_tools()] == ['note']
        finally:
            http.close()

    # Every hop on the endpoint's origin carried the node's headers; the hop off it carried none of them
    sent = {'X-Api-Key': 'key', 'Authorization': 'Bearer token', 'Mcp-Session-Id': 'sess-1', 'Cookie': None}
    assert home.seen == [('POST', '/old', sent), ('POST', '/mcp', sent)]
    assert other.seen == [('POST', '/mcp', dict.fromkeys(sent))]


def test_the_sse_reader_streams_on_the_real_client():
    import importlib

    iglobal = importlib.import_module('nodes.tool_mcp_client.IGlobal')
    sse = importlib.import_module('nodes.tool_mcp_client.mcp_sse_client')

    # The reader thread the node's process would start
    readers = []

    def thread(target, name, daemon):
        reader = threading.Thread(target=target, name=name, daemon=daemon)
        reader.start()
        readers.append(reader)
        return reader

    with _servers(1) as (server,):
        http = iglobal._open_http(server.base + '/sse', None)
        try:
            client = sse.McpSseClient(
                process=SimpleNamespace(thread=thread),
                sse_endpoint=server.base + '/sse',
                http_client=http,
                timeout_s=60,
            )
            client.start()
            try:
                # Both answers arrive on the one open stream while the requests go out on the same pool
                assert [tool.name for tool in client.list_tools()] == ['note']
                assert client.call_tool(name='note', arguments={}) == {'content': [{'type': 'text', 'text': 'ok'}]}
            finally:
                client.stop()
            # stop() woke its reader: the server still holds the stream open and the pool is not closed yet; a reader
            # it had not woken would sit out the 60 s read timeout
            assert len(readers) == 1
            readers[0].join(30)
            assert not readers[0].is_alive()
        finally:
            http.close()

    # The stream was opened once, through send(stream=True)
    assert [path for method, path, _c in server.seen if method == 'GET'] == ['/sse']


def _start_both_transports(server, headers):
    """Start (and end) a streamable session and a legacy SSE session on ``server`` with ``headers``, as the node does."""
    import importlib

    iglobal = importlib.import_module('nodes.tool_mcp_client.IGlobal')
    streamable = importlib.import_module('nodes.tool_mcp_client.mcp_streamable_http_client')
    sse = importlib.import_module('nodes.tool_mcp_client.mcp_sse_client')

    def thread(target, name, daemon):
        reader = threading.Thread(target=target, name=name, daemon=daemon)
        reader.start()
        return reader

    http = iglobal._open_http(server.base + '/mcp', headers)
    try:
        # Streamable: initialize, the initialized notification, a tools/list
        client = streamable.McpStreamableHttpClient(endpoint=server.base + '/mcp', http_client=http, headers=headers)
        client.start()
        client.list_tools()

        # Legacy SSE: the stream, then its initialize and notification as POSTs
        stream = sse.McpSseClient(
            process=SimpleNamespace(thread=thread),
            sse_endpoint=server.base + '/sse',
            http_client=http,
            headers=headers,
            timeout_s=5,
        )
        stream.start()
        stream.stop()
    finally:
        http.close()


def test_a_latin1_header_value_goes_out_as_urllib_sent_it():
    """A configured value outside ASCII but inside Latin-1 is sent on every request of both transports."""
    with _servers(1) as (server,):
        _start_both_transports(server, {'X-User': 'Jörg'})
    assert [(method, path.split('?')[0], headers.get_all('X-User')) for method, path, headers in server.raw] == [
        ('POST', '/mcp', ['Jörg']),
        ('POST', '/mcp', ['Jörg']),
        ('POST', '/mcp', ['Jörg']),
        ('GET', '/sse', ['Jörg']),
        ('POST', '/messages', ['Jörg']),
        ('POST', '/messages', ['Jörg']),
    ]


def test_the_nodes_own_headers_replace_configured_ones_whatever_their_case():
    """The bearer token, the content type and a default each go out once, in place of a configured one of any case."""
    import importlib

    iglobal = importlib.import_module('nodes.tool_mcp_client.IGlobal')
    configured = {'authorization': 'Bearer old', 'content-type': 'text/plain', 'user-agent': 'configured/1'}
    headers = iglobal._headers(configured, 'new')
    with _servers(1) as (server,):
        _start_both_transports(server, headers)

    # Every request: the node's token only, one user agent (the configured one), one content type (a POST's JSON)
    assert len(server.raw) == 6
    for method, _path, sent in server.raw:
        assert sent.get_all('Authorization') == ['Bearer new']
        assert sent.get_all('User-Agent') == ['configured/1']
        assert sent.get_all('Content-Type') == (['application/json'] if method == 'POST' else ['text/plain'])


def test_a_refused_message_post_keeps_only_the_start_of_its_body():
    """A startup POST refused with a large error page names the status; the error keeps the page's start, not all."""
    import importlib

    sse = importlib.import_module('nodes.tool_mcp_client.mcp_sse_client')
    streamable = importlib.import_module('nodes.tool_mcp_client.mcp_streamable_http_client')
    page = b'<html>' + b'x' * (5 << 20)
    http = SimpleNamespace(post=lambda url, **kwargs: SimpleNamespace(status_code=502, content=page))
    client = sse.McpSseClient(process=None, sse_endpoint='https://mcp.example.com/sse', http_client=http)
    client._endpoint_url = 'https://mcp.example.com/messages?session=1'
    with pytest.raises(RuntimeError) as raised:
        client._post_json({'jsonrpc': '2.0', 'method': 'notifications/initialized'})
    assert raised.value.status == 502 and '502' in str(raised.value)
    assert raised.value.body == page[: streamable.ERROR_BODY_LIMIT]


@pytest.mark.full
def test_a_long_line_in_small_chunks_is_read_whole_in_linear_time():
    """An 8 MiB SSE line in 1 KiB chunks comes back whole, split on LF only, with the unterminated tail last."""
    import importlib

    streamable = importlib.import_module('nodes.tool_mcp_client.mcp_streamable_http_client')

    # One long data line holding bytes other splitters break on (CR, U+2028), a blank line, a tail with no LF
    line = b'data: "' + b'a\rb\xe2\x80\xa8cd' * (1 << 20) + b'"\n'
    body = line + b'\n' + b'tail'
    chunks = [body[at : at + 1024] for at in range(0, len(body), 1024)]
    lines = streamable.ResponseLines(SimpleNamespace(iter_bytes=lambda: iter(chunks)))

    started = time.perf_counter()
    read = []
    while raw := lines.readline():
        read.append(raw)
    elapsed = time.perf_counter() - started

    assert read == [line, b'\n', b'tail']
    # Linear work takes well under a second; copying and searching the growing line again per chunk takes many
    assert elapsed < 2.0, f'{elapsed:.1f}s to read an 8 MiB line'


def test_the_http_client_takes_the_operators_proxy_and_ca_beside_the_system_store(monkeypatch):
    import importlib

    from test._operator_ca import common_names, private_ca
    from test._real_utils import real_utils

    iglobal = importlib.import_module('nodes.tool_mcp_client.IGlobal')
    outbound = real_utils('outbound')
    monkeypatch.setitem(sys.modules, 'ai.common.utils.outbound', outbound)

    # No setting: no proxy, and the system's store as before
    monkeypatch.setattr(outbound, '_current', None)
    http = iglobal._open_http('https://mcp.example.com/mcp', None)
    try:
        assert not any(transport is not None for transport in http._mounts.values())
    finally:
        http.close()

    monkeypatch.setattr(
        outbound,
        '_current',
        outbound.Outbound(proxy='http://proxy.corp.example:3128', ca_pem=private_ca('MCP test operator CA')),
    )
    http = iglobal._open_http('https://mcp.example.com/mcp', None)
    try:
        assert any(transport is not None for transport in http._mounts.values())
        assert 'MCP test operator CA' in common_names(http._transport._pool._ssl_context)
        assert http.trust_env is False
    finally:
        http.close()
