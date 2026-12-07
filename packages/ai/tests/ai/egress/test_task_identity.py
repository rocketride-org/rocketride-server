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

"""Unit tests for ai.egress.task_identity: engines by token digest, labels by holds and the account store."""

from __future__ import annotations

import asyncio
import logging

import pytest

from ai.egress import task_identity
from ai.egress.credential_types import parse_type
from ai.egress.identity import CONNECT_CARRIER, SIGNING_CARRIER, CachedIdentity, EngineRef, Grant, IdentityError
from ai.egress.label import Label
from ai.egress.task_identity import (
    ENDED_ENGINES,
    NO_BINDING_REFUSAL,
    STATE_NONE,
    STATE_UNHOOKED,
    UNBOUND_CARRIERS,
    UNHOOKED_REFUSAL,
    TaskIdentity,
    _origin,
    binding_refusals,
    granted_scopes,
    unbound_accepted,
)

from .types_fixture import bearer, login, types_of

CONTROL = '0123456789abcdef0123456789abcdef'
CONTROL_ID = f'=control/{CONTROL}'
LABEL = Label(CONTROL, 'work')
TOKEN = 'engine-token-abcdefghijklmnopqrstuvwxyz0123456789'
SECRET = 'sk-REAL-secret-value'


class _Store:
    """An account store with one openai account for CONTROL; records what it is asked."""

    def __init__(self, provider: str = 'openai') -> None:
        self.provider = provider
        self.asked = []

    async def lookup(self, control_id, account, provider, scopes=()):
        self.asked.append((control_id, account, provider, tuple(scopes)))
        if (control_id, account) != (CONTROL_ID, 'work'):
            return None
        return Grant(control_id, account, self.provider, 'https://api.openai.com', {'apikey': SECRET})


def _identity(held=(('e1', CONTROL_ID),), store=None):
    """A TaskIdentity whose engines hold the pairs in ``held``, with e1 registered under TOKEN."""
    pairs = set(held)
    identity = TaskIdentity(holds=lambda engine, control: (engine, control) in pairs, accounts=store)
    identity.register('e1', TOKEN)
    return identity


def _refusal(error: IdentityError) -> tuple:
    """The status and code, after checking that the message gives nothing away."""
    assert TOKEN not in str(error) and SECRET not in str(error)
    return error.status, error.code


# ==== Engines =========================================================================


@pytest.mark.parametrize('peer', ['127.0.0.1', '127.0.0.2', '::1', '::ffff:127.0.0.1'])
async def test_a_registered_token_from_this_machine_is_its_engine(peer):
    assert await _identity().engine_for(TOKEN, peer) == EngineRef('e1')


@pytest.mark.parametrize('token', [None, '', 'not-a-token-of-this-server'])
async def test_a_missing_or_unknown_token_is_refused(token):
    with pytest.raises(IdentityError) as info:
        await _identity().engine_for(token, '127.0.0.1')
    assert _refusal(info.value) == (401, 'unknown_engine')


@pytest.mark.parametrize('peer', ['10.0.0.5', '192.168.1.20', 'fd00::5', None, 'not-an-address'])
async def test_under_spawn_a_registered_token_from_elsewhere_is_refused(peer):
    with pytest.raises(IdentityError) as info:
        await _identity().engine_for(TOKEN, peer)
    assert _refusal(info.value) == (401, 'unknown_engine')


async def test_registering_again_replaces_the_engines_token():
    identity = _identity()
    assert identity.register('e1', 'second-token') is True
    with pytest.raises(IdentityError):
        await identity.engine_for(TOKEN, '127.0.0.1')
    assert await identity.engine_for('second-token', '127.0.0.1') == EngineRef('e1')


async def test_a_first_registration_replaces_nothing():
    assert TaskIdentity(holds=lambda e, c: True).register('e9', 'x') is False


async def test_a_revoked_token_is_refused_and_other_engines_keep_theirs():
    identity = _identity()
    identity.register('e2', 'token-of-e2')
    identity.revoke('e1')
    identity.revoke('never-registered')
    with pytest.raises(IdentityError):
        await identity.engine_for(TOKEN, '127.0.0.1')
    assert await identity.engine_for('token-of-e2', '127.0.0.1') == EngineRef('e2')


# ==== Engines by a digest check (the login lane's MySQL proof) ========================


def _is(token):
    """A check that passes the digest of ``token`` only, in constant time."""
    import hashlib
    import hmac

    want = hashlib.sha256(token.encode()).digest()
    return lambda digest: hmac.compare_digest(digest, want)


async def test_the_one_engine_whose_digest_passes_the_check_is_the_caller():
    identity = _identity()
    identity.register('e2', 'token-of-e2')
    assert await identity.engine_matching('127.0.0.1', _is(TOKEN)) == EngineRef('e1')
    assert await identity.engine_matching('::1', _is('token-of-e2')) == EngineRef('e2')


@pytest.mark.parametrize(
    'peer, check',
    [
        ('127.0.0.1', _is('not-a-token-of-this-server')),  # no engine passes
        ('127.0.0.1', lambda digest: True),  # every engine passes: a broken check proves nothing
        ('10.0.0.5', _is(TOKEN)),  # not from this machine
        (None, _is(TOKEN)),
    ],
)
async def test_no_match_two_matches_or_a_remote_peer_is_refused(peer, check):
    identity = _identity()
    identity.register('e2', 'token-of-e2')
    with pytest.raises(IdentityError) as info:
        await identity.engine_matching(peer, check)
    assert _refusal(info.value) == (401, 'unknown_engine')


async def test_a_revoked_engines_digest_is_no_longer_checked():
    identity = _identity()
    identity.revoke('e1')
    with pytest.raises(IdentityError):
        await identity.engine_matching('127.0.0.1', _is(TOKEN))


def test_the_check_runs_outside_the_identitys_lock():
    """
    A check that registers an engine would deadlock if the scan held the lock.

    The scan runs on a worker thread with its own event loop, joined with a
    deadline, so a deadlock fails the test instead of hanging the suite.
    """
    import asyncio
    import threading

    identity = _identity()
    found = []

    def check(digest):
        identity.register('e3', 'token-of-e3')
        return _is(TOKEN)(digest)

    def scan():
        found.append(asyncio.run(identity.engine_matching('127.0.0.1', check)))

    worker = threading.Thread(target=scan, name='identity-scan', daemon=True)
    worker.start()
    worker.join(10)
    assert not worker.is_alive(), 'engine_matching ran the check while it held the lock'
    assert found == [EngineRef('e1')]


# ==== A login connection's origin =====================================================


def _login_type(host='$host', port='$port', protocol='postgres'):
    """A stand-in login type: its name, protocol and origin object, as the parser builds them."""
    from types import SimpleNamespace

    from ai.egress.credential_types import Template

    return SimpleNamespace(
        name=protocol,
        protocol=protocol,
        origin='',
        origin_field='',
        login_origin=SimpleNamespace(host=Template.parse(host, 'host'), port=Template.parse(port, 'port')),
    )


@pytest.mark.parametrize(
    'fields, protocol, origin',
    [
        ({'host': 'db.example.com', 'port': '5432'}, 'postgres', 'postgres://db.example.com:5432'),
        ({'host': '10.0.0.7', 'port': 3306}, 'mysql', 'mysql://10.0.0.7:3306'),
        ({'host': '::1', 'port': '5432'}, 'postgres', 'postgres://[::1]:5432'),
        ({'host': '[fd00::7]', 'port': '3307'}, 'mariadb', 'mariadb://[fd00::7]:3307'),
        ({'host': ' db.internal ', 'port': ' 6000 '}, 'postgres', 'postgres://db.internal:6000'),
        ({'host': 'db.internal', 'port': '5432.0'}, 'postgres', 'postgres://db.internal:5432'),
    ],
)
def test_a_login_connections_origin_is_its_protocol_host_and_port(fields, protocol, origin):
    from ai.egress.task_identity import _origin

    assert _origin(_login_type(protocol=protocol), {k: str(v) for k, v in fields.items()}) == origin


@pytest.mark.parametrize(
    'fields, code',
    [
        ({'port': '5432'}, 'no_origin'),
        ({'host': 'db.example.com'}, 'no_origin'),
        ({'host': '', 'port': '5432'}, 'no_origin'),
        ({'host': 'https://db.example.com', 'port': '5432'}, 'bad_origin'),
        ({'host': 'db.example.com/x', 'port': '5432'}, 'bad_origin'),
        ({'host': 'user@db.example.com', 'port': '5432'}, 'bad_origin'),
        ({'host': 'db example', 'port': '5432'}, 'bad_origin'),
        ({'host': 'db.example.com', 'port': '0'}, 'bad_origin'),
        ({'host': 'db.example.com', 'port': '65536'}, 'bad_origin'),
        ({'host': 'db.example.com', 'port': 'five'}, 'bad_origin'),
        ({'host': 'db.example.com', 'port': '5432.5'}, 'bad_origin'),
        ({'host': 'db.example.com', 'port': 'nan'}, 'bad_origin'),
        ({'host': 'fd00::zz', 'port': '5432'}, 'bad_origin'),
        # A bracket outside an IPv6 literal's own pair would make the origin unparseable
        ({'host': 'db.example[', 'port': '5432'}, 'bad_origin'),
        ({'host': 'db]example', 'port': '5432'}, 'bad_origin'),
        ({'host': '[db.example', 'port': '5432'}, 'bad_origin'),
        # Brackets hold an IPv6 literal only: a name or IPv4 address in them is not dialled bare
        ({'host': '[db.example.com]', 'port': '5432'}, 'bad_origin'),
        ({'host': '[10.0.0.7]', 'port': '5432'}, 'bad_origin'),
        ({'host': '[]', 'port': '5432'}, 'bad_origin'),
        # A host is printable ASCII: the URL parser refuses a fullwidth colon, and a
        # non-breaking space is no host character
        ({'host': 'db：example', 'port': '5432'}, 'bad_origin'),
        ({'host': 'db.exämple.com', 'port': '5432'}, 'bad_origin'),
        ({'host': 'db example', 'port': '5432'}, 'bad_origin'),
    ],
)
def test_a_login_connection_without_a_usable_host_and_port_is_refused(fields, code):
    from ai.egress.task_identity import _origin

    with pytest.raises(IdentityError) as info:
        _origin(_login_type(), fields)
    assert (info.value.status, info.value.code) == (403, code)
    # The refusal names the fields, never what they hold
    assert 'example' not in str(info.value)


@pytest.mark.parametrize(
    'host, origin',
    [
        # libpq's host list (R121 store_postgres item 10): every host, in the order given
        ('db1.example.com,db2.example.com', 'postgres://db1.example.com:5432,db2.example.com:5432'),
        # Each its own port or the port field's
        ('db1.example.com, db2.example.com:5433', 'postgres://db1.example.com:5432,db2.example.com:5433'),
        ('[fd00::1]:6000,10.0.0.7,fd00::2', 'postgres://[fd00::1]:6000,10.0.0.7:5432,[fd00::2]:5432'),
        # One host may carry its own port too
        ('db.example.com:5433', 'postgres://db.example.com:5433'),
        (','.join(f'h{n}' for n in range(8)), 'postgres://' + ','.join(f'h{n}:5432' for n in range(8))),
    ],
)
def test_a_postgres_connections_host_list_is_its_origin_in_order(host, origin):
    from ai.egress.task_identity import _origin

    assert _origin(_login_type(), {'host': host, 'port': '5432'}) == origin


@pytest.mark.parametrize(
    'protocol, host, sentence',
    [
        ('mysql', 'db1,db2', 'a host list is PostgreSQL'),
        ('mariadb', 'db1,db2', 'a host list is PostgreSQL'),
        ('postgres', ','.join(f'h{n}' for n in range(9)), 'more than 8 hosts'),
        ('postgres', 'db1.example.com,', 'not an address'),
        ('postgres', 'db1.example.com,db2.example.com:0', 'not an address'),
        ('postgres', 'db1.example.com,[db2.example.com]', 'not an address'),
        ('postgres', 'db1.example.com,db 2', 'not an address'),
    ],
)
def test_a_host_list_that_is_not_one_is_refused_naming_the_field(protocol, host, sentence):
    from ai.egress.task_identity import _origin

    with pytest.raises(IdentityError) as info:
        _origin(_login_type(protocol=protocol), {'host': host, 'port': '5432'})
    assert (info.value.code, sentence in str(info.value)) == ('bad_origin', True)
    # The refusal names the field, never an entry of the list it holds
    assert not [entry for entry in host.split(',') if entry.strip() and entry.strip() in str(info.value)]


def test_a_literal_host_and_port_need_no_fields():
    from ai.egress.task_identity import _origin

    assert _origin(_login_type(host='db.fixed.net', port='5433'), {}) == 'postgres://db.fixed.net:5433'


def test_only_the_tokens_digest_is_kept():
    identity = _identity()
    assert TOKEN not in repr(vars(identity))


# ==== Grants ==========================================================================


async def test_a_held_control_gets_the_stores_grant():
    store = _Store()
    granted = await _identity(store=store).grant(EngineRef('e1'), LABEL, 'openai')
    assert (granted.control_id, granted.account, granted.secrets) == (CONTROL_ID, 'work', {'apikey': SECRET})
    assert store.asked == [(CONTROL_ID, 'work', 'openai', ())]


async def test_a_control_the_engine_does_not_hold_is_refused_before_the_store_is_asked():
    store = _Store()
    with pytest.raises(IdentityError) as info:
        await _identity(held=(), store=store).grant(EngineRef('e1'), LABEL, 'openai')
    assert _refusal(info.value) == (403, 'not_held')
    assert store.asked == []


async def test_another_engines_control_is_refused():
    with pytest.raises(IdentityError) as info:
        await _identity(held=[('e2', CONTROL_ID)], store=_Store()).grant(EngineRef('e1'), LABEL, 'openai')
    assert _refusal(info.value) == (403, 'not_held')


async def test_admits_checks_the_hold_and_asks_no_account():
    store = _Store()
    await _identity(store=store).admits(EngineRef('e1'), LABEL)
    with pytest.raises(IdentityError) as info:
        await _identity(held=[('e2', CONTROL_ID)], store=store).admits(EngineRef('e1'), LABEL)
    assert _refusal(info.value) == (403, 'not_held')
    assert store.asked == []


async def test_with_no_store_every_label_is_refused():
    with pytest.raises(IdentityError) as info:
        await _identity().grant(EngineRef('e1'), LABEL, 'openai')
    assert _refusal(info.value) == (403, 'no_account')


async def test_an_account_the_store_does_not_have_is_refused():
    with pytest.raises(IdentityError) as info:
        await _identity(store=_Store()).grant(EngineRef('e1'), Label(CONTROL, 'nobody'), 'openai')
    assert _refusal(info.value) == (403, 'no_account')


async def test_a_grant_for_another_provider_is_refused():
    with pytest.raises(IdentityError) as info:
        await _identity(store=_Store(provider='anthropic')).grant(EngineRef('e1'), LABEL, 'openai')
    assert _refusal(info.value) == (403, 'wrong_provider')


async def test_the_labels_scopes_are_what_the_store_is_asked_for():
    store = _Store()
    await _identity(store=store).grant(EngineRef('e1'), Label(CONTROL, 'work', ('write', 'read')), 'openai')
    assert store.asked == [(CONTROL_ID, 'work', 'openai', ('read', 'write'))]


# ==== The binding (R396): a label is used only inside a request of its own control =====

OTHER = 'fedcba9876543210fedcba9876543210'
OTHER_ID = f'=control/{OTHER}'
BINDING_A = 'a' * 32
BINDING_B = 'b' * 32


class _Bindings:
    """
    The server's record of e1's bindings, as ``TaskServer._egress_binding`` answers it.

    e1 is shared by CONTROL (binding A) and OTHER (binding B); its engine-level
    work speaks for ``engine_level`` (None on a shared engine, the one holder
    of a private one).
    """

    def __init__(self, engine_level=None):
        self.open = {BINDING_A: CONTROL_ID, BINDING_B: OTHER_ID}
        self.engine_level = engine_level
        self.asked = []

    def __call__(self, engine_id, binding):
        self.asked.append((engine_id, binding))
        if engine_id != 'e1':
            return None
        return self.open.get(binding, self.engine_level) if binding else self.engine_level


def _shared(store=None, bindings=None):
    """A TaskIdentity for e1, which CONTROL and OTHER both hold, asking ``bindings``."""
    pairs = {('e1', CONTROL_ID), ('e1', OTHER_ID)}
    identity = TaskIdentity(
        holds=lambda engine, control: (engine, control) in pairs,
        binding=bindings if bindings is not None else _Bindings(),
        accounts=store,
    )
    identity.register('e1', TOKEN)
    return identity


async def test_a_label_inside_its_own_controls_binding_gets_the_grant():
    store = _Store()
    granted = await _shared(store).grant(EngineRef('e1', BINDING_A), LABEL, 'openai')
    assert granted.control_id == CONTROL_ID
    assert store.asked == [(CONTROL_ID, 'work', 'openai', ())]


async def test_a_label_inside_another_holders_binding_is_refused_before_the_store_is_asked():
    # Failing first: the engine holds both controls, so the hold alone let A's request spend B's credential
    store = _Store()
    with pytest.raises(IdentityError) as info:
        await _shared(store).grant(EngineRef('e1', BINDING_B), LABEL, 'openai')
    assert _refusal(info.value) == (403, 'not_bound')
    assert 'a label is used only inside a request of its own control' in str(info.value)
    assert store.asked == []


async def test_a_binding_not_open_is_refused_on_a_shared_engine():
    # a named binding that is no live request of the label's control: the one refusal made by default
    store = _Store()
    with pytest.raises(IdentityError) as info:
        await _shared(store).grant(EngineRef('e1', 'c' * 32), LABEL, 'openai')
    assert _refusal(info.value) == (403, 'not_bound')
    assert store.asked == []


async def test_admits_checks_the_binding_after_the_hold():
    bindings = _Bindings()
    identity = _shared(bindings=bindings)
    with pytest.raises(IdentityError) as info:
        await identity.admits(EngineRef('e2', BINDING_A), LABEL)
    assert _refusal(info.value) == (403, 'not_held')
    assert bindings.asked == []
    await identity.admits(EngineRef('e1', BINDING_A), LABEL)
    assert bindings.asked == [('e1', BINDING_A)]


async def test_a_cached_grant_is_refused_to_another_holders_binding():
    # The cache keeps the grant by engine and label, never by binding: the
    # binding is asked again before a hit is served
    store = _Store()
    cached = CachedIdentity(_shared(store))
    await cached.grant(EngineRef('e1', BINDING_A), LABEL, 'openai')
    await cached.grant(EngineRef('e1', BINDING_A), LABEL, 'openai')
    assert len(store.asked) == 1
    with pytest.raises(IdentityError) as info:
        await cached.grant(EngineRef('e1', BINDING_B), LABEL, 'openai')
    assert _refusal(info.value) == (403, 'not_bound')
    # the explicit none is served on the hold from the cache, with the switches off
    assert (await cached.grant(EngineRef('e1', ''), LABEL, 'openai')).control_id == CONTROL_ID
    assert len(store.asked) == 1


#: A carrier the tests put in the table, so the rule is tested whatever carriers the table holds today
EXEMPT = 'test_unbound_carrier'


@pytest.fixture(autouse=True)
def _exempt_carrier(monkeypatch):
    """Every test here sees EXEMPT among the exempt carriers; the switches are as they ship unless a test sets them."""
    monkeypatch.setitem(UNBOUND_CARRIERS, EXEMPT, 'a carrier the tests name')


def _switches(monkeypatch, *, none=False, unhooked=False):
    """Set the two switches for one test; monkeypatch puts them back."""
    monkeypatch.setattr(task_identity, 'NONE_REFUSED', none)
    monkeypatch.setattr(task_identity, 'UNHOOKED_REFUSED', unhooked)


def _unhooked(carrier='openai', engine='e1'):
    """A request that names no binding part at all, as every lane maps one (parse_binding gives None)."""
    return EngineRef(engine).with_binding(None, carrier)


def _none(carrier='openai', engine='e1'):
    """A hooked request that names the explicit none (parse_binding gives '')."""
    return EngineRef(engine).with_binding('', carrier)


def _served(state, carrier, engine='e1'):
    """How many requests of one state, carrier and engine were served on their hold alone so far."""
    return unbound_accepted().get((state, carrier, engine), 0)


def _refused(code, carrier, engine='e1'):
    """How many binding refusals of one code, carrier and engine were made so far."""
    return binding_refusals().get((code, carrier, engine), 0)


#: The two no-binding states, each with the request that has it
NO_BINDING_STATES = [pytest.param(_none, STATE_NONE, id='none'), pytest.param(_unhooked, STATE_UNHOOKED, id='unhooked')]


def test_a_binding_part_maps_to_three_states():
    # no part is unhooked; the explicit none and a binding are hooked, the none with no binding
    assert (_unhooked().binding, _unhooked().hooked) == ('', False)
    assert (_none().binding, _none().hooked) == ('', True)
    bound = EngineRef('e1').with_binding(BINDING_A, 'openai')
    assert (bound.binding, bound.hooked, bound.carrier) == (BINDING_A, True, 'openai')
    # a lane that never names the state reads as the explicit none
    assert EngineRef('e1').hooked is True


def test_both_switches_ship_off():
    # Rod's decisions item 59: a customer's node and a library's own thread are not broken by default
    assert task_identity.NONE_REFUSED is False and task_identity.UNHOOKED_REFUSED is False


def test_the_exempt_carriers():
    # With the switches off the table changes nothing; it lists the carriers served even with a switch on.
    # pymilvus names its binding per call (R396 step 2 piece i); a node global's beginGlobal names the request
    # that triggered it (piece ii); the C++ S3 and Azure blob signers and the CONNECT tunnel read the binding the
    # engine makes current (piece iii). A signing SDK stays: a botocore session built before the hook (R401)
    assert set(UNBOUND_CARRIERS) - {EXEMPT} == {SIGNING_CARRIER}
    for carrier in ('milvus', 'postgres', 'mysql', 'mariadb', 'qdrant', 's3', 'azure_blob', CONNECT_CARRIER):
        assert carrier not in UNBOUND_CARRIERS


@pytest.mark.parametrize(('make', 'state'), NO_BINDING_STATES)
async def test_with_the_switches_off_no_binding_is_served_on_a_shared_engine_and_counted(make, state):
    # Failing first: R396 as first shipped refused the explicit none here, and no part with it
    store = _Store()
    before, other = _served(state, 'openai'), _served(STATE_UNHOOKED if state == STATE_NONE else STATE_NONE, 'openai')
    granted = await CachedIdentity(_shared(store)).grant(make('openai'), LABEL, 'openai')
    assert granted.control_id == CONTROL_ID
    assert _served(state, 'openai') == before + 1
    # counted under its own state only
    assert _served(STATE_UNHOOKED if state == STATE_NONE else STATE_NONE, 'openai') == other


async def test_the_two_states_are_counted_apart_by_type_and_engine():
    # a second engine e2 holds the label's control too, and its engine-level work speaks for no one control
    pairs = {('e1', CONTROL_ID), ('e1', OTHER_ID), ('e2', CONTROL_ID)}
    identity = TaskIdentity(holds=lambda engine, control: (engine, control) in pairs, binding=_Bindings())
    before = unbound_accepted()
    await identity.admits(_none('openai'), LABEL)
    await identity.admits(_none('openai'), LABEL)
    await identity.admits(_unhooked('openai'), LABEL)
    await identity.admits(_unhooked('postgres'), LABEL)
    await identity.admits(_none('openai', engine='e2'), LABEL)
    after = unbound_accepted()

    def grew(key):
        return after.get(key, 0) - before.get(key, 0)

    assert grew((STATE_NONE, 'openai', 'e1')) == 2
    assert grew((STATE_UNHOOKED, 'openai', 'e1')) == 1
    assert grew((STATE_UNHOOKED, 'postgres', 'e1')) == 1
    assert grew((STATE_NONE, 'openai', 'e2')) == 1


async def test_an_ended_launchs_counts_roll_up_and_the_tables_keep_live_engines_only():
    # Failing first: the counts were keyed by engine for the process's life, one entry per launch x carrier x
    # state. At the launch's end (revoke) they fold into ENDED_ENGINES: the totals stay, the engine's keys go
    ended = 'e-ended-' + 'x' * 8
    pairs = {(ended, CONTROL_ID), (ended, OTHER_ID), ('e-live', CONTROL_ID), ('e-live', OTHER_ID)}
    identity = TaskIdentity(holds=lambda engine, control: (engine, control) in pairs, binding=_Bindings())
    identity.register(ended, 'token-ended')
    accepted, refused = unbound_accepted(), binding_refusals()
    await identity.admits(_none('openai', engine=ended), LABEL)
    await identity.admits(_unhooked('postgres', engine=ended), LABEL)
    await identity.admits(_none('openai', engine='e-live'), LABEL)
    with pytest.raises(IdentityError):
        await identity.admits(EngineRef(ended, BINDING_B, 'openai'), LABEL)

    identity.revoke(ended)

    after_accepted, after_refused = unbound_accepted(), binding_refusals()
    assert not [key for key in (*after_accepted, *after_refused) if key[2] == ended]
    assert (
        after_accepted[(STATE_NONE, 'openai', ENDED_ENGINES)]
        == accepted.get((STATE_NONE, 'openai', ENDED_ENGINES), 0) + accepted.get((STATE_NONE, 'openai', ended), 0) + 1
    )
    assert (
        after_accepted[(STATE_UNHOOKED, 'postgres', ENDED_ENGINES)]
        == accepted.get((STATE_UNHOOKED, 'postgres', ENDED_ENGINES), 0)
        + accepted.get((STATE_UNHOOKED, 'postgres', ended), 0)
        + 1
    )
    assert (
        after_refused[('not_bound', 'openai', ENDED_ENGINES)]
        == refused.get(('not_bound', 'openai', ENDED_ENGINES), 0) + 1
    )
    # the pair: a live engine keeps its own keys
    assert after_accepted[(STATE_NONE, 'openai', 'e-live')] == accepted.get((STATE_NONE, 'openai', 'e-live'), 0) + 1


async def test_with_the_none_switch_on_the_explicit_none_is_refused_on_a_shared_engine_and_counted(monkeypatch):
    _switches(monkeypatch, none=True)
    store = _Store()
    before = _refused('no_binding', 'openai')
    with pytest.raises(IdentityError) as info:
        await CachedIdentity(_shared(store)).grant(_none('openai'), LABEL, 'openai')
    assert _refusal(info.value) == (403, 'no_binding')
    assert str(info.value) == NO_BINDING_REFUSAL
    assert store.asked == []
    assert _refused('no_binding', 'openai') == before + 1
    # the pair: the other state is its own switch's, still off
    await _shared().admits(_unhooked('openai'), LABEL)


async def test_with_the_unhooked_switch_on_no_part_is_refused_naming_the_fix(monkeypatch):
    _switches(monkeypatch, unhooked=True)
    store = _Store()
    before = _refused('no_binding', 'openai')
    with pytest.raises(IdentityError) as info:
        await CachedIdentity(_shared(store)).grant(_unhooked('openai'), LABEL, 'openai')
    assert _refusal(info.value) == (403, 'no_binding')
    assert str(info.value) == UNHOOKED_REFUSAL
    assert 'no binding part' in str(info.value)
    for hook in ('self.server.http', 'self.server.db_engine', 'self.server.db_connect'):
        assert hook in str(info.value)
    assert store.asked == []
    assert _refused('no_binding', 'openai') == before + 1
    # the pair: the explicit none is its own switch's, still off
    await _shared().admits(_none('openai'), LABEL)


@pytest.mark.parametrize(
    'carrier', ['milvus', 'postgres', 'mysql', 'mariadb', 'qdrant', 's3', 'azure_blob', CONNECT_CARRIER]
)
async def test_with_the_none_switch_on_a_carrier_that_names_its_binding_is_refused_with_none(monkeypatch, carrier):
    # the strict rule as first shipped, now behind the switch: these carriers name their binding
    _switches(monkeypatch, none=True)
    with pytest.raises(IdentityError) as info:
        await _shared().admits(_none(carrier), LABEL)
    assert _refusal(info.value) == (403, 'no_binding')
    await _shared().admits(EngineRef('e1', BINDING_A, carrier), LABEL)


@pytest.mark.parametrize('carrier', [EXEMPT, SIGNING_CARRIER])
@pytest.mark.parametrize(('make', 'state'), NO_BINDING_STATES)
async def test_an_exempt_carrier_is_served_and_counted_with_both_switches_on(monkeypatch, carrier, make, state):
    _switches(monkeypatch, none=True, unhooked=True)
    before = _served(state, carrier)
    await _shared().admits(make(carrier), LABEL)
    assert _served(state, carrier) == before + 1


@pytest.mark.parametrize('name', ['signing', 'connect'])
@pytest.mark.parametrize(('make', 'state'), NO_BINDING_STATES)
async def test_a_credential_type_named_like_a_lane_is_no_lane(monkeypatch, name, make, state):
    # Failing first (CodeRabbit on #3746): a request's carrier is its type's name, and a type a node registers may
    # be named "signing", which was the signing lane's carrier: with a switch on it was served as the exempt lane,
    # and its counts merged with the lane's. A lane's carrier holds a ":", which no type name can
    from ai.egress.credential_types import TYPE_NAME

    assert parse_type(name, bearer()).name == name
    assert not TYPE_NAME.fullmatch(SIGNING_CARRIER) and not TYPE_NAME.fullmatch(CONNECT_CARRIER)
    _switches(monkeypatch, none=True, unhooked=True)
    lane = _served(state, SIGNING_CARRIER)
    with pytest.raises(IdentityError) as info:
        await _shared().admits(make(name), LABEL)
    assert _refusal(info.value) == (403, 'no_binding')
    # the pair: the real signing lane is still served and counted, under its own carrier only
    await _shared().admits(make(SIGNING_CARRIER), LABEL)
    assert _served(state, SIGNING_CARRIER) == lane + 1


@pytest.mark.parametrize(('none', 'unhooked'), [(False, False), (True, True)])
@pytest.mark.parametrize(('make', 'state'), NO_BINDING_STATES)
async def test_on_a_private_engine_no_binding_is_its_holders_work_whatever_the_switches(
    monkeypatch, none, unhooked, make, state
):
    # a private engine one control holds (a listener's, a scan's): its work outside a request is that control's
    _switches(monkeypatch, none=none, unhooked=unhooked)
    before = unbound_accepted()
    identity = _shared(_Store(), _Bindings(engine_level=CONTROL_ID))
    # through the cache, as the relays ask: its admits is the counted check (TaskIdentity.grant's own is not)
    assert (await CachedIdentity(identity).grant(make('openai'), LABEL, 'openai')).control_id == CONTROL_ID
    # not a residual there: nothing is counted
    assert unbound_accepted() == before


async def test_with_the_none_switch_on_engine_level_work_speaks_for_its_one_holder_only(monkeypatch):
    _switches(monkeypatch, none=True)
    identity = _shared(_Store(), _Bindings(engine_level=CONTROL_ID))
    await identity.admits(_none('openai'), LABEL)
    with pytest.raises(IdentityError) as info:
        await identity.admits(_none('openai'), Label(OTHER, 'work'))
    assert _refusal(info.value) == (403, 'no_binding')


@pytest.mark.parametrize(('make', 'state'), NO_BINDING_STATES)
async def test_no_binding_never_reaches_a_control_the_engine_does_not_hold(make, state):
    before = binding_refusals()
    with pytest.raises(IdentityError) as info:
        await _shared().admits(make('openai'), Label('9' * 32, 'work'))
    assert _refusal(info.value) == (403, 'not_held')
    # not the binding's refusal: not counted among them
    assert binding_refusals() == before


@pytest.mark.parametrize(('make', 'state'), NO_BINDING_STATES)
async def test_each_request_through_the_cache_is_counted_once_hit_or_miss(make, state):
    cached = CachedIdentity(_shared(_Store()))
    before = _served(state, 'openai')
    await cached.grant(make('openai'), LABEL, 'openai')  # a miss: admits, then the grant's own check
    assert _served(state, 'openai') == before + 1
    await cached.grant(make('openai'), LABEL, 'openai')  # a hit: admits alone
    assert _served(state, 'openai') == before + 2


class _GatedStore(_Store):
    """A store whose lookups wait until ``gate`` is set, so a test can cancel the request that owns one."""

    def __init__(self) -> None:
        super().__init__()
        self.gate = asyncio.Event()

    async def lookup(self, control_id, account, provider, scopes=()):
        await self.gate.wait()
        return await super().lookup(control_id, account, provider, scopes)


@pytest.mark.parametrize(('make', 'state'), NO_BINDING_STATES)
async def test_a_waiter_asking_afresh_after_its_shared_lookup_was_cancelled_is_counted_once(make, state):
    # Failing first (CodeRabbit on #3746): the waiter's fresh ask went through admits again, so two requests made
    # three counts. Its admission is still checked (the pair below); it was counted as it first asked
    store = _GatedStore()
    cached = CachedIdentity(_shared(store))
    before = _served(state, 'openai')
    owner = asyncio.create_task(cached.grant(make('openai'), LABEL, 'openai'))
    await asyncio.sleep(0)
    waiter = asyncio.create_task(cached.grant(make('openai'), LABEL, 'openai'))
    await asyncio.sleep(0)
    assert _served(state, 'openai') == before + 2
    owner.cancel()
    await asyncio.sleep(0)
    store.gate.set()
    assert (await waiter).control_id == CONTROL_ID
    with pytest.raises(asyncio.CancelledError):
        await owner
    assert _served(state, 'openai') == before + 2


async def test_a_waiter_asking_afresh_is_still_checked_and_refused_once_its_hold_is_gone():
    # the pair: the fresh ask counts nothing, but its admission is checked again: the hold released meanwhile
    # is refused, never served from the lookup the cancelled owner started
    pairs = {('e1', CONTROL_ID), ('e1', OTHER_ID)}
    store = _GatedStore()
    cached = CachedIdentity(
        TaskIdentity(holds=lambda engine, control: (engine, control) in pairs, binding=_Bindings(), accounts=store)
    )
    owner = asyncio.create_task(cached.grant(_none('openai'), LABEL, 'openai'))
    await asyncio.sleep(0)
    waiter = asyncio.create_task(cached.grant(_none('openai'), LABEL, 'openai'))
    await asyncio.sleep(0)
    pairs.discard(('e1', CONTROL_ID))
    owner.cancel()
    await asyncio.sleep(0)
    store.gate.set()
    with pytest.raises(IdentityError) as info:
        await waiter
    assert _refusal(info.value) == (403, 'not_held')
    with pytest.raises(asyncio.CancelledError):
        await owner


async def test_a_waiter_whose_binding_ended_while_it_waited_is_refused_and_counted_once():
    # CodeRabbit round 2 on #3746: a bound waiter was admitted (a bound admission counts nothing), then its binding
    # ended while the shared lookup it waited on was cancelled; its fresh ask is refused not_bound, and that refusal
    # is new: counted once, with its debug line. Its hold is kept, so only the binding refuses it
    bindings = _Bindings()
    store = _GatedStore()
    cached = CachedIdentity(_shared(store, bindings))
    bound = EngineRef('e1', BINDING_A, 'openai')
    before = _refused('not_bound', 'openai')
    owner = asyncio.create_task(cached.grant(bound, LABEL, 'openai'))
    await asyncio.sleep(0)
    waiter = asyncio.create_task(cached.grant(bound, LABEL, 'openai'))
    await asyncio.sleep(0)
    assert _refused('not_bound', 'openai') == before
    del bindings.open[BINDING_A]
    owner.cancel()
    await asyncio.sleep(0)
    store.gate.set()
    with pytest.raises(IdentityError) as info:
        await waiter
    assert _refusal(info.value) == (403, 'not_bound')
    assert _refused('not_bound', 'openai') == before + 1
    with pytest.raises(asyncio.CancelledError):
        await owner


async def test_the_unprefixed_routes_candidates_count_no_refusal_until_the_route_counts_it():
    # The pair: a candidate asked uncounted (EngineRef.uncounted) counts no refusal, since the route's own counted
    # check counts the request once; a recheck (EngineRef.recheck) counts a refusal but no request served on its hold
    before = _refused('not_bound', 'openai')
    with pytest.raises(IdentityError):
        await _shared().admits(EngineRef('e1', BINDING_B, 'openai').uncounted(), LABEL)
    assert _refused('not_bound', 'openai') == before
    with pytest.raises(IdentityError):
        await _shared().admits(EngineRef('e1', BINDING_B, 'openai').recheck(), LABEL)
    assert _refused('not_bound', 'openai') == before + 1
    served = _served(STATE_NONE, 'openai')
    await _shared().admits(_none('openai').recheck(), LABEL)
    assert _served(STATE_NONE, 'openai') == served


async def test_a_cached_grant_is_refused_to_a_state_switched_on(monkeypatch):
    # the grant is cached by engine and label only: the state is checked again before a hit is served
    cached = CachedIdentity(_shared(_Store()))
    await cached.grant(_unhooked('openai'), LABEL, 'openai')
    _switches(monkeypatch, none=True)
    with pytest.raises(IdentityError) as info:
        await cached.grant(_none('openai'), LABEL, 'openai')
    assert _refusal(info.value) == (403, 'no_binding')


async def test_an_exempt_carriers_bound_request_is_still_checked_and_its_refusal_counted():
    # naming a binding, an exempt carrier is held to it: another holder's is refused, its own passes
    served = unbound_accepted()
    refused = _refused('not_bound', EXEMPT)
    with pytest.raises(IdentityError) as info:
        await _shared().admits(EngineRef('e1', BINDING_B, EXEMPT), LABEL)
    assert _refusal(info.value) == (403, 'not_bound')
    await _shared().admits(EngineRef('e1', BINDING_A, EXEMPT), LABEL)
    assert unbound_accepted() == served
    assert _refused('not_bound', EXEMPT) == refused + 1


async def test_a_not_bound_refusal_through_the_cache_is_counted_once():
    store = _Store()
    before = _refused('not_bound', 'openai')
    with pytest.raises(IdentityError):
        await CachedIdentity(_shared(store)).grant(EngineRef('e1', BINDING_B, 'openai'), LABEL, 'openai')
    assert _refused('not_bound', 'openai') == before + 1
    # the pair: a request inside its own binding is neither refused nor counted
    await CachedIdentity(_shared(store)).grant(EngineRef('e1', BINDING_A, 'openai'), LABEL, 'openai')
    assert _refused('not_bound', 'openai') == before + 1


def _r396_lines(caplog):
    """The R396 debug lines logged so far."""
    return [r.getMessage() for r in caplog.records if 'R396' in r.getMessage()]


def _names_nothing_of_the_label(line):
    """No account, control or binding in a line."""
    for secretish in (LABEL.account, CONTROL, OTHER, BINDING_A, BINDING_B):
        assert secretish not in line


@pytest.mark.parametrize(('make', 'state'), NO_BINDING_STATES)
async def test_the_served_debug_line_names_the_state_the_carrier_and_the_engine_only(caplog, make, state):
    with caplog.at_level(logging.DEBUG, logger='ai.egress.task_identity'):
        await _shared().admits(make('openai'), LABEL)
    lines = _r396_lines(caplog)
    assert len(lines) == 1 and state in lines[0] and 'openai' in lines[0] and 'e1' in lines[0]
    _names_nothing_of_the_label(lines[0])


async def test_the_refusal_debug_line_names_the_code_the_carrier_and_the_engine_only(caplog, monkeypatch):
    with caplog.at_level(logging.DEBUG, logger='ai.egress.task_identity'):
        with pytest.raises(IdentityError):
            await _shared().admits(EngineRef('e1', BINDING_B, 'openai'), LABEL)
        _switches(monkeypatch, unhooked=True)
        with pytest.raises(IdentityError):
            await _shared().admits(_unhooked('openai'), LABEL)
    lines = _r396_lines(caplog)
    assert len(lines) == 2
    assert 'not_bound' in lines[0] and 'no_binding' in lines[1]
    for line in lines:
        assert 'openai' in line and 'e1' in line
        _names_nothing_of_the_label(line)


async def test_with_no_binding_question_the_hold_alone_decides():
    # The package's own tests build identities with no binding question; the server always passes one
    assert (await _identity(store=_Store()).grant(EngineRef('e1', BINDING_B), LABEL, 'openai')).control_id == CONTROL_ID


# ==== The grant: what the node asked for, within what its connection allows =============

STORE = parse_type('store', bearer(scoped=True))
PLAIN = parse_type('plain', bearer())
BUCKETS = parse_type(
    'buckets',
    bearer(scoped=True, allow=[{'url': '^/c/($scopes)/.'}], objectPaths=['/c/{scope}/{object*}'], scopePatterns=True),
)


def test_a_configured_nodes_buckets_are_granted_by_name_or_by_a_pattern_of_its_connection():
    # a converted pipe's own pattern is granted only when its connection holds the same one, or "*"
    asked = ('logs-a', 'other', 'logs-*', 'logs-b*')
    assert granted_scopes(BUCKETS, ['logs-*'], (), asked) == ((), ('logs-a', 'logs-*'))
    assert granted_scopes(BUCKETS, ['*'], (), asked) == ((), asked)
    # a type that takes no patterns: "logs-*" is the name it spells
    assert granted_scopes(STORE, ['logs-*'], (), asked) == ((), ('logs-*',))


def test_a_grant_is_the_nodes_ask_within_the_connections_scopes():
    names, targets = granted_scopes(STORE, ['read', 'write', 'docs', 'notes'], ('read', 'write'), ('docs', 'other'))
    # an empty label asks for the node's own names; a target the connection does not allow is left out
    assert (names, targets) == (('read', 'write'), ('docs',))


def test_a_label_asking_for_part_of_the_nodes_names_gets_that_part():
    assert granted_scopes(STORE, ['read', 'write'], ('read', 'write'), (), ('read',)) == (('read',), ())
    # a per-call node (targets None): every target its connection lists, less its names, in one order
    assert granted_scopes(STORE, ['read', 'notes', 'write', 'docs'], ('read', 'write'), None) == (
        ('read', 'write'),
        ('docs', 'notes'),
    )


def test_a_label_asking_for_a_name_its_node_does_not_declare_is_refused():
    with pytest.raises(IdentityError) as info:
        granted_scopes(STORE, ['read', 'admin'], ('read',), (), ('admin',))
    assert (info.value.status, info.value.code) == (403, 'scope_not_granted')
    assert 'admin' in str(info.value) and 'does not declare' in str(info.value)


def test_a_name_the_connection_does_not_allow_is_refused_and_no_target_is_ever_named():
    with pytest.raises(IdentityError) as info:
        granted_scopes(STORE, ['docs'], ('read',), ('docs', 'secret-collection'))
    assert (info.value.status, info.value.code) == (403, 'scope_not_granted')
    assert 'read' in str(info.value) and 'secret-collection' not in str(info.value)


def test_a_login_asked_for_a_tier_or_a_database_its_connection_does_not_allow_gets_neither():
    """A login's label asks for a tier (``db_url`` puts the scopes asked for in it); the connection still decides.

    A read-only connection of one database: read on it is granted, write is
    refused before any tier is chosen, and another database is no target, so
    the lane refuses it (``database_not_allowed``, test_login_lane).
    """
    postgres = types_of(postgres={**login('postgres'), 'type': 'postgres'}).get('postgres')
    allowed = ['read', 'sales']

    assert granted_scopes(postgres, allowed, ('read', 'write'), ('sales',), ('read',)) == (('read',), ('sales',))

    with pytest.raises(IdentityError) as info:
        granted_scopes(postgres, allowed, ('read', 'write'), ('sales',), ('write',))
    assert (info.value.status, info.value.code) == (403, 'scope_not_granted')

    assert granted_scopes(postgres, allowed, ('read', 'write'), ('other',), ('read',)) == (('read',), ())


def test_a_connection_of_a_type_without_scopes_allows_nothing():
    # whatever its row holds: a node of such a type asks for nothing, and gets nothing
    assert granted_scopes(PLAIN, ['read'], (), ('docs',)) == ((), ())
    with pytest.raises(IdentityError):
        granted_scopes(PLAIN, ['read'], ('read',), ())


# ==== A type's default port (defaultPort) =================================================

#: A connection-origin type whose URL, naming no port, goes to Qdrant's 6333.
QDRANT_LIKE = parse_type('acme', bearer(defaultPort=6333))


@pytest.mark.parametrize(
    'url, origin',
    [
        # No port, either scheme: the type's own, as the old node always added it
        ('http://qdrant.internal', 'http://qdrant.internal:6333'),
        ('https://abc.eu-central.aws.cloud.qdrant.io', 'https://abc.eu-central.aws.cloud.qdrant.io:6333'),
        ('https://abc.cloud.qdrant.io/', 'https://abc.cloud.qdrant.io:6333'),
        # A base path stays after the port; an IPv6 address keeps its brackets
        ('http://qdrant.internal/base/', 'http://qdrant.internal:6333/base'),
        ('http://[fd00::5]', 'http://[fd00::5]:6333'),
        # An empty port (host:, which urlsplit reads as none) loses its colon, never host::6333
        ('http://q.example.com:/base', 'http://q.example.com:6333/base'),
        ('http://[fd00::5]:', 'http://[fd00::5]:6333'),
        # A URL that names a port keeps it, 443 and 80 included
        ('https://abc.cloud.qdrant.io:443', 'https://abc.cloud.qdrant.io:443'),
        ('http://localhost:80', 'http://localhost:80'),
        ('http://[fd00::5]:7000/b', 'http://[fd00::5]:7000/b'),
    ],
)
def test_a_url_naming_no_port_goes_to_the_types_default_port(url, origin):
    assert _origin(QDRANT_LIKE, {'url': url}) == origin


def test_a_type_with_no_default_port_keeps_the_schemes():
    assert _origin(PLAIN, {'url': 'http://qdrant.internal'}) == 'http://qdrant.internal'


#: A connection-origin type whose http URL, naming no port, goes to Milvus's 19530; https keeps 443.
MILVUS_LIKE = parse_type('acme', bearer(defaultPort={'http': 19530}))


@pytest.mark.parametrize(
    'url, origin',
    [
        # The old local profile: http://host:19530
        ('http://milvus.internal', 'http://milvus.internal:19530'),
        ('http://[fd00::7]/', 'http://[fd00::7]:19530'),
        # The old cloud profile: https://host on 443, a Zilliz Cloud serverless URL among them
        (
            'https://in03-abc.serverless.gcp-us-west1.cloud.zilliz.com',
            'https://in03-abc.serverless.gcp-us-west1.cloud.zilliz.com',
        ),
        # A port written is kept on either scheme
        ('http://milvus.internal:19531', 'http://milvus.internal:19531'),
        ('https://in01-abc.vectordb.zillizcloud.com:19536', 'https://in01-abc.vectordb.zillizcloud.com:19536'),
    ],
)
def test_a_default_port_by_scheme_applies_to_the_schemes_it_names_only(url, origin):
    assert _origin(MILVUS_LIKE, {'url': url}) == origin


def test_a_url_that_is_not_one_is_refused_before_any_port_is_added():
    with pytest.raises(IdentityError) as refused:
        _origin(QDRANT_LIKE, {'url': 'ftp://qdrant.internal'})
    assert refused.value.code == 'bad_origin'


# ==== A connection's own origin (customOrigin) ============================================


def _custom():
    """A fixed-origin type that lets a connection name its own (customEndpoint)."""
    return parse_type(
        'acme',
        bearer('https://api.example.com', names=('apikey', 'customEndpoint'), customOrigin='$customEndpoint'),
    )


def test_a_connection_s_own_origin_replaces_the_types_and_empty_it_is_the_types():
    assert _origin(_custom(), {'customEndpoint': 'https://api.example.internal/base/'}) == (
        'https://api.example.internal/base'
    )
    assert _origin(_custom(), {'customEndpoint': '  '}) == 'https://api.example.com'
    assert _origin(_custom(), {}) == 'https://api.example.com'


@pytest.mark.parametrize('value', ['ftp://x.example', 'https://u@x.example', 'not a url', 'https://x.example/?q'])
def test_a_connection_s_own_origin_that_is_not_one_is_refused_naming_the_field(value):
    with pytest.raises(IdentityError) as refused:
        _origin(_custom(), {'customEndpoint': value})
    assert (
        refused.value.code == 'bad_origin'
        and 'customEndpoint' in str(refused.value)
        and value not in str(refused.value)
    )
