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

"""A caller's W3C trace context rides the frame that starts its request: a pipe's open, a one-frame send, a submit."""

import asyncio
from typing import Any, Dict, List

from rocketride.mixins.data import DataMixin

TRACEPARENT = '00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01'


class RecordingTransport:
    """Fake transport that records each frame's arguments and answers it the way a server would."""

    def __init__(self):
        """Start with nothing sent; the client is bound after construction."""
        self.client = None
        self.sent: List[Dict[str, Any]] = []

    def bind(self, **handlers):
        """Accept the client's handlers (unused)."""
        self.handlers = handlers

    def is_connected(self):
        """Always connected."""
        return True

    async def send(self, message):
        """Record the frame's arguments; an open answers a slot, every other frame an empty body."""
        arguments = message.get('arguments') or {}
        self.sent.append(dict(arguments))
        body = {'pipeId': 3, 'traceId': '1.1.9'} if arguments.get('subcommand') == 'open' else {}
        await self.client.on_receive({'type': 'response', 'request_seq': message['seq'], 'success': True, 'body': body})


def _client(one_frame: bool):
    """A client whose transport records every frame; ``one_frame`` is what the server said at login."""
    transport = RecordingTransport()
    client = DataMixin(module='TEST', transport=transport)
    transport.client = client
    client._connect_result = {'serverFeatures': ['process'] if one_frame else []}
    return client, transport


def test_a_pipes_traceparent_rides_its_open_and_no_later_frame():
    client, transport = _client(one_frame=False)

    async def run():
        pipe = await client.pipe('tok', mime_type='text/plain', traceparent=TRACEPARENT)
        await pipe.open()
        await pipe.write(b'hello')
        await pipe.close()

    asyncio.run(run())

    assert [frame['subcommand'] for frame in transport.sent] == ['open', 'write', 'close']
    assert transport.sent[0]['traceparent'] == TRACEPARENT
    assert all('traceparent' not in frame for frame in transport.sent[1:])


def test_a_send_carries_it_in_its_one_frame_or_on_its_pipes_open():
    for one_frame, first in ((True, 'process'), (False, 'open')):
        client, transport = _client(one_frame)
        asyncio.run(client.send('tok', 'hello', traceparent=TRACEPARENT))
        assert transport.sent[0]['subcommand'] == first and transport.sent[0]['traceparent'] == TRACEPARENT


def test_a_request_given_none_sends_none():
    for one_frame in (True, False):
        client, transport = _client(one_frame)
        asyncio.run(client.send('tok', 'hello'))
        assert all('traceparent' not in frame for frame in transport.sent)
