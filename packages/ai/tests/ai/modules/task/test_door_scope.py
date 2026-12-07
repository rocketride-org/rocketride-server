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

from ai.account.models import AccountInfo
from ai.modules.task.door_scope import DoorScope, ScopeRefused, resolve_door_scope, scope_word, split_scope_word
from ai.modules.task.task_control import TaskControl

# ==== Who calls ==================================================================


def _account(user, org, teams, order=(), endpoints=None):
    """A caller's account: its org, its teams as ``(id, name)``, its stored team order, a key's endpoints."""
    return AccountInfo(
        userId=user,
        organization={
            'id': org,
            'name': org,
            'permissions': [],
            'teams': [{'id': tid, 'name': name, 'permissions': ['task.data']} for tid, name in teams],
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


def _control(rung, owner_kind, *, user='', team='', org='org-1', env_team='', caller=''):
    """A control as the server records one: its rung, its owner (by kind) and its environment's team layer."""
    return TaskControl(
        rung=rung,
        owner_kind=owner_kind,
        userId=user,
        teamId=team,
        orgId=org,
        env_team=env_team,
        caller_id=caller,
        run_kind='dev' if rung == 'spec' else 'deploy',
    )


#: Controls of org-1's publication of one pipe, on each of the five rungs, as a caller reaches them.
RUNGS = {
    'spec': _control('spec', 'user', user='alice', team='team-ops', env_team='team-ops', caller='alice'),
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
    assert resolve_door_scope(RUNGS['spec'], loner, None) == _scope('=user/dan', '')
    with pytest.raises(ScopeRefused, match='no default team'):
        resolve_door_scope(RUNGS['spec'], loner, '@team')
    with pytest.raises(ScopeRefused, match='belongs to no organization'):
        resolve_door_scope(RUNGS['spec'], loner, '@org')


def test_a_caller_with_no_user_id_has_no_own_scope():
    with pytest.raises(ScopeRefused, match='no user'):
        resolve_door_scope(RUNGS['spec'], AccountInfo(userId=''), None)


# ==== A run with no caller =======================================================


def test_a_persons_run_with_no_caller_is_that_persons():
    # A scan on a Play (@spec) and a listener of an @me deployment (the billing stamp is its team layer)
    for control in (
        _control('spec', 'user', user='alice', team='team-ops', env_team='team-ops', caller='alice'),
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
        _control('spec', 'user', user='alice', env_team='team-ops', caller='alice'),
        _control('team', 'team', team='team-dev'),
        _control('org', 'org'),
    ],
)
def test_a_run_with_no_caller_resolves_no_team_name(control):
    with pytest.raises(ScopeRefused, match='no caller resolves no team name'):
        resolve_door_scope(control, None, '@Development')


def test_a_run_with_no_owner_has_no_scope():
    with pytest.raises(ScopeRefused, match='no user'):
        resolve_door_scope(_control('spec', 'user'), None, None)


# ==== The words ==================================================================


@pytest.mark.parametrize(
    'word',
    [
        '=team/team-dev',
        '=user/alice',
        '=org/org-1',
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
        resolve_door_scope(RUNGS['spec'], ALICE, word)


def test_the_words_parse_in_any_case():
    assert scope_word(None) == ('none', '')
    assert scope_word('@TEAM') == ('team', '')
    assert scope_word('@Me') == ('me', '')
    assert scope_word('@ORG') == ('org', '')
    assert scope_word('@Development') == ('named', 'Development')


def test_a_path_names_its_scope_word_first():
    assert split_scope_word('@team/reports/x.txt') == ('@team', 'reports/x.txt')
    assert split_scope_word('@team') == ('@team', '')
    assert split_scope_word('=team/t1/x') == ('=team', 't1/x')
    assert split_scope_word('reports/@team/x') == ('', 'reports/@team/x')
    assert split_scope_word('') == ('', '')
