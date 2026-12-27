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
MCP tool client node - global (shared) state.

- Reads how to reach the server from the node's connection, which it always
  takes: the MCP Client's MCP server connection, whose credential mode is the
  transport (the URL, bearer token, headers and CA of streamableHttp or sse;
  the command line and environment variables of stdio), or the Butterbase
  preset's Butterbase connection (its key, and the /mcp endpoint of its
  server). The node's own config holds only the tools' namespace, the allowed
  tools and the session keep time
- Builds one pooled HTTP client for the two HTTP transports (none for stdio),
  closed in endGlobal, which every MCP client it builds borrows; every request
  it sends is held to the connection's origin
- Builds MCP clients of that transport; it keeps none. The session is the
  caller's working area: the instance starts it (or rejoins a remote one by
  the id kept in the caller's node state) and holds it for one request
- Discovers tools at startup via tools/list on a session of its own, ended at
  once, and caches the catalog: the same for every caller of the configuration
- Re-reads the catalog on every discovery query and on every lookup miss
  (rate-limited, through the asking request's session), so tools added or
  renamed on a running server become callable without restarting the engine
  (issue #1402)
- Passes the connection's environment variables to a stdio server, and exposes
  only the allowed tools when a call sets an allow list (a per-call parameter
  the instance reads and passes in; the cached catalog itself stays whole)
"""

from __future__ import annotations

import hashlib
import json
import re
import shlex
import threading
import time
from urllib.parse import urlsplit, urlunsplit
from http.cookiejar import CookieJar, DefaultCookiePolicy
from typing import Any, Callable, Dict, List, NamedTuple, Optional

import httpx

# httpx's own URL, by a name of its own: what an endpoint's path is on the wire (``_endpoint_origin``)
from httpx import URL as _WireUrl, InvalidURL

from rocketlib import IGlobalBase, warning

from ai.common.egress_chat import sanitize_provider_message
from ai.common.utils import refuse_url_login

from .mcp_stdio_client import McpStdioClient, McpToolDef
from .mcp_sse_client import McpSseClient
from .mcp_streamable_http_client import McpStreamableHttpClient, set_header

#: One request's MCP session, started (or rejoined) when first asked for
Session = Callable[[], Any]

#: Minutes a remote session stays the caller's when the configuration sets none
DEFAULT_SESSION_KEEP_MINUTES = 30

# The catalog is re-read from the server on every discovery query (a new
# agent instance building its tool list, or the agent host re-querying this
# node after a miss) and on every lookup miss - but at most this often, so a
# burst of queries or repeated misses for one unknown tool (schema lookup,
# then invoke) costs the server a single tools/list.
REFRESH_MIN_INTERVAL_S = 1.0


def _monotonic() -> float:
    """Clock used for the refresh rate limit.

    Indirection on purpose: tests drive this instead of patching
    ``time.monotonic`` on the stdlib module, which is process-wide and would
    reach anything else relying on it.
    """
    return time.monotonic()


class ToolUnavailableError(Exception):
    """A tool the agent asked for is not on the MCP server, even after a
    catalog refresh. Distinct from a transport failure so callers can tell
    "this tool does not exist" from "the server did not answer".
    """


#: An HTTP header name (RFC 9110 token)
_HEADER_NAME = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")

#: An environment variable name as a shell writes one
_ENV_NAME = re.compile(r'[A-Za-z_][A-Za-z0-9_]*')

#: The MCP server connection's credential modes (its ``credentialMode``): the transport the node reaches the server by
STREAMABLE_HTTP = 'streamableHttp'
SSE = 'sse'
STDIO = 'stdio'
_TRANSPORTS = (STREAMABLE_HTTP, SSE, STDIO)

#: What a person does with a login found in the connection's URL
_TOKEN_IN_ITS_FIELD = "remove it, and put the token in the connection's bearer token or headers"

#: What a person does with a login found in an argument of the connection's command line
_SECRET_IN_THE_ENVIRONMENT = (
    "remove it, and give the server the secret in the connection's environment variables, which are kept secret"
)


def _secret_lines(text: Any, separator: str, valid: re.Pattern, what: str) -> Dict[str, str]:
    """
    Read a connection's secret text field, one ``name<separator>value`` per line; blank lines are skipped.

    Args:
        text: The field's value.
        separator: ``:`` for headers, ``=`` for environment variables.
        valid: What a name must match.
        what: How a refusal names the field.

    Returns:
        The names and values, each stripped of the spaces around it; a name given twice keeps its last value.

    Raises:
        Exception: A line has no separator or a name that is not valid; the message names the line, never a value.
    """
    read: Dict[str, str] = {}
    for number, line in enumerate(str(text or '').splitlines(), 1):
        if not line.strip():
            continue
        name, sep, value = line.partition(separator)
        name = name.strip()
        if not sep or not valid.fullmatch(name):
            raise Exception(
                f"mcp_client: line {number} of the mcp connection's {what} is not written as NAME{separator} value"
            )
        read[name] = value.strip(' \t')
    return read


def _headers(connection_headers: Optional[Dict[str, str]], bearer: str) -> Optional[Dict[str, str]]:
    """
    The HTTP headers every request sends: the connection's headers, with its bearer token over them.

    Args:
        connection_headers: The connection's headers (``_secret_lines`` already stripped each value of the spaces
            and tabs around it, which HTTP itself ignores and h11 refuses quoting the value), None for none.
        bearer: The connection's bearer token, '' for none.

    Returns:
        The headers, or None when there are none.

    Raises:
        Exception: A header holds a control character; never quotes a value.
    """
    headers = dict(connection_headers) if connection_headers else None
    if bearer:
        headers = dict(headers or {})
        set_header(headers, 'Authorization', f'Bearer {bearer}')
    # A control character in a value makes the HTTP library refuse the request with the whole
    # value in its message, which may be a key: refused here, naming the header, never its value
    for name, value in (headers or {}).items():
        if _has_control_character(value) or _has_control_character(name):
            raise Exception(
                f'mcp_client header {name!r} holds a control character (a line break or similar); remove it'
                if not _has_control_character(name)
                else 'mcp_client: a header name holds a control character (a line break or similar); remove it'
            )
    return headers


def _has_control_character(text: str) -> bool:
    """Whether ``text`` holds a character an HTTP header may not carry (an ASCII control other than tab, or DEL)."""
    return any((ord(c) < 32 and c != '\t') or ord(c) == 127 for c in text)


#: Headers the node itself adds to a request, beside the configured ones: never sent off the endpoint's origin
_SESSION_HEADERS = ('Authorization', 'Mcp-Session-Id')

#: A URL's origin (scheme, host, port), as the SSE transport compares its message URL with its stream's
_origin = McpSseClient._origin


#: The Butterbase preset's provider (services.butterbase.json's protocol); it always takes its Butterbase connection
BUTTERBASE_PROVIDER = 'rocketride.tool_butterbase'

#: The Butterbase production server, the origin of a Butterbase connection with no custom endpoint
BUTTERBASE_SERVER = 'https://api.butterbase.ai'

#: The path of the Butterbase MCP endpoint under its connection's server
BUTTERBASE_MCP_PATH = '/mcp'


class Connection(NamedTuple):
    """An HTTP connection's endpoint, token and headers, the origin they may be sent to and its own CA."""

    bearer: str
    origin: Any  # ai.common.utils.ConnectionOrigin
    #: The connection's own CA (PEM), '' for none: with one, the client trusts it and the operator's only
    ca: str = ''
    #: The connection's headers, sent beside the token on the same origin; None for none
    headers: Optional[Dict[str, str]] = None
    #: The MCP endpoint the node calls (the Streamable HTTP endpoint, or the legacy transport's SSE URL)
    endpoint: str = ''


def _endpoint_origin(url: str) -> Any:  # noqa: ANN401 - ai.common.utils.ConnectionOrigin, imported late
    """
    The origin an MCP server connection's token may go to: its URL's server, under the path the URL sits in.

    The URL is the endpoint itself (``https://mcp.example.com/v1/mcp``), so the origin is its parent path
    (``https://mcp.example.com/v1``): a legacy server's message URL beside its SSE URL (``/messages`` beside
    ``/sse``) is on it, and the endpoint always is. The URL's query, if any, is no part of the origin.

    The URL is checked as written (a space, a backslash or a control character anywhere is refused), but the
    origin returned is the parent path's wire form: httpx sends a path's non-ASCII characters percent-encoded
    (``/équipe`` as ``/%C3%A9quipe``), and the request hook compares what it sends, segment by segment, so a
    prefix kept raw would refuse the connection's own endpoint.

    Raises:
        ConnectionOriginError: The URL names no http or https origin, or a path that could climb out of itself.
    """
    from ai.common.utils import ConnectionOrigin, ConnectionOriginError

    try:
        parts = urlsplit(url)
    except ValueError:
        raise ConnectionOriginError("The connection's URL is not a valid URL") from None
    parent = urlunsplit((parts.scheme, parts.netloc, parts.path.rpartition('/')[0], '', ''))
    # The URL itself, read raw against its raw parent: a space, a backslash or a control character anywhere is
    # refused here, before httpx would encode it away
    ConnectionOrigin.of(parent).require(url, "The connection's URL")
    # The same parent as httpx puts it on the wire, which is what the request hook reads
    try:
        wire = str(_WireUrl(parent))
    except InvalidURL:
        raise ConnectionOriginError("The connection's URL is not a valid URL") from None
    return ConnectionOrigin.of(wire)


def _refuse_off_origin(origin: Any) -> Callable[[httpx.Request], None]:
    """
    A request hook that refuses, before it is sent, any request off the connection's origin (redirects included).

    The refusal names no URL: the origin's own text is the endpoint's path, which can hold the key (a hosted server's
    ``/s/<key>/mcp``), and this error reaches the caller of a tool call, a tool list or a session reopened inside one
    unsanitized, where an agent hands its text to the model.
    """
    from ai.common.utils import ConnectionOriginError

    def refuse(request: httpx.Request) -> None:
        try:
            origin.require(str(request.url), 'An MCP request URL')
        except ConnectionOriginError:
            raise ConnectionOriginError(
                "An MCP request URL is off the connection's server or path; the key is not sent"
            ) from None

    return refuse


def _open_http(
    endpoint: str, headers: Optional[Dict[str, str]], *, connection_origin: Any = None, connection_ca: str = ''
) -> httpx.Client:
    """The pooled HTTP client every MCP session of one caller uses over HTTP, built once and closed by endGlobal.

    It behaves as the urllib requests it replaces did, except that it reuses
    connections: it reads nothing from the environment (no proxy, no
    ``.netrc``), verifies TLS against the system's certificate store (so a
    self-hosted server behind a private CA keeps working), follows redirects,
    asks for no compression (an SSE stream arrives as it is sent), keeps no
    cookie from one request for the next, and sets no connection limit, so an
    open SSE stream never makes another request wait for a connection. Each
    request still carries its own headers and timeout.

    The node sends only to ``endpoint``'s origin (an SSE message URL on another
    is refused), so a request to any other origin is a redirect's: it leaves
    without the configured headers, the bearer token and the session id.

    The node always passes its connection's origin (``connection_origin``):
    every request is then held to it before it is sent, so a redirect, or a
    legacy message URL, off its server or outside its path is refused, not
    sent bare. Its trust is the connection's (``connection_httpx_kwargs``):
    the system's store and the operator's CA, or, when the connection gives
    its own CA (``connection_ca``), that CA and the operator's only, a public
    certificate refused in words. A client built with no origin keeps only
    the rule above.
    """
    # deferred: an engine-path import (a test may stand in for ai while the node loads)
    from ai.common.utils.outbound import connection_httpx_kwargs

    origin = _origin(endpoint)
    private = (*(headers or {}), *_SESSION_HEADERS)

    def keep_private_headers_home(request: httpx.Request) -> None:
        """Take the node's own headers off a request bound for another origin."""
        if _origin(str(request.url)) != origin:
            for name in private:
                request.headers.pop(name, None)

    # No connection limit: a legacy SSE session holds one GET open for its life and posts beside it, so with a capped
    # pool full of open streams the next request would wait until a session ends
    limits = httpx.Limits(max_connections=None, max_keepalive_connections=20)
    return httpx.Client(
        # The system's store with the operator's outbound CA and proxy when the install names them; on a connection
        # that gives its own CA, that CA and the operator's only. With no CA this is exactly
        # httpx_kwargs(system_store=True). Such a connection's keywords carry a transport, and a client given one
        # ignores its own limits, so the same limits go to that transport's pool too
        **connection_httpx_kwargs(
            connection_ca if connection_origin is not None else '', base='system', pinned=True, limits=limits
        ),
        follow_redirects=True,
        headers={'Accept-Encoding': 'identity'},
        cookies=CookieJar(policy=DefaultCookiePolicy(allowed_domains=[])),
        limits=limits,
        event_hooks={
            'request': ([_refuse_off_origin(connection_origin)] if connection_origin is not None else [])
            + [keep_private_headers_home]
        },
    )


def _transport(fields: Any) -> str:  # noqa: ANN401 - the connection's fields, a mapping
    """
    The transport an MCP server connection states: its credential mode, stored on the connection.

    Raises:
        Exception: The connection states no transport the node knows; nothing is inferred from its other fields.
    """
    mode = str(fields.get('credentialMode') or '').strip()
    if mode not in _TRANSPORTS:
        raise Exception(
            'mcp_client: the mcp connection states no transport the node knows (Streamable HTTP, legacy HTTP+SSE or '
            'STDIO); edit the connection and choose one'
        )
    return mode


def _http_connection(fields: Any) -> Connection:  # noqa: ANN401 - the connection's fields, a mapping
    """
    An HTTP transport's endpoint, token, headers, CA and origin, from the MCP server connection's fields.

    The URL is the endpoint itself (the Streamable HTTP endpoint, or the legacy transport's SSE URL); the token and
    the headers go only to its origin (``_endpoint_origin``). A server that asks for no secret has an empty token and
    no headers.

    Raises:
        Exception: The URL carries a login or names no usable origin, a header line is malformed, or the connection
            holds both a token and an Authorization header. Never quotes a secret or the URL.
    """
    from ai.common.utils import ConnectionOriginError

    url = str(fields.get('url') or '').strip()
    # A login in the URL would reach the server as a Basic header in place of the connection's token (httpx makes
    # one of it), and the URL is shown and logged as it is: refused, naming neither part
    refuse_url_login(url, "mcp_client: the mcp connection's URL", _TOKEN_IN_ITS_FIELD)
    try:
        origin = _endpoint_origin(url)
    except ConnectionOriginError as e:
        raise Exception(f'mcp_client: the mcp connection cannot be used: {e}') from None
    token = str(fields.get('bearer') or '').strip()
    headers = _secret_lines(fields.get('headers'), ':', _HEADER_NAME, 'headers') or None
    if token and any(name.lower() == 'authorization' for name in headers or {}):
        raise Exception(
            'mcp_client: the mcp connection holds both a bearer token and an Authorization header; keep one'
        )
    return Connection(token, origin, str(fields.get('caCertificate') or ''), headers, url)


def _stdio_args(fields: Any) -> Dict[str, Any]:  # noqa: ANN401 - the connection's fields, a mapping
    """
    What a STDIO client is built from: the MCP server connection's command line and environment variables.

    Returns:
        The command, its arguments, and the environment variables (None when the connection sets none).

    Raises:
        Exception: The command line is empty, an argument is a URL with a login, or an environment line is
            malformed. Never quotes a value.
    """
    parts = shlex.split(str(fields.get('commandLine') or ''))
    if not parts:
        raise Exception("mcp_client: the mcp connection's command line is empty")
    # A login written into an argument's URL would be shown with the connection's plain fields
    for part in parts:
        if '://' in part:
            refuse_url_login(
                part, "mcp_client: an argument of the mcp connection's command line", _SECRET_IN_THE_ENVIRONMENT
            )
    env = _secret_lines(fields.get('env'), '=', _ENV_NAME, 'environment variables') or None
    return {'command': parts[0], 'args': parts[1:], 'env': env}


class IGlobal(IGlobalBase):
    """Global state for mcp_client: how to reach the server, and its tool catalog keyed by original tool name."""

    #: The pooled HTTP client of the two HTTP transports, built in beginGlobal and closed in endGlobal; None for stdio
    _http: Optional[httpx.Client] = None
    #: The HTTP connection's endpoint, token and origin, set on the instance over HTTP only; None for stdio
    connection: Optional[Connection] = None

    def beginGlobal(self) -> None:
        """Read the transport and its settings from the connection, then the catalog on a session ended at once."""
        # Step 1: the resolved config holds only the node's own use of the server: serverName is the call's
        # namespace over the catalog, sessionKeepMinutes below. The server, its transport and every secret are the
        # connection's
        cfg = self.config

        try:
            # Step 2: what a client of the transport is built from, all of it the connection's
            if getattr(getattr(cfg, 'node', None), 'provider', '') == BUTTERBASE_PROVIDER:
                self.transport = STREAMABLE_HTTP
                connection = self._butterbase_connection()
            else:
                fields = self._connection_fields('mcp')
                self.transport = _transport(fields)
                connection = None if self.transport == STDIO else _http_connection(fields)
                if connection is None:
                    self._client_args = _stdio_args(fields)

            if connection is not None:
                # The connection's headers and token on every request; the one pooled HTTP client every session of
                # this caller borrows holds every request it sends to the connection's origin
                headers = _headers(connection.headers, connection.bearer)
                key = 'sse_endpoint' if self.transport == SSE else 'endpoint'
                self._client_args = {key: connection.endpoint, 'headers': headers}
                self.connection = connection
                self._http = _open_http(
                    connection.endpoint, headers, connection_origin=connection.origin, connection_ca=connection.ca
                )

            # Step 3: how long a remote session stays its caller's, and the name it
            # is kept under in the caller's state: the endpoint and every header,
            # hashed, so no token appears there
            keep = cfg.get('sessionKeepMinutes')
            self.session_keep_minutes = DEFAULT_SESSION_KEEP_MINUTES if keep is None else int(keep)
            shape = json.dumps([self.transport, self._client_args], sort_keys=True)
            self.session_area = hashlib.sha256(shape.encode('utf-8')).hexdigest()[:16]

            # Step 4: the catalog, read on a session of the global's own and
            # ended at once, so a bad endpoint or command stops the pipeline at
            # start and no caller's session is kept here
            probe = self.new_client()
            try:
                probe.start()
                self._cache_tools(probe.list_tools())
            finally:
                probe.stop()
        except Exception as e:
            # The node's own errors name no URL; a library's (an httpx error naming the host it could not parse,
            # an h11 error quoting a header value) may, so the log holds the text as the shared sanitizer leaves it
            said = sanitize_provider_message(str(e))
            warning(said)
            self._close_http()
            # An error whose text the sanitizer leaves as it was goes up unchanged; any other goes up as the
            # sanitized sentence, unchained, so neither the task's error nor a traceback carries the raw text
            if said == str(e):
                raise
            raise RuntimeError(f'MCP client could not start ({type(e).__name__}): {said}') from None

    def endGlobal(self) -> None:
        """Drop the catalog and close the pooled HTTP client; no session is held here. The connection goes too."""
        self._tools_by_original = {}
        self._close_http()
        self.__dict__.pop('connection', None)

    def _connection_fields(self, kind: str) -> Any:  # noqa: ANN401
        """
        The fields of the node's connection of ``kind``, fetched from the server.

        Raises:
            Exception: No connection to be had: the server's words, and what to do. Never quotes a secret.
        """
        try:
            return self.server.credentials(kind).fields
        except Exception as e:
            raise Exception(
                f'mcp_client reaches its server through a {kind} connection, but none could be had ({e}); pick one '
                "in this node's settings, or add one under Settings > Agent Connections"
            ) from None

    def _butterbase_connection(self) -> Connection:
        """
        The Butterbase preset's connection: its key, and the /mcp endpoint of its server, fetched from the server.

        The server is the connection's custom endpoint, or the production server when it names none; the key goes
        to that server only, under its path.

        Returns:
            The connection's key, origin, CA and endpoint.

        Raises:
            Exception: No connection to be had (the server's words, and what to do), an empty key, or a custom
                endpoint that names no usable origin. Never quotes the key.
        """
        from ai.common.utils import ConnectionOrigin, ConnectionOriginError

        fields = self._connection_fields('butterbase')
        token = str(fields.get('apikey') or '').strip()
        if not token:
            raise Exception("mcp_client: the butterbase connection's token is empty")
        try:
            origin = ConnectionOrigin.of(str(fields.get('customEndpoint') or '').strip() or BUTTERBASE_SERVER)
        except ConnectionOriginError as e:
            raise Exception(f'mcp_client: the butterbase connection cannot be used: {e}') from None
        # The origin's own URL: the server as compared, with no login and no trailing slash
        endpoint = origin.url.rstrip('/') + BUTTERBASE_MCP_PATH
        return Connection(token, origin, str(fields.get('caCertificate') or ''), None, endpoint)

    def _close_http(self) -> None:
        """Close the pooled HTTP client, if this transport has one."""
        http_client, self._http = self._http, None
        if http_client is not None:
            http_client.close()

    # ------------------------------------------------------------------
    # Sessions: built here, held by the request
    # ------------------------------------------------------------------

    @property
    def keeps_sessions(self) -> bool:
        """Whether a caller's session outlives a request: a remote (Streamable HTTP) one with a keep time.

        A stdio server is a child process of one engine and a legacy SSE
        session lives as long as its open stream: neither can be reached
        again from another request or engine, so each is one request's.
        """
        return self.transport == STREAMABLE_HTTP and self.session_keep_minutes > 0

    def new_client(self) -> Any:  # noqa: ANN401
        """An MCP client of the connection's transport, not started: a stdio one spawns its server on start."""
        if self.transport == STDIO:
            return McpStdioClient(**self._client_args, process=self.process)
        if self.transport == SSE:
            # Legacy HTTP+SSE transport
            return McpSseClient(**self._client_args, process=self.process, http_client=self._http)
        return McpStreamableHttpClient(**self._client_args, http_client=self._http)

    # ------------------------------------------------------------------
    # Tool cache + accessors for IInstance hooks
    # ------------------------------------------------------------------
    def _cache_tools(self, tools: List[McpToolDef]) -> None:
        """Replace the cached catalog atomically.

        Both maps are built locally and swapped in with plain attribute
        assignment, so a reader iterating the previous maps never observes a
        half-filled catalog.
        """
        by_original: Dict[str, McpToolDef] = {}
        for t in tools:
            by_original[t.name] = t
        self._tools_by_original = by_original
        self._catalog_fetched_at = _monotonic()

    def refresh_tools(self, session: Session, *, reason: str, min_age_s: float = 0.0, label: str = 'mcp') -> bool:
        """Re-read tools/list from the server, through the asking request's session, and swap the cache.

        ``session`` gives the request's started client; it is asked for only
        when a refresh is due, so a request whose catalog is fresh starts no
        session (for stdio, spawns no process) just to look.

        Returns True when the catalog was refreshed, False when the catalog
        is younger than ``min_age_s``, or no session could be had or the
        server did not answer (the previous catalog is kept in that case).
        Serialized so concurrent misses trigger one tools/list, not a
        stampede. Emits a warning naming the tools that appeared or
        disappeared, so a changed catalog is visible in the run.
        """
        lock = self.__dict__.setdefault('_refresh_lock', threading.Lock())
        with lock:
            # Step 1: a catalog read within the interval is served as it is
            fetched_at = getattr(self, '_catalog_fetched_at', None)
            if fetched_at is not None and min_age_s > 0 and (_monotonic() - fetched_at) < min_age_s:
                return False

            # Step 2: the request's session and the server's list; a failure keeps the old catalog
            try:
                tools = session().list_tools()
            except Exception as e:
                # As at start: the failure's text as the shared sanitizer leaves it, so no URL or key reaches the log
                why = sanitize_provider_message(str(e))
                warning(f"mcp_client '{label}': tool catalog refresh ({reason}) failed: {why}")
                return False

            # Step 3: swap the cache and say what changed, so a changed catalog is visible in the run
            before = set((getattr(self, '_tools_by_original', None) or {}).keys())
            self._cache_tools(tools)
            after = set(self._tools_by_original.keys())
            added, removed = sorted(after - before), sorted(before - after)
            if added or removed:
                warning(
                    f"mcp_client '{label}': tool catalog changed on refresh ({reason}); added={added} removed={removed}"
                )
            return True

    def list_namespaced_tools(
        self, session: Session, server_name: str, allowed: Optional[set] = None
    ) -> List[Dict[str, Any]]:
        """The catalog under one call's namespace (``server_name.tool``), refreshed through ``session`` when due.

        ``allowed`` is the call's allow list (``parse_allowed_tools``): when
        set, tools outside it are left out, so the agent never sees them, and
        a listed name the server does not offer is reported in a warning
        together with the names it does offer.
        """
        # Step 1: the catalog, re-read when older than the interval
        self.refresh_tools(session, reason='catalog query', min_age_s=REFRESH_MIN_INTERVAL_S, label=server_name)
        catalog = getattr(self, '_tools_by_original', None) or {}

        # Step 2: name the allowed tools the server does not offer
        if allowed is not None:
            missing = sorted(allowed - set(catalog))
            if missing:
                warning(
                    f"mcp_client '{server_name}': allowed tools not on the server: {missing}; "
                    f'server tools: {sorted(catalog)}'
                )

        # Step 3: the allowed tools under the call's namespace
        out: List[Dict[str, Any]] = []
        for name, tool in catalog.items():
            if allowed is not None and name not in allowed:
                continue
            out.append(
                {'name': f'{server_name}.{name}', 'description': tool.description, 'inputSchema': tool.inputSchema}
            )
        return out

    def get_tool(
        self, session: Session, *, server_name: str, tool_name: str, allowed: Optional[set] = None
    ) -> Optional[McpToolDef]:
        """One tool of the catalog by original name; ``server_name`` (the call's, already checked) labels a refresh.

        A name outside the call's ``allowed`` list is None, without a refresh.
        A miss refreshes the catalog through ``session``.
        """
        # Step 1: no refresh can make a tool outside allowedTools available
        if allowed is not None and tool_name not in allowed:
            return None

        # Step 2: the cached tool, or a refresh on a miss
        tool = (getattr(self, '_tools_by_original', None) or {}).get(tool_name)
        if tool is None:
            self.refresh_tools(
                session, reason=f'lookup miss for {tool_name!r}', min_age_s=REFRESH_MIN_INTERVAL_S, label=server_name
            )
            # Re-read whatever the attempt returned: False also means "another
            # thread refreshed inside the rate-limit window", and that refresh
            # may be the one carrying this tool.
            tool = (getattr(self, '_tools_by_original', None) or {}).get(tool_name)
        return tool

    def call_tool(
        self,
        session: Session,
        *,
        server_name: str,
        tool_name: str,
        arguments: Dict[str, Any],
        allowed: Optional[set] = None,
    ) -> Dict[str, Any]:
        """Call one tool on the request's session; ``server_name`` (the call's, already checked) names the server in errors.

        A tool outside the call's ``allowed`` list is refused as unknown and
        never sent to the server.
        """
        # Step 1: a tool the catalog does not know is refreshed once, then refused
        # loudly rather than handed to the server (whose "not found" a weak
        # planner narrates around).
        if self.get_tool(session, server_name=server_name, tool_name=tool_name, allowed=allowed) is None:
            known = sorted(
                name for name in (getattr(self, '_tools_by_original', None) or {}) if allowed is None or name in allowed
            )
            raise ToolUnavailableError(
                f"Tool {tool_name!r} is not available on MCP server '{server_name}' "
                f'(catalog refreshed; known tools: {known})'
            )

        # Step 2: the call, on the request's own session
        return session().call_tool(name=tool_name, arguments=arguments or {})


def parse_allowed_tools(raw: Any) -> Optional[set]:
    """Read the allowed tool names from a call's settings.

    Accepts the config panel's rows (``[{'toolName': ...}]``), a list of
    names, or a string of names separated by commas or newlines. Returns
    ``None`` when no names are set, which allows every tool. An entry that is
    neither a name nor a row, or a row whose ``toolName`` is not a string,
    raises ``ValueError``: dropping it could leave the list empty and so
    expose every tool.
    """
    if raw is None or raw == '':
        return None
    if not isinstance(raw, (str, list)):
        # An engine JSON value (IJson) prints as its JSON text.
        try:
            raw = json.loads(str(raw))
        except (json.JSONDecodeError, ValueError) as e:
            raise ValueError(f'allowedTools is malformed and cannot be parsed: {e}') from e
    if isinstance(raw, str):
        stripped = raw.strip()
        if stripped.startswith(('[', '{')):
            try:
                raw = json.loads(stripped)
            except (json.JSONDecodeError, ValueError) as e:
                raise ValueError(f'allowedTools is malformed and cannot be parsed: {e}') from e
        else:
            raw = re.split(r'[,\n]', stripped)
    if not isinstance(raw, list):
        raise ValueError('allowedTools must be a list of tool names')
    names = set()
    for item in raw:
        if hasattr(item, 'get'):
            # A blank row is ignored, but a row naming its tool under another
            # key must not leave the list empty and expose every tool.
            if item and item.get('toolName') is None:
                raise ValueError(f'allowedTools row {item!r} has no toolName')
            row, item = item, item.get('toolName')
            if item is not None and not isinstance(item, str):
                raise ValueError(f'allowedTools row {row!r} has a toolName that is not a string')
        elif not isinstance(item, str):
            raise ValueError(f'allowedTools entry {item!r} is not a tool name')
        name = str(item or '').strip()
        if name:
            names.add(name)
    return names or None
