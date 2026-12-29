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
One lifetime rule for every run.

- A control's own pipeline events are its activity, unless it runs on the
  deploy rail (a schedule's fire, a run-now), whose ttl is a run window.
- An engine's own clock moves on pipeline events only when it is private and
  not on the deploy rail: a shared engine counts requests only.
- A stop the user asks for waits for the engine's teardown; a ttl stop does not.
- At the ttl sweep an isolated control is kept while a connection of its
  caller monitors it, or while its caller profiles its engine and has a live
  connection (any of theirs). An engine with a profile open never stops for
  idleness. A profile session outlives the connection that opened it: any
  stop ends it.
"""

from __future__ import annotations

import asyncio
from typing import List
from unittest.mock import AsyncMock, MagicMock

import pytest
from rocketride import EVENT_TYPE

from ai.constants import CONST_ENGINE_IDLE_TTL
from ai.modules.task.commands.cmd_cprofile import CProfileCommands
from ai.modules.task.commands.cmd_monitor import MonitorCommands, owner_key, owner_wildcard_key
from ai.modules.task.task_engine import TaskEngine

from . import test_task_engine_sharing as sharing
from .test_task_engine_sharing import _caller, _copy, _pipeline, _rail_run, _server, _start

# The runtime-model fixtures, shared with the engine-sharing tests
catalog = sharing.catalog
clock = sharing.clock
engines = sharing.engines


# =============================================================================
# HELPERS
# =============================================================================


class _Conn(MonitorCommands, CProfileCommands):
    """A client connection's monitor and profiler halves, with no transport."""


def _connect(ts, user_id: str, connection_id: int) -> _Conn:
    """
    Register a signed-in connection of ``user_id`` on the server, as a client's open does.

    Args:
        ts: The server.
        user_id: The connection's user.
        connection_id: Its id (the key in the server's connection registry).

    Returns:
        The connection.
    """
    conn = _Conn.__new__(_Conn)
    conn._connection_id = connection_id
    conn._server = ts
    conn._account_info = _caller(user_id)
    conn._authenticated = True
    conn._client_ip = ''
    conn._client_info = {'name': 'test', 'version': '1.0'}
    conn._monitors = {}
    conn._task_order = asyncio.Lock()
    conn.get_connection_id = lambda: connection_id
    conn.build_response = lambda request, body=None: {'body': body}
    conn.verify_permission = lambda perm: None
    conn.verify_team_permission = lambda team_id, perm: None
    conn.debug_message = MagicMock()
    ts._connections[connection_id] = conn
    return conn


def _exact_key(control) -> str:
    """The monitor key a subscription to ``control`` by its token registers."""
    return owner_key(control.run_kind, control.owner_id, control.project_id, control.source, control.pinned_version)


def _answering(engine, sent: List[dict]) -> None:
    """
    Make ``engine`` answer profiler requests as an engine subprocess does, recording each request.

    Args:
        engine: The engine.
        sent: Receives every request sent to it.
    """

    async def send_data(request, *, stream=False):
        sent.append(request)
        if request.get('command') == 'rrext_cprofile_start':
            return {'body': {'status': 'started', 'session': 's'}}
        return {'body': {'status': 'stopped'}}

    engine.wait_for_running = AsyncMock()
    engine._send_data = send_data


async def _profile(conn, control) -> None:
    """Open a profile session on ``control``'s engine through ``conn``, as a client's proxied start does."""
    request = {'command': 'rrext_cprofile_start', 'arguments': {'target': control.control_id, 'session': 's'}}
    await CProfileCommands.on_rrext_cprofile_start(conn, request)


async def _stop_profile(conn, control) -> None:
    """End the profile session on ``control``'s engine through ``conn``, as a client's proxied stop does."""
    request = {'command': 'rrext_cprofile_stop', 'arguments': {'target': control.control_id}}
    await CProfileCommands.on_rrext_cprofile_stop(conn, request)


async def _sweeps(ts, clock, *, every: float, count: int) -> None:
    """Advance the clock ``count`` times by ``every`` seconds, with a ttl pass after each."""
    for _ in range(count):
        clock.advance(every)
        await ts._ttl_cycle()


async def _isolated(ts, *, user='user-a', ttl=60, pipeline=None):
    """An isolated sent run of ``user``: its engine is the caller's own."""
    control = await _start(ts, pipeline or _pipeline(), user=user, ttl=ttl, args=['--isolated'])
    assert control.isolated and not control.task.shared
    return control


def _expired(ts, control) -> bool:
    """Whether ``control`` lapsed: gone from the registry, or ended there for the cleanup pass to remove."""
    return ts._task_control.get(control.key) is not control or not control.live


# =============================================================================
# THE CLOCKS
# =============================================================================


@pytest.mark.asyncio
async def test_a_name_called_listener_lives_while_it_produces_events(catalog, engines, clock):
    """A name call of a scan or listener is no deploy-rail run: its own events keep the run and its engine."""
    ts = _server()
    run = await _rail_run(ts, trigger='submit', ttl=600)
    engine = run.task
    assert engine.self_driven and not engine.shared
    engine._forward_task_event = AsyncMock()

    # Two engine timers of work, an event every five minutes and no request at all
    for _ in range(6):
        clock.advance(300)
        await engine.on_event({'event': 'apaevt_status_message', 'body': {'message': 'listening'}})
        await ts._ttl_cycle()

    assert ts._task_control.get(run.key) is run
    assert engines == [] and engine.is_live

    # Its work stops: the run lapses on its own ttl and the engine stops with its last hold
    clock.advance(600)
    await ts._ttl_cycle()
    assert engines == [(engine, 'ttl')]


@pytest.mark.asyncio
@pytest.mark.parametrize('trigger', ['schedule', 'manual'])
async def test_a_schedule_keeps_its_run_window_whatever_its_events(catalog, engines, clock, trigger):
    """A scheduled fire or a run-now runs for its window: its events move neither its control's clock nor its engine's."""
    ts = _server()
    run = await _rail_run(ts, trigger=trigger, ttl=4 * CONST_ENGINE_IDLE_TTL)
    engine = run.task
    engine._forward_task_event = AsyncMock()

    # Busy for the whole window
    for _ in range(39):
        clock.advance(CONST_ENGINE_IDLE_TTL / 10)
        await engine.on_event({'event': 'apaevt_status_message', 'body': {'message': 'scanning'}})
        await ts._ttl_cycle()
    assert engines == [] and engine.is_live
    assert engine.last_pipeline_event == 0.0

    # The window closes on time
    clock.advance(CONST_ENGINE_IDLE_TTL / 10)
    await ts._ttl_cycle()
    assert engines == [(engine, 'ttl')]


@pytest.mark.asyncio
async def test_a_shared_engines_events_hold_nothing_up(catalog, engines, clock):
    """One caller's chatty pipeline never holds a shared engine up: it stops on its timer; the control's own clock moves."""
    ts = _server()
    control = await _start(ts, _pipeline(), user='user-a', ttl=24 * 3600)
    engine = control.task
    assert engine.shared and not engine.self_driven
    engine._forward_task_event = AsyncMock()
    ts.trace_owners.claim(engine.trace_ref(7), control.key, 1)

    # Its tree's events and the engine's untagged status every five minutes, for one engine timer
    for _ in range(3):
        clock.advance(CONST_ENGINE_IDLE_TTL / 3)
        await engine.on_event({'event': 'apaevt_sse', 'body': {'traceId': 7, 'type': 'progress'}})
        await engine.on_event({'event': 'apaevt_status_message', 'body': {'message': 'working'}})
        assert control.idle_seconds() == 0.0
        await ts._ttl_cycle()

    assert engines == [(engine, 'ttl')]
    assert control.dormant and ts._task_control[control.key] is control


@pytest.mark.asyncio
async def test_an_isolated_runs_events_keep_its_private_engine(catalog, engines, clock):
    """A private engine that is not on the deploy rail counts its pipeline events as its own activity."""
    ts = _server()
    control = await _isolated(ts, ttl=24 * 3600)
    engine = control.task
    engine._forward_task_event = AsyncMock()

    for _ in range(6):
        clock.advance(CONST_ENGINE_IDLE_TTL / 2)
        await engine.on_event({'event': 'apaevt_status_message', 'body': {'message': 'working'}})
        await ts._ttl_cycle()

    assert engines == [] and engine.is_live


# =============================================================================
# STOP
# =============================================================================


@pytest.fixture
def teardowns(monkeypatch) -> List[TaskEngine]:
    """Record every engine whose teardown a stop waits for."""
    waited: List[TaskEngine] = []

    async def terminated(self):
        waited.append(self)

    monkeypatch.setattr(TaskEngine, 'wait_terminated', terminated)
    return waited


@pytest.mark.asyncio
async def test_a_user_stop_of_a_published_run_waits_for_its_teardown(catalog, engines, teardowns):
    """Stop means gone for every run: the published run's stop waits for the teardown, then the control goes."""
    ts = _server()
    run = await _rail_run(ts, trigger='submit', ttl=600, source='webhook_1')
    engine = run.task

    assert await ts.stop_task(run.key) is True

    assert teardowns == [engine]
    assert run.key not in ts._task_control


@pytest.mark.asyncio
async def test_a_user_stop_of_a_sent_run_waits_for_its_teardown(catalog, engines, teardowns):
    """A sent run's stop waits for the teardown, then the control goes."""
    ts = _server()
    control = await _start(ts, _pipeline(), user='user-a')
    engine = control.task

    assert await ts.stop_task(control.key) is True

    assert teardowns == [engine]
    assert ts._task_control == {}


@pytest.mark.asyncio
async def test_a_ttl_stop_does_not_wait_for_the_teardown(catalog, engines, clock, teardowns):
    """A run that lapsed on its ttl stops its engine without waiting; the cleanup pass removes the control."""
    ts = _server()
    control = await _start(ts, _pipeline(), user='user-a', ttl=60)
    engine = control.task

    clock.advance(60)
    await ts._ttl_cycle()
    await asyncio.gather(*list(ts._ttl_stops))

    assert engines == [(engine, 'ttl')]
    assert teardowns == []
    assert ts._task_control.get(control.key) is control and not control.live


# =============================================================================
# ISOLATED RUNS: KEPT WHILE WATCHED
# =============================================================================


@pytest.mark.asyncio
@pytest.mark.parametrize('form', ['exact', 'project-wildcard', 'pipe'])
async def test_an_isolated_run_is_kept_while_its_caller_monitors_it(catalog, engines, clock, form):
    """A monitor of the caller that names the run keeps it past its ttl, one ttl at a time."""
    ts = _server()
    control = await _isolated(ts, ttl=60)
    conn = _connect(ts, 'user-a', 1)
    key = {
        'exact': _exact_key(control),
        'project-wildcard': owner_wildcard_key(control.run_kind, control.owner_id, control.project_id),
        'pipe': f'{_exact_key(control)}.3',
    }[form]
    conn._monitors[key] = EVENT_TYPE.SUMMARY

    await _sweeps(ts, clock, every=60, count=10)
    assert ts._task_control.get(control.key) is control

    # The monitor goes: the next sweep lets the run expire
    conn._monitors.clear()
    await _sweeps(ts, clock, every=60, count=1)
    assert _expired(ts, control)


@pytest.mark.asyncio
async def test_an_isolated_run_is_not_kept_by_the_wildcard_monitor(catalog, engines, clock):
    """The bare '*' subscription watches everything and so names no run: it keeps none."""
    ts = _server()
    control = await _isolated(ts, ttl=60)
    _connect(ts, 'user-a', 1)._monitors['*'] = EVENT_TYPE.ALL

    await _sweeps(ts, clock, every=60, count=1)

    assert _expired(ts, control)


@pytest.mark.asyncio
async def test_an_isolated_run_is_not_kept_by_another_users_monitor(catalog, engines, clock):
    """Only the caller's own connections keep the caller's isolated run."""
    ts = _server()
    control = await _isolated(ts, ttl=60)
    _connect(ts, 'user-b', 1)._monitors[_exact_key(control)] = EVENT_TYPE.SUMMARY

    await _sweeps(ts, clock, every=60, count=1)

    assert _expired(ts, control)


@pytest.mark.asyncio
async def test_a_monitor_leaves_with_its_connection_and_the_run_then_expires(catalog, engines, clock):
    """Closing the caller's connection drops its monitors: the next sweep lets the isolated run expire."""
    ts = _server()
    control = await _isolated(ts, ttl=60)
    conn = _connect(ts, 'user-a', 1)
    conn._monitors[_exact_key(control)] = EVENT_TYPE.SUMMARY

    await _sweeps(ts, clock, every=60, count=3)
    assert ts._task_control.get(control.key) is control

    await ts._dapbase_on_disconnected(conn)
    assert 1 not in ts._connections

    await _sweeps(ts, clock, every=60, count=1)
    assert _expired(ts, control)


@pytest.mark.asyncio
async def test_an_isolated_run_is_kept_while_its_caller_profiles_it(catalog, engines, clock):
    """An open profile session of the caller on the run's engine keeps the isolated run past its ttl."""
    ts = _server()
    control = await _isolated(ts, ttl=60)
    _answering(control.task, [])
    conn = _connect(ts, 'user-a', 1)
    await _profile(conn, control)

    await _sweeps(ts, clock, every=60, count=10)

    assert ts._task_control.get(control.key) is control
    assert engines == []


@pytest.mark.asyncio
async def test_a_run_that_is_not_isolated_expires_whatever_watches_it(catalog, engines, clock):
    """A shared-engine run, and a scan on its own engine, lapse on their ttl though their caller monitors and profiles them."""
    ts = _server()
    shared = await _start(ts, _pipeline(), user='user-a', ttl=60)
    scan = await _start(ts, _copy(), user='user-a', ttl=60, source='prompt_1')
    assert not shared.isolated and not scan.isolated and not scan.task.shared
    conn = _connect(ts, 'user-a', 1)
    conn._monitors[_exact_key(shared)] = EVENT_TYPE.SUMMARY
    conn._monitors[_exact_key(scan)] = EVENT_TYPE.SUMMARY
    _answering(scan.task, [])
    await _profile(conn, scan)

    await _sweeps(ts, clock, every=60, count=1)

    assert _expired(ts, shared)
    assert _expired(ts, scan)


# =============================================================================
# PROFILING
# =============================================================================


@pytest.mark.asyncio
async def test_an_engine_with_a_profile_open_is_not_stopped_for_idleness(catalog, engines, clock):
    """The engine of an open profile session never stops on its inactivity timer."""
    ts = _server()
    control = await _isolated(ts, ttl=24 * 3600)
    engine = control.task
    _answering(engine, [])
    await _profile(_connect(ts, 'user-a', 1), control)

    await _sweeps(ts, clock, every=CONST_ENGINE_IDLE_TTL, count=3)

    assert engines == [] and engine.is_live and not control.dormant


@pytest.mark.asyncio
async def test_a_profile_outlives_the_connection_that_started_it_and_a_stop_from_another_ends_it(
    catalog, engines, clock
):
    """The CLI profiles across invocations: a start's connection closes, a later one stops the session."""
    ts = _server()
    control = await _isolated(ts, ttl=24 * 3600)
    engine = control.task
    sent: List[dict] = []
    _answering(engine, sent)
    starter = _connect(ts, 'user-a', 1)
    await _profile(starter, control)

    # The starting invocation ends: the engine is told nothing, and its session stays open
    await ts._dapbase_on_disconnected(starter)
    assert [request['command'] for request in sent] == ['rrext_cprofile_start']
    assert engine.profiling == 'user-a'
    await _sweeps(ts, clock, every=CONST_ENGINE_IDLE_TTL, count=1)
    assert engines == [] and engine.is_live

    # A later invocation stops it; the engine then idles out as any other
    await _stop_profile(_connect(ts, 'user-a', 2), control)
    assert [request['command'] for request in sent] == ['rrext_cprofile_start', 'rrext_cprofile_stop']
    assert engine.profiling is None
    await _sweeps(ts, clock, every=CONST_ENGINE_IDLE_TTL, count=1)
    assert engines == [(engine, 'ttl')]


@pytest.mark.asyncio
async def test_an_isolated_run_is_kept_while_its_profiler_has_any_live_connection_and_lapses_with_none(
    catalog, engines, clock
):
    """The session's user keeps the run while any connection of theirs is open; with none it ages and ends."""
    ts = _server()
    control = await _isolated(ts, ttl=60)
    _answering(control.task, [])
    starter = _connect(ts, 'user-a', 1)
    other = _connect(ts, 'user-a', 2)
    await _profile(starter, control)

    # The starting connection closes; another of the same user stays: kept
    await ts._dapbase_on_disconnected(starter)
    await _sweeps(ts, clock, every=60, count=5)
    assert ts._task_control.get(control.key) is control and control.live

    # Another user's live connection keeps nothing; with none of the profiler's left the run lapses
    _connect(ts, 'user-b', 3)
    await ts._dapbase_on_disconnected(other)
    await _sweeps(ts, clock, every=60, count=1)
    assert _expired(ts, control)


@pytest.mark.asyncio
async def test_the_close_of_a_connection_that_never_signed_in_is_an_operators_event(catalog, engines, clock):
    """Red while that close was sent with no user and no operator flag: every DASHBOARD subscriber was told of it.

    A wildcard DASHBOARD subscription needs task.monitor and no more, and an event with no user is
    filtered by no account. So the close of a connection that belongs to no account goes to operators
    only, as a failed sign-in does; the close of a signed-in connection goes to its own user.
    """
    ts = _server()
    told = []

    async def record(type, event, user_id=None, org_id=None, operator=False):
        told.append((event['body']['action'], event['body']['connectionId'], user_id, operator))

    ts.broadcast_server_event = record
    signed_in = _connect(ts, 'user-a', 1)
    never_signed_in = _connect(ts, 'user-b', 2)
    never_signed_in._account_info = None

    await ts._dapbase_on_disconnected(signed_in)
    await ts._dapbase_on_disconnected(never_signed_in)

    assert told == [('connection_removed', 1, 'user-a', False), ('connection_removed', 2, None, True)]
