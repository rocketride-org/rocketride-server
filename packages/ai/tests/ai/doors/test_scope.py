# MIT License
#
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""
Whose data a node's door reaches (``door_scope.resolve_door_scope``): every row of the rule.

A request with a caller resolves through the caller on every rung; a run with
no caller through the rung it was started from; nothing crosses an org.
"""

import pytest

import ai.account
from ai.account.base import NoAccountCheck
from ai.account.models import AccountInfo
from ai.doors.scope import (
    DoorScope,
    ScopeRefused,
    resolve_door_scope,
    resolve_door_scope_live,
    scope_word,
    split_scope_word,
)
from ai.modules.task.task_control import DeploymentRef, TaskControl

# ==== Who calls ==================================================================


def _account(user, org, teams, order=(), endpoints=None, org_permissions=(), team_permissions=('task.data',)):
    """A caller's account: its org, its teams as ``(id, name)``, its stored team order, a key's endpoints, its roles."""
    return AccountInfo(
        userId=user,
        organization={
            'id': org,
            'name': org,
            'permissions': list(org_permissions),
            'teams': [{'id': tid, 'name': name, 'permissions': list(team_permissions)} for tid, name in teams],
        },
        teamOrder=list(order),
        endpoints=endpoints,
    )


#: Alice of org-1: member of Development and Ops, Ops first in her order (her default team).
ALICE = _account('alice', 'org-1', [('team-dev', 'Development'), ('team-ops', 'Ops')], order=['team-ops'])

#: Bob of org-2, calling org-1's publications from outside: his own team is Sales.
BOB = _account('bob', 'org-2', [('team-sales', 'Sales')])

#: Alice through an API key scoped to endpoints: hydration narrows her teams to the key's frozen team.
ALICE_KEY = _account('alice', 'org-1', [('team-dev', 'Development')], endpoints=['acme.monitor.*'])


def _control(rung, owner_kind, *, sent=False, user='', team='', org='org-1', env_team='', caller=''):
    """
    A control as the server records one: its rung, its owner (by kind) and its environment's team layer.

    ``sent``: a pipeline the caller sent (on @me, no deployment); otherwise a run of org-1's publication.
    """
    return TaskControl(
        rung=rung,
        owner_kind=owner_kind,
        userId=user,
        teamId=team,
        orgId=org,
        env_team=env_team,
        caller_id=caller,
        deployment=None if sent else DeploymentRef(org, f'={owner_kind}/{user or team or org}', 'acme.monitor'),
    )


#: Controls of one pipe as a caller reaches them: their sent pipeline, and org-1's publication on each rung.
RUNGS = {
    'sent': _control('me', 'user', sent=True, user='alice', team='team-ops', env_team='team-ops', caller='alice'),
    'me': _control('me', 'user', user='alice', team='team-ops', env_team='team-ops', caller='alice'),
    'team': _control('team', 'team', user='alice', team='team-dev', env_team='team-ops', caller='alice'),
    'org': _control('org', 'org', user='alice', env_team='team-ops', caller='alice'),
    'public': _control('public', 'user', user='alice', env_team='team-ops', caller='alice'),
}


def _scope(owner, org='org-1'):
    """The scope expected: its org and its kind-qualified identity."""
    return DoorScope(org, owner)


# ==== A request with a caller ====================================================


@pytest.mark.parametrize('rung', sorted(RUNGS))
def test_a_caller_reaches_their_own_scopes_on_every_rung(rung):
    control = RUNGS[rung]
    # Unscoped and @me: the caller, whoever owns the control
    assert resolve_door_scope(control, ALICE, None) == _scope('=user/alice')
    assert resolve_door_scope(control, ALICE, '') == _scope('=user/alice')
    assert resolve_door_scope(control, ALICE, '@me') == _scope('=user/alice')
    # @team: the caller's default team (the first of her order), never the publication's team
    assert resolve_door_scope(control, ALICE, '@team') == _scope('=team/team-ops')
    # @org: the caller's org
    assert resolve_door_scope(control, ALICE, '@org') == _scope('=org/org-1')
    # A team she is a member of, by name in any case
    assert resolve_door_scope(control, ALICE, '@Development') == _scope('=team/team-dev')
    assert resolve_door_scope(control, ALICE, '@development') == _scope('=team/team-dev')


@pytest.mark.parametrize('rung', sorted(RUNGS))
def test_a_named_team_the_caller_is_no_member_of_is_refused(rung):
    with pytest.raises(ScopeRefused, match="not a member of a team named 'Sales'"):
        resolve_door_scope(RUNGS[rung], ALICE, '@Sales')
    with pytest.raises(ScopeRefused, match='not a member'):
        resolve_door_scope(RUNGS[rung], ALICE, '@Finance')


def test_two_callers_of_one_team_publication_reach_two_scopes():
    # One control per caller on a team rung, and even one control: the caller decides
    control = RUNGS['team']
    carol = _account('carol', 'org-1', [('team-dev', 'Development')])
    assert resolve_door_scope(control, ALICE, None).owner == '=user/alice'
    assert resolve_door_scope(control, carol, None).owner == '=user/carol'
    # Their default teams too: hers is Ops, Carol's Development
    assert resolve_door_scope(control, ALICE, '@team').owner == '=team/team-ops'
    assert resolve_door_scope(control, carol, '@team').owner == '=team/team-dev'


def test_a_caller_from_another_org_gets_their_own_orgs_scopes():
    # Bob of org-2 calls org-1's @public publication; the control may carry org-1's records
    control = _control('public', 'org', org='org-1')
    assert resolve_door_scope(control, BOB, None) == _scope('=user/bob', 'org-2')
    assert resolve_door_scope(control, BOB, '@org') == _scope('=org/org-2', 'org-2')
    assert resolve_door_scope(control, BOB, '@team') == _scope('=team/team-sales', 'org-2')
    assert resolve_door_scope(control, BOB, '@Sales') == _scope('=team/team-sales', 'org-2')
    # org-1's team names mean nothing in his org
    with pytest.raises(ScopeRefused, match='not a member'):
        resolve_door_scope(control, BOB, '@Development')


def test_a_scoped_key_reaches_its_frozen_team_and_no_other():
    control = RUNGS['team']
    assert resolve_door_scope(control, ALICE_KEY, '@team') == _scope('=team/team-dev')
    assert resolve_door_scope(control, ALICE_KEY, '@Development') == _scope('=team/team-dev')
    with pytest.raises(ScopeRefused, match='frozen to its own team; @Ops names another'):
        resolve_door_scope(control, ALICE_KEY, '@Ops')
    # Her own scope is still hers
    assert resolve_door_scope(control, ALICE_KEY, None) == _scope('=user/alice')


def test_a_scoped_key_pinned_to_no_one_team_has_no_default_team():
    # A key whose session carries two teams resolves no team at all (fail closed)
    unpinned = _account('alice', 'org-1', [('team-dev', 'Development'), ('team-ops', 'Ops')], endpoints=['a.b.*'])
    with pytest.raises(ScopeRefused, match='no default team'):
        resolve_door_scope(RUNGS['me'], unpinned, '@team')


def test_a_caller_with_no_team_or_no_org_is_refused_those_scopes():
    loner = AccountInfo(userId='dan', organization=None)
    assert resolve_door_scope(RUNGS['sent'], loner, None) == _scope('=user/dan', '')
    with pytest.raises(ScopeRefused, match='no default team'):
        resolve_door_scope(RUNGS['sent'], loner, '@team')
    with pytest.raises(ScopeRefused, match='belongs to no organization'):
        resolve_door_scope(RUNGS['sent'], loner, '@org')


@pytest.mark.parametrize('rung', sorted(RUNGS))
def test_a_caller_reaches_a_team_of_theirs_by_id_on_every_rung(rung):
    # A member reaches her team by its id, as by its name; the kind in any case, the id exactly
    control = RUNGS[rung]
    assert resolve_door_scope(control, ALICE, '=team/team-dev') == _scope('=team/team-dev')
    assert resolve_door_scope(control, ALICE, '=team/team-ops') == _scope('=team/team-ops')
    assert resolve_door_scope(control, ALICE, '=Team/team-dev') == _scope('=team/team-dev')
    assert resolve_door_scope(control, ALICE, '=TEAM/team-dev') == _scope('=team/team-dev')
    # The id is compared exactly: another spelling is no team of hers
    with pytest.raises(ScopeRefused, match="not a member of team 'TEAM-DEV'"):
        resolve_door_scope(control, ALICE, '=team/TEAM-DEV')


@pytest.mark.parametrize('rung', sorted(RUNGS))
def test_a_team_id_the_caller_is_no_member_of_is_refused(rung):
    # A team of her own org she is not in, and another org's team: neither is in her session
    with pytest.raises(ScopeRefused, match="=team/team-fin: You are not a member of team 'team-fin'"):
        resolve_door_scope(RUNGS[rung], ALICE, '=team/team-fin')
    with pytest.raises(ScopeRefused, match="not a member of team 'team-sales'"):
        resolve_door_scope(RUNGS[rung], ALICE, '=team/team-sales')


def test_a_team_admin_reaches_the_team_by_id():
    # team.admin is a role on a membership: the admin's session lists the team
    admin = _account('erin', 'org-1', [('team-dev', 'Development')], team_permissions=('team.admin', 'task.data'))
    assert resolve_door_scope(RUNGS['me'], admin, '=team/team-dev') == _scope('=team/team-dev')
    with pytest.raises(ScopeRefused, match='not a member'):
        resolve_door_scope(RUNGS['me'], admin, '=team/team-ops')


def test_an_org_admin_reaches_every_team_of_the_org_by_id_and_no_other_orgs():
    # An org admin's session lists every team of the org (the account's hydration), member or not
    org_admin = _account(
        'frank',
        'org-1',
        [('team-dev', 'Development'), ('team-ops', 'Ops'), ('team-fin', 'Finance')],
        org_permissions=('org.admin',),
    )
    assert resolve_door_scope(RUNGS['org'], org_admin, '=team/team-fin') == _scope('=team/team-fin')
    assert resolve_door_scope(RUNGS['sent'], org_admin, '=team/team-ops') == _scope('=team/team-ops')
    # Never a team of another org: his session holds his own org only
    with pytest.raises(ScopeRefused, match="not a member of team 'team-sales'"):
        resolve_door_scope(RUNGS['org'], org_admin, '=team/team-sales')


def test_a_caller_from_another_org_reaches_their_own_orgs_teams_by_id_only():
    control = _control('public', 'org', org='org-1')
    assert resolve_door_scope(control, BOB, '=team/team-sales') == _scope('=team/team-sales', 'org-2')
    with pytest.raises(ScopeRefused, match="not a member of team 'team-dev'"):
        resolve_door_scope(control, BOB, '=team/team-dev')


def test_a_scoped_key_reaches_its_own_team_by_id_and_no_other():
    control = RUNGS['team']
    assert resolve_door_scope(control, ALICE_KEY, '=team/team-dev') == _scope('=team/team-dev')
    with pytest.raises(ScopeRefused, match='frozen to its own team; =team/team-ops names another'):
        resolve_door_scope(control, ALICE_KEY, '=team/team-ops')


def test_a_caller_with_no_user_id_has_no_own_scope():
    with pytest.raises(ScopeRefused, match='no user'):
        resolve_door_scope(RUNGS['sent'], AccountInfo(userId=''), None)


# ==== A run with no caller =======================================================


def test_a_persons_run_with_no_caller_is_that_persons():
    # A scan on a Play (a sent pipeline, on @me) and a listener of an @me deployment (the billing stamp is its team layer)
    for control in (
        _control('me', 'user', sent=True, user='alice', team='team-ops', env_team='team-ops', caller='alice'),
        _control('me', 'user', user='alice', team='team-ops', env_team='team-ops'),
    ):
        assert resolve_door_scope(control, None, None) == _scope('=user/alice')
        assert resolve_door_scope(control, None, '@me') == _scope('=user/alice')
        assert resolve_door_scope(control, None, '@team') == _scope('=team/team-ops')
        assert resolve_door_scope(control, None, '@org') == _scope('=org/org-1')


def test_a_persons_run_with_no_team_layer_has_no_team():
    control = _control('me', 'user', user='alice')
    with pytest.raises(ScopeRefused, match='no team'):
        resolve_door_scope(control, None, '@team')


def test_a_team_deployment_with_no_caller_is_the_teams():
    control = _control('team', 'team', team='team-dev', env_team='team-dev')
    assert resolve_door_scope(control, None, None) == _scope('=team/team-dev')
    assert resolve_door_scope(control, None, '@team') == _scope('=team/team-dev')
    assert resolve_door_scope(control, None, '@org') == _scope('=org/org-1')
    with pytest.raises(ScopeRefused, match='team deployment run with no caller has no user'):
        resolve_door_scope(control, None, '@me')


@pytest.mark.parametrize('rung', ['org', 'public'])
def test_an_org_deployment_with_no_caller_is_the_orgs(rung):
    # An unattended @public run is owned by the publishing org, as an @org one is
    control = _control(rung, 'org')
    assert resolve_door_scope(control, None, None) == _scope('=org/org-1')
    assert resolve_door_scope(control, None, '@org') == _scope('=org/org-1')
    with pytest.raises(ScopeRefused, match='org deployment run with no caller has no team'):
        resolve_door_scope(control, None, '@team')
    with pytest.raises(ScopeRefused, match='org deployment run with no caller has no user'):
        resolve_door_scope(control, None, '@me')


@pytest.mark.parametrize(
    'control',
    [
        _control('me', 'user', sent=True, user='alice', env_team='team-ops', caller='alice'),
        _control('team', 'team', team='team-dev'),
        _control('org', 'org'),
    ],
)
def test_a_run_with_no_caller_resolves_no_team_name(control):
    with pytest.raises(ScopeRefused, match='no caller resolves no team name'):
        resolve_door_scope(control, None, '@Development')


def test_a_team_deployment_with_no_caller_names_its_own_team_by_id_only():
    control = _control('team', 'team', team='team-dev', env_team='team-dev')
    assert resolve_door_scope(control, None, '=team/team-dev') == _scope('=team/team-dev')
    assert resolve_door_scope(control, None, '=Team/team-dev') == _scope('=team/team-dev')
    with pytest.raises(ScopeRefused, match='team deployment run with no caller names its own team only'):
        resolve_door_scope(control, None, '=team/team-ops')


@pytest.mark.parametrize('rung', ['org', 'public'])
def test_an_org_deployment_with_no_caller_names_no_team_by_id(rung):
    with pytest.raises(ScopeRefused, match='org deployment run with no caller names no team'):
        resolve_door_scope(_control(rung, 'org'), None, '=team/team-dev')


# ==== A person's run with no caller naming a team id =============================

#: Alice's own run with no caller: a listener of her @me deployment (a schedule, a scan alike).
ALICE_RUN = _control('me', 'user', user='alice', team='team-ops', env_team='team-ops')


def test_a_persons_run_with_no_caller_names_a_team_of_theirs_by_id():
    # Failing first: every team id was refused on a person's callerless run, even one of her own teams
    teams = ['team-dev', 'team-ops']
    assert resolve_door_scope(ALICE_RUN, None, '=team/team-dev', person_teams=teams) == _scope('=team/team-dev')
    assert resolve_door_scope(ALICE_RUN, None, '=Team/team-ops', person_teams=teams) == _scope('=team/team-ops')


def test_a_persons_run_with_no_caller_names_no_team_they_are_no_member_of():
    # The pair of the test above: the id is judged against her teams, not taken on trust
    with pytest.raises(ScopeRefused, match="not a member of team 'team-sales'; name one of their teams or use @team"):
        resolve_door_scope(ALICE_RUN, None, '=team/team-sales', person_teams=['team-dev', 'team-ops'])
    # A person who is no active member of the org (an empty list) names no team at all
    with pytest.raises(ScopeRefused, match="not a member of team 'team-dev'"):
        resolve_door_scope(ALICE_RUN, None, '=team/team-dev', person_teams=[])


def test_an_org_admins_run_with_no_caller_names_every_team_of_the_org():
    # An org admin's session lists every team of the org, so her run names any of them
    every = ['team-dev', 'team-ops', 'team-finance']
    assert resolve_door_scope(ALICE_RUN, None, '=team/team-finance', person_teams=every) == _scope('=team/team-finance')


def test_a_persons_run_with_no_caller_whose_teams_were_not_read_names_no_team_id():
    # Not looked up (None) is never read as "no limit": the id is refused, even her home team's
    for word in ('=team/team-ops', '=team/team-dev'):
        with pytest.raises(ScopeRefused, match="the person's teams were not read for this run with no caller"):
            resolve_door_scope(ALICE_RUN, None, word)


def test_a_persons_teams_change_nothing_for_a_deployment_a_caller_or_a_team_name():
    # A team deployment names its own team only and an org deployment none, whatever list is given
    team_run = _control('team', 'team', team='team-dev', env_team='team-dev')
    assert resolve_door_scope(team_run, None, '=team/team-dev', person_teams=['team-ops']) == _scope('=team/team-dev')
    with pytest.raises(ScopeRefused, match='team deployment run with no caller names its own team only'):
        resolve_door_scope(team_run, None, '=team/team-ops', person_teams=['team-ops'])
    with pytest.raises(ScopeRefused, match='org deployment run with no caller names no team'):
        resolve_door_scope(_control('org', 'org'), None, '=team/team-dev', person_teams=['team-dev'])
    # A caller's own session decides for a request with a caller
    with pytest.raises(ScopeRefused, match='not a member'):
        resolve_door_scope(RUNGS['sent'], ALICE, '=team/team-sales', person_teams=['team-sales'])
    # A team NAME on a person's callerless run stays refused
    with pytest.raises(ScopeRefused, match='no caller resolves no team name'):
        resolve_door_scope(ALICE_RUN, None, '@Development', person_teams=['team-dev'])


# ==== The live resolver: the person's teams, read only when the word needs them ===


class _Teams:
    """An account layer whose ``person_teams`` answers a script (a list, or an exception raised), recording calls."""

    def __init__(self, answer):
        self.answer = answer
        self.calls = []

    async def person_teams(self, org_id, user_id):
        self.calls.append((org_id, user_id))
        if isinstance(self.answer, BaseException):
            raise self.answer
        return self.answer


def _rows(*ids):
    """``person_teams`` rows for team ids."""
    return [{'id': tid, 'name': tid, 'permissions': ['task.data']} for tid in ids]


async def test_the_live_resolver_reads_a_persons_teams_for_their_callerless_team_id():
    account = _Teams(_rows('team-dev', 'team-ops'))
    assert await resolve_door_scope_live(ALICE_RUN, None, '=team/team-dev', account=account) == _scope('=team/team-dev')
    assert account.calls == [('org-1', 'alice')]
    # Read again at each call, never remembered
    with pytest.raises(ScopeRefused, match="not a member of team 'team-sales'"):
        await resolve_door_scope_live(ALICE_RUN, None, '=team/team-sales', account=account)
    assert account.calls == [('org-1', 'alice'), ('org-1', 'alice')]


async def test_the_live_resolver_reads_nothing_for_another_word_a_caller_or_a_deployment():
    account = _Teams(_rows('team-dev'))
    for word in (None, '', '@me', '@team', '@org'):
        await resolve_door_scope_live(ALICE_RUN, None, word, account=account)
    with pytest.raises(ScopeRefused, match='no team name'):
        await resolve_door_scope_live(ALICE_RUN, None, '@Development', account=account)
    # With a caller, the caller's session decides
    live = await resolve_door_scope_live(RUNGS['sent'], ALICE, '=team/team-dev', account=account)
    assert live == _scope('=team/team-dev')
    # A team or org deployment's team id is decided without any person
    team_run = _control('team', 'team', team='team-dev', env_team='team-dev')
    assert await resolve_door_scope_live(team_run, None, '=team/team-dev', account=account) == _scope('=team/team-dev')
    with pytest.raises(ScopeRefused, match='names no team'):
        await resolve_door_scope_live(_control('org', 'org'), None, '=team/team-dev', account=account)
    assert account.calls == []


@pytest.mark.parametrize('word', ['=user/alice', '=team/', '=team/a/b', '@spec', '@team/x', 7])
async def test_the_live_resolver_refuses_a_bad_word_before_any_lookup(word):
    account = _Teams(_rows('team-dev'))
    with pytest.raises(ScopeRefused):
        await resolve_door_scope_live(ALICE_RUN, None, word, account=account)
    assert account.calls == []


async def test_the_live_resolver_fails_closed_when_the_account_cannot_answer():
    # An edition with no account check of a person's teams opens nothing, and neither does a failed read
    with pytest.raises(ScopeRefused, match="this server has no account check of a person's teams"):
        await resolve_door_scope_live(ALICE_RUN, None, '=team/team-ops', account=_Teams(NoAccountCheck('none')))
    with pytest.raises(ScopeRefused, match="the person's teams could not be read"):
        await resolve_door_scope_live(ALICE_RUN, None, '=team/team-ops', account=_Teams(RuntimeError('db down')))


async def test_the_live_resolver_asks_the_servers_account_when_given_none(monkeypatch):
    account = _Teams(_rows('team-ops'))
    monkeypatch.setattr(ai.account, 'account', account)
    assert await resolve_door_scope_live(ALICE_RUN, None, '=team/team-ops') == _scope('=team/team-ops')
    assert account.calls == [('org-1', 'alice')]


def test_a_run_with_no_owner_has_no_scope():
    with pytest.raises(ScopeRefused, match='no user'):
        resolve_door_scope(_control('me', 'user', sent=True), None, None)


@pytest.mark.parametrize('word', [None, '@me', '@team', '@org', '=team/team-dev'])
@pytest.mark.parametrize(
    'control',
    [
        _control('me', 'user', user='alice', env_team='team-ops', org=''),
        _control('team', 'team', team='team-dev', env_team='team-dev', org=''),
    ],
    ids=['person', 'team'],
)
async def test_a_run_with_no_caller_whose_control_names_no_org_is_refused_before_any_lookup(control, word):
    # Every word, even one the rung would otherwise resolve ('@team' to its team): an empty org id is no org
    account = _Teams(_rows('team-dev'))
    refusal = 'no org to resolve: the control of this run with no caller names no organization'
    with pytest.raises(ScopeRefused, match=refusal):
        resolve_door_scope(control, None, word, person_teams=['team-dev'])
    with pytest.raises(ScopeRefused, match='no org to resolve'):
        await resolve_door_scope_live(control, None, word, account=account)
    assert account.calls == []


@pytest.mark.parametrize('word', [None, '@me', '@team', '@org', '=team/team-dev'])
async def test_a_persons_run_with_no_caller_that_names_no_person_is_refused_before_any_lookup(word):
    # The team id word above all: the person's teams are never asked for a person of no id
    control = _control('me', 'user', user='', env_team='team-ops')
    account = _Teams(_rows('team-dev'))
    with pytest.raises(ScopeRefused, match="no user to resolve: this person's run with no caller names no person"):
        resolve_door_scope(control, None, word, person_teams=['team-dev'])
    with pytest.raises(ScopeRefused, match='no user to resolve'):
        await resolve_door_scope_live(control, None, word, account=account)
    assert account.calls == []


async def test_a_caller_or_a_named_org_and_person_are_not_refused_by_the_empty_id_check():
    # The pair of the two tests above: the same runs, their ids named, resolve; a caller resolves through the caller
    account = _Teams(_rows('team-dev'))
    named = _control('me', 'user', user='alice', env_team='team-ops')
    assert await resolve_door_scope_live(named, None, '=team/team-dev', account=account) == _scope('=team/team-dev')
    assert await resolve_door_scope_live(named, None, '@team', account=account) == _scope('=team/team-ops')
    assert account.calls == [('org-1', 'alice')]
    no_org = _control('me', 'user', user='alice', env_team='team-ops', org='', caller='alice')
    assert resolve_door_scope(no_org, ALICE, '@me') == _scope('=user/alice')


# ==== The words ==================================================================


@pytest.mark.parametrize(
    'word',
    [
        '=user/alice',
        '=User/alice',
        '=org/org-1',
        '=control/0123456789abcdef0123456789abcdef',
        '=team/team-dev/x',
        '=team/',
        '=team',
        '=team/.',
        '=team/..',
        '=team/@dev',
        '=team\\team-dev',
        '=team//team-dev',
        '=nope/team-dev',
        '@spec',
        '@public',
        '@user',
        '@',
        'team',
        'me',
        '@me/x',
        '@a\\b',
        5,
    ],
)
def test_what_is_no_scope_word_is_refused(word):
    with pytest.raises(ScopeRefused):
        scope_word(word)
    with pytest.raises(ScopeRefused):
        resolve_door_scope(RUNGS['sent'], ALICE, word)


def test_the_words_parse_in_any_case():
    assert scope_word(None) == ('none', '')
    assert scope_word('@TEAM') == ('team', '')
    assert scope_word('@Me') == ('me', '')
    assert scope_word('@ORG') == ('org', '')
    assert scope_word('@Development') == ('named', 'Development')
    # A team id: the kind in any case, the id exactly as written
    assert scope_word('=team/team-dev') == ('team_id', 'team-dev')
    assert scope_word('=Team/team-dev') == ('team_id', 'team-dev')
    assert scope_word('=TEAM/Team-Dev') == ('team_id', 'Team-Dev')


@pytest.mark.parametrize('word', ['=user/alice', '=org/org-1', '=control/0123456789abcdef0123456789abcdef'])
def test_no_identity_but_a_teams_is_a_scope_word(word):
    with pytest.raises(ScopeRefused, match='names an identity no door reaches by id.*=team/<tid>'):
        scope_word(word)


def test_the_refusal_names_every_word():
    with pytest.raises(ScopeRefused, match='@me, @team, @org, @<team name> or =team/<tid>'):
        scope_word('nonsense')


def test_a_path_names_its_scope_word_first():
    assert split_scope_word('@team/reports/x.txt') == ('@team', 'reports/x.txt')
    assert split_scope_word('@team') == ('@team', '')
    assert split_scope_word('reports/@team/x') == ('', 'reports/@team/x')
    assert split_scope_word('') == ('', '')


def test_a_path_names_a_team_id_as_one_word():
    # An '=' word is its kind and its id: two segments, then the path inside the scope
    assert split_scope_word('=team/t1/x') == ('=team/t1', 'x')
    assert split_scope_word('=team/t1/reports/x.txt') == ('=team/t1', 'reports/x.txt')
    assert split_scope_word('=Team/t1/x') == ('=Team/t1', 'x')
    assert split_scope_word('=team/t1') == ('=team/t1', '')
    # With no id there is only the kind, which the word refuses
    assert split_scope_word('=team') == ('=team', '')
    # What it splits off resolves as the word
    word, rest = split_scope_word('=team/team-dev/reports/x.txt')
    assert (resolve_door_scope(RUNGS['sent'], ALICE, word), rest) == (_scope('=team/team-dev'), 'reports/x.txt')
