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

"""A caller's W3C trace context rides its request tree: every event of the tree carries the caller's traceparent."""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
from rocketride import EVENT_TYPE

from ai.modules.task.commands.cmd_data import DataCommands
from ai.modules.task.task_engine import TaskEngine
from ai.modules.task.trace_owner import traceparent_argument
from ai.modules.task.types import TaskError

from . import test_task_engine_sharing as sharing
from .commands.test_cmd_submit import _conn, _submit
from .test_task_engine_sharing import ADDRESS, _caller, _data_conn, _pipeline, _server, _start

catalog = sharing.catalog
deployments = sharing.deployments
engines = sharing.engines
serving = sharing.serving

TRACEPARENT = '00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01'


def _engine_emits_sse(ts, monkeypatch, seen):
    """The engine: a node of the request's tree emits an SSE while the frame runs; an open answers slot 1."""
    ts.broadcast_task_event = AsyncMock()

    async def send(self, request):
        arguments = request['arguments']
        seen.append(arguments)
        number = (
            arguments['_caller']['traceId'] if '_caller' in arguments and 'traceId' in arguments['_caller'] else None
        )
        tree = self.trace_ref(number) if number is not None else None
        if tree is not None:
            self._run_log_failed = set(self.holds)
            sse = {'event': 'apaevt_sse', 'body': {'traceId': number, 'type': 'x', 'traceparent': 'forged'}}
            await self._forward_task_event(EVENT_TYPE.SSE, sse)
        if arguments['subcommand'] == 'open':
            return {'body': {'pipeId': 1, 'traceId': tree}}
        return {'body': {'objects': 1, 'traceId': tree}}

    monkeypatch.setattr(TaskEngine, '_send_data', send)
    monkeypatch.setattr(TaskEngine, 'wait_for_running', AsyncMock())


def _delivered(ts):
    """The body of the last task event the server delivered."""
    return ts.broadcast_task_event.await_args.kwargs['event']['body']


@pytest.mark.parametrize(
    'value',
    [
        TRACEPARENT,
        # Another version, in the 55-character form
        '01-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01',
    ],
)
def test_a_w3c_traceparent_is_taken_as_it_is(value):
    assert traceparent_argument(value) == value
    assert traceparent_argument(None) == ''


@pytest.mark.parametrize(
    'value',
    [
        '',
        'abc123',
        TRACEPARENT.upper(),
        TRACEPARENT + '-extra',
        '01-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01-' + 'x' * 100_000,
        'ff-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01',
        '00-00000000000000000000000000000000-00f067aa0ba902b7-01',
        '00-4bf92f3577b34da6a3ce929d0e0e4736-0000000000000000-01',
        42,
    ],
)
def test_anything_else_is_invalid_argument_naming_the_field(value):
    with pytest.raises(TaskError) as err:
        traceparent_argument(value)
    assert err.value.code == TaskError.INVALID_ARGUMENT and err.value.field == 'traceparent'


@pytest.mark.asyncio
async def test_a_one_frame_requests_events_carry_the_callers_traceparent(catalog, engines, monkeypatch):
    ts = _server()
    control = await _start(ts, _pipeline())
    conn = _data_conn(ts, control)
    seen = []
    _engine_emits_sse(ts, monkeypatch, seen)
    arguments = {'subcommand': 'process', 'object': {'name': 'x'}, 'mimeType': 'text/plain', 'data': b'1'}

    await DataCommands.on_rrext_process(
        conn, {'command': 'rrext_process', 'seq': 5, 'arguments': {**arguments, 'traceparent': TRACEPARENT}}
    )

    # The server's value, never one the node's line named; the engine is not sent it
    assert _delivered(ts)['controlId'] == control.key and _delivered(ts)['traceparent'] == TRACEPARENT
    assert 'traceparent' not in seen[0]

    # A request that sent none: its events carry none, whatever the node's line said
    await DataCommands.on_rrext_process(conn, {'command': 'rrext_process', 'seq': 6, 'arguments': arguments})
    assert 'traceparent' not in _delivered(ts)


@pytest.mark.asyncio
async def test_an_open_pipes_events_carry_the_traceparent_its_open_sent_even_late(catalog, engines, monkeypatch):
    ts = _server()
    control = await _start(ts, _pipeline())
    conn = _data_conn(ts, control)
    seen = []
    _engine_emits_sse(ts, monkeypatch, seen)
    opened = {'subcommand': 'open', 'object': {'name': 'x'}, 'mimeType': 'text/plain', 'traceparent': TRACEPARENT}

    await DataCommands.on_rrext_process(conn, {'command': 'rrext_process', 'arguments': opened})
    assert _delivered(ts)['traceparent'] == TRACEPARENT
    await DataCommands.on_rrext_process(
        conn, {'command': 'rrext_process', 'arguments': {'subcommand': 'close', 'pipeId': 1}}
    )

    # Released at the close: an event that left the engine just before it still carries it
    tree = control.task.trace_ref(seen[0]['_caller']['traceId'])
    assert ts.trace_owners.owner(tree).late is True
    await control.task._forward_task_event(
        EVENT_TYPE.SSE, {'event': 'apaevt_sse', 'body': {'traceId': tree, 'type': 'y'}}
    )
    assert _delivered(ts)['late'] is True and _delivered(ts)['traceparent'] == TRACEPARENT


@pytest.mark.asyncio
async def test_a_malformed_traceparent_is_refused_before_any_frame_reaches_the_engine(catalog, engines, monkeypatch):
    ts = _server()
    control = await _start(ts, _pipeline())
    conn = _data_conn(ts, control)
    seen = []
    _engine_emits_sse(ts, monkeypatch, seen)
    arguments = {'subcommand': 'process', 'object': {'name': 'x'}, 'mimeType': 'text/plain', 'data': b'1'}

    with pytest.raises(TaskError) as err:
        await DataCommands.on_rrext_process(
            conn, {'command': 'rrext_process', 'arguments': {**arguments, 'traceparent': 'run-42'}}
        )
    assert err.value.field == 'traceparent' and seen == []


@pytest.mark.asyncio
async def test_an_inline_submits_events_carry_the_callers_traceparent(catalog, engines, deployments, monkeypatch):
    ts = _server()
    deployments.deploy('=team/team-1')
    conn = _conn(ts, _caller())
    seen = []
    _engine_emits_sse(ts, monkeypatch, seen)

    await _submit(conn, name=ADDRESS, data=b'hello', traceparent=TRACEPARENT)
    assert _delivered(ts)['traceparent'] == TRACEPARENT

    with pytest.raises(TaskError) as err:
        await _submit(conn, name=ADDRESS, data=b'hello', traceparent='run-42')
    assert err.value.field == 'traceparent' and len(seen) == 1
