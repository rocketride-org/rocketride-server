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
A published agent's requirements are a function of the versions actually served.

The registry (publish rows, artifacts, an app's recorded pipes) and the
keyring are stand-ins; a stored pipeline's needs are written into it as
``needs``, so each test reads what it serves. The recompute itself, its
merge, its single writer and its ordering are the module's own.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from typing import Any, Dict, List

import pytest

from ai.account.store import Store
from ai.credentials.keyring import set_keyring_backend
from ai.modules.task import served_requirements as served
from ai.modules.task.task_credentials import record_requirements
from tests.ai.account.test_app_build import _TextBlobStore

#: The module's own extraction, kept before the fixture replaces it.
_REAL_NEEDS = served._needs

ORG = 'org-1'
PIPE = 'acme.docBrain'
APP = 'acme.brandy'


def _need(node_id: str, kind: str = 'qdrant', scopes=('read',)) -> Dict[str, Any]:
    return {'node_id': node_id, 'type': kind, 'scopes': list(scopes), 'title': '', 'pipeline': ''}


def _row(version: int, audience: Dict[str, str], state: str = 'enabled', review: str = 'private', build=None):
    row = {'version': version, 'state': state, 'artifactState': review, 'audience': audience}
    if build is not None:
        row['artifactBuild'] = build
    return row


TEAM = {'type': 'team', 'id': 'team-1'}
OTHER_TEAM = {'type': 'team', 'id': 'team-2'}
PUBLIC = {'type': 'public', 'id': ''}


class _Keyring:
    """The keyring's requirement rows, by (org, key, recorder)."""

    def __init__(self) -> None:
        self.needs: Dict[tuple, List[Dict[str, Any]]] = {}
        self.writes: List[str] = []

    def put_requirements(self, *, org_id, pipeline_key, nodes, recorded_by=None):
        self.writes.append(pipeline_key)
        self.needs[(org_id, pipeline_key, recorded_by)] = [dict(node) for node in nodes]

    def requirements(self, *, org_id, pipeline_key=None):
        return [
            {'pipeline_key': key, 'recorded_by': recorder, **node}
            for (org, key, recorder), nodes in self.needs.items()
            if org == org_id and pipeline_key in (None, key)
            for node in nodes
        ]

    def rows(self, key: str) -> List[Dict[str, Any]]:
        return self.needs.get((ORG, key, None), [])


class _Registry:
    """The account's registry: kinds, publish rows, artifacts."""

    def __init__(self) -> None:
        self.kinds = {PIPE: 'pipe', APP: 'app'}
        self.publishes: Dict[str, List[Dict[str, Any]]] = {PIPE: [], APP: []}
        self.artifacts: Dict[int, Dict[str, Any]] = {}
        self.review_ladder = True
        self.fail = False

    def platform_org_id(self) -> str:
        # No platform org here: the dev-tool rule (app_rows.needs_subscription) applies to none of these apps
        return ''

    async def deployments_kinds(self, org_id, names):
        return {name: self.kinds[name] for name in names if name in self.kinds}

    async def publish_of_app(self, org_id, kind, artifact_id):
        if self.fail:
            raise OSError('the registry is down')
        return list(self.publishes.get(artifact_id, []))

    async def deployments_artifact(self, org_id, project_id, version):
        # The artifacts are the publisher's (ORG): a read from any other org finds none
        # (CodeRabbit on #3745: a cross-org run must read the content from the publisher too)
        if org_id != ORG:
            raise KeyError(f'{org_id} holds no version {version} of {project_id}')
        return self.artifacts[version]


@pytest.fixture
def world(monkeypatch):
    """A fresh process: the keyring, the registry and the needs a stored pipeline declares."""
    import ai.account

    served.reset()
    ring, registry = _Keyring(), _Registry()
    set_keyring_backend(ring)
    monkeypatch.setattr(ai.account, 'account', registry)

    def needs(pipeline):
        # As the module's own reads a stored pipe: flat, or wrapped under "pipeline"
        flat = (pipeline or {}).get('pipeline', pipeline or {})
        return [dict(node) for node in flat.get('needs', [])]

    monkeypatch.setattr(served, '_needs', needs)
    yield ring, registry
    set_keyring_backend(None)
    served.reset()


def _serve(registry, version, *rows):
    registry.publishes[PIPE] = [row for row in registry.publishes[PIPE] if row['version'] != version] + list(rows)


# ==== Pipes ======================================================================


@pytest.mark.asyncio
async def test_an_added_version_served_nowhere_records_nothing_and_served_to_a_team_it_does(world):
    ring, registry = world
    registry.artifacts[1] = {'needs': [_need('store_1')]}

    # Added, pending review on the store: nothing a run can resolve
    _serve(registry, 1, _row(1, PUBLIC, review='submit'))
    await served.on_serve_change(ORG, PIPE, 'add')
    assert ring.rows(PIPE) == []

    # Served to a team: its members, and everyone in the org, can choose before any run
    _serve(registry, 1, _row(1, TEAM))
    await served.on_serve_change(ORG, PIPE, 'deploy')
    assert ring.rows(PIPE) == [_need('store_1')]


@pytest.mark.asyncio
async def test_a_pending_version_never_takes_a_live_versions_row_and_a_served_one_takes_it_only_when_wider(world):
    # The parity walk: v1 served, v2 pending with store_1's type changed, v2 served
    ring, registry = world
    registry.artifacts[1] = {'needs': [_need('store_1', 'qdrant')]}
    registry.artifacts[2] = {'needs': [_need('store_1', 'milvus'), _need('llm_1', 'openai')]}

    _serve(registry, 1, _row(1, TEAM))
    await served.on_serve_change(ORG, PIPE, 'deploy')
    assert ring.rows(PIPE) == [_need('store_1', 'qdrant')]

    # v2 on the store, pending: nothing changes, so a member choosing for v1 still can
    _serve(registry, 2, _row(2, PUBLIC, review='submit'))
    await served.on_serve_change(ORG, PIPE, 'submit')
    assert ring.rows(PIPE) == [_need('store_1', 'qdrant')]

    # v2 served to one other team: one audience each, the newer wins store_1; v1's node set stays offered
    _serve(registry, 2, _row(2, OTHER_TEAM))
    await served.on_serve_change(ORG, PIPE, 'deploy')
    assert ring.rows(PIPE) == [_need('store_1', 'milvus'), _need('llm_1', 'openai')]

    # v1 served more widely again (two teams): its type comes back, v2's other node stays
    _serve(registry, 1, _row(1, TEAM), _row(1, {'type': 'team', 'id': 'team-3'}))
    await served.on_serve_change(ORG, PIPE, 'deploy')
    assert ring.rows(PIPE) == [_need('store_1', 'qdrant'), _need('llm_1', 'openai')]


@pytest.mark.asyncio
async def test_two_served_versions_of_one_type_ask_for_both_versions_scopes(world):
    ring, registry = world
    registry.artifacts[1] = {'needs': [_need('store_1', scopes=('read', 'docs'))]}
    registry.artifacts[2] = {'needs': [_need('store_1', scopes=('read', 'invoices'))]}
    _serve(registry, 1, _row(1, TEAM))
    _serve(registry, 2, _row(2, OTHER_TEAM))

    await served.on_serve_change(ORG, PIPE, 'deploy')
    assert ring.rows(PIPE) == [_need('store_1', scopes=('read', 'invoices', 'docs'))]


@pytest.mark.asyncio
async def test_the_last_served_version_withdrawn_clears_the_rows_and_a_run_event_changes_nothing(world):
    ring, registry = world
    registry.artifacts[1] = {'needs': [_need('store_1')]}
    _serve(registry, 1, _row(1, TEAM))
    await served.on_serve_change(ORG, PIPE, 'deploy')

    # A run's own events serve nothing new: not even read
    registry.fail = True
    await served.on_serve_change(ORG, PIPE, 'run')
    registry.fail = False
    assert ring.rows(PIPE) == [_need('store_1')]

    _serve(registry, 1, _row(1, TEAM, state='disabled'))
    await served.on_serve_change(ORG, PIPE, 'disabled')
    assert ring.rows(PIPE) == []


@pytest.mark.asyncio
async def test_a_registry_that_cannot_be_read_leaves_the_rows_and_never_raises(world, monkeypatch):
    ring, registry = world
    registry.artifacts[1] = {'needs': [_need('store_1')]}
    _serve(registry, 1, _row(1, TEAM))
    await served.on_serve_change(ORG, PIPE, 'deploy')
    warned: List[str] = []
    monkeypatch.setattr(served, 'warning', warned.append)

    registry.fail = True
    await served.on_serve_change(ORG, PIPE, 'deploy')
    assert ring.rows(PIPE) == [_need('store_1')]
    assert len(warned) == 1 and 'OSError' in warned[0] and 'down' not in warned[0]


@pytest.mark.asyncio
@pytest.mark.full
async def test_a_serve_change_during_a_recompute_runs_it_again_so_the_newer_set_stands(world, monkeypatch):
    ring, registry = world
    registry.artifacts[1] = {'needs': [_need('store_1')]}
    registry.artifacts[2] = {'needs': [_need('llm_1', 'openai')]}
    _serve(registry, 1, _row(1, TEAM))
    real = served.recompute
    calls = []

    async def recompute(org_id, artifact_id, served_org=''):
        calls.append(1)
        await real(org_id, artifact_id, served_org)
        if len(calls) == 1:
            # v1 withdrawn and v2 served while the first recompute wrote v1's set: the
            # concurrent serve change bumps the epoch, then waits on the lock this holds
            registry.publishes[PIPE] = [_row(2, TEAM)]
            later.append(asyncio.ensure_future(served.on_serve_change(ORG, PIPE, 'deploy')))
            await asyncio.sleep(0)

    later: List[Any] = []
    monkeypatch.setattr(served, 'recompute', recompute)
    await served.on_serve_change(ORG, PIPE, 'deploy')
    # The first change's own loop ran again behind the newer epoch: the newer set stands already
    assert len(calls) == 2 and ring.rows(PIPE) == [_need('llm_1', 'openai')]
    await asyncio.wait_for(later[0], 1.0)
    assert ring.rows(PIPE) == [_need('llm_1', 'openai')]


# ==== Runs and validations ========================================================


@pytest.mark.asyncio
async def test_a_run_of_a_published_key_writes_no_rows_of_its_own_and_recomputes_once_per_process(world):
    # R301: a run of an old version used to replace the org's rows with its own nodes
    ring, registry = world
    registry.artifacts[2] = {'needs': [_need('store_1'), _need('llm_1', 'openai')]}
    _serve(registry, 2, _row(2, TEAM))
    # Rows an older server's run wrote, from an older version: never left to mix
    ring.needs[(ORG, PIPE, None)] = [_need('old_node', 'cohere')]

    await record_requirements(ORG, PIPE, [_need('old_node', 'cohere')], 'user-a')
    assert ring.rows(PIPE) == [_need('store_1'), _need('llm_1', 'openai')]

    # Once per key in this process: a second run neither writes nor recomputes
    ring.writes.clear()
    registry.fail = True
    await record_requirements(ORG, PIPE, [_need('old_node', 'cohere')], 'user-b')
    assert ring.writes == []


@pytest.mark.asyncio
async def test_a_sent_runs_rows_are_its_senders_beside_the_orgs_and_ask_for_no_recompute(world):
    """A developer sends an edited copy of a pipe they published: their rows under its key, the org's left as served."""
    ring, registry = world
    registry.artifacts[1] = {'needs': [_need('store_1')]}
    _serve(registry, 1, _row(1, TEAM))
    await served.on_serve_change(ORG, PIPE, 'deploy')
    ring.writes.clear()
    registry.fail = True

    await record_requirements(
        ORG, PIPE, [_need('store_1', scopes=('read', 'docs')), _need('llm_1', 'openai')], 'user-a', sent=True
    )

    assert ring.needs == {
        (ORG, PIPE, None): [_need('store_1')],
        (ORG, PIPE, 'user-a'): [_need('store_1', scopes=('read', 'docs')), _need('llm_1', 'openai')],
    }
    # The registry was never asked: a sent run's rows are its sender's, never a recompute's
    assert ring.writes == [PIPE]


@pytest.mark.asyncio
async def test_a_persons_rows_under_a_published_key_survive_every_recompute(world):
    """A recompute writes the rows nobody recorded, whole; a sender's rows under the same key are never its to replace."""
    ring, registry = world
    mine = [_need('llm_1', 'openai')]
    ring.needs[(ORG, PIPE, 'user-a')] = list(mine)
    registry.artifacts[1] = {'needs': [_need('store_1')]}
    registry.artifacts[2] = {'needs': [_need('store_2')]}

    # Served, changed, then withdrawn: the org's rows follow every serve change, the person's stay
    _serve(registry, 1, _row(1, TEAM))
    await served.on_serve_change(ORG, PIPE, 'deploy')
    assert ring.rows(PIPE) == [_need('store_1')] and ring.needs[(ORG, PIPE, 'user-a')] == mine
    _serve(registry, 1, _row(1, TEAM, state='disabled'))
    _serve(registry, 2, _row(2, TEAM))
    await served.on_serve_change(ORG, PIPE, 'deploy')
    assert ring.rows(PIPE) == [_need('store_2')] and ring.needs[(ORG, PIPE, 'user-a')] == mine
    _serve(registry, 2, _row(2, TEAM, state='disabled'))
    await served.on_serve_change(ORG, PIPE, 'disabled')
    assert ring.rows(PIPE) == [] and ring.needs[(ORG, PIPE, 'user-a')] == mine


@pytest.mark.asyncio
@pytest.mark.full
async def test_a_runs_wait_for_the_first_recompute_is_bounded_and_the_recompute_goes_on(world, monkeypatch):
    ring, registry = world
    registry.artifacts[1] = {'needs': [_need('store_1')]}
    _serve(registry, 1, _row(1, TEAM))
    monkeypatch.setattr(served, 'RUN_BOUND', 0.05)
    warned: List[str] = []
    monkeypatch.setattr(served, 'warning', warned.append)
    gate = asyncio.Event()
    real = served.recompute

    async def slow(org_id, artifact_id, served_org=''):
        await gate.wait()
        await real(org_id, artifact_id, served_org)

    monkeypatch.setattr(served, 'recompute', slow)
    await asyncio.wait_for(served.on_run(ORG, PIPE), 1.0)
    assert ring.rows(PIPE) == [] and 'still being recomputed' in warned[0]

    gate.set()
    for _ in range(50):
        if ring.rows(PIPE):
            break
        await asyncio.sleep(0.01)
    assert ring.rows(PIPE) == [_need('store_1')]


def test_the_artifact_of_a_key():
    assert served.artifact_of_key(PIPE) == PIPE
    assert served.artifact_of_key(f'app:{APP}/doc') == APP
    assert served.artifact_of_key('') is None


# ==== Apps =======================================================================


def _app_version(monkeypatch, entries: Dict[int, Any], files: Dict[str, bytes]):
    """An app's registry entries by version and its source files by path, all the publisher's (ORG)."""
    import ai.account.app_deploy as app_deploy
    import ai.modules.task.app_pipe as app_pipe

    async def entry_of(org_id, artifact_id, version):
        # A read from any org but the publisher's finds no entry (CodeRabbit on #3745)
        return entries.get(version) if org_id == ORG else None

    async def read(path):
        return files[path]

    monkeypatch.setattr(app_deploy, 'registry_entry_of', entry_of)
    monkeypatch.setattr(app_pipe, 'read_store_bytes', read)


def _pipe_file(needs):
    raw = json.dumps({'pipeline': {'project_id': 'doc', 'needs': needs}}).encode()
    return raw, hashlib.sha256(raw).hexdigest()


@pytest.mark.asyncio
async def test_an_app_version_served_records_each_listed_pipe_under_its_app_key(world, monkeypatch):
    ring, registry = world
    raw, digest = _pipe_file([_need('store_1')])
    path = 'orgs/org-1/files/.deployments/acme.brandy/v000001'
    _app_version(
        monkeypatch,
        {
            1: {
                'artifactPath': f'{path}.json',
                'metadata': {'pipes': [{'path': 'p/doc.pipe', 'projectId': 'doc', 'sha256': digest}]},
            }
        },
        {f'{path}/source/p/doc.pipe': raw},
    )
    # Uploaded, still building: not served
    registry.publishes[APP] = [_row(1, TEAM, build='building')]
    await served.on_serve_change(ORG, APP, 'deploy')
    assert ring.rows(f'app:{APP}/doc') == []

    registry.publishes[APP] = [_row(1, TEAM, build='ok')]
    await served.on_serve_change(ORG, APP, 'build')
    assert ring.rows(f'app:{APP}/doc') == [_need('store_1')]

    # A file that is not the one the version recorded is never read: what it needs is unknown, not empty
    # (review M2), so the rows the readable version wrote are kept, never emptied
    registry.publishes[APP] = [_row(1, TEAM, build='ok')]
    _app_version(
        monkeypatch,
        {
            1: {
                'artifactPath': f'{path}.json',
                'metadata': {'pipes': [{'path': 'p/doc.pipe', 'projectId': 'doc', 'sha256': '0' * 64}]},
            }
        },
        {f'{path}/source/p/doc.pipe': raw},
    )
    await served.on_serve_change(ORG, APP, 'deploy')
    assert ring.rows(f'app:{APP}/doc') == [_need('store_1')]


@pytest.mark.asyncio
async def test_an_app_version_that_recorded_no_pipes_keeps_the_rows_older_servers_wrote(world, monkeypatch):
    # R303 and review M2: a version deployed before apps recorded their pipes names none, so what
    # its pipes need is UNKNOWN, not empty: the rows older servers' runs wrote are kept
    ring, registry = world
    _app_version(monkeypatch, {1: {'artifactPath': 'orgs/org-1/files/x.json', 'metadata': {}}}, {})
    registry.publishes[APP] = [_row(1, TEAM, build='ok')]
    ring.needs[(ORG, f'app:{APP}/doc', None)] = [_need('store_1')]

    assert await served.on_serve_change(ORG, APP, 'deploy') is True
    assert ring.rows(f'app:{APP}/doc') == [_need('store_1')]


@pytest.mark.asyncio
async def test_an_app_pipe_that_is_not_the_file_it_shipped_keeps_its_rows(world, monkeypatch):
    # Review M2: a sha256 mismatch is unknown, not empty
    ring, registry = world
    raw, _ = _pipe_file([_need('store_1')])
    entry = {
        'artifactPath': 'orgs/org-1/files/x.json',
        'metadata': {'pipes': [{'projectId': 'doc', 'path': 'doc.pipe', 'sha256': '0' * 64}]},
    }
    _app_version(monkeypatch, {1: entry}, {'orgs/org-1/files/x/source/doc.pipe': raw})
    monkeypatch.setattr(served, 'warning', lambda text: None)
    registry.publishes[APP] = [_row(1, TEAM, build='ok')]
    ring.needs[(ORG, f'app:{APP}/doc', None)] = [_need('store_1')]

    await served.on_serve_change(ORG, APP, 'deploy')
    assert ring.rows(f'app:{APP}/doc') == [_need('store_1')]


# ==== An app's pipe on a backend that keeps text as UTF-8 (Azure's semantics) =====

#: A pipe's name, by what its bytes are: plain ASCII; characters above U+00FF, which write_bytes'
#: encoding never produces; Latin-1-range characters only, whose two readings are both well-formed
NAMES = {
    'ascii': 'Doc brain',
    'above U+00FF': 'Doc brain — 文档',
    'latin-1 range': 'Café über straße',
}

#: The two writers of a source/ tree: the deploy stores the file raw, the seeder through write_bytes
WRITERS = {'raw as the deploy writes': 'write_object', 'write_bytes as the seeder writes': 'write_bytes'}


def _named_pipe_file(name: str) -> bytes:
    """A pipe needing ``store_1``, its name as given (UTF-8, not escaped)."""
    pipeline = {'project_id': 'doc', 'name': name, 'needs': [_need('store_1')]}
    return json.dumps({'pipeline': pipeline}, ensure_ascii=False).encode('utf-8')


def _app_in_text_store(monkeypatch, recorded: bytes):
    """Version 1 of the app, its one pipe recorded as ``recorded``, its source tree in a text backend read for real.

    Returns:
        ``(backend, the pipe's store path)``.
    """
    import ai.account.app_deploy as app_deploy

    path = 'orgs/org-1/files/.deployments/acme.brandy/v000001'
    pipes = [{'path': 'p/doc.pipe', 'projectId': 'doc', 'sha256': hashlib.sha256(recorded).hexdigest()}]
    entry = {'artifactPath': f'{path}.json', 'metadata': {'pipes': pipes}}

    async def entry_of(org_id, artifact_id, version):
        return entry if (org_id, version) == (ORG, 1) else None

    backend = _TextBlobStore()
    monkeypatch.setattr(app_deploy, 'registry_entry_of', entry_of)
    monkeypatch.setattr(Store, '_instance', Store(backend))
    return backend, f'{path}/source/p/doc.pipe'


@pytest.mark.asyncio
@pytest.mark.parametrize('writer', list(WRITERS.values()), ids=list(WRITERS))
@pytest.mark.parametrize('name', list(NAMES.values()), ids=list(NAMES))
async def test_an_app_pipe_on_a_text_backend_is_read_whichever_writer_stored_it(world, monkeypatch, name, writer):
    """The stored object is read raw; the raw bytes or their Latin-1 pair decoding, whichever is recorded, is read."""
    ring, registry = world
    original = _named_pipe_file(name)
    backend, where = _app_in_text_store(monkeypatch, original)
    await getattr(backend, writer)(where, original)
    registry.publishes[APP] = [_row(1, TEAM, build='ok')]

    assert await served.on_serve_change(ORG, APP, 'deploy') is True
    assert ring.rows(f'app:{APP}/doc') == [_need('store_1')]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'stored, writer',
    [
        (_named_pipe_file('Doc brain (changed)'), 'write_object'),
        (_named_pipe_file('Doc brain — 文档 (changed)'), 'write_object'),
        (_named_pipe_file('Café über straße (changed)'), 'write_object'),
        (_named_pipe_file('Café über straße (changed)'), 'write_bytes'),
        (b'\x89PNG\r\n\x1a\n' + bytes(range(256)), 'write_object'),
    ],
    ids=['ascii', 'above U+00FF', 'latin-1 range raw', 'latin-1 range through write_bytes', 'not UTF-8'],
)
async def test_an_app_pipe_on_a_text_backend_matching_neither_reading_keeps_its_rows(
    world, monkeypatch, stored, writer
):
    """Neither reading is the recorded file: the key is unknown, as for any changed file, and nothing raises."""
    ring, registry = world
    backend, where = _app_in_text_store(monkeypatch, _named_pipe_file(NAMES['latin-1 range']))
    await getattr(backend, writer)(where, stored)
    warned: List[str] = []
    monkeypatch.setattr(served, 'warning', warned.append)
    registry.publishes[APP] = [_row(1, TEAM, build='ok')]
    ring.needs[(ORG, f'app:{APP}/doc', None)] = [_need('store_1')]

    assert await served.on_serve_change(ORG, APP, 'deploy') is True
    assert ring.rows(f'app:{APP}/doc') == [_need('store_1')]
    assert warned and all('is not the file it shipped' in text for text in warned)


# ==== Review M1, M3, M4, M5 ========================================================


@pytest.mark.asyncio
async def test_a_member_of_another_org_running_a_public_pipe_gets_rows_read_from_the_publishers_org(world):
    # Review M1: an org B member runs org A's public pipe. The served versions are A's; the rows are written
    # for B, so B's connections screen has the agent's needs. Before, B's (empty) registry was read and B's
    # rows emptied
    ring, registry = world
    publisher, caller = ORG, 'org-b'
    registry.artifacts[1] = {'needs': [_need('store_1')]}
    _serve(registry, 1, _row(1, PUBLIC, review='ready'))
    real_publishes = registry.publish_of_app

    async def publish_of_app(org_id, kind, artifact_id):
        # Only the publisher's org has the pipe's publish rows
        return await real_publishes(org_id, kind, artifact_id) if org_id == publisher else []

    registry.publish_of_app = publish_of_app
    ring.needs[(caller, PIPE, None)] = [_need('store_1')]

    await record_requirements(caller, PIPE, [], 'user-b', served_org=publisher)
    assert ring.needs[(caller, PIPE, None)] == [_need('store_1')]
    # The publisher's own rows are not touched by B's run
    assert (publisher, PIPE, None) not in ring.needs


def _cross_org(registry):
    """Org A publishes the pipe; org B's registry has none of its rows."""
    real_publishes = registry.publish_of_app

    async def publish_of_app(org_id, kind, artifact_id):
        return await real_publishes(org_id, kind, artifact_id) if org_id == ORG else []

    registry.publish_of_app = publish_of_app


@pytest.mark.asyncio
async def test_another_orgs_member_never_gets_the_nodes_of_a_version_served_only_inside_the_publisher(world):
    # Review of 12d54546c8, HIGH 1: org A serves v1 publicly and v2 to its own team only. An org B member's
    # run counted every unblocked row of A, so B's rows showed v2's node ids, titles and scope names. Across
    # orgs only @public reaches the caller (pipe_deploy.resolve_pins), so only v1 is read
    ring, registry = world
    caller = 'org-b'
    registry.artifacts[1] = {'needs': [_need('store_1')]}
    registry.artifacts[2] = {'needs': [_need('store_internal')]}
    _serve(registry, 1, _row(1, PUBLIC, review='ready'))
    _serve(registry, 2, _row(2, TEAM))
    _cross_org(registry)

    await record_requirements(caller, PIPE, [], 'user-b', served_org=ORG)
    assert ring.needs[(caller, PIPE, None)] == [_need('store_1')]

    # The publisher's own org still reads every version it serves its own people
    await served.recompute(ORG, PIPE)
    assert _need('store_internal') in ring.rows(PIPE)


@pytest.mark.asyncio
async def test_a_publishers_serve_change_makes_another_orgs_next_run_recompute(world):
    # Review 2 of 299, item 4: a serve change recomputed only the publisher's rows; org B's run of the
    # public pipe was marked done, so B kept a withdrawn version's titles and scope names until a restart
    ring, registry = world
    caller = 'org-b'
    registry.artifacts[1] = {'needs': [_need('store_old')]}
    registry.artifacts[2] = {'needs': [_need('store_new')]}
    _serve(registry, 1, _row(1, PUBLIC, review='ready'))
    _cross_org(registry)

    await served.on_run(caller, PIPE, served_org=ORG)
    assert ring.needs[(caller, PIPE, None)] == [_need('store_old')]

    # A withdraws v1 and serves v2 publicly
    _serve(registry, 1, _row(1, PUBLIC, state='disabled', review='ready'))
    _serve(registry, 2, _row(2, PUBLIC, review='ready'))
    served.schedule_serve_change(ORG, PIPE, 'publish')
    await asyncio.gather(*list(served._tasks))

    await served.on_run(caller, PIPE, served_org=ORG)
    assert ring.needs[(caller, PIPE, None)] == [_need('store_new')]


@pytest.mark.asyncio
@pytest.mark.full
async def test_a_publishers_serve_change_during_another_orgs_first_run_leaves_that_run_to_recompute_again(
    world, monkeypatch
):
    # CodeRabbit on #3745: the test above lets B's recompute end before A's serve change. Here B's first
    # run has read A's old versions when A serves new ones: A's change forgot only B's DONE runs, and B's
    # run, still pending, was then marked done with the old rows, so B's next run never recomputed
    ring, registry = world
    caller = 'org-b'
    registry.artifacts[1] = {'needs': [_need('store_old')]}
    registry.artifacts[2] = {'needs': [_need('store_new')]}
    _serve(registry, 1, _row(1, PUBLIC, review='ready'))
    _cross_org(registry)
    real_needs = served._pipe_needs
    reached, gate = asyncio.Event(), asyncio.Event()

    async def paused(org_id, pipe_id, versions):
        # B's first recompute holds here, its served versions (A's v1) read
        if not reached.is_set():
            reached.set()
            await gate.wait()
        return await real_needs(org_id, pipe_id, versions)

    monkeypatch.setattr(served, '_pipe_needs', paused)
    first = asyncio.ensure_future(served.on_run(caller, PIPE, served_org=ORG))
    await asyncio.wait_for(reached.wait(), 1.0)

    # A withdraws v1 and serves v2 publicly while B's recompute is under way
    _serve(registry, 1, _row(1, PUBLIC, state='disabled', review='ready'))
    _serve(registry, 2, _row(2, PUBLIC, review='ready'))
    pending = set(served._tasks)
    served.schedule_serve_change(ORG, PIPE, 'publish')
    await asyncio.wait_for(asyncio.gather(*(served._tasks - pending)), 1.0)

    gate.set()
    await asyncio.wait_for(first, 1.0)
    await asyncio.wait_for(asyncio.gather(*list(served._tasks)), 1.0)
    # B's recompute wrote what it read before the change; its next run reads A's serve again
    assert ring.needs[(caller, PIPE, None)] == [_need('store_old')]
    await served.on_run(caller, PIPE, served_org=ORG)
    assert ring.needs[(caller, PIPE, None)] == [_need('store_new')]


def _subscription_app(registry, monkeypatch) -> Dict[str, Any]:
    """
    ORG's app with a free public v1 and a subscriber-only public v2, read from org B.

    Returns:
        Whether each org holds the subscription; an exception there is the lookup failing.
    """
    free_raw, free_digest = _pipe_file([_need('store_free')])
    paid_raw, paid_digest = _pipe_file([_need('store_paid')])
    entries, files = {}, {}
    for version, raw, digest in ((1, free_raw, free_digest), (2, paid_raw, paid_digest)):
        path = f'orgs/{ORG}/files/.deployments/{APP}/v00000{version}'
        entries[version] = {
            'artifactPath': f'{path}.json',
            'metadata': {'pipes': [{'path': 'p/doc.pipe', 'projectId': 'doc', 'sha256': digest}]},
        }
        files[f'{path}/source/p/doc.pipe'] = raw
    _app_version(monkeypatch, entries, files)
    free = {**_row(1, PUBLIC, review='ready', build='ok'), 'snapshot': {'mode': 'free'}}
    paid = {**_row(2, PUBLIC, review='ready', build='ok'), 'snapshot': {'mode': 'subscription'}}
    registry.publishes[APP] = [free, paid]
    _cross_org(registry)
    holds: Dict[str, Any] = {'org-b': False}

    async def has_subscription(org_id, registry_name):
        # The account's own question, as app_deploy.org_subscribed asks it of the store gate
        held = holds.get(org_id, False)
        if isinstance(held, Exception):
            raise held
        return held

    registry.has_subscription = has_subscription
    return holds


@pytest.mark.asyncio
async def test_another_orgs_member_reads_a_subscription_apps_version_only_with_the_subscription(world, monkeypatch):
    # Review 2 of 299, item 6: a free and a subscriber-only public version of one app at once. Across orgs
    # the subscriber-only one counts only for an org that holds the subscription (app_rows.needs_subscription
    # and app_deploy.org_subscribed, the bundle gate's own rule): never its titles to a non-subscriber
    ring, registry = world
    caller = 'org-b'
    holds = _subscription_app(registry, monkeypatch)

    await served.recompute(caller, APP, served_org=ORG)
    assert ring.needs[(caller, f'app:{APP}/doc', None)] == [_need('store_free')]

    holds['org-b'] = True
    await served.recompute(caller, APP, served_org=ORG)
    rows = ring.needs[(caller, f'app:{APP}/doc', None)]
    assert _need('store_paid') in rows


@pytest.mark.asyncio
async def test_a_subscription_lookup_that_fails_keeps_the_rows_and_is_asked_again_on_the_next_run(world, monkeypatch):
    # CodeRabbit on #3745: app_deploy.org_subscribed reads a failed lookup as "not subscribed", so the
    # recompute dropped the subscriber-only version, emptied its rows and marked the run done. A lookup
    # that fails is unknown: the rows stay and the next run asks again; a lookup that answers no drops it
    ring, registry = world
    caller = 'org-b'
    holds = _subscription_app(registry, monkeypatch)
    registry.publishes[APP] = [row for row in registry.publishes[APP] if row['version'] == 2]
    ring.needs[(caller, f'app:{APP}/doc', None)] = [_need('store_paid')]
    monkeypatch.setattr(served, 'warning', lambda text: None)

    holds['org-b'] = OSError('the billing store is down')
    await served.on_run(caller, f'app:{APP}/doc', served_org=ORG)
    assert ring.needs[(caller, f'app:{APP}/doc', None)] == [_need('store_paid')]

    holds['org-b'] = False
    await served.on_run(caller, f'app:{APP}/doc', served_org=ORG)
    assert ring.needs[(caller, f'app:{APP}/doc', None)] == []


@pytest.mark.asyncio
async def test_a_blocked_subscription_version_is_never_asked_about(world, monkeypatch):
    # CodeRabbit on #3745, round 2: a disabled subscriber-only version beside an enabled free one still asked
    # the subscription; that lookup failing stopped the recompute, so neither version's rows were written
    ring, registry = world
    caller = 'org-b'
    holds = _subscription_app(registry, monkeypatch)
    free, paid = registry.publishes[APP]
    registry.publishes[APP] = [free, {**paid, 'state': 'disabled'}]
    holds['org-b'] = OSError('the billing store is down')

    await served.recompute(caller, APP, served_org=ORG)
    assert ring.needs[(caller, f'app:{APP}/doc', None)] == [_need('store_free')]


@pytest.mark.asyncio
async def test_a_caller_who_subscribes_after_a_run_gets_the_paid_versions_rows_on_the_next_run(world, monkeypatch):
    # CodeRabbit on #3745, round 2: the first run, before the subscription, wrote the free version's rows only
    # and was marked done, so after subscribing the caller's runs never recomputed. A recompute that withheld a
    # version for want of the subscription is not marked done: the next run asks again
    ring, registry = world
    caller = 'org-b'
    key = f'app:{APP}/doc'
    holds = _subscription_app(registry, monkeypatch)

    await served.on_run(caller, key, served_org=ORG)
    assert ring.needs[(caller, key, None)] == [_need('store_free')]

    holds['org-b'] = True
    await served.on_run(caller, key, served_org=ORG)
    assert _need('store_paid') in ring.needs[(caller, key, None)]


@pytest.mark.asyncio
async def test_a_recompute_of_the_callers_own_same_named_artifact_leaves_no_other_publishers_run_marked_done(
    world, monkeypatch
):
    # CodeRabbit on #3745, round 2: rows are keyed by (org, artifact) and marks by publisher too. B's run of A's
    # app wrote the rows and was marked done; B's own same-named artifact (nothing served) then emptied them, and
    # the mark still said A's rows were in place, so B's next run of A's app never restored them
    ring, registry = world
    caller = 'org-b'
    key = f'app:{APP}/doc'
    # Subscribed, so nothing is withheld and the first run is marked done (CodeRabbit T14: unsubscribed, the run
    # was never marked, and the test passed without the invalidation it is about)
    _subscription_app(registry, monkeypatch)['org-b'] = True
    both = [_need('store_free'), _need('store_paid')]

    await served.on_run(caller, key, served_org=ORG)
    assert sorted(ring.needs[(caller, key, None)], key=repr) == sorted(both, key=repr)
    assert (caller, APP, ORG) in served._run_started

    await served.recompute(caller, APP)
    assert ring.needs[(caller, key, None)] == []

    await served.on_run(caller, key, served_org=ORG)
    assert sorted(ring.needs[(caller, key, None)], key=repr) == sorted(both, key=repr)


@pytest.mark.asyncio
async def test_a_validation_by_reference_before_the_run_never_marks_the_publishers_recompute_done(world):
    # Review of 12d54546c8, HIGH 2: B validated A's public pipe with no served_org; that recompute read B's
    # empty registry, succeeded and marked (B, pipe) done, so the run's own (served_org=A) never ran
    ring, registry = world
    caller = 'org-b'
    registry.artifacts[1] = {'needs': [_need('store_1')]}
    _serve(registry, 1, _row(1, PUBLIC, review='ready'))
    _cross_org(registry)

    await served.on_run(caller, PIPE)
    assert ring.needs.get((caller, PIPE, None), []) == []
    await served.on_run(caller, PIPE, served_org=ORG)
    assert ring.needs[(caller, PIPE, None)] == [_need('store_1')]


@pytest.mark.asyncio
async def test_a_first_run_whose_recompute_failed_is_tried_again_on_the_next_run(world):
    # Review M3: the key was marked done before its recompute succeeded, so a registry failure on its first
    # run meant no retry until a serve change or a restart
    ring, registry = world
    registry.artifacts[1] = {'needs': [_need('store_1')]}
    _serve(registry, 1, _row(1, TEAM))

    registry.fail = True
    await served.on_run(ORG, PIPE)
    assert ring.rows(PIPE) == []

    registry.fail = False
    await served.on_run(ORG, PIPE)
    assert ring.rows(PIPE) == [_need('store_1')]

    # Once it succeeded, a later run does nothing
    ring.writes.clear()
    registry.fail = True
    await served.on_run(ORG, PIPE)
    assert ring.writes == []


@pytest.mark.asyncio
async def test_one_served_version_that_cannot_be_read_leaves_the_others_and_never_empties_the_key(world, monkeypatch):
    # Review M4: one version that fails to parse or convert made every recompute of the artifact raise
    ring, registry = world
    registry.artifacts[1] = {'needs': [_need('store_1')]}
    registry.artifacts[2] = {'broken': True}
    _serve(registry, 1, _row(1, TEAM))
    _serve(registry, 2, _row(2, OTHER_TEAM))
    real = served._needs

    def needs(pipeline):
        if (pipeline or {}).get('broken'):
            raise ValueError('not a pipeline')
        return real(pipeline)

    monkeypatch.setattr(served, '_needs', needs)
    warned: List[str] = []
    monkeypatch.setattr(served, 'warning', warned.append)

    assert await served.on_serve_change(ORG, PIPE, 'deploy') is True
    assert ring.rows(PIPE) == [_need('store_1')]
    assert any('version 2' in text and 'ValueError' in text for text in warned)

    # Only the unreadable version served: the key's rows are kept, never emptied on its account
    _serve(registry, 1)
    registry.publishes[PIPE] = [_row(2, OTHER_TEAM)]
    await served.on_serve_change(ORG, PIPE, 'deploy')
    assert ring.rows(PIPE) == [_need('store_1')]


@pytest.mark.asyncio
@pytest.mark.full
async def test_a_first_runs_recompute_outliving_the_bound_is_held_until_it_ends(world, monkeypatch):
    # Review M5: after the bound only the loop's weak reference held the shielded task
    ring, registry = world
    registry.artifacts[1] = {'needs': [_need('store_1')]}
    _serve(registry, 1, _row(1, TEAM))
    monkeypatch.setattr(served, 'RUN_BOUND', 0.01)
    monkeypatch.setattr(served, 'warning', lambda text: None)
    gate = asyncio.Event()
    real = served.recompute

    async def slow(org_id, artifact_id, served_org=''):
        await gate.wait()
        await real(org_id, artifact_id, served_org)

    monkeypatch.setattr(served, 'recompute', slow)
    await served.on_run(ORG, PIPE)
    assert len(served._tasks) == 1

    gate.set()
    for _ in range(50):
        if not served._tasks:
            break
        await asyncio.sleep(0.01)
    assert not served._tasks and ring.rows(PIPE) == [_need('store_1')]


@pytest.mark.asyncio
async def test_an_app_version_the_registry_cannot_read_keeps_its_rows(world, monkeypatch):
    # CodeRabbit on #3711: a failed lookup (None) was read as a version with no pipes and cleared the rows
    ring, registry = world
    _app_version(monkeypatch, {}, {})
    registry.publishes[APP] = [_row(1, TEAM, build='ok')]
    ring.needs[(ORG, f'app:{APP}/doc', None)] = [_need('store_1')]
    warned: List[str] = []
    monkeypatch.setattr(served, 'warning', warned.append)

    await served.on_serve_change(ORG, APP, 'deploy')
    assert ring.rows(f'app:{APP}/doc') == [_need('store_1')]
    assert len(warned) == 1 and 'LookupError' in warned[0]


# ==== The deploy event never waits for the recompute ================================


@pytest.mark.asyncio
@pytest.mark.full
async def test_a_scheduled_recompute_never_holds_its_caller_and_still_runs(world, monkeypatch):
    # CodeRabbit on #3711: the deploy broadcast waited on the registry read
    ring, registry = world
    registry.artifacts[1] = {'needs': [_need('store_1')]}
    _serve(registry, 1, _row(1, TEAM))
    gate = asyncio.Event()
    real = served.recompute

    async def slow(org_id, artifact_id, served_org=''):
        await gate.wait()
        await real(org_id, artifact_id, served_org)

    monkeypatch.setattr(served, 'recompute', slow)

    # Returns at once, before the recompute can run; a run's own event schedules nothing
    served.schedule_serve_change(ORG, PIPE, 'run')
    assert not served._tasks
    served.schedule_serve_change(ORG, PIPE, 'deploy')
    assert ring.rows(PIPE) == [] and len(served._tasks) == 1

    gate.set()
    await asyncio.wait_for(asyncio.gather(*served._tasks), 1.0)
    assert ring.rows(PIPE) == [_need('store_1')]
    assert not served._tasks


# ==== A served version's nodes, as the rail serves them to no caller =================


@pytest.mark.asyncio
async def test_a_version_whose_platform_nodes_definition_cannot_be_read_is_unknown_and_its_rows_are_kept(
    world, monkeypatch
):
    # CodeRabbit on #4363: left out of the resolved nodes, the node's needs read as none and the rows were cleared
    import rocketlib

    from ai.account import node_deploy
    from ai.modules.task import node_store

    ring, registry = world
    registry.artifacts[1] = {'schema': 2, 'components': [{'id': 'store_1', 'provider': 'rocketride.seeded_store'}]}
    _serve(registry, 1, _row(1, TEAM))
    ring.needs[(ORG, PIPE, None)] = [_need('store_1')]

    async def rows_served(account_info, providers):
        return {provider: {'nodeId': provider, 'sha256': 'd1'} for provider in providers}

    async def unreadable(node):
        raise OSError('the store is down')

    monkeypatch.setattr(rocketlib, 'getServiceDefinition', lambda provider: None)
    monkeypatch.setattr(node_deploy, 'resolve_nodes', rows_served)
    monkeypatch.setattr(node_store, 'expanded', unreadable)

    await served.on_serve_change(ORG, PIPE, 'deploy')

    assert ring.rows(PIPE) == [_need('store_1')]
    assert ring.writes == []


@pytest.mark.asyncio
async def test_a_version_that_names_an_uploaded_node_is_still_read(world):
    # No one's uploaded node is served to no caller: it is left out, and the version's other needs are written
    ring, registry = world
    registry.artifacts[1] = {
        'schema': 2,
        'components': [{'id': 'echo_1', 'provider': 'acme.echo'}],
        'needs': [_need('store_1')],
    }
    _serve(registry, 1, _row(1, TEAM))

    await served.on_serve_change(ORG, PIPE, 'deploy')

    assert ring.rows(PIPE) == [_need('store_1')]


# ==== The real extraction, from a stored pipeline ===================================


from .test_credentials import _node, _stored, catalog, stores  # noqa: E402, F401 - the credentialed catalog's fixtures


@pytest.mark.asyncio
@pytest.mark.usefixtures('stores')
@pytest.mark.parametrize('wrapped', [False, True])
async def test_a_served_versions_rows_are_its_credentialed_nodes_read_from_its_bytes(world, monkeypatch, wrapped):
    # CodeRabbit on #3711: the other tests stand in for the extraction; this one reads a stored pipeline
    # with a credentialed component, flat or wrapped as a .pipe file, through the real extraction
    ring, registry = world
    monkeypatch.setattr(served, '_needs', _REAL_NEEDS)
    pipeline = _stored({**_node('store_1', collection='invoices'), 'name': 'Knowledge base'})
    registry.artifacts[1] = {'pipeline': pipeline} if wrapped else pipeline
    _serve(registry, 1, _row(1, TEAM))

    await served.on_serve_change(ORG, PIPE, 'deploy')
    [row] = ring.rows(PIPE)
    assert (row['node_id'], row['type'], row['title']) == ('store_1', 'qdrant', 'Knowledge base')
    # The scope the node's config names is a literal of the stored bytes (rule 6)
    assert 'invoices' in row['scopes']
