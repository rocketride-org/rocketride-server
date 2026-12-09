# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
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
The account's cloud-database answer, ``DbDecision``, after R7.

The engine-start authorization (``AccountBase.authorize_db_target``) is gone:
a database is authorized per handle at its open (R7 §7.5), through the hook
the doors call. The answer keeps its shape, and its truthiness.
"""

from __future__ import annotations

import asyncio

import pytest

from ai.account.base import AccountBase, DbDecision, NoAccountCheck
from ai.account.oss import LOCAL_ORG_ID, _local_teams
from ai.account.oss import Account as OssAccount

#: A door target as the listener builds it (interface §3); the base hooks read none of it.
TARGET = {
    'org_id': 'org-1',
    'kind': 'org',
    'id': 'org-1',
    'how': 'org',
    'actor_user_id': 'alice',
    'door': 'database',
    'control_id': '=control/aaaa',
    'rung': 'spec',
    'limits': {},
    'owner_kind': 'user',
    'owner_id': 'alice',
}


class _MultiTenant(AccountBase):
    """An edition that is not OSS and overrides no doors hook: a saas account from before the doors' saas half."""

    capabilities = ('saas',)

    async def authenticate(self, credential):  # pragma: no cover - unused
        return None


class _Untagged(_MultiTenant):
    """An edition with no capabilities tag at all: the base's own empty default."""

    capabilities = ()


def _oss() -> OssAccount:
    """The OSS edition's account; the constructor needs a server, the doors hooks do not."""
    return OssAccount.__new__(OssAccount)


def test_the_single_tenant_edition_allows_a_door_and_reads_no_limits_as_today():
    account = _oss()
    decision = asyncio.run(account.authorize_door_target(dict(TARGET)))
    assert decision and decision.reason == 'single_tenant'
    assert asyncio.run(account.credential_limits(object(), deploy=False)) == {}


@pytest.mark.parametrize('edition', [_MultiTenant, _Untagged], ids=['saas-tag', 'no-tag'])
def test_a_multi_tenant_edition_with_no_override_refuses_every_door(edition):
    # The server fails closed by itself. Before: DbDecision(True, 'single_tenant') and {}
    account = edition()
    decision = asyncio.run(account.authorize_door_target(dict(TARGET)))
    assert not decision
    assert (decision.reason, decision.audit, decision.owner_id) == ('no_account_check', True, '')
    # A scoped key never reads as unlimited there: the limits refuse, and the door does not open
    with pytest.raises(NoAccountCheck):
        asyncio.run(account.credential_limits(object(), deploy=False))
    with pytest.raises(NoAccountCheck):
        asyncio.run(account.credential_limits(object(), deploy=True))


def test_the_single_tenant_edition_lists_its_one_team_for_its_own_org_only():
    # A person's callerless run may name a team of theirs; on OSS that is the one 'local' team,
    # the same list a sign-in's session carries
    account = _oss()
    teams = asyncio.run(account.person_teams(LOCAL_ORG_ID, 'local'))
    assert [team['id'] for team in teams] == ['local'] and teams == _local_teams()
    # The pair: another org has no teams here, so a run of it names none
    assert asyncio.run(account.person_teams('org-1', 'local')) == []


@pytest.mark.parametrize('edition', [_MultiTenant, _Untagged], ids=['saas-tag', 'no-tag'])
def test_a_multi_tenant_edition_with_no_override_reads_no_persons_teams(edition):
    # Fail closed: a team id on a person's callerless run never opens on an edition that cannot check it
    with pytest.raises(NoAccountCheck):
        asyncio.run(edition().person_teams('org-1', 'alice'))


def test_the_edition_is_read_from_its_class_never_the_environment(monkeypatch):
    # Nothing in the environment turns a multi-tenant edition single-tenant, or the reverse
    for name in ('RR_DB_BROKER_URL', 'RR_DB_BROKER_TOKEN'):
        monkeypatch.delenv(name, raising=False)
    assert not asyncio.run(_MultiTenant().authorize_door_target(dict(TARGET)))
    monkeypatch.setenv('RR_DB_BROKER_URL', 'https://broker.internal/provision')
    monkeypatch.setenv('RR_DB_BROKER_TOKEN', 'token')
    assert asyncio.run(_oss().authorize_door_target(dict(TARGET)))
    assert not asyncio.run(_MultiTenant().authorize_door_target(dict(TARGET)))


def test_a_denial_is_falsy():
    # A plain NamedTuple is always truthy, so `if decision:` would allow every denial
    assert not DbDecision(False, 'any_reason', True)
    assert DbDecision(True, 'single_tenant')


def test_an_allow_names_the_database_it_approved():
    # Callers provision decision.owner_id: '' is the org database and every denial's
    assert DbDecision(True, 'ok').owner_id == ''
    assert DbDecision(True, 'ok', False, 'team-1').owner_id == 'team-1'
    assert DbDecision(False, 'no').audit is False


def test_the_engine_start_authorization_is_gone():
    # R7 §7.5: nothing is approved at engine start, so the account has no start-time question
    assert not hasattr(AccountBase, 'authorize_db_target')
