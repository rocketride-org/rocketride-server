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

"""
Minimal MCP stdio client (no external SDK dependency).

Implements the MCP JSON-RPC lifecycle and the two server tool methods we need:
- initialize + notifications/initialized
- tools/list (all pages)
- tools/call

Transport is line-delimited JSON-RPC over stdin/stdout of a child process.
"""

from __future__ import annotations

import io
import json
import subprocess
import threading
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional

from ai.common.child_environment import child_environment
from ai.common.egress_chat import sanitize_provider_message
from hosting import is_shared_host

if TYPE_CHECKING:
    from rocketlib.process import ProcessApi

try:
    from .mcp_schema import input_schema_needs_noop_placeholder, normalize_tool_input_schema
    from .mcp_tools_list import fetch_all_tool_entries
except ImportError:  # pragma: no cover - standalone import (e.g. unit tests)
    from mcp_schema import input_schema_needs_noop_placeholder, normalize_tool_input_schema
    from mcp_tools_list import fetch_all_tool_entries


#: Characters of a stdio server's stderr an error quotes: its end, where a failed server says why. The sanitizer
#: shows no more than this of any text either, so a longer tail would only be cut again.
STDERR_LIMIT = 300

#: Characters of stderr kept before the quote is cut: the quote's own and as many again, so a credential label
#: (``password:``) the final cut would separate from its value is still beside it when the sanitizer reads it
_STDERR_WINDOW = 2 * STDERR_LIMIT

#: What the error says of stderr whose last :data:`_STDERR_WINDOW` characters hold no line break: the line's start,
#: and any label in it, is lost, so none of it is quoted
_STDERR_ONE_LONG_LINE = f'(the end of a line over {_STDERR_WINDOW} characters, not quoted)'

#: What an exited server's error says of its environment: it inherits none of the engine's variables (no
#: ROCKETRIDE_* either), so a variable it needs, a RocketRide server's ROCKETRIDE_URI and key included, is set
#: in this node's own setting. Kept short: the whole error is shown at most STDERR_LIMIT characters long
ENV_SETTING_HINT = (
    "Set any variable it needs in this node's Environment variables "
    '(ROCKETRIDE_URI and ROCKETRIDE_APIKEY for the RocketRide server).'
)


def _exit_message(req_id: Optional[int], err: str, *, sending: bool = False) -> str:
    """
    The error for a server that exited before answering, or before a message could be sent to it: the hint, then
    as much of stderr's end as fits.

    The node shows an error at most :data:`STDERR_LIMIT` characters long, cut at its end (the provider-message
    sanitizer's bound), so stderr is cut here instead, from its start: the end, where a server says why it
    stopped, is what stays.
    """
    when = f'before a message could be sent (id={req_id})' if sending else f'while waiting for response (id={req_id})'
    head = f'MCP server exited {when}. {ENV_SETTING_HINT} stderr: '
    room = STDERR_LIMIT - len(head)
    if len(err) > room:
        tail = err[-(room - 1) :] if room > 1 else ''
        # A word the cut splits is dropped whole, as _stderr_tail does at its own bound
        if tail and not err[-room].isspace():
            parts = tail.split(None, 1)
            tail = parts[1] if len(parts) > 1 else ''
        err = '…' + tail if tail else ''
    return head + err


class McpProtocolError(RuntimeError):
    pass


def _stderr_tail(stream: Any) -> str:  # noqa: ANN401
    """The end of a stdio server's stderr, at most :data:`STDERR_LIMIT` characters, made safe to quote in an error.

    The stream is read to its end in pieces, keeping only the last
    :data:`_STDERR_WINDOW` characters, so a server that wrote megabytes costs
    no more memory than that. The window goes through the shared
    provider-message sanitizer whole, once, so a label and its value stay
    together even across a line break (``password:`` at one line's end, the
    value on the next) or inside a quoted secret that wraps; the sanitizer
    then keeps its end (a server's stderr can echo its configuration, keys
    and endpoints included).
    """
    # Step 1: the window, whatever was read when the stream fails; whether anything came before it
    window, cut = '', False
    try:
        while chunk := stream.read(STDERR_LIMIT):
            joined = window + chunk
            if len(joined) > _STDERR_WINDOW:
                cut = True
                joined = joined[-_STDERR_WINDOW:]
            window = joined
    except Exception:
        pass

    # Step 2: the window's first line may have lost its start, a label with it: dropped whole. With no
    # line break the window is the middle of one line (a quoted secret's tail, say): none of it is quoted
    if cut:
        if '\n' not in window:
            return _STDERR_ONE_LONG_LINE
        window = window.split('\n', 1)[1]

    # Step 3: the whole window made safe at once, every label beside its value across line breaks; its end kept
    return sanitize_provider_message(window, keep_end=True)


#: The longest the client waits on a server's stderr when the server stops answering: an exit while waiting for a
#: response, or a failed send. Its stderr can stay open after it has gone (a process it started inherited it), or
#: while it lives on with its stdin closed; the request holds the client's lock meanwhile
_STDERR_WAIT_S = 2.0


class _StderrReader:
    """
    The one reader of a stdio server's stderr, for the server's whole life: started with it, ended with the stream.

    It keeps the stream's end, about :data:`_STDERR_WINDOW` characters of whole lines, reading a line at a time (a
    line is returned as it arrives; a sized read would wait for that many characters or the end). A blocked read
    holds the stream, and a close waits for it: so nothing else reads the stream or closes it, the reader closes it
    itself once it ends, and every wait on it is bounded (:meth:`tail`). A stream held open by a process the server
    started ends when that process does; the reader is a daemon thread until then.
    """

    def __init__(self, stream: Any, start_thread: Callable[..., Any]) -> None:  # noqa: ANN401
        """
        Start reading.

        Args:
            stream: The server's stderr.
            start_thread: Starts the reader and returns it: the node's ``process.thread``.
        """
        self._stream = stream
        self._lock = threading.Lock()
        self._ended = threading.Event()
        self._lines: List[str] = []
        self._kept = 0
        # The line still arriving: kept apart until its newline (or the stream's end) says where it ends
        self._partial = ''
        start_thread(self._read, name='mcp-stdio-stderr', daemon=True)

    def _read(self) -> None:
        """Read to the stream's end, keeping its last lines; then close it."""
        try:
            while piece := self._stream.readline(STDERR_LIMIT):
                with self._lock:
                    self._take(piece)
        except Exception:
            pass
        finally:
            with self._lock:
                # The stream's end ends its last line, newline or not
                if self._partial:
                    self._keep(self._partial)
                    self._partial = ''
            self._ended.set()
            try:
                self._stream.close()
            except Exception:
                pass

    def _take(self, piece: str) -> None:
        """
        Take one read (a whole line, or up to :data:`STDERR_LIMIT` characters of a longer one).

        A line is kept only once its newline arrives: an unfinished one can stop inside a token, whose head the
        sanitizer would not recognise without the rest, so a quote taken meanwhile leaves it out. A line longer
        than the window replaces every earlier one and keeps only its own end, which the quote then cuts at a line.
        """
        self._partial += piece
        if self._partial.endswith('\n'):
            self._keep(self._partial)
            self._partial = ''
        elif len(self._partial) > 4 * _STDERR_WINDOW:
            self._lines, self._kept = [], 0
            self._partial = self._partial[-2 * _STDERR_WINDOW :]

    def _keep(self, line: str) -> None:
        """Keep ``line``, and as few of the earlier lines as still fill the window."""
        self._lines.append(line)
        self._kept += len(line)
        while len(self._lines) > 1 and self._kept - len(self._lines[0]) > _STDERR_WINDOW:
            self._kept -= len(self._lines.pop(0))

    def tail(self, seconds: float) -> str:
        """
        The stream's end as an error quotes it (:func:`_stderr_tail`), waiting at most ``seconds`` for the stream to end.

        Args:
            seconds: The longest wait.

        Returns:
            What the stream gave by its end, or by the time the wait is up, made safe to quote.
        """
        self._ended.wait(seconds)
        with self._lock:
            text = ''.join(self._lines)
        return _stderr_tail(io.StringIO(text))


@dataclass(frozen=True)
class McpToolDef:
    name: str
    description: str
    inputSchema: Dict[str, Any]
    has_synthesized_noop_arg: bool = False


class McpStdioClient:
    def __init__(
        self,
        *,
        process: ProcessApi,
        command: str,
        args: List[str],
        env: Optional[Dict[str, str]] = None,
        cwd: Optional[str] = None,
        protocol_version: str = '2024-11-05',
        client_name: str = 'RocketRideToolsMcpClient',
        client_version: str = '0.1.0',
        timeout_s: float = 20.0,
    ) -> None:
        """Create an MCP stdio client; ``process`` is the node's ``self.process``, which starts the server."""
        self._process = process
        self._command = command
        self._args = list(args)
        self._env = env
        self._cwd = cwd
        self._timeout_s = float(timeout_s)
        self._protocol_version = protocol_version
        self._client_info = {'name': client_name, 'version': client_version}

        self._proc: subprocess.Popen[str] | None = None  # noqa: TID251 - annotation only; started by self._process.popen
        # The server's stderr reader, started with the server (_server_stderr); None before
        self._stderr: Optional[_StderrReader] = None
        self._next_id = 1
        # One request in flight at a time: responses are matched by id but read
        # line-by-line by whichever thread is receiving, and a foreign id is
        # dropped — so two concurrent requests would starve each other.
        self._request_lock = threading.Lock()

    def start(self) -> None:
        if self._proc is not None:
            raise RuntimeError('MCP stdio client already started')

        # A task that shares the engine's host gets --shared-host (see the
        # hosting module). There, pipelines must not launch processes in the
        # engine's container. The engine also refuses these pipelines before
        # launch; this is the second layer.
        if is_shared_host():
            raise RuntimeError(
                'The stdio MCP transport is not available on RocketRide Cloud. Use streamable-http or sse.'
            )

        # The server inherits nothing else from the engine: the OS basics it needs to
        # start (child_environment, no ROCKETRIDE_* name), then the node's own env
        # setting, which wins (a variable the server needs, AWS_PROFILE or
        # ROCKETRIDE_URI say, goes in that setting)
        env = child_environment(self._env)

        self._proc = self._process.popen(
            [self._command, *self._args],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding='utf-8',
            bufsize=1,
            cwd=self._cwd,
            env=env,
        )
        # Its stderr is drained from the start by its one reader, which also keeps the end an error quotes
        self._stderr = _StderrReader(self._proc.stderr, self._process.thread) if self._proc.stderr else None

        # MCP lifecycle: initialize then notifications/initialized
        init_result = self._request(
            'initialize',
            {
                'protocolVersion': self._protocol_version,
                'capabilities': {'roots': {'listChanged': False}, 'sampling': {}},
                'clientInfo': self._client_info,
            },
        )
        if not isinstance(init_result, dict):
            raise McpProtocolError(f'initialize result expected object, got {type(init_result)}')

        self._notify('notifications/initialized', None)

    def stop(self) -> None:
        proc = self._proc
        self._proc = None
        # The stderr reader closes the stream itself once it ends: a close here would wait for a read a process
        # the server started can hold open, so the client never closes a stream its reader holds
        reader, self._stderr = self._stderr, None
        if proc is None:
            return

        try:
            if proc.stdin:
                try:
                    proc.stdin.close()
                except Exception:
                    pass

            # Give server a moment to exit gracefully
            try:
                proc.wait(timeout=2.0)
                return
            except Exception:
                pass

            try:
                proc.terminate()
            except Exception:
                pass
            try:
                proc.wait(timeout=2.0)
                return
            except Exception:
                pass

            try:
                proc.kill()
            except Exception:
                pass
        finally:
            try:
                if proc.stdout:
                    proc.stdout.close()
            except Exception:
                pass
            try:
                if proc.stderr and reader is None:
                    proc.stderr.close()
            except Exception:
                pass

    def list_tools(self) -> List[McpToolDef]:
        tools = fetch_all_tool_entries(self._request, error_cls=McpProtocolError)

        out: List[McpToolDef] = []
        for t in tools:
            if not isinstance(t, dict):
                continue
            name = t.get('name')
            if not isinstance(name, str) or not name:
                continue
            desc = t.get('description') if isinstance(t.get('description'), str) else ''
            raw = t.get('inputSchema')
            input_schema = raw if isinstance(raw, dict) else None
            schema = normalize_tool_input_schema(input_schema)
            out.append(
                McpToolDef(
                    name=name,
                    description=desc,
                    inputSchema=schema,
                    has_synthesized_noop_arg=input_schema_needs_noop_placeholder(input_schema),
                )
            )
        return out

    def call_tool(self, *, name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        result = self._request('tools/call', {'name': name, 'arguments': arguments or {}})
        if not isinstance(result, dict):
            raise McpProtocolError(f'tools/call result expected object, got {type(result)}')
        return result

    # ------------------------------------------------------------------
    # JSON-RPC internals
    # ------------------------------------------------------------------
    def _notify(self, method: str, params: Any) -> None:  # noqa: ANN401
        msg: Dict[str, Any] = {'jsonrpc': '2.0', 'method': method}
        if params is not None:
            msg['params'] = params
        self._send(msg)

    def _request(self, method: str, params: Any) -> Any:  # noqa: ANN401
        with self._request_lock:
            req_id = self._next_id
            self._next_id += 1
            msg: Dict[str, Any] = {'jsonrpc': '2.0', 'id': req_id, 'method': method}
            if params is not None:
                msg['params'] = params
            self._send(msg)
            return self._recv_response(req_id=req_id)

    def _send(self, msg: Dict[str, Any]) -> None:
        proc = self._proc
        if proc is None or proc.stdin is None:
            raise RuntimeError('MCP stdio client not started')
        line = json.dumps(msg, ensure_ascii=False)
        try:
            proc.stdin.write(line + '\n')
            proc.stdin.flush()
        except OSError:
            # The server closed its stdin, as a server that stopped at start does (a missing variable, before the
            # initialize request is written): the same error as an exit while waiting, its stderr's end and the hint
            raise RuntimeError(_exit_message(msg.get('id'), self._server_stderr(proc), sending=True)) from None

    def _server_stderr(self, proc: Any) -> str:  # noqa: ANN401
        """
        The end of the server's stderr for an error, waiting at most :data:`_STDERR_WAIT_S` for the stream to end.

        Read by the reader the start began; a client handed its process another way gets its reader here, once.
        """
        if self._stderr is None and proc.stderr is not None:
            self._stderr = _StderrReader(proc.stderr, self._process.thread)
        return self._stderr.tail(_STDERR_WAIT_S) if self._stderr is not None else ''

    def _recv_response(self, *, req_id: int) -> Any:  # noqa: ANN401
        proc = self._proc
        if proc is None or proc.stdout is None:
            raise RuntimeError('MCP stdio client not started')

        deadline = time.time() + self._timeout_s

        while True:
            if time.time() > deadline:
                raise TimeoutError(f'MCP request {req_id} timed out waiting for response')

            line = proc.stdout.readline()
            if not line:
                # Process ended or stdout closed: the end of its stderr says why, bounded and sanitized. A server
                # that stops for a missing variable says so in its own words (rocketride_mcp: "Missing required
                # environment variable"), so the setting it goes in is named here, before the quote
                raise RuntimeError(_exit_message(req_id, self._server_stderr(proc)))

            line = line.strip()
            if not line:
                continue

            try:
                msg = json.loads(line)
            except Exception:
                # Ignore non-JSON output.
                continue

            # Ignore notifications / unrelated responses.
            if not isinstance(msg, dict):
                continue
            if msg.get('id') != req_id:
                continue

            if 'error' in msg and isinstance(msg['error'], dict):
                code = msg['error'].get('code')
                message = msg['error'].get('message')
                raise McpProtocolError(f'MCP error (id={req_id}) code={code} message={message}')
            return msg.get('result')
