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
Dependency management for RocketRide Engine.

Every install is made against constraints compiled at run time, by the process
that installs, in two sets. The base set is the engine folder's own files (its
baseline, the shared core), the imported ``ai`` package's and rocketlib's: it
is resolved by itself, and what it resolves to is fixed. The files of the node
folders a process names (a run names its own pipeline's nodes; the server
names none) are resolved together under those fixed versions, so no node
moves a package the engine already has loaded, and no node decides another
run's versions. Nothing is solved ahead of time and nothing is pinned beyond
what those files ask for. The compiled constraints are cached under a digest
of what the files ask for. When the nodes' compile fails, the node, or the two
nodes, that cannot be installed are named (``RequirementsConflict``).

A run may have a folder of its own (``use_environment``): its constraints, its
key and its verdicts are kept there, and what its nodes add is installed into
that folder's ``site-libs``, so no run changes another run's packages or the
server's. Such a run resolves its nodes before it imports any package
(``install_nodes``), so nodes that do not resolve under the base are resolved
with the base files instead, and every base package that resolve moved goes
into the run's own ``site-libs`` at once. A node's own packages go there when
the node asks for them (``depends(<its file>)``). A process that has no folder
installs under the base into the engine's packages, and gets a temporary
folder when a file it installs does not resolve there.

Two modes of operation:
  - Library mode: import and call depends(requirements_file)
  - Main mode: engine depends.py [uv pip arguments]
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import importlib.metadata
import importlib.util
import os
import platform
import re
import shutil
import subprocess
import sys
import threading
import time
from glob import glob
from typing import Optional

# Conditional imports for cross-platform file locking (both are built-in)
if os.name == 'nt':
    import msvcrt
else:
    import fcntl

# engLib is built into engine.exe, always available
from engLib import debug, monitorStatus, error

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

# The engine's own files: its baseline at the root, and those of the shared core every node depends on.
# No other node folder is here: a node's files are inputs only of the process that runs that node
# (use_node_folders), so one node never decides another's versions, and the server resolves none of them.
REQUIREMENTS_GLOBS = [
    'requirement*.txt',
    'nodes/core/**/requirement*.txt',
]

# Override files: unlike constraints, uv overrides REPLACE what packages
# declare. Discovered like requirement files; see packages/ai/src/ai/overrides.txt
# for the policy comment. Named 'overrides.txt' so REQUIREMENTS_GLOBS
# ('requirement*.txt') never sweeps them into the combined requirements.
OVERRIDES_GLOBS = [
    'overrides.txt',
    'nodes/core/**/overrides.txt',
]

# ai's files are globbed under the root of the `ai` package this interpreter
# imports (_ai_root), not under the engine's folder: a dev tree imports ai from
# packages/ai/src while dist/server/ai may be absent or half-copied, and a compile
# without ai's pins and overrides poisons every later install. On a
# deployed server ai ships beside the engine, so this is the same folder.
AI_REQUIREMENTS_GLOBS = ['**/requirement*.txt']
AI_OVERRIDES_GLOBS = ['**/overrides.txt']

# rocketlib's own requirements, beside this file (lib/ or lib/python3.12/).
# rocketlib.types installs them in every engine process; were they not part of
# the compiled set, adding the installed file to it would recompile every process.
LIB_REQUIREMENTS_GLOBS = ['rocketlib/requirement*.txt']

# Hook files: discovered the same way, so one can live wherever its policy is
# actually owned (e.g. ai/common/torch/) rather than only at a shared ancestor
# of every requirements file. See the "Hook files" section below.
HOOKS_GLOBS = [
    '_depends_hooks.py',
    'nodes/core/**/_depends_hooks.py',
    'ai/**/_depends_hooks.py',
]

# Bootstrap tools install outside any constraint, so pin them or they float to 'latest' and a
# later install downgrades them. Lockstep with packages/server/scripts/tasks.js.
_BOOTSTRAP_TOOL_VERSIONS: dict[str, str] = {
    'wheel': '0.47.0',
    'setuptools': '82.0.1',
    'uv': '0.11.25',
}


def _tool_spec(name: str) -> str:
    """Pinned pip spec for a bootstrap tool; bare name if unpinned."""
    version = _BOOTSTRAP_TOOL_VERSIONS.get(name)
    return f'{name}=={version}' if version else name


# Track processed requirements to avoid redundant installs in same session
_processed: set[str] = set()

# One thread of this process at a time resolves and installs into the process's own folder
# (``use_environment``): its files have fixed names, and the engine's install.lock is not held for it
_own_install_lock = threading.RLock()


class _HeldLocks(threading.local):
    """The lock files a thread holds (``FileLock``): one it asks for again is refused, as it would wait for itself."""

    def __init__(self):
        """Start each thread with none."""
        self.paths: set[str] = set()


_held_locks = _HeldLocks()


class ExcludeHookRefused(RuntimeError):
    """An exclude hook refused an install (``_run_exclude_hooks``)."""


class RequirementsConflict(RuntimeError):
    """A node in ``nodes/`` cannot be installed with the engine, or two of them cannot be installed together."""


class InputsUnsettled(RuntimeError):
    """
    The requirement files changed under the compile: one found was gone when read, or ai's are not there yet.

    A build that syncs ai or a node beside a running install replaces those
    files. It says nothing about whether the set resolves: the caller starts
    again (``_constraints_when_settled``).
    """


class _NetworkError(RuntimeError):
    """uv could not reach a package index (matched against raw uv output before tail truncation)."""


#: How often, and how far apart, a compile whose input files changed under it is started again
_SETTLE_TRIES = 6
_SETTLE_SECONDS = 2.0


# ---------------------------------------------------------------------------
# File Locking
# ---------------------------------------------------------------------------


# Path to the progress sidecar file, set when the lock is acquired.
# The lock holder writes status updates here so waiting processes can
# display what is happening instead of a generic "Waiting..." message.
_progress_path: Optional[str] = None

# Track packages currently being downloaded so we can show a combined
# status like "Downloading torch (2.7GiB), transformers (11.4MiB)"
# instead of only the last line uv emitted.
# Each entry is (name, display) where display includes the size suffix.
_downloading: list[tuple[str, str]] = []

# Last message written to the sidecar, used by the heartbeat thread
# to refresh the timestamp so waiting processes see it ticking.
_last_sidecar_message: Optional[str] = None

# Fixed start time written to the sidecar so waiters can compute
# total elapsed time since the install began (not since last write).
_sidecar_start_time: float = 0.0

# Heartbeat thread that re-emits monitorStatus every 5 seconds to
# keep the task startup timeout alive during long silent operations.
_heartbeat_thread: Optional[threading.Thread] = None
_heartbeat_stop: Optional[threading.Event] = None


def _write_sidecar(message: str):
    """Write a progress update to the sidecar file (if lock is held)."""
    global _last_sidecar_message
    _last_sidecar_message = message
    if _progress_path:
        try:
            with open(_progress_path, 'w', encoding='utf-8') as f:
                f.write(f'{_sidecar_start_time}\n{message}\n')
        except OSError:
            pass


def _start_heartbeat():
    """Start the background heartbeat thread."""
    global _heartbeat_thread, _heartbeat_stop, _sidecar_start_time
    _sidecar_start_time = time.time()
    _heartbeat_stop = threading.Event()

    def _heartbeat_loop(stop_event: threading.Event):
        """Re-emit monitorStatus every 5 seconds to reset the task startup timeout."""
        while not stop_event.wait(5.0):
            if _last_sidecar_message:
                monitorStatus(_last_sidecar_message)

    _heartbeat_thread = threading.Thread(target=_heartbeat_loop, args=(_heartbeat_stop,), daemon=True)
    _heartbeat_thread.start()


def _stop_heartbeat():
    """Stop the background heartbeat thread."""
    global _heartbeat_thread, _heartbeat_stop
    if _heartbeat_stop:
        _heartbeat_stop.set()
    if _heartbeat_thread:
        _heartbeat_thread.join(timeout=2.0)
    _heartbeat_thread = None
    _heartbeat_stop = None


def updateProgress(message: str):
    """
    Send a status update to the engine monitor and write the progress sidecar.

    Tracks uv "Downloading <pkg>" / "Downloaded <pkg>" lines to build a
    combined status of all in-flight downloads, e.g. "Downloading torch,
    transformers".  Non-download lines are passed through as-is.
    """
    debug(f'  [uv] {message}')
    stripped = message.strip()

    # uv emits "Downloading <name> (<size>)" when a download starts
    if stripped.startswith('Downloading '):
        display = stripped[len('Downloading ') :]
        # Extract bare name for matching, e.g. "stripe (1.4MiB)" -> "stripe"
        name = display[: display.index(' (')] if ' (' in display else display
        if name and not any(n == name for n, _ in _downloading):
            _downloading.append((name, display))
        # Emit combined status with sizes, e.g. "Downloading torch (2.7GiB), stripe (1.4MiB)"
        combined = f'Downloading {", ".join(d for _, d in _downloading)}'
        monitorStatus(combined)
        _write_sidecar(combined)
        return

    # uv emits "Downloaded <name>" when a download finishes
    if stripped.startswith('Downloaded '):
        name = stripped[len('Downloaded ') :]
        if ' (' in name:
            name = name[: name.index(' (')]
        _downloading[:] = [(n, d) for n, d in _downloading if n != name]
        # If other downloads are still in flight, show them
        if _downloading:
            combined = f'Downloading {", ".join(d for _, d in _downloading)}'
            monitorStatus(combined)
            _write_sidecar(combined)
        else:
            monitorStatus(message)
            _write_sidecar(message)
        return

    # Any non-download line clears the tracking (new phase)
    _downloading.clear()
    monitorStatus(message)
    _write_sidecar(message)


def _read_progress(path: str) -> str:
    """Read the progress sidecar written by the lock holder."""
    try:
        with open(path, 'r', encoding='utf-8') as f:
            lines = f.read().strip().splitlines()
        if len(lines) < 2:
            return ''
        # Line 0 = unix timestamp, line 1 = status message
        started = float(lines[0])
        elapsed = int(time.time() - started)
        return f'{lines[1]} ({elapsed}s)'
    except (OSError, ValueError):
        return ''


#: How long, on Windows, a lock file that cannot be opened is tried again (a scanner holds a file a moment)
_OPEN_RETRY_SECONDS = 30.0


class FileLock:
    """
    Simple cross-platform file lock using exclusive file access.

    While the lock is held, callers use ``updateProgress()`` instead of
    ``monitorStatus()`` so that a sidecar file is kept up to date for
    waiting processes to read.
    """

    def __init__(self, lock_path: str, poll_interval: float = 1.0):
        """Initialize the file lock with path and polling interval."""
        self.lock_path = lock_path
        self.poll_interval = poll_interval
        self._file = None
        self._sidecar_path = lock_path.replace('.lock', '.progress')

    def __enter__(self):
        """
        Acquire the file lock, waiting while another process holds it.

        Raises:
            RuntimeError: This thread holds the lock already.
            OSError: The lock file cannot be opened (a folder this process cannot write; on Windows after
                ``_OPEN_RETRY_SECONDS``), or it cannot be locked for another reason than another process's lock
                (a file system without locks).
        """
        global _progress_path, _sidecar_start_time, _last_sidecar_message
        held = _held_locks.paths
        if self.lock_path in held:
            raise RuntimeError(f'{self.lock_path} is held by this thread already: it would wait for itself')
        os.makedirs(os.path.dirname(self.lock_path), exist_ok=True)

        open_failing_since = None
        # Short exponential backoff for lock contention so concurrent startups
        # do not serialize into a 1.0s staircase, while throttling status
        # messages to poll_interval and preserving poll_interval for Windows
        # open-retry timing.
        wait_step = min(0.02, self.poll_interval)
        last_status_at = float('-inf')
        while True:
            try:
                self._file = open(self.lock_path, 'wb')
                if os.name == 'nt':
                    msvcrt.locking(self._file.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    fcntl.flock(self._file, fcntl.LOCK_EX | fcntl.LOCK_NB)
                # Lock acquired — initialize sidecar state and enable writes
                held.add(self.lock_path)
                _progress_path = self._sidecar_path
                _sidecar_start_time = time.time()
                _last_sidecar_message = None
                return self
            except OSError as e:
                open_failed = self._file is None
                if open_failed:
                    # The open itself failed. Another process's lock never fails it, only the lock call: the
                    # file cannot be opened (a folder this process cannot write, no handle or space left), and
                    # waiting would never end. On Windows a scanner holding the file a moment fails it with the
                    # same error, so it is tried again there, for a while
                    if os.name != 'nt':
                        raise
                    if open_failing_since is None:
                        open_failing_since = time.monotonic()
                    if time.monotonic() - open_failing_since >= _OPEN_RETRY_SECONDS:
                        raise
                else:
                    self._file.close()
                    self._file = None
                    # Another process's lock is refused with one error alone: EACCES from msvcrt.locking
                    # (LK_NBLCK), EWOULDBLOCK from flock. Any other error stays, and waiting would never end
                    contended = e.errno == errno.EACCES if os.name == 'nt' else isinstance(e, BlockingIOError)
                    if not contended:
                        raise
                    open_failing_since = None
                now_mono = time.monotonic()
                if open_failed or now_mono - last_status_at >= self.poll_interval:
                    # Read what the lock holder is doing and include it in our status
                    detail = _read_progress(self._sidecar_path)
                    if detail:
                        monitorStatus(f'Waiting — {detail}')
                    else:
                        monitorStatus('Waiting for another installation to complete...')
                    last_status_at = now_mono
                if open_failed:
                    time.sleep(self.poll_interval)
                else:
                    time.sleep(wait_step)
                    wait_step = min(wait_step * 2.0, min(self.poll_interval, 0.25))

    def __exit__(self, *args):
        """Release the file lock and clean up progress sidecar."""
        global _progress_path
        _held_locks.paths.discard(self.lock_path)
        _progress_path = None
        try:
            os.remove(self._sidecar_path)
        except OSError:
            pass
        if self._file:
            self._file.close()
            self._file = None


# ---------------------------------------------------------------------------
# Environment Bootstrap
# ---------------------------------------------------------------------------


def _get_executable_dir() -> str:
    """Get the directory containing the Python executable."""
    return os.path.dirname(os.path.abspath(sys.executable))


def engine_cache_dir(create: bool = False) -> str:
    """Return (and create if needed) the engine cache directory (``<executable dir>/cache``).

    Single source of truth for the cache location.

    Args:
        create: Create directory if indicated.

    Returns:
        Absolute path to the engine cache directory.
    """
    path = os.path.join(_get_executable_dir(), 'cache')
    if create:
        os.makedirs(path, exist_ok=True)
    return path


def model_cache_dir(name: str, create: bool = True) -> str:
    """Return (and create if required) a per-model cache directory under the engine cache.

    Args:
        name: Subdirectory name for this model's weights/assets.
        create: Create directory if indicated

    Returns:
        Absolute path to the created ``<engine cache>/models/<name>`` directory.
    """
    path = os.path.join(engine_cache_dir(), 'models', name)
    if create:
        os.makedirs(path, exist_ok=True)
    return path


#: The run's own folder (``use_environment``), or None: everything is then kept in the engine's shared cache
_env_dir: Optional[str] = None


def use_environment(env_dir: str) -> None:
    """
    Give this process a folder of its own for what its installs write.

    A run names its folder before its first install. From then on its
    constraints, its key, its combined and overrides files and its
    "satisfied" verdicts are kept under ``<env_dir>/cache``, and what its
    nodes add is installed into ``<env_dir>/site-libs``.
    The base set's files and the excludes file stay in the engine's shared
    cache: they are the same for every run.

    Args:
        env_dir: The run's folder. Its ``cache`` folder is created.
    """
    global _env_dir
    _env_dir = os.path.abspath(env_dir)
    os.makedirs(os.path.join(_env_dir, 'cache'), exist_ok=True)


def _adopt_private_environment() -> None:
    """
    Give a process that has no folder of its own a temporary one, first on its import path.

    A run is given its folder by the server and names it before it imports
    anything. Any other process (a test process, a tool, an engine started by
    hand) installs into the engine's own packages, under the engine's
    versions, until a file it installs needs another version of one of them:
    then it gets a folder here, removed when the process ends, and the
    engine's packages stay as every other process has them loaded. A package
    this process already imported keeps the version it imported.
    """
    import atexit
    import shutil
    import tempfile

    folder = tempfile.mkdtemp(prefix='rr-env-')
    atexit.register(shutil.rmtree, folder, True)
    use_environment(folder)
    target = target_dir()
    os.makedirs(target, exist_ok=True)
    sys.path.insert(0, target)


def _is_base_file(path: str) -> bool:
    """Whether a requirements file is one of the base set's (``_find_requirement_files``)."""
    absolute = os.path.normcase(os.path.abspath(path))
    return any(os.path.normcase(os.path.abspath(found)) == absolute for found in _find_requirement_files())


def _run_cache_dir() -> str:
    """The folder of this process's own constraints, key and verdicts: the run's cache, else the engine's."""
    if _env_dir is None:
        return engine_cache_dir()
    return os.path.join(_env_dir, 'cache')


def target_dir() -> Optional[str]:
    """
    The folder the run's nodes' packages are installed into.

    Returns:
        ``<env_dir>/site-libs``, or None when no environment is set.
    """
    return os.path.join(_env_dir, 'site-libs') if _env_dir is not None else None


def _get_combined_path() -> str:
    """Path to the concatenated requirements file (the constraints-compile input)."""
    return os.path.join(_run_cache_dir(), 'combined.txt')


def _get_constraints_path() -> str:
    """Path to the compiled constraints file applied (``-c``) to every install."""
    return os.path.join(_run_cache_dir(), 'constraints.txt')


def _get_scope_path() -> str:
    """Path to what the run's node files resolved to, kept in an environment: the pins ``install_nodes`` installs."""
    return os.path.join(_run_cache_dir(), 'nodes-constraints.txt')


def _uv_relpath(path: str, exe_dir: str) -> str:
    """
    ``path`` relative to exe_dir (the uv subprocess's cwd); as given when it is on another drive than the engine.

    Every file named to uv through a file-list option (``-c``/``--constraints``,
    ``--override``, ``--excludes``) goes through here: uv splits those values on
    whitespace, so an absolute path under a folder with a space names files that
    do not exist. The engine's cache lies under exe_dir, so its relative form holds
    no space. Single-path values (the compile's input, ``--output-file``, ``-r``,
    ``--target``) and include lines inside a requirements file are read whole.

    Args:
        path: The file to name to uv.
        exe_dir: The folder uv runs in.

    Returns:
        The path relative to exe_dir, or ``path`` itself when it has no relative form.
    """
    try:
        return os.path.relpath(path, exe_dir)
    except ValueError:
        # Windows: a run's folder on another drive has no relative form
        return path


def _constraints_args(constraints_path: str, exe_dir: str) -> list[str]:
    """Return uv ``-c`` args if the constraints file exists and is non-empty, else ``[]``.

    Relative to exe_dir (the subprocess cwd) — uv splits the value on whitespace.
    """
    if os.path.exists(constraints_path) and os.path.getsize(constraints_path) > 0:
        return ['-c', _uv_relpath(constraints_path, exe_dir)]
    return []


#: How every uv install the engine runs places a package's files: copied out of uv's cache, never linked to it.
_UV_LINK_MODE_ARGS = ['--link-mode', 'copy']


def _link_mode_args() -> list[str]:
    """
    ``--link-mode copy`` for a uv install: the engine's site-packages never shares a file with uv's cache.

    uv links an install's files to its own cache by default (hardlinks on
    Windows and Linux, copy-on-write clones on macOS). A hardlinked file has
    two names and one content, so anything that later writes the file in
    place, a copy of another engine's packages over this one included, also
    rewrites the cache entry, and every later install of that version, by any
    engine on the machine, gets the rewritten files. Copying costs the disk of
    a second copy and the time to write it; the cache is unchanged by anything
    done to an installed file.

    Returns:
        The arguments to add to a ``uv pip install`` or ``uv pip sync``.
    """
    return list(_UV_LINK_MODE_ARGS)


def _get_overrides_path() -> str:
    """Path of the combined overrides file in the engine cache."""
    return os.path.join(_run_cache_dir(), 'overrides-combined.txt')


def _install_overrides_path() -> str:
    """
    Path of the overrides an install into the engine's own site-packages is made with.

    In an environment those installs are of files that are no node's of the
    run (``depends``), made against the base constraints: they read the base
    set's overrides, so no node's override reaches the shared packages.

    Returns:
        The base set's combined overrides in an environment, else the cached combined overrides.
    """
    if _env_dir is None:
        return _get_overrides_path()
    return os.path.join(engine_cache_dir(), 'base-overrides.txt')


def _override_args(exe_dir: str, overrides_path: Optional[str] = None) -> list[str]:
    """Return uv ``--override`` args if the combined overrides file is non-empty, else ``[]``.

    Relative to exe_dir (the subprocess cwd) — uv splits the value on whitespace.
    ``overrides_path`` names another file than the cached one: the compile reads
    the one it has just written, before that is swapped in.
    """
    overrides_path = overrides_path or _install_overrides_path()
    if os.path.exists(overrides_path) and os.path.getsize(overrides_path) > 0:
        return ['--override', _uv_relpath(overrides_path, exe_dir)]
    return []


def _run(args: list[str], check: bool = True) -> subprocess.CompletedProcess:
    """
    Run a subprocess command, keeping stdin open until process exits.

    Uses Popen with threads to read stdout/stderr while keeping stdin
    open until the process naturally terminates.

    When spawning engine.exe subprocesses, adds --monitor=App to prevent
    stdin monitor from interfering with the parent process.
    """
    import threading

    # If running engine.exe as subprocess, add --monitor=App
    if args and args[0] == sys.executable:
        args = [args[0], '--monitor=App'] + args[1:]

    debug(f'Running: {" ".join(args)}')

    proc = subprocess.Popen(
        args,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding='utf-8',
        errors='replace',
    )

    # Read stdout/stderr in background threads to avoid blocking
    stdout_data = []
    stderr_data = []

    def read_stdout():
        stdout_data.append(proc.stdout.read())

    def read_stderr():
        stderr_data.append(proc.stderr.read())

    stdout_thread = threading.Thread(target=read_stdout)
    stderr_thread = threading.Thread(target=read_stderr)
    stdout_thread.start()
    stderr_thread.start()

    # Wait for process to exit (stdin stays open)
    proc.wait()

    # Now close stdin (process already exited)
    proc.stdin.close()

    # Wait for output threads to finish
    stdout_thread.join()
    stderr_thread.join()

    stdout = stdout_data[0] if stdout_data else ''
    stderr = stderr_data[0] if stderr_data else ''

    result = subprocess.CompletedProcess(args, proc.returncode, stdout, stderr)

    if check and proc.returncode != 0:
        raise subprocess.CalledProcessError(proc.returncode, args, stdout, stderr)

    return result


def _pip_available():
    """Check if pip module is available."""
    try:
        import importlib.util

        return importlib.util.find_spec('pip') is not None
    except Exception:
        return False


def _ensure_pip():
    """Ensure pip is available using ensurepip."""
    if _pip_available():
        return

    updateProgress('Bootstrapping pip...')

    # Use _run which keeps stdin open until process exits
    try:
        result = _run([sys.executable, '-m', 'ensurepip', '--upgrade'], check=False)

        if result.returncode != 0:
            # Check if pip is available anyway (might have succeeded before error)
            if _pip_available():
                return
            debug(f'Bootstrapping pip failed, output: {result.stderr}')
            raise RuntimeError(f'Failed to bootstrap pip: {_resolver_tail(result.stderr)}')
    except Exception:
        # Check if pip got installed despite exception
        if _pip_available():
            return
        raise


def _uv_abs_path() -> str:
    """Get the absolute path to the uv executable based on platform."""
    exe_dir = _get_executable_dir()
    return os.path.join(exe_dir, 'Scripts', 'uv.exe') if os.name == 'nt' else os.path.join(exe_dir, 'bin', 'uv')


def _uv_available() -> bool:
    """Check if uv executable exists."""
    return os.path.isfile(_uv_abs_path())


def _wheel_available() -> bool:
    """Check if wheel module is available."""
    try:
        import importlib.util

        return importlib.util.find_spec('wheel') is not None
    except Exception:
        return False


def _ensure_wheel():
    """Ensure wheel is installed (needed for building packages with --no-build-isolation)."""
    if _wheel_available():
        return

    updateProgress('Installing wheel...')
    result = _run(
        [sys.executable, '-m', 'pip', 'install', _tool_spec('wheel'), '--quiet', '--disable-pip-version-check'],
        check=False,
    )

    if result.returncode != 0:
        debug(f'Installing wheel failed, output: {result.stderr}')
        error(f'Failed to install wheel: {_resolver_tail(result.stderr)}')
        raise RuntimeError('Failed to install wheel')

    debug('wheel installed successfully')


def _setuptools_available() -> bool:
    """Check if setuptools module is available."""
    try:
        import importlib.util

        return importlib.util.find_spec('setuptools') is not None
    except Exception:
        return False


def _ensure_setuptools():
    """Ensure setuptools is installed in the parent env.

    Required because we compile/install with --no-build-isolation, which means uv
    builds source-only wheels (e.g. docopt 0.6.2, transitively pulled by kokoro →
    misaki → num2words) against the parent env. Several legacy sdists declare
    setup.py-style builds without listing setuptools in build-system.requires,
    so uv can't auto-bootstrap them. Mirroring _ensure_wheel so the parent env
    has the standard PEP 517 backend available at compile/install time.
    """
    if _setuptools_available():
        return

    updateProgress('Installing setuptools...')
    result = _run(
        [sys.executable, '-m', 'pip', 'install', _tool_spec('setuptools'), '--quiet', '--disable-pip-version-check'],
        check=False,
    )

    if result.returncode != 0:
        debug(f'Installing setuptools failed, output: {result.stderr}')
        error(f'Failed to install setuptools: {_resolver_tail(result.stderr)}')
        raise RuntimeError('Failed to install setuptools')

    # Verify installation
    if not _setuptools_available():
        raise RuntimeError('setuptools installed but not found')

    debug('setuptools installed successfully')


def _ensure_uv():
    """Ensure uv is installed."""
    if _uv_available():
        return

    updateProgress('Installing uv...')
    result = _run(
        [sys.executable, '-m', 'pip', 'install', _tool_spec('uv'), '--quiet', '--disable-pip-version-check'],
        check=False,
    )

    if result.returncode != 0:
        debug(f'Installing uv failed, output: {result.stderr}')
        error(f'Failed to install uv: {_resolver_tail(result.stderr)}')
        raise RuntimeError('Failed to install uv')

    # Verify installation. pip can report success WITHOUT producing the
    # executable: after a dirty upgrade (a locked `lib` surviving an engine
    # replacement) a stale uv dist-info sits in site-packages, pip says
    # "requirement already satisfied", and Scripts/uv(.exe) never appears.
    # Force-reinstall regenerates the console script — self-healing the
    # tree instead of dying on it.
    if not _uv_available():
        updateProgress('Repairing uv...')
        result = _run(
            [
                sys.executable,
                '-m',
                'pip',
                'install',
                '--force-reinstall',
                '--no-deps',
                _tool_spec('uv'),
                '--quiet',
                '--disable-pip-version-check',
            ],
            check=False,
        )
        if result.returncode != 0 or not _uv_available():
            raise RuntimeError('uv installed but not found')


def pip(*args) -> bool:
    """
    Run pip command in a platform-independent way.

    This is a simple wrapper around 'python -m pip' for use by modules
    that need to manage packages (e.g., ai.common.opencv for cleanup).

    Usage:
        from depends import pip
        pip('uninstall', '-y', 'opencv-python')
        pip('install', 'some-package>=1.0')

    Args:
        *args: Arguments to pass to pip

    Returns:
        True if command succeeded, False otherwise
    """
    cmd = [sys.executable, '-m', 'pip'] + list(args)
    result = subprocess.run(cmd, capture_output=True, text=True, encoding='utf-8', errors='replace', check=False)
    return result.returncode == 0


def _apply_pywin32_hack():
    """
    Apply pywin32 path hack on Windows if needed.

    pywin32 uses a .pth file to add paths to sys.path at Python startup.
    If pywin32 is installed during a running session, those paths won't
    be available until the next Python restart. This hack adds them manually.
    """
    if platform.system() != 'Windows':
        return

    # Check if pywin32 is installed
    try:
        import importlib.metadata

        importlib.metadata.version('pywin32')
    except Exception:
        return  # Not installed, nothing to do

    # Check if pywintypes is already importable (hack not needed)
    try:
        import pywintypes

        _ = pywintypes
        return
    except ImportError:
        pass

    debug('Applying pywin32 path hack...')
    site_path = _get_site_packages()
    pywin32_paths = ['win32', 'win32/lib', 'Pythonwin']

    for subpath in pywin32_paths:
        full_path = os.path.abspath(os.path.join(site_path, subpath))
        if full_path not in sys.path and os.path.exists(full_path):
            sys.path.append(full_path)
            debug(f'  Added: {full_path}')


def _get_site_packages() -> str:
    """Get the site-packages directory path (platform-specific)."""
    exe_dir = _get_executable_dir()
    if os.name == 'nt':
        return os.path.join(exe_dir, 'lib', 'site-packages')
    else:
        # Unix: lib/python3.X/site-packages
        version = f'python{sys.version_info.major}.{sys.version_info.minor}'
        return os.path.join(exe_dir, 'lib', version, 'site-packages')


def _ensure_site_packages():
    """Ensure site-packages directory exists and is in sys.path."""
    site_packages = _get_site_packages()

    # Create if doesn't exist
    if not os.path.exists(site_packages):
        os.makedirs(site_packages, exist_ok=True)
        debug(f'Created site-packages: {site_packages}')

    # Ensure it's in sys.path
    if site_packages not in sys.path:
        sys.path.append(site_packages)
        debug(f'Added site-packages to sys.path: {site_packages}')


def _is_bootstrapped() -> bool:
    """Whether site-packages, pip, wheel, setuptools, and uv are already present without modifying shared state."""
    site_packages = _get_site_packages()
    if not os.path.isdir(site_packages):
        return False
    if site_packages not in sys.path:
        sys.path.append(site_packages)
    return _pip_available() and _wheel_available() and _setuptools_available() and _uv_available()


def bootstrap():
    """Bootstrap the environment: ensure pip, uv, wheel, setuptools."""
    _ensure_site_packages()  # Must be first!
    _ensure_pip()
    _ensure_wheel()  # Needed for building packages with --no-build-isolation
    _ensure_setuptools()  # Same reason — required by sdists with legacy setup.py builds
    _ensure_uv()


# ---------------------------------------------------------------------------
# Constraints Management
# ---------------------------------------------------------------------------


def _imported_ai_root() -> Optional[str]:
    """Folder of the `ai` package this interpreter imports, found without importing it.

    Importing `ai` here would recurse: ai's own ``__init__`` calls depends().
    ``find_spec`` on a top-level name executes nothing. While `ai` is mid-import
    it returns the spec already in ``sys.modules`` (set before the package body
    runs); otherwise the path finders report where `ai` would load from, the
    same answer a later ``import ai`` gets. None when no `ai` is reachable.
    """
    try:
        spec = importlib.util.find_spec('ai')
    except (ImportError, ValueError):
        # ValueError: an `ai` in sys.modules without a __spec__ (a test stub)
        return None
    locations = list(spec.submodule_search_locations or []) if spec else []
    return os.path.abspath(locations[0]) if locations else None


def _ai_root() -> str:
    """Root of ai's requirement and override files: the imported `ai`, else the engine's own ai/ folder."""
    return _imported_ai_root() or os.path.join(_get_executable_dir(), 'ai')


def _get_lib_dir() -> str:
    """Folder holding this file and the rocketlib package beside it."""
    return os.path.dirname(os.path.abspath(__file__))


def _glob_inputs(sources: list[tuple[str, list[str]]]) -> list[str]:
    """Files matching each (root, patterns) pair, absolute and once each."""
    found = []
    for root, patterns in sources:
        for pattern in patterns:
            for path in glob(os.path.join(root, pattern), recursive=True):
                abs_path = os.path.abspath(path)
                if os.path.isfile(abs_path) and abs_path not in found:
                    found.append(abs_path)
    return found


#: The node folders outside the engine's own ``nodes/`` whose requirement and override files are inputs
#: of this process's constraints (``use_node_folders``)
_node_folders: list[str] = []


def use_node_folders(folders: list[str]) -> None:
    """
    Make the requirement and override files of these node folders inputs of this process's constraints.

    No node folder is an input by itself (only the shared core is, with the
    engine's own files): a process names the folders of the nodes it runs,
    wherever they are (a downloaded node, a node of the node sources), before
    its first install, so one compile covers them all and no other node's
    files are resolved with them. Without this each node's own install would
    add its file to the set and compile again.

    Args:
        folders: The node folders, each holding a node's files at its top. A folder that is not there
            is left out; one named before is not added twice.
    """
    for folder in folders:
        folder = os.path.abspath(folder)
        if os.path.isdir(folder) and folder not in _node_folders:
            _node_folders.append(folder)


def _in_named_node_folder(path: str) -> bool:
    """Whether a file is under a node folder this process named (``use_node_folders``)."""
    absolute = os.path.normcase(os.path.abspath(path))
    return any(absolute.startswith(os.path.normcase(folder) + os.sep) for folder in _node_folders)


def _find_requirement_files() -> list[str]:
    """The base set: requirement files of the engine's folder (its baseline, the shared core), the imported
    ai package and rocketlib. What these resolve to is fixed for every node (``ensure_constraints``).
    """
    return _glob_inputs(
        [
            (_get_executable_dir(), REQUIREMENTS_GLOBS),
            (_ai_root(), AI_REQUIREMENTS_GLOBS),
            (_get_lib_dir(), LIB_REQUIREMENTS_GLOBS),
        ]
    )


def _find_override_files() -> list[str]:
    """The base set's override files: the engine's folder and the imported ai package."""
    return _glob_inputs(
        [
            (_get_executable_dir(), OVERRIDES_GLOBS),
            (_ai_root(), AI_OVERRIDES_GLOBS),
        ]
    )


def _find_node_requirement_files() -> list[str]:
    """Requirement files of the node folders this process named (``use_node_folders``)."""
    return _glob_inputs([(folder, ['**/requirement*.txt']) for folder in _node_folders])


def _find_node_override_files() -> list[str]:
    """Override files of the node folders this process named (``use_node_folders``)."""
    return _glob_inputs([(folder, ['**/overrides.txt']) for folder in _node_folders])


# ---------------------------------------------------------------------------
# Requirement lines and the constraints cache key
# ---------------------------------------------------------------------------

#: A requirement's project name at the start of its line
_PROJECT_NAME = re.compile(r'^([A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?)(.*)$')

#: A comment: ``#`` at the start of a line or after whitespace, as pip and uv read it
_COMMENT = re.compile(r'(^|\s)#.*$')


def _normalize_line(line: str) -> Optional[str]:
    """
    One requirements line as the constraints cache key reads it, or None for a line that asks for nothing.

    The comment and surrounding whitespace go, whitespace runs become one
    space, a project name is written as PEP 503 names it (lower case, runs of
    ``-``, ``_`` and ``.`` as one ``-``), the whitespace in its extras and
    version specifier goes, and its environment marker follows one ``; ``.
    An option line (``--extra-index-url ...``) is kept as written, its
    whitespace collapsed. Two spellings of one requirement are one line;
    a spelling this does not unify reads as another line, which only costs
    a recompile.

    Args:
        line: One line of a requirements or overrides file, continuations joined.

    Returns:
        The normalized line, or None for a blank or comment-only line.
    """
    text = ' '.join(_COMMENT.sub('', line).split())
    if not text:
        return None
    if text.startswith('-'):
        return text
    match = _PROJECT_NAME.match(text)
    if not match:
        return text
    name = re.sub(r'[-_.]+', '-', match.group(1)).lower()
    spec, _, marker = match.group(2).partition(';')
    spec = ''.join(spec.split())
    marker = ' '.join(marker.split())
    return f'{name}{spec}; {marker}' if marker else f'{name}{spec}'


#: The user and password a URL carries before its host: ``scheme://user:password@``
_URL_USERINFO = re.compile(r'([A-Za-z][A-Za-z0-9+.-]*://)[^/\s@]+@')

#: A query parameter whose name says it carries a secret (``?token=``, ``&api_key=``, ``&sig=``...), up to its value
_URL_SECRET_PARAM = re.compile(
    r'([?&][^=&\s#]*(?:token|key|secret|passw|pwd|auth|sig|credential)[^=&\s#]*=)[^&\s#]+', re.I
)


def _redact_line(line: str) -> str:
    """
    A line as a message may show it: the credentials of any URL in it replaced by ``***``.

    Both the user and password before the host and the value of any query
    parameter whose name says it carries a secret (``token``, ``key``,
    ``secret``, ``password``, ``auth``, ``sig``...). Only for messages; the
    line itself is what resolves and what keys a cache.

    Args:
        line: A requirements line or a line of installer output
            (``--extra-index-url https://user:token@host/simple?token=...``).

    Returns:
        The line with every URL's credentials removed.
    """
    return _URL_SECRET_PARAM.sub(r'\1***', _URL_USERINFO.sub(r'\1***@', line))


def _file_lines(path: str, seen: Optional[set] = None, constraint: bool = False) -> list[str]:
    """
    The normalized lines ``path`` asks for, every ``-r``/``-c`` include expanded in its place.

    Includes resolve relative to the including file, as pip and uv read them;
    each file is read once, so an include cycle ends. An unreadable file
    contributes nothing. A remote include (``-r https://...``) is not fetched:
    its directive is kept as a line of its own, so the line itself is part of
    what the file asks for.

    A line reached through a ``-c``/``--constraint`` include is marked ``-c ``:
    a constraint only limits versions and installs nothing, so ``-c pins.txt``
    and ``-r pins.txt`` must not read as the same request. The mark names the
    include's role, never its path, so a copy elsewhere still reads the same.

    Args:
        path: A requirements or overrides file.
        seen: Files already read (internal).
        constraint: Whether ``path`` was reached through a constraint include (internal).

    Returns:
        Its lines, normalized, in order, includes expanded.
    """
    seen = set() if seen is None else seen
    path = os.path.abspath(path)
    # Keyed on the role too: a file included both ways asks for its lines once as each
    key = (os.path.normcase(path), constraint)
    if key in seen:
        return []
    seen.add(key)
    try:
        with open(path, 'r', encoding='utf-8-sig', errors='replace') as f:
            raw = f.read().replace('\\\n', '').splitlines()
    except OSError:
        return []
    lines = []
    for line in raw:
        include = _INCLUDE_DIRECTIVE.match(line)
        if include:
            target = _expand_env(include.group(1) or include.group(2) or include.group(3))
            local = os.path.join(os.path.dirname(path), target)
            if '://' not in target and os.path.isfile(local):
                as_constraint = constraint or line.lstrip().startswith(('-c', '--constraint'))
                lines.extend(_file_lines(local, seen, as_constraint))
            elif '://' not in target:
                # A local include that is not there: kept as its own line, so the resolve meets the missing
                # include itself and says so
                normalized = _normalize_line(line)
                if normalized is not None:
                    lines.append(f'-c {normalized}' if constraint else normalized)
            else:
                # A remote include cannot be read without fetching it: kept as its own line, read by the resolve
                normalized = _normalize_line(line)
                if normalized is not None:
                    lines.append(f'-c {normalized}' if constraint else normalized)
            continue
        normalized = _normalize_line(line)
        if normalized is not None:
            lines.append(f'-c {normalized}' if constraint else normalized)
    return lines


def _set_lines(file_paths: list[str]) -> set[str]:
    """Every normalized line the files ask for, includes expanded, as one set."""
    lines: set[str] = set()
    for path in file_paths:
        lines.update(_file_lines(path))
    return lines


def _compute_hash(requirement_files: list[str], override_files: list[str]) -> str:
    """
    The key the compiled constraints are cached under: what the files ask for, never where they are.

    A digest of the normalized requirement lines and override lines, so a copy
    of the same files, a fresh checkout, a touched file or a comment-only file
    joining the set compiles nothing new. Each line is hashed with its
    ``${VAR}`` references expanded (``_expand_env``), as pip and uv read it, so
    ``alpha>=${MIN}`` under another value is another key and is compiled again
    (``_node_scope_current`` skips the compile on a matching key). Hashed only:
    a value can be a URL carrying credentials, and none is stored.
    """
    hasher = hashlib.md5()
    for kind, files in (('requirement', requirement_files), ('override', override_files)):
        for line in sorted({_expand_env(line) for line in _set_lines(files)}):
            hasher.update(f'{kind}\0{line}\n'.encode('utf-8'))
    return hasher.hexdigest()


#: The most lines of a resolver's output an error carries
_RESOLVER_TAIL_LINES = 5


def _resolver_tail(output: str) -> str:
    """
    The last lines of a resolver's output, made safe to show: one line, bounded, credentials and URLs removed.

    The output can echo an index URL with a password in it, or a token from
    the environment, and the text reaches a client and a job log. It goes
    through the sanitizer the provider messages use
    (``ai.common.egress_chat.sanitize_provider_message``), loaded from its own
    file so nothing of ``ai`` runs (ai's import calls depends()). When that
    file cannot be loaded, the output is withheld rather than shown raw.

    Args:
        output: The resolver's stderr and stdout.

    Returns:
        At most a few hundred characters, safe to show; or a sentence pointing at the server log.
    """
    tail = ' | '.join([line.strip() for line in output.splitlines() if line.strip()][-_RESOLVER_TAIL_LINES:])
    if not tail:
        return 'the resolver gave no output'
    try:
        sanitizer_path = os.path.join(_ai_root(), 'common', 'egress_chat.py')
        spec = importlib.util.spec_from_file_location('_depends_provider_sanitizer', sanitizer_path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module.sanitize_provider_message(tail, keep_end=True)
    except Exception as e:  # noqa: BLE001 - an unloadable sanitizer must withhold, never show raw text
        debug(f'  Could not load the message sanitizer ({e}); withholding the resolver output')
        return "the resolver's output is withheld here; it is in the server's debug trace"


#: How long a replace or remove that Windows refuses is tried again for, while a reader has the file open
_READER_WAIT_SECONDS = 5.0


def _past_readers(change, *paths: str) -> None:
    """
    Replace or remove a file that a process without install.lock may be reading.

    Windows refuses either while the file is open. A reader has one of these
    files open only for as long as it takes to read it, so the change is tried
    again for a while before the refusal stands.

    Args:
        change: ``os.replace`` or ``os.remove``.
        *paths: Its arguments.

    Raises:
        PermissionError: The change is still refused after ``_READER_WAIT_SECONDS``.
    """
    deadline = time.monotonic() + _READER_WAIT_SECONDS
    while True:
        try:
            change(*paths)
            return
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.02)


def _load_stored_hash(hash_file: str) -> Optional[str]:
    """Load the stored hash from file."""
    try:
        with open(hash_file, 'r') as f:
            return f.read().strip()
    except OSError:
        return None


def _save_hash(hash_file: str, hash_value: str):
    """Save the hash to file atomically so concurrent lock-free readers never see a truncated value."""
    tmp_path = f'{hash_file}.tmp.{os.getpid()}.{threading.get_ident()}'
    try:
        with open(tmp_path, 'w') as f:
            f.write(hash_value)
        _past_readers(os.replace, tmp_path, hash_file)
    except BaseException:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass
        raise


#: A requirements line that includes another file: ``-r``/``-c`` (with space, ``=``, or attached) or their long forms, then a path, quoted or bare
_INCLUDE_LINE = re.compile(
    r'^(\s*)(-r|-c|--requirement|--constraint)(\s*=\s*|\s+|(?<=-[rc])(?=\S))("[^"]*"|\'[^\']*\'|\S+)(.*)$'
)


def _absolute_include(line: str, base_dir: str) -> str:
    """
    Rewrite a relative ``-r``/``-c`` include in ``line`` to an absolute path, resolved from ``base_dir``.

    A requirements file names its includes relative to its OWN folder; once its
    text is copied into the combined file in the engine cache, uv would resolve
    them against the cache instead (packages/ai/tests/requirements.txt's
    ``-r ../src/ai/requirements.txt`` read as cache/../src/...). An absolute
    path or a URL is left as written, as is every other line. The path is
    written with forward slashes on every platform: uv reads a backslash in a
    requirements file as an escape, so ``C:\\dir\\x`` became ``C:dirx`` on
    Windows; Windows takes ``C:/dir/x`` as the same file. A path in quotes is
    read without them, as uv reads it, and a rewritten one is written back in
    the same quotes.

    Args:
        line: One line of a requirements or overrides file.
        base_dir: The folder of the file the line came from.

    Returns:
        The line, its include path absolute when it was relative.
    """
    match = _INCLUDE_LINE.match(line)
    if not match:
        return line
    indent, flag, sep, target, rest = match.groups()
    # Take off one pair of matching quotes, kept to put back around the rewritten path
    quote = target[0] if len(target) >= 2 and target[0] == target[-1] and target[0] in '"\'' else ''
    if quote:
        target = target[1:-1]
    if '://' in target or os.path.isabs(target):
        return line
    absolute = os.path.abspath(os.path.join(base_dir, target)).replace('\\', '/')
    return f'{indent}{flag}{sep}{quote}{absolute}{quote}{rest}'


def _combine_requirements(file_paths: list[str], output_path: str):
    """
    Concatenate all requirement files into one, each relative include made absolute from its own file's folder.

    The combined file lives in the engine cache, so an include a file names
    relative to itself is rewritten before it is copied (``_absolute_include``).
    """
    with open(output_path, 'w', encoding='utf-8') as out:
        for path in file_paths:
            out.write(f'# Source: {path}\n')
            base_dir = os.path.dirname(os.path.abspath(path))
            with open(path, 'r', encoding='utf-8-sig') as inp:
                for line in inp.read().splitlines():
                    out.write(_absolute_include(line, base_dir) + '\n')
            out.write('\n')


#: How _compile_constraints() begins the message of a failed resolve; the rest is the resolver's tail
_COMPILE_FAILED = 'Failed to compile constraints: '

#: Before the failure a step met from the wheel cache alone, in the message of one that failed again with the network
_FROM_CACHE_ALONE = 'from the wheel cache alone: '


#: Lower-case substrings in uv output that indicate an unreachable package index rather than a missing package or conflict
_NETWORK_ERROR_MARKERS = (
    'failed to fetch:',
    'error sending request for url',
    'failed to download',
    'network is unreachable',
    'connection refused',
    'no route to host',
    'dns error',
    'failed to lookup address',
)


def _is_offline() -> bool:
    """Whether ``UV_OFFLINE`` is currently set to a truthy value."""
    return os.environ.get('UV_OFFLINE', '').strip().lower() not in ('', '0', 'false')


def _is_network_error(output: str) -> bool:
    """Whether uv error text indicates a failed network fetch rather than a resolution conflict or missing package."""
    lower = output.lower()
    return any(marker in lower for marker in _NETWORK_ERROR_MARKERS)


def _go_online(why: str) -> bool:
    """
    Let uv use the network for the rest of this process, after a step that failed without it.

    A task in a container or a pod starts with ``UV_OFFLINE=1``: uv resolves and installs from the image's
    wheel cache alone, which holds what each of the image's nodes needs. A pipeline whose nodes together
    need something the cache lacks fails that step; it is then run again with the network. The variable is
    cleared for this process, so its later steps do not fail the same way first.

    Args:
        why: What failed, for the log.

    Returns:
        True when the process was offline and is not any more: the caller runs its step again. False when
        it was not offline, so the failure stands.
    """
    if not _is_offline():
        return False
    del os.environ['UV_OFFLINE']
    debug(f'  {why}; trying again with the network')
    updateProgress('Downloading what the wheel cache lacks...')
    return True


def _resolve_from_installed(
    constraints_path: str,
    combined_path: str,
    overrides_path: str,
    base_path: str,
    require_pinned: bool,
) -> bool:
    """Write ``constraints_path`` directly from installed distributions when every dependency is already satisfied.

    Returns True only when ``combined_path`` contains plain PEP 508 requirements (no options, direct URLs,
    or unexpanded variables), no requirement in its transitive closure is touched by ``overrides_path``, and
    every distribution (plus requested extras and active transitive dependencies) is installed in
    ``target_dir()`` or the engine's ``site-packages`` at a version matching ``base_path`` (and already
    pinned there when ``require_pinned`` is True). Any other case returns False so uv resolves as usual.
    """
    if not os.path.isfile(combined_path) or not os.path.isfile(base_path):
        return False
    try:
        from packaging.markers import default_environment
        from packaging.requirements import InvalidRequirement, Requirement
        from packaging.version import InvalidVersion, Version
    except ImportError:
        return False

    def _plain_lines(path: str) -> Optional[list[str]]:
        with open(path, 'r', encoding='utf-8') as f:
            raw_lines = f.read().replace('\\\n', '').splitlines()
        parsed: list[str] = []
        for raw in raw_lines:
            normalized = _normalize_line(raw)
            if normalized is None:
                continue
            line = _expand_env(normalized)
            if line.startswith('-') or '${' in line:
                return None
            parsed.append(line)
        return parsed

    try:
        options, base_pins = _read_pins(base_path)
        pinned: dict[str, Optional[str]] = {}
        for name, version, line in base_pins:
            pinned[name] = None if ';' in line else version

        override_names: set[str] = set()
        if overrides_path and os.path.exists(overrides_path):
            override_lines = _plain_lines(overrides_path)
            if override_lines is None:
                return False
            override_names.update(_distribution_name(Requirement(line).name) for line in override_lines)

        combined_lines = _plain_lines(combined_path)
        if combined_lines is None:
            return False
        queue: list[tuple[Requirement, str]] = [(Requirement(line), '') for line in combined_lines]
    except (OSError, UnicodeDecodeError, InvalidRequirement):
        return False

    if not queue:
        return False

    search_paths = [p for p in (target_dir(), _get_site_packages()) if p and os.path.isdir(p)]
    dists: dict[str, importlib.metadata.Distribution] = {}
    for folder in search_paths:
        for dist in importlib.metadata.distributions(path=[folder]):
            try:
                dist_name = dist.metadata['Name']
            except Exception:  # noqa: BLE001
                continue
            if dist_name:
                dists.setdefault(_distribution_name(dist_name), dist)

    env = default_environment()
    resolved: dict[str, str] = {}
    visited: set[tuple[str, str]] = set()
    try:
        while queue:
            req, active_extra = queue.pop(0)
            if req.marker is not None and not req.marker.evaluate({**env, 'extra': active_extra}):
                continue
            name = _distribution_name(req.name)
            if req.url or name in override_names:
                return False
            dist = dists.get(name)
            if dist is None:
                return False
            installed_ver = Version(dist.version)
            if name in pinned:
                if pinned[name] is None or installed_ver != Version(pinned[name]):
                    return False
            elif require_pinned:
                return False
            if not req.specifier.contains(installed_ver, prereleases=True if name in pinned else None):
                return False
            resolved[name] = pinned.get(name) or dist.version
            provided_extras = {_distribution_name(e) for e in (dist.metadata.get_all('Provides-Extra') or ())}
            wanted_extras = {_distribution_name(e) for e in req.extras}
            if not wanted_extras.issubset(provided_extras):
                return False
            for ext in ('', *sorted(wanted_extras)):
                if (name, ext) in visited:
                    continue
                visited.add((name, ext))
                for raw_dep in dist.requires or ():
                    queue.append((Requirement(raw_dep), ext))
    except (InvalidRequirement, InvalidVersion, TypeError, ValueError):
        return False

    tmp = constraints_path + '.installed'
    try:
        lines = list(options) + [f'{name}=={resolved[name]}' for name in sorted(resolved)]
        with open(tmp, 'w', encoding='utf-8') as f:
            f.write('\n'.join(lines) + ('\n' if lines else ''))
        os.replace(tmp, constraints_path)
    except OSError:
        with contextlib.suppress(OSError):
            os.remove(tmp)
        return False
    return True


def _compile_constraints(
    constraints_path: str,
    combined_path: str,
    overrides_path: str,
    base_path: Optional[str] = None,
    attempt: bool = False,
    excludes: Optional[list[str]] = None,
):
    """Use uv pip compile to generate the constraints file from combined_path and overrides_path.

    uv writes ``--output-file`` only once the resolve succeeds, so a failed
    compile leaves the previous constraints in place.

    Args:
        constraints_path: The file to write.
        combined_path: The requirements to resolve.
        overrides_path: The overrides to resolve them with.
        base_path: Constraints the resolve must keep (``-c``): the base set's versions, when the
            requirements are a node's. None resolves freely.
        attempt: True when the caller resolves another way if this one fails (a run's nodes under the
            base set's versions, before the joint resolve). Such a failure is no error of the run: it is
            raised to the caller and logged at debug only, so a run that then resolves and installs
            carries no error in its status.
        excludes: Packages the resolve leaves out, with what only they need (``--excludes``), written
            beside ``constraints_path`` while it runs. None or empty leaves out nothing.

    Raises:
        RuntimeError: The resolve failed; the message is ``Failed to compile constraints: <resolver tail>``.
    """
    if base_path and _resolve_from_installed(
        constraints_path, combined_path, overrides_path, base_path, require_pinned=True
    ):
        debug(f'Constraints satisfied by installed packages: {constraints_path}')
        return

    if not _uv_available():
        raise RuntimeError('uv executable not found')

    exe_dir = _get_executable_dir()
    updateProgress('Compiling constraints...')

    staged_path = f'{constraints_path}.stage.{os.getpid()}.{threading.get_ident()}'
    # Seed the staged output with existing constraints when present so uv pip compile
    # preserves compatible pin preferences while still committing via atomic os.replace.
    if os.path.isfile(constraints_path):
        try:
            shutil.copyfile(constraints_path, staged_path)
        except OSError:
            pass
    args = [
        _uv_abs_path(),
        'pip',
        'compile',
        combined_path,
        '--output-file',
        staged_path,
        '--python',
        sys.executable,  # Explicitly specify Python version to avoid mismatch
        '--index-strategy',
        'unsafe-best-match',  # Check all indexes for best version
        '--no-build-isolation',  # Don't create temp venvs (engine.exe can't create venvs)
        '--emit-index-url',  # Preserve --extra-index-url etc. so install/dry-run can find packages (e.g. torch+cu128)
    ]
    args.extend(_override_args(exe_dir, overrides_path))
    if base_path:
        # Relative to cwd (exe_dir): uv splits the value on whitespace, as for -c and --override
        args.extend(['--constraints', _uv_relpath(base_path, exe_dir)])
    # Beside the file it compiles, a side file of that file's writer, never the engine cache's own
    excludes_path = constraints_path + '.excludes'
    args.extend(_write_excludes_args(excludes or [], exe_dir, excludes_path))
    debug(f'Compile: {args}')

    def compile_once(offline: bool = False) -> subprocess.CompletedProcess:
        cmd = args + ['--offline'] if offline else args
        return subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            check=False,
            stdin=subprocess.PIPE,
            encoding='utf-8',
            errors='replace',
            cwd=exe_dir,
        )

    def _fallback_to_installed(reason: str) -> bool:
        if (
            base_path
            and not excludes
            and _resolve_from_installed(
                constraints_path, combined_path, overrides_path, base_path, require_pinned=False
            )
        ):
            debug(f'Constraints resolved {reason} from installed packages: {constraints_path}')
            return True
        return False

    try:
        # Single-file and moved-base closures resolve against the run's already-compiled
        # constraints, so try the local uv cache offline first to avoid redundant network
        # round-trips per node; fall back to normal online compile if anything is uncached.
        prefer_offline = (
            bool(base_path)
            and not _is_offline()
            and os.path.basename(combined_path) in ('file-combined.txt', 'moved-combined.txt')
        )
        result = None
        if prefer_offline:
            result = compile_once(offline=True)
            if result.returncode != 0:
                debug('  Offline closure compile missed cache, retrying online')
                result = None
        if result is None:
            result = compile_once()
        if result.returncode != 0:
            offline_tail = None
            if _is_offline():
                if _fallback_to_installed('offline'):
                    return
                # From the wheel cache first; what it cannot resolve is resolved again with the network
                if _go_online('the constraints could not be compiled from the wheel cache'):
                    offline_tail = _resolver_tail(result.stderr)
                    result = compile_once()
            elif _is_network_error(result.stderr):
                # Index unreachable while online: fall back to uv's local cache, then installed packages
                if compile_once(offline=True).returncode == 0:
                    debug(f'Constraints compiled from cache while index unreachable: {constraints_path}')
                    if os.path.exists(staged_path):
                        _past_readers(os.replace, staged_path, constraints_path)
                    return
                if _fallback_to_installed('while index unreachable'):
                    return

            if result.returncode != 0:
                tail = _resolver_tail(result.stderr)
                if offline_tail and offline_tail != tail:
                    # Both failures: the second alone says only that there is no network
                    tail = f'{tail} | {_FROM_CACHE_ALONE}{offline_tail}'
                debug(f'Compiling constraints failed, resolver output: {result.stderr}')
                if not attempt:
                    error(f'{_COMPILE_FAILED}{tail}')
                # Only a failure with no answer from the wheel cache is the network's: when the cache-only
                # compile failed first, its retry with the network failing too says nothing about the conflict,
                # and the caller's joint resolve (from the cache again) must still be tried
                network = offline_tail is None and _is_network_error(result.stderr)
                exc_cls = _NetworkError if network else RuntimeError
                raise exc_cls(f'{_COMPILE_FAILED}{tail}')

        if os.path.exists(staged_path):
            _past_readers(os.replace, staged_path, constraints_path)
    finally:
        # One that cannot be removed is only left behind (the next compile writes over it): raised here,
        # it would take the place of the compile's own result
        try:
            if excludes and os.path.exists(excludes_path):
                os.remove(excludes_path)
        except OSError as e:
            debug(f'  Could not remove {excludes_path}: {e}')
        try:
            if os.path.exists(staged_path):
                os.remove(staged_path)
        except OSError:
            pass

    debug(f'Constraints compiled: {constraints_path}')


def _base_constraints_path() -> str:
    """Path to the base set's compiled constraints: the versions every node resolve must keep."""
    return os.path.join(engine_cache_dir(), 'base-constraints.txt')


def _run_base_constraints_path() -> str:
    """
    The base constraints this process's constraints were resolved under.

    A process with a folder of its own keeps a copy beside them: the shared
    file can be rewritten by another process at any time it does not hold
    install.lock (#4521). Any other process, or a run that has compiled
    nothing yet, reads the shared one.

    Returns:
        The path of the run's copy when there is one, else of the shared base constraints.
    """
    if _env_dir is not None:
        own = os.path.join(_run_cache_dir(), 'base-constraints.txt')
        if os.path.exists(own):
            return own
    return _base_constraints_path()


def _snapshot_base_constraints(data: bytes) -> str:
    """
    Keep these base constraints in a file nothing rewrites, named for its content.

    It is in the engine's cache, not the run's folder, because it is named to uv
    with ``--constraints``, and uv splits that value on spaces, which a run's
    folder may hold. No lock is needed: each writer writes aside under a name
    of its own, and one name is only ever given one content.

    Args:
        data: The base constraints.

    Returns:
        The path of the snapshot.
    """
    name = f'base-constraints.{hashlib.sha256(data).hexdigest()[:16]}.txt'
    snapshot = os.path.join(engine_cache_dir(), name)
    if not os.path.exists(snapshot):
        aside = f'{snapshot}.tmp.{os.getpid()}.{threading.get_ident()}'
        with open(aside, 'wb') as f:
            f.write(data)
        try:
            os.replace(aside, snapshot)
        except OSError:
            # Another run can have put it there first, and be reading it (Windows refuses to replace an open file)
            os.remove(aside)
            if not os.path.exists(snapshot):
                raise
    return snapshot


def _base_constraints_current(base_files: list[str], base_overrides: list[str]) -> bool:
    """Whether base-constraints.txt already exists and matches the current base inputs."""
    cache_dir = engine_cache_dir()
    base_path = _base_constraints_path()
    key_file = os.path.join(cache_dir, 'base.hash')
    return os.path.exists(base_path) and _load_stored_hash(key_file) == _compute_hash(base_files, base_overrides)


def _read_current_base_constraints(base_files: list[str], base_overrides: list[str]) -> Optional[bytes]:
    """
    The shared base constraints, read without install.lock.

    A process that compiles them holds the lock, removes base.hash first, swaps
    the new file in whole and saves the key last. What was read is taken only
    when the key matches the base inputs both before and after the read, and the
    file is still the one that was there before it.

    Args:
        base_files: The base set's requirement files.
        base_overrides: The base set's override files.

    Returns:
        The file's content, or None when it is not current or changed during the
        read: the caller then takes the lock.
    """
    base_path = _base_constraints_path()
    key_file = os.path.join(engine_cache_dir(), 'base.hash')
    key = _compute_hash(base_files, base_overrides)
    try:
        before = os.stat(base_path)
        if _load_stored_hash(key_file) != key:
            return None
        with open(base_path, 'rb') as f:
            data = f.read()
        if _load_stored_hash(key_file) != key:
            return None
        after = os.stat(base_path)
    except OSError:
        return None
    if (before.st_ino, before.st_mtime_ns, before.st_size) != (after.st_ino, after.st_mtime_ns, after.st_size):
        return None
    return data


def _ensure_base_constraints(base_files: list[str], base_overrides: list[str]) -> str:
    """
    Bring the base set's constraints up to date: the engine's baseline, the shared core, ai's and rocketlib's files.

    They are compiled by themselves, with no node's file beside them, and kept
    under a key of what those files ask for: a process whose base files are
    unchanged compiles nothing here. An image ships them compiled, so a task
    in it never resolves the base set (torch's pin among it) as it starts.

    Args:
        base_files: The base set's requirement files.
        base_overrides: The base set's override files.

    Returns:
        The path of the base constraints.

    Raises:
        RuntimeError: The base set does not resolve; the previous base constraints are left as they were.
    """
    cache_dir = engine_cache_dir()
    base_path = _base_constraints_path()
    key_file = os.path.join(cache_dir, 'base.hash')
    key = _compute_hash(base_files, base_overrides)
    if _load_stored_hash(key_file) == key and os.path.exists(base_path):
        return base_path

    debug('Base requirements changed, compiling the base constraints...')
    combined = os.path.join(cache_dir, 'base-combined.txt')
    overrides = os.path.join(cache_dir, 'base-overrides.txt')
    _combine_requirements(base_files, combined)
    _combine_requirements(base_overrides, overrides)
    # No key while the compile runs: one that fails, or a process that stops, compiles again next time
    if os.path.exists(key_file):
        _past_readers(os.remove, key_file)
    _compile_constraints(base_path, combined, overrides)
    _save_hash(key_file, key)
    return base_path


def _write_joined(path: str, base_path: str, scope_path: Optional[str]) -> None:
    """
    Write the constraints every install of this process is made against: the base set's, then its nodes'.

    Each compile writes the indexes it used as option lines (``--index-url``,
    ``--extra-index-url``). A file may name one ``--index-url`` only, so an
    option line is written once: the base's, and of the nodes' only those the
    base did not write.

    Args:
        path: The file to write (replaced whole).
        base_path: The base constraints.
        scope_path: What the process's node files resolved to under them, or None when it named none.
    """
    parts = []
    options: set = set()
    index_named = False
    for source in (base_path, scope_path):
        if not source:
            continue
        kept = []
        with open(source, 'r', encoding='utf-8') as f:
            for line in f.read().rstrip('\n').split('\n'):
                option = line.strip()
                if option.startswith('--'):
                    is_index = option.startswith('--index-url')
                    if option in options or (is_index and index_named):
                        continue
                    options.add(option)
                    index_named = index_named or is_index
                kept.append(line)
        parts.append('\n'.join(kept))
    joined = path + '.joined'
    with open(joined, 'w', encoding='utf-8') as f:
        f.write('\n'.join(parts) + '\n')
    os.replace(joined, path)


def ensure_constraints(requirements: Optional[str] = None) -> str:
    """
    Ensure the constraints file is up to date with the requirement files found now.

    Two sets, compiled apart:

    - **The base set**: the engine folder's own requirement files (its baseline,
      the shared core), the imported ai package's and rocketlib's. It is
      resolved by itself (``_ensure_base_constraints``), and what it resolves
      to is fixed: nothing a node asks for moves a base package's version.
    - **This process's nodes**: the files of the node folders it named
      (``use_node_folders``), and ``requirements``, the file about to be
      installed, when it is no base file. They are resolved together, under
      the base constraints. A node that needs another version of a base
      package does not resolve, and is refused by name.

    No node folder is an input unless this process named it: the server, which
    runs no node, resolves the base set alone, and a run resolves the base set
    and its own pipeline's nodes. The result is cached under a digest of what
    all those files ask for: when it is unchanged nothing is compiled. A set
    that holds no ai requirements is refused: ai's pins and overrides (mcp>=2
    over crewai's cap) would be missing, and the constraints compiled from it
    would fail every later install of ai's requirements.

    The files have fixed names, and the engine's cache is every process's:
    they are written under the engine's install.lock, which this waits for
    while another process holds it, so a tool that asks while a build
    installs never compiles over that install's files. A process with a
    folder of its own (``use_environment``) writes the shared cache for the
    base set alone, and holds the lock for that alone.

    Args:
        requirements: Absolute path of the file being installed, or None.

    Returns:
        The path to the constraints file: the base constraints and, after them, what the nodes resolved to.

    Raises:
        RequirementsConflict: The nodes' compile failed, and probing the node
            folders' files found the node, or the two nodes, that cannot be
            installed with the engine or with each other.
        RuntimeError: The input set holds no ai requirements, a compile
            failed and no node could be named, or a file found was gone when
            it was read (another run replacing that node). Either way, and for a conflict
            too, the cached combined, overrides and constraints files are left
            as they were.
        OSError: The engine's install.lock cannot be opened or locked (``FileLock``).
    """
    if _env_dir is not None:
        return _ensure_constraints(requirements)
    with FileLock(os.path.join(engine_cache_dir(), 'install.lock')):
        return _ensure_constraints(requirements)


def _ensure_constraints(requirements: Optional[str] = None) -> str:
    """
    ``ensure_constraints`` for a caller that holds install.lock already, or that has a folder of its own.

    One with a folder of its own that holds no lock takes it here for the base set's compile, which writes the
    shared cache.

    Args:
        requirements: Absolute path of the file being installed, or None.

    Returns:
        The path to the constraints file.

    Raises:
        RequirementsConflict: As ``ensure_constraints``.
        RuntimeError: As ``ensure_constraints``.
    """
    cache_dir = engine_cache_dir()
    os.makedirs(cache_dir, exist_ok=True)

    # The run's own key in an environment; the base set's key stays in the shared cache
    hash_file = os.path.join(_run_cache_dir(), 'requirements.hash')
    combined_path = _get_combined_path()
    constraints_path = _get_constraints_path()
    overrides_path = _get_overrides_path()

    # The base set, and the files of the nodes this process named
    base_files = _find_requirement_files()
    base_overrides = _find_override_files()
    node_files = _find_node_requirement_files()
    node_overrides = _find_node_override_files()

    # Compared case-folded on Windows: callers pass realpath(__file__), whose
    # drive letter case may differ from the executable's path the globs start at,
    # and a found file counted twice would change the hash on every call
    found = {os.path.normcase(path) for path in base_files + node_files}

    # The file being installed is an input too: a node's, unless it is a base file
    if requirements:
        installed = os.path.abspath(requirements)
        if os.path.normcase(installed) not in found:
            node_files.append(installed)
            found.add(os.path.normcase(installed))

    req_files = base_files + node_files
    override_files = base_overrides + node_overrides
    if not req_files:
        debug('No requirement files found')
        return constraints_path

    # Without ai's own requirements the set is partial (dist/server/ai absent or
    # half-copied): refuse before anything is written, rather than cache
    # constraints that break every later install
    _refuse_partial_set(req_files, found)

    # Compute current hash: what the files ask for, so a copy or a checkout of the
    # same files compiles nothing new. In an environment, also key nodes-constraints.txt
    # on node_files alone: a requirement line that already appears in base_files (e.g. an
    # optional ai/ dependency not installed in site-packages) leaves req_files's flat line
    # hash unchanged, so nodes.hash ensures nodes-constraints.txt is rebuilt for it.
    current_hash = _compute_hash(req_files, override_files)
    stored_hash = _load_stored_hash(hash_file)
    nodes_hash_file = os.path.join(_run_cache_dir(), 'nodes.hash')
    current_nodes_hash = _compute_hash(node_files, override_files) if (_env_dir is not None and node_files) else None
    nodes_current = (
        _env_dir is None
        or (not node_files and not os.path.exists(_get_scope_path()))
        or (
            bool(node_files)
            and os.path.exists(_get_scope_path())
            and _load_stored_hash(nodes_hash_file) == current_nodes_hash
        )
    )

    # Check if rebuild is needed. The derived overrides cache is part of the
    # predicate: install-time _override_args() reads that file, so a missing
    # one (partially cleared cache) while override files exist — or a stale
    # non-empty one after overrides were removed — must trigger a rebuild,
    # not be silently reused.
    overrides_cache_nonempty = os.path.exists(overrides_path) and os.path.getsize(overrides_path) > 0
    # A run with a folder of its own reads its own copy of the base constraints: one without it
    # (a cache written by an earlier engine) is rebuilt, so the copy is taken
    base_own = None if _env_dir is None else os.path.join(_run_cache_dir(), 'base-constraints.txt')
    if (
        current_hash == stored_hash
        and os.path.exists(constraints_path)
        and bool(override_files) == overrides_cache_nonempty
        and (base_own is None or os.path.exists(base_own))
        and nodes_current
    ):
        debug('Constraints are up to date')
        return constraints_path

    debug('Requirements changed, rebuilding constraints...')
    updateProgress('Rebuilding constraints...')

    # A compile, and the probes after a failed one, can outlast a run's startup wait:
    # the heartbeat keeps the status moving. One already running is left to its owner.
    own_heartbeat = _heartbeat_thread is None
    if own_heartbeat:
        _start_heartbeat()

    # Combine requirements and overrides into side files and compile from those:
    # installs read the cached overrides file, so it is swapped in only beside
    # the constraints it was compiled with, never ahead of a compile that fails.
    # Fixed names are safe: every caller holds install.lock, or writes a folder that is its run's alone.
    combined_next = combined_path + '.tmp'
    overrides_next = overrides_path + '.tmp'
    scope_next = constraints_path + '.tmp'
    joint_next = constraints_path + '.joint'
    base_next = None if base_own is None else base_own + '.tmp'
    joint = False
    try:
        try:
            # The base set first, by itself: compiled only when its own files changed. Its files are the shared
            # cache's, written under install.lock: a run with a folder of its own that holds none takes it here,
            # and never calls _ensure_base_constraints() unlocked (avoiding a TOCTOU write race if base changes).
            lock_path = os.path.join(cache_dir, 'install.lock')
            held = lock_path in _held_locks.paths
            # What a run with a folder of its own takes its copy from. Read without the lock when it can be
            # trusted, so a run whose base is current does not wait for another process's install
            base_data = None
            if base_next is not None and not held:
                base_data = _read_current_base_constraints(base_files, base_overrides)
            if base_data is None:
                if base_next is None and not held and _base_constraints_current(base_files, base_overrides):
                    base_path = _base_constraints_path()
                else:
                    with contextlib.nullcontext() if held else FileLock(lock_path):
                        base_path = _ensure_base_constraints(base_files, base_overrides)
                        if base_next is not None:
                            with open(base_path, 'rb') as f:
                                base_data = f.read()
            if base_next is not None:
                # The run compiles against these bytes, whatever happens to the shared file from here on
                base_path = _snapshot_base_constraints(base_data)
                shutil.copyfile(base_path, base_next)

            _combine_requirements(req_files, combined_next)

            # An empty override list yields a zero-byte file, treated as absent
            _combine_requirements(override_files, overrides_next)

            scope_path = None
            if node_files:
                # This process's nodes, together, under the base set's versions
                nodes_combined = combined_next + '.nodes'
                try:
                    _combine_requirements(node_files, nodes_combined)
                    offline = os.environ.get('UV_OFFLINE')
                    try:
                        # A run with a folder of its own resolves again, with the base files, when this
                        # fails: the failure is then an attempt's, and no error in the run's status
                        _compile_constraints(
                            scope_next, nodes_combined, overrides_next, base_path, attempt=_env_dir is not None
                        )
                        debug('  The nodes resolve under the base constraints')
                    except RuntimeError as e:
                        if isinstance(e, _NetworkError):
                            if _env_dir is not None:
                                error(str(e))
                            raise
                        if _env_dir is None:
                            _refuse_unresolved(e, node_files, override_files, base_path)
                        # A run with a folder of its own installs before it imports anything, so it may hold
                        # other versions than the engine's: the base files and its nodes' are resolved together
                        debug(
                            '  The nodes do not resolve under the base constraints; resolving them with the base files'
                        )
                        # A conflict with a base pin is no cache miss: the joint resolve starts from the wheel
                        # cache again, whatever the failed compile tried after it
                        if offline is not None:
                            os.environ['UV_OFFLINE'] = offline
                        # Under a model server torch is never installed (the exclude hooks), so this resolve
                        # leaves it out too. The base files ask for it, and on Linux its CUDA packages do not
                        # resolve from an image's wheel cache: a run offline failed here. A hook's refusal
                        # is its own error, not this resolve's
                        try:
                            joint_excludes = _run_exclude_hooks([])
                        except RuntimeError as refused:
                            error(f"Refusing the nodes' packages: {refused}")
                            raise
                        try:
                            _compile_constraints(joint_next, combined_next, overrides_next, excludes=joint_excludes)
                        except RuntimeError as joint_error:
                            _refuse_unresolved(joint_error, req_files, override_files, excludes=joint_excludes)
                        # The nodes' own closure, at the joint versions: what install_nodes installs
                        _compile_constraints(scope_next, nodes_combined, overrides_next, joint_next)
                        joint = True
                finally:
                    if os.path.exists(nodes_combined):
                        os.remove(nodes_combined)
                scope_path = scope_next

            # The compiles succeeded. The key goes before the files are swapped: a swap that fails leaves
            # no key, so the next call compiles again, rather than a key of the previous set over
            # constraints of this one
            if os.path.exists(hash_file):
                os.remove(hash_file)
            if _env_dir is not None and os.path.exists(nodes_hash_file):
                os.remove(nodes_hash_file)
            if joint:
                # Resolved with the base files: the joint result holds the base's part already
                os.replace(joint_next, constraints_path)
            else:
                _write_joined(constraints_path, base_path, scope_path)
            if _env_dir is not None:
                # The run's node pins are kept beside its constraints, for install_nodes
                if scope_path:
                    os.replace(scope_path, _get_scope_path())
                elif os.path.exists(_get_scope_path()):
                    os.remove(_get_scope_path())
            if base_next is not None:
                os.replace(base_next, base_own)
            os.replace(combined_next, combined_path)
            os.replace(overrides_next, overrides_path)
        except FileNotFoundError as e:
            # Another run replaces a node's folder under its own lock, not install.lock: a file found
            # above can be gone when it is read. Raised as a failed compile, the error callers refuse on
            raise InputsUnsettled(
                f'{_COMPILE_FAILED}{e.filename} went away while the constraints were compiled; start again'
            ) from e
        finally:
            # A side file that cannot be removed is only left behind (the next compile writes over it):
            # raised here, it would take the place of the compile's own refusal, which the caller acts on
            for leftover in (combined_next, overrides_next, scope_next, joint_next, base_next):
                if leftover is None:
                    continue
                try:
                    if os.path.exists(leftover):
                        os.remove(leftover)
                except OSError as e:
                    debug(f'  Could not remove {leftover}: {e}')
    finally:
        # Outside the cleanup above: a side file that cannot be removed must not leave the heartbeat running
        if own_heartbeat:
            _stop_heartbeat()

    # Another run replaces a node's folder under its own lock, so a file hashed above can have been another
    # version by the time it was compiled. The key is saved only while the files still ask for what was
    # hashed; otherwise none is, and the next call compiles again
    if _compute_hash(req_files, override_files) == current_hash and (
        current_nodes_hash is None or _compute_hash(node_files, override_files) == current_nodes_hash
    ):
        _save_hash(hash_file, current_hash)
        if current_nodes_hash is not None:
            _save_hash(nodes_hash_file, current_nodes_hash)
    else:
        debug('  A requirement file changed while the constraints were compiled; no key is saved')

    return constraints_path


def _refuse_unresolved(
    failure: RuntimeError,
    req_files: list[str],
    override_files: list[str],
    base_path: Optional[str] = None,
    excludes: Optional[list[str]] = None,
) -> None:
    """
    Refuse a set whose compile failed, naming the node, or the two nodes, that cannot be installed.

    The probes only add a name to the refusal: one that cannot write or read
    its files leaves the resolver's error.

    Args:
        failure: The failed compile's error.
        req_files: The requirement files whose compile failed.
        override_files: The override files it was compiled with.
        base_path: The base constraints the compile resolved under, or None.
        excludes: The packages the compile left out, left out of the probes too.

    Raises:
        RequirementsConflict: The probes named a node.
        RuntimeError: ``failure`` itself, when they named none.
    """
    try:
        conflict = _conflict(req_files, override_files, base_path, excludes=excludes)
    except OSError as probe_error:
        debug(f'  Could not probe for the conflicting node ({probe_error}); no node is named')
        conflict = None
    if conflict:
        raise RequirementsConflict(conflict) from failure
    raise failure


def _refuse_partial_set(req_files: list[str], found: set) -> None:
    """
    Refuse a requirement set that holds no ai requirements: constraints compiled from it lack ai's pins.

    Args:
        req_files: The requirement files found.
        found: Their paths, case-folded as ``os.path.normcase`` folds them.

    Raises:
        RuntimeError: ai's requirements.txt is not among them.
    """
    ai_requirements = os.path.join(_ai_root(), 'requirements.txt')
    if os.path.normcase(os.path.abspath(ai_requirements)) not in found:
        message = (
            f'Refusing to compile constraints: ai requirements {ai_requirements} not found, '
            f'so the {len(req_files)} requirement file(s) found are a partial set. '
            'Sync the ai package beside the engine, or import ai from a tree that has its requirements.'
        )
        error(message)
        raise InputsUnsettled(message)


def _constraints_when_settled(requirements: Optional[str]) -> str:
    """
    ``_ensure_constraints``, started again while the requirement files change under it.

    Args:
        requirements: Absolute path of the file being installed, or None.

    Returns:
        The path to the constraints file.

    Raises:
        InputsUnsettled: The files were still changing after ``_SETTLE_TRIES`` tries.
        RuntimeError: Whatever else ``_ensure_constraints`` raises, at once.
    """
    for attempt in range(1, _SETTLE_TRIES + 1):
        try:
            return _ensure_constraints(requirements)
        except InputsUnsettled as e:
            if attempt == _SETTLE_TRIES:
                raise
            debug(f'  The requirement files changed under the compile ({e}); try {attempt + 1} of {_SETTLE_TRIES}')
            time.sleep(_SETTLE_SECONDS)
    raise AssertionError('unreachable')


# ---------------------------------------------------------------------------
# Naming the nodes a failed compile cannot install
# ---------------------------------------------------------------------------

#: Above this many node folders with requirement or override files, only each node alone is probed, not each pair
_CONFLICT_PAIR_LIMIT = 12

#: The seconds the probes may take in all. They run under install.lock, every other install waiting, and a
#: compile has no time limit of its own: past this no further probe starts and the resolver's error stands
_CONFLICT_BUDGET_SECONDS = 120


def _node_of(path: str) -> Optional[str]:
    """
    The node folder a file belongs to: ``<name>`` for a file anywhere under ``<engine dir>/nodes/<name>/``,
    or under a node folder this process named (``use_node_folders``).

    Args:
        path: A requirement or override file.

    Returns:
        The folder's name, or None for a file of no node folder (the engine's own, ai's, rocketlib's,
        or any other file outside the engine's ``nodes/`` folder).
    """
    absolute = os.path.normcase(os.path.abspath(path))
    for folder in _node_folders:
        if absolute.startswith(os.path.normcase(folder) + os.sep):
            return os.path.basename(folder)
    try:
        relative = os.path.relpath(os.path.abspath(path), os.path.join(_get_executable_dir(), 'nodes'))
    except ValueError:
        # Another drive than the engine's: no node folder of it
        return None
    parts = relative.split(os.sep)
    if len(parts) < 2 or parts[0] == os.pardir:
        return None
    return parts[0]


def _probe(
    req_files: list[str],
    override_files: list[str],
    base_path: Optional[str] = None,
    excludes: Optional[list[str]] = None,
) -> Optional[str]:
    """
    Compile ``req_files`` with ``override_files`` into temporary files, to see whether they resolve.

    Nothing the installs read is written: the probe's combined, overrides and
    constraints files have names of their own and are removed afterwards. They
    are written to the run's own cache when it has one (``use_environment``),
    else to the engine's: a run resolves its nodes outside the engine's lock.

    Args:
        req_files: The requirement files to resolve together.
        override_files: The override files to resolve them with.
        base_path: The base constraints they must resolve under, or None.
        excludes: The packages the resolve leaves out, or None.

    Returns:
        None when they resolve; else the resolver's last lines (``_resolver_tail``), as the compile reported them.
    """
    cache_dir = _run_cache_dir()
    combined = os.path.join(cache_dir, 'probe-combined.txt')
    overrides = os.path.join(cache_dir, 'probe-overrides.txt')
    constraints = os.path.join(cache_dir, 'probe-constraints.txt')
    try:
        _combine_requirements(req_files, combined)
        _combine_requirements(override_files, overrides)
        try:
            _compile_constraints(constraints, combined, overrides, base_path, excludes=excludes)
        except RuntimeError as e:
            return str(e).removeprefix(_COMPILE_FAILED)
        return None
    finally:
        for leftover in (combined, overrides, constraints):
            if os.path.exists(leftover):
                os.remove(leftover)


def _conflict(
    req_files: list[str],
    override_files: list[str],
    base_path: Optional[str] = None,
    excludes: Optional[list[str]] = None,
) -> Optional[str]:
    """
    Say which node, or which two nodes, the found set cannot be installed with, after its compile failed.

    The files of each node folder (``_node_of``) are probed with every file of
    no node folder among them: first those alone, when there are any, so a
    failure that is no node's doing names no node; then each node with them;
    then, with at most ``_CONFLICT_PAIR_LIMIT`` node folders, each pair of
    nodes with them. Every probe resolves under ``base_path``, the base set's
    versions, and leaves out ``excludes``, as the compile that failed did. The first probe that fails is
    the answer. No probe starts once the probes have taken
    ``_CONFLICT_BUDGET_SECONDS`` in all: every other install waits on them,
    and the resolver's own error is refusal enough.

    Args:
        req_files: The requirement files whose compile failed.
        override_files: The override files it was compiled with.
        base_path: The base constraints the compile resolved under, or None.
        excludes: The packages the compile left out, or None.

    Returns:
        ``<node> cannot be installed with the engine: <resolver tail>``, or
        ``<a> and <b> cannot be installed together: <resolver tail>``; None
        when no node file is involved, the probes name nothing, or their time ran out.
    """
    base_reqs: list[str] = []
    base_overrides: list[str] = []
    node_reqs: dict[str, list[str]] = {}
    node_overrides: dict[str, list[str]] = {}
    for files, base, per_node in ((req_files, base_reqs, node_reqs), (override_files, base_overrides, node_overrides)):
        for path in files:
            name = _node_of(path)
            if name is None:
                base.append(path)
            else:
                per_node.setdefault(name, []).append(path)
    names = sorted(set(node_reqs) | set(node_overrides))
    if not names:
        return None

    def fails(chosen: list[str]) -> Optional[str]:
        return _probe(
            base_reqs + [path for name in chosen for path in node_reqs.get(name, [])],
            base_overrides + [path for name in chosen for path in node_overrides.get(name, [])],
            base_path,
            excludes=excludes,
        )

    deadline = time.monotonic() + _CONFLICT_BUDGET_SECONDS

    def out_of_time() -> bool:
        if time.monotonic() < deadline:
            return False
        debug(f'The probes took over {_CONFLICT_BUDGET_SECONDS}s; no node is named')
        return True

    updateProgress('Finding which nodes cannot be installed together...')
    if base_reqs and fails([]) is not None:
        debug('The files of no node fail to compile without any node; no node is named')
        return None
    for name in names:
        if out_of_time():
            return None
        reason = fails([name])
        if reason is not None:
            return f'{name} cannot be installed with the engine: {reason}'
    if len(names) > _CONFLICT_PAIR_LIMIT:
        debug(f'{len(names)} node folders: over {_CONFLICT_PAIR_LIMIT}, the pairs are not probed')
        return None
    for i, first in enumerate(names):
        for second in names[i + 1 :]:
            if out_of_time():
                return None
            reason = fails([first, second])
            if reason is not None:
                return f'{first} and {second} cannot be installed together: {reason}'
    return None


# ---------------------------------------------------------------------------
# Installation
# ---------------------------------------------------------------------------


def _excludes_content() -> str:
    """Content of uv's resolution-excludes file for this platform.

    Excludes `uv` (bootstrapped by depends.py; pip-installing it crashes on Windows)
    and, on non-Darwin, plain `onnxruntime` (it clobbers onnxruntime-gpu in the same
    folder; the gpu build provides `import onnxruntime`).

    Excludes, on every platform, the three opencv wheels that are not
    `opencv-contrib-python`. All four opencv wheels write the same `cv2` folder and
    each keeps its own install record, so two of them installed together leave one
    wheel's binary under another's record. Packages name them as dependencies
    (easyocr, python-doctr, surya-ocr); with these excluded no resolve can bring one
    in, and `opencv-contrib-python`, the superset, is the only wheel that ever
    writes `cv2`. `ai.common.opencv` installs it.
    """
    # uv itself: bootstrapped here, never installed through a resolve
    excludes = 'uv\n'

    # plain onnxruntime would overwrite the gpu build that shares its folder
    if platform.system() != 'Darwin':
        excludes += 'onnxruntime\n'

    # every opencv wheel but the contrib one, so only one wheel can own cv2
    excludes += 'opencv-python\nopencv-python-headless\nopencv-contrib-python-headless\n'
    return excludes


def _write_excludes_file() -> str:
    """Write uv's resolution-excludes file (rewritten each call) and return its path."""
    excludes_path = os.path.join(engine_cache_dir(), 'excludes.txt')
    with open(excludes_path, 'w', encoding='utf-8') as f:
        f.write(_excludes_content())
    return excludes_path


# ---------------------------------------------------------------------------
# Satisfied-verdict cache
# ---------------------------------------------------------------------------
#
# ``_processed`` spans one process, so every cold engine re-ran the 20-40s uv
# resolve only to conclude that nothing was missing (#2089). Persist that
# verdict instead, keyed by everything a resolve consults.
#
# Two consequences worth knowing. The fingerprint is the whole installed set,
# so installing anything invalidates every file's verdict: on a host where
# nodes install lazily, each install costs one extra resolve per requirements
# file before things settle again. And the key cannot see the resolve's own
# arguments, so _VERDICT_SCHEMA below is bumped whenever those change.
#
# The check and the write both run under the engine-global ``install.lock``
# via depends(), which is what makes the non-atomic _save_hash write safe.
# Per-node locks (#2089 ask 2) would remove that guarantee.

# Bump when the resolve's inputs or semantics change (uv arguments, what the
# key covers), so verdicts recorded under the old behaviour are not reused.
_VERDICT_SCHEMA = '1'


def _verdict_path(requirements_path: str) -> str:
    """Path of the cached verdict for a requirements file."""
    digest = hashlib.md5(os.path.abspath(requirements_path).encode('utf-8')).hexdigest()
    # A file that is no node's of the run installs into the shared site-packages: its verdict is shared too
    cache_dir = _run_cache_dir() if _in_named_node_folder(requirements_path) else engine_cache_dir()
    return os.path.join(cache_dir, 'satisfied', f'{digest}.hash')


def _file_digest(path: str) -> str:
    """Content digest of a file, or empty string when it does not exist."""
    try:
        with open(path, 'rb') as f:
            return hashlib.md5(f.read()).hexdigest()
    except OSError:
        return ''


# A requirements line that pulls in another file: ``-r``/``--requirement`` and
# ``-c``/``--constraint``, with the path after whitespace, ``=``, or attached to ``-r``/``-c``.
_INCLUDE_DIRECTIVE = re.compile(
    r'^\s*(?:-r|-c|--requirement|--constraint)(?:\s*=\s*|\s+|(?<=-[rc])(?=\S))(?:"([^"]+)"|\'([^\']+)\'|(\S+))'
)

# ``${VAR}`` in a requirements file, which pip and uv expand from the
# environment - an include's path included. THEIR RULE EXACTLY, which is
# narrower than a programming language's idea of a name: upper case, digits
# and underscores, nothing else. ``$VAR`` and ``%VAR%`` are not expanded by
# either, and neither is ``${lower}``, so none of the three is expanded here -
# expanding a name the INSTALLER leaves alone is worse than expanding nothing,
# because the cache keys would then read one file and uv another.
_ENV_REFERENCE = re.compile(r'\$\{([A-Z0-9_]+)\}')


def _expand_env(target: str) -> str:
    """``target`` with every ``${VAR}`` the environment holds put in; an unset one is left as written.

    Expanded BEFORE an include's file is looked for, as pip and uv do. An
    include that names a variable (``-r ${EXTRA}.txt``) names a real file
    beside its own once the value is in, so its lines are part of what the
    including file asks for, and its digest part of the verdict key. A
    variable that is NOT set leaves the target as it is, so an include naming
    nothing is still the missing include it looks like.
    """
    return _ENV_REFERENCE.sub(lambda match: os.environ.get(match.group(1), match.group(0)), target)


def _requirements_closure(requirements_path: str) -> list[str]:
    """``requirements_path`` plus every file it pulls in through ``-r`` / ``-c``, recursively.

    Included paths resolve relative to the including file, as pip and uv resolve
    them, with ``${VAR}`` expanded as they expand it (``_expand_env``), so a
    file an include names through a variable is one of the files whose digest
    decides whether the resolve runs again. Each file is visited once, so an
    include cycle terminates.
    """
    closure: list[str] = []
    pending = [os.path.abspath(requirements_path)]
    while pending:
        path = pending.pop(0)
        if path in closure:
            continue
        closure.append(path)
        try:
            # errors='replace' because this decode only feeds directive
            # scanning: the digest is taken from the bytes in _file_digest, so a
            # non-UTF-8 requirements file must not fail the node it belongs to.
            with open(path, 'r', encoding='utf-8-sig', errors='replace') as f:
                # A trailing backslash continues the line, as in pip and uv.
                lines = f.read().replace('\\\n', '').splitlines()
        except OSError:
            continue
        for line in lines:
            match = _INCLUDE_DIRECTIVE.match(line)
            if match:
                target = _expand_env(match.group(1) or match.group(2) or match.group(3))
                pending.append(os.path.normpath(os.path.join(os.path.dirname(path), target)))
    return closure


def _installed_fingerprint() -> Optional[str]:
    """Digest of the *.dist-info / *.egg-info names in site-packages, or ``None``.

    The names carry versions, so an install, upgrade or uninstall changes it.

    ``None`` when the directory cannot be listed. Hashing an empty list instead
    would return the same digest every time, so the key would stop noticing
    installs and every verdict would stay satisfied for ever — a silent stale
    hit. Refusing the key resolves every time instead, which is the safe
    direction. ``bootstrap()`` creates this directory before any key is
    computed, so on the real path it always exists.
    """
    try:
        entries = [e for e in os.listdir(_get_site_packages()) if e.endswith(('.dist-info', '.egg-info'))]
    except OSError:
        return None
    return hashlib.md5('\n'.join(sorted(entries)).encode('utf-8')).hexdigest()


def _verdict_key(requirements_path: str, constraints_path: str) -> Optional[str]:
    """Key under which a "satisfied" verdict for ``requirements_path`` is valid.

    Everything that can change what a resolve concludes is part of it,
    including every file the requirements file includes through ``-r`` / ``-c``.

    Returns ``None`` when the key cannot be computed honestly — a directive
    names something that is not a readable file, or site-packages cannot be
    listed. In
    both cases something the resolve depends on is invisible here, so the key
    would be stable over changing inputs. Refusing it degrades to resolving
    every time, which is the safe direction — a stable key over an unseen
    input keeps reporting "satisfied" after that input gains a dependency.
    """
    closure = _requirements_closure(requirements_path)
    if not all(os.path.isfile(path) for path in closure):
        return None

    installed = _installed_fingerprint()
    if installed is None:
        return None

    parts = [_VERDICT_SCHEMA, sys.executable, sys.version]
    parts.extend(_file_digest(path) for path in closure)

    # WHAT THE LINES MEAN, not only what they say. pip and uv expand ``${VAR}``
    # in a requirements line, so two runs with different values for one
    # variable ask for different packages out of byte-identical files -
    # ``demo @ ${WHEEL_URL}`` is one wheel today and another tomorrow. The
    # digests above cannot see that, and a verdict keyed on them alone stayed
    # "satisfied" across such a change and left the old install in place.
    #
    # So the expanded text of every line this file asks for goes in too,
    # includes resolved (``_file_lines``) and each line's variables put in.
    # Hashed, never stored or logged: a value here can be a URL carrying
    # credentials, and only the digest of it reaches the key.
    parts.append(
        hashlib.md5('\0'.join(_expand_env(line) for line in _file_lines(requirements_path)).encode('utf-8')).hexdigest()
    )

    parts.extend(
        [
            _file_digest(constraints_path),
            _file_digest(_install_overrides_path()),
            _excludes_content(),
            installed,
        ]
    )
    # NUL-separated: none of the parts can contain it, so field boundaries
    # stay unambiguous even though two of them are multi-line text.
    return hashlib.md5('\0'.join(parts).encode('utf-8')).hexdigest()


def _verdict_cached(requirements_path: str, constraints_path: str) -> bool:
    """True when a previous resolve recorded this requirements file as satisfied under the current key.

    An unreadable cache, or a key the closure refuses to produce, is a miss —
    never an error. The cache is an optimisation: anything it cannot answer
    must fall back to resolving, not fail the node that asked.
    """
    try:
        stored = _load_stored_hash(_verdict_path(requirements_path))
        if stored is None:
            return False
        key = _verdict_key(requirements_path, constraints_path)
        return key is not None and stored == key
    except Exception as e:  # noqa: BLE001 - a cache read must never fail an install
        debug(f'  Could not read the satisfied verdict ({e}); resolving instead')
        return False


def _save_verdict(requirements_path: str, constraints_path: str):
    """Record that ``requirements_path`` is satisfied under the current key.

    Best effort, like the progress sidecar: the verdict only saves the next
    process a resolve, so a cache that cannot be written must not fail an
    install that succeeded.
    """
    try:
        key = _verdict_key(requirements_path, constraints_path)
        if key is None:
            debug(f'  Not recording a verdict: an include of {requirements_path} does not resolve')
            return
        verdict_file = _verdict_path(requirements_path)
        os.makedirs(os.path.dirname(verdict_file), exist_ok=True)
        _save_hash(verdict_file, key)
    except Exception as e:  # noqa: BLE001 - a cache write must never fail an install
        debug(f'  Could not record the satisfied verdict ({e}); the next process will resolve again')


# ---------------------------------------------------------------------------
# Hook files
# ---------------------------------------------------------------------------


def _find_hook_files() -> list[str]:
    """Every `_depends_hooks.py` matching HOOKS_GLOBS, same root as requirement files."""
    executable_dir = _get_executable_dir()
    found = []
    for pattern in HOOKS_GLOBS:
        full_pattern = os.path.join(executable_dir, pattern)
        for path in glob(full_pattern, recursive=True):
            abs_path = os.path.abspath(path)
            if os.path.isfile(abs_path) and abs_path not in found:
                found.append(abs_path)
    return found


def _load_hook_module(path: str):
    """Import a hook file by path, under a name unique to that path."""
    import importlib.util

    name = f'_rocketride_depends_hook_{hashlib.md5(path.encode("utf-8")).hexdigest()}'
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run_exclude_hooks(packages: list[str]) -> list[str]:
    """Call every discovered hook's `excludes` once, merging the names it returns.

    A hook computes its excludes dynamically — that's the reason it's a .py
    file and not a static excludes.txt — so refusing outright, when no valid
    exclude list exists for this install, is a legitimate terminal case of
    that computation: a hook raises, and that propagates to the caller
    wrapped in an ExcludeHookRefused (a RuntimeError), so every refusal reads the same way regardless
    of the exception type the hook used.

    ``packages`` are the names an install would add. A run's joint resolve (``ensure_constraints``) asks
    before any plan exists, with none: what a hook would leave out of every install.
    """
    excludes: set[str] = set()
    for path in _find_hook_files():
        hook = _load_hook_module(path)
        hook_excludes = getattr(hook, 'excludes', None)
        if hook_excludes is None:
            continue
        try:
            result = hook_excludes(packages)
        except Exception as e:
            raise ExcludeHookRefused(str(e)) from e
        if result:
            excludes.update(result)
    return sorted(excludes)


def _write_excludes_args(names: list[str], exe_dir: str, path: Optional[str] = None) -> list[str]:
    """``--excludes`` args for an arbitrary name list, or [] when there is none.

    The names are written to ``path``, by default ``excludes-combined.txt`` in the engine's cache.
    """
    if not names:
        return []
    if path is None:
        path = os.path.join(engine_cache_dir(create=True), 'excludes-combined.txt')
    with open(path, 'w', encoding='utf-8') as f:
        f.write(''.join(f'{name}\n' for name in names))
    # Relative to cwd (exe_dir) — uv splits the value on whitespace (#1256).
    return ['--excludes', _uv_relpath(path, exe_dir)]


def _install_dry_run(requirements_path: str, constraints_path: str) -> list[str]:
    """
    Run uv pip install --dry-run and return list of packages that would be installed.

    Returns empty list if all requirements are already satisfied.
    Raises RuntimeError if dependency resolution fails.
    """
    if not _uv_available():
        raise RuntimeError('uv executable not found')

    exe_dir = _get_executable_dir()
    args = [
        _uv_abs_path(),
        'pip',
        'install',
        '--python',
        sys.executable,
        '-r',
        requirements_path,
        '--index-strategy',
        'unsafe-best-match',
        '--no-build-isolation',
        '--dry-run',
        '--no-color',
    ]

    # uv splits --excludes on whitespace, so an absolute path with a space (macOS
    # "Application Support") breaks resolution; pass it relative to the cwd (exe_dir).
    # See #1256.
    args.extend(['--excludes', _uv_relpath(_write_excludes_file(), exe_dir)])

    args.extend(_constraints_args(constraints_path, exe_dir))
    args.extend(_override_args(exe_dir))

    debug(f'Dry-run: {args}')
    result = subprocess.run(
        args,
        capture_output=True,
        text=True,
        encoding='utf-8',
        errors='replace',
        check=False,
        stdin=subprocess.PIPE,
        cwd=exe_dir,
    )

    if result.returncode != 0:
        output = (result.stderr + result.stdout).strip()
        tail = _resolver_tail(output)
        debug(f'Dry-run failed (rc={result.returncode}), resolver output: {output}')
        error(f'Dependency resolution failed for {requirements_path}: {tail}')
        raise RuntimeError(f'Dependency resolution failed: {tail}')

    # Parse packages from output — lines starting with "+ "
    packages = []
    for line in (result.stderr + result.stdout).splitlines():
        line = line.strip()
        if line.startswith('+ '):
            # Line format: "+ package==version" or "+ package[extra]==version"
            pkg = line[2:].strip()
            if '==' in pkg:
                pkg = pkg.split('==')[0]
            if '[' in pkg:
                pkg = pkg.split('[')[0]
            packages.append(pkg)

    return packages


def _install_requirements(requirements_path: str, constraints_path: str):
    """
    Install requirements using uv with constraints.

    Runs a dry-run first to check if anything needs installing. If all
    requirements are satisfied, skips the install entirely. Otherwise,
    streams download and install progress through updateProgress().
    """
    debug(f'Installing requirements from: {requirements_path}')

    # Skip empty requirements files (comments/blanks only) to avoid uv warnings
    with open(requirements_path, 'r', encoding='utf-8-sig') as f:
        has_deps = any(line.strip() and not line.strip().startswith('#') for line in f)
    if not has_deps:
        debug(f'  Empty requirements file, skipping: {requirements_path}')
        return

    # A previous process already resolved this file against this environment
    # and found it satisfied: nothing to install, and nothing to resolve.
    if _verdict_cached(requirements_path, constraints_path):
        debug(f'  Satisfied verdict cached, skipping resolve: {requirements_path}')
        return

    # Start heartbeat early — the dry-run can block on uv's internal lock
    # for minutes, and we need monitorStatus events to keep the task startup
    # timeout alive during that time.
    _start_heartbeat()
    try:
        try:
            return _install_requirements_inner(requirements_path, constraints_path)
        except ExcludeHookRefused:
            # A refusal is no cache miss: nothing is tried again with the network
            raise
        except RuntimeError as offline_error:
            # From the wheel cache first; what it lacks is downloaded
            if not _go_online(f'{os.path.basename(requirements_path)} could not be installed from the wheel cache'):
                raise
            try:
                return _install_requirements_inner(requirements_path, constraints_path)
            except ExcludeHookRefused:
                raise
            except RuntimeError as e:
                raise RuntimeError(f'{e} | {_FROM_CACHE_ALONE}{offline_error}') from e
    finally:
        _stop_heartbeat()


def _install_requirements_inner(requirements_path: str, constraints_path: str):
    """Inner install logic, runs under the heartbeat thread."""
    import importlib

    # Check what needs to be installed (raises on failure)
    packages = _install_dry_run(requirements_path, constraints_path)
    debug(f'Dry-run found {len(packages)} packages to install: {packages}')

    # A hook may refuse before anything is fetched, so nothing lands in
    # site-packages; it may also ask for extra excludes, reused below for the
    # real install (whose own resolution can differ from this dry run).
    try:
        hook_excludes = _run_exclude_hooks(packages)
    except RuntimeError as e:
        error(f'Refusing {requirements_path}: {e}')
        raise

    # If dry-run returned empty list, all packages are satisfied
    if len(packages) == 0:
        debug(f'All requirements satisfied: {requirements_path}')
        _save_verdict(requirements_path, constraints_path)
        return

    # Format status message: show up to 5 packages, or 4 + "..." if more than 5
    if len(packages) <= 5:
        pkg_list = ', '.join(packages)
    else:
        pkg_list = ', '.join(packages[:4]) + ', ...'
    updateProgress(f'Installing {pkg_list}')

    # Build uv command
    exe_dir = _get_executable_dir()
    uv_args = [
        _uv_abs_path(),
        'pip',
        'install',
        '-r',
        requirements_path,
        '--python',
        sys.executable,
        '--index-strategy',
        'unsafe-best-match',
        '--no-build-isolation',  # Don't create temp venvs (engine.exe can't create venvs)
    ]

    # Relative to cwd (exe_dir) — see the --excludes note in _install_dry_run (#1256).
    uv_args.extend(['--excludes', _uv_relpath(_write_excludes_file(), exe_dir)])

    uv_args.extend(_constraints_args(constraints_path, exe_dir))
    uv_args.extend(_write_excludes_args(hook_excludes, exe_dir))
    uv_args.extend(_override_args(exe_dir))
    uv_args.extend(_link_mode_args())

    # Run uv and stream output (heartbeat is already running from the caller)
    _run_uv_install(uv_args, exe_dir, requirements_path)

    # Invalidate import caches so Python can find newly installed packages
    importlib.invalidate_caches()

    # Clear path importer cache for site-packages to force re-scan
    sys.path_importer_cache.pop(_get_site_packages(), None)

    # The install changed the installed set: record the verdict against it.
    _save_verdict(requirements_path, constraints_path)

    debug(f'Installed: {requirements_path}')


def _run_uv_install(uv_args: list[str], exe_dir: str, what: str, *, log_error: bool = True) -> None:
    """
    Run one ``uv pip install``, its output streamed to the client as progress.

    Args:
        uv_args: The whole command line.
        exe_dir: The engine's folder, the command's cwd.
        what: What is being installed, for the error.

    Raises:
        RuntimeError: uv failed; the message is ``Failed to install <what>: <installer tail>``.
    """
    debug(f'Install: {uv_args}')
    proc = subprocess.Popen(
        uv_args,
        cwd=exe_dir,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding='utf-8',
        errors='replace',
        bufsize=1,
    )
    output_lines = []
    for line in proc.stdout:
        line = line.rstrip()
        output_lines.append(line)
        # A progress line reaches the client: an index URL in it shows no credential
        updateProgress(_redact_line(line))
    proc.wait()

    if proc.returncode != 0:
        output_text = '\n'.join(output_lines)
        # The last lines of the output, made safe to show; the full text only in the debug trace
        tail = _resolver_tail(output_text)
        debug(f'Installation failed, installer output: {output_text}')
        if log_error:
            error(f'Installation failed: {tail}')
        exc_cls = _NetworkError if _is_network_error(output_text) else RuntimeError
        raise exc_cls(f'Failed to install {what}: {tail}')


# ---------------------------------------------------------------------------
# A run's own packages
# ---------------------------------------------------------------------------


def _distribution_name(name: str) -> str:
    """A distribution's name as two spellings of it compare equal: lower case, ``_`` and ``.`` as ``-``."""
    return re.sub(r'[-_.]+', '-', name).lower()


def _installed_versions(folder: str) -> dict[str, str]:
    """
    The distributions installed in one folder.

    Args:
        folder: A site-packages folder, or a ``--target`` folder. One that is not there holds none.

    Returns:
        Each distribution's version by its normalised name.
    """
    versions: dict[str, str] = {}
    for dist in importlib.metadata.distributions(path=[folder]):
        try:
            name = dist.metadata['Name']
            if name:
                versions[_distribution_name(name)] = dist.version
        except Exception as e:  # noqa: BLE001 - a broken dist-info only means its pin is installed again
            debug(f'  Could not read an installed distribution in {folder}: {e}')
    return versions


def _read_pins(path: str) -> tuple[list[str], list[tuple[str, Optional[str], str]]]:
    """
    The option lines and the requirement lines of a compiled constraints file (a ``uv pip compile`` output).

    Args:
        path: The compiled file.

    Returns:
        The option lines (``--index-url ...``), and for each requirement its normalised name, the version
        it is pinned at (None for a line that is no ``name==version`` pin) and its whole line, comment
        removed, an environment marker kept.
    """
    options: list[str] = []
    pins: list[tuple[str, Optional[str], str]] = []
    with open(path, 'r', encoding='utf-8') as f:
        for raw in f.read().splitlines():
            line = _COMMENT.sub('', raw).strip()
            if line.startswith('-'):
                options.append(line)
                continue
            match = _PROJECT_NAME.match(line)
            if not match:
                continue
            spec = match.group(2).partition(';')[0].strip()
            version = spec[2:].strip() if spec.startswith('==') else None
            pins.append((_distribution_name(match.group(1)), version, line))
    return options, pins


def _missing_scope_pins(scope_path: str, target: str) -> tuple[list[str], list[tuple[str, str]]]:
    """Return index options and pins from a resolved closure that are neither excluded nor already installed."""
    engine = _installed_versions(_get_site_packages())
    present = _installed_versions(target)
    excluded = {_distribution_name(name) for name in _excludes_content().split()}

    options, scope = _read_pins(scope_path)
    pins = [
        (name, line)
        for name, version, line in scope
        if name not in excluded and (version is None or version not in (engine.get(name), present.get(name)))
    ]
    return options, pins


def _node_install_lines(scope_path: str, target: str) -> tuple[list[str], list[str]]:
    """
    What of a resolved closure is still to install into the run's own folder.

    A pin the engine's own site-packages holds at exactly that version is
    left to the engine, as is one the run's folder holds already; a name the
    engine excludes (``_excludes_content``, the exclude hooks) is never installed.

    Args:
        scope_path: A resolved closure (a ``uv pip compile`` output): a requirement file's, or the moved
            base packages' (``_install_moved_base``).
        target: The run's package folder.

    Returns:
        The lines of the file to hand to uv (the index option lines, then the pins), and the names it installs.

    Raises:
        ExcludeHookRefused: An exclude hook refused the install.
    """
    options, pins = _missing_scope_pins(scope_path, target)

    # A hook may refuse before anything is fetched, or name more to leave out
    try:
        hook_excluded = {_distribution_name(name) for name in _run_exclude_hooks([name for name, _ in pins])}
    except RuntimeError as e:
        error(f"Refusing the nodes' packages: {e}")
        raise
    pins = [(name, line) for name, line in pins if name not in hook_excluded]
    if not pins:
        return [], []
    return options + [line for _, line in pins], [name for name, _ in pins]


def _moved_base_pins() -> list[str]:
    """
    The base packages the run's resolve moved to another version than the base's, as their pin lines.

    A pin of the run's constraints whose version differs from the same name's
    pin in the base constraints is a base package the joint resolve moved
    (``ensure_constraints``). The two files are compared, so a run resolved
    under the base, whose constraints begin with the base's own lines, has
    none. A base package the engine's site-packages does not hold is left
    out: nothing installed it yet, so this run loads no engine version of it,
    and whatever installs it later installs it for its own caller.

    Returns:
        The pin lines, markers included, in the order of the run's constraints.
    """
    engine = _installed_versions(_get_site_packages())
    base = {name: version for name, version, _ in _read_pins(_run_base_constraints_path())[1]}
    moved = []
    for name, version, line in _read_pins(_get_constraints_path())[1]:
        if version is None or name not in base or base[name] == version or name not in engine:
            continue
        moved.append(line)
    return moved


def _install_closure(requirements_path: str, constraints_path: str, name: str, target: str) -> None:
    """
    Resolve a requirements file under the run's constraints and install what it adds into the run's folder.

    Args:
        requirements_path: The file to resolve.
        constraints_path: The run's constraints.
        name: The name of the closure's file in the run's cache.
        target: The run's package folder.

    Raises:
        RuntimeError: The resolve or the install failed, or an exclude hook refused.
    """
    combined = os.path.join(_run_cache_dir(), f'{name}-combined.txt')
    closure = os.path.join(_run_cache_dir(), f'{name}-constraints.txt')
    _combine_requirements([requirements_path], combined)
    try:
        _compile_constraints(closure, combined, _get_overrides_path(), constraints_path)
    finally:
        if os.path.exists(combined):
            os.remove(combined)
    _install_node_pins(closure, target)


def _install_moved_base(target: str) -> None:
    """
    Install the base packages the run's resolve moved, and what they depend on, into the run's own folder.

    The run must load a moved package at the run's version even when no node
    depends on it, or it would import the engine's version beside packages
    resolved against another. A moved package may need a package its base
    version did not, so the moved pins are resolved under the run's
    constraints and their whole closure is installed, less what the engine
    holds at the same version. A run resolved under the base installs nothing here.

    Args:
        target: The run's package folder.

    Raises:
        RuntimeError: The resolve or the install failed, or an exclude hook refused.
    """
    moved = _moved_base_pins()
    if not moved:
        return
    debug(f'  Base packages at other versions for this run: {len(moved)}')
    cache_dir = _run_cache_dir()
    constraints_path = _get_constraints_path()
    overrides_path = _get_overrides_path()
    moved_path = os.path.join(cache_dir, 'moved.txt')
    closure = os.path.join(cache_dir, 'moved-constraints.txt')
    hash_file = os.path.join(cache_dir, 'moved-constraints.hash')

    # With the indexes the run was resolved from: a moved package may come from another than the default
    options = _read_pins(constraints_path)[0]
    moved_text = '\n'.join(options + moved) + '\n'
    key = hashlib.md5(
        '\0'.join(
            [
                moved_text,
                _file_digest(constraints_path),
                _file_digest(overrides_path),
                sys.version,
            ]
        ).encode('utf-8')
    ).hexdigest()

    # Reuse the compiled moved-base closure when inputs are unchanged so subsequent
    # depends() calls after install_nodes() do not re-run uv pip compile.
    if os.path.exists(closure) and _load_stored_hash(hash_file) == key:
        debug('  Moved base closure already compiled for current constraints, reusing')
        _install_node_pins(closure, target)
        return

    # Remove any previous hash before overwriting moved-constraints.txt so a failed
    # compile or install never leaves an old hash paired with a newer closure file.
    if os.path.exists(hash_file):
        os.remove(hash_file)
    with open(moved_path, 'w', encoding='utf-8') as f:
        f.write(moved_text)
    _install_closure(moved_path, constraints_path, 'moved', target)
    _save_hash(hash_file, key)


def _node_scope_current(requirements_path: str) -> bool:
    """Whether ``nodes.hash`` exists and still matches the current node requirement and override inputs."""
    if _env_dir is None:
        return False
    scope_path = _get_scope_path()
    if not os.path.exists(scope_path):
        return False
    nodes_hash_file = os.path.join(_run_cache_dir(), 'nodes.hash')
    stored = _load_stored_hash(nodes_hash_file)
    if stored is None:
        return False
    base_files = _find_requirement_files()
    node_files = _find_node_requirement_files()
    found = {os.path.normcase(path) for path in base_files + node_files}
    installed = os.path.abspath(requirements_path)
    if os.path.normcase(installed) not in found:
        node_files.append(installed)
    if not node_files:
        return False
    override_files = _find_override_files() + _find_node_override_files()
    # Refuse the shortcut when any included target is opaque (remote URL, missing or unreadable local file),
    # matching _verdict_key(): _file_lines hashes only the directive text for those, or nothing for a file it
    # cannot read, so a matching hash says nothing about their contents.
    if any(
        not _readable_file(path)
        for root in (*node_files, *override_files, installed)
        for path in _requirements_closure(root)
    ):
        return False
    return stored == _compute_hash(node_files, override_files)


def _readable_file(path: str) -> bool:
    """Whether ``path`` is a regular file this process can open for reading."""
    if not os.path.isfile(path):
        return False
    try:
        with open(path, 'rb'):
            return True
    except OSError:
        return False


def _install_file_closure(requirements_path: str, constraints_path: str, target: str) -> None:
    """
    Install what one requirements file of the run needs into the run's own folder.

    The file is resolved under the run's constraints, which already hold its
    versions, and its closure is installed less what the engine holds at the
    same version. A file with no requirement installs nothing.

    Args:
        requirements_path: A requirements file of one of the run's nodes.
        constraints_path: The run's constraints.
        target: The run's package folder.

    Raises:
        RuntimeError: The resolve or the install failed, or an exclude hook refused.
    """
    with open(requirements_path, 'r', encoding='utf-8-sig') as f:
        if not any(line.strip() and not line.strip().startswith('#') for line in f):
            debug(f'  Empty requirements file, skipping: {requirements_path}')
            return
    if _node_scope_current(requirements_path):
        scope_path = _get_scope_path()
        _, missing = _missing_scope_pins(scope_path, target)
        if not missing:
            try:
                _run_exclude_hooks([])
            except RuntimeError as e:
                error(f"Refusing the nodes' packages: {e}")
                raise
            debug("  All pins in the run's node closure are already installed; skipping file closure compile")
            return
    _install_closure(requirements_path, constraints_path, 'file', target)


def _install_node_pins(scope_path: str, target: str) -> None:
    """
    Install a resolved closure into the run's own folder, each package at its resolved version.

    The pins are a whole closure, so uv installs them as given (``--no-deps``)
    and resolves nothing.

    Args:
        scope_path: The resolved closure (a ``uv pip compile`` output).
        target: The run's package folder (``uv --target``).

    Raises:
        RuntimeError: An exclude hook refused, or uv failed (``Failed to install ...``).
    """
    lines, names = _node_install_lines(scope_path, target)
    if not names:
        debug("  Nothing to install for the run's nodes")
        return

    # Fixed name: the folder is the run's own
    pins_path = os.path.join(_run_cache_dir(), 'nodes-install.txt')
    with open(pins_path, 'w', encoding='utf-8') as f:
        f.write('\n'.join(lines) + '\n')
    os.makedirs(target, exist_ok=True)
    updateProgress(f'Installing {", ".join(names) if len(names) <= 5 else ", ".join(names[:4]) + ", ..."}')

    exe_dir = _get_executable_dir()
    uv_args = [
        _uv_abs_path(),
        'pip',
        'install',
        '--no-deps',
        '--target',
        target,
        '-r',
        pins_path,
        '--python',
        sys.executable,
        '--index-strategy',
        'unsafe-best-match',
        '--no-build-isolation',  # Don't create temp venvs (engine.exe can't create venvs)
    ]
    uv_args.extend(_override_args(exe_dir, _get_overrides_path()))
    uv_args.extend(_link_mode_args())

    what = "the run's node packages"
    try:
        _run_uv_install(uv_args, exe_dir, what, log_error=False)
    except RuntimeError as offline_error:
        # From the wheel cache first; what it lacks is downloaded
        if _go_online(f'{what} could not be installed from the wheel cache'):
            try:
                _run_uv_install(uv_args, exe_dir, what)
            except RuntimeError as e:
                raise RuntimeError(f'{e} | {_FROM_CACHE_ALONE}{offline_error}') from e
        elif isinstance(offline_error, _NetworkError) and not _is_offline():
            debug(f'  {what} failed to reach the index; trying the wheel cache offline')
            try:
                _run_uv_install(uv_args + ['--offline'], exe_dir, what, log_error=False)
            except RuntimeError:
                error(f'Installation failed: {offline_error}')
                raise offline_error from None
        else:
            error(f'Installation failed: {offline_error}')
            raise

    # Let Python find the packages just installed
    importlib.invalidate_caches()
    sys.path_importer_cache.pop(target, None)
    debug(f'Installed into {target}: {names}')


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def depends(requirements: Optional[str] = None, shared: bool = False):
    """
    Install dependencies from a requirements file.

    This is the main entry point for library mode. It:
    1. Bootstraps the environment (pip, uv, platform hacks)
    2. Ensures constraints are up to date
    3. Installs the specified requirements with constraints

    Args:
        requirements: Path to a requirements.txt file. If None, only
                      ensures the environment and constraints are ready.
        shared: The file is installed for other processes (a build step that
                installs a test run's packages): it goes into the engine's
                packages or the call fails. Without it, a process that has no
                folder of its own takes a temporary one for a file that does
                not resolve under the engine's versions, which only that
                process reads.

    Raises:
        RuntimeError: ``shared`` and the file does not resolve under the
            engine's versions; the message carries the resolver's.
        OSError: The engine's install.lock cannot be opened or locked (``FileLock``).
    """
    debug(f'depends({requirements})')

    # Normalize path
    if requirements:
        requirements = os.path.abspath(requirements)
        if not os.path.exists(requirements):
            debug('  File not found, skipping')
            return
        # Case-folded too: install_nodes records the node files as the globs found them, and a caller's
        # realpath(__file__) may spell the drive letter the other way
        if requirements in _processed or os.path.normcase(requirements) in _processed:
            debug('  Already processed, skipping')
            return

    cache_dir = engine_cache_dir()
    lock_path = os.path.join(cache_dir, 'install.lock')
    own = False

    # Fast path for a run with its own environment: if tools are already bootstrapped
    # and base-constraints.txt is already current, skip the server-global install.lock.
    if (
        _env_dir is not None
        and requirements
        and not shared
        and not _is_base_file(requirements)
        and _is_bootstrapped()
        and _base_constraints_current(_find_requirement_files(), _find_override_files())
    ):
        own = True
        _apply_pywin32_hack()
    else:
        with FileLock(lock_path):
            # Phase 1: Bootstrap
            bootstrap()

            # Phase 2: Ensure constraints, the file being installed among their inputs
            constraints_path = None
            if requirements and _is_base_file(requirements):
                # A file of the engine's own set (its baseline, a model loader's) installs into the SHARED
                # site-packages: against the base constraints, never a run's own, which may hold other
                # versions of base packages (the joint resolve)
                constraints_path = _ensure_base_constraints(_find_requirement_files(), _find_override_files())
            elif _env_dir is not None and requirements:
                if shared:
                    # Installed for other processes: this process's own folder is one they never read
                    raise RuntimeError(
                        f"{requirements} cannot be installed into the engine's packages: "
                        f'this process installs into a folder of its own ({_env_dir})'
                    )
                # Any other file is this process's own: resolved with its nodes and installed into its folder,
                # below, once the engine's lock is released. Only the base set is brought up to date under it
                _ensure_base_constraints(_find_requirement_files(), _find_override_files())
                own = True
            else:
                try:
                    constraints_path = _constraints_when_settled(requirements)
                except InputsUnsettled:
                    # Not a file that does not resolve: the files it was compiled from never held still
                    raise
                except RuntimeError as e:
                    if not requirements:
                        raise
                    if shared:
                        # Installed for other processes: a folder of this process's own is one they never read
                        raise RuntimeError(
                            f"{requirements} cannot be installed into the engine's packages: "
                            f"it does not resolve under the engine's versions. {e}"
                        ) from e
                    # The file does not resolve under the engine's versions, and this process has no folder
                    # of its own (a test process, a tool, an engine started by hand). The engine's packages
                    # are not changed for it: it gets a folder, and what the file needs goes there. Said on
                    # stderr whatever the trace level: the packages land where no other process finds them
                    sys.stderr.write(
                        f'depends: {requirements} does not resolve with the engine; it is installed for this '
                        f'process alone. {e}\n'
                    )
                    debug(f'  {os.path.basename(requirements)} does not resolve with the engine ({e}); own folder')
                    _adopt_private_environment()
                    own = True

            # Phase 3: Install into the engine's packages if a file was given and it is not this process's own
            if requirements and not own:
                _install_requirements(requirements, constraints_path)
                _processed.add(requirements)
                debug(f'  Completed: {os.path.basename(requirements)}')

            # Phase 4: Apply platform-specific hacks (after packages may have been installed)
            _apply_pywin32_hack()

    if own:
        # Only this process's folder is written from here, and uv's cache, which uv locks itself: runs
        # install side by side. The threads of this process take their turn: the folder's files have
        # fixed names
        with _own_install_lock:
            if requirements in _processed:
                return
            # The compiles and the installs can outlast a startup wait: one heartbeat over all of them.
            # One already running is left to its owner
            own_heartbeat = _heartbeat_thread is None
            if own_heartbeat:
                _start_heartbeat()
            try:
                constraints_path = ensure_constraints(requirements)
                # What the resolve moved of the engine's packages first, then what this file adds
                _install_moved_base(target_dir())
                _install_file_closure(requirements, constraints_path, target_dir())
            finally:
                if own_heartbeat:
                    _stop_heartbeat()
            _processed.add(requirements)
            debug(f'  Completed in the folder of this process: {os.path.basename(requirements)}')


def install_nodes() -> None:
    """
    Resolve what the run's nodes need, and install what must be in place before the run imports anything.

    The run calls it once, after ``use_environment`` and ``use_node_folders``
    and before it imports any third-party package. The node files are
    resolved under the base constraints; when they do not resolve there (a
    node needs another version of a package the base holds) the base files
    and the node files are resolved together, and that result is the run's
    constraints (``ensure_constraints``). Every base package that joint
    resolve moved to another version than the base's is then installed into
    ``target_dir()``, with what it depends on (``_install_moved_base``): the
    run imports those from its own folder from its first import on.

    The nodes' own packages are not installed here. A node installs a
    requirements file when, and if, it asks for it (``depends(<its file>)``),
    as before: a file a node installs only in some configurations (its
    local-inference packages, when no model server is used) is not installed
    for a run that never asks. That install goes into the run's folder, at
    the versions resolved here.

    Raises:
        RequirementsConflict: The nodes resolve neither under the base nor with it, and a node was named.
        RuntimeError: No environment is set, a compile failed and no node could be named, an exclude
            hook refused, or the install failed.
        OSError: The engine's install.lock cannot be opened or locked (``FileLock``).
    """
    target = target_dir()
    if target is None:
        raise RuntimeError('install_nodes() needs use_environment() first')

    # The compiles and the install can outlast a run's startup wait, a cold base set's compile most of
    # all: one heartbeat over all of it. One already running is left to its owner.
    own_heartbeat = _heartbeat_thread is None
    if own_heartbeat:
        _start_heartbeat()
    try:
        # Fast path: when tools are bootstrapped and base-constraints.txt already
        # matches the current base files, concurrent launches proceed in parallel
        # without acquiring the server-global install.lock.
        warm = False
        if _is_bootstrapped():
            base_files = _find_requirement_files()
            _refuse_partial_set(base_files, {os.path.normcase(path) for path in base_files})
            warm = _base_constraints_current(base_files, _find_override_files())
        if not warm:
            # Under the engine's lock only what every process shares: the tools and the base set's constraints
            lock_path = os.path.join(engine_cache_dir(), 'install.lock')
            with FileLock(lock_path):
                debug(f'install_nodes(): lock acquired: {lock_path}')
                bootstrap()
                base_files = _find_requirement_files()
                _refuse_partial_set(base_files, {os.path.normcase(path) for path in base_files})
                _ensure_base_constraints(base_files, _find_override_files())

        if not _find_node_requirement_files():
            debug('install_nodes(): the nodes of this run ask for no package')
            return

        # From here only the run's own folder is written, and uv's cache, which uv locks itself: runs that
        # start together resolve and install side by side. The base is current, so it is not compiled here
        with _own_install_lock:
            ensure_constraints()
            _install_moved_base(target)
    finally:
        if own_heartbeat:
            _stop_heartbeat()


def load_depends(current_file: str, requirements_file: str = 'requirements.txt') -> None:
    """Install a requirements file located alongside the calling module.

    Saves callers the os.path boilerplate of resolving a requirements file next
    to their own module. Equivalent to ``depends(<dir of current_file>/<requirements_file>)``.

    Args:
        current_file: The caller's ``__file__``.
        requirements_file: Requirements filename in that module's directory (default 'requirements.txt').

    Returns:
        None.
    """
    requirements = os.path.join(os.path.dirname(os.path.realpath(current_file)), requirements_file)
    depends(requirements)


# ---------------------------------------------------------------------------
# Main Mode
# ---------------------------------------------------------------------------


def main():
    """
    Run the main command-line entry point.

    Usage: engine depends.py [uv pip arguments]

    After bootstrapping and ensuring constraints, passes all arguments
    through to 'uv pip'. Falls back to standard pip if uv can't build
    source distributions due to virtualenv creation issues.
    """
    cache_dir = engine_cache_dir(create=True)
    lock_path = os.path.join(cache_dir, 'install.lock')

    with FileLock(lock_path):
        # Bootstrap environment
        bootstrap()

        # Ensure constraints are ready
        _ensure_constraints()

        # Pass through to uv pip
        if len(sys.argv) > 1:
            if not _uv_available():
                sys.exit(1)

            exe_dir = _get_executable_dir()

            # Build uv args
            uv_args = [_uv_abs_path(), 'pip'] + sys.argv[1:] + ['--python', sys.executable]

            # --index-strategy is only valid for install, compile, sync commands
            is_install_cmd = sys.argv[1] in ('install', 'compile', 'sync')
            if is_install_cmd:
                uv_args += ['--index-strategy', 'unsafe-best-match']

            # For install/sync commands, add constraints file if available
            if sys.argv[1] in ('install', 'sync'):
                uv_args.extend(_constraints_args(_get_constraints_path(), exe_dir))
                # Copied, never linked to uv's cache, unless the caller chose a link mode itself
                if not any(arg == '--link-mode' or arg.startswith('--link-mode=') for arg in sys.argv[2:]):
                    uv_args.extend(_link_mode_args())

            # Run uv
            result = subprocess.run(uv_args, cwd=exe_dir)
            sys.exit(result.returncode)


if __name__ == '__main__':
    main()
