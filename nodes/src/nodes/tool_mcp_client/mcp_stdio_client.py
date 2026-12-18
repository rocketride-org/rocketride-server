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
#: included, is set in this node's own setting. Nothing the server printed is quoted: its stderr goes to the null
#: device (McpStdioClient.start), and a quote of a process's own output is only as safe as the masking it passes
ENV_SETTING_HINT = (
    "Set any variable it needs in this node's Environment variables "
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


#: Upper bound on unread stdout lines so a notification burst preserves OS-pipe backpressure.
_MAX_STDOUT_QUEUE = 1024
_QUEUE_PUT_POLL_S = 0.05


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
        self._lines: queue.Queue[Optional[str]] | None = None
        self._stop_event: threading.Event | None = None
        self._reader_thread: threading.Thread | None = None  # noqa: TID251 - annotation only; started by self._process.thread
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

        try:
            lines: queue.Queue[Optional[str]] = queue.Queue(maxsize=_MAX_STDOUT_QUEUE)
            stop_event = threading.Event()
            self._lines = lines
            self._stop_event = stop_event
            self._reader_thread = self._process.thread(
                self._read_stdout, self._proc.stdout, lines, stop_event, name='mcp-stdio-stdout', daemon=True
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
        except BaseException:
            self.stop()
            raise

    def stop(self) -> None:
        proc = self._proc
        reader = self._reader_thread
        lines = self._lines
        stop_event = self._stop_event
        self._proc = None
        self._reader_thread = None
        self._lines = None
        self._stop_event = None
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
            try:
                proc.wait(timeout=2.0)
            except Exception:
                pass
        finally:
            if stop_event is not None:
                stop_event.set()
            if lines is not None:
                try:
                    lines.put_nowait(None)
                except queue.Full:
                    pass
            if reader is not None and reader is not threading.current_thread():
                try:
                    reader.join(timeout=0.5)
                except Exception:
                    pass
            try:
                if proc.stdout and (reader is None or not reader.is_alive()):
                    proc.stdout.close()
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
            # initialize request is written): the same error as an exit while waiting
            raise RuntimeError(_exit_message(msg.get('id'), self._exit_code(proc), sending=True)) from None

    @staticmethod
    def _exit_code(proc: Any) -> Optional[int]:  # noqa: ANN401
        """The server's exit code, or None while it still runs (or for a process that cannot say)."""
        poll = getattr(proc, 'poll', None)
        return poll() if poll is not None else None

    @staticmethod
    def _read_stdout(
        stdout: Any,  # noqa: ANN401
        lines: queue.Queue[Optional[str]],
        stop_event: threading.Event,
    ) -> None:
        """Read stdout lines onto ``lines`` so ``_recv_response`` can enforce a deadline across platforms."""

        def _put(item: Optional[str]) -> bool:
            while not stop_event.is_set():
                try:
                    lines.put(item, timeout=_QUEUE_PUT_POLL_S)
                    return True
                except queue.Full:
                    continue
            try:
                lines.put_nowait(None)
            except queue.Full:
                pass
            return False

        try:
            while not stop_event.is_set():
                line = stdout.readline()
                if not line or not _put(line):
                    break
        except Exception:
            pass
        finally:
            _put(None)
            try:
                stdout.close()
            except Exception:
                pass

    def _recv_response(self, *, req_id: int) -> Any:  # noqa: ANN401
        proc, lines, stop_event = self._proc, self._lines, self._stop_event
        if proc is None or proc.stdout is None or lines is None:
            raise RuntimeError('MCP stdio client not started')

        deadline = time.monotonic() + self._timeout_s

        while True:
            if stop_event is not None and stop_event.is_set():
                raise RuntimeError(_exit_message(req_id, self._exit_code(proc)))
            remaining = deadline - time.monotonic()
            try:
                if remaining <= 0:
                    raise queue.Empty
                line = lines.get(timeout=remaining)
            except queue.Empty:
                self.stop()
                raise TimeoutError(f'MCP request {req_id} timed out waiting for response') from None
            if not line:
                # Process ended or stdout closed. The commonest cause is a variable the server needs and does not
                # have (rocketride_mcp stops on a missing ROCKETRIDE_URI), so the error names where it goes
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
