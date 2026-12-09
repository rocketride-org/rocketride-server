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
What type ``send()`` opens the pipe as, which the documentation has always promised it detects.

A string with no ``mimetype`` opened the pipe as ``application/octet-stream`` -- the pipe's own
default, for data nothing has looked at -- so a node that branches on text took the branch for
bytes, on the one call shape where the type is not a guess: a str IS text, and ``send()`` has just
encoded it as UTF-8. These cases read the type off the open frame, which is what the server sees,
rather than off the DataPipe's field.
"""

import asyncio

from rocketride.mixins.data import DataMixin

CONTROL_ID = '=control/' + '1234abcd' * 4


class _Scripted:
    """Answer open, write and close, and keep every frame that was sent."""

    def __init__(self) -> None:
        self.client = None
        self.sent: list = []

    def bind(self, **handlers) -> None:
        """Accept the client's callbacks; nothing here calls them."""

    def is_connected(self) -> bool:
        return True

    async def send(self, message) -> None:
        self.sent.append(message)
        response = {
            'type': 'response',
            'request_seq': message['seq'],
            'success': True,
            'body': {'pipeId': 7, 'controlId': CONTROL_ID},
        }
        await self.client.on_receive(response)


def _open_frame_type(data, mimetype=None):
    """Send one payload and return the ``mimeType`` the open frame carried."""
    transport = _Scripted()
    client = DataMixin(module='TEST', transport=transport)
    transport.client = client

    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(client.send('acme.docBrain', data, mimetype=mimetype))
    finally:
        loop.close()

    assert transport.sent[0]['arguments']['subcommand'] == 'open'
    return transport.sent[0]['arguments']['mimeType']


def test_a_string_is_sent_as_text():
    """The promise the docstring makes ("auto-detected if not specified"), kept."""
    assert _open_frame_type('Analyse this text for sentiment') == 'text/plain'


def test_an_explicit_type_still_wins_over_the_detection():
    """Detection is a default, not an override: a caller who names the type is obeyed."""
    assert _open_frame_type('{"name": "John"}', 'application/json') == 'application/json'


def test_bytes_are_still_sent_as_octet_stream():
    """Nothing can be detected from bytes without reading them, so the old default stands.

    The control for the case above: the detection must not widen into "everything is text".
    """
    assert _open_frame_type(b'\x00\x01\x02binary') == 'application/octet-stream'


def test_a_pipe_opened_with_no_type_is_still_octet_stream():
    """``pipe()`` is opened before anything is written, so it has nothing to detect from.

    The second control: this change is about the one entry point that holds the payload already.
    """
    transport = _Scripted()
    client = DataMixin(module='TEST', transport=transport)
    transport.client = client

    loop = asyncio.new_event_loop()
    try:

        async def run():
            pipe = await client.pipe('acme.docBrain')
            await pipe.open()

        loop.run_until_complete(run())
    finally:
        loop.close()

    assert transport.sent[0]['arguments']['mimeType'] == 'application/octet-stream'
