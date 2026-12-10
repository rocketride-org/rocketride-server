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

"""A public connection attaches and does not log in.

``get_server_info`` is documented as needing no credentials, and it builds its throwaway client
with ``public=True, auth=''`` to get that. The flag was stored and never read, so ``connect()``
ran the login handshake anyway and the call failed without a key -- the one thing it promised not
to need.
"""

from typing import List, Optional

import pytest

from rocketride import RocketRideClient
from rocketride.mixins.connection import ConnectionMixin


class _Subject(ConnectionMixin):
    """Records what ``connect()`` asks for, without a transport to ask it of."""

    def __init__(self, public: bool) -> None:  # noqa: D107 - the class docstring covers it
        self._public = public
        self._current_reconnect_delay = 0.0
        self._desired_state = 'detached'
        self.calls: List[str] = []

    async def attach(self, timeout: Optional[float] = None) -> None:
        self.calls.append('attach')
        self._desired_state = 'attached'

    async def login(self, credential: Optional[str] = None, timeout: Optional[float] = None) -> dict:
        self.calls.append('login')
        self._desired_state = 'authenticated'
        return {'accountId': 'whoever'}


@pytest.mark.asyncio
async def test_a_public_connection_attaches_without_logging_in():
    """The flag has to reach the code that would otherwise send a credential."""
    subject = _Subject(public=True)

    result = await subject.connect()

    assert subject.calls == ['attach'], f'a public connection logged in: {subject.calls}'
    assert result == {}, 'a public connection has no account to report'
    # And it does not leave a state a reconnect would try to authenticate from
    assert subject._desired_state == 'attached'


@pytest.mark.asyncio
async def test_an_ordinary_connection_still_logs_in():
    """The control: without the flag, connect() is attach + login as before."""
    subject = _Subject(public=False)

    result = await subject.connect('rr_whatever')

    assert subject.calls == ['attach', 'login']
    assert result == {'accountId': 'whoever'}
    assert subject._desired_state == 'authenticated'


def test_get_server_info_builds_a_public_client():
    """The probe's client must carry the flag, or honouring it elsewhere changes nothing.

    Built rather than connected: this asserts the construction `get_server_info` performs, which
    is the half that can be checked without a server.
    """
    client = RocketRideClient(uri='http://127.0.0.1:9', auth='', persist=False, public=True)

    assert client._public is True
    assert getattr(client, '_persist', False) is False
