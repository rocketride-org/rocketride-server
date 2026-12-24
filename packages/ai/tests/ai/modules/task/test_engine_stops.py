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
An engine that ends under a request: what the request is told (``TaskEngine._send_data``).

The engine's own teardown is the real one (``_terminated``); only its process and its data connection are stand-ins.
No test waits for time: each lets the calls go as far as they can (``_settle``), then looks. The waits of the code
itself are made long, so a call that is still waiting when the test looks has not been answered by an event.
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from ai.modules.task import task_engine, task_server
from ai.modules.task.commands.cmd_data import DataCommands
from ai.modules.task.task_control import DeploymentRef
from ai.modules.task.task_engine import SHARED_EXIT_CRASHED, TaskEngine
from ai.modules.task.task_server import (
    CONNECTION_UNREACHABLE_REASON,
    CONSENT_REVOKED_REASON,
    CONST_DELETED_REASON,
    PUBLISHER_LEFT,
    VERSION_DELETED_REASON,
    _revoked_cause,
)
from ai.modules.task.types import TaskError, TaskPermissionDenied

from .test_task_channel import _client
from .test_task_engine import _ending_task
from .test_task_engine_sharing import _caller, _data_conn, _pipeline, _publish, _server, _start, catalog, clock, engines

__all__ = ['catalog', 'clock', 'engines']  # fixtures the server's tests use


@pytest.fixture(autouse=True)
def _long_waits(monkeypatch):
    """Every wait of the code is longer than any test: a call the test finds answered was answered by an event."""
    monkeypatch.setattr(task_engine, 'CONST_CHANNEL_DATA_WAIT', 3600.0)


async def _settle():
    """Let every task go as far as it can without time."""
    for _ in range(20):
        await asyncio.sleep(0)


def _running(*, shared=True):
    """A running engine with a data connection, whose output has not closed yet (``_terminated`` not run)."""
    # A segfault: a crash on every platform (Windows has no SIGKILL, so a -9 there is no crash)
    t = _ending_task(-11)
    t.shared = shared
    t._provider = None
    t._data_lock = asyncio.Lock()
    t._dial = AsyncMock(side_effect=AssertionError('no dial: the test says when a connection comes'))
    TaskEngine._reset_channel_state(t)
    t._channel_signalled = True
    client = _client('c1')
    client.dap_request = AsyncMock(side_effect=AssertionError('nothing is sent'))
    client.did_fail = MagicMock(side_effect=lambda response: response.get('success') is False)
    t._data_client = client
    t._data_connected.set()
    return t, client


def _lost(t, client):
    """The connection closes under the request in flight, as the data client does it: forgotten, then the request fails."""

    async def closed(**_):
        t._on_data_client_gone(client)
        raise ConnectionError('Connection closed')

    client.dap_request = AsyncMock(side_effect=closed)


async def _sent(t, subcommand='process', **arguments):
    """One data request through ``_send_data``, started: the test looks at it when it wants."""
    request = {'command': 'rrext_process', 'arguments': {'subcommand': subcommand, **arguments}}
    send = asyncio.ensure_future(TaskEngine._send_data(t, request))
    await _settle()
    return send


def _error_of(send):
    """What a finished call raised."""
    assert send.done(), 'the call is still waiting'
    error = send.exception()
    assert error is not None, 'the call succeeded'
    return error


@pytest.mark.asyncio
@pytest.mark.parametrize('shared', [True, False])
async def test_a_request_in_flight_when_its_engine_dies_is_told_so_with_a_code(shared):
    """R03-C05-02-b1. Before: the bare transport text 'Connection closed', with no code.

    A crash: the data connection closes first, the engine's output a moment later. The request is told once the
    server knows how the engine ended, and the error says that it may have run.
    """
    t, client = _running(shared=shared)
    _lost(t, client)
    send = await _sent(t)
    assert not send.done(), 'it waits to learn whether the engine ended or only its connection'

    await TaskEngine._terminated(t)
    await _settle()

    error = _error_of(send)
    assert isinstance(error, TaskError) and error.code == TaskError.STOPPED
    assert error.wire_fields() == {'mayHaveRun': True}
    # A shared engine's holder reads the fixed sentence of how it ended; a private engine's owner its own text
    assert str(error).startswith(SHARED_EXIT_CRASHED if shared else t._status.exitMessage)
    assert t._status.exitMessage


@pytest.mark.asyncio
async def test_a_connection_that_breaks_while_its_engine_lives_keeps_its_error():
    """The engine asks for a new connection and gets it: it lives on, so the request keeps today's error, at once."""
    t, client = _running()
    _lost(t, client)
    send = await _sent(t)
    assert not send.done()

    t._data_client = _client('c2')
    t._data_connected.set()
    await _settle()

    error = _error_of(send)
    assert type(error) is ConnectionError and str(error) == 'Connection closed'


@pytest.mark.asyncio
async def test_a_request_the_ending_engine_says_it_cut_is_told_so_with_a_code():
    """R03-C11-03-b1. Before: the engine's inner words ("this instance belongs to a call that has finished ..."), no code.

    The engine's data door says ``ENGINE_CUT`` for a request that failed while the engine was told to stop.
    """
    t, client = _running()
    client.dap_request = AsyncMock(
        return_value={'success': False, 'code': 'ENGINE_CUT', 'message': 'The engine stopped'}
    )
    send = await _sent(t)

    error = _error_of(send)
    assert isinstance(error, TaskError) and error.code == TaskError.STOPPED
    assert error.wire_fields() == {'mayHaveRun': True}


@pytest.mark.asyncio
async def test_a_request_that_waits_for_a_connection_is_told_at_once_when_the_engine_ends():
    """R03-C05-05-b1. Before: it waited the whole wait (5 s), then 'Task is not running ...' with no code.

    The engine ended before the request went out: nothing of it ran, so it may be sent again, and the error says so.
    """
    t, client = _running()
    t._data_client = None
    t._data_connected.clear()
    send = await _sent(t)
    assert not send.done(), 'it waits for the connection the engine asked for'

    await TaskEngine._terminated(t)
    await _settle()

    error = _error_of(send)
    assert isinstance(error, TaskError) and error.code == TaskError.ENGINE_UNAVAILABLE
    assert 'send it again' in str(error)
    assert error.wire_fields() == {}
    client.dap_request.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('arguments', 'code', 'fields'),
    [
        # A request that would take a new pipe: nothing of it ran
        ({'subcommand': 'process'}, TaskError.ENGINE_UNAVAILABLE, {}),
        ({'subcommand': 'open'}, TaskError.ENGINE_UNAVAILABLE, {}),
        # A frame of a pipe that was open on the engine: its request ran in part
        ({'subcommand': 'write', 'pipeId': 3}, TaskError.STOPPED, {'mayHaveRun': True}),
        ({'subcommand': 'close', 'pipeId': 3}, TaskError.STOPPED, {'mayHaveRun': True}),
    ],
)
async def test_a_request_that_comes_after_the_end_is_told_so_with_a_code(arguments, code, fields):
    """Before: 'Task is terminating, cannot process data requests', with no code."""
    t, client = _running()
    await TaskEngine._terminated(t)
    send = await _sent(t, **arguments)

    error = _error_of(send)
    assert isinstance(error, TaskError) and (error.code, error.wire_fields()) == (code, fields)
    client.dap_request.assert_not_awaited()


@pytest.mark.asyncio
async def test_an_error_of_a_living_engine_is_passed_on_as_it_is():
    """A node's own failure on an engine that runs on is the request's, not the engine's end."""
    t, client = _running()
    client.dap_request = AsyncMock(return_value={'success': False, 'message': 'the node failed'})
    send = await _sent(t)

    error = _error_of(send)
    assert type(error) is RuntimeError and str(error) == 'the node failed'


# ---------------------------------------------------------------------------
# A pipe open on a run that was taken away, or whose engine ended (R03-C04-04-b2)
# ---------------------------------------------------------------------------

#: What a frame of a pipe the caller does not have is told, and what a pipe a withdrawal cut was told before
_NOT_YOURS = 'Access denied: not your control, or it no longer exists'


@pytest.fixture
def answering(monkeypatch):
    """Engines that are running and answer an open with pipe 1, anything else with an empty body."""

    async def send(self, data, *, stream=False):
        opening = data['arguments']['subcommand'] == 'open'
        return {'body': {'pipeId': 1, 'traceId': 't-1'} if opening else {}}

    monkeypatch.setattr(TaskEngine, 'wait_for_running', AsyncMock())
    monkeypatch.setattr(TaskEngine, '_send_data', send)


async def _opened(ts, control):
    """The caller's pipe 1 open on ``control``, and the connection it came on."""
    conn = _data_conn(ts, control)
    await DataCommands.on_rrext_process(conn, {'arguments': {'token': control.address, 'subcommand': 'open'}})
    assert control.open_pipes.get(1)
    return conn


async def _frame(conn, control, subcommand='write', *, gone=True, trace_id=None):
    """A later frame of pipe 1, the run gone from the registry (``gone``) as after a removal; what it is told."""
    if gone:
        conn.get_control = MagicMock(side_effect=TaskPermissionDenied(_NOT_YOURS))
    arguments = {'token': control.key, 'subcommand': subcommand, 'pipeId': 1, 'data': b'x'}
    if trace_id is not None:
        arguments['traceId'] = trace_id
    with pytest.raises(Exception) as told:
        await DataCommands.on_rrext_process(conn, {'arguments': arguments})
    return told.value


def _not_yours(error):
    """Today's answer to a frame of a pipe the caller does not have."""
    return isinstance(error, TaskPermissionDenied) and str(error) == _NOT_YOURS


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'reason',
    [
        'unpublished',
        CONST_DELETED_REASON,
        CONSENT_REVOKED_REASON,
        PUBLISHER_LEFT,
        CONNECTION_UNREACHABLE_REASON,
        VERSION_DELETED_REASON,
    ],
)
@pytest.mark.parametrize('subcommand', ['write', 'close'])
async def test_every_later_frame_of_a_pipe_whose_run_was_withdrawn_is_told_why(
    catalog, engines, answering, reason, subcommand
):
    """Before: TASK_PERMISSION_DENIED 'Access denied: not your control, or it no longer exists'."""
    ts = _server()
    control = await _publish(ts, _pipeline(), user='user-a', rung='me')
    conn = await _opened(ts, control)

    await ts.remove_task(control.key, reason=reason)

    for _ in range(2):  # each frame, not only the first
        told = await _frame(conn, control, subcommand)
        assert told.code == TaskError.ENGINE_UNAVAILABLE
        assert (told.reason, told.address) == (reason, control.address)
        assert str(told).startswith(_revoked_cause(reason, control.address))
        assert told.wire_fields() == {'mayHaveRun': True}


@pytest.mark.asyncio
async def test_a_pipe_open_on_a_run_of_a_deleted_version_is_told_the_version_was_deleted(catalog, engines, answering):
    """Before: the delete's pass ended the run, and the pipe's next frame was told it was not the caller's."""
    ts = _server()
    pipeline = _pipeline()
    result = await ts.start_task(
        {'command': 'execute', 'arguments': {'pipeline': pipeline}},
        MagicMock(),
        client_id='user-a',
        user_id='user-a',
        team_id='team-1',
        org_id='org-1',
        owner_kind='user',
        rung='me',
        developer_id='acme',
        deployment=DeploymentRef(org_id='org-1', team_id='=user/user-a', project_id=pipeline['project_id']),
        caller_id='user-a',
        version=1,
    )
    control = ts._task_control[result['token']]
    conn = await _opened(ts, control)

    assert await ts.release_version_holds('org-1', pipeline['project_id'], 1) == 1

    told = await _frame(conn, control)
    assert (told.code, told.reason) == (TaskError.ENGINE_UNAVAILABLE, VERSION_DELETED_REASON)
    assert told.wire_fields() == {'mayHaveRun': True}


@pytest.mark.asyncio
async def test_a_pipe_of_a_run_whose_stop_keeps_it_registered_is_told_why_too(catalog, engines, answering):
    """A revoked consent stops a private engine, and the control stays until its run has ended."""
    ts = _server()
    control = await _start(ts, _pipeline(), user='user-a', args=['--isolated'])
    assert not control.task.shared
    conn = await _opened(ts, control)

    await ts.stop_task(control.key, reason=CONSENT_REVOKED_REASON)
    assert ts._task_control.get(control.key) is control

    told = await _frame(conn, control, gone=False)
    assert (told.code, told.reason) == (TaskError.ENGINE_UNAVAILABLE, CONSENT_REVOKED_REASON)


@pytest.mark.asyncio
async def test_nobody_but_the_opener_hears_of_a_cut_pipe(catalog, engines, answering):
    """Another caller naming the same run and pipe learns nothing: the refusal is the one of a pipe that is not theirs."""
    ts = _server()
    control = await _publish(ts, _pipeline(), user='user-a', rung='me')
    await _opened(ts, control)
    await ts.remove_task(control.key, reason='unpublished')

    other = _data_conn(ts, control)
    other._account_info = _caller('user-b')
    other.get_control = MagicMock(side_effect=TaskPermissionDenied(_NOT_YOURS))
    with pytest.raises(TaskPermissionDenied, match=_NOT_YOURS):
        await DataCommands.on_rrext_process(
            other, {'arguments': {'token': control.key, 'subcommand': 'write', 'pipeId': 1}}
        )


@pytest.mark.asyncio
@pytest.mark.parametrize('reason', ['user', 'ttl', 'ops'])
async def test_a_stop_that_is_no_withdrawal_keeps_todays_answer(catalog, engines, answering, reason):
    """A stop the user, a timer or an operator asked for is not a withdrawal: nothing is kept."""
    ts = _server()
    control = await _publish(ts, _pipeline(), user='user-a', rung='me')
    conn = await _opened(ts, control)
    await ts.remove_task(control.key, reason=reason)

    assert _not_yours(await _frame(conn, control))


@pytest.mark.asyncio
async def test_a_cut_pipe_is_named_by_its_request_tree_as_well_as_its_slot(catalog, engines, answering):
    """A slot is reused, and numbered per engine: only the pipe that was cut is told, by the tree its open answered."""
    ts = _server()
    control = await _publish(ts, _pipeline(), user='user-a', rung='me')
    conn = await _opened(ts, control)
    tree = control.open_pipes[1][0].trace_id
    await ts.remove_task(control.key, reason='unpublished')

    assert (await _frame(conn, control, trace_id=tree)).code == TaskError.ENGINE_UNAVAILABLE
    assert _not_yours(await _frame(conn, control, trace_id=f'{tree}9'))

    # A frame that names no tree, while the slot names two cut pipes, cannot say which: today's answer
    ts.note_cut(control, 'unpublished')  # nothing new: the first stays
    key = next(iter(ts._cut_pipes))
    ts._cut_pipes[(*key[:3], f'{tree}9')] = ts._cut_pipes[key]
    assert _not_yours(await _frame(conn, control))


@pytest.mark.asyncio
async def test_the_memory_of_cut_pipes_is_small_and_short(catalog, engines, answering, clock, monkeypatch):
    """The latest pipes only, and for ten minutes; then a frame gets today's answer."""
    ts = _server()
    control = await _publish(ts, _pipeline(), user='user-a', rung='me')
    conn = await _opened(ts, control)
    await ts.remove_task(control.key, reason='unpublished')

    clock.advance(10 * 60 - 1)
    assert (await _frame(conn, control)).code == TaskError.ENGINE_UNAVAILABLE
    clock.advance(1)
    assert _not_yours(await _frame(conn, control))

    # A bounded number: the oldest goes first
    monkeypatch.setattr(task_server, 'CONST_CUT_PIPES_KEPT', 1, raising=False)
    first = await _publish(ts, _pipeline(project_id='docOne'), user='user-a', rung='me')
    first_conn = await _opened(ts, first)
    second = await _publish(ts, _pipeline(project_id='docTwo'), user='user-a', rung='me')
    second_conn = await _opened(ts, second)
    await ts.remove_task(first.key, reason='unpublished')
    await ts.remove_task(second.key, reason='unpublished')
    assert (await _frame(second_conn, second)).code == TaskError.ENGINE_UNAVAILABLE
    assert _not_yours(await _frame(first_conn, first))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'ended',
    [TaskError(TaskError.STOPPED, SHARED_EXIT_CRASHED), TaskError(TaskError.COMPLETED, 'Task has already completed')],
)
async def test_the_next_frame_of_a_pipe_whose_engine_ended_says_it_may_have_run(catalog, engines, answering, ended):
    """Before: TASK_STOPPED (or TASK_COMPLETED) without the field: the editor's agent took it for a refusal, not billed."""
    ts = _server()
    control = await _publish(ts, _pipeline(), user='user-a', rung='me')
    conn = await _opened(ts, control)
    TaskEngine.wait_for_running.side_effect = ended

    told = await _frame(conn, control, gone=False)
    assert (told.code, told.wire_fields()) == (TaskError.STOPPED, {'mayHaveRun': True})

    # A request that opens a pipe of its own was taken by no engine: as before
    with pytest.raises(TaskError) as refused:
        await DataCommands.on_rrext_process(conn, {'arguments': {'token': control.address, 'subcommand': 'open'}})
    assert refused.value is ended
