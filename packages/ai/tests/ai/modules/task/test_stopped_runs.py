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
A run stopped on an engine that goes on for others: its open requests end with it, nobody else's do.

The world is the one of ``test_engine_stops``: the server and its doors are the real ones, the engine's process is not.
What that process does with the server's cancel is in ``tests/ai/modules/data/test_stopped_requests.py``.
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from ai.modules.task.commands.engine_access import send_data
from ai.modules.task.task_control import Drain
from ai.modules.task.types import EngineState, TaskError

from . import test_engine_stops as stops
from .test_engine_stops import DOORS, _hold_start, _pipe, _started, _until
from .test_resolve_target import ME, _call

catalog, engines, deployments, serving = stops.catalog, stops.engines, stops.deployments, stops.serving
ticking, rungs, world = stops.ticking, stops.rungs, stops.world

pytestmark = pytest.mark.asyncio

RUNNING = 'was stopped while this request was running; it may have run in part'
NOTHING = 'was stopped before this request ran; nothing of it ran'


class _Engine(SimpleNamespace):
    """An engine reduced to what the code under test asks of it; like the real one, a set can hold it."""

    __hash__ = object.__hash__


async def _shared(world, how='run id'):
    """The caller's run on an engine another control holds too; the releases the engine is sent are kept."""
    control, name = await _started(world, how)
    engine, process = world.engine, world.process[world.engine]
    engine.acquire('other', 3600, True)
    releases, request = [], process.dap_request

    async def dap_request(*, command, arguments, token):
        if arguments['subcommand'] == 'release':
            releases.append({name: value for name, value in arguments.items() if name != 'subcommand'})
            return {'success': True}
        return await request(command=command, arguments=arguments, token=token)

    process.dap_request = dap_request
    process.gate = asyncio.Event()
    return control, name, engine, process, releases


async def _never(*_, **__):
    """An engine that does not answer."""
    await asyncio.Event().wait()


def _told(error, sentence=RUNNING, ran=True):
    assert isinstance(error, TaskError), repr(error)
    assert (error.code, error.wire_fields()) == (TaskError.STOPPED, {'mayHaveRun': True} if ran else {})
    assert str(error).endswith(sentence)


async def _running(world, door, name, **more):
    """A request a node of the engine is busy with."""
    ran = len(world.ran)
    call = asyncio.ensure_future(_call(world.rungs, door, name, **more))
    await _until(lambda: len(world.ran) > ran, 'the request runs')
    return call


@pytest.mark.parametrize('reason', ['user', 'connection revoked'])
@pytest.mark.parametrize('how', ['name', 'run id'])
@pytest.mark.parametrize('door', DOORS)
async def test_a_stop_ends_the_runs_requests_at_once_and_the_engine_goes_on(world, door, how, reason):
    """Before: the caller waited on for as long as the node was busy, and was then given an answer."""
    control, name, engine, process, releases = await _shared(world, how)
    call = await _running(world, door, name)

    await world.ts.stop_task(control.key, reason)
    with pytest.raises(TaskError) as told:
        await asyncio.wait_for(call, 1)
    _told(told.value)

    # The engine was asked to cancel them before anything else, and serves its other holder
    await _until(lambda: len(releases) == 2, 'both releases')
    assert releases == [{'controlId': control.key, 'cancel': True}, {'controlId': control.key}]
    assert engine.state is EngineState.RUNNING and engine.holds == {'other'}

    # The answer that comes later has nobody waiting for it, and the request is not run again
    process.gate.set()
    await asyncio.sleep(0.02)
    assert len(world.ran) == 1 and world.made == [engine] and not control.waiting


@pytest.mark.parametrize('frame', ['write', 'tool', 'close', 'cancel'])
async def test_a_stop_ends_the_frame_an_open_pipe_waits_for(world, frame):
    control, name, _, process, _ = await _shared(world)
    process.gate.set()
    pipe = _pipe(await _call(world.rungs, 'open', name))
    process.gate.clear()
    call = await _running(world, frame, name, **pipe, **({'data': b'x'} if frame == 'write' else {}))
    await world.ts.stop_task(control.key)
    with pytest.raises(TaskError) as told:
        await asyncio.wait_for(call, 1)
    _told(told.value)

    # Nobody closes a pipe of a stopped run: the engine puts it back, and a later frame finds no run, as ever
    with pytest.raises(PermissionError):
        await _call(world.rungs, 'close', name, **pipe)


async def test_a_cut_request_counts_as_failed_and_is_no_longer_in_flight(world):
    control, name, _, _, _ = await _shared(world)
    stats = control.stats
    before = (stats.totalCount, stats.completedCount, stats.failedCount)
    call = await _running(world, 'submit', name)
    assert control.inflight == 1
    await world.ts.stop_task(control.key)
    await asyncio.wait({call}, timeout=1)
    _told(call.exception())
    assert (stats.totalCount, stats.completedCount, stats.failedCount) == (before[0] + 1, before[1], before[2] + 1)
    assert control.inflight == 0


@pytest.mark.parametrize('end', ['ttl', 'unpublished'])
async def test_a_run_that_ends_without_a_stop_finishes_its_requests(world, end):
    """An idle expiry and an unpublish let what is open finish: no request is cut, and no cancel is asked for."""
    control, name, _, process, releases = await _shared(world)
    call = await _running(world, 'process', name)
    if end == 'ttl':
        await world.ts.stop_task(control.key, 'ttl')
    else:
        await world.rungs.unpublish(ME)
    await _until(lambda: releases, 'the release')
    assert not call.done() and not any('cancel' in release for release in releases)
    process.gate.set()
    assert (await asyncio.wait_for(call, 1))['answer'] == 'ok'


async def test_a_stop_ends_the_old_requests_of_a_run_that_moved_and_leaves_the_rest_to_its_engines_end(world):
    """The run holds its own engine alone: that one's end ends them, as always. The one it left goes on for others."""
    control, name = await _started(world, 'run id')
    own = control.task
    left = _Engine(state=EngineState.RUNNING, holds={control.key, 'other'}, release_globals=AsyncMock())
    control.draining.append(Drain(engine=left, global_key='', index_map={}))
    left._send_data = own._send_data = _never
    conn = SimpleNamespace(_server=world.ts)
    old, new = (asyncio.ensure_future(send_data(conn, control, engine, {'arguments': {}})) for engine in (left, own))
    await asyncio.sleep(0)

    world.ts._cut_requests(control)
    await asyncio.wait({old}, timeout=1)
    _told(old.exception())
    assert not new.done() and control.cut_engines == {left}
    left.release_globals.assert_awaited_once_with(control.key, None, cancel=True)
    new.cancel()


@pytest.mark.parametrize(
    ('arguments', 'sentence', 'ran'), [({}, NOTHING, False), ({'pipeId': 3}, RUNNING, True)], ids=['new', 'open pipe']
)
async def test_nothing_is_sent_for_a_run_that_was_stopped(world, arguments, sentence, ran):
    """A request between its admission and its send; what the earlier frames of a pipe did stands."""
    control, _ = await _started(world)
    engine = _Engine(_send_data=AsyncMock())
    control.cut_on(engine)
    with pytest.raises(TaskError) as told:
        await send_data(SimpleNamespace(_server=world.ts), control, engine, {'arguments': arguments})
    _told(told.value, sentence, ran)
    engine._send_data.assert_not_awaited()


@pytest.mark.parametrize('door', DOORS)
async def test_a_request_waiting_for_a_shared_engine_to_start_is_told_at_once(world, door):
    """The engine starts for its other holder still, so nothing else would end this wait."""
    control, name = await _started(world, 'run id')
    await world.exit(world.engine)
    go = _hold_start(world)
    starter = asyncio.ensure_future(_call(world.rungs, door, name))
    await _until(lambda: len(world.made) == 2, 'its engine starts')
    engine = world.engine
    engine.acquire('other', 3600, True)
    waiting = asyncio.ensure_future(_call(world.rungs, door, name))
    await _until(lambda: control.waiting, 'the second request waits for the start')
    await world.ts.stop_task(control.key)
    with pytest.raises(TaskError) as told:
        await asyncio.wait_for(waiting, 1)
    _told(told.value, NOTHING, False)
    go.set()
    await asyncio.wait({starter}, timeout=1)
    assert isinstance(starter.exception(), (TaskError, PermissionError, RuntimeError)) and not world.ran


async def test_two_stops_at_once_answer_each_request_once(world):
    control, name, engine, _, releases = await _shared(world)
    calls = [await _running(world, door, name) for door in DOORS]
    await asyncio.gather(world.ts.stop_task(control.key), world.ts.stop_task(control.key))
    await asyncio.wait(calls, timeout=1)
    for call in calls:
        _told(call.exception())
    await _until(lambda: len(releases) > 1, 'the releases')
    assert sum('cancel' in release for release in releases) >= 1 and engine.state is EngineState.RUNNING


async def test_a_second_cut_while_the_first_takes_effect_changes_nothing(world):
    control, _ = await _started(world)
    engine = _Engine(_send_data=_never)
    call = asyncio.ensure_future(send_data(SimpleNamespace(_server=world.ts), control, engine, {'arguments': {}}))
    await asyncio.sleep(0)
    while not call.done():
        control.cut_on(engine)
        await asyncio.sleep(0)
    _told(call.exception())


async def test_an_error_of_the_engine_is_not_taken_for_the_stop(world):
    """Only the stop's own end of the wait reads as one: a TimeoutError the engine raises passes as it is."""
    control, _ = await _started(world)
    engine = _Engine(_send_data=AsyncMock(side_effect=TimeoutError('the node timed out')))
    with pytest.raises(TimeoutError, match='the node timed out'):
        await send_data(SimpleNamespace(_server=world.ts), control, engine, {'arguments': {}})
    assert not control.waiting
