"""
TransportWebSocket — ``on_closing`` reports a closed socket before handlers drain.

``on_disconnected`` waits for every in-flight message handler; a caller that
must react at once (the task's data channel failing its pending requests)
binds ``on_closing``, which fires as soon as the receive loop stops.
"""

import asyncio

import pytest

from rocketride import RocketRideClient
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


async def test_a_connect_timeout_names_the_address():
    """A connect that times out names the WebSocket address, as TypeScript does."""

    async def on_client(reader, writer):
        await reader.read()  # until the client hangs up
        writer.close()

    server = await asyncio.start_server(on_client, '127.0.0.1', 0)
    uri = f'ws://127.0.0.1:{server.sockets[0].getsockname()[1]}/task/service'
    try:
        with pytest.raises(ConnectionError) as raised:
            await TransportWebSocket(uri).connect(timeout=200)
    finally:
        server.close()

    assert str(raised.value) == (
        f'Connection timeout after 200ms: no answer from {uri} while opening the connection (TCP connect, TLS or the WebSocket handshake)'
    )


@pytest.mark.parametrize(
    'uri, address',
    [
        ('http://user:s3 cr@t@', 'http://'),
        ('user:s3 cr@t@bad host:5565/?next=http://x', 'bad host:5565/?next=http://x'),
    ],
)
def test_a_uri_without_a_host_is_refused_without_its_password(uri, address):
    """The client refuses a URI without a host, quoting it without its user:password@, as TypeScript does."""
    with pytest.raises(ValueError) as raised:
        RocketRideClient(uri, auth='rr_KEY', env={})

    assert str(raised.value) == f"Invalid URI '{address}': missing hostname"
