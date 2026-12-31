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

"""Event and log isolation on a shared engine (plan 7.5, S14): routing by traceId, the OPS stream, per-control status.

Two users on ONE engine: a holder sees its own request trees' flow and SSE
only, engine-level output goes to the ops stream, every holder's status is
projected to its own counts and the engine's availability, and the connection
that opened a binding is delivered first.
"""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from rocketride import EVENT_TYPE, TASK_STATE

from ai.account.models import AccountInfo
from ai.constants import CONST_BINDING_GRACE_SECONDS
from ai.modules.task.commands.cmd_data import DataCommands
from ai.modules.task.commands.cmd_monitor import MonitorCommands
from ai.modules.task.task_control import STATUS_ASLEEP, STATUS_STARTING_CUSTOM_NODES, ControlStats, TaskControl
from ai.modules.task.task_credentials import CredentialDecl
from ai.modules.task.task_engine import TaskEngine
from ai.modules.task.task_server import TaskServer
from ai.modules.task.trace_owner import TraceOwners
from ai.modules.task.types import EngineState

from . import test_task_engine_sharing as sharing
from .test_task_engine_sharing import _caller, _data_conn, _pipeline, _publish, _server, _start, frame_written

catalog = sharing.catalog
engines = sharing.engines

# =============================================================================
# HELPERS
# =============================================================================


async def _two_holders(ts, *, shared=False):
    """Two controls on ONE engine.

    Private: one owner Plays one shape isolated under two project ids. ``shared``: two
    users' controls on the published rung hold the shape's one bare-keyed
    engine (plan 7.2), so the routing rules of a shared engine (plan 7.5) are
    exercised on a real one.
    """
    if shared:
        a = await _publish(ts, _pipeline(), user='user-a')
        b = await _publish(ts, _pipeline(project_id='docBrainCopy'), user='user-b')
    else:
        a = await _start(ts, _pipeline(), user='user-a', args=['--isolated'])
        b = await _start(ts, _pipeline(project_id='docBrainCopy'), user='user-a', args=['--isolated'])
    assert a.task is b.task and a.task.shared is shared
    return a, b


def _capture(ts):
    """Record every task and server broadcast the server makes."""
    ts.broadcast_task_event = AsyncMock()
    ts.broadcast_server_event = AsyncMock()
    return ts.broadcast_task_event, ts.broadcast_server_event


def _unlogged(engine):
    """No run-log store in these tests: every holder is marked unlogged up front."""
    engine._run_log_failed = set(engine.holds)


# =============================================================================
# TRACE OWNERS
# =============================================================================


def test_a_claimed_tree_belongs_to_its_control_until_released_and_for_the_grace_after():
    owners = TraceOwners()
    owners.claim('1.1.7', 'dev.user-a.acme.docBrain.webhook_1', 42)

    live = owners.owner('1.1.7')
    assert (live.control_key, live.conn_id, live.late) == ('dev.user-a.acme.docBrain.webhook_1', 42, False)

    owners.release('1.1.7', now=1000.0)
    late = owners.owner('1.1.7', now=1000.0 + CONST_BINDING_GRACE_SECONDS / 2)
    assert late.late is True and late.control_key == 'dev.user-a.acme.docBrain.webhook_1'
    assert owners.owner('1.1.7', now=1000.0 + CONST_BINDING_GRACE_SECONDS) is None
    assert owners.owner('nope') is None


def test_a_tree_never_changes_hands_and_a_gone_control_takes_its_trees():
    owners = TraceOwners()
    owners.claim('1.1.7', 'ctrl-a', 1)
    owners.claim('1.1.7', 'ctrl-b', 2)
    assert owners.owner('1.1.7').control_key == 'ctrl-a'

    owners.claim('1.1.8', 'ctrl-a', 1)
    owners.release('1.1.8', now=5.0)
    owners.forget_control('ctrl-a')
    assert owners.owner('1.1.7') is None and owners.owner('1.1.8', now=5.0) is None and len(owners) == 0


def test_trace_owners_sweep_expires_monotonic_prefix_rerelease_and_out_of_order():
    """sweep() retires expired entries in order, moves re-released ids to tail, and handles out-of-order timestamps."""
    owners = TraceOwners()
    # Claim and release 1.1.1 at t=100, 1.1.2 at t=101, then re-release 1.1.1 at t=103
    owners.claim('1.1.1', 'ctrl-a', 1)
    owners.release('1.1.1', now=100.0)
    owners.claim('1.1.2', 'ctrl-a', 1)
    owners.release('1.1.2', now=101.0)
    owners.claim('1.1.1', 'ctrl-a', 1)
    owners.release('1.1.1', now=103.0)

    # At t = 101.0 + grace: 1.1.2 must be swept, while re-released 1.1.1 stays alive
    t_expire_2 = 101.0 + CONST_BINDING_GRACE_SECONDS
    owners.sweep(now=t_expire_2)
    assert '1.1.2' not in owners._released
    assert owners.owner('1.1.1', now=t_expire_2) is not None

    # Out-of-order synthetic timestamp still sweeps accurately and restores ordered mode when drained
    owners.claim('1.1.3', 'ctrl-a', 1)
    owners.release('1.1.3', now=102.0)  # earlier than 103.0
    assert owners._released_ordered is False
    owners.sweep(now=102.0 + CONST_BINDING_GRACE_SECONDS)
    assert '1.1.3' not in owners._released
    assert '1.1.1' in owners._released
    owners.sweep(now=103.0 + CONST_BINDING_GRACE_SECONDS)
    assert not owners._released
    assert owners._released_ordered is True

    # Sustained steady-state expiration across 2x grace window keeps released set bounded
    for i in range(40):
        tid = f'2.1.{i}'
        owners.claim(tid, 'ctrl-a', 1)
        owners.release(tid, now=200.0 + i * (CONST_BINDING_GRACE_SECONDS / 10.0))
    assert len(owners._released) <= 11
    # Bulk burst expiration drains cleanly
    owners.sweep(now=200.0 + 10.0 * CONST_BINDING_GRACE_SECONDS)
    assert not owners._released


# =============================================================================
# ROUTING BY TRACE ID
# =============================================================================


@pytest.mark.asyncio
async def test_a_pipe_tagged_event_reaches_the_trees_owner_only_opener_first(catalog, engines):
    """An SSE of A's request goes to A's control alone, with A's opener connection named."""
    ts = _server()
    a, b = await _two_holders(ts)
    task_events, _ops = _capture(ts)
    engine = a.task
    _unlogged(engine)
    ts.trace_owners.claim(a.task.trace_ref(7), a.key, 11)

    await engine._forward_task_event(EVENT_TYPE.SSE, {'event': 'apaevt_sse', 'body': {'traceId': 7, 'type': 'x'}})

    task_events.assert_awaited_once()
    kwargs = task_events.await_args.kwargs
    assert kwargs['key'] == a.key and kwargs['opener'] == 11
    assert kwargs['event']['body']['controlId'] == a.key
    assert kwargs['event']['body']['traceId'] == a.task.trace_ref(7)
    assert 'late' not in kwargs['event']['body']


@pytest.mark.asyncio
async def test_a_late_event_within_the_grace_still_reaches_its_owner_stamped_late(catalog, engines):
    ts = _server()
    a, _b = await _two_holders(ts)
    task_events, _ops = _capture(ts)
    _unlogged(a.task)
    ts.trace_owners.claim(a.task.trace_ref(7), a.key, 11)
    ts.trace_owners.release(a.task.trace_ref(7))

    await a.task._forward_task_event(EVENT_TYPE.SSE, {'event': 'apaevt_sse', 'body': {'traceId': 7, 'type': 'x'}})

    body = task_events.await_args.kwargs['event']['body']
    assert body['controlId'] == a.key and body['late'] is True


@pytest.mark.asyncio
@pytest.mark.parametrize('shared', [True, False])
async def test_a_late_event_within_grace_reaches_owner_after_move_off_engine(catalog, engines, shared):
    """After a move drops A's hold on the old engine, A's late event still routes to A only (R04-C04-07-b1)."""
    ts = _server()
    a, b = await _two_holders(ts, shared=shared)
    old_engine = a.task
    task_events, ops = _capture(ts)
    _unlogged(old_engine)
    ref = old_engine.trace_ref(7)
    ts.trace_owners.claim(ref, a.key, 11)
    ts.trace_owners.release(ref)
    old_engine.release(a.key)
    assert a.key not in old_engine.holds and b.key in old_engine.holds

    await old_engine._forward_task_event(EVENT_TYPE.SSE, {'event': 'apaevt_sse', 'body': {'traceId': 7, 'type': 'x'}})

    ops.assert_not_awaited()
    task_events.assert_awaited_once()
    kwargs = task_events.await_args.kwargs
    assert kwargs['key'] == a.key and kwargs['opener'] == 11
    assert kwargs['event']['body']['controlId'] == a.key and kwargs['event']['body']['late'] is True
    assert old_engine._event_masking_keys({'traceId': 7}) == [a.key]


@pytest.mark.asyncio
async def test_an_event_of_a_released_tree_goes_to_ops_on_a_shared_engine_never_to_the_next_holder(catalog, engines):
    ts = _server()
    a, _b = await _two_holders(ts, shared=True)
    task_events, ops = _capture(ts)
    _unlogged(a.task)
    ts.trace_owners.claim(a.task.trace_ref(7), a.key, 11)
    ts.trace_owners.release(a.task.trace_ref(7), now=time.monotonic() - CONST_BINDING_GRACE_SECONDS - 1)

    await a.task._forward_task_event(EVENT_TYPE.SSE, {'event': 'apaevt_sse', 'body': {'traceId': 7, 'type': 'x'}})

    task_events.assert_not_awaited()
    ops.assert_awaited_once()
    event_type, event = ops.await_args.args
    assert event_type is EVENT_TYPE.OPS and event['event'] == 'apaevt_ops'
    assert (event['body']['kind'], event['body']['engineKey']) == ('apaevt_sse', a.task.engine_key)


@pytest.mark.asyncio
async def test_on_a_private_engine_an_unowned_binding_is_the_owners(catalog, engines):
    """A scan source's own getPipe has no record: on a (hash, owner) engine its events are the owner's."""
    ts = _server()
    control = await _start(
        ts, _pipeline(extra={'id': 'local_1', 'provider': 'rocketride.local_tool', 'config': {}}), args=['--isolated']
    )
    assert not control.task.shared
    task_events, ops = _capture(ts)
    _unlogged(control.task)

    await control.task._forward_task_event(EVENT_TYPE.SSE, {'event': 'apaevt_sse', 'body': {'traceId': 9}})

    assert task_events.await_args.kwargs['key'] == control.key
    ops.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_forgotten_controls_in_flight_tree_never_leaks_to_another_holder_on_private_engine(catalog, engines):
    """Terminating control A mid-request routes A's remaining events to ops, never to control B on the same private engine."""
    ts = _server()
    a, b = await _two_holders(ts, shared=False)
    assert not a.task.shared and a.task is b.task
    engine = a.task
    task_events, ops = _capture(ts)
    _unlogged(engine)

    # 1. Server-numbered trace whose owner is forgotten (and released from holds): stays out of B even past grace.
    n = engine.next_trace()
    wire = engine.trace_ref(n)
    ts.trace_owners.claim(wire, a.key, 11)
    ts.trace_owners.forget_control(a.key, now=1.0)
    engine.release(a.key)
    await engine._forward_task_event(EVENT_TYPE.FLOW, {'event': 'apaevt_flow', 'body': {'traceId': n, 'op': 'leave'}})
    task_events.assert_not_awaited()
    assert ops.await_count == 1

    # 2. Directly claimed trace (outside next_trace) whose owner was forgotten: also routes to ops, not B.
    ts.trace_owners.claim(engine.trace_ref(99), a.key, 11)
    ts.trace_owners.forget_control(a.key)
    await engine._forward_task_event(EVENT_TYPE.SSE, {'event': 'apaevt_sse', 'body': {'traceId': 99, 'type': 'x'}})
    task_events.assert_not_awaited()
    assert ops.await_count == 2

    # 3. Known owner that no longer holds this engine: also routes to ops, never falls back to B.
    ts.trace_owners.claim(engine.trace_ref(100), a.key, 11)
    await engine._forward_task_event(EVENT_TYPE.SSE, {'event': 'apaevt_sse', 'body': {'traceId': 100, 'type': 'x'}})
    task_events.assert_not_awaited()
    assert ops.await_count == 3


# =============================================================================
# ENGINE-LEVEL OUTPUT
# =============================================================================


@pytest.mark.asyncio
async def test_engine_level_output_of_a_shared_engine_is_ops_only(catalog, engines):
    """Counts, errors, bare output and the debugger channel never reach a holder of a shared engine."""
    ts = _server()
    a, _b = await _two_holders(ts, shared=True)
    task_events, ops = _capture(ts)
    _unlogged(a.task)

    await a.task._forward_task_event(EVENT_TYPE.DETAIL, {'event': 'apaevt_status_error', 'body': {'message': 'boom'}})
    await a.task._forward_task_event(EVENT_TYPE.OUTPUT, {'event': 'output', 'body': {'output': 'print()'}})

    task_events.assert_not_awaited()
    assert [c.args[1]['body']['kind'] for c in ops.await_args_list] == ['apaevt_status_error', 'output']


@pytest.mark.asyncio
async def test_stamped_status_user_on_a_shared_engine_is_ops_only(catalog, engines):
    """Stamped apaevt_status_user notes on a shared engine go only to ops, never to the holder or its run log."""
    ts = _server()
    a, _b = await _two_holders(ts, shared=True)
    task_events, ops = _capture(ts)

    appended = []

    class CaptureWriter:
        last_offered_seq = 0
        is_live = True
        seal_scope = ('', '')

        def append(self, event):
            appended.append(event)

    async def run_log_for(_key):
        return CaptureWriter()

    a.task._run_log_for = run_log_for
    wire_trace = a.task.trace_ref(10)
    ts.trace_owners.claim(wire_trace, a.key, conn_id=42)

    await a.task._forward_task_event(
        EVENT_TYPE.DETAIL,
        {'event': 'apaevt_status_user', 'body': {'traceId': 10, 'notes': [{'nodeId': 'probe_1', 'note': 'internal'}]}},
    )

    task_events.assert_not_awaited()
    assert appended == []
    assert [c.args[1]['body']['kind'] for c in ops.await_args_list] == ['apaevt_status_user']


@pytest.mark.asyncio
async def test_stamped_status_user_on_a_private_engine_routes_to_trace_owner_only(catalog, engines):
    """Stamped apaevt_status_user notes on a private engine still route only to the owning control."""
    ts = _server()
    a, _b = await _two_holders(ts, shared=False)
    task_events, ops = _capture(ts)
    _unlogged(a.task)

    wire_trace = a.task.trace_ref(10)
    ts.trace_owners.claim(wire_trace, a.key, conn_id=42)

    await a.task._forward_task_event(
        EVENT_TYPE.DETAIL,
        {
            'event': 'apaevt_status_user',
            'body': {'traceId': 10, 'notes': [{'nodeId': 'probe_1', 'note': 'owner-only'}]},
        },
    )

    assert [c.kwargs['key'] for c in task_events.await_args_list] == [a.key]
    ops.assert_not_awaited()


@pytest.mark.asyncio
async def test_engine_level_output_of_a_private_engine_reaches_its_owners_controls(catalog, engines):
    ts = _server()
    control = await _start(
        ts, _pipeline(extra={'id': 'local_1', 'provider': 'rocketride.local_tool', 'config': {}}), args=['--isolated']
    )
    task_events, ops = _capture(ts)
    _unlogged(control.task)

    await control.task._forward_task_event(
        EVENT_TYPE.DETAIL, {'event': 'apaevt_status_error', 'body': {'message': 'x'}}
    )

    assert task_events.await_args.kwargs['key'] == control.key
    ops.assert_not_awaited()


@pytest.mark.asyncio
async def test_every_holder_gets_its_own_projected_status(catalog, engines):
    """Status reaches both holders; each sees its own counts and the engine's availability, never the engine's totals."""
    ts = _server()
    a, b = await _two_holders(ts, shared=True)
    task_events, ops = _capture(ts)
    _unlogged(a.task)
    a.stats = ControlStats(totalCount=3, completedCount=2, failedCount=1, completedSize=200, failedSize=50)
    status = {
        'event': 'apaevt_status_update',
        'body': {'completedCount': 99, 'errors': ['engine wide'], 'rateCount': 7},
    }

    await a.task._forward_task_event(EVENT_TYPE.SUMMARY, status)

    bodies = {c.kwargs['key']: c.kwargs['event']['body'] for c in task_events.await_args_list}
    assert set(bodies) == {a.key, b.key}
    assert (bodies[a.key]['completedCount'], bodies[a.key]['failedCount']) == (2, 1)
    assert bodies[b.key]['completedCount'] == 0
    assert all(body['errors'] == [] and body['rateCount'] == 0 for body in bodies.values())
    assert all(body['engine']['availability'] == 'running' for body in bodies.values())
    ops.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('shared', [True, False], ids=['shared-engine', 'private-engine'])
async def test_a_shared_engines_status_record_says_so_and_the_live_copies_do_not(catalog, engines, shared):
    """The run log's one status record of a continuum carries the additive ``shared`` stamp on a shared engine only (F74); what each control is delivered is unchanged."""
    ts = _server()
    a, b = await _two_holders(ts, shared=shared)
    task_events, _ = _capture(ts)
    appended = []

    class OneContinuum:
        """Both holders' runs on one writer: the stream records the status once."""

        last_offered_seq = 0
        # Open: the forward appends through it without resolving it again
        is_live = True

        def append(self, event):
            appended.append(event)

    writer = OneContinuum()

    async def run_log_for(key):
        return writer

    a.task._run_log_for = run_log_for
    a.stats = ControlStats(totalCount=3, completedCount=2)
    status = {'event': 'apaevt_status_update', 'body': {'completedCount': 99, 'rateCount': 7}}

    await a.task._forward_task_event(EVENT_TYPE.SUMMARY, status)

    live = {c.kwargs['key']: c.kwargs['event']['body'] for c in task_events.await_args_list}
    assert set(live) == {a.key, b.key}
    assert all('shared' not in body for body in live.values())
    assert len(appended) == 1
    logged = appended[0]['body']
    if shared:
        assert logged['shared'] is True
    else:
        assert 'shared' not in logged
    # The record is the recorded control's own copy, with the stamp and nothing else added
    recorded = {key: value for key, value in logged.items() if key != 'shared'}
    assert recorded == live[logged['controlId']]


def test_project_status_passes_a_private_engines_counts_through_with_the_availability():
    control = TaskControl()
    control.task = SimpleNamespace(dormant_reason=None, state=None, is_live=True)
    control.engine_starting = False
    body = control.project_status({'completedCount': 5, 'errors': ['e']}, shared=False)
    assert body['completedCount'] == 5 and body['errors'] == ['e'] and 'availability' in body['engine']


@pytest.mark.parametrize('shared', [True, False], ids=['shared-engine', 'private-engine'])
def test_project_status_counts_the_controls_own_requests_still_in_flight(shared):
    control = TaskControl()
    control.task = SimpleNamespace(dormant_reason=None, state=None, is_live=True)
    control.engine_starting = False
    control.stats = ControlStats(totalCount=4, completedCount=2, failedCount=1)
    assert control.project_status({'totalCount': 99}, shared=shared)['inFlightCount'] == 1
    control.stats.completedCount += 1
    assert control.project_status({'totalCount': 99}, shared=shared)['inFlightCount'] == 0


def test_project_status_scrubs_a_shared_engines_diagnostics_metrics_and_tokens():
    """A holder of a shared engine sees its own counts; the engine's resource and token totals are platform signal."""
    control = TaskControl()
    control.task = SimpleNamespace(dormant_reason=None, state=None, is_live=True)
    control.engine_starting = False
    status = {'completedCount': 5, 'errors': ['e'], 'metrics': {'cpu_percent': 50.0}, 'tokens': {'total': 9.0}}
    body = control.project_status(status, shared=True)
    assert body['completedCount'] == 0 and body['errors'] == []
    assert body['metrics']['cpu_percent'] == 0.0 and body['tokens']['total'] == 0.0


@pytest.mark.parametrize('shared', [True, False], ids=['shared-engine', 'private-engine'])
def test_a_run_with_custom_nodes_says_what_it_waits_for(shared):
    control = TaskControl()
    control.task = SimpleNamespace(dormant_reason=None, state=None, is_live=True, nodes={'acme.echo': 1})
    control.engine_starting = False

    def line(state):
        return control.project_status({'state': state.value, 'status': ''}, shared=shared)['status']

    assert line(TASK_STATE.STARTING) == line(TASK_STATE.INITIALIZING) == STATUS_STARTING_CUSTOM_NODES
    assert line(TASK_STATE.RUNNING) == ''
    # Its engine stopped, and the next request starts it: idle, then after a crash
    control.task.state, control.task.dormant_reason = EngineState.STOPPED, 'ttl'
    assert line(TASK_STATE.CANCELLED) == STATUS_ASLEEP
    control.task.dormant_reason = 'crash'
    control.task.holder_exit_text = lambda: 'The pipeline ran out of memory'
    assert line(TASK_STATE.CANCELLED) == 'The pipeline ran out of memory. The next request starts it again'
    control.task.nodes = {}
    assert line(TASK_STATE.STARTING) == line(TASK_STATE.CANCELLED) == ''


def test_a_shared_engines_holder_sees_its_own_requests_in_flight_never_the_engines_count():
    """The engine's figure counts every holder's requests: a holder reads its own; a private engine's passes through."""
    control = TaskControl()
    control.key = 'ctrl-a'
    control.task = SimpleNamespace(
        dormant_reason=None,
        state=None,
        is_live=True,
        control_in_flight=lambda key: {'ctrl-a': 2}.get(key, 0),
    )
    control.engine_starting = False

    assert control.project_status({'requestsInFlight': 7}, shared=True)['requestsInFlight'] == 2
    assert control.project_status({'requestsInFlight': 7}, shared=False)['requestsInFlight'] == 7
    control.key = 'ctrl-b'
    assert control.project_status({'requestsInFlight': 7}, shared=True)['requestsInFlight'] == 0
    # The engine that emits a status passes its own count: the control may be on another engine by now
    assert control.project_status({'requestsInFlight': 7}, shared=True, in_flight=5)['requestsInFlight'] == 5
    assert control.project_status({'requestsInFlight': 7}, shared=True, in_flight=0)['requestsInFlight'] == 0


def test_a_shared_engines_holder_sees_its_own_tokens_never_the_engines_sum():
    """R107: the tokens are the holder's own share, through every projection of the status."""
    own = {
        'cpu_utilization': 0.2,
        'cpu_memory': 0.0,
        'gpu_memory': 0.0,
        'gpu_inference': 1.0,
        'custom': {},
        'total': 1.2,
    }
    control = TaskControl()
    control.key = 'ctrl-a'
    control.task = SimpleNamespace(
        dormant_reason=None,
        state=None,
        is_live=True,
        shared=True,
        control_tokens=lambda key: own if key == 'ctrl-a' else None,
        control_advisory=lambda key: None,
        get_status=lambda: SimpleNamespace(model_dump=lambda: {'tokens': {'total': 9.0}}),
    )
    control.engine_starting = False

    assert control.project_status({'tokens': {'total': 9.0}}, shared=True, tokens=own)['tokens'] == own
    assert control.own_tokens() == own
    assert control.status_view()['tokens'] == own
    # A private engine's tokens are its owner's own work and pass through
    control.task.shared = False
    assert control.own_tokens() is None
    assert control.project_status({'tokens': {'total': 9.0}}, shared=False, tokens=own)['tokens'] == {'total': 9.0}


@pytest.mark.parametrize('shared', [True, False], ids=['shared', 'private'])
def test_every_holder_sees_only_its_own_measured_counts_the_engines_owner_included(shared):
    """R520: ``advisoryUsage`` is the holder's own control's counts on a shared engine and a private one alike.

    There is no engine-wide map: a shared engine serves callers of other
    orgs, and nothing crosses an org. Whatever the engine's body carries
    under the name is replaced, and a control with nothing kept shows ``{}``.
    On a shared engine the holder does not own the pipe: it sees its counts
    per provider, the model ids folded away (D50); the owner of a private
    engine sees each model.
    """
    counts = {
        'ctrl-a': {'llm.input:openai:gpt-4o': 1500, 'llm.input:openai:ft:gpt-4o:acme::9abc': 500},
        'ctrl-b': {'llm.output:deepseek:deepseek-chat': 40},
    }
    engine_body = {'tokens': {'total': 9.0}, 'advisoryUsage': {'llm.input:openai:gpt-4o': 999999}}
    task = SimpleNamespace(
        dormant_reason=None,
        state=None,
        is_live=True,
        shared=shared,
        control_tokens=lambda key: None,
        control_advisory=lambda key: counts.get(key),
        get_status=lambda: SimpleNamespace(model_dump=lambda: dict(engine_body)),
    )
    if shared:
        expected = {
            'ctrl-a': {'llm.input:openai': 2000},
            'ctrl-b': {'llm.output:deepseek': 40},
            'ctrl-c': {},
        }
    else:
        expected = {'ctrl-a': counts['ctrl-a'], 'ctrl-b': counts['ctrl-b'], 'ctrl-c': {}}
    views = {}
    for key in ('ctrl-a', 'ctrl-b', 'ctrl-c'):
        control = TaskControl()
        control.key = key
        control.task = task
        control.engine_starting = False
        views[key] = control.status_view()['advisoryUsage']
        assert (
            control.project_status(dict(engine_body), shared, advisory=counts.get(key))['advisoryUsage']
            == expected[key]
        )

    assert views == expected
    # No model id reaches a shared engine's holder
    if shared:
        assert not any(name.count(':') > 1 for view in views.values() for name in view)
    # The body handed out is a copy: changing it changes nothing kept
    views['ctrl-a'][next(iter(views['ctrl-a']))] = 0
    assert counts['ctrl-a']['llm.input:openai:gpt-4o'] == 1500


def test_a_moved_control_shows_none_of_the_engine_it_moved_off():
    """CodeRabbit (#3781, AXx4s): a restart moved the spec; the engine it left is not its run, so no counts of it are shown."""
    task = SimpleNamespace(
        dormant_reason=None,
        state=None,
        is_live=True,
        shared=False,
        control_advisory=lambda key: {'llm.input:openai:gpt-4o': 1500},
    )
    control = TaskControl()
    control.key = 'ctrl-a'
    control.task = task
    control.engine_starting = False
    assert control.own_advisory() == {'llm.input:openai:gpt-4o': 1500}
    control.moved_to = SimpleNamespace(key='enginehash:new')
    assert control.own_advisory() is None


def test_project_status_expands_the_notes_placeholders_with_the_controls_own_address():
    """The engine stores notes as emitted; two controls of one owner holding one
    private engine under different addresses each see their own door.
    """
    stored = [
        {'url-link': '{host}/webhook/{address}', 'address': '{address}', 'lanes': ['json']},
        'send to {token} ({project_id}/{source})',
        42,
    ]
    bodies = {}
    for address, project_id in (('acme.docBrain.webhook_1', 'docBrain'), ('acme.leadSync.webhook_1', 'leadSync')):
        control = TaskControl()
        control.task = SimpleNamespace(dormant_reason=None, state=None, is_live=True)
        control.engine_starting = False
        control.address = address
        control.project_id = project_id
        bodies[address] = control.project_status({'notes': stored}, shared=False)
    assert bodies['acme.docBrain.webhook_1']['notes'] == [
        {'url-link': '{host}/webhook/acme.docBrain.webhook_1', 'address': 'acme.docBrain.webhook_1', 'lanes': ['json']},
        'send to acme.docBrain.webhook_1 (docBrain/webhook_1)',
        42,
    ]
    assert bodies['acme.leadSync.webhook_1']['notes'][1] == 'send to acme.leadSync.webhook_1 (leadSync/webhook_1)'
    # The stored notes were not modified: the next holder expands its own.
    assert stored[1] == 'send to {token} ({project_id}/{source})'
    # A shared engine's notes are scrubbed, expanded or not.
    assert control.project_status({'notes': stored}, shared=True)['notes'] == []


def test_two_controls_on_one_private_engine_each_see_their_own_pipelines_name():
    """The private engine is named for the control that started it; each holder's status names its own pipeline.

    Only the name is the holder's own: a private engine's counts pass through as they are.
    """
    engine = SimpleNamespace(dormant_reason=None, state=None, is_live=True)
    status = {'name': 'acme.docBrain.webhook_1.webhook_1', 'completedCount': 7}
    bodies = {}
    for address, project_id, name in (
        ('acme.docBrain.webhook_1', 'docBrain', 'Doc brain'),
        ('acme.leadSync.webhook_1', 'leadSync', 'Lead sync'),
    ):
        control = TaskControl()
        control.task = engine
        control.engine_starting = False
        control.address = address
        control.project_id = project_id
        control.pipeline = {'name': name}
        bodies[address] = control.project_status(dict(status), shared=False)

    assert bodies['acme.docBrain.webhook_1']['name'] == 'Doc brain'
    assert bodies['acme.leadSync.webhook_1']['name'] == 'Lead sync'
    assert {body['completedCount'] for body in bodies.values()} == {7}
    # The engine's own body is not modified
    assert status['name'] == 'acme.docBrain.webhook_1.webhook_1'


@pytest.mark.asyncio
async def test_multi_holder_private_engine_isolates_pipeflow_counts_and_project_id(catalog, engines):
    """Two controls on one private engine never see each other's pipeflow, counts, or diagnostics (R04-C04-09-b1)."""
    from rocketride import TASK_STATUS_SLOWEST_DOC
    from ai.modules.task.commands.cmd_monitor import MonitorCommands

    ts = _server()
    a, b = await _two_holders(ts, shared=False)
    engine = a.task
    assert engine is b.task and not engine.shared and engine.multi_holder
    engine._status.pipeflow.byPipe[0] = ['B-private-invoice.pdf']
    engine._status.totalCount = 5
    engine._status.completedCount = 5
    engine._status.errors = ['b error']
    engine._status.warnings = ['b warn']
    engine._status.status = 'b running'
    engine._status.slowestDocs = [TASK_STATUS_SLOWEST_DOC(name='B-private-invoice.pdf', elapsed=1.2)]
    engine._status.notes = ['send to {token}']
    b.stats.totalCount = 5
    b.stats.completedCount = 5

    st_a = a.status_view()
    st_b = b.status_view()
    ev_a = engine._project_status(a.key, engine._status.model_dump())

    assert st_a['pipeflow']['byPipe'] == {} and ev_a['pipeflow']['byPipe'] == {}
    assert st_a['totalCount'] == 0 and st_b['totalCount'] == 5
    assert st_a['slowestDocs'] == [] and st_a['errors'] == [] and st_a['warnings'] == [] and st_a['status'] == ''
    assert st_a['project_id'] == a.project_id and st_b['project_id'] == b.project_id
    assert st_a['source'] == a.source and st_b['source'] == b.source
    assert st_a['notes'] == [f'send to {a.address}'] and st_b['notes'] == [f'send to {b.address}']

    # MonitorCommands._send_updates SUMMARY catch-up also isolates multi-holder private engines
    mon = MonitorCommands.__new__(MonitorCommands)
    mon._server = ts
    mon._account_info = MagicMock()
    mon._session_epoch = 0
    mon._may_monitor = lambda c: True
    mon.send_event = AsyncMock()
    await mon._send_updates(a, EVENT_TYPE.NONE, EVENT_TYPE.SUMMARY)
    catchup = mon.send_event.await_args.kwargs['body']
    assert catchup['pipeflow']['byPipe'] == {} and catchup['totalCount'] == 0 and catchup['slowestDocs'] == []

    # Sticky: releasing B still keeps A isolated from B's historical engine-level totals
    engine.release(b.key)
    assert engine.multi_holder and a.status_view()['totalCount'] == 0


@pytest.mark.asyncio
async def test_multi_holder_private_engine_preserves_owner_cpu_tokens_without_duplicating(catalog, engines):
    """Switching a private engine to multi-holder retains the launch control's CPU tokens without copying to B."""
    ts = _server()
    a, b = await _two_holders(ts, shared=False)
    engine = a.task
    assert engine is b.task and not engine.shared and engine.multi_holder
    assert engine._first_holder == a.key

    engine._status.tokens.cpu_utilization = 4.2
    engine._status.tokens.total = 4.2

    st_a = a.status_view()
    st_b = b.status_view()
    ev_a = engine._project_status(a.key, engine._status.model_dump())
    ev_b = engine._project_status(b.key, engine._status.model_dump())

    assert st_a['tokens']['cpu_utilization'] == 4.2
    assert st_a['tokens']['total'] == 4.2
    assert ev_a['tokens']['cpu_utilization'] == 4.2
    assert ev_a['tokens']['total'] == 4.2
    assert st_b['tokens']['cpu_utilization'] == 0.0
    assert st_b['tokens']['total'] == 0.0
    assert ev_b['tokens']['cpu_utilization'] == 0.0

    # Leaving B keeps A's CPU tokens intact (never drops to 0 under sticky multi_holder)
    engine.release(b.key)
    after = a.status_view()
    assert after['tokens']['cpu_utilization'] == 4.2
    assert after['tokens']['total'] == 4.2


def test_project_status_fills_the_open_tool_notes_node_id_with_the_controls_source():
    """A source's `open-tool` note (plan 3.6) names the node as `{source}`: the
    last segment of the control's address IS the source's component id, so
    two controls of one engine each get a button bound to their own source.
    """
    stored = [
        {
            'button-text': 'Open in Playground',
            'open-tool': 'rocketride.playground',
            'nodeId': '{source}',
            'address': '{address}',
        }
    ]
    control = TaskControl()
    control.task = SimpleNamespace(dormant_reason=None, state=None, is_live=True)
    control.engine_starting = False
    control.address = 'acme.docBrain.chat_1'
    control.project_id = 'docBrain'
    assert control.project_status({'notes': stored}, shared=False)['notes'] == [
        {
            'button-text': 'Open in Playground',
            'open-tool': 'rocketride.playground',
            'nodeId': 'chat_1',
            'address': 'acme.docBrain.chat_1',
        }
    ]


# =============================================================================
# OPENER FIRST AND THE OPS GATE
# =============================================================================


@pytest.mark.asyncio
async def test_the_opener_is_delivered_first_and_skipped_in_the_fan_out():
    ts = TaskServer.__new__(TaskServer)
    ts._engines_stopping = set()
    ts._task_control = {'k': object()}
    ts.debug_message = MagicMock()
    order = []

    def conn(name):
        c = MagicMock()

        async def send(event_type, key, event, direct=False):
            order.append((name, direct))

        c.send_task_event = send
        return c

    ts._connections = {1: conn('opener'), 2: conn('other')}

    await ts.broadcast_task_event(EVENT_TYPE.SSE, 'k', {'event': 'apaevt_sse', 'body': {}}, opener=1)

    assert order == [('opener', True), ('other', False)]


@pytest.mark.asyncio
async def test_a_direct_delivery_needs_no_subscription_but_still_the_permission():
    conn = MonitorCommands.__new__(MonitorCommands)
    conn._task_order = asyncio.Lock()
    conn._monitors = {}
    conn._server = SimpleNamespace(control_by_key=lambda key: SimpleNamespace(id='t', address='acme.p.s'))
    conn._account_info = _caller()
    conn.verify_permission = MagicMock()
    conn.send_event = AsyncMock()
    control = SimpleNamespace(
        id='t',
        address='acme.p.s',
        run_kind='dev',
        owner_kind='user',
        owner_id='user-a',
        userId='user-a',
        teamId='team-1',
        project_id='p',
        source='s',
    )
    conn._server = SimpleNamespace(control_by_key=lambda key: control)

    await conn.send_task_event(EVENT_TYPE.SSE, 'k', {'event': 'apaevt_sse', 'body': {'x': 1}}, direct=True)

    # The opener's own run reaches a credential holding task.monitor or task.data (run_view 'own')
    conn.verify_permission.assert_called_with('task.monitor')
    conn.send_event.assert_awaited_once()

    # A credential holding neither is sent nothing, direct or not
    conn.verify_permission = MagicMock(side_effect=PermissionError('denied'))
    conn.send_event.reset_mock()
    await conn.send_task_event(EVENT_TYPE.SSE, 'k', {'event': 'apaevt_sse', 'body': {'x': 1}}, direct=True)
    conn.send_event.assert_not_awaited()


@pytest.mark.asyncio
async def test_ops_is_masked_at_delivery_for_a_non_operator():
    conn = MonitorCommands.__new__(MonitorCommands)
    conn._task_order = asyncio.Lock()
    conn._monitors = {'*': EVENT_TYPE.OPS | EVENT_TYPE.SUMMARY}
    conn._account_info = AccountInfo(userId='u', sysPermissions=[])
    conn.send_event = AsyncMock()

    await conn.send_server_event(EVENT_TYPE.OPS, {'event': 'apaevt_ops', 'body': {}})
    conn.send_event.assert_not_awaited()

    conn._account_info = AccountInfo(userId='u', sysPermissions=['sys.admin'])
    await conn.send_server_event(EVENT_TYPE.OPS, {'event': 'apaevt_ops', 'body': {}})
    conn.send_event.assert_awaited_once()


def test_all_does_not_include_ops():
    assert not EVENT_TYPE.ALL & EVENT_TYPE.OPS


@pytest.mark.asyncio
async def test_model_is_masked_at_delivery_for_a_non_operator():
    """MODEL is the model server's, every tenant's: a retained subscription delivers it to sys.admin only."""
    conn = MonitorCommands.__new__(MonitorCommands)
    conn._task_order = asyncio.Lock()
    conn._monitors = {'*': EVENT_TYPE.MODEL | EVENT_TYPE.SUMMARY}
    conn._account_info = AccountInfo(userId='u', sysPermissions=[])
    conn.send_event = AsyncMock()

    await conn.send_server_event(EVENT_TYPE.MODEL, {'event': 'apaevt_model', 'body': {'action': 'stats'}})
    conn.send_event.assert_not_awaited()

    conn._account_info = AccountInfo(userId='u', sysPermissions=['sys.admin'])
    await conn.send_server_event(EVENT_TYPE.MODEL, {'event': 'apaevt_model', 'body': {'action': 'stats'}})
    conn.send_event.assert_awaited_once_with('apaevt_model', body={'action': 'stats'})


def test_all_does_not_include_model():
    """An existing ALL subscriber is sent no model server event: an operator names MODEL."""
    assert not EVENT_TYPE.ALL & EVENT_TYPE.MODEL
    assert EVENT_TYPE.MODEL.value == 1 << 11
    assert EVENT_TYPE['MODEL'] is EVENT_TYPE.MODEL


# =============================================================================
# THE DATA PATH CLAIMS AND RELEASES TREES
# =============================================================================


@pytest.fixture
def engine_log(monkeypatch):
    """An engine whose open answers tree 7 on slot 1."""
    sent = []

    async def send(self, request, *, on_send=None):
        frame_written(on_send)
        sent.append(request['arguments'])
        if request['arguments'].get('subcommand') == 'open':
            return {'body': {'pipeId': 1, 'traceId': '1.1.7'}}
        if request['arguments'].get('subcommand') == 'tool':
            return {'body': {'result': 1, 'traceId': '1.1.8'}}
        return {'body': {'ok': True}}

    monkeypatch.setattr(TaskEngine, '_send_data', send)
    monkeypatch.setattr(TaskEngine, 'wait_for_running', AsyncMock())
    return sent


async def _frame(conn, **arguments):
    response = await DataCommands.on_rrext_process(conn, {'command': 'rrext_process', 'arguments': arguments})
    return response['body']


@pytest.mark.asyncio
async def test_an_open_claims_the_tree_and_a_close_releases_it_counting_the_binding(catalog, engines, engine_log):
    ts = _server()
    control = await _start(ts, _pipeline())
    conn = _data_conn(ts, control)

    await _frame(conn, subcommand='open', object={'name': 'x'}, mimeType='text/plain')
    owner = ts.trace_owners.owner('1.1.7')
    assert (owner.control_key, owner.conn_id, owner.late) == (control.key, 1, False)
    assert control.stats.totalCount == 1

    await _frame(conn, subcommand='write', pipeId=1, data=b'12345')
    await _frame(conn, subcommand='close', pipeId=1)
    assert ts.trace_owners.owner('1.1.7').late is True
    assert (control.stats.completedCount, control.stats.completedSize, control.stats.failedCount) == (1, 5, 0)


@pytest.mark.asyncio
async def test_a_failed_close_counts_the_binding_failed(catalog, engines, engine_log, monkeypatch):
    ts = _server()
    control = await _start(ts, _pipeline())
    conn = _data_conn(ts, control)
    await _frame(conn, subcommand='open', object={'name': 'x'}, mimeType='text/plain')
    monkeypatch.setattr(TaskEngine, '_send_data', AsyncMock(side_effect=RuntimeError('gone')))

    with pytest.raises(RuntimeError):
        await _frame(conn, subcommand='close', pipeId=1)
    assert (control.stats.failedCount, control.stats.completedCount) == (1, 0)
    assert ts.trace_owners.owner('1.1.7').late is True


@pytest.mark.asyncio
async def test_a_borrowed_tool_pipe_is_claimed_and_released_in_one_frame(catalog, engines, engine_log):
    ts = _server()
    control = await _start(ts, _pipeline())
    conn = _data_conn(ts, control)

    await _frame(conn, subcommand='tool', tool='ask')

    assert ts.trace_owners.owner('1.1.8').late is True
    assert (control.stats.totalCount, control.stats.completedCount) == (1, 1)


@pytest.mark.asyncio
async def test_a_one_frame_requests_tree_is_its_controls_before_the_frame_goes_out(catalog, engines, monkeypatch):
    """The server numbers the tree, so it is claimed (with the opener's own number) while the engine still runs it."""
    ts = _server()
    control = await _start(ts, _pipeline())
    conn = _data_conn(ts, control)
    during = {}

    async def send(self, request, *, on_send=None):
        """The engine: the tree runs under the number the server's ``_caller`` named."""
        frame_written(on_send)
        arguments = request['arguments']
        tree = self.trace_ref(arguments['_caller']['traceId'])
        owner = ts.trace_owners.owner(tree)
        during.update(tree=tree, owner=(owner.control_key, owner.conn_id, owner.request_seq, owner.late))
        during['stamped'] = ts._for_opener({'event': 'apaevt_sse', 'body': {'traceId': tree, 'type': 'x'}}, 1)
        during['other'] = ts._for_opener({'event': 'apaevt_sse', 'body': {'traceId': tree, 'type': 'x'}}, 2)
        during['frame'] = (arguments['subcommand'], arguments['data'], arguments['correlationId'])
        during['engine'] = self
        during['bound'] = self.binding_control(arguments['correlationId']) is control
        return {'body': {'objects': 1, 'traceId': tree}}

    monkeypatch.setattr(TaskEngine, '_send_data', send)
    monkeypatch.setattr(TaskEngine, 'wait_for_running', AsyncMock())
    request = {
        'command': 'rrext_process',
        'seq': 41,
        'arguments': {'subcommand': 'process', 'object': {'name': 'x'}, 'mimeType': 'text/plain', 'data': b'12345'},
    }
    body = (await DataCommands.on_rrext_process(conn, request))['body']

    # While the frame ran: the tree was the control's, under the opener's number of the request
    assert during['owner'] == (control.key, 1, 41, False)
    assert during['frame'][:2] == ('process', b'12345') and during['frame'][2]
    # Only the opener's copy of an event names the request by that number
    assert during['stamped']['body'] == {'traceId': during['tree'], 'type': 'x', 'requestSeq': 41}
    assert 'requestSeq' not in during['other']['body']
    # Answered as an open is (its control) with the close's body; the binding counted once and its tree released
    assert (body['objects'], body['traceId'], body['controlId']) == (1, during['tree'], control.control_id)
    assert (control.stats.totalCount, control.stats.completedCount, control.stats.completedSize) == (1, 1, 5)
    assert ts.trace_owners.owner(during['tree']).late is True
    # The binding was the control's on the engine while the frame ran, and ended only once it was answered
    assert during['bound'] is True
    assert during['engine'].binding_control(during['frame'][2]) is None


@pytest.mark.asyncio
async def test_a_one_frame_request_that_ran_under_another_id_than_the_one_claimed_is_still_its_controls(
    catalog, engines, monkeypatch
):
    """
    The engine was relaunched between the claim and the send, so the tree ran under the new launch's prefix.

    The id claimed ahead is let go, and the one the engine answered is the control's for what still arrives late
    (billing, the last lines of its log); it was never claimed live, so it carries no opener's number.
    """
    ts = _server()
    control = await _start(ts, _pipeline())
    conn = _data_conn(ts, control)
    seen = {}

    async def send(self, request, *, on_send=None):
        frame_written(on_send)
        seen['claimed'] = self.trace_ref(request['arguments']['_caller']['traceId'])
        return {'body': {'objects': 1, 'traceId': '1.999.1'}}

    monkeypatch.setattr(TaskEngine, '_send_data', send)
    monkeypatch.setattr(TaskEngine, 'wait_for_running', AsyncMock())

    body = await _frame(conn, subcommand='process', object={'name': 'x'}, mimeType='text/plain', data=b'123')

    assert body['traceId'] == '1.999.1' and seen['claimed'] != '1.999.1'
    ran = ts.trace_owners.owner('1.999.1')
    assert (ran.control_key, ran.late, ran.request_seq) == (control.key, True, None)
    assert ts.trace_owners.owner(seen['claimed']).late is True
    assert control.stats.totalCount == 1


@pytest.mark.asyncio
async def test_a_one_frame_request_the_engine_fails_counts_failed_and_releases_its_tree(catalog, engines, monkeypatch):
    ts = _server()
    control = await _start(ts, _pipeline())
    conn = _data_conn(ts, control)
    seen = {}

    async def send(self, request, *, on_send=None):
        # Written, and the engine failed it
        frame_written(on_send)
        seen['tree'] = self.trace_ref(request['arguments']['_caller']['traceId'])
        raise RuntimeError('gone')

    monkeypatch.setattr(TaskEngine, '_send_data', send)
    monkeypatch.setattr(TaskEngine, 'wait_for_running', AsyncMock())

    with pytest.raises(RuntimeError):
        await _frame(conn, subcommand='process', object={'name': 'x'}, mimeType='text/plain', data=b'123')
    assert (control.stats.totalCount, control.stats.failedCount, control.stats.failedSize) == (1, 1, 3)
    assert ts.trace_owners.owner(seen['tree']).late is True


@pytest.mark.asyncio
async def test_a_one_frame_request_names_no_pipe(catalog, engines, engine_log):
    """It opens, writes and closes its own: a pipeId would land it on another request's."""
    ts = _server()
    control = await _start(ts, _pipeline())
    conn = _data_conn(ts, control)
    await _frame(conn, subcommand='open', object={'name': 'x'}, mimeType='text/plain')
    sent = len(engine_log)

    with pytest.raises(ValueError, match='names no pipeId'):
        await _frame(conn, subcommand='process', pipeId=1, object={'name': 'x'}, mimeType='text/plain', data=b'1')
    assert len(engine_log) == sent


@pytest.mark.asyncio
async def test_an_open_on_an_engine_that_numbers_its_own_trees_is_claimed_under_the_id_it_answered(
    catalog, engines, engine_log
):
    """An engine from before the server's numbers answers its own id: that one is the control's, the server's is let go."""
    ts = _server()
    control = await _start(ts, _pipeline())
    conn = _data_conn(ts, control)

    await _frame(conn, subcommand='open', object={'name': 'x'}, mimeType='text/plain')

    served = engine_log[0]['_caller']['traceId']
    numbered = ts.trace_owners.owner(f'1.1.{served}')
    assert served != 7 and (numbered is None or numbered.late is True)
    assert ts.trace_owners.owner('1.1.7').late is False


@pytest.mark.asyncio
async def test_a_controls_copy_of_an_event_carries_its_publications_audience(catalog, engines):
    """A deployment row's teamId is its audience; the events of the run it started carry the same string (plan 2.5)."""
    from ai.modules.task.task_control import DeploymentRef

    ts = _server()
    control = await _start(ts, _pipeline())

    # A dev run serves through no publication: no audience rides its events
    body = {}
    control.task._stamp_control_identity(control.key, body)
    assert 'audience' not in body

    control.deployment = DeploymentRef(org_id='org-1', team_id='=team/team-staging', project_id='docBrain')
    body = {}
    control.task._stamp_control_identity(control.key, body)
    assert body['audience'] == '=team/team-staging'


@pytest.mark.asyncio
async def test_a_claim_names_the_publication_that_answered(catalog, engines, engine_log):
    """The usage row is keyed by the answering publication (plan 8.2): the claim carries its audience and version."""
    from ai.modules.task.task_control import DeploymentRef

    ts = _server()
    control = await _start(ts, _pipeline())
    assert control.publication() == ('', None)  # a dev run serves through no publication
    control.deployment = DeploymentRef(org_id='org-1', team_id='=team/team-staging', project_id='docBrain')
    control.version = 5
    conn = _data_conn(ts, control)

    await _frame(conn, subcommand='open', object={'name': 'x'}, mimeType='text/plain')

    owner = ts.trace_owners.owner('1.1.7')
    assert (owner.team, owner.version) == ('=team/team-staging', 5)
    ts.trace_owners.release('1.1.7')
    late = ts.trace_owners.owner('1.1.7')
    assert late.late is True and (late.team, late.version) == ('=team/team-staging', 5)


# =============================================================================
# CREDENTIAL MASKING: through the engine's real ingest (on_event)
# =============================================================================

#: A credential a fetch handed out for the control's run
HANDED_OUT = 'placeholder-HANDED-OUT-0123456789'

#: Another holder's credential on the same shared engine
OTHER_HOLDERS = 'placeholder-OTHER-holders-987654'


def _everything_sent(*mocks):
    """
    Every call the captured mocks, and their children, were awaited or called with, as one text.

    A child's calls count: a run-log writer stand-in records what was stored as calls of its ``append``.
    """
    return '\n'.join(repr(call) for mock in mocks for call in (*mock.await_args_list, *mock.mock_calls))


def _forms(value):
    """Every form the value is masked in: what a search for the value in a reader's text must look for."""
    from ai.modules.task import credential_scrub

    return sorted(credential_scrub.forms_of(value))


def _logged(engine):
    """
    A run-log writer stand-in per holder, recording each appended record (the run log is no store here).

    Its runs resolve under no org (``seal_scope``), so there is no run-log key: what it stores is the masked copy.
    """
    engine._run_log_failed = set()
    engine._run_logs = {
        key: MagicMock(name=f'run-log {key}', last_offered_seq=0, chapter_begin_seq=0, seal_scope=('', ''))
        for key in engine.holds
    }
    return list(engine._run_logs.values())


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('event', 'body'),
    [
        ('apaevt_status_error', {'message': f'connect failed with key {HANDED_OUT}'}),
        ('apaevt_status_warning', {'message': f'retrying with key {HANDED_OUT}'}),
        ('apaevt_status_message', {'message': f'using key {HANDED_OUT}'}),
        ('apaevt_status_object', {'object': f'https://store.example/a.pdf?key={HANDED_OUT}', 'size': 1}),
        ('apaevt_status_download', {'info': {'name': f'model?token={HANDED_OUT}'}}),
        ('apaevt_status_user', {'notes': [{'nodeId': 'local_1', 'text': f'key {HANDED_OUT}'}]}),
        ('apaevt_trace', {'op': 'enter', 'pipeId': 1, 'componentId': 0, 'trace': {'data': f'key {HANDED_OUT}'}}),
        ('output', {'output': f'Traceback: AuthError({HANDED_OUT!r})'}),
    ],
    ids=['error', 'warning', 'message', 'object', 'download', 'notes', 'trace', 'engine-output'],
)
async def test_a_log_trace_or_error_from_the_engine_is_masked_before_anything_keeps_or_sends_it(
    catalog, engines, event, body
):
    """The private engine's text reaches its holder, its run log and its status masked, in every form of the value."""
    from ai.modules.task import credential_scrub

    ts = _server()
    control = await _start(ts, _pipeline(extra={'id': 'local_1', 'provider': 'rocketride.local_tool', 'config': {}}))
    task_events, server_events = _capture(ts)
    logs = _logged(control.task)
    credential_scrub.register_values(control.key, [HANDED_OUT])
    try:
        await control.task.on_event({'event': event, 'body': dict(body)})
    finally:
        credential_scrub.release_control(control.key)

    sent = _everything_sent(task_events, server_events, *logs)
    kept = repr((control.task._status.errors, control.task._status.warnings, control.task._status.status))
    kept += repr((control.task._status.currentObject, control.task._status.notes))
    for form in _forms(HANDED_OUT):
        assert form not in sent and form not in kept, form
    assert '***' in sent + kept


@pytest.mark.asyncio
async def test_a_run_log_key_that_cannot_be_read_masks_the_event_and_loses_nothing(catalog, engines, monkeypatch):
    """Failing first: a failed read of the org's run-log key raised out of the forward, so the event was lost."""
    from ai.modules.task import credential_scrub, run_log_seal

    ts = _server()
    # Isolated: the engine's own output is its owner's, so the holder's run log stores it
    control = await _start(
        ts, _pipeline(extra={'id': 'local_1', 'provider': 'rocketride.local_tool', 'config': {}}), args=['--isolated']
    )
    task_events, server_events = _capture(ts)
    logs = _logged(control.task)
    for log in logs:
        log.seal_scope = ('org-1', 'stream')

    asked = []

    def unreadable(org_id):
        asked.append(org_id)
        raise RuntimeError('the keyring cannot be read')

    monkeypatch.setattr(run_log_seal.KEYS, 'for_sealing', unreadable)
    monkeypatch.setattr(run_log_seal.KEYS, 'cached', lambda org_id: None)
    credential_scrub.register_values(control.key, [HANDED_OUT])
    try:
        await control.task.on_event({'event': 'apaevt_status_message', 'body': {'message': f'using key {HANDED_OUT}'}})
    finally:
        credential_scrub.release_control(control.key)

    # Delivered masked, and stored masked: each checked on its own, so losing either fails
    delivered = _everything_sent(task_events, server_events)
    stored = '\n'.join(repr(call) for log in logs for call in log.append.call_args_list)
    for form in _forms(HANDED_OUT):
        assert form not in delivered and form not in stored, form
    assert 'using key ***' in delivered
    assert 'using key ***' in stored
    # The key read was asked, and failed: the case proves the forward survives it, not that it was skipped
    assert asked and set(asked) == {'org-1'}


@pytest.mark.asyncio
async def test_a_trace_over_its_cap_is_capped_before_it_is_masked(catalog, engines, monkeypatch):
    """The scan never walks more than a reader can be shown: a 3 MB trace reaches the mask already capped."""
    import json

    from ai.modules.task import credential_scrub
    from ai.modules.task.task_engine import CONST_TRACE_PAYLOAD_CAP

    ts = _server()
    control = await _start(ts, _pipeline(extra={'id': 'local_1', 'provider': 'rocketride.local_tool', 'config': {}}))
    task_events, server_events = _capture(ts)
    _unlogged(control.task)
    seen = []
    real = credential_scrub.mask_event

    def recording(event_type, body, keys, cuts=None):
        if event_type == 'apaevt_trace':
            seen.append(len(json.dumps(body.get('trace'))))
        return real(event_type, body, keys, cuts)

    monkeypatch.setattr(credential_scrub, 'mask_event', recording)
    credential_scrub.register_values(control.key, [HANDED_OUT])
    trace = {'data': f'key {HANDED_OUT} ' + 'x' * 3_000_000}
    try:
        await control.task.on_event(
            {'event': 'apaevt_trace', 'body': {'op': 'enter', 'pipeId': 1, 'componentId': 0, 'trace': trace}}
        )
    finally:
        credential_scrub.release_control(control.key)

    assert seen and seen[0] <= CONST_TRACE_PAYLOAD_CAP, seen
    assert HANDED_OUT not in _everything_sent(task_events, server_events)


@pytest.mark.asyncio
async def test_status_info_is_kept_as_it_is_by_the_server_and_reaches_clients_masked(catalog, engines):
    """The server reads an info value as the node set it; a client receives pipeline data with a held value masked."""
    from ai.modules.task import credential_scrub

    ts = _server()
    control = await _start(ts, _pipeline(extra={'id': 'local_1', 'provider': 'rocketride.local_tool', 'config': {}}))
    task_events, server_events = _capture(ts)
    _unlogged(control.task)
    credential_scrub.register_values(control.key, [HANDED_OUT])
    try:
        await control.task.on_event({'event': 'apaevt_status_info', 'body': {'info': {'value': HANDED_OUT}}})
    finally:
        credential_scrub.release_control(control.key)

    assert control.task.info == {'value': HANDED_OUT}
    sent = _everything_sent(task_events, server_events)
    assert HANDED_OUT not in sent and '***' in sent


@pytest.mark.asyncio
async def test_a_data_event_holding_a_handed_out_credential_reaches_clients_masked(catalog, engines):
    """Pipeline data crosses the server-to-client boundary with every value the control holds read as ***."""
    from ai.modules.task import credential_scrub

    ts = _server()
    control = await _start(ts, _pipeline(extra={'id': 'local_1', 'provider': 'rocketride.local_tool', 'config': {}}))
    task_events, server_events = _capture(ts)
    _unlogged(control.task)
    credential_scrub.register_values(control.key, [HANDED_OUT])
    try:
        await control.task.on_event({'event': 'apaevt_sse', 'body': {'type': 'text', 'data': {'text': HANDED_OUT}}})
    finally:
        credential_scrub.release_control(control.key)

    sent = _everything_sent(task_events, server_events)
    assert HANDED_OUT not in sent and '***' in sent


@pytest.mark.asyncio
async def test_an_exit_message_is_masked_where_it_is_kept(catalog, engines):
    """The exit text feeds the status, the run log's end, a waiting request's error and the dashboard."""
    from ai.modules.task import credential_scrub

    ts = _server()
    control = await _start(ts, _pipeline(extra={'id': 'local_1', 'provider': 'rocketride.local_tool', 'config': {}}))
    _capture(ts)
    _unlogged(control.task)
    control.task._stop_reason = None
    credential_scrub.register_values(control.key, [HANDED_OUT])
    try:
        await control.task.on_event({'event': 'apaevt_exit', 'body': {'exitCode': 1, 'message': f'auth {HANDED_OUT}'}})
    finally:
        credential_scrub.release_control(control.key)

    assert control.task._status.exitMessage == 'auth ***'


@pytest.mark.asyncio
@pytest.mark.parametrize('stream', ['stdout', 'stderr'])
async def test_a_value_in_a_node_line_the_engines_sink_cut_reaches_no_reader_on_either_side_of_the_cut(
    catalog, engines, stream
):
    """
    The engine's output sink ends a node line at its longest (or after its partial wait) and sends the rest as the
    next piece: the stdio reader makes an output event of each, and neither half of a value the cut split may reach
    the holder, the run log or the status trace.
    """
    from ai.common.dap.transport_stdio import TransportStdio
    from ai.modules.task import credential_scrub

    class _Reader(TransportStdio):
        """The real stdio reader, handing each event it makes straight to the engine's ingest."""

        def __init__(self, engine):
            """Skip the transport's init: only the line parser runs."""
            self.engine = engine
            self._exit_judging = None

        async def _transport_receive(self, message):
            """Hand the event to the engine as its debug client does."""
            await self.engine.on_event(message)

        def _debug_message(self, *args, **kwargs):
            """No reader diagnostics are asserted."""

    ts = _server()
    # Isolated: the engine's own output is its owner's, so the holder's run log stores it
    control = await _start(
        ts, _pipeline(extra={'id': 'local_1', 'provider': 'rocketride.local_tool', 'config': {}}), args=['--isolated']
    )
    task_events, server_events = _capture(ts)
    logs = _logged(control.task)
    credential_scrub.register_values(control.key, [HANDED_OUT])
    reader = _Reader(control.task)
    try:
        # The node printed one line; the sink cut it inside the value and framed both pieces
        for piece in (f'>CUT*1*{"x" * 64} key={HANDED_OUT[:12]}', f'>CUT*0*{HANDED_OUT[12:]} sent'):
            await TransportStdio._process_message(reader, stream, piece)
    finally:
        credential_scrub.release_control(control.key)

    sent = _everything_sent(task_events, server_events, *logs)
    assert HANDED_OUT[:12] not in sent and HANDED_OUT[12:] not in sent
    # Both pieces were stored in the run log, masked: a log write that went missing cannot pass the search above
    stored = '\n'.join(repr(call) for log in logs for call in log.append.call_args_list)
    assert f'{"x" * 64} key=***\\n' in stored and '*** sent\\n' in stored
    # The cut member is the server's own: it reaches no reader
    assert "'cut'" not in sent


#: A credential that ends in a blank (a key pasted with its trailing space), 13 characters without it
BLANK_ENDED = 'placeholder-k '


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'printed',
    [
        f'>CUT*1*{"x" * 64} key={BLANK_ENDED[:6]}\n>CUT*0*{BLANK_ENDED[6:]}\n',
        f'key={BLANK_ENDED}\n',
    ],
    ids=['cut-line', 'whole-line'],
)
async def test_a_value_ending_in_blanks_printed_last_on_its_line_reaches_no_reader(catalog, engines, printed):
    """
    The stdio reader outputs each line without its trailing blanks, the last piece of a line the engine's sink cut
    too, so a value ending in blanks printed last on its line reaches the masking without them: neither the value nor
    the part of it a cut left in the last piece may reach the holder or the run log.
    """
    from ai.common.dap.transport_stdio import TransportStdio
    from ai.modules.task import credential_scrub

    class _Reader(TransportStdio):
        """The real stdio reader, handing each event it makes straight to the engine's ingest."""

        def __init__(self, engine):
            """Skip the transport's init: only the stream reader and the line parser run."""
            self.engine = engine
            self._exit_judging = None

        async def _transport_receive(self, message):
            """Hand the event to the engine as its debug client does."""
            await self.engine.on_event(message)

        def _debug_message(self, *args, **kwargs):
            """No reader diagnostics are asserted."""

    ts = _server()
    # Isolated: the engine's own output is its owner's, so the holder's run log stores it
    control = await _start(
        ts, _pipeline(extra={'id': 'local_1', 'provider': 'rocketride.local_tool', 'config': {}}), args=['--isolated']
    )
    task_events, server_events = _capture(ts)
    logs = _logged(control.task)
    credential_scrub.register_values(control.key, [BLANK_ENDED])
    reader = _Reader(control.task)

    # The engine's stderr as the reader reads it: its line ends are stripped there, as on every engine line
    stream = asyncio.StreamReader()
    stream.feed_data(printed.encode('utf-8'))
    stream.feed_eof()
    try:
        await TransportStdio._read_stream(reader, stream, 'stderr')
    finally:
        credential_scrub.release_control(control.key)

    sent = _everything_sent(task_events, server_events, *logs)
    assert BLANK_ENDED.rstrip() not in sent and BLANK_ENDED[6:].rstrip() not in sent
    # The line reached the run log masked, so the search above read what was kept
    assert '***\\n' in '\n'.join(repr(call) for log in logs for call in log.append.call_args_list)


@pytest.mark.asyncio
async def test_on_a_shared_engine_with_two_holders_no_value_reaches_a_holder_a_run_log_or_the_operations_stream(
    catalog, engines
):
    """
    Two callers on one shared engine, each with a value fetched: engine-level text goes to the operations stream
    masked with both holders' values; each holder's status, run log and events carry neither value in any form.
    """
    from ai.modules.task import credential_scrub

    ts = _server()
    a, b = await _two_holders(ts, shared=True)
    task_events, server_events = _capture(ts)
    logs = _logged(a.task)
    credential_scrub.register_values(a.key, [HANDED_OUT])
    credential_scrub.register_values(b.key, [OTHER_HOLDERS])
    text = f'{OTHER_HOLDERS} / {HANDED_OUT}'
    try:
        for event, body in (
            ('apaevt_status_error', {'message': text}),
            ('apaevt_status_warning', {'message': text}),
            ('apaevt_status_message', {'message': text}),
            ('output', {'output': text}),
            ('apaevt_trace', {'op': 'enter', 'pipeId': 1, 'componentId': 0, 'trace': {'data': text}}),
        ):
            await a.task.on_event({'event': event, 'body': dict(body)})
        statuses = [a.task._project_status(key, a.task._status.model_dump()) for key in (a.key, b.key)]
    finally:
        credential_scrub.release_control(a.key)
        credential_scrub.release_control(b.key)

    ops = [call for call in server_events.await_args_list if call.args and call.args[0] & EVENT_TYPE.OPS]
    assert ops, 'the engine-level text went to the operations stream'
    seen = _everything_sent(task_events, server_events, *logs) + repr(statuses) + repr(a.task._status)
    for form in (*_forms(HANDED_OUT), *_forms(OTHER_HOLDERS)):
        assert form not in seen, form
    assert '***' in seen


@pytest.mark.asyncio
async def test_a_trees_event_is_masked_with_its_owners_values_only_never_another_holders(catalog, engines):
    """A tree's event goes to its owner alone, so only the owner's values mask it: A's input reaches A as sent."""
    from ai.modules.task import credential_scrub

    ts = _server()
    a, b = await _two_holders(ts, shared=True)
    task_events, server_events = _capture(ts)
    _unlogged(a.task)
    ts.trace_owners.claim(a.task.trace_ref(7), a.key, 11)
    credential_scrub.register_values(a.key, [HANDED_OUT])
    credential_scrub.register_values(b.key, [OTHER_HOLDERS])
    try:
        await a.task.on_event(
            {'event': 'apaevt_status_error', 'body': {'traceId': 7, 'message': f'{OTHER_HOLDERS} / {HANDED_OUT}'}}
        )
        to_a = '\n'.join(repr(call) for call in task_events.await_args_list if call.kwargs.get('key') == a.key)
        assert to_a, 'the tree event reached its owner'
        assert OTHER_HOLDERS in to_a, "B's value is never tried against A's text"
        assert HANDED_OUT not in to_a and '***' in to_a
    finally:
        credential_scrub.release_control(a.key)
        credential_scrub.release_control(b.key)


@pytest.mark.asyncio
async def test_a_data_reply_masks_its_error_text_and_its_whole_answer_with_the_frames_own_controls_values(
    catalog, engines
):
    """
    The error a caller receives is masked, and so is the answer a request returns: it is never stored, so the
    server-to-client boundary for it is here, and every held value of the frame's control reads ``***``.
    """
    from ai.modules.task import credential_scrub

    ts = _server()
    control = await _start(ts, _pipeline(extra={'id': 'local_1', 'provider': 'rocketride.local_tool', 'config': {}}))
    engine = control.task
    credential_scrub.register_values(control.key, [HANDED_OUT])
    stamp = {'_caller': {'controlId': control.key}}
    # The answer holds the value as data too, under a field named "error": it is masked like the rest
    answers = [
        {
            'success': True,
            'body': {'answer': {'error': HANDED_OUT}, 'error': f'tool said {HANDED_OUT}'},
        },
        {'success': False, 'message': f'the API refused {HANDED_OUT}'},
    ]
    client = SimpleNamespace(
        dap_request=AsyncMock(side_effect=answers), did_fail=lambda response: not response.get('success')
    )
    engine._data_client = client
    engine._data_connected = asyncio.Event()
    engine._data_connected.set()
    engine.trace_ref = lambda trace_id: f'1.1.{trace_id}'
    try:
        ok = await engine._send_data({'command': 'apaevt_data', 'arguments': dict(stamp)})
        with pytest.raises(RuntimeError) as failed:
            await engine._send_data({'command': 'apaevt_data', 'arguments': dict(stamp)})
    finally:
        credential_scrub.release_control(control.key)

    assert ok['body'] == {'answer': {'error': '***'}, 'error': 'tool said ***'}
    assert str(failed.value) == 'the API refused ***'


@pytest.mark.asyncio
async def test_a_released_controls_values_mask_its_engines_last_lines_until_the_engine_ends(catalog, engines):
    """The exit message of an engine the control let go of still masks its values, until the end."""
    from ai.modules.task import credential_scrub
    from ai.modules.task.types import EngineState

    ts = _server()
    control = await _start(ts, _pipeline(extra={'id': 'local_1', 'provider': 'rocketride.local_tool', 'config': {}}))
    engine = control.task
    _capture(ts)
    _unlogged(engine)
    engine._stop_reason = None
    credential_scrub.register_values(control.key, [HANDED_OUT])

    # The control ends while its engine stops: its values stay, and still mask that engine's lines
    engine.state = EngineState.STOPPING
    ts._unregister_control(control)
    assert credential_scrub.held_count(control.key) > 0
    await engine.on_event({'event': 'apaevt_exit', 'body': {'exitCode': 1, 'message': f'auth {HANDED_OUT}'}})
    assert engine._status.exitMessage == 'auth ***'

    # The engine's end is the last of its output: the ended control's values go
    engine._end_output()
    assert credential_scrub.held_count(control.key) == 0


@pytest.mark.asyncio
async def test_a_released_hold_on_a_stopped_engine_drops_the_ended_controls_values_at_once(catalog, engines):
    from ai.modules.task import credential_scrub
    from ai.modules.task.types import EngineState

    ts = _server()
    control = await _start(ts, _pipeline(extra={'id': 'local_1', 'provider': 'rocketride.local_tool', 'config': {}}))
    credential_scrub.register_values(control.key, [HANDED_OUT])
    control.task.state = EngineState.STOPPED

    ts._unregister_control(control)

    assert credential_scrub.held_count(control.key) == 0


@pytest.mark.asyncio
async def test_a_running_engine_keeps_an_ended_controls_values_past_the_answer_to_its_release(
    catalog, engines, monkeypatch
):
    """
    The IGlobals' teardown may print the control's credentials, on stdout, while the answer to their release comes on
    the data channel: a teardown line can still be unread when the answer lands. Neither a full release's answer nor
    a scoped one (a configuration it retires) ends the masking; the engine's end does.
    """
    from ai.modules.task import credential_scrub
    from ai.modules.task.types import EngineState

    ts = _server()
    control = await _start(ts, _pipeline(extra={'id': 'local_1', 'provider': 'rocketride.local_tool', 'config': {}}))
    engine = control.task
    engine.state = EngineState.RUNNING
    answered = asyncio.Event()

    async def release_globals(control_id, global_key=None):
        await answered.wait()
        return True

    monkeypatch.setattr(engine, 'release_globals', release_globals)
    credential_scrub.register_values(control.key, [HANDED_OUT])

    ts._unregister_control(control)
    await asyncio.sleep(0)
    assert credential_scrub.held_count(control.key) > 0, 'kept while the release is out'

    answered.set()
    ts._release_control_globals(engine, control, 'retired-configuration')
    for _ in range(3):
        await asyncio.sleep(0)
    assert credential_scrub.held_count(control.key) > 0, 'kept past both answers'

    engine._end_output()
    assert credential_scrub.held_count(control.key) == 0


@pytest.mark.asyncio
async def test_a_slot_a_request_still_holds_masks_its_teardown_after_the_release_is_answered(
    catalog, engines, monkeypatch
):
    """
    The engine answers a release before a slot a binding still holds has ended: that slot's endGlobal runs at the
    binding's own release and may print the key. The control has ended meanwhile; its values keep masking the
    engine's text past its last request here, and go when the engine's output ends.
    """
    from ai.modules.task import credential_scrub
    from ai.modules.task.types import EngineState

    ts = _server()
    control = await _start(ts, _pipeline(extra={'id': 'local_1', 'provider': 'rocketride.local_tool', 'config': {}}))
    engine = control.task
    engine.state = EngineState.RUNNING
    _capture(ts)
    _unlogged(engine)

    async def release_globals(control_id, global_key=None):
        return True

    monkeypatch.setattr(engine, 'release_globals', release_globals)
    credential_scrub.register_values(control.key, [HANDED_OUT])

    # A request of the control is in flight on the engine, holding its slot, when the control ends
    with engine.request_in_flight(control.key):
        ts._unregister_control(control)
        for _ in range(3):
            await asyncio.sleep(0)
        assert credential_scrub.held_count(control.key) > 0, 'the release was answered; the held slot has not ended'

        # The held slot's teardown prints the key as the request ends: masked
        teardown = {'output': f'endGlobal closing session with {HANDED_OUT}'}
        await engine.on_event({'event': 'output', 'body': teardown})
        # The body is masked in place; the engine also stamps its routing members on it, so the output alone is compared
        assert teardown['output'] == 'endGlobal closing session with ***'

    # The last request ended, and a teardown line may still be on its way: the values stay until the output ends
    assert credential_scrub.held_count(control.key) > 0
    late = {'output': f'endGlobal closed session {HANDED_OUT}'}
    await engine.on_event({'event': 'output', 'body': late})
    assert late['output'] == 'endGlobal closed session ***'

    engine._end_output()
    assert credential_scrub.held_count(control.key) == 0


# =============================================================================
# A RELEASED CONTROL'S MASKING: it holds to the end of the engine's output
# =============================================================================

#: A line spelled the way the withdrawn release mark was. It means nothing to the server now
_LOOKS_LIKE_A_MARK = 'rr-release-mark '


async def _ended_with_its_release_sent(monkeypatch):
    """
    A control whose fetch handed out ``HANDED_OUT`` ends on a running engine: the release frames it sends are kept.

    Args:
        monkeypatch: The test's monkeypatch.

    Returns:
        The control, its engine, the frames sent on the data channel, and the server's broadcast recorders.
    """
    from ai.modules.task import credential_scrub
    from ai.modules.task.types import EngineState

    ts = _server()
    control = await _start(ts, _pipeline(extra={'id': 'local_1', 'provider': 'rocketride.local_tool', 'config': {}}))
    engine = control.task
    engine.state = EngineState.RUNNING
    broadcasts = _capture(ts)
    _unlogged(engine)
    frames = []

    async def send_data(frame):
        frames.append(frame)

    monkeypatch.setattr(engine, '_send_data', send_data)
    credential_scrub.register_values(control.key, [HANDED_OUT])

    ts._unregister_control(control)
    for _ in range(3):
        await asyncio.sleep(0)
    return control, engine, frames, broadcasts


async def _engine_line(engine, text, stream='stdout'):
    """One line of the engine's output as the stdio reader delivers it; returns its body as the server left it."""
    body = {'category': 'stderr' if stream == 'stderr' else 'console', 'output': text}
    await engine.on_event({'event': 'output', 'body': body})
    return body


@pytest.mark.asyncio
async def test_a_full_release_names_the_control_alone_and_the_values_mask_until_the_output_ends(
    catalog, engines, monkeypatch
):
    """
    Nothing in an engine's output says the teardown a release caused is done: its ``putPipe`` can keep a pipe back
    after it returns and run that slot's ``endGlobal`` later, and it tells the server nothing of it. So a full
    release carries the control and nothing else, and the control's values mask this engine's text to the end of
    its output - the one place the server knows the control's text is all out.
    """
    from ai.modules.task import credential_scrub

    control, engine, frames, _ = await _ended_with_its_release_sent(monkeypatch)

    # The control and the subcommand, and no third key asking the engine to mark anything
    assert len(frames) == 1
    assert frames[0]['arguments']['subcommand'] == 'release'
    assert frames[0]['arguments']['controlId'] == control.key
    assert set(frames[0]['arguments']) == {'subcommand', 'controlId'}

    # Its teardown prints after the release was answered, on both streams: still masked
    for stream in ('stdout', 'stderr'):
        late = await _engine_line(engine, f'endGlobal closed session {HANDED_OUT}\n', stream)
        assert late['output'] == 'endGlobal closed session ***\n'
    assert control.key in engine.masking_keys() and credential_scrub.held_count(control.key) > 0

    # The end of the output is the end of the masking, and the only end of it
    engine._end_output()
    assert credential_scrub.held_count(control.key) == 0


@pytest.mark.asyncio
async def test_a_line_that_looks_like_a_release_mark_is_output_like_any_other(catalog, engines, monkeypatch):
    """
    No line of an engine's output ends a control's masking, so a line spelled like the withdrawn mark is text
    like any other: it reaches its readers whole, and the values go on masking.
    """
    from ai.modules.task import credential_scrub

    control, engine, _, _ = await _ended_with_its_release_sent(monkeypatch)
    for stream in ('stdout', 'stderr'):
        body = await _engine_line(engine, f'{_LOOKS_LIKE_A_MARK}{"a" * 32}\n', stream)
        assert body['output'] == f'{_LOOKS_LIKE_A_MARK}{"a" * 32}\n'
    assert credential_scrub.held_count(control.key) > 0


@pytest.mark.asyncio
async def test_what_a_fetch_hands_out_comes_back_masked_in_that_controls_engine_events(catalog, engines, monkeypatch):
    """
    A fetch answered by the real handler registers what it handed out: the password, and the user and password as an
    HTTP Basic header, then come back masked in that control's engine events. The plain user is not masked.
    """
    import base64

    from ai.modules.task import credential_scrub, node_credentials

    password = 'placeholder-write-password-42'
    ts = _server()
    control = await _start(ts, _pipeline(extra={'id': 'local_1', 'provider': 'rocketride.local_tool', 'config': {}}))
    engine = control.task
    task_events, server_events = _capture(ts)
    logs = _logged(engine)
    control.credentials = {
        'local_1': SimpleNamespace(account=SimpleNamespace(row_id='row-1', provider='postgres'), scopes=None)
    }
    monkeypatch.setattr(node_credentials, '_control_of', lambda task, arguments: (control, None))
    monkeypatch.setattr(
        node_credentials, '_declaration', lambda control, node_id, type_name: (CredentialDecl(type_name), {})
    )
    monkeypatch.setattr(
        node_credentials,
        '_read_row',
        lambda row_id, type_name, hosted=False: (
            {'user': 'svc-writer', 'password': password},
            frozenset({'password'}),
            {'scopes': {}, 'name': 'Prod', 'level': 'user'},
        ),
    )
    try:
        reply = await node_credentials._answer(engine, {'node': 'local_1', 'type': 'postgres', 'correlationId': 'c1'})
        assert reply.body['fields']['password'] == password, 'the node is handed the value itself'

        basic = base64.b64encode(f'svc-writer:{password}'.encode()).decode()
        printed = f'user svc-writer; login {password}; Authorization: Basic {basic}'
        await engine.on_event({'event': 'output', 'body': {'category': 'console', 'output': printed}})
        await engine.on_event({'event': 'apaevt_status_error', 'body': {'message': printed}})
    finally:
        credential_scrub.release_control(control.key)

    seen = _everything_sent(task_events, server_events, *logs) + repr(engine._status.errors)
    for value in (password, basic):
        assert value not in seen
    assert 'svc-writer' in seen and seen.count('***') >= 4


@pytest.mark.asyncio
async def test_late_flow_event_after_release_hold_uses_original_component_map(catalog, engines):
    """After release_hold removes the old Drain, late flow events still translate stack indexes via the request's map."""
    ts = _server()
    old_pipeline = {
        'schema': 2,
        'project_id': 'proj-1',
        'source': 'webhook_old',
        'components': [
            {'id': 'webhook_old', 'provider': 'rocketride.webhook', 'config': {}},
            {
                'id': 'prompt_old',
                'provider': 'rocketride.prompt',
                'config': {},
                'input': [{'lane': 'questions', 'from': 'webhook_old'}],
            },
        ],
    }
    new_pipeline = {
        'schema': 2,
        'project_id': 'proj-1',
        'source': 'webhook_new',
        'components': [
            {'id': 'webhook_new', 'provider': 'rocketride.webhook', 'config': {}},
            {
                'id': 'prompt_new',
                'provider': 'rocketride.prompt',
                'config': {},
                'input': [{'lane': 'questions', 'from': 'webhook_new'}],
            },
        ],
    }
    control = await _start(ts, old_pipeline)
    old_engine = control.task
    old_map = control.index_map
    task_events, _ = _capture(ts)
    logs = _logged(old_engine)

    wire = old_engine.trace_ref(7)
    ts.trace_owners.claim(wire, control.key, 11, index_map=old_map)

    # Control switches to a replacement pipeline whose stack indexes map to different author IDs,
    # then drops its hold and Drain on old_engine and closes the trace into grace.
    control.pipeline = new_pipeline
    control.source = 'webhook_new'
    control.index_cache = None
    assert control.index_map.author('0') == 'webhook_new'
    assert control.index_map.author('1') == 'prompt_new'
    old_engine.release(control.key)
    control.draining = []
    ts.trace_owners.release(wire)

    await old_engine.on_event(
        {
            'event': 'apaevt_flow',
            'body': {'op': 'enter', 'component': '1', 'pipes': ['doc-1', '0', '1'], 'traceId': 7},
        }
    )

    flow_deliveries = [
        call.kwargs['event']['body']
        for call in task_events.await_args_list
        if call.kwargs.get('key') == control.key and call.kwargs['event'].get('event') == 'apaevt_flow'
    ]
    assert len(flow_deliveries) == 1
    assert flow_deliveries[0]['component'] == 'prompt_old'
    assert flow_deliveries[0]['pipes'] == ['doc-1', 'webhook_old', 'prompt_old']
    logged_body = logs[0].append.call_args.args[0]['body']
    assert logged_body['component'] == 'prompt_old'
    assert logged_body['pipes'] == ['doc-1', 'webhook_old', 'prompt_old']


@pytest.mark.asyncio
async def test_late_flow_event_keeps_original_component_map_when_resolve_crosses_grace_deadline(
    catalog, engines, monkeypatch
):
    """#4987417840: capturing the owner's index_map at route acceptance preserves component IDs past grace expiry."""
    ts = _server()
    old_pipeline = {
        'schema': 2,
        'project_id': 'proj-1',
        'source': 'webhook_old',
        'components': [
            {'id': 'webhook_old', 'provider': 'rocketride.webhook', 'config': {}},
            {
                'id': 'prompt_old',
                'provider': 'rocketride.prompt',
                'config': {},
                'input': [{'lane': 'questions', 'from': 'webhook_old'}],
            },
        ],
    }
    new_pipeline = {
        'schema': 2,
        'project_id': 'proj-1',
        'source': 'webhook_new',
        'components': [
            {'id': 'webhook_new', 'provider': 'rocketride.webhook', 'config': {}},
            {
                'id': 'prompt_new',
                'provider': 'rocketride.prompt',
                'config': {},
                'input': [{'lane': 'questions', 'from': 'webhook_new'}],
            },
        ],
    }
    control = await _start(ts, old_pipeline)
    old_engine = control.task
    old_map = control.index_map
    task_events, _ = _capture(ts)
    logs = _logged(old_engine)

    wire = old_engine.trace_ref(9)
    ts.trace_owners.claim(wire, control.key, 11, index_map=old_map)

    control.pipeline = new_pipeline
    control.source = 'webhook_new'
    control.index_cache = None
    old_engine.release(control.key)
    control.draining = []
    ts.trace_owners.release(wire)

    # Simulate the grace deadline expiring while _resolve_run_logs awaits.
    orig_resolve = old_engine._resolve_run_logs

    async def expire_during_resolve(targets, trace_id=None, **kwargs):
        ts.trace_owners._released.pop(wire, None)
        assert ts.trace_owners.owner(wire) is None
        return await orig_resolve(targets, trace_id, **kwargs)

    monkeypatch.setattr(old_engine, '_resolve_run_logs', expire_during_resolve)

    await old_engine.on_event(
        {
            'event': 'apaevt_flow',
            'body': {'op': 'leave', 'component': '1', 'pipes': ['doc-1', '0', '1'], 'traceId': 9},
        }
    )

    flow_deliveries = [
        call.kwargs['event']['body']
        for call in task_events.await_args_list
        if call.kwargs.get('key') == control.key and call.kwargs['event'].get('event') == 'apaevt_flow'
    ]
    assert len(flow_deliveries) == 1
    assert flow_deliveries[0]['component'] == 'prompt_old'
    assert flow_deliveries[0]['pipes'] == ['doc-1', 'webhook_old', 'prompt_old']
    logged_body = logs[0].append.call_args.args[0]['body']
    assert logged_body['component'] == 'prompt_old'
    assert logged_body['pipes'] == ['doc-1', 'webhook_old', 'prompt_old']
