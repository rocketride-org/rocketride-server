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
Tests for ai.egress.login.postgres: the Postgres client pieces the doors' PostgreSQL gate logs in with.

The gate (``ai.egress.doors.pg_gate``) reuses this module's login as a
client (``_negotiate_tls``, ``_startup_message``, ``_authenticate``), its
reading of the database's refusals (``_upstream_refusal``), its bound on
what is held before ReadyForQuery (``_hold``) and its host-list rules
(``session_suits``, ``try_next_host``).

The refusal cases call ``_upstream_refusal`` on an ErrorResponse built here.
The login cases run the gate's own host walk and one-host login
(``Gate._login``, ``Gate._login_on``) on a stand-in that holds only the
gate's state, against an in-test fake Postgres server over real sockets
that speaks trust and SCRAM-SHA-256 (its server side written here),
reports the ParameterStatus it is given, and answers or refuses the
kind-of-server query.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import dataclasses
import hashlib
import hmac
import logging
import os
import socket
import struct
from typing import Dict, List, Optional, Tuple

import pytest

from ai.egress.doors import pg_gate
from ai.egress.login import postgres
from ai.egress.login.lane import Upstream
from ai.egress.login.postgres import (
    LOGIN_FAILED,
    LOGIN_FAILED_BY_SQLSTATE,
    _Fail,
    _Refusal,
    _upstream_refusal,
    login_failed_text,
    try_next_host,
)

UPSTREAM_USER = 'realuser_writer'
UPSTREAM_PASSWORD = 'upstream-Pa55word-' + 'K9z' * 6

#: What a PostgreSQL 14+ primary and standby report at startup
PRIMARY = {'in_hot_standby': 'off', 'default_transaction_read_only': 'off'}
STANDBY = {'in_hot_standby': 'on', 'default_transaction_read_only': 'off'}


# =============================================================================
# THE WIRE, AS A TEST SPEAKS IT
# =============================================================================


def message(kind: bytes, body: bytes) -> bytes:
    return kind + struct.pack('!I', len(body) + 4) + body


def error_from(fields: List[Tuple[str, str]]) -> bytes:
    return message(b'E', b''.join(code.encode() + value.encode() + b'\x00' for code, value in fields) + b'\x00')


def error_message(sqlstate: str, text: str) -> bytes:
    return error_from([('S', 'FATAL'), ('C', sqlstate), ('M', text)])


def body_of(packet: bytes) -> bytes:
    """A message's body: what ``_upstream_refusal`` is handed, past the type byte and the length."""
    return packet[5:]


async def read_message(reader: asyncio.StreamReader) -> Tuple[bytes, bytes]:
    head = await asyncio.wait_for(reader.readexactly(5), 5)
    length = struct.unpack_from('!I', head, 1)[0]
    return head[:1], await asyncio.wait_for(reader.readexactly(length - 4), 5)


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 30))


def refused(sqlstate: str, text: str = 'no') -> bytes:
    """An ErrorResponse body as a database sends one during login."""
    return body_of(error_message(sqlstate, text))


def upstream_for(port: int = 5432) -> Upstream:
    """The upstream a refusal is read for: only its host and port reach the log line."""
    return Upstream(protocol='postgres', host='localhost', port=port, addresses=(), user=UPSTREAM_USER, password='')


# =============================================================================
# A FAKE POSTGRES SERVER
# =============================================================================


def scram_keys(password: str, salt: bytes, iterations: int) -> Tuple[bytes, bytes]:
    salted = hashlib.pbkdf2_hmac('sha256', password.encode(), salt, iterations)
    client_key = hmac.new(salted, b'Client Key', hashlib.sha256).digest()
    server_key = hmac.new(salted, b'Server Key', hashlib.sha256).digest()
    return hashlib.sha256(client_key).digest(), server_key


class FakePostgres:
    """
    A Postgres server for one test: its authentication method, its cancel key, and what it saw.

    ``auth`` is ``trust`` or ``scram``. ``status`` is extra ParameterStatus
    after the login (in_hot_standby ...); ``answers`` are one-row answers to
    the one query after the login (a host list's check); ``query_refusal``,
    when given, is the SQLSTATE that query fails with, in place of an answer.
    """

    def __init__(
        self,
        auth: str = 'trust',
        *,
        password: str = UPSTREAM_PASSWORD,
        key: Tuple[int, int] = (4242, 0x5EC0DE),
        status: Optional[Dict[str, str]] = None,
        answers: Optional[Dict[str, str]] = None,
        query_refusal: Optional[str] = None,
    ) -> None:
        self.auth = auth
        self.password = password
        self.key = key
        self.status = status or {}
        self.answers = answers or {}
        self.query_refusal = query_refusal
        self.startups: List[Dict[str, str]] = []
        self.queries: List[str] = []
        self.port = 0
        self._server: Optional[asyncio.base_events.Server] = None

    async def start(self) -> 'FakePostgres':
        self._server = await asyncio.start_server(self._handle, '127.0.0.1', 0)
        self.port = self._server.sockets[0].getsockname()[1]
        return self

    def close(self) -> None:
        if self._server is not None:
            self._server.close()

    async def _handle(self, reader, writer) -> None:
        try:
            await self._serve(reader, writer)
        except (asyncio.IncompleteReadError, ConnectionError, OSError):
            pass
        finally:
            writer.close()

    async def _serve(self, reader, writer) -> None:
        # the startup
        length = struct.unpack('!I', await reader.readexactly(4))[0]
        body = await reader.readexactly(length - 4)
        parts = body[4:-1].split(b'\x00')[:-1]
        self.startups.append({parts[i].decode(): parts[i + 1].decode() for i in range(0, len(parts), 2)})

        # the login
        if self.auth == 'scram' and not await self._scram(reader, writer):
            await reader.read()
            return
        writer.write(message(b'R', struct.pack('!i', 0)))
        writer.write(message(b'S', b'server_version\x0016.4\x00'))
        writer.write(message(b'S', b'session_authorization\x00' + UPSTREAM_USER.encode() + b'\x00'))
        for name, value in self.status.items():
            writer.write(message(b'S', name.encode() + b'\x00' + value.encode() + b'\x00'))
        writer.write(message(b'K', struct.pack('!II', *self.key)))
        writer.write(message(b'Z', b'I'))
        await writer.drain()

        # A query it was given an answer for (a host list's check): one row, then ReadyForQuery
        if self.answers or self.query_refusal is not None:
            kind, body = await read_message(reader)
            sql = body.rstrip(b'\x00').decode()
            self.queries.append(sql)
            assert kind == b'Q'
            if self.query_refusal is not None:
                # Refused in place of an answer, then ReadyForQuery, as a server does for a failed simple query
                writer.write(
                    error_from(
                        [('S', 'ERROR'), ('C', self.query_refusal), ('M', f'permission denied for "{UPSTREAM_USER}"')]
                    )
                )
                writer.write(message(b'Z', b'I'))
                await writer.drain()
                await reader.read()
                return
            value = self.answers[sql].encode()
            writer.write(message(b'T', struct.pack('!h', 1) + b'v\x00' + struct.pack('!ihihih', 0, 0, 25, -1, -1, 0)))
            writer.write(message(b'D', struct.pack('!hi', 1, len(value)) + value))
            writer.write(message(b'C', b'SHOW\x00'))
            writer.write(message(b'Z', b'I'))
            await writer.drain()

        # ready: held open until the client goes
        await reader.read()

    async def _scram(self, reader, writer) -> bool:
        # the mechanisms, PLUS first as a server with TLS lists them
        writer.write(message(b'R', struct.pack('!i', 10) + b'SCRAM-SHA-256-PLUS\x00SCRAM-SHA-256\x00\x00'))
        await writer.drain()
        _, body = await read_message(reader)
        mechanism, _, rest = body.partition(b'\x00')
        assert mechanism == b'SCRAM-SHA-256'
        length = struct.unpack_from('!i', rest)[0]
        bare = rest[4 : 4 + length].decode()[3:]
        client_nonce = dict(part.split('=', 1) for part in bare.split(','))['r']

        # the challenge
        nonce = client_nonce + base64.b64encode(os.urandom(18)).decode()
        salt, iterations = os.urandom(16), 4096
        server_first = f'r={nonce},s={base64.b64encode(salt).decode()},i={iterations}'
        writer.write(message(b'R', struct.pack('!i', 11) + server_first.encode()))
        await writer.drain()

        # the proof, checked against the password as the server stored it
        _, body = await read_message(reader)
        without_proof, _, proof = body.decode().rpartition(',p=')
        stored_key, server_key = scram_keys(self.password, salt, iterations)
        auth_message = f'{bare},{server_first},{without_proof}'.encode()
        signature = hmac.new(stored_key, auth_message, hashlib.sha256).digest()
        client_key = bytes(a ^ b for a, b in zip(base64.b64decode(proof), signature))
        if hashlib.sha256(client_key).digest() != stored_key:
            writer.write(error_message('28P01', f'password authentication failed for user "{UPSTREAM_USER}"'))
            return False

        # the server's own proof
        server_signature = hmac.new(server_key, auth_message, hashlib.sha256).digest()
        writer.write(message(b'R', struct.pack('!i', 12) + b'v=' + base64.b64encode(server_signature)))
        return True


# =============================================================================
# THE GATE'S HOST WALK, ON A STAND-IN FOR THE GATE
# =============================================================================


class GateWalk:
    """
    The doors gate's host walk and one-host login, its own methods, on a stand-in that holds only their state.

    The walk (``Gate._login``) and each host's login (``Gate._login_on``:
    open, TLS, startup, authentication, the messages to ReadyForQuery, the
    kind-of-server check) are the gate's; a Gate itself is not built, so no
    listener, loop thread or memory pool takes part. Each host is
    ``127.0.0.1`` at its port, its TLS ``disable``.
    """

    _login = pg_gate.Gate._login
    _login_on = pg_gate.Gate._login_on
    _open = pg_gate.Gate._open
    _hosted_tls = pg_gate.Gate._hosted_tls
    _derive = pg_gate.Gate._derive
    _drop_upstream = pg_gate.Gate._drop_upstream
    _within_host = staticmethod(pg_gate.Gate._within_host)

    def __init__(
        self,
        ports: Tuple[int, ...],
        *,
        password: str = UPSTREAM_PASSWORD,
        attrs: str = 'any',
        host_seconds: float = 5.0,
    ) -> None:
        hosts = [
            Upstream(
                protocol='postgres',
                host=f'door host {index + 1}',
                port=port,
                addresses=(),
                user=UPSTREAM_USER,
                password=password,
                database='appdb',
                target_session_attrs=attrs,
            )
            for index, port in enumerate(ports)
        ]
        self._config = pg_gate._Config(
            upstream=dataclasses.replace(hosts[0], alternates=tuple(hosts[1:])),
            names={host.host: ('127.0.0.1', '127.0.0.1') for host in hosts},
            user=UPSTREAM_USER,
            dbname='appdb',
            channel_binding='disable',
            host_seconds=host_seconds,
        )
        self._loop = asyncio.get_running_loop()
        self._up_reader = self._up_writer = None
        self._ended = False
        self._target: Optional[Upstream] = None

    async def login(self) -> List[Tuple[bytes, bytes]]:
        """The gate's login as a node's startup with no parameters of its own asks for it."""
        try:
            return await self._login({})
        finally:
            self._drop_upstream()


def logged_in(messages: List[Tuple[bytes, bytes]]) -> bool:
    return bool(messages) and messages[-1] == (b'Z', b'I')


@contextlib.contextmanager
def _dead_port():
    """A port nothing listens on, held bound (never listening) until the block ends, so no listener can take it."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as held:
        if hasattr(socket, 'SO_EXCLUSIVEADDRUSE'):
            # Windows lets a socket that asks for SO_REUSEADDR bind a port another holds; this one refuses that
            held.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        held.bind(('127.0.0.1', 0))
        yield held.getsockname()[1]


def _black_hole_dials(monkeypatch, *ports):
    """The gate's dials to these ports never answer (a host whose packets are dropped); every dial is recorded."""
    real_open = asyncio.open_connection
    dialled: List[int] = []

    async def open_connection(host, port, *args, **kwargs):
        dialled.append(port)
        if port in ports:
            await asyncio.sleep(3600)
        return await real_open(host, port, *args, **kwargs)

    monkeypatch.setattr(pg_gate.asyncio, 'open_connection', open_connection)
    return dialled


# =============================================================================
# LOGINS
# =============================================================================


def test_scram_with_a_non_ascii_password_is_saslprepped_as_the_server_does():
    # U+00A0 (a no-break space) maps to a plain space; U+00AD (a soft hyphen) to nothing
    async def scenario():
        server = await FakePostgres('scram', password='pass word').start()
        try:
            messages = await GateWalk((server.port,), password='pass wo­rd').login()
            assert logged_in(messages)
            # The login went as the connection's own user, to its own database
            assert server.startups == [{'user': UPSTREAM_USER, 'database': 'appdb'}]
        finally:
            server.close()

    run(scenario())


# =============================================================================
# THE DATABASE'S REFUSALS
# =============================================================================


def test_a_database_refusal_keeps_its_sqlstate_with_the_fixed_message_and_its_text_only_logged(caplog):
    caplog.set_level(logging.DEBUG)
    text = f'password authentication failed for user "{UPSTREAM_USER}"'

    refusal = _upstream_refusal(upstream_for(), refused('28P01', text), [UPSTREAM_PASSWORD])
    assert isinstance(refusal, _Refusal)
    assert (refusal.severity, refusal.sqlstate, refusal.message) == ('FATAL', '28P01', login_failed_text('28P01'))
    logged = '\n'.join(record.getMessage() for record in caplog.records)
    assert text in logged


def test_an_invalid_sqlstate_is_checked_before_it_is_logged(caplog):
    # a malformed C field is free text the scrub never sees: the log gets the fallback, not the text
    caplog.set_level(logging.DEBUG)
    fields = [('S', 'FATAL'), ('V', 'FATAL'), ('C', f'bad password {UPSTREAM_PASSWORD}'), ('M', 'no')]

    refusal = _upstream_refusal(upstream_for(), body_of(error_from(fields)), [UPSTREAM_PASSWORD])
    # 28P01 stands in for the unusable code, so it names no cause
    assert (refusal.severity, refusal.sqlstate, refusal.message) == ('FATAL', '28P01', LOGIN_FAILED)
    records = [record.getMessage() for record in caplog.records]
    assert any('refused a login lane login (28P01)' in text for text in records)
    assert not any(UPSTREAM_PASSWORD in text for text in records)


def test_a_password_in_the_databases_message_or_detail_is_scrubbed_from_the_log(caplog):
    # A valid SQLSTATE, so the text is logged: the diagnostic stays, the password the login sent does not
    caplog.set_level(logging.DEBUG)
    fields = [
        ('S', 'FATAL'),
        ('C', '28P01'),
        ('M', f'password authentication failed for password {UPSTREAM_PASSWORD}'),
        ('D', f'Connection matched pg_hba.conf line 7 with {UPSTREAM_PASSWORD} in it'),
    ]

    refusal = _upstream_refusal(upstream_for(), body_of(error_from(fields)), [UPSTREAM_PASSWORD])
    assert refusal.sqlstate == '28P01'
    logged = '\n'.join(record.getMessage() for record in caplog.records)
    assert 'refused a login lane login (28P01)' in logged
    assert 'password authentication failed for password' in logged
    assert 'Connection matched pg_hba.conf line 7 with' in logged
    assert UPSTREAM_PASSWORD not in logged


@pytest.mark.parametrize(
    'fields, severity',
    [
        ([('S', 'ERROR'), ('V', 'ERROR'), ('C', '53300'), ('M', 'too many')], 'ERROR'),
        ([('S', 'PANIC'), ('V', 'PANIC'), ('C', 'XX000'), ('M', 'panic')], 'PANIC'),
        # a localized severity alone counts when it is one of the three
        ([('S', 'ERROR'), ('C', '53300'), ('M', 'too many')], 'ERROR'),
        # anything else is FATAL: a severity is passed on only from the protocol's set
        ([('S', 'WARNING'), ('V', 'WARNING'), ('C', '28000'), ('M', 'odd')], 'FATAL'),
        ([('S', UPSTREAM_USER), ('V', UPSTREAM_USER), ('C', '28000'), ('M', 'odd')], 'FATAL'),
    ],
)
def test_the_databases_severity_is_kept_when_it_is_one(fields, severity):
    error = _upstream_refusal(upstream_for(), body_of(error_from(fields)), [])
    assert (error.severity, error.message) == (severity, login_failed_text(dict(fields)['C']))
    assert error.sqlstate == dict(fields)['C']


def test_a_login_refusal_names_its_cause_by_sqlstate_and_nothing_the_database_said():
    # A fixed text per SQLSTATE that says why (never the real user or the database's names)
    assert login_failed_text('28P01') == "the database refused the connection's password for its user"
    assert 'pg_hba.conf' in login_failed_text('28000')
    assert login_failed_text('3D000') == 'the database the node names does not exist on the server'
    assert 'too many connections' in login_failed_text('53300')
    # Any other code, and the stand-in for one that was not usable, is the general refusal
    for code in ('XX000', '08006', ''):
        assert login_failed_text(code) == LOGIN_FAILED
    # A fixed text quotes nothing
    for text in LOGIN_FAILED_BY_SQLSTATE.values():
        assert '"' not in text and UPSTREAM_USER not in text


# =============================================================================
# A HOST LIST: LIBPQ'S HOST LIST AND TARGET_SESSION_ATTRS
# =============================================================================


def test_a_server_that_refuses_the_kind_of_server_query_is_reported_by_its_sqlstate_and_the_walk_goes_on():
    # libpq's '"SHOW transaction_read_only" failed': the next host is tried, and the refusal is what
    # the node is told when no host suits, never a mismatch that loses the database's SQLSTATE
    async def scenario():
        server = await FakePostgres(query_refusal='42501').start()
        try:
            with pytest.raises(_Refusal) as caught:
                await GateWalk((server.port,), attrs='read-write').login()
            assert pg_gate._login_words(caught.value) == ('42501', login_failed_text('42501'))
            assert try_next_host(caught.value)
            assert server.queries == ['SHOW transaction_read_only']
        finally:
            server.close()

        # A host list: the refusing host is passed over and the next, a primary, logs in
        first = await FakePostgres(key=(1, 1), query_refusal='42501').start()
        second = await FakePostgres(key=(2, 2), answers={'SHOW transaction_read_only': 'off'}).start()
        try:
            walk = GateWalk((first.port, second.port), attrs='read-write')
            messages = await walk.login()
            assert logged_in(messages)
            assert walk._target is not None and walk._target.port == second.port
            assert first.queries == ['SHOW transaction_read_only']
            assert second.queries == ['SHOW transaction_read_only']
        finally:
            first.close()
            second.close()

    run(scenario())


def test_a_host_list_that_runs_out_after_a_refused_query_reports_the_refusal_not_no_suitable_host():
    # The first host refuses the kind-of-server query; the second answers it, but as a read-only server. No host
    # suits read-write, and the node is told the database's own refusal, not the gate's no_suitable_host
    async def scenario():
        first = await FakePostgres(key=(1, 1), query_refusal='42501').start()
        second = await FakePostgres(key=(2, 2), answers={'SHOW transaction_read_only': 'on'}).start()
        try:
            walk = GateWalk((first.port, second.port), attrs='read-write')
            with pytest.raises(_Refusal) as caught:
                await walk.login()
            assert pg_gate._login_words(caught.value) == ('42501', login_failed_text('42501'))
            assert walk._target is None
            assert first.queries == ['SHOW transaction_read_only']
            assert second.queries == ['SHOW transaction_read_only']
        finally:
            first.close()
            second.close()

    run(scenario())


def test_the_databases_messages_before_ready_for_query_are_held_within_a_bound(monkeypatch):
    # Held back from the node until a server is chosen: a database that floods them is refused, never held without end.
    # The fake's own startup comes to 87 bytes with headers (two ParameterStatus, BackendKeyData, ReadyForQuery);
    # the flood's ParameterStatus adds 112, so the cap sits between the two
    monkeypatch.setattr(postgres, 'MAX_LOGIN_HELD', 128)

    async def scenario():
        # The control: the same cap holds a startup with no flood, and the login goes through
        server = await FakePostgres().start()
        try:
            assert logged_in(await GateWalk((server.port,)).login())
        finally:
            server.close()

        server = await FakePostgres(status={'flood': 'x' * 100}).start()
        try:
            with pytest.raises(_Fail) as caught:
                await GateWalk((server.port,)).login()
            assert pg_gate._login_words(caught.value) == ('08P01', 'the database sent too much before ReadyForQuery')
        finally:
            server.close()

    run(scenario())


@pytest.mark.parametrize('standby_second', [True, False], ids=['a standby answers', 'none does'])
def test_prefer_standby_takes_a_standby_else_any(standby_second):
    async def scenario():
        first = await FakePostgres(key=(1, 1), status=PRIMARY).start()
        second = await FakePostgres(key=(2, 2), status=STANDBY if standby_second else PRIMARY).start()
        try:
            walk = GateWalk((first.port, second.port), attrs='prefer-standby')
            messages = await walk.login()
            assert logged_in(messages)
            # A standby when one answers; else, on the second pass, the first host (its cancels routed there)
            assert walk._target is not None
            assert walk._target.port == (second.port if standby_second else first.port)
        finally:
            first.close()
            second.close()

    run(scenario())


@pytest.mark.full
def test_prefer_standby_does_not_wait_on_a_dead_host_again_in_its_second_pass(monkeypatch):
    # [dead, primary]: the first pass spends the dead host's bound, the primary is no standby; the second
    # pass goes straight to the primary. Waiting on the dead host again would spend what is left of the budget
    async def scenario():
        primary = await FakePostgres(key=(2, 2), status=PRIMARY).start()
        # Held until the test ends: no listener can take the port the gate's dials black-hole
        with _dead_port() as dead:
            dialled = _black_hole_dials(monkeypatch, dead)
            try:
                walk = GateWalk((dead, primary.port), attrs='prefer-standby', host_seconds=1.0)
                # The whole connect's budget, as the gate's session bounds its login
                messages = await asyncio.wait_for(walk.login(), 1.8)
                assert logged_in(messages)
                # The dead host dialled once, the primary once per pass
                dials = [port for port in dialled if port in (dead, primary.port)]
                assert dials == [dead, primary.port, primary.port]
            finally:
                primary.close()

    run(scenario())
