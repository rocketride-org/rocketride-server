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
``set_env`` gives the client's next login its credential, as TypeScript's ``setEnv`` does.

From the moment ``set_env`` is called, the map's ``ROCKETRIDE_APIKEY`` is the credential a login given none sends,
ahead of the ``auth`` the client was created with (TypeScript's order at login: ``credential ?? envCredential ??
config.auth``). A client on which it is never called resolves its credential as before.
"""

import asyncio

from rocketride import RocketRideClient


def _login_sends(client, credential=None):
    """
    Run the client's ``login()`` with the transport stood in, and return the credential it would authenticate with.

    Args:
        client: The client.
        credential: The credential passed to ``login()``, or None.

    Returns:
        str: The credential the auth request would carry.
    """
    sent = []

    async def attach(timeout=None):
        return None

    async def internal_login(timeout=None):
        sent.append(client._apikey)
        return {}

    client.is_attached = lambda: True
    client._internal_attach = attach
    client._internal_login = internal_login
    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(client.login(credential))
    finally:
        loop.close()
    assert len(sent) == 1
    return sent[0]


def test_set_env_gives_the_next_login_its_key_ahead_of_the_clients_auth():
    client = RocketRideClient(uri='http://127.0.0.1:9', auth='k1', env={})
    uri = client._uri
    client.set_env({'ROCKETRIDE_APIKEY': 'k2'})
    assert _login_sends(client) == 'k2'
    # The address is read once, when the client is created: set_env leaves it as it was
    assert client._uri == uri
    # A credential passed to login still wins
    assert _login_sends(client, 'k3') == 'k3'


def test_a_client_that_never_calls_set_env_logs_in_as_before(monkeypatch):
    monkeypatch.setenv('ROCKETRIDE_APIKEY', 'from-process')
    # The client's own auth wins over the environment's key
    assert _login_sends(RocketRideClient(uri='http://127.0.0.1:9', auth='k1', env={'ROCKETRIDE_APIKEY': 'k2'})) == 'k1'
    # With no auth, the key from its environment when it was created
    assert _login_sends(RocketRideClient(uri='http://127.0.0.1:9', env={'ROCKETRIDE_APIKEY': 'k2'})) == 'k2'
    # With neither, the process environment's
    assert _login_sends(RocketRideClient(uri='http://127.0.0.1:9', env={})) == 'from-process'


def test_an_unchanged_login_after_set_env_keeps_its_session():
    client = RocketRideClient(uri='http://127.0.0.1:9', auth='k1', env={})
    client.set_env({'ROCKETRIDE_APIKEY': 'k2'})
    calls = []

    async def attach(timeout=None):
        return None

    async def internal_login(timeout=None):
        calls.append(('login', client._apikey))
        # As the real login does: the server's userToken replaces the key, for reconnects
        client._authenticated = True
        client._connect_result = {'userToken': 'session-token'}
        client._apikey = 'session-token'
        return client._connect_result

    async def internal_logout():
        calls.append(('logout', None))
        client._authenticated = False

    async def login_twice():
        await client.login()
        await client.login()

    client.is_attached = lambda: True
    client._internal_attach = attach
    client._internal_login = internal_login
    client._internal_logout = internal_logout
    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(login_twice())
    finally:
        loop.close()

    # The second login sends the same key: it returns the session, without a logout or a second login
    assert calls == [('login', 'k2')]
    # and the reconnect token stays
    assert client._apikey == 'session-token'


def test_whitespace_around_the_key_is_never_sent(monkeypatch):
    # A .env saved on Windows, or a key mounted from a secret file, ends the value with a line break
    monkeypatch.setenv('ROCKETRIDE_APIKEY', 'from-process\r\n')
    assert _login_sends(RocketRideClient(uri='http://127.0.0.1:9', env={})) == 'from-process'
    assert _login_sends(RocketRideClient(uri='http://127.0.0.1:9', env={'ROCKETRIDE_APIKEY': ' k2\n'})) == 'k2'
    assert _login_sends(RocketRideClient(uri='http://127.0.0.1:9', auth='\tk1 ', env={})) == 'k1'
    client = RocketRideClient(uri='http://127.0.0.1:9', auth='k1', env={})
    client.set_env({'ROCKETRIDE_APIKEY': 'k3\n'})
    assert _login_sends(client) == 'k3'
    # Whitespace inside the key is part of it
    assert _login_sends(client, ' k 4 ') == 'k 4'


def test_set_env_without_the_key_falls_back_as_before(monkeypatch):
    monkeypatch.delenv('ROCKETRIDE_APIKEY', raising=False)
    client = RocketRideClient(uri='http://127.0.0.1:9', auth='k1', env={})
    client.set_env({'ROCKETRIDE_OTHER': 'x'})
    assert _login_sends(client) == 'k1'
    # A blank key is no key
    client.set_env({'ROCKETRIDE_APIKEY': '   '})
    assert _login_sends(client) == 'k1'
