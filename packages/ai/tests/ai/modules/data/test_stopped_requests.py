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
What an engine does with the requests of a run that was stopped while the engine goes on for others.

The server sends the run's release with ``cancel`` (``DataConn._release``). Every request of the run ends, wherever it
is: waiting for its slot, taking its pipe, idle between frames, working, closing. Nothing of it starts afterwards, its
slot is free when its last work returns, and no request of another run is touched.
"""

import asyncio
import threading
from unittest.mock import MagicMock

import pytest

from ai.common.stopped_requests import STOPPED_TRACES
from ai.modules.data import data_conn
from ai.modules.data.data_conn import RequestCancelled, UnlistedRequest

from .test_data_conn import _hold_a_slot, _make_process_conn, _make_text_conn, _process_arguments

pytestmark = pytest.mark.asyncio

STOPPED, OTHER = 'control-stopped', 'control-other'


async def _until(condition, what, turns=200):
    """Let the event loop run until ``condition`` holds: a count of its turns, never a time."""
    for _ in range(turns):
        if condition():
            return
        await asyncio.sleep(0)
    raise AssertionError(f'never happened: {what}')


async def _settle():
    """Let the event loop run everything it can run now: what a stop set off on it has happened after this."""
    for _ in range(50):
        await asyncio.sleep(0)


#: Every event a thread of a test waits on; each is set when its test ends, whatever happened
_HELD = []


def _held_event():
    held = threading.Event()
    _HELD.append(held)
    return held


@pytest.fixture(autouse=True)
async def _let_go():
    """Let every held thread go before the event loop closes, which waits for its worker threads."""
    yield
    while _HELD:
        _HELD.pop().set()


@pytest.fixture
def released(monkeypatch):
    """The controls whose node globals were released; the marks of stopped requests are this test's own."""
    calls = []
    monkeypatch.setattr(data_conn, 'releaseGlobals', lambda control_id, global_key: calls.append(control_id))
    STOPPED_TRACES.clear()
    yield calls
    STOPPED_TRACES.clear()


async def _stop(conn, control_id=STOPPED, **how):
    return await conn._release({}, {'controlId': control_id, **({'cancel': True} if not how else how)})


def _caller(control_id=STOPPED, trace=31):
    return {'userId': 'u1', 'controlId': control_id, 'traceLevel': 'none', 'traceId': trace, 'correlationId': 'c' * 32}


# ---------------------------------------------------------------------------
# A pipe that is open
# ---------------------------------------------------------------------------


def _open_pipe(monkeypatch, control_id=STOPPED):
    """One open text pipe of ``control_id`` that holds a slot, and what its put-back shows."""
    conn, conn_pipe = _make_text_conn(monkeypatch)
    _hold_a_slot(conn, conn_pipe)
    conn_pipe.caller, conn_pipe.trace_id, conn_pipe.hold_started = _caller(control_id), 31, 1.0
    monkeypatch.setitem(data_conn._TRACE_BINDINGS, 31, 'b')
    failed = []
    monkeypatch.setattr(data_conn, 'monitorFailed', failed.append)
    return conn, conn_pipe, failed


async def test_an_open_pipe_of_the_stopped_run_is_cancelled_and_put_back(monkeypatch, released):
    """Nobody will close it: its slot would stay taken until the pipe is reaped idle."""
    conn, conn_pipe, failed = _open_pipe(monkeypatch)
    await conn._write({}, {'pipeId': 1, 'data': b'half of the '})

    assert await _stop(conn) == {'controlId': STOPPED, 'released': True}
    await conn_pipe.released_after_work
    assert not conn._pipe_sem.locked()

    conn_pipe.pipe.cancel.assert_called()
    conn_pipe.pipe.writeText.assert_not_called()
    conn._target.putPipe.assert_called_once_with(conn_pipe.pipe)
    assert conn._pipe_map == {} and conn._closing == {} and failed == [len(b'half of the ')]
    assert released == [STOPPED] and not STOPPED_TRACES


@pytest.mark.parametrize(
    ('control_id', 'how'),
    [
        (OTHER, {'cancel': True}),
        (STOPPED, {'cancel': False}),
        (STOPPED, {'cancel': 'yes'}),
        (STOPPED, {'globalKey': 'k'}),
    ],
    ids=['another run', 'a drain', 'not true', 'a changed configuration'],
)
async def test_a_release_that_is_no_stop_of_its_run_leaves_a_pipe_open(monkeypatch, released, control_id, how):
    """A run that only moved, changed or went idle finishes its requests, and so does every other run."""
    conn, conn_pipe, _ = _open_pipe(monkeypatch)
    await _stop(conn, control_id, **how)
    await _settle()
    conn_pipe.pipe.cancel.assert_not_called()
    assert conn._pipe_map == {1: conn_pipe} and not STOPPED_TRACES and released == [control_id]
    body = await conn._close({}, {'pipeId': 1})
    assert body['objectId'] == 'obj-1' and 'error' not in body


async def test_a_pipe_at_work_is_cancelled_at_once_and_put_back_when_the_work_returns(monkeypatch, released):
    """A node waits on a provider: nothing can end that wait, and nothing may run beside it."""
    conn, conn_pipe, _ = _open_pipe(monkeypatch)
    started, answers = _held_event(), _held_event()
    conn._write_sync = lambda *_: started.set() or answers.wait()
    writing = asyncio.ensure_future(conn._write({}, {'pipeId': 1, 'data': b'x'}))
    await asyncio.to_thread(started.wait)

    await _stop(conn)
    conn_pipe.pipe.cancel.assert_called_once_with()
    await _settle()
    conn._target.putPipe.assert_not_called()
    assert conn._pipe_sem.locked() and STOPPED_TRACES == {31}, 'no model is called for it meanwhile'

    answers.set()
    await asyncio.wait({writing})
    await conn_pipe.released_after_work
    assert not conn._pipe_sem.locked()
    conn._target.putPipe.assert_called_once_with(conn_pipe.pipe)
    assert not STOPPED_TRACES and conn._closing == {}


async def test_a_pipe_that_is_closing_is_cancelled_and_puts_itself_back_once(monkeypatch, released):
    conn, conn_pipe, _ = _open_pipe(monkeypatch)
    started, answers = _held_event(), _held_event()
    conn_pipe.pipe.writeText.side_effect = lambda text: started.set() or answers.wait()
    await conn._write({}, {'pipeId': 1, 'data': b'text'})
    closing = asyncio.ensure_future(conn._close({}, {'pipeId': 1}))
    await asyncio.to_thread(started.wait)

    await _stop(conn)
    conn_pipe.pipe.cancel.assert_called_once_with()
    assert conn_pipe.released_after_work is None
    answers.set()
    with pytest.raises(RequestCancelled):
        await closing
    conn._target.putPipe.assert_called_once_with(conn_pipe.pipe)
    assert not conn._pipe_sem.locked() and not STOPPED_TRACES


async def test_a_streamed_write_that_waits_for_an_earlier_frame_is_answered(monkeypatch, released):
    """It waits for a frame that will not come."""
    conn, conn_pipe, _ = _open_pipe(monkeypatch)
    writing = asyncio.ensure_future(conn._write({}, {'pipeId': 1, 'streamSeq': 1, 'data': b'second'}))
    await _settle()
    assert not writing.done()
    await _stop(conn)
    await _until(writing.done, 'the write is answered')
    with pytest.raises(RequestCancelled):
        await writing
    await conn_pipe.released_after_work
    assert not conn._pipe_sem.locked()


# ---------------------------------------------------------------------------
# A request no frame can name
# ---------------------------------------------------------------------------


class _Gate:
    """A place in a worker thread a test holds a request at."""

    def __init__(self):
        self.reached, self.go = _held_event(), _held_event()

    def __call__(self, *_, **__):
        self.reached.set()
        self.go.wait()

    async def wait(self):
        await asyncio.to_thread(self.reached.wait)


def _conn(monkeypatch):
    """A connection whose requests take one pipe, numbered 7, with the steps after an open recorded."""
    pipe = MagicMock(pipeId=7, traceId=31)
    pipe.pipeType.id, pipe.next = 'tool_1', None
    conn, target = _make_process_conn(monkeypatch, pipe)
    conn._emit_tool_trace = lambda *a, **k: None
    conn._record_hold = lambda started, size, trace_id=None: (
        data_conn._TRACE_BINDINGS.pop(trace_id, None),
        STOPPED_TRACES.discard(trace_id),
    )
    return conn, target, pipe


def _begin(conn, kind, control_id=STOPPED):
    """Start a request of ``kind``."""
    if kind == 'tool':
        return asyncio.ensure_future(
            conn._tool({}, {'tool': 'ask', 'nodeId': 'tool_1', 'input': {}, '_caller': _caller(control_id)})
        )
    frame = conn._open if kind == 'open' else conn._process
    return asyncio.ensure_future(frame({}, _process_arguments(_caller=_caller(control_id))))


KINDS = ['open', 'process', 'tool']


@pytest.mark.parametrize('kind', KINDS)
async def test_a_request_waiting_for_its_slot_gives_it_back_unused(monkeypatch, released, kind):
    conn, target, _ = _conn(monkeypatch)
    for _ in range(2):
        await conn._pipe_sem.acquire()
    stopped, other = _begin(conn, kind), _begin(conn, 'process', OTHER)
    await _until(lambda: len(conn._pipe_sem._waiters or ()) == 2, 'both wait for a slot')
    await _stop(conn)
    assert not stopped.done() and not target.getPipe.called

    conn._pipe_sem.release()
    with pytest.raises(RequestCancelled):
        await stopped
    # The slot went on to the next request, which ran; only the other one held back here is still out
    assert (await other)['objectId'] == 'obj-1'
    assert target.getPipe.call_count == 1 and conn._pipe_sem._value == 1 and not conn._unlisted


@pytest.mark.parametrize('kind', KINDS)
async def test_a_request_taking_its_pipe_is_cancelled_before_any_node_code(monkeypatch, released, kind):
    """The stop comes inside getPipe, where the request has no pipe to show yet."""
    conn, target, pipe = _conn(monkeypatch)
    gate, seen = _Gate(), []
    target.getPipe.side_effect = lambda *a, **k: gate() or pipe
    pipe.open.side_effect = lambda entry: seen.append(pipe.cancel.called)
    pipe.pyInstance.invoke = lambda param: seen.append('ran')
    request = _begin(conn, kind)
    await gate.wait()
    await _stop(conn)
    pipe.cancel.assert_not_called()
    gate.go.set()
    await asyncio.wait({request})
    pipe.cancel.assert_called()
    if kind == 'tool':
        assert request.exception() is not None and seen == [] and target.putPipe.call_count == 1
    else:
        assert seen == [True]
    if kind == 'open':
        assert isinstance(request.exception(), RequestCancelled)
    assert conn._pipe_map == {} and conn._pipe_sem._value == 2 and not conn._unlisted


@pytest.mark.parametrize('kind', ['open', 'process'])
async def test_a_request_whose_open_runs_is_cancelled_at_once_and_its_pipe_goes_back(monkeypatch, released, kind):
    conn, _, pipe = _conn(monkeypatch)
    gate = _Gate()
    pipe.open.side_effect = gate
    request = _begin(conn, kind)
    await gate.wait()
    await _stop(conn)
    pipe.cancel.assert_called_once_with()
    gate.go.set()
    await asyncio.wait({request})
    if kind == 'open':
        # The node code ended well, none the wiser: nobody would close the pipe, so the open does
        assert isinstance(request.exception(), RequestCancelled)
        assert conn.steps == [('fail', data_conn.STOPPED_TEXT), ('cleanup', True)]
    assert conn._pipe_map == {} and conn._open_by_correlation == {} and conn._pipe_sem._value == 2


async def test_an_open_that_is_listed_but_not_answered_yet_is_put_back_once(monkeypatch, released):
    """The worker thread has put the pipe in the map; the open's own code has not run on yet."""
    conn, _, pipe = _conn(monkeypatch)
    gate, log = _Gate(), conn.debug_message

    def say(message):
        if message.startswith('Successfully opened pipe'):
            gate()
        log(message)

    conn.debug_message = say
    request = _begin(conn, 'open')
    await gate.wait()
    assert 7 in conn._pipe_map
    await _stop(conn)
    gate.go.set()
    with pytest.raises(RequestCancelled):
        await request
    assert (
        conn.steps == [('fail', data_conn.STOPPED_TEXT), ('cleanup', True)]
        and conn._pipe_map == conn._closing == {}
        and conn._pipe_sem._value == 2
    )


async def test_a_one_frame_request_at_work_is_cancelled(monkeypatch, released):
    conn, _, pipe = _conn(monkeypatch)
    gate = _Gate()
    conn._write_sync = lambda *_: gate()
    request = _begin(conn, 'process')
    await gate.wait()
    await _stop(conn)
    pipe.cancel.assert_called_once_with()
    assert STOPPED_TRACES == {31}
    gate.go.set()
    await asyncio.wait({request})
    assert conn._pipe_sem._value == 2 and not conn._unlisted


async def test_a_borrowed_tool_call_tries_no_further_node(monkeypatch, released):
    conn, target, pipe = _conn(monkeypatch)
    gate, ran, second = _Gate(), [], MagicMock()
    second.pipeType.id, second.next = 'tool_2', None
    second.pyInstance.invoke = lambda param: ran.append('second')

    def not_mine(param):
        gate()
        raise data_conn.APERR(data_conn.Ec.PreventDefault, 'not mine')

    pipe.pyInstance.invoke, pipe.next = not_mine, second
    request = asyncio.ensure_future(conn._tool({}, {'tool': 'ask', 'input': {}, '_caller': _caller()}))
    await gate.wait()
    await _stop(conn)
    gate.go.set()
    await asyncio.wait({request})
    assert request.exception() is not None and ran == []
    target.putPipe.assert_called_once_with(pipe)
    assert conn._pipe_sem._value == 2 and not STOPPED_TRACES


@pytest.mark.parametrize('kind', ['process', 'tool', 'open'])
async def test_a_pipe_that_went_back_is_not_cancelled(monkeypatch, released, kind):
    """Another run's request may have it already."""
    conn, target, pipe = _conn(monkeypatch)
    gate = _Gate()
    if kind == 'process':
        conn._cleanup_pipe = lambda conn_pipe: gate()
    else:
        target.putPipe.side_effect = gate
    if kind == 'open':
        pipe.open.side_effect = ValueError('the node refused it')
    pipe.pyInstance.invoke = lambda param: setattr(param, 'output', 'done')
    request = _begin(conn, kind)
    await gate.wait()
    await _stop(conn)
    pipe.cancel.assert_not_called()
    gate.go.set()
    await asyncio.wait({request})
    assert not STOPPED_TRACES and not conn._unlisted


async def test_another_runs_requests_are_left_alone(monkeypatch, released):
    conn, _, pipe = _conn(monkeypatch)
    gate = _Gate()
    conn._write_sync = lambda *_: gate()
    request = _begin(conn, 'process', OTHER)
    await gate.wait()
    await _stop(conn)
    gate.go.set()
    assert (await request)['objectId'] == 'obj-1'
    pipe.cancel.assert_not_called()


async def test_a_request_that_names_no_control_is_no_runs(monkeypatch, released):
    """A frame with no caller, or one whose control is no text, is left alone by every stop."""
    for caller in (None, {}, {'controlId': 7}):
        assert UnlistedRequest(caller).control_id == ''
    with pytest.raises(ValueError):
        await _stop(_conn(monkeypatch)[0], '')


async def test_the_mark_of_a_tree_that_closed_meanwhile_is_not_kept(monkeypatch, released):
    """Its hold was booked on a worker thread as the stop came: nothing would drop the mark later."""
    pipe = MagicMock()
    assert data_conn._cancel_stopped(pipe, 4242) is pipe.cancel.return_value
    assert not STOPPED_TRACES
    monkeypatch.setitem(data_conn._TRACE_BINDINGS, 4242, 'b')
    data_conn._cancel_stopped(pipe, 4242)
    assert STOPPED_TRACES == {4242}
    conn = _make_text_conn(monkeypatch)[0]
    conn._record_hold(1.0, 0, 4242)
    assert not STOPPED_TRACES


async def test_the_requests_end_before_the_runs_node_globals_do(monkeypatch):
    """A node a cancelled request is still in would find its global gone."""
    conn, conn_pipe, _ = _open_pipe(monkeypatch)
    order = []
    conn_pipe.pipe.cancel.side_effect = lambda: order.append('cancel') or True
    monkeypatch.setattr(data_conn, 'releaseGlobals', lambda *_: order.append('globals'))
    await _stop(conn)
    assert order[0] == 'cancel' and order.count('globals') == 1
