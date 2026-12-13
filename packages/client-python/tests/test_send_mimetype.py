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
encoded it as UTF-8. These cases read the type off the frame that takes the pipe, which is what the
server sees, rather than off the DataPipe's field: the one ``process`` frame a small payload goes
in, and the open frame of the pipe a client streams through against a server that does not know
that request.
"""

import asyncio

import pytest

from rocketride.mixins.data import DataMixin

CONTROL_ID = '=control/' + '1234abcd' * 4

# The login answer of a server that runs a whole small request in one frame
ONE_FRAME_SERVER = {'serverFeatures': ['process']}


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


def _frame_type(data, mimetype=None, streamed=False):
    """
    Send one payload and return the ``mimeType`` of the frame that takes the pipe.

    Args:
        data: The payload.
        mimetype: The type the caller names, or None.
        streamed: True for a client that streams through a pipe (its server does not know the
            one-frame request): the frame is the pipe's open. Otherwise it is the ``process`` frame.
    """
    transport = _Scripted()
    client = DataMixin(module='TEST', transport=transport)
    transport.client = client
    client._connect_result = {} if streamed else ONE_FRAME_SERVER

    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(client.send('acme.docBrain', data, mimetype=mimetype))
    finally:
        loop.close()

    assert transport.sent[0]['arguments']['subcommand'] == ('open' if streamed else 'process')
    return transport.sent[0]['arguments']['mimeType']


@pytest.mark.parametrize('streamed', [False, True])
def test_a_string_is_sent_as_text(streamed):
    """The promise the docstring makes ("auto-detected if not specified"), kept."""
    assert _frame_type('Analyse this text for sentiment', streamed=streamed) == 'text/plain'


@pytest.mark.parametrize('streamed', [False, True])
def test_an_explicit_type_still_wins_over_the_detection(streamed):
    """Detection is a default, not an override: a caller who names the type is obeyed."""
    assert _frame_type('{"name": "John"}', 'application/json', streamed=streamed) == 'application/json'


@pytest.mark.parametrize('streamed', [False, True])
def test_bytes_are_still_sent_as_octet_stream(streamed):
    """Nothing can be detected from bytes without reading them, so the old default stands.

    The control for the case above: the detection must not widen into "everything is text".
    """
    assert _frame_type(b'\x00\x01\x02binary', streamed=streamed) == 'application/octet-stream'


def test_a_small_payload_goes_in_one_frame_with_its_data():
    """What an open, a write and a close carried, in the one request: the object info, the type and the data."""
    transport = _Scripted()
    client = DataMixin(module='TEST', transport=transport)
    transport.client = client
    client._connect_result = ONE_FRAME_SERVER

    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(client.send(CONTROL_ID, 'hello', {'name': 'q'}, params={'tone': 'dry'}))
    finally:
        loop.close()

    assert len(transport.sent) == 1
    arguments = transport.sent[0]['arguments']
    assert arguments['subcommand'] == 'process' and arguments['token'] == CONTROL_ID
    assert arguments['object'] == {'name': 'q', 'size': 5} and arguments['data'] == b'hello'
    assert arguments['params'] == {'tone': 'dry'}


@pytest.mark.parametrize('answer', [None, {}, {'serverFeatures': []}, {'serverFeatures': ['other']}])
def test_a_server_that_does_not_name_the_request_is_never_sent_it(answer):
    """An older server would refuse the frame, or resolve its token as no open is: the payload streams."""
    transport = _Scripted()
    client = DataMixin(module='TEST', transport=transport)
    transport.client = client
    client._connect_result = answer

    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(client.send('acme.docBrain', 'one'))
    finally:
        loop.close()

    assert [message['arguments']['subcommand'] for message in transport.sent] == ['open', 'write', 'close']


class _Starting(_Scripted):
    """A pipeline whose data listener is still binding: the first ``failures`` frames find no one there."""

    def __init__(self, failures: int, message: str = 'Connect call failed') -> None:
        super().__init__()
        self.failures = failures
        self.message = message

    async def send(self, message) -> None:
        if len(self.sent) >= self.failures:
            await super().send(message)
            return
        self.sent.append(message)
        await self.client.on_receive(
            {'type': 'response', 'request_seq': message['seq'], 'success': False, 'message': self.message}
        )


def _send_to(transport):
    """Send one small payload to a one-frame server over ``transport``; return the result or the error."""
    from rocketride.mixins import data as data_module

    client = DataMixin(module='TEST', transport=transport)
    transport.client = client
    client._connect_result = ONE_FRAME_SERVER

    loop = asyncio.new_event_loop()
    backoff = data_module._PIPE_OPEN_RETRY_BACKOFF_SECONDS
    data_module._PIPE_OPEN_RETRY_BACKOFF_SECONDS = 0
    try:
        return loop.run_until_complete(client.send(CONTROL_ID, 'hello'))
    except Exception as error:
        return error
    finally:
        data_module._PIPE_OPEN_RETRY_BACKOFF_SECONDS = backoff
        loop.close()


def test_a_one_frame_request_to_a_listener_still_starting_is_sent_once_more():
    """What a pipe's open does for the same answer: the frame never reached the pipeline, so nothing ran."""
    transport = _Starting(failures=1)

    assert _send_to(transport) == {'pipeId': 7, 'controlId': CONTROL_ID}
    assert [message['arguments']['subcommand'] for message in transport.sent] == ['process', 'process']
    # Each attempt is a request of its own
    assert transport.sent[0]['seq'] != transport.sent[1]['seq']


def test_a_one_frame_request_is_not_sent_a_third_time_nor_again_for_any_other_failure():
    """The retry is one, and only for the listener's own signature: any other refusal may have run."""
    from rocketride.core import PipeException

    starting = _Starting(failures=5)
    assert isinstance(_send_to(starting), PipeException) and len(starting.sent) == 2

    refused = _Starting(failures=5, message='the parser refused it')
    error = _send_to(refused)
    assert isinstance(error, PipeException) and 'the parser refused it' in str(error) and len(refused.sent) == 1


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


# ---------------------------------------------------------------------------
# submit()'s INLINE request carries the same rule
# ---------------------------------------------------------------------------


class _SubmitScripted:
    """Answer ``rrext_submit`` and keep every frame, so the request can be read off the wire."""

    def __init__(self) -> None:
        self.client = None
        self.sent: list = []

    def bind(self, **handlers) -> None:
        """Accept the client's callbacks; nothing here calls them."""

    def is_connected(self) -> bool:
        return True

    async def send(self, message) -> None:
        self.sent.append(message)
        await self.client.on_receive(
            {
                'type': 'response',
                'request_seq': message['seq'],
                'success': True,
                'body': {'token': CONTROL_ID, 'address': 'acme.docBrain.src'},
            }
        )


def _submit_arguments(data, mimetype=None):
    """Submit one inline payload and return the arguments the request carried."""
    from rocketride.mixins.execution import ExecutionMixin

    transport = _SubmitScripted()
    client = ExecutionMixin(module='TEST', transport=transport)
    # The real client gains this from the events mixin; this one is the execution half alone,
    # and ``submit()`` reads it on every call
    client._on_trace = None
    transport.client = client

    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(client.submit(name='acme.docBrain', data=data, mimetype=mimetype))
    finally:
        loop.close()

    assert transport.sent[0]['command'] == 'rrext_submit'
    return transport.sent[0]['arguments']


def test_an_inline_string_submit_is_sent_as_text():
    """The rule ``send()`` applies, on the path that never reached it.

    ``submit()`` streams only when the payload is large or the caller wants SSE; otherwise the data
    travels inline in the one request, where an absent ``mimetype`` was simply left out and the
    server filled ``application/octet-stream``. So the same call meant text or binary depending on
    the payload's size, and the documented default was true of one path only.
    """
    assert _submit_arguments('Analyse this text for sentiment')['mimetype'] == 'text/plain'


def test_an_inline_submit_obeys_an_explicit_type():
    """A default, not an override, here as well."""
    assert _submit_arguments('{"name": "John"}', 'application/json')['mimetype'] == 'application/json'


def test_an_inline_bytes_submit_names_no_type():
    """Bytes are left to the server's own default, which is what they had before.

    The control: nothing can be detected from bytes without reading them, so the client says
    nothing and the server fills ``application/octet-stream`` as it always did. The detection must
    not widen into "everything is text".
    """
    assert 'mimetype' not in _submit_arguments(b'\x00\x01\x02binary')
