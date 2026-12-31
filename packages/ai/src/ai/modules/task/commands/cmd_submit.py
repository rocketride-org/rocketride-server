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
   a bare address walks the rungs (``@me``, where the caller's own control
   answers first, a pipeline they sent included, then ``@team`` in the
   caller's team order, ``@org``, ``@public``), a rooted one
   (``@<team>/...``, ``=team/<tid>/...``, ``@me/...``) only its root's rung,
   and a published rung starts from its artifact when nothing is live; a call
   with ``--isolated`` among its ``args`` keeps its ``threads`` and ``args``
   and gets an isolated engine of the caller's. A SPEC addresses what serves
   the pipe for the caller (``TaskServer.start_task``): their control used as
   it is when the spec is identical, restarted in place with it otherwise, and
   created when nothing serves them;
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
``address``, ``resolved`` (the rung, ``@me`` for a pipeline the caller sent;
``team`` names the answering team), ``version`` (absent for a sent
pipeline), ``engineKey``, ``credentials`` (the connection each credentialed
node of the caller's own run resolved, ``{node id: {id, name, level}}``; absent
for another caller's run and for a run with no credentialed node), ``converged``
(``none``/``started``) and ``ignored`` (server-controlled arguments a NAME
call passed: ``threads`` and ``args`` unless it is isolated and its own
control answered, ``env``, ``ttl``; on a SPEC call, an ``env`` it sent,
which no call applies, and what a ``useExisting`` attach, or the caller's
isolated run answering a call that is not isolated, did not apply:
``pipeline``), and ``appId``
on a spec run started for an app. A spec call may name the app it runs for
(``appId``, attribution only): the run is stamped with it and lives in the
app's namespace (``TaskCommands.on_execute``); a NAME call ignores it and
lists it in ``ignored``, because a publication is paid for through its
publisher. A NAME call lists a ``sentFrom`` in ``ignored`` too: it names the
app a sent pipeline came from, and a name call sends none.

The server adds no deadline of its own (plan 3.1): a request runs until the
pipeline answers, fails, or the caller cancels it. How long to wait is the
caller's decision, made on the client. A submit is cancelled as a one-frame
``process`` request is: an ``rrext_process`` ``cancel`` naming the submit's
own ``seq`` (``requestSeq``) on the same connection
(``DataCommands._cancel_by_request``); it answers ``TASK_CANCELLED``. A
streamed submit (no ``data``) is cancelled through its pipe.
"""

import uuid
from typing import TYPE_CHECKING, Any, Dict, FrozenSet, List, Optional, Tuple

from ai.common.dap import DAPConn, TransportBase
from .. import caller_stamp
from .engine_access import (
    engine_for,
    is_stop_pass_through,
    refuse_data_to_self_driven,
    stopped_error,
    stopped_in_flight,
    wait_running,
)
from ai.constants import CONST_SUBMIT_INLINE_MAX

from ..address import parse_target, refuse_team_option
from ..task_control import control_identity_stamps, parse_threads
from ..task_credentials import levels_seen
from ..types import TaskError, require_session

if TYPE_CHECKING:
    from ..task_control import TaskControl
    from ..task_server import TaskServer
    from .cmd_data import InFlightRequest


# ==== Shapes ===================================================================

#: Arguments a NAME call may not set: the artifact and policy decide them (plan 1),
#: the publication, not an app, is what its usage is attributed to, and ``sentFrom``
#: marks a pipeline the caller sends, which a name call sends none of
SERVER_CONTROLLED = ('threads', 'args', 'env', 'ttl', 'appId', 'sentFrom')

#: What of ``SERVER_CONTROLLED`` a name call that asks for an isolated run keeps:
#: its own engine settings, on the engine of its own it gets
ISOLATED_KEEPS = ('threads', 'args')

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
                TASK_PAYLOAD_TOO_LARGE, TASK_ENGINE_UNAVAILABLE, TASK_CANCELLED
                (the caller cancelled it by its ``seq``).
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
        # An endpoints-scoped key may only submit by name (never the @spec or app-pipe execute path),
        # matching TaskConn.on_receive's refusal of execute before permission or payload checks.
        if name is None and getattr(info, 'endpoints', None) is not None:
            raise PermissionError('Command not permitted for an API key with an endpoints scope')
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

        # Step 2b: the request is reachable for a cancel naming its number from here, its acceptance, until it
        # ends (the finally below), in the one table a process frame's is in (DataCommands._one_frame_began): the
        # client's cancel is the same rrext_process cancel with requestSeq. A cancel before the frame goes to the
        # engine marks it, and it stops at the end of the wait it is in (_refuse_if_cancelled); one after goes
        # to the engine under the request's id. A run this call started stays, as it does when a submit fails:
        # its control expires on its idle ttl
        seq = request.get('seq')
        one_frame = self._one_frame_began(seq, caller_stamp.caller_identity(info))
        try:
            # Step 3: resolve to a control
            if name is not None:
                control, stamps = await self._resolve_name(args)
            else:
                control, stamps = await self._resolve_spec(request, args)
            self._refuse_if_cancelled(one_frame)
            # The control was resolved for the snapshot session: one a second
            # `auth` replaced meanwhile is refused before its engine is started
            # again or its params admitted (R314)
            require_session(self, epoch, _SESSION_CHANGED)

            # Step 3b: per-call params, admitted by public name against the
            # control's parameters map and by value against the node descriptors
            # (plan 5.4 item 5; a name the pipeline does not expose is refused,
            # never dropped). They ride the inline open's _caller, resolved per
            # node by the stamp against the control as it is then; the streaming
            # fallback carries them on the SDK's own open.
            admitted = caller_stamp.admit_params(control, args.get('params'))

            # Step 4: deliver inline, or hand the control id back for streaming
            body: Dict[str, Any] = {}
            if data is not None:
                body, connections = await self._deliver(
                    control,
                    args,
                    data,
                    admitted,
                    session=(info, epoch),
                    request_seq=seq if isinstance(seq, int) else None,
                    one_frame=one_frame,
                )
                # The connections the frame ran on, read with its config: a restart in place while the request
                # waited for its engine may have put others on the control since it was resolved
                stamps = {key: value for key, value in stamps.items() if key != 'credentials'}
                if connections:
                    stamps['credentials'] = connections
            # The control (and the delivery's answer) are the snapshot session's:
            # a session that replaced it during any await above gets neither
            require_session(self, epoch, _SESSION_CHANGED)
            body.update(stamps)
            return self.build_response(request, body=body)
        finally:
            # A request that has ended, however it ended, is out of a cancel's reach
            if one_frame is not None:
                self._one_frame_ended(seq, one_frame)

    # ==== Resolution =============================================================

    async def _resolve_name(self, args: Dict[str, Any]) -> 'tuple[TaskControl, Dict[str, Any]]':
        """
        A NAME call: what serves the pipe for the caller as it is, else the published version started.

        The name is a target (``address.parse_target``): a bare address walks
        the ladder, a rooted one only its root's rung. Server-controlled
        arguments are not applied; they are listed in ``ignored`` so the same
        source runs unchanged in dev and production. A call that asks for an
        isolated run (``--isolated`` among its ``args``) keeps its ``threads``
        and ``args``: the published version starts isolated on them, or the
        caller's own control that answers is put on an isolated engine with
        them (``TaskServer.resolve_target``'s ``launch``). A control of
        another caller's that the name reaches (by its id) answers as it
        runs, and the call's ``threads`` and ``args`` are listed in
        ``ignored``.
        """
        # Deferred: the engine module imports the connection, which imports this one
        from ..task_engine import wants_isolation

        # Step 1: the target, with source= overriding its third segment
        target = parse_target(args.get('name')).with_source(args.get('source'))

        # Step 2: an isolated call's own engine settings, which it keeps
        launch = None
        if wants_isolation(args.get('args') or []):
            launch = {key: args[key] for key in ISOLATED_KEEPS if args.get(key) is not None}
            # Refused as a start refuses it: `true` or `1.0` would compare equal to a 1-thread control (`_isolates`)
            if 'threads' in launch:
                launch['threads'] = parse_threads(launch['threads'])

        # Step 3: THE resolver (plan 3.2)
        resolution = await self._server.resolve_target(self._account_info, target, 'task.data', launch=launch)
        control = resolution.control

        # Step 4: the stamps. An isolated call's own settings apply only where its caller's control runs
        # isolated on them: another caller's control answers as it runs
        caller = str(getattr(self._account_info, 'userId', '') or '')
        applied = launch is not None and control.isolated and control.caller_id == caller
        kept = ISOLATED_KEEPS if applied else ()
        ignored = [key for key in SERVER_CONTROLLED if args.get(key) is not None and key not in kept]
        seen = await levels_seen(self._account_info) if control.credentials else frozenset()
        return control, self._stamps(
            control,
            converged='started' if resolution.started else 'none',
            ignored=ignored,
            caller=caller,
            seen=seen,
        )

    async def _resolve_spec(
        self, request: Dict[str, Any], args: Dict[str, Any]
    ) -> 'tuple[TaskControl, Dict[str, Any]]':
        """
        A SPEC call: what serves the pipe for the caller, by the request rules (``TaskServer.start_task``).

        Runs the ordinary execute path of a sent pipeline (the home team,
        plans, the address grammar): the caller's control is used as it is
        for an identical spec and restarted in place with any other; with
        nothing serving them, the spec gets a control of its own on ``@me``.
        """
        # Step 1: execute the sent pipeline; the token slot of the result is the control id
        execute_args = {key: value for key, value in args.items() if key not in ('name', 'data')}
        execute = {**request, 'command': 'execute', 'arguments': execute_args}
        response = await self.on_execute(execute)
        result = response.get('body') or {}

        # Step 2: the control that answered, by its id, and what of the call
        # it did not apply (an ``env``; a useExisting attach's other spec)
        control = self._server.control_by_key(result['token'])
        seen = await levels_seen(self._account_info) if control.credentials else frozenset()
        return control, self._stamps(
            control,
            converged=result.get('converged', 'none'),
            ignored=result.get('ignored') or [],
            caller=str(getattr(self._account_info, 'userId', '') or ''),
            seen=seen,
        )

    def _stamps(
        self,
        control: 'TaskControl',
        *,
        converged: str,
        ignored: Optional[List[str]] = None,
        caller: str = '',
        seen: FrozenSet[Tuple[str, str]] = frozenset(),
    ) -> Dict[str, Any]:
        """
        The ``SUBMIT_RESULT`` stamps of plan 3.1 for ``control``: the control id in the token slot.

        Args:
            control: The control that answered.
            converged: ``'started'`` or ``'none'``.
            ignored: What of the call was not applied.
            caller: The requesting user's id: ``credentials`` rides the stamps only for their own control.
            seen: The levels the caller's credentials ``list`` shows them (``task_credentials.levels_seen``):
                ``credentials`` names a connection only at one of them.

        Returns:
            The stamps.
        """
        stamps: Dict[str, Any] = {
            'token': control.control_id,
            'address': control.address,
            **control_identity_stamps(control, control.version),
            # The engine the spec runs on: for a control a restart moved, the
            # one this request starts or joins
            'engineKey': control.spec_engine_key,
            'converged': converged,
            'ignored': list(ignored or []),
        }
        # The connection each credentialed node resolved, for the caller's own control alone
        connections = self._server.caller_connections(control, caller, seen)
        if connections:
            stamps['credentials'] = connections
        return stamps

    # ==== Delivery ===============================================================

    async def _deliver(
        self,
        control: 'TaskControl',
        args: Dict[str, Any],
        data: bytes,
        admitted_params: Optional[Dict[str, Any]] = None,
        *,
        session: Optional[Tuple[Any, int]] = None,
        request_seq: Optional[int] = None,
        one_frame: Optional['InFlightRequest'] = None,
    ) -> Tuple[Dict[str, Any], Dict[str, Dict[str, str]]]:
        """
        Run ``data`` through the control's engine in one ``process`` frame; the close body and the frame's connections.

        The engine opens a pipe, writes ``data`` and closes it for the one
        frame (``DataConn._process``). ``admitted_params`` (already admitted,
        ``caller_stamp.admit_params``, by the PUBLIC name the pipeline
        exposes) ride it, the one door every per-call value enters by (plan
        3.1): the stamp resolves their per-node form against the control as
        it is when the frame goes out, so a restart during the awaits below
        cannot pair this request's old targets with the control's new config.
        A server-minted ``correlationId`` rides it too (the engine runs a
        request once, ALB seam 7), and so does the request tree's number, so
        the tree is this control's before the frame goes out. Nothing here
        bounds the request: the server adds no deadline.

        ``request_seq`` is the caller's own number of the submit request: the
        tree's events reach the caller stamped with it
        (``TraceOwner.request_seq``), so an SSE callback is served on an
        inline delivery too.

        ``session`` is the handler's ``(account, epoch)`` snapshot (R314):
        the binding is admitted only while that session is the connection's,
        and it and every frame's ``_caller`` carry that account, whatever a
        second ``auth`` does to the connection during the round trip. None
        reads the connection's account.

        The connections returned beside the close body are the ones the
        frame's config carried (``TaskServer.caller_connections``), read in
        the same step as that config: empty for another caller's run and for
        a run with no credentialed node, and each one only at a level the
        caller's own credentials list shows them (read once, before the
        engine is reached: a run that had no credentialed node then names
        none).

        ``one_frame`` is the request's entry in the connection's cancel table
        (``DataCommands._one_frame_began``), or None: a cancel that marked it
        stops the request at the end of the wait it is in (the credential
        levels, the engine's start, the engine confirming it runs), before
        the next step and before anything reaches the engine, or at the
        frame's write at the latest (``InFlightRequest.sending``, the send's
        ``on_send``); once the frame is written a cancel goes to the engine
        under the request's id. What a
        stopped request took is released as on any failure: the in-flight
        count by the wait's own handler, the binding by the ``finally``.

        Raises:
            TaskError: TASK_CANCELLED when the caller cancelled the request before its frame was sent.
        """
        caller, epoch = session if session is not None else (self._account_info, 0)
        caller_id = str(getattr(caller, 'userId', '') or '')
        connections: Dict[str, Dict[str, str]] = {}
        # The levels the caller's credentials list shows them: a connection is named only at one of them
        seen = await levels_seen(caller) if control.credentials else frozenset()
        self._refuse_if_cancelled(one_frame)
        # Step 0: data for a source that takes none (a listener, a scan) is
        # refused before a dormant engine is started for it
        refuse_data_to_self_driven(control)

        # Step 1: the engine (started again if it stopped, after the team
        # re-check), ready; the request is in flight through this control
        # until it returns, so its ttl cannot expire it mid-flight, the wait
        # for running included. A wait that fails ends the request here: the
        # round trip below, whose cleanup ends it otherwise, never starts
        task = await engine_for(
            self,
            control,
            'task.data',
            epoch=epoch if session is not None else None,
            refusal=_SESSION_CHANGED,
            data=True,
        )
        # A request cancelled while its engine started is not counted in flight on it
        self._refuse_if_cancelled(one_frame)
        control.begin_request()
        try:
            await wait_running(task)
            # Cancelled while the engine confirmed it runs: nothing is admitted or sent
            self._refuse_if_cancelled(one_frame)
        except BaseException:
            control.end_request()
            # The wait may have held the last request open on a control its
            # creator released meanwhile (or one a restart moved off an
            # engine): it settles now, in the background, so the wait's own
            # failure (a timeout, a cancellation) is the one raised
            self._server.settle_drains_soon(control)
            raise

        # One server-minted request id for the whole round trip: the open is
        # idempotent on it (ALB seam 7) and every frame's _caller carries it
        correlation_id = uuid.uuid4().hex
        # ... and one server-numbered request tree: its owner is claimed
        # before the open goes out (the open's _caller carries the number)
        trace_number = task.next_trace()

        def _stamped(arguments: Dict[str, Any]) -> Dict[str, Any]:
            """One data request carrying the server's _caller (plan 5.3, one mint point)."""
            prepared = caller_stamp.prepare(
                self,
                control,
                arguments,
                correlation_id=correlation_id,
                admitted_params=admitted_params,
                caller=caller,
                trace_number=trace_number,
            )
            # The connections the config above carries: read from the control with no await between
            connections.update(self._server.caller_connections(control, caller_id, seen))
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
            index_map = getattr(control, 'index_map', None)
            trace_id = task.trace_ref(trace_number)
            trace_level = caller_stamp.level_of(process_arguments, control)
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
                index_map=index_map,
                trace_level=trace_level,
            )
            task.bind_tree(correlation_id, trace_id)
            control.stats.totalCount += 1
            succeeded = False
            stopped = stopped_in_flight(self._server, control)

            try:
                try:
                    # Marked sent at the write, or stopped there by a cancel that came first (InFlightRequest.sending)
                    answered = await task._send_data(
                        _stamped(process_arguments), on_send=None if one_frame is None else one_frame.sending
                    )
                except Exception as exc:
                    if not is_stop_pass_through(exc) and stopped():
                        if session is not None:
                            require_session(self, epoch, _SESSION_CHANGED)
                        raise stopped_error(control, self._server) from None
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
                        index_map=index_map,
                        trace_level=trace_level,
                    )
                    owners.release(ran_as)
                    task.bind_tree(correlation_id, ran_as)
                # The frame answers normally for an object the pipeline
                # failed: its error rides the body, and the binding counts as
                # failed. A write or close the engine refused raised above:
                # the engine has already put the pipe back (DataConn._process)
                succeeded = 'error' not in closed_body
                if not succeeded and stopped():
                    if session is not None:
                        require_session(self, epoch, _SESSION_CHANGED)
                    raise stopped_error(control, self._server)
                if not succeeded:
                    from .cmd_data import _object_error_text, record_object_error

                    err_text = _object_error_text(closed_body)
                    if err_text:
                        await record_object_error(self._server, control, task, err_text, trace_id)
                return closed_body
            except RuntimeError as exc:
                from .cmd_data import is_object_runtime_error, record_object_error

                if is_object_runtime_error(exc):
                    await record_object_error(self._server, control, task, str(exc), trace_id)
                raise
            finally:
                if succeeded:
                    control.stats.completed(len(data))
                else:
                    control.stats.failed(len(data))
                owners.release(trace_id)

        # Step 2: the request, unbounded: it ends when the pipeline answers
        # or fails. A caller that wants a bound streams through its own pipe
        # and cancels it. The binding is the control's on the engine from
        # before its frame to after its answer (plan 5.7). It is admitted
        # with no await since the wait for running, so a restart that moved
        # the control meanwhile refuses it (send again) instead of racing the
        # drain of the engine it resolved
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
            # Where a cancel that comes once the frame is written goes: this engine, under this request id
            # (DataCommands._cancel_by_request)
            if one_frame is not None:
                one_frame.going_to(control, task, correlation_id)
            # In flight from the frame's send to its answer: the engine's CPU
            # meanwhile is billable work (R190), as a streamed pipe's frames
            # are (cmd_data's forward)
            with task.request_in_flight(control.key):
                return await _round_trip(), connections
        finally:
            task.end_binding(correlation_id)
            control.end_request()
            # The round trip may have been the last request open on an engine
            # a restart moved the control off: that hold goes now; or the last
            # one open on a control its creator released: that control stops now
            if control.draining or control.release_on_empty:
                await self._server.settle_drains(control)

    def _data_request(self, arguments: Dict[str, Any]) -> Dict[str, Any]:
        """One ``rrext_process`` request for the engine's data path."""
        return self.build_request('rrext_process', arguments=arguments)

    @staticmethod
    def _objinfo(objinfo: Optional[Dict[str, Any]], size: int) -> Dict[str, Any]:
        """The object info with its size (never 0: the parse filter skips "empty")."""
        out = dict(objinfo or {})
        out['size'] = size or 1
        return out
