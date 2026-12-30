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

"""Regression tests for R08-C07-03-b2: _engine_expiry must not strongly pin dead TaskEngines."""

from __future__ import annotations

import asyncio
import gc
import weakref

import pytest

from ai.constants import CONST_ENGINE_IDLE_TTL
from ai.modules.task.task_control import TaskControl

from . import test_task_engine_sharing as sharing
from .test_task_engine_sharing import _pipeline, _server, _start

catalog = sharing.catalog
engines = sharing.engines
clock = sharing.clock


@pytest.mark.asyncio
async def test_terminated_engine_is_gc_collected_before_idle_ttl(catalog, engines, clock):
    """A terminated engine is freed immediately rather than pinned in _engine_expiry for 15 minutes."""
    ts = _server()
    control = await _start(ts, _pipeline(), user='user-a', ttl=60)
    engine_ref = weakref.ref(control.task)

    await ts.stop_task(control.key, reason='user')
    del control
    engines.clear()
    # Let background release tasks finish before checking GC
    if ts._release_tasks:
        await asyncio.gather(*list(ts._release_tasks), return_exceptions=True)
    await asyncio.sleep(0)
    gc.collect()

    assert engine_ref() is None

    # Advancing past CONST_ENGINE_IDLE_TTL pops the dead weakref cleanly without error
    clock.advance(CONST_ENGINE_IDLE_TTL + 1)
    popped = await ts._ttl_cycle()
    assert popped >= 1
    assert ts._engine_expiry == []


@pytest.mark.asyncio
async def test_failed_start_engine_is_gc_collected_immediately(catalog, engines, monkeypatch):
    """An engine whose start_task() fails is not pinned by _engine_expiry."""
    ts = _server()
    captured = []

    async def boom(self):
        captured.append(weakref.ref(self))
        raise RuntimeError('No available ports')

    monkeypatch.setattr(sharing.TaskEngine, 'start_task', boom)

    async def _attempt():
        try:
            await _start(ts, _pipeline(), user='user-a', ttl=60)
        except RuntimeError as exc:
            return str(exc)
        return ''

    err = await _attempt()
    assert 'No available ports' in err
    assert len(captured) == 1
    if ts._release_tasks:
        await asyncio.gather(*list(ts._release_tasks), return_exceptions=True)
    await asyncio.sleep(0)
    gc.collect()
    assert captured[0]() is None


@pytest.mark.asyncio
async def test_expiry_heaps_compact_stale_entries_under_churn():
    """Repeated churn compacts dead entries in _engine_expiry and _control_expiry while keeping live ones."""
    ts = _server()

    class _DummyEngine:
        def __init__(self, *, live: bool = False):
            self.idle_since = 0.0
            self.is_live = live
            self._expiry_gen = 0
            self.limited = False

    live_eng = _DummyEngine(live=True)
    ts._schedule_engine(live_eng)

    live_ctrl = TaskControl(key='live-k', ttl=10**9)
    ts._task_control[live_ctrl.key] = live_ctrl
    ts._schedule_control(live_ctrl)

    for i in range(320):
        eng = _DummyEngine(live=False)
        ts._schedule_engine(eng)
        ctrl = TaskControl(key=f'k-{i}', ttl=10**9)
        ts._schedule_control(ctrl)

    assert len(ts._engine_expiry) < 100
    assert len(ts._control_expiry) < 100
    assert any(entry[2]() is live_eng and entry[1] == live_eng._expiry_gen for entry in ts._engine_expiry)
    assert any(entry[2] == live_ctrl.key and entry[1] == live_ctrl.expiry_gen for entry in ts._control_expiry)


@pytest.mark.asyncio
async def test_message_handler_transport_context_does_not_pin_closed_transport():
    """Copied asyncio Contexts (e.g. TimerHandles) do not retain a closed TransportWebSocket."""
    import contextvars
    from rocketride.core.transport import handling_a_message_of
    from rocketride.core.transport_websocket import TransportWebSocket

    captured_ctx = None
    transport = TransportWebSocket('ws://localhost:1')
    transport._connected = True
    ref = weakref.ref(transport)

    async def on_receive(_msg):
        nonlocal captured_ctx
        current = ref()
        assert current is not None
        assert handling_a_message_of(current) is True
        captured_ctx = contextvars.copy_context()

    transport.bind(on_receive=on_receive)
    await transport._receive_data('{"type":"event","event":"x"}')
    assert captured_ctx is not None

    del transport
    gc.collect()
    assert ref() is None
    assert captured_ctx is not None
