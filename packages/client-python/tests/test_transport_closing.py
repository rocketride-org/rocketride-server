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


async def test_client_send_cancellation_keeps_transport_connected():
    """Cancelling a blocked client send leaves the client connection up for sibling pipes."""
    closed = asyncio.Event()

    class _BlockedSocket:
        async def send(self, _data):
            await asyncio.Event().wait()

        async def close(self):
            closed.set()

    transport = TransportWebSocket('ws://localhost:1')
    transport._websocket = _BlockedSocket()
    transport._connected = True

    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(transport.send({'type': 'event', 'event': 'x'}), timeout=0.02)

    assert transport.is_connected() is True
    assert transport._draining is False
    assert not closed.is_set()


async def test_connect_uses_short_close_timeout(monkeypatch):
    """connect() passes CONST_WS_CLOSE_TIMEOUT so disconnect() does not stall for CONST_SOCKET_TIMEOUT."""
    from rocketride.core import transport_websocket as tw
    from rocketride.core.constants import CONST_WS_CLOSE_TIMEOUT

    captured = {}

    class _FakeWS:
        async def recv(self):
            await asyncio.Event().wait()

        async def close(self):
            pass

    async def fake_connect(uri, **kwargs):
        captured.update(kwargs)
        return _FakeWS()

    monkeypatch.setattr(tw.websockets, 'connect', fake_connect)
    transport = TransportWebSocket('ws://localhost:1')
    await transport.connect()
    try:
        assert captured['close_timeout'] == CONST_WS_CLOSE_TIMEOUT
        assert captured['close_timeout'] <= 1.0
    finally:
        await transport.disconnect()


async def test_close_websocket_bounds_hanging_close_and_aborts_transport(monkeypatch):
    """If a socket's close() never finishes, _close_websocket times out and aborts its transport."""
    from rocketride.core import transport_websocket as tw

    aborted = False

    class _FakeTransport:
        def abort(self):
            nonlocal aborted
            aborted = True

    class _HangingCloseSocket(_Socket):
        transport = _FakeTransport()

        async def close(self):
            await asyncio.Event().wait()

    monkeypatch.setattr(tw, 'CONST_WS_CLOSE_TIMEOUT', 0.05)
    transport = TransportWebSocket('ws://localhost:1')
    transport._websocket = _HangingCloseSocket([])

    await asyncio.wait_for(transport._close_websocket(), 1.5)

    assert transport._websocket is None
    assert aborted is True


async def test_server_disconnect_while_receive_loop_drains_exits_without_error(monkeypatch):
    """Server-side disconnect() nulling _websocket before awaiting close() must not raise AttributeError in _receive_loop."""
    from rocketride.core import transport_websocket as tw

    heard = []
    connected = asyncio.Event()
    close_started = asyncio.Event()
    pong_sent = asyncio.Event()
    release_close = asyncio.Event()

    async def on_connected(_info):
        connected.set()

    async def on_disconnected(reason, has_error):
        heard.append((reason, has_error))

    class _FakeFastAPIWebSocket:
        client = None

        def __init__(self):
            self._pings = 0

        async def accept(self, subprotocol=None, headers=None):
            pass

        async def receive(self):
            # Deliver one buffered ping while close() is awaiting, then yield
            if self._pings == 0:
                await close_started.wait()
                self._pings += 1
                return {'type': 'websocket.ping', 'bytes': b''}
            await asyncio.Event().wait()

        async def pong(self, data=b''):
            assert transport._websocket is None
            pong_sent.set()

        async def close(self, code=1000, reason=None):
            close_started.set()
            await release_close.wait()

    monkeypatch.setattr(tw, 'fastapi', True)
    monkeypatch.setattr(tw, 'WebSocket', _FakeFastAPIWebSocket)
    transport = TransportWebSocket('ws://localhost:1')
    transport.bind(on_connected=on_connected, on_disconnected=on_disconnected)
    ws = _FakeFastAPIWebSocket()
    accept_task = asyncio.create_task(transport.accept(ws))
    await asyncio.wait_for(connected.wait(), 2)

    disconnect_task = transport.disconnect()
    await asyncio.wait_for(close_started.wait(), 2)
    await asyncio.wait_for(pong_sent.wait(), 2)
    release_close.set()

    await asyncio.wait_for(asyncio.gather(accept_task, disconnect_task), 2)

    assert heard == [('Connection closed', False)]


@pytest.mark.parametrize(
    'payload',
    [
        {'type': 'request', 'seq': 1, 'command': 'rrext_ping'},
        {'type': 'request', 'seq': 2, 'command': 'rrext_process', 'arguments': {'data': b'abc'}},
    ],
)
async def test_send_times_out_at_socket_timeout_and_closes(monkeypatch, payload):
    """A stalled WebSocket send raises ConnectionError after CONST_SOCKET_TIMEOUT and tears down the socket."""
    from rocketride.core import transport_websocket as tw

    closed = asyncio.Event()
    heard = []

    async def on_disconnected(reason, has_error):
        heard.append((reason, has_error))

    class _StalledSendSocket(_Socket):
        async def recv(self):
            await asyncio.Event().wait()

        async def send(self, _data):
            await asyncio.Event().wait()

        async def close(self):
            closed.set()

    monkeypatch.setattr(tw, 'CONST_SOCKET_TIMEOUT', 0.05)
    transport = TransportWebSocket('ws://localhost:1')
    transport.bind(on_disconnected=on_disconnected)
    transport._websocket = _StalledSendSocket([])
    transport._connected = True
    transport._receive_task = asyncio.create_task(transport._run_receive_task())
    await asyncio.sleep(0)

    with pytest.raises(ConnectionError, match='Send timeout after 0.05 seconds'):
        await asyncio.wait_for(transport.send(payload), 1.5)

    assert transport.is_connected() is False
    assert transport._drain_task is not None
    await asyncio.wait_for(closed.wait(), 1.5)
    await asyncio.wait_for(transport._drain_task, 1.5)
    assert heard == [('Send timeout after 0.05 seconds', True)]


async def test_send_timeout_preserved_when_recv_exits_normally(monkeypatch):
    """If recv() returns right after a send timeout sets _connected=False, on_disconnected still reports the timeout."""
    from rocketride.core import transport_websocket as tw

    unblock_recv = asyncio.Event()
    heard = []

    async def on_disconnected(reason, has_error):
        heard.append((reason, has_error))

    class _RaceSocket(_Socket):
        async def recv(self):
            await unblock_recv.wait()
            return '{"type":"event","event":"noop","body":{}}'

        async def send(self, _data):
            await asyncio.Event().wait()

        async def close(self):
            unblock_recv.set()

    monkeypatch.setattr(tw, 'CONST_SOCKET_TIMEOUT', 0.05)
    transport = TransportWebSocket('ws://localhost:1')
    transport.bind(on_disconnected=on_disconnected)
    transport._websocket = _RaceSocket([])
    transport._connected = True
    transport._receive_task = asyncio.create_task(transport._run_receive_task())
    await asyncio.sleep(0)

    # Hold disconnect() from cancelling _receive_task until recv() has already exited the loop normally.
    real_disconnect = transport.disconnect

    def delayed_disconnect():
        unblock_recv.set()
        return real_disconnect()

    monkeypatch.setattr(transport, 'disconnect', delayed_disconnect)

    with pytest.raises(ConnectionError, match='Send timeout after 0.05 seconds'):
        await asyncio.wait_for(transport.send({'type': 'request', 'seq': 1, 'command': 'rrext_ping'}), 1.5)

    assert transport._drain_task is not None
    await asyncio.wait_for(transport._drain_task, 1.5)
    assert heard == [('Send timeout after 0.05 seconds', True)]


async def test_accept_preserves_send_timeout_reason(monkeypatch):
    """Server-side accept() preserves a send-timeout reason and error flag when the receive loop exits."""
    from rocketride.core import transport_websocket as tw

    connected = asyncio.Event()
    closed = asyncio.Event()
    heard = []

    async def on_connected(_info):
        connected.set()

    async def on_disconnected(reason, has_error):
        heard.append((reason, has_error))

    class _FakeServerSocket:
        client = type('Client', (), {'host': '127.0.0.1', 'port': 1234})()

        async def accept(self):
            pass

        async def receive(self):
            await closed.wait()
            return {'type': 'websocket.disconnect'}

        async def send_text(self, _message):
            await asyncio.Event().wait()

        async def close(self, code=1000, reason=None):
            closed.set()

    monkeypatch.setattr(tw, 'fastapi', True)
    monkeypatch.setattr(tw, 'WebSocket', _FakeServerSocket)
    monkeypatch.setattr(tw, 'CONST_SOCKET_TIMEOUT', 0.05)
    transport = TransportWebSocket('ws://localhost:1')
    transport.bind(on_connected=on_connected, on_disconnected=on_disconnected)
    accept_task = asyncio.create_task(transport.accept(_FakeServerSocket()))
    await asyncio.wait_for(connected.wait(), 1.5)

    with pytest.raises(ConnectionError, match='Send timeout after 0.05 seconds'):
        await asyncio.wait_for(transport.send({'type': 'event', 'event': 'noop', 'body': {}}), 1.5)

    await asyncio.wait_for(accept_task, 1.5)
    assert heard == [('Send timeout after 0.05 seconds', True)]


async def test_abort_ends_server_receive_when_close_hangs_and_socket_has_no_transport(monkeypatch):
    """abort() on an accepted socket whose close() never returns, and which has no .transport, still reports the disconnect."""
    from rocketride.core import transport_websocket as tw

    connected = asyncio.Event()
    heard = []

    async def on_connected(_info):
        connected.set()

    async def on_disconnected(reason, has_error):
        heard.append((reason, has_error))

    class _StalledServerSocket:
        """A Starlette-like socket of a peer that stopped reading: nothing arrives and close() never returns."""

        client = type('Client', (), {'host': '127.0.0.1', 'port': 1234})()

        async def accept(self):
            pass

        async def receive(self):
            await asyncio.Event().wait()

        async def send_text(self, _message):
            await asyncio.Event().wait()

        async def close(self, code=1000, reason=None):
            await asyncio.Event().wait()

    monkeypatch.setattr(tw, 'fastapi', True)
    monkeypatch.setattr(tw, 'WebSocket', _StalledServerSocket)
    monkeypatch.setattr(tw, 'CONST_WS_CLOSE_TIMEOUT', 0.05)
    socket = _StalledServerSocket()
    assert not hasattr(socket, 'transport')
    transport = TransportWebSocket('ws://localhost:1')
    transport.bind(on_connected=on_connected, on_disconnected=on_disconnected)
    accept_task = asyncio.create_task(transport.accept(socket))
    await asyncio.wait_for(connected.wait(), 1.5)

    transport.abort()

    await asyncio.wait_for(accept_task, 1.5)
    assert len(heard) == 1
