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

"""The seeder's bundle digest and the changed-build policy built on it.

A seeded version records the digest of the bundle it was copied from;
``bundle_changed`` compares the pod's bundle with the newest seed row's, so an
orchestrator can re-seed only the apps whose build moved. A seeded version
also records its pipes from the source folder beside the bundle, so
the app runs them by reference. The local static tree is a temp directory,
the registry and the file store are fakes.
"""

import hashlib
import json
import os
from types import SimpleNamespace

import pytest

from ai.account import seed_apps
from ai.account.seed_apps import SEED_COMMENT, bundle_changed, bundle_digest, seed_app, seed_manifest_app

APP_ID = 'rocketride.home'
ENTRY = {'id': APP_ID, 'name': 'Home', 'version': '1.0.0', 'entry': '/apps/rocketride.home/remoteEntry.js'}


@pytest.fixture
def static_apps(tmp_path, monkeypatch):
    """Point the seeder's local bundle root at a temp seed/apps tree."""
    monkeypatch.setattr(seed_apps, '_local_bundle_root', lambda app_id: str(tmp_path / app_id))
    return tmp_path


def _write(root, files):
    for rel, data in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


class _Registry:
    """Just enough of the account for the seeder: rows newest-first, publish captured."""

    def __init__(self, rows=None, public=None, state='enabled'):
        self.rows = list(rows or [])
        self.public = public
        self.state = state
        self.state_flips = []
        self.published = []
        self.build_stamps = []
        self.bindings = []

    async def deployments_versions(self, org_id, app_id):
        return list(self.rows)

    async def deployments_publish(self, org_id, app_id, artifact, actor, *, comment, metadata, state):
        self.published.append(metadata)
        return {
            'version': len(self.rows) + 1,
            'artifactPath': f'.deployments/{app_id}/v1-abcdef12.json',
            'metadata': metadata,
        }

    async def deployments_set_build(self, org_id, app_id, version, build):
        self.build_stamps.append(build)
        return {}

    async def publish_get(self, org_id, kind, app_id, audience):
        return None if self.public is None else {'version': self.public, 'state': self.state}

    async def publish_set(self, org_id, kind, app_id, audience, version, snapshot, actor, state='enabled'):
        # Like the real backend: (re)binding lands the row in `state`, 'enabled' unless told otherwise.
        self.bindings.append((version, state))
        self.public = version
        self.state = state
        return {}

    async def publish_set_state(self, org_id, kind, app_id, audience, state, actor):
        self.state_flips.append(state)
        self.state = state
        return {}


def _seed_row(digest=None, comment=SEED_COMMENT, status='ok', version=1):
    build = {'status': status, 'seeded': True}
    if digest is not None:
        build['bundleSha256'] = digest
    # The manifest as the seeder stores it: the apps.json entry without its entry URL
    manifest = {k: v for k, v in ENTRY.items() if k != 'entry'}
    return {
        'version': version,
        'comment': comment,
        'state': 'ready',
        'metadata': {'build': build, 'manifest': manifest},
    }


# =============================================================================
# bundle_digest
# =============================================================================


def test_no_local_bundle_has_no_digest(static_apps):
    assert bundle_digest(APP_ID) is None


def test_an_empty_bundle_directory_has_no_digest(static_apps):
    (static_apps / APP_ID / 'static').mkdir(parents=True)

    assert bundle_digest(APP_ID) is None


def test_an_unreadable_file_leaves_no_digest(static_apps, monkeypatch):
    _write(static_apps / APP_ID, {'remoteEntry.js': b'a'})

    def unreadable(*args, **kwargs):
        raise PermissionError('denied')

    monkeypatch.setattr(seed_apps, 'open', unreadable, raising=False)

    assert bundle_digest(APP_ID) is None


def test_an_unreadable_directory_leaves_no_digest(static_apps, monkeypatch):
    _write(static_apps / APP_ID, {'remoteEntry.js': b'a', 'static/js/index.js': b'b'})
    locked = str(static_apps / APP_ID / 'static')
    real_scandir = os.scandir

    def scandir(path='.'):
        if os.fspath(path) == locked:
            raise PermissionError('denied')
        return real_scandir(path)

    monkeypatch.setattr(os, 'scandir', scandir)

    assert bundle_digest(APP_ID) is None


def test_the_same_files_give_the_same_digest_whatever_the_write_order(static_apps, tmp_path_factory, monkeypatch):
    _write(static_apps / APP_ID, {'remoteEntry.js': b'a', 'static/js/index.js': b'b'})
    first = bundle_digest(APP_ID)

    other = tmp_path_factory.mktemp('other')
    _write(other / APP_ID, {'static/js/index.js': b'b', 'remoteEntry.js': b'a'})
    monkeypatch.setattr(seed_apps, '_local_bundle_root', lambda app_id: str(other / app_id))

    assert bundle_digest(APP_ID) == first


@pytest.mark.parametrize(
    'files',
    [
        {'remoteEntry.js': b'a', 'static/js/index.js': b'changed'},
        {'remoteEntry.js': b'a', 'static/js/index.js': b'b', 'static/js/new.js': b'c'},
        {'remoteEntry.js': b'a'},
        {'remoteEntry.js': b'a', 'static/js/renamed.js': b'b'},
    ],
    ids=['content', 'added', 'removed', 'renamed'],
)
def test_any_file_change_changes_the_digest(static_apps, tmp_path_factory, monkeypatch, files):
    _write(static_apps / APP_ID, {'remoteEntry.js': b'a', 'static/js/index.js': b'b'})
    before = bundle_digest(APP_ID)

    other = tmp_path_factory.mktemp('other')
    _write(other / APP_ID, files)
    monkeypatch.setattr(seed_apps, '_local_bundle_root', lambda app_id: str(other / app_id))

    assert bundle_digest(APP_ID) != before


# =============================================================================
# seed_app records the digest
# =============================================================================


@pytest.mark.asyncio
async def test_a_seeded_version_records_its_bundle_digest(static_apps, monkeypatch):
    _write(static_apps / APP_ID, {'remoteEntry.js': b'a'})

    async def copied(app_id, artifact_path):
        return 1

    monkeypatch.setattr(seed_apps, 'copy_bundle_to_store', copied)
    registry = _Registry()

    await seed_app(registry, 'org', ENTRY, seed_apps.SYSTEM_ACTOR)

    assert registry.published[0]['build']['bundleSha256'] == bundle_digest(APP_ID)


@pytest.mark.asyncio
async def test_a_self_healed_seed_row_records_its_bundle_digest(static_apps, monkeypatch):
    _write(static_apps / APP_ID, {'remoteEntry.js': b'a'})

    async def copied(app_id, artifact_path):
        return 1

    monkeypatch.setattr(seed_apps, 'copy_bundle_to_store', copied)
    row = _seed_row(status='failed')
    row['artifactPath'] = f'.deployments/{APP_ID}/v1-abcdef12.json'
    registry = _Registry([row])

    assert await seed_manifest_app(registry, 'org', ENTRY, seed_apps.SYSTEM_ACTOR) is True
    assert registry.build_stamps[-1]['status'] == 'ok'
    assert registry.build_stamps[-1]['bundleSha256'] == bundle_digest(APP_ID)
    assert registry.bindings == [(1, 'enabled')]


# =============================================================================
# bundle_changed
# =============================================================================


@pytest.mark.asyncio
async def test_an_unchanged_bundle_is_not_reseeded(static_apps):
    _write(static_apps / APP_ID, {'remoteEntry.js': b'a'})
    registry = _Registry([_seed_row(bundle_digest(APP_ID))])

    assert await bundle_changed(registry, 'org', ENTRY) is False


@pytest.mark.asyncio
async def test_a_changed_bundle_is_reseeded(static_apps):
    _write(static_apps / APP_ID, {'remoteEntry.js': b'new build'})
    registry = _Registry([_seed_row('0' * 64)])

    assert await bundle_changed(registry, 'org', ENTRY) is True


@pytest.mark.asyncio
async def test_a_changed_manifest_is_reseeded_though_no_bundle_file_changed(static_apps):
    # The build rewrote the app's apps.json entry (turned free), not its bundle
    _write(static_apps / APP_ID, {'remoteEntry.js': b'a'})
    registry = _Registry([_seed_row(bundle_digest(APP_ID))])

    assert await bundle_changed(registry, 'org', {**ENTRY, 'mode': 'free'}) is True


@pytest.mark.asyncio
async def test_a_seed_row_from_before_the_digest_counts_as_changed(static_apps):
    _write(static_apps / APP_ID, {'remoteEntry.js': b'a'})
    registry = _Registry([_seed_row()])

    assert await bundle_changed(registry, 'org', ENTRY) is True


@pytest.mark.asyncio
async def test_a_failed_newest_seed_counts_as_changed_so_the_next_deploy_retries(static_apps):
    _write(static_apps / APP_ID, {'remoteEntry.js': b'a'})
    registry = _Registry([_seed_row(status='failed'), _seed_row(bundle_digest(APP_ID))])

    assert await bundle_changed(registry, 'org', ENTRY) is True


@pytest.mark.asyncio
async def test_only_the_newest_seed_row_counts_and_user_deploys_are_ignored(static_apps):
    _write(static_apps / APP_ID, {'remoteEntry.js': b'a'})
    current = bundle_digest(APP_ID)
    registry = _Registry(
        [
            _seed_row(comment='deployed from the App Builder'),
            _seed_row(current),
            _seed_row('0' * 64),
        ]
    )

    assert await bundle_changed(registry, 'org', ENTRY) is False


@pytest.mark.asyncio
async def test_a_live_direct_deploy_is_not_replaced_by_a_changed_bundle(static_apps):
    _write(static_apps / APP_ID, {'remoteEntry.js': b'new build'})
    registry = _Registry(
        [_seed_row(comment='deployed with rocketride app deploy', version=2), _seed_row('0' * 64, version=1)],
        public=2,
    )

    assert await bundle_changed(registry, 'org', ENTRY) is False


@pytest.mark.asyncio
async def test_a_newer_direct_deploy_that_is_not_live_does_not_block_the_reseed(static_apps):
    _write(static_apps / APP_ID, {'remoteEntry.js': b'new build'})
    registry = _Registry(
        [_seed_row(comment='deployed with rocketride app deploy', version=2), _seed_row('0' * 64, version=1)],
        public=1,
    )

    assert await bundle_changed(registry, 'org', ENTRY) is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'rows',
    [[], [_seed_row(comment='deployed from the App Builder')]],
    ids=['no rows', 'no seed rows'],
)
async def test_apps_without_a_seed_row_are_left_to_the_plain_seed(static_apps, rows):
    _write(static_apps / APP_ID, {'remoteEntry.js': b'a'})

    assert await bundle_changed(_Registry(rows), 'org', ENTRY) is False


@pytest.mark.asyncio
async def test_without_a_local_bundle_there_is_nothing_to_reseed_from(static_apps):
    registry = _Registry([_seed_row('0' * 64)])

    assert await bundle_changed(registry, 'org', ENTRY) is False


# =============================================================================
# forced reseed keeps an admin's disabled public binding disabled
# =============================================================================


@pytest.fixture
def copies_bundle(static_apps, monkeypatch):
    """A local bundle plus a bundle copy that always lands bytes."""
    _write(static_apps / APP_ID, {'remoteEntry.js': b'a'})

    async def copied(app_id, artifact_path):
        return 1

    monkeypatch.setattr(seed_apps, 'copy_bundle_to_store', copied)


@pytest.mark.asyncio
async def test_a_forced_reseed_keeps_a_disabled_binding_disabled(copies_bundle):
    registry = _Registry([_seed_row('0' * 64)], public=1, state='disabled')

    assert await seed_manifest_app(registry, 'org', ENTRY, seed_apps.SYSTEM_ACTOR, force=True) is True
    assert registry.bindings == [(2, 'disabled')]
    assert registry.public == 2
    assert registry.state == 'disabled'


@pytest.mark.asyncio
async def test_a_changed_bundle_reseed_keeps_a_disabled_binding_disabled(copies_bundle):
    registry = _Registry([_seed_row('0' * 64)], public=1, state='disabled')

    assert await seed_manifest_app(registry, 'org', ENTRY, seed_apps.SYSTEM_ACTOR, reseed_changed=True) is True
    assert registry.bindings == [(2, 'disabled')]
    assert registry.state == 'disabled'


@pytest.mark.asyncio
async def test_a_forced_reseed_leaves_an_enabled_binding_enabled(copies_bundle):
    registry = _Registry([_seed_row('0' * 64)], public=1)

    assert await seed_manifest_app(registry, 'org', ENTRY, seed_apps.SYSTEM_ACTOR, force=True) is True
    assert registry.bindings == [(2, 'enabled')]
    assert registry.state == 'enabled'
    assert registry.state_flips == []


@pytest.mark.asyncio
async def test_a_forced_reseed_with_a_repoint_hook_leaves_the_state_to_the_hook(copies_bundle):
    registry = _Registry([_seed_row('0' * 64)], public=1, state='disabled')
    repoints = []

    async def repoint_latest(app_id, old_latest, new_version, snapshot):
        repoints.append((app_id, old_latest, new_version))

    assert (
        await seed_manifest_app(
            registry, 'org', ENTRY, seed_apps.SYSTEM_ACTOR, force=True, repoint_latest=repoint_latest
        )
        is True
    )
    assert repoints == [(APP_ID, 1, 2)]
    assert registry.bindings == []
    assert registry.state_flips == []
    assert registry.state == 'disabled'


# =============================================================================
# R303 — a seeded version records its pipes and stores their bytes
# =============================================================================

#: The app's pipe at its app-relative path, in the .pipe file's wrapper form
PIPE_PATH = 'pipelines/query.pipe'
PIPE_BYTES = json.dumps(
    {'pipeline': {'schema': 2, 'project_id': 'home-query', 'source': 'chat_1', 'components': []}}
).encode()

#: Where a seeded version lives in the platform org's store tree (the resolver reads the org from it)
CONTENT = 'orgs/platform-org/files/.deployments/rocketride.home/v000001-abcdef12'


class _OrgRegistry(_Registry):
    """The registry fake with a real org-tree artifact path, as the deployment backend mints it."""

    async def deployments_publish(self, org_id, app_id, artifact, actor, *, comment, metadata, state):
        self.published.append(metadata)
        return {'version': len(self.rows) + 1, 'artifactPath': f'{CONTENT}.json', 'metadata': metadata}


@pytest.fixture
def store(monkeypatch):
    """The file store the seeder writes through, in memory: {store path: bytes}."""
    from ai.account.store import Store

    written = {}

    async def write_bytes(path, data):
        written[path] = bytes(data)

    fake = SimpleNamespace(_store=SimpleNamespace(write_bytes=write_bytes))
    monkeypatch.setattr(Store, 'instance', staticmethod(lambda: fake))
    return written


def _app_with_pipes(static_apps, pipe_bytes=PIPE_BYTES):
    """A built bundle plus the source folder registerApp.js writes beside it (one runnable pipe, one broken)."""
    _write(static_apps / APP_ID, {'remoteEntry.js': b'a'})
    _write(static_apps / f'{APP_ID}{seed_apps.SOURCE_SUFFIX}', {PIPE_PATH: pipe_bytes, 'notes/broken.pipe': b'{nope'})


@pytest.mark.asyncio
async def test_a_seeded_version_records_its_pipes_and_stores_their_bytes(static_apps, store):
    """metadata.pipes is listed from the source folder, and source/<path> holds the bytes each record names."""
    _app_with_pipes(static_apps)
    registry = _OrgRegistry()

    registered = await seed_app(registry, 'platform-org', ENTRY, seed_apps.SYSTEM_ACTOR)

    pipes = registry.published[0]['pipes']
    assert pipes == [{'path': PIPE_PATH, 'projectId': 'home-query', 'sha256': hashlib.sha256(PIPE_BYTES).hexdigest()}]
    for record in pipes:
        stored = store[f'{CONTENT}/source/{record["path"]}']
        assert hashlib.sha256(stored).hexdigest() == record['sha256']
    # The bundle still lands in dist/, and no pipe does
    assert store[f'{CONTENT}/dist/remoteEntry.js'] == b'a'
    assert not any(path.startswith(f'{CONTENT}/dist/') and path.endswith('.pipe') for path in store)
    assert registered['metadata']['build']['status'] == 'ok'


@pytest.mark.asyncio
async def test_an_app_without_pipes_records_an_empty_list_and_writes_no_source(static_apps, store):
    """No source folder: the version shipped no pipes (an empty list, not the None of a version seeded before R303)."""
    _write(static_apps / APP_ID, {'remoteEntry.js': b'a'})
    registry = _OrgRegistry()

    await seed_app(registry, 'platform-org', ENTRY, seed_apps.SYSTEM_ACTOR)

    assert registry.published[0]['pipes'] == []
    assert not any('/source/' in path for path in store)


#: A model node whose service declares an Anthropic connection scoped by its model.
_LLM = 'rocketride.llm_test'


def _rail_serves(monkeypatch, *providers):
    """The rail serves ``providers`` (and nothing else) to each pipe that names them, as ``node_store.resolve``."""
    from ai.modules.task import node_store

    async def resolve(account_info, pipeline, *, strict=True):
        named = {component.get('provider') for component in pipeline.get('components') or []}
        return {provider: {'definition': {}, 'entry': {}, 'schema': {}} for provider in providers if provider in named}

    monkeypatch.setattr(node_store, 'resolve', resolve)


def _connected_pipe_bytes(project_id, connection):
    """A webhook -> _LLM pipe in the file's wrapper form, naming ``connection``."""
    hook = {'id': 'webhook_1', 'provider': 'rocketride.webhook', 'config': {'mode': 'Source'}}
    llm = {
        'id': 'llm_1',
        'provider': _LLM,
        'config': {'connection': connection, 'model': 'claude-haiku-4-5'},
        'input': [{'lane': 'questions', 'from': 'webhook_1'}],
    }
    pipeline = {'schema': 2, 'project_id': project_id, 'source': 'webhook_1', 'components': [hook, llm]}
    return json.dumps({'pipeline': pipeline}).encode()


@pytest.mark.asyncio
async def test_a_seeded_version_records_what_its_pipes_use_as_a_deploy_of_them_records_it(
    static_apps, store, monkeypatch
):
    """metadata.uses is what the app deploy records for a bundle holding the same pipes."""
    import io
    import zipfile

    from ai.account.app_deploy import pipes_of_zip, uses_of_zip
    from ai.modules.task import task_credentials
    from ai.modules.task.task_credentials import CredentialDecl, ScopeField

    decl = CredentialDecl('anthropic', (ScopeField('model'),))
    monkeypatch.setattr(task_credentials, 'service_credential', lambda provider: decl if provider == _LLM else None)
    _rail_serves(monkeypatch)
    files = {
        PIPE_PATH: _connected_pipe_bytes('home-query', 'Anthropic'),
        'shared/other.pipe': _connected_pipe_bytes('home-other', 'Corp'),
        'notes/broken.pipe': b'{nope',
    }
    _write(static_apps / APP_ID, {'remoteEntry.js': b'a'})
    _write(static_apps / f'{APP_ID}{seed_apps.SOURCE_SUFFIX}', files)
    # The same pipes in a deployed bundle
    data = io.BytesIO()
    with zipfile.ZipFile(data, 'w') as archive:
        for rel in sorted(files):
            archive.writestr(rel, files[rel])
    with zipfile.ZipFile(data) as archive:
        deployed = uses_of_zip(archive, pipes_of_zip(archive))
    registry = _OrgRegistry()

    await seed_app(registry, 'platform-org', ENTRY, seed_apps.SYSTEM_ACTOR)

    assert registry.published[0].get('uses') == deployed
    assert [(use['pipe'], use['node'], use['name']) for use in deployed] == [
        (PIPE_PATH, 'llm_1', 'Anthropic'),
        ('shared/other.pipe', 'llm_1', 'Corp'),
    ]


@pytest.mark.asyncio
async def test_a_pipe_with_a_node_that_takes_a_connection_and_names_none_is_refused_as_a_deploy_refuses_it(
    static_apps, store, monkeypatch
):
    """The seed mints no version for it, and says why in the app deploy's own words."""
    import io
    import zipfile

    from ai.account.app_deploy import pipes_of_zip, unmarked_pipe
    from ai.modules.task import task_credentials
    from ai.modules.task.task_credentials import CredentialDecl, ScopeField

    decl = CredentialDecl('anthropic', (ScopeField('model'),))
    monkeypatch.setattr(task_credentials, 'service_credential', lambda provider: decl if provider == _LLM else None)
    _rail_serves(monkeypatch)
    files = {PIPE_PATH: _connected_pipe_bytes('home-query', 'Anthropic'), 'shared/other.pipe': PIPE_BYTES}
    files['shared/unnamed.pipe'] = _connected_pipe_bytes('home-unnamed', None)
    _write(static_apps / APP_ID, {'remoteEntry.js': b'a'})
    _write(static_apps / f'{APP_ID}{seed_apps.SOURCE_SUFFIX}', files)
    # The same pipes in a deployed bundle, and the deploy's refusal of it
    data = io.BytesIO()
    with zipfile.ZipFile(data, 'w') as archive:
        for rel in sorted(files):
            archive.writestr(rel, files[rel])
    with zipfile.ZipFile(data) as archive:
        deployed = unmarked_pipe(archive, pipes_of_zip(archive))
    assert deployed is not None and deployed.startswith('shared/unnamed.pipe: Node "llm_1" takes a')
    registry = _OrgRegistry()

    try:
        await seed_app(registry, 'platform-org', ENTRY, seed_apps.SYSTEM_ACTOR)
        refused = None
    except ValueError as error:
        refused = str(error)

    assert (refused, registry.published, store) == (deployed, [], {})


@pytest.mark.parametrize('connection', ['Anthropic', None], ids=['recorded', 'refused'])
@pytest.mark.asyncio
async def test_a_node_the_rail_alone_serves_is_resolved_before_the_seed_checks_and_records_its_pipes(
    static_apps, store, monkeypatch, connection
):
    """Its declaration is known only once resolved: the seed resolves the app's pipes as the deploy does."""
    from ai.modules.task import node_store, task_credentials
    from ai.modules.task.task_credentials import CredentialDecl, ScopeField

    decl = CredentialDecl('anthropic', (ScopeField('model'),))
    _rail_serves(monkeypatch, _LLM)
    monkeypatch.setattr(
        task_credentials,
        'service_credential',
        lambda provider: decl if provider == _LLM and _LLM in node_store._resolved.get() else None,
    )
    _write(static_apps / APP_ID, {'remoteEntry.js': b'a'})
    _write(static_apps / f'{APP_ID}{seed_apps.SOURCE_SUFFIX}', {PIPE_PATH: _connected_pipe_bytes('q', connection)})
    registry = _OrgRegistry()

    try:
        await seed_app(registry, 'platform-org', ENTRY, seed_apps.SYSTEM_ACTOR)
        refused = None
    except ValueError as error:
        refused = str(error)

    published = registry.published[0] if registry.published else None
    recorded = None if published is None else [(use['node'], use['name']) for use in published.get('uses') or []]
    if connection:
        assert (refused, recorded) == (None, [('llm_1', 'Anthropic')])
    else:
        assert (bool(refused and refused.startswith(f'{PIPE_PATH}: Node "llm_1" takes a')), recorded) == (True, None)


@pytest.mark.asyncio
async def test_a_change_to_a_pipe_alone_reseeds_the_app(static_apps):
    """The digest covers the source folder, so a pipe-only change reads as a changed build."""
    _app_with_pipes(static_apps)
    registry = _Registry([_seed_row(bundle_digest(APP_ID))])
    assert await bundle_changed(registry, 'org', ENTRY) is False

    _write(static_apps / f'{APP_ID}{seed_apps.SOURCE_SUFFIX}', {PIPE_PATH: PIPE_BYTES.replace(b'chat_1', b'chat_2')})

    assert await bundle_changed(registry, 'org', ENTRY) is True


def test_a_pipe_never_digests_as_a_bundle_file_of_the_same_name(static_apps, tmp_path_factory, monkeypatch):
    """The same bytes at the same relative path, once in the bundle and once in the source folder, digest apart."""
    _write(static_apps / APP_ID, {'remoteEntry.js': b'a', PIPE_PATH: PIPE_BYTES})
    in_bundle = bundle_digest(APP_ID)

    other = tmp_path_factory.mktemp('other')
    _write(other / APP_ID, {'remoteEntry.js': b'a'})
    _write(other / f'{APP_ID}{seed_apps.SOURCE_SUFFIX}', {PIPE_PATH: PIPE_BYTES})
    monkeypatch.setattr(seed_apps, '_local_bundle_root', lambda app_id: str(other / app_id))

    assert bundle_digest(APP_ID) != in_bundle


@pytest.mark.asyncio
async def test_a_self_healed_seed_row_copies_its_source_folder_too(static_apps, store):
    """The copy retry writes source/ beside dist/, and stamps the digest when the row's pipes are the folder's."""
    _app_with_pipes(static_apps)
    row = _seed_row(status='failed')
    row['artifactPath'] = f'{CONTENT}.json'
    row['metadata']['pipes'] = seed_apps.seed_pipes(seed_apps.local_source_files(APP_ID))
    registry = _Registry([row])

    assert await seed_manifest_app(registry, 'platform-org', ENTRY, seed_apps.SYSTEM_ACTOR) is True
    assert store[f'{CONTENT}/source/{PIPE_PATH}'] == PIPE_BYTES
    assert registry.build_stamps[-1]['bundleSha256'] == bundle_digest(APP_ID)


@pytest.mark.asyncio
async def test_a_self_healed_row_whose_pipes_are_not_the_folders_is_left_to_reseed(static_apps, store):
    """A row listed from another tree (or before seeds listed pipes) gets no digest, so a changed-only reseed follows."""
    _app_with_pipes(static_apps)
    row = _seed_row(status='failed')
    row['artifactPath'] = f'{CONTENT}.json'
    registry = _Registry([row])

    assert await seed_manifest_app(registry, 'platform-org', ENTRY, seed_apps.SYSTEM_ACTOR) is True
    assert registry.build_stamps[-1]['status'] == 'ok'
    assert 'bundleSha256' not in registry.build_stamps[-1]
    assert await bundle_changed(registry, 'platform-org', ENTRY) is True


@pytest.mark.asyncio
async def test_a_seeded_apps_pipe_resolves_by_reference(static_apps, store, monkeypatch):
    """End to end: what the seed records and writes is what resolve_app_pipe loads and checks."""
    import ai.account.app_deploy as app_deploy_mod
    from ai.modules.task import app_pipe

    _app_with_pipes(static_apps)
    registry = _OrgRegistry()
    registered = await seed_app(registry, 'platform-org', ENTRY, seed_apps.SYSTEM_ACTOR)
    version = int(registered['version'])

    async def served_dirs(conn, app_id, want):
        return {version: app_deploy_mod.serving_dir_of('app', registered['artifactPath'])}

    async def registry_entry_of(org_id, app_id, want):
        assert (org_id, app_id, want) == ('platform-org', APP_ID, version)
        return registered

    async def read_store_bytes(path):
        return store[path]

    monkeypatch.setattr(app_pipe, 'served_dirs', served_dirs)
    monkeypatch.setattr(app_pipe, 'read_store_bytes', read_store_bytes)
    monkeypatch.setattr(app_deploy_mod, 'registry_entry_of', registry_entry_of)

    args = {'app': {'appId': APP_ID, 'pipe': PIPE_PATH, 'version': version}}
    pipeline, ref = await app_pipe.resolve_app_pipe(None, args)

    assert pipeline['project_id'] == 'home-query'
    assert (ref.app_id, ref.version, ref.path, ref.project_id) == (APP_ID, version, PIPE_PATH, 'home-query')


# =============================================================================
# a registered app whose build left no local bundle: its seed fails and is not bound
# =============================================================================

#: A registered app with plans and nothing built for it under static_apps
UNBUILT_ENTRY = {
    'id': 'rocketride.plans',
    'name': 'Plans',
    'version': '1.0.0',
    'mode': 'subscription',
    'billing': {'plans': [{'nickname': 'Builder', 'amountCents': 15000}]},
}


@pytest.mark.asyncio
async def test_an_app_with_no_local_bundle_fails_its_build_and_is_not_bound(static_apps):
    # The real copy finds nothing: the version is stamped failed and its binding withheld
    registry = _Registry()

    assert await seed_manifest_app(registry, 'org', UNBUILT_ENTRY, seed_apps.SYSTEM_ACTOR) is False
    assert registry.build_stamps[-1]['status'] == 'failed'
    assert 'rebuild the app' in registry.build_stamps[-1]['errors'][0]
    assert registry.bindings == []
    assert registry.public is None
