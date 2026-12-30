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

"""The app BUILD WORKER — compiles a deployed app's source into its servable
``dist/`` tree.

An app deploy (``rrext_deploy add``, kind:'app') lands SOURCE in the store:
``.deployments/<app_id>/v<N>-<sha8>/bundle/`` (the retained transport zip)
and ``.../source/`` (unpacked, for review browsing). This worker turns that
into ``.../dist/`` — the tree entry minting serves — and tracks the whole
lifecycle in the rail row's ``metadata.build`` (the row IS the job record;
no job table exists). Deploy is the ONLY trigger; there is no developer-side
manual kick (immutable source + pinned platform bundler reproduce the same
result, so re-running a failed user build is pointless — sys.app ops
re-kicks arrive with the admin surface).

The store (S3-backed in production) is the system of record only — the
toolchain never touches it. Each job:

  MATERIALIZE  one store fetch of the retained zip -> local scratch
               workspace (entries under node_modules, paths holding '!' and
               package.yaml/package.json5 manifests refused); .npmrc,
               pnpmfile, .swcrc, browserslist and .corepack.env files
               removed; postcss/babel config files emptied, config keys
               stripped from every package.json; out-of-tree paths refused
               in the packed lockfile; the server's OWN
               shell/rocketride tgzs placed at the override paths; the
               scratch workspace yaml reduced to an allowlist, the root
               package.json's pnpm settings folded in, platform overrides
               FORCED (a minimal one generated when the pack carried none);
               the canonical rsbuild config emitted OUTSIDE the app dir so
               user devDep toolchains can never capture its imports
  INSTALL      two pnpm runs, both --ignore-scripts --ignore-pnpmfile
               --prefer-offline (package-manager version switching off).
               The first resolves only (--no-frozen-lockfile
               --lockfile-only), unfiltered, with a store inside the job
               directory. The second installs with --frozen-lockfile,
               filtered to the packed importers — devDependencies
               INCLUDED (the user's @types feed the typecheck gate). The
               lockfile is checked for out-of-tree paths after each run;
               post-install lockfile drift diff
  TYPECHECK    the PLATFORM's baked tsc over the user's tsconfig and @types
               (_TSC_FLAGS resets the tsconfig options that write files or
               print file lists and traces)
  BUNDLE       the PLATFORM's rsbuild + Module Federation (the artifact
               format is a runtime contract with the shell — never the
               user's bundler), run with ``--no-env``: no .env file is
               ever loaded into the bundle; _RESOLVED_GUARD_JS limits the
               loaders and modules it accepts
  HARVEST      dist tree + manifest-referenced assets (icon/readme) ->
               store dist/ (a file that links out of its tree is refused);
               full output -> build.log
  FINALIZE     metadata.build ok|failed (review state is NEVER touched — a
               failed build stays 'private' on the rail), deploy event,
               account refresh for the deployer

These steps narrow what an upload can make the build load or run. They are
not a sandbox: tsc and the bundler run with the engine's own file access.
"""

import asyncio
import glob
import hashlib
import json
import os
import posixpath
import re
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time
import uuid
import weakref
from typing import Any, Dict, List, Optional, Tuple

from rocketlib import debug, error

from ai.account.deployment_backend import BuildWriteRefused, artifact_content_dir, build_fingerprint
from ai.account.file_store import _clean_segment, _path_segments

# =============================================================================
# CONFIGURATION — env knobs, phase timeouts, toolchain pins
# =============================================================================

# How many builds run concurrently. Builds are memory-hungry (rspack peaks
# at 1-2 GB) against a pod limit shared with the engine — default serial.
_CONCURRENCY = max(1, int(os.environ.get('RR_BUILD_CONCURRENCY', '1') or 1))

# Per-phase timeouts (seconds), each generous and individually overridable —
# a hung registry fails as "install timeout" instead of eating the bundler's
# budget. Tree-killed on expiry.
_PHASE_TIMEOUTS = {
    'materialize': int(os.environ.get('RR_BUILD_TIMEOUT_MATERIALIZE_SECONDS', '600') or 600),
    'install': int(os.environ.get('RR_BUILD_TIMEOUT_INSTALL_SECONDS', '900') or 900),
    'typecheck': int(os.environ.get('RR_BUILD_TIMEOUT_TYPECHECK_SECONDS', '600') or 600),
    'bundle': int(os.environ.get('RR_BUILD_TIMEOUT_BUNDLE_SECONDS', '900') or 900),
    'harvest': int(os.environ.get('RR_BUILD_TIMEOUT_HARVEST_SECONDS', '600') or 600),
}

# `null`/`false` reset the tsconfig value: no build-info or trace file is
# written, and no file list, resolution trace or source line reaches the build
# log. (typescript < 5.6 reports TS5069 for tsBuildInfoFile without incremental.)
_TSC_FLAGS = (
    '--noEmit --pretty false --incremental false --composite false --tsBuildInfoFile null'
    ' --generateTrace null --listFiles false --explainFiles false --traceResolution false'
    ' --extendedDiagnostics false --diagnostics false'
).split()

# Bounded retry for INFRA-flavored failures only (store IO, spawn errors,
# signal kills). A positive nonzero tsc/rsbuild exit is the USER's to fix —
# immutable source under a pinned toolchain reproduces identically, so
# retrying it is pointless.
_MAX_ATTEMPTS = 2

# Bounds on the failure tail appended to build.log and the captured
# subprocess output (head+tail truncation). Error detail lives ONLY in the
# log file beside the version's artifacts — metadata.build carries status/
# phase/timestamps, never error text.
_MAX_ERRORS = 50
_MAX_ERROR_CHARS = 2000
_MAX_LOG_CAPTURE = 64 * 1024  # per end (head + tail)
_SUBPROCESS_BUFFER = 16 * 1024 * 1024  # mirrors CONST_SUBPROCESS_BUFFER_LIMIT

# Bounds on the HARVESTED dist/ tree. The source zip is quota'd at receipt,
# but the bundler's OUTPUT has no natural bound and the raw store write path
# enforces no quota — a pathological build must fail reasoned at harvest,
# never fill the store. Generous headroom over any legitimate app bundle.
_HARVEST_MAX_FILES = 4000
_HARVEST_MAX_FILE_BYTES = 64 * 1024 * 1024
_HARVEST_MAX_TOTAL_BYTES = 512 * 1024 * 1024

# Scratch dirs older than this are orphans (a crashed process's leftovers).
# The startup sweep deletes ONLY past this age: the scratch root is shared
# host temp, and a second engine process may be mid-build in its own dir —
# a live job's dir is always younger than the bar.
_SCRATCH_TTL_SECONDS = 24 * 3600

# Lease window for cross-replica build ownership fencing in metadata.build.owner.
# A live worker refreshes owner.heartbeatAt while building; another booting worker
# treats a 'building' row as owned while its heartbeat is within this window (and,
# on the same host, its process is still alive).
_OWNER_LEASE_SECONDS = max(60, int(os.environ.get('RR_BUILD_OWNER_LEASE_SECONDS', '300') or 300))
_OWNER_HEARTBEAT_SECONDS = max(5, min(60, _OWNER_LEASE_SECONDS // 4))

# The platform toolchain pins — kept in LOCKSTEP with the app scaffold
# (apps/shared/src/modules/appdev/templates.ts packageJson): the baked env
# these produce is the bundler the store's artifact contract is built with.
_TOOLCHAIN_PINS = {
    '@rsbuild/core': '~2.0.11',
    '@rsbuild/plugin-react': '~2.0.1',
    '@module-federation/rsbuild-plugin': '2.5.1',
    'typescript': '^5.3.0',
    'react-refresh': '^0.14.2',
    '@types/node': '^20.19.41',
    '@types/react': '^18.2.0',
    '@types/react-dom': '^18.2.0',
}

# The two platform packages, pinned via FORCED overrides in the scratch
# workspace yaml — never registry installs, always THIS server's artifacts,
# regardless of how (or whether) the user's workspace referenced them.
_SHELL_REL = '.rocketride/shell/shell.tgz'
_ROCKETRIDE_REL = '.rocketride/client/rocketride.tgz'

# The platform's css-loader inside the job's node_modules: the one loader file
# a request string may name (see _RESOLVED_GUARD_JS).
_CSS_LOADER_REL = ('@rsbuild', 'core', 'compiled', 'css-loader', 'index.js')

# Auto-loaded config files rsbuild would execute from the project tree —
# emptied at materialize (user JS must never run).
_NEUTRALIZED_CONFIGS = (
    # Every name postcss-load-config (rsbuild 2) searches — the JSON/YAML
    # forms load plugins BY NAME, so they are code too.
    '.postcssrc',
    *(f'.postcssrc.{ext}' for ext in ('json', 'yaml', 'yml', 'js', 'cjs', 'mjs', 'ts', 'cts', 'mts')),
    'postcss.config.js',
    'postcss.config.cjs',
    'postcss.config.mjs',
    'postcss.config.ts',
    'postcss.config.cts',
    'postcss.config.mts',
    'babel.config.js',
    'babel.config.cjs',
    '.babelrc',
    '.babelrc.js',
    '.babelrc.cjs',
)

# package.json keys REMOVED from every manifest: `postcss` is loader config
# (plugins by name); `browserslist` steers the transpiler's targets;
# `packageManager` and `devEngines` pin a package manager a Corepack shim would
# fetch and run. Of `pnpm` and `resolutions`, the root manifest's `resolutions`
# and _PNPM_SETTING_KEYS move to the scratch workspace yaml; the rest is dropped.
_NEUTRALIZED_PACKAGE_KEYS = ('postcss', 'pnpm', 'resolutions', 'browserslist', 'packageManager', 'devEngines')

# The browser targets of the generated rsbuild config; any developer
# browserslist (file or package.json key) is removed.
_BROWSERSLIST_DEFAULT = ('chrome >= 107', 'edge >= 107', 'firefox >= 104', 'safari >= 16')

# Developer files REMOVED from the tree before install: .npmrc can redirect
# pnpm's dirs and name a pnpmfile (code; --ignore-pnpmfile is the second lock);
# .swcrc loads SWC plugins by path; browserslist files steer targets; Corepack
# reads .corepack.env.
_REMOVED_CONFIG_FILES = (
    '.npmrc',
    '.pnpmfile.cjs',
    '.pnpmfile.mjs',
    '.swcrc',
    '.browserslistrc',
    'browserslist',
    '.corepack.env',
)

# The allowlisted settings pnpm 10 also reads from the root package.json
# `pnpm` field.
_PNPM_SETTING_KEYS = (
    'overrides',
    'peerDependencyRules',
    'allowedDeprecatedVersions',
    'ignoredOptionalDependencies',
    'supportedArchitectures',
    'neverBuiltDependencies',
    'ignoredBuiltDependencies',
)

# The pnpm-workspace.yaml keys that survive into the scratch workspace: layout
# and resolution only. Every other setting (pnpm 10 accepts any here: pnpmfile,
# configDependencies, modulesDir, storeDir, nodeOptions, ...) is dropped.
_WORKSPACE_YAML_KEYS = (
    'packages',
    'catalog',
    'catalogs',
    'autoInstallPeers',
    'strictPeerDependencies',
    'dedupePeerDependents',
    'resolutionMode',
    'linkWorkspacePackages',
    'preferWorkspacePackages',
    'injectWorkspacePackages',
    *_PNPM_SETTING_KEYS,
)

_REFUSED_MANIFESTS = frozenset({'package.yaml', 'package.json5'})


def _scratch_root() -> str:
    """The local scratch root builds materialize under (k8s: the emptyDir).

    Resolved to its FINAL (long) form: on Windows ``tempfile.gettempdir()``
    is routinely the 8.3 SHORT spelling (``RODCHR~1``), and pnpm resolves
    ``--filter ./path`` against the literal cwd while enumerating workspace
    projects at their long paths — short vs long never compares equal, so
    the filter silently matches NOTHING (exit 0, nothing installed).
    """
    return os.path.realpath(os.environ.get('RR_BUILD_SCRATCH_ROOT') or tempfile.gettempdir())


def _engine_dir() -> str:
    """The engine's install dir — static client tgzs and the env cache live here."""
    return os.path.dirname(os.path.realpath(sys.executable))


def _process_create_time(pid: int) -> Optional[float]:
    """Best-effort OS start timestamp for ``pid`` (used to detect PID reuse)."""
    if pid <= 0:
        return None
    try:
        import psutil

        return float(psutil.Process(pid).create_time())
    except Exception:
        return None


def _process_is_alive(pid: int, expected_create_time: Optional[float] = None) -> bool:
    """Return True when local OS process ``pid`` is still running the same incarnation."""
    if pid <= 0:
        return False
    try:
        import psutil

        proc = psutil.Process(pid)
        if proc.status() == psutil.STATUS_ZOMBIE:
            return False
        if expected_create_time is not None and abs(float(proc.create_time()) - expected_create_time) > 1.0:
            return False
        return True
    except Exception as exc:
        try:
            import psutil

            if isinstance(exc, psutil.NoSuchProcess):
                return False
            if isinstance(exc, psutil.AccessDenied):
                return True
        except Exception:
            pass
        if os.name != 'nt':
            try:
                os.kill(pid, 0)
                return True
            except ProcessLookupError:
                return False
            except PermissionError:
                return True
            except OSError:
                return False
        return False


def _rmtree(path: str) -> None:
    r"""Best-effort recursive delete for scratch trees, with two guarantees
    the plain ``shutil.rmtree(ignore_errors=True)`` call could not give:

    - Deletes past Windows' 260-char MAX_PATH via the extended-length
      (``\\?\``) spelling. Scratch entries routinely cross the ceiling
      (pnpm's ``.pnpm`` store names plus module-federation's dist depth
      measured ~290 chars with NO include roots), and a plain unlink then
      fails with a misleading WinError 3 that ``ignore_errors`` swallowed —
      the lingering ``app-build-*`` temp dirs.
    - NEVER follows links. pnpm materializes node_modules through junctions
      and hard links into its global store; walking through one would
      destroy the linked target. A link ROOT is removed as a link in place;
      links inside the tree are removed as links by ``shutil.rmtree``'s own
      no-descend contract (hard links just drop one name, never content).
    """
    try:
        st_res = os.stat(path, follow_symlinks=False)
        reparse = os.name == 'nt' and bool(getattr(st_res, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)
        if stat.S_ISLNK(st_res.st_mode) or reparse:
            # The root itself is a link/junction — remove the LINK, never
            # its target (directory links need rmdir, file symlinks unlink).
            if reparse or stat.S_ISDIR(st_res.st_mode):
                os.rmdir(path)
            else:
                os.unlink(path)
            return
    except OSError:
        return  # already gone (or unstatable) — nothing to clean
    target = path
    if os.name == 'nt' and not path.startswith('\\\\?\\'):
        target = ('\\\\?\\UNC\\' + path[2:]) if path.startswith('\\\\') else ('\\\\?\\' + path)
    shutil.rmtree(target, ignore_errors=True)


def _scrub_paths(text: str, roots: List[str]) -> str:
    """Strip caller-exposing filesystem detail from build-log text.

    The build runs in a server-local scratch dir whose ABSOLUTE path leaks
    host layout (user name, temp root, process id) into every tool line.
    The log is served to the developer, so before it is written each given
    root collapses to ``<build>`` (both separator spellings), then any
    surviving ``<drive>:\\Users\\<name>`` prefix collapses to ``<home>`` —
    workspace-relative paths stay readable, the host stays undescribed.
    """
    for root in roots:
        if not root:
            continue
        for variant in dict.fromkeys((root, root.replace('\\', '/'), root.replace('/', '\\'))):
            text = text.replace(variant, '<build>')
    return re.sub(r'[A-Za-z]:[\\/][Uu]sers[\\/][^\\/\s:;"\')\]]+', '<home>', text)


class BuildFailure(Exception):
    """A build phase failed for USER-visible reasons (no infra retry).

    Carries the phase and the bounded error rows appended to build.log's
    failure tail (never the DB — metadata.build holds no error text).
    """

    def __init__(self, phase: str, message: str, errors: Optional[List[Dict[str, str]]] = None):
        super().__init__(message)
        self.phase = phase
        self.errors = errors or [{'phase': phase, 'message': message[:_MAX_ERROR_CHARS]}]


class BuildInfraFailure(Exception):
    """A build phase failed for PLATFORM reasons (retried up to the cap)."""

    def __init__(self, phase: str, message: str):
        super().__init__(message)
        self.phase = phase


class _OwnershipLost(BaseException):
    """The job's last landed owner write is too old: another worker may have reclaimed the row.

    A BaseException, like a cancel, so the job's ``except Exception`` arms do not stamp an outcome
    over the new owner's row on the way out.
    """


# =============================================================================
# SUBPROCESS EXECUTION — the one seam every external tool runs through
# =============================================================================


def _build_env() -> Dict[str, str]:
    """The scrubbed environment build subprocesses run in.

    WHITELIST copy — no DB DSNs, brokers, tokens, or RR secrets ever reach a
    build (the engine-child scrub posture). ``CI`` is deliberately absent:
    pnpm changes its defaults under CI-like environments, and each install
    run names its own lockfile mode instead. The resolve-only run is not
    frozen, so a packed lockfile that names an importer the pack left out
    is rewritten there; the real install is frozen to that result.
    """
    keep = (
        'PATH',
        'HOME',
        'USERPROFILE',
        'APPDATA',
        'LOCALAPPDATA',
        'TEMP',
        'TMP',
        'SYSTEMROOT',
        'SystemRoot',
        'COMSPEC',
        'ComSpec',
        'WINDIR',
        'LANG',
        'LC_ALL',
        'SHELL',
    )
    env = {key: os.environ[key] for key in keep if key in os.environ}
    env['NO_COLOR'] = '1'
    return env


def _truncated(text: str) -> str:
    """Head+tail truncation of captured output (the sandbox posture)."""
    if len(text) <= 2 * _MAX_LOG_CAPTURE:
        return text
    return text[:_MAX_LOG_CAPTURE] + '\n... [output truncated] ...\n' + text[-_MAX_LOG_CAPTURE:]


def _kill_tree(proc: Any) -> None:
    """Best-effort kill of a timed-out subprocess AND its children.

    rsbuild/pnpm spawn worker children; killing only the parent leaks them.
    Windows: taskkill /T walks the tree. POSIX: the child runs in its own
    session (start_new_session), so the process group is killable whole.
    """
    try:
        if os.name == 'nt':
            subprocess.run(
                ['taskkill', '/F', '/T', '/PID', str(proc.pid)],
                capture_output=True,
                timeout=30,
            )
        else:
            import signal

            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass  # already gone


def _signal_reason(tool: str, code: int) -> str:
    """Format a POSIX signal termination (negative returncode) for build logs."""
    import signal

    signum = -code
    try:
        name = signal.Signals(signum).name
        return f'{tool} killed by {name} (signal {signum}, exit {code})'
    except ValueError:
        return f'{tool} killed by signal {signum} (exit {code})'


async def _exec(argv: List[str], cwd: str, timeout: int, on_line: Any = None) -> Tuple[int, str]:
    """Run one toolchain command; ``(exit_code, combined_output)``.

    THE seam every external tool runs through (tests patch it). Windows
    package-manager shims (.cmd) are routed through cmd.exe — CreateProcess
    does not reliably exec batch files directly.

    ``on_line`` (optional async callable) receives each output line AS IT
    ARRIVES — the live build feed. Output is read incrementally either way;
    the returned transcript keeps the same head+tail truncation as before.
    The timeout is the OVERALL phase deadline, enforced across every read.

    Raises:
        BuildInfraFailure: The command could not be SPAWNED (missing binary,
            OS error) — platform trouble, not the user's code.
        asyncio.TimeoutError: The phase timeout expired (tree-killed first).
    """
    if os.name == 'nt' and argv and argv[0].lower().endswith(('.cmd', '.bat')):
        argv = [os.environ.get('COMSPEC', 'cmd.exe'), '/d', '/c', *argv]
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            cwd=cwd,
            env=_build_env(),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            limit=_SUBPROCESS_BUFFER,
            start_new_session=(os.name != 'nt'),
        )
    except Exception as exc:
        raise BuildInfraFailure('spawn', f'could not start {argv[0]!r}: {exc}')
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    chunks: List[str] = []
    assert proc.stdout is not None
    try:
        while True:
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise asyncio.TimeoutError()
            try:
                raw = await asyncio.wait_for(proc.stdout.readline(), timeout=remaining)
            except (asyncio.LimitOverrunError, ValueError):
                # A single line larger than the stream limit: drain a bounded
                # chunk instead — the transcript keeps flowing, the feed just
                # sees it as one oversized "line".
                raw = await asyncio.wait_for(proc.stdout.read(64 * 1024), timeout=max(1.0, deadline - loop.time()))
            if not raw:
                break  # EOF — the process is finishing
            text = raw.decode('utf-8', errors='replace')
            chunks.append(text)
            if on_line is not None:
                await on_line(text.rstrip('\r\n'))
        await asyncio.wait_for(proc.wait(), timeout=max(1.0, deadline - loop.time()))
    except BaseException:
        # EVERY abnormal exit from the read loop kills the tree — not just
        # the timeout. The reachable non-timeout case is cancellation
        # (worker shutdown): without the reap the pnpm/rsbuild child keeps
        # running unawaited while its job directory is torn down under it.
        _kill_tree(proc)
        raise
    return int(proc.returncode or 0), _truncated(''.join(chunks))


# =============================================================================
# TOOLCHAIN — node/pnpm discovery + the baked (or bootstrapped) env
# =============================================================================


def _find_node() -> Optional[str]:
    """The node binary (RR_BUILD_NODE override, else PATH)."""
    return os.environ.get('RR_BUILD_NODE') or shutil.which('node')


def _find_pnpm() -> Optional[str]:
    """The pnpm binary (RR_BUILD_PNPM override, else PATH)."""
    return os.environ.get('RR_BUILD_PNPM') or shutil.which('pnpm')


def _env_dir() -> str:
    """The toolchain env home (image: pre-baked read-only; dev: a cache).

    realpath'd like every worker path — pnpm path handling must never see
    a Windows 8.3 short spelling (see _scratch_root).
    """
    return os.path.realpath(os.environ.get('RR_BUILD_ENV_DIR') or os.path.join(_engine_dir(), 'cache', 'app-build-env'))


# Single-flight for the env bootstrap: with RR_BUILD_CONCURRENCY > 1 two
# jobs can both miss the .ready marker and run pnpm install into the SAME
# env dir concurrently — corrupting node_modules. The marker only protects
# across process restarts; this lock protects within one process.
_ENV_BOOTSTRAP_LOCK = asyncio.Lock()


async def _ensure_toolchain_env(on_line: Any = None) -> str:
    """The installed toolchain env dir, bootstrapping it once when absent.

    The image ships it pre-baked (RR_BUILD_ENV_DIR, read-only layer); dev/OSS
    machines install the pinned set ONCE into a local cache on first build
    (network is available there) and reuse it until the PINS change. The
    `.ready` marker records the pins it was built with: a marker whose pins
    no longer match the current set re-bootstraps (a platform upgrade must
    refresh the cached env, never serve stale tools), and a half-installed
    env from a killed bootstrap re-installs the same way.

    Raises:
        BuildInfraFailure: No pnpm to bootstrap with, or the install failed.
    """
    async with _ENV_BOOTSTRAP_LOCK:
        return await _ensure_toolchain_env_locked(on_line)


async def _ensure_toolchain_env_locked(on_line: Any = None) -> str:
    """The bootstrap body — callers hold _ENV_BOOTSTRAP_LOCK (single-flight).

    The marker re-check runs INSIDE the lock: the loser of a concurrent
    first-build race finds the winner's finished env and returns without a
    second install.
    """
    env_dir = _env_dir()
    marker = os.path.join(env_dir, '.ready')
    if os.path.isfile(marker) and os.path.isdir(os.path.join(env_dir, 'node_modules')):
        try:
            with open(marker, 'r', encoding='utf-8') as handle:
                recorded = json.load(handle).get('pins')
        except Exception:
            recorded = None
        if recorded == _TOOLCHAIN_PINS:
            return env_dir
        debug(f'[app_build] toolchain env pins changed — re-bootstrapping {env_dir}')
    pnpm = _find_pnpm()
    if not pnpm:
        raise BuildInfraFailure(
            'materialize', 'server build toolchain unavailable: pnpm not found (RR_BUILD_PNPM/PATH)'
        )
    os.makedirs(env_dir, exist_ok=True)
    # A plain single-package install of the pinned toolchain set — flat
    # enough to resolve upward from any scratch workspace linked to it.
    with open(os.path.join(env_dir, 'package.json'), 'w', encoding='utf-8') as handle:
        json.dump(
            {'name': 'rocketride-app-build-env', 'private': True, 'devDependencies': dict(_TOOLCHAIN_PINS)},
            handle,
            indent=1,
        )
    debug(f'[app_build] bootstrapping toolchain env at {env_dir}')
    # --ignore-workspace is LOAD-BEARING: the default env dir can live inside
    # a checked-out repo (dist/server/cache on a dev machine), and pnpm walks
    # UP from cwd looking for a pnpm-workspace.yaml — without the flag it
    # finds the REPO's workspace, "successfully" installs THAT, and leaves
    # this env with no node_modules at all (exit 0, nothing here).
    code, out = await _exec(
        [pnpm, 'install', '--ignore-workspace', '--ignore-scripts', '--prefer-offline'],
        env_dir,
        _PHASE_TIMEOUTS['install'],
        on_line=on_line,
    )
    if code != 0:
        raise BuildInfraFailure('materialize', f'toolchain env bootstrap failed (pnpm exit {code}): {out[-2000:]}')
    # Trust nothing: exit 0 with no node_modules (a workspace-context install,
    # a broken pnpm) must fail REASONED here, never crash a job downstream.
    if not os.path.isdir(os.path.join(env_dir, 'node_modules')):
        raise BuildInfraFailure(
            'materialize', f'toolchain env bootstrap produced no node_modules at {env_dir} — pnpm output: {out[-1000:]}'
        )
    with open(marker, 'w', encoding='utf-8') as handle:
        handle.write(json.dumps({'pins': _TOOLCHAIN_PINS, 'at': time.time()}))
    return env_dir


def _resolve_bin(base_dir: str, package: str, preferred: 'tuple[str, ...]') -> Optional[str]:
    """A package's node-runnable bin script under ``base_dir/node_modules``.

    Reads the package's ``bin`` field and returns the first preferred entry
    (absolute path), so invocation is always ``node <script>`` — never a
    shell shim.
    """
    pkg_dir = os.path.join(base_dir, 'node_modules', *package.split('/'))
    pkg_json = os.path.join(pkg_dir, 'package.json')
    if not os.path.isfile(pkg_json):
        return None
    try:
        with open(pkg_json, 'r', encoding='utf-8') as handle:
            manifest = json.load(handle)
    except Exception:
        return None
    bins = manifest.get('bin')
    if isinstance(bins, str):
        return os.path.join(pkg_dir, bins)
    if isinstance(bins, dict):
        for name in preferred:
            if bins.get(name):
                return os.path.join(pkg_dir, str(bins[name]))
    return None


def _installed_version(base_dir: str, package: str) -> str:
    """The installed version string of one env package ('' when absent)."""
    pkg_json = os.path.join(base_dir, 'node_modules', *package.split('/'), 'package.json')
    try:
        with open(pkg_json, 'r', encoding='utf-8') as handle:
            return str(json.load(handle).get('version') or '')
    except Exception:
        return ''


def _resolve_platform_tsc(env_dir: str) -> Optional[str]:
    """The PLATFORM's tsc script from the baked toolchain env, never one pnpm
    installed in the developer tree. None when the script is missing, so the
    caller fails the build as an infra failure and retries.
    """
    tsc = _resolve_bin(env_dir, 'typescript', ('tsc',))
    return tsc if tsc and os.path.isfile(tsc) else None


# =============================================================================
# MATERIALIZE HELPERS — workspace yaml surgery, config emission, tgz placement
# =============================================================================


def _patched_workspace_yaml(
    source_text: Optional[str],
    app_root: str,
    include_roots: List[str],
    dropped: Optional[List[str]] = None,
    root_settings: Optional[Dict[str, Any]] = None,
) -> str:
    """The scratch workspace yaml.

    The upload's yaml reduced to _WORKSPACE_YAML_KEYS (dropped names are
    appended to ``dropped``), or the packed importers when the pack carried
    none; the root package.json's pnpm settings (``root_settings``) laid over
    it; `overrides.shell` and `overrides.rocketride` forced to the server's
    placed tgzs whatever either file said.

    Raises:
        BuildFailure: The yaml is unparseable, or ``packages`` is not a list
            of safe strings.
    """
    import yaml

    if source_text is not None:
        try:
            data = yaml.safe_load(source_text)
        except Exception as exc:
            raise BuildFailure('materialize', f'pnpm-workspace.yaml is not valid YAML: {exc}')
        data = data if isinstance(data, dict) else {}
        for key in [k for k in data if k not in _WORKSPACE_YAML_KEYS]:
            data.pop(key)
            if dropped is not None:
                dropped.append(str(key))
        if 'packages' in data:
            packages = data['packages']
            if not isinstance(packages, list) or not all(isinstance(entry, str) for entry in packages):
                raise BuildFailure('materialize', 'pnpm-workspace.yaml packages must be a list of strings')
            for entry in packages:
                glob_path = entry.lstrip('!').replace('\\', '/')
                if '{' in glob_path:
                    raise BuildFailure(
                        'materialize',
                        f'pnpm-workspace.yaml packages entry {entry!r} uses braces, which the server build '
                        'does not accept: list each folder on its own line',
                    )
                if glob_path.startswith('/') or ':' in glob_path or '..' in glob_path.split('/'):
                    raise BuildFailure(
                        'materialize',
                        f'pnpm-workspace.yaml packages entry {entry!r} reaches outside the source tree',
                    )
    else:
        packages = [app_root or '.'] + [inc for inc in include_roots if inc]
        data = {'packages': packages}
    overrides = data.get('overrides')
    overrides = dict(overrides) if isinstance(overrides, dict) else {}
    # The root package.json's pnpm settings win on the same key; override
    # entries from both files are kept.
    root_settings = root_settings or {}
    data.update(root_settings)
    overrides.update(root_settings.get('overrides', {}))
    overrides['shell'] = f'file:{_SHELL_REL}'
    overrides['rocketride'] = f'file:{_ROCKETRIDE_REL}'
    data['overrides'] = overrides
    return yaml.safe_dump(data, sort_keys=False)


def _place_platform_tgzs(ws_dir: str) -> None:
    """Copy the server's OWN shell + rocketride tgzs to the override paths.

    The server serves both artifacts itself (static/clients/...), so every
    app compiles against exactly the shell/SDK THIS server provides — shell
    no longer bundles rocketride; they are two separate packages.

    Raises:
        BuildInfraFailure: A platform tgz is missing from the engine's
            static tree (a broken install, not the user's code).
    """
    static_dir = os.path.join(_engine_dir(), 'static', 'clients')
    shell_src = os.path.join(static_dir, 'shell', 'shell.tgz')
    rocketride_matches = sorted(glob.glob(os.path.join(static_dir, 'typescript', 'rocketride-*.tgz')))
    if not os.path.isfile(shell_src):
        raise BuildInfraFailure('materialize', f'platform shell.tgz missing at {shell_src}')
    if not rocketride_matches:
        raise BuildInfraFailure('materialize', f'platform rocketride tgz missing under {static_dir}/typescript')
    if len(rocketride_matches) > 1:
        # The static tree ships exactly ONE SDK tgz. Guessing among several
        # sorts NAMES as text (1.9.0 beats 1.10.0) — refuse a broken tree
        # rather than compile every app against a stale SDK.
        names = ', '.join(os.path.basename(m) for m in rocketride_matches)
        raise BuildInfraFailure(
            'materialize',
            f'multiple platform rocketride tgzs under {static_dir}/typescript ({names}) — the static tree must hold exactly one',
        )
    for rel, src in ((_SHELL_REL, shell_src), (_ROCKETRIDE_REL, rocketride_matches[-1])):
        dest = os.path.join(ws_dir, *rel.split('/'))
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        shutil.copyfile(src, dest)


def _neutralize_tool_configs(ws_dir: str, root_settings: Optional[Dict[str, Any]] = None) -> List[str]:
    """Empty the config files _NEUTRALIZED_CONFIGS names, anywhere in the tree,
    and strip the config keys (_NEUTRALIZED_PACKAGE_KEYS) from every package.json.

    postcss-load-config searches upward from the app root, so the WHOLE source
    tree is walked. The root package.json's pnpm settings (the _PNPM_SETTING_KEYS of its ``pnpm``
    field, and ``resolutions`` as overrides) move into ``root_settings``.

    Returns:
        What was dropped, workspace-relative (emptied files, and
        ``<package.json>:<key>`` for stripped keys), for the build log.

    Raises:
        BuildFailure: A package.json is not UTF-8 JSON.
    """
    neutralized: List[str] = []
    for dirpath, _dirs, files in os.walk(ws_dir):
        for name in files:
            path = os.path.join(dirpath, name)
            rel = os.path.relpath(path, ws_dir).replace(os.sep, '/')
            # Uppercased and case-folded, as a case-insensitive filesystem compares
            # names ('Postcss.config.js' is the file the loader finds). `path`
            # keeps the real spelling.
            name = _clean_segment(name.upper().casefold())
            if name in _NEUTRALIZED_CONFIGS:
                open(path, 'w').close()
                neutralized.append(rel)
            elif name == 'package.json':
                try:
                    with open(path, 'r', encoding='utf-8-sig') as handle:
                        manifest = json.load(handle)
                except (UnicodeDecodeError, ValueError) as exc:
                    # Another reader (pnpm) may parse what this one skips.
                    raise BuildFailure('materialize', f'{rel} is not valid UTF-8 JSON: {exc}')
                if not isinstance(manifest, dict):
                    continue
                moved: List[str] = []
                if root_settings is not None and rel == 'package.json':
                    moved = [key for key in ('pnpm', 'resolutions') if isinstance(manifest.get(key), dict)]
                    pnpm = manifest['pnpm'] if 'pnpm' in moved else {}
                    tables = [t for t in (manifest.get('resolutions'), pnpm.get('overrides')) if isinstance(t, dict)]
                    root_settings.update({key: pnpm[key] for key in _PNPM_SETTING_KEYS if key in pnpm})
                    root_settings['overrides'] = {dep: spec for table in tables for dep, spec in table.items()}
                    neutralized += [f'{rel}:pnpm.{key}' for key in pnpm if key not in _PNPM_SETTING_KEYS]
                if any(k in manifest for k in _NEUTRALIZED_PACKAGE_KEYS):
                    for key in _NEUTRALIZED_PACKAGE_KEYS:
                        if manifest.pop(key, None) is not None and key not in moved:
                            neutralized.append(f'{rel}:{key}')
                    with open(path, 'w', encoding='utf-8') as handle:
                        json.dump(manifest, handle, indent=2)
    return neutralized


def _remove_pnpm_configs(ws_dir: str) -> List[str]:
    """Delete every developer .npmrc / pnpmfile / .swcrc / browserslist file in the tree.

    Returns the removed workspace-relative paths (for the build log).
    """
    removed: List[str] = []
    for dirpath, _dirs, files in os.walk(ws_dir):
        for name in files:
            # Folded as in _neutralize_tool_configs.
            if _clean_segment(name.upper().casefold()) in _REMOVED_CONFIG_FILES:
                path = os.path.join(dirpath, name)
                os.remove(path)
                removed.append(os.path.relpath(path, ws_dir).replace(os.sep, '/'))
    return sorted(removed)


def _under(path: str, roots: Tuple[str, ...]) -> bool:
    """True when ``path`` (an absolute filesystem path) is inside a root."""
    if not os.path.isabs(path):
        return False
    real = os.path.realpath(path)
    return any(real == root or real.startswith(root + os.sep) for root in roots)


# The resolved-module guard emitted into the canonical rsbuild config. Each
# loader in a resolved module's chain must be a builtin, the platform css-loader
# file, or a loader file the compiler's own rule set names (a toolchain plugin's
# included); rule loaders are accepted only for a request that names no loader.
# The module itself must live in one of the module roots _emit_config passes.
_RESOLVED_GUARD_JS = """// <rr-resolved-module-guard>
const RR_MODULE_ROOTS = __MODULE_ROOTS__;
const RR_REQUEST_LOADER = rrReal(__REQUEST_LOADER__);
const RR_BUILTIN_PREFIXES = ['builtin:', 'data:', 'node:'];
function rrStripQuery(segment) {
  for (const mark of ['?', '#']) {
    const index = segment.indexOf(mark);
    if (index !== -1) segment = segment.slice(0, index);
  }
  return segment;
}
function rrReal(file) {
  try { return fs.realpathSync(file); } catch (e) { return path.resolve(file); }
}
function rrUnder(file, roots) {
  if (!path.isAbsolute(file)) return false;
  const real = rrReal(file);
  return roots.some((root) => real === root || real.startsWith(root + path.sep));
}
function rrRequestAllowed(request, written, ruleLoaders) {
  if (typeof request !== 'string' || !request) return false;
  let rest = request;
  const mr = /^[^!]+!=!/.exec(rest);
  if (mr) rest = rest.slice(mr[0].length);
  for (const prefix of ['-!', '!!', '!']) {
    if (rest.startsWith(prefix)) { rest = rest.slice(prefix.length); break; }
  }
  // Walk the '!'-separated loaders. A data: resource ends the walk: its
  // body may itself contain '!' (the Module Federation runtime module does).
  const loaders = [];
  while (!rest.startsWith('data:')) {
    const bang = rest.indexOf('!');
    if (bang === -1) break;
    loaders.push(rest.slice(0, bang));
    rest = rest.slice(bang + 1);
  }
  const resource = rest;
  if (!resource || loaders.some((segment) => !segment)) return false;
  for (const loader of loaders) {
    const q = loader.indexOf('?');
    if (q !== -1 && !(loader.startsWith('??', q) && loader.indexOf('#', q) === -1)) return false;
    if (loader.startsWith('builtin:')) continue;
    const file = rrStripQuery(loader);
    if (!path.isAbsolute(file)) return false;
    const real = rrReal(file);
    if (real === RR_REQUEST_LOADER) continue;
    if (written.includes('!') || !ruleLoaders.has(real)) return false;
  }
  if (RR_BUILTIN_PREFIXES.some((prefix) => resource.startsWith(prefix))) return true;
  return rrUnder(rrStripQuery(resource), RR_MODULE_ROOTS);
}
function rrCheck(request, written, ruleLoaders) {
  if (!rrRequestAllowed(request, written, ruleLoaders)) {
    throw new Error('this module or loader is not allowed in server app builds');
  }
}
class RocketRideResolvedModuleGuard {
  apply(compiler) {
    const ruleLoaders = new Set();
    const collect = (rules) => {
      for (const rule of rules || []) {
        if (!rule || typeof rule !== 'object') continue;
        for (const use of [rule].concat(rule.use || [])) {
          const file = typeof use === 'string' ? use : use && use.loader;
          if (typeof file === 'string' && path.isAbsolute(file)) ruleLoaders.add(rrReal(file));
        }
        collect(rule.oneOf);
        collect(rule.rules);
      }
    };
    collect(compiler.options.module.rules);
    compiler.hooks.normalModuleFactory.tap('rr-resolved-module-guard', (factory) => {
      factory.hooks.afterResolve.tap('rr-resolved-module-guard', (data) => {
        const created = (data && data.createData) || {};
        // No request means the loader chain cannot be checked: refuse.
        const written = data && typeof data.request === 'string' ? data.request : '!';
        rrCheck(typeof created.request === 'string' ? created.request : '', written, ruleLoaders);
      });
    });
    compiler.hooks.contextModuleFactory.tap('rr-resolved-module-guard', (factory) => {
      factory.hooks.afterResolve.tap('rr-resolved-module-guard', (data) => {
        // No resource, or a request that names a loader, cannot be accepted: refuse.
        const named = !data || typeof data.request !== 'string' || data.request.includes('!');
        rrCheck(named ? '' : String(data.resource || ''), '', ruleLoaders);
        return data;
      });
    });
  }
}
// </rr-resolved-module-guard>"""


def _emit_config(
    build_dir: str, app_dir: str, out_dir: str, module_id: str, toolchain_dir: Optional[str] = None
) -> str:
    """Write the server-canonical rsbuild config; returns its path.

    Kept in LOCKSTEP with the app scaffold's rsbuild template
    (apps/shared/src/modules/appdev/templates.ts rsbuildConfig) — same MF
    shape, same share scope — with the server deltas: an explicit ``root``
    (the app dir), an explicit distPath (the harvest tree), tsconfig-paths
    resolution for include-root imports, and NO dev-server block. It lives
    OUTSIDE the app dir (`<jobdir>/.build/`), so its imports resolve to the
    baked toolchain layer and can never be captured by installed user
    devDep toolchains. It also installs _RESOLVED_GUARD_JS, with the job
    directory (the parent of ``build_dir``) and the toolchain env as its
    module roots.
    """
    os.makedirs(build_dir, exist_ok=True)
    config_path = os.path.join(build_dir, 'rsbuild.config.mjs')
    tsconfig = os.path.join(app_dir, 'tsconfig.json')
    job_root = os.path.realpath(os.path.dirname(os.path.abspath(build_dir)))
    request_loader = os.path.join(job_root, 'node_modules', *_CSS_LOADER_REL)
    module_roots = [job_root, os.path.realpath(toolchain_dir or _env_dir())]
    lines = [
        '// Server-canonical app build config — generated per build by app_build.py.',
        '// Keep the MF shape in lockstep with apps/shared/src/modules/appdev/templates.ts.',
        "import { defineConfig } from '@rsbuild/core';",
        "import { pluginReact } from '@rsbuild/plugin-react';",
        "import { pluginModuleFederation } from '@module-federation/rsbuild-plugin';",
        "import path from 'node:path';",
        "import fs from 'node:fs';",
        '',
        _RESOLVED_GUARD_JS.replace('__MODULE_ROOTS__', json.dumps(module_roots)).replace(
            '__REQUEST_LOADER__', json.dumps(request_loader)
        ),
        '',
        'export default defineConfig({',
        f'  root: {json.dumps(app_dir)},',
        '  plugins: [',
        '    pluginReact(),',
        '    pluginModuleFederation({',
        f'      name: {json.dumps(module_id)},',
        "      filename: 'remoteEntry.js',",
        "      exposes: { './AppDescriptor': './src/AppDescriptor.ts' },",
        '      dts: false,',
        '      runtime: false,',
        "      shareStrategy: 'loaded-first',",
        '      shared: {',
        "        react: { singleton: true, eager: true, requiredVersion: '^18.2.0' },",
        "        'react-dom': { singleton: true, eager: true, requiredVersion: '^18.2.0' },",
        "        'shell': { singleton: true, requiredVersion: false, import: false },",
        "        'rocketride': { singleton: true, requiredVersion: false, import: false },",
        '      },',
        '    }),',
        '  ],',
        '  tools: {',
        '    rspack: {',
        "      module: { rules: [{ test: /\\.pipe$/, type: 'json' }] },",
        '      plugins: [new RocketRideResolvedModuleGuard()],',
        '    },',
        '  },',
        '  source: {',
        "    entry: { index: './src/index.ts' },",
    ]
    if os.path.isfile(tsconfig):
        lines.append(f'    tsconfigPath: {json.dumps(tsconfig)},')
    lines += [
        '  },',
        '  output: {',
        f'    overrideBrowserslist: {json.dumps(list(_BROWSERSLIST_DEFAULT))},',
        "    assetPrefix: 'auto',",
        '    cleanDistPath: true,',
        f'    distPath: {{ root: {json.dumps(out_dir)} }},',
        '  },',
        '});',
        '',
    ]
    with open(config_path, 'w', encoding='utf-8') as handle:
        handle.write('\n'.join(lines))
    return config_path


def _bundle_argv(node: str, rsbuild: str, config_path: str) -> List[str]:
    """The bundle phase's command line: ``rsbuild build`` with env loading OFF.

    The rsbuild CLI loads ``.env``, ``.env.local``, ``.env.<mode>`` and
    ``.env.<mode>.local`` from the project root by default and folds every
    ``PUBLIC_*`` key into ``source.define``. That load is a ``createRsbuild``
    option the CLI drives, not a config key, so the generated config cannot
    turn it off; the CLI's own ``--no-env`` switch does (rsbuild 2.x:
    ``loadEnv: false !== options.env && {...}``). A store build never reads a
    developer's env file: public build-time settings live in the app's
    own source, not in ``.env`` files.
    """
    return [node, rsbuild, 'build', '--no-env', '--config', config_path]


def _link_toolchain(job_dir: str, env_dir: str) -> None:
    """Link the baked toolchain env at the jobdir's node_modules.

    The jobdir is the PARENT of the source tree (`<jobdir>/ws/...`), so
    upward node resolution from anywhere in the tree ends at the toolchain
    layer — beneath the app's own pnpm-installed node_modules, above
    nothing. Symlink first; Windows hosts without symlink rights fall back
    to a junction (no privilege needed), then to a copy as the last resort.

    Raises:
        BuildInfraFailure: The env carries no node_modules — a reasoned
            failure here beats a dangling link (or a copytree crash) that
            surfaces as a confusing resolve error phases later.
    """
    if not os.path.isdir(os.path.join(env_dir, 'node_modules')):
        raise BuildInfraFailure('materialize', f'toolchain env at {env_dir} has no node_modules')
    source = os.path.join(env_dir, 'node_modules')
    target = os.path.join(job_dir, 'node_modules')
    try:
        os.symlink(source, target, target_is_directory=True)
        return
    except OSError:
        pass
    if os.name == 'nt':
        result = subprocess.run(
            [os.environ.get('COMSPEC', 'cmd.exe'), '/d', '/c', 'mklink', '/J', target, source],
            capture_output=True,
            timeout=60,
        )
        if result.returncode == 0 and os.path.isdir(target):
            return
    shutil.copytree(source, target)


_SAFE_ASSET_RE = re.compile(r'^[A-Za-z0-9_\-./ ]+$')


def _safe_asset_rel(rel: str) -> Optional[str]:
    """A manifest asset path, validated relative-only-inside-the-app.

    Manifest icon/readme paths are USER input: absolute paths, drive
    letters, traversal segments, and exotic characters are refused (closes
    the parked icon-path-traversal item). Returns the normalized relative
    path, or None when unusable.
    """
    rel = str(rel or '').strip().replace('\\', '/')
    if not rel or rel.startswith('/') or ':' in rel or not _SAFE_ASSET_RE.match(rel):
        return None
    parts = [p for p in rel.split('/') if p not in ('', '.')]
    if not parts or '..' in parts:
        return None
    return '/'.join(parts)


# =============================================================================
# LOCKFILE — importer pin parsing (preflight skew + post-install drift diff)
# =============================================================================


_LOCK_PATH_PREFIXES = ('link:', 'file:', 'git+file:')


def _lock_path_escapes(target: str, base: str) -> bool:
    """True when a lockfile path value leaves the workspace root."""
    target = target.strip().replace('\\', '/')
    if target.startswith(('/', '~')) or re.match(r'^[a-zA-Z]:', target) is not None:
        return True
    resolved = posixpath.normpath(posixpath.join(base, target))
    return resolved == '..' or resolved.startswith('../')


_LOCK_PATH_KEYS = ('repo', 'tarball', 'path')
# The entries those keys and ``directory`` are read in; elsewhere they are package names.
_LOCK_PATH_ENTRIES = ('resolution', 'patchedDependencies')


def _read_text(path: str, phase: str) -> str:
    """Read a text file of the source tree; BuildFailure when it is not UTF-8."""
    try:
        with open(path, 'r', encoding='utf-8') as handle:
            return handle.read()
    except UnicodeDecodeError as exc:
        raise BuildFailure(phase, f'{os.path.basename(path)} is not valid UTF-8: {exc}')


def _refuse_lockfile_paths(lock_text: str, phase: str = 'materialize') -> None:
    """Raise BuildFailure when the lockfile resolves a package to a local path
    outside the source tree, or cannot be read.

    Decoded as YAML, as pnpm reads it. A ``link:`` value or a ``specifier``
    under ``importers.<dir>`` is relative to that importer; every other
    ``link:``/``file:``/``git+file:`` value is relative to the workspace root,
    as are a ``directory`` and a non-URL ``repo``/``tarball``/``path`` in a
    ``resolution`` or ``patchedDependencies`` entry.
    """
    import yaml

    def check(text: str, base: str) -> None:
        if _lock_path_escapes(text, base):
            raise BuildFailure(phase, f'pnpm-lock.yaml resolves a package outside the source tree: {text!r}')

    def walk(node: Any, base: str, key: Any = None, holds_paths: bool = False) -> None:
        if isinstance(node, dict):
            for name, value in node.items():
                walk(name, '.')
                walk(value, base, name, holds_paths or name in _LOCK_PATH_ENTRIES)
        elif isinstance(node, list):
            for item in node:
                walk(item, base, key, holds_paths)
        elif isinstance(node, str):
            text = node.strip()
            prefix = next((p for p in _LOCK_PATH_PREFIXES if text.lower().startswith(p)), None)
            if prefix:
                check(text[len(prefix) :], base if key == 'specifier' or prefix == 'link:' else '.')
            elif holds_paths and (
                key == 'directory'
                or (key in _LOCK_PATH_KEYS and not re.search(r'://|^git@|^(github|gitlab|bitbucket):', text))
            ):
                check(text, '.')

    try:
        # pnpm never writes YAML aliases; refusing them keeps the walk linear.
        if any(isinstance(event, yaml.AliasEvent) for event in yaml.parse(lock_text, Loader=yaml.SafeLoader)):
            raise ValueError('YAML aliases, which pnpm never writes')
        documents = [doc for doc in yaml.safe_load_all(lock_text) if doc is not None]
    except Exception as exc:
        raise BuildFailure(phase, f'pnpm-lock.yaml could not be read: {exc}')
    for data in documents:
        if not isinstance(data, dict):
            raise BuildFailure(phase, 'pnpm-lock.yaml is not a mapping')
        importers = data.pop('importers') if isinstance(data.get('importers'), dict) else {}
        for importer, tables in importers.items():
            importer_dir = str(importer).strip() or '.'
            check(importer_dir, '.')
            walk(tables, importer_dir)
        walk(data, '.')


# The build drops the developer's patch config, so a patched dependency
# re-resolves without its `(patch_hash=H)` segment. That is not drift.
_PATCH_HASH_RE = re.compile(r'\(patch_hash=[^()]*\)')


def _lockfile_importer_pins(lock_text: str) -> Dict[str, Dict[str, str]]:
    """Importer path -> {dependency: resolved version} from a pnpm lockfile.

    Every document is read (pnpm 10 can write two); the last one that pins a
    dependency counts. Tolerant by design: a shape this walker does not
    recognize yields {} — the drift diff and skew check then simply do not run
    (the lockfile is a fidelity feature, never a gate on its own).
    """
    import yaml

    try:
        documents = [doc for doc in yaml.safe_load_all(lock_text) if isinstance(doc, dict)]
    except Exception:
        return {}
    tables = [doc['importers'] for doc in documents if isinstance(doc.get('importers'), dict)]
    out: Dict[str, Dict[str, str]] = {}
    for importer, sections in (item for table in tables for item in table.items()):
        if not isinstance(sections, dict):
            continue
        pins: Dict[str, str] = {}
        for section in ('dependencies', 'devDependencies', 'optionalDependencies'):
            deps = sections.get(section)
            if not isinstance(deps, dict):
                continue
            for name, spec in deps.items():
                version = spec.get('version') if isinstance(spec, dict) else spec
                if version:
                    pins[str(name)] = _PATCH_HASH_RE.sub('', str(version))
        out.setdefault(str(importer), {}).update(pins)
    return out


def _drift_of(before: Dict[str, Dict[str, str]], after: Dict[str, Dict[str, str]]) -> List[str]:
    """Resolved-version divergences between the packed and post-install locks.

    Only importers present in BOTH sides are compared (absent importers were
    pruned — expected), and the platform packages (shell, rocketride) are
    whitelisted — those are EXPECTED to change (the server swapped its own
    tgzs in). Anything else re-resolving means the install did not reproduce
    what the developer ran.
    """
    drifted: List[str] = []
    for importer, pins in before.items():
        current = after.get(importer)
        if current is None:
            continue
        for name, version in pins.items():
            if name in ('shell', 'rocketride'):
                continue
            now = current.get(name)
            if now is not None and now != version:
                drifted.append(f'{importer}: {name} {version} -> {now}')
    return drifted


# =============================================================================
# THE BUILD FEED — throttled live-output events
# =============================================================================


class _BuildFeed:
    """Throttled ``apaevt_build`` emitter — the live compile feed + card ticker.

    Buffers subprocess output lines and broadcasts them org-scoped in
    BATCHES — immediately at ``_FLUSH_LINES``, otherwise at most one event
    per ``_FLUSH_SECONDS`` — so a chatty pnpm can never flood the wire.
    Phase changes ALSO emit the coarse ``apaevt_build_status`` card word
    (one short display term per transition; ``status('')`` clears it).
    A feed with no server (tests, minimal embeddings) swallows everything.
    """

    _FLUSH_LINES = 25
    _FLUSH_SECONDS = 0.7

    # Phase -> the card's display word. The card renders these verbatim, so
    # they are user vocabulary, not internal phase names.
    _PHASE_STATUS = {
        'bootstrap': 'preparing',
        'install': 'installing',
        'typecheck': 'checking',
        'bundle': 'building',
        'harvest': 'publishing',
    }

    def __init__(self, server: Any, org_id: str, app_id: str, version: int) -> None:
        """Bind the feed to one job's identity (the event body)."""
        self._server = server
        self._org_id = org_id
        self._app_id = app_id
        self._version = version
        self._phase = ''
        self._buffer: List[str] = []
        self._last = 0.0

    async def set_phase(self, phase: str) -> None:
        """Switch the phase label, flushing the previous phase's lines first
        and ticking the card with the phase's display word.
        """
        if phase != self._phase:
            await self.flush()
            self._phase = phase
            await self.status(self._PHASE_STATUS.get(phase, phase))

    async def status(self, word: str) -> None:
        """Tick the card with one display word ('' clears it)."""
        if self._server is None:
            return
        try:
            from ai.modules.task.deploy_events import broadcast_build_status

            await broadcast_build_status(self._server, self._org_id, self._app_id, self._version, word)
        except Exception as exc:
            debug(f'[app_build] build status tick failed: {exc}')

    async def line(self, text: str) -> None:
        """Buffer one output line; broadcast when the batch is due."""
        if self._server is None:
            return
        self._buffer.append(text[:_MAX_ERROR_CHARS])
        now = asyncio.get_running_loop().time()
        if len(self._buffer) >= self._FLUSH_LINES or now - self._last >= self._FLUSH_SECONDS:
            await self.flush()

    async def flush(self) -> None:
        """Broadcast the buffered batch (no-op when empty or serverless)."""
        if self._server is None or not self._buffer:
            return
        batch, self._buffer = self._buffer, []
        self._last = asyncio.get_running_loop().time()
        try:
            from ai.modules.task.deploy_events import broadcast_build_output

            await broadcast_build_output(self._server, self._org_id, self._app_id, self._version, self._phase, batch)
        except Exception as exc:
            debug(f'[app_build] build feed flush failed: {exc}')


# =============================================================================
# THE WORKER
# =============================================================================


class AppBuildWorker:
    """The in-process build queue: single-flight jobs over an asyncio loop.

    One instance per process, started by the task module next to the
    scheduler. ``enqueue`` is the only producer door (deploy receipt and the
    restart sweep); jobs run under a concurrency semaphore, and every
    lifecycle transition lands in the rail row's ``metadata.build`` plus an
    org-scoped deploy event.
    """

    def __init__(self, server: Any) -> None:
        """Bind to the DAP server (deploy events + account refresh pushes)."""
        self._server = server
        self._queue: 'asyncio.Queue[Tuple[str, str, int]]' = asyncio.Queue()
        self._pending: set = set()
        self._sem = asyncio.Semaphore(_CONCURRENCY)
        self._inflight: set = set()
        self._recheck_tasks: Dict[Tuple[str, str, int], asyncio.Task] = {}
        self._deferred_rechecks: Dict[Tuple[str, str, int], float] = {}
        self._loop_task: Optional[asyncio.Task] = None
        self._stopping = False
        self._host = socket.gethostname()
        self._worker_id = uuid.uuid4().hex
        self._process_started_at = _process_create_time(os.getpid())
        # One lock per job's row: every stamp of a job copies its build and writes it under it, so the last
        # write always carries the newest state (_stamp_lock)
        self._stamp_locks: 'weakref.WeakValueDictionary[Tuple[str, str, int], asyncio.Lock]' = (
            weakref.WeakValueDictionary()
        )
        # A running job's lease: the owner.heartbeatAt of its last write that landed. Once that is close
        # to _OWNER_LEASE_SECONDS old, another worker may reclaim the row, so the job writes nothing more
        # and stops (_fence)
        self._leases: Dict[Tuple[str, str, int], float] = {}
        # A running job the store refused a write of (another worker took its row): it writes nothing more (_fence)
        self._revoked: set = set()
        # A job that ended with nothing left to look at again: the row is terminal, or this job's ok/failed
        # landed, or it is not an app build. Every other end of a job that does not requeue looks again (_run_guard)
        self._settled: set = set()
        # A claim stamp whose write raised, by its startedAt: the store may still have kept it. When the next
        # look finds exactly that claim in the row, its attempt never ran, so it is built as that attempt
        self._unconfirmed_claims: Dict[Tuple[str, str, int], float] = {}

    def _owner_record(self, now: Optional[float] = None) -> Dict[str, Any]:
        """Identity + lease heartbeat written to ``metadata.build.owner`` while building."""
        record: Dict[str, Any] = {
            'host': self._host,
            'pid': os.getpid(),
            'workerId': self._worker_id,
            'heartbeatAt': time.time() if now is None else now,
        }
        if self._process_started_at is not None:
            record['processStartedAt'] = self._process_started_at
        return record

    def _owner_is_live(self, prior: Dict[str, Any], now: Optional[float] = None) -> bool:
        """Return True when ``prior`` describes an active build owned by another live worker."""
        if prior.get('status') != 'building':
            return False
        owner = prior.get('owner')
        if not isinstance(owner, dict):
            return False
        current_time = time.time() if now is None else now
        heartbeat = owner.get('heartbeatAt')
        if not isinstance(heartbeat, (int, float)):
            heartbeat = prior.get('startedAt')
        if not isinstance(heartbeat, (int, float)) or (current_time - float(heartbeat)) >= _OWNER_LEASE_SECONDS:
            return False
        owner_worker = str(owner.get('workerId') or '')
        if owner_worker and owner_worker == self._worker_id:
            return False
        owner_host = str(owner.get('host') or '')
        if owner_host == self._host:
            pid = owner.get('pid')
            if isinstance(pid, int) and not isinstance(pid, bool) and pid > 0:
                recorded_start = owner.get('processStartedAt')
                expected_start = float(recorded_start) if isinstance(recorded_start, (int, float)) else None
                if pid == os.getpid():
                    if (
                        expected_start is not None
                        and self._process_started_at is not None
                        and abs(expected_start - self._process_started_at) > 1.0
                    ):
                        return False
                    return bool(owner_worker and owner_worker != self._worker_id)
                return _process_is_alive(pid, expected_create_time=expected_start)
        return True

    def _owner_lease_remaining(self, prior: Dict[str, Any], now: Optional[float] = None) -> float:
        """Seconds remaining before ``prior``'s owner lease expires, plus a small margin."""
        owner = prior.get('owner') if isinstance(prior.get('owner'), dict) else {}
        current_time = time.time() if now is None else now
        heartbeat = owner.get('heartbeatAt')
        if not isinstance(heartbeat, (int, float)):
            heartbeat = prior.get('startedAt')
        if not isinstance(heartbeat, (int, float)):
            return 0.1
        remaining = _OWNER_LEASE_SECONDS - (current_time - float(heartbeat))
        return max(0.05, min(remaining + 0.05, _OWNER_LEASE_SECONDS + 0.05))

    def _schedule_recheck(self, key: Tuple[str, str, int], delay: float) -> None:
        """Re-enqueue a build skipped due to a live owner once its lease would expire."""
        if self._stopping or key in self._recheck_tasks:
            return

        async def _delayed() -> None:
            try:
                await asyncio.sleep(delay)
                if not self._stopping:
                    self.enqueue(*key)
            except asyncio.CancelledError:
                return
            finally:
                self._recheck_tasks.pop(key, None)

        self._recheck_tasks[key] = asyncio.create_task(_delayed())

    async def _has_harvested_artifact(
        self, content_root: str, expected_attempt: int, expected_started_at: Any = None
    ) -> Optional[bool]:
        """Return True only when a completed-harvest marker of this attempt matches every file it names in ``dist/``.

        The marker must name ``expected_attempt`` and the claim it ran under (``expected_started_at``,
        the row's ``startedAt``), and each file it lists must still hold the bytes it recorded
        (``sha256``): an upload of an earlier owner that landed after this attempt's makes a tree that is
        rebuilt, not adopted. A missing, malformed or mismatched marker or file returns False. A store
        error that leaves the answer unknown returns None: the caller must not take it for an
        unharvested build.
        """
        if not content_root or expected_attempt < 1:
            return False
        marker_path = f'{content_root}/.harvest-complete.json'
        try:
            from ai.account.store import StorageNotFoundError, Store

            store = Store.instance()._store
            raw_marker = await store.read_file(marker_path)
            marker = json.loads(
                raw_marker.decode('utf-8') if isinstance(raw_marker, (bytes, bytearray)) else raw_marker
            )
        except (StorageNotFoundError, FileNotFoundError, ValueError, TypeError, UnicodeDecodeError):
            return False
        except Exception as exc:
            debug(f'[app_build] harvest marker probe failed for {marker_path}: {exc}')
            return None
        if (
            not isinstance(marker, dict)
            or marker.get('complete') is not True
            or marker.get('attempt') != expected_attempt
            or marker.get('startedAt') != expected_started_at
        ):
            return False
        digests = marker.get('sha256')
        if (
            not isinstance(digests, dict)
            or 'remoteEntry.js' not in digests
            or marker.get('files') != len(digests)
            or not all(isinstance(rel, str) and isinstance(digest, str) for rel, digest in digests.items())
        ):
            return False
        for rel, digest in digests.items():
            if rel.startswith('/') or '\\' in rel or '..' in rel.split('/'):
                return False
            entry_path = f'{content_root}/dist/{rel}'
            try:
                data = await store.read_bytes(entry_path)
            except (StorageNotFoundError, FileNotFoundError):
                return False
            except Exception as exc:
                debug(f'[app_build] harvest probe failed for {entry_path}: {exc}')
                return None
            if hashlib.sha256(bytes(data)).hexdigest() != digest:
                return False
        return True

    def _fence(self, org_id: str, app_id: str, version: int) -> None:
        """Raise ``_OwnershipLost`` when this job's lease is too old for it to write to the row or its artifacts.

        Other workers reclaim the row once its ``owner.heartbeatAt`` is ``_OWNER_LEASE_SECONDS`` old. The
        job stops writing a margin before that (a beat, at most a quarter of the lease), so a worker that
        stalled or lost the store never writes over the row a new owner took. A job whose write the store
        refused (``BuildWriteRefused``: another worker took the row) writes nothing more either.
        """
        if (org_id, app_id, version) in self._revoked:
            raise _OwnershipLost(f'{app_id} v{version}: another worker owns the build')
        renewed = self._leases.get((org_id, app_id, version))
        if renewed is None:
            return
        margin = min(float(_OWNER_HEARTBEAT_SECONDS), _OWNER_LEASE_SECONDS / 4)
        if time.time() - renewed >= _OWNER_LEASE_SECONDS - margin:
            raise _OwnershipLost(f'{app_id} v{version}: owner lease lapsed, another worker may own the build')

    async def _heartbeat_loop(
        self,
        org_id: str,
        app_id: str,
        version: int,
        build: Dict[str, Any],
        stop: asyncio.Event,
        job_task: Optional['asyncio.Task[Any]'] = None,
    ) -> None:
        """Periodically refresh ``build['owner']['heartbeatAt']`` while a build runs, until ``stop`` is set.

        When the lease has lapsed (``_fence``) the beat writes nothing and cancels ``job_task``: the job
        no longer owns the row.
        """
        while not stop.is_set():
            try:
                await asyncio.wait_for(stop.wait(), timeout=_OWNER_HEARTBEAT_SECONDS)
            except asyncio.TimeoutError:
                pass
            # The check, the copy and the write under the job's stamp lock: a phase or outcome stamp the job
            # makes meanwhile lands after this beat, never under it
            try:
                async with self._stamp_lock(org_id, app_id, version):
                    if stop.is_set() or build.get('status') != 'building':
                        return
                    build['owner'] = self._owner_record()
                    await self._persist_stamp(org_id, app_id, version, build)
            except _OwnershipLost as exc:
                error(f'[app_build] {exc}; stopping the job')
                if job_task is not None:
                    job_task.cancel()
                return
            await self._announce_stamp(org_id, app_id)

    # ── lifecycle ─────────────────────────────────────────────────────────

    def start(self) -> None:
        """Start the worker loop (idempotent)."""
        if self._loop_task is None:
            self._loop_task = asyncio.create_task(self._loop())

    async def shutdown(self) -> None:
        """Stop accepting work and cancel the loop; in-flight jobs are
        abandoned mid-phase — the restart sweep re-runs them next boot
        (builds are reproducible from the retained zip).
        """
        self._stopping = True
        if self._loop_task is not None:
            self._loop_task.cancel()
            try:
                await self._loop_task
            except (asyncio.CancelledError, Exception):
                pass
            self._loop_task = None
        rechecks = list(self._recheck_tasks.values())
        self._recheck_tasks.clear()
        self._deferred_rechecks.clear()
        self._unconfirmed_claims.clear()
        for task in rechecks:
            task.cancel()
        if rechecks:
            await asyncio.gather(*rechecks, return_exceptions=True)
        inflight = list(self._inflight)
        for task in inflight:
            task.cancel()
        # AWAIT the cancelled jobs: their finally blocks release the
        # semaphore, write build.log, and remove the scratch dir — if the
        # event loop stops right after shutdown returns, none of that runs.
        if inflight:
            await asyncio.gather(*inflight, return_exceptions=True)

    def enqueue(self, org_id: str, app_id: str, version: int) -> bool:
        """Queue one version's build; False when already queued/in flight."""
        key = (org_id, app_id, int(version))
        if key in self._pending or self._stopping:
            return False
        self._pending.add(key)
        self._queue.put_nowait(key)
        return True

    # ── the loop ──────────────────────────────────────────────────────────

    async def _loop(self) -> None:
        """Sweep stale state, then drain the queue forever."""
        try:
            await self._startup_sweep()
        except Exception as exc:
            error(f'[app_build] startup sweep failed: {exc}')
        while not self._stopping:
            key = await self._queue.get()
            await self._sem.acquire()
            task = asyncio.create_task(self._run_guard(key))
            self._inflight.add(task)
            task.add_done_callback(self._inflight.discard)

    async def _run_guard(self, key: Tuple[str, str, int]) -> None:
        """One job under the semaphore; failures never kill the loop.

        The requeue (infra retry) happens HERE, after the pending-set
        discard — requeueing inside the job would race its own cleanup and
        break the duplicate guard for the re-enqueued key.

        Every end of the job that neither requeues nor leaves a landed ``ok`` or ``failed`` (``_settled``)
        looks at the row again once a lease has passed: a job stopped on a lost lease or a refused write,
        a failed registry read, an outcome stamp that did not land. This runs in the ``finally``, so a
        heartbeat's cancel of the job cannot skip it; a shutdown schedules nothing (``_schedule_recheck``).
        """
        requeue = False
        self._settled.discard(key)
        try:
            requeue = bool(await self._run_job(*key))
        except _OwnershipLost as exc:
            error(f'[app_build] job {key} stopped: {exc}')
        except Exception as exc:
            error(f'[app_build] job {key} crashed: {exc}')
        finally:
            self._pending.discard(key)
            self._sem.release()
            settled = key in self._settled
            self._settled.discard(key)
            recheck_delay = self._deferred_rechecks.pop(key, None)
            if requeue and not self._stopping:
                self.enqueue(*key)
            elif recheck_delay is not None:
                self._schedule_recheck(key, recheck_delay)
            elif not settled:
                self._schedule_recheck(key, float(_OWNER_LEASE_SECONDS))

    async def _startup_sweep(self) -> None:
        """Requeue interrupted work + delete AGED scratch dirs.

        Builds are reproducible from the retained zip, so anything left
        'queued'/'building' by a previous process simply runs again. The
        scratch root is SHARED host temp: a second engine process may be
        mid-build in its own dir right now, so the sweep deletes only dirs
        older than _SCRATCH_TTL_SECONDS — a live job's dir is always
        younger than the bar; a crashed process's leftovers age past it and
        collect. (Job dirs carry the owning pid in their name for
        attribution.)
        """
        now = time.time()
        for stale in glob.glob(os.path.join(_scratch_root(), 'app-build-*')):
            try:
                if now - os.path.getmtime(stale) < _SCRATCH_TTL_SECONDS:
                    continue
            except OSError:
                pass  # vanished or unreadable — attempt the delete
            _rmtree(stale)
        from ai.account import account

        rows = await account.deployments_scan_builds(('queued', 'building'))
        for row in rows:
            self.enqueue(str(row['orgId']), str(row['projectId']), int(row['version']))
        if rows:
            debug(f'[app_build] requeued {len(rows)} interrupted build(s)')

    # ── one job ───────────────────────────────────────────────────────────

    async def _run_job(self, org_id: str, app_id: str, version: int) -> bool:
        """Build ONE version end to end and stamp its metadata.build.

        Returns True when the caller should REQUEUE (an infra-flavored
        failure with attempts remaining); False otherwise. An end with
        nothing to look at again is recorded in ``_settled``; ``_run_guard``
        looks at the row again after every other one.
        """
        from ai.account import account

        job_key = (org_id, app_id, version)
        # The rail row is the job record — load it (entry + artifact).
        try:
            entries = await account.deployments_versions(org_id, app_id)
            entry = next((e for e in entries if int(e.get('version', 0)) == version), None)
            artifact = await account.deployments_artifact(org_id, app_id, version)
        except Exception as exc:
            error(f'[app_build] {app_id} v{version}: registry read failed: {exc}')
            return False
        if entry is None or not isinstance(artifact, dict) or artifact.get('kind') != 'app':
            error(f'[app_build] {app_id} v{version}: not an app registry version — dropped')
            self._settled.add(job_key)
            return False

        metadata = entry.get('metadata') if isinstance(entry.get('metadata'), dict) else {}
        prior = metadata.get('build') if isinstance(metadata.get('build'), dict) else {}
        unconfirmed_claim = self._unconfirmed_claims.pop((org_id, app_id, version), None)
        if prior.get('status') in ('ok', 'failed'):
            self._settled.add(job_key)
            return False  # already terminal (requeue race) — nothing to do.
        # Every write this worker makes to take the row (its claim, or recovery's verdict) lands only on the row
        # it read here, or on one no other worker holds a live lease on (build_write_refusal)
        take_row = {
            'claim': {
                'workerId': self._worker_id,
                'leaseSeconds': float(_OWNER_LEASE_SECONDS),
                'read': build_fingerprint(prior),
            }
        }
        if self._owner_is_live(prior):
            self._deferred_rechecks[(org_id, app_id, version)] = self._owner_lease_remaining(prior)
            debug(f'[app_build] {app_id} v{version}: skipping active build owned by another live worker')
            return False
        prior_attempt = int(prior.get('attempt') or 0)
        prior_owner = prior.get('owner') if isinstance(prior.get('owner'), dict) else {}
        claim_never_ran = (
            unconfirmed_claim is not None
            and prior.get('status') == 'building'
            and prior_owner.get('workerId') == self._worker_id
            and prior.get('startedAt') == unconfirmed_claim
        )
        if claim_never_ran:
            # The store kept this worker's unconfirmed claim, and its attempt never ran: build it again
            # as that attempt rather than count it as interrupted
            prior_attempt = max(0, prior_attempt - 1)
        content_root = artifact_content_dir(str(entry.get('artifactPath') or ''))
        harvested: Optional[bool] = False
        # Whatever phase the row names: the harvest stamp may not have landed while the harvest itself completed.
        # The marker names the attempt (and its claim) that wrote it, so an older attempt's marker never matches.
        # A claim that never ran harvested nothing, so it is not probed: a probe error would defer the build and
        # drop the claim this worker knows never ran, and the next look would then fail it as interrupted
        if prior.get('status') == 'building' and prior_attempt >= 1 and not claim_never_ran:
            harvested = await self._has_harvested_artifact(content_root, prior_attempt, prior.get('startedAt'))
        if harvested is None:
            # The store could not say whether the harvest completed: leave the row 'building' and look
            # again later, without spending an attempt or stamping a harvested build 'failed'
            self._deferred_rechecks[(org_id, app_id, version)] = float(_OWNER_HEARTBEAT_SECONDS)
            debug(f'[app_build] {app_id} v{version}: harvest probe unavailable, rechecking later')
            return False
        if harvested:
            now = time.time()
            ok_build: Dict[str, Any] = {
                'status': 'ok',
                'attempt': prior_attempt,
                'queuedAt': prior.get('queuedAt') or now,
                'startedAt': prior.get('startedAt') or now,
                'endedAt': now,
                'phase': 'harvest',
            }
            if isinstance(prior.get('toolchain'), dict):
                ok_build['toolchain'] = dict(prior['toolchain'])
            if not await self._stamp(org_id, app_id, version, ok_build, expect=take_row):
                # Not landed: the row stays 'building', and is looked at again (_run_guard)
                return False
            self._settled.add(job_key)
            await _BuildFeed(self._server, org_id, app_id, version).status('')
            await self._notify_success(org_id, app_id, entry)
            debug(f'[app_build] {app_id} v{version}: adopted harvested artifact as ok')
            return False
        if prior_attempt >= _MAX_ATTEMPTS:
            # Earlier attempts already spent the retry budget (e.g. a server crash cut the
            # last attempt short in 'building' and _startup_sweep requeued it): fail it
            # terminally instead of rerunning across restarts without bound.
            phase = str(prior.get('phase') or 'build')
            now = time.time()
            # Take the row first, with a write only one worker can land (take_row, as the claim does). Two
            # workers that waited on the same expired owner wake together: only the one that took the row
            # writes the footer and stamps 'failed', as its owner. A delete is refused while the row is
            # 'building', so the footer never lands after the version is gone
            taken: Dict[str, Any] = {
                'status': 'building',
                'attempt': prior_attempt,
                'queuedAt': prior.get('queuedAt') or now,
                'startedAt': prior.get('startedAt') or now,
                'phase': phase,
                'owner': self._owner_record(now),
            }
            if not await self._stamp(org_id, app_id, version, taken, expect=take_row):
                # Not confirmed: the row may be this worker's now or still the dead owner's; either way the
                # next look finds it 'building' on the last attempt and comes back here
                return False
            self._leases[job_key] = now
            try:
                existing_log = await self._read_log(content_root)
                interrupted = (
                    f'== failed ({phase}) ==\nbuild interrupted after {prior_attempt} attempt(s) (max {_MAX_ATTEMPTS})'
                )
                if existing_log is not None:
                    prior_text = existing_log.rstrip()
                    # build.log is an artifact of the row's owner: written only while the lease holds
                    self._fence(org_id, app_id, version)
                    await self._write_log(
                        content_root,
                        [prior_text, interrupted] if prior_text else [interrupted],
                    )
                failed_build: Dict[str, Any] = {
                    'status': 'failed',
                    'attempt': prior_attempt,
                    'queuedAt': taken['queuedAt'],
                    'startedAt': taken['startedAt'],
                    'endedAt': now,
                    'phase': phase,
                }
                if not await self._stamp(org_id, app_id, version, failed_build):
                    return False
            finally:
                self._leases.pop(job_key, None)
                self._revoked.discard(job_key)
            self._settled.add(job_key)
            await _BuildFeed(self._server, org_id, app_id, version).status('failed')
            error(
                f'[app_build] {app_id} v{version}: interrupted build exhausted '
                f'attempts ({prior_attempt}/{_MAX_ATTEMPTS})'
            )
            return False
        attempt = prior_attempt + 1

        now = time.time()
        build: Dict[str, Any] = {
            'status': 'building',
            'attempt': attempt,
            'queuedAt': prior.get('queuedAt') or now,
            'startedAt': now,
            'phase': 'materialize',
            'owner': self._owner_record(now),
        }
        if not await self._stamp(org_id, app_id, version, build, expect=take_row):
            # The claim was not confirmed, so this worker may not own the row: look again later
            self._unconfirmed_claims[(org_id, app_id, version)] = now
            self._deferred_rechecks[(org_id, app_id, version)] = float(_OWNER_HEARTBEAT_SECONDS)
            return False
        lease_key = (org_id, app_id, version)
        self._leases[lease_key] = now

        # The live feed carries BOTH channels for this job: batched output
        # lines (apaevt_build) and the coarse card ticker
        # (apaevt_build_status) — created here so the terminal arms below
        # can tick the card's final word.
        feed = _BuildFeed(self._server, org_id, app_id, version)
        log_parts: List[str] = []
        log_written = False
        job_dir = ''
        heartbeat_stop = asyncio.Event()
        heartbeat_task = asyncio.create_task(
            self._heartbeat_loop(org_id, app_id, version, build, heartbeat_stop, asyncio.current_task())
        )
        owned = True

        async def write_log() -> None:
            # build.log is an artifact of the row's owner: written only while the lease holds
            self._fence(org_id, app_id, version)
            # The toolchain env is scrubbed too: the typecheck line names the platform tsc by its path there
            await self._write_log(content_root, log_parts, scrub_roots=[job_dir, _env_dir()])

        async def end_heartbeat() -> None:
            # Called before every terminal or requeue stamp: a heartbeat write
            # still in flight lands first, so a 'building' stamp never follows
            # the outcome.
            heartbeat_stop.set()
            await asyncio.wait({heartbeat_task})

        try:
            # realpath is LOAD-BEARING (not hygiene): a short-path (8.3)
            # jobdir makes pnpm's --filter silently match nothing — see
            # _scratch_root. mkdtemp inherits the root's spelling; resolve
            # the final form regardless of how the root was configured.
            job_dir = os.path.realpath(
                tempfile.mkdtemp(prefix=f'app-build-{os.getpid()}-{app_id}-v{version}-', dir=_scratch_root())
            )
            await self._build(org_id, app_id, version, entry, artifact, content_root, job_dir, build, log_parts, feed)
            await write_log()
            log_written = True
            await end_heartbeat()
            build.update({'status': 'ok', 'phase': 'harvest', 'endedAt': time.time()})
            build.pop('errors', None)
            build.pop('owner', None)
            if await self._stamp(org_id, app_id, version, build):
                self._settled.add(job_key)
            await feed.status('')  # success clears the card
            await self._notify_success(org_id, app_id, entry)
            debug(f'[app_build] {app_id} v{version}: build ok')
            return False
        except (BuildFailure, asyncio.TimeoutError) as exc:
            # USER-visible failure (compile errors, timeout): terminal for
            # this attempt set — recovery is redeploy-to-fix. The error
            # DETAIL rides build.log's failure tail (written before the
            # terminal stamp), never the DB: metadata.build carries
            # status/phase/times only.
            if isinstance(exc, asyncio.TimeoutError):
                phase = str(build.get('phase') or 'build')
                errors = [{'phase': phase, 'message': f'{phase} timed out after {_PHASE_TIMEOUTS.get(phase, 0)}s'}]
            else:
                phase, errors = exc.phase, exc.errors
            log_parts.append(
                f'== failed ({phase}) ==\n'
                + '\n'.join(f'[{e.get("phase", phase)}] {e.get("message", "")}' for e in errors[:_MAX_ERRORS])
            )
            await write_log()
            log_written = True
            await end_heartbeat()
            build.update({'status': 'failed', 'phase': phase, 'endedAt': time.time()})
            build.pop('errors', None)
            build.pop('owner', None)
            if await self._stamp(org_id, app_id, version, build):
                self._settled.add(job_key)
            # Drain the failing phase's buffered lines BEFORE the terminal
            # tick — they are exactly the output that explains the failure.
            await feed.flush()
            await feed.status('failed')
            debug(f'[app_build] {app_id} v{version}: build failed in {phase}')
            return False
        except Exception as exc:
            # PLATFORM failure: bounded retry, then failed with the reason.
            # This arm is deliberately BROAD (user-visible failures were
            # caught above): an UNEXPECTED error — an OS quirk, a store
            # hiccup, a bug — must never strand the row in 'building' with
            # no outcome, so it rides the same infra path: the developer
            # always sees a reasoned failure and the attempt cap still
            # bounds the retries. (CancelledError is a BaseException and
            # passes through — shutdown must not mark rows failed.)
            phase = exc.phase if isinstance(exc, BuildInfraFailure) else str(build.get('phase') or 'build')
            if attempt < _MAX_ATTEMPTS:
                await write_log()
                log_written = True
                await end_heartbeat()
                build.update({'status': 'queued', 'phase': phase})
                build.pop('owner', None)
                await self._stamp(org_id, app_id, version, build)
                await feed.flush()
                await feed.status('queued')
                debug(f'[app_build] {app_id} v{version}: infra failure in {phase}, requeued: {exc}')
                return True
            log_parts.append(f'== failed ({phase}) ==\n{str(exc)[:_MAX_ERROR_CHARS]}')
            await write_log()
            log_written = True
            await end_heartbeat()
            build.update({'status': 'failed', 'phase': phase, 'endedAt': time.time()})
            build.pop('errors', None)
            build.pop('owner', None)
            if await self._stamp(org_id, app_id, version, build):
                self._settled.add(job_key)
            await feed.flush()
            await feed.status('failed')
            error(f'[app_build] {app_id} v{version}: infra failure (attempts exhausted): {exc}')
            return False
        finally:
            heartbeat_task.cancel()
            try:
                await heartbeat_task
            except (asyncio.CancelledError, Exception):
                pass
            try:
                self._fence(org_id, app_id, version)
            except _OwnershipLost:
                owned = False
            self._leases.pop(lease_key, None)
            self._revoked.discard(lease_key)
            # Durable full log beside the artifacts — written before each
            # status stamp above so a delete racing the terminal stamp never
            # gets outlived by a late build.log; still flushed here on
            # BaseException (e.g. shutdown cancel).
            if not log_written and owned:
                await self._write_log(content_root, log_parts, scrub_roots=[job_dir, _env_dir()])
            if job_dir:
                _rmtree(job_dir)

    async def _build(
        self,
        org_id: str,
        app_id: str,
        version: int,
        entry: Dict[str, Any],
        artifact: Dict[str, Any],
        content_root: str,
        job_dir: str,
        build: Dict[str, Any],
        log_parts: List[str],
        feed: _BuildFeed,
    ) -> None:
        """The phase chain for one job (raises on any failure)."""
        from ai.account.store import Store

        raw = Store.instance()._store
        metadata = entry.get('metadata') if isinstance(entry.get('metadata'), dict) else {}
        manifest = metadata.get('manifest') if isinstance(metadata.get('manifest'), dict) else {}
        app_root = str(metadata.get('appRoot') or '')
        # appRoot is the SAME manifest-provenance input as include below —
        # handle_app_add validates it at receipt, but the shape guard
        # re-runs here before it becomes a filesystem path, so a later
        # change to the metadata writer can never turn it into traversal.
        if app_root and (
            app_root.startswith('/')
            or ':' in app_root
            or '\\' in app_root
            or '..' in app_root.split('/')
            or '.' in app_root.split('/')
        ):
            raise BuildFailure('materialize', f'appRoot has an unsafe path shape: {app_root!r}')
        # Include roots are manifest input — the same shape guard the pack
        # applies (workspace-relative, no traversal) re-runs here before any
        # of them becomes a filesystem path or an install filter.
        include_roots = [
            inc
            for inc in ((str(i) for i in (manifest.get('include') or []) if isinstance(i, str)))
            if inc
            and not inc.startswith('/')
            and ':' not in inc
            and '\\' not in inc
            and '..' not in inc.split('/')
            and '.' not in inc.split('/')
        ]
        module_id = str(artifact.get('moduleId') or app_id.replace('.', '_'))

        # ── MATERIALIZE ──────────────────────────────────────────────────
        node = _find_node()
        if not node:
            raise BuildInfraFailure(
                'materialize', 'server build toolchain unavailable: node not found (RR_BUILD_NODE/PATH)'
            )
        pnpm = _find_pnpm()
        if not pnpm:
            raise BuildInfraFailure(
                'materialize', 'server build toolchain unavailable: pnpm not found (RR_BUILD_PNPM/PATH)'
            )
        await feed.set_phase('bootstrap')
        env_dir = await _ensure_toolchain_env(on_line=feed.line)
        await feed.flush()
        build['toolchain'] = {
            'node': os.path.basename(node),
            'rsbuild': _installed_version(env_dir, '@rsbuild/core'),
            'mf': _installed_version(env_dir, '@module-federation/rsbuild-plugin'),
            'typescript': _installed_version(env_dir, 'typescript'),
        }

        ws_dir = os.path.join(job_dir, 'ws')
        os.makedirs(ws_dir, exist_ok=True)
        # ONE store fetch: the retained transport zip, unpacked locally with
        # the receipt guards re-applied. NOT per-file reads of source/ —
        # that would be up to 2000 S3 round-trips.
        # Read through the SAME layer the deploy wrote it with: the file
        # store's handle API, at the deploy's own path form, which returns
        # the bytes exactly as written on every backend. The raw store's
        # read_bytes does not (a text backend decodes the blob as UTF-8).
        import io
        import zipfile

        from ai.account.app_deploy import _ZIP_MAX_ZIPPED
        from ai.account.file_store import MAX_READ_SIZE
        from ai.account.models import RequestContext
        from ai.account.roots import KIND_ORG, format_root

        try:
            org_prefix = f'orgs/{org_id}/files/'
            if not content_root.startswith(org_prefix):
                raise ValueError(f'registry entry carries no usable artifactPath ({content_root!r})')
            home = format_root(KIND_ORG, org_id, by_id=True, rest=content_root[len(org_prefix) :])
            deployer = str(((entry.get('publishedBy') or {}).get('userId')) or '')
            # An internal identity on an org root by id never reads client_id; None, not '', when the row has none
            fs = Store.file_store(RequestContext.internal('app-build'), client_id=deployer or None)
            # Never below the deploy's upload cap: every zip it accepted reads back.
            zip_bytes = await fs.read(
                f'{home}/bundle/{app_id}-v{version:06d}.zip', max_size=max(MAX_READ_SIZE, _ZIP_MAX_ZIPPED)
            )
        except Exception as exc:
            raise BuildInfraFailure('materialize', f'retained transport zip unreadable: {exc}')
        archive = zipfile.ZipFile(io.BytesIO(zip_bytes))
        # A zip retained before the deploy door refused .env files is
        # refused here by the same rule, before any entry reaches the scratch
        # workspace: the build never reads a developer's env file either. An
        # .npmrc holding a registry credential, retained before the door read
        # its content, is refused the same way.
        from ai.account.app_deploy import env_file_refusal, npmrc_token_refusal
        from ai.account.file_store import is_env_file, is_npmrc_file, npmrc_holds_token

        for env_name in archive.namelist():
            if is_env_file(env_name):
                raise BuildFailure('materialize', env_file_refusal(env_name))
        for item in archive.infolist():
            if not item.is_dir() and is_npmrc_file(item.filename) and npmrc_holds_token(archive.read(item)):
                raise BuildFailure('materialize', npmrc_token_refusal(item.filename))
        for item in archive.infolist():
            name = item.filename.replace('\\', '/')
            # ':' in any segment: a drive letter, or an NTFS alternate data stream.
            if name.startswith('/') or '..' in name.split('/') or ':' in name:
                raise BuildFailure('materialize', f'zip entry has an unsafe path: {item.filename!r}')
            # Each segment as a store may read it, uppercased and case-folded
            # first as a case-insensitive filesystem compares names.
            segments = _path_segments(name.upper().casefold())
            # A shipped package tree would be resolved, and its code run, in place of pnpm's.
            if any('node_modules' in reads for reads in segments):
                raise BuildFailure('materialize', f'zip entry {item.filename!r} is inside node_modules')
            # '!' is the bundler's request separator: no path may carry one (in a
            # pnpm-made path it reads as a loader segment, which the guard refuses).
            if '!' in name:
                raise BuildFailure('materialize', f"zip entry {item.filename!r} contains '!'")
            # pnpm also reads package.yaml / package.json5 manifests, which the
            # package.json checks never see: only package.json is accepted.
            if segments and _REFUSED_MANIFESTS.intersection(segments[-1]):
                raise BuildFailure('materialize', f'zip entry {item.filename!r}: use a package.json manifest')
            if item.is_dir():
                continue
            dest = os.path.join(ws_dir, *name.split('/'))
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            with open(dest, 'wb') as handle:
                handle.write(archive.read(item))

        app_dir = os.path.join(ws_dir, *app_root.split('/')) if app_root else ws_dir
        if not os.path.isfile(os.path.join(app_dir, 'package.json')):
            raise BuildFailure('materialize', f'app package.json missing at {app_root or "."!r} in the source tree')

        # The scratch workspace yaml: allowlisted keys, the root package.json's pnpm
        # settings, platform overrides forced; a minimal one when the pack had none.
        ws_yaml_path = os.path.join(ws_dir, 'pnpm-workspace.yaml')
        source_yaml = None
        if os.path.isfile(ws_yaml_path):
            source_yaml = _read_text(ws_yaml_path, 'materialize')
        ignored = _remove_pnpm_configs(ws_dir)
        dropped: List[str] = []
        root_settings: Dict[str, Any] = {}
        try:
            ignored += _neutralize_tool_configs(ws_dir, root_settings)
            patched = _patched_workspace_yaml(source_yaml, app_root, include_roots, dropped, root_settings)
        except RecursionError:
            raise BuildFailure('materialize', 'a package.json or pnpm-workspace.yaml is nested too deeply')
        ignored += [f'pnpm-workspace.yaml:{key}' for key in dropped]
        if ignored:
            log_parts.append('== materialize ==\nignored by the server build: ' + ', '.join(ignored))
        with open(ws_yaml_path, 'w', encoding='utf-8') as handle:
            handle.write(patched)
        # pnpm requires a workspace-root package.json; packs without one get
        # a minimal marker (the root's devDependencies never install anyway).
        root_pkg = os.path.join(ws_dir, 'package.json')
        if not os.path.isfile(root_pkg):
            with open(root_pkg, 'w', encoding='utf-8') as handle:
                json.dump({'name': 'rocketride-app-build-ws', 'private': True}, handle, indent=1)

        _place_platform_tgzs(ws_dir)
        _link_toolchain(job_dir, env_dir)
        out_dir = os.path.join(job_dir, '.out')
        config_path = _emit_config(os.path.join(job_dir, '.build'), app_dir, out_dir, module_id, env_dir)

        # The packed lockfile (when present): pre-install pins for the skew
        # check + drift diff. Absent = the developer didn't pin; fresh
        # resolution is accepted as-is.
        lock_path = os.path.join(ws_dir, 'pnpm-lock.yaml')
        pins_before: Dict[str, Dict[str, str]] = {}
        if os.path.isfile(lock_path):
            lock_text = _read_text(lock_path, 'materialize')
            _refuse_lockfile_paths(lock_text)
            pins_before = _lockfile_importer_pins(lock_text)
            app_pins = pins_before.get(app_root or '.', {})
            react_pin = str(app_pins.get('react') or '')
            if react_pin and not react_pin.split('(', 1)[0].startswith('18.'):
                raise BuildFailure(
                    'materialize',
                    f'react {react_pin} does not satisfy the platform share contract (^18.2.0) — '
                    'the shell provides react 18 singletons at runtime',
                )

        # ── INSTALL ──────────────────────────────────────────────────────
        build['phase'] = 'install'
        build['owner'] = self._owner_record()
        await self._stamp(org_id, app_id, version, build)
        argv = [pnpm, 'install', '--ignore-scripts', '--prefer-offline']
        argv += ['--ignore-pnpmfile', '--config.manage-package-manager-versions=false']
        filters: List[str] = []
        if app_root:
            filters += ['--filter', f'./{app_root}']
            for inc in include_roots:
                if os.path.isfile(os.path.join(ws_dir, *inc.split('/'), 'package.json')):
                    filters += ['--filter', f'./{inc}']
        await feed.set_phase('install')
        # Two runs: resolve in a store inside the job directory, then install exactly the
        # lockfile that was checked. The lockfile each run leaves is checked before the next
        # step; missing = fail closed. The second run is frozen: where the lockfile does not
        # fit the workspace it stops, it does not resolve again.
        # Only the second run is filtered: given a filter that leaves a workspace package out,
        # pnpm 10 installs for real on a --lockfile-only run.
        resolve = ['--no-frozen-lockfile', '--lockfile-only', '--store-dir', os.path.join(job_dir, '.lock-store')]
        # One deadline for both runs: the setting limits the phase, not each run
        loop = asyncio.get_running_loop()
        deadline = loop.time() + _PHASE_TIMEOUTS['install']
        for extra in (resolve, ['--frozen-lockfile'] + filters):
            left = max(1, int(deadline - loop.time()))
            code, out = await _exec(argv + extra, ws_dir, left, on_line=feed.line)
            await feed.flush()
            log_parts.append(f'== install ==\n$ {" ".join(argv + extra)}\n{out}')
            if code < 0:
                raise BuildInfraFailure('install', _signal_reason('pnpm install', code))
            if code != 0:
                raise BuildFailure('install', f'pnpm install failed (exit {code})', _tail_errors('install', out))
            if not os.path.isfile(lock_path):
                raise BuildFailure('install', 'pnpm install did not write pnpm-lock.yaml')
            installed_lock = _read_text(lock_path, 'install')
            _refuse_lockfile_paths(installed_lock, 'install')
        if pins_before:
            drift = _drift_of(pins_before, _lockfile_importer_pins(installed_lock))
            if drift:
                raise BuildFailure(
                    'install',
                    'dependency resolution drifted from the packed lockfile',
                    [{'phase': 'install', 'message': line[:_MAX_ERROR_CHARS]} for line in drift[:_MAX_ERRORS]],
                )

        # ── TYPECHECK — the platform tsc over the user's tsconfig ────────
        build['phase'] = 'typecheck'
        build['owner'] = self._owner_record()
        await self._stamp(org_id, app_id, version, build)
        tsconfig = os.path.join(app_dir, 'tsconfig.json')
        if manifest.get('typecheck') is False:
            # The developer's explicit waiver (appManifest.typecheck: false,
            # the PACKAGE tab's checkbox): the verify gate is a QUALITY
            # gate, not a build necessity — rsbuild transpiles without it,
            # so the app deploys even with type errors. The waiver is
            # recorded in the log, never silent.
            log_parts.append('== typecheck ==\nskipped by appManifest.typecheck: false')
        elif os.path.isfile(tsconfig):
            tsc = _resolve_platform_tsc(env_dir)
            if not tsc:
                raise BuildInfraFailure('typecheck', 'baked typescript missing from the toolchain env')
            await feed.set_phase('typecheck')
            code, out = await _exec(
                [node, tsc, *_TSC_FLAGS, '-p', tsconfig], app_dir, _PHASE_TIMEOUTS['typecheck'], on_line=feed.line
            )
            await feed.flush()
            log_parts.append(f'== typecheck ==\n$ node {tsc} {" ".join(_TSC_FLAGS)} -p {tsconfig}\n{out}')
            if code < 0:
                raise BuildInfraFailure('typecheck', _signal_reason('tsc --noEmit', code))
            if code != 0:
                raise BuildFailure('typecheck', f'tsc --noEmit failed (exit {code})', _tsc_errors(out))

        # ── BUNDLE — the platform's rsbuild + MF ─────────────────────────
        build['phase'] = 'bundle'
        build['owner'] = self._owner_record()
        await self._stamp(org_id, app_id, version, build)
        rsbuild = _resolve_bin(job_dir, '@rsbuild/core', ('rsbuild',))
        if not rsbuild:
            raise BuildInfraFailure('bundle', 'baked rsbuild missing from the toolchain env')
        await feed.set_phase('bundle')
        bundle_argv = _bundle_argv(node, rsbuild, config_path)
        code, out = await _exec(bundle_argv, app_dir, _PHASE_TIMEOUTS['bundle'], on_line=feed.line)
        await feed.flush()
        log_parts.append(f'== bundle ==\n$ node {" ".join(bundle_argv[1:])}\n{out}')
        if code < 0:
            raise BuildInfraFailure('bundle', _signal_reason('rsbuild build', code))
        if code != 0:
            raise BuildFailure('bundle', f'rsbuild build failed (exit {code})', _tail_errors('bundle', out))
        if not os.path.isfile(os.path.join(out_dir, 'remoteEntry.js')):
            raise BuildFailure('bundle', 'build produced no remoteEntry.js — the app cannot be a federation remote')

        # ── HARVEST — local -> store dist/ + manifest assets ─────────────
        build['phase'] = 'harvest'
        build['owner'] = self._owner_record()
        await self._stamp(org_id, app_id, version, build)
        await feed.set_phase('harvest')
        # Manifest-referenced assets: rsbuild only emits what code imports,
        # and the entry token is scoped to dist/ — copy icon/readme in.
        for key in ('icon', 'readme'):
            rel = _safe_asset_rel(manifest.get(key) or '')
            if not rel:
                continue
            src = os.path.join(app_dir, *rel.split('/'))
            # The asset must really live in the app tree: a symlink (for
            # example a pnpm link under node_modules) is not followed out.
            if not _under(src, (os.path.realpath(app_dir),)):
                raise BuildFailure('harvest', f'manifest {key} {rel!r} resolves outside the app')
            if os.path.isfile(src) and not os.path.isfile(os.path.join(out_dir, *rel.split('/'))):
                dest = os.path.join(out_dir, *rel.split('/'))
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                shutil.copyfile(src, dest)
        # Bound the harvest BEFORE reading anything: reject a pathological
        # output tree reasoned here rather than stream it into the store
        # (the raw write path enforces no quota).
        total_bytes = 0
        total_files = 0
        out_root = os.path.realpath(out_dir)
        for dirpath, _dirs, files in os.walk(out_dir):
            for filename in files:
                total_files += 1
                if not _under(os.path.join(dirpath, filename), (out_root,)):
                    raise BuildFailure('harvest', 'a build output file links outside the output directory')
                try:
                    size = os.path.getsize(os.path.join(dirpath, filename))
                except OSError:
                    size = 0
                if size > _HARVEST_MAX_FILE_BYTES:
                    raise BuildFailure(
                        'harvest',
                        f'build output file {filename!r} is {size} bytes (per-file limit {_HARVEST_MAX_FILE_BYTES})',
                    )
                total_bytes += size
        if total_files > _HARVEST_MAX_FILES or total_bytes > _HARVEST_MAX_TOTAL_BYTES:
            raise BuildFailure(
                'harvest',
                f'build output exceeds limits: {total_files} file(s), {total_bytes} bytes '
                f'(limits {_HARVEST_MAX_FILES} files / {_HARVEST_MAX_TOTAL_BYTES} bytes)',
            )
        harvest_files: List[Tuple[str, str]] = []
        for dirpath, _dirs, files in os.walk(out_dir):
            for filename in files:
                abs_path = os.path.join(dirpath, filename)
                rel = os.path.relpath(abs_path, out_dir).replace(os.sep, '/')
                harvest_files.append((rel, abs_path))
        # Upload remoteEntry.js last so its presence in dist/ proves every other file landed.
        harvest_files.sort(key=lambda item: (item[0] == 'remoteEntry.js', item[0]))
        count = 0
        entry_bytes = 0
        digests: Dict[str, str] = {}
        try:
            # Each upload, and the marker, only while this job's lease holds (_fence): once it lapses another
            # worker may be harvesting into the same dist/. _OwnershipLost is a BaseException, so it ends the
            # job rather than reading as a failed store write below
            for rel, abs_path in harvest_files:
                with open(abs_path, 'rb') as handle:
                    data = handle.read()
                self._fence(org_id, app_id, version)
                await raw.write_bytes(f'{content_root}/dist/{rel}', data)
                if rel == 'remoteEntry.js':
                    entry_bytes = len(data)
                digests[rel] = hashlib.sha256(data).hexdigest()
                count += 1
            # The marker names this attempt and claim, and the digest of every file it wrote: recovery adopts
            # the tree only when each file still holds these bytes (_has_harvested_artifact). Two attempts need
            # not build the same bytes, and an upload of an earlier owner still in flight when its lease lapsed
            # can land over one of this attempt's files
            marker = json.dumps(
                {
                    'complete': True,
                    'attempt': int(build.get('attempt') or 0),
                    'startedAt': build.get('startedAt'),
                    'files': count,
                    'entry': 'remoteEntry.js',
                    'entryBytes': entry_bytes,
                    'sha256': digests,
                },
                separators=(',', ':'),
            ).encode('utf-8')
            self._fence(org_id, app_id, version)
            await raw.write_bytes(f'{content_root}/.harvest-complete.json', marker)
        except Exception as exc:
            raise BuildInfraFailure('harvest', f'store write failed after {count} file(s): {exc}')
        log_parts.append(f'== harvest ==\n{count} file(s) -> {content_root}/dist/')

    # ── stamps, log, notifications ────────────────────────────────────────

    def _stamp_lock(self, org_id: str, app_id: str, version: int) -> asyncio.Lock:
        """The lock a job's stamps (phase, outcome and heartbeat) copy and write its build under.

        A store backend need not serialize writes to one row (the OSS meta
        store does, per project): without this lock a heartbeat that copied
        ``phase: 'bundle'`` could commit after the ``harvest`` stamp, and the
        row would read ``bundle`` while the harvest runs. The lock lives as
        long as a stamp holds or waits on it.
        """
        key = (org_id, app_id, version)
        lock = self._stamp_locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._stamp_locks[key] = lock
        return lock

    async def _stamp(
        self, org_id: str, app_id: str, version: int, build: Dict[str, Any], expect: Optional[Dict[str, Any]] = None
    ) -> bool:
        """Persist the build blob + broadcast the org-scoped deploy event; return True when the write landed.

        The copy and the write happen under the job's stamp lock
        (``_stamp_lock``), so stamps land in the order they were made.
        Clients treat the event as cache invalidation and re-fetch versions
        rows (which carry the build fields) — no payload rides the event.
        Raises ``_OwnershipLost`` instead of writing once a running job's lease has lapsed, and when the
        store refuses the write (``expect``, ``_persist_stamp``).
        """
        async with self._stamp_lock(org_id, app_id, version):
            landed = await self._persist_stamp(org_id, app_id, version, build, expect)
        await self._announce_stamp(org_id, app_id)
        return landed

    async def _persist_stamp(
        self, org_id: str, app_id: str, version: int, build: Dict[str, Any], expect: Optional[Dict[str, Any]] = None
    ) -> bool:
        """Write a copy of the build blob to the row (the caller holds the job's stamp lock).

        A running job writes only while its lease holds (``_fence``), and each landed write carrying
        this worker's owner record renews the lease. A ``building`` write that lands a full lease or more
        after the last renewal raises ``_OwnershipLost``: another worker may have reclaimed the row
        meanwhile. Returns True when the write landed.

        The store checks the owner in the same step as the write (``build_write_refusal``): a running
        job's write needs the row to still carry its ``owner.workerId`` and ``startedAt``, and a write that
        takes the row passes ``expect`` (a claim, recovery's verdict). A refused write raises
        ``_OwnershipLost``, and the job writes nothing more (``_revoked``).
        """
        from ai.account import account

        key = (org_id, app_id, version)
        self._fence(org_id, app_id, version)
        if expect is None and key in self._leases:
            expect = {'owner': {'workerId': self._worker_id, 'startedAt': build.get('startedAt')}}
        # The copy sent is the one the lease renews from: a phase stamp may replace build['owner'] while this
        # write is in flight, and the store never got that owner's heartbeat
        submitted = dict(build)
        try:
            await account.deployments_set_build(org_id, app_id, version, submitted, expect=expect)
        except BuildWriteRefused as exc:
            if key in self._leases:
                self._revoked.add(key)
            raise _OwnershipLost(f'{app_id} v{version}: the store refused the write: {exc}') from exc
        except Exception as exc:
            error(f'[app_build] {app_id} v{version}: build stamp failed: {exc}')
            return False
        renewed = self._leases.get(key)
        if renewed is None or submitted.get('status') != 'building':
            return True
        if time.time() - renewed >= _OWNER_LEASE_SECONDS:
            # The write landed after another worker could reclaim the row: this job may no longer own it,
            # so its owner record must not renew the lease
            raise _OwnershipLost(f'{app_id} v{version}: a write landed after the owner lease lapsed')
        owner = submitted.get('owner')
        if (
            isinstance(owner, dict)
            and owner.get('workerId') == self._worker_id
            and isinstance(owner.get('heartbeatAt'), (int, float))
        ):
            self._leases[key] = max(renewed, float(owner['heartbeatAt']))
        return True

    async def _announce_stamp(self, org_id: str, app_id: str) -> None:
        """Broadcast the org-scoped deploy event for a stamp just written."""
        if self._server is not None:
            try:
                from ai.modules.task.deploy_events import broadcast_app_changed

                await broadcast_app_changed(self._server, org_id, app_id, 'build')
            except Exception as exc:
                debug(f'[app_build] deploy event failed: {exc}')

    async def _read_log(self, content_root: str) -> Optional[str]:
        """Read any existing ``build.log`` in full so an interruption footer preserves prior diagnostics.

        Returns ``''`` when the log is confirmed missing or empty, and ``None`` on a read error so
        the caller preserves any unread stored object instead of overwriting it.
        """
        if not content_root:
            return ''
        log_path = f'{content_root}/build.log'
        try:
            from ai.account.store import StorageNotFoundError, Store

            store = Store.instance()._store
            opened = await store.open_read(log_path)
        except (StorageNotFoundError, FileNotFoundError):
            return ''
        except Exception as exc:
            debug(f'[app_build] build.log open failed: {exc}')
            return None
        context = opened.get('context')
        size = int(opened.get('size') or 0)
        try:
            if size <= 0:
                return ''
            chunks = bytearray()
            offset = 0
            while offset < size:
                chunk = await store.read_chunk(log_path, context, offset, min(4_194_304, size - offset))
                if not chunk:
                    break
                chunks.extend(chunk)
                offset += len(chunk)
            if offset < size:
                debug(f'[app_build] build.log short read ({offset}/{size} bytes); preserving stored object')
                return None
            return chunks.decode('utf-8', errors='replace')
        except (StorageNotFoundError, FileNotFoundError):
            return ''
        except Exception as exc:
            debug(f'[app_build] build.log read failed: {exc}')
            return None
        finally:
            try:
                await store.close_read(log_path, context)
            except Exception:
                pass

    async def _write_log(
        self, content_root: str, log_parts: List[str], scrub_roots: Optional[List[str]] = None
    ) -> None:
        """Write the durable full build log beside the version's artifacts.

        The ONLY home of build detail (metadata.build carries no error text)
        and the payload the ``build_log`` verb serves — so the scratch roots
        are scrubbed here, at the write, not at read time.
        """
        if not content_root or not log_parts:
            return
        try:
            from ai.account.store import Store

            text = _scrub_paths('\n\n'.join(log_parts), scrub_roots or [])
            # write_object stores the UTF-8 bytes as given: the build_log verb reads them back through the handle API
            # (open_read / read_chunk), and write_bytes would store them re-encoded on Azure, so a ✓ or … in the
            # build output read back garbled there
            await Store.instance()._store.write_object(f'{content_root}/build.log', text.encode('utf-8'))
        except Exception as exc:
            debug(f'[app_build] build.log write failed: {exc}')

    async def _notify_success(self, org_id: str, app_id: str, entry: Dict[str, Any]) -> None:
        """Refresh the deployer's open sessions — their version now serves."""
        if self._server is None:
            return
        user_id = str(((entry.get('publishedBy') or {}).get('userId')) or '')
        if not user_id:
            return
        try:
            from ai.account.manifest_push import push_refresh

            await push_refresh(self._server, user_id, source='app-build')
        except Exception as exc:
            debug(f'[app_build] refresh push failed: {exc}')


def _tsc_errors(output: str) -> List[Dict[str, str]]:
    """Tsc diagnostics -> bounded error rows (file(line,col): message)."""
    rows = [
        {'phase': 'typecheck', 'message': line.strip()[:_MAX_ERROR_CHARS]}
        for line in output.splitlines()
        if 'error TS' in line
    ]
    return rows[:_MAX_ERRORS] or _tail_errors('typecheck', output)


def _tail_errors(phase: str, output: str) -> List[Dict[str, str]]:
    """The last meaningful output lines as bounded error rows."""
    lines = [line for line in output.splitlines() if line.strip()][-30:]
    return [{'phase': phase, 'message': line[:_MAX_ERROR_CHARS]} for line in lines][-_MAX_ERRORS:] or [
        {'phase': phase, 'message': 'no output captured'}
    ]


# =============================================================================
# MODULE SINGLETON — the doors handle_app_add and the task module use
# =============================================================================

_worker: Optional[AppBuildWorker] = None


def init_worker(server: Any) -> AppBuildWorker:
    """Create (or return) the process's build worker, bound to ``server``."""
    global _worker
    if _worker is None:
        _worker = AppBuildWorker(server)
    return _worker


def get_worker() -> Optional[AppBuildWorker]:
    """The process's build worker, or None before the task module started it."""
    return _worker


def enqueue_build(server: Any, org_id: str, app_id: str, version: int) -> bool:
    """Queue one version's build (the deploy receipt's door).

    Uses the running worker when the task module started one; otherwise a
    no-op — the row stays 'queued' and the next boot's restart sweep picks
    it up (tests and minimal embeddings run no worker).
    """
    worker = _worker
    if worker is None:
        debug(f'[app_build] no worker running — {app_id} v{version} stays queued for the restart sweep')
        return False
    return worker.enqueue(org_id, app_id, version)


__all__ = ['AppBuildWorker', 'BuildFailure', 'BuildInfraFailure', 'enqueue_build', 'get_worker', 'init_worker']
