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

from typing import TYPE_CHECKING, Any, Optional

from ..types import EngineState, TaskError, require_session

if TYPE_CHECKING:
    from ..task_control import TaskControl
    from ..task_engine import TaskEngine


async def engine_for(
    conn, control: 'TaskControl', perm: str, *, epoch: Optional[int] = None, refusal: str = ''
) -> 'TaskEngine':
    """
    The engine a request through ``control`` runs on, started again when it is dormant.

    The permission re-check is read from the connection's session, with no
    await between it and the start. A handler that snapshotted its session
    passes its ``epoch`` (R314): a session replaced since (a second ``auth``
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

    Returns:
        TaskEngine: The engine under the control's hold.

    Raises:
        SessionChanged: ``epoch`` is not the connection's any more.
        PermissionError: The caller no longer holds ``perm`` on the team.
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
        if _team_self_driven(control, shape):
            conn.verify_team_permission(control.teamId, 'task.control')

    # Step 2: the live engine, or the one started again under the same key
    # (plan 7.2). Starting a team pipe's listener or scan again is
    # controlling a task: it needs task.control on the team, whatever the
    # request asks for. Judged on the engine that will actually start, after
    # the waits a restart can move the control in (``authorize``); refused,
    # the run stays dormant
    return await conn._server.ensure_engine(control, authorize=authorize)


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


async def wait_running(engine: 'TaskEngine') -> None:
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

    Raises:
        TaskError: TASK_ENGINE_START_FAILED with ``engineKey``.
    """
    try:
        await engine.wait_for_running()
    except TimeoutError as exc:
        raise TaskError(
            TaskError.ENGINE_START_FAILED,
            f'The engine {engine.engine_key!r} did not confirm running: {exc}',
            engineKey=engine.engine_key,
        ) from exc
    except TaskError as exc:
        # A subprocess that completed or was stopped BEFORE it ever confirmed
        # running never started: that is the start failure too. An engine that
        # ran and then ended keeps its terminal code
        if exc.code in (TaskError.COMPLETED, TaskError.STOPPED) and engine.state is EngineState.FAILED:
            raise TaskError(
                TaskError.ENGINE_START_FAILED,
                f'The engine {engine.engine_key!r} ended before it confirmed running: {exc}',
                engineKey=engine.engine_key,
            ) from exc
        raise
