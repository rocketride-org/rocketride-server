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

"""
Unit tests for ai.egress.doors.authorize: the account's live decision on a door's resolved scope.

A fake account implements the SaaS rule (``decide_door_target``): a live team
member is allowed, a narrowed credential that is no member is denied
``<kind>_not_team_member``, and a live org admin with no credential limits is
allowed. The engine, the control and the caller are plain records.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from ai.account.base import DbDecision
from ai.egress.doors.authorize import LIMITS_UNREADABLE, DoorTargetRefused, audit_door, authorize_door
from ai.egress.doors.backend import DoorRefusal
from ai.modules.task.door_scope import DoorScope

# ==== The account and the binding ================================================

#: The credential limits of a delegated OAuth token, as the SaaS account reads them.
DELEGATED = {'kind': 'delegated_oauth', 'drop_team_admin': True}

#: Every door the SaaS decision knows once both halves exist.
ALL_DOORS = ('database', 'vector', 'graph', 'state', 'files')


class _Account:
    """The SaaS decision on a door target, every call kept."""

    def __init__(self, members=None, admins=(), limits=None, doors=ALL_DOORS, limits_fail=False, audit_fail=False):
        """
        Record the live facts.

        Args:
            members: ``{user: team ids}``, the live team memberships.
            admins: The live org admins.
            limits: ``{user: credential limits}``.
            doors: The doors the decision knows; any other is ``invalid_door``.
            limits_fail: The credential limits cannot be read.
            audit_fail: The audit hook raises.
        """
        self.members = members or {}
        self.admins = set(admins)
        self.limits = limits or {}
        self.doors = doors
        self.limits_fail = limits_fail
        self.audit_fail = audit_fail
        self.calls = []
        self.audits = []

    async def credential_limits(self, info, *, deploy):
        self.calls.append(('credential_limits', info.userId, deploy))
        if self.limits_fail:
            raise ConnectionError('the credential store is down')
        return dict(self.limits.get(info.userId, {}))

    async def authorize_door_target(self, target):
        self.calls.append(('authorize_door_target', dict(target)))
        if target['door'] not in self.doors:
            return DbDecision(False, 'invalid_door', True)
        if target['how'] != 'named_team':
            return DbDecision(True, target['how'])
        actor, limits = target['actor_user_id'], target['limits']
        if target['id'] in self.members.get(actor, ()):
            return DbDecision(True, 'named_team_member', True)
        if limits:
            return DbDecision(False, f'{limits["kind"]}_not_team_member', True)
        if actor in self.admins:
            return DbDecision(True, 'named_team_org_admin', True)
        return DbDecision(False, 'not_team_member', True)

    async def audit(self, user_id, source, reason, request_data=None, response_data=None, org_id=None):
        if self.audit_fail:
            raise RuntimeError('the audit table is gone')
        self.audits.append(
            {'user': user_id, 'source': source, 'reason': reason, 'request': request_data, 'why': response_data}
        )


class _Task:
    """The engine of the binding: whether it came from the deploy dispatch."""

    def __init__(self, dispatch=False):
        self.dispatch = dispatch

    def binding_is_dispatch(self, correlation_id):
        return self.dispatch


#: A person's control (Dave's Play), a team deployment's, and Alice's own run with no caller.
DAVE_PLAY = SimpleNamespace(owner_type='user', owner_id='dave', control_id='ctl-dave', key='=control/d', rung='spec')
TEAM_RUN = SimpleNamespace(owner_type='team', owner_id='team-dev', control_id='ctl-team', key='=control/t', rung='team')
ALICE_RUN = SimpleNamespace(owner_type='user', owner_id='alice', control_id='ctl-alice', key='=control/a', rung='me')

DAVE = SimpleNamespace(userId='dave')
ERIN = SimpleNamespace(userId='erin')

DEV = DoorScope('org-1', '=team/team-dev')
OPS = DoorScope('org-1', '=team/team-ops')
ORG = DoorScope('org-1', '=org/org-1')


async def _decide(account, control, caller, scope, word, door, task=None, **options):
    """The shared decision on one request."""
    return await authorize_door(account, task or _Task(), 'c1', control, caller, scope, word, door, **options)


# ==== A named team ===============================================================


@pytest.mark.parametrize('door', ['state', 'files', 'database'])
@pytest.mark.parametrize('word', ['@Development', '=team/team-dev'])
async def test_a_delegated_token_naming_a_team_it_is_not_a_member_of_is_refused_and_audited(door, word):
    account = _Account(members={'dave': {'team-ops'}}, limits={'dave': DELEGATED})
    with pytest.raises(DoorTargetRefused) as refused:
        await _decide(account, DAVE_PLAY, DAVE, DEV, word, door)
    assert refused.value.code == 'delegated_oauth_not_team_member'
    assert str(refused.value) == (
        f'the {door} door may not reach the team database of this scope (delegated_oauth_not_team_member)'
    )
    # A DoorRefusal, so the doors service raises it as it is
    assert isinstance(refused.value, DoorRefusal)
    target = account.calls[1][1]
    assert (target['how'], target['actor_user_id'], target['door'], target['limits']) == (
        'named_team',
        'dave',
        door,
        DELEGATED,
    )
    assert [(a['reason'], a['request']['door'], a['request']['id']) for a in account.audits] == [
        ('door_denied', door, 'team-dev')
    ]


@pytest.mark.parametrize('door', ['state', 'files'])
async def test_a_member_and_an_unnarrowed_org_admin_are_allowed_and_audited(door):
    # The pair of the test above: the same token reaches its own team, an org admin signed in herself any team
    account = _Account(members={'dave': {'team-ops'}}, admins=['erin'], limits={'dave': DELEGATED})
    target = await _decide(account, DAVE_PLAY, DAVE, OPS, '@Ops', door)
    assert (target['how'], target['id'], target['door']) == ('named_team', 'team-ops', door)
    await _decide(account, DAVE_PLAY, ERIN, DEV, '=team/team-dev', door)
    assert [(a['reason'], a['user'], a['request']['id'], a['why']) for a in account.audits] == [
        ('door_named_team', 'dave', 'team-ops', {'reason': 'named_team_member'}),
        ('door_named_team', 'erin', 'team-dev', {'reason': 'named_team_org_admin'}),
    ]


async def test_the_caller_credential_limits_are_read_with_the_bindings_dispatch():
    account = _Account(members={'dave': {'team-ops'}})
    await _decide(account, DAVE_PLAY, DAVE, OPS, '@Ops', 'state', task=_Task(dispatch=True))
    await _decide(account, DAVE_PLAY, DAVE, OPS, '@Ops', 'state', task=_Task(dispatch=False))
    assert [call for call in account.calls if call[0] == 'credential_limits'] == [
        ('credential_limits', 'dave', True),
        ('credential_limits', 'dave', False),
    ]


async def test_unreadable_credential_limits_refuse_before_any_decision():
    account = _Account(members={'dave': {'team-ops'}}, limits_fail=True)
    with pytest.raises(DoorTargetRefused) as refused:
        await _decide(account, DAVE_PLAY, DAVE, OPS, '@Ops', 'files')
    assert refused.value.code == LIMITS_UNREADABLE
    assert str(refused.value) == "the files door: the caller's credential limits could not be read"
    assert [call[0] for call in account.calls] == ['credential_limits']
    # The pair: readable limits reach the decision
    account.limits_fail = False
    await _decide(account, DAVE_PLAY, DAVE, OPS, '@Ops', 'files')
    assert [call[0] for call in account.calls][-2:] == ['credential_limits', 'authorize_door_target']


async def test_an_account_that_does_not_know_the_door_refuses_with_its_code():
    # A SaaS half older than the state and files doors: invalid_door, which node_doors words for the node
    account = _Account(members={'dave': {'team-ops'}}, doors=('database', 'vector', 'graph'))
    with pytest.raises(DoorTargetRefused) as refused:
        await _decide(account, DAVE_PLAY, DAVE, OPS, '@Ops', 'state')
    assert refused.value.code == 'invalid_door'
    # The pair: the database door is known
    assert (await _decide(account, DAVE_PLAY, DAVE, OPS, '@Ops', 'database'))['how'] == 'named_team'


async def test_a_persons_callerless_run_naming_a_team_id_is_decided_as_the_person():
    account = _Account(members={'alice': {'team-dev'}})
    target = await _decide(account, ALICE_RUN, None, DEV, '=team/team-dev', 'state')
    assert (target['how'], target['actor_user_id'], target['limits']) == ('named_team', 'alice', {})
    assert [call[0] for call in account.calls] == ['authorize_door_target']
    # The pair: a person no longer a member is refused by the decision
    account.members = {}
    with pytest.raises(DoorTargetRefused, match=r'\(not_team_member\)'):
        await _decide(account, ALICE_RUN, None, DEV, '=team/team-dev', 'state')


# ==== Every target ===============================================================


@pytest.mark.parametrize(
    ('word', 'scope', 'how'),
    [('@me', DoorScope('org-1', '=user/dave'), 'own'), ('@team', OPS, 'default_team'), ('@org', ORG, 'org')],
)
async def test_every_target_is_decided_and_only_a_named_teams_allow_is_audited(word, scope, how):
    # Every word the caller names is decided by the account (the database doors ask for all, self.state and
    # self.files for all but the unscoped door and @me); an allow that is not a named team is not audited
    account = _Account()
    target = await _decide(account, DAVE_PLAY, DAVE, scope, word, 'database')
    assert target['how'] == how
    assert [call[0] for call in account.calls] == ['credential_limits', 'authorize_door_target']
    assert account.audits == []


async def test_a_team_deployments_own_team_id_is_decided_as_the_deployment():
    # A team deployment naming its own id reaches it as the deployment, decided, not audited as a named team
    account = _Account(members={'alice': {'team-dev'}})
    target = await _decide(account, TEAM_RUN, None, DEV, '=team/team-dev', 'state')
    assert target['how'] == 'deployment' and [call[0] for call in account.calls] == ['authorize_door_target']
    assert account.audits == []


# ==== The allow's audit, once a window ===========================================


@pytest.fixture
def clock(monkeypatch):
    """The allow window's clock, moved by hand: ``clock.now`` seconds."""
    from ai.egress.doors import authorize

    state = SimpleNamespace(now=1000.0)
    monkeypatch.setattr(authorize, '_clock', lambda: state.now)
    return state


async def test_a_loop_of_allows_on_one_team_is_decided_every_time_and_audited_once(clock):
    # M5 (failing first: every allow wrote an audit row, so a loop of 100 state requests wrote 100)
    account = _Account(members={'dave': {'team-ops'}})
    for _ in range(100):
        await _decide(account, DAVE_PLAY, DAVE, OPS, '@Ops', 'state')
        clock.now += 0.5
    # The decision stays per request, on live facts
    assert [call[0] for call in account.calls].count('authorize_door_target') == 100
    assert [(a['reason'], a['request']['id']) for a in account.audits] == [('door_named_team', 'team-ops')]
    # The pair: another door, another team and another binding are each their own first allow
    account.members['dave'].add('team-dev')
    await _decide(account, DAVE_PLAY, DAVE, OPS, '@Ops', 'files')
    await _decide(account, DAVE_PLAY, DAVE, DEV, '@Development', 'state')
    await authorize_door(account, _Task(), 'c2', DAVE_PLAY, DAVE, OPS, '@Ops', 'state')
    assert [(a['request']['door'], a['request']['id']) for a in account.audits] == [
        ('state', 'team-ops'),
        ('files', 'team-ops'),
        ('state', 'team-dev'),
        ('state', 'team-ops'),
    ]


async def test_every_denial_is_audited(clock):
    account = _Account(members={'dave': {'team-ops'}}, limits={'dave': DELEGATED})
    for _ in range(5):
        with pytest.raises(DoorTargetRefused):
            await _decide(account, DAVE_PLAY, DAVE, DEV, '@Development', 'state')
    assert [a['reason'] for a in account.audits] == ['door_denied'] * 5


async def test_an_allow_is_audited_again_after_the_window(clock):
    from ai.egress.doors.authorize import AUDIT_ALLOW_SECONDS

    account = _Account(members={'dave': {'team-ops'}})
    await _decide(account, DAVE_PLAY, DAVE, OPS, '@Ops', 'state')
    clock.now += AUDIT_ALLOW_SECONDS - 1
    await _decide(account, DAVE_PLAY, DAVE, OPS, '@Ops', 'state')
    assert len(account.audits) == 1
    # The window is the first allow's: past it the next allow writes a row and starts a new window
    clock.now += 1
    await _decide(account, DAVE_PLAY, DAVE, OPS, '@Ops', 'state')
    await _decide(account, DAVE_PLAY, DAVE, OPS, '@Ops', 'state')
    assert len(account.audits) == 2


async def test_the_allow_memory_is_bounded_and_drops_its_oldest(clock, monkeypatch):
    from ai.egress.doors import authorize

    monkeypatch.setattr(authorize, 'AUDIT_ALLOW_MAX', 2)
    account = _Account(members={'dave': {'team-ops'}})
    for cid in ('c1', 'c2', 'c3'):
        await authorize_door(account, _Task(), cid, DAVE_PLAY, DAVE, OPS, '@Ops', 'state')
    assert len(account.audits) == 3
    # c1 was dropped for c3, so its next allow is audited again; c3, still remembered, is not
    await authorize_door(account, _Task(), 'c3', DAVE_PLAY, DAVE, OPS, '@Ops', 'state')
    await authorize_door(account, _Task(), 'c1', DAVE_PLAY, DAVE, OPS, '@Ops', 'state')
    assert len(account.audits) == 4


# ==== The audit ==================================================================


async def test_a_named_team_allow_whose_audit_cannot_be_written_is_refused_until_one_is():
    # Status, on Doors Audit's report: an allow on another team's data that cannot be audited is refused (fail
    # closed), in words; its window is forgotten, so every next request tries the audit again and is refused until
    # one is written; then the allow stands and the window starts
    from ai.egress.doors.authorize import AUDIT_UNAVAILABLE

    account = _Account(members={'dave': {'team-ops'}}, audit_fail=True)
    for _ in range(2):
        with pytest.raises(DoorTargetRefused) as refused:
            await _decide(account, DAVE_PLAY, DAVE, OPS, '@Ops', 'state')
        assert refused.value.code == AUDIT_UNAVAILABLE and 'could not be recorded' in str(refused.value)
    account.audit_fail = False
    target = await _decide(account, DAVE_PLAY, DAVE, OPS, '@Ops', 'state')
    assert target['how'] == 'named_team' and len(account.audits) == 1


class _SlowAudit(_Account):
    """An audit store that holds every write until ``release`` is set, then fails or takes it."""

    def __init__(self, **facts):
        super().__init__(**facts)
        self.release = asyncio.Event()
        self.started = 0

    async def audit(self, *args, **kwargs):
        self.started += 1
        await self.release.wait()
        await super().audit(*args, **kwargs)


async def _racing(account, count=2):
    """``count`` requests of one binding on one named team, all in flight before the first audit returns."""
    tasks = [asyncio.ensure_future(_decide(account, DAVE_PLAY, DAVE, OPS, '@Ops', 'state')) for _ in range(count)]
    for _ in range(5):
        await asyncio.sleep(0)
    account.release.set()
    return await asyncio.gather(*tasks, return_exceptions=True)


async def test_concurrent_named_team_requests_are_all_refused_while_the_audit_store_fails(clock):
    # Status's review 327i M3 (failing first: the key was remembered before the write was awaited, so the second
    # request saw it and was allowed with no row while the first's write failed)
    from ai.egress.doors.authorize import AUDIT_UNAVAILABLE

    account = _SlowAudit(members={'dave': {'team-ops'}}, audit_fail=True)
    results = await _racing(account, 3)
    assert all(isinstance(r, DoorTargetRefused) and r.code == AUDIT_UNAVAILABLE for r in results), results
    assert account.audits == []
    # Nothing was remembered: the next request writes again, and is refused again
    account.release.clear()
    results = await _racing(account, 1)
    assert isinstance(results[0], DoorTargetRefused)


async def test_concurrent_named_team_requests_wait_on_one_write_and_stand_on_its_row(clock):
    # The pair: a write that succeeds lets every racer through on one row
    account = _SlowAudit(members={'dave': {'team-ops'}})
    results = await _racing(account, 3)
    assert all(isinstance(r, dict) and r['how'] == 'named_team' for r in results), results
    assert account.started == 1 and len(account.audits) == 1


async def test_a_denials_audit_failure_is_still_a_denial_and_the_callers_own_scope_needs_no_audit():
    # The pair: a failing audit never turns a denial into anything else, and a scope that writes no allow row
    # (the caller's own) is not refused for the audit's sake
    account = _Account(members={'dave': {'team-dev'}}, audit_fail=True)
    with pytest.raises(DoorTargetRefused) as refused:
        await _decide(account, DAVE_PLAY, DAVE, OPS, '@Ops', 'state')
    assert refused.value.code != 'audit_unavailable'
    target = await _decide(account, DAVE_PLAY, DAVE, DoorScope('org-1', '=user/dave'), '@me', 'database')
    assert target['how'] == 'own'


async def test_the_audit_entry_carries_ids_and_words_only():
    account = _Account()
    target = {
        'org_id': 'org-1',
        'kind': 'team',
        'id': 'team-dev',
        'how': 'named_team',
        'actor_user_id': '',
        'door': 'files',
        'control_id': 'ctl-1',
        'rung': '@spec',
        'limits': DELEGATED,
        'owner_kind': 'user',
        'owner_id': 'alice',
    }
    await audit_door(account, 'door_denied', target, 'not_team_member')
    assert account.audits == [
        {
            'user': None,
            'source': 'doors',
            'reason': 'door_denied',
            'request': {
                'door': 'files',
                'kind': 'team',
                'id': 'team-dev',
                'how': 'named_team',
                'control_id': 'ctl-1',
                'rung': '@spec',
            },
            'why': {'reason': 'not_team_member'},
        }
    ]
