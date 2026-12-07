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


import pytest

from ai.egress.credential_types import parse_type
from ai.egress.identity import EngineRef, IdentityError
from ai.egress.task_identity import TaskIdentity, _origin, granted_scopes

from .types_fixture import bearer, login, types_of

TOKEN = 'engine-token-abcdefghijklmnopqrstuvwxyz0123456789'
SECRET = 'sk-REAL-secret-value'


def _identity():
    """A TaskIdentity with e1 registered under TOKEN."""
    identity = TaskIdentity()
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
    assert TaskIdentity().register('e9', 'x') is False


async def test_a_revoked_token_is_refused_and_other_engines_keep_theirs():
    identity = _identity()
    identity.register('e2', 'token-of-e2')
    identity.revoke('e1')
    identity.revoke('never-registered')
    with pytest.raises(IdentityError):
        await identity.engine_for(TOKEN, '127.0.0.1')
    assert await identity.engine_for('token-of-e2', '127.0.0.1') == EngineRef('e2')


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
