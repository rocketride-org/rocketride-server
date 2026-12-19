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
