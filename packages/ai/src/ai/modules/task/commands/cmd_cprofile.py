# MIT License
#
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""
CProfileCommands: DAP Command Handler for Process Profiling.

This module implements DAP handlers for cProfile-based process profiling.
It supports two modes of operation:

Direct mode (target is None):
    Profiles the local server process (eaas) by calling the process-level
    CProfileManager singleton directly.

Proxy mode (target is a control id):
    Forwards the profiling command to a pipeline's engine subprocess via
    Task._send_data(), the same mechanism used for rrext_process commands.
    The engine subprocess has its own CProfileManager singleton.

Primary Responsibilities:
--------------------------
1. Handles DAP 'rrext_cprofile_start' — start a profiling session
2. Handles DAP 'rrext_cprofile_stop' — stop and generate report
3. Handles DAP 'rrext_cprofile_status' — query active/inactive state
4. Handles DAP 'rrext_cprofile_report' — retrieve the pstats report text
5. Handles DAP 'rrext_cprofile_report_tree' — retrieve the call tree
6. Handles DAP 'rrext_cprofile_threads' — list the profiled threads

Architecture:
-------------
- Inherits from DAPConn to leverage DAP protocol handling
- Uses the module-level profiler singleton from ai.common.cprofile_manager
- Proxies to engine subprocesses via the same path as cmd_data.py
"""

import asyncio
from typing import TYPE_CHECKING, Dict, Any, Optional, Set, Tuple
from ai.common.dap import DAPConn, TransportBase
from .engine_access import engine_for, wait_running
from ..engine_key import key_owner
from ai.common.cprofile_manager import profiler

#: Retry delays (seconds) for best-effort disconnect release of a proxied profiler session.
_PROXIED_RELEASE_RETRY_DELAYS: Tuple[float, ...] = (0.2, 0.5, 1.0)
#: Per-attempt timeout (seconds) for remote disconnect release requests over an engine data link.
_PROXIED_RELEASE_TIMEOUT_SECONDS: float = 5.0

# Only import for type checking to avoid circular import errors
if TYPE_CHECKING:
    from ..task_control import TaskControl
    from ..task_server import TaskServer


# =============================================================================
# THE PROFILER GATE
# =============================================================================

#: What a refused profile request needed (plan 7.5): the ``required`` field
#: of the ``permission_denied`` error body.
PROFILE_REQUIRED = 'private engine or sys.admin'

#: The rungs whose controls may profile their own private engine.
_PROFILE_RUNGS = ('spec', 'me')


# =============================================================================
# CPROFILE COMMANDS MIXIN
# =============================================================================


class CProfileCommands(DAPConn):
    """
    DAP command handler for cProfile process profiling.

    Supports direct profiling of the local process and proxy profiling
    of pipeline engine subprocesses.  Each handler checks the ``target``
    argument to decide which mode to use.

    Key Features:
    - Start/stop named profiling sessions with ownership tracking
    - Query status from any connection (even if not the owner)
    - Retrieve full pstats reports
    - Proxy commands to engine subprocesses via Task._send_data()

    Attributes:
        _server: Reference to the TaskServer for task lookup
        _connection_id: Unique identifier for this DAP connection
    """

    def __init__(
        self,
        connection_id: int,
        server: 'TaskServer',
        transport: TransportBase,
        **kwargs,
    ) -> None:
        """
        Initialize a new CProfileCommands instance.

        Args:
            connection_id (int): Unique identifier for this DAP connection session
            server (TaskServer): The server instance for task lookup and management
            transport (TransportBase): Communication transport layer for DAP messages
            **kwargs: Additional arguments passed to parent DAPConn constructor
        """
        pass

    def _owner_id(self) -> str:
        """Build the owner identifier for this connection."""
        return f'task:{self._connection_id}'

    def _check_profile_access(self, control: 'TaskControl') -> None:
        """
        Refuse to profile an engine whose profile would expose other holders' work.

        An engine profile is engine-level signal (plan 7.5): ``sys.admin`` and
        ``internal`` may profile any control on any engine. Anyone else may
        profile only a ``@spec`` or ``@me`` control whose engine is private to
        that control's owner (key ``hash:owner``, not shared).

        Args:
            control: The resolved control.

        Raises:
            PermissionError: The engine is shared or the rung is ``@team`` /
                ``@public``; ``required`` names what was needed.
        """
        # Step 1: operators may profile any engine
        sys_perms = getattr(self._account_info, 'sysPermissions', None) or []
        if 'sys.admin' in sys_perms or 'internal' in sys_perms:
            return

        # Step 2: anyone else, only their own private engine on @spec / @me
        engine = control.task
        if control.rung in _PROFILE_RUNGS and engine is not None and not engine.shared:
            owner = key_owner(engine.engine_key)
            if owner and owner == control.owner_id:
                return

        # Step 3: refused, with what it needed (the permission_denied body)
        error = PermissionError('Profiling requires a private engine or sys.admin')
        error.required = PROFILE_REQUIRED
        raise error

    @staticmethod
    def _engine_is_live(task: Any) -> bool:
        """Return False when ``task`` is terminating, dead, or completed."""
        is_complete = getattr(task, 'is_task_complete', None)
        return not (
            getattr(task, '_is_terminating', False)
            or getattr(task, 'is_live', True) is False
            or (callable(is_complete) and is_complete())
        )

    @staticmethod
    def _abandoned_owners_for(task: Any) -> Set[str]:
        """Return the set of disconnected profiler owners awaiting remote release on ``task``."""
        pending = getattr(task, '_abandoned_profile_owners', None)
        if not isinstance(pending, set):
            pending = set()
            task._abandoned_profile_owners = pending
        return pending

    def _proxied_profiler_map(self) -> Dict[int, Any]:
        """Return this connection's map of ``id(task)`` to tracked profiler ownership state."""
        tracked = getattr(self, '_proxied_profile_tasks', None)
        if tracked is None:
            tracked = {}
            self._proxied_profile_tasks = tracked
        return tracked

    def _next_profile_gen(self) -> int:
        """Return a monotonically increasing per-connection start generation token."""
        gen = getattr(self, '_proxied_profile_gen', 0) + 1
        self._proxied_profile_gen = gen
        return gen

    def _track_proxied_start(self, task: Any) -> int:
        """Record a pending connection-scoped start on ``task`` without clobbering any active session."""
        gen = self._next_profile_gen()
        tracked = self._proxied_profiler_map()
        tid = id(task)
        entry = tracked.get(tid)
        if not isinstance(entry, dict):
            entry = {'task': task, 'active_gen': None, 'pending_gens': set()}
            tracked[tid] = entry
        entry['pending_gens'].add(gen)
        return gen

    def _finish_proxied_start(self, task: Any, gen: Optional[int], *, outcome: str) -> None:
        """Resolve a pending start attempt as ``started``, ``refused``, or ``uncertain``."""
        if gen is None:
            return
        tracked = self._proxied_profiler_map()
        tid = id(task)
        entry = tracked.get(tid)
        if not isinstance(entry, dict):
            return
        entry['pending_gens'].discard(gen)
        if outcome in ('started', 'uncertain'):
            entry['active_gen'] = gen
        if entry['active_gen'] is None and not entry['pending_gens']:
            tracked.pop(tid, None)

    def _clear_proxied_active(self, task: Any, expected_active_gen: Optional[int]) -> None:
        """Clear the tracked active session on ``task`` if no newer start replaced it."""
        if expected_active_gen is None:
            return
        tracked = self._proxied_profiler_map()
        tid = id(task)
        entry = tracked.get(tid)
        if isinstance(entry, dict) and entry['active_gen'] == expected_active_gen:
            entry['active_gen'] = None
            if not entry['pending_gens']:
                tracked.pop(tid, None)

    async def _drain_abandoned_releases(self, task: Any) -> None:
        """Flush any previously failed disconnect releases on ``task`` before forwarding a new command."""
        pending = getattr(task, '_abandoned_profile_owners', None)
        if not isinstance(pending, set) or not pending:
            return
        if not self._engine_is_live(task):
            pending.clear()
            return
        for abandoned_owner in list(pending):
            try:
                await asyncio.wait_for(
                    task._send_data(
                        {
                            'type': 'request',
                            'command': 'rrext_cprofile_stop',
                            'arguments': {'_owner': abandoned_owner, '_release': True},
                        }
                    ),
                    timeout=_PROXIED_RELEASE_TIMEOUT_SECONDS,
                )
            except Exception as exc:  # noqa: BLE001 - best-effort recovery before next command
                if getattr(self, '_call_debug_message', False):
                    self.debug_message(
                        f'Deferred release of abandoned profiler session for {abandoned_owner} failed: {exc}'
                    )
            else:
                pending.discard(abandoned_owner)

    def _schedule_proxied_release(self, task: Any, owner: str) -> None:
        """Schedule a recoverable release of an abandoned proxied profiling session on ``task``."""
        if not self._engine_is_live(task):
            return

        pending = self._abandoned_owners_for(task)
        if owner in pending:
            return
        pending.add(owner)

        async def _release_remote() -> None:
            delays: Tuple[float, ...] = (0.0,) + _PROXIED_RELEASE_RETRY_DELAYS
            for delay in delays:
                if delay > 0:
                    await asyncio.sleep(delay)
                if not self._engine_is_live(task):
                    pending.discard(owner)
                    return
                if owner not in pending:
                    return
                try:
                    await asyncio.wait_for(
                        task._send_data(
                            {
                                'type': 'request',
                                'command': 'rrext_cprofile_stop',
                                'arguments': {'_owner': owner, '_release': True},
                            }
                        ),
                        timeout=_PROXIED_RELEASE_TIMEOUT_SECONDS,
                    )
                except Exception as exc:  # noqa: BLE001 - retried and retained in _abandoned_profile_owners
                    if getattr(self, '_call_debug_message', False):
                        self.debug_message(f'Failed to release proxied profiler session for {owner}: {exc}')
                else:
                    pending.discard(owner)
                    return

        coro = _release_remote()
        server = getattr(self, '_server', None)
        in_bg = getattr(server, '_in_background', None)
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            coro.close()
            return
        if callable(in_bg):
            in_bg(coro, f'Release proxied profiler for {owner}')
        else:
            asyncio.ensure_future(coro)

    async def _proxy_to_task_with_engine(
        self,
        request: Dict[str, Any],
        target: str,
        *,
        detached: bool = False,
        track_start: bool = False,
    ) -> Tuple[Dict[str, Any], Any, Optional[int]]:
        """
        Forward a cProfile command to a pipeline's engine subprocess and return
        the re-wrapped DAP response, the ``TaskEngine`` that handled it, and
        the start tracking generation (when ``track_start`` is True).
        """
        # The control by its id, re-checked against the caller (plan section
        # 1): task.control on the TASK'S run. Without this, any dev-team
        # task.control holder could drive the profiler inside another team's
        # engine subprocess.
        control = self._server.control_by_id(target, self._account_info, 'task.control')

        # A profile is engine-level signal: a private engine or sys.admin only
        self._check_profile_access(control)

        # The engine to profile: one that stopped on its inactivity timer
        # starts again under the same key (plan 7.2), after the caller's team
        # access is re-checked for the restart
        task = await engine_for(self, control, 'task.control')

        # A request into the engine is activity of this control only, and in
        # flight through it until the answer comes back
        control.begin_request()
        start_gen: Optional[int] = None
        try:
            # Wait for the task to reach running state (engine_start_failed if it never does)
            await wait_running(task)

            # Recover any abandoned disconnect releases that failed earlier before
            # forwarding the new command so a stuck session cannot wedge the engine.
            await self._drain_abandoned_releases(task)

            # Build forwarded args, stripping internal control keys unconditionally.
            # Connection-scoped sessions carry this client's owner id so the engine
            # enforces per-connection stop ownership and disconnect release; detached
            # sessions (CLI `profile start --token`) omit `_owner` so the engine
            # attributes them to the eaas↔subprocess data link.
            proxied_args = dict(request.get('arguments') or {})
            proxied_args.pop('_release', None)
            proxied_args.pop('detached', None)
            if detached:
                proxied_args.pop('_owner', None)
            else:
                proxied_args['_owner'] = self._owner_id()
                if track_start:
                    start_gen = self._track_proxied_start(task)

            proxied_request = {**request, 'arguments': proxied_args}
            try:
                subprocess_response = await task._send_data(proxied_request)
            except BaseException:
                if track_start and start_gen is not None:
                    self._finish_proxied_start(task, start_gen, outcome='uncertain')
                raise
        finally:
            control.end_request()

        # Re-wrap with the original client request seq
        return (
            self.build_response(
                request,
                body=subprocess_response.get('body'),
            ),
            task,
            start_gen,
        )

    async def _proxy_to_task(self, request: Dict[str, Any], target: str) -> Dict[str, Any]:
        """
        Forward a cProfile command to a pipeline's engine subprocess.

        Looks up the control by its id, checks the profiler gate (a private
        engine or sys.admin), starts the engine again if it stopped on its
        inactivity timer, waits for it to be running, then sends the request
        via Task._send_data().  The subprocess response body is re-wrapped
        with the original inbound request's seq so the client can correlate it.

        Args:
            request: The original inbound DAP request from the client.
            target: The control id naming which pipeline to profile.

        Returns:
            DAP response with the subprocess result body.
        """
        response, _task, _gen = await self._proxy_to_task_with_engine(request, target)
        return response

    async def on_rrext_cprofile_start(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """
        Handle DAP 'rrext_cprofile_start' command to begin profiling.

        If target is None, profiles the local eaas server process.
        If target is a control id, proxies the command to that pipeline's
        engine subprocess.

        Args:
            request (Dict[str, Any]): DAP request containing:
                - arguments.target (str, optional): Control id, or None for local
                - arguments.session (str, optional): Human-readable session name
                - arguments.detached (bool, optional): When True on a proxied
                  task target, the session belongs to the server↔task data link
                  and outlives the client connection (used by CLI `profile start`).

        Returns:
            Dict[str, Any]: DAP response with status, session, owner, start_time

        Usage Examples:
        - Local: { "command": "rrext_cprofile_start", "arguments": { "session": "test" } }
        - Proxy: { "command": "rrext_cprofile_start", "arguments": { "target": "<control id>", "session": "test" } }
        """
        self.verify_permission('task.control')
        args = request.get('arguments') or {}
        target = args.get('target', None)

        # Proxy mode — forward to engine subprocess
        if target:
            detached = args.get('detached') is True
            response, task, start_gen = await self._proxy_to_task_with_engine(
                request,
                target,
                detached=detached,
                track_start=not detached,
            )
            if not detached:
                body = response.get('body')
                if isinstance(body, dict) and body.get('status') == 'started':
                    if getattr(self, '_profiler_released', False):
                        self._finish_proxied_start(task, start_gen, outcome='refused')
                        self._schedule_proxied_release(task, self._owner_id())
                    else:
                        self._finish_proxied_start(task, start_gen, outcome='started')
                else:
                    self._finish_proxied_start(task, start_gen, outcome='refused')
            return response

        # Direct mode — profile the local process
        session = args.get('session', None)
        result = profiler.start(self._owner_id(), session)
        return self.build_response(request, body=result)

    async def on_rrext_cprofile_stop(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """
        Handle DAP 'rrext_cprofile_stop' command to end profiling.

        If target is None, stops profiling on the local process.
        If target is a control id, proxies to the engine subprocess.
        Only the connection that started a connection-scoped session can stop it;
        detached task sessions may be stopped by any authorized caller.

        Args:
            request (Dict[str, Any]): DAP request containing:
                - arguments.target (str, optional): Control id, or None for local

        Returns:
            Dict[str, Any]: DAP response with status, session, runtime

        Usage Example:
        { "command": "rrext_cprofile_stop" }
        """
        self.verify_permission('task.control')
        args = request.get('arguments') or {}
        target = args.get('target', None)

        # Proxy mode
        if target:
            tracked = self._proxied_profiler_map()
            active_before = {
                tid: entry['active_gen']
                for tid, entry in tracked.items()
                if isinstance(entry, dict) and entry['active_gen'] is not None
            }
            response, task, _gen = await self._proxy_to_task_with_engine(request, target)
            body = response.get('body')
            if isinstance(body, dict) and body.get('status') == 'completed':
                self._clear_proxied_active(task, active_before.get(id(task)))
            return response

        # Direct mode
        expected_session = args.get('session') or None
        result = profiler.stop(self._owner_id(), expected_session=expected_session)
        return self.build_response(request, body=result)

    async def on_rrext_cprofile_status(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """
        Handle DAP 'rrext_cprofile_status' command to query profiling state.

        Returns whether profiling is active, who owns it, and the runtime.
        Any connection can call this regardless of ownership.

        Args:
            request (Dict[str, Any]): DAP request containing:
                - arguments.target (str, optional): Control id, or None for local

        Returns:
            Dict[str, Any]: DAP response with active, owner, session, runtime

        Usage Example:
        { "command": "rrext_cprofile_status" }
        """
        self.verify_permission('task.control')
        args = request.get('arguments') or {}
        target = args.get('target', None)

        # Proxy mode
        if target:
            response = await self._proxy_to_task(request, target)
            body = response.get('body')
            if isinstance(body, dict):
                owner = body.get('owner')
                detached_owned = bool(body.get('detached_owned'))
                is_owned = bool(body.get('active') and (owner == self._owner_id() or detached_owned))
                out_body = {k: v for k, v in body.items() if k != 'detached_owned'}
                out_body['owned'] = is_owned
                response = {
                    **response,
                    'body': out_body,
                }
            return response

        # Direct mode
        result = profiler.status()
        body = {**result, 'owned': bool(result.get('active') and result.get('owner') == self._owner_id())}
        return self.build_response(request, body=body)

    async def on_rrext_cprofile_report(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """
        Handle DAP 'rrext_cprofile_report' command to retrieve the full report.

        Returns the pstats text from the last completed profiling session.
        Any connection can call this regardless of ownership.

        Args:
            request (Dict[str, Any]): DAP request containing:
                - arguments.target (str, optional): Control id, or None for local

        Returns:
            Dict[str, Any]: DAP response with report text

        Usage Example:
        { "command": "rrext_cprofile_report" }
        """
        self.verify_permission('task.control')
        args = request.get('arguments', {})
        target = args.get('target', None)

        # Proxy mode
        if target:
            return await self._proxy_to_task(request, target)

        # Direct mode
        result = profiler.report()
        return self.build_response(request, body=result)

    async def on_rrext_cprofile_report_tree(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """
        Handle DAP 'rrext_cprofile_report_tree' command to retrieve a structured call tree.

        Returns a hierarchical JSON tree built from the pstats callers data of the
        last completed session.  Suitable for flame graph, sunburst, and icicle
        visualisations.  Supports optional max_depth and min_pct pruning parameters.

        Args:
            request (Dict[str, Any]): DAP request containing:
                - arguments.target (str, optional): Control id, or None for local
                - arguments.max_depth (int, optional): Max tree depth (default 50)
                - arguments.min_pct (float, optional): Min cumtime % threshold (default 0.1)
                - arguments.thread (int, optional): Thread id from rrext_cprofile_threads;
                  all threads when omitted

        Returns:
            Dict[str, Any]: DAP response with tree, functions, total_time, total_calls

        Usage Example:
        { "command": "rrext_cprofile_report_tree", "arguments": { "max_depth": 30, "min_pct": 0.5 } }
        """
        self.verify_permission('task.control')
        args = request.get('arguments', {})
        target = args.get('target', None)

        # Proxy mode — forward to engine subprocess
        if target:
            return await self._proxy_to_task(request, target)

        # Direct mode — build the tree from the local profiler's stored stats
        max_depth = args.get('max_depth', 50)
        min_pct = args.get('min_pct', 0.1)
        include_system = args.get('include_system', True)
        result = profiler.report_tree(
            max_depth=max_depth,
            min_pct=min_pct,
            include_system=include_system,
            thread=args.get('thread'),
        )
        return self.build_response(request, body=result)

    async def on_rrext_cprofile_threads(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """
        Handle DAP 'rrext_cprofile_threads' command to list the profiled threads.

        Returns each thread of the last completed session with its time and
        call counts; pass a thread's id to rrext_cprofile_report_tree to see
        that thread alone.  Any connection can call this regardless of ownership.

        Args:
            request (Dict[str, Any]): DAP request containing:
                - arguments.target (str, optional): Control id, or None for local

        Returns:
            Dict[str, Any]: DAP response with threads

        Usage Example:
        { "command": "rrext_cprofile_threads" }
        """
        self.verify_permission('task.control')
        args = request.get('arguments', {})
        target = args.get('target', None)

        # Proxy mode
        if target:
            return await self._proxy_to_task(request, target)

        # Direct mode
        result = profiler.threads()
        return self.build_response(request, body=result)

    def release_profiler(self) -> None:
        """
        Release profiler ownership for this connection.

        Called on disconnect to auto-stop any abandoned profiling session
        owned by this connection on either the local server process or any
        proxied pipeline engine subprocess.  Safe to call even if this
        connection does not own a session (silent no-op).
        """
        self._profiler_released = True
        owner = self._owner_id()
        profiler.release(owner)
        tracked = getattr(self, '_proxied_profile_tasks', None)
        if not tracked:
            return
        entries = list(tracked.values())
        tracked.clear()
        seen = set()
        for entry in entries:
            if isinstance(entry, dict):
                task = entry['task']
            elif isinstance(entry, tuple):
                task = entry[0]
            else:
                task = entry
            tid = id(task)
            if tid in seen:
                continue
            seen.add(tid)
            self._schedule_proxied_release(task, owner)
