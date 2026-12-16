# =============================================================================
# MIT License
# Copyright (c) 2024 RocketRide Inc.
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
# =============================================================================

"""
Unit tests for ai.egress.client.NodeGateway.door_request: the engine's side of the doors.

The data channel is stood in: each ``gw`` request the gateway sends is handed to the test's script, which
answers the door command it carries as the server's doors would (a success body, an error body, or no answer
at all: the channel dropped). Both ends joined are ``test_client_channel``'s.
"""

from __future__ import annotations

import pickle
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

import pytest
from rocketlib.doors import DoorError, DoorMemoryError, DoorQueryError, DoorRefused

from ai.egress.client import CHANNEL_COMMAND, NodeGateway
from ai.modules.data import channel as data_channel

Answer = Callable[[str, Dict[str, Any], Optional[bytes]], Optional[Tuple[bool, Dict[str, Any], Optional[bytes]]]]


class StubListener:
    """The server's end of the data channel, scripted; None from the script is a channel that dropped."""

    def __init__(self, answer: Answer) -> None:
        self.answer = answer
        self.commands: List[str] = []
        self.requests: List[Tuple[str, Dict[str, Any], Optional[bytes]]] = []

    def request_sync(self, command, arguments=None, *, data=None, sink=None, timeout=30.0):
        """What ``task_channel.request_sync`` does for a ``gw`` request, the server's answer scripted."""
        self.commands.append(command)
        door, door_arguments = arguments['command'], arguments['arguments']
        self.requests.append((door, door_arguments, data))
        result = self.answer(door, door_arguments, data)
        if result is None:
            raise data_channel.ChannelUnavailable('the engine disconnected')
        time.sleep(float(door_arguments.get('delay', 0)))
        _success, body, payload = result
        return data_channel.ChannelReply(body=dict(body), data=payload)


@pytest.fixture
def listen(monkeypatch):
    def start(answer: Answer) -> Tuple[StubListener, NodeGateway]:
        listener = StubListener(answer)
        monkeypatch.setattr(data_channel.task_channel, 'request_sync', listener.request_sync)
        return listener, NodeGateway()

    yield start


def _ok(body: Dict[str, Any], data: Optional[bytes] = None) -> Tuple[bool, Dict[str, Any], Optional[bytes]]:
    return True, body, data


def _err(cls: str, message: str, kind: Optional[str] = None) -> Tuple[bool, Dict[str, Any], None]:
    error: Dict[str, Any] = {'class': cls, 'message': message}
    if kind:
        error['kind'] = kind
    return False, {'error': error}, None


# ==== The channel ================================================================


def test_every_door_request_travels_as_the_one_channel_command(listen):
    listener, gateway = listen(lambda command, args, data: _ok({'handle': 'h1', 'dialect': 'sqlite'}))
    body, _ = gateway.door_request('gw.open', {'correlationId': 'c1', 'door': 'database', 'scope': ''})
    gateway.door_request('gw.open', {'correlationId': 'c2', 'door': 'vector', 'scope': '@org'})
    assert body == {'handle': 'h1', 'dialect': 'sqlite'}
    assert listener.commands == [CHANNEL_COMMAND, CHANNEL_COMMAND]
    assert [r[0] for r in listener.requests] == ['gw.open', 'gw.open']


def test_a_process_with_no_data_channel_raises_door_error():
    # The real channel, unbound: this process is no engine with a data server
    with pytest.raises(DoorError) as raised:
        NodeGateway().door_request('gw.open', {'correlationId': 'c1', 'door': 'database'})
    assert not isinstance(raised.value, (DoorRefused, DoorQueryError))


def test_a_dropped_channel_fails_its_request_and_the_next_one_is_answered(listen):
    def answer(command, args, data):
        if args.get('drop'):
            return None
        return _ok({'ok': True})

    listener, gateway = listen(answer)
    assert gateway.door_request('gw.db.read', {'correlationId': 'c1', 'handle': 'h'})[0] == {'ok': True}
    with pytest.raises(DoorError) as raised:
        gateway.door_request('gw.db.read', {'correlationId': 'c1', 'handle': 'h', 'drop': True})
    assert not isinstance(raised.value, (DoorRefused, DoorQueryError))
    assert gateway.door_request('gw.db.read', {'correlationId': 'c1', 'handle': 'h'})[0] == {'ok': True}


def test_requests_from_many_threads_each_get_their_own_reply(listen):
    listener, gateway = listen(lambda command, args, data: _ok({'n': args['n']}))
    results: Dict[int, Any] = {}

    def ask(n: int) -> None:
        # Later requests answer sooner: the replies come back out of order
        results[n] = gateway.door_request(
            'gw.db.read', {'correlationId': 'c1', 'handle': 'h', 'n': n, 'delay': (8 - n) * 0.02}
        )[0]

    threads = [threading.Thread(target=ask, args=(n,)) for n in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert results == {n: {'n': n} for n in range(8)}


def test_a_binary_payload_rides_both_ways(listen):
    listener, gateway = listen(lambda command, args, data: _ok({'size': len(data or b'')}, (data or b'')[::-1]))
    body, data = gateway.door_request('gw.vec.upsert', {'correlationId': 'c1', 'handle': 'h'}, b'\x01\x02\n\x03')
    assert body == {'size': 4} and data == b'\x03\n\x02\x01'
    assert listener.requests[0][2] == b'\x01\x02\n\x03'


def test_a_payload_the_channel_refuses_is_a_transport_failure_and_the_next_request_is_answered(listen):
    def answer(command, args, data):
        if data is not None and len(data) > 4:
            # The channel's own refusal of a payload over one chunk
            raise ValueError('request data is larger than one chunk (4 bytes)')
        return _ok({'ok': True})

    listener, gateway = listen(answer)
    with pytest.raises(DoorError, match='gw.vec.upsert: request data is larger than one chunk'):
        gateway.door_request('gw.vec.upsert', {'correlationId': 'c1', 'handle': 'h'}, b'x' * 1024)
    assert gateway.door_request('gw.db.read', {'correlationId': 'c1', 'handle': 'h'})[0] == {'ok': True}


# ==== Pages ======================================================================


# ==== Errors =====================================================================


def test_a_refusal_raises_door_refused_with_its_sentence(listen):
    _, gateway = listen(lambda *_: _err('refused', 'the graph door needs Postgres with Apache AGE'))
    with pytest.raises(DoorRefused) as raised:
        gateway.door_request('gw.open', {'correlationId': 'c1', 'door': 'graph'})
    assert raised.value.args[0] == 'the graph door needs Postgres with Apache AGE'
    assert getattr(raised.value, 'kind', None) in (None, '')


def test_a_gone_handle_raises_door_refused_with_kind_handle_gone(listen):
    _, gateway = listen(lambda *_: _err('refused', "this door's handle is not open", 'handle_gone'))
    with pytest.raises(DoorRefused) as raised:
        gateway.door_request('gw.db.read', {'correlationId': 'c1', 'handle': 'h1'})
    assert raised.value.kind == 'handle_gone'


@pytest.mark.parametrize('kind', ['query', 'aborted', 'aborted_commit', 'overflow', 'timeout'])
def test_a_query_failure_raises_door_query_error_with_its_kind(listen, kind):
    _, gateway = listen(lambda *_: _err('query', 'the database refused it', kind))
    with pytest.raises(DoorQueryError) as raised:
        gateway.door_request('gw.db.execute', {'correlationId': 'c1', 'handle': 'h1'})
    assert raised.value.kind == kind and str(raised.value) == 'the database refused it'


@pytest.mark.parametrize('kind', ['busy', 'timeout', 'aborted', 'cursor_gone'])
def test_a_memory_refusal_raises_door_memory_error_a_door_query_error_with_its_kind(listen, kind):
    words = "Your organization's share of the server's memory for database door results is in use"
    _, gateway = listen(lambda *_: _err('memory', words, kind))
    with pytest.raises(DoorMemoryError) as raised:
        gateway.door_request('gw.db.execute', {'correlationId': 'c1', 'handle': 'h1'})
    # A DoorQueryError, so every except DoorQueryError and every branch on its kind reads it as before
    assert isinstance(raised.value, DoorQueryError)
    assert raised.value.kind == kind and str(raised.value) == words
    # The mutation pair: a query failure of the same kind is no memory refusal
    _, gateway = listen(lambda *_: _err('query', 'the database refused it', kind))
    with pytest.raises(DoorQueryError) as raised:
        gateway.door_request('gw.db.execute', {'correlationId': 'c1', 'handle': 'h1'})
    assert not isinstance(raised.value, DoorMemoryError)


def test_a_memory_refusal_with_no_kind_raises_door_refused_as_parked_pages_always_did(listen):
    # The parked pages' refusal: the operation ran, so no kind's meaning fits; its sentence reaches the person
    words = 'the result of this database operation was not kept: the server is short of memory'
    _, gateway = listen(lambda *_: _err('memory', words))
    with pytest.raises(DoorRefused) as raised:
        gateway.door_request('gw.db.execute', {'correlationId': 'c1', 'handle': 'h1'})
    assert raised.value.args[0] == words and not isinstance(raised.value, DoorQueryError)


def test_door_memory_error_pickles_with_its_class_and_kind():
    error = pickle.loads(pickle.dumps(DoorMemoryError('held', 'busy')))
    assert type(error) is DoorMemoryError and error.kind == 'busy' and str(error) == 'held'


def test_a_transport_failure_raises_door_error_and_nothing_narrower(listen):
    _, gateway = listen(lambda *_: _err('transport', 'the database door failed on the server'))
    with pytest.raises(DoorError) as raised:
        gateway.door_request('gw.db.execute', {'correlationId': 'c1', 'handle': 'h1'})
    assert not isinstance(raised.value, (DoorRefused, DoorQueryError))
