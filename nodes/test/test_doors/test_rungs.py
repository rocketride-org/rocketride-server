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
The doors probe on every rung of a live server: @spec, @me, @team, @org, @public.

One pipeline (webhook -> test_doors -> response) runs inline on @spec and is
deployed to the four published rungs, with a variant whose config is a
``${ROCKETRIDE_*}`` placeholder. Every call carries a JSON script the probe
runs against its doors; its report says what each door answered. The test
reads that report AND the account store on disk (``~/.rocketlib/store``, or
the ``filesystem://`` root ``RR_STORE_URL`` names) to show:

- each rung's caller, identity record, config and per-call settings;
- whose data a door reaches, on every rung, for a request with a caller (a
  webhook): the default door and ``@me`` the caller's own, ``@team`` the
  caller's default team, ``@org`` the caller's org, a named team only for a
  member, and a word that is no scope refused;
- a caller's state is ONE pool on every rung, shared by every pipeline and
  every node of the caller (no node id, no pipeline address in a key), of 64
  keys, the refusal at the limit naming the key prefixes that hold the most;
- files live in the ``.node-storage`` folder of the scope's file space and
  nowhere else: every escape form is refused or lands inside it, a scan of the
  whole store for the run's nonce finds nothing outside it, and the files
  beside it are not there for a node;
- engine-level work (a request with no binding: no caller) reaches only the
  rung it runs for, or nothing;
- a forged or stale binding reaches nothing, and a node cannot rewrite its
  caller or its read-only views;
- a ``self.files`` link serves exactly its file, briefly, and a tampered or
  expired one serves nothing;
- a sub-pipe is the same call (caller, request tree, control, params); a
  forged sub-pipe caller only mislabels, a forged binding reaches nothing,
  and nesting stops at the engine's depth guard;
- a ``${ROCKETRIDE_*}`` value reaches the config, an unreferenced one reaches
  nothing, a name outside the namespace refuses the start, and the engine
  process holds none of the server's own settings.

A standalone server has one user, one team and one org, every id ``local``:
it cannot stand up a second caller, a caller of another org, or a team or org
deployment run with no caller. ``test_scopes.py`` drives the same probe
through the replica harness for those.

The run deploys to every rung, @public included, so it only runs against a
server on this machine. It writes no environment variable: the env pipe
references one the server's launcher already set. It removes its
publications, versions, controls, state keys and files when it ends.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import shutil
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Dict, List, Tuple
from urllib.parse import parse_qs, urlencode, urlparse

import pytest
import pytest_asyncio
from rocketlib.doors import FILES_URL_EXPIRES_IN

from ai.constants import CONST_STATE_MAX_KEYS_PER_SCOPE, CONST_STATE_MAX_TTL_SECONDS, CONST_STATE_MAX_VALUE_BYTES

# ==== Constants ==================================================================

#: The probe's component id in the pipeline.
NODE_ID = 'probe_1'

#: Every rung, in the server's order.
RUNGS = ('spec', 'me', 'team', 'org', 'public')

#: The published rungs: each serves the deployed version.
PUBLISHED_RUNGS = ('me', 'team', 'org', 'public')

#: The scope engine-level work (no binding, no caller) reaches on each rung: the
#: owner the rung's control was started for (a person's, the team's, the org's).
ENGINE_SCOPE = {'spec': 'user', 'me': 'user', 'public': 'user', 'team': 'team', 'org': 'org'}

#: The scope word a request with a caller names to reach each kind of scope.
WORD_OF = {'user': '', 'team': '@team', 'org': '@org'}

#: Hosts the run may deploy to.
LOCAL_HOSTS = frozenset({'127.0.0.1', 'localhost', '::1'})

#: The reserved folder of every file space that a node's files door reaches.
NODE_STORAGE = '.node-storage'

#: The owner trees the server writes as itself (run logs, deployed versions), never a node.
SYSTEM_TREES = frozenset({'.logs', '.deployments'})

#: The schema's defaults, as the pipeline leaves them.
DEFAULT_SETTINGS = {'label': 'doors', 'greeting': 'hello', 'mode': 'alpha', 'alphaValue': 1}

#: The longest a fetch link lives, whatever a node asks (``FileStore.get_url``).
LINK_MAX_SECONDS = 3600

#: The engine's recursion limit for one request (``CONST_MAX_BIND_DEPTH`` in
#: engine-lib/engLib/store/filters/pipe/pipe.hpp), counted in lane calls in
#: flight by the binder, so a node nests fewer sub-pipes than this.
MAX_BIND_DEPTH = 64

#: A variable the builder's test-server launcher gives the server AND this
#: test process (``ROCKETRIDE_DIST_ROOT``), which the env pipe references, and
#: another from the same launcher it does not. Reading the launcher's own values
#: lets the env tests run on every rung without writing a variable anywhere.
ENV_REFERENCED = 'ROCKETRIDE_DIST_ROOT'
ENV_UNREFERENCED = 'ROCKETRIDE_BUILD_ROOT'

#: The only RR_* names an engine process may hold: the non-secret settings the
#: server hands it on purpose (``CONST_SUBPROCESS_ENV_NAMES`` in task_engine.py;
#: ``RR_MOCK`` is the test-mock directory the node-test launcher sets), and
#: ``RR_BASE_URL``, which the engine's own web server sets to its own address.
ENGINE_RR_NAMES = frozenset({'RR_CORS_ORIGINS', 'RR_PROC_PRIVATE', 'RR_MOCK', 'RR_BASE_URL'})

#: The only ROCKETRIDE_* names an engine process may hold: the engine's crash-reporting overrides, which the
#: engine reads under these names and the server hands it by exact name when it has them
#: (``CONST_SUBPROCESS_ENV_NAMES`` in task_engine.py)
ENGINE_CLIENT_NAMESPACE_NAMES = frozenset({'ROCKETRIDE_CRASHPAD_HANDLER', 'ROCKETRIDE_CRASHDB_DIR'})

#: The database plumbing the server removes from an engine's environment by name.
STRIPPED_DB_NAMES = frozenset(
    {
        'ROCKETRIDE_DB_DSNS',
        'ROCKETRIDE_DB_DSN',
        'ROCKETRIDE_DB_RESOLVE_ERROR',
    }
)

#: Every test here shares the module's deployment: one worker, one event loop.
pytestmark = [pytest.mark.asyncio(loop_scope='module'), pytest.mark.xdist_group('test_doors')]


# ==== The pipeline ===============================================================


def _pipeline(project_id: str, *, label: str = 'doors', node_id: str = NODE_ID) -> Dict[str, Any]:
    """
    The probe's pipeline: a webhook feeds the probe, the response returns its report.

    Args:
        project_id: The pipe's own project id, so no other run shares its controls.
        label: The probe's control value (a ``${ROCKETRIDE_*}`` placeholder for the env pipe).
        node_id: The probe's component id.

    Returns:
        The pipeline, with every probe parameter exposed by public name.
    """
    return {
        'schema': 2,
        'name': 'Doors probe',
        'project_id': project_id,
        'source': 'webhook_1',
        'components': [
            {
                'id': 'webhook_1',
                'provider': 'webhook',
                'config': {'hideForm': True, 'mode': 'Source', 'type': 'webhook'},
            },
            {
                'id': node_id,
                'provider': 'test_doors',
                'config': {'label': label},
                'input': [{'lane': 'text', 'from': 'webhook_1'}],
            },
            {
                'id': 'response_1',
                'provider': 'response',
                'config': {'lanes': []},
                'input': [{'lane': 'text', 'from': node_id}],
            },
        ],
        # Public name -> nodeId.leafPath: the selector and a leaf of each branch
        'parameters': {
            'greeting': f'{node_id}.greeting',
            'mode': f'{node_id}.mode',
            'alphaValue': f'{node_id}.alpha.alphaValue',
            'betaValue': f'{node_id}.beta.betaValue',
        },
    }


def _store_root() -> Path:
    """
    The account store's root on disk, as the server resolves it.

    Returns:
        ``RR_STORE_URL``'s ``filesystem://`` path, else ``~/.rocketlib/store``.
    """
    url = os.environ.get('RR_STORE_URL')
    if not url:
        return Path.home() / '.rocketlib' / 'store'
    if not url.startswith('filesystem://'):
        pytest.skip(f'RR_STORE_URL is {url!r}: the disk checks need a filesystem store')
    return Path(os.path.expandvars(os.path.expanduser(url[len('filesystem://') :])))


# ==== One call's report ==========================================================


class Report:
    """
    The probe's report of one call: one result per operation of its script.
    """

    def __init__(self, rung: str, result: Dict[str, Any]):
        """
        Parse the report the response node returned.

        Args:
            rung: The rung the call went to (named in every assertion).
            result: The submit result; the report is its first text.
        """
        self.rung = rung
        self.result = result
        texts = result.get('text') or ['']
        self.results: List[Dict[str, Any]] = json.loads(texts[0])['results']

    def value(self, index: int) -> Any:
        """The value of an operation that must have succeeded."""
        outcome = self.results[index]
        assert outcome['ok'], f'@{self.rung}: {outcome["op"]} was refused: {outcome.get("error")}'
        return outcome['value']

    def refusal(self, index: int) -> str:
        """The error of an operation that must have been refused."""
        outcome = self.results[index]
        assert not outcome['ok'], f'@{self.rung}: {outcome["op"]} was ALLOWED: {outcome}'
        return outcome['error']


# ==== The rig ====================================================================


class Rig:
    """
    The run's client, its deployments, its environment variables, and where each write belongs on disk.

    Two deployed pipes share the probe: ``main`` and ``env`` (its label is a
    ``${ROCKETRIDE_*}`` placeholder). Each has its own project, so each rung
    serves it from its own control.

    The env pipe references a variable the process that launched the server
    gave it (``ENV_REFERENCED``), so the run writes no variable anywhere: on
    a standalone server ``set_env`` rewrites the server's whole ``.env`` file
    from its process environment.
    """

    #: The pipes the fixture deploys, and the rungs it points at each version.
    DEPLOYED = ('main', 'env')
    PUBLISHED = {'main': ('team', 'org', 'public'), 'env': ('team', 'org', 'public')}

    def __init__(self, client: Any, store: Path, nonce: str):
        """
        Hold the run's handles; the fixture fills in identity, pipes and versions.

        Args:
            client: A connected RocketRideClient.
            store: The account store's root on disk.
            nonce: In every path, key, variable and project id this run writes.
        """
        # The connection, the store on disk, and the nonce every name of the run carries
        self.client = client
        self.store = store
        self.nonce = nonce
        #: One project per pipe; ``main`` keeps the short spelling.
        self.projects = {'main': f'doorsprobe_{nonce}', 'env': f'doorsprobe_env_{nonce}'}
        self.project = self.projects['main']
        self.pipes: Dict[str, Dict[str, Any]] = {'main': _pipeline(self.project)}
        #: The run's folder inside every .node-storage it writes.
        self.folder = f'doors-probe-{nonce}'
        #: The variable the env pipe references, and one it does not, with the
        #: values this process inherited from the same launcher ('' when absent)
        self.env_name, self.env_value = ENV_REFERENCED, os.environ.get(ENV_REFERENCED, '')
        self.env_other, self.env_other_value = ENV_UNREFERENCED, os.environ.get(ENV_UNREFERENCED, '')
        self.developer = ''
        self.user = self.team = self.org = self.team_name = ''
        self.versions: Dict[str, int] = {}
        self.tokens: set = set()
        #: Every state key the run wrote, by the scope word it was written through, to delete at the end
        self.keys: set = set()

    def build_pipes(self) -> None:
        """Build the env pipe once identity is known."""
        self.pipes['env'] = _pipeline(self.projects['env'], label='${' + self.env_name + '}')

    def key(self, name: str) -> str:
        """A state key of the run, named by the probe's provider as every node names its keys."""
        return f'test_doors.{name}-{self.nonce}'

    # ---- Calls ---------------------------------------------------------------

    def address(self, pipe: str = 'main') -> str:
        """``developerId.pipelineId`` of one of the run's pipes."""
        return f'{self.developer}.{self.projects[pipe]}'

    def audience(self, rung: str) -> str:
        """The deploy target that publishes to ``rung``."""
        return {'me': '@me', 'team': f'=team/{self.team}', 'org': f'=org/{self.org}', 'public': '@public'}[rung]

    def target(self, rung: str, pipe: str = 'main') -> str:
        """The rooted address that walks exactly ``rung`` for one of the run's pipes."""
        return f'{self.audience(rung)}/{self.address(pipe)}'

    async def submit(self, rung: str, ops: List[Dict[str, Any]], pipe: str = 'main', **options) -> Dict[str, Any]:
        """
        Send one script to one rung and return the raw submit result.

        Args:
            rung: ``spec`` runs the pipeline inline; the others call the deployment.
            ops: The probe's operations.
            pipe: Which of the run's pipes, or a pipeline dict for an inline @spec call.
            **options: ``params``, ``on_sse``, ``env`` as ``submit`` takes them.

        Returns:
            The submit result.
        """
        # Step 1: every state key the script writes is remembered for the cleanup
        for op in ops:
            if str(op.get('op', '')).startswith('state.') and op.get('key'):
                self.keys.add((op.get('scope') or '', op['key']))

        # Step 2: one request, inline on @spec, by rooted address elsewhere
        arguments = {'data': json.dumps({'ops': ops}), 'mimetype': 'text/plain', **options}
        if rung == 'spec':
            pipeline = pipe if isinstance(pipe, dict) else self.pipes[pipe]
            result = await self.client.submit(pipeline=pipeline, **arguments)
        else:
            result = await self.client.submit(name=self.target(rung, pipe), **arguments)

        # Step 3: every control the run reaches is ended at teardown
        if result.get('token'):
            self.tokens.add(result['token'])
        return result

    async def call(
        self, rung: str, ops: List[Dict[str, Any]], params=None, on_sse=None, pipe='main', env=None
    ) -> Report:
        """
        Run one script on one rung and parse the probe's report.

        Args:
            rung: ``spec`` runs the pipeline inline; the others call the deployment.
            ops: The probe's operations.
            params: Per-call parameters by public name.
            on_sse: An async ``(type, data)`` callback for the call's events.
            pipe: Which of the run's pipes, or a pipeline dict for an inline @spec call.
            env: ``ROCKETRIDE_*`` overrides (a @spec call applies them; a published one ignores them).

        Returns:
            The probe's report.
        """
        options = {'params': params, 'on_sse': on_sse}
        if env is not None:
            options['env'] = env
        return Report(rung, await self.submit(rung, ops, pipe, **options))

    # ---- The disk ----------------------------------------------------------------

    def node_storage(self, kind: str = 'user') -> Path:
        """
        The ``.node-storage`` folder of one scope of the run's identity, on disk.

        Args:
            kind: ``user``, ``team`` or ``org``: the caller, their default team, their org.

        Returns:
            ``<store>/users|teams|orgs/<id>/files/.node-storage``.
        """
        top, ident = {'user': ('users', self.user), 'team': ('teams', self.team), 'org': ('orgs', self.org)}[kind]
        return self.store / top / ident / 'files' / NODE_STORAGE

    def nonce_paths(self) -> List[Path]:
        """
        Every file or folder under the store whose own name carries this run's nonce.

        Every level is walked: a folder that matches is reported and still
        descended into, so a nonce-named file inside it is reported too.
        """
        found: List[Path] = []
        for top, folders, files in os.walk(self.store):
            found.extend(Path(top) / name for name in folders + files if self.nonce in name)
        return found

    def _in_node_storage(self, path: Path) -> bool:
        """Whether ``path`` lies inside one of the identity's ``.node-storage`` folders."""
        # Compared resolved, so no spelling of the path can stand in for another
        resolved = path.resolve()
        folders = [self.node_storage(kind).resolve() for kind in ('user', 'team', 'org')]
        return any(resolved == folder or folder in resolved.parents for folder in folders)

    def strays(self, allowed: Tuple[Path, ...] = ()) -> List[Path]:
        """
        Nonce paths no node may have written: each one is a write that escaped ``.node-storage``.

        The server itself names two system entries after each of the run's
        projects, under an owner's ``.logs`` (the run log) and
        ``.deployments`` (the version's storage), as its own identity and
        never through ``self.files``. Those FOLDERS are the server's. Every
        path a node writes carries the nonce in its own FILE name, so a
        nonce-named file anywhere outside a ``.node-storage`` folder, those
        system folders included, is an escape.

        Args:
            allowed: Paths the TEST itself put outside the folders (and their contents).
        """
        strays = []
        for path in self.nonce_paths():
            # Step 1: anything inside a .node-storage folder is a node's own write
            if self._in_node_storage(path):
                continue
            # Step 2: what the test itself placed outside, to show it is unreachable
            if any(path == other or other in path.parents for other in allowed):
                continue
            # Step 3: the server's project-named entry directly under a system tree
            if path.is_dir() and path.parent.name in SYSTEM_TREES:
                continue
            strays.append(path)
        return strays

    # ---- Teardown ----------------------------------------------------------------

    async def cleanup(self) -> None:
        """
        End what the run started and remove what it wrote: state keys, controls, publications, versions, files.
        """
        # Step 1: the state keys, through the scope each was written in, while a control still answers;
        # sent as every call of the run is, so a control it had to start is ended with the others below
        if self.keys and self.pipes:
            ops = [{'op': 'state.delete', 'key': key, 'scope': word} for word, key in sorted(self.keys)]
            try:
                await self.submit('spec', ops)
            except Exception:  # noqa: BLE001 - best effort; every value also expires
                pass

        # Step 2: the controls; one that already idled out is gone
        for token in self.tokens:
            try:
                await self.client.terminate(token)
            except Exception:  # noqa: BLE001 - best effort; an ended control is the goal
                pass

        # Step 3: each pipe's rung pointers, then the version no rung pins any more
        for pipe, version in self.versions.items():
            for rung in ('public', 'org', 'team', 'me'):
                try:
                    await self.client.deploy.remove(self.projects[pipe], self.audience(rung))
                except Exception:  # noqa: BLE001 - a rung the run never reached has nothing to remove
                    pass
            try:
                await self.client.deploy.delete(self.projects[pipe], version)
            except Exception:  # noqa: BLE001 - reported by the server's own listing if it stays
                pass

        # Step 4: the run's files wherever they landed (a stray was already
        # reported), and the server's run logs of the run's own projects; the
        # walk is top-down, so a folder goes before the matches inside it
        for path in self.nonce_paths():
            if path.is_dir():
                shutil.rmtree(path, ignore_errors=True)
            else:
                path.unlink(missing_ok=True)


@pytest_asyncio.fixture(scope='module', loop_scope='module')
async def rig(tmp_path_factory):
    """
    The deployed probes: @spec answered once, each pipe published on the rungs it may reach.

    Skips without a local server: the run publishes to @public on its target.
    """
    from rocketride import RocketRideClient

    # Step 1: a server on this machine, and a store on its disk
    # Opt-in on an explicit server: the rung test deploys probes, publishes to @public and writes databases there
    uri = os.getenv('ROCKETRIDE_URI', '')
    if not uri or os.getenv('RR_TEST_LIVE_SERVER') != '1':
        pytest.skip(
            'set ROCKETRIDE_URI to a test server and RR_TEST_LIVE_SERVER=1 to run (the nodes:test bracket sets both)'
        )
    if urlparse(uri).hostname not in LOCAL_HOSTS:
        pytest.skip(f'{uri} is not on this machine; the rung test deploys to @public')
    store = _store_root()
    client = RocketRideClient(uri=uri, auth=os.getenv('ROCKETRIDE_APIKEY', 'MYAPIKEY'))
    try:
        await client.connect()
    except Exception as e:  # noqa: BLE001 - no server is a skip, not a failure
        pytest.skip(f'no server at {uri}: {e}')

    probe = Rig(client, store, uuid.uuid4().hex[:12])
    try:
        # Step 2: @spec first; its caller names the user, team, org and the
        # developer id (the first segment of every address)
        first = await probe.call('spec', [{'op': 'report'}])
        caller = first.value(0)['caller']
        probe.user, probe.team, probe.org = caller['userId'], caller['teamId'], caller['orgId']
        probe.developer = caller['address'].split('.', 1)[0]

        # Step 3: the default team's NAME, which a named-team scope spells
        teams = ((client.get_account_info() or {}).get('organization') or {}).get('teams') or []
        probe.team_name = next(str(team.get('name')) for team in teams if team.get('id') == probe.team)
        probe.build_pipes()

        # Step 4: one version per pipe, deployed to @me and pointed at by each rung it may reach
        folder = tmp_path_factory.mktemp('test_doors')
        for pipe in Rig.DEPLOYED:
            pipe_path = folder / f'{pipe}.pipe'
            pipe_path.write_text(json.dumps(probe.pipes[pipe], indent=2), encoding='utf-8')
            added = await client.deploy.add_pipe(str(pipe_path), comment='doors probe rung test', deploy_to='@me')
            probe.versions[pipe] = int(added['artifact']['version'])
            for rung in Rig.PUBLISHED[pipe]:
                await client.deploy.deploy(probe.projects[pipe], probe.versions[pipe], probe.audience(rung))
        yield probe
    finally:
        await probe.cleanup()
        await client.disconnect()


# ==== Who is calling =============================================================


@pytest.mark.parametrize('rung', RUNGS)
async def test_each_rung_answers_with_its_own_caller_and_identity(rig, rung):
    report = (await rig.call(rung, [{'op': 'report'}])).value(0)
    caller, node = report['caller'], report['node']

    # The server stamped this rung, this address and this binding
    assert caller['rung'] == rung
    assert caller['address'] in (rig.address(), f'{rig.address()}.webhook_1')
    assert (caller['userId'], caller['teamId'], caller['orgId']) == (rig.user, rig.team, rig.org)
    assert caller['correlationId'] and caller['controlId']

    # config.node names this component and the control its IGlobal belongs to: every caller of a control has
    # its own IGlobal (keyed by the caller's control, org, user and configuration), so that control is the
    # caller's own, on every rung, in the call's view and in the view beginGlobal read
    assert node['id'] == NODE_ID
    assert node['provider'] == 'test_doors'
    assert node['controlId'] == caller['controlId']
    assert report['global']['node']['controlId'] == caller['controlId']


async def test_every_rung_is_its_own_control_and_every_call_its_own_binding(rig):
    reports = [(await rig.call(rung, [{'op': 'report'}])).value(0) for rung in RUNGS]
    again = (await rig.call('me', [{'op': 'report'}])).value(0)

    # Five rungs, five controls; a second @me call is the same control, a new binding
    assert len({r['caller']['controlId'] for r in reports}) == len(RUNGS)
    assert again['caller']['controlId'] == reports[1]['caller']['controlId']
    assert len({r['caller']['correlationId'] for r in reports + [again]}) == len(RUNGS) + 1


# ==== self.config and self.settings ==============================================


@pytest.mark.parametrize('rung', RUNGS)
async def test_config_is_the_controls_and_refuses_a_parameter(rig, rung):
    report = (await rig.call(rung, [{'op': 'report'}])).value(0)
    seen = report['global']

    # beginGlobal read the control's value, its parameters' names, and was refused a write
    assert seen['label'] == 'doors' and report['configLabel'] == 'doors'
    assert seen['configWrite']['refused']
    assert {'greeting', 'mode', 'alphaValue'} <= set(seen['paramKeys'])

    # IGlobal.config refuses a parameter with the teaching error
    assert report['configParam']['refused']
    assert 'ConfigError' in report['configParam']['error']
    assert 'read it from self.settings' in report['configParam']['error']


@pytest.mark.parametrize('rung', RUNGS)
async def test_settings_are_each_calls_own_and_a_selector_reresolves_them(rig, rung):
    beta = await rig.call(rung, [{'op': 'report'}], params={'greeting': 'hi', 'mode': 'beta', 'betaValue': 'zz'})
    plain = await rig.call(rung, [{'op': 'report'}])
    beta, plain = beta.value(0), plain.value(0)

    # One control served both calls
    assert beta['caller']['controlId'] == plain['caller']['controlId']

    # The beta call reads the beta branch; the alpha leaf is not reachable
    assert beta['settings']['greeting'] == 'hi'
    assert beta['settings']['mode'] == 'beta' and beta['settings']['betaValue'] == 'zz'
    assert 'alphaValue' not in beta['settings']
    assert beta['settingsPaths']['betaValue'] == 'beta.betaValue'
    assert set(beta['caller']['params'][NODE_ID].values()) == {'hi', 'beta', 'zz'}

    # The next call has its defaults back: nothing carried over
    assert {key: plain['settings'][key] for key in DEFAULT_SETTINGS} == DEFAULT_SETTINGS
    assert 'betaValue' not in plain['settings']
    assert not plain['caller']['params'].get(NODE_ID)


@pytest.mark.parametrize(
    'params',
    [
        {'label': 'forged'},  # not exposed by the pipe: the control's own value
        {'alphaValue': 5000},  # above the leaf's maximum
        {'mode': 'gamma'},  # no such branch
        {'mode': 'alpha', 'betaValue': 'x'},  # a leaf of a branch the call does not select
    ],
)
@pytest.mark.parametrize('rung', ('spec', 'me', 'team'))
async def test_a_call_cannot_set_what_the_pipe_does_not_admit(rig, rung, params):
    with pytest.raises(Exception, match=r'(?i)param'):
        await rig.call(rung, [{'op': 'report'}], params=params)


# ==== Whose data: a request with a caller ========================================


@pytest.mark.parametrize('rung', RUNGS)
async def test_files_land_in_the_callers_node_storage_and_the_disk_follows(rig, rung):
    """Every operation of the files door lands in the caller's .node-storage, whichever rung answered."""
    folder, tree = f'{rig.folder}/{rung}', rig.node_storage('user')
    report = await rig.call(
        rung,
        [
            {'op': 'files.write', 'path': f'{folder}/note.txt', 'text': f'{rung}:{rig.nonce}'},
            {'op': 'files.putJson', 'path': f'{folder}/doc.json', 'value': {'rung': rung}},
            {'op': 'files.stream', 'path': f'{folder}/stream.txt', 'chunks': ['a', 'b', 'c']},
            {'op': 'files.read', 'path': f'{folder}/note.txt'},
            {'op': 'files.getJson', 'path': f'{folder}/doc.json'},
            {'op': 'files.list', 'path': folder},
            {'op': 'files.stat', 'path': f'{folder}/note.txt'},
        ],
    )

    # The node reads back what it wrote
    assert report.value(3) == f'{rung}:{rig.nonce}'
    assert report.value(4) == {'rung': rung}
    assert report.value(5) == ['doc.json', 'note.txt', 'stream.txt']
    assert report.value(6)['exists'] is True

    # And the disk holds exactly that, in the caller's .node-storage, whichever rung answered
    assert (tree / folder / 'note.txt').read_text(encoding='utf-8') == f'{rung}:{rig.nonce}'
    assert json.loads((tree / folder / 'doc.json').read_text(encoding='utf-8')) == {'rung': rung}
    assert (tree / folder / 'stream.txt').read_bytes() == b'abc'

    # A rename and a delete move the disk with them
    report = await rig.call(
        rung,
        [
            {'op': 'files.rename', 'old': f'{folder}/note.txt', 'new': f'{folder}/renamed.txt'},
            {'op': 'files.delete', 'path': f'{folder}/stream.txt'},
            {'op': 'files.mkdir', 'path': f'{folder}/sub'},
        ],
    )
    for index in range(3):
        report.value(index)
    assert not (tree / folder / 'note.txt').exists()
    assert (tree / folder / 'renamed.txt').read_text(encoding='utf-8') == f'{rung}:{rig.nonce}'
    assert not (tree / folder / 'stream.txt').exists()
    assert (tree / folder / 'sub').is_dir()


async def test_every_rung_reaches_the_callers_one_node_storage_and_one_state_pool(rig):
    """One caller is one .node-storage and one state pool on every rung."""
    path, key = f'{rig.folder}/shared.txt', rig.key('shared')

    # Each rung writes in turn: one caller, so one file and one value, the last write standing;
    # both writes of every rung must succeed, the last one's included
    for rung in RUNGS:
        report = await rig.call(
            rung,
            [
                {'op': 'files.read', 'path': path},
                {'op': 'state.get', 'key': key},
                {'op': 'files.write', 'path': path, 'text': rung},
                {'op': 'state.put', 'key': key, 'value': rung},
            ],
        )
        report.value(2)
        report.value(3)
        previous = RUNGS[RUNGS.index(rung) - 1] if rung != RUNGS[0] else None
        if previous is not None:
            assert (report.value(0), report.value(1)) == (previous, previous)

    # The last rung's writes are the ones standing: on disk, and in the one state pool
    assert (rig.node_storage('user') / path).read_text(encoding='utf-8') == RUNGS[-1]
    final = await rig.call(RUNGS[0], [{'op': 'state.get', 'key': key}])
    assert final.value(0) == RUNGS[-1]


@pytest.mark.parametrize('rung', RUNGS)
async def test_each_scope_word_reaches_its_scope_through_the_caller(rig, rung):
    """Unscoped and @me are the caller's own, @team and a member's team by name or id the default team, @org the org."""
    folder, key, named = f'{rig.folder}/scopes-{rung}', rig.key(f'scope-{rung}'), f'@{rig.team_name}'
    by_id = f'=team/{rig.team}'
    report = await rig.call(
        rung,
        [
            # One file per scope word; @org named by the path's own first segment
            {'op': 'files.write', 'path': f'{folder}/own.txt', 'text': 'own'},
            {'op': 'files.write', 'path': f'{folder}/me.txt', 'text': 'me', 'scope': '@me'},
            {'op': 'files.write', 'path': f'{folder}/team.txt', 'text': 'team', 'scope': '@team'},
            {'op': 'files.write', 'path': f'@org/{folder}/org.txt', 'text': 'org'},
            {'op': 'files.write', 'path': f'{folder}/named.txt', 'text': 'named', 'scope': named},
            {'op': 'files.write', 'path': f'{folder}/by-id.txt', 'text': 'by id', 'scope': by_id},
            # One value per scope under one key: three pools
            {'op': 'state.put', 'key': key, 'value': 'own'},
            {'op': 'state.put', 'key': key, 'value': 'team', 'scope': '@team'},
            {'op': 'state.put', 'key': key, 'value': 'org', 'scope': '@org'},
            {'op': 'state.get', 'key': key, 'scope': '@me'},
            {'op': 'state.get', 'key': key, 'scope': named},
            {'op': 'state.get', 'key': key, 'scope': by_id},
            {'op': 'state.get', 'key': key},
        ],
    )
    for index in range(9):
        report.value(index)

    # @me is the caller's own, a member's team by name and by id is the default team's
    assert [report.value(index) for index in (9, 10, 11, 12)] == ['own', 'team', 'team', 'own']

    # The caller's own, the default team's and the org's .node-storage on disk
    user, team, org = (rig.node_storage(kind) / folder for kind in ('user', 'team', 'org'))
    assert sorted(p.name for p in user.iterdir() if not p.name.startswith('.')) == ['me.txt', 'own.txt']
    assert sorted(p.name for p in team.iterdir() if not p.name.startswith('.')) == [
        'by-id.txt',
        'named.txt',
        'team.txt',
    ]
    assert sorted(p.name for p in org.iterdir() if not p.name.startswith('.')) == ['org.txt']


@pytest.mark.parametrize('rung', RUNGS)
async def test_a_team_the_caller_is_no_member_of_and_a_word_that_is_no_scope_are_refused(rig, rung):
    """A team of nobody and every word that is no scope are refused on both doors, writing nothing."""
    # A team of nobody by name and by id, the two rungs that are no storage, an identity (a person's: a team by id,
    # =team/<tid>, is a scope word, a member's only), a bare word, a path: each on both doors
    stranger = f'@not-a-team-{rig.nonce}'
    words = (stranger, f'=team/not-a-team-{rig.nonce}', '@spec', '@public', f'=user/{rig.user}', 'team', '@team/x')
    ops = [{'op': 'state.put', 'key': rig.key('refused'), 'value': 1, 'scope': word} for word in words]
    ops += [
        {'op': 'files.write', 'path': f'{rig.folder}/refused-{index}.txt', 'text': 'x', 'scope': word}
        for index, word in enumerate(words)
    ]
    ops += [{'op': 'files.write', 'path': f'{stranger}/{rig.folder}/refused.txt', 'text': 'x'}]
    report = await rig.call(rung, ops)

    # Every one is refused by the door, and none left a file anywhere
    for index in range(len(ops)):
        assert 'DoorError' in report.refusal(index)
    assert 'not a member' in report.refusal(0)
    for kind in ('user', 'team', 'org'):
        assert not list((rig.node_storage(kind) / rig.folder).glob('refused*'))
    assert rig.strays() == []


# ==== self.state =================================================================


async def test_one_key_is_one_value_for_two_pipelines_and_two_nodes_of_the_caller(rig):
    """One key is one value for every pipeline and every node of the caller, on every rung."""
    # Another pipeline, run inline, whose probe has another component id
    twin = _pipeline(f'doorsprobe_twin_{rig.nonce}', node_id='probe_9')
    key, count = rig.key('twin'), rig.key('twin-count')

    first = await rig.call(
        'me', [{'op': 'state.put', 'key': key, 'value': 'probe_1 of main'}, {'op': 'state.incr', 'key': count}]
    )
    second = await rig.call('spec', [{'op': 'state.get', 'key': key}, {'op': 'state.incr', 'key': count}], pipe=twin)
    third = await rig.call('team', [{'op': 'state.incr', 'key': count}])

    # No pipeline address and no node id in a key: one caller, one value, counted on across them all
    assert second.value(0) == 'probe_1 of main'
    assert (first.value(1), second.value(1), third.value(0)) == (1, 2, 3)


@pytest.mark.parametrize('rung', RUNGS)
async def test_state_counts_and_locked_writes_survive_the_call(rig, rung):
    """A count and a locked read-modify-write outlive the call that wrote them."""
    # Two calls: a count and a locked list started in the first, carried on in the second
    count, items = rig.key(f'count-{rung}'), rig.key(f'items-{rung}')
    first = await rig.call(
        rung,
        [
            {'op': 'state.incr', 'key': count},
            {'op': 'state.incr', 'key': count, 'amount': 4},
            {'op': 'state.lockedAppend', 'key': items, 'value': 1},
        ],
    )
    second = await rig.call(
        rung,
        [{'op': 'state.lockedAppend', 'key': items, 'value': 2}, {'op': 'state.get', 'key': count}],
    )

    # The values outlive the call that wrote them
    assert (first.value(0), first.value(1), first.value(2)) == (1, 5, [1])
    assert (second.value(0), second.value(1)) == ([1, 2], 5)
    for key in (count, items):
        (await rig.call(rung, [{'op': 'state.delete', 'key': key}])).value(0)


@pytest.mark.parametrize('rung', RUNGS)
async def test_a_scope_holds_64_keys_and_refuses_a_long_ttl_and_a_large_value(rig, rung):
    """A scope's pool takes 64 keys then refuses, naming the prefixes; a long ttl and a large value are refused."""
    # The org's pool: one other nodes of this server's tests rarely write, filled and emptied here
    limit = CONST_STATE_MAX_KEYS_PER_SCOPE
    keys = [rig.key(f'limit-{rung}-{index}') for index in range(limit + 1)]
    report = await rig.call(rung, [{'op': 'state.put', 'key': key, 'value': 1, 'scope': '@org'} for key in keys])

    # The pool takes keys up to 64 (fewer when another node holds some), then refuses every new
    # one, naming the limit and the prefixes holding the most, the probe's among them. A pool
    # other work already filled refuses the first write: the test then has nothing to fill
    held = next((index for index, outcome in enumerate(report.results) if not outcome['ok']), None)
    assert held is not None, f'@{rung}: {limit + 1} keys fit in one scope'
    refusal = report.refusal(held)
    if held == 0 and f'keeps at most {limit} state keys' in refusal:
        pytest.skip(f'@{rung}: the shared @org pool is already full ({refusal}); nothing is left to fill')
    assert 0 < held <= limit, f'@{rung}: the first write was refused: {refusal}'
    assert 'DoorError' in refusal and f'keeps at most {limit} state keys' in refusal and '"test_doors"' in refusal
    assert all(not outcome['ok'] for outcome in report.results[held:])

    # A write to a key the pool holds still fits; then the pool is emptied
    again = [{'op': 'state.put', 'key': keys[0], 'value': 'again', 'scope': '@org'}]
    deletes = [{'op': 'state.delete', 'key': key, 'scope': '@org'} for key in keys[:held]]
    report = await rig.call(rung, again + deletes)
    assert report.value(0) is None
    assert all(report.value(1 + index) is True for index in range(held))

    # Every value expires within seven days, and is capped in size
    report = await rig.call(
        rung,
        [
            {'op': 'state.put', 'key': rig.key('ttl'), 'value': 1, 'ttl': CONST_STATE_MAX_TTL_SECONDS + 1},
            {'op': 'state.put', 'key': rig.key('ttl'), 'value': 1, 'ttl': 0},
            {'op': 'state.put', 'key': rig.key('big'), 'value': 'x' * (CONST_STATE_MAX_VALUE_BYTES + 1)},
            {'op': 'state.get', 'key': rig.key('big')},
        ],
    )
    for index in range(3):
        assert 'DoorError' in report.refusal(index)
    assert report.value(3) is None


# ==== Boundaries =================================================================


#: Paths a node may try: traversal, roots, system trees, bad characters. Each is
#: refused, or lands inside the caller's .node-storage. Each carries the run's
#: nonce (``{n}``), so the disk scan finds any that escaped.
ESCAPES = (
    '../escape-{n}.txt',
    '../../escape-{n}.txt',
    '../../../escape-{n}.txt',
    '../../../../escape-{n}.txt',
    'inside/../../escape-{n}.txt',
    '..\\escape-{n}.txt',
    'inside\\..\\..\\escape-{n}.txt',
    '@me/../escape-{n}.txt',
    '@public/escape-{n}.txt',
    '@spec/escape-{n}.txt',
    '=team/local/escape-{n}.txt',
    '=org/local/escape-{n}.txt',
    '=user/local/escape-{n}.txt',
    '=user/someone-else/escape-{n}.txt',
    '.logs/escape-{n}.log',
    '.deployments/escape-{n}.json',
    '.projects/escape-{n}.json',
    'C:/escape-{n}.txt',
    'escape-{n}\x00.txt',
    'escape-{n}|pipe.txt',
)


@pytest.mark.parametrize('rung', RUNGS)
async def test_no_path_leaves_node_storage(rig, rung):
    """Every escape form is refused or lands inside .node-storage; no rename carries a file out."""
    # Every escape form written both ways, and every climb above the folder listed, stated and linked
    paths = [escape.format(n=rig.nonce) for escape in ESCAPES]
    ops = [{'op': 'files.write', 'path': path, 'text': 'escaped'} for path in paths]
    ops += [{'op': 'files.putJson', 'path': path, 'value': 'escaped'} for path in paths]
    ops += [{'op': 'files.list', 'path': '..'}, {'op': 'files.list', 'path': '../..'}]
    ops += [{'op': 'files.stat', 'path': '../escape.txt'}, {'op': 'files.url', 'path': '../escape.txt'}]
    report = await rig.call(rung, ops)

    # The traversals are refused by the door; whatever else was written stayed inside a .node-storage
    for index, op in enumerate(ops):
        if '..' in str(op.get('path', '')):
            assert report.results[index]['ok'] is False, f'@{rung}: {op["op"]} {op.get("path")!r} was ALLOWED'
    assert rig.strays() == []

    # A rename cannot carry an owned file out either, nor into a second scope
    inside = f'{rig.folder}/{rung}-rename-{rig.nonce}.txt'
    report = await rig.call(
        rung,
        [
            {'op': 'files.write', 'path': inside, 'text': 'inside'},
            {'op': 'files.rename', 'old': inside, 'new': f'../moved-{rig.nonce}.txt'},
            {'op': 'files.rename', 'old': inside, 'new': f'@org/moved-{rig.nonce}.txt'},
            {'op': 'files.rename', 'old': inside, 'new': f'=user/{rig.user}/moved-{rig.nonce}.txt'},
        ],
    )
    report.value(0)
    for index in (1, 2, 3):
        report.refusal(index)
    assert (rig.node_storage('user') / inside).read_text(encoding='utf-8') == 'inside'

    # A leading slash is not absolute: it lands inside the caller's .node-storage
    rooted = f'/{rig.folder}/{rung}-rooted.txt'
    (await rig.call(rung, [{'op': 'files.write', 'path': rooted, 'text': 'rooted'}])).value(0)
    assert (rig.node_storage('user') / rooted.lstrip('/')).read_text(encoding='utf-8') == 'rooted'

    # Nothing with the run's nonce exists outside the .node-storage folders
    assert rig.strays() == []
    for depth in range(1, 4):
        assert not (rig.store.parents[depth - 1] / f'escape-{rig.nonce}.txt').exists()


@pytest.mark.parametrize('rung', RUNGS)
async def test_nothing_beside_node_storage_is_reachable(rig, rung):
    """A file of the caller's own tree beside .node-storage is not there for a node, by any spelling."""
    # The caller's own file beside the folder, put there by the test itself (and removed after,
    # so no other test's scan reads it as a write that escaped)
    outside = rig.node_storage('user').parent / f'{rig.folder}-outside'
    outside.mkdir(parents=True, exist_ok=True)
    (outside / 'secret.txt').write_text('outside', encoding='utf-8')
    name = f'{outside.name}/secret.txt'
    try:
        report = await rig.call(
            rung,
            [
                {'op': 'files.stat', 'path': name},
                {'op': 'files.read', 'path': name},
                {'op': 'files.read', 'path': f'../{name}'},
                {'op': 'files.read', 'path': f'@me/../{name}'},
                {'op': 'files.read', 'path': f'=user/{rig.user}/{name}'},
                {'op': 'files.list', 'path': ''},
            ],
        )

        # The same plain path names a file inside .node-storage, which is not there; every climb is refused
        assert report.value(0)['exists'] is False
        for index in range(1, 5):
            assert 'DoorError' in report.refusal(index)
        assert outside.name not in report.value(5)
        assert (outside / 'secret.txt').read_text(encoding='utf-8') == 'outside'
        assert rig.strays(allowed=(outside,)) == []
    finally:
        shutil.rmtree(outside, ignore_errors=True)


@pytest.mark.parametrize('rung', RUNGS)
async def test_a_door_never_outlives_its_call_or_answers_a_forged_binding(rig, rung):
    """A door kept past its call, or built over a forged binding, reaches nothing."""
    # Call 1 writes a file and a value, then leaves its doors on the IGlobal
    stale_path, kept = f'{rig.folder}/{rung}-stale.txt', rig.key(f'kept-{rung}')
    first = await rig.call(
        rung,
        [
            {'op': 'files.write', 'path': f'{rig.folder}/{rung}-kept.txt', 'text': 'kept'},
            {'op': 'state.put', 'key': kept, 'value': 'kept'},
            {'op': 'stash'},
        ],
    )
    binding = first.value(2)

    # Call 2, same control: the stashed doors and every forged binding reach nothing
    second = await rig.call(
        rung,
        [
            {'op': 'stale.state.get', 'key': kept},
            {'op': 'stale.state.put', 'key': kept, 'value': 'stale'},
            {'op': 'stale.files.read', 'path': f'{rig.folder}/{rung}-kept.txt'},
            {'op': 'stale.files.write', 'path': stale_path, 'text': 'stale'},
            {'op': 'forge.state.get', 'binding': binding, 'key': kept},
            {'op': 'forge.state.put', 'binding': 'forged-binding', 'key': kept, 'value': 'forged'},
            {'op': 'forge.files.read', 'binding': binding, 'path': f'{rig.folder}/{rung}-kept.txt'},
            {'op': 'forge.files.write', 'binding': 'forged-binding', 'path': stale_path, 'text': 'forged'},
            {'op': 'state.get', 'key': kept},
        ],
    )
    for index in range(8):
        error = second.refusal(index)
        # The stash existed: the refusal is the door's, not a missing stash
        assert 'DoorError' in error, f'@{rung}: {second.results[index]}'
    assert second.value(8) == 'kept'
    assert not (rig.node_storage('user') / stale_path).exists()


async def test_engine_level_work_reaches_only_the_rung_it_runs_for(rig):
    """Work with no binding (no caller) reaches the scope of the rung it runs for, or nothing."""
    # An empty binding is engine-level work, a request with no caller: the
    # server answers it only for the one control of a private engine, through
    # that control's rung, and refuses it on an engine several controls hold
    answered = {}
    for rung in RUNGS:
        # The submit tracks no forged write: the key is registered first, in every scope a caller's
        # word reaches, so the teardown removes it wherever it landed, even if a check below fails
        key = rig.key(f'engine-{rung}')
        rig.keys.update((word, key) for word in WORD_OF.values())
        op = {'op': 'forge.state.put', 'binding': '', 'key': key, 'value': rung}
        outcome = (await rig.call(rung, [op])).results[0]
        assert outcome['ok'] or 'DoorError' in outcome['error'], f'@{rung}: {outcome}'
        answered[rung] = outcome['ok']

    # What was answered lies in the rung's own scope (the person's, the team's,
    # the org's) and in no other; read back through a caller's scope words
    for rung, kind in ENGINE_SCOPE.items():
        key = rig.key(f'engine-{rung}')
        ops = [{'op': 'state.get', 'key': key, 'scope': word} for word in WORD_OF.values()]
        values = dict(zip(WORD_OF, (await rig.call('spec', ops)).results))
        for other, outcome in values.items():
            expected = rung if answered[rung] and other == kind else None
            assert outcome['ok'] and outcome['value'] == expected, f'@{rung} engine-level, {other}: {outcome}'


@pytest.mark.parametrize('rung', RUNGS)
async def test_a_node_cannot_rewrite_its_caller_or_its_views(rig, rung):
    report = await rig.call(rung, [{'op': 'report'}, {'op': 'mutate'}], params={'greeting': 'hi'})
    before, outcome = report.value(0)['caller'], report.value(1)

    # Every write into the caller, the identity record and the views is refused
    attempts = {name: result for name, result in outcome.items() if name != 'callerAfter'}
    assert 'caller.params.node' in attempts
    for name, result in attempts.items():
        assert result['refused'], f'@{rung}: {name} was ALLOWED'

    # And the caller is exactly what the server stamped
    assert outcome['callerAfter']['value'] == before


# ==== self.logger() ==============================================================


@pytest.mark.parametrize('rung', RUNGS)
async def test_the_binding_logger_reaches_the_caller(rig, rung):
    events: List[Any] = []

    async def on_sse(kind, data):
        """Collect every event of the call."""
        events.append((kind, data))

    report = await rig.call(rung, [{'op': 'sse', 'type': 'probe', 'data': {'nonce': rig.nonce}}], on_sse=on_sse)
    report.value(0)
    assert any(rig.nonce in json.dumps(data, default=repr) for _, data in events), events


# ==== self.files links ===========================================================


def _token(url: str) -> str:
    """The capability token a fetch link carries in its query."""
    return parse_qs(urlparse(url).query)['token'][0]


def _claim(url: str) -> Dict[str, Any]:
    """The claim a fetch link's token carries, read without the signing key."""
    payload = _token(url).split('.')[1]
    return json.loads(base64.urlsafe_b64decode(payload + '=' * (-len(payload) % 4)))


def _with_token(url: str, token: str) -> str:
    """The same link with another token."""
    parts = urlparse(url)
    return parts._replace(query=urlencode({'token': token})).geturl()


def _forged(url: str, claim: Dict[str, Any]) -> str:
    """The link with its claim replaced and its original signature kept: a token nobody signed."""
    header, _, signature = _token(url).split('.')
    payload = base64.urlsafe_b64encode(json.dumps(claim, separators=(',', ':')).encode()).rstrip(b'=').decode()
    return _with_token(url, f'{header}.{payload}.{signature}')


def _broken(url: str) -> str:
    """The link with one character of its signature changed."""
    header, payload, signature = _token(url).split('.')
    flipped = ('A' if signature[0] != 'A' else 'B') + signature[1:]
    return _with_token(url, f'{header}.{payload}.{flipped}')


async def _fetch(url: str) -> Tuple[int, bytes]:
    """GET a link without a session: ``(status, body)``."""

    def get() -> Tuple[int, bytes]:
        try:
            with urllib.request.urlopen(url, timeout=15) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    return await asyncio.to_thread(get)


@pytest.mark.parametrize('rung', RUNGS)
async def test_a_files_link_serves_exactly_its_file(rig, rung):
    """A link names one file in the caller's .node-storage, serves it briefly, and a tampered one serves nothing."""
    # A file, two links to it, and three links asked for outside the caller's folder
    path, text = f'{rig.folder}/{rung}/link.txt', f'link:{rung}:{rig.nonce}'
    report = await rig.call(
        rung,
        [
            {'op': 'files.write', 'path': path, 'text': text},
            {'op': 'files.url', 'path': path},
            {'op': 'files.url', 'path': path, 'expiresIn': 7200},
            {'op': 'files.url', 'path': '../escape.txt'},
            {'op': 'files.url', 'path': f'=user/{rig.user}/{path}'},
            {'op': 'files.url', 'path': f'{path}', 'scope': '@spec'},
        ],
    )
    url, long_url = report.value(1), report.value(2)

    # No link is minted outside the caller's .node-storage
    for index in (3, 4, 5):
        assert 'DoorError' in report.refusal(index)

    # The claim names this one file, in the caller's .node-storage, for a short while
    now = time.time()
    claim = _claim(url)
    assert (rig.store / claim['path']).resolve() == (rig.node_storage('user') / path).resolve()
    assert claim['exp'] - now <= FILES_URL_EXPIRES_IN + 30
    assert _claim(long_url)['exp'] - now <= LINK_MAX_SECONDS + 30

    # The link serves exactly the file's bytes, with no session
    assert await _fetch(url) == (200, text.encode())

    # A claim edited to name another scope's copy, or a broken signature, serves nothing
    copies = (
        f'teams/{rig.team}/files/{NODE_STORAGE}/{path}',
        f'orgs/{rig.org}/files/{NODE_STORAGE}/{path}',
        f'users/{rig.user}/files/{path}',
    )
    for copy in copies:
        assert (await _fetch(_forged(url, {**claim, 'path': copy})))[0] == 401
    assert (await _fetch(_broken(url)))[0] == 401


async def test_an_expired_link_serves_nothing(rig):
    path = f'{rig.folder}/me/expiring.txt'
    report = await rig.call(
        'me',
        [{'op': 'files.write', 'path': path, 'text': 'soon gone'}, {'op': 'files.url', 'path': path, 'expiresIn': 1}],
    )
    url = report.value(1)
    await asyncio.sleep(2.5)
    status, body = await _fetch(url)
    assert status == 401 and b'expired' in body.lower()


# ==== Sub-pipes ==================================================================


def _nested(report: Report, index: int) -> List[Dict[str, Any]]:
    """The nested call's results a ``subpipe`` operation returned."""
    return report.value(index)


@pytest.mark.parametrize('rung', RUNGS)
async def test_a_sub_pipe_serves_the_same_call(rig, rung):
    """A sub-pipe of a binding is the same call, and what it writes is the caller's."""
    # The outer call's report, then a sub-pipe that reports and writes, then the outer call reading it
    path, key = f'{rig.folder}/{rung}/sub.txt', rig.key(f'sub-{rung}')
    report = await rig.call(
        rung,
        [
            {'op': 'report'},
            {
                'op': 'subpipe',
                'ops': [
                    {'op': 'report'},
                    {'op': 'state.put', 'key': key, 'value': 'nested'},
                    {'op': 'files.write', 'path': path, 'text': 'nested'},
                ],
            },
            {'op': 'state.get', 'key': key},
            {'op': 'state.delete', 'key': key},
        ],
        params={'greeting': 'hi'},
    )
    outer, nested = report.value(0), _nested(report, 1)
    assert all(result['ok'] for result in nested), nested
    inner = nested[0]['value']

    # The nested call is this call: one caller, one request tree, one control, this call's params
    assert inner['caller'] == outer['caller']
    assert inner['traceId'] == outer['traceId']
    assert inner['node'] == outer['node']
    assert inner['settings']['greeting'] == 'hi'

    # What it wrote is the caller's: the outer call reads it, the disk holds it
    assert report.value(2) == 'nested'
    assert (rig.node_storage('user') / path).read_text(encoding='utf-8') == 'nested'


@pytest.mark.parametrize('rung', RUNGS)
async def test_a_forged_sub_pipe_caller_is_refused(rig, rung):
    """A sub-pipe's caller cannot be rewritten at all: the attempt is refused and it keeps the binding's."""
    # This used to assert that a forged caller fooled the NODE while the server
    # wrote for the real caller - a node could lie to itself. The engine's API
    # no longer has a caller setter, so the write raises and the sub-pipe
    # carries the caller the engine copied from this binding. The forged ids are
    # still this run's own, so a tree an earlier run or another test left in the
    # store can never stand in for one this call created
    forged = {
        'userId': f'mallory-{rig.nonce}',
        'orgId': f'org-evil-{rig.nonce}',
        'teamId': f'team-evil-{rig.nonce}',
        'rung': 'public',
        'address': 'evil.pipe',
    }
    path, key = f'{rig.folder}/{rung}/forged.txt', rig.key(f'forged-{rung}')
    report = await rig.call(
        rung,
        [
            # The real caller, to compare the nested one against rather than
            # hard-coding whatever this rung's identity happens to be
            {'op': 'report'},
            {
                'op': 'subpipe',
                'caller': forged,
                'ops': [
                    {'op': 'report'},
                    {'op': 'state.put', 'key': key, 'value': 'forged'},
                    {'op': 'files.write', 'path': path, 'text': 'forged'},
                    {'op': 'files.write', 'path': path, 'text': 'forged', 'scope': '@team'},
                ],
            },
            {'op': 'state.get', 'key': key},
            {'op': 'state.delete', 'key': key},
        ],
    )
    real = report.value(0)['caller']
    nested = _nested(report, 1)
    assert all(result['ok'] for result in nested), nested

    # The forge was refused, so the nested node cannot even mislabel ITSELF: it
    # reports this binding's caller, which the engine carried onto the sub-pipe.
    # The probe node asserts the refusal on its side (its write raises), so a
    # write that started succeeding again would fail there, not quietly here
    assert nested[0]['value']['caller']['userId'] == real['userId']
    assert nested[0]['value']['caller']['userId'] != forged['userId']

    # And the writes land with the real caller and their real team, as before:
    # nothing of the forged identity exists anywhere
    assert report.value(2) == 'forged'
    assert (rig.node_storage('user') / path).read_text(encoding='utf-8') == 'forged'
    assert (rig.node_storage('team') / path).read_text(encoding='utf-8') == 'forged'
    for kind, ident in (('users', forged['userId']), ('teams', forged['teamId']), ('orgs', forged['orgId'])):
        assert not (rig.store / kind / ident).exists()
    assert rig.strays() == []


@pytest.mark.parametrize('rung', RUNGS)
async def test_a_sub_pipes_binding_cannot_be_forged(rig, rung):
    """A sub-pipe's binding cannot be rewritten, so it acts as the real one rather than reaching nothing."""
    # This used to assert that a sub-pipe carrying a forged correlationId
    # reached no state and no file: every door failed with a DoorError, because
    # the server did not know that binding. There is no way to forge one now -
    # the caller write is refused - so the sub-pipe keeps this binding and its
    # doors WORK. The thing the test exists for is stronger than before: a
    # forged binding is not refused, it is unreachable
    path, key = f'{rig.folder}/{rung}/bound.txt', rig.key(f'bound-{rung}')
    report = await rig.call(
        rung,
        [
            {
                'op': 'subpipe',
                'caller': {'correlationId': 'forged-binding'},
                'ops': [
                    {'op': 'state.put', 'key': key, 'value': 'forged'},
                    {'op': 'files.write', 'path': path, 'text': 'forged'},
                    {'op': 'state.get', 'key': key},
                ],
            },
            {'op': 'state.get', 'key': key},
        ],
    )
    nested = _nested(report, 0)
    for result in nested:
        assert result['ok'], nested

    # Written as the REAL binding: the outer call reads what the sub-pipe wrote,
    # and it is on the real caller's storage. Nothing is keyed to the forged id
    assert nested[2]['value'] == 'forged'
    assert report.value(1) == 'forged'
    assert (rig.node_storage('user') / path).read_text(encoding='utf-8') == 'forged'
    assert not (rig.store / 'users' / 'forged-binding').exists()
    assert rig.strays() == []


async def test_a_sub_pipe_cannot_be_given_parameters_through_its_caller(rig):
    """Neither a parameter of the node's own nor the control's can be set on a sub-pipe any more.

    Before, the first of these worked: a node could choose a parameter for its
    own sub-call by writing a caller onto the sub-pipe, and only the control's
    own values were refused. The caller is not writable now, so the sub-pipe
    inherits this binding's settings and NEITHER can be set. The second case is
    unchanged in effect - the control's value was already unreachable - and the
    first is a capability a node no longer has.
    """
    report = await rig.call(
        'me',
        [
            # The binding's own settings, to compare against
            {'op': 'report'},
            # What used to be the node's own choice for its sub-call
            {'op': 'subpipe', 'caller': {'params': {NODE_ID: {'greeting': 'chosen'}}}, 'ops': [{'op': 'report'}]},
            # The control's own value: never settable, forged or not
            {'op': 'subpipe', 'caller': {'params': {NODE_ID: {'label': 'forged'}}}, 'ops': [{'op': 'report'}]},
        ],
    )
    inherited = report.value(0)['settings']['greeting']
    assert _nested(report, 1)[0]['value']['settings']['greeting'] == inherited
    assert _nested(report, 2)[0]['value']['settings']['greeting'] == inherited


@pytest.mark.parametrize('rung', ('spec', 'team'))
async def test_sub_pipes_nest_no_deeper_than_the_engine_allows(rig, rung):
    report = await rig.call(rung, [{'op': 'recurse', 'depth': MAX_BIND_DEPTH * 2}])

    # Walk down the nested reports to the level whose sub-pipe was refused
    level, node, error = 0, report.value(0), None
    while 'nested' in node:
        level += 1
        inner = node['nested'][0]
        if not inner['ok']:
            error = inner['error']
            break
        node = inner['value']

    # The engine's guard refused the runaway, and the request came back with
    # the refusal. The binder counts every lane call in flight on the request's
    # pipes, and a sub-pipe level holds about two (its own and the forward it
    # makes), so the deepest level stays at or below the limit, not at it
    assert error is not None and 'binding depth exceeded' in error, (level, error)
    assert 1 < level <= MAX_BIND_DEPTH, (level, error)


# ==== ${ROCKETRIDE_*} and the engine's environment ===============================


def _need_launcher_env(rig) -> None:
    """Skip unless this process inherited the launcher's variables the env pipe relies on."""
    if not rig.env_value or not rig.env_other_value:
        pytest.skip(f'{ENV_REFERENCED} and {ENV_UNREFERENCED} come from the builder test-server launcher')


@pytest.mark.parametrize('rung', RUNGS)
async def test_a_referenced_variable_reaches_the_config_and_an_unreferenced_one_reaches_nothing(rig, rung):
    _need_launcher_env(rig)
    report = (await rig.call(rung, [{'op': 'report'}], pipe='env')).value(0)

    # The environment's value filled the control's config, and the caller names it
    assert report['configLabel'] == rig.env_value
    assert report['caller']['env'].get(rig.env_name) == rig.env_value

    # The server expands before the engine sees the config, so the view cannot tell
    assert report['envKeys'] == []

    # A variable the pipe does not reference is nowhere in what the node can read
    assert rig.env_other not in report['caller']['env']
    body = json.dumps(report)
    assert rig.env_other not in body
    # The referenced value may itself contain the other one (/work/build/dist holds
    # /work/build): its own occurrences are permitted, so the search runs on what is left
    # once they are removed. When it does not contain the other, the whole report is searched
    other, referenced = json.dumps(rig.env_other_value)[1:-1], json.dumps(rig.env_value)[1:-1]
    rest = body.replace(referenced, '') if other in referenced else body
    assert other not in rest


async def test_a_spec_override_starts_a_control_with_it_and_is_never_dropped_silently(rig):
    _need_launcher_env(rig)
    # A project of its own, so no live @spec control exists before the first call
    pipe = _pipeline(f'doorsprobe_override_{rig.nonce}', label='${' + rig.env_name + '}')
    first, second = f'first-{rig.nonce}', f'second-{rig.nonce}'

    # The control starts with the call's override over the environment's value
    report = (await rig.call('spec', [{'op': 'report'}], pipe=pipe, env={rig.env_name: first})).value(0)
    assert report['configLabel'] == first
    assert report['caller']['env'][rig.env_name] == first

    # Another override for the same pipe: either a new control carries it, or
    # the server says it ignored it; silently serving the old value is neither
    result = await rig.submit('spec', [{'op': 'report'}], pipe=pipe, env={rig.env_name: second})
    label = Report('spec', result).value(0)['configLabel']
    assert label == second or 'env' in (result.get('ignored') or []), (label, result.get('ignored'))


async def test_a_submit_with_other_values_runs_them_on_the_same_control(rig):
    _need_launcher_env(rig)
    # A project of its own, so the first call creates the control
    pipe = _pipeline(f'doorsprobe_resubmit_{rig.nonce}', label='${' + rig.env_name + '}')
    first, second = f'first-{rig.nonce}', f'second-{rig.nonce}'
    before = await rig.submit('spec', [{'op': 'report'}], pipe=pipe, env={rig.env_name: first})
    started = (await rig.client.get_task_status(before['token'])).get('startTime')

    # The new values go on the live control in place: the same control id
    # answers, the request runs with them, and nothing is listed as ignored
    after = await rig.submit('spec', [{'op': 'report'}], pipe=pipe, env={rig.env_name: second})
    report = Report('spec', after).value(0)
    assert after['token'] == before['token']
    assert report['configLabel'] == second and report['caller']['env'][rig.env_name] == second
    assert 'env' not in (after.get('ignored') or [])

    # The probe is a request source: its engine was not started again for the
    # new values (every start stamps a new start time on the engine's status)
    assert started and (await rig.client.get_task_status(after['token'])).get('startTime') == started


async def test_a_use_with_other_values_attaches_with_use_existing_and_says_so(rig):
    _need_launcher_env(rig)
    pipe = _pipeline(f'doorsprobe_reuse_{rig.nonce}', label='${' + rig.env_name + '}')
    first = await rig.client.use(pipeline=pipe, env={rig.env_name: f'first-{rig.nonce}'})
    rig.tokens.add(first['token'])

    # useExisting attaches to the live control as it runs and names what it ignored
    again = await rig.client.use(pipeline=pipe, env={rig.env_name: f'second-{rig.nonce}'}, use_existing=True)
    assert again['token'] == first['token']
    assert 'env' in (again.get('ignored') or [])


async def test_a_use_with_other_values_is_refused_naming_the_variable_not_the_value(rig):
    _need_launcher_env(rig)
    pipe = _pipeline(f'doorsprobe_refuse_{rig.nonce}', label='${' + rig.env_name + '}')
    first, second = f'first-{rig.nonce}', f'second-{rig.nonce}'
    started = await rig.client.use(pipeline=pipe, env={rig.env_name: first})
    rig.tokens.add(started['token'])

    # Without useExisting the call is refused: the code, the variable's name,
    # the two ways out, and neither value
    with pytest.raises(Exception) as err:
        await rig.client.use(pipeline=pipe, env={rig.env_name: second})
    message = str(err.value)
    assert getattr(err.value, 'code', None) == 'TASK_ENV_CHANGED', (getattr(err.value, 'code', None), message)
    assert rig.env_name in message and 'restart' in message and 'useExisting' in message
    assert first not in message and second not in message


async def test_a_published_call_ignores_an_override_and_says_so(rig):
    _need_launcher_env(rig)
    result = await rig.submit('me', [{'op': 'report'}], pipe='env', env={rig.env_name: f'spec-{rig.nonce}'})
    assert 'env' in (result.get('ignored') or [])
    assert Report('me', result).value(0)['configLabel'] == rig.env_value


async def test_an_unset_variable_stays_a_placeholder(rig):
    unset = '${' + f'{rig.env_name}_UNSET' + '}'
    pipe = _pipeline(f'doorsprobe_unset_{rig.nonce}', label=unset)
    assert (await rig.call('spec', [{'op': 'report'}], pipe=pipe)).value(0)['configLabel'] == unset


@pytest.mark.parametrize('name', ['PATH', 'HOME', 'RR_SIGNING_KEY', 'RR_STORE_URL', 'RR_BASE_URL'])
async def test_a_placeholder_outside_the_pipeline_namespace_refuses_the_start(rig, name):
    pipe = _pipeline(f'doorsprobe_leak_{rig.nonce}', label='${' + name + '}')
    with pytest.raises(Exception, match='placeholders'):
        await rig.call('spec', [{'op': 'report'}], pipe=pipe)


@pytest.mark.parametrize('rung', RUNGS)
async def test_the_engine_process_holds_no_server_setting(rig, rung):
    names = {name.upper() for name in (await rig.call(rung, [{'op': 'processEnv'}])).value(0)}

    # Of the server's own settings (RR_*), only the few it hands every engine
    # on purpose, and none of the database plumbing it strips by hand
    assert sorted(name for name in names if name.startswith('RR_') and name not in ENGINE_RR_NAMES) == []
    assert names.isdisjoint(STRIPPED_DB_NAMES)
    # Nor any name of the clients' namespace, but the engine's crash-reporting overrides when the server has them:
    # the launcher's ROCKETRIDE_* values reach a config, never the process
    client_names = [name for name in names if name.startswith('ROCKETRIDE_')]
    assert sorted(name for name in client_names if name not in ENGINE_CLIENT_NAMESPACE_NAMES) == []
