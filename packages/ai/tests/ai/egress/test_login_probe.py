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
A database connection's Test (postgres item 14; the old database nodes' save-time probe).

Before the conversion, db_postgres and db_mysql probed their database with
``SELECT 1`` when a pipeline was saved, and store_postgres also with
``SELECT NULL::vector`` (pgvector). A login type takes no ``test`` member:
its Test logs in through the login lane's own code, as a run does, per
database and per tier, and reports pgvector as a fact; it fails a database
for lacking pgvector only for a node that needs it.
"""

import asyncio
import ipaddress
import struct
from types import SimpleNamespace

import pytest

from ai.egress.connection_test import NEED_PGVECTOR, run_connection_test
from ai.egress.credential_types import Template, TypeTimeouts
from ai.egress.identity import Grant
from ai.egress.login import mysql as mysql_login
from ai.egress.login import postgres as postgres_login
from ai.egress.login.lane import LoginLane, LoginRefused, TlsPolicy, Upstream

from .test_login_mysql import DB_PASSWORD, DB_USER, FakeMySql

pytestmark = pytest.mark.asyncio

PASSWORD = 'pg-test-password-9e1'


# ==== A Postgres that answers queries ===================================================


def _pg(kind: bytes, body: bytes) -> bytes:
    return kind + struct.pack('!I', len(body) + 4) + body


def _pg_error(sqlstate: str, text: str) -> bytes:
    fields = b''.join(
        code + value.encode() + b'\x00' for code, value in ((b'S', 'ERROR'), (b'C', sqlstate), (b'M', text))
    )
    return _pg(b'E', fields + b'\x00')


class PgDatabase:
    """A Postgres for one test: trust or a refused login, then SELECT 1, and the vector type when pgvector is in."""

    def __init__(self, *, pgvector: bool = True, refuse: bool = False, deny_select: bool = False):
        self.pgvector = pgvector
        self.refuse = refuse
        self.deny_select = deny_select
        self.startups = []
        self.queries = []
        self.terminated = 0
        self.port = 0

    async def start(self):
        self.server = await asyncio.start_server(self._serve, '127.0.0.1', 0)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    async def _serve(self, reader, writer):
        try:
            while True:
                length = struct.unpack('!I', await reader.readexactly(4))[0]
                body = await reader.readexactly(length - 4)
                if struct.unpack('!I', body[:4])[0] == 80877103:  # SSLRequest: no TLS here
                    writer.write(b'N')
                    continue
                break
            parts = body[4:].split(b'\x00')
            self.startups.append(dict(zip(parts[0::2], parts[1::2])))
            if self.refuse:
                writer.write(_pg_error('28P01', 'password authentication failed for user "secret-user"'))
                await writer.drain()
                return
            writer.write(_pg(b'R', struct.pack('!I', 0)) + _pg(b'Z', b'I'))
            await writer.drain()
            while True:
                kind = await reader.readexactly(1)
                length = struct.unpack('!I', await reader.readexactly(4))[0]
                payload = await reader.readexactly(length - 4)
                if kind == b'X':
                    self.terminated += 1
                    return
                sql = payload.rstrip(b'\x00')
                self.queries.append(sql)
                if sql == b'SELECT 1' and self.deny_select:
                    writer.write(_pg_error('42501', 'permission denied for user "secret-user"') + _pg(b'Z', b'I'))
                elif b'vector' in sql and not self.pgvector:
                    writer.write(_pg_error('42704', 'type "vector" does not exist') + _pg(b'Z', b'I'))
                else:
                    writer.write(_pg(b'C', b'SELECT 1\x00') + _pg(b'Z', b'I'))
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()


def _upstream(protocol, port, user, password, database='sales'):
    return Upstream(
        protocol,
        '127.0.0.1',
        port,
        (ipaddress.ip_address('127.0.0.1'),),
        user,
        password,
        database,
        TlsPolicy('disable'),
    )


async def _open(upstream):
    return await asyncio.open_connection('127.0.0.1', upstream.port)


async def _settled(condition, seconds=2.0):
    """Wait for the stand-in database to have seen what the client already sent."""
    for _ in range(int(seconds / 0.01)):
        if condition():
            return True
        await asyncio.sleep(0.01)
    return condition()


# ==== The probes =========================================================================


async def test_the_postgres_probe_logs_in_runs_each_statement_and_logs_out():
    database = await PgDatabase(pgvector=False).start()
    states = await postgres_login.probe(
        _open, _upstream('postgres', database.port, 'app', PASSWORD), [b'SELECT 1', b'SELECT NULL::vector']
    )
    assert states == [None, '42704']
    assert database.startups[0][b'user'] == b'app' and database.startups[0][b'database'] == b'sales'
    assert database.startups[0][b'application_name'] == b'rocketride-connection-test'
    assert database.queries == [b'SELECT 1', b'SELECT NULL::vector']
    assert await _settled(lambda: database.terminated == 1)


async def test_a_refused_postgres_login_is_named_in_the_lanes_words_never_the_databases():
    database = await PgDatabase(refuse=True).start()
    with pytest.raises(LoginRefused) as refused:
        await postgres_login.probe(_open, _upstream('postgres', database.port, 'app', PASSWORD), [b'SELECT 1'])
    assert refused.value.code == 'login_refused' and 'SQLSTATE 28P01' in refused.value.message
    assert 'secret-user' not in refused.value.message


# (caching_sha2's full exchange over cleartext needs the server's RSA key: the lane's own tests cover it)
@pytest.mark.parametrize('auth', ['fast', 'native'])
async def test_the_mysql_probe_logs_in_as_a_run_does_and_runs_select_1(auth):
    database = FakeMySql(auth=auth)
    server = await asyncio.start_server(database.serve, '127.0.0.1', 0)
    port = server.sockets[0].getsockname()[1]
    async with server:
        states = await mysql_login.probe(_open, _upstream('mysql', port, DB_USER, DB_PASSWORD), [b'SELECT 1'])
    assert states == [None] and database.queries == [b'SELECT 1'] and database.quits == 1
    assert database.seen[0]['database'] == 'sales'


async def test_a_refused_mysql_login_is_named_by_number_and_sqlstate_only():
    database = FakeMySql(auth='reject', error=(1045, '28000', "Access denied for user 'secret-user'"))
    server = await asyncio.start_server(database.serve, '127.0.0.1', 0)
    port = server.sockets[0].getsockname()[1]
    async with server:
        with pytest.raises(LoginRefused) as refused:
            await mysql_login.probe(_open, _upstream('mysql', port, DB_USER, DB_PASSWORD), [b'SELECT 1'])
    assert refused.value.code == 'login_refused'
    assert refused.value.message == 'The database refused the login (1045, SQLSTATE 28000)'


# ==== The Test, per database and tier ====================================================


def _login_type(protocol='postgres', read_tier=True):
    login = SimpleNamespace(user=Template.parse('$user', 'user'), password=Template.parse('$password', 'password'))
    read = SimpleNamespace(
        user=Template.parse('$readUser', 'readUser'), password=Template.parse('$readPassword', 'readPassword')
    )
    return SimpleNamespace(
        name=protocol, protocol=protocol, login=login, read_tier=read if read_tier else None, timeouts=TypeTimeouts()
    )


class TestLane(LoginLane):
    """The real upstream_for and open, every name resolving to this machine."""

    __test__ = False

    def __init__(self):
        super().__init__(
            None,
            None,
            allow_private=True,
            hosted=False,
            resolver=lambda host, port, *a, **k: [(2, 1, 6, '', ('127.0.0.1', port))],
        )  # type: ignore[arg-type]


def _grants(port, fields, protocol='postgres'):
    async def grant_for(database):
        return Grant(
            '=control/' + '0' * 32,
            'connection-test',
            protocol,
            f'{protocol}://127.0.0.1:{port}',
            {},
            fields=fields,
            targets=(database,),
        )

    return grant_for


async def _run(database, fields, ctype=None, needs=(), targets=('sales',)):
    return await run_connection_test(
        ctype or _login_type(),
        targets,
        grant_for=_grants(database.port, fields),
        client=None,
        lane=TestLane(),
        needs=needs,
    )


async def test_each_database_is_tested_as_the_connections_user_and_pgvector_reported():
    database = await PgDatabase(pgvector=False).start()
    answer = await _run(database, {'user': 'app', 'password': PASSWORD}, targets=('write', 'sales', 'hr'))
    # the tier names are no database; no read-only user, so no read tier to test
    assert [(r['scope'], r['tier'], r['ok'], r['pgvector']) for r in answer['results']] == [
        ('sales', 'write', True, False),
        ('hr', 'write', True, False),
    ]
    assert answer['ok'] is True
    assert (
        answer['results'][0]['message'] == "the connection's user logged in and ran SELECT 1; pgvector is not installed"
    )


async def test_a_node_that_needs_pgvector_fails_a_database_without_it():
    database = await PgDatabase(pgvector=False).start()
    answer = await _run(database, {'user': 'app', 'password': PASSWORD}, needs=(NEED_PGVECTOR,))
    (result,) = answer['results']
    assert (result['ok'], result['code'], result['message']) == (
        False,
        'no_pgvector',
        'pgvector is not installed in sales',
    )
    assert answer['ok'] is False
    # with it installed, the same node passes
    ready = await PgDatabase(pgvector=True).start()
    assert (await _run(ready, {'user': 'app', 'password': PASSWORD}, needs=(NEED_PGVECTOR,)))['ok'] is True


async def test_a_read_only_user_is_tested_apart_and_a_refused_one_fails_the_test():
    database = await PgDatabase().start()
    fields = {'user': 'app', 'password': PASSWORD, 'readUser': 'reader', 'readPassword': 'r-pass'}
    answer = await _run(database, fields)
    assert [(r['tier'], r['ok']) for r in answer['results']] == [('write', True), ('read', True)]
    assert [s[b'user'] for s in database.startups] == [b'app', b'reader']
    refusing = await PgDatabase(refuse=True).start()
    refused = await _run(refusing, fields)
    assert [(r['tier'], r['ok'], r['refusal']) for r in refused['results']] == [
        ('write', False, 'login_refused'),
        ('read', False, 'login_refused'),
    ]


async def test_a_connection_with_no_user_is_refused_by_the_lane_and_a_list_with_no_database_says_so():
    database = await PgDatabase().start()
    answer = await _run(database, {})
    assert (answer['results'][0]['refusal'], answer['ok']) == ('no_login', False)
    empty = await _run(database, {'user': 'app', 'password': PASSWORD}, targets=('read', 'write'))
    assert (empty['available'], empty['message']) == (
        True,
        'The postgres connection lists no database to test: list one',
    )


async def test_a_mysql_connection_is_tested_with_select_1_and_no_pgvector():
    database = FakeMySql(auth='fast')
    server = await asyncio.start_server(database.serve, '127.0.0.1', 0)
    port = server.sockets[0].getsockname()[1]
    async with server:
        answer = await run_connection_test(
            _login_type('mysql', read_tier=False),
            ['sales'],
            grant_for=_grants(port, {'user': DB_USER, 'password': DB_PASSWORD}, protocol='mysql'),
            client=None,
            lane=TestLane(),
        )
    (result,) = answer['results']
    assert (result['ok'], result['message']) == (True, "the connection's user logged in and ran SELECT 1")
    assert 'pgvector' not in result


async def test_without_a_login_lane_a_database_test_is_not_available():
    answer = await run_connection_test(_login_type(), ['sales'], grant_for=_grants(1, {}), client=None, lane=None)
    assert answer['available'] is False and 'runs no login lane' in answer['message']


async def test_a_database_that_refuses_select_1_fails_the_test_naming_its_sqlstate(monkeypatch):
    database = await PgDatabase(deny_select=True).start()
    answer = await _run(database, {'user': 'app', 'password': PASSWORD})
    (result,) = answer['results']
    assert (result['ok'], result['code']) == (False, '42501') and answer['ok'] is False
    assert result['message'] == "the connection's user logged in, but SELECT 1 failed (SQLSTATE 42501)"
    assert 'secret-user' not in result['message']

    # MySQL the same: its ERR's SQLSTATE, never its message
    from . import test_login_mysql

    monkeypatch.setattr(
        test_login_mysql,
        'result_set',
        lambda _columns, _status: test_login_mysql.frame(
            1, test_login_mysql.err_packet(1142, '42000', 'denied secret-user')
        ),
    )
    mysql = FakeMySql(auth='fast')
    server = await asyncio.start_server(mysql.serve, '127.0.0.1', 0)
    port = server.sockets[0].getsockname()[1]
    async with server:
        states = await mysql_login.probe(_open, _upstream('mysql', port, DB_USER, DB_PASSWORD), [b'SELECT 1'])
    assert states == ['42000']


# ==== The lane connects direct ============================================================


async def test_a_login_goes_direct_whatever_the_proxy_variables_say(monkeypatch):
    """
    HTTPS_PROXY, HTTP_PROXY and ALL_PROXY (socks5) set: a database login still dials the checked address itself.

    Pinned on purpose: libpq, PyMySQL and mysql-connector never read a proxy
    variable, so before the conversion a login went direct; tunnelling it
    would refuse logins that work (a proxy allowing CONNECT to 443 only, as
    Squid's default does; a socks5 ALL_PROXY set for other tools). The HTTP
    and gRPC relays honour the proxy; the login lane does not.
    """
    import ai.egress.login.lane as lane_module

    for name in ('HTTPS_PROXY', 'https_proxy', 'HTTP_PROXY', 'http_proxy'):
        monkeypatch.setenv(name, 'http://127.0.0.1:9')
    monkeypatch.setenv('ALL_PROXY', 'socks5://127.0.0.1:9')
    monkeypatch.delenv('NO_PROXY', raising=False)
    monkeypatch.delenv('no_proxy', raising=False)

    database = await PgDatabase().start()
    dialled = []
    real_open = asyncio.open_connection

    async def open_connection(host, port, *args, **kwargs):
        # The lane's dial, recorded, then sent to the stand-in database on this machine
        dialled.append((host, port))
        return await real_open('127.0.0.1', database.port, *args, **kwargs)

    monkeypatch.setattr(lane_module.asyncio, 'open_connection', open_connection)

    class PublicLane(LoginLane):
        """Every name resolves to a public address: one the relays would send through the proxy."""

        __test__ = False

        def __init__(self):
            super().__init__(
                None,
                None,
                allow_private=False,
                hosted=False,
                resolver=lambda host, port, *a, **k: [(2, 1, 6, '', ('93.184.216.34', port))],
            )  # type: ignore[arg-type]

    async def grant_for(scope):
        return Grant(
            '=control/' + '0' * 32,
            'connection-test',
            'postgres',
            'postgres://db.example.com:5432',
            {},
            fields={'user': 'app', 'password': PASSWORD},
            targets=(scope,),
        )

    answer = await run_connection_test(
        _login_type(read_tier=False), ('sales',), grant_for=grant_for, client=None, lane=PublicLane()
    )
    assert answer['ok'] is True, answer
    # The checked address itself, on the database's port: never the proxy's 127.0.0.1:9
    assert dialled == [('93.184.216.34', 5432)]
