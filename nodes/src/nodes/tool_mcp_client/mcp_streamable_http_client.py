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
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional

try:
    from .mcp_schema import input_schema_needs_noop_placeholder, normalize_tool_input_schema
    from .mcp_tools_list import fetch_all_tool_entries
except ImportError:  # pragma: no cover - standalone import (e.g. unit tests)
    from mcp_schema import input_schema_needs_noop_placeholder, normalize_tool_input_schema
    from mcp_tools_list import fetch_all_tool_entries


class McpProtocolError(RuntimeError):
    pass


class McpHttpStatusError(RuntimeError):
    def __init__(
        self, *, status: int, body: bytes | None = None, url: str | None = None, refusal: str | None = None
    ) -> None:
        """Create an HTTP status error with response context; ``refusal`` is the egress proxy's own reason, when it refused."""
        if refusal:
            super().__init__(f'the egress proxy refused the MCP request (HTTP {status}): {refusal}')
        else:
            super().__init__(f'HTTP status={status} url={url!r} body={(body or b"")[:200]!r}')
        self.status = int(status)
        self.body = body
        self.url = url
        self.refusal = refusal


@dataclass(frozen=True)
class McpToolDef:
    name: str
    description: str
    inputSchema: Dict[str, Any]
    has_synthesized_noop_arg: bool = False


class McpStreamableHttpClient:
    def __init__(
        self,
        *,
        endpoint: str,
        headers: Optional[Dict[str, str]] = None,
        protocol_version: str = '2025-11-25',
        client_name: str = 'RocketRideToolsMcpClient',
        client_version: str = '0.1.0',
        timeout_s: float = 20.0,
        http: Any = None,  # noqa: ANN401 - an httpx.Client, imported only in connection mode
    ) -> None:
        """Create an MCP streamable HTTP client.

        Without ``http`` (the settings mode) ``endpoint`` is the server's URL
        and every request goes there with urllib, the headers holding
        whatever bearer token the settings gave. With ``http`` (the
        connection mode: the node's connection at the egress proxy, built by
        ``ai.egress.client.http_client``) ``endpoint`` is the endpoint's path
        and query under the connection's URL, and the proxy writes the
        connection's token into each request.
        """
        self._http = http
        self._endpoint = str(endpoint).strip()
        if not self._endpoint:
            raise ValueError('endpoint is required')

        self._timeout_s = float(timeout_s)
        self._protocol_version = protocol_version
        self._client_info = {'name': client_name, 'version': client_version}

        self._headers = {str(k): str(v) for k, v in (headers or {}).items()}
        # Required by the Streamable HTTP spec: list both content types.
        self._headers.setdefault('Accept', 'application/json, text/event-stream')
        self._headers.setdefault('User-Agent', f'{client_name}/{client_version}')

        self._session_id: str | None = None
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

        # notifications/initialized (a notification only; expect 202 if accepted).
        self._notify('notifications/initialized', None)
        self._started = True

    @property
    def session_id(self) -> str | None:
        """The ``Mcp-Session-Id`` the server gave at initialize, or None for a server that keeps no session."""
        return self._session_id

    def attach(self, session_id: str) -> None:
        """Rejoin a session an earlier client started, by its ``Mcp-Session-Id``, without initializing again.

        The server answers 404 to a request on a session it no longer has;
        the caller then starts a new session with a new client.
        """
        # Step 1: one session per client: attaching is instead of starting
        if self._started:
            raise RuntimeError('MCP streamable-http client already started')

        # Step 2: every request from now on names the session
        self._session_id = session_id
        self._started = True

    def stop(self) -> None:
        # Optional: explicitly terminate session if supported.
        sid = self._session_id
        self._session_id = None
        self._started = False
        if not sid:
            return

        headers = self._build_headers()
        headers['Mcp-Session-Id'] = sid
        if self._http is not None:
            # Connection mode: the same best-effort DELETE, through the proxy
            try:
                self._http.delete(self._endpoint, headers=headers, timeout=self._timeout_s)
            except Exception:
                return
            return
        req = urllib.request.Request(self._endpoint, headers=headers, method='DELETE')
        try:
            with urllib.request.urlopen(req, timeout=self._timeout_s) as resp:
                _ = resp.read()
        except urllib.error.HTTPError as e:
            # 405 is allowed by spec (server may not allow clients to terminate).
            if int(getattr(e, 'code', 0)) == 405:
                return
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
        headers['Content-Type'] = 'application/json'
        if self._session_id:
            headers['Mcp-Session-Id'] = self._session_id
        if self._http is not None:
            self._post_notification_via_proxy(data, headers)
            return

        req = urllib.request.Request(self._endpoint, data=data, headers=headers, method='POST')
        try:
            with urllib.request.urlopen(req, timeout=self._timeout_s) as resp:
                status = int(getattr(resp, 'status', 200))
                body = resp.read() or b''
                # For notifications/responses-only, spec requires 202 on accept (no body).
                if status == 202:
                    return
                if 200 <= status < 300 and not body:
                    return
                # Some servers may return 200 with empty body; accept it.
                if 200 <= status < 300 and body == b'':
                    return
        except urllib.error.HTTPError as e:
            raise McpHttpStatusError(status=int(e.code), body=_safe_read_http_error(e), url=self._endpoint) from e

    def _post_request_and_wait(self, *, req_id: str, payload: Dict[str, Any]) -> tuple[Any, Dict[str, str]]:  # noqa: ANN401
        data = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        headers = self._build_headers()
        headers['Content-Type'] = 'application/json'
        if self._session_id:
            headers['Mcp-Session-Id'] = self._session_id
        if self._http is not None:
            return self._post_request_via_proxy(data, headers, req_id=req_id)

        req = urllib.request.Request(self._endpoint, data=data, headers=headers, method='POST')
        try:
            with urllib.request.urlopen(req, timeout=self._timeout_s) as resp:
                status = int(getattr(resp, 'status', 200))
                resp_headers = {k: v for (k, v) in (resp.headers.items() if resp.headers else [])}
                if status == 202:
                    # Shouldn't happen for a request, but tolerate.
                    return None, resp_headers

                ctype = (resp.headers.get('Content-Type') or '').lower() if resp.headers else ''
                if 'text/event-stream' in ctype:
                    result = self._read_sse_until_response(resp, req_id=req_id)
                    return result, resp_headers

                body = resp.read() or b''
                result = _parse_jsonrpc_response_body(body=body, req_id=req_id)
                return result, resp_headers
        except urllib.error.HTTPError as e:
            raise McpHttpStatusError(status=int(e.code), body=_safe_read_http_error(e), url=self._endpoint) from e

    def _read_sse_until_response(self, resp, *, req_id: str) -> Any:  # noqa: ANN401
        deadline = time.time() + self._timeout_s

        event_data_lines: List[str] = []
        # Note: Streamable HTTP doesn't require named events; parse "data:" generically.
        while True:
            if time.time() > deadline:
                raise TimeoutError(f'SSE stream timed out waiting for response id={req_id}')
            raw = resp.readline()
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

    # ------------------------------------------------------------------
    # Connection mode: the same requests on the egress proxy's client
    # ------------------------------------------------------------------
    def _post_notification_via_proxy(self, data: bytes, headers: Dict[str, str]) -> None:
        """POST one notification through the proxy; any 2xx accepts it, as the urllib path does."""
        resp = self._http.post(self._endpoint, content=data, headers=headers, timeout=self._timeout_s)
        if resp.status_code >= 400:
            raise _status_error(resp, self._endpoint)

    def _post_request_via_proxy(
        self, data: bytes, headers: Dict[str, str], *, req_id: str
    ) -> tuple[Any, Dict[str, str]]:  # noqa: ANN401
        """POST one request through the proxy and read its answer: JSON, or an event stream read as it arrives."""
        with self._http.stream('POST', self._endpoint, content=data, headers=headers, timeout=self._timeout_s) as resp:
            # Step 1: an error status, the proxy's refusal named in its own words
            if resp.status_code >= 400:
                resp.read()
                raise _status_error(resp, self._endpoint)
            resp_headers = dict(resp.headers.items())
            if resp.status_code == 202:
                return None, resp_headers

            # Step 2: an event stream is read line by line as the relay passes it on, never whole
            ctype = resp.headers.get('content-type', '').lower()
            if 'text/event-stream' in ctype:
                return self._read_sse_until_response(_LineReader(resp), req_id=req_id), resp_headers
            return _parse_jsonrpc_response_body(body=resp.read() or b'', req_id=req_id), resp_headers

    def _build_headers(self) -> Dict[str, str]:
        # Make a fresh headers dict per request.
        return dict(self._headers)


class _LineReader:
    """An httpx streamed response read with ``readline()``, as the SSE parser reads a urllib response."""

    def __init__(self, resp: Any) -> None:  # noqa: ANN401
        """Read ``resp``'s lines as they arrive."""
        self._lines = resp.iter_lines()

    def readline(self) -> bytes:
        """The next line with its line end, or ``b''`` once the stream has ended."""
        try:
            return next(self._lines).encode('utf-8') + b'\n'
        except StopIteration:
            return b''


def _status_error(resp: Any, url: str) -> McpHttpStatusError:  # noqa: ANN401
    """The error for an httpx response's error status (its body read), naming the egress proxy's refusal when it refused."""
    # Imported here, in connection mode only: the settings mode never loads the egress client
    from ai.egress.client import proxy_refusal

    return McpHttpStatusError(status=resp.status_code, body=resp.content, url=url, refusal=proxy_refusal(resp))


def _safe_read_http_error(e: urllib.error.HTTPError) -> bytes:
    try:
        return e.read()  # type: ignore[no-any-return]
    except Exception:
        return b''


def _get_header(headers: Dict[str, str], name: str) -> str | None:
    lname = name.lower()
    for k, v in headers.items():
        if str(k).lower() == lname:
            s = str(v).strip()
            return s or None
    return None


def _parse_jsonrpc_response_body(*, body: bytes, req_id: str) -> Any:  # noqa: ANN401
    if not body:
        raise McpProtocolError('Empty response body for JSON-RPC request')
    try:
        obj = json.loads(body.decode('utf-8'))
    except Exception as e:
        raise McpProtocolError(f'Invalid JSON response: {body[:200]!r}') from e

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
