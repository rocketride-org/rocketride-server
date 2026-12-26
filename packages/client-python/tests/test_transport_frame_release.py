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
TransportWebSocket._receive_loop releases each received frame before awaiting the next.

Regression test for R01-C07-01-b1: while an idle connection waits on recv() /
receive(), _receive_loop's coroutine frame must not retain references to the
previous message dict or binary payload.
"""

import asyncio
import gc
import weakref

from rocketride.core.transport_websocket import TransportWebSocket


class _MessageDict(dict):
    """Weak-referenceable dict standing in for a FastAPI websocket.receive() envelope."""


class _IdleFastAPISocket:
    """Delivers one binary frame, then suspends on the next receive() until closed."""

    def __init__(self, message: _MessageDict):
        self._message = message
        self._closed = asyncio.Event()
        self.second_read = asyncio.Event()

    async def receive(self):
        if self._message is not None:
            msg = self._message
            self._message = None
            return msg
        self.second_read.set()
        await self._closed.wait()
        return {'type': 'websocket.disconnect'}

    async def close(self):
        self._closed.set()


class _IdleClientSocket:
    """Delivers one binary frame via recv(), then suspends until closed."""

    def __init__(self, frame: bytes):
        self._frame = frame
        self._closed = asyncio.Event()
        self.second_read = asyncio.Event()

    async def recv(self):
        if self._frame is not None:
            frame = self._frame
            self._frame = None
            return frame
        self.second_read.set()
        await self._closed.wait()
        raise ConnectionError('closed')

    async def close(self):
        self._closed.set()


async def test_receive_loop_releases_fastapi_frame_while_idle():
    """Server-side FastAPI receive loop drops message dict and payload bytes before awaiting next read."""
    handled = asyncio.Event()

    async def on_receive(_message):
        handled.set()

    msg = _MessageDict({'type': 'websocket.receive', 'bytes': b'{"type":"event","event":"x"}\n' + b'A' * 65536})
    msg_ref = weakref.ref(msg)
    socket = _IdleFastAPISocket(msg)
    del msg

    transport = TransportWebSocket('ws://localhost:1')
    transport.bind(on_receive=on_receive)
    transport._websocket = socket
    transport._connected = True
    transport._is_fastapi_websocket = lambda: True  # type: ignore[method-assign]

    loop_task = asyncio.create_task(transport._receive_loop())
    try:
        await asyncio.wait_for(handled.wait(), 2)
        await asyncio.wait_for(socket.second_read.wait(), 2)
        # Allow the completed message task callback to finish
        await asyncio.sleep(0)
        gc.collect()

        frame_locals = loop_task.get_coro().cr_frame.f_locals
        assert frame_locals.get('message') is None
        assert frame_locals.get('data') is None
        assert frame_locals.get('task') is None
        assert msg_ref() is None
    finally:
        await socket.close()
        try:
            await asyncio.wait_for(loop_task, 2)
        except Exception:
            pass


async def test_receive_loop_releases_client_frame_while_idle():
    """Client-side websockets receive loop drops payload bytes before awaiting next recv()."""
    handled = asyncio.Event()

    async def on_receive(_message):
        handled.set()

    socket = _IdleClientSocket(b'{"type":"event","event":"x"}\n' + b'B' * 65536)

    transport = TransportWebSocket('ws://localhost:1')
    transport.bind(on_receive=on_receive)
    transport._websocket = socket
    transport._connected = True

    loop_task = asyncio.create_task(transport._receive_loop())
    try:
        await asyncio.wait_for(handled.wait(), 2)
        await asyncio.wait_for(socket.second_read.wait(), 2)
        await asyncio.sleep(0)
        gc.collect()

        frame_locals = loop_task.get_coro().cr_frame.f_locals
        assert frame_locals.get('message') is None
        assert frame_locals.get('data') is None
        assert frame_locals.get('task') is None
    finally:
        await socket.close()
        try:
            await asyncio.wait_for(loop_task, 2)
        except Exception:
            pass
