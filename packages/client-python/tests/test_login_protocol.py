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

"""The login names the wire protocol: the ``auth`` arguments carry ``protocol: 2``."""

import asyncio

import pytest

import rocketride
from rocketride import RocketRideClient
from rocketride.core.constants import WIRE_PROTOCOL
from rocketride.core.exceptions import AuthenticationException


def _login(response):
    """
    Run the client's login against a scripted ``auth`` response.

    Args:
        response: The DAP response the server answers the ``auth`` request with.

    Returns:
        dict: The ``auth`` request the client sent.
    """
    client = RocketRideClient(uri='http://localhost:5565', auth='rr_key', env={})
    sent = []

    async def request(message, timeout=None):
        sent.append(message)
        return response

    client.request = request

    async def run():
        try:
            await client._internal_login()
        finally:
            assert len(sent) == 1

    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(run())
    finally:
        loop.close()
    return sent[0]


def test_the_sdk_speaks_protocol_2():
    """The constant is the protocol major the server of this release speaks."""
    assert WIRE_PROTOCOL == 2


def test_login_arguments_carry_the_protocol():
    """Every login sends ``protocol`` beside the credential and the client identity."""
    request = _login({'type': 'response', 'command': 'auth', 'success': True, 'body': {}})

    assert request['command'] == 'auth'
    arguments = request['arguments']
    assert arguments['protocol'] == 2
    assert type(arguments['protocol']) is int
    assert arguments['auth'] == 'rr_key'
    # The client sends its own version when it has one; a dev build's package
    # has none (``__version__`` is ''), and then the login leaves the field out
    if rocketride.__version__:
        assert arguments['clientVersion'] == rocketride.__version__
    else:
        assert 'clientVersion' not in arguments


def test_a_client_without_a_version_leaves_it_out_of_the_login(monkeypatch):
    """A dev build's package has no version (``__version__`` is ''): the login still names the protocol."""
    monkeypatch.setattr(rocketride, '__version__', '')
    request = _login({'type': 'response', 'command': 'auth', 'success': True, 'body': {}})

    arguments = request['arguments']
    assert arguments['protocol'] == 2 and arguments['auth'] == 'rr_key'
    assert 'clientVersion' not in arguments


def test_a_refused_protocol_fails_the_login():
    """A server that does not speak the protocol refuses the login; the client raises."""
    refusal = {
        'type': 'response',
        'command': 'auth',
        'success': False,
        'message': 'This server speaks protocol 3; the client sent protocol 2',
        'code': 'TASK_VERSION_MISMATCH',
    }
    with pytest.raises(AuthenticationException, match='protocol 3'):
        _login(refusal)


GOOD_KEY = 'rr_good'


class _ServerSocket:
    """
    A socket to a server that ends a connection once it has refused its login, as the task server's ``on_auth`` does.

    The refusal is answered first; the close follows a moment later, as the server's drain closes the socket after
    its handlers finish. Until then the socket is still open, and the server discards whatever arrives on it.
    """

    instances: list = []

    def __init__(self, uri=None):
        self.callbacks = {}
        self.auths = []
        self._connected = False
        self._draining = False
        self._drain_task = None
        self._refused = False
        _ServerSocket.instances.append(self)

    def bind(self, **callbacks):
        # Later binds replace a callback, as TransportBase.bind does
        self.callbacks.update({name: handler for name, handler in callbacks.items() if handler is not None})

    async def connect(self, timeout=None):
        self._connected = True

    def is_connected(self):
        return self._connected

    def is_draining(self):
        return self._draining

    def get_connection_info(self):
        return 'ws://localhost:5565/task/service'

    async def send(self, message):
        # A server closing the connection discards what arrives meanwhile
        if self._refused:
            return
        loop = asyncio.get_running_loop()
        reply = {'type': 'response', 'request_seq': message['seq'], 'command': message['command'], 'success': True}
        if message['command'] == 'auth':
            self.auths.append(message['arguments']['auth'])
            if message['arguments']['auth'] != GOOD_KEY:
                # Refused: the answer goes out, then the server closes the connection
                self._refused = True
                reply = {**reply, 'success': False, 'message': 'Invalid API key'}
                loop.call_later(0.05, self.disconnect)
            else:
                reply['body'] = {'userId': 'u-1'}
        loop.call_soon(lambda: asyncio.ensure_future(self.callbacks['on_receive'](reply)))

    def disconnect(self):
        """Close once, whoever asks first: the client, or the server after a refusal."""
        self._draining = True
        if self._drain_task is None:
            self._drain_task = asyncio.ensure_future(self._close())
        return self._drain_task

    async def _close(self):
        await asyncio.sleep(0)
        self._connected = False
        self._draining = False
        await self.callbacks['on_disconnected']('Connection closed', False)


@pytest.mark.parametrize('persist', [False, True])
def test_a_login_right_after_a_refused_one_succeeds(persist):
    """
    The server ends the connection after refusing a login, so the next login opens a new one.

    Not the socket being closed: the server discards whatever arrives on it, so a credential sent there is never
    answered.
    """
    from unittest.mock import patch

    _ServerSocket.instances = []
    client = RocketRideClient(uri='http://localhost:5565', auth='rr_bad', env={}, persist=persist)

    async def run():
        with patch('rocketride.mixins.connection.TransportWebSocket', _ServerSocket):
            with pytest.raises(AuthenticationException, match='Invalid API key'):
                await client.login()
            # At once, as a caller retrying with the right key does
            try:
                result = await asyncio.wait_for(client.login(GOOD_KEY), timeout=2)
            except (ConnectionError, asyncio.TimeoutError) as error:
                pytest.fail(f'the login after a refused one failed: {type(error).__name__}: {error}')
            assert result == {'userId': 'u-1'}
            assert client.is_authenticated()
            await client.disconnect()

    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(run())
    finally:
        loop.close()

    # One socket per login: the refused one was not used again
    assert [socket.auths for socket in _ServerSocket.instances] == [['rr_bad'], [GOOD_KEY]]


def test_a_persistent_client_never_sends_a_refused_key_again():
    """
    After a refused login a persistent client stays attached and reconnects without logging in, as TypeScript does.

    The refused key is refused again on every connection; sending it there only spends the server's attempts.
    """
    from unittest.mock import patch

    _ServerSocket.instances = []
    client = RocketRideClient(uri='http://localhost:5565', auth='rr_bad', env={}, persist=True)

    async def run():
        with patch('rocketride.mixins.connection.TransportWebSocket', _ServerSocket):
            with pytest.raises(AuthenticationException, match='Invalid API key'):
                await client.login()
            # Past the 250 ms reconnect delay, so a reconnect that logs in has had its chance to
            await asyncio.sleep(0.75)
            await client.detach()

    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(run())
    finally:
        loop.close()

    # One auth in all, over every socket the client opened
    assert [key for socket in _ServerSocket.instances for key in socket.auths] == ['rr_bad']


def test_logout_gives_up_on_a_silent_server_after_5_s():
    """The deauth request waits at most 5000 ms, as TypeScript's best-effort deauth does; the client is logged out either way."""
    client = RocketRideClient(uri='http://localhost:5565', auth='rr_key', env={})
    client._authenticated = True
    client._transport = type('Connected', (), {'is_connected': lambda self: True})()
    timeouts = []

    async def request(message, timeout=None):
        timeouts.append(timeout)
        raise asyncio.TimeoutError()

    client.request = request
    asyncio.run(client._internal_logout())

    assert timeouts == [5000]
    assert client.is_authenticated() is False
