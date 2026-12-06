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

- Reads the selected transport and its connection settings from the resolved
  config (the active transport branch is flattened in: commandLine for stdio,
  endpoint/headers/bearer for streamable-http, sse_endpoint/headers/bearer
  for the legacy SSE transport)
- An HTTP transport runs in one of two modes (``authMode``): the settings
  mode (the default, every pipe saved before the choice existed) reaches the
  endpoint with the bearer token and headers as configured; the connection
  mode reaches the node's MCP server connection through the egress proxy,
  sending only the endpoint's path and query, and holds no token. Butterbase
  (``authMode`` a constant, ``when-no-bearer``) is in the connection mode
  when its API key is left empty
- Builds MCP clients of that transport; it keeps none. The session is the
  caller's working area: the instance starts it (or rejoins a remote one by
  the id kept in the caller's node state) and holds it for one request
- Discovers tools at startup via tools/list on a session of its own, ended at
  once, and caches the catalog: the same for every caller of the configuration
- Re-reads the catalog on every discovery query and on every lookup miss
  (rate-limited, through the asking request's session), so tools added or
  renamed on a running server become callable without restarting the engine
  (issue #1402)
- Passes configured environment variables to a stdio server, and exposes only
  the allowed tools when a call sets an allow list (a per-call parameter the
  instance reads and passes in; the cached catalog itself stays whole)
"""

from __future__ import annotations

import hashlib
import json
import re
import shlex
import threading
import time
import urllib.parse
from typing import Any, Callable, Dict, List, Optional

from rocketlib import IGlobalBase, warning

from .mcp_stdio_client import McpStdioClient, McpToolDef
from .mcp_sse_client import McpSseClient
from .mcp_streamable_http_client import McpStreamableHttpClient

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


def _headers(cfg, bearer: str) -> Optional[Dict[str, str]]:
    """The HTTP headers of the active transport branch, with the bearer token applied."""
    raw = cfg.get('headers') or None
    if raw is not None and not (hasattr(raw, 'get') and hasattr(raw, 'items')):
        raise Exception('mcp_client headers must be a dictionary of strings')
    headers = {str(k): str(v) for k, v in raw.items()} if raw else None
    if bearer:
        headers = dict(headers or {})
        headers['Authorization'] = f'Bearer {bearer}'
    return headers


#: ``authMode`` of a service whose connection mode is its bearer token left empty (Butterbase's constant):
#: a token set is the settings mode, none is the connection
WHEN_NO_BEARER = 'when-no-bearer'

#: What the node says when the server gave it no connection because its bearer read as set, yet it is empty here
_SAVED_EMPTY = (
    'the bearer token is saved empty (or its variable is empty), so this pipe was given no connection: '
    'clear the variable reference to use the connection, or give the variable the token; '
    'a token saved empty is fixed by saving the pipe again'
)


def _uses_connection(cfg) -> bool:
    """Whether an HTTP transport's config is in the connection mode.

    ``authMode`` says it: ``connection`` (mcp_client's choice) is the
    connection mode, ``settings`` or none (every pipe saved before it) the
    settings mode, unchanged. Butterbase's constant ``when-no-bearer`` makes
    the bearer decide, as the service's ``credentials.when`` does: empty is
    the connection mode.
    """
    mode = str(cfg.get('authMode') or 'settings').strip()
    if mode == WHEN_NO_BEARER:
        return not str(cfg.get('bearer') or '').strip()
    return mode == 'connection'


def _path_and_query(endpoint: str) -> str:
    """An endpoint URL's path and query: where the connection mode sends under the connection's URL.

    Its scheme, host and port are dropped (the connection names the server),
    and so is a fragment. The path starts with exactly one ``/``, so it can
    never read as a URL of another host.
    """
    parts = urllib.parse.urlsplit(endpoint)
    path = '/' + parts.path.lstrip('/')
    return path + (f'?{parts.query}' if parts.query else '')


def _env(cfg) -> Optional[Dict[str, str]]:
    """The environment variables of the stdio branch, as strings; None when none are set."""
    raw = cfg.get('env') or None
    if raw is not None and not (hasattr(raw, 'get') and hasattr(raw, 'items')):
        raise Exception('mcp_client env must be a dictionary of strings')
    return {str(k): str(v) for k, v in raw.items()} if raw else None


class IGlobal(IGlobalBase):
    """Global state for mcp_client: how to reach the server, and its tool catalog keyed by original tool name."""

    def beginGlobal(self) -> None:
        """Read the transport and its settings, then read the catalog once on a session ended at once."""
        # Step 1: the resolved config: the transport branch, its endpoint required by the
        # schema. serverName is the call's namespace over the catalog, not the control's
        cfg = self.config
        self.transport = cfg.transport

        try:
            # Step 2: what a client of the transport is built from. In the settings
            # mode the bearer token reaches the node through its config (a
            # ${ROCKETRIDE_MCP_CLIENT_BEARER} reference resolved per call); in the
            # connection mode the node holds none: the egress proxy writes the
            # connection's token into each request
            if self.transport == 'stdio':
                parts = shlex.split(cfg.commandLine)
                if not parts:
                    raise Exception('mcp_client commandLine must not be empty')
                self._client_args = {'command': parts[0], 'args': parts[1:], 'env': _env(cfg)}
            elif _uses_connection(cfg):
                # The connection mode: the server and its token are the node's connection's
                self._client_args = self._connection_args(cfg)
            else:
                headers = _headers(cfg, str(cfg.get('bearer') or '').strip())
                endpoint = (cfg.sse_endpoint if self.transport == 'sse' else cfg.endpoint).strip()
                key = 'sse_endpoint' if self.transport == 'sse' else 'endpoint'
                self._client_args = {key: endpoint, 'headers': headers}

            # Step 3: how long a remote session stays its caller's, and the name it
            # is kept under in the caller's state: the endpoint and every header,
            # hashed, so no token appears there. In the connection mode the proxy's
            # client is no part of it, and the connection's id is: a session is
            # never rejoined on another connection's server
            keep = cfg.get('sessionKeepMinutes')
            self.session_keep_minutes = DEFAULT_SESSION_KEEP_MINUTES if keep is None else int(keep)
            if 'http' in self._client_args:
                args = {name: value for name, value in self._client_args.items() if name != 'http'}
                shape = json.dumps([self.transport, args, self._connection_id], sort_keys=True)
            else:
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
            self._close_http()
            warning(str(e))
            raise

    def endGlobal(self) -> None:
        """Drop the catalog; no session is held here. The connection mode's proxy client is closed."""
        self._tools_by_original = {}
        self._close_http()

    def _connection_args(self, cfg) -> Dict[str, Any]:
        """What a client of an HTTP transport is built from in the connection mode: the proxy's client and a path.

        The client is ``ai.egress.client.http_client`` on the node's
        connection: its base URL is the connection at the egress proxy, its
        hook adds the label and the engine's token, and the proxy sends each
        request to the connection's server with the connection's token. The
        endpoint setting gives only its path and query (its server is the
        connection's); the headers setting goes as it is, with no bearer.

        Raises:
            Exception: A bearer token is set as well: the connection holds the token in this mode.
        """
        # Step 1: no token of the node's own beside the connection's
        if str(cfg.get('bearer') or '').strip():
            raise Exception(
                'mcp_client: the connection mode takes no bearer token: clear Bearer token, '
                "the node's MCP server connection holds the token"
            )

        # Step 2: the connection's client at the proxy. Imported here: the settings mode never loads the egress client
        from ai.egress.client import http_client

        try:
            credential = self.server.credential()
        except Exception as e:
            # A bearer that the server read as set (a variable's reference) and that is empty here:
            # the server gave no connection, and the message says what to do
            from rocketlib import NoConnectionError

            if isinstance(e, NoConnectionError) and str(cfg.get('authMode') or '') == WHEN_NO_BEARER:
                raise NoConnectionError(f'mcp_client: {_SAVED_EMPTY}') from e
            raise
        self._connection_id = credential.connection

        # Step 3: the endpoint's path and query under the connection's URL
        endpoint = (cfg.sse_endpoint if self.transport == 'sse' else cfg.endpoint).strip()
        key = 'sse_endpoint' if self.transport == 'sse' else 'endpoint'
        return {
            key: _path_and_query(endpoint),
            'headers': _headers(cfg, ''),
            'http': http_client(credential, follow_redirects=True),
        }

    def _close_http(self) -> None:
        """Close the connection mode's proxy client, if one was built; the settings mode holds none."""
        http = (getattr(self, '_client_args', None) or {}).get('http')
        if http is not None:
            http.close()

    # ------------------------------------------------------------------
    # Sessions: built here, held by the request
    # ------------------------------------------------------------------

    @property
    def keeps_sessions(self) -> bool:
        """Whether a caller's session outlives a request: a remote (streamable-http) one with a keep time.

        A stdio server is a child process of one engine and a legacy SSE
        session lives as long as its open stream: neither can be reached
        again from another request or engine, so each is one request's.
        """
        return self.transport == 'streamable-http' and self.session_keep_minutes > 0

    def new_client(self) -> Any:  # noqa: ANN401
        """An MCP client of the configured transport, not started: a stdio one spawns its server on start."""
        if self.transport == 'stdio':
            return McpStdioClient(**self._client_args, process=self.process)
        if self.transport == 'sse':
            # Legacy HTTP+SSE transport
            return McpSseClient(**self._client_args, process=self.process)
        return McpStreamableHttpClient(**self._client_args)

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
                warning(f"mcp_client '{label}': tool catalog refresh ({reason}) failed: {e}")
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
