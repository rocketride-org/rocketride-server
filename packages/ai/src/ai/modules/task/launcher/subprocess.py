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

"""
The subprocess runtime: the task is a child process of the engine.

This is the launch block ``TaskEngine.start_task`` used to hold: the task file in a
``mkstemp`` 0600 file, a data port from the server's pool, and the python shim
for VS Code subprocess debugging. The launch line, when the launch has one,
goes to the child's stdin right after it starts.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
import shutil
import signal
import stat
import sys
import tempfile
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Set

from rocketlib import debug, nodesSourceDir, warning

from ai import CONST_AI_NODE_SCRIPT
from ai.constants import CONST_SUBPROCESS_BUFFER_LIMIT, CONST_TASK_DATA_PATH

from .base import CONST_ENV_DIR_ENV, CONST_ENV_NODES_DIR, CONST_ENVS_DIR
from .base import Launch, Launcher, LaunchSpec, check_launch_line, task_argv

if TYPE_CHECKING:
    from ..task_server import TaskServer

# The python shim for VS Code subprocess debugging is copied once per process
copied_python_shim = False

# Matches task files created by write_task_file: task-<task_id>-p<server_pid>-<random>.json
_TASK_FILE_PID_RE = re.compile(r'^task-.+-p(\d+)-[A-Za-z0-9_]+\.json$')


def file_checksum(path: str) -> str:
    """
    SHA-256 of a file, read in 8 KiB chunks.

    Args:
        path: File to hash.

    Returns:
        Hexadecimal SHA-256 digest.
    """
    hash_sha256 = hashlib.sha256()
    with open(path, 'rb') as f:
        while chunk := f.read(8192):
            hash_sha256.update(chunk)
    return hash_sha256.hexdigest()


async def write_task_file(task_id: str, data: bytes) -> str:
    """
    Write the task file to a new temporary file.

    ``mkstemp`` gives owner-only permissions (0600), an unpredictable name and
    exclusive creation, so the secrets in the file are not readable by others
    and a planted symlink is never followed.

    Args:
        task_id: The task's id, part of the file name.
        data: The resolved task file.

    Returns:
        The path of the new file.

    Raises:
        OSError: If the file cannot be created or written; a half-written file is removed.
    """
    fd, taskpath = tempfile.mkstemp(suffix='.json', prefix=f'task-{task_id}-p{os.getpid()}-')
    try:
        with os.fdopen(fd, 'wb') as f:
            await asyncio.to_thread(f.write, data)
    except BaseException:
        # Part of the resolved secrets may already be in it, and no caller has the path
        try:
            os.remove(taskpath)
        except FileNotFoundError:
            pass
        except OSError as e:
            warning(f'Could not remove the task file {taskpath}: {e}')
        raise
    return taskpath


async def write_launch_line(process: asyncio.subprocess.Process, line: bytes) -> None:
    """
    Write the launch line to the task's stdin and wait until the pipe has taken it.

    Run as a task of its own: a line longer than the pipe's buffer (64 KiB on
    Linux, less on Windows) is taken only as fast as the engine reads it, and
    the start must not wait on that. stdin stays open afterwards: the engine's
    ``--autoterm`` ends it when stdin closes. An engine that ends before it
    read the line fails the write; the error is logged by its type only (the
    launch's own exit handling reports the engine's end), and the line is
    never logged.

    Args:
        process: The task process; its stdin is a pipe.
        line: The launch line, its newline included.
    """
    try:
        process.stdin.write(line)
        await process.stdin.drain()
    except OSError as e:
        debug(f'The launch line was not delivered to the engine: {type(e).__name__}')


def _python_shim() -> str:
    """
    The python shim VS Code needs to attach to a subprocess.

    The debugger launches subprocesses through a ``python`` executable next to
    the engine, so the engine is copied there once per process (again if it
    changed).

    Returns:
        The path of the shim.

    Raises:
        RuntimeError: If the shim does not exist and cannot be created.
    """
    global copied_python_shim

    execdir = os.path.dirname(sys.executable)
    _, ext = os.path.splitext(sys.executable)
    execpython = os.path.join(execdir, f'python{ext}')
    execengine = sys.executable

    if not copied_python_shim:
        should_copy = not os.path.exists(execpython)
        if not should_copy:
            try:
                should_copy = file_checksum(execengine) != file_checksum(execpython)
            except Exception:
                should_copy = True

        if should_copy:
            try:
                shutil.copy2(execengine, execpython)
            except Exception as e:
                if not os.path.exists(execpython):
                    raise RuntimeError(f"Failed to create debug shim '{execpython}': {e}")

        copied_python_shim = True

    return execpython


class SubprocessLaunch(Launch):
    """A task running as a child process; the process is the task."""

    def __init__(
        self,
        process: asyncio.subprocess.Process,
        port: int,
        taskpath: str,
        server: 'TaskServer',
        env_dir: Optional[str] = None,
        *,
        process_group: bool = False,
        launcher: Optional['SubprocessLauncher'] = None,
    ) -> None:
        """
        Keep what cleanup has to give back.

        Args:
            process: The task process.
            port: The data port taken from the server's pool.
            taskpath: The task file on disk.
            server: The server whose pool the port came from.
            env_dir: The launch's own folder (``LaunchSpec.env_dir``), or None for a launch without one.
            process_group: True when ``process`` leads its own POSIX session/process group (``start_new_session``).
            launcher: The owning launcher, to track leftover task files for later retry.
        """
        super().__init__(process, f'127.0.0.1:{port}')
        self._port: Optional[int] = port
        self._taskpath: Optional[str] = taskpath
        self._server = server
        self._env_dir: Optional[str] = env_dir
        self._process_group: bool = process_group
        self._launcher = launcher
        # The write of the launch line, while it runs (a reference keeps the task alive)
        self._delivery: Optional[asyncio.Task] = None
        # Reap surviving process-group descendants the moment the leader exits.
        # asyncio.subprocess.Process.wait() waits for stdout/stderr EOF as well as exit,
        # so hooking protocol.process_exited (fired on SIGCHLD before pipe EOF) breaks
        # any deadlock from a descendant holding inherited pipes open on stop or crash.
        if process_group and os.name != 'nt':
            if process.returncode is not None:
                self._reap_group()
            else:
                protocol = getattr(process, '_protocol', None)
                orig_exited = getattr(protocol, 'process_exited', None)
                if callable(orig_exited):

                    def _on_process_exited() -> None:
                        orig_exited()
                        self._reap_group()

                    protocol.process_exited = _on_process_exited

    def deliver(self, line: bytes) -> None:
        """
        Start writing the launch line to the process's stdin, without waiting for it.

        Args:
            line: The launch line, its newline included.
        """
        self._delivery = asyncio.create_task(write_launch_line(self.process, line))

    @property
    def returncode(self) -> Optional[int]:
        """The process exit code, or None while it runs."""
        return self.process.returncode

    async def wait(self) -> int:
        """Wait for the process to exit and reap any surviving process-group descendants."""
        rc = await self.process.wait()
        self._reap_group()
        return rc

    def terminate(self) -> None:
        """Send SIGTERM to the process."""
        self.process.terminate()

    def _kill_group(self) -> None:
        """Send SIGKILL to this launch's own POSIX process group so descendants cannot outlive it."""
        if not self._process_group or os.name == 'nt':
            return
        pid = self.process.pid
        if pid and pid != os.getpgrp():
            try:
                os.killpg(pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError, OSError):
                pass

    def _reap_group(self) -> None:
        """Reap the process group once after the leader exits and disarm further group signals."""
        if self._process_group:
            self._kill_group()
            self._process_group = False

    def kill(self) -> None:
        """Send SIGKILL to the process and, on POSIX, its process group."""
        self._kill_group()
        try:
            self.process.kill()
        except ProcessLookupError:
            pass

    def metrics(self) -> Dict[str, Any]:
        """CPU and memory from psutil over the process tree."""
        return {'pid': self.process.pid}

    async def cleanup(self) -> None:
        """
        Stop a launch line write still waiting on the pipe, remove the task file and give the port back.

        The launch's own folder goes too, once the process has ended: a process still alive reads its
        packages and nodes from it, so its folder is left for the next server start to remove
        (``SubprocessLauncher.prepare``).
        """
        if self._delivery is not None and not self._delivery.done():
            self._delivery.cancel()
        self._delivery = None
        if _release(self._server, self._taskpath, self._port):
            if self._launcher is not None and self._taskpath:
                self._launcher._leftover_taskfiles.discard(self._taskpath)
            self._taskpath = None
        elif self._launcher is not None and self._taskpath:
            self._launcher._leftover_taskfiles.add(self._taskpath)
        self._port = None
        if self.process.returncode is not None:
            # Reap any helper/descendant still in the launch's process group before
            # removing its launch folder (and disarm further group signals).
            self._reap_group()
        if self._env_dir and self.process.returncode is not None:
            # Off the event loop: a run may have installed a whole set of packages there
            await asyncio.to_thread(shutil.rmtree, self._env_dir, True)
            if os.path.exists(self._env_dir):
                # Kept, so a later cleanup tries again; the next server start removes what is left
                warning(f'The launch folder {self._env_dir} could not be removed completely')
            else:
                self._env_dir = None


def envs_root() -> str:
    """
    The folder that holds one folder per launch of this server: ``<engine dir>/envs/<server pid>``.

    Named by this server's process id: several servers can run from one engine folder (the test suites
    do), each numbers its launches from one, and none may remove another's folders.

    Returns:
        The path, under the folder of the engine executable.
    """
    return os.path.join(_all_envs_root(), str(os.getpid()))


def _all_envs_root() -> str:
    """The folder that holds one folder per server started from this engine folder: ``<engine dir>/envs``."""
    return os.path.join(os.path.dirname(sys.executable), CONST_ENVS_DIR)


def _sweep_envs() -> None:
    """
    Remove the launch folders no live server owns, and this server's own from an earlier use of its id.

    A folder under ``<engine dir>/envs`` is named by the process id of the server that made it. One whose
    process is gone was left by a server that was killed; one under this server's own id was left by an
    earlier process the system gave the same id. A folder of a server that is still running is not touched.
    """
    import psutil

    root = _all_envs_root()
    try:
        names = os.listdir(root)
    except OSError:
        return
    own = str(os.getpid())
    for name in names:
        if name != own and name.isdigit() and psutil.pid_exists(int(name)):
            continue
        target = os.path.join(root, name)
        shutil.rmtree(target, ignore_errors=True)
        if os.path.exists(target):
            warning(f'The launch folder {target} could not be removed completely')


def _sweep_task_files() -> List[str]:
    """
    Remove leftover task files no live server owns, and this server's own from an earlier use of its id.

    Mirrors ``_sweep_envs`` for ``$TMPDIR/task-*-p<pid>-*.json``: only regular files owned by the current user
    are considered; a file whose server process is still running is left untouched; one owned by a dead server
    or by this PID before any launch is removed, with a warning if removal fails.

    Returns:
        Paths whose removal failed, so the launcher can keep retrying them.
    """
    import psutil

    root = tempfile.gettempdir()
    try:
        names = os.listdir(root)
    except OSError:
        return []
    own = os.getpid()
    uid = os.getuid() if hasattr(os, 'getuid') else None
    leftovers: List[str] = []
    for name in names:
        match = _TASK_FILE_PID_RE.match(name)
        if not match:
            continue
        path = os.path.join(root, name)
        try:
            st = os.lstat(path)
        except OSError:
            continue
        if not stat.S_ISREG(st.st_mode):
            continue
        if uid is not None and st.st_uid != uid:
            continue
        pid = int(match.group(1))
        if pid <= 0:
            continue
        if pid != own:
            try:
                if psutil.pid_exists(pid):
                    continue
            except (OverflowError, ValueError):
                continue
        try:
            os.remove(path)
        except FileNotFoundError:
            pass
        except OSError as e:
            leftovers.append(path)
            warning(f'Could not remove the task file {path}: {e}')
    return leftovers


def _release(server: 'TaskServer', taskpath: Optional[str], port: Optional[int]) -> bool:
    """
    Remove a task file and give a port back, ignoring what is already gone.

    A task file that stays holds the run's resolved secrets: it is named in the log.

    Args:
        server: The server whose pool the port came from.
        taskpath: The task file, or None.
        port: The data port, or None.

    Returns:
        True when the task file is gone (removed, already absent, or None); False when removal failed.
    """
    removed = True
    if taskpath:
        try:
            os.remove(taskpath)
        except FileNotFoundError:
            pass
        except OSError as e:
            removed = False
            warning(f'Could not remove the task file {taskpath}: {e}')
    if port:
        server.release_port(port)
    return removed


class SubprocessLauncher(Launcher):
    """Starts each task as a child process of the engine."""

    name = 'spawn'

    # The child's stdin is a pipe the server owns: the launch line goes there
    delivers_launch_line = True

    def __init__(self, server: 'TaskServer') -> None:
        """
        Bind to the server whose port pool the tasks use.

        Args:
            server: The task server.
        """
        super().__init__()
        self._server = server
        self._leftover_taskfiles: Set[str] = set()

    def cleanup_leftovers(self) -> None:
        """Retry removing task files whose initial removal failed."""
        for path in list(self._leftover_taskfiles):
            try:
                os.remove(path)
                self._leftover_taskfiles.discard(path)
            except FileNotFoundError:
                self._leftover_taskfiles.discard(path)
            except OSError:
                pass

    async def prepare(self) -> None:
        """
        Remove folders and task files earlier launches left behind (``_sweep_envs``, ``_sweep_task_files``).

        Run once, when the server starts: no engine of this server is alive then, so every folder under
        its own id, and every folder/task file of a server that is gone, is one a launch could not remove (a server
        that was killed, a process that outlived its stop). Done in this thread, without an await: a
        start that follows makes its own folder and task files only after it.
        """
        _sweep_envs()
        self._leftover_taskfiles.update(_sweep_task_files())

    @property
    def task_data_path(self) -> str:
        """The engine's own data directory."""
        return CONST_TASK_DATA_PATH

    async def start(self, spec: LaunchSpec) -> SubprocessLaunch:
        """
        Write the task file, take a port, start the child and write its launch line.

        The launch line is checked before anything is taken (``check_launch_line``)
        and written after the child starts, by a task of its own
        (``write_launch_line``): the start never waits on the pipe.

        Args:
            spec: What to launch.

        Returns:
            The running task.

        Raises:
            OSError: If the file cannot be written or the process cannot start.
            RuntimeError: If the debug shim cannot be created, or the launch
                line is over its cap.
        """
        self.cleanup_leftovers()
        check_launch_line(self, spec.launch_line)
        os.makedirs(self.task_data_path, exist_ok=True)

        taskpath: Optional[str] = None
        port: Optional[int] = None
        # A task on this host sees the server's folders, so it is given the server's node sources
        nodes_source = nodesSourceDir()
        env = spec.env
        try:
            if spec.env_dir:
                # The launch's own folder, with the nodes folder its task unpacks into. A server started
                # with no node sources has its task look for its nodes there
                nodes_dir = os.path.join(spec.env_dir, CONST_ENV_NODES_DIR)
                os.makedirs(nodes_dir, exist_ok=True)
                nodes_source = nodes_source or nodes_dir
                env = {**spec.env, CONST_ENV_DIR_ENV: spec.env_dir}
            taskpath = await write_task_file(spec.task_id, spec.task_file)
            exec_path = _python_shim() if spec.debug_attach else sys.executable
            port = self._server.assign_port()
            own_group = os.name != 'nt'
            spec.hand_over()
            process = await asyncio.create_subprocess_exec(
                exec_path,
                *task_argv(spec, CONST_AI_NODE_SCRIPT, taskpath, port, '127.0.0.1', spec.modelserver, nodes_source),
                cwd=os.path.dirname(exec_path),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                limit=CONST_SUBPROCESS_BUFFER_LIMIT,
                env=env,
                start_new_session=own_group,
            )
        except BaseException:
            if not _release(self._server, taskpath, port) and taskpath:
                self._leftover_taskfiles.add(taskpath)
            # No process was started in it
            if spec.env_dir:
                shutil.rmtree(spec.env_dir, ignore_errors=True)
                if os.path.exists(spec.env_dir):
                    warning(f'The launch folder {spec.env_dir} could not be removed completely')
            raise
        launch = SubprocessLaunch(
            process, port, taskpath, self._server, spec.env_dir, process_group=own_group, launcher=self
        )
        if spec.launch_line is not None:
            launch.deliver(spec.launch_line)
        return launch
