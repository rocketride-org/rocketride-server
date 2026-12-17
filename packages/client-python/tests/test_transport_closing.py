"""
TransportWebSocket — ``on_closing`` reports a closed socket before handlers drain.

``on_disconnected`` waits for every in-flight message handler; a caller that
must react at once (the task's data channel failing its pending requests)
binds ``on_closing``, which fires as soon as the receive loop stops.
"""

import asyncio

import pytest

from rocketride.core.transport_websocket import TransportWebSocket


class _Socket:
    """A client socket that delivers its messages, then reports the connection closed."""

    def __init__(self, messages):
        """Create the socket with the messages recv() returns in turn."""
        self._messages = list(messages)

    async def recv(self):
        """Return the next message, then raise once there is none left.

        Raises:
            ConnectionError: Once every message was delivered.
        """
        await asyncio.sleep(0)
        if self._messages:
            return self._messages.pop(0)
        raise ConnectionError('closed')

    async def close(self):
        """Nothing to release."""


@pytest.mark.full
async def test_on_closing_fires_before_a_running_handler_is_waited_for():
    order = []
    released = asyncio.Event()

    async def on_receive(message):
        order.append('handler')
        await released.wait()

    async def on_closing():
        order.append('closing')
        released.set()

    async def on_disconnected(reason, has_error):
        order.append('disconnected')

    transport = TransportWebSocket('ws://localhost:1')
    transport.bind(on_receive=on_receive, on_closing=on_closing, on_disconnected=on_disconnected)
    transport._websocket = _Socket(['{"type": "event", "event": "x"}'])
    transport._connected = True

    # Without on_closing the drain would wait on the handler for ever
    await asyncio.wait_for(transport._run_receive_task(), 2)

    assert order == ['handler', 'closing', 'disconnected']


async def test_disconnect_reports_disconnected_by_request():
    """After disconnect(), on_disconnected hears 'Disconnected by request', no error: TypeScript's reason."""
    heard = []

    async def on_disconnected(reason, has_error):
        heard.append((reason, has_error))

    class _Silent(_Socket):
        async def recv(self):
            await asyncio.Event().wait()

    transport = TransportWebSocket('ws://localhost:1')
    transport.bind(on_disconnected=on_disconnected)
    transport._websocket = _Silent([])
    transport._connected = True
    transport._receive_task = asyncio.create_task(transport._run_receive_task())
    await asyncio.sleep(0)

    await asyncio.wait_for(transport.disconnect(), 2)

    assert heard == [('Disconnected by request', False)]


@pytest.mark.parametrize(
    'dial, answer, expected',
    [
        (
            None,
            None,
            'Connection timeout after 200ms: no answer from {uri} while opening the connection (TCP connect, TLS or the WebSocket handshake)',
        ),
        (None, b'HTTP/1.1 401 Unauthorized\r\nContent-Length: 0\r\n\r\n', 'Failed to connect to {uri}: '),
        ('ws://user:s3cret@:1/task/service', None, 'Failed to connect to ws://:1/task/service: '),
    ],
    ids=['timeout', 'refused', 'no-host'],
)
async def test_a_failed_connect_names_the_address(dial, answer, expected):
    """A connect that times out or is refused names the WebSocket address, without a password anywhere, as TypeScript does."""

    async def on_client(reader, writer):
        await reader.readuntil(b'\r\n\r\n')
        if answer:
            writer.write(answer)
            await writer.drain()
        await reader.read()  # until the client hangs up
        writer.close()

    server = await asyncio.start_server(on_client, '127.0.0.1', 0)
    uri = f'ws://127.0.0.1:{server.sockets[0].getsockname()[1]}/task/service'
    try:
        with pytest.raises(ConnectionError) as raised:
            await TransportWebSocket(dial or uri.replace('ws://', 'ws://user:s3cret@')).connect(timeout=200)
    finally:
        server.close()

    assert str(raised.value).startswith(expected.format(uri=uri))
    assert 's3cret' not in str(raised.value)
    if answer:
        assert '401' in str(raised.value)
