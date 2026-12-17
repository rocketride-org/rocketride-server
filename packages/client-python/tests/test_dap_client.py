import asyncio

import pytest

from rocketride.core.dap_client import DAPClient


class FailingSendTransport:
    def __init__(self):
        self.send_count = 0
        self.handlers = {}

    def bind(self, **handlers):
        self.handlers = handlers

    def is_connected(self):
        return True

    async def send(self, message):
        self.send_count += 1
        raise RuntimeError('send failed')


class SilentTransport:
    def bind(self, **handlers):
        pass

    def is_connected(self):
        return True

    async def send(self, message):
        pass


@pytest.mark.parametrize('timeout', [1, 1.0])
def test_request_timeout_says_request_timed_out_after_ms(timeout):
    """A request the server never answers raises asyncio.TimeoutError('Request timed out after 1ms'), as TypeScript does."""

    async def run_test():
        client = DAPClient(module='TEST', transport=SilentTransport())

        with pytest.raises(asyncio.TimeoutError) as raised:
            await client.request({'type': 'request', 'command': 'example', 'seq': 7}, timeout=timeout)

        assert str(raised.value) == 'Request timed out after 1ms'
        assert client._pending_requests == {}

    asyncio.run(run_test())


def test_request_cleans_pending_request_when_send_fails():
    async def run_test():
        transport = FailingSendTransport()
        client = DAPClient(module='TEST', transport=transport)

        with pytest.raises(ConnectionError, match='Could not send request'):
            await client.request({'type': 'request', 'command': 'example', 'seq': 42})

        assert transport.send_count == 1
        assert client._pending_requests == {}

    asyncio.run(run_test())


class StalledSendTransport:
    """A socket whose peer has stopped reading: the send waits for buffer space that never comes."""

    def __init__(self):
        self.sends = 0

    def bind(self, **handlers):
        pass

    def is_connected(self):
        return True

    async def send(self, message):
        self.sends += 1
        await asyncio.Event().wait()


@pytest.mark.parametrize('configured', ['client', 'call'])
def test_the_request_timeout_bounds_a_send_the_server_never_takes(configured):
    """A ``request_timeout`` covers the whole request, its transmit included, as TypeScript's timer does."""

    async def run_test():
        transport = StalledSendTransport()
        client = DAPClient(
            module='TEST', transport=transport, **({'request_timeout': 50} if configured == 'client' else {})
        )

        # The outer bound only keeps a regression from hanging the suite; the client's own bound must fire first
        with pytest.raises(asyncio.TimeoutError) as raised:
            await asyncio.wait_for(
                client.request(
                    {'type': 'request', 'command': 'example', 'seq': 9}, timeout=50 if configured == 'call' else None
                ),
                timeout=2,
            )

        assert str(raised.value) == 'Request timed out after 50ms', 'the request was not bounded by its own timeout'
        assert transport.sends == 1
        assert client._pending_requests == {}

    asyncio.run(run_test())


async def test_with_no_connection_a_request_says_not_connected():
    """Before connect or after a disconnect (no transport): RuntimeError('Server is not connected'), as TypeScript."""
    client = DAPClient(module='TEST', transport=None)

    with pytest.raises(RuntimeError, match='^Server is not connected$'):
        await client.request({'type': 'request', 'command': 'ping', 'seq': 1})

    assert client._pending_requests == {}
