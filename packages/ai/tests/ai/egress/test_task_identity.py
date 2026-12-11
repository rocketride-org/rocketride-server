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

"""Unit tests for ai.egress.task_identity: the engines this server launched, by their tokens' digests."""

from __future__ import annotations


import pytest

from ai.egress.identity import EngineRef, IdentityError
from ai.egress.task_identity import TaskIdentity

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


def test_only_the_tokens_digest_is_kept():
    identity = _identity()
    assert TOKEN not in repr(vars(identity))
