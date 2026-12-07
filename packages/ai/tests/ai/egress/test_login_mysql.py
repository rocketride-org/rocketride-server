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
Tests for ai.egress.login.mysql: the MySQL terminator of the login lane, over real sockets.

The node is PyMySQL (on a worker thread, it blocks) or a raw client written
here; the database is an asyncio stand-in that speaks the server's half of the
login (native, caching_sha2 fast and full, over TLS and over RSA, an auth
switch) and answers a few commands. The lane is a LoginLane whose engine check
and grant are stand-ins (the real ones need identity and the keyring); its
open(), track(), close_engine() and close_control() are the real ones.

The opt-in tests at the end drive PyMySQL through the terminator to a real
MySQL when RR_TEST_MYSQL_LOGIN_DSN names one (``mysql://root:root@127.0.0.1:3306``).
They work only in databases and accounts they create under names of their own
(``rr_login_test_<hex>``, fresh per run), and drop only those after.
"""

from __future__ import annotations

import asyncio
import datetime
import gc
import hashlib
import ipaddress
import logging
import os
import re
import secrets
import socket
import ssl
import struct
import warnings
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from typing import Any, AsyncIterator, Callable, Dict, List, Optional, Tuple
from urllib.parse import unquote, urlsplit

import pytest

from ai.egress.identity import EngineRef, Grant
from ai.egress.label import Label
from ai.egress.login import mysql as terminator_module
from ai.egress.login.lane import (
    MAX_ENGINE_LOGINS,
    MAX_PENDING_LOGINS,
    LoginLane,
    LoginRefused,
    TlsPolicy,
    Upstream,
)
from ai.egress.login.mysql import PROXY_CAPS, UPSTREAM_REFUSED, UTF8_ONLY, MySqlTerminator, scramble_check

try:
    import pymysql
    from pymysql.constants import CLIENT as PYMYSQL_CLIENT
except ImportError:  # pragma: no cover - the engine ships PyMySQL
    pymysql = None
    PYMYSQL_CLIENT = None

try:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    HAVE_CRYPTOGRAPHY = True
except ImportError:  # pragma: no cover - the engine ships cryptography
    HAVE_CRYPTOGRAPHY = False

needs_pymysql = pytest.mark.skipif(pymysql is None, reason='PyMySQL is not installed')
needs_cryptography = pytest.mark.skipif(not HAVE_CRYPTOGRAPHY, reason='cryptography is not installed')

# =============================================================================
# CONSTANTS
# =============================================================================

TOKEN = 'per-launch-token-5d1c0e7b9a'
DIGEST = hashlib.sha256(TOKEN.encode()).digest()
ENGINE_ID = 'engine-1'
OTHER_TOKEN = 'per-launch-token-of-engine-2'
OTHER_ENGINE_ID = 'engine-2'
CONTROL = '0123456789abcdef0123456789abcdef'
CONTROL_ID = f'=control/{CONTROL}'
LOGIN_USER = 'mysql/' + str(Label(CONTROL, 'db_node', ('write',)))
DB_USER = 'real_db_user'
DB_PASSWORD = 'real-db-password-7f3a'
DATABASE = 'appdb'
SERVER_STATUS = 0x0202  # autocommit, no backslash escapes

VERSIONS = {'mysql': '8.0.40-rocketride-login', 'mariadb': '5.5.5-10.6.0-MariaDB-rocketride-login'}

CACHING_SHA2 = 'caching_sha2_password'
NATIVE = 'mysql_native_password'

# The protocol's capability bits, written out here rather than imported, so the
# tests check the module's numbers
LONG_PASSWORD = 0x1
LONG_FLAG = 0x4
CONNECT_WITH_DB = 0x8
COMPRESS = 0x20
LOCAL_FILES = 0x80
PROTOCOL_41 = 0x200
INTERACTIVE = 0x400
SSL_FLAG = 0x800
TRANSACTIONS = 0x2000
SECURE_CONNECTION = 0x8000
MULTI_STATEMENTS = 0x10000
MULTI_RESULTS = 0x20000
PLUGIN_AUTH = 0x80000
CONNECT_ATTRS = 0x100000
LENENC_AUTH = 0x200000
SESSION_TRACK = 0x800000
DEPRECATE_EOF = 0x1000000
ZSTD = 0x4000000

#: What a MySQL 8 server offers: every bit below 2^27
SERVER_CAPS = 0x07FFFFFF

#: What PyMySQL sends with a database, as the raw client sends it
NODE_FLAGS = (
    LONG_PASSWORD
    | LONG_FLAG
    | CONNECT_WITH_DB
    | PROTOCOL_41
    | TRANSACTIONS
    | SECURE_CONNECTION
    | MULTI_RESULTS
    | PLUGIN_AUTH
    | CONNECT_ATTRS
    | LENENC_AUTH
)


def test_the_proxy_caps_are_the_designs_list():
    assert PROXY_CAPS == (
        LONG_PASSWORD
        | 0x2  # FOUND_ROWS
        | LONG_FLAG
        | CONNECT_WITH_DB
        | PROTOCOL_41
        | TRANSACTIONS
        | SECURE_CONNECTION
        | MULTI_STATEMENTS
        | MULTI_RESULTS
        | 0x40000  # PS_MULTI_RESULTS
        | PLUGIN_AUTH
        | CONNECT_ATTRS
        | LENENC_AUTH
        | DEPRECATE_EOF
    )
    assert not PROXY_CAPS & (SSL_FLAG | COMPRESS | ZSTD | LOCAL_FILES | SESSION_TRACK)
    assert SERVER_CAPS & COMPRESS and SERVER_CAPS & ZSTD  # the stand-in database offers both


# =============================================================================
# WIRE HELPERS (the protocol written independently of the module)
# =============================================================================


async def read_packet(reader: asyncio.StreamReader) -> Tuple[int, bytes]:
    payload = b''
    while True:
        head = await reader.readexactly(4)
        length = int.from_bytes(head[:3], 'little')
        payload += await reader.readexactly(length)
        if length < 0xFFFFFF:
            return head[3], payload


def frame(seq: int, payload: bytes) -> bytes:
    out = b''
    while True:
        part, payload = payload[:0xFFFFFF], payload[0xFFFFFF:]
        out += len(part).to_bytes(3, 'little') + bytes([seq & 0xFF]) + part
        seq += 1
        if len(part) < 0xFFFFFF:
            return out


def lenenc(value: int) -> bytes:
    if value < 251:
        return bytes([value])
    if value < 1 << 16:
        return b'\xfc' + value.to_bytes(2, 'little')
    if value < 1 << 24:
        return b'\xfd' + value.to_bytes(3, 'little')
    return b'\xfe' + value.to_bytes(8, 'little')


def lenenc_str(value: bytes) -> bytes:
    return lenenc(len(value)) + value


def read_lenenc(data: bytes, pos: int) -> Tuple[int, int]:
    first = data[pos]
    if first < 251:
        return first, pos + 1
    width = {0xFC: 2, 0xFD: 3, 0xFE: 8}[first]
    return int.from_bytes(data[pos + 1 : pos + 1 + width], 'little'), pos + 1 + width


def xor(left: bytes, right: bytes) -> bytes:
    return bytes(a ^ b for a, b in zip(left, right))


def sha2_scramble(password: bytes, nonce: bytes) -> bytes:
    stage1 = hashlib.sha256(password).digest()
    return xor(stage1, hashlib.sha256(hashlib.sha256(stage1).digest() + nonce).digest())


def native_scramble(password: bytes, nonce: bytes) -> bytes:
    stage1 = hashlib.sha1(password).digest()
    return xor(stage1, hashlib.sha1(nonce + hashlib.sha1(stage1).digest()).digest())


def server_nonce() -> bytes:
    return bytes(byte % 126 + 1 for byte in secrets.token_bytes(20))


def ok_packet(status: int) -> bytes:
    return b'\x00\x00\x00' + struct.pack('<HH', status, 0)


def err_packet(errno: int, sqlstate: Optional[str], message: str) -> bytes:
    # a server that knows nothing of the client yet sends no '#<state>'
    marker = b'' if sqlstate is None else b'#' + sqlstate.encode()
    return b'\xff' + struct.pack('<H', errno) + marker + message.encode()


def parse_err(payload: bytes) -> Tuple[int, str, str]:
    assert payload[:1] == b'\xff' and payload[3:4] == b'#', payload
    return struct.unpack_from('<H', payload, 1)[0], payload[4:9].decode(), payload[9:].decode()


def greeting_packet(version: str, caps: int, nonce: bytes, plugin: str) -> bytes:
    return (
        b'\x0a'
        + version.encode()
        + b'\0'
        + struct.pack('<I', 7)
        + nonce[:8]
        + b'\0'
        + struct.pack('<HBHHB', caps & 0xFFFF, 255, 2, caps >> 16, len(nonce) + 1)
        + bytes(10)
        + nonce[8:]
        + b'\0'
        + plugin.encode()
        + b'\0'
    )


def parse_greeting(payload: bytes) -> Dict[str, Any]:
    assert payload[0] == 10
    end = payload.index(b'\0', 1)
    version = payload[1:end].decode()
    pos = end + 1
    connection_id = struct.unpack_from('<I', payload, pos)[0]
    pos += 4
    nonce = payload[pos : pos + 8]
    pos += 9
    low, collation, status, high, data_length = struct.unpack_from('<HBHHB', payload, pos)
    pos += 8 + 10
    part2 = payload[pos : pos + max(13, data_length - 8)]
    pos += len(part2)
    plugin = payload[pos : payload.index(b'\0', pos)].decode()
    assert part2.endswith(b'\0')
    return {
        'version': version,
        'connection_id': connection_id,
        'caps': low | high << 16,
        'collation': collation,
        'status': status,
        'nonce': nonce + part2[:-1],
        'plugin': plugin,
    }


def handshake_response(
    *,
    flags: int = NODE_FLAGS,
    user: str = LOGIN_USER,
    auth: bytes = b'',
    database: str = DATABASE,
    plugin: str = CACHING_SHA2,
    attrs: Optional[Dict[str, str]] = None,
    max_packet: int = 1 << 24,
    collation: int = 45,
) -> bytes:
    out = struct.pack('<IIB', flags, max_packet, collation) + bytes(23) + user.encode() + b'\0'
    out += lenenc_str(auth) if flags & LENENC_AUTH else bytes([len(auth)]) + auth
    if flags & CONNECT_WITH_DB:
        out += database.encode() + b'\0'
    if flags & PLUGIN_AUTH:
        out += plugin.encode() + b'\0'
    if flags & CONNECT_ATTRS:
        block = b''.join(lenenc_str(k.encode()) + lenenc_str(v.encode()) for k, v in (attrs or {}).items())
        out += lenenc_str(block)
    return out


def parse_response(payload: bytes) -> Dict[str, Any]:
    flags, max_packet, collation = struct.unpack_from('<IIB', payload)
    pos = 32
    end = payload.index(b'\0', pos)
    user = payload[pos:end].decode()
    pos = end + 1
    if flags & LENENC_AUTH:
        length, pos = read_lenenc(payload, pos)
    else:
        length, pos = payload[pos], pos + 1
    auth = payload[pos : pos + length]
    pos += length
    database = None
    if flags & CONNECT_WITH_DB:
        end = payload.index(b'\0', pos)
        database = payload[pos:end].decode()
        pos = end + 1
    plugin = None
    if flags & PLUGIN_AUTH:
        end = payload.index(b'\0', pos)
        plugin = payload[pos:end].decode()
        pos = end + 1
    attrs: Dict[str, str] = {}
    if flags & CONNECT_ATTRS:
        length, pos = read_lenenc(payload, pos)
        block, at = payload[pos : pos + length], 0
        while at < len(block):
            key_length, at = read_lenenc(block, at)
            key = block[at : at + key_length].decode()
            at += key_length
            value_length, at = read_lenenc(block, at)
            attrs[key] = block[at : at + value_length].decode()
            at += value_length
    return {
        'flags': flags,
        'max_packet': max_packet,
        'collation': collation,
        'user': user,
        'auth': auth,
        'database': database,
        'plugin': plugin,
        'attrs': attrs,
    }


def result_set(value: bytes, status: int) -> bytes:
    column = (
        lenenc_str(b'def')
        + lenenc_str(b'')
        + lenenc_str(b'')
        + lenenc_str(b'')
        + lenenc_str(b'v')
        + lenenc_str(b'v')
        + b'\x0c'
        + struct.pack('<HIBHB', 45, min(len(value), 0xFFFFFFFF), 0xFD, 0, 0)
        + b'\0\0'
    )
    eof = b'\xfe' + struct.pack('<HH', 0, status)
    return frame(1, lenenc(1)) + frame(2, column) + frame(3, eof) + frame(4, lenenc_str(value)) + frame(5, eof)


# =============================================================================
# THE STAND-IN DATABASE
# =============================================================================


class Wire:
    """
    The stand-in server's stream, plain or TLS over memory BIOs.

    An asyncio server reads eagerly: the client's ClientHello, sent right
    after its SSLRequest, can already sit in the StreamReader's buffer when the
    server would call start_tls, and the handshake would never see it. Feeding
    an SSLObject from the reader takes those bytes too. (A real MySQL server
    reads exactly; the terminator's own start_tls is the client's side, where
    the server sends nothing until it has the ClientHello.)
    """

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.reader = reader
        self.writer = writer
        self.tls: Optional[ssl.SSLObject] = None
        self._incoming = ssl.MemoryBIO()
        self._outgoing = ssl.MemoryBIO()
        self._plain = bytearray()

    async def start_tls(self, context: ssl.SSLContext) -> None:
        self.tls = context.wrap_bio(self._incoming, self._outgoing, server_side=True)
        while True:
            try:
                self.tls.do_handshake()
                await self._flush()
                return
            except ssl.SSLWantReadError:
                await self._flush()
                await self._feed()

    async def readexactly(self, count: int) -> bytes:
        if self.tls is None:
            return await self.reader.readexactly(count)
        while len(self._plain) < count:
            try:
                chunk = self.tls.read(65536)
            except ssl.SSLWantReadError:
                await self._flush()
                await self._feed()
                continue
            except ssl.SSLZeroReturnError:
                chunk = b''
            if not chunk:
                # the peer's close_notify: read() gives b'' from here on
                raise asyncio.IncompleteReadError(bytes(self._plain), count)
            self._plain += chunk
        out = bytes(self._plain[:count])
        del self._plain[:count]
        return out

    def write(self, data: bytes) -> None:
        if self.tls is None:
            self.writer.write(data)
        else:
            self.tls.write(data)
            self.writer.write(self._outgoing.read())

    async def drain(self) -> None:
        await self.writer.drain()

    async def _feed(self) -> None:
        data = await self.reader.read(65536)
        if not data:
            raise asyncio.IncompleteReadError(bytes(self._plain), None)
        self._incoming.write(data)

    async def _flush(self) -> None:
        data = self._outgoing.read()
        if data:
            self.writer.write(data)
            await self.writer.drain()


@dataclass
class FakeMySql:
    """
    The server's half of a MySQL login, then COM_QUERY, COM_PING and COM_QUIT.

    auth: ``native`` (greets with mysql_native_password), ``fast`` and
    ``full`` (caching_sha2_password, full meaning a cache miss), ``switch``
    (caching_sha2 greeting, then a switch to native), ``ed25519`` (a switch to
    a plugin the lane does not speak), ``greet_error`` (``error`` for a
    greeting), ``reject`` (``error`` answering the handshake response).

    inject: a plaintext OK sent in the clear around STARTTLS: ``greeting``
    (in the greeting's own write) or ``after_request`` (once the SSLRequest
    has arrived, before TLS).
    """

    auth: str = 'fast'
    caps: int = SERVER_CAPS
    tls: Optional[ssl.SSLContext] = None
    rsa_key: Any = None
    password: str = DB_PASSWORD
    status: int = SERVER_STATUS
    error: Tuple[int, Optional[str], str] = (1040, '08004', 'Too many connections')
    inject: Optional[str] = None
    seen: List[Dict[str, Any]] = field(default_factory=list)
    queries: List[bytes] = field(default_factory=list)
    commands: List[int] = field(default_factory=list)
    quits: int = 0
    closed: int = 0

    async def serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        wire = Wire(reader, writer)
        try:
            await self._serve(wire, wire)
        except (asyncio.IncompleteReadError, ConnectionError, OSError):
            pass
        finally:
            self.closed += 1
            writer.close()

    async def _serve(self, reader: Wire, writer: Wire) -> None:
        if self.auth == 'greet_error':
            writer.write(frame(0, err_packet(*self.error)))
            await writer.drain()
            return

        # Step 1: greeting; then an SSLRequest and TLS, when the client asks
        caps = self.caps if self.tls is not None else self.caps & ~SSL_FLAG
        nonce = server_nonce()
        plugin = NATIVE if self.auth == 'native' else CACHING_SHA2
        greeting = frame(0, greeting_packet('8.0.36-fake', caps, nonce, plugin))
        if self.inject == 'greeting':
            greeting += frame(2, ok_packet(self.status))
        writer.write(greeting)
        await writer.drain()
        seq, payload = await read_packet(reader)
        seen: Dict[str, Any] = {'tls': False}
        if len(payload) == 32 and struct.unpack_from('<I', payload)[0] & SSL_FLAG:
            if self.inject == 'after_request':
                writer.write(frame(2, ok_packet(self.status)))
                await writer.drain()
            await writer.start_tls(self.tls)
            seen['tls'] = True
            seq, payload = await read_packet(reader)
        seen.update(parse_response(payload))
        self.seen.append(seen)

        # Step 2: the auth exchange (or an ERR in its place)
        if self.auth == 'reject':
            writer.write(frame(seq + 1, err_packet(*self.error)))
            await writer.drain()
            return
        password = self.password.encode()
        passed = False
        if self.auth == 'native':
            passed = seen['plugin'] == NATIVE and seen['auth'] == native_scramble(password, nonce)
        elif self.auth == 'fast':
            passed = seen['plugin'] == CACHING_SHA2 and seen['auth'] == sha2_scramble(password, nonce)
            if passed:
                seq += 1
                writer.write(frame(seq, b'\x01\x03'))
        elif self.auth == 'full':
            seq += 1
            writer.write(frame(seq, b'\x01\x04'))
            await writer.drain()
            seq, payload = await read_packet(reader)
            if seen['tls']:
                seen['full'] = 'tls'
                passed = payload == password + b'\0'
            elif payload == b'\x02':
                seen['full'] = 'rsa'
                public = self.rsa_key.public_key().public_bytes(
                    serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
                )
                seq += 1
                writer.write(frame(seq, b'\x01' + public))
                await writer.drain()
                seq, payload = await read_packet(reader)
                plain = self.rsa_key.decrypt(
                    payload, padding.OAEP(mgf=padding.MGF1(hashes.SHA1()), algorithm=hashes.SHA1(), label=None)
                )
                passed = bytes(b ^ nonce[i % 20] for i, b in enumerate(plain)) == password + b'\0'
        elif self.auth in ('switch', 'ed25519'):
            fresh = server_nonce()
            name = NATIVE if self.auth == 'switch' else 'client_ed25519'
            seq += 1
            writer.write(frame(seq, b'\xfe' + name.encode() + b'\0' + fresh + b'\0'))
            await writer.drain()
            seq, payload = await read_packet(reader)
            seen['switched'] = True
            passed = self.auth == 'switch' and payload == native_scramble(password, fresh)

        # Step 3: OK or ERR, then commands
        seq += 1
        if not passed:
            message = f"Access denied for user '{DB_USER}'@'localhost' (using password: YES)"
            writer.write(frame(seq, err_packet(1045, '28000', message)))
            await writer.drain()
            return
        writer.write(frame(seq, ok_packet(self.status)))
        await writer.drain()
        while True:
            _, payload = await read_packet(reader)
            command = payload[:1]
            self.commands.append(payload[0] if payload else -1)
            if command == b'\x01':
                self.quits += 1
                return
            if command == b'\x0e':
                writer.write(frame(1, ok_packet(self.status)))
            elif command == b'\x03':
                text = payload[1:]
                self.queries.append(text)
                if text.upper().startswith(b'SELECT '):
                    writer.write(result_set(text[7:], self.status))
                else:
                    writer.write(frame(1, ok_packet(self.status)))
            else:
                writer.write(frame(1, err_packet(1047, '08S01', 'Unknown command')))
            await writer.drain()


# =============================================================================
# THE STAND-IN LANE
# =============================================================================


class FakeLane(LoginLane):
    """
    The real open(), login slots, revocation epochs and session table; the engine check and the grant are stand-ins.

    A test can park logins at a gate: in ``authorize`` (before the grant) or
    in ``open`` (once the database's socket is connected), for every engine
    or the ones named, and let them on one by one or all at once.
    """

    def __init__(
        self,
        upstream: Upstream,
        *,
        refusal: Optional[LoginRefused] = None,
        digests: Optional[Dict[str, bytes]] = None,
    ) -> None:
        super().__init__(None, None, allow_private=True, hosted=False, connect_timeout=2.0)  # type: ignore[arg-type]
        self.upstream = upstream
        self.refusal = refusal
        self.digests = (
            {ENGINE_ID: DIGEST, OTHER_ENGINE_ID: hashlib.sha256(OTHER_TOKEN.encode()).digest()}
            if digests is None
            else digests
        )
        self.authorized: List[Tuple[str, str, str, str]] = []
        self.gate: Optional[asyncio.Semaphore] = None
        self.gate_in: Optional[str] = None
        self.gated_engines: Optional[set] = None
        self.waiting = 0

    def park(self, where: str, engines: Optional[set] = None) -> None:
        """Park logins at a gate, until let_on."""
        self.gate, self.gate_in, self.gated_engines = asyncio.Semaphore(0), where, engines

    def let_on(self, count: int = 10_000) -> None:
        """Let that many parked logins (and later arrivals) through the gate."""
        assert self.gate is not None
        for _ in range(count):
            self.gate.release()

    def authorized_for(self, engine_id: str) -> int:
        return sum(1 for entry in self.authorized if entry[3] == engine_id)

    async def _at_gate(self, where: str, engine_id: str) -> None:
        if self.gate is None or self.gate_in != where:
            return
        if self.gated_engines is not None and engine_id not in self.gated_engines:
            return
        self.waiting += 1
        try:
            await self.gate.acquire()
        finally:
            self.waiting -= 1

    async def open(self, upstream: Upstream) -> Tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        streams = await super().open(upstream)
        try:
            await self._at_gate('open', upstream.engine_id)
        except BaseException:
            # a login cancelled at the gate never hands the socket on: it is closed here
            streams[1].close()
            raise
        return streams

    async def engine_by_check(self, peer: Optional[str], check: Callable[[bytes], bool]) -> EngineRef:
        # as identity.engine_matching: loopback only, exactly one digest passes
        if peer != '127.0.0.1':
            raise LoginRefused('unknown_engine', 'The request does not come from this machine')
        matched = [engine_id for engine_id, digest in self.digests.items() if check(digest)]
        if len(matched) != 1:
            raise LoginRefused('unknown_engine', 'The login does not come from an engine of this server')
        return EngineRef(matched[0])

    async def authorize(self, protocol: str, user: str, database: str, engine: EngineRef) -> Tuple[Grant, Upstream]:
        self.authorized.append((protocol, user, database, engine.engine_id))
        await self._at_gate('authorize', engine.engine_id)
        if self.refusal is not None:
            raise self.refusal
        grant = Grant(CONTROL_ID, 'db_node', protocol, f'{protocol}://localhost:{self.upstream.port}', {})
        return grant, replace(
            self.upstream, protocol=protocol, database=database, engine_id=engine.engine_id, control_id=CONTROL_ID
        )


class Sessions:
    """Counts the terminator's running handlers, so a test can wait for them to end."""

    def __init__(self) -> None:
        self.active = 0

    def wrap(self, handler: Callable[..., Any]) -> Callable[..., Any]:
        async def run(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            self.active += 1
            try:
                await handler(reader, writer)
            finally:
                self.active -= 1

        return run

    async def idle(self, timeout: float = 5.0) -> bool:
        return await eventually(lambda: self.active == 0, timeout)


async def eventually(condition: Callable[[], bool], timeout: float = 5.0) -> bool:
    for _ in range(int(timeout / 0.01)):
        if condition():
            return True
        await asyncio.sleep(0.01)
    return condition()


@dataclass
class Stack:
    port: int
    lane: FakeLane
    fake: FakeMySql
    sessions: Sessions


@asynccontextmanager
async def running(
    fake: Optional[FakeMySql] = None,
    *,
    tls: Optional[TlsPolicy] = None,
    flavor: str = 'mysql',
    refusal: Optional[LoginRefused] = None,
    upstream: Optional[Upstream] = None,
    dead_port: Optional[int] = None,
    login_timeout: Optional[float] = None,
    pre_proof_timeout: Optional[float] = None,
) -> AsyncIterator[Stack]:
    """The stand-in database (unless an upstream is given) and the terminator on its own listener."""
    fake = fake or FakeMySql()
    servers = []
    if upstream is None:
        database = await asyncio.start_server(fake.serve, '127.0.0.1', 0)
        servers.append(database)
        upstream = Upstream(
            protocol=flavor,
            host='localhost',
            port=dead_port or database.sockets[0].getsockname()[1],
            addresses=(ipaddress.ip_address('127.0.0.1'),),
            user=DB_USER,
            password=DB_PASSWORD,
            tls=tls or TlsPolicy('disable'),
        )
    lane = FakeLane(upstream, refusal=refusal)
    options: Dict[str, float] = {}
    if login_timeout is not None:
        options['login_timeout'] = login_timeout
    if pre_proof_timeout is not None:
        options['pre_proof_timeout'] = pre_proof_timeout
    terminator = MySqlTerminator(lane, flavor=flavor, **options)
    sessions = Sessions()
    proxy = await asyncio.start_server(sessions.wrap(terminator.handle), '127.0.0.1', 0)
    servers.append(proxy)
    try:
        yield Stack(proxy.sockets[0].getsockname()[1], lane, fake, sessions)
    finally:
        await sessions.idle()
        for server in servers:
            server.close()


# =============================================================================
# THE NODE: PYMYSQL ON A THREAD, OR A RAW CLIENT
# =============================================================================


def _connect(port: int, **options: Any) -> Any:
    settings = {
        'host': '127.0.0.1',
        'port': port,
        'user': LOGIN_USER,
        'password': TOKEN,
        'database': DATABASE,
        'connect_timeout': 5,
        'read_timeout': 10,
        'write_timeout': 10,
    }
    settings.update(options)
    return pymysql.connect(**settings)


def _query(conn: Any, sql: str, args: Any = None) -> Any:
    with conn.cursor() as cursor:
        cursor.execute(sql, args)
        return cursor.fetchall()


async def login(port: int, **options: Any) -> Any:
    return await asyncio.to_thread(_connect, port, **options)


async def run(conn: Any, sql: str, args: Any = None) -> Any:
    return await asyncio.to_thread(_query, conn, sql, args)


async def close(conn: Any) -> None:
    try:
        await asyncio.to_thread(conn.close)
    except pymysql.err.Error:
        pass


async def refused(port: int, **options: Any) -> Tuple[int, str]:
    """A PyMySQL login that must fail; its error number and message (the class follows the number)."""
    with pytest.raises(pymysql.err.MySQLError) as caught:
        conn = await login(port, **options)
        await close(conn)
    return caught.value.args[0], caught.value.args[1]


class RawNode:
    """A hand-written client, for what PyMySQL cannot be made to send."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.reader = reader
        self.writer = writer

    @classmethod
    async def open(cls, port: int) -> 'RawNode':
        return cls(*await asyncio.open_connection('127.0.0.1', port))

    async def read(self) -> Tuple[int, bytes]:
        return await asyncio.wait_for(read_packet(self.reader), 5.0)

    async def send(self, seq: int, payload: bytes) -> None:
        self.writer.write(frame(seq, payload))
        await self.writer.drain()

    async def greeting(self) -> Dict[str, Any]:
        seq, payload = await self.read()
        assert seq == 0
        return parse_greeting(payload)

    async def prove(self, token: str = TOKEN) -> None:
        """Read the greeting and answer it with the token's fast-auth scramble."""
        nonce = (await self.greeting())['nonce']
        await self.send(1, handshake_response(auth=sha2_scramble(token.encode(), nonce)))

    async def log_in(self, token: str = TOKEN) -> None:
        """A whole login: the proof, the fast-auth success and the OK."""
        await self.prove(token)
        assert await self.read() == (2, b'\x01\x03')
        seq, ok = await self.read()
        assert seq == 3 and ok[:1] == b'\x00'

    async def ended(self) -> bool:
        """True once the terminator has closed the connection (nothing more arrives)."""
        try:
            await self.read()
        except (asyncio.IncompleteReadError, ConnectionError):
            return True
        return False

    def close(self) -> None:
        self.writer.close()


# =============================================================================
# PKI: A CA, A SERVER CERTIFICATE FOR localhost, AN RSA KEY PAIR
# =============================================================================


@dataclass
class Pki:
    ca_pem: str
    cert_file: str
    key_file: str
    rsa_key: Any

    def server_context(self) -> ssl.SSLContext:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(self.cert_file, self.key_file)
        return context

    def verify_full(self) -> TlsPolicy:
        return TlsPolicy('verify-full', ssl.create_default_context(cadata=self.ca_pem), 'localhost')


def _unverified(mode: str) -> TlsPolicy:
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    return TlsPolicy(mode, context, 'localhost')


def _certificate(subject_key: Any, issuer_key: Any, subject: str, issuer: str, *, ca: bool) -> Any:
    now = datetime.datetime.now(datetime.timezone.utc)
    builder = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, subject)]))
        .issuer_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, issuer)]))
        .public_key(subject_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(subject_key.public_key()), critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(issuer_key.public_key()), critical=False)
    )
    if ca:
        builder = builder.add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
    else:
        builder = builder.add_extension(
            x509.SubjectAlternativeName([x509.DNSName('localhost'), x509.IPAddress(ipaddress.ip_address('127.0.0.1'))]),
            critical=False,
        ).add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
    return builder.sign(issuer_key, hashes.SHA256())


@pytest.fixture(scope='module')
def pki(tmp_path_factory: Any) -> Pki:
    if not HAVE_CRYPTOGRAPHY:
        pytest.skip('cryptography is not installed')
    folder = tmp_path_factory.mktemp('mysql-login-pki')
    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca = _certificate(ca_key, ca_key, 'login-lane test CA', 'login-lane test CA', ca=True)
    server_key = ec.generate_private_key(ec.SECP256R1())
    server = _certificate(server_key, ca_key, 'localhost', 'login-lane test CA', ca=False)
    cert_file = folder / 'server.pem'
    key_file = folder / 'server.key'
    cert_file.write_bytes(server.public_bytes(serialization.Encoding.PEM))
    key_file.write_bytes(
        server_key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
    )
    return Pki(
        ca_pem=ca.public_bytes(serialization.Encoding.PEM).decode(),
        cert_file=str(cert_file),
        key_file=str(key_file),
        rsa_key=rsa.generate_private_key(public_exponent=65537, key_size=2048),
    )


# =============================================================================
# THE FAST-AUTH CHECK
# =============================================================================


def test_the_scramble_check_accepts_the_tokens_digest_and_nothing_else():
    nonce = server_nonce()
    scramble = sha2_scramble(TOKEN.encode(), nonce)
    check = scramble_check(scramble, nonce)
    assert check(DIGEST)
    assert not check(hashlib.sha256(b'another token').digest())
    assert not check(DIGEST[:-1] + bytes([DIGEST[-1] ^ 1]))
    assert not check(b'')
    assert not scramble_check(scramble, server_nonce())(DIGEST)
    assert not scramble_check(scramble[:-1], nonce)(DIGEST)


@needs_pymysql
def test_the_scramble_check_agrees_with_pymysqls_own_scramble():
    from pymysql import _auth

    nonce = server_nonce()
    assert scramble_check(_auth.scramble_caching_sha2(TOKEN.encode(), nonce), nonce)(DIGEST)


def test_a_flavor_is_mysql_or_mariadb():
    with pytest.raises(ValueError):
        MySqlTerminator(None, flavor='postgres')  # type: ignore[arg-type]


# =============================================================================
# THE GREETING AND THE NODE'S LOGIN
# =============================================================================


@pytest.mark.parametrize('flavor', ['mysql', 'mariadb'])
async def test_the_greeting_offers_caching_sha2_with_a_fresh_nonce_and_never_tls(flavor):
    async with running(flavor=flavor) as stack:
        first, second = await RawNode.open(stack.port), await RawNode.open(stack.port)
        try:
            one, two = await first.greeting(), await second.greeting()
        finally:
            first.close()
            second.close()
    assert one['version'] == VERSIONS[flavor]
    assert one['plugin'] == CACHING_SHA2
    assert one['caps'] == PROXY_CAPS
    assert not one['caps'] & SSL_FLAG
    assert len(one['nonce']) == 20 and b'\0' not in one['nonce']
    assert one['nonce'] != two['nonce']
    assert one['connection_id'] >= 0x80000000
    assert one['status'] == 0x0002


@needs_pymysql
@pytest.mark.parametrize('flavor', ['mysql', 'mariadb'])
async def test_both_flavors_log_in_through_pymysql(flavor):
    async with running(flavor=flavor) as stack:
        conn = await login(stack.port)
        try:
            assert conn.get_server_info() == VERSIONS[flavor]
            assert await run(conn, 'SELECT hello') == (('hello',),)
        finally:
            await close(conn)
    assert stack.lane.authorized == [(flavor, LOGIN_USER, DATABASE, ENGINE_ID)]


async def test_a_raw_login_counts_its_sequence_ids_and_carries_the_databases_status():
    fake = FakeMySql(status=0x0203)
    async with running(fake) as stack:
        node = await RawNode.open(stack.port)
        try:
            nonce = (await node.greeting())['nonce']
            await node.send(1, handshake_response(auth=sha2_scramble(TOKEN.encode(), nonce)))
            assert await node.read() == (2, b'\x01\x03')
            seq, ok = await node.read()
            assert seq == 3 and ok[:3] == b'\x00\x00\x00'
            assert struct.unpack_from('<H', ok, 3)[0] == 0x0203

            # the relay: a command starts again at sequence 0
            await node.send(0, b'\x0e')
            assert (await node.read())[0] == 1
        finally:
            node.close()


async def test_a_driver_answering_for_another_plugin_is_switched_with_the_same_nonce():
    async with running() as stack:
        node = await RawNode.open(stack.port)
        try:
            nonce = (await node.greeting())['nonce']
            await node.send(1, handshake_response(auth=native_scramble(TOKEN.encode(), nonce), plugin=NATIVE))
            seq, switch = await node.read()
            assert seq == 2
            assert switch == b'\xfe' + CACHING_SHA2.encode() + b'\0' + nonce + b'\0'
            await node.send(3, sha2_scramble(TOKEN.encode(), nonce))
            assert await node.read() == (4, b'\x01\x03')
            seq, ok = await node.read()
            assert seq == 5 and ok[:1] == b'\x00'
        finally:
            node.close()


@needs_pymysql
async def test_pymysql_answering_natively_is_switched_and_logs_in(monkeypatch):
    monkeypatch.setattr(pymysql.connections, '_DEFAULT_AUTH_PLUGIN', NATIVE)
    async with running() as stack:
        conn = await login(stack.port)
        try:
            assert await run(conn, 'SELECT switched') == (('switched',),)
        finally:
            await close(conn)


@needs_pymysql
async def test_a_120_character_login_user_passes_through_pymysql():
    user = 'mysql/' + str(Label(CONTROL, 'n' * 64, ('write', 'abcdefghij')))
    assert len(user) == 120
    async with running() as stack:
        conn = await login(stack.port, user=user)
        try:
            assert await run(conn, 'SELECT long') == (('long',),)
        finally:
            await close(conn)
    assert stack.lane.authorized[0][1] == user


# =============================================================================
# THE DATABASE'S LOGIN
# =============================================================================


@needs_pymysql
async def test_a_native_password_database_gets_the_drivers_database_attrs_and_flags():
    fake = FakeMySql(auth='native')
    async with running(fake) as stack:
        conn = await login(stack.port)
        try:
            assert await run(conn, 'SELECT native') == (('native',),)
            node_flags = conn.client_flag
        finally:
            await close(conn)
    seen = fake.seen[0]
    assert seen['user'] == DB_USER
    assert seen['database'] == DATABASE
    assert seen['plugin'] == NATIVE
    assert seen['attrs']['_client_name'] == 'pymysql'
    assert seen['tls'] is False
    assert seen['flags'] == node_flags & PROXY_CAPS & (SERVER_CAPS & ~SSL_FLAG)


@needs_pymysql
@needs_cryptography
@pytest.mark.parametrize(
    'auth, transport, full',
    [('fast', 'tls', None), ('fast', 'plain', None), ('full', 'tls', 'tls'), ('full', 'plain', 'rsa')],
)
async def test_caching_sha2_fast_and_full_over_tls_and_without(pki, auth, transport, full):
    over_tls = transport == 'tls'
    fake = FakeMySql(auth=auth, tls=pki.server_context(), rsa_key=pki.rsa_key)
    policy = pki.verify_full() if over_tls else TlsPolicy('disable')
    async with running(fake, tls=policy) as stack:
        conn = await login(stack.port)
        try:
            assert await run(conn, f'SELECT {auth}') == ((auth,),)
        finally:
            await close(conn)
    seen = fake.seen[0]
    assert seen['tls'] is over_tls
    assert bool(seen['flags'] & SSL_FLAG) is over_tls
    assert seen.get('full') == full


async def test_an_auth_switch_from_the_database_is_answered():
    fake = FakeMySql(auth='switch')
    async with running(fake) as stack:
        node = await RawNode.open(stack.port)
        try:
            nonce = (await node.greeting())['nonce']
            await node.send(1, handshake_response(auth=sha2_scramble(TOKEN.encode(), nonce)))
            assert await node.read() == (2, b'\x01\x03')
            assert (await node.read())[1][:1] == b'\x00'
        finally:
            node.close()
    assert fake.seen[0]['switched'] is True


@needs_cryptography
async def test_prefer_goes_plain_to_a_database_without_tls(pki):
    fake = FakeMySql(auth='full', rsa_key=pki.rsa_key)
    async with running(fake, tls=_unverified('prefer')) as stack:
        node = await RawNode.open(stack.port)
        try:
            nonce = (await node.greeting())['nonce']
            await node.send(1, handshake_response(auth=sha2_scramble(TOKEN.encode(), nonce)))
            assert await node.read() == (2, b'\x01\x03')
        finally:
            node.close()
    assert fake.seen[0]['tls'] is False
    assert fake.seen[0]['full'] == 'rsa'


async def test_the_database_gets_the_drivers_flags_within_proxy_caps_and_its_own():
    # both sides offer both compressions (the driver asks, SERVER_CAPS offers): neither is asked
    flags = NODE_FLAGS | LOCAL_FILES | COMPRESS | ZSTD | INTERACTIVE | SESSION_TRACK | MULTI_STATEMENTS | DEPRECATE_EOF
    fake = FakeMySql()
    async with running(fake) as stack:
        node = await RawNode.open(stack.port)
        try:
            nonce = (await node.greeting())['nonce']
            response = handshake_response(
                flags=flags,
                auth=sha2_scramble(TOKEN.encode(), nonce),
                attrs={'_client_name': 'raw', 'program_name': 'test'},
                max_packet=4096,
                collation=33,
            )
            await node.send(1, response)
            assert await node.read() == (2, b'\x01\x03')
        finally:
            node.close()
    seen = fake.seen[0]
    assert seen['flags'] == flags & PROXY_CAPS & SERVER_CAPS & ~SSL_FLAG
    assert not seen['flags'] & (LOCAL_FILES | COMPRESS | ZSTD | INTERACTIVE | SESSION_TRACK)
    assert seen['flags'] & DEPRECATE_EOF and seen['flags'] & MULTI_STATEMENTS
    assert seen['attrs'] == {'_client_name': 'raw', 'program_name': 'test'}
    assert (seen['max_packet'], seen['collation'], seen['database']) == (4096, 33, DATABASE)


@needs_pymysql
async def test_the_relay_carries_packets_larger_than_one_read():
    value = 'x' * 300_000
    async with running() as stack:
        conn = await login(stack.port)
        try:
            assert await run(conn, 'SELECT ' + value) == ((value,),)
        finally:
            await close(conn)


# =============================================================================
# REFUSALS
# =============================================================================


@needs_pymysql
async def test_a_wire_flag_the_database_lacks_refuses_the_login():
    fake = FakeMySql(caps=SERVER_CAPS & ~DEPRECATE_EOF)
    async with running(fake) as stack:
        error = await refused(stack.port, client_flag=PYMYSQL_CLIENT.DEPRECATE_EOF)
    assert error == (1045, 'the database server lacks CLIENT_DEPRECATE_EOF')
    assert fake.seen == []


@pytest.mark.parametrize(
    'missing, expected',
    [
        # the node negotiated CLIENT_DEPRECATE_EOF (within PROXY_CAPS): the database must have it
        (DEPRECATE_EOF, 'the database server lacks CLIENT_DEPRECATE_EOF'),
        # the proxy never offered CLIENT_SESSION_TRACK: the node's asking for it needs nothing
        (SESSION_TRACK, None),
    ],
)
async def test_only_the_wire_flags_the_node_negotiated_are_needed(missing, expected):
    fake = FakeMySql(caps=SERVER_CAPS & ~missing)
    async with running(fake) as stack:
        node = await RawNode.open(stack.port)
        try:
            nonce = (await node.greeting())['nonce']
            flags = NODE_FLAGS | DEPRECATE_EOF | SESSION_TRACK
            await node.send(1, handshake_response(flags=flags, auth=sha2_scramble(TOKEN.encode(), nonce)))
            seq, answer = await node.read()
            if expected is None:
                assert (seq, answer) == (2, b'\x01\x03')
                seq, ok = await node.read()
                assert seq == 3 and ok[:1] == b'\x00'
        finally:
            node.close()
    if expected is None:
        assert fake.seen[0]['flags'] & DEPRECATE_EOF and not fake.seen[0]['flags'] & SESSION_TRACK
    else:
        assert seq == 2
        assert parse_err(answer) == (1045, '28000', expected)
        assert fake.seen == []


async def test_an_unsupported_plugin_is_named_in_the_log_and_never_to_the_node(caplog):
    caplog.set_level(logging.DEBUG)
    async with running(FakeMySql(auth='ed25519')) as stack:
        node = await RawNode.open(stack.port)
        try:
            await node.prove()
            seq, error = await node.read()
        finally:
            node.close()
    assert seq == 2
    assert parse_err(error) == (
        1045,
        '28000',
        'The database asks for an authentication method the lane does not support',
    )
    assert b'client_ed25519' not in error
    assert 'client_ed25519' in caplog.text


@needs_pymysql
async def test_a_wire_flag_the_driver_did_not_ask_for_is_not_needed():
    fake = FakeMySql(caps=SERVER_CAPS & ~(DEPRECATE_EOF | SESSION_TRACK))
    async with running(fake) as stack:
        conn = await login(stack.port)
        await close(conn)
    assert fake.seen[0]['user'] == DB_USER


@needs_pymysql
@pytest.mark.parametrize(
    'case, errno, expected',
    [
        ('wrong_token', 1045, 'The login does not come from an engine of this server'),
        ('empty_password', 1045, "The login carries no password: the engine's token is its password"),
        ('grant_refused', 1045, "The connection does not allow the database 'appdb'"),
        # the database's own refusals keep its number (D6): access denied, too many connections
        ('database_refuses', 1045, UPSTREAM_REFUSED),
        ('greeting_error', 1040, UPSTREAM_REFUSED),
        (
            'unsupported_plugin',
            1045,
            'The database asks for an authentication method the lane does not support',
        ),
        ('no_tls', 1045, 'The database does not offer TLS, which the connection requires'),
        # E10: sslmode prefer with a client certificate: TLS is required, never a plaintext login without it
        (
            'no_tls_client_cert',
            1045,
            'The connection has a client certificate, so the server must use TLS; it answered without TLS',
        ),
        ('unreachable', 1045, 'The database at localhost:{port} does not answer'),
    ],
)
async def test_each_refusal_reaches_pymysql(case, errno, expected):
    fake = FakeMySql()
    options: Dict[str, Any] = {}
    node: Dict[str, Any] = {}
    if case == 'wrong_token':
        node['password'] = 'not-the-token'
    elif case == 'empty_password':
        node['password'] = ''
    elif case == 'grant_refused':
        options['refusal'] = LoginRefused('database_not_allowed', "The connection does not allow the database 'appdb'")
    elif case == 'database_refuses':
        fake.password = 'the-real-one-changed'
    elif case == 'greeting_error':
        fake.auth = 'greet_error'
    elif case == 'unsupported_plugin':
        fake.auth = 'ed25519'
    elif case == 'no_tls':
        options['tls'] = _unverified('require')
    elif case == 'no_tls_client_cert':
        options['tls'] = TlsPolicy('prefer', _unverified('prefer').context, 'localhost', client_cert=True)
    elif case == 'unreachable':
        with socket.socket() as probe:
            probe.bind(('127.0.0.1', 0))
            options['dead_port'] = probe.getsockname()[1]
        expected = expected.format(port=options['dead_port'])
    async with running(fake, **options) as stack:
        error = await refused(stack.port, **node)
        assert error == (errno, expected)
        assert stack.lane.open_sessions() == 0
    if case in ('wrong_token', 'empty_password'):
        assert stack.lane.authorized == []
    if case in ('no_tls', 'no_tls_client_cert'):
        # Refused at the greeting: no handshake response (the user, the password's proof) reached the database
        assert fake.seen == []


@pytest.mark.parametrize(
    'auth, upstream_error, expected',
    [
        # an ERR in place of the greeting, with its state: kept
        ('greet_error', (1040, '08004', 'Too many connections'), (1040, '08004')),
        # an ERR to the handshake response: kept
        ('reject', (1049, '42000', f"Unknown database '{DATABASE}'"), (1049, '42000')),
        ('reject', (1045, '28000', f"Access denied for user '{DB_USER}'@'localhost'"), (1045, '28000')),
        # a number with no usable state: the number, with HY000
        ('greet_error', (1040, None, 'Too many connections'), (1040, 'HY000')),
        ('reject', (1130, None, f"Host 'x' is not allowed to connect as {DB_USER}"), (1130, 'HY000')),
        # the state is a fixed five bytes: one is short only when the packet ends inside it
        ('reject', (1049, '420', ''), (1049, 'HY000')),
        ('reject', (1049, '42x00', 'a state with a small letter'), (1049, 'HY000')),
        # no number: access denied
        ('reject', (0, '42000', 'no number'), (1045, '28000')),
    ],
)
async def test_an_upstream_err_reaches_the_node_with_its_own_number_and_state(caplog, auth, upstream_error, expected):
    caplog.set_level(logging.DEBUG)
    fake = FakeMySql(auth=auth, error=upstream_error)
    async with running(fake) as stack:
        node = await RawNode.open(stack.port)
        try:
            nonce = (await node.greeting())['nonce']
            await node.send(1, handshake_response(auth=sha2_scramble(TOKEN.encode(), nonce)))
            seq, error = await node.read()
        finally:
            node.close()
    assert seq == 2
    assert parse_err(error) == (*expected, UPSTREAM_REFUSED)

    # the database's words reached the server log, never the node
    if upstream_error[2]:
        assert upstream_error[2] in caplog.text
        assert upstream_error[2].encode() not in error


async def test_the_connections_password_in_an_upstream_err_is_blanked_in_the_log(caplog):
    caplog.set_level(logging.DEBUG)
    words = f"Access denied for user '{DB_USER}' (password '{DB_PASSWORD}' rejected by the gateway)"
    async with running(FakeMySql(auth='reject', error=(1045, '28000', words))) as stack:
        node = await RawNode.open(stack.port)
        try:
            await node.prove()
            seq, error = await node.read()
        finally:
            node.close()
    assert seq == 2
    assert parse_err(error) == (1045, '28000', UPSTREAM_REFUSED)

    # the number, the state and the rest of the words are logged; the password is not
    logged = caplog.text + ' '.join(repr(record.args) for record in caplog.records)
    assert DB_PASSWORD not in logged
    assert "(1045, SQLSTATE 28000): Access denied for user 'real_db_user' (password '[redacted]'" in caplog.text


async def test_a_malformed_sqlstate_is_logged_as_the_state_the_node_gets(caplog):
    caplog.set_level(logging.DEBUG)
    # five bytes after '#' that are no SQLSTATE: an escape sequence
    async with running(FakeMySql(auth='reject', error=(1049, '\x1b[31m', 'Unknown database'))) as stack:
        node = await RawNode.open(stack.port)
        try:
            await node.prove()
            seq, error = await node.read()
        finally:
            node.close()
    assert seq == 2
    assert parse_err(error) == (1049, 'HY000', UPSTREAM_REFUSED)
    assert '(1049, SQLSTATE HY000): Unknown database' in caplog.text
    assert '\x1b' not in caplog.text


@needs_pymysql
@pytest.mark.parametrize(
    'auth, upstream_error',
    [
        ('greet_error', (1040, '08004', 'Too many connections')),
        ('reject', (1049, '42000', f"Unknown database '{DATABASE}' for {DB_USER}")),
    ],
)
async def test_pymysql_sees_the_databases_own_error_number_with_the_fixed_message(caplog, auth, upstream_error):
    caplog.set_level(logging.DEBUG)
    async with running(FakeMySql(auth=auth, error=upstream_error)) as stack:
        error = await refused(stack.port)
    assert error == (upstream_error[0], UPSTREAM_REFUSED)
    assert upstream_error[2] in caplog.text
    assert upstream_error[2] not in error[1]


@needs_pymysql
@needs_cryptography
async def test_a_certificate_that_fails_verification_refuses_the_login(pki):
    fake = FakeMySql(tls=pki.server_context())
    untrusting = TlsPolicy('verify-full', ssl.create_default_context(), 'localhost')
    async with running(fake, tls=untrusting) as stack:
        error = await refused(stack.port)
    assert error == (1045, 'The TLS handshake with the database failed')


@pytest.mark.parametrize(
    'case, expected',
    [
        ('ssl_request', (1043, '08S01', 'TLS is not offered on the loopback listener')),
        ('no_plugin_auth', (1043, '08S01', 'The driver does not speak CLIENT_PLUGIN_AUTH')),
        ('no_protocol_41', (1043, '08S01', 'The driver does not speak CLIENT_PROTOCOL_41')),
        ('short_scramble', (1045, '28000', 'The login is not a caching_sha2_password scramble')),
        ('malformed', (1043, '08S01', 'The handshake response is malformed')),
    ],
)
async def test_a_handshake_the_lane_does_not_speak_is_refused(case, expected):
    async with running() as stack:
        node = await RawNode.open(stack.port)
        try:
            nonce = (await node.greeting())['nonce']
            scramble = sha2_scramble(TOKEN.encode(), nonce)
            if case == 'ssl_request':
                payload = struct.pack('<IIB', NODE_FLAGS | SSL_FLAG, 1 << 24, 45) + bytes(23)
            elif case == 'no_plugin_auth':
                payload = handshake_response(flags=NODE_FLAGS & ~PLUGIN_AUTH, auth=scramble)
            elif case == 'no_protocol_41':
                payload = handshake_response(flags=NODE_FLAGS & ~PROTOCOL_41, auth=scramble)
            elif case == 'short_scramble':
                payload = handshake_response(auth=scramble[:20])
            else:
                payload = handshake_response(auth=scramble)[:40]
            await node.send(1, payload)
            seq, error = await node.read()
        finally:
            node.close()
    assert seq == 2
    assert parse_err(error) == expected
    assert stack.lane.authorized == []


@pytest.mark.parametrize(
    'case',
    [
        'latin1',  # latin1_swedish_ci, 8
        'binary',  # 63
        'cp1251',  # cp1251_general_ci, 51, between utf8mb4's 46 and utf8mb3's 76
        'user_not_utf8',  # latin1 bytes for the user, under a UTF-8 collation
        'database_not_utf8',
    ],
)
async def test_a_handshake_that_is_not_utf8_is_refused_with_1115(case):
    fake = FakeMySql()
    async with running(fake) as stack:
        node = await RawNode.open(stack.port)
        try:
            nonce = (await node.greeting())['nonce']
            scramble = sha2_scramble(TOKEN.encode(), nonce)
            collation = {'latin1': 8, 'binary': 63, 'cp1251': 51}.get(case, 45)
            payload = handshake_response(auth=scramble, collation=collation, database='café')
            if case == 'user_not_utf8':
                payload = handshake_response(auth=scramble, user='mysql/é')
                payload = payload.replace('é'.encode(), 'é'.encode('latin-1'))
            elif case == 'database_not_utf8':
                payload = payload.replace('café'.encode(), 'café'.encode('latin-1'))
            await node.send(1, payload)
            seq, error = await node.read()
        finally:
            node.close()
    assert seq == 2
    assert parse_err(error) == (1115, '42000', UTF8_ONLY)
    assert stack.lane.authorized == []
    assert fake.seen == []


@pytest.mark.parametrize('collation', [33, 45, 46, 76, 83, 192, 215, 223, 247, 255])
async def test_each_utf8_collation_logs_in_and_goes_on_with_its_non_ascii_names(collation):
    fake = FakeMySql()
    async with running(fake) as stack:
        node = await RawNode.open(stack.port)
        try:
            nonce = (await node.greeting())['nonce']
            scramble = sha2_scramble(TOKEN.encode(), nonce)
            await node.send(1, handshake_response(auth=scramble, collation=collation, database='café'))
            assert await node.read() == (2, b'\x01\x03')
            seq, ok = await node.read()
            assert seq == 3 and ok[:1] == b'\x00'
        finally:
            node.close()
    assert stack.lane.authorized[0][2] == 'café'
    assert fake.seen[0]['collation'] == collation
    assert fake.seen[0]['database'] == 'café'


@needs_pymysql
async def test_pymysql_with_a_latin1_charset_is_told_to_connect_with_utf8mb4():
    async with running() as stack:
        assert await refused(stack.port, charset='latin1') == (1115, UTF8_ONLY)
        assert stack.lane.authorized == []


async def test_a_login_packet_past_the_limit_is_refused_unread():
    async with running() as stack:
        node = await RawNode.open(stack.port)
        try:
            await node.greeting()
            # only the header: the terminator refuses on the length alone
            node.writer.write((terminator_module.MAX_LOGIN_PACKET + 1).to_bytes(3, 'little') + b'\x01')
            await node.writer.drain()
            seq, error = await node.read()
        finally:
            node.close()
    # the refusal follows the oversized packet's own sequence id
    assert seq == 2
    assert parse_err(error) == (1043, '08S01', 'The login packet is too large')


async def test_a_login_that_stalls_is_refused_in_time():
    async with running(login_timeout=0.3) as stack:
        node = await RawNode.open(stack.port)
        try:
            await node.greeting()
            seq, error = await node.read()
        finally:
            node.close()
    assert seq == 1
    assert parse_err(error) == (1045, '28000', 'The login did not finish in time')


async def test_a_login_timed_out_at_the_open_gate_leaves_no_database_socket_open():
    fake = FakeMySql()
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter('always', ResourceWarning)
        async with running(fake, login_timeout=0.5) as stack:
            stack.lane.park('open')
            node = await RawNode.open(stack.port)
            try:
                await node.prove()
                seq, error = await node.read()
            finally:
                node.close()
            assert seq == 2
            assert parse_err(error) == (1045, '28000', 'The login did not finish in time')

            # the database's socket, opened before the gate, is closed with the
            # login: by the stand-in lane, not by a transport's finalizer
            assert await eventually(lambda: fake.closed == 1, 2.0)
            gc.collect()
    assert [str(w.message) for w in caught if issubclass(w.category, ResourceWarning)] == []


# =============================================================================
# SESSIONS
# =============================================================================


@needs_pymysql
async def test_a_closed_session_is_untracked_and_its_quit_reaches_the_database():
    fake = FakeMySql()
    async with running(fake) as stack:
        conn = await login(stack.port)
        assert stack.lane.open_sessions() == 2
        await close(conn)
        assert await stack.sessions.idle()
        assert await eventually(lambda: fake.quits == 1)
        assert stack.lane.open_sessions() == 0


@needs_pymysql
@pytest.mark.parametrize('cut', ['engine', 'control'])
async def test_the_lane_cuts_a_live_session(cut):
    async with running() as stack:
        conn = await login(stack.port)
        try:
            assert await run(conn, 'SELECT before') == (('before',),)
            assert stack.lane.open_sessions() == 2
            if cut == 'engine':
                stack.lane.close_engine(ENGINE_ID)
            else:
                stack.lane.close_control(CONTROL_ID)
            with pytest.raises(pymysql.err.OperationalError):
                await run(conn, 'SELECT after')
            assert await stack.sessions.idle()
            assert stack.lane.open_sessions() == 0
            assert not stack.lane._by_engine and not stack.lane._by_control
        finally:
            await close(conn)


# =============================================================================
# A CUT DURING THE LOGIN (the revocation epoch)
# =============================================================================


@pytest.mark.parametrize('where', ['authorize', 'open'])
@pytest.mark.parametrize('cut', ['engine', 'control'])
async def test_a_cut_during_the_login_refuses_it(where, cut):
    fake = FakeMySql()
    async with running(fake) as stack:
        lane = stack.lane
        lane.park(where)
        node = await RawNode.open(stack.port)
        try:
            await node.prove()
            assert await eventually(lambda: lane.waiting == 1)

            # the real lane's cut, while the login is past its proof but not yet tracked
            if cut == 'engine':
                lane.close_engine(ENGINE_ID)
            else:
                lane.close_control(CONTROL_ID)
            lane.let_on()

            seq, error = await node.read()
            assert seq == 2
            assert parse_err(error) == (1045, '28000', "The connection's access was withdrawn during the login")
            assert await node.ended()
        finally:
            node.close()
        assert await stack.sessions.idle()
        assert lane.open_sessions() == 0
        assert not lane._by_engine and not lane._by_control

    # nothing reached the database: no handshake response, no command
    assert fake.seen == [] and fake.commands == []


# =============================================================================
# STARTTLS: NOTHING BUFFERED ACROSS THE UPGRADE
# =============================================================================


@needs_cryptography
@pytest.mark.parametrize('inject', ['greeting', 'after_request'])
async def test_plaintext_sent_around_starttls_refuses_the_login(caplog, pki, inject):
    caplog.set_level(logging.DEBUG)
    fake = FakeMySql(tls=pki.server_context(), inject=inject)
    async with running(fake, tls=pki.verify_full()) as stack:
        node = await RawNode.open(stack.port)
        try:
            await node.prove()
            seq, error = await node.read()
            assert await node.ended()
        finally:
            node.close()
    errno, sqlstate, message = parse_err(error)
    assert (seq, errno, sqlstate) == (2, 1045, '28000')
    if inject == 'greeting':
        # in the greeting's own write: in the buffer before the upgrade
        assert message == 'The database sent data before TLS began; the login is refused'
        assert 'before TLS began' in caplog.text
    else:
        # after the SSLRequest: in the buffer (refused the same way), or fed
        # to the TLS handshake, which fails on it
        assert message in (
            'The database sent data before TLS began; the login is refused',
            'The TLS handshake with the database failed',
        )
    # the node got no OK: the ERR was its last packet
    assert fake.seen == []


# =============================================================================
# THE RELAY READS THE NODE'S FRAMING: COM_CHANGE_USER CLOSES THE SESSION
# =============================================================================


async def test_com_change_user_closes_the_session_and_never_reaches_the_database(caplog):
    caplog.set_level(logging.DEBUG)
    fake = FakeMySql()
    async with running(fake) as stack:
        node = await RawNode.open(stack.port)
        try:
            await node.log_in()

            # commands pass: COM_PING, COM_QUERY
            await node.send(0, b'\x0e')
            assert (await node.read())[1][:1] == b'\x00'
            await node.send(0, b'\x03SET @a = 1')
            assert (await node.read())[1][:1] == b'\x00'

            # COM_CHANGE_USER: the session ends, nothing of it is sent on
            await node.send(0, b'\x11' + DB_USER.encode() + b'\0' + bytes([20]) + bytes(20) + b'appdb\0')
            assert await node.ended()
        finally:
            node.close()
        assert await stack.sessions.idle()
        assert stack.lane.open_sessions() == 0
    assert fake.commands == [0x0E, 0x03]
    assert fake.queries == [b'SET @a = 1']
    assert 'COM_CHANGE_USER' in caplog.text


async def test_a_split_packet_passes_intact_with_0x11_starting_its_continuation():
    # a COM_QUERY of 16 MiB + 5 bytes: two packets, the second (sequence 1)
    # starting with 0x11, which is not a command
    payload = b'\x03SET ' + b'a' * (0xFFFFFF - 5) + b'\x11tail'
    wire = frame(0, payload)
    assert wire[:4] == b'\xff\xff\xff\x00'
    assert wire[4 + 0xFFFFFF : 4 + 0xFFFFFF + 5] == b'\x05\x00\x00\x01\x11'
    fake = FakeMySql()
    async with running(fake) as stack:
        node = await RawNode.open(stack.port)
        try:
            await node.log_in()
            node.writer.write(wire)
            await node.writer.drain()
            assert (await asyncio.wait_for(read_packet(node.reader), 30.0))[1][:1] == b'\x00'

            # the next command is read as one again
            await node.send(0, b'\x0e')
            assert (await node.read())[1][:1] == b'\x00'
        finally:
            node.close()
    assert fake.queries == [payload[1:]]
    assert fake.commands == [0x03, 0x0E]


# =============================================================================
# LOGIN SLOTS
# =============================================================================


class RemoteWriter:
    """A node's writer whose peer is another machine (or unknown); it records what is written."""

    def __init__(self, peer: Optional[str]) -> None:
        self.peer = peer
        self.written = bytearray()
        self.closed = False

    def get_extra_info(self, name: str, default: Any = None) -> Any:
        if name == 'peername':
            return (self.peer, 40000) if self.peer is not None else None
        return default

    def write(self, data: bytes) -> None:
        self.written += data

    async def drain(self) -> None:
        return None

    def is_closing(self) -> bool:
        return self.closed

    def close(self) -> None:
        self.closed = True

    async def wait_closed(self) -> None:
        return None


class UntouchableLane:
    """A lane that fails the test if anything of it is used."""

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f'the lane was asked for {name}')


@pytest.mark.parametrize('peer', ['10.0.0.5', '192.168.1.9', '2001:db8::7', '::ffff:10.0.0.5', None])
async def test_a_connection_from_another_machine_is_refused_at_accept(peer):
    writer = RemoteWriter(peer)
    terminator = MySqlTerminator(UntouchableLane())  # type: ignore[arg-type]
    await terminator.handle(asyncio.StreamReader(), writer)  # type: ignore[arg-type]

    # one ERR in place of the greeting (sequence 0), then closed; no greeting ever sent
    assert bytes(writer.written) == frame(0, err_packet(1045, '28000', terminator_module.NOT_LOCAL))
    assert writer.written[4] == 0xFF
    assert writer.closed


async def test_the_pending_login_past_the_limit_cuts_the_oldest_pending_one_and_is_admitted():
    async with running(pre_proof_timeout=60.0) as stack:
        lane = stack.lane
        lane.park('authorize', {ENGINE_ID})
        proven = await RawNode.open(stack.port)
        holders: List[RawNode] = []
        try:
            # a login past its proof, parked: never evicted
            await proven.prove()
            assert await eventually(lambda: lane.waiting == 1)

            # every pending place held by a connection that never proves its engine
            for _ in range(MAX_PENDING_LOGINS):
                holder = await RawNode.open(stack.port)
                holders.append(holder)
                await holder.greeting()
            assert len(lane._pending) == MAX_PENDING_LOGINS

            # one more is admitted (greeted, and it logs in) ...
            late = await RawNode.open(stack.port)
            try:
                await late.log_in(OTHER_TOKEN)
            finally:
                late.close()

            # ... the oldest pending one was cut to make room, the next oldest was not
            assert await holders[0].ended()
            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(read_packet(holders[1].reader), 0.2)

            # and the proven login, let on, completes
            lane.let_on()
            assert await proven.read() == (2, b'\x01\x03')
            seq, ok = await proven.read()
            assert seq == 3 and ok[:1] == b'\x00'
        finally:
            proven.close()
            for holder in holders:
                holder.close()
        assert await stack.sessions.idle(15.0)
        assert not lane._pending


async def test_a_silent_client_is_cut_at_the_pre_proof_timeout():
    async with running(pre_proof_timeout=0.3) as stack:
        node = await RawNode.open(stack.port)
        loop = asyncio.get_running_loop()
        try:
            await node.greeting()
            started = loop.time()
            seq, error = await node.read()
            assert loop.time() - started < 3.0
            assert await node.ended()
        finally:
            node.close()
        assert await stack.sessions.idle()
        assert not stack.lane._pending
    assert seq == 1
    assert parse_err(error) == (1045, '28000', 'The login did not prove its engine in time')


async def test_sessions_that_relay_hold_no_login_place():
    async with running() as stack:
        lane = stack.lane
        nodes: List[RawNode] = []
        try:
            # an engine's full count of sessions, logged in and relaying
            for _ in range(MAX_ENGINE_LOGINS):
                node = await RawNode.open(stack.port)
                nodes.append(node)
                await node.log_in()
            assert await eventually(lambda: not lane._engine_gates)
            assert lane.open_sessions() == 2 * MAX_ENGINE_LOGINS

            # one more login of that engine: at once
            late = await RawNode.open(stack.port)
            nodes.append(late)
            await asyncio.wait_for(late.log_in(), 2.0)

            # and every session still relays
            for node in nodes:
                await node.send(0, b'\x0e')
                assert (await node.read())[1][:1] == b'\x00'
        finally:
            for node in nodes:
                node.close()
        assert await stack.sessions.idle()
        assert lane.open_sessions() == 0


async def test_a_login_past_its_engines_places_waits_then_completes_and_another_engine_passes():
    async with running() as stack:
        lane = stack.lane
        lane.park('authorize', {ENGINE_ID})
        parked: List[RawNode] = []
        late = other = None
        try:
            # every place of one engine held by a login in progress, parked after its proof
            for _ in range(MAX_ENGINE_LOGINS):
                node = await RawNode.open(stack.port)
                parked.append(node)
                await node.prove()
            assert await eventually(lambda: lane.waiting == MAX_ENGINE_LOGINS)

            # its next login waits for a place: not refused, not yet asked for its grant
            late = await RawNode.open(stack.port)
            await late.prove()
            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(read_packet(late.reader), 0.3)
            assert lane.authorized_for(ENGINE_ID) == MAX_ENGINE_LOGINS

            # another engine's login is not held up
            other = await RawNode.open(stack.port)
            await asyncio.wait_for(other.log_in(OTHER_TOKEN), 2.0)

            # one of the parked logins ends: the waiting one takes its place
            lane.let_on(1)
            assert await eventually(lambda: lane.authorized_for(ENGINE_ID) == MAX_ENGINE_LOGINS + 1)

            # and, let on, every one completes
            lane.let_on()
            assert await late.read() == (2, b'\x01\x03')
            assert (await late.read())[1][:1] == b'\x00'
            for node in parked:
                assert await node.read() == (2, b'\x01\x03')
                seq, ok = await node.read()
                assert seq == 3 and ok[:1] == b'\x00'
        finally:
            for node in [*parked, late, other]:
                if node is not None:
                    node.close()
        assert await stack.sessions.idle()
        assert not lane._engine_gates


async def test_a_login_whose_time_runs_out_waiting_for_a_place_gets_1040():
    async with running() as stack:
        lane = stack.lane
        lane.park('authorize', {ENGINE_ID})

        # a second listener on the same lane, with a short login timeout
        hasty = MySqlTerminator(lane, login_timeout=0.5)
        server = await asyncio.start_server(stack.sessions.wrap(hasty.handle), '127.0.0.1', 0)
        parked: List[RawNode] = []
        try:
            for _ in range(MAX_ENGINE_LOGINS):
                node = await RawNode.open(stack.port)
                parked.append(node)
                await node.prove()
            assert await eventually(lambda: lane.waiting == MAX_ENGINE_LOGINS)

            late = await RawNode.open(server.sockets[0].getsockname()[1])
            try:
                await late.prove()
                seq, error = await late.read()
            finally:
                late.close()
            assert seq == 2
            assert parse_err(error) == (1040, '08004', 'Too many logins of this engine are in progress; try again')
            assert lane.authorized_for(ENGINE_ID) == MAX_ENGINE_LOGINS

            lane.let_on()
            for node in parked:
                assert await node.read() == (2, b'\x01\x03')
                seq, ok = await node.read()
                assert seq == 3 and ok[:1] == b'\x00'
        finally:
            for node in parked:
                node.close()
            server.close()
        assert await stack.sessions.idle()
        assert not lane._engine_gates


# =============================================================================
# NOTHING SECRET IN A LOG OR AN ERROR
# =============================================================================


@needs_pymysql
@needs_cryptography
async def test_the_token_its_digest_and_the_password_reach_no_log_and_no_error(caplog, pki):
    caplog.set_level(logging.DEBUG)
    errors: List[str] = []

    # a good login over RSA full auth, then each kind of refusal
    fake = FakeMySql(auth='full', rsa_key=pki.rsa_key)
    async with running(fake) as stack:
        conn = await login(stack.port)
        await run(conn, 'SELECT ok')
        await close(conn)
        errors.append(str(await refused(stack.port, password=TOKEN + 'x')))
    async with running(FakeMySql(password='changed')) as stack:
        errors.append(str(await refused(stack.port)))
    async with running(refusal=LoginRefused('not_held', 'The engine does not hold the control')) as stack:
        errors.append(str(await refused(stack.port)))
    async with running(FakeMySql(auth='ed25519')) as stack:
        errors.append(str(await refused(stack.port)))

    logged = caplog.text + ' '.join(repr(record.args) for record in caplog.records)
    for secret in (TOKEN, DIGEST.hex(), repr(DIGEST), DB_PASSWORD, hashlib.sha256(DB_PASSWORD.encode()).hexdigest()):
        assert secret not in logged
        assert all(secret not in error for error in errors)

    # the database's own words reached the server log, never the node
    assert f"Access denied for user '{DB_USER}'" in caplog.text
    assert all(DB_USER not in error for error in errors)


# =============================================================================
# OPT-IN: A REAL MySQL (RR_TEST_MYSQL_LOGIN_DSN)
# =============================================================================

REAL_DSN = os.environ.get('RR_TEST_MYSQL_LOGIN_DSN', '')
REAL_HOSTS = ('localhost', '127.0.0.1')

#: What a name the live tests create may hold: word characters only (no
#: quote, backtick, dot or space), so it can be quoted as an identifier
_SAFE_NAME = re.compile(r'\w{1,64}')

needs_real = pytest.mark.skipif(
    not REAL_DSN or pymysql is None,
    reason='set RR_TEST_MYSQL_LOGIN_DSN (e.g. mysql://root:root@127.0.0.1:3306) to run against a real MySQL',
)


def _identifier(name: str) -> str:
    """A name the live tests made, quoted as a MySQL identifier (identifiers cannot be query parameters)."""
    assert _SAFE_NAME.fullmatch(name) and 'rocketride' not in name, name
    return '`' + name + '`'


@dataclass
class RealMySql:
    """
    One run's disposable objects on the real server, every name fresh for it.

    Attributes:
        database: The run's database, with the table ``items`` and the procedure ``two_sets``.
        unicode_database: A second database whose name is not ASCII.
        writer: An account with every right on both databases.
        reader: An account that may only read the first.
        unicode_user: An account whose name is not ASCII, with every right on the first.
        passwords: Each account's password.
    """

    host: str
    port: int
    admin: Dict[str, Any]
    database: str
    unicode_database: str
    writer: str
    reader: str
    unicode_user: str
    passwords: Dict[str, str]

    def upstream(self, user: str, tls: TlsPolicy) -> Upstream:
        address = ipaddress.ip_address(socket.gethostbyname(self.host))
        return Upstream(
            protocol='mysql',
            host=self.host,
            port=self.port,
            addresses=(address,),
            user=user,
            password=self.passwords[user],
            tls=tls,
        )

    def forget_cached_logins(self, user: str) -> None:
        """ALTER USER empties caching_sha2_password's cache for the user: its next login is a full one."""
        conn = pymysql.connect(**self.admin, autocommit=True)
        try:
            with conn.cursor() as cursor:
                for host in REAL_HOSTS:
                    cursor.execute('ALTER USER %s@%s IDENTIFIED BY %s', (user, host, self.passwords[user]))
        finally:
            conn.close()


@pytest.fixture(scope='module')
def real() -> Any:
    if not REAL_DSN or pymysql is None:
        pytest.skip('RR_TEST_MYSQL_LOGIN_DSN is not set')
    parts = urlsplit(REAL_DSN)
    host, port = parts.hostname or '127.0.0.1', parts.port or 3306
    admin = {
        'host': host,
        'port': port,
        'user': unquote(parts.username or 'root'),
        'password': unquote(parts.password or ''),
    }

    # Step 1: names of this run's own (hex from a fresh token), so another
    # run on the same server never meets them
    tag = secrets.token_hex(4)
    database, unicode_database = f'rr_login_test_{tag}', f'rr_login_test_{tag}_café'
    writer, reader, unicode_user = f'rr_login_rw_{tag}', f'rr_login_ro_{tag}', f'rr_lögin_{tag}'
    passwords = {user: secrets.token_urlsafe(18) for user in (writer, reader, unicode_user)}
    grants = (
        (writer, 'GRANT ALL PRIVILEGES ON ', database),
        (writer, 'GRANT ALL PRIVILEGES ON ', unicode_database),
        (reader, 'GRANT SELECT ON ', database),
        (unicode_user, 'GRANT ALL PRIVILEGES ON ', database),
    )

    # Step 2: create them, noting each one as it is made: only those are dropped
    made_databases: List[str] = []
    made_users: List[Tuple[str, str]] = []
    conn = pymysql.connect(**admin, autocommit=True)
    try:
        with conn.cursor() as cursor:
            for name in (database, unicode_database):
                cursor.execute('CREATE DATABASE ' + _identifier(name))
                made_databases.append(name)
            items = _identifier(database) + '.items'
            cursor.execute(
                'CREATE TABLE ' + items + ' '
                '(id INT AUTO_INCREMENT PRIMARY KEY, name VARCHAR(64) NOT NULL, qty INT NOT NULL)'
            )
            cursor.execute('INSERT INTO ' + items + " (name, qty) VALUES ('seed', 1)")
            cursor.execute(
                'CREATE PROCEDURE ' + _identifier(database) + '.two_sets() BEGIN SELECT 1 AS a; SELECT 2 AS b; END'
            )
            for user, password in passwords.items():
                for where in REAL_HOSTS:
                    cursor.execute('CREATE USER %s@%s IDENTIFIED BY %s', (user, where, password))
                    made_users.append((user, where))
            for user, grant, name in grants:
                for where in REAL_HOSTS:
                    cursor.execute(grant + _identifier(name) + '.* TO %s@%s', (user, where))
        yield RealMySql(host, port, admin, database, unicode_database, writer, reader, unicode_user, passwords)
    finally:
        # Step 3: drop each one on its own, so one failed drop leaves no
        # other object behind; the failures are reported once all are tried
        failures: List[str] = []
        drops = [('DROP DATABASE ' + _identifier(name), None) for name in made_databases]
        drops.extend(('DROP USER %s@%s', (user, where)) for user, where in made_users)
        for sql, args in drops:
            try:
                with conn.cursor() as cursor:
                    cursor.execute(sql, args)
            except Exception as error:
                failures.append(f'{sql} {args or ""}: {error!r}')
        try:
            conn.close()
        except Exception as error:
            failures.append(f'closing the admin connection: {error!r}')
        if failures:
            pytest.fail('the live fixture left objects behind:\n' + '\n'.join(failures))


@needs_real
async def test_real_select_full_auth_over_tls_then_the_fast_path(real, monkeypatch):
    # count the full-auth answers (the password and its NUL, over TLS only)
    full = []
    original = terminator_module._Channel.send
    cleartext = real.passwords[real.writer].encode() + b'\0'

    async def spy(channel: Any, payload: bytes) -> None:
        if payload == cleartext:
            full.append(channel.writer.get_extra_info('ssl_object') is not None)
        await original(channel, payload)

    monkeypatch.setattr(terminator_module._Channel, 'send', spy)
    real.forget_cached_logins(real.writer)
    async with running(upstream=real.upstream(real.writer, _unverified('require'))) as stack:
        for _ in range(2):
            conn = await login(stack.port, database=real.database)
            try:
                rows = await run(conn, 'SELECT DATABASE(), CURRENT_USER(), name FROM items ORDER BY id LIMIT 1')
                assert rows[0][0] == real.database
                assert rows[0][1].startswith(real.writer + '@')
                assert rows[0][2] == 'seed'
                cipher = await run(conn, "SHOW SESSION STATUS LIKE 'Ssl_cipher'")
                assert cipher[0][1]
            finally:
                await close(conn)

    # the first login was a full one, over TLS; the second took the fast path
    assert full == [True]


@needs_real
async def test_real_full_auth_over_rsa_without_tls(real, monkeypatch):
    calls = []
    original = terminator_module._rsa_encrypt

    def spy(password: bytes, nonce: bytes, pem: bytes) -> bytes:
        calls.append(len(pem))
        return original(password, nonce, pem)

    monkeypatch.setattr(terminator_module, '_rsa_encrypt', spy)
    real.forget_cached_logins(real.writer)
    async with running(upstream=real.upstream(real.writer, TlsPolicy('disable'))) as stack:
        conn = await login(stack.port, database=real.database)
        try:
            assert await run(conn, "SELECT name FROM items WHERE name = 'seed'") == (('seed',),)
            assert (await run(conn, "SHOW SESSION STATUS LIKE 'Ssl_cipher'"))[0][1] == ''
        finally:
            await close(conn)
    assert len(calls) == 1


@needs_real
async def test_real_executemany(real):
    rows = [(f'bulk-{index}', index) for index in range(50)]
    async with running(upstream=real.upstream(real.writer, _unverified('require'))) as stack:
        conn = await login(stack.port, database=real.database)
        try:

            def insert() -> int:
                with conn.cursor() as cursor:
                    count = cursor.executemany('INSERT INTO items (name, qty) VALUES (%s, %s)', rows)
                conn.commit()
                return count

            assert await asyncio.to_thread(insert) == 50
            total = await run(conn, "SELECT COUNT(*), SUM(qty) FROM items WHERE name LIKE 'bulk-%'")
            assert tuple(int(value) for value in total[0]) == (50, sum(range(50)))
        finally:
            await close(conn)


@needs_real
async def test_real_multiple_result_sets(real):
    async with running(upstream=real.upstream(real.writer, _unverified('require'))) as stack:
        conn = await login(stack.port, database=real.database, client_flag=PYMYSQL_CLIENT.MULTI_STATEMENTS)
        try:

            def sets(sql: str) -> List[Any]:
                out = []
                with conn.cursor() as cursor:
                    cursor.execute(sql)
                    out.append(cursor.fetchall())
                    while cursor.nextset():
                        if cursor.description is not None:
                            out.append(cursor.fetchall())
                return out

            assert await asyncio.to_thread(sets, 'SELECT 1 AS a; SELECT 2 AS b, 3 AS c') == [((1,),), ((2, 3),)]
            assert await asyncio.to_thread(sets, 'CALL two_sets()') == [((1,),), ((2,),)]
            # the connection is still in step after both
            assert await run(conn, 'SELECT 4') == ((4,),)
        finally:
            await close(conn)


@needs_real
async def test_real_read_only_user_is_refused_a_write_by_the_database(real):
    async with running(upstream=real.upstream(real.reader, _unverified('require'))) as stack:
        conn = await login(stack.port, database=real.database)
        try:
            assert (await run(conn, 'SELECT CURRENT_USER()'))[0][0].startswith(real.reader + '@')
            assert await run(conn, "SELECT name FROM items WHERE name = 'seed'") == (('seed',),)
            with pytest.raises(pymysql.err.OperationalError) as caught:
                await run(conn, "INSERT INTO items (name, qty) VALUES ('nope', 1)")
            assert caught.value.args[0] == 1142
        finally:
            await close(conn)


@needs_real
async def test_real_refusal_keeps_the_databases_number_and_logs_its_words(real, caplog):
    caplog.set_level(logging.DEBUG)
    missing = real.database + '_missing'
    async with running(upstream=real.upstream(real.writer, _unverified('require'))) as stack:
        error = await refused(stack.port, database=missing)

    # a user without rights there is told 1044 (a privileged one, 1049); the
    # node gets that number with the fixed message, the real user only in the log
    assert error[0] in (1044, 1049)
    assert error[1] == UPSTREAM_REFUSED
    assert missing in caplog.text and real.writer in caplog.text


@needs_real
async def test_real_non_ascii_database_reaches_the_database_as_named(real):
    async with running(upstream=real.upstream(real.writer, _unverified('require'))) as stack:
        conn = await login(stack.port, database=real.unicode_database)
        try:
            assert (await run(conn, 'SELECT DATABASE()'))[0][0] == real.unicode_database
        finally:
            await close(conn)
    assert stack.lane.authorized[0][2] == real.unicode_database


@needs_real
async def test_real_non_ascii_upstream_user_logs_in(real):
    real.forget_cached_logins(real.unicode_user)
    async with running(upstream=real.upstream(real.unicode_user, _unverified('require'))) as stack:
        for _ in range(2):
            # a full login, then the fast path
            conn = await login(stack.port, database=real.database)
            try:
                rows = await run(conn, 'SELECT CURRENT_USER(), DATABASE()')
                assert rows[0][0].startswith(real.unicode_user + '@')
                assert rows[0][1] == real.database
            finally:
                await close(conn)


@needs_real
async def test_real_latin1_handshake_is_refused_before_the_database(real):
    async with running(upstream=real.upstream(real.writer, _unverified('require'))) as stack:
        assert await refused(stack.port, database=real.database, charset='latin1') == (1115, UTF8_ONLY)
    assert stack.lane.authorized == []
