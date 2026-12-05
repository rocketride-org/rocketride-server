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
import contextlib
import ipaddress
import socket
import struct
from types import SimpleNamespace

import pytest

from ai.egress.connection_test import NEED_PGVECTOR, PGVECTOR_CHECK, run_connection_test
from ai.egress.credential_types import Template, TypeTimeouts
from ai.egress.identity import Grant, IdentityError
from ai.egress.login import mysql as mysql_login
from ai.egress.login import postgres as postgres_login
from ai.egress.login.lane import LoginLane, LoginRefused, TlsPolicy, Upstream

from .test_login_mysql import DB_PASSWORD, DB_USER, FakeMySql

pytestmark = pytest.mark.asyncio

PASSWORD = 'pg-test-password-9e1'

#: What the running test holds open: its stand-in databases' listeners and the ports it keeps refused
_HELD = []


@pytest.fixture(autouse=True)
async def _close_what_the_test_held():
    """Every listener and held port a test took is closed after it, whether it passed or failed."""
    yield
    while _HELD:
        _HELD.pop().close()


# ==== A Postgres that answers queries ===================================================


def _pg(kind: bytes, body: bytes) -> bytes:
    return kind + struct.pack('!I', len(body) + 4) + body


def _pg_error(sqlstate: str, text: str) -> bytes:
    fields = b''.join(
        code + value.encode() + b'\x00' for code, value in ((b'S', 'ERROR'), (b'C', sqlstate), (b'M', text))
    )
    return _pg(b'E', fields + b'\x00')


class PgDatabase:
    """
    A Postgres for one test: trust or a refused login, then SELECT 1, and the vector type when pgvector is in.

    ``refusal`` is the refused login's SQLSTATE; ``vector_error`` the one the
    vector query fails with when pgvector is out (``42704``: no such type).
    ``foreign_vector``: the type named ``vector`` on the login's search_path is
    an application's own, no pgvector: a cast to it runs, and a check of the
    extension it belongs to finds none (``42704``). ``refuse_first``: the
    first login refused with that SQLSTATE, every later one taken.
    ``stall_vector``: the vector query is never answered (the connection held
    until the probe closes it). ``watch``,
    when set, is called as each startup and each query arrives, before the
    answer: the probe is waiting on it then.
    """

    def __init__(
        self,
        *,
        pgvector: bool = True,
        refuse: bool = False,
        deny_select: bool = False,
        params: dict = None,
        refusal: str = '28P01',
        vector_error: str = '42704',
        foreign_vector: bool = False,
        refuse_first: str = None,
        stall_vector: bool = False,
    ):
        self.params = params or {}
        self.stall_vector = stall_vector
        self.pgvector = pgvector
        self.refuse = refuse
        self.refusal = refusal
        self.vector_error = vector_error
        self.foreign_vector = foreign_vector
        self.refuse_first = refuse_first
        self.deny_select = deny_select
        self.watch = None
        self.startups = []
        self.queries = []
        self.terminated = 0
        self.port = 0

    async def start(self):
        self.server = await asyncio.start_server(self._serve, '127.0.0.1', 0)
        _HELD.append(self.server)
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
            if self.watch is not None:
                self.watch()
            if self.refuse_first is not None and len(self.startups) == 1:
                writer.write(_pg_error(self.refuse_first, 'the database system is starting up'))
                await writer.drain()
                return
            if self.refuse:
                writer.write(_pg_error(self.refusal, 'password authentication failed for user "secret-user"'))
                await writer.drain()
                return
            status = b''.join(
                _pg(b'S', name.encode() + b'\x00' + value.encode() + b'\x00') for name, value in self.params.items()
            )
            writer.write(_pg(b'R', struct.pack('!I', 0)) + status + _pg(b'Z', b'I'))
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
                if self.watch is not None:
                    self.watch()
                # An application's vector: a check that asks which extension the type is of finds none
                foreign = self.foreign_vector and b'pg_extension' in sql
                if b'vector' in sql and self.stall_vector:
                    # No answer, ever: held until the probe gives up and closes
                    await reader.read()
                    return
                if sql == b'SELECT 1' and self.deny_select:
                    writer.write(_pg_error('42501', 'permission denied for user "secret-user"') + _pg(b'Z', b'I'))
                elif b'vector' in sql and (not self.pgvector or foreign):
                    writer.write(_pg_error(self.vector_error, 'type "vector" does not exist') + _pg(b'Z', b'I'))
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


async def _derive(work):
    return await asyncio.get_running_loop().run_in_executor(None, work)


def _no_bound(upstream):
    """No host bound of its own: the test's own time bounds it."""
    return None


#: The lane's doors a probe uses, without a lane: open on this machine, derive on the pool, no per-host bound
_DIRECT = SimpleNamespace(open=_open, derive=_derive, host_bound=_no_bound)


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
        _DIRECT, _upstream('postgres', database.port, 'app', PASSWORD), [b'SELECT 1', b'SELECT NULL::vector']
    )
    assert states == [None, '42704']
    assert database.startups[0][b'user'] == b'app' and database.startups[0][b'database'] == b'sales'
    assert database.startups[0][b'application_name'] == b'rocketride-connection-test'
    assert database.queries == [b'SELECT 1', b'SELECT NULL::vector']
    assert await _settled(lambda: database.terminated == 1)


async def test_a_refused_postgres_login_is_named_in_the_lanes_words_never_the_databases():
    database = await PgDatabase(refuse=True).start()
    with pytest.raises(LoginRefused) as refused:
        await postgres_login.probe(_DIRECT, _upstream('postgres', database.port, 'app', PASSWORD), [b'SELECT 1'])
    assert refused.value.code == 'login_refused' and 'SQLSTATE 28P01' in refused.value.message
    assert 'secret-user' not in refused.value.message


async def test_a_postgres_probe_cancelled_while_its_host_stalls_mid_login_closes_its_socket():
    """The Test's own time cancels a probe whose host took the connection and then said nothing: no socket is left."""
    stalled = asyncio.Event()

    async def stall(reader, writer):
        try:
            # The startup's length and protocol: the probe is past its connect and waits for the login's answer
            await reader.readexactly(8)
            stalled.set()
            await reader.read()
        except (asyncio.IncompleteReadError, ConnectionError, OSError):
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(stall, '127.0.0.1', 0)
    port = server.sockets[0].getsockname()[1]
    opened = []

    async def open_(upstream):
        reader, writer = await _open(upstream)
        opened.append(writer)
        return reader, writer

    lane = SimpleNamespace(open=open_, derive=_derive, host_bound=_no_bound)
    login = None
    try:
        login = asyncio.ensure_future(
            postgres_login.probe(lane, _upstream('postgres', port, 'app', PASSWORD), [b'SELECT 1'])
        )
        await asyncio.wait_for(stalled.wait(), 5)
        login.cancel()
        with pytest.raises(asyncio.CancelledError):
            await login
        (writer,) = opened
        assert writer.is_closing()
    finally:
        # A setup that failed (the probe sent too little, the wait timed out) leaves neither the probe
        # running nor its connection open: cancelled and awaited, and any writer it opened closed
        if login is not None and not login.done():
            login.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await login
        for writer in opened:
            if not writer.is_closing():
                writer.close()
        server.close()


# (caching_sha2's full exchange over cleartext needs the server's RSA key: the lane's own tests cover it)
@pytest.mark.parametrize('auth', ['fast', 'native'])
async def test_the_mysql_probe_logs_in_as_a_run_does_and_runs_select_1(auth):
    database = FakeMySql(auth=auth)
    server = await asyncio.start_server(database.serve, '127.0.0.1', 0)
    port = server.sockets[0].getsockname()[1]
    async with server:
        states = await mysql_login.probe(_DIRECT, _upstream('mysql', port, DB_USER, DB_PASSWORD), [b'SELECT 1'])
        # The probe sends COM_QUIT and closes without waiting: the stand-in reads it in its own time
        assert await _settled(lambda: database.quits == 1)
    assert states == [None] and database.queries == [b'SELECT 1'] and database.quits == 1
    assert database.seen[0]['database'] == 'sales'


async def test_a_refused_mysql_login_is_named_by_number_and_sqlstate_only():
    database = FakeMySql(auth='reject', error=(1045, '28000', "Access denied for user 'secret-user'"))
    server = await asyncio.start_server(database.serve, '127.0.0.1', 0)
    port = server.sockets[0].getsockname()[1]
    async with server:
        with pytest.raises(LoginRefused) as refused:
            await mysql_login.probe(_DIRECT, _upstream('mysql', port, DB_USER, DB_PASSWORD), [b'SELECT 1'])
    assert refused.value.code == 'login_refused'
    assert refused.value.message == 'The database refused the login (1045, SQLSTATE 28000)'


async def test_a_mysql_statement_is_read_to_its_end_and_an_error_in_place_of_its_rows_fails_it(monkeypatch):
    # The result set's header, its column and their EOF came; then an ERR where the rows would be
    from . import test_login_mysql

    eof = b'\xfe' + struct.pack('<HH', 0, test_login_mysql.SERVER_STATUS)
    # Each statement's own SQLSTATE: a probe that reused the first's would not pass
    sqlstates = {b'1': '70100', b'2': 'HY008'}
    monkeypatch.setattr(
        test_login_mysql,
        'result_set',
        lambda value, _status: (
            test_login_mysql.frame(1, test_login_mysql.lenenc(1))
            + test_login_mysql.frame(2, test_login_mysql.lenenc_str(b'def'))
            + test_login_mysql.frame(3, eof)
            + test_login_mysql.frame(
                4, test_login_mysql.err_packet(1317, sqlstates[value], 'interrupted for secret-user')
            )
        ),
    )
    database = FakeMySql(auth='fast')
    server = await asyncio.start_server(database.serve, '127.0.0.1', 0)
    port = server.sockets[0].getsockname()[1]
    async with server:
        states = await mysql_login.probe(
            _DIRECT, _upstream('mysql', port, DB_USER, DB_PASSWORD), [b'SELECT 1', b'SELECT 2']
        )
        assert await _settled(lambda: database.quits == 1)
    # Each statement judged on its own whole answer: the second never takes the first's leftovers
    assert states == ['70100', 'HY008'] and database.queries == [b'SELECT 1', b'SELECT 2'] and database.quits == 1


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


def _grants(port, fields, protocol='postgres', *, tiers=('write', 'read'), databases=None):
    """A connection's grants as its keyring row gives them: the tiers its scopes allow, the databases it lists."""

    async def grant_for(database, tier=None):
        if tier is not None and tier not in tiers:
            raise IdentityError(403, 'scope_not_granted', f'The {protocol} connection does not allow {tier}')
        return Grant(
            '=control/' + '0' * 32,
            'connection-test',
            protocol,
            f'{protocol}://127.0.0.1:{port}',
            {},
            scopes=(tier,) if tier else (),
            fields=fields,
            targets=(database,) if databases is None or database in databases else (),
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
    # Each row's database is the one its login asked for on the wire, not only its label
    assert [startup[b'database'] for startup in database.startups] == [b'sales', b'hr']
    assert answer['results'][0]['message'] == (
        "the connection's user logged in and ran SELECT 1; pgvector is not installed, or not on the search_path"
    )


async def test_a_node_that_needs_pgvector_fails_a_database_without_it():
    database = await PgDatabase(pgvector=False).start()
    answer = await _run(database, {'user': 'app', 'password': PASSWORD}, needs=(NEED_PGVECTOR,))
    (result,) = answer['results']
    assert (result['ok'], result['code'], result['message']) == (
        False,
        'no_pgvector',
        'pgvector is not installed in sales, or not on the search_path',
    )
    assert answer['ok'] is False
    # with it installed, the same node passes
    ready = await PgDatabase(pgvector=True).start()
    assert (await _run(ready, {'user': 'app', 'password': PASSWORD}, needs=(NEED_PGVECTOR,)))['ok'] is True


async def test_a_vector_check_that_fails_for_another_reason_is_no_word_that_pgvector_is_missing():
    # 57014 (query_canceled): the check did not finish; a node that needs pgvector still fails, told so
    database = await PgDatabase(pgvector=False, vector_error='57014').start()
    answer = await _run(database, {'user': 'app', 'password': PASSWORD}, needs=(NEED_PGVECTOR,))
    (result,) = answer['results']
    assert (result['ok'], result['code'], result['message']) == (
        False,
        '57014',
        'pgvector could not be checked in sales (SQLSTATE 57014)',
    )
    assert 'pgvector' not in result and answer['ok'] is False
    # For a connection's own Test, a fact reported, no failure; and no pgvector field, which would say it is missing
    own = await _run(database, {'user': 'app', 'password': PASSWORD})
    assert own['ok'] is True
    assert own['results'][0]['message'].endswith('pgvector could not be checked (SQLSTATE 57014)')
    assert 'pgvector' not in own['results'][0]


async def test_a_vector_type_that_is_not_the_vector_extensions_is_no_pgvector():
    # An application's own type named vector on the search_path: a cast to it runs, but no node's vector works
    database = await PgDatabase(foreign_vector=True).start()
    needed = await _run(database, {'user': 'app', 'password': PASSWORD}, needs=(NEED_PGVECTOR,))
    (result,) = needed['results']
    assert (result['ok'], result['code'], result['pgvector']) == (False, 'no_pgvector', False)
    own = await _run(database, {'user': 'app', 'password': PASSWORD})
    assert own['ok'] is True and own['results'][0]['pgvector'] is False
    # Checked by the name a node uses, unqualified, and by the extension that type belongs to
    assert database.queries[-1] == PGVECTOR_CHECK
    assert b"'vector'::pg_catalog.regtype" in PGVECTOR_CHECK and b"e.extname = 'vector'" in PGVECTOR_CHECK

    # pgvector's own type passes as before
    ready = await PgDatabase().start()
    answer = await _run(ready, {'user': 'app', 'password': PASSWORD}, needs=(NEED_PGVECTOR,))
    assert answer['ok'] is True and answer['results'][0]['pgvector'] is True


async def test_a_vector_check_cut_off_by_the_tests_time_keeps_the_logins_verdict(monkeypatch):
    """SELECT 1 answered, then the pgvector check never did: the login passed, and only a node that needs pgvector fails."""
    import ai.egress.connection_test as connection_test

    monkeypatch.setattr(connection_test, 'TEST_TOTAL', 0.5)
    database = await PgDatabase(stall_vector=True).start()
    fields = {'user': 'app', 'password': PASSWORD}
    own = await _run(database, fields, ctype=_login_type(read_tier=False))
    (result,) = own['results']
    assert (own['ok'], result['ok']) == (True, True)
    assert (
        result['message'] == "the connection's user logged in and ran SELECT 1; pgvector could not be checked in time"
    )
    # No pgvector field: the check said neither that it is installed nor that it is missing
    assert 'pgvector' not in result
    assert database.queries == [b'SELECT 1', PGVECTOR_CHECK]

    needed = await _run(database, fields, ctype=_login_type(read_tier=False), needs=(NEED_PGVECTOR,))
    (result,) = needed['results']
    assert (needed['ok'], result['ok'], result['code']) == (False, False, 'timed_out')
    assert result['message'] == 'pgvector could not be checked in sales in time'
    assert 'pgvector' not in result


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
        states = await mysql_login.probe(_DIRECT, _upstream('mysql', port, DB_USER, DB_PASSWORD), [b'SELECT 1'])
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

    async def grant_for(scope, tier=None):
        return Grant(
            '=control/' + '0' * 32,
            'connection-test',
            'postgres',
            'postgres://db.example.com:5432',
            {},
            scopes=(tier,) if tier else (),
            fields={'user': 'app', 'password': PASSWORD},
            targets=(scope,),
        )

    answer = await run_connection_test(
        _login_type(read_tier=False), ('sales',), grant_for=grant_for, client=None, lane=PublicLane()
    )
    assert answer['ok'] is True, answer
    # The checked address itself, on the database's port: never the proxy's 127.0.0.1:9
    assert dialled == [('93.184.216.34', 5432)]


# ==== The run's own decision: databases and tiers (B1, B2) ====================================


async def test_a_database_the_connection_does_not_list_is_refused_in_the_runs_words_with_no_login():
    """B1: a member who may use a connection listing sales cannot probe payroll through its Test."""
    database = await PgDatabase().start()
    answer = await run_connection_test(
        _login_type(read_tier=False),
        ('payroll',),
        grant_for=_grants(database.port, {'user': 'app', 'password': PASSWORD}, databases=('sales',)),
        client=None,
        lane=TestLane(),
    )
    (result,) = answer['results']
    assert (result['ok'], result['refusal']) == (False, 'database_not_allowed')
    assert result['message'] == "The connection does not allow the database 'payroll'"
    # Nothing reached the database: no existence, no pgvector, read through the connection's user
    assert database.startups == [] and database.queries == []


async def test_a_tier_the_connections_scopes_do_not_allow_is_not_logged_in_on():
    """B2: a connection allowing read only: its read-only user is tested; its write user never logs in."""
    database = await PgDatabase().start()
    fields = {'user': 'app', 'password': PASSWORD, 'readUser': 'reader', 'readPassword': 'r-pass'}
    answer = await run_connection_test(
        _login_type(),
        ('sales',),
        grant_for=_grants(database.port, fields, tiers=('read',)),
        client=None,
        lane=TestLane(),
    )
    assert [(r['tier'], r['ok'], r.get('code')) for r in answer['results']] == [
        ('read', True, None),
        ('write', True, 'tier_not_allowed'),
    ]
    assert answer['results'][1]['message'] == "Write logins are not allowed by the connection's scopes: not tested"
    assert [startup[b'user'] for startup in database.startups] == [b'reader']

    # Neither tier: a run's login would be refused, so the Test fails, with no login
    none = await run_connection_test(
        _login_type(), ('sales',), grant_for=_grants(database.port, fields, tiers=()), client=None, lane=TestLane()
    )
    (result,) = none['results']
    assert (none['ok'], result['refusal']) == (False, 'no_scope')
    assert [startup[b'user'] for startup in database.startups] == [b'reader']


async def test_a_connection_allowing_only_read_logins_with_no_read_only_user_fails_its_test():
    # No run could log in: write is not allowed and read has no user, so the Test never passes with no login
    database = await PgDatabase().start()
    answer = await run_connection_test(
        _login_type(),
        ('sales',),
        grant_for=_grants(database.port, {'user': 'app', 'password': PASSWORD}, tiers=('read',)),
        client=None,
        lane=TestLane(),
    )
    assert answer['ok'] is False
    assert [(r['tier'], r['ok'], r.get('refusal') or r.get('code')) for r in answer['results']] == [
        ('read', False, 'no_read_user'),
        ('write', True, 'tier_not_allowed'),
    ]
    assert database.startups == []

    # With write allowed, a missing read-only user is still no tier to test
    both = await run_connection_test(
        _login_type(),
        ('sales',),
        grant_for=_grants(database.port, {'user': 'app', 'password': PASSWORD}),
        client=None,
        lane=TestLane(),
    )
    assert both['ok'] is True and [r['tier'] for r in both['results']] == ['write']


# ==== One door for a Test's login (B3) ======================================================


async def test_a_tests_scram_derives_in_the_lanes_one_pool():
    """B3: the probe's key derivation goes through the lane's derive (its MAX_DERIVATIONS semaphore), not around it."""
    from .test_login_postgres import UPSTREAM_PASSWORD, FakePostgres

    server = await FakePostgres('scram').start()
    derived = []

    async def derive(work):
        derived.append(work)
        return await _derive(work)

    upstream = _upstream('postgres', server.port, 'app', UPSTREAM_PASSWORD)
    try:
        states = await postgres_login.probe(
            SimpleNamespace(open=_open, derive=derive, host_bound=_no_bound), upstream, []
        )
    finally:
        server.close()
    assert states == [] and len(derived) == 1


async def test_every_tests_login_holds_the_lanes_gate_as_a_runs_does():
    """B3: a Test's login waits for a place under the lane's gate (one for every Test), as a run's holds its engine's."""
    database = await PgDatabase().start()
    gated, held, dialled = [], [], []

    class GatedLane(TestLane):
        __test__ = False

        @contextlib.asynccontextmanager
        async def engine_login(self, engine_id):
            gated.append(engine_id)
            async with super().engine_login(engine_id):
                held.append(engine_id)
                try:
                    yield
                finally:
                    held.remove(engine_id)

        async def open(self, upstream):
            # What the gate holds as the probe dials: a place taken, never the context made and left unentered
            dialled.append(list(held))
            return await super().open(upstream)

    # And what it holds later, past the dial: as the database reads the startup (the probe then waits on
    # its login's answer) and each statement. A gate let go once the socket is up would show here
    during = []
    database.watch = lambda: during.append(list(held))
    await run_connection_test(
        _login_type(read_tier=False),
        ('sales', 'hr'),
        grant_for=_grants(database.port, {'user': 'app', 'password': PASSWORD}),
        client=None,
        lane=GatedLane(),
    )
    assert gated == ['connection-test', 'connection-test']
    assert dialled == [['connection-test'], ['connection-test']] and held == []
    # Per database: its startup, SELECT 1 and the pgvector check, each with the place still taken
    assert during == [['connection-test']] * 6


async def test_a_test_that_runs_out_of_time_waiting_for_a_place_says_so_not_that_the_database_was_slow(monkeypatch):
    """Every place under the gate held past the Test's time: no dial, and no word that the database did not answer."""
    import ai.egress.connection_test as connection_test

    monkeypatch.setattr(connection_test, 'TEST_TOTAL', 0.5)
    database = await PgDatabase().start()
    fields = {'user': 'app', 'password': PASSWORD}

    class FullLane(TestLane):
        """Other Tests hold every place: a login waits for one, and none comes free."""

        __test__ = False

        @contextlib.asynccontextmanager
        async def engine_login(self, engine_id):
            await asyncio.Event().wait()
            yield

    answer = await run_connection_test(
        _login_type(read_tier=False), ('sales',), grant_for=_grants(database.port, fields), client=None, lane=FullLane()
    )
    (result,) = answer['results']
    assert (result['ok'], result['code']) == (False, 'timed_out')
    assert result['message'] == 'The Test ran out of time waiting for a place to log in'
    assert database.startups == []

    # A login that took its place and dialled a database that never answers: that one did not answer
    stalled = await _stalling_server()
    _HELD.append(stalled)
    slow = await run_connection_test(
        _login_type(read_tier=False),
        ('sales',),
        grant_for=_grants(stalled.sockets[0].getsockname()[1], fields),
        client=None,
        lane=TestLane(),
    )
    (result,) = slow['results']
    assert (result['code'], result['message']) == ('timed_out', 'The database did not answer in time')


# ==== A host list, walked as a run walks it ==================================================


def _dead_port():
    """A port bound and never listened on, held until the test ends: a dial is refused, no other listener takes it."""
    held = socket.socket()
    held.bind(('127.0.0.1', 0))
    _HELD.append(held)
    return held.getsockname()[1]


def _hosts_grants(ports, fields, attrs=None):
    """A postgres connection listing several hosts (each this machine, on its own port)."""

    async def grant_for(database, tier=None):
        return Grant(
            '=control/' + '0' * 32,
            'connection-test',
            'postgres',
            'postgres://' + ','.join(f'127.0.0.1:{port}' for port in ports),
            {},
            scopes=(tier,) if tier else (),
            fields={**fields, **({'targetSessionAttrs': attrs} if attrs else {})},
            targets=(database,),
        )

    return grant_for


async def test_a_host_list_is_walked_and_the_answer_names_the_host_that_answered():
    """The first host does not answer: the Test goes on to the next, as a run's login does, and says so."""
    database = await PgDatabase().start()
    dead = _dead_port()
    answer = await run_connection_test(
        _login_type(read_tier=False),
        ('sales',),
        grant_for=_hosts_grants([dead, database.port], {'user': 'app', 'password': PASSWORD}),
        client=None,
        lane=TestLane(),
    )
    (result,) = answer['results']
    assert answer['ok'] is True
    assert result['message'] == (
        f"the connection's user, on 127.0.0.1:{database.port}, logged in and ran SELECT 1; pgvector is installed"
        f' (skipped 127.0.0.1:{dead}: The database at 127.0.0.1:{dead} does not answer)'
    )


async def test_a_host_that_is_not_the_server_asked_for_is_passed_over_as_a_run_passes_it():
    """A connection asking for read-write: a standby answers first and is skipped; the primary is tested."""
    standby = await PgDatabase(params={'in_hot_standby': 'on', 'default_transaction_read_only': 'on'}).start()
    primary = await PgDatabase(params={'in_hot_standby': 'off', 'default_transaction_read_only': 'off'}).start()
    answer = await run_connection_test(
        _login_type(read_tier=False),
        ('sales',),
        grant_for=_hosts_grants([standby.port, primary.port], {'user': 'app', 'password': PASSWORD}, 'read-write'),
        client=None,
        lane=TestLane(),
    )
    (result,) = answer['results']
    assert answer['ok'] is True and f'on 127.0.0.1:{primary.port},' in result['message']
    assert f'skipped 127.0.0.1:{standby.port}: is not a read-write server' in result['message']
    # The statements ran on the primary only
    assert standby.queries == [] and primary.queries == [b'SELECT 1', PGVECTOR_CHECK]

    # No host is one: the run's refusal, each host's words beside it
    none = await run_connection_test(
        _login_type(read_tier=False),
        ('sales',),
        grant_for=_hosts_grants([standby.port], {'user': 'app', 'password': PASSWORD}, 'primary'),
        client=None,
        lane=TestLane(),
    )
    (result,) = none['results']
    assert result['refusal'] == 'no_suitable_host'


async def test_a_host_list_none_of_which_answers_fails_naming_each_host():
    dead, other = _dead_port(), _dead_port()
    # Both held at once: two ports, so each host's words below are its own
    assert dead != other
    answer = await run_connection_test(
        _login_type(read_tier=False),
        ('sales',),
        grant_for=_hosts_grants([dead, other], {'user': 'app', 'password': PASSWORD}),
        client=None,
        lane=TestLane(),
    )
    (result,) = answer['results']
    assert (result['ok'], result['refusal']) == (False, 'upstream_unreachable')
    assert result['message'].startswith('No host of the connection answers (skipped ')
    assert f'127.0.0.1:{dead}:' in result['message'] and f'127.0.0.1:{other}:' in result['message']


async def test_a_host_list_whose_hosts_answer_and_refuse_the_database_fails_with_that_refusal():
    # 3D000 sends the walk on, but hosts that answered and refused are no "no host answers"
    first = await PgDatabase(refuse=True, refusal='3D000').start()
    second = await PgDatabase(refuse=True, refusal='3D000').start()
    answer = await run_connection_test(
        _login_type(read_tier=False),
        ('sales',),
        grant_for=_hosts_grants([first.port, second.port], {'user': 'app', 'password': PASSWORD}),
        client=None,
        lane=TestLane(),
    )
    (result,) = answer['results']
    assert (result['ok'], result['refusal']) == (False, 'login_refused')
    assert 'SQLSTATE 3D000' in result['message'].split(' (skipped ')[0]
    assert first.startups and second.startups and 'secret-user' not in result['message']


async def test_the_databases_messages_before_ready_for_query_are_held_within_a_bound_in_a_test(monkeypatch):
    monkeypatch.setattr(postgres_login, 'MAX_LOGIN_HELD', 64)
    database = await PgDatabase(params={'flood': 'x' * 100}).start()
    with pytest.raises(LoginRefused) as refused:
        await postgres_login.probe(_DIRECT, _upstream('postgres', database.port, 'app', PASSWORD), [b'SELECT 1'])
    assert refused.value.code == 'login_refused' and 'SQLSTATE 08P01' in refused.value.message
    assert database.queries == []


# ==== A login's budget, shared by the addresses it dials (A1) ====================================


def _black_hole(monkeypatch, *ports):
    """The lane's dial to these ports never answers, as a host whose packets are dropped; any other goes through."""
    import ai.egress.login.lane as lane_module

    real_open = asyncio.open_connection
    dialled = []

    async def open_connection(host, port, *args, **kwargs):
        dialled.append(port)
        if port in ports:
            await asyncio.sleep(3600)
        return await real_open(host, port, *args, **kwargs)

    monkeypatch.setattr(lane_module.asyncio, 'open_connection', open_connection)
    return dialled


async def test_an_address_waits_its_own_bound_or_what_is_left_of_the_login_whichever_is_less(monkeypatch):
    import time

    from ai.egress.login.lane import login_budget

    database = await PgDatabase().start()
    dead = _dead_port()
    _black_hole(monkeypatch, dead)
    lane = LoginLane(None, None, allow_private=True, hosted=False, connect_timeout=0.3)  # type: ignore[arg-type]

    # Its own bound below the budget: the dead host is given up on and the next one reached
    first = _upstream('postgres', dead, 'app', PASSWORD)
    second = _upstream('postgres', database.port, 'app', PASSWORD)
    with login_budget(5.0):
        with pytest.raises(LoginRefused):
            await lane.open(first)
        reader, writer = await lane.open(second)
    writer.close()

    # A type's bound past what is left (60 s): the address waits what is left, and fails as itself
    slow = Upstream(
        'postgres', '127.0.0.1', dead, (ipaddress.ip_address('127.0.0.1'),), 'app', PASSWORD, connect_timeout=60.0
    )
    started = time.monotonic()
    with login_budget(0.5):
        with pytest.raises(LoginRefused) as refused:
            await lane.open(slow)
    assert refused.value.code == 'upstream_unreachable' and time.monotonic() - started < 2


async def test_a_test_walks_past_a_dead_host_within_a_runs_login_budget_not_one_requests(monkeypatch):
    """A1: a Test fails nowhere a run's login would succeed: its walk has the run's budget, each host its own bound."""
    import ai.egress.connection_test as connection_test

    database = await PgDatabase().start()
    dead = _dead_port()
    dialled = _black_hole(monkeypatch, dead)
    # one request's bound shorter than one dead host's wait: the walk must not be held to it
    monkeypatch.setattr(connection_test, 'TEST_TIMEOUT', 0.2)

    class QuickLane(TestLane):
        __test__ = False

        def __init__(self):
            super().__init__()
            self._connect_timeout = 0.5

    answer = await run_connection_test(
        _login_type(read_tier=False),
        ('sales',),
        grant_for=_hosts_grants([dead, database.port], {'user': 'app', 'password': PASSWORD}),
        client=None,
        lane=QuickLane(),
    )
    (result,) = answer['results']
    assert answer['ok'] is True, result
    assert f'on 127.0.0.1:{database.port},' in result['message'] and dialled == [dead, database.port]


async def test_where_a_login_goes_is_bounded_by_the_tests_time_and_a_login_with_none_left_never_dials(monkeypatch):
    """The Test's deadline holds across the grant's lookup, upstream_for and the probe: never run past TEST_TOTAL."""
    import time

    import ai.egress.connection_test as connection_test

    monkeypatch.setattr(connection_test, 'TEST_TOTAL', 0.5)
    database = await PgDatabase().start()
    fields = {'user': 'app', 'password': PASSWORD}

    class SlowLane(TestLane):
        __test__ = False

        def __init__(self, delay):
            super().__init__()
            self.delay = delay
            # Every dial the Test starts, whether or not it reaches the database
            self.opened = []

        async def upstream_for(self, *args, **kwargs):
            await asyncio.sleep(self.delay)
            return await super().upstream_for(*args, **kwargs)

        async def open(self, upstream):
            self.opened.append(upstream.port)
            return await super().open(upstream)

    # upstream_for that stalls: given up on at the Test's deadline, nothing dialled
    stalls = SlowLane(3600)
    started = time.monotonic()
    answer = await asyncio.wait_for(
        run_connection_test(
            _login_type(read_tier=False),
            ('sales',),
            grant_for=_grants(database.port, fields),
            client=None,
            lane=stalls,
        ),
        5,
    )
    (result,) = answer['results']
    assert (result['ok'], result['code']) == (False, 'timed_out') and time.monotonic() - started < 2
    assert result['message'] == 'The Test ran out of time before this'
    assert stalls.opened == []

    # The grant's lookup and upstream_for spend all of it between them: no login is started past the deadline
    grants = _grants(database.port, fields)

    async def slow_grant(scope, tier=None):
        await asyncio.sleep(0.3)
        return await grants(scope, tier)

    spent = SlowLane(0.3)
    late = await run_connection_test(
        _login_type(read_tier=False), ('sales',), grant_for=slow_grant, client=None, lane=spent
    )
    (result,) = late['results']
    assert (result['ok'], result['code']) == (False, 'timed_out')
    # No dial started (one started and cut off before its startup would leave startups empty too)
    assert spent.opened == [] and database.startups == []

    # Within its time the same lane dials, and the spy sees it
    quick = SlowLane(0)
    within = await run_connection_test(
        _login_type(read_tier=False), ('sales',), grant_for=grants, client=None, lane=quick
    )
    assert within['ok'] is True and quick.opened == [database.port]


# ==== E12: prefer-standby does not wait on a dead host twice; a host that stalls has its own bound ====


async def test_a_tests_prefer_standby_walk_skips_in_its_second_pass_a_host_dead_in_its_first(monkeypatch):
    primary = await PgDatabase(params={'in_hot_standby': 'off', 'default_transaction_read_only': 'off'}).start()
    dead = _dead_port()
    dialled = _black_hole(monkeypatch, dead)

    class QuickLane(TestLane):
        __test__ = False

        def __init__(self):
            super().__init__()
            self._connect_timeout = 0.5

    answer = await run_connection_test(
        _login_type(read_tier=False),
        ('sales',),
        grant_for=_hosts_grants([dead, primary.port], {'user': 'app', 'password': PASSWORD}, 'prefer-standby'),
        client=None,
        lane=QuickLane(),
    )
    (result,) = answer['results']
    assert answer['ok'] is True, result
    # The dead host dialled once; the primary once per pass (no standby in the first, any in the second)
    assert dialled == [dead, primary.port, primary.port]


async def test_a_tests_prefer_standby_on_one_host_tries_it_again_for_any_server(monkeypatch):
    """One host (one written, or the one of a list that resolves): libpq's any pass tries it again after the standby pass."""
    fields = {'user': 'app', 'password': PASSWORD}

    async def run_test(port):
        return await run_connection_test(
            _login_type(read_tier=False),
            ('sales',),
            grant_for=_hosts_grants([port], fields, 'prefer-standby'),
            client=None,
            lane=TestLane(),
        )

    # Starting up on the standby pass (57P03, a failure that moves a walk on): ready by the any pass
    starting = await PgDatabase(refuse_first='57P03').start()
    answer = await run_test(starting.port)
    (result,) = answer['results']
    assert answer['ok'] is True, result
    assert len(starting.startups) == 2 and 'SQLSTATE 57P03' in result['message']

    # A refused login (class 28) still ends the try at once
    refusing = await PgDatabase(refuse_first='28P01').start()
    (result,) = (await run_test(refusing.port))['results']
    assert (result['ok'], result['refusal']) == (False, 'login_refused') and len(refusing.startups) == 1

    # A host gone in the standby pass is not dialled again: its own words, as before
    dialled = _black_hole(monkeypatch)
    dead = _dead_port()
    (result,) = (await run_test(dead))['results']
    assert (result['refusal'], dialled) == ('upstream_unreachable', [dead])
    assert result['message'] == f'The database at 127.0.0.1:{dead} does not answer'


async def _stalling_server():
    """A server that accepts and then never says a word."""

    async def stall(reader, writer):
        try:
            await reader.read()
        except (ConnectionError, OSError):
            pass
        finally:
            writer.close()

    return await asyncio.start_server(stall, '127.0.0.1', 0)


async def test_a_host_that_accepts_then_stalls_is_given_up_on_at_its_own_bound_in_a_test():
    import time

    stalled = await _stalling_server()
    stalled_port = stalled.sockets[0].getsockname()[1]
    database = await PgDatabase().start()

    class QuickLane(TestLane):
        __test__ = False

        def __init__(self):
            super().__init__()
            self._connect_timeout = 0.3

    started = time.monotonic()
    async with stalled:
        answer = await run_connection_test(
            _login_type(read_tier=False),
            ('sales',),
            grant_for=_hosts_grants([stalled_port, database.port], {'user': 'app', 'password': PASSWORD}),
            client=None,
            lane=QuickLane(),
        )
    (result,) = answer['results']
    assert answer['ok'] is True, result
    assert (
        f'skipped 127.0.0.1:{stalled_port}: The database at 127.0.0.1:{stalled_port} did not finish the login in time'
        in result['message']
    )
    assert time.monotonic() - started < 5
