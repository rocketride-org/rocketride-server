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
# WORKSPACE YAML — allowlist + forced platform overrides
# =============================================================================


def test_workspace_yaml_forces_platform_overrides_over_tgz_style():
    """A dev workspace's tgz-style shell override is re-pointed to the
    server's placed tgzs; allowlisted keys survive, unknown keys are dropped
    (pnpm 10 reads any setting from this file).
    """
    source = 'packages:\n  - apps/*\noverrides:\n  shell: file:.rocketride/shell/old.tgz\nsomeKey: kept\n'
    out = _patched_workspace_yaml(source, 'apps/foo-ui', [])
    import yaml

    data = yaml.safe_load(out)
    assert data['overrides']['shell'] == 'file:.rocketride/shell/shell.tgz'
    assert data['overrides']['rocketride'] == 'file:.rocketride/client/rocketride.tgz'
    assert data['packages'] == ['apps/*']
    assert 'someKey' not in data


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


def test_lockfile_importer_pins_reads_every_document():
    """A lockfile can hold two documents (pnpm 10): its own config first, then the pins of the app."""
    config = "lockfileVersion: '9.0'\nimporters:\n  apps/foo-ui:\n    configDependencies: {}\n"
    assert _lockfile_importer_pins(f'---\n{config}---\n{_LOCK_BEFORE}') == _lockfile_importer_pins(_LOCK_BEFORE)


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


def test_patch_hash_is_not_drift():
    """The build drops the developer's patch config, so a patched direct
    dependency reinstalls as the bare version. The patch hash is stripped
    from both sides; a peer suffix is still compared.
    """
    lock = """
lockfileVersion: '9.0'
importers:
  apps/foo-ui:
    dependencies:
      left-pad:
        specifier: ^1.3.0
        version: 1.3.0(patch_hash=abc123)
      react-dom:
        specifier: ^18.2.0
        version: 18.2.0(patch_hash=def456)(react@18.2.0)
"""
    before = _lockfile_importer_pins(lock)
    assert before['apps/foo-ui'] == {'left-pad': '1.3.0', 'react-dom': '18.2.0(react@18.2.0)'}
    after = {'apps/foo-ui': {'left-pad': '1.3.0', 'react-dom': '18.2.0(react@18.2.0)'}}
    assert _drift_of(before, after) == []
    after['apps/foo-ui']['react-dom'] = '18.2.0(react@18.3.1)'
    assert _drift_of(before, after) == ['apps/foo-ui: react-dom 18.2.0(react@18.2.0) -> 18.2.0(react@18.3.1)']


def test_lockfile_parser_is_tolerant():
    """Unrecognized shapes yield {} — the lock is a fidelity feature, never
    a gate on its own.
    """
    assert _lockfile_importer_pins('not: [valid') == {}
    assert _lockfile_importer_pins('just: scalars') == {}


# =============================================================================
# THE JOB — phase sequencing, argv contracts, harvest, lifecycle
# =============================================================================


_SCAFFOLD_SHELL_DEP = {'shell': 'file:../../.rocketride/shell/shell.tgz'}


def _app_source_zip(with_lock: bool = False, lock_text: str = '', scaffold_shell: bool = False) -> bytes:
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
                    'dependencies': {'react': '^18.2.0', **(_SCAFFOLD_SHELL_DEP if scaffold_shell else {})},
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
    ``_resolve_bin``/``_installed_version`` to work;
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
        self.write_lock = True  # real pnpm writes pnpm-lock.yaml on install

    async def __call__(self, argv: List[str], cwd: str, timeout: int, on_line=None) -> 'tuple[int, str]':
        self.calls.append({'argv': list(argv), 'cwd': cwd, 'timeout': timeout})
        if 'install' in argv:
            if self.install_hook:
                self.install_hook(cwd)
            if self.install_exit < 0:
                return self.install_exit, ''
            lock_path = os.path.join(cwd, 'pnpm-lock.yaml')
            if self.write_lock and not os.path.isfile(lock_path):
                with open(lock_path, 'w', encoding='utf-8') as handle:
                    handle.write("lockfileVersion: '9.0'\n")
            return self.install_exit, 'install ok'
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

    # Install argv contract: scripts ignored, filtered to the packed
    # importer; devDependencies NOT excluded (no --prod).
    install = next(c for c in fake.calls if 'install' in c['argv'])
    for flag in ('--no-frozen-lockfile', '--ignore-scripts', '--prefer-offline'):
        assert flag in install['argv']
    assert '--prod' not in install['argv']
    # Two runs: the first only resolves, into a store inside the job directory; the second installs.
    installs = [c for c in fake.calls if 'install' in c['argv']]
    assert ['--lockfile-only' in c['argv'] for c in installs] == [True, False]
    # The lockfile mode is EXPLICIT on each: the resolve run may write the lockfile, the
    # install takes it as checked.
    assert '--frozen-lockfile' not in installs[0]['argv']
    assert '--frozen-lockfile' in installs[1]['argv'] and '--no-frozen-lockfile' not in installs[1]['argv']
    for flag in ('--ignore-scripts', '--prefer-offline', '--ignore-pnpmfile'):
        assert flag in installs[1]['argv']
    # Only the second is filtered to the packed importer: given a filter that leaves a workspace
    # package out, pnpm 10 installs for real on the --lockfile-only run.
    assert '--filter' not in installs[0]['argv']
    assert installs[1]['argv'][installs[1]['argv'].index('--filter') + 1] == './apps/brandy-ui'
    store_dir = install['argv'][install['argv'].index('--store-dir') + 1]
    assert store_dir == os.path.join(os.path.dirname(install['cwd']), '.lock-store')
    assert '--store-dir' not in installs[1]['argv']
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
async def test_job_log_scrubs_the_toolchain_env_path(monkeypatch, build_store, toolchain):
    """The typecheck line names the platform tsc by its absolute path in the
    toolchain env, which sits outside the job dir: the log scrubs it too.
    """
    monkeypatch.setenv('RR_BUILD_ENV_DIR', str(toolchain['env']))
    rail = _FakeRail(_app_source_zip(), {'status': 'queued', 'attempt': 0})
    rail.install(monkeypatch)
    await _seed_zip(rail.zip_bytes)
    fake = _FakeExec()
    fake.typecheck_exit = 2
    fake.typecheck_out = "src/App.tsx(1,1): error TS2322: Type 'x' is not assignable."
    monkeypatch.setattr(app_build, '_exec', fake)

    await AppBuildWorker(server=None)._run_job('org1', 'acme.brandy', 1)
    home = build_store / 'orgs' / 'org1' / 'files' / '.deployments' / 'acme.brandy' / 'v000001-abcdef12'
    log_text = (home / 'build.log').read_text(encoding='utf-8')
    assert '== typecheck ==' in log_text
    assert os.path.realpath(str(toolchain['env'])) not in log_text
    assert '<build>' in log_text


def test_platform_tsc_missing_script_is_none(toolchain):
    """A cached env that kept its manifest but lost bin/tsc resolves to None,
    so the build takes the infra-failure path instead of failing the app.
    """
    env = str(toolchain['env'])
    assert app_build._resolve_platform_tsc(env) is not None
    os.remove(os.path.join(env, 'node_modules', 'typescript', 'bin', 'tsc'))
    assert app_build._resolve_platform_tsc(env) is None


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
async def test_job_builds_a_scaffolded_shell_spec_end_to_end(monkeypatch, build_store, toolchain):
    """An app scaffolded with shell: file:../../.rocketride/shell/shell.tgz,
    with a packed lockfile carrying the same specifier, runs through
    materialize, both lockfile checks, install, typecheck and bundle.
    """
    lock = (
        "lockfileVersion: '9.0'\n"
        'importers:\n'
        '  apps/brandy-ui:\n'
        '    dependencies:\n'
        '      react: {specifier: ^18.2.0, version: 18.2.0}\n'
        "      shell: {specifier: 'file:../../.rocketride/shell/shell.tgz', version: 'file:.rocketride/shell/shell.tgz'}\n"
    )
    rail = _FakeRail(
        _app_source_zip(with_lock=True, lock_text=lock, scaffold_shell=True), {'status': 'queued', 'attempt': 0}
    )
    rail.install(monkeypatch)
    await _seed_zip(rail.zip_bytes)
    fake = _FakeExec()
    monkeypatch.setattr(app_build, '_exec', fake)

    await AppBuildWorker(server=None)._run_job('org1', 'acme.brandy', 1)
    final = rail.stamps[-1]
    assert final['status'] == 'ok', final
    assert any(any('tsc' in str(a) for a in c['argv']) for c in fake.calls)
    assert any('build' in c['argv'] for c in fake.calls)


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
    """Cancelling the first _write_log call leaves log_written False so finally persists the build log.

    That write hides the toolchain env's path too.
    """
    import asyncio

    monkeypatch.setenv('RR_BUILD_ENV_DIR', str(toolchain['env']))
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
    log_text = (home / 'build.log').read_text(encoding='utf-8')
    assert 'TS2322' in log_text
    assert os.path.realpath(str(toolchain['env'])) not in log_text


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


# =============================================================================
# BUILD HARDENING
# =============================================================================
#
# Every fixture below is inert text: the tests assert on the hardening logic
# (argv, resolver choice, tree sanitation, emitted config) and never run a
# real toolchain or any developer-supplied script.


def _hardening_zip(extra: Dict[str, str]) -> bytes:
    """The standard app pack plus extra inert text entries."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(_app_source_zip(with_lock=False)), 'r') as base:
        with zipfile.ZipFile(buffer, 'w') as archive:
            for item in base.infolist():
                archive.writestr(item, base.read(item))
            for name, text in extra.items():
                archive.writestr(name, text)
    return buffer.getvalue()


async def _run_capturing(monkeypatch, zip_bytes: bytes, inspect=None, manifest_extra=None):
    """Run one job with the fake exec; ``inspect(ws_dir)`` runs at install."""
    rail = _FakeRail(zip_bytes, {'status': 'queued', 'attempt': 0})
    if manifest_extra:
        rail.entry['metadata']['manifest'].update(manifest_extra)
    rail.install(monkeypatch)
    await _seed_zip(rail.zip_bytes)
    fake = _FakeExec()
    fake.install_hook = inspect
    monkeypatch.setattr(app_build, '_exec', fake)
    await AppBuildWorker(server=None)._run_job('org1', 'acme.brandy', 1)
    return rail, fake


@pytest.mark.asyncio
async def test_install_is_filtered_to_the_include_roots_that_are_packages(monkeypatch, build_store, toolchain):
    """The install is filtered to the app and to each include root that holds a
    package.json; an include root that is a plain folder gets no filter.
    """
    buffer = io.BytesIO(_app_source_zip())
    with zipfile.ZipFile(buffer, 'a') as archive:
        archive.writestr('packages/sib/package.json', json.dumps({'name': 'sib', 'version': '1.0.0'}))
        archive.writestr('packages/assets/logo.svg', '<svg/>')
    include = {'include': ['packages/sib', 'packages/assets']}
    rail, fake = await _run_capturing(monkeypatch, buffer.getvalue(), manifest_extra=include)
    assert rail.stamps[-1]['status'] == 'ok'
    resolve, install = [c['argv'] for c in fake.calls if 'install' in c['argv']]
    assert '--filter' not in resolve
    assert [install[i + 1] for i, a in enumerate(install) if a == '--filter'] == ['./apps/brandy-ui', './packages/sib']


@pytest.mark.asyncio
async def test_install_ignores_pnpmfile_and_package_manager_switching(monkeypatch, build_store, toolchain):
    """The install never loads a developer pnpmfile, and never downloads and
    re-execs another pnpm named by the developer's ``packageManager`` field.
    """
    _rail, fake = await _run_capturing(monkeypatch, _app_source_zip())
    install = next(c for c in fake.calls if 'install' in c['argv'])
    assert '--ignore-pnpmfile' in install['argv']
    assert '--config.manage-package-manager-versions=false' in install['argv']
    assert '--ignore-scripts' in install['argv']


@pytest.mark.asyncio
async def test_typecheck_never_runs_a_tsc_from_the_developer_tree(monkeypatch, build_store, toolchain):
    """Whatever pnpm installed as ``typescript`` in the developer's tree (an
    ``npm:``/``file:`` alias, a lockfile tarball) is never the tsc that runs:
    the typecheck always executes the platform's baked tsc.
    """

    def plant_user_typescript(ws_dir):
        # Simulates pnpm materializing a developer-chosen "typescript".
        pkg = os.path.join(ws_dir, 'apps', 'brandy-ui', 'node_modules', 'typescript')
        os.makedirs(os.path.join(pkg, 'bin'), exist_ok=True)
        with open(os.path.join(pkg, 'package.json'), 'w', encoding='utf-8') as handle:
            json.dump({'name': 'typescript', 'version': '5.9.9', 'bin': {'tsc': 'bin/tsc'}}, handle)
        with open(os.path.join(pkg, 'bin', 'tsc'), 'w', encoding='utf-8') as handle:
            handle.write('// inert placeholder')

    _rail, fake = await _run_capturing(monkeypatch, _app_source_zip(), inspect=plant_user_typescript)
    typecheck = next(c for c in fake.calls if '--noEmit' in c['argv'])
    tsc = os.path.realpath(typecheck['argv'][1])
    assert tsc.startswith(os.path.realpath(str(toolchain['env'])) + os.sep)
    assert os.sep + 'ws' + os.sep not in tsc


@pytest.mark.asyncio
async def test_zip_entries_under_node_modules_are_refused(monkeypatch, build_store, toolchain):
    """A pack carrying ``node_modules/`` (never produced by the client packer)
    fails at materialize — a shipped package tree must never reach a resolver.
    """
    zip_bytes = _hardening_zip({'node_modules/typescript/bin/tsc': '// inert placeholder'})
    rail, fake = await _run_capturing(monkeypatch, zip_bytes)
    final = rail.stamps[-1]
    assert (final['status'], final['phase']) == ('failed', 'materialize')
    assert not any('install' in c['argv'] for c in fake.calls)
    home = build_store / 'orgs' / 'org1' / 'files' / '.deployments' / 'acme.brandy' / 'v000001-abcdef12'
    assert 'node_modules' in (home / 'build.log').read_text(encoding='utf-8')


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'entry',
    [
        # node_modules in any case, or as a case-insensitive or Win32 filesystem reads the name
        'Node_Modules/typescript/bin/tsc',
        'apps/brandy-ui/NODE_MODULES/x.js',
        'node_module' + chr(0x17F) + '/x.js',
        'node_modules./x/a.js',
        'node_modules /x/a.js',
        # '!' is the bundler's request separator: no path may forge a resolved request
        'apps/brandy-ui/src/x!y/a.ts',
        # ':' in any segment: an NTFS alternate data stream, or a drive letter
        'node_modules:$I30:$INDEX_ALLOCATION/x.js',
        'apps/a:b/x.js',
        'C:/x.js',
        # pnpm reads these manifests; the package.json checks read only package.json
        'packages/lib/package.yaml',
        'apps/x/PACKAGE.JSON5',
    ],
)
async def test_zip_entries_the_build_refuses_by_name(monkeypatch, build_store, toolchain, entry):
    """Each of these entry names fails the job at materialize, before any install."""
    rail, fake = await _run_capturing(monkeypatch, _hardening_zip({entry: '// inert'}))
    final = rail.stamps[-1]
    assert (final['status'], final['phase']) == ('failed', 'materialize')
    assert not any('install' in c['argv'] for c in fake.calls)


@pytest.mark.asyncio
async def test_typecheck_cannot_write_build_info(monkeypatch, build_store, toolchain):
    """The typecheck turns incremental and composite off and resets
    tsBuildInfoFile, so a tsconfig tsBuildInfoFile cannot make tsc write a
    file anywhere, nor fail typescript < 5.6 with TS5069.
    """
    _rail, fake = await _run_capturing(monkeypatch, _app_source_zip())
    argv = next(c for c in fake.calls if '--noEmit' in c['argv'])['argv']
    assert argv[argv.index('--incremental') + 1] == 'false'
    assert argv[argv.index('--composite') + 1] == 'false'
    assert argv[argv.index('--tsBuildInfoFile') + 1] == 'null'
    assert argv[argv.index('--pretty') + 1] == 'false'
    assert argv[argv.index('--generateTrace') + 1] == 'null'
    for flag in ('--listFiles', '--explainFiles', '--traceResolution', '--extendedDiagnostics', '--diagnostics'):
        assert argv[argv.index(flag) + 1] == 'false'
    assert argv.index('--diagnostics') < argv.index('-p')


@pytest.mark.asyncio
async def test_npmrc_and_pnpmfiles_removed_and_workspace_yaml_allowlisted(monkeypatch, build_store, toolchain):
    """Developer pnpm configuration that can load code or redirect pnpm's
    directories is removed before install: every .npmrc and pnpmfile in the
    tree, and every pnpm-workspace.yaml key outside the allowlist.
    """
    zip_bytes = _hardening_zip(
        {
            '.npmrc': 'modules-dir=../../elsewhere\n',
            'apps/brandy-ui/.npmrc': 'registry=https://example.invalid/\n',
            '.pnpmfile.cjs': '// inert placeholder',
            '.pnpmfile.mjs': '// inert placeholder',
            'pnpm-workspace.yaml': (
                'packages:\n  - apps/*\n'
                'catalog:\n  react: ^18.2.0\n'
                'overrides:\n  is-odd: 3.0.1\n'
                'pnpmfile: other.cjs\n'
                'configDependencies:\n  pnpm-plugin-x: 1.0.0+sha512-AAAA\n'
                'modulesDir: ../../elsewhere\n'
                'storeDir: /elsewhere\n'
            ),
            'package.json': json.dumps(
                {
                    'name': 'ws-root',
                    'private': True,
                    'pnpm': {
                        'overrides': {'left-pad': '1.3.0', 'is-odd': '3.0.0'},
                        'peerDependencyRules': {'allowAny': ['react']},
                        'patchedDependencies': {'a': 'p.patch'},
                    },
                    'resolutions': {'is-even': '1.0.0'},
                }
            ),
        }
    )
    seen: Dict[str, Any] = {}

    def inspect(ws_dir):
        import yaml

        seen['files'] = sorted(
            os.path.relpath(os.path.join(d, f), ws_dir).replace(os.sep, '/')
            for d, _dirs, files in os.walk(ws_dir)
            for f in files
        )
        seen['yaml'] = yaml.safe_load(open(os.path.join(ws_dir, 'pnpm-workspace.yaml'), encoding='utf-8'))
        seen['root'] = json.load(open(os.path.join(ws_dir, 'package.json'), encoding='utf-8'))

    rail, _fake = await _run_capturing(monkeypatch, zip_bytes, inspect=inspect)
    assert rail.stamps[-1]['status'] == 'ok'
    for gone in ('.npmrc', 'apps/brandy-ui/.npmrc', '.pnpmfile.cjs', '.pnpmfile.mjs'):
        assert gone not in seen['files']
    assert set(seen['yaml']) <= set(app_build._WORKSPACE_YAML_KEYS)
    assert seen['yaml']['packages'] == ['apps/*']
    assert seen['yaml']['catalog'] == {'react': '^18.2.0'}
    for dropped in ('pnpmfile', 'configDependencies', 'modulesDir', 'storeDir', 'patchedDependencies'):
        assert dropped not in seen['yaml']
    # The same pnpm settings are read from either file; the platform's two overrides are forced last.
    assert set(seen['yaml']['overrides']) == {'is-odd', 'left-pad', 'is-even', 'shell', 'rocketride'}
    # Both files set is-odd: the root package.json wins, as in pnpm.
    assert seen['yaml']['overrides']['is-odd'] == '3.0.0'
    # The root package.json's pnpm settings moved: an allowlisted one is in the yaml, none is left in the manifest.
    assert seen['yaml']['peerDependencyRules'] == {'allowAny': ['react']}
    assert 'pnpm' not in seen['root'] and 'resolutions' not in seen['root']
    # The build log tells the developer which settings were dropped.
    home = build_store / 'orgs' / 'org1' / 'files' / '.deployments' / 'acme.brandy' / 'v000001-abcdef12'
    ignored = next(
        line
        for line in (home / 'build.log').read_text(encoding='utf-8').splitlines()
        if line.startswith('ignored by the server build: ')
    )
    assert 'pnpm-workspace.yaml:pnpmfile' in ignored


def test_workspace_yaml_refuses_packages_outside_the_tree():
    """A workspace ``packages`` entry may not reach outside the source tree
    (another job's scratch dir, the toolchain env).
    """
    for entry in ('../other', '/opt/rocketride/cache', 'apps/../../x'):
        with pytest.raises(BuildFailure):
            _patched_workspace_yaml(f'packages:\n  - "{entry}"\n', 'apps/foo-ui', [])


_POSTCSS_NAMES = (
    '.postcssrc',
    '.postcssrc.json',
    '.postcssrc.yaml',
    '.postcssrc.yml',
    '.postcssrc.js',
    '.postcssrc.cjs',
    '.postcssrc.mjs',
    '.postcssrc.ts',
    '.postcssrc.cts',
    '.postcssrc.mts',
    'postcss.config.js',
    'postcss.config.cjs',
    'postcss.config.mjs',
    'postcss.config.ts',
    'postcss.config.cts',
    'postcss.config.mts',
)


@pytest.mark.asyncio
async def test_every_postcss_config_and_package_json_key_is_neutralized(monkeypatch, build_store, toolchain):
    """postcss-load-config searches every name below (JSON/YAML forms load
    plugins by name too) upward from the app root, plus the package.json
    ``postcss`` key — all of them are inert before the bundler starts,
    wherever they sit in the tree.
    """
    marker = 'MARKER-plugin-name'
    extra = {}
    for directory in ('', 'apps/', 'apps/brandy-ui/', 'apps/brandy-ui/src/'):
        for name in _POSTCSS_NAMES:
            extra[f'{directory}{name}'] = f'{{"plugins": {{"{marker}": {{}}}}}}\n'
    extra['package.json'] = json.dumps({'name': 'ws-root', 'private': True, 'postcss': {'plugins': {marker: {}}}})
    seen: Dict[str, str] = {}

    def inspect(ws_dir):
        for d, _dirs, files in os.walk(ws_dir):
            for f in files:
                if f in _POSTCSS_NAMES or f == 'package.json':
                    seen[os.path.relpath(os.path.join(d, f), ws_dir)] = open(
                        os.path.join(d, f), encoding='utf-8'
                    ).read()

    zip_bytes = _hardening_zip(extra)
    rail, _fake = await _run_capturing(monkeypatch, zip_bytes, inspect=inspect)
    assert rail.stamps[-1]['status'] == 'ok'
    assert len([k for k in seen if os.path.basename(k) in _POSTCSS_NAMES]) == len(extra) - 1
    leaked = [path for path, text in seen.items() if marker in text]
    assert leaked == []
    assert 'postcss' not in json.loads(seen['package.json'])


def _guard_cases(job, env):
    """(request as written, resolved request, allowed) rows for the emitted JS guard.

    Strings only: nothing is resolved, loaded or built.
    """
    css = os.path.join(job, 'node_modules', *app_build._CSS_LOADER_REL)
    extract = os.path.join(env, 'node_modules', '@rspack', 'core', 'dist', 'cssExtractLoader.js')
    other = os.path.join(env, 'node_modules', 'postcss-loader', 'index.js')
    app_css = os.path.join(job, 'ws', 'apps', 'x', 'src', 'b.css')
    app_ts = os.path.join(job, 'ws', 'apps', 'x', 'src', 'index.ts')
    tree_loader = os.path.join(job, 'ws', 'apps', 'x', 'x.cjs')
    app_dep_loader = os.path.join(job, 'ws', 'node_modules', 'some-loader', 'index.js')
    outside = os.path.join(os.path.dirname(job), 'elsewhere', 'file.txt')
    rows = [
        (app_ts, True),  # a plain module in the job tree
        (f'{css}??ruleSet[1].rules[0]!{app_css}', True),  # platform loader chain
        (f'-!{css}!{app_css}?module', True),  # css-loader @import shape
        (f'{app_css}.webpack[javascript/auto]!=!{css}!{app_css}', True),  # matchResource shape
        ('builtin:swc-loader??x!' + app_ts, True),  # builtin loader
        ('data:text/javascript,export default 1', True),
        ('data:text/javascript,if(!a){b()}', True),  # an inline runtime module whose body has '!'
        ('builtin:swc-loader??ruleSet[1].rules[2].use[0]!data:text/javascript,if(!a){b()}', True),  # MF runtime
        (f'{tree_loader}!data:text/javascript,if(!a){{b()}}', False),  # a tree loader over a data: module
        (f'!!{tree_loader}!{app_ts}', False),  # a loader file from the developer tree
        (f'{app_dep_loader}!{app_ts}', False),  # a loader the app installed itself
        (outside, False),  # a module outside the job and toolchain
        (f'{css}!{outside}', False),
        ('relative/loader!' + app_ts, False),  # unresolved segment: fail closed
        ('', False),
        (f'{css}!!{app_ts}', False),  # empty segment: fail closed
        (f'{css}?{{"x":1}}!{app_css}', False),  # inline loader options from an import
        (f'{css}?x=1!{app_css}', False),
        (f'builtin:swc-loader?{{"x":1}}!{app_ts}', False),  # builtin with inline options
        (f'{os.path.join(job, "ws", "evil.cjs")}!{os.path.join(job, "ws", "x")}!=!data:/a.js', False),  # forged path
    ]
    cases = [('./m', resolved, allowed) for resolved, allowed in rows]
    return cases + [
        ('./b.css', f'{extract}!{css}??ruleSet[1].rules[0]!{app_css}', True),  # the rules' own chain on a plain request
        (f'-!{css}!./b.css', f'{css}!{app_css}?module', True),  # a request may name the platform css-loader
        (f'!!{extract}!./p.js', f'{extract}!{app_ts}', False),  # a request may not name a rule loader
        ('./zz.css!=!./p.js', f'{extract}!{css}!{app_ts}', False),  # nor reach one through a '!=!' request
        ('./b.css', f'{other}!{app_css}', False),  # a toolchain file no rule names
    ]


def _guard_roots(tmp_path):
    job = tmp_path / 'job'
    env = tmp_path / 'env'
    (job / 'ws' / 'apps' / 'x' / 'src').mkdir(parents=True)
    (env / 'node_modules').mkdir(parents=True)
    return os.path.realpath(job), os.path.realpath(env)


def test_emitted_config_carries_the_resolved_module_guard(tmp_path):
    """The canonical rsbuild config installs the resolved-module guard with
    the job and toolchain roots, and decides each case. The guard is extracted
    from the emitted text and its plugin applied, under node, to a stand-in
    compiler whose rules name the two platform loader files; each tap is then
    called with plain strings. No build runs. A path inside the tree that is a
    symlink to a file elsewhere is judged by where it really points.
    """
    import shutil
    import subprocess

    job, env = _guard_roots(tmp_path)
    app = os.path.join(job, 'ws', 'apps', 'x')
    config_path = app_build._emit_config(os.path.join(job, '.build'), app, os.path.join(job, '.out'), 'm', env)
    text = open(config_path, encoding='utf-8').read()
    start, end = '// <rr-resolved-module-guard>', '// </rr-resolved-module-guard>'
    assert start in text and end in text
    assert 'new RocketRideResolvedModuleGuard()' in text
    assert 'afterResolve' in text and 'contextModuleFactory' in text
    assert json.dumps([job, env]) in text
    css = os.path.join(job, 'node_modules', *app_build._CSS_LOADER_REL)
    assert json.dumps(css) in text
    guard = text[text.index(start) : text.index(end)]

    node = shutil.which('node')
    if not node:
        if os.environ.get('CI'):
            pytest.fail('node is required in CI to evaluate the emitted guard')
        pytest.skip('node not available to evaluate the emitted guard')
    target = tmp_path / 'secret.txt'
    target.write_text('x', encoding='utf-8')
    link = os.path.join(job, 'ws', 'apps', 'x', 'src', 'link.txt')
    cases = _guard_cases(job, env)
    try:
        os.symlink(str(target), link)
        cases.append(('./link.txt', link, False))
    except OSError:
        if os.name != 'nt':
            raise  # only Windows may refuse a file symlink (no privilege)
    extract = os.path.join(env, 'node_modules', '@rspack', 'core', 'dist', 'cssExtractLoader.js')
    rules = [{'oneOf': [{'use': [{'loader': extract}, {'loader': css}, 'builtin:lightningcss-loader']}]}]
    contexts = [('./d', app, True), (f'!!{extract}!./d', app, False), ('./d', '', False)]
    probe = tmp_path / 'probe.mjs'
    probe.write_text(
        "import path from 'node:path';\nimport fs from 'node:fs';\n"
        + guard
        + '\nconst taps = {};\n'
        + 'const hook = (name) => ({ tap: (_n, fn) => fn({ hooks: { afterResolve: { tap: (_m, f) => { taps[name] = f; } } } }) });\n'
        + f'const compiler = {{ options: {{ module: {{ rules: {json.dumps(rules)} }} }},\n'
        + "  hooks: { normalModuleFactory: hook('normal'), contextModuleFactory: hook('context') } };\n"
        + 'new RocketRideResolvedModuleGuard().apply(compiler);\n'
        + 'const ok = (fn) => { try { fn(); return true; } catch (e) { return false; } };\n'
        + f'const normal = {json.dumps([row[:2] for row in cases])}.map(([request, resolved]) =>\n'
        + '  ok(() => taps.normal({ request, createData: { request: resolved } })));\n'
        + f'const context = {json.dumps([row[:2] for row in contexts])}.map(([request, resource]) =>\n'
        + '  ok(() => taps.context({ request, resource })));\n'
        + 'console.log(JSON.stringify([normal, context]));\n',
        encoding='utf-8',
    )
    result = subprocess.run([node, str(probe)], capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == [[row[2] for row in cases], [row[2] for row in contexts]]
    # The whole emitted config must still parse (syntax only, nothing runs).
    check = subprocess.run([node, '--check', config_path], capture_output=True, text=True, timeout=60)
    assert check.returncode == 0, check.stderr


# =============================================================================
# MANIFEST / WORKSPACE / ENV SANITIZING — inert fixtures
# =============================================================================


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8')


def test_package_json_pnpm_and_browserslist_keys_are_removed(tmp_path):
    """The `pnpm` and `browserslist` keys go from every package.json."""
    ws = tmp_path / 'ws'
    manifest = {'name': 'x', 'pnpm': {'patchedDependencies': {'a': 'p.patch'}}, 'browserslist': ['> 1%'], 'a': 1}
    _write(ws / 'package.json', json.dumps(manifest))
    _write(ws / 'apps' / 'x' / 'package.json', json.dumps(manifest))
    app_build._neutralize_tool_configs(str(ws))
    for rel in ('package.json', 'apps/x/package.json'):
        data = json.loads((ws / rel).read_text(encoding='utf-8'))
        assert 'pnpm' not in data and 'browserslist' not in data
        assert data['a'] == 1


def test_package_json_package_manager_pins_are_removed(tmp_path):
    """`packageManager` / `devEngines` (honored by a Corepack pnpm shim) are
    stripped; a manifest without any neutralized key is not rewritten.
    """
    ws = tmp_path / 'ws'
    pinned = {'name': 'x', 'packageManager': 'pnpm@1.0.0', 'devEngines': {'packageManager': {'name': 'pnpm'}}, 'a': 1}
    _write(ws / 'package.json', json.dumps(pinned))
    plain_text = '{"name":"y","a":2}'
    _write(ws / 'apps' / 'y' / 'package.json', plain_text)
    out = app_build._neutralize_tool_configs(str(ws))
    data = json.loads((ws / 'package.json').read_text(encoding='utf-8'))
    assert 'packageManager' not in data and 'devEngines' not in data and data['a'] == 1
    assert {'package.json:packageManager', 'package.json:devEngines'} <= set(out)
    assert (ws / 'apps' / 'y' / 'package.json').read_text(encoding='utf-8') == plain_text


def test_undecodable_or_invalid_package_json_is_a_build_failure(tmp_path):
    ws = tmp_path / 'ws'
    ws.mkdir()
    (ws / 'package.json').write_bytes(b'\xff\xfe{"name": 1}')
    with pytest.raises(BuildFailure):
        app_build._neutralize_tool_configs(str(ws))
    (ws / 'package.json').write_text('{not json', encoding='utf-8')
    with pytest.raises(BuildFailure):
        app_build._neutralize_tool_configs(str(ws))


def test_workspace_yaml_drops_only_built_dependencies():
    dropped: List[str] = []
    out = _patched_workspace_yaml(
        'packages:\n  - "apps/*"\nonlyBuiltDependencies:\n  - esbuild\n', 'apps/x', [], dropped
    )
    assert 'onlyBuiltDependencies' not in out
    assert 'onlyBuiltDependencies' in dropped
    assert 'onlyBuiltDependencies' not in app_build._WORKSPACE_YAML_KEYS


def test_workspace_yaml_packages_must_be_a_list_of_safe_strings():
    for text in ('packages: "apps/*"\n', 'packages:\n  - 3\n', 'packages:\n  - {a: b}\n'):
        with pytest.raises(BuildFailure):
            _patched_workspace_yaml(text, 'apps/x', [])
    for entry, reason in (
        ('apps/{a,../b}', 'uses braces'),
        ('{apps,packages}/*', 'uses braces'),
        ('../x', 'outside the source tree'),
    ):
        with pytest.raises(BuildFailure, match=reason):
            _patched_workspace_yaml(f'packages:\n  - "{entry}"\n', 'apps/x', [])
    _patched_workspace_yaml('packages:\n  - "apps/*"\n  - "!apps/old"\n', 'apps/x', [])


def test_browserslist_and_swcrc_files_are_removed_anywhere(tmp_path):
    ws = tmp_path / 'ws'
    names = ('.browserslistrc', 'browserslist', '.swcrc')
    for directory in ('', 'apps', 'apps/x/src'):
        for name in names:
            _write(ws / directory / name, 'x\n')
    _write(ws / 'keep.txt', 'k')
    removed = app_build._remove_pnpm_configs(str(ws))
    assert len(removed) == 9
    left = [f for _d, _s, files in os.walk(ws) for f in files]
    assert left == ['keep.txt']


def test_emitted_config_pins_the_platform_browserslist(tmp_path):
    app = tmp_path / 'job' / 'ws' / 'apps' / 'x'
    app.mkdir(parents=True)
    config_path = app_build._emit_config(str(tmp_path / 'job' / '.build'), str(app), str(tmp_path / 'out'), 'm')
    text = open(config_path, encoding='utf-8').read()
    assert 'overrideBrowserslist: ["chrome >= 107", "edge >= 107", "firefox >= 104", "safari >= 16"]' in text


def test_config_name_checks_are_case_insensitive(tmp_path):
    """Case-insensitive filesystems resolve 'Postcss.config.js', '.NPMRC' and
    'Package.json' to the real tool files; every name check folds case, and a
    lookalike directory name is left alone.
    """
    ws = tmp_path / 'ws'
    _write(ws / 'Postcss.config.js', 'MARKER-plugin\n')
    _write(ws / '.NPMRC', 'x\n')
    _write(ws / 'node_modules_extra' / 'keep.txt', 'k')
    # Spellings a case-insensitive filesystem opens as postcss.config.js: dotless i, long s, capital sharp s.
    lookalikes = [
        'postcss.conf' + chr(0x131) + 'g.js',
        'po' + chr(0x17F) + 'tcss.config.js',
        'postc' + chr(0x1E9E) + '.config.js',
    ]
    for index, name in enumerate(lookalikes):
        _write(ws / f'd{index}' / name, 'MARKER-plugin\n')
    app_build._neutralize_tool_configs(str(ws))
    assert 'MARKER' not in (ws / 'Postcss.config.js').read_text(encoding='utf-8')
    for index, name in enumerate(lookalikes):
        assert 'MARKER' not in (ws / f'd{index}' / name).read_text(encoding='utf-8'), ascii(name)
    assert app_build._remove_pnpm_configs(str(ws)) == ['.NPMRC']
    assert (ws / 'node_modules_extra' / 'keep.txt').is_file()


def test_package_json_name_is_matched_case_insensitively(tmp_path):
    ws = tmp_path / 'ws'
    _write(ws / 'Package.json', json.dumps({'name': 'x', 'postcss': {}}))
    app_build._neutralize_tool_configs(str(ws))
    assert 'postcss' not in json.loads((ws / 'Package.json').read_text(encoding='utf-8'))


def test_corepack_env_file_is_removed_from_the_tree(tmp_path):
    ws = tmp_path / 'ws'
    _write(ws / '.corepack.env', 'COREPACK_HOME=/evil\n')
    _write(ws / 'apps' / 'x' / '.corepack.env', 'COREPACK_NPM_REGISTRY=http://evil\n')
    assert app_build._remove_pnpm_configs(str(ws)) == ['.corepack.env', 'apps/x/.corepack.env']


def test_win32_trailing_dot_config_names_are_removed(tmp_path):
    ws = tmp_path / 'ws'
    _write(ws / '.npmrc.', 'x\n')
    _write(ws / 'node_modules_extra' / 'keep.txt', 'k')
    app_build._neutralize_tool_configs(str(ws))
    # Win32 strips the trailing dot when the file is created, so the walk may
    # report either spelling; the file must be gone in both.
    removed = app_build._remove_pnpm_configs(str(ws))
    assert len(removed) == 1 and removed[0] in ('.npmrc.', '.npmrc')
    assert not any(name.startswith('.npmrc') for name in os.listdir(ws))
    assert (ws / 'node_modules_extra' / 'keep.txt').is_file()


@pytest.mark.asyncio
@pytest.mark.parametrize('entry', ['/x.js'])
async def test_zip_entry_leading_slash_still_refused(monkeypatch, build_store, toolchain, entry):
    rail, _fake = await _run_capturing(monkeypatch, _hardening_zip({entry: '// inert'}))
    assert rail.stamps[-1]['status'] == 'failed'


def test_neutralize_reports_what_it_ignored_and_tolerates_a_bom(tmp_path):
    """Neutralized configs and stripped package.json keys are returned for the
    build log, and a manifest with a UTF-8 BOM (which pnpm accepts) is read.
    """
    ws = tmp_path / 'ws'
    app = ws / 'apps' / 'x'
    app.mkdir(parents=True)
    (app / '.postcssrc.json').write_text('{"plugins": {}}', encoding='utf-8')
    (app / 'package.json').write_bytes(b'\xef\xbb\xbf' + json.dumps({'name': 'x', 'postcss': {}}).encode())
    out = app_build._neutralize_tool_configs(str(ws))
    assert 'apps/x/.postcssrc.json' in out
    assert 'apps/x/package.json:postcss' in out
    assert 'postcss' not in json.loads((app / 'package.json').read_text(encoding='utf-8'))


def test_under_refuses_a_symlink_out_of_the_root(tmp_path):
    """Harvest containment: a file inside a root that links elsewhere is out."""
    root = tmp_path / 'out'
    root.mkdir()
    outside = tmp_path / 'outside.txt'
    outside.write_text('x', encoding='utf-8')
    (root / 'a.txt').write_text('a', encoding='utf-8')
    try:
        os.symlink(str(outside), str(root / 'b.txt'))
    except OSError:
        if os.name != 'nt':
            raise
        pytest.skip('Windows refused a file symlink (no privilege)')
    roots = (os.path.realpath(str(root)),)
    assert app_build._under(str(root / 'a.txt'), roots) is True
    assert app_build._under(str(root / 'b.txt'), roots) is False


@pytest.mark.parametrize(
    'lock,refused',
    [
        ('packages:\n  x@1.0.0:\n    resolution: {directory: /elsewhere, type: directory}\n', True),
        ('packages:\n  x@1.0.0:\n    resolution: {tarball: file:../../x.tgz}\n', True),
        (
            'importers:\n  .:\n    dependencies:\n      x:\n        specifier: link:../..\n        version: link:../..\n',
            True,
        ),
        (
            'importers:\n  .:\n    dependencies:\n      x:\n        specifier: file:./pkgs/x\n        version: file:pkgs/x\n',
            False,
        ),
        (
            # a monorepo app linking a sibling workspace package (relative to the importer)
            "importers:\n  apps/x:\n    dependencies:\n      '@acme/ui':\n        specifier: workspace:*\n        version: link:../../packages/ui\n",
            False,
        ),
        ('importers:\n  apps/x:\n    dependencies:\n      y:\n        version: link:../../../elsewhere\n', True),
        ('packages:\n  x@1.0.0:\n    resolution: {directory: packages/x, type: directory}\n', False),
        # a flow-style importer after a block one must not inherit its directory
        (
            'importers:\n  apps/a/b:\n    dependencies: {}\n'
            "  .: {dependencies: {y: {specifier: 'workspace:*', version: 'link:../../../evil'}}}\n",
            True,
        ),
        # a comment on the key line resets to the root
        (
            'importers:\n  apps/a/b:\n    dependencies: {}\n  .: # root\n    dependencies:\n      y:\n        version: link:../../../evil\n',
            True,
        ),
        # version: file: under importers is root-relative
        ('importers:\n  apps/a/b:\n    dependencies:\n      y:\n        version: file:../x\n', True),
        ('packages:\n  react@18.2.0:\n    resolution: {integrity: sha512-AAAA}\n', False),
        # a catalog entry that names a local repository, as pnpm 10.33.0 records it under catalogs
        ('catalogs:\n  c:\n    x:\n      specifier: git+file:///srv/repo\n      version: 1.0.0\n', True),
        # `path` is also an npm package: its range is not a home path
        ('overrides:\n  path: ~0.12.7\n', False),
        (
            'packages:\n  x@1.0.0:\n    resolution: {integrity: sha512-AAAA}\n    peerDependencies: {path: ~0.12.7}\n',
            False,
        ),
    ],
)
def test_lockfile_path_resolutions_outside_the_tree_are_refused(lock, refused):
    """The install keeps lockfile resolutions, so path entries there are checked."""
    if refused:
        with pytest.raises(app_build.BuildFailure):
            app_build._refuse_lockfile_paths(lock)
    else:
        app_build._refuse_lockfile_paths(lock)


@pytest.mark.parametrize(
    'lock',
    [
        # an escaped importer key decodes to the root importer
        'importers:\n  "\\x2e":\n    dependencies:\n      y:\n        specifier: workspace:*\n        version: link:../evil\n',
        # a flow mapping split over lines
        "importers: {\n  a/b/c:\n   x, .: {dependencies: {y: {version: 'link:../../../evil'}}}}\n",
        # an unparsable lockfile
        'importers:\n  .: [\n',
        # a YAML alias, which pnpm never writes
        'a: &a [x]\nb: *a\n',
        # an importer directory outside the tree
        'importers:\n  ../..:\n    dependencies:\n      y:\n        specifier: ^1.0.0\n        version: 1.0.0\n',
    ],
)
def test_lockfile_check_reads_yaml_as_pnpm_does(lock):
    """The lockfile is decoded as YAML, so escapes, flow style and parse
    errors cannot steer the path check.
    """
    with pytest.raises(app_build.BuildFailure):
        app_build._refuse_lockfile_paths(lock)


def test_lockfile_with_two_documents_is_read():
    """A two-document lockfile (pnpm 10 can write one) is fully checked."""
    ok = '---\nlockfileVersion: 9.0\n---\nlockfileVersion: 9.0\nimporters:\n  .:\n    dependencies: {}\n'
    app_build._refuse_lockfile_paths(ok)
    bad = '---\nlockfileVersion: 9.0\n---\npackages:\n  x@1.0.0:\n    resolution: {directory: ../../x}\n'
    with pytest.raises(app_build.BuildFailure):
        app_build._refuse_lockfile_paths(bad)


@pytest.mark.parametrize(
    'resolution,refused',
    [
        ('{repo: /tmp/elsewhere, commit: abc}', True),
        ('{repo: ../../elsewhere, commit: abc}', True),
        ('{tarball: /elsewhere/x.tgz}', True),
        ("{tarball: 'https://registry.npmjs.org/x/-/x-1.0.0.tgz'}", False),
        ("{repo: 'https://github.com/a/b.git', commit: abc}", False),
        ('{tarball: codeload.github.com/a/b/tar.gz/abc}', False),
    ],
)
def test_lockfile_local_repo_and_tarball_paths_are_checked(resolution, refused):
    lock = f'packages:\n  x@1.0.0:\n    resolution: {resolution}\n'
    if refused:
        with pytest.raises(app_build.BuildFailure):
            app_build._refuse_lockfile_paths(lock)
    else:
        app_build._refuse_lockfile_paths(lock)


def test_patched_dependency_paths_are_checked():
    lock = 'patchedDependencies:\n  x@1.0.0:\n    hash: abc\n    path: ../../x.patch\n'
    with pytest.raises(app_build.BuildFailure):
        app_build._refuse_lockfile_paths(lock)
    app_build._refuse_lockfile_paths('patchedDependencies:\n  x@1.0.0:\n    hash: abc\n    path: patches/x.patch\n')


@pytest.mark.asyncio
@pytest.mark.parametrize('mode', ['missing', 'escaping', 'second-run'])
async def test_install_lockfile_is_checked_before_typecheck_and_bundle(monkeypatch, build_store, toolchain, mode):
    """The lockfile each install run wrote is checked for out-of-tree paths, and a
    missing one fails closed — before the next run, the typecheck or the bundle.
    """
    rail = _FakeRail(_app_source_zip(), {'status': 'queued', 'attempt': 0})
    rail.install(monkeypatch)
    await _seed_zip(rail.zip_bytes)
    fake = _FakeExec()
    if mode == 'missing':
        fake.write_lock = False
    else:

        def escaping_install(cwd):
            if mode == 'second-run' and '--lockfile-only' in fake.calls[-1]['argv']:
                return  # the resolve-only run leaves the fake's clean lockfile
            with open(os.path.join(cwd, 'pnpm-lock.yaml'), 'w', encoding='utf-8') as handle:
                handle.write(
                    "lockfileVersion: '9.0'\npackages:\n  evil@1.0.0:\n    resolution: {directory: ../../outside, type: directory}\n"
                )

        fake.install_hook = escaping_install
    monkeypatch.setattr(app_build, '_exec', fake)

    worker = AppBuildWorker(server=None)
    await worker._run_job('org1', 'acme.brandy', 1)

    final = rail.stamps[-1]
    assert (final['status'], final['phase']) == ('failed', 'install')
    installs = [c['argv'] for c in fake.calls if 'install' in c['argv']]
    assert len(installs) == (2 if mode == 'second-run' else 1) and '--lockfile-only' in installs[0]
    assert not any(any('tsc' in str(a) for a in c['argv']) or 'build' in c['argv'] for c in fake.calls)


@pytest.mark.asyncio
async def test_both_install_runs_share_one_deadline(monkeypatch, build_store, toolchain):
    """The install limit is the phase's: the second run gets what the first one left."""
    rail = _FakeRail(_app_source_zip(), {'status': 'queued', 'attempt': 0})
    rail.install(monkeypatch)
    await _seed_zip(rail.zip_bytes)
    fake = _FakeExec()
    fake.install_hook = lambda _cwd: time.sleep(1.1)
    monkeypatch.setattr(app_build, '_exec', fake)
    monkeypatch.setitem(app_build._PHASE_TIMEOUTS, 'install', 60)
    await AppBuildWorker(server=None)._run_job('org1', 'acme.brandy', 1)
    first, second = [c['timeout'] for c in fake.calls if 'install' in c['argv']]
    assert first <= 60 and second < first


@pytest.mark.asyncio
@pytest.mark.parametrize('name', ['pnpm-lock.yaml', 'pnpm-workspace.yaml'])
async def test_a_file_that_is_not_utf8_fails_the_build_not_the_platform(monkeypatch, build_store, toolchain, name):
    """The developer's file is at fault: the job ends with the reason and is not queued again."""
    buf = io.BytesIO(_app_source_zip())
    with zipfile.ZipFile(buf) as archive:
        files = {item: archive.read(item) for item in archive.namelist()}
    files[name] = b'# caf\xe9\n'
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as archive:
        for item, content in files.items():
            archive.writestr(item, content)
    rail, fake = await _run_capturing(monkeypatch, buf.getvalue())
    final = rail.stamps[-1]
    assert (final['status'], final['phase']) == ('failed', 'materialize')
    assert not fake.calls
    home = build_store / 'orgs' / 'org1' / 'files' / '.deployments' / 'acme.brandy' / 'v000001-abcdef12'
    assert f'{name} is not valid UTF-8' in (home / 'build.log').read_text(encoding='utf-8')


@pytest.mark.asyncio
async def test_packed_lockfile_with_an_escaping_path_fails_in_materialize(monkeypatch, build_store, toolchain):
    """The same check on the PACKED lockfile (before install) reports materialize."""
    lock = (
        "lockfileVersion: '9.0'\n"
        'packages:\n  evil@1.0.0:\n    resolution: {directory: ../../outside, type: directory}\n'
    )
    rail = _FakeRail(_app_source_zip(with_lock=True, lock_text=lock), {'status': 'queued', 'attempt': 0})
    rail.install(monkeypatch)
    await _seed_zip(rail.zip_bytes)
    fake = _FakeExec()
    monkeypatch.setattr(app_build, '_exec', fake)
    await AppBuildWorker(server=None)._run_job('org1', 'acme.brandy', 1)
    final = rail.stamps[-1]
    assert (final['status'], final['phase']) == ('failed', 'materialize')
    assert not any('install' in c['argv'] for c in fake.calls)


@pytest.mark.asyncio
async def test_job_builds_an_app_that_links_its_own_subfolder(monkeypatch, build_store, toolchain):
    """An in-tree ``link:`` dependency is not refused."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as archive:
        manifest = {'name': 'brandy-ui', 'dependencies': {'mylib': 'link:./vendor/mylib'}}
        archive.writestr('apps/brandy-ui/package.json', json.dumps(manifest))
    rail, _fake = await _run_capturing(monkeypatch, buf.getvalue())
    assert rail.stamps[-1]['status'] == 'ok'


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'where,reason',
    [('asset', 'resolves outside the app'), ('output', 'links outside the output directory')],
)
async def test_harvest_refuses_a_file_that_links_out_of_its_tree(
    monkeypatch, build_store, toolchain, tmp_path, where, reason
):
    """Neither a manifest asset nor a build output file is followed out of its tree: the job fails in harvest
    and stores no dist/.
    """
    outside = tmp_path / 'outside.txt'
    outside.write_text('elsewhere', encoding='utf-8')

    def linking(ws_dir):
        rel = ('ws', 'apps', 'brandy-ui', 'icon.svg') if where == 'asset' else ('.out', 'leak.txt')
        link = os.path.join(os.path.dirname(ws_dir), *rel)
        os.makedirs(os.path.dirname(link), exist_ok=True)
        if os.path.lexists(link):
            os.remove(link)
        try:
            os.symlink(str(outside), link)
        except OSError:
            if os.name != 'nt':
                raise
            pytest.skip('Windows refused a file symlink (no privilege)')

    rail, _fake = await _run_capturing(monkeypatch, _app_source_zip(), inspect=linking)
    final = rail.stamps[-1]
    assert (final['status'], final['phase']) == ('failed', 'harvest')
    home = build_store / 'orgs' / 'org1' / 'files' / '.deployments' / 'acme.brandy' / 'v000001-abcdef12'
    assert reason in (home / 'build.log').read_text(encoding='utf-8')
    assert not (home / 'dist').exists()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'entry,text',
    [
        ('pnpm-workspace.yaml', 'overrides:\n  ' + '{a: ' * 400 + 'x' + '}' * 400 + '\n'),
        ('package.json', '{"dependencies": ' + '{"a":' * 100000 + '1' + '}' * 100000 + '}'),
    ],
    ids=['workspace-yaml', 'package-json'],
)
async def test_deeply_nested_upload_file_is_a_build_failure_not_a_retry(
    monkeypatch, build_store, toolchain, entry, text
):
    """Deep nesting in an uploaded file fails the build in materialize; it is not requeued as a platform failure."""
    rail, _fake = await _run_capturing(monkeypatch, _hardening_zip({entry: text}))
    final = rail.stamps[-1]
    assert (final['status'], final['phase']) == ('failed', 'materialize')
