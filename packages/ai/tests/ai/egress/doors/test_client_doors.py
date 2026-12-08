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
Unit tests for ai.egress.client.NodeGateway.door_request: the engine's side of the doors (R7 §7.2).

A stub listener on loopback speaks the doors' framing (:mod:`ai.egress.doors`):
it checks the hello's token and answers each request as the test scripts it,
each reply on a thread of its own, so replies can come back out of order.
"""

from __future__ import annotations

import pickle
import socket
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

import pytest
from rocketlib.doors import DoorError, DoorMemoryError, DoorQueryError, DoorRefused, NodeDatabase
from rocketlib.gateway import _test_gateway

from ai.egress import doors as frames
from ai.egress.client import NodeGateway, ProxyEndpoints, _recv_frame
from ai.egress.doors import MAX_FRAME, encode_message

TOKEN = 'engine-token'

Answer = Callable[[str, Dict[str, Any], Optional[bytes]], Optional[Tuple[bool, Dict[str, Any], Optional[bytes]]]]


class StubListener:
    """A doors listener on loopback whose answers the test scripts; None from the script drops the connection."""

    def __init__(self, answer: Answer) -> None:
        self.answer = answer
        self.hellos: List[Dict[str, Any]] = []
        self.requests: List[Tuple[str, Dict[str, Any], Optional[bytes]]] = []
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.bind(('127.0.0.1', 0))
        self.sock.listen(16)
        self.port = self.sock.getsockname()[1]
        self.open = True
        threading.Thread(target=self._accept, daemon=True).start()

    def close(self) -> None:
        self.open = False
        self.sock.close()

    def _accept(self) -> None:
        while self.open:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn: socket.socket) -> None:
        sending = threading.Lock()
        try:
            hello, _ = _recv_frame(conn, MAX_FRAME)
            self.hellos.append(hello)
            if hello.get('command') != 'gw.hello' or hello.get('arguments', {}).get('token') != TOKEN:
                error = {'class': 'refused', 'message': 'The request does not come from an engine of this server'}
                conn.sendall(encode_message({'seq': hello.get('seq'), 'success': False, 'body': {'error': error}}))
                conn.close()
                return
            conn.sendall(encode_message({'seq': hello.get('seq'), 'success': True, 'message': '', 'body': {}}))
            while True:
                header, data = _recv_frame(conn, MAX_FRAME)
                self.requests.append((header['command'], header['arguments'], data))
                threading.Thread(target=self._reply, args=(conn, sending, header, data), daemon=True).start()
        except (OSError, ConnectionError, ValueError):
            conn.close()

    def _reply(self, conn: socket.socket, sending: threading.Lock, header: Dict[str, Any], data: Any) -> None:
        result = self.answer(header['command'], header['arguments'], data)
        if result is None:
            try:
                conn.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            conn.close()
            return
        time.sleep(float(header['arguments'].get('delay', 0)))
        success, body, payload = result
        frame = encode_message({'seq': header['seq'], 'success': success, 'message': '', 'body': body}, payload)
        with sending:
            try:
                conn.sendall(frame)
            except OSError:
                pass


@pytest.fixture
def listen():
    made: List[StubListener] = []

    def start(answer: Answer) -> Tuple[StubListener, NodeGateway]:
        listener = StubListener(answer)
        made.append(listener)
        endpoints = ProxyEndpoints('spawn', '127.0.0.1', {'doors': listener.port}, TOKEN)
        return listener, NodeGateway(endpoints)

    yield start
    for listener in made:
        listener.close()


def _ok(body: Dict[str, Any], data: Optional[bytes] = None) -> Tuple[bool, Dict[str, Any], Optional[bytes]]:
    return True, body, data


def _err(cls: str, message: str, kind: Optional[str] = None) -> Tuple[bool, Dict[str, Any], None]:
    error: Dict[str, Any] = {'class': cls, 'message': message}
    if kind:
        error['kind'] = kind
    return False, {'error': error}, None


# ==== The connection =============================================================


def test_the_first_frame_is_the_hello_with_the_engines_token_and_one_connection_serves_all(listen):
    listener, gateway = listen(lambda command, args, data: _ok({'handle': 'h1', 'dialect': 'sqlite'}))
    body, _ = gateway.door_request('gw.open', {'correlationId': 'c1', 'door': 'database', 'scope': ''})
    gateway.door_request('gw.open', {'correlationId': 'c2', 'door': 'vector', 'scope': '@org'})
    assert body == {'handle': 'h1', 'dialect': 'sqlite'}
    assert listener.hellos == [{'seq': 0, 'command': 'gw.hello', 'arguments': {'token': TOKEN}}]
    assert [r[0] for r in listener.requests] == ['gw.open', 'gw.open']


def test_a_refused_token_raises_door_refused():
    listener = StubListener(lambda *_: _ok({}))
    try:
        gateway = NodeGateway(ProxyEndpoints('spawn', '127.0.0.1', {'doors': listener.port}, 'wrong'))
        with pytest.raises(DoorRefused):
            gateway.door_request('gw.open', {'correlationId': 'c1', 'door': 'database'})
    finally:
        listener.close()


def test_an_engine_with_no_doors_listener_raises_door_error():
    gateway = NodeGateway(ProxyEndpoints('spawn', '127.0.0.1', {'http': 1}, TOKEN))
    with pytest.raises(DoorError) as raised:
        gateway.door_request('gw.open', {'correlationId': 'c1', 'door': 'database'})
    assert 'no doors' in str(raised.value) and not isinstance(raised.value, DoorRefused)


def test_an_unreachable_listener_raises_door_error():
    sock = socket.socket()
    sock.bind(('127.0.0.1', 0))
    port = sock.getsockname()[1]
    sock.close()
    gateway = NodeGateway(ProxyEndpoints('spawn', '127.0.0.1', {'doors': port}, TOKEN))
    with pytest.raises(DoorError):
        gateway.door_request('gw.open', {'correlationId': 'c1', 'door': 'database'})


def test_a_dropped_connection_fails_its_request_and_the_next_one_reconnects(listen):
    def answer(command, args, data):
        if args.get('drop'):
            return None
        return _ok({'ok': True})

    listener, gateway = listen(answer)
    assert gateway.door_request('gw.db.read', {'correlationId': 'c1', 'handle': 'h'})[0] == {'ok': True}
    with pytest.raises(DoorError):
        gateway.door_request('gw.db.read', {'correlationId': 'c1', 'handle': 'h', 'drop': True})
    for _ in range(50):
        try:
            body, _ = gateway.door_request('gw.db.read', {'correlationId': 'c1', 'handle': 'h'})
            break
        except DoorError:
            time.sleep(0.02)
    assert body == {'ok': True}
    assert len(listener.hellos) == 2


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
    assert len(listener.hellos) == 1


def test_a_binary_payload_rides_both_ways(listen):
    listener, gateway = listen(lambda command, args, data: _ok({'size': len(data or b'')}, (data or b'')[::-1]))
    body, data = gateway.door_request('gw.vec.upsert', {'correlationId': 'c1', 'handle': 'h'}, b'\x01\x02\n\x03')
    assert body == {'size': 4} and data == b'\x03\n\x02\x01'
    assert listener.requests[0][2] == b'\x01\x02\n\x03'


def test_a_request_that_fails_to_encode_leaves_nothing_waiting_and_the_connection_serves_on(listen, monkeypatch):
    listener, gateway = listen(lambda command, args, data: _ok({'ok': True}))
    assert gateway.door_request('gw.db.read', {'correlationId': 'c1', 'handle': 'h'})[0] == {'ok': True}
    connection = gateway._doors._connection

    # A frame over the limit, then a value JSON cannot hold: neither is sent
    with monkeypatch.context() as patch:
        patch.setattr(frames, 'MAX_FRAME', 256)
        with pytest.raises(DoorError):
            gateway.door_request('gw.vec.upsert', {'correlationId': 'c1', 'handle': 'h'}, b'x' * 1024)
    with pytest.raises(TypeError):
        gateway.door_request('gw.db.read', {'correlationId': 'c1', 'handle': 'h', 'params': [object()]})

    # Nothing of either is left waiting, and the same connection answers the next request
    assert connection._pending == {}
    assert gateway.door_request('gw.db.read', {'correlationId': 'c1', 'handle': 'h'})[0] == {'ok': True}
    assert gateway._doors._connection is connection and len(listener.requests) == 2


# ==== Pages ======================================================================


def test_a_paged_result_is_read_to_its_last_page_and_returned_whole(listen):
    pages = {'p1': ([3, 4], 'p2'), 'p2': ([5], None)}

    def answer(command, args, data):
        if command == 'gw.page':
            rows, cursor = pages[args['cursor']]
            return _ok({'rows': rows, **({'cursor': cursor} if cursor else {})})
        return _ok({'columns': ['n'], 'rows': [1, 2], 'affectedRows': 0, 'cursor': 'p1'})

    listener, gateway = listen(answer)
    body, _ = gateway.door_request('gw.db.execute', {'correlationId': 'c1', 'handle': 'h1', 'sql': 'select'})
    assert body == {'columns': ['n'], 'rows': [1, 2, 3, 4, 5], 'affectedRows': 0}
    assert [r[1] for r in listener.requests[1:]] == [
        {'correlationId': 'c1', 'handle': 'h1', 'cursor': 'p1'},
        {'correlationId': 'c1', 'handle': 'h1', 'cursor': 'p2'},
    ]


def test_a_page_refused_midway_raises(listen):
    def answer(command, args, data):
        if command == 'gw.page':
            return _err('refused', "gw.page: this cursor is not the handle's next page")
        return _ok({'rows': [1], 'cursor': 'p1'})

    _, gateway = listen(answer)
    with pytest.raises(DoorRefused):
        gateway.door_request('gw.db.read', {'correlationId': 'c1', 'handle': 'h1'})


def test_a_gone_handle_on_a_later_page_is_a_lost_result_and_the_statement_never_runs_again(listen):
    # The statement ran and answered its first page; the handle is gone before the next page is read
    def answer(command, args, data):
        if command == 'gw.open':
            return _ok({'handle': f'h{len(listener.requests)}', 'dialect': 'postgresql'})
        if command == 'gw.page':
            return _err('refused', "this door's handle is not open", 'handle_gone')
        return _ok({'columns': ['id'], 'rows': [[1]], 'affectedRows': 2, 'cursor': 'p1'})

    listener, gateway = listen(answer)
    _test_gateway(gateway)
    try:
        with pytest.raises(DoorQueryError) as raised:
            NodeDatabase('c1').execute('INSERT INTO t (n) SELECT n FROM s RETURNING id', row_mode='array')
    finally:
        _test_gateway(None, unset=True)

    # A lost result, never the gone handle the door reopens for: the INSERT was sent once, never again
    assert raised.value.kind == 'lost' and not isinstance(raised.value, DoorRefused)
    assert [r[0] for r in listener.requests] == ['gw.open', 'gw.db.execute', 'gw.page']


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
