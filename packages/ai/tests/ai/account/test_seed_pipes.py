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

"""End-to-end: the OSS boot seed of the platform's pipelines over a REAL file store.

Each "boot" is a fresh Store singleton and a fresh Account. The seed tree holds
two pipeline folders, as the build writes them under ``seed/pipes`` with
``seed/pipes.json`` beside them. The pipes name the engine's own nodes, so the
publish checks them as a deploy does.
"""

import asyncio
import glob
import json
import os
import time

import pytest

from ai.account import seed_pipes
from ai.account.oss import Account
from ai.account.pipe_bundle import is_listed
from ai.account.pipe_deploy import pipe_catalog_row
from ai.account.seed_apps import PUBLIC_AUDIENCE, SEED_COMMENT
from ai.account.store import Store

ALPHA = 'rocketride.agent-alpha'
BETA = 'rocketride.agent-beta'

# Who deploys and flips bindings in these tests
ADMIN = {'userId': 'u1', 'display': 'u1', 'email': ''}

STORE_BLOCK = {
    'version': '1.0.0',
    'tagline': '',
    'categories': ['pipeline'],
    'tags': [],
    'icon': './icon.svg',
    'readme': './README.md',
    'links': {},
    'mode': 'free',
    'billing': {'plans': []},
}


def _pipe(pipe_id, provider='rocketride.prompt'):
    """A webhook feeding one node, with its store block, as a seeded pipeline folder holds it."""
    return {
        'components': [
            {
                'id': 'webhook_1',
                'provider': 'rocketride.webhook',
                'config': {'hideForm': True, 'mode': 'Source', 'type': 'rocketride.webhook'},
            },
            {
                'id': 'prompt_1',
                'provider': provider,
                'config': {},
                'input': [{'lane': 'questions', 'from': 'webhook_1'}],
            },
        ],
        'name': f'Agent: {pipe_id}',
        'description': f'The {pipe_id} calls.',
        'source': 'webhook_1',
        'store': STORE_BLOCK,
        'project_id': pipe_id,
        'schema': 2,
        'version': 1,
    }


def _entry(pipe_id):
    return {
        'id': f'rocketride.{pipe_id}',
        'folder': pipe_id,
        'pipe': f'{pipe_id}.pipe',
        'name': f'Agent: {pipe_id}',
        'description': f'The {pipe_id} calls.',
    }


def _write_folder(seed, pipe_id, pipe):
    folder = seed / 'pipes' / pipe_id
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f'{pipe_id}.pipe').write_text(json.dumps(pipe, indent='\t'))
    (folder / 'README.md').write_text(f'# {pipe_id}\n')
    (folder / 'icon.svg').write_text(f'<svg id="{pipe_id}"/>')


@pytest.fixture
def env(tmp_path, monkeypatch):
    store_dir = tmp_path / 'store'
    store_dir.mkdir()
    seed = tmp_path / 'seed'
    for pipe_id in ('agent-alpha', 'agent-beta'):
        _write_folder(seed, pipe_id, _pipe(pipe_id))
    (seed / 'pipes.json').write_text(json.dumps({'pipes': [_entry('agent-alpha'), _entry('agent-beta')]}))

    monkeypatch.setenv('RR_STORE_URL', f'filesystem://{store_dir}')
    monkeypatch.setattr(seed_pipes, 'seed_root', lambda: str(seed))
    yield store_dir, seed
    Store.reset()


@pytest.fixture(autouse=True)
def engine_nodes():
    """The publish checks each component against its node: the engine must hold its schemas."""
    from ai.common.node_config import node_schema

    if node_schema('rocketride.prompt') is None or node_schema('rocketride.webhook') is None:
        pytest.skip('the engine (its node schemas) is not loaded')


def _boot():
    """One server start: new store singleton, new account, the real boot seed of the pipelines."""
    Store.reset()
    account = Account.__new__(Account)
    account._deployments_backend = None
    asyncio.run(account._seed_pipes())
    return account


def _seed(account):
    """The walk itself, for its counts."""
    from ai.account.seed_apps import SYSTEM_ACTOR

    return asyncio.run(account.seed_pipes_from_manifest('local', SYSTEM_ACTOR))


def _project_dir(store_dir, name):
    return os.path.join(store_dir, 'orgs', 'local', 'files', '.deployments', name)


def _meta(store_dir, name):
    with open(os.path.join(_project_dir(store_dir, name), 'meta.json'), 'rb') as handle:
        raw = handle.read()
    return raw, json.loads(raw)


def _content_dir(store_dir, name, version):
    """The folder a version's files are stored in: beside its registry JSON, without the extension."""
    found = glob.glob(os.path.join(_project_dir(store_dir, name), f'v{version:06d}-*.json'))
    assert len(found) == 1, found
    return found[0][: -len('.json')]


def test_a_first_start_seeds_each_pipe_as_a_ready_version_bound_to_the_public_audience(env):
    store_dir, _seed = env

    _boot()

    for name, pipe_id in ((ALPHA, 'agent-alpha'), (BETA, 'agent-beta')):
        _raw, meta = _meta(store_dir, name)
        assert meta['kind'] == 'pipe'
        [version] = meta['versions']
        assert (version['version'], version['kind'], version['state']) == (1, 'pipe', 'ready')
        assert version['comment'] == SEED_COMMENT
        assert version['pipelineName'] == f'Agent: {pipe_id}'
        public = meta['publishes']['@public']
        assert (public['kind'], public['version'], public['state']) == ('pipe', 1, 'enabled')
        # The snapshot a deploy to @public writes: the pipeline's name
        assert public['snapshot'] == {'name': f'Agent: {pipe_id}'}


def test_a_version_holds_what_a_deploy_of_the_folder_writes(env):
    store_dir, seed = env
    account = _boot()

    [row] = asyncio.run(account.deployments_versions('local', ALPHA))
    pipe = _pipe('agent-alpha')
    # The artifact is the pipe as the file holds it
    assert asyncio.run(account.deployments_artifact('local', ALPHA, 1)) == pipe
    # A seeded pipeline is internal: its manifest is the name alone, so it is not listed and the Catalog has no row for it
    assert row['metadata']['manifest'] == {'name': pipe['name']}
    assert not is_listed(row['metadata']['manifest'])
    assert pipe_catalog_row(ALPHA, row) is None
    # The seed's own record: the folder's digest, its files all stored
    build = row['metadata']['build']
    assert (build['status'], build['seeded']) == ('ok', True)
    assert build['bundleSha256'] == seed_pipes.pipe_digest(seed_pipes.local_pipe_files('agent-alpha'))
    # The files the store block names, where the door stores a bundle's: the version's store/ folder
    store = os.path.join(_content_dir(store_dir, ALPHA, 1), 'store')
    assert sorted(os.listdir(store)) == ['README.md', 'icon.svg']
    with open(os.path.join(store, 'icon.svg'), encoding='utf-8') as handle:
        assert handle.read() == '<svg id="agent-alpha"/>'


def test_a_version_records_what_its_pipe_uses_as_a_deploy_of_it_records_it(env, monkeypatch):
    from ai.modules.task import task_credentials
    from ai.modules.task.connection_uses import uses_of
    from ai.modules.task.task_credentials import CredentialDecl

    # The prompt node takes an Anthropic connection here, and Alpha's names one
    decl = CredentialDecl('anthropic')
    monkeypatch.setattr(
        task_credentials, 'service_credential', lambda provider: decl if provider == 'rocketride.prompt' else None
    )
    _store_dir, seed = env
    pipe = _pipe('agent-alpha')
    pipe['components'][1]['config'] = {'connection': 'Anthropic'}
    _write_folder(seed, 'agent-alpha', pipe)

    account = _boot()

    [row] = asyncio.run(account.deployments_versions('local', ALPHA))
    stored = asyncio.run(account.deployments_artifact('local', ALPHA, 1))
    assert row['metadata'].get('uses') == uses_of(stored)
    assert [(use['node'], use['type'], use['name']) for use in row['metadata'].get('uses') or []] == [
        ('prompt_1', 'anthropic', 'Anthropic')
    ]


def test_an_unchanged_start_writes_nothing_and_a_changed_folder_marches_its_own_pipe(env):
    store_dir, seed = env
    account = _boot()
    before = {name: _meta(store_dir, name)[0] for name in (ALPHA, BETA)}

    # The digest is equal: every registry file is byte-identical, and the walk counts both as skipped
    time.sleep(0.05)
    assert _seed(account) == {'total': 2, 'seeded': 0, 'skipped': 2, 'failed': 0}
    assert {name: _meta(store_dir, name)[0] for name in (ALPHA, BETA)} == before

    # Its README changes: Alpha gains a version and the public binding moves to it; Beta does not
    (seed / 'pipes' / 'agent-alpha' / 'README.md').write_text('# agent-alpha\n\nChanged.\n')
    _boot()

    _raw, meta = _meta(store_dir, ALPHA)
    assert [v['version'] for v in meta['versions']] == [1, 2]
    assert meta['publishes']['@public']['version'] == 2
    assert _meta(store_dir, BETA)[0] == before[BETA]


def test_a_missing_public_binding_is_restored_without_a_new_version(env):
    store_dir, _seed = env
    account = _boot()
    asyncio.run(account.publish_set_state('local', 'pipe', ALPHA, PUBLIC_AUDIENCE, 'removed', ADMIN))
    assert asyncio.run(account.publish_get('local', 'pipe', ALPHA, PUBLIC_AUDIENCE)) is None

    account = _boot()

    assert [v['version'] for v in _meta(store_dir, ALPHA)[1]['versions']] == [1]
    assert asyncio.run(account.publish_get('local', 'pipe', ALPHA, PUBLIC_AUDIENCE))['version'] == 1


def test_a_disabled_binding_stays_disabled_when_the_pipe_marches(env):
    store_dir, seed = env
    account = _boot()
    asyncio.run(account.publish_set_state('local', 'pipe', ALPHA, PUBLIC_AUDIENCE, 'disabled', ADMIN))

    (seed / 'pipes' / 'agent-alpha' / 'icon.svg').write_text('<svg id="changed"/>')
    _boot()

    public = _meta(store_dir, ALPHA)[1]['publishes']['@public']
    assert (public['version'], public['state']) == (2, 'disabled')


def test_a_users_own_deploy_on_the_public_audience_is_never_replaced(env):
    store_dir, seed = env
    account = _boot()
    # Someone deploys the name on purpose and points the public audience at it
    own = asyncio.run(account.deployments_publish('local', ALPHA, _pipe('agent-alpha'), ADMIN, comment='mine'))
    asyncio.run(account.deployments_deploy('local', '@public', ALPHA, own['version'], ADMIN))

    # An unchanged start leaves it, and so does a changed folder: the seed marches, the binding stays
    _boot()
    assert _meta(store_dir, ALPHA)[1]['publishes']['@public']['version'] == own['version']
    (seed / 'pipes' / 'agent-alpha' / 'README.md').write_text('# agent-alpha\n\nChanged.\n')
    _boot()

    _raw, meta = _meta(store_dir, ALPHA)
    assert [(v['version'], v['comment']) for v in meta['versions']] == [
        (1, SEED_COMMENT),
        (2, 'mine'),
        (3, SEED_COMMENT),
    ]
    assert meta['publishes']['@public']['version'] == own['version']


def test_a_pipe_the_publish_checks_refuse_is_reported_and_never_bound(env):
    store_dir, seed = env
    _write_folder(seed, 'agent-alpha', _pipe('agent-alpha', provider='no_such_node'))
    account = Account.__new__(Account)
    account._deployments_backend = None
    Store.reset()

    summary = _seed(account)

    assert summary == {'total': 2, 'seeded': 1, 'skipped': 0, 'failed': 1}
    assert not os.path.exists(_project_dir(store_dir, ALPHA)) or not _meta(store_dir, ALPHA)[1]['versions']
    assert _meta(store_dir, BETA)[1]['publishes']['@public']['version'] == 1


def test_a_missing_manifest_is_reported_as_the_nodes_seeder_reports_it(env):
    _store_dir, seed = env
    (seed / 'pipes.json').unlink()
    account = Account.__new__(Account)
    account._deployments_backend = None
    Store.reset()

    summary = _seed(account)

    assert {key: summary[key] for key in ('total', 'seeded', 'skipped', 'failed')} == {
        'total': 0,
        'seeded': 0,
        'skipped': 0,
        'failed': 0,
    }
    assert summary['error'] == f'pipes.json not found at {os.path.join(str(seed), "pipes.json")}'


def test_a_folder_the_build_did_not_write_is_skipped(env):
    _store_dir, seed = env
    (seed / 'pipes.json').write_text(json.dumps({'pipes': [_entry('agent-gone')]}))
    account = Account.__new__(Account)
    account._deployments_backend = None
    Store.reset()

    assert _seed(account) == {'total': 1, 'seeded': 0, 'skipped': 1, 'failed': 0}
