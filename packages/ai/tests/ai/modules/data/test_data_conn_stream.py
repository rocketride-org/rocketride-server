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
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""
Streamed writes on the task's side of a pipe (``DataConn``).

A pipe's data may arrive as frames that name their place in the pipe's
stream (``streamSeq``): ``rrext_write_stream`` events, which nothing answers,
and acknowledged ``write`` requests. These cases hold what the task does with
them:

* frames are written in stream order whatever order they arrive in, and an
  acknowledged write is answered only once every frame before it is written;
* a frame sent twice fails the stream, and every waiting write gets that error;
* a frame that never arrives fails the waiting write after one
  ``STREAM_GAP_SECONDS``;
* the last frame of one streamed write says so (``streamEnd``): a lane that
  takes one value per write gets its value then, in its place among the pipe's
  other writes;
* a close finishes only a whole stream: a frame missing, or a streamed write
  that never ended, fails the close;
* a close waits for a write, or a tool call, still running on its pipe, and a
  frame that arrives for a pipe already closed is refused;
* a cancel answers the waiting writes with the request's own code;
* what a pipe keeps is bounded: the frames not yet written, and a value being
  put together.
"""

from __future__ import annotations

import asyncio
import threading
from unittest.mock import MagicMock

import pytest

from ai.modules.data import data_conn
from ai.modules.data.data_conn import DataConn, DataConnPipe, RequestCancelled


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_stream_conn(monkeypatch, lane='raw'):
    """
    Build a DataConn holding one open pipe (id 1) on ``lane``.

    Args:
        monkeypatch: pytest fixture, used to silence the monitoring hooks and
            to hand the json lane its value as it parsed it.
        lane: The pipe's lane.

    Returns:
        The DataConn and its DataConnPipe.
    """
    monkeypatch.setattr(data_conn, 'monitorCompleted', lambda size: None)
    monkeypatch.setattr(data_conn, 'monitorFailed', lambda size: None)
    # The engine's JSON wrapper is left out: writeJson gets the parsed value itself
    monkeypatch.setattr(data_conn, 'IJson', lambda value: value)

    conn = DataConn.__new__(DataConn)
    conn._server = MagicMock()
    conn._server._target = MagicMock()
    conn.debug_message = MagicMock()
    conn._open_by_correlation = {}
    conn._closing = {}
    conn._unlisted = set()
    conn.build_response = MagicMock(side_effect=lambda request, body=None: body)
    entry = MagicMock(objectId='obj-1', objectFailed=False)
    entry.response.toDict = MagicMock(return_value={})
    pipe = MagicMock()
    pipe.cancel.return_value = True
    conn_pipe = DataConnPipe(
        pipe_id=1, pipe=pipe, mime_type='application/octet-stream', lane=lane, is_open=True, entry=entry
    )
    conn._pipe_map = {1: conn_pipe}
    return conn, conn_pipe


def _event(conn, seq, data, **more):
    """Deliver one ``rrext_write_stream`` event to the task, as the server forwards it."""
    conn._stream_frame({'pipeId': 1, 'streamSeq': seq, 'data': data, **more})


def _ack(conn, seq, data, **more):
    """Start one acknowledged write of the stream; the task it runs on answers when the frame is written."""
    return asyncio.ensure_future(conn._write({}, {'pipeId': 1, 'streamSeq': seq, 'data': data, **more}))


def _raw_written(conn_pipe):
    """The data the raw lane received, in the order it was written."""
    return [call.args[0] for call in conn_pipe.pipe.writeTagData.call_args_list]


async def _settle():
    """Let the loop run what is ready: the stream's writer, and the worker thread it hands off to."""
    for _ in range(20):
        await asyncio.sleep(0.005)


# ---------------------------------------------------------------------------
# Order and acknowledgement
# ---------------------------------------------------------------------------


async def test_frames_that_arrive_out_of_order_are_written_in_stream_order(monkeypatch):
    """The server forwards frames as it gets them; the task writes them by their place in the stream."""
    conn, conn_pipe = _make_stream_conn(monkeypatch)

    _event(conn, 2, b'c')
    _event(conn, 1, b'b')
    await _settle()
    assert _raw_written(conn_pipe) == [], 'nothing is written ahead of the frame that is missing'

    _event(conn, 0, b'a')
    await _ack(conn, 3, memoryview(b'd'), streamEnd=True)

    assert _raw_written(conn_pipe) == [b'a', b'b', b'c', b'd']
    assert conn_pipe.stream_next == 4 and conn_pipe.stream_pending == {} and conn_pipe.stream_pending_bytes == 0


async def test_an_acknowledged_write_is_answered_only_after_every_frame_before_it(monkeypatch):
    """The acknowledgement is the sender's word that everything up to it reached the pipeline."""
    conn, conn_pipe = _make_stream_conn(monkeypatch)

    ack = _ack(conn, 1, b'b', streamEnd=True)
    await _settle()
    assert not ack.done(), 'frame 0 has not arrived: the write waits'
    assert _raw_written(conn_pipe) == []

    _event(conn, 0, b'a')
    await ack

    assert _raw_written(conn_pipe) == [b'a', b'b']


async def test_frames_that_arrive_while_others_are_written_go_in_one_hand_off(monkeypatch):
    """Frames faster than the pipeline cost one worker-thread hand-off for the run, not one each."""
    conn, conn_pipe = _make_stream_conn(monkeypatch)
    first_started, release = threading.Event(), threading.Event()

    def slow_first(data):
        """The pipeline takes the first frame slowly; the rest arrive meanwhile."""
        if data == b'a':
            first_started.set()
            release.wait(5)

    conn_pipe.pipe.writeTagData.side_effect = slow_first
    hand_offs = []
    real = conn._stream_write_sync
    monkeypatch.setattr(
        conn, '_stream_write_sync', lambda pipe, frames: (hand_offs.append(len(frames)), real(pipe, frames))
    )

    _event(conn, 0, b'a')
    await asyncio.to_thread(first_started.wait, 5)
    _event(conn, 1, b'b')
    _event(conn, 2, b'c')
    ack = _ack(conn, 3, b'd', streamEnd=True)
    await asyncio.sleep(0)
    release.set()
    await ack

    assert _raw_written(conn_pipe) == [b'a', b'b', b'c', b'd']
    assert hand_offs == [1, 3]


# ---------------------------------------------------------------------------
# Failures
# ---------------------------------------------------------------------------


async def test_a_frame_sent_twice_fails_the_stream_and_every_waiting_write(monkeypatch):
    """A place already taken is refused, and the refusal is the stream's failure for everyone waiting on it."""
    conn, conn_pipe = _make_stream_conn(monkeypatch)

    waiting = _ack(conn, 3, b'd')
    _event(conn, 2, b'c')
    await asyncio.sleep(0)
    _event(conn, 2, b'c again')

    with pytest.raises(ValueError, match='stream frame 2 was sent twice'):
        await waiting
    # Everything kept is dropped, and a frame after the failure is answered with it
    assert conn_pipe.stream_pending == {} and conn_pipe.stream_pending_bytes == 0
    with pytest.raises(ValueError, match='stream frame 2 was sent twice'):
        await _ack(conn, 4, b'e')
    assert _raw_written(conn_pipe) == []


async def test_a_frame_that_never_arrives_fails_the_waiting_write_after_one_gap(monkeypatch):
    """The first wait already measures the missing frame: the write fails after one STREAM_GAP_SECONDS, not two."""
    conn, conn_pipe = _make_stream_conn(monkeypatch)
    monkeypatch.setattr(data_conn, 'STREAM_GAP_SECONDS', 0.01)
    waits = []
    real_wait = asyncio.wait

    async def counted(futures, timeout=None):
        """asyncio.wait as the stream's write calls it, counted."""
        waits.append(timeout)
        return await real_wait(futures, timeout=timeout)

    monkeypatch.setattr(data_conn.asyncio, 'wait', counted)

    with pytest.raises(ValueError, match='the stream is incomplete: frame 0 never arrived'):
        await conn._write({}, {'pipeId': 1, 'streamSeq': 1, 'data': b'b'})

    assert waits == [0.01]
    assert conn_pipe.stream_pending == {}


async def test_a_frame_that_arrives_within_the_gap_keeps_the_stream_going(monkeypatch):
    """A whole wait with no progress fails the stream; progress during the wait restarts the measure."""
    conn, conn_pipe = _make_stream_conn(monkeypatch)
    monkeypatch.setattr(data_conn, 'STREAM_GAP_SECONDS', 0.05)

    ack = _ack(conn, 2, b'c', streamEnd=True)
    await asyncio.sleep(0.02)
    _event(conn, 0, b'a')  # progress: frame 1 is the one awaited now
    await asyncio.sleep(0.04)
    assert not ack.done(), 'the first wait ended on a stream that had moved'
    _event(conn, 1, b'b')
    await ack

    assert _raw_written(conn_pipe) == [b'a', b'b', b'c']


async def test_a_stream_that_fails_while_a_value_is_put_together_writes_no_part_of_it(monkeypatch):
    """A value is written whole or not at all: a failure during its assembly never leaves its last frames as the value.

    The frames ``1`` and ``2`` are one JSON value, 12. A duplicate arrives
    after the worker kept the first frame. Emptying the kept frames from the
    event loop then let the worker go on and write ``2`` alone.
    """
    conn, conn_pipe = _make_stream_conn(monkeypatch, lane='json')
    kept_first, release = threading.Event(), threading.Event()

    class Held(list):
        """The value's frames; the worker stops after keeping the first one."""

        def append(self, data):
            super().append(data)
            if len(self) == 1:
                kept_first.set()
                release.wait(5)

    conn_pipe.stream_held = Held()

    # Both frames are in before the writer runs, so one worker takes them as one run
    ack = _ack(conn, 1, b'2', streamEnd=True)
    await asyncio.sleep(0)
    _event(conn, 0, b'1')
    await asyncio.to_thread(kept_first.wait, 5)
    _event(conn, 0, b'1 again')
    release.set()

    with pytest.raises(ValueError, match='stream frame 0 was sent twice'):
        await ack
    conn_pipe.pipe.writeJson.assert_not_called()
    assert conn_pipe.stream_held == [] and conn_pipe.stream_held_bytes == 0


async def test_the_first_failure_stays_the_streams_when_a_write_fails_after_it(monkeypatch):
    """A frame refused while others are being written is the stream's failure; the write's own error does not replace it."""
    conn, conn_pipe = _make_stream_conn(monkeypatch)
    started, release = threading.Event(), threading.Event()

    def failing(data):
        """The pipeline fails the frame, after a duplicate of it was refused."""
        started.set()
        release.wait(5)
        raise RuntimeError('node blew up')

    conn_pipe.pipe.writeTagData.side_effect = failing

    ack = _ack(conn, 0, b'a')
    await asyncio.to_thread(started.wait, 5)
    _event(conn, 0, b'a again')
    release.set()

    with pytest.raises(ValueError, match='stream frame 0 was sent twice'):
        await ack
    assert isinstance(conn_pipe.stream_error, ValueError)


async def test_a_cancel_during_a_stream_answers_the_waiting_writes_with_the_requests_code(monkeypatch):
    """A stream ends with its request: the writes waiting on a frame are answered now, not left for a close."""
    conn, conn_pipe = _make_stream_conn(monkeypatch)

    waiting = _ack(conn, 1, b'b')
    await asyncio.sleep(0)
    await conn._cancel({}, {'pipeId': 1})

    with pytest.raises(RequestCancelled):
        await waiting
    # And a frame after the cancel is refused before it is kept
    with pytest.raises(RequestCancelled):
        await conn._write({}, {'pipeId': 1, 'streamSeq': 2, 'data': b'c'})
    assert _raw_written(conn_pipe) == []


def test_an_event_that_names_no_place_or_no_open_pipe_is_dropped(monkeypatch):
    """Nothing answers an event: one that cannot be taken is dropped with a debug line and fails nothing."""
    conn, conn_pipe = _make_stream_conn(monkeypatch)
    conn_pipe.correlation_id = 'mine'

    conn._stream_frame(None)  # no body at all: nothing to say about it
    for body in (
        {'pipeId': 2, 'streamSeq': 0, 'data': b'a'},  # a pipe that is not open
        {'pipeId': 1, 'streamSeq': -1, 'data': b'a'},  # no place in a stream
        {'pipeId': 1, 'streamSeq': True, 'data': b'a'},  # a boolean is not a place
        {'pipeId': 1, 'streamSeq': 0, 'data': b'a', '_caller': {'correlationId': 'other'}},  # another request's
    ):
        conn._stream_frame(body)

    assert conn_pipe.stream_error is None and conn_pipe.stream_pending == {}
    assert conn.debug_message.call_count == 4


# ---------------------------------------------------------------------------
# One streamed write is one write
# ---------------------------------------------------------------------------


async def test_a_streamed_json_value_is_written_once_when_its_last_frame_is_in(monkeypatch):
    """A lane that takes one value per write gets the frames as one value, at the frame that ends the write."""
    conn, conn_pipe = _make_stream_conn(monkeypatch, lane='json')

    _event(conn, 0, b'{"name": ')
    _event(conn, 1, b'"stream')
    await _settle()
    conn_pipe.pipe.writeJson.assert_not_called()

    await _ack(conn, 2, b'ed"}', streamEnd=True)

    conn_pipe.pipe.writeJson.assert_called_once_with({'name': 'streamed'})
    assert conn_pipe.stream_held == [] and conn_pipe.stream_held_bytes == 0 and not conn_pipe.stream_open


@pytest.mark.parametrize('together', [True, False])
async def test_an_empty_last_frame_ends_the_write_and_is_no_data(monkeypatch, together):
    """A sender that learns of the end after its last piece ends the write with an empty frame: no lane gets an empty write."""
    conn, conn_pipe = _make_stream_conn(monkeypatch)
    if together:
        # The end is there first, so the piece and the end go to the lane in one hand-off
        end = _ack(conn, 1, b'', streamEnd=True)
        await _settle()
        _event(conn, 0, b'a')
        await end
    else:
        await _ack(conn, 0, b'a')
        await _ack(conn, 1, b'', streamEnd=True)
    assert _raw_written(conn_pipe) == [b'a'] and not conn_pipe.stream_open

    # An empty write that is a whole write by itself still reaches the lane, as an ordinary one does
    await _ack(conn, 2, b'', streamEnd=True)
    assert _raw_written(conn_pipe) == [b'a', b'']

    # An empty frame that ends nothing is written as it came, and the next streamed write has its own end:
    # here both are ready before the first frame is, so all of it goes to the lane in one hand-off
    acks = [_ack(conn, 4, b''), _ack(conn, 5, b'', streamEnd=True), _ack(conn, 6, b'', streamEnd=True)]
    await _settle()
    _event(conn, 3, b'b')
    await asyncio.gather(*acks)
    assert _raw_written(conn_pipe) == [b'a', b'', b'b', b'', b'']

    # A lane of values gets the value at that frame
    conn, conn_pipe = _make_stream_conn(monkeypatch, lane='json')
    _event(conn, 0, b'{"a"')
    _event(conn, 1, b': 1}')
    await _ack(conn, 2, b'', streamEnd=True)
    conn_pipe.pipe.writeJson.assert_called_once_with({'a': 1})


async def test_two_streamed_values_are_two_writes_and_an_ordinary_write_keeps_its_place(monkeypatch):
    """Streamed 1, ordinary 2, streamed 3 reach the lane as 1, 2, 3: never joined, never out of order."""
    conn, conn_pipe = _make_stream_conn(monkeypatch, lane='json')

    _event(conn, 0, b'[1')
    await _ack(conn, 1, b']', streamEnd=True)
    await conn._write({}, {'pipeId': 1, 'data': b'[2]'})
    _event(conn, 2, b'[')
    await _ack(conn, 3, b'3]', streamEnd=True)

    assert [call.args[0] for call in conn_pipe.pipe.writeJson.call_args_list] == [[1], [2], [3]]


async def test_a_streamed_text_goes_to_the_text_lane_frame_by_frame_and_closes_as_one_text(monkeypatch):
    """The text lane puts its own writes together: streamed frames and ordinary writes arrive as one text, in order."""
    conn, conn_pipe = _make_stream_conn(monkeypatch, lane='text')

    _event(conn, 0, 'Приве'.encode('utf-8')[:-1])  # cut inside a character
    await _ack(conn, 1, 'Приве'.encode('utf-8')[-1:] + 'т, '.encode('utf-8'), streamEnd=True)
    await conn._write({}, {'pipeId': 1, 'data': 'мир'.encode('utf-8')})
    assert conn_pipe.stream_held == [], 'the text lane holds its own body'
    await conn._close({}, {'pipeId': 1})

    conn_pipe.pipe.writeText.assert_called_once_with('Привет, мир')


# ---------------------------------------------------------------------------
# The close
# ---------------------------------------------------------------------------


async def test_a_close_writes_what_is_in_order_and_finishes_a_whole_stream(monkeypatch):
    """A close that arrives while the last frames are still being written waits for them."""
    conn, conn_pipe = _make_stream_conn(monkeypatch)

    _event(conn, 0, b'a')
    ack = _ack(conn, 1, b'b', streamEnd=True)
    await asyncio.sleep(0)
    body = await conn._close({}, {'pipeId': 1})
    await ack

    assert _raw_written(conn_pipe) == [b'a', b'b']
    assert body['objectId'] == 'obj-1' and 'error' not in body
    conn_pipe.pipe.writeTagEndObject.assert_called_once()


async def test_a_close_with_a_frame_missing_fails_and_commits_nothing(monkeypatch):
    """The frames after the missing one are still waiting: the close fails before the object reaches the pipeline's close."""
    conn, conn_pipe = _make_stream_conn(monkeypatch)

    entry = conn_pipe.entry

    _event(conn, 0, b'a')
    waiting = _ack(conn, 2, b'c', streamEnd=True)
    await _settle()

    with pytest.raises(ValueError, match='the stream is incomplete: frame 1 never arrived'):
        await conn._close({}, {'pipeId': 1})
    with pytest.raises(ValueError, match='frame 1 never arrived'):
        await waiting

    # No END framing: the object is failed, never finished on part of its data
    conn_pipe.pipe.writeTagEndObject.assert_not_called()
    entry.completionCode.assert_called()
    assert 1 not in conn._pipe_map and 1 not in conn._closing


async def test_a_close_on_a_streamed_write_that_never_ended_fails_and_commits_nothing(monkeypatch):
    """A sender that stopped part-way (its task cancelled, its close racing its cancel) sent no last frame: the prefix is not the object."""
    conn, conn_pipe = _make_stream_conn(monkeypatch)
    entry = conn_pipe.entry

    _event(conn, 0, b'a')
    await _ack(conn, 1, b'b')  # a window's acknowledged write, not the last frame

    with pytest.raises(ValueError, match='the frame that ends it never arrived'):
        await conn._close({}, {'pipeId': 1})

    assert _raw_written(conn_pipe) == [b'a', b'b']
    conn_pipe.pipe.writeTagEndObject.assert_not_called()
    entry.completionCode.assert_called()


async def test_a_cancelled_stream_closes_with_the_requests_code_not_the_streams_error(monkeypatch):
    """A cancel decides the close: the stream's own failure is not what the close answers."""
    conn, conn_pipe = _make_stream_conn(monkeypatch)

    _event(conn, 0, b'a')
    await _settle()
    await conn._cancel({}, {'pipeId': 1})

    with pytest.raises(RequestCancelled):
        await conn._close({}, {'pipeId': 1})


async def test_a_close_waits_for_an_ordinary_write_still_running_on_the_pipe(monkeypatch):
    """A write runs on a worker thread: the close gives the object to the engine only once that thread is done with it."""
    conn, conn_pipe = _make_stream_conn(monkeypatch)
    started, release = threading.Event(), threading.Event()
    order = []

    def slow(data):
        """The pipeline takes the write slowly; the close arrives meanwhile."""
        started.set()
        release.wait(5)
        order.append('written')

    conn_pipe.pipe.writeTagData.side_effect = slow
    conn_pipe.pipe.writeTagEndObject.side_effect = lambda: order.append('ended')
    conn_pipe.pipe.close.side_effect = lambda: order.append('closed')

    writing = asyncio.ensure_future(conn._write({}, {'pipeId': 1, 'data': b'a'}))
    await asyncio.to_thread(started.wait, 5)
    closing = asyncio.ensure_future(conn._close({}, {'pipeId': 1}))
    await _settle()
    assert order == [], 'the close reached the engine while the write was still running'
    assert not closing.done()

    release.set()
    await writing
    body = await closing

    assert order == ['written', 'ended', 'closed']
    assert body['objectId'] == 'obj-1' and 'error' not in body


async def test_a_close_waits_for_a_write_that_fails_and_still_closes_the_pipe(monkeypatch):
    """The wait is for the write to end, not to succeed: its error is the write's answer, and the close goes on."""
    conn, conn_pipe = _make_stream_conn(monkeypatch)
    started, release = threading.Event(), threading.Event()
    order = []

    def failing(data):
        """The pipeline fails the write, after the close arrived."""
        started.set()
        release.wait(5)
        order.append('failed')
        raise RuntimeError('node blew up')

    conn_pipe.pipe.writeTagData.side_effect = failing
    conn_pipe.pipe.close.side_effect = lambda: order.append('closed')

    writing = asyncio.ensure_future(conn._write({}, {'pipeId': 1, 'data': b'a'}))
    await asyncio.to_thread(started.wait, 5)
    closing = asyncio.ensure_future(conn._close({}, {'pipeId': 1}))
    await _settle()
    assert order == [], 'the close reached the engine while the write was still running'

    release.set()
    with pytest.raises(RuntimeError, match='node blew up'):
        await writing
    await closing

    assert order == ['failed', 'closed']
    assert 1 not in conn._closing


async def test_a_close_waits_for_a_tool_call_still_running_on_the_pipe(monkeypatch):
    """A tool call on the caller's pipe is work on that pipe too: the close waits for it as for a write."""
    conn, conn_pipe = _make_stream_conn(monkeypatch)
    started, release = threading.Event(), threading.Event()
    order = []

    def slow_tool(call, pipe, caller, unlisted):
        """The tool takes its time; the close arrives meanwhile."""
        started.set()
        release.wait(5)
        order.append('tool')
        return 'done', 21

    monkeypatch.setattr(conn, '_tool_call', slow_tool)
    conn_pipe.pipe.close.side_effect = lambda: order.append('closed')

    calling = asyncio.ensure_future(conn._tool({}, {'tool': 'ask', 'pipeId': 1}))
    await asyncio.to_thread(started.wait, 5)
    closing = asyncio.ensure_future(conn._close({}, {'pipeId': 1}))
    await _settle()
    assert order == [], 'the close reached the engine while the tool call was still running'

    release.set()
    assert await calling == {'result': 'done', 'traceId': 21}
    await closing

    assert order == ['tool', 'closed']


async def test_a_cancel_ends_the_write_a_close_is_waiting_for(monkeypatch):
    """A cancel reaches the pipe while its close waits for the write, and decides the close."""
    conn, conn_pipe = _make_stream_conn(monkeypatch)
    started = threading.Event()
    cancelled = threading.Event()
    order = []

    def until_cancelled(data):
        """A node's work, which stops when the request is cancelled."""
        started.set()
        cancelled.wait(5)
        order.append('stopped')
        raise RuntimeError('stopped')

    conn_pipe.pipe.writeTagData.side_effect = until_cancelled
    conn_pipe.pipe.cancel.side_effect = lambda: cancelled.set() or True
    conn_pipe.pipe.close.side_effect = lambda: order.append('closed')

    writing = asyncio.ensure_future(conn._write({}, {'pipeId': 1, 'data': b'a'}))
    await asyncio.to_thread(started.wait, 5)
    closing = asyncio.ensure_future(conn._close({}, {'pipeId': 1}))
    await _settle()
    assert order == [], 'the close reached the engine while the write was still running'

    await conn._cancel({}, {'pipeId': 1})

    with pytest.raises(RuntimeError, match='stopped'):
        await writing
    with pytest.raises(RequestCancelled):
        await closing
    assert order == ['stopped', 'closed']
    conn_pipe.pipe.writeTagEndObject.assert_not_called()


async def test_a_close_whose_write_never_returns_answers_at_its_deadline_and_the_write_frees_the_slot(monkeypatch):
    """The close answers an error at its deadline; the pipe goes back and the slot is freed once, when the write ends."""
    monkeypatch.setattr(data_conn, 'CONST_DATA_PIPE_TIMEOUT', 0.1)
    conn, conn_pipe = _make_stream_conn(monkeypatch)
    entry = conn_pipe.entry
    conn._pipe_sem = asyncio.Semaphore(1)
    await conn._pipe_sem.acquire()
    conn_pipe.semaphore_acquired = True
    started, release = threading.Event(), threading.Event()
    order = []

    def stuck(data):
        """A node's write that does not return until the test lets it."""
        started.set()
        release.wait(5)
        order.append('written')

    conn_pipe.pipe.writeTagData.side_effect = stuck
    conn_pipe.pipe.writeTagEndObject.side_effect = lambda: order.append('ended')
    conn_pipe.pipe.close.side_effect = lambda: order.append('closed')
    put_back = conn._server._target.putPipe
    put_back.side_effect = lambda pipe: order.append('put back')

    writing = asyncio.ensure_future(conn._write({}, {'pipeId': 1, 'data': b'a'}))
    await asyncio.to_thread(started.wait, 5)
    try:
        # The close answers at its deadline, with nothing run beside the write and the slot still held
        with pytest.raises(TimeoutError, match='did not finish'):
            await asyncio.wait_for(conn._close({}, {'pipeId': 1}), 3)
        await _settle()
        assert order == [], 'the close reached the engine while the write was still running'
        assert conn._pipe_sem._value == 0 and put_back.call_count == 0
        # The request is cancelled so a slow write stops at its next node, and a cancel frame still reaches it
        conn_pipe.pipe.cancel.assert_called()
        assert conn._closing[1] is conn_pipe
    finally:
        release.set()

    # The write ends: the pipe goes back failed, with no END framing, and the slot is released once
    await writing
    await _settle()
    assert order == ['written', 'put back']
    assert put_back.call_count == 1 and conn._pipe_sem._value == 1
    entry.completionCode.assert_called()
    assert conn_pipe.has_failed and 1 not in conn._closing


async def test_a_close_whose_streamed_frame_never_returns_answers_at_its_deadline(monkeypatch):
    """A streamed frame's worker is work on the pipe too: the close answers at its deadline, and the frame frees the slot."""
    monkeypatch.setattr(data_conn, 'CONST_DATA_PIPE_TIMEOUT', 0.1)
    conn, conn_pipe = _make_stream_conn(monkeypatch)
    conn._pipe_sem = asyncio.Semaphore(1)
    await conn._pipe_sem.acquire()
    conn_pipe.semaphore_acquired = True
    started, release = threading.Event(), threading.Event()
    order = []

    def stuck(data):
        """A node's write of a streamed frame that does not return until the test lets it."""
        started.set()
        release.wait(5)
        order.append('written')

    conn_pipe.pipe.writeTagData.side_effect = stuck
    conn_pipe.pipe.writeTagEndObject.side_effect = lambda: order.append('ended')
    put_back = conn._server._target.putPipe
    put_back.side_effect = lambda pipe: order.append('put back')

    _event(conn, 0, b'a')
    await asyncio.to_thread(started.wait, 5)
    try:
        # The close answers at its deadline, with nothing run beside the frame's worker and the slot still held
        with pytest.raises(TimeoutError, match='did not finish'):
            await asyncio.wait_for(conn._close({}, {'pipeId': 1}), 3)
        await _settle()
        assert order == [], 'the close reached the engine while a streamed frame was still being written'
        assert conn._pipe_sem._value == 0 and put_back.call_count == 0
    finally:
        release.set()

    # The frame's worker ends: the pipe goes back failed, with no END framing, and the slot is released once
    await _settle()
    assert order == ['written', 'put back']
    assert put_back.call_count == 1 and conn._pipe_sem._value == 1


async def test_a_close_that_timed_out_puts_the_pipe_back_only_once_a_streamed_frame_has_ended_too(monkeypatch):
    """A tool call and a streamed frame run on one pipe: the pipe goes back when both have ended, not when the tool has."""
    monkeypatch.setattr(data_conn, 'CONST_DATA_PIPE_TIMEOUT', 0.1)
    conn, conn_pipe = _make_stream_conn(monkeypatch)
    conn._pipe_sem = asyncio.Semaphore(1)
    await conn._pipe_sem.acquire()
    conn_pipe.semaphore_acquired = True
    frame_started, frame_release = threading.Event(), threading.Event()
    tool_started, tool_release = threading.Event(), threading.Event()
    order = []

    def stuck_frame(data):
        """A node's write of a streamed frame that outlives the tool call."""
        frame_started.set()
        frame_release.wait(5)
        order.append('frame written')

    def slow_tool(call, pipe, caller, unlisted):
        """A tool call that outlives the close's deadline, then ends before the frame does."""
        tool_started.set()
        tool_release.wait(5)
        order.append('tool')
        return 'done', 21

    conn_pipe.pipe.writeTagData.side_effect = stuck_frame
    monkeypatch.setattr(conn, '_tool_call', slow_tool)
    put_back = conn._server._target.putPipe
    put_back.side_effect = lambda pipe: order.append('put back')

    # Both workers are inside the pipeline when the close arrives
    _event(conn, 0, b'a')
    await asyncio.to_thread(frame_started.wait, 5)
    calling = asyncio.ensure_future(conn._tool({}, {'tool': 'ask', 'pipeId': 1}))
    await asyncio.to_thread(tool_started.wait, 5)
    try:
        with pytest.raises(TimeoutError, match='did not finish'):
            await asyncio.wait_for(conn._close({}, {'pipeId': 1}), 3)

        # The tool call ends; the streamed frame is still being written, so nothing is put back yet
        tool_release.set()
        await asyncio.gather(calling, return_exceptions=True)
        await _settle()
        assert order == ['tool'], 'the pipe went back while a streamed frame was still being written'
        assert put_back.call_count == 0 and conn._pipe_sem._value == 0
        assert conn._closing[1] is conn_pipe
    finally:
        tool_release.set()
        frame_release.set()

    # The frame ends too: the pipe goes back, and the slot is released once
    await _settle()
    assert order == ['tool', 'frame written', 'put back']
    assert put_back.call_count == 1 and conn._pipe_sem._value == 1
    assert 1 not in conn._closing


async def test_a_tool_call_that_starts_after_a_close_timed_out_runs_no_tool(monkeypatch):
    """A tool call still queued when the close answers its deadline is the cancelled request's: its tool never runs."""
    monkeypatch.setattr(data_conn, 'CONST_DATA_PIPE_TIMEOUT', 0.1)
    conn, conn_pipe = _make_stream_conn(monkeypatch)
    started, release = threading.Event(), threading.Event()

    def stuck(data):
        """A node's write that does not return until the test lets it, keeping the close waiting."""
        started.set()
        release.wait(5)

    conn_pipe.pipe.writeTagData.side_effect = stuck

    # The pipe's chain is one node that owns every tool
    node = conn_pipe.pipe
    node.next = None
    node.pipeType.id = 'agent'

    writing = asyncio.ensure_future(conn._write({}, {'pipeId': 1, 'data': b'a'}))
    await asyncio.to_thread(started.wait, 5)
    try:
        # The close answers at its deadline with the work still running
        with pytest.raises(TimeoutError, match='did not finish'):
            await asyncio.wait_for(conn._close({}, {'pipeId': 1}), 3)

        # The tool call the executor starts only now finds the request cancelled and invokes nothing
        call = data_conn.ToolCall(name='ask', node_id='', input={}, label='ask()')
        with pytest.raises(RequestCancelled):
            await asyncio.to_thread(conn._tool_exec, node, call, conn_pipe)
        node.pyInstance.invoke.assert_not_called()
    finally:
        release.set()
    await writing
    await _settle()


async def test_a_frame_for_a_pipe_already_closed_is_refused_at_its_acknowledged_write(monkeypatch):
    """Nothing answers an event, so the refusal a sender gets is its next acknowledged write's: every streamed write ends on one."""
    conn, conn_pipe = _make_stream_conn(monkeypatch)

    await conn._close({}, {'pipeId': 1})
    conn.debug_message.reset_mock()

    # The frames of a write whose close overtook it: the event is dropped with a debug line
    _event(conn, 0, b'a')
    assert conn_pipe.stream_pending == {}
    assert any('A stream frame was dropped' in str(call) for call in conn.debug_message.call_args_list)
    # and the write that ends the streamed write answers with an error
    with pytest.raises(ValueError, match='Write pipe with id 1 not found'):
        await conn._write({}, {'pipeId': 1, 'streamSeq': 1, 'data': b'b', 'streamEnd': True})
    assert _raw_written(conn_pipe) == []


# ---------------------------------------------------------------------------
# What a pipe keeps is bounded
# ---------------------------------------------------------------------------


async def test_frames_kept_ahead_of_a_missing_one_are_bounded(monkeypatch):
    """Frame 0 never comes and the rest keep coming: past the budget the stream is failed and what was kept is dropped."""
    conn, conn_pipe = _make_stream_conn(monkeypatch)
    monkeypatch.setattr(data_conn, 'STREAM_PENDING_MAX_BYTES', 10)

    _event(conn, 1, b'12345')
    _event(conn, 2, memoryview(b'67890'))
    assert conn_pipe.stream_pending_bytes == 10 and conn_pipe.stream_error is None

    _event(conn, 3, b'x')

    assert isinstance(conn_pipe.stream_error, ValueError)
    assert 'keeps more than 10 bytes' in str(conn_pipe.stream_error)
    assert conn_pipe.stream_pending == {} and conn_pipe.stream_pending_bytes == 0
    # Nothing more is kept, and the next acknowledged write learns why
    _event(conn, 4, b'more')
    assert conn_pipe.stream_pending == {}
    with pytest.raises(ValueError, match='keeps more than 10 bytes'):
        await conn._write({}, {'pipeId': 1, 'streamSeq': 5, 'data': b'z'})
    assert _raw_written(conn_pipe) == []


async def test_frames_that_are_written_leave_the_budget(monkeypatch):
    """The budget counts what is kept, not what the stream carried: a stream far larger than it goes through."""
    conn, conn_pipe = _make_stream_conn(monkeypatch)
    monkeypatch.setattr(data_conn, 'STREAM_PENDING_MAX_BYTES', 10)

    for seq in range(6):
        await _ack(conn, seq, b'12345678', streamEnd=seq == 5)

    assert len(_raw_written(conn_pipe)) == 6 and conn_pipe.stream_pending_bytes == 0


async def test_a_streamed_value_is_bounded_by_what_one_write_may_carry(monkeypatch):
    """A value lane keeps the frames until the last: past the size one unstreamed write may be, the stream fails."""
    conn, conn_pipe = _make_stream_conn(monkeypatch, lane='json')
    monkeypatch.setattr(data_conn, 'STREAM_VALUE_MAX_BYTES', 8)

    _event(conn, 0, b'"12345')
    with pytest.raises(ValueError, match='a streamed value is larger than the 8 bytes'):
        await conn._write({}, {'pipeId': 1, 'streamSeq': 1, 'data': b'6789"', 'streamEnd': True})

    conn_pipe.pipe.writeJson.assert_not_called()
    assert conn_pipe.stream_held == [] and conn_pipe.stream_held_bytes == 0
