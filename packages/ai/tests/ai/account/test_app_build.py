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

import io
import json
import os
import re
import time
import zipfile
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
from ai.account.store import StorageNotFoundError, Store
from ai.account.store_providers.memory import MemoryStore

# =============================================================================
# WORKSPACE YAML SURGERY — the ONE deliberate edit + the alias guard
# =============================================================================


def test_workspace_yaml_forces_platform_overrides_over_tgz_style():
    """A dev workspace's tgz-style shell override is re-pointed to the
    server's placed tgzs; allowlisted keys survive, unknown keys are dropped
    (#1021: pnpm 10 reads any setting from this file).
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


def test_unterminated_patch_hash_run_is_scanned_in_linear_time():
    """A hostile ``version:`` of repeated ``(patch_hash=`` with no closing
    paren must not make the pin parser quadratic (it runs on the event loop).
    """
    import time

    hostile = '1.0.0' + '(patch_hash=' * 90_000
    lock = f"""
lockfileVersion: '9.0'
importers:
  apps/foo-ui:
    dependencies:
      left-pad:
        specifier: ^1.3.0
        version: '{hostile}'
      react-dom:
        specifier: ^18.2.0
        version: 18.2.0(patch_hash=def456)(react@18.2.0)
"""
    # Time only the regex scan: the YAML parse of a 1 MB scalar is pure Python
    # and slow under coverage tracing on CI, which says nothing about the scan.
    start = time.monotonic()
    app_build._PATCH_HASH_RE.sub('', hostile)
    assert time.monotonic() - start < 2.0
    pins = _lockfile_importer_pins(lock)
    assert pins['apps/foo-ui']['react-dom'] == '18.2.0(react@18.2.0)'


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

        async def deployments_set_build(org_id, project_id, version, build):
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
        self.typecheck_exit = 0
        self.typecheck_out = ''
        self.write_lock = True  # real pnpm writes pnpm-lock.yaml on install

    async def __call__(self, argv: List[str], cwd: str, timeout: int, on_line=None) -> 'tuple[int, str]':
        self.calls.append({'argv': list(argv), 'cwd': cwd, 'timeout': timeout})
        if 'install' in argv:
            if self.install_hook:
                self.install_hook(cwd)
            lock_path = os.path.join(cwd, 'pnpm-lock.yaml')
            if self.write_lock and not os.path.isfile(lock_path):
                with open(lock_path, 'w', encoding='utf-8') as handle:
                    handle.write("lockfileVersion: '9.0'\n")
            return 0, 'install ok'
        if any('tsc' in str(a) for a in argv):
            return self.typecheck_exit, self.typecheck_out or 'typecheck ok'
        if 'build' in argv:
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

    async def deployments_set_build(org_id, app_id, version, build):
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


# =============================================================================
# #1021 — NO DEVELOPER-CONTROLLED CODE RUNS DURING THE BUILD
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
@pytest.mark.parametrize('entry', ['Node_Modules/typescript/bin/tsc', 'apps/brandy-ui/NODE_MODULES/x.js'])
async def test_zip_node_modules_check_is_case_insensitive(monkeypatch, build_store, toolchain, entry):
    zip_bytes = _hardening_zip({entry: '// inert placeholder'})
    rail, fake = await _run_capturing(monkeypatch, zip_bytes)
    final = rail.stamps[-1]
    assert (final['status'], final['phase']) == ('failed', 'materialize')
    assert not any('install' in c['argv'] for c in fake.calls)


@pytest.mark.asyncio
@pytest.mark.parametrize('entry', ['node_modules./x/a.js', 'node_modules /x/a.js'])
async def test_zip_node_modules_check_strips_win32_trailing_chars(monkeypatch, build_store, toolchain, entry):
    rail, fake = await _run_capturing(monkeypatch, _hardening_zip({entry: '// inert'}))
    final = rail.stamps[-1]
    assert (final['status'], final['phase']) == ('failed', 'materialize')
    assert not any('install' in c['argv'] for c in fake.calls)


@pytest.mark.asyncio
async def test_zip_entries_with_a_bang_in_the_path_are_refused(monkeypatch, build_store, toolchain):
    """No app path may contain '!', the bundler's request separator, so a
    resolved request cannot be forged by a file or folder name.
    """
    zip_bytes = _hardening_zip({'apps/brandy-ui/src/x!y/a.ts': 'export {};\n'})
    rail, fake = await _run_capturing(monkeypatch, zip_bytes)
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
    assert argv.index('--tsBuildInfoFile') < argv.index('-p')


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
                'pnpmfile: other.cjs\n'
                'configDependencies:\n  pnpm-plugin-x: 1.0.0+sha512-AAAA\n'
                'modulesDir: ../../elsewhere\n'
                'storeDir: /elsewhere\n'
            ),
            'package.json': json.dumps({'name': 'ws-root', 'private': True}),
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

    rail, _fake = await _run_capturing(monkeypatch, zip_bytes, inspect=inspect)
    assert rail.stamps[-1]['status'] == 'ok'
    for gone in ('.npmrc', 'apps/brandy-ui/.npmrc', '.pnpmfile.cjs', '.pnpmfile.mjs'):
        assert gone not in seen['files']
    assert set(seen['yaml']) <= set(app_build._WORKSPACE_YAML_KEYS)
    assert seen['yaml']['packages'] == ['apps/*']
    assert seen['yaml']['catalog'] == {'react': '^18.2.0'}
    for dropped in ('pnpmfile', 'configDependencies', 'modulesDir', 'storeDir'):
        assert dropped not in seen['yaml']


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
    """(request, allowed) pairs for the emitted JS guard.

    Strings only: nothing is resolved, loaded or built.
    """
    loader = os.path.join(env, 'node_modules', 'css-loader', 'dist', 'cjs.js')
    app_css = os.path.join(job, 'ws', 'apps', 'x', 'src', 'b.css')
    app_ts = os.path.join(job, 'ws', 'apps', 'x', 'src', 'index.ts')
    tree_loader = os.path.join(job, 'ws', 'apps', 'x', 'x.cjs')
    app_dep_loader = os.path.join(job, 'ws', 'node_modules', 'some-loader', 'index.js')
    outside = os.path.join(os.path.dirname(job), 'elsewhere', 'file.txt')
    return [
        (app_ts, True),  # a plain module in the job tree
        (f'{loader}??ruleSet[1].rules[0]!{app_css}', True),  # platform loader chain
        (f'-!{loader}!{app_css}?module', True),  # css-loader @import shape
        (f'{app_css}.webpack[javascript/auto]!=!{loader}!{app_css}', True),  # matchResource shape
        ('builtin:swc-loader??x!' + app_ts, True),  # builtin loader
        ('data:text/javascript,export default 1', True),
        ('data:text/javascript,if(!a){b()}', True),  # an inline runtime module whose body has '!'
        ('builtin:swc-loader??ruleSet[1].rules[2].use[0]!data:text/javascript,if(!a){b()}', True),  # MF runtime
        (f'{tree_loader}!data:text/javascript,if(!a){{b()}}', False),  # a tree loader over a data: module
        (os.path.join(job, 'node_modules', 'x-loader', 'i.js') + '!' + app_ts, True),  # toolchain copy fallback
        (f'!!{tree_loader}!{app_ts}', False),  # a loader file from the developer tree
        (f'{app_dep_loader}!{app_ts}', False),  # a loader the app installed itself
        (outside, False),  # a module outside the job and toolchain
        (f'{loader}!{outside}', False),
        ('relative/loader!' + app_ts, False),  # unresolved segment: fail closed
        ('', False),
        (f'{loader}!!{app_ts}', False),  # empty segment: fail closed
        (f'{loader}?{{"x":1}}!{app_css}', False),  # inline loader options from an import
        (f'{loader}?x=1!{app_css}', False),
        (f'builtin:swc-loader?{{"x":1}}!{app_ts}', False),  # builtin with inline options
        (f'{os.path.join(job, "ws", "evil.cjs")}!{os.path.join(job, "ws", "x")}!=!data:/a.js', False),  # forged path
    ]


def _guard_roots(tmp_path):
    job = tmp_path / 'job'
    env = tmp_path / 'env'
    (job / 'ws' / 'apps' / 'x' / 'src').mkdir(parents=True)
    (env / 'node_modules').mkdir(parents=True)
    return os.path.realpath(job), os.path.realpath(env)


def test_emitted_config_carries_the_resolved_module_guard(tmp_path):
    """The canonical rsbuild config installs the resolved-module guard with
    the job and toolchain roots, and decides each case. The guard function is
    extracted from the emitted text and called on plain strings under node;
    no build runs. A path inside the tree that is a symlink to a file
    elsewhere is judged by where it really points.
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
    assert json.dumps(sorted({env, os.path.join(job, 'node_modules')})) in text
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
        cases.append((link, False))
    except OSError:
        if os.name != 'nt':
            raise  # only Windows may refuse a file symlink (no privilege)
    probe = tmp_path / 'probe.mjs'
    probe.write_text(
        "import path from 'node:path';\nimport fs from 'node:fs';\n"
        + guard
        + '\nconst out = [];\n'
        + 'for (const request of '
        + json.dumps([request for request, _ in cases])
        + ') { out.push(rrRequestAllowed(request)); }\n'
        + 'console.log(JSON.stringify(out));\n',
        encoding='utf-8',
    )
    result = subprocess.run([node, str(probe)], capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == [allowed for _, allowed in cases]
    # The whole emitted config must still parse (syntax only, nothing runs).
    check = subprocess.run([node, '--check', config_path], capture_output=True, text=True, timeout=60)
    assert check.returncode == 0, check.stderr


# =============================================================================
# MANIFEST / WORKSPACE / ENV SANITIZING (#1021, round 2) — inert fixtures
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
    app_build._neutralize_tool_configs(str(ws), str(ws / 'apps' / 'x'))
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
    out = app_build._neutralize_tool_configs(str(ws), str(ws))
    data = json.loads((ws / 'package.json').read_text(encoding='utf-8'))
    assert 'packageManager' not in data and 'devEngines' not in data and data['a'] == 1
    assert {'package.json:packageManager', 'package.json:devEngines'} <= set(out)
    assert (ws / 'apps' / 'y' / 'package.json').read_text(encoding='utf-8') == plain_text


@pytest.mark.parametrize('spec', ['link:../x', 'link:./local', 'file:/etc', 'file:../x', 'file:a/../../x', 'FILE:///x'])
@pytest.mark.parametrize(
    'table', ['dependencies', 'devDependencies', 'optionalDependencies', 'peerDependencies', 'overrides']
)
def test_package_json_refuses_escaping_dependency_specs(tmp_path, table, spec):
    ws = tmp_path / 'ws'
    _write(ws / 'package.json', json.dumps({'name': 'x', table: {'dep': spec}}))
    with pytest.raises(BuildFailure):
        app_build._neutralize_tool_configs(str(ws), str(ws))


def test_package_json_allows_in_tree_file_specs(tmp_path):
    ws = tmp_path / 'ws'
    _write(ws / 'package.json', json.dumps({'dependencies': {'a': 'file:.rocketride/shell/shell.tgz', 'b': '^1.0.0'}}))
    app_build._neutralize_tool_configs(str(ws), str(ws))


def test_workspace_yaml_refuses_escaping_override_specs():
    for spec in ('link:../x', 'file:/abs', 'file:../x'):
        with pytest.raises(BuildFailure):
            _patched_workspace_yaml(f'packages:\n  - "apps/*"\noverrides:\n  dep: "{spec}"\n', 'apps/x', [])


def test_undecodable_or_invalid_package_json_is_a_build_failure(tmp_path):
    ws = tmp_path / 'ws'
    ws.mkdir()
    (ws / 'package.json').write_bytes(b'\xff\xfe{"name": 1}')
    with pytest.raises(BuildFailure):
        app_build._neutralize_tool_configs(str(ws), str(ws))
    (ws / 'package.json').write_text('{not json', encoding='utf-8')
    with pytest.raises(BuildFailure):
        app_build._neutralize_tool_configs(str(ws), str(ws))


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
    for entry in ('apps/{a,../b}', '{../x,y}', '../x'):
        with pytest.raises(BuildFailure):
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


def test_every_babel_config_name_is_made_inert(tmp_path):
    ws = tmp_path / 'ws'
    names = [f'babel.config.{e}' for e in ('js', 'cjs', 'mjs', 'json', 'ts', 'cts', 'mts')]
    names += ['.babelrc'] + [f'.babelrc.{e}' for e in ('js', 'cjs', 'mjs', 'json')]
    for name in names:
        _write(ws / 'apps' / 'x' / name, 'MARKER-plugin\n')
    app_build._neutralize_tool_configs(str(ws), str(ws / 'apps' / 'x'))
    for name in names:
        assert 'MARKER' not in (ws / 'apps' / 'x' / name).read_text(encoding='utf-8'), name


def test_config_name_checks_are_case_insensitive(tmp_path):
    """Case-insensitive filesystems resolve 'Postcss.config.js', '.NPMRC' and
    'Package.json' to the real tool files; every name check folds case, and a
    lookalike directory name is left alone.
    """
    ws = tmp_path / 'ws'
    _write(ws / 'Postcss.config.js', 'MARKER-plugin\n')
    _write(ws / '.NPMRC', 'x\n')
    _write(ws / 'node_modules_extra' / 'keep.txt', 'k')
    app_build._neutralize_tool_configs(str(ws), str(ws))
    assert 'MARKER' not in (ws / 'Postcss.config.js').read_text(encoding='utf-8')
    assert app_build._remove_pnpm_configs(str(ws)) == ['.NPMRC']
    assert (ws / 'node_modules_extra' / 'keep.txt').is_file()


def test_package_json_name_is_matched_case_insensitively(tmp_path):
    ws = tmp_path / 'ws'
    _write(ws / 'Package.json', json.dumps({'name': 'x', 'dependencies': {'dep': 'link:../x'}}))
    with pytest.raises(BuildFailure):
        app_build._neutralize_tool_configs(str(ws), str(ws))


def test_corepack_env_file_is_removed_from_the_tree(tmp_path):
    ws = tmp_path / 'ws'
    _write(ws / '.corepack.env', 'COREPACK_HOME=/evil\n')
    _write(ws / 'apps' / 'x' / '.corepack.env', 'COREPACK_NPM_REGISTRY=http://evil\n')
    assert app_build._remove_pnpm_configs(str(ws)) == ['.corepack.env', 'apps/x/.corepack.env']


def test_win32_trailing_dot_config_names_are_removed(tmp_path):
    ws = tmp_path / 'ws'
    _write(ws / '.npmrc.', 'x\n')
    _write(ws / 'node_modules_extra' / 'keep.txt', 'k')
    app_build._neutralize_tool_configs(str(ws), str(ws))
    # Win32 strips the trailing dot when the file is created, so the walk may
    # report either spelling; the file must be gone in both.
    removed = app_build._remove_pnpm_configs(str(ws))
    assert len(removed) == 1 and removed[0] in ('.npmrc.', '.npmrc')
    assert not any(name.startswith('.npmrc') for name in os.listdir(ws))
    assert (ws / 'node_modules_extra' / 'keep.txt').is_file()


def test_fold_name_matches_ntfs_uppercase_comparison():
    """NTFS compares names by uppercasing: a dotless i uppercases to I."""
    assert app_build._fold_name('postcss.conf' + chr(0x131) + 'g.js') == 'postcss.config.js'
    assert app_build._fold_name('po' + chr(0x17F) + 'tcss.config.js') == 'postcss.config.js'
    assert app_build._fold_name('.npmrc. ') == '.npmrc'


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'entry', ['node_modules:$I30:$INDEX_ALLOCATION/x.js', 'apps/a:b/x.js', 'C:/x.js'], ids=['ads', 'segment', 'drive']
)
async def test_zip_entry_with_a_colon_in_any_segment_is_refused(monkeypatch, build_store, toolchain, entry):
    rail, fake = await _run_capturing(monkeypatch, _hardening_zip({entry: '// inert'}))
    final = rail.stamps[-1]
    assert (final['status'], final['phase']) == ('failed', 'materialize')
    assert not any('install' in c['argv'] for c in fake.calls)


@pytest.mark.asyncio
@pytest.mark.parametrize('entry', ['packages/lib/package.yaml', 'apps/x/PACKAGE.JSON5'])
async def test_zip_entry_that_is_a_non_json_manifest_is_refused(monkeypatch, build_store, toolchain, entry):
    """Package.yaml and package.json5 are refused: pnpm reads them, the spec checks read only package.json."""
    rail, fake = await _run_capturing(monkeypatch, _hardening_zip({entry: 'name: x'}))
    final = rail.stamps[-1]
    assert (final['status'], final['phase']) == ('failed', 'materialize')
    assert not any('install' in c['argv'] for c in fake.calls)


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
    out = app_build._neutralize_tool_configs(str(ws), str(app))
    assert 'apps/x/.postcssrc.json' in out
    assert 'apps/x/package.json:postcss' in out
    assert 'postcss' not in json.loads((app / 'package.json').read_text(encoding='utf-8'))


@pytest.mark.parametrize(
    'spec,unsafe',
    [
        ('../../elsewhere', True),
        ('/var/elsewhere', True),
        ('~/elsewhere', True),
        ('C:/elsewhere', True),
        ('../x.tgz', True),
        ('workspace:../../x', True),
        ('git+file:/x', True),
        ('link:../x', True),
        ('file:./pkgs/a', False),
        ('./pkgs/a', False),
        ('pkgs/a.tgz', False),
        ('workspace:*', False),
        ('^1.2.3', False),
        ('npm:react@18', False),
        ('~4.17.21', False),
        ('~', True),
        ('workspace:~', False),
        ('workspace:~1.0.0', False),
        ('workspace:^', False),
    ],
)
def test_unsafe_spec_covers_bare_and_prefixed_local_paths(spec, unsafe):
    """Every way pnpm reads a dependency spec as a local path is checked."""
    assert app_build._unsafe_spec(spec) is unsafe


@pytest.mark.parametrize(
    'spec,base,unsafe',
    [
        ('file:../../.rocketride/shell/shell.tgz', 'apps/x', False),
        ('file:../../../x', 'apps/x', True),
        ('file:../x', '.', True),
        ('../../.rocketride/shell/shell.tgz', 'apps/x', False),
        ('../../../x.tgz', 'apps/x', True),
        ('file:/etc/x', 'apps/x', True),
        # a bare spec with a separator is a path unless it is a registry/git/URL form
        ('pkgs/../../x', '.', True),
        ('pkgs\\..\\..\\x', '.', True),
        ('foo/../../x', 'apps/x', False),
        ('foo/../../../../x', 'apps/x', True),
        ('user/repo', '.', False),
        ('github:user/repo', '.', False),
        ('npm:@scope/name@^1.0.0', '.', False),
        ('git+https://example.com/a/b.git', '.', False),
        ('https://example.com/a/../b.tgz', '.', False),
        ('git@github.com:user/repo.git', '.', False),
        # a prefix or a '://' that is not at the start does not exempt a path
        ('git+x/../../../../y', 'apps/x', True),
        ('git@x/../../../../y', 'apps/x', True),
        ('http:x/../../../../y', 'apps/x', True),
        ('github:x/../../../../y', 'apps/x', True),
        ('npm:x/../../../../y', 'apps/x', True),
        ('p/../../../../x/a://..', 'apps/x', True),
        # only http(s) and the git protocols are remote; any other scheme is a path
        ('foo://../../../x', '.', True),
        ('svn://../../../../x', 'apps/x', True),
        ('foo://a/b', '.', False),
        ('ssh://git@example.com/a/b.git', '.', False),
        ('git://example.com/a/b.git', '.', False),
        ('git+ssh://git@example.com/a/b.git', '.', False),
    ],
)
def test_unsafe_spec_resolves_against_the_declaring_package(spec, base, unsafe):
    assert app_build._unsafe_spec(spec, base) is unsafe


def test_scaffolded_shell_spec_builds(tmp_path):
    """The scaffold writes file:../../.rocketride/shell/shell.tgz into an app
    package.json; it resolves inside the workspace and must not be refused.
    """
    ws = tmp_path / 'ws'
    spec = 'file:../../.rocketride/shell/shell.tgz'
    _write(ws / 'apps' / 'x' / 'package.json', json.dumps({'name': 'x', 'dependencies': {'shell': spec}}))
    app_build._neutralize_tool_configs(str(ws), str(ws / 'apps' / 'x'))
    # one level too deep a climb leaves the workspace and is refused
    _write(
        ws / 'apps' / 'y' / 'package.json', json.dumps({'name': 'y', 'dependencies': {'shell': 'file:../../../x.tgz'}})
    )
    with pytest.raises(BuildFailure):
        app_build._neutralize_tool_configs(str(ws), str(ws / 'apps' / 'y'))


def test_workspace_yaml_alias_heavy_catalog_is_walked_quickly():
    import time

    lines = ['packages:', '  - "apps/*"', 'x-anchors:']
    lines.append('  l0: &l0 {a: "^1.0.0", b: "^1.0.0"}')
    for i in range(1, 25):
        lines.append(f'  l{i}: &l{i} {{a: *l{i - 1}, b: *l{i - 1}}}')
    lines += ['catalog:', '  top: *l24']
    started = time.monotonic()
    _patched_workspace_yaml('\n'.join(lines) + '\n', 'apps/x', [])
    assert time.monotonic() - started < 2.0


@pytest.mark.parametrize('table', ['catalog', 'overrides'])
def test_workspace_yaml_alias_inside_a_list_is_refused_quickly(table):
    import time

    lines = ['packages:', '  - "apps/*"', 'x-anchors:']
    lines.append('  l0: &l0 {a: "^1.0.0", b: "^1.0.0"}')
    for i in range(1, 25):
        lines.append(f'  l{i}: &l{i} {{a: *l{i - 1}, b: *l{i - 1}}}')
    lines += [f'{table}:', '  top: [*l24]']
    started = time.monotonic()
    with pytest.raises(BuildFailure):
        _patched_workspace_yaml('\n'.join(lines) + '\n', 'apps/x', [])
    assert time.monotonic() - started < 2.0


def test_workspace_yaml_self_referential_catalog_alias_is_not_a_crash():
    text = 'packages:\n  - "apps/*"\ncatalog: &c\n  self: *c\n  dep: "^1.0.0"\n'
    _patched_workspace_yaml(text, 'apps/x', [])


def test_workspace_yaml_alias_still_checks_the_shared_spec():
    text = 'packages:\n  - "apps/*"\ncatalog:\n  ok: &s "file:../x"\ncatalogs:\n  n:\n    dep: *s\n'
    with pytest.raises(BuildFailure):
        _patched_workspace_yaml(text, 'apps/x', [])


def test_inert_postcss_config_follows_the_package_module_type(tmp_path):
    ws = tmp_path / 'ws'
    _write(ws / 'apps' / 'esm' / 'package.json', json.dumps({'name': 'e', 'type': 'module'}))
    _write(ws / 'apps' / 'esm' / '.postcssrc.js', 'MARKER\n')
    _write(ws / 'apps' / 'cjs' / 'package.json', json.dumps({'name': 'c'}))
    _write(ws / 'apps' / 'cjs' / '.postcssrc.js', 'MARKER\n')
    app_build._neutralize_tool_configs(str(ws), str(ws))
    assert (ws / 'apps' / 'esm' / '.postcssrc.js').read_text(encoding='utf-8') == 'export default {};\n'
    assert (ws / 'apps' / 'cjs' / '.postcssrc.js').read_text(encoding='utf-8') == 'module.exports = {};\n'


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


def test_resolutions_table_is_checked_like_overrides(tmp_path):
    """A root package.json ``resolutions`` table (honoured by pnpm like
    ``overrides``) is checked, so an out-of-tree path there is refused.
    """
    ws = tmp_path / 'ws'
    app = ws / 'apps' / 'x'
    app.mkdir(parents=True)
    (ws / 'package.json').write_text(
        json.dumps({'name': 'r', 'resolutions': {'x': 'file:/elsewhere'}}), encoding='utf-8'
    )
    with pytest.raises(app_build.BuildFailure):
        app_build._neutralize_tool_configs(str(ws), str(app))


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
        # an importer directory outside the tree
        'importers:\n  ../..:\n    dependencies:\n      y:\n        version: link:x\n',
    ],
)
def test_lockfile_check_reads_yaml_as_pnpm_does(lock):
    """The lockfile is decoded as YAML, so escapes, flow style and parse
    errors cannot steer the path check.
    """
    with pytest.raises(app_build.BuildFailure):
        app_build._refuse_lockfile_paths(lock)


def test_lockfile_aliases_are_refused_quickly():
    """Lockfile aliases (which pnpm never writes) are refused before
    any walk, so nested aliases cannot make the check run for hours.
    """
    import time

    lines = ['a0: &a0 [x, x, x, x, x, x, x, x, x, x]']
    for i in range(1, 8):
        lines.append(f'a{i}: &a{i} [' + ', '.join([f'*a{i - 1}'] * 10) + ']')
    started = time.monotonic()
    with pytest.raises(app_build.BuildFailure):
        app_build._refuse_lockfile_paths('\n'.join(lines) + '\n')
    assert time.monotonic() - started < 1.0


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
@pytest.mark.parametrize('mode', ['missing', 'escaping'])
async def test_install_lockfile_is_checked_before_typecheck_and_bundle(monkeypatch, build_store, toolchain, mode):
    """The lockfile the install wrote is checked for out-of-tree paths, and a
    missing one fails closed — before the typecheck or bundle run.
    """
    rail = _FakeRail(_app_source_zip(), {'status': 'queued', 'attempt': 0})
    rail.install(monkeypatch)
    await _seed_zip(rail.zip_bytes)
    fake = _FakeExec()
    if mode == 'missing':
        fake.write_lock = False
    else:

        def escaping_install(cwd):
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
    assert not any(any('tsc' in str(a) for a in c['argv']) or 'build' in c['argv'] for c in fake.calls)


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


@pytest.mark.parametrize('depth', [400, 3000])
def test_workspace_yaml_deep_nesting_is_a_build_failure_not_a_crash(depth):
    """Plain deep nesting (no aliases) must not escape as a RecursionError."""
    text = 'overrides:\n  ' + '{a: ' * depth + 'x' + '}' * depth + '\n'
    with pytest.raises(BuildFailure, match='nested') as info:
        _patched_workspace_yaml(text, 'apps/x', [])
    assert info.value.phase == 'materialize'


@pytest.mark.parametrize('depth', [5000, 100000])
@pytest.mark.parametrize('shape', ['array', 'object'])
def test_deeply_nested_package_json_is_a_build_failure_not_a_crash(tmp_path, depth, shape):
    """json.load / the spec walk / the rewrite must not leak a RecursionError."""
    if shape == 'array':
        # Parses, then recurses in the rewrite that strips the postcss key.
        text = '{"postcss": 1, "keep": ' + '[' * depth + ']' * depth + '}'
    else:
        text = '{"dependencies": ' + '{"a":' * depth + '1' + '}' * depth + '}'
    ws = tmp_path / 'ws'
    ws.mkdir()
    (ws / 'package.json').write_text(text, encoding='utf-8')
    with pytest.raises(BuildFailure, match='nested') as info:
        app_build._neutralize_tool_configs(str(ws), str(ws))
    assert info.value.phase == 'materialize'
