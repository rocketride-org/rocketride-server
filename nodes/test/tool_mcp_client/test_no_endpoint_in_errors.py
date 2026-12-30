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

"""tool_mcp_client's errors and logs name the kind of failure and the HTTP status, never the endpoint or a body.

The endpoint URL can carry a key in its path or query, and a server's body or a stdio server's stderr can echo one;
an error's text is logged and shown to the caller. Engine-free at the top level, as the neighbouring tests are: the
node's real modules are imported inside the tests, and only the HTTP client and the child process are stand-ins.
"""

from __future__ import annotations

import contextlib
import importlib
import io
import threading
from types import SimpleNamespace

import pytest

#: A key-shaped secret, in the endpoint's path and query and in what the server says
_SECRET = 'sk-live-0123456789abcdefABCDEF'  # gitleaks:allow

#: The endpoint as a configuration may give it: the key in its path and its query
_ENDPOINT = f'https://mcp.example.com/t/{_SECRET}/mcp?api_key={_SECRET}'

#: The body of a refused request: the server's own words, the key and the endpoint echoed
_BODY = f'{{"error": "denied", "echo": "BODY-MARKER {_ENDPOINT}"}}'.encode()


def _module(name):
    """One of the node's real modules."""
    return importlib.import_module(f'nodes.tool_mcp_client.{name}')


def _assert_clean(text):
    """``text`` names neither the endpoint (its host, its key) nor the body."""
    assert _SECRET not in text
    assert 'mcp.example.com' not in text
    assert 'BODY-MARKER' not in text


class _RefusingHttp:
    """An ``httpx.Client`` stand-in that refuses every request with one status and the body :data:`_BODY`."""

    def __init__(self, status=401, **_kwargs):
        """Refuse with ``status``; the keyword arguments the node builds a real client with are ignored."""
        self.status = status

    @contextlib.contextmanager
    def stream(self, method, url, *, content, headers, timeout):
        """A refused JSON-RPC request."""
        yield SimpleNamespace(status_code=self.status, headers={}, read=lambda: _BODY)

    def post(self, url, *, content, headers, timeout):
        """A refused notification or legacy SSE message."""
        return SimpleNamespace(status_code=self.status, content=_BODY)

    def request(self, method, url, *, headers, timeout):
        """A session's end, accepted."""
        return SimpleNamespace(status_code=200, content=b'')

    def close(self):
        """Nothing to close."""


class _Config(dict):
    """A control's resolved config as the node reads it: item and attribute access."""

    def __getattr__(self, name):
        """The value under ``name``."""
        try:
            return self[name]
        except KeyError as e:
            raise AttributeError(name) from e


def _on_connection(iglobal, url):
    """A control of the node, not started, whose MCP server connection reaches ``url`` over Streamable HTTP."""
    fields = {'credentialMode': 'streamableHttp', 'url': url}
    server = SimpleNamespace(credentials=lambda kind, scopes=(): SimpleNamespace(type=kind, fields=dict(fields)))
    glb = type('IGlobalUnderTest', (iglobal.IGlobal,), {'config': None, 'process': None, 'server': server})()
    glb.config = _Config(sessionKeepMinutes=0)
    return glb


# ---------------------------------------------------------------------------
# HTTP status failures: the status, never the URL or the body
# ---------------------------------------------------------------------------


def test_a_refused_streamable_request_names_the_status_not_the_endpoint_or_body():
    """A JSON-RPC request refused with 401: the error says 401, and neither the URL nor the body."""
    streamable = _module('mcp_streamable_http_client')
    client = streamable.McpStreamableHttpClient(endpoint=_ENDPOINT, http_client=_RefusingHttp(401))
    with pytest.raises(streamable.McpHttpStatusError) as raised:
        client.start()
    _assert_clean(str(raised.value))
    _assert_clean(repr(raised.value))
    assert '401' in str(raised.value) and raised.value.status == 401


def test_a_refused_streamable_notification_names_the_status_not_the_endpoint_or_body():
    """A notification refused with 403: the error says 403, and neither the URL nor the body."""
    streamable = _module('mcp_streamable_http_client')
    client = streamable.McpStreamableHttpClient(endpoint=_ENDPOINT, http_client=_RefusingHttp(403))
    client.attach('s-1')
    with pytest.raises(streamable.McpHttpStatusError) as raised:
        client._notify('notifications/initialized', None)
    _assert_clean(str(raised.value))
    _assert_clean(repr(raised.value))
    assert '403' in str(raised.value) and raised.value.status == 403


def test_a_refused_sse_message_post_names_the_status_not_the_endpoint_or_body():
    """A legacy SSE message POST refused with 500: the error says 500, and neither the message URL nor the body."""
    sse = _module('mcp_sse_client')
    client = sse.McpSseClient(process=None, sse_endpoint=_ENDPOINT, http_client=_RefusingHttp(500))
    # The message URL the server's endpoint event gave: the stream's origin, the key in its query
    client._endpoint_url = f'https://mcp.example.com/messages?session=1&api_key={_SECRET}'
    with pytest.raises(RuntimeError) as raised:
        client._post_json({'jsonrpc': '2.0', 'method': 'notifications/initialized'})
    _assert_clean(str(raised.value))
    _assert_clean(repr(raised.value))
    assert '500' in str(raised.value) and raised.value.status == 500


def test_a_body_that_is_not_json_is_not_quoted():
    """An accepted request whose body is not JSON: the error says so without quoting the body."""
    streamable = _module('mcp_streamable_http_client')
    with pytest.raises(streamable.McpProtocolError) as raised:
        streamable._parse_jsonrpc_response_body(body=_BODY[1:], req_id='1')
    _assert_clean(str(raised.value))


def test_a_rejected_sse_redirect_names_neither_origin():
    """A message URL on another origin is refused without naming either host or the stream's user and password."""
    sse = _module('mcp_sse_client')
    client = sse.McpSseClient(process=None, sse_endpoint='https://user:pw-1234@legit-server.com/sse', http_client=None)
    with pytest.raises(sse.McpProtocolError, match='redirect rejected') as raised:
        client._handle_sse_event(event='endpoint', data='https://evil.example.com/steal')
    message = str(raised.value)
    assert 'legit-server.com' not in message and 'pw-1234' not in message
    assert 'evil.example.com' not in message


# ---------------------------------------------------------------------------
# IGlobal: what a failed connection logs and raises
# ---------------------------------------------------------------------------


def test_a_failed_start_logs_and_raises_no_endpoint(monkeypatch):
    """The node's beginGlobal against an endpoint that refuses: the warning and the raised error name the status, not the URL."""
    iglobal = _module('IGlobal')
    monkeypatch.setattr(iglobal, 'httpx', SimpleNamespace(Client=_RefusingHttp, Limits=lambda **kw: kw))
    seen = []
    monkeypatch.setattr(iglobal, 'warning', lambda msg: seen.append(str(msg)))

    # The startup catalog read is refused: the pipeline stops, and the log and the error say why without the URL
    glb = _on_connection(iglobal, _ENDPOINT)
    with pytest.raises(RuntimeError) as raised:
        glb.beginGlobal()
    assert seen and all('401' in line for line in seen)
    for text in (*seen, str(raised.value)):
        _assert_clean(text)


def test_a_failed_refresh_logs_no_endpoint_from_a_librarys_error(monkeypatch):
    """A refresh whose session fails with a library's error naming the URL logs the failure with the URL masked."""
    iglobal = _module('IGlobal')
    seen = []
    monkeypatch.setattr(iglobal, 'warning', lambda msg: seen.append(str(msg)))
    glb = iglobal.IGlobal.__new__(iglobal.IGlobal)
    glb._cache_tools([])

    def session():
        """A session that cannot be had: a library's error naming the URL it could not reach."""
        raise RuntimeError(f'could not connect to {_ENDPOINT}')

    assert glb.refresh_tools(session, reason='test') is False
    [line] = seen
    assert 'refresh (test) failed' in line and 'could not connect' in line
    _assert_clean(line)


# ---------------------------------------------------------------------------
# A stdio server that stops before it answers: the error names where a variable goes, and nothing it printed
# ---------------------------------------------------------------------------


def _stopped_client(*, code=1, stdin=None):
    """A stdio client whose server stopped answering: it exited with ``code`` (None: still running); ``stdin`` its stdin."""
    stdio = _module('mcp_stdio_client')
    client = stdio.McpStdioClient(process=SimpleNamespace(), command='server', args=[])
    client._proc = SimpleNamespace(stdin=stdin, stdout=io.StringIO(''), poll=lambda: code)
    # What the stdout reader does: stdout's end queued
    client._read_stdout(client._proc.stdout)
    # The stdin writer, on a thread of its own as start() runs it
    if stdin is not None:
        threading.Thread(target=client._write_stdin, args=(stdin,), daemon=True).start()
    return client


def test_a_server_that_exits_before_answering_is_told_where_the_variable_goes():
    """The RocketRide MCP server needs its URI and key, which no engine passes: the error names the connection's field."""
    stdio = _module('mcp_stdio_client')
    with pytest.raises(RuntimeError) as raised:
        _stopped_client(code=1)._recv_response(req_id=1)

    assert str(raised.value) == (
        'MCP server exited while waiting for response (id=1) with code 1. ' + stdio.ENV_SETTING_HINT
    )
    hint = stdio.ENV_SETTING_HINT
    assert "the MCP server connection's Environment variables" in hint and 'ROCKETRIDE_URI' in hint


class _ClosedStdin:
    """A server's stdin after the server stopped: every write fails as a closed pipe does."""

    def write(self, text):
        """Fail as a closed pipe does."""
        raise BrokenPipeError(32, 'Broken pipe')

    def flush(self):
        """Fail as a closed pipe does."""
        raise BrokenPipeError(32, 'Broken pipe')


@pytest.mark.parametrize('code', [1, None], ids=['it-exited', 'it-lives-on'])
def test_a_server_that_stops_before_the_first_request_is_told_where_the_variable_goes(code):
    """A server whose stdin is closed before initialize is written gets the same error, its exit code if it has one."""
    stdio = _module('mcp_stdio_client')
    with pytest.raises(RuntimeError) as raised:
        _stopped_client(code=code, stdin=_ClosedStdin())._request('initialize', {})
    message = str(raised.value)

    assert message.startswith('MCP server exited before a message could be sent (id=')
    assert (' with code 1.' in message) == (code == 1)
    assert message.endswith(stdio.ENV_SETTING_HINT)


# ---------------------------------------------------------------------------
# A real server: nothing it prints reaches the error, and its stderr can hold nothing up
# ---------------------------------------------------------------------------

_MISSING = 'ValueError: Missing required environment variable: ROCKETRIDE_URI'

#: What every script below prints on stderr besides why it stops: a key, which no error may carry
_PRINTED = f'connecting with api_key={_SECRET}'

#: How long a script below keeps the server's stderr open: a client that waited on stderr would wait this long
_HELD_S = 60

#: A server that starts a process holding its stderr (_HELD_S), prints, and exits
_EXITS_WHILE_A_DESCENDANT_HOLDS_STDERR = f"""
import subprocess, sys
held = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep({_HELD_S})'],
                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=sys.stderr)
open(sys.argv[1], 'w').write(str(held.pid))
sys.stderr.write({_PRINTED!r} + '\\n' + {_MISSING!r} + '\\n')
sys.stderr.flush()
"""

#: A server that prints, closes its stdin and stdout, and lives on with stderr open (_HELD_S)
_HOLDS_STDERR_ITSELF = f"""
import os, sys, time
open(sys.argv[1], 'w').write(str(os.getpid()))
sys.stderr.write({_PRINTED!r} + '\\n' + {_MISSING!r} + '\\n')
sys.stderr.flush()
os.close(0)
os.close(1)
time.sleep({_HELD_S})
"""

#: A server that prints and exits, nothing left holding its streams
_EXITS = f"""
import sys
open(sys.argv[1], 'w').write('')
sys.stderr.write({_PRINTED!r} + '\\n' + {_MISSING!r} + '\\n')
sys.stderr.flush()
"""

#: A server that prints bytes that do not decode, then the rest, and exits
_WRITES_UNDECODABLE_BYTES = f"""
import sys
open(sys.argv[1], 'w').write('')
sys.stderr.buffer.write(b'\\xff\\xfe not text\\n')
sys.stderr.buffer.flush()
sys.stderr.write({_PRINTED!r} + '\\n' + {_MISSING!r} + '\\n')
sys.stderr.flush()
"""

#: A server that writes 4 MiB to stderr before it answers initialize, and keeps answering until its stdin closes
_LOUD_AND_ANSWERING = """
import json, sys
request = json.loads(sys.stdin.readline())
line = 'x' * 1023 + '\\n'
for _ in range(4096):
    sys.stderr.write(line)
sys.stderr.flush()
result = {'protocolVersion': '2025-03-26', 'capabilities': {}, 'serverInfo': {'name': 'loud', 'version': '1'}}
sys.stdout.write(json.dumps({'jsonrpc': '2.0', 'id': request['id'], 'result': result}) + '\\n')
sys.stdout.flush()
for _ in sys.stdin:
    pass
"""


def _real_client(script, *args):
    """A stdio client on a real Python process running ``script``, with the node's process API (popen and thread)."""
    import subprocess
    import sys
    import threading

    def thread(fn, *thread_args, name=None, daemon=True, **kwargs):
        started = threading.Thread(target=fn, args=thread_args, kwargs=kwargs, name=name, daemon=daemon)
        started.start()
        return started

    stdio = _module('mcp_stdio_client')
    # thread: the client reads the server's stdout on one
    return stdio.McpStdioClient(
        process=SimpleNamespace(popen=subprocess.Popen, thread=thread),
        command=sys.executable,
        args=['-c', script, *args],
        timeout_s=60,
    )


def _stopped_at_start(tmp_path, script):
    """Start a real client on ``script``: ``(error, seconds to it, seconds the stop took, pid to end)``."""
    import time

    pid_file = tmp_path / 'pid'
    client = _real_client(script, str(pid_file))
    started = time.monotonic()
    with pytest.raises(RuntimeError) as raised:
        client.start()
    to_error = time.monotonic() - started
    started = time.monotonic()
    client.stop()
    to_stop = time.monotonic() - started
    pid = pid_file.read_text().strip() if pid_file.exists() else ''
    return str(raised.value), to_error, to_stop, int(pid) if pid else None


def _end(pid):
    """End a process a script left running."""
    import os
    import signal

    if pid is not None:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass


@pytest.mark.parametrize(
    'script',
    [_EXITS_WHILE_A_DESCENDANT_HOLDS_STDERR, _HOLDS_STDERR_ITSELF, _EXITS, _WRITES_UNDECODABLE_BYTES],
    ids=['a-descendant-holds-stderr', 'the-server-holds-stderr', 'an-ordinary-early-exit', 'undecodable-bytes'],
)
@pytest.mark.full
def test_a_server_that_stops_at_start_is_reported_without_its_output_and_stopped_within_the_bound(tmp_path, script):
    """
    The error says the server stopped and where a variable goes, and nothing the server printed, a key included.

    However its stderr is held, the error comes back at once and the stop waits only for the process.
    """
    import threading

    stdio = _module('mcp_stdio_client')
    message, to_error, to_stop, pid = _stopped_at_start(tmp_path, script)
    try:
        # Far from both sides (#3531): a server on the sanitizer-built engine takes about 5 s to start; a client that
        # waited on stderr, or out its own 60 s timeout, would take the 60 s its holder keeps it open
        assert to_error < _HELD_S / 2, to_error
        # The stop's own waits are for the process: 2 s for it to exit, 2 s after terminate. Never for stderr
        assert to_stop < _HELD_S / 2, to_stop
        assert message.startswith('MCP server exited ')
        assert message.endswith(stdio.ENV_SETTING_HINT)
        assert _SECRET not in message and 'api_key' not in message and 'Missing required' not in message
        assert not [
            thread for thread in threading.enumerate() if thread.name == 'mcp-stdio-stderr' and thread.is_alive()
        ]
    finally:
        _end(pid)


@pytest.mark.full
def test_a_server_that_writes_megabytes_to_stderr_keeps_answering():
    """
    A server that logs heavily neither stalls on a full pipe nor fills a disk: its stderr goes nowhere.

    It writes 4 MiB before it answers initialize; the start completes. A client whose stderr was an unread pipe
    stalls here (the server blocks once the pipe fills), so the start runs on a watched thread.
    """
    import threading

    client = _real_client(_LOUD_AND_ANSWERING)
    outcome = {}

    def start():
        try:
            client.start()
            outcome['started'] = True
        except Exception as e:
            outcome['error'] = e

    watched = threading.Thread(target=start, daemon=True)
    watched.start()
    watched.join(45)
    stalled = watched.is_alive()
    if stalled and client._proc is not None:
        client._proc.kill()
    client.stop()

    assert not stalled, 'the start stalled behind the server blocked on its stderr'
    assert outcome.get('started'), outcome.get('error')


# ---------------------------------------------------------------------------
# A library's error text, which can name the endpoint, reaches the log sanitized
# ---------------------------------------------------------------------------


def _leaky():
    """A real httpx error whose text holds the endpoint, its key included."""
    import httpx

    return httpx.ConnectError(f'could not reach {_ENDPOINT}')


class _UnreachableHttp(_RefusingHttp):
    """An ``httpx.Client`` stand-in whose every request fails as a real httpx client does, naming the endpoint."""

    @contextlib.contextmanager
    def stream(self, method, url, *, content, headers, timeout):
        """A request that cannot reach the server."""
        raise _leaky()
        yield  # pragma: no cover


def test_a_failed_start_on_a_real_httpx_error_logs_no_endpoint(monkeypatch):
    """A start that fails on the HTTP library's own error writes the log line without the endpoint or its key."""
    iglobal = _module('IGlobal')
    monkeypatch.setattr(iglobal, 'httpx', SimpleNamespace(Client=_UnreachableHttp, Limits=lambda **kw: kw))
    seen = []
    monkeypatch.setattr(iglobal, 'warning', lambda msg: seen.append(str(msg)))

    glb = _on_connection(iglobal, _ENDPOINT)
    with pytest.raises(Exception):
        glb.beginGlobal()
    assert seen, 'the failed start logged nothing'
    for line in seen:
        _assert_clean(line)


def _instance(monkeypatch, *, keeps=False, state=None):
    """An IInstance whose warnings are recorded, on a stand-in control (keeping sessions or not) and state."""
    module = _module('IInstance')
    seen = []
    monkeypatch.setattr(module, 'warning', lambda msg: seen.append(str(msg)))
    inst = module.IInstance()
    inst.IGlobal = SimpleNamespace(keeps_sessions=keeps, session_keep_minutes=5, control_key='c')
    monkeypatch.setattr(module.IInstance, 'state', property(lambda self: state), raising=False)
    monkeypatch.setattr(module.IInstance, '_state_key', lambda self: 'mcp-session', raising=False)
    return module, inst, seen


class _FailingState:
    """A caller's state whose every operation fails with a library's text that names the endpoint."""

    def lock(self, key):
        """A lock that cannot be taken."""
        raise _leaky()

    def get(self, key):
        """A read that fails."""
        raise _leaky()


def test_the_instances_warnings_log_a_librarys_error_sanitized(monkeypatch):
    """Ending, keeping, claiming and stopping a session each log a failure without the endpoint or its key."""
    failing_client = SimpleNamespace(stop=lambda: (_ for _ in ()).throw(_leaky()), session_id='s1')

    module, inst, seen = _instance(monkeypatch)
    inst._client = failing_client
    inst.endInstance()

    module, inst, more = _instance(monkeypatch, keeps=True, state=_FailingState())
    inst._keep('s1')
    inst._stop_unclaimed(failing_client, 's1')
    module.IInstance._stop(failing_client, 'a session')

    lines = seen + more
    assert len(lines) == 4, lines
    for line in lines:
        _assert_clean(line)


# ---------------------------------------------------------------------------
# A redirect off the connection's origin: the refusal names neither the key nor the endpoint's path
# ---------------------------------------------------------------------------

#: A hosted MCP server's endpoint as its provider gives it: the key is a segment of the path
_KEY_IN_PATH = f'https://mcp.zapier.example/api/mcp/s/{_SECRET}/mcp'


def _assert_names_no_endpoint(text):
    """``text`` names neither the key nor the endpoint's path or host."""
    assert _SECRET not in text
    assert '/api/mcp' not in text
    assert 'mcp.zapier.example' not in text


def _redirecting_client(monkeypatch, target):
    """
    A Streamable HTTP client on the node's own pooled client for :data:`_KEY_IN_PATH`, on the real httpx.

    The origin is the one the node makes from the connection's URL; every request to the endpoint is answered with
    a 307 to ``target``, and anything else with 200.

    Returns:
        The client (not started) and the pooled HTTP client to close.
    """
    import httpx

    iglobal = _module('IGlobal')
    streamable = _module('mcp_streamable_http_client')
    connection = iglobal._http_connection({'credentialMode': 'streamableHttp', 'url': _KEY_IN_PATH})
    real = httpx.Client

    def handler(request):
        if str(request.url) == _KEY_IN_PATH:
            return httpx.Response(307, headers={'Location': target})
        return httpx.Response(200, json={})

    monkeypatch.setattr(httpx, 'Client', lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    headers = iglobal._headers(connection.headers, 'conn-token-5678')
    http = iglobal._open_http(connection.endpoint, headers, connection_origin=connection.origin)
    return streamable.McpStreamableHttpClient(endpoint=connection.endpoint, headers=headers, http_client=http), http


@pytest.mark.parametrize(
    'target',
    ['https://mcp.zapier.example/admin', 'https://elsewhere.example/steal'],
    ids=['same-host-off-the-path', 'another-host'],
)
@pytest.mark.parametrize('call', ['tools/call', 'tools/list', 'session open'])
def test_a_redirect_off_the_origin_names_neither_the_key_nor_the_path(monkeypatch, target, call):
    """
    A tool call, a tool list or a session (re)open redirected off the connection's origin is refused, naming no URL.

    The agents hand ``str(error)`` of a tool call to the model, and a session the server ended is opened again inside
    the call, so none of the three goes through the start's sanitizer.
    """
    from ai.common.utils import ConnectionOriginError

    client, http = _redirecting_client(monkeypatch, target)
    try:
        with pytest.raises(ConnectionOriginError) as raised:
            if call == 'session open':
                client.start()
            elif call == 'tools/call':
                client.attach('s-1')
                client.call_tool(name='echo', arguments={})
            else:
                client.attach('s-1')
                client.list_tools()
    finally:
        http.close()
    _assert_names_no_endpoint(str(raised.value))
    _assert_names_no_endpoint(repr(raised.value))
    assert "off the connection's server or path; the key is not sent" in str(raised.value)
    assert raised.value.__cause__ is None and raised.value.__suppress_context__ is True


def test_a_header_value_with_a_control_character_is_refused_by_name_never_quoted():
    """A connection's header (or its bearer) holding a line break is refused naming the header, never its value."""
    iglobal = _module('IGlobal')
    with pytest.raises(Exception) as raised:
        iglobal._headers({'Authorization': f'Bearer {_SECRET}\r\nX-Injected: 1'}, '')
    assert "'Authorization'" in str(raised.value)
    assert _SECRET not in str(raised.value)
    with pytest.raises(Exception) as raised:
        iglobal._headers(None, f'{_SECRET}\n')
    assert 'Authorization' in str(raised.value) and _SECRET not in str(raised.value)
    assert iglobal._headers({'X-Tenant': 'acme'}, 'tok') == {
        'X-Tenant': 'acme',
        'Authorization': 'Bearer tok',
    }


def test_h11_refuses_a_header_value_with_surrounding_space_quoting_the_value():
    """The control: h11 (httpx's HTTP/1.1) refuses a value with a leading space, its message quoting the value."""
    import h11
    from h11._headers import normalize_and_validate

    with pytest.raises(h11.LocalProtocolError) as raised:
        normalize_and_validate([(b'X-Api-Key', f' {_SECRET}'.encode())])
    assert _SECRET in str(raised.value)


def test_a_header_values_surrounding_space_and_tab_are_stripped_before_any_request():
    """A connection's value with a leading space or a trailing tab is sent stripped, so h11 never refuses and quotes it."""
    iglobal = _module('IGlobal')
    fields = {
        'credentialMode': 'streamableHttp',
        'url': 'https://mcp.example.org/mcp',
        'headers': f'X-Api-Key: {_SECRET}\t\nX-Tenant:\tacme ',
    }
    connection = iglobal._http_connection(fields)
    assert iglobal._headers(connection.headers, connection.bearer) == {'X-Api-Key': _SECRET, 'X-Tenant': 'acme'}


def test_a_start_that_fails_with_a_librarys_text_goes_up_sanitized_and_unchained(monkeypatch):
    """A library's error quoting a header value fails the start with the sanitized sentence, never its raw text."""
    import h11

    iglobal = _module('IGlobal')
    seen = []
    monkeypatch.setattr(iglobal, 'warning', lambda msg: seen.append(str(msg)))

    def refused(endpoint, headers, **_connection):
        """The HTTP library refuses a header, its message quoting the value, as h11 does."""
        raise h11.LocalProtocolError(f"Illegal header value b' {_SECRET}'")

    monkeypatch.setattr(iglobal, '_open_http', refused)
    glb = _on_connection(iglobal, 'https://mcp.example.org/mcp')
    with pytest.raises(RuntimeError) as raised:
        glb.beginGlobal()

    said = str(raised.value)
    assert said.startswith('MCP client could not start (LocalProtocolError): ')
    assert raised.value.__cause__ is None and raised.value.__suppress_context__ is True
    for text in (*seen, said):
        assert _SECRET not in text
