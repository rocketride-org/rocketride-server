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
An engine that ends under its callers: what a cut request is told, and where the next one goes.

The server, its doors and the engine's own teardown are the real ones. Only the process is not: ``_Process`` stands for
it behind the engine's data connection, and the test says when it loses the connection, when it is gone, and what it
answers. ``world.ran`` lists every request a node ran, so a request that ran twice shows.

Each test runs on an event loop with a made-up clock (``Loop``), which is the server's clock too: no test waits for
real time. A test lets the calls go as far as they can (``_quiet``), then looks; a wait of the server's own runs out at
once, when nothing else can happen.
"""

import asyncio
import contextlib
import functools
import inspect
import os
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import uvicorn

from ai.constants import CONST_STOP_WAIT_TIMEOUT
from ai.modules.task import caller_stamp, task_control, task_engine, task_server
from ai.modules.task.commands.cmd_data import DataCommands
from ai.modules.task.task_conn import TaskConn
from ai.modules.task.task_engine import SHARED_EXIT_CRASHED, TaskEngine
from ai.modules.task.types import EngineEnding, EngineState, SessionChanged, TaskError, TaskPermissionDenied
from ai.web import server as web_server
from rocketride.types.task import TASK_STATE

from . import test_resolve_target as by_name
from . import test_task_engine_sharing as sharing
from .test_resolve_target import ME, TEAM, _call
from .test_task_engine_sharing import ADDRESS, _caller, _pipeline

catalog, engines, deployments, serving = sharing.catalog, sharing.engines, sharing.deployments, sharing.serving
ticking, rungs = by_name.ticking, by_name.rungs

#: The engine's own methods, which the borrowed fixtures replace
_SEND, _RUNNING, _ENDED = TaskEngine._send_data, TaskEngine.wait_for_running, TaskEngine.wait_terminated

#: Every way a caller starts a request
DOORS = ['submit', 'open', 'process', 'tool']

#: What a process that crashed leaves as its exit code: the signal that ended it, or on Windows, which has none, an
#: exception code
CRASH = 0xC0000005 if os.name == 'nt' else -9

#: How an engine ends by itself (``_World.exit``)
ENDS = ['crash', 'unseen', 'idle']


class Loop(asyncio.SelectorEventLoop):
    """
    An event loop on a made-up clock: when nothing else can happen, the clock is moved to the next timer.

    Nothing else can happen when no callback is ready and no timer is due. ``quiet()`` is that moment, before the clock
    moves: every task has gone as far as it can without time.
    """

    def __init__(self, now: float = 1000.0) -> None:
        super().__init__()
        self._now = now
        self._quiet = []

    def time(self) -> float:
        """No two reads are of the same instant, as the server's own clock is taken to be."""
        self._now += 1e-6
        return self._now

    def _run_once(self) -> None:
        waiting = [timer.when() for timer in self._scheduled if not timer.cancelled()]
        if not self._ready and not (waiting and min(waiting) <= self._now):
            if self._quiet:
                for quiet in self._quiet:
                    if not quiet.done():
                        quiet.set_result(None)
                self._quiet.clear()
            elif waiting:
                self._now = min(waiting)
        super()._run_once()

    async def quiet(self) -> None:
        """Wait until nothing can happen without the clock."""
        quiet = self.create_future()
        self._quiet.append(quiet)
        await quiet

    def run_in_executor(self, executor, func, *args):
        """Run ``func`` here and now: the clock would not wait for a thread."""
        done = self.create_future()
        try:
            done.set_result(func(*args))
        except Exception as error:
            done.set_exception(error)
        return done


def on_the_made_up_clock(test):
    """Run an async test on a ``Loop``: its waits take no time, and none of them depends on how busy the machine is."""

    @functools.wraps(test)
    def run(*args, **kwargs):
        with asyncio.Runner(loop_factory=Loop) as runner:
            runner.run(test(*args, **kwargs))

    return run


def _now() -> float:
    return asyncio.get_running_loop().time()


async def _quiet() -> None:
    """Let every call go as far as it can without the clock: each is then done, or waits for something."""
    await asyncio.get_running_loop().quiet()


class _Clock(by_name._Ticking):
    """The clock of the loop that runs, for the server's own reads."""

    def monotonic(self) -> float:
        return _now()


class _Process:
    """An engine's process, seen from its data connection."""

    def __init__(self, engine, world) -> None:
        self.engine, self.world = engine, world
        self.connected, self.channel_id = True, 'c1'
        #: Set by a test: the process holds each request it runs until then
        self.gate = None
        #: The process was told to end: it takes no new request
        self.ending = False
        self.lost = asyncio.get_running_loop().create_future()
        self.lost.add_done_callback(lambda f: f.exception())
        self.cut = asyncio.Event()

    def is_connected(self):
        return self.connected

    def cut_running(self):
        """The process answers each request it runs as cut, as the data door does while the process ends."""
        self.cut.set()

    def did_fail(self, response):
        return response.get('success') is False

    def build_event(self, name, body=None):
        return body

    async def _send(self, body):
        self.world.ran.append((self.engine, body['subcommand']))

    def cancel_handlers(self):
        pass

    async def disconnect(self):
        self.connected = False

    async def dap_request(self, *, command, arguments, token):
        """Run one request, unless the connection is lost first."""
        subcommand = arguments['subcommand']
        words = [] if subcommand == 'release' else self.world.told  # the server's own frame, no request
        self.world.sent.extend([subcommand] * (subcommand != 'release'))
        await self.world.wait_point(self.engine)
        if not self.connected:
            raise ConnectionError('Not connected')
        if self.ending and arguments.get('pipeId') is None:
            words.append('refused')
            return {
                'success': False,
                'code': 'ENGINE_ENDING',
                'message': 'The engine is ending and takes no new request',
            }
        self.world.ran.append((self.engine, subcommand))
        answer = self.world.answers.get(subcommand) or {'body': {'answer': 'ok'}}
        if subcommand == 'open' and answer.get('success') is not False:
            # Each engine numbers its own pipes
            mine = [ran for ran, _ in self.world.ran].count(self.engine)
            answer = {'body': {'pipeId': mine, 'traceId': f'1.{self.world.made.index(self.engine)}.{mine}'}}
        if self.gate is not None:
            held = asyncio.ensure_future(self.gate.wait())
            await asyncio.wait({held, self.lost}, return_when=asyncio.FIRST_COMPLETED)
            if not held.done():
                held.cancel()
                await self.lost
        await self.world.wait_point(self.engine)
        if not self.connected:
            raise ConnectionError('Connection lost')
        words.append('cut' if self.cut.is_set() else 'failed' if answer.get('success') is False else 'done')
        if self.cut.is_set():
            return {'success': False, 'code': 'ENGINE_CUT', 'message': 'The engine stopped'}
        return {'success': True, **answer}


class _World:
    """One pipe, its publisher and its engines, whose processes the test ends."""

    def __init__(self, rungs) -> None:
        self.rungs, self.ts = rungs, rungs.ts
        self.made, self.ran, self.answers = [], [], {}
        #: Each request that went out, and each that came back, with the process's word for how it went
        self.sent, self.told = [], []
        self.process = {}
        self.ends = []

    async def wait_point(self, engine):
        """A wait of a request; the replay test acts here."""

    def up(self, engine):
        """The engine's process is up and connected."""
        process = self.process[engine] = _Process(engine, self)
        engine._data_client = process
        engine._data_token = 'token'
        engine._launch = SimpleNamespace(
            returncode=None, lost='', cleanup=AsyncMock(), oom_killed=AsyncMock(return_value=False), address='-'
        )
        engine._data_connected.set()
        return process

    def lose(self, engine):
        """The data connection breaks."""
        process = self.process[engine]
        process.connected = False
        engine._on_data_client_gone(process)
        if not process.lost.done():
            process.lost.set_exception(ConnectionError('Connection lost'))

    def exit(self, engine, code=CRASH, *, until=None, how='crash'):
        """The engine's real teardown runs, and ends once ``until`` is set.

        ``how``: 'crash' is a process that is gone with ``code``; 'unseen' one whose exit the server learns only at the
        end; 'idle' a stop for inactivity, whose process leaves at the end.
        """
        if how == 'idle':
            engine._stop_reason = engine.dormant_reason = 'ttl'
        self.lose(engine)
        engine._launch.returncode = code if how == 'crash' else None

        async def exit_code():
            if until is not None:
                await until.wait()
            engine._launch.returncode = code
            return code

        engine._process_exit_code = exit_code
        ending = asyncio.ensure_future(engine._terminated())
        self.ends.append(ending)
        return ending

    @property
    def engine(self):
        return self.made[-1]

    def called_by(self, control, how):
        """What a call names: the pipe, its place, its version, or the run by id."""
        return {'name': ADDRESS, 'place': f'@me/{ADDRESS}', 'version': f'{ADDRESS}:1'}.get(how, control.key)


def _pipe(opened):
    """What the later frames of a pipe name it by: its slot, and the request its open began."""
    return {'pipeId': opened['pipeId'], 'traceId': opened['traceId']}


async def _until(condition, what):
    """Let every call go as far as it can without the clock: ``condition`` holds then."""
    await _quiet()
    assert condition(), f'never happened: {what}'


@pytest.fixture
def world(rungs, monkeypatch):
    """The world, with one published pipe whose engine runs."""
    for module in (task_control, task_engine, task_server):
        monkeypatch.setattr(module, 'time', _Clock())
    made = _World(rungs)

    async def start(self):
        made.made.append(self)
        self.state = EngineState.STARTING
        self._ran, self._stop_reason, self._ended_stop, self.dormant_reason = False, None, None, None
        await made.wait_point(self)
        if self._stop_reason is not None:
            self._status.state = TASK_STATE.CANCELLED.value
            raise RuntimeError('the task was stopped before it started')
        made.up(self)
        self._confirm_running()

    async def stop(self, reason='user', **_):
        """A stop somebody asked for: the process goes at once."""
        if self._stop_reason is None:
            self._stop_reason = reason
        if reason == 'ttl':
            self.dormant_reason = 'ttl'
        if self.state in (EngineState.STARTING, EngineState.RUNNING) and self in made.process:
            await made.exit(self, 0)
        elif self.state is EngineState.STOPPING:
            # The real one gives up after so long, and the engine stays stopping
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(CONST_STOP_WAIT_TIMEOUT):
                    while not self.is_task_complete():
                        await task_engine.END_WAITS.change()
        elif not self.is_task_complete():
            self.state = EngineState.STOPPED

    async def dial(self):
        raise ConnectionError('Connection refused')

    monkeypatch.setattr(TaskEngine, 'start_task', start)
    monkeypatch.setattr(TaskEngine, 'stop_task', stop)
    monkeypatch.setattr(TaskEngine, '_dial', dial)
    monkeypatch.setattr(TaskEngine, '_send_data', _SEND)
    monkeypatch.setattr(TaskEngine, 'wait_for_running', _RUNNING)
    monkeypatch.setattr(TaskEngine, 'wait_terminated', _ENDED)
    monkeypatch.setattr(TaskEngine, '_send_status_update', AsyncMock())
    monkeypatch.setattr(TaskEngine, '_forward_task_event', AsyncMock())
    rungs.publish(ME)
    return made


def _cut(error, sentence=None):
    """``error`` is what a request an engine may have had is told."""
    assert isinstance(error, TaskError), repr(error)
    assert (error.code, error.wire_fields()) == (TaskError.STOPPED, {'mayHaveRun': True}), repr(error)
    assert sentence is None or str(error) == sentence
    return True


async def _started(world, how='name'):
    """The caller's run, its engine up, and the name a call uses for it."""
    await _call(world.rungs)
    control = world.rungs.control('me')
    world.ran.clear()
    return control, world.called_by(control, how)


# =============================================================================
# A REQUEST THE ENGINE MAY HAVE HAD
# =============================================================================


@pytest.mark.parametrize('how', ['name', 'place', 'version', 'run id'])
@pytest.mark.parametrize('door', DOORS)
async def test_a_request_an_engines_end_cuts_is_told_so_and_never_runs_twice(world, door, how):
    """E1, E3. Before: an error without a code; a second send would have run the nodes twice."""
    control, name = await _started(world, how)
    old = world.engine
    world.process[old].gate = asyncio.Event()
    call = asyncio.ensure_future(_call(world.rungs, door, name))
    await _until(lambda: world.ran, 'the request runs')
    world.exit(old)
    with pytest.raises(TaskError) as cut:
        await asyncio.wait_for(call, 5)
    assert _cut(cut.value, SHARED_EXIT_CRASHED)
    assert len(world.ran) == 1 and world.made == [old]

    # The next call works, on the same run and one fresh engine
    await _call(world.rungs, door, name)
    assert [engine for engine, _ in world.ran] == world.made and len(world.made) == 2
    assert world.rungs.control('me') is control


async def test_a_cut_request_waits_to_learn_how_the_engine_ended(world):
    """E2. The connection breaks first; a crash is known only once the process is gone."""
    await _started(world)
    old, gone = world.engine, asyncio.Event()
    world.process[old].gate = asyncio.Event()
    call = asyncio.ensure_future(_call(world.rungs))
    await _until(lambda: world.ran, 'the request runs')
    world.lose(old)
    await _quiet()
    assert not call.done()
    old._crash = 'SIGSEGV (code 11)'
    world.exit(old, -11, until=gone)
    await _quiet()
    assert not call.done()
    gone.set()
    with pytest.raises(TaskError) as cut:
        await asyncio.wait_for(call, 5)
    assert _cut(cut.value, SHARED_EXIT_CRASHED)


@pytest.mark.parametrize(
    ('said', 'told'),
    [
        ('', 'The engine stopped'),
        ('Out of disk at (/srv/rocketride/nodes/x.py:12)', 'Out of disk'),
        ('The model is missing', 'The model is missing'),
    ],
)
async def test_the_owner_of_a_private_run_reads_its_own_exit_text_without_a_path(world, said, told):
    """E1, E2. A private run is its owner's: its last words are told, the server's file paths are not."""
    control = await sharing._start(world.ts, _pipeline())
    old = world.engine
    old.shared = False
    world.process[old].gate = asyncio.Event()
    call = asyncio.ensure_future(_call(world.rungs, 'process', control.key))
    await _until(lambda: world.ran, 'the request runs')
    old._status.exitMessage = said
    old._exit_event_seen, old._status.exitCode = True, 1
    world.exit(old, 1)
    with pytest.raises(TaskError) as cut:
        await asyncio.wait_for(call, 5)
    assert _cut(cut.value, told)


@pytest.mark.parametrize('frame', ['write', 'close', 'tool'])
@pytest.mark.parametrize('when', ['ending', 'ended', 'restarted'])
async def test_the_next_frame_of_a_pipe_whose_engine_ended_is_told_so(world, frame, when):
    """E1, A3. Before: "Task is not running", or a text of the engine's own. The pipe is never moved to another engine."""
    control, _ = await _started(world)
    old, gone = world.engine, asyncio.Event()
    pipe = _pipe(await _call(world.rungs, 'open'))
    ending = world.exit(old, until=gone)
    if when != 'ending':
        gone.set()
        await ending
    if when == 'restarted':
        await _call(world.rungs)
    ran = len(world.ran)
    call = asyncio.ensure_future(_call(world.rungs, frame, control.key, **pipe, data=b'x'))
    await _quiet()
    gone.set()
    with pytest.raises(TaskError) as cut:
        await asyncio.wait_for(call, 5)
    assert _cut(cut.value) and len(world.ran) == ran


async def test_an_answer_that_names_the_end_in_words_alone_is_passed_on_as_it_is(world):
    """E3. Whether a request may go to another engine is read from a field, never from a text."""
    await _started(world)
    world.answers['process'] = {'success': False, 'message': 'Task is terminating: ENGINE_ENDING'}
    with pytest.raises(RuntimeError, match='ENGINE_ENDING') as failed:
        await _call(world.rungs)
    assert not isinstance(failed.value, TaskError)
    assert len(world.ran) == 1 and len(world.made) == 1


# =============================================================================
# A REQUEST NO ENGINE HAD
# =============================================================================


@pytest.mark.parametrize('how', ['name', 'place', 'version', 'run id'])
@pytest.mark.parametrize('door', DOORS)
async def test_a_call_that_meets_an_ending_engine_is_answered_by_a_fresh_one(world, door, how):
    """E4. Before: "Task is terminating", "Pipeline is already running", or a wait for a connection that never came."""
    control, name = await _started(world, how)
    old, gone = world.engine, asyncio.Event()
    world.exit(old, until=gone)
    calls = [asyncio.ensure_future(_call(world.rungs, door, name)) for _ in range(3)]
    await _quiet()
    assert not any(call.done() for call in calls) and world.made == [old]
    gone.set()
    # The end itself wakes the calls: they are answered before the clock moves
    await _quiet()
    assert all(call.done() for call in calls), 'a call still waits'
    await asyncio.gather(*calls)
    assert len(world.made) == 2 and [engine for engine, _ in world.ran] == [world.engine] * 3
    assert world.rungs.control('me') is control and control.task is world.engine


@pytest.mark.parametrize('how', ['name', 'place', 'run id'])
@pytest.mark.parametrize('door', ['open', 'process', 'tool'])
async def test_an_end_that_begins_during_a_calls_checks_is_waited_for_once(world, monkeypatch, door, how):
    """E4. The engine ran when the call looked and is ending after its credit check: that is one end, not two."""
    control, name = await _started(world, how)
    old, gone = world.engine, asyncio.Event()

    async def checked(self, control):
        if world.engine is old and not world.ends:
            world.exit(old, until=gone)
            await asyncio.sleep(0)

    monkeypatch.setattr(DataCommands, '_require_credit', checked)
    call = asyncio.ensure_future(_call(world.rungs, door, name))
    await _quiet()
    assert world.ends and not call.done() and world.made == [old]
    gone.set()
    await asyncio.wait_for(call, 5)
    assert len(world.made) == 2 and [engine for engine, _ in world.ran] == [world.engine]
    assert world.rungs.control('me') is control


@pytest.mark.parametrize('door', DOORS)
async def test_the_second_look_is_the_whole_request_again(world, monkeypatch, door):
    """E4, S1. Its parameters are checked again on the run that answers, not lost with the first look."""
    _, name = await _started(world)
    checked = []
    monkeypatch.setattr(caller_stamp, 'admit_params', lambda control, params: checked.append(params) or {})
    world.process[world.engine].ending = True
    call = asyncio.ensure_future(_call(world.rungs, door, name, params={'tone': 'dry'}))
    await _quiet()
    world.exit(world.engine)
    await asyncio.wait_for(call, 5)
    assert checked == [{'tone': 'dry'}] * 2


@pytest.mark.parametrize('door', DOORS)
async def test_a_connection_that_signs_in_as_another_during_the_wait_gets_no_second_look(world, monkeypatch, door):
    """S1. The call is of the session it began in."""
    from .commands import test_cmd_submit

    _, name = await _started(world)
    conns, real = [], test_cmd_submit._conn
    monkeypatch.setattr(test_cmd_submit, '_conn', lambda *args: conns.append(real(*args)) or conns[-1])
    old, gone = world.engine, asyncio.Event()
    world.exit(old, until=gone)
    call = asyncio.ensure_future(_call(world.rungs, door, name))
    await _quiet()
    conns[0]._session_epoch += 1
    gone.set()
    with pytest.raises(SessionChanged):
        await asyncio.wait_for(call, 5)
    assert world.made == [old] and not world.ran


@pytest.mark.parametrize('looks', [1, 2])
@pytest.mark.parametrize('door', DOORS)
async def test_a_connection_that_signs_in_as_another_is_never_told_how_the_wait_ended(world, monkeypatch, door, looks):
    """S1. The first wait runs out, or the second engine ends too, for a caller who is gone."""
    from .commands import test_cmd_submit

    _, name = await _started(world)
    conns, real = [], test_cmd_submit._conn
    monkeypatch.setattr(test_cmd_submit, '_conn', lambda *args: conns.append(real(*args)) or conns[-1])
    gone, up = asyncio.Event(), world.up

    def refusing(engine):
        up(engine).ending = True

    monkeypatch.setattr(world, 'up', refusing)
    if looks == 1:
        monkeypatch.setattr(task_engine, 'CONST_ENGINE_END_WAIT', 0.3)
        world.exit(world.engine, until=gone)
        call = asyncio.ensure_future(_call(world.rungs, door, name))
        await _quiet()
    else:
        await world.exit(world.engine)
        call = asyncio.ensure_future(_call(world.rungs, door, name))
        await _quiet()
        await world.exit(world.engine)
        await _until(lambda: len(world.made) == 3, 'the second look')
        world.exit(world.engine, until=gone)
    assert not call.done()
    conns[0]._session_epoch += 1
    if looks == 2:
        gone.set()
    with pytest.raises(SessionChanged):
        await asyncio.wait_for(call, 5)
    assert not world.ran


@pytest.mark.parametrize('door', DOORS)
async def test_a_request_the_engines_door_refused_goes_to_a_fresh_engine_and_counts_once(world, door):
    """E3, E4. The process was told to end and the server has not seen it yet: the door says so, in a code."""
    control, name = await _started(world, 'run id')
    old, gone = world.engine, asyncio.Event()
    world.process[old].ending = True
    total = control.stats.totalCount
    call = asyncio.ensure_future(_call(world.rungs, door, name))
    await _quiet()
    world.exit(old, until=gone)
    gone.set()
    await asyncio.wait_for(call, 5)
    assert [engine for engine, _ in world.ran] == [world.engine] and len(world.made) == 2
    assert control.stats.totalCount - total == (0 if door == 'tool' else 1)
    assert control.stats.failedCount == 0


async def test_a_one_frame_request_by_name_whose_engine_ends_in_the_wait_counts_once(world):
    """E4. A one-frame request whose engine never ran counts as failed, unless that engine ended before it took it.

    The request looks again then, and counts once, on the engine that takes it.
    """
    control, name = await _started(world)
    old, gone = world.engine, asyncio.Event()
    total, failed = control.stats.totalCount, control.stats.failedCount
    world.exit(old, until=gone)
    call = asyncio.ensure_future(_call(world.rungs, 'process', name))
    await _quiet()
    gone.set()
    await asyncio.wait_for(call, 5)
    assert [engine for engine, _ in world.ran] == [world.engine] and len(world.made) == 2
    assert control.stats.failedCount == failed
    assert control.stats.totalCount - total == 1


async def test_a_call_that_waits_for_a_connection_does_not_wait_past_the_end(world, monkeypatch):
    """E4. The end wakes it: it does not sit out the wait for a connection that will not come."""
    monkeypatch.setattr(task_engine, 'CONST_CHANNEL_DATA_WAIT', 30.0)
    await _started(world)
    old = world.engine
    old._channel_signalled = True
    world.lose(old)
    call = asyncio.ensure_future(_call(world.rungs))
    await _quiet()
    world.exit(old)
    await asyncio.wait_for(call, 5)
    assert [engine for engine, _ in world.ran] == [world.engine] and len(world.made) == 2


async def test_use_of_a_pipeline_whose_engine_is_ending_waits_and_keeps_the_run_id(world):
    """E4. Play on a run whose engine crashed a moment ago: the same run, one fresh engine."""
    control = await sharing._start(world.ts, _pipeline())
    old, gone = world.engine, asyncio.Event()
    world.exit(old, until=gone)
    again = asyncio.ensure_future(sharing._start(world.ts, _pipeline(), useExisting=True))
    await _quiet()
    assert not again.done() and world.made == [old]
    gone.set()
    assert await asyncio.wait_for(again, 5) is control
    assert len(world.made) == 2 and control.task is world.engine


# =============================================================================
# THE WAIT IS BOUNDED, AND NOTHING LOOPS
# =============================================================================


@pytest.mark.parametrize('held', ['a new call', 'a running request'])
async def test_an_engine_that_does_not_finish_ending_is_waited_for_so_long_and_no_longer(world, monkeypatch, held):
    """E5. A call that has not started may be sent again; one that was running may have run."""
    monkeypatch.setattr(task_engine, 'CONST_ENGINE_END_WAIT', 0.3)
    await _started(world)
    old, gone = world.engine, asyncio.Event()
    if held == 'a running request':
        world.process[old].gate = asyncio.Event()
        call = asyncio.ensure_future(_call(world.rungs))
        await _until(lambda: world.ran, 'the request runs')
        began = _now()
        world.exit(old, until=gone)
    else:
        world.exit(old, until=gone)
        began = _now()
        call = asyncio.ensure_future(_call(world.rungs))
    with pytest.raises(TaskError) as told:
        await asyncio.wait_for(call, 5)
    took = _now() - began
    assert 0.3 <= took < 0.301, took  # fake-clock: the 0.3 s of the wait, and no more
    if held == 'a running request':
        assert _cut(told.value, 'The shared engine stopped')
    else:
        assert (told.value.code, told.value.reason) == (TaskError.ENGINE_UNAVAILABLE, 'stopping')
        assert not told.value.wire_fields()
    assert world.made == [old]
    gone.set()


async def test_the_wait_is_for_the_whole_call_however_often_it_looks(world, monkeypatch):
    """E5. The first engine took most of the time to end; the fresh one is lost with the request, and does not end."""
    monkeypatch.setattr(task_engine, 'CONST_ENGINE_END_WAIT', 0.6)
    _, name = await _started(world, 'run id')
    gone, real = asyncio.Event(), world.up

    def up(engine):
        real(engine).gate = asyncio.Event()

    monkeypatch.setattr(world, 'up', up)
    world.exit(world.engine, until=gone)
    began = _now()
    call = asyncio.ensure_future(_call(world.rungs, 'process', name))
    await asyncio.sleep(0.4)  # fake-clock: the first engine takes 0.4 of the call's 0.6 s to end
    gone.set()
    await _until(lambda: world.ran, 'the fresh engine runs it')
    world.exit(world.engine, until=asyncio.Event())
    with pytest.raises(TaskError) as told:
        await asyncio.wait_for(call, 5)
    assert _cut(told.value)
    took = _now() - began
    assert 0.6 <= took < 0.601 and len(world.made) == 2, took  # fake-clock: the call's one 0.6 s, not 0.4 more


@pytest.mark.parametrize(
    'change',
    [
        'its end',
        'a stop asked for',
        'the stop its end settled',
        'an inactivity stop taken back',
        'a new connection',
        'the end of a teardown',
    ],
)
async def test_the_wait_for_an_end_is_woken_by_each_change_it_reads(world, change):
    """E5. Each thing the wait reads wakes it when it changes: the wait is over before the clock moves, never at a poll."""
    await _started(world)
    engine = world.engine
    lost = engine._data_client
    if change == 'an inactivity stop taken back':
        engine._stop_reason = engine.dormant_reason = 'ttl'
    if change == 'the end of a teardown':
        engine._is_terminating, engine._data_client = True, _Process(engine, world)
    waiting = asyncio.ensure_future(engine.settled(gone=(None, lost)))
    await _quiet()
    assert not waiting.done(), 'the wait is over before the change'
    if change == 'its end':
        engine.state = EngineState.STOPPED
    elif change == 'a stop asked for':
        engine._stop_reason = 'user'
    elif change == 'the stop its end settled':
        engine._ended_stop = ('user',)
    elif change == 'an inactivity stop taken back':
        engine.dormant_reason = None
    elif change == 'a new connection':
        engine._data_client = _Process(engine, world)
    else:
        engine._is_terminating = False
    await _quiet()
    assert waiting.done(), 'the wait still waits'
    assert waiting.result() is (change == 'its end')


@pytest.mark.parametrize('how', ['name', 'run id'])
@pytest.mark.parametrize('door', DOORS)
async def test_a_pipe_that_ends_every_engine_it_gets_is_not_started_in_a_loop(world, monkeypatch, door, how):
    """E5. One call starts one fresh engine, then says what happened."""
    _, name = await _started(world, how)
    real = TaskEngine._confirm_running

    def ends_too(self):
        real(self)
        # Past three the call is in a loop: that engine lives, so the call is answered where it must be told, at once
        if len(world.made) <= 3:
            world.exit(self)

    monkeypatch.setattr(TaskEngine, '_confirm_running', ends_too)
    world.exit(world.engine)
    with pytest.raises(TaskError) as told:
        await asyncio.wait_for(_call(world.rungs, door, name), 5)
    assert told.value.code == TaskError.ENGINE_UNAVAILABLE and not told.value.wire_fields()
    assert len(world.made) <= 3 and not world.ran


async def test_a_connection_that_breaks_while_its_engine_lives_keeps_todays_error_and_does_not_wait(world, monkeypatch):
    """E5. The engine takes a new connection at once, so the caller is not kept for an end that does not come."""
    await _started(world)
    engine = world.engine
    world.process[engine].gate = asyncio.Event()
    call = asyncio.ensure_future(_call(world.rungs))
    await _until(lambda: world.ran, 'the request runs')

    async def dial(self):
        return _Process(self, world)

    monkeypatch.setattr(TaskEngine, '_dial', dial)
    world.lose(engine)
    # Told before the clock moves: the new connection itself ends the wait
    await _quiet()
    assert call.done(), 'it waited'
    with pytest.raises(ConnectionError, match='Connection lost'):
        await call
    assert len(world.ran) == 1
    await _call(world.rungs)
    assert world.made == [engine]


@pytest.mark.parametrize('door', DOORS)
async def test_an_engine_that_lives_without_a_connection_is_not_called_stopping(world, monkeypatch, door):
    """E5. Its process is there, so the caller gets today's error, and the next call the same engine."""
    _, name = await _started(world)
    engine = world.engine
    monkeypatch.setattr(task_engine, 'CONST_ENGINE_END_WAIT', 0.2)
    world.lose(engine)
    with pytest.raises(Exception) as told:
        await asyncio.wait_for(_call(world.rungs, door, name), 5)
    assert not isinstance(told.value, TaskError) and 'stopping' not in str(told.value), repr(told.value)
    assert engine.is_live and not world.ran
    world.up(engine)
    await _call(world.rungs, door, name)
    assert world.made == [engine]


@pytest.mark.parametrize('door', DOORS)
async def test_an_engine_whose_process_is_gone_is_waited_for_before_its_teardown_starts(world, monkeypatch, door):
    """E5. The connection breaks first and the process is seen to be gone later: the request was not taken."""
    _, name = await _started(world)
    engine = world.engine
    monkeypatch.setattr(task_engine, 'CONST_ENGINE_END_WAIT', 0.2)
    world.lose(engine)
    engine._launch.returncode = CRASH
    with pytest.raises(TaskError, match='still stopping') as told:
        await asyncio.wait_for(_call(world.rungs, door, name), 5)
    assert told.value.code == TaskError.ENGINE_UNAVAILABLE and not told.value.wire_fields()
    assert world.made == [engine] and not world.ran


@pytest.mark.parametrize('code', ['TASK_STOPPED', 'TASK_CANCELLED', None])
@pytest.mark.parametrize('door', DOORS)
async def test_an_error_of_the_pipeline_is_never_taken_for_the_engines_end(world, door, code):
    """E1, E5. A node may call another pipeline and pass its error on, code and all: this engine lives."""
    _, name = await _started(world)
    subcommand = 'process' if door == 'submit' else door
    world.answers[subcommand] = {'success': False, 'message': 'the pipeline the node calls stopped'}
    if code:
        world.answers[subcommand]['code'] = code
    call = asyncio.ensure_future(_call(world.rungs, door, name))
    await _quiet()
    assert call.done(), 'it waited'
    with pytest.raises(Exception, match='the pipeline the node calls stopped') as told:
        await call
    assert getattr(told.value, 'code', None) == code and not getattr(told.value, 'wire_fields', dict)()
    assert len(world.made) == 1 and world.engine.is_live


async def test_a_send_that_fails_on_a_standing_connection_is_told_at_once(world, monkeypatch):
    """E5. A request that cannot be written says nothing of the engine."""
    await _started(world)
    process = world.process[world.engine]
    process.dap_request = AsyncMock(side_effect=ValueError('the message is too large'))
    call = asyncio.ensure_future(_call(world.rungs))
    await _quiet()
    assert call.done(), 'it waited'
    with pytest.raises(ValueError, match='too large'):
        await call
    assert len(world.made) == 1


@pytest.mark.parametrize('dies', [True, False])
async def test_a_send_into_a_connection_that_just_broke_waits_to_learn_why(world, dies):
    """E1, E5. The client says it is connected until it reads the end: the failed send is the first to know."""
    await _started(world)
    engine = world.engine
    process = world.process[engine]
    process.dap_request = AsyncMock(side_effect=ConnectionError('Could not send request'))
    call = asyncio.ensure_future(_call(world.rungs))
    await _until(lambda: process.dap_request.await_count, 'the send fails')
    assert not call.done() and process.is_connected()
    if dies:
        world.exit(engine)
        with pytest.raises(TaskError) as told:
            await asyncio.wait_for(call, 5)
        assert _cut(told.value)
    else:
        world.lose(engine)
        world.up(engine)
        with pytest.raises(ConnectionError, match='Could not send'):
            await asyncio.wait_for(call, 5)
    assert world.made == [engine]


# =============================================================================
# STOPS SOMEBODY ASKED FOR
# =============================================================================


@pytest.mark.parametrize('end', ENDS)
@pytest.mark.parametrize('how', ['name', 'run id'])
@pytest.mark.parametrize('door', DOORS)
async def test_a_run_stopped_while_a_call_waits_gets_no_new_engine(world, door, how, end):
    """E6, S1. The call waits for the engine's end; somebody terminates the run meanwhile."""
    control, name = await _started(world, how)
    old, gone = world.engine, asyncio.Event()
    world.exit(old, until=gone, how=end)
    call = asyncio.ensure_future(_call(world.rungs, door, name))
    await _quiet()
    stopping = asyncio.ensure_future(world.ts.stop_task(control.key))
    await _quiet()
    # A stop that came before the server knew how the engine ended is the reason of that end: told at once
    assert call.done() is (end != 'crash')
    gone.set()
    with pytest.raises(TaskError, match='was stopped while this request waited; nothing of it ran') as told:
        await asyncio.wait_for(call, 5)
    assert told.value.code == TaskError.STOPPED and not told.value.wire_fields()
    await asyncio.wait_for(stopping, 5)

    # The end the stop met left nothing behind that a later call could start again
    with pytest.raises((TaskError, PermissionError)):
        await _call(world.rungs, door, control.key)
    assert world.made == [old] and not world.ran


def _hold_start(world):
    """The next engine stays starting until the returned event is set."""
    go = asyncio.Event()

    async def wait_point(engine):
        if engine not in world.process:
            await go.wait()

    world.wait_point = wait_point
    return go


@pytest.mark.parametrize('door', DOORS)
async def test_a_run_stopped_while_a_call_starts_its_engine_is_not_started_again(world, door):
    """E6, S1. The run is terminated during the start: that engine goes, and no later call by its id gets another."""
    control, name = await _started(world, 'run id')
    await world.exit(world.engine)
    go = _hold_start(world)
    call = asyncio.ensure_future(_call(world.rungs, door, name))
    await _until(lambda: len(world.made) == 2, 'its engine starts')
    stopping = asyncio.ensure_future(world.ts.stop_task(control.key))
    await asyncio.sleep(0)
    go.set()
    with pytest.raises(RuntimeError, match='the task was stopped before it started'):
        await asyncio.wait_for(call, 5)
    assert await asyncio.wait_for(stopping, 5) is True
    with pytest.raises(PermissionError):
        await _call(world.rungs, door, name)
    assert len(world.made) == 2 and not world.ran


@pytest.mark.parametrize('door', DOORS)
async def test_a_run_whose_stop_gave_up_on_a_stuck_crash_is_not_started_again(world, monkeypatch, door):
    """E6, S1. The stop did not see the end; when it comes, the run is over, also for the cleanup pass."""
    control, name = await _started(world, 'run id')
    old, gone = world.engine, asyncio.Event()
    world.exit(old, until=gone)
    monkeypatch.setattr(task_server, 'CONST_TEARDOWN_WAIT_TIMEOUT', 0.05)
    old.stop_task = AsyncMock()
    assert await asyncio.wait_for(world.ts.stop_task(control.key), 5) is False
    gone.set()
    await asyncio.gather(*world.ends)
    with pytest.raises(TaskError, match='was stopped') as told:
        await asyncio.wait_for(_call(world.rungs, door, name), 5)
    assert told.value.code == TaskError.STOPPED and not told.value.wire_fields()
    assert old.dormant_reason == 'crash' and not control.dormant
    assert world.made == [old] and not world.ran


@pytest.mark.parametrize('door', DOORS)
async def test_a_request_a_terminate_cuts_starts_nothing(world, door):
    """E6. The request ends with its run, and no engine is started for it.

    E1: its connection closed before the engine said that the stop cut it, and it is told as if the engine had said
    so. Before: the uncoded "Connection lost".
    """
    control, name = await _started(world, 'run id')
    old = world.engine
    world.process[old].gate = asyncio.Event()
    call = asyncio.ensure_future(_call(world.rungs, door, name))
    await _until(lambda: world.ran, 'the request runs')
    await world.ts.stop_task(control.key)
    with pytest.raises(TaskError) as told:
        await asyncio.wait_for(call, 5)
    assert _cut(told.value, 'The engine stopped') and told.value.__cause__ is not None
    assert world.made == [old] and len(world.ran) == 1


@pytest.mark.parametrize('how', ['name', 'run id'])
@pytest.mark.parametrize('door', DOORS)
async def test_a_call_that_needs_an_engine_while_the_server_stops_gets_none(world, door, how):
    """E6. Before: an engine started that the stop then had to end."""
    _, name = await _started(world, how)
    await world.exit(world.engine)
    world.ts.stop_listener_restarts()
    with pytest.raises(TaskError, match='The server is stopping') as told:
        await asyncio.wait_for(_call(world.rungs, door, name), 5)
    assert told.value.code == TaskError.ENGINE_UNAVAILABLE and len(world.made) == 1


@pytest.mark.parametrize('stop', ['the seal of the stop', 'the web server, from another thread'])
async def test_a_call_waiting_when_the_server_stops_is_let_go(world, monkeypatch, stop):
    """E5, E6. The stop does not wait for a call that waits for an engine's end: the call is let go at once."""
    await _started(world)
    if stop != 'the seal of the stop':
        uvicorn_server = web_server._Server(uvicorn.Config(app=None, log_config=None))
        monkeypatch.setattr(world.ts, '_server', SimpleNamespace(server=uvicorn_server))
        world.ts._hear_web_server_stop()
    world.exit(world.engine, until=asyncio.Event())
    call = asyncio.ensure_future(_call(world.rungs))
    await _quiet()
    assert not call.done()
    if stop == 'the seal of the stop':
        world.ts.stop_listener_restarts()
    else:
        # As a signal handler or another thread begins it: uvicorn's flag, and nothing else
        stopping = threading.Thread(target=setattr, args=(uvicorn_server, 'should_exit', True))
        stopping.start()
        stopping.join()
    await _quiet()
    assert call.done(), 'the call still waits'
    with pytest.raises(TaskError) as told:
        await call
    assert told.value.code == TaskError.ENGINE_UNAVAILABLE and len(world.made) == 1


async def test_a_call_that_meets_an_inactivity_stop_under_way_waits_and_is_answered(world):
    """E4, E6. The timer's stop is treated as an end by itself."""
    control, _ = await _started(world)
    old, gone = world.engine, asyncio.Event()
    old._stop_reason, old.dormant_reason = 'ttl', 'ttl'
    world.exit(old, 0, until=gone)
    call = asyncio.ensure_future(_call(world.rungs))
    await _quiet()
    assert not call.done()
    gone.set()
    await asyncio.wait_for(call, 5)
    assert len(world.made) == 2 and world.rungs.control('me') is control


async def test_a_new_start_of_a_deployment_run_does_not_wait_for_an_engine_that_ends(world):
    """E6. As before: only a person's own pipeline, played again, waits; a scheduled run gets an engine of its own."""
    first = await sharing._start(world.ts, _pipeline(), run_kind='deploy')
    world.exit(world.engine, until=asyncio.Event())
    second = asyncio.ensure_future(sharing._start(world.ts, _pipeline(), run_kind='deploy'))
    await _quiet()
    assert second.done(), 'it waited'
    assert second.result() is not first and len(world.made) == 2


@pytest.mark.parametrize('end', ENDS)
async def test_use_that_waits_for_a_run_somebody_stops_begins_a_new_one(world, end):
    """E4. Play waits for its old engine; the old run is stopped meanwhile: as before, it is passed over."""
    first = await sharing._start(world.ts, _pipeline())
    old, gone = world.engine, asyncio.Event()
    world.exit(old, until=gone, how=end)
    again = asyncio.ensure_future(sharing._start(world.ts, _pipeline()))
    await _quiet()
    assert not again.done()
    stopping = asyncio.ensure_future(world.ts.stop_task(first.key))
    await _quiet()
    gone.set()
    second = await asyncio.wait_for(again, 5)
    await asyncio.wait_for(stopping, 5)
    assert second is not first and len(world.made) == 2 and second.task is world.engine


@pytest.mark.parametrize('end', ENDS)
@pytest.mark.parametrize('how', ['name', 'run id', 'use'])
async def test_an_operators_stop_of_the_engine_is_never_told_as_still_stopping(world, how, end):
    """E4. It goes on, on a new engine, or gets the operator's reason, which a run that could start again tells first."""
    if how == 'use':
        await sharing._start(world.ts, _pipeline())
        again = lambda: sharing._start(world.ts, _pipeline())  # noqa: E731
    else:
        _, name = await _started(world, how)
        again = lambda: _call(world.rungs, 'submit', name)  # noqa: E731
    old, gone = world.engine, asyncio.Event()
    world.exit(old, until=gone, how=end)
    call = asyncio.ensure_future(again())
    await _quiet()
    stopping = asyncio.ensure_future(world.ts.stop_engine(old.engine_key))
    await _quiet()
    gone.set()
    if how == 'run id' or (how == 'name' and end != 'unseen'):
        with pytest.raises(TaskError) as told:
            await asyncio.wait_for(call, 5)
        assert told.value.reason == 'ops' and len(world.made) == 1
    else:
        await asyncio.wait_for(call, 5)
        assert len(world.made) == 2
    await asyncio.wait_for(asyncio.gather(stopping, return_exceptions=True), 5)


async def test_use_whose_old_run_is_gone_after_the_wait_begins_a_new_one(world):
    """E4. The stop has removed the old run by the time Play looks again: never a start of a run that is gone."""
    first = await sharing._start(world.ts, _pipeline())
    old, gone = world.engine, asyncio.Event()
    world.exit(old, until=gone)
    settled = old.settled

    async def settled_late(*args, **kwargs):
        gone.set()
        await settled(*args, **kwargs)
        await world.ts.remove_task(first.key)
        return True

    old.settled = settled_late
    second = await asyncio.wait_for(sharing._start(world.ts, _pipeline()), 5)
    assert second is not first and len(world.made) == 2 and second.task is world.engine


@pytest.mark.parametrize('dies_too', [False, True])
async def test_use_that_wakes_after_another_call_started_the_engine_again_keeps_the_run(world, dies_too):
    """E4, E6. Two callers wait for one engine; the later one finds the run on its new engine, and leaves it there."""
    first = await sharing._start(world.ts, _pipeline())
    old, gone = world.engine, asyncio.Event()
    world.exit(old, until=gone)
    settled = old.settled

    async def settled_late(*args, **kwargs):
        gone.set()
        await settled(*args, **kwargs)
        assert await world.ts.ensure_engine(first) is world.engine is not old
        if dies_too:
            leaves = asyncio.Event()
            world.exit(world.engine, until=leaves)
            asyncio.get_running_loop().call_later(0.1, leaves.set)
            await _quiet()
            assert first.ending
        return True

    old.settled = settled_late
    again = await asyncio.wait_for(sharing._start(world.ts, _pipeline()), 5)
    assert again is first and first.task is world.engine and world.ts._task_control.get(first.key) is first
    assert len(world.made) == 2 + dies_too and first.task.is_live


async def test_use_beside_a_live_run_returns_it_and_never_stops_an_ending_one(world):
    """E6. Play of the same pipeline again: today's answer; and an engine on its way out is left to finish."""
    control = await sharing._start(world.ts, _pipeline())
    assert await sharing._start(world.ts, _pipeline(), useExisting=True) is control
    old, gone = world.engine, asyncio.Event()
    old.stop_task = AsyncMock()
    world.exit(old, until=gone)
    again = asyncio.ensure_future(sharing._start(world.ts, _pipeline()))
    await _quiet()
    gone.set()
    await asyncio.wait_for(again, 5)
    old.stop_task.assert_not_awaited()


@pytest.mark.parametrize('door', DOORS)
async def test_a_completed_run_stays_completed(world, door):
    """E7. A later call by its id is told so; the request it cut may have run."""
    control, name = await _started(world, 'run id')
    old = world.engine
    world.process[old].gate = asyncio.Event()
    running = asyncio.ensure_future(_call(world.rungs, door, name))
    await _until(lambda: world.ran, 'the request runs')
    old._exit_event_seen, old._status.exitCode = True, 0
    await world.exit(old, 0)
    with pytest.raises(TaskError) as cut:
        await asyncio.wait_for(running, 5)
    assert _cut(cut.value)
    assert old._status.state == TASK_STATE.COMPLETED.value
    with pytest.raises(TaskError) as told:
        await asyncio.wait_for(_call(world.rungs, door, name), 5)
    assert told.value.code == TaskError.COMPLETED and world.made == [old]


@pytest.mark.parametrize('end', ['stopped', 'completed', 'crashed', 'still ending'])
@pytest.mark.parametrize('door', DOORS)
async def test_a_request_in_line_for_the_start_gate_looks_again_at_its_run(world, monkeypatch, door, end):
    """
    E4, E6, E7. Another caller's start holds the gate of the shared engine, and two requests of this run stand in line.
    The first starts an engine, which ends at once: the second started one more beside it, or ran a finished scan again.
    """
    control, name = await _started(world, 'run id')
    await world.exit(world.engine)
    start, gone = TaskEngine.start_task, asyncio.Event()
    stopping = []

    async def starts(engine):
        assert not [made for made in world.made if made.state is EngineState.STOPPING], 'beside one still ending'
        if len(world.made) > 1:
            return await start(engine)
        if end == 'stopped':
            stopping.append(asyncio.ensure_future(world.ts.stop_task(control.key)))
            await asyncio.sleep(0)
            return await start(engine)
        await start(engine)
        if end == 'completed':
            engine._exit_event_seen, engine._status.exitCode = True, 0
        ended = world.exit(engine, 0 if end == 'completed' else CRASH, until=gone if end == 'still ending' else None)
        await (_quiet() if end == 'still ending' else ended)

    monkeypatch.setattr(TaskEngine, 'start_task', starts)
    async with world.ts._engines.start_lock(world.engine.engine_key):
        calls = [asyncio.ensure_future(_call(world.rungs, door, name)) for _ in range(2)]
        await _quiet()
        assert len(world.made) == 1 and control.engine_starting == 2
    await _until(lambda: len(world.made) > 1, 'the first starts an engine')
    assert end != 'still ending' or len(world.made) == 2
    gone.set()
    told = await asyncio.wait_for(asyncio.gather(*calls, return_exceptions=True), 5)
    await asyncio.gather(*stopping)
    if end in ('crashed', 'still ending'):
        assert not [error for error in told if isinstance(error, Exception)], told
        assert len(world.made) == 3 and len(world.ran) == 2
    else:
        assert len(world.made) == 2 and not world.ran, told
        assert all(isinstance(error, Exception) for error in told)
        assert told[1].code == (TaskError.ENGINE_UNAVAILABLE if end == 'stopped' else TaskError.COMPLETED), told


# =============================================================================
# A RUN WITHDRAWN UNDER ITS CALLERS
# =============================================================================


def _withdrawn(error, *, ran, reason='unpublished'):
    """``error`` gives an unpublish, or a deletion, as the reason."""
    assert isinstance(error, TaskError), repr(error)
    assert (error.code, error.reason) == (TaskError.ENGINE_UNAVAILABLE, reason), repr(error)
    said = 'was unpublished or disabled' if reason == 'unpublished' else 'a team or an organization that was deleted'
    assert said in str(error)
    assert error.wire_fields() == ({'mayHaveRun': True} if ran else {})
    return True


async def _withdraw(world, by):
    """The publisher unpublishes, or an administrator deletes the caller's organization."""
    if by == 'unpublished':
        await world.rungs.unpublish(ME)
    else:
        await world.ts.release_org_holds('org-1')


async def test_the_error_packet_of_a_cut_request_says_that_it_may_have_run(world):
    """E8. As a client receives it; a call no engine took has no such field."""
    conn = TaskConn.__new__(TaskConn)
    control, _ = await _started(world)
    cut = world.engine._end_error(True)
    packet = conn.build_exception({'seq': 1, 'command': 'rrext_process'}, cut)
    assert (packet['code'], packet['mayHaveRun']) == ('TASK_STOPPED', True)
    for reason in ('unpublished', task_server.CONST_DELETED_REASON):
        packet = conn.build_exception({'seq': 2}, world.ts.withdrawn(control, reason))
        assert (packet['code'], packet['mayHaveRun']) == ('TASK_ENGINE_UNAVAILABLE', True)
        assert 'mayHaveRun' not in conn.build_exception({'seq': 3}, world.ts.withdrawn(control, reason, ran=False))
    for refused in (world.engine.still_ending(), EngineEnding('k'), TaskError(TaskError.STOPPED, 'stopped')):
        assert 'mayHaveRun' not in conn.build_exception({'seq': 4}, refused)


@pytest.mark.parametrize('by', ['unpublished', 'deleted'])
@pytest.mark.parametrize('door', DOORS)
async def test_a_request_in_flight_is_told_its_run_was_withdrawn(world, door, by):
    """A1. Before: "Access denied: not your control, or it no longer exists"."""
    control, _ = await _started(world)
    world.process[world.engine].gate = asyncio.Event()
    call = asyncio.ensure_future(_call(world.rungs, door, control.key))
    await _until(lambda: world.ran, 'the request runs')
    await _withdraw(world, by)
    with pytest.raises(TaskError) as told:
        await asyncio.wait_for(call, 5)
    assert _withdrawn(told.value, ran=True, reason=by) and len(world.ran) == 1


@pytest.mark.parametrize('frame', [False, True], ids=['a new request', 'a frame of an open pipe'])
async def test_a_request_waiting_for_a_connection_when_its_run_goes(world, monkeypatch, frame):
    """A1, A2. Nothing of a new request was sent; what the pipe's earlier frames did stands."""
    control, _ = await _started(world)
    pipe = _pipe(await _call(world.rungs, 'open', control.key)) if frame else {}
    world.ran.clear()
    monkeypatch.setattr(task_engine, 'CONST_CHANNEL_DATA_WAIT', 30.0)
    world.engine._channel_signalled = True
    world.lose(world.engine)
    more = {**pipe, 'data': b'x'} if frame else {}
    call = asyncio.ensure_future(_call(world.rungs, 'write' if frame else 'process', control.key, **more))
    await _quiet()
    assert not call.done()
    await world.rungs.unpublish(ME)
    with pytest.raises(TaskError) as told:
        await asyncio.wait_for(call, 5)
    assert _withdrawn(told.value, ran=frame) and not world.ran


@pytest.mark.parametrize('by', ['unpublished', 'deleted'])
@pytest.mark.parametrize('frame', ['write', 'write_stream', 'tool', 'close'])
async def test_every_later_frame_of_a_pipe_is_told_its_run_was_withdrawn(world, frame, by):
    """A1, A3. Not only the first one."""
    control, _ = await _started(world)
    pipe = _pipe(await _call(world.rungs, 'open'))
    await _withdraw(world, by)
    for _ in range(3):
        with pytest.raises(TaskError) as told:
            await _call(world.rungs, frame, control.key, **pipe, data=b'x')
        assert _withdrawn(told.value, ran=True, reason=by)
    assert [subcommand for _, subcommand in world.ran] == ['open']


async def test_an_open_that_comes_back_after_the_unpublish_is_told_on_its_next_frame(world):
    """A1. The engine had answered the open; the run was gone when the answer arrived."""
    control, _ = await _started(world)
    engine = world.engine
    call = asyncio.ensure_future(_call(world.rungs, 'open', control.key))
    real = engine._data_client.dap_request

    async def then_unpublish(**kwargs):
        answer = await real(**kwargs)
        await world.rungs.unpublish(ME)
        return answer

    engine._data_client.dap_request = then_unpublish
    pipe = _pipe(await asyncio.wait_for(call, 5))
    with pytest.raises(TaskError) as told:
        await _call(world.rungs, 'write', control.key, **pipe, data=b'x')
    assert _withdrawn(told.value, ran=True)


@pytest.mark.parametrize('door', DOORS)
async def test_an_engine_another_caller_keeps_answers_for_itself(world, door):
    """A1. The unpublish took this caller's run, not the engine: the pipeline's own error is the request's."""
    control, _ = await _started(world)
    world.rungs.publish(TEAM, 1)
    await _call(world.rungs, 'process', f'{TEAM}/{ADDRESS}')
    engine, world.ran[:] = world.engine, []
    assert world.made == [engine]
    world.process[engine].gate = asyncio.Event()
    subcommand = 'process' if door == 'submit' else door
    world.answers[subcommand] = {'success': False, 'message': 'the node threw'}
    call = asyncio.ensure_future(_call(world.rungs, door, control.key))
    await _until(lambda: world.ran, 'the request runs')
    await world.rungs.unpublish(ME)
    world.process[engine].gate.set()
    with pytest.raises(Exception, match='the node threw') as told:
        await asyncio.wait_for(call, 5)
    assert not isinstance(told.value, TaskError) and engine.is_live


@pytest.mark.parametrize('by', ['unpublished', 'deleted'])
@pytest.mark.parametrize('door', DOORS)
async def test_a_request_no_engine_took_is_told_of_the_withdrawal_and_that_nothing_ran(world, door, by):
    """A1, A2. The ending engine refuses it, and the run goes in that same moment."""
    control, _ = await _started(world)
    process = world.process[world.engine]
    process.ending, real = True, process.dap_request

    async def then_withdraw(**kwargs):
        answer = await real(**kwargs)
        await _withdraw(world, by)
        return answer

    process.dap_request = then_withdraw
    with pytest.raises(TaskError) as told:
        await asyncio.wait_for(_call(world.rungs, door, control.key), 5)
    assert _withdrawn(told.value, ran=False, reason=by) and not world.ran


async def test_nobody_but_the_opener_hears_of_a_cut_pipe(world):
    """A2. Another caller, another pipe and a new request get today's answer, word for word."""
    control, _ = await _started(world)
    pipe = _pipe(await _call(world.rungs, 'open'))
    await world.rungs.unpublish(ME)
    today = 'Access denied: not your control, or it no longer exists'
    for door, account, named in (
        ('write', _caller('user-b'), pipe),
        ('write', None, {**pipe, 'pipeId': pipe['pipeId'] + 1}),
        ('write', None, {'pipeId': None}),
        ('write', None, {**pipe, 'pipeId': [pipe['pipeId']]}),
        ('write', None, {**pipe, 'traceId': '1.0.99'}),
        ('process', None, {}),
        ('open', None, {}),
    ):
        with pytest.raises((PermissionError, ValueError)) as told:
            await _call(world.rungs, door, control.key, account, data=b'x', **named)
        if named.get('pipeId') is not None or door != 'write':
            assert isinstance(told.value, TaskPermissionDenied) and str(told.value) == today
    assert [subcommand for _, subcommand in world.ran] == ['open']


async def test_a_terminated_run_keeps_todays_answer(world):
    """A2. Only a withdrawal is remembered."""
    control, _ = await _started(world)
    pipe = _pipe(await _call(world.rungs, 'open'))
    await world.ts.stop_task(control.key)
    with pytest.raises(TaskError, match='The shared engine stopped') as told:
        await _call(world.rungs, 'write', control.key, **pipe, data=b'x')
    assert told.value.code == TaskError.STOPPED and not told.value.wire_fields() and not world.ts._cut_pipes


@pytest.mark.parametrize('first', ['the engine says so', 'the connection closes', 'the engine is killed'])
@pytest.mark.parametrize('stop', ['terminate', 'operator', 'unpublished'])
@pytest.mark.parametrize('door', DOORS)
async def test_a_request_a_stop_somebody_asked_for_cut_is_told_so_with_the_code(world, monkeypatch, door, stop, first):
    """E1. The engine said that the stop cut it, or its connection closed first: the same answer in either order.

    Also when the engine did not take the stop's signal and was killed (stop_task's second phase), which says nothing.
    Before: the uncoded "The engine stopped", or "Connection lost" when the connection closed first or the engine was
    killed; before that, TASK_CANCELLED.
    """
    control, _ = await _started(world)
    engine, asked = world.engine, TaskEngine.stop_task
    world.told.clear()
    says = first == 'the engine says so'

    async def cutting(self, reason='user', **kwargs):
        # As the engine's data door does while it is told to stop: what runs is answered as cut, then the process
        # leaves; or the process leaves before it answers
        self._stop_reason = reason
        if says:
            world.process[self].cut_running()
            world.process[self].gate.set()
            await _quiet()
        elif first == 'the engine is killed':
            await world.exit(self, CRASH)
        await asked(self, reason, **kwargs)

    monkeypatch.setattr(TaskEngine, 'stop_task', cutting)
    world.process[engine].gate = asyncio.Event()
    call = asyncio.ensure_future(_call(world.rungs, door, control.key))
    await _until(lambda: world.ran, 'the request runs')
    if stop == 'terminate':
        await world.ts.stop_task(control.key)
    elif stop == 'operator':
        await world.ts.stop_engine(engine.engine_key)
    else:
        await _withdraw(world, stop)
    with pytest.raises(TaskError) as told:
        await asyncio.wait_for(call, 5)
    assert world.told == (['cut'] if says else []) and len(world.ran) == 1
    # An unpublish gives its reason, as for a request its connection's end cut
    assert _withdrawn(told.value, ran=True) if stop == 'unpublished' else _cut(told.value, 'The engine stopped')


async def test_a_pipe_cut_twice_keeps_its_first_reason_and_its_place(world):
    """A3. A run that is withdrawn and then released again tells one story."""
    control, _ = await _started(world)
    pipe = _pipe(await _call(world.rungs, 'open'))
    world.ts.note_cut(control, 'unpublished')
    (kept,) = world.ts._cut_pipes.values()
    world.ts.note_cut(control, 'deleted')
    assert pipe and list(world.ts._cut_pipes.values()) == [kept] and kept[1].reason == 'unpublished'


async def test_the_memory_of_cut_pipes_is_small_and_short(world, monkeypatch):
    """A3. The oldest goes first, and each after its time."""
    monkeypatch.setattr(task_server, 'CONST_CUT_PIPES_KEPT', 2)
    control, _ = await _started(world)
    pipes = [_pipe(await _call(world.rungs, 'open')) for _ in range(3)]
    await world.rungs.unpublish(ME)

    async def told(pipe):
        with pytest.raises(TaskError) as error:
            await _call(world.rungs, 'write', control.key, **pipe, data=b'x')
        return error.value.code

    assert [await told(pipe) for pipe in pipes] == [TaskError.PERMISSION_DENIED] + [TaskError.ENGINE_UNAVAILABLE] * 2
    monkeypatch.setattr(task_server, 'CONST_CUT_PIPE_SECONDS', 0.0)
    assert [await told(pipe) for pipe in pipes] == [TaskError.PERMISSION_DENIED] * 3


async def test_a_pipe_a_crash_cut_before_the_unpublish_is_told_of_the_crash(world):
    """A3. The first cause wins."""
    control, _ = await _started(world)
    pipe = _pipe(await _call(world.rungs, 'open'))
    await world.exit(world.engine)
    await world.rungs.unpublish(ME)
    for _ in range(2):
        with pytest.raises(TaskError) as told:
            await _call(world.rungs, 'write', control.key, **pipe, data=b'x')
        assert _cut(told.value, SHARED_EXIT_CRASHED)


async def test_two_pipes_on_one_slot_are_each_told_their_own_reason(world):
    """A3. A slot is numbered per engine: one pipe finishes on the engine the run left, one is open on its new one."""
    control, _ = await _started(world)
    old = _pipe(await _call(world.rungs, 'open'))
    ended = world.engine
    world.rungs.publish(ME, 2, pipeline=_pipeline(extra=by_name._PROMPT_2))
    new = _pipe(await _call(world.rungs, 'open'))
    assert world.engine is not ended and control.version == 2
    assert old['pipeId'] == new['pipeId'] and old['traceId'] != new['traceId']
    await world.exit(ended)
    await world.rungs.unpublish(ME)

    async def told(**named):
        with pytest.raises(TaskError) as error:
            await _call(world.rungs, 'write', control.key, data=b'x', **named)
        return error.value

    for _ in range(2):
        assert _cut(await told(**old), SHARED_EXIT_CRASHED)
        assert _withdrawn(await told(**new), ran=True)
    # A frame that names no request cannot say which of the two it is; one that names another is of neither
    for named in ({'pipeId': old['pipeId']}, {**old, 'traceId': 'n.e.999'}):
        assert (await told(**named)).code == TaskError.PERMISSION_DENIED


@pytest.mark.parametrize('tree', [None, ''], ids=['the frame names no request', 'the pipe has none'])
async def test_a_cut_pipe_alone_on_its_slot_is_found_without_its_request(world, tree):
    """A3. As while the run lived: a client that does not send the request's id is told the reason too."""
    control, _ = await _started(world)
    pipe = _pipe(await _call(world.rungs, 'open'))
    if tree is None:
        del pipe['traceId']
    else:
        control.open_pipes[pipe['pipeId']][0].trace_id = tree
    await world.rungs.unpublish(ME)
    with pytest.raises(TaskError) as told:
        await _call(world.rungs, 'write', control.key, **pipe, data=b'x')
    assert _withdrawn(told.value, ran=True)


@pytest.mark.parametrize('end', ENDS)
async def test_a_request_a_crash_cut_before_the_unpublish_is_told_of_the_crash(world, end):
    """A3. The first cause wins, as for an open pipe."""
    await _started(world)
    old, gone = world.engine, asyncio.Event()
    world.process[old].gate = asyncio.Event()
    call = asyncio.ensure_future(_call(world.rungs))
    await _until(lambda: world.ran, 'the request runs')
    world.exit(old, until=gone, how=end)
    await _quiet()
    withdrawing = asyncio.ensure_future(world.rungs.unpublish(ME))
    await _quiet()
    gone.set()
    with pytest.raises(TaskError) as told:
        await asyncio.wait_for(call, 5)
    assert _cut(told.value)
    await asyncio.wait_for(withdrawing, 5)


async def test_a_frame_that_waits_for_a_stop_when_its_run_is_withdrawn_may_have_run(world):
    """A1. An operator stops the engine, then the pipe is unpublished: each frame is told the same."""
    control, _ = await _started(world)
    pipe = _pipe(await _call(world.rungs, 'open'))
    old, gone = world.engine, asyncio.Event()
    old._stop_reason = 'ops'
    world.exit(old, 0, until=gone, how='unseen')
    call = asyncio.ensure_future(_call(world.rungs, 'write', control.key, **pipe, data=b'x'))
    await _quiet()
    withdrawing = asyncio.ensure_future(world.rungs.unpublish(ME))
    await _quiet()
    assert not call.done()
    gone.set()
    for frame in (call, _call(world.rungs, 'write', control.key, **pipe, data=b'x')):
        with pytest.raises(TaskError) as told:
            await asyncio.wait_for(frame, 5)
        assert _withdrawn(told.value, ran=True)
    await withdrawing


@pytest.mark.parametrize('end', ENDS)
@pytest.mark.parametrize('by', ['unpublished', 'deleted'])
@pytest.mark.parametrize('door', DOORS)
async def test_a_call_by_id_waiting_when_its_run_is_withdrawn_is_told_so(world, door, by, end):
    """A1. Nothing of it ran. Before: "Access denied: not your control, or it no longer exists"."""
    control, name = await _started(world, 'run id')
    old, gone = world.engine, asyncio.Event()
    world.exit(old, until=gone, how=end)
    call = asyncio.ensure_future(_call(world.rungs, door, name))
    await _quiet()
    withdrawing = asyncio.ensure_future(_withdraw(world, by))
    await asyncio.sleep(0)
    gone.set()
    with pytest.raises(TaskError) as told:
        await asyncio.wait_for(call, 5)
    assert _withdrawn(told.value, ran=False, reason=by)
    await asyncio.wait_for(withdrawing, 5)
    assert world.made == [old] and not world.ran


@pytest.mark.parametrize('by', ['unpublished', 'deleted'])
@pytest.mark.parametrize('door', DOORS)
async def test_a_call_by_id_whose_engine_is_starting_when_its_run_is_withdrawn_is_told_so(world, door, by):
    """A1. Nothing of it ran. Before: "the task was stopped before it started"."""
    _, name = await _started(world, 'run id')
    await world.exit(world.engine)
    go = _hold_start(world)
    call = asyncio.ensure_future(_call(world.rungs, door, name))
    await _until(lambda: len(world.made) == 2, 'its engine starts')
    withdrawing = asyncio.ensure_future(_withdraw(world, by))
    await asyncio.sleep(0)
    go.set()
    with pytest.raises(TaskError) as told:
        await asyncio.wait_for(call, 5)
    assert _withdrawn(told.value, ran=False, reason=by)
    await asyncio.wait_for(withdrawing, 5)
    assert len(world.made) == 2 and not world.ran


@pytest.mark.parametrize('door', DOORS)
async def test_a_call_that_waits_for_an_engine_another_starts_is_told_of_the_withdrawal_too(world, door):
    """A1. The second caller joins the start of the first; both are told why it ended."""
    _, name = await _started(world, 'run id')
    await world.exit(world.engine)
    go = _hold_start(world)
    calls = [asyncio.ensure_future(_call(world.rungs, 'process', name))]
    await _until(lambda: len(world.made) == 2, 'its engine starts')
    calls.append(asyncio.ensure_future(_call(world.rungs, door, name)))
    await _quiet()
    withdrawing = asyncio.ensure_future(world.rungs.unpublish(ME))
    await asyncio.sleep(0)
    go.set()
    told = await asyncio.wait_for(asyncio.gather(*calls, return_exceptions=True), 5)
    assert all(_withdrawn(error, ran=False) for error in told)
    await asyncio.wait_for(withdrawing, 5)
    assert len(world.made) == 2 and not world.ran


async def test_a_call_waiting_by_id_whose_caller_lost_access_learns_nothing(world, monkeypatch):
    """A1, A2. The reason is for who may still use the run."""
    control, name = await _started(world, 'run id')
    old, gone = world.engine, asyncio.Event()
    world.exit(old, until=gone)
    call = asyncio.ensure_future(_call(world.rungs, 'process', name))
    await _quiet()

    def denied(*_):
        raise TaskPermissionDenied('no permissions for this task')

    monkeypatch.setattr(world.ts, '_verify_control', denied, raising=False)
    withdrawing = asyncio.ensure_future(world.rungs.unpublish(ME))
    await asyncio.sleep(0)
    gone.set()
    with pytest.raises(TaskPermissionDenied) as told:
        await asyncio.wait_for(call, 5)
    assert str(told.value) == 'Access denied: not your control, or it no longer exists'
    await withdrawing


@pytest.mark.parametrize('end', ENDS)
@pytest.mark.parametrize('door', DOORS)
async def test_a_call_by_name_waiting_when_its_copy_is_withdrawn_goes_to_the_next_place(world, door, end):
    """S1. Everything is checked again after the wait: the team's copy answers, on its version."""
    await _started(world)
    world.rungs.publish(by_name.TEAM, 7)
    old, gone = world.engine, asyncio.Event()
    world.exit(old, until=gone, how=end)
    call = asyncio.ensure_future(_call(world.rungs, door))
    await _quiet()
    withdrawing = asyncio.ensure_future(world.rungs.unpublish(ME))
    await _quiet()
    gone.set()
    await asyncio.wait_for(call, 5)
    await withdrawing
    assert world.rungs.control('team').version == 7
    assert [engine for engine, _ in world.ran] == [world.rungs.control('team').task]


@pytest.mark.parametrize('end', ENDS)
async def test_a_call_by_name_goes_on_when_its_copy_is_stopped_and_withdrawn_at_once(world, end):
    """S1. There is nothing to wait for any more, and the team's copy answers."""
    control, _ = await _started(world)
    world.rungs.publish(by_name.TEAM, 7)
    old, gone = world.engine, asyncio.Event()
    world.exit(old, until=gone, how=end)
    call = asyncio.ensure_future(_call(world.rungs))
    await _quiet()
    stopping = asyncio.ensure_future(world.ts.stop_task(control.key))
    withdrawing = asyncio.ensure_future(world.rungs.unpublish(ME))
    await _quiet()
    gone.set()
    await asyncio.wait_for(call, 5)
    await asyncio.gather(stopping, withdrawing)
    assert [engine for engine, _ in world.ran] == [world.rungs.control('team').task]


@pytest.mark.parametrize(('how', 'version'), [('run id', 1), ('name', 2)])
@pytest.mark.parametrize('door', DOORS)
async def test_a_version_published_during_the_wait_changes_calls_by_name_only(world, door, how, version):
    """S1. Today's rule, also across the wait."""
    _, name = await _started(world, how)
    old, gone = world.engine, asyncio.Event()
    world.exit(old, until=gone)
    call = asyncio.ensure_future(_call(world.rungs, door, name))
    await _quiet()
    world.rungs.publish(ME, 2, pipeline=_pipeline(extra=by_name._PROMPT_2))
    gone.set()
    await asyncio.wait_for(call, 5)
    assert world.rungs.control('me').version == version
    assert len(world.ran) == 1 and world.ran[0][0] is world.engine


@pytest.mark.parametrize('moved', [False, True], ids=['stays', 'moved'])
@pytest.mark.parametrize('door', ['open', 'process', 'tool'])
async def test_data_for_one_version_keeps_its_version_across_the_wait(world, door, moved):
    """S1. The data of a streamed submit by ``:1`` names its run and version 1: the second look holds it to that too."""
    control, _ = await _started(world)
    old, gone = world.engine, asyncio.Event()
    world.exit(old, until=gone)
    call = asyncio.ensure_future(_call(world.rungs, door, control.key, version=1))
    await _quiet()
    if moved:
        world.rungs.publish(ME, 2, pipeline=_pipeline(extra=by_name._PROMPT_2))
        control.version = 2
    gone.set()
    if not moved:
        await asyncio.wait_for(call, 5)
        assert [engine for engine, _ in world.ran] == [world.engine] and world.engine is not old
        return
    with pytest.raises(TaskError, match='send the request again') as told:
        await asyncio.wait_for(call, 5)
    assert told.value.code == TaskError.ENGINE_UNAVAILABLE
    assert world.made == [old] and not world.ran


# =============================================================================
# THE COUNTS OF A PRIVATE RUN
# =============================================================================


async def _private(world, *, reported=(0, 0, 0)):
    """A run of one person, whose engine last reported ``reported`` (total, completed, failed)."""
    control = await sharing._start(world.ts, _pipeline())
    engine = world.engine
    engine.shared = False
    status = engine._status
    status.totalCount, status.completedCount, status.failedCount = reported
    return control, engine


def _counts(engine):
    """Total, completed and failed, as the engine's last status says."""
    status = engine._status
    return status.totalCount, status.completedCount, status.failedCount


async def _running(world, control, door='process'):
    """A request the engine runs until it ends."""
    world.process[world.engine].gate = asyncio.Event()
    had = len(world.ran)
    call = asyncio.ensure_future(_call(world.rungs, door, control.key))
    await _until(lambda: len(world.ran) > had, 'the request runs')
    return call


@pytest.mark.parametrize('code', [CRASH, 0, 1])
async def test_a_private_run_counts_the_requests_its_end_cut(world, code):
    """N1. Before: the last status showed the engine's own last report, with no failure."""
    control, engine = await _private(world, reported=(3, 2, 1))
    await _call(world.rungs, 'open', control.key)
    calls = [await _running(world, control), await _running(world, control, 'open')]
    await world.exit(engine, code)
    told = await asyncio.gather(*calls, return_exceptions=True)
    assert all(_cut(error) for error in told)
    # Two that ran and one open pipe, raised over the one failure the engine had reported
    assert _counts(engine) == (5, 2, 3)
    final = [call.args[1]['body'] for call in engine._forward_task_event.await_args_list if 'body' in call.args[1]]
    assert [body['failedCount'] for body in final if isinstance(body, dict) and body.get('final')][-1:] == [3]


async def test_a_failure_the_engine_had_reported_is_not_counted_again(world):
    """N2. The server saw one request fail; the engine's report already had it."""
    control, engine = await _private(world)
    world.answers['process'] = {'success': False, 'message': 'the node threw'}
    with pytest.raises(RuntimeError, match='the node threw'):
        await _call(world.rungs, 'process', control.key)
    engine._status.totalCount, engine._status.failedCount = 1, 1
    await world.exit(engine)
    assert _counts(engine) == (1, 0, 1)


async def test_closing_a_dead_pipe_or_a_late_call_adds_nothing(world):
    """N2. The pipe counted when the engine ended; the caller's next frame is not another failure."""
    control, engine = await _private(world)
    pipe = _pipe(await _call(world.rungs, 'open', control.key))
    await world.exit(engine)
    assert _counts(engine) == (1, 0, 1)
    for frame, error, words in (
        ('write', TaskError, 'Stopped unexpectedly'),
        ('close', TaskError, 'Stopped unexpectedly'),
        ('close', PermissionError, 'is not open on your control'),
    ):
        with pytest.raises(error, match=words):
            await _call(world.rungs, frame, control.key, **pipe, data=b'x')
    assert _counts(engine) == (1, 0, 1)


async def test_a_request_the_engines_door_refused_is_no_failure_of_that_engine(world):
    """N2. The fresh engine took it."""
    control, engine = await _private(world)
    world.process[engine].ending = True
    call = asyncio.ensure_future(_call(world.rungs, 'open', control.key))
    await _quiet()
    world.exit(engine)
    await asyncio.wait_for(call, 5)
    assert world.engine is not engine and _counts(engine) == (0, 0, 0)


@pytest.mark.parametrize('code', ['OUT_OF_CREDITS', 'SUBSCRIPTION_REQUIRED'])
@pytest.mark.parametrize('door', ['open', 'process'])
async def test_a_request_the_engine_refused_before_it_took_a_pipe_is_no_failure(world, door, code):
    """N2. The live counts never showed it; before, the last status counted it as failed."""
    control, engine = await _private(world)
    world.answers[door] = {'success': False, 'code': code, 'message': 'refused'}
    with pytest.raises(RuntimeError, match='refused') as told:
        await _call(world.rungs, door, control.key)
    assert told.value.code == code
    await world.exit(engine)
    assert _counts(engine) == (0, 0, 0)


@pytest.mark.parametrize('done', ['process', 'close'])
async def test_a_request_the_engine_completed_is_no_failure(world, done):
    """N2. Answered, then the engine ends: nothing was cut."""
    control, engine = await _private(world, reported=(1, 1, 0))
    if done == 'process':
        await _call(world.rungs, 'process', control.key)
    else:
        pipe = _pipe(await _call(world.rungs, 'open', control.key))
        await _call(world.rungs, 'close', control.key, **pipe)
    await world.exit(engine)
    assert _counts(engine) == (1, 1, 0)


async def test_a_tool_call_without_a_pipe_is_not_counted(world):
    """N2. As the engine itself counts."""
    control, engine = await _private(world)
    call = await _running(world, control, 'tool')
    await world.exit(engine)
    assert _cut((await asyncio.gather(call, return_exceptions=True))[0])
    assert _counts(engine) == (0, 0, 0)


async def test_the_next_engine_of_a_private_run_counts_from_zero(world):
    """N2. Each engine's counts are its own."""
    control, engine = await _private(world)
    call = await _running(world, control)
    await world.exit(engine)
    await asyncio.gather(call, return_exceptions=True)
    await _call(world.rungs, 'process', control.key)
    assert world.engine is not engine and _counts(world.engine) == (0, 0, 0)
    world.engine.shared = False
    await world.exit(world.engine)
    assert _counts(world.engine) == (0, 0, 0)


@pytest.mark.parametrize('kind', ['shared', 'self driven'])
async def test_a_shared_engine_and_a_scan_keep_the_counts_they_reported(world, monkeypatch, kind):
    """N2. A caller of a shared engine has their own counts; a scan's are its engine's."""
    control, engine = await _private(world, reported=(4, 4, 0))
    if kind == 'shared':
        engine.shared = True
    call = await _running(world, control)
    if kind != 'shared':
        monkeypatch.setattr(TaskEngine, 'self_driven', property(lambda self: True), raising=False)
    await world.exit(engine)
    await asyncio.gather(call, return_exceptions=True)
    assert _counts(engine) == (4, 4, 0)


for _name, _test in list(globals().items()):
    if _name.startswith('test_') and inspect.iscoroutinefunction(_test):
        globals()[_name] = on_the_made_up_clock(_test)
