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
import os
import subprocess
import tempfile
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

#: The quote's own characters and as many again: the read of a server's stderr is sized from it
_STDERR_WINDOW = 2 * STDERR_LIMIT

#: What the error says of a read of stderr that began inside a line and holds no line break: the line's start,
#: and any label in it, is lost, so none of it is quoted
_STDERR_ONE_LONG_LINE = f'(the end of a line over {4 * _STDERR_WINDOW} bytes, not quoted)'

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
        # A word the cut splits is dropped whole, as the tail drops a line its read began inside
        if tail and not err[-room].isspace():
            parts = tail.split(None, 1)
            tail = parts[1] if len(parts) > 1 else ''
        err = '…' + tail if tail else ''
    return head + err


class McpProtocolError(RuntimeError):
    pass


#: Bytes of a server's stderr file read for an error: the window's characters in any UTF-8 width, and the line
#: before them, whose start a read from the middle of the file may have cut
_STDERR_FILE_READ = 4 * _STDERR_WINDOW


def _stderr_file_tail(path: Optional[str], alive: bool) -> str:
    """
    The end of a stdio server's stderr file, at most :data:`STDERR_LIMIT` characters, made safe to quote in an error.

    The server writes its stderr to a file the client owns (``McpStdioClient.start``), so reading it never waits:
    not on a server that lives on, not on a process it started that holds the file, not on bytes that do not decode.
    The last :data:`_STDERR_FILE_READ` bytes are read through a handle of their own and decoded with replacement,
    and their line ends read as a text pipe gave them (``\\r\\n`` and a bare ``\\r`` as ``\\n``). While the server
    runs, its last line may be unfinished, stopping inside a token whose head the sanitizer would not recognise
    alone, so that line is left out. A read that began inside the file began inside a line, whose label may lie
    before the read: that line is dropped whole, and with no line break left none of it is quoted. Then the whole
    read goes through the shared provider-message sanitizer, once, before anything is cut, so no cut can part a
    label from the value it marks; the sanitizer's own bound (:data:`STDERR_LIMIT` characters, the end kept, a word
    it splits dropped) is the cut. A value whose label lay before the read is over 2,000 characters before the
    read's end, so the quote never reaches it.

    Args:
        path: The server's stderr file, or None when it has none.
        alive: The server is still running.

    Returns:
        The text to quote; empty when there is none or the file cannot be read.
    """
    if not path:
        return ''
    try:
        with open(path, 'rb') as stderr:
            size = stderr.seek(0, 2)
            start = max(0, size - _STDERR_FILE_READ)
            stderr.seek(start)
            text = stderr.read(_STDERR_FILE_READ).decode('utf-8', errors='replace')
    except OSError:
        return ''

    # Line ends as a text pipe gave them, so a line is no longer here than it reads
    text = text.replace('\r\n', '\n').replace('\r', '\n')

    # A running server's unfinished last line is left out
    if alive and not text.endswith('\n'):
        text = text[: text.rfind('\n') + 1]

    # A read that began inside the file begins inside a line, its label perhaps before the read: dropped whole
    if start > 0:
        if '\n' not in text:
            return _STDERR_ONE_LONG_LINE
        text = text.split('\n', 1)[1]

    # Masked whole, then cut: the sanitizer's bound is the cut, so no cut comes between a label and its value
    return sanitize_provider_message(text, keep_end=True)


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
        # The server's stderr file (start): the client's own handle, which the server writes through, and its path
        self._stderr_handle: Optional[Any] = None
        self._stderr_path: Optional[str] = None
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

        # Its stderr goes to a file the client opens and owns, never a pipe: a pipe must be read while the server
        # runs, and a read can wait (on a server that lives on, on a process it started that holds the pipe) or
        # fail (on bytes that do not decode). A file is only read for an error, from a handle of its own, and
        # nothing waits on it (_stderr_file_tail). It is made in the engine process's temporary folder; the stdio
        # transport runs only on a self-hosted engine (a shared host is refused above, before anything starts)
        fd, self._stderr_path = tempfile.mkstemp(prefix='rr-mcp-stdio-', suffix='.stderr')
        self._stderr_handle = os.fdopen(fd, 'wb')
        try:
            self._proc = self._process.popen(
                [self._command, *self._args],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=self._stderr_handle,
                text=True,
                encoding='utf-8',
                bufsize=1,
                cwd=self._cwd,
                env=env,
            )
        except BaseException:
            self._close_stderr_file()
            raise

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
            self._close_stderr_file()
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
            self._close_stderr_file()

    def _close_stderr_file(self) -> None:
        """
        Close the client's handle on the server's stderr file and remove the file, best effort.

        Neither waits on the server or anything it started. A process the server started that still holds the file
        keeps it on Windows, where the removal then fails quietly and the file stays in the temporary folder; on
        POSIX the name goes at once and the file with the last handle.
        """
        handle, path = self._stderr_handle, self._stderr_path
        self._stderr_handle = self._stderr_path = None
        if handle is not None:
            try:
                handle.close()
            except Exception:
                pass
        if path:
            try:
                os.remove(path)
            except OSError:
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
        """The end of the server's stderr file for an error, read at once; its unfinished last line left out while it runs."""
        poll = getattr(proc, 'poll', None)
        alive = poll is not None and poll() is None
        return _stderr_file_tail(self._stderr_path, alive)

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
