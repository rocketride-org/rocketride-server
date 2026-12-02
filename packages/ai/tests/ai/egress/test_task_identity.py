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
from ai.egress.identity import EngineRef, Grant, IdentityError
from ai.egress.label import Label
from ai.egress.task_identity import TaskIdentity, granted_scopes

from .types_fixture import bearer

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


# ==== The grant: what the node asked for, within what its connection allows =============

STORE = parse_type('store', bearer(scoped=True))
PLAIN = parse_type('plain', bearer())


def test_a_grant_is_the_nodes_ask_within_the_connections_scopes():
    names, targets = granted_scopes(STORE, ['read', 'write', 'docs', 'notes'], ('read', 'write'), ('docs', 'other'))
    # an empty label asks for the node's own names; a target the connection does not allow is left out
    assert (names, targets) == (('read', 'write'), ('docs',))


def test_a_label_asking_for_part_of_the_nodes_names_gets_that_part():
    assert granted_scopes(STORE, ['read', 'write'], ('read', 'write'), (), ('read',)) == (('read',), ())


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


def test_a_connection_of_a_type_without_scopes_allows_nothing():
    # whatever its row holds: a node of such a type asks for nothing, and gets nothing
    assert granted_scopes(PLAIN, ['read'], (), ('docs',)) == ((), ())
    with pytest.raises(IdentityError):
        granted_scopes(PLAIN, ['read'], ('read',), ())
