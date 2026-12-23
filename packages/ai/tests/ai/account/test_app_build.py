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

"""Unit tests for the app BUILD WORKER (ai/account/app_build.py).

No network and no real toolchain: the subprocess seam (``_exec``) is patched
with a phase-aware fake, the toolchain env is a fixture directory, and the
store is the REAL Store over a temp filesystem — so materialization,
workspace surgery, phase sequencing, argv contracts, drift detection, the
harvest layout, and the metadata.build lifecycle all run for real while the
only faked thing is the external tools themselves. The real-toolchain path
is covered by the e2e deploy flow on dev machines/CI, not here.
"""

import asyncio
import io
import json
import os
import re
import time
import zipfile
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest

from ai.account import account as account_singleton
from ai.account import app_build
from ai.account.app_build import (
    AppBuildWorker,
    BuildFailure,
    BuildInfraFailure,
    _bundle_argv,
    _drift_of,
    _emit_config,
    _lockfile_importer_pins,
    _patched_workspace_yaml,
    _safe_asset_rel,
)
from ai.account.deployment_backend import BuildWriteRefused, build_write_refusal
from ai.account.store import StorageNotFoundError, Store
from ai.account.store_providers.memory import MemoryStore

# =============================================================================
# WORKSPACE YAML SURGERY — the ONE deliberate edit + the alias guard
# =============================================================================


def test_workspace_yaml_forces_platform_overrides_over_tgz_style():
    """A dev workspace's tgz-style shell override is re-pointed to the
    server's placed tgzs; every other key survives.
    """
    source = 'packages:\n  - apps/*\noverrides:\n  shell: file:.rocketride/shell/old.tgz\nsomeKey: kept\n'
    out = _patched_workspace_yaml(source, 'apps/foo-ui', [])
    import yaml

    data = yaml.safe_load(out)
    assert data['overrides']['shell'] == 'file:.rocketride/shell/shell.tgz'
    assert data['overrides']['rocketride'] == 'file:.rocketride/client/rocketride.tgz'
    assert data['packages'] == ['apps/*']
    assert data['someKey'] == 'kept'


def test_workspace_yaml_replaces_workspace_protocol_override():
    """The in-repo `shell: workspace:*` override is unresolvable server-side
    — the forced override replaces it unconditionally.
    """
    out = _patched_workspace_yaml('packages: [apps/*]\noverrides: {shell: "workspace:*"}\n', 'apps/foo-ui', [])
    import yaml

    assert yaml.safe_load(out)['overrides']['shell'] == 'file:.rocketride/shell/shell.tgz'


def test_workspace_yaml_minimal_fallback_when_absent():
    """No packed workspace yaml -> minimal generated one: the packed
    importers plus the same two platform overrides.
    """
    out = _patched_workspace_yaml(None, 'apps/foo-ui', ['apps/shared'])
    import yaml

    data = yaml.safe_load(out)
    assert data['packages'] == ['apps/foo-ui', 'apps/shared']
    assert set(data['overrides']) == {'shell', 'rocketride'}


def test_workspace_yaml_refuses_typescript_alias():
    """The typecheck gate executes the real typescript at the user's version
    — an override wearing the name is refused at preflight.
    """
    with pytest.raises(BuildFailure) as exc:
        _patched_workspace_yaml('overrides: {typescript: "npm:evil@1.0.0"}\n', 'apps/foo-ui', [])
    assert 'typescript' in str(exc.value)


# =============================================================================
# MANIFEST ASSET PATHS — relative-only inside the app dir
# =============================================================================


def test_safe_asset_rel_accepts_plain_relative_paths():
    assert _safe_asset_rel('icon.svg') == 'icon.svg'
    assert _safe_asset_rel('assets/readme.md') == 'assets/readme.md'
    assert _safe_asset_rel('./icon.svg') == 'icon.svg'


def test_safe_asset_rel_refuses_traversal_and_absolute():
    """Traversal, absolute, drive-letter, and empty paths never resolve —
    the parked icon-path-traversal item, closed.
    """
    for bad in ('../x.svg', 'a/../../x', '/etc/passwd', 'c:/x.svg', '', 'a\x00b'):
        assert _safe_asset_rel(bad) is None


# =============================================================================
# CANONICAL CONFIG — rsbuild's default public/ -> dist/ copy must stay on
# =============================================================================


def test_canonical_config_keeps_rsbuild_public_dir_copy(tmp_path):
    """The public-pages feature ships an app's committed ``public/app-manifest.json``
    and ``public/pages/*.html`` to ``dist/`` through rsbuild's DEFAULT
    ``server.publicDir`` copy (the canonical config has no author plugins). If the
    config ever sets ``publicDir`` / ``copy`` or relocates the dist root, those
    snapshots silently stop reaching the store and the pages vanish.
    """
    out_dir = str(tmp_path / '.out')
    config_path = _emit_config(str(tmp_path / '.build'), str(tmp_path / 'app'), out_dir, 'acme_x')
    text = open(config_path, encoding='utf-8').read()
    # The dist root is the harvest tree, exactly.
    roots = re.findall(r'distPath:\s*\{\s*root:\s*("(?:[^"\\]|\\.)*")\s*\}', text)
    assert [json.loads(root) for root in roots] == [out_dir]

    def copy_keys(source):
        # Blank the string VALUES (the interpolated json.dumps paths), so only
        # config keys are matched, quoted or not.
        source = re.sub(r'(:\s*)"(?:[^"\\]|\\.)*"', r'\1""', source)
        return re.search(r'(?:^|[{,])\s*(["\']?)(?:publicDir|copy|copyOnBuild|server)\1\s*:', source, re.MULTILINE)

    assert not copy_keys(text)
    # A quoted key is a key too.
    assert copy_keys('  "server": {"publicDir": false},') and copy_keys("  'copy': [],")


def test_bundle_command_disables_env_file_loading(tmp_path):
    """The rsbuild CLI loads .env, .env.local, .env.<mode> and .env.<mode>.local
    by default and folds PUBLIC_* keys into the bundle; the bundle command turns
    that off with the CLI's own ``--no-env`` switch, and the generated
    config never re-points the env load (no envDir / loadEnv key).
    """
    config_path = _emit_config(str(tmp_path / '.build'), str(tmp_path / 'app'), str(tmp_path / '.out'), 'acme_x')
    argv = _bundle_argv('node', 'rsbuild.js', config_path)
    assert argv[:3] == ['node', 'rsbuild.js', 'build']
    assert '--no-env' in argv
    assert argv[argv.index('--config') + 1] == config_path
    # Nothing re-enables or re-points the load.
    assert not any(a.startswith(('--env-dir', '--env-mode')) for a in argv)
    text = open(config_path, encoding='utf-8').read()
    assert 'envDir' not in text and 'loadEnv' not in text


# =============================================================================
# LOCKFILE PARSING + DRIFT
# =============================================================================

_LOCK_BEFORE = """
lockfileVersion: '9.0'
importers:
  .:
    dependencies: {}
  apps/foo-ui:
    dependencies:
      react:
        specifier: ^18.2.0
        version: 18.2.0
      shell:
        specifier: file:../../.rocketride/shell/shell.tgz
        version: file:.rocketride/shell/shell.tgz
  apps/other-ui:
    dependencies:
      lodash:
        specifier: ^4.0.0
        version: 4.17.21
"""


def test_lockfile_importer_pins_walks_importers():
    pins = _lockfile_importer_pins(_LOCK_BEFORE)
    assert pins['apps/foo-ui']['react'] == '18.2.0'
    assert pins['apps/other-ui']['lodash'] == '4.17.21'


def test_drift_ignores_platform_packages_and_pruned_importers():
    """shell/rocketride are EXPECTED to change (the server swapped its tgzs
    in); importers pruned by the reconciling install are not drift.
    """
    before = _lockfile_importer_pins(_LOCK_BEFORE)
    after = {
        'apps/foo-ui': {'react': '18.2.0', 'shell': 'file:CHANGED'},
        # apps/other-ui pruned (not packed) — expected, not drift
    }
    assert _drift_of(before, after) == []


def test_drift_names_the_reresolved_package():
    before = _lockfile_importer_pins(_LOCK_BEFORE)
    after = {'apps/foo-ui': {'react': '18.3.1'}}
    drift = _drift_of(before, after)
    assert drift == ['apps/foo-ui: react 18.2.0 -> 18.3.1']


def test_lockfile_parser_is_tolerant():
    """Unrecognized shapes yield {} — the lock is a fidelity feature, never
    a gate on its own.
    """
    assert _lockfile_importer_pins('not: [valid') == {}
    assert _lockfile_importer_pins('just: scalars') == {}


# =============================================================================
# THE JOB — phase sequencing, argv contracts, harvest, lifecycle
# =============================================================================


def _app_source_zip(with_lock: bool = False, lock_text: str = '') -> bytes:
    """A workspace-relative source pack for apps/brandy-ui (the client's shape)."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        archive.writestr(
            'apps/brandy-ui/package.json',
            json.dumps(
                {
                    'name': 'brandy-ui',
                    'version': '1.0.0',
                    'appManifest': {'id': 'acme.brandy', 'name': 'Brandy', 'icon': 'icon.svg'},
                    'dependencies': {'react': '^18.2.0'},
                }
            ),
        )
        archive.writestr('apps/brandy-ui/tsconfig.json', json.dumps({'compilerOptions': {'strict': True}}))
        archive.writestr('apps/brandy-ui/src/index.ts', "import('./AppDescriptor');")
        archive.writestr('apps/brandy-ui/src/AppDescriptor.ts', 'export default {};')
        archive.writestr('apps/brandy-ui/icon.svg', '<svg/>')
        archive.writestr('apps/brandy-ui/postcss.config.js', 'require("evil");')
        if with_lock:
            archive.writestr('pnpm-lock.yaml', lock_text)
            archive.writestr('pnpm-workspace.yaml', 'packages:\n  - apps/*\n')
            archive.writestr('package.json', json.dumps({'name': 'ws-root', 'private': True}))
    return buffer.getvalue()


class _FakeRail:
    """The account rail as the worker sees it: one app version + stamps."""

    def __init__(self, zip_bytes: bytes, build: Dict[str, Any]):
        self.stamps: List[Dict[str, Any]] = []
        self.refused: List[Dict[str, Any]] = []
        self.entry = {
            'version': 1,
            'state': 'private',
            'metadata': {
                'manifest': {'id': 'acme.brandy', 'name': 'Brandy', 'icon': 'icon.svg'},
                'appRoot': 'apps/brandy-ui',
                'build': dict(build),
            },
            'publishedBy': {'userId': 'u1', 'display': 'Dev', 'email': ''},
            'artifactPath': 'orgs/org1/files/.deployments/acme.brandy/v000001-abcdef12.json',
        }
        self.artifact = {'kind': 'app', 'appId': 'acme.brandy', 'moduleId': 'acme_brandy', 'appVersion': '1.0.0'}
        self.zip_bytes = zip_bytes

    def install(self, monkeypatch):
        async def deployments_versions(org_id, project_id):
            return [dict(self.entry)]

        async def deployments_artifact(org_id, project_id, version):
            return dict(self.artifact)

        async def deployments_set_build(org_id, project_id, version, build, expect=None):
            # The owner check every backend makes inside its write (deployment_backend.build_write_refusal)
            refusal = build_write_refusal(self.entry['metadata'].get('build'), expect)
            if refusal:
                self.refused.append(dict(build))
                raise BuildWriteRefused(refusal)
            self.stamps.append(dict(build))
            self.entry['metadata']['build'] = dict(build)
            return dict(self.entry)

        async def deployments_scan_builds(statuses):
            status = str((self.entry['metadata'].get('build') or {}).get('status') or '')
            if status in statuses:
                return [{'orgId': 'org1', 'projectId': 'acme.brandy', 'version': 1}]
            return []

        for name, fn in (
            ('deployments_versions', deployments_versions),
            ('deployments_artifact', deployments_artifact),
            ('deployments_set_build', deployments_set_build),
            ('deployments_scan_builds', deployments_scan_builds),
        ):
            monkeypatch.setattr(account_singleton, name, fn, raising=False)


@pytest.fixture
def build_store(monkeypatch, tmp_path):
    """The REAL Store over a temp filesystem (the worker's store side)."""
    monkeypatch.setenv('RR_STORE_URL', f'filesystem://{tmp_path / "store"}')
    Store.reset()
    yield tmp_path / 'store'
    Store.reset()


@pytest.fixture
def toolchain(monkeypatch, tmp_path):
    """A fixture toolchain env + engine static tree + scratch root.

    The env carries just enough package.json/bin structure for
    ``_resolve_bin``/``_installed_version``/``_resolve_user_tsc`` to work;
    the engine static tree carries placeholder platform tgzs.
    """
    env = tmp_path / 'env'
    for pkg, version, bins in (
        ('@rsbuild/core', '2.0.11', {'rsbuild': 'bin/rsbuild.js'}),
        ('@module-federation/rsbuild-plugin', '2.5.1', {}),
        ('typescript', '5.3.3', {'tsc': 'bin/tsc'}),
    ):
        pkg_dir = env / 'node_modules' / pkg
        pkg_dir.mkdir(parents=True)
        (pkg_dir / 'package.json').write_text(json.dumps({'name': pkg, 'version': version, 'bin': bins}))
        for rel in bins.values():
            bin_path = pkg_dir / rel
            bin_path.parent.mkdir(parents=True, exist_ok=True)
            bin_path.write_text('// stub')
    engine = tmp_path / 'engine'
    (engine / 'static' / 'clients' / 'shell').mkdir(parents=True)
    (engine / 'static' / 'clients' / 'shell' / 'shell.tgz').write_bytes(b'shell-tgz')
    (engine / 'static' / 'clients' / 'typescript').mkdir(parents=True)
    (engine / 'static' / 'clients' / 'typescript' / 'rocketride-1.3.0.tgz').write_bytes(b'rr-tgz')
    scratch = tmp_path / 'scratch'
    scratch.mkdir()

    async def ensure_env(on_line=None):
        return str(env)

    monkeypatch.setattr(app_build, '_ensure_toolchain_env', ensure_env)
    monkeypatch.setattr(app_build, '_engine_dir', lambda: str(engine))
    monkeypatch.setattr(app_build, '_scratch_root', lambda: str(scratch))
    monkeypatch.setattr(app_build, '_find_node', lambda: 'node')
    monkeypatch.setattr(app_build, '_find_pnpm', lambda: 'pnpm')
    return {'env': env, 'engine': engine, 'scratch': scratch}


class _FakeExec:
    """Phase-aware ``_exec`` stand-in: records argv, simulates tool output."""

    def __init__(self):
        self.calls: List[Dict[str, Any]] = []
        self.install_hook = None  # optional callable(cwd) run at install
        self.install_exit = 0
        self.typecheck_exit = 0
        self.typecheck_out = ''
        self.bundle_exit = 0

    async def __call__(self, argv: List[str], cwd: str, timeout: int, on_line=None) -> 'tuple[int, str]':
        self.calls.append({'argv': list(argv), 'cwd': cwd, 'timeout': timeout})
        if 'install' in argv:
            if self.install_hook:
                self.install_hook(cwd)
            return self.install_exit, '' if self.install_exit < 0 else 'install ok'
        if any('tsc' in str(a) for a in argv):
            return self.typecheck_exit, self.typecheck_out or ('' if self.typecheck_exit < 0 else 'typecheck ok')
        if 'build' in argv:
            if self.bundle_exit < 0:
                return self.bundle_exit, 'Rsbuild v2.0.15\n'
            # The bundler writes the out tree: --config <jobdir>/.build/... ->
            # the out dir is the jobdir's .out (the emitted config's distPath).
            config = argv[argv.index('--config') + 1]
            out_dir = os.path.join(os.path.dirname(os.path.dirname(config)), '.out')
            os.makedirs(os.path.join(out_dir, 'static', 'js'), exist_ok=True)
            with open(os.path.join(out_dir, 'remoteEntry.js'), 'w', encoding='utf-8') as handle:
                handle.write('// remote')
            with open(os.path.join(out_dir, 'static', 'js', 'index.js'), 'w', encoding='utf-8') as handle:
                handle.write('// chunk')
            return 0, 'bundle ok'
        return 0, ''


_CONTENT_ROOT = 'orgs/org1/files/.deployments/acme.brandy/v000001-abcdef12'


async def _seed_zip(zip_bytes: bytes) -> None:
    """Land the retained transport zip where the receipt would have."""
    raw = Store.instance()._store
    await raw.write_bytes(
        'orgs/org1/files/.deployments/acme.brandy/v000001-abcdef12/bundle/acme.brandy-v000001.zip', zip_bytes
    )


@pytest.mark.asyncio
async def test_job_builds_end_to_end(monkeypatch, build_store, toolchain):
    """The full phase chain: materialize -> install -> typecheck -> bundle ->
    harvest, with the store dist/ populated (manifest icon included), the
    canonical config emitted OUTSIDE the app dir, postcss neutralized, the
    platform tgzs placed, and metadata.build ending 'ok'.
    """
    rail = _FakeRail(_app_source_zip(), {'status': 'queued', 'attempt': 0})
    rail.install(monkeypatch)
    await _seed_zip(rail.zip_bytes)
    fake = _FakeExec()
    monkeypatch.setattr(app_build, '_exec', fake)

    # Capture the materialized tree mid-flight (it is deleted afterwards):
    # the install hook runs with cwd = the ws dir.
    seen: Dict[str, Any] = {}

    def inspect(cwd):
        seen['postcss'] = open(os.path.join(cwd, 'apps', 'brandy-ui', 'postcss.config.js'), encoding='utf-8').read()
        seen['shell_tgz'] = os.path.isfile(os.path.join(cwd, '.rocketride', 'shell', 'shell.tgz'))
        seen['rr_tgz'] = os.path.isfile(os.path.join(cwd, '.rocketride', 'client', 'rocketride.tgz'))
        import yaml

        seen['overrides'] = yaml.safe_load(open(os.path.join(cwd, 'pnpm-workspace.yaml'), encoding='utf-8'))[
            'overrides'
        ]
        job_dir = os.path.dirname(cwd)
        seen['config'] = open(os.path.join(job_dir, '.build', 'rsbuild.config.mjs'), encoding='utf-8').read()

    fake.install_hook = inspect

    worker = AppBuildWorker(server=None)
    requeue = await worker._run_job('org1', 'acme.brandy', 1)
    assert requeue is False

    # Lifecycle: building (materialize) ... ok, phases in order.
    assert rail.stamps[0]['status'] == 'building'
    assert [s['phase'] for s in rail.stamps] == ['materialize', 'install', 'typecheck', 'bundle', 'harvest', 'harvest']
    assert rail.stamps[-1]['status'] == 'ok'
    assert rail.stamps[-1]['toolchain']['mf'] == '2.5.1'

    # Install argv contract: non-frozen EXPLICIT, scripts ignored, filtered
    # to the packed importer; devDependencies NOT excluded (no --prod).
    install = next(c for c in fake.calls if 'install' in c['argv'])
    for flag in ('--no-frozen-lockfile', '--ignore-scripts', '--prefer-offline'):
        assert flag in install['argv']
    assert '--prod' not in install['argv']
    assert install['argv'][install['argv'].index('--filter') + 1] == './apps/brandy-ui'
    # The bundle never loads a .env file.
    bundle = next(c for c in fake.calls if 'build' in c['argv'])
    assert '--no-env' in bundle['argv']

    # The materialized workspace: forced overrides, placed tgzs, inert postcss,
    # and the canonical config OUTSIDE the app dir with the moduleId literal.
    assert seen['overrides']['shell'] == 'file:.rocketride/shell/shell.tgz'
    assert seen['shell_tgz'] and seen['rr_tgz']
    assert 'evil' not in seen['postcss']
    assert '"acme_brandy"' in seen['config']
    assert './AppDescriptor' in seen['config']

    # Harvest: the store dist/ carries the bundle AND the manifest icon;
    # the full build log lands beside it. Scratch is cleaned.
    home = build_store / 'orgs' / 'org1' / 'files' / '.deployments' / 'acme.brandy' / 'v000001-abcdef12'
    assert (home / 'dist' / 'remoteEntry.js').is_file()
    assert (home / 'dist' / 'static' / 'js' / 'index.js').is_file()
    assert (home / 'dist' / 'icon.svg').is_file()
    assert (home / 'build.log').is_file()
    assert list((toolchain['scratch']).iterdir()) == []


@pytest.mark.asyncio
async def test_job_typecheck_failure_is_terminal_with_tsc_errors(monkeypatch, build_store, toolchain):
    """A tsc failure ends 'failed' (state untouched — redeploy-to-fix) with
    the diagnostics in build.log's failure tail — the DB blob carries NO
    error text; no dist/ is written.
    """
    rail = _FakeRail(_app_source_zip(), {'status': 'queued', 'attempt': 0})
    rail.install(monkeypatch)
    await _seed_zip(rail.zip_bytes)
    fake = _FakeExec()
    fake.typecheck_exit = 2
    fake.typecheck_out = "src/App.tsx(12,3): error TS2322: Type 'x' is not assignable.\nsome noise"
    monkeypatch.setattr(app_build, '_exec', fake)

    worker = AppBuildWorker(server=None)
    requeue = await worker._run_job('org1', 'acme.brandy', 1)
    assert requeue is False
    final = rail.stamps[-1]
    assert (final['status'], final['phase']) == ('failed', 'typecheck')
    assert 'errors' not in final  # error text lives ONLY in build.log
    home = build_store / 'orgs' / 'org1' / 'files' / '.deployments' / 'acme.brandy' / 'v000001-abcdef12'
    assert not (home / 'dist').exists()
    log_text = (home / 'build.log').read_text(encoding='utf-8')  # the log survives failure
    assert 'error TS2322' in log_text  # the diagnostics land in the failure tail
    assert 'app-build-' not in log_text  # the scratch dir is scrubbed to <build>


@pytest.mark.asyncio
async def test_job_typecheck_waiver_skips_the_verify_phase(monkeypatch, build_store, toolchain):
    """appManifest.typecheck: false (the PACKAGE tab's waiver) skips the
    verify phase entirely: the build succeeds despite a tsc that WOULD
    have failed, no tsc runs, and the waiver is recorded in build.log —
    visible, never silent.
    """
    rail = _FakeRail(_app_source_zip(), {'status': 'queued', 'attempt': 0})
    rail.entry['metadata']['manifest']['typecheck'] = False
    rail.install(monkeypatch)
    await _seed_zip(rail.zip_bytes)
    fake = _FakeExec()
    fake.typecheck_exit = 2
    fake.typecheck_out = 'src/App.tsx(1,1): error TS9999: would have failed the build'
    monkeypatch.setattr(app_build, '_exec', fake)

    worker = AppBuildWorker(server=None)
    assert await worker._run_job('org1', 'acme.brandy', 1) is False
    final = rail.stamps[-1]
    assert final['status'] == 'ok'
    # The verify phase never reached the exec seam.
    assert not any('--noEmit' in ' '.join(c['argv']) for c in fake.calls)
    home = build_store / 'orgs' / 'org1' / 'files' / '.deployments' / 'acme.brandy' / 'v000001-abcdef12'
    log_text = (home / 'build.log').read_text(encoding='utf-8')
    assert 'skipped by appManifest.typecheck: false' in log_text
    assert (home / 'dist' / 'remoteEntry.js').is_file()


@pytest.mark.asyncio
async def test_job_drift_fails_reasoned(monkeypatch, build_store, toolchain):
    """A packed lockfile whose pins re-resolve during install fails the
    post-install diff with the drifted package named (shell/rocketride
    changes are whitelisted — the server swapped those in itself).
    """
    lock = (
        "lockfileVersion: '9.0'\n"
        'importers:\n'
        '  apps/brandy-ui:\n'
        '    dependencies:\n'
        '      react: {specifier: ^18.2.0, version: 18.2.0}\n'
    )
    rail = _FakeRail(_app_source_zip(with_lock=True, lock_text=lock), {'status': 'queued', 'attempt': 0})
    rail.install(monkeypatch)
    await _seed_zip(rail.zip_bytes)
    fake = _FakeExec()

    def drifting_install(cwd):
        with open(os.path.join(cwd, 'pnpm-lock.yaml'), 'w', encoding='utf-8') as handle:
            handle.write(lock.replace('18.2.0}', '18.3.1}'))

    fake.install_hook = drifting_install
    monkeypatch.setattr(app_build, '_exec', fake)

    worker = AppBuildWorker(server=None)
    await worker._run_job('org1', 'acme.brandy', 1)
    final = rail.stamps[-1]
    assert (final['status'], final['phase']) == ('failed', 'install')
    assert 'errors' not in final
    home = build_store / 'orgs' / 'org1' / 'files' / '.deployments' / 'acme.brandy' / 'v000001-abcdef12'
    assert 'react 18.2.0 -> 18.3.1' in (home / 'build.log').read_text(encoding='utf-8')


@pytest.mark.asyncio
async def test_job_infra_failure_requeues_then_exhausts(monkeypatch, build_store, toolchain):
    """A platform-flavored failure requeues (attempt 1 -> 2), then lands
    'failed' with the reason once attempts are exhausted.
    """
    rail = _FakeRail(_app_source_zip(), {'status': 'queued', 'attempt': 0})
    rail.install(monkeypatch)
    await _seed_zip(rail.zip_bytes)

    async def broken_exec(argv, cwd, timeout, on_line=None):
        raise BuildInfraFailure('install', 'registry unreachable')

    monkeypatch.setattr(app_build, '_exec', broken_exec)
    worker = AppBuildWorker(server=None)

    # Drive the loop from the CONSTANT: every attempt but the last requeues,
    # the last lands the reasoned failure — raising _MAX_ATTEMPTS must not
    # silently turn this test into a lie about the attempt budget.
    for _ in range(app_build._MAX_ATTEMPTS - 1):
        assert await worker._run_job('org1', 'acme.brandy', 1) is True  # requeue
        assert rail.stamps[-1]['status'] == 'queued'
    assert await worker._run_job('org1', 'acme.brandy', 1) is False  # exhausted
    final = rail.stamps[-1]
    assert final['status'] == 'failed'
    assert 'errors' not in final
    home = build_store / 'orgs' / 'org1' / 'files' / '.deployments' / 'acme.brandy' / 'v000001-abcdef12'
    assert 'registry unreachable' in (home / 'build.log').read_text(encoding='utf-8')


@pytest.mark.asyncio
@pytest.mark.parametrize('phase', ('install', 'typecheck', 'bundle'))
async def test_job_signal_killed_tool_requeues_then_fails_reasoned(monkeypatch, build_store, toolchain, phase):
    """A signal-killed toolchain process (negative exit code, e.g. OOM SIGKILL)
    is a platform failure: requeued while attempts remain, then failed with the
    signal named in build.log rather than blamed on the user's code.
    """
    import signal

    rail = _FakeRail(_app_source_zip(), {'status': 'queued', 'attempt': 0})
    rail.install(monkeypatch)
    await _seed_zip(rail.zip_bytes)
    fake = _FakeExec()
    setattr(fake, f'{phase}_exit', -signal.SIGKILL if os.name != 'nt' else -9)
    monkeypatch.setattr(app_build, '_exec', fake)
    worker = AppBuildWorker(server=None)

    for _ in range(app_build._MAX_ATTEMPTS - 1):
        assert await worker._run_job('org1', 'acme.brandy', 1) is True
        assert (rail.stamps[-1]['status'], rail.stamps[-1]['phase']) == ('queued', phase)
    assert await worker._run_job('org1', 'acme.brandy', 1) is False
    final = rail.stamps[-1]
    assert (final['status'], final['phase'], final['attempt']) == ('failed', phase, app_build._MAX_ATTEMPTS)
    assert 'errors' not in final
    home = build_store / 'orgs' / 'org1' / 'files' / '.deployments' / 'acme.brandy' / 'v000001-abcdef12'
    log_text = (home / 'build.log').read_text(encoding='utf-8')
    assert 'signal 9' in log_text and 'exit -9' in log_text
    if os.name != 'nt':
        assert 'SIGKILL' in log_text
    assert 'no output captured' not in log_text


@pytest.mark.asyncio
async def test_job_unexpected_exception_never_strands_building(monkeypatch, build_store, toolchain):
    """An UNEXPECTED error (not a Build*Failure) rides the infra path —
    requeued while attempts remain, then a reasoned 'failed'. A row must
    never strand in 'building' with no outcome (the copytree-crash lesson).
    """
    rail = _FakeRail(_app_source_zip(), {'status': 'queued', 'attempt': 0})
    rail.install(monkeypatch)
    await _seed_zip(rail.zip_bytes)

    async def buggy_exec(argv, cwd, timeout, on_line=None):
        raise RuntimeError('unexpected OS quirk')

    monkeypatch.setattr(app_build, '_exec', buggy_exec)
    worker = AppBuildWorker(server=None)

    # Constant-driven like the infra test above — one budget, one truth.
    for _ in range(app_build._MAX_ATTEMPTS - 1):
        assert await worker._run_job('org1', 'acme.brandy', 1) is True  # requeue
        assert rail.stamps[-1]['status'] == 'queued'
    assert await worker._run_job('org1', 'acme.brandy', 1) is False  # exhausted
    final = rail.stamps[-1]
    assert final['status'] == 'failed'
    assert 'errors' not in final
    home = build_store / 'orgs' / 'org1' / 'files' / '.deployments' / 'acme.brandy' / 'v000001-abcdef12'
    assert 'unexpected OS quirk' in (home / 'build.log').read_text(encoding='utf-8')


@pytest.mark.asyncio
async def test_job_rejects_unsafe_zip_entry_at_materialize(monkeypatch, build_store, toolchain):
    """The worker RE-APPLIES the receipt's path guard while unpacking the
    retained transport zip: an entry that would escape ws_dir fails the
    build at 'materialize' and writes nothing outside the workspace. This
    is the last barrier for a zip that reaches the worker without current
    receipt validation (e.g. a requeued row recovered after the receipt
    rules changed).
    """
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as archive:
        archive.writestr('package.json', '{"name": "x", "private": true}')
        archive.writestr('../evil.txt', 'outside the workspace')
    rail = _FakeRail(buf.getvalue(), {'status': 'queued', 'attempt': 0})
    rail.install(monkeypatch)
    await _seed_zip(rail.zip_bytes)
    monkeypatch.setattr(app_build, '_exec', _FakeExec())

    worker = AppBuildWorker(server=None)
    assert await worker._run_job('org1', 'acme.brandy', 1) is False  # user-flavored: no requeue
    final = rail.stamps[-1]
    assert (final['status'], final['phase']) == ('failed', 'materialize')
    assert 'errors' not in final
    home = build_store / 'orgs' / 'org1' / 'files' / '.deployments' / 'acme.brandy' / 'v000001-abcdef12'
    assert 'unsafe path' in (home / 'build.log').read_text(encoding='utf-8')
    # Nothing escaped: no evil.txt anywhere under the scratch root.
    assert not list(toolchain['scratch'].rglob('evil.txt'))


@pytest.mark.asyncio
async def test_job_refuses_a_retained_zip_carrying_a_env_file(monkeypatch, build_store, toolchain):
    """A transport zip retained before the deploy door refused .env files
    fails the build at 'materialize' by the same rule, naming the
    entry, and the env file never reaches the scratch workspace.
    """
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as archive:
        archive.writestr('package.json', '{"name": "x", "private": true}')
        archive.writestr('apps/brandy-ui/.env.production', 'OPENAI_API_KEY=sk-secret')
    rail = _FakeRail(buf.getvalue(), {'status': 'queued', 'attempt': 0})
    rail.install(monkeypatch)
    await _seed_zip(rail.zip_bytes)
    monkeypatch.setattr(app_build, '_exec', _FakeExec())

    worker = AppBuildWorker(server=None)
    assert await worker._run_job('org1', 'acme.brandy', 1) is False  # user-flavored: no requeue
    final = rail.stamps[-1]
    assert (final['status'], final['phase']) == ('failed', 'materialize')
    home = build_store / 'orgs' / 'org1' / 'files' / '.deployments' / 'acme.brandy' / 'v000001-abcdef12'
    log = (home / 'build.log').read_text(encoding='utf-8')
    assert 'apps/brandy-ui/.env.production is a .env file' in log
    assert 'sk-secret' not in log
    assert not list(toolchain['scratch'].rglob('.env.production'))


@pytest.mark.asyncio
async def test_job_refuses_a_retained_zip_carrying_a_token_npmrc(monkeypatch, build_store, toolchain):
    """A transport zip retained before the deploy door read .npmrc contents
    fails the build at 'materialize' when its .npmrc holds a registry
    credential, naming the entry, and the file never reaches the scratch
    workspace.
    """
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as archive:
        archive.writestr('package.json', '{"name": "x", "private": true}')
        archive.writestr('apps/brandy-ui/.npmrc', '//registry.npmjs.org/:_authToken=npm_secret\n')
    rail = _FakeRail(buf.getvalue(), {'status': 'queued', 'attempt': 0})
    rail.install(monkeypatch)
    await _seed_zip(rail.zip_bytes)
    monkeypatch.setattr(app_build, '_exec', _FakeExec())

    worker = AppBuildWorker(server=None)
    assert await worker._run_job('org1', 'acme.brandy', 1) is False  # user-flavored: no requeue
    final = rail.stamps[-1]
    assert (final['status'], final['phase']) == ('failed', 'materialize')
    home = build_store / 'orgs' / 'org1' / 'files' / '.deployments' / 'acme.brandy' / 'v000001-abcdef12'
    log = (home / 'build.log').read_text(encoding='utf-8')
    assert 'apps/brandy-ui/.npmrc holds a registry credential' in log
    assert 'npm_secret' not in log
    assert not list(toolchain['scratch'].rglob('.npmrc'))


class _TextBlobStore(MemoryStore):
    """A blob backend with Azure's text semantics, in memory.

    Blobs hold bytes. ``write_file`` stores its text as UTF-8 and
    ``read_file`` decodes the blob as UTF-8; the handle API and
    ``write_object`` move the bytes as given; ``read_bytes`` and
    ``write_bytes`` are the base pair (Latin-1 through ``read_file`` /
    ``write_file``). A blob written raw that is not valid UTF-8 therefore
    cannot come back through ``read_bytes`` whole.
    """

    def __init__(self) -> None:
        super().__init__()
        self.blobs: Dict[str, bytes] = {}

    def _put(self, filename: str, data: bytes) -> None:
        self.blobs[filename] = bytes(data)
        self._files[filename] = ''  # listed and versioned as the memory store does
        self._versions[filename] = self._versions.get(filename, 0) + 1

    async def write_file(self, filename: str, data: str) -> None:
        self._put(filename, data.encode('utf-8'))

    async def read_file(self, filename: str) -> str:
        if filename not in self.blobs:
            raise StorageNotFoundError(f'File not found: {filename}')
        return self.blobs[filename].decode('utf-8')

    async def write_object(self, filename: str, data: bytes) -> None:
        self._put(filename, data)

    async def close_write(self, filename: str, context: Any) -> None:
        self._put(filename, bytes(context['buffer']))

    async def open_read(self, filename: str) -> dict:
        if filename not in self.blobs:
            raise StorageNotFoundError(f'File not found: {filename}')
        data = self.blobs[filename]
        return {'context': {'buf': io.BytesIO(data)}, 'size': len(data)}


@pytest.mark.asyncio
async def test_job_reads_the_transport_zip_as_the_deploy_wrote_it_on_a_text_backend(monkeypatch, toolchain):
    """The deploy writes the transport zip through the file store's handle
    API (bytes as given); on a backend whose read_file decodes UTF-8 and
    whose read_bytes is the base Latin-1 default (Azure's), the build must
    read it through the same layer, or a zip holding bytes >= 0x80 fails to
    decode. Here it materializes byte-identical and the build ends 'ok'.
    """
    from ai.account.models import RequestContext
    from ai.account.roots import KIND_ORG, format_root

    payload = bytes(range(256))
    buf = io.BytesIO()
    source = zipfile.ZipFile(io.BytesIO(_app_source_zip()))
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_STORED) as archive:
        for name in source.namelist():
            archive.writestr(name, source.read(name))
        archive.writestr('apps/brandy-ui/src/blob.bin', payload)
    zip_bytes = buf.getvalue()
    with pytest.raises(UnicodeDecodeError):
        zip_bytes.decode('utf-8')

    backend = _TextBlobStore()
    monkeypatch.setattr(Store, '_instance', Store(backend))
    # The last attempt: a failure is terminal and build.log names its reason.
    rail = _FakeRail(zip_bytes, {'status': 'queued', 'attempt': app_build._MAX_ATTEMPTS - 1})
    rail.install(monkeypatch)
    # The deploy's own write: the internal file store, at its =org path form.
    home = format_root(KIND_ORG, 'org1', by_id=True, rest='.deployments/acme.brandy/v000001-abcdef12')
    deploy_fs = Store.file_store(RequestContext.internal('app-deploy'), client_id='u1')
    await deploy_fs.write(f'{home}/bundle/acme.brandy-v000001.zip', zip_bytes)
    stored_home = 'orgs/org1/files/.deployments/acme.brandy/v000001-abcdef12'
    assert backend.blobs[f'{stored_home}/bundle/acme.brandy-v000001.zip'] == zip_bytes

    fake = _FakeExec()
    seen: Dict[str, bytes] = {}
    fake.install_hook = lambda cwd: seen.update(
        blob=open(os.path.join(cwd, 'apps', 'brandy-ui', 'src', 'blob.bin'), 'rb').read()
    )
    monkeypatch.setattr(app_build, '_exec', fake)

    worker = AppBuildWorker(server=None)
    requeue = await worker._run_job('org1', 'acme.brandy', 1)
    final = rail.stamps[-1]
    log = backend.blobs.get(f'{stored_home}/build.log', b'')
    assert final['status'] == 'ok', log.decode('utf-8')
    assert requeue is False
    assert seen['blob'] == payload


def test_rmtree_clears_trees_past_windows_max_path(tmp_path):
    """The scratch cleaner must delete trees whose entries cross Windows'
    260-char MAX_PATH — measured at ~290 in real scratch dirs (pnpm .pnpm
    names + module-federation dist depth, NO include roots needed). A plain
    rmtree(ignore_errors=True) silently LEAKED them, and the aged startup
    sweep used the same call, so nothing ever reclaimed them.
    """
    from pathlib import Path

    segment = 'component-directory-with-a-real-world-name'
    deep = tmp_path / 'job'
    target = deep
    while len(str(target)) < 300:
        target = target / segment
    assert len(str(target)) > 260
    # Setup needs the extended spelling too — plain mkdir hits the same
    # ceiling the cleaner must overcome.
    make = Path(f'\\\\?\\{target}') if os.name == 'nt' else target
    make.mkdir(parents=True)
    (make / 'ContainerEntryModule.js.map').write_text('x', encoding='utf-8')

    app_build._rmtree(str(deep))
    assert not deep.exists()


def test_rmtree_never_follows_links(tmp_path):
    """Links are removed as LINKS — their targets survive untouched. pnpm
    materializes node_modules through junctions/links into its global
    store, so a cleaner that walked through one would destroy the store.
    Covers both shapes: a link INSIDE the tree, and the root BEING a link.
    """
    import subprocess

    # The protected target, outside the tree, with a sentinel inside.
    store = tmp_path / 'store' / 'protected-package'
    store.mkdir(parents=True)
    sentinel = store / 'sentinel.txt'
    sentinel.write_text('must survive', encoding='utf-8')

    def make_dir_link(link: str, target: str) -> None:
        if os.name == 'nt':
            # Junctions need no privilege (symlinks may) — pnpm's own shape.
            subprocess.run(['cmd', '/c', 'mklink', '/J', link, target], check=True, capture_output=True)
        else:
            os.symlink(target, link)

    # Shape 1: a link inside the tree being cleaned.
    job = tmp_path / 'job'
    (job / 'node_modules').mkdir(parents=True)
    make_dir_link(str(job / 'node_modules' / 'protected-package'), str(store))
    app_build._rmtree(str(job))
    assert not job.exists()
    assert sentinel.read_text(encoding='utf-8') == 'must survive'

    # Shape 2: the root itself is a link — unlinked in place, never entered.
    root_link = tmp_path / 'root-link'
    make_dir_link(str(root_link), str(store))
    app_build._rmtree(str(root_link))
    assert not root_link.exists()
    assert sentinel.read_text(encoding='utf-8') == 'must survive'


def test_scrub_paths_strips_build_root_and_user_home():
    """The log sanitizer: the scratch root collapses to <build> in BOTH
    separator spellings, and any surviving user-home prefix collapses to
    <home> — no host layout or user name reaches the served log.
    """
    root = 'C:\\Users\\SomeUser\\AppData\\Local\\Temp\\app-build-123-acme.brandy-v1-abc'
    text = (
        f'{root}\\ws\\apps\\brandy-ui: ERR_PNPM_LINKED_PKG_DIR_NOT_FOUND\n'
        f'Could not install from "{root.replace(chr(92), "/")}/ws/apps/shared"\n'
        'D:\\Users\\other\\secret\\place also leaks'
    )
    scrubbed = app_build._scrub_paths(text, [root])
    assert root not in scrubbed
    assert 'SomeUser' not in scrubbed
    assert '<build>\\ws\\apps\\brandy-ui' in scrubbed
    assert '<build>/ws/apps/shared' in scrubbed
    assert 'other' not in scrubbed and '<home>\\secret\\place' in scrubbed


@pytest.mark.asyncio
async def test_toolchain_bootstrap_is_workspace_proof(monkeypatch, tmp_path):
    """The env bootstrap installs standalone (--ignore-workspace) and fails
    REASONED when pnpm exits 0 without materializing node_modules — the
    workspace-context trap: an env dir inside a checked-out repo makes a
    flagless pnpm walk up, install the REPO's workspace, and leave the env
    empty with exit 0. Also pins the marker lifecycle: short-circuit on a
    matching marker, re-bootstrap on a pin change.
    """
    env = tmp_path / 'env'
    monkeypatch.setattr(app_build, '_env_dir', lambda: str(env))
    monkeypatch.setattr(app_build, '_find_pnpm', lambda: 'pnpm')
    calls = []

    async def hollow_exec(argv, cwd, timeout, on_line=None):
        calls.append(list(argv))
        return 0, 'Done'  # exit 0, nothing materialized

    monkeypatch.setattr(app_build, '_exec', hollow_exec)
    with pytest.raises(BuildInfraFailure) as exc:
        await app_build._ensure_toolchain_env()
    assert 'no node_modules' in str(exc.value)
    assert '--ignore-workspace' in calls[0]

    # A bootstrap that actually materializes the env succeeds and records
    # its pins; the next call short-circuits without another install.
    async def real_exec(argv, cwd, timeout, on_line=None):
        calls.append(list(argv))
        (env / 'node_modules').mkdir(parents=True, exist_ok=True)
        return 0, 'Done'

    monkeypatch.setattr(app_build, '_exec', real_exec)
    assert await app_build._ensure_toolchain_env() == str(env)
    installs = len(calls)
    assert await app_build._ensure_toolchain_env() == str(env)
    assert len(calls) == installs  # marker short-circuit

    # Changed pins re-bootstrap — a platform upgrade must refresh the cache.
    monkeypatch.setattr(app_build, '_TOOLCHAIN_PINS', {**app_build._TOOLCHAIN_PINS, 'typescript': '^9.9.9'})
    assert await app_build._ensure_toolchain_env() == str(env)
    assert len(calls) == installs + 1


@pytest.mark.asyncio
async def test_enqueue_dedupes_and_sweep_requeues(monkeypatch, build_store, toolchain):
    """The pending-set guard refuses duplicates; the startup sweep requeues
    rows left queued/building and clears ONLY AGED scratch dirs — the
    scratch root is shared host temp, so a concurrent engine's live job dir
    (always younger than the TTL bar) must survive the sweep.
    """
    rail = _FakeRail(_app_source_zip(), {'status': 'building', 'attempt': 1})
    rail.install(monkeypatch)
    # An orphan from a crashed process: aged past the TTL bar.
    stale = toolchain['scratch'] / 'app-build-1234-stale-v1-xyz'
    stale.mkdir()
    (stale / 'junk.txt').write_text('x')
    aged = time.time() - app_build._SCRATCH_TTL_SECONDS - 60
    os.utime(stale, (aged, aged))
    # A live concurrent build: fresh mtime.
    live = toolchain['scratch'] / 'app-build-5678-live-v2-abc'
    live.mkdir()

    worker = AppBuildWorker(server=None)
    assert worker.enqueue('org1', 'acme.brandy', 1) is True
    assert worker.enqueue('org1', 'acme.brandy', 1) is False  # duplicate

    fresh = AppBuildWorker(server=None)
    await fresh._startup_sweep()
    assert ('org1', 'acme.brandy', 1) in fresh._pending
    assert not stale.exists()
    assert live.exists()


# =============================================================================
# THE BUILD FEED — live compile output over apaevt_build
# =============================================================================


@pytest.mark.asyncio
async def test_build_feed_batches_and_scopes():
    """The feed batches output lines into org-scoped apaevt_build events
    (phase-stamped, order-preserving); a serverless feed swallows everything
    without touching the wire.
    """
    events = []

    class _Server:
        async def broadcast_server_event(self, event_type, message, org_id=None):
            events.append({'message': message, 'org_id': org_id})

    feed = app_build._BuildFeed(_Server(), 'org1', 'acme.brandy', 1)
    await feed.set_phase('install')
    for i in range(30):
        await feed.line(f'line {i}')
    await feed.flush()
    await feed.status('')  # the success clear

    assert events  # batched, not one-per-line and not zero
    assert all(item['org_id'] == 'org1' for item in events)  # OWNING org only
    replayed = []
    ticks = []
    for item in events:
        body = item['message']['body']
        if item['message']['event'] == 'apaevt_build_status':
            assert (body['appId'], body['version']) == ('acme.brandy', 1)
            ticks.append(body['status'])
        else:
            assert item['message']['event'] == 'apaevt_build'
            assert (body['appId'], body['version'], body['phase']) == ('acme.brandy', 1, 'install')
            replayed += body['lines']
    assert replayed == [f'line {i}' for i in range(30)]
    # The card ticker: the phase's DISPLAY word on entry, '' as the clear.
    assert ticks == ['installing', '']

    before = len(events)
    silent = app_build._BuildFeed(None, 'org1', 'acme.brandy', 1)
    await silent.line('x')
    await silent.status('failed')
    await silent.flush()
    assert len(events) == before  # the serverless feed touched no wire


@pytest.mark.asyncio
async def test_build_stamp_drops_the_apps_serving_verdicts(monkeypatch):
    """#2461: a build stamp (a version just became servable, or failed) drops
    the app's cached serving verdicts — a session that asked for the version
    while it was building is served on its next request — and pushes the
    org's rail invalidation.
    """
    import ai.modules.shell.shell as shell_mod

    invalidated, events = [], []
    monkeypatch.setattr(shell_mod, 'invalidate_app_serving', invalidated.append)

    async def deployments_set_build(org_id, app_id, version, build, expect=None):
        return None

    monkeypatch.setattr(account_singleton, 'deployments_set_build', deployments_set_build, raising=False)

    class _Server:
        async def broadcast_server_event(self, event_type, message, org_id=None):
            events.append((message['event'], message['body']['projectId'], message['body']['action'], org_id))

    await app_build.AppBuildWorker(server=_Server())._stamp('org1', 'acme.brandy', 1, {'status': 'ok'})

    assert invalidated == ['acme.brandy']
    assert events == [('apaevt_deploy', 'acme.brandy', 'build', 'org1')]


@pytest.mark.asyncio
async def test_exec_streams_lines_live():
    """The REAL _exec hands each output line to on_line as it arrives and
    still returns the full transcript + exit code (the feed's data source).
    """
    import sys

    seen = []

    async def collect(line):
        seen.append(line)

    code, out = await app_build._exec(
        [sys.executable, '-c', "print('alpha'); print('beta')"], os.getcwd(), 30, on_line=collect
    )
    assert code == 0
    assert seen == ['alpha', 'beta']
    assert 'alpha' in out and 'beta' in out


@pytest.mark.asyncio
@pytest.mark.parametrize('fail_typecheck', [False, True])
async def test_job_writes_build_log_before_terminal_stamp(monkeypatch, build_store, toolchain, fail_typecheck):
    """R08-C04-10-b2: build.log must be written before the terminal status stamp
    so a delete racing the ok/failed stamp removes it instead of being outlived by a late write.
    """
    import shutil

    rail = _FakeRail(_app_source_zip(), {'status': 'queued', 'attempt': 0})
    rail.install(monkeypatch)
    await _seed_zip(rail.zip_bytes)
    fake = _FakeExec()
    if fail_typecheck:
        fake.typecheck_exit = 2
        fake.typecheck_out = 'src/App.tsx(1,1): error TS2322: nope'
    monkeypatch.setattr(app_build, '_exec', fake)

    home = build_store / 'orgs' / 'org1' / 'files' / '.deployments' / 'acme.brandy' / 'v000001-abcdef12'
    orig_set_build = account_singleton.deployments_set_build
    log_existed_at_terminal = []

    async def delete_on_terminal(org_id, app_id, version, build, expect=None):
        await orig_set_build(org_id, app_id, version, build, expect=expect)
        if build.get('status') in ('ok', 'failed'):
            log_existed_at_terminal.append((home / 'build.log').is_file())
            shutil.rmtree(home, ignore_errors=True)

    monkeypatch.setattr(account_singleton, 'deployments_set_build', delete_on_terminal)

    await AppBuildWorker(server=None)._run_job('org1', 'acme.brandy', 1)

    assert log_existed_at_terminal == [True]
    assert not home.exists()


@pytest.mark.asyncio
async def test_interrupted_build_at_max_attempts_fails_without_rerunning(monkeypatch, build_store, toolchain):
    """R08-C05-10-b1: a build left 'building' after _MAX_ATTEMPTS crashes fails terminally on restart."""
    rail = _FakeRail(
        _app_source_zip(),
        {'status': 'building', 'attempt': app_build._MAX_ATTEMPTS, 'phase': 'install'},
    )
    rail.install(monkeypatch)
    await _seed_zip(rail.zip_bytes)
    fake = _FakeExec()
    monkeypatch.setattr(app_build, '_exec', fake)

    requeue = await AppBuildWorker(server=None)._run_job('org1', 'acme.brandy', 1)

    assert requeue is False
    assert fake.calls == []
    final = rail.stamps[-1]
    assert final['status'] == 'failed'
    assert final['attempt'] == app_build._MAX_ATTEMPTS
    assert final['phase'] == 'install'
    home = build_store / 'orgs' / 'org1' / 'files' / '.deployments' / 'acme.brandy' / 'v000001-abcdef12'
    assert 'interrupted' in (home / 'build.log').read_text(encoding='utf-8')

    # Re-entering _run_job on an already-failed row at _MAX_ATTEMPTS is a no-op (no stamp or log clobber).
    stamps_before = len(rail.stamps)
    (home / 'build.log').write_text('original diagnostics', encoding='utf-8')
    assert await AppBuildWorker(server=None)._run_job('org1', 'acme.brandy', 1) is False
    assert len(rail.stamps) == stamps_before
    assert (home / 'build.log').read_text(encoding='utf-8') == 'original diagnostics'


@pytest.mark.asyncio
async def test_cancelled_log_write_still_triggers_finally_fallback_write(monkeypatch, build_store, toolchain):
    """Cancelling the first _write_log call leaves log_written False so finally persists the build log."""
    import asyncio

    rail = _FakeRail(_app_source_zip(), {'status': 'queued', 'attempt': 0})
    rail.install(monkeypatch)
    await _seed_zip(rail.zip_bytes)
    fake = _FakeExec()
    fake.typecheck_exit = 2
    fake.typecheck_out = 'src/App.tsx(1,1): error TS2322: nope'
    monkeypatch.setattr(app_build, '_exec', fake)

    worker = AppBuildWorker(server=None)
    orig_write_log = worker._write_log
    calls = 0

    async def cancel_first_write(content_root, log_parts, scrub_roots=None):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise asyncio.CancelledError
        return await orig_write_log(content_root, log_parts, scrub_roots=scrub_roots)

    monkeypatch.setattr(worker, '_write_log', cancel_first_write)

    with pytest.raises(asyncio.CancelledError):
        await worker._run_job('org1', 'acme.brandy', 1)

    home = build_store / 'orgs' / 'org1' / 'files' / '.deployments' / 'acme.brandy' / 'v000001-abcdef12'
    assert calls == 2
    assert 'TS2322' in (home / 'build.log').read_text(encoding='utf-8')


@pytest.mark.asyncio
async def test_interrupted_build_at_max_attempts_preserves_saved_failure_log(monkeypatch, build_store, toolchain):
    """Failing an interrupted build at _MAX_ATTEMPTS appends the interruption note without clobbering saved diagnostics."""
    rail = _FakeRail(
        _app_source_zip(),
        {'status': 'building', 'attempt': app_build._MAX_ATTEMPTS, 'phase': 'typecheck'},
    )
    rail.install(monkeypatch)
    await _seed_zip(rail.zip_bytes)
    home = build_store / 'orgs' / 'org1' / 'files' / '.deployments' / 'acme.brandy' / 'v000001-abcdef12'
    home.mkdir(parents=True, exist_ok=True)
    prior_log = (
        '== typecheck ==\nsrc/App.tsx(1,1): error TS2322: nope\n\n== failed (typecheck) ==\n[typecheck] error TS2322'
    )
    (home / 'build.log').write_text(prior_log, encoding='utf-8')

    requeue = await AppBuildWorker(server=None)._run_job('org1', 'acme.brandy', 1)

    assert requeue is False
    assert rail.stamps[-1]['status'] == 'failed'
    saved = (home / 'build.log').read_text(encoding='utf-8')
    assert 'error TS2322: nope' in saved
    assert f'build interrupted after {app_build._MAX_ATTEMPTS} attempt(s)' in saved


@pytest.mark.asyncio
async def test_interrupted_build_at_max_attempts_preserves_existing_log_on_read_error(
    monkeypatch, build_store, toolchain
):
    """A transient store read failure at _MAX_ATTEMPTS preserves the stored build.log instead of clobbering it."""
    from ai.account.store import StorageError, Store

    rail = _FakeRail(
        _app_source_zip(),
        {'status': 'building', 'attempt': app_build._MAX_ATTEMPTS, 'phase': 'typecheck'},
    )
    rail.install(monkeypatch)
    await _seed_zip(rail.zip_bytes)
    home = build_store / 'orgs' / 'org1' / 'files' / '.deployments' / 'acme.brandy' / 'v000001-abcdef12'
    home.mkdir(parents=True, exist_ok=True)
    prior_log = '== typecheck ==\nsrc/App.tsx(1,1): error TS2322: keep me'
    (home / 'build.log').write_text(prior_log, encoding='utf-8')

    async def fail_open_read(_path):
        raise StorageError('transient S3 head_object failure')

    monkeypatch.setattr(Store.instance()._store, 'open_read', fail_open_read)

    requeue = await AppBuildWorker(server=None)._run_job('org1', 'acme.brandy', 1)

    assert requeue is False
    assert rail.stamps[-1]['status'] == 'failed'
    assert (home / 'build.log').read_text(encoding='utf-8') == prior_log


@pytest.mark.asyncio
async def test_interrupted_build_at_max_attempts_preserves_full_large_log(monkeypatch, build_store, toolchain):
    """Appending the interruption footer at _MAX_ATTEMPTS keeps the entire >256 KiB stored log intact."""
    rail = _FakeRail(
        _app_source_zip(),
        {'status': 'building', 'attempt': app_build._MAX_ATTEMPTS, 'phase': 'build'},
    )
    rail.install(monkeypatch)
    await _seed_zip(rail.zip_bytes)
    home = build_store / 'orgs' / 'org1' / 'files' / '.deployments' / 'acme.brandy' / 'v000001-abcdef12'
    home.mkdir(parents=True, exist_ok=True)
    large_log = 'BEGIN-DIAGNOSTIC-LINE\n' + ('a' * (300 * 1024)) + '\nEND-DIAGNOSTIC-LINE'
    (home / 'build.log').write_text(large_log, encoding='utf-8')

    requeue = await AppBuildWorker(server=None)._run_job('org1', 'acme.brandy', 1)

    assert requeue is False
    assert rail.stamps[-1]['status'] == 'failed'
    saved = (home / 'build.log').read_text(encoding='utf-8')
    assert saved.startswith('BEGIN-DIAGNOSTIC-LINE\n')
    assert 'END-DIAGNOSTIC-LINE' in saved
    assert f'build interrupted after {app_build._MAX_ATTEMPTS} attempt(s)' in saved
    assert len(saved.encode('utf-8')) > len(large_log.encode('utf-8'))


@pytest.mark.asyncio
async def test_attempt_cap_does_not_fail_live_build_owned_by_another_worker(monkeypatch, build_store, toolchain):
    """A booting worker must not stamp a live final-attempt build owned by another process as failed."""
    import socket

    now = time.time()
    # Case 1: same host, different live worker with fresh heartbeat.
    live_local_owner = {
        'host': socket.gethostname(),
        'pid': os.getpid(),
        'workerId': 'other-live-worker',
        'heartbeatAt': now,
    }
    rail = _FakeRail(
        _app_source_zip(),
        {'status': 'building', 'attempt': app_build._MAX_ATTEMPTS, 'phase': 'bundle', 'owner': live_local_owner},
    )
    rail.install(monkeypatch)
    await _seed_zip(rail.zip_bytes)
    fake = _FakeExec()
    monkeypatch.setattr(app_build, '_exec', fake)

    worker = AppBuildWorker(server=None)
    assert await worker._run_job('org1', 'acme.brandy', 1) is False
    assert rail.stamps == []
    assert fake.calls == []
    home = build_store / 'orgs' / 'org1' / 'files' / '.deployments' / 'acme.brandy' / 'v000001-abcdef12'
    assert not (home / 'build.log').exists()

    # Case 2: remote replica with fresh heartbeat is also fenced.
    rail.entry['metadata']['build']['owner'] = {
        'host': 'replica-pod-b',
        'pid': 1,
        'workerId': 'replica-worker-b',
        'heartbeatAt': now,
    }
    assert await worker._run_job('org1', 'acme.brandy', 1) is False
    assert rail.stamps == []
    assert fake.calls == []

    # Case 3: once the remote owner's lease expires, recovery fails the stalled final attempt.
    rail.entry['metadata']['build']['owner']['heartbeatAt'] = now - app_build._OWNER_LEASE_SECONDS - 10
    assert await worker._run_job('org1', 'acme.brandy', 1) is False
    assert rail.stamps[-1]['status'] == 'failed'
    assert 'owner' not in rail.stamps[-1]


@pytest.mark.asyncio
async def test_interruption_between_harvest_and_ok_stamp_on_final_attempt_recovers_as_ok(
    monkeypatch, build_store, toolchain
):
    """An interruption after harvest completes on the final attempt recovers as ok on reboot, not failed."""
    import asyncio

    rail = _FakeRail(_app_source_zip(), {'status': 'queued', 'attempt': app_build._MAX_ATTEMPTS - 1})
    rail.install(monkeypatch)
    await _seed_zip(rail.zip_bytes)
    fake = _FakeExec()
    monkeypatch.setattr(app_build, '_exec', fake)

    worker1 = AppBuildWorker(server=None)

    async def interrupt_write_log(content_root, log_parts, scrub_roots=None):
        raise asyncio.CancelledError

    monkeypatch.setattr(worker1, '_write_log', interrupt_write_log)
    with pytest.raises(asyncio.CancelledError):
        await worker1._run_job('org1', 'acme.brandy', 1)

    # Harvest finished and landed dist/remoteEntry.js, while the row remained 'building' at max attempts.
    assert rail.entry['metadata']['build']['status'] == 'building'
    assert rail.entry['metadata']['build']['attempt'] == app_build._MAX_ATTEMPTS
    assert rail.entry['metadata']['build']['phase'] == 'harvest'
    home = build_store / 'orgs' / 'org1' / 'files' / '.deployments' / 'acme.brandy' / 'v000001-abcdef12'
    assert (home / 'dist' / 'remoteEntry.js').is_file()

    # Simulate the previous process dying before the next server boots (expired owner lease).
    rail.entry['metadata']['build']['owner']['heartbeatAt'] = time.time() - app_build._OWNER_LEASE_SECONDS - 10

    calls_before = len(fake.calls)
    worker2 = AppBuildWorker(server=None)
    requeue = await worker2._run_job('org1', 'acme.brandy', 1)

    assert requeue is False
    assert len(fake.calls) == calls_before
    final = rail.stamps[-1]
    assert final['status'] == 'ok'
    assert final['attempt'] == app_build._MAX_ATTEMPTS
    assert final['phase'] == 'harvest'
    assert 'owner' not in final
    assert (home / 'dist' / 'remoteEntry.js').is_file()
    assert (home / '.harvest-complete.json').is_file()


def _harvested_tree(home, attempt: int, started_at: Any, files: Any = None) -> Dict[str, bytes]:
    """Lay out ``dist/`` and the completed-harvest marker one attempt's harvest leaves behind."""
    import hashlib

    files = dict(files or {'static/js/index.js': b'// chunk', 'remoteEntry.js': b'remote-entry'})
    for rel, data in files.items():
        (home / 'dist' / rel).parent.mkdir(parents=True, exist_ok=True)
        (home / 'dist' / rel).write_bytes(data)
    (home / '.harvest-complete.json').write_text(
        json.dumps(
            {
                'complete': True,
                'attempt': attempt,
                'startedAt': started_at,
                'files': len(files),
                'entry': 'remoteEntry.js',
                'entryBytes': len(files['remoteEntry.js']),
                'sha256': {rel: hashlib.sha256(data).hexdigest() for rel, data in files.items()},
            }
        ),
        encoding='utf-8',
    )
    return files


@pytest.mark.asyncio
async def test_partial_or_unmarked_remote_entry_is_not_adopted_as_ok(monkeypatch, build_store, toolchain):
    """A pre-upgrade or truncated remoteEntry.js without a matching .harvest-complete.json is never adopted as ok."""
    now = time.time()
    rail = _FakeRail(
        _app_source_zip(),
        {
            'status': 'building',
            'attempt': app_build._MAX_ATTEMPTS,
            'phase': 'harvest',
            'startedAt': now - app_build._OWNER_LEASE_SECONDS - 20,
            'owner': {
                'host': 'dead-pod',
                'pid': 1,
                'workerId': 'dead-worker',
                'heartbeatAt': now - app_build._OWNER_LEASE_SECONDS - 10,
            },
        },
    )
    rail.install(monkeypatch)
    await _seed_zip(rail.zip_bytes)

    home = build_store / 'orgs' / 'org1' / 'files' / '.deployments' / 'acme.brandy' / 'v000001-abcdef12'
    (home / 'dist').mkdir(parents=True, exist_ok=True)
    (home / 'dist' / 'remoteEntry.js').write_bytes(b'truncated-prefix')

    # 1. No .harvest-complete.json -> must NOT adopt as ok (exhausted attempt fails).
    worker = AppBuildWorker(server=None)
    assert await worker._run_job('org1', 'acme.brandy', 1) is False
    assert rail.stamps[-1]['status'] == 'failed'

    # 2. Marker exists but entryBytes does not match actual remoteEntry.js size -> must NOT adopt as ok.
    rail.entry['metadata']['build']['status'] = 'building'
    (home / '.harvest-complete.json').write_text(
        json.dumps({'complete': True, 'attempt': app_build._MAX_ATTEMPTS, 'entryBytes': 9999}),
        encoding='utf-8',
    )
    assert await worker._run_job('org1', 'acme.brandy', 1) is False
    assert rail.stamps[-1]['status'] == 'failed'

    # 3. A marker of this attempt, but a file it names no longer holds its bytes (an upload of an earlier
    #    owner landed over it) -> the mixed tree is not adopted
    rail.entry['metadata']['build'] = dict(rail.stamps[0], status='building', phase='harvest')
    started_at = rail.entry['metadata']['build']['startedAt']
    _harvested_tree(home, app_build._MAX_ATTEMPTS, started_at)
    (home / 'dist' / 'static' / 'js' / 'index.js').write_bytes(b'// an earlier attempt')
    assert await worker._has_harvested_artifact(_CONTENT_ROOT, app_build._MAX_ATTEMPTS, started_at) is False
    assert await worker._run_job('org1', 'acme.brandy', 1) is False
    assert rail.stamps[-1]['status'] == 'failed'

    # 4. The same tree whole, but its marker names another claim of the attempt -> not adopted either
    _harvested_tree(home, app_build._MAX_ATTEMPTS, started_at)
    assert await worker._has_harvested_artifact(_CONTENT_ROOT, app_build._MAX_ATTEMPTS, started_at) is True
    assert await worker._has_harvested_artifact(_CONTENT_ROOT, app_build._MAX_ATTEMPTS, started_at + 1) is False


class _FakeClock:
    """``time.time()`` as ``app_build`` reads it, moved only by the test.

    The lease rules (``_fence``, ``_persist_stamp``, ``_owner_is_live``) read nothing else, so a lease
    lapses exactly where a test moves the clock past it, and never because the machine was slow.
    """

    def __init__(self, monkeypatch, now: float = 1_000_000.0):
        self.now = now
        monkeypatch.setattr(app_build, 'time', SimpleNamespace(time=lambda: self.now))

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _recheck_sleeps_on_the_clock(monkeypatch, clock: _FakeClock) -> List[float]:
    """Make ``app_build``'s one ``asyncio.sleep`` (a recheck's delay) move ``clock`` instead of waiting.

    Returns the delays slept, in order.
    """
    slept: List[float] = []

    class _Asyncio:
        def __getattr__(self, name):
            return getattr(asyncio, name)

        async def sleep(self, delay, result=None):
            slept.append(delay)
            clock.advance(delay)
            await asyncio.sleep(0)
            return result

    monkeypatch.setattr(app_build, 'asyncio', _Asyncio())
    return slept


@pytest.mark.asyncio
async def test_skipped_live_owner_build_schedules_delayed_recheck_and_recovers(monkeypatch, build_store, toolchain):
    """A build skipped due to an expiring remote owner lease is automatically rechecked and recovered."""
    clock = _FakeClock(monkeypatch)
    slept = _recheck_sleeps_on_the_clock(monkeypatch, clock)
    rail = _FakeRail(
        _app_source_zip(),
        {
            'status': 'building',
            'attempt': app_build._MAX_ATTEMPTS,
            'phase': 'bundle',
            'startedAt': clock.now,
            'owner': {
                'host': 'dead-pod-a',
                'pid': 1,
                'workerId': 'dead-worker-a',
                'heartbeatAt': clock.now,
            },
        },
    )
    rail.install(monkeypatch)
    await _seed_zip(rail.zip_bytes)

    worker = AppBuildWorker(server=None)
    worker.start()
    try:
        worker.enqueue('org1', 'acme.brandy', 1)
        # The recheck's delay moves the clock past the owner's lease; no real second passes
        for _ in range(1000):
            if rail.stamps and rail.stamps[-1].get('status') == 'failed':
                break
            await asyncio.sleep(0.005)
        assert slept[:1] == [pytest.approx(app_build._OWNER_LEASE_SECONDS + 0.05)]
        assert rail.stamps and rail.stamps[-1]['status'] == 'failed'
    finally:
        await worker.shutdown()


@pytest.mark.asyncio
async def test_owner_heartbeat_refreshes_the_lease_during_a_long_phase(monkeypatch, build_store, toolchain):
    """A phase longer than a beat gets newer ``owner.heartbeatAt`` stamps while
    the row is ``building``, and no ``building`` stamp lands after the terminal
    one, even when a heartbeat write is still in flight as the build ends.
    """
    clock = _FakeClock(monkeypatch)
    monkeypatch.setattr(app_build, '_OWNER_HEARTBEAT_SECONDS', 0.01)
    rail = _FakeRail(_app_source_zip(), {'status': 'queued', 'attempt': 0})
    rail.install(monkeypatch)
    await _seed_zip(rail.zip_bytes)

    # A heartbeat write is slow to commit and, once sent, is not taken back
    # by cancelling its caller (shielded), as with a real database round trip.
    main_task = asyncio.current_task()
    beats = {'started': 0, 'in_flight': False}
    beat_started = asyncio.Event()
    commits: list = []

    async def deployments_set_build(org_id, project_id, version, build, expect=None):
        heartbeat = asyncio.current_task() is not main_task
        # Every write moves the clock, so each owner record made after it names a later beat
        clock.advance(1.0)

        async def commit():
            if heartbeat:
                beats['started'] += 1
                beats['in_flight'] = True
                beat_started.set()
                await asyncio.sleep(0.05)
                beats['in_flight'] = False
            rail.stamps.append(dict(build))
            rail.entry['metadata']['build'] = dict(build)

        landing = asyncio.ensure_future(commit())
        commits.append(landing)
        await asyncio.shield(landing)
        return dict(rail.entry)

    monkeypatch.setattr(account_singleton, 'deployments_set_build', deployments_set_build, raising=False)

    class _SlowBundle(_FakeExec):
        async def __call__(self, argv, cwd, timeout, on_line=None):
            if 'build' in argv:
                # Several beats long: it ends as the third beat it saw start is still in flight. The timeout
                # only turns a heartbeat that never fires into a failure instead of a hang
                first = beats['started']
                while beats['started'] - first < 3 or not beats['in_flight']:
                    beat_started.clear()
                    await asyncio.wait_for(beat_started.wait(), timeout=30)
            return await super().__call__(argv, cwd, timeout, on_line)

    monkeypatch.setattr(app_build, '_exec', _SlowBundle())

    worker = AppBuildWorker(server=None)
    assert await worker._run_job('org1', 'acme.brandy', 1) is False
    await asyncio.gather(*commits)  # a write still in flight lands now

    first_beat = rail.stamps[0]['owner']['heartbeatAt']
    bundle_beats = [
        s['owner']['heartbeatAt'] for s in rail.stamps if s['status'] == 'building' and s['phase'] == 'bundle'
    ]
    assert len(bundle_beats) >= 3
    assert bundle_beats == sorted(bundle_beats)
    assert bundle_beats[-1] > bundle_beats[0] > first_beat

    terminal = [i for i, s in enumerate(rail.stamps) if s['status'] in ('ok', 'failed', 'queued')]
    assert terminal == [len(rail.stamps) - 1]
    assert rail.stamps[-1]['status'] == 'ok'
    assert rail.entry['metadata']['build']['status'] == 'ok'


@pytest.mark.asyncio
async def test_heartbeat_in_flight_never_lands_after_a_newer_phase_stamp(monkeypatch, build_store, toolchain):
    """A beat copied during ``bundle`` whose write is slow commits before the ``harvest`` stamp, not after it.

    The store here does not serialize writes to the row (a phase stamp commits at once, a beat
    slowly), so only the job's stamp lock keeps the row from reading ``bundle`` while the harvest runs,
    which would make a crash there skip the ``.harvest-complete.json`` adoption.
    """
    monkeypatch.setattr(app_build, '_OWNER_HEARTBEAT_SECONDS', 0.01)
    rail = _FakeRail(_app_source_zip(), {'status': 'queued', 'attempt': 0})
    rail.install(monkeypatch)
    await _seed_zip(rail.zip_bytes)

    main_task = asyncio.current_task()
    beats = {'in_flight': False}
    beat_in_flight = asyncio.Event()
    commits: list = []
    rows_seen_in_harvest: list = []

    async def deployments_set_build(org_id, project_id, version, build, expect=None):
        heartbeat = asyncio.current_task() is not main_task

        async def commit():
            if heartbeat:
                beats['in_flight'] = True
                beat_in_flight.set()
                await asyncio.sleep(0.05)
                beats['in_flight'] = False
            rail.stamps.append(dict(build))
            rail.entry['metadata']['build'] = dict(build)

        landing = asyncio.ensure_future(commit())
        commits.append(landing)
        await asyncio.shield(landing)
        return dict(rail.entry)

    monkeypatch.setattr(account_singleton, 'deployments_set_build', deployments_set_build, raising=False)

    class _BundleEndsMidBeat(_FakeExec):
        async def __call__(self, argv, cwd, timeout, on_line=None):
            if 'build' in argv:
                # The bundle ends while a beat that copied phase 'bundle' is still committing. The timeout
                # only turns a heartbeat that never fires into a failure instead of a hang
                while not beats['in_flight']:
                    beat_in_flight.clear()
                    await asyncio.wait_for(beat_in_flight.wait(), timeout=30)
            return await super().__call__(argv, cwd, timeout, on_line)

    monkeypatch.setattr(app_build, '_exec', _BundleEndsMidBeat())

    # The row as the harvest reads it once its stamp is made and every write sent before it has landed
    worker = AppBuildWorker(server=None)
    real_set_phase = app_build._BuildFeed.set_phase

    async def set_phase(feed, phase):
        await real_set_phase(feed, phase)
        if phase == 'harvest':
            await asyncio.gather(*list(commits))
            rows_seen_in_harvest.append(dict(rail.entry['metadata']['build']))

    monkeypatch.setattr(app_build._BuildFeed, 'set_phase', set_phase)
    assert await worker._run_job('org1', 'acme.brandy', 1) is False

    phases = [s['phase'] for s in rail.stamps]
    first_harvest = phases.index('harvest')
    assert 'bundle' in phases[:first_harvest]
    assert set(phases[first_harvest:]) == {'harvest'}, phases
    assert [row['phase'] for row in rows_seen_in_harvest] == ['harvest']
    assert rail.stamps[-1]['status'] == 'ok'


@pytest.mark.asyncio
async def test_harvest_probe_store_error_rechecks_instead_of_failing_a_harvested_build(
    monkeypatch, build_store, toolchain
):
    """A store error reading the harvest marker leaves the row ``building`` and schedules a recheck.

    The build was harvested on the final attempt. Taking the read error for a missing marker would
    stamp it ``failed``, and the terminal status would stop every later recovery.
    """
    now = time.time()
    rail = _FakeRail(
        _app_source_zip(),
        {
            'status': 'building',
            'attempt': app_build._MAX_ATTEMPTS,
            'phase': 'harvest',
            'startedAt': now - app_build._OWNER_LEASE_SECONDS - 20,
            'owner': {
                'host': 'dead-pod',
                'pid': 1,
                'workerId': 'dead-worker',
                'heartbeatAt': now - app_build._OWNER_LEASE_SECONDS - 10,
            },
        },
    )
    rail.install(monkeypatch)
    await _seed_zip(rail.zip_bytes)

    home = build_store / 'orgs' / 'org1' / 'files' / '.deployments' / 'acme.brandy' / 'v000001-abcdef12'
    (home / 'dist').mkdir(parents=True, exist_ok=True)
    _harvested_tree(home, app_build._MAX_ATTEMPTS, rail.entry['metadata']['build']['startedAt'])

    store = Store.instance()._store
    real_read_file = store.read_file
    failures = {'left': 1}

    async def read_file_failing_once(path, *args, **kwargs):
        if path.endswith('.harvest-complete.json') and failures['left']:
            failures['left'] -= 1
            raise RuntimeError('transient store outage')
        return await real_read_file(path, *args, **kwargs)

    monkeypatch.setattr(store, 'read_file', read_file_failing_once)

    worker = AppBuildWorker(server=None)
    key = ('org1', 'acme.brandy', 1)
    assert await worker._run_job(*key) is False
    assert rail.stamps == []
    assert rail.entry['metadata']['build']['status'] == 'building'
    assert rail.entry['metadata']['build']['attempt'] == app_build._MAX_ATTEMPTS
    assert key in worker._deferred_rechecks

    # The recheck reads the marker and adopts the harvested build
    assert await worker._run_job(*key) is False
    assert [s['status'] for s in rail.stamps] == ['ok']
    assert rail.stamps[-1]['attempt'] == app_build._MAX_ATTEMPTS


@pytest.mark.asyncio
async def test_worker_that_lost_the_store_past_its_lease_stops_and_never_writes_over_the_new_owner(
    monkeypatch, build_store, toolchain
):
    """A worker whose writes stop landing for most of a lease stops its job and writes nothing more.

    Another worker reclaims the row once the lease expires and stamps it ``ok``. When the first
    worker's store comes back, no heartbeat, phase or outcome stamp of the stale job lands over it.
    """
    clock = _FakeClock(monkeypatch)
    monkeypatch.setattr(app_build, '_OWNER_HEARTBEAT_SECONDS', 0.01)
    rail = _FakeRail(_app_source_zip(), {'status': 'queued', 'attempt': 0})
    rail.install(monkeypatch)
    await _seed_zip(rail.zip_bytes)

    link = {'down': False}
    beat_lost = asyncio.Event()

    async def deployments_set_build(org_id, project_id, version, build, expect=None):
        if link['down']:
            beat_lost.set()
            raise RuntimeError('store unreachable')
        rail.stamps.append(dict(build))
        rail.entry['metadata']['build'] = dict(build)
        return dict(rail.entry)

    monkeypatch.setattr(account_singleton, 'deployments_set_build', deployments_set_build, raising=False)

    bundle = {'started': asyncio.Event(), 'finished': False}

    class _LongBundle(_FakeExec):
        async def __call__(self, argv, cwd, timeout, on_line=None):
            if 'build' in argv:
                bundle['started'].set()
                await asyncio.Event().wait()  # ends only when the job is stopped
                bundle['finished'] = True
            return await super().__call__(argv, cwd, timeout, on_line)

    monkeypatch.setattr(app_build, '_exec', _LongBundle())

    worker = AppBuildWorker(server=None)
    job = asyncio.create_task(worker._run_job('org1', 'acme.brandy', 1))
    await asyncio.wait_for(bundle['started'].wait(), timeout=30)

    # The worker loses the store: a beat does not land, and the outage lasts a whole lease. Another worker
    # then reclaims the row and finishes it, and the store comes back
    link['down'] = True
    await asyncio.wait_for(beat_lost.wait(), timeout=30)
    clock.advance(app_build._OWNER_LEASE_SECONDS)
    new_owner = {'status': 'ok', 'attempt': 2, 'phase': 'harvest', 'endedAt': clock.now}
    rail.entry['metadata']['build'] = dict(new_owner)
    stamps_before = len(rail.stamps)
    link['down'] = False

    await asyncio.wait({job}, timeout=30)
    await asyncio.sleep(0.1)  # several beats' time: one the job still had would land now

    assert rail.stamps[stamps_before:] == []
    assert rail.entry['metadata']['build'] == new_owner
    assert bundle['finished'] is False
    assert job.done() and (job.cancelled() or job.exception() is not None)
    home = build_store / 'orgs' / 'org1' / 'files' / '.deployments' / 'acme.brandy' / 'v000001-abcdef12'
    assert not (home / 'build.log').exists()


@pytest.mark.asyncio
async def test_heartbeat_that_lands_after_the_lease_lapsed_stops_the_job(monkeypatch, build_store, toolchain):
    """A beat that passed the fence but whose write lands a lease or more after the last renewal ends the job.

    Another worker may have reclaimed the row by then, so the late write must not renew the lease: the
    job stops, and no later heartbeat, phase or outcome stamp of it lands.
    """
    clock = _FakeClock(monkeypatch)
    monkeypatch.setattr(app_build, '_OWNER_HEARTBEAT_SECONDS', 0.01)
    rail = _FakeRail(_app_source_zip(), {'status': 'queued', 'attempt': 0})
    rail.install(monkeypatch)
    await _seed_zip(rail.zip_bytes)

    main_task = asyncio.current_task()
    hold = {'armed': False, 'lost': 0, 'landed_at': None}
    half_lease = app_build._OWNER_LEASE_SECONDS / 2

    async def deployments_set_build(org_id, project_id, version, build, expect=None):
        if hold['armed'] and asyncio.current_task() is not main_task:
            if hold['lost'] == 0:
                # The store is out for half a lease: this beat does not land
                hold['lost'] += 1
                clock.advance(half_lease)
                raise RuntimeError('store unreachable')
            # The next beat passed the fence with half a lease to spare, but its write is slow (lock
            # waits, retries) and commits after the lease from the last landed beat ran out
            hold['armed'] = False
            clock.advance(half_lease + 1)
            rail.stamps.append(dict(build))
            rail.entry['metadata']['build'] = dict(build)
            hold['landed_at'] = len(rail.stamps)
            return dict(rail.entry)
        rail.stamps.append(dict(build))
        rail.entry['metadata']['build'] = dict(build)
        return dict(rail.entry)

    monkeypatch.setattr(account_singleton, 'deployments_set_build', deployments_set_build, raising=False)

    bundle = {'started': asyncio.Event(), 'finished': False}

    class _LongBundle(_FakeExec):
        async def __call__(self, argv, cwd, timeout, on_line=None):
            if 'build' in argv:
                bundle['started'].set()
                await asyncio.Event().wait()  # ends only when the job is stopped
                bundle['finished'] = True
            return await super().__call__(argv, cwd, timeout, on_line)

    monkeypatch.setattr(app_build, '_exec', _LongBundle())

    worker = AppBuildWorker(server=None)
    job = asyncio.create_task(worker._run_job('org1', 'acme.brandy', 1))
    await asyncio.wait_for(bundle['started'].wait(), timeout=30)
    hold['armed'] = True

    await asyncio.wait({job}, timeout=30)
    await asyncio.sleep(0.1)  # several beats' time: one the job still had would land now

    assert hold['landed_at'] is not None
    assert len(rail.stamps) == hold['landed_at']  # nothing of the old job landed after the late write
    assert bundle['finished'] is False
    assert job.done() and (job.cancelled() or job.exception() is not None)
    assert worker._leases == {}


@pytest.mark.asyncio
async def test_claim_write_that_fails_builds_nothing_and_rechecks(monkeypatch, build_store, toolchain):
    """A claim stamp that raised builds nothing: the job looks again a beat later and then builds attempt 1."""
    rail = _FakeRail(_app_source_zip(), {'status': 'queued', 'attempt': 0})
    rail.install(monkeypatch)
    await _seed_zip(rail.zip_bytes)
    fake = _FakeExec()
    monkeypatch.setattr(app_build, '_exec', fake)

    fail = {'claim': True}

    async def deployments_set_build(org_id, project_id, version, build, expect=None):
        if fail['claim'] and build.get('status') == 'building':
            fail['claim'] = False
            raise RuntimeError('store unreachable')
        rail.stamps.append(dict(build))
        rail.entry['metadata']['build'] = dict(build)
        return dict(rail.entry)

    monkeypatch.setattr(account_singleton, 'deployments_set_build', deployments_set_build, raising=False)

    worker = AppBuildWorker(server=None)
    key = ('org1', 'acme.brandy', 1)
    assert await worker._run_job(*key) is False
    assert fake.calls == []
    assert rail.stamps == []
    assert key in worker._deferred_rechecks
    assert worker._leases == {}

    worker._deferred_rechecks.clear()
    assert await worker._run_job(*key) is False
    assert fake.calls
    assert rail.stamps[0]['status'] == 'building' and rail.stamps[0]['attempt'] == 1
    assert rail.stamps[-1]['status'] == 'ok' and rail.stamps[-1]['attempt'] == 1


@pytest.mark.asyncio
async def test_claim_the_store_kept_despite_an_error_is_built_not_failed_as_interrupted(
    monkeypatch, build_store, toolchain
):
    """A claim write that raised after the store kept it is built as that attempt on the recheck.

    The row then reads ``building`` at the last attempt with this worker's owner record, but that attempt
    never ran: it must not be stamped ``failed`` as an interrupted build. Nor is its harvest marker probed: a
    store error on that read would defer the recheck and drop the claim, and the look after it would fail
    the build as interrupted.
    """
    rail = _FakeRail(_app_source_zip(), {'status': 'queued', 'attempt': app_build._MAX_ATTEMPTS - 1})
    rail.install(monkeypatch)
    await _seed_zip(rail.zip_bytes)
    fake = _FakeExec()
    monkeypatch.setattr(app_build, '_exec', fake)

    lost_answer = {'claim': True}

    async def deployments_set_build(org_id, project_id, version, build, expect=None):
        rail.stamps.append(dict(build))
        rail.entry['metadata']['build'] = dict(build)
        if lost_answer['claim'] and build.get('status') == 'building':
            lost_answer['claim'] = False
            raise RuntimeError('connection dropped before the answer')
        return dict(rail.entry)

    monkeypatch.setattr(account_singleton, 'deployments_set_build', deployments_set_build, raising=False)

    store = Store.instance()._store
    real_read_file = store.read_file
    marker_reads = {'count': 0}

    async def read_file_marker_fails_once(path, *args, **kwargs):
        if path.endswith('.harvest-complete.json'):
            marker_reads['count'] += 1
            if marker_reads['count'] == 1:
                raise RuntimeError('transient store outage')
        return await real_read_file(path, *args, **kwargs)

    monkeypatch.setattr(store, 'read_file', read_file_marker_fails_once)

    worker = AppBuildWorker(server=None)
    key = ('org1', 'acme.brandy', 1)
    assert await worker._run_job(*key) is False
    assert fake.calls == []
    assert rail.entry['metadata']['build']['status'] == 'building'
    assert key in worker._deferred_rechecks

    # The second look would meet the failing marker read; a third look follows if it deferred
    for _ in range(2):
        worker._deferred_rechecks.clear()
        assert await worker._run_job(*key) is False
        if key not in worker._deferred_rechecks:
            break
    assert fake.calls
    final = rail.stamps[-1]
    assert final['status'] == 'ok'
    assert final['attempt'] == app_build._MAX_ATTEMPTS
    assert worker._unconfirmed_claims == {}
    assert marker_reads['count'] == 0


def _reaped_pid() -> int:
    """The pid of a child that has already exited and been reaped."""
    import subprocess
    import sys

    child = subprocess.Popen([sys.executable, '-c', 'pass'])
    child.wait()
    return child.pid


@pytest.mark.asyncio
async def test_same_host_owner_with_a_dead_pid_is_taken_over(monkeypatch, build_store, toolchain):
    """A fresh heartbeat from a same-host owner whose process is gone does not fence the row."""
    import socket

    dead_pid = _reaped_pid()
    assert app_build._process_is_alive(dead_pid) is False
    rail = _FakeRail(
        _app_source_zip(),
        {
            'status': 'building',
            'attempt': app_build._MAX_ATTEMPTS,
            'phase': 'bundle',
            'owner': {'host': socket.gethostname(), 'pid': dead_pid, 'workerId': 'dead', 'heartbeatAt': time.time()},
        },
    )
    rail.install(monkeypatch)
    await _seed_zip(rail.zip_bytes)

    worker = AppBuildWorker(server=None)
    assert worker._owner_is_live(rail.entry['metadata']['build']) is False
    assert await worker._run_job('org1', 'acme.brandy', 1) is False
    assert rail.stamps[-1]['status'] == 'failed'
    assert 'owner' not in rail.stamps[-1]


@pytest.mark.asyncio
async def test_same_host_owner_whose_pid_was_reused_is_taken_over(monkeypatch, build_store, toolchain):
    """A running same-host pid whose start time differs from ``processStartedAt`` is a reused pid, not the owner."""
    import socket
    import subprocess
    import sys

    import psutil

    child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])
    try:
        started = psutil.Process(child.pid).create_time()
        owner = {'host': socket.gethostname(), 'pid': child.pid, 'workerId': 'other', 'heartbeatAt': time.time()}
        worker = AppBuildWorker(server=None)

        # Control: the same pid with its real start time is a live owner.
        live = {'status': 'building', 'owner': dict(owner, processStartedAt=started)}
        assert worker._owner_is_live(live) is True

        rail = _FakeRail(
            _app_source_zip(),
            {
                'status': 'building',
                'attempt': app_build._MAX_ATTEMPTS,
                'phase': 'bundle',
                'owner': dict(owner, processStartedAt=started - 3600),
            },
        )
        rail.install(monkeypatch)
        await _seed_zip(rail.zip_bytes)
        assert worker._owner_is_live(rail.entry['metadata']['build']) is False
        assert await worker._run_job('org1', 'acme.brandy', 1) is False
        assert rail.stamps[-1]['status'] == 'failed'
    finally:
        child.kill()
        child.wait()


def test_owner_in_this_pid_from_an_earlier_process_start_is_not_live():
    """Our own pid with another ``processStartedAt`` is an earlier incarnation, not a live owner."""
    import socket

    worker = AppBuildWorker(server=None)
    assert worker._process_started_at is not None
    owner = {'host': socket.gethostname(), 'pid': os.getpid(), 'workerId': 'other', 'heartbeatAt': time.time()}
    assert worker._owner_is_live(
        {'status': 'building', 'owner': dict(owner, processStartedAt=worker._process_started_at)}
    )
    stale = dict(owner, processStartedAt=worker._process_started_at - 3600)
    assert worker._owner_is_live({'status': 'building', 'owner': stale}) is False


# =============================================================================
# EVERY END OF A JOB IS LOOKED AT AGAIN, UNLESS IT SETTLED THE ROW
# =============================================================================


def _recorded_rechecks(worker, monkeypatch) -> List[Any]:
    """Every ``_schedule_recheck`` the worker makes, as ``(key, delay)``, none of them run."""
    calls: List[Any] = []
    monkeypatch.setattr(worker, '_schedule_recheck', lambda key, delay: calls.append((key, delay)))
    return calls


async def _guarded(worker, key) -> None:
    """Run one job as the loop does: under the semaphore, through ``_run_guard``."""
    await worker._sem.acquire()
    worker._pending.add(key)
    await worker._run_guard(key)


def _failing_stamps(monkeypatch, status: str) -> None:
    """Make every stamp of ``status`` raise in the store, the others landing as before."""
    landed = account_singleton.deployments_set_build

    async def deployments_set_build(org_id, project_id, version, build, expect=None):
        if build.get('status') == status:
            raise RuntimeError('store unreachable')
        return await landed(org_id, project_id, version, build, expect=expect)

    monkeypatch.setattr(account_singleton, 'deployments_set_build', deployments_set_build, raising=False)


def _stale_final_attempt() -> Dict[str, Any]:
    """A row a dead worker left ``building`` on the last attempt, its lease long run out."""
    old = time.time() - app_build._OWNER_LEASE_SECONDS - 20
    return {
        'status': 'building',
        'attempt': app_build._MAX_ATTEMPTS,
        'phase': 'bundle',
        'startedAt': old,
        'owner': {'host': 'dead-pod', 'pid': 1, 'workerId': 'dead-worker', 'heartbeatAt': old},
    }


@pytest.mark.asyncio
@pytest.mark.parametrize('end', ['registry_read', 'adoption_ok', 'attempt_cap_failed', 'outcome_ok', 'refused'])
async def test_a_job_that_leaves_the_row_unsettled_looks_at_it_again_a_lease_later(
    monkeypatch, build_store, toolchain, end
):
    """Each end of a job that neither requeues nor lands ``ok``/``failed`` schedules a look a lease later.

    A failed registry read, an adoption or attempt-cap verdict whose stamp did not land, an outcome stamp
    that did not land, and a write the store refused because another worker took the row.
    """
    import asyncio

    started = _stale_final_attempt() if end in ('adoption_ok', 'attempt_cap_failed') else None
    rail = _FakeRail(_app_source_zip(), started or {'status': 'queued', 'attempt': 0})
    rail.install(monkeypatch)
    await _seed_zip(rail.zip_bytes)
    home = build_store / 'orgs' / 'org1' / 'files' / '.deployments' / 'acme.brandy' / 'v000001-abcdef12'
    taken: Dict[str, Any] = {}

    class _Bundle(_FakeExec):
        async def __call__(self, argv, cwd, timeout, on_line=None):
            if 'build' in argv and end == 'refused':
                # Another worker takes the row while the bundle runs
                now = time.time()
                taken.update(
                    {
                        'status': 'building',
                        'attempt': 2,
                        'phase': 'materialize',
                        'startedAt': now,
                        'owner': {'host': 'pod-b', 'pid': 1, 'workerId': 'worker-b', 'heartbeatAt': now},
                    }
                )
                rail.entry['metadata']['build'] = dict(taken)
            await asyncio.sleep(0)
            return await super().__call__(argv, cwd, timeout, on_line)

    monkeypatch.setattr(app_build, '_exec', _Bundle())
    if end == 'registry_read':

        async def deployments_versions(org_id, project_id):
            raise RuntimeError('registry unreachable')

        monkeypatch.setattr(account_singleton, 'deployments_versions', deployments_versions, raising=False)
    elif end == 'adoption_ok':
        _harvested_tree(home, app_build._MAX_ATTEMPTS, started['startedAt'])
        _failing_stamps(monkeypatch, 'ok')
    elif end == 'attempt_cap_failed':
        _failing_stamps(monkeypatch, 'failed')
    elif end == 'outcome_ok':
        _failing_stamps(monkeypatch, 'ok')

    worker = AppBuildWorker(server=None)
    rechecks = _recorded_rechecks(worker, monkeypatch)
    key = ('org1', 'acme.brandy', 1)
    await _guarded(worker, key)

    assert rechecks == [(key, float(app_build._OWNER_LEASE_SECONDS))]
    assert rail.entry['metadata']['build'].get('status') not in ('ok', 'failed')
    assert worker._pending == set() and worker._settled == set()
    if end == 'refused':
        # The job stopped at its next write: the row is the new owner's, and nothing of the old job landed
        # after it (no harvest, no build.log)
        assert rail.entry['metadata']['build'] == taken
        assert rail.refused and rail.refused[0]['phase'] == 'harvest'
        assert not (home / 'dist').exists()
        assert not (home / 'build.log').exists()
        assert worker._revoked == set() and worker._leases == {}


@pytest.mark.asyncio
@pytest.mark.parametrize('row', [{'status': 'queued', 'attempt': 0}, {'status': 'ok', 'attempt': 1}])
async def test_a_job_that_settles_the_row_looks_at_nothing_again(monkeypatch, build_store, toolchain, row):
    """A landed ``ok`` (or a row already finished) leaves nothing to look at again."""
    rail = _FakeRail(_app_source_zip(), row)
    rail.install(monkeypatch)
    await _seed_zip(rail.zip_bytes)
    monkeypatch.setattr(app_build, '_exec', _FakeExec())

    worker = AppBuildWorker(server=None)
    rechecks = _recorded_rechecks(worker, monkeypatch)
    await _guarded(worker, ('org1', 'acme.brandy', 1))

    assert rechecks == []
    assert rail.entry['metadata']['build']['status'] == 'ok'


@pytest.mark.asyncio
async def test_a_job_cancelled_on_a_lost_lease_still_looks_again(monkeypatch, build_store, toolchain):
    """The heartbeat cancels a job whose lease lapsed: the cancel runs through ``_run_guard``'s ``finally``, so the
    look a lease later is still scheduled and the row, left ``building``, is not stranded.
    """
    import asyncio

    rail = _FakeRail(_app_source_zip(), {'status': 'queued', 'attempt': 0})
    rail.install(monkeypatch)
    await _seed_zip(rail.zip_bytes)
    bundle = asyncio.Event()

    class _LongBundle(_FakeExec):
        async def __call__(self, argv, cwd, timeout, on_line=None):
            if 'build' in argv:
                bundle.set()
                await asyncio.Event().wait()
            return await super().__call__(argv, cwd, timeout, on_line)

    monkeypatch.setattr(app_build, '_exec', _LongBundle())

    worker = AppBuildWorker(server=None)
    rechecks = _recorded_rechecks(worker, monkeypatch)
    key = ('org1', 'acme.brandy', 1)
    job = asyncio.create_task(_guarded(worker, key))
    await asyncio.wait_for(bundle.wait(), 5)
    job.cancel()  # what _heartbeat_loop does on _OwnershipLost
    await asyncio.wait({job}, timeout=5)

    assert job.cancelled()
    assert rechecks == [(key, float(app_build._OWNER_LEASE_SECONDS))]
    assert rail.entry['metadata']['build']['status'] == 'building'


# =============================================================================
# THE STORE CHECKS THE OWNER IN THE WRITE
# =============================================================================


@pytest.mark.asyncio
async def test_a_claim_from_a_queued_read_another_worker_already_claimed_builds_nothing(
    monkeypatch, build_store, toolchain
):
    """Two workers read the row ``queued``; the other's claim landed first, so this one's is refused and it stops."""
    rail = _FakeRail(_app_source_zip(), {'status': 'queued', 'attempt': 0})
    rail.install(monkeypatch)
    await _seed_zip(rail.zip_bytes)
    fake = _FakeExec()
    monkeypatch.setattr(app_build, '_exec', fake)
    queued = [json.loads(json.dumps(rail.entry))]

    async def deployments_versions(org_id, project_id):
        return queued  # the row as this worker read it, before the other worker's claim

    monkeypatch.setattr(account_singleton, 'deployments_versions', deployments_versions, raising=False)
    now = time.time()
    other = {
        'status': 'building',
        'attempt': 1,
        'phase': 'materialize',
        'startedAt': now,
        'owner': {'host': 'pod-b', 'pid': 1, 'workerId': 'worker-b', 'heartbeatAt': now},
    }
    rail.entry['metadata']['build'] = dict(other)

    worker = AppBuildWorker(server=None)
    with pytest.raises(app_build._OwnershipLost):
        await worker._run_job('org1', 'acme.brandy', 1)
    assert [s['status'] for s in rail.refused] == ['building']
    assert rail.entry['metadata']['build'] == other
    assert fake.calls == []
    assert worker._unconfirmed_claims == {} and worker._leases == {}


# =============================================================================
# THE HARVEST WRITES ONLY UNDER THE LEASE
# =============================================================================


@pytest.mark.asyncio
async def test_the_harvest_stops_uploading_once_the_lease_lapses(monkeypatch, build_store, toolchain):
    """A lease that lapses mid-harvest stops the next upload and the marker: the job ends on ``_OwnershipLost``."""
    rail = _FakeRail(_app_source_zip(), {'status': 'queued', 'attempt': 0})
    rail.install(monkeypatch)
    await _seed_zip(rail.zip_bytes)
    monkeypatch.setattr(app_build, '_exec', _FakeExec())

    worker = AppBuildWorker(server=None)
    key = ('org1', 'acme.brandy', 1)
    store = Store.instance()._store
    real_write_bytes = store.write_bytes
    uploads: List[str] = []

    async def write_bytes(path, data):
        await real_write_bytes(path, data)
        if '/dist/' in path or path.endswith('.harvest-complete.json'):
            uploads.append(path.rsplit('/v000001-abcdef12/', 1)[1])
            # The first upload outlasts what is left of the lease
            worker._leases[key] = time.time() - app_build._OWNER_LEASE_SECONDS

    monkeypatch.setattr(store, 'write_bytes', write_bytes)

    with pytest.raises(app_build._OwnershipLost):
        await worker._run_job(*key)
    assert len(uploads) == 1 and uploads[0].startswith('dist/')
    home = build_store / 'orgs' / 'org1' / 'files' / '.deployments' / 'acme.brandy' / 'v000001-abcdef12'
    assert not (home / '.harvest-complete.json').exists()
    assert rail.entry['metadata']['build']['status'] == 'building'


@pytest.mark.asyncio
async def test_a_lease_that_lapses_on_the_last_upload_writes_no_marker(monkeypatch, build_store, toolchain):
    """The lease lapses on the upload of ``remoteEntry.js``, which goes last: the marker fence alone stops the job.

    No upload follows to trip its own fence, so without the fence in front of ``.harvest-complete.json``
    the marker would land after another worker may have taken the row.
    """
    rail = _FakeRail(_app_source_zip(), {'status': 'queued', 'attempt': 0})
    rail.install(monkeypatch)
    await _seed_zip(rail.zip_bytes)
    monkeypatch.setattr(app_build, '_exec', _FakeExec())

    worker = AppBuildWorker(server=None)
    key = ('org1', 'acme.brandy', 1)
    store = Store.instance()._store
    real_write_bytes = store.write_bytes
    uploads: List[str] = []

    async def write_bytes(path, data):
        await real_write_bytes(path, data)
        if '/dist/' in path or path.endswith('.harvest-complete.json'):
            uploads.append(path.rsplit('/v000001-abcdef12/', 1)[1])
            if path.endswith('/dist/remoteEntry.js'):
                # The last upload outlasts what is left of the lease
                worker._leases[key] = time.time() - app_build._OWNER_LEASE_SECONDS

    monkeypatch.setattr(store, 'write_bytes', write_bytes)

    with pytest.raises(app_build._OwnershipLost):
        await worker._run_job(*key)
    assert uploads and uploads[-1] == 'dist/remoteEntry.js'
    assert all(upload.startswith('dist/') for upload in uploads)
    home = build_store / 'orgs' / 'org1' / 'files' / '.deployments' / 'acme.brandy' / 'v000001-abcdef12'
    assert not (home / '.harvest-complete.json').exists()
    assert rail.entry['metadata']['build']['status'] == 'building'


@pytest.mark.asyncio
async def test_a_lease_that_lapses_after_the_cap_path_reads_the_log_writes_no_footer(
    monkeypatch, build_store, toolchain
):
    """The attempt-cap path took the row, then its lease lapsed while it read ``build.log``: the footer fence stops it.

    ``build.log`` keeps what it held, and the only stamp is the ``building`` take: no footer and no
    ``failed`` stamp land after another worker may have taken the row.
    """
    rail = _FakeRail(_app_source_zip(), _stale_final_attempt())
    rail.install(monkeypatch)
    await _seed_zip(rail.zip_bytes)
    monkeypatch.setattr(app_build, '_exec', _FakeExec())
    home = build_store / 'orgs' / 'org1' / 'files' / '.deployments' / 'acme.brandy' / 'v000001-abcdef12'
    (home / 'build.log').write_text('saved diagnostics', encoding='utf-8')

    worker = AppBuildWorker(server=None)
    key = ('org1', 'acme.brandy', 1)
    real_read_log = worker._read_log

    async def read_log(content_root):
        text = await real_read_log(content_root)
        # The read outlasts what is left of the lease
        worker._leases[key] = time.time() - app_build._OWNER_LEASE_SECONDS
        return text

    monkeypatch.setattr(worker, '_read_log', read_log)

    with pytest.raises(app_build._OwnershipLost):
        await worker._run_job(*key)
    assert (home / 'build.log').read_text(encoding='utf-8') == 'saved diagnostics'
    assert [stamp['status'] for stamp in rail.stamps] == ['building']


# =============================================================================
# RECOVERY PROBES THE MARKER WHATEVER PHASE THE ROW NAMES
# =============================================================================


@pytest.mark.asyncio
async def test_a_final_attempt_whose_harvest_stamp_raised_recovers_as_ok(monkeypatch, build_store, toolchain):
    """The ``harvest`` stamp raised, the harvest and its marker completed, and the job stopped before another
    write: the row still says ``bundle``. Recovery finds the marker of that attempt and stamps ``ok``, not ``failed``.
    """
    import asyncio

    rail = _FakeRail(_app_source_zip(), {'status': 'queued', 'attempt': app_build._MAX_ATTEMPTS - 1})
    rail.install(monkeypatch)
    await _seed_zip(rail.zip_bytes)
    fake = _FakeExec()
    monkeypatch.setattr(app_build, '_exec', fake)
    landed = account_singleton.deployments_set_build

    async def deployments_set_build(org_id, project_id, version, build, expect=None):
        if build.get('status') == 'building' and build.get('phase') == 'harvest':
            raise RuntimeError('store unreachable')
        return await landed(org_id, project_id, version, build, expect=expect)

    monkeypatch.setattr(account_singleton, 'deployments_set_build', deployments_set_build, raising=False)

    worker1 = AppBuildWorker(server=None)

    async def interrupt_write_log(content_root, log_parts, scrub_roots=None):
        raise asyncio.CancelledError

    monkeypatch.setattr(worker1, '_write_log', interrupt_write_log)
    with pytest.raises(asyncio.CancelledError):
        await worker1._run_job('org1', 'acme.brandy', 1)

    row = rail.entry['metadata']['build']
    assert (row['status'], row['phase'], row['attempt']) == ('building', 'bundle', app_build._MAX_ATTEMPTS)
    home = build_store / 'orgs' / 'org1' / 'files' / '.deployments' / 'acme.brandy' / 'v000001-abcdef12'
    assert (home / '.harvest-complete.json').is_file()

    row['owner']['heartbeatAt'] = time.time() - app_build._OWNER_LEASE_SECONDS - 10
    calls_before = len(fake.calls)
    assert await AppBuildWorker(server=None)._run_job('org1', 'acme.brandy', 1) is False
    assert len(fake.calls) == calls_before
    assert rail.stamps[-1]['status'] == 'ok'
    assert rail.stamps[-1]['attempt'] == app_build._MAX_ATTEMPTS


@pytest.mark.asyncio
async def test_a_beat_in_flight_renews_the_lease_from_the_owner_it_sent(monkeypatch, build_store, toolchain):
    """A phase stamp replaces ``build['owner']`` while a beat's write is in flight, and its own write then raises.

    The lease renews from the heartbeat the store got (the beat's), never from the phase stamp's, which
    never landed: a lease counted from that newer time would let ``_fence`` pass uploads after another
    worker may take the row.
    """
    clock = _FakeClock(monkeypatch)
    monkeypatch.setattr(app_build, '_OWNER_HEARTBEAT_SECONDS', 0.01)
    worker = AppBuildWorker(server=None)
    key = ('org1', 'acme.brandy', 1)
    started = clock.now
    build: Dict[str, Any] = {
        'status': 'building',
        'attempt': 1,
        'queuedAt': started,
        'startedAt': started,
        'phase': 'install',
        'owner': worker._owner_record(started),
    }
    rail = _FakeRail(_app_source_zip(), build)
    rail.install(monkeypatch)
    landed = account_singleton.deployments_set_build
    worker._leases[key] = started

    beat_sent: List[float] = []
    beat_in_flight = asyncio.Event()
    release_beat = asyncio.Event()

    async def deployments_set_build(org_id, project_id, version, sent, expect=None):
        if sent['phase'] == 'install':
            # The beat: copied during 'install', its write slow
            beat_sent.append(sent['owner']['heartbeatAt'])
            beat_in_flight.set()
            await release_beat.wait()
            return await landed(org_id, project_id, version, sent, expect=expect)
        raise RuntimeError('store unreachable')  # the phase stamp's write

    monkeypatch.setattr(account_singleton, 'deployments_set_build', deployments_set_build, raising=False)

    stop = asyncio.Event()
    clock.advance(10)
    beat = asyncio.create_task(worker._heartbeat_loop(*key, build, stop))
    await asyncio.wait_for(beat_in_flight.wait(), timeout=30)

    # The phase stamp, as _build makes it: a new owner record, then the stamp, which waits on the beat's lock
    clock.advance(10)
    build['phase'] = 'bundle'
    build['owner'] = worker._owner_record()
    phase_stamp = asyncio.create_task(worker._stamp(*key, build))
    await asyncio.sleep(0)
    stop.set()
    release_beat.set()

    assert await phase_stamp is False
    await beat
    assert beat_sent == [started + 10]
    assert rail.entry['metadata']['build']['owner']['heartbeatAt'] == started + 10
    assert worker._leases[key] == started + 10


@pytest.mark.asyncio
@pytest.mark.parametrize('loser_runs', ['after_the_take', 'after_the_delete'])
async def test_two_workers_on_the_same_expired_owner_write_one_footer_and_none_after_a_delete(
    monkeypatch, build_store, toolchain, loser_runs
):
    """Two workers that waited on the same expired final-attempt owner read the row before either writes.

    Only the one whose take of the row lands writes the interrupted footer and stamps ``failed``. The
    other writes no ``build.log``: not over the winner's footer, and not after the version is deleted,
    where it would recreate the log of a deleted version.
    """
    import copy
    import shutil

    from ai.account.store import StorageError

    rail = _FakeRail(_app_source_zip(), _stale_final_attempt())
    rail.install(monkeypatch)
    await _seed_zip(rail.zip_bytes)
    monkeypatch.setattr(app_build, '_exec', _FakeExec())
    home = build_store / 'orgs' / 'org1' / 'files' / '.deployments' / 'acme.brandy' / 'v000001-abcdef12'
    (home / 'build.log').write_text('saved diagnostics', encoding='utf-8')

    key = ('org1', 'acme.brandy', 1)
    winner, loser = AppBuildWorker(server=None), AppBuildWorker(server=None)
    _recorded_rechecks(winner, monkeypatch)
    _recorded_rechecks(loser, monkeypatch)
    tasks: Dict[str, Any] = {}
    loser_read = asyncio.Event()
    release_loser = asyncio.Event()
    deleted = {'done': False}
    log_writes: List[str] = []

    async def deployments_versions(org_id, project_id):
        row = copy.deepcopy(rail.entry)
        if asyncio.current_task() is tasks.get('loser'):
            # The loser has read the row and waits here until the winner has gone on
            loser_read.set()
            await release_loser.wait()
        return [row]

    async def run_loser() -> None:
        release_loser.set()
        await asyncio.wait({tasks['loser']})

    landed = account_singleton.deployments_set_build

    async def deployments_set_build(org_id, project_id, version, build, expect=None):
        if deleted['done']:
            raise StorageError('acme.brandy v1 is not in the registry')
        result = await landed(org_id, project_id, version, build, expect=expect)
        if asyncio.current_task() is tasks.get('winner'):
            # The winner's first write that lands: its take of the row (without one, its 'failed' stamp)
            if loser_runs == 'after_the_take' and not release_loser.is_set():
                await run_loser()
            if build.get('status') == 'failed':
                # The version is deleted once its build is no longer 'building'
                shutil.rmtree(home)
                deleted['done'] = True
                if not release_loser.is_set():
                    await run_loser()
        return result

    real_write_log = AppBuildWorker._write_log

    async def write_log(self, content_root, log_parts, scrub_roots=None):
        log_writes.append('winner' if self is winner else 'loser')
        await real_write_log(self, content_root, log_parts, scrub_roots)

    monkeypatch.setattr(account_singleton, 'deployments_versions', deployments_versions, raising=False)
    monkeypatch.setattr(account_singleton, 'deployments_set_build', deployments_set_build, raising=False)
    monkeypatch.setattr(AppBuildWorker, '_write_log', write_log)

    tasks['loser'] = asyncio.create_task(_guarded(loser, key))
    await asyncio.wait_for(loser_read.wait(), timeout=30)
    tasks['winner'] = asyncio.create_task(_guarded(winner, key))
    await tasks['winner']
    await tasks['loser']

    assert log_writes == ['winner']
    assert deleted['done']
    assert not (home / 'build.log').exists()
    assert [s['status'] for s in rail.stamps] == ['building', 'failed']
    assert rail.stamps[0]['owner']['workerId'] == winner._worker_id
