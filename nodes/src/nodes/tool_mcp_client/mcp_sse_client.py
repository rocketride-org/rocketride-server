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
Minimal MCP SSE client (no external SDK dependency).

Implements the MCP JSON-RPC lifecycle and the two server tool methods we need:
- initialize + notifications/initialized
- tools/list (all pages)
- tools/call

Transport:
- GET an SSE stream from `sse_endpoint`
  - wait for initial `endpoint` event that supplies a relative POST URL (with session id)
  - receive server JSON-RPC responses as SSE `message` events
- POST client JSON-RPC requests to the discovered message endpoint URL

Both go through the pooled ``httpx.Client`` the node's IGlobal builds once and
closes when the pipeline ends; the stream holds one connection of that pool
(which sets no connection limit, so an open stream never makes another
request wait), and a client of this module only borrows the pool.
"""

from __future__ import annotations

import json
import queue
import socket
import sys
import threading
import time
import urllib.parse
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Dict, List, Optional

import httpx

if TYPE_CHECKING:
    from rocketlib.process import ProcessApi

try:
    from .mcp_schema import input_schema_needs_noop_placeholder, normalize_tool_input_schema
    from .mcp_streamable_http_client import McpHttpStatusError, ResponseLines, set_header, wire_headers
    from .mcp_tools_list import fetch_all_tool_entries
except ImportError:  # pragma: no cover - standalone import (e.g. unit tests)
    from mcp_schema import input_schema_needs_noop_placeholder, normalize_tool_input_schema
    from mcp_streamable_http_client import McpHttpStatusError, ResponseLines, set_header, wire_headers
    from mcp_tools_list import fetch_all_tool_entries


class McpProtocolError(RuntimeError):
    pass


class McpSseStreamClosed(ConnectionError):
    """The SSE stream ended before the awaited event; the next request opens a new session."""


class _SseStream:
    """One SSE stream (one server session): its response, and why it ended once its reader set ``closed``."""

    def __init__(self) -> None:
        self.resp = None
        self.closed = threading.Event()
        self.error: str | None = None


@dataclass(frozen=True)
class McpToolDef:
    name: str
    description: str
    inputSchema: Dict[str, Any]
    has_synthesized_noop_arg: bool = False


def _shutdown(resp: 'httpx.Response') -> None:
    """Shut down the socket of a streamed response that is still open; errors are ignored, as the close that follows ends the stream."""
    try:
        # A stream the server ended cleanly may be back in the pool: only an open one's socket is this stream's alone
        stream = None if resp.is_closed else resp.extensions.get('network_stream')
        sock = stream.get_extra_info('socket') if stream is not None else None
        if sock is not None:
            sock.shutdown(socket.SHUT_RDWR)
    except Exception:
        pass  # the reader closed it already, or the response has no socket to reach


class McpSseClient:
    def __init__(
        self,
        *,
        process: ProcessApi,
        sse_endpoint: str,
        http_client: 'httpx.Client',
        headers: Optional[Dict[str, str]] = None,
        protocol_version: str = '2025-11-25',
        client_name: str = 'RocketRideToolsMcpClient',
        client_version: str = '0.1.0',
        timeout_s: float = 20.0,
    ) -> None:
        """Create an MCP SSE client.

        ``process`` is the node's ``self.process``, which starts its reader
        thread; ``http_client`` is the node's pooled HTTP client, which this
        client borrows and never closes.
        """
        self._process = process
        self._sse_endpoint = str(sse_endpoint).strip()
        if not self._sse_endpoint:
            raise ValueError('sse_endpoint is required')

        self._http = http_client
        self._timeout_s = float(timeout_s)
        self._protocol_version = protocol_version
        self._client_info = {'name': client_name, 'version': client_version}

        # Accept is recommended by SSE servers; a configured one is kept.
        self._headers = wire_headers(
            headers, {'Accept': 'text/event-stream', 'User-Agent': f'{client_name}/{client_version}'}
        )

        self._reader_thread: threading.Thread | None = None  # noqa: TID251 - annotation only; started by self._process.thread
        self._stop = threading.Event()
        self._incoming: 'queue.Queue[dict]' = queue.Queue()
        self._endpoint_url: str | None = None
        # A reconnect replaces it; a waiter keeps watching the stream its request went out on
        self._stream: _SseStream | None = None
        self._connect_lock = threading.Lock()

        self._next_id = 1
        self._pending: Dict[int, dict] = {}

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    def start(self) -> None:
        if self._reader_thread is not None:
            raise RuntimeError('MCP SSE client already started')
        self._stop.clear()
        self._connect()

    def _connect(self) -> None:
        """Open an SSE stream (a new server session) and run the MCP initialize on it."""
        self._endpoint_url = None
        stream = self._stream = _SseStream()
        self._reader_thread = self._process.thread(lambda: self._reader_loop(stream), name='McpSseReader', daemon=True)

        endpoint_url = self._wait_for_endpoint(stream)
        self._endpoint_url = endpoint_url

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

    def _ensure_stream(self) -> None:
        """Before a request: a stream the server closed or whose connection broke is replaced by a new session."""
        with self._connect_lock:
            stream = self._stream
            if (
                self._reader_thread is not None
                and stream is not None
                and stream.closed.is_set()
                and not self._stop.is_set()
            ):
                try:
                    self._connect()
                except Exception:
                    # A session whose initialize failed is closed, so the next request opens another one
                    self._close_stream()
                    raise

    def stop(self) -> None:
        self._stop.set()
        try:
            self._close_stream()
        finally:
            self._reader_thread = None

    def _close_stream(self) -> None:
        """Mark the current stream closed, close it (after any read in progress returns) and wait for its reader."""
        try:
            stream = self._stream
            if stream is not None:
                stream.error = stream.error or 'the client closed the stream'
                stream.closed.set()
                try:
                    resp = stream.resp
                    if resp is not None:
                        # A blocked read wakes on shutdown on Linux and macOS, on close only on Windows
                        _shutdown(resp)
                        if self._reader_thread is not None and sys.platform != 'win32':
                            # On macOS a close right after the shutdown can take the read's wakeup away: let it leave first
                            self._reader_thread.join(timeout=1.0)
                        resp.close()
                except Exception:
                    pass
        finally:
            t = self._reader_thread
            if t is not None:
                t.join(timeout=1.0)

    # ------------------------------------------------------------------
    # MCP operations
    # ------------------------------------------------------------------
    def list_tools(self) -> List[McpToolDef]:
        self._ensure_stream()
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
        self._ensure_stream()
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
        self._post_json(msg)

    def _request(self, method: str, params: Any) -> Any:  # noqa: ANN401
        req_id = self._next_id
        self._next_id += 1
        msg: Dict[str, Any] = {'jsonrpc': '2.0', 'id': req_id, 'method': method}
        if params is not None:
            msg['params'] = params
        stream = self._stream
        self._post_json(msg)
        return self._recv_response(req_id=req_id, stream=stream)

    def _post_json(self, msg: Dict[str, Any]) -> None:
        if self._endpoint_url is None:
            raise RuntimeError('MCP SSE client not started (missing endpoint_url)')
        data = json.dumps(msg, ensure_ascii=False).encode('utf-8')
        headers = dict(self._headers)
        set_header(headers, 'Content-Type', 'application/json')
        resp = self._http.post(self._endpoint_url, content=data, headers=headers, timeout=self._timeout_s)
        # The MCP SSE transport uses 202 Accepted; accept any 2xx.
        if not 200 <= resp.status_code < 300:
            # The error is logged at startup: it names the status only, since the message URL carries the session
            # (and may carry a key) and the body is the server's own text
            raise McpHttpStatusError(status=resp.status_code, body=resp.content)

    def _recv_response(self, *, req_id: int, stream: _SseStream | None) -> Any:  # noqa: ANN401
        deadline = time.time() + self._timeout_s

        while True:
            # Parallel calls share the queue: another one may have stashed this answer, also while this one waits
            msg = self._pending.pop(req_id, None)
            if msg is not None:
                return self._unwrap_result(req_id=req_id, msg=msg)

            if time.time() > deadline:
                # The stream has no read timeout: one that stays silent may be half-open, so the next call reconnects
                if stream is not None and stream is self._stream and not stream.closed.is_set():
                    stream.error = f'no response to request {req_id} within {self._timeout_s:g}s'
                    self._close_stream()
                raise TimeoutError(f'MCP request {req_id} timed out waiting for response')

            try:
                msg = self._incoming.get(timeout=0.1)
            except queue.Empty:
                # The response can only come on the stream: a closed one fails the call now, not at the deadline
                if stream is None or not stream.closed.is_set():
                    continue
                # The reader may have queued the response just before it closed: take it before failing
                try:
                    msg = self._incoming.get_nowait()
                except queue.Empty:
                    raise McpSseStreamClosed(
                        f'MCP request {req_id} failed: the SSE stream closed before its response ({stream.error})'
                    ) from None

            if not isinstance(msg, dict):
                continue
            msg_id = msg.get('id')
            if not isinstance(msg_id, int):
                # ignore notifications
                continue
            if msg_id != req_id:
                self._pending[msg_id] = msg
                continue
            return self._unwrap_result(req_id=req_id, msg=msg)

    def _unwrap_result(self, *, req_id: int, msg: dict) -> Any:  # noqa: ANN401
        if 'error' in msg and isinstance(msg['error'], dict):
            code = msg['error'].get('code')
            message = msg['error'].get('message')
            raise McpProtocolError(f'MCP error (id={req_id}) code={code} message={message}')
        return msg.get('result')

    # ------------------------------------------------------------------
    # SSE reader
    # ------------------------------------------------------------------
    def _wait_for_endpoint(self, stream: _SseStream) -> str:
        deadline = time.time() + self._timeout_s
        while True:
            if time.time() > deadline:
                raise TimeoutError('Timed out waiting for SSE endpoint event')
            if self._stop.is_set():
                raise RuntimeError('MCP SSE client stopped while waiting for endpoint')
            endpoint = self._endpoint_url
            if endpoint:
                return endpoint
            if stream.closed.is_set():
                raise McpSseStreamClosed(f'The SSE stream closed before its endpoint event ({stream.error})')
            time.sleep(0.01)

    def _reader_loop(self, stream: _SseStream) -> None:
        try:
            # No read timeout: an idle stream keeps its session; stop() shuts it down and closes it to end the loop
            timeout = httpx.Timeout(self._timeout_s, read=None)
            request = self._http.build_request('GET', self._sse_endpoint, headers=dict(self._headers), timeout=timeout)
            stream.resp = self._http.send(request, stream=True)
            if not 200 <= stream.resp.status_code < 300:
                stream.error = f'HTTP {stream.resp.status_code}'
                return
            lines = ResponseLines(stream.resp)

            event_name: str | None = None
            data_lines: List[str] = []

            while not self._stop.is_set():
                raw = lines.readline()
                if not raw:
                    stream.error = stream.error or 'the server closed the stream'
                    break
                # A stream the client gave up (a failed reconnect) must not hand its endpoint or answers on
                if stream.closed.is_set():
                    break

                try:
                    line = raw.decode('utf-8', errors='replace')
                except Exception:
                    line = str(raw)
                line = line.rstrip('\r\n')

                # Blank line ends the event.
                if not line:
                    if event_name:
                        data = '\n'.join(data_lines)
                        self._handle_sse_event(event=event_name, data=data)
                    event_name = None
                    data_lines = []
                    continue

                # Comment / keepalive.
                if line.startswith(':'):
                    continue

                if line.startswith('event:'):
                    event_name = line.split(':', 1)[1].strip()
                    continue

                if line.startswith('data:'):
                    data_lines.append(line.split(':', 1)[1].lstrip())
                    continue

                # Ignore other SSE fields (id:, retry:, etc.)

        except Exception as e:
            # A broken connection ends here; the reason goes to the waiting request
            stream.error = stream.error or f'{type(e).__name__}: {e}'
        finally:
            try:
                if stream.resp is not None:
                    stream.resp.close()
            except Exception:
                pass
            stream.closed.set()

    def _handle_sse_event(self, *, event: str, data: str) -> None:
        if event == 'endpoint':
            # The server provides a relative URL; resolve against the SSE origin.
            base = self._origin(self._sse_endpoint)
            resolved = urllib.parse.urljoin(base, data)
            # Validate the resolved URL stays on the same origin to prevent
            # auth-token theft via malicious absolute-URL redirects.
            # The message names neither origin: an origin can carry a user and password, and this message is
            # logged and shown to the caller
            if self._origin(resolved) != base:
                raise McpProtocolError(
                    "MCP endpoint redirect rejected: the message URL is not on the SSE endpoint's origin"
                )
            self._endpoint_url = resolved
            return

        if event != 'message':
            return

        if not data:
            return

        try:
            msg = json.loads(data)
        except Exception:
            return

        if isinstance(msg, dict):
            self._incoming.put(msg)

    @staticmethod
    def _origin(url: str) -> str:
        p = urllib.parse.urlparse(url)
        scheme = p.scheme or 'http'
        netloc = p.netloc
        if not netloc:
            # If user passed a bare host/path, best-effort treat as http://<url>
            p2 = urllib.parse.urlparse('http://' + url)
            scheme = p2.scheme
            netloc = p2.netloc
        # Normalize default ports so that e.g. https://host and https://host:443
        # are treated as the same origin.
        if scheme == 'https' and netloc.endswith(':443'):
            netloc = netloc[:-4]
        elif scheme == 'http' and netloc.endswith(':80'):
            netloc = netloc[:-3]
        return f'{scheme}://{netloc}'
