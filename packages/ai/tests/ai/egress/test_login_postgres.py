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
Tests for ai.egress.login.postgres: the Postgres terminator, over real sockets.

The unit tests run the terminator against a fake lane (a LoginLane whose
engine and authorize answers are the test's, its open, track and close_engine
the real ones) and an in-test fake Postgres server that speaks trust,
cleartext, MD5 and SCRAM-SHA-256 (its server side written here), TLS when
asked, and echoes raw bytes once a session is ready.

The real tests drive psycopg2 through the terminator to a real Postgres. They
run only when RR_TEST_PG_LOGIN_DSN names an admin connection to a disposable
server (the rr-age container: postgresql://postgres:<password>@127.0.0.1:5455/postgres);
they create and drop their own database and roles and touch nothing else.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import dataclasses
import datetime
import gc
import hashlib
import hmac
import io
import ipaddress
import json
import logging
import os
import secrets
import socket
import ssl
import struct
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

import pytest

from ai.egress.core import ProxyCore
from ai.egress.identity import EngineRef, Grant
from ai.egress.label import Label, parse_label
from ai.egress.login import postgres
from ai.egress.login.lane import (
    MAX_ENGINE_LOGINS,
    MAX_PENDING_LOGINS,
    LoginLane,
    LoginRefused,
    TlsPolicy,
    Upstream,
)
from ai.egress.login.postgres import (
    BUSY,
    BUSY_SQLSTATE,
    CANCEL_REQUEST,
    GSSENC_REQUEST,
    LOGIN_FAILED,
    LOGIN_FAILED_BY_SQLSTATE,
    MAX_CANCEL_FORWARDS,
    MAX_ENGINE_CANCEL_FORWARDS,
    MAX_DERIVATIONS,
    MAX_SCRAM_ITERATIONS,
    PRE_PROOF_CUT,
    PROTOCOL_3_0,
    SCRAM_TOO_COSTLY,
    login_failed_text,
    SSL_REQUEST,
    PostgresTerminator,
)

TOKEN = 'rr-engine-token-' + 'Q7x' * 14
OTHER_TOKEN = 'rr-engine-token-' + 'W4m' * 14
OTHER_ENGINE = 'engine-2'
UPSTREAM_USER = 'realuser_writer'
UPSTREAM_PASSWORD = 'upstream-Pa55word-' + 'K9z' * 6
ENGINE = 'engine-1'
CONTROL = '0123456789abcdef0123456789abcdef'
CONTROL_ID = f'=control/{CONTROL}'
LOGIN_USER = 'postgres/' + str(Label(CONTROL, 'db_postgres_1', ('write',)))

# =============================================================================
# THE WIRE, AS A TEST SPEAKS IT
# =============================================================================


def message(kind: bytes, body: bytes) -> bytes:
    return kind + struct.pack('!I', len(body) + 4) + body


def startup(params: Dict[str, str], version: int = PROTOCOL_3_0) -> bytes:
    body = struct.pack('!I', version)
    body += b''.join(k.encode() + b'\x00' + v.encode() + b'\x00' for k, v in params.items()) + b'\x00'
    return struct.pack('!I', len(body) + 4) + body


def error_from(fields: List[Tuple[str, str]]) -> bytes:
    return message(b'E', b''.join(code.encode() + value.encode() + b'\x00' for code, value in fields) + b'\x00')


def error_message(sqlstate: str, text: str) -> bytes:
    return error_from([('S', 'FATAL'), ('C', sqlstate), ('M', text)])


def full_refusal(sqlstate: Optional[str], text: str, severity: str = 'FATAL') -> List[Tuple[str, str]]:
    """An ErrorResponse with every field a server may send, several naming the real user or an object."""
    fields = [('S', severity), ('V', severity)] + ([('C', sqlstate)] if sqlstate is not None else [])
    return fields + [
        ('M', text),
        ('D', f'detail naming "{UPSTREAM_USER}"'),
        ('H', f'hint naming "{UPSTREAM_USER}"'),
        ('W', 'where: secret_function'),
        ('s', 'secret_schema'),
        ('t', 'secret_table'),
        ('c', 'secret_column'),
        ('d', 'secret_type'),
        ('n', 'secret_constraint'),
        ('F', 'postinit.c'),
        ('L', '1013'),
        ('R', 'InitPostgres'),
    ]


def fields_of(body: bytes) -> Dict[str, str]:
    return {chr(part[0]): part[1:].decode() for part in body.split(b'\x00') if part}


async def read_message(reader: asyncio.StreamReader) -> Tuple[bytes, bytes]:
    head = await asyncio.wait_for(reader.readexactly(5), 5)
    length = struct.unpack_from('!I', head, 1)[0]
    return head[:1], await asyncio.wait_for(reader.readexactly(length - 4), 5)


async def read_to_end(reader: asyncio.StreamReader) -> bytes:
    """What is left on a stream until it closes; a reset counts as closed."""
    try:
        return await asyncio.wait_for(reader.read(), 5)
    except (ConnectionError, OSError):
        return b''


async def eventually(check, timeout: float = 5.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not check():
        assert asyncio.get_running_loop().time() < deadline, 'the condition never held'
        await asyncio.sleep(0.01)


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 30))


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
    A Postgres server for one test: its authentication method, its TLS, its cancel key, and what it saw.

    ``auth`` is ``trust``, ``cleartext``, ``md5``, ``scram``, ``scram-badsig``
    (a wrong server signature), ``scram-early-ok`` (AuthenticationOk before
    SCRAM's end), ``scram-error`` (a server-final-message of ``e=`` and
    ``scram_error``), ``refuse`` (an ErrorResponse naming the user),
    ``refuse-after-ok`` (one after AuthenticationOk), ``gss`` (a method the
    lane does not speak), ``close`` (gone after the startup),
    ``scram-then-cleartext`` / ``scram-then-md5`` (a switch to that method
    after the client-first-message) or ``scram-proof-then-cleartext`` (one
    after the client's proof); a switch records in ``after_switch`` every byte
    the client sent after it, up to its close. ``tls`` is
    None (answers ``N``), a server context, or bytes (sent right after ``S``,
    before any handshake).
    ``refusal`` replaces the two refuse modes' ErrorResponse fields.
    ``cancel_hold``, when given, keeps a cancel request's connection open
    until it is set, as a database still processing the cancel does.
    ``query_refusal``, when given, is the SQLSTATE the one query after the
    login (a host list's check) fails with, in place of an answer.
    """

    def __init__(
        self,
        auth: str = 'trust',
        *,
        password: str = UPSTREAM_PASSWORD,
        key: Tuple[int, int] = (4242, 0x5EC0DE),
        tls=None,
        refuse_text: Optional[str] = None,
        refusal: Optional[List[Tuple[str, str]]] = None,
        iterations: int = 4096,
        scram_error: str = 'invalid-proof',
        cancel_hold: Optional[asyncio.Event] = None,
        status: Optional[Dict[str, str]] = None,
        answers: Optional[Dict[str, str]] = None,
        query_refusal: Optional[str] = None,
    ) -> None:
        self.auth = auth
        self.query_refusal = query_refusal
        self.iterations = iterations
        self.scram_error = scram_error
        self.cancel_hold = cancel_hold
        self.password = password
        self.key = key
        self.tls = tls
        self.refuse_text = refuse_text or f'password authentication failed for user "{UPSTREAM_USER}"'
        self.refusal = refusal
        self.startups: List[Dict[str, str]] = []
        self.cancels: List[Tuple[int, int]] = []
        self.passwords: List[str] = []
        self.gs2: List[str] = []
        # Whether an MD5 proof came in: a flag only, never what it held
        self.md5_proof = False
        self.after_switch: List[bytes] = []
        self.ssl_requests = 0
        self.tls_sessions = 0
        self.ended = 0
        self.port = 0
        self._server: Optional[asyncio.base_events.Server] = None
        # Extra ParameterStatus after the login (in_hot_standby ...), and one-row answers to queries
        self.status = status or {}
        self.answers = answers or {}
        self.queries: List[str] = []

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
            self.ended += 1
            writer.close()

    async def _serve(self, reader, writer) -> None:
        # the startup, past SSLRequests; a cancel request is recorded and ends the connection
        while True:
            length = struct.unpack('!I', await reader.readexactly(4))[0]
            body = await reader.readexactly(length - 4)
            code = struct.unpack_from('!I', body)[0]
            if code == SSL_REQUEST:
                self.ssl_requests += 1
                if self.tls is None:
                    writer.write(b'N')
                elif isinstance(self.tls, bytes):
                    writer.write(b'S' + self.tls)
                    await writer.drain()
                    await reader.read()
                    return
                else:
                    writer.write(b'S')
                    await writer.drain()
                    await writer.start_tls(self.tls)
                    self.tls_sessions += 1
                continue
            if code == CANCEL_REQUEST:
                self.cancels.append(struct.unpack_from('!II', body, 4))
                if self.cancel_hold is not None:
                    await self.cancel_hold.wait()
                return
            break
        parts = body[4:-1].split(b'\x00')[:-1]
        self.startups.append({parts[i].decode(): parts[i + 1].decode() for i in range(0, len(parts), 2)})

        # the login
        if self.auth == 'close':
            return
        if not await self._authenticate(reader, writer):
            await reader.read()
            return
        writer.write(message(b'R', struct.pack('!i', 0)))
        if self.auth == 'refuse-after-ok':
            if self.refusal is not None:
                writer.write(error_from(self.refusal))
            else:
                writer.write(error_message('28000', f'role "{UPSTREAM_USER}" is not permitted to log in'))
            await writer.drain()
            return
        writer.write(message(b'S', b'server_version\x0016.4\x00'))
        writer.write(message(b'S', b'session_authorization\x00' + UPSTREAM_USER.encode() + b'\x00'))
        for name, value in self.status.items():
            writer.write(message(b'S', name.encode() + b'\x00' + value.encode() + b'\x00'))
        writer.write(message(b'K', struct.pack('!II', *self.key)))
        writer.write(message(b'Z', b'I'))
        await writer.drain()

        # A query it was given an answer for (a host list's check): one row, then ReadyForQuery
        if self.answers or self.query_refusal is not None:
            kind = await reader.readexactly(1)
            length = struct.unpack('!I', await reader.readexactly(4))[0]
            body = await reader.readexactly(length - 4)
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

        # ready: whatever arrives goes back as it came
        while True:
            data = await reader.read(65536)
            if not data:
                return
            writer.write(data)
            await writer.drain()

    async def _authenticate(self, reader, writer) -> bool:
        if self.auth in ('trust', 'refuse-after-ok'):
            return True
        if self.auth == 'refuse':
            writer.write(
                error_from(self.refusal) if self.refusal is not None else error_message('28P01', self.refuse_text)
            )
            return False
        if self.auth == 'gss':
            writer.write(message(b'R', struct.pack('!i', 7)))
            return False
        if self.auth == 'cleartext':
            writer.write(message(b'R', struct.pack('!i', 3)))
            await writer.drain()
            _, body = await read_message(reader)
            self.passwords.append(body[:-1].decode())
            return self._check(writer, body[:-1].decode() == self.password)
        if self.auth == 'md5':
            salt = os.urandom(4)
            writer.write(message(b'R', struct.pack('!i', 5) + salt))
            await writer.drain()
            _, body = await read_message(reader)
            self.md5_proof = True
            inner = hashlib.md5((self.password + UPSTREAM_USER).encode()).hexdigest()
            expected = b'md5' + hashlib.md5(inner.encode() + salt).hexdigest().encode() + b'\x00'
            return self._check(writer, body == expected)
        return await self._scram(reader, writer)

    async def _scram(self, reader, writer) -> bool:
        # the mechanisms, PLUS first as a server with TLS lists them
        writer.write(message(b'R', struct.pack('!i', 10) + b'SCRAM-SHA-256-PLUS\x00SCRAM-SHA-256\x00\x00'))
        await writer.drain()
        _, body = await read_message(reader)
        mechanism, _, rest = body.partition(b'\x00')
        assert mechanism == b'SCRAM-SHA-256'
        length = struct.unpack_from('!i', rest)[0]
        client_first = rest[4 : 4 + length].decode()
        self.gs2.append(client_first[:3])
        bare = client_first[3:]
        client_nonce = dict(part.split('=', 1) for part in bare.split(','))['r']
        if self.auth == 'scram-early-ok':
            return True
        if self.auth in ('scram-then-cleartext', 'scram-then-md5'):
            return await self._switch(reader, writer, self.auth.rpartition('-')[2])

        # the challenge
        nonce = client_nonce + base64.b64encode(os.urandom(18)).decode()
        salt, iterations = os.urandom(16), self.iterations
        server_first = f'r={nonce},s={base64.b64encode(salt).decode()},i={iterations}'
        writer.write(message(b'R', struct.pack('!i', 11) + server_first.encode()))
        await writer.drain()

        # the proof
        _, body = await read_message(reader)
        without_proof, _, proof = body.decode().rpartition(',p=')
        attributes = dict(part.split('=', 1) for part in without_proof.split(','))
        assert attributes == {'c': 'biws', 'r': nonce}
        stored_key, server_key = scram_keys(self.password, salt, iterations)
        auth_message = f'{bare},{server_first},{without_proof}'.encode()
        signature = hmac.new(stored_key, auth_message, hashlib.sha256).digest()
        client_key = bytes(a ^ b for a, b in zip(base64.b64decode(proof), signature))
        if not self._check(writer, hashlib.sha256(client_key).digest() == stored_key):
            return False
        if self.auth == 'scram-proof-then-cleartext':
            return await self._switch(reader, writer, 'cleartext')
        if self.auth == 'scram-error':
            writer.write(message(b'R', struct.pack('!i', 12) + b'e=' + self.scram_error.encode()))
            return False

        # the server's own proof
        server_signature = hmac.new(server_key, auth_message, hashlib.sha256).digest()
        if self.auth == 'scram-badsig':
            server_signature = bytes(32)
        writer.write(message(b'R', struct.pack('!i', 12) + b'v=' + base64.b64encode(server_signature)))
        return True

    async def _switch(self, reader, writer, method: str) -> bool:
        # mid-SCRAM, ask for another method, and keep whatever the client sends until it closes
        request = struct.pack('!i', 3) if method == 'cleartext' else struct.pack('!i', 5) + os.urandom(4)
        writer.write(message(b'R', request))
        await writer.drain()
        try:
            self.after_switch.append(await reader.read())
        except (ConnectionError, OSError):
            self.after_switch.append(b'')
        return False

    def _check(self, writer, good: bool) -> bool:
        if not good:
            writer.write(error_message('28P01', self.refuse_text))
        return good


# =============================================================================
# A FAKE LANE: THE TEST'S ENGINE AND GRANT ANSWERS, THE REAL OPEN AND SESSION TABLE
# =============================================================================


class FakeLane(LoginLane):
    """
    The test's engine and grant answers; the real open, epoch, track, close and login slots.

    ``on_authorize(lane, engine)`` runs inside authorize, before it answers:
    a gate, or a revocation in the middle of a login.
    """

    def __init__(
        self,
        port: int,
        *,
        password: str = UPSTREAM_PASSWORD,
        tls: Optional[TlsPolicy] = None,
        refusal: Optional[Exception] = None,
        ports: Optional[Dict[str, int]] = None,
        tokens: Optional[Dict[str, str]] = None,
        on_authorize: Optional[Callable[['FakeLane', EngineRef], Awaitable[None]]] = None,
        options: str = '',
        alternates: Tuple[int, ...] = (),
        attrs: str = 'any',
    ) -> None:
        super().__init__(None, None, allow_private=True, hosted=False, connect_timeout=2.0)  # type: ignore[arg-type]
        self.port = port
        self.password = password
        self.tls = tls or TlsPolicy('disable')
        self.refusal = refusal
        self.ports = ports or {}
        self.tokens = tokens or {TOKEN: ENGINE}
        self.on_authorize = on_authorize
        self.options = options
        # A host list: the other hosts' ports, in order, and libpq's target_session_attrs
        self.alternates = alternates
        self.attrs = attrs
        self.logins: List[Tuple[str, str, str, str]] = []
        self.peers: List[Optional[str]] = []
        self.pending_taken = 0

    def pending_login(self, writer):
        self.pending_taken += 1
        return super().pending_login(writer)

    async def engine_by_token(self, token, peer):
        self.peers.append(peer)
        if token not in self.tokens:
            raise LoginRefused('unknown_engine', 'The calling engine is not one of this server')
        return EngineRef(self.tokens[token])

    async def authorize(self, protocol, user, database, engine):
        self.logins.append((protocol, user, database, engine.engine_id))
        if self.on_authorize is not None:
            await self.on_authorize(self, engine)
        if self.refusal is not None:
            raise self.refusal
        port = self.ports.get(database, self.port)
        grant = Grant(
            control_id=CONTROL_ID,
            account='db_postgres_1',
            provider='postgres',
            origin=f'postgres://127.0.0.1:{port}',
            secrets={'password': self.password},
            scopes=('write',),
        )
        upstream = Upstream(
            protocol='postgres',
            host='localhost',
            port=port,
            addresses=(ipaddress.ip_address('127.0.0.1'),),
            user=UPSTREAM_USER,
            password=self.password,
            database=database,
            tls=self.tls,
            engine_id=engine.engine_id,
            control_id=CONTROL_ID,
            options=self.options,
            target_session_attrs=self.attrs,
        )
        hosts = tuple(dataclasses.replace(upstream, port=other) for other in self.alternates)
        return grant, dataclasses.replace(upstream, alternates=hosts)


@contextlib.asynccontextmanager
async def stack(
    server: Optional[FakePostgres] = None,
    *,
    login_timeout: float = 5.0,
    pre_proof_timeout: float = 5.0,
    **lane_options,
):
    server = await (server or FakePostgres()).start()
    lane = FakeLane(server.port, **lane_options)
    terminator = PostgresTerminator(lane, login_timeout=login_timeout, pre_proof_timeout=pre_proof_timeout)
    listener = await asyncio.start_server(terminator.handle, '127.0.0.1', 0)
    try:
        yield SimpleNamespace(
            server=server, lane=lane, terminator=terminator, port=listener.sockets[0].getsockname()[1]
        )
    finally:
        listener.close()
        server.close()


async def node_login(
    port: int,
    *,
    user: str = LOGIN_USER,
    database: str = 'appdb',
    token: str = TOKEN,
    extra: Optional[Dict[str, str]] = None,
    before: Tuple[int, ...] = (),
    version: int = PROTOCOL_3_0,
):
    """
    Log in as a node's driver would; returns the streams and every message up to ReadyForQuery or an error.
    """
    reader, writer = await asyncio.open_connection('127.0.0.1', port)
    for request in before:
        writer.write(struct.pack('!II', 8, request))
        await writer.drain()
        assert await asyncio.wait_for(reader.readexactly(1), 5) == b'N'
    writer.write(startup({'user': user, 'database': database, **(extra or {})}, version))
    await writer.drain()
    kind, body = await read_message(reader)
    if kind == b'E':
        return reader, writer, [(kind, body)]
    assert (kind, body) == (b'R', struct.pack('!i', 3)), 'the terminator asks for a cleartext password'
    writer.write(message(b'p', token.encode() + b'\x00'))
    await writer.drain()
    messages = []
    while True:
        try:
            kind, body = await read_message(reader)
        except (asyncio.IncompleteReadError, ConnectionError):
            messages.append((b'EOF', b''))
            break
        messages.append((kind, body))
        if kind in (b'Z', b'E'):
            break
    return reader, writer, messages


def error_of(messages) -> Dict[str, str]:
    kind, body = messages[-1]
    assert kind == b'E', f'expected an ErrorResponse, got {messages!r}'
    return fields_of(body)


def logged_in(messages) -> bool:
    return messages[0] == (b'R', struct.pack('!i', 0)) and messages[-1] == (b'Z', b'I')


def backend_key(messages) -> Tuple[int, int]:
    """The ``(pid, secret)`` of the one BackendKeyData a node got; it must carry protocol 3.0's 4-byte secret."""
    [body] = [body for kind, body in messages if kind == b'K']
    assert len(body) == 8, 'a 3.0 node takes a 4-byte secret only'
    return struct.unpack('!II', body)


async def send_cancel(port: int, key: Tuple[int, int]) -> bytes:
    """Send a CancelRequest as libpq does; returns whatever came back before the proxy closed (nothing)."""
    reader, writer = await asyncio.open_connection('127.0.0.1', port)
    writer.write(struct.pack('!IIII', 16, CANCEL_REQUEST, *key))
    try:
        return await read_to_end(reader)
    finally:
        writer.close()


# =============================================================================
# LOGINS
# =============================================================================


def test_trust_upstream_logs_in_as_the_connections_user_and_relays():
    async def scenario():
        async with stack() as s:
            reader, writer, messages = await node_login(s.port, extra={'application_name': 'node-7'})
            assert logged_in(messages)
            assert [kind for kind, _ in messages] == [b'R', b'S', b'S', b'K', b'Z']

            # the database saw the connection's user, the node's database and parameters
            assert s.server.startups == [{'user': UPSTREAM_USER, 'database': 'appdb', 'application_name': 'node-7'}]
            assert s.lane.logins == [('postgres', LOGIN_USER, 'appdb', ENGINE)]
            assert s.lane.peers == ['127.0.0.1']
            assert s.lane.open_sessions() == 2 and s.terminator.open_cancels() == 1

            # the node's close ends the session: untracked, its cancel entry gone
            writer.write(message(b'X', b''))
            writer.close()
            await eventually(lambda: s.lane.open_sessions() == 0 and s.terminator.open_cancels() == 0)
            await eventually(lambda: s.server.ended == 1)

    run(scenario())


def test_the_connections_options_go_upstream_in_place_of_the_nodes():
    # R121 store_postgres item 17: libpq's PGOPTIONS, from the connection's owner; the node pins its own empty
    options = r'-c search_path=app -c app.label=a\ b'

    async def scenario():
        async with stack(options=options) as s:
            _, writer, messages = await node_login(s.port, extra={'options': '', 'application_name': 'node-7'})
            assert logged_in(messages)
            assert s.server.startups == [
                {'user': UPSTREAM_USER, 'database': 'appdb', 'options': options, 'application_name': 'node-7'}
            ]
            writer.close()

    run(scenario())


def test_a_connection_with_no_options_sends_the_nodes_parameters_as_before():
    async def scenario():
        async with stack() as s:
            _, writer, messages = await node_login(s.port, extra={'options': ''})
            assert logged_in(messages)
            assert s.server.startups == [{'user': UPSTREAM_USER, 'database': 'appdb', 'options': ''}]
            writer.close()

    run(scenario())


@pytest.mark.parametrize('auth', ['cleartext', 'md5', 'scram'])
def test_password_upstreams(auth):
    async def scenario():
        async with stack(FakePostgres(auth)) as s:
            _, writer, messages = await node_login(s.port)
            assert logged_in(messages)
            if auth == 'cleartext':
                assert s.server.passwords == [UPSTREAM_PASSWORD]
            if auth == 'scram':
                assert s.server.gs2 == ['n,,']
            writer.close()

    run(scenario())


def test_scram_with_a_non_ascii_password_is_saslprepped_as_the_server_does():
    # U+00A0 (a no-break space) maps to a plain space; U+00AD (a soft hyphen) to nothing
    async def scenario():
        async with stack(FakePostgres('scram', password='pass word'), password='pass wo­rd') as s:
            _, writer, messages = await node_login(s.port)
            assert logged_in(messages)
            writer.close()

    run(scenario())


def test_raw_bytes_pass_untouched_both_ways():
    # extended protocol, COPY data and arbitrary bytes, pipelined: the relay never parses them
    async def scenario():
        async with stack() as s:
            reader, writer, messages = await node_login(s.port)
            assert logged_in(messages)
            blob = b''.join(
                (
                    message(b'P', b'\x00SELECT $1\x00\x00\x00'),
                    message(b'B', b'\x00\x00\x00\x00\x00\x01\x00\x00\x00\x011\x00\x00'),
                    message(b'E', b'\x00\x00\x00\x00\x00'),
                    message(b'S', b''),
                    message(b'd', os.urandom(200_000)),
                    message(b'c', b''),
                    os.urandom(70_000),
                )
            )
            writer.write(blob)
            await writer.drain()
            assert await asyncio.wait_for(reader.readexactly(len(blob)), 5) == blob
            writer.close()

    run(scenario())


def test_a_120_character_login_user_reaches_the_lane_whole():
    user = 'postgres/' + str(Label(CONTROL, 'a' * 64, ('write', 'zzzzzzz')))
    assert len(user) == 120

    async def scenario():
        async with stack() as s:
            _, writer, messages = await node_login(s.port, user=user)
            assert logged_in(messages)
            assert s.lane.logins[0][1] == user
            assert parse_label(user.partition('/')[2]).account == 'a' * 64
            assert s.server.startups[0]['user'] == UPSTREAM_USER
            writer.close()

    run(scenario())


def test_ssl_and_gss_requests_are_answered_n():
    async def scenario():
        async with stack() as s:
            _, writer, messages = await node_login(s.port, before=(GSSENC_REQUEST, SSL_REQUEST))
            assert logged_in(messages)
            writer.close()

    run(scenario())


def test_a_database_named_by_default_is_the_login_user():
    # libpq sends the user as the database when none is set; the lane checks it like any other
    async def scenario():
        async with stack() as s:
            reader, writer = await asyncio.open_connection('127.0.0.1', s.port)
            writer.write(startup({'user': LOGIN_USER}))
            assert (await read_message(reader))[0] == b'R'
            writer.write(message(b'p', TOKEN.encode() + b'\x00'))
            assert (await read_message(reader)) == (b'R', struct.pack('!i', 0))
            assert s.lane.logins[0][2] == LOGIN_USER
            writer.close()

    run(scenario())


# =============================================================================
# REFUSALS TOWARD THE NODE
# =============================================================================


def test_an_unknown_token_is_refused_28000_before_any_grant():
    async def scenario():
        async with stack() as s:
            _, writer, messages = await node_login(s.port, token='not-a-token')
            assert error_of(messages)['C'] == '28000'
            assert error_of(messages)['M'] == 'The calling engine is not one of this server'
            assert s.lane.logins == [] and s.server.startups == []
            writer.close()

    run(scenario())


@pytest.mark.parametrize(
    'code, text',
    [
        ('bad_user', 'The login user is not <type>/<label>'),
        ('not_held', 'The calling engine does not hold that control'),
        ('database_not_allowed', "The connection does not allow the database 'appdb'"),
        ('no_scope', 'The approval grants neither read nor write'),
        ('no_read_user', 'The postgres connection has no read-only user'),
        ('bad_destination', 'The host resolves to an address that is not allowed'),
    ],
)
def test_lane_refusals_reach_the_node_as_28000(code, text):
    async def scenario():
        async with stack(refusal=LoginRefused(code, text)) as s:
            _, writer, messages = await node_login(s.port)
            assert error_of(messages)['C'] == '28000'
            assert error_of(messages)['M'] == text
            assert error_of(messages)['S'] == 'FATAL'
            assert s.server.startups == []
            writer.close()

    run(scenario())


def test_an_unreachable_database_is_refused():
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        dead = probe.getsockname()[1]

    async def scenario():
        async with stack(ports={'appdb': dead}) as s:
            _, writer, messages = await node_login(s.port)
            assert error_of(messages)['C'] == '28000'
            assert 'does not answer' in error_of(messages)['M']
            assert s.lane.open_sessions() == 0
            writer.close()

    run(scenario())


@pytest.mark.parametrize('version', [2 << 16, (3 << 16) | 2, 4 << 16])
def test_only_protocol_3_0_is_spoken(version):
    async def scenario():
        async with stack() as s:
            _, writer, messages = await node_login(s.port, version=version)
            assert error_of(messages)['C'] == '08P01'
            assert s.lane.peers == []
            writer.close()

    run(scenario())


@pytest.mark.parametrize('extra', [{'replication': 'database'}, {'replication': 'true'}, {'_pq_.ext': 'on'}])
def test_replication_and_protocol_extensions_are_refused(extra):
    async def scenario():
        async with stack() as s:
            _, writer, messages = await node_login(s.port, extra=extra)
            assert error_of(messages)['C'] == '0A000'
            assert s.lane.peers == []
            writer.close()

    run(scenario())


def test_a_startup_packet_out_of_range_is_refused():
    async def scenario():
        async with stack() as s:
            reader, writer = await asyncio.open_connection('127.0.0.1', s.port)
            writer.write(struct.pack('!II', 20000, PROTOCOL_3_0))
            kind, body = await read_message(reader)
            assert kind == b'E' and fields_of(body)['C'] == '08P01'
            writer.close()

    run(scenario())


def test_encryption_requests_are_bounded():
    async def scenario():
        async with stack() as s:
            reader, writer = await asyncio.open_connection('127.0.0.1', s.port)
            for _ in range(2):
                writer.write(struct.pack('!II', 8, SSL_REQUEST))
                assert await asyncio.wait_for(reader.readexactly(1), 5) == b'N'
            writer.write(struct.pack('!II', 8, SSL_REQUEST))
            kind, body = await read_message(reader)
            assert kind == b'E' and fields_of(body)['C'] == '08P01'
            writer.close()

    run(scenario())


def test_a_silent_node_is_cut_at_the_login_timeout():
    async def scenario():
        async with stack(login_timeout=0.2) as s:
            reader, writer = await asyncio.open_connection('127.0.0.1', s.port)
            assert await read_to_end(reader) == b''
            writer.close()

    run(scenario())


# =============================================================================
# THE DATABASE'S REFUSALS
# =============================================================================


def test_a_database_refusal_keeps_its_sqlstate_with_the_fixed_message_and_its_text_only_logged(caplog):
    caplog.set_level(logging.DEBUG)

    async def scenario():
        async with stack(FakePostgres('refuse')) as s:
            _, writer, messages = await node_login(s.port)
            assert error_of(messages) == {'S': 'FATAL', 'V': 'FATAL', 'C': '28P01', 'M': login_failed_text('28P01')}
            writer.close()

    run(scenario())
    logged = '\n'.join(record.getMessage() for record in caplog.records)
    assert f'password authentication failed for user "{UPSTREAM_USER}"' in logged


@pytest.mark.parametrize('auth', ['refuse', 'refuse-after-ok'])
def test_3d000_arrives_as_3d000_with_only_the_fixed_message(auth, caplog):
    # before or after the database's AuthenticationOk, every field but the
    # severity and the SQLSTATE is dropped; the text reaches the log only
    caplog.set_level(logging.DEBUG)
    refusal = full_refusal('3D000', 'database "appdb" does not exist')

    async def scenario():
        async with stack(FakePostgres(auth, refusal=refusal)) as s:
            _, writer, messages = await node_login(s.port)
            assert error_of(messages) == {'S': 'FATAL', 'V': 'FATAL', 'C': '3D000', 'M': login_failed_text('3D000')}
            assert (messages[0] == (b'R', struct.pack('!i', 0))) == (auth == 'refuse-after-ok')
            writer.close()

    run(scenario())
    logged = '\n'.join(record.getMessage() for record in caplog.records)
    assert 'database "appdb" does not exist' in logged
    assert f'detail naming "{UPSTREAM_USER}"' in logged


@pytest.mark.parametrize('sqlstate', [None, '', '3d000', '3D00', '3D0000', '3D-00'])
def test_a_refusal_without_a_usable_sqlstate_is_28p01(sqlstate):
    async def scenario():
        async with stack(FakePostgres('refuse', refusal=full_refusal(sqlstate, 'no'))) as s:
            _, writer, messages = await node_login(s.port)
            # The code stands in for one the database did not send, so it names no cause
            assert error_of(messages) == {'S': 'FATAL', 'V': 'FATAL', 'C': '28P01', 'M': LOGIN_FAILED}
            writer.close()

    run(scenario())


def test_an_invalid_sqlstate_is_checked_before_it_is_logged(caplog):
    # a malformed C field is free text the scrub never sees: the log gets the fallback, not the text
    caplog.set_level(logging.DEBUG)
    refusal = [('S', 'FATAL'), ('V', 'FATAL'), ('C', f'bad password {UPSTREAM_PASSWORD}'), ('M', 'no')]

    async def scenario():
        async with stack(FakePostgres('refuse', refusal=refusal)) as s:
            _, writer, messages = await node_login(s.port)
            # 28P01 stands in for the unusable code, so it names no cause
            assert error_of(messages) == {'S': 'FATAL', 'V': 'FATAL', 'C': '28P01', 'M': LOGIN_FAILED}
            writer.close()

    run(scenario())
    records = [record.getMessage() for record in caplog.records]
    assert any('refused a login lane login (28P01)' in text for text in records)
    assert not any(UPSTREAM_PASSWORD in text for text in records)


@pytest.mark.parametrize(
    'sent, logged',
    [
        ('invalid-proof', 'invalid-proof'),
        ('other-error', 'other-error'),
        (f'bad password {UPSTREAM_PASSWORD}', 'an unrecognised error'),
    ],
)
def test_a_scram_error_is_logged_only_when_rfc_5802_names_it(sent, logged, caplog):
    # the node gets the fixed refusal either way; the log never gets free text from e=
    caplog.set_level(logging.DEBUG)

    async def scenario():
        async with stack(FakePostgres('scram-error', scram_error=sent)) as s:
            _, writer, messages = await node_login(s.port)
            # A SCRAM error is no SQLSTATE of the database's: the general refusal
            assert error_of(messages) == {'S': 'FATAL', 'V': 'FATAL', 'C': '28P01', 'M': LOGIN_FAILED}
            writer.close()

    run(scenario())
    records = [record.getMessage() for record in caplog.records]
    assert any(text.endswith(f'ended SCRAM with an error: {logged}') for text in records)
    assert not any(UPSTREAM_PASSWORD in text for text in records)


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
    async def scenario():
        async with stack(FakePostgres('refuse', refusal=fields)) as s:
            _, writer, messages = await node_login(s.port)
            error = error_of(messages)
            assert (error['S'], error['V'], error['M']) == (severity, severity, login_failed_text(dict(fields)['C']))
            assert error['C'] == dict(fields)['C']
            writer.close()

    run(scenario())


@pytest.mark.parametrize('auth', ['cleartext', 'md5', 'scram'])
def test_a_wrong_upstream_password_is_28p01(auth):
    async def scenario():
        async with stack(FakePostgres(auth), password='not-the-password') as s:
            _, writer, messages = await node_login(s.port)
            assert error_of(messages)['C'] == '28P01'
            assert error_of(messages)['M'] == login_failed_text('28P01')
            writer.close()

    run(scenario())


def test_a_login_refusal_names_its_cause_by_sqlstate_and_nothing_the_database_said():
    # R121 A3: a fixed text per SQLSTATE that says why (D6: never the real user or the database's names)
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


def test_a_connection_with_no_password_logs_in_to_a_database_that_trusts_its_user():
    # R121 A3: database.password is optional again, as libpq logs in with none
    async def scenario():
        async with stack(FakePostgres('trust'), password='') as s:
            _, writer, messages = await node_login(s.port)
            assert logged_in(messages)
            writer.close()

    run(scenario())


@pytest.mark.parametrize('auth', ['cleartext', 'md5', 'scram'])
def test_a_connection_with_no_password_is_refused_by_the_lane_when_the_database_asks_for_one(auth):
    # libpq's "no password supplied": refused here with nothing sent, never a 28P01 for a password never set
    async def scenario():
        async with stack(FakePostgres(auth), password='') as s:
            _, writer, messages = await node_login(s.port)
            assert error_of(messages)['C'] == '28000'
            assert error_of(messages)['M'] == postgres.NO_PASSWORD
            assert postgres.NO_PASSWORD == 'The connection has no password and the database asked for one'
            # Nothing answered the database's request: no cleartext password, no SCRAM first message, no MD5 proof.
            # The fake records what it reads in its own task: once it has seen the lane's EOF, nothing more comes
            await eventually(lambda: s.server.ended == 1)
            assert s.server.passwords == [] and s.server.gs2 == [] and not s.server.md5_proof
            # A refusal of the lane's own: a host list does not go on to its next host for it
            assert not postgres.try_next_host(LoginRefused('no_password', postgres.NO_PASSWORD))
            writer.close()

    run(scenario())


def test_an_error_after_authentication_ok_is_still_a_failed_login():
    # 'role "<real user>" is not permitted to log in' arrives after AuthenticationOk
    async def scenario():
        async with stack(FakePostgres('refuse-after-ok')) as s:
            _, writer, messages = await node_login(s.port)
            assert messages[0] == (b'R', struct.pack('!i', 0))
            assert error_of(messages)['C'] == '28000'
            assert error_of(messages)['M'] == login_failed_text('28000')
            assert s.terminator.open_cancels() == 0
            writer.close()

    run(scenario())


@pytest.mark.parametrize('auth', ['scram-badsig', 'scram-early-ok'])
def test_a_database_that_cannot_prove_the_password_is_refused(auth):
    async def scenario():
        async with stack(FakePostgres(auth)) as s:
            _, writer, messages = await node_login(s.port)
            assert len(messages) == 1, 'the node never got AuthenticationOk'
            assert error_of(messages)['C'] == '28000'
            writer.close()

    run(scenario())


@pytest.mark.parametrize('auth', ['scram-then-cleartext', 'scram-then-md5', 'scram-proof-then-cleartext'])
def test_a_switch_to_another_method_during_scram_is_refused_with_nothing_written(auth):
    # the database asks for the password (or its MD5) once SCRAM has started: it receives nothing more
    async def scenario():
        async with stack(FakePostgres(auth), login_timeout=2.0) as s:
            _, writer, messages = await node_login(s.port)
            assert len(messages) == 1, 'the node never got AuthenticationOk'
            assert error_of(messages)['C'] == '28000'
            await eventually(lambda: s.server.after_switch)
            assert s.server.after_switch == [b'']
            writer.close()

    run(scenario())


def test_an_authentication_method_the_lane_does_not_speak_is_refused():
    async def scenario():
        async with stack(FakePostgres('gss')) as s:
            _, writer, messages = await node_login(s.port)
            assert error_of(messages)['C'] == '28000'
            writer.close()

    run(scenario())


def test_a_database_that_closes_during_login_is_08006():
    async def scenario():
        async with stack(FakePostgres('close')) as s:
            _, writer, messages = await node_login(s.port)
            assert error_of(messages)['C'] == '08006'
            await eventually(lambda: s.lane.open_sessions() == 0)
            writer.close()

    run(scenario())


# =============================================================================
# TLS TO THE DATABASE
# =============================================================================


@pytest.fixture(scope='module')
def certificate(tmp_path_factory):
    """A self-signed certificate for localhost and 127.0.0.1, and its key."""
    pytest.importorskip('cryptography')
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'localhost')])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName([x509.DNSName('localhost'), x509.IPAddress(ipaddress.ip_address('127.0.0.1'))]),
            critical=False,
        )
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(key.public_key()), critical=False)
        .sign(key, hashes.SHA256())
    )
    directory = tmp_path_factory.mktemp('pg-tls')
    cert_path, key_path = directory / 'cert.pem', directory / 'key.pem'
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    return str(cert_path), str(key_path)


def server_context(certificate) -> ssl.SSLContext:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(*certificate)
    return context


def verify_full(certificate, hostname: str = 'localhost') -> TlsPolicy:
    return TlsPolicy('verify-full', ssl.create_default_context(cafile=certificate[0]), hostname)


def unverified(mode: str) -> TlsPolicy:
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    return TlsPolicy(mode, context, 'localhost')


def test_verify_full_tls_to_the_database(certificate):
    async def scenario():
        async with stack(FakePostgres('scram', tls=server_context(certificate)), tls=verify_full(certificate)) as s:
            reader, writer, messages = await node_login(s.port)
            assert logged_in(messages)
            assert s.server.tls_sessions == 1
            writer.write(b'over tls')
            assert await asyncio.wait_for(reader.readexactly(8), 5) == b'over tls'
            writer.close()

    run(scenario())


def test_a_certificate_for_another_name_is_refused(certificate):
    async def scenario():
        async with stack(
            FakePostgres(tls=server_context(certificate)), tls=verify_full(certificate, 'db.example.com')
        ) as s:
            _, writer, messages = await node_login(s.port)
            assert error_of(messages)['C'] == '28000'
            assert 'TLS' in error_of(messages)['M']
            assert s.server.startups == []
            writer.close()

    run(scenario())


def test_a_database_without_tls_is_refused_when_the_policy_needs_it():
    async def scenario():
        async with stack(tls=unverified('require')) as s:
            _, writer, messages = await node_login(s.port)
            assert error_of(messages)['C'] == '28000'
            assert 'TLS' in error_of(messages)['M']
            assert s.server.ssl_requests == 1 and s.server.startups == []
            writer.close()

    run(scenario())


def test_prefer_falls_back_to_plain_when_the_database_says_n():
    async def scenario():
        async with stack(tls=unverified('prefer')) as s:
            _, writer, messages = await node_login(s.port)
            assert logged_in(messages)
            assert s.server.ssl_requests == 1 and s.server.tls_sessions == 0
            writer.close()

    run(scenario())


def test_prefer_with_a_client_certificate_refuses_a_database_that_says_n():
    # E10: the certificate goes on TLS only; prefer never logs in plaintext with the password and no certificate
    async def scenario():
        policy = TlsPolicy('prefer', unverified('prefer').context, 'localhost', client_cert=True)
        async with stack(FakePostgres('cleartext'), tls=policy) as s:
            _, writer, messages = await node_login(s.port)
            assert error_of(messages)['C'] == '28000'
            assert error_of(messages)['M'] == (
                'The connection has a client certificate, so the server must use TLS; it answered without TLS'
            )
            # Nothing past the SSLRequest: no startup, no password. The fake records what it reads in its own
            # task: once it has seen the lane's EOF, nothing more comes
            await eventually(lambda: s.server.ended == 1)
            assert s.server.ssl_requests == 1 and s.server.startups == [] and s.server.passwords == []
            writer.close()

    run(scenario())


@pytest.mark.parametrize('stuffed', [message(b'Z', b'I'), b'Z'])
def test_bytes_between_s_and_the_handshake_are_refused(stuffed):
    # any byte the lane's buffered() sees before start_tls refuses the login, a whole message or one byte
    async def scenario():
        async with stack(FakePostgres(tls=stuffed), tls=unverified('require')) as s:
            _, writer, messages = await node_login(s.port)
            assert error_of(messages)['C'] == '28000'
            assert error_of(messages)['M'] == 'The database sent data before its TLS handshake'
            assert s.server.startups == [] and s.server.tls_sessions == 0
            writer.close()

    run(scenario())


# =============================================================================
# CANCELS AND CLOSES
# =============================================================================


def test_a_cancel_request_reaches_the_session_it_names():
    async def scenario():
        a = await FakePostgres(key=(111, 0xAAAA)).start()
        b = await FakePostgres(key=(222, 0xBBBB)).start()
        lane = FakeLane(a.port, ports={'db_b': b.port})
        terminator = PostgresTerminator(lane, login_timeout=5)
        listener = await asyncio.start_server(terminator.handle, '127.0.0.1', 0)
        port = listener.sockets[0].getsockname()[1]
        try:
            _, writer_a, messages_a = await node_login(port, database='db_a')
            _, writer_b, messages_b = await node_login(port, database='db_b')
            assert logged_in(messages_a) and logged_in(messages_b)
            key_a, key_b = backend_key(messages_a), backend_key(messages_b)
            assert terminator.open_cancels() == 2

            # B's key, after an SSLRequest the terminator declines: forwarded to B
            # alone with B's own key, nothing said back
            reader, writer = await asyncio.open_connection('127.0.0.1', port)
            writer.write(struct.pack('!II', 8, SSL_REQUEST))
            assert await asyncio.wait_for(reader.readexactly(1), 5) == b'N'
            writer.write(struct.pack('!IIII', 16, CANCEL_REQUEST, *key_b))
            assert await read_to_end(reader) == b''
            await eventually(lambda: b.cancels == [(222, 0xBBBB)])

            # a key no session of this proxy holds goes nowhere: A's process id with B's secret
            assert await send_cancel(port, (key_a[0], key_b[1])) == b''
            await asyncio.sleep(0.1)
            assert a.cancels == [] and b.cancels == [(222, 0xBBBB)]

            # a closed session's key is gone with it
            writer_b.close()
            await eventually(lambda: terminator.open_cancels() == 1)
            assert await send_cancel(port, key_b) == b''
            await asyncio.sleep(0.1)
            assert a.cancels == [] and b.cancels == [(222, 0xBBBB)]
            writer_a.close()
        finally:
            listener.close()
            a.close()
            b.close()

    run(scenario())


def test_one_sessions_key_cannot_cancel_another_sessions_query():
    # three sessions, two on the same database: each key reaches its own session's database only
    async def scenario():
        a = await FakePostgres(key=(111, 0xAAAA)).start()
        b = await FakePostgres(key=(222, 0xBBBB)).start()
        lane = FakeLane(a.port, ports={'db_b': b.port})
        terminator = PostgresTerminator(lane, login_timeout=5)
        listener = await asyncio.start_server(terminator.handle, '127.0.0.1', 0)
        port = listener.sockets[0].getsockname()[1]
        try:
            sessions = [await node_login(port, database=name) for name in ('db_a', 'db_a', 'db_b')]
            assert all(logged_in(messages) for _, _, messages in sessions)
            keys = [backend_key(messages) for _, _, messages in sessions]
            assert len(set(keys)) == 3, 'every session holds a key of its own'

            # the first session's key reaches A only, and only once
            assert await send_cancel(port, keys[0]) == b''
            await eventually(lambda: a.cancels == [(111, 0xAAAA)])
            await asyncio.sleep(0.1)
            assert b.cancels == []

            # the third's reaches B only
            assert await send_cancel(port, keys[2]) == b''
            await eventually(lambda: b.cancels == [(222, 0xBBBB)])
            await asyncio.sleep(0.1)
            assert a.cancels == [(111, 0xAAAA)]

            # one session's process id with another's secret reaches nothing
            for mixed in ((keys[0][0], keys[2][1]), (keys[2][0], keys[1][1])):
                assert await send_cancel(port, mixed) == b''
            await asyncio.sleep(0.1)
            assert a.cancels == [(111, 0xAAAA)] and b.cancels == [(222, 0xBBBB)]
            for _, writer, _ in sessions:
                writer.close()
        finally:
            listener.close()
            a.close()
            b.close()

    run(scenario())


def test_the_databases_cancel_key_never_reaches_the_node():
    # the node gets a key the proxy issued; the database's own key, sent back by a node, cancels nothing
    async def scenario():
        async with stack() as s:
            _, writer, messages = await node_login(s.port)
            assert logged_in(messages)
            key = backend_key(messages)
            assert key != s.server.key
            assert key[0] != s.server.key[0] and key[1] != s.server.key[1]
            assert struct.pack('!II', *s.server.key) not in b''.join(body for _, body in messages)

            assert await send_cancel(s.port, s.server.key) == b''
            await asyncio.sleep(0.1)
            assert s.server.cancels == []

            # the issued key reaches the database with its own key
            assert await send_cancel(s.port, key) == b''
            await eventually(lambda: s.server.cancels == [s.server.key])
            writer.close()

    run(scenario())


def test_two_databases_that_issue_the_same_key_keep_their_own_cancel_routes():
    # two servers may issue the same process id and secret: neither session's
    # cancel reaches the other's database, and one's close keeps the other's route
    async def scenario():
        a = await FakePostgres(key=(4242, 0x5EC0DE)).start()
        b = await FakePostgres(key=(4242, 0x5EC0DE)).start()
        lane = FakeLane(a.port, ports={'db_b': b.port})
        terminator = PostgresTerminator(lane, login_timeout=5)
        listener = await asyncio.start_server(terminator.handle, '127.0.0.1', 0)
        port = listener.sockets[0].getsockname()[1]
        try:
            _, writer_a, messages_a = await node_login(port, database='db_a')
            _, writer_b, messages_b = await node_login(port, database='db_b')
            key_a, key_b = backend_key(messages_a), backend_key(messages_b)
            assert key_a != key_b and terminator.open_cancels() == 2

            assert await send_cancel(port, key_a) == b''
            await eventually(lambda: a.cancels == [(4242, 0x5EC0DE)])
            await asyncio.sleep(0.1)
            assert b.cancels == []

            # B's close drops B's entry and never A's
            writer_b.close()
            await eventually(lambda: terminator.open_cancels() == 1)
            assert await send_cancel(port, key_a) == b''
            await eventually(lambda: a.cancels == [(4242, 0x5EC0DE)] * 2)
            assert b.cancels == []
            writer_a.close()
        finally:
            listener.close()
            a.close()
            b.close()

    run(scenario())


def test_an_issued_cancel_key_is_never_one_a_live_session_holds(monkeypatch):
    # the draw repeats the first session's key: the second session draws again
    drawn = iter([(7, b'AAAA'), (7, b'AAAA'), (7, b'BBBB')])
    monkeypatch.setattr(postgres, '_draw_cancel_key', lambda: next(drawn))

    async def scenario():
        async with stack() as s:
            _, writer_a, messages_a = await node_login(s.port)
            _, writer_b, messages_b = await node_login(s.port)
            assert backend_key(messages_a) == struct.unpack('!II', struct.pack('!I', 7) + b'AAAA')
            assert backend_key(messages_b) == struct.unpack('!II', struct.pack('!I', 7) + b'BBBB')
            assert s.terminator.open_cancels() == 2
            writer_a.close()
            writer_b.close()
            await eventually(lambda: s.terminator.open_cancels() == 0)

    run(scenario())


def test_a_cancel_closes_toward_the_node_only_once_the_database_has_closed():
    # libpq takes the close as "the cancel was processed": the proxy holds the
    # node's cancel connection open until the database closes its own
    async def scenario():
        hold = asyncio.Event()
        async with stack(FakePostgres(cancel_hold=hold)) as s:
            _, writer, messages = await node_login(s.port)
            reader, cancel = await asyncio.open_connection('127.0.0.1', s.port)
            cancel.write(struct.pack('!IIII', 16, CANCEL_REQUEST, *backend_key(messages)))
            await eventually(lambda: s.server.cancels == [s.server.key])

            # the database has the cancel and has not closed: neither has the node's connection
            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(reader.read(1), 0.3)

            hold.set()
            assert await read_to_end(reader) == b''
            cancel.close()
            writer.close()

    run(scenario())


def test_a_database_that_never_closes_a_cancel_is_cut_at_the_login_timeout():
    async def scenario():
        async with stack(FakePostgres(cancel_hold=asyncio.Event()), login_timeout=1.0) as s:
            _, writer, messages = await node_login(s.port)
            reader, cancel = await asyncio.open_connection('127.0.0.1', s.port)
            started = asyncio.get_running_loop().time()
            cancel.write(struct.pack('!IIII', 16, CANCEL_REQUEST, *backend_key(messages)))
            await eventually(lambda: s.server.cancels == [s.server.key])
            assert await read_to_end(reader) == b''
            assert 0.8 < asyncio.get_running_loop().time() - started < 3
            cancel.close()
            writer.close()

    run(scenario())


#: Enough engines to fill the terminator's cancel budget at each one's own share, and one more
_CANCEL_ENGINES = {f'rr-engine-token-{n:02d}' + 'C5k' * 14: f'engine-c{n}' for n in range(5)}


async def _hold_cancels(port: int, key: Tuple[int, int], count: int) -> List[Tuple[asyncio.StreamReader, Any]]:
    """Send ``count`` cancels for one session's key, each left open while the database holds it."""
    held = []
    for _ in range(count):
        reader, cancel = await asyncio.open_connection('127.0.0.1', port)
        cancel.write(struct.pack('!IIII', 16, CANCEL_REQUEST, *key))
        held.append((reader, cancel))
    return held


def test_one_engines_cancels_are_bounded_inside_the_budget_and_never_starve_another_engines():
    # R298: a database that takes cancel connections and never closes them holds its own engine's
    # places only; one more of that engine's is dropped, and another engine's cancel is still forwarded
    async def scenario():
        hold = asyncio.Event()
        tokens = dict(list(_CANCEL_ENGINES.items())[:2])
        (token_a, _), (token_b, _) = tokens.items()
        async with stack(FakePostgres(cancel_hold=hold), login_timeout=10.0, tokens=tokens) as s:
            _, writer_a, messages_a = await node_login(s.port, token=token_a)
            _, writer_b, messages_b = await node_login(s.port, token=token_b)
            held = await _hold_cancels(s.port, backend_key(messages_a), MAX_ENGINE_CANCEL_FORWARDS)
            await eventually(lambda: len(s.server.cancels) == MAX_ENGINE_CANCEL_FORWARDS)

            # its engine's share is full: its next cancel closes at once and never reaches the database
            assert await asyncio.wait_for(send_cancel(s.port, backend_key(messages_a)), 2) == b''
            await asyncio.sleep(0.1)
            assert len(s.server.cancels) == MAX_ENGINE_CANCEL_FORWARDS

            # the other engine's cancel is forwarded, well inside the budget
            other = await _hold_cancels(s.port, backend_key(messages_b), 1)
            await eventually(lambda: len(s.server.cancels) == MAX_ENGINE_CANCEL_FORWARDS + 1)

            # once the database closes them, the first engine forwards again
            hold.set()
            for reader, cancel in held + other:
                assert await read_to_end(reader) == b''
                cancel.close()
            assert await send_cancel(s.port, backend_key(messages_a)) == b''
            await eventually(lambda: len(s.server.cancels) == MAX_ENGINE_CANCEL_FORWARDS + 2)
            writer_a.close()
            writer_b.close()

    run(scenario())


def test_cancel_forwards_are_bounded_and_one_past_the_budget_is_dropped():
    # every forward waits for the database to close; with every engine at its share the budget is full, a
    # cancel past it is closed at once with nothing forwarded (whatever its engine), and a freed place admits the next
    async def scenario():
        hold = asyncio.Event()
        engines = MAX_CANCEL_FORWARDS // MAX_ENGINE_CANCEL_FORWARDS
        assert len(_CANCEL_ENGINES) > engines
        async with stack(FakePostgres(cancel_hold=hold), login_timeout=10.0, tokens=_CANCEL_ENGINES) as s:
            logins = [await node_login(s.port, token=token) for token in _CANCEL_ENGINES]
            keys = [backend_key(messages) for _, _, messages in logins]
            held = []
            for key in keys[:engines]:
                held += await _hold_cancels(s.port, key, MAX_ENGINE_CANCEL_FORWARDS)
            await eventually(lambda: len(s.server.cancels) == MAX_CANCEL_FORWARDS)

            # the budget is full: an engine with no cancel in flight is dropped too
            assert await asyncio.wait_for(send_cancel(s.port, keys[engines]), 2) == b''
            await asyncio.sleep(0.1)
            assert len(s.server.cancels) == MAX_CANCEL_FORWARDS

            # the database closes the held cancels: each closes toward the node, and the next is forwarded
            hold.set()
            for reader, cancel in held:
                assert await read_to_end(reader) == b''
                cancel.close()
            assert await send_cancel(s.port, keys[engines]) == b''
            await eventually(lambda: len(s.server.cancels) == MAX_CANCEL_FORWARDS + 1)
            for _, writer, _ in logins:
                writer.close()

    run(scenario())


def test_a_login_from_another_machine_is_refused_before_the_token_is_asked_for():
    """The token is a cleartext password: on a wildcard bind, a non-loopback peer is refused (28000) before any 'R'."""

    class RemoteWriter:
        def __init__(self):
            self.sent = bytearray()
            self.closed = False

        def get_extra_info(self, name, default=None):
            return ('10.0.0.5', 40000) if name == 'peername' else default

        def write(self, data):
            self.sent += data

        async def drain(self):
            pass

        def close(self):
            self.closed = True

    async def scenario():
        lane = FakeLane(1)
        terminator = PostgresTerminator(lane, login_timeout=5)
        params = b'user\x00postgres/whatever\x00database\x00sales\x00\x00'
        reader = asyncio.StreamReader()
        reader.feed_data(struct.pack('!II', 8 + len(params), 196608) + params)
        # A password the node might send unasked: never read, never checked
        reader.feed_data(b'p' + struct.pack('!I', 4 + 10) + b'the-token\x00')
        reader.feed_eof()
        remote = RemoteWriter()
        await terminator.handle(reader, remote)

        sent = bytes(remote.sent)
        # Exactly one message went out, the ErrorResponse: no AuthenticationCleartextPassword ('R') ever did
        assert sent[:1] == b'E' and len(sent) == 1 + struct.unpack('!I', sent[1:5])[0] and remote.closed
        assert b'28000' in sent and b'from this machine only' in sent
        assert lane.peers == [] and lane.logins == []
        # refused at accept: no pending place taken, nothing read
        assert lane.pending_taken == 0 and reader._buffer

    run(scenario())


def test_a_cancel_from_another_machine_is_never_forwarded():
    """A cancel proves no engine: one from a non-loopback peer (a wildcard bind) goes nowhere."""

    class RemoteWriter:
        def __init__(self):
            self.closed = False

        def get_extra_info(self, name, default=None):
            return ('10.0.0.5', 40000) if name == 'peername' else default

        def write(self, data):
            pass

        async def drain(self):
            pass

        def close(self):
            self.closed = True

    async def scenario():
        b = await FakePostgres(key=(222, 0xBBBB)).start()
        lane = FakeLane(b.port)
        terminator = PostgresTerminator(lane, login_timeout=5)
        listener = await asyncio.start_server(terminator.handle, '127.0.0.1', 0)
        port = listener.sockets[0].getsockname()[1]
        try:
            _, writer_b, messages_b = await node_login(port, database='db_a')
            assert logged_in(messages_b) and terminator.open_cancels() == 1

            reader = asyncio.StreamReader()
            reader.feed_data(struct.pack('!IIII', 16, CANCEL_REQUEST, *backend_key(messages_b)))
            reader.feed_eof()
            remote = RemoteWriter()
            taken = lane.pending_taken
            await terminator.handle(reader, remote)
            await asyncio.sleep(0.1)
            assert b.cancels == [] and remote.closed
            # dropped at accept, unread, with no pending place taken
            assert lane.pending_taken == taken and reader._buffer
            writer_b.close()
        finally:
            listener.close()
            b.close()

    run(scenario())


def test_close_engine_cuts_a_live_relay():
    async def scenario():
        async with stack() as s:
            reader, writer, messages = await node_login(s.port)
            assert logged_in(messages)
            writer.write(b'ping')
            assert await asyncio.wait_for(reader.readexactly(4), 5) == b'ping'
            assert s.lane.open_sessions() == 2

            # the engine's token revoked: both sockets cut at once
            s.lane.close_engine(ENGINE)
            assert await read_to_end(reader) == b''
            await eventually(lambda: s.server.ended == 1)
            await eventually(lambda: s.terminator.open_cancels() == 0 and s.lane.open_sessions() == 0)
            writer.close()

    run(scenario())


def test_close_control_cuts_a_session_mid_login():
    # the database never finishes its login; the hold ends meanwhile
    async def scenario():
        gate = asyncio.Event()

        class Stalled(FakePostgres):
            async def _authenticate(self, reader, writer):
                await gate.wait()
                return True

        async with stack(Stalled()) as s:
            login = asyncio.ensure_future(node_login(s.port))
            await eventually(lambda: s.lane.open_sessions() == 2)
            s.lane.close_control(CONTROL_ID)
            _, writer, messages = await login
            assert messages[-1][0] in (b'EOF', b'E')
            await eventually(lambda: s.lane.open_sessions() == 0)
            writer.close()

    run(scenario())


@pytest.mark.parametrize('cut', ['engine', 'control'])
def test_a_revocation_during_the_login_refuses_it(cut, caplog):
    # the cut lands after the engine's proof and before the session is tracked:
    # the epoch taken before the proof catches it when track() is called
    caplog.set_level(logging.INFO)

    async def revoke(lane, engine):
        if cut == 'engine':
            lane.close_engine(engine.engine_id)
        else:
            lane.close_control(CONTROL_ID)

    async def scenario():
        async with stack(on_authorize=revoke) as s:
            _, writer, messages = await node_login(s.port)
            # the lane cut both sockets in track(): no AuthenticationOk, nothing relayed
            assert (b'R', struct.pack('!i', 0)) not in messages
            assert messages[-1][0] == b'EOF' or error_of(messages)['C'] == '28000'
            assert s.server.startups == []
            await eventually(lambda: s.lane.open_sessions() == 0 and s.server.ended == 1)
            assert s.terminator.open_cancels() == 0
            writer.close()

            # a login that begins after the cut is not caught by it
            s.lane.on_authorize = None
            _, writer, messages = await node_login(s.port)
            assert logged_in(messages)
            writer.close()

    run(scenario())
    assert any('(revoked)' in record.getMessage() for record in caplog.records)


# =============================================================================
# SCRAM'S COST
# =============================================================================


def test_scram_over_the_iteration_cap_is_refused_with_nothing_derived(monkeypatch):
    derived = []
    monkeypatch.setattr(postgres, '_pbkdf2', lambda *args: derived.append(args[3]) or hashlib.pbkdf2_hmac(*args))
    assert SCRAM_TOO_COSTLY == (
        'the database asks for more than 1,000,000 SCRAM iterations, the most the login lane derives'
    )

    async def scenario():
        async with stack(FakePostgres('scram', iterations=MAX_SCRAM_ITERATIONS + 1)) as s:
            started = asyncio.get_running_loop().time()
            _, writer, messages = await node_login(s.port)
            assert error_of(messages) == {'S': 'FATAL', 'V': 'FATAL', 'C': '28000', 'M': SCRAM_TOO_COSTLY}
            assert asyncio.get_running_loop().time() - started < 2
            writer.close()

    run(scenario())
    assert derived == []


def test_scram_at_the_iteration_cap_is_derived(monkeypatch):
    derived = []
    monkeypatch.setattr(postgres, '_pbkdf2', lambda *args: derived.append(args[3]) or hashlib.pbkdf2_hmac(*args))

    async def scenario():
        async with stack(FakePostgres('scram', iterations=MAX_SCRAM_ITERATIONS)) as s:
            _, writer, messages = await node_login(s.port)
            assert logged_in(messages)
            writer.close()

    run(scenario())
    assert derived == [MAX_SCRAM_ITERATIONS]


def test_at_most_four_derivations_run_at_once(monkeypatch):
    lock = threading.Lock()
    running, peak = [0], [0]

    def slow(*args):
        with lock:
            running[0] += 1
            peak[0] = max(peak[0], running[0])
        time.sleep(0.3)
        with lock:
            running[0] -= 1
        return hashlib.pbkdf2_hmac(*args)

    monkeypatch.setattr(postgres, '_pbkdf2', slow)

    async def scenario():
        async with stack(FakePostgres('scram')) as s:
            logins = await asyncio.gather(*(node_login(s.port) for _ in range(MAX_DERIVATIONS + 1)))
            assert all(logged_in(messages) for _, _, messages in logins)
            for _, writer, _ in logins:
                writer.close()

    run(scenario())
    assert MAX_DERIVATIONS == 4 and peak[0] == MAX_DERIVATIONS


# =============================================================================
# LOGIN SLOTS
# =============================================================================


def test_past_the_pending_cap_the_oldest_pending_connection_is_cut_and_never_a_proven_login():
    async def scenario():
        gate = asyncio.Event()

        async def hold(lane, engine):
            await gate.wait()

        async with stack(login_timeout=60, pre_proof_timeout=60, on_authorize=hold) as s:
            # a proven login, held in authorize: past its proof it holds no pending place
            proven = asyncio.ensure_future(node_login(s.port))
            await eventually(lambda: len(s.lane.logins) == 1)

            # every pending place held by connections that never send a startup
            held = [await asyncio.open_connection('127.0.0.1', s.port) for _ in range(MAX_PENDING_LOGINS)]
            await eventually(lambda: len(s.lane._pending) == MAX_PENDING_LOGINS)
            oldest = next(iter(s.lane._pending.values()))
            oldest_port = oldest.get_extra_info('peername')[1]

            # the 513th: the oldest pending connection is cut to admit it, and it proves its engine
            newest = asyncio.ensure_future(node_login(s.port))
            await eventually(lambda: len(s.lane.logins) == 2)
            assert oldest.transport.is_closing() and oldest not in s.lane._pending.values()
            [cut] = [reader for reader, writer in held if writer.get_extra_info('sockname')[1] == oldest_port]
            assert await read_to_end(cut) == b''
            assert len(s.lane._pending) == MAX_PENDING_LOGINS - 1

            # both proven logins complete: neither was ever a candidate for the cut
            gate.set()
            for _, writer, messages in await asyncio.gather(proven, newest):
                assert logged_in(messages)
                writer.close()
            for _, held_writer in held:
                held_writer.close()
            await eventually(lambda: len(s.lane._pending) == 0)

    run(scenario())


@pytest.mark.parametrize('sends', ['nothing', 'a startup but no password'])
def test_a_connection_that_does_not_prove_its_engine_in_time_is_cut(sends):
    async def scenario():
        async with stack(pre_proof_timeout=0.2) as s:
            reader, writer = await asyncio.open_connection('127.0.0.1', s.port)
            if sends != 'nothing':
                writer.write(startup({'user': LOGIN_USER, 'database': 'appdb'}))
                assert (await read_message(reader)) == (b'R', struct.pack('!i', 3))
            kind, body = await read_message(reader)
            assert kind == b'E'
            assert fields_of(body)['C'] == '08P01' and fields_of(body)['M'] == PRE_PROOF_CUT
            assert await read_to_end(reader) == b''
            assert len(s.lane._pending) == 0 and s.lane.peers == []
            writer.close()

    run(scenario())


def test_relaying_sessions_hold_no_engine_place():
    async def scenario():
        async with stack(login_timeout=30) as s:
            # as many sessions of one engine as it has places, all relaying
            sessions = await asyncio.gather(*(node_login(s.port) for _ in range(MAX_ENGINE_LOGINS)))
            assert all(logged_in(messages) for _, _, messages in sessions)
            assert s.lane.open_sessions() == 2 * MAX_ENGINE_LOGINS
            assert ENGINE not in s.lane._engine_gates

            # one more login of that engine goes straight through
            started = asyncio.get_running_loop().time()
            reader, writer, messages = await node_login(s.port)
            assert logged_in(messages)
            assert asyncio.get_running_loop().time() - started < 1
            for session_reader, session_writer, _ in sessions + [(reader, writer, messages)]:
                session_writer.write(b'ping')
                assert await asyncio.wait_for(session_reader.readexactly(4), 5) == b'ping'
                session_writer.close()

    run(scenario())


def test_the_33rd_login_in_progress_waits_for_a_place_and_another_engines_never_does():
    async def scenario():
        # each held login of ENGINE waits for its own release; the 33rd, once in, is not held
        releases = [asyncio.Event() for _ in range(MAX_ENGINE_LOGINS + 1)]
        releases[MAX_ENGINE_LOGINS].set()
        arrived: List[int] = []

        async def hold(lane, engine):
            if engine.engine_id == ENGINE:
                index = len(arrived)
                arrived.append(index)
                await releases[index].wait()

        tokens = {TOKEN: ENGINE, OTHER_TOKEN: OTHER_ENGINE}
        async with stack(login_timeout=30, tokens=tokens, on_authorize=hold) as s:
            # 32 logins of one engine in progress, each holding a place
            held = [asyncio.ensure_future(node_login(s.port)) for _ in range(MAX_ENGINE_LOGINS)]
            await eventually(lambda: len(arrived) == MAX_ENGINE_LOGINS)

            # the 33rd proves its engine, then waits for a place: no grant asked, not refused
            waiting = asyncio.ensure_future(node_login(s.port))
            await eventually(lambda: len(s.lane.peers) == MAX_ENGINE_LOGINS + 1)
            await asyncio.sleep(0.2)
            assert not waiting.done() and len(arrived) == MAX_ENGINE_LOGINS

            # another engine's login is never held up
            _, writer, messages = await node_login(s.port, token=OTHER_TOKEN)
            assert logged_in(messages)
            writer.close()

            # one of the 32 finishes its login (its session relays on): the 33rd takes its place
            releases[0].set()
            _, writer, messages = await asyncio.wait_for(waiting, 5)
            assert logged_in(messages) and len(arrived) == MAX_ENGINE_LOGINS + 1
            writer.close()

            for release in releases:
                release.set()
            for _, held_writer, held_messages in await asyncio.gather(*held):
                assert logged_in(held_messages)
                held_writer.close()

    run(scenario())


def test_a_login_whose_timeout_runs_out_waiting_for_a_place_is_told_53300():
    # two listeners on one lane: the engine's places are the lane's, the timeouts each terminator's
    async def scenario():
        gate = asyncio.Event()

        async def hold(lane, engine):
            await gate.wait()

        server = await FakePostgres().start()
        lane = FakeLane(server.port, on_authorize=hold)
        patient = PostgresTerminator(lane, login_timeout=30)
        hasty = PostgresTerminator(lane, login_timeout=0.5)
        patient_listener = await asyncio.start_server(patient.handle, '127.0.0.1', 0)
        hasty_listener = await asyncio.start_server(hasty.handle, '127.0.0.1', 0)
        try:
            patient_port = patient_listener.sockets[0].getsockname()[1]
            held = [asyncio.ensure_future(node_login(patient_port)) for _ in range(MAX_ENGINE_LOGINS)]
            await eventually(lambda: len(lane.logins) == MAX_ENGINE_LOGINS)

            _, writer, messages = await node_login(hasty_listener.sockets[0].getsockname()[1])
            assert error_of(messages) == {'S': 'FATAL', 'V': 'FATAL', 'C': BUSY_SQLSTATE, 'M': BUSY}
            assert len(lane.logins) == MAX_ENGINE_LOGINS
            writer.close()

            gate.set()
            for _, held_writer, held_messages in await asyncio.gather(*held):
                assert logged_in(held_messages)
                held_writer.close()
        finally:
            patient_listener.close()
            hasty_listener.close()
            server.close()

    run(scenario())


# =============================================================================
# SECRETS
# =============================================================================


def test_no_secret_outlives_the_login():
    async def scenario():
        async with stack(FakePostgres('cleartext')) as s:
            _, writer, messages = await node_login(s.port)
            assert logged_in(messages) and s.server.passwords == [UPSTREAM_PASSWORD]

            # the live session, relaying: neither secret is held by it
            gc.collect()
            sessions = [
                found
                for found in gc.get_objects()
                if isinstance(found, postgres._Session)
                and found.upstream is not None
                and found.upstream.port == s.server.port
            ]
            assert len(sessions) == 1
            session = sessions[0]
            assert session.secrets == [] and session.upstream.password == ''
            assert all(value not in (TOKEN, UPSTREAM_PASSWORD) for value in vars(session).values())

            # nor by the cancel map, whose entry still reaches the session
            assert [route.target.password for route in s.terminator._cancels.values()] == ['']
            reader, cancel = await asyncio.open_connection('127.0.0.1', s.port)
            cancel.write(struct.pack('!IIII', 16, CANCEL_REQUEST, *backend_key(messages)))
            assert await read_to_end(reader) == b''
            await eventually(lambda: s.server.cancels == [s.server.key])
            writer.close()

    run(scenario())


def test_the_token_and_the_password_appear_in_no_log_and_no_error(caplog):
    caplog.set_level(logging.DEBUG)
    wrong = 'wrong-' + TOKEN[::-1]
    shown: List[str] = []

    async def scenario():
        cases = [
            # a login that works, the password sent upstream in the clear
            (FakePostgres('cleartext'), {}, TOKEN),
            # an unknown token
            (FakePostgres(), {}, wrong),
            # a lane whose refusal (wrongly) quotes the token; authorize has not
            # returned, so the upstream password is not the terminator's to scrub yet
            (FakePostgres(), {'refusal': LoginRefused('not_held', f'no engine holds {TOKEN}')}, TOKEN),
            # a lane that fails with the token in the exception
            (FakePostgres(), {'refusal': RuntimeError(f'boom {TOKEN}')}, TOKEN),
            # a database whose refusal (wrongly) quotes the password, known by then
            (FakePostgres('refuse', refuse_text=f'bad password {UPSTREAM_PASSWORD}'), {}, TOKEN),
            # SCRAM, and a SCRAM refusal
            (FakePostgres('scram'), {}, TOKEN),
            (FakePostgres('scram', password='other'), {}, TOKEN),
        ]
        for server, options, token in cases:
            async with stack(server, **options) as s:
                _, writer, messages = await node_login(s.port, token=token)
                for kind, body in messages:
                    if kind == b'E':
                        shown.extend(fields_of(body).values())
                writer.close()
                await eventually(lambda: s.lane.open_sessions() == 0)

    run(scenario())
    assert any('[redacted]' in text for text in shown), 'the misbehaving lane case was scrubbed'
    records = [record.getMessage() + (record.exc_text or '') for record in caplog.records]
    assert any('boom' in text for text in records), 'the failing lane case was logged'
    for text in shown + records:
        assert TOKEN not in text
        assert wrong not in text
        assert UPSTREAM_PASSWORD not in text


# =============================================================================
# REAL: psycopg2 THROUGH THE TERMINATOR TO A REAL POSTGRES (opt-in)
# =============================================================================

REAL_DSN = os.environ.get('RR_TEST_PG_LOGIN_DSN', '')
#: Every database and role the live fixture creates: this, a random suffix of its own instance, and a role's part
REAL_PREFIX = 'rr_login_test_'
WRITE_USER = 'postgres/' + str(Label(CONTROL, 'db_postgres_1', ('write',)))
READ_USER = 'postgres/' + str(Label(CONTROL, 'db_postgres_1', ('read',)))
LONG_USER = 'postgres/' + str(Label(CONTROL, 'a' * 64, ('write', 'zzzzzzz')))


def admin_destination(admin: Dict[str, str]) -> Tuple[str, int]:
    """
    The one TCP server an admin DSN reaches, which the proxy dials too.

    The fixtures create their objects through libpq and the proxy dials the
    DSN's host itself, so only a DSN where both reach the same server is
    taken: one TCP host (127.0.0.1 when none is named) and one port.

    Args:
        admin: The admin DSN's parameters, as ``parse_dsn`` returns them.

    Returns:
        ``(host, port)``.

    Raises:
        ValueError: A form where libpq and the proxy could reach different
            servers: ``hostaddr`` (libpq dials it, the proxy dials the host),
            several hosts or ports, or a Unix socket.
    """
    if 'hostaddr' in admin or os.environ.get('PGHOSTADDR'):
        raise ValueError('RR_TEST_PG_LOGIN_DSN may not use hostaddr: libpq would dial it while the proxy dials host')
    host, port = admin.get('host', '127.0.0.1'), admin.get('port', '5432')
    if ',' in host or ',' in port:
        raise ValueError('RR_TEST_PG_LOGIN_DSN must name one host and one port')
    if host.startswith(('/', '@')):
        raise ValueError('RR_TEST_PG_LOGIN_DSN must name a TCP host, not a Unix socket')
    return host, int(port)


@pytest.mark.parametrize(
    'dsn, destination',
    [
        ('host=127.0.0.1 port=5455 user=postgres dbname=postgres', ('127.0.0.1', 5455)),
        ('host=::1 port=5455 user=postgres', ('::1', 5455)),
        ('user=postgres dbname=postgres', ('127.0.0.1', 5432)),
        ('hostaddr=10.1.2.3 port=5455 user=postgres', None),
        ('host=127.0.0.1 hostaddr=10.1.2.3 port=5455 user=postgres', None),
        ('host=127.0.0.1,10.1.2.3 port=5455 user=postgres', None),
        ('host=127.0.0.1 port=5455,5456 user=postgres', None),
        ('host=/var/run/postgresql user=postgres', None),
    ],
)
def test_the_live_fixtures_take_only_a_dsn_whose_server_the_proxy_dials_too(dsn, destination, monkeypatch):
    parse_dsn = pytest.importorskip('psycopg2.extensions').parse_dsn
    monkeypatch.delenv('PGHOSTADDR', raising=False)
    if destination is None:
        with pytest.raises(ValueError):
            admin_destination(parse_dsn(dsn))
    else:
        assert admin_destination(parse_dsn(dsn)) == destination


class RealLane(LoginLane):
    """The test's engine and grant answers, toward a real database: write labels log in as the writer, read as the reader."""

    def __init__(self, host: str, port: int, address, writer: str, reader: str, passwords: Dict[str, str]) -> None:
        super().__init__(None, None, allow_private=True, hosted=False)  # type: ignore[arg-type]
        self.host, self.port, self.address, self.passwords = host, port, address, passwords
        self.writer, self.reader = writer, reader

    async def engine_by_token(self, token, peer):
        if token != TOKEN:
            raise LoginRefused('unknown_engine', 'The calling engine is not one of this server')
        return EngineRef(ENGINE)

    async def authorize(self, protocol, user, database, engine):
        label = parse_label(user.partition('/')[2])
        role = self.writer if 'write' in label.scopes else self.reader
        grant = Grant(CONTROL_ID, label.account, 'postgres', f'postgres://{self.host}:{self.port}', secrets={})
        upstream = Upstream(
            protocol='postgres',
            host=self.host,
            port=self.port,
            addresses=(self.address,),
            user=role,
            password=self.passwords[role],
            database=database,
            tls=TlsPolicy.for_upstream(self.host, [self.address], 'prefer', False),
            engine_id=ENGINE,
            control_id=CONTROL_ID,
        )
        return grant, upstream


@pytest.fixture(scope='module')
def real():
    """
    A disposable database and two roles of this fixture instance's own, and a terminator in front of it on a ProxyCore.

    Every name carries a random suffix, so two runs against one server never
    meet, and each resource's undoing is registered the moment it exists: a
    setup that fails halfway undoes what it made, and nothing it did not make
    is ever dropped. A DSN whose server the proxy would not dial too
    (:func:`admin_destination`) fails before anything is created.
    """
    if not REAL_DSN:
        pytest.skip('RR_TEST_PG_LOGIN_DSN is not set (an admin DSN of a disposable Postgres)')
    psycopg2 = pytest.importorskip('psycopg2')
    from psycopg2 import sql
    from psycopg2.extensions import parse_dsn

    admin = parse_dsn(REAL_DSN)
    admin_db = admin.get('dbname', 'postgres')
    try:
        host, port = admin_destination(admin)
    except ValueError as error:
        pytest.fail(str(error), pytrace=False)
    suffix = secrets.token_hex(4)
    db, writer, reader = f'{REAL_PREFIX}{suffix}', f'{REAL_PREFIX}{suffix}_writer', f'{REAL_PREFIX}{suffix}_reader'
    assert db != 'rocketride'
    passwords = {writer: secrets.token_urlsafe(24), reader: secrets.token_urlsafe(24)}

    def admin_connect(dbname: str):
        conn = psycopg2.connect(**{**admin, 'dbname': dbname})
        conn.autocommit = True
        return conn

    def admin_execute(dbname: str, *statements) -> None:
        with contextlib.closing(admin_connect(dbname)) as conn, conn.cursor() as cur:
            for statement in statements:
                cur.execute(statement)

    with contextlib.ExitStack() as cleanup:
        # Step 1: the roles (SCRAM verifiers) and the database, each dropped
        # on the way out once it exists; the database first (FORCE ends only
        # sessions to this instance's own database), then the roles
        with contextlib.closing(admin_connect(admin_db)) as conn, conn.cursor() as cur:
            server_version = conn.server_version
            cur.execute("SET password_encryption = 'scram-sha-256'")
            for role, password in passwords.items():
                cur.execute(
                    sql.SQL('CREATE ROLE {} LOGIN PASSWORD {}').format(sql.Identifier(role), sql.Literal(password))
                )
                cleanup.callback(admin_execute, admin_db, sql.SQL('DROP ROLE {}').format(sql.Identifier(role)))
            cur.execute(sql.SQL('CREATE DATABASE {}').format(sql.Identifier(db)))
            cleanup.callback(
                admin_execute, admin_db, sql.SQL('DROP DATABASE {} WITH (FORCE)').format(sql.Identifier(db))
            )
        admin_execute(
            db,
            'CREATE TABLE items (id integer, name text)',
            sql.SQL('GRANT SELECT, INSERT ON items TO {}').format(sql.Identifier(writer)),
            sql.SQL('GRANT SELECT ON items TO {}').format(sql.Identifier(reader)),
        )

        # Step 2: the terminator on a proxy core, as the egress service runs it;
        # the core's stop (safe on a core that never started) closes its
        # listeners too, so it is registered before the core starts
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        infos.sort(key=lambda info: info[0] != socket.AF_INET)
        address = ipaddress.ip_address(infos[0][4][0])
        lane = RealLane(host, port, address, writer, reader, passwords)
        core = ProxyCore(workers=4, name='pg-login-test')
        cleanup.callback(core.stop)
        core.start()
        terminator = PostgresTerminator(lane)
        listener = core.add_tcp_listener('postgres', terminator.handle, '127.0.0.1')
        yield SimpleNamespace(
            port=listener.port,
            psycopg2=psycopg2,
            terminator=terminator,
            db=db,
            writer=writer,
            reader=reader,
            server_version=server_version,
        )


def node_connect(real, user: str = WRITE_USER, token: str = TOKEN):
    """psycopg2 as a node uses it: the login user, the token as its password, sslmode prefer (answered N)."""
    return real.psycopg2.connect(
        host='127.0.0.1',
        port=real.port,
        user=user,
        password=token,
        dbname=real.db,
        sslmode='prefer',
        connect_timeout=10,
        application_name='rr-login-test',
    )


def test_real_select(real):
    with contextlib.closing(node_connect(real)) as conn, conn.cursor() as cur:
        cur.execute('SELECT 1, current_user, current_database(), %s', ('through the lane',))
        assert cur.fetchone() == (1, real.writer, real.db, 'through the lane')


def test_real_scram_upstream(real):
    # system_user (PostgreSQL 16 and newer) names the method the database
    # authenticated the session with; an older server still logs the role in
    with contextlib.closing(node_connect(real)) as conn, conn.cursor() as cur:
        cur.execute('SELECT current_user')
        assert cur.fetchone()[0] == real.writer
        if real.server_version >= 160000:
            cur.execute('SELECT system_user')
            assert cur.fetchone()[0] == f'scram-sha-256:{real.writer}'


def test_real_120_character_login_user(real):
    assert len(LONG_USER) == 120
    with contextlib.closing(node_connect(real, LONG_USER)) as conn, conn.cursor() as cur:
        cur.execute('SELECT current_user')
        assert cur.fetchone()[0] == real.writer


def test_real_copy_from_stdin_and_to_stdout(real):
    rows = ''.join(f'{i},row {i}\n' for i in range(5000))
    with contextlib.closing(node_connect(real)) as conn, conn.cursor() as cur:
        cur.execute('CREATE TEMP TABLE copied (id integer, name text)')
        cur.copy_expert('COPY copied (id, name) FROM STDIN WITH (FORMAT csv)', io.StringIO(rows))
        out = io.StringIO()
        cur.copy_expert('COPY (SELECT id, name FROM copied ORDER BY id) TO STDOUT WITH (FORMAT csv)', out)
        assert out.getvalue() == rows


def test_real_listen_notify_across_two_connections(real):
    with contextlib.closing(node_connect(real)) as listener, contextlib.closing(node_connect(real)) as talker:
        listener.autocommit = talker.autocommit = True
        listener.cursor().execute('LISTEN rr_login_channel')
        talker.cursor().execute("NOTIFY rr_login_channel, 'hello through the lane'")
        deadline = time.monotonic() + 10
        while not listener.notifies and time.monotonic() < deadline:
            listener.poll()
            time.sleep(0.05)
        assert [(n.channel, n.payload) for n in listener.notifies] == [('rr_login_channel', 'hello through the lane')]


def test_real_read_tier_is_refused_a_write_by_the_database(real):
    with contextlib.closing(node_connect(real, READ_USER)) as conn, conn.cursor() as cur:
        cur.execute('SELECT current_user, count(*) FROM items')
        assert cur.fetchone()[0] == real.reader
        with pytest.raises(real.psycopg2.errors.InsufficientPrivilege):
            cur.execute("INSERT INTO items VALUES (1, 'refused')")
    with contextlib.closing(node_connect(real)) as conn, conn.cursor() as cur:
        cur.execute("INSERT INTO items VALUES (1, 'allowed')")
        conn.commit()


#: The cancel test's driver, run in a child process: psycopg2's cancel() holds the GIL
#: while libpq waits for the cancel connection to close, so a terminator in the same
#: process could never answer it (in production the proxy is the server's process)
_CANCEL_CHILD = """
import json, sys, threading, time
import psycopg2, psycopg2.errors
port, user, token, dbname = sys.argv[1:5]
conn = psycopg2.connect(host='127.0.0.1', port=int(port), user=user, password=token, dbname=dbname,
                        sslmode='prefer', connect_timeout=10)
timer = threading.Timer(0.5, conn.cancel)
timer.start()
started = time.monotonic()
try:
    conn.cursor().execute('SELECT pg_sleep(20)')
    outcome = 'finished'
except psycopg2.errors.QueryCanceled:
    outcome = 'canceled'
timer.cancel()
conn.close()
print(json.dumps({'outcome': outcome, 'seconds': time.monotonic() - started}))
"""


def test_real_cancel_reaches_the_running_query(real):
    result = subprocess.run(
        [sys.executable, '-c', _CANCEL_CHILD, str(real.port), WRITE_USER, TOKEN, real.db],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    outcome = json.loads(result.stdout.strip().splitlines()[-1])
    assert outcome['outcome'] == 'canceled'
    assert outcome['seconds'] < 10


def test_real_missing_database_is_3d000_with_the_fixed_message(real):
    # Postgres checks the database after SCRAM's AuthenticationOk; psycopg2 shows no
    # SQLSTATE for a failed connect, so the node here speaks the protocol itself
    async def scenario():
        _, writer, messages = await node_login(real.port, user=WRITE_USER, database=f'{real.db}_missing')
        writer.close()
        return messages

    messages = asyncio.run(scenario())
    assert messages[0] == (b'R', struct.pack('!i', 0))
    assert error_of(messages) == {'S': 'FATAL', 'V': 'FATAL', 'C': '3D000', 'M': login_failed_text('3D000')}


def test_real_wrong_token_is_refused(real):
    with pytest.raises(real.psycopg2.OperationalError) as caught:
        node_connect(real, token='not-the-token')
    assert 'The calling engine is not one of this server' in str(caught.value)
    assert 'not-the-token' not in str(caught.value)


def test_a_login_cut_from_the_pending_pool_while_proving_goes_no_further():
    """The pending pool cut it (a flood evicted it) while its token was checked: no grant read, no database logged in to."""

    class EvictingLane(FakeLane):
        def __init__(self, port):
            super().__init__(port)
            self.writers = []

        def pending_login(self, writer):
            self.writers.append(writer)
            return super().pending_login(writer)

        async def engine_by_token(self, token, peer):
            engine = await super().engine_by_token(token, peer)
            # The flood's eviction lands while the proof is in flight
            self.writers[-1].transport.abort()
            return engine

    async def scenario():
        db = await FakePostgres().start()
        lane = EvictingLane(db.port)
        terminator = PostgresTerminator(lane, login_timeout=5)
        listener = await asyncio.start_server(terminator.handle, '127.0.0.1', 0)
        port = listener.sockets[0].getsockname()[1]
        try:
            _, writer, messages = await node_login(port)
            assert messages[-1][0] == b'EOF' and lane.logins == [] and db.startups == []
            writer.close()
        finally:
            listener.close()
            db.close()

    run(scenario())


# ==== A host list (R121 store_postgres item 10: libpq's host list and target_session_attrs) ====

#: What a PostgreSQL 14+ primary and standby report at startup
PRIMARY = {'in_hot_standby': 'off', 'default_transaction_read_only': 'off'}
STANDBY = {'in_hot_standby': 'on', 'default_transaction_read_only': 'off'}


@contextlib.contextmanager
def _dead_port():
    """A port nothing listens on, held bound (never listening) until the block ends, so no listener can take it."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as held:
        if hasattr(socket, 'SO_EXCLUSIVEADDRUSE'):
            # Windows lets a socket that asks for SO_REUSEADDR bind a port another holds; this one refuses that
            held.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        held.bind(('127.0.0.1', 0))
        yield held.getsockname()[1]


def test_a_host_that_does_not_answer_is_skipped_and_the_next_logs_in():
    async def scenario():
        second = await FakePostgres(key=(2, 2)).start()
        try:
            async with stack(FakePostgres(), alternates=(second.port,)) as s:
                # The first host the lane names is the stack's own server: stop it, so it does not answer
                s.server.close()
                with _dead_port() as dead:
                    s.lane.port = dead
                    _, writer, messages = await node_login(s.port)
                    assert logged_in(messages)
                    assert second.startups and not s.server.startups
                    writer.close()
        finally:
            second.close()

    run(scenario())


@pytest.mark.parametrize('first_answers', [{}, {'SHOW transaction_read_only': 'on'}], ids=['reported', 'asked'])
def test_read_write_closes_a_standby_and_logs_in_on_the_primary(first_answers):
    async def scenario():
        first_status = {} if first_answers else STANDBY
        second_status = {} if first_answers else PRIMARY
        second_answers = {'SHOW transaction_read_only': 'off'} if first_answers else {}
        second = await FakePostgres(key=(2, 2), status=second_status, answers=second_answers).start()
        try:
            first = FakePostgres(key=(1, 1), status=first_status, answers=first_answers)
            async with stack(first, alternates=(second.port,), attrs='read-write') as s:
                _, writer, messages = await node_login(s.port)
                assert logged_in(messages)
                # Both were logged in to; only the primary's session is the node's, its cancels routed there
                assert s.server.startups and second.startups
                assert s.terminator.open_cancels() == 1
                route = next(iter(s.terminator._cancels.values()))
                assert route.target.port == second.port
                if first_answers:
                    assert s.server.queries == ['SHOW transaction_read_only']
                    assert second.queries == ['SHOW transaction_read_only']
                # The node got nothing of the standby's session: one AuthenticationOk, one ReadyForQuery
                assert [kind for kind, _ in messages].count(b'R') == 1
                assert [kind for kind, _ in messages].count(b'Z') == 1
                writer.close()
        finally:
            second.close()

    run(scenario())


def test_a_server_that_refuses_the_kind_of_server_query_is_reported_by_its_sqlstate_and_the_walk_goes_on():
    # libpq's '"SHOW transaction_read_only" failed': the next host is tried, and the refusal is what
    # the node is told when no host suits, never a mismatch that loses the database's SQLSTATE
    async def scenario():
        async with stack(FakePostgres(query_refusal='42501'), attrs='read-write') as s:
            _, writer, messages = await node_login(s.port)
            assert error_of(messages)['C'] == '42501'
            assert error_of(messages)['M'] == login_failed_text('42501')
            assert s.server.queries == ['SHOW transaction_read_only']
            writer.close()

        # A host list: the refusing host is passed over and the next, a primary, logs in
        second = await FakePostgres(key=(2, 2), answers={'SHOW transaction_read_only': 'off'}).start()
        try:
            first = FakePostgres(key=(1, 1), query_refusal='42501')
            async with stack(first, alternates=(second.port,), attrs='read-write') as s:
                _, writer, messages = await node_login(s.port)
                assert logged_in(messages)
                assert s.server.queries == ['SHOW transaction_read_only']
                assert second.queries == ['SHOW transaction_read_only']
                writer.close()
        finally:
            second.close()

    run(scenario())


def test_a_host_list_every_host_of_which_refuses_the_session_is_told_that_refusal_not_that_none_answers():
    # 3D000 sends the walk on (no such database on that host), but a host that answered and refused is
    # what the node is told when no later host logs in: its SQLSTATE and the fixed words, never 28000
    refusal = full_refusal('3D000', 'database "appdb" does not exist')

    async def scenario():
        second = await FakePostgres('refuse', refusal=refusal).start()
        try:
            async with stack(FakePostgres('refuse', refusal=refusal), alternates=(second.port,)) as s:
                _, writer, messages = await node_login(s.port)
                assert error_of(messages) == {'S': 'FATAL', 'V': 'FATAL', 'C': '3D000', 'M': login_failed_text('3D000')}
                assert s.server.startups and second.startups
                writer.close()
        finally:
            second.close()

    run(scenario())


def test_a_host_lists_other_hosts_and_their_password_are_kept_by_neither_the_session_nor_its_cancel_route():
    async def scenario():
        second = await FakePostgres(key=(2, 2)).start()
        try:
            async with stack(FakePostgres(), alternates=(second.port,)) as s:
                _, writer, messages = await node_login(s.port)
                assert logged_in(messages) and s.server.startups and not second.startups
                # The cancel route holds the host logged in on, alone: no alternate's record, no password
                route = next(iter(s.terminator._cancels.values()))
                assert (route.target.port, route.target.alternates, route.target.password) == (s.server.port, (), '')
                gc.collect()
                sessions = [
                    found
                    for found in gc.get_objects()
                    if isinstance(found, postgres._Session)
                    and found.upstream is not None
                    and found.upstream.port == s.server.port
                ]
                assert len(sessions) == 1 and sessions[0].upstream.alternates == ()
                writer.close()
        finally:
            second.close()

    run(scenario())


def test_the_databases_messages_before_ready_for_query_are_held_within_a_bound(monkeypatch):
    # Held back from the node until a server is chosen: a database that floods them is refused, never held without end.
    # The fake's own startup comes to 87 bytes with headers (two ParameterStatus, BackendKeyData, ReadyForQuery);
    # the flood's ParameterStatus adds 112, so the cap sits between the two
    monkeypatch.setattr(postgres, 'MAX_LOGIN_HELD', 128)

    async def scenario():
        # The control: the same cap holds a startup with no flood, and the login goes through
        async with stack(FakePostgres()) as s:
            _, writer, messages = await node_login(s.port)
            assert logged_in(messages)
            writer.close()

        async with stack(FakePostgres(status={'flood': 'x' * 100})) as s:
            _, writer, messages = await node_login(s.port)
            assert not logged_in(messages)
            assert error_of(messages)['C'] == '08P01'
            assert error_of(messages)['M'] == 'the database sent too much before ReadyForQuery'
            writer.close()

    run(scenario())


def test_a_login_the_first_host_refuses_ends_the_try_as_libpq_does():
    async def scenario():
        second = await FakePostgres().start()
        try:
            async with stack(FakePostgres('refuse'), alternates=(second.port,)) as s:
                _, writer, messages = await node_login(s.port)
                assert error_of(messages)['C'] == '28P01'
                assert second.startups == []
                writer.close()
        finally:
            second.close()

    run(scenario())


@pytest.mark.parametrize('standby_second', [True, False], ids=['a standby answers', 'none does'])
def test_prefer_standby_takes_a_standby_else_any(standby_second):
    async def scenario():
        second = await FakePostgres(key=(2, 2), status=STANDBY if standby_second else PRIMARY).start()
        try:
            async with stack(
                FakePostgres(key=(1, 1), status=PRIMARY), alternates=(second.port,), attrs='prefer-standby'
            ) as s:
                _, writer, messages = await node_login(s.port)
                assert logged_in(messages)
                assert s.terminator.open_cancels() == 1
                # A standby when one answers; else, on the second pass, the first host
                route = next(iter(s.terminator._cancels.values()))
                assert route.target.port == (second.port if standby_second else s.server.port)
                writer.close()
        finally:
            second.close()

    run(scenario())


class _RefusesFirst(FakePostgres):
    """A database whose first login it refuses with ``first`` (57P03: still starting up); every later one it takes."""

    def __init__(self, first: str, **kwargs) -> None:
        super().__init__(**kwargs)
        self.first = first

    async def _authenticate(self, reader, writer) -> bool:
        if len(self.startups) == 1:
            writer.write(error_from(full_refusal(self.first, 'the database system is starting up')))
            return False
        return await super()._authenticate(reader, writer)


@pytest.mark.parametrize('first', ['57P03', '28P01'], ids=['starting up', 'a refused password'])
def test_prefer_standby_on_one_host_tries_it_again_for_any_server_after_a_failure_that_moves_on(first):
    # One host (or one of a list resolved): libpq's second pass tries it for any server after the
    # standby pass found none. A failure that moves a walk on (57P03) is no answer yet; a refused
    # login (class 28) still ends the try at once
    async def scenario():
        async with stack(_RefusesFirst(first, status=PRIMARY), attrs='prefer-standby') as s:
            _, writer, messages = await node_login(s.port)
            if first == '57P03':
                assert logged_in(messages) and len(s.server.startups) == 2
            else:
                assert error_of(messages)['C'] == '28P01' and len(s.server.startups) == 1
            writer.close()

    run(scenario())


def _black_hole_dials(monkeypatch, *ports):
    """The lane's dials to these ports never answer (a host whose packets are dropped); every dial is recorded."""
    from ai.egress.login import lane as lane_module

    real_open = asyncio.open_connection
    dialled: List[int] = []

    async def open_connection(host, port, *args, **kwargs):
        dialled.append(port)
        if port in ports:
            await asyncio.sleep(3600)
        return await real_open(host, port, *args, **kwargs)

    monkeypatch.setattr(lane_module.asyncio, 'open_connection', open_connection)
    return dialled


async def _stalling_server() -> Tuple[Any, int]:
    """A server that accepts and then never says a word: a host that stalls after its TCP connect."""

    async def stall(reader, writer):
        try:
            await reader.read()
        except (ConnectionError, OSError):
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(stall, '127.0.0.1', 0)
    return server, server.sockets[0].getsockname()[1]


def test_prefer_standby_does_not_wait_on_a_dead_host_again_in_its_second_pass(monkeypatch):
    # E12: [dead, primary]: the first pass spends the dead host's bound, the primary is no standby; the second
    # pass goes straight to the primary. Waiting on the dead host again would spend what is left of the budget
    async def scenario():
        primary = await FakePostgres(key=(2, 2), status=PRIMARY).start()
        # Held until the test ends: none of the stack's listeners can take the port the lane's dials black-hole
        with _dead_port() as dead:
            dialled = _black_hole_dials(monkeypatch, dead)
            try:
                async with stack(alternates=(primary.port,), attrs='prefer-standby', login_timeout=1.8) as s:
                    s.server.close()
                    s.lane.port = dead
                    s.lane._connect_timeout = 1.0
                    _, writer, messages = await node_login(s.port)
                    assert logged_in(messages)
                    # The dead host dialled once, the primary once per pass
                    dials = [port for port in dialled if port in (dead, primary.port)]
                    assert dials == [dead, primary.port, primary.port]
                    writer.close()
            finally:
                primary.close()

    run(scenario())


def test_a_host_that_accepts_then_stalls_is_given_up_on_at_its_own_bound_and_the_next_logs_in():
    # E12: a host that takes the TCP connection and never answers the SSLRequest holds the login for the
    # host's own bound (libpq's per-host connect_timeout), never the whole login budget
    async def scenario():
        stalled, stalled_port = await _stalling_server()
        second = await FakePostgres(key=(2, 2)).start()
        try:
            async with stack(alternates=(second.port,), tls=unverified('prefer'), login_timeout=30.0) as s:
                s.server.close()
                s.lane.port = stalled_port
                s.lane._connect_timeout = 0.3
                started = asyncio.get_running_loop().time()
                _, writer, messages = await node_login(s.port)
                assert logged_in(messages) and second.startups
                assert asyncio.get_running_loop().time() - started < 5
                writer.close()
        finally:
            stalled.close()
            second.close()

    run(scenario())


def test_one_host_that_stalls_is_refused_at_its_own_bound_naming_the_host():
    async def scenario():
        stalled, stalled_port = await _stalling_server()
        try:
            async with stack(login_timeout=30.0) as s:
                s.server.close()
                s.lane.port = stalled_port
                s.lane._connect_timeout = 0.3
                started = asyncio.get_running_loop().time()
                _, writer, messages = await node_login(s.port)
                assert error_of(messages)['C'] == '28000'
                assert (
                    error_of(messages)['M']
                    == f'The database at localhost:{stalled_port} did not finish the login in time'
                )
                assert asyncio.get_running_loop().time() - started < 5
                writer.close()
        finally:
            stalled.close()

    run(scenario())


def test_a_stalled_host_is_one_a_host_list_moves_past_and_a_dead_one_in_a_later_pass_is_skipped():
    assert postgres.try_next_host(LoginRefused('upstream_timeout', 'x'))
    assert postgres._host_gone(LoginRefused('upstream_timeout', 'x'))
    assert postgres._host_gone(LoginRefused('upstream_unreachable', 'x'))
    # A TLS failure or a database's error is no proof the host is gone: a later pass tries it again
    assert not postgres._host_gone(LoginRefused('tls_failed', 'x'))
    assert not postgres._host_gone(OSError('reset'))


def test_no_host_of_the_kind_asked_for_refuses_the_login():
    async def scenario():
        second = await FakePostgres(status=STANDBY).start()
        try:
            async with stack(FakePostgres(status=STANDBY), alternates=(second.port,), attrs='primary') as s:
                _, writer, messages = await node_login(s.port)
                assert not logged_in(messages) and error_of(messages)
                assert 'primary' in error_of(messages)['M']
                writer.close()
        finally:
            second.close()

    run(scenario())
