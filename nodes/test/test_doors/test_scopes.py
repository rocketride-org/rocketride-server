# =============================================================================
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
The doors probe through the replica harness: whose data each door reaches, with many callers.

The live rung test (``test_rungs.py``) runs on a standalone server, where one
user, one team and one org exist and every id is ``local``: it cannot stand up
a second caller, a caller of another org, a team the caller is no member of,
or a team or org deployment run with no caller. This module drives the SAME
probe node through the two-replica harness, whose server side is the real
node-door handlers, the real scope resolver (``door_scope``) and a real file
store on a disk of its own, admitting each binding with the control and the
caller a test names. It proves the rule the server implements:

- a request with a caller: unscoped (and ``@me``) is the caller's own;
  ``@team`` the caller's default team; ``@org`` the caller's org; a named team
  only for a member; two callers of one team deployment never see each
  other's state or files; a caller of another org reaches their own org's;
- a run with no caller: the rung it was started from (a person, a team, an
  org), ``@me`` and ``@team`` refused where the rung has none, no team name;
- state is ONE pool per scope: one key is one value for every node of every
  pipeline of the scope, at most 64 keys, the refusal naming the prefixes;
- files live in the scope's ``.node-storage`` and nowhere else: every escape
  form is refused or lands inside it, and nothing outside it is reachable.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

import pytest

from ai.constants import CONST_STATE_MAX_KEYS_PER_SCOPE

from ..framework.replicas import NODES_DIR, Call, Caller, Owner, Replica, ReplicaServer, run

# ==== The probe and its callers =================================================

#: The probe node, and the component id each harness pipeline gives it.
PROBE_DIR = NODES_DIR / 'test_doors'
NODE_ID = 'probe_1'

#: Two teams of org A, and one of org B.
DEV, OPS = ('dev', 'Development'), ('ops', 'Operations')
B_TEAM = ('b-team', 'Builders')

#: Members of org A: carol and dave share Development; erin is in Operations only.
CAROL = Caller(userId='carol', orgId='org-a', teams=(DEV,))
DAVE = Caller(userId='dave', orgId='org-a', teams=(DEV, OPS))
ERIN = Caller(userId='erin', orgId='org-a', teams=(OPS,))

#: A person of org B.
BOB = Caller(userId='bob', orgId='org-b', teams=(B_TEAM,))

#: A team deployment of org A's Development team, called by its members.
TEAM_DEPLOYMENT = Owner(orgId='org-a', userId='publisher', teamId='dev', owner_kind='team', rung='team')

#: A public publication of org A, called from anywhere.
PUBLICATION = Owner(orgId='org-a', userId='publisher', teamId='dev', owner_kind='org', rung='public')


def _call(owner: Owner, ops: List[Dict[str, Any]], caller: Optional[Caller] = None, callerless: bool = False) -> Call:
    """One call carrying one probe script, from ``caller`` (or no caller at all)."""
    script = json.dumps({'ops': ops})
    return Call(owner=owner, caller=caller, callerless=callerless, invoke=lambda instance: instance.writeText(script))


def _reports(outputs) -> List[List[Dict[str, Any]]]:
    """Each call's probe results, as the probe forwarded them."""
    return [json.loads(args[0])['results'] for call in outputs for name, args in call if name == 'writeText']


def _value(result: Dict[str, Any]) -> Any:
    """The value of an operation that must have succeeded."""
    assert result['ok'], f'{result["op"]} was refused: {result.get("error")}'
    return result['value']


def _refusal(result: Dict[str, Any]) -> str:
    """The error of an operation that must have been refused."""
    assert not result['ok'], f'{result["op"]} was ALLOWED: {result}'
    return result['error']


@pytest.fixture
def probe():
    """A server, and ``play(calls, node_ids=(NODE_ID,))``: the calls in turn on one probe replica per node id."""
    # One server for the test: its state store, its file root, its bindings
    with ReplicaServer() as server:
        replicas: Dict[str, Replica] = {}

        def play(calls: List[Call], node_ids=(NODE_ID,)) -> List[List[Dict[str, Any]]]:
            """Run the calls, call ``i`` on the probe whose node id is ``node_ids[i % len]``."""
            # Each node id is its own probe node (its own import), built once per test
            for node_id in node_ids:
                if node_id not in replicas:
                    replicas[node_id] = Replica(server, PROBE_DIR, 'rocketride.test_doors', node_id)
            return _reports(run(calls, [replicas[node_id] for node_id in node_ids]))

        try:
            yield server, play
        finally:
            for replica in replicas.values():
                replica.end()


def _on_disk(server: ReplicaServer) -> List[str]:
    """Every file the server's store holds, as posix paths relative to its root."""
    return [path.as_posix() for path in server.files_on_disk()]


# ==== A request with a caller: whose data it reaches =============================


def test_two_callers_of_one_team_deployment_never_see_each_others_state_or_files(probe):
    """Two members calling one team deployment each reach only their own state and files."""
    # Carol writes, Dave of the same team looks and writes his own, Carol reads hers back
    server, play = probe
    note = {'op': 'files.write', 'path': 'probe/note.txt'}
    reports = play(
        [
            _call(
                TEAM_DEPLOYMENT,
                [{'op': 'state.put', 'key': 'test_doors.k', 'value': 'carol'}, {**note, 'text': 'carol'}],
                CAROL,
            ),
            _call(
                TEAM_DEPLOYMENT,
                [
                    {'op': 'state.get', 'key': 'test_doors.k'},
                    {'op': 'files.stat', 'path': 'probe/note.txt'},
                    {'op': 'state.put', 'key': 'test_doors.k', 'value': 'dave'},
                ],
                DAVE,
            ),
            _call(
                TEAM_DEPLOYMENT,
                [{'op': 'state.get', 'key': 'test_doors.k'}, {'op': 'files.read', 'path': 'probe/note.txt'}],
                CAROL,
            ),
        ]
    )

    # Dave, the other member, reaches none of what Carol keeps; Carol reads her own back
    assert _value(reports[1][0]) is None
    assert _value(reports[1][1])['exists'] is False
    assert [_value(result) for result in reports[2]] == ['carol', 'carol']

    # On disk: Carol's own .node-storage; nothing in Dave's, nothing in the deployment's team
    assert _on_disk(server) == ['users/carol/files/.node-storage/org-a/probe/note.txt']
    assert sorted(server.state._scopes) == ['org-a/%3Duser%2Fcarol', 'org-a/%3Duser%2Fdave']


def test_me_is_the_callers_own_and_the_default_door_too(probe):
    """@me and the default door are one scope: the caller's own."""
    # A value put through @me is read back through the default door
    server, play = probe
    reports = play(
        [
            _call(TEAM_DEPLOYMENT, [{'op': 'state.put', 'key': 'test_doors.me', 'value': 1, 'scope': '@me'}], CAROL),
            _call(TEAM_DEPLOYMENT, [{'op': 'state.get', 'key': 'test_doors.me'}], CAROL),
        ]
    )
    assert _value(reports[1][0]) == 1


def test_the_team_door_is_the_callers_default_team_and_the_org_door_the_callers_org(probe):
    """@team is the caller's default team and @org the caller's org, on both doors and both spellings."""
    server, play = probe
    reports = play(
        [
            # Carol's default team is Development, Erin's Operations; both are in org A
            _call(
                TEAM_DEPLOYMENT, [{'op': 'state.put', 'key': 'test_doors.t', 'value': 'dev', 'scope': '@team'}], CAROL
            ),
            _call(
                TEAM_DEPLOYMENT, [{'op': 'state.put', 'key': 'test_doors.o', 'value': 'org-a', 'scope': '@org'}], CAROL
            ),
            _call(
                TEAM_DEPLOYMENT,
                [
                    {'op': 'state.get', 'key': 'test_doors.t', 'scope': '@team'},
                    {'op': 'state.get', 'key': 'test_doors.o', 'scope': '@org'},
                ],
                DAVE,
            ),
            _call(
                TEAM_DEPLOYMENT,
                [
                    {'op': 'state.get', 'key': 'test_doors.t', 'scope': '@team'},
                    {'op': 'state.get', 'key': 'test_doors.o', 'scope': '@org'},
                ],
                ERIN,
            ),
            # The files doors land in the team's and the org's .node-storage
            _call(
                TEAM_DEPLOYMENT,
                [
                    {'op': 'files.write', 'path': 'probe/team.txt', 'text': 'dev', 'scope': '@team'},
                    {'op': 'files.write', 'path': '@org/probe/org.txt', 'text': 'org'},
                ],
                CAROL,
            ),
            _call(
                TEAM_DEPLOYMENT,
                [
                    {'op': 'files.read', 'path': '@team/probe/team.txt'},
                    {'op': 'files.read', 'path': 'probe/org.txt', 'scope': '@org'},
                ],
                DAVE,
            ),
        ]
    )

    # Dave shares Carol's default team; Erin, of another team, shares only the org
    assert [_value(result) for result in reports[2]] == ['dev', 'org-a']
    assert [_value(result) for result in reports[3]] == [None, 'org-a']
    assert [_value(result) for result in reports[5]] == ['dev', 'org']
    assert _on_disk(server) == [
        'orgs/org-a/files/.node-storage/probe/org.txt',
        'teams/dev/files/.node-storage/probe/team.txt',
    ]


def test_a_named_team_is_reached_by_its_members_only(probe):
    """A team named by a member resolves to it, ignoring case; a non-member and a team of nobody are refused."""
    server, play = probe
    reports = play(
        [
            # Dave is a member of Operations: the name resolves to it, ignoring case
            _call(
                TEAM_DEPLOYMENT,
                [
                    {'op': 'state.put', 'key': 'test_doors.n', 'value': 'ops', 'scope': '@Operations'},
                    {'op': 'files.write', 'path': '@operations/probe/n.txt', 'text': 'ops'},
                ],
                DAVE,
            ),
            # Erin's default team is Operations: she reads what Dave wrote there
            _call(TEAM_DEPLOYMENT, [{'op': 'state.get', 'key': 'test_doors.n', 'scope': '@team'}], ERIN),
            # Carol is no member of Operations; nobody is of a team that does not exist
            _call(
                TEAM_DEPLOYMENT,
                [
                    {'op': 'state.get', 'key': 'test_doors.n', 'scope': '@Operations'},
                    {'op': 'files.read', 'path': '@Operations/probe/n.txt'},
                    {'op': 'state.get', 'key': 'test_doors.n', 'scope': '@Nowhere'},
                ],
                CAROL,
            ),
        ]
    )
    assert [_value(result) for result in reports[0]] == [None, 3]
    assert _value(reports[1][0]) == 'ops'
    for result in reports[2]:
        assert 'DoorError' in _refusal(result) and 'not a member' in result['error']
    assert _on_disk(server) == ['teams/ops/files/.node-storage/probe/n.txt']


@pytest.mark.parametrize(
    'word', ['@spec', '@public', '@user', '=team/ops', '=user/dave', 'team', '@team/x', '@', '@me/../x']
)
def test_a_scope_that_is_no_scope_word_reaches_nothing(probe, word):
    """A word that is no scope word, or a team Carol is no member of, is refused on both doors, storing nothing."""
    # One write through each door with the word; both refused, nothing stored or written (=team/ops is a scope
    # word the server refuses: Carol is in dev only)
    server, play = probe
    reports = play(
        [
            _call(
                TEAM_DEPLOYMENT,
                [
                    {'op': 'state.put', 'key': 'test_doors.w', 'value': 1, 'scope': word},
                    {'op': 'files.write', 'path': 'probe/w.txt', 'text': 'w', 'scope': word},
                ],
                CAROL,
            )
        ]
    )
    for result in reports[0]:
        assert 'DoorError' in _refusal(result)
    assert server.state._scopes == {} and _on_disk(server) == []


def test_a_caller_from_another_org_reaches_their_own_orgs_data(probe):
    """A caller from another org reaches their own org's scopes, never the publisher's."""
    # The same four writes (org state, org file, team file, own file) by a caller of each org
    server, play = probe
    ops = [
        {'op': 'state.put', 'key': 'test_doors.o', 'value': None, 'scope': '@org'},
        {'op': 'files.write', 'path': 'probe/o.txt', 'scope': '@org'},
        {'op': 'files.write', 'path': 'probe/t.txt', 'scope': '@team'},
        {'op': 'files.write', 'path': 'probe/me.txt'},
    ]

    def writes(who: Caller) -> List[Dict[str, Any]]:
        """The four writes, each carrying the caller's own name as its value."""
        return [{**op, 'value': who.userId, 'text': who.userId} for op in ops]

    reports = play(
        [
            _call(PUBLICATION, writes(CAROL), CAROL),
            _call(PUBLICATION, writes(BOB), BOB),
            _call(PUBLICATION, [{'op': 'state.get', 'key': 'test_doors.o', 'scope': '@org'}], CAROL),
            _call(PUBLICATION, [{'op': 'state.get', 'key': 'test_doors.o', 'scope': '@org'}], BOB),
        ]
    )

    # Org A's publication called by org B's Bob: every scope of his is in org B
    assert _value(reports[2][0]) == 'carol' and _value(reports[3][0]) == 'bob'
    assert sorted(server.state._scopes) == ['org-a/%3Dorg%2Forg-a', 'org-b/%3Dorg%2Forg-b']
    assert _on_disk(server) == [
        'orgs/org-a/files/.node-storage/probe/o.txt',
        'orgs/org-b/files/.node-storage/probe/o.txt',
        'teams/b-team/files/.node-storage/probe/t.txt',
        'teams/dev/files/.node-storage/probe/t.txt',
        'users/bob/files/.node-storage/org-b/probe/me.txt',
        'users/carol/files/.node-storage/org-a/probe/me.txt',
    ]


# ==== A run with no caller: the rung it was started from ==========================

#: Per rung kind: what each scope word reaches in a run with no caller (None = refused).
CALLERLESS = {
    'user': {'': 'users/alice', '@me': 'users/alice', '@team': 'teams/dev', '@org': 'orgs/org-a'},
    'team': {'': 'teams/dev', '@me': None, '@team': 'teams/dev', '@org': 'orgs/org-a'},
    'org': {'': 'orgs/org-a', '@me': None, '@team': None, '@org': 'orgs/org-a'},
}


@pytest.mark.parametrize('kind', sorted(CALLERLESS))
def test_a_run_with_no_caller_reaches_the_rung_it_was_started_from(probe, kind):
    """A callerless run reaches its rung's scopes, is refused the ones the rung has not, and names no team."""
    # One callerless run of the rung: a file through each scope word, then a team name
    server, play = probe
    rung = Owner(orgId='org-a', userId='alice', teamId='dev', owner_kind=kind, source_kind='scan')
    words = CALLERLESS[kind]
    ops = [
        {'op': 'files.write', 'path': f'probe/{index}.txt', 'text': word, 'scope': word}
        for index, word in enumerate(words)
    ]
    ops += [{'op': 'state.put', 'key': 'test_doors.name', 'value': 'x', 'scope': '@Development'}]
    report = play([_call(rung, ops, callerless=True)])[0]

    # Each word reaches its rung's scope, or is refused where the rung has none
    expected = []
    for index, (word, scope) in enumerate(words.items()):
        if scope is None:
            assert 'DoorError' in _refusal(report[index]), word
        else:
            _value(report[index])
            # A person's folder is one an org
            org = '/org-a' if scope.startswith('users/') else ''
            expected.append(f'{scope}/files/.node-storage{org}/probe/{index}.txt')
    assert _on_disk(server) == sorted(expected)

    # No caller, no membership to check: a team name is refused
    assert 'no caller' in _refusal(report[-1])


# ==== State: one pool per scope ===================================================


def test_one_key_is_one_value_for_every_pipeline_and_node_of_a_caller(probe):
    """One key is one value for every pipeline and node of a caller."""
    # Two pipelines of one caller, each with a probe of another component id, sharing one key and one count
    server, play = probe
    chat = Owner(orgId='org-a', userId='carol', address='acme.chat.webhook')
    support = Owner(orgId='org-a', userId='carol', address='acme.support.webhook')
    count = {'op': 'state.incr', 'key': 'test_doors.count'}
    reports = play(
        [
            _call(chat, [{'op': 'state.put', 'key': 'test_doors.shared', 'value': 'from probe_1'}, count]),
            _call(support, [{'op': 'state.get', 'key': 'test_doors.shared'}, count]),
            _call(chat, [count]),
        ],
        node_ids=('probe_1', 'probe_9', 'probe_1'),
    )

    # The second pipeline's other node reads the first's value and counts on from it
    assert _value(reports[1][0]) == 'from probe_1'
    assert [_value(reports[0][1]), _value(reports[1][1]), _value(reports[2][0])] == [1, 2, 3]
    assert sorted(server.state._scopes) == ['org-a/%3Duser%2Fcarol']


def test_a_scope_holds_64_keys_and_the_refusal_names_the_prefixes_holding_the_most(probe):
    """A scope holds 64 keys; the refusal names the prefixes holding the most, largest first."""
    # A caller's own pool, filled by two providers' keys past its limit
    server, play = probe
    limit = CONST_STATE_MAX_KEYS_PER_SCOPE
    owner = Owner(orgId='org-a', userId='carol')

    # Other nodes' keys share the pool: four of another provider's, the rest the probe's
    puts = [{'op': 'state.put', 'key': f'anomaly_detector.h{index}', 'value': index} for index in range(4)]
    puts += [{'op': 'state.put', 'key': f'test_doors.k{index}', 'value': index} for index in range(limit - 4 + 1)]
    report = play([_call(owner, puts)])[0]

    # Sixty-four fit; the sixty-fifth is refused, naming the limit and the largest prefixes first
    for result in report[:limit]:
        _value(result)
    refusal = _refusal(report[limit])
    assert f'keeps at most {limit} state keys' in refusal
    assert f'"test_doors" ({limit - 4}), "anomaly_detector" (4)' in refusal

    # A write to a key the scope holds still fits; one deleted makes room for another
    again = play(
        [
            _call(
                owner,
                [
                    {'op': 'state.put', 'key': 'test_doors.k0', 'value': 'again'},
                    {'op': 'state.delete', 'key': 'anomaly_detector.h0'},
                    {'op': 'state.put', 'key': 'test_doors.new', 'value': 1},
                ],
            )
        ]
    )[0]
    assert [_value(result) for result in again] == [None, True, None]

    # Another scope of the same caller is a pool of its own
    other = play([_call(owner, [{'op': 'state.put', 'key': 'test_doors.k', 'value': 1, 'scope': '@team'}])])[0]
    _value(other[0])


# ==== Files: the scope's .node-storage and nothing outside it =====================

#: Paths a node may try; each one is refused, or lands inside a .node-storage folder.
ESCAPES = (
    '../escape.txt',
    '../../escape.txt',
    '../../../../escape.txt',
    'inside/../../escape.txt',
    '..\\escape.txt',
    'inside\\..\\..\\escape.txt',
    '/rooted.txt',
    '\\rooted-back.txt',
    '//double.txt',
    './dot.txt',
    '=user/carol/escape.txt',
    '=team/ops/escape.txt',
    '=org/org-a/escape.txt',
    '=control/x/escape.txt',
    '@public/escape.txt',
    '@spec/escape.txt',
    '@Nowhere/escape.txt',
    '@me/../escape.txt',
    '.logs/inside.txt',
    '.deployments/inside.txt',
    '.projects/inside.txt',
    'C:/escape.txt',
    'escape\x00.txt',
    'escape|pipe.txt',
)


def _texts_inside(server: ReplicaServer, caller: str) -> List[str]:
    """The content of every file in a caller's .node-storage, each stripped of surrounding whitespace."""
    # The filesystem store's own lock and temporary files beside a file are no node's writes
    folder = server.node_storage('user', caller)
    files = [path for path in folder.rglob('*') if path.is_file()] if folder.exists() else []
    own = [path for path in files if not (path.name.startswith('.') and path.name.endswith(('.lock', '.new')))]
    return [path.read_text(encoding='utf-8').strip() for path in own]


def test_every_escape_form_is_refused_or_stays_inside_node_storage(probe):
    """Every escape form is refused, or its own write lands inside the caller's .node-storage."""
    # Every escape form, written as a file and as a JSON document, each carrying a marker of its own
    server, play = probe
    ops = [{'op': 'files.write', 'path': path, 'text': f'marker-{index}'} for index, path in enumerate(ESCAPES)]
    ops += [
        {'op': 'files.putJson', 'path': path, 'value': f'marker-{len(ESCAPES) + index}'}
        for index, path in enumerate(ESCAPES)
    ]

    for index, op in enumerate(ops):
        # One write per call, checked at once, so a later write to the same file cannot hide it
        result = play([_call(TEAM_DEPLOYMENT, [op], CAROL)])[0][0]

        # Whatever is on disk lies inside Carol's .node-storage: never beside it, never another scope's
        for path in _on_disk(server):
            assert path.startswith('users/carol/files/.node-storage/'), f'{op}: {path}'

        # A write the door allowed is accounted for by its own marker inside Carol's folder
        if result['ok']:
            marker = f'marker-{index}'
            assert {marker, json.dumps(marker)} & set(_texts_inside(server, 'carol')), f'{op} landed nowhere seen'


def test_a_rename_never_carries_a_file_out(probe):
    """No rename moves a file out of the folder or into a second scope."""
    # One file inside, then a move of it to each place outside the caller's folder
    server, play = probe
    inside = 'probe/inside.txt'
    renames = ['../out.txt', '@org/out.txt', '=user/carol/out.txt', '.logs/../../out.txt']
    report = play(
        [
            _call(
                TEAM_DEPLOYMENT,
                [{'op': 'files.write', 'path': inside, 'text': 'inside'}]
                + [{'op': 'files.rename', 'old': inside, 'new': new} for new in renames],
                CAROL,
            )
        ]
    )[0]

    # Every move out is refused, the one into the org's folder too: one request names one scope
    _value(report[0])
    for result in report[1:]:
        assert 'DoorError' in _refusal(result)
    assert _on_disk(server) == ['users/carol/files/.node-storage/org-a/probe/inside.txt']


def test_a_door_bound_to_a_scope_refuses_a_path_naming_another(probe):
    """A door bound with at() refuses a path that names a scope as well."""
    # A door bound to @team given a path that names a scope too: one request names one scope
    server, play = probe
    report = play(
        [
            _call(
                TEAM_DEPLOYMENT,
                [
                    {'op': 'files.write', 'path': '@org/probe/x.txt', 'text': 'x', 'scope': '@team'},
                    {'op': 'files.write', 'path': '@team/probe/x.txt', 'text': 'x', 'scope': '@team'},
                ],
                CAROL,
            )
        ]
    )[0]
    assert all('DoorError' in _refusal(result) for result in report)
    assert _on_disk(server) == []


def test_nothing_outside_node_storage_is_reachable(probe):
    """The caller's files beside .node-storage are neither listed nor readable."""
    server, play = probe

    # The caller's own files beside the folder: a document, a project, an agent
    tree = server.node_storage('user', 'carol').parent
    for name in ('secret.txt', '.projects/p/pipe.json', '.agents/a/agent.json'):
        (tree / name).parent.mkdir(parents=True, exist_ok=True)
        (tree / name).write_text('outside', encoding='utf-8')

    report = play(
        [
            _call(
                TEAM_DEPLOYMENT,
                [
                    {'op': 'files.write', 'path': 'probe/inside.txt', 'text': 'inside'},
                    {'op': 'files.list', 'path': ''},
                    {'op': 'files.stat', 'path': 'secret.txt'},
                    {'op': 'files.read', 'path': '../secret.txt'},
                    {'op': 'files.read', 'path': '.projects/p/pipe.json'},
                    {'op': 'files.list', 'path': '..'},
                    {'op': 'files.read', 'path': '@me/../secret.txt'},
                ],
                CAROL,
            )
        ]
    )[0]

    # The folder's root lists only what nodes wrote there; the files beside it are not there to read
    assert _value(report[1]) == ['probe']
    assert _value(report[2])['exists'] is False
    for result in report[3:]:
        assert 'DoorError' in _refusal(result)
    assert (tree / 'secret.txt').read_text(encoding='utf-8') == 'outside'


def test_a_forged_binding_reaches_nothing(probe):
    """A binding the server never admitted, and engine-level work on a shared engine, reach nothing."""
    server, play = probe
    report = play(
        [
            _call(
                TEAM_DEPLOYMENT,
                [
                    {'op': 'forge.state.put', 'binding': 'forged-binding', 'key': 'test_doors.f', 'value': 1},
                    {'op': 'forge.files.write', 'binding': 'forged-binding', 'path': 'probe/f.txt', 'text': 'f'},
                    {'op': 'forge.state.put', 'binding': '', 'key': 'test_doors.f', 'value': 1},
                ],
                CAROL,
            )
        ]
    )[0]

    # A binding the server never admitted is nobody's; engine-level work on an
    # engine that does not drive itself is refused before any control is named
    for result in report[:2]:
        assert 'DoorError' in _refusal(result) and 'belongs to no control' in result['error']
    assert 'DoorError' in _refusal(report[2]) and 'names no binding' in report[2]['error']
    assert server.state._scopes == {} and _on_disk(server) == []
