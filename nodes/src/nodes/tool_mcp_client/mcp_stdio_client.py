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

import json
import queue
import subprocess
import threading
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Dict, List, Optional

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

#: Unread stdout lines the pipe reader keeps for the waiting call
_MAX_QUEUED_LINES = 1000


class McpProtocolError(RuntimeError):
    pass


class _StderrWindow:
    """The end of a stdio server's stderr, read as it comes, quoted at most :data:`STDERR_LIMIT` characters.

    The stream is read in pieces, keeping only the last :data:`_STDERR_WINDOW`
    characters, so a server that wrote megabytes costs no more memory than
    that. The window goes through the shared provider-message sanitizer whole,
    once, so a label and its value stay together even across a line break
    (``password:`` at one line's end, the value on the next) or inside a
    quoted secret that wraps; the sanitizer then keeps its end (a server's
    stderr can echo its configuration, keys and endpoints included).
    """

    def __init__(self) -> None:
        # The window and whether anything came before it, swapped as one value for the quoting thread
        self._seen: tuple[str, bool] = ('', False)

    def read(self, stream: Any) -> None:  # noqa: ANN401
        """Step 1: read ``stream`` to its end (or until it fails), keeping the window."""
        try:
            while chunk := stream.read(STDERR_LIMIT):
                window, cut = self._seen
                joined = window + chunk
                if len(joined) > _STDERR_WINDOW:
                    cut = True
                    joined = joined[-_STDERR_WINDOW:]
                self._seen = (joined, cut)
        except Exception:
            pass

    def quote(self) -> str:
        """The window read so far, made safe to quote in an error."""
        window, cut = self._seen

        # Step 2: the window's first line may have lost its start, a label with it: dropped whole. With no
        # line break the window is the middle of one line (a quoted secret's tail, say): none of it is quoted
        if cut:
            if '\n' not in window:
                return _STDERR_ONE_LONG_LINE
            window = window.split('\n', 1)[1]

        # Step 3: the whole window made safe at once, every label beside its value across line breaks; its end kept
        return sanitize_provider_message(window, keep_end=True)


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
        self._next_id = 1
        # One request in flight at a time: responses are matched by id but read
        # line-by-line by whichever thread is receiving, and a foreign id is
        # dropped — so two concurrent requests would starve each other.
        self._request_lock = threading.Lock()
        # Fed by the pipe readers: stdout lines (None at EOF) and the end of stderr
        self._stdout_lines: 'queue.Queue[Optional[str]]' = queue.Queue(maxsize=_MAX_QUEUED_LINES)
        self._stderr = _StderrWindow()
        self._stderr_reader: Any = None
        self._stdout_error: Optional[Exception] = None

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
        # start and the pipelines' ROCKETRIDE_* namespace (child_environment), then the
        # node's own env setting, which wins (a variable the server needs, AWS_PROFILE
        # say, goes in that setting)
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
        # Both pipes are drained by threads: a full stderr pipe would freeze the server,
        # and a blocking stdout read could not honor the call's timeout
        self._process.thread(self._read_stdout, self._proc.stdout, name='McpStdioStdout', daemon=True)
        self._stderr_reader = self._process.thread(
            self._read_stderr, self._proc.stderr, name='McpStdioStderr', daemon=True
        )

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
        if proc is None:
            return

        # Only stdin is closed here: stdout and stderr are closed by their readers at EOF, since
        # closing them here waits for a read that a descendant of the server can hold open forever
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
        proc.stdin.write(line + '\n')
        proc.stdin.flush()

    def _queue_line(self, line: Optional[str]) -> None:
        """Queue a stdout line; a full queue holds the reader, and so the server's writes, until a call reads.

        No line is dropped (the one dropped could be a call's answer); once the client stopped, nobody reads.
        """
        while True:
            try:
                self._stdout_lines.put(line, timeout=0.5)
                return
            except queue.Full:
                if self._proc is None:
                    return

    def _read_stdout(self, stdout: Any) -> None:  # noqa: ANN401
        try:
            for line in stdout:
                self._queue_line(line)
        except Exception as e:
            # Kept for the error the waiting call raises: the server may still be running
            self._stdout_error = e
        finally:
            self._queue_line(None)
            _close_quietly(stdout)

    def _read_stderr(self, stderr: Any) -> None:  # noqa: ANN401
        try:
            self._stderr.read(stderr)
        finally:
            _close_quietly(stderr)

    def _recv_response(self, *, req_id: int) -> Any:  # noqa: ANN401
        if self._proc is None:
            raise RuntimeError('MCP stdio client not started')

        deadline = time.monotonic() + self._timeout_s

        while True:
            # Checked before every read: a server that keeps writing other lines still runs out of time
            remaining = deadline - time.monotonic()
            try:
                if remaining <= 0:
                    raise queue.Empty
                line = self._stdout_lines.get(timeout=remaining)
            except queue.Empty:
                raise TimeoutError(f'MCP request {req_id} timed out waiting for response') from None
            if line is None:
                # Process ended or stdout closed; the EOF stays queued for any later request
                self._queue_line(None)
                if self._stdout_error is not None:
                    raise RuntimeError(
                        f'MCP server output could not be read (id={req_id}): {self._stdout_error}'
                    ) from self._stdout_error
                if self._stderr_reader is not None:
                    self._stderr_reader.join(timeout=1.0)
                # The end of its stderr says why, bounded and sanitized
                raise RuntimeError(
                    f'MCP server exited while waiting for response (id={req_id}). stderr: {self._stderr.quote()}'
                )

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


def _close_quietly(stream: Any) -> None:  # noqa: ANN401
    try:
        stream.close()
    except Exception:
        pass
