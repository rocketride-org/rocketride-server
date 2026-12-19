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
A stream frame at the server's connection (``TaskConn._on_write_stream``).

A frame of a pipe's stream arrives as an ``rrext_write_stream`` event. It is
dispatched as the write it is, an ``rrext_process`` request with the
subcommand ``write_stream``, so every check a data frame gets applies to it.
Nothing answers an event: a frame that is refused is dropped with a debug
line, and nothing is sent back.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

from rocketride.core.constants import STREAM_EVENT

from ai.modules.task import task_conn
from ai.modules.task.task_conn import TaskConn

from .test_task_conn import _make_conn


def _frame(seq=3, data=b'frame'):
    """One ``rrext_write_stream`` event as a client sends it: its fields in the body."""
    return {
        'type': 'event',
        'seq': 12,
        'event': STREAM_EVENT,
        'body': {'token': 'ctl-1', 'pipeId': 7, 'traceId': '1.2.9', 'streamSeq': seq, 'data': memoryview(data)},
    }


async def test_a_stream_frame_is_dispatched_as_the_write_it_is():
    """The event becomes an ``rrext_process`` request with ``write_stream``: the handler every data frame runs through."""
    conn = _make_conn(account_info=SimpleNamespace(endpoints=None))
    conn.on_rrext_process = AsyncMock(return_value={'type': 'response', 'success': True})
    message = _frame()

    await TaskConn.on_receive(conn, message)

    (request,), _ = conn.on_rrext_process.await_args
    assert request['type'] == 'request' and request['command'] == 'rrext_process' and request['seq'] == 12
    assert request['arguments'] == {**message['body'], 'subcommand': 'write_stream'}
    # The data goes on as the view it arrived as, never copied here
    assert request['arguments']['data'] is message['body']['data']
    # Nothing answers an event
    conn._transport.send.assert_not_awaited()
    conn.debug_message.assert_not_called()


async def test_a_stream_frame_is_dropped_while_the_session_changes():
    """A replacing auth is ending the previous session: nothing runs under the old identity, a frame included."""
    conn = _make_conn(account_info=SimpleNamespace(endpoints=None))
    conn.on_rrext_process = AsyncMock()
    conn._session_transition = True

    await conn._on_write_stream(_frame())

    conn.on_rrext_process.assert_not_awaited()
    conn._transport.send.assert_not_awaited()
    assert 'Session is changing' in conn.debug_message.call_args.args[0]


async def test_a_stream_frame_is_dropped_for_a_scoped_key_that_may_not_send_data(monkeypatch):
    """What refuses a request before its handler runs refuses the frame too: an endpoints-scoped key's allow-list."""
    monkeypatch.setattr(task_conn, 'SCOPED_KEY_COMMANDS', frozenset({'auth', 'rrext_ping'}))
    conn = _make_conn(account_info=SimpleNamespace(endpoints=['acme.docBrain']))
    conn.on_rrext_process = AsyncMock()

    await conn._on_write_stream(_frame())

    conn.on_rrext_process.assert_not_awaited()
    conn._transport.send.assert_not_awaited()
    assert 'not permitted' in conn.debug_message.call_args.args[0]


async def test_a_scoped_key_that_may_send_data_streams_like_any_other():
    """``rrext_process`` is on the scoped allow-list, so a scoped key's frame reaches the handler."""
    conn = _make_conn(account_info=SimpleNamespace(endpoints=['acme.docBrain']))
    conn.on_rrext_process = AsyncMock(return_value={'type': 'response', 'success': True})

    await conn._on_write_stream(_frame())

    conn.on_rrext_process.assert_awaited_once()
    conn.debug_message.assert_not_called()


async def test_a_frame_the_handler_refuses_is_dropped_and_nothing_is_sent_back():
    """A pipe another caller opened, a pipe that has ended: the handler's refusal ends at a debug line."""
    conn = _make_conn(account_info=SimpleNamespace(endpoints=None))
    conn.on_rrext_process = AsyncMock(side_effect=PermissionError('Pipe 7 is not open on your control'))

    await conn._on_write_stream(_frame())

    conn._transport.send.assert_not_awaited()
    assert 'Pipe 7 is not open on your control' in conn.debug_message.call_args.args[0]


async def test_a_frame_with_no_body_is_dispatched_with_nothing_and_refused_by_the_handler():
    """A malformed event names no pipe: it reaches the handler as an empty frame, whose refusal is dropped like any other."""
    conn = _make_conn(account_info=SimpleNamespace(endpoints=None))
    conn.on_rrext_process = AsyncMock(side_effect=ValueError('A write_stream frame names the pipeId of an open pipe'))

    await conn._on_write_stream({'type': 'event', 'seq': 1, 'event': STREAM_EVENT})

    (request,), _ = conn.on_rrext_process.await_args
    assert request['arguments'] == {'subcommand': 'write_stream'}
    conn._transport.send.assert_not_awaited()
