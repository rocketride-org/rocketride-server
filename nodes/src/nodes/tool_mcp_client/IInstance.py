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
MCP tool client node instance.

Uses the dynamic tools escape hatch — tools are discovered at runtime from
the external MCP server, not declared with @tool_function decorators.

The MCP session is the caller's working area, started when the request first
needs it and held by the request. A remote (streamable-http) session is kept
for the caller's later requests by the ``Mcp-Session-Id`` saved in the caller's
node state, for the configured keep time. A stdio server (a child process of
this engine) and a legacy SSE session (an open stream) cannot be reached again
from another request or engine: each is one request's, ended when it ends.
"""

from __future__ import annotations

import threading
from typing import Any, Callable, Dict, Optional

from rocketlib import IInstanceBase, warning

from .IGlobal import IGlobal, parse_allowed_tools
from .mcp_schema import strip_synthesized_args
from .mcp_streamable_http_client import McpHttpStatusError

_FRAMEWORK_KEYS = frozenset({'security_context'})


class IInstance(IInstanceBase):
    IGlobal: IGlobal

    # This request's MCP client, started (or rejoined) when first needed; the
    # lock starts it once, since agents issue parallel tool calls. ``_rejoined``
    # says the session came from the caller's state, so a 404 means it ended
    _client: Any = None
    _rejoined: bool = False
    _session_lock: Optional[threading.Lock] = None

    def beginInstance(self) -> None:
        """Start the request with no session; the first call that needs one starts or rejoins it."""
        # Step 1: nothing is started (no process spawned) until a call needs the server
        self._client = None
        self._rejoined = False
        self._session_lock = threading.Lock()

    def endInstance(self) -> None:
        """End this request's session unless it is kept for the caller: a stdio server process is terminated here."""
        # Step 1: the request lets go of its client
        client, self._client = self._client, None
        if client is None:
            return

        # Step 2: a kept remote session stays on the server for the caller's
        # next request; anything else is ended now: a stdio server's process is
        # terminated, an SSE stream closed, an unkept remote session deleted
        if self.IGlobal.keeps_sessions:
            return
        try:
            client.stop()
        except Exception as e:
            warning(f'mcp_client: could not end the MCP session: {e}')

    def _state_key(self) -> str:
        """The caller's node-state key that holds the id of this configuration's remote session."""
        return f'mcp_client.session.{self.IGlobal.session_area}'

    def _session(self) -> Any:  # noqa: ANN401
        """This request's started client: the caller's kept remote session rejoined, or a new session."""
        glb = self.IGlobal
        with self._session_lock:
            # Step 1: a request that already has its session keeps it
            if self._client is not None:
                return self._client

            # Step 2: a kept remote session is rejoined by the id in the caller's
            # state, and its keep time restarted; the server answers 404 if it ended
            saved = self.state.get(self._state_key()) if glb.keeps_sessions else None
            if saved:
                client = glb.new_client()
                client.attach(saved)
                self.state.put(self._state_key(), saved, ttl=glb.session_keep_minutes * 60)
                self._client, self._rejoined = client, True
                return client

            # Step 3: otherwise a new session, its id saved when it is kept for the caller
            self._client, self._rejoined = self._start(), False
            return self._client

    def _start(self) -> Any:  # noqa: ANN401
        """Start a new session of the configured transport, saving its id when the caller keeps it."""
        # Step 1: start it; one that fails half way (a stdio process that never
        # answered initialize) is stopped at once, so no process is left behind
        glb = self.IGlobal
        client = glb.new_client()
        try:
            client.start()
        except Exception:
            try:
                client.stop()
            except Exception as e:
                warning(f'mcp_client: could not stop a session that failed to start: {e}')
            raise

        # Step 2: a kept remote session's id goes into the caller's state for their later requests
        session_id = getattr(client, 'session_id', None) if glb.keeps_sessions else None
        if session_id:
            self.state.put(self._state_key(), session_id, ttl=glb.session_keep_minutes * 60)
        return client

    def _rejoined_session_ended(self) -> None:
        """Replace a rejoined session the server no longer has with a new one, saved in its place."""
        # Step 1: only the session this request rejoined; another thread may have replaced it already
        with self._session_lock:
            if self._rejoined:
                self._client, self._rejoined = self._start(), False

    def _with_session(self, call: Callable[[], Any]) -> Any:  # noqa: ANN401
        """Run ``call``; when a rejoined session turns out to have ended on the server, once more on a new one."""
        # Step 1: the call on this request's session
        try:
            return call()
        except McpHttpStatusError as e:
            # Step 2: a 404 on a rejoined session means the server ended it:
            # start a new one, as the protocol says, and call again
            if e.status != 404 or not self._rejoined:
                raise
            self._rejoined_session_ended()
            return call()

    def _server_name(self) -> str:
        """This call's namespace for the server's tools."""
        return self.settings.serverName.strip()

    def _allowed_tools(self) -> Optional[set]:
        """This call's allow list: the tool names it may see and call, or None for every tool."""
        # The Butterbase preset declares no allow list, so its settings have no such key
        return parse_allowed_tools(getattr(self.settings, 'allowedTools', None))

    def _tool_query_dynamic(self) -> list:
        """Return tools discovered from the MCP server, under this call's namespace and allow list."""
        # Step 1: the catalog, refreshed through this request's session only when due
        return self.IGlobal.list_namespaced_tools(self._session, self._server_name(), self._allowed_tools())

    def _tool_invoke_dynamic(self, *, tool_name: str, input_obj: Any) -> Any:
        """Dispatch a tool call to the MCP server, on this request's session."""
        # Step 1: the call must name this node's server
        server_name, bare_tool = _split_tool_name(tool_name)
        configured = self._server_name()
        if server_name != configured:
            raise Exception(f'Unknown MCP serverName {server_name!r} (this node configured as {configured!r})')
        allowed = self._allowed_tools()

        # Step 2: the arguments, without what the framework injected
        if input_obj is None:
            arguments: Dict[str, Any] = {}
        elif isinstance(input_obj, dict):
            # Drop framework-injected keys. A placeholder is removed only for a
            # cached tool whose schema normalization actually synthesized it;
            # ``rr_no_args`` remains a valid real MCP argument otherwise.
            arguments = {k: v for k, v in input_obj.items() if k not in _FRAMEWORK_KEYS}
            tool = self.IGlobal.get_tool(self._session, server_name=server_name, tool_name=bare_tool, allowed=allowed)
            if tool is not None and getattr(tool, 'has_synthesized_noop_arg', False):
                arguments = strip_synthesized_args(arguments)
        else:
            raise ValueError('Tool input must be a JSON object (dict)')

        # Step 3: the call, on a new session if a rejoined one turns out to have ended
        return self._with_session(
            lambda: self.IGlobal.call_tool(
                self._session, server_name=server_name, tool_name=bare_tool, arguments=arguments, allowed=allowed
            )
        )


def _split_tool_name(tool_name: str) -> tuple[str, str]:
    """Split ``'server.tool'`` into ``('server', 'tool')``."""
    s = (tool_name or '').strip()
    if '.' not in s:
        raise ValueError(f'Tool name must be namespaced as `server.tool`; got {tool_name!r}')
    server, bare = s.split('.', 1)
    server = server.strip()
    bare = bare.strip()
    if not server or not bare:
        raise ValueError(f'Tool name must be namespaced as `server.tool`; got {tool_name!r}')
    return server, bare
