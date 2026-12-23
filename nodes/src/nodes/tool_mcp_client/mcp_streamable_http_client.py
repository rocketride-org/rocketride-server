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
Minimal MCP Streamable HTTP client (no external SDK dependency).

Spec reference:
  MCP spec 2025-03-26: Streamable HTTP transport
  - single MCP endpoint path supporting POST/GET
  - client POSTs JSON-RPC messages to endpoint
  - server responds with application/json OR text/event-stream
  - server may return Mcp-Session-Id header at initialization

This client supports:
- initialize + notifications/initialized
- tools/list (all pages)
- tools/call

It supports both response modes:
- Content-Type: application/json
- Content-Type: text/event-stream (SSE stream)

Every request goes through the pooled ``httpx.Client`` the node's IGlobal
builds once and closes when the pipeline ends; a client of this module only
borrows it.
"""

from __future__ import annotations

import contextlib
import json
import threading
import time
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Dict, Iterable, Iterator, List, Optional

from rocketlib import warning

if TYPE_CHECKING:
    import httpx

try:
    from .mcp_schema import input_schema_needs_noop_placeholder, normalize_tool_input_schema
    from .mcp_tools_list import fetch_all_tool_entries
except ImportError:  # pragma: no cover - standalone import (e.g. unit tests)
    from mcp_schema import input_schema_needs_noop_placeholder, normalize_tool_input_schema
    from mcp_tools_list import fetch_all_tool_entries


class McpProtocolError(RuntimeError):
    pass


#: Bytes of a refused request's response body the error keeps for code that inspects it: never a whole error page
ERROR_BODY_LIMIT = 200


class McpHttpStatusError(RuntimeError):
    """An MCP server refused a request with a non-2xx HTTP status.

    The message names the failure and the status only. The endpoint URL can
    carry a key in its path or query, and the server's body can echo one, and
    the message is logged and shown to the caller: so neither is in it. The
    start of the body stays on ``body`` for code that inspects it.
    """

    def __init__(self, *, status: int, body: bytes | None = None) -> None:
        """Create an HTTP status error: ``status`` in the message, the start of ``body`` kept on the error only."""
        super().__init__(f'MCP server refused the request: HTTP status {int(status)}')
        self.status = int(status)
        self.body = None if body is None else body[:ERROR_BODY_LIMIT]


def set_header(headers: Dict[str, Any], name: str, value: Any) -> None:  # noqa: ANN401
    """Set ``name`` in ``headers``, in place of any entry of the same name in another case, as urllib kept one."""
    for key in [key for key in headers if key.lower() == name.lower()]:
        del headers[key]
    headers[name] = value


def wire_headers(configured: Optional[Dict[str, str]], defaults: Dict[str, str]) -> Dict[str, bytes]:
    """The configured headers as a client sends them, as urllib sent them.

    One entry per name whatever its case (the last given wins), a default only
    where no header of its name is configured, and every value encoded as
    Latin-1 (httpx would encode a str value as ASCII and refuse ``Jörg``).
    """
    # Step 1: the configured headers, one per name
    merged: Dict[str, str] = {}
    for name, value in (configured or {}).items():
        set_header(merged, str(name), str(value))

    # Step 2: the defaults where nothing of their name is configured
    for name, value in defaults.items():
        if not any(key.lower() == name.lower() for key in merged):
            merged[name] = value

    # Step 3: the values as bytes, as urllib's http.client encoded them
    return {name: value.encode('latin-1') for name, value in merged.items()}


@dataclass(frozen=True)
class McpToolDef:
    name: str
    description: str
    inputSchema: Dict[str, Any]
    has_synthesized_noop_arg: bool = False


class ResponseLines:
    """``readline()`` over a streamed HTTP response, as a urllib response gives it.

    Each call returns the next line as bytes up to and including ``b'\\n'``,
    the last unterminated bytes at the end of the stream, then ``b''``. Lines
    split on ``b'\\n'`` only, so a JSON payload holding a character another
    splitter treats as a line break (U+2028, a form feed) stays whole, and
    each chunk is handed on as soon as it arrives, so an SSE event is read the
    moment its blank line does.

    The buffer grows in place and each byte is searched once, so a line of
    many megabytes arriving in small chunks costs time in proportion to its
    length, not to its length squared.
    """

    def __init__(self, response: 'httpx.Response', *, deadline: float | None = None) -> None:
        """Read ``response``'s body as it streams in, optionally stopping at monotonic ``deadline``."""
        self._chunks: Iterator[bytes] = response.iter_bytes()
        self._deadline = deadline
        self._buffer = bytearray()
        # Bytes at the front of the buffer already searched and known to hold no newline
        self._searched = 0

    def readline(self) -> bytes:
        """The next line with its newline, the trailing bytes at the end, or ``b''`` once the stream is done."""
        while True:
            # Step 1: a whole line already buffered is returned without waiting for more; only bytes
            # not searched before are searched
            cut = self._buffer.find(b'\n', self._searched)
            if cut >= 0:
                line = bytes(self._buffer[: cut + 1])
                del self._buffer[: cut + 1]
                self._searched = 0
                return line
            self._searched = len(self._buffer)

            # Step 2: otherwise the next chunk (before deadline); at the end of the stream, whatever is left
            if self._deadline is not None and time.monotonic() >= self._deadline:
                raise TimeoutError('Response stream timed out')
            chunk = next(self._chunks, None)
            if chunk is None:
                line = bytes(self._buffer)
                self._buffer.clear()
                self._searched = 0
                return line
            self._buffer += chunk


class McpStreamableHttpClient:
    def __init__(
        self,
        *,
        endpoint: str,
        http_client: 'httpx.Client',
        headers: Optional[Dict[str, str]] = None,
        protocol_version: str = '2025-11-25',
        client_name: str = 'RocketRideToolsMcpClient',
        client_version: str = '0.1.0',
        timeout_s: float = 20.0,
    ) -> None:
        """Create an MCP streamable HTTP client on ``http_client``, the node's pooled HTTP client, which it never closes."""
        self._endpoint = str(endpoint).strip()
        if not self._endpoint:
            raise ValueError('endpoint is required')

        self._http = http_client
        self._timeout_s = float(timeout_s)
        self._protocol_version = protocol_version
        self._client_info = {'name': client_name, 'version': client_version}

        # Required by the Streamable HTTP spec: list both content types.
        self._headers = wire_headers(
            headers,
            {'Accept': 'application/json, text/event-stream', 'User-Agent': f'{client_name}/{client_version}'},
        )

        self._session_id: str | None = None
        self._negotiated_protocol_version: str | None = None
        self._started = False

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    def start(self) -> None:
        if self._started:
            raise RuntimeError('MCP streamable-http client already started')

        init_result, resp_headers = self._request_with_headers(
            'initialize',
            {
                'protocolVersion': self._protocol_version,
                'capabilities': {'roots': {'listChanged': False}, 'sampling': {}},
                'clientInfo': self._client_info,
            },
        )
        if not isinstance(init_result, dict):
            raise McpProtocolError(f'initialize result expected object, got {type(init_result)}')

        # Session management (optional).
        sid = _get_header(resp_headers, 'Mcp-Session-Id')
        if sid:
            self._session_id = sid

        negotiated = init_result.get('protocolVersion')
        self._negotiated_protocol_version = (
            negotiated.strip() if isinstance(negotiated, str) and negotiated.strip() else self._protocol_version
        )

        # notifications/initialized (a notification only; expect 202 if accepted).
        self._notify('notifications/initialized', None)
        self._started = True

    @property
    def session_id(self) -> str | None:
        """The ``Mcp-Session-Id`` the server gave at initialize, or None for a server that keeps no session."""
        return self._session_id

    @property
    def protocol_version(self) -> str | None:
        """The protocol version negotiated at initialize, or None before start/attach."""
        return self._negotiated_protocol_version

    def attach(self, session_id: str, protocol_version: Optional[str] = None) -> None:
        """Rejoin a session an earlier client started, by its ``Mcp-Session-Id``, without initializing again.

        The server answers 404 to a request on a session it no longer has;
        the caller then starts a new session with a new client.
        """
        # Step 1: one session per client: attaching is instead of starting
        if self._started:
            raise RuntimeError('MCP streamable-http client already started')

        # Step 2: every request from now on names the session
        self._session_id = session_id
        self._negotiated_protocol_version = (
            protocol_version.strip()
            if isinstance(protocol_version, str) and protocol_version.strip()
            else (_get_header(self._headers, 'MCP-Protocol-Version') or self._protocol_version)
        )
        self._started = True

    def stop(self) -> None:
        # Optional: explicitly terminate session if supported.
        sid = self._session_id
        pv = self._negotiated_protocol_version
        self._session_id = None
        self._negotiated_protocol_version = None
        self._started = False
        if not sid:
            return

        headers = self._build_headers()
        set_header(headers, 'Mcp-Session-Id', sid)
        if pv:
            set_header(headers, 'MCP-Protocol-Version', pv)
        try:
            # Any answer will do: 405 is allowed by spec (the server may not let
            # clients terminate), and any other refusal changes nothing here
            self._http.request('DELETE', self._endpoint, headers=headers, timeout=self._timeout_s)
        except Exception:
            # Best-effort only.
            return

    # ------------------------------------------------------------------
    # MCP operations
    # ------------------------------------------------------------------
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
        self._post_notification(msg)

    def _request(self, method: str, params: Any) -> Any:  # noqa: ANN401
        result, _headers = self._request_with_headers(method, params)
        return result

    def _request_with_headers(self, method: str, params: Any) -> tuple[Any, Dict[str, str]]:  # noqa: ANN401
        """Send one JSON-RPC request and wait for its response and the response's headers.

        Every request gets an id of its own: a random string, never a
        counter. A session is used by many clients in turn (each request of
        the caller attaches a new one to the session it rejoins), and the
        protocol forbids reusing a request id within a session; a counter
        would start again at 1 on each of them, and is not safe across the
        parallel calls of one client either.
        """
        # Step 1: the request, under an id no other request of the session has
        req_id = uuid.uuid4().hex
        msg: Dict[str, Any] = {'jsonrpc': '2.0', 'id': req_id, 'method': method}
        if params is not None:
            msg['params'] = params

        # Step 2: post it and wait for the response that names the same id
        return self._post_request_and_wait(req_id=req_id, payload=msg)

    def _post_notification(self, payload: Dict[str, Any]) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        headers = self._build_headers()
        set_header(headers, 'Content-Type', 'application/json')
        if self._session_id:
            set_header(headers, 'Mcp-Session-Id', self._session_id)
        if self._negotiated_protocol_version:
            set_header(headers, 'MCP-Protocol-Version', self._negotiated_protocol_version)

        # Any 2xx accepts it: the spec's 202 with no body, or a server's 200 with or without one
        resp = self._http.post(self._endpoint, content=data, headers=headers, timeout=self._timeout_s)
        if not 200 <= resp.status_code < 300:
            raise McpHttpStatusError(status=resp.status_code, body=resp.content)

    def _post_request_and_wait(self, *, req_id: str, payload: Dict[str, Any]) -> tuple[Any, Dict[str, str]]:  # noqa: ANN401
        data = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        headers = self._build_headers()
        set_header(headers, 'Content-Type', 'application/json')
        if self._session_id:
            set_header(headers, 'Mcp-Session-Id', self._session_id)
        if self._negotiated_protocol_version:
            set_header(headers, 'MCP-Protocol-Version', self._negotiated_protocol_version)

        if self._timeout_s <= 0:
            raise TimeoutError(f'MCP request {req_id} timed out waiting for response')
        deadline = time.monotonic() + self._timeout_s

        try:
            with _enforce_total_deadline(deadline, req_id=req_id):
                # Streamed: the answer may be an SSE stream, read only until the response to this request arrives
                with self._http.stream(
                    'POST', self._endpoint, content=data, headers=headers, timeout=self._timeout_s
                ) as resp:
                    status = resp.status_code
                    if not 200 <= status < 300:
                        with _bound_stream_deadline(resp, deadline, req_id=req_id):
                            error_body = _safe_read(resp)
                        raise McpHttpStatusError(status=status, body=error_body)
                    resp_headers = dict(resp.headers.items())
                    if status == 202:
                        # Shouldn't happen for a request, but tolerate.
                        return None, resp_headers

                    ctype = (resp.headers.get('Content-Type') or '').lower()
                    if 'text/event-stream' in ctype:
                        with _bound_stream_deadline(resp, deadline, req_id=req_id):
                            result = self._read_sse_until_response(
                                ResponseLines(resp, deadline=deadline), req_id=req_id, deadline=deadline
                            )
                        return result, resp_headers

                    with _bound_stream_deadline(resp, deadline, req_id=req_id):
                        body = _read_body(resp, deadline=deadline, req_id=req_id)
                    result = _parse_jsonrpc_response_body(body=body, req_id=req_id)
                    return result, resp_headers
        except Exception as exc:
            if _is_timeout_exc(exc):
                raise TimeoutError(f'MCP request {req_id} timed out waiting for response') from None
            raise

    def _read_sse_until_response(self, resp: ResponseLines, *, req_id: str, deadline: float | None = None) -> Any:  # noqa: ANN401
        if deadline is None:
            deadline = time.monotonic() + self._timeout_s

        event_data_lines: List[str] = []
        # Note: Streamable HTTP doesn't require named events; parse "data:" generically.
        while True:
            if time.monotonic() >= deadline:
                raise TimeoutError(f'SSE stream timed out waiting for response id={req_id}')
            try:
                raw = resp.readline()
            except Exception as exc:
                if _is_timeout_exc(exc):
                    raise TimeoutError(f'SSE stream timed out waiting for response id={req_id}') from None
                raise
            if not raw:
                # Stream ended; if no response seen, error.
                raise TimeoutError(f'SSE stream ended before response id={req_id}')

            try:
                line = raw.decode('utf-8', errors='replace')
            except Exception:
                line = str(raw)
            line = line.rstrip('\r\n')

            if not line:
                # end of SSE event
                if event_data_lines:
                    data = '\n'.join(event_data_lines)
                    for msg in _iter_jsonrpc_messages_from_sse_data(data):
                        maybe = _match_jsonrpc_id(msg, req_id=req_id)
                        if maybe is not None:
                            return maybe
                event_data_lines = []
                continue

            if line.startswith(':'):
                continue
            if line.startswith('data:'):
                event_data_lines.append(line.split(':', 1)[1].lstrip())
                continue
            # ignore event:, id:, retry:

    def _build_headers(self) -> Dict[str, Any]:
        # Make a fresh headers dict per request.
        return dict(self._headers)


_THREAD_DEADLINE = threading.local()
_HTTPCORE_HOOK_LOCK = threading.Lock()
_HTTPCORE_DEADLINE_HOOKED = False
_HTTPCORE_SYNC_STREAM_TYPE: type | None = None


def _is_timeout_exc(exc: BaseException) -> bool:
    """True when ``exc`` represents a read, connect, write, or pool timeout."""
    return isinstance(exc, TimeoutError) or type(exc).__name__ in (
        'ReadTimeout',
        'ConnectTimeout',
        'WriteTimeout',
        'PoolTimeout',
        'TimeoutException',
    )


def _install_httpcore_deadline_hooks() -> None:
    """Wrap httpcore sync socket operations once so thread-local deadlines bound headers and redirects."""
    global _HTTPCORE_DEADLINE_HOOKED, _HTTPCORE_SYNC_STREAM_TYPE
    if _HTTPCORE_DEADLINE_HOOKED:
        return
    with _HTTPCORE_HOOK_LOCK:
        if _HTTPCORE_DEADLINE_HOOKED:
            return
        try:
            import httpcore
            from httpcore._backends.sync import SyncBackend, SyncStream
        except ImportError:
            warning('MCP streamable HTTP: httpcore internals not found; the total deadline covers the body only')
            _HTTPCORE_DEADLINE_HOOKED = True
            return

        orig_read = SyncStream.read
        orig_start_tls = SyncStream.start_tls
        orig_connect_tcp = SyncBackend.connect_tcp

        def _clamped_timeout(timeout: float | None, exc_cls: type[Exception]) -> float | None:
            active = getattr(_THREAD_DEADLINE, 'active', None)
            if active is None:
                return timeout
            deadline, req_id = active
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise exc_cls(f'MCP request {req_id} timed out waiting for response')
            return remaining if timeout is None else min(timeout, remaining)

        def _clamping(orig: Any, timeout_index: int, exc_cls: type[Exception]) -> Any:
            # httpcore also passes the timeout by position (HTTP/2 reads, start_tls through a proxy tunnel)
            def wrapper(self: Any, *args: Any, **kwargs: Any) -> Any:
                if len(args) > timeout_index:
                    clamped = _clamped_timeout(args[timeout_index], exc_cls)
                    args = (*args[:timeout_index], clamped, *args[timeout_index + 1 :])
                else:
                    kwargs['timeout'] = _clamped_timeout(kwargs.get('timeout'), exc_cls)
                return orig(self, *args, **kwargs)

            return wrapper

        # Index of ``timeout`` in each signature after ``self``: read(max_bytes, timeout),
        # start_tls(ssl_context, server_hostname, timeout), connect_tcp(host, port, timeout).
        deadline_read = _clamping(orig_read, 1, httpcore.ReadTimeout)
        deadline_start_tls = _clamping(orig_start_tls, 2, httpcore.ConnectTimeout)
        deadline_connect_tcp = _clamping(orig_connect_tcp, 2, httpcore.ConnectTimeout)

        SyncStream.read = deadline_read  # type: ignore[method-assign]
        SyncStream.start_tls = deadline_start_tls  # type: ignore[method-assign]
        SyncBackend.connect_tcp = deadline_connect_tcp  # type: ignore[method-assign]
        _HTTPCORE_SYNC_STREAM_TYPE = SyncStream
        _HTTPCORE_DEADLINE_HOOKED = True


@contextlib.contextmanager
def _enforce_total_deadline(deadline: float, *, req_id: str) -> Iterator[None]:
    """Enforce monotonic ``deadline`` across connect, headers, redirect hops, and body reads on this thread."""
    _install_httpcore_deadline_hooks()
    prev = getattr(_THREAD_DEADLINE, 'active', None)
    _THREAD_DEADLINE.active = (deadline, req_id)
    try:
        yield
    finally:
        _THREAD_DEADLINE.active = prev


@contextlib.contextmanager
def _bound_stream_deadline(resp: 'httpx.Response', deadline: float, *, req_id: str) -> Iterator[None]:
    """Clamp every read on ``resp``'s underlying network stream to the time left until ``deadline``."""
    if getattr(resp, 'is_closed', False):
        yield
        return
    extensions = getattr(resp, 'extensions', None)
    stream = extensions.get('network_stream') if isinstance(extensions, dict) else None
    if (
        _HTTPCORE_SYNC_STREAM_TYPE is not None
        and isinstance(stream, _HTTPCORE_SYNC_STREAM_TYPE)
        and getattr(_THREAD_DEADLINE, 'active', None) is not None
    ):
        yield
        return
    orig_read = getattr(stream, 'read', None)
    if orig_read is None:
        yield
        return

    def bounded_read(max_bytes: int, timeout: float | None = None) -> bytes:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(f'MCP request {req_id} timed out waiting for response')
        effective = remaining if timeout is None else min(timeout, remaining)
        try:
            return orig_read(max_bytes, timeout=effective)
        except Exception as exc:
            if isinstance(exc, TimeoutError) or type(exc).__name__ == 'ReadTimeout':
                raise TimeoutError(f'MCP request {req_id} timed out waiting for response') from None
            raise

    had_read = 'read' in getattr(stream, '__dict__', ())
    resp_stream = getattr(resp, 'stream', None)
    orig_close = getattr(resp_stream, 'close', None)
    had_close = resp_stream is not None and 'close' in getattr(resp_stream, '__dict__', ())
    close_patched = False
    restored = False

    def restore() -> None:
        nonlocal restored
        if restored:
            return
        restored = True
        if had_read:
            stream.read = orig_read
        else:
            delattr(stream, 'read')
        if close_patched:
            if had_close:
                resp_stream.close = orig_close
            else:
                delattr(resp_stream, 'close')

    stream.read = bounded_read
    try:
        if orig_close is not None:

            def wrapped_close() -> None:
                restore()
                orig_close()

            resp_stream.close = wrapped_close
            close_patched = True
        yield
    finally:
        restore()


def _read_body(resp: 'httpx.Response', *, deadline: float, req_id: str) -> bytes:
    """Read ``resp``'s full body before monotonic ``deadline``, raising ``TimeoutError`` on expiry."""
    if time.monotonic() >= deadline:
        raise TimeoutError(f'MCP request {req_id} timed out waiting for response')
    buf = bytearray()
    for chunk in resp.iter_bytes():
        buf += chunk
        if time.monotonic() >= deadline:
            raise TimeoutError(f'MCP request {req_id} timed out waiting for response')
    return bytes(buf)


def _safe_read(resp: 'httpx.Response') -> bytes:
    """The body of a refused request, for its error; ``b''`` when it cannot be read."""
    try:
        return resp.read()
    except Exception:
        return b''


def _get_header(headers: Dict[str, str | bytes], name: str) -> str | None:
    lname = name.lower()
    for k, v in headers.items():
        if str(k).lower() == lname:
            raw = v.decode('latin-1') if isinstance(v, bytes) else str(v)
            s = raw.strip()
            return s or None
    return None


def _parse_jsonrpc_response_body(*, body: bytes, req_id: str) -> Any:  # noqa: ANN401
    if not body:
        raise McpProtocolError('Empty response body for JSON-RPC request')
    try:
        obj = json.loads(body.decode('utf-8'))
    except Exception as e:
        # The size only: the body is the server's own text, which can echo a key, and this message is logged
        raise McpProtocolError(f'Invalid JSON response ({len(body)} bytes)') from e

    # Body may be a single response or a batch.
    for msg in _iter_jsonrpc_messages(obj):
        maybe = _match_jsonrpc_id(msg, req_id=req_id)
        if maybe is not None:
            return maybe
    raise McpProtocolError(f'No JSON-RPC response found for id={req_id}')


def _iter_jsonrpc_messages(obj: Any) -> Iterable[dict]:  # noqa: ANN401
    if isinstance(obj, dict):
        yield obj
    elif isinstance(obj, list):
        for it in obj:
            if isinstance(it, dict):
                yield it


def _iter_jsonrpc_messages_from_sse_data(data: str) -> Iterable[dict]:
    if not data:
        return
    try:
        obj = json.loads(data)
    except Exception:
        return
    for msg in _iter_jsonrpc_messages(obj):
        yield msg


def _match_jsonrpc_id(msg: dict, *, req_id: str) -> Any | None:  # noqa: ANN401
    if not isinstance(msg, dict):
        return None
    if msg.get('id') != req_id:
        return None
    if 'error' in msg and isinstance(msg['error'], dict):
        code = msg['error'].get('code')
        message = msg['error'].get('message')
        raise McpProtocolError(f'MCP error (id={req_id}) code={code} message={message}')
    return msg.get('result')
