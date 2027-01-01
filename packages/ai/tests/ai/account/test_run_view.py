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
``run_view``: THE one rule of who sees a run.

The caller sees their own run (and the owner their run with no caller); an
org admin sees every run of their org, members' personal runs included, sent
or published, and nothing of another org; the team view (``team.admin`` or ``task.monitor`` on
the run's team) sees that team's runs and never a member's personal run;
nobody else sees anything. sys.admin and internal see every run.
"""

from types import SimpleNamespace

from ai.account.models import RUN_VIEW_ORG, RUN_VIEW_OWN, RUN_VIEW_TEAM, AccountInfo, run_view

# =============================================================================
# HELPERS
# =============================================================================


def _person(user_id='user-a', *, teams=None, org='org-1', org_admin=False, sys_permissions=()):
    """A person of ``org`` holding the given permissions on each team (``{team_id: [permissions]}``)."""
    teams = {'team-1': ['task.data']} if teams is None else teams
    return AccountInfo(
        auth='rr_key',
        userId=user_id,
        sysPermissions=list(sys_permissions),
        organization={
            'id': org,
            'name': '',
            'permissions': ['org.admin'] if org_admin else [],
            'teams': [{'id': team, 'name': team, 'permissions': perms} for team, perms in teams.items()],
            'developerId': 'acme',
        },
    )


def _run(*, owner_kind='team', caller='user-a', team='team-1', org='org-1', owner=None, sent=None):
    """
    A run as run_view reads it: owner kind and id, where its pipeline came from, caller, ledger team and paying org.

    ``sent`` is a pipeline the caller sent (no deployment); by default a user-owned run is one and any other
    serves a publication. Every run is stamped with its org, a personal one included.
    """
    owner_id = owner or {'team': team, 'org': org, 'user': caller}[owner_kind]
    sent = owner_kind == 'user' if sent is None else sent
    return SimpleNamespace(
        owner_kind=owner_kind,
        owner_id=owner_id,
        deployment=None if sent else SimpleNamespace(team_id=f'={owner_kind}/{owner_id}'),
        caller_id=caller,
        teamId=team if owner_kind != 'org' else '',
        orgId=org,
    )


# =============================================================================
# OWN
# =============================================================================


def test_the_caller_sees_their_own_run():
    """A run that runs for the person is theirs, on every rung: an org run's caller included."""
    for kind in ('user', 'team', 'org'):
        assert run_view(_person('user-a'), _run(owner_kind=kind, caller='user-a')) == RUN_VIEW_OWN


def test_the_owner_sees_their_run_with_no_caller():
    """Their dev run or their unattended @me run: no caller, owned by them."""
    assert run_view(_person('user-a'), _run(owner_kind='user', caller='', owner='user-a')) == RUN_VIEW_OWN
    # A team's run with no caller is no one's own
    assert run_view(_person('user-a'), _run(owner_kind='team', caller='')) is None


def test_a_key_pinned_to_a_team_never_sees_its_owners_run_on_another():
    """The pin holds on the views that go by who the person is; their own sent and @me runs stay theirs."""
    pinned = _person('user-a').model_copy(update={'credentialTeamId': 'team-1'})
    assert run_view(pinned, _run(caller='user-a', team='team-1')) == RUN_VIEW_OWN
    assert run_view(pinned, _run(caller='user-a', team='team-2')) is None
    assert run_view(pinned, _run(owner_kind='user', caller='user-a', team='team-2')) == RUN_VIEW_OWN
    assert 'credentialTeamId' not in pinned.to_connect_result()


# =============================================================================
# TEAM
# =============================================================================


def test_team_admin_sees_the_teams_runs():
    """team.admin on the run's team is the team view."""
    admin = _person('user-z', teams={'team-1': ['team.admin']})
    assert run_view(admin, _run(caller='user-a')) == RUN_VIEW_TEAM
    assert run_view(admin, _run(caller='')) == RUN_VIEW_TEAM


def test_task_monitor_sees_the_teams_runs_and_no_other_teams():
    """task.monitor on team T is the team view of T alone."""
    watcher = _person('user-z', teams={'team-1': ['task.monitor'], 'team-2': ['task.data']})
    assert run_view(watcher, _run(caller='user-a', team='team-1')) == RUN_VIEW_TEAM
    assert run_view(watcher, _run(caller='user-a', team='team-2')) is None


def test_the_team_view_never_sees_a_members_personal_run():
    """A personal run belongs to the person, whatever team it was billed to."""
    admin = _person('user-z', teams={'team-1': ['team.admin', 'task.monitor']})
    assert run_view(admin, _run(owner_kind='user', caller='user-a', team='team-1')) is None
    assert run_view(admin, _run(owner_kind='user', caller='', owner='user-a', team='team-1')) is None


def test_a_plain_member_sees_no_one_elses_run():
    """A member without team.admin or task.monitor sees another caller's run of their team not at all."""
    member = _person('user-b', teams={'team-1': ['task.data', 'task.control']})
    assert run_view(member, _run(caller='user-a')) is None
    assert run_view(member, _run(owner_kind='org', caller='user-a')) is None


# =============================================================================
# ORG
# =============================================================================


def test_an_org_admin_sees_the_orgs_runs_a_members_sent_and_me_runs_included():
    """org.admin sees team, org and members' runs of their active org: a member's sent run as their @me run."""
    admin = _person('user-z', teams={}, org_admin=True)
    assert run_view(admin, _run(owner_kind='team', caller='user-a')) == RUN_VIEW_ORG
    assert run_view(admin, _run(owner_kind='org', caller='user-a', org='org-1')) == RUN_VIEW_ORG
    assert run_view(admin, _run(owner_kind='user', caller='user-a', sent=False)) == RUN_VIEW_ORG
    assert run_view(admin, _run(owner_kind='user', caller='', owner='user-a', sent=False)) == RUN_VIEW_ORG
    assert run_view(admin, _run(owner_kind='user', caller='user-a', sent=True)) == RUN_VIEW_ORG
    assert run_view(admin, _run(owner_kind='user', caller='', owner='user-a', sent=True)) == RUN_VIEW_ORG


def test_an_org_admin_of_another_org_sees_nothing():
    """An org admin never sees a run of another org, personal or not."""
    admin = _person('user-z', teams={}, org='org-2', org_admin=True)
    for kind in ('user', 'team', 'org'):
        assert run_view(admin, _run(owner_kind=kind, caller='user-a', org='org-1')) is None


def test_own_comes_before_org():
    """An org admin's own run is their own (the log reader serves an own view their own tree)."""
    admin = _person('user-a', org_admin=True)
    assert run_view(admin, _run(owner_kind='team', caller='user-a')) == RUN_VIEW_OWN


def test_sys_admin_and_internal_see_every_run():
    """The platform's operators keep full access, as the org view."""
    for perm in ('sys.admin', 'internal'):
        operator = _person('ops', teams={}, org='org-9', sys_permissions=(perm,))
        for kind in ('user', 'team', 'org'):
            assert run_view(operator, _run(owner_kind=kind, caller='user-a')) == RUN_VIEW_ORG


def test_no_session_sees_nothing():
    """None in, None out."""
    assert run_view(None, _run()) is None
