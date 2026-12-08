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
SubmitCommands: the DAP ``submit`` command (plan section 3).

``submit()`` is ``use()`` plus one request, sharing one resolver:

1. resolve to a control: a NAME goes through ``TaskServer.resolve_target``:
   a bare address walks the rungs (``@spec`` attach-only, then ``@me``,
   ``@team`` in the caller's team order, ``@public``), a rooted one
   (``@<team>/...``, ``=team/<tid>/...``, ``@me/...``) only its root's rung,
   and a published rung starts from its artifact when nothing is live; a SPEC addresses
   the caller's own ``@spec`` control of that identity (``project_id`` and
   resolved config), created when absent and otherwise reused (plan 3.4: a
   different config is another control on the same engine);
2. hold the control's engine (started again if it stopped);
3. with ``data`` (at most ``CONST_SUBMIT_INLINE_MAX`` bytes): open a pipe,
   write, close it, all in process through the engine's data path, and
   return the close body; without ``data`` return the address so the SDK
   streams through the ordinary pipe open/write/close against the control
   id (a large payload, or any call with ``on_sse``, which ALWAYS streams so
   the SDK can subscribe by ``traceId`` before the first event);
4. leave the hold in place: the control expires on its own idle ttl.

The result carries the stamps of plan 3.1: ``token`` (the control id),
``address``, ``resolved`` (the rung, ``team`` names the answering team),
``version`` (absent on ``@spec``), ``engineKey``, ``converged``
(``none``/``started``) and ``ignored`` (server-controlled arguments a NAME
call passed: ``threads``, ``args``, ``env``, ``ttl``; on a SPEC call, what a
``useExisting`` attach to a live control of another spec did not apply:
``pipeline``, ``env``), and ``appId`` on a spec run started for an app. A
spec call may name the app it runs for (``appId``, attribution only): the
run is stamped with it and lives in the app's namespace
(``TaskCommands.on_execute``); a NAME call ignores it and lists it in
``ignored``, because a publication is paid for through its publisher. A spec
call whose ``${ROCKETRIDE_*}`` values differ
from those its live control runs with puts them on that control in place, so
the request runs with them under the same control id.

The server adds no deadline of its own (plan 3.1): a request runs until the
pipeline answers, fails, or the caller cancels its pipe. How long to wait is
the caller's decision, made on the client.
"""

import asyncio
import uuid
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

from ai.common.dap import DAPConn, TransportBase
from .. import caller_stamp
from .engine_access import engine_for, wait_running
from ai.constants import CONST_SUBMIT_CLOSE_SECONDS, CONST_SUBMIT_INLINE_MAX

from ..address import parse_target, refuse_team_option
from ..types import TaskError, require_session

if TYPE_CHECKING:
    from ..task_control import TaskControl
    from ..task_server import TaskServer


# ==== Shapes ===================================================================

#: Arguments a NAME call may not set: the artifact and policy decide them (plan 1),
#: and the publication, not an app, is what its usage is attributed to
SERVER_CONTROLLED = ('threads', 'args', 'env', 'ttl', 'appId')

#: The refusal of a submit whose session was replaced while it awaited (R314)
_SESSION_CHANGED = 'The session changed while the request was submitted: submit it again'


class SubmitCommands(DAPConn):
    """
    DAP handler for ``submit``: resolve, hold, deliver one request.

    The data path is the engine's own (``TaskEngine._send_data``), reached in
    process: the request never goes back through the client socket.
    """

    def __init__(
        self,
        connection_id: int,
        server: 'TaskServer',
        transport: TransportBase,
        **kwargs,
    ) -> None:
        """No-op: all state lives on TaskConn via the other mixins."""
        pass

    # ==== The command ============================================================

    async def on_rrext_submit(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """
        Handle ``submit``: one request to a named or inline pipeline.

        Args:
            request: The DAP request. ``arguments`` carry exactly one of
                ``name`` (the address, bare or rooted), ``pipeline`` (an
                inline spec) or ``app`` (``{appId, pipe, version}``: an
                app's own pipe, loaded by the server from a version it
                serves the caller and run as a spec, R252), and optionally ``source``, ``data`` (inline
                payload), ``objinfo``, ``mimetype``, ``pipelineTraceLevel``,
                and the spec-only ``threads``/``args``/``env``/``ttl``/``appId``
                (the app the spec is run for, ``TaskCommands.on_execute``). The
                retired ``team`` option is refused (a root names the rung).

        Returns:
            The response: the close body (inline delivery) plus the stamps,
            or the stamps alone when the SDK streams.

        Raises:
            TaskError: TASK_INVALID_ARGUMENT (a spec without ``project_id``
                names the field), TASK_NOT_REGISTERED, TASK_SOURCE_REQUIRED,
                TASK_PAYLOAD_TOO_LARGE, TASK_ENGINE_UNAVAILABLE.
            PermissionError: No permission, or outside a scoped key's endpoints.
        """
        # Step 1: exactly one of name / pipeline / app (an app's own pipe, R252)
        if not self._account_info:
            raise PermissionError('Not authenticated')
        # ONE snapshot of the session, before any await (R314): the control
        # is resolved for it, the inline delivery is admitted and stamped for
        # it alone, and its answer goes back only while it is the session
        info = self._account_info
        epoch = getattr(self, '_session_epoch', 0)
        args = request.get('arguments') or {}
        name = args.get('name')
        if sum(args.get(key) is not None for key in ('name', 'pipeline', 'app')) != 1:
            raise TaskError(
                TaskError.INVALID_ARGUMENT,
                'Pass exactly one of name, pipeline (or filepath) or app',
                field='name',
            )
        refuse_team_option(args)

        # Step 2: the inline payload fits, or the SDK streams it
        data = args.get('data')
        if isinstance(data, str):
            data = data.encode('utf-8')
        if data is not None and len(data) > CONST_SUBMIT_INLINE_MAX:
            raise TaskError(
                TaskError.PAYLOAD_TOO_LARGE,
                f'Inline submit() data is limited to {CONST_SUBMIT_INLINE_MAX} bytes; stream it instead',
                limit=CONST_SUBMIT_INLINE_MAX,
            )

        # Step 3: resolve to a control
        if name is not None:
            control, stamps = await self._resolve_name(args)
        else:
            control, stamps = await self._resolve_spec(request, args)
        # The control was resolved for the snapshot session: one a second
        # `auth` replaced meanwhile is refused before its engine is started
        # again or its params admitted (R314)
        require_session(self, epoch, _SESSION_CHANGED)

        # Step 3b: per-call params, admitted by public name against the
        # control's parameters map and by value against the node descriptors
        # (plan 5.4 item 5; a name the pipeline does not expose is refused,
        # never dropped). They ride the inline open's _caller; the streaming
        # fallback carries them on the SDK's own open.
        params = control.resolve_params(control.check_params(args.get('params')))

        # Step 4: deliver inline, or hand the control id back for streaming
        body: Dict[str, Any] = {}
        if data is not None:
            body = await self._deliver(control, args, data, params, session=(info, epoch))
        # The control (and the delivery's answer) are the snapshot session's:
        # a session that replaced it during any await above gets neither
        require_session(self, epoch, _SESSION_CHANGED)
        body.update(stamps)
        return self.build_response(request, body=body)

    # ==== Resolution =============================================================

    async def _resolve_name(self, args: Dict[str, Any]) -> 'tuple[TaskControl, Dict[str, Any]]':
        """
        A NAME call: the rungs, attach-only on ``@spec``, published rungs started when needed.

        The name is a target (``address.parse_target``): a bare address walks
        the ladder, a rooted one only its root's rung. Server-controlled
        arguments are not applied; they are listed in ``ignored`` so the same
        source runs unchanged in dev and production.
        """
        # Step 1: the target, with source= overriding its third segment
        target = parse_target(args.get('name')).with_source(args.get('source'))

        # Step 2: THE resolver (plan 3.2)
        resolution = await self._server.resolve_target(self._account_info, target, 'task.data')
        control = resolution.control

        # Step 3: the stamps
        ignored = [key for key in SERVER_CONTROLLED if args.get(key) is not None]
        return control, self._stamps(control, converged='started' if resolution.started else 'none', ignored=ignored)

    async def _resolve_spec(
        self, request: Dict[str, Any], args: Dict[str, Any]
    ) -> 'tuple[TaskControl, Dict[str, Any]]':
        """
        A SPEC call: the caller's ``@spec`` control of the spec's identity (plan 3.3, 3.4).

        Runs the ordinary dev execute path (dev team, plans, env, the address
        grammar): the caller's control with the same ``project_id`` and
        resolved config is reused, any other spec gets a control of its own.
        When that control runs with other ``${ROCKETRIDE_*}`` values than
        this call resolves, they are put on it IN PLACE first (the restart
        rules, ``apply_env``), so the request runs with the call's values on
        the same control id.
        """
        # Step 1: execute as a dev run, applying the call's values to a live
        # control of the same spec; the token slot of the result is the control id
        execute_args = {key: value for key, value in args.items() if key not in ('name', 'data')}
        execute = {**request, 'command': 'execute', 'arguments': execute_args}
        response = await self.on_execute(execute, apply_env=True)
        result = response.get('body') or {}

        # Step 2: the control that answered, by its id, and what a useExisting
        # attach did not apply
        control = self._server.control_by_key(result['token'])
        return control, self._stamps(
            control, converged=result.get('converged', 'none'), ignored=result.get('ignored') or []
        )

    @staticmethod
    def _stamps(control: 'TaskControl', *, converged: str, ignored: Optional[List[str]] = None) -> Dict[str, Any]:
        """The ``SUBMIT_RESULT`` stamps of plan 3.1 for ``control``: the control id in the token slot."""
        stamps: Dict[str, Any] = {
            'token': control.control_id,
            'address': control.address,
            'resolved': f'@{control.rung}',
            # The engine the spec runs on: for a control a restart moved, the
            # one this request starts or joins
            'engineKey': control.spec_engine_key,
            'converged': converged,
            'ignored': list(ignored or []),
        }
        if control.rung == 'team':
            stamps['team'] = control.owner_id
        if control.version is not None:
            stamps['version'] = control.version
        if control.app_id:
            stamps['appId'] = control.app_id
        return stamps

    # ==== Delivery ===============================================================

    async def _deliver(
        self,
        control: 'TaskControl',
        args: Dict[str, Any],
        data: bytes,
        params: Optional[Dict[str, Any]] = None,
        *,
        session: Optional[Tuple[Any, int]] = None,
    ) -> Dict[str, Any]:
        """
        Open a pipe, write ``data``, close it, in process; the close body.

        ``params`` (already admitted by the control) ride the open, the one
        door every per-call value enters by (plan 3.1).

        The open carries a server-minted ``correlationId`` (idempotent open,
        ALB seam 7). A failure after the open closes the pipe before raising.
        Nothing here bounds the request: the server adds no deadline.

        ``session`` is the handler's ``(account, epoch)`` snapshot (R314):
        the binding is admitted only while that session is the connection's,
        and it and every frame's ``_caller`` carry that account, whatever a
        second ``auth`` does to the connection during the round trip. None
        reads the connection's account.
        """
        caller, epoch = session if session is not None else (self._account_info, 0)
        # The request's environment values, one set for all its frames: the
        # run's for its own person, else the caller's own chain
        env = await self._server.binding_env(control, caller)
        # Step 1: the engine (started again if it stopped, after the team
        # re-check), ready; the request is in flight through this control
        # until it returns, so its ttl cannot expire it mid-flight, the wait
        # for running included. A wait that fails ends the request here: the
        # round trip below, whose cleanup ends it otherwise, never starts
        task = await engine_for(
            self, control, 'task.data', epoch=epoch if session is not None else None, refusal=_SESSION_CHANGED
        )
        control.begin_request()
        try:
            await wait_running(task)
        except BaseException:
            control.end_request()
            raise

        # One server-minted request id for the whole round trip: the open is
        # idempotent on it (ALB seam 7) and every frame's _caller carries it
        correlation_id = uuid.uuid4().hex

        def _stamped(arguments: Dict[str, Any]) -> Dict[str, Any]:
            """One data request carrying the server's _caller (plan 5.3, one mint point)."""
            prepared = caller_stamp.prepare(
                self, control, arguments, correlation_id=correlation_id, params=params, caller=caller, env=env
            )
            return self._data_request(prepared)

        async def _round_trip() -> Dict[str, Any]:
            """Open, write and close through the engine data path."""
            open_arguments: Dict[str, Any] = {
                'subcommand': 'open',
                'object': self._objinfo(args.get('objinfo'), len(data)),
                'mimeType': args.get('mimetype') or 'application/octet-stream',
                'correlationId': correlation_id,
            }
            opened = await task._send_data(_stamped(open_arguments))
            opened_body = opened.get('body') or {}
            pipe_id = opened_body.get('pipeId')
            # The request tree is this control's from the open to the close
            # (plan 7.5), as a streamed open's is: its flow and SSE route to
            # this control, this connection first, and its lines land in this
            # control's run log; the binding counts in the control's own stats
            trace_id = str(opened_body.get('traceId') or '')
            owners = self._server.trace_owners
            team, version = control.publication()
            owners.claim(
                trace_id,
                control.key,
                self._connection_id,
                billing=control.billing,
                address=control.address,
                rung=control.rung or '',
                team=team,
                version=version,
                app_id=control.app_id,
            )
            # The tree is the round trip's binding's on the engine: it is
            # final when the binding ends (R327)
            task.bind_tree(correlation_id, trace_id)
            control.stats.totalCount += 1
            succeeded = False
            try:
                try:
                    await task._send_data(_stamped({'subcommand': 'write', 'pipeId': pipe_id, 'data': data}))
                except BaseException:
                    closing['close'] = await self._close_after_failure(
                        task, _stamped({'subcommand': 'close', 'pipeId': pipe_id})
                    )
                    raise
                closed = await task._send_data(_stamped({'subcommand': 'close', 'pipeId': pipe_id}))
                closed_body = dict(closed.get('body') or {})
                # A close answers normally for an object the pipeline failed:
                # its error rides the body, and the binding counts as failed
                succeeded = 'error' not in closed_body
                return closed_body
            finally:
                if succeeded:
                    control.stats.completedCount += 1
                    control.stats.completedSize += len(data)
                else:
                    control.stats.failedCount += 1
                    control.stats.failedSize += len(data)
                owners.release(trace_id)

        # Step 2: the request, unbounded: it ends when the pipeline answers
        # or fails. A caller that wants a bound streams through its own pipe
        # and cancels it. The binding is the control's on the engine from
        # before its open to after its close (plan 5.7), including a cleanup
        # close the bounded wait gave up on, which still runs on the engine.
        # It is admitted with no await since the wait for running, so a
        # restart that moved the control meanwhile refuses it (send again)
        # instead of racing the drain of the engine it resolved
        closing: Dict[str, Optional[asyncio.Future]] = {'close': None}
        try:
            # The control was resolved, and its engine started, for the
            # snapshot session: one replaced meanwhile is refused here, as a
            # refused admission is, before the binding or any frame (R314)
            if session is not None:
                require_session(self, epoch, _SESSION_CHANGED)
            # The deploy dispatch is known by its connection (TaskConn.deploy_dispatch),
            # never by the credential; a connection that does not say so is not it
            dispatch = getattr(self, 'deploy_dispatch', False) is True
            self._server.admit_binding(control, task, correlation_id, caller, dispatch=dispatch)
            # In flight from the open's send to the close's answer: the
            # engine's CPU meanwhile is billable work (R190), as a streamed
            # pipe's frames are (cmd_data's forward)
            with task.request_in_flight(control.key):
                return await _round_trip()
        finally:
            pending = closing['close']
            if pending is not None and not pending.done():

                def _closed(done: asyncio.Future) -> None:
                    """The close the wait gave up on finished: its binding ends now, and with it a drain it held."""
                    # Step 1: the close's own failure was reported when the wait gave up
                    if not done.cancelled():
                        done.exception()
                    # Step 2: the binding ends; it may have been the last one
                    # open on an engine a restart moved the control off
                    task.end_binding(correlation_id)
                    self._server.settle_drains_soon(control)

                pending.add_done_callback(_closed)
            else:
                task.end_binding(correlation_id)
            control.end_request()
            # The round trip may have been the last request open on an engine
            # a restart moved the control off: that hold goes now (a cleanup
            # close still running settles when it finishes, above)
            if control.draining:
                await self._server.settle_drains(control)

    async def _close_after_failure(self, task: Any, close: Dict[str, Any]) -> Optional[asyncio.Future]:
        """
        Close a pipe after a failed write, bounded, never raising.

        The failure that got here (a refused write, a pipeline error) is what
        the caller sees; the close is cleanup so the engine releases the slot.
        It gets ``CONST_SUBMIT_CLOSE_SECONDS`` at most: this is not a deadline
        on the request (that already failed) but a guard so an engine that
        stops answering cannot hold the control's request slot forever. The
        close itself is shielded, so it still completes on the engine when
        the wait gives up.

        Returns:
            The close, when the wait gave up while it still runs (its binding
            ends when it completes); None when it finished within the wait.
        """
        pipe_id = (close.get('arguments') or {}).get('pipeId')
        sent = asyncio.ensure_future(task._send_data(close))
        try:
            await asyncio.wait_for(asyncio.shield(sent), CONST_SUBMIT_CLOSE_SECONDS)
        except BaseException as exc:  # noqa: BLE001 - cleanup must not replace the original failure
            self.debug_message(f'submit(): closing pipe {pipe_id} after a failed write did not complete: {exc!r}')
        if sent.done():
            if not sent.cancelled():
                # Retrieved here: a failed close was reported just above
                sent.exception()
            return None
        return sent

    def _data_request(self, arguments: Dict[str, Any]) -> Dict[str, Any]:
        """One ``rrext_process`` request for the engine's data path."""
        return self.build_request('rrext_process', arguments=arguments)

    @staticmethod
    def _objinfo(objinfo: Optional[Dict[str, Any]], size: int) -> Dict[str, Any]:
        """The object info with its size (never 0: the parse filter skips "empty")."""
        out = dict(objinfo or {})
        out['size'] = size or 1
        return out
