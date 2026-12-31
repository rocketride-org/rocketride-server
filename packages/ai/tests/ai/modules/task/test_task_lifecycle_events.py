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

"""The task channel tells every run of a control: a begin when it starts, an end when it ends, a restart in place.

An engine tells its own holders when it starts and stops. The server speaks
for a control wherever the engine cannot: a new control whose start attaches
to an engine already running hears its own ``begin``; a control removed while
its engine goes on serving others (or stops only once the control is gone)
hears its own ``end``; a restart that keeps a running control on its engine is
told as ``restart``. A control's lifecycle events go out one at a time, and an
engine's ``begin`` never reaches a control a restart moved off that engine
after the move's ``end``. A control that keeps no run log has no chapter, so
its copy of an engine's ``begin`` names none.

The fake engines here send no lifecycle events of their own: what a listener
hears is what the server sends.
"""

from __future__ import annotations

import asyncio
from types import MethodType
from unittest.mock import AsyncMock, MagicMock

import pytest
from rocketride import EVENT_TYPE

from ai.modules.task import task_server as task_server_module
from ai.modules.task.commands.cmd_monitor import MonitorCommands
from ai.modules.task.task_engine import TaskEngine
from ai.modules.task.task_server import TaskServer
from ai.modules.task.types import EngineState

from . import test_task_engine_sharing as sharing
from .test_restart_in_place import _restart, _rewired, _task_events, _task_listener
from .test_task_engine_sharing import _account, _copy, _pipeline, _server, _start

# The runtime-model fixtures, under their own names
catalog = sharing.catalog
engines = sharing.engines
clock = sharing.clock

# =============================================================================
# HELPERS
# =============================================================================


def _bodies(listener) -> list:
    """Every ``apaevt_task`` body ``listener`` received, in order."""
    return [call.kwargs['body'] for call in listener.send_event.await_args_list if call.args[0] == 'apaevt_task']


def _second_listener(ts) -> MonitorCommands:
    """Another connection of user-a on every run's task channel, beside the one ``_task_listener`` installed."""
    listener = MonitorCommands.__new__(MonitorCommands)
    listener._task_order = asyncio.Lock()
    listener._server = ts
    listener._monitors = {'*': EVENT_TYPE.TASK}
    listener._account_info = _account('user-a')
    listener.verify_permission = MagicMock()
    listener.send_event = AsyncMock()
    ts._connections[2] = listener
    return listener


async def _engine_says(engine, action: str, **fields) -> None:
    """The engine's own lifecycle event, through the engine's real delivery to its holders."""
    event = engine.build_event(
        'apaevt_task', body={'action': action, 'name': 'x', 'projectId': 'docBrain', **fields}, id=engine.id
    )
    await engine._forward_task_event(EVENT_TYPE.TASK, event)


class _Writer:
    """A run-log writer of one control: its chapter and the events appended to it."""

    def __init__(self, chapter: int) -> None:
        self.last_seq = chapter
        # What it was offered: the same as what it recorded, unless a test says otherwise
        self.last_offered_seq = chapter
        self.chapter_begin_seq = chapter
        self.appended: list = []
        # Open: the forward appends through it without resolving it again
        self.is_live = True

    def append(self, event) -> None:
        self.appended.append(event)


# =============================================================================
# BEGIN: A NEW CONTROL ATTACHING AT ITS START
# =============================================================================


@pytest.mark.asyncio
async def test_a_new_control_attaching_to_a_running_engine_is_told_begun(catalog, engines):
    """Its engine already runs for another control, so that engine's begin never reaches it: the server tells it."""
    # A control running, and a listener of the task channel
    ts = _server()
    first = await _start(ts, _pipeline())
    listener = _task_listener(ts)

    # Another control of the same shape starts: it attaches to the running engine
    second = await _start(ts, _copy())

    # The second control heard its own begin, naming the engine it joined; the barrier is down
    assert second.task is first.task
    assert _task_events(listener) == [('begin', second.key, first.task.engine_key)]
    body = _bodies(listener)[0]
    assert (body['projectId'], body['source'], body['runKind']) == ('docBrainCopy', 'webhook_1', 'dev')
    assert second.restarting is None


@pytest.mark.asyncio
async def test_a_new_control_that_starts_its_engine_is_told_nothing_by_the_server(catalog, engines):
    """The engine it built tells its holders it began: the server adds no begin of its own."""
    ts = _server()
    listener = _task_listener(ts)

    control = await _start(ts, _pipeline())

    assert control.task is not None and _task_events(listener) == []
    assert control.restarting is None


@pytest.mark.asyncio
async def test_a_restart_during_a_start_attachs_begin_waits_so_its_end_comes_after(catalog, engines):
    """The attaching start holds the control's barrier until its begin is told: a restart's end follows it."""
    # A running engine, a listener, and the attaching start's begin held on its way
    ts = _server()
    await _start(ts, _pipeline())
    listener = _task_listener(ts)
    reached, release = asyncio.Event(), asyncio.Event()
    announce = ts._announce_joined

    async def held_begin(joined, engine):
        """The start's begin, held until the test lets it go."""
        reached.set()
        await release.wait()
        await announce(joined, engine)

    ts._announce_joined = held_begin
    calls = [asyncio.ensure_future(_start(ts, _copy()))]
    try:
        # The start registered its control and holds its barrier while the begin is on its way
        await asyncio.wait_for(reached.wait(), 5)
        second = next(control for control in ts._task_control.values() if control.project_id == 'docBrainCopy')
        assert second.restarting is not None

        # A restart that moves it arrives meanwhile and waits on the barrier
        calls.append(asyncio.ensure_future(_restart(ts, second, dict(_rewired(), project_id='docBrainCopy'))))
        for _ in range(5):
            await asyncio.sleep(0)
        assert not calls[1].done() and not second.moved
    finally:
        # The begin goes on, and every call made is joined
        release.set()
        results = await asyncio.wait_for(asyncio.gather(*calls, return_exceptions=True), 5)

    # The begin first, then the move's end; the barrier is down
    assert not [result for result in results if isinstance(result, BaseException)]
    assert [(action, key) for action, key, _ in _task_events(listener)] == [('begin', second.key), ('end', second.key)]
    assert second.restarting is None and second.moved


@pytest.mark.asyncio
async def test_a_start_whose_begin_fails_leaves_no_control_and_no_barrier(catalog, engines):
    """The begin of an attaching start fails: the start fails as a failed start does, its control and hold gone."""
    # A running engine, and a server whose join announcement fails
    ts = _server()
    first = await _start(ts, _pipeline())
    ts._announce_joined = AsyncMock(side_effect=RuntimeError('the channel failed'))

    with pytest.raises(Exception):
        await _start(ts, _copy())

    # Only the first control is left, holding its engine alone
    assert list(ts._task_control.values()) == [first]
    assert first.task.holds == {first.key}


# =============================================================================
# END: A CONTROL REMOVED WHILE ITS RUN GOES ON
# =============================================================================


@pytest.mark.asyncio
async def test_a_control_terminated_while_another_holds_its_engine_is_told_ended(catalog, engines):
    """Terminate releases its hold and the engine runs on for the other: the server tells the control's end."""
    # Two controls of one engine, and a listener
    ts = _server()
    leaving = await _start(ts, _pipeline())
    staying = await _start(ts, _copy())
    listener = _task_listener(ts)

    await ts.stop_task(leaving.key)

    # The leaving control's end, with the stop's reason; the other control runs on, told nothing
    assert _task_events(listener) == [('end', leaving.key, None)]
    body = _bodies(listener)[0]
    assert (body['reason'], body['projectId'], body['runKind']) == ('user', 'docBrain', 'dev')
    assert leaving.key not in ts._task_control and staying.task.is_live and engines == []


@pytest.mark.asyncio
async def test_a_control_expiring_while_another_holds_its_engine_is_told_ended_with_its_reason(catalog, engines):
    """An idle expiry of one holder ends its run alone, saying why."""
    ts = _server()
    leaving = await _start(ts, _pipeline())
    await _start(ts, _copy())
    listener = _task_listener(ts)

    await ts.stop_task(leaving.key, reason='ttl')

    assert [(body['action'], body['controlId'], body['reason']) for body in _bodies(listener)] == [
        ('end', leaving.key, 'ttl')
    ]


@pytest.mark.asyncio
async def test_a_control_removed_with_its_engines_last_hold_is_told_ended_before_it_goes(catalog, engines):
    """A closed connection removes its control first, then the engine stops: the engine's end would reach nobody."""
    ts = _server()
    control = await _start(ts, _pipeline())
    engine = control.task
    listener = _task_listener(ts)

    await ts.remove_task(control.key)

    # The server told the end once, and the engine stopped after
    assert _task_events(listener) == [('end', control.key, None)]
    assert engines == [(engine, 'user')] and control.key not in ts._task_control


@pytest.mark.asyncio
async def test_a_control_stopped_with_its_engine_hears_only_the_engines_end(catalog, engines, monkeypatch):
    """The last hold's terminate stops the engine while the control is registered: the server adds no end."""
    # The engine's stop tells its holders the run ended, as a real one does
    ts = _server()
    control = await _start(ts, _pipeline())
    engine = control.task
    listener = _task_listener(ts)
    stop = TaskEngine.stop_task

    async def stop_telling_the_end(self, reason='user', graceful=False):
        """The stop, then the engine's end to every holder."""
        await stop(self, reason, graceful=graceful)
        await _engine_says(self, 'end', reason=reason)

    monkeypatch.setattr(TaskEngine, 'stop_task', stop_telling_the_end)

    await ts.stop_task(control.key)

    # The engine's end alone, and the control is gone
    assert _task_events(listener) == [('end', control.key, engine.engine_key)]
    assert control.key not in ts._task_control


@pytest.mark.asyncio
async def test_a_control_removed_while_its_engine_tears_down_is_told_ended_once(catalog, engines):
    """The engine is stopping and has not sent its end: the removal tells it, and the engine's later end reaches
    nobody, so the run ends once.
    """
    # Two holders of an engine that has started to stop
    ts = _server()
    leaving = await _start(ts, _pipeline())
    staying = await _start(ts, _copy())
    engine = leaving.task
    listener = _task_listener(ts)
    engine.state = EngineState.STOPPING

    await ts.remove_task(leaving.key)
    await _engine_says(engine, 'end', reason='user')

    # One end for the removed control (the server's), one for the other holder (the engine's)
    assert _task_events(listener) == [('end', leaving.key, None), ('end', staying.key, engine.engine_key)]


@pytest.mark.asyncio
async def test_a_control_whose_engine_already_told_its_end_is_removed_without_a_second(catalog, engines):
    """The engine's end reached the control's listeners first: the removal adds none, whatever the engine's state."""
    ts = _server()
    control = await _start(ts, _pipeline())
    engine = control.task
    listener = _task_listener(ts)

    await _engine_says(engine, 'end', reason='ttl')
    await ts.remove_task(control.key)

    assert _task_events(listener) == [('end', control.key, engine.engine_key)]


@pytest.mark.asyncio
async def test_a_moved_control_removed_is_told_nothing_more(catalog, engines):
    """A restart already told the moved run's end: terminating the control adds no second one."""
    ts = _server()
    control = await _start(ts, _pipeline())
    await _start(ts, _copy())
    listener = _task_listener(ts)
    await _restart(ts, control, _rewired())

    await ts.stop_task(control.key)

    assert [(body['action'], body['reason']) for body in _bodies(listener)] == [('end', 'restart')]


@pytest.mark.asyncio
async def test_two_removals_of_one_control_tell_one_end_and_the_second_is_refused(catalog, engines):
    """A removal finishing while another tells the end: the late one finds nothing to remove, as before."""
    ts = _server()
    control = await _start(ts, _pipeline())
    await _start(ts, _copy())
    listener = _task_listener(ts)

    results = await asyncio.gather(ts.remove_task(control.key), ts.remove_task(control.key), return_exceptions=True)

    assert results[0] is control and type(results[1]).__name__ == 'TaskError'
    assert _task_events(listener) == [('end', control.key, None)]


# =============================================================================
# RESTART: A RESTART THAT KEEPS THE CONTROL ON ITS ENGINE
# =============================================================================


@pytest.mark.asyncio
async def test_a_restart_that_keeps_the_engine_is_told_as_a_restart(catalog, engines):
    """Other prompt instructions run on the same engine under another global key: the run goes on, restarted."""
    ts = _server()
    control = await _start(ts, _pipeline())
    listener = _task_listener(ts)

    await _restart(ts, control, _pipeline(instructions=['Be brief.']))

    assert _task_events(listener) == [('restart', control.key, control.task.engine_key)]
    body = _bodies(listener)[0]
    assert (body['projectId'], body['source'], body['runKind']) == ('docBrain', 'webhook_1', 'dev')


@pytest.mark.asyncio
async def test_a_restart_that_changes_nothing_the_engine_runs_is_told_as_a_restart(catalog, engines):
    """Both keys hold: nothing restarts on the engine, and the listeners still hear the control was restarted."""
    ts = _server()
    control = await _start(ts, _pipeline())
    listener = _task_listener(ts)

    await _restart(ts, control, _pipeline(name='Renamed'))

    assert _task_events(listener) == [('restart', control.key, control.task.engine_key)]


@pytest.mark.asyncio
async def test_a_restart_that_moves_a_control_whose_run_already_ended_tells_no_second_end(catalog, engines, clock):
    """Its engine stopped on its timer and told the end: a restart onto the same spec moves it (the engine is not
    running) and its status says so, but no listener hears that run end again.
    """
    # A control whose engine stopped on its inactivity timer, its end told by the engine
    ts = _server()
    control = await _start(ts, _pipeline(), ttl=3600)
    engine = control.task
    await sharing._idle_out(ts, clock)
    assert control.dormant
    await _engine_says(engine, 'end', reason='ttl')
    listener = _task_listener(ts)
    listener._monitors = {'*': EVENT_TYPE.TASK | EVENT_TYPE.SUMMARY}

    await _restart(ts, control, _pipeline())

    # The status of the moved control went out; no second end did
    sent = [(call.args[0], call.kwargs['body']) for call in listener.send_event.await_args_list]
    assert [name for name, _ in sent] == ['apaevt_status_update']
    assert sent[0][1]['awaitingRequestAfterRestart'] is True


@pytest.mark.asyncio
async def test_a_restart_of_a_control_whose_run_ended_is_told_nothing(catalog, engines):
    """A moved control restarted onto the spec it already waits on: its run ended, so no restart is told."""
    ts = _server()
    control = await _start(ts, _pipeline())
    await _start(ts, _copy())
    await _restart(ts, control, _rewired())
    listener = _task_listener(ts)

    await _restart(ts, control, _rewired())

    assert control.moved and _task_events(listener) == []


# =============================================================================
# ONE LIFECYCLE EVENT AT A TIME
# =============================================================================


@pytest.mark.asyncio
async def test_a_controls_lifecycle_events_reach_every_connection_in_the_order_they_were_sent(
    catalog, engines, monkeypatch
):
    """The second waits for the first's whole fan-out: no connection hears them the other way round."""
    # Hold the inline window long enough that mid-grace assertions never flake under CPU load
    monkeypatch.setattr(task_server_module, 'CONST_EVENT_INLINE_WAIT', 1.0)
    # A control, and two listeners; the first one's first delivery is held
    ts = _server()
    control = await _start(ts, _pipeline())
    first = _task_listener(ts)
    second = _second_listener(ts)
    reached, release = asyncio.Event(), asyncio.Event()

    async def held_once(*args, **kwargs):
        """The first delivery to the first listener, held until the test lets it go."""
        if not reached.is_set():
            reached.set()
            await release.wait()

    first.send_event = AsyncMock(side_effect=held_once)

    # An end goes out and is held at the first listener; a begin is sent meanwhile
    ended = asyncio.ensure_future(ts._task_lifecycle(control, 'end', reason='x'))
    await asyncio.wait_for(reached.wait(), 5)
    began = asyncio.ensure_future(ts._task_lifecycle(control, 'begin'))
    for _ in range(5):
        await asyncio.sleep(0)

    # Nothing of the begin went out while the end was on its way (second already received end without waiting on first)
    assert [body['action'] for body in _bodies(second)] == ['end']
    release.set()
    await asyncio.wait_for(asyncio.gather(ended, began), 5)
    drainers = [s.task for s in ts._delivery_queues().values() if s.task is not None]
    if drainers:
        await asyncio.wait_for(asyncio.gather(*drainers), 5)

    # Both listeners heard the end, then the begin
    assert [body['action'] for body in _bodies(first)] == ['end', 'begin']
    assert [body['action'] for body in _bodies(second)] == ['end', 'begin']


@pytest.mark.asyncio
async def test_a_begin_waiting_behind_a_removals_end_is_dropped(catalog, engines):
    """The control was removed while its begin waited for the end: its listeners never hear it begin again."""
    # Two controls of one engine; the leaving one's end is held at the listener
    ts = _server()
    leaving = await _start(ts, _pipeline())
    await _start(ts, _copy())
    listener = _task_listener(ts)
    reached, release = asyncio.Event(), asyncio.Event()

    async def held_once(*args, **kwargs):
        """The first delivery, held until the test lets it go."""
        if not reached.is_set():
            reached.set()
            await release.wait()

    listener.send_event = AsyncMock(side_effect=held_once)

    # The removal's end is on its way when a begin of the same control is sent
    removed = asyncio.ensure_future(ts.remove_task(leaving.key))
    await asyncio.wait_for(reached.wait(), 5)
    began = asyncio.ensure_future(ts._announce_joined(leaving, leaving.task))
    for _ in range(5):
        await asyncio.sleep(0)
    release.set()
    await asyncio.wait_for(asyncio.gather(removed, began), 5)

    # The end alone reached the listener
    assert [body['action'] for body in _bodies(listener)] == ['end']


@pytest.mark.asyncio
async def test_an_engines_begin_never_reaches_a_control_a_restart_moved_off_meanwhile(catalog, engines):
    """The begin was routed to the control, which a restart then moved: the restart's end is the last word."""
    # A running control on its engine, and a listener
    ts = _server()
    control = await _start(ts, _pipeline())
    engine = control.task
    listener = _task_listener(ts)

    async def moved_meanwhile(key):
        """The run-log lookup the begin awaits after routing: a restart moves the control during it."""
        await _restart(ts, control, _rewired())
        return None

    engine._run_log_for = moved_meanwhile

    # The engine's begin goes out, routed to the control before the move
    began = engine.build_event(
        'apaevt_task', body={'action': 'begin', 'name': 'x', 'projectId': 'docBrain'}, id=engine.id
    )
    await engine._forward_task_event(EVENT_TYPE.TASK, began)

    # The move's end reached the listener; the engine's begin did not follow it
    assert control.moved
    assert [(body['action'], body.get('reason')) for body in _bodies(listener)] == [('end', 'restart')]


@pytest.mark.asyncio
async def test_an_engines_begin_is_not_recorded_for_a_control_a_restart_moved_off_meanwhile(catalog, engines):
    """The control's run log keeps the restart's order: this engine's begin is not appended after the move."""
    # A running control with a run log, moved by a restart while the begin awaits that log
    ts = _server()
    control = await _start(ts, _pipeline())
    engine = control.task
    writer = _Writer(41)

    async def moved_meanwhile(key):
        """The run-log lookup the begin awaits after routing: a restart moves the control during it."""
        await _restart(ts, control, _rewired())
        return writer

    engine._run_log_for = moved_meanwhile

    began = engine.build_event(
        'apaevt_task', body={'action': 'begin', 'name': 'x', 'projectId': 'docBrain', 'beginSeq': 41}, id=engine.id
    )
    await engine._forward_task_event(EVENT_TYPE.TASK, began)

    # Nothing of this engine's lifecycle reached the moved control's log
    assert control.moved and writer.appended == []


# =============================================================================
# THE CHAPTER OF A CONTROL THAT KEEPS NO RUN LOG
# =============================================================================


@pytest.mark.asyncio
async def test_an_unlogged_holders_begin_names_no_other_holders_chapter(catalog, engines):
    """Each logged holder's begin carries its own chapter; one that keeps no run log carries none."""
    # Two controls of one engine: the first keeps a run log, the second none
    ts = _server()
    logged = await _start(ts, _pipeline())
    unlogged = await _start(ts, _copy())
    engine = logged.task
    writers = {logged.key: _Writer(41)}

    async def run_log_for(key):
        """The first control's writer; none for the second."""
        return writers.get(key)

    engine._run_log_for = run_log_for
    ts.broadcast_task_event = AsyncMock()

    # The engine's begin, carrying the first holder's chapter as the engine stamps it
    began = engine.build_event(
        'apaevt_task', body={'action': 'begin', 'name': 'x', 'projectId': 'docBrain', 'beginSeq': 41}, id=engine.id
    )
    await engine._forward_task_event(EVENT_TYPE.TASK, began)

    # The logged holder's copy names its chapter; the unlogged one's names none
    sent = {call.kwargs['key']: call.kwargs['event']['body'] for call in ts.broadcast_task_event.await_args_list}
    assert sent[logged.key]['beginSeq'] == 41
    assert 'beginSeq' not in sent[unlogged.key]


# =============================================================================
# A SUBSCRIBER THAT NEVER ANSWERS
# =============================================================================


async def _never(*args, **kwargs) -> None:
    """A send that never completes: a client that stopped reading its socket."""
    await asyncio.Event().wait()


@pytest.mark.asyncio
@pytest.mark.full
async def test_a_subscriber_that_never_answers_holds_back_no_removal_and_no_next_event(catalog, engines, monkeypatch):
    """The ttl pass's stop and the next control's event go through within the deadline; the others still hear them."""
    # Two controls of one engine; a hung subscriber of the task channel and the dashboard, and a healthy one
    monkeypatch.setattr(task_server_module, 'CONST_EVENT_SEND_TIMEOUT', 0.05)
    ts = _server()
    leaving = await _start(ts, _pipeline())
    staying = await _start(ts, _copy())
    hung = _task_listener(ts)
    hung._monitors = {'*': EVENT_TYPE.TASK | EVENT_TYPE.DASHBOARD}
    hung._is_platform_operator = lambda: True  # the dashboard stream is an operator's
    hung.send_event = AsyncMock(side_effect=_never)
    healthy = _second_listener(ts)
    ts.broadcast_server_event = MethodType(TaskServer.broadcast_server_event, ts)

    # The idle expiry's stop (its end, then the dashboard's task_removed) and the other control's next event
    await asyncio.wait_for(ts.stop_task(leaving.key, reason='ttl'), 2)
    await asyncio.wait_for(ts._task_lifecycle(staying, 'restart'), 2)

    # Both went out to the healthy subscriber immediately without waiting for the hung subscriber;
    # the hung one's background drainer times out and logs each dropped event
    assert _task_events(healthy) == [('end', leaving.key, None), ('restart', staying.key, None)]
    assert leaving.key not in ts._task_control
    drainers = [s.task for s in ts._delivery_queues().values() if s.task is not None]
    if drainers:
        await asyncio.wait_for(asyncio.gather(*drainers), 2)
    dropped = [call.args[0] for call in ts.debug_message.call_args_list if str(call.args[0]).startswith('Dropped')]
    assert len(dropped) == 3 and all('connection 1' in line for line in dropped)


@pytest.mark.asyncio
@pytest.mark.full
async def test_a_server_event_goes_on_past_a_connection_that_never_answers(monkeypatch):
    """The broadcast drops the event for the hung connection, logs it, and reaches the next one."""
    monkeypatch.setattr(task_server_module, 'CONST_EVENT_SEND_TIMEOUT', 0.05)
    ts = _server()
    hung, healthy = MagicMock(), MagicMock()
    hung.send_server_event = AsyncMock(side_effect=_never)
    healthy.send_server_event = AsyncMock()
    ts._connections = {7: hung, 8: healthy}
    event = {'event': 'apaevt_dashboard', 'body': {}}

    await asyncio.wait_for(TaskServer.broadcast_server_event(ts, EVENT_TYPE.DASHBOARD, event), 2)

    healthy.send_server_event.assert_awaited_once()
    drainers = [s.task for s in ts._delivery_queues().values() if s.task is not None]
    if drainers:
        await asyncio.wait_for(asyncio.gather(*drainers), 2)
    assert any('connection 7' in str(call.args[0]) for call in ts.debug_message.call_args_list)


@pytest.mark.asyncio
async def test_slow_subscriber_does_not_stall_healthy_subscribers_or_terminate(catalog, engines, monkeypatch):
    """R14-C07-04-b1: one stalled subscriber must not hold back healthy subscribers or stop_task()."""
    import time as _time

    monkeypatch.setattr(task_server_module, 'CONST_EVENT_SEND_TIMEOUT', 2.0)
    monkeypatch.setattr(task_server_module, 'CONST_EVENT_INLINE_WAIT', 0.01)
    ts = _server()
    control = await _start(ts, _pipeline())
    hung = _task_listener(ts)
    hung._monitors = {'*': EVENT_TYPE.FLOW | EVENT_TYPE.TASK}
    hung.send_event = AsyncMock(side_effect=_never)
    healthy = _second_listener(ts)
    healthy._monitors = {'*': EVENT_TYPE.FLOW | EVENT_TYPE.TASK}

    t0 = _time.monotonic()
    for i in range(40):
        await ts.broadcast_task_event(EVENT_TYPE.FLOW, control.key, {'event': 'apaevt_flow', 'body': {'seq': i}})
    await ts.stop_task(control.key, reason='user')
    elapsed = _time.monotonic() - t0

    # Must complete well under one CONST_EVENT_SEND_TIMEOUT (2.0s)
    assert elapsed < 0.5, f'Slow subscriber stalled fan-out/terminate: {elapsed:.3f}s'
    flow_seqs = [
        call.kwargs['body']['seq'] for call in healthy.send_event.await_args_list if call.args[0] == 'apaevt_flow'
    ]
    assert flow_seqs == list(range(40))
    assert _task_events(healthy) == [('end', control.key, None)]
    ts._cancel_conn_delivery(1)


@pytest.mark.asyncio
async def test_slow_subscriber_bounded_queue_preserves_lifecycle_order(catalog, engines, monkeypatch):
    """R14-C07-04-b1: per-connection queue stays bounded and preserves EVENT_TYPE.TASK events over flow overflow."""
    monkeypatch.setattr(task_server_module, 'CONST_EVENT_SEND_TIMEOUT', 2.0)
    monkeypatch.setattr(task_server_module, 'CONST_EVENT_INLINE_WAIT', 0.005)
    monkeypatch.setattr(task_server_module, 'CONST_EVENT_QUEUE_MAX', 4)
    ts = _server()
    control = await _start(ts, _pipeline())
    slow = _task_listener(ts)
    slow._monitors = {'*': EVENT_TYPE.FLOW | EVENT_TYPE.TASK}

    gate = asyncio.Event()
    first_entered = asyncio.Event()
    received = []

    async def gated_send(evt_name, id='', body=None):
        if not first_entered.is_set():
            first_entered.set()
            await gate.wait()
        received.append((evt_name, body))

    slow.send_event = AsyncMock(side_effect=gated_send)

    # First flow blocks inside gated_send; next 10 flows overflow the 4-item queue; then lifecycle end arrives
    await ts.broadcast_task_event(EVENT_TYPE.FLOW, control.key, {'event': 'apaevt_flow', 'body': {'seq': 0}})
    await asyncio.wait_for(first_entered.wait(), 2)
    for i in range(1, 11):
        await ts.broadcast_task_event(EVENT_TYPE.FLOW, control.key, {'event': 'apaevt_flow', 'body': {'seq': i}})
    await ts.broadcast_task_event(
        EVENT_TYPE.TASK, control.key, {'event': 'apaevt_task', 'body': {'action': 'end', 'reason': 'user'}}
    )

    state = ts._delivery_queues()[1]
    assert len(state.queue) <= 4
    gate.set()
    await asyncio.wait_for(state.task, 2)

    # Lifecycle end survived overflow and arrived after earlier events in FIFO order
    assert received[-1][0] == 'apaevt_task'
    assert received[-1][1]['action'] == 'end'
    assert len(received) <= 5  # 1 in-flight + at most 4 queued


@pytest.mark.asyncio
async def test_queued_slow_subscriber_events_recheck_session_epoch_and_permissions_at_dequeue(
    catalog, engines, monkeypatch
):
    """R14-C07-04-b1 (B31/R314): queued events drop on _session_epoch change or mid-session permission revoke."""
    monkeypatch.setattr(task_server_module, 'CONST_EVENT_SEND_TIMEOUT', 2.0)
    monkeypatch.setattr(task_server_module, 'CONST_EVENT_INLINE_WAIT', 0.005)
    ts = _server()
    control = await _start(ts, _pipeline())

    # --- Case 1: _session_epoch changes (logout / re-auth) while event is queued ---
    slow_a = _task_listener(ts)
    slow_a._session_epoch = 1
    slow_a._monitors = {'*': EVENT_TYPE.FLOW | EVENT_TYPE.DASHBOARD}
    slow_a._is_platform_operator = lambda: True

    gate_a, entered_a = asyncio.Event(), asyncio.Event()
    delivered_a = []

    async def gated_a(evt_name, id='', body=None):
        if not entered_a.is_set():
            entered_a.set()
            await gate_a.wait()
        delivered_a.append((evt_name, body))

    slow_a.send_event = AsyncMock(side_effect=gated_a)
    await ts.broadcast_task_event(EVENT_TYPE.FLOW, control.key, {'event': 'apaevt_flow', 'body': {'n': 1}})
    await asyncio.wait_for(entered_a.wait(), 2)
    await ts.broadcast_task_event(EVENT_TYPE.FLOW, control.key, {'event': 'apaevt_flow', 'body': {'n': 2}})
    # Simulate session change (bump _session_epoch) BEFORE event 2 dequeues
    slow_a._session_epoch = 2
    gate_a.set()
    await asyncio.wait_for(ts._delivery_queues()[1].task, 2)
    assert delivered_a == [('apaevt_flow', {'n': 1})]

    # --- Case 2: permission revoked in-place (same _session_epoch, like _refresh_identity) ---
    slow_b = _second_listener(ts)
    slow_b._session_epoch = 5
    slow_b._monitors = {'*': EVENT_TYPE.FLOW | EVENT_TYPE.OPS}
    is_op = [True]
    slow_b._is_platform_operator = lambda: is_op[0]

    gate_b, entered_b = asyncio.Event(), asyncio.Event()
    delivered_b = []

    async def gated_b(evt_name, id='', body=None):
        if not entered_b.is_set():
            entered_b.set()
            await gate_b.wait()
        delivered_b.append((evt_name, body))

    slow_b.send_event = AsyncMock(side_effect=gated_b)
    await ts.broadcast_task_event(EVENT_TYPE.FLOW, control.key, {'event': 'apaevt_flow', 'body': {'n': 1}})
    await asyncio.wait_for(entered_b.wait(), 2)
    # Queue a task event AND an OPS server event while permissions are still valid
    await ts.broadcast_task_event(EVENT_TYPE.FLOW, control.key, {'event': 'apaevt_flow', 'body': {'n': 2}})
    await TaskServer.broadcast_server_event(ts, EVENT_TYPE.OPS, {'event': 'apaevt_ops', 'body': {'secret': True}})
    # Revoke permissions in-place without changing _session_epoch (simulating _refresh_identity)
    slow_b.verify_permission = MagicMock(side_effect=PermissionError('revoked'))
    is_op[0] = False
    gate_b.set()
    await asyncio.wait_for(ts._delivery_queues()[2].task, 2)
    # Neither the queued flow nor the queued OPS event is delivered after permission revoke
    assert delivered_b == [('apaevt_flow', {'n': 1})]


@pytest.mark.asyncio
async def test_wedged_transport_is_disconnected_on_send_timeout(monkeypatch):
    """R14-C07-04-b1: a real transport that times out on send is aborted and its backlog cleared."""
    monkeypatch.setattr(task_server_module, 'CONST_EVENT_SEND_TIMEOUT', 0.05)
    monkeypatch.setattr(task_server_module, 'CONST_EVENT_INLINE_WAIT', 0.005)
    ts = _server()
    conn = _task_listener(ts)
    conn._monitors = {'*': EVENT_TYPE.DASHBOARD}
    conn._is_platform_operator = lambda: True
    conn.send_event = AsyncMock(side_effect=_never)
    fake_transport = MagicMock()
    conn._transport = fake_transport

    await TaskServer.broadcast_server_event(ts, EVENT_TYPE.DASHBOARD, {'event': 'apaevt_dashboard', 'body': {'n': 1}})
    await TaskServer.broadcast_server_event(ts, EVENT_TYPE.DASHBOARD, {'event': 'apaevt_dashboard', 'body': {'n': 2}})
    drainer = ts._delivery_queues()[1].task
    await asyncio.wait_for(drainer, 2)

    fake_transport.abort.assert_called_once()
    assert 1 not in ts._delivery_queues()


@pytest.mark.asyncio
@pytest.mark.parametrize('by', ['project', 'token'])
async def test_non_wildcard_slow_subscriber_receives_queued_end_after_forget_control(catalog, engines, monkeypatch, by):
    """R14-C07-04-b1: a subscriber by project key or by token still receives queued lifecycle end after remove_task strips its key."""
    from ai.modules.task.commands.cmd_monitor import control_key, owner_key

    monkeypatch.setattr(task_server_module, 'CONST_EVENT_SEND_TIMEOUT', 2.0)
    monkeypatch.setattr(task_server_module, 'CONST_EVENT_INLINE_WAIT', 0.005)
    ts = _server()
    control = await _start(ts, _pipeline())
    project_key = owner_key(
        control.run_kind, control.owner_id, control.project_id, control.source, control.pinned_version
    )
    sub_key = project_key if by == 'project' else control_key(control)
    slow = _task_listener(ts)
    slow._session_epoch = 1
    slow._monitors = {sub_key: EVENT_TYPE.FLOW | EVENT_TYPE.TASK}

    gate, entered = asyncio.Event(), asyncio.Event()
    received = []

    async def gated(evt_name, id='', body=None):
        if not entered.is_set():
            entered.set()
            await gate.wait()
        received.append((evt_name, body))

    slow.send_event = AsyncMock(side_effect=gated)

    await ts.broadcast_task_event(EVENT_TYPE.FLOW, control.key, {'event': 'apaevt_flow', 'body': {'n': 1}})
    await asyncio.wait_for(entered.wait(), 2)
    # remove_task announces end (queued behind flow) and immediately calls _forget_control (stripping sub_key)
    await ts.remove_task(control.key, reason='user')
    assert sub_key not in slow._monitors
    assert control.key not in ts._task_control

    gate.set()
    await asyncio.wait_for(ts._delivery_queues()[1].task, 2)
    assert [name for name, _ in received] == ['apaevt_flow', 'apaevt_task']
    assert received[1][1]['action'] == 'end'


@pytest.mark.asyncio
async def test_forgotten_sub_delivery_refused_while_the_run_is_still_registered(catalog, engines):
    """A forgotten-subscription delivery is allowed only once the run left the registry, not while it still answers to its key."""
    ts = _server()
    control = await _start(ts, _pipeline())
    listener = _task_listener(ts)
    listener._session_epoch = 1
    listener._monitors = {'*': EVENT_TYPE.DASHBOARD}
    event = {'event': 'apaevt_task', 'body': {'action': 'running'}}

    await listener._deliver_task_event(EVENT_TYPE.TASK, control.key, event, control=control, allow_forgotten_sub=True)
    listener.send_event.assert_not_awaited()

    ts._forget_control(control)
    assert ts._task_control.get(control.key) is not control
    await listener._deliver_task_event(EVENT_TYPE.TASK, control.key, event, control=control, allow_forgotten_sub=True)
    listener.send_event.assert_awaited_once()


@pytest.mark.asyncio
async def test_non_wildcard_forgotten_sub_respects_bitmask_and_mixed_wildcards(catalog, engines, monkeypatch):
    """R14-C07-04-b1: FLOW-only subscriber does not receive forgotten TASK end; project_key:TASK + *:DASHBOARD does."""
    from ai.modules.task.commands.cmd_monitor import owner_key

    monkeypatch.setattr(task_server_module, 'CONST_EVENT_SEND_TIMEOUT', 2.0)
    monkeypatch.setattr(task_server_module, 'CONST_EVENT_INLINE_WAIT', 0.005)
    ts = _server()
    control = await _start(ts, _pipeline())
    project_key = owner_key(
        control.run_kind, control.owner_id, control.project_id, control.source, control.pinned_version
    )

    # conn 1: subscribed ONLY to FLOW on project_key (NOT TASK) -> must NOT receive end
    flow_only = _task_listener(ts)
    flow_only._session_epoch = 1
    flow_only._monitors = {project_key: EVENT_TYPE.FLOW}
    gate1, entered1 = asyncio.Event(), asyncio.Event()
    got1 = []

    async def gated1(evt_name, id='', body=None):
        if not entered1.is_set():
            entered1.set()
            await gate1.wait()
        got1.append((evt_name, body))

    flow_only.send_event = AsyncMock(side_effect=gated1)

    # conn 2: subscribed to project_key: FLOW|TASK AND *: DASHBOARD -> MUST receive end after _forget_control
    mixed = _second_listener(ts)
    mixed._session_epoch = 1
    mixed._monitors = {project_key: EVENT_TYPE.FLOW | EVENT_TYPE.TASK, '*': EVENT_TYPE.DASHBOARD}
    gate2, entered2 = asyncio.Event(), asyncio.Event()
    got2 = []

    async def gated2(evt_name, id='', body=None):
        if not entered2.is_set():
            entered2.set()
            await gate2.wait()
        got2.append((evt_name, body))

    mixed.send_event = AsyncMock(side_effect=gated2)

    await ts.broadcast_task_event(EVENT_TYPE.FLOW, control.key, {'event': 'apaevt_flow', 'body': {'n': 1}})
    await asyncio.wait_for(asyncio.gather(entered1.wait(), entered2.wait()), 2)
    await ts.remove_task(control.key, reason='user')

    gate1.set()
    gate2.set()
    drainers = [s.task for s in ts._delivery_queues().values() if s.task is not None]
    if drainers:
        await asyncio.wait_for(asyncio.gather(*drainers), 2)

    assert [name for name, _ in got1] == ['apaevt_flow']
    assert [name for name, _ in got2] == ['apaevt_flow', 'apaevt_task']
    assert got2[1][1]['action'] == 'end'


@pytest.mark.asyncio
async def test_session_transition_blocks_queued_delivery(catalog, engines, monkeypatch):
    """R14-C07-04-b1: events are neither enqueued nor dequeued while _session_transition is active."""
    monkeypatch.setattr(task_server_module, 'CONST_EVENT_SEND_TIMEOUT', 2.0)
    monkeypatch.setattr(task_server_module, 'CONST_EVENT_INLINE_WAIT', 0.005)
    ts = _server()
    control = await _start(ts, _pipeline())
    slow = _task_listener(ts)
    slow._session_epoch = 1
    slow._monitors = {'*': EVENT_TYPE.FLOW}

    gate, entered = asyncio.Event(), asyncio.Event()
    received = []

    async def gated(evt_name, id='', body=None):
        if not entered.is_set():
            entered.set()
            await gate.wait()
        received.append(body)

    slow.send_event = AsyncMock(side_effect=gated)
    await ts.broadcast_task_event(EVENT_TYPE.FLOW, control.key, {'event': 'apaevt_flow', 'body': {'n': 1}})
    await asyncio.wait_for(entered.wait(), 2)
    await ts.broadcast_task_event(EVENT_TYPE.FLOW, control.key, {'event': 'apaevt_flow', 'body': {'n': 2}})
    # Mark session in transition before event 2 dequeues
    slow._session_transition = True
    gate.set()
    await asyncio.wait_for(ts._delivery_queues()[1].task, 2)
    assert received == [{'n': 1}]


# =============================================================================
# THE RUNNING SNAPSHOT IN A CONNECTION'S LIFECYCLE ORDER (R222 d)
# =============================================================================


async def _subscribe_running(listener) -> None:
    """The catch-up a client gets when it turns the task channel on: the ``running`` snapshot."""
    await listener._send_updates(None, EVENT_TYPE(0), EVENT_TYPE.TASK)


def _running_rows(listener) -> list:
    """The control ids of the last ``running`` snapshot ``listener`` was sent."""
    sent = [
        (call.kwargs.get('event') or call.args[0], call.kwargs['body']) for call in listener.send_event.await_args_list
    ]
    snapshots = [body for name, body in sent if name == 'apaevt_task' and body['action'] == 'running']
    return [row['controlId'] for row in snapshots[-1]['tasks']]


@pytest.mark.asyncio
async def test_a_snapshot_leaves_out_a_run_whose_end_already_went_out(catalog, engines):
    """The control is still registered and its status still reads running, but its listeners heard it end."""
    # Two running controls; the first is told ended (a removal that has not unregistered it yet)
    ts = _server()
    ended = await _start(ts, _pipeline())
    running = await _start(ts, _copy())
    _task_listener(ts)
    await ts._announce_ended(ended, 'user')

    # A connection subscribing now is sent the one still running
    late = _second_listener(ts)
    late._monitors = {}
    await _subscribe_running(late)

    assert _running_rows(late) == [running.key]


@pytest.mark.asyncio
async def test_an_end_sent_while_a_snapshot_goes_out_reaches_the_connection_after_it(catalog, engines):
    """The snapshot lists the run, and the end that went out meanwhile follows it, so the client applies the end last."""
    # A running control and a subscribing connection whose snapshot delivery is held
    ts = _server()
    control = await _start(ts, _pipeline())
    listener = _task_listener(ts)
    delivered, reached, release = [], asyncio.Event(), asyncio.Event()

    async def held_first(event, id='', body=None):
        """Every delivery, recorded when it completes; the first (the snapshot) held until the test lets it go."""
        if not reached.is_set():
            reached.set()
            await release.wait()
        delivered.append(body['action'])

    listener.send_event = AsyncMock(side_effect=held_first)

    # The snapshot is being sent when the control's end goes out
    snapshot = asyncio.ensure_future(_subscribe_running(listener))
    await asyncio.wait_for(reached.wait(), 5)
    ended = asyncio.ensure_future(ts._announce_ended(control, 'user'))
    for _ in range(5):
        await asyncio.sleep(0)
    release.set()
    await asyncio.wait_for(asyncio.gather(snapshot, ended), 5)
    drainers = [s.task for s in ts._delivery_queues().values() if s.task is not None]
    if drainers:
        await asyncio.wait_for(asyncio.gather(*drainers), 5)

    # The snapshot first, then the end
    assert delivered == ['running', 'end']


# =============================================================================
# A RUN ENDS WHERE IT BEGAN
# =============================================================================


async def _dormant_after_a_run(ts, clock):
    """A control whose engine's run its listeners heard begin, then stopped on its timer without its end told yet."""
    control = await _start(ts, _pipeline(), ttl=3600)
    first = control.task
    await _engine_says(first, 'begin')
    await sharing._idle_out(ts, clock)
    assert control.dormant and control.run_engine is first and not control.run_ended
    return control, first


@pytest.mark.asyncio
async def test_a_successors_begin_tells_the_run_before_it_ended_first(catalog, engines, clock):
    """The control's next request started a successor before the old run's end reached it: that end goes out first."""
    ts = _server()
    control, first = await _dormant_after_a_run(ts, clock)
    listener = _task_listener(ts)

    second = await ts.ensure_engine(control)
    await _engine_says(second, 'begin')

    # The old run's end, then the new run's begin
    assert second is not first
    assert [(action, key) for action, key, _ in _task_events(listener)] == [
        ('end', control.key),
        ('begin', control.key),
    ]
    assert control.run_engine is second and not control.run_ended


@pytest.mark.asyncio
async def test_an_end_routed_before_the_hold_moved_still_reaches_the_control(catalog, engines, clock):
    """The old engine routed its end while the control held it; a request moved the hold meanwhile: the end arrives."""
    ts = _server()
    control, first = await _dormant_after_a_run(ts, clock)
    listener = _task_listener(ts)
    successors = []

    async def moved_meanwhile(key):
        """The run-log lookup the end awaits after routing: the control's next request moves its hold meanwhile."""
        successors.append(await ts.ensure_engine(control))
        return None

    first._run_log_for = moved_meanwhile
    await _engine_says(first, 'end', reason='ttl')
    await _engine_says(successors[0], 'begin')

    # Each run told once, in order: the old one's end (the engine's own), then the new one's begin
    assert [(action, key) for action, key, _ in _task_events(listener)] == [
        ('end', control.key),
        ('begin', control.key),
    ]
    assert _bodies(listener)[0]['reason'] == 'ttl'


@pytest.mark.asyncio
async def test_a_control_a_restart_moved_gets_no_end_from_the_engine_it_left(catalog, engines):
    """The restart told the control's end; the engine it left ending later tells it nothing more."""
    ts = _server()
    control = await _start(ts, _pipeline())
    await _start(ts, _copy())
    first = control.task
    await _engine_says(first, 'begin')
    listener = _task_listener(ts)

    await _restart(ts, control, _rewired())
    await _engine_says(first, 'end', reason='user')

    assert [(body['action'], body['controlId'], body.get('reason')) for body in _bodies(listener)][0] == (
        'end',
        control.key,
        'restart',
    )
    assert [body['controlId'] for body in _bodies(listener)].count(control.key) == 1


@pytest.mark.asyncio
async def test_a_lifecycle_event_queued_behind_a_snapshot_is_judged_by_the_session_it_meets(catalog, engines):
    """The connection signed in as another account while the end waited behind its snapshot: the end is not sent."""
    # A running control, and a subscribing connection whose snapshot delivery is held
    ts = _server()
    control = await _start(ts, _pipeline())
    listener = _task_listener(ts)
    reached, release = asyncio.Event(), asyncio.Event()

    async def held_first(event, id='', body=None):
        """Every delivery; the first (the snapshot) held until the test lets it go."""
        if not reached.is_set():
            reached.set()
            await release.wait()

    listener.send_event = AsyncMock(side_effect=held_first)

    # The end waits behind the snapshot, and the connection's session changes meanwhile
    snapshot = asyncio.ensure_future(_subscribe_running(listener))
    await asyncio.wait_for(reached.wait(), 5)
    ended = asyncio.ensure_future(ts._announce_ended(control, 'user'))
    for _ in range(5):
        await asyncio.sleep(0)
    listener._account_info = _account('user-b')
    release.set()
    await asyncio.wait_for(asyncio.gather(snapshot, ended), 5)

    # Only the snapshot reached it: user-b may not monitor user-a's run
    sent = [
        (call.kwargs.get('event') or call.args[0], (call.kwargs.get('body') or {}).get('action'))
        for call in listener.send_event.await_args_list
    ]
    assert sent == [('apaevt_task', 'running')]


@pytest.mark.asyncio
async def test_a_snapshot_queued_behind_the_connections_order_is_judged_by_the_credential_it_meets(catalog, engines):
    """The credential lost task.monitor while the snapshot waited for the connection's order: no snapshot is sent."""
    # A running control, and a connection whose lifecycle order is held while it subscribes
    ts = _server()
    await _start(ts, _pipeline())
    listener = _task_listener(ts)
    await listener._task_order.acquire()
    try:
        subscribing = asyncio.ensure_future(_subscribe_running(listener))
        for _ in range(5):
            await asyncio.sleep(0)

        # A re-authentication meanwhile: the new credential may not monitor
        listener.verify_permission = MagicMock(side_effect=PermissionError("Permission 'task.monitor' denied"))
    finally:
        listener._task_order.release()
    await asyncio.wait_for(subscribing, 5)

    listener.send_event.assert_not_awaited()


# =============================================================================
# THE NUMBER OF AN EVENT BUILT BEFORE ITS CONTINUUM WAS OPENED
# =============================================================================


@pytest.mark.asyncio
async def test_an_event_built_before_its_continuum_opened_is_numbered_after_what_it_recorded(catalog, engines):
    """A new engine counts from 1: the first event it builds for a restored stream takes the stream's next seq."""
    # A control whose continuum already holds 5000 events, found only when the event is forwarded
    ts = _server()
    control = await _start(ts, _pipeline())
    engine = control.task
    writer = _Writer(5000)

    async def run_log_for(key):
        """The control's restored continuum."""
        return writer

    engine._run_log_for = run_log_for
    ts.broadcast_task_event = AsyncMock()

    # The engine builds its event (and numbers it) before the continuum is known
    began = engine.build_event(
        'apaevt_task', body={'action': 'begin', 'name': 'x', 'projectId': 'docBrain'}, id=engine.id
    )
    assert began['body']['logSeq'] <= 5000
    await engine._forward_task_event(EVENT_TYPE.TASK, began)

    # Recorded and delivered above everything the continuum holds, never inside it
    assert [event['body']['logSeq'] for event in writer.appended] == [5001]
    sent = [call.kwargs['event']['body']['logSeq'] for call in ts.broadcast_task_event.await_args_list]
    assert sent == [5001]
    # And the engine's next event follows it
    following = engine.build_event('apaevt_task', body={'action': 'x'}, id=engine.id)
    assert following['body']['logSeq'] == 5002


@pytest.mark.asyncio
async def test_an_event_numbered_above_its_continuum_keeps_its_number(catalog, engines):
    """The stamp stays idempotent where it may: an event already above what the continuum recorded is not renumbered."""
    ts = _server()
    control = await _start(ts, _pipeline())
    engine = control.task
    writer = _Writer(3)

    async def run_log_for(key):
        """The control's continuum, three events long."""
        return writer

    engine._run_log_for = run_log_for
    ts.broadcast_task_event = AsyncMock()
    engine.raise_log_seq_floor(40)

    began = engine.build_event(
        'apaevt_task', body={'action': 'begin', 'name': 'x', 'projectId': 'docBrain'}, id=engine.id
    )
    built_as = began['body']['logSeq']
    await engine._forward_task_event(EVENT_TYPE.TASK, began)

    assert built_as >= 40
    assert [event['body']['logSeq'] for event in writer.appended] == [built_as]


@pytest.mark.asyncio
async def test_an_event_is_numbered_above_what_its_continuum_was_offered_not_only_recorded(catalog, engines):
    """A status the writer sampled away was still delivered under its seq: the next event is numbered above it."""
    ts = _server()
    control = await _start(ts, _pipeline())
    engine = control.task
    writer = _Writer(3)
    writer.last_offered_seq = 9

    async def run_log_for(key):
        """The control's continuum: three events recorded, nine offered."""
        return writer

    engine._run_log_for = run_log_for
    ts.broadcast_task_event = AsyncMock()

    began = engine.build_event(
        'apaevt_task', body={'action': 'begin', 'name': 'x', 'projectId': 'docBrain'}, id=engine.id
    )
    await engine._forward_task_event(EVENT_TYPE.TASK, began)
    assert [event['body']['logSeq'] for event in writer.appended] == [10]


@pytest.mark.asyncio
async def test_a_traces_identity_in_the_analytics_is_the_seq_its_begin_was_delivered_under(catalog, engines):
    """A flow begin numbered again on delivery: the analytics keep the seq that was recorded and sent, never the one it was built with."""
    ts = _server()
    control = await _start(ts, _pipeline(), args=['--isolated'])
    engine = control.task
    writer = _Writer(5000)

    async def run_log_for(key):
        """The control's restored continuum."""
        return writer

    engine._run_log_for = run_log_for
    # What the analytics hold when the flow is first broadcast: a send that
    # stalls there must not let a status go out without this trace
    seen_at_broadcast = []

    async def broadcast(**kwargs):
        seen_at_broadcast.append(dict(engine._an_open_by_pipe.get(7) or {}))

    ts.broadcast_task_event = AsyncMock(side_effect=broadcast)
    engine._status_updated = False

    await engine.on_event(
        {
            'type': 'event',
            'event': 'apaevt_trace',
            'body': {'op': 'begin', 'pipeId': 7, 'componentId': 'parse', 'trace': {}},
        }
    )

    flows = [event for event in writer.appended if event.get('event') == 'apaevt_flow']
    assert [event['body']['logSeq'] for event in flows] == [5001]
    assert engine._an_open_by_pipe[7]['beginSeq'] == 5001
    assert seen_at_broadcast and seen_at_broadcast[0].get('beginSeq') == 5001
    assert engine._status_updated is True


@pytest.mark.asyncio
async def test_a_numbered_step_that_raises_never_costs_the_event(catalog, engines):
    """The caller's step after the numbering fails: the event is still recorded and delivered."""
    ts = _server()
    control = await _start(ts, _pipeline())
    engine = control.task
    writer = _Writer(3)

    async def run_log_for(key):
        """The control's continuum."""
        return writer

    engine._run_log_for = run_log_for
    ts.broadcast_task_event = AsyncMock()

    def fails(body):
        raise KeyError('the analytics fold failed')

    began = engine.build_event(
        'apaevt_task', body={'action': 'begin', 'name': 'x', 'projectId': 'docBrain'}, id=engine.id
    )
    await engine._forward_task_event(EVENT_TYPE.TASK, began, numbered=fails)
    assert [event['body']['logSeq'] for event in writer.appended] == [4]
    assert ts.broadcast_task_event.await_count == 1


@pytest.mark.asyncio
async def test_a_pinned_controls_copies_carry_its_version_and_pinned_and_an_unpinned_ones_do_not(catalog, engines):
    """What keeps a pinned DVR stream from going quiet: every copy of its run's events names the version, pinned."""
    ts = _server()
    pinned = await _start(ts, _pipeline(), args=['--isolated'])
    unpinned = await _start(ts, _copy(), args=['--isolated'])
    assert pinned.task is unpinned.task
    engine = pinned.task
    # Both serve version 3 of a team publication; only one was called as :3
    for control, is_pinned in ((pinned, True), (unpinned, False)):
        control.rung = 'team'
        control.version = 3
        control.pinned = is_pinned
    ts.broadcast_task_event = AsyncMock()

    await engine._forward_task_event(
        EVENT_TYPE.OUTPUT, engine.build_event('output', body={'category': 'console', 'output': 'a line'})
    )
    await engine._forward_task_event(
        EVENT_TYPE.SUMMARY, engine.build_event('apaevt_status_update', id=engine.id, body={'state': 2})
    )

    copies = {}
    for call in ts.broadcast_task_event.await_args_list:
        copies.setdefault(call.kwargs['key'], []).append(call.kwargs['event'])
    for event in copies[pinned.key]:
        assert (event['body']['version'], event['body'].get('pinned'), event['body']['rung']) == (3, True, 'team'), (
            event['event']
        )
    for event in copies[unpinned.key]:
        assert event['body']['version'] == 3 and 'pinned' not in event['body'], event['event']
    assert {event['event'] for event in copies[pinned.key]} == {'output', 'apaevt_status_update'}


# =============================================================================
# A SERVER STOPPED PROPERLY COMPLETES ITS LIVE RUNS' RECORDINGS
# =============================================================================


@pytest.mark.asyncio
async def test_a_server_stop_completes_the_live_runs_recordings_first_and_goes_on_when_that_fails(monkeypatch):
    """shutdown() ends the live runs (run_log.end_live_runs) before it stops anything, and a failure there never stops it."""
    ts = _server()
    order = []

    async def end_runs(**kwargs):
        """The run-log close, failing as a store that is already gone would."""
        order.append('runs')
        raise RuntimeError('the store is gone')

    async def stop_egress():
        order.append('egress')

    monkeypatch.setattr(task_server_module, 'end_live_runs', end_runs)
    ts._stop_doors = stop_egress

    await asyncio.wait_for(ts.shutdown(), 5)

    assert order == ['runs', 'egress']


# =============================================================================
# ONE WRITER PER STREAM: SHARED WHILE LIVE, NEVER APPENDED TO ONCE CLOSED
# =============================================================================


class _StreamWriter(_Writer):
    """A run-log writer registered on a control's stream, live or closed as a test sets it; a closed one drops appends."""

    def __init__(self, control, chapter: int, *, live: bool = True) -> None:
        from ai.modules.task import run_log

        super().__init__(chapter)
        self.key = run_log.continuum_key(
            control.owner, control.project_id, control.source, control.run_kind, control.pinned_version
        )
        self.is_live = live
        self.is_opening = False
        self.is_ending = False

    def append(self, event) -> None:
        """Recorded while live; dropped once closed, as ``RunLogWriter.append`` drops it."""
        if self.is_live:
            super().append(event)

    async def wait_opened(self) -> bool:
        """Its open is not in flight: whether it is open."""
        return self.is_live


@pytest.mark.asyncio
async def test_an_engine_appends_through_another_engines_live_writer_of_the_stream(catalog, engines, monkeypatch):
    """The stream has one writer: another engine's live one is shared, and this engine numbers above what it recorded."""
    from ai.modules.task import run_log

    ts = _server()
    control = await _start(ts, _pipeline())
    engine = control.task
    other = _StreamWriter(control, 40)
    monkeypatch.setattr(run_log, 'WRITERS', {other.key: other})

    shared, _stream = await asyncio.wait_for(engine._shared_run_log(control.key), 5)
    assert shared is other
    assert engine.build_event('apaevt_task', body={'action': 'x'}, id=engine.id)['body']['logSeq'] == 41


@pytest.mark.asyncio
async def test_a_writer_opened_after_the_control_moved_starts_above_its_new_streams_watermark(
    catalog, engines, monkeypatch
):
    """The control moves while its take awaits: the writer the next pass opens numbers above the NEW stream's watermark.

    The floor read before the take is the old stream's. Subscribers of the new stream already saw its watermark, and
    the SDK log streams drop an event whose logSeq is not above the last one, so a writer opened below it would lose
    its events to them.
    """
    ts = _server()
    control = await _start(ts, _pipeline())
    engine = control.task
    key = control.key
    old = engine._stream_of(key)
    assert old is not None
    new = (old[0] + '.moved', old[1])
    where = {'now': old}
    monkeypatch.setattr(engine, '_stream_of', lambda k: where['now'] if k == key else None)
    monkeypatch.setattr(ts, '_continuum_seq_watermarks', {new[0]: 500}, raising=False)
    assert engine._log_seq_next < 500

    other = _StreamWriter(control, 3)
    takes = []

    async def shared_run_log(k):
        """Another engine's writer of the old stream, taken while the control moves to the new one."""
        takes.append(k)
        if len(takes) == 1:
            where['now'] = new
            return other, old
        return None

    floors = []

    async def open_run_log(k):
        """This engine's own writer of the new stream: the floor it opens on is what it numbers from."""
        floors.append(engine._log_seq_next)
        writer = _Writer(0)
        engine._run_logs[k] = writer
        return writer

    monkeypatch.setattr(engine, '_shared_run_log', shared_run_log)
    monkeypatch.setattr(engine, '_open_run_log', open_run_log)

    writer = await asyncio.wait_for(engine._find_run_log(key), 5)

    assert len(takes) == 2 and floors and writer is engine._run_logs[key]
    assert floors[0] > 500
    assert engine.build_event('apaevt_task', body={'action': 'x'}, id=engine.id)['body']['logSeq'] > 500


@pytest.mark.asyncio
async def test_an_engine_tearing_down_still_appends_through_its_own_writer(catalog, engines, monkeypatch):
    """Its own writer of the stream, opened for another control and still open, is this control's too."""
    from ai.modules.task import run_log

    ts = _server()
    control = await _start(ts, _pipeline())
    engine = control.task
    own = _StreamWriter(control, 40)
    own.is_ending = True
    monkeypatch.setattr(run_log, 'WRITERS', {own.key: own})
    engine._run_logs['another-control-of-the-stream'] = own

    assert await asyncio.wait_for(engine._run_log_for(control.key), 5) is own
    assert engine._run_logs[control.key] is own


@pytest.mark.asyncio
async def test_an_engine_whose_own_writer_of_the_stream_is_closing_records_nothing_more_and_opens_nothing(
    catalog, engines, monkeypatch
):
    """Its teardown is closing its own writer of the stream: an event for another control of that stream is not logged, and no writer is opened."""
    from ai.modules.task import run_log

    ts = _server()
    control = await _start(ts, _pipeline())
    engine = control.task
    own = _StreamWriter(control, 40, live=False)
    engine._run_logs['another-control-of-the-stream'] = own
    opened = []

    async def open_run_log(key):
        """A writer opened for the control: what the teardown's clear would leave never ended."""
        opened.append(key)
        return _Writer(41)

    engine._open_run_log = open_run_log

    # Closing and still registered (its seal and upload in flight), then torn down and deregistered: neither opens one
    monkeypatch.setattr(run_log, 'WRITERS', {own.key: own})
    assert await asyncio.wait_for(engine._run_log_for(control.key), 5) is None
    run_log.WRITERS.clear()
    assert await asyncio.wait_for(engine._run_log_for(control.key), 5) is None
    assert opened == [] and control.key not in engine._run_logs


@pytest.mark.asyncio
async def test_an_event_whose_shared_writer_closes_while_its_writers_are_resolved_lands_in_the_next_writer(
    catalog, engines, monkeypatch
):
    """Another engine's writer, resolved for one holder, closes while the next holder's writer opens: the event is not dropped with it."""
    from ai.modules.task import run_log

    ts = _server()
    first = await _start(ts, _pipeline(), args=['--isolated'])
    second = await _start(ts, _copy(), args=['--isolated'])
    engine = first.task
    assert second.task is engine
    ts.broadcast_task_event = AsyncMock()

    # The first holder's stream is held by another engine's live writer: shared, not opened beside
    previous = _StreamWriter(first, 40)
    monkeypatch.setattr(run_log, 'WRITERS', {previous.key: previous})
    following = _StreamWriter(first, 40)
    second_writer = _StreamWriter(second, 3)
    order = []

    async def open_run_log(key):
        """The second holder's writer opens while the previous run of the first one's stream ends; then the first's opens."""
        order.append(key)
        if key == second.key:
            # The previous run ends while this open awaits: its writer closes and leaves the registry
            await asyncio.sleep(0)
            previous.is_live = False
            run_log.WRITERS.pop(previous.key, None)
            writer = second_writer
        else:
            writer = following
            run_log.WRITERS[following.key] = following
        engine._run_logs[key] = writer
        return writer

    engine._open_run_log = open_run_log

    line = engine.build_event('output', body={'category': 'console', 'output': 'one'})
    await asyncio.wait_for(engine._forward_task_event(EVENT_TYPE.OUTPUT, line), 5)

    # Recorded in the stream's next writer, numbered above the previous run; nothing went to the closed one
    assert previous.appended == []
    assert [event['body']['output'] for event in following.appended] == ['one']
    assert following.appended[0]['body']['logSeq'] > 40
    assert [event['body']['output'] for event in second_writer.appended] == ['one']
    # The first holder's writer was resolved (shared) before the second's opened, and opened once that one closed
    assert order == [second.key, first.key]


# =============================================================================
# THE TEARDOWN ENDS EVERY WRITER IT HAS, AND OPENS NONE WHILE IT ENDS THEM
# =============================================================================


class _EndingWriter(_StreamWriter):
    """This engine's own writer of a control's stream: counts its run ends, and lets a test act while one awaits."""

    def __init__(self, control, chapter: int, while_ending=None) -> None:
        super().__init__(control, chapter)
        self.ended = 0
        self.while_ending = while_ending

    def mark_ending(self) -> None:
        """The engine's teardown has begun (``RunLogWriter.mark_ending``)."""
        self.is_ending = True

    async def end_run(self, outcome, exit_message='', reason=None) -> bool:
        """The run's end: counted, then what the test does while the seal and upload would await, then closed."""
        self.ended += 1
        if self.while_ending is not None:
            await self.while_ending()
        self.is_live = False
        return True


@pytest.mark.asyncio
async def test_a_writer_the_teardown_would_open_while_ending_its_run_logs_is_never_opened(
    catalog, engines, monkeypatch
):
    """A control's first logged event arrives while the teardown ends another control's run, and after: no writer opens.

    The second control only drains the engine (its spec moved elsewhere), so the engine's own final events never
    reach it and its writer is not open when the teardown starts ending its run logs; its requests' events still
    do. A writer opened for them then would be dropped by the teardown's clear without its run ever being ended.
    """
    from ai.modules.task import run_log

    from .test_task_engine_sharing import _crash

    ts = _server()
    first = await _start(ts, _pipeline())
    second = await _start(ts, _copy())
    engine = first.task
    assert second.task is engine
    ts.broadcast_task_event = AsyncMock()
    monkeypatch.setattr(run_log, 'WRITERS', {})
    # The second control drains this engine: the engine's own events (its status, output, lifecycle) skip it
    engine._finishing_only = lambda key: key == second.key
    opened = []
    resolved = []

    async def open_run_log(key):
        """The open's registration, as ``_open_run_log`` makes it: a writer only the teardown's end loop ends."""
        writer = _EndingWriter(second if key == second.key else first, 3)
        opened.append(writer)
        engine._run_logs[key] = writer
        return writer

    async def second_controls_event():
        """The second control's request event, resolved (``_forward_task_event`` Step 3) while the first's run ends."""
        resolved.append(await asyncio.wait_for(engine._run_log_for(second.key), 5))

    first_writer = _EndingWriter(first, 40, while_ending=second_controls_event)
    engine._run_logs[first.key] = first_writer
    engine._open_run_log = open_run_log

    await asyncio.wait_for(_crash(engine), 5)
    # After the teardown's clear, another of its events
    resolved.append(await asyncio.wait_for(engine._run_log_for(second.key), 5))

    # The first control's run ended once; nothing was opened for the second, during the end loop or after it
    assert first_writer.ended == 1
    assert resolved == [None, None]
    assert [writer for writer in opened if not writer.ended] == []
    assert engine._run_logs == {}


# =============================================================================
# DRAINING-ENGINE RUN-LOG HANDOFF ON SHAPE RESTART (R14-C04-06-b1)
# =============================================================================


class _HandoffWriter(_EndingWriter):
    """Stream writer that records end_run arguments and deregisters from run_log.WRITERS on close."""

    def __init__(self, control, chapter: int, while_ending=None) -> None:
        super().__init__(control, chapter, while_ending=while_ending)
        self.end_calls: list = []
        self._ended_ev = asyncio.Event()

    async def end_run(self, outcome, exit_message='', reason=None) -> bool:
        from ai.modules.task import run_log

        self.end_calls.append((outcome, reason))
        self.ended += 1
        if self.while_ending is not None:
            await self.while_ending()
        self.is_live = False
        if run_log.WRITERS.get(self.key) is self:
            run_log.WRITERS.pop(self.key, None)
        self._ended_ev.set()
        return True

    async def wait_ended(self) -> bool:
        await self._ended_ev.wait()
        return True


@pytest.mark.asyncio
async def test_shape_restart_during_drain_hands_off_writer_and_gives_new_engine_its_own_chapter(
    catalog, engines, monkeypatch
):
    """R14-C04-06-b1: new engine closes draining engine's writer (cancelled/restart) and opens its own chapter."""
    from ai.modules.task import run_log
    from ai.modules.task.task_control import Drain

    ts = _server()
    control = await _start(ts, _pipeline())
    engine_a = control.task
    ts.broadcast_task_event = AsyncMock()

    # Engine A holds live writer_a (chapter 1, beginSeq=2)
    writer_a = _HandoffWriter(control, chapter=2)
    engine_a._run_logs[control.key] = writer_a
    monkeypatch.setattr(run_log, 'WRITERS', {writer_a.key: writer_a})

    # Simulate shape restart while an open pipe keeps engine_a draining and engine_b starts for the new shape
    control2 = await _start(ts, _rewired(), user='user-b')
    engine_b = control2.task
    assert engine_b is not engine_a
    # Rebind control onto engine_b with engine_a in control.draining
    control.draining.append(Drain(engine=engine_a, global_key=control.global_key, index_map=control.index_map))
    control.task = engine_b
    engine_b._holds[control.key] = engine_a._holds[control.key]

    writer_b = _HandoffWriter(control, chapter=50)

    async def open_b(key):
        engine_b._run_logs[key] = writer_b
        run_log.WRITERS[writer_b.key] = writer_b
        return writer_b

    engine_b._open_run_log = open_b

    # Engine B opens its run log and emits its begin
    resolved = await asyncio.wait_for(engine_b._run_log_for(control.key), 5)
    assert resolved is writer_b
    assert writer_a.end_calls == [('cancelled', 'restart')]
    assert writer_a.is_live is False
    assert control.key not in engine_a._run_logs
    assert run_log.WRITERS[writer_b.key] is writer_b

    began = engine_b.build_event(
        'apaevt_task',
        body={'action': 'begin', 'name': 'x', 'projectId': 'docBrain', 'beginSeq': engine_b._chapter_begin_seq()},
        id=engine_b.id,
    )
    await engine_b._forward_task_event(EVENT_TYPE.TASK, began)

    # Engine B's begin carries chapter 2's beginSeq (50), never chapter 1's (2), and landed in writer_b
    sent_b = [
        c.kwargs['event']['body'] for c in ts.broadcast_task_event.await_args_list if c.kwargs['key'] == control.key
    ]
    assert sent_b[-1]['beginSeq'] == 50
    assert any(ev['event'] == 'apaevt_task' and ev['body']['beginSeq'] == 50 for ev in writer_b.appended)
    assert writer_a.appended == []


@pytest.mark.asyncio
async def test_concurrent_draining_engine_run_log_lookup_serializes_across_handoff(catalog, engines, monkeypatch):
    """R14-C04-06-b1: concurrent _run_log_for on draining engine waits for handoff and gets live writer_b (never closed)."""
    from ai.modules.task import run_log
    from ai.modules.task.task_control import Drain

    ts = _server()
    control = await _start(ts, _pipeline())
    engine_a = control.task
    control2 = await _start(ts, _rewired(), user='user-b')
    engine_b = control2.task
    control.draining.append(Drain(engine=engine_a, global_key=control.global_key, index_map=control.index_map))
    control.task = engine_b
    engine_b._holds[control.key] = engine_a._holds[control.key]

    closing_started = asyncio.Event()
    allow_close_finish = asyncio.Event()

    async def pause_during_close():
        closing_started.set()
        await allow_close_finish.wait()

    writer_a = _HandoffWriter(control, chapter=2, while_ending=pause_during_close)
    engine_a._run_logs[control.key] = writer_a
    monkeypatch.setattr(run_log, 'WRITERS', {writer_a.key: writer_a})

    writer_b = _HandoffWriter(control, chapter=80)

    async def open_b(key):
        engine_b._run_logs[key] = writer_b
        run_log.WRITERS[writer_b.key] = writer_b
        return writer_b

    engine_b._open_run_log = open_b

    # Start Engine B's handoff; wait until writer_a.end_run is mid-flight
    b_task = asyncio.create_task(engine_b._run_log_for(control.key))
    await asyncio.wait_for(closing_started.wait(), 5)

    # Concurrent draining-pipe event on Engine A looks up its run log mid-handoff
    a_task = asyncio.create_task(engine_a._run_log_for(control.key))
    for _ in range(5):
        await asyncio.sleep(0)
    # Engine A must be serialized behind the handoff lock (not returning the closing writer_a!)
    assert not a_task.done()

    allow_close_finish.set()
    b_writer, a_writer = await asyncio.wait_for(asyncio.gather(b_task, a_task), 5)

    assert b_writer is writer_b
    assert a_writer is writer_b and a_writer.is_live
    assert control.key not in engine_a._run_logs
    assert writer_a.ended == 1


@pytest.mark.asyncio
async def test_handoff_preserves_writer_still_shared_with_active_holder_on_old_engine(catalog, engines, monkeypatch):
    """R14-C04-06-b1: a writer still owned by another active control on old_engine is not closed by handoff."""
    from ai.modules.task import run_log
    from ai.modules.task.task_control import Drain

    ts = _server()
    control = await _start(ts, _pipeline())
    active_sibling = await _start(ts, _copy())
    engine_a = control.task
    assert active_sibling.task is engine_a

    control2 = await _start(ts, _rewired(), user='user-b')
    engine_b = control2.task
    control.draining.append(Drain(engine=engine_a, global_key=control.global_key, index_map=control.index_map))
    control.task = engine_b
    engine_b._holds[control.key] = engine_a._holds[control.key]

    # Both control (now draining on A) and active_sibling (still active on A) map to the same shared writer
    shared_writer = _HandoffWriter(control, chapter=10)
    engine_a._run_logs[control.key] = shared_writer
    engine_a._run_logs[active_sibling.key] = shared_writer
    monkeypatch.setattr(run_log, 'WRITERS', {shared_writer.key: shared_writer})

    resolved = await asyncio.wait_for(engine_b._run_log_for(control.key), 5)
    assert shared_writer.ended == 0 and shared_writer.is_live
    assert resolved is shared_writer


@pytest.mark.asyncio
async def test_handoff_preserves_writer_when_same_stream_sibling_in_holds_not_yet_in_run_logs(
    catalog, engines, monkeypatch
):
    """R14-C04-06-b1: active same-stream sibling in old_engine._holds (not yet in _run_logs) prevents premature close."""
    from ai.modules.task import run_log
    from ai.modules.task.task_control import Drain

    ts = _server()
    control = await _start(ts, _pipeline())
    active_sibling = await _start(ts, _copy())
    engine_a = control.task
    assert active_sibling.task is engine_a

    control2 = await _start(ts, _rewired(), user='user-b')
    engine_b = control2.task
    control.draining.append(Drain(engine=engine_a, global_key=control.global_key, index_map=control.index_map))
    control.task = engine_b
    engine_b._holds[control.key] = engine_a._holds[control.key]

    shared_writer = _HandoffWriter(control, chapter=10)
    engine_a._run_logs[control.key] = shared_writer
    # active_sibling is in engine_a._holds (NOT yet in engine_a._run_logs) and maps to the SAME stream
    monkeypatch.setattr(engine_a, '_stream_key_for', lambda k: shared_writer.key)
    monkeypatch.setattr(run_log, 'WRITERS', {shared_writer.key: shared_writer})

    resolved = await asyncio.wait_for(engine_b._run_log_for(control.key), 5)
    assert shared_writer.ended == 0 and shared_writer.is_live
    assert resolved is shared_writer


@pytest.mark.asyncio
async def test_handoff_end_run_failure_restores_writer_and_does_not_self_deadlock(catalog, engines, monkeypatch):
    """R14-C04-06-b1: failing or cancelled end_run restores old_engine._run_logs and never self-deadlocks."""
    from ai.modules.task import run_log
    from ai.modules.task.task_control import Drain

    ts = _server()
    control = await _start(ts, _pipeline())
    engine_a = control.task
    control2 = await _start(ts, _rewired(), user='user-b')
    engine_b = control2.task
    control.draining.append(Drain(engine=engine_a, global_key=control.global_key, index_map=control.index_map))
    control.task = engine_b
    engine_b._holds[control.key] = engine_a._holds[control.key]

    # Case 1: end_run raises RuntimeError before closing -> restored, no self-deadlock on wait_ended
    writer_a = _HandoffWriter(control, chapter=2)
    writer_a.end_run = AsyncMock(side_effect=RuntimeError('store down'))
    engine_a._run_logs[control.key] = writer_a
    monkeypatch.setattr(run_log, 'WRITERS', {writer_a.key: writer_a})

    resolved = await asyncio.wait_for(engine_b._run_log_for(control.key), 2)
    assert resolved is writer_a
    assert engine_a._run_logs.get(control.key) is writer_a

    # Case 2: end_run is cancelled before closing -> restored, re-raises CancelledError
    gate = asyncio.Event()
    started = asyncio.Event()

    async def slow_end(*args, **kwargs):
        started.set()
        await gate.wait()

    writer_a.end_run = slow_end
    task = asyncio.create_task(engine_b._run_log_for(control.key))
    await asyncio.wait_for(started.wait(), 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert engine_a._run_logs.get(control.key) is writer_a
    assert writer_a.is_live is True


@pytest.mark.asyncio
async def test_handoff_releases_lock_before_waiting_for_teardown_and_handles_multiple_drains(
    catalog, engines, monkeypatch
):
    """R14-C04-06-b1: waiting on mark_ending teardown releases handoff lock & preserves outcome; multi-drain & rejoin work."""
    import weakref
    from ai.modules.task import run_log
    from ai.modules.task.task_control import Drain

    ts = _server()
    control = await _start(ts, _pipeline())
    engine_a = control.task
    control2 = await _start(ts, dict(_rewired(), project_id='shapeB'))
    engine_b = control2.task
    control.draining.append(Drain(engine=engine_a, global_key=control.global_key, index_map=control.index_map))
    control.task = engine_b
    engine_b._holds[control.key] = engine_a._holds[control.key]

    # Case 1: engine_a is in teardown between mark_ending() and _run_logs_ending = True (e.g. TTL stop).
    # Engine B must NOT steal/overwrite writer_a as 'cancelled'/'restart'; it must release the handoff lock
    # while waiting so engine_a._run_log_for still returns writer_a without deadlocking.
    writer_a = _HandoffWriter(control, chapter=2)
    writer_a.mark_ending()
    writer_a._owner_engine_ref = weakref.ref(engine_a)
    engine_a._run_logs[control.key] = writer_a
    engine_a._run_logs_ending = False
    monkeypatch.setattr(run_log, 'WRITERS', {writer_a.key: writer_a})

    writer_b = _HandoffWriter(control, chapter=60)

    async def open_b(key):
        engine_b._run_logs[key] = writer_b
        writer_b._owner_engine_ref = weakref.ref(engine_b)
        run_log.WRITERS[writer_b.key] = writer_b
        return writer_b

    engine_b._open_run_log = open_b

    b_task = asyncio.create_task(engine_b._run_log_for(control.key))
    for _ in range(5):
        await asyncio.sleep(0)
    assert not b_task.done()
    # writer_a was NOT prematurely closed by handoff
    assert writer_a.end_calls == []

    # engine_a._run_log_for acquires the released handoff lock (no deadlock!) and still sees writer_a
    assert await asyncio.wait_for(engine_a._run_log_for(control.key), 2) is writer_a
    # engine_a finishes its own teardown with its real TTL outcome
    await writer_a.end_run('ok', '', reason='ttl')

    assert await asyncio.wait_for(b_task, 2) is writer_b
    assert writer_a.end_calls == [('ok', 'ttl')]
    assert writer_b.chapter_begin_seq == 60

    # Case 2: Shape reversion A -> B -> A rejoin after engine_a previously handed off its writer:
    # engine_a becomes active again (_runs_here == True), hands off writer_b, and opens its own new chapter!
    engine_a._run_logs.clear()
    engine_a._run_log_handed_off.add(control.key)
    control.draining = [Drain(engine=engine_b, global_key=control.global_key, index_map=control.index_map)]
    control.task = engine_a
    writer_a2 = _HandoffWriter(control, chapter=90)

    async def open_a2(key):
        engine_a._run_logs[key] = writer_a2
        writer_a2._owner_engine_ref = weakref.ref(engine_a)
        run_log.WRITERS[writer_a2.key] = writer_a2
        return writer_a2

    engine_a._open_run_log = open_a2
    rejoined_writer = await asyncio.wait_for(engine_a._run_log_for(control.key), 2)
    assert rejoined_writer is writer_a2
    assert writer_b.end_calls == [('cancelled', 'restart')]
    assert control.key not in engine_a._run_log_handed_off


@pytest.mark.asyncio
async def test_handoff_closes_multiple_back_to_back_draining_engines(catalog, engines, monkeypatch):
    """R14-C04-06-b1: back-to-back restarts (two draining engines) close every draining writer before opening chapter 3."""
    from ai.modules.task import run_log
    from ai.modules.task.task_control import Drain

    ts = _server()
    control = await _start(ts, _pipeline())
    engine_a = control.task
    c2 = await _start(ts, dict(_rewired(), project_id='shapeB'))
    engine_b = c2.task
    c3 = await _start(ts, dict(_rewired('documents'), project_id='shapeC'), user='user-c')
    engine_c = c3.task
    assert len({engine_a, engine_b, engine_c}) == 3
    control.draining = [
        Drain(engine=engine_a, global_key=control.global_key, index_map=control.index_map),
        Drain(engine=engine_b, global_key=control.global_key, index_map=control.index_map),
    ]
    control.task = engine_c
    engine_c._holds[control.key] = engine_a._holds[control.key]
    engine_a._holds.pop(control.key, None)
    engine_b._holds.pop(control.key, None)

    w_a = _HandoffWriter(control, chapter=2)
    w_b = _HandoffWriter(control, chapter=30)
    engine_a._run_logs[control.key] = w_a
    engine_b._run_logs[control.key] = w_b
    monkeypatch.setattr(run_log, 'WRITERS', {w_b.key: w_b})

    w_c = _HandoffWriter(control, chapter=70)

    async def open_c(key):
        engine_c._run_logs[key] = w_c
        run_log.WRITERS[w_c.key] = w_c
        return w_c

    engine_c._open_run_log = open_c

    resolved = await asyncio.wait_for(engine_c._run_log_for(control.key), 2)
    assert resolved is w_c
    assert w_a.end_calls == [('cancelled', 'restart')]
    assert w_b.end_calls == [('cancelled', 'restart')]
    assert control.key not in engine_a._run_logs
    assert control.key not in engine_b._run_logs


@pytest.mark.asyncio
async def test_draining_engine_does_not_reopen_chapter_if_new_engine_open_fails(catalog, engines, monkeypatch):
    """R14-C04-06-b1: after handoff, if new engine's open fails, draining engine does not open a fresh chapter."""
    from ai.modules.task import run_log
    from ai.modules.task.task_control import Drain

    ts = _server()
    control = await _start(ts, _pipeline())
    engine_a = control.task
    control2 = await _start(ts, _rewired(), user='user-b')
    engine_b = control2.task
    control.draining.append(Drain(engine=engine_a, global_key=control.global_key, index_map=control.index_map))
    control.task = engine_b
    engine_b._holds[control.key] = engine_a._holds[control.key]

    writer_a = _HandoffWriter(control, chapter=2)
    engine_a._run_logs[control.key] = writer_a
    monkeypatch.setattr(run_log, 'WRITERS', {writer_a.key: writer_a})

    engine_b._open_run_log = AsyncMock(return_value=None)
    engine_a_opened = []
    engine_a._open_run_log = AsyncMock(side_effect=lambda k: engine_a_opened.append(k))

    assert await asyncio.wait_for(engine_b._run_log_for(control.key), 2) is None
    assert writer_a.ended == 1
    assert await asyncio.wait_for(engine_a._run_log_for(control.key), 2) is None
    assert engine_a_opened == []


@pytest.mark.asyncio
async def test_handoff_bounds_slow_end_run_and_preserves_ownership_on_cancel_during_teardown(
    catalog, engines, monkeypatch
):
    """Handoff end_run is deadline-bounded, logs non-durable returns, and never orphans a live writer on cancel."""
    from ai.modules.task import run_log, task_engine as task_engine_module
    from ai.modules.task.task_control import Drain

    monkeypatch.setattr(task_engine_module, 'CONST_CANCEL_WAIT_TIMEOUT_SECONDS', 0.05)

    ts = _server()
    control = await _start(ts, _pipeline())
    engine_a = control.task
    control2 = await _start(ts, _rewired(), user='user-b')
    engine_b = control2.task
    control.draining.append(Drain(engine=engine_a, global_key=control.global_key, index_map=control.index_map))
    control.task = engine_b
    engine_b._holds[control.key] = engine_a._holds[control.key]

    # Case 1: Hung end_run hits deadline -> bounded return, writer remains owned in engine_a._run_logs
    hung_gate = asyncio.Event()
    writer_a = _HandoffWriter(control, chapter=2)

    async def hung_end(*args, **kwargs):
        await hung_gate.wait()

    writer_a.end_run = hung_end
    engine_a._run_logs[control.key] = writer_a
    monkeypatch.setattr(run_log, 'WRITERS', {writer_a.key: writer_a})

    resolved = await asyncio.wait_for(engine_b._run_log_for(control.key), 1.0)
    assert resolved is writer_a
    assert engine_a._run_logs.get(control.key) is writer_a
    assert writer_a.is_live is True
    assert writer_a.is_ending is False

    # Case 2: Cancel while old_engine._run_logs_ending flips True -> writer stays in engine_a._run_logs (no orphan)
    entered = asyncio.Event()

    async def slow_end_teardown(*args, **kwargs):
        entered.set()
        await hung_gate.wait()

    writer_a.end_run = slow_end_teardown
    task = asyncio.create_task(engine_b._run_log_for(control.key))
    await asyncio.wait_for(entered.wait(), 1.0)
    engine_a._run_logs_ending = True
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert engine_a._run_logs.get(control.key) is writer_a
    assert writer_a.is_live is True
    engine_a._run_logs_ending = False

    # Case 3: end_run returns False (retired without durable catalog) -> writer retired, debug logged
    writer_b = _HandoffWriter(control, chapter=3)

    async def non_durable_end(*args, **kwargs):
        writer_b.is_live = False
        run_log.WRITERS.pop(writer_b.key, None)
        return False

    writer_b.end_run = non_durable_end
    engine_a._run_logs[control.key] = writer_b
    monkeypatch.setattr(run_log, 'WRITERS', {writer_b.key: writer_b})
    debug_msgs = []
    monkeypatch.setattr(engine_b, 'debug_message', lambda msg: debug_msgs.append(msg))
    writer_c = _HandoffWriter(control, chapter=4)
    engine_b._open_run_log = AsyncMock(return_value=writer_c)

    resolved_c = await asyncio.wait_for(engine_b._run_log_for(control.key), 1.0)
    assert resolved_c is writer_c
    assert control.key not in engine_a._run_logs
    assert any('without durable' in m for m in debug_msgs)


@pytest.mark.asyncio
async def test_opener_queued_sse_completes_before_fan_out_returns(catalog, engines, monkeypatch):
    """Opener's direct SSE copy waits behind a busy drainer so it arrives before the terminal DAP response."""
    monkeypatch.setattr(task_server_module, 'CONST_EVENT_SEND_TIMEOUT', 2.0)
    monkeypatch.setattr(task_server_module, 'CONST_EVENT_INLINE_WAIT', 0.005)
    ts = _server()
    control = await _start(ts, _pipeline())
    opener = _task_listener(ts)
    opener._monitors = {'*': EVENT_TYPE.FLOW | EVENT_TYPE.SSE}

    first_entered = asyncio.Event()
    release_first = asyncio.Event()
    delivered = []

    async def gated_send(evt_name, id='', body=None):
        if evt_name == 'apaevt_flow' and not first_entered.is_set():
            first_entered.set()
            await release_first.wait()
        delivered.append(evt_name)

    opener.send_event = AsyncMock(side_effect=gated_send)

    # First flow event occupies the opener's drainer
    await ts.broadcast_task_event(EVENT_TYPE.FLOW, control.key, {'event': 'apaevt_flow', 'body': {'seq': 0}})
    await asyncio.wait_for(first_entered.wait(), 2.0)

    # Now enqueue opener's direct SSE while drainer is busy; _fan_out_task_event must wait for SSE delivery
    sse_task = asyncio.create_task(
        ts.broadcast_task_event(EVENT_TYPE.SSE, control.key, {'event': 'apaevt_sse', 'body': {'text': 'hi'}}, opener=1)
    )
    await asyncio.sleep(0.03)
    assert not sse_task.done(), 'fan_out must not return before opener direct SSE is delivered'

    release_first.set()
    await asyncio.wait_for(sse_task, 2.0)
    assert delivered == ['apaevt_flow', 'apaevt_sse']


@pytest.mark.asyncio
async def test_critical_queue_saturation_disconnects_instead_of_silently_evicting_lifecycle_or_org_changed(
    catalog, engines, monkeypatch
):
    """All-critical queue saturation disconnects the wedged subscriber rather than silently dropping lifecycle/org events."""
    from types import SimpleNamespace

    monkeypatch.setattr(task_server_module, 'CONST_EVENT_SEND_TIMEOUT', 2.0)
    monkeypatch.setattr(task_server_module, 'CONST_EVENT_INLINE_WAIT', 0.005)
    monkeypatch.setattr(task_server_module, 'CONST_EVENT_QUEUE_MAX', 2)
    ts = _server()
    control = await _start(ts, _pipeline())
    slow = _task_listener(ts)
    slow._monitors = {'*': EVENT_TYPE.TASK}
    slow.get_connection_id = lambda: 1
    aborted = []
    slow._transport = SimpleNamespace(abort=lambda: aborted.append('aborted'))

    gate = asyncio.Event()
    entered = asyncio.Event()

    async def blocked_send(evt_name, id='', body=None):
        entered.set()
        await gate.wait()

    slow.send_event = AsyncMock(side_effect=blocked_send)

    # 1st lifecycle blocks drainer; next 2 fill the 2-slot critical queue; 4th saturates critical queue -> disconnect
    await ts.broadcast_task_event(EVENT_TYPE.TASK, control.key, {'event': 'apaevt_task', 'body': {'action': 'begin'}})
    await asyncio.wait_for(entered.wait(), 2.0)
    await ts.broadcast_task_event(EVENT_TYPE.TASK, control.key, {'event': 'apaevt_task', 'body': {'action': 'restart'}})
    await ts.broadcast_task_event(EVENT_TYPE.TASK, control.key, {'event': 'apaevt_task', 'body': {'action': 'end'}})
    assert aborted == []

    # Next critical event (org_changed or lifecycle) must disconnect rather than evict an earlier critical item
    await ts.push_org_changed(slow._account_info.userId, 'org-new')
    assert aborted == ['aborted']
    assert 1 not in ts._delivery_queues()
    gate.set()


@pytest.mark.asyncio
async def test_queued_begin_survives_forget_control_and_explicit_monitor_change_blocks_forgotten_end(
    catalog, engines, monkeypatch
):
    """Automatic _forget_control preserves queued begin+end; explicit on_rrext_monitor change invalidates end."""
    from ai.modules.task.commands.cmd_monitor import owner_key

    monkeypatch.setattr(task_server_module, 'CONST_EVENT_SEND_TIMEOUT', 2.0)
    monkeypatch.setattr(task_server_module, 'CONST_EVENT_INLINE_WAIT', 0.005)
    ts = _server()
    control = await _start(ts, _pipeline())
    sub = _task_listener(ts)
    proj_key = owner_key(control.run_kind, control.owner_id, control.project_id, control.source, control.pinned_version)
    sub._monitors = {proj_key: EVENT_TYPE.FLOW | EVENT_TYPE.TASK}
    sub._monitor_revisions = {proj_key: 1}

    gate = asyncio.Event()
    entered = asyncio.Event()
    received = []

    async def gated_send(evt_name, id='', body=None):
        if evt_name == 'apaevt_flow' and not entered.is_set():
            entered.set()
            await gate.wait()
        received.append((evt_name, (body or {}).get('action')))

    sub.send_event = AsyncMock(side_effect=gated_send)

    # Case 1: drainer blocked on flow; begin + end queued; _forget_control strips proj_key -> BOTH begin and end arrive
    await ts.broadcast_task_event(EVENT_TYPE.FLOW, control.key, {'event': 'apaevt_flow', 'body': {'seq': 0}})
    await asyncio.wait_for(entered.wait(), 2.0)
    await ts.broadcast_task_event(EVENT_TYPE.TASK, control.key, {'event': 'apaevt_task', 'body': {'action': 'begin'}})
    await ts.broadcast_task_event(EVENT_TYPE.TASK, control.key, {'event': 'apaevt_task', 'body': {'action': 'end'}})
    ts._forget_control(control, keep_hold=True)
    assert proj_key not in sub._monitors

    state = ts._delivery_queues()[1]
    gate.set()
    await asyncio.wait_for(state.task, 2.0)
    assert ('apaevt_task', 'begin') in received
    assert ('apaevt_task', 'end') in received
    assert received.index(('apaevt_task', 'begin')) < received.index(('apaevt_task', 'end'))

    # Case 2: explicit monitor change (FLOW|TASK -> FLOW or NONE) after _forget_control blocks queued end
    control2 = await _start(ts, _pipeline())
    proj_key2 = owner_key(
        control2.run_kind, control2.owner_id, control2.project_id, control2.source, control2.pinned_version
    )
    sub._monitors = {proj_key2: EVENT_TYPE.FLOW | EVENT_TYPE.TASK}
    sub._monitor_revisions = {proj_key2: 1}
    received.clear()
    gate.clear()
    entered.clear()

    await ts.broadcast_task_event(EVENT_TYPE.FLOW, control2.key, {'event': 'apaevt_flow', 'body': {'seq': 1}})
    await asyncio.wait_for(entered.wait(), 2.0)
    await ts.broadcast_task_event(EVENT_TYPE.TASK, control2.key, {'event': 'apaevt_task', 'body': {'action': 'end'}})
    ts._forget_control(control2, keep_hold=True)
    # Caller explicitly changes subscription to FLOW (bumping revision and setting FLOW)
    sub._monitor_revisions[proj_key2] = 2
    sub._monitors[proj_key2] = EVENT_TYPE.FLOW

    state2 = ts._delivery_queues()[1]
    gate.set()
    await asyncio.wait_for(state2.task, 2.0)
    assert ('apaevt_task', 'end') not in received


@pytest.mark.asyncio
async def test_handoff_transfers_seq_floor_and_records_handed_off_on_exceptional_and_non_durable_retire(
    catalog, engines, monkeypatch
):
    """Retired writers transfer last_offered_seq and record _run_log_handed_off on timeout/error and non-durable close."""
    from ai.modules.task import run_log, task_engine as task_engine_module
    from ai.modules.task.task_control import Drain

    monkeypatch.setattr(task_engine_module, 'CONST_CANCEL_WAIT_TIMEOUT_SECONDS', 0.05)

    ts = _server()
    control = await _start(ts, _pipeline())
    engine_a = control.task
    control2 = await _start(ts, _rewired(), user='user-b')
    engine_b = control2.task
    control.draining.append(Drain(engine=engine_a, global_key=control.global_key, index_map=control.index_map))
    control.task = engine_b
    engine_b._holds[control.key] = engine_a._holds[control.key]

    # Case 1: end_run closes writer (is_live=False) and then times out -> seq floor transferred AND handed_off recorded
    writer_a = _HandoffWriter(control, chapter=2)
    writer_a.last_seq = 10
    writer_a.last_offered_seq = 42
    hang = asyncio.Event()

    async def close_then_timeout(*args, **kwargs):
        writer_a.is_live = False
        run_log.WRITERS.pop(writer_a.key, None)
        await hang.wait()

    writer_a.end_run = close_then_timeout
    engine_a._run_logs[control.key] = writer_a
    engine_a._run_log_handed_off.clear()
    monkeypatch.setattr(run_log, 'WRITERS', {writer_a.key: writer_a})
    # Successor open fails; engine_a must NOT reopen a rival chapter because handed_off was recorded
    engine_b._open_run_log = AsyncMock(return_value=None)
    engine_a_opened = []
    engine_a._open_run_log = AsyncMock(side_effect=lambda k: engine_a_opened.append(k))

    assert await asyncio.wait_for(engine_b._run_log_for(control.key), 1.0) is None
    assert control.key not in engine_a._run_logs
    assert control.key in engine_a._run_log_handed_off
    stamped = engine_b.stamp_log_event({'event': 'output', 'body': {'output': 'next'}})
    assert stamped['body']['logSeq'] >= 43
    assert await asyncio.wait_for(engine_a._run_log_for(control.key), 1.0) is None
    assert engine_a_opened == []

    # Case 2: non-durable normal return (durable=False) also lifts successor's seq floor above last_offered_seq
    writer_b = _HandoffWriter(control, chapter=50)
    writer_b.last_seq = 60
    writer_b.last_offered_seq = 95

    async def non_durable_close(*args, **kwargs):
        writer_b.is_live = False
        run_log.WRITERS.pop(writer_b.key, None)
        return False

    writer_b.end_run = non_durable_close
    engine_a._run_logs[control.key] = writer_b
    engine_a._run_log_handed_off.clear()
    monkeypatch.setattr(run_log, 'WRITERS', {writer_b.key: writer_b})
    writer_c = _HandoffWriter(control, chapter=100)
    engine_b._run_log_failed.clear()
    engine_b._open_run_log = AsyncMock(return_value=writer_c)

    assert await asyncio.wait_for(engine_b._run_log_for(control.key), 1.0) is writer_c
    stamped2 = engine_b.stamp_log_event({'event': 'output', 'body': {'output': 'after-non-durable'}})
    assert stamped2['body']['logSeq'] >= 96


@pytest.mark.asyncio
async def test_writerless_successor_renumbers_pending_event_and_retains_watermark_for_later_engine(
    catalog, engines, monkeypatch
):
    """Writerless successor renumbers its pending pre-built event and retains the continuum watermark for engine C."""
    from ai.modules.task import run_log, task_engine as task_engine_module
    from ai.modules.task.task_control import Drain

    monkeypatch.setattr(task_engine_module, 'CONST_CANCEL_WAIT_TIMEOUT_SECONDS', 0.05)

    ts = _server()
    control = await _start(ts, _pipeline(), threads=1)
    engine_a = control.task
    control2 = await _start(ts, _rewired(), user='user-b', threads=2)
    engine_b = control2.task
    control3 = await _start(ts, _rewired('documents'), user='user-c', threads=3)
    engine_c = control3.task
    control4 = await _start(ts, _rewired('image'), user='user-d', threads=4)
    engine_d = control4.task
    assert len({engine_a, engine_b, engine_c, engine_d}) == 4

    # Move control from A -> B (B fails to open a writer)
    control.draining.append(Drain(engine=engine_a, global_key=control.global_key, index_map=control.index_map))
    control.task = engine_b
    engine_b._holds[control.key] = engine_a._holds[control.key]

    writer_a = _HandoffWriter(control, chapter=2)
    writer_a.last_seq = 10
    writer_a.last_offered_seq = 42
    hang = asyncio.Event()

    async def close_then_timeout(*args, **kwargs):
        writer_a.is_live = False
        run_log.WRITERS.pop(writer_a.key, None)
        await hang.wait()

    writer_a.end_run = close_then_timeout
    engine_a._run_logs[control.key] = writer_a
    engine_a._run_log_handed_off.clear()
    monkeypatch.setattr(run_log, 'WRITERS', {writer_a.key: writer_a})
    engine_b._open_run_log = AsyncMock(return_value=None)

    broadcasted = []
    orig_broadcast = ts.broadcast_task_event

    async def capture_broadcast(*args, **kwargs):
        ev = kwargs.get('event') if 'event' in kwargs else (args[2] if len(args) > 2 else None)
        ev_key = kwargs.get('key') if 'key' in kwargs else (args[1] if len(args) > 1 else None)
        if ev_key == control.key and isinstance(ev, dict):
            broadcasted.append(ev)
        return await orig_broadcast(*args, **kwargs)

    monkeypatch.setattr(ts, 'broadcast_task_event', capture_broadcast)

    # B pre-builds its first status with logSeq=1 before _forward_task_event retires A and fails writer open
    pending_status = engine_b.build_event('apaevt_status_update', id=engine_b.id, body={'state': 3})
    assert pending_status['body']['logSeq'] == 1
    await engine_b._forward_task_event(EVENT_TYPE.SUMMARY, pending_status)
    assert broadcasted[-1]['body']['logSeq'] == 43

    # B continues broadcasting writerless events without adding any writer to _run_logs
    assert control.key not in engine_b._run_logs
    # (status events: an output event with no traceId is routed to no control)
    for _ in range(2):
        await engine_b._forward_task_event(
            EVENT_TYPE.SUMMARY, engine_b.build_event('apaevt_status_update', id=engine_b.id, body={'state': 3})
        )
    assert [e['body']['logSeq'] for e in broadcasted[-2:]] == [44, 45]

    # Later restart B -> C: B has no writer, and C's replacement writer restores only A's old catalog floor (10)
    control.draining.append(Drain(engine=engine_b, global_key=control.global_key, index_map=control.index_map))
    control.task = engine_c
    engine_c._holds[control.key] = engine_b._holds[control.key]
    writer_c = _HandoffWriter(control, chapter=10)
    writer_c.last_seq = 10
    writer_c.last_offered_seq = 10

    async def open_writer_c(_key):
        # engine_c also holds control3 (its own run, another stream): only the moved control opens writer_c
        if _key != control.key:
            return None
        # Simulate RunLogWriter._open_stream stamping run-begin with engine_c.stamp_log_event
        begin_ev = engine_c.stamp_log_event({'event': 'apaevt_log', 'body': {'action': 'run-begin'}})
        writer_c.chapter_begin_seq = begin_ev['body']['logSeq']
        writer_c.last_seq = begin_ev['body']['logSeq']
        writer_c.last_offered_seq = begin_ev['body']['logSeq']
        engine_c._run_logs[control.key] = writer_c
        return writer_c

    engine_c._open_run_log = AsyncMock(side_effect=open_writer_c)
    c_pending = engine_c.build_event('apaevt_status_update', id=engine_c.id, body={'state': 3})
    assert c_pending['body']['logSeq'] == 1
    await engine_c._forward_task_event(EVENT_TYPE.SUMMARY, c_pending)
    assert writer_c.chapter_begin_seq >= 46
    assert broadcasted[-1]['body']['logSeq'] > writer_c.chapter_begin_seq

    # Also verify pending-event renumbering on external-teardown wait when replacement open fails
    control.draining.append(Drain(engine=engine_c, global_key=control.global_key, index_map=control.index_map))
    control.task = engine_d
    engine_d._holds[control.key] = engine_c._holds[control.key]
    writer_c.is_ending = True
    writer_c.last_offered_seq = 80

    async def wait_c_ended():
        writer_c.is_live = False
        run_log.WRITERS.pop(writer_c.key, None)

    writer_c.wait_ended = wait_c_ended
    monkeypatch.setattr(run_log, 'WRITERS', {writer_c.key: writer_c})
    engine_d._open_run_log = AsyncMock(return_value=None)
    d_pending = engine_d.build_event('apaevt_status_update', id=engine_d.id, body={'state': 3})
    assert d_pending['body']['logSeq'] == 1
    await engine_d._forward_task_event(EVENT_TYPE.SUMMARY, d_pending)
    assert broadcasted[-1]['body']['logSeq'] >= 81


@pytest.mark.asyncio
async def test_opener_delivery_timeout_aborts_and_cancels_stale_queued_sse(catalog, engines, monkeypatch):
    """When opener direct SSE exceeds CONST_EVENT_SEND_TIMEOUT behind slow sends, abort and suppress the stale SSE."""
    from types import SimpleNamespace

    # Each predecessor FLOW completes in 0.07s (well within 0.15s send timeout), while 3 predecessors (0.21s)
    # exceed the opener's 0.15s deadline so the opener-timeout cleanup runs rather than predecessor send-timeout.
    monkeypatch.setattr(task_server_module, 'CONST_EVENT_SEND_TIMEOUT', 0.15)
    monkeypatch.setattr(task_server_module, 'CONST_EVENT_INLINE_WAIT', 0.005)
    ts = _server()
    debug_msgs = []
    ts.debug_message = lambda msg: debug_msgs.append(msg)
    control = await _start(ts, _pipeline())
    opener = _task_listener(ts)
    opener._monitors = {'*': EVENT_TYPE.FLOW | EVENT_TYPE.SSE}
    aborted = []
    opener._transport = SimpleNamespace(abort=lambda: aborted.append('aborted'))

    flow_started = asyncio.Event()
    delivered = []

    async def slow_send(evt_name, id='', body=None):
        if evt_name == 'apaevt_flow':
            flow_started.set()
            await asyncio.sleep(0.07)
        delivered.append(evt_name)

    opener.send_event = AsyncMock(side_effect=slow_send)

    # Queue three slow-but-within-send-timeout predecessor flow deliveries ahead of the opener SSE
    await ts.broadcast_task_event(EVENT_TYPE.FLOW, control.key, {'event': 'apaevt_flow', 'body': {'seq': 1}})
    await asyncio.wait_for(flow_started.wait(), 1.0)
    await ts.broadcast_task_event(EVENT_TYPE.FLOW, control.key, {'event': 'apaevt_flow', 'body': {'seq': 2}})
    await ts.broadcast_task_event(EVENT_TYPE.FLOW, control.key, {'event': 'apaevt_flow', 'body': {'seq': 3}})

    # Opener direct SSE waits up to CONST_EVENT_SEND_TIMEOUT, times out, aborts conn, and cancels queued SSE
    await asyncio.wait_for(
        ts.broadcast_task_event(
            EVENT_TYPE.SSE, control.key, {'event': 'apaevt_sse', 'body': {'text': 'stale'}}, opener=1
        ),
        1.0,
    )
    assert aborted == ['aborted']
    assert 1 not in ts._delivery_queues()
    assert any('queued delivery did not complete within' in m and 'opener connection 1' in m for m in debug_msgs)
    assert any('opener delivery timeout' in m for m in debug_msgs)
    assert 'apaevt_flow' in delivered

    # Even after any in-flight predecessor finishes, the stale queued opener SSE must never be delivered
    await asyncio.sleep(0.10)
    assert 'apaevt_sse' not in delivered


@pytest.mark.asyncio
async def test_queued_running_snapshot_rechecks_subscription_before_sending(catalog, engines, monkeypatch):
    """Deferred TASK snapshot survives updates that retain TASK, but is suppressed after unsubscribe or TASK removal."""
    from types import SimpleNamespace

    monkeypatch.setattr(task_server_module, 'CONST_EVENT_SEND_TIMEOUT', 2.0)
    monkeypatch.setattr(task_server_module, 'CONST_EVENT_INLINE_WAIT', 0.005)
    ts = _server()
    control = await _start(ts, _pipeline())
    sub = _task_listener(ts)
    sub._connection_id = 1
    sub._client_info = {'name': 'test', 'version': '1.0'}
    sub._account_info = SimpleNamespace(userId=control.userId, endpoints=None, sysPermissions=[])
    sub._monitors = {'*': EVENT_TYPE.FLOW}
    sub._monitor_revisions = {'*': 1}
    sub._monitor_task_revisions = {'*': 1}
    sub._may_monitor = lambda *_a, **_kw: True
    sub.debug_message = lambda *_a, **_kw: None
    sub.get_connection_id = lambda: 1

    flow_entered = asyncio.Event()
    flow_gate = asyncio.Event()
    received = []

    async def gated_send(event='', id='', body=None):
        if event == 'apaevt_flow' and not flow_entered.is_set():
            flow_entered.set()
            await flow_gate.wait()
        received.append((event, (body or {}).get('action')))

    sub.send_event = AsyncMock(side_effect=gated_send)

    # 1. Explicit unsubscribe while queued suppresses the running snapshot
    await ts.broadcast_task_event(EVENT_TYPE.FLOW, control.key, {'event': 'apaevt_flow', 'body': {'seq': 0}})
    await asyncio.wait_for(flow_entered.wait(), 1.0)

    await sub.set_monitor(token='*', type=EVENT_TYPE.FLOW | EVENT_TYPE.TASK)
    await sub.set_monitor(token='*', type=EVENT_TYPE.NONE)

    state = ts._delivery_queues()[1]
    flow_gate.set()
    await asyncio.wait_for(state.task, 2.0)
    assert ('apaevt_task', 'running') not in received

    # 2. Follow-up subscription update that RETAINS TASK preserves the pending running snapshot
    received.clear()
    flow_entered.clear()
    flow_gate.clear()
    await sub.set_monitor(token='*', type=EVENT_TYPE.FLOW)
    await ts.broadcast_task_event(EVENT_TYPE.FLOW, control.key, {'event': 'apaevt_flow', 'body': {'seq': 1}})
    await asyncio.wait_for(flow_entered.wait(), 1.0)

    await sub.set_monitor(token='*', type=EVENT_TYPE.FLOW | EVENT_TYPE.TASK)
    # Merged update adds SUMMARY while keeping TASK -> must NOT discard the queued snapshot
    await sub.set_monitor(token='*', type=EVENT_TYPE.FLOW | EVENT_TYPE.TASK | EVENT_TYPE.SUMMARY)

    state2 = ts._delivery_queues()[1]
    flow_gate.set()
    await asyncio.wait_for(state2.task, 2.0)
    assert received.count(('apaevt_task', 'running')) == 1

    # 3. Removing TASK then re-enabling TASK suppresses the stale first snapshot and sends exactly one fresh snapshot
    received.clear()
    flow_entered.clear()
    flow_gate.clear()
    await sub.set_monitor(token='*', type=EVENT_TYPE.FLOW)
    await ts.broadcast_task_event(EVENT_TYPE.FLOW, control.key, {'event': 'apaevt_flow', 'body': {'seq': 2}})
    await asyncio.wait_for(flow_entered.wait(), 1.0)

    await sub.set_monitor(token='*', type=EVENT_TYPE.FLOW | EVENT_TYPE.TASK)
    await sub.set_monitor(token='*', type=EVENT_TYPE.FLOW)
    await sub.set_monitor(token='*', type=EVENT_TYPE.FLOW | EVENT_TYPE.TASK)

    state3 = ts._delivery_queues()[1]
    flow_gate.set()
    await asyncio.wait_for(state3.task, 2.0)
    assert received.count(('apaevt_task', 'running')) == 1
