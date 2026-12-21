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
3. with ``data`` (at most ``CONST_SUBMIT_INLINE_MAX`` bytes): run it in one
   ``process`` frame of the engine's data path, which opens a pipe, writes
   and closes it there, and return the close body. The request's tree is
   numbered and claimed before the frame goes out, and its events reach the
   caller stamped with the caller's own number of the submit request, so an
   SSE callback is served on this path too. Without ``data`` return the
   address so the SDK streams through the ordinary pipe open/write/close
   against the control id (a large payload);
4. leave the hold in place: the control expires on its own idle ttl.

The result carries the stamps of plan 3.1: ``token`` (the control id),
``address``, ``resolved`` (the rung, ``team`` names the answering team),
``version`` (absent on ``@spec``), ``engineKey``, ``converged``
(``none``/``started``) and ``ignored`` (server-controlled arguments a NAME
call passed: ``threads``, ``args``, ``env``, ``ttl``; on a SPEC call, an
``env`` it sent, which no call applies, and what a ``useExisting`` attach to
a live control of another spec did not apply: ``pipeline``), and ``appId``
on a spec run started for an app. A spec call may name the app it runs for
(``appId``, attribution only): the run is stamped with it and lives in the
app's namespace (``TaskCommands.on_execute``); a NAME call ignores it and
lists it in ``ignored``, because a publication is paid for through its
publisher.

The server adds no deadline of its own (plan 3.1): a request runs until the
pipeline answers, fails, or the caller cancels its pipe. How long to wait is
the caller's decision, made on the client.
"""

import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional

from ai.common.dap import DAPConn, TransportBase
from .. import caller_stamp
from .engine_access import (
    call_by_name,
    engine_for,
    look_again,
    refuse_data_to_self_driven,
    send_data,
    takes_any_rung,
    wait_running,
)
from ai.constants import CONST_SUBMIT_INLINE_MAX

from ..address import parse_target, refuse_team_option
from ..types import EngineEnding, TaskError, require_session

if TYPE_CHECKING:
    from ..task_control import TaskControl
    from ..task_engine import TaskEngine
    from ..task_server import Resolution, TaskServer


# ==== Shapes ===================================================================

#: Arguments a NAME call may not set: the artifact and policy decide them (plan 1),
#: and the publication, not an app, is what its usage is attributed to
SERVER_CONTROLLED = ('threads', 'args', 'env', 'ttl', 'appId')

#: The refusal of a submit whose session was replaced while it awaited (R314)
_SESSION_CHANGED = 'The session changed while the request was submitted: submit it again'


@dataclass
class _Begun:
    """
    A submit on the control that answers it, up to its admission: nothing has been sent yet.

    Attributes:
        control: The control.
        stamps: The reply's stamps; a name call's are read from the control when the request is admitted.
        admitted_params: The call's params by public name, checked against the control.
        engine: The engine the request was admitted on; None when the SDK streams the data.
        correlation_id: The admitted request's id; '' with no engine.
    """

    control: 'TaskControl'
    stamps: Dict[str, Any]
    admitted_params: Dict[str, Any]
    engine: Optional['TaskEngine'] = None
    correlation_id: str = ''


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
                and the spec-only ``threads``/``args``/``ttl``/``appId``
                (the app the spec is run for, ``TaskCommands.on_execute``). An
                ``env`` is applied by no call: it is listed in ``ignored``. The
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

        # Step 3: resolve to a control and begin the request on it, up to its
        # admission. A name whose copy is withdrawn or moved meanwhile begins
        # again on the copy that serves it now (call_by_name)
        seq = request.get('seq')
        for second_look in (False, True):
            try:
                if name is not None:
                    begun = await self._begin_name(args, data, info, epoch)
                else:
                    control, stamps = await self._resolve_spec(request, args)
                    begun = await self._begin(control, args, data, info, epoch, lambda: stamps)

                # Step 4: deliver inline, or hand the control id back for streaming
                body: Dict[str, Any] = {}
                if data is not None:
                    body = await self._deliver(
                        begun, args, data, caller=info, request_seq=seq if isinstance(seq, int) else None
                    )
                break
            except EngineEnding as ended:
                # One more look, no more: a pipe that ends each engine it gets is never started in a loop
                if second_look:
                    require_session(self, epoch, _SESSION_CHANGED)
                    raise
                await look_again(self, ended, name, epoch, _SESSION_CHANGED)
        # The control (and the delivery's answer) are the snapshot session's:
        # a session that replaced it during any await above gets neither
        require_session(self, epoch, _SESSION_CHANGED)
        body.update(begun.stamps)
        return self.build_response(request, body=body)

    # ==== Resolution =============================================================

    async def _begin_name(self, args: Dict[str, Any], data: Optional[bytes], info: Any, epoch: int) -> _Begun:
        """
        A NAME call: the rungs, attach-only on ``@spec``, published rungs started when needed.

        The name is a target (``address.parse_target``): a bare address walks
        the ladder, a rooted one only its root's rung. Server-controlled
        arguments are not applied; they are listed in ``ignored`` so the same
        source runs unchanged in dev and production.
        """
        # Step 1: the target, with source= overriding its third segment
        target = parse_target(args.get('name')).with_source(args.get('source'))
        ignored = [key for key in SERVER_CONTROLLED if args.get(key) is not None]

        # Step 2: THE resolver (plan 3.2), then the request on the control it answers with
        async def begin(resolution: 'Resolution') -> _Begun:
            """The request on one resolved control, its stamps saying whether this call started it."""
            control, converged = resolution.control, 'started' if resolution.started else 'none'
            return await self._begin(
                control,
                args,
                data,
                info,
                epoch,
                lambda: self._stamps(control, converged=converged, ignored=ignored),
                may_look_again=takes_any_rung(target),
                only_version=target.version,
            )

        return await call_by_name(self, info, target, begin, epoch=epoch, refusal=_SESSION_CHANGED)

    async def _resolve_spec(
        self, request: Dict[str, Any], args: Dict[str, Any]
    ) -> 'tuple[TaskControl, Dict[str, Any]]':
        """
        A SPEC call: the caller's ``@spec`` control of the spec's identity (plan 3.3, 3.4).

        Runs the ordinary dev execute path (dev team, plans, the address
        grammar): the caller's control with the same ``project_id`` and
        resolved config is reused, any other spec gets a control of its own.
        """
        # Step 1: execute as a dev run; the token slot of the result is the control id
        execute_args = {key: value for key, value in args.items() if key not in ('name', 'data')}
        execute = {**request, 'command': 'execute', 'arguments': execute_args}
        response = await self.on_execute(execute)
        result = response.get('body') or {}

        # Step 2: the control that answered, by its id, and what of the call
        # it did not apply (an ``env``; a useExisting attach's other spec)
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

    async def _begin(
        self,
        control: 'TaskControl',
        args: Dict[str, Any],
        data: Optional[bytes],
        caller: Any,
        epoch: int,
        stamps: Callable[[], Dict[str, Any]],
        *,
        may_look_again: bool = False,
        only_version: Optional[int] = None,
    ) -> _Begun:
        """
        Begin the request on ``control``: its params, its engine and its admission. No frame goes out.

        ``caller`` and ``epoch`` are the handler's session snapshot (R314): the
        control was resolved for it, and the binding is admitted only while that
        session is the connection's. A refusal leaves nothing of the request on
        the control or its engine.

        Args:
            control: The resolved control.
            args: The submit's arguments.
            data: The inline payload; None when the SDK streams it.
            caller: The account the request is made for.
            epoch: Its ``_session_epoch``.
            stamps: Reads the reply's stamps off the control, called once the request is admitted.
            may_look_again: The request came by bare name: a control on another version by its admission refuses
                it, so the name is looked up, and everything checked, again.
            only_version: The version the request's name gives, or None: a control on another by its admission
                refuses it.

        Returns:
            The begun request: the caller must ``_deliver`` one that has an engine.

        Raises:
            SessionChanged: The connection's session was replaced.
            TaskError: TASK_NOT_REGISTERED for a run of a deleted version; TASK_PARAM_REJECTED;
                TASK_INVALID_ARGUMENT for data sent to a source that drives itself; TASK_ENGINE_UNAVAILABLE
                when the run ended or went on to another version; or the engine could not start.
            PermissionError: The caller no longer holds the team permission a stopped engine's start needs.
        """
        # The control was resolved for the snapshot session: one a second
        # `auth` replaced meanwhile is refused before its engine is started
        # again or its params admitted (R314)
        require_session(self, epoch, _SESSION_CHANGED)
        # A run of a deleted version takes no new request, the SDK's stream after this reply included
        self._server.refuse_deleted(control)

        # Step 1: per-call params, admitted by public name against the
        # control's parameters map and by value against the node descriptors
        # (plan 5.4 item 5; a name the pipeline does not expose is refused,
        # never dropped). They ride the inline open's _caller, resolved per
        # node by the stamp against the control as it is then; the streaming
        # fallback carries them on the SDK's own open.
        version = control.version if may_look_again else only_version
        if data is None:
            # The SDK opens on the id this answers, so the run is checked here, as an admission checks it, once a
            # re-check reading whether its version was deleted has its answer. The run is held during the wait, so
            # its idle time cannot end it; the wait is no activity (the SDK's open is)
            control.begin_request(activity=False)
            try:
                await self._server.wait_version_read(control)
            finally:
                control.end_request(activity=False)
            require_session(self, epoch, _SESSION_CHANGED)
            self._server.refuse_lost(control, version)
            # The params are admitted on the version the reply names: no await since the wait, in which the run may
            # have moved to another
            admitted = caller_stamp.admit_params(control, args.get('params'))
            return _Begun(control, stamps(), admitted)
        admitted = caller_stamp.admit_params(control, args.get('params'))

        # Step 2: data for a source that takes none (a listener, a scan) is
        # refused before a dormant engine is started for it
        refuse_data_to_self_driven(control)

        # Step 3: the request is in flight through this control until it
        # returns, so its ttl cannot expire it mid-flight, the waits for a
        # history read and for running included. It is activity once it is
        # admitted: one refused extends neither idle clock
        control.begin_request(activity=False)
        task: Optional['TaskEngine'] = None
        # One server-minted request id for the whole round trip: the open is
        # idempotent on it (ALB seam 7) and every frame's _caller carries it
        correlation_id = uuid.uuid4().hex
        admitted_now = False
        try:
            # A re-check reading whether the run's version was deleted answers before a stopped engine is started
            # for the request
            deadline = await self._server.wait_version_read(control)
            self._server.refuse_deleted(control)
            # The engine (started again if it stopped, after the team re-check), ready
            task = await engine_for(
                self,
                control,
                'task.data',
                epoch=epoch,
                refusal=_SESSION_CHANGED,
                data=True,
                recheck=lambda: self._server.refuse_lost(control, version),
            )
            await wait_running(task, control)
            # And again for the version the run is on now: a request on a deleted version is refused below, before
            # its frame
            await self._server.wait_version_read(control, deadline)
            # Step 4: admitted with no await since those waits, so a
            # restart that moved the control meanwhile refuses it (send again)
            # instead of racing the drain of the engine it resolved. The
            # binding is the control's on the engine from before its frame to
            # after its answer (plan 5.7). A session replaced meanwhile is
            # refused here, before the binding or any frame (R314)
            require_session(self, epoch, _SESSION_CHANGED)
            # The deploy dispatch is known by its connection (TaskConn.deploy_dispatch),
            # never by the credential; a connection that does not say so is not it
            dispatch = getattr(self, 'deploy_dispatch', False) is True
            self._server.admit_binding(control, task, correlation_id, caller, dispatch=dispatch, version=version)
            admitted_now = True
            # The admitted request is activity from here, and again at its end (_end)
            control.touch()
            return _Begun(control, stamps(), admitted, task, correlation_id)
        except BaseException:
            # A request refused before or at its admission (its version deleted during a wait, its run moved) was no
            # activity: its end does not extend the run's ttl
            if task is None:
                control.end_request(activity=False)
            else:
                await self._end(control, task, correlation_id, activity=admitted_now)
            raise

    async def _end(
        self, control: 'TaskControl', task: 'TaskEngine', correlation_id: str, *, activity: bool = True
    ) -> None:
        """
        End a request begun on ``control``: its binding, its place in flight, and a hold it was the last to need.

        Args:
            control: The control the request began on.
            task: Its engine.
            correlation_id: The request's id.
            activity: False for a request that was never admitted: its end leaves the idle clocks as they were.
        """
        task.end_binding(correlation_id)
        control.end_request(activity=activity)
        # The round trip may have been the last request open on an engine
        # a restart moved the control off: that hold goes now
        if control.draining:
            await self._server.settle_drains(control)

    async def _deliver(
        self,
        begun: _Begun,
        args: Dict[str, Any],
        data: bytes,
        *,
        caller: Any,
        request_seq: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Run ``data`` through the begun request's engine in one ``process`` frame; the close body.

        The engine opens a pipe, writes ``data`` and closes it for the one
        frame (``DataConn._process``). The admitted params (by the PUBLIC name
        the pipeline exposes) ride it, the one door every per-call value
        enters by (plan 3.1): the stamp resolves their per-node form against
        the control as it is when the frame goes out, so a restart during the
        awaits before it cannot pair this request's old targets with the
        control's new config. The server-minted ``correlationId`` rides it too
        (the engine runs a request once, ALB seam 7), and so does the request
        tree's number, so the tree is this control's before the frame goes
        out. Nothing here bounds the request: the server adds no deadline.

        ``request_seq`` is the caller's own number of the submit request: the
        tree's events reach the caller stamped with it
        (``TraceOwner.request_seq``), so an SSE callback is served on an
        inline delivery too.

        Every frame's ``_caller`` carries ``caller``, the handler's session
        snapshot (R314), whatever a second ``auth`` does to the connection
        during the round trip.
        """
        control, task, correlation_id = begun.control, begun.engine, begun.correlation_id
        # One server-numbered request tree: its owner is claimed before the
        # open goes out (the open's _caller carries the number)
        trace_number = task.next_trace()

        def _stamped(arguments: Dict[str, Any]) -> Dict[str, Any]:
            """One data request carrying the server's _caller (plan 5.3, one mint point)."""
            prepared = caller_stamp.prepare(
                self,
                control,
                arguments,
                correlation_id=correlation_id,
                admitted_params=begun.admitted_params,
                caller=caller,
                trace_number=trace_number,
            )
            return self._data_request(prepared)

        async def _round_trip() -> Dict[str, Any]:
            """The whole request in one frame of the engine data path: it opens, writes and closes there."""
            process_arguments: Dict[str, Any] = {
                'subcommand': 'process',
                'object': self._objinfo(args.get('objinfo'), len(data)),
                'mimeType': args.get('mimetype') or 'application/octet-stream',
                'correlationId': correlation_id,
                'data': data,
            }
            # The call's trace level binds this request's pipe, as a pipe
            # open's does (caller_stamp moves it into _caller.traceLevel and
            # refuses a level the engine has not); none named keeps the
            # control's own. A name call's control is the publication's, so
            # the request is the only place the caller's level can ride
            level = args.get(caller_stamp.TRACE_LEVEL_ARGUMENT)
            if level is not None:
                process_arguments[caller_stamp.TRACE_LEVEL_ARGUMENT] = level
            # The request tree is this control's from BEFORE the frame goes
            # out (plan 7.5), as a streamed open's is: its flow and SSE route
            # to this control, this connection first, and its lines land in
            # this control's run log; the binding counts in the control's own
            # stats. The tree is the round trip's binding's on the engine: it
            # is final when the binding ends (R327)
            owners = self._server.trace_owners
            team, version = control.publication()
            trace_id = task.trace_ref(trace_number)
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
                request_seq=request_seq,
            )
            task.bind_tree(correlation_id, trace_id)
            control.stats.totalCount += 1
            succeeded, taken = False, True
            try:
                try:
                    answered = await send_data(self, control, task, _stamped(process_arguments))
                except EngineEnding:
                    # No engine had it: it counts on the one that takes it
                    taken = False
                    control.stats.totalCount -= 1
                    raise
                closed_body = dict(answered.get('body') or {})
                # The tree ran under another id than the one claimed (the
                # engine was relaunched between the claim and the send, so its
                # prefix changed, or it numbers its own trees): the id it
                # answered is this control's too, for what still arrives late
                ran_as = str(closed_body.get('traceId') or '')
                if ran_as and ran_as != trace_id:
                    owners.claim(
                        ran_as,
                        control.key,
                        self._connection_id,
                        billing=control.billing,
                        address=control.address,
                        rung=control.rung or '',
                        team=team,
                        version=version,
                        app_id=control.app_id,
                    )
                    owners.release(ran_as)
                    task.bind_tree(correlation_id, ran_as)
                # The frame answers normally for an object the pipeline
                # failed: its error rides the body, and the binding counts as
                # failed. A write or close the engine refused raised above:
                # the engine has already put the pipe back (DataConn._process)
                succeeded = 'error' not in closed_body
                return closed_body
            finally:
                if succeeded:
                    control.stats.completedCount += 1
                    control.stats.completedSize += len(data)
                elif taken:
                    control.stats.failedCount += 1
                    control.stats.failedSize += len(data)
                owners.release(trace_id)

        # The request, unbounded: it ends when the pipeline answers or fails. A
        # caller that wants a bound streams through its own pipe and cancels it
        try:
            # In flight from the frame's send to its answer: the engine's CPU
            # meanwhile is billable work (R190), as a streamed pipe's frames
            # are (cmd_data's forward)
            with task.request_in_flight(control.key):
                return await _round_trip()
        finally:
            await self._end(control, task, correlation_id)

    def _data_request(self, arguments: Dict[str, Any]) -> Dict[str, Any]:
        """One ``rrext_process`` request for the engine's data path."""
        return self.build_request('rrext_process', arguments=arguments)

    @staticmethod
    def _objinfo(objinfo: Optional[Dict[str, Any]], size: int) -> Dict[str, Any]:
        """The object info with its size (never 0: the parse filter skips "empty")."""
        out = dict(objinfo or {})
        out['size'] = size or 1
        return out
