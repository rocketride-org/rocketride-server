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

"""client.log.delete(): the arguments it sends. No server required.

The ``all`` flag goes to the server as the caller gave it, never through its
truthiness: the server refuses a flag that is not a boolean, where a string
``'false'`` taken as true would delete the whole stream. The TypeScript
client passes the flag through the same way.
"""

from unittest.mock import AsyncMock

import pytest

from rocketride.log import LogApi


def _api():
    """A LogApi over a client whose call() records the arguments it was sent."""
    client = AsyncMock()
    client.call = AsyncMock(return_value={'deletedSegments': 0})
    return LogApi(client), client


@pytest.mark.asyncio
async def test_a_flag_that_is_not_a_boolean_is_sent_as_given():
    """A string 'false' for ``all`` reaches the server as that string, beside the before time, for it to refuse."""
    api, client = _api()
    await api.delete('proj-1', 'chat_1', before_time=100.0, all='false')
    sent = client.call.await_args.kwargs
    assert (sent['all'], sent['beforeTime']) == ('false', 100.0)


@pytest.mark.asyncio
async def test_true_is_sent_and_the_default_sends_no_flag():
    """``all=True`` is sent as True, and a delete that does not pass ``all`` sends no flag at all."""
    api, client = _api()
    await api.delete('proj-1', 'chat_1', all=True)
    assert client.call.await_args.kwargs['all'] is True
    await api.delete('proj-1', 'chat_1', before_time=100.0)
    assert 'all' not in client.call.await_args.kwargs
