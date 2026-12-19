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

"""A request or response nested too deeply for ``json.loads`` is settled, and the connection goes on.

``json.loads`` raises RecursionError, not ValueError, for a document nested past the interpreter's limit. Valid
JSON from a peer whose parser has no such limit (a browser's, Node's, the server's) reaches the WebSocket
transport that way: a request names its ``seq`` and waits for the answer to it, and a response names the
``request_seq`` whose caller is waiting for it.
"""

import json
from typing import Any, Dict, List

import pytest

from rocketride.core.transport_websocket import TransportWebSocket

#: Deeper than any interpreter's recursion limit
DEPTH = 10_000


def _deep(depth: int = DEPTH) -> Any:
    """A value nested ``depth`` lists deep, as text (``json.dumps`` cannot write one this deep)."""
    return '[' * depth + ']' * depth


def _transport() -> tuple:
    """A connected transport whose sends and deliveries are recorded instead of written."""
    transport = TransportWebSocket(uri='ws://127.0.0.1:9/task/service')
    sent: List[Dict[str, Any]] = []
    received: List[Dict[str, Any]] = []

    async def send(message: Dict[str, Any]) -> None:
        sent.append(message)

    async def on_receive(message: Dict[str, Any]) -> None:
        received.append(message)

    transport.send = send  # type: ignore[method-assign]
    transport.bind(on_receive=on_receive)
    transport._connected = True
    return transport, sent, received


@pytest.mark.asyncio
async def test_a_request_nested_too_deeply_is_answered_with_an_error():
    """The request's seq and command come back in a failed response, so its caller is not left waiting."""
    transport, sent, received = _transport()
    text = '{"type":"request","seq":7,"command":"execute","arguments":{"pipeline":' + _deep() + '}}'

    await transport._receive_data(text)

    assert received == [], 'a request that could not be read was dispatched'
    assert len(sent) == 1, 'the request got no answer'
    response = sent[0]
    assert response['type'] == 'response'
    assert response['request_seq'] == 7
    assert response['command'] == 'execute'
    assert response['success'] is False
    assert 'nested too deeply' in response['message']


@pytest.mark.asyncio
async def test_the_seq_is_found_after_the_deep_part_too():
    """A client may write its fields in any order: the header is read at the top level wherever it stands."""
    transport, sent, _ = _transport()
    text = '{"arguments":{"a":' + _deep() + ',"seq":99},"command":"x","seq":12,"type":"request"}'

    await transport._receive_data(text)

    assert [(m['request_seq'], m['command']) for m in sent] == [(12, 'x')]


@pytest.mark.asyncio
async def test_a_binary_frame_whose_header_is_too_deep_is_answered():
    """The DAP binary form (a JSON header, a newline, the payload) is read the same way."""
    transport, sent, received = _transport()
    header = '{"type":"request","seq":3,"command":"rrext_process","arguments":{"x":' + _deep() + '}}'

    await transport._receive_data(header.encode('utf-8') + b'\npayload')

    assert received == []
    assert [(m['request_seq'], m['success']) for m in sent] == [(3, False)]


@pytest.mark.asyncio
async def test_the_connection_reads_the_next_message_after_one_too_deep():
    """One unreadable request changes nothing for the messages after it."""
    transport, sent, received = _transport()
    await transport._receive_data('{"type":"request","seq":1,"command":"a","arguments":' + _deep() + '}')

    await transport._receive_data(json.dumps({'type': 'request', 'seq': 2, 'command': 'b', 'arguments': {}}))

    assert [m['request_seq'] for m in sent] == [1]
    assert [m['seq'] for m in received] == [2]


@pytest.mark.asyncio
async def test_a_message_too_deep_that_is_not_a_request_is_not_answered():
    """An event, or a request naming no seq, is owed no answer: it is dropped."""
    transport, sent, received = _transport()

    await transport._receive_data('{"type":"event","seq":4,"event":"x","body":' + _deep() + '}')
    await transport._receive_data('{"type":"request","command":"no-seq","arguments":' + _deep() + '}')

    assert sent == [] and received == []


@pytest.mark.asyncio
async def test_a_response_nested_too_deeply_fails_the_request_it_answers():
    """The caller awaiting the answer gets a failed response for its request_seq, not silence."""
    transport, sent, received = _transport()
    text = '{"type":"response","seq":0,"request_seq":8,"command":"execute","success":true,"body":' + _deep() + '}'

    await transport._receive_data(text)

    assert sent == [], 'a response was answered'
    assert len(received) == 1, 'the awaiting request got nothing'
    response = received[0]
    assert response['type'] == 'response'
    assert response['request_seq'] == 8
    assert response['command'] == 'execute'
    assert response['success'] is False
    assert 'nested too deeply' in response['message']


@pytest.mark.asyncio
async def test_a_binary_response_whose_header_is_too_deep_fails_its_request():
    """A response in the DAP binary form is read the same way."""
    transport, sent, received = _transport()
    header = '{"type":"response","request_seq":5,"command":"x","success":true,"body":' + _deep() + '}'

    await transport._receive_data(header.encode('utf-8') + b'\npayload')

    assert sent == []
    assert [(m['request_seq'], m['success']) for m in received] == [(5, False)]


@pytest.mark.asyncio
async def test_a_response_too_deep_without_a_request_seq_is_dropped():
    """A response naming no integer request_seq answers no caller: it is dropped."""
    transport, sent, received = _transport()

    await transport._receive_data('{"type":"response","command":"x","body":' + _deep() + '}')
    await transport._receive_data('{"type":"response","request_seq":true,"body":' + _deep() + '}')

    assert sent == [] and received == []


@pytest.mark.asyncio
@pytest.mark.parametrize('size', [64 * 1024, 2 * 1024 * 1024])
async def test_an_unclosed_string_after_the_deep_part_is_scanned_in_linear_time(size):
    """A tail of quotes and backslashes with no closing quote costs one pass, not one pass per quote."""
    import time

    transport, sent, _ = _transport()
    prefix = '{"type":"request","seq":1,"command":"x","arguments":' + _deep()
    # Every quote opens a string whose escapes run to the end of the frame, where no quote closes it
    text = prefix + '"\\' * ((size - len(prefix)) // 2)

    started = time.perf_counter()
    await transport._receive_data(text)
    elapsed = time.perf_counter() - started

    assert elapsed < 1.0, f'a {len(text)}-character frame took {elapsed:.1f}s to scan'
    assert [(m['request_seq'], m['command']) for m in sent] == [(1, 'x')]


@pytest.mark.asyncio
async def test_a_malformed_message_is_still_not_answered():
    """Text that is not JSON names no request to answer: it is dropped."""
    transport, sent, received = _transport()

    await transport._receive_data('{"type":"request","seq":5,')

    assert sent == [] and received == []
