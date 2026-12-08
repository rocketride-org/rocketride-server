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
The server side of ``self.state`` / ``self.files`` (plan 5.7): the scope is decided here.

Every request carries only the binding (``correlationId``), the door's scope
word and the node's own key or path. These tests drive the registered channel
commands through the real channel dispatch with an engine double whose
``binding_control`` and ``binding_caller`` name the binding's control and
caller, and ``TaskEngine``'s own binding records.
"""

import asyncio
import re
import shutil
import tempfile
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

import ai.account
from ai.account.base import DbDecision
from ai.account.models import AccountInfo
from ai.account.state_store import MemoryStateStore, install_state_store, state_key
from ai.account.store import Store
from ai.account.store_providers.filesystem import FilesystemStore
from ai.account.store_providers.memory import MemoryStore
from ai.common.door_scope_words import SCOPE_PATTERN, SCOPE_WORD
from ai.constants import CONST_STATE_MAX_KEYS_PER_SCOPE, CONST_STATE_MAX_TTL_SECONDS
from ai.modules.task import node_doors, task_channel
from ai.modules.task.door_scope import ScopeRefused, scope_word
from ai.modules.task.task_channel import ChannelStreams, handle
from ai.modules.task.task_control import TaskControl
from ai.modules.task.task_engine import TaskEngine
from ai.modules.task.types import TaskError
from rocketlib.doors import DoorError, NodeFiles, setNodeChannel

# ==== Who calls, through what ====================================================


def _account(user, org, teams, order=()):
    """A caller's account: its org and its teams as ``(id, name)``, its default team first when ``order`` names it."""
    return AccountInfo(
        userId=user,
        organization={
            'id': org,
            'name': org,
            'permissions': [],
            'teams': [{'id': tid, 'name': name, 'permissions': ['task.data']} for tid, name in teams],
        },
        teamOrder=list(order),
    )


#: Alice of org-1, in Development and Ops; Ops is her default team.
ALICE = _account('alice', 'org-1', [('team-dev', 'Development'), ('team-ops', 'Ops')], order=['team-ops'])

#: Carol of org-1, in Development only (her default team).
CAROL = _account('carol', 'org-1', [('team-dev', 'Development')])

#: Bob of org-2.
BOB = _account('bob', 'org-2', [('team-sales', 'Sales')])


def _control(**overrides):
    """A control as the server records one; each its own key, as the registry mints one per control."""
    fields = {
        'key': '=control/' + uuid.uuid4().hex,
        'address': 'acme.monitor.webhook',
        'project_id': 'monitor',
        'rung': 'spec',
        'owner_kind': 'user',
        'userId': 'alice',
        'teamId': 'team-ops',
        'orgId': 'org-1',
        'env_team': 'team-ops',
        'caller_id': 'alice',
        'ttl': 0,
    }
    fields.update(overrides)
    return TaskControl(**fields)


#: Alice's Play of one pipeline, and of another.
PLAY = _control()
OTHER_PIPE = _control(address='acme.digest.webhook', project_id='digest')

#: Org-1's Development team publication, as a caller reaches it (one control per caller), and as a
#: team deployment's listener runs it (no caller).
TEAM_PUB = _control(rung='team', owner_kind='team', teamId='team-dev', run_kind='deploy')
TEAM_RUN = _control(rung='team', owner_kind='team', teamId='team-dev', userId='', caller_id='', env_team='team-dev')

#: Org-1's org deployment run with no caller.
ORG_RUN = _control(rung='org', owner_kind='org', teamId='', userId='', caller_id='', env_team='')


class _Engine:
    """The engine a request came from: its id, its streams, and the server's record of its bindings."""

    def __init__(self, bindings, engine_id=7, self_driven=None):
        """
        Record the bindings.

        Args:
            bindings: ``{correlationId: (control, caller)}``; ``''`` is engine-level work.
            engine_id: This launch's id.
            self_driven: Whether the engine drives itself (a listener, a scan); by default, whether
                ``bindings`` names engine-level work.
        """
        self.engine_id = engine_id
        self.id = f'task-{engine_id}'
        self.streams = ChannelStreams()
        self._bindings = bindings
        self.self_driven = ('' in bindings) if self_driven is None else self_driven

    def binding_control(self, correlation_id):
        """The binding's control, or None."""
        return self._bindings.get(correlation_id or '', (None, None))[0]

    def binding_caller(self, correlation_id):
        """The binding's caller, or None."""
        return self._bindings.get(correlation_id or '', (None, None))[1]

    def binding_is_dispatch(self, correlation_id):
        """No binding of this double came from the deploy dispatch."""
        return False


class _Client:
    @staticmethod
    def build_response(message, body=None):
        return {'success': True, 'body': body or {}}

    @staticmethod
    def build_error(message, text):
        return {'success': False, 'message': text}


async def _ask(engine, command, data=None, **arguments):
    """One channel request; returns (body, data) or raises with the refusal."""
    if data is not None:
        arguments['data'] = data
    response = await handle(
        engine, _Client(), engine.streams, {'command': command, 'arguments': arguments}, startup_open=False
    )
    if not response['success']:
        raise RuntimeError(response['message'])
    return response['body'], (response.get('arguments') or {}).get('data')


@pytest.fixture
def state():
    store = MemoryStateStore()
    install_state_store(store)
    yield store
    install_state_store(None)


@pytest.fixture
def files(monkeypatch):
    """The server's file store over a throwaway directory; ``files.disk`` is that directory."""
    root = tempfile.mkdtemp()
    store = Store(FilesystemStore(f'filesystem://{root}'))
    store.disk = Path(root)
    monkeypatch.setattr(Store, 'instance', classmethod(lambda cls: store))
    yield store
    shutil.rmtree(root, ignore_errors=True)


def _on_disk(files):
    """Every file under the store's directory, as store paths."""
    return sorted(p.relative_to(files.disk).as_posix() for p in files.disk.rglob('*') if p.is_file())


def _key(owner, key, org='org-1'):
    """The physical key of a node's key in a scope."""
    return state_key(org, owner, key)


# ==== state.*: whose key =========================================================


async def test_the_key_is_the_callers_scope_and_the_nodes_key_never_the_requests(state):
    engine = _Engine({'c1': (PLAY, ALICE)})
    # Identity fields, a node id and an address smuggled into the request change nothing
    await _ask(
        engine,
        'state.put',
        correlationId='c1',
        key='anomaly_detector.cpu',
        value=[1, 2],
        userId='bob',
        orgId='org-2',
        nodeId='anomaly_detector_7',
        address='acme.other.webhook',
    )
    assert await state.get(_key('=user/alice', 'anomaly_detector.cpu')) == '[1,2]'
    assert list(state._values) == [_key('=user/alice', 'anomaly_detector.cpu')]


async def test_two_nodes_and_two_pipelines_of_one_caller_share_a_key(state):
    # No address and no node id in the key: Alice's two pipelines name one value
    engine = _Engine({'c1': (PLAY, ALICE), 'c2': (OTHER_PIPE, ALICE)})
    await _ask(engine, 'state.put', correlationId='c1', nodeId='mem_1', key='memory_persistent.sessions', value=['a'])
    body, _ = await _ask(engine, 'state.get', correlationId='c2', nodeId='mem_5', key='memory_persistent.sessions')
    assert body == {'found': True, 'value': ['a']}
    assert (await _ask(engine, 'state.incr', correlationId='c1', key='x.n'))[0] == {'value': 1}
    assert (await _ask(engine, 'state.incr', correlationId='c2', key='x.n'))[0] == {'value': 2}


async def test_two_callers_of_one_team_publication_never_share_an_unscoped_key(state):
    # The publication is the team's, but a request's unscoped key is its caller's
    engine = _Engine({'c1': (TEAM_PUB, ALICE), 'c2': (TEAM_PUB, CAROL)})
    await _ask(engine, 'state.put', correlationId='c1', key='p.k', value='alice')
    await _ask(engine, 'state.put', correlationId='c2', key='p.k', value='carol')
    assert (await _ask(engine, 'state.get', correlationId='c1', key='p.k'))[0]['value'] == 'alice'
    assert (await _ask(engine, 'state.get', correlationId='c2', key='p.k'))[0]['value'] == 'carol'
    # Nothing lands in the team's own pool unless a node names it
    assert await state.get(_key('=team/team-dev', 'p.k')) is None


async def test_a_named_team_is_shared_by_its_members(state):
    engine = _Engine({'c1': (TEAM_PUB, ALICE), 'c2': (TEAM_PUB, CAROL), 'c3': (PLAY, BOB)})
    await _ask(engine, 'state.put', correlationId='c1', scope='@Development', key='p.k', value='shared')
    assert (await _ask(engine, 'state.get', correlationId='c2', scope='@Development', key='p.k'))[0] == {
        'found': True,
        'value': 'shared',
    }
    # Carol's default team is Development, Alice's is Ops
    assert (await _ask(engine, 'state.get', correlationId='c2', scope='@team', key='p.k'))[0]['found'] is True
    assert (await _ask(engine, 'state.get', correlationId='c1', scope='@team', key='p.k'))[0]['found'] is False
    # Another org's caller names no team of org-1
    with pytest.raises(RuntimeError, match='state.get: @Development: .*not a member'):
        await _ask(engine, 'state.get', correlationId='c3', scope='@Development', key='p.k')


async def test_each_scope_word_reaches_its_pool(state):
    engine = _Engine({'c1': (PLAY, ALICE)})
    for word, owner in (
        ('@me', '=user/alice'),
        ('@team', '=team/team-ops'),
        ('@org', '=org/org-1'),
        ('=team/team-dev', '=team/team-dev'),
    ):
        await _ask(engine, 'state.put', correlationId='c1', scope=word, key='w.k', value=word)
        assert await state.get(_key(owner, 'w.k')) == f'"{word}"'
    for word in ('=team/team-sales', '=user/alice', '@spec', '@public', 'team', '@Sales'):
        with pytest.raises(RuntimeError, match='state.put: '):
            await _ask(engine, 'state.put', correlationId='c1', scope=word, key='w.k', value=1)


async def test_engine_level_work_reaches_its_rung(state):
    # A team deployment's listener and an org deployment's scan: no caller, the rung's pool
    team = _Engine({'': (TEAM_RUN, None)})
    org = _Engine({'': (ORG_RUN, None)})
    await _ask(team, 'state.put', key='t.k', value='team')
    await _ask(org, 'state.put', key='t.k', value='org')
    assert await state.get(_key('=team/team-dev', 't.k')) == '"team"'
    assert await state.get(_key('=org/org-1', 't.k')) == '"org"'
    with pytest.raises(RuntimeError, match='state.get: @me: a team deployment run with no caller has no user'):
        await _ask(team, 'state.get', scope='@me', key='t.k')
    with pytest.raises(RuntimeError, match='state.get: @team: an org deployment run with no caller has no team'):
        await _ask(org, 'state.get', scope='@team', key='t.k')


class _PersonTeams:
    """The server's account, as far as the doors ask it: a person's teams by id, and each (org, person) asked."""

    def __init__(self, *team_ids):
        self.team_ids = team_ids
        self.calls = []
        self.targets = []

    async def person_teams(self, org_id, user_id):
        self.calls.append((org_id, user_id))
        return [{'id': tid, 'name': tid, 'permissions': ['task.data']} for tid in self.team_ids]

    async def authorize_door_target(self, target):
        """The live decision on a named team: the person is a member of every team listed."""
        self.targets.append(dict(target))
        return DbDecision(target['id'] in self.team_ids, 'named_team_member')

    async def audit(self, *args, **kwargs):
        """The audit hook: nothing kept here."""


#: Alice's own run with no caller: a listener of her @me deployment.
ALICE_RUN = _control(rung='me', caller_id='')


@pytest.fixture
def alice_teams(monkeypatch):
    """The server's account answers Alice's teams in org-1: Development and Ops."""
    account = _PersonTeams('team-dev', 'team-ops')
    monkeypatch.setattr(ai.account, 'account', account)
    return account


async def test_a_persons_callerless_run_reaches_a_team_of_theirs_by_id_in_state(state, alice_teams):
    # Failing first: every team id was refused on a person's run with no caller
    engine = _Engine({'': (ALICE_RUN, None)})
    await _ask(engine, 'state.put', scope='=team/team-dev', key='p.k', value=1)
    assert await state.get(_key('=team/team-dev', 'p.k')) == '1'
    assert alice_teams.calls == [('org-1', 'alice')]


async def test_a_persons_callerless_run_reaches_no_team_they_are_no_member_of_in_state(state, alice_teams):
    # The pair of the test above: her teams are read and the id judged against them
    engine = _Engine({'': (ALICE_RUN, None)})
    with pytest.raises(RuntimeError, match="state.put: =team/team-sales: .*not a member of team 'team-sales'"):
        await _ask(engine, 'state.put', scope='=team/team-sales', key='p.k', value=1)
    assert list(state._values) == [] and alice_teams.calls == [('org-1', 'alice')]


async def test_a_persons_callerless_run_reaches_a_team_of_theirs_by_id_in_files(files, alice_teams):
    engine = _Engine({'': (ALICE_RUN, None)})
    await _ask(engine, 'fs_put_json', path='=team/team-ops/scan.json', value=[1])
    await _ask(engine, 'fs_put_json', scope='=team/team-dev', path='scan.json', value=[2])
    assert _on_disk(files) == [
        'teams/team-dev/files/.node-storage/scan.json',
        'teams/team-ops/files/.node-storage/scan.json',
    ]


async def test_a_handle_of_a_door_bound_to_a_team_id_is_let_go_when_the_persons_teams_cannot_be_read(
    files, alice_teams, monkeypatch
):
    # (Failing first: fs_discard and fs_close read the person's teams again, so with the account unreadable they were
    # refused before reaching the handle, and the write handle kept its path's lock until the engine ended)
    engine = _Engine({'': (ALICE_RUN, None)}, engine_id=19)
    write = (await _ask(engine, 'fs_open', scope='=team/team-ops', path='scan.json', mode='w'))[0]['handle']
    read_path = 'other.json'
    await _ask(engine, 'fs_put_json', scope='=team/team-ops', path=read_path, value=1)
    read = (await _ask(engine, 'fs_open', scope='=team/team-ops', path=read_path, mode='r'))[0]['handle']

    async def unreadable(org_id, user_id):
        raise ConnectionError('the account is down')

    monkeypatch.setattr(alice_teams, 'person_teams', unreadable)
    # A path command still reads the teams live, and is refused
    with pytest.raises(RuntimeError, match="fs_open: =team/team-ops: the person's teams could not be read"):
        await _ask(engine, 'fs_open', scope='=team/team-ops', path='scan.json', mode='w')
    # The releases read nothing: the write is discarded, its lock gone, and the read handle closes
    assert (await _ask(engine, 'fs_discard', scope='=team/team-ops', handle=write))[0] == {}
    assert (await _ask(engine, 'fs_close', scope='=team/team-ops', handle=read, mode='r'))[0] == {}
    assert not files._shared_handles and not files._shared_write_locks
    assert _on_disk(files) == ['teams/team-ops/files/.node-storage/other.json']
    # Its word is still checked as a word
    with pytest.raises(RuntimeError, match='fs_discard: .*is not a scope word'):
        await _ask(engine, 'fs_discard', scope='nonsense', handle=write)
    await node_doors.release_engine(engine)


async def test_a_write_handle_of_a_door_bound_to_a_team_id_commits_when_the_persons_teams_cannot_be_read(
    files, alice_teams, monkeypatch
):
    # The pair of the test above for the commit: a close of a write handle reads no teams either, so the bytes
    # written before the account went unreadable reach the file and the path's lock is let go
    engine = _Engine({'': (ALICE_RUN, None)}, engine_id=19)
    write = (await _ask(engine, 'fs_open', scope='=team/team-ops', path='scan.json', mode='w'))[0]['handle']
    await _ask(engine, 'fs_write', b'written', handle=write, scope='=team/team-ops')

    async def unreadable(org_id, user_id):
        raise ConnectionError('the account is down')

    monkeypatch.setattr(alice_teams, 'person_teams', unreadable)
    # A write on the handle still reads the teams live, and is refused
    with pytest.raises(RuntimeError, match="fs_write: =team/team-ops: the person's teams could not be read"):
        await _ask(engine, 'fs_write', b' more', handle=write, scope='=team/team-ops')
    # The close reads nothing: the write commits with the bytes written before
    assert (await _ask(engine, 'fs_close', scope='=team/team-ops', handle=write, mode='w'))[0] == {}
    assert not files._shared_handles and not files._shared_write_locks
    assert _on_disk(files) == ['teams/team-ops/files/.node-storage/scan.json']
    assert (files.disk / 'teams/team-ops/files/.node-storage/scan.json').read_bytes() == b'written'
    await node_doors.release_engine(engine)


async def test_a_persons_callerless_run_reaches_no_team_they_are_no_member_of_in_files(files, alice_teams):
    engine = _Engine({'': (ALICE_RUN, None)})
    with pytest.raises(RuntimeError, match="fs_put_json: =team/team-sales: .*not a member of team 'team-sales'"):
        await _ask(engine, 'fs_put_json', path='=team/team-sales/scan.json', value=[1])
    with pytest.raises(RuntimeError, match="fs_put_json: =team/team-sales: .*not a member of team 'team-sales'"):
        await _ask(engine, 'fs_put_json', scope='=team/team-sales', path='scan.json', value=[1])
    assert _on_disk(files) == []


# ==== A named team: the account's live decision ==================================


#: Dave of org-1 through a delegated OAuth token: the token lists every team of the org (without team.admin),
#: but Dave is a live member of Ops only, his default team.
DAVE = _account('dave', 'org-1', [('team-dev', 'Development'), ('team-ops', 'Ops')], order=['team-ops'])
DAVE_PLAY = _control(userId='dave', caller_id='dave')

#: Erin, an org admin of org-1 signed in herself: her session lists every team; she is a member of none.
ERIN = _account('erin', 'org-1', [('team-dev', 'Development'), ('team-ops', 'Ops')])
ERIN_PLAY = _control(userId='erin', caller_id='erin')

#: The credential limits of a delegated OAuth token, as the SaaS account reads them.
DELEGATED = {'kind': 'delegated_oauth', 'drop_team_admin': True}

#: Every door the SaaS decision knows once both halves exist.
ALL_DOORS = ('database', 'vector', 'graph', 'state', 'files')


class _SaasRule:
    """The SaaS account's door decision (``decide_door_target``), as far as these doors ask it; every call kept."""

    def __init__(self, members, admins=(), limits=None, doors=ALL_DOORS, listed=None):
        """
        Record the live facts.

        Args:
            members: ``{user: team ids}``, the live team memberships.
            admins: The live org admins.
            limits: ``{user: credential limits}``; ``{}`` for a user not named.
            doors: The doors the decision knows; any other is ``invalid_door``.
            listed: ``{user: team ids}`` a person's session lists, when not their memberships.
        """
        self.members = members
        self.admins = set(admins)
        self.limits = limits or {}
        self.doors = doors
        self.listed = listed or {}
        # Users whose org membership is gone while their session still lists it: every target refused
        self.gone = set()
        self.calls = []
        self.audits = []

    async def credential_limits(self, info, *, deploy):
        self.calls.append(('credential_limits', info.userId, deploy))
        return dict(self.limits.get(info.userId, {}))

    async def person_teams(self, org_id, user_id):
        self.calls.append(('person_teams', user_id))
        teams = self.listed.get(user_id, self.members.get(user_id, ()))
        return [{'id': tid, 'name': tid, 'permissions': ['task.data']} for tid in sorted(teams)]

    async def authorize_door_target(self, target):
        """A live member is allowed; a narrowed credential is no more; a live org admin with no limits is."""
        self.calls.append(('authorize_door_target', dict(target)))
        if target['door'] not in self.doors:
            return DbDecision(False, 'invalid_door', True)
        if target['actor_user_id'] in self.gone:
            return DbDecision(False, 'not_org_member', True)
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
        self.audits.append((reason, request_data['door'], request_data['id'], user_id))


@pytest.fixture
def saas(monkeypatch):
    """The server's account is the SaaS decision: Dave a member of Ops through a delegated token, Erin an org admin."""
    rule = _SaasRule(
        {'dave': {'team-ops'}, 'alice': {'team-dev', 'team-ops'}}, admins=['erin'], limits={'dave': DELEGATED}
    )
    monkeypatch.setattr(ai.account, 'account', rule)
    return rule


@pytest.mark.parametrize('word', ['@Development', '=team/team-dev'])
async def test_a_delegated_token_names_no_team_it_is_not_a_member_of_on_state_or_files(state, files, saas, word):
    # Failing first: the session's list of every team let the token read and write Development
    engine = _Engine({'c1': (DAVE_PLAY, DAVE)})
    with pytest.raises(RuntimeError) as refused:
        await _ask(engine, 'state.put', correlationId='c1', scope=word, key='p.k', value=1)
    assert str(refused.value) == (
        f'state.put: {word}: this binding may not reach that team on self.state (delegated_oauth_not_team_member)'
    )
    with pytest.raises(RuntimeError, match=r'state.get: .*on self.state \(delegated_oauth_not_team_member\)'):
        await _ask(engine, 'state.get', correlationId='c1', scope=word, key='p.k')
    for arguments in ({'scope': word, 'path': 'x.json'}, {'path': f'{word}/x.json'}):
        with pytest.raises(RuntimeError) as refused:
            await _ask(engine, 'fs_put_json', correlationId='c1', value=1, **arguments)
        assert str(refused.value) == (
            f'fs_put_json: {word}: this binding may not reach that team on self.files (delegated_oauth_not_team_member)'
        )
    assert list(state._values) == [] and _on_disk(files) == []
    # The credential's own limits were read, and every denial audited with its door
    limits = [call for call in saas.calls if call[0] == 'credential_limits']
    assert limits and all(call == ('credential_limits', 'dave', False) for call in limits)
    assert saas.audits == [
        ('door_denied', 'state', 'team-dev', 'dave'),
        ('door_denied', 'state', 'team-dev', 'dave'),
        ('door_denied', 'files', 'team-dev', 'dave'),
        ('door_denied', 'files', 'team-dev', 'dave'),
    ]


async def test_a_member_and_an_org_admin_name_a_team_and_the_allow_is_audited(state, files, saas):
    # The pair of the test above: the same token reaches the team it is a live member of, and an org admin
    # whose credential is not narrowed reaches a team she is no member of
    engine = _Engine({'c1': (DAVE_PLAY, DAVE), 'c2': (ERIN_PLAY, ERIN)})
    await _ask(engine, 'state.put', correlationId='c1', scope='@Ops', key='p.k', value='dave')
    await _ask(engine, 'fs_put_json', correlationId='c1', path='=team/team-ops/x.json', value=1)
    await _ask(engine, 'state.put', correlationId='c2', scope='@Development', key='p.k', value='erin')
    assert await state.get(_key('=team/team-ops', 'p.k')) == '"dave"'
    assert await state.get(_key('=team/team-dev', 'p.k')) == '"erin"'
    assert _on_disk(files) == ['teams/team-ops/files/.node-storage/x.json']
    assert saas.audits == [
        ('door_named_team', 'state', 'team-ops', 'dave'),
        ('door_named_team', 'files', 'team-ops', 'dave'),
        ('door_named_team', 'state', 'team-dev', 'erin'),
    ]


async def test_the_unscoped_door_and_at_me_ask_the_account_nothing(state, files, saas):
    # The caller's own scopes stay as cheap as before: no account call, no audit
    engine = _Engine({'c1': (DAVE_PLAY, DAVE)})
    for word in (None, '@me'):
        arguments = {} if word is None else {'scope': word}
        await _ask(engine, 'state.put', correlationId='c1', key='p.k', value=1, **arguments)
        await _ask(engine, 'state.get', correlationId='c1', key='p.k', **arguments)
        await _ask(engine, 'fs_put_json', correlationId='c1', path='x.json', value=1, **arguments)
    await _ask(engine, 'fs_put_json', correlationId='c1', path='@me/y.json', value=1)
    assert saas.calls == [] and saas.audits == []
    # The pair: the same caller naming a team asks the account
    await _ask(engine, 'state.get', correlationId='c1', scope='@Ops', key='p.k')
    assert [call[0] for call in saas.calls] == ['credential_limits', 'authorize_door_target']


@pytest.mark.parametrize(('word', 'how', 'noun'), [('@team', 'default_team', 'team'), ('@org', 'org', 'org')])
async def test_at_team_and_at_org_are_decided_live_on_state_and_files(state, files, saas, word, how, noun):
    # Decided live (failing first: @team and @org asked the account nothing, so a session that outlived its membership
    # still reached the team's and the org's state and files, unaudited), as the database door decides every word
    engine = _Engine({'c1': (DAVE_PLAY, DAVE)})
    await _ask(engine, 'state.put', correlationId='c1', scope=word, key='p.k', value=1)
    await _ask(engine, 'fs_put_json', correlationId='c1', path=f'{word}/x.json', value=1)
    decided = [call[1] for call in saas.calls if call[0] == 'authorize_door_target']
    assert [(t['how'], t['door'], t['actor_user_id']) for t in decided] == [
        (how, 'state', 'dave'),
        (how, 'files', 'dave'),
    ]
    # An allow that is not a named team is not audited
    assert saas.audits == []
    # The pair: the membership is gone while the session lists it; every request and open is refused and audited
    saas.gone.add('dave')
    with pytest.raises(RuntimeError) as refused:
        await _ask(engine, 'state.get', correlationId='c1', scope=word, key='p.k')
    assert (
        str(refused.value)
        == f'state.get: {word}: this binding may not reach that {noun} on self.state (not_org_member)'
    )
    with pytest.raises(RuntimeError) as refused:
        await _ask(engine, 'fs_open', correlationId='c1', path='x.json', scope=word, mode='r')
    assert (
        str(refused.value) == f'fs_open: {word}: this binding may not reach that {noun} on self.files (not_org_member)'
    )
    assert [(reason, door) for reason, door, _, _ in saas.audits] == [
        ('door_denied', 'state'),
        ('door_denied', 'files'),
    ]


async def test_a_loop_of_named_team_requests_is_decided_each_time_and_its_allow_audited_once(state, saas):
    # Two account calls per request stay (live facts), the allow's audit row is written once a window
    engine = _Engine({'c1': (DAVE_PLAY, DAVE)})
    for index in range(100):
        await _ask(engine, 'state.put', correlationId='c1', scope='@Ops', key='p.k', value=index)
    assert [call[0] for call in saas.calls].count('authorize_door_target') == 100
    assert saas.audits == [('door_named_team', 'state', 'team-ops', 'dave')]


async def test_a_named_teams_file_is_decided_at_its_open_and_its_handle_streams_with_no_account_call(
    state, files, saas
):
    # The decision is the open's (fs_open names the path); fs_write, fs_read and fs_close work on the handle that
    # open was decided for, owned by (engine, control): asked again, every chunk would cost two account calls
    engine = _Engine({'c1': (DAVE_PLAY, DAVE)})
    handle = (await _ask(engine, 'fs_open', correlationId='c1', path='@Ops/doc.bin', mode='w'))[0]['handle']
    opened = len(saas.calls)
    assert [call[0] for call in saas.calls] == ['credential_limits', 'authorize_door_target']
    for _ in range(3):
        await _ask(engine, 'fs_write', b'abc', correlationId='c1', handle=handle, scope='@Ops')
    await _ask(engine, 'fs_close', correlationId='c1', handle=handle, mode='w', scope='@Ops')
    assert len(saas.calls) == opened
    # The pair: the next open is decided again
    await _ask(engine, 'fs_open', correlationId='c1', path='@Ops/doc.bin', mode='r')
    assert len(saas.calls) == opened + 2


@pytest.mark.parametrize(('command', 'surface'), [('state.put', 'self.state'), ('fs_put_json', 'self.files')])
async def test_an_account_that_does_not_know_the_door_refuses_a_named_team_in_plain_words(
    state, files, saas, command, surface
):
    # A SaaS half older than the state and files doors answers invalid_door: refused in words, never allowed
    # on the session's list alone
    engine = _Engine({'c1': (DAVE_PLAY, DAVE)})
    arguments = {'key': 'p.k'} if command == 'state.put' else {'path': 'x.json'}
    saas.doors = ('database', 'vector', 'graph')
    with pytest.raises(RuntimeError) as refused:
        await _ask(engine, command, correlationId='c1', scope='@Ops', value=1, **arguments)
    assert str(refused.value) == (
        f'{command}: @Ops: naming another team on {surface} is not available on this server yet; use your own scope'
    )
    # @team is decided by the account too, so it is refused in the same words; the caller's own scope is served
    with pytest.raises(RuntimeError) as refused:
        await _ask(engine, command, correlationId='c1', scope='@team', value=1, **arguments)
    assert str(refused.value) == (
        f'{command}: @team: @team on {surface} is not available on this server yet; use your own scope'
    )
    assert list(state._values) == [] and _on_disk(files) == []
    await _ask(engine, command, correlationId='c1', scope='@me', value=1, **arguments)
    # The pair: once the account knows the door, the member is allowed
    saas.doors = ALL_DOORS
    await _ask(engine, command, correlationId='c1', scope='@Ops', value=1, **arguments)


async def test_a_persons_callerless_run_naming_a_team_id_is_decided_as_the_person(state, saas):
    # A person's own run with no caller (a schedule, a listener): the person acts, with no credential limits
    engine = _Engine({'': (ALICE_RUN, None)})
    await _ask(engine, 'state.put', scope='=team/team-dev', key='p.k', value=1)
    decided = [call[1] for call in saas.calls if call[0] == 'authorize_door_target']
    assert [(t['how'], t['actor_user_id'], t['door'], t['id'], t['limits']) for t in decided] == [
        ('named_team', 'alice', 'state', 'team-dev', {})
    ]
    assert 'credential_limits' not in [call[0] for call in saas.calls]
    assert saas.audits == [('door_named_team', 'state', 'team-dev', 'alice')]
    # The pair: a team her session still lists but whose live membership is gone is refused by the decision
    saas.listed = {'alice': {'team-dev', 'team-ops'}}
    saas.members['alice'] = {'team-ops'}
    with pytest.raises(RuntimeError) as refused:
        await _ask(engine, 'state.get', scope='=team/team-dev', key='p.k')
    assert str(refused.value) == (
        'state.get: =team/team-dev: this binding may not reach that team on self.state (not_team_member)'
    )


async def test_a_caller_from_another_org_reaches_their_own_org(state):
    engine = _Engine({'c1': (_control(rung='public', owner_kind='org', userId='', caller_id='bob'), BOB)})
    await _ask(engine, 'state.put', correlationId='c1', key='p.k', value=1)
    await _ask(engine, 'state.put', correlationId='c1', scope='@org', key='p.k', value=2)
    assert await state.get(_key('=user/bob', 'p.k', org='org-2')) == '1'
    assert await state.get(_key('=org/org-2', 'p.k', org='org-2')) == '2'


async def test_an_unowned_binding_is_refused(state):
    engine = _Engine({'c1': (PLAY, ALICE)})
    with pytest.raises(RuntimeError, match='belongs to no control'):
        await _ask(engine, 'state.get', correlationId='c2', key='k')
    # A self-driven engine whose engine-level work has no one holder to name
    engine = _Engine({'c1': (PLAY, ALICE)}, self_driven=True)
    with pytest.raises(RuntimeError, match='belongs to no control'):
        await _ask(engine, 'state.get', key='k')


@pytest.mark.parametrize('cid', [None, '', 0])
async def test_engine_level_work_on_an_engine_that_does_not_drive_itself_is_refused(state, files, cid):
    # R7 review A2 in self.state and self.files (failing first; on the v3 tip too): on a private engine one
    # control holds, binding_control('') names that control and binding_caller('') is None, so a request with
    # no correlationId reached the holder's scope with no caller, through its rung. test_engine_level_work_
    # reaches_its_rung is the pair: a self-driven engine's engine-level work is served
    engine = _Engine({'': (PLAY, None), 'c1': (PLAY, ALICE)}, self_driven=False)
    arguments = {} if cid is None else {'correlationId': cid}
    for command, extra in (
        ('state.put', {'key': 'k', 'value': 1}),
        ('state.get', {'key': 'k'}),
        ('fs_put_json', {'path': 'x.json', 'value': 1}),
        ('fs_open', {'path': 'x.txt', 'mode': 'w'}),
    ):
        with pytest.raises(RuntimeError, match=f'{command}: this request names no binding'):
            await _ask(engine, command, **arguments, **extra)
    assert list(state._values) == [] and _on_disk(files) == []
    # The same engine serves its bindings
    await _ask(engine, 'state.put', correlationId='c1', key='k', value=1)
    assert await state.get(_key('=user/alice', 'k')) == '1'


async def test_get_delete_incr_and_absent_values(state):
    engine = _Engine({'c1': (PLAY, ALICE)})
    assert (await _ask(engine, 'state.get', correlationId='c1', key='k'))[0] == {'found': False}
    await _ask(engine, 'state.put', correlationId='c1', key='k', value=None)
    assert (await _ask(engine, 'state.get', correlationId='c1', key='k'))[0] == {'found': True, 'value': None}
    assert (await _ask(engine, 'state.delete', correlationId='c1', key='k'))[0] == {'deleted': True}
    assert (await _ask(engine, 'state.incr', correlationId='c1', key='n', amount=3))[0] == {'value': 3}
    with pytest.raises(RuntimeError, match='amount is an integer'):
        await _ask(engine, 'state.incr', correlationId='c1', key='n', amount=1.5)


# ==== state.*: expiry ============================================================


@pytest.fixture
def writes(state, monkeypatch):
    """The (ttl, max_keys) of every put and incr that reaches the store."""
    seen = []
    real_put, real_incr = state.put, state.incr

    async def put(scope, key, text, ttl, max_keys, token=None):
        seen.append((ttl, max_keys))
        await real_put(scope, key, text, ttl, max_keys, token)

    async def incr(scope, key, amount, ttl, max_keys, token=None):
        seen.append((ttl, max_keys))
        return await real_incr(scope, key, amount, ttl, max_keys, token)

    monkeypatch.setattr(state, 'put', put)
    monkeypatch.setattr(state, 'incr', incr)
    return seen


async def test_the_ttl_defaults_to_the_controls_idle_policy(writes):
    engine = _Engine({'c1': (_control(ttl=900), ALICE)})
    await _ask(engine, 'state.put', correlationId='c1', key='k', value=1)
    await _ask(engine, 'state.put', correlationId='c1', key='k', value=1, ttl=5)
    await _ask(engine, 'state.incr', correlationId='c1', key='n')
    assert [ttl for ttl, _ in writes] == [900.0, 5.0, 900.0]
    with pytest.raises(RuntimeError, match='ttl'):
        await _ask(engine, 'state.put', correlationId='c1', key='k', value=1, ttl=-1)


@pytest.mark.parametrize('policy', [0, None])
async def test_a_control_with_no_idle_policy_gives_the_longest_ttl(writes, policy):
    engine = _Engine({'c1': (_control(ttl=policy), ALICE)})
    await _ask(engine, 'state.put', correlationId='c1', key='k', value=1)
    await _ask(engine, 'state.incr', correlationId='c1', key='n')
    assert [ttl for ttl, _ in writes] == [float(CONST_STATE_MAX_TTL_SECONDS)] * 2


async def test_an_idle_policy_above_the_longest_ttl_is_capped(writes):
    engine = _Engine({'c1': (_control(ttl=CONST_STATE_MAX_TTL_SECONDS * 4), ALICE)})
    await _ask(engine, 'state.put', correlationId='c1', key='k', value=1)
    await _ask(engine, 'state.incr', correlationId='c1', key='n')
    assert [ttl for ttl, _ in writes] == [float(CONST_STATE_MAX_TTL_SECONDS)] * 2


async def test_a_node_ttl_above_the_longest_is_refused(writes):
    assert CONST_STATE_MAX_TTL_SECONDS == 7 * 24 * 3600
    engine = _Engine({'c1': (_control(ttl=900), ALICE)})
    longest = CONST_STATE_MAX_TTL_SECONDS
    await _ask(engine, 'state.put', correlationId='c1', key='k', value=1, ttl=longest)
    for command, extra in (('state.put', {'value': 1}), ('state.incr', {})):
        for ttl in (longest + 1, 0, True, 'soon'):
            with pytest.raises(RuntimeError, match=f'{command}: ttl is a number of seconds'):
                await _ask(engine, command, correlationId='c1', key='k', ttl=ttl, **extra)
    assert writes == [(float(longest), CONST_STATE_MAX_KEYS_PER_SCOPE)]


async def test_every_stored_value_has_an_expiry(state):
    # Whatever the control's policy and whether or not the node names a ttl
    for index, policy in enumerate((0, 900, CONST_STATE_MAX_TTL_SECONDS * 4)):
        engine = _Engine({'c1': (_control(ttl=policy), ALICE)})
        await _ask(engine, 'state.put', correlationId='c1', key=f'k{index}', value=1)
        await _ask(engine, 'state.incr', correlationId='c1', key=f'n{index}')
    now = time.monotonic()
    assert len(state._values) == 6
    assert all(now < deadline <= now + CONST_STATE_MAX_TTL_SECONDS for _, deadline, _ in state._values.values())


# ==== state.*: one pool per scope ================================================


async def test_a_scope_holds_sixty_four_keys_and_the_refusal_names_what_fills_it(state, writes):
    assert CONST_STATE_MAX_KEYS_PER_SCOPE == 64
    engine = _Engine({'c1': (PLAY, ALICE), 'c2': (OTHER_PIPE, ALICE), 'c3': (PLAY, CAROL)})
    # Two pipelines of one caller fill one pool between them
    for index in range(50):
        await _ask(engine, 'state.put', correlationId='c1', key=f'anomaly_detector.s{index}', value=index)
    for index in range(14):
        await _ask(engine, 'state.put', correlationId='c2', key=f'memory_persistent.s{index}', value=index)
    assert {max_keys for _, max_keys in writes} == {64}
    for command, extra in (('state.put', {'value': 1}), ('state.incr', {})):
        with pytest.raises(RuntimeError) as refused:
            await _ask(engine, command, correlationId='c2', key='tool_gcs.last_download', **extra)
        assert f'{command}: this scope keeps at most 64 state keys' in str(refused.value)
        assert '"anomaly_detector" (50), "memory_persistent" (14)' in str(refused.value)

    # A key the scope holds is still written; nothing was evicted
    await _ask(engine, 'state.put', correlationId='c2', key='anomaly_detector.s0', value='again')
    assert (await _ask(engine, 'state.get', correlationId='c1', key='anomaly_detector.s0'))[0]['value'] == 'again'

    # Another caller and the caller's team have pools of their own
    await _ask(engine, 'state.put', correlationId='c3', key='tool_gcs.last_download', value=1)
    await _ask(engine, 'state.put', correlationId='c1', scope='@team', key='tool_gcs.last_download', value=1)

    # A deleted key frees its slot
    await _ask(engine, 'state.delete', correlationId='c1', key='anomaly_detector.s5')
    assert (await _ask(engine, 'state.incr', correlationId='c2', key='tool_gcs.n'))[0] == {'value': 1}


async def test_values_are_capped_and_keys_validated(state):
    engine = _Engine({'c1': (PLAY, ALICE)})
    with pytest.raises(RuntimeError, match='at most'):
        await _ask(engine, 'state.put', correlationId='c1', key='k', value='x' * (1024 * 1024))
    with pytest.raises(RuntimeError, match='non-empty string'):
        await _ask(engine, 'state.get', correlationId='c1', key='')


async def test_a_lock_is_one_per_key_of_a_scope_never_waits_and_only_its_token_releases_it(state):
    # Two pipelines of Alice contend for one key; Carol's same key is her own
    engine = _Engine({'c1': (PLAY, ALICE), 'c2': (OTHER_PIPE, ALICE), 'c3': (PLAY, CAROL)})
    first = (await _ask(engine, 'state.lock', correlationId='c1', key='k'))[0]
    assert first['acquired'] and first['token']
    assert (await _ask(engine, 'state.lock', correlationId='c2', key='k'))[0] == {'acquired': False, 'token': None}
    assert (await _ask(engine, 'state.lock', correlationId='c3', key='k'))[0]['acquired'] is True
    # A scoped lock is the scope's key's: Alice's @team and her own are two locks
    assert (await _ask(engine, 'state.lock', correlationId='c2', scope='@team', key='k'))[0]['acquired'] is True
    assert (await _ask(engine, 'state.unlock', correlationId='c2', key='k', token='guess'))[0] == {'released': False}
    assert (await _ask(engine, 'state.unlock', correlationId='c1', key='k', token=first['token']))[0] == {
        'released': True
    }
    assert (await _ask(engine, 'state.lock', correlationId='c2', key='k'))[0]['acquired'] is True


async def test_a_write_naming_a_lost_lease_is_refused(state):
    engine = _Engine({'c1': (PLAY, ALICE), 'c2': (OTHER_PIPE, ALICE)})
    first = (await _ask(engine, 'state.lock', correlationId='c1', key='k'))[0]
    await _ask(engine, 'state.put', correlationId='c1', key='k', value=1, token=first['token'])
    await _ask(engine, 'state.unlock', correlationId='c1', key='k', token=first['token'])
    second = (await _ask(engine, 'state.lock', correlationId='c2', key='k'))[0]
    await _ask(engine, 'state.put', correlationId='c2', key='k', value=2, token=second['token'])
    with pytest.raises(RuntimeError, match='lock on this key was lost'):
        await _ask(engine, 'state.put', correlationId='c1', key='k', value=9, token=first['token'])
    with pytest.raises(RuntimeError, match='token is the string'):
        await _ask(engine, 'state.incr', correlationId='c1', key='k', token=7)
    assert (await _ask(engine, 'state.get', correlationId='c2', key='k'))[0] == {'found': True, 'value': 2}


# ==== fs_*: the root =============================================================


async def _write(engine, cid, path, data=b'x', **extra):
    """Write a whole file through the handle protocol."""
    handle_id = (await _ask(engine, 'fs_open', correlationId=cid, path=path, mode='w', **extra))[0]['handle']
    await _ask(engine, 'fs_write', data, correlationId=cid, handle=handle_id, **extra)
    await _ask(engine, 'fs_close', correlationId=cid, handle=handle_id, mode='w', **extra)


async def test_files_land_in_the_callers_node_storage(files):
    # Alice's call of a team publication: her own folder, not the team's tree
    engine = _Engine({'c1': (TEAM_PUB, ALICE)})
    await _write(engine, 'c1', 'out/a.txt', b'hello')
    await _ask(engine, 'fs_put_json', correlationId='c1', path='run.json', value={'n': 1})
    assert _on_disk(files) == ['users/alice/files/.node-storage/out/a.txt', 'users/alice/files/.node-storage/run.json']
    assert (await _ask(engine, 'fs_get_json', correlationId='c1', path='run.json'))[0] == {'value': {'n': 1}}


async def test_each_scope_has_its_own_node_storage(files):
    engine = _Engine({'c1': (PLAY, ALICE), '': (TEAM_RUN, None)})
    await _write(engine, 'c1', '@me/a.txt')
    await _write(engine, 'c1', '@team/b.txt')
    await _write(engine, 'c1', '@org/c.txt')
    await _write(engine, 'c1', '@Development/d.txt')
    await _write(engine, 'c1', 'e.txt', scope='@org')
    await _write(engine, '', 'f.txt')
    assert _on_disk(files) == [
        'orgs/org-1/files/.node-storage/c.txt',
        'orgs/org-1/files/.node-storage/e.txt',
        'teams/team-dev/files/.node-storage/d.txt',
        'teams/team-dev/files/.node-storage/f.txt',
        'teams/team-ops/files/.node-storage/b.txt',
        'users/alice/files/.node-storage/a.txt',
    ]


async def test_engine_level_work_of_an_org_deployment_reaches_the_orgs_folder(files):
    engine = _Engine({'': (ORG_RUN, None)})
    await _ask(engine, 'fs_put_json', path='scan.json', value=[1])
    assert _on_disk(files) == ['orgs/org-1/files/.node-storage/scan.json']
    with pytest.raises(RuntimeError, match='fs_put_json: @team: an org deployment run with no caller has no team'):
        await _ask(engine, 'fs_put_json', path='@team/scan.json', value=[1])


async def test_the_folder_is_created_by_the_first_write(files):
    engine = _Engine({'c1': (PLAY, ALICE)})
    assert (await _ask(engine, 'fs_list_dir', correlationId='c1', path=''))[0] == {'entries': [], 'count': 0}
    assert (await _ask(engine, 'fs_stat', correlationId='c1', path=''))[0] == {'exists': False}
    await _ask(engine, 'fs_mkdir', correlationId='c1', path='kept')
    await _write(engine, 'c1', '.logs/mine.txt')
    names = [e['name'] for e in (await _ask(engine, 'fs_list_dir', correlationId='c1'))[0]['entries']]
    # Inside the folder every name is the nodes' own, a dot-name included
    assert names == ['.logs', 'kept']
    assert (await _ask(engine, 'fs_stat', correlationId='c1', path='@me'))[0] == {'exists': True, 'type': 'dir'}


async def test_create_json_creates_once_across_the_scopes_bindings(files):
    """fs_create_json: the first request creates the document; another pipeline of the caller leaves it."""
    # 1. Two pipelines of one caller, so one folder: the first create stores its value
    engine = _Engine({'c1': (PLAY, ALICE), 'c2': (OTHER_PIPE, ALICE)})
    body, _ = await _ask(engine, 'fs_create_json', correlationId='c1', path='ns/id.json', value={'id': 'first'})
    assert body == {'created': True}

    # 2. The other pipeline's create finds the document and changes nothing
    body, _ = await _ask(engine, 'fs_create_json', correlationId='c2', path='ns/id.json', value={'id': 'second'})
    assert body == {'created': False}
    assert (await _ask(engine, 'fs_get_json', correlationId='c2', path='ns/id.json'))[0]['value'] == {'id': 'first'}

    # 3. A request without a value, or for a path outside the folder, is refused
    with pytest.raises(RuntimeError, match='requires a "value"'):
        await _ask(engine, 'fs_create_json', correlationId='c1', path='ns/other.json')
    with pytest.raises(RuntimeError, match='fs_create_json: .*not a path inside .node-storage'):
        await _ask(engine, 'fs_create_json', correlationId='c1', path='../ns/x.json', value=1)


async def test_reads_come_back_in_chunks_with_the_handle_protocol(files):
    engine = _Engine({'c1': (PLAY, ALICE)})
    await _write(engine, 'c1', 'doc.bin', b'abcdefgh')
    opened = (await _ask(engine, 'fs_open', correlationId='c1', path='doc.bin', mode='r'))[0]
    assert opened['size'] == 8
    body, chunk = await _ask(engine, 'fs_read', correlationId='c1', handle=opened['handle'], offset=2, length=3)
    assert (body, chunk) == ({'size': 3}, b'cde')
    await _ask(engine, 'fs_close', correlationId='c1', handle=opened['handle'], mode='r')


async def test_a_handle_opened_through_a_path_word_is_read_through_the_door(files):
    # The path names the scope at the open; the handle frames name none
    engine = _Engine({'c1': (PLAY, ALICE)})
    await _write(engine, 'c1', '@team/doc.txt', b'team')
    opened = (await _ask(engine, 'fs_open', correlationId='c1', path='@team/doc.txt', mode='r'))[0]
    _, chunk = await _ask(engine, 'fs_read', correlationId='c1', handle=opened['handle'])
    assert chunk == b'team'
    await _ask(engine, 'fs_close', correlationId='c1', handle=opened['handle'], mode='r')


# ==== fs_*: nothing outside the folder ===========================================

#: Paths that would leave .node-storage, each refused before anything is written.
ESCAPES = [
    '../x.txt',
    '../../x.txt',
    'a/../../x.txt',
    '..\\x.txt',
    'a\\..\\..\\x.txt',
    '@team/../x.txt',
    '@team/@org/x.txt',
    '@team/=org/org-1/x.txt',
    '@team/@team/x.txt',
    '=team/team-sales/x.txt',  # not a team of Alice's (=team/<tid> of her own is a scope word)
    '=user/bob/x.txt',
    '=org/org-1/x.txt',
    '@spec/x.txt',
    '@public/x.txt',
    '@user/x.txt',
    '@Sales/x.txt',
    'C:/x.txt',
    'x\x00.txt',
]


@pytest.mark.parametrize('path', ESCAPES)
async def test_no_path_leaves_the_node_storage_folder(files, path):
    engine = _Engine({'c1': (PLAY, ALICE)})
    calls = [
        ('fs_open', {'path': path, 'mode': 'w'}),
        ('fs_open', {'path': path, 'mode': 'r'}),
        ('fs_put_json', {'path': path, 'value': 1}),
        ('fs_create_json', {'path': path, 'value': 1}),
        ('fs_get_json', {'path': path}),
        ('fs_delete', {'path': path}),
        ('fs_mkdir', {'path': path}),
        ('fs_stat', {'path': path}),
        ('fs_list_dir', {'path': path}),
        ('fs_geturl', {'path': path, 'expires_in': 60}),
        ('fs_rename', {'old_path': 'inside.txt', 'new_path': path}),
        ('fs_rename', {'old_path': path, 'new_path': 'inside.txt'}),
    ]
    await _write(engine, 'c1', 'inside.txt')
    for command, arguments in calls:
        with pytest.raises(RuntimeError, match=f'{command}: '):
            await _ask(engine, command, correlationId='c1', **arguments)
    assert _on_disk(files) == ['users/alice/files/.node-storage/inside.txt']


async def test_a_leading_separator_stays_inside_the_folder(files):
    # A path written absolute names a path inside the folder, never the store's root
    engine = _Engine({'c1': (PLAY, ALICE)})
    await _write(engine, 'c1', '/etc/passwd')
    await _write(engine, 'c1', '\\@team\\x.txt')
    assert _on_disk(files) == ['teams/team-ops/files/.node-storage/x.txt', 'users/alice/files/.node-storage/etc/passwd']


async def test_a_scope_is_named_once_and_a_rename_stays_in_one_scope(files):
    engine = _Engine({'c1': (PLAY, ALICE)})
    await _write(engine, 'c1', 'a.txt')
    with pytest.raises(RuntimeError, match='fs_open: this door is bound to @team and "path" names @org'):
        await _ask(engine, 'fs_open', correlationId='c1', path='@org/x.txt', mode='w', scope='@team')
    with pytest.raises(RuntimeError, match='fs_rename: both paths stay inside one scope'):
        await _ask(engine, 'fs_rename', correlationId='c1', old_path='a.txt', new_path='@team/a.txt')
    # Within one scope, the word on both paths or on the door
    await _ask(engine, 'fs_rename', correlationId='c1', old_path='@me/a.txt', new_path='b.txt')
    await _write(engine, 'c1', 'c.txt', scope='@team')
    await _ask(engine, 'fs_rename', correlationId='c1', old_path='c.txt', new_path='d.txt', scope='@team')
    assert _on_disk(files) == ['teams/team-ops/files/.node-storage/d.txt', 'users/alice/files/.node-storage/b.txt']


@pytest.mark.parametrize('scope', [False, 0, [], 5, {'word': '@team'}])
async def test_a_scope_that_is_not_a_word_is_refused_by_the_file_commands_as_by_the_state_ones(files, state, scope):
    """A falsy non-string scope is refused, never read as the unscoped door; the refusal is the state commands' own."""
    # The same value on a state command, on a file command, and on one whose path names a word of its own
    engine = _Engine({'c1': (PLAY, ALICE)})
    with pytest.raises(RuntimeError, match='state.get: a scope is a word'):
        await _ask(engine, 'state.get', correlationId='c1', key='k', scope=scope)
    with pytest.raises(RuntimeError, match='fs_put_json: a scope is a word'):
        await _ask(engine, 'fs_put_json', correlationId='c1', path='x.json', value=1, scope=scope)
    with pytest.raises(RuntimeError, match='fs_put_json: a scope is a word'):
        await _ask(engine, 'fs_put_json', correlationId='c1', path='@team/x.json', value=1, scope=scope)
    assert _on_disk(files) == []


@pytest.mark.parametrize('command', ['fs_open', 'fs_delete', 'fs_put_json', 'fs_mkdir', 'fs_get_json', 'fs_geturl'])
async def test_the_folder_itself_is_no_file(files, command):
    engine = _Engine({'c1': (PLAY, ALICE)})
    for path in ('', '@team', '.'):
        with pytest.raises(RuntimeError, match=f'{command}: "path" names a file or folder inside .node-storage'):
            await _ask(engine, command, correlationId='c1', path=path, value=1, mode='w', expires_in=60)


# ==== fs_*: handles ==============================================================


async def test_another_controls_handle_cannot_be_used(files):
    engine = _Engine({'c1': (PLAY, ALICE), 'c2': (OTHER_PIPE, ALICE)})
    handle_id = (await _ask(engine, 'fs_open', correlationId='c1', path='a.txt', mode='w'))[0]['handle']
    with pytest.raises(RuntimeError, match=f'fs_write: {NOT_THIS_CALLS}'):
        await _ask(engine, 'fs_write', b'x', correlationId='c2', handle=handle_id)
    await _ask(engine, 'fs_close', correlationId='c1', handle=handle_id, mode='w')


async def test_handles_close_with_the_engine(files):
    engine = _Engine({'c1': (PLAY, ALICE)})
    await _ask(engine, 'fs_open', correlationId='c1', path='left-open.txt', mode='w')
    assert files._shared_write_locks
    await node_doors.release_engine(engine)
    assert not files._shared_write_locks and not files._shared_handles
    assert engine.engine_id not in node_doors._binding_conns


async def test_a_handle_dies_with_its_binding_and_a_reopen_in_a_new_binding_is_decided_again(files, saas):
    # A handle's reads and writes ride its open's decision, and it lives no longer than its binding;
    # the next call's open asks the account again, so a membership revoked meanwhile is refused there
    engine = _Engine({'c1': (DAVE_PLAY, DAVE), 'c2': (DAVE_PLAY, DAVE)})
    await _write(engine, 'c1', '@Ops/doc.bin', b'abc')
    handle = (await _ask(engine, 'fs_open', correlationId='c1', path='@Ops/doc.bin', mode='r'))[0]['handle']
    assert (await _ask(engine, 'fs_read', correlationId='c1', handle=handle, scope='@Ops'))[1] == b'abc'
    decided = [call[0] for call in saas.calls].count('authorize_door_target')
    await node_doors.release_binding(engine, 'c1')
    assert not files._shared_handles
    with pytest.raises(RuntimeError, match='fs_read: Invalid handle'):
        await _ask(engine, 'fs_read', correlationId='c1', handle=handle, scope='@Ops')
    saas.members['dave'] = set()
    with pytest.raises(RuntimeError, match=r'fs_open: @Ops: .*\(delegated_oauth_not_team_member\)'):
        await _ask(engine, 'fs_open', correlationId='c2', path='@Ops/doc.bin', mode='r')
    assert [call[0] for call in saas.calls].count('authorize_door_target') == decided + 1


#: One public control that every caller of the publication shares, of any org (DA-6's setting)
PUBLIC = _control(rung='public', owner_kind='org', userId='', caller_id='')

#: The words a handle another call opened is refused with
NOT_THIS_CALLS = 'this handle was not opened by this call'


async def test_a_handle_answers_only_the_binding_that_opened_it_on_one_shared_control(files):
    # Doors Audit DA-6: Alice (org-1) and Bob (org-2) call one public
    # publication on one engine and one control; neither another org's call
    # nor Alice's own next call may read, write or close her call's handles
    engine = _Engine({'c-alice': (PUBLIC, ALICE), 'c-bob': (PUBLIC, BOB), 'c-alice-2': (PUBLIC, ALICE)})
    await _write(engine, 'c-alice', 'secret.txt', b'alice only')
    read = (await _ask(engine, 'fs_open', correlationId='c-alice', path='secret.txt', mode='r'))[0]['handle']
    write = (await _ask(engine, 'fs_open', correlationId='c-alice', path='draft.txt', mode='w'))[0]['handle']
    for cid in ('c-bob', 'c-alice-2'):
        with pytest.raises(RuntimeError, match=f'fs_read: {NOT_THIS_CALLS}'):
            await _ask(engine, 'fs_read', correlationId=cid, handle=read)
        with pytest.raises(RuntimeError, match=f'fs_write: {NOT_THIS_CALLS}'):
            await _ask(engine, 'fs_write', b'not alice', correlationId=cid, handle=write)
        with pytest.raises(RuntimeError, match=f'fs_close: {NOT_THIS_CALLS}'):
            await _ask(engine, 'fs_close', correlationId=cid, handle=write, mode='w')
        with pytest.raises(RuntimeError, match=f'fs_close: {NOT_THIS_CALLS}'):
            await _ask(engine, 'fs_close', correlationId=cid, handle=read, mode='r')

    # Alice's call itself still reads, writes and closes through them
    assert (await _ask(engine, 'fs_read', correlationId='c-alice', handle=read))[1] == b'alice only'
    await _ask(engine, 'fs_write', b'mine', correlationId='c-alice', handle=write)
    await _ask(engine, 'fs_close', correlationId='c-alice', handle=write, mode='w')
    await _ask(engine, 'fs_close', correlationId='c-alice', handle=read, mode='r')
    assert (files.disk / 'users/alice/files/.node-storage/draft.txt').read_bytes() == b'mine'
    assert not files._shared_handles


async def test_a_bindings_handles_close_when_it_ends_and_no_other_bindings_do(files):
    engine = _Engine({'c-alice': (PUBLIC, ALICE), 'c-bob': (PUBLIC, BOB)}, engine_id=11)
    alice = (await _ask(engine, 'fs_open', correlationId='c-alice', path='a.txt', mode='w'))[0]['handle']
    await _ask(engine, 'fs_write', b'kept', correlationId='c-alice', handle=alice)
    bob = (await _ask(engine, 'fs_open', correlationId='c-bob', path='b.txt', mode='w'))[0]['handle']

    # Alice's call ends before its fs_close: her handle closes and what she wrote is discarded (a.txt was never
    # there, and is not now), Bob's stays open
    await node_doors.release_binding(engine, 'c-alice')
    assert set(files._shared_handles) == {bob}
    assert not (files.disk / 'users/alice/files/.node-storage/a.txt').exists()
    with pytest.raises(RuntimeError, match='fs_write: Invalid handle'):
        await _ask(engine, 'fs_write', b'x', correlationId='c-alice', handle=alice)

    # A binding that opened nothing, or ended twice, is nothing to close; the engine's end closes the rest
    await node_doors.release_binding(engine, 'c-alice')
    await node_doors.release_binding(engine, 'never-opened')
    await node_doors.release_engine(engine)
    assert not files._shared_handles and not files._shared_write_locks


async def test_an_open_still_waiting_on_the_backend_when_its_binding_ends_leaves_no_handle_open(files, monkeypatch):
    # CodeRabbit on #3754: the handle is registered only after the backend's open returns, so a binding that ends
    # while the open waits found nothing to close; the open now closes its own handle and says the call has ended
    engine = _Engine({'c-alice': (PUBLIC, ALICE)}, engine_id=12)
    parked, go = asyncio.Event(), asyncio.Event()
    backend = files._store
    original = backend.open_write

    async def open_write(*args, **kwargs):
        parked.set()
        await go.wait()
        return await original(*args, **kwargs)

    monkeypatch.setattr(backend, 'open_write', open_write)
    opening = asyncio.ensure_future(_ask(engine, 'fs_open', correlationId='c-alice', path='late.txt', mode='w'))
    await parked.wait()
    await node_doors.release_binding(engine, 'c-alice')
    go.set()
    with pytest.raises(RuntimeError, match='fs_open: the call this open belongs to has ended'):
        await opening
    assert not files._shared_handles and not files._shared_write_locks

    # The open closed what it opened, and was the binding's last in flight: the engine forgets the owner;
    # its end has nothing left of this binding to close
    assert 12 not in node_doors._engine_conns and not node_doors._opening
    await node_doors.release_engine(engine)
    assert 12 not in node_doors._engine_conns


async def test_an_ended_binding_leaves_the_engines_owner_set_and_an_open_in_flight_keeps_its_owner(files, monkeypatch):
    # (Failing first: release_binding left every binding's owner in _engine_conns for the
    # engine's life). The #3754 backstop holds while an open of the binding is in flight
    engine = _Engine({'c-a': (PUBLIC, ALICE), 'c-b': (PUBLIC, BOB)}, engine_id=14)
    await _write(engine, 'c-a', 'a.txt', b'a')
    await _write(engine, 'c-b', 'b.txt', b'b')
    assert len(node_doors._engine_conns[14]) == 2
    await node_doors.release_binding(engine, 'c-a')
    assert [conn.rsplit(':', 1)[1] for conn in node_doors._engine_conns[14]] == ['c-b']

    # An open of c-b parked in the backend when c-b ends: the owner stays until that open closed its own handle
    parked, go = asyncio.Event(), asyncio.Event()
    original = files._store.open_write

    async def open_write(*args, **kwargs):
        parked.set()
        await go.wait()
        return await original(*args, **kwargs)

    monkeypatch.setattr(files._store, 'open_write', open_write)
    opening = asyncio.ensure_future(_ask(engine, 'fs_open', correlationId='c-b', path='late.txt', mode='w'))
    await parked.wait()
    await node_doors.release_binding(engine, 'c-b')
    assert [conn.rsplit(':', 1)[1] for conn in node_doors._engine_conns[14]] == ['c-b']
    go.set()
    with pytest.raises(RuntimeError, match='fs_open: the call this open belongs to has ended'):
        await opening
    assert 14 not in node_doors._engine_conns
    assert not files._shared_handles and not files._shared_write_locks


async def test_a_hold_change_closes_the_engine_level_file_handles_and_forgets_their_owner(files, monkeypatch):
    # (Failing first: a hold change ended the '' binding for the doors listener only, so
    # the engine-level files handle stayed open, its path write-locked and unreachable, until the engine ended)
    from ai.egress.doors import service as doors_service

    monkeypatch.setattr(doors_service, 'end_binding', lambda engine_id, cid: None)
    listener = _Engine({'': (TEAM_RUN, None)}, engine_id=16)
    opened, _ = await _ask(listener, 'fs_open', path='watch.json', mode='w')
    await _ask(listener, 'fs_write', b'half written', handle=opened['handle'])
    assert files._shared_write_locks and 16 in node_doors._engine_conns

    engine = TaskEngine.__new__(TaskEngine)
    engine._holds = {TEAM_RUN.key: True}
    engine._task_metrics = None
    engine._last_activity = 0.0
    engine.engine_id = 16
    errors = []
    engine.debug_message = errors.append
    engine.acquire('=control/second', 60, True)
    # Until the release has run to its end: the handles close (a write discarded gives its lock back before the
    # close returns, #3755), THEN the owner is forgotten; waiting on the lock alone read the owner too early
    for _ in range(200):
        if (not files._shared_write_locks and 16 not in node_doors._engine_conns) or errors:
            break
        await asyncio.sleep(0.01)
    assert errors == []
    assert not files._shared_write_locks and not files._shared_handles
    assert 16 not in node_doors._engine_conns and not node_doors._binding_conns.get(16)
    # Discarded, never committed: the open write is lost and the file keeps its old state (here: none), as at a
    # binding's end and the engine's end
    reader = _Engine({'': (TEAM_RUN, None)}, engine_id=17)
    assert (await _ask(reader, 'fs_stat', path='watch.json'))[0] == {'exists': False}


async def test_a_binding_that_ends_while_the_account_decides_its_open_gets_no_handle(files, saas, monkeypatch):
    # (Failing first: the binding ended while authorize_door awaited the account, its
    # release found no owner to close, and the open then registered one and answered a write handle that held the
    # path's lock until the engine ended)
    bindings = {'c1': (DAVE_PLAY, DAVE)}
    engine = _Engine(bindings, engine_id=15)
    parked, go = asyncio.Event(), asyncio.Event()
    decide = saas.authorize_door_target

    async def authorize_door_target(target):
        parked.set()
        await go.wait()
        return await decide(target)

    monkeypatch.setattr(saas, 'authorize_door_target', authorize_door_target)
    opening = asyncio.ensure_future(_ask(engine, 'fs_open', correlationId='c1', path='@Ops/late.txt', mode='w'))
    await parked.wait()
    # TaskEngine.end_binding: the binding is forgotten, then its handles released
    del bindings['c1']
    await node_doors.release_binding(engine, 'c1')
    go.set()
    with pytest.raises(RuntimeError, match='fs_open: the call this open belongs to has ended'):
        await opening
    assert not files._shared_handles and not files._shared_write_locks
    assert 15 not in node_doors._engine_conns and 15 not in node_doors._binding_conns


async def test_a_binding_that_ends_while_the_account_decides_its_state_write_writes_nothing(state, saas, monkeypatch):
    # (Failing first: the binding ended while authorize_door awaited the account, and the write then went ahead
    # with the ended binding's scope, though an ended binding's nodes reach no state)
    bindings = {'c1': (DAVE_PLAY, DAVE)}
    engine = _Engine(bindings, engine_id=18)
    parked, go = asyncio.Event(), asyncio.Event()
    decide = saas.authorize_door_target

    async def authorize_door_target(target):
        parked.set()
        await go.wait()
        return await decide(target)

    monkeypatch.setattr(saas, 'authorize_door_target', authorize_door_target)
    writing = asyncio.ensure_future(
        _ask(engine, 'state.put', correlationId='c1', scope='@Ops', key='p.k', value='late')
    )
    await parked.wait()
    # TaskEngine.end_binding: the binding is forgotten
    del bindings['c1']
    go.set()
    with pytest.raises(RuntimeError, match='state.put: the call this request belongs to has ended'):
        await writing
    assert list(state._values) == []


#: Where Alice's node storage is on disk, and the file the abandoned writes below aim at
ALICE_DOC = 'users/alice/files/.node-storage/doc.txt'


async def test_a_write_abandoned_when_its_binding_ends_leaves_the_files_old_content(files):
    # A call that opened a file for write and ended (an exception, a cancel, a timeout) before its own fs_close:
    # the binding's end discards the write, never commits it, so the user's file is not replaced by half of one
    engine = _Engine({'c-alice': (PUBLIC, ALICE)}, engine_id=13)
    await _write(engine, 'c-alice', 'doc.txt', b'the old content, whole')
    handle_id = (await _ask(engine, 'fs_open', correlationId='c-alice', path='doc.txt', mode='w'))[0]['handle']
    await _ask(engine, 'fs_write', b'half of the n', correlationId='c-alice', handle=handle_id)

    await node_doors.release_binding(engine, 'c-alice')
    assert (files.disk / ALICE_DOC).read_bytes() == b'the old content, whole'
    assert _on_disk(files) == [ALICE_DOC]
    assert not files._shared_handles and not files._shared_write_locks
    await node_doors.release_engine(engine)


async def test_a_write_abandoned_when_its_engine_ends_leaves_the_files_old_content(files):
    # The same at the engine's end (a node that died mid-write, its binding never ended on its own)
    engine = _Engine({'c-alice': (PUBLIC, ALICE)}, engine_id=14)
    await _write(engine, 'c-alice', 'doc.txt', b'the old content, whole')
    handle_id = (await _ask(engine, 'fs_open', correlationId='c-alice', path='doc.txt', mode='w'))[0]['handle']
    await _ask(engine, 'fs_write', b'half of the n', correlationId='c-alice', handle=handle_id)

    await node_doors.release_engine(engine)
    assert (files.disk / ALICE_DOC).read_bytes() == b'the old content, whole'
    assert _on_disk(files) == [ALICE_DOC]
    assert not files._shared_handles and not files._shared_write_locks


async def test_a_late_open_for_write_no_longer_truncates_the_existing_file(files, monkeypatch):
    # The late open of test_an_open_still_waiting_on_the_backend_when_its_binding_ends_leaves_no_handle_open, on a
    # file that exists: the open closes its own handle, discarded, so the file keeps its content
    engine = _Engine({'c-alice': (PUBLIC, ALICE)}, engine_id=15)
    await _write(engine, 'c-alice', 'doc.txt', b'the old content, whole')
    parked, go = asyncio.Event(), asyncio.Event()
    backend = files._store
    original = backend.open_write

    async def open_write(*args, **kwargs):
        parked.set()
        await go.wait()
        return await original(*args, **kwargs)

    monkeypatch.setattr(backend, 'open_write', open_write)
    opening = asyncio.ensure_future(_ask(engine, 'fs_open', correlationId='c-alice', path='doc.txt', mode='w'))
    await parked.wait()
    await node_doors.release_binding(engine, 'c-alice')
    go.set()
    with pytest.raises(RuntimeError, match='fs_open: the call this open belongs to has ended'):
        await opening
    assert (files.disk / ALICE_DOC).read_bytes() == b'the old content, whole'
    assert _on_disk(files) == [ALICE_DOC]
    assert not files._shared_handles and not files._shared_write_locks
    await node_doors.release_engine(engine)


async def test_an_open_the_backend_refuses_after_its_binding_ended_forgets_the_owner(files, monkeypatch):
    # The binding ends while its open waits on the backend, and the backend then refuses the open: no handle was made,
    # and the owner release_binding left for the open leaves the engine's set with it (it stayed until the engine ended)
    engine = _Engine({'c-alice': (PUBLIC, ALICE)}, engine_id=18)
    parked, go = asyncio.Event(), asyncio.Event()
    backend = files._store

    async def open_write(*args, **kwargs):
        parked.set()
        await go.wait()
        raise PermissionError('the store refuses this path')

    monkeypatch.setattr(backend, 'open_write', open_write)
    opening = asyncio.ensure_future(_ask(engine, 'fs_open', correlationId='c-alice', path='doc.txt', mode='w'))
    await parked.wait()
    assert node_doors._engine_conns.get(18)
    await node_doors.release_binding(engine, 'c-alice')
    assert node_doors._engine_conns.get(18), 'kept while the open is in flight'
    go.set()
    with pytest.raises(RuntimeError, match='fs_open: the store refuses this path'):
        await opening
    assert not node_doors._engine_conns.get(18)
    assert not files._shared_handles and not files._shared_write_locks


# ==== fs_discard: a write the node gives up on ===================================


@pytest.fixture(params=['filesystem', 'memory'])
def any_files(request, monkeypatch):
    """The server's file store over each backend a node's write lands on: a filesystem directory, and memory."""
    if request.param == 'filesystem':
        yield request.getfixturevalue('files')
        return
    store = Store(MemoryStore())
    monkeypatch.setattr(Store, 'instance', classmethod(lambda cls: store))
    yield store


async def _node_write(engine, cid, path, data, fail_at_write=None):
    """
    ``self.files.write`` run as a node runs it: rocketlib's door on a worker thread, each request answered by the
    server's real dispatch on this loop, four bytes a chunk.

    Args:
        engine: The engine the node runs in.
        cid: The node's binding.
        path: The file.
        data: Its bytes.
        fail_at_write: The fs_write (counted from 1) the channel loses before it reaches the server; None for none.
    """
    loop = asyncio.get_running_loop()
    writes = []

    def send(command, arguments, payload):
        """The data channel: one request through the server's dispatch, answered back on the node's thread."""
        if command == 'fs_write':
            writes.append(payload)
            if len(writes) == fail_at_write:
                raise ConnectionError('the data channel was lost')
        return asyncio.run_coroutine_threadsafe(_ask(engine, command, payload, **arguments), loop).result()

    setNodeChannel(send, chunk=4)
    try:
        await asyncio.to_thread(NodeFiles(cid).write, path, data)
    finally:
        setNodeChannel(None)


async def test_fs_discard_leaves_the_files_old_content(any_files):
    engine = _Engine({'c-alice': (PUBLIC, ALICE)}, engine_id=16)
    await _write(engine, 'c-alice', 'doc.txt', b'the old content, whole')
    handle_id = (await _ask(engine, 'fs_open', correlationId='c-alice', path='doc.txt', mode='w'))[0]['handle']
    await _ask(engine, 'fs_write', b'half of the n', correlationId='c-alice', handle=handle_id)

    # Discarded: the old content stands, the handle and its write lock are gone
    assert (await _ask(engine, 'fs_discard', correlationId='c-alice', handle=handle_id))[0] == {}
    assert await any_files._store.read_bytes(ALICE_DOC) == b'the old content, whole'
    assert not any_files._shared_handles and not any_files._shared_write_locks
    with pytest.raises(RuntimeError, match='fs_discard: Invalid handle'):
        await _ask(engine, 'fs_discard', correlationId='c-alice', handle=handle_id)
    await node_doors.release_engine(engine)


async def test_only_the_binding_that_opened_a_write_handle_may_discard_it(files):
    # DA-6 for fs_discard: Bob's call (another org) and Alice's own next call are refused, and Alice's write survives
    engine = _Engine({'c-alice': (PUBLIC, ALICE), 'c-bob': (PUBLIC, BOB), 'c-alice-2': (PUBLIC, ALICE)}, engine_id=17)
    await _write(engine, 'c-alice', 'doc.txt', b'the old content, whole')
    handle_id = (await _ask(engine, 'fs_open', correlationId='c-alice', path='doc.txt', mode='w'))[0]['handle']
    await _ask(engine, 'fs_write', b'the new one', correlationId='c-alice', handle=handle_id)
    for cid in ('c-bob', 'c-alice-2'):
        with pytest.raises(RuntimeError, match=f'fs_discard: {NOT_THIS_CALLS}'):
            await _ask(engine, 'fs_discard', correlationId=cid, handle=handle_id)

    # The handle is still Alice's, and her close commits it
    await _ask(engine, 'fs_close', correlationId='c-alice', handle=handle_id, mode='w')
    assert (files.disk / ALICE_DOC).read_bytes() == b'the new one'
    await node_doors.release_engine(engine)


async def test_fs_discard_of_a_read_handle_is_refused_and_leaves_it_open(files):
    # A read handle has nothing to discard: the refusal names the mode, and the handle still reads and closes
    engine = _Engine({'c-alice': (PUBLIC, ALICE)}, engine_id=18)
    await _write(engine, 'c-alice', 'doc.txt', b'abc')
    opened = (await _ask(engine, 'fs_open', correlationId='c-alice', path='doc.txt', mode='r'))[0]
    with pytest.raises(RuntimeError, match='fs_discard: Wrong handle mode: expected w, got r'):
        await _ask(engine, 'fs_discard', correlationId='c-alice', handle=opened['handle'])
    assert (await _ask(engine, 'fs_read', correlationId='c-alice', handle=opened['handle']))[1] == b'abc'
    await _ask(engine, 'fs_close', correlationId='c-alice', handle=opened['handle'], mode='r')
    assert not files._shared_handles
    await node_doors.release_engine(engine)


async def test_a_node_write_that_fails_partway_keeps_the_files_old_content(any_files):
    # End to end: rocketlib's self.files.write loses its channel at the second chunk; it discards the handle, never
    # commits it, and the node sees its own failure
    engine = _Engine({'c-alice': (PUBLIC, ALICE)}, engine_id=19)
    await _write(engine, 'c-alice', 'doc.txt', b'the old content, whole')
    with pytest.raises(DoorError, match='the data channel was lost'):
        await _node_write(engine, 'c-alice', 'doc.txt', b'0123456789abcdef', fail_at_write=2)
    assert await any_files._store.read_bytes(ALICE_DOC) == b'the old content, whole'
    assert not any_files._shared_handles and not any_files._shared_write_locks
    await node_doors.release_engine(engine)


async def test_a_node_write_that_completes_still_commits(any_files):
    engine = _Engine({'c-alice': (PUBLIC, ALICE)}, engine_id=20)
    await _write(engine, 'c-alice', 'doc.txt', b'the old content, whole')
    await _node_write(engine, 'c-alice', 'doc.txt', b'0123456789abcdef')
    assert await any_files._store.read_bytes(ALICE_DOC) == b'0123456789abcdef'
    assert not any_files._shared_handles and not any_files._shared_write_locks
    await node_doors.release_engine(engine)


async def test_a_close_answered_timeout_while_its_commit_runs_keeps_the_handle_until_the_commit_ends(monkeypatch):
    # fs_close outlives its deadline (node_doors._OUTLIVES_DEADLINE): the node is told timeout while the commit runs
    # on; its next request on the handle waits for the commit (FileHandle.lock) and then finds the handle closed
    store = Store(MemoryStore())
    monkeypatch.setattr(Store, 'instance', classmethod(lambda cls: store))
    engine = _Engine({'c-alice': (PUBLIC, ALICE)}, engine_id=21)
    await _write(engine, 'c-alice', 'doc.txt', b'the old content, whole')
    handle_id = (await _ask(engine, 'fs_open', correlationId='c-alice', path='doc.txt', mode='w'))[0]['handle']
    await _ask(engine, 'fs_write', b'the new content', correlationId='c-alice', handle=handle_id)

    # The backend's commit stalls past the deadline
    entered, release = asyncio.Event(), asyncio.Event()
    real_close = store._store.close_write

    async def stalled(*args):
        entered.set()
        await release.wait()
        return await real_close(*args)

    monkeypatch.setattr(store._store, 'close_write', stalled)
    monkeypatch.setattr(task_channel, 'CONST_CHANNEL_HANDLER_TIMEOUT', 0.2)

    # 1. Answered timeout at the deadline; the commit runs on, holding the handle and its path
    with pytest.raises(RuntimeError, match='^timeout$'):
        await _ask(engine, 'fs_close', correlationId='c-alice', handle=handle_id, mode='w')
    assert entered.is_set() and handle_id in store._shared_handles and store._shared_write_locks
    assert len(task_channel._outliving[engine]) == 1
    with pytest.raises(RuntimeError, match='already open for writing'):
        await _ask(engine, 'fs_open', correlationId='c-alice', path='doc.txt', mode='w')

    # 2. A write on the same handle waits for the commit, then is refused: the handle is closed
    writing = asyncio.ensure_future(_ask(engine, 'fs_write', b' and more', correlationId='c-alice', handle=handle_id))
    await asyncio.sleep(0.05)
    assert not writing.done()
    release.set()
    with pytest.raises(RuntimeError, match='fs_write: Handle already closed'):
        await writing

    # 3. The commit landed whole and nothing after it; the handle, its path and the outliving count are free
    assert await store._store.read_bytes(ALICE_DOC) == b'the new content'
    assert not store._shared_handles and not store._shared_write_locks
    assert not task_channel._outliving[engine]
    await node_doors.release_engine(engine)


def test_only_the_handle_commands_that_run_to_their_end_outlive_their_deadline():
    # Every other channel command keeps the default: answered once its handler has ended
    outliving = {name for name, command in task_channel._commands.items() if command.outlives_deadline}
    assert outliving == {'fs_write', 'fs_close', 'fs_discard'}


async def test_a_lock_token_of_one_binding_is_nothing_to_another_orgs_binding_on_one_control(state):
    # The lease is the physical key's, and each org's call resolves its own
    # key: Alice's token neither releases nor writes under Bob's lock, nor his hers
    engine = _Engine({'c-alice': (PUBLIC, ALICE), 'c-bob': (PUBLIC, BOB)})
    alice = (await _ask(engine, 'state.lock', correlationId='c-alice', key='k'))[0]
    assert alice['acquired']
    assert (await _ask(engine, 'state.unlock', correlationId='c-bob', key='k', token=alice['token']))[0] == {
        'released': False
    }
    bob = (await _ask(engine, 'state.lock', correlationId='c-bob', key='k'))[0]
    assert bob['acquired']
    with pytest.raises(RuntimeError, match='lock on this key was lost'):
        await _ask(engine, 'state.put', correlationId='c-bob', key='k', value='not bob', token=alice['token'])
    assert (await _ask(engine, 'state.unlock', correlationId='c-alice', key='k', token=bob['token']))[0] == {
        'released': False
    }
    assert (await _ask(engine, 'state.lock', correlationId='c-alice', key='k'))[0]['acquired'] is False
    assert (await _ask(engine, 'state.unlock', correlationId='c-alice', key='k', token=alice['token']))[0] == {
        'released': True
    }
    assert (await _ask(engine, 'state.get', correlationId='c-bob', key='k'))[0] == {'found': False}


async def test_a_link_is_a_bearer_link_to_one_file_of_the_calling_bindings_scope_for_an_hour_at_most(
    files, monkeypatch
):
    # fs_geturl's link is a BEARER link: whoever holds it fetches the one file
    # it names until it expires, with no session. What bounds it: it names
    # exactly one file, resolved in the scope of the binding that asked (a
    # binding never mints a link into another caller's folder), and it lives
    # at most an hour whatever the node asks. A node that keeps a link minted
    # in Alice's call holds no more than the bytes it could already read in
    # that call; no door can take back what a node has read.
    import jwt

    monkeypatch.setenv('RR_BASE_URL', 'https://rr.example')
    monkeypatch.setenv('RR_SIGNING_KEY', 'test-signing-key-of-thirty-two-bytes')
    engine = _Engine({'c-alice': (PUBLIC, ALICE), 'c-bob': (PUBLIC, BOB)})
    await _write(engine, 'c-alice', 'report.txt', b'alice')

    def claim_of(url):
        assert url.startswith('https://rr.example/task/fetch?token=')
        return jwt.decode(url.split('token=', 1)[1], 'test-signing-key-of-thirty-two-bytes', algorithms=['HS256'])

    before = int(time.time())
    alice = claim_of(
        (await _ask(engine, 'fs_geturl', correlationId='c-alice', path='report.txt', expires_in=86400))[0]['url']
    )
    assert alice['path'].replace('\\', '/').endswith('users/alice/files/.node-storage/report.txt')
    assert before + 3600 <= alice['exp'] <= int(time.time()) + 3600

    # Bob's call naming the same path is linked to his own folder, never Alice's file
    bob = claim_of((await _ask(engine, 'fs_geturl', correlationId='c-bob', path='report.txt', expires_in=60))[0]['url'])
    assert bob['path'].replace('\\', '/').endswith('users/bob/files/.node-storage/report.txt')
    assert bob['exp'] <= int(time.time()) + 60


async def test_an_ended_binding_closes_its_handles_through_the_engine(monkeypatch):
    # TaskEngine.end_binding hands the binding to node_doors.release_binding on the running loop
    released = []

    async def release_binding(task, correlation_id):
        released.append((task, correlation_id))

    monkeypatch.setattr(node_doors, 'release_binding', release_binding)
    engine = _task_engine(['c-play'])
    engine.admit_binding('cid-alice', 'c-play', ALICE)
    engine.end_binding('cid-alice')
    await asyncio.sleep(0)
    assert released == [(engine, 'cid-alice')]


def test_a_binding_ended_with_no_loop_running_leaves_its_handles_to_the_engines_end():
    engine = _task_engine(['c-play'])
    engine.admit_binding('cid-alice', 'c-play', ALICE)
    engine.end_binding('cid-alice')
    assert engine.binding_control('cid-alice') is None


async def test_a_run_with_no_owner_is_refused(files):
    engine = _Engine({'': (_control(userId='', caller_id='', env_team=''), None)})
    with pytest.raises(RuntimeError, match='fs_stat: the unscoped door: no user'):
        await _ask(engine, 'fs_stat', path='x')


# ==== TaskEngine: the binding's control and caller ===============================


def _task_engine(holds, shared=False):
    """A TaskEngine with only what binding_control and binding_caller read, ``__init__`` bypassed."""
    controls = {'c-play': PLAY, 'c-team': TEAM_PUB}

    def control_by_key(key):
        if key not in controls:
            raise TaskError(TaskError.NOT_REGISTERED, 'gone')
        return controls[key]

    engine = TaskEngine.__new__(TaskEngine)
    engine._server = SimpleNamespace(node_id='n1', control_by_key=control_by_key)
    engine.engine_id = 3
    engine.shared = shared
    engine._holds = {key: 0 for key in holds}
    engine._bindings = {}
    engine._task_metrics = None
    return engine


def test_an_admitted_binding_is_its_controls_and_its_callers_from_before_its_first_frame():
    # Recorded before the open is forwarded: a shared engine with several
    # holders names each binding's control and caller
    engine = _task_engine(['c-play', 'c-team'], shared=True)
    engine.admit_binding('cid-carol', 'c-team', CAROL)
    engine.admit_binding('cid-alice', 'c-team', ALICE)
    assert engine.binding_control('cid-carol') is TEAM_PUB and engine.binding_caller('cid-carol') is CAROL
    assert engine.binding_caller('cid-alice') is ALICE
    assert engine.bindings_of('c-team') == 2


def test_an_ended_or_unknown_binding_is_nobodys():
    # Even on a private engine one control holds: a named binding the server
    # never admitted, or one that ended, never falls back to the holder
    engine = _task_engine(['c-play'])
    engine.admit_binding('cid-alice', 'c-play', ALICE)
    engine.end_binding('cid-alice')
    for cid in ('cid-alice', 'guessed', 5):
        assert engine.binding_control(cid) is None and engine.binding_caller(cid) is None


def test_engine_level_work_is_the_one_holders_and_has_no_caller():
    assert _task_engine(['c-play']).binding_control('') is PLAY
    assert _task_engine(['c-play']).binding_control(None) is PLAY
    assert _task_engine(['c-play']).binding_caller('') is None
    assert _task_engine(['c-play', 'c-team']).binding_control('') is None
    assert _task_engine(['c-play'], shared=True).binding_control('') is None
    assert _task_engine([]).binding_control('') is None


def test_a_binding_whose_control_is_gone_has_no_owner():
    engine = _task_engine(['c-play'], shared=True)
    engine.admit_binding('cid', 'c-gone', ALICE)
    assert engine.binding_control('cid') is None


# ==== Scope words: the setting's pattern against the server's reading ==============


#: The characters ECMAScript's \s matches (its white space and line terminators), as a class body: what the
#: node panel means by \s when it checks the setting. Python's \s differs at U+001C to U+001F and U+0085 (spaces
#: to Python only) and at U+FEFF (a space to ECMAScript only).
_ECMA_SPACE = '\t\n\x0b\x0c\r \xa0  -     　﻿'


def _ecma_reading(pattern: str) -> 're.Pattern[str]':
    """The pattern as the panel's ECMAScript reads it, compiled in Python: every \\s is ECMAScript's set."""
    out, in_class = [], False
    for token in re.findall(r'\\.|.', pattern, re.S):
        if token == '\\s':
            token = _ECMA_SPACE if in_class else f'[{_ECMA_SPACE}]'
        elif token == '[':
            in_class = True
        elif token == ']':
            in_class = False
        out.append(token)
    return re.compile(''.join(out))


def _server_takes(word: str) -> bool:
    """Whether the server's parse of a scope word takes it (any other error is no answer and is raised)."""
    try:
        scope_word(word)
    except ScopeRefused:
        return False
    return True


#: A fixed list of words around every edge of the grammar.
_COMPARED_WORDS = (
    # The unscoped door and the three root words, in any case and with spaces around the name
    '',
    '@me',
    '@ME',
    '@Me',
    '@team',
    '@TEAM',
    '@Team',
    '@org',
    '@ORG',
    '@oRg',
    '@me ',
    '@ me',
    '@ me ',
    '@ TEAM ',
    '@\tOrg\t',
    '@　org',
    ' @me',
    'me',
    '@me/x',
    # The words that are no storage scope
    '@spec',
    '@SPEC',
    '@ spec',
    '@spec ',
    '@public',
    '@ Public ',
    '@user',
    '@User',
    '@spec x',
    '@specs',
    # Dots, blanks and lone @
    '@',
    '@ ',
    '@\t',
    '@　',
    '@.',
    '@..',
    '@ . ',
    '@ .. ',
    '@...',
    '@.x',
    # Control characters inside, before and after a name
    '@de\x00v',
    '@de\x01v',
    '@de\nv',
    '@de\x1fv',
    '@dev\x01',
    '@\x01dev',
    '@de\x7fv',
    '@dev\n',
    # Paths
    '@dev/x',
    '@dev\\x',
    '@/',
    '/dev',
    'dev',
    '@dev/',
    # Words after the @ that are grammar
    '@ =x',
    '@ @x',
    '@=x',
    '@@x',
    # A team by id, valid and malformed
    '=team/abc',
    '=TEAM/abc',
    '=Team/a b',
    '=team/ x',
    '=team/x ',
    '=team/',
    '=team',
    '=team/a/b',
    '=team/a\\b',
    '=team/.x',
    '=team/@x',
    '=team/=x',
    '=team/a\x00b',
    '=teams/x',
    '= team/x',
    '=user/u1',
    '=org/o1',
    '=control/c1',
    '=',
    # Ordinary and long team names
    '@Sales Team',
    '@ Sales Team ',
    '@Data & Analytics',
    '@\xa0Dev',
    '@' + 'n' * 300,
    # The known disagreements below
    '@ſpec',
    '@uſer',
    '@\x1cDev',
    '@Dev\x1f',
    '@\x85spec',
    '@\x85',
    '@﻿',
    '@﻿spec',
)

#: The words a reading of the pattern judges otherwise than the server, each harmless, with the server's answer.
#: The long s (U+017F) casefolds to s, so the server reads @<long s>pec as @spec and @u<long s>er as @user and
#: refuses both; the pattern's [Ss] does not match it and takes them. The word addresses nothing (no team may be
#: named so: the reserved check compares casefolded names), and the server refuses it at the first call.
_LONG_S = {'@ſpec': False, '@uſer': False}

#: The whitespace that ECMAScript and Python disagree on, in the panel's reading only (the Python validator reads
#: \s as the server's strip does). U+001C to U+001F and U+0085 are spaces to the server's strip but not to the
#: panel: a name with one around it is a team to the server and no word to the panel (the panel only warns
#: wrongly), and a reserved word or blank behind one is no word to the server but passes the panel (the server
#: refuses it at the first call). U+FEFF is a space to the panel but not to the server: the panel refuses a lone
#: one, and takes it before a reserved word, which the server reads as a team of that name (a name with a
#: leading U+FEFF, which addresses only such a team of the caller's own).
_ECMA_WHITESPACE = {
    '@\x1cDev': True,
    '@Dev\x1f': True,
    '@\x85spec': False,
    '@\x85': False,
    '@﻿': True,
    '@﻿spec': True,
}


def test_the_settings_scope_pattern_takes_a_word_exactly_when_the_server_does():
    # The pattern each database node's services.json carries for its scope setting, read in Python (the
    # validator) and as ECMAScript reads it (the node panel), against the server's parse, over fixed words
    ecma = _ecma_reading(SCOPE_PATTERN)
    python_differs, ecma_differs = {}, {}
    for word in _COMPARED_WORDS:
        server = _server_takes(word)
        if bool(SCOPE_WORD.fullmatch(word)) != server:
            python_differs[word] = server
        if bool(ecma.fullmatch(word)) != server:
            ecma_differs[word] = server

    assert python_differs == _LONG_S
    assert ecma_differs == {**_LONG_S, **_ECMA_WHITESPACE}
