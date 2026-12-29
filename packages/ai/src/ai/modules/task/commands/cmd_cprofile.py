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

Proxy mode (target is a registered name):
    Forwards the profiling command to a process a deployment registered
    (``register_profile_target``), such as the model server the server
    fronts. ``sys.admin`` only.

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
- An engine records that a session is open on it and who opened it
  (``TaskEngine.profiling``). A session on an engine outlives the connection
  that opened it (the CLI starts, reads and stops one from separate
  invocations): a stop through the control that opened it ends it, the
  control dropping its hold on the engine releases it, and a connection's
  close ends only the server process's own session (``release_profiler``)
"""

import asyncio
from typing import TYPE_CHECKING, Awaitable, Callable, Dict, Any, Optional
from ai.common.dap import DAPConn, TransportBase
from .engine_access import engine_for, wait_running
from ..engine_key import key_owner
from ..types import TaskError, TaskPermissionDenied
from ai.common.cprofile_manager import profiler

# Only import for type checking to avoid circular import errors
if TYPE_CHECKING:
    from ..task_control import TaskControl
    from ..task_engine import TaskEngine
    from ..task_server import TaskServer


# =============================================================================
# THE PROFILER GATE
# =============================================================================

#: What a refused profile request needed (plan 7.5): the ``required`` field
#: of the ``permission_denied`` error body.
PROFILE_REQUIRED = 'private engine or sys.admin'

#: What a refused profile request of a registered process needed.
PROCESS_PROFILE_REQUIRED = 'sys.admin'


# =============================================================================
# REGISTERED PROFILE TARGETS
# =============================================================================

#: Carries one profile request to a registered process and returns the answer's body.
ProfileProxy = Callable[['CProfileCommands', Dict[str, Any]], Awaitable[Any]]

#: The processes a ``target`` may name besides a control: name -> the proxy that reaches it.
#: A deployment registers one for a process the server fronts (its model server), which is
#: then profiled with the same commands as the server and an engine subprocess.
_PROFILE_TARGETS: Dict[str, ProfileProxy] = {}


def register_profile_target(name: str, proxy: ProfileProxy) -> None:
    """
    Register a process the ``rrext_cprofile_*`` commands reach by naming it in ``target``.

    The process answers the same commands with the same arguments. Only ``sys.admin``
    (and the server's ``internal`` identity) may profile it.

    Args:
        name: The ``target`` value that names the process. Never a control id.
        proxy: Called with the connection and the request; returns the answer's body.

    Raises:
        ValueError: The name is empty or has the form of a control id.
    """
    if not name or not isinstance(name, str) or name.startswith('='):
        raise ValueError(f'A profile target is a name, never a control id: {name!r}')
    _PROFILE_TARGETS[name] = proxy


def unregister_profile_target(name: str) -> None:
    """Remove a registered profile target; a name that is not registered is ignored."""
    _PROFILE_TARGETS.pop(name, None)


# =============================================================================
# CPROFILE COMMANDS MIXIN
# =============================================================================


def _refused_on_session(response: Optional[Dict[str, Any]]) -> bool:
    """
    Whether the engine refused a stop because another session is active.

    The engine names the session that runs on (``session``) only when the stop
    asked for a different one; a stop with nothing to end names none.

    Args:
        response: The engine's answer, or None when the stop failed on the way.

    Returns:
        True when the engine's session keeps running after the stop.
    """
    body = response.get('body') if isinstance(response, dict) else None
    return isinstance(body, dict) and body.get('status') == 'error' and bool(body.get('session'))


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

    def _check_profile_access(self, key: Optional[str], shared: bool) -> None:
        """
        Refuse to profile an engine whose profile would expose other holders' work.

        An engine profile is engine-level signal (plan 7.5): ``sys.admin`` and
        ``internal`` may profile the server process itself (direct mode, no
        engine: ``key`` None) or any control on any engine. Anyone else may
        profile only a private engine whose key names them (``hash...:userId``,
        not shared): their isolated run's, or the engine of a self-driven
        source they own. An engine keyed by a team or an org serves more than
        one person and is refused.

        Args:
            key: The engine key of the engine the request runs on (None when there is none).
            shared: True when that engine is shared.

        Raises:
            PermissionError: There is no engine (direct server-process
                profiling without ``sys.admin`` / ``internal``), the engine is
                shared, or its key names someone else; ``required`` names what was needed.
        """
        # Step 1: operators may profile any engine (including the server process)
        sys_perms = getattr(self._account_info, 'sysPermissions', None) or []
        if 'sys.admin' in sys_perms or 'internal' in sys_perms:
            return

        # Step 2: anyone else, only a private engine whose key names them
        requester = str(getattr(self._account_info, 'userId', '') or '')
        if key and not shared and requester:
            if key_owner(key) == requester:
                return

        # Step 3: refused, with what it needed (the permission_denied body)
        error = PermissionError('Profiling requires a private engine or sys.admin')
        error.required = PROFILE_REQUIRED
        raise error

    async def _proxy(self, request: Dict[str, Any], target: str, *, action: Optional[str] = None) -> Dict[str, Any]:
        """
        Forward a cProfile command to what ``target`` names: a registered process, else a control's engine.

        Args:
            request: The original inbound DAP request from the client.
            target: A registered profile target's name, or a control id.
            action: ``'start'``, ``'stop'`` or ``'status'`` (passed on to the control's engine), else None.
                A registered process's session stops for any authorized caller, so its status's owned is active.

        Returns:
            DAP response with the target's result body.

        Raises:
            PermissionError: A registered process is profiled by ``sys.admin`` only;
                ``required`` names what was needed.
        """
        proxy = _PROFILE_TARGETS.get(target) if isinstance(target, str) else None
        if proxy is None:
            return await self._proxy_to_task(request, target, action=action)

        # A registered process serves every tenant: operators only
        sys_perms = getattr(self._account_info, 'sysPermissions', None) or []
        if 'sys.admin' not in sys_perms and 'internal' not in sys_perms:
            error = PermissionError('Profiling this process requires sys.admin')
            error.required = PROCESS_PROFILE_REQUIRED
            raise error

        body = await proxy(self, request)
        if action == 'status' and isinstance(body, dict):
            # A registered process's session stops for any authorized caller: owned (can stop) is active
            body = {**body, 'owned': bool(body.get('active'))}
        return self.build_response(request, body=body)

    async def _proxy_to_task(
        self,
        request: Dict[str, Any],
        target: str,
        *,
        action: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Forward a cProfile command to a pipeline's engine subprocess.

        Looks up the control by its id, checks the profiler gate (a private
        engine or sys.admin) on the engine the request would run on, starts
        the engine again if it stopped on its inactivity timer, checks the
        gate again on the engine that start returned, waits for it to be
        running, then sends the request via Task._send_data().  The subprocess response body is re-wrapped
        with the original inbound request's seq so the client can correlate it.

        A start or stop is scoped to the control (``_owner`` is
        ``control:<key>``, R14-C04-04-b1): the session outlives the connection
        that opened it, so a later invocation on the same control stops it, and
        it is released when the control drops its hold on the engine.

        The engine records who profiles it (``TaskEngine.profiling``): a start
        the engine answered ``started`` records the requesting user, and a
        stop clears it, answered or not, unless the engine refused it because
        another control's session is open on it or it named a session other
        than the active one (that session runs on). The connection's close
        leaves the session open.

        Args:
            request: The original inbound DAP request from the client.
            target: The control id naming which pipeline to profile.
            action: ``'start'`` when the request opens a profile session,
                ``'stop'`` when it ends one, ``'status'`` when it reads one
                (the answer then says whether this control may stop it), else None.

        Returns:
            DAP response with the subprocess result body.
        """
        # The control by its id, re-checked against the caller (plan section
        # 1): task.control on the TASK'S run. Without this, any dev-team
        # task.control holder could drive the profiler inside another team's
        # engine subprocess.
        control = self._server.control_by_id(target, self._account_info, 'task.control')

        # A profile is engine-level signal: a private engine or sys.admin only.
        # Judged first on the engine the request would run on: the one a
        # restart moved the spec to, else the one the control holds
        moved, held = control.moved_to, control.task
        if moved is not None:
            self._check_profile_access(moved.key, moved.shared)
        else:
            self._check_profile_access(held.engine_key if held is not None else None, held is None or held.shared)

        # A control whose engine crashed must not silently spawn a fresh engine
        # on stop/status/report/threads calls and report as if no session ever
        # ran (R14-C05-08-b1). Starting a new session explicitly restarts it.
        def _check_not_crashed() -> None:
            if control.dormant and getattr(control.task, 'dormant_reason', None) == 'crash':
                raise TaskError(
                    TaskError.ENGINE_UNAVAILABLE,
                    'The task engine crashed and its profiling session and data were lost; '
                    'start a new profiling session to restart the engine',
                    reason='crash',
                )
            tracked = control.profile_engine
            if (
                tracked is not None
                and tracked is not control.task
                and getattr(tracked, 'dormant_reason', None) == 'crash'
            ):
                raise TaskError(
                    TaskError.ENGINE_UNAVAILABLE,
                    'The task engine crashed and was restarted; the active profiling session and its data were lost',
                    reason='crash',
                )

        if action != 'start':
            _check_not_crashed()

        # The engine to profile: one that stopped on its inactivity timer
        # starts again under the same key (plan 7.2), after the caller's team
        # access is re-checked for the restart
        task = await engine_for(
            self,
            control,
            'task.control',
            before_start=_check_not_crashed if action != 'start' else None,
        )

        # Re-check after engine_for in case a concurrent crash/restart replaced
        # the profiled engine while awaiting, or clear stale non-crash references.
        prev_engine = control.profile_engine
        if action != 'start' and prev_engine is not None and prev_engine is not task:
            if getattr(prev_engine, 'dormant_reason', None) == 'crash':
                raise TaskError(
                    TaskError.ENGINE_UNAVAILABLE,
                    'The task engine crashed and was restarted; the active profiling session and its data were lost',
                    reason='crash',
                )
            control.profile_engine = None

        # Judged again on the engine the request is actually forwarded to: a
        # restart during the waits may have moved the control onto another
        self._check_profile_access(task.engine_key, task.shared)

        # A request into the engine is activity of this control only, and in
        # flight through it until the answer comes back
        control_key = getattr(control, 'key', None)
        # Forward without the server-to-engine control keys: a client may not
        # name the engine-side owner or ask for a release. The server names
        # the owner itself: a start or stop is the control's
        fwd_args = dict(request.get('arguments') or {})
        for private_key in ('_owner', '_release', 'detached'):
            fwd_args.pop(private_key, None)
        if action in ('start', 'stop') and control_key:
            fwd_args['_owner'] = f'control:{control_key}'
        fwd_request = {**request, 'arguments': fwd_args}

        stop_ended = False
        control.begin_request()
        subprocess_response: Optional[Dict[str, Any]] = None
        try:
            # Wait for the task to reach running state (engine_start_failed if it never does)
            await wait_running(task)

            if action == 'start':
                if control_key:
                    async with task.profiler_control_lock(control_key):
                        subprocess_response = await self._start_profile(task, control, fwd_request)
                else:
                    subprocess_response = await self._start_profile(task, control, fwd_request)
            elif action == 'stop' and control_key:
                async with task.profiler_control_lock(control_key):
                    stopped_gen = task.profiler_generation(control_key)
                    subprocess_response = await task._send_data(fwd_request)
                    body = subprocess_response.get('body')
                    if isinstance(body, dict) and body.get('status') == 'completed':
                        cleared = task.complete_profiler(control_key, generation=stopped_gen)
                        if (cleared or stopped_gen is None) and control.profile_engine is task:
                            control.profile_engine = None
            else:
                subprocess_response = await task._send_data(fwd_request)
                body = subprocess_response.get('body')
                if action == 'stop' and isinstance(body, dict) and body.get('status') == 'completed':
                    if control.profile_engine is task:
                        control.profile_engine = None
            stop_ended = True
        finally:
            control.end_request()

            # A stop ends the engine's session: nobody profiles it any more,
            # also when the stop failed on the way. Only a stop the engine
            # refused because another control's session is open on it (an
            # error naming that session's owner, R14-C04-04-b1) or because it
            # named another session (_refused_on_session) leaves the record:
            # that session runs on, and the engine must not idle-stop mid-profile
            if action == 'stop':
                stop_body = subprocess_response.get('body') if stop_ended else None
                # cprofile_manager.stop sets ``owner`` only when another control holds the session
                refused = (
                    isinstance(stop_body, dict) and stop_body.get('status') == 'error' and bool(stop_body.get('owner'))
                )
                if not refused and not _refused_on_session(stop_body and {'body': stop_body}):
                    task.profiling = None

            # The request may have been the last one open on a control its
            # creator released (or one a restart moved off an engine): it
            # settles now, in the background, so a failed wait or send is the one raised
            self._server.settle_drains_soon(control)

        # A session the engine opened is its user's until a stop, from any connection
        body = subprocess_response.get('body')
        if action == 'start' and isinstance(body, dict) and body.get('status') == 'started':
            task.profiling = str(getattr(self._account_info, 'userId', '') or '')

        # An engine's session stops through the control that started it
        # (control:<key>): owned (can stop) is an active session that control opened
        if action == 'status' and isinstance(body, dict):
            owner = f'control:{control_key}' if control_key else None
            body = {**body, 'owned': bool(body.get('active') and owner is not None and body.get('owner') == owner)}

        # Re-wrap with the original client request seq
        return self.build_response(request, body=body)

    async def _start_profile(
        self,
        task: 'TaskEngine',
        control: 'TaskControl',
        fwd_request: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Flush retired releases, claim profiler ownership, forward start, and reconcile the response."""
        control_key = getattr(control, 'key', None)
        if not control_key:
            subprocess_response = await task._send_data(fwd_request)
            body = subprocess_response.get('body')
            if isinstance(body, dict):
                if body.get('status') == 'started':
                    control.profile_engine = task
                elif control.profile_engine is not task:
                    control.profile_engine = None
            return subprocess_response

        await task.flush_pending_profiler_releases(for_control=control_key)
        if control_key not in task.holds:
            raise TaskPermissionDenied('Access denied: not your control, or it no longer exists')
        gen, prior_confirmed = task.claim_profiler(control_key)

        # Forward the command — _send_data builds a fresh DAP envelope
        # with its own seq for the eaas->subprocess hop
        try:
            subprocess_response = await task._send_data(fwd_request)
        except BaseException:
            if control_key not in task.holds:
                await task.release_profiler(control_key, force=True)
            raise

        body = subprocess_response.get('body')
        status = body.get('status') if isinstance(body, dict) else None
        if status == 'started':
            if not task.confirm_profiler(control_key, gen):
                if control_key not in task.holds:
                    await task.release_profiler(control_key, force=True)
                raise TaskPermissionDenied('Access denied: not your control, or it no longer exists')
            control.profile_engine = task
            return subprocess_response

        if control_key not in task.holds:
            await task.release_profiler(control_key, force=True)
            raise TaskPermissionDenied('Access denied: not your control, or it no longer exists')

        if status == 'error':
            if body.get('owner') == f'control:{control_key}' and task.confirm_profiler(control_key, gen):
                # The session the engine has open is this control's own (an earlier start whose answer never
                # came back): kept as this control's, so its stop or its hold's release ends it
                control.profile_engine = task
                if task.profiling is None:
                    task.profiling = str(getattr(self._account_info, 'userId', '') or '')
                return subprocess_response
            task.abort_provisional_profiler(control_key, gen, prior_confirmed)
        if control.profile_engine is not task:
            control.profile_engine = None
        return subprocess_response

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

        Returns:
            Dict[str, Any]: DAP response with status, session, owner, start_time

        Usage Examples:
        - Local: { "command": "rrext_cprofile_start", "arguments": { "session": "test" } }
        - Proxy: { "command": "rrext_cprofile_start", "arguments": { "target": "<control id>", "session": "test" } }
        """
        self.verify_permission('task.control')
        args = request.get('arguments', {})
        target = args.get('target', None)

        # Proxy mode — forward to engine subprocess
        if target:
            return await self._proxy(request, target, action='start')

        # Direct mode — profile the local process
        self._check_profile_access(None, True)
        session = args.get('session', None)
        result = profiler.start(self._owner_id(), session)
        return self.build_response(request, body=result)

    async def on_rrext_cprofile_stop(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """
        Handle DAP 'rrext_cprofile_stop' command to end profiling.

        If target is None, stops profiling on the local process.
        If target is a control id, proxies to the engine subprocess.
        A local session stops only for the connection that started it; an
        engine session stops through the control that started it
        (``control:<key>``, R14-C04-04-b1).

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
            return await self._proxy(request, target, action='stop')

        # Direct mode
        self._check_profile_access(None, True)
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
            Dict[str, Any]: DAP response with active, owner, session, runtime,
            and owned: whether this caller can stop the session. A local
            session stops only for the connection that started it; an
            engine's stops only through the control that started it.

        Usage Example:
        { "command": "rrext_cprofile_status" }
        """
        self.verify_permission('task.control')
        args = request.get('arguments') or {}
        target = args.get('target', None)

        # Proxy mode
        if target:
            return await self._proxy(request, target, action='status')

        # Direct mode
        self._check_profile_access(None, True)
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
            return await self._proxy(request, target)

        # Direct mode
        self._check_profile_access(None, True)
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
            return await self._proxy(request, target)

        # Direct mode — build the tree from the local profiler's stored stats
        self._check_profile_access(None, True)
        max_depth = args.get('max_depth', 50)
        min_pct = args.get('min_pct', 0.1)
        include_system = args.get('include_system', True)
        result = await asyncio.to_thread(
            profiler.report_tree,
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
            return await self._proxy(request, target)

        # Direct mode
        self._check_profile_access(None, True)
        result = profiler.threads()
        return self.build_response(request, body=result)

    def release_profiler(self) -> None:
        """
        Release the server process's own profiling session when this connection owns it.

        Called on disconnect to stop an abandoned session of the server
        process; a silent no-op when this connection does not own it. A
        session on an engine is not touched: it outlives the connection that
        opened it, and its control's stop or hold drop ends it.
        """
        profiler.release(self._owner_id())
