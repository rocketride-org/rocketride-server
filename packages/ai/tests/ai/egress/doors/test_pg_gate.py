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
Tests for ai.egress.doors.pg_gate: the doors' PostgreSQL wire gate.

Non-live: the upstream is a scripted PostgreSQL server (:class:`Script`)
that speaks real protocol bytes over a real socket, one thread per
connection; libpq's side is the real psycopg2 (the dist's), or a raw client
where a test must see the bytes libpq would read. Each bound has its
mutation pair: the case it decides, and the case next to it that it must
leave alone. The memory claims rest on the gate's own framing, never on a
Python re-implementation of PostgreSQL.

:class:`Script` and the message builders are shared with the other
``test_pg_gate_*`` files.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import logging
import socket
import ssl
import struct
import sys
import threading
import time
import tracemalloc
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence, Tuple

import pytest

from ai.egress.doors import pg_gate
from ai.egress.doors.backend import MAX_RESULT_BYTES
from ai.egress.doors.memory import DoorMemory, Holder
from ai.egress.doors.pg_gate import (
    FLAG_MEMORY,
    FLAG_OVER_CAP,
    GATE_KEY,
    MAX_CYCLE_NOTICES,
    MAX_FIELD,
    GateRefusal,
    gate_largest,
    is_bare_begin,
    libpq_timeout,
    open_gate,
)

psycopg2 = pytest.importorskip('psycopg2')

# ==== Protocol bytes =============================================================

#: The startup codes a client sends in place of a protocol version.
SSL_REQUEST = 80877103
CANCEL_REQUEST = 80877102

#: The real BackendKeyData a script sends by default: a process id and protocol 3.0's 4-byte secret.
DEFAULT_KEY = struct.pack('!I', 4242) + b'\x0a\x0b\x0c\x0d'

#: The ParameterStatus a server sends at startup, as psycopg2 needs them.
STATUS = (
    ('server_version', '16.4'),
    ('server_encoding', 'UTF8'),
    ('client_encoding', 'UTF8'),
    ('DateStyle', 'ISO, MDY'),
    ('integer_datetimes', 'on'),
    ('standard_conforming_strings', 'on'),
    ('TimeZone', 'UTC'),
    ('IntervalStyle', 'postgres'),
)


def message(kind: bytes, body: bytes) -> bytes:
    """A protocol message: its type, its length (itself included), its body."""
    return kind + struct.pack('!I', len(body) + 4) + body


def describe(*names: str) -> bytes:
    """A RowDescription of text columns."""
    fields = b''.join(name.encode() + b'\x00' + struct.pack('!IhIhih', 0, 0, 25, -1, -1, 0) for name in names)
    return message(b'T', struct.pack('!H', len(names)) + fields)


def row(*values: Optional[bytes]) -> bytes:
    """A DataRow: each value's bytes, or None for NULL."""
    body = struct.pack('!H', len(values))
    for value in values:
        body += b'\xff\xff\xff\xff' if value is None else struct.pack('!i', len(value)) + value
    return message(b'D', body)


def row_wire(*sizes: int) -> int:
    """A DataRow's wire bytes for columns of these sizes (what the gate charges)."""
    return 1 + 4 + 2 + sum(4 + size for size in sizes)


def reserved(*sizes: int) -> int:
    """What a forwarded DataRow of columns of these sizes reserves in the byte pool (3 x wire + 16 a column)."""
    return pg_gate.row_charge(row_wire(*sizes), len(sizes))


def complete(tag: str) -> bytes:
    """A CommandComplete."""
    return message(b'C', tag.encode() + b'\x00')


def ready(status: bytes = b'I') -> bytes:
    """A ReadyForQuery."""
    return message(b'Z', status)


def fields_message(kind: bytes, **fields: str) -> bytes:
    """A NoticeResponse or ErrorResponse from its fields, by their one-letter codes."""
    body = b''.join(code.encode() + value.encode() + b'\x00' for code, value in fields.items()) + b'\x00'
    return message(kind, body)


def notice(text: str) -> bytes:
    """A NoticeResponse saying ``text``."""
    return fields_message(b'N', S='NOTICE', V='NOTICE', C='00000', M=text)


def error(sqlstate: str, text: str) -> bytes:
    """An ErrorResponse."""
    return fields_message(b'E', S='ERROR', V='ERROR', C=sqlstate, M=text)


# ==== A scripted server ==========================================================


class Wire:
    """A blocking socket read by messages."""

    def __init__(self, sock: socket.socket) -> None:
        self.sock = sock
        self.buffer = bytearray()

    def read(self, count: int) -> bytes:
        while len(self.buffer) < count:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise EOFError('closed')
            self.buffer += chunk
        out = bytes(self.buffer[:count])
        del self.buffer[:count]
        return out

    def startup(self) -> bytes:
        length = struct.unpack('!I', self.read(4))[0]
        return self.read(length - 4)

    def message(self) -> Tuple[bytes, bytes]:
        head = self.read(5)
        return head[:1], self.read(struct.unpack_from('!I', head, 1)[0] - 4)

    def send(self, *parts: bytes) -> None:
        self.sock.sendall(b''.join(parts))


class Session:
    """One connection a script serves, and what it saw."""

    def __init__(self, wire: Wire, params: Dict[str, str]) -> None:
        self.wire = wire
        self.params = params
        self.queries: List[str] = []
        self.closed = threading.Event()
        self.password: Optional[str] = None
        self.gs2 = ''
        self.mechanism = ''
        self.bound = False
        self.tls = isinstance(wire.sock, ssl.SSLSocket)


def _parameters(data: bytes) -> Dict[str, str]:
    parts = data.split(b'\x00')
    return {parts[i].decode(): parts[i + 1].decode() for i in range(0, len(parts) - 2, 2) if parts[i]}


def default_query(session: Session, text: str) -> None:
    """Transaction verbs and SET answer their tag; anything else one row ``1``."""
    verb = text.split()[0].upper() if text.split() else ''
    if verb in ('BEGIN', 'COMMIT', 'ROLLBACK', 'SET'):
        session.wire.send(complete(verb), ready(b'T' if verb == 'BEGIN' else b'I'))
        return
    session.wire.send(describe('a'), row(b'1'), complete('SELECT 1'), ready())


class Script:
    """
    A scripted PostgreSQL server: real protocol bytes, one thread per connection.

    Args:
        on_query: ``(session, text)`` for each simple Query; it sends the whole answer, ReadyForQuery included.
        auth: ``trust``, ``cleartext``, ``md5`` or ``scram``.
        password: The password it accepts.
        key: The BackendKeyData body it sends.
        tls: A server context: answers ``S`` to an SSLRequest; None answers ``N``.
        mechanisms: The SASL mechanisms it offers under ``scram``.
        binding: The tls-server-end-point data it expects from a SCRAM-SHA-256-PLUS client.
        silent_tls: Answers ``S`` and then never speaks (a host stalled in its handshake).
        status: Extra ParameterStatus it sends at startup.
        stall_login: Reads the startup and then says nothing until the connection closes (a login stalled).
        verifier: SCRAM's server signature: ``right``, ``wrong`` or ``absent`` (AuthenticationOk without it).
        iterations: SCRAM's iteration count.
    """

    def __init__(
        self,
        on_query: Optional[Callable[[Session, str], None]] = None,
        *,
        auth: str = 'trust',
        password: str = 'pencil',
        key: bytes = DEFAULT_KEY,
        tls: Optional[ssl.SSLContext] = None,
        mechanisms: Sequence[str] = ('SCRAM-SHA-256',),
        binding: bytes = b'',
        silent_tls: bool = False,
        status: Sequence[Tuple[str, str]] = (),
        stall_login: bool = False,
        verifier: str = 'right',
        iterations: int = 4096,
    ) -> None:
        self.stall_login = stall_login
        self.verifier = verifier
        self.iterations = iterations
        self.on_query = on_query or default_query
        self.auth = auth
        self.password = password
        self.key = key
        self.tls = tls
        self.mechanisms = tuple(mechanisms)
        self.binding = binding
        self.silent_tls = silent_tls
        self.status = tuple(status)
        self.sessions: List[Session] = []
        self.cancels: List[bytes] = []
        self.cancelled = threading.Event()
        self.stalled = threading.Event()
        self.release = threading.Event()
        self.connections = 0
        self.listener = socket.create_server(('127.0.0.1', 0))
        self.port = self.listener.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def close(self) -> None:
        self.release.set()
        self.listener.close()

    def dsn(self, extra: str = '', sslmode: str = 'disable') -> str:
        return f'postgresql://u:{self.password}@127.0.0.1:{self.port}/db?sslmode={sslmode}{extra}'

    def _accept(self) -> None:
        while True:
            try:
                sock, _ = self.listener.accept()
            except OSError:
                return
            self.connections += 1
            threading.Thread(target=self._serve, args=(sock,), daemon=True).start()

    def _serve(self, sock: socket.socket) -> None:
        session: Optional[Session] = None
        try:
            wire = Wire(sock)
            body = wire.startup()
            code = struct.unpack_from('!I', body)[0]
            if code == SSL_REQUEST:
                if self.silent_tls:
                    sock.sendall(b'S')
                    self.stalled.set()
                    self.release.wait(30)
                    return
                if self.tls is None:
                    sock.sendall(b'N')
                else:
                    sock.sendall(b'S')
                    sock = self.tls.wrap_socket(sock, server_side=True)
                    wire = Wire(sock)
                body = wire.startup()
                code = struct.unpack_from('!I', body)[0]
            if code == CANCEL_REQUEST:
                self.cancels.append(body[4:])
                self.cancelled.set()
                return
            session = Session(wire, _parameters(body[4:]))
            self.sessions.append(session)
            if self.stall_login:
                # Says nothing; the read ends when the gate closes the connection
                self.stalled.set()
                sock.settimeout(30)
                sock.recv(1)
                return
            if not self._authenticate(session):
                return
            status = STATUS + self.status
            wire.send(
                *(message(b'S', name.encode() + b'\x00' + value.encode() + b'\x00') for name, value in status),
                message(b'K', self.key),
                ready(),
            )
            while True:
                kind, body = wire.message()
                if kind == b'X':
                    return
                if kind == b'Q':
                    text = body[:-1].decode()
                    session.queries.append(text)
                    self.on_query(session, text)
        except (EOFError, OSError, ssl.SSLError):
            return
        finally:
            if session is not None:
                session.closed.set()
            try:
                sock.close()
            except OSError:
                pass

    def _authenticate(self, session: Session) -> bool:
        wire = session.wire
        if self.auth == 'trust':
            wire.send(message(b'R', struct.pack('!i', 0)))
            return True
        if self.auth in ('cleartext', 'md5'):
            salt = b'\x01\x02\x03\x04'
            wire.send(message(b'R', struct.pack('!i', 3) if self.auth == 'cleartext' else struct.pack('!i', 5) + salt))
            kind, body = wire.message()
            session.password = body[:-1].decode()
            expected = self.password
            if self.auth == 'md5':
                inner = hashlib.md5((self.password + session.params.get('user', '')).encode()).hexdigest()
                expected = 'md5' + hashlib.md5(inner.encode() + salt).hexdigest()
            if kind != b'p' or session.password != expected:
                wire.send(error('28P01', 'password authentication failed for user "u"'))
                return False
            wire.send(message(b'R', struct.pack('!i', 0)))
            return True
        return self._scram(session)

    def _scram(self, session: Session) -> bool:
        """The server's side of SCRAM-SHA-256 (RFC 5802, RFC 7677), with tls-server-end-point binding (RFC 5929)."""
        wire = session.wire
        offered = b''.join(name.encode() + b'\x00' for name in self.mechanisms) + b'\x00'
        wire.send(message(b'R', struct.pack('!i', 10) + offered))
        kind, body = wire.message()
        if kind != b'p':
            return False
        mechanism, _, rest = body.partition(b'\x00')
        length = struct.unpack('!i', rest[:4])[0]
        first = rest[4 : 4 + length].decode()
        session.mechanism = mechanism.decode()
        split = first.index(',', first.index(',') + 1) + 1
        session.gs2, bare = first[:split], first[split:]
        client_nonce = dict(part.split('=', 1) for part in bare.split(','))['r']
        nonce = client_nonce + 'S3rv3rN0nc3'
        salt, iterations = b'scripted-salt', self.iterations
        server_first = f'r={nonce},s={base64.b64encode(salt).decode()},i={iterations}'
        wire.send(message(b'R', struct.pack('!i', 11) + server_first.encode()))
        kind, body = wire.message()
        final = body.decode()
        without, _, proof = final.rpartition(',p=')
        attributes = dict(part.split('=', 1) for part in without.split(','))
        bound = session.mechanism == 'SCRAM-SHA-256-PLUS'
        cbind = session.gs2.encode() + (self.binding if bound else b'')
        if base64.b64decode(attributes['c']) != cbind or attributes['r'] != nonce:
            wire.send(error('28000', 'SCRAM channel binding check failed'))
            return False
        salted = hashlib.pbkdf2_hmac('sha256', self.password.encode(), salt, iterations)
        client_key = hmac.new(salted, b'Client Key', hashlib.sha256).digest()
        stored = hashlib.sha256(client_key).digest()
        auth_message = f'{bare},{server_first},{without}'.encode()
        signature = hmac.new(stored, auth_message, hashlib.sha256).digest()
        recovered = bytes(a ^ b for a, b in zip(base64.b64decode(proof), signature))
        if hashlib.sha256(recovered).digest() != stored:
            wire.send(error('28P01', 'password authentication failed for user "u"'))
            return False
        server_key = hmac.new(salted, b'Server Key', hashlib.sha256).digest()
        verifier = base64.b64encode(hmac.new(server_key, auth_message, hashlib.sha256).digest())
        if self.verifier == 'wrong':
            verifier = base64.b64encode(hashlib.sha256(b'not the server key').digest())
        session.bound = bound
        if self.verifier == 'absent':
            wire.send(message(b'R', struct.pack('!i', 0)))
        else:
            wire.send(message(b'R', struct.pack('!i', 12) + b'v=' + verifier), message(b'R', struct.pack('!i', 0)))
        return True


# ==== Fixtures and helpers =======================================================


def until(condition: Callable[[], Any], seconds: float = 5.0) -> None:
    """Wait for a condition, failing after ``seconds``."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return
        time.sleep(0.01)
    raise AssertionError('the condition never held')


@pytest.fixture
def scripts():
    """Scripted servers, closed at the test's end."""
    made: List[Script] = []

    def build(*args: Any, **kwargs: Any) -> Script:
        script = Script(*args, **kwargs)
        made.append(script)
        return script

    yield build
    for script in made:
        script.close()


@pytest.fixture
def gated():
    """``connect(script)``: a gate on the script, and the real psycopg2 through it; both closed at the end."""
    opened: List[Tuple[Any, Any]] = []

    def connect(
        script: Script,
        *,
        extra: str = '',
        sslmode: str = 'disable',
        party: str = 'org-a',
        memory: Optional[DoorMemory] = None,
        timeout: float = 5,
        **libpq: Any,
    ):
        gate = open_gate(
            script.dsn(extra, sslmode), connect_timeout=timeout, party=party, memory=memory or DoorMemory()
        )
        opened.append((None, gate))
        conn = psycopg2.connect(connect_timeout=libpq_timeout(gate), **gate.libpq_params(), **libpq)
        conn.autocommit = True
        opened.append((conn, gate))
        return conn, gate

    yield connect
    for conn, gate in opened:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
        gate.close()


def raw_login(gate) -> Tuple[Wire, List[Tuple[bytes, bytes]]]:
    """The libpq side by hand: the startup, the token, and the messages up to ReadyForQuery."""
    params = gate.libpq_params()
    sock = socket.create_connection(('127.0.0.1', int(params['port'])), timeout=10)
    wire = Wire(sock)
    body = struct.pack('!I', 3 << 16)
    body += b'user\x00' + params['user'].encode() + b'\x00database\x00' + params['dbname'].encode() + b'\x00\x00'
    sock.sendall(struct.pack('!I', len(body) + 4) + body)
    kind, request = wire.message()
    assert (kind, request) == (b'R', struct.pack('!i', 3))
    sock.sendall(message(b'p', params['password'].encode() + b'\x00'))
    messages = []
    while True:
        kind, body = wire.message()
        messages.append((kind, body))
        if kind == b'Z':
            return wire, messages


def rows_of(script_rows: Dict[str, Sequence[Sequence[Optional[bytes]]]], names: Sequence[str] = ('a',)):
    """An on_query answering each text with its rows; anything else as :func:`default_query`."""

    def answer(session: Session, text: str) -> None:
        if text not in script_rows:
            default_query(session, text)
            return
        rows = script_rows[text]
        session.wire.send(
            describe(*names), *(row(*values) for values in rows), complete(f'SELECT {len(rows)}'), ready()
        )

    return answer


# ==== DataRow: the budget (keep) =================================================

#: Rows sized to arm(1000): a wire budget of 1500 bytes.
FIT = b'x' * (1500 - row_wire(0))
OVER = b'x' * (1500 - row_wire(0) + 1)


def test_a_row_within_the_budget_reaches_libpq_whole_and_one_byte_over_is_nulled(scripts, gated):
    script = scripts(rows_of({'SELECT fit': [[FIT]], 'SELECT over': [[OVER]]}))
    conn, gate = gated(script)
    assert row_wire(len(FIT)) == 1500
    cur = conn.cursor()
    gate.arm(1000)
    cur.execute('SELECT fit')
    assert gate.flagged() is None
    assert cur.fetchall() == [(FIT.decode(),)]
    # The mutation pair: one byte over the budget, NULLed, the column count kept, the tag true
    gate.arm(1000)
    cur.execute('SELECT over')
    assert gate.flagged() == FLAG_OVER_CAP
    assert cur.fetchall() == [(None,)] and cur.rowcount == 1


def test_a_nulled_row_keeps_its_column_count_and_commandcomplete_its_count(scripts, gated):
    big = b'y' * 5000
    script = scripts(rows_of({'SELECT three': [[big, b'b', b'c'], [b'a', b'b', b'c']]}, names=('a', 'b', 'c')))
    conn, gate = gated(script)
    cur = conn.cursor()
    gate.arm(1000)
    cur.execute('SELECT three')
    assert [column.name for column in cur.description] == ['a', 'b', 'c']
    # Sticky: the small second row never reaches libpq (one NULL row is all the door needs); the tag's count,
    # the rows the statement moved, is the gate's to tell
    assert cur.fetchall() == [(None, None, None)] and cur.rowcount == 1
    assert gate.flagged_count() == 2


def test_after_a_nulled_row_every_later_row_of_the_cycle_is_dropped(scripts, gated):
    script = scripts(rows_of({'SELECT two': [[OVER], [b'y']], 'SELECT ok': [[b'z'], [b'y']]}))
    conn, gate = gated(script)
    cur = conn.cursor()
    gate.arm(1000)
    cur.execute('SELECT two')
    assert cur.fetchall() == [(None,)] and gate.flagged() == FLAG_OVER_CAP and gate.flagged_count() == 2
    # The mutation pair: without the crossing row, both come whole and nothing is flagged or counted
    gate.arm(1000)
    cur.execute('SELECT ok')
    assert cur.fetchall() == [('z',), ('y',)] and gate.flagged() is None and gate.flagged_count() is None


def test_the_gate_counts_the_largest_message_libpq_received_whether_or_not_the_door_read_it(scripts, gated):
    # Failing first: the gate counted no message's size for the door, which decided a connection's buffer by its
    # own estimate of the rows it read: rows nobody fetched, a flagged batch's and a jsonb value (16 bytes to
    # wire_length) were never in it. libpq's input buffer grows to fit the largest message and never shrinks
    big = b'b' * (2 * 1024 * 1024)
    script = scripts(rows_of({'SELECT big': [[b'a'], [big]], 'SELECT small': [[b's']]}))
    conn, gate = gated(script)
    assert gate_largest(gate) == gate.largest_message()
    cur = conn.cursor()
    gate.arm(MAX_RESULT_BYTES)
    # A plain cursor: libpq holds the whole result at execute; the door reads none of it here
    cur.execute('SELECT big')
    assert gate.largest_message() == row_wire(len(big)) == gate_largest(gate)
    # A later, smaller result leaves it: the buffer kept its size
    gate.arm(MAX_RESULT_BYTES)
    cur.execute('SELECT small')
    assert cur.fetchall() == [('s',)] and gate.largest_message() == row_wire(len(big))
    # A NULLed row is counted at the stub libpq received, never at the row the database sent
    script2 = scripts(rows_of({'SELECT over': [[OVER]]}))
    conn2, gate2 = gated(script2)
    gate2.arm(1000)
    cur2 = conn2.cursor()
    cur2.execute('SELECT over')
    assert cur2.fetchall() == [(None,)] and gate2.flagged() == FLAG_OVER_CAP
    assert gate2.largest_message() < row_wire(len(OVER))
    # A stand-in without the count, or None, counts nothing
    assert gate_largest(None) == 0 and gate_largest(object()) == 0


def test_a_flagged_cycle_forwards_one_null_row_however_many_rows_follow(scripts):
    # Failing first: NULLed rows were unlimited in count and uncharged (about 8 + 16 x ncols bytes each in
    # libpq); now one is forwarded and the rest dropped, the tag forwarded as the server wrote it
    script = scripts(rows_of({'FETCH 5000': [[OVER]] + [[b'r']] * 4999}))
    gate = open_gate(script.dsn(), connect_timeout=5, party='org-a', memory=DoorMemory())
    try:
        wire, _ = raw_login(gate)
        gate.arm(1000)
        wire.send(message(b'Q', b'FETCH 5000\x00'))
        seen: List[Tuple[bytes, bytes]] = []
        while True:
            kind, body = wire.message()
            seen.append((kind, body))
            if kind == b'Z':
                break
        rows = [body for kind, body in seen if kind == b'D']
        assert rows == [struct.pack('!H', 1) + b'\xff\xff\xff\xff']
        assert (b'C', b'SELECT 5000\x00') in seen and gate.flagged_count() == 5000
    finally:
        gate.close()


@pytest.mark.parametrize('ncols, closes', [(65535, True), (1664, False)])
def test_a_null_row_of_more_columns_than_postgresql_has_closes_the_session(scripts, ncols, closes):
    # A 7-byte DataRow declaring 65,535 columns would become a 256 KiB NULL row; 1,664 is PostgreSQL's most
    def answer(session: Session, text: str) -> None:
        session.wire.send(b'D' + struct.pack('!IH', 6, ncols), complete('SELECT 1'), ready())

    gate = open_gate(scripts(answer).dsn(), connect_timeout=5, party='org-a', memory=DoorMemory())
    try:
        wire, _ = raw_login(gate)
        gate.arm(0)
        wire.send(message(b'Q', b'SELECT wide\x00'))
        if closes:
            with pytest.raises((EOFError, OSError)):
                while wire.message()[0] != b'Z':
                    pass
            until(lambda: not gate.alive)
        else:
            kind, body = wire.message()
            assert kind == b'D' and struct.unpack_from('!H', body)[0] == ncols and gate.alive
    finally:
        gate.close()


@pytest.mark.parametrize('count', [pg_gate.MAX_CYCLE_STATUSES, pg_gate.MAX_CYCLE_STATUSES + 1])
def test_parameter_status_past_its_cycle_count_closes_the_session_never_drops(scripts, count):
    # A dropped report would leave libpq a setting the server has changed (a quoting rule): at the cap every report
    # is forwarded and the session lives, one more closes it (a server before PostgreSQL 14, a DO block's loop)
    def answer(session: Session, text: str) -> None:
        status = message(b'S', b'standard_conforming_strings\x00on\x00')
        session.wire.send(status * count, complete('SET'), ready())

    gate = open_gate(scripts(answer).dsn(), connect_timeout=5, party='org-a', memory=DoorMemory())
    try:
        wire, _ = raw_login(gate)
        cycles = 2 if count == pg_gate.MAX_CYCLE_STATUSES else 1
        for _ in range(cycles):
            # The mutation pair at the cap: the next cycle has its own count
            wire.send(message(b'Q', b'SET standard_conforming_strings = on\x00'))
            if count > pg_gate.MAX_CYCLE_STATUSES:
                with pytest.raises((EOFError, OSError)):
                    while wire.message()[0] != b'Z':
                        pass
                until(lambda: not gate.alive)
                continue
            kinds = []
            while True:
                kind, _ = wire.message()
                kinds.append(kind)
                if kind == b'Z':
                    break
            assert kinds.count(b'S') == count and gate.alive
    finally:
        gate.close()


def test_the_flag_is_set_before_the_first_null_row_is_forwarded(scripts):
    script = scripts(rows_of({'SELECT over': [[OVER]]}))
    gate = open_gate(script.dsn(), connect_timeout=5, party='org-a', memory=DoorMemory())
    try:
        wire, _ = raw_login(gate)
        gate.arm(1000)
        wire.send(message(b'Q', b'SELECT over\x00'))
        seen = []
        while True:
            kind, body = wire.message()
            if kind == b'D':
                # This row's bytes reached libpq's socket: the flag was set before the gate wrote them
                seen.append((gate.flagged(), body))
            if kind == b'Z':
                break
        assert seen == [(FLAG_OVER_CAP, struct.pack('!H', 1) + b'\xff\xff\xff\xff')]
    finally:
        gate.close()


def test_a_flagged_row_then_an_error_raises_the_error_and_keeps_the_flag(scripts, gated):
    def answer(session: Session, text: str) -> None:
        session.wire.send(describe('a'), row(OVER), error('22012', 'division by zero'), ready())

    conn, gate = gated(scripts(answer))
    gate.arm(1000)
    with pytest.raises(psycopg2.DataError):
        conn.cursor().execute('SELECT boom')
    assert gate.flagged() == FLAG_OVER_CAP and gate.alive


def test_a_flagged_row_then_the_upstream_closing_mid_row_loses_the_connection_and_keeps_the_flag(scripts, gated):
    def answer(session: Session, text: str) -> None:
        body = struct.pack('!H', 1) + struct.pack('!i', 100_000) + b'x' * 1000
        session.wire.send(describe('a'), b'D' + struct.pack('!I', 4 + 2 + 4 + 100_000) + body)
        session.wire.sock.close()

    conn, gate = gated(scripts(answer))
    gate.arm(1000)
    with pytest.raises(psycopg2.OperationalError):
        conn.cursor().execute('SELECT half')
    assert gate.flagged() == FLAG_OVER_CAP
    until(lambda: not gate.alive)


def test_pass_rows_reservations_are_given_back_at_the_cycles_end(scripts, gated):
    # Failing first: pass rows reserved without bound and nothing gave them back between batches
    pool = DoorMemory()
    script = scripts(rows_of({'FETCH 3': [[b'p' * 100]] * 3}))
    conn, gate = gated(script, memory=pool)
    cur = conn.cursor()
    for _ in range(3):
        gate.arm(MAX_RESULT_BYTES, mode='pass')
        cur.execute('FETCH 3')
        assert len(cur.fetchall()) == 3
        assert pool.held('org-a') == 0
    # The mutation pair: kept rows stay reserved until the door settles them to what it keeps
    gate.arm(MAX_RESULT_BYTES)
    cur.execute('FETCH 3')
    assert pool.held('org-a') == 3 * reserved(100)
    gate.settle(250)
    assert pool.held('org-a') == 250
    gate.settle(10_000)
    assert pool.held('org-a') == 250


def test_a_cycle_no_arm_reached_takes_the_cap_never_unlimited(scripts, gated, monkeypatch):
    # The default reply bytes, the cap, shrunk so the test sends kilobytes, not 96 MiB
    monkeypatch.setattr(pg_gate, 'DEFAULT_REPLY_BYTES', 1000)
    script = scripts(rows_of({'SELECT fit': [[FIT]], 'SELECT over': [[OVER]]}))
    conn, gate = gated(script)
    cur = conn.cursor()
    cur.execute('SELECT over')
    assert cur.fetchall() == [(None,)] and gate.flagged() == FLAG_OVER_CAP
    cur.execute('SELECT fit')
    assert cur.fetchall() == [(FIT.decode(),)] and gate.flagged() is None
    # The mutation pair: an arm with more room lets the same row through
    gate.arm(10_000)
    cur.execute('SELECT over')
    assert cur.fetchall() == [(OVER.decode(),)]


def test_the_real_default_is_the_cap():
    assert pg_gate.DEFAULT_REPLY_BYTES == MAX_RESULT_BYTES


def test_an_arm_is_taken_at_the_next_query_never_by_the_cycle_running(scripts, gated):
    first_sent, go_on = threading.Event(), threading.Event()

    def answer(session: Session, text: str) -> None:
        if text == 'SELECT slow':
            session.wire.send(describe('a'), row(b'y'))
            first_sent.set()
            go_on.wait(10)
            session.wire.send(row(OVER), complete('SELECT 2'), ready())
            return
        rows_of({'SELECT over': [[OVER]]})(session, text)

    conn, gate = gated(scripts(answer))
    box: Dict[str, Any] = {}

    def run() -> None:
        cur = conn.cursor()
        cur.execute('SELECT slow')
        box['rows'] = cur.fetchall()

    thread = threading.Thread(target=run)
    thread.start()
    assert first_sent.wait(5)
    # Armed while the unarmed cycle runs: that cycle keeps the cap, and the arm waits for the next Query
    gate.arm(1000)
    go_on.set()
    thread.join(10)
    assert box['rows'] == [('y',), (OVER.decode(),)]
    cur = conn.cursor()
    cur.execute('SELECT over')
    assert cur.fetchall() == [(None,)] and gate.flagged() == FLAG_OVER_CAP


def test_a_later_arm_before_the_query_replaces_the_earlier():
    gate = open_gate('postgresql://u@127.0.0.1:1/db?sslmode=disable', connect_timeout=2, party='p')
    try:
        gate.arm(10)
        gate.arm(5000, mode='pass')
        assert gate._armed[:2] == (5000, 'pass')
        with pytest.raises(ValueError):
            gate.arm(10, mode='skim')
    finally:
        gate.close()


# ==== DataRow: pass mode =========================================================


def test_pass_mode_nulls_each_column_over_1_kib_and_keeps_the_rest_without_a_flag(scripts, gated):
    kept, cut = b'k' * 1024, b'k' * 1025
    script = scripts(rows_of({'FETCH pass': [[kept, cut, None, b'']]}, names=('a', 'b', 'c', 'd')))
    conn, gate = gated(script)
    gate.arm(1000, mode='pass')
    cur = conn.cursor()
    cur.execute('FETCH pass')
    assert cur.fetchall() == [(kept.decode(), None, None, '')]
    assert gate.flagged() is None
    # The mutation pair: in keep mode the same row is over the budget, NULLed whole and flagged
    gate.arm(1000)
    cur.execute('FETCH pass')
    assert cur.fetchall() == [(None, None, None, None)] and gate.flagged() == FLAG_OVER_CAP


def test_pass_mode_passes_a_200_mib_row_with_a_small_peak(scripts, gated):
    size = 200 * 1024 * 1024
    chunk = b'x' * (1024 * 1024)

    def answer(session: Session, text: str) -> None:
        body_length = 2 + 4 + 1 + 4 + size
        head = b'D' + struct.pack('!I', 4 + body_length) + struct.pack('!H', 2) + struct.pack('!i', 1) + b'a'
        session.wire.send(describe('a', 'b'), head + struct.pack('!i', size))
        for _ in range(size // len(chunk)):
            session.wire.sock.sendall(chunk)
        session.wire.send(complete('FETCH 1'), ready())

    conn, gate = gated(scripts(answer))
    tracemalloc.start()
    try:
        tracemalloc.reset_peak()
        base = tracemalloc.get_traced_memory()[0]
        gate.arm(MAX_RESULT_BYTES, mode='pass')
        cur = conn.cursor()
        cur.execute('FETCH ABSOLUTE 2 FROM c')
        assert cur.fetchall() == [('a', None)] and gate.flagged() is None
        peak = tracemalloc.get_traced_memory()[1] - base
    finally:
        tracemalloc.stop()
    # The gate streams the 200 MiB through: what it held at once is a read and a pass row's small columns
    assert peak < 16 * 1024 * 1024, peak


# ==== Notifications, notices, errors =============================================


def test_notifications_are_never_forwarded(scripts, gated):
    payload = b'p' * 7900
    one = message(b'A', struct.pack('!I', 77) + b'chan\x00' + payload + b'\x00')
    batch = one * 100

    def answer(session: Session, text: str) -> None:
        if text == 'SELECT notify':
            for _ in range(300):
                session.wire.sock.sendall(batch)
        default_query(session, 'SELECT 1')

    conn, gate = gated(scripts(answer))
    tracemalloc.start()
    try:
        tracemalloc.reset_peak()
        base = tracemalloc.get_traced_memory()[0]
        cur = conn.cursor()
        cur.execute('SELECT notify')
        assert cur.fetchall() == [('1',)]
        peak = tracemalloc.get_traced_memory()[1] - base
    finally:
        tracemalloc.stop()
    # 30,000 notifications of 7.9 KB: none reached libpq, and the gate held about one read at a time
    assert conn.notifies == []
    assert peak < 4 * 1024 * 1024, peak


def test_a_million_notices_are_bounded_to_the_first_64_of_the_cycle(scripts, gated):
    batch = b''.join(notice(f'n{index}') for index in range(10_000))

    def answer(session: Session, text: str) -> None:
        if text == 'DO notices':
            for _ in range(100):
                session.wire.sock.sendall(batch)
            session.wire.send(complete('DO'), ready())
            return
        default_query(session, text)

    conn, gate = gated(scripts(answer))
    tracemalloc.start()
    try:
        tracemalloc.reset_peak()
        base = tracemalloc.get_traced_memory()[0]
        conn.cursor().execute('DO notices')
        peak = tracemalloc.get_traced_memory()[1] - base
    finally:
        tracemalloc.stop()
    texts = [text.strip() for text in conn.notices]
    assert 0 < len(texts) <= MAX_CYCLE_NOTICES
    # The last one libpq saw is the cycle's 64th; nothing after it came through
    assert texts[-1].endswith(f'n{MAX_CYCLE_NOTICES - 1}')
    assert all(int(text.rsplit('n', 1)[1]) < MAX_CYCLE_NOTICES for text in texts)
    assert peak < 4 * 1024 * 1024, peak
    # The mutation pair: the next cycle has its own 64
    del conn.notices[:]
    script_answer = conn.cursor()
    script_answer.execute('DO notices')
    assert conn.notices


def test_a_notice_field_over_8_kib_is_cut_and_marked(scripts, gated):
    def answer(session: Session, text: str) -> None:
        size = 100_000 if text == 'SELECT long' else 100
        session.wire.send(notice('m' * size))
        default_query(session, 'SELECT 1')

    conn, gate = gated(scripts(answer))
    conn.cursor().execute('SELECT long')
    [said] = conn.notices
    assert said.strip().endswith('...') and len(said) <= MAX_FIELD + 64
    # The mutation pair: a short notice comes whole
    del conn.notices[:]
    conn.cursor().execute('SELECT short')
    [said] = conn.notices
    assert 'm' * 100 in said and '...' not in said


def test_an_error_field_over_8_kib_is_cut_and_one_error_a_cycle_is_forwarded(scripts, gated):
    def answer(session: Session, text: str) -> None:
        session.wire.send(error('42601', 'e' * 100_000), error('42000', 'second'), ready())

    conn, gate = gated(scripts(answer))
    with pytest.raises(psycopg2.ProgrammingError) as info:
        conn.cursor().execute('SELECT bad')
    primary = info.value.diag.message_primary
    assert primary.endswith('...') and len(primary) <= MAX_FIELD + 3
    assert info.value.pgcode == '42601' and 'second' not in str(info.value)
    assert gate.alive


# ==== COPY OUT ===================================================================


def _copy(rows: int, size: int) -> Callable[[Session, str], None]:
    def answer(session: Session, text: str) -> None:
        session.wire.send(
            message(b'H', b'\x00' + struct.pack('!H', 1) + struct.pack('!H', 0)),
            *(message(b'd', b'c' * size) for _ in range(rows)),
            message(b'c', b''),
            complete(f'COPY {rows}'),
            ready(),
        )

    return answer


def test_copy_out_under_the_budget_reaches_psycopg2s_own_refusal_and_the_session_lives(scripts, gated):
    conn, gate = gated(scripts(_copy(3, 10)))
    gate.arm(10_000)
    with pytest.raises(psycopg2.ProgrammingError):
        conn.cursor().execute('COPY t TO STDOUT')
    time.sleep(0.3)
    assert gate.alive


def test_copy_out_over_the_budget_closes_the_session(scripts, gated):
    # The mutation pair of the above: the same stream past its budget cannot be padded, so the gate closes
    conn, gate = gated(scripts(_copy(10, 1000)))
    gate.arm(1000)
    with pytest.raises(psycopg2.Error):
        conn.cursor().execute('COPY t TO STDOUT')
    until(lambda: not gate.alive)


# ==== Message types and lengths ==================================================


@pytest.mark.parametrize(
    'sent',
    [
        pytest.param(message(b'W', b'\x00' + struct.pack('!H', 0)), id='CopyBothResponse'),
        pytest.param(message(b'V', struct.pack('!i', 1) + b'x'), id='FunctionCallResponse'),
        pytest.param(message(b'R', struct.pack('!i', 3)), id='authentication-after-login'),
        pytest.param(message(b'?', b'what'), id='unknown-type'),
        pytest.param(b'D' + struct.pack('!I', 3), id='length-under-4'),
        pytest.param(b'D' + struct.pack('!I', (1 << 30) + 1), id='length-over-1-GiB'),
        pytest.param(message(b'S', b'x' * (64 * 1024 + 1)), id='ParameterStatus-over-64-KiB'),
        pytest.param(message(b'T', b'x' * (1024 * 1024 + 1)), id='RowDescription-over-1-MiB'),
    ],
)
def test_a_message_the_gate_does_not_take_closes_the_session(scripts, gated, sent):
    held = threading.Event()

    def answer(session: Session, text: str) -> None:
        if text == 'SELECT bad':
            session.wire.send(sent)
            held.wait(10)
            return
        default_query(session, text)

    conn, gate = gated(scripts(answer))
    try:
        with pytest.raises(psycopg2.OperationalError):
            conn.cursor().execute('SELECT bad')
        until(lambda: not gate.alive)
    finally:
        held.set()


@pytest.mark.parametrize(
    'sent',
    [
        pytest.param(message(b'S', b'name\x00' + b'v' * 1000 + b'\x00'), id='ParameterStatus-within-64-KiB'),
        pytest.param(message(b'K', struct.pack('!I', 9) + b'\x01' * 4), id='BackendKeyData-after-login-dropped'),
        pytest.param(message(b'A', struct.pack('!I', 9) + b'chan\x00hello\x00'), id='Notification-dropped'),
    ],
)
def test_the_mutation_pair_a_message_within_its_bound_passes_and_the_session_lives(scripts, gated, sent):
    def answer(session: Session, text: str) -> None:
        session.wire.send(sent)
        default_query(session, 'SELECT 1')

    conn, gate = gated(scripts(answer))
    cur = conn.cursor()
    cur.execute('SELECT fine')
    assert cur.fetchall() == [('1',)] and gate.alive


# ==== BackendKeyData and cancel ==================================================


@pytest.mark.parametrize('secret_bytes', [4, 256])
def test_libpq_gets_the_gates_own_key_and_a_cancel_carries_the_real_one(scripts, secret_bytes):
    real = struct.pack('!I', 31337) + bytes(range(256))[:secret_bytes]
    script = scripts(key=real)
    gate = open_gate(script.dsn(), connect_timeout=5, party='org-a', memory=DoorMemory())
    try:
        _, messages = raw_login(gate)
        keys = [body for kind, body in messages if kind == b'K']
        assert keys == [GATE_KEY] and GATE_KEY != real
        gate.cancel()
        assert script.cancelled.wait(5)
        assert script.cancels == [real]
    finally:
        gate.close()


def test_a_cancel_reaches_the_running_statement_through_the_gate(scripts, gated):
    script = None

    def answer(session: Session, text: str) -> None:
        if text == 'SELECT pg_sleep(60)':
            assert script.cancelled.wait(10)
            session.wire.send(error('57014', 'canceling statement due to user request'), ready())
            return
        default_query(session, text)

    script = scripts(answer)
    conn, gate = gated(script)
    box: Dict[str, Any] = {}

    def run() -> None:
        try:
            conn.cursor().execute('SELECT pg_sleep(60)')
        except Exception as caught:  # noqa: BLE001 - the test reads what came back
            box['error'] = caught

    thread = threading.Thread(target=run)
    thread.start()
    until(lambda: script.sessions and script.sessions[0].queries)
    gate.cancel()
    thread.join(10)
    assert isinstance(box.get('error'), psycopg2.extensions.QueryCanceledError)
    assert script.cancels == [DEFAULT_KEY]
    # The session lives on after a cancel
    cur = conn.cursor()
    cur.execute('SELECT 1')
    assert cur.fetchall() == [('1',)]


def test_a_cancel_with_no_session_sends_nothing(scripts):
    script = scripts()
    gate = open_gate(script.dsn(), connect_timeout=5, party='org-a', memory=DoorMemory())
    try:
        gate.cancel()
        time.sleep(0.3)
        assert script.cancels == [] and script.connections == 0
    finally:
        gate.close()


# ==== The listener ===============================================================


def test_a_thousand_strangers_never_stop_the_doors_own_connect(scripts, caplog):
    caplog.set_level(logging.DEBUG)
    script = scripts()
    gate = open_gate(script.dsn(), connect_timeout=10, party='org-a', memory=DoorMemory())
    token = gate.libpq_params()['password']
    port = int(gate.libpq_params()['port'])
    stop = threading.Event()
    held: List[socket.socket] = []

    def strangers() -> None:
        for index in range(1000):
            if stop.is_set():
                return
            try:
                sock = socket.create_connection(('127.0.0.1', port), timeout=2)
            except OSError:
                continue
            try:
                if index % 50 == 0:
                    # Silent: costs its 2 s and a closed socket
                    held.append(sock)
                    continue
                body = struct.pack('!I', 3 << 16) + b'user\x00u\x00\x00'
                sock.sendall(struct.pack('!I', len(body) + 4) + body)
                if index % 3 == 0:
                    sock.sendall(b'garbage' * 10)
                else:
                    sock.recv(64)
                    sock.sendall(message(b'p', b'not-the-token\x00'))
            except OSError:
                pass
            finally:
                if sock not in held:
                    sock.close()

    thread = threading.Thread(target=strangers)
    thread.start()
    try:
        time.sleep(0.05)
        started = time.monotonic()
        conn = psycopg2.connect(connect_timeout=libpq_timeout(gate), **gate.libpq_params())
        try:
            cur = conn.cursor()
            cur.execute('SELECT 1')
            assert cur.fetchall() == [('1',)]
            assert time.monotonic() - started < gate.connect_seconds
        finally:
            conn.close()
    finally:
        stop.set()
        thread.join(30)
        for sock in held:
            sock.close()
        gate.close()
    # Not once, anywhere: the token is never in a log line
    assert token not in caplog.text
    assert all(token not in str(record.args) for record in caplog.records)


def test_a_mismatch_never_burns_the_token(scripts):
    script = scripts()
    gate = open_gate(script.dsn(), connect_timeout=5, party='org-a', memory=DoorMemory())
    try:
        params = gate.libpq_params()
        wrong = dict(params, password='a-guess')
        with pytest.raises(psycopg2.OperationalError):
            psycopg2.connect(connect_timeout=3, **wrong)
        assert script.connections == 0
        conn = psycopg2.connect(connect_timeout=libpq_timeout(gate), **params)
        conn.close()
        # The mutation pair: once matched, the token is burned and the listener closed
        assert gate.libpq_params()['password'] == ''
        with pytest.raises(psycopg2.OperationalError):
            psycopg2.connect(connect_timeout=3, **params)
    finally:
        gate.close()


def _first_answer(sock: socket.socket) -> bytes:
    """The type of the first message after the password: ``R`` (logged in), ``E`` (refused), or b'' (closed)."""
    try:
        head = sock.recv(1)
    except OSError:
        return b''
    return head


def test_the_right_token_on_two_connections_at_once_logs_in_only_one(scripts):
    # Failing first if a second proving connection did not re-check the match after its own await:
    # two connections present the right token at the same moment; one upstream login, one connection served
    script = scripts()
    gate = open_gate(script.dsn(), connect_timeout=5, party='org-a', memory=DoorMemory())
    socks: List[socket.socket] = []
    try:
        token = gate.libpq_params()['password']
        port = int(gate.libpq_params()['port'])
        body = struct.pack('!I', 3 << 16) + b'user\x00u\x00database\x00db\x00\x00'
        for _ in range(2):
            sock = socket.create_connection(('127.0.0.1', port), timeout=5)
            sock.sendall(struct.pack('!I', len(body) + 4) + body)
            # The password request: the gate asks each for the token
            assert sock.recv(1) == b'R'
            sock.recv(64)
            socks.append(sock)
        # Both passwords leave together, before the gate has proved either
        barrier = threading.Barrier(2)
        password = message(b'p', token.encode('ascii') + b'\x00')

        def send(sock: socket.socket) -> None:
            barrier.wait(5)
            sock.sendall(password)

        threads = [threading.Thread(target=send, args=(sock,)) for sock in socks]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(5)
        answers = sorted(_first_answer(sock) for sock in socks)
        assert answers.count(b'R') == 1, answers
        assert script.connections == 1
        assert gate.libpq_params()['password'] == ''
    finally:
        for sock in socks:
            sock.close()
        gate.close()


def test_the_token_never_reaches_a_log_or_an_error_of_a_refused_login(scripts, caplog):
    caplog.set_level(logging.DEBUG)
    script = scripts(auth='cleartext', password='server-side')
    gate = open_gate(
        f'postgresql://u:wrong-pw@127.0.0.1:{script.port}/db?sslmode=disable',
        connect_timeout=5,
        party='org-a',
        memory=DoorMemory(),
    )
    token = gate.libpq_params()['password']
    try:
        with pytest.raises(psycopg2.OperationalError) as info:
            psycopg2.connect(connect_timeout=libpq_timeout(gate), **gate.libpq_params())
        text = str(info.value)
        assert "refused the connection's password" in text
        for secret in (token, 'wrong-pw', 'server-side'):
            assert secret not in text and secret not in caplog.text
        assert token not in repr(gate)
    finally:
        gate.close()


def test_no_upstream_is_opened_before_the_token_matches(scripts):
    script = scripts()
    gate = open_gate(script.dsn(), connect_timeout=5, party='org-a', memory=DoorMemory())
    try:
        sock = socket.create_connection(('127.0.0.1', int(gate.libpq_params()['port'])), timeout=5)
        body = struct.pack('!I', 3 << 16) + b'user\x00u\x00\x00'
        sock.sendall(struct.pack('!I', len(body) + 4) + body)
        time.sleep(0.3)
        sock.close()
        assert script.connections == 0
    finally:
        gate.close()


def test_the_listener_closes_at_the_connect_deadline_with_no_match(scripts):
    script = scripts()
    gate = open_gate(script.dsn(), connect_timeout=2, party='org-a', memory=DoorMemory())
    params = gate.libpq_params()
    until(lambda: not gate.alive, seconds=5)
    with pytest.raises(psycopg2.OperationalError):
        psycopg2.connect(connect_timeout=2, **params)
    assert script.connections == 0


@pytest.mark.skipif(sys.platform != 'win32', reason='SO_EXCLUSIVEADDRUSE is the Windows bind')
def test_no_other_socket_can_bind_a_live_gates_port():
    # Without the exclusive bind, a socket of the same user with SO_REUSEADDR binds the port and answers the
    # door's libpq, which sends it the token
    gate = open_gate('postgresql://u@127.0.0.1:1/db?sslmode=disable', connect_timeout=5, party='p')
    thief = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        thief.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        with pytest.raises(OSError):
            thief.bind(('127.0.0.1', int(gate.libpq_params()['port'])))
        # The mutation pair: the same thief binds a port no gate holds
        thief.bind(('127.0.0.1', 0))
    finally:
        thief.close()
        gate.close()


def _read_to_eof(sock: socket.socket, seconds: float) -> bytes:
    """Everything a socket receives until its peer closes it (a reset counts as closed)."""
    sock.settimeout(seconds)
    got = b''
    while True:
        try:
            chunk = sock.recv(64)
        except ConnectionError:
            return got
        if not chunk:
            return got
        got += chunk


@pytest.mark.parametrize(
    'first, answer',
    [
        pytest.param(struct.pack('!II', pg_gate.MAX_STRANGER_BYTES + 1, 3 << 16), b'', id='oversized-startup'),
        pytest.param(struct.pack('!II', 16, CANCEL_REQUEST) + DEFAULT_KEY, b'', id='CancelRequest'),
        pytest.param(struct.pack('!II', 8, SSL_REQUEST), b'N', id='SSLRequest'),
        pytest.param(struct.pack('!II', 8, 80877104), b'N', id='GSSENCRequest'),
        pytest.param(struct.pack('!II', 8, SSL_REQUEST) * 3, b'NN', id='a-third-encryption-request'),
    ],
)
def test_a_strangers_protocol_bytes_get_nothing_but_n_and_a_closed_socket(scripts, first, answer):
    script = scripts()
    gate = open_gate(script.dsn(), connect_timeout=10, party='org-a', memory=DoorMemory())
    try:
        sock = socket.create_connection(('127.0.0.1', int(gate.libpq_params()['port'])), timeout=5)
        try:
            sock.sendall(first)
            assert _read_to_eof(sock, pg_gate.STRANGER_SECONDS + 2) == answer
        finally:
            sock.close()
        # Nothing reached the database, no cancel was forwarded, and the door's own connect still succeeds
        assert script.connections == 0 and script.cancels == []
        psycopg2.connect(connect_timeout=libpq_timeout(gate), **gate.libpq_params()).close()
    finally:
        gate.close()


@pytest.mark.parametrize('cap', ['MAX_LISTENER_STRANGERS', 'MAX_STRANGERS'])
def test_at_a_strangers_cap_the_oldest_is_closed_and_the_doors_connection_is_read(scripts, monkeypatch, cap):
    # A cap per listener and per process; past it the oldest read is closed, never the newest
    runner = pg_gate._runner()
    until(lambda: not runner.strangers)
    monkeypatch.setattr(pg_gate, cap, 4)
    script = scripts()
    holder_gate = open_gate(script.dsn(), connect_timeout=10, party='org-a', memory=DoorMemory())
    gate = (
        holder_gate
        if cap == 'MAX_LISTENER_STRANGERS'
        else open_gate(script.dsn(), connect_timeout=10, party='org-b', memory=DoorMemory())
    )
    port = int(holder_gate.libpq_params()['port'])
    held: List[socket.socket] = []
    try:
        for count in range(1, 5):
            held.append(socket.create_connection(('127.0.0.1', port), timeout=5))
            until(lambda count=count: len(holder_gate._strangers) == count)
        # At the cap: the door's own connection is read, and the oldest stranger is closed for it at once
        conn = psycopg2.connect(connect_timeout=libpq_timeout(gate), **gate.libpq_params())
        try:
            assert _read_to_eof(held[0], 1.0) == b''
            # The mutation pair: the newer strangers are still being read (closed only at their 2 s). Read while the
            # door's session is open: its end closes every connection the gate still reads, the strangers included
            held[-1].settimeout(0.2)
            with pytest.raises(socket.timeout):
                held[-1].recv(1)
        finally:
            conn.close()
    finally:
        for sock in held:
            sock.close()
        gate.close()
        holder_gate.close()


def test_a_close_during_the_upstream_login_closes_the_session_it_opened(scripts):
    # Failing first: _end cancelled only the pumps, so a login in progress went on and kept its session
    script = scripts(stall_login=True)
    gate = open_gate(script.dsn(), connect_timeout=10, party='org-a', memory=DoorMemory())
    box: Dict[str, Any] = {}

    def connect() -> None:
        try:
            psycopg2.connect(connect_timeout=libpq_timeout(gate), **gate.libpq_params())
        except Exception as caught:  # noqa: BLE001 - the test reads what came back
            box['error'] = caught

    thread = threading.Thread(target=connect)
    thread.start()
    try:
        assert script.stalled.wait(5)
        gate.close()
        # Well before the login's own 10 s bound: the database sees its connection closed
        assert script.sessions[0].closed.wait(2)
        thread.join(10)
        assert isinstance(box.get('error'), psycopg2.OperationalError)
    finally:
        gate.close()


def test_a_listener_put_up_after_open_gate_gave_up_on_a_stalled_loop_is_never_left_listening(monkeypatch):
    # Failing first: the result's timeout did not cancel _listen, which then ran after the gate had ended
    made: List[Any] = []

    class Recorded(pg_gate.Gate):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            made.append(self)

    monkeypatch.setattr(pg_gate, 'Gate', Recorded)
    monkeypatch.setattr(pg_gate, 'LISTEN_START_SECONDS', 0.2)
    runner = pg_gate._runner()
    runner.loop.call_soon_threadsafe(time.sleep, 1.0)
    with pytest.raises(pg_gate.DoorConnectFailure):
        open_gate('postgresql://u@127.0.0.1:1/db?sslmode=disable', connect_timeout=5, party='p')
    # The loop runs again: the gate's listener was never put up, or was closed at once
    done = asyncio.run_coroutine_threadsafe(asyncio.sleep(0.1), runner.loop)
    done.result(5)
    [gate] = made
    assert gate._server is None and gate._listen_sock is None and not gate.alive


def test_a_dead_loop_closes_its_listener_and_every_connection_still_being_read():
    # A server's own sockets have no close() off its loop, so a dead loop left them open
    runner = pg_gate._Runner()
    config = pg_gate.read_config('postgresql://u@127.0.0.1:1/db?sslmode=disable', 5)
    gate = pg_gate.Gate(config, 'org-a', DoorMemory(), runner)
    port = asyncio.run_coroutine_threadsafe(gate._listen(), runner.loop).result(5)
    stranger = socket.create_connection(('127.0.0.1', port), timeout=5)
    try:
        until(lambda: len(gate._strangers) == 1)

        def die() -> None:
            raise SystemExit('the loop dies')

        runner.loop.call_soon_threadsafe(die)
        runner.thread.join(5)
        assert runner.dead and not gate.alive
        # The connection being read sees its end at once (a libpq there would otherwise wait out its timeout)
        assert _read_to_eof(stranger, 1.0) == b''
        # The listener is closed: nothing accepts on its port
        with pytest.raises(OSError):
            socket.create_connection(('127.0.0.1', port), timeout=1).close()
    finally:
        stranger.close()


def test_try_reserve_takes_what_fits_at_once_and_never_waits_for_the_rest():
    # The graph door asks for a text writer's step past the old path's bound this way: held only when the pool grants
    # it at once, a refusal answered without a wait and with nothing held
    memory = DoorMemory(1000, 1.0)
    config = pg_gate.read_config('postgresql://u@127.0.0.1:1/db?sslmode=disable', 5)
    gate = pg_gate.Gate(config, 'org-a', memory, pg_gate._runner())
    try:
        assert gate.try_reserve(0) and gate.try_reserve(600) and gate.held == 600
        started = time.monotonic()
        assert not gate.try_reserve(500)
        assert time.monotonic() - started < 0.5
        assert gate.held == memory.used == 600
        # The mutation pair: what fits is taken
        assert gate.try_reserve(400) and gate.held == memory.used == 1000
    finally:
        gate.release()
    assert memory.used == 0


def test_a_refused_at_once_ask_leaves_no_limit_for_a_later_refusal_to_name():
    # The writer's larger step, tried at once and refused, is a refusal no caller sees: the old path's own ask follows.
    # It records no limit, so a later refusal on the connection names its own limit, or the pool's, never that one
    memory = DoorMemory(1000, 1.0)
    config = pg_gate.read_config('postgresql://u@127.0.0.1:1/db?sslmode=disable', 5)
    gate = pg_gate.Gate(config, 'org-a', memory, pg_gate._runner())
    try:
        # An ask larger than the pool, at once: refused, and nothing recorded (the oversize limit would be)
        assert not gate.try_reserve(5000)
        assert gate._holder.limit is None and gate.memory_limit() == pg_gate.LIMIT_POOL
        # An ask past what is free, at once: refused, nothing recorded, nothing held
        assert gate.try_reserve(600)
        assert not gate.try_reserve(500)
        assert gate._holder.limit is None and gate.held == memory.used == 600
        # The old path's smaller ask then succeeds, and the connection still names no limit
        assert gate.try_reserve(300) and gate.held == 900
        assert gate.memory_limit() == pg_gate.LIMIT_POOL
    finally:
        gate.release()
    assert memory.used == 0
    # The mutation pair: the pool's own at-once ask with the note does record the limit
    holder = Holder(party='p')
    assert not memory.try_reserve(holder, 5000)
    assert holder.limit is not None


def test_dns_and_pbkdf2_run_on_the_gates_own_daemon_threads(monkeypatch):
    # The loop's default executor is joined at the interpreter's exit
    seen: List[threading.Thread] = []
    real = hashlib.pbkdf2_hmac

    def recorded(*args: Any) -> bytes:
        seen.append(threading.current_thread())
        return real(*args)

    monkeypatch.setattr(pg_gate.hashlib, 'pbkdf2_hmac', recorded)
    gate = open_gate('postgresql://u@127.0.0.1:1/db?sslmode=disable', connect_timeout=5, party='p')
    try:
        runner = pg_gate._runner()
        asyncio.run_coroutine_threadsafe(gate._derive(b'pw', b'salt', 2), runner.loop).result(5)
        [thread] = seen
        assert thread.daemon and thread.name.startswith(pg_gate.GATE_THREAD)
        assert pg_gate._EXECUTOR.submit(threading.current_thread).result(5).daemon
    finally:
        gate.close()


# ==== The upstream login =========================================================


def test_the_login_is_the_dsns_and_passes_the_startup_through(scripts, gated):
    script = scripts(auth='md5', password='pencil')
    conn, gate = gated(script, extra='&application_name=from-dsn&options=-c%20work_mem%3D4MB')
    session = script.sessions[0]
    assert (session.params['user'], session.params['database']) == ('u', 'db')
    assert session.params['application_name'] == 'from-dsn'
    assert session.params['options'] == '-c work_mem=4MB'
    # libpq's own startup values win over the DSN's (the door's options, its application name)
    conn2, _ = gated(script, extra='&application_name=from-dsn', application_name='from-door')
    assert script.sessions[1].params['application_name'] == 'from-door'
    assert 'password' not in session.params


def test_fallback_application_name_is_sent_as_application_name_never_by_its_own_name(scripts, gated):
    # PostgreSQL refuses an unknown startup parameter, so every login failed
    script = scripts()
    gated(script, extra='&fallback_application_name=fallback')
    assert script.sessions[0].params.get('application_name') == 'fallback'
    assert 'fallback_application_name' not in script.sessions[0].params
    # The mutation pair: application_name named beside it wins, as libpq does
    gated(script, extra='&fallback_application_name=fallback&application_name=named')
    assert script.sessions[1].params.get('application_name') == 'named'
    assert 'fallback_application_name' not in script.sessions[1].params


@pytest.mark.parametrize(
    'query, door, seconds',
    [
        ('&connect_timeout=7', None, 7.0),
        ('&connect_timeout=1', None, 2.0),
        ('&connect_timeout=0', None, pg_gate.DEFAULT_CONNECT_TIMEOUT),
        ('', None, pg_gate.DEFAULT_CONNECT_TIMEOUT),
        # The door's own wins, as a keyword beats the DSN's in libpq
        ('&connect_timeout=7', 3, 3.0),
        ('&connect_timeout=soon', 3, 3.0),
    ],
)
def test_the_dsns_connect_timeout_is_honoured_where_the_door_passes_none(query, door, seconds):
    # Listed honoured, never read
    config = pg_gate.read_config(f'postgresql://u@db.internal/db?sslmode=require{query}', door)
    assert config.host_seconds == seconds


def test_a_connect_timeout_the_gate_takes_must_be_a_whole_number():
    with pytest.raises(GateRefusal) as info:
        pg_gate.read_config('postgresql://u@db.internal/db?sslmode=require&connect_timeout=soon', None)
    assert 'connect_timeout' in str(info.value)


def test_the_cancels_socket_gets_the_sessions_keepalives(scripts, monkeypatch):
    # Failing first: keepalives were set on the upstream socket only
    calls: List[Dict[str, int]] = []
    real = pg_gate._keepalives
    monkeypatch.setattr(
        pg_gate, '_keepalives', lambda writer, settings: (calls.append(settings), real(writer, settings))
    )
    script = scripts()
    gate = open_gate(script.dsn('&keepalives_idle=30'), connect_timeout=5, party='org-a', memory=DoorMemory())
    try:
        # The login's socket is kept: dropped, it closes, the gate's session ends, and there is nothing to cancel
        wire, _ = raw_login(gate)
        assert len(calls) == 1
        gate.cancel()
        assert script.cancelled.wait(5)
        assert calls == [{'keepalives_idle': 30}, {'keepalives_idle': 30}]
    finally:
        gate.close()


@pytest.mark.parametrize('verifier', ['wrong', 'absent'])
def test_a_wrong_or_absent_scram_server_signature_ends_the_login(scripts, verifier):
    script = scripts(auth='scram', verifier=verifier)
    gate = open_gate(script.dsn(), connect_timeout=5, party='org-a', memory=DoorMemory())
    try:
        with pytest.raises(psycopg2.OperationalError):
            psycopg2.connect(connect_timeout=libpq_timeout(gate), **gate.libpq_params())
        assert not gate.alive
    finally:
        gate.close()
    # The mutation pair: the right signature logs in
    right = scripts(auth='scram')
    gate = open_gate(right.dsn(), connect_timeout=5, party='org-a', memory=DoorMemory())
    try:
        psycopg2.connect(connect_timeout=libpq_timeout(gate), **gate.libpq_params()).close()
    finally:
        gate.close()


@pytest.mark.parametrize('verifier', ['wrong', 'absent'])
def test_a_refused_login_ends_the_gate_before_libpq_can_read_the_refusal(scripts, monkeypatch, verifier):
    # Failing first: the gate wrote the error to libpq and only then ended, so a caller woken by the error could
    # find the gate still alive (seen on a Linux runner). The gate's state is taken as the refusal is written
    seen: List[bool] = []
    real = pg_gate._error_response

    def recorded(sqlstate: str, words: str) -> bytes:
        seen.append(gate.alive)
        return real(sqlstate, words)

    monkeypatch.setattr(pg_gate, '_error_response', recorded)
    script = scripts(auth='scram', verifier=verifier)
    gate = open_gate(script.dsn(), connect_timeout=5, party='org-a', memory=DoorMemory())
    try:
        with pytest.raises(psycopg2.OperationalError):
            psycopg2.connect(connect_timeout=libpq_timeout(gate), **gate.libpq_params())
        assert seen == [False]
        assert not gate.alive
    finally:
        gate.close()


def test_a_scram_iteration_count_over_the_bound_is_refused_before_deriving(scripts, monkeypatch):
    from ai.egress.login.postgres import MAX_SCRAM_ITERATIONS

    derived: List[int] = []
    real = hashlib.pbkdf2_hmac
    monkeypatch.setattr(pg_gate.hashlib, 'pbkdf2_hmac', lambda *args: (derived.append(args[3]), real(*args))[1])
    script = scripts(auth='scram', iterations=MAX_SCRAM_ITERATIONS + 1)
    gate = open_gate(script.dsn(), connect_timeout=5, party='org-a', memory=DoorMemory())
    try:
        with pytest.raises(psycopg2.OperationalError):
            psycopg2.connect(connect_timeout=libpq_timeout(gate), **gate.libpq_params())
        assert derived == []
    finally:
        gate.close()


@pytest.fixture
def dead_port() -> Iterator[int]:
    """
    A port that refuses every connection for the whole test: a socket bound to it that never listens.

    A port closed and reused could be bound by anyone meanwhile; one held bound (without SO_REUSEADDR) cannot be
    taken by another socket, and a connection to it is refused because nothing listens.
    """
    dead = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        dead.bind(('127.0.0.1', 0))
        yield dead.getsockname()[1]
    finally:
        dead.close()


def test_a_host_list_goes_on_to_the_next_host_as_libpq_does(scripts, gated, dead_port):
    standby = scripts(status=(('in_hot_standby', 'on'), ('default_transaction_read_only', 'on')))
    primary = scripts(status=(('in_hot_standby', 'off'), ('default_transaction_read_only', 'off')))
    dsn = (
        f'postgresql://u:pencil@127.0.0.1:{dead_port},127.0.0.1:{standby.port},127.0.0.1:{primary.port}/db'
        '?sslmode=disable&target_session_attrs=read-write'
    )
    gate = open_gate(dsn, connect_timeout=3, party='org-a', memory=DoorMemory())
    try:
        conn = psycopg2.connect(connect_timeout=libpq_timeout(gate), **gate.libpq_params())
        conn.close()
        assert len(primary.sessions) == 1 and len(standby.sessions) == 1
    finally:
        gate.close()


def test_prefer_standby_never_dials_a_dead_host_again_in_its_second_pass(scripts, monkeypatch, dead_port):
    # A dead host and a primary: the first pass finds the dead host refusing and the primary no standby; the
    # second pass goes straight to the primary. Dialling the dead host again would spend the connect's budget twice
    primary = scripts(status=(('in_hot_standby', 'off'), ('default_transaction_read_only', 'off')))
    dialled: List[int] = []
    real = pg_gate.Gate._open

    async def counted(self: Any, config: Any, candidate: Any) -> Any:
        dialled.append(candidate.port)
        return await real(self, config, candidate)

    monkeypatch.setattr(pg_gate.Gate, '_open', counted)
    dsn = (
        f'postgresql://u:pencil@127.0.0.1:{dead_port},127.0.0.1:{primary.port}/db'
        '?sslmode=disable&target_session_attrs=prefer-standby'
    )
    gate = open_gate(dsn, connect_timeout=3, party='org-a', memory=DoorMemory())
    try:
        conn = psycopg2.connect(connect_timeout=libpq_timeout(gate), **gate.libpq_params())
        conn.autocommit = True
        try:
            cur = conn.cursor()
            cur.execute('SELECT 1')
            assert cur.fetchall() == [('1',)]
        finally:
            conn.close()
        # The dead host dialled once across both passes, the primary once in each
        assert dialled == [dead_port, primary.port, primary.port]
        # The login landed on the primary: its second pass's session is the one the statement ran on
        assert len(primary.sessions) == 2
        assert primary.sessions[1].queries == ['SELECT 1']
    finally:
        gate.close()


def test_one_upstream_silent_in_its_handshake_never_holds_up_another_gate(scripts, gated):
    # An ordering, not a duration: the other gate connects and answers while the silent handshake is provably still
    # pending (its connect neither returned nor timed out), so a loaded machine cannot turn it red. The silent
    # upstream then lets go, and the stalled connect ends in an error with its gate gone.
    silent = scripts(silent_tls=True)
    normal = scripts()
    stalled = open_gate(silent.dsn(sslmode='require'), connect_timeout=30, party='org-a', memory=DoorMemory())
    box: Dict[str, Any] = {}

    def connect_stalled() -> None:
        try:
            psycopg2.connect(connect_timeout=libpq_timeout(stalled), **stalled.libpq_params())
        except Exception as caught:  # noqa: BLE001 - the test reads what came back
            box['error'] = caught

    thread = threading.Thread(target=connect_stalled)
    thread.start()
    try:
        assert silent.stalled.wait(5)
        conn, _ = gated(normal)
        cur = conn.cursor()
        cur.execute('SELECT 1')
        assert cur.fetchall() == [('1',)]
        # The other gate was served while the stalled one still waits in its handshake
        assert thread.is_alive() and 'error' not in box
        silent.release.set()
        thread.join(10)
        assert not thread.is_alive()
        assert isinstance(box.get('error'), psycopg2.OperationalError)
        assert not stalled.alive
    finally:
        stalled.close()


def test_an_upstream_silent_in_its_handshake_is_ended_at_the_gates_connect_deadline(scripts):
    # The gate's own deadline ends a silent handshake: libpq waits 60 s here and the silent upstream lets go only
    # after 30 s, so a connect that ended within 20 s was ended by the gate's 1 s deadline (a 20x margin: no load
    # turns it red). Without the deadline, the connect would still be waiting at 20 s
    silent = scripts(silent_tls=True)
    gate = open_gate(silent.dsn(sslmode='require'), connect_timeout=1, party='org-a', memory=DoorMemory())
    box: Dict[str, Any] = {}

    def connect() -> None:
        try:
            psycopg2.connect(connect_timeout=60, **gate.libpq_params())
        except Exception as caught:  # noqa: BLE001 - the test reads what came back
            box['error'] = caught

    thread = threading.Thread(target=connect)
    thread.start()
    try:
        assert silent.stalled.wait(5)
        thread.join(20)
        assert not thread.is_alive()
        assert isinstance(box.get('error'), psycopg2.OperationalError)
        assert not gate.alive and not silent.release.is_set()
    finally:
        gate.close()
        silent.release.set()
        thread.join(5)


# ==== The byte pool at the wire ==================================================


def test_a_statement_reserves_nothing_until_its_rows_come_and_gives_back_at_release(scripts, gated):
    asked, go_on = threading.Event(), threading.Event()

    def answer(session: Session, text: str) -> None:
        asked.set()
        go_on.wait(10)
        session.wire.send(describe('a'), row(b'r' * 1000), row(b'r' * 1000), complete('SELECT 2'), ready())

    pool = DoorMemory()
    conn, gate = gated(scripts(answer), memory=pool)
    thread = threading.Thread(target=lambda: conn.cursor().execute('SELECT pg_sleep(1)'))
    gate.arm(MAX_RESULT_BYTES)
    thread.start()
    assert asked.wait(5)
    time.sleep(0.1)
    # Armed and waiting on the server (pg_sleep, a lock wait): nothing reserved
    assert pool.held('org-a') == 0
    go_on.set()
    thread.join(10)
    # The mutation pair: the rows that came are reserved at three times their wire bytes
    assert pool.held('org-a') == 2 * reserved(1000)
    gate.release()
    assert pool.held('org-a') == 0


def test_a_pool_wait_past_the_deadline_nulls_the_row_and_flags_memory(scripts, gated):
    pool = DoorMemory(100_000, 1.0)
    other = Holder('org-b')
    assert pool.try_reserve(other, 100_000)
    script = scripts(rows_of({'SELECT two': [[b'r' * 100], [b'r']]}))
    conn, gate = gated(script, memory=pool)
    gate.arm(MAX_RESULT_BYTES, deadline=time.monotonic() + 0.3)
    cur = conn.cursor()
    cur.execute('SELECT two')
    # One NULL row is forwarded and the cycle's later rows dropped (MAX_NULL_ROWS); the tag's count
    # is the statement's
    assert cur.fetchall() == [(None,)] and gate.flagged() == FLAG_MEMORY and gate.flagged_count() == 2
    # The mutation pair: with room, the same rows come whole
    pool.release(other)
    gate.arm(MAX_RESULT_BYTES, deadline=time.monotonic() + 0.3)
    cur.execute('SELECT two')
    assert cur.fetchall() == [('r' * 100,), ('r',)] and gate.flagged() is None


def test_the_clamp_keeps_one_statement_under_its_cap(scripts, gated):
    pool = DoorMemory(3 * 1024 * 1024, 1 / 3)
    # The cap is the pool x the share whoever else holds (a lone holder's too)
    ceiling = pool.cap // 3
    # The row that fits reserves no more than the cap with its column's cost (one past it is refused as
    # oversize, never shrunk to fit)
    fits = b'f' * ((pool.cap - pg_gate.COLUMN_COST) // 3 - row_wire(0))
    over = b'o' * (ceiling - row_wire(0) + 1)
    conn, gate = gated(scripts(rows_of({'SELECT fits': [[fits]], 'SELECT over': [[over]]})), memory=pool)
    cur = conn.cursor()
    gate.arm(MAX_RESULT_BYTES)
    cur.execute('SELECT over')
    assert cur.fetchall() == [(None,)] and gate.flagged() == FLAG_OVER_CAP
    gate.release()
    gate.arm(MAX_RESULT_BYTES)
    cur.execute('SELECT fits')
    assert cur.fetchall() == [(fits.decode(),)]
    assert pool.held('org-a') <= pool.cap


def test_a_closed_gate_gives_back_everything_it_held(scripts, gated):
    pool = DoorMemory()
    conn, gate = gated(scripts(rows_of({'SELECT rows': [[b'r' * 1000]] * 5})), memory=pool)
    conn.cursor().execute('SELECT rows')
    assert pool.held('org-a') > 0
    gate.close()
    until(lambda: pool.held('org-a') == 0)


def _rows_then_end(session: Session, text: str) -> None:
    """``SELECT rows``: five rows of 1000 bytes and ReadyForQuery, then the database ends the session."""
    if text == 'SELECT rows':
        session.wire.send(describe('a'), *(row(b'r' * 1000) for _ in range(5)), complete('SELECT 5'), ready())
        session.wire.sock.shutdown(socket.SHUT_RDWR)
        return
    default_query(session, text)


def test_the_database_ending_the_session_after_its_rows_leaves_what_the_door_holds_counted_for_its_reply(
    scripts, gated
):
    # Failing first: the gate's own end gave the holder's whole reservation back while the door
    # still held the statement's rows, so the reply's hand-over moved nothing and the reply was written uncounted
    pool = DoorMemory()
    conn, gate = gated(scripts(_rows_then_end), memory=pool)
    gate.arm(MAX_RESULT_BYTES)
    cur = conn.cursor()
    cur.execute('SELECT rows')
    assert len(cur.fetchall()) == 5
    kept = 5 * 1000
    gate.settle(kept)
    until(lambda: not gate.alive, 2)
    # Between the gate's end and the reply's write, the pool counts at least what the door holds
    assert pool.held('org-a') >= kept
    charge = gate.hand_over(kept)
    assert charge is not None and charge.size == kept
    # The operation's end gives back the rest; the reply's bytes stay counted until its frame is written
    gate.release()
    assert pool.held('org-a') == kept and pool.used == kept
    charge.release()
    assert pool.held('org-a') == 0 and pool.used == 0


def test_the_mutation_pair_the_doors_close_of_a_gate_that_ended_gives_back_what_it_kept(scripts, gated):
    pool = DoorMemory()
    conn, gate = gated(scripts(_rows_then_end), memory=pool)
    gate.arm(MAX_RESULT_BYTES)
    cur = conn.cursor()
    cur.execute('SELECT rows')
    cur.fetchall()
    gate.settle(5 * 1000)
    until(lambda: not gate.alive, 2)
    # The door lets the gate go with nothing handed over: everything it kept goes back, nothing is left counted
    gate.close()
    until(lambda: pool.held('org-a') == 0 and pool.used == 0)


def test_a_gate_closed_while_its_row_waits_for_the_pool_is_never_granted_and_holds_nothing(scripts, gated):
    # Failing first: release() granted the gate's own queued waiter from the bytes it had just freed, and
    # nothing released again
    pool = DoorMemory(10_000, 1.0)
    asked = threading.Event()

    def answer(session: Session, text: str) -> None:
        if text == 'SELECT wait':
            session.wire.send(describe('a'), row(b'k' * 1000))
            asked.set()
            time.sleep(0.5)
            session.wire.send(row(b'w' * 2000), complete('SELECT 2'), ready())
            return
        default_query(session, text)

    conn, gate = gated(scripts(answer), memory=pool)
    other = Holder('org-b')
    worker = threading.Thread(target=lambda: _quiet(lambda: conn.cursor().execute('SELECT wait')))
    gate.arm(MAX_RESULT_BYTES, deadline=time.monotonic() + 30)
    worker.start()
    assert asked.wait(5)
    until(lambda: pool.held('org-a') == reserved(1000))
    # The rest of the pool taken, so the second row waits in the queue
    assert pool.try_reserve(other, pool.capacity - pool.used)
    until(lambda: pool.waiting() == 1)
    gate.close()
    until(lambda: pool.waiting() == 0)
    pool.release(other)
    time.sleep(0.2)
    assert pool.held('org-a') == 0 and pool.held() == 0
    worker.join(10)


def _quiet(call: Callable[[], Any]) -> None:
    """Run a call whose failure the test does not read."""
    try:
        call()
    except Exception:  # noqa: BLE001 - the test reads the pool, not this
        pass


def test_a_pool_wait_ends_at_the_pools_ceiling_whatever_the_statements_deadline(scripts, gated):
    # Rule 3: an arm with a minute left still waits no longer than RR_DOORS_POOL_WAIT
    pool = DoorMemory(100_000, 1.0, pool_wait=0.3)
    other = Holder('org-b')
    assert pool.try_reserve(other, 100_000)
    conn, gate = gated(scripts(rows_of({'SELECT one': [[b'r' * 100]]})), memory=pool)
    gate.arm(MAX_RESULT_BYTES, deadline=time.monotonic() + 60)
    cur = conn.cursor()
    started = time.monotonic()
    cur.execute('SELECT one')
    assert cur.fetchall() == [(None,)] and gate.flagged() == FLAG_MEMORY
    assert time.monotonic() - started < 5
    # No row moved before the wait: the door may answer busy
    assert gate.flagged_rows() == 0
    # The mutation pair: with room, the same row comes whole and nothing is flagged
    pool.release(other)
    gate.arm(MAX_RESULT_BYTES, deadline=time.monotonic() + 60)
    cur.execute('SELECT one')
    assert cur.fetchall() == [('r' * 100,)] and gate.flagged() is None and gate.flagged_rows() == 0


def test_a_flag_counts_the_rows_forwarded_whole_before_it(scripts, gated):
    # Busy only before any row moved; the gate says how many did
    pool = DoorMemory(100_000, 1.0, pool_wait=0.3)
    first = reserved(10)
    other = Holder('org-b')
    assert pool.try_reserve(other, 100_000 - first)
    conn, gate = gated(scripts(rows_of({'SELECT two': [[b'r' * 10], [b's' * 10]]})), memory=pool)
    gate.arm(MAX_RESULT_BYTES, deadline=time.monotonic() + 60)
    cur = conn.cursor()
    cur.execute('SELECT two')
    assert cur.fetchall() == [('r' * 10,), (None,)] and gate.flagged() == FLAG_MEMORY
    assert gate.flagged_rows() == 1


def test_a_row_of_1664_null_columns_is_charged_libpqs_cost_per_column(scripts, gated):
    # max(3 x wire, 3 x wire + 16 x columns); a NULL column is 4 wire bytes but a PGresAttValue to libpq
    columns = pg_gate.MAX_COLUMNS
    names = tuple(f'c{index}' for index in range(columns))
    nulls = [None] * columns
    pool = DoorMemory()
    conn, gate = gated(scripts(rows_of({'SELECT nulls': [nulls]}, names)), memory=pool)
    conn.cursor().execute('SELECT nulls')
    wire = 1 + 4 + 2 + 4 * columns
    assert pool.held('org-a') == 3 * wire + 16 * columns == pg_gate.row_charge(wire, columns)
    # The mutation pair: a one-column row of the same wire size is charged 16 bytes, not 26,624
    gate.release()
    gate.arm(MAX_RESULT_BYTES)
    script_row = b'x' * (wire - row_wire(0))
    conn2, gate2 = gated(scripts(rows_of({'SELECT wide': [[script_row]]})), memory=pool, party='org-c')
    conn2.cursor().execute('SELECT wide')
    assert pool.held('org-c') == 3 * wire + 16


def test_a_row_declaring_more_than_1664_columns_closes_the_session_at_its_header(scripts, gated):
    too_many = pg_gate.MAX_COLUMNS + 1

    def answer(session: Session, text: str) -> None:
        session.wire.send(describe('a'), message(b'D', struct.pack('!H', too_many)), complete('SELECT 1'), ready())

    pool = DoorMemory()
    conn, gate = gated(scripts(answer), memory=pool)
    with pytest.raises(psycopg2.Error):
        conn.cursor().execute('SELECT forged')
    until(lambda: not gate.alive)
    assert pool.held('org-a') == 0


# ==== Close propagation ==========================================================


def test_libpq_closing_closes_the_upstream_at_once(scripts, gated):
    script = scripts()
    conn, gate = gated(script)
    conn.close()
    assert script.sessions[0].closed.wait(2)
    until(lambda: not gate.alive, 2)


def test_libpq_dropping_its_socket_closes_the_upstream_at_once(scripts):
    script = scripts()
    gate = open_gate(script.dsn(), connect_timeout=5, party='org-a', memory=DoorMemory())
    try:
        wire, _ = raw_login(gate)
        wire.sock.close()
        assert script.sessions[0].closed.wait(2)
    finally:
        gate.close()


def test_the_upstream_closing_closes_libpqs_side_at_once(scripts, gated):
    def answer(session: Session, text: str) -> None:
        if text == 'SELECT close':
            session.wire.sock.shutdown(socket.SHUT_RDWR)
            return
        default_query(session, text)

    conn, gate = gated(scripts(answer))
    with pytest.raises(psycopg2.OperationalError):
        conn.cursor().execute('SELECT close')
    until(lambda: not gate.alive, 2)


def test_gate_close_from_the_doors_thread_ends_both_sides(scripts, gated):
    script = scripts()
    conn, gate = gated(script)
    gate.close()
    assert script.sessions[0].closed.wait(3)
    with pytest.raises(psycopg2.Error):
        conn.cursor().execute('SELECT 1')
    assert not gate.alive


# ==== The DSN's parameters (spec §2) =============================================


#: Queries the gate refuses, each with the parameter its words must name: on every libpq (the pre-scan names a
#: parameter only libpq 18 knows, such as sslkeylogfile, where libpq 17 cannot read the text).
NOT_TAKEN = pytest.mark.parametrize(
    'query, name',
    [
        ('sslmode=require&service=door', 'service'),
        ('sslmode=require&passfile=/tmp/pgpass', 'passfile'),
        ('sslmode=require&sslkeylogfile=/tmp/keys', 'sslkeylogfile'),
        ('sslmode=require&replication=database', 'replication'),
        ('sslmode=require&sslnegotiation=direct', 'sslnegotiation'),
        ('sslmode=require&gssencmode=require', 'gssencmode'),
        ('sslmode=require&load_balance_hosts=random', 'load_balance_hosts'),
        ('sslmode=require&sslcertmode=require', 'sslcertmode'),
        ('sslmode=require&min_protocol_version=3.2', 'min_protocol_version'),
        ('sslmode=require&require_auth=md5,!password', 'require_auth'),
        ('sslmode=require&require_auth=kerberos', 'require_auth'),
        ('sslmode=require&target_session_attrs=whichever', 'target_session_attrs'),
        ('sslmode=require&channel_binding=maybe', 'channel_binding'),
        ('sslmode=require&keepalives_idle=soon', 'keepalives_idle'),
        ('sslmode=sometimes', 'sslmode'),
        ('sslmode=require&sslrootcert=system', 'sslrootcert'),
        ('sslmode=require&sslkey=/tmp/client.key', 'sslkey'),
        ('sslmode=verify-full&sslsni=0', 'sslsni'),
        ('sslmode=disable&sslcert=/tmp/client.crt&sslkey=/tmp/client.key', 'sslcert'),
        # Failing first: verify-ca trusted the system's roots with no root file named
        ('sslmode=verify-ca', 'sslrootcert'),
        # Failing first: a maximum below the minimum (TLSv1.2 when none is named) was a raw ValueError
        (
            'sslmode=require&ssl_min_protocol_version=TLSv1.3&ssl_max_protocol_version=TLSv1.2',
            'ssl_max_protocol_version',
        ),
        ('sslmode=require&ssl_max_protocol_version=TLSv1.1', 'ssl_max_protocol_version'),
        ('sslmode=require&oauth_issuer=https://issuer.example', 'oauth_issuer'),
        ('sslmode=require&scram_client_key=AAAA', 'scram_client_key'),
        ('sslmode=require&servicefile=/tmp/pg_service.conf', 'servicefile'),
        # A parameter libpq knows (16 and later) and the gate does not list: Step 1 names it after libpq's parse
        ('sslmode=require&gssdelegation=1', 'gssdelegation'),
    ],
)


@NOT_TAKEN
def test_a_parameter_the_gate_does_not_take_is_refused_in_words_naming_it(query, name):
    dsn = f'postgresql://u:s3cret-pw@db.internal:6432/tenant?{query}'
    with pytest.raises(GateRefusal) as info:
        open_gate(dsn, connect_timeout=3, party='org-a')
    text = str(info.value)
    assert name in text
    for leak in ('s3cret-pw', 'db.internal', '6432', 'tenant'):
        assert leak not in text


@pytest.mark.parametrize(
    'extra',
    [
        '&application_name=door',
        '&keepalives_idle=30&keepalives_interval=5&keepalives_count=3&tcp_user_timeout=1000',
        '&target_session_attrs=read-write',
        '&channel_binding=disable',
        '&channel_binding=require',
        '&gssencmode=disable',
        '&sslnegotiation=postgres',
        '&load_balance_hosts=disable',
        '&connect_timeout=7',
        '&ssl_min_protocol_version=TLSv1.3',
        '&require_auth=scram-sha-256,password',
        '&require_auth=!md5',
        # max_protocol_version opens where libpq knows it: test_the_protocol_version_parameters_...
        '&krbsrvname=postgres',
    ],
)
def test_the_mutation_pair_a_parameter_the_gate_takes_opens(extra):
    gate = open_gate(
        f'postgresql://u:s3cret-pw@db.internal:6432/tenant?sslmode=require{extra}', connect_timeout=3, party='org-a'
    )
    try:
        assert gate.alive
    finally:
        gate.close()


def test_a_dsn_libpq_cannot_read_is_refused_without_its_text():
    with pytest.raises(GateRefusal) as info:
        open_gate('host=db.internal password=s3cret-pw port', connect_timeout=3, party='org-a')
    assert str(info.value) == pg_gate.DSN_UNREADABLE
    assert info.value.__cause__ is None and info.value.__suppress_context__


# ==== The DSN on every libpq: the pre-scan ========================================

#: The parameters only libpq 18 knows: libpq 17 cannot read a text that names one.
LIBPQ_18_ONLY = (
    'min_protocol_version',
    'max_protocol_version',
    'sslkeylogfile',
    'servicefile',
    'oauth_issuer',
    'oauth_client_id',
    'oauth_client_secret',
    'oauth_scope',
    'scram_client_key',
    'scram_server_key',
)


def _libpq_17_says(name: str) -> str:
    """The gate's sentence for a libpq-18 parameter on libpq 17."""
    return f"this server's PostgreSQL client library (libpq 17) does not support {name}; remove it from the connection"


@pytest.fixture
def libpq_17(monkeypatch):
    """
    The gate on libpq 17, whatever libpq the test runs on: the version says 170009, and parse_dsn reads the text
    with the real libpq, then refuses it when what it read names a libpq-18 parameter (as libpq 17's
    PQconninfoParse does). The names are libpq's own reading, so a name inside a quoted, escaped or encoded value
    is the value, as on libpq 17.

    Yields the texts parse_dsn was given, so a test sees whether libpq's parse was reached.
    """
    real = psycopg2.extensions.parse_dsn
    given: List[str] = []

    def parse_dsn(text: str) -> Dict[str, str]:
        given.append(text)
        parsed = real(text)
        if any(name in parsed for name in LIBPQ_18_ONLY):
            raise psycopg2.ProgrammingError('invalid connection option')
        return parsed

    monkeypatch.setattr(psycopg2.extensions, 'parse_dsn', parse_dsn)
    monkeypatch.setattr(pg_gate, '_libpq_version', lambda: 170009)
    yield given


@NOT_TAKEN
def test_on_libpq_17_a_parameter_the_gate_does_not_take_is_still_refused_by_name(libpq_17, query, name):
    # Failing first (the Linux build, libpq 17): sslkeylogfile and min_protocol_version=3.2 were DSN_UNREADABLE
    dsn = f'postgresql://u:s3cret-pw@db.internal:6432/tenant?{query}'
    with pytest.raises(GateRefusal) as info:
        pg_gate.read_config(dsn, 3)
    text = str(info.value)
    assert name in text and text != pg_gate.DSN_UNREADABLE
    for leak in ('s3cret-pw', 'db.internal', '6432', 'tenant'):
        assert leak not in text


@pytest.mark.parametrize('simulated', [True, False])
@pytest.mark.parametrize(
    'dsn, name',
    [
        ("host=db.internal user=u sslmode=require sslkeylogfile='/tmp/k s'", 'sslkeylogfile'),
        ('host=db.internal user=u sslmode=require oauth_client_id = door', 'oauth_client_id'),
        ('host=db.internal user=u sslmode=require gssdelegation=1', 'gssdelegation'),
    ],
)
def test_a_parameter_in_key_value_text_is_refused_by_name_on_every_libpq(request, dsn, name, simulated):
    if simulated:
        request.getfixturevalue('libpq_17')
    with pytest.raises(GateRefusal) as info:
        pg_gate.read_config(dsn, 3)
    assert name in str(info.value) and str(info.value) != pg_gate.DSN_UNREADABLE


#: DSNs naming a protocol-version parameter with a value the gate takes, each with the name refused where the
#: running libpq does not know it (min first, as NEWER_LIBPQ lists them).
PROTOCOL_TAKEN = pytest.mark.parametrize(
    'dsn, name',
    [
        (
            'postgresql://u:s3cret-pw@db.internal:6432/tenant?sslmode=require&max_protocol_version=3.2',
            'max_protocol_version',
        ),
        (
            'postgresql://u:s3cret-pw@db.internal:6432/tenant?sslmode=require&max_protocol_version=latest',
            'max_protocol_version',
        ),
        (
            'postgresql://u:s3cret-pw@db.internal:6432/tenant?sslmode=require&min_protocol_version=3.0',
            'min_protocol_version',
        ),
        (
            'postgresql://u:s3cret-pw@db.internal:6432/tenant?sslmode=require&max_protocol_version=3.0'
            '&min_protocol_version=3.0',
            'min_protocol_version',
        ),
        (
            "host=db.internal user=u password=s3cret-pw sslmode=require max_protocol_version = '3.2'",
            'max_protocol_version',
        ),
    ],
)


@PROTOCOL_TAKEN
def test_the_protocol_version_parameters_open_where_libpq_knows_them_and_are_refused_by_name_where_not(dsn, name):
    # One answer per libpq, never a skip: libpq 18 opens it as before; libpq 17 (the Linux build) refuses it by name
    version = psycopg2.extensions.libpq_version()
    if version >= pg_gate.NEWER_LIBPQ[name]:
        gate = open_gate(dsn, connect_timeout=3, party='org-a')
        try:
            assert gate.alive
        finally:
            gate.close()
        return
    with pytest.raises(GateRefusal) as info:
        open_gate(dsn, connect_timeout=3, party='org-a')
    assert str(info.value) == pg_gate._libpq_lacks(name, version)


@PROTOCOL_TAKEN
def test_on_libpq_17_a_protocol_version_parameter_is_refused_by_name_before_libpq_reads_the_text(libpq_17, dsn, name):
    with pytest.raises(GateRefusal) as info:
        pg_gate.read_config(dsn, 3)
    assert str(info.value) == _libpq_17_says(name)
    assert 's3cret-pw' not in str(info.value) and 'db.internal' not in str(info.value)
    # Refused on the pre-scan's reading: libpq's parse, which would call the text unreadable, was never reached
    assert libpq_17 == []


def test_the_mutation_pair_on_libpq_17_a_dsn_without_them_reaches_libpqs_parse_and_opens(libpq_17):
    config = pg_gate.read_config('postgresql://u@db.internal/tenant?sslmode=require&application_name=door', 3)
    assert config.passed['application_name'] == 'door'
    assert len(libpq_17) == 1


@pytest.mark.parametrize('simulated', [True, False])
@pytest.mark.parametrize(
    'query, name, why',
    [
        ('max_protocol_version=3.9', 'max_protocol_version', 'it is not one of 3.0, 3.2, latest'),
        ('max_protocol_version=3', 'max_protocol_version', 'it is not one of 3.0, 3.2, latest'),
        ('min_protocol_version=2.0', 'min_protocol_version', 'it is not one of 3.0'),
        ('min_protocol_version=latest', 'min_protocol_version', 'the doors speak protocol 3.0 to the database'),
        ('min_protocol_version=3.2', 'min_protocol_version', 'the doors speak protocol 3.0 to the database'),
        # Every value before any libpq's version: a good minimum does not hide a bad maximum
        (
            'min_protocol_version=3.0&max_protocol_version=3.9',
            'max_protocol_version',
            'it is not one of 3.0, 3.2, latest',
        ),
    ],
)
def test_a_protocol_version_value_the_gate_does_not_take_is_refused_for_its_value_on_every_libpq(
    request, query, name, why, simulated
):
    # The value is checked first: a bad one is refused for being bad, never for the libpq that runs here
    if simulated:
        request.getfixturevalue('libpq_17')
    with pytest.raises(GateRefusal) as info:
        pg_gate.read_config(f'postgresql://u@db.internal/tenant?sslmode=require&{query}', 3)
    assert str(info.value) == pg_gate._refused(name, why)


def test_newer_libpq_lists_exactly_the_honoured_parameters_libpq_17_lacks():
    assert pg_gate.NEWER_LIBPQ == {'min_protocol_version': 180000, 'max_protocol_version': 180000}
    for name in pg_gate.NEWER_LIBPQ:
        assert pg_gate.PARAMETERS[name] == 'honoured'


def test_the_libpq_version_is_the_library_loaded_not_the_one_built_against():
    assert pg_gate._libpq_version() == psycopg2.extensions.libpq_version() > 0


@pytest.mark.parametrize('how', ['raises', 'missing'])
def test_a_libpq_version_that_cannot_be_told_takes_the_conservative_answer(monkeypatch, how):
    if how == 'raises':

        def libpq_version() -> int:
            raise psycopg2.NotSupportedError('libpq_version')

        monkeypatch.setattr(psycopg2.extensions, 'libpq_version', libpq_version)
    else:
        monkeypatch.delattr(psycopg2.extensions, 'libpq_version')
    assert pg_gate._libpq_version() == 0
    # A protocol-version parameter is never handed to a libpq of unknown version: refused by name
    with pytest.raises(GateRefusal) as info:
        pg_gate.read_config('postgresql://u@db.internal/tenant?sslmode=require&max_protocol_version=3.2', 3)
    assert str(info.value) == (
        "this server's PostgreSQL client library (libpq of an unknown version) does not support "
        'max_protocol_version; remove it from the connection'
    )
    # The loopback leg carries only the pins every libpq knows
    gate = open_gate('postgresql://u@db.internal/tenant?sslmode=require', connect_timeout=3, party='o')
    try:
        params = gate.libpq_params()
    finally:
        gate.close()
    for name, _, since in pg_gate.LOOPBACK_PINS:
        assert (name in params) == (since == 0)


@pytest.mark.parametrize('dsn', [None, b'host=db.internal user=u', 5432])
def test_a_dsn_that_is_not_text_is_refused_as_unreadable(dsn):
    # Failing first: the pre-scan raised AttributeError or TypeError where libpq's parse said unreadable
    assert pg_gate._scan_dsn(dsn) is None
    with pytest.raises(GateRefusal) as info:
        pg_gate.read_config(dsn, 3)
    assert str(info.value) == pg_gate.DSN_UNREADABLE


# ---- The pre-scan's grammar ------------------------------------------------------


@pytest.mark.parametrize(
    'dsn, expected',
    [
        ("host=h application_name = 'a b\\'c' x=y\\ z", {'host': 'h', 'application_name': "a b'c", 'x': 'y z'}),
        ("a='x'b=y", {'a': 'x', 'b': 'y'}),
        ('a= b=c', {'a': 'b=c'}),
        ("a='' b=c", {'a': '', 'b': 'c'}),
        ("a='\\\\' b=c", {'a': '\\', 'b': 'c'}),
        ('a=1 a=2', {'a': '2'}),
        ('\t a=1\n', {'a': '1'}),
        ('', {}),
        (
            'postgresql+psycopg2://u:p?w@h:5432,[::1]:5433/db?application%5Fname=a%20b+c&ssl=true&',
            {'application_name': 'a b+c', 'sslmode': 'require'},
        ),
        ('postgresql://u@h/db?ssl%6Beylogfile=%2Ftmp%2Fk', {'sslkeylogfile': '/tmp/k'}),
        ('postgresql://u@h/db?ssl=false', {'ssl': 'false'}),
        ('postgresql://u@h/db?a=1&a=2', {'a': '2'}),
        ('postgres://h/db', {}),
        ('postgresql://h?x=1', {'x': '1'}),
        ('postgresql://[::1]:5432?x=1', {'x': '1'}),
        ('postgresql://h/db?', {}),
    ],
)
def test_the_pre_scan_reads_names_and_values_as_libpqs_grammar_does(dsn, expected):
    assert pg_gate._scan_dsn(dsn) == expected


@pytest.mark.parametrize(
    'dsn',
    [
        'host',
        'host=h port',
        "a='open",
        "a='open\\'",
        '=x',
        'a b=c',
        'postgresql://h/db?a',
        'postgresql://h/db?a=b=c',
        'postgresql://h/db?a=%zz',
        'postgresql://h/db?a=%4',
        'postgresql://h/db?a=%00',
        'postgresql://h/db?a=%ff',
        'postgresql://h/db?a=b&&c=d',
        'postgresql://h/db?&a=b',
        'postgresql://[::1/db?a=b',
        'postgresql://h/db?a=b ',
        'postgresql://h/db? a=b',
        'postgresql://h/db?a=b c',
        'host=h\x00 sslkeylogfile=/tmp/k',
    ],
)
def test_text_the_pre_scan_cannot_read_is_none(dsn):
    assert pg_gate._scan_dsn(dsn) is None


def test_text_the_pre_scan_cannot_read_refuses_nothing_by_itself_and_libpqs_parse_decides(monkeypatch):
    dsn = "host=db.internal user=u sslmode=require application_name='open"
    assert pg_gate._scan_dsn(dsn) is None
    # libpq cannot read it either: the answer stays DSN_UNREADABLE, never quoting the text
    with pytest.raises(GateRefusal) as info:
        pg_gate.read_config(dsn, 3)
    assert str(info.value) == pg_gate.DSN_UNREADABLE
    # The mutation pair: had libpq read it, libpq's reading alone would be judged
    monkeypatch.setattr(
        psycopg2.extensions, 'parse_dsn', lambda text: {'host': 'db.internal', 'user': 'u', 'sslmode': 'require'}
    )
    assert pg_gate.read_config(dsn, 3).user == 'u'


# ---- Where the pre-scan and libpq could disagree, libpq's parse is what is judged ----------


@pytest.mark.parametrize(
    'dsn, value',
    [
        # Quoting: a parameter name inside a quoted value is the value
        ("host=db.internal user=u sslmode=require application_name='x sslkeylogfile=/tmp/k'", 'x sslkeylogfile=/tmp/k'),
        # Escapes: an escaped quote inside the quotes, an escaped blank outside them
        (
            r"host=db.internal user=u sslmode=require application_name='it\'s sslkeylogfile=/tmp/k'",
            "it's sslkeylogfile=/tmp/k",
        ),
        (r'host=db.internal user=u sslmode=require application_name=x\ sslkeylogfile=/tmp/k', 'x sslkeylogfile=/tmp/k'),
        ("host=db.internal user=u sslmode=require application_name = 'a b'", 'a b'),
        # A URI: the name percent-encoded inside the value
        (
            'postgresql://u@db.internal/tenant?sslmode=require&application_name=x%20sslkeylogfile%3D%2Ftmp%2Fk',
            'x sslkeylogfile=/tmp/k',
        ),
    ],
)
@pytest.mark.parametrize('simulated', [True, False])
def test_a_parameter_name_inside_a_value_is_the_value_as_libpq_reads_it(request, dsn, value, simulated):
    if simulated:
        request.getfixturevalue('libpq_17')
    assert psycopg2.extensions.parse_dsn(dsn)['application_name'] == value
    assert pg_gate._scan_dsn(dsn)['application_name'] == value
    assert pg_gate.read_config(dsn, 3).passed['application_name'] == value


@pytest.mark.parametrize(
    'dsn, refused',
    [
        ('host=db.internal user=u sslmode=require sslnegotiation=direct sslnegotiation=postgres', False),
        ('host=db.internal user=u sslmode=require sslnegotiation=postgres sslnegotiation=direct', True),
        ('postgresql://u@db.internal/tenant?sslmode=require&sslnegotiation=direct&sslnegotiation=postgres', False),
        ('postgresql://u@db.internal/tenant?sslmode=require&sslnegotiation=postgres&sslnegotiation=direct', True),
    ],
)
def test_a_repeated_parameter_is_judged_by_its_last_value_as_libpq_reads_it(dsn, refused):
    assert (psycopg2.extensions.parse_dsn(dsn)['sslnegotiation'] == 'direct') == refused
    if not refused:
        pg_gate.read_config(dsn, 3)
        return
    with pytest.raises(GateRefusal) as info:
        pg_gate.read_config(dsn, 3)
    assert str(info.value) == pg_gate._refused('sslnegotiation', pg_gate.REFUSED_VALUES[('sslnegotiation', 'direct')])


def test_a_percent_encoded_parameter_name_is_read_as_libpq_decodes_it():
    with pytest.raises(GateRefusal) as info:
        pg_gate.read_config('postgresql://u@db.internal/tenant?sslmode=require&ssl%6Beylogfile=/tmp/k', 3)
    assert str(info.value) == pg_gate._refused('sslkeylogfile', pg_gate.REFUSED['sslkeylogfile'])
    # The mutation pair: an encoded name the gate takes
    taken = 'postgresql://u@db.internal/tenant?sslmode=require&application%5Fname=door'
    assert psycopg2.extensions.parse_dsn(taken)['application_name'] == 'door'
    assert pg_gate.read_config(taken, 3).passed['application_name'] == 'door'


def test_libpqs_ssl_alias_is_read_as_libpq_reads_it():
    # ssl=true is libpq's own alias of sslmode=require; any other ssl value is a name libpq refuses, as unreadable
    # text (the gate names no word outside its own lists)
    assert psycopg2.extensions.parse_dsn('postgresql://u@db.internal/tenant?ssl=true')['sslmode'] == 'require'
    pg_gate.read_config('postgresql://u@db.internal/tenant?ssl=true', 3)
    with pytest.raises(GateRefusal) as info:
        pg_gate.read_config('postgresql://u@db.internal/tenant?ssl=false', 3)
    assert str(info.value) == pg_gate.DSN_UNREADABLE


def test_a_literal_space_in_a_uri_query_is_left_to_libpqs_parse():
    # Failing first (libpq 18.3): the pre-scan kept the space libpq drops, and refused max_protocol_version=3.2
    dsn = 'postgresql://u@db.internal/tenant?sslmode=require&max_protocol_version=3.2 '
    assert pg_gate._scan_dsn(dsn) is None
    try:
        parsed = psycopg2.extensions.parse_dsn(dsn)
    except psycopg2.Error:
        # A libpq that does not know the name (before 18): its own answer, as before the pre-scan
        with pytest.raises(GateRefusal) as info:
            pg_gate.read_config(dsn, 3)
        assert str(info.value) == pg_gate.DSN_UNREADABLE
        return
    assert parsed['max_protocol_version'] == '3.2'
    pg_gate.read_config(dsn, 3)


@pytest.mark.parametrize('simulated', [True, False])
def test_a_percent_encoded_space_stays_part_of_the_value(request, simulated):
    # The mutation pair: %20 is the value's own space on every libpq, so 3.2 with one is refused for its value
    if simulated:
        request.getfixturevalue('libpq_17')
    dsn = 'postgresql://u@db.internal/tenant?sslmode=require&max_protocol_version=3.2%20'
    assert pg_gate._scan_dsn(dsn)['max_protocol_version'] == '3.2 '
    with pytest.raises(GateRefusal) as info:
        pg_gate.read_config(dsn, 3)
    assert str(info.value) == pg_gate._refused('max_protocol_version', 'it is not one of 3.0, 3.2, latest')


@pytest.mark.parametrize('simulated', [True, False])
@pytest.mark.parametrize(
    'dsn',
    [
        # An unencoded '/' in the password: libpq reads 'word' where a name goes (and refuses it, unknown)
        'postgresql://user:pa/ss?word=1@db.internal/tenant',
        # A blank in an unquoted password: libpq reads 'def' as the next name
        'host=db.internal user=u password=abc def=ghi',
        # A word no libpq knows
        'postgresql://u@db.internal/tenant?sslmode=require&no_such_parameter=1',
        'host=db.internal user=u sslmode=require no_such_parameter=1',
    ],
)
def test_a_word_outside_the_gates_lists_is_never_echoed_and_libpq_answers_as_before(request, dsn, simulated):
    # Failing first: the pre-scan named any word in a name's place, so a piece of a password reached the refusal
    if simulated:
        request.getfixturevalue('libpq_17')
    with pytest.raises(GateRefusal) as info:
        pg_gate.read_config(dsn, 3)
    text = str(info.value)
    assert text == pg_gate.DSN_UNREADABLE
    for piece in ('pa/ss', 'word', 'abc', 'def', 'ghi', 'no_such_parameter'):
        assert piece not in text


@pytest.mark.parametrize('simulated', [True, False])
@pytest.mark.parametrize(
    'query',
    [
        'x%0Ainjected%20line=1',
        # A listed name with a newline after it is not the listed name
        'sslkeylogfile%0A=1',
    ],
)
def test_a_name_decoding_to_a_newline_never_reaches_a_refusal(request, query, simulated):
    if simulated:
        request.getfixturevalue('libpq_17')
    with pytest.raises(GateRefusal) as info:
        pg_gate.read_config(f'postgresql://u@db.internal/tenant?sslmode=require&{query}', 3)
    text = str(info.value)
    assert text == pg_gate.DSN_UNREADABLE
    assert '\n' not in text and 'injected' not in text


@pytest.mark.parametrize('scanned', [None, {}])
@pytest.mark.parametrize('query, name', [('service=door', 'service'), ('passfile=/tmp/pgpass', 'passfile')])
def test_step_one_over_libpqs_own_parse_refuses_what_the_pre_scan_did_not_name(monkeypatch, scanned, query, name):
    # The pre-scan only adds refusals: with it reading nothing, Step 1 over libpq's parse still refuses by name
    monkeypatch.setattr(pg_gate, '_scan_dsn', lambda dsn: scanned)
    with pytest.raises(GateRefusal) as info:
        pg_gate.read_config(f'postgresql://u@db.internal/tenant?sslmode=require&{query}', 3)
    assert str(info.value) == pg_gate._refused(name, pg_gate.REFUSED[name])


@pytest.mark.parametrize(
    'dsn',
    [
        # A URI followed by key=value text: libpq reads a URI, the rest is its database name
        'postgresql://u@db.internal/tenant sslkeylogfile=/tmp/k',
        # ... or a query value holding a second '=', which libpq's URI grammar refuses
        'postgresql://u@db.internal/tenant?sslmode=require sslkeylogfile=/tmp/k',
        # Key=value text holding a URI: libpq reads key=value text, the URI is the database name
        'host=db.internal user=u sslmode=require dbname=postgresql://u@db.internal/tenant?sslkeylogfile=/tmp/k',
    ],
)
def test_a_dsn_mixing_the_uri_and_keyword_forms_is_judged_as_libpq_reads_it(dsn):
    try:
        parsed = psycopg2.extensions.parse_dsn(dsn)
    except psycopg2.Error:
        with pytest.raises(GateRefusal) as info:
            pg_gate.read_config(dsn, 3)
        assert str(info.value) == pg_gate.DSN_UNREADABLE
        return
    assert 'sslkeylogfile' not in parsed
    assert pg_gate.read_config(dsn, 3).dbname == parsed['dbname']


def test_the_libpq_params_point_at_the_gate_and_never_carry_the_dsns_password():
    gate = open_gate('postgresql://u:s3cret-pw@db.internal:6432/tenant?sslmode=require', connect_timeout=3, party='o')
    try:
        params = gate.libpq_params()
        assert params['host'] == '127.0.0.1' and params['sslmode'] == 'disable' and params['gssencmode'] == 'disable'
        assert (params['user'], params['dbname']) == ('u', 'tenant')
        assert params['password'] != 's3cret-pw' and len(params['password']) >= 40
        version = psycopg2.extensions.libpq_version()
        assert ('sslnegotiation' in params) == (version >= 170000)
        assert ('max_protocol_version' in params) == (version >= 180000)
        # Every parameter a PG* variable could set is pinned where libpq knows it
        assert params['hostaddr'] == '127.0.0.1' and params['target_session_attrs'] == 'any'
        if version >= 130000:
            assert params['channel_binding'] == 'disable'
        if version >= 160000:
            assert params['require_auth'] == 'password' and params['load_balance_hosts'] == 'disable'
        if version >= 180000:
            assert params['min_protocol_version'] == '3.0'
    finally:
        gate.close()


def test_pg_variables_in_the_servers_environment_never_change_the_loopback_leg(scripts, gated, monkeypatch):
    # Without the pins: PGCHANNELBINDING=require fails (no TLS on loopback), PGREQUIREAUTH refuses the gate's
    # cleartext request, PGHOSTADDR dials elsewhere, PGTARGETSESSIONATTRS asks the gate for a standby
    for name, value in (
        ('PGCHANNELBINDING', 'require'),
        ('PGREQUIREAUTH', 'scram-sha-256'),
        ('PGHOSTADDR', '192.0.2.1'),
        ('PGTARGETSESSIONATTRS', 'standby'),
        ('PGSSLMODE', 'require'),
        ('PGGSSENCMODE', 'require'),
    ):
        monkeypatch.setenv(name, value)
    conn, gate = gated(scripts(), timeout=3)
    cur = conn.cursor()
    cur.execute('SELECT 1')
    assert cur.fetchall() == [('1',)] and gate.alive


# ==== psycopg2's own BEGIN never takes the door's arm (audit 1) ==================


@pytest.mark.parametrize(
    'text, bare',
    [
        ('BEGIN', True),
        ('begin', True),
        ('  BEGIN ; ', True),
        ('BEGIN TRANSACTION', True),
        ('BEGIN WORK ISOLATION LEVEL SERIALIZABLE READ ONLY DEFERRABLE', True),
        ('BEGIN ISOLATION LEVEL READ COMMITTED, READ WRITE', True),
        ('BEGIN ISOLATION LEVEL REPEATABLE READ NOT DEFERRABLE', True),
        ('BEGIN; SELECT 1', False),
        ('BEGINS', False),
        ('BEGIN ISOLATION LEVEL CHAOS', False),
        ('SELECT 1', False),
        ('ROLLBACK', False),
        ('BEGIN' + ' ' * 200, False),
    ],
)
def test_a_bare_begin_is_told_from_any_other_query(text, bare):
    assert is_bare_begin(text.encode() + b'\x00') is bare


def test_psycopg2s_own_begin_leaves_the_arm_for_the_statement(scripts, gated):
    script = scripts(rows_of({'SELECT over': [[OVER]]}))
    conn, gate = gated(script)
    conn.autocommit = False
    cur = conn.cursor()
    gate.arm(1000)
    cur.execute('SELECT over')
    # psycopg2 sent its BEGIN first, as its own Query; that cycle took the default and the statement the arm
    assert script.sessions[0].queries[-2:] == ['BEGIN', 'SELECT over']
    assert cur.fetchall() == [(None,)] and gate.flagged() == FLAG_OVER_CAP
    conn.rollback()
    # The mutation pair: any other Query takes the arm, so the statement after it has the default (the cap)
    conn.autocommit = True
    gate.arm(1000)
    cur.execute('SELECT 1')
    cur.execute('SELECT over')
    assert cur.fetchall() == [(OVER.decode(),)] and gate.flagged() is None


def test_a_begin_split_across_reads_is_read_whole_and_still_leaves_the_arm(scripts):
    script = scripts(rows_of({'SELECT over': [[OVER]]}))
    gate = open_gate(script.dsn(), connect_timeout=5, party='org-a', memory=DoorMemory())
    try:
        wire, _ = raw_login(gate)
        wire.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        gate.arm(1000)
        begin = message(b'Q', b'BEGIN\x00')
        for part in (begin[:3], begin[3:8], begin[8:]):
            wire.sock.sendall(part)
            time.sleep(0.1)
        while wire.message()[0] != b'Z':
            pass
        wire.send(message(b'Q', b'SELECT over\x00'))
        rows = []
        while True:
            kind, body = wire.message()
            if kind == b'D':
                rows.append(body)
            if kind == b'Z':
                break
        assert rows == [struct.pack('!H', 1) + b'\xff\xff\xff\xff'] and gate.flagged() == FLAG_OVER_CAP
    finally:
        gate.close()


# ==== The gate's three parties ===================================================


def test_a_gates_reservations_count_under_its_org_person_and_owner(scripts):
    pool = DoorMemory()
    script = scripts(rows_of({'SELECT one': [[b'r' * 100]]}))
    gate = open_gate(script.dsn(), connect_timeout=5, party='org-a', person='user/u', owner='team/t', memory=pool)
    try:
        conn = psycopg2.connect(connect_timeout=libpq_timeout(gate), **gate.libpq_params())
        conn.autocommit = True
        conn.cursor().execute('SELECT one')
        assert pool.held('org-a') == pool.held(person='user/u') == pool.held(owner='team/t') == reserved(100)
        conn.close()
    finally:
        gate.close()
    # The mutation pair: a gate given none of the three counts under its own number for each, never a shared ''
    # and never id(), which a later gate may reuse
    bare = open_gate(script.dsn(), connect_timeout=5, party='', memory=pool)
    other = open_gate(script.dsn(), connect_timeout=5, party='', memory=pool)
    try:
        holder = bare._holder
        assert holder.party == holder.person == holder.owner
        assert holder.party.startswith('gate/') and holder.party != f'gate/{id(bare)}'
        assert other._holder.party.startswith('gate/') and other._holder.party != holder.party
    finally:
        bare.close()
        other.close()


# ==== No secret outlives the login (audit 3) =====================================


def test_the_gate_holds_no_password_once_logged_in(scripts, gated):
    script = scripts(auth='cleartext', password='pencil')
    pending = open_gate(script.dsn(), connect_timeout=5, party='org-a', memory=DoorMemory())
    try:
        # The mutation pair: before the login the gate holds the DSN's password (it logs in with it)
        assert pending._config.upstream.password == 'pencil'
    finally:
        pending.close()
    conn, gate = gated(script)
    assert script.sessions[-1].password == 'pencil'
    # After it: the configuration is gone, and the cancel's target keeps the address, the port, the TLS policy
    # and nothing else secret
    assert gate._config is None
    assert gate._target is not None and gate._target.password == '' and gate._target.alternates == ()
    assert gate._target.addresses and gate._key is not None
    for value in vars(gate).values():
        assert getattr(value, 'password', '') != 'pencil'
        assert value != 'pencil'
