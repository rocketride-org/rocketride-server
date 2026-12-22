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
The Launcher seam: how a task process is started, reached, stopped and measured.

``TaskEngine`` builds a ``LaunchSpec`` and calls ``Launcher.start``; everything that
differs between runtimes (a local subprocess, a container) stays behind it.
The ``Launch`` it returns behaves like ``asyncio.subprocess.Process`` for what
``TaskEngine`` uses, so the stdio reader and the exit-code bookkeeping do not change.
"""

from __future__ import annotations

import abc
import asyncio
import json
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, List, Optional, Sequence, TypeVar

from ai.constants import CONST_LAUNCH_LINE_MAX_BYTES
from hosting import (
    HOSTED_FLAG,
    MEDIA_FFMPEG_FLAG,
    MEDIA_FFMPEG_TIMEOUT_FLAG,
    MODEL_SERVER_FLAG,
    OAUTH_BROKER_FLAG,
    SHARED_HOST_FLAG,
)

T = TypeVar('T')

# Task subprocesses of a hosted engine get these flags on their command line
# (see the hosting module): --hosted and --shared-host, whatever the runtime
# (TaskEngine._shares_host). Pipeline-supplied args can add flags but not remove these,
# so the task can rely on them.
CONST_HOSTED_CHILD_FLAG = HOSTED_FLAG
CONST_SHARED_HOST_CHILD_FLAG = SHARED_HOST_FLAG

#: Exit when the engine's end of stdin closes: engLib core/init.cpp:34 (the task's C++ options, first wins)
CONST_AUTOTERM_FLAG = '--autoterm'
#: The monitor the engine reads the task's events in: engLib monitor/init.cpp:42 (C++, first wins)
CONST_MONITOR_FLAG = '--monitor='
#: The task's /task/data port, address and channel-token hash: ai/node.py (Python argparse, first wins)
CONST_DATA_PORT_FLAG = '--data_port='
CONST_DATA_HOST_FLAG = '--data_host='
CONST_DATA_TOKEN_FLAG = '--data_token_sha256='

# The engine's option saying a launch line is due on its stdin
# (engLib/core/init.cpp): it waits for the line, and refuses to run without it
CONST_LAUNCH_LINE_FLAG = '--launch-line'

#: The folder of node sources a node is looked for in before the installed nodes: apLib application/api.cpp
#: (C++ option, first wins). The server passes on the folder it was started with; a pipeline's own copy would
#: have its task load code from a folder the pipeline names, so it never reaches the task
CONST_NODES_SOURCE_FLAG = '--nodes='

#: The variable every runtime sets for its task: the launch's own folder, as the task sees it
#: (``LaunchSpec.env_dir``). Set by the runtime last, so no value from the engine's environment replaces it
CONST_ENV_DIR_ENV = 'RR_ENV_DIR'

#: The folder under the engine's that holds one folder per launch: ``<engine dir>/envs/<engine id>/``
CONST_ENVS_DIR = 'envs'

#: The folder inside a launch's own that its nodes are unpacked into: ``<env dir>/nodes``
CONST_ENV_NODES_DIR = 'nodes'

#: The engine's folder inside the task image (its WORKDIR): a container's or a pod's launch folder is under it
CONST_CONTAINER_ENGINE_DIR = '/opt/rocketride'

# The launch line's format; the engine refuses any other version
LAUNCH_LINE_VERSION = 1

#: Every option ``task_argv`` sets for a task, by name (no ``=``), but ``--hosted``, ``--shared-host`` and
#: ``--modelserver``: a pipeline's own copy of one never reaches the task (task_engine
#: ``CONST_OPERATOR_ONLY_ARGS``). The two hosting flags only make a task stricter, and ``--modelserver`` is the
#: pipeline's on a self-hosted engine that names none (task_engine ``CONST_SHARED_ENGINE_ONLY_ARGS``).
#: ``--launch-line`` is the server's alone: a pipeline's own would have the engine wait for a line on stdin
#: that no launch sends.
CONST_ENGINE_SET_ARGS = frozenset(
    flag.rstrip('=')
    for flag in (
        CONST_AUTOTERM_FLAG,
        CONST_MONITOR_FLAG,
        CONST_DATA_PORT_FLAG,
        CONST_DATA_HOST_FLAG,
        CONST_DATA_TOKEN_FLAG,
        OAUTH_BROKER_FLAG,
        MEDIA_FFMPEG_FLAG,
        MEDIA_FFMPEG_TIMEOUT_FLAG,
        CONST_LAUNCH_LINE_FLAG,
        CONST_NODES_SOURCE_FLAG,
    )
)


def is_secret_egress_key(name: str) -> bool:
    """
    Whether a member of the task file's ``egress`` section is a secret.

    The rule ``egress.cpp``'s ``isSecretKey`` masks by: the name holds
    token, secret or key, in any case. A secret member rides the launch line,
    never the task file.

    Args:
        name: The member's name.

    Returns:
        True when the member is a secret.
    """
    lower = name.lower()
    return 'token' in lower or 'secret' in lower or 'key' in lower


def as_written(text: str) -> str:
    """The text as it is: the scrub of a launch whose engine masks nothing."""
    return text


@dataclass
class LaunchLine:
    """
    What one launch's engine reads on its stdin and its task file never carries (R293, R294).

    ``TaskEngine._build_task`` puts the secret here: this launch's whole
    ``egress`` section, its token included. The engine merges it into the
    task it loaded, in memory (``engLib/launch``). No field shows in a repr,
    so a log line of the object carries nothing of it.
    """

    # The task's egress section as the egress service gave it, token included; None without the service
    egress: Optional[Dict[str, Any]] = field(default=None, repr=False)

    @property
    def due(self) -> bool:
        """Whether this launch has a line to deliver: an egress section."""
        return self.egress is not None

    def encode(self) -> bytes:
        """
        The line as it is written to the engine's stdin.

        ``{"v": 1, "egress": {...}}`` and one newline: compact JSON, ASCII
        only, so no byte of a value can end the line early. ``egress`` is
        left out when there is none.

        Returns:
            The line, its newline included.
        """
        line: Dict[str, Any] = {'v': LAUNCH_LINE_VERSION}
        if self.egress is not None:
            line['egress'] = self.egress
        return json.dumps(line, separators=(',', ':'), ensure_ascii=True).encode('ascii') + b'\n'


@dataclass
class LaunchSpec:
    """Everything a runtime needs to start one task; the runtime decides how."""

    # The task's id, for names and labels
    task_id: str
    # The resolved task file; never logged, and not in a repr (a self-driven
    # engine's component configs are in it, R286). The egress token is not:
    # it rides launch_line
    task_file: bytes = field(repr=False)
    # SHA-256 of the run's /task/data token (the token itself never leaves Task)
    token_sha256: str
    # The task's environment, already filtered by the allowlist
    env: Dict[str, str]
    # The end of the command line: the pipeline's arguments, then the engine's own options
    args: List[str] = field(default_factory=list)
    # The model server address EAS was started with, if any
    modelserver: Optional[str] = None
    # The server's own settings a task needs, read from the server's environment
    # (ai.common.server_env): no task gets them in its environment, each rides
    # its own flag (see the hosting module). None leaves the flag off
    # The operator's self-hosted OAuth broker (RR_OAUTH_BROKER_URL): --oauth-broker=
    oauth_broker: Optional[str] = None
    # The FFmpeg executable the media nodes run (RR_MEDIA_FFMPEG): --media-ffmpeg=
    media_ffmpeg: Optional[str] = None
    # The bound on each FFmpeg encode, as text (RR_MEDIA_FFMPEG_TIMEOUT): --media-ffmpeg-timeout=
    media_ffmpeg_timeout: Optional[str] = None
    # The engine is hosted (--saas): the task gets --hosted
    hosted: bool = False
    # The guards for a shared host apply (TaskEngine._shares_host): the task gets --shared-host
    shared_host: bool = False
    # Attach the VS Code debugger to the task (subprocess runtime only)
    debug_attach: bool = False
    # The launch line (LaunchLine.encode), written to the task's stdin right
    # after it starts; None when the launch has none. Never logged
    launch_line: Optional[bytes] = field(default=None, repr=False)
    # The launch's own folder as the task sees it, ``<engine dir>/envs/<engine id>``: the task installs its
    # packages and unpacks its nodes there, so no two launches share either. The runtime tells the task
    # with RR_ENV_DIR. None leaves the task as it was started before launches had one
    env_dir: Optional[str] = None
    # Masks what the task, or the runtime's CLI attached to it, wrote while the task started, for the log and the
    # start's error, with the values the engine masks in the task's output (TaskEngine.masked_cut_text); it gets the
    # text the runtime read, before the 4000-character cut
    scrub: Callable[[str], str] = field(default=as_written, repr=False, compare=False)


def check_launch_line(launcher: 'Launcher', line: Optional[bytes]) -> None:
    """
    Refuse, before anything starts, a launch line the runtime cannot deliver.

    There is no fallback: a line that cannot reach the engine's stdin is
    never written anywhere else, so the start is refused. A runtime that
    does not say it delivers the line (``Launcher.delivers_launch_line``)
    cannot. The messages name the runtime, or the size and the cap, never a
    value of the line.

    Args:
        launcher: The runtime that would start the task.
        line: The launch line, its newline included; None when the launch has none.

    Raises:
        RuntimeError: The runtime cannot deliver a line, or the line is over
            ``CONST_LAUNCH_LINE_MAX_BYTES``.
    """
    if line is None:
        return
    if not getattr(launcher, 'delivers_launch_line', False):
        runtime = getattr(launcher, 'name', '') or type(launcher).__name__
        raise RuntimeError(
            f"Refusing to run: the {runtime} runtime cannot deliver the launch line on the engine's stdin, "
            "and the engine's secrets go nowhere else"
        )
    size = len(line) - 1 if line.endswith(b'\n') else len(line)
    if size > CONST_LAUNCH_LINE_MAX_BYTES:
        raise RuntimeError(
            f'Refusing to run: the launch line is {size} bytes, over its cap of {CONST_LAUNCH_LINE_MAX_BYTES}'
        )


def task_argv(
    spec: LaunchSpec,
    script: str,
    task_file: str,
    port: int,
    host: str,
    modelserver: Optional[str],
    nodes_source: Optional[str] = None,
) -> List[str]:
    """
    The task's argv after the executable.

    Args:
        spec: What to launch.
        script: The node script, as the task sees it.
        task_file: The task file, as the task sees it.
        port: The port the task's ``/task/data`` listens on.
        host: The address it binds.
        modelserver: The model server address as the task dials it, if any.
        nodes_source: The folder the task looks for a node in first (``--nodes=<folder>``), as the task sees
            it: the node sources the server was started with, or, for a server started with none, the
            launch's own nodes folder (``<env dir>/nodes``). None or '' passes no folder.

    Returns:
        The argument list: the engine's own options first, the pipeline's (``spec.args``) last. Every parser
        of a task's options takes the FIRST occurrence (the C++ options, rocketlib's ``hosting``, ``ai.node``),
        and the engine drops a pipeline's own copy of each it sets besides (``CONST_ENGINE_SET_ARGS``).
    """
    # --autoterm: exit when parent dies (stdin closes)
    args = [script, task_file, CONST_AUTOTERM_FLAG, f'{CONST_MONITOR_FLAG}app']
    args.extend(
        [
            f'{CONST_DATA_PORT_FLAG}{port}',
            f'{CONST_DATA_HOST_FLAG}{host}',
            f'{CONST_DATA_TOKEN_FLAG}{spec.token_sha256}',
        ]
    )
    if spec.hosted:
        args.append(CONST_HOSTED_CHILD_FLAG)
    if spec.shared_host:
        args.append(CONST_SHARED_HOST_CHILD_FLAG)
    if modelserver:
        args.append(f'{MODEL_SERVER_FLAG}{modelserver}')
    # The node sources the server looks in first: its tasks look in the same folder. A server with none
    # passes the launch's own nodes folder
    if nodes_source:
        args.append(f'{CONST_NODES_SOURCE_FLAG}{nodes_source}')
    # The server's settings for its tasks, each only when the operator set it
    for flag, value in (
        (OAUTH_BROKER_FLAG, spec.oauth_broker),
        (MEDIA_FFMPEG_FLAG, spec.media_ffmpeg),
        (MEDIA_FFMPEG_TIMEOUT_FLAG, spec.media_ffmpeg_timeout),
    ):
        if value:
            args.append(f'{flag}{value}')
    # The flag only, never the line: the engine waits for it on stdin
    if spec.launch_line is not None:
        args.append(CONST_LAUNCH_LINE_FLAG)
    args.extend(spec.args)
    return args


#: Seconds the output of a child that exited gets to end, before this side of its pipes is closed
CONST_PIPE_GRACE = 2.0


async def reap(process: asyncio.subprocess.Process, pipes: Sequence[int] = (1, 2)) -> None:
    """
    Wait for a child that was killed or is ending, without waiting for whoever else holds its pipes.

    On Python 3.12 ``wait()`` and ``communicate()`` return only once every pipe
    has closed, and a process the child left behind (a helper of ``kubectl`` or
    ``docker``) can hold one open for as long as it lives. So this waits for the
    exit itself, gives the output ``CONST_PIPE_GRACE`` seconds to end, then
    closes this side of the pipes still open: their readers get what had
    arrived.

    Args:
        process: The child, killed or ending.
        pipes: The output descriptors to close if they are still open.
    """
    # asyncio has no public way to close a child's pipes; a test's stand-in has no transport
    transport = getattr(process, '_transport', None)
    if transport is not None:
        output = [pipe for pipe in map(transport.get_pipe_transport, pipes) if pipe is not None]
        try:
            while process.returncode is None:
                await asyncio.sleep(0.01)
            stdin = transport.get_pipe_transport(0)
            # Nobody will take what is left to write, and close() would wait for it to be taken
            if stdin is not None and (not stdin.is_closing() or stdin.get_write_buffer_size()):
                stdin.abort()
            deadline = time.monotonic() + CONST_PIPE_GRACE
            while any(not pipe.is_closing() for pipe in output) and time.monotonic() < deadline:
                await asyncio.sleep(0.01)
        finally:
            # On a cancel too. A paused one too: what had arrived stays readable, and wait() needs it closed
            for pipe in output:
                pipe.close()
    await process.wait()


def keep_reads(stream: Optional[asyncio.StreamReader]) -> bytearray:
    """
    Make ``stream.read()`` keep what it takes, and return where it is kept.

    A cancelled read to the end drops the chunks it had already taken, and a
    roll-back reads the same stream again. Until the caller clears what is
    returned, every read to the end starts with it.

    Args:
        stream: The child's output, or None when it has no pipe.

    Returns:
        What was taken and not yet cleared.
    """
    if stream is None:
        return bytearray()
    kept = getattr(stream, '_kept', None)
    if kept is None:
        kept = stream._kept = bytearray()
        read = stream.read

        async def keeping(n: int = -1) -> bytes:
            if n >= 0:
                return await read(n)
            while chunk := await read(65536):
                kept.extend(chunk)
            return bytes(kept)

        stream.read = keeping
    return kept


async def reap_reading(process: asyncio.subprocess.Process, read: Awaitable[Any], pipes: Sequence[int] = (1, 2)) -> Any:
    """
    ``reap`` while ``read`` takes the child's output, and return what it read.

    A cancel of the caller ends the read too, before it is raised: a stream
    takes one reader at a time, and a roll-back reads the same one again.

    Args:
        process: The child, killed or ending.
        read: The read of its output.
        pipes: As for ``reap``.

    Returns:
        What ``read`` returned.
    """
    reading = asyncio.ensure_future(read)
    try:
        await reap(process, pipes)
        return await reading
    finally:
        if not reading.done():
            reading.cancel()
            await asyncio.wait([reading])


async def reap_said(process: asyncio.subprocess.Process) -> bytes:
    """
    ``reap``, keeping what the child wrote on its stderr.

    Args:
        process: The child, killed or ending, whose output nobody else reads.

    Returns:
        Its stderr, as far as it arrived.
    """
    kept = keep_reads(getattr(process, 'stderr', None))
    _, said = await reap_reading(process, process.communicate())
    kept.clear()
    return said


async def wait_through_cancels(future: asyncio.Future[Any]) -> None:
    """
    Wait for ``future`` to end, through every cancel of the caller meanwhile.

    For a caller that must not end before what it started has ended: a
    runtime's start that removes what it made, a create the runtime answers.
    The caller's cancels are taken here, not raised: it raises its own.

    Args:
        future: What to wait for.
    """
    while not future.done():
        try:
            await asyncio.wait([future])
        except asyncio.CancelledError:
            pass


async def finish_through_cancels(work: Awaitable[T]) -> T:
    """
    Run ``work`` to its end in a task of its own, through every cancel of the caller meanwhile.

    For a rollback: a stop cancels a start once, and one that comes while a
    start that failed undoes what it made would cut that short, with nothing
    left to give back what stays. The cancels are taken here; the caller
    raises its own failure after.

    Args:
        work: What to run, not started yet.

    Returns:
        Its result; its own error is raised.
    """
    running = asyncio.ensure_future(work)
    await wait_through_cancels(running)
    return running.result()


class Launch(abc.ABC):
    """One started task, shaped like ``asyncio.subprocess.Process``.

    ``process`` is a real ``asyncio.subprocess.Process`` whose stdout, stderr
    and stdin are the task's own; ``address`` is where its ``/task/data``
    listens. ``returncode``, ``wait``, ``terminate`` and ``kill`` speak for the
    task itself, which for a container is not the process that carries its
    stdio.
    """

    def __init__(self, process: asyncio.subprocess.Process, address: str) -> None:
        """Keep the stdio-carrying process and the data address.

        Args:
            process: The process whose stdio is the task's.
            address: ``host:port`` of the task's ``/task/data``.
        """
        self.process = process
        self.address = address

    @property
    def pid(self) -> Optional[int]:
        """The pid of the stdio-carrying process, for log lines."""
        return self.process.pid

    @property
    @abc.abstractmethod
    def returncode(self) -> Optional[int]:
        """The task's exit code, or None while it runs."""

    @property
    def lost(self) -> Optional[str]:
        """What the runtime saw of a task it lost, for the task's console; else None.

        Read for a task that ended without reporting it (no ``>EXIT``) and that
        nobody asked to stop.
        """
        return None

    async def oom_killed(self) -> bool:
        """Whether the kernel's out-of-memory killer ended the task, as only a container's runtime can tell.

        Asked only of a task that ended by SIGKILL without reporting it.
        """
        return False

    @property
    def ended_before_kill(self) -> bool:
        """Whether the task had ended by itself when the engine's kill came, so its exit code is its own.

        Only a runtime that looks before it kills can tell; the others say no.
        """
        return False

    @abc.abstractmethod
    async def wait(self) -> int:
        """Wait for the task to exit and return its exit code."""

    @abc.abstractmethod
    def terminate(self) -> None:
        """Ask the task to stop (SIGTERM)."""

    @abc.abstractmethod
    def kill(self) -> None:
        """Stop the task now (SIGKILL)."""

    @abc.abstractmethod
    def metrics(self) -> Dict[str, Any]:
        """Keyword arguments telling ``TaskMetrics`` where CPU and memory come from."""

    @abc.abstractmethod
    async def cleanup(self) -> None:
        """Release what the launch holds; safe to call more than once."""


class Launcher(abc.ABC):
    """Starts tasks for one runtime; one instance serves every Task of a process."""

    # The runtime's name, as given to --runtime
    name: str = ''

    # Whether the runtime writes the launch line to the task's stdin. A
    # runtime that cannot is refused every launch that has one
    # (check_launch_line): no runtime says so by default. docker delivers it
    # through the attached `start -a -i`, k8s through `kubectl attach -i`
    # after the start stream
    delivers_launch_line: bool = False

    # The task cannot see the engine's files, so TaskEngine says what it needs from them.
    # A CLI process carries its stdio, so the task can be cut off from the engine while it runs.
    # Its runtime reports a signal that ended the task, a Linux process, as 128 plus the signal's number
    isolated: bool = False

    async def prepare(self) -> None:
        """One-time work before the first task; ``TaskServer`` runs it at start."""

    @property
    @abc.abstractmethod
    def task_data_path(self) -> str:
        """The engine's data directory as the task sees it (``paths.base`` in the task file)."""

    @abc.abstractmethod
    async def start(self, spec: LaunchSpec) -> Launch:
        """Start a task; on any failure release what was taken and raise."""
