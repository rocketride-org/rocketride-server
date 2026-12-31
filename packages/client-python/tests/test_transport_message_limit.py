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
TransportWebSocket: the server's message limit on a client connection.

The server takes and sends WebSocket messages up to its ``CONST_WEB_WS_MAX_SIZE``
(250 MiB) and closes the connection (code 1009) on a larger one, failing every
request on it with no word of why. The client receives up to that limit, and
refuses a message over it before sending, naming the limit, with the connection
left up.
"""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import rocketride.core.transport_websocket as transport_module
from rocketride.core.dap_client import DAPClient
from rocketride.core.transport_websocket import TransportWebSocket


class _FakeSocket:
    """A connected client socket that records what is sent and blocks recv() until closed."""

    def __init__(self):
        """Create the socket with nothing sent."""
        self.sent = []
        self._closed = asyncio.Event()

    async def send(self, data):
        """Record one sent message."""
        self.sent.append(data)

    async def recv(self):
        """Block until close(), then report the connection closed."""
        await self._closed.wait()
        raise ConnectionError('closed')

    async def close(self):
        """Close the socket and release recv()."""
        self._closed.set()


async def _connected(monkeypatch):
    """
    A transport connected through a stub websockets, and the stub's socket and connect.

    Returns:
        (transport, socket, connect)
    """
    socket = _FakeSocket()
    connect = AsyncMock(return_value=socket)
    monkeypatch.setattr(transport_module, 'websockets', SimpleNamespace(__version__='16.0', connect=connect))
    transport = TransportWebSocket('ws://127.0.0.1:1/task/service')
    await transport.connect()
    return transport, socket, connect


async def test_the_client_receives_up_to_the_servers_limit(monkeypatch):
    """websockets.connect is given the server's 250 MiB as its max_size."""
    transport, _socket, connect = await _connected(monkeypatch)
    try:
        assert connect.call_args.kwargs['max_size'] == 250 * 1024 * 1024
    finally:
        await transport.disconnect()


async def test_a_message_over_the_limit_is_refused_before_it_is_sent(monkeypatch):
    """A binary and a JSON message over the limit raise ValueError naming it; nothing is sent, the connection stays up."""
    transport, socket, _connect = await _connected(monkeypatch)
    # A small limit stands in for the server's 250 MiB, so the case allocates nothing large
    monkeypatch.setattr(transport_module, 'CONST_WS_MAX_SIZE', 64, raising=False)
    try:
        with pytest.raises(ValueError, match='at most 64 bytes'):
            await transport.send({'type': 'request', 'seq': 1, 'command': 'big', 'arguments': {'data': b'0' * 100}})
        with pytest.raises(ValueError, match='at most 64 bytes'):
            await transport.send({'type': 'request', 'seq': 2, 'command': 'big', 'arguments': {'text': 'x' * 100}})
        assert socket.sent == []

        # Within the limit, a message still goes out on the same connection
        await transport.send({'type': 'request', 'seq': 3, 'command': 'ok'})
        assert [json.loads(sent)['seq'] for sent in socket.sent] == [3]
        assert transport.is_connected()
    finally:
        await transport.disconnect()


class _RefusingTransport:
    """A transport that refuses every message as over the server's limit."""

    def bind(self, **handlers):
        pass

    def is_connected(self):
        return True

    async def send(self, message):
        raise ValueError('The message is 300 bytes; the server takes at most 200 bytes in one WebSocket message')


async def test_a_request_the_transport_refuses_for_its_size_raises_that_refusal():
    """The caller reads the limit, not a bare "Could not send request", and nothing is left pending."""
    client = DAPClient(module='TEST', transport=_RefusingTransport())

    with pytest.raises(ValueError, match='at most 200 bytes'):
        await client.request({'type': 'request', 'command': 'rrext_store', 'seq': 5})

    assert client._pending_requests == {}


async def test_deploy_and_submit_binary_frames_arrive_as_zero_copy_memoryview():
    """R09-C07-05-b2: rrext_deploy and rrext_submit payloads are zero-copy memoryview slices (no 2x bytes copy)."""
    received = []

    async def on_receive(msg):
        received.append(msg)

    transport = transport_module.TransportWebSocket('ws://localhost:1')
    transport.bind(on_receive=on_receive)
    transport._connected = True

    for cmd in ('rrext_deploy', 'rrext_submit'):
        raw = (
            json.dumps({'type': 'request', 'seq': 1, 'command': cmd, 'arguments': {}}).encode('utf-8')
            + b'\n'
            + b'ABCD' * 64
        )
        await transport._receive_data(raw)
        data = received[-1]['arguments']['data']
        assert isinstance(data, memoryview)
        assert data.obj is raw
        assert bytes(data) == b'ABCD' * 64


async def test_server_receive_loop_bounds_concurrent_messages_and_large_frames(monkeypatch):
    """R09-C07-05-b2: opt-in per-connection limits bound concurrent messages and large binary/text frames."""
    monkeypatch.setattr(transport_module, 'CONST_WS_LARGE_FRAME_BYTES', 128)

    # Mix of ping, pong, large binary frames, and large text frames arriving back-to-back
    header = json.dumps({'type': 'request', 'seq': 1, 'command': 'rrext_deploy', 'arguments': {}}).encode('utf-8')
    large_frame = header + b'\n' + b'X' * 256
    large_text = json.dumps({'type': 'request', 'seq': 2, 'command': 'rrext_ping', 'arguments': {'pad': 'Y' * 256}})
    frames = [
        {'type': 'websocket.ping', 'bytes': b''},
        {'type': 'websocket.pong'},
        {'type': 'websocket.receive', 'bytes': large_frame},
        {'type': 'websocket.receive', 'text': large_text},
        {'type': 'websocket.receive', 'bytes': large_frame},
        {'type': 'websocket.receive', 'text': large_text},
        {'type': 'websocket.receive', 'bytes': large_frame},
        {'type': 'websocket.receive', 'bytes': large_frame},
        {'type': 'websocket.disconnect'},
    ]

    class _FakeServerWS:
        async def receive(self):
            await asyncio.sleep(0)
            return frames.pop(0)

        async def pong(self, _data):
            pass

    active = 0
    peak_active = 0
    handled = 0

    async def on_receive(msg):
        nonlocal active, peak_active, handled
        active += 1
        peak_active = max(peak_active, active)
        try:
            await asyncio.sleep(0.02)
            handled += 1
        finally:
            active -= 1

    transport = transport_module.TransportWebSocket(
        'ws://localhost:1',
        max_concurrent_messages=3,
        max_concurrent_large_frames=2,
    )
    transport.bind(on_receive=on_receive)
    transport._websocket = _FakeServerWS()
    transport._connected = True
    monkeypatch.setattr(transport, '_is_fastapi_websocket', lambda: True)

    with pytest.raises(Exception):
        await asyncio.wait_for(transport._receive_loop(), 5)
    await asyncio.wait_for(transport._drain_message_tasks(), 5)

    assert handled == 6
    assert peak_active <= 2, f'Expected <= 2 concurrent large frames, saw {peak_active}'
    assert transport._large_frame_sem._value == 2
    assert transport._msg_sem._value == 3


async def test_abort_wakes_receive_loop_blocked_on_semaphore(monkeypatch):
    """R09-C07-05-b2: abort() unblocks a parked work dispatcher and receive loop so accept() tears down cleanly."""
    monkeypatch.setattr(transport_module, 'CONST_WS_LARGE_FRAME_BYTES', 128)
    gate = asyncio.Event()
    entered = asyncio.Event()
    closed = asyncio.Event()
    frames = [
        {'type': 'websocket.receive', 'text': json.dumps({'type': 'request', 'seq': 1, 'command': 'x'})},
        {'type': 'websocket.receive', 'text': json.dumps({'type': 'request', 'seq': 2, 'command': 'y'})},
    ]

    class _FakeServerWS:
        async def receive(self):
            await asyncio.sleep(0)
            if frames:
                return frames.pop(0)
            await closed.wait()
            return {'type': 'websocket.disconnect'}

        async def close(self):
            closed.set()

    async def blocked_handler(msg):
        entered.set()
        await gate.wait()

    transport = transport_module.TransportWebSocket('ws://localhost:1', max_concurrent_messages=1)
    transport.bind(on_receive=blocked_handler)
    transport._websocket = _FakeServerWS()
    transport._connected = True
    monkeypatch.setattr(transport, '_is_fastapi_websocket', lambda: True)

    loop_task = asyncio.create_task(transport._receive_loop())
    await asyncio.wait_for(entered.wait(), 2)
    for _ in range(5):
        await asyncio.sleep(0)
    # Frame 2 is now parked in the work dispatcher waiting for the 1 message permit; abort() must wake both cleanly
    transport.abort()
    await asyncio.wait_for(loop_task, 2)
    gate.set()
    await asyncio.wait_for(transport._drain_message_tasks(), 2)
    assert transport._msg_sem._value == 1


async def test_cancel_frame_dispatches_while_work_permits_are_saturated(monkeypatch):
    """Cancellation frames use a bounded control lane so DataPipe.cancel() stays reachable when work permits are full."""
    work_entered = asyncio.Event()
    work_gate = asyncio.Event()
    cancel_seen = asyncio.Event()
    cancel_gate = asyncio.Event()
    cancel_active = 0
    cancel_peak = 0

    work_frame_1 = json.dumps(
        {'type': 'request', 'seq': 1, 'command': 'rrext_process', 'arguments': {'subcommand': 'write'}}
    )
    work_frame_2 = json.dumps(
        {'type': 'request', 'seq': 2, 'command': 'rrext_process', 'arguments': {'subcommand': 'write'}}
    )
    cancel_frame_1 = json.dumps(
        {'type': 'request', 'seq': 3, 'command': 'rrext_process', 'arguments': {'subcommand': 'cancel'}}
    )
    cancel_frame_2 = json.dumps(
        {'type': 'request', 'seq': 4, 'command': 'rrext_process', 'arguments': {'subcommand': 'cancel'}}
    )
    frames = [
        {'type': 'websocket.receive', 'text': work_frame_1},
        # Extra normal frame queued while work permit (1/1) is saturated must NOT block reading cancel_frame_1
        {'type': 'websocket.receive', 'text': work_frame_2},
        {'type': 'websocket.receive', 'text': cancel_frame_1},
        {'type': 'websocket.receive', 'text': cancel_frame_2},
        {'type': 'websocket.disconnect'},
    ]

    class _FakeServerWS:
        async def receive(self):
            await asyncio.sleep(0)
            return frames.pop(0)

    async def on_receive(msg):
        nonlocal cancel_active, cancel_peak
        sub = (msg.get('arguments') or {}).get('subcommand')
        if sub == 'write':
            work_entered.set()
            await work_gate.wait()
        elif sub == 'cancel':
            cancel_active += 1
            cancel_peak = max(cancel_peak, cancel_active)
            cancel_seen.set()
            try:
                await cancel_gate.wait()
            finally:
                cancel_active -= 1

    transport = transport_module.TransportWebSocket(
        'ws://localhost:1',
        max_concurrent_messages=1,
        max_concurrent_control_messages=1,
    )
    transport.bind(on_receive=on_receive)
    transport._websocket = _FakeServerWS()
    transport._connected = True
    monkeypatch.setattr(transport, '_is_fastapi_websocket', lambda: True)

    loop_task = asyncio.create_task(transport._receive_loop())
    await asyncio.wait_for(work_entered.wait(), 2)
    # Work permit (1/1) is now saturated, yet cancel_frame_1 must still dispatch immediately via control lane
    await asyncio.wait_for(cancel_seen.wait(), 2)
    await asyncio.sleep(0.02)
    # Control lane itself is bounded to 1, so cancel_frame_2 waits until cancel_frame_1 finishes
    assert cancel_peak == 1

    cancel_gate.set()
    work_gate.set()
    with pytest.raises(Exception):
        await asyncio.wait_for(loop_task, 2)
    await asyncio.wait_for(transport._drain_message_tasks(), 2)
    assert transport._msg_sem._value == 1
    assert transport._ctrl_sem._value == 1


async def test_large_frame_wait_and_pending_overflow_still_allow_cancel_and_reject_excess(monkeypatch):
    """Large-frame waits do not block cancel frames, and excess pending frames are rejected with a DAP error response."""
    monkeypatch.setattr(transport_module, 'CONST_WS_LARGE_FRAME_BYTES', 128)
    large_entered = asyncio.Event()
    large_gate = asyncio.Event()
    cancel_seen = asyncio.Event()
    sent_responses = []

    large_1 = json.dumps({'type': 'request', 'seq': 1, 'command': 'rrext_ping', 'arguments': {'pad': 'A' * 256}})
    large_2 = json.dumps({'type': 'request', 'seq': 2, 'command': 'rrext_ping', 'arguments': {'pad': 'B' * 256}})
    large_3 = json.dumps({'type': 'request', 'seq': 3, 'command': 'rrext_ping', 'arguments': {'pad': 'C' * 256}})
    cancel_frame = json.dumps(
        {'type': 'request', 'seq': 4, 'command': 'rrext_process', 'arguments': {'subcommand': 'cancel'}}
    )
    frames = [
        {'type': 'websocket.receive', 'text': large_1},
        # large_2 fills the single pending large-frame slot (waiting on large_sem=1)
        {'type': 'websocket.receive', 'text': large_2},
        # large_3 overflows max_pending_large_frames=1 and must receive an immediate DAP error response
        {'type': 'websocket.receive', 'text': large_3},
        # cancel_frame arrives AFTER the waiting and overflowing large frames and must still dispatch immediately
        {'type': 'websocket.receive', 'text': cancel_frame},
        {'type': 'websocket.disconnect'},
    ]
    handled_seqs = []

    class _FakeServerWS:
        async def receive(self):
            await asyncio.sleep(0)
            return frames.pop(0)

        async def send_text(self, text):
            sent_responses.append(json.loads(text))

    async def on_receive(msg):
        seq = msg.get('seq')
        handled_seqs.append(seq)
        if seq == 1:
            large_entered.set()
            await large_gate.wait()
        elif seq == 4:
            cancel_seen.set()

    transport = transport_module.TransportWebSocket(
        'ws://localhost:1',
        max_concurrent_messages=4,
        max_concurrent_large_frames=1,
        max_pending_large_frames=1,
        max_concurrent_control_messages=2,
    )
    transport.bind(on_receive=on_receive)
    transport._websocket = _FakeServerWS()
    transport._connected = True
    monkeypatch.setattr(transport, '_is_fastapi_websocket', lambda: True)

    loop_task = asyncio.create_task(transport._receive_loop())
    await asyncio.wait_for(large_entered.wait(), 2)
    await asyncio.wait_for(cancel_seen.wait(), 2)

    large_gate.set()
    with pytest.raises(Exception):
        await asyncio.wait_for(loop_task, 2)
    await asyncio.wait_for(transport._drain_message_tasks(), 2)

    assert 4 in handled_seqs
    assert 3 not in handled_seqs
    assert any(r.get('request_seq') == 3 and r.get('success') is False for r in sent_responses)
    assert transport._large_frame_sem._value == 1
    assert transport._msg_sem._value == 4
    assert transport._ctrl_sem._value == 2


@pytest.mark.asyncio
async def test_overload_binary_frame_rejection_does_not_copy_payload():
    """Overload rejection extracts only the binary header bytes without copying a multi-MiB payload."""
    import tracemalloc

    sent_responses = []
    transport = transport_module.TransportWebSocket('ws://localhost:1')
    transport._connected = True

    async def capture_send(payload):
        sent_responses.append(payload)

    transport.send = capture_send  # type: ignore[method-assign]

    header = b'{"type":"request","seq":99,"command":"rrext_process"}'
    payload = header + b'\n' + (b'X' * (4 * 1024 * 1024))

    tracemalloc.start()
    try:
        tracemalloc.reset_peak()
        transport._reject_overloaded_frame(payload, 'work')
        _current, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert transport._reject_tasks
    await asyncio.gather(*list(transport._reject_tasks))

    # Copying the 4 MiB payload via split() would spike peak memory above 4 MiB; slicing only the header stays tiny.
    assert peak < 512 * 1024
    assert len(sent_responses) == 1
    resp = sent_responses[0]
    assert resp['type'] == 'response'
    assert resp['request_seq'] == 99
    assert resp['command'] == 'rrext_process'
    assert resp['success'] is False


@pytest.mark.asyncio
async def test_stream_write_frames_queue_instead_of_dropping_under_work_overload(monkeypatch):
    """When work lanes and pending queue are full, rrext_write_stream events wait for a permit instead of being dropped."""
    import json

    sent_responses = []
    handled = []
    first_entered = asyncio.Event()
    release_first = asyncio.Event()

    req1 = json.dumps({'type': 'request', 'seq': 1, 'command': 'rrext_process'})
    req2 = json.dumps({'type': 'request', 'seq': 2, 'command': 'rrext_process'})
    stream_evt = b'{"type":"event","seq":3,"event":"rrext_write_stream","body":{"streamSeq":1}}\nCHUNK1'
    req4 = json.dumps({'type': 'request', 'seq': 4, 'command': 'rrext_process'})

    frames = [
        {'type': 'websocket.receive', 'text': req1},
        {'type': 'websocket.receive', 'text': req2},
        {'type': 'websocket.receive', 'bytes': stream_evt},
        {'type': 'websocket.receive', 'text': req4},
    ]

    class _FakeServerWS:
        def __init__(self):
            self._idx = 0

        async def receive(self):
            if self._idx < len(frames):
                frame = frames[self._idx]
                self._idx += 1
                if self._idx == 2:
                    await first_entered.wait()
                return frame
            await release_first.wait()
            return {'type': 'websocket.disconnect'}

        async def send_text(self, text):
            sent_responses.append(json.loads(text))

    async def on_receive(msg):
        seq = msg.get('seq')
        handled.append((msg.get('type'), seq, msg.get('event')))
        if seq == 1:
            first_entered.set()
            await release_first.wait()

    transport = transport_module.TransportWebSocket(
        'ws://localhost:1',
        max_concurrent_messages=1,
        max_pending_messages=1,
    )
    transport.bind(on_receive=on_receive)
    transport._websocket = _FakeServerWS()
    transport._connected = True
    monkeypatch.setattr(transport, '_is_fastapi_websocket', lambda: True)

    loop_task = asyncio.create_task(transport._receive_loop())
    await asyncio.wait_for(first_entered.wait(), 2)
    await asyncio.sleep(0.05)
    release_first.set()
    with pytest.raises(Exception):
        await asyncio.wait_for(loop_task, 2)
    await asyncio.wait_for(transport._drain_message_tasks(), 2)

    # Stream frame (seq 3) was delivered rather than dropped; overloaded normal request (seq 4) got an error response.
    assert ('event', 3, 'rrext_write_stream') in handled
    assert any(r.get('request_seq') == 4 and r.get('success') is False for r in sent_responses)
    assert not any(seq == 4 for _t, seq, _e in handled)


@pytest.mark.asyncio
async def test_terminate_frame_dispatches_while_work_permits_and_pending_queue_are_full(monkeypatch):
    """The ``terminate`` command both SDKs send takes the control lane, so it is neither refused nor queued behind work."""
    work_entered = asyncio.Event()
    work_gate = asyncio.Event()
    terminate_seen = asyncio.Event()
    sent_responses = []

    def work(seq):
        return json.dumps(
            {'type': 'request', 'seq': seq, 'command': 'rrext_process', 'arguments': {'subcommand': 'write'}}
        )

    terminate_frame = json.dumps({'type': 'request', 'seq': 9, 'command': 'terminate', 'arguments': {'token': 't'}})
    frames = [
        {'type': 'websocket.receive', 'text': work(1)},  # takes the only work permit
        {'type': 'websocket.receive', 'text': work(2)},  # fills the only pending place
        {'type': 'websocket.receive', 'text': work(3)},  # refused: work lane is full
        {'type': 'websocket.receive', 'text': terminate_frame},
    ]

    class _FakeServerWS:
        async def receive(self):
            await asyncio.sleep(0)
            if frames:
                return frames.pop(0)
            await work_gate.wait()
            return {'type': 'websocket.disconnect'}

        async def send_text(self, text):
            sent_responses.append(json.loads(text))

    async def on_receive(msg):
        if msg.get('command') == 'terminate':
            terminate_seen.set()
            return
        if msg.get('seq') == 1:
            work_entered.set()
            await work_gate.wait()

    transport = transport_module.TransportWebSocket(
        'ws://localhost:1',
        max_concurrent_messages=1,
        max_pending_messages=1,
    )
    transport.bind(on_receive=on_receive)
    transport._websocket = _FakeServerWS()
    transport._connected = True
    monkeypatch.setattr(transport, '_is_fastapi_websocket', lambda: True)
    monkeypatch.setattr(transport, 'is_connected', lambda: True)

    loop_task = asyncio.create_task(transport._receive_loop())
    await asyncio.wait_for(work_entered.wait(), 2)
    # The work permit and the pending place are both taken, yet terminate still runs
    await asyncio.wait_for(terminate_seen.wait(), 2)
    await asyncio.sleep(0.02)
    assert not any(r.get('request_seq') == 9 for r in sent_responses)
    assert any(r.get('request_seq') == 3 and r.get('success') is False for r in sent_responses)

    work_gate.set()
    with pytest.raises(Exception):
        await asyncio.wait_for(loop_task, 2)
    await asyncio.wait_for(transport._drain_message_tasks(), 2)


def test_only_terminate_and_pipe_cancel_are_priority_control_frames():
    """``terminate`` and the ``rrext_process`` cancel are control frames; other commands are not."""
    is_ctrl = transport_module._is_priority_control_frame
    assert is_ctrl(json.dumps({'type': 'request', 'seq': 1, 'command': 'terminate'}))
    assert is_ctrl(
        json.dumps({'type': 'request', 'seq': 1, 'command': 'rrext_process', 'arguments': {'subcommand': 'cancel'}})
    )
    assert not is_ctrl(
        json.dumps({'type': 'request', 'seq': 1, 'command': 'rrext_process', 'arguments': {'subcommand': 'write'}})
    )
    assert not is_ctrl(json.dumps({'type': 'event', 'seq': 1, 'command': 'terminate'}))
    assert not is_ctrl(json.dumps({'type': 'request', 'seq': 1, 'command': 'rrext_terminate_all'}))


async def _run_stream_flood(monkeypatch, frame_count, text_payload=None, **limits):
    """
    Saturate the work lane, then send ``frame_count`` stream frames.

    Binary frames by default; text frames carrying ``text_payload`` in their body when it is given.

    Returns:
        (handled_stream_seqs, close_calls, transport)
    """
    work_entered = asyncio.Event()
    work_gate = asyncio.Event()
    handled = []
    close_calls = []

    def stream(seq):
        header = json.dumps({'type': 'event', 'seq': seq, 'event': 'rrext_write_stream', 'body': {'streamSeq': seq}})
        return header.encode() + b'\n' + b'x' * 100

    def text_stream(seq):
        body = {'streamSeq': seq, 'data': text_payload}
        return json.dumps(
            {'type': 'event', 'seq': seq, 'event': 'rrext_write_stream', 'body': body}, ensure_ascii=False
        )

    frames = [
        {'type': 'websocket.receive', 'text': json.dumps({'type': 'request', 'seq': 1, 'command': 'rrext_process'})},
        {'type': 'websocket.receive', 'text': json.dumps({'type': 'request', 'seq': 2, 'command': 'rrext_process'})},
    ] + [
        {'type': 'websocket.receive', 'text': text_stream(10 + i)}
        if text_payload is not None
        else {'type': 'websocket.receive', 'bytes': stream(10 + i)}
        for i in range(frame_count)
    ]

    class _FakeServerWS:
        async def receive(self):
            if len(frames) == frame_count + 1:
                await work_entered.wait()
            if frames:
                return frames.pop(0)
            await work_gate.wait()
            return {'type': 'websocket.disconnect'}

        async def send_text(self, text):
            pass

        async def close(self, code=1000, reason=None):
            close_calls.append((code, reason))

    async def on_receive(msg):
        if msg.get('seq') == 1:
            work_entered.set()
            await work_gate.wait()
        elif msg.get('event') == 'rrext_write_stream':
            handled.append(msg.get('seq'))

    transport = transport_module.TransportWebSocket(
        'ws://localhost:1', max_concurrent_messages=1, max_pending_messages=1, **limits
    )
    transport.bind(on_receive=on_receive)
    transport._websocket = _FakeServerWS()
    transport._connected = True
    monkeypatch.setattr(transport, '_is_fastapi_websocket', lambda: True)

    loop_task = asyncio.create_task(transport._receive_loop())
    await asyncio.wait_for(work_entered.wait(), 2)
    try:
        await asyncio.wait_for(asyncio.shield(loop_task), 0.2)
    except (asyncio.TimeoutError, Exception):
        pass
    work_gate.set()
    try:
        await asyncio.wait_for(loop_task, 2)
    except Exception:
        pass
    await asyncio.sleep(0.02)
    await asyncio.wait_for(transport._drain_message_tasks(), 2)
    return handled, close_calls, transport


@pytest.mark.asyncio
async def test_stream_frames_past_their_pending_count_close_the_connection(monkeypatch):
    """Stream frames queued past the pending work cap have their own count bound; over it the connection closes (1008)."""
    handled, close_calls, transport = await _run_stream_flood(monkeypatch, 4, max_pending_stream_frames=2)
    assert close_calls == [(1008, 'Too many queued stream frames on connection')]
    assert transport._aborted
    # The frame over the bound and those after it are never queued
    assert 12 not in handled and 13 not in handled


@pytest.mark.asyncio
async def test_stream_frames_past_their_byte_budget_close_the_connection(monkeypatch):
    """Queued stream frames have a per-connection byte budget; over it the connection closes (1008)."""
    frame_size = (
        len(json.dumps({'type': 'event', 'seq': 10, 'event': 'rrext_write_stream', 'body': {'streamSeq': 10}})) + 101
    )
    handled, close_calls, transport = await _run_stream_flood(
        monkeypatch, 3, max_pending_stream_bytes=frame_size * 2 + 1
    )
    assert close_calls == [(1008, 'Too many queued stream frames on connection')]
    assert 12 not in handled


@pytest.mark.asyncio
async def test_text_stream_frames_count_their_utf8_bytes_against_the_byte_budget(monkeypatch):
    """A text stream frame counts its encoded bytes, not its characters: a 3-byte character is 3 bytes of the budget."""
    payload = '\u20ac' * 200
    frame = json.dumps(
        {'type': 'event', 'seq': 10, 'event': 'rrext_write_stream', 'body': {'streamSeq': 10, 'data': payload}},
        ensure_ascii=False,
    )
    # All three frames fit the budget by characters; by bytes they do not
    budget = len(frame) * 3 + 1
    assert len(frame.encode('utf-8')) * 3 > budget
    handled, close_calls, transport = await _run_stream_flood(
        monkeypatch, 3, text_payload=payload, max_pending_stream_bytes=budget
    )
    assert close_calls == [(1008, 'Too many queued stream frames on connection')]
    assert transport._aborted
    assert 12 not in handled


@pytest.mark.asyncio
async def test_stream_frames_within_their_bound_all_arrive(monkeypatch):
    """Under the stream bound, every stream frame queued past the pending work cap is delivered in order."""
    handled, close_calls, transport = await _run_stream_flood(monkeypatch, 3, max_pending_stream_frames=3)
    assert close_calls == []
    assert handled == [10, 11, 12]
    assert not transport._aborted
