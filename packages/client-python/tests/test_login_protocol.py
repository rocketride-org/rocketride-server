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
    with pytest.raises(AuthenticationException, match='protocol 3') as refused:
        _login(refusal)
    # The server's code reaches the caller, as in TypeScript
    assert refused.value.code == 'TASK_VERSION_MISMATCH'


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


class _SlowHandshakeSocket(_ServerSocket):
    """A server socket whose handshake takes a moment, so a detach can arrive while it is still connecting."""

    async def connect(self, timeout=None):
        await asyncio.sleep(0.05)
        self._connected = True


@pytest.mark.parametrize(
    'call, kwargs, start',
    [
        ('login', {}, None),
        ('connect', {}, None),
        ('login', {'uri': 'http://localhost:5566'}, None),
        ('login', {'uri': 'http://localhost:5566'}, 'connect'),
        ('login', {'credential': 'rr_other'}, 'connect'),
    ],
)
def test_a_disconnect_during_the_handshake_cancels_the_login(call, kwargs, start):
    """
    A disconnect() that returns while a login's socket is still connecting leaves the client detached.

    Failed first: the detach found no connected socket to close, so the login went on, opened it and signed in.
    A row with a start has a socket open: its disconnect() lands while the login still closes or signs out of that one.
    """
    from unittest.mock import patch

    _ServerSocket.instances = []
    client = RocketRideClient(uri='http://localhost:5565', auth=GOOD_KEY, env={}, persist=False)

    async def run():
        with patch('rocketride.mixins.connection.TransportWebSocket', _SlowHandshakeSocket):
            if start:
                await getattr(client, start)()
            login = asyncio.ensure_future(getattr(client, call)(**kwargs))
            await asyncio.sleep(0 if start else 0.01)
            await client.disconnect()
            with pytest.raises(ConnectionError, match='Disconnected by request'):
                await login
            await asyncio.sleep(0.1)
            assert (client.is_attached(), client.is_authenticated()) == (False, False)

    asyncio.run(run())
    assert [socket.auths for socket in _ServerSocket.instances] == [[GOOD_KEY] if start == 'connect' else []]


def test_a_request_once_disconnect_has_begun_is_refused_by_name():
    """disconnect() begins the close at once, so a request made meanwhile is refused, not sent behind a deauth."""
    from unittest.mock import patch

    _ServerSocket.instances = []
    client = RocketRideClient(uri='http://localhost:5565', auth=GOOD_KEY, env={}, persist=False)
    sent = []

    async def run():
        with patch('rocketride.mixins.connection.TransportWebSocket', _ServerSocket):
            await client.connect()
            socket = _ServerSocket.instances[0]
            send = socket.send

            async def record(message):
                sent.append(message['command'])
                await send(message)

            socket.send = record
            closing = asyncio.ensure_future(client.disconnect())
            await asyncio.sleep(0)
            request = {'type': 'request', 'command': 'rrext_ping', 'seq': client._next_seq(), 'arguments': {}}
            with pytest.raises(ConnectionError, match='Connection is closing'):
                await client.request(request)
            await closing

    asyncio.run(run())
    assert sent == []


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


class _HoldingSocket(_ServerSocket):
    """
    A server socket that can keep its answers to monitor requests back until the test releases them.

    While ``hold`` is set, a ``rrext_monitor`` request is recorded and left unanswered, which is a
    reconnect whose login was accepted and whose monitor restore is still under way.
    """

    hold = False
    held: list = []

    def __init__(self, uri=None):
        super().__init__(uri)
        self.monitors = []

    async def send(self, message):
        if message['command'] != 'rrext_monitor':
            await super().send(message)
            return
        self.monitors.append(message['arguments']['token'])
        reply = {'type': 'response', 'request_seq': message['seq'], 'command': 'rrext_monitor', 'success': True}

        def answer():
            asyncio.ensure_future(self.callbacks['on_receive'](reply))

        if _HoldingSocket.hold:
            _HoldingSocket.held.append(answer)
        else:
            asyncio.get_running_loop().call_soon(answer)


def test_a_login_during_a_reconnects_monitor_restore_leaves_the_restore_running():
    """
    A login with the same credential, made while a reconnect restores the monitors, does not cancel that restore.

    The reconnect has logged in and waits for the answer to its first monitor request when ``login()`` is
    called. That call returns the reconnect's login as its own, so the reconnect has to finish what the login
    owes: the second monitor's request and the caller's ``on_connected``.

    Failed first: ``login()`` cancelled the reconnect as if it were still sleeping before its attempt, so the
    new connection was asked for ``a`` only and ``on_connected`` ran once, for the first login alone.
    """
    from unittest.mock import patch

    _ServerSocket.instances = []
    _HoldingSocket.hold = False
    _HoldingSocket.held = []
    connected = []

    async def on_connected(info):
        connected.append(info)

    client = RocketRideClient(
        uri='http://localhost:5565', auth=GOOD_KEY, env={}, persist=True, on_connected=on_connected
    )

    async def until(condition, what):
        """Give the loop turns until ``condition`` holds, at most 2 s."""
        for _ in range(200):
            if condition():
                return
            await asyncio.sleep(0.01)
        pytest.fail(f'never happened: {what}')

    async def run():
        with patch('rocketride.mixins.connection.TransportWebSocket', _HoldingSocket):
            await client.login()
            await client.add_monitor({'token': 'a'}, ['summary'])
            await client.add_monitor({'token': 'b'}, ['summary'])
            first = _ServerSocket.instances[0]
            assert first.monitors == ['a', 'b'] and len(connected) == 1

            # The connection drops, and the reconnect's monitor answers are kept back
            _HoldingSocket.hold = True
            first.disconnect()
            await until(
                lambda: len(_ServerSocket.instances) == 2 and _ServerSocket.instances[1].monitors == ['a'],
                'the reconnect asking for its first monitor',
            )
            second = _ServerSocket.instances[1]
            assert client.is_authenticated(), 'the reconnect had not logged in'
            reconnect = client._reconnect_timer
            assert reconnect is not None and not reconnect.done(), 'the reconnect was not mid-restore'

            # Same credential, while the restore waits for the answer about `a`
            assert await asyncio.wait_for(client.login(), timeout=2) == {'userId': 'u-1'}
            # A cancelled retry is dropped from the field at once, so this is the cancellation itself
            assert client._reconnect_timer is reconnect, 'the login cancelled the reconnect mid-restore'

            _HoldingSocket.hold = False
            for answer in _HoldingSocket.held:
                answer()
            await until(reconnect.done, 'the reconnect finishing')
            assert not reconnect.cancelled(), 'the reconnect was cancelled'

            assert second.monitors == ['a', 'b'], 'the second monitor was never asked for again'
            assert len(connected) == 2, 'on_connected did not run for the reconnect'
            assert second.auths == [GOOD_KEY], 'the login sent a second auth on the reconnected socket'
            assert client._reconnect_timer is None
            await client.disconnect()

    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(run())
    finally:
        loop.close()
