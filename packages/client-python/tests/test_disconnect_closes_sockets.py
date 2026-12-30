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
``disconnect()`` leaves no socket open, whatever the last login's outcome.

A persistent client whose login the server refused stays attached: it opens a
socket again, without a login, so the public calls keep working. ``disconnect()``
closes that socket too, and after it the client opens none until it is asked to.
Mirrors the TypeScript SDK's disconnect-closes-sockets.test.ts.

No case waits on the clock: each awaits the work itself (the refused socket's
close, the reconnect task) and then counts sockets.
"""

import asyncio
from unittest.mock import patch

import pytest

from rocketride import RocketRideClient
from rocketride.core.exceptions import AuthenticationException

GOOD_KEY = 'rr_good'


class _Socket:
    """A socket to a server that answers a login and ends a connection whose login it refused."""

    instances: list = []
    #: When set, a new socket's connect() waits for it: the handshake has begun and not finished
    hold_connect = None

    def __init__(self, uri=None):
        self.callbacks = {}
        self.auths = []
        self.connecting = asyncio.Event()
        self._connected = False
        self._draining = False
        self._drain_task = None
        self._refused = False
        _Socket.instances.append(self)

    def bind(self, **callbacks):
        self.callbacks.update({name: handler for name, handler in callbacks.items() if handler is not None})

    async def connect(self, timeout=None):
        self.connecting.set()
        if _Socket.hold_connect is not None:
            await _Socket.hold_connect.wait()
        self._connected = True

    def is_connected(self):
        return self._connected

    def is_draining(self):
        return self._draining

    def get_connection_info(self):
        return 'ws://localhost:5565/task/service'

    async def send(self, message):
        if self._refused:
            return
        loop = asyncio.get_running_loop()
        reply = {'type': 'response', 'request_seq': message['seq'], 'command': message['command'], 'success': True}
        if message['command'] == 'auth':
            self.auths.append(message['arguments']['auth'])
            if message['arguments']['auth'] != GOOD_KEY:
                self._refused = True
                reply = {**reply, 'success': False, 'message': 'Invalid API key'}
            else:
                reply['body'] = {'userId': 'u-1'}
        loop.call_soon(lambda: asyncio.ensure_future(self.callbacks['on_receive'](reply)))

    def disconnect(self):
        self._draining = True
        if self._drain_task is None:
            self._drain_task = asyncio.ensure_future(self._close())
        return self._drain_task

    async def _close(self):
        await asyncio.sleep(0)
        self._connected = False
        self._draining = False
        await self.callbacks['on_disconnected']('Connection closed', False)


def _run(case):
    """Run one case on a loop of its own, with the client's sockets replaced by ``_Socket``."""
    _Socket.instances = []
    _Socket.hold_connect = None

    async def run():
        with patch('rocketride.mixins.connection.TransportWebSocket', _Socket):
            await case()

    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(run())
    finally:
        loop.close()


def _open_sockets():
    """The sockets the client has not closed."""
    return [socket for socket in _Socket.instances if socket.is_connected()]


async def _refused(persist):
    """
    A client whose login the server has just refused, with the refused socket closed.

    Args:
        persist: Whether the client reconnects by itself.

    Returns:
        RocketRideClient: The client.
    """
    client = RocketRideClient(uri='http://localhost:5565', auth='rr_bad', env={}, persist=persist)
    with pytest.raises(AuthenticationException, match='Invalid API key'):
        await client.connect()
    # The client closes the socket the server refused; wait for that close itself
    await _Socket.instances[0]._drain_task
    assert not _Socket.instances[0].is_connected()
    return client


async def _settle():
    """Let every callback already queued on the loop run."""
    for _ in range(20):
        await asyncio.sleep(0)


def _assert_nothing_left(client):
    """No socket is open, the client says so, and no reconnect is waiting to open one."""
    assert _open_sockets() == []
    assert client.is_connected() is False
    assert client.is_authenticated() is False
    timer = client._reconnect_timer
    assert timer is None or timer.done()


def test_disconnect_closes_the_socket_reopened_after_a_refused_login():
    async def case():
        client = await _refused(persist=True)
        # The persistent client attaches again, without a login
        await client._reconnect_timer
        assert len(_Socket.instances) == 2
        reopened = _Socket.instances[1]
        assert reopened.is_connected() and reopened.auths == []
        assert client.is_connected() is True

        await client.disconnect()
        await _settle()

        _assert_nothing_left(client)
        assert len(_Socket.instances) == 2

    _run(case)


def test_disconnect_during_the_reopen_leaves_no_socket_open():
    async def case():
        client = await _refused(persist=True)
        _Socket.hold_connect = asyncio.Event()
        # Wait for the reconnect to begin its handshake
        while len(_Socket.instances) < 2:
            await asyncio.sleep(0.01)
        reopening = _Socket.instances[1]
        await reopening.connecting.wait()

        await client.disconnect()
        # The server finishes the handshake after the disconnect
        _Socket.hold_connect.set()
        await _settle()

        _assert_nothing_left(client)
        assert len(_Socket.instances) == 2

    _run(case)


def test_disconnect_before_the_reopen_cancels_it():
    async def case():
        client = await _refused(persist=True)
        reconnect = client._reconnect_timer
        assert reconnect is not None and not reconnect.done()

        await client.disconnect()
        await asyncio.gather(reconnect, return_exceptions=True)
        await _settle()

        _assert_nothing_left(client)
        assert len(_Socket.instances) == 1

    _run(case)


def test_disconnect_leaves_nothing_open_for_a_client_that_does_not_persist():
    async def case():
        client = await _refused(persist=False)

        await client.disconnect()
        await _settle()

        _assert_nothing_left(client)
        assert len(_Socket.instances) == 1

    _run(case)


def test_a_connect_after_disconnect_opens_a_new_socket():
    async def case():
        client = await _refused(persist=True)
        await client._reconnect_timer
        await client.disconnect()
        await _settle()

        assert await client.connect(GOOD_KEY) == {'userId': 'u-1'}

        assert _open_sockets() == [_Socket.instances[2]]
        assert _Socket.instances[2].auths == [GOOD_KEY]
        await client.disconnect()
        await _settle()
        _assert_nothing_left(client)

    _run(case)
