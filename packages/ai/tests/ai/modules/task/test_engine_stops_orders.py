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
One call against every event that can end its engine or its run, at every step of the call, alone and in pairs.

Each round plays one call through a door of the real server while one or two events happen, each at a given step of the
event loop, before the call or during it, or at a given second of its wait. The loop's clock is a made-up one, so a wait
of twenty seconds takes no time and a round is the same each time it is played. What is checked after each round is in
``_Round.check``.
``RR_ENGINE_STOPS_ROUNDS`` plays more pairs than the few the suite does.
"""

import asyncio
import itertools
import os
import random
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from ai.constants import CONST_CHANNEL_DATA_WAIT, CONST_ENGINE_END_WAIT, CONST_MAX_READY_TIME, CONST_STOP_WAIT_TIMEOUT
from ai.modules.task import store_gate, task_control, task_engine, task_server
from ai.modules.task.commands.cmd_data import DataCommands
from ai.modules.task.task_engine import TaskEngine
from ai.modules.task.types import EngineState, TaskError
from rocketride.types.task import TASK_STATE

from . import test_engine_stops as stops
from .test_engine_stops import DOORS, catalog, deployments, engines, rungs, serving, ticking  # noqa: F401
from .test_engine_stops import world as engine_world  # noqa: F401
from .test_resolve_target import _PROMPT_2, ME, TEAM, _call, _caller
from .test_task_engine_sharing import ADDRESS, _pipeline

#: What a call names. The last is the data of a streamed submit, which names the run and the version it is for
HOWS = ['name', 'place', 'version', 'run id', 'run id and version']
#: How often each door plays a pair of events
PAIRS = int(os.environ.get('RR_ENGINE_STOPS_ROUNDS', '20'))
#: When an event happens: so many steps of the event loop after the call begins, or before it
STEPS = [-12, -6, -3, -2, -1, 0, 1, 2, 3, 4, 5, 6, 7, 8, 10, 12, 14, 17, 20, 25]
#: Or so many seconds after it, for what meets a call that waits
SECONDS = [0.04, 0.06, 0.1, 0.2, 0.36, 1.0, 2.96, 3.0, 3.01, 3.04, 3.06, 3.2, 19.0, 21.0]

#: What only the engine, or the server's own code, says: no caller reads it for a request an engine's end cut
#: The pipeline's own error
NODE_ERROR = 'the node threw'

INNER_WORDS = ('belongs to a call', 'endpoint is ending', 'Task is not running', 'Connection closed', '.py')


class _Loop(asyncio.SelectorEventLoop):
    """An event loop on a made-up clock: when only timers are left, the clock is moved to the next one."""

    def __init__(self, now: float) -> None:
        super().__init__()
        self._now = now

    def time(self) -> float:
        """No two reads are of the same instant, as the server's own clock is taken to be."""
        self._now += 1e-6
        return self._now

    def _run_once(self) -> None:
        waiting = [timer.when() for timer in self._scheduled if not timer.cancelled()]
        if not self._ready and waiting:
            self._now = max(self._now, min(waiting))
        super()._run_once()


class _Round:
    """One call, and the events that meet it."""

    def __init__(self, world, loop, door, how) -> None:
        self.world, self.loop, self.door, self.how = world, loop, door, how
        self.happened, self.begun, self.tasks, self.started = [], [], [], []
        self.lives, self.down, self.gone = True, set(), set()

    # -- the events ------------------------------------------------------------------------------------------------

    async def crash(self, after=0.0, how='crash'):
        """The process is gone; how it ended is known ``after`` seconds later."""
        engine, gone = self.world.engine, asyncio.Event()
        if engine not in self.world.process or engine._terminated_called or engine._launch.returncode is not None:
            return False
        self.gone.add(engine)
        self.loop.call_later(after, gone.set)
        await self.world.exit(engine, until=gone, how=how)

    async def slow_crash(self):
        return await self.crash(after=3.0, how='unseen')

    async def stuck_crash(self):
        """The runtime never learns of the exit while the call waits."""
        return await self.crash(after=2 * CONST_ENGINE_END_WAIT, how='unseen')

    async def told_to_end(self):
        """SIGTERM from outside: the process refuses what is new, says so for what runs, and leaves."""
        engine = self.world.engine
        process = self.world.process.get(engine)
        if process is None or engine._terminated_called:
            return False
        process.ending = True
        process.cut_running()
        await asyncio.sleep(0.5)
        return await self.crash()

    async def break_connection(self):
        """The data connection breaks; the engine lives and the next dial reaches it."""
        engine = self.world.engine
        if engine not in self.world.process or engine._terminated_called:
            return False
        self.world.lose(engine)

    async def lose_connection(self):
        """The data connection breaks, and for a while no dial reaches the engine, which lives."""
        engine = self.world.engine
        if await self.break_connection() is False:
            return False
        self.stay_down(engine)

    def stay_down(self, engine):
        self.down.add(engine)
        self.loop.call_later(1.2 * CONST_ENGINE_END_WAIT, self.down.discard, engine)

    async def crash_for_most_of_the_wait(self):
        return await self.crash(after=CONST_ENGINE_END_WAIT - 1, how='unseen')

    async def late_connection_then_cut(self):
        return await self.late_connection(lambda process: process.cut_running())

    async def late_connection_then_refusal(self):
        return await self.late_connection(lambda process: setattr(process, 'ending', True))

    async def late_connection(self, end):
        """The engine's connection comes late, half a second before the wait for it is over; the engine is ending by then.

        Its process cuts or refuses the request, then is gone, and the server learns of the exit only after the call.
        """
        engine = self.world.engine
        process = self.world.process[engine]
        engine._channel_signalled, engine._data_client = True, None
        engine._data_connected.clear()
        end(process)
        await asyncio.sleep(CONST_CHANNEL_DATA_WAIT - 0.5)
        engine._data_client = process
        engine._data_connected.set()
        for _ in range(100):
            if self.world.told:
                break
            await asyncio.sleep(0.01)
        return await self.stuck_crash()

    async def node_fails(self):
        """From now on the pipeline fails each request."""
        subcommand = 'process' if self.door == 'submit' else self.door
        self.world.answers[subcommand] = {'success': False, 'message': NODE_ERROR}

    async def share(self):
        """Another caller's run joins the engine, or is the first on a fresh one: an unpublish of the first leaves it."""
        self.world.rungs.publish(TEAM, 1)
        try:
            await self.world.ts.resolve_target(_caller(), f'{TEAM}/{ADDRESS}', 'task.data')
        except Exception as refused:
            assert {'stop_engine', 'stop_server'} & set(self.begun), refused

    async def idle_stop(self):
        """The engine's own inactivity timer, which looks at a live engine only."""
        if not self.world.engine.is_live:
            return False
        await self.world.engine.stop_task('ttl')

    async def slow_idle_stop(self):
        """The same, of an engine that takes its time to leave."""
        return False if not self.world.engine.is_live else await self.crash(after=3.0, how='idle')

    async def terminate(self):
        await self.world.ts.stop_task(self.control.key)

    async def stop_engine(self):
        """An operator ends the engine, whoever uses it."""
        engine = self.world.engine
        if engine not in self.world.process or self.world.ts.engines.get(engine.engine_key) is not engine:
            return False
        await self.world.ts.stop_engine(engine.engine_key)

    async def unpublish(self):
        await self.world.rungs.unpublish(ME)

    async def publish(self):
        self.world.rungs.publish(ME, 2, pipeline=_pipeline(extra=_PROMPT_2))

    async def move(self):
        """A newer version is published, and another call by name moves the run to it."""
        await self.publish()
        try:
            await self.world.ts.resolve_target(_caller(), ADDRESS, 'task.data')
        except Exception as refused:
            # Being stopped, withdrawn, or the server stops: a call by name is told so
            assert {'terminate', 'stop_engine', 'unpublish', 'stop_server'} & set(self.begun), refused

    async def stop_server(self):
        self.world.ts._restarts_stopped = True

    async def complete(self):
        """The engine's work is done: it says so and leaves with 0."""
        engine = self.world.engine
        if engine not in self.world.process or engine._terminated_called or engine._stop_reason or engine in self.gone:
            return False
        engine._exit_event_seen, engine._status.exitCode = True, 0
        await self.world.exit(engine, 0)
        return engine._status.state == TASK_STATE.COMPLETED.value

    EVENTS = [
        'crash', 'slow_crash', 'stuck_crash', 'told_to_end', 'break_connection', 'idle_stop', 'slow_idle_stop',
        'terminate', 'stop_engine', 'unpublish', 'publish', 'move', 'stop_server', 'complete', 'lose_connection', 'node_fails', 'share',
    ]  # fmt: skip

    async def happen(self, name, at, lead):
        """Let ``name`` happen ``at`` that step of the loop, or second, counted from the call, which begins at ``lead``."""
        await self.steps(lead + at if isinstance(at, int) else lead)
        if isinstance(at, float):
            await asyncio.sleep(at)
        self.begun.append(name)
        if await getattr(self, name)() is False:
            # Another end was first
            self.begun.remove(name)
        else:
            self.happened.append(name)

    # -- one round -------------------------------------------------------------------------------------------------

    @staticmethod
    async def steps(count):
        """Let the event loop make ``count`` steps."""
        for _ in range(count):
            await asyncio.sleep(0)

    async def play(self, events):
        """Play the call while ``events`` (name, when) happen, then one more call once all is quiet."""
        world = self.world
        await _call(world.rungs)
        self.control = world.rungs.control('me')
        self.first = world.engine
        for kept in (world.ran, world.sent, world.told):
            kept.clear()
        world.on_start = lambda engine: self.started.append((engine, self.control.task is engine, list(self.happened)))
        name = world.called_by(self.control, self.how)
        more = {'version': 1} if self.how == 'run id and version' else {}
        lead = max([0, *(-at for _, at in events)])
        self.tasks = [asyncio.ensure_future(self.happen(*event, int(lead))) for event in events]
        await self.steps(int(lead))
        began = self.loop.time()
        try:
            self.answer, self.error = await _call(world.rungs, self.door, name, **more), None
        except Exception as error:
            self.answer, self.error = None, error
        self.took = self.loop.time() - began
        self.ran, self.sent, self.told = list(world.ran), list(world.sent), list(world.told)
        self.made = len(world.made)
        await asyncio.gather(*self.tasks)
        await asyncio.sleep(3 * CONST_ENGINE_END_WAIT)
        world.answers.clear()
        try:
            await _call(world.rungs, self.door, name, **more)
            self.next_error = None
        except Exception as error:
            self.next_error = error
        for control in list(world.ts._task_control.values()):
            await world.ts.remove_task(control.key)
        world.rungs.remove_row(TEAM)
        self.lives = False

    def check(self):
        """What holds in whatever order things happened."""
        error, happened = self.error, set(self.begun)
        asked = happened & {'terminate', 'stop_engine', 'unpublish', 'stop_server', 'publish', 'move'}
        taken = len([subcommand for _, subcommand in self.ran if subcommand != 'release'])

        # E3: no request runs twice, and an answer means it ran once
        assert taken <= 1, 'it ran twice'
        if error is None:
            assert taken == 1, 'answered, and no engine ran it'

        # E1, A1: what an engine answered is what the caller gets
        if 'failed' in self.told:
            assert str(error) == NODE_ERROR, 'the own error of the pipeline was lost'
        if 'done' in self.told:
            assert error is None, 'it was answered, and the caller got an error'
        # E3, A2: the engine said it took nothing, so nothing is told to have run
        if self.told == ['refused'] * len(self.sent) and error is not None:
            assert not getattr(error, 'wire_fields', dict)().get('mayHaveRun'), (
                'it did not run, and the caller is told it may'
            )
        # E5: an engine that lives is not called stopping
        if set(self.begun) <= {'lose_connection', 'break_connection', 'node_fails', 'share', 'publish'}:
            assert 'stopping' not in str(error), 'the engine lives'

        # E4, E6: nor one that somebody stopped, for which there is nothing to wait
        if 'is still stopping' in str(error):
            assert self.took >= CONST_ENGINE_END_WAIT or 'stop_server' in happened, (
                'told to come back, and it was stopped'
            )

        # S1: a call that names version 1 runs on it, or not at all
        if 'version' in self.how:
            assert all(engine.engine_key == self.first.engine_key for engine, _ in self.ran), 'another version ran it'

        # E1, E8: a refusal with a code and without the field ran nothing
        if isinstance(error, TaskError) and not error.wire_fields().get('mayHaveRun'):
            assert taken == 0, 'it ran, and the caller is not told'

        # E1, E2: an end nobody asked for is told with a code, in no inner words
        broken = {'break_connection', 'lose_connection'} & happened
        if error is not None and not asked and 'failed' not in self.told and not broken:
            assert isinstance(error, TaskError), 'an error without a code'
            assert not [words for words in INNER_WORDS if words in str(error)], 'inner words'

        # E5: one limit for the whole call, and no engine after engine
        # (a call that moves its run to a newer version also waits for the stop of the engine it leaves, as before)
        limit = CONST_ENGINE_END_WAIT + (CONST_STOP_WAIT_TIMEOUT if happened & {'publish', 'move'} else 0)
        if happened & {'terminate', 'stop_engine', 'unpublish'}:
            # Nor is the wait for the end of a stop somebody asked for: that has its own limit, as before
            limit += CONST_MAX_READY_TIME
        assert self.took <= limit + 2, 'it waited longer'
        assert self.made <= 3 + ('share' in self.begun), 'engine after engine'

        for engine, its_own, before in self.started:
            # E6: no engine once the server stops
            assert 'stop_server' not in before, 'an engine for a stopping server'
            # E6, S1: none for a run that was taken away, which a call by its id would give it
            if self.how.startswith('run id') and its_own:
                # (one whose work of version 1 was done, and that moved on to version 2, has that one's still to do)
                over = {'terminate', 'unpublish'} | (set() if 'move' in before else {'complete'})
                assert not over & set(before), 'an engine for a run that is over'

        # E4: a call that meets one end nobody asked for is answered, unless an engine may have had it or the end never came
        if self.begun in (['crash'], ['slow_crash'], ['told_to_end'], ['idle_stop'], ['slow_idle_stop']):
            assert error is None or error.wire_fields().get('mayHaveRun'), 'refused after one end'
        # E4: the next call works, unless somebody took the run, the pipe or the server away
        moved_on = 'move' in happened and self.how == 'run id and version'  # and a run moved on is no more on version 1
        if not (asked & {'terminate', 'stop_engine', 'unpublish', 'stop_server'} or 'complete' in happened or moved_on):
            assert self.next_error is None, 'the next call failed'
        # E7: a completed run stays completed
        if self.how.startswith('run id') and self.begun == ['complete']:
            assert getattr(self.next_error, 'code', None) == TaskError.COMPLETED, 'a completed run was started again'


@pytest.fixture
def play(request, monkeypatch):
    """Play one round on a loop of its own."""
    world = request.getfixturevalue('engine_world')
    loops = []
    clock = SimpleNamespace(**{name: getattr(stops.time, name) for name in dir(stops.time) if name[0] != '_'})
    clock.monotonic = clock.time = lambda: loops[-1].time()
    for module in (task_control, task_engine, task_server):
        monkeypatch.setattr(module, 'time', clock)
    start = TaskEngine.start_task

    async def started(self):
        if world.on_start is not None:
            world.on_start(self)
            # An engine takes its time to start: whatever happens meanwhile finds callers waiting for it
            self.state = EngineState.STARTING
            await asyncio.sleep(0.3)
            if self._stop_reason is not None:
                raise RuntimeError('the task was stopped before it started')
        await start(self)

    async def dial(self):
        # An ending engine closed its door; one that lives takes a new connection
        await asyncio.sleep(0.1)
        if self._terminated_called or self not in world.process or self in world.down:
            raise ConnectionError('Connection refused')
        self._dialled = None
        return world.up(self)

    def redial(self, delay=0.0):
        # As the real one does: once, unless the engine is ending
        async def again():
            if self._data_client is None and not self._is_terminating:
                try:
                    self._data_client = await dial(self)
                    self._data_connected.set()
                except ConnectionError:
                    pass

        self._dial_task = asyncio.ensure_future(again())

    async def wait_point(engine):
        await _Round.steps(2)

    def pausing(check):
        # The checks before and after the engine is found ask other services, so other things happen meanwhile
        async def asked(*args, **kwargs):
            await _Round.steps(2)
            result = await check(*args, **kwargs)
            await _Round.steps(1)
            return result

        return asked

    monkeypatch.setattr(store_gate, 'require_access', pausing(store_gate.require_access))
    monkeypatch.setattr(DataCommands, '_require_credit', pausing(DataCommands._require_credit))

    world.on_start, world.wait_point = None, wait_point
    monkeypatch.setattr(TaskEngine, 'start_task', started)
    monkeypatch.setattr(TaskEngine, '_dial', dial)
    monkeypatch.setattr(TaskEngine, '_redial_later', redial)
    monkeypatch.setattr(TaskEngine, '_forward_task_event', AsyncMock())

    def played(door, how, events):
        loops.append(_Loop(loops[-1].time() + 1 if loops else 1000.0))
        loop = loops[-1]
        world.ts._restarts_stopped = False
        world.made.clear()
        world.ran.clear()
        world.sent.clear()
        world.told.clear()
        world.answers.clear()
        world.on_start = None
        world.rungs.publish(ME)
        game = _Round(world, loop, door, how)
        world.game, world.down = game, game.down
        try:
            loop.run_until_complete(asyncio.wait_for(game.play(events), 900))
            try:
                game.check()
            except AssertionError as broken:
                raise AssertionError(
                    f'{door} by {how}, {events}: {broken}; told {game.error!r}, next {game.next_error!r}, '
                    f'ran {[name for _, name in game.ran]}, engines {game.made}, took {game.took:.1f} s'
                ) from None
        finally:
            for task in asyncio.all_tasks(loop):
                task.cancel()
            loop.run_until_complete(asyncio.sleep(0))
            loop.close()
        return game

    return played


#: A submit names no run id with a version
CALLS = [(door, how) for door in DOORS for how in HOWS if (door, how) != ('submit', 'run id and version')]


@pytest.mark.parametrize(('door', 'how'), CALLS)
def test_one_event_at_any_step_of_a_call(play, door, how):
    """E1 to E8, S1: each event, at every other step."""
    for event, at in itertools.product(_Round.EVENTS, STEPS[::2]):
        play(door, how, [(event, at)])


@pytest.mark.parametrize(('door', 'how'), CALLS)
def test_two_events_at_any_steps_of_a_call(play, door, how):
    """E1 to E8, S1: pairs of events, drawn the same way each time."""
    draw = random.Random(f'{door} {how}')
    for _ in range(PAIRS):
        one, other = draw.sample(_Round.EVENTS, 2)
        play(door, how, [(one, draw.choice(STEPS)), (other, draw.choice(STEPS + SECONDS))])


@pytest.mark.parametrize('how', ['name', 'run id'])
@pytest.mark.parametrize('door', DOORS)
def test_waiting_for_a_connection_is_part_of_the_calls_one_wait(play, monkeypatch, door, how):
    """E5. No connection comes: 5 seconds for that, then the rest of the 20 for the engine's end, not 20 more."""
    up = stops._World.up

    def signalled(self, engine):
        starts = engine not in self.process
        process = up(self, engine)
        engine._channel_signalled = True
        if starts and 'crash_for_most_of_the_wait' in self.game.begun:
            # The second engine's connection breaks before the request is on it
            self.lose(engine)
            self.game.stay_down(engine)
            self.game.begun.append('lose_connection')
            self.game.happened.append('lose_connection')
        return process

    monkeypatch.setattr(stops._World, 'up', signalled)
    took = play(door, how, [('lose_connection', -1)]).took
    assert CONST_ENGINE_END_WAIT <= took < CONST_ENGINE_END_WAIT + 1
    # Nor 5 more for the connection of the second engine, when the first one took most of the time to end
    took = play(door, how, [('crash_for_most_of_the_wait', -1)]).took
    assert CONST_ENGINE_END_WAIT <= took < CONST_ENGINE_END_WAIT + 1


@pytest.mark.parametrize('end', ['late_connection_then_cut', 'late_connection_then_refusal'])
@pytest.mark.parametrize('how', ['name', 'run id'])
@pytest.mark.parametrize('door', DOORS)
def test_a_connection_that_came_late_is_part_of_the_calls_one_wait(play, door, how, end):
    """E5. 4.5 s for the connection, then the rest of the 20 for the engine's end: not 24.5, as when only a vain wait counted."""
    game = play(door, how, [(end, -1)])
    assert game.told == (['cut'] if end.endswith('cut') else ['refused'])
    assert CONST_ENGINE_END_WAIT <= game.took < CONST_ENGINE_END_WAIT + 1


@pytest.mark.parametrize('how', ['name', 'run id'])
@pytest.mark.parametrize('door', DOORS)
def test_a_dial_that_holds_the_connection_is_part_of_the_calls_one_wait(play, monkeypatch, door, how):
    """E5. The first engine takes 19 of the 20 s to end; the dial of the next one holds its connection for a minute.

    Before, the call had one second for the connection and then waited for that dial without a limit, and sent: 79 s.
    Now it is let go at 20 s, told to send the request again (the engine lives), and nothing ran. Before this, it was
    told with an uncoded connection error, which the editor's agent counts as a billed call.
    """
    up = stops._World.up

    def dialling(self, engine):
        starts = engine not in self.process
        process = up(self, engine)
        if starts and 'crash_for_most_of_the_wait' in self.game.begun:
            engine._channel_signalled, engine._data_client = True, None
            engine._data_connected.clear()
            # A connection that does not come is what the call meets: its error may be today's
            self.game.begun.append('lose_connection')
            self.game.happened.append('lose_connection')

            async def slow_dial():
                async with engine._data_lock:
                    await asyncio.sleep(3 * CONST_ENGINE_END_WAIT)
                    engine._data_client = process
                    engine._data_connected.set()

            self.game.tasks.append(asyncio.ensure_future(slow_dial()))
        return process

    monkeypatch.setattr(stops._World, 'up', dialling)
    game = play(door, how, [('crash_for_most_of_the_wait', -1)])
    error = game.error
    assert isinstance(error, TaskError) and error.code == TaskError.ENGINE_UNAVAILABLE, repr(error)
    assert str(error) == 'The engine took no connection in time; send the request again'
    assert 'mayHaveRun' not in error.wire_fields()
    assert not game.ran
    assert CONST_ENGINE_END_WAIT <= game.took < CONST_ENGINE_END_WAIT + 1
