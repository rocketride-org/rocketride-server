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

The server and its doors are the real ones, and so is the engine's send (``TaskEngine._send_data``); the engine's
process is not: it holds each request until the test lets it answer. What that process does with the server's cancel
is in ``tests/ai/modules/data/test_stopped_requests.py``. Nothing here waits on a clock: on an event, or on the event
loop's turns.
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from ai.modules.task.commands.engine_access import send_data, wait_running
from ai.modules.task.task_control import DeploymentRef, Drain
from ai.modules.task.task_engine import TaskEngine
from ai.modules.task.task_server import CONSENT_REVOKED_REASON
from ai.modules.task.types import EngineState, TaskError

from . import test_task_engine_sharing as sharing
from .commands.test_cmd_submit import _conn
from .test_global_key import _drain
from .test_task_engine_sharing import ADDRESS, _caller, _server

catalog, engines, deployments, serving = sharing.catalog, sharing.engines, sharing.deployments, sharing.serving

pytestmark = pytest.mark.asyncio

#: The caller's own audience, where the pipe is published
ME = '=user/user-a'

#: Every way a caller starts a request
DOORS = ['submit', 'open', 'process', 'tool']

#: The subcommand each door's request reaches the engine as
SENT_AS = {'submit': 'process', 'open': 'open', 'process': 'process', 'tool': 'tool'}

RUNNING = 'was stopped while this request was running; it may have run in part'
NOTHING = 'was stopped before this request ran; nothing of it ran'

#: The engine's own send, which the borrowed fixtures replace
_SEND = TaskEngine._send_data


class _Engine(SimpleNamespace):
    """An engine reduced to what the code under test asks of it; like the real one, a set can hold it."""

    __hash__ = object.__hash__


class _Process:
    """The engine's process, seen from its data connection: it holds each request until ``gate`` is set."""

    def __init__(self, world) -> None:
        self.world = world
        self.gate = asyncio.Event()
        self.gate.set()

    def did_fail(self, response):
        return response.get('success') is False

    def build_event(self, name, body=None):
        return body

    async def _send(self, body):
        self.world.ran.append(body['subcommand'])
        self.world.running.set()

    async def dap_request(self, *, command, arguments, token):
        subcommand = arguments['subcommand']
        if subcommand == 'release':
            self.world.releases.append({name: value for name, value in arguments.items() if name != 'subcommand'})
            return {'success': True, 'body': {}}
        self.world.ran.append(subcommand)
        self.world.running.set()
        try:
            await self.gate.wait()
        except asyncio.CancelledError:
            # The server stopped waiting: the answer the engine gives later has nobody waiting for it
            self.world.dropped.append(subcommand)
            raise
        if subcommand == 'open':
            return {'success': True, 'body': {'pipeId': len(self.world.ran), 'traceId': len(self.world.ran)}}
        return {'success': True, 'body': {'answer': 'ok'}}


class _World:
    """One pipe published to its caller, the engines started for it, and what their process was sent."""

    def __init__(self, deployments) -> None:
        self.deployments, self.ts = deployments, _server()
        self.process = _Process(self)
        self.made, self.ran, self.dropped, self.releases = [], [], [], []
        #: Set each time the process takes a request
        self.running = asyncio.Event()

    @property
    def engine(self):
        return self.made[-1]

    async def unpublish(self):
        """The publication goes, then its runs (``deploy_events.release_deployment_holds``)."""
        self.deployments.deployments.pop(('org-1', ME, 'acme.docBrain'), None)
        await self.ts.release_deployment_holds(DeploymentRef('org-1', ME, 'acme.docBrain'))


@pytest.fixture
def world(catalog, engines, deployments, monkeypatch):
    """The world, with the caller's pipe published on their own audience; engines connect to the one process."""
    made = _World(deployments)
    started = TaskEngine.start_task

    async def start(self):
        await started(self)
        made.made.append(self)
        self._data_client = made.process

    monkeypatch.setattr(TaskEngine, 'start_task', start)
    monkeypatch.setattr(TaskEngine, '_send_data', _SEND)
    deployments.deploy(ME, billing='team-1')
    return made


async def _call(world, door='submit', name=ADDRESS, **arguments):
    """One request by ``name`` through ``door``: a submit, or a data frame that starts a binding or names one."""
    conn = _conn(world.ts, _caller())
    if door == 'submit':
        arguments = {'name': name, 'data': b'ping', **arguments}
        return (await conn.on_rrext_submit(conn.build_request('rrext_submit', arguments=arguments)))['body']
    frame = {'token': name, 'subcommand': door, 'object': {'name': 'x'}, 'mimeType': 'text/plain', **arguments}
    if door == 'process':
        frame['data'] = b'ping'
    return (await conn.on_rrext_process(conn.build_request('rrext_process', arguments=frame)))['body']


async def _until(condition, what, turns=1000):
    """Let the event loop run until ``condition`` holds: a count of its turns, never a time."""
    for _ in range(turns):
        if condition():
            return
        await asyncio.sleep(0)
    raise AssertionError(f'never happened: {what}')


async def _started(world, how='name'):
    """The caller's run, its engine up, and what a call names it by: the pipe, or the run's id."""
    await _call(world)
    control = next(c for c in world.ts._task_control.values() if c.rung == 'me')
    world.ran.clear()
    return control, ADDRESS if how == 'name' else control.key


async def _shared(world, how='run id'):
    """The caller's run on an engine another control holds too; the process holds what it is sent from now on."""
    control, name = await _started(world, how)
    engine = world.engine
    engine.acquire('other', 3600, True)
    world.process.gate.clear()
    return control, name, engine


def _pipe(opened):
    """What the later frames of a pipe name it by: its slot, and the request its open began."""
    return {'pipeId': opened['pipeId'], 'traceId': opened['traceId']}


def _told(error, sentence=RUNNING, ran=True):
    assert isinstance(error, TaskError), repr(error)
    assert (error.code, error.wire_fields()) == (TaskError.STOPPED, {'mayHaveRun': True} if ran else {})
    assert str(error).endswith(sentence)


async def _running(world, door, name, **more):
    """A request the engine's process is busy with."""
    world.running.clear()
    call = asyncio.ensure_future(_call(world, door, name, **more))
    await world.running.wait()
    return call


async def _answered(call):
    """The error ``call`` was answered with, once the stop's end of its wait has run; a call still waiting fails."""
    await _until(call.done, 'the call is answered')
    return call.exception()


@pytest.mark.parametrize('reason', ['user', CONSENT_REVOKED_REASON])
@pytest.mark.parametrize('how', ['name', 'run id'])
@pytest.mark.parametrize('door', DOORS)
async def test_a_stop_ends_the_runs_requests_at_once_and_the_engine_goes_on(world, door, how, reason):
    """Before: the caller waited on for as long as the node was busy, and was then given an answer."""
    control, name, engine = await _shared(world, how)
    call = await _running(world, door, name)

    await world.ts.stop_task(control.key, reason)
    _told(await _answered(call))

    # The engine was asked to cancel them before anything else, and serves its other holder
    await _drain(world.ts)
    assert world.releases == [{'controlId': control.key, 'cancel': True}, {'controlId': control.key}]
    assert engine.state is EngineState.RUNNING and engine.holds == {'other'}

    # The answer that comes later has nobody waiting for it, and the request is not run again
    assert world.dropped == [SENT_AS[door]]
    world.process.gate.set()
    await _drain(world.ts)
    assert world.ran == [SENT_AS[door]] and world.made == [engine] and not control.waiting


@pytest.mark.parametrize('frame', ['write', 'tool', 'close', 'cancel'])
async def test_a_stop_ends_the_frame_an_open_pipe_waits_for(world, frame):
    control, name, _ = await _shared(world)
    world.process.gate.set()
    pipe = _pipe(await _call(world, 'open', name))
    world.process.gate.clear()
    call = await _running(world, frame, name, **pipe, **({'data': b'x'} if frame == 'write' else {}))
    await world.ts.stop_task(control.key)
    _told(await _answered(call))

    # Nobody closes a pipe of a stopped run: the engine puts it back, and a later frame finds no run, as ever
    with pytest.raises(PermissionError):
        await _call(world, 'close', name, **pipe)


async def test_a_cut_request_counts_as_failed_and_is_no_longer_in_flight(world):
    control, name, _ = await _shared(world)
    stats = control.stats
    before = (stats.totalCount, stats.completedCount, stats.failedCount)
    call = await _running(world, 'submit', name)
    assert control.inflight == 1
    await world.ts.stop_task(control.key)
    _told(await _answered(call))
    assert (stats.totalCount, stats.completedCount, stats.failedCount) == (before[0] + 1, before[1], before[2] + 1)
    assert control.inflight == 0


@pytest.mark.parametrize('end', ['ttl', 'unpublished'])
async def test_a_run_that_ends_without_a_stop_finishes_its_requests(world, end):
    """An idle expiry and an unpublish let what is open finish: no request is cut, and no cancel is asked for."""
    control, name, _ = await _shared(world)
    call = await _running(world, 'process', name)
    if end == 'ttl':
        await world.ts.stop_task(control.key, 'ttl')
    else:
        await world.unpublish()
    await _drain(world.ts)
    assert world.releases and not call.done() and not any('cancel' in release for release in world.releases)
    world.process.gate.set()
    assert (await call)['answer'] == 'ok'


async def test_a_stop_ends_the_old_requests_of_a_run_that_moved_and_leaves_the_rest_to_its_engines_end(world):
    """The run holds its own engine alone: that one's end ends them, as always. The one it left goes on for others."""
    control, _ = await _started(world, 'run id')
    own = control.task
    left = _Engine(state=EngineState.RUNNING, holds={control.key, 'other'}, release_globals=AsyncMock())
    control.draining.append(Drain(engine=left, global_key='', index_map={}))
    left._send_data = _never
    world.process.gate.clear()
    frame = {'command': 'rrext_process', 'arguments': {'subcommand': 'process'}}
    old, new = (asyncio.ensure_future(send_data(control, engine, dict(frame))) for engine in (left, own))
    await asyncio.sleep(0)

    world.ts._cut_requests(control)
    _told(await _answered(old))
    assert not new.done() and control.cut_engines == {left}
    left.release_globals.assert_awaited_once_with(control.key, None, cancel=True)
    world.process.gate.set()
    assert (await new)['body'] == {'answer': 'ok'}


async def _never(*_, **__):
    """An engine that does not answer."""
    await asyncio.Event().wait()


@pytest.mark.parametrize(
    ('arguments', 'sentence', 'ran'), [({}, NOTHING, False), ({'pipeId': 3}, RUNNING, True)], ids=['new', 'open pipe']
)
async def test_nothing_is_sent_for_a_run_that_was_stopped(world, arguments, sentence, ran):
    """A request between its admission and its send; what the earlier frames of a pipe did stands."""
    control, _ = await _started(world)
    engine = _Engine(_send_data=AsyncMock())
    control.cut_on(engine)
    with pytest.raises(TaskError) as told:
        await send_data(control, engine, {'arguments': arguments})
    _told(told.value, sentence, ran)
    engine._send_data.assert_not_awaited()


@pytest.mark.parametrize('door', DOORS)
async def test_a_request_waiting_for_a_shared_engine_to_start_is_told_at_once(world, door, monkeypatch):
    """The engine starts for its other holder still, so nothing else would end this wait; nothing is sent."""
    control, name, engine = await _shared(world)
    go, waits = asyncio.Event(), asyncio.Event()

    async def starting(self):
        waits.set()
        await go.wait()

    monkeypatch.setattr(TaskEngine, 'wait_for_running', starting)
    waiting = asyncio.ensure_future(_call(world, door, name))
    await waits.wait()
    await world.ts.stop_task(control.key)
    _told(await _answered(waiting), NOTHING, False)
    go.set()
    await _drain(world.ts)
    assert not world.ran and engine.state is EngineState.RUNNING


async def test_waiting_for_the_start_of_an_engine_with_an_open_pipe_may_have_run():
    """The pipe's earlier frames ran: a stop during the wait for the start says so."""
    control = SimpleNamespace(cut_engines=set(), waiting=set(), address='acme.docBrain.webhook_1')
    engine = _Engine(wait_for_running=_never, state=EngineState.STARTING, engine_key='k')
    for opened, sentence, ran in ((False, NOTHING, False), (True, RUNNING, True)):
        waiting = asyncio.ensure_future(wait_running(engine, control, opened=opened))
        await _until(lambda: control.waiting, 'the wait begins')
        now = asyncio.get_running_loop().time()
        for _, wait in control.waiting:
            wait.reschedule(now)
        _told(await _answered(waiting), sentence, ran)
        assert not control.waiting


async def test_two_stops_at_once_answer_each_request_once(world):
    control, name, engine = await _shared(world)
    calls = [await _running(world, door, name) for door in DOORS]
    await asyncio.gather(world.ts.stop_task(control.key), world.ts.stop_task(control.key))
    for call in calls:
        _told(await _answered(call))
    await _drain(world.ts)
    assert sum('cancel' in release for release in world.releases) >= 1 and engine.state is EngineState.RUNNING


async def test_a_second_cut_while_the_first_takes_effect_changes_nothing(world):
    control, _ = await _started(world)
    engine = _Engine(_send_data=_never)
    call = asyncio.ensure_future(send_data(control, engine, {'arguments': {}}))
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
        await send_data(control, engine, {'arguments': {}})
    assert not control.waiting


async def test_a_run_that_is_not_stopped_is_answered_as_before(world):
    """No stop: the wait ends with the engine's answer, and nothing is left behind on the run."""
    control, name, engine = await _shared(world)
    call = await _running(world, 'submit', name)
    world.process.gate.set()
    assert (await call)['answer'] == 'ok'
    await _drain(world.ts)
    assert world.ran == ['process'] and world.releases == [] and world.dropped == []
