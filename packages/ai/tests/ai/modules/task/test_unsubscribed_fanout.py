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

"""Regression tests for R02-C07-02-b3: skip unsubscribed clients and scope multi-holder DETAIL events."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from rocketride import EVENT_TYPE

from ai.modules.task.commands.cmd_monitor import MonitorCommands
from ai.modules.task.task_server import TaskServer

from . import test_task_engine_sharing as sharing
from .test_event_routing import _capture, _two_holders, _unlogged
from .test_task_engine_sharing import _server

catalog = sharing.catalog
engines = sharing.engines


@pytest.mark.asyncio
async def test_fan_out_task_event_skips_unsubscribed_and_non_matching_connections():
    """Connections with empty _monitors or non-matching event bits are never awaited in _fan_out_task_event."""
    ts = TaskServer.__new__(TaskServer)
    ts.debug_message = lambda _msg: None

    unsubscribed = MagicMock()
    unsubscribed._monitors = {}
    unsubscribed.send_task_event = AsyncMock()

    wrong_bit = MagicMock()
    wrong_bit._monitors = {'*': EVENT_TYPE.TASK}
    wrong_bit.send_task_event = AsyncMock()

    matching = MagicMock()
    matching._monitors = {'*': EVENT_TYPE.SUMMARY}
    matching.send_task_event = AsyncMock()

    ts._connections = {1: unsubscribed, 2: wrong_bit, 3: matching}

    await ts._fan_out_task_event(
        EVENT_TYPE.SUMMARY,
        key='ctrl-1',
        event={'event': 'apaevt_status_update', 'body': {}},
        opener=None,
    )

    unsubscribed.send_task_event.assert_not_awaited()
    wrong_bit.send_task_event.assert_not_awaited()
    matching.send_task_event.assert_awaited_once()


@pytest.mark.asyncio
async def test_broadcast_server_event_skips_unsubscribed_connections():
    """broadcast_server_event skips connections without a matching '*' bit before wait_for."""
    ts = TaskServer.__new__(TaskServer)
    ts.debug_message = lambda _msg: None

    unsubscribed = MagicMock()
    unsubscribed._monitors = {}
    unsubscribed.send_server_event = AsyncMock()

    matching = MagicMock()
    matching._monitors = {'*': EVENT_TYPE.DASHBOARD}
    matching.send_server_event = AsyncMock()

    ts._connections = {1: unsubscribed, 2: matching}

    await ts.broadcast_server_event(EVENT_TYPE.DASHBOARD, {'event': 'apaevt_dashboard', 'body': {}})

    unsubscribed.send_server_event.assert_not_awaited()
    matching.send_server_event.assert_awaited_once()


@pytest.mark.asyncio
async def test_deliver_task_event_short_circuits_before_control_lookup_when_unsubscribed():
    """_deliver_task_event returns before control_by_key / run_view when _monitors has no matching bit."""
    conn = MonitorCommands.__new__(MonitorCommands)
    conn._monitors = {}
    conn._server = MagicMock()
    conn._server.control_by_key = MagicMock(side_effect=AssertionError('must not look up control'))

    await conn._deliver_task_event(EVENT_TYPE.SUMMARY, 'ctrl-1', {'event': 'apaevt_status_update', 'body': {}})
    conn._server.control_by_key.assert_not_called()


@pytest.mark.asyncio
async def test_multi_holder_private_engine_scopes_detail_events_to_active_controls(catalog, engines):
    """On a multi-holder private (@spec) engine, DETAIL status events only route to active controls."""
    ts = _server()
    a, b = await _two_holders(ts, shared=False)
    engine = a.task
    task_events, _ = _capture(ts)
    _unlogged(engine)

    engine._status_dirty_controls.clear()
    engine._status_updated = False

    # Idle: no DETAIL fan-out to 2 idle holders
    await engine.on_event({'event': 'apaevt_status_counts', 'body': {'totalCount': 1}})
    assert task_events.await_args_list == []

    # Active request on control `a`: DETAIL routes only to `a`, not idle `b`
    with engine.request_in_flight(a.key):
        await engine.on_event({'event': 'apaevt_status_object', 'body': {'object': 'doc.txt', 'size': 10}})

    assert [c.kwargs['key'] for c in task_events.await_args_list] == [a.key]
