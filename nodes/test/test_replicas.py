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
The two-replica harness tests itself (plan 4.3) on two fixture nodes.

A counter kept on the IGlobal is the bug the harness exists for: per replica
and swept, it answers differently as the balancer alternates. The same counter
in ``self.state`` answers the same on any replica, and one caller's count never
moves another's. The harness resolves whose data a door reaches with the
server's own resolver: the caller's own for a call with a caller, the rung's
for a callerless run.
"""

import textwrap

import pytest
import rocketlib.doors

from .framework.replicas import Call, Caller, Owner, Replica, ReplicaServer, run, run_alternating_and_alone

# ==== Fixture nodes ==============================================================

_IGLOBAL = """
from rocketlib import IGlobalBase


class IGlobal(IGlobalBase):
    def beginGlobal(self):
        self.count = 0
"""

#: Keeps the count on the IGlobal: per replica, so wrong under a balancer.
_ON_THE_GLOBAL = """
from rocketlib import IInstanceBase


class IInstance(IInstanceBase):
    def writeText(self, text):
        self.IGlobal.count += 1
        self.instance.writeText(str(self.IGlobal.count))
        return self.preventDefault()
"""

#: Keeps the count in self.state: the server's, the same on every replica.
_IN_STATE = """
from rocketlib import IInstanceBase


class IInstance(IInstanceBase):
    def writeText(self, text):
        self.instance.writeText(str(self.state.incr('counter.count')))
        return self.preventDefault()
"""

#: Keeps the count in the scope the text names: '' is the default door, else a scope word.
_IN_A_SCOPE = """
from rocketlib import IInstanceBase


class IInstance(IInstanceBase):
    def writeText(self, text):
        self.instance.writeText(str(self.state.at(text).incr('counter.count')))
        return self.preventDefault()
"""


#: Keeps the count in a file through self.files: the server's too.
_IN_A_FILE = """
from rocketlib import DoorError, IInstanceBase


class IInstance(IInstanceBase):
    def writeText(self, text):
        try:
            count = self.files.get_json('counter/count.json') + 1
        except DoorError:
            count = 1
        self.files.put_json('counter/count.json', count)
        self.instance.writeText(str(count))
        return self.preventDefault()
"""

#: Forwards the team its binding's caller context names.
_TEAM_OF_CALL = """
from rocketlib import IInstanceBase


class IInstance(IInstanceBase):
    def writeText(self, text):
        self.instance.writeText(self.caller.teamId)
        return self.preventDefault()
"""

#: Records every endGlobal in a module-level list the test reads.
_ENDS = """
from rocketlib import IGlobalBase

ENDED = []


class IGlobal(IGlobalBase):
    def beginGlobal(self):
        self.count = 0

    def endGlobal(self):
        ENDED.append(self.glb.controlId)
"""


def _node(tmp_path, name, instance_source, global_source=_IGLOBAL):
    """Write a fixture node package and return its directory."""
    node = tmp_path / name
    node.mkdir()
    (node / '__init__.py').write_text('')
    (node / 'IGlobal.py').write_text(textwrap.dedent(global_source))
    (node / 'IInstance.py').write_text(textwrap.dedent(instance_source))
    return node


def _texts(outputs):
    """The text each call forwarded."""
    return [[args[0] for name, args in call if name == 'writeText'] for call in outputs]


def _count(owner):
    """One call that counts."""
    return Call(owner=owner, invoke=lambda instance: instance.writeText('tick'))


ALICE = Owner(orgId='org-a', userId='alice')
BOB = Owner(orgId='org-b', userId='bob')

# ==== The balancer test ==========================================================


def test_state_on_the_global_fails_the_two_replica_test(tmp_path):
    node = _node(tmp_path, 'counter_global', _ON_THE_GLOBAL)
    alternating, reference = run_alternating_and_alone(node, 'counter', 'counter_1', [_count(ALICE)] * 4)
    assert _texts(reference) == [['1'], ['2'], ['3'], ['4']]
    assert _texts(alternating) == [['1'], ['1'], ['2'], ['2']]
    assert alternating != reference


def test_state_in_self_state_passes_the_two_replica_test(tmp_path):
    node = _node(tmp_path, 'counter_state', _IN_STATE)
    alternating, reference = run_alternating_and_alone(node, 'counter', 'counter_1', [_count(ALICE)] * 4)
    assert _texts(reference) == [['1'], ['2'], ['3'], ['4']]
    assert alternating == reference


def test_the_idle_sweep_loses_nothing_in_self_state(tmp_path):
    node = _node(tmp_path, 'counter_swept', _IN_STATE)
    with ReplicaServer() as server:
        replica = Replica(server, node, 'counter', 'counter_1')
        first = run([_count(ALICE)] * 2, [replica])
        replica.end()
        second = run([_count(ALICE)] * 2, [replica])
    assert _texts(first + second) == [['1'], ['2'], ['3'], ['4']]


def test_each_server_has_its_own_file_root(tmp_path):
    # A count kept in a file starts from nothing on the reference server too
    node = _node(tmp_path, 'counter_file', _IN_A_FILE)
    alternating, reference = run_alternating_and_alone(node, 'counter', 'counter_1', [_count(ALICE)] * 3)
    assert _texts(reference) == [['1'], ['2'], ['3']]
    assert alternating == reference


def test_a_failed_setup_leaves_no_binding_behind(tmp_path):
    """A call whose IGlobal fails to begin leaves neither its control nor its caller recorded."""
    broken = 'from rocketlib import IGlobalBase\n\n\nclass IGlobal(IGlobalBase):\n    def beginGlobal(self):\n        raise RuntimeError("no global")\n'
    node = _node(tmp_path, 'counter_broken', _IN_STATE, broken)
    with ReplicaServer() as server:
        # A call whose IGlobal fails to begin: the binding it admitted, control and caller, is gone
        replica = Replica(server, node, 'counter', 'counter_1')
        with pytest.raises(RuntimeError, match='no global'):
            replica.call(_count(ALICE))
        assert server._owners == {} and server._callers == {}


def test_every_replica_ends_before_its_server_goes(tmp_path, monkeypatch):
    node = _node(tmp_path, 'counter_ends', _IN_STATE, _ENDS)
    ends = []
    real_end = Replica.end

    def end(self):
        # The server's channel is still installed when the replica ends
        ends.append(rocketlib.doors._channel is not None)
        real_end(self)

    monkeypatch.setattr(Replica, 'end', end)
    run_alternating_and_alone(node, 'counter', 'counter_1', [_count(ALICE)] * 2)
    assert ends == [True, True, True]

    def failing(instance):
        raise RuntimeError('the call failed')

    ends.clear()
    with pytest.raises(RuntimeError, match='the call failed'):
        run_alternating_and_alone(node, 'counter', 'counter_1', [Call(owner=ALICE, invoke=failing)])
    assert ends == [True, True]


# ==== The leak test ==============================================================


def test_one_owner_never_moves_another_owners_count(tmp_path):
    node = _node(tmp_path, 'counter_owners', _IN_STATE)
    interleaved = [_count(ALICE), _count(BOB), _count(ALICE), _count(BOB), _count(BOB)]
    alternating, reference = run_alternating_and_alone(node, 'counter', 'counter_1', interleaved)
    assert alternating == reference
    texts = _texts(alternating)
    assert [texts[0], texts[2]] == [['1'], ['2']]
    assert [texts[1], texts[3], texts[4]] == [['1'], ['2'], ['3']]


def test_two_nodes_of_two_pipelines_share_the_callers_one_key(tmp_path):
    """Two nodes of two of a caller's pipelines naming one key count one value."""
    # The key carries no pipeline address and no node id: two nodes of two of the
    # caller's pipelines naming one key name one value, in the caller's one pool
    node = _node(tmp_path, 'counter_nodes', _IN_STATE)
    chat = Owner(orgId='org-a', userId='alice', address='acme.chat.webhook')
    support = Owner(orgId='org-a', userId='alice', address='acme.support.webhook')
    with ReplicaServer() as server:
        first = Replica(server, node, 'counter', 'counter_1')
        second = Replica(server, node, 'counter', 'counter_7')
        outputs = run([_count(chat), _count(support), _count(chat), _count(support)], [first, second])
        scopes = sorted(server.state._scopes)
    assert _texts(outputs) == [['1'], ['2'], ['3'], ['4']]
    assert scopes == ['org-a/%3Duser%2Falice']


def test_two_callers_of_one_team_deployment_keep_their_own_counts(tmp_path):
    """Two callers of one team deployment each count in their own scope."""
    # One control, a team's deployment, called by two members: the default door is each caller's own
    node = _node(tmp_path, 'counter_callers', _IN_STATE)
    team = Owner(orgId='org-a', userId='publisher', owner_kind='team', rung='team')
    carol, dave = Caller(userId='carol', orgId='org-a'), Caller(userId='dave', orgId='org-a')
    calls = [Call(owner=team, caller=who, invoke=lambda i: i.writeText('')) for who in (carol, dave, carol, carol)]
    alternating, reference = run_alternating_and_alone(node, 'counter', 'counter_1', calls)
    assert alternating == reference
    assert _texts(reference) == [['1'], ['1'], ['2'], ['3']]


def test_a_calls_team_is_the_callers_home_team_then_development_team_then_none(tmp_path):
    """The caller context's team is the server's: home team, else development team, else none; never the control's."""
    # Step 1: one team deployment of the 'publisher' team, called by a member, a teamless caller with a
    # development team, a caller with neither, and with no caller at all
    node = _node(tmp_path, 'team_of_call', _TEAM_OF_CALL)
    team = Owner(orgId='org-a', userId='publisher', teamId='publisher-team', owner_kind='team', rung='team')
    callers = [
        Caller(userId='carol', orgId='org-a', teams=(('dev', 'Development'),), devTeam='ops'),
        Caller(userId='dave', orgId='org-a', teams=(), devTeam='ops'),
        Caller(userId='erin', orgId='org-a', teams=()),
    ]
    calls = [Call(owner=team, caller=who, invoke=lambda i: i.writeText('')) for who in callers]
    calls.append(Call(owner=team, callerless=True, invoke=lambda i: i.writeText('')))

    # Step 2: the home team wins, then the development team, then none; a run with no caller has the control's
    with ReplicaServer() as server:
        outputs = run(calls, [Replica(server, node, 'team_of_call', 'team_1')])
    assert _texts(outputs) == [['dev'], ['ops'], [''], ['publisher-team']]


def test_the_team_door_is_shared_by_the_team_and_the_org_door_by_the_org(tmp_path):
    """@team is shared by the default team, @org by the org, and a team name by its members."""
    # Three callers of one org: carol and dave share their default team, erin is in another
    node = _node(tmp_path, 'counter_scopes', _IN_A_SCOPE)
    team = Owner(orgId='org-a', userId='publisher', owner_kind='team', rung='team')
    carol = Caller(userId='carol', orgId='org-a', teams=(('dev', 'Development'),))
    dave = Caller(userId='dave', orgId='org-a', teams=(('dev', 'Development'), ('ops', 'Operations')))
    erin = Caller(userId='erin', orgId='org-a', teams=(('ops', 'Operations'),))

    def scoped(who, word):
        """One call counting in the scope ``word`` names."""
        return Call(owner=team, caller=who, invoke=lambda instance: instance.writeText(word))

    calls = [scoped(carol, '@team'), scoped(dave, '@team'), scoped(erin, '@team')]
    calls += [scoped(carol, '@org'), scoped(erin, '@org')]
    calls += [scoped(dave, '@Operations'), scoped(erin, '@team')]
    alternating, reference = run_alternating_and_alone(node, 'counter', 'counter_1', calls)
    assert alternating == reference
    # dev counts 1, 2; ops 1; the org 1, 2; dave names ops by name and counts on erin's team
    assert _texts(reference) == [['1'], ['2'], ['1'], ['1'], ['2'], ['2'], ['3']]


def test_a_team_the_caller_is_no_member_of_is_refused(tmp_path):
    """A team the caller is no member of is refused by name."""
    # Carol, of Development only, names Operations: the server's membership check refuses it
    node = _node(tmp_path, 'counter_member', _IN_A_SCOPE)
    carol = Caller(userId='carol', orgId='org-a', teams=(('dev', 'Development'),))
    with ReplicaServer() as server:
        replica = Replica(server, node, 'counter', 'counter_1')
        with pytest.raises(Exception, match='not a member'):
            replica.call(Call(owner=ALICE, caller=carol, invoke=lambda i: i.writeText('@Operations')))


def test_a_caller_from_another_org_reaches_their_own_orgs_data(tmp_path):
    """A caller of another org counts in their own org's scopes."""
    # One control of org A, called by a person of org B: every scope of the caller is in org B
    node = _node(tmp_path, 'counter_orgs', _IN_A_SCOPE)
    publication = Owner(orgId='org-a', userId='publisher', rung='public')
    insider = Caller(userId='alice', orgId='org-a', teams=(('shared', 'shared'),))
    outsider = Caller(userId='bob', orgId='org-b', teams=(('shared', 'shared'),))
    calls = [Call(owner=publication, caller=insider, invoke=lambda i, w=w: i.writeText(w)) for w in ('@org', '@team')]
    calls += [Call(owner=publication, caller=outsider, invoke=lambda i, w=w: i.writeText(w)) for w in ('@org', '@team')]
    with ReplicaServer() as server:
        outputs = run(calls, [Replica(server, node, 'counter', 'counter_1')])
        scopes = sorted(server.state._scopes)
    # Both start at 1: org B's org and its team named 'shared' are not org A's
    assert _texts(outputs) == [['1'], ['1'], ['1'], ['1']]
    assert scopes == [
        'org-a/%3Dorg%2Forg-a',
        'org-a/%3Dteam%2Fshared',
        'org-b/%3Dorg%2Forg-b',
        'org-b/%3Dteam%2Fshared',
    ]


@pytest.mark.parametrize(
    'kind, scope',
    [('user', 'org-a/%3Duser%2Falice'), ('team', 'org-a/%3Dteam%2Fteam-1'), ('org', 'org-a/%3Dorg%2Forg-a')],
)
def test_a_callerless_run_reaches_the_rung_it_was_started_from(tmp_path, kind, scope):
    """A callerless run counts in its rung's scope: the person's, the team's, the org's."""
    # A run with no caller on a person's, a team's and the org's rung: its count lands in that rung's scope
    node = _node(tmp_path, f'counter_rung_{kind}', _IN_STATE)
    rung = Owner(orgId='org-a', userId='alice', owner_kind=kind)
    with ReplicaServer() as server:
        replica = Replica(server, node, 'counter', 'counter_1')
        replica.call(Call(owner=rung, callerless=True, invoke=lambda i: i.writeText('')))
        assert sorted(server.state._scopes) == [scope]


def test_a_binding_the_server_cannot_name_is_refused(tmp_path):
    """A binding the server holds no record of reaches nothing."""
    # The server records nothing for the call's binding: its doors reach nobody
    node = _node(tmp_path, 'counter_unclaimed', _IN_STATE)
    with ReplicaServer() as server:
        replica = Replica(server, node, 'counter', 'counter_1')
        server.admit = lambda engine, correlation_id, owner, caller: None
        with pytest.raises(Exception, match='belongs to no control'):
            replica.call(_count(ALICE))
