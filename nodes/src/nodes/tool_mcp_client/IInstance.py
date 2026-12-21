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
from contextlib import contextmanager
from typing import Any, Callable, Dict, Iterator, Optional

from ai.common.egress_chat import sanitize_provider_message
from rocketlib import IInstanceBase, warning

from .IGlobal import IGlobal, parse_allowed_tools
from .mcp_schema import strip_synthesized_args
from .mcp_streamable_http_client import McpHttpStatusError

_FRAMEWORK_KEYS = frozenset({'security_context'})


class IInstance(IInstanceBase):
    IGlobal: IGlobal

    # This request's MCP client, started (or rejoined) when first needed; the
    # lock starts it once, since agents issue parallel tool calls
    _client: Any = None
    _session_lock: Optional[threading.Lock] = None

    def beginInstance(self) -> None:
        """Start the request with no session; the first call that needs one starts or rejoins it."""
        # Step 1: nothing is started (no process spawned) until a call needs the server
        self._client = None
        self._session_lock = threading.Lock()

    def endInstance(self) -> None:
        """End this request's session unless it is kept for the caller: a stdio server process is terminated here."""
        # Step 1: the request lets go of its client
        client, self._client = self._client, None
        if client is None:
            return

        # Step 2: a kept remote session stays on the server for the caller's
        # next request, its keep time counted from now, the end of its last
        # request; anything else is ended now: a stdio server's process is
        # terminated, an SSE stream closed, an unkept remote session deleted
        if self.IGlobal.keeps_sessions:
            self._keep(getattr(client, 'session_id', None), getattr(client, 'protocol_version', None))
            return
        try:
            client.stop()
        except Exception as e:
            warning(f'mcp_client: could not end the MCP session: {sanitize_provider_message(str(e))}')

    def _keep(
        self, session_id: Optional[str], protocol_version: Optional[str] = None
    ) -> tuple[Optional[str], Optional[str]]:
        """Restart the keep time of ``session_id`` while the caller's state still names it; return ``(id, version)``.

        The saved id expires its keep time after its last write, and the
        writes happen when a request starts or rejoins the session: without
        this one, a long request would shorten the keep time by its own
        length. The check and the write are one read-modify-write under the
        key's lock, so a session another request of the caller saved since
        is never replaced, and its id and bound protocol version are returned
        instead, for a request about to rejoin ``session_id`` to rejoin that
        one; an id that expired meanwhile is saved again, the session being
        the caller's still. A failure only shortens the keep time, so it is
        logged and ``(session_id, protocol_version)`` returned.
        """
        # Step 1: no session id (a server that keeps none) has nothing to keep
        if not session_id:
            return session_id, None

        # Step 2: the conditional rewrite with the full keep time; an id another request saved since is left as it
        # is and returned with its bound protocol version, so the caller's requests all use that session
        key = self._state_key()
        ttl = self.IGlobal.session_keep_minutes * 60
        resolved_pv = protocol_version
        try:
            with self._session_locks(key):
                saved = self.state.get(key)
                if saved and saved != session_id:
                    return saved, self._saved_protocol_version(saved)
                pv = protocol_version or self._saved_protocol_version(session_id)
                resolved_pv = pv
                self.state.put(key, session_id, ttl=ttl)
                self._save_protocol_version(session_id, pv, ttl)
                return session_id, pv
        except Exception as e:
            warning(f'mcp_client: could not keep the MCP session for the caller: {sanitize_provider_message(str(e))}')
        return session_id, resolved_pv

    def _state_key(self) -> str:
        """The caller's node-state key that holds the id of this configuration's remote session."""
        return f'mcp_client.session.{self.IGlobal.session_area}'

    def _protocol_key(self) -> str:
        """The caller's node-state key that binds the negotiated protocol version to the kept session."""
        return f'{self._state_key()}.protocol'

    @contextmanager
    def _session_locks(self, key: str) -> Iterator[None]:
        """Hold the session id key and then its protocol key, so a write of either is fenced by its own lease.

        The state fences a write only of a key the writer locked: holding the id key alone would let a
        claimant whose lease ran out overwrite or delete the binding a newer claimant saved. Always this
        order, the id key first, so two requests never wait on each other's second lock.
        """
        with self.state.lock(key), self.state.lock(self._protocol_key()):
            yield

    def _saved_protocol_version(self, session_id: str) -> Optional[str]:
        """Return the protocol version bound to ``session_id`` in caller state, or None when absent/mismatched."""
        try:
            saved = self.state.get(self._protocol_key())
        except Exception:
            return None
        if isinstance(saved, dict) and saved.get('session_id') == session_id:
            pv = saved.get('protocol_version')
            if isinstance(pv, str) and pv.strip():
                return pv.strip()
        return None

    def _save_protocol_version(self, session_id: str, protocol_version: Optional[str], ttl: int) -> None:
        """Best-effort bind ``protocol_version`` to ``session_id`` in caller state alongside the session id."""
        if not protocol_version:
            return
        try:
            self.state.put(
                self._protocol_key(),
                {'session_id': session_id, 'protocol_version': protocol_version},
                ttl=ttl,
            )
        except Exception as e:
            warning(
                'mcp_client: could not keep the MCP session protocol version for the caller: '
                f'{sanitize_provider_message(str(e))}'
            )

    def _session(self) -> Any:  # noqa: ANN401
        """This request's started client: the caller's kept remote session rejoined, or a new session."""
        glb = self.IGlobal
        with self._session_lock:
            # Step 1: a request that already has its session keeps it
            if self._client is not None:
                return self._client

            # Step 2: a kept remote session is rejoined by the id in the caller's state, its keep time restarted
            # first; that check runs again under the key's lock, so a session another request of the caller saved
            # since this read is the one rejoined; the server answers 404 if it ended
            seen = self.state.get(self._state_key()) if glb.keeps_sessions else None
            if seen:
                kept_id, kept_pv = self._keep(seen)
                self._client = self._rejoin(kept_id, kept_pv)
                return self._client

            # Step 3: otherwise a new session, claimed for the caller when it is kept
            self._client = self._start(seen)
            return self._client

    def _rejoin(self, session_id: str, protocol_version: Optional[str] = None) -> Any:  # noqa: ANN401
        """A client of the caller's kept remote session ``session_id``, attached to it without initializing."""
        # Step 1: every request of the client names the session; the server answers 404 if it ended
        client = self.IGlobal.new_client()
        if protocol_version:
            client.attach(session_id, protocol_version=protocol_version)
        else:
            client.attach(session_id)
        return client

    def _start(self, seen: Optional[str]) -> Any:  # noqa: ANN401
        """Start a new session of the configured transport; return the client the request uses.

        A kept remote session is claimed for the caller: its id is saved,
        unless another request of the caller saved one since this request
        looked (``seen``: the id it found ended, or None). The start runs
        outside the state lock, since an initialize is two requests to the
        server and can outlast the lock's lease, so two first requests of one
        caller can each start a session. The one saved first wins: the other
        request rejoins it and ends its own, so the caller keeps one session
        and none is left on the server that no request will end.
        """
        # Step 1: start it; one that fails half way (a stdio process that never
        # answered initialize) is stopped at once, so no process is left behind
        glb = self.IGlobal
        client = glb.new_client()
        try:
            client.start()
        except Exception:
            self._stop(client, 'a session that failed to start')
            raise

        # Step 2: a session nobody keeps (stdio, SSE, a keep time of 0, a server that gives no id) is this request's
        session_id = getattr(client, 'session_id', None) if glb.keeps_sessions else None
        if not session_id:
            return client
        protocol_version = getattr(client, 'protocol_version', None)

        # Step 3: claim it for the caller; a claim that fails ends the session, unless its id was saved after all
        try:
            winner = self._claim(session_id, seen, protocol_version)
        except Exception:
            self._stop_unclaimed(client, session_id)
            raise
        if winner is None:
            return client

        # Step 4: another request of the caller saved its session first: this request rejoins that one and ends
        # its own, which no state names
        winner_id, winner_pv = winner
        self._stop(client, 'a session started alongside the one another request of the caller saved')
        return self._rejoin(winner_id, winner_pv)

    def _claim(
        self, session_id: str, seen: Optional[str], protocol_version: Optional[str] = None
    ) -> Optional[tuple[str, Optional[str]]]:
        """Save ``session_id`` as the caller's session; return ``(id, version)`` another request saved first, if any.

        The read and the writes are one read-modify-write under the id and
        protocol keys' locks, the ones ``_keep`` takes, so of two first
        requests the second reads the first one's id and bound protocol
        version and rejoins it, and a claimant whose lease ran out can write
        neither key.
        """
        # Step 1: an id saved since this request looked, and not by it, is a concurrent request's: it wins
        key = self._state_key()
        ttl = self.IGlobal.session_keep_minutes * 60
        with self._session_locks(key):
            saved = self.state.get(key)
            if saved and saved not in (seen, session_id):
                return saved, self._saved_protocol_version(saved)

            # Step 2: bind the protocol version before publishing the session id so a failed
            # or quota-limited second write never leaves a reusable session id without its version
            wrote_protocol = False
            prev_protocol = None
            if protocol_version:
                if saved:
                    try:
                        prev_protocol = self.state.get(self._protocol_key())
                    except Exception:
                        prev_protocol = None
                self.state.put(
                    self._protocol_key(),
                    {'session_id': session_id, 'protocol_version': protocol_version},
                    ttl=ttl,
                )
                wrote_protocol = True
            try:
                self.state.put(key, session_id, ttl=ttl)
            except Exception:
                if wrote_protocol:
                    self._undo_protocol_bind(key, session_id, prev_protocol, ttl)
                raise
        return None

    def _undo_protocol_bind(self, key: str, session_id: str, prev_protocol: Any, ttl: float) -> None:  # noqa: ANN401
        """After the id write failed, leave the protocol binding that matches the id the state still names.

        Runs under ``_session_locks``, from ``_claim``. A failure here is logged and
        not raised: the id write's own error is the one the caller gets.
        """
        try:
            # Step 1: the id write landed after all: the new binding is right
            current = self.state.get(key)
            if current == session_id:
                return

            # Step 2: another id is saved: put back its binding, if this request replaced it
            if current:
                if isinstance(prev_protocol, dict) and prev_protocol.get('session_id') == current:
                    self.state.put(self._protocol_key(), prev_protocol, ttl=ttl)
                return

            # Step 3: no id is saved: drop this request's binding, unless a newer claimant replaced it
            if not hasattr(self.state, 'delete'):
                return
            stored = self.state.get(self._protocol_key())
            if isinstance(stored, dict) and stored.get('session_id') == session_id:
                self.state.delete(self._protocol_key())
        except Exception as e:
            warning(f'mcp_client: could not undo the protocol binding: {sanitize_provider_message(str(e))}')

    def _stop_unclaimed(self, client: Any, session_id: str) -> None:  # noqa: ANN401
        """End a session whose claim failed, unless its id was saved after all.

        A save that raised may still have stored the id (the write went
        through and its answer was lost), and then another request of the
        caller may already use the session: it is kept. When the saved id
        cannot be read either, nothing can tell, so the session is left to
        the server, which ends it by its own policy.
        """
        # Step 1: the id the caller's state names now; unreadable, the session is left to the server
        try:
            saved = self.state.get(self._state_key())
        except Exception as e:
            warning(
                'mcp_client: a session was started but could not be saved for the caller, and whether it was '
                f'cannot be read ({sanitize_provider_message(str(e))}); the server ends it by its own policy'
            )
            return

        # Step 2: the save landed: the session is the caller's, and stays; otherwise it is ended now
        if saved != session_id:
            self._stop(client, 'a session that could not be saved for the caller')

    @staticmethod
    def _stop(client: Any, what: str) -> None:  # noqa: ANN401
        """End ``client``'s session; a failure is logged, since nothing more can be done about it here."""
        # Step 1: stop it (a stdio process terminated, a remote session deleted); a failure must not mask the caller's
        try:
            client.stop()
        except Exception as e:
            warning(f'mcp_client: could not stop {what}: {sanitize_provider_message(str(e))}')

    def _replacement_for(self, failed: Any) -> Any:  # noqa: ANN401
        """The client to call again on after ``failed`` answered 404, or None when the 404 is the call's own.

        A 404 to a request that named a session means the server ended that
        session, whether this request started it or rejoined it: the first
        call that sees it replaces the session with a new one (saved in its
        place when sessions are kept), as the protocol says. A parallel call
        that failed on the same ended session finds it replaced already and
        calls again on the replacement. A 404 to a request that named no
        session (a server that keeps none) stays the call's error.
        """
        with self._session_lock:
            # Step 1: another call already replaced the failed client: its replacement serves this one too
            if self._client is not failed:
                return self._client

            # Step 2: the failed request named no session, so nothing ended: the 404 is the call's own
            ended = getattr(failed, 'session_id', None)
            if not ended:
                return None

            # Step 3: a new session takes the ended one's place, claimed in place of the ended one's id, or the
            # replacement another request of the caller saved first
            self._client = self._start(ended)
            return self._client

    def _with_session(self, call: Callable[[Any], Any]) -> Any:  # noqa: ANN401
        """Run ``call(client)``; when the server turns out to have ended the session, once more on a new one."""
        # Step 1: the call on this request's session, remembering which client took it
        client = self._session()
        try:
            return call(client)
        except McpHttpStatusError as e:
            # Step 2: only a 404 can mean the server ended the session; once,
            # on the client that replaced the one that failed
            if e.status != 404:
                raise
            replacement = self._replacement_for(client)
            if replacement is None:
                raise
            return call(replacement)

    def _server_session(self) -> '_RecoveringSession':
        """This request's session as the IGlobal's catalog and calls use it: every request recovers an ended session.

        Asked for only when the IGlobal sends a request, so a request whose
        catalog is fresh starts no session (for stdio, spawns no process).
        """
        return _RecoveringSession(self)

    def _server_name(self) -> str:
        """This call's namespace for the server's tools."""
        return self.settings.serverName.strip()

    def _allowed_tools(self) -> Optional[set]:
        """This call's allow list: the tool names it may see and call, or None for every tool."""
        # The Butterbase preset declares no allow list, so its settings have no such key
        return parse_allowed_tools(getattr(self.settings, 'allowedTools', None))

    def _tool_query_dynamic(self) -> list:
        """Return tools discovered from the MCP server, under this call's namespace and allow list."""
        # Step 1: the catalog, refreshed through this request's session only when due; a session
        # the server ended is replaced before the refresh falls back to the cached catalog
        return self.IGlobal.list_namespaced_tools(self._server_session, self._server_name(), self._allowed_tools())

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
            tool = self.IGlobal.get_tool(
                self._server_session, server_name=server_name, tool_name=bare_tool, allowed=allowed
            )
            if tool is not None and getattr(tool, 'has_synthesized_noop_arg', False):
                arguments = strip_synthesized_args(arguments)
        else:
            raise ValueError('Tool input must be a JSON object (dict)')

        # Step 3: the call, on a new session if the request's one turns out to have ended
        return self.IGlobal.call_tool(
            self._server_session, server_name=server_name, tool_name=bare_tool, arguments=arguments, allowed=allowed
        )


class _RecoveringSession:
    """One request's MCP session as the IGlobal reads and calls it: a session the server ended is replaced.

    The IGlobal holds no session; it asks the request for one per server
    request. Each request goes through the request's ``_with_session``, so an
    HTTP 404 to a request that named the session starts a new one and the
    request runs again on it, before the IGlobal's own handling (the cached
    catalog kept on a failed refresh) sees any failure.
    """

    def __init__(self, request: IInstance) -> None:
        """Speak for ``request``'s session."""
        self._request = request

    def list_tools(self) -> Any:  # noqa: ANN401
        """tools/list on the request's session, once more on a new one when the server ended it."""
        return self._request._with_session(lambda client: client.list_tools())

    def call_tool(self, *, name: str, arguments: Dict[str, Any]) -> Any:  # noqa: ANN401
        """tools/call on the request's session, once more on a new one when the server ended it."""
        return self._request._with_session(lambda client: client.call_tool(name=name, arguments=arguments))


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
