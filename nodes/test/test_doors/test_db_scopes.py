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
The database, vector and graph doors through the replica harness: the refusals that need many callers.

A standalone server has one user, one team and one org (``test_db_rungs.py``
runs there). It cannot stand up a caller with no team, a team the caller is
no member of, or a caller of another org. This module drives the same probe
through the replica harness, whose server side admits each binding with the
control and caller a test names, and proves the §7.3 row-1 refusals that need
them, on all three doors:

- ``@team`` (and ``.team``) for a caller with no default team;
- a team of the caller's org the caller is no member of;
- a caller of another org naming a team of the publisher's org: the name
  resolves in the CALLER's org, where there is none;
- a request source's binding admitted with no caller (R7 C20): refused on
  every door, never served as the owner, while a scan's binding with no
  caller is served as its rung's;
- the scope boundaries, as SQLite holds them: an ATTACH of another
  scope's file, engine-level work (no correlationId) of a request
  source's engine, a ``;``-chain through a read, and a target that
  cannot be opened named without its path. Their PostgreSQL forms are
  Suite B's.

The harness reaches the doors through ``rocketlib.setNodeGateway``: a gateway
whose ``door_request`` hands each request to the doors service in process
(``ai.egress.doors.service.answer``) on the harness server's loop, naming
the engine the harness marks as serving, and turns an error reply into the
exception the door raises (the doors interface §1.1, §2). The service is one
the fixture builds and installs: it finds a token's engine among the
harness's launches (``ReplicaServer.engine_of``), which answer the binding
calls the server's TaskEngine does and are ``self_driven`` while a scan's or
a listener's control runs on them, and keeps the scopes' SQLite files under
the test's own directory. The module skips
while the service, or rocketlib's door errors, cannot be imported: it
runs the moment they land.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional, Tuple

import pytest
import rocketlib
from rocketlib.gateway import _test_gateway

from ..framework.replicas import NODES_DIR, Call, Caller, Owner, Replica, ReplicaEngine, ReplicaServer, run

# The doors service and rocketlib's door errors: without both, nothing here can run
try:
    from ai.egress.doors.service import DoorsService, answer, install
    from ai.egress.doors.targets import TargetResolver
    from ai.egress.identity import EngineRef
    from rocketlib import DoorError, DoorQueryError, DoorRefused
except ImportError as e:
    pytest.skip(
        f'the doors service (ai.egress.doors.service.answer) or rocketlib.DoorRefused is not built: {e}',
        allow_module_level=True,
    )

# ==== The probe and its callers =================================================

#: The probe node, and the component id each harness pipeline gives it.
PROBE_DIR = NODES_DIR / 'test_doors'
NODE_ID = 'probe_1'

#: Two teams of org A, and one of org B.
DEV, OPS = ('dev', 'Development'), ('ops', 'Operations')
B_TEAM = ('b-team', 'Builders')

#: Members of org A: carol is in Development only; nora is in no team.
CAROL = Caller(userId='carol', orgId='org-a', teams=(DEV,))
NORA = Caller(userId='nora', orgId='org-a', teams=())

#: A person of org B.
BOB = Caller(userId='bob', orgId='org-b', teams=(B_TEAM,))

#: A public publication of org A, called from anywhere.
PUBLICATION = Owner(orgId='org-a', userId='publisher', teamId='dev', owner_kind='org', rung='public')

#: One call per door: the selection's ``scope`` or ``accessor`` key is added.
DOOR_OPS = (
    {'op': 'db.dialect'},
    {'op': 'vector.info', 'collection': 'doors_probe'},
    {'op': 'graph.info'},
)

#: A scan of org A's Development team deployment, and the same deployment fed by a webhook (a request source).
TEAM_SCAN = Owner(orgId='org-a', userId='publisher', teamId='dev', owner_kind='team', rung='team', source_kind='scan')
TEAM_WEBHOOK = Owner(orgId='org-a', userId='publisher', teamId='dev', owner_kind='team', rung='team')


def _door_error(error: Dict[str, Any]) -> DoorError:
    """
    The exception a door raises for one error reply (the doors interface §1.1 and §2's error replies).

    Args:
        error: The reply's ``{class, kind?, message}``.

    Returns:
        ``DoorRefused`` for a refusal, ``DoorQueryError`` carrying its ``kind``
        for a statement the database refused, ``DoorError`` for the rest.
    """
    # Step 1: the class the reply names; anything else is the transport's
    message, cls = str(error.get('message') or ''), error.get('class')
    if cls == 'refused':
        return DoorRefused(message)
    if cls != 'query':
        return DoorError(message)

    # Step 2: a statement's error carries R10's kind beside its words
    failure = DoorQueryError(message)
    failure.kind = str(error.get('kind') or 'query')
    return failure


class _HarnessGateway:
    """
    The engine's gateway as the doors see it: every door request goes to the service, from the serving engine.
    """

    def __init__(self, server: ReplicaServer):
        """
        Bind the gateway to the harness's server.

        Args:
            server: The server whose engine is serving the current request, and whose loop runs the service.
        """
        self._server = server

    def door_request(
        self, command: str, arguments: Dict[str, Any], data: Optional[bytes] = None
    ) -> Tuple[Dict[str, Any], Optional[bytes]]:
        """
        One door operation (the doors interface §1.7), answered by the service for the serving engine.

        Args:
            command: ``gw.open``, ``gw.db.*``, ``gw.vec.*``, ``gw.graph.*``, ...
            arguments: Its arguments; the binding's correlationId among them.
            data: A binary payload.

        Returns:
            ``(body, data)`` as the service answered a success.

        Raises:
            DoorError: The service's error reply, as the class it names (``_door_error``).
        """
        # Step 1: the engine the harness marked as serving: the binding's own, as the token names it in production
        engine: ReplicaEngine = self._server._current.get()

        # Step 2: the service's answer, on the server's one loop; it never raises
        body, payload = self._server._run(answer(EngineRef(engine.id), command, arguments, data))

        # Step 3: an error reply is the door's exception
        error = (body or {}).get('error')
        if isinstance(error, dict):
            raise _door_error(error)
        return body, payload


def _call(owner: Owner, ops: List[Dict[str, Any]], caller: Optional[Caller] = None, callerless: bool = False) -> Call:
    """One call carrying one probe script, from ``caller`` (or no caller at all)."""
    script = json.dumps({'ops': ops})
    return Call(owner=owner, caller=caller, callerless=callerless, invoke=lambda instance: instance.writeText(script))


def _reports(outputs) -> List[List[Dict[str, Any]]]:
    """Each call's probe results, as the probe forwarded them."""
    return [json.loads(args[0])['results'] for call in outputs for name, args in call if name == 'writeText']


def _scoped(keys: Dict[str, Any]) -> List[Dict[str, Any]]:
    """One call per door through one selection."""
    return [{**op, **keys} for op in DOOR_OPS]


@pytest.fixture
def doors(tmp_path):
    """A replica server whose doors are the real service, installed for the test and removed after."""
    with ReplicaServer() as server:
        # The service finds a token's engine among the harness's launches, as the server finds
        # it in TaskServer._egress_engines; its OSS files live under this test's own root. The
        # hello is skipped (answer is the in-process entry), so no identity proves a token
        # No broker in its environment, whatever this machine sets: the scopes' SQLite files
        service = DoorsService(
            identity=None, engine_of=server.engine_of, resolver=TargetResolver(environ={}, root=lambda: tmp_path)
        )
        install(service, server.loop)
        rocketlib.setNodeGateway(_HarnessGateway(server))
        try:
            yield server
        finally:
            # The service's handles, backends and pools closed on the server's loop before the loop closes,
            # a failed test's included
            try:
                server._run(service.aclose())
            finally:
                # Out through the tests' way in: a second setNodeGateway is refused
                _test_gateway(None, unset=True)
                install(None)


@pytest.fixture
def probe(doors):
    """``play(calls)``: the calls in turn on one probe replica of the ``doors`` server."""
    replica = Replica(doors, PROBE_DIR, 'test_doors', NODE_ID)
    try:
        yield lambda calls: _reports(run(calls, [replica]))
    finally:
        replica.end()


def _refused_on_every_door(results: List[Dict[str, Any]], words: str) -> None:
    """Every door refused, by the resolver, with ``words`` in its sentence."""
    for result in results:
        assert not result['ok'], f'{result["op"]} was ALLOWED: {result}'
        assert result['error'].startswith('DoorRefused: ') and words in result['error'], result


# ==== §7.3 row 1: the refusals that need many callers =============================


@pytest.mark.parametrize('keys', [{'scope': '@team'}, {'accessor': 'team'}], ids=['@team', '.team'])
def test_a_caller_with_no_default_team_is_refused_the_team_door(probe, keys):
    """§7.3 row 1, ``@team``: refused when the caller has no team, on all three doors."""
    report = probe([_call(PUBLICATION, _scoped(keys), NORA)])[0]
    _refused_on_every_door(report, 'the caller has no default team')


def test_a_team_the_caller_is_no_member_of_is_refused(probe):
    """§7.3 row 1, a named team: Operations exists in org A, and Carol is no member of it."""
    report = probe([_call(PUBLICATION, _scoped({'scope': '@Operations'}), CAROL)])[0]
    _refused_on_every_door(report, 'not a member')


def test_a_caller_of_another_org_resolves_a_team_name_in_their_own_org(probe):
    """§7.3 (``orgId`` is the caller's own) and §7.8 R6: org B's caller naming org A's team is refused."""
    report = probe([_call(PUBLICATION, _scoped({'scope': '@Development'}), BOB)])[0]
    _refused_on_every_door(report, 'not a member')


def test_a_member_reaches_the_team_it_names(probe):
    """The control case: Carol names her own team, and the database and vector doors open it (graph: no broker)."""
    report = probe([_call(PUBLICATION, _scoped({'scope': '@development'}), CAROL)])[0]
    assert report[0]['ok'] and report[1]['ok'], report


# ==== C20: a request binding with no caller ========================================

#: What C20's refusal names: the caller the request binding lacks (§7.3: never served as the owner).
C20_WORDS = 'caller'


def test_a_request_binding_with_no_caller_is_refused_every_door(probe):
    """R7 C20 (§7.3): a request source's binding admitted with no caller is refused, never served as its owner."""
    # The same team deployment and the same script: fed by a webhook with no caller, then by its scan
    ops = _scoped({}) + _scoped({'scope': '@org'})
    webhook, scan = probe([_call(TEAM_WEBHOOK, ops, callerless=True), _call(TEAM_SCAN, ops, callerless=True)])

    # The request binding reaches nothing, through the door itself or any scope
    _refused_on_every_door(webhook, C20_WORDS)

    # The scan, a run with no caller by design, is served as its rung's: the team, and the org
    for result in (scan[0], scan[1], scan[3], scan[4]):
        assert result['ok'], f'the scan was refused {result["op"]}: {result}'


# ==== The scope boundaries, as SQLite holds them =====================================


def _first_cell(result: Dict[str, Any]) -> Any:
    """The first column of the first row of a read the probe reported (rows as objects or as arrays)."""
    row = result['value']['rows'][0]
    return next(iter(row.values())) if isinstance(row, dict) else row[0]


def _open(doors: ReplicaServer, engine: ReplicaEngine, correlation_id: str) -> Dict[str, Any]:
    """One ``gw.open`` of the unscoped database door from ``engine``, as a node's NodeDatabase sends it."""
    arguments = {'instance': 'db-scopes', 'correlationId': correlation_id, 'door': 'database', 'scope': ''}
    body, _ = doors._run(answer(EngineRef(engine.id), 'gw.open', arguments))
    return body or {}


def test_a_sqlite_database_attaches_no_other_scopes_file(probe, tmp_path):
    """
    On OSS every scope is a SQLite file under one root; ATTACH must reach none of them.

    Bob (org B) keeps a row in his own database. Carol (org A) then names
    Bob's file in an ATTACH on her own: nothing of his is read, and a path
    no scope owns is not created either.
    """
    # Step 1: Bob's own database holds a row only he may read
    seed = [
        {'op': 'db.execute', 'sql': 'CREATE TABLE secrets (v TEXT)'},
        {'op': 'db.execute', 'sql': "INSERT INTO secrets VALUES ('bob only')"},
    ]
    bob_file = tmp_path / '.node-db' / 'org-b' / 'user-bob.sqlite'
    made = tmp_path / 'made-by-attach.sqlite'

    # Step 2: Carol attaches it (and a new path) to hers and reads through the alias
    steps = [
        {'op': 'db.execute', 'sql': f"ATTACH DATABASE '{bob_file.as_posix()}' AS o"},
        {'op': 'db.read', 'sql': 'SELECT v FROM o.secrets'},
        {'op': 'db.execute', 'sql': f"ATTACH DATABASE '{made.as_posix()}' AS w"},
    ]
    seeded, refused = probe([_call(PUBLICATION, seed, BOB), _call(PUBLICATION, steps, CAROL)])
    assert all(result['ok'] for result in seeded), seeded
    assert bob_file.exists(), 'the seed wrote no file where the resolver keeps a user database'

    # Every attach is refused, the read through the alias finds nothing, and no file was made
    assert not refused[0]['ok'] and not refused[2]['ok'], refused
    assert not refused[1]['ok'], refused
    assert 'bob only' not in json.dumps(refused)
    assert not made.exists()


def test_engine_level_work_of_a_request_engine_is_refused_and_a_self_driven_ones_is_served(doors):
    """
    An open with no correlationId is engine-level work, served only on a self-driven engine (C20).

    On a private engine one control holds, an empty correlationId names
    that control (``binding_control('')``). For a request source's engine
    that would be the owner's database with no caller, no C20 check and no
    credential limits: it is refused. A scan's engine is served as its rung's.
    """
    # A request source's private engine, held by its one control
    webhook = doors.engine().hold(TEAM_WEBHOOK)
    refused = _open(doors, webhook, '')
    assert 'handle' not in refused, f'engine-level work of a request engine was served: {refused}'
    assert (refused.get('error') or {}).get('class') == 'refused', refused

    # A scan's private engine: engine-level work is its rung's
    scan = doors.engine().hold(TEAM_SCAN)
    served = _open(doors, scan, '')
    assert served.get('handle'), f'engine-level work of a self-driven engine was refused: {served}'


def test_a_statement_chain_neither_writes_through_a_read_nor_runs_as_one_execute(probe):
    """
    As SQLite holds it: a ``;``-chain is refused whole, so a read never writes.

    (On PostgreSQL the same chain can end the read-only transaction or lift
    the statement timeout; Suite B pins that against a real database.)
    """
    # Step 1: a table with one row, then a chain through each path, then the count
    ops = [
        {'op': 'db.execute', 'sql': 'CREATE TABLE t (n INTEGER)'},
        {'op': 'db.execute', 'sql': 'INSERT INTO t VALUES (1)'},
        {'op': 'db.read', 'sql': 'SELECT 1; DELETE FROM t'},
        {'op': 'db.read', 'sql': 'SELECT 1; DELETE FROM t', 'generated': True},
        {'op': 'db.execute', 'sql': 'INSERT INTO t VALUES (2); DELETE FROM t'},
        {'op': 'db.read', 'sql': 'SELECT count(*) AS n FROM t'},
    ]
    report = probe([_call(PUBLICATION, ops, CAROL)])[0]
    assert report[0]['ok'] and report[1]['ok'], report

    # Every chain is refused, and the table still holds its one row
    for result in report[2:5]:
        assert not result['ok'], f'a statement chain ran: {result}'
    assert report[5]['ok'] and _first_cell(report[5]) == 1, report[5]


def test_the_probe_passes_a_reads_row_mode_and_asks_the_vector_door_for_its_count(probe):
    """
    The probe's own calls, as the rung suites use them: a read in ``rowMode: 'array'`` answers rows as lists, and
    ``vector.count`` answers the collection's row count (the door answers a count only when asked for one).
    """
    ops = [
        {'op': 'db.execute', 'sql': 'CREATE TABLE marks (v TEXT)'},
        {'op': 'db.execute', 'sql': "INSERT INTO marks VALUES ('kept')"},
        {'op': 'db.read', 'sql': 'SELECT v FROM marks', 'rowMode': 'array'},
        {'op': 'vector.ensure', 'collection': 'doors_count', 'dims': 3},
        {'op': 'vector.count', 'collection': 'doors_count'},
    ]
    report = probe([_call(PUBLICATION, ops, CAROL)])[0]
    for result in report:
        assert result['ok'], f'{result["op"]} failed: {result}'

    # The read's rows are lists; the count is a number (the new collection holds its setup row, if any)
    assert report[2]['value']['rows'] == [['kept']], report[2]
    assert isinstance(report[4]['value'], int), report[4]


def test_a_database_that_cannot_be_opened_is_named_without_its_place(probe, tmp_path):
    """
    As SQLite holds it: a target that cannot be opened is refused without its path.

    (On PostgreSQL the same failure carries libpq's host, port, role and
    database; Suite B pins that against a real database.)
    """
    # A directory where Nora's database file belongs: SQLite cannot open it
    blocked = tmp_path / '.node-db' / 'org-a' / 'user-nora.sqlite'
    blocked.mkdir(parents=True)

    ops = [{'op': 'db.execute', 'sql': 'SELECT 1'}, {'op': 'vector.info', 'collection': 'doors_probe'}]
    report = probe([_call(PUBLICATION, ops, NORA)])[0]

    # Refused, and nothing in what the node read names the file or the store root
    for result in report:
        assert not result['ok'], f'{result["op"]} opened a blocked target: {result}'
        text = json.dumps(result)
        for place in (str(tmp_path), tmp_path.as_posix(), '.node-db', 'user-nora'):
            assert place not in text, f'{result["op"]} named {place!r}: {result}'
