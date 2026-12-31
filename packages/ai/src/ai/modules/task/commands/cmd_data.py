"""
DataCommands: DAP Data Processing Interface for Task Communication.

This module implements a DAP-based data processing interface that enables clients
to send data processing requests to active computational tasks. It serves as the
communication bridge for data exchange between DAP clients and running task instances,
facilitating real-time data processing and response handling.

Primary Responsibilities:
--------------------------
1. Handles DAP 'rrext_process' commands for data processing requests
2. Manages authentication and task identification for data access
3. Ensures tasks are in running state before processing data requests
4. Forwards data processing requests to appropriate task instances
5. Returns processed results back to requesting clients via DAP protocol
6. Provides error handling and logging for data processing operations

Use Cases:
----------
- Real-time data analysis requests to running computational tasks
- Interactive data processing sessions with task instances
- Client-server data exchange in distributed computing environments
- Dynamic data queries and transformations on active tasks

Architecture:
-------------
This module works in conjunction with TaskServer to:
- Authenticate clients using API keys
- Locate and validate target task instances
- Ensure task readiness before data processing
- Facilitate bidirectional data communication
- Handle processing errors and edge cases
"""

import asyncio
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable, Dict, Optional, Set, Tuple

from rocketlib import debug

from ai.account.base import OutOfCreditsError
from ai.common.close_body import object_failed
from ai.common.dap import DAPConn, TransportBase
from ai.constants import CONST_DATA_SHUTDOWN_TIMEOUT

from .. import caller_stamp, store_gate
from ..address import refuse_team_option
from ..task_control import OpenPipe, control_identity_stamps, is_control_id
from ..types import SessionChanged, TaskError, require_session, session_standing, standing_holds
from .engine_access import (
    engine_for,
    is_stop_pass_through,
    refuse_data_to_self_driven,
    stopped_error,
    stopped_in_flight,
    wait_running,
)

#: The refusal of a frame whose session was replaced before it went out (R314).
_SESSION_CHANGED = 'The session changed while the request was prepared: send it again'

#: A frame's answer withheld because another principal holds the connection now (R324): what it did stands
_ANSWER_SESSION_CHANGED = 'The session changed while the request ran, so its answer was not sent'

#: An open's answer withheld (R324): the pipe it opened was closed, so the next principal never learns its id
_OPEN_SESSION_CHANGED = 'The session changed while the pipe was opened, so it was closed and its answer was not sent'

# Only import for type checking to avoid circular import errors
if TYPE_CHECKING:
    from ..task_control import TaskControl
    from ..task_engine import TaskEngine
    from ..task_server import TaskServer


#: The engine releases scheduled for pipes whose session ended, held until each finishes (a task with no
#: reference left can be collected before it runs)
_ENGINE_RELEASES: Set['asyncio.Task'] = set()

#: The data subcommands only the server sends an engine, never a client: a
#: ``release`` names a global key that controls of other callers may share
#: (``TaskServer`` sends it when the last control using the key ends)
SERVER_ONLY_SUBCOMMANDS = frozenset({'release'})

#: Pipes a control remembers after their engine gave their slot to a later open (``TaskControl.handed_on``)
MAX_HANDED_ON = 256

#: How long a pipe stays in flight on the frames of its stream that went to the engine as events, when
#: nothing ends that sooner. An event has no answer, so the engine's work on it is in flight until an
#: acknowledged write sent after it is answered, or the pipe ends; a sender that sends neither is
#: bounded by this, counted from its last event, by the server's own clock
STREAM_IN_FLIGHT_SECONDS = 30.0


# ==== A stream's events in flight ===================================================


def _stream_began(control_key: str, record: OpenPipe, seq: Any) -> None:
    """
    A frame of the pipe's stream is going to the engine as an event: the pipe is in flight from now.

    Billing's measure of work in progress is a request the server awaits
    (``TaskEngine.request_in_flight``), and nothing answers an event: the
    engine works on it after the send returns. So the pipe keeps one bracket
    open over its events, ended by ``_stream_settled`` when an acknowledged
    write sent after every one of them is answered (the engine answers it
    once every frame before it has been taken), when the pipe ends, or
    ``STREAM_IN_FLIGHT_SECONDS`` after the last event.

    Args:
        control_key: The registry key of the control the frame came through.
        record: The pipe's record.
        seq: The event's ``streamSeq`` as the client sent it.
    """
    if isinstance(seq, int) and not isinstance(seq, bool) and seq > record.stream_high:
        record.stream_high = seq
    if record.stream_bracket is None:
        bracket = record.engine.request_in_flight(control_key)
        bracket.__enter__()
        record.stream_bracket = bracket
    if record.stream_timer is not None:
        record.stream_timer.cancel()
    record.stream_timer = asyncio.get_running_loop().call_later(STREAM_IN_FLIGHT_SECONDS, _stream_settled, record)


def _stream_settled(record: OpenPipe) -> None:
    """
    The pipe's stream events are no longer in flight: end their bracket, if one is open.

    Args:
        record: The pipe's record.
    """
    timer, record.stream_timer = record.stream_timer, None
    if timer is not None:
        timer.cancel()
    bracket, record.stream_bracket = record.stream_bracket, None
    if bracket is not None:
        bracket.__exit__(None, None, None)


def schedule_engine_pipe_release(
    control: 'TaskControl', slot: Any, record: OpenPipe, debug_message: Callable[[str], None]
) -> None:
    """
    Schedule the engine's end of an abandoned pipe so its slot is free now, not when reaped idle.

    Used when the session or control that owned the pipe ended while the engine keeps running.
    With no running loop the engine's idle reaper takes the slot.
    """
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    task = loop.create_task(_abandon_engine_pipe(control, slot, record, debug_message))
    _ENGINE_RELEASES.add(task)
    task.add_done_callback(_ENGINE_RELEASES.discard)


async def _abandon_engine_pipe(
    control: 'TaskControl', slot: Any, record: OpenPipe, debug_message: Callable[[str], None]
) -> None:
    """
    End a pipe nobody will close on its engine: cancel it, then close it, as the engine's idle reaper would.

    A cancel first, so an object left part-written fails before any node's close hook could commit it,
    and no node produces output nobody will receive; the close then returns the slot. Each is matched by
    the open's request id, so a slot the engine already reaped and gave to another request refuses both.
    """
    for subcommand in ('cancel', 'close'):
        arguments: Dict[str, Any] = {'subcommand': subcommand, 'pipeId': slot}
        if subcommand == 'close':
            arguments['abort'] = True
        if record.trace_id:
            arguments['traceId'] = record.trace_id
        # No session is left to stamp: the stamp carries the open's request id and the control, not the caller
        arguments['_caller'] = caller_stamp.mint(
            None, control, correlation_id=record.correlation_id, subcommand=subcommand, pipe_id=slot
        )
        try:
            await asyncio.wait_for(
                record.engine._send_data({'command': 'rrext_process', 'arguments': arguments}),
                CONST_DATA_SHUTDOWN_TIMEOUT,
            )
        except asyncio.TimeoutError:
            debug_message(
                f'Pipe {slot}, whose session ended: the engine did not answer its {subcommand} '
                f'within {CONST_DATA_SHUTDOWN_TIMEOUT:g}s'
            )
        except Exception as e:
            debug_message(f'Pipe {slot}, whose session ended: the engine did not take its {subcommand}: {e}')


# ==== The binding a frame belongs to ===============================================


#: The frames that carry a caller's data into the run's source: a pipe's open and a one-frame request
_DATA_FRAMES = frozenset({'open', 'process'})


def _object_error_text(body: Any) -> str:
    """Extract the failure message from a close or process body carrying ``error``."""
    if not isinstance(body, dict) or 'error' not in body:
        return ''
    err = body.get('error')
    if isinstance(err, dict):
        return str(err.get('message') or err.get('error') or '')
    return str(err or '')


def is_object_runtime_error(exc: Exception) -> bool:
    """True for uncoded pipeline node RuntimeErrors, False for coded refusals (cancellation, billing, task errors)."""
    from ai.account.base import SubscriptionRequiredError

    from ..types import TaskError

    return isinstance(exc, RuntimeError) and not isinstance(
        exc, (TaskError, OutOfCreditsError, SubscriptionRequiredError)
    )


async def record_object_error(
    server: Any,
    control: 'TaskControl',
    engine: 'TaskEngine',
    message: str,
    trace_id: str = '',
) -> None:
    """
    Record a failed pipeline object's error where the run is watched (private status.errors + output/run log).

    Best-effort: never masks or alters the request's reply or exception, never mutates a shared engine's
    engine-level status, and never leaks an error to another holder or to OPS.
    """
    if not message or not callable(getattr(engine, 'report_to_owner', None)):
        return
    try:
        from .. import credential_scrub

        masked = credential_scrub.mask(message, [control.key])
    except Exception as exc:
        debug(f'Task {getattr(engine, "id", "?")}: object error mask failed: {type(exc).__name__}')
        return
    if not masked:
        return
    await engine.report_to_owner(control.key, masked, trace_id=trace_id, server=server)


def _answered_trace(body: Any) -> str:
    """
    The wire traceId a response body names, or ``''`` when it names none.

    Args:
        body: The engine's response body (an open's, a tool call's).

    Returns:
        The wire traceId.
    """
    return str(body.get('traceId') or '') if isinstance(body, dict) else ''


@dataclass
class _Frame:
    """
    Where one data frame runs and under which request id.

    Attributes:
        engine: The engine the frame goes to (the control's hold for a new
            binding; the recorded engine for a frame of an open pipe).
        correlation_id: The server-minted request id of the binding.
        admitted_params: The admitted per-call params by public name (an open
            only): the stamp resolves their per-node form when the frame goes
            out, against the control as it is then.
        record: The open pipe the frame belongs to (None for a new binding).
        trace_number: The bare trace id the server numbered a new binding's
            request tree with (``TaskEngine.next_trace``); None for a frame
            of an open pipe.
        trace_level: The level a new binding's request runs at (``caller_stamp.level_of``).
    """

    engine: 'TaskEngine'
    correlation_id: str
    admitted_params: Optional[Dict[str, Any]] = None
    record: Optional[OpenPipe] = None
    trace_number: Optional[int] = None
    trace_level: str = ''


class InFlightRequest:
    """
    A one-frame request this connection has in flight, under the ``seq`` it was sent with.

    A ``process`` frame (``DataCommands.on_rrext_process``) or a ``submit``
    with inline data (``SubmitCommands.on_rrext_submit``): either becomes one
    ``process`` frame on an engine. Made when the request is accepted, gone
    when it ends (``DataCommands._one_frame_began`` / ``_one_frame_ended``).
    Read and written on the event loop only, so it takes no lock.

    Attributes:
        caller: Who sent it (``caller_stamp.caller_identity``): only they may cancel it.
        control: The control it runs through, once it is about to be sent to its engine.
        engine: The engine it is sent to, from then.
        correlation_id: Its server-minted request id on that engine, from then.
        cancelled: A cancel came before its frame was written: it stops at the end of its current wait, or at the
            write itself.
        sent: Its frame is written to its engine's channel (``sending``): a cancel now goes to that engine, on that
            channel, after it.
    """

    __slots__ = ('caller', 'control', 'engine', 'correlation_id', 'cancelled', 'sent')

    def __init__(self, caller: Tuple[str, str, str]) -> None:
        """Make the entry of a request just accepted: not sent, not cancelled."""
        self.caller = caller
        self.control: Optional['TaskControl'] = None
        self.engine: Optional['TaskEngine'] = None
        self.correlation_id = ''
        self.cancelled = False
        self.sent = False

    def going_to(self, control: 'TaskControl', engine: 'TaskEngine', correlation_id: str) -> None:
        """
        Record where the request goes, as it is about to be sent; it is sent unless a cancel marked it.

        Args:
            control: The control it runs through.
            engine: The engine it goes to.
            correlation_id: Its request id there.
        """
        self.control, self.engine, self.correlation_id = control, engine, correlation_id

    def refuse_if_cancelled(self) -> None:
        """
        Stop the request here when a cancel marked it.

        Raises:
            TaskError: TASK_CANCELLED, the code an engine-side cancel answers with.
        """
        if self.cancelled:
            raise TaskError(TaskError.CANCELLED, 'The request was cancelled before it ran')

    def sending(self) -> None:
        """
        Its frame is written now: the ``on_send`` of ``TaskEngine._send_data``.

        Called with nothing awaited between it and the write, so a cancel
        either marked the request first, and the frame is never written, or
        finds it sent, and the cancel it forwards is written to the channel
        after the frame, where the engine already knows the request.

        Raises:
            TaskError: TASK_CANCELLED when a cancel marked it first.
        """
        self.refuse_if_cancelled()
        self.sent = True


class DataCommands(DAPConn):
    """
    DAP command handler for data processing requests to computational tasks.

    This class processes DAP 'rrext_process' commands to facilitate data exchange
    between clients and running task instances. It handles authentication,
    task validation, and data forwarding while maintaining DAP protocol
    compliance for seamless integration with debugging and monitoring tools.

    Key Features:
    - Authenticated data processing requests using API keys
    - Task state validation before processing (ensures tasks are running)
    - Direct data forwarding to target task instances
    - Error handling with comprehensive logging
    - DAP-compliant request/response handling

    Workflow:
    1. Receive 'rrext_process' DAP command from client
    2. Extract authentication credentials and task identification
    3. Validate task exists and is in running state
    4. Forward data processing request to target task
    5. Return processed results to client
    6. Handle and log any processing errors

    Attributes:
        _server: Reference to TaskServer for task lookup and management
        connection_id: Unique identifier for this data processing connection
        transport: Underlying transport mechanism for DAP communication
    """

    def __init__(
        self,
        connection_id: int,
        server: 'TaskServer',
        transport: TransportBase,
        **kwargs,
    ) -> None:
        """
        Initialize a new DataCommands instance for data processing operations.

        Sets up the data processing command handler with connection to the
        task management server and establishes the DAP communication transport.

        Args:
            connection_id (int): Unique identifier for this data processing connection
            server (TaskServer): The server instance managing task lifecycle and access
            transport (TransportBase): Communication transport layer for DAP messages
            **kwargs: Additional arguments passed to parent DAPConn constructor
        """
        pass

    async def on_rrext_process(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """
        Handle DAP 'rrext_process': one frame of the data path (open, write, close, cancel, tool).

        Every frame belongs to a BINDING. An ``open`` (or a standalone ``tool``
        call that names no pipe) starts one: it finds the caller's control,
        takes the engine under its hold and mints the request id. A frame that
        names a ``pipe_id`` attaches to a binding this control already has
        open, through the control's open-pipe record (plan 3.1 P1/P2).

        Args:
            request: The DAP request; ``arguments.subcommand`` selects the frame
                kind, ``arguments.pipe_id`` names an open binding. An open may
                name ``pipelineTraceLevel``: the level the engine binds its pipe
                at for the whole transaction (``caller_stamp``), else the
                control's. A ``cancel`` that names no ``pipeId`` names
                ``requestSeq`` instead: the ``seq`` of a ``process`` request this
                connection has in flight (``_cancel_by_request``).

        Returns:
            The engine's response body in an envelope keyed off this request.

        Raises:
            PermissionError: The caller has no access, names a pipe that is
                not open on their control (or that another caller opened:
                the same answer, so it says nothing of that pipe), cancels a
                ``requestSeq`` that names no one-frame request of theirs
                running on this connection, uses a
                scoped key on a publication that is not free, or sends a
                subcommand only the server sends (``release``).
            TaskError: The engine could not start, or the params were rejected.
            OutOfCreditsError: The control's paying unit is out of credit.
            SubscriptionRequiredError: The caller has no subscription to a
                subscription-priced publication.
            SessionChanged: Another principal holds the connection: before
                the frame went out (R314), or once it came back (R324: no
                body, and an open's pipe closed).
        """
        # Read in Step 1; None until then (a frame refused before Step 1 is answered with its own error)
        standing = None
        # A one-frame request's entry in this connection's table, from its acceptance to its end (_one_frame_began)
        one_frame = None
        try:
            arguments = request.get('arguments')
            if not isinstance(arguments, dict):
                raise ValueError('arguments must be an object')
            if 'pipe_id' in arguments:
                raise TaskError(
                    TaskError.INVALID_ARGUMENT,
                    "Argument 'pipe_id' is retired on protocol 2: use 'pipeId'",
                    field='pipe_id',
                )
            subcommand = arguments.get('subcommand')
            pipe_id = arguments.get('pipeId')

            # Step 0: a subcommand only the server sends is refused before any
            # lookup, engine start or forward: a client never ends IGlobals
            # that other callers' controls may share
            if isinstance(subcommand, str) and subcommand in SERVER_ONLY_SUBCOMMANDS:
                raise PermissionError(f'The {subcommand!r} data subcommand is sent by the server only')

            # A one-frame request is a binding of its own from open to close: it
            # names no pipe, so it can never land on another request's
            if subcommand == 'process' and pipe_id is not None:
                raise ValueError('A process request names no pipeId: it opens, writes and closes its own')

            # An open starts a binding of its own: it never names an existing pipe
            if subcommand == 'open' and pipe_id is not None:
                raise ValueError('An open request names no pipeId: it opens a new pipe')

            # A stream frame belongs to an open pipe, never to a binding of its own
            if subcommand == 'write_stream' and pipe_id is None:
                raise ValueError('A write_stream frame names the pipeId of an open pipe')

            # Step 1: the caller's control for the address; its attribution pays
            # for every binding opened through it (plan 8.3). The session epoch
            # and the account are read first, before any await (R314)
            epoch = getattr(self, '_session_epoch', 0)
            info = self._account_info
            # Who the frame is for and what they may do (R324): its answer goes
            # back only while that principal holds the connection, which a
            # refresh of the same person's token with the same rights does
            standing = session_standing(info)
            # Who the frame is from, as an open pipe compares it: the account
            # (user and org, or the unattended principal), never the socket
            caller = caller_stamp.caller_identity(info)

            # A one-frame request is cancelled by its REQUEST: the cancel names the number this connection sent
            # the process frame under (requestSeq), never a pipe, and goes where that request runs under its own
            # id, with no binding, engine start or credit check of its own (_cancel_by_request)
            if subcommand == 'cancel' and pipe_id is None:
                return await self._cancel_by_request(request, arguments, caller, standing)

            # A one-frame request is reachable for a cancel naming its number from here, its acceptance, until
            # it ends (the finally below). A cancel before its frame is written marks it, and the request stops
            # at the next of its waits (_refuse_if_cancelled): after the address, the store gate, the engine and
            # the credit, or at the write itself (InFlightRequest.sending)
            if subcommand == 'process':
                one_frame = self._one_frame_began(request.get('seq'), caller)

            # A pipe a withdrawal took away tells its opener why (TaskServer.note_cut), whatever is left of its run
            if pipe_id is not None:
                self._server.refuse_cut_pipe(arguments.get('token'), pipe_id, caller, arguments.get('traceId'))
            control = await self._control_for(request, subcommand, pipe_id)
            self._refuse_if_cancelled(one_frame)

            # The control was resolved for that session (an address awaits the
            # resolver): one a second `auth` replaced meanwhile is refused
            # here, before the store gate, the team re-check or a dormant
            # engine's start can run under the next session (R314)
            require_session(self, epoch, _SESSION_CHANGED)

            # Step 2: the binding this frame belongs to: a new one, or the one
            # the named pipe was opened on. A new one is its control's on the
            # engine BEFORE its first frame goes out, so its nodes' self.state
            # and self.files reach the owner from the open on (plan 5.7); it
            # is admitted with no await after the last of its own, so a
            # restart that moved the control meanwhile refuses it instead of
            # racing the drain of the engine it resolved. The gate, the engine
            # and the credit are the snapshot session's, and a session
            # replaced during their awaits is refused with no await before the
            # binding is admitted and the frame's _caller minted
            if pipe_id is None:
                frame = await self._new_binding(control, arguments, info, epoch, one_frame=one_frame)
                require_session(self, epoch, _SESSION_CHANGED)
                # The deploy dispatch is known by its connection (TaskConn.deploy_dispatch),
                # never by the credential; a connection that does not say so is not it
                dispatch = getattr(self, 'deploy_dispatch', False) is True
                self._server.admit_binding(control, frame.engine, frame.correlation_id, info, dispatch=dispatch)
            else:
                require_trace = getattr(self, '_protocol', 1) >= 2
                frame = self._attached_binding(
                    control,
                    pipe_id,
                    arguments.get('traceId'),
                    caller,
                    require_trace=require_trace,
                    answered=subcommand != 'write_stream',
                )

            # Step 3: forward with the caller stamped, as activity of this
            # control; a close retires its record whatever the engine answered.
            # The publication the frame went out on is read now: a repoint
            # while the engine answers moves the control, not this request
            publication = control.publication()
            index_map = getattr(control, 'index_map', None) if pipe_id is None else None
            succeeded = False
            body = None
            kept = False
            # A new binding's request tree is the control's BEFORE its frame
            # goes out: the server numbered it, so an event its nodes emit
            # while the open still runs already finds its owner (on a shared
            # engine it went to ops until the open was answered)
            claimed = None
            if pipe_id is None and frame.trace_number is not None:
                claimed = frame.engine.trace_ref(frame.trace_number)
                # A one-frame request's opener learns the tree's id only from
                # the answer: its events reach it stamped with its own number
                # of the request, which it has held since before it sent it
                seq = request.get('seq') if subcommand == 'process' else None
                self._claim(
                    control,
                    claimed,
                    publication,
                    seq if isinstance(seq, int) else None,
                    index_map=index_map,
                    trace_level=frame.trace_level,
                )
                frame.engine.bind_tree(frame.correlation_id, claimed)
            if subcommand == 'process':
                # A one-frame request is in flight from its send to its answer (ControlStats.in_flight)
                control.stats.totalCount += 1
            stopped = stopped_in_flight(self._server, control)
            if one_frame is not None:
                # Where a cancel that comes once the frame has gone goes: the request's engine, under its id
                one_frame.going_to(control, frame.engine, frame.correlation_id)

            try:
                try:
                    body = await self._forward(control, frame, request, arguments, one_frame=one_frame)
                    succeeded = True
                    if subcommand in ('close', 'process') and object_failed(body):
                        err_text = _object_error_text(body)
                        if err_text:
                            err_trace = (
                                (frame.record.trace_id if frame.record is not None else '')
                                or claimed
                                or _answered_trace(body)
                                or ''
                            )
                            await record_object_error(self._server, control, frame.engine, err_text, err_trace)
                except Exception as exc:
                    if not is_stop_pass_through(exc) and stopped():
                        raise stopped_error(control, self._server) from None
                    if (
                        isinstance(exc, RuntimeError)
                        and subcommand in ('close', 'process')
                        and is_object_runtime_error(exc)
                    ):
                        err_trace = (frame.record.trace_id if frame.record is not None else '') or claimed or ''
                        await record_object_error(self._server, control, frame.engine, str(exc), err_trace)
                    raise
                finally:
                    if subcommand == 'close' and frame.record is not None:
                        # Transport success is not object success: a close the
                        # engine answered normally still carries the object's error
                        # when the pipeline failed it. The record retired is the
                        # one the frame resolved to: another engine's pipe on the
                        # same slot stays open
                        self._retire(control, frame.record, succeeded and not object_failed(body))
                        if (
                            getattr(self, '_protocol', None) == 1
                            and isinstance(pipe_id, int)
                            and not isinstance(pipe_id, bool)
                        ):
                            pipes = getattr(self, '_legacy_pipe_controls', None)
                            if pipes is not None and not any(
                                r.opener == caller for r in control.open_pipes.get(pipe_id, ())
                            ):
                                for key in [k for k in pipes if k[1] == pipe_id]:
                                    remaining = [cid for cid in pipes[key] if cid != control.control_id]
                                    if remaining:
                                        pipes[key] = remaining
                                    else:
                                        pipes.pop(key, None)
                    elif subcommand == 'process':
                        # A binding that opened and closed in the one frame: it
                        # counts in the control's own totals as an open and its
                        # close do, by what the engine answered
                        self._note_processed(control, arguments, succeeded and not object_failed(body))

                if object_failed(body) and stopped():
                    raise stopped_error(control, self._server)

                # Step 4: a successful open is a binding the control now has open,
                # answered with the control it opened on: an open that named an
                # address learns the id its later frames name. A standalone tool
                # call was a binding that opened and closed; so was a one-frame
                # request, answered with its control as an open is
                if subcommand == 'open':
                    kept = self._record_open(control, frame, body, caller, publication, index_map=index_map)
                    if kept:
                        self._stamp_control(body, control, publication[1])
                elif subcommand == 'close' and isinstance(body, dict):
                    version = frame.record.version if frame.record is not None else publication[1]
                    self._stamp_control(body, control, version)
                elif subcommand == 'tool' and pipe_id is None:
                    self._note_borrowed(control, frame, body, publication, index_map=index_map)
                elif subcommand == 'process' and isinstance(body, dict):
                    self._stamp_control(body, control, publication[1])
                    # The tree ran under another id than the one claimed (the
                    # engine was relaunched between the claim and the send, so
                    # its prefix changed, or it numbers its own trees): the id
                    # it answered is this control's too, for what arrives late
                    ran_as = _answered_trace(body)
                    if ran_as and ran_as != claimed:
                        self._claim(control, ran_as, publication, index_map=index_map, trace_level=frame.trace_level)
                        self._server.trace_owners.release(ran_as)
                        frame.engine.bind_tree(frame.correlation_id, ran_as)
            finally:
                # A new binding that is not open now (a standalone tool call, a
                # failed open) has ended: its nodes reach no state or files after it
                if pipe_id is None and not kept:
                    frame.engine.end_binding(frame.correlation_id)
                # The tree claimed ahead of the frame is released with a
                # binding that is not open now, and when the engine started
                # the tree under an id of its own (an engine that does not
                # take the server's number): the one it answered with was
                # claimed by the open's record
                if claimed is not None and (not kept or _answered_trace(body) != claimed):
                    self._server.trace_owners.release(claimed)
                # A request that ended may have been the last one open on an
                # engine a restart moved the control off: that hold goes now.
                # It may also have been the last one open on a control its
                # creator released (rrext_release_task): that control stops now
                if control.draining or control.release_on_empty:
                    await self._server.settle_drains(control)

            # Step 5: the answer is the principal's who sent the frame (R324),
            # read after the last await. Another principal holding the
            # connection now gets no body: what the frame did stands, and a
            # pipe an open opened is closed here, so it is never left open
            # with no one holding its id. A replacing auth still ending the old
            # session is judged by its successor (standing_holds, R324): the old
            # identity is installed until then, but the new one is accepted
            if not standing_holds(self, standing):
                if kept:
                    await self._close_unanswered(control, request, body, info)
                    raise SessionChanged(_OPEN_SESSION_CHANGED)
                raise SessionChanged(_ANSWER_SESSION_CHANGED)

            # Step 6: an open answered after its caller's socket closed reaches
            # no one. The transport lets a handler finish after the peer has
            # gone, so an open that waited for an engine slot is granted then;
            # nobody holds its pipe id, so nobody can write, cancel or close it.
            # Its pipe ends now as one nobody will close (a cancel, then a
            # close), its slot free for the callers still waiting
            if kept and self._connection_closed():
                self._release_unanswered_open(control, frame, body)
                raise ConnectionError(
                    f'The connection closed before the open was answered: pipe {body["pipeId"]} was released'
                )

            # Step 6a: an open answered after its control began stopping or was
            # unregistered (e.g. terminated while the open waited for a free slot
            # on a shared engine): no later frame can address this control, so
            # release the pipe and its engine slot at once and report TASK_STOPPED.
            if kept and (control.stopping or self._server._task_control.get(control.key) is not control):
                self._release_unanswered_open(control, frame, body)
                raise TaskError(
                    TaskError.STOPPED,
                    f'Task "{control.id}" stopped before the open was answered: pipe {body["pipeId"]} was released',
                    address=control.address,
                )

            # Protocol-1 SDKs keep sending the address they passed to open on later
            # write/close/cancel/tool frames instead of the returned controlId.
            if subcommand == 'open' and kept and getattr(self, '_protocol', None) == 1:
                token = arguments.get('token')
                slot = body.get('pipeId')
                if (
                    isinstance(token, str)
                    and token
                    and not is_control_id(token)
                    and isinstance(slot, int)
                    and not isinstance(slot, bool)
                ):
                    pipes = getattr(self, '_legacy_pipe_controls', None)
                    if pipes is None:
                        pipes = {}
                        self._legacy_pipe_controls = pipes
                    live = [
                        cid
                        for cid in pipes.get((token, slot), ())
                        if cid != control.control_id and self._has_open_pipe(cid, slot, caller)
                    ]
                    live.append(control.control_id)
                    pipes[(token, slot)] = live

            # The envelope is keyed off the INBOUND request so the inbound
            # DAPConn correlates it to the originating client (_send_data
            # builds its own outbound packet with a fresh seq)
            return self.build_response(request, body=body)
        except SessionChanged:
            self.debug_message('A data request was refused: the session changed')
            raise
        except Exception as e:
            # The context for debugging; the client gets the original error,
            # unless another principal holds the connection now: an engine's
            # error speaks of the pipe and the data of the one who sent it
            self.debug_message(f'Failed to process data request: {str(e)}')
            if standing is not None and not standing_holds(self, standing):
                raise SessionChanged(_ANSWER_SESSION_CHANGED) from None
            raise
        finally:
            # A one-frame request that has ended, however it ended, is out of a cancel's reach
            if one_frame is not None:
                self._one_frame_ended(request.get('seq'), one_frame)

    # ==== The steps ===================================================================

    def _has_open_pipe(self, control_id: str, slot: int, caller: Tuple[str, str, str]) -> bool:
        """Whether ``control_id`` still holds an open pipe on ``slot`` for ``caller``."""
        control = self._server._task_control.get(control_id)
        return control is not None and any(r.opener == caller for r in control.open_pipes.get(slot, ()))

    async def _control_for(
        self, request: Dict[str, Any], subcommand: Optional[str], pipe_id: Optional[Any] = None
    ) -> 'TaskControl':
        """
        The caller's control for the request's token slot.

        A frame that STARTS a binding (an ``open``, or a standalone ``tool``
        call naming no pipe) takes a CONTROL ID or an ADDRESS: an address,
        bare or rooted, resolves through ``TaskServer.resolve_target`` the
        way submit() does and starts a publication nobody has called
        recently (plan section 1: send, pipe and both HTTP doors; plan 3.6
        for the tool borrow). The open answers with the control id, and
        every later frame of the pipe names that id: a frame on an open pipe
        takes a CONTROL ID only, so it can never land on a sibling control
        the address would resolve to by then. A ``=control/`` value in the
        slot is a control id, anything else an address. Either way the registry hit
        is followed by the caller check, never by the id alone.

        Args:
            request: The DAP request.
            subcommand: The frame kind.
            pipe_id: The slot the frame names, None for a frame that opens
                its own binding.

        Returns:
            The control.

        Raises:
            TaskError: TASK_INVALID_ARGUMENT for the retired ``team`` option
                or a bad target; as ``resolve_target`` otherwise.
        """
        arguments = request.get('arguments') or {}
        token = arguments.get('token')
        if subcommand in ('open', 'tool', 'process') and pipe_id is None:
            # The retired team option is refused on every frame that starts a
            # binding, whichever form its token slot takes
            refuse_team_option(arguments)
            if not is_control_id(token):
                resolution = await self._server.resolve_target(self._account_info, str(token or ''), 'task.data')
                return resolution.control
        if (
            pipe_id is not None
            and getattr(self, '_protocol', None) == 1
            and isinstance(token, str)
            and not is_control_id(token)
            and isinstance(pipe_id, int)
            and not isinstance(pipe_id, bool)
        ):
            pipes = getattr(self, '_legacy_pipe_controls', None)
            candidates = pipes.get((token, pipe_id)) if pipes is not None else None
            if candidates:
                caller = caller_stamp.caller_identity(self._account_info)
                live = [cid for cid in candidates if self._has_open_pipe(cid, pipe_id, caller)]
                if live and len(live) < len(candidates):
                    # A control in the list ended without this caller's close
                    # (stopped, unpublished, revoked): the close path drops the
                    # ones the caller closed, so the frame may be meant for the
                    # ended one and must not follow the surviving pipe. The list
                    # is kept, so every address frame on the slot is refused
                    # until the caller closes the survivor by its controlId
                    raise PermissionError(
                        f'Pipe {pipe_id} names a pipe on {len(candidates)} controls for {token!r}, '
                        f'{len(candidates) - len(live)} of them ended: send the controlId returned by open'
                    )
                if not live:
                    revoked_map = getattr(self._server, '_connection_revoked_controls', None)
                    revoked = [cid for cid in candidates if cid in revoked_map] if revoked_map is not None else []
                    if len(revoked) == 1:
                        pipes[(token, pipe_id)] = revoked
                        return self.get_control(
                            {**request, 'arguments': {**arguments, 'token': revoked[0]}}, 'task.data'
                        )
                    pipes.pop((token, pipe_id), None)
                if len(live) == 1:
                    return self.get_control({**request, 'arguments': {**arguments, 'token': live[0]}}, 'task.data')
                if len(live) > 1:
                    raise PermissionError(
                        f'Pipe {pipe_id} names an open pipe on {len(live)} controls for {token!r}: send the controlId returned by open'
                    )
        return self.get_control(request, 'task.data')

    async def _new_binding(
        self,
        control: 'TaskControl',
        arguments: Dict[str, Any],
        account: Any,
        epoch: int,
        *,
        one_frame: Optional['InFlightRequest'] = None,
    ) -> '_Frame':
        """
        Start a binding: an open, or a standalone tool call.

        Args:
            control: The caller's control.
            arguments: The frame's arguments; ``params`` is consumed here.
            account: The handler's session snapshot: the store gate checks
                its key scope (R314), never a session that replaced it.
            epoch: The snapshot's ``_session_epoch``: the team re-check and a
                dormant engine's start (its databases authorized with the
                session's credential) run only while it is still the
                connection's (``engine_for``).
            one_frame: A one-frame request's entry: a cancel that marked it
                stops the binding after the wait it landed in (the store
                gate, the engine, the credit), before the next step is taken.

        Returns:
            The frame: the engine under the control's hold, a fresh request id,
            and the admitted per-call params.

        Raises:
            TaskError: TASK_PARAM_REJECTED; TASK_INVALID_ARGUMENT (``field='token'``)
                for data sent to a run whose source drives itself; TASK_CANCELLED
                for a one-frame request its caller cancelled; or the engine
                could not start.
            OutOfCreditsError: The paying unit is out of credit.
            PermissionError: A scoped key on a publication that is not free.
            SubscriptionRequiredError: No subscription to a paid publication.
        """
        # Step 1: the store gate (plan 0 S9/S10, 8.4), before a stopped engine
        # is started for a caller who may not use the listing: a binding that
        # names a control id reaches no resolver, so the control's own cached
        # verdict answers here. A request cancelled meanwhile starts no engine
        await store_gate.require_access(control, account)
        self._refuse_if_cancelled(one_frame)

        # Step 1a: data for a source that takes none is refused before a dormant
        # engine is started for it; a tool call hands the source no data
        carries_data = arguments.get('subcommand') in _DATA_FRAMES
        if carries_data:
            refuse_data_to_self_driven(control)

        # Step 2: the engine under the control's hold, started again when it
        # stopped on its inactivity timer (plan 7.2) after the caller's team
        # access is re-checked; refused first if the gate's await saw the
        # session replaced
        # session replaced; the data check is made again on the shape that starts
        engine = await engine_for(self, control, 'task.data', epoch=epoch, refusal=_SESSION_CHANGED, data=carries_data)
        # A request cancelled while the engine started asks no credit
        self._refuse_if_cancelled(one_frame)

        # Step 3: per-call params enter by the open: admitted by public name
        # against the control's parameters map, then by value against the
        # node's descriptors (plan 5.4 item 5); a rejected key never reaches
        # the engine. The per-node form is the stamp's to resolve, against the
        # control as it is when the open goes out (the credit check awaits)
        admitted = caller_stamp.admit_params(control, arguments.pop('params', None))

        # Step 4: credit, on the control's paying unit, before any bytes reach
        # the subprocess (plan 0 S9); the engine-side gate stays for the
        # bindings EaaS never sees
        await self._require_credit(control)
        # A request cancelled while its credit was asked is admitted to nothing
        self._refuse_if_cancelled(one_frame)

        # Step 5: a server-minted request id; a client never names another
        # request's binding (ALB seam 7). The request tree is numbered here
        # too: its owner is claimed before the frame goes out
        return _Frame(
            engine=engine,
            correlation_id=uuid.uuid4().hex,
            admitted_params=admitted,
            trace_number=engine.next_trace(),
            trace_level=caller_stamp.level_of(arguments, control),
        )

    @staticmethod
    def _attached_binding(
        control: 'TaskControl',
        pipe_id: Any,
        trace_id: Any,
        caller: Tuple[str, str, str],
        *,
        require_trace: bool = False,
        answered: bool = False,
    ) -> '_Frame':
        """
        The binding a write/close/cancel/tool frame names, from the control's open-pipe record.

        The record is the ownership check and the engine pin (plan 3.1 P1/P2):
        a slot that is not open on the CALLER's control is refused here, never
        forwarded (on a shared engine the slot number alone must never reach
        the subprocess), and the frame goes to the engine the pipe opened on,
        whatever the control holds now: a pipe opened before a restart moved
        the control to another engine finishes on the engine it opened on.

        A pipe answers only the caller who opened it. The control admits more
        callers than its own person (a teammate, an org admin), so only the
        records ``caller`` opened are looked at: another caller's pipe is not
        there for this frame, and the frame gets the very refusal a slot
        nobody opened gets, which says nothing of the pipe. ``caller`` is the
        account (``caller_stamp.caller_identity``), not the connection: the
        opener signed in again on a new connection, as the same user in the
        same org, is the same caller and reaches the pipe.

        A slot is reused: the engine frees it when it reaps a pipe idle, and
        the control's next open may get it. A frame that names the request
        tree its open answered with (``traceId``, which is never reused) must
        name the record's: a handle whose pipe was reaped is refused, never
        run inside the binding that took its slot (nor allowed to close it).

        Slots are numbered per engine, so a control a restart moved holds the
        same slot open on two engines at once: the pipe still finishing on the
        engine it moved off, and one opened on its new engine. A frame naming
        its tree resolves to that tree's record, on that tree's engine. A
        frame that names no tree (an older SDK) is checked by slot alone, and
        only while the slot names one pipe: when it names pipes on two engines
        it cannot say which, and it is refused rather than sent to either.

        Args:
            control: The caller's control.
            pipe_id: The slot the frame names.
            trace_id: The ``traceId`` the frame names, or None.
            caller: Who the frame is from (``caller_stamp.caller_identity``).
            require_trace: Whether a frame naming no tree is refused when the open answered with one
                (protocol 2 connections).
            answered: Whether the engine answers the frame. One naming a pipe whose slot was handed on then
                goes to that pipe's engine, which refuses it under its own request id and knows why the pipe
                ended (``PIPE_RECLAIMED`` for one it reaped idle).

        Returns:
            The frame on the recorded engine, under the open's request id.

        Raises:
            PermissionError: The slot is not open on this control by this
                caller, is open for another binding than the one the frame
                was opened as, or (for a frame naming no tree) is open on more
                than one engine.
        """
        # Step 0: a pipe that ended when its engine gave the slot out again: the engine says how it ended. The
        # frame carries that pipe's request id, so the engine never runs it in the binding on the slot now
        gone = control.handed_on.get(str(trace_id)) if answered and trace_id is not None else None
        if gone is not None and gone.opener == caller:
            return _Frame(engine=gone.engine, correlation_id=gone.correlation_id, record=gone)

        # Step 1: the slot's records the caller opened, on the caller's control. Another caller's are left out
        # before anything below looks at the slot, so each answer is the one it would be without them
        records = [record for record in control.open_pipes.get(pipe_id) or [] if record.opener == caller]
        if not records:
            raise PermissionError(f'Pipe {pipe_id} is not open on your control for {control.address!r}')

        # Step 2: a frame naming no tree resolves by slot alone on protocol 1
        # (1.x SDKs), and only to the slot's one pipe; protocol 2 requires traceId
        # whenever the open answered with one so a stale handle cannot reach a reused slot
        if trace_id is None:
            if require_trace and any(record.trace_id for record in records):
                raise PermissionError(
                    f'Pipe {pipe_id} on your control for {control.address!r} requires the traceId '
                    'the open answered with'
                )
            if len(records) > 1:
                raise PermissionError(
                    f'Pipe {pipe_id} names a pipe on each of {len(records)} engines of your control for '
                    f'{control.address!r} (a restart moved it while a pipe was open): send the traceId the open '
                    'answered with on every frame of the pipe, as current SDKs do'
                )
            record = records[0]
            return _Frame(engine=record.engine, correlation_id=record.correlation_id, record=record)

        # Step 3: a frame naming its tree resolves to that tree's record; a record the engine gave no tree to
        # answers for the slot when it is the slot's only one. A reaped pipe's slot serves another now
        wanted = str(trace_id)
        record = next((candidate for candidate in records if candidate.trace_id == wanted), None)
        if record is None and len(records) == 1 and not records[0].trace_id:
            record = records[0]
        if record is None:
            raise PermissionError(
                f'Pipe {pipe_id} is not open on your control for {control.address!r}: the pipe this handle '
                'opened has ended (closed, or reaped idle), and its slot now serves another request'
            )
        return _Frame(engine=record.engine, correlation_id=record.correlation_id, record=record)

    def _one_frame_began(self, seq: Any, caller: Tuple[str, str, str]) -> Optional['InFlightRequest']:
        """
        Make a one-frame request reachable for a cancel naming its number (``_cancel_by_request``), from its acceptance.

        Keyed by the ``seq`` this connection sent the ``process`` frame under,
        in a table of the connection's own, so only this connection reaches
        it. The table's cost on the request is this one insert and the delete
        in ``_one_frame_ended``; the event loop is the only thread that touches
        the table or the entry, so no lock is taken.

        Args:
            seq: The ``seq`` of the inbound ``process`` request.
            caller: Who sent it (``caller_stamp.caller_identity``).

        Returns:
            The entry, to hand to ``_one_frame_ended``; None when the request has
            no number, or its number is already in flight (a client that reuses
            one keeps the first request reachable, not the second).
        """
        if not isinstance(seq, int) or isinstance(seq, bool):
            return None
        running = getattr(self, '_one_frame_requests', None)
        if running is None:
            running = self._one_frame_requests = {}
        entry = InFlightRequest(caller)
        return entry if running.setdefault(seq, entry) is entry else None

    def _one_frame_ended(self, seq: Any, entry: 'InFlightRequest') -> None:
        """
        Put a one-frame request out of a cancel's reach once it has ended, however it ended.

        Args:
            seq: The ``seq`` the entry is under.
            entry: What ``_one_frame_began`` returned.
        """
        running = getattr(self, '_one_frame_requests', None)
        if running is not None and running.get(seq) is entry:
            del running[seq]

    @staticmethod
    def _refuse_if_cancelled(entry: Optional['InFlightRequest']) -> None:
        """
        Stop a one-frame request its caller cancelled before it was forwarded, at the wait the cancel landed in.

        Called after each wait between the request's acceptance and its send
        (the address, the store gate, the engine, the credit), so the request
        takes the next step only when no cancel came; the waits of the send
        itself end at the write (``InFlightRequest.sending``). What it already
        holds is released by the paths that release it on any failure: the
        binding and its claimed tree by the handler's ``finally``, the
        control's request count by ``_forward``'s.

        Args:
            entry: The request's entry; None for a frame that is not a one-frame request.

        Raises:
            TaskError: TASK_CANCELLED, the code an engine-side cancel answers with.
        """
        if entry is not None:
            entry.refuse_if_cancelled()

    async def _cancel_by_request(
        self,
        request: Dict[str, Any],
        arguments: Dict[str, Any],
        caller: Tuple[str, str, str],
        standing: Any,
    ) -> Dict[str, Any]:
        """
        Cancel a one-frame request this connection sent, named by its number (``requestSeq``).

        A ``process`` frame or a ``submit`` with inline data (``SubmitCommands``):
        both are in the one table, by the ``seq`` they were sent under, and
        both become one ``process`` frame on an engine. Neither names a pipe:
        its client learns no pipe id before the answer. So the cancel names the ``seq`` its client sent the
        ``process`` frame under, looked up in this connection's own table
        (``_one_frame_began``): another connection's numbers are not there,
        and a request another caller sent on this connection (the session
        changed since) gets the same refusal as a number nothing runs under,
        which says nothing of that request.

        A request whose frame is not yet written (still resolving its address,
        passing the store gate, starting its engine, asking its credit, waiting
        for its engine to run or for the engine's data channel) is marked
        cancelled and the cancel is acknowledged at once: the request stops at
        the end of the wait it is in, at the latest at the write
        (``InFlightRequest.sending``), and answers ``TASK_CANCELLED``. A
        request whose frame is written is cancelled by its engine: the cancel
        goes there, stamped with the request's own ``correlationId``, by which
        the engine finds it (``DataConn._cancel_one_frame``). Either way the
        cancel starts no binding, starts no engine and asks no credit.

        Args:
            request: The inbound DAP request (its envelope is reused).
            arguments: Its arguments: ``subcommand`` ``cancel`` and ``requestSeq``.
            caller: Who sent the cancel (``caller_stamp.caller_identity``).
            standing: The sender's standing (``session_standing``), for the answer (R324).

        Returns:
            ``{cancelled: True}`` (the engine's answer once the request was forwarded), in an envelope keyed off
            this request.

        Raises:
            PermissionError: The number names no one-frame request this caller has running on this connection.
            SessionChanged: Another principal holds the connection once the engine has answered (R324).
        """
        # Step 1: the request the number names, on this connection, sent by this caller
        seq = arguments.get('requestSeq')
        running = getattr(self, '_one_frame_requests', None) or {}
        entry = running.get(seq) if isinstance(seq, int) and not isinstance(seq, bool) else None
        if entry is None or entry.caller != caller:
            raise PermissionError(f'Request {seq!r} is not running on your control')

        # Step 2: not written yet: marked, and the request stops at the end of its current wait. Nothing is
        # awaited between this read and the mark, and the request reads the mark at the write itself
        # (InFlightRequest.sending), so it either sees the mark and is never written, or its frame is on the
        # engine's channel already and the cancel below is written to that channel after it
        if not entry.sent:
            entry.cancelled = True
            self.debug_message(f'Cancelled request {seq} before it was forwarded')
            return self.build_response(request, body={'cancelled': True})

        # Step 3: to the engine the request runs on, under the request's own id. A frame of its own (no params,
        # no tree number), so the stamp carries the id and nothing that starts a binding; the number is the
        # server's to read and does not go on
        forwarded = {name: value for name, value in arguments.items() if name != 'requestSeq'}
        body = await self._forward(
            entry.control,
            _Frame(engine=entry.engine, correlation_id=entry.correlation_id),
            request,
            forwarded,
        )

        # Step 4: the answer is the principal's who sent the cancel (R324), read after the last await
        if not standing_holds(self, standing):
            raise SessionChanged(_ANSWER_SESSION_CHANGED)
        return self.build_response(request, body=body)

    async def _forward(
        self,
        control: 'TaskControl',
        frame: '_Frame',
        request: Dict[str, Any],
        arguments: Dict[str, Any],
        caller: Any = None,
        *,
        one_frame: Optional['InFlightRequest'] = None,
    ) -> Any:
        """
        Send one frame to its engine with the caller stamped; return the engine's body.

        Args:
            control: The caller's control.
            frame: The binding the frame belongs to.
            request: The inbound DAP request (its envelope is reused).
            arguments: The frame's arguments as the client sent them.
            caller: The account the frame's ``_caller`` is minted from; None
                for the connection's own (a frame the client sent, minted
                with no await after its session check).
            one_frame: A one-frame request's entry: it is marked sent at the
                frame's write (``_send_data``'s ``on_send``), and a cancel that
                marked it before then stops the frame there, unwritten.

        Returns:
            The engine's response body.

        Raises:
            TaskError: TASK_CANCELLED for a one-frame request cancelled before it was sent.
        """
        # Step 1: strip-then-inject the caller context (plan 5.3): every
        # reserved key the client sent is removed, the server's _caller set
        # (the control id on every frame, the control's config on the open).
        # A stream frame's data is a view of the message it arrived in.
        # The stamp deep-copies the arguments, which a view does not allow (and bytes pass
        # through uncopied anyway), so the view is held aside and goes on as it is
        view = arguments.get('data')
        if isinstance(view, memoryview):
            arguments = {name: value for name, value in arguments.items() if name != 'data'}
        else:
            view = None
        stamped = caller_stamp.prepare(
            self,
            control,
            arguments,
            correlation_id=frame.correlation_id,
            admitted_params=frame.admitted_params,
            caller=caller,
            trace_number=frame.trace_number,
        )
        if view is not None:
            stamped['data'] = view
        # An open carries its request id in the clear too: the engine's
        # idempotent open keys on it (ALB seam 7); a one-frame request's too,
        # so the engine runs it once
        if arguments.get('subcommand') in ('open', 'process'):
            stamped['correlationId'] = frame.correlation_id
        # The bytes a write carries count toward this control's own totals
        # (a stream frame is a write; its data may be a view, counted in bytes)
        streamed = arguments.get('subcommand') == 'write_stream'
        if arguments.get('subcommand') in ('write', 'write_stream') and frame.record is not None:
            frame.record.bytes += view.nbytes if view is not None else len(arguments.get('data') or b'')
        forwarded = dict(request)
        forwarded['arguments'] = stamped

        # Step 2: the request is activity of THIS control only, and in flight
        # through it until the answer comes back: its idle clock is held
        # meanwhile, so a request longer than the ttl is never expired
        # mid-flight; another holder of the engine keeps aging
        control.begin_request()
        seq = arguments.get('streamSeq')
        try:
            # A start that never confirms running is engine_start_failed. A pipe's engine ran when it opened: one
            # that has ended since cut the pipe's request, which is told so as a request in flight is (_send_data)
            try:
                await wait_running(frame.engine)
            except TaskError as error:
                if frame.record is None or error.code not in (TaskError.STOPPED, TaskError.COMPLETED):
                    raise
                raise frame.engine._cut_by_end() from error
            # In flight from the send to the answer, per control and engine:
            # the engine's CPU meanwhile is billable work (R190), and only
            # then; an open pipe between frames is idle
            with frame.engine.request_in_flight(control.key):
                # A stream frame goes to the task as the event it came as: nothing answers it,
                # so the pipe stays in flight on it after the send (_stream_began)
                if streamed:
                    opened = frame.record is not None and frame.record.stream_bracket is None
                    if frame.record is not None:
                        _stream_began(control.key, frame.record, seq)
                    try:
                        response = await frame.engine._send_data(forwarded, stream=True)
                    except BaseException:
                        if opened and frame.record is not None:
                            _stream_settled(frame.record)
                        raise
                else:
                    # A one-frame request is marked sent at the write, or stopped there by a cancel that came first
                    response = await frame.engine._send_data(
                        forwarded, on_send=None if one_frame is None else one_frame.sending
                    )
        finally:
            # An acknowledged write of the stream that came back, sent after every event so far:
            # the engine has taken them all (or the stream failed), so they are in flight no more.
            # Events sent after this write keep the pipe in flight until the next one
            if (
                not streamed
                and frame.record is not None
                and frame.record.stream_bracket is not None
                and isinstance(seq, int)
                and seq > frame.record.stream_high
            ):
                _stream_settled(frame.record)
            control.end_request()
            if frame.record is not None:
                frame.record.last_activity = control.last_activity
            # The engine the frame went to dates its idle time from it, at the
            # instant the control's own clock just took: a pipe finishing on an
            # engine a restart moved the control off keeps that engine from
            # aging while its frames still go there
            frame.engine.note_activity(control.last_activity)
        return response.get('body')

    def _record_open(
        self,
        control: 'TaskControl',
        frame: '_Frame',
        body: Any,
        opener: Tuple[str, str, str],
        publication: Tuple[str, Optional[int]],
        index_map: Any = None,
    ) -> bool:
        """
        Record a successful open on the control: the slot, its engine, its request tree and who opened it.

        The tree is CLAIMED for the control (plan 7.5): its pipe-tagged events
        route to this control only, the opener connection first. The opener is
        recorded so the pipe answers that caller only (``_attached_binding``).

        The record goes beside any the slot already has on OTHER engines: an
        engine numbers its own slots, so the pipe a restart left finishing on
        the engine the control moved off keeps its record while it is open. A
        record of the same slot on the SAME engine is a pipe that engine has
        ended (it hands a slot out again only once it is free: a pipe reaped
        idle), so it is retired as a binding that ended without its close.

        Args:
            control: The caller's control.
            frame: The binding the open started.
            body: The engine's open response (``pipe_id``, wire ``traceId``).
            opener: Who opened it (``caller_stamp.caller_identity`` of the open's account).
            publication: The control's publication when the open went out (``TaskControl.publication``).

        Returns:
            True when the binding is open on the control now.
        """
        # Step 1: only an open the engine answered with a slot is a binding the control has open
        if not isinstance(body, dict) or body.get('pipeId') is None:
            return False
        trace_id = str(body.get('traceId') or '')
        slot = body['pipeId']

        # Step 2: a pipe this engine already ended on the slot goes, as a binding that did not complete; the
        # slot's pipes on other engines stay
        for ended in [record for record in control.open_pipes.get(slot, []) if record.engine is frame.engine]:
            self._retire(control, ended, False)
            if ended.trace_id:
                control.handed_on[ended.trace_id] = ended
                if len(control.handed_on) > MAX_HANDED_ON:
                    del control.handed_on[next(iter(control.handed_on))]

        # Step 3: the new pipe's record, its count, and its request tree claimed for the control
        control.open_pipes.setdefault(slot, []).append(
            OpenPipe(
                engine=frame.engine,
                trace_id=trace_id,
                correlation_id=frame.correlation_id,
                opener=opener,
                version=publication[1],
                last_activity=control.last_activity,
            )
        )
        control.stats.totalCount += 1
        self._claim(control, trace_id, publication, index_map=index_map, trace_level=frame.trace_level)
        # The tree is the binding's on the engine: it is final when the binding ends (R327)
        frame.engine.bind_tree(frame.correlation_id, trace_id)
        return True

    @staticmethod
    def _stamp_control(body: Dict[str, Any], control: 'TaskControl', version: Optional[int]) -> None:
        """
        Stamp the control identity (controlId, address, resolved, team, version, appId) onto a data response.

        Uses ``control_identity_stamps`` alongside ``cmd_submit._stamps`` so every
        data path — ``send()``, ``pipe().close()``, ``POST /webhook/<address>``,
        ``POST /task/data/<address>``, and MCP ``send_data`` — reports which rung
        and version served the request.
        """
        body['controlId'] = control.control_id
        body['address'] = control.address
        body.update(control_identity_stamps(control, version))

    @staticmethod
    def _note_processed(control: 'TaskControl', arguments: Dict[str, Any], succeeded: bool) -> None:
        """
        Count a one-frame request's end in the control's own totals (plan 7.5): completed or failed.

        Its binding was counted when the frame went out, so it shows in flight until now.

        Args:
            control: The caller's control.
            arguments: The frame's arguments (its ``data`` is the binding's size).
            succeeded: Whether the engine answered and the object did not fail.
        """
        size = len(arguments.get('data') or b'')
        if succeeded:
            control.stats.completed(size)
        else:
            control.stats.failed(size)

    def _claim(
        self,
        control: 'TaskControl',
        trace_id: str,
        publication: Tuple[str, Optional[int]],
        request_seq: Optional[int] = None,
        index_map: Any = None,
        trace_level: str = '',
    ) -> None:
        """
        Claim a request tree for the control, paid by the control's attribution (plan 7.5, 8.3).

        Every control runs for exactly one caller, so its row of the rung
        table (``TaskControl.billing``) is that caller's: two callers of one
        team publication hold two controls and bill two rows.

        Args:
            control: The caller's control.
            trace_id: The tree's wire traceId.
            publication: The publication the request went out on (``TaskControl.publication`` then).
            request_seq: The opener's number of a one-frame request (``TraceOwner.request_seq``), else None.
            index_map: The pipeline component map the request opened under.
            trace_level: The level the request runs at.
        """
        team, version = publication
        self._server.trace_owners.claim(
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
            index_map=index_map if index_map is not None else getattr(control, 'index_map', None),
            trace_level=trace_level,
        )

    async def _close_unanswered(self, control: 'TaskControl', request: Dict[str, Any], body: Any, caller: Any) -> None:
        """
        Close a pipe whose open goes unanswered: another principal holds the connection now (R324).

        The open was recorded on the control, but its answer (the pipe id
        every later frame names) is not sent, so nobody could send its
        close. It is closed here as a client's close would be: the close
        goes to the engine the pipe is open on, under the opener's account,
        the record is retired and the binding ended. Best effort: a close
        the engine refuses still retires the record, as any close does.

        Args:
            control: The caller's control.
            request: The open's inbound request (its envelope is reused).
            body: The engine's open response (``pipeId``, ``traceId``).
            caller: The opener's account, the handler's snapshot.
        """
        trace_id = body.get('traceId')
        arguments = {'subcommand': 'close', 'pipeId': body['pipeId']}
        if trace_id:
            arguments['traceId'] = trace_id
        try:
            frame = self._attached_binding(
                control, body['pipeId'], trace_id or None, caller_stamp.caller_identity(caller)
            )
        except PermissionError as e:
            # Nothing is recorded under the slot any more (the engine reaped it): nothing to close
            self.debug_message(f'An unanswered open has no record left to close: {e}')
            return
        succeeded = False
        closed = None
        try:
            closed = await self._forward(control, frame, request, arguments, caller=caller)
            succeeded = True
        except Exception as e:
            self.debug_message(f'Closing an unanswered open failed: {e}')
        finally:
            # Retiring ends the binding too, as a client's close does
            if frame.record is not None:
                self._retire(control, frame.record, succeeded and not object_failed(closed))
            if control.draining or control.release_on_empty:
                await self._server.settle_drains(control)

    def _connection_closed(self) -> bool:
        """
        Whether this connection's socket has closed, so an answer sent now reaches no one.

        A server-side disconnect drains with the socket still connected, so
        its handlers' answers go out; only a socket that is gone reads closed.

        Returns:
            True when the transport is no longer connected.
        """
        # A handler driven with no transport has no socket to lose
        transport = getattr(self, '_transport', None)
        return transport is not None and not transport.is_connected()

    def _release_unanswered_open(self, control: 'TaskControl', frame: '_Frame', body: Dict[str, Any]) -> None:
        """
        End a pipe whose open was granted after its caller's connection closed.

        The open's answer, the pipe id every later frame names, reached no
        one, so the pipe ends as one nobody will close: its record retired as
        a binding that did not complete, and its engine slot released with a
        cancel then a close (``_release_engine_slot``), so the object fails
        before any node's close hook could commit it and the slot is free
        now, not when the engine reaps the pipe idle.

        Args:
            control: The control the open recorded the pipe on.
            frame: The open's binding (its request id names the record).
            body: The engine's open answer (``pipeId``).
        """
        # Step 1: the open's own record on the slot: a pipe on another engine under the same slot number stays
        slot = body['pipeId']
        records = [
            record for record in control.open_pipes.get(slot, []) if record.correlation_id == frame.correlation_id
        ]

        # Step 2: retired as not completed, then the engine's end of it, scheduled
        for record in records:
            self._retire(control, record, False)
            self._release_engine_slot(control, slot, record)

        # Step 3: a control a restart moved off an engine lets it go once its last pipe there is gone
        self._server.settle_drains_soon(control)

    def _retire(self, control: 'TaskControl', record: OpenPipe, succeeded: bool) -> None:
        """
        A pipe ended: its record is retired and the binding counted.

        It ended when its close went through (or failed), or when its engine
        gave its slot to a new open. Only ``record`` leaves its slot: a pipe
        open on another engine under the same slot number keeps its own record.

        Args:
            control: The caller's control.
            record: The record of the pipe that ended (the one its frame resolved to).
            succeeded: Whether the engine accepted the close AND the object went through.
        """
        # Step 1: out of its slot, found by identity (two records can hold equal values); a record already
        # retired counts nothing again, and a slot left with no pipe goes
        slot = next((slot for slot, held in control.open_pipes.items() if any(entry is record for entry in held)), None)
        if slot is None:
            return
        remaining = [entry for entry in control.open_pipes[slot] if entry is not record]
        if remaining:
            control.open_pipes[slot] = remaining
        else:
            del control.open_pipes[slot]

        # Step 2: the control's own counts (plan 7.5): what its bindings did
        if succeeded:
            control.stats.completed(record.bytes)
        else:
            control.stats.failed(record.bytes)
        # Step 3: the tree is released; it lingers for the grace, then is
        # forgotten. The binding has ended: its nodes reach no state or files,
        # and no event of its stream is in flight any more
        _stream_settled(record)
        self._server.trace_owners.release(record.trace_id)
        record.engine.end_binding(record.correlation_id)

    def _note_borrowed(
        self,
        control: 'TaskControl',
        frame: '_Frame',
        body: Any,
        publication: Tuple[str, Optional[int]],
        index_map: Any = None,
    ) -> None:
        """
        A standalone tool call opened and closed a binding in one frame: claim and release its tree.

        Its events may still arrive within the grace, so the owner is recorded
        for that long and nothing else. The tree is the binding's on the
        engine, final when the binding ends right after (R327).

        Args:
            control: The caller's control.
            frame: The binding the tool call ran as.
            body: The tool response (``traceId`` of the borrowed pipe).
            publication: The control's publication when the call went out (``TaskControl.publication``).
        """
        trace_id = str((body or {}).get('traceId') or '') if isinstance(body, dict) else ''
        if not trace_id:
            return
        control.stats.totalCount += 1
        control.stats.completed()
        self._claim(control, trace_id, publication, index_map=index_map, trace_level=frame.trace_level)
        self._server.trace_owners.release(trace_id)
        frame.engine.bind_tree(frame.correlation_id, trace_id)

    def _close_session_pipes(self) -> None:
        """
        Close every data pipe this connection opened: its session ended, or another principal replaced it (R324).

        A pipe's record lives on the caller's control, not on the socket, so
        one left open would outlive the session that opened it, with its id
        known only to that session. The pipes are found from the request
        trees this connection opened (``TraceOwners.opened_by``), never by a
        walk of the registry, and each record goes through ``_retire``, the
        close path every pipe ends by: retired as a binding that did not
        complete, its tree released with the billing it was claimed with (the
        session that opened it pays for what it did), and its binding ended,
        so its nodes reach no state or files after it. A record the engine
        gave no tree (an engine before traceIds) has no owner entry and is
        left to the engine's idle reaper.

        The engine's slot of each pipe retired here is released too, off this
        path (``_release_engine_slot``): without it the slot stays held until
        the engine reaps the pipe idle.

        Synchronous: ``TaskConn._end_session`` calls it before its first
        await, so no frame of the ending session interleaves with it.
        """
        # Clear protocol-1 address->controlId bindings when the session's pipes end
        pipes = getattr(self, '_legacy_pipe_controls', None)
        if pipes is not None:
            pipes.clear()
        # Step 1: the live trees this connection opened, read once (each retire releases one)
        for trace_id, owner in self._server.trace_owners.opened_by(self._connection_id):
            control = self._server._task_control.get(owner.control_key)
            if control is None:
                continue

            # Step 2: the tree's record on its control, retired as not completed, and its engine slot released
            records = [
                (slot, record)
                for slot, held in control.open_pipes.items()
                for record in held
                if record.trace_id == trace_id
            ]
            for slot, record in records:
                self._retire(control, record, False)
                self._release_engine_slot(control, slot, record)

            # Step 3: a control a restart moved off an engine lets it go once its last pipe there is gone
            if records:
                self._server.settle_drains_soon(control)

    def _release_engine_slot(self, control: 'TaskControl', slot: Any, record: OpenPipe) -> None:
        """
        Schedule the engine's end of a pipe whose session ended, so its slot is free now, not when it is reaped idle.

        Scheduled, never awaited: the session's end runs this before its first
        await. An open granted after its connection closed ends its pipe the
        same way (``_release_unanswered_open``). With no running loop the
        engine's idle reaper takes the slot.

        Args:
            control: The control the pipe was open on.
            slot: The slot the engine numbered the pipe with.
            record: The pipe's record, retired already.
        """
        schedule_engine_pipe_release(control, slot, record, self.debug_message)

    async def _require_credit(self, control: 'TaskControl') -> None:
        """
        Refuse a request on a control whose paying unit is out of credit (plan 0 S9).

        Read from the server's credit watch (``credit_watch``): one record
        per paying org, which the account is asked about only as the org
        comes due, not once per request or per control. A request of an org
        the watch holds as refused is not routed to its engine. A refused org
        is read again within ``CONST_SPEND_ALLOW_SECONDS``, so a topped up
        account is admitted within that time.

        Args:
            control: The resolved control; its org is the paying unit.

        Raises:
            OutOfCreditsError: The account refused the spend.
        """
        from ..credit_watch import credit_watch

        refusal = await credit_watch.verdict(control.billing.org_id)
        if refusal:
            raise OutOfCreditsError(f'{refusal} ({control.address})')
