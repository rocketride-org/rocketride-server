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
A pushed account (``apaext_account``) is what ``get_account_info()`` answers from then on.

The TypeScript client has always done so; the Python one kept the account of
its login (R02-C08-01-b1).
"""

import pytest

from rocketride import RocketRideClient
from rocketride.core.exceptions import AuthenticationException

KEY = 'rr_real_key'
SIGNED_IN = {'userId': 'user-1', 'userToken': KEY, 'apps': [], 'serverFeatures': ['oneFrameEvents']}
# As the server sends it: the whole account, its token blanked
PUSHED = {'userId': 'user-1', 'userToken': '', 'apps': [{'id': 'acme.clock', 'rung': 'personal'}]}


def _client(signed_in=SIGNED_IN, on_event=None):
    """A client as its login left it, with no transport."""
    client = RocketRideClient(uri='http://127.0.0.1:1', auth=KEY, env={}, on_event=on_event)
    client._dap_attempted = True
    client._connect_result = signed_in and dict(signed_in)
    return client


def _push(body=PUSHED):
    """The event frame of a pushed account."""
    return {'type': 'event', 'seq': 7, 'event': 'apaext_account', 'body': body}


async def test_a_push_is_the_account_from_then_on():
    """What the server does is said at login only: an update keeps it."""
    client = _client()
    await client.on_event(_push())
    account = client.get_account_info()
    assert account['apps'] == PUSHED['apps']
    assert account['serverFeatures'] == ['oneFrameEvents']


async def test_the_callers_handler_already_reads_the_new_account():
    """A handler told of the change asks the client for the account."""
    seen = []

    async def on_event(message):
        seen.append((message['event'], client.get_account_info()['apps']))

    client = _client(on_event=on_event)
    await client.on_event(_push())
    assert seen == [('apaext_account', PUSHED['apps'])]


async def test_a_blank_token_never_replaces_the_key():
    """The key is what a reconnect signs in with."""
    client = _client()
    await client.on_event(_push())
    assert client.get_apikey() == KEY


async def test_a_blank_token_keeps_the_signed_in_one_in_the_account():
    """A caller reading the account's token after a push reads the one it signed in with, as before the push."""
    client = _client()
    await client.on_event(_push())
    assert client.get_account_info()['userToken'] == KEY


async def test_an_edit_of_the_answered_account_never_becomes_the_key():
    """The account a caller is given is not where the key comes from: a blank push keeps the key."""
    client = _client()
    client.get_account_info()['userToken'] = 'rr_edited'
    await client.on_event(_push())
    assert client.get_apikey() == KEY


async def test_a_token_that_is_sent_is_kept():
    """As the TypeScript client does."""
    client = _client()
    await client.on_event(_push({**PUSHED, 'userToken': 'rr_rotated'}))
    assert client.get_apikey() == 'rr_rotated'
    assert client.get_account_info()['userToken'] == 'rr_rotated'


async def test_a_push_while_signed_out_brings_no_account_back():
    """One that was on its way when the client signed out."""
    client = _client(signed_in=None)
    await client.on_event(_push())
    assert client.get_account_info() is None
    assert client.get_apikey() == KEY


@pytest.mark.parametrize('body', [None, 'text', []])
async def test_a_push_that_is_no_account_changes_nothing(body):
    """The account stays as the login gave it."""
    client = _client()
    await client.on_event(_push(body))
    assert client.get_account_info() == SIGNED_IN


async def test_every_other_event_leaves_the_account():
    """Only the account push is one."""
    client = _client()
    await client.on_event({**_push(), 'event': 'apaevt_deploy'})
    assert client.get_account_info() == SIGNED_IN


async def test_a_server_that_names_no_features_gets_none_added():
    """An older server: the key is absent, not empty."""
    client = _client({'userId': 'user-1', 'userToken': KEY, 'apps': []})
    await client.on_event(_push())
    assert 'serverFeatures' not in client.get_account_info()


def _logging_in(pushes, answer):
    """A client whose login answers ``answer``; each of ``pushes`` is handled before login() stores it."""
    client = _client(signed_in=None)

    async def request(message, timeout=None):
        # Its own task per frame: a push sent just after the answer can be handled first
        for body in pushes:
            await client.on_event(_push(body))
        return answer

    client.request = request
    return client


def _accepted(body=SIGNED_IN):
    """The server's answer to a login it accepted."""
    return {'type': 'response', 'command': 'auth', 'success': True, 'body': dict(body)}


async def test_a_push_handled_before_login_stores_its_answer_is_not_lost():
    """It is applied once the answer is stored, with the same rules: the login's features and token stay."""
    client = _logging_in([PUSHED], _accepted())
    await client._internal_login()
    account = client.get_account_info()
    assert account['apps'] == PUSHED['apps']
    assert account['serverFeatures'] == ['oneFrameEvents']
    assert account['userToken'] == KEY
    assert client.get_apikey() == KEY


async def test_the_newest_push_during_a_login_is_the_one_kept():
    """Two pushes on the way: the later one is the account."""
    newer = {**PUSHED, 'apps': [{'id': 'acme.clock'}, {'id': 'acme.notes'}]}
    client = _logging_in([PUSHED, newer], _accepted())
    await client._internal_login()
    assert client.get_account_info()['apps'] == newer['apps']


async def test_a_push_for_another_user_during_a_login_is_not_applied():
    """Only the account of the user who logged in."""
    client = _logging_in([{**PUSHED, 'userId': 'user-2'}], _accepted())
    await client._internal_login()
    assert client.get_account_info() == SIGNED_IN


async def test_a_push_during_a_refused_login_brings_no_account():
    """The login failed: there is no account, and the push is gone with it."""
    client = _logging_in([PUSHED], {'type': 'response', 'command': 'auth', 'success': False, 'message': 'no'})
    with pytest.raises(AuthenticationException):
        await client._internal_login()
    assert client.get_account_info() is None
    # The next login does not find it either
    client.request = _logging_in([], _accepted()).request
    await client._internal_login()
    assert client.get_account_info() == SIGNED_IN
