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

Engine-free at the top level: the node is imported inside the test, and the HTTP client is a stand-in that answers
as an MCP server would, so nothing reaches the network.
"""

from __future__ import annotations

import contextlib
import json
from types import SimpleNamespace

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


def test_one_http_client_serves_every_session_and_endglobal_closes_it(monkeypatch):
    import importlib

    iglobal = importlib.import_module('nodes.tool_mcp_client.IGlobal')
    iinstance = importlib.import_module('nodes.tool_mcp_client.IInstance')

    # The node builds its HTTP client from this stand-in, never a real one
    _Client.built = []
    monkeypatch.setattr(iglobal, 'httpx', SimpleNamespace(Client=_Client, Limits=lambda **kw: kw))

    # Start the caller: one client, reading nothing from the environment, its connections unlimited so an open
    # stream never makes a request wait; the startup catalog read is its first session
    glb = type('IGlobalUnderTest', (iglobal.IGlobal,), {'config': None, 'process': None})()
    glb.config = _Config(transport='streamable-http', endpoint='https://mcp.example.com/mcp', sessionKeepMinutes=0)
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
