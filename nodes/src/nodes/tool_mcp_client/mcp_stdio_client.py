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
from concurrent.futures import Future
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

from ai.common.child_environment import child_environment
from hosting import is_shared_host

if TYPE_CHECKING:
    from rocketlib.process import ProcessApi

try:
    from .mcp_schema import input_schema_needs_noop_placeholder, normalize_tool_input_schema
    from .mcp_tools_list import fetch_all_tool_entries
except ImportError:  # pragma: no cover - standalone import (e.g. unit tests)
    from mcp_schema import input_schema_needs_noop_placeholder, normalize_tool_input_schema
    from mcp_tools_list import fetch_all_tool_entries


#: What a server that stopped before it answered is told of its environment: it inherits none of the engine's
#: variables (no ROCKETRIDE_* either), so a variable it needs, a RocketRide server's ROCKETRIDE_URI and key
#: included, is set in the node's MCP server connection. Nothing the server printed is quoted: its stderr goes to the
#: null device (McpStdioClient.start), and a quote of a process's own output is only as safe as the masking it passes
ENV_SETTING_HINT = (
    "Set any variable it needs in the MCP server connection's Environment variables "
    '(ROCKETRIDE_URI and ROCKETRIDE_APIKEY for the RocketRide server).'
)


def _exit_message(req_id: Optional[int], code: Optional[int], *, sending: bool = False) -> str:
    """
    The error for a server that exited before answering, or before a message could be sent to it.

    It says when, the exit code when the server has one, and where a variable it needs goes; nothing the server
    printed.

    Args:
        req_id: The request's id, or None for a notification.
        code: The server's exit code, or None while it still runs.
        sending: The server went before a message could be sent, not while one waited for its answer.
    """
    when = f'before a message could be sent (id={req_id})' if sending else f'while waiting for response (id={req_id})'
    exited = f' with code {code}' if code is not None else ''
    return f'MCP server exited {when}{exited}. {ENV_SETTING_HINT}'


#: Unread stdout lines the pipe reader keeps for the waiting call
_MAX_QUEUED_LINES = 1000


class McpProtocolError(RuntimeError):
    pass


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
        # Fed by the stdout reader: its lines, None at EOF
        self._stdout_lines: 'queue.Queue[Optional[str]]' = queue.Queue(maxsize=_MAX_QUEUED_LINES)
        self._stdout_error: Optional[Exception] = None
        # Fed to the stdin writer: (line, its outcome), None to close stdin
        self._stdin_lines: 'queue.Queue[Optional[Tuple[str, Future]]]' = queue.Queue()

    def start(self) -> None:
        if self._proc is not None:
            raise RuntimeError('MCP stdio client already started')

        # A task that shares the engine's host gets --shared-host (see the
        # hosting module). There, pipelines must not launch processes in the
        # engine's container. The transport is the node's MCP server
        # connection's, which the server does not read before launch: this is
        # the refusal, before any process is started.
        if is_shared_host():
            raise RuntimeError(
                'The stdio MCP transport is not available on RocketRide Cloud. Use an MCP server connection whose '
                'transport is Streamable HTTP or the legacy HTTP+SSE.'
            )

        # The server inherits nothing else from the engine: the OS basics it needs to
        # start (child_environment, no ROCKETRIDE_* name), then the connection's
        # environment variables, which win (a variable the server needs, AWS_PROFILE
        # or ROCKETRIDE_URI say, goes in the connection)
        env = child_environment(self._env)

        # Its stderr goes to the null device: nothing reads it, so nothing can wait on it, and a server that writes
        # a great deal neither blocks on a full pipe nor fills a disk. An error names where a variable goes and the
        # exit code, never what the server printed (_exit_message)
        self._proc = self._process.popen(
            [self._command, *self._args],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding='utf-8',
            bufsize=1,
            cwd=self._cwd,
            env=env,
        )
        # stdout is read by a thread: a blocking read could not honor the call's timeout
        self._process.thread(self._read_stdout, self._proc.stdout, name='McpStdioStdout', daemon=True)
        # stdin too: a server that stops reading fills the pipe, and a blocking write could not honor it either
        self._process.thread(self._write_stdin, self._proc.stdin, name='McpStdioStdin', daemon=True)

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

        # Neither pipe is closed here: the writer closes stdin after its queued lines and stdout's reader at EOF,
        # since either close waits for a write or read that a stalled server or a descendant can hold forever
        self._stdin_lines.put(None)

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
        # One deadline for the wait on an earlier call, the write and the answer: the call's timeout bounds all three
        deadline = time.monotonic() + self._timeout_s
        if not self._request_lock.acquire(timeout=self._timeout_s):
            raise TimeoutError(f'MCP {method} timed out waiting for an earlier request to the server')
        try:
            req_id = self._next_id
            self._next_id += 1
            msg: Dict[str, Any] = {'jsonrpc': '2.0', 'id': req_id, 'method': method}
            if params is not None:
                msg['params'] = params
            self._send(msg, deadline=deadline)
            return self._recv_response(req_id=req_id, deadline=deadline)
        finally:
            self._request_lock.release()

    def _send(self, msg: Dict[str, Any], *, deadline: Optional[float] = None) -> None:
        proc = self._proc
        if proc is None or proc.stdin is None:
            raise RuntimeError('MCP stdio client not started')
        if deadline is None:
            deadline = time.monotonic() + self._timeout_s
        written: Future = Future()
        self._stdin_lines.put((json.dumps(msg, ensure_ascii=False) + '\n', written))
        try:
            written.result(timeout=max(deadline - time.monotonic(), 0))
        except FutureTimeout:
            raise TimeoutError(f'MCP request {msg.get("id")} timed out: the server did not read it') from None
        except OSError:
            # The server closed its stdin, as a server that stopped at start does (a missing variable, before the
            # initialize request is written): the same error as an exit while waiting
            raise RuntimeError(_exit_message(msg.get('id'), self._exit_code(proc), sending=True)) from None

    def _write_stdin(self, stdin: Any) -> None:  # noqa: ANN401
        """Write the queued lines in order until stop() queues None; each line's outcome goes to its future."""
        try:
            while (item := self._stdin_lines.get()) is not None:
                line, written = item
                try:
                    stdin.write(line)
                    stdin.flush()
                except Exception as e:
                    written.set_exception(e)
                else:
                    written.set_result(None)
        finally:
            _close_quietly(stdin)

    @staticmethod
    def _exit_code(proc: Any) -> Optional[int]:  # noqa: ANN401
        """The server's exit code, or None while it still runs (or for a process that cannot say)."""
        poll = getattr(proc, 'poll', None)
        return poll() if poll is not None else None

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

    def _recv_response(self, *, req_id: int, deadline: Optional[float] = None) -> Any:  # noqa: ANN401
        proc = self._proc
        if proc is None:
            raise RuntimeError('MCP stdio client not started')

        if deadline is None:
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
                # The commonest cause is a variable the server needs and does not have (rocketride_mcp stops on a
                # missing ROCKETRIDE_URI), so the error names where it goes
                raise RuntimeError(_exit_message(req_id, self._exit_code(proc)))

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
