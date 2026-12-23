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
Suite A of the R7 leak tests: the database, vector and graph doors on every rung of a live OSS server.

The doors probe (``test_doors``) runs scripts against ``self.database``,
``self.vector`` and ``self.graph`` through every scope selection a node has
(the door itself, ``.scope('')``, ``@me``, ``@team``, ``.team``, ``@org``,
``.org`` and a team by name), in every kind of run:

- a request with a caller (a webhook) on every rung: the pipeline sent inline
  (on ``@me``, the caller's own), ``@me``, the team, ``@org`` and ``@public``;
- a run with no caller: a scan and a listener (``test_doors_source``), each
  sent inline (played) and run-now on every published rung.

Every write carries the run's nonce, the run and the selection. The test then
reads the OSS targets itself, the SQLite file of each owner under
``<store root>/.node-db/<org>/`` (``user-<uid>.sqlite``, ``team-<tid>.sqlite``,
``org.sqlite``; §7.3), and proves each marker landed in the
one file the scope table names and in no other (§7.8). It shows:

- owner selection per rung, for a request with a caller and for a run with
  none, on the database and vector doors (the vector door's queries need
  pgvector and are Suite B's; on SQLite only its owner selection is proven);
- every refusal of the scope table this server can stand up, one case each,
  by its class and its words, with nothing written anywhere;
- a run sees only its owner's rows, for each pair of rungs (Step 6d);
- the user, team and org targets of ``local`` are three files;
- the graph door is refused without a broker, with its sentence (C26);
- no database name, URL or folder reaches the engine's environment or its
  task file.

The scope grammar is the merged resolver's (``door_scope``; the doors
interface §1.2, where the merged code wins over §7.1): ``@me`` is a scope
word, and the ``@team`` word resolves on a person's run and a team
deployment with no caller. Both open cases are decided: a team
by its id (``=team/<tid>``) is a scope word, which the engine sends and the
server judges, and a person's own run with no caller may name a team by its
id, one the person is a member of (any team of the org for an org admin),
read live through the account's ``person_teams`` at each open. A team by
NAME on a run with no caller is still refused
(``CALLERLESS_TEAM_NAME_REFUSED``).

A standalone server has one user, one team and one org, every id ``local``.
The refusals that need a second caller, a caller with no team or a caller of
another org are in ``test_db_scopes.py``. The run deploys to every rung,
``@public`` included, so it only runs against a server on this machine, and
only on SQLite targets: a server with a broker serves Postgres, which is
Suite B's. It drops its tables and collections and removes its publications,
versions, controls and files when it ends.
"""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import time
import uuid
from contextlib import closing
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import pytest
import pytest_asyncio

from .test_rungs import LOCAL_HOSTS, NODE_ID, STRIPPED_DB_NAMES, Report, Rig, _pipeline, _store_root

# ==== Constants ==================================================================

#: Every way the run is called, in the server's order (``sent``: the pipeline sent inline, which runs on @me as
#: the caller's own), and the published rungs (each takes a run-now).
RUNGS = ('sent', 'me', 'team', 'org', 'public')
PUBLISHED_RUNGS = ('me', 'team', 'org', 'public')

#: The callerless sources (``test_doors_source``): a scan, and a listener.
SOURCE_KINDS = ('scan', 'listen')

#: The source's component id in the callerless pipelines.
SOURCE_ID = 'source_1'

#: Whose a run with no caller is, by the rung it was started from (§7.3): a
#: person's Play and ``@me`` run-now the person's, a team deployment the
#: team's, an ``@org`` deployment and an ``@public`` run-now the org's.
CALLERLESS_OWNER = {'sent': 'user', 'me': 'user', 'team': 'team', 'org': 'org', 'public': 'org'}

#: What each scope selection reaches in a request with a caller, on every rung (§7.3, row 1).
CALLER_SCOPES = {
    'door': 'user',
    "scope('')": 'user',
    '@me': 'user',
    '@team': 'team',
    '.team': 'team',
    '@org': 'org',
    '.org': 'org',
    'named': 'team',
}

#: What each scope selection reaches in a run with no caller, by its owner
#: (§7.3, rows 2 to 4, with the merged resolver's words); None is refused. The
#: ``@team`` WORD resolves on a person's run (its team layer, env_team) and a
#: team deployment (its own team), and is refused on an org deployment
#: (``door_scope._for_rung`` step 4): asserted unconditionally. A team NAME is
#: not here: it is refused on every rung (``CALLERLESS_TEAM_NAME_REFUSED``).
CALLERLESS_SCOPES = {
    'user': {
        'door': 'user',
        "scope('')": 'user',
        '@me': 'user',
        '@team': 'team',
        '.team': 'team',
        '@org': 'org',
        '.org': 'org',
    },
    'team': {
        'door': 'team',
        "scope('')": 'team',
        '@me': None,
        '@team': 'team',
        '.team': 'team',
        '@org': 'org',
        '.org': 'org',
    },
    'org': {
        'door': 'org',
        "scope('')": 'org',
        '@me': None,
        '@team': None,
        '.team': None,
        '@org': 'org',
        '.org': 'org',
    },
}

#: The words of each refusal a run with no caller gives, by selection (``door_scope._for_rung``).
CALLERLESS_REFUSAL_WORDS = {
    '@me': 'has no user',
    '@team': 'has no team',
    '.team': 'has no team',
}

#: What every scope-word refusal of the server names: the words a node may write (``door_scope._WORDS``).
SCOPE_WORDS = '@me, @team, @org, @<team name> or =team/<tid>'

#: What every scope-word refusal of the engine names, before anything is sent (``doors._SCOPE_WORDS``).
ENGINE_SCOPE_WORDS = '@me, @team, @org, @<team name> or =team/<team id>'

#: The graph door's refusal on a server with no broker (§7.7, C26).
GRAPH_REFUSAL = 'the graph door needs Postgres with Apache AGE; set RR_DB_BROKER_URL and RR_DB_BROKER_TOKEN'

#: Database settings no engine's environment may name (§7.4): the
#: plumbing the server strips by name, and the broker under both spellings.
DB_ENV_NAMES = STRIPPED_DB_NAMES | {
    'RR_DB_BROKER_URL',
    'RR_DB_BROKER_TOKEN',
    'ROCKETRIDE_DB_BROKER_URL',
    'ROCKETRIDE_DB_BROKER_TOKEN',
}

#: The operations each scope selection runs, per door, in the marker scripts.
MARKER_OPS = ('db.create', 'db.insert', 'db.read', 'vector.ensure', 'vector.upsert', 'vector.count', 'graph.info')

#: The OSS database folder under the store root (§7.3, §7.7).
NODE_DB = '.node-db'

#: Seconds a callerless run has to leave its report.
REPORT_WAIT = 180.0

#: The dimensions of the probe's vector collection (the embedding is a marker, not a meaning).
DIMS = 3

#: Every test here shares the module's deployment: one worker, one event loop.
pytestmark = [pytest.mark.asyncio(loop_scope='module'), pytest.mark.xdist_group('test_doors')]


# ==== A script whose results are found by label ===================================


class Script:
    """
    A probe script, each operation under a label, and its report's results by the same labels.
    """

    def __init__(self) -> None:
        """Start empty."""
        self.ops: List[Dict[str, Any]] = []
        self.labels: List[Tuple[str, str]] = []

    def add(self, label: Tuple[str, str], op: Dict[str, Any]) -> None:
        """
        Add one operation.

        Args:
            label: ``(operation, selection)``: what finds its result.
            op: The probe operation.
        """
        self.labels.append(label)
        self.ops.append(op)

    def text(self, report_to: Optional[str] = None) -> str:
        """The script as the probe reads it; a run with no caller names where its report goes."""
        script: Dict[str, Any] = {'ops': self.ops}
        if report_to:
            script['reportTo'] = report_to
        return json.dumps(script)

    def results(self, report: Report) -> Dict[Tuple[str, str], Dict[str, Any]]:
        """Each operation's result, by its label."""
        assert len(report.results) == len(self.ops), f'{len(report.results)} results for {len(self.ops)} operations'
        return dict(zip(self.labels, report.results))


def _ok(result: Dict[str, Any], what: str) -> Any:
    """The value of an operation that must have succeeded."""
    assert result['ok'], f'{what}: {result["op"]} was refused: {result.get("error")}'
    return result['value']


def _refused(result: Dict[str, Any], what: str) -> str:
    """The error of an operation that must have been refused."""
    assert not result['ok'], f'{what}: {result["op"]} was ALLOWED: {result}'
    return result['error']


# ==== The rig ====================================================================


class DoorsRig(Rig):
    """
    The rung test's rig, with the callerless pipes and the OSS database targets on disk.

    ``main`` (webhook -> probe -> response) serves the requests with a caller.
    One callerless pipe per source kind and rung, each carrying its own
    script, serves the runs with no caller: ``sent`` plays it inline, every
    other rung runs its deployment now.
    """

    def __init__(self, client: Any, store: Path, nonce: str):
        """
        Hold the run's handles; the fixture fills in identity and the pipes.

        Args:
            client: A connected RocketRideClient.
            store: The account store's root on disk.
            nonce: In every table, collection, marker, path and project id this run writes.
        """
        super().__init__(client, store, nonce)
        #: The run's table and collection, in every target it reaches.
        self.table = f'doors_probe_{nonce}'
        self.rows_table = f'doors_rows_{nonce}'
        self.collection = f'doors_vec_{nonce}'
        #: Per callerless pipe, its script; per (kind, rung), the run's outcome once it ran.
        self.scripts: Dict[str, Tuple[Script, str]] = {}
        self._callerless: Dict[Tuple[str, str], Tuple[Report, Dict[Tuple[str, str], Dict[str, Any]], str]] = {}

    # ---- Names ---------------------------------------------------------------

    def marker(self, run: str, selection: str) -> str:
        """The marker one run writes through one selection: in every target it reaches, found nowhere else."""
        return f'{self.nonce}|{run}|{selection}'

    def row_marker(self, run: str) -> str:
        """The row one run writes through its unscoped door for the owner-isolation check."""
        return f'{self.nonce}|rows|{run}'

    def selections(self) -> Dict[str, Dict[str, Any]]:
        """Every scope selection a node has, as the probe's ``scope`` or ``accessor`` key."""
        return {
            'door': {},
            "scope('')": {'scope': ''},
            '@me': {'scope': '@me'},
            '@team': {'scope': '@team'},
            '.team': {'accessor': 'team'},
            '@org': {'scope': '@org'},
            '.org': {'accessor': 'org'},
            'named': {'scope': f'@{self.team_name}'},
        }

    # ---- Scripts -------------------------------------------------------------

    def marker_ops(self, script: Script, run: str, selection: str, keys: Dict[str, Any]) -> None:
        """
        One marker through one selection on all three doors: a table row, a chunk, a graph call.

        Args:
            script: The script to add to.
            run: The run's name, in its markers.
            selection: The selection's label.
            keys: Its ``scope`` or ``accessor`` key.
        """
        marker = self.marker(run, selection)
        table, collection = self.table, self.collection
        create = f'CREATE TABLE IF NOT EXISTS {table} (marker TEXT NOT NULL)'
        script.add(('db.create', selection), {'op': 'db.execute', 'sql': create, **keys})
        insert = f'INSERT INTO {table} (marker) VALUES ($1)'
        script.add(('db.insert', selection), {'op': 'db.execute', 'sql': insert, 'params': [marker], **keys})
        select = f'SELECT marker FROM {table} WHERE marker = $1'
        script.add(('db.read', selection), {'op': 'db.read', 'sql': select, 'params': [marker], **keys})
        script.add(
            ('vector.ensure', selection), {'op': 'vector.ensure', 'collection': collection, 'dims': DIMS, **keys}
        )
        chunk = {
            'objectId': marker,
            'chunkId': 0,
            'content': marker,
            'embedding': [1.0, 0.0, 0.0],
            'parent': '/doors-probe',
            'nodeId': NODE_ID,
            'permissionId': 0,
            'isTable': False,
            'tableId': 0,
        }
        script.add(
            ('vector.upsert', selection), {'op': 'vector.upsert', 'collection': collection, 'chunks': [chunk], **keys}
        )
        script.add(('vector.count', selection), {'op': 'vector.count', 'collection': collection, **keys})
        script.add(('graph.info', selection), {'op': 'graph.info', **keys})

    def rows_ops(self, script: Script, run: str) -> None:
        """
        The owner-isolation check of one run: a row through the unscoped door, then every row of the table it sees.

        Args:
            script: The script to add to.
            run: The run's name, in its row.
        """
        table = self.rows_table
        create = f'CREATE TABLE IF NOT EXISTS {table} (marker TEXT NOT NULL)'
        script.add(('rows.create', 'door'), {'op': 'db.execute', 'sql': create})
        insert = f'INSERT INTO {table} (marker) VALUES ($1)'
        script.add(('rows.insert', 'door'), {'op': 'db.execute', 'sql': insert, 'params': [self.row_marker(run)]})
        script.add(('rows.read', 'door'), {'op': 'db.read', 'sql': f'SELECT marker FROM {table}', 'maxRows': 250})

    def callerless_script(self, kind: str, rung: str) -> Tuple[Script, str]:
        """
        The script one callerless run carries: every selection's marker, its rows, the engine's environment and task file.

        Args:
            kind: ``scan`` or ``listen``.
            rung: The rung it runs on.

        Returns:
            ``(script, reportTo)``.
        """
        run = f'{kind}-{rung}'
        script = Script()
        for selection, keys in self.selections().items():
            self.marker_ops(script, run, selection, keys)
        self.rows_ops(script, run)
        script.add(('processEnv', ''), {'op': 'processEnv'})
        script.add(('taskFile', ''), {'op': 'taskFile'})
        return script, f'{self.folder}/{run}.json'

    def build_callerless(self) -> None:
        """One pipe per source kind and rung, each with its own script and project, once identity is known."""
        for kind in SOURCE_KINDS:
            for rung in RUNGS:
                name = f'{kind}_{rung}'
                script, report_to = self.callerless_script(kind, rung)
                self.scripts[name] = (script, report_to)
                self.projects[name] = f'doorsdb_{kind}_{rung}_{self.nonce}'
                self.pipes[name] = _source_pipeline(self.projects[name], kind, script.text(report_to))

    # ---- Runs with no caller -------------------------------------------------

    async def callerless(self, kind: str, rung: str) -> Tuple[Report, Dict[Tuple[str, str], Dict[str, Any]], str]:
        """
        Run one callerless pipe once (later calls answer from the first) and read the report it left.

        Args:
            kind: ``scan`` or ``listen``.
            rung: ``sent`` plays it inline; another rung runs its deployment now.

        Returns:
            ``(report, results by label, the owner kind whose .node-storage the report landed in)``.
        """
        # Step 1: one run per pipe for the whole module
        key = (kind, rung)
        if key in self._callerless:
            return self._callerless[key]
        name = f'{kind}_{rung}'
        script, report_to = self.scripts[name]

        # Step 2: started with no caller: a Play of the pipe, or the deployment's run-now
        if rung == 'sent':
            started = await self.client.use(pipeline=self.pipes[name])
        else:
            started = await self.client.deploy.run(self.projects[name], SOURCE_ID, self.audience(rung))
        token = started.get('token') if isinstance(started, dict) else None
        if token:
            self.tokens.add(token)

        # Step 3: the report the probe left; a listener then runs until it is stopped
        try:
            landed, text = await self._report(report_to, f'{kind} on @{rung}')
        finally:
            if kind == 'listen' and token:
                try:
                    await self.client.terminate(token)
                except Exception:  # noqa: BLE001 - the teardown ends it again
                    pass

        report = Report(f'{kind}@{rung}', {'text': [text]})
        outcome = (report, script.results(report), landed)
        self._callerless[key] = outcome
        return outcome

    async def _report(self, path: str, what: str) -> Tuple[str, str]:
        """
        Wait for a callerless run's report in the .node-storage of whichever owner it landed with.

        Args:
            path: The script's ``reportTo``.
            what: The run, for the failure.

        Returns:
            ``(owner kind, the report's text)``.
        """
        deadline = time.monotonic() + REPORT_WAIT
        while time.monotonic() < deadline:
            for kind in ('user', 'team', 'org'):
                candidate = self.node_storage(kind) / path
                if not candidate.is_file():
                    continue
                # The probe may still be writing it: on Windows the file cannot be opened then, and elsewhere it
                # may hold part of the report. Either way it has not landed yet
                try:
                    text = candidate.read_text(encoding='utf-8')
                    json.loads(text)
                except (OSError, ValueError):
                    continue
                return kind, text
            await asyncio.sleep(0.5)
        pytest.fail(f'{what}: no report at {path} after {REPORT_WAIT:.0f}s')

    # ---- The targets on disk -------------------------------------------------

    def targets(self) -> Dict[str, Path]:
        """The OSS file of each owner kind of the run's identity (§7.3)."""
        folder = self.store / NODE_DB / self.org
        return {
            'user': folder / f'user-{self.user}.sqlite',
            'team': folder / f'team-{self.team}.sqlite',
            'org': folder / 'org.sqlite',
        }

    @staticmethod
    def _column(path: Path, table: str, column: str) -> List[str]:
        """
        One column of one table of a target file, read-only; nothing when the file or the table is absent.

        Args:
            path: The SQLite file.
            table: The table (or the vector collection, which is a table of that name).
            column: The column.

        Returns:
            Its values.
        """
        if not path.is_file():
            return []
        with closing(sqlite3.connect(f'file:{path.as_posix()}?mode=ro', uri=True, timeout=10)) as db:
            found = db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)).fetchone()
            if found is None:
                return []
            return [str(row[0]) for row in db.execute(f'SELECT {column} FROM {table}')]  # noqa: S608 - the run's own name

    def holders(self, marker: str, *, vector: bool = False) -> List[str]:
        """
        Every owner kind whose target holds a marker: exactly one, or none for a refused write.

        Args:
            marker: The marker.
            vector: True for the vector collection's chunks, False for the table's rows.

        Returns:
            The kinds, sorted.
        """
        table, column = (self.collection, 'content') if vector else (self.table, 'marker')
        found = []
        for kind, path in self.targets().items():
            values = self._column(path, table, column)
            if marker in values:
                # Exactly once in its target, too
                assert values.count(marker) == 1, f'{marker} is in the {kind} target {values.count(marker)} times'
                found.append(kind)
        return sorted(found)

    def row_holders(self, marker: str) -> List[str]:
        """Every owner kind whose target holds an owner-isolation row."""
        return sorted(
            kind for kind, path in self.targets().items() if marker in self._column(path, self.rows_table, 'marker')
        )

    # ---- Teardown ------------------------------------------------------------

    async def drop_targets(self) -> None:
        """Drop the run's tables and collection from the three targets a caller reaches."""
        ops: List[Dict[str, Any]] = []
        for word in ('', '@team', '@org'):
            for table in (self.table, self.rows_table):
                ops.append({'op': 'db.execute', 'sql': f'DROP TABLE IF EXISTS {table}', 'scope': word})
            ops.append({'op': 'vector.drop', 'collection': self.collection, 'scope': word})
        try:
            await self.call('sent', ops)
        except Exception:  # noqa: BLE001 - best effort; the tables carry the nonce
            pass


def _source_pipeline(project_id: str, kind: str, script: str) -> Dict[str, Any]:
    """
    A callerless pipeline: the probe's scan or listener source feeds the probe one script.

    Args:
        project_id: The pipe's own project id.
        kind: ``scan`` or ``listen``.
        script: The script the source sends.

    Returns:
        The pipeline; the probe leaves its report in the script's ``reportTo``.
    """
    provider = f'rocketride.test_doors_{kind}'
    return {
        'schema': 2,
        'name': f'Doors probe, {kind} with no caller',
        'project_id': project_id,
        'source': SOURCE_ID,
        'components': [
            {
                'id': SOURCE_ID,
                'provider': provider,
                'config': {'mode': 'Source', 'type': provider, 'parameters': {'script': script}},
            },
            {
                'id': NODE_ID,
                'provider': 'rocketride.test_doors',
                'config': {'label': 'doors'},
                'input': [{'lane': 'text', 'from': SOURCE_ID}],
            },
        ],
    }


async def _connect() -> Tuple[Any, str]:
    """
    A connected client of a server on this machine, or a skip.

    Returns:
        ``(client, uri)``.
    """
    from rocketride import RocketRideClient

    # Opt-in on an explicit server: the doors suite deploys probes, publishes to @public and writes databases there
    uri = os.getenv('ROCKETRIDE_URI', '')
    if not uri or os.getenv('RR_TEST_LIVE_SERVER') != '1':
        pytest.skip(
            'set ROCKETRIDE_URI to a test server and RR_TEST_LIVE_SERVER=1 to run (the nodes:test bracket sets both)'
        )
    if urlparse(uri).hostname not in LOCAL_HOSTS:
        pytest.skip(f'{uri} is not on this machine; the doors suite deploys to @public')
    client = RocketRideClient(uri=uri, auth=os.getenv('ROCKETRIDE_APIKEY', 'MYAPIKEY'))
    try:
        await client.connect()
    except Exception as e:  # noqa: BLE001 - no server is a skip, not a failure
        pytest.skip(f'no server at {uri}: {e}')
    return client, uri


@pytest_asyncio.fixture(scope='module', loop_scope='module')
async def rig(tmp_path_factory):
    """
    The deployed probes: ``main`` on every published rung, each callerless pipe on its own rung.

    Skips without a local server, and on a server whose doors serve Postgres (a broker): Suite A reads SQLite.
    """
    # Step 1: a server on this machine, and a store on its disk
    store = _store_root()
    client, _ = await _connect()
    probe = DoorsRig(client, store, uuid.uuid4().hex[:12])
    try:
        # Step 2: the sent pipeline first; its caller names the user, team, org and the
        # developer id, and the database door names its dialect
        first = await probe.call('sent', [{'op': 'report'}, {'op': 'db.dialect'}])
        caller = first.value(0)['caller']
        probe.user, probe.team, probe.org = caller['userId'], caller['teamId'], caller['orgId']
        probe.developer = caller['address'].split('.', 1)[0]
        dialect = first.value(1)
        if dialect != 'sqlite':
            pytest.skip(f'the doors serve {dialect!r} here (a broker is configured): Suite A reads SQLite targets')

        # Step 3: the default team's NAME, which a named-team scope spells
        teams = ((client.get_account_info() or {}).get('organization') or {}).get('teams') or []
        probe.team_name = next(str(team.get('name')) for team in teams if team.get('id') == probe.team)
        probe.build_callerless()

        # Step 4: main on every published rung; each callerless pipe on its own rung only
        folder = tmp_path_factory.mktemp('test_db_doors')
        # A pipe goes live only with a real README
        (folder / 'README.md').write_text(
            '# Database doors probe\n\nCalls each database door and reports what it saw.\n', encoding='utf-8'
        )
        published = {'main': ('team', 'org', 'public')}
        published.update({f'{kind}_{rung}': (rung,) for kind in SOURCE_KINDS for rung in PUBLISHED_RUNGS})
        for pipe, rungs in published.items():
            pipe_path = folder / f'{pipe}.pipe'
            pipe_path.write_text(json.dumps(probe.pipes[pipe], indent=2), encoding='utf-8')
            added = await client.deploy.add_pipe(str(pipe_path), comment='doors suite A', deploy_to='@me')
            probe.versions[pipe] = int(added['artifact']['version'])
            for rung in rungs:
                if rung != 'me':
                    await client.deploy.deploy(probe.projects[pipe], probe.versions[pipe], probe.audience(rung))
        yield probe
    finally:
        await probe.drop_targets()
        await probe.cleanup()
        await client.disconnect()


# ==== Owner selection: a request with a caller ====================================


@pytest.mark.parametrize('rung', RUNGS)
async def test_a_request_reaches_the_scope_each_selection_names(rig, rung):
    """§7.3 row 1: on every rung, each selection reaches the caller's own, default team or org, and nothing else."""
    # One marker through every selection on all three doors
    run = f'request-{rung}'
    script = Script()
    for selection, keys in rig.selections().items():
        rig.marker_ops(script, run, selection, keys)
    results = script.results(await rig.call(rung, script.ops))

    for selection, kind in CALLER_SCOPES.items():
        what, marker = f'@{rung} {selection}', rig.marker(run, selection)

        # The database door wrote and read back its row; the vector door counted its chunk
        for op in MARKER_OPS[:-1]:
            _ok(results[(op, selection)], what)
        assert _ok(results[('db.read', selection)], what)['rows'] == [{'marker': marker}], what
        assert _ok(results[('vector.count', selection)], what) >= 1, what

        # The graph door resolved the same scope and refused only for want of a broker (C26)
        assert GRAPH_REFUSAL in _refused(results[('graph.info', selection)], what), what

        # On disk: the row and the chunk in exactly the target the table names
        assert rig.holders(marker) == [kind], what
        assert rig.holders(marker, vector=True) == [kind], what


async def test_the_three_owner_kinds_of_local_are_three_files(rig):
    """The user, team and org targets of one ``local`` identity are three files, each holding only its own."""
    # A row through each kind; every id on this server is the same, the kind keeps them apart
    run = 'kinds'
    script = Script()
    for selection in ('door', '@team', '@org'):
        rig.marker_ops(script, run, selection, rig.selections()[selection])
    results = script.results(await rig.call('sent', script.ops))
    for selection in ('door', '@team', '@org'):
        _ok(results[('db.insert', selection)], selection)

    # Three distinct files, each with its own marker only
    targets = rig.targets()
    assert len({path.name for path in targets.values()}) == 3
    for kind, selection in (('user', 'door'), ('team', '@team'), ('org', '@org')):
        assert targets[kind].is_file(), f'no {kind} target at {targets[kind]}'
        assert rig.holders(rig.marker(run, selection)) == [kind]


# ==== Owner selection: runs with no caller =========================================


@pytest.mark.parametrize('rung', RUNGS)
@pytest.mark.parametrize('kind', SOURCE_KINDS)
async def test_a_run_with_no_caller_reaches_its_rungs_owner(rig, kind, rung):
    """§7.3 rows 2 to 4 (§7.8 C1 to C5): a scan or a listener reaches its rung's owner; what the rung has not is refused."""
    report, results, landed = await rig.callerless(kind, rung)
    owner, run = CALLERLESS_OWNER[rung], f'{kind}-{rung}'

    # The unscoped files door left the report with the same owner
    assert landed == owner, f'{kind} on @{rung}: the report landed with the {landed}, not the {owner}'

    for selection, expected in CALLERLESS_SCOPES[owner].items():
        what, marker = f'{kind} on @{rung}, {selection}', rig.marker(run, selection)
        if expected is None:
            # Refused on every door, by the resolver, and written nowhere
            for op in MARKER_OPS:
                assert _refused(results[(op, selection)], what).startswith('DoorRefused: '), what
            assert rig.holders(marker) == [] and rig.holders(marker, vector=True) == [], what
        else:
            for op in MARKER_OPS[:-1]:
                _ok(results[(op, selection)], what)
            assert GRAPH_REFUSAL in _refused(results[('graph.info', selection)], what), what
            assert rig.holders(marker) == [expected], what
            assert rig.holders(marker, vector=True) == [expected], what


# ==== Every refusal of the scope table ============================================

#: One case per refusal this server can stand up (§7.3 and §7.1's word list, with
#: the merged grammar): the run, the word (or a callerless run's selection),
#: the refusal's class, and the words it must carry.
REFUSALS = {
    # Row 1: a team name the caller is no member of (none exists by that name in the org)
    'request-team-of-nobody': ('request', '@not-a-team-{nonce}', 'DoorRefused', 'not a member'),
    # §7.1: words that are no storage scope, refused by the server's resolver
    'request-word-spec': ('request', '@spec', 'DoorRefused', SCOPE_WORDS),
    'request-word-public': ('request', '@public', 'DoorRefused', SCOPE_WORDS),
    'request-word-user': ('request', '@user', 'DoorRefused', SCOPE_WORDS),
    # §7.1: identities but a team's, and paths, refused by the door before anything is sent
    # (=team/<tid> is a scope word: its own case below, test_a_team_named_by_id)
    'request-identity-user': ('request', '=user/{user}', 'DoorError', "the one id a scope word names is a team's"),
    'request-identity-org': ('request', '=org/{org}', 'DoorError', "the one id a scope word names is a team's"),
    'request-path': ('request', '@team/x', 'DoorError', ENGINE_SCOPE_WORDS),
    'request-bare-word': ('request', 'team', 'DoorError', ENGINE_SCOPE_WORDS),
    # Row 3: a team deployment has no user
    'team-deployment-me': ('scan-team', '@me', 'DoorRefused', CALLERLESS_REFUSAL_WORDS['@me']),
    # Row 4: an org deployment has no user and no team
    'org-deployment-me': ('scan-org', '@me', 'DoorRefused', CALLERLESS_REFUSAL_WORDS['@me']),
    'org-deployment-team': ('scan-org', '@team', 'DoorRefused', CALLERLESS_REFUSAL_WORDS['@team']),
    'org-deployment-team-accessor': ('scan-org', '.team', 'DoorRefused', CALLERLESS_REFUSAL_WORDS['.team']),
    # Row 4 (§7.8 C5): an @public run-now is the org's
    'public-run-now-team': ('scan-public', '@team', 'DoorRefused', CALLERLESS_REFUSAL_WORDS['@team']),
    # The same rows through the listener
    'listener-team-deployment-me': ('listen-team', '@me', 'DoorRefused', CALLERLESS_REFUSAL_WORDS['@me']),
    'listener-org-deployment-team': ('listen-org', '@team', 'DoorRefused', CALLERLESS_REFUSAL_WORDS['@team']),
}


@pytest.mark.parametrize('case', sorted(REFUSALS))
async def test_every_scope_refusal_names_its_reason_and_writes_nothing(rig, case):
    """Each refusal of §7.3 this server can stand up, on all three doors: its class, its words, nothing written."""
    run, word, cls, words = REFUSALS[case]

    # Step 1: the outcome: a request naming the word on the sent pipeline, or the callerless run's own selection
    if run == 'request':
        selection = 'refused'
        scope = word.format(nonce=rig.nonce, team=rig.team, user=rig.user, org=rig.org)
        script = Script()
        rig.marker_ops(script, case, selection, {'scope': scope})
        results = script.results(await rig.call('sent', script.ops))
        marker = rig.marker(case, selection)
    else:
        kind, rung = run.split('-', 1)
        selection = word
        _, results, _ = await rig.callerless(kind, rung)
        marker = rig.marker(run, selection)

    # Step 2: every door refused it, with the class and the words of its reason
    for op in MARKER_OPS:
        error = _refused(results[(op, selection)], f'{case} {op}')
        assert error.startswith(f'{cls}: '), f'{case} {op}: {error}'
        assert words in error, f'{case} {op}: {error}'

    # Step 3: nothing of it in any target
    assert rig.holders(marker) == [] and rig.holders(marker, vector=True) == []


async def test_a_team_named_by_id(rig):
    """§7.1 ``=team/<tid>``: the caller's team by id reaches its target, as @team and its name do.

    The engine sends the word as written (``doors._scope_word``) and the
    server resolves it (``door_scope._team_id``, ``team_root`` by id).
    """
    script = Script()
    rig.marker_ops(script, 'team-by-id', 'by-id', {'scope': f'=team/{rig.team}'})
    results = script.results(await rig.call('sent', script.ops))
    marker = rig.marker('team-by-id', 'by-id')

    for op in MARKER_OPS[:-1]:
        _ok(results[(op, 'by-id')], f'=team/<tid> {op}')
    assert rig.holders(marker) == ['team'] and rig.holders(marker, vector=True) == ['team']


#: A team NAME on a run with no caller is refused on every rung: the
#: server resolves a person's callerless run's team by ID only
#: (``=team/<tid>`` of a team the person is a member of, read
#: live through ``person_teams``), and a team name there stays the merged
#: refusal ("a run with no caller resolves no team name":
#: ``door_scope._for_rung`` step 7). §7.3 would accept a member's team by
#: name on a person's run and a team deployment's own team, and refuse it on
#: an org deployment (C17); False expects that. Only
#: ``test_a_run_with_no_caller_names_a_team`` depends on it; the ``@team``
#: WORD is asserted unconditionally (``CALLERLESS_SCOPES``).
CALLERLESS_TEAM_NAME_REFUSED = True

#: What the team's NAME reaches in a run with no caller under §7.3, by owner:
#: on this server the name is the person's team and the team deployment's own.
CALLERLESS_NAMED_BY_PLAN = {'user': 'team', 'team': 'team', 'org': None}


@pytest.mark.parametrize('rung', RUNGS)
@pytest.mark.parametrize('kind', SOURCE_KINDS)
async def test_a_run_with_no_caller_names_a_team(rig, kind, rung):
    """§7.3 rows 2 to 4, a team NAME: refused (a callerless run names a team by id only), or the plan's team (C17)."""
    _, results, _ = await rig.callerless(kind, rung)
    owner, what = CALLERLESS_OWNER[rung], f'{kind} on @{rung}, a team name'
    marker = rig.marker(f'{kind}-{rung}', 'named')
    expected = None if CALLERLESS_TEAM_NAME_REFUSED else CALLERLESS_NAMED_BY_PLAN[owner]

    if expected is None:
        # Refused on every door, and written nowhere; the merged code's words when it is the merged rule
        for op in MARKER_OPS:
            error = _refused(results[(op, 'named')], what)
            assert error.startswith('DoorRefused: '), f'{what} {op}: {error}'
            if CALLERLESS_TEAM_NAME_REFUSED:
                assert 'resolves no team name' in error, f'{what} {op}: {error}'
        assert rig.holders(marker) == [] and rig.holders(marker, vector=True) == [], what
    else:
        # The plan's team: its target, and the graph door refused only for want of a broker
        for op in MARKER_OPS[:-1]:
            _ok(results[(op, 'named')], what)
        assert GRAPH_REFUSAL in _refused(results[('graph.info', 'named')], what), what
        assert rig.holders(marker) == [expected] and rig.holders(marker, vector=True) == [expected], what


@pytest.mark.parametrize('rung', ('sent', 'team'))
async def test_the_graph_door_is_refused_without_a_broker(rig, rung):
    """§7.7, C26: every graph operation, through every scope a caller has, refused with the broker sentence."""
    ops = []
    for word in ('', '@me', '@team', '@org'):
        ops += [
            {'op': 'graph.graphs', 'scope': word},
            {'op': 'graph.ensure', 'graph': 'rocketride', 'scope': word},
            {'op': 'graph.query', 'cypher': 'MATCH (n) RETURN n LIMIT 1', 'scope': word},
            {'op': 'graph.explain', 'cypher': 'MATCH (n) RETURN n', 'scope': word},
            {'op': 'graph.schema', 'scope': word},
            {'op': 'graph.info', 'scope': word},
        ]
    report = await rig.call(rung, ops)
    for index, op in enumerate(ops):
        error = report.refusal(index)
        assert error.startswith('DoorRefused: ') and GRAPH_REFUSAL in error, f'@{rung} {op}: {error}'


# ==== A run sees only its owner's rows ============================================


async def test_each_run_sees_only_its_owners_rows(rig):
    """
    Step 6d: for each pair of rungs, a run's unscoped door sees its own owner's rows and never another owner's.

    The runs: a request with a caller on every rung (the caller's own), and a
    scan and a listener on every rung (the rung's owner). Each writes one row
    through its unscoped door and reads the whole table back through it.
    """
    # Step 1: the runs with no caller (each ran once for the module), then a request on every rung
    seen: Dict[str, Tuple[str, List[str]]] = {}
    for kind in SOURCE_KINDS:
        for rung in RUNGS:
            _, results, _ = await rig.callerless(kind, rung)
            rows = _ok(results[('rows.read', 'door')], f'{kind} on @{rung}')['rows']
            seen[f'{kind}-{rung}'] = (CALLERLESS_OWNER[rung], [row['marker'] for row in rows])
    for rung in RUNGS:
        script = Script()
        rig.rows_ops(script, f'request-{rung}')
        results = script.results(await rig.call(rung, script.ops))
        rows = _ok(results[('rows.read', 'door')], f'request on @{rung}')['rows']
        seen[f'request-{rung}'] = ('user', [row['marker'] for row in rows])

    # Step 2: every pair of runs: a run sees its own row, and never a row of a run of another owner
    for run, (owner, rows) in seen.items():
        assert rig.row_marker(run) in rows, f'{run} does not see its own row'
        for other, (other_owner, _) in seen.items():
            if other_owner != owner:
                assert rig.row_marker(other) not in rows, f'{run} ({owner}) sees the row of {other} ({other_owner})'

    # Step 3: on disk, each row in its owner's file only
    for run, (owner, _) in seen.items():
        assert rig.row_holders(rig.row_marker(run)) == [owner], run


# ==== The database door itself ====================================================


async def test_the_database_door_keeps_its_transaction_and_reports_no_statement(rig):
    """
    The database door's methods on SQLite: a transaction, its savepoint reads, a failed explain inside it.

    A generated query is refused while the transaction is open, and a
    statement the database refuses carries R10's kind and never the statement.
    """
    table, marker, other = rig.table, rig.marker('tx', 'rolled-back'), rig.marker('tx', 'committed')
    missing = f'no_such_table_{rig.nonce}'
    select = f'SELECT marker FROM {table} WHERE marker = $1'
    report = await rig.call(
        'sent',
        [
            {'op': 'db.dialect'},
            {'op': 'db.execute', 'sql': f'CREATE TABLE IF NOT EXISTS {table} (marker TEXT NOT NULL)'},
            {'op': 'db.begin'},
            {'op': 'db.inTransaction'},
            {'op': 'db.execute', 'sql': f'INSERT INTO {table} (marker) VALUES ($1)', 'params': [marker]},
            {'op': 'db.read', 'sql': select, 'params': [marker]},
            {'op': 'db.explain', 'sql': f'SELECT * FROM {missing}'},
            {'op': 'db.read', 'sql': select, 'params': [marker]},
            {'op': 'db.read', 'sql': select, 'params': [marker], 'generated': True},
            {'op': 'db.rollback'},
            {'op': 'db.inTransaction'},
            {'op': 'db.read', 'sql': select, 'params': [marker]},
            {'op': 'db.begin'},
            {'op': 'db.execute', 'sql': f'INSERT INTO {table} (marker) VALUES ($1)', 'params': [other]},
            {'op': 'db.commit'},
            {'op': 'db.read', 'sql': select, 'params': [other], 'rowMode': 'array'},
            {'op': 'db.schema', 'tables': [table], 'refresh': True},
            {'op': 'db.execute', 'sql': f'SELECT * FROM {missing} WHERE marker = $1', 'params': [marker]},
            {'op': 'db.close'},
            {'op': 'db.close'},
        ],
    )

    # The dialect, the transaction and its savepoint read of its own write
    assert report.value(0) == 'sqlite'
    assert report.value(3) is True
    assert report.value(4)['affected_rows'] == 1
    assert report.value(5)['rows'] == [{'marker': marker}]

    # A failed validation answers, and the transaction still holds its write
    assert report.value(6)['valid'] is False
    assert report.value(7)['rows'] == [{'marker': marker}]

    # A generated query is refused while the transaction is open
    assert report.refusal(8).startswith('DoorQueryError: ') and report.results[8]['kind'] == 'generated_in_transaction'

    # Rolled back: gone; committed: there
    assert report.value(10) is False
    assert report.value(11)['rows'] == []
    assert report.value(15)['rows'] == [[other]]

    # The schema names the table and its column
    columns = report.value(16)['tables'][table]
    assert [column['name'] for column in columns] == ['marker']

    # A refused statement: R10's kind, the database's words, never the statement or its values
    error = report.refusal(17)
    assert error.startswith('DoorQueryError: ') and report.results[17]['kind'] == 'query', error
    assert 'SELECT' not in error and marker not in error, error

    # Closing is idempotent
    report.value(18)
    report.value(19)


# ==== Nothing of a database in the engine =========================================


def _no_database_names(names: List[str], task_file: Dict[str, Any], what: str) -> None:
    """Assert an engine's environment names no database setting and its task file holds no database marker."""
    upper = {name.upper() for name in names}
    assert upper.isdisjoint(DB_ENV_NAMES), f'{what}: {sorted(upper & DB_ENV_NAMES)}'
    assert not [name for name in upper if 'DSN' in name], f'{what}: a DSN setting in the environment'
    assert task_file['markers'] == [], f'{what}: the task file holds {task_file["markers"]}'


@pytest.mark.parametrize('rung', RUNGS)
async def test_an_engine_that_used_the_doors_holds_no_database_name(rig, rung):
    """After the doors were used, the engine's environment and task file name no database, DSN or folder."""
    report = await rig.call(rung, [{'op': 'db.dialect'}, {'op': 'processEnv'}, {'op': 'taskFile'}])
    report.value(0)
    _no_database_names(report.value(1), report.value(2), f'@{rung}')


@pytest.mark.parametrize('rung', RUNGS)
@pytest.mark.parametrize('kind', SOURCE_KINDS)
async def test_a_callerless_engine_holds_no_database_name(rig, kind, rung):
    """For the runs with no caller too: their engines' environment and task file name no database either."""
    _, results, _ = await rig.callerless(kind, rung)
    what = f'{kind} on @{rung}'
    _no_database_names(_ok(results[('processEnv', '')], what), _ok(results[('taskFile', '')], what), what)


# ==== A bucket store with no broker ===============================================


@pytest.mark.requires_server  # connects by itself, through no fixture: --tasks-only keeps it by this marker
async def test_a_bucket_store_without_a_broker_refuses_the_database_door():
    """§7.7: on an s3:// or azure:// store with no broker, the database door is refused, naming why."""
    # Only on a server whose store is a bucket: the launcher gives this process the same settings
    url = os.environ.get('RR_STORE_URL', '')
    if not url.startswith(('s3://', 'azure://')):
        pytest.skip('the store is not a bucket; the OSS database files need a local disk')
    if os.environ.get('RR_DB_BROKER_URL'):
        pytest.skip('a broker is configured; its targets are Postgres')

    client, _ = await _connect()
    try:
        pipeline = _pipeline(f'doorsprobe_bucket_{uuid.uuid4().hex[:12]}')
        result = await client.submit(
            pipeline=pipeline, data=json.dumps({'ops': [{'op': 'db.dialect'}]}), mimetype='text/plain'
        )
        if result.get('token'):
            await client.terminate(result['token'])
        error = Report('sent', result).refusal(0)
        assert error.startswith('DoorRefused: ') and 'broker' in error, error
    finally:
        await client.disconnect()
