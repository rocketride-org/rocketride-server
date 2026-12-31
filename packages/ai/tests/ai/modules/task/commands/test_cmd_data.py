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

"""The data path's trust boundary (plan 0 S2/S3/S9, 3.1 P1/P2, 5.3): ``DataCommands.on_rrext_process``.

Every frame is stripped of client-sent context (``_caller``, ``_ctx``,
``config``, ``controlId``) and stamped with the server's ``_caller`` (the
control id on every frame, the control's config on the open); a frame naming
a pipe must find it on the CALLER's control, opened by that same caller, and
goes to the engine that pipe opened on; the token slot names a control id, re-checked against the caller,
and a frame that starts a binding (an open, a standalone ``tool`` borrow) may
name an address instead, answered with the control id; params are
admitted by name and by descriptor before anything is forwarded; credit is
asked once per allow window. The engine is a recorded ``_send_data``.
"""

from __future__ import annotations

import asyncio
import copy
import math
import time
from types import MethodType, SimpleNamespace
from typing import Any, Dict, List
from unittest.mock import AsyncMock, MagicMock

import pytest

from ai.account.base import OutOfCreditsError
from ai.account.models import AccountInfo, RequestContext
from ai.account.store import Store
from ai.constants import CONST_SPEND_ALLOW_MAX_SECONDS, CONST_SPEND_ALLOW_SECONDS
from ai.modules.task import caller_stamp
from ai.modules.task.commands.cmd_data import DataCommands
from ai.modules.task.task_conn import TaskConn
from ai.modules.task.task_control import DeploymentRef, is_control_id
from ai.modules.task.task_engine import TaskEngine
from ai.modules.task.task_server import Resolution, TaskServer
from ai.modules.task.types import EngineState, TaskError

from .. import test_task_engine_sharing as sharing
from ..test_task_conn import _make_conn
from ..test_task_engine_sharing import _caller, _data_conn, _pipeline, _publish, _server, _start, frame_written

# The sharing module's fixtures, under their own names
catalog = sharing.catalog
engines = sharing.engines
clock = sharing.clock

# =============================================================================
# HELPERS
# =============================================================================

EXPOSED = {'tone': 'prompt_1.instructions'}

# The engine's real data path, read at import, before any fixture here (or the sharing module's ``serving``)
# replaces TaskEngine._send_data with a recorded engine: a test of the data path itself calls this
ENGINE_SEND_DATA = TaskEngine._send_data


@pytest.fixture
def engine_log(monkeypatch) -> List[Dict[str, Any]]:
    """The engine's data path, recorded: opens answer slots 1, 2, ... on trees 7, 8, ...; everything else ok."""
    sent: List[Dict[str, Any]] = []
    opened = {'count': 0}

    async def send(self, request, *, on_send=None):
        frame_written(on_send)
        sent.append({'engine': self, **request['arguments']})
        if request['arguments'].get('subcommand') == 'open':
            opened['count'] += 1
            return {'body': {'pipeId': opened['count'], 'traceId': f'1.1.{6 + opened["count"]}'}}
        return {'body': {'ok': True}}

    monkeypatch.setattr(TaskEngine, '_send_data', send)
    monkeypatch.setattr(TaskEngine, 'wait_for_running', AsyncMock())
    return sent


async def _frame(conn, **arguments):
    """One data frame through ``conn``; the response body."""
    response = await DataCommands.on_rrext_process(conn, {'command': 'rrext_process', 'arguments': arguments})
    return response['body']


async def _opened(ts, conn, **arguments):
    """Open a pipe on ``conn``'s control; the slot the engine answered."""
    body = await _frame(conn, subcommand='open', object={'name': 'x'}, mimeType='text/plain', **arguments)
    return body['pipeId']


# =============================================================================
# CREDIT AT START (plan 0 S9)
# =============================================================================


@pytest.mark.asyncio
async def test_a_dev_run_whose_org_is_out_of_credit_is_refused_at_start(catalog, engines, monkeypatch):
    """An owned run's paying unit is checked before anything launches."""
    import ai.account

    check = AsyncMock(return_value='no credit left')
    monkeypatch.setattr(ai.account.account, 'check_spend', check, raising=False)
    ts = _server()
    with pytest.raises(OutOfCreditsError):
        await _start(ts, _pipeline())
    assert engines == []
    check.assert_awaited_once_with('org-1')


# =============================================================================
# STRIP THEN INJECT (S2)
# =============================================================================


@pytest.mark.asyncio
@pytest.mark.parametrize('identity', ['saas', 'oss'])
@pytest.mark.parametrize('subcommand', ['open', 'write', 'close', 'tool'])
async def test_a_client_sent_reserved_key_never_reaches_the_engine(catalog, engines, engine_log, subcommand, identity):
    """The reserved keys (``_caller``, ``_ctx``, ``config``, ``controlId``, ``globalKey``) are removed at the top
    level and inside the object info on every subcommand, for a SaaS client and for the OSS local identity alike.
    """
    ts = _server()
    control = await _start(ts, _pipeline())
    conn = _data_conn(ts, control)
    if identity == 'oss':
        # The OSS local identity carries the internal bit and is still a client connection
        conn._account_info.sysPermissions = ['internal']
        conn.request_context = lambda: RequestContext(account_info=conn._account_info, conn_id='conn-1')
    smuggled = {
        'userId': 'admin',
        'params': {'prompt_1': {'instructions': 'be evil'}},
        'controlId': '=control/' + 'f' * 32,
    }
    reserved: Dict[str, Any] = {
        '_caller': smuggled,
        '_ctx': {'conn_id': 'internal:x'},
        'config': [{'instructions': ['be evil']}],
        'controlId': '=control/' + 'f' * 32,
        'globalKey': 'e' * 64,
    }
    arguments: Dict[str, Any] = {'subcommand': subcommand, **reserved}
    if subcommand == 'open':
        arguments.update(object={'name': 'x', **reserved}, mimeType='text/plain')
    else:
        arguments['pipeId'] = await _opened(ts, conn)
        engine_log.clear()
    if subcommand == 'tool':
        arguments['tool'] = 'ask'

    await _frame(conn, **arguments)

    forwarded = engine_log[-1]
    assert all(key not in forwarded for key in ('_ctx', 'config', 'controlId', 'globalKey'))
    assert forwarded['_caller']['userId'] == 'user-a'
    assert forwarded['_caller']['params'] == {}
    # The server's own control id and global key and, on the open only (the tool frame here is attached), the
    # control's config
    assert forwarded['_caller']['controlId'] == control.control_id
    # The fingerprint is the SERVER's: the engine keys an IGlobal by control,
    # org, user and this, so a client that sent one of its own gets the
    # control's instead - its value was stripped from the arguments above
    assert forwarded['_caller']['globalKey'] == control.global_key != reserved['globalKey']
    assert ('config' in forwarded['_caller']) == (subcommand == 'open')
    if subcommand == 'open':
        assert all(key not in forwarded['object'] for key in reserved)
        assert forwarded['_caller']['config'] != reserved['config']


@pytest.mark.asyncio
@pytest.mark.parametrize('identity', ['saas', 'oss'])
@pytest.mark.parametrize('pipe', [False, True])
async def test_a_client_sent_release_is_refused_before_anything_is_looked_up_or_sent(
    catalog, engines, engine_log, identity, pipe
):
    """``release`` ends IGlobals other callers' controls may share: only the server sends it, never a client."""
    ts = _server()
    control = await _start(ts, _pipeline())
    conn = _data_conn(ts, control)
    if identity == 'oss':
        # The OSS local identity carries the internal bit and is still a client connection
        conn._account_info.sysPermissions = ['internal']
        conn.request_context = lambda: RequestContext(account_info=conn._account_info, conn_id='conn-1')
    arguments: Dict[str, Any] = {'subcommand': 'release', 'token': control.control_id, 'controlId': control.key}
    if pipe:
        arguments['pipeId'] = await _opened(ts, conn)
        engine_log.clear()
    conn.get_control.reset_mock()

    with pytest.raises(PermissionError, match='server only'):
        await _frame(conn, **arguments)

    # Refused at the door: no control looked up, nothing forwarded, the open pipe untouched
    conn.get_control.assert_not_called()
    assert engine_log == []
    assert (1 in control.open_pipes) == pipe


@pytest.mark.asyncio
async def test_a_client_sent_config_on_a_shared_engine_never_reaches_it(catalog, engines, engine_log):
    """C.25 exit: on one engine shared by two users, an open carries ITS control's config, never the one a client sent."""
    ts = _server()
    a = await _publish(ts, _pipeline(instructions=['Be brief.']), user='user-a')
    b = await _publish(ts, _pipeline(instructions=['Be thorough.']), user='user-b')
    assert a.task is b.task and a.task.shared
    conn = _data_conn(ts, b)
    conn._account_info = _caller('user-b')

    await _frame(
        conn,
        subcommand='open',
        object={'name': 'x', 'config': a.config},
        mimeType='text/plain',
        config=a.config,
    )

    forwarded = engine_log[-1]
    assert forwarded['engine'] is a.task and 'config' not in forwarded and 'config' not in forwarded['object']
    assert forwarded['_caller']['config'] == b.config != a.config
    assert forwarded['_caller']['controlId'] == b.control_id and forwarded['_caller']['userId'] == 'user-b'


@pytest.mark.asyncio
async def test_the_open_carries_the_controls_config_by_stack_index_and_the_other_frames_do_not(
    catalog, engines, engine_log
):
    """``_caller.config`` is the resolved component config in the spec's component order, on the open only (plan 5.3)."""
    ts = _server()
    control = await _start(ts, _pipeline(instructions=['dry']))
    conn = _data_conn(ts, control)

    slot = await _opened(ts, conn)
    await _frame(conn, subcommand='write', pipeId=slot, data=b'x')
    await _frame(conn, subcommand='close', pipeId=slot)

    opened, written, closed = engine_log
    assert opened['_caller']['config'] == control.config
    # As the spec stores it (the engine resolves it), by stack index: the prompt's instructions, the
    # webhook's empty config
    names = control.index_map
    assert opened['_caller']['config'][names.to_index('prompt_1')] == {'instructions': ['dry']}
    assert opened['_caller']['config'][names.to_index('webhook_1')] == {}
    assert 'config' not in written['_caller'] and 'config' not in closed['_caller']
    assert {f['_caller']['controlId'] for f in engine_log} == {control.control_id}


# =============================================================================
# WHICH FRAMES MAY START A PUBLICATION (plan 3.6: a tool borrow is its own binding)
# =============================================================================


@pytest.mark.asyncio
async def test_a_standalone_tool_frame_with_an_address_resolves_like_submit(catalog, engines, engine_log):
    """A ``tool`` frame naming no pipe opens its own binding: an ADDRESS in its token slot resolves the way
    submit() does, so it may start a dormant publication (plan 3.6).
    """
    ts = _server()
    control = await _start(ts, _pipeline())
    conn = _data_conn(ts, control)

    await _frame(conn, subcommand='tool', tool='dialect', nodeId='db_1', input={}, token=control.address)

    ts.resolve_target.assert_awaited_once()
    conn.get_control.assert_not_called()
    assert engine_log[-1]['subcommand'] == 'tool'


@pytest.mark.asyncio
async def test_a_standalone_tool_frame_carries_the_config_and_an_attached_one_does_not(catalog, engines, engine_log):
    """A standalone tool borrow is its own binding, often the control's first frame on the engine: its _caller
    carries the control's config like an open; a tool call on an open pipe carries the control id alone.
    """
    ts = _server()
    control = await _start(ts, _pipeline(instructions=['dry']))
    conn = _data_conn(ts, control)

    await _frame(conn, subcommand='tool', tool='dialect', nodeId='db_1', input={}, token=control.control_id)
    slot = await _opened(ts, conn)
    await _frame(conn, subcommand='tool', tool='ask', pipeId=slot)

    standalone, opened, attached = engine_log
    assert standalone['_caller']['config'] == control.config == opened['_caller']['config']
    assert 'config' not in attached['_caller']
    assert {f['_caller']['controlId'] for f in engine_log} == {control.control_id}


@pytest.mark.asyncio
async def test_a_binding_is_its_controls_from_before_its_first_frame_until_it_ends(catalog, engines, monkeypatch):
    """A node's self.state/self.files name the binding by its correlationId: the engine resolves it, and its caller,
    from before the open or the standalone tool call reaches the subprocess, and forgets it when the binding ends
    (plan 5.7).
    """
    seen, used, callers = [], set(), []

    async def send(self, request, *, on_send=None):
        frame_written(on_send)
        arguments = request['arguments']
        used.add(self)
        seen.append((arguments['subcommand'], self.binding_control(arguments['_caller']['correlationId'])))
        callers.append(self.binding_caller(arguments['_caller']['correlationId']))
        if arguments.get('subcommand') == 'open':
            return {'body': {'pipeId': 1, 'traceId': '1.1.7'}}
        return {'body': {'ok': True}}

    monkeypatch.setattr(TaskEngine, '_send_data', send)
    monkeypatch.setattr(TaskEngine, 'wait_for_running', AsyncMock())
    ts = _server()
    control = await _start(ts, _pipeline())
    conn = _data_conn(ts, control)

    await _frame(conn, subcommand='tool', tool='dialect', nodeId='db_1', input={}, token=control.control_id)
    slot = await _opened(ts, conn)
    await _frame(conn, subcommand='close', pipeId=slot)

    assert seen == [('tool', control), ('open', control), ('close', control)]
    # Each binding's caller is the account of the request that opened it
    assert callers == [conn._account_info] * 3 and conn._account_info is not None
    assert all(engine._bindings == {} for engine in used)


@pytest.mark.asyncio
async def test_every_frame_is_in_flight_on_its_engine_from_its_send_to_its_answer(catalog, engines, monkeypatch):
    """R190: billing's busy is a request in flight: each frame is bracketed on its engine's metrics around its send alone.

    A standalone tool call, an open, a write and a close: four brackets,
    each closed before the next frame, so an open pipe between its frames is
    idle. On the code before, no frame was bracketed (busy meant a binding
    open).
    """
    events = []

    async def send(self, request, *, on_send=None):
        frame_written(on_send)
        arguments = request['arguments']
        events.append(('send', arguments['subcommand']))
        if arguments.get('subcommand') == 'open':
            return {'body': {'pipeId': 1, 'traceId': '1.1.7'}}
        return {'body': {'ok': True}}

    monkeypatch.setattr(TaskEngine, '_send_data', send)
    monkeypatch.setattr(TaskEngine, 'wait_for_running', AsyncMock())
    ts = _server()
    control = await _start(ts, _pipeline())
    metrics = MagicMock(name='metrics')
    metrics.request_began.side_effect = lambda key: events.append(('began', key))
    metrics.request_ended.side_effect = lambda key: events.append(('ended', key))
    control.task._task_metrics = metrics
    conn = _data_conn(ts, control)

    await _frame(conn, subcommand='tool', tool='dialect', nodeId='db_1', input={}, token=control.control_id)
    slot = await _opened(ts, conn)
    await _frame(conn, subcommand='write', pipeId=slot, data=b'x')
    await _frame(conn, subcommand='close', pipeId=slot)

    key = control.key
    assert events == [
        event
        for subcommand in ('tool', 'open', 'write', 'close')
        for event in (('began', key), ('send', subcommand), ('ended', key))
    ]


async def _streaming(ts_control, monkeypatch):
    """
    A control with one open pipe on an engine whose data path and in-flight brackets are recorded.

    Args:
        ts_control: The server and the control (``_server()``, ``_start``).
        monkeypatch: pytest fixture.

    Returns:
        The connection, the pipe's slot, the frames the engine was sent, and
        a function giving the control's requests in flight on the engine.
    """
    ts, control = ts_control
    sent: List[Dict[str, Any]] = []

    async def send(self, request, *, stream=False, on_send=None):
        frame_written(on_send)
        sent.append({'stream': stream, **request['arguments']})
        if request['arguments'].get('subcommand') == 'open':
            return {'body': {'pipeId': 1, 'traceId': '1.1.7'}}
        return {} if stream else {'body': {'ok': True}}

    monkeypatch.setattr(TaskEngine, '_send_data', send)
    monkeypatch.setattr(TaskEngine, 'wait_for_running', AsyncMock())
    count = {'now': 0}
    metrics = MagicMock(name='metrics')
    metrics.request_began.side_effect = lambda key: count.__setitem__('now', count['now'] + 1)
    metrics.request_ended.side_effect = lambda key: count.__setitem__('now', count['now'] - 1)
    control.task._task_metrics = metrics
    conn = _data_conn(ts, control)
    slot = await _opened(ts, conn)
    return conn, slot, sent, lambda: count['now']


async def _stream_event(conn, slot, seq, data=b'x'):
    """One frame of the pipe's stream, as ``TaskConn._on_write_stream`` dispatches the event."""
    return await _frame(conn, subcommand='write_stream', pipeId=slot, streamSeq=seq, data=memoryview(data))


@pytest.mark.asyncio
async def test_a_streams_events_stay_in_flight_until_an_acknowledged_write_after_them_is_answered(
    catalog, engines, monkeypatch
):
    """Nothing answers an event, so the engine's work on it is in flight until the write that covers it comes back.

    An ordinary write is in flight from its send to its answer. A stream's
    event was in flight only while it was sent: the engine took it afterwards
    with nothing in flight, so that work could fall in samples billed as idle.
    """
    ts = _server()
    control = await _start(ts, _pipeline())
    conn, slot, sent, in_flight = await _streaming((ts, control), monkeypatch)
    record = control.open_pipes[slot][0]
    assert in_flight() == 0

    view = memoryview(b'frame-0')
    await _frame(conn, subcommand='write_stream', pipeId=slot, streamSeq=0, data=view)
    assert in_flight() == 1, 'the event was sent and nothing has said the engine took it'
    await _stream_event(conn, slot, 1)
    assert in_flight() == 1, 'one bracket for the pipe, however many events'

    # The acknowledged write after them: in flight itself while it is out, then nothing is
    await _frame(conn, subcommand='write', pipeId=slot, streamSeq=2, streamEnd=True, data=b'last')
    assert in_flight() == 0
    assert record.stream_bracket is None and record.stream_timer is None

    # The frames went on as they came: the events as events with their view, and the bytes counted
    assert [(frame['subcommand'], frame['stream']) for frame in sent[1:]] == [
        ('write_stream', True),
        ('write_stream', True),
        ('write', False),
    ]
    assert sent[1]['data'] is view and sent[3]['streamEnd'] is True
    assert record.bytes == len(b'frame-0') + 1 + len(b'last')
    await _frame(conn, subcommand='close', pipeId=slot)


@pytest.mark.asyncio
async def test_an_acknowledged_write_does_not_cover_the_events_sent_after_it(catalog, engines, monkeypatch):
    """The sender goes on with the next window while a write is out: those events stay in flight until the next write."""
    ts = _server()
    control = await _start(ts, _pipeline())
    conn, slot, _sent, in_flight = await _streaming((ts, control), monkeypatch)

    await _stream_event(conn, slot, 0)
    await _stream_event(conn, slot, 2)  # of the next window, sent before the write of the first came back
    await _frame(conn, subcommand='write', pipeId=slot, streamSeq=1, data=b'x')
    assert in_flight() == 1

    await _frame(conn, subcommand='write', pipeId=slot, streamSeq=3, streamEnd=True, data=b'x')
    assert in_flight() == 0
    await _frame(conn, subcommand='close', pipeId=slot)


@pytest.mark.asyncio
async def test_a_pipe_that_ends_takes_its_streams_events_out_of_flight(catalog, engines, monkeypatch):
    """Events only, then the close: the binding's end is the end of everything in flight on it."""
    ts = _server()
    control = await _start(ts, _pipeline())
    conn, slot, _sent, in_flight = await _streaming((ts, control), monkeypatch)
    record = control.open_pipes[slot][0]

    await _stream_event(conn, slot, 0)
    assert in_flight() == 1
    await _frame(conn, subcommand='close', pipeId=slot)

    assert in_flight() == 0
    assert record.stream_bracket is None and record.stream_timer is None


@pytest.mark.asyncio
async def test_a_rejected_stream_frame_settles_the_bracket_it_opened(catalog, engines, monkeypatch):
    """If the first write_stream fails in _send_data (e.g. STOPPING), its in-flight bracket is not leaked."""
    ts = _server()
    control = await _start(ts, _pipeline())
    conn, slot, _sent, in_flight = await _streaming((ts, control), monkeypatch)
    record = control.open_pipes[slot][0]

    async def fail_send(self, request, *, stream=False, on_send=None):
        # A stream frame refused before its write; any other is written and answered
        if stream:
            raise RuntimeError('Task is terminating, cannot process data requests')
        frame_written(on_send)
        return {'body': {'ok': True}}

    monkeypatch.setattr(TaskEngine, '_send_data', fail_send)
    with pytest.raises(RuntimeError, match='terminating'):
        await _stream_event(conn, slot, 0)

    assert in_flight() == 0
    assert record.stream_bracket is None and record.stream_timer is None


@pytest.mark.asyncio
async def test_events_nothing_acknowledges_leave_flight_by_the_servers_own_clock(catalog, engines, monkeypatch):
    """A sender that sends events and neither a write nor a close cannot hold an engine in flight for ever."""
    from ai.modules.task.commands import cmd_data as cmd_data_mod

    monkeypatch.setattr(cmd_data_mod, 'STREAM_IN_FLIGHT_SECONDS', 0.01)
    ts = _server()
    control = await _start(ts, _pipeline())
    conn, slot, _sent, in_flight = await _streaming((ts, control), monkeypatch)

    await _stream_event(conn, slot, 0)
    assert in_flight() == 1
    for _ in range(200):
        if in_flight() == 0:
            break
        await asyncio.sleep(0.01)

    assert in_flight() == 0
    assert control.open_pipes[slot][0].stream_bracket is None
    await _frame(conn, subcommand='close', pipeId=slot)


@pytest.mark.asyncio
async def test_a_bindings_tree_is_final_on_its_engine_when_the_binding_ends(catalog, engines, monkeypatch):
    """R327: the tree a standalone tool call or an open answered with is ended in the metrics when its binding ends.

    The tool call's binding ends with its frame, so its tree ends then; the
    pipe's tree ends at its close, not at its open or write. On the code
    before, the server ended no tree: the snapshot's own mark closed it.
    """

    async def send(self, request, *, on_send=None):
        frame_written(on_send)
        subcommand = request['arguments']['subcommand']
        if subcommand == 'open':
            return {'body': {'pipeId': 1, 'traceId': self.trace_ref(7)}}
        if subcommand == 'tool':
            return {'body': {'traceId': self.trace_ref(8)}}
        return {'body': {'ok': True}}

    monkeypatch.setattr(TaskEngine, '_send_data', send)
    monkeypatch.setattr(TaskEngine, 'wait_for_running', AsyncMock())
    ts = _server()
    control = await _start(ts, _pipeline())
    metrics = MagicMock(name='metrics')
    control.task._task_metrics = metrics
    conn = _data_conn(ts, control)

    def ended():
        return [call.args for call in metrics.end_tree.call_args_list]

    await _frame(conn, subcommand='tool', tool='dialect', nodeId='db_1', input={}, token=control.control_id)
    assert ended() == [(8,)]
    slot = await _opened(ts, conn)
    await _frame(conn, subcommand='write', pipeId=slot, data=b'x')
    assert ended() == [(8,)]
    await _frame(conn, subcommand='close', pipeId=slot)
    assert ended() == [(8,), (7,)]


@pytest.mark.asyncio
async def test_a_standalone_tool_frame_with_a_control_id_is_the_controls(catalog, engines, engine_log):
    """A ``=control/`` token on a standalone ``tool`` frame is a control id: the registry hit and the caller check, no resolution."""
    ts = _server()
    control = await _start(ts, _pipeline())
    conn = _data_conn(ts, control)

    await _frame(conn, subcommand='tool', tool='dialect', nodeId='db_1', input={}, token=control.control_id)

    conn.get_control.assert_called_once()
    ts.resolve_target.assert_not_awaited()
    assert engine_log[-1]['_caller']['controlId'] == control.control_id


@pytest.mark.asyncio
async def test_an_open_by_address_resolves_like_submit_and_answers_with_the_control_id(catalog, engines, engine_log):
    """send/pipe and the HTTP door open by ADDRESS (plan section 1): the open resolves it the way submit() does,
    starting a dormant publication, and answers with the control id and address the pipe's later frames name.
    """
    ts = _server()
    control = await _start(ts, _pipeline())
    conn = _data_conn(ts, control)

    body = await _frame(conn, subcommand='open', object={'name': 'x'}, mimeType='text/plain', token=control.address)

    ts.resolve_target.assert_awaited_once()
    conn.get_control.assert_not_called()
    assert body['pipeId'] == 1
    assert body['controlId'] == control.control_id and body['address'] == control.address
    assert engine_log[-1]['_caller']['controlId'] == control.control_id


@pytest.mark.asyncio
async def test_an_open_by_control_id_is_the_controls_and_answers_with_it(catalog, engines, engine_log):
    """A ``=control/`` token on an open is a control id: the registry hit and the caller check, no resolution."""
    ts = _server()
    control = await _start(ts, _pipeline())
    conn = _data_conn(ts, control)

    body = await _frame(conn, subcommand='open', object={'name': 'x'}, mimeType='text/plain', token=control.control_id)

    conn.get_control.assert_called_once()
    ts.resolve_target.assert_not_awaited()
    assert body['controlId'] == control.control_id


@pytest.mark.asyncio
@pytest.mark.parametrize('subcommand', ['open', 'tool'])
@pytest.mark.parametrize('by', ['address', 'control id'])
async def test_the_retired_team_option_is_refused_on_every_frame_that_starts_a_binding(
    catalog, engines, engine_log, subcommand, by
):
    """``team`` on an open or a standalone tool frame is refused whichever form the token slot takes
    (plan 11.1 B44): a control id walks no rung, but the option is retired, never silently dropped.
    """
    ts = _server()
    control = await _start(ts, _pipeline())
    conn = _data_conn(ts, control)
    token = control.address if by == 'address' else control.control_id
    frame = (
        {'object': {'name': 'x'}, 'mimeType': 'text/plain'}
        if subcommand == 'open'
        else {'tool': 'dialect', 'nodeId': 'db_1', 'input': {}}
    )
    forwarded = len(engine_log)

    with pytest.raises(TaskError) as excinfo:
        await _frame(conn, subcommand=subcommand, token=token, team='team-1', **frame)

    assert excinfo.value.field == 'team' and 'rooted address' in str(excinfo.value)
    ts.resolve_target.assert_not_awaited()
    conn.get_control.assert_not_called()
    assert len(engine_log) == forwarded

    # Without the option both forms still start the binding
    await _frame(conn, subcommand=subcommand, token=token, **frame)
    assert engine_log[-1]['subcommand'] == subcommand


@pytest.mark.asyncio
async def test_a_frame_on_an_open_pipe_names_a_control_id_never_an_address(catalog, engines, engine_log):
    """Once a pipe is open its frames name the control id the open answered with: an address could resolve to a
    sibling control by then (one project_id, several configurations), so it is refused before anything is forwarded.
    """
    ts = _server()
    control = await _start(ts, _pipeline())
    conn = _data_conn(ts, control)
    slot = await _opened(ts, conn, token=control.address)
    conn.get_control = MethodType(TaskConn.get_control, conn)
    conn.get_token_slot = MethodType(TaskConn.get_token_slot, conn)
    forwarded = len(engine_log)

    with pytest.raises(PermissionError, match='control id'):
        await _frame(conn, subcommand='write', pipeId=slot, data=b'x', token=control.address)
    assert len(engine_log) == forwarded

    await _frame(conn, subcommand='write', pipeId=slot, data=b'x', token=control.control_id)
    assert engine_log[-1]['subcommand'] == 'write'


@pytest.mark.asyncio
async def test_a_foreign_or_unknown_control_id_is_permission_denied_never_not_found(catalog, engines, engine_log):
    """Every verb re-checks the caller against the control it names; the registry is no existence oracle."""
    ts = _server()
    control = await _start(ts, _pipeline(), user='user-a')
    theirs = _data_conn(ts, control)
    theirs._account_info = _caller('user-b')
    theirs.get_control = MethodType(TaskConn.get_control, theirs)
    theirs.get_token_slot = MethodType(TaskConn.get_token_slot, theirs)

    for token in (control.control_id, '=control/' + 'e' * 32):
        with pytest.raises(PermissionError, match='not your control') as refused:
            await _opened(ts, theirs, token=token)
        # Both are the same coded permission refusal, so a client stops asking and cannot tell them apart
        assert isinstance(refused.value, TaskError) and refused.value.code == TaskError.PERMISSION_DENIED
    assert engine_log == []

    # The owner, and an operator, reach it
    assert ts.control_by_id(control.control_id, _caller('user-a'), 'task.data') is control
    admin = _caller('user-c')
    admin.sysPermissions = ['sys.admin']
    assert ts.control_by_id(control.control_id, admin, 'task.data') is control
    assert is_control_id(control.control_id)


@pytest.mark.asyncio
@pytest.mark.parametrize('subcommand', ['write', 'close', 'tool'])
async def test_a_frame_on_an_open_pipe_attaches_only(catalog, engines, engine_log, subcommand):
    """A frame naming a pipe lands on the control the open found and never starts anything."""
    ts = _server()
    control = await _start(ts, _pipeline())
    conn = _data_conn(ts, control)
    pipe_id = await _opened(ts, conn)
    ts.resolve_target.reset_mock()
    conn.get_control.reset_mock()
    arguments: Dict[str, Any] = {'subcommand': subcommand, 'pipeId': pipe_id}
    if subcommand == 'tool':
        arguments['tool'] = 'ask'

    await _frame(conn, **arguments)

    ts.resolve_target.assert_not_awaited()
    conn.get_control.assert_called_once()


@pytest.mark.asyncio
async def test_the_stamp_names_the_control_and_its_request(catalog, engines, engine_log):
    """The server's _caller: the account, the control's team context, address and rung, the request id."""
    ts = _server()
    control = await _start(ts, _pipeline())
    conn = _data_conn(ts, control)

    await _opened(ts, conn)

    stamp = engine_log[0]['_caller']
    assert (stamp['userId'], stamp['orgId'], stamp['address'], stamp['rung']) == (
        'user-a',
        'org-1',
        control.address,
        'me',
    )
    assert stamp['controlId'] == control.control_id and is_control_id(stamp['controlId'])
    assert stamp['teamId'] == control.env_team
    assert stamp['correlationId'] == engine_log[0]['correlationId']
    assert len(stamp['correlationId']) == 32


@pytest.mark.asyncio
async def test_an_internal_connection_forwards_its_own_stamp(catalog, engines, engine_log):
    """A server-made connection (conn_id 'internal:...') is the one pass-through; a client never is."""
    ts = _server()
    control = await _start(ts, _pipeline())
    conn = _data_conn(ts, control)
    own = {'userId': 'internal:run-log', 'params': {}}
    conn.request_context = lambda: RequestContext.internal('run-log')

    await _frame(conn, subcommand='open', object={'name': 'x'}, mimeType='text/plain', _caller=own)

    assert engine_log[0]['_caller'] == own
    # The kind, not the bit: the OSS local identity carries 'internal' and is still stripped
    client = _data_conn(ts, control)
    client._account_info.sysPermissions = ['internal']
    client.request_context = lambda: RequestContext(account_info=client._account_info, conn_id='conn-5')
    await _frame(client, subcommand='open', object={'name': 'x'}, mimeType='text/plain', _caller=own)
    assert engine_log[1]['_caller']['userId'] == 'user-a'


# =============================================================================
# THE PIPE'S TRACE LEVEL (plan 7.4): set by its open, for the whole transaction
# =============================================================================


@pytest.mark.asyncio
async def test_each_callers_open_sets_its_own_pipes_trace_level_on_a_shared_engine(catalog, engines, engine_log):
    """Two callers of one published shape share an engine; each pipe is bound at the level ITS open asked for."""
    ts = _server()
    a = await _publish(ts, _pipeline(instructions=['Be brief.']), user='user-a')
    b = await _publish(ts, _pipeline(instructions=['Be thorough.']), user='user-b')
    assert a.task is b.task and a.task.shared
    assert a.trace_level is None and b.trace_level is None
    conn_a = _data_conn(ts, a)
    conn_b = _data_conn(ts, b)
    conn_b._account_info = _caller('user-b')

    await _opened(ts, conn_a, pipelineTraceLevel='full')
    await _opened(ts, conn_b)

    # The level is the stamp's, never a loose argument the engine could read; an open naming none
    # with a control that named none is stamped none, never left to the engine's default
    assert [entry['_caller']['traceLevel'] for entry in engine_log] == ['full', 'none']
    assert all('pipelineTraceLevel' not in entry for entry in engine_log)


@pytest.mark.asyncio
async def test_an_open_naming_no_level_takes_the_controls_and_a_later_frame_cannot_change_it(
    catalog, engines, engine_log
):
    """Without a level the open stamps the control's; a write or close naming one changes nothing."""
    ts = _server()
    control = await _start(ts, _pipeline(), pipelineTraceLevel='metadata')
    conn = _data_conn(ts, control)

    pipe_id = await _opened(ts, conn)
    await _frame(conn, subcommand='write', pipeId=pipe_id, data=b'x', pipelineTraceLevel='full')
    await _frame(conn, subcommand='close', pipeId=pipe_id, pipelineTraceLevel='full')
    await _opened(ts, conn, pipelineTraceLevel='summary')

    assert [entry['_caller']['traceLevel'] for entry in engine_log] == ['metadata', 'metadata', 'metadata', 'summary']
    assert all('pipelineTraceLevel' not in entry for entry in engine_log)


@pytest.mark.asyncio
async def test_a_control_that_asked_no_level_runs_untraced_on_an_engine_another_control_started_traced(
    catalog, engines, engine_log
):
    """One owner's two isolated runs share a private engine: the level the first asked for never reaches the second's."""
    ts = _server()
    traced = await _start(ts, _pipeline(), pipelineTraceLevel='full', args=['--isolated'])
    quiet = await _start(ts, _pipeline(project_id='docBrainCopy'), args=['--isolated'])
    assert traced.task is quiet.task and not quiet.task.shared
    assert quiet.trace_level is None

    await _opened(ts, _data_conn(ts, quiet))
    await _opened(ts, _data_conn(ts, traced))

    # The engine binds a pipe at the stamp's level, else at its own default, the starter's level
    engine_default = quiet.task._pipelineTraceLevel
    bound = [entry['_caller']['traceLevel'] or engine_default for entry in engine_log]
    assert bound == ['none', 'full']


@pytest.mark.asyncio
async def test_an_open_naming_a_level_the_engine_has_not_is_refused_before_forwarding(catalog, engines, engine_log):
    """An unknown level is an invalid argument naming the field; nothing reaches the engine."""
    ts = _server()
    control = await _start(ts, _pipeline())
    conn = _data_conn(ts, control)

    with pytest.raises(TaskError) as refused:
        await _opened(ts, conn, pipelineTraceLevel='verbose')

    assert refused.value.code == TaskError.INVALID_ARGUMENT
    assert refused.value.field == 'pipelineTraceLevel'
    assert engine_log == []


@pytest.mark.asyncio
@pytest.mark.parametrize('subcommand', ['open', 'process'])
async def test_data_sent_to_a_run_whose_source_drives_itself_is_refused_at_once(
    catalog, engines, engine_log, subcommand
):
    """A listener or a scan takes no caller's data: the frame is a bad target naming the source, never forwarded."""
    # A run whose entry source drives itself (the prompt declares no source kind, so it reads as a scan)
    ts = _server()
    control = await _start(ts, dict(_pipeline(), source='prompt_1'))
    assert control.task.self_driven
    conn = _data_conn(ts, control)

    with pytest.raises(TaskError) as refused:
        await _frame(conn, subcommand=subcommand, object={'name': 'x'}, mimeType='text/plain', data=b'x')

    # Refused before the engine sees anything, naming the source and saying it takes no data
    assert refused.value.code == TaskError.INVALID_ARGUMENT and refused.value.field == 'token'
    assert 'prompt_1' in str(refused.value) and 'takes no data' in str(refused.value)
    assert engine_log == [] and control.open_pipes == {}


@pytest.mark.asyncio
async def test_a_tool_call_on_a_run_whose_source_drives_itself_still_reaches_the_engine(catalog, engines, engine_log):
    """A tool borrow carries no data to the source: it is forwarded as on any run."""
    ts = _server()
    control = await _start(ts, dict(_pipeline(), source='prompt_1'))
    conn = _data_conn(ts, control)

    await _frame(conn, subcommand='tool', name='lookup', input={})

    assert [frame['subcommand'] for frame in engine_log] == ['tool']


# =============================================================================
# THE OPEN-PIPE RECORD (P1/P2)
# =============================================================================


@pytest.mark.asyncio
async def test_a_frame_on_a_slot_not_open_on_the_callers_control_is_refused_before_forwarding(
    catalog, engines, engine_log
):
    """Another holder's slot number, or a slot nobody opened: permission_denied, nothing sent."""
    ts = _server()
    control = await _start(ts, _pipeline())
    conn = _data_conn(ts, control)

    with pytest.raises(PermissionError):
        await _frame(conn, subcommand='write', pipeId=1, data=b'x')
    assert engine_log == []

    # Opened by THIS control: the write goes through, under the open's request id
    slot = await _opened(ts, conn)
    await _frame(conn, subcommand='write', pipeId=slot, data=b'x')
    assert engine_log[1]['_caller']['correlationId'] == engine_log[0]['correlationId']


@pytest.mark.asyncio
async def test_a_handle_whose_slot_a_later_open_took_is_refused_by_the_engine_that_ended_it(
    catalog, engines, monkeypatch
):
    """The engine reaped a pipe and gave its slot to the control's next open: the old handle hears why from the engine."""
    # Every open answers slot 1, on a new tree each time: the slot of a reaped pipe, handed out again
    sent: List[Dict[str, Any]] = []
    trees = iter(['1.1.7', '1.1.8'])
    reaped: List[str] = []

    class Reclaimed(ValueError):
        code = 'PIPE_RECLAIMED'

    async def send(self, request, *, on_send=None, **kwargs):
        """The engine's data path: one slot, a new tree per open; a frame of a reaped request is refused by its id."""
        frame_written(on_send)
        arguments = dict(request['arguments'])
        sent.append(arguments)
        if arguments.get('subcommand') == 'open':
            return {'body': {'pipeId': 1, 'traceId': next(trees)}}
        if arguments['_caller']['correlationId'] in reaped:
            raise Reclaimed('it sat idle and the server took it back')
        return {'body': {'ok': True}}

    monkeypatch.setattr(TaskEngine, '_send_data', send)
    monkeypatch.setattr(TaskEngine, 'wait_for_running', AsyncMock())
    ts = _server()
    control = await _start(ts, _pipeline())
    conn = _data_conn(ts, control)
    await _opened(ts, conn)
    reaped.append(sent[0]['correlationId'])
    await _opened(ts, conn)

    # The first handle's frames go out under its own request id, so the engine can refuse them with the reason;
    # its close retires nothing
    for subcommand in ('write', 'tool', 'close'):
        with pytest.raises(ValueError) as refused:
            await _frame(conn, subcommand=subcommand, pipeId=1, traceId='1.1.7', data=b'x', tool='execute')
        assert refused.value.code == 'PIPE_RECLAIMED'
        assert sent[-1]['_caller']['correlationId'] == reaped[0]
    assert [record.trace_id for record in control.open_pipes[1]] == ['1.1.8']
    # The reaped pipe's record went when its engine gave the slot out again: a binding that ended without its close
    assert (control.stats.totalCount, control.stats.failedCount) == (2, 1)
    forwarded = len(sent)

    # A stream frame, which no engine answers, and a tree the control never opened go nowhere
    with pytest.raises(PermissionError, match='its slot now serves another request'):
        await _frame(conn, subcommand='write_stream', pipeId=1, traceId='1.1.7', data=b'x', streamSeq=0)
    with pytest.raises(PermissionError, match='its slot now serves another request'):
        await _frame(conn, subcommand='write', pipeId=1, traceId='1.1.99', data=b'x')
    # Nor does another caller's frame naming the ended pipe
    with pytest.raises(PermissionError):
        conn._attached_binding(control, 1, '1.1.7', ('user', 'someone-else', 'org'), answered=True)
    assert len(sent) == forwarded

    # The handle the slot belongs to goes through, and so does a frame that names no tree (an older SDK)
    await _frame(conn, subcommand='write', pipeId=1, traceId='1.1.8', data=b'x')
    await _frame(conn, subcommand='write', pipeId=1, data=b'x')
    assert len(sent) == forwarded + 2

    # On protocol 2, a frame omitting traceId (or sending None) is refused when the open returned one
    conn._protocol = 2
    for subcommand in ('write', 'tool', 'cancel', 'close'):
        with pytest.raises(PermissionError, match='requires the traceId'):
            await _frame(conn, subcommand=subcommand, pipeId=1, data=b'x', tool='execute')
    assert len(sent) == forwarded + 2
    await _frame(conn, subcommand='write', pipeId=1, traceId='1.1.8', data=b'x')
    assert len(sent) == forwarded + 3


@pytest.mark.asyncio
async def test_open_with_pipe_id_is_refused_without_retiring_live_pipe(catalog, engines, engine_log):
    """An open naming a pipeId is refused before forwarding and leaves the live pipe and control counts untouched."""
    ts = _server()
    control = await _start(ts, _pipeline())
    conn = _data_conn(ts, control)
    slot = await _opened(ts, conn)
    record = control.open_pipes[slot][0]
    await _frame(conn, subcommand='write', pipeId=slot, traceId=record.trace_id, data=b'abc')
    sent_before = len(engine_log)

    with pytest.raises(ValueError, match='An open request names no pipeId'):
        await _frame(
            conn,
            subcommand='open',
            pipeId=slot,
            traceId=record.trace_id,
            object={'name': 'x'},
            mimeType='text/plain',
        )

    assert len(engine_log) == sent_before
    assert control.open_pipes[slot] == [record]
    assert (control.stats.totalCount, control.stats.failedCount) == (1, 0)
    await _frame(conn, subcommand='close', pipeId=slot, traceId=record.trace_id)
    assert (control.stats.totalCount, control.stats.completedCount, control.stats.failedCount) == (1, 1, 0)


@pytest.mark.asyncio
async def test_frames_of_an_open_pipe_stay_on_the_engine_it_opened_on(catalog, engines, engine_log):
    """The record pins the engine: later frames go where the pipe opened, whatever the control holds now."""
    ts = _server()
    control = await _start(ts, _pipeline())
    conn = _data_conn(ts, control)
    slot = await _opened(ts, conn)
    opened_on = engine_log[0]['engine']
    assert [record.engine for record in control.open_pipes[slot]] == [opened_on]
    assert [record.trace_id for record in control.open_pipes[slot]] == ['1.1.7']

    # The control moves to another engine (an engine started again for a dormant control)
    control.task = MagicMock(name='new-engine')

    await _frame(conn, subcommand='write', pipeId=slot, data=b'x')
    await _frame(conn, subcommand='close', pipeId=slot)

    assert [f['engine'] for f in engine_log] == [opened_on, opened_on, opened_on]
    # The close retired the record
    assert slot not in control.open_pipes


@pytest.mark.asyncio
async def test_a_close_retires_the_record_even_when_the_engine_fails(catalog, engines, engine_log, monkeypatch):
    """A failed close must not leave a slot the next open could collide with."""
    ts = _server()
    control = await _start(ts, _pipeline())
    conn = _data_conn(ts, control)
    slot = await _opened(ts, conn)
    monkeypatch.setattr(TaskEngine, '_send_data', AsyncMock(side_effect=RuntimeError('engine gone')))

    with pytest.raises(RuntimeError):
        await _frame(conn, subcommand='close', pipeId=slot)
    assert control.open_pipes == {}


@pytest.mark.asyncio
@pytest.mark.parametrize('ttl', [0, 3600])
async def test_a_close_through_the_handler_stops_a_control_its_creator_released_meanwhile(
    catalog, engines, engine_log, ttl
):
    """The creator released while a pipe was open; the pipe's close stops the control, ttl=0 (no idle expiry) included."""
    ts = _server()
    control = await _start(ts, _pipeline(project_id='release-on-close'), ttl=ttl)
    conn = _data_conn(ts, control)
    slot = await _opened(ts, conn)

    # The open pipe keeps the control running past its creator's release
    assert await ts.release_task_attachment(control, None, created=True) is False
    assert ts._task_control.get(control.key) is control and control.release_on_empty

    await _frame(conn, subcommand='close', pipeId=slot)

    assert control.key not in ts._task_control


@pytest.mark.asyncio
async def test_a_close_whose_object_failed_counts_a_failed_binding(catalog, engines, engine_log, monkeypatch):
    """The engine answers a close normally for an object the pipeline failed; the error on the body is the verdict."""
    ts = _server()
    control = await _start(ts, _pipeline())
    conn = _data_conn(ts, control)
    slot = await _opened(ts, conn)
    send_data = AsyncMock(return_value={'body': {'error': 'node raised'}})
    monkeypatch.setattr(TaskEngine, '_send_data', send_data)

    body = await _frame(conn, subcommand='close', pipeId=slot)

    send_data.assert_awaited_once()
    forwarded_args = send_data.await_args.args[0]['arguments']
    assert forwarded_args['subcommand'] == 'close' and forwarded_args['pipeId'] == slot
    assert body['error'] == 'node raised'
    assert body['controlId'] == control.control_id and body['resolved'] == '@me'
    assert control.open_pipes == {}
    assert (control.stats.completedCount, control.stats.failedCount) == (0, 1)


# =============================================================================
# PARAMS (S3)
# =============================================================================


@pytest.mark.asyncio
async def test_params_are_admitted_by_name_and_by_descriptor_and_ride_the_stamp(catalog, engines, engine_log):
    """A good value lands per node by schema path; a bad value is param_rejected by name; nothing is forwarded."""
    ts = _server()
    control = await _start(ts, _pipeline(parameters=EXPOSED))
    conn = _data_conn(ts, control)

    await _opened(ts, conn, params={'tone': 'dry'})
    assert engine_log[0]['_caller']['params'] == {'prompt_1': {'instructions': 'dry'}}
    assert 'params' not in engine_log[0]

    with pytest.raises(TaskError) as err:
        await _opened(ts, conn, params={'tone': 7})
    assert err.value.code == TaskError.PARAM_REJECTED
    assert err.value.errors[0]['name'] == 'tone'
    assert len(engine_log) == 1


#: The second prompt a restart moves the public name onto
PROMPT_2 = {
    'id': 'prompt_2',
    'provider': 'rocketride.prompt',
    'config': {},
    'input': [{'lane': 'questions', 'from': 'webhook_1'}],
}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'moved_to, stamped',
    [
        # Still exposed, on another node: the open's stamp targets the new node, as its config does
        ({'tone': 'prompt_2.instructions'}, {'prompt_2': {'instructions': 'dry'}}),
        # No longer exposed: refused, never sent under the old target
        ({}, None),
    ],
)
async def test_an_opens_params_are_resolved_against_the_control_it_goes_out_through(
    catalog, engines, engine_log, moved_to, stamped
):
    """A restart while the open awaits its credit check changes the parameters map: the stamp reads the new one."""
    ts = _server()
    control = await _start(ts, _pipeline(parameters=EXPOSED, extra=PROMPT_2))
    conn = _data_conn(ts, control)

    async def restarted_meanwhile(control_):
        """The credit check's await: a restart in place lands, and the control's map is the new one."""
        control_.pipeline = {**control_.pipeline, 'parameters': dict(moved_to)}
        control_.setup_declared_parameters()

    conn._require_credit = restarted_meanwhile

    if stamped is None:
        with pytest.raises(TaskError) as err:
            await _opened(ts, conn, params={'tone': 'dry'})
        assert err.value.code == TaskError.PARAM_REJECTED
        assert engine_log == [], 'nothing reached the engine'
        return

    await _opened(ts, conn, params={'tone': 'dry'})
    assert engine_log[0]['_caller']['params'] == stamped


@pytest.mark.asyncio
async def test_the_node_schema_is_resolved_once_per_control(catalog, engines, engine_log, monkeypatch):
    """The resolved view is cached on the control for the pipeline's life and dropped with it.

    The first open's params resolve the view of each component a parameter reaches once and cache it on the
    control; the params of every later open read that view, so no later open resolves a schema again.
    """
    from ai.common import node_config

    calls = []
    real = node_config.resolve_node_config
    monkeypatch.setattr(node_config, 'resolve_node_config', lambda p, c: (calls.append(p), real(p, c))[1])
    ts = _server()
    control = await _start(ts, _pipeline(parameters=EXPOSED))
    conn = _data_conn(ts, control)

    await _opened(ts, conn, params={'tone': 'first'})
    # The one component the exposed parameter reaches (EXPOSED: prompt_1.instructions)
    assert set(control.param_views) == {'prompt_1'}
    before = len(calls)

    for value in ('a', 'b', 'c'):
        await _opened(ts, conn, params={'tone': value})
    assert calls[before:] == []

    control.setup_declared_parameters()
    assert control.param_views == {}


# =============================================================================
# CREDIT (S9)
# =============================================================================


@pytest.mark.asyncio
async def test_out_of_credit_is_refused_before_any_bytes_reach_the_engine(
    catalog, engines, engine_log, monkeypatch, clock
):
    """A request of an org the server holds as out of credit is refused out_of_credits; nothing of it is forwarded."""
    import ai.account

    check = AsyncMock(return_value=None)
    monkeypatch.setattr(ai.account.account, 'check_spend', check, raising=False)
    ts = _server()
    control = await _start(ts, _pipeline())
    conn = _data_conn(ts, control)
    # The account ran dry after the start (which asked once, plan 0 S9), and the sweep looked at the org again
    check.return_value = 'no credit left'
    clock.advance(CONST_SPEND_ALLOW_MAX_SECONDS)
    await asyncio.gather(*ts.sweep_credit())
    await asyncio.gather(*ts._release_tasks)
    with pytest.raises(OutOfCreditsError):
        await _opened(ts, conn)
    # The engine was sent the one frame that makes its task forget its allows; nothing of the request reached it
    assert engine_log == [{'engine': control.task}]


@pytest.mark.asyncio
async def test_the_account_is_asked_once_per_org_and_again_only_when_the_org_is_due(
    catalog, engines, engine_log, monkeypatch, clock
):
    """The org's credit is the server's one record of it: requests read it, and only the org coming due asks the account."""
    import ai.account

    asked = AsyncMock(return_value=None)
    monkeypatch.setattr(ai.account.account, 'check_spend', asked, raising=False)
    ts = _server()
    control = await _start(ts, _pipeline())
    conn = _data_conn(ts, control)

    # The start asked once for the dev run's org (plan 0 S9): that answer stands for every request
    asked.reset_mock()
    for _ in range(3):
        await _opened(ts, conn)
    assert asked.await_count == 0

    # The org came due and the account now refuses: read once, and every request is refused from that
    clock.advance(CONST_SPEND_ALLOW_MAX_SECONDS)
    asked.return_value = 'broke'
    for _ in range(2):
        with pytest.raises(OutOfCreditsError):
            await _opened(ts, conn)
    assert asked.await_count == 1

    # A refused org is read again after the shortest wait, so a topped up org is admitted
    clock.advance(CONST_SPEND_ALLOW_SECONDS)
    asked.return_value = None
    await _opened(ts, conn)
    assert asked.await_count == 2


# =============================================================================
# OVERHEAD
# =============================================================================


#: A fixed piece of pure-Python work, timed beside the stamp in the same process. A frame's stamp is judged by how
#: many of these it costs, so a slower machine moves both and only a change in the stamp's own work moves the ratio
_REFERENCE = {f'key{i}': {'value': [i, str(i), {'nested': i}]} for i in range(12)}

#: How many reference units one frame's stamp (strip, stamp, record) may cost: it reads about 0.4 on a developer
#: machine, so 2.0 leaves five times that for a loaded runner; a frame doing two units more fails it
STAMP_BUDGET = 2.0


def _per_call(call, rounds: int = 500, repeats: int = 3) -> float:
    """The fastest of ``repeats`` timings of ``rounds`` calls, per call: the least disturbed reading."""
    best = None
    for _ in range(repeats):
        started = time.perf_counter()
        for _ in range(rounds):
            call()
        elapsed = (time.perf_counter() - started) / rounds
        best = elapsed if best is None else min(best, elapsed)
    return best


def _stamp_units(prepare) -> float:
    """What one frame's stamp costs through ``prepare``, in reference units timed in this process just before it."""
    control = MagicMock(address='acme.docBrain.webhook_1', rung='me', orgId='org-1', env={}, trace_level=None)
    control.control_id = '=control/' + 'a' * 32
    control.env_team = 'team-1'
    conn = MagicMock(_account_info=_caller(), request_context=None)
    arguments = {'subcommand': 'write', 'pipeId': 1, 'data': b'x' * 65536, '_caller': {'userId': 'x'}}
    reference = _per_call(lambda: copy.deepcopy(_REFERENCE))
    stamp = _per_call(lambda: prepare(conn, control, arguments, correlation_id='req', admitted_params=None))
    return stamp / reference


@pytest.mark.full
def test_the_stamp_and_record_cost_stays_within_its_budget():
    """The per-frame additions (strip, stamp, record) cost at most STAMP_BUDGET units of reference work."""
    assert _server() is not None
    units = _stamp_units(caller_stamp.prepare)
    assert units < STAMP_BUDGET, f'a frame costs {units:.1f} reference units (budget {STAMP_BUDGET})'


@pytest.mark.full
def test_the_stamp_budget_fails_when_a_frame_does_that_much_more_work():
    """The check is not vacuous: a stamp doing one budget's worth of reference work more per frame fails it."""

    def heavier(*args, **kwargs):
        for _ in range(math.ceil(STAMP_BUDGET)):
            copy.deepcopy(_REFERENCE)
        return caller_stamp.prepare(*args, **kwargs)

    assert _stamp_units(heavier) >= STAMP_BUDGET


# =============================================================================
# cancel: an attach-only frame on the request's own binding
# =============================================================================


@pytest.mark.asyncio
async def test_a_cancel_attaches_to_the_open_pipe_and_leaves_its_record_in_place(catalog, engines, engine_log):
    """Cancel rides the open-pipe record like a write: same engine, same request id, nothing retired."""
    ts = _server()
    control = await _start(ts, _pipeline())
    conn = _data_conn(ts, control)

    # Nobody opened slot 1 on this control: refused before anything is sent
    with pytest.raises(PermissionError):
        await _frame(conn, subcommand='cancel', pipeId=1)
    assert engine_log == []

    slot = await _opened(ts, conn)
    opened_on = engine_log[0]['engine']
    await _frame(conn, subcommand='cancel', pipeId=slot)

    # Forwarded to the engine the pipe opened on, under the open's request id
    assert engine_log[1]['engine'] is opened_on
    assert engine_log[1]['_caller']['correlationId'] == engine_log[0]['correlationId']
    # The binding is still open: the close that follows is what retires it
    assert slot in control.open_pipes
    await _frame(conn, subcommand='close', pipeId=slot)
    assert slot not in control.open_pipes


# =============================================================================
# cancel by request: a one-frame request (process) named by the seq it was sent under
# =============================================================================


@pytest.fixture
def held_process(monkeypatch) -> SimpleNamespace:
    """
    The engine's data path with a ``process`` request held until a cancel reaches the engine (or the test lets it go).

    Returns:
        ``sent`` (every frame the engine got, with its engine), ``arrived`` (set once a process frame is at the
        engine), ``release`` (lets the held process answer) and ``fail`` (set to make the process answer with an
        error instead).
    """
    state = SimpleNamespace(sent=[], arrived=asyncio.Event(), release=asyncio.Event(), fail=None)

    async def send(self, request, *, on_send=None):
        """Hold a process frame until released; a cancel releases it, as the engine's cancel ends the request."""
        arguments = request['arguments']
        frame_written(on_send)
        state.sent.append({'engine': self, **arguments})
        if arguments.get('subcommand') == 'process':
            state.arrived.set()
            await state.release.wait()
            if state.fail is not None:
                raise state.fail
            return {'body': {'answers': ['done']}}
        if arguments.get('subcommand') == 'cancel':
            state.release.set()
            return {'body': {'cancelled': True}}
        return {'body': {'ok': True}}

    monkeypatch.setattr(TaskEngine, '_send_data', send)
    monkeypatch.setattr(TaskEngine, 'wait_for_running', AsyncMock())
    return state


async def _process_as(conn, seq: int):
    """A one-frame request sent under ``seq``, as a client sends it; the response."""
    return await DataCommands.on_rrext_process(
        conn,
        {
            'command': 'rrext_process',
            'seq': seq,
            'arguments': {'subcommand': 'process', 'object': {'name': 'x'}, 'mimeType': 'text/plain', 'data': b'x'},
        },
    )


async def _cancel_seq(conn, seq: Any, **extra):
    """A cancel naming the one-frame request sent under ``seq``; the response body."""
    return await _frame(conn, subcommand='cancel', requestSeq=seq, **extra)


@pytest.mark.asyncio
async def test_a_cancel_naming_a_running_process_by_its_seq_reaches_its_engine_under_its_id(
    catalog, engines, held_process
):
    """The cancel goes where the request runs, stamped with the request's own id, and starts nothing of its own."""
    ts = _server()
    control = await _start(ts, _pipeline())
    conn = _data_conn(ts, control)
    running = asyncio.ensure_future(_process_as(conn, 5))
    await asyncio.wait_for(held_process.arrived.wait(), 10)
    assert set(conn._one_frame_requests) == {5}
    resolved, started = ts.resolve_target.await_count, len(engines)

    body = await _cancel_seq(conn, 5, token=control.control_id)
    await asyncio.wait_for(running, 10)

    processed, cancelled = held_process.sent
    assert cancelled['subcommand'] == 'cancel' and body == {'cancelled': True}
    # The request's engine, under the request's own id, which the process frame carried in the clear
    assert cancelled['engine'] is processed['engine']
    assert cancelled['_caller']['correlationId'] == processed['correlationId'] == processed['_caller']['correlationId']
    # A frame of an admitted request: no number for the engine, no config, no tree, no binding of its own
    assert 'requestSeq' not in cancelled and 'pipeId' not in cancelled
    assert 'config' not in cancelled['_caller'] and 'traceId' not in cancelled['_caller']
    assert ts.resolve_target.await_count == resolved and len(engines) == started
    conn.get_control.assert_not_called()
    # The request answered: it is out of reach, and the control has no pipe left open
    assert conn._one_frame_requests == {} and control.open_pipes == {}


@pytest.mark.asyncio
async def test_another_connections_seq_is_refused_and_nothing_is_sent(catalog, engines, held_process):
    """A number is the connection's own: the same caller on another connection reaches nothing with it."""
    ts = _server()
    control = await _start(ts, _pipeline())
    mine = _conn_as(ts, control, _caller('user-a'), 1)
    other = _conn_as(ts, control, _caller('user-a'), 2)
    running = asyncio.ensure_future(_process_as(mine, 5))
    await asyncio.wait_for(held_process.arrived.wait(), 10)
    try:
        with pytest.raises(PermissionError, match='not running on your control'):
            await _cancel_seq(other, 5)
        assert [frame['subcommand'] for frame in held_process.sent] == ['process']
    finally:
        held_process.release.set()
    assert (await running)['body'] == {
        'answers': ['done'],
        'controlId': control.control_id,
        'address': control.address,
        'resolved': '@me',
    }


@pytest.mark.asyncio
async def test_another_callers_cancel_of_a_seq_on_the_same_connection_is_refused(catalog, engines, held_process):
    """A request sent before the session changed answers only the caller who sent it: the next one is refused."""
    ts = _server()
    control = await _start(ts, _pipeline())
    conn = _conn_as(ts, control, _caller('user-a'), 1)
    sender = conn._account_info
    running = asyncio.ensure_future(_process_as(conn, 5))
    await asyncio.wait_for(held_process.arrived.wait(), 10)
    try:
        conn._account_info = _caller('user-b')
        with pytest.raises(PermissionError, match='not running on your control'):
            await _cancel_seq(conn, 5)
        assert [frame['subcommand'] for frame in held_process.sent] == ['process']
        assert 5 in conn._one_frame_requests
    finally:
        conn._account_info = sender
        held_process.release.set()
    await running


@pytest.mark.asyncio
@pytest.mark.parametrize('seq', [6, None, '5', True])
async def test_a_seq_no_process_runs_under_is_refused(catalog, engines, held_process, seq):
    """A number nothing of this connection runs under (or none, or not a number) is refused before anything is sent."""
    ts = _server()
    control = await _start(ts, _pipeline())
    conn = _data_conn(ts, control)
    running = asyncio.ensure_future(_process_as(conn, 5))
    await asyncio.wait_for(held_process.arrived.wait(), 10)
    try:
        with pytest.raises(PermissionError, match='not running on your control'):
            if seq is None:
                await _frame(conn, subcommand='cancel')
            else:
                await _cancel_seq(conn, seq)
        assert [frame['subcommand'] for frame in held_process.sent] == ['process']
    finally:
        held_process.release.set()
    await running


@pytest.mark.asyncio
async def test_a_seq_is_refused_on_a_connection_that_never_sent_a_process(catalog, engines, held_process):
    """No one-frame request has run on the connection at all: the cancel is refused, nothing is sent."""
    ts = _server()
    control = await _start(ts, _pipeline())
    conn = _data_conn(ts, control)

    with pytest.raises(PermissionError, match='not running on your control'):
        await _cancel_seq(conn, 1)
    assert held_process.sent == []


@pytest.mark.asyncio
@pytest.mark.parametrize('fails', [False, True])
async def test_the_entry_goes_when_the_request_ends_on_success_and_on_failure(catalog, engines, held_process, fails):
    """The number is reachable only while its request is at the engine: a later cancel of it is refused."""
    ts = _server()
    control = await _start(ts, _pipeline())
    conn = _data_conn(ts, control)
    held_process.release.set()
    if fails:
        held_process.fail = RuntimeError('the pipeline failed it')
        with pytest.raises(RuntimeError, match='the pipeline failed it'):
            await _process_as(conn, 5)
    else:
        await _process_as(conn, 5)

    assert conn._one_frame_requests == {}
    with pytest.raises(PermissionError, match='not running on your control'):
        await _cancel_seq(conn, 5)
    assert [frame['subcommand'] for frame in held_process.sent] == ['process']


@pytest.mark.asyncio
async def test_a_reused_seq_keeps_the_first_request_reachable(catalog, engines, monkeypatch):
    """A client that sends two requests under one number: one entry holds it, the second never displaces it."""
    sent: List[Dict[str, Any]] = []
    release = asyncio.Event()
    arrivals = []

    async def send(self, request, *, on_send=None):
        """Hold every process frame until released; record what arrives."""
        arguments = request['arguments']
        frame_written(on_send)
        sent.append(arguments)
        if arguments.get('subcommand') == 'process':
            arrivals.append(arguments['correlationId'])
            await release.wait()
            return {'body': {'answers': ['done']}}
        return {'body': {'cancelled': True}}

    monkeypatch.setattr(TaskEngine, '_send_data', send)
    monkeypatch.setattr(TaskEngine, 'wait_for_running', AsyncMock())
    ts = _server()
    control = await _start(ts, _pipeline())
    conn = _data_conn(ts, control)
    first = asyncio.ensure_future(_process_as(conn, 5))
    second = asyncio.ensure_future(_process_as(conn, 5))

    async def both_at_the_engine():
        """Until both requests are held at the engine."""
        while len(arrivals) < 2:
            await asyncio.sleep(0)

    await asyncio.wait_for(both_at_the_engine(), 10)
    try:
        # One entry under the number: the request that took it first, never replaced by the second
        (kept,) = conn._one_frame_requests.values()
        await _cancel_seq(conn, 5)
        assert sent[-1]['_caller']['correlationId'] == kept.correlation_id
        assert kept.correlation_id in arrivals
    finally:
        release.set()
    await first
    await second
    assert conn._one_frame_requests == {}


def _hold_stage(stage: str, monkeypatch, ts, conn, control) -> SimpleNamespace:
    """
    Hold a one-frame request at one of its waits before it is forwarded, counting the engine starts and credit asks.

    Args:
        stage: ``address`` (the resolver), ``engine`` (the engine's start), ``credit`` (the credit question) or
            ``running`` (the engine confirming it runs, inside the forward).
        monkeypatch: pytest's monkeypatch.
        ts: The test's server.
        conn: The data connection.
        control: The control every address resolves to.

    Returns:
        ``arrived`` (set once the request is at the held wait), ``release`` (lets it go on) and ``asked``
        (``{'engine': n, 'credit': n}``: how often the engine was asked for and the credit asked).
    """
    held = SimpleNamespace(arrived=asyncio.Event(), release=asyncio.Event(), asked={'engine': 0, 'credit': 0})

    # The counters, under whatever hold is put over them
    ensure_engine = ts.ensure_engine

    async def counted_engine(*args, **kwargs):
        """The server's engine for the control, counted."""
        held.asked['engine'] += 1
        return await ensure_engine(*args, **kwargs)

    async def counted_credit(checked):
        """The connection's credit question, counted."""
        held.asked['credit'] += 1
        await DataCommands._require_credit(conn, checked)

    ts.ensure_engine = counted_engine
    conn._require_credit = counted_credit

    async def wait_here():
        """The held wait: the request is in it until the test lets it go."""
        held.arrived.set()
        await held.release.wait()

    if stage == 'address':

        async def resolve(*args, **kwargs):
            """The resolver, held."""
            await wait_here()
            return Resolution(None, control, None, False)

        ts.resolve_target = resolve
    elif stage == 'engine':

        async def ensure(*args, **kwargs):
            """The engine's start, held."""
            await wait_here()
            return await counted_engine(*args, **kwargs)

        ts.ensure_engine = ensure
    elif stage == 'credit':

        async def credit(checked):
            """The credit question, held."""
            await wait_here()
            await counted_credit(checked)

        conn._require_credit = credit
    else:

        async def running(self):
            """The engine confirming it runs, held."""
            await wait_here()

        monkeypatch.setattr(TaskEngine, 'wait_for_running', running)
    return held


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'stage, engine_asks, credit_asks',
    [('address', 0, 0), ('engine', 1, 0), ('credit', 1, 1), ('running', 1, 1)],
)
async def test_a_cancel_before_the_request_is_forwarded_ends_it_cancelled_with_nothing_sent(
    catalog, engines, held_process, monkeypatch, stage, engine_asks, credit_asks
):
    """
    A cancel while the request still resolves, starts its engine, asks its credit or waits for the engine is acknowledged.

    The request stops at the end of that wait: it takes no later step (no engine asked for after the address, no
    credit asked after the engine), nothing reaches the engine, it answers TASK_CANCELLED as an engine-side cancel
    does, and nothing it took is left held: no binding on the engine, no request counted in flight on the control,
    no entry in the connection's table.
    """
    ts = _server()
    control = await _start(ts, _pipeline())
    conn = _data_conn(ts, control)
    held = _hold_stage(stage, monkeypatch, ts, conn, control)
    running = asyncio.ensure_future(_process_as(conn, 5))
    await asyncio.wait_for(held.arrived.wait(), 10)

    # Acknowledged at once, from the server: nothing has gone to the engine to ask
    assert await _cancel_seq(conn, 5) == {'cancelled': True}
    assert held_process.sent == []

    held.release.set()
    with pytest.raises(TaskError) as refused:
        await asyncio.wait_for(running, 10)

    assert refused.value.code == TaskError.CANCELLED
    assert held_process.sent == []
    assert held.asked == {'engine': engine_asks, 'credit': credit_asks}
    assert conn._one_frame_requests == {}
    assert control.inflight == 0 and control.open_pipes == {}
    assert control.task._bindings == {}

    # The number is free again: a cancel of it now is refused
    with pytest.raises(PermissionError, match='not running on your control'):
        await _cancel_seq(conn, 5)


@pytest.mark.asyncio
async def test_a_request_not_yet_forwarded_is_cancelled_only_by_its_own_caller(
    catalog, engines, held_process, monkeypatch
):
    """Before the frame goes, as after: another caller on the connection is refused, and the request runs on."""
    ts = _server()
    control = await _start(ts, _pipeline())
    conn = _conn_as(ts, control, _caller('user-a'), 1)
    sender = conn._account_info
    held = _hold_stage('address', monkeypatch, ts, conn, control)
    running = asyncio.ensure_future(_process_as(conn, 5))
    await asyncio.wait_for(held.arrived.wait(), 10)
    try:
        conn._account_info = _caller('user-b')
        with pytest.raises(PermissionError, match='not running on your control'):
            await _cancel_seq(conn, 5)
        assert not conn._one_frame_requests[5].cancelled
    finally:
        conn._account_info = sender
        held.release.set()

    # Not cancelled: it reaches the engine, which answers it (released at once there)
    held_process.release.set()
    assert (await asyncio.wait_for(running, 10))['body']['answers'] == ['done']
    assert [frame['subcommand'] for frame in held_process.sent] == ['process']


@pytest.mark.asyncio
async def test_a_cancel_by_request_goes_out_on_a_draining_engine_while_its_request_runs(catalog, engines, held_process):
    """
    The frame a cancel by request is forwarded as passes an engine's drain while its request is admitted there.

    A draining engine (STOPPING, before its teardown) takes only frames of the bindings it still runs. The cancel of
    a one-frame request names no pipe: it is let through by the request's id in its stamp, and refused once that
    request's binding has ended or the drain was aborted, as a pipe's frames are.
    """
    ts = _server()
    control = await _start(ts, _pipeline())
    conn = _data_conn(ts, control)
    running = asyncio.ensure_future(_process_as(conn, 5))
    await asyncio.wait_for(held_process.arrived.wait(), 10)
    # The bindings the request's engine had admitted while the request ran
    admitted = dict(held_process.sent[0]['engine']._bindings)
    await _cancel_seq(conn, 5)
    await asyncio.wait_for(running, 10)

    # The cancel frame exactly as the server forwarded it
    processed, cancelled = held_process.sent
    forwarded = {'command': 'rrext_process', 'arguments': {k: v for k, v in cancelled.items() if k != 'engine'}}
    assert 'pipeId' not in forwarded['arguments'] and processed['correlationId'] in admitted

    # The real data path of a draining engine whose channel is open; the client's request is the frame's write
    order: List[str] = []

    async def written(**_):
        order.append('written')
        return {'success': True, 'body': {'cancelled': True}}

    client = SimpleNamespace(dap_request=AsyncMock(side_effect=written), did_fail=lambda _r: False)
    draining = SimpleNamespace(
        state=EngineState.STOPPING,
        _is_terminating=False,
        _drain_aborted=False,
        _channel_signalled=False,
        _data_lock=asyncio.Lock(),
        _data_token='tok',
        _data_client=client,
        _bindings=admitted,
        trace_ref=lambda _n: '1.1.0',
    )
    # The engine's real data path: held_process replaced TaskEngine._send_data with the held engine
    sent = await ENGINE_SEND_DATA(draining, forwarded, on_send=lambda: order.append('on_send'))
    assert sent['body'] == {'cancelled': True}
    assert client.dap_request.await_args.kwargs['arguments'] == forwarded['arguments']
    # The caller's last word came once, right before the write
    assert order == ['on_send', 'written']

    # Its request's binding ended, or the drain was aborted: refused, as a new request is, and on_send never called
    for ended in ({'_bindings': {}}, {'_drain_aborted': True}):
        refused = SimpleNamespace(**{**vars(draining), **ended})
        with pytest.raises(RuntimeError, match='terminating'):
            await ENGINE_SEND_DATA(refused, forwarded, on_send=lambda: order.append('on_send'))
    assert client.dap_request.await_count == 1 and order == ['on_send', 'written']


class DialingLock(asyncio.Lock):
    """
    An engine's ``_data_lock`` while a dial holds it: a send that reaches it is noted (``reached``), then waits.

    Made held (``held``), as ``_open_data_channel`` holds it while it dials; ``release()`` ends the dial.
    """

    def __init__(self) -> None:
        """A lock nobody waits on yet."""
        super().__init__()
        self.reached = asyncio.Event()

    @classmethod
    async def held(cls) -> 'DialingLock':
        """A lock the dial holds, with no send noted yet."""
        lock = cls()
        await super(DialingLock, lock).acquire()
        return lock

    async def acquire(self) -> bool:
        """Note the send that reached the lock, then wait for it as any acquirer does."""
        self.reached.set()
        return await super().acquire()


def _channel_client() -> SimpleNamespace:
    """
    An engine's data client over which the real ``TaskEngine._send_data`` writes; ``written`` is every frame it wrote.

    A process frame is held at the engine until a cancel of it is written (it then answers TASK_CANCELLED, as the
    engine does) or ``answer`` is set; ``wrote`` is set at each write, and ``sent_at_write`` is whether the
    request in ``entry`` was marked sent when its frame was written.
    """
    client = SimpleNamespace(
        written=[], wrote=asyncio.Event(), answer=asyncio.Event(), cancelled=False, entry=None, sent_at_write=None
    )

    async def dap_request(command, arguments, token=None):
        """The frame's write to the socket, then the engine's answer."""
        client.written.append(dict(arguments))
        client.wrote.set()
        if arguments['subcommand'] == 'cancel':
            client.cancelled = True
            client.answer.set()
            return {'success': True, 'body': {'cancelled': True}}
        client.sent_at_write = client.entry.sent if client.entry is not None else None
        await client.answer.wait()
        if client.cancelled:
            return {'success': False, 'code': TaskError.CANCELLED, 'message': 'Pipe 1: the request was cancelled'}
        return {'success': True, 'body': {'answers': ['done']}}

    client.dap_request = dap_request
    client.did_fail = lambda response: response.get('success') is False
    return client


@pytest.mark.asyncio
async def test_a_cancel_while_the_frame_waits_for_its_channel_stops_it_with_nothing_written(
    catalog, engines, monkeypatch
):
    """
    The request is past its last server wait and in the engine's data path, which waits for the channel: not sent yet.

    The cancel marks it and is acknowledged with nothing forwarded; when the channel frees, the request stops at the
    write itself (InFlightRequest.sending) and answers TASK_CANCELLED. No frame of it, or of the cancel, is written,
    and nothing it took is left held.
    """
    monkeypatch.setattr(TaskEngine, 'wait_for_running', AsyncMock())
    ts = _server()
    control = await _start(ts, _pipeline())
    conn = _data_conn(ts, control)
    engine = control.task
    client = _channel_client()
    engine._data_client, engine._data_lock = client, await DialingLock.held()
    try:
        running = asyncio.ensure_future(_process_as(conn, 5))
        await asyncio.wait_for(engine._data_lock.reached.wait(), 10)
        entry = conn._one_frame_requests[5]
        assert entry.engine is engine and not entry.sent

        assert await _cancel_seq(conn, 5) == {'cancelled': True}
        assert client.written == []

        engine._data_lock.release()
        with pytest.raises(TaskError) as refused:
            await asyncio.wait_for(running, 10)
    finally:
        engine._data_client = None

    assert refused.value.code == TaskError.CANCELLED
    assert client.written == []
    assert conn._one_frame_requests == {}
    assert control.inflight == 0 and control.open_pipes == {} and engine._bindings == {}
    assert (control.stats.totalCount, control.stats.failedCount) == (1, 1)


@pytest.mark.asyncio
async def test_a_cancel_once_the_frame_is_written_follows_it_on_the_channel_and_lands(catalog, engines, monkeypatch):
    """
    The request is marked sent exactly at its write, after the channel's wait; a cancel then is written after it.

    So the engine always has the request when its cancel arrives: the cancel is forwarded under the request's id,
    lands, and the request answers TASK_CANCELLED; nothing is left held.
    """
    monkeypatch.setattr(TaskEngine, 'wait_for_running', AsyncMock())
    ts = _server()
    control = await _start(ts, _pipeline())
    conn = _data_conn(ts, control)
    engine = control.task
    client = _channel_client()
    engine._data_client, engine._data_lock = client, await DialingLock.held()
    try:
        running = asyncio.ensure_future(_process_as(conn, 5))
        await asyncio.wait_for(engine._data_lock.reached.wait(), 10)
        client.entry = conn._one_frame_requests[5]
        # Not sent while the channel is held, sent when written
        assert not client.entry.sent
        engine._data_lock.release()
        await asyncio.wait_for(client.wrote.wait(), 10)
        assert client.sent_at_write is True

        assert await _cancel_seq(conn, 5) == {'cancelled': True}
        with pytest.raises(TaskError) as cancelled:
            await asyncio.wait_for(running, 10)
    finally:
        engine._data_client = None

    assert cancelled.value.code == TaskError.CANCELLED
    process, cancel = client.written
    assert (process['subcommand'], cancel['subcommand']) == ('process', 'cancel')
    assert cancel['_caller']['correlationId'] == process['correlationId'] and 'pipeId' not in cancel
    assert conn._one_frame_requests == {}
    assert control.inflight == 0 and control.open_pipes == {} and engine._bindings == {}


@pytest.mark.asyncio
async def test_a_request_written_and_answered_leaves_nothing_and_its_cancel_is_refused(catalog, engines, monkeypatch):
    """Marked sent at its write, answered: out of the table, nothing held, and a cancel of its number is refused."""
    monkeypatch.setattr(TaskEngine, 'wait_for_running', AsyncMock())
    ts = _server()
    control = await _start(ts, _pipeline())
    conn = _data_conn(ts, control)
    engine = control.task
    client = _channel_client()
    client.answer.set()
    engine._data_client = client
    try:
        body = (await _process_as(conn, 5))['body']
    finally:
        engine._data_client = None

    assert body['answers'] == ['done']
    assert [frame['subcommand'] for frame in client.written] == ['process']
    assert conn._one_frame_requests == {}
    assert control.inflight == 0 and control.open_pipes == {} and engine._bindings == {}
    with pytest.raises(PermissionError, match='not running on your control'):
        await _cancel_seq(conn, 5)
    assert len(client.written) == 1


@pytest.mark.asyncio
async def test_a_cancel_with_a_pipe_id_ignores_a_request_seq(catalog, engines, engine_log):
    """A cancel naming a pipe is the pipe's cancel, as before, whatever else it names."""
    ts = _server()
    control = await _start(ts, _pipeline())
    conn = _data_conn(ts, control)
    slot = await _opened(ts, conn)

    await _frame(conn, subcommand='cancel', pipeId=slot, requestSeq=99)

    opened, cancelled = engine_log
    assert cancelled['pipeId'] == slot
    assert cancelled['_caller']['correlationId'] == opened['correlationId']
    assert slot in control.open_pipes


# =============================================================================
# R314: A SESSION REPLACED WHILE A FRAME AWAITS
# =============================================================================


def _replace_session(conn) -> None:
    """What a second `auth` on the connection does: TaskConn._end_session bumps the epoch, on_auth installs the next identity."""
    conn._session_epoch += 1
    conn._account_info = _caller('user-b', dev_team='team-9', teams=('team-9',), org='org-2', developer_id='other')


async def _dormant_watched(ts, clock, monkeypatch):
    """A dormant team publication, a data connection on it, and spies on the gate, the team re-check and the start."""
    from ai.modules.task import store_gate

    deployment = DeploymentRef(org_id='org-1', team_id='=team/team-1', project_id='docBrain')
    control = await _start(
        ts, _pipeline(), user='', run_kind='deploy', owner_kind='team', deployment=deployment, ttl=3600
    )
    await sharing._idle_out(ts, clock)
    assert control.dormant
    conn = _data_conn(ts, control)
    conn._session_epoch = 0
    spies = SimpleNamespace(gated=[], checked=[], started=[])

    real_gate = store_gate.require_access

    async def gate(c, account):
        spies.gated.append(account)
        await real_gate(c, account)

    real_ensure = ts.ensure_engine

    async def ensure(c):
        spies.started.append(c)
        return await real_ensure(c)

    monkeypatch.setattr(store_gate, 'require_access', gate)
    ts.ensure_engine = ensure
    conn.verify_team_permission = lambda team_id, perm: spies.checked.append(conn._account_info)
    return control, conn, spies


@pytest.mark.asyncio
async def test_an_open_whose_session_is_replaced_while_it_resolves_runs_nothing_under_the_next_session(
    catalog, engines, clock, engine_log, monkeypatch
):
    """The control was resolved for the first session: the store gate, the team re-check and the dormant engine's
    start never run under the next one, and nothing is admitted or sent.
    """
    from ai.modules.task.types import SessionChanged

    ts = _server()
    control, conn, spies = await _dormant_watched(ts, clock, monkeypatch)
    answered = ts.resolve_target.return_value

    async def resolved_then_replaced(*args, **kwargs):
        _replace_session(conn)
        return answered

    ts.resolve_target = AsyncMock(side_effect=resolved_then_replaced)
    with pytest.raises(SessionChanged, match='session changed.*send it again'):
        await _frame(conn, subcommand='open', object={'name': 'x'}, mimeType='text/plain', token=control.address)
    assert (spies.gated, spies.checked, spies.started) == ([], [], [])
    assert control.dormant
    assert engine_log == [] and not control.open_pipes


@pytest.mark.asyncio
async def test_an_open_whose_session_is_replaced_during_the_store_gate_starts_no_engine(
    catalog, engines, clock, engine_log, monkeypatch
):
    """The gate checked the first session's key scope; a second auth during its await stops the open before the
    team re-check and the dormant engine's start read the next session's permission.
    """
    from ai.modules.task import store_gate
    from ai.modules.task.types import SessionChanged

    ts = _server()
    control, conn, spies = await _dormant_watched(ts, clock, monkeypatch)
    first = conn._account_info
    gate = store_gate.require_access

    async def gated_then_replaced(c, account):
        await gate(c, account)
        _replace_session(conn)

    monkeypatch.setattr(store_gate, 'require_access', gated_then_replaced)
    with pytest.raises(SessionChanged, match='session changed.*send it again'):
        await _frame(conn, subcommand='open', object={'name': 'x'}, mimeType='text/plain', token=control.address)
    assert spies.gated == [first]
    assert (spies.checked, spies.started) == ([], [])
    assert control.dormant
    assert engine_log == []


# =============================================================================
# R324: THE ANSWER GOES ONLY TO THE PRINCIPAL THAT SENT THE FRAME
# =============================================================================


def _signing_in_during(monkeypatch, conn, info, subcommand, error=None):
    """The engine answers ``subcommand`` (or fails with ``error``) once a second `auth` installed ``info``."""
    record = TaskEngine._send_data

    async def send(self, request, *, on_send=None):
        answer = await record(self, request, on_send=on_send)
        if request['arguments'].get('subcommand') == subcommand:
            conn._session_epoch = getattr(conn, '_session_epoch', 0) + 1
            conn._account_info = info
            if error is not None:
                raise error
        return answer

    monkeypatch.setattr(TaskEngine, '_send_data', send)


@pytest.mark.asyncio
async def test_an_open_answered_after_its_run_moved_version_keeps_the_version_it_went_out_on(
    catalog, engines, engine_log, monkeypatch
):
    """A repoint while the engine answers an open moves the control; the open's usage stays on its own version."""
    ts = _server()
    control = await _start(ts, _pipeline())
    control.version = 1
    conn = _data_conn(ts, control)
    record = TaskEngine._send_data

    async def repointed_while_answering(self, request, *, on_send=None):
        answer = await record(self, request, on_send=on_send)
        if request['arguments'].get('subcommand') == 'open':
            control.version = 2
        return answer

    monkeypatch.setattr(TaskEngine, '_send_data', repointed_while_answering)
    await _opened(ts, conn)

    assert ts.trace_owners.owner('1.1.7').version == 1


@pytest.mark.asyncio
async def test_an_open_answered_after_another_person_signed_in_is_closed_and_its_pipe_id_never_sent(
    catalog, engines, engine_log, monkeypatch
):
    """The open went through for the person who sent it; the next person learns no pipe id, and the pipe is
    closed on its engine as the opener, its record retired and its binding ended: nothing is left open.
    """
    from ai.modules.task.types import SessionChanged

    ts = _server()
    control = await _start(ts, _pipeline())
    conn = _data_conn(ts, control)
    ended = []
    monkeypatch.setattr(TaskEngine, 'end_binding', lambda self, correlation_id: ended.append(correlation_id))
    _signing_in_during(monkeypatch, conn, _caller('user-b', org='org-2', developer_id='other'), 'open')

    with pytest.raises(SessionChanged, match='the pipe was opened, so it was closed') as refused:
        await _frame(conn, subcommand='open', object={'name': 'x'}, mimeType='text/plain')

    assert 'pipeId' not in str(refused.value) and '1.1.7' not in str(refused.value)
    opened, closed = engine_log
    assert (opened['subcommand'], closed['subcommand'], closed['pipeId']) == ('open', 'close', 1)
    assert closed['engine'] is opened['engine']
    # The close is the opener's, under the open's request id
    assert closed['_caller']['userId'] == 'user-a'
    assert closed['_caller']['correlationId'] == opened['correlationId']
    assert control.open_pipes == {}
    assert ended == [opened['correlationId']]


@pytest.mark.asyncio
async def test_an_open_spanning_a_refresh_of_the_same_persons_session_keeps_its_pipe_and_answers(
    catalog, engines, engine_log, monkeypatch
):
    """A token refresh leaves the person and their rights as they were: the pipe stays open and its id is sent."""
    ts = _server()
    control = await _start(ts, _pipeline())
    conn = _data_conn(ts, control)
    _signing_in_during(monkeypatch, conn, _caller(), 'open')

    body = await _frame(conn, subcommand='open', object={'name': 'x'}, mimeType='text/plain')

    assert body['pipeId'] == 1 and body['controlId'] == control.control_id
    assert [entry['subcommand'] for entry in engine_log] == ['open']
    assert 1 in control.open_pipes


@pytest.mark.asyncio
async def test_a_write_answered_after_another_person_signed_in_stands_and_sends_no_body(
    catalog, engines, engine_log, monkeypatch
):
    """What the frame did stands (the bytes reached the pipe, which stays the opener's); the body does not go out."""
    from ai.modules.task.types import SessionChanged

    ts = _server()
    control = await _start(ts, _pipeline())
    conn = _data_conn(ts, control)
    slot = await _opened(ts, conn)
    _signing_in_during(monkeypatch, conn, _caller('user-b', org='org-2', developer_id='other'), 'write')

    with pytest.raises(SessionChanged, match='its answer was not sent'):
        await _frame(conn, subcommand='write', pipeId=slot, data=b'x')

    assert [entry['subcommand'] for entry in engine_log] == ['open', 'write']
    assert slot in control.open_pipes


@pytest.mark.asyncio
async def test_a_refresh_that_narrows_the_keys_endpoints_is_a_change(catalog, engines, engine_log, monkeypatch):
    """The same person on a key scoped to fewer addresses may not read what the wider key's frame returned."""
    from ai.modules.task.types import SessionChanged

    ts = _server()
    control = await _start(ts, _pipeline())
    conn = _data_conn(ts, control)
    slot = await _opened(ts, conn)
    _signing_in_during(monkeypatch, conn, _caller(endpoints=['acme.other.*']), 'write')

    with pytest.raises(SessionChanged):
        await _frame(conn, subcommand='write', pipeId=slot, data=b'x')


@pytest.mark.asyncio
async def test_an_engine_error_after_another_person_signed_in_is_not_passed_on(
    catalog, engines, engine_log, monkeypatch
):
    """The engine's error speaks of the opener's pipe and data: the next person hears only that the session changed."""
    from ai.modules.task.types import SessionChanged

    ts = _server()
    control = await _start(ts, _pipeline())
    conn = _data_conn(ts, control)
    slot = await _opened(ts, conn)
    _signing_in_during(
        monkeypatch,
        conn,
        _caller('user-b', org='org-2', developer_id='other'),
        'write',
        error=RuntimeError('invoice-2026.pdf failed in parse_1'),
    )

    with pytest.raises(SessionChanged) as refused:
        await _frame(conn, subcommand='write', pipeId=slot, data=b'x')
    assert 'invoice' not in str(refused.value)


# =============================================================================
# R324: A SESSION'S PIPES END WITH IT WHEN ANOTHER PRINCIPAL REPLACES IT
# =============================================================================
#
# These run the REAL TaskConn auth and deauth through its dispatch, so the
# session ends exactly as on the wire (TaskConn._end_session). A pipe's record
# lives on the caller's control, not on the socket: when another principal, or
# no one, holds the connection after the session, the pipes the connection
# opened are retired then and there. A refresh of the same person's token with
# the same rights is the same principal and closes nothing.


@pytest.fixture
def session_end(monkeypatch) -> List[str]:
    """The bindings ended, by correlation id; the process Store's handle close (the session end's await) stubbed."""
    ended: List[str] = []
    monkeypatch.setattr(TaskEngine, 'end_binding', lambda self, correlation_id: ended.append(correlation_id))
    monkeypatch.setattr(Store.instance(), 'close_all_handles', AsyncMock())
    return ended


def _session_data_conn(ts, control, connection_id: int = 1):
    """A real TaskConn (its auth, deauth and session end) whose data frames land on ``control``, as ``_data_conn``'s do."""
    conn = _make_conn(connection_id=connection_id, account_info=_caller(), server=ts)
    conn.get_control = MagicMock(return_value=control)
    conn.verify_team_permission = lambda team_id, perm: None
    ts.resolve_target = AsyncMock(return_value=Resolution(None, control, None, False))
    return conn


async def _signs_in(conn, info) -> None:
    """A second `auth` on ``conn`` that hydrates to ``info``, through the real dispatch."""
    conn._server._server.authenticate_credential = AsyncMock(return_value=info)
    await TaskConn.on_receive(conn, {'type': 'request', 'command': 'auth', 'seq': 9, 'arguments': {'auth': 'rr_next'}})


async def _two_connections_with_a_pipe_each(ts):
    """One control, two connections of its caller, each with a pipe open on it: (control, mine, my slot, other slot)."""
    control = await _start(ts, _pipeline())
    mine = _session_data_conn(ts, control, connection_id=1)
    other = _session_data_conn(ts, control, connection_id=2)
    my_slot = await _opened(ts, mine)
    other_slot = await _opened(ts, other)
    return control, mine, my_slot, other_slot


@pytest.mark.asyncio
async def test_a_replacing_auth_by_another_person_closes_the_sessions_pipes_and_no_other_connections(
    catalog, engines, engine_log, session_end
):
    """The first session's pipe is retired as not completed, its tree released with the billing it was claimed with
    and its binding ended; the other connection's pipe stays. Before this change both pipes stayed open.
    """
    ts = _server()
    control, mine, my_slot, other_slot = await _two_connections_with_a_pipe_each(ts)
    record = control.open_pipes[my_slot][0]
    kept = control.open_pipes[other_slot][0]
    failed = control.stats.failedCount

    await _signs_in(mine, _caller('user-b', org='org-2', developer_id='other'))

    assert mine._account_info.userId == 'user-b'
    assert my_slot not in control.open_pipes and other_slot in control.open_pipes
    assert session_end == [record.correlation_id]
    assert control.stats.failedCount == failed + 1
    # The opener's control pays for what the pipe did: its tree lingers for the grace with its own owner
    owner = ts.trace_owners.owner(record.trace_id)
    assert owner.late and owner.control_key == control.key and owner.billing == control.billing
    assert ts.trace_owners.opened_by(1) == []
    assert [trace_id for trace_id, _ in ts.trace_owners.opened_by(2)] == [kept.trace_id]
    # The engine's slot is released at once, as its idle reaper would release it: a cancel, so a part-written
    # object fails before any close hook commits it, then the close. Before this change nothing was sent, and the
    # slot stayed held until the reaper took it. The other connection's pipe gets nothing
    await _engine_releases()
    _assert_released(engine_log[2:], record, my_slot)


async def _engine_releases() -> None:
    """Wait for the engine releases the session's end scheduled (cmd_data._release_engine_slot)."""
    from ai.modules.task.commands import cmd_data

    await asyncio.gather(*list(getattr(cmd_data, '_ENGINE_RELEASES', ())))


def _assert_released(sent: List[Dict[str, Any]], record, slot) -> None:
    """``sent`` is exactly a cancel then a close of ``record``'s pipe, to its engine, matched by its request id."""
    assert [entry['subcommand'] for entry in sent] == ['cancel', 'close']
    for entry in sent:
        assert entry['engine'] is record.engine
        assert entry['pipeId'] == slot and entry['traceId'] == record.trace_id
        assert entry['_caller']['correlationId'] == record.correlation_id
        # No session is left to stamp: no person rides the frame
        assert entry['_caller']['userId'] == ''


@pytest.mark.asyncio
async def test_a_refresh_of_the_same_persons_token_closes_no_pipe(catalog, engines, engine_log, session_end):
    """The same person with the same rights is the same principal: a long stream goes on across the refresh.
    (Holds before this change too; it pins that only another principal closes the pipes.)
    """
    ts = _server()
    control, mine, my_slot, other_slot = await _two_connections_with_a_pipe_each(ts)
    epoch, failed = mine._session_epoch, control.stats.failedCount

    await _signs_in(mine, _caller())

    assert mine._session_epoch == epoch + 1
    assert my_slot in control.open_pipes and other_slot in control.open_pipes
    assert session_end == []
    assert control.stats.failedCount == failed


@pytest.mark.asyncio
async def test_a_deauth_closes_the_sessions_pipes(catalog, engines, engine_log, session_end):
    """No one holds the connection after a deauth: the pipes it opened end with the session, the other connection's
    stay. Before this change they stayed open.
    """
    ts = _server()
    control, mine, my_slot, other_slot = await _two_connections_with_a_pipe_each(ts)
    record = control.open_pipes[my_slot][0]

    await TaskConn.on_receive(mine, {'type': 'request', 'command': 'deauth', 'seq': 9, 'arguments': {}})

    assert mine._authenticated is False
    assert my_slot not in control.open_pipes and other_slot in control.open_pipes
    assert session_end == [record.correlation_id]
    await _engine_releases()
    _assert_released(engine_log[2:], record, my_slot)


@pytest.mark.asyncio
async def test_a_session_end_whose_engine_has_gone_logs_the_release_and_still_ends(
    catalog, engines, engine_log, session_end, monkeypatch
):
    """The release is best effort: an engine that has gone refuses the cancel and the close, each refusal is logged,
    and nothing reaches the session's end, which completes as before.
    """
    ts = _server()
    control, mine, my_slot, other_slot = await _two_connections_with_a_pipe_each(ts)

    async def gone(self, request):
        raise ConnectionError('the engine has gone')

    monkeypatch.setattr(TaskEngine, '_send_data', gone)
    logged: List[str] = []
    monkeypatch.setattr(mine, 'debug_message', logged.append)

    await TaskConn.on_receive(mine, {'type': 'request', 'command': 'deauth', 'seq': 9, 'arguments': {}})
    await _engine_releases()

    assert mine._authenticated is False
    assert my_slot not in control.open_pipes and other_slot in control.open_pipes
    released = [line for line in logged if f'Pipe {my_slot}, whose session ended' in line]
    assert len(released) == 2
    assert 'its cancel: the engine has gone' in released[0] and 'its close: the engine has gone' in released[1]


@pytest.mark.asyncio
async def test_a_release_for_a_slot_the_engine_reaped_and_gave_to_another_request_is_refused_and_ends_the_same_way(
    catalog, engines, engine_log, session_end, monkeypatch
):
    """The engine reaped the session's pipe idle and handed its slot to another request. It matches a frame to its
    binding by request id, so it refuses both frames of the release: each refusal is logged, the session ends, and the
    slot's new holder is never cancelled or closed.
    """
    ts = _server()
    control, mine, my_slot, other_slot = await _two_connections_with_a_pipe_each(ts)
    kept = control.open_pipes[other_slot][0]

    # The engine's view: the slot now serves another request; a frame naming an older request id is refused
    holders = {my_slot: 'the-new-holder', other_slot: kept.correlation_id}
    reached: List[Dict[str, Any]] = []

    async def engine(self, request):
        arguments = request['arguments']
        slot, request_id = arguments.get('pipeId'), arguments['_caller']['correlationId']
        if holders.get(slot) != request_id:
            raise ValueError(f'{arguments["subcommand"].capitalize()} pipe with id {slot} is open for another request')
        reached.append(arguments)
        return {'body': {'ok': True}}

    monkeypatch.setattr(TaskEngine, '_send_data', engine)
    logged: List[str] = []
    monkeypatch.setattr(mine, 'debug_message', logged.append)

    await TaskConn.on_receive(mine, {'type': 'request', 'command': 'deauth', 'seq': 9, 'arguments': {}})
    await _engine_releases()

    assert mine._authenticated is False
    released = [line for line in logged if f'Pipe {my_slot}, whose session ended' in line]
    assert len(released) == 2 and all('is open for another request' in line for line in released)
    # Nothing reached the slot's new holder, and the other connection's pipe is still open
    assert reached == []
    assert control.open_pipes[other_slot] == [kept]


async def _a_session_ends_on_an_engine_that_never_answers(monkeypatch, timeout: float):
    """Deauth one connection whose engine takes every frame and never answers; (the connection, its log, its slot)."""
    from ai.modules.task.commands import cmd_data

    ts = _server()
    control, mine, my_slot, other_slot = await _two_connections_with_a_pipe_each(ts)

    async def hung(self, request):
        await asyncio.Event().wait()

    monkeypatch.setattr(TaskEngine, '_send_data', hung)
    monkeypatch.setattr(cmd_data, 'CONST_DATA_SHUTDOWN_TIMEOUT', timeout)
    logged: List[str] = []
    monkeypatch.setattr(mine, 'debug_message', logged.append)
    await TaskConn.on_receive(mine, {'type': 'request', 'command': 'deauth', 'seq': 9, 'arguments': {}})
    assert mine._authenticated is False
    return mine, logged, my_slot


@pytest.mark.asyncio
async def test_a_release_whose_engine_never_answers_gives_up_each_frame_in_its_bound_and_ends(
    catalog, engines, engine_log, session_end, monkeypatch
):
    """The data client has no timeout of its own: each frame is bounded, so a hung engine (a node's close hook that
    never returns) holds neither the release nor its record past the bound. Both frames are given up, logged as such,
    and no release is left.
    """
    from ai.modules.task.commands import cmd_data

    mine, logged, my_slot = await _a_session_ends_on_an_engine_that_never_answers(monkeypatch, 0.05)
    await asyncio.wait_for(_engine_releases(), 5)

    assert cmd_data._ENGINE_RELEASES == set()
    released = [line for line in logged if f'Pipe {my_slot}, whose session ended' in line]
    assert released == [
        f'Pipe {my_slot}, whose session ended: the engine did not answer its cancel within 0.05s',
        f'Pipe {my_slot}, whose session ended: the engine did not answer its close within 0.05s',
    ]


@pytest.mark.asyncio
async def test_a_release_still_waiting_when_the_server_stops_ends_cancelled_and_is_forgotten(
    catalog, engines, engine_log, session_end, monkeypatch
):
    """The server's loop ending cancels what is still pending: the release does not swallow the cancel, ends
    cancelled (nothing is left pending to be destroyed), and leaves no release behind.
    """
    from ai.modules.task.commands import cmd_data

    await _a_session_ends_on_an_engine_that_never_answers(monkeypatch, 3600)
    pending = list(cmd_data._ENGINE_RELEASES)
    assert len(pending) == 1
    await asyncio.sleep(0)

    pending[0].cancel()
    outcome = await asyncio.gather(*pending, return_exceptions=True)

    assert isinstance(outcome[0], asyncio.CancelledError) and pending[0].cancelled()
    assert cmd_data._ENGINE_RELEASES == set()


@pytest.mark.asyncio
async def test_an_open_granted_after_its_connection_closed_is_released_at_once(
    catalog, engines, engine_log, monkeypatch
):
    """The caller's socket closed while its open waited for an engine slot. The transport lets the handler finish, so
    the engine grants the open, but its answer (the pipe id every later frame names) reaches no one: the pipe is
    retired as not completed and its slot released with a cancel then a close, never left to the idle reaper.
    """
    ts = _server()
    control = await _start(ts, _pipeline())
    conn = _session_data_conn(ts, control)
    conn._transport.is_connected = MagicMock(return_value=True)
    failed = control.stats.failedCount
    # The bindings ended, by request id (stubbed after the start, which reads the real store)
    session_end: List[str] = []
    monkeypatch.setattr(TaskEngine, 'end_binding', lambda self, correlation_id: session_end.append(correlation_id))

    # The engine takes the open after the socket closed: the slot came free only once the caller had gone
    answer = TaskEngine._send_data

    async def granted_after_the_drop(self, request, *, on_send=None):
        if request['arguments'].get('subcommand') == 'open':
            conn._transport.is_connected.return_value = False
        return await answer(self, request, on_send=on_send)

    monkeypatch.setattr(TaskEngine, '_send_data', granted_after_the_drop)

    with pytest.raises(ConnectionError):
        await _opened(ts, conn)
    await _engine_releases()

    # Nothing of the pipe is left open on the control, and it counts as a binding that did not complete
    opened = engine_log[0]
    assert control.open_pipes == {}
    assert control.stats.failedCount == failed + 1
    assert session_end == [opened['correlationId']]
    assert ts.trace_owners.opened_by(1) == []
    # The engine got the release its idle reaper would have sent a minute later
    record = SimpleNamespace(engine=opened['engine'], trace_id='1.1.7', correlation_id=opened['correlationId'])
    _assert_released(engine_log[1:], record, 1)


@pytest.mark.asyncio
async def test_an_open_granted_after_its_control_was_terminated_is_released_at_once(
    catalog, engines, engine_log, monkeypatch
):
    """An open whose control is terminated while waiting fails TASK_STOPPED and frees its slot."""
    ts = _server()
    control = await _start(ts, _pipeline())
    conn = _session_data_conn(ts, control)
    conn._transport.is_connected = MagicMock(return_value=True)
    failed = control.stats.failedCount
    session_end: List[str] = []
    monkeypatch.setattr(TaskEngine, 'end_binding', lambda self, correlation_id: session_end.append(correlation_id))

    answer = TaskEngine._send_data

    async def granted_after_terminate(self, request, **kwargs):
        if request['arguments'].get('subcommand') == 'open':
            ts._unregister_control(control, keep_hold=True)
        return await answer(self, request, **kwargs)

    monkeypatch.setattr(TaskEngine, '_send_data', granted_after_terminate)

    with pytest.raises(TaskError) as excinfo:
        await _opened(ts, conn)
    await _engine_releases()

    assert excinfo.value.code == TaskError.STOPPED
    opened = engine_log[0]
    assert control.open_pipes == {}
    assert control.stats.failedCount == failed + 1
    assert session_end == [opened['correlationId']]
    record = SimpleNamespace(engine=opened['engine'], trace_id='1.1.7', correlation_id=opened['correlationId'])
    _assert_released(engine_log[1:], record, 1)


@pytest.mark.asyncio
async def test_a_dropped_connection_closes_its_open_pipes_and_releases_slots_at_once(
    catalog, engines, engine_log, session_end
):
    """A socket drop without deauth (SIGKILL) retires the connection's open pipes in on_closing and cancels then closes
    them on the engine; the subsequent _dapbase_on_disconnected is a no-op, and a direct _dapbase_on_disconnected also
    releases any remaining pipe without touching other connections.
    """
    ts = _server()
    ts.broadcast_server_event = AsyncMock()
    control, mine, my_slot, other_slot = await _two_connections_with_a_pipe_each(ts)
    my_record = control.open_pipes[my_slot][0]
    other_record = control.open_pipes[other_slot][0]
    failed = control.stats.failedCount

    await mine.on_closing()
    await _engine_releases()

    assert my_slot not in control.open_pipes and other_slot in control.open_pipes
    assert control.stats.failedCount == failed + 1
    assert session_end == [my_record.correlation_id]
    assert ts.trace_owners.opened_by(1) == []
    _assert_released(engine_log[2:], my_record, my_slot)

    await TaskServer._dapbase_on_disconnected(ts, mine)
    await _engine_releases()

    assert control.stats.failedCount == failed + 1
    assert len(engine_log) == 4

    # Direct disconnect (without on_closing) also closes the remaining connection's pipe
    other = _session_data_conn(ts, control, connection_id=2)
    await TaskServer._dapbase_on_disconnected(ts, other)
    await _engine_releases()

    assert control.open_pipes == {}
    assert control.stats.failedCount == failed + 2
    assert session_end == [my_record.correlation_id, other_record.correlation_id]
    assert ts.trace_owners.opened_by(2) == []
    _assert_released(engine_log[4:], other_record, other_slot)


@pytest.mark.asyncio
async def test_an_open_answered_while_the_session_ends_is_closed_once_the_next_person_is_in(
    catalog, engines, engine_log, session_end, monkeypatch
):
    """An open that runs while the session's end awaits (its file-store close), with the old identity still
    installed, is recorded after the first sweep. The successor is named before that await (holding_standing),
    so the open's own Step 5 closes its pipe and refuses it rather than answering its id; the sweep after the new
    identity is installed would catch one that did not. Before either, it stayed open, its id known only to the
    previous person.
    """
    from ai.modules.task.commands.cmd_data import _OPEN_SESSION_CHANGED
    from ai.modules.task.types import SessionChanged

    ts = _server()
    control, mine, my_slot, other_slot = await _two_connections_with_a_pipe_each(ts)
    late = {}

    async def an_open_lands_meanwhile(connection_id, **options):
        try:
            late['slot'] = await _opened(ts, mine)
        except SessionChanged as refused:
            late['refused'] = str(refused)

    monkeypatch.setattr(
        Store, 'instance', staticmethod(lambda: SimpleNamespace(close_all_handles=an_open_lands_meanwhile))
    )

    await _signs_in(mine, _caller('user-b', org='org-2', developer_id='other'))

    assert mine._account_info.userId == 'user-b'
    # The engine opened it (a third open), and its id was never answered
    assert [entry['subcommand'] for entry in engine_log].count('open') == 3
    assert late == {'refused': _OPEN_SESSION_CHANGED}
    assert set(control.open_pipes) == {other_slot}
    assert my_slot not in control.open_pipes
    assert ts.trace_owners.opened_by(1) == []


@pytest.mark.asyncio
async def test_an_open_in_flight_when_another_person_signs_in_answers_no_pipe_id_inside_the_session_end(
    catalog, engines, engine_log, session_end, monkeypatch
):
    """An open dispatched under the first person's session is still at the engine when another person's auth is
    accepted; it comes back while that auth ends the old session (the file-store close's await), with the first
    person still installed. Through the real dispatch, its answer is the open's refusal and its pipe is closed: the
    pipe id never reaches the connection. Before this change its Step 5 and the dispatch both compared the old
    identity, which still matched, so the pipe id was sent and only the second sweep closed the pipe afterwards.
    """
    from ai.modules.task.commands.cmd_data import _OPEN_SESSION_CHANGED

    ts = _server()
    control, mine, my_slot, other_slot = await _two_connections_with_a_pipe_each(ts)

    # The engine holds the next open until the test lets it answer
    recorded_send = TaskEngine._send_data
    engine_entered = asyncio.Event()
    engine_release = asyncio.Event()

    async def held_send(self, request, *, on_send=None):
        if request['arguments'].get('subcommand') == 'open':
            engine_entered.set()
            await engine_release.wait()
        return await recorded_send(self, request, on_send=on_send)

    monkeypatch.setattr(TaskEngine, '_send_data', held_send)

    # The old session's end awaits here, the first person still installed
    in_close = asyncio.Event()
    close_release = asyncio.Event()

    async def held_close(connection_id, **options):
        in_close.set()
        await close_release.wait()

    monkeypatch.setattr(Store.instance(), 'close_all_handles', held_close)

    opening = asyncio.create_task(
        TaskConn.on_receive(
            mine,
            {
                'type': 'request',
                'command': 'rrext_process',
                'seq': 5,
                'arguments': {'subcommand': 'open', 'object': {'name': 'x'}, 'mimeType': 'text/plain'},
            },
        )
    )
    await engine_entered.wait()

    signing_in = asyncio.create_task(_signs_in(mine, _caller('user-b', org='org-2', developer_id='other')))
    await in_close.wait()
    assert mine._account_info.userId == _caller().userId

    # The engine answers inside the window; the open's reply is sent before the end is done
    sent_before = len(mine._transport.send.await_args_list)
    engine_release.set()
    await opening
    assert not close_release.is_set()
    replies = [call.args[0] for call in mine._transport.send.await_args_list[sent_before:]]

    close_release.set()
    await signing_in

    assert len(replies) == 1
    reply = replies[0]
    assert reply.get('success') is False
    assert reply['message'] == _OPEN_SESSION_CHANGED
    assert 'pipeId' not in str(reply)
    assert mine._account_info.userId == 'user-b'
    assert set(control.open_pipes) == {other_slot}
    assert ts.trace_owners.opened_by(1) == []


@pytest.mark.asyncio
async def test_a_refresh_keeps_the_sessions_file_handles_and_another_person_closes_them(
    catalog, engines, engine_log, session_end, monkeypatch
):
    """The file-store handles follow the pipes' rule: a same-person refresh keeps them, so a store read goes on
    across it; another person closes them. Before this change a refresh closed them too.
    """
    close = AsyncMock()
    monkeypatch.setattr(Store.instance(), 'close_all_handles', close)
    ts = _server()
    control = await _start(ts, _pipeline())
    mine = _session_data_conn(ts, control)

    await _signs_in(mine, _caller())
    close.assert_not_awaited()

    # Another person closes them as a disconnect does: a write the session left open is discarded
    await _signs_in(mine, _caller('user-b', org='org-2', developer_id='other'))
    close.assert_awaited_once_with(1, discard=True)


# =============================================================================
# A PIPE ANSWERS ONLY THE CALLER WHO OPENED IT
# =============================================================================
#
# A control admits more callers than its own person (a teammate, an org admin),
# so the open-pipe record carries its opener, and every later frame of the pipe
# (write, cancel, an attached tool call, close) must come from that same
# caller: the same user in the same org, or the same unattended principal. The
# caller is the account, never the connection, so the opener signed in again on
# a new connection keeps the pipe. Another caller is answered exactly as a slot
# nobody opened is.

#: The close body the engine answers the opener's pipe with: the pipe's results
RESULTS = {'answers': ['for the opener only']}


@pytest.fixture
def results_log(monkeypatch) -> List[Dict[str, Any]]:
    """``engine_log``'s engine, except that a close answers with the pipe's results."""
    sent: List[Dict[str, Any]] = []
    opened = {'count': 0}

    async def send(self, request, *, on_send=None):
        """The engine's data path: opens answer slots 1, 2, ... on trees 7, 8, ...; a close answers ``RESULTS``."""
        frame_written(on_send)
        sent.append({'engine': self, **request['arguments']})
        subcommand = request['arguments'].get('subcommand')
        if subcommand == 'open':
            opened['count'] += 1
            return {'body': {'pipeId': opened['count'], 'traceId': f'1.1.{6 + opened["count"]}'}}
        if subcommand == 'close':
            return {'body': dict(RESULTS)}
        return {'body': {'ok': True}}

    monkeypatch.setattr(TaskEngine, '_send_data', send)
    monkeypatch.setattr(TaskEngine, 'wait_for_running', AsyncMock())
    return sent


def _conn_as(ts, control, info, connection_id: int):
    """A data connection of its own, signed in as ``info``, whose frames land on ``control`` (the control admits it)."""
    conn = _data_conn(ts, control)
    conn._account_info = info
    conn._connection_id = connection_id
    return conn


def _unattended(team: str = 'team-1', org: str = 'org-1') -> AccountInfo:
    """The identity an unattended team run sends under: no user, the run's team and org (``task_server_facade``)."""
    return AccountInfo(
        userId='',
        displayName='',
        email='',
        devTeam=team,
        teamOrder=[team],
        organization={
            'id': org,
            'name': '',
            'permissions': [],
            'teams': [{'id': team, 'name': '', 'permissions': ['task.control', 'task.monitor', 'task.data']}],
            'developerId': 'acme',
        },
    )


async def _teams_control(ts):
    """user-a's own control of a team-1 publication; user-b, a member of team-1, is admitted to it for task.data."""
    deployment = DeploymentRef(org_id='org-1', team_id='=team/team-1', project_id='docBrain')
    result = await ts.start_task(
        {'command': 'execute', 'arguments': {'pipeline': _pipeline()}},
        MagicMock(),
        client_id='user-a',
        user_id='user-a',
        team_id='team-1',
        org_id='org-1',
        owner_kind='team',
        rung='team',
        developer_id='acme',
        deployment=deployment,
        caller_id='user-a',
    )
    control = ts._task_control[result['token']]
    # The control admits the teammate: what refuses them below is the pipe, not the control
    assert ts.control_by_id(control.control_id, _caller('user-b'), 'task.data') is control
    return control


def _attached(subcommand: str, slot: Any, trace_id: Any) -> Dict[str, Any]:
    """The arguments of a frame on an open pipe, naming its tree when ``trace_id`` is set."""
    arguments: Dict[str, Any] = {'subcommand': subcommand, 'pipeId': slot}
    if trace_id is not None:
        arguments['traceId'] = trace_id
    if subcommand == 'write':
        arguments['data'] = b'x'
    if subcommand == 'tool':
        arguments['tool'] = 'ask'
    return arguments


async def _refusal(conn, arguments: Dict[str, Any]) -> BaseException:
    """The exception a frame is refused with (the test fails if it is not refused)."""
    with pytest.raises(PermissionError) as refused:
        await _frame(conn, **arguments)
    return refused.value


@pytest.mark.asyncio
@pytest.mark.parametrize('subcommand', ['write', 'cancel', 'tool'])
@pytest.mark.parametrize('trace_id', ['1.1.7', None])
async def test_a_second_caller_cannot_write_to_another_callers_open_pipe(
    catalog, engines, engine_log, subcommand, trace_id
):
    """A teammate the control admits names the opener's slot (and tree): refused, nothing reaches the engine."""
    ts = _server()
    control = await _teams_control(ts)
    mine = _conn_as(ts, control, _caller('user-a'), 1)
    slot = await _opened(ts, mine)
    theirs = _conn_as(ts, control, _caller('user-b'), 2)
    sent = len(engine_log)

    await _refusal(theirs, _attached(subcommand, slot, trace_id))

    assert len(engine_log) == sent
    assert [record.trace_id for record in control.open_pipes[slot]] == ['1.1.7']
    assert control.open_pipes[slot][0].bytes == 0


@pytest.mark.asyncio
@pytest.mark.parametrize('trace_id', ['1.1.7', None])
async def test_a_second_caller_cannot_close_another_callers_open_pipe(catalog, engines, engine_log, trace_id):
    """The close is refused before anything is sent: the record, its counts and its tree stay the opener's."""
    ts = _server()
    control = await _teams_control(ts)
    mine = _conn_as(ts, control, _caller('user-a'), 1)
    slot = await _opened(ts, mine)
    theirs = _conn_as(ts, control, _caller('user-b'), 2)
    sent = len(engine_log)
    stats = (control.stats.totalCount, control.stats.completedCount, control.stats.failedCount)

    await _refusal(theirs, _attached('close', slot, trace_id))

    assert len(engine_log) == sent
    assert slot in control.open_pipes
    assert (control.stats.totalCount, control.stats.completedCount, control.stats.failedCount) == stats
    owner = ts.trace_owners.owner('1.1.7')
    assert owner is not None and not owner.late and owner.conn_id == 1

    # The opener's own close still goes through
    await _frame(mine, **_attached('close', slot, '1.1.7'))
    assert slot not in control.open_pipes


@pytest.mark.asyncio
async def test_a_second_caller_cannot_receive_another_callers_results(catalog, engines, results_log):
    """The pipe's results come back on its close: the opener's close receives them, another caller's nothing."""
    ts = _server()
    control = await _teams_control(ts)
    mine = _conn_as(ts, control, _caller('user-a'), 1)
    slot = await _opened(ts, mine)
    theirs = _conn_as(ts, control, _caller('user-b'), 2)

    for trace_id in ('1.1.7', None):
        refused = await _refusal(theirs, _attached('close', slot, trace_id))
        assert 'answers' not in str(refused) and 'for the opener only' not in str(refused)
    assert [entry['subcommand'] for entry in results_log] == ['open']

    assert RESULTS.items() <= (await _frame(mine, **_attached('close', slot, '1.1.7'))).items()


@pytest.mark.asyncio
@pytest.mark.parametrize('subcommand', ['write', 'cancel', 'tool', 'close'])
@pytest.mark.parametrize('trace_id', ['1.1.7', None])
async def test_another_callers_refusal_is_the_refusal_of_a_slot_nobody_opened(
    catalog, engines, engine_log, subcommand, trace_id
):
    """The same type, message and code as a frame naming a slot nobody opened: nothing tells the pipe exists."""
    ts = _server()
    control = await _teams_control(ts)
    mine = _conn_as(ts, control, _caller('user-a'), 1)
    theirs = _conn_as(ts, control, _caller('user-b'), 2)

    # Slot 1 before anyone opened it
    missing = await _refusal(theirs, _attached(subcommand, 1, trace_id))
    # Slot 1, tree 1.1.7: the opener's pipe now
    slot = await _opened(ts, mine)
    assert slot == 1 and control.open_pipes[slot][0].trace_id == '1.1.7'
    foreign = await _refusal(theirs, _attached(subcommand, slot, trace_id))

    assert type(foreign) is type(missing)
    assert foreign.args == missing.args
    assert getattr(foreign, 'code', None) == getattr(missing, 'code', None)
    assert str(foreign) == str(missing)


@pytest.mark.asyncio
async def test_the_opener_writes_closes_and_receives_as_before(catalog, engines, results_log):
    """The opener's own frames go through on the open's engine and request id, and its close answers the results."""
    ts = _server()
    control = await _start(ts, _pipeline())
    mine = _conn_as(ts, control, _caller('user-a'), 1)
    slot = await _opened(ts, mine)

    await _frame(mine, **_attached('write', slot, '1.1.7'))
    await _frame(mine, **_attached('write', slot, None))
    await _frame(mine, **_attached('tool', slot, '1.1.7'))
    await _frame(mine, **_attached('cancel', slot, '1.1.7'))
    assert RESULTS.items() <= (await _frame(mine, **_attached('close', slot, '1.1.7'))).items()

    assert [entry['subcommand'] for entry in results_log] == ['open', 'write', 'write', 'tool', 'cancel', 'close']
    opened = results_log[0]
    assert all(entry['engine'] is opened['engine'] for entry in results_log)
    assert all(entry['_caller']['correlationId'] == opened['correlationId'] for entry in results_log[1:])
    assert slot not in control.open_pipes
    assert (control.stats.totalCount, control.stats.completedCount) == (1, 1)


@pytest.mark.asyncio
async def test_the_opener_signed_in_again_on_a_new_connection_keeps_its_pipe(catalog, engines, results_log):
    """A reconnect is the same caller: a new connection, a new token, the same user in the same org.

    The home team is not part of a person's identity, so a sign-in that moved it still reaches the pipe.
    """
    ts = _server()
    control = await _start(ts, _pipeline())
    first = _conn_as(ts, control, _caller('user-a'), 1)
    slot = await _opened(ts, first)

    again = _caller('user-a', dev_team='team-2', teams=('team-1', 'team-2'))
    again.auth = 'rr_another_token'
    reconnected = _conn_as(ts, control, again, 2)

    await _frame(reconnected, **_attached('write', slot, '1.1.7'))
    await _frame(reconnected, **_attached('write', slot, None))
    assert RESULTS.items() <= (await _frame(reconnected, **_attached('close', slot, '1.1.7'))).items()
    assert slot not in control.open_pipes
    assert control.stats.completedCount == 1


@pytest.mark.asyncio
async def test_an_unattended_opener_is_held_to_the_same_rule(catalog, engines, results_log):
    """A pipe an unattended identity opened answers that identity (on any connection) and no other caller.

    Refused: a person of the same org and team, and the unattended identity of another team of the org.
    """
    ts = _server()
    deployment = DeploymentRef(org_id='org-1', team_id='=team/team-1', project_id='docBrain')
    control = await _start(ts, _pipeline(), user='', run_kind='deploy', owner_kind='team', deployment=deployment)
    opener = _conn_as(ts, control, _unattended('team-1'), 1)
    slot = await _opened(ts, opener)

    for stranger, connection_id in (
        (_caller('user-a'), 2),
        (_unattended('team-2'), 3),
        (_unattended('team-1', 'org-2'), 4),
    ):
        others = _conn_as(ts, control, stranger, connection_id)
        for subcommand in ('write', 'close'):
            await _refusal(others, _attached(subcommand, slot, '1.1.7'))
    assert [entry['subcommand'] for entry in results_log] == ['open']

    # The same unattended identity, read again on another connection, is the opener
    same = _conn_as(ts, control, _unattended('team-1'), 5)
    await _frame(same, **_attached('write', slot, '1.1.7'))
    assert RESULTS.items() <= (await _frame(same, **_attached('close', slot, '1.1.7'))).items()
    assert slot not in control.open_pipes


@pytest.mark.asyncio
async def test_the_same_user_in_another_org_is_another_caller(catalog, engines, results_log):
    """The user's own control admits them from another org (the owner by identity), but the pipe does not."""
    ts = _server()
    control = await _start(ts, _pipeline())
    mine = _conn_as(ts, control, _caller('user-a'), 1)
    slot = await _opened(ts, mine)
    elsewhere = _conn_as(ts, control, _caller('user-a', org='org-2', developer_id='other'), 2)
    assert ts.control_by_id(control.control_id, elsewhere._account_info, 'task.data') is control

    for subcommand in ('write', 'cancel', 'tool', 'close'):
        for trace_id in ('1.1.7', None):
            await _refusal(elsewhere, _attached(subcommand, slot, trace_id))
    assert [entry['subcommand'] for entry in results_log] == ['open']
    assert slot in control.open_pipes

    assert RESULTS.items() <= (await _frame(mine, **_attached('close', slot, '1.1.7'))).items()


@pytest.mark.asyncio
async def test_releasing_shared_hold_closes_controls_open_pipes(catalog, engines, engine_log, session_end):
    """Terminating a holder with a pipe open on a shared engine cancels and closes that pipe immediately."""
    ts = _server()
    control_a = await _start(ts, _pipeline(), token='hold-a')
    control_b = await _start(ts, _pipeline(), token='hold-b')
    assert control_a.task is control_b.task
    conn_a = _conn_as(ts, control_a, _caller('user-a'), 1)
    slot_a = (await _frame(conn_a, subcommand='open', token=control_a.control_id))['pipeId']
    record_a = control_a.open_pipes[slot_a][0]

    await ts.remove_task(control_a.key, reason='user')
    await _engine_releases()

    assert slot_a not in control_a.open_pipes
    assert session_end == [record_a.correlation_id]
    pipe_frames = [entry for entry in engine_log if entry['subcommand'] in ('cancel', 'close')]
    _assert_released(pipe_frames, record_a, slot_a)
    assert control_b.task.state.name == 'RUNNING'


@pytest.mark.asyncio
async def test_open_racing_with_remove_task_releases_engine_slot(catalog, engines, engine_log, session_end):
    """An open() answered after remove_task() unregistered the control immediately cancels and closes its pipe."""
    ts = _server()
    control_a = await _start(ts, _pipeline(), token='hold-a')
    control_b = await _start(ts, _pipeline(), token='hold-b')
    assert control_a.task is control_b.task
    conn_a = _conn_as(ts, control_a, _caller('user-a'), 1)

    orig_send = control_a.task._send_data
    removed = False

    async def send_and_remove(frame, **kwargs):
        nonlocal removed
        result = await orig_send(frame, **kwargs)
        if not removed and (frame.get('arguments') or {}).get('subcommand') == 'open':
            removed = True
            await ts.remove_task(control_a.key, reason='user')
        return result

    control_a.task._send_data = send_and_remove
    with pytest.raises(TaskError) as exc_info:
        await _frame(conn_a, subcommand='open', token=control_a.control_id)
    assert exc_info.value.code == TaskError.STOPPED
    await _engine_releases()

    assert not control_a.open_pipes
    assert [entry['subcommand'] for entry in engine_log if entry['subcommand'] in ('cancel', 'close')] == [
        'cancel',
        'close',
    ]
    close_frames = [entry for entry in engine_log if entry['subcommand'] == 'close']
    assert close_frames and close_frames[-1].get('abort') is True
    assert control_b.task.state.name == 'RUNNING'


@pytest.mark.asyncio
async def test_data_frames_stamp_resolved_rung_and_version(catalog, engines, results_log):
    """open, close, and process responses stamp resolved rung, team, and version (preserving open's version on close)."""
    ts = _server()
    deployment = DeploymentRef(org_id='org-1', team_id='=team/team-1', project_id='docBrain')
    control = await _start(ts, _pipeline(), user='', run_kind='deploy', owner_kind='team', deployment=deployment)
    control.version = 3
    conn = _conn_as(ts, control, _unattended('team-1'), 1)

    opened = await _frame(
        conn, subcommand='open', object={'name': 'x'}, mimeType='text/plain', token=control.control_id
    )
    assert opened['resolved'] == '@team'
    assert opened['team'] == 'team-1'
    assert opened['version'] == 3
    assert opened['controlId'] == control.control_id and opened['address'] == control.address

    # Even if the control repoints to version 4 while the pipe is open, close stamps version 3
    control.version = 4
    closed = await _frame(conn, **_attached('close', opened['pipeId'], '1.1.7'))
    assert closed['resolved'] == '@team'
    assert closed['team'] == 'team-1'
    assert closed['version'] == 3
    assert closed['controlId'] == control.control_id and closed['address'] == control.address

    processed = await _frame(
        conn, subcommand='process', object={'name': 'x'}, mimeType='text/plain', data=b'hi', token=control.control_id
    )
    assert processed['resolved'] == '@team'
    assert processed['team'] == 'team-1'
    assert processed['version'] == 4
    assert processed['controlId'] == control.control_id and processed['address'] == control.address


@pytest.mark.asyncio
@pytest.mark.parametrize('mode', ['exception', 'body_error'])
async def test_request_failing_after_control_stopped_mid_flight_reports_task_stopped(
    catalog, engines, monkeypatch, mode
):
    """Terminating a control mid-flight on a shared engine surfaces TASK_STOPPED instead of raw no_binding (R06-C04-02-b1)."""
    ts = _server()
    a = await _start(ts, _pipeline(), user='user-a')
    b = await _start(ts, _pipeline(project_id='docBrainCopy'), user='user-a')
    assert a.task is b.task
    conn = _conn_as(ts, b, _caller('user-a'), 1)

    async def fail_after_stop(self, request, **kwargs):
        if request.get('arguments', {}).get('subcommand') == 'release':
            return {'body': {}}
        await ts.stop_task(b.key)
        if mode == 'exception':
            raise RuntimeError('Exception: no_binding: this request names no binding the server knows')
        return {'body': {'error': 'Exception: no_binding: this request names no binding the server knows'}}

    monkeypatch.setattr(TaskEngine, '_send_data', fail_after_stop)
    with pytest.raises(TaskError) as err:
        await _frame(conn, subcommand='process', token=b.control_id, data=b'hi')
    assert err.value.code == TaskError.STOPPED
    assert 'no_binding' not in str(err.value)
    assert a.key in a.task.holds


@pytest.mark.asyncio
async def test_request_in_flight_when_its_connection_is_revoked_reports_the_revocation(catalog, engines, monkeypatch):
    """A control stopped mid-flight for a revoked connection answers the coded revocation, not TASK_STOPPED."""
    from ai.modules.task.task_server import CONST_CONNECTION_REVOKED_REASON

    ts = _server()
    a = await _start(ts, _pipeline(), user='user-a')
    b = await _start(ts, _pipeline(project_id='docBrainCopy'), user='user-a')
    assert a.task is b.task
    conn = _conn_as(ts, b, _caller('user-a'), 1)

    async def fail_after_revoke(self, request, **kwargs):
        if request.get('arguments', {}).get('subcommand') == 'release':
            return {'body': {}}
        await ts.stop_task(b.key, reason=CONST_CONNECTION_REVOKED_REASON)
        raise RuntimeError('Exception: no_binding: this request names no binding the server knows')

    monkeypatch.setattr(TaskEngine, '_send_data', fail_after_revoke)
    with pytest.raises(TaskError) as err:
        await _frame(conn, subcommand='process', token=b.control_id, data=b'hi')
    assert err.value.code == TaskError.ENGINE_UNAVAILABLE
    assert err.value.reason == CONST_CONNECTION_REVOKED_REASON
    assert 'no_binding' not in str(err.value)


@pytest.mark.asyncio
async def test_a_failed_close_records_the_error_in_status_and_output_without_leaking_on_shared(
    catalog, engines, monkeypatch
):
    """Failed close/process records on private status.errors + output, and on shared routes only to the owning control."""
    from rocketride import EVENT_TYPE

    from ai.modules.task.commands.cmd_data import record_object_error

    ts = _server()
    task_events = []
    server_events = []

    async def capture_task_event(event_type, key, event, *args, **kwargs):
        task_events.append((event_type, key, event))

    async def capture_server_event(event_type, event, *args, **kwargs):
        server_events.append((event_type, event))

    ts.broadcast_task_event = capture_task_event
    ts.broadcast_server_event = capture_server_event

    # A private engine: engines are shared unless the run asks for its own (#4551)
    control = await _start(ts, _pipeline(), args=['--isolated'])
    conn = _conn_as(ts, control, _caller('user-a'), 1)

    mode = {'kind': 'close_err'}

    async def send_data(self, data, *, stream=False, on_send=None):
        frame_written(on_send)
        sub = data['arguments']['subcommand']
        if sub == 'open':
            return {'body': {'pipeId': 1, 'traceId': '1.1.7'}}
        if sub == 'close':
            if mode['kind'] == 'cancelled':
                raise TaskError(TaskError.CANCELLED, 'Request cancelled')
            return {'body': {'name': 'doc', 'error': {'message': '1 validation error for Doc'}, 'traceId': '1.1.7'}}
        if sub == 'process':
            if mode['kind'] == 'process_exc':
                raise RuntimeError('node failed in process')
            return {'body': {'name': 'doc', 'error': {'message': 'process object error'}, 'traceId': '1.1.99'}}
        return {'body': {}}

    monkeypatch.setattr(TaskEngine, '_send_data', send_data)

    # 1. Private engine close with error body: status.errors + live output event delivered to control
    slot = await _opened(ts, conn)
    await _frame(conn, **_attached('close', slot, '1.1.7'))
    assert control.stats.failedCount == 1
    assert any('1 validation error for Doc' in e for e in control.task._status.errors)
    assert control.task._status_updated is True
    assert any(
        ev_type == EVENT_TYPE.OUTPUT
        and key == control.key
        and '1 validation error for Doc' in (ev.get('body') or {}).get('output', '')
        for ev_type, key, ev in task_events
    )
    assert not any(ev_type == EVENT_TYPE.OPS for ev_type, _ in server_events)

    # 2. TaskError(CANCELLED) on close is NOT recorded as a pipeline error
    task_events.clear()
    control.task._status.errors.clear()
    mode['kind'] = 'cancelled'
    slot_c = await _opened(ts, conn)
    with pytest.raises(TaskError):
        await _frame(conn, **_attached('close', slot_c, '1.1.7'))
    assert control.task._status.errors == []
    assert not any(ev_type == EVENT_TYPE.OUTPUT for ev_type, _, _ in task_events)

    # 3. subcommand='process' plain RuntimeError records on private status + output
    task_events.clear()
    mode['kind'] = 'process_exc'
    with pytest.raises(RuntimeError, match='node failed in process'):
        await _frame(conn, subcommand='process', token=control.control_id, data=b'x')
    assert any('node failed in process' in e for e in control.task._status.errors)
    assert any(
        ev_type == EVENT_TYPE.OUTPUT and 'node failed in process' in (ev.get('body') or {}).get('output', '')
        for ev_type, _, ev in task_events
    )

    # 4. Shared engine real _forward_task_event/_route isolation with two controls:
    #    never writes _status.errors, delivers ONLY to failing control (not other holder, not OPS),
    #    and prefers claimed trace even if engine returns a different traceId ('1.1.99')
    other = await _start(ts, _pipeline(), user='user-b')
    control.task.shared = True
    control.task._holds[other.key] = True
    other.task = control.task
    control.task._status.errors.clear()
    task_events.clear()
    server_events.clear()
    mode['kind'] = 'process_body_err'
    await _frame(conn, subcommand='process', token=control.control_id, data=b'x')
    assert control.task._status.errors == []
    outputs = [(key, ev) for ev_type, key, ev in task_events if ev_type == EVENT_TYPE.OUTPUT]
    assert len(outputs) == 1 and outputs[0][0] == control.key
    assert 'process object error' in (outputs[0][1].get('body') or {}).get('output', '')
    assert not any(ev_type == EVENT_TYPE.OPS for ev_type, _ in server_events)

    # 5. Unowned trace on shared engine emits nothing to OPS, and draining private engine does not mutate status.errors
    task_events.clear()
    server_events.clear()
    await record_object_error(ts, control, control.task, 'orphan error', '1.1.9999')
    assert task_events == [] and server_events == []

    control.task.shared = False
    control.task._status.errors.clear()
    control.task._status_updated = False
    monkeypatch.setattr(control.task, '_runs_here', lambda _k: False)
    await record_object_error(ts, control, control.task, 'draining error', '')
    assert control.task._status.errors == []
    assert control.task._status_updated is False
    assert server_events == []


def test_caller_stamp_mint_carries_pipeline_tool_order_for_tool_subcommand():
    """Tool frames carry the author's component order in _caller.toolOrder; non-tool frames do not."""
    control = SimpleNamespace(
        control_id='=control/1',
        global_key='gk-1',
        env_team='team-1',
        orgId='org-1',
        address='acme.p.chat_1',
        rung='spec',
        trace_level='none',
        parameters={},
        pipeline={'components': [{'id': 'chat_1'}, {'id': 'zz_db'}, {'id': 'aa_db'}]},
        caller_config=lambda: [],
    )
    info = _caller('user-a')

    standalone = caller_stamp.mint(info, control, correlation_id='c1', subcommand='tool', pipe_id=None)
    attached = caller_stamp.mint(info, control, correlation_id='c2', subcommand='tool', pipe_id=7)
    opened = caller_stamp.mint(info, control, correlation_id='c3', subcommand='open', pipe_id=None)

    assert standalone['toolOrder'] == ['chat_1', 'zz_db', 'aa_db']
    assert attached['toolOrder'] == ['chat_1', 'zz_db', 'aa_db']
    assert 'toolOrder' not in opened


def test_caller_stamp_mint_translates_tool_order_for_shared_engine():
    """Under C.23 engine sharing, toolOrder translates author ids to the held engine's ids in author order."""
    from ai.modules.task.engine_key import IndexMap
    from ai.modules.task.task_control import TaskControl

    # Engine was started with ids [chat_1, db_1, db_2] in canonical stack order
    engine = SimpleNamespace(index_map=IndexMap(['chat_1', 'db_1', 'db_2'], stacked=3, engine_indexes=True))
    # Sibling control wrote [chat_1, zz_db, aa_db] whose canonical stack puts aa_db at 1 (db_1) and zz_db at 2 (db_2)
    control = TaskControl(
        control_id='=control/2',
        global_key='gk-2',
        env_team='team-1',
        orgId='org-1',
        address='acme.p2.chat_1',
        rung='spec',
        trace_level='none',
        pipeline={'components': [{'id': 'chat_1'}, {'id': 'zz_db'}, {'id': 'aa_db'}]},
        task=engine,
    )
    control.index_cache = IndexMap(['chat_1', 'aa_db', 'zz_db'], stacked=3, engine_indexes=True)
    info = _caller('user-a')

    stamped = caller_stamp.mint(info, control, correlation_id='c1', subcommand='tool', pipe_id=None)

    assert stamped['toolOrder'] == ['chat_1', 'db_2', 'db_1']


@pytest.mark.asyncio
async def test_protocol_1_pipe_opened_by_address_routes_followup_frames_and_clears_on_close(
    catalog, engines, engine_log
):
    """Protocol-1 SDKs keep sending the address after open; map (address, pipeId) -> controlId until close."""
    ts = _server()
    first = await _start(ts, _pipeline(project_id='p1'))
    second = await _start(ts, _pipeline(project_id='p2'))
    assert first.control_id != second.control_id
    addr = first.address

    conn = _data_conn(ts, first)
    conn._protocol = 1
    conn._legacy_pipe_controls = {}
    conn.get_control = MethodType(TaskConn.get_control, conn)
    conn.get_token_slot = MethodType(TaskConn.get_token_slot, conn)
    ts.resolve_target = AsyncMock(return_value=Resolution(None, first, None, False))

    slot = await _opened(ts, conn, token=addr)
    assert (addr, slot) in conn._legacy_pipe_controls

    # Even if the address later resolves to a different control, follow-up frames stay pinned to the original one
    ts.resolve_target = AsyncMock(return_value=Resolution(None, second, None, False))
    await _frame(conn, subcommand='write', token=addr, pipeId=slot, data=b'hi')
    assert engine_log[-1]['_caller']['controlId'] == first.control_id

    # Unhashable pipeId is rejected via get_control rather than raising TypeError
    with pytest.raises(PermissionError, match='control id'):
        await _frame(conn, subcommand='write', token=addr, pipeId=[], data=b'bad')

    await _frame(conn, subcommand='close', token=addr, pipeId=slot)
    assert (addr, slot) not in conn._legacy_pipe_controls
    assert slot not in first.open_pipes

    # After close, a stale write by address is refused
    with pytest.raises(PermissionError, match='control id'):
        await _frame(conn, subcommand='write', token=addr, pipeId=slot, data=b'late')


@pytest.mark.asyncio
async def test_protocol_1_pipe_mapping_clears_on_session_end(catalog, engines, engine_log):
    """Ending a session (closing its pipes) clears protocol-1 address->controlId bindings."""
    ts = _server()
    control = await _start(ts, _pipeline())
    conn = _data_conn(ts, control)
    conn._protocol = 1
    conn._legacy_pipe_controls = {}
    conn.get_control = MethodType(TaskConn.get_control, conn)
    conn.get_token_slot = MethodType(TaskConn.get_token_slot, conn)
    ts.resolve_target = AsyncMock(return_value=Resolution(None, control, None, False))

    slot = await _opened(ts, conn, token=control.address)
    assert (control.address, slot) in conn._legacy_pipe_controls

    DataCommands._close_session_pipes(conn)
    assert conn._legacy_pipe_controls == {}


@pytest.mark.asyncio
async def test_protocol_2_pipe_opened_by_address_still_rejects_address_on_write(catalog, engines, engine_log):
    """Protocol-2 connections must send the returned controlId on follow-up frames."""
    ts = _server()
    control = await _start(ts, _pipeline())
    conn = _data_conn(ts, control)
    conn._protocol = 2
    conn._legacy_pipe_controls = {}
    conn.get_control = MethodType(TaskConn.get_control, conn)
    conn.get_token_slot = MethodType(TaskConn.get_token_slot, conn)
    ts.resolve_target = AsyncMock(return_value=Resolution(None, control, None, False))

    slot = await _opened(ts, conn, token=control.address)
    with pytest.raises(PermissionError, match='control id'):
        await _frame(conn, subcommand='write', token=control.address, pipeId=slot, data=b'hi')


@pytest.mark.asyncio
async def test_protocol_1_ambiguous_slot_across_controls_is_refused_and_restart_close_keeps_mapping(
    catalog, engines, monkeypatch
):
    """Concurrent same-slot opens on two controls refuse ambiguity; closing one engine's pipe keeps a second engine's mapping."""
    from ai.modules.task.task_control import OpenPipe
    from ai.modules.task import caller_stamp

    async def send(self, request, *, on_send=None):
        frame_written(on_send)
        if request['arguments'].get('subcommand') == 'open':
            return {'body': {'pipeId': 0, 'traceId': f'1.{id(self)}.1'}}
        return {'body': {'ok': True}}

    monkeypatch.setattr(TaskEngine, '_send_data', send)
    monkeypatch.setattr(TaskEngine, 'wait_for_running', AsyncMock())

    ts = _server()
    first = await _start(ts, _pipeline(project_id='p1'))
    second = await _start(ts, _pipeline(project_id='p2'))
    assert first.control_id != second.control_id
    addr = first.address

    conn = _data_conn(ts, first)
    conn._protocol = 1
    conn._legacy_pipe_controls = {}
    conn.get_control = MethodType(TaskConn.get_control, conn)
    conn.get_token_slot = MethodType(TaskConn.get_token_slot, conn)

    ts.resolve_target = AsyncMock(return_value=Resolution(None, first, None, False))
    assert await _opened(ts, conn, token=addr) == 0

    # Second control opens the same slot under the same address -> ambiguous, never silently overwrites first
    ts.resolve_target = AsyncMock(return_value=Resolution(None, second, None, False))
    assert await _opened(ts, conn, token=addr) == 0
    with pytest.raises(PermissionError, match='2 controls'):
        await _frame(conn, subcommand='write', token=addr, pipeId=0, data=b'x')

    # Closing second by controlId removes its address alias immediately so reusing slot 0 on second
    # by controlId does not collide with a later address-open on first
    await _frame(conn, subcommand='close', token=second.control_id, pipeId=0)
    assert conn._legacy_pipe_controls.get((addr, 0)) == [first.control_id]
    await _frame(conn, subcommand='write', token=addr, pipeId=0, data=b'ok')

    # Re-open slot 0 on second by controlId; addr still resolves unambiguously to first
    assert await _opened(ts, conn, token=second.control_id) == 0
    await _frame(conn, subcommand='write', token=addr, pipeId=0, data=b'still-first')
    await _frame(conn, subcommand='close', token=second.control_id, pipeId=0)

    # Simulate a second engine holding slot 0 on first (post-restart): closing the first engine's pipe keeps mapping
    caller = caller_stamp.caller_identity(conn._account_info)
    other_engine = second.task
    first.open_pipes[0].append(OpenPipe(engine=other_engine, trace_id='2.1.1', correlation_id='c2', opener=caller))
    trace0 = first.open_pipes[0][0].trace_id
    await _frame(conn, subcommand='close', token=addr, pipeId=0, traceId=trace0)
    assert conn._legacy_pipe_controls.get((addr, 0)) == [first.control_id]


@pytest.mark.asyncio
async def test_protocol_1_address_frame_is_refused_when_one_of_two_same_slot_controls_ended(
    catalog, engines, monkeypatch
):
    """An address frame never follows the surviving pipe once a sibling control ends server-side."""
    sent: List[Any] = []

    async def send(self, request, *, on_send=None):
        frame_written(on_send)
        sent.append((self, request['arguments'].get('subcommand')))
        if request['arguments'].get('subcommand') == 'open':
            return {'body': {'pipeId': 0, 'traceId': f'1.{id(self)}.1'}}
        return {'body': {'ok': True}}

    monkeypatch.setattr(TaskEngine, '_send_data', send)
    monkeypatch.setattr(TaskEngine, 'wait_for_running', AsyncMock())

    ts = _server()
    first = await _start(ts, _pipeline(project_id='p1'))
    second = await _start(ts, _pipeline(project_id='p2'))
    addr = first.address
    second_engine = second.task

    conn = _data_conn(ts, first)
    conn._protocol = 1
    conn._legacy_pipe_controls = {}
    conn.get_control = MethodType(TaskConn.get_control, conn)
    conn.get_token_slot = MethodType(TaskConn.get_token_slot, conn)

    ts.resolve_target = AsyncMock(return_value=Resolution(None, first, None, False))
    assert await _opened(ts, conn, token=addr) == 0
    ts.resolve_target = AsyncMock(return_value=Resolution(None, second, None, False))
    assert await _opened(ts, conn, token=addr) == 0

    # The first control ends on the server side, not through this caller's close
    await ts.stop_task(first.key)
    assert not conn._has_open_pipe(first.control_id, 0, caller_stamp.caller_identity(conn._account_info))
    assert conn._has_open_pipe(second.control_id, 0, caller_stamp.caller_identity(conn._account_info))

    sent.clear()
    for subcommand in ('write', 'close'):
        with pytest.raises(PermissionError, match='send the controlId returned by open'):
            await _frame(conn, subcommand=subcommand, token=addr, pipeId=0, data=b'meant-for-first')
    assert [s for engine, s in sent if engine is second_engine] == []
    assert conn._legacy_pipe_controls.get((addr, 0)) == [first.control_id, second.control_id]

    # The survivor stays reachable by the controlId its open returned; closing it
    # that way drops it from the list, and the ended control is no longer offered
    await _frame(conn, subcommand='write', token=second.control_id, pipeId=0, data=b'by-id')
    await _frame(conn, subcommand='close', token=second.control_id, pipeId=0)
    assert [s for engine, s in sent if engine is second_engine] == ['write', 'close']
    assert conn._legacy_pipe_controls.get((addr, 0)) == [first.control_id]


@pytest.mark.asyncio
async def test_protocol_1_revoked_control_preserves_coded_unavailable_after_removal(catalog, engines, monkeypatch):
    """After revocation removes a protocol-1 address-opened control, follow-up frames still get TASK_ENGINE_UNAVAILABLE."""
    from ai.modules.task.types import TaskError, TaskPermissionDenied

    async def send(self, request, *, on_send=None):
        frame_written(on_send)
        if request['arguments'].get('subcommand') == 'open':
            return {'body': {'pipeId': 0, 'traceId': '1.1.1'}}
        return {'body': {'ok': True}}

    monkeypatch.setattr(TaskEngine, '_send_data', send)
    monkeypatch.setattr(TaskEngine, 'wait_for_running', AsyncMock())

    ts = _server()
    control = await _start(ts, _pipeline())
    addr = control.address

    conn = _data_conn(ts, control)
    conn._protocol = 1
    conn._legacy_pipe_controls = {}
    conn.get_control = MethodType(TaskConn.get_control, conn)
    conn.get_token_slot = MethodType(TaskConn.get_token_slot, conn)
    ts.resolve_target = AsyncMock(return_value=Resolution(None, control, None, False))

    assert await _opened(ts, conn, token=addr) == 0

    ts._note_connection_revoked(control)
    ts._task_control.pop(control.key, None)

    for payload in (b'after-revoke-1', b'after-revoke-2'):
        with pytest.raises(TaskError) as exc:
            await _frame(conn, subcommand='write', token=addr, pipeId=0, data=payload)
        assert exc.value.code == TaskError.ENGINE_UNAVAILABLE
        assert exc.value.reason == 'connection revoked'
    assert conn._legacy_pipe_controls.get((addr, 0)) == [control.control_id]

    # Foreign caller on the retained alias is still denied rather than told about the owner's revocation
    conn._account_info = AccountInfo(userId='stranger')
    with pytest.raises(TaskPermissionDenied):
        await _frame(conn, subcommand='write', token=addr, pipeId=0, data=b'foreign')

    # Once the revocation snapshot expires, the stale alias is dropped
    ts._connection_revoked_controls.pop(control.control_id, None)
    conn._account_info = AccountInfo(userId='user-a')
    with pytest.raises(PermissionError):
        await _frame(conn, subcommand='write', token=addr, pipeId=0, data=b'after-expiry')
    assert (addr, 0) not in conn._legacy_pipe_controls


@pytest.mark.asyncio
@pytest.mark.parametrize('subcommand', ['process', 'open', 'tool', 'write', 'close', 'cancel'])
async def test_rrext_process_rejects_retired_pipe_id_on_protocol_2(catalog, engines, results_log, subcommand):
    """Protocol 1 renames pipe_id to pipeId in legacy_wire.decode; a bare pipe_id reaching on_rrext_process is refused."""
    from ai.modules.task.types import TaskError

    ts = _server()
    control = await _start(ts, _pipeline())
    conn = _conn_as(ts, control, _caller('user-a'), 1)

    with pytest.raises(TaskError) as raised:
        await _frame(conn, subcommand=subcommand, pipe_id=99)
    assert raised.value.code == TaskError.INVALID_ARGUMENT
    assert raised.value.field == 'pipe_id'
    assert 'pipeId' in str(raised.value)
    assert results_log == []
    assert control.open_pipes == {}
