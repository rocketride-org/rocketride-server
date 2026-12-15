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
``chat()`` carries per-call parameter values, as ``send()`` and ``pipe()`` do.

A question names, for example, the conversation a memory node continues through a
per-call parameter. The cases read the values off the frame that takes the pipe, which
is what the server sees: the one ``process`` frame, or the open of a streamed pipe.
"""

import asyncio

import pytest

from rocketride.mixins.chat import ChatMixin
from rocketride.mixins.data import DataMixin
from rocketride.schema import Question

CONTROL_ID = '=control/' + '1234abcd' * 4

# The login answer of a server that runs a whole small request in one frame
ONE_FRAME_SERVER = {'serverFeatures': ['process']}


class _Client(ChatMixin, DataMixin):
    """The two mixins chat() uses, as the client composes them."""


class _Scripted:
    """Answer every request with success, and keep every frame that was sent."""

    def __init__(self) -> None:
        self.client = None
        self.sent: list = []

    def bind(self, **handlers) -> None:
        """Accept the client's callbacks; nothing here calls them."""

    def is_connected(self) -> bool:
        return True

    async def send(self, message) -> None:
        self.sent.append(message)
        body = {'pipeId': 7, 'controlId': CONTROL_ID}
        await self.client.on_receive({'type': 'response', 'request_seq': message['seq'], 'success': True, 'body': body})


@pytest.mark.parametrize('streamed', [False, True])
def test_chat_sends_its_params_on_the_frame_that_takes_the_pipe(streamed):
    transport = _Scripted()
    client = _Client(module='TEST', transport=transport)
    transport.client = client
    client._connect_result = {} if streamed else ONE_FRAME_SERVER
    question = Question()
    question.addQuestion('Which language do I prefer?')

    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(client.chat(token=CONTROL_ID, question=question, params={'session': 's1'}))
    finally:
        loop.close()

    arguments = transport.sent[0]['arguments']
    assert arguments['subcommand'] == ('open' if streamed else 'process')
    assert arguments['params'] == {'session': 's1'}
