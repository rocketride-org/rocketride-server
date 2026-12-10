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

Two modes of operation:
  - Library mode: import and call depends(requirements_file)
  - Main mode: engine depends.py [uv pip arguments]
"""

from __future__ import annotations

import hashlib
import importlib.util
import os
import platform
import re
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
from engLib import debug, monitorStatus, error, warning

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

REQUIREMENTS_GLOBS = [
    'requirement*.txt',
    'nodes/**/requirement*.txt',
]

# Override files: unlike constraints, uv overrides REPLACE what packages
# declare. Discovered like requirement files; see packages/ai/src/ai/overrides.txt
# for the policy comment. Named 'overrides.txt' so REQUIREMENTS_GLOBS
# ('requirement*.txt') never sweeps them into the combined requirements.
OVERRIDES_GLOBS = [
    'overrides.txt',
    'nodes/**/overrides.txt',
]

# ai's files are globbed under the root of the `ai` package this interpreter
# imports (_ai_root), not under the engine's folder: a dev tree imports ai from
# packages/ai/src while dist/server/ai may be absent or half-copied, and a compile
# without ai's pins and overrides poisons every later install (R309). On a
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
    'nodes/**/_depends_hooks.py',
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

# (constraints, overrides) of this run's published nodes, once ensure_run_constraints solved them
_run_state: Optional[tuple[str, str]] = None


class RequirementsConflict(RuntimeError):
    """The published nodes a run names cannot be installed together, or with the server."""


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
        """Acquire the file lock, blocking until it is available."""
        global _progress_path, _sidecar_start_time, _last_sidecar_message
        os.makedirs(os.path.dirname(self.lock_path), exist_ok=True)

        while True:
            try:
                self._file = open(self.lock_path, 'wb')
                if os.name == 'nt':
                    msvcrt.locking(self._file.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    fcntl.flock(self._file, fcntl.LOCK_EX | fcntl.LOCK_NB)
                # Lock acquired — initialize sidecar state and enable writes
                _progress_path = self._sidecar_path
                _sidecar_start_time = time.time()
                _last_sidecar_message = None
                return self
            except (OSError, BlockingIOError):
                if self._file:
                    self._file.close()
                    self._file = None
                # Read what the lock holder is doing and include it in our status
                detail = _read_progress(self._sidecar_path)
                if detail:
                    monitorStatus(f'Waiting — {detail}')
                else:
                    monitorStatus('Waiting for another installation to complete...')
                time.sleep(self.poll_interval)

    def __exit__(self, *args):
        """Release the file lock and clean up progress sidecar."""
        global _progress_path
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


def _get_combined_path() -> str:
    """Path to the concatenated requirements file (the constraints-compile input)."""
    return os.path.join(engine_cache_dir(), 'combined.txt')


def _get_constraints_path() -> str:
    """Path to the compiled constraints file applied (``-c``) to every install."""
    return os.path.join(engine_cache_dir(), 'constraints.txt')


def _constraints_args(constraints_path: str, exe_dir: str) -> list[str]:
    """Return uv ``-c`` args if the constraints file exists and is non-empty, else ``[]``.

    Relative to exe_dir (the subprocess cwd) — uv splits the value on whitespace.
    """
    if os.path.exists(constraints_path) and os.path.getsize(constraints_path) > 0:
        return ['-c', os.path.relpath(constraints_path, exe_dir)]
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
    return os.path.join(engine_cache_dir(), 'overrides-combined.txt')


def _active_overrides_path() -> str:
    """The overrides installs apply: this run's, else the server's."""
    return _run_state[1] if _run_state else _get_overrides_path()


def _override_args(exe_dir: str, overrides_path: Optional[str] = None) -> list[str]:
    """Return uv ``--override`` args if the combined overrides file is non-empty, else ``[]``.

    Relative to exe_dir (the subprocess cwd) — uv splits the value on whitespace.
    ``overrides_path`` names another file than the cached one: the compile reads
    the one it has just written, before that is swapped in.
    """
    overrides_path = overrides_path or _active_overrides_path()
    if os.path.exists(overrides_path) and os.path.getsize(overrides_path) > 0:
        return ['--override', os.path.relpath(overrides_path, exe_dir)]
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
        debug('pip is available')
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
        debug('wheel is available')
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
        debug('setuptools is available')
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
        debug('uv is available')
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


# Written into a node unpacked from its package (ai.common.node_packages.DIGEST_FILE)
_UNPACKED_MARKER = '.rrnode.sha256'


def _unpacked(path: str, executable_dir: str) -> bool:
    """A file of a node unpacked at run time: the server already ships its copy in nodes/node-requirements."""
    folder = os.path.dirname(path)
    while folder.startswith(executable_dir) and folder != executable_dir:
        if os.path.isfile(os.path.join(folder, _UNPACKED_MARKER)):
            return True
        folder = os.path.dirname(folder)
    return False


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
    """Files matching each (root, patterns) pair, absolute and once each, but an unpacked node's.

    An unpacked node's files are left out so the lock's hash keeps: the server
    already ships their copy in nodes/node-requirements.
    """
    executable_dir = _get_executable_dir()
    found = []
    for root, patterns in sources:
        for pattern in patterns:
            for path in glob(os.path.join(root, pattern), recursive=True):
                abs_path = os.path.abspath(path)
                if os.path.isfile(abs_path) and abs_path not in found and not _unpacked(abs_path, executable_dir):
                    found.append(abs_path)
    return found


def _find_requirement_files() -> list[str]:
    """Requirement files of the engine's folder, the imported ai package and rocketlib."""
    return _glob_inputs(
        [
            (_get_executable_dir(), REQUIREMENTS_GLOBS),
            (_ai_root(), AI_REQUIREMENTS_GLOBS),
            (_get_lib_dir(), LIB_REQUIREMENTS_GLOBS),
        ]
    )


def _find_override_files() -> list[str]:
    """Override files of the engine's folder and the imported ai package."""
    return _glob_inputs([(_get_executable_dir(), OVERRIDES_GLOBS), (_ai_root(), AI_OVERRIDES_GLOBS)])


# ---------------------------------------------------------------------------
# Requirement lines and the shipped constraints lock
# ---------------------------------------------------------------------------

#: The constraints lock that ships beside this file: resolved once, on purpose (``--refresh-lock``), from
#: the same requirement and override files ensure_constraints() reads, so an engine whose files it covers
#: installs against it without resolving anything against the package index
LOCK_FILENAME = 'constraints.lock'

#: The lock header's format; a lock of another format is read as no lock
_LOCK_FORMAT = '1'
_LOCK_MAGIC = '# rocketride-constraints-lock: '
_LOCK_PYTHON = '# python: '
_LOCK_UV = '# uv: '
_LOCK_REQUIREMENT = '# requirement: '
_LOCK_OVERRIDE = '# override: '
_LOCK_BOOTSTRAP = '# bootstrap: '
#: The header's last line: the digest of every line after it, so a lock cut short or edited below its header is no lock
_LOCK_BODY = '# body-sha256: '


def _lock_body_digest(body_lines: list[str]) -> str:
    """
    The digest a lock's header records for its body: sha256 of the body's lines joined by ``\\n``.

    Line by line, so the same lock checked out with Windows line endings has the same digest.

    Args:
        body_lines: Every line after the header's ``# body-sha256:`` line.

    Returns:
        The hex digest.
    """
    return hashlib.sha256('\n'.join(line.rstrip('\r') for line in body_lines).encode('utf-8')).hexdigest()


#: A requirement's project name at the start of its line
_PROJECT_NAME = re.compile(r'^([A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?)(.*)$')

#: A comment: ``#`` at the start of a line or after whitespace, as pip and uv read it
_COMMENT = re.compile(r'(^|\s)#.*$')


def _normalize_line(line: str) -> Optional[str]:
    """
    One requirements line as the lock records it, or None for a line that asks for nothing.

    The comment and surrounding whitespace go, whitespace runs become one
    space, a project name is written as PEP 503 names it (lower case, runs of
    ``-``, ``_`` and ``.`` as one ``-``), the whitespace in its extras and
    version specifier goes, and its environment marker follows one ``; ``.
    An option line (``--extra-index-url ...``) is kept as written, its
    whitespace collapsed. Two spellings of one requirement are one line;
    a spelling this does not unify reads as a line the lock does not hold,
    which only costs a resolve of that line.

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


def _redact_lines(lines) -> str:
    """Lines joined by ``, `` for a message, each through ``_redact_line``."""
    return ', '.join(_redact_line(line) for line in lines)


def _file_lines(path: str, seen: Optional[set] = None) -> list[str]:
    """
    The normalized lines ``path`` asks for, every ``-r``/``-c`` include expanded in its place.

    Includes resolve relative to the including file, as pip and uv read them;
    each file is read once, so an include cycle ends. An unreadable file
    contributes nothing. A remote include (``-r https://...``) is not fetched:
    its directive is kept as a line of its own, so a lock covers it only when
    it was resolved with it, and an install resolves it instead of trusting
    the lock for what it would bring.

    Args:
        path: A requirements or overrides file.
        seen: Files already read (internal).

    Returns:
        Its lines, normalized, in order, includes expanded.
    """
    seen = set() if seen is None else seen
    path = os.path.abspath(path)
    key = os.path.normcase(path)
    if key in seen:
        return []
    seen.add(key)
    try:
        with open(path, 'r', encoding='utf-8', errors='replace') as f:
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
                lines.extend(_file_lines(local, seen))
            elif '://' not in target:
                # A local include that is not there cannot be covered by anything: kept as its own line, so the
                # check fails naming it and an install resolves the file (and meets the missing include) itself
                normalized = _normalize_line(line)
                if normalized is not None:
                    lines.append(normalized)
            else:
                # A remote include cannot be read without fetching it: kept as its own line, so the lock
                # covers it only if it was resolved with it, and an install resolves it rather than trusting the lock
                normalized = _normalize_line(line)
                if normalized is not None:
                    lines.append(normalized)
            continue
        normalized = _normalize_line(line)
        if normalized is not None:
            lines.append(normalized)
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
    joining the set compiles nothing new.
    """
    hasher = hashlib.md5()
    for kind, files in (('requirement', requirement_files), ('override', override_files)):
        for line in sorted(_set_lines(files)):
            hasher.update(f'{kind}\0{line}\n'.encode('utf-8'))
    return hasher.hexdigest()


class ConstraintsLock:
    """
    A constraints lock: the lines it was resolved from, the Python and uv it was made with, and its text.

    Attributes:
        path: The file read.
        python: The ``major.minor`` it was resolved for.
        uv: The uv version that resolved it.
        requirements: The normalized requirement lines it was resolved from.
        overrides: The normalized override lines it was resolved with.
        bootstrap: The bootstrap tool pins it was resolved within (``name==version``).
        text: The whole file, header included: a constraints file uv reads as is.
    """

    def __init__(self, path: str, python: str, uv: str, requirements: set, overrides: set, text: str, bootstrap=None):
        self.path = path
        self.python = python
        self.uv = uv
        self.requirements = requirements
        self.overrides = overrides
        self.bootstrap = set(bootstrap or ())
        self.text = text


def _read_lock(path: str) -> Optional[ConstraintsLock]:
    """
    The lock at ``path``, or None when there is none or it is not a lock of this format.

    A file that is not UTF-8 is not a lock of this format: the install then
    resolves without it, and ``--check-lock`` asks for a refresh.

    Args:
        path: The lock file.

    Returns:
        The lock read, or None.
    """
    try:
        with open(path, 'r', encoding='utf-8') as f:
            text = f.read()
    except (OSError, UnicodeDecodeError):
        return None
    lines = text.splitlines()
    if not lines or lines[0].strip() != f'{_LOCK_MAGIC}{_LOCK_FORMAT}':
        return None
    # The body is every line after the header's digest line, and must match it: a lock cut short
    # (a partial write or copy) would otherwise read as covering every line with only part of its pins
    marks = [i for i, line in enumerate(lines) if line.startswith(_LOCK_BODY)]
    if len(marks) != 1:
        return None
    end = marks[0]
    if lines[end][len(_LOCK_BODY) :].strip() != _lock_body_digest(lines[end + 1 :]):
        return None
    python = uv = ''
    requirements: set[str] = set()
    overrides: set[str] = set()
    bootstrap: set[str] = set()
    for line in lines[1:end]:
        if line.startswith(_LOCK_PYTHON):
            python = line[len(_LOCK_PYTHON) :].strip()
        elif line.startswith(_LOCK_UV):
            uv = line[len(_LOCK_UV) :].strip()
        elif line.startswith(_LOCK_REQUIREMENT):
            requirements.add(line[len(_LOCK_REQUIREMENT) :].strip())
        elif line.startswith(_LOCK_BOOTSTRAP):
            bootstrap.add(line[len(_LOCK_BOOTSTRAP) :].strip())
        elif line.startswith(_LOCK_OVERRIDE):
            overrides.add(line[len(_LOCK_OVERRIDE) :].strip())
    return ConstraintsLock(path, python, uv, requirements, overrides, text, bootstrap)


def _shipped_lock_path() -> str:
    """The lock that ships beside this file."""
    return os.path.join(_get_lib_dir(), LOCK_FILENAME)


def _python_minor() -> str:
    """This interpreter's ``major.minor``."""
    return f'{sys.version_info[0]}.{sys.version_info[1]}'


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


def _load_stored_hash(hash_file: str) -> Optional[str]:
    """Load the stored hash from file."""
    try:
        with open(hash_file, 'r') as f:
            return f.read().strip()
    except FileNotFoundError:
        return None


def _save_hash(hash_file: str, hash_value: str):
    """Save the hash to file."""
    with open(hash_file, 'w') as f:
        f.write(hash_value)


#: A requirements line that includes another file: ``-r``/``-c`` or their long forms, then a path, quoted or bare
_INCLUDE_LINE = re.compile(r'^(\s*)(-r|-c|--requirement|--constraint)(\s*=\s*|\s+)("[^"]*"|\'[^\']*\'|\S+)(.*)$')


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
            with open(path, 'r', encoding='utf-8') as inp:
                for line in inp.read().splitlines():
                    out.write(_absolute_include(line, base_dir) + '\n')
            out.write('\n')


def _compile_constraints(constraints_path: str, combined_path: str, overrides_path: str, pinned: Optional[str] = None):
    """Use uv pip compile to generate the constraints file from combined_path and overrides_path, holding what ``pinned`` fixes.

    uv writes ``--output-file`` only once the resolve succeeds, so a failed
    compile leaves the previous constraints in place.
    """
    if not _uv_available():
        raise RuntimeError('uv executable not found')

    exe_dir = _get_executable_dir()
    updateProgress('Compiling constraints...')

    args = [
        _uv_abs_path(),
        'pip',
        'compile',
        combined_path,
        '--output-file',
        constraints_path,
        '--python',
        sys.executable,  # Explicitly specify Python version to avoid mismatch
        '--index-strategy',
        'unsafe-best-match',  # Check all indexes for best version
        '--no-build-isolation',  # Don't create temp venvs (engine.exe can't create venvs)
        '--emit-index-url',  # Preserve --extra-index-url etc. so install/dry-run can find packages (e.g. torch+cu128)
    ]
    args.extend(_override_args(exe_dir, overrides_path))
    if pinned:
        args.extend(['-c', os.path.relpath(pinned, exe_dir)])
    debug(f'Compile: {args}')
    result = subprocess.run(
        args,
        capture_output=True,
        text=True,
        check=False,
        stdin=subprocess.PIPE,
        encoding='utf-8',
        errors='replace',
        cwd=exe_dir,
    )

    if result.returncode != 0:
        tail = _resolver_tail(result.stderr)
        debug(f'Compiling constraints failed, resolver output: {result.stderr}')
        error(f'Failed to compile constraints: {tail}')
        raise RuntimeError(f'Failed to compile constraints: {tail}')

    debug(f'Constraints compiled: {constraints_path}')


def ensure_constraints(requirements: Optional[str] = None) -> str:
    """
    Ensure the constraints file is up to date.

    The compiled set is the engine folder's requirement files, the imported ai
    package's, rocketlib's, and ``requirements``, the file about to be installed,
    so the constraints always cover what is installed against them. A set that
    holds no ai requirements is refused: ai's pins and overrides (mcp>=2 over
    crewai's cap) would be missing, and the lock compiled from it would fail
    every later install of ai's requirements (R309).

    Args:
        requirements: Absolute path of the file being installed, or None.

    Returns:
        The path to the constraints file.

    Raises:
        RuntimeError: The input set holds no ai requirements, or the compile failed.
            Either way the cached combined, overrides and constraints files are
            left as they were.
    """
    cache_dir = engine_cache_dir()
    os.makedirs(cache_dir, exist_ok=True)

    hash_file = os.path.join(cache_dir, 'requirements.hash')
    combined_path = _get_combined_path()
    constraints_path = _get_constraints_path()
    overrides_path = _get_overrides_path()

    # Find all requirement files
    req_files = _find_requirement_files()
    override_files = _find_override_files()

    # Compared case-folded on Windows: callers pass realpath(__file__), whose
    # drive letter case may differ from the executable's path the globs start at,
    # and a found file counted twice would change the hash on every call
    found = {os.path.normcase(path) for path in req_files}

    # The file being installed is an input too, unless it is an unpacked node's,
    # whose copy the server already ships in nodes/node-requirements
    if requirements:
        installed = os.path.abspath(requirements)
        if os.path.normcase(installed) not in found and not _unpacked(installed, _get_executable_dir()):
            req_files.append(installed)
            found.add(os.path.normcase(installed))

    if not req_files:
        debug('No requirement files found')
        return constraints_path

    # Without ai's own requirements the set is partial (dist/server/ai absent or
    # half-copied): refuse before anything is written, rather than cache a lock
    # that breaks every later install
    _refuse_partial_set(req_files, found)

    # The lock shipped beside this file, when it can serve: nothing is resolved for the
    # lines it holds, and only the lines it lacks of the file being installed are
    # resolved, within it. It cannot serve when it is missing, was made for another
    # Python, or the override lines differ from the ones it was resolved with
    lock, reason = _usable_lock(override_files)
    if lock is not None:
        # A full compile cached earlier is not this; the next fallback compiles again
        if os.path.exists(hash_file):
            os.remove(hash_file)
        return _constraints_from_lock(lock, requirements, override_files)
    _warn_lock_unusable(reason)

    # Compute current hash: what the files ask for, so a copy or a checkout of the
    # same files compiles nothing new
    current_hash = _compute_hash(req_files, override_files)
    stored_hash = _load_stored_hash(hash_file)

    # Check if rebuild is needed. The derived overrides cache is part of the
    # predicate: install-time _override_args() reads that file, so a missing
    # one (partially cleared cache) while override files exist — or a stale
    # non-empty one after overrides were removed — must trigger a rebuild,
    # not be silently reused.
    overrides_cache_nonempty = os.path.exists(overrides_path) and os.path.getsize(overrides_path) > 0
    if (
        current_hash == stored_hash
        and os.path.exists(constraints_path)
        and bool(override_files) == overrides_cache_nonempty
    ):
        debug('Constraints are up to date')
        return constraints_path

    debug('Requirements changed, rebuilding constraints...')
    updateProgress('Rebuilding constraints...')

    # Combine requirements and overrides into side files and compile from those:
    # installs read the cached overrides file, so it is swapped in only beside
    # the constraints it was compiled with, never ahead of a compile that fails.
    # Fixed names are safe: every caller holds install.lock.
    combined_next = combined_path + '.tmp'
    overrides_next = overrides_path + '.tmp'
    try:
        _combine_requirements(req_files, combined_next)

        # An empty override list yields a zero-byte file, treated as absent
        _combine_requirements(override_files, overrides_next)

        _compile_constraints(constraints_path, combined_next, overrides_next)

        os.replace(combined_next, combined_path)
        os.replace(overrides_next, overrides_path)
    finally:
        for leftover in (combined_next, overrides_next):
            if os.path.exists(leftover):
                os.remove(leftover)

    # Save new hash
    _save_hash(hash_file, current_hash)

    return constraints_path


def _refuse_partial_set(req_files: list[str], found: set) -> None:
    """
    Refuse a requirement set that holds no ai requirements: a lock resolved from it, or checked against it, lacks ai's pins.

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
        raise RuntimeError(message)


def _usable_lock(override_files: list[str]) -> tuple[Optional[ConstraintsLock], str]:
    """
    The shipped lock when it can serve this engine, else None and why it cannot.

    It cannot when it is missing (or not of this format), when it was resolved
    for another Python, or when the override files ask for lines it was not
    resolved with: an override changes how everything resolves, so a lock made
    without it does not hold for any file.

    Args:
        override_files: The override files found.

    Returns:
        (the lock, '') or (None, the reason as a sentence).
    """
    path = _shipped_lock_path()
    lock = _read_lock(path)
    if lock is None:
        return None, f'No constraints lock ships with this engine ({path}), or it is not a UTF-8 lock of this format'
    if lock.python != _python_minor():
        return None, (
            f'The constraints lock shipped with this engine was resolved for Python {lock.python or "unknown"}, '
            f'and this engine runs Python {_python_minor()}'
        )
    missing = sorted(_set_lines(override_files) - lock.overrides)
    if missing:
        return None, (
            'The constraints lock shipped with this engine was not resolved with the override lines '
            f'[{_redact_lines(missing)}]'
        )
    return lock, ''


#: Whether this process already said why the shipped lock cannot serve it
_lock_warning_said = False


def _warn_lock_unusable(reason: str) -> None:
    """Say once per process why the shipped lock cannot serve and that the full set resolves instead."""
    global _lock_warning_said
    if not _lock_warning_said:
        _lock_warning_said = True
        warning(f'{reason}; resolving the whole requirement set against the package index instead')


def _write_if_changed(path: str, text: str) -> None:
    """Write ``text`` to ``path`` unless it already holds exactly that, through a temporary file and a rename."""
    try:
        with open(path, 'r', encoding='utf-8') as f:
            if f.read() == text:
                return
    except OSError:
        pass
    temporary = path + '.tmp'
    with open(temporary, 'w', encoding='utf-8') as f:
        f.write(text)
    os.replace(temporary, path)


def _constraints_from_lock(lock: ConstraintsLock, requirements: Optional[str], override_files: list[str]) -> str:
    """
    The constraints to install ``requirements`` against, served from the shipped lock.

    The cached constraints file becomes the lock, and the cached overrides file
    the override files the lock was resolved with (installs read both). When
    every line ``requirements`` asks for is in the lock, that is all: nothing
    is resolved. Otherwise only the lines it lacks are resolved, within the
    lock (``_constraints_for_uncovered``).

    Args:
        lock: The shipped lock, usable here.
        requirements: The file being installed, or None.
        override_files: The override files found.

    Returns:
        The constraints file to install against.
    """
    constraints_path = _get_constraints_path()
    _write_if_changed(constraints_path, lock.text)

    # Staged under a name of its own: _write_if_changed() writes through '<path>.tmp'
    overrides_staged = _get_overrides_path() + '.staged'
    try:
        _combine_requirements(override_files, overrides_staged)
        with open(overrides_staged, 'r', encoding='utf-8') as f:
            overrides_text = f.read()
    finally:
        if os.path.exists(overrides_staged):
            os.remove(overrides_staged)
    _write_if_changed(_get_overrides_path(), overrides_text)

    # Once per process, before any install: installed packages the lock pins at another
    # version move to it now, while nothing has imported them yet
    _converge_installed(lock, constraints_path)

    if not requirements:
        return constraints_path
    uncovered = sorted(set(_file_lines(requirements)) - lock.requirements)
    if not uncovered:
        debug('Constraints served from the shipped lock')
        return constraints_path
    return _constraints_for_uncovered(lock, requirements, uncovered, constraints_path)


#: Whether this process already brought its installed packages to the lock's versions
_converged = False


def _installed_distributions() -> dict[str, tuple[str, str]]:
    """
    Every distribution installed in site-packages: PEP 503 name -> (version, its dist-info folder).

    Read from the ``*.dist-info`` folder names, which carry the version, as
    uv and pip write them. A folder name that holds no version is skipped.
    """
    found: dict[str, tuple[str, str]] = {}
    site = _get_site_packages()
    try:
        entries = os.listdir(site)
    except OSError:
        return found
    for entry in entries:
        if not entry.endswith('.dist-info'):
            continue
        name, _, version = entry[: -len('.dist-info')].rpartition('-')
        if name and version:
            found[re.sub(r'[-_.]+', '-', name).lower()] = (version, os.path.join(site, entry))
    return found


def _lock_pins(lock: ConstraintsLock) -> dict[str, set[str]]:
    """
    Every version the lock pins, per PEP 503 name: one for most, several where markers split a package by platform.

    The lock's body lines ``name==version`` (an environment marker after it
    is not read here: a version pinned for any platform counts as the lock's).
    """
    pins: dict[str, set[str]] = {}
    for line in lock.text.splitlines():
        if not line or line[0] in '#- \t':
            continue
        match = re.match(r'^([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]*\])?==([^\s;]+)', line)
        if match:
            pins.setdefault(re.sub(r'[-_.]+', '-', match.group(1)).lower(), set()).add(match.group(2))
    return pins


def _import_names(dist_info: str, name: str) -> list[str]:
    """
    The top-level modules a distribution installs.

    Its ``top_level.txt`` when it has one; else the first path segment of every
    module or package its RECORD lists (``bs4/__init__.py`` names ``bs4``; a
    namespace package's ``google/protobuf/...`` names ``google``, which only
    errs toward holding it); else its name as a module. Many wheels ship no
    ``top_level.txt`` and import under another name (beautifulsoup4 as bs4,
    dnspython as dns, rpds-py as rpds), and a loaded one named wrong would be
    moved under the process using it.

    Args:
        dist_info: The distribution's ``*.dist-info`` folder.
        name: Its PEP 503 name.

    Returns:
        The top-level module names.
    """
    try:
        with open(os.path.join(dist_info, 'top_level.txt'), 'r', encoding='utf-8') as f:
            names = [line.strip() for line in f if line.strip()]
        if names:
            return names
    except OSError:
        pass
    found: list[str] = []
    try:
        with open(os.path.join(dist_info, 'RECORD'), 'r', encoding='utf-8') as f:
            for row in f:
                path = row.split(',', 1)[0].strip().strip('"')
                first, sep, _ = path.partition('/')
                if not first or first.startswith('..') or first.endswith(('.dist-info', '.data')):
                    continue
                if sep:
                    top = first
                elif first.endswith(('.py', '.pyd', '.so')):
                    top = first.split('.', 1)[0]
                else:
                    continue
                if top != '__pycache__' and top not in found:
                    found.append(top)
    except OSError:
        pass
    return found or [name.replace('-', '_')]


#: A lock body line's project name, before its extras and ``==``
_LOCK_PIN_NAME = re.compile(r'^([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]*\])?==')


def _converge_constraints(lock: ConstraintsLock, constraints_path: str, protected: dict[str, str]) -> str:
    """
    The constraints a move to the lock installs within: the lock, with each protected distribution held where it is.

    With nothing protected it is the cached copy of the lock itself. Otherwise
    each protected distribution's lock lines are replaced by its installed
    version, so the install can change it neither as a target nor as a
    target's dependency; a target whose lock version needs it changed then
    fails to resolve, and the move waits for the next start.

    Args:
        lock: The shipped lock.
        constraints_path: The cached copy of the lock.
        protected: PEP 503 name to installed version, of every distribution this process has imported.

    Returns:
        The constraints file to pass to uv.
    """
    if not protected:
        return constraints_path
    kept = []
    for line in lock.text.splitlines():
        match = _LOCK_PIN_NAME.match(line)
        if match and re.sub(r'[-_.]+', '-', match.group(1)).lower() in protected:
            continue
        kept.append(line)
    kept.append('')
    kept.append('# Already loaded in this process: held at their installed versions')
    kept.extend(f'{name}=={version}' for name, version in sorted(protected.items()))
    path = os.path.join(engine_cache_dir(create=True), 'constraints-converge.txt')
    _write_if_changed(path, '\n'.join(kept) + '\n')
    return path


#: The packages the last process's move left at their installed versions because it had imported them
_HELD_FILENAME = 'held-at-move.txt'


def _say_held(loaded: list[str], installed: dict) -> None:
    """
    Say which packages the move leaves as they are because this process imported them, and remember them.

    A process that imports them before its first install every time (a test
    runner, a script importing them before the engine) holds them at every
    start, so they never move in it; when a package was held at the previous
    start too, the warning says so, naming it.

    Args:
        loaded: PEP 503 names of the imported packages the lock pins otherwise.
        installed: The installed distributions, name to (version, dist-info).
    """
    path = os.path.join(engine_cache_dir(create=True), _HELD_FILENAME)
    try:
        with open(path, 'r', encoding='utf-8') as f:
            before = set(f.read().split())
    except OSError:
        before = set()
    try:
        _write_if_changed(path, ''.join(f'{name}\n' for name in loaded))
    except OSError as e:
        debug(f'  Could not record the held packages ({e})')
    if not loaded:
        return
    message = (
        'Already loaded in this process, so left at their installed versions: '
        + ', '.join(f'{name} {installed[name][0]}' for name in loaded)
        + '. They move at the first start of a process that has not imported them before its first install.'
    )
    again = [name for name in loaded if name in before]
    if again:
        message += (
            f' Held at the previous start as well: {", ".join(again)}. A process that imports them before its '
            'first install every time (a test runner, or a script importing them ahead of the engine) never moves them.'
        )
    warning(message)


def _converge_installed(lock: ConstraintsLock, constraints_path: str) -> None:
    """
    Once per process: move every installed package the lock pins at another version to the lock's version.

    It runs at the process's first install, under the install lock, before
    anything has installed or imported a node's packages. A package an earlier
    install left at another version is moved now, while it is not loaded:
    on Windows a loaded compiled module cannot be replaced from inside the
    process holding it. A package this process HAS already imported is left
    as it is and named, and its version is applied at the next start; it is
    never attempted (a failed rename is the fault this prevents), neither as
    a target nor as another target's dependency: the install's constraints
    hold every imported distribution at its installed version
    (``_converge_constraints``), so a move that would need one changed fails
    and waits for the next start. The engine's excludes are never moved and
    never pulled in. One install of only the differing packages, with the
    lock as constraints, so uv takes each one's pin for this platform; a
    second process finds nothing to move.
    An install that fails (the index unreachable) is said once, and the
    process goes on with what is installed; a node that needs one of those
    pins then fails alone, as any install does.

    Args:
        lock: The shipped lock, usable here.
        constraints_path: The cached copy of the lock.
    """
    global _converged
    if _converged:
        return
    _converged = True

    pins = _lock_pins(lock)
    installed = _installed_distributions()
    differing = {
        name: version for name, (version, _) in installed.items() if name in pins and version not in pins[name]
    }
    if not differing:
        debug('Installed packages agree with the constraints lock')
        return

    # Every distribution this process has imported stays exactly as installed: not only as a target, but
    # as any target's dependency too, which the lock's pin would otherwise move in the same install
    protected = {
        name: version
        for name, (version, dist_info) in installed.items()
        if any(module in sys.modules for module in _import_names(dist_info, name))
    }
    loaded = sorted(name for name in differing if name in protected)
    for name in loaded:
        del differing[name]
    _say_held(loaded, installed)
    # The engine's excludes (uv, onnxruntime off macOS, the opencv wheels but contrib) are never installed by a move
    excluded = set(_excludes_content().split())
    for name in sorted(set(differing) & excluded):
        del differing[name]
    if not differing:
        return
    if not _uv_available():
        warning('uv is not available; installed packages stay at versions the constraints lock does not pin')
        return
    # The exclude hooks the ordinary install passes (the model server's ban on torch among them) apply to a move too
    try:
        hook_excludes = _run_exclude_hooks(sorted(differing))
    except Exception as e:  # noqa: BLE001 - a hook that refuses refuses the move; the process goes on as installed
        warning(f'Installed packages stay at versions the constraints lock does not pin: an exclude hook refused ({e})')
        return
    for name in hook_excludes:
        differing.pop(re.sub(r'[-_.]+', '-', name).lower(), None)
    if not differing:
        return

    names = sorted(differing)
    updateProgress(f'Bringing {len(names)} installed packages to the constraints lock...')
    debug('To the lock: ' + ', '.join(f'{name} {differing[name]}' for name in names))
    exe_dir = _get_executable_dir()
    constraints = _converge_constraints(lock, constraints_path, protected)
    # Each imported distribution is also a target at its installed version, so the resolve checks its
    # requirements: a target's dependency it has not imported yet cannot move out of its range
    never = excluded | {re.sub(r'[-_.]+', '-', name).lower() for name in hook_excludes}
    held_targets = [f'{name}=={version}' for name, version in sorted(protected.items()) if name not in never]
    args = [
        _uv_abs_path(),
        'pip',
        'install',
        *names,
        *held_targets,
        '--python',
        sys.executable,
        '--index-strategy',
        'unsafe-best-match',
        '--no-build-isolation',
        '-c',
        os.path.relpath(constraints, exe_dir),
        '--excludes',
        os.path.relpath(_write_excludes_file(), exe_dir),
        *_link_mode_args(),
    ]
    args.extend(_write_excludes_args(hook_excludes, exe_dir))
    args.extend(_override_args(exe_dir))
    debug(f'Move to the lock: {args}')
    # The move can download for minutes before any install runs: the heartbeat keeps the start's
    # timeout alive meanwhile. One that is already running (an outer install's) is left to its owner.
    own_heartbeat = _heartbeat_thread is None
    if own_heartbeat:
        _start_heartbeat()
    try:
        result = subprocess.run(
            args,
            capture_output=True,
            text=True,
            check=False,
            stdin=subprocess.PIPE,
            encoding='utf-8',
            errors='replace',
            cwd=exe_dir,
        )
    finally:
        if own_heartbeat:
            _stop_heartbeat()
    if result.returncode != 0:
        # The job log gets the sanitized tail; the raw output only the debug trace
        tail = _resolver_tail(result.stderr + result.stdout)
        debug(f'Bringing installed packages to the constraints lock failed, resolver output: {result.stderr}')
        error(f'Bringing installed packages to the constraints lock failed: {tail}')
        held = ' A move that needs a package already loaded here waits for the next start.' if protected else ''
        warning(
            f'{len(names)} installed packages stay at versions the constraints lock does not pin '
            f'({", ".join(names)}): {tail}.{held}'
        )
        return
    importlib.invalidate_caches()
    sys.path_importer_cache.pop(_get_site_packages(), None)
    debug(f'Moved {len(names)} installed packages to the constraints lock')


def _constraints_for_uncovered(lock: ConstraintsLock, requirements: str, uncovered: list[str], lock_copy: str) -> str:
    """
    The lock plus pins for the lines of ``requirements`` it does not hold, resolved within it.

    Only those lines are resolved, with the lock as constraints, so every pin
    of the lock holds and only what they add comes from the package index.
    The result is cached under the lines and the lock it was resolved from.
    A line that conflicts with a pin, or an index that cannot be reached,
    fails this file alone, with a sentence naming its lines.

    Args:
        lock: The shipped lock.
        requirements: The file being installed.
        uncovered: Its normalized lines the lock does not hold.
        lock_copy: The cached copy of the lock (the constraints the resolve runs within).

    Returns:
        The constraints file to install ``requirements`` against.

    Raises:
        RuntimeError: The lines could not be resolved within the lock.
    """
    if not _uv_available():
        raise RuntimeError('uv executable not found')
    cache_dir = engine_cache_dir()
    exe_dir = _get_executable_dir()
    # The key names the lock text the cached body is built from, not the file as it is now
    lock_digest = hashlib.md5(lock.text.encode('utf-8')).hexdigest()
    # THE LINES AS THEY WILL BE READ, with each line's ``${VAR}`` put in: two
    # values of one variable leave the raw lines byte-identical, so a key over
    # those alone served both values the same cached resolve and the install
    # was built against whichever one resolved first. uv still receives the
    # RAW lines in the file written below - it does its own expansion, and
    # that is the text it must see - so this expansion is for the key only.
    parts = [lock_digest, _file_digest(_get_overrides_path()), *(_expand_env(line) for line in uncovered)]
    digest = hashlib.md5('\0'.join(parts).encode('utf-8')).hexdigest()[:16]
    result_path = os.path.join(cache_dir, f'constraints-{digest}.txt')
    if os.path.exists(result_path):
        return result_path

    updateProgress('Resolving requirements the constraints lock does not hold...')
    input_path = os.path.join(cache_dir, f'uncovered-{digest}.txt')
    resolved_path = os.path.join(cache_dir, f'uncovered-{digest}.resolved.txt')
    try:
        with open(input_path, 'w', encoding='utf-8') as f:
            f.write('\n'.join(uncovered) + '\n')
        args = [
            _uv_abs_path(),
            'pip',
            'compile',
            os.path.relpath(input_path, exe_dir),
            '--output-file',
            os.path.relpath(resolved_path, exe_dir),
            '--python',
            sys.executable,
            '--index-strategy',
            'unsafe-best-match',
            '--no-build-isolation',
            '-c',
            os.path.relpath(lock_copy, exe_dir),
        ]
        args.extend(_override_args(exe_dir))
        debug(f'Compile within the lock: {args}')
        result = subprocess.run(
            args,
            capture_output=True,
            text=True,
            check=False,
            stdin=subprocess.PIPE,
            encoding='utf-8',
            errors='replace',
            cwd=exe_dir,
        )
        if result.returncode != 0:
            # The job log gets the sanitized tail; the raw output only the debug trace
            tail = _resolver_tail(result.stderr)
            debug(f'Resolving {requirements} within the constraints lock failed, resolver output: {result.stderr}')
            error(f'Resolving {requirements} within the constraints lock failed: {tail}')
            raise RuntimeError(
                f'{requirements} asks for {_redact_lines(uncovered)}, which the constraints lock shipped with this '
                f'engine does not hold, and resolving that within the lock failed: {tail}'
            )
        with open(resolved_path, 'r', encoding='utf-8') as f:
            # Its index lines are the file's own and the lock's, already present: kept once
            resolved = [line for line in f.read().splitlines() if not line.lstrip().startswith('-')]
        text = (
            lock.text.rstrip('\n') + f'\n\n# Resolved within the lock for {requirements}\n' + '\n'.join(resolved) + '\n'
        )
        _write_if_changed(result_path, text)
        return result_path
    finally:
        for leftover in (input_path, resolved_path):
            if os.path.exists(leftover):
                os.remove(leftover)


def _bootstrap_pins() -> list[str]:
    """The bootstrap tools as ``name==version`` lines, sorted: the pins the lock is resolved within."""
    return sorted(f'{name}=={version}' for name, version in _BOOTSTRAP_TOOL_VERSIONS.items())


def _lock_inputs() -> tuple[list[str], list[str]]:
    """
    The requirement and override files the lock is resolved from and checked against: the ones ensure_constraints() reads.

    Raises:
        RuntimeError: The set holds no ai requirements (``_refuse_partial_set``).
    """
    req_files = _find_requirement_files()
    override_files = _find_override_files()
    _refuse_partial_set(req_files, {os.path.normcase(path) for path in req_files})
    return req_files, override_files


def _uv_version() -> str:
    """
    The version of the uv this engine runs, from ``uv --version``; '' when it cannot be read.

    Returns:
        ``0.11.25`` for ``uv 0.11.25 (...)``, or ''.
    """
    try:
        result = subprocess.run(
            [_uv_abs_path(), '--version'],
            capture_output=True,
            text=True,
            check=False,
            encoding='utf-8',
            errors='replace',
        )
    except OSError:
        return ''
    match = re.match(r'^uv\s+(\S+)', (result.stdout or '').strip())
    return match.group(1) if result.returncode == 0 and match else ''


def refresh_lock(output_path: str) -> None:
    """
    Resolve the constraints lock and write it to ``output_path``: the only step that ever moves it.

    It resolves the normalized lines of every requirement and override file
    ensure_constraints() reads, once, ``--universal`` (one file for Linux,
    macOS and Windows) for this interpreter's Python, with the uv this engine
    pins, and writes a header recording those lines, that Python and that uv
    above uv's output. Run on purpose, never by a build.

    Args:
        output_path: Where to write the lock (the committed copy).

    Raises:
        RuntimeError: The set is partial, or the resolve failed.
    """
    if not _uv_available():
        raise RuntimeError('uv executable not found')
    # The header records the pinned uv as the resolver: the uv that resolves must be that one
    pinned = _BOOTSTRAP_TOOL_VERSIONS['uv']
    found = _uv_version()
    if found != pinned:
        raise RuntimeError(
            f'The lock is resolved with uv {pinned}, and this engine has uv {found or "of an unknown version"}. '
            f'Reinstall it ({sys.executable} -m pip install uv=={pinned}) and refresh again.'
        )
    req_files, override_files = _lock_inputs()
    requirement_lines = sorted(_set_lines(req_files))
    override_lines = sorted(_set_lines(override_files))

    # Run from the cache folder, its inputs named plainly: uv's annotations name the
    # input file, and the committed lock should read "via -r requirement-set.txt"
    cache_dir = engine_cache_dir(create=True)
    input_path = os.path.join(cache_dir, 'requirement-set.txt')
    overrides_path = os.path.join(cache_dir, 'override-set.txt')
    body_path = os.path.join(cache_dir, 'constraints-lock-body.txt')
    # The bootstrap tools install outside any constraint at their pinned versions; a lock
    # pinning others (uv through crewai-cli, setuptools through torch) would move them on
    # the next install and back on the next bootstrap. Resolved within those pins instead
    bootstrap_path = os.path.join(cache_dir, 'bootstrap-pins.txt')
    try:
        with open(input_path, 'w', encoding='utf-8') as f:
            f.write('\n'.join(requirement_lines) + '\n')
        with open(overrides_path, 'w', encoding='utf-8') as f:
            f.write('\n'.join(override_lines) + ('\n' if override_lines else ''))
        with open(bootstrap_path, 'w', encoding='utf-8') as f:
            f.write('\n'.join(_bootstrap_pins()) + '\n')
        args = [
            _uv_abs_path(),
            'pip',
            'compile',
            os.path.basename(input_path),
            '--output-file',
            os.path.basename(body_path),
            '--universal',
            '--python-version',
            _python_minor(),
            '--python',
            sys.executable,
            '--no-header',
            '--emit-index-url',
            '--index-strategy',
            'unsafe-best-match',
            '--no-build-isolation',
            '-c',
            os.path.basename(bootstrap_path),
        ]
        args.extend(_override_args(cache_dir, overrides_path))
        print(f'Resolving {len(requirement_lines)} requirement lines into the constraints lock...')
        result = subprocess.run(
            args,
            capture_output=True,
            text=True,
            check=False,
            stdin=subprocess.PIPE,
            encoding='utf-8',
            errors='replace',
            cwd=cache_dir,
        )
        if result.returncode != 0:
            # The job log gets the sanitized tail; the raw output only the debug trace
            tail = _resolver_tail(result.stderr)
            debug(f'Resolving the constraints lock failed, resolver output: {result.stderr}')
            error(f'Failed to resolve the constraints lock: {tail}')
            raise RuntimeError(f'Failed to resolve the constraints lock: {tail}')
        with open(body_path, 'r', encoding='utf-8') as f:
            body = f.read()
    finally:
        for leftover in (input_path, overrides_path, body_path, bootstrap_path):
            if os.path.exists(leftover):
                os.remove(leftover)

    header = [
        f'{_LOCK_MAGIC}{_LOCK_FORMAT}',
        '# The constraints every engine installs node, ai and rocketlib requirements against.',
        '# Moved only by the refresh (./builder server:refresh-lock); a build checks it and resolves nothing.',
        f'{_LOCK_PYTHON}{_python_minor()}',
        f'{_LOCK_UV}{_BOOTSTRAP_TOOL_VERSIONS["uv"]}',
        *[f'{_LOCK_REQUIREMENT}{line}' for line in requirement_lines],
        *[f'{_LOCK_OVERRIDE}{line}' for line in override_lines],
        *[f'{_LOCK_BOOTSTRAP}{pin}' for pin in _bootstrap_pins()],
    ]
    body_lines = body.splitlines()
    header.append(f'{_LOCK_BODY}{_lock_body_digest(body_lines)}')
    _write_if_changed(output_path, '\n'.join(header) + '\n' + '\n'.join(body_lines) + '\n')
    print(f'Wrote {output_path}: {len(requirement_lines)} requirement lines, {len(override_lines)} override lines.')


def check_lock(lock_path: str) -> int:
    """
    Check, resolving nothing, that the lock at ``lock_path`` holds every line the current files ask for.

    Fails, naming each line and the file asking for it, when a requirement or
    override line is not recorded in the lock's header, or when the lock was
    resolved for another Python. Warns of recorded lines no file asks for.

    Args:
        lock_path: The committed lock.

    Returns:
        0 when it covers the files, 1 otherwise.
    """
    lock = _read_lock(lock_path)
    if lock is None:
        print(
            f'No usable constraints lock of format {_LOCK_FORMAT} at {lock_path}: missing, not UTF-8, or its body '
            'does not match its header (cut short or edited). Run ./builder server:refresh-lock.'
        )
        return 1
    req_files, override_files = _lock_inputs()
    problems = []
    if lock.python != _python_minor():
        problems.append(f'the lock was resolved for Python {lock.python}, and this engine runs {_python_minor()}')
    if lock.bootstrap != set(_bootstrap_pins()):
        problems.append(
            f'the lock was resolved within the bootstrap pins {sorted(lock.bootstrap)}, '
            f'and depends.py pins {_bootstrap_pins()}'
        )
    counts = {}
    for kind, files, recorded in (
        ('requirement', req_files, lock.requirements),
        ('override', override_files, lock.overrides),
    ):
        asked: dict[str, str] = {}
        for path in sorted(files):
            for line in _file_lines(path):
                asked.setdefault(line, path)
        counts[kind] = len(asked)
        for line in sorted(set(asked) - recorded):
            problems.append(f'{kind} line not in the lock: {_redact_line(line)}  (asked for by {asked[line]})')
        for line in sorted(recorded - set(asked)):
            print(f'warning: the lock records a {kind} line no file asks for: {_redact_line(line)}')
    if problems:
        for problem in problems:
            print(f'error: {problem}')
        print('Refresh the lock (./builder server:refresh-lock) and commit it with the change.')
        return 1
    print(
        f'The constraints lock covers all {counts["requirement"]} requirement lines '
        f'and {counts["override"]} override lines.'
    )
    return 0


def _node_files(node_dirs: list[str], name: str) -> list[str]:
    """The files called ``name`` (a glob) at the top of each node folder."""
    return sorted(path for node_dir in node_dirs for path in glob(os.path.join(node_dir, name)) if os.path.isfile(path))


def _content_hash(file_paths: list[str]) -> str:
    """A digest of the files' contents, in order."""
    hasher = hashlib.sha256()
    for path in file_paths:
        with open(path, 'rb') as f:
            hasher.update(path.encode() + b'\0' + f.read() + b'\0')
    return hasher.hexdigest()


def ensure_run_constraints(node_dirs: list[str]) -> str:
    """
    Solve the requirements of a run's published nodes around the server's pins, and install with that from now on.

    The server's own solve leaves out a node unpacked at run time; two published nodes whose pins
    cannot coexist fail only a run naming both, and the error names them.

    Args:
        node_dirs: The folders of the run's published nodes.

    Returns:
        str: The run's constraints file.

    Raises:
        RequirementsConflict: The nodes cannot be installed together, or with the server.
    """
    global _run_state
    with FileLock(os.path.join(engine_cache_dir(), 'install.lock')):
        bootstrap()
        baseline = ensure_constraints()
        requirements = _node_files(node_dirs, 'requirement*.txt')
        overrides = _node_files(node_dirs, 'overrides.txt')
        if not requirements and not overrides:
            _run_state = None
            return baseline
        server_overrides = [p for p in [_get_overrides_path()] if os.path.exists(p)]
        key = _content_hash([baseline] + requirements + server_overrides + overrides)
        root = os.path.join(engine_cache_dir(), 'runs', key)
        constraints, overrides_path = os.path.join(root, 'constraints.txt'), os.path.join(root, 'overrides.txt')
        if not os.path.exists(constraints):
            os.makedirs(root, exist_ok=True)
            _combine_requirements(server_overrides + overrides, overrides_path)
            _run_state = (constraints, overrides_path)
            # A cold solve can outlast the run's startup wait: the heartbeat keeps the status moving
            updateProgress("Solving the pipeline's requirements...")
            _start_heartbeat()
            try:
                _solve(requirements, constraints, root, baseline)
            except RuntimeError:
                # The probes solve with the run's overrides, as the failed solve did
                try:
                    raise RequirementsConflict(_conflict(requirements, root, baseline)) from None
                finally:
                    _run_state = None
            finally:
                _stop_heartbeat()
        _run_state = (constraints, overrides_path)
        return constraints


def _solve(sources: list[str], constraints: str, root: str, baseline: str) -> None:
    """Compile ``sources`` into ``constraints`` holding the server's pins, which the result keeps for later installs."""
    combined = os.path.join(root, 'combined.txt')
    _combine_requirements(sources, combined)
    # Written whole, then moved in place: a later run reuses any constraints file it finds
    partial = f'{constraints}.part'
    _compile_constraints(partial, combined, _active_overrides_path(), pinned=baseline)
    # Its pins only: the index options are the run's own already
    with open(baseline, encoding='utf-8') as server, open(partial, 'a', encoding='utf-8') as run:
        run.writelines(['\n'] + [line for line in server if not line.startswith('-')])
    os.replace(partial, constraints)


def _conflict(requirements: list[str], root: str, baseline: str) -> str:
    """Say which node, or which two, cannot be installed with the rest."""

    def node(path: str) -> str:
        return os.path.basename(os.path.dirname(path))

    def fails(files: list[str]) -> Optional[str]:
        try:
            _solve(files, os.path.join(root, 'probe.txt'), root, baseline)
        except RuntimeError as e:
            return str(e).removeprefix('Failed to compile constraints: ')
        return None

    for path in requirements:
        reason = fails([path])
        if reason:
            return f'{node(path)} cannot be installed with the server: {reason}'
    for i, first in enumerate(requirements):
        for second in requirements[i + 1 :]:
            reason = fails([first, second])
            if reason and node(first) != node(second):
                return f'{node(first)} and {node(second)} cannot be installed together: {reason}'
    return f'the nodes {", ".join(sorted({node(path) for path in requirements}))} cannot be installed together'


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
    return os.path.join(engine_cache_dir(), 'satisfied', f'{digest}.hash')


def _file_digest(path: str) -> str:
    """Content digest of a file, or empty string when it does not exist."""
    try:
        with open(path, 'rb') as f:
            return hashlib.md5(f.read()).hexdigest()
    except OSError:
        return ''


# A requirements line that pulls in another file: ``-r``/``--requirement`` and
# ``-c``/``--constraint``, with the path after whitespace or ``=``.
_INCLUDE_DIRECTIVE = re.compile(r'^\s*(?:-r|--requirement|-c|--constraint)(?:\s+|=)(?:"([^"]+)"|\'([^\']+)\'|(\S+))')

# ``${VAR}`` in a requirements file, which pip and uv expand from the
# environment - an include's path included. THEIR RULE EXACTLY, which is
# narrower than a programming language's idea of a name: upper case, digits
# and underscores, nothing else. ``$VAR`` and ``%VAR%`` are not expanded by
# either, and neither is ``${lower}``, so none of the three is expanded here -
# expanding a name the INSTALLER leaves alone is worse than expanding nothing,
# because the lock check would then read one file and uv another.
_ENV_REFERENCE = re.compile(r'\$\{([A-Z0-9_]+)\}')


def _expand_env(target: str) -> str:
    """``target`` with every ``${VAR}`` the environment holds put in; an unset one is left as written.

    Expanded BEFORE an include's file is looked for, in both resolvers. An
    include that names a variable (``-r ${EXTRA}.txt``) names a real file
    beside its own once the value is in, so its lines are what a lock has to
    cover; keeping the directive instead handed it to the resolver to read
    again, relative to the cache file the uncovered lines are written into,
    where no such sibling exists. A variable that is NOT set leaves the
    target as it is, so an include naming nothing is still the missing
    include it looks like.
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
            with open(path, 'r', encoding='utf-8', errors='replace') as f:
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
            _file_digest(_active_overrides_path()),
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
    wrapped in a RuntimeError, so every refusal reads the same way regardless
    of the exception type the hook used.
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
            raise RuntimeError(str(e)) from e
        if result:
            excludes.update(result)
    return sorted(excludes)


def _write_excludes_args(names: list[str], exe_dir: str) -> list[str]:
    """``--excludes`` args for an arbitrary name list, or [] when there is none."""
    if not names:
        return []
    path = os.path.join(engine_cache_dir(create=True), 'excludes-combined.txt')
    with open(path, 'w', encoding='utf-8') as f:
        f.write(''.join(f'{name}\n' for name in names))
    # Relative to cwd (exe_dir) — uv splits the value on whitespace (#1256).
    return ['--excludes', os.path.relpath(path, exe_dir)]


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
    args.extend(['--excludes', os.path.relpath(_write_excludes_file(), exe_dir)])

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
    with open(requirements_path, 'r', encoding='utf-8') as f:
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
        return _install_requirements_inner(requirements_path, constraints_path)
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
    uv_args.extend(['--excludes', os.path.relpath(_write_excludes_file(), exe_dir)])

    uv_args.extend(_constraints_args(constraints_path, exe_dir))
    uv_args.extend(_write_excludes_args(hook_excludes, exe_dir))
    uv_args.extend(_override_args(exe_dir))
    uv_args.extend(_link_mode_args())

    # Run uv and stream output (heartbeat is already running from the caller)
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
        error(f'Installation failed: {tail}')
        raise RuntimeError(f'Failed to install {requirements_path}: {tail}')

    # Invalidate import caches so Python can find newly installed packages
    importlib.invalidate_caches()

    # Clear path importer cache for site-packages to force re-scan
    sys.path_importer_cache.pop(_get_site_packages(), None)

    # The install changed the installed set: record the verdict against it.
    _save_verdict(requirements_path, constraints_path)

    debug(f'Installed: {requirements_path}')


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def depends(requirements: Optional[str] = None):
    """
    Install dependencies from a requirements file.

    This is the main entry point for library mode. It:
    1. Bootstraps the environment (pip, uv, platform hacks)
    2. Ensures constraints are up to date
    3. Installs the specified requirements with constraints

    Args:
        requirements: Path to a requirements.txt file. If None, only
                      ensures the environment and constraints are ready.
    """
    debug(f'depends({requirements})')

    # Normalize path
    if requirements:
        requirements = os.path.abspath(requirements)
        debug(f'  Path: {requirements}')
        if not os.path.exists(requirements):
            debug('  File not found, skipping')
            return
        if requirements in _processed:
            debug('  Already processed, skipping')
            return

    cache_dir = engine_cache_dir()
    lock_path = os.path.join(cache_dir, 'install.lock')

    with FileLock(lock_path):
        debug(f'  Lock acquired: {lock_path}')

        # Phase 1: Bootstrap
        bootstrap()

        # Phase 2: Ensure constraints, the file being installed among their inputs; a run with
        # published nodes installs against its own (ensure_run_constraints)
        constraints_path = _run_state[0] if _run_state else ensure_constraints(requirements)

        # Phase 3: Install if requirements provided
        if requirements:
            _install_requirements(requirements, constraints_path)
            _processed.add(requirements)
            debug(f'  Completed: {os.path.basename(requirements)}')

        # Phase 4: Apply platform-specific hacks (after packages may have been installed)
        _apply_pywin32_hack()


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
           engine depends.py --check-lock <lock>     (resolves nothing; exits 1 when the lock does not cover)
           engine depends.py --refresh-lock <lock>   (resolves the lock and writes it)

    After bootstrapping and ensuring constraints, passes all arguments
    through to 'uv pip'. Falls back to standard pip if uv can't build
    source distributions due to virtualenv creation issues.
    """
    if len(sys.argv) == 3 and sys.argv[1] == '--check-lock':
        sys.exit(check_lock(os.path.abspath(sys.argv[2])))

    cache_dir = engine_cache_dir(create=True)
    lock_path = os.path.join(cache_dir, 'install.lock')

    if len(sys.argv) == 3 and sys.argv[1] == '--refresh-lock':
        with FileLock(lock_path):
            bootstrap()
            refresh_lock(os.path.abspath(sys.argv[2]))
        sys.exit(0)

    with FileLock(lock_path):
        # Bootstrap environment
        bootstrap()

        # Ensure constraints are ready
        ensure_constraints()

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
