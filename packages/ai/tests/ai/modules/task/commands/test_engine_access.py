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

"""Unit tests for ai.modules.task.commands.engine_access and the waits on an engine.

A request through a DORMANT control restarts its engine with the team's
current secrets, so the caller's team access is re-checked first; a live
control is served without the extra check. A wait on a start accepts a clean
completion of a source that runs by itself; a request waiting to be served
needs a live engine.
"""

import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from rocketride.types.task import TASK_STATE, TASK_STATUS

from ai.modules.task.commands.engine_access import engine_for, wait_running
from ai.modules.task.task_engine import TaskEngine
from ai.modules.task.types import EngineState, TaskError


def _conn(*, denied=False):
    """A command connection whose team check can be made to refuse."""
    verify = MagicMock(side_effect=PermissionError('no longer on the team') if denied else None)
    return SimpleNamespace(
        verify_team_permission=verify, _server=SimpleNamespace(ensure_engine=AsyncMock(return_value='engine'))
    )


@pytest.mark.asyncio
async def test_a_dormant_control_rechecks_the_team_before_its_engine_restarts():
    """The restart loads the team's current secrets: an owner who left the team is refused before it."""
    conn = _conn(denied=True)
    control = SimpleNamespace(dormant=True, teamId='team-1')

    with pytest.raises(PermissionError):
        await engine_for(conn, control, 'task.data')

    conn.verify_team_permission.assert_called_once_with('team-1', 'task.data')
    conn._server.ensure_engine.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_dormant_control_with_team_access_restarts_its_engine():
    """The check passes: the engine is started again under the same key."""
    conn = _conn()
    control = SimpleNamespace(dormant=True, teamId='team-1')

    assert await engine_for(conn, control, 'task.control') == 'engine'

    conn.verify_team_permission.assert_called_once_with('team-1', 'task.control')
    # No credential goes along: a start asks nothing about databases; only the check of the engine
    # that will actually start rides with it
    conn._server.ensure_engine.assert_awaited_once()
    args, kwargs = conn._server.ensure_engine.await_args
    assert args == (control,) and set(kwargs) == {'authorize'} and callable(kwargs['authorize'])


@pytest.mark.asyncio
async def test_a_live_control_is_served_without_the_team_check():
    """A live engine loads nothing new: the request keeps today's owner-by-identity access."""
    conn = _conn(denied=True)
    control = SimpleNamespace(dormant=False, teamId='team-1')

    assert await engine_for(conn, control, 'task.data') == 'engine'

    conn.verify_team_permission.assert_not_called()


@pytest.mark.asyncio
async def test_an_engine_that_never_confirms_running_is_engine_start_failed():
    """wait_for_running's bare TimeoutError becomes the plan 3.8 error, carrying the engine key."""
    engine = SimpleNamespace(engine_key='hash-1:user-a', wait_for_running=AsyncMock(side_effect=TimeoutError('silent')))

    with pytest.raises(TaskError) as err:
        await wait_running(engine)
    assert (err.value.code, err.value.engineKey) == (TaskError.ENGINE_START_FAILED, 'hash-1:user-a')


@pytest.mark.asyncio
async def test_a_running_engine_passes_wait_running():
    """No conversion on the happy path."""
    engine = SimpleNamespace(engine_key='k', wait_for_running=AsyncMock())

    await wait_running(engine)

    engine.wait_for_running.assert_awaited_once_with()


# =============================================================================
# A START IS RUNNING OR A CLEAN COMPLETION OF A SOURCE THAT RUNS BY ITSELF
# =============================================================================


def _engine_that(state: int, *, self_driven: bool, exit_code: int = 0, exit_message: str = '') -> TaskEngine:
    """
    An engine whose status already reads ``state``: what a poll sees when the run got there before it.

    Args:
        state: The ``TASK_STATE`` value the status reads.
        self_driven: Whether its entry source runs by itself (a listener, a scan).
        exit_code: The run's exit code.
        exit_message: The run's exit message.

    Returns:
        The engine, with only what the wait reads set.
    """
    # Only the status, the source's kind, whether the engine is shared and the liveness clock are read by the wait
    engine = TaskEngine.__new__(TaskEngine)
    engine._status = TASK_STATUS(state=state, exitCode=exit_code, exitMessage=exit_message)
    engine.self_driven = self_driven
    engine.shared = False
    engine._last_event_time = time.time()
    engine.engine_key = 'hash-1:user-a'
    engine.state = EngineState.STOPPED
    return engine


@pytest.mark.asyncio
async def test_a_start_of_a_scan_that_finished_before_the_first_poll_succeeded():
    """A scan of a small folder completes cleanly before the wait ever sees it running: it started."""
    engine = _engine_that(TASK_STATE.COMPLETED.value, self_driven=True)

    await engine.wait_for_running(start=True)


@pytest.mark.asyncio
async def test_a_request_source_that_completed_before_it_could_take_data_did_not_start():
    """A request source finishing before it served anything is the fault it always was."""
    engine = _engine_that(TASK_STATE.COMPLETED.value, self_driven=False)

    with pytest.raises(TaskError) as err:
        await engine.wait_for_running(start=True)
    assert err.value.code == TaskError.COMPLETED


@pytest.mark.asyncio
async def test_a_request_waiting_to_be_served_still_needs_a_live_engine():
    """The data path's wait is no start: a scan that already ended cannot take the request."""
    engine = _engine_that(TASK_STATE.COMPLETED.value, self_driven=True)

    with pytest.raises(TaskError) as err:
        await wait_running(engine)
    assert err.value.code == TaskError.COMPLETED


@pytest.mark.asyncio
async def test_a_failed_run_reports_its_failure_on_a_start():
    """A scan that failed reads CANCELLED, never COMPLETED: its start fails with its own message."""
    engine = _engine_that(
        TASK_STATE.CANCELLED.value, self_driven=True, exit_code=1, exit_message='the folder could not be read'
    )

    with pytest.raises(TaskError) as err:
        await engine.wait_for_running(start=True)
    assert (err.value.code, str(err.value)) == (TaskError.STOPPED, 'the folder could not be read')


@pytest.mark.asyncio
@pytest.mark.parametrize('self_driven', [True, False])
@pytest.mark.parametrize('start', [True, False])
async def test_a_running_engine_passes_either_wait(self_driven, start):
    """Running is a start and a live engine for every source."""
    engine = _engine_that(TASK_STATE.RUNNING.value, self_driven=self_driven)

    await engine.wait_for_running(start=start)


def _control_for_data():
    """A live control whose refusal can name its source and address."""
    return SimpleNamespace(
        dormant=False, teamId='team-1', source='listen_1', provider='rocketride.telegram', address='acme.bot.listen_1'
    )


@pytest.mark.asyncio
async def test_data_for_an_engine_another_caller_started_as_a_listener_is_refused():
    """The data check is made on the engine that is returned, not only on the one this call starts.

    Failing first: ``authorize`` is asked only when this call starts the engine. A restart that moved the control
    to a listener, with another caller waking it during the waits, returned that engine without the question, and
    the data then waited for a target the listener never binds.
    """
    conn = _conn()
    conn._server.ensure_engine = AsyncMock(return_value=SimpleNamespace(self_driven=True))

    with pytest.raises(TaskError) as refused:
        await engine_for(conn, _control_for_data(), 'task.data', data=True)
    assert refused.value.code == TaskError.INVALID_ARGUMENT
    assert 'drives itself' in str(refused.value)

    # A tool call carries no data: the same engine is returned to it
    engine = await engine_for(conn, _control_for_data(), 'task.data')
    assert engine.self_driven is True


@pytest.mark.asyncio
async def test_data_is_refused_for_the_shape_this_call_would_start():
    """The engine_for callback refuses a self-driven shape for a data request, and lets a tool call start it."""
    conn = _conn()
    asked = {}

    async def ensure_engine(control, *, authorize):
        asked['authorize'] = authorize
        authorize(SimpleNamespace(self_driven=True))
        return SimpleNamespace(self_driven=False)

    conn._server.ensure_engine = ensure_engine
    control = _control_for_data()
    control.rung = None

    with pytest.raises(TaskError, match='drives itself'):
        await engine_for(conn, control, 'task.data', data=True)
