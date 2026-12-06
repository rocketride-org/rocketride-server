# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The MCP client's two HTTP modes: the settings mode as it always was, and the connection mode at the egress proxy.

mcp_client chooses with ``authMode``, a root setting: ``settings`` (the
default, so every pipe saved before it stays as it was) reaches the endpoint
with urllib, the bearer token and the headers as configured, and asks for no
connection; ``connection`` builds one httpx client on ``self.server.credential()``
(``ai.egress.client.http_client``) and sends the endpoint's path and query under
the connection's URL, holding no token. Butterbase's key decides: set, the
settings mode; empty, the connection. These tests run the node's real clients
against a stand-in on a local port, playing the proxy (or, in the settings
mode, the MCP server itself), and check: what the server or the proxy receives,
the session's id both ways, an event stream read as it arrives (its answer
returned while the stream is still open), the legacy SSE transport's message
path kept under the connection's URL, and a proxy refusal named in its words.

The declaration tests read the services files only; the rules of the two
connection types are pinned in ``packages/ai/tests/ai/egress``.
"""

import json
import os
import queue
import sys
import threading
import time
import types
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from ai.egress.client import http_client
from ai.egress.label import CREDENTIAL_HEADER, ENGINE_HEADER

from test._egress import ENGINE_TOKEN, LABEL, egress_credential
from test.framework.discovery import _parse_service_json

_HERE = os.path.dirname(__file__)
sys.path.insert(0, _HERE)

from test_caller_sessions import IGlobal, iglobal_module  # noqa: E402

_NODE = Path(_HERE).resolve().parents[1] / 'src' / 'nodes' / 'tool_mcp_client'
sys.path.insert(0, str(_NODE))

from mcp_sse_client import McpSseClient, _message_path  # noqa: E402
from mcp_streamable_http_client import McpHttpStatusError, McpStreamableHttpClient  # noqa: E402

#: The token a settings-mode pipe holds; never sent, logged or kept in the connection mode.
TOKEN = 'mcp-bearer-settings-0123456789'

#: The tools the stand-in server lists.
TOOLS = [{'name': 'echo', 'description': 'say it back', 'inputSchema': {'type': 'object', 'properties': {}}}]

#: The proxy's refusal, as the relay answers a request the type's rules refuse.
REFUSAL = {'error': 'request_not_allowed', 'message': 'The mcp credential does not allow POST /admin'}


# =============================================================================
# A stand-in MCP server (the proxy in the connection mode, the server itself in the settings mode)
# =============================================================================


class StandIn:
    """
    A local MCP server over Streamable HTTP and the legacy HTTP+SSE transport, recording every request.

    ``requests`` lists ``{method, path, headers, body}``, the headers with
    lowercase names. A tools/list POST is answered as an event stream in two
    parts with a pause between them, and the stream is held open after the
    answer until ``release`` is set, so a client that returns has read it as
    it arrived. ``refuse`` answers every request as the proxy refuses one.
    """

    def __init__(self, refuse=False):
        """
        Args:
            refuse: Answer every request with the proxy's refusal.
        """
        self.refuse = refuse
        self.requests = []
        self.release = threading.Event()
        self.stream_ended = threading.Event()
        self.sse_messages = queue.Queue()
        self.sse_closed = threading.Event()
        self._httpd = None

    def __enter__(self):
        """Start serving on a free local port."""
        stand_in = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _record(self, method):
                raw = self.rfile.read(int(self.headers.get('content-length') or 0))
                stand_in.requests.append(
                    {
                        'method': method,
                        'path': self.path,
                        'headers': {name.lower(): value for name, value in self.headers.items()},
                        'body': json.loads(raw) if raw else None,
                    }
                )
                return stand_in.requests[-1]['body']

            def _json(self, status, payload, extra=()):
                data = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header('content-type', 'application/json')
                self.send_header('content-length', str(len(data)))
                for name, value in extra:
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(data)

            def _refused(self):
                self._json(403, REFUSAL, [('x-rr-proxy', 'refused')])

            def do_POST(self):
                body = self._record('POST')
                if stand_in.refuse:
                    return self._refused()
                if '/messages/' in self.path:
                    # The legacy transport: accepted here, answered on the open stream
                    self.send_response(202)
                    self.send_header('content-length', '0')
                    self.end_headers()
                    if 'id' in body:
                        stand_in.sse_messages.put(_answer(body))
                    return
                if 'id' not in body:
                    self.send_response(202)
                    self.send_header('content-length', '0')
                    return self.end_headers()
                if body['method'] == 'tools/list':
                    return self._stream(body)
                self._json(200, _answer(body), [('mcp-session-id', 's-1')])

            def _stream(self, body):
                # Part one, a pause, then the answer; the stream stays open until released
                self.send_response(200)
                self.send_header('content-type', 'text/event-stream')
                self.end_headers()
                self.wfile.write(b': waiting\n\ndata: {"jsonrpc": "2.0", "method": "notifications/progress"}\n\n')
                self.wfile.flush()
                time.sleep(0.2)
                self.wfile.write(f'data: {json.dumps(_answer(body))}\n\n'.encode())
                self.wfile.flush()
                stand_in.release.wait(5)
                stand_in.stream_ended.set()

            def do_GET(self):
                self._record('GET')
                if stand_in.refuse:
                    return self._refused()
                self.send_response(200)
                self.send_header('content-type', 'text/event-stream')
                self.end_headers()
                # An absolute URL on the server's own origin, as mcp-go names it
                self.wfile.write(
                    b'event: endpoint\ndata: http://mcp.upstream.example:8000/messages/?session_id=abc\n\n'
                )
                self.wfile.flush()
                while not stand_in.sse_closed.is_set():
                    try:
                        message = stand_in.sse_messages.get(timeout=0.05)
                    except queue.Empty:
                        continue
                    try:
                        self.wfile.write(f'event: message\ndata: {json.dumps(message)}\n\n'.encode())
                        self.wfile.flush()
                    except OSError:
                        return

            def do_DELETE(self):
                self._record('DELETE')
                self.send_response(200)
                self.send_header('content-length', '0')
                self.end_headers()

        self._httpd = ThreadingHTTPServer(('127.0.0.1', 0), _Handler)
        self._httpd.daemon_threads = True
        threading.Thread(target=self._httpd.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc):
        """Let held streams end, then stop serving."""
        self.release.set()
        self.sse_closed.set()
        self._httpd.shutdown()
        self._httpd.server_close()

    def url(self, path):
        """``http://127.0.0.1:<port><path>``."""
        return f'http://127.0.0.1:{self._httpd.server_address[1]}{path}'


def _answer(body):
    """The JSON-RPC answer to one request: initialize's result, the tool list, or a tool's echo."""
    method = body['method']
    if method == 'initialize':
        result = {'protocolVersion': '2025-11-25', 'capabilities': {'tools': {}}, 'serverInfo': {'name': 'stand-in'}}
    elif method == 'tools/list':
        result = {'tools': TOOLS}
    else:
        result = {'content': [{'type': 'text', 'text': json.dumps(body.get('params'))}]}
    return {'jsonrpc': '2.0', 'id': body['id'], 'result': result}


#: The node's ``self.process`` for the SSE client's reader thread.
_PROCESS = types.SimpleNamespace(
    thread=lambda target, name, daemon: _started(threading.Thread(target=target, name=name, daemon=daemon))
)


def _started(thread):
    thread.start()
    return thread


class _Config(dict):
    """A control's resolved config as the node reads it: the active branch flattened, item and attribute access."""

    def __getattr__(self, name):
        try:
            return self[name]
        except KeyError as e:
            raise AttributeError(name) from e


class _NoConnection:
    """``self.server`` of a node that must ask for no connection: asking fails the test."""

    def credential(self):
        raise AssertionError('the settings mode asked for a connection')


class _Server:
    """``self.server`` with the node's connection at ``url``; counts how often it is asked."""

    def __init__(self, url):
        self.url, self.asked = url, 0

    def credential(self):
        self.asked += 1
        return egress_credential(self.url)


def _begin(cfg, server, monkeypatch=None):
    """An IGlobal after beginGlobal with ``cfg`` as the control's resolved config and ``server`` as ``self.server``."""
    warnings = []
    if monkeypatch is not None:
        monkeypatch.setattr(iglobal_module, 'warning', warnings.append)
    g = type('IGlobalUnderTest', (IGlobal,), {'config': None, 'process': _PROCESS, 'server': None})()
    g.config, g.server = _Config(cfg), server
    g.beginGlobal()
    return g, warnings


# =============================================================================
# The declarations: nothing removed, a connection beside the settings
# =============================================================================


def test_mcp_client_declares_its_connection_only_for_an_http_transport_in_the_connection_mode():
    service = _parse_service_json(str(_NODE / 'services.json'))
    definitions = service['propertyDefinitions']

    assert service['credentials'] == {
        'type': 'mcp',
        'when': {'authMode': ['connection'], 'transport': ['streamable-http', 'sse']},
    }
    # authMode is a root setting, no parameter, defaulting to the settings mode
    assert 'mcp_client.authMode' in service['properties']
    assert definitions['mcp_client.authMode']['default'] == 'settings'
    assert [value for value, _ in definitions['mcp_client.authMode']['enum']] == ['settings', 'connection']
    assert not definitions['mcp_client.authMode'].get('param')
    # the settings mode's fields stay as they were: the bearer, its variable, the headers and endpoints
    assert definitions['mcp_client.bearer']['env'] == 'ROCKETRIDE_MCP_CLIENT_BEARER'
    assert definitions['mcp_client.bearer']['secret'] is True
    for name in ('mcp_client.endpoint', 'mcp_client.sse_endpoint', 'mcp_client.headers'):
        assert name in definitions
    # nothing is dropped or warned about
    assert service['legacy']['dropped'] == [] and 'warn' not in service['legacy']


def test_butterbase_declares_its_connection_only_when_its_key_is_empty():
    service = _parse_service_json(str(_NODE / 'services.butterbase.json'))
    bearer = service['propertyDefinitions']['butterbase.bearer']

    assert service['credentials'] == {'type': 'butterbase', 'when': {'bearer': [None]}}
    # the key stays, with its variable; it is no longer required, so a pipe may leave it empty
    assert bearer['env'] == 'ROCKETRIDE_BUTTERBASE_APIKEY' and bearer['secret'] is True
    assert not bearer.get('required') and bearer.get('optional') is True
    assert service['propertyDefinitions']['butterbase.authMode'] == {'type': 'constant', 'default': 'when-no-bearer'}
    assert service['legacy']['dropped'] == [] and 'warn' not in service['legacy']


# =============================================================================
# Which mode a config is in
# =============================================================================


class _FakeClient:
    """An MCP client of either HTTP transport that lists nothing and records what it was built with."""

    built = []

    def __init__(self, **kwargs):
        _FakeClient.built.append(kwargs)
        self.session_id = None

    def start(self):
        pass

    def stop(self):
        pass

    def list_tools(self):
        return []


@pytest.fixture
def fake_clients(monkeypatch):
    """Both HTTP clients replaced by :class:`_FakeClient`; the kwargs each was built with, in order."""
    _FakeClient.built = []
    monkeypatch.setattr(iglobal_module, 'McpStreamableHttpClient', _FakeClient)
    monkeypatch.setattr(iglobal_module, 'McpSseClient', lambda **kw: _FakeClient(**kw))
    return _FakeClient.built


@pytest.mark.parametrize(
    'cfg',
    [
        # a pipe saved before authMode existed holds none: the settings mode
        {'transport': 'streamable-http', 'endpoint': 'https://mcp.example.com/mcp', 'headers': {}, 'bearer': TOKEN},
        {'transport': 'streamable-http', 'endpoint': 'https://mcp.example.com/mcp', 'headers': {}},
        {
            'transport': 'sse',
            'sse_endpoint': 'https://mcp.example.com/sse',
            'headers': {'X-Team': 't'},
            'bearer': TOKEN,
            'authMode': 'settings',
        },
        # Butterbase with its key
        {
            'transport': 'streamable-http',
            'authMode': 'when-no-bearer',
            'endpoint': 'https://api.butterbase.ai/mcp',
            'bearer': TOKEN,
        },
    ],
)
def test_the_settings_mode_asks_for_no_connection_and_builds_the_client_as_before(fake_clients, cfg):
    g, _ = _begin(cfg, _NoConnection())
    (built,) = fake_clients
    # the endpoint URL as configured, the bearer in Authorization exactly as before, no proxy client
    key = 'sse_endpoint' if cfg['transport'] == 'sse' else 'endpoint'
    assert built[key] == cfg[key] and 'http' not in built
    expected = dict(cfg.get('headers') or {})
    if cfg.get('bearer'):
        expected['Authorization'] = f'Bearer {TOKEN}'
    assert built['headers'] == (expected or None)
    g.endGlobal()


@pytest.mark.parametrize(
    'cfg, path',
    [
        (
            {
                'transport': 'streamable-http',
                'authMode': 'connection',
                'endpoint': 'https://ignored.example.com/v1/mcp?tenant=t',
                'headers': {'X-Team': 't'},
            },
            '/v1/mcp?tenant=t',
        ),
        ({'transport': 'sse', 'authMode': 'connection', 'sse_endpoint': 'http://ignored.example.com:8000/sse'}, '/sse'),
        # Butterbase with its key left empty
        (
            {'transport': 'streamable-http', 'authMode': 'when-no-bearer', 'endpoint': 'https://api.butterbase.ai/mcp'},
            '/mcp',
        ),
    ],
)
def test_the_connection_mode_builds_the_client_on_the_connection_with_the_endpoints_path(fake_clients, cfg, path):
    server = _Server('http://127.0.0.1:9/h/mcp')
    g, _ = _begin(cfg, server)
    try:
        (built,) = fake_clients
        key = 'sse_endpoint' if cfg['transport'] == 'sse' else 'endpoint'
        # the endpoint's path and query only; its host is the connection's
        assert server.asked == 1 and built[key] == path
        assert str(built['http'].base_url) == 'http://127.0.0.1:9/h/mcp/'
        # the headers as configured, and no Authorization of the node's own
        assert built['headers'] == (cfg.get('headers') or None)
    finally:
        g.endGlobal()
    assert built['http'].is_closed


def test_the_connection_mode_refuses_a_bearer_of_its_own(fake_clients, monkeypatch):
    cfg = {'transport': 'streamable-http', 'authMode': 'connection', 'endpoint': '/mcp', 'bearer': TOKEN}
    with pytest.raises(Exception, match='the connection mode takes no bearer token') as refused:
        _begin(cfg, _Server('http://127.0.0.1:9/h/mcp'), monkeypatch)
    assert TOKEN not in str(refused.value) and fake_clients == []


def test_stdio_ignores_the_mode(monkeypatch):
    # stdio never asks for a connection, whatever authMode says ("when" names the HTTP transports only)
    monkeypatch.setattr(iglobal_module, 'McpStdioClient', lambda **kw: _FakeClient(**kw))
    g, _ = _begin(
        {'transport': 'stdio', 'commandLine': 'server --stdio', 'env': {}, 'authMode': 'connection'}, _NoConnection()
    )
    g.endGlobal()


# =============================================================================
# The settings mode on the wire: the request the MCP server receives, as before
# =============================================================================


def test_the_settings_mode_reaches_the_server_itself_with_its_bearer_and_no_proxy_header():
    with StandIn() as server:
        client = McpStreamableHttpClient(
            endpoint=server.url('/mcp'), headers={'Authorization': f'Bearer {TOKEN}', 'X-Team': 't'}
        )
        client.start()
        assert client.session_id == 's-1'

    initialize, initialized = server.requests
    assert [initialize['method'], initialize['path'], initialized['path']] == ['POST', '/mcp', '/mcp']
    assert initialize['headers']['authorization'] == f'Bearer {TOKEN}'
    assert initialize['headers']['x-team'] == 't'
    assert initialize['headers']['accept'] == 'application/json, text/event-stream'
    assert initialized['headers']['mcp-session-id'] == 's-1'
    assert CREDENTIAL_HEADER not in initialize['headers'] and ENGINE_HEADER not in initialize['headers']


# =============================================================================
# The connection mode on the wire: the request the proxy receives
# =============================================================================


def _proxy_client(stand_in, **kwargs):
    """A streamable client on the node's connection at the stand-in proxy (/h/mcp), as IGlobal builds it."""
    http = http_client(egress_credential(stand_in.url('/h/mcp')), follow_redirects=True)
    return McpStreamableHttpClient(endpoint='/v1/mcp', http=http, **kwargs), http


def test_a_session_goes_to_the_connections_url_with_the_label_and_no_token():
    with StandIn() as proxy:
        client, http = _proxy_client(proxy, headers={'X-Team': 't'})
        try:
            client.start()
            tools = client.list_tools()
            # the answer came while the stream was still open: read as it arrived, never whole
            assert not proxy.stream_ended.is_set()
            proxy.release.set()
            client.stop()
        finally:
            http.close()

    assert [tool.name for tool in tools] == ['echo']
    initialize, initialized, listed, deleted = proxy.requests
    assert [r['method'] for r in proxy.requests] == ['POST', 'POST', 'POST', 'DELETE']
    assert {r['path'] for r in proxy.requests} == {'/h/mcp/v1/mcp'}
    for request in proxy.requests:
        headers = request['headers']
        assert headers[CREDENTIAL_HEADER] == LABEL and headers[ENGINE_HEADER] == ENGINE_TOKEN
        # no token of the node's: the proxy writes the connection's into authorization
        assert 'authorization' not in headers and TOKEN not in json.dumps(request)
        assert headers['x-team'] == 't'
    # the session's id came back from the server and went up on every later request
    assert initialize['headers'].get('mcp-session-id') is None
    assert initialized['headers']['mcp-session-id'] == listed['headers']['mcp-session-id'] == 's-1'
    assert deleted['headers']['mcp-session-id'] == 's-1'
    assert listed['headers']['content-type'] == 'application/json'


def test_a_tool_call_returns_the_servers_result_through_the_proxy():
    with StandIn() as proxy:
        client, http = _proxy_client(proxy)
        try:
            client.start()
            result = client.call_tool(name='echo', arguments={'text': 'hi'})
        finally:
            http.close()
    assert result == {'content': [{'type': 'text', 'text': json.dumps({'name': 'echo', 'arguments': {'text': 'hi'}})}]}


def test_a_proxy_refusal_is_named_in_the_proxys_words():
    with StandIn(refuse=True) as proxy:
        client, http = _proxy_client(proxy)
        try:
            with pytest.raises(McpHttpStatusError) as refused:
                client.start()
        finally:
            http.close()
    assert refused.value.status == 403 and refused.value.refusal == REFUSAL['message']
    assert str(refused.value) == f'the egress proxy refused the MCP request (HTTP 403): {REFUSAL["message"]}'


def test_the_legacy_transport_keeps_the_servers_message_path_under_the_connection():
    with StandIn() as proxy:
        http = http_client(egress_credential(proxy.url('/h/mcp')), follow_redirects=True)
        client = McpSseClient(process=_PROCESS, sse_endpoint='/sse', http=http)
        try:
            client.start()
            tools = client.list_tools()
        finally:
            client.stop()
            proxy.sse_closed.set()
            http.close()

    assert [tool.name for tool in tools] == ['echo']
    stream, *posts = proxy.requests
    assert (stream['method'], stream['path'], stream['headers']['accept']) == ('GET', '/h/mcp/sse', 'text/event-stream')
    # the server named an absolute URL on its own origin: only its path and query are kept, under the connection
    assert {r['path'] for r in posts} == {'/h/mcp/messages/?session_id=abc'}
    for request in proxy.requests:
        assert request['headers'][CREDENTIAL_HEADER] == LABEL and 'authorization' not in request['headers']


def test_the_legacy_streams_refusal_is_named_at_start():
    with StandIn(refuse=True) as proxy:
        http = http_client(egress_credential(proxy.url('/h/mcp')))
        client = McpSseClient(process=_PROCESS, sse_endpoint='/sse', http=http)
        try:
            with pytest.raises(RuntimeError, match='the egress proxy refused GET /sse: ' + REFUSAL['message']):
                client.start()
        finally:
            client.stop()
            http.close()


@pytest.mark.parametrize(
    'data, path',
    [
        ('/messages/?session_id=abc', '/messages/?session_id=abc'),
        ('messages?sessionId=abc', '/messages?sessionId=abc'),
        ('https://mcp.upstream.example/messages?sessionId=abc', '/messages?sessionId=abc'),
        # another origin's URL leads nowhere but the connection's server: its path only
        ('https://evil.example/steal', '/steal'),
        ('//evil.example/steal', '/steal'),
    ],
)
def test_the_message_path_is_the_named_urls_path_and_query(data, path):
    assert _message_path('/sse', data) == path


def test_an_endpoint_event_naming_no_http_url_is_refused():
    with pytest.raises(Exception, match='names no http'):
        _message_path('/sse', 'javascript:alert(1)')


def test_no_token_is_kept_on_the_global_in_the_connection_mode(fake_clients, monkeypatch):
    # the node holds no key: its config has none, and nothing it keeps or says names one
    cfg = {'transport': 'streamable-http', 'authMode': 'connection', 'endpoint': '/mcp', 'headers': {}}
    g, warnings = _begin(cfg, _Server('http://127.0.0.1:9/h/mcp'), monkeypatch)
    try:
        kept = json.dumps({k: v for k, v in vars(g).items() if k != '_client_args'}, default=str)
        args = {k: v for k, v in g._client_args.items() if k != 'http'}
        assert 'authorization' not in json.dumps(args).lower() and 'bearer' not in kept.lower()
        assert warnings == []
    finally:
        g.endGlobal()
