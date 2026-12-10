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
    glb = type('IGlobalUnderTest', (iglobal.IGlobal,), {'config': None, 'process': None})()
    glb.config = _Config(transport='streamable-http', endpoint=_ENDPOINT, sessionKeepMinutes=0)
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
# A stdio server's stderr: its end, bounded and sanitized
# ---------------------------------------------------------------------------


def _client_on(stderr, *, alive=False, stdin=None):
    """
    A stdio client whose server wrote ``stderr`` (text, or bytes as written) to its stderr file: ``(client, path)``.

    The server has exited unless ``alive``; ``stdin`` is its stdin (None when the case never sends).
    """
    import os
    import tempfile

    stdio = _module('mcp_stdio_client')
    client = stdio.McpStdioClient(process=SimpleNamespace(), command='server', args=[])
    fd, path = tempfile.mkstemp(prefix='rr-mcp-test-', suffix='.stderr')
    with os.fdopen(fd, 'wb') as written:
        written.write(stderr.encode('utf-8') if isinstance(stderr, str) else stderr)
    client._stderr_path = path
    client._proc = SimpleNamespace(stdin=stdin, stdout=io.StringIO(''), poll=(lambda: None) if alive else (lambda: 1))
    return client, path


def _removed(path):
    """Remove a case's stderr file."""
    import os

    try:
        os.remove(path)
    except OSError:
        pass


def _exited_with(stderr):
    """The error a stdio client raises when its server exits with ``stderr`` before answering."""
    client, path = _client_on(stderr)
    try:
        with pytest.raises(RuntimeError) as raised:
            client._recv_response(req_id=1)
    finally:
        _removed(path)
    return str(raised.value)


def test_a_long_stderr_is_cut_to_its_end_and_its_key_masked():
    """A stdio server that wrote far more than the bound: the error quotes its end only, the key there masked."""
    stdio = _module('mcp_stdio_client')
    stderr = 'HEAD-MARKER started\n' + 'loading plugin\n' * 400 + f'RuntimeError: bad config api_key={_SECRET}\n'
    message = _exited_with(stderr)

    # Only the end is quoted, where the server says why; the key in it is masked
    assert 'HEAD-MARKER' not in message
    assert 'bad config' in message
    assert _SECRET not in message and 'sk-live' not in message
    quoted = message.split('stderr: ', 1)[1]
    assert len(quoted) <= stdio.STDERR_LIMIT


def test_a_word_the_stderr_bound_cuts_is_dropped_whole():
    """A token the bound cuts in two is not quoted in part, where the sanitizer could no longer recognise it."""
    stdio = _module('mcp_stdio_client')
    # A 40-character token with no telling prefix: whole, the sanitizer masks it; its last 20 characters alone it
    # would not. The bound falls 20 characters before the token's end.
    token = 'Zq9X' * 10
    rest = ('step failed; ' * 30)[: stdio.STDERR_LIMIT - 21]
    message = _exited_with('HEAD ' + token + ' ' + rest)
    assert token[-20:] not in message
    assert 'step failed' in message


@pytest.mark.parametrize(
    'stderr',
    [
        # The label sits just before the quote's start: a cut before sanitizing would keep the value, unlabelled
        'password: hunter2\n' + 'loading\n' * 36 + 'done',
        # A short message, whole
        'password: hunter2',
        # The label ends one line and its value starts the next: read together, not line by line
        'loading\n' * 10 + 'password:\nhunter2\n' + 'done',
        # A quoted secret that wraps onto the next line: both halves are inside the quote
        'token: "hunter2 and\nhunter2 again"\n' + 'done',
    ],
    ids=['label-before-the-cut', 'short', 'value-on-the-next-line', 'quoted-secret-that-wraps'],
)
def test_a_password_in_stderr_stays_masked_wherever_the_quote_starts(stderr):
    """A credential label and its value are sanitized together before the quote is cut to its bound."""
    stdio = _module('mcp_stdio_client')
    message = _exited_with(stderr)
    assert 'hunter2' not in message
    assert len(message.split('stderr: ', 1)[1]) <= stdio.STDERR_LIMIT


def test_one_long_line_is_masked_whole_before_it_is_cut():
    """A line longer than the quote (a quoted secret, say) is masked with its label in view, then its end quoted."""
    stdio = _module('mcp_stdio_client')
    stderr = 'password: "' + 'hunter2 ' * 100 + '" done'
    message = _exited_with(stderr)

    assert 'hunter2' not in message
    assert len(message.split('stderr: ', 1)[1]) <= stdio.STDERR_LIMIT


def test_a_read_that_began_inside_a_line_with_no_line_break_is_not_quoted():
    """A file whose last bytes read are one line's middle: the line's start, a label perhaps, is lost, so none of it."""
    stdio = _module('mcp_stdio_client')
    stderr = 'password: "' + 'hunter2 ' * 400 + '" done'
    message = _exited_with(stderr)

    assert 'hunter2' not in message
    assert message.split('stderr: ', 1)[1] == stdio._STDERR_ONE_LONG_LINE


@pytest.mark.parametrize(
    'stderr',
    [
        # Windows line ends: decoded as they are, they doubled the text's length and pushed the label out
        b'password:\r\nhunter2\r\n' + b'\r\n' * 290 + b'done',
        # Bare carriage returns, as some old tools end a line
        b'password:\rhunter2\r' + b'\r' * 590 + b'done',
        # Plain line ends, the label just outside the 600 characters a cut once kept: masked first, it stays beside
        # its value whatever is cut after
        b'password:\nhunter2\n' + b'\n' * 590 + b'done',
    ],
    ids=['crlf', 'bare-cr', 'label-outside-the-old-window'],
)
def test_a_label_and_its_value_are_masked_together_however_lines_end_and_wherever_a_cut_falls(stderr):
    """A label on one line and its value on the next stay together for the sanitizer: no line end or cut parts them."""
    message = _exited_with(stderr)

    assert 'hunter2' not in message


def test_a_server_that_stops_for_a_missing_variable_is_told_where_the_variable_goes():
    """The RocketRide MCP server needs its URI and key, which no engine passes: the error names the node's setting."""
    message = _exited_with('ValueError: Missing required environment variable: ROCKETRIDE_URI\n')
    hint, quoted = message.split('stderr: ', 1)

    assert "this node's Environment variables" in hint and 'ROCKETRIDE_URI' in hint
    assert 'Missing required environment variable: ROCKETRIDE_URI' in quoted


def test_the_error_the_node_shows_keeps_the_end_of_stderr_beside_the_hint():
    """The node shows an error at most 300 characters long: the hint is in it and stderr's end, where the cause is."""
    from ai.common.egress_chat import sanitize_provider_message

    stdio = _module('mcp_stdio_client')
    stderr = 'loading plugin\n' * 40 + 'ValueError: Missing required environment variable: ROCKETRIDE_URI\n'
    message = _exited_with(stderr)
    shown = sanitize_provider_message(message)

    assert len(message) <= stdio.STDERR_LIMIT
    assert "this node's Environment variables" in shown
    assert shown.rstrip().endswith('Missing required environment variable: ROCKETRIDE_URI')


def test_bytes_that_do_not_decode_are_quoted_replaced_and_the_rest_whole():
    """Stderr is decoded only when an error quotes it, with replacement: a bad byte stops nothing and hides nothing."""
    message = _exited_with(b'\xff\xfe not text\nValueError: Missing required environment variable: ROCKETRIDE_URI\n')

    assert message.rstrip().endswith('Missing required environment variable: ROCKETRIDE_URI')


class _ClosedStdin:
    """A server's stdin after the server stopped: every write fails as a closed pipe does."""

    def write(self, text):
        """Fail as a closed pipe does."""
        raise BrokenPipeError(32, 'Broken pipe')

    def flush(self):
        """Fail as a closed pipe does."""
        raise BrokenPipeError(32, 'Broken pipe')


@pytest.mark.parametrize('alive', [False, True], ids=['it-exited', 'it-lives-on'])
def test_a_server_that_stops_before_the_first_request_is_told_where_the_variable_goes(alive):
    """
    A server whose stdin is closed before initialize is written gets the same error, at once: the setting named and
    stderr's end quoted, whether it exited or lives on holding its stderr.
    """
    import time

    stdio = _module('mcp_stdio_client')
    client, path = _client_on(
        'ValueError: Missing required environment variable: ROCKETRIDE_URI\n', alive=alive, stdin=_ClosedStdin()
    )
    started = time.monotonic()
    try:
        with pytest.raises(RuntimeError) as raised:
            client._request('initialize', {})
        took = time.monotonic() - started
    finally:
        _removed(path)
    message = str(raised.value)

    assert took < 1.0, took
    assert message.startswith('MCP server exited before a message could be sent (id=')
    assert "this node's Environment variables" in message and 'ROCKETRIDE_URI' in message
    assert message.rstrip().endswith('Missing required environment variable: ROCKETRIDE_URI')
    assert len(message) <= stdio.STDERR_LIMIT


def test_a_line_still_arriving_is_not_quoted_while_the_server_runs():
    """
    A running server's unfinished last line can stop inside a token: it is left out, the whole lines before it kept.

    The 40-character token is masked whole; its first ten characters alone would not be.
    """
    token = 'Zq9X' * 10
    unfinished = 'loading ' * 36 + 'x ' + token[:10]
    client, path = _client_on('server started\n' + unfinished, alive=True)
    try:
        quoted = _module('mcp_stdio_client')._stderr_file_tail(path, alive=True)
    finally:
        _removed(path)

    assert token[:10] not in quoted
    assert 'server started' in quoted


# ---------------------------------------------------------------------------
# A real server that stops at start: the error and the stop are bounded however its stderr is held
# ---------------------------------------------------------------------------

_MISSING = 'ValueError: Missing required environment variable: ROCKETRIDE_URI'

#: A server that starts a process holding its stderr (30 s), writes why it stops, and exits
_EXITS_WHILE_A_DESCENDANT_HOLDS_STDERR = f"""
import subprocess, sys
held = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'],
                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=sys.stderr)
open(sys.argv[1], 'w').write(str(held.pid))
sys.stderr.write({_MISSING!r} + '\\n')
sys.stderr.flush()
"""

#: A server that writes why it stops, closes its stdin and stdout, and lives on with stderr open (30 s)
_HOLDS_STDERR_ITSELF = f"""
import os, sys, time
open(sys.argv[1], 'w').write(str(os.getpid()))
sys.stderr.write({_MISSING!r} + '\\n')
sys.stderr.flush()
os.close(0)
os.close(1)
time.sleep(30)
"""

#: A server that writes why it stops and exits, nothing left holding its streams
_EXITS = f"""
import sys
open(sys.argv[1], 'w').write('')
sys.stderr.write({_MISSING!r} + '\\n')
sys.stderr.flush()
"""

#: A server that writes bytes that do not decode, then why it stops, and exits
_WRITES_UNDECODABLE_BYTES = f"""
import sys
open(sys.argv[1], 'w').write('')
sys.stderr.buffer.write(b'\\xff\\xfe not text\\n')
sys.stderr.buffer.flush()
sys.stderr.write({_MISSING!r} + '\\n')
sys.stderr.flush()
"""


def _stopped_at_start(tmp_path, script):
    """
    Start a real stdio client on ``script``: ``(error, seconds to it, seconds the stop took, pid to end, stderr file)``.

    The pid file names a process the script leaves running (empty when it leaves none), for the caller to end. The
    stderr file is the client's, as it was before the stop (None for a client that keeps none).
    """
    import subprocess
    import sys
    import time

    import threading

    def thread(fn, *args, name=None, daemon=True, **kwargs):
        started = threading.Thread(target=fn, args=args, kwargs=kwargs, name=name, daemon=daemon)
        started.start()
        return started

    stdio = _module('mcp_stdio_client')
    pid_file = tmp_path / 'pid'
    # The node's process API as it is: popen, and thread, which this client no longer uses (a client from before,
    # which read stderr on a thread, is measured by these cases rather than refused for a missing method)
    client = stdio.McpStdioClient(
        process=SimpleNamespace(popen=subprocess.Popen, thread=thread),
        command=sys.executable,
        args=['-c', script, str(pid_file)],
        timeout_s=30,
    )
    started = time.monotonic()
    with pytest.raises(RuntimeError) as raised:
        client.start()
    to_error = time.monotonic() - started
    stderr_file = getattr(client, '_stderr_path', None)
    started = time.monotonic()
    client.stop()
    to_stop = time.monotonic() - started
    pid = pid_file.read_text().strip() if pid_file.exists() else ''
    return str(raised.value), to_error, to_stop, int(pid) if pid else None, stderr_file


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
def test_a_server_that_stops_at_start_is_reported_and_stopped_within_the_bound(tmp_path, script):
    """
    However the server's stderr is held, and whatever bytes it holds, its error comes back at once, its last line
    quoted, and the stop that follows waits only for the process and leaves no reader behind.
    """
    import os
    import threading

    message, to_error, to_stop, pid, stderr_file = _stopped_at_start(tmp_path, script)
    try:
        # A process start and the error, with nothing waited on; a literal, so a client from before (which waited
        # for the stream to end, 30 s here) is measured, not refused on a setting it does not have
        assert to_error < 5.0, to_error
        # The stop's own waits are for the process: 2 s for it to exit, 2 s after terminate. Never for stderr
        assert to_stop < 5.0, to_stop
        assert message.startswith('MCP server exited ')
        assert "this node's Environment variables" in message
        assert message.rstrip().endswith(_MISSING)
        # Nothing reads the server's stderr in the background, so nothing outlives the stop
        assert not [
            thread for thread in threading.enumerate() if thread.name == 'mcp-stdio-stderr' and thread.is_alive()
        ]
        # The stderr file goes with the stop, unless a process the server started still holds it on Windows
        if script in (_EXITS, _WRITES_UNDECODABLE_BYTES):
            assert stderr_file is None or not os.path.exists(stderr_file)
    finally:
        _end(pid)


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

    glb = type('IGlobalUnderTest', (iglobal.IGlobal,), {'config': None, 'process': None})()
    glb.config = _Config(transport='streamable-http', endpoint=_ENDPOINT, sessionKeepMinutes=0)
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


def test_a_header_value_with_a_control_character_is_refused_by_name_never_quoted():
    """A configured header (or the bearer) holding a line break is refused naming the header, never its value."""
    iglobal = _module('IGlobal')
    with pytest.raises(Exception) as raised:
        iglobal._headers({'headers': {'Authorization': f'Bearer {_SECRET}\r\nX-Injected: 1'}}, '')
    assert "'Authorization'" in str(raised.value)
    assert _SECRET not in str(raised.value)
    with pytest.raises(Exception) as raised:
        iglobal._headers({'headers': {}}, f'{_SECRET}\n')
    assert 'Authorization' in str(raised.value) and _SECRET not in str(raised.value)
    assert iglobal._headers({'headers': {'X-Tenant': 'acme'}}, 'tok') == {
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
    """A configured value with a leading space or a trailing tab is sent stripped, so h11 never refuses and quotes it."""
    iglobal = _module('IGlobal')
    assert iglobal._headers({'headers': {'X-Api-Key': f' {_SECRET}\t', 'X-Tenant': '\tacme '}}, '') == {
        'X-Api-Key': _SECRET,
        'X-Tenant': 'acme',
    }


def test_a_start_that_fails_with_a_librarys_text_goes_up_sanitized_and_unchained(monkeypatch):
    """A library's error quoting a header value fails the start with the sanitized sentence, never its raw text."""
    import h11

    iglobal = _module('IGlobal')
    seen = []
    monkeypatch.setattr(iglobal, 'warning', lambda msg: seen.append(str(msg)))

    def refused(endpoint, headers):
        """The HTTP library refuses a header, its message quoting the value, as h11 does."""
        raise h11.LocalProtocolError(f"Illegal header value b' {_SECRET}'")

    monkeypatch.setattr(iglobal, '_open_http', refused)
    glb = type('IGlobalUnderTest', (iglobal.IGlobal,), {'config': None, 'process': None})()
    glb.config = _Config(transport='streamable-http', endpoint='https://mcp.example.org/mcp', sessionKeepMinutes=0)
    with pytest.raises(RuntimeError) as raised:
        glb.beginGlobal()

    said = str(raised.value)
    assert said.startswith('MCP client could not start (LocalProtocolError): ')
    assert raised.value.__cause__ is None and raised.value.__suppress_context__ is True
    for text in (*seen, said):
        assert _SECRET not in text
