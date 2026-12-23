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

"""Regression tests for R02-C07-02-b2: per-control dirty status updates and concurrent fan-out."""

from __future__ import annotations

import asyncio
import os

import pytest
from rocketride import EVENT_TYPE, TASK_STATE

from ai.modules.task.task_metrics import TaskMetrics, TraceUsage
from ai.modules.task.task_server import TaskServer

from . import test_task_engine_sharing as sharing
from .test_event_routing import _capture, _two_holders, _unlogged
from .test_task_engine_sharing import _server

catalog = sharing.catalog
engines = sharing.engines


@pytest.mark.asyncio
async def test_multi_holder_status_update_loop_only_targets_dirty_control(catalog, engines, monkeypatch):
    """_status_update_loop delivers periodic status only to dirty controls; idle siblings are skipped."""
    import ai.modules.task.task_engine as te_mod

    monkeypatch.setattr(te_mod, 'CONST_STATUS_UPDATE_FREQ', 0.01)

    ts = _server()
    a, b = await _two_holders(ts, shared=True)
    engine = a.task
    task_events, _ = _capture(ts)
    _unlogged(engine)

    # Idle metric ticks on a multi-holder engine must not schedule a status storm
    engine._status_updated = False
    engine._status_dirty_controls.clear()
    engine._status_broadcast_all = False
    engine._on_metrics_updated()
    assert engine._status_updated is False

    # Activity on control `a` marks only `a` dirty
    with engine.request_in_flight(a.key):
        engine._on_metrics_updated()
    assert engine._status_updated is True
    assert engine._status_broadcast_all is False
    assert engine._status_dirty_controls == {a.key}

    # Drive _status_update_loop for one tick using an explicit completion event (no fixed-interval polling)
    delivered = asyncio.Event()

    async def _signal_delivery(*args, **kwargs):
        delivered.set()

    task_events.side_effect = _signal_delivery
    engine._status.state = TASK_STATE.RUNNING.value
    loop_task = asyncio.create_task(engine._status_update_loop())
    try:
        await asyncio.wait_for(delivered.wait(), timeout=2.0)
    finally:
        engine._status.state = TASK_STATE.COMPLETED.value
        loop_task.cancel()
        try:
            await loop_task
        except asyncio.CancelledError:
            pass

    delivered_keys = [c.kwargs['key'] for c in task_events.await_args_list]
    assert delivered_keys == [a.key]
    assert engine._status_dirty_controls == set()
    assert engine._status_updated is False


@pytest.mark.asyncio
async def test_post_completion_metrics_settlement_marks_owning_control_dirty(catalog, engines):
    """Settled tokens / advisoryUsage arriving after in_flight == 0 still trigger status for that control."""
    ts = _server()
    a, b = await _two_holders(ts, shared=True)
    engine = a.task
    task_events, _ = _capture(ts)
    _unlogged(engine)

    metrics = TaskMetrics(
        pid=os.getpid(),
        task_id=engine.id,
        task_status=engine._status,
        on_update_callback=engine._on_metrics_updated,
    )
    engine._task_metrics = metrics
    engine._status_updated = False
    engine._status_dirty_controls.clear()
    engine._status_broadcast_all = False

    # Simulate post-completion advisory count mutation with zero requests in flight
    usage = TraceUsage(control_key=a.key)
    ctrl_usage = metrics._control(usage)
    metrics._add_advisory(ctrl_usage, {'llm.input_tokens:openai:gpt-4o': 42})
    engine._on_metrics_updated()

    assert engine._status_updated is True
    assert engine._status_broadcast_all is False
    assert engine._status_dirty_controls == {a.key}

    await engine._send_status_update(target_keys=set(engine._status_dirty_controls))
    assert [c.kwargs['key'] for c in task_events.await_args_list] == [a.key]


@pytest.mark.asyncio
async def test_subset_status_update_preserves_remaining_dirty_controls(catalog, engines):
    """Sending a subset of target_keys keeps _status_updated True for unsent controls."""
    ts = _server()
    a, b = await _two_holders(ts, shared=True)
    engine = a.task
    task_events, _ = _capture(ts)
    _unlogged(engine)

    engine._status_dirty_controls = {a.key, b.key}
    engine._status_broadcast_all = False
    engine._status_updated = True

    await engine._send_status_update(target_keys={a.key})

    assert [c.kwargs['key'] for c in task_events.await_args_list] == [a.key]
    assert engine._status_dirty_controls == {b.key}
    assert engine._status_updated is True


@pytest.mark.asyncio
async def test_shared_multi_holder_scrubbed_status_event_does_not_broadcast_all(catalog, engines):
    """Scrubbed engine-wide status warnings on a shared multi-holder engine do not set _status_broadcast_all."""
    ts = _server()
    a, b = await _two_holders(ts, shared=True)
    engine = a.task
    _capture(ts)
    _unlogged(engine)

    engine._status_updated = False
    engine._status_dirty_controls.clear()
    engine._status_broadcast_all = False

    await engine.on_event({'event': 'apaevt_status_warning', 'body': {'message': 'engine noise'}})
    assert engine._status_broadcast_all is False
    assert engine._status_updated is False


@pytest.mark.asyncio
async def test_engine_wide_status_update_still_reaches_all_holders(catalog, engines):
    """Direct _send_status_update() and send_scheduled_updates() still reach every holder."""
    ts = _server()
    a, b = await _two_holders(ts, shared=True)
    engine = a.task
    task_events, _ = _capture(ts)
    _unlogged(engine)

    engine.send_scheduled_updates()
    assert engine._status_broadcast_all is True
    await engine._send_status_update()

    delivered_keys = {c.kwargs['key'] for c in task_events.await_args_list}
    assert delivered_keys == {a.key, b.key}
    assert engine._status_broadcast_all is False


@pytest.mark.asyncio
async def test_fan_out_task_event_delivers_concurrently_without_head_of_line_blocking():
    """A stalled monitor connection must not block a healthy monitor behind it for SUMMARY events."""
    ts = TaskServer.__new__(TaskServer)
    ts.debug_message = lambda _msg: None

    release_slow = asyncio.Event()
    fast_received = asyncio.Event()

    class _SlowConn:
        async def send_task_event(self, *args, **kwargs):
            await release_slow.wait()

    class _FastConn:
        async def send_task_event(self, *args, **kwargs):
            fast_received.set()

    ts._connections = {1: _SlowConn(), 2: _FastConn()}

    fan_out = asyncio.create_task(
        ts._fan_out_task_event(
            EVENT_TYPE.SUMMARY,
            key='ctrl-1',
            event={'event': 'apaevt_status_update', 'body': {}},
            opener=None,
        )
    )
    try:
        await asyncio.wait_for(fast_received.wait(), timeout=1.0)
    finally:
        release_slow.set()
        await asyncio.wait_for(fan_out, timeout=1.0)


@pytest.mark.asyncio
async def test_fan_out_task_event_keeps_lifecycle_events_in_order_per_connection():
    """EVENT_TYPE.TASK lifecycle events reach each connection in order; a stalled one holds back no other.

    Each connection drains its own FIFO queue (``_enqueue_delivery``): the lifecycle order is per listener, so a
    listener stalled on one transition still gets the next one after it, and the others are not held behind it.
    """
    ts = TaskServer.__new__(TaskServer)
    ts.debug_message = lambda _msg: None

    first_entered = asyncio.Event()
    release_first = asyncio.Event()
    first_seen = []
    second_seen = []

    class _FirstConn:
        async def send_task_event(self, *args, **kwargs):
            first_seen.append(kwargs['event']['body']['action'])
            first_entered.set()
            await release_first.wait()

    class _SecondConn:
        async def send_task_event(self, *args, **kwargs):
            second_seen.append(kwargs['event']['body']['action'])

    ts._connections = {1: _FirstConn(), 2: _SecondConn()}

    async def lifecycle(action):
        await ts._fan_out_task_event(
            EVENT_TYPE.TASK,
            key='ctrl-1',
            event={'event': 'apaevt_task', 'body': {'action': action}},
            opener=None,
        )

    try:
        await asyncio.wait_for(lifecycle('begin'), timeout=2.0)
        await asyncio.wait_for(first_entered.wait(), timeout=1.0)
        await asyncio.wait_for(lifecycle('end'), timeout=2.0)
        # The second listener is not held behind the first, and sees both transitions in order
        for _ in range(100):
            if second_seen == ['begin', 'end']:
                break
            await asyncio.sleep(0.01)
        assert second_seen == ['begin', 'end']
        # The stalled first listener has not been handed the next transition before its current one settled
        assert first_seen == ['begin']
    finally:
        release_first.set()
    for _ in range(100):
        if first_seen == ['begin', 'end']:
            break
        await asyncio.sleep(0.01)
    assert first_seen == ['begin', 'end']
    for conn_id in list(ts._delivery_queues()):
        ts._cancel_conn_delivery(conn_id)


@pytest.mark.asyncio
async def test_private_multi_holder_notifies_all_holders_on_engine_wide_status_changes(catalog, engines):
    """On a private multi-holder engine, shared counts, requestsInFlight, and metrics mark all holders dirty."""
    ts = _server()
    a, b = await _two_holders(ts, shared=False)
    engine = a.task
    _capture(ts)
    _unlogged(engine)

    # 1) request_in_flight marks all private holders dirty (broadcast_all)
    engine._status_updated = False
    engine._status_broadcast_all = False
    engine._status_dirty_controls.clear()
    with engine.request_in_flight(a.key):
        assert engine._status_broadcast_all is True

    # 2) _on_metrics_updated marks all private holders dirty
    engine._status_updated = False
    engine._status_broadcast_all = False
    engine._status_dirty_controls.clear()
    engine._on_metrics_updated()
    assert engine._status_broadcast_all is True

    # 3) apaevt_status_counts marks all private holders dirty for SUMMARY while scoping DETAIL to active controls
    engine._status_updated = False
    engine._status_broadcast_all = False
    engine._status_dirty_controls.clear()
    await engine.on_event({'event': 'apaevt_status_counts', 'body': {'totalCount': 5}})
    assert engine._status_broadcast_all is True
