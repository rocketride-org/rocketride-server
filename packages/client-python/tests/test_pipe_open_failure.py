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
A pipe's ``open()`` that the server refuses: one open is sent, and its failure is raised as it came.

- a transient "Connect call failed" (the pipeline's data listener still starting) is raised on the
  first answer, as every other refusal is, and the TypeScript client's ``open()`` does the same;
- the server's message stays the message, a non-string or falsey one included, and the developer
  checklist rides along as ``hint``.
"""

import asyncio

import pytest

from rocketride.core.exceptions import PipeException
from rocketride.mixins.data import DataMixin


class ScriptedTransport:
    """Fake transport that answers each `send()` with a scripted response, resolving
    the request's future the same way a real server reply would via `on_receive`.
    """

    def __init__(self, results):
        # results: list of ('ok', body) | ('fail', message) tuples, consumed in send() order.
        self._results = list(results)
        self.client = None  # set after construction, once the client exists
        self.send_count = 0

    def bind(self, **handlers):
        self.handlers = handlers

    def is_connected(self):
        return True

    async def send(self, message):
        self.send_count += 1
        kind, payload = self._results.pop(0)
        response = {'type': 'response', 'request_seq': message['seq']}
        if kind == 'ok':
            response['success'] = True
            response['body'] = payload
        else:
            response['success'] = False
            response['message'] = payload
        await self.client.on_receive(response)


def _make_pipe(results):
    transport = ScriptedTransport(results)
    client = DataMixin(module='TEST', transport=transport)
    transport.client = client
    pipe = DataMixin.DataPipe(client, token='tok', mime_type='text/plain')
    return pipe, transport


def test_open_raises_a_transient_connect_failure_on_the_first_answer():
    # A success is scripted after the failure: an open sent a second time would take it
    message = "Connect call failed ('127.0.0.1', 40006)"
    pipe, transport = _make_pipe([('fail', message), ('ok', {'pipeId': 7})])

    async def run_test():
        with pytest.raises(PipeException) as excinfo:
            await pipe.open()
        exc = excinfo.value
        # The same error any other refused open raises: the server's message, and the checklist as `hint`
        assert str(exc) == message
        assert exc.hint is not None and 'Common causes' in exc.hint
        assert transport.send_count == 1
        assert not pipe.is_opened
        assert pipe.pipe_id is None

    asyncio.run(run_test())


def test_open_raises_a_non_string_failure_message_as_text():
    # A malformed response with a non-string `message` (e.g. a bare int) is raised as its text.
    pipe, transport = _make_pipe([('fail', 404)])

    async def run_test():
        with pytest.raises(PipeException, match='404'):
            await pipe.open()
        assert transport.send_count == 1
        assert not pipe.is_opened

    asyncio.run(run_test())


def test_open_preserves_falsey_non_string_failure_message():
    # `0`/`False` are real messages, not "no message" - they must survive
    # normalization instead of being swallowed into the generic fallback.
    pipe, transport = _make_pipe([('fail', 0)])

    async def run_test():
        with pytest.raises(PipeException, match='0'):
            await pipe.open()
        assert transport.send_count == 1
        assert not pipe.is_opened

    asyncio.run(run_test())


def test_open_failure_keeps_message_and_carries_hint():
    pipe, transport = _make_pipe([('fail', 'No pipeline found for token')])

    async def run_test():
        with pytest.raises(PipeException) as excinfo:
            await pipe.open()
        exc = excinfo.value
        # The server's message is preserved verbatim (fit to show an end user);
        # the developer checklist rides along separately as `hint`.
        assert str(exc) == 'No pipeline found for token'
        assert exc.hint is not None
        assert 'Common causes' in exc.hint
        assert transport.send_count == 1
        assert not pipe.is_opened

    asyncio.run(run_test())
