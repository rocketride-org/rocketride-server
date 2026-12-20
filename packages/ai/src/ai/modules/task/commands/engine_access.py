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
Engine access shared by the commands that run a request through a control.

One rule for the data path, the profiler and ``submit()``: a request through
a DORMANT control (its engine stopped on the inactivity timer, or crashed after
it confirmed running) starts the engine again with the team's CURRENT secrets,
so the restart re-checks the caller's access to the team the way the explicit
restart does. ``get_control`` grants a run's owner access by identity alone,
without asking whether they are still on the team; this is where that question
is asked.
"""

import asyncio
import time
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any, AsyncIterator, Awaitable, Callable, Optional, TypeVar, Union

from ai.account.roots import KIND_CONTROL, KIND_NONE

from ..address import Target, parse_target
from ..types import EngineEnding, EngineState, SessionChanged, TaskError, require_session

if TYPE_CHECKING:
    from ..task_control import TaskControl
    from ..task_engine import TaskEngine
    from ..task_server import Resolution

T = TypeVar('T')

#: How many times one call by name looks for a copy that can answer it. A look is lost only to a copy withdrawn
#: or moved under the call, so a second one is rare; the limit ends a call whose publisher keeps publishing and unpublishing
CALL_LOOKS = 5


def takes_any_rung(target: Union[str, Target]) -> bool:
    """
    Whether a target is a bare name, which the first rung that serves it answers: no rung, version or run id.

    Read from what the caller sent: a resolution's own target has lost its version (``_resolve_version``).
    """
    if not target:
        return False
    parsed = target if isinstance(target, Target) else parse_target(target)
    return parsed.root == KIND_NONE and parsed.version is None


def _names_a_run(target: Union[str, Target]) -> bool:
    """Whether a target is a run id, which only that run answers."""
    return bool(target) and (target if isinstance(target, Target) else parse_target(target)).root == KIND_CONTROL


def named_version(target: Union[str, Target]) -> Optional[int]:
    """The version a target names, or None: a request that names one is never run on another."""
    if not target:
        return None
    return (target if isinstance(target, Target) else parse_target(target)).version


async def call_by_name(
    conn,
    info: Any,
    target: Union[str, Target],
    begin: Callable[['Resolution'], Awaitable[T]],
    *,
    epoch: int,
    refusal: str,
) -> T:
    """
    Resolve a target for a data request and begin the request on the copy that answers it.

    A bare name means the first rung that serves the pipe. The copy a look
    chose can be unpublished or disabled before the request reaches an engine,
    its run moved to another version or engine, or its rung rolled back while
    the call moves the run; the call then looks again, from the first rung, with the publications read
    anew. ``begin`` does everything up to the request's admission on the engine
    and nothing after it, so a request an engine has is never sent twice, and
    what it checks (payment, permission, parameters, credit) is checked on the
    copy that answers.

    A target that names its rung or its version looks again only when the copy
    was lost while the call moved its run to a newer version (the rung was
    rolled back or unpublished, or the run ended), on the same rung and for the
    same version; a version deleted meanwhile is the answer. One that names a
    control id is looked up once.

    Args:
        conn: The command connection.
        info: The account the request is made for.
        target: The target, as text or parsed.
        begin: Prepares the request on the resolved control, up to its admission.
            It leaves nothing behind when it raises.
        epoch: The handler's ``_session_epoch`` snapshot.
        refusal: The ``SessionChanged`` message when the session was replaced.

    Returns:
        What ``begin`` returned for the copy that answered.

    Raises:
        Exception: The last look's refusal, as ``resolve_target`` or ``begin`` raised it.
    """
    server = conn._server
    version = named_version(target)
    left = None
    look = 0
    while True:
        look += 1
        since = time.monotonic()
        control = chosen = None
        try:
            resolution = await server.resolve_target(info, target, 'task.data')
            control = resolution.control
            chosen = server.copy_as_it_is(control)
            if left is not None:
                server.log_call_moved(target, left, chosen.label)
                left = None
            return await begin(resolution)
        except SessionChanged:
            # The whole request is refused, whatever became of the run it had found
            raise
        except Exception as error:
            # A run that went on to another version refuses by that one's rules (its parameters, its payment, its
            # engine): not an answer to a name that gives a version
            if version is not None and control is not None and control.version != version:
                server.refuse_lost(control, version)
            if not isinstance(error, RuntimeError):
                raise
            # Step 1: only a copy a name lost is looked past, and only so often
            lost = None
            if look < CALL_LOOKS:
                lost = server.copy_withdrawn(error, control, since) or server.copy_moved(error, control, chosen)
            if lost is None or not (takes_any_rung(target) or (lost.rung and not _names_a_run(target))):
                raise
            # A deleted version never comes back, so a name that gives it has its answer: what to call instead
            if version is not None and getattr(error, 'code', None) == TaskError.NOT_REGISTERED:
                raise
            if left is not None:
                server.log_call_moved(target, left, lost.copy)
            left = lost
            # A version named without a rung stays on the rung this look chose
            named = target if isinstance(target, Target) else parse_target(target)
            if named.version is not None and named.root == KIND_NONE:
                target = named._replace(root=lost.rung, ref=lost.team, by_id=bool(lost.team))

        # Step 2: the next look is for the same session
        require_session(conn, epoch, refusal)


async def engine_for(
    conn,
    control: 'TaskControl',
    perm: str,
    *,
    epoch: Optional[int] = None,
    refusal: str = '',
    data: bool = False,
    recheck: Optional[Callable[[], None]] = None,
) -> 'TaskEngine':
    """
    The engine a request through ``control`` runs on, started again when it is dormant.

    The permission re-check is read from the connection's session, with no
    await between it and the start. A handler that snapshotted its session
    passes its ``epoch``: a session replaced since (a second ``auth``
    while the handler awaited) is refused here, before it is read, so a
    dormant engine is never started under the next session's permission.

    Args:
        conn: The command connection (``verify_team_permission`` and ``_server``).
        control: The control the request resolved.
        perm: The team permission the request needs (``'task.data'``,
            ``'task.control'``).
        epoch: The handler's ``_session_epoch`` snapshot; None checks nothing
            (a handler with no await before this call).
        refusal: The ``SessionChanged`` message when the epoch moved.
        data: The request carries a caller's data (an open, a one-frame request, a submit): the engine
            that starts is refused when its source drives itself (:func:`refuse_data_to_self_driven`).
        recheck: Raises when the request is no longer for this control (its run went on to another version, or
            ended). Asked after the waits, so no engine is started for a request its admission would refuse.

    Returns:
        TaskEngine: The engine under the control's hold.

    Raises:
        SessionChanged: ``epoch`` is not the connection's any more.
        PermissionError: The caller no longer holds ``perm`` on the team.
        TaskError: TASK_INVALID_ARGUMENT when ``data`` is sent to an engine whose source drives itself.
        TaskError: The engine could not start (``ensure_engine``).
    """
    # Step 0: the session the handler resolved the control for, still
    if epoch is not None:
        require_session(conn, epoch, refusal or 'The session changed while the request was prepared: send it again')

    # Step 1: a restart loads the team's current secrets: re-check the team
    if control.dormant:
        conn.verify_team_permission(control.teamId, perm)

    def authorize(shape: Any) -> None:
        """Refuse the start of a team pipe's listener or scan to a caller without task.control on that team."""
        # The session the frame was resolved for, still (the waits before this may have let another in)
        if epoch is not None:
            require_session(conn, epoch, refusal or 'The session changed while the request was prepared: send it again')
        if recheck is not None:
            recheck()
        # The permission first: a caller who may not control the team's task learns nothing else about it
        if _team_self_driven(control, shape):
            conn.verify_team_permission(control.teamId, 'task.control')
        # The caller's early data check read the shape before the waits; a restart that finished during them
        # may have moved the control to a listener or a scan, which would start here and leave the data
        # waiting for a target it never binds. Refused on the shape that will actually start
        if data and getattr(shape, 'self_driven', False):
            raise _data_refusal(control)

    # Step 2: the live engine, or the one started again under the same key
    # (plan 7.2). Starting a team pipe's listener or scan again is
    # controlling a task: it needs task.control on the team, whatever the
    # request asks for. Judged on the engine that will actually start, after
    # the waits a restart can move the control in (``authorize``); refused,
    # the run stays dormant
    try:
        engine = await conn._server.ensure_engine(control, authorize=authorize)
    except RuntimeError as error:
        _refuse_withdrawn(conn, control, error)
        raise
    # ``authorize`` is asked only when this call starts the engine. When another caller started it during the
    # waits (a restart moved the control to a listener or a scan, and its own request woke it), the engine is
    # returned without that question: a caller's data is refused for it here, as it would have been there
    if data and getattr(engine, 'self_driven', False):
        raise _data_refusal(control)
    return engine


def refuse_data_to_self_driven(control: 'TaskControl') -> None:
    """
    Refuse a caller's data for a run whose entry source drives itself (a listener or a scan).

    Such a source pulls its own work and binds no target a caller's pipe could
    reach, so the engine would hold an open (or a one-frame request) until its
    target wait gives up. The rule is the one the engine key reads
    (``EngineShape.self_driven``): the shape a moved control's next request
    starts, else its engine's. Called before a dormant engine is started for
    the data, by the frames that carry data only (a tool call carries none).
    The common case, answered early: :func:`engine_for` (``data=True``) checks
    again the shape that starts, after the waits a restart can finish in, and
    the engine it returns, which another caller may have started meanwhile.

    Args:
        control: The caller's control.

    Raises:
        TaskError: TASK_INVALID_ARGUMENT, ``field='token'``, naming the source.
    """
    # Step 1: the source's kind as the engine the data would run on is keyed:
    # the shape a restart moved the spec to, else the engine the control holds
    shape = control.moved_to if control.moved else control.task
    if shape is None or not shape.self_driven:
        return

    # Step 2: a bad target, named by the source the run starts from
    raise _data_refusal(control)


def _data_refusal(control: 'TaskControl') -> TaskError:
    """The refusal of a caller's data for a run whose source drives itself, naming the source."""
    return TaskError(
        TaskError.INVALID_ARGUMENT,
        f'The source "{control.source}" ({control.provider}) of {control.address} drives itself (a listener or '
        'a scan) and takes no data: nothing can be sent to it. Send to a pipeline whose source takes data, '
        'such as a webhook, chat or dropper source',
        field='token',
    )


def _team_self_driven(control: 'TaskControl', shape: Any) -> bool:
    """
    Whether starting ``shape`` for ``control`` starts a team pipe's listener or scan.

    Only a control on the team rung: a person's own run (``@me``, a dev run)
    keeps its billing team in ``teamId``, and its owner wakes it on the
    request's own permission, as before.

    Args:
        control: The dormant control.
        shape: The engine about to start (``EngineShape``).

    Returns:
        True when the control is on the team rung and the engine's source drives itself.
    """
    return getattr(control, 'rung', '') == 'team' and bool(getattr(shape, 'self_driven', False))


async def look_again(conn, ended: EngineEnding, target: Any, epoch: int, refusal: str) -> None:
    """
    Let a call whose engine ended before it had the request begin again, once, for the same session.

    An end still under way is waited for first, so the second look does not meet the same one. Every check is made again
    on that look. A run id whose run was taken away during the wait is not looked for: the call is told why here
    (``TaskServer.refuse_ended``).

    Args:
        conn: The command connection.
        ended: The error of the first look.
        target: What the call named, if anything.
        epoch: The session the call began in.
        refusal: What a call whose session changed is told.

    Raises:
        SessionChanged: Another principal holds the connection.
        TaskError: The run was withdrawn, or stopped, while the call waited; or its engine did not finish ending in time.
    """
    control = ended.control
    engine = control.task if control is not None and control.ending else None
    ended_in_time = engine is None or await engine.settled()
    require_session(conn, epoch, refusal)
    # A stop ends the wait early, and is the reason then: of the run, or of its engine, which the second look tells
    if control is not None:
        conn._server.refuse_ended(control, conn._account_info, by_id=_names_a_run(target))
    if not ended_in_time and engine.ends_unasked:
        raise engine.still_ending()


def _refuse_withdrawn(of: Any, control: Optional['TaskControl'], error: Exception, ran: bool = False) -> None:
    """Give an unpublish or a deletion as the reason of ``error``, when it ended the engine a request waited for.

    ``of`` is the connection or the engine of the request, which knows the server; ``ran``: its pipe was open already.
    """
    if getattr(control, 'cut_by', '') and not isinstance(error, EngineEnding):
        raise of._server.withdrawn(control, control.cut_by, ran=ran) from error


async def send_data(conn, control: 'TaskControl', engine: 'TaskEngine', frame: Any, **kwargs: Any) -> Any:
    """``TaskEngine._send_data`` for a request through ``control``: one its run's withdrawal or stop cut is told so."""
    opened = (frame.get('arguments') or {}).get('pipeId') is not None
    try:
        async with _until_stopped(control, engine, refused_ran=opened, cut_ran=True):
            return await engine._send_data(frame, **kwargs)
    except Exception as error:
        if isinstance(error, EngineEnding):
            error.control = control
        told = conn._server.told_cut(control, error)
        if told is error:
            raise
        raise told from error


@asynccontextmanager
async def _until_stopped(
    control: Optional['TaskControl'], engine: 'TaskEngine', *, refused_ran: bool, cut_ran: bool
) -> AsyncIterator[None]:
    """
    Wait for ``engine`` inside this only until the run is stopped there (``TaskControl.cut_on``), never by time.

    Args:
        control: The control the request came through; None for a wait no run's stop ends.
        engine: The engine waited for.
        refused_ran: The request may have run in part already when it comes here after the stop.
        cut_ran: It may have when the stop ends its wait.

    Raises:
        TaskError: TASK_STOPPED; nothing is sent when the run was stopped before.
    """
    if control is None:
        yield
        return
    if engine in control.cut_engines:
        raise _stopped(control, ran=refused_ran)
    wait = asyncio.timeout(None)
    waiting = (engine, wait)
    control.waiting.add(waiting)
    try:
        async with wait:
            yield
    except TimeoutError:
        if not wait.expired():
            raise
        raise _stopped(control, ran=cut_ran) from None
    finally:
        control.waiting.discard(waiting)


def _stopped(control: 'TaskControl', ran: bool) -> TaskError:
    """What a request is told whose run was stopped on an engine that goes on for others; ``ran``: it had the request."""
    if not ran:
        return TaskError(
            TaskError.STOPPED, f'{control.address!r} was stopped before this request ran; nothing of it ran'
        )
    return TaskError(
        TaskError.STOPPED,
        f'{control.address!r} was stopped while this request was running; it may have run in part',
        mayHaveRun=True,
    )


async def wait_running(engine: 'TaskEngine', control: Optional['TaskControl'] = None, *, opened: bool = False) -> None:
    """
    Wait until ``engine`` confirmed running; a start that never confirms is ``engine_start_failed``.

    ``wait_for_running`` gives up when the subprocess has emitted nothing for
    ``CONST_MAX_READY_TIME`` (a liveness detector, not a deadline, plan 3.1)
    and raises a bare ``TimeoutError``; callers get the structured error of
    plan 3.8 instead, with the engine key.

    The callers (a data frame, a submit's round trip, a profiler command)
    send a REQUEST to the engine, so this is the wait for an engine that can
    serve one, not the wait on a start (``TaskServer.start_task``): a run that
    already completed, even the clean end of a scan, cannot take the request
    and answers ``TASK_COMPLETED``.

    Args:
        engine: The engine a request is about to run on.
        control: The control it came through.
        opened: It is a frame of a pipe that was open already.

    Raises:
        TaskError: TASK_ENGINE_START_FAILED with ``engineKey``.
        TaskError: TASK_ENGINE_UNAVAILABLE with the reason: the run was withdrawn during the wait.
        TaskError: TASK_STOPPED: the run was stopped during the wait, and the engine goes on for others.
        EngineEnding: The engine ran and is ending, or ended, by itself.
    """
    try:
        async with _until_stopped(control, engine, refused_ran=opened, cut_ran=opened):
            await engine.wait_for_running()
    except EngineEnding as ended:
        ended.control = control
        raise
    except TimeoutError as exc:
        raise TaskError(
            TaskError.ENGINE_START_FAILED,
            f'The engine {engine.engine_key!r} did not confirm running: {exc}',
            engineKey=engine.engine_key,
        ) from exc
    except TaskError as exc:
        _refuse_withdrawn(engine, control, exc, ran=opened)
        # A subprocess that completed or was stopped BEFORE it ever confirmed
        # running never started: that is the start failure too. An engine that
        # ran and then ended keeps its terminal code
        if exc.code in (TaskError.COMPLETED, TaskError.STOPPED) and engine.state is EngineState.FAILED:
            raise TaskError(
                TaskError.ENGINE_START_FAILED,
                f'The engine {engine.engine_key!r} ended before it confirmed running: {exc}',
                engineKey=engine.engine_key,
            ) from exc
        # One that ran and stopped by itself has not had the request, which looks for the run's engine again
        if exc.code == TaskError.STOPPED and getattr(engine, 'dormant_reason', None) in ('ttl', 'crash'):
            raise EngineEnding(engine.engine_key, control) from exc
        raise
