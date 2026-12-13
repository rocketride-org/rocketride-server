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
import shutil
import sys
import tempfile
from typing import TYPE_CHECKING, Any, Dict, Optional

from rocketlib import debug, nodesSourceDir

from ai import CONST_AI_NODE_SCRIPT
from ai.constants import CONST_SUBPROCESS_BUFFER_LIMIT, CONST_TASK_DATA_PATH

from .base import Launch, Launcher, LaunchSpec, check_launch_line, task_argv

if TYPE_CHECKING:
    from ..task_server import TaskServer

# The python shim for VS Code subprocess debugging is copied once per process
copied_python_shim = False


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
    fd, taskpath = tempfile.mkstemp(suffix='.json', prefix=f'task-{task_id}-')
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
            debug(f'Could not remove the task file {taskpath}: {e}')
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

    def __init__(self, process: asyncio.subprocess.Process, port: int, taskpath: str, server: 'TaskServer') -> None:
        """
        Keep what cleanup has to give back.

        Args:
            process: The task process.
            port: The data port taken from the server's pool.
            taskpath: The task file on disk.
            server: The server whose pool the port came from.
        """
        super().__init__(process, f'127.0.0.1:{port}')
        self._port: Optional[int] = port
        self._taskpath: Optional[str] = taskpath
        self._server = server
        # The write of the launch line, while it runs (a reference keeps the task alive)
        self._delivery: Optional[asyncio.Task] = None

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
        """Wait for the process to exit."""
        return await self.process.wait()

    def terminate(self) -> None:
        """Send SIGTERM to the process."""
        self.process.terminate()

    def kill(self) -> None:
        """Send SIGKILL to the process."""
        self.process.kill()

    def metrics(self) -> Dict[str, Any]:
        """CPU and memory from psutil over the process tree."""
        return {'pid': self.process.pid}

    async def cleanup(self) -> None:
        """Stop a launch line write still waiting on the pipe, remove the task file and give the port back."""
        if self._delivery is not None and not self._delivery.done():
            self._delivery.cancel()
        self._delivery = None
        _release(self._server, self._taskpath, self._port)
        self._taskpath = None
        self._port = None


def _release(server: 'TaskServer', taskpath: Optional[str], port: Optional[int]) -> None:
    """
    Remove a task file and give a port back, ignoring what is already gone.

    A task file that stays holds the run's resolved secrets: it is named in the log.

    Args:
        server: The server whose pool the port came from.
        taskpath: The task file, or None.
        port: The data port, or None.
    """
    if taskpath:
        try:
            os.remove(taskpath)
        except FileNotFoundError:
            pass
        except OSError as e:
            debug(f'Could not remove the task file {taskpath}: {e}')
    if port:
        server.release_port(port)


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
        self._server = server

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
        check_launch_line(self, spec.launch_line)
        os.makedirs(self.task_data_path, exist_ok=True)

        taskpath: Optional[str] = None
        port: Optional[int] = None
        try:
            taskpath = await write_task_file(spec.task_id, spec.task_file)
            exec_path = _python_shim() if spec.debug_attach else sys.executable
            port = self._server.assign_port()
            process = await asyncio.create_subprocess_exec(
                exec_path,
                # A task on this host sees the server's folders, so it is given the server's node sources
                *task_argv(spec, CONST_AI_NODE_SCRIPT, taskpath, port, '127.0.0.1', spec.modelserver, nodesSourceDir()),
                cwd=os.path.dirname(exec_path),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                limit=CONST_SUBPROCESS_BUFFER_LIMIT,
                env=spec.env,
            )
        except BaseException:
            _release(self._server, taskpath, port)
            raise
        launch = SubprocessLaunch(process, port, taskpath, self._server)
        if spec.launch_line is not None:
            launch.deliver(spec.launch_line)
        return launch
