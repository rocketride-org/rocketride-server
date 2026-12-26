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
``DataPipe.write_streamed()``: the buffer as ``rrext_write_stream`` events with an
acknowledged ``write`` every ``STREAM_WINDOW`` events, each frame naming its place
(``streamSeq``) and the last one saying the streamed write ends with it
(``streamEnd``); a stream that fails cancels the pipe's request. And ``send()``,
which streams to a server that names the feature and writes once to any other.

The cases mirror the TypeScript SDK's (``pipe-stream.test.ts``).
"""

import asyncio

import pytest

from rocketride.core import constants
from rocketride.core.constants import FEATURE_STREAM, STREAM_EVENT
from rocketride.core.exceptions import PipeException
from rocketride.mixins.data import DataMixin

CONTROL_ID = '=control/' + '1234abcd' * 4

# Small frames and a small window: the pattern is the same at any size
CHUNK = 4
WINDOW = 3


class StreamTransport:
    """Record every frame in the order sent; answer the open, and every other request from ``answer``."""

    def __init__(self, answer=None):
        self.client = None
        self.sent = []
        self._answer = answer or (lambda message: ('ok', {}))

    def bind(self, **handlers):
        self.handlers = handlers

    def is_connected(self):
        return True

    async def send(self, message):
        self.sent.append(message)
        # Nothing answers an event
        if message.get('type') != 'request':
            return
        if message['arguments'].get('subcommand') == 'open':
            kind, payload = 'ok', {'pipeId': 7, 'traceId': '1.2.9', 'controlId': CONTROL_ID}
        else:
            answered = self._answer(message)
            if answered is None:
                return  # never answered: the request stays in flight
            kind, payload = answered
        response = {'type': 'response', 'request_seq': message['seq'], 'success': kind == 'ok'}
        if kind == 'ok':
            response['body'] = payload
        else:
            response['message'] = payload
        await self.client.on_receive(response)


@pytest.fixture
def small_frames(monkeypatch):
    """Frames of four bytes, three events to a window: the stream's settings are read at each call."""
    monkeypatch.setattr(constants, 'STREAM_CHUNK', CHUNK)
    monkeypatch.setattr(constants, 'STREAM_WINDOW', WINDOW)


def _make_pipe(answer=None, features=()):
    """A pipe on a client whose transport records the frames; the client and the transport beside it."""
    transport = StreamTransport(answer)
    client = DataMixin(module='TEST', transport=transport)
    transport.client = client
    client._connect_result = {'serverFeatures': list(features)}
    pipe = DataMixin.DataPipe(client, token='@Production/acme.docBrain', mime_type='application/octet-stream')
    return pipe, client, transport


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def _fields(frame):
    """The fields of a frame, wherever it carries them: a request's arguments, an event's body."""
    return frame['body'] if frame['type'] == 'event' else frame['arguments']


def _requests(transport):
    """The subcommands of the requests sent, in order."""
    return [frame['arguments']['subcommand'] for frame in transport.sent if frame['type'] == 'request']


def test_a_window_of_events_then_an_acknowledged_write_and_the_last_frame_ends_the_write(small_frames):
    """Events, except the frame after each full window and the last; every frame names its place and its binding."""
    pipe, _client, transport = _make_pipe()
    # One whole window, its write, and two frames more: the last a write
    frames = WINDOW + 3
    buffer = bytes(range(1, CHUNK * (frames - 1) + 2 + 1))

    async def run():
        await pipe.open()
        await pipe.write_streamed(buffer)

    _run(run())
    # By place in the stream: an acknowledged write is sent on a task of its own, so the event
    # after it may reach the wire first, which is why every frame names its place
    stream = sorted(transport.sent[1:], key=lambda frame: _fields(frame)['streamSeq'])
    assert len(stream) == frames
    assert [_fields(frame)['streamSeq'] for frame in stream] == list(range(frames))
    # The last frame of the streamed write is the last one sent, whatever the order before it
    assert _fields(transport.sent[-1])['streamSeq'] == frames - 1
    for frame in stream:
        assert _fields(frame)['pipeId'] == 7 and _fields(frame)['traceId'] == '1.2.9'
        assert _fields(frame)['token'] == CONTROL_ID
    assert [frame['type'] for frame in stream] == [
        'request' if place in (WINDOW, frames - 1) else 'event' for place in range(frames)
    ]
    assert stream[0]['event'] == STREAM_EVENT
    assert stream[WINDOW]['arguments']['subcommand'] == 'write'
    # Only the last frame says the streamed write ends with it: a window's write does not
    assert [_fields(frame).get('streamEnd') is True for frame in stream] == [
        place == frames - 1 for place in range(frames)
    ]
    # The frames put together are the buffer, nothing lost or repeated
    assert b''.join(bytes(_fields(frame)['data']) for frame in stream) == buffer


def test_numbering_goes_on_where_the_pipes_last_streamed_write_ended(small_frames):
    """One pipe, one stream: a second streamed write continues the numbering, and each ends with its own last frame."""
    pipe, _client, transport = _make_pipe()

    async def run():
        await pipe.open()
        await pipe.write_streamed(b'12345')
        await pipe.write_streamed(b'678')

    _run(run())
    stream = transport.sent[1:]
    assert [_fields(frame)['streamSeq'] for frame in stream] == [0, 1, 2]
    assert [_fields(frame).get('streamEnd') is True for frame in stream] == [False, True, True]


def test_a_write_sent_in_parts_is_one_streamed_write_in_the_pipes_numbering():
    """Each part is acknowledged, names its place and its binding, and only the last one ends the write."""
    pipe, _client, transport = _make_pipe()

    async def run():
        with pytest.raises(RuntimeError, match='not opened'):
            await pipe._write_part(b'12', False)
        await pipe.open()
        await pipe.write_streamed(b'0')
        await pipe._write_part(b'12', False)
        await pipe._write_part(b'3', False)
        await pipe._write_part(b'', True)

    _run(run())
    parts = [frame['arguments'] for frame in transport.sent[2:]]
    assert _requests(transport) == ['open', 'write', 'write', 'write', 'write']
    assert [(part['streamSeq'], part['data'], part.get('streamEnd')) for part in parts] == [
        (1, b'12', None),
        (2, b'3', None),
        (3, b'', True),
    ]
    for part in parts:
        assert part['pipeId'] == 7 and part['traceId'] == '1.2.9' and part['token'] == CONTROL_ID


@pytest.mark.parametrize(('said', 'told'), [('not JSON', 'not JSON'), ('', 'Failed to write to a data pipe')])
def test_a_refused_part_raises_the_refusal(said, told):
    """The sender learns that its write failed, with the server's own message when there is one."""
    pipe, _client, _transport = _make_pipe(
        lambda message: ('error', said) if message['arguments']['subcommand'] == 'write' else ('ok', {})
    )

    async def run():
        await pipe.open()
        with pytest.raises(PipeException, match=told):
            await pipe._write_part(b'x', True)

    _run(run())


def test_a_part_takes_its_turn_among_the_pipes_writes():
    """A close called while a part is out is sent once that part is answered, as for any other write."""
    written, closing = asyncio.Event(), asyncio.Event()

    def answer(message):
        """The part is left unanswered; the close is answered."""
        if message['arguments']['subcommand'] == 'write':
            written.set()
            return None
        closing.set()
        return 'ok', {}

    pipe, client, transport = _make_pipe(answer)

    class _Lock(asyncio.Lock):
        """The pipe's write lock, saying when someone asks for it while it is held."""

        async def acquire(self):
            if self.locked():
                closing.set()
            return await super().acquire()

    async def run():
        await pipe.open()
        pipe._write_lock = _Lock()
        part = asyncio.ensure_future(pipe._write_part(b'x', True))
        await asyncio.wait_for(written.wait(), 5)
        close = asyncio.ensure_future(pipe.close())
        # The close either waits for the pipe's write lock, or (wrongly) goes out at once
        await asyncio.wait_for(closing.wait(), 5)
        assert _requests(transport) == ['open', 'write']
        await client.on_receive(
            {'type': 'response', 'request_seq': transport.sent[-1]['seq'], 'success': True, 'body': {}}
        )
        await asyncio.gather(part, close)

    _run(run())
    assert _requests(transport) == ['open', 'write', 'close']


def test_an_empty_buffer_is_one_frame_that_ends_the_write(small_frames):
    """Nothing to send is still one streamed write: one acknowledged, empty, last frame."""
    pipe, _client, transport = _make_pipe()

    async def run():
        await pipe.open()
        await pipe.write_streamed(b'')

    _run(run())
    (frame,) = transport.sent[1:]
    assert frame['type'] == 'request' and frame['arguments']['streamEnd'] is True
    assert bytes(frame['arguments']['data']) == b''


def test_a_refused_acknowledged_write_cancels_the_pipes_request_and_raises_the_refusal(small_frames):
    """What arrived is part of the object, not the object: the request is cancelled before the error is raised."""

    def answer(message):
        if message['arguments']['subcommand'] == 'write':
            return 'error', 'frame 3 never arrived'
        return 'ok', {}

    pipe, _client, transport = _make_pipe(answer)

    async def run():
        await pipe.open()
        with pytest.raises(PipeException, match='frame 3 never arrived'):
            await pipe.write_streamed(b'12345678')
        with pytest.raises(PipeException, match='frame 3 never arrived'):
            await pipe.write_streamed(b'9')
        # The pipe stays open for the close that releases it
        assert pipe.is_opened

    _run(run())
    # The pipe's request is cancelled once: the second failed write finds the cancel gone, and sends none
    assert _requests(transport) == ['open', 'write', 'cancel', 'write']


def test_a_streamed_write_that_fails_while_the_pipes_cancel_is_out_waits_for_that_cancel(small_frames):
    """A cancel() still out is joined: the failed write sends no second frame and raises once that cancel answers."""
    held = {}

    def answer(message):
        # The stream's write and the cancel stay out until the test answers them
        subcommand = message['arguments']['subcommand']
        if subcommand in ('write', 'cancel'):
            held[subcommand] = message
            return None
        return 'ok', {}

    pipe, client, transport = _make_pipe(answer)

    async def run():
        await pipe.open()
        writing = asyncio.ensure_future(pipe.write_streamed(b'123'))
        cancelling = asyncio.ensure_future(pipe.cancel())
        for _ in range(10):
            await asyncio.sleep(0)
        assert _requests(transport) == ['open', 'write', 'cancel']
        # The write is refused while the cancel is still out
        await client.on_receive(
            {
                'type': 'response',
                'request_seq': held['write']['seq'],
                'success': False,
                'message': 'frame 3 never arrived',
            }
        )
        for _ in range(10):
            await asyncio.sleep(0)
        assert not writing.done(), 'the write raised before the cancel that is out answered'
        await client.on_receive({'type': 'response', 'request_seq': held['cancel']['seq'], 'success': True, 'body': {}})
        for _ in range(10):
            await asyncio.sleep(0)
        assert writing.done() and cancelling.done()
        with pytest.raises(PipeException, match='frame 3 never arrived'):
            writing.result()

    _run(run())
    assert _requests(transport) == ['open', 'write', 'cancel']


@pytest.mark.parametrize('features', [['process'], []], ids=['one request', 'pipe'])
def test_a_cancelled_call_leaves_nothing_pending_once_the_cancel_bound_runs_out(monkeypatch, features):
    """The server answers neither the request nor the cancel: at the bound nothing of the call stays pending."""
    monkeypatch.setattr(constants, 'CANCEL_ANSWER_MS', 20)

    def answer(message):
        # Only the close that releases the pipe is answered; the request and the cancel never are
        if message['arguments']['subcommand'] == 'close':
            return 'error', 'Pipe 7: the request was cancelled'
        return None

    _pipe, client, transport = _make_pipe(answer, features=features)

    async def run():
        signal = asyncio.Event()
        sending = asyncio.ensure_future(client.send(CONTROL_ID, b'12', signal=signal))
        for _ in range(10):
            await asyncio.sleep(0)
        signal.set()
        with pytest.raises(PipeException, match='did not confirm the cancel'):
            await asyncio.wait_for(sending, timeout=2)
        for _ in range(20):
            await asyncio.sleep(0)
        return dict(client._pending_requests)

    assert _run(run()) == {}
    expected = ['process', 'cancel'] if features else ['open', 'write', 'cancel', 'close']
    assert _requests(transport) == expected


def test_a_refused_streamed_write_raises_once_its_cancel_has_answered(small_frames):
    """The write sends one cancel and waits for that cancel's answer, then raises its own error."""

    def answer(message):
        # The cancel's answer is held until the test gives it; the refused write is answered
        if message['arguments']['subcommand'] == 'cancel':
            return None
        return 'error', 'frame 3 never arrived'

    pipe, client, transport = _make_pipe(answer)

    async def run():
        await pipe.open()
        writing = asyncio.ensure_future(pipe.write_streamed(b'12345678'))
        for _ in range(10):
            await asyncio.sleep(0)
        assert not writing.done(), 'the write raised before its cancel answered'
        cancel = transport.sent[-1]
        await client.on_receive({'type': 'response', 'request_seq': cancel['seq'], 'success': True, 'body': {}})
        for _ in range(10):
            await asyncio.sleep(0)
        assert writing.done()
        with pytest.raises(PipeException, match='frame 3 never arrived'):
            writing.result()

    _run(run())
    assert _requests(transport) == ['open', 'write', 'cancel']


class CancelLandsTransport(StreamTransport):
    """
    Hold a stream's acknowledged writes. A cancel lands, failing them ``TASK_CANCELLED``, and is then answered.

    The close then answers as a cancelled pipe's does.
    """

    def __init__(self):
        super().__init__()
        self.held = []

    async def _cancelled(self, message):
        """Answer one request as a request of a cancelled pipe."""
        await self.client.on_receive(
            {
                'type': 'response',
                'request_seq': message['seq'],
                'success': False,
                'code': 'TASK_CANCELLED',
                'message': 'Pipe 7: the request was cancelled',
            }
        )

    async def send(self, message):
        subcommand = message['arguments'].get('subcommand') if message.get('type') == 'request' else None
        if subcommand == 'write':
            self.sent.append(message)
            self.held.append(message)
            return
        if subcommand == 'cancel':
            self.sent.append(message)
            # Landed: the writes in flight fail, and the cancel is answered
            held, self.held = self.held, []
            for write in held:
                await self._cancelled(write)
            await self.client.on_receive(
                {'type': 'response', 'request_seq': message['seq'], 'success': True, 'body': {}}
            )
            return
        if subcommand == 'close':
            self.sent.append(message)
            await self._cancelled(message)
            return
        await super().send(message)


def test_a_streamed_write_after_the_pipes_cancel_has_gone_sends_no_second_cancel(small_frames):
    """The signal's cancel lands while the stream's write is out: the call ends cancelled, with one cancel sent."""
    transport = CancelLandsTransport()
    client = DataMixin(module='TEST', transport=transport)
    transport.client = client
    client._connect_result = {'serverFeatures': [FEATURE_STREAM]}

    async def run():
        signal = asyncio.Event()
        sending = asyncio.ensure_future(client.send(CONTROL_ID, b'123456789', signal=signal))
        for _ in range(10):
            await asyncio.sleep(0)
        assert _requests(transport) == ['open', 'write']
        signal.set()
        for _ in range(20):
            await asyncio.sleep(0)
        assert sending.done(), f'the call is still waiting; frames {_requests(transport)}'
        with pytest.raises(PipeException) as err:
            sending.result()
        # The close the call leaves behind goes on its own
        for _ in range(10):
            await asyncio.sleep(0)
        return err.value.code

    assert _run(run()) == 'TASK_CANCELLED'
    assert [frame['type'] for frame in transport.sent][:3] == ['request', 'event', 'event']
    assert transport.sent[1]['event'] == STREAM_EVENT
    assert _requests(transport) == ['open', 'write', 'cancel', 'close']


def test_the_streams_error_is_the_one_raised_when_the_cancel_is_refused_too(small_frames):
    """A refused cancel changes nothing: the pipe may already have ended."""
    pipe, _client, _transport = _make_pipe(lambda message: ('error', 'refused'))

    async def run():
        await pipe.open()
        with pytest.raises(PipeException, match='refused'):
            await pipe.write_streamed(b'123')

    _run(run())


def test_the_senders_own_cancellation_sends_the_cancel_without_waiting_for_it(small_frames):
    """A task cancelled while it waits for an acknowledgement cannot wait again: the cancel goes on its own."""
    # The acknowledged write is never answered: the sender waits on it
    pipe, _client, transport = _make_pipe(
        lambda message: None if message['arguments']['subcommand'] == 'write' else ('ok', {})
    )

    async def run():
        await pipe.open()
        sending = asyncio.ensure_future(pipe.write_streamed(b'123'))
        for _ in range(5):
            await asyncio.sleep(0)
        assert not sending.done()
        sending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await sending
        # The cancel was scheduled, not awaited: it goes out once the loop runs
        for _ in range(5):
            await asyncio.sleep(0)

    _run(run())
    assert _requests(transport) == ['open', 'write', 'cancel']


def test_overlapping_writes_of_one_pipe_run_one_at_a_time(small_frames):
    """Two streamed writes and an ordinary one, started together: each sends all its frames before the next starts.

    The frames of a pipe share one numbering, so interleaved frames would put
    parts of two writes into one value at the first ``streamEnd``.
    """
    pipe, _client, transport = _make_pipe()

    async def run():
        await pipe.open()
        await asyncio.gather(pipe.write_streamed(b'AAAAAA'), pipe.write_streamed(b'BBBBBB'), pipe.write(b'CC'))

    _run(run())
    sent = [(bytes(_fields(frame)['data']), _fields(frame).get('streamSeq')) for frame in transport.sent[1:]]
    assert sent == [(b'AAAA', 0), (b'AA', 1), (b'BBBB', 2), (b'BB', 3), (b'CC', None)]
    assert [_fields(frame).get('streamEnd') is True for frame in transport.sent[1:]] == [
        False,
        True,
        False,
        True,
        False,
    ]


def test_a_write_that_fails_lets_the_pipes_next_write_run(small_frames):
    """The pipe's writes wait for each other, not for each other's success."""

    def answer(message):
        refused = message['arguments'].get('streamSeq') == 0
        return ('error', 'refused') if refused else ('ok', {})

    pipe, _client, transport = _make_pipe(answer)

    async def run():
        await pipe.open()
        results = await asyncio.gather(pipe.write_streamed(b'A'), pipe.write(b'B'), return_exceptions=True)
        assert isinstance(results[0], PipeException) and results[1] is None

    _run(run())
    assert _requests(transport) == ['open', 'write', 'cancel', 'write']


class StalledEventTransport(StreamTransport):
    """A peer that stops reading once the stream's events start: every event send waits for buffer space."""

    async def send(self, message):
        # An event waits for good; any request is recorded and answered as usual
        if message.get('type') == 'event':
            self.sent.append(message)
            await asyncio.Event().wait()
        await super().send(message)


def test_the_request_timeout_bounds_a_stream_event_the_server_never_takes(small_frames):
    """A client's ``request_timeout`` bounds a streamed write whose events the server stopped taking.

    TypeScript's socket never blocks a send, so there the stream's acknowledgement times out; here the
    event's own send is what waits, and it is held to the same bound.
    """
    transport = StalledEventTransport()
    client = DataMixin(module='TEST', transport=transport, request_timeout=50)
    transport.client = client
    pipe = DataMixin.DataPipe(client, token='@Production/acme.docBrain', mime_type='application/octet-stream')

    async def run():
        await pipe.open()
        # The outer bound only keeps a regression from hanging the suite; the client's own bound must fire first
        with pytest.raises(asyncio.TimeoutError) as raised:
            await asyncio.wait_for(pipe.write_streamed(b'12345678'), timeout=2)
        assert str(raised.value) == 'Request timed out after 50ms', 'the stream was not bounded by request_timeout'

    _run(run())
    # The stream that did not finish cancels the pipe's request
    assert _requests(transport) == ['open', 'cancel']


def test_a_pipe_that_is_not_open_and_a_buffer_that_is_not_bytes_are_refused():
    """Refused locally: no frame is sent."""
    pipe, _client, transport = _make_pipe()

    async def run():
        with pytest.raises(RuntimeError, match='Pipe not opened'):
            await pipe.write_streamed(b'1')
        await pipe.open()
        with pytest.raises(ValueError, match='Buffer must be bytes'):
            await pipe.write_streamed('text')

    _run(run())
    assert _requests(transport) == ['open']


def _send(features, payload):
    """``client.send()`` of ``payload`` to a server that names ``features``; the frames it sent."""
    transport = StreamTransport()
    client = DataMixin(module='TEST', transport=transport)
    transport.client = client
    client._connect_result = {'serverFeatures': list(features)}
    _run(client.send(CONTROL_ID, payload))
    return transport.sent


def test_send_streams_to_a_server_that_names_the_feature(small_frames):
    """A payload larger than one frame goes as a stream: events, and the write that ends it, between open and close."""
    sent = _send([FEATURE_STREAM], b'123456789')

    assert [frame['type'] for frame in sent] == ['request', 'event', 'event', 'request', 'request']
    assert [frame['arguments']['subcommand'] for frame in sent if frame['type'] == 'request'] == [
        'open',
        'write',
        'close',
    ]
    assert sent[3]['arguments']['streamSeq'] == 2 and sent[3]['arguments']['streamEnd'] is True


def test_send_writes_once_to_a_server_that_does_not_name_the_feature(small_frames):
    """Any other server gets one write of the whole payload, with no place in a stream."""
    sent = _send([], b'123456789')

    assert [frame['arguments']['subcommand'] for frame in sent] == ['open', 'write', 'close']
    assert 'streamSeq' not in sent[1]['arguments'] and bytes(sent[1]['arguments']['data']) == b'123456789'


def test_send_writes_once_when_the_payload_fits_one_frame(small_frames):
    """Nothing to gain from a stream of one frame."""
    sent = _send([FEATURE_STREAM], b'1234')

    assert [frame['arguments']['subcommand'] for frame in sent] == ['open', 'write', 'close']
    assert 'streamSeq' not in sent[1]['arguments']


class HeldTransport(StreamTransport):
    """Keep every acknowledged write of a stream unanswered until the test answers it; record the rest as usual."""

    def __init__(self, answer=None):
        super().__init__(answer)
        self.held = []

    async def send(self, message):
        # A stream's acknowledged write stays in flight: the test decides when, and how, it is answered
        if message.get('type') == 'request' and message['arguments'].get('streamSeq') is not None:
            self.sent.append(message)
            self.held.append(message)
            return
        await super().send(message)

    async def release(self, writing, error=None):
        """Answer the held writes, and the ones sent meanwhile, until ``writing`` has ended.

        Args:
            writing: The task running the streamed write.
            error: The message every held write is refused with; None answers them as written.
        """
        while not writing.done():
            # One held write answered, then the loop runs what that answer let go on
            if self.held:
                message = self.held.pop(0)
                response = {'type': 'response', 'request_seq': message['seq'], 'success': error is None}
                response.update({'body': {}} if error is None else {'message': error})
                await self.client.on_receive(response)
            await asyncio.sleep(0)


def _racing_pipe(answer):
    """An open-ready pipe on a transport that holds the stream's acknowledged writes; the transport beside it."""
    transport = HeldTransport(answer)
    client = DataMixin(module='TEST', transport=transport)
    transport.client = client
    client._connect_result = {'serverFeatures': [FEATURE_STREAM]}
    pipe = DataMixin.DataPipe(client, token=CONTROL_ID, mime_type='application/octet-stream')
    return pipe, transport


# Two whole windows, their writes, and a last frame: a write that spans several acknowledged windows
SEVERAL_WINDOWS = bytes(range(1, CHUNK * (2 * (WINDOW + 1)) + 1 + 1))


def test_a_close_called_while_a_streamed_write_is_out_goes_after_its_last_frame(small_frames):
    """A close that overtook the write would reach the server before the data: it waits, and answers for the whole object."""

    def answer(message):
        # The server as it answers a close: the object's result once its last frame is in, nothing before that
        if message['arguments']['subcommand'] != 'close':
            return 'ok', {}
        ended = any(_fields(frame).get('streamEnd') is True for frame in transport.sent)
        return 'ok', ({'objectId': 'obj-1', 'bytes': len(SEVERAL_WINDOWS)} if ended else {})

    pipe, transport = _racing_pipe(answer)

    async def run():
        await pipe.open()
        # The write is started and not awaited; the close is called while its first windows are out
        writing = asyncio.ensure_future(pipe.write_streamed(SEVERAL_WINDOWS))
        for _ in range(5):
            await asyncio.sleep(0)
        assert not writing.done()
        closing = asyncio.ensure_future(pipe.close())
        for _ in range(5):
            await asyncio.sleep(0)
        assert 'close' not in _requests(transport), 'the close went out while the write was still sending'
        await transport.release(writing)
        await writing
        return await closing

    result = _run(run())
    assert result == {'objectId': 'obj-1', 'bytes': len(SEVERAL_WINDOWS)}
    # Every frame of the write is on the wire before the close
    assert _requests(transport)[-1] == 'close'
    assert _fields(transport.sent[-2]).get('streamEnd') is True


def test_a_close_called_while_a_streamed_write_is_out_raises_when_that_write_fails(small_frames):
    """The failed write cancelled the pipe's request, so the close that waited for it answers with that, never a result."""

    def answer(message):
        # The server as it answers after an accepted cancel: the close carries the request's own code
        if message['arguments']['subcommand'] == 'close':
            return 'error', 'Pipe 7: the request was cancelled'
        return 'ok', {}

    pipe, transport = _racing_pipe(answer)

    async def run():
        await pipe.open()
        writing = asyncio.ensure_future(pipe.write_streamed(SEVERAL_WINDOWS))
        for _ in range(5):
            await asyncio.sleep(0)
        closing = asyncio.ensure_future(pipe.close())
        for _ in range(5):
            await asyncio.sleep(0)
        await transport.release(writing, error='frame 3 never arrived')
        with pytest.raises(PipeException, match='frame 3 never arrived'):
            await writing
        with pytest.raises(PipeException, match='the request was cancelled'):
            await closing

    _run(run())
    # The write's cancel reaches the server before the close does
    assert _requests(transport)[-2:] == ['cancel', 'close']


def test_a_close_called_while_an_ordinary_write_is_out_goes_after_its_answer(small_frames):
    """An ordinary write is one frame, and the close still waits for its answer: the two never run at once."""
    pending = []

    def answer(message):
        # The write stays unanswered until the test answers it
        if message['arguments']['subcommand'] == 'write':
            pending.append(message)
            return None
        return 'ok', {'objectId': 'obj-1'}

    pipe, _client, transport = _make_pipe(answer)

    async def run():
        await pipe.open()
        writing = asyncio.ensure_future(pipe.write(b'12'))
        for _ in range(5):
            await asyncio.sleep(0)
        closing = asyncio.ensure_future(pipe.close())
        for _ in range(5):
            await asyncio.sleep(0)
        assert _requests(transport) == ['open', 'write'], 'the close went out while the write was unanswered'
        await transport.client.on_receive(
            {'type': 'response', 'request_seq': pending[0]['seq'], 'success': True, 'body': {}}
        )
        await writing
        return await closing

    assert _run(run()) == {'objectId': 'obj-1'}
    assert _requests(transport) == ['open', 'write', 'close']


def test_a_close_cancelled_before_it_was_sent_leaves_the_pipe_open_for_the_next_close(small_frames):
    """A close given up while it waits for a write sent nothing: the pipe stays bound, and the next close releases it."""
    pending = []

    def answer(message):
        # The write stays unanswered until the test answers it; the close answers with the object's result
        if message['arguments']['subcommand'] == 'write':
            pending.append(message)
            return None
        return 'ok', {'objectId': 'obj-1'}

    pipe, _client, transport = _make_pipe(answer)

    async def run():
        await pipe.open()
        writing = asyncio.ensure_future(pipe.write(b'12'))
        for _ in range(5):
            await asyncio.sleep(0)

        # The caller bounds the close while the write hangs: it gives up before the close is sent
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(pipe.close(), 0.05)
        assert _requests(transport) == ['open', 'write']

        # The write is answered; a second close is still owed to the server, and is sent
        await transport.client.on_receive(
            {'type': 'response', 'request_seq': pending[0]['seq'], 'success': True, 'body': {}}
        )
        await writing
        return await pipe.close()

    assert _run(run()) == {'objectId': 'obj-1'}
    assert _requests(transport) == ['open', 'write', 'close']


@pytest.mark.parametrize('features', [[FEATURE_STREAM], []])
def test_cancelling_send_during_write_cancels_once_and_closes_without_waiting(small_frames, features):
    """A cancelled send() schedules cancel then close so the pipe is not left open on the server."""
    pending_close = []

    def answer(message):
        subcmd = message['arguments']['subcommand']
        if subcmd == 'write':
            return None
        if subcmd == 'close':
            pending_close.append(message)
            return None
        return 'ok', {}

    _pipe, client, transport = _make_pipe(answer, features=features)

    async def run():
        sending = asyncio.ensure_future(client.send(CONTROL_ID, b'123456789'))
        for _ in range(20):
            await asyncio.sleep(0)
        assert _requests(transport) == ['open', 'write']
        sending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(sending, timeout=1)
        # The cancel, then the close once the cancel has answered, go on tasks of their own
        for _ in range(20):
            await asyncio.sleep(0)
        assert _requests(transport) == ['open', 'write', 'cancel', 'close']
        await client.on_receive(
            {'type': 'response', 'request_seq': pending_close[0]['seq'], 'success': True, 'body': {}}
        )
        await asyncio.sleep(0)

    _run(run())


def test_cancelling_send_during_in_flight_close_does_not_resend_close(small_frames):
    """Once close() has already gone out, cancelling send() sends no second close; one cancel stops the close's work."""
    _pipe, client, transport = _make_pipe(
        lambda message: None if message['arguments']['subcommand'] == 'close' else ('ok', {}),
        features=[FEATURE_STREAM],
    )

    async def run():
        sending = asyncio.ensure_future(client.send(CONTROL_ID, b'123456789'))
        for _ in range(20):
            await asyncio.sleep(0)
        assert _requests(transport) == ['open', 'write', 'close']
        sending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(sending, timeout=1)
        for _ in range(20):
            await asyncio.sleep(0)

    _run(run())
    # The close went for nobody: the pipe's request is cancelled (a cancel lands during the close's flush pass)
    assert _requests(transport) == ['open', 'write', 'close', 'cancel']
