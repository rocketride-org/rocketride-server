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

"""A session's standing: who it is and what it may do, as one value (R324).

A handler that must not hand one principal's answer to another, yet keeps
working across a token refresh, compares ``session_standing`` from before
its first await with the connection's after its last. A refresh that leaves
the person, their org, their home team and their rights equal is the same
standing; another person, another org, a dropped permission or a narrower
key scope is not.
"""

from types import SimpleNamespace

import pytest

from ai.account.models import AccountInfo
from ai.modules.task.types import SessionChanged, require_standing, session_standing, standing_holds


def _session(**changes):
    """user-1 in org-1, admin of team-1, on an unscoped key; ``changes`` replace fields."""
    fields = {
        'auth': 'rr_first_token',
        'userId': 'user-1',
        'devTeam': 'team-1',
        'teamOrder': ['team-1', 'team-2'],
        'organization': {
            'id': 'org-1',
            'name': 'Acme',
            'permissions': ['org.view'],
            'teams': [
                {'id': 'team-1', 'name': 'Builders', 'permissions': ['team.admin', 'task.control']},
                {'id': 'team-2', 'name': 'Research', 'permissions': ['task.monitor']},
            ],
        },
        'sysPermissions': [],
        'endpoints': None,
    }
    fields.update(changes)
    return AccountInfo(**fields)


def _with_org(**changes):
    """The default session with ``changes`` to its organization."""
    return _session(organization={**_session().organization, **changes})


def test_a_refresh_with_the_same_rights_is_the_same_standing():
    # A new token, a new display name, the teams listed in another order: the same principal
    refreshed = _session(
        auth='rr_refreshed_token',
        displayName='Ada',
        organization={**_session().organization, 'teams': list(reversed(_session().organization['teams']))},
    )
    assert session_standing(refreshed) == session_standing(_session())


@pytest.mark.parametrize(
    'changed',
    [
        _session(userId='user-2'),
        _with_org(id='org-2'),
        _session(devTeam='team-2'),
        _session(teamOrder=['team-2', 'team-1']),
        _with_org(permissions=[]),
        _with_org(
            teams=[
                {'id': 'team-1', 'name': 'Builders', 'permissions': ['task.control']},
                {'id': 'team-2', 'name': 'Research', 'permissions': ['task.monitor']},
            ]
        ),
        _with_org(teams=[{'id': 'team-1', 'name': 'Builders', 'permissions': ['team.admin', 'task.control']}]),
        _session(sysPermissions=['sys.admin']),
        _session(endpoints=['acme.docBrain.*']),
    ],
    ids=[
        'another person',
        'another org',
        'another home team',
        'another team order',
        'an org permission dropped',
        'a team permission dropped',
        'a team left',
        'a platform permission changed',
        'the key scoped',
    ],
)
def test_another_person_org_team_or_fewer_rights_is_another_standing(changed):
    assert session_standing(changed) != session_standing(_session())


def test_no_session_has_no_standing_and_an_object_org_reads_as_a_dict_does():
    assert session_standing(None) == ()
    as_object = SimpleNamespace(**{**vars(_session()), 'organization': SimpleNamespace(**_session().organization)})
    assert session_standing(as_object) == session_standing(_session())


def test_require_standing_refuses_only_another_principal():
    conn = SimpleNamespace(_account_info=_session())
    standing = session_standing(conn._account_info)

    conn._account_info = _session(auth='rr_refreshed_token')
    require_standing(conn, standing, 'changed')

    conn._account_info = None
    with pytest.raises(SessionChanged, match='changed'):
        require_standing(conn, standing, 'changed')


def test_a_replacement_in_progress_holds_no_standing_until_it_completes():
    # A replacing auth sets _session_transition and keeps the old _account_info until its handles
    # are closed: a handler resuming in that window must not act on the ending session's standing
    conn = SimpleNamespace(_account_info=_session(), _session_transition=False)
    standing = session_standing(conn._account_info)
    assert standing_holds(conn, standing)

    conn._session_transition = True
    assert not standing_holds(conn, standing)
    with pytest.raises(SessionChanged, match='changed'):
        require_standing(conn, standing, 'changed')

    # The switch completes as a refresh of the same person with the same rights: it holds again
    conn._account_info = _session(auth='rr_refreshed_token')
    conn._session_transition = False
    assert standing_holds(conn, standing)
    require_standing(conn, standing, 'changed')


def test_a_replacement_in_progress_is_judged_by_its_named_successor():
    # R324: once a replacing auth names its successor (_replaced_by, before its first await), the
    # successor decides: a re-auth by the same person with the same rights keeps the answer, and a
    # different principal is refused, although the old _account_info is still installed
    conn = SimpleNamespace(_account_info=_session(), _session_transition=True)
    standing = session_standing(conn._account_info)

    conn._replaced_by = session_standing(_session(auth='rr_refreshed_token'))
    assert standing_holds(conn, standing)
    require_standing(conn, standing, 'changed')

    conn._replaced_by = session_standing(_session(userId='user-2'))
    assert not standing_holds(conn, standing)
    with pytest.raises(SessionChanged, match='changed'):
        require_standing(conn, standing, 'changed')


def test_a_connection_without_the_transition_flag_compares_the_standing_alone():
    conn = SimpleNamespace(_account_info=_session())
    standing = session_standing(conn._account_info)
    assert standing_holds(conn, standing)
    conn._account_info = _session(userId='user-2')
    assert not standing_holds(conn, standing)
