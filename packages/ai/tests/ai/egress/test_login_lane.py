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

"""Unit tests for ai.egress.login.lane: the login's checks, the upstream it names, TLS and open sessions."""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import socket
import ssl
from types import SimpleNamespace

import pytest

from ai.egress.credential_types import Template
from ai.egress.identity import EngineRef, Grant, IdentityError
from ai.egress.label import Label
from ai.egress.login.lane import LoginLane, LoginRefused, TlsPolicy, Upstream
from ai.egress.task_identity import TaskIdentity

CONTROL = '0123456789abcdef0123456789abcdef'
CONTROL_ID = f'=control/{CONTROL}'
ENGINE = EngineRef('e1')
WRITE_PASSWORD = 'write-PASSWORD-secret'
READ_PASSWORD = 'read-PASSWORD-secret'


def _label(*scopes):
    return str(Label.for_control(CONTROL_ID, 'db_node', scopes))


def _ctype(name='postgres', protocol='postgres', read_tier=True):
    """A stand-in login type as the parser builds it."""
    login = SimpleNamespace(user=Template.parse('$user', 'user'), password=Template.parse('$password', 'password'))
    read = SimpleNamespace(
        user=Template.parse('$readUser', 'readUser'), password=Template.parse('$readPassword', 'readPassword')
    )
    return SimpleNamespace(name=name, protocol=protocol, login=login, read_tier=read if read_tier else None)


class _Types:
    def __init__(self, *types):
        self._types = {ctype.name: ctype for ctype in types}

    def get(self, name):
        return self._types.get(name)

    def __iter__(self):
        return iter(self._types.values())


class _Identity:
    """Grants every label of CONTROL_ID with the scopes and targets given; records what it is asked."""

    def __init__(
        self,
        scopes=('write',),
        targets=('sales',),
        fields=None,
        secrets=None,
        origin='postgres://127.0.0.1:5432',
        row_id='',
    ):
        self.scopes, self.targets, self.origin, self.row_id = scopes, targets, origin, row_id
        self.fields = {'user': 'app', 'readUser': 'reader', **(fields or {})}
        self.secrets = {'password': WRITE_PASSWORD, 'readPassword': READ_PASSWORD, **(secrets or {})}
        self.asked = []

    async def engine_for(self, token, peer):
        if token != 'the-token':
            raise IdentityError(401, 'unknown_engine', 'The request does not come from an engine of this server')
        return ENGINE

    async def engine_matching(self, peer, check):
        if not check(b'digest'):
            raise IdentityError(401, 'unknown_engine', 'The login does not come from an engine of this server')
        return ENGINE

    async def grant(self, engine, label, provider):
        self.asked.append((engine, label, provider))
        if label.control != CONTROL:
            raise IdentityError(403, 'not_held', 'The engine does not hold this control')
        return Grant(
            CONTROL_ID,
            label.account,
            provider,
            self.origin,
            self.secrets,
            self.scopes,
            self.fields,
            self.targets,
            **({'row_id': self.row_id} if self.row_id else {}),
        )


def _resolver(*addresses):
    """A getaddrinfo answering ``addresses`` for any name."""

    def resolve(host, port, *args, **kwargs):
        return [
            (socket.AF_INET if ':' not in a else socket.AF_INET6, socket.SOCK_STREAM, 6, '', (a, port))
            for a in addresses
        ]

    return resolve


def _lane(identity=None, types=None, *, allow_private=True, hosted=False, resolver=None):
    return LoginLane(
        identity or _Identity(),
        types or _Types(_ctype()),
        allow_private=allow_private,
        hosted=hosted,
        resolver=resolver or _resolver('127.0.0.1'),
    )


# ==== The engine ======================================================================


async def test_the_token_and_the_check_name_the_engine_and_a_wrong_one_is_a_refusal():
    lane = _lane()
    assert await lane.engine_by_token('the-token', '127.0.0.1') == ENGINE
    assert await lane.engine_by_check('127.0.0.1', lambda digest: digest == b'digest') == ENGINE
    for call in (lane.engine_by_token('nope', '127.0.0.1'), lane.engine_by_check('127.0.0.1', lambda d: False)):
        with pytest.raises(LoginRefused) as info:
            await call
        assert info.value.code == 'unknown_engine'


# ==== The login =======================================================================


async def test_a_write_login_logs_in_as_the_connections_user_at_its_checked_address():
    identity = _Identity(targets=('sales',))
    grant, upstream = await _lane(identity).authorize('postgres', f'postgres/{_label("write")}', 'sales', ENGINE)

    # the engine as proven, naming no binding part (an unhooked login) and carried by its login type (R396)
    assert identity.asked == [
        (EngineRef('e1', '', 'postgres', False), Label.for_control(CONTROL_ID, 'db_node', ('write',)), 'postgres')
    ]
    assert (upstream.user, upstream.password, upstream.database) == ('app', WRITE_PASSWORD, 'sales')
    assert (upstream.host, upstream.port, upstream.addresses) == (
        '127.0.0.1',
        5432,
        (ipaddress.ip_address('127.0.0.1'),),
    )
    assert (upstream.engine_id, upstream.control_id, upstream.protocol) == ('e1', CONTROL_ID, 'postgres')
    assert upstream.tls.mode == 'prefer'
    # The password never prints
    assert WRITE_PASSWORD not in repr(upstream)


async def test_a_login_user_carries_its_binding_as_its_last_part():
    # R396: a driver's login carries only its user and password, so the
    # binding rides in the user, and the grant is asked inside it
    identity = _Identity(targets=('sales',))
    binding = 'a' * 32
    await _lane(identity).authorize('postgres', f'postgres/{_label("write")}/{binding}', 'sales', ENGINE)
    await _lane(identity).authorize('postgres', f'postgres/{_label("write")}', 'sales', ENGINE)
    assert [engine.binding for engine, _, _ in identity.asked] == [binding, '']
    assert {engine.carrier for engine, _, _ in identity.asked} == {'postgres'}
    assert {engine.engine_id for engine, _, _ in identity.asked} == {'e1'}


@pytest.mark.parametrize(
    ('tail', 'binding', 'hooked'),
    [
        pytest.param('/' + 'a' * 32, 'a' * 32, True, id='bound'),
        pytest.param('/-', '', True, id='explicit-none'),
        pytest.param('', '', False, id='no-part'),
    ],
)
async def test_a_login_users_binding_part_maps_to_its_state(tail, binding, hooked):
    # R396: <type>/<label>/<binding> hooked inside a request, <type>/<label>/- hooked outside one,
    # <type>/<label> unhooked (an engine built from db_url())
    identity = _Identity(targets=('sales',))
    await _lane(identity).authorize('postgres', f'postgres/{_label("write")}{tail}', 'sales', ENGINE)
    ((engine, _, _),) = identity.asked
    assert (engine.binding, engine.hooked) == (binding, hooked)


class _Bound(_Identity):
    """The stand-in's grants behind the real binding check: e1 holds CONTROL and OTHER, each with one open binding."""

    OTHER_ID = '=control/' + 'f' * 32

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        bindings = {'a' * 32: CONTROL_ID, 'b' * 32: self.OTHER_ID}
        self.real = TaskIdentity(holds=lambda engine, control: True, binding=lambda engine, b: bindings.get(b))

    async def grant(self, engine, label, provider):
        await self.real.admits(engine, label)
        return await super().grant(engine, label, provider)


async def test_a_login_inside_another_holders_binding_is_refused_and_its_own_is_served():
    # R396 through the login lane: the binding in the user is checked as any lane's is
    lane = _lane(_Bound(targets=('sales',)))
    with pytest.raises(LoginRefused) as info:
        await lane.authorize('postgres', f'postgres/{_label("write")}/' + 'b' * 32, 'sales', ENGINE)
    assert info.value.code == 'not_bound'
    _, upstream = await lane.authorize('postgres', f'postgres/{_label("write")}/' + 'a' * 32, 'sales', ENGINE)
    assert upstream.user == 'app'
    # with the switches off, the explicit none and no part are served on the hold, on this shared engine too
    for tail in ('/-', ''):
        await lane.authorize('postgres', f'postgres/{_label("write")}{tail}', 'sales', ENGINE)


@pytest.mark.parametrize(
    'tail, code',
    [('/', 'bad_user'), ('/not~a~binding', 'bad_label'), ('/x/y', 'bad_label'), ('/' + 'x' * 65, 'bad_label')],
)
async def test_a_login_user_whose_binding_is_not_well_formed_is_refused(tail, code):
    identity = _Identity(targets=('sales',))
    with pytest.raises(LoginRefused) as info:
        await _lane(identity).authorize('postgres', f'postgres/{_label("write")}{tail}', 'sales', ENGINE)
    assert info.value.code == code
    assert identity.asked == []


async def test_a_read_login_logs_in_as_the_read_only_user_never_the_write_user():
    _, upstream = await _lane(_Identity(scopes=('read',), targets=('sales',))).authorize(
        'postgres', f'postgres/{_label("read")}', 'sales', ENGINE
    )
    assert (upstream.user, upstream.password) == ('reader', READ_PASSWORD)


@pytest.mark.parametrize('scope, held', [('write', {'password': ''}), ('read', {'readPassword': ''})])
async def test_a_connection_with_no_password_logs_in_with_none(scope, held):
    """R121 A3: a database that trusts its user (libpq logs in with no password) is reached again; the user is still required."""
    _, upstream = await _lane(_Identity(scopes=(scope,), targets=('sales',), secrets=held)).authorize(
        'postgres', f'postgres/{_label(scope)}', 'sales', ENGINE
    )
    assert (upstream.user, upstream.password) == ('app' if scope == 'write' else 'reader', '')


async def test_a_connection_whose_password_field_is_missing_logs_in_with_none():
    identity = _Identity(targets=('sales',))
    del identity.secrets['password']
    _, upstream = await _lane(identity).authorize('postgres', f'postgres/{_label("write")}', 'sales', ENGINE)
    assert (upstream.user, upstream.password) == ('app', '')


@pytest.mark.parametrize(
    'identity, types, user, database, code',
    [
        (None, None, 'no-slash-here', 'sales', 'bad_user'),
        (None, None, f'/{_label()}', 'sales', 'bad_user'),
        (None, None, 'postgres/', 'sales', 'bad_user'),
        (None, None, f'mysql/{_label()}', 'sales', 'unknown_type'),  # no such type served
        (
            None,
            _Types(_ctype(name='pg', protocol='mysql')),
            f'pg/{_label()}',
            'sales',
            'unknown_type',
        ),  # wrong protocol
        (None, None, 'postgres/not-a-label', 'sales', 'bad_label'),
        (None, None, f'postgres/{"f" * 32}~db_node~', 'sales', 'not_held'),
        (_Identity(targets=('sales',)), None, f'postgres/{_label()}', 'payroll', 'database_not_allowed'),
        (_Identity(scopes=()), None, f'postgres/{_label()}', 'sales', 'no_scope'),
        (_Identity(scopes=('read',)), _Types(_ctype(read_tier=False)), f'postgres/{_label()}', 'sales', 'no_read_user'),
        (_Identity(scopes=('read',), fields={'readUser': ''}), None, f'postgres/{_label()}', 'sales', 'no_read_user'),
        (_Identity(fields={'user': ''}), None, f'postgres/{_label()}', 'sales', 'no_login'),
        (_Identity(origin='https://db.example.com'), None, f'postgres/{_label()}', 'sales', 'bad_origin'),
        (_Identity(origin='mysql://127.0.0.1:3306'), None, f'postgres/{_label()}', 'sales', 'bad_origin'),
        (_Identity(fields={'sslmode': 'sometimes'}), None, f'postgres/{_label()}', 'sales', 'bad_sslmode'),
    ],
)
async def test_each_login_the_lane_cannot_resolve_is_refused_with_its_code(identity, types, user, database, code):
    with pytest.raises(LoginRefused) as info:
        await _lane(identity, types).authorize('postgres', user, database, ENGINE)
    assert info.value.code == code
    for secret in (WRITE_PASSWORD, READ_PASSWORD):
        assert secret not in str(info.value) and secret not in info.value.message


@pytest.mark.parametrize('database', ['read', 'write'])
async def test_a_database_named_as_a_tier_is_refused_even_when_the_connection_lists_it(database):
    """The tiers and the databases share one list: a database named write would grant the write tier."""
    with pytest.raises(LoginRefused) as info:
        await _lane(_Identity(targets=(database,))).authorize('postgres', f'postgres/{_label()}', database, ENGINE)
    assert info.value.code == 'tier_name_database'
    assert 'read and write are the tier names' in info.value.message


@pytest.mark.parametrize('targets, database', [((), 'sales'), (('sales',), ''), (('sales',), 'Sales')])
async def test_a_connection_that_allows_no_database_or_another_one_reaches_none(targets, database):
    with pytest.raises(LoginRefused) as info:
        await _lane(_Identity(targets=targets)).authorize('postgres', f'postgres/{_label()}', database, ENGINE)
    assert info.value.code == 'database_not_allowed'


async def test_a_private_upstream_is_refused_where_private_addresses_are_not_allowed():
    with pytest.raises(LoginRefused) as info:
        await _lane(allow_private=False).authorize('postgres', f'postgres/{_label()}', 'sales', ENGINE)
    assert info.value.code == 'bad_destination'


async def test_the_clusters_own_ranges_are_refused_even_where_private_addresses_are_allowed():
    # R98 item 32: the lane hands its extra_refused to the destination check
    lane = LoginLane(
        _Identity(),
        _Types(_ctype()),
        allow_private=True,
        hosted=False,
        extra_refused=['127.0.0.0/8'],
        resolver=_resolver('127.0.0.1'),
    )
    with pytest.raises(LoginRefused) as info:
        await lane.authorize('postgres', f'postgres/{_label()}', 'sales', ENGINE)
    assert info.value.code == 'bad_destination'
    # ... and without them the same upstream is reached
    await _lane().authorize('postgres', f'postgres/{_label()}', 'sales', ENGINE)


async def test_a_metadata_address_is_refused_even_where_private_ones_are_allowed():
    lane = _lane(_Identity(origin='postgres://db.internal:5432'), resolver=_resolver('169.254.169.254'))
    with pytest.raises(LoginRefused) as info:
        await lane.authorize('postgres', f'postgres/{_label()}', 'sales', ENGINE)
    assert info.value.code == 'bad_destination'


# ==== TLS =============================================================================

PUBLIC = (ipaddress.ip_address('8.8.8.8'),)
PRIVATE = (ipaddress.ip_address('10.0.0.7'),)


@pytest.mark.parametrize(
    'addresses, sslmode, hosted, mode',
    [
        (PUBLIC, 'disable', True, 'verify-full'),  # hosted: a public host is verify-full, whatever it says
        (PUBLIC, None, True, 'verify-full'),
        (PRIVATE, 'disable', True, 'disable'),  # hosted: a private host takes the connection's sslmode
        (PRIVATE, None, True, 'prefer'),
        (PUBLIC, 'require', False, 'require'),  # OSS: the connection's sslmode for any host (D5)
        (PUBLIC, None, False, 'prefer'),
        (PRIVATE, 'verify-ca', False, 'verify-ca'),
    ],
)
def test_the_tls_policy_follows_hosted_public_and_the_connections_sslmode(addresses, sslmode, hosted, mode):
    policy = TlsPolicy.for_upstream('db.example.com', addresses, sslmode, hosted)
    assert policy.mode == mode


def test_each_mode_checks_what_its_name_says():
    full = TlsPolicy.for_upstream('db.example.com', PRIVATE, 'verify-full', False)
    assert full.context.check_hostname and full.context.verify_mode == ssl.CERT_REQUIRED
    assert full.server_hostname == 'db.example.com' and full.wants and full.needs

    ca = TlsPolicy.for_upstream('db.example.com', PRIVATE, 'verify-ca', False)
    assert not ca.context.check_hostname and ca.context.verify_mode == ssl.CERT_REQUIRED and ca.needs

    for mode in ('require', 'prefer', 'allow'):
        loose = TlsPolicy.for_upstream('db.example.com', PRIVATE, mode, False)
        assert loose.context.verify_mode == ssl.CERT_NONE and loose.wants
        assert loose.needs is (mode == 'require')

    off = TlsPolicy.for_upstream('db.example.com', PRIVATE, 'disable', False)
    assert off.context is None and not off.wants and not off.needs and off.server_hostname is None


# ==== Opening the upstream ============================================================


async def _hello_server():
    """A listener on 127.0.0.1 only that says ``hello`` to each connection, and its port."""

    async def serve(reader, writer):
        writer.write(b'hello')
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(serve, '127.0.0.1', 0)
    return server, server.sockets[0].getsockname()[1]


async def test_open_reaches_the_first_address_that_answers():
    """One call, two checked addresses: the first refuses the connection, the second answers."""
    server, port = await _hello_server()
    try:
        lane = _lane()
        # The listener is bound to 127.0.0.1 alone, so 127.0.0.2 refuses on the same port
        addresses = (ipaddress.ip_address('127.0.0.2'), ipaddress.ip_address('127.0.0.1'))
        reader, writer = await lane.open(Upstream('postgres', 'localhost', port, addresses, 'app', 'x'))
        assert await reader.read(5) == b'hello'
        writer.close()
    finally:
        server.close()
        await server.wait_closed()


async def test_open_with_no_address_that_answers_is_refused():
    closed = socket.socket()
    closed.bind(('127.0.0.1', 0))
    dead = closed.getsockname()[1]
    closed.close()
    addresses = (ipaddress.ip_address('127.0.0.1'),)
    with pytest.raises(LoginRefused) as info:
        await _lane().open(Upstream('postgres', 'localhost', dead, addresses, 'app', 'x'))
    assert info.value.code == 'upstream_unreachable'


# ==== Sessions ========================================================================


class _Writer:
    def __init__(self):
        self.transport = SimpleNamespace(aborted=False, is_closing=lambda: False)
        self.transport.abort = lambda: setattr(self.transport, 'aborted', True)


def test_closing_an_engine_cuts_its_sessions_and_leaves_the_others():
    lane = _lane()
    mine, theirs = (_Writer(), _Writer()), (_Writer(), _Writer())
    lane.track('e1', CONTROL_ID, *mine)
    lane.track('e2', '=control/other', *theirs)
    assert lane.open_sessions() == 4

    lane.close_engine('e1')
    assert all(writer.transport.aborted for writer in mine)
    assert not any(writer.transport.aborted for writer in theirs)


def test_closing_a_control_cuts_its_sessions_and_untrack_forgets_one():
    lane = _lane()
    first, second = (_Writer(), _Writer()), (_Writer(), _Writer())
    untrack = lane.track('e1', CONTROL_ID, *first)
    lane.track('e1', CONTROL_ID, *second)
    untrack()
    assert lane.open_sessions() == 2

    lane.close_control(CONTROL_ID)
    assert not any(writer.transport.aborted for writer in first)
    assert all(writer.transport.aborted for writer in second)
    # Nothing left to cut, and closing again is harmless
    lane.close_control(CONTROL_ID)
    lane.close_engine('e1')


async def test_the_upstream_carries_the_keyring_row_its_grant_was_read_from():
    _, upstream = await _lane(_Identity(row_id='row-A')).authorize(
        'postgres', f'postgres/{_label("write")}', 'sales', ENGINE
    )
    assert upstream.row_id == 'row-A'


def test_closing_a_row_cuts_its_sessions_from_every_table_and_leaves_another_rows():
    lane = _lane()
    mine, theirs, rowless = (_Writer(), _Writer()), (_Writer(), _Writer()), (_Writer(), _Writer())
    lane.track('e1', CONTROL_ID, *mine, row_id='row-A')
    lane.track('e1', CONTROL_ID, *theirs, row_id='row-B')
    lane.track('e1', CONTROL_ID, *rowless)
    assert lane.open_sessions() == 6

    lane.close_row('row-A')
    assert all(writer.transport.aborted for writer in mine)
    assert not any(writer.transport.aborted for writer in (*theirs, *rowless))
    # Gone from the engine's and the control's tables too, not only the row's
    assert lane.open_sessions() == 4
    assert not any(writer in held for held in lane._by_control.values() for writer in mine)
    assert 'row-A' not in lane._by_row

    # An empty row id cuts nothing; another row's sessions go with their own row
    lane.close_row('')
    assert lane.open_sessions() == 4
    lane.close_row('row-B')
    assert all(writer.transport.aborted for writer in theirs)
    assert lane.open_sessions() == 2


def test_closing_a_rows_only_session_leaves_no_table_holding_it():
    lane = _lane()
    lane.track('e1', CONTROL_ID, _Writer(), _Writer(), row_id='row-A')
    lane.close_row('row-A')
    assert lane.open_sessions() == 0
    assert (lane._by_engine, lane._by_control, lane._by_row) == ({}, {}, {})


def test_untrack_forgets_a_session_from_the_rows_table_and_an_engine_cut_drops_it_there_too():
    lane = _lane()
    first, second = (_Writer(), _Writer()), (_Writer(), _Writer())
    untrack = lane.track('e1', CONTROL_ID, *first, row_id='row-A')
    lane.track('e2', '=control/other', *second, row_id='row-A')
    untrack()
    assert lane._by_row == {'row-A': set(second)}
    lane.close_engine('e2')
    assert lane._by_row == {}


def test_a_login_whose_row_was_cut_after_it_began_is_refused_at_track_and_another_rows_is_not():
    lane = _lane()
    since = lane.epoch()
    # The row is deleted while the login awaits its grant or the database
    lane.close_row('row-A')
    writers = (_Writer(), _Writer())
    with pytest.raises(LoginRefused) as info:
        lane.track('e1', CONTROL_ID, *writers, since=since, row_id='row-A')
    assert info.value.code == 'revoked'
    assert all(writer.transport.aborted for writer in writers) and lane.open_sessions() == 0

    # A login on another row, or on none, began at the same epoch and goes on
    lane.track('e1', CONTROL_ID, _Writer(), _Writer(), since=since, row_id='row-B')
    lane.track('e1', CONTROL_ID, _Writer(), _Writer(), since=since)
    assert lane.open_sessions() == 4


# ==== Review fixes: revocation mid-login, login slots, NUL, root certificates =========


@pytest.mark.parametrize('cut', ['engine', 'control'])
def test_a_login_whose_engine_or_control_was_cut_after_it_began_is_refused_at_track(cut):
    """A revocation lands while the login awaits its grant or the database: track refuses it and aborts its sockets."""
    lane = _lane()
    since = lane.epoch()
    # The revocation the login has not seen yet
    lane.close_engine('e1') if cut == 'engine' else lane.close_control(CONTROL_ID)
    writers = (_Writer(), _Writer())
    with pytest.raises(LoginRefused) as info:
        lane.track('e1', CONTROL_ID, *writers, since=since)
    assert info.value.code == 'revoked'
    assert all(writer.transport.aborted for writer in writers) and lane.open_sessions() == 0


def test_a_revocation_before_the_login_began_or_of_another_does_not_refuse_it():
    lane = _lane()
    lane.close_engine('e1')
    lane.close_control(CONTROL_ID)
    since = lane.epoch()
    # Another engine's and another control's cuts after it began
    lane.close_engine('e2')
    lane.close_control('=control/other')
    lane.track('e1', CONTROL_ID, _Writer(), _Writer(), since=since)
    assert lane.open_sessions() == 2


def test_a_full_pending_pool_cuts_its_oldest_connection_and_never_refuses():
    """Idle sockets cannot lock anyone out: the oldest one still proving its engine is cut to admit the newest."""
    from ai.egress.login import lane as module

    lane = _lane()
    writers = [_Writer() for _ in range(module.MAX_PENDING_LOGINS + 2)]
    with contextlib.ExitStack() as held:
        for writer in writers:
            held.enter_context(lane.pending_login(writer))
        # The two oldest were cut to admit the last two; the rest are held
        assert [writer.transport.aborted for writer in writers[:2]] == [True, True]
        assert not any(writer.transport.aborted for writer in writers[2:])
        assert len(lane._pending) == module.MAX_PENDING_LOGINS
    assert lane._pending == {}


async def test_an_engines_logins_past_its_cap_wait_their_turn_and_another_engines_do_not():
    """Never a refusal (the drivers do not retry): the 33rd waits for one of the 32 to end."""
    from ai.egress.login import lane as module

    lane = _lane()
    release = asyncio.Event()
    entered = []

    async def login(engine_id, index):
        async with lane.engine_login(engine_id):
            entered.append((engine_id, index))
            if engine_id == 'e1':
                await release.wait()

    held = [asyncio.create_task(login('e1', index)) for index in range(module.MAX_ENGINE_LOGINS)]
    await asyncio.sleep(0)
    waiting = asyncio.create_task(login('e1', 'next'))
    other = asyncio.create_task(login('e2', 0))
    await asyncio.wait_for(other, 1)
    await asyncio.sleep(0.05)
    assert ('e2', 0) in entered and ('e1', 'next') not in entered

    release.set()
    await asyncio.wait_for(asyncio.gather(*held, waiting), 2)
    assert ('e1', 'next') in entered
    assert lane._engine_gates == {}


@pytest.mark.parametrize(
    'fields, secrets', [({'user': 'app\x00replication=database'}, {}), ({}, {'password': 'pw\x00x'})]
)
async def test_a_login_or_password_holding_a_nul_is_refused(fields, secrets):
    """A NUL would end the field on the wire and start a parameter of its own (replication=database)."""
    with pytest.raises(LoginRefused) as info:
        await _lane(_Identity(fields=fields, secrets=secrets)).authorize(
            'postgres', f'postgres/{_label()}', 'sales', ENGINE
        )
    assert info.value.code == 'bad_login'


def _root(name):
    """A self-signed CA certificate named ``name``, as PEM text."""
    import datetime

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now)
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    return cert.public_bytes(serialization.Encoding.PEM).decode('ascii')


def _trusts(policy, name):
    """Whether a policy's context holds the CA named ``name`` among the ones it was given."""
    return any(
        dict(part[0] for part in ca['subject']).get('commonName') == name for ca in policy.context.get_ca_certs()
    )


def test_a_connections_root_certificate_is_trusted_by_its_own_context_only():
    """Beside the system roots, for verify-ca and verify-full; never in another connection's context."""
    root = _root('Provider Root CA')
    mine = TlsPolicy.for_upstream('db.provider.example', PUBLIC, 'verify-full', True, root)
    theirs = TlsPolicy.for_upstream('db.other.example', PUBLIC, 'verify-full', True, None)
    assert mine.mode == theirs.mode == 'verify-full'
    assert _trusts(mine, 'Provider Root CA') and not _trusts(theirs, 'Provider Root CA')
    assert mine.context is not theirs.context and mine.context.check_hostname

    ca = TlsPolicy.for_upstream('10.0.0.7', PRIVATE, 'verify-ca', False, root)
    assert _trusts(ca, 'Provider Root CA')
    # require with a root certificate checks the CA, as libpq reads it; prefer still checks nothing
    required = TlsPolicy.for_upstream('10.0.0.7', PRIVATE, 'require', False, root)
    assert required.mode == 'verify-ca' and _trusts(required, 'Provider Root CA')
    loose = TlsPolicy.for_upstream('10.0.0.7', PRIVATE, 'prefer', False, root)
    assert loose.context.verify_mode == ssl.CERT_NONE

    # A login with no root certificate of its own shares its mode's one context, which holds no custom root
    again = TlsPolicy.for_upstream('db.other.example', PUBLIC, 'verify-full', True, None)
    assert again.context is theirs.context and not _trusts(again, 'Provider Root CA')


@pytest.mark.parametrize(
    'rootcert, problem',
    [
        ('not pem', 'not the PEM text'),
        ('café', 'not the PEM text'),
        ('x' * (64 * 1024 + 1), 'over 64 KB'),
        (None, None),
    ],
    ids=['not pem', 'not ascii', 'too large', 'none'],
)
def test_a_root_certificate_that_would_not_load_is_a_refusal(rootcert, problem):
    from ai.egress.login.lane import rootcert_problem

    if rootcert is None:
        assert rootcert_problem(_root('Fine CA')) is None
        return
    assert problem in rootcert_problem(rootcert)
    with pytest.raises(LoginRefused) as info:
        TlsPolicy.for_upstream('db.example.com', PUBLIC, 'verify-full', True, rootcert)
    assert info.value.code == 'bad_sslrootcert'


async def test_buffered_counts_what_a_stream_has_read_and_not_handed_out():
    from ai.egress.login.lane import buffered

    reader = asyncio.StreamReader()
    assert buffered(reader) == 0
    reader.feed_data(b'\x07\x00\x00\x02\x00\x00\x00')
    assert buffered(reader) == 7
    await reader.readexactly(4)
    assert buffered(reader) == 3


async def test_an_engines_queue_is_capped_so_its_logins_cannot_pile_up_sockets():
    """Past its places AND its queue, an engine's next login is refused busy at once; another engine is untouched."""
    from ai.egress.login import lane as module

    lane = _lane()
    release = asyncio.Event()

    async def login(engine_id):
        async with lane.engine_login(engine_id):
            await release.wait()

    held = [asyncio.create_task(login('e1')) for _ in range(module.MAX_ENGINE_LOGINS + module.MAX_ENGINE_WAITERS)]
    await asyncio.sleep(0.01)
    with pytest.raises(LoginRefused) as info:
        async with lane.engine_login('e1'):
            pass
    assert info.value.code == 'busy'
    # Another engine's login is never held by e1's queue
    async with lane.engine_login('e2'):
        pass
    release.set()
    await asyncio.wait_for(asyncio.gather(*held), 5)
    assert lane._engine_gates == {}
