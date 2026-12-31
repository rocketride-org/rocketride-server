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
import re
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple, TypeVar

from rocketlib import debug, warning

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

#: The variable a container runtime sets for a task that runs published custom nodes (``LaunchSpec.custom_nodes``)
CONST_CUSTOM_NODES_ENV = 'RR_CUSTOM_NODES'

#: The folder under the engine's that holds one folder per launch: ``<engine dir>/envs/<engine id>/``
CONST_ENVS_DIR = 'envs'

#: The folder inside a launch's own that its nodes are unpacked into: ``<env dir>/nodes``
CONST_ENV_NODES_DIR = 'nodes'

#: The engine's folder inside the task image (its WORKDIR): a container's or a pod's launch folder is under it
CONST_CONTAINER_ENGINE_DIR = '/opt/rocketride'

#: The refusals after which one pass over a runtime's leftovers ends: a runtime that removes nothing is asked at most
#: ten times a pass, not once for each thing it kept
CONST_LEFTOVERS_REFUSED_PER_PASS = 10

#: The leftovers held at once before no more are taken, but for those that keep a port: a runtime that never removes
#: anything must not fill the engine's memory
CONST_LEFTOVERS_HELD = 1000

#: Seconds between two sweeps of the starts nobody waits for any more, whichever engine made them
CONST_ABANDONED_SWEEP_EVERY = 300.0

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
    # The task runs published custom nodes: a container runtime gives it their limits (docker.TASK_DEFAULTS)
    custom_nodes: bool = False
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
    # Told by hand_over(); a start cut short after it may have left work done
    on_hand_over: Optional[Callable[[], None]] = field(default=None, repr=False, compare=False)

    def hand_over(self) -> None:
        """
        Say that the task is about to get what it needs to work: every runtime calls this as it starts it.

        Called before the step that does it, since a stop can cut that step short with the task already at work.
        A task that is due a launch line works only once it has the line, which goes out as the start returns: for
        one, nothing is said.
        """
        if self.on_hand_over is not None and self.launch_line is None:
            self.on_hand_over()


#: Where a box's host listens, its one writable folder, and its command line under the image's entrypoint (tini)
CONST_BOX_PORT = 9000
CONST_BOX_SCRATCH = '/scratch'
CONST_BOX_COMMAND = ('python', '/w/nodehost.py')

#: A box's id, which is also its container's or its Job's name
BOX_ID = re.compile(r'rr-box-[0-9a-f]{12}')


@dataclass
class BoxSpec:
    """
    One box: a container that holds the light Python host, for one custom node or for the build of one.

    A box is started empty and the same for everyone: its memory, disk and image are the operator's settings
    (``docker.box_settings``), and nothing of a caller or a node is in its container's or its Job's description.
    """

    # 'rr-box-<12 hex>'
    box_id: str
    # The one line the host reads on its stdin: its own key and the certificate of the one side that may dial it.
    # It goes there and nowhere else; never logged
    link: bytes = field(repr=False)
    # 'node', or 'build' for the box that packs a node as it is published
    kind: str = 'node'
    # As LaunchSpec.scrub: masks what the box, or the runtime's CLI, wrote while it started
    scrub: Callable[[str], str] = field(default=as_written, repr=False, compare=False)

    def __post_init__(self) -> None:
        """
        Refuse what no runtime could start.

        Raises:
            ValueError: The id is no box's, the kind is unknown, or the link is not one line.
        """
        if not BOX_ID.fullmatch(self.box_id):
            raise ValueError(f'{self.box_id!r} is no box id (rr-box-<12 hex>)')
        if self.kind not in ('node', 'build'):
            raise ValueError(f'A box is of kind node or build, not {self.kind!r}')
        if self.link.count(b'\n') != 1 or not self.link.endswith(b'\n'):
            raise ValueError('The link of a box must be one line')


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


# Seconds the pipes of a killed command are read for
CONST_DRAIN_TIMEOUT = 0.5


async def drain_killed(process: asyncio.subprocess.Process) -> None:
    """
    Read a killed command's pipes to their end, so that it is reaped, but not for long.

    A helper the command started (a credential plugin, ``ssh``) can outlive it with the pipes open:
    waiting for that one would undo the bound the command was killed at. This side of them is closed then.

    Args:
        process: The killed command.
    """
    try:
        await asyncio.wait_for(process.communicate(), CONST_DRAIN_TIMEOUT)
    except asyncio.TimeoutError:
        # asyncio closes a pipe only once it was read to its end, and has no public call for it
        transport = getattr(process, '_transport', None)
        if transport is not None:
            transport.close()


class OutputTooLong(Exception):
    """A command printed more than its caller takes."""


async def communicate_within(
    process: asyncio.subprocess.Process, limit: int, stdin: Optional[bytes] = None
) -> Tuple[bytes, bytes]:
    """
    ``process.communicate()`` for a command whose output someone else can grow: it never holds more than the limit.

    Past the limit the command is killed, and the rest of its output is read and dropped. Its stdin stays open
    until it ends, unlike ``communicate``'s: a server it carries a request to may take the end of the input for
    a caller that left.

    Args:
        process: The command, with its stdout and stderr piped.
        limit: The bytes taken of each.
        stdin: What to feed it, if any: less than a pipe holds, as nobody reads its output meanwhile.

    Returns:
        Its stdout and stderr.

    Raises:
        OutputTooLong: If either is longer.
    """
    over = False

    async def read(stream: asyncio.StreamReader) -> bytes:
        """One stream to its end, at most ``limit`` bytes of it kept."""
        nonlocal over
        kept = bytearray()
        while chunk := await stream.read(limit):
            if not over:
                kept += chunk
            if len(kept) > limit:
                over = True
                kept.clear()
                if process.returncode is None:
                    try:
                        process.kill()
                    except ProcessLookupError:
                        pass
        return bytes(kept)

    if stdin is not None:
        process.stdin.write(stdin)
    stdout, stderr = await asyncio.gather(read(process.stdout), read(process.stderr))
    await process.wait()
    if over:
        raise OutputTooLong(f'more than {limit} bytes of output')
    return stdout, stderr


class Leftovers:
    """
    What a runtime made for a task and could not remove: held by its name, its removal tried again until it is gone.

    The run it was made for is over, so nothing else asks for it again before the engine's next start, whose sweep
    looks under that engine's own instance id only. ``TaskServer``'s cleanup loop asks for a pass once a minute
    (``Launcher.cleanup_leftovers``). A pass also runs the runtime's sweep of abandoned starts, when it is due. All
    is held in memory: an engine that ends lets go of it.
    """

    def __init__(self) -> None:
        """Hold nothing yet."""
        # By name: what removes it, and what follows once it is gone
        self._held: Dict[str, Tuple[Callable[[], Awaitable[Any]], Optional[Callable[[], None]]]] = {}
        # By name: who else is told once it is gone (follow)
        self._followers: Dict[str, List[Callable[[], None]]] = {}
        # The pass that runs, or the last one (a reference keeps it alive)
        self._pass: Optional[asyncio.Task] = None
        # When the next sweep of abandoned starts is due, by the loop's clock; None before the first
        self._sweep_due: Optional[float] = None
        # The last sweep failed, and the log has said so
        self._sweep_failed = False

    def hold(
        self,
        name: str,
        remove: Callable[[], Awaitable[Any]],
        why: BaseException,
        gone: Optional[Callable[[], None]] = None,
    ) -> None:
        """
        Take over a thing whose removal failed; one already held stays as it is.

        Args:
            name: What it is called, for the log too.
            remove: Removes it: returns once it is gone or the cluster took the delete, raises when it may stay.
            why: What its removal failed with.
            gone: Called once when it is gone; only for one that keeps a port taken.
        """
        if name in self._held:
            return
        reason = str(why) or type(why).__name__
        if isinstance(why, asyncio.CancelledError):
            reason = 'its removal was cut short'
        # One that keeps a port is held all the same, or the port never comes back; there are no more of them than ports
        if gone is None and len(self._held) >= CONST_LEFTOVERS_HELD:
            warning(
                f'{name} was not removed ({reason}); it may still run, and the engine does not try again: '
                f'{len(self._held)} others wait for that already'
            )
            return
        self._held[name] = (remove, gone)
        warning(
            f'{name} was not removed ({reason}); it may still run, and the engine keeps trying, about once a minute'
        )

    def names(self) -> List[str]:
        """What is held now, by name."""
        return list(self._held)

    def follow(self, name: str, then: Callable[[], None]) -> bool:
        """
        Have ``then`` called once a thing that is held is gone.

        Args:
            name: What it is held as.
            then: Called once, by the pass that removes it.

        Returns:
            False when nothing is held under ``name``: it is gone, or was never taken over, and ``then`` is not kept.
        """
        if name not in self._held:
            return False
        self._followers.setdefault(name, []).append(then)
        return True

    def look(self, sweep: Optional[Callable[[], Awaitable[None]]] = None) -> None:
        """
        Start a pass in the background, unless there is nothing to do or the last pass still runs.

        Args:
            sweep: Removes the starts nobody waits for any more; run after what is held, once every
                ``CONST_ABANDONED_SWEEP_EVERY`` seconds. None: the runtime is not ready for it.
        """
        if self._pass is not None and not self._pass.done():
            return
        now = asyncio.get_running_loop().time()
        if sweep is not None and (self._sweep_due is None or now >= self._sweep_due):
            self._sweep_due = now + CONST_ABANDONED_SWEEP_EVERY
        else:
            sweep = None
        if self._held or sweep is not None:
            self._pass = asyncio.ensure_future(self._run(sweep))

    async def _run(self, sweep: Optional[Callable[[], Awaitable[None]]]) -> None:
        """One pass: what is held, then the sweep if one is due; of sweeps that fail in a row the first is a warning."""
        await self._try_again()
        if sweep is None:
            return
        try:
            await sweep()
        except Exception as e:
            said = f'The sweep of abandoned task starts failed, and the engine keeps trying: {e}'
            if self._sweep_failed:
                debug(said)
            else:
                warning(said)
            self._sweep_failed = True
        else:
            self._sweep_failed = False

    async def _try_again(self) -> None:
        """Try to remove everything held, those not reached by the last pass first."""
        refused = 0
        for name, held in list(self._held.items()):
            remove, gone = held
            try:
                await remove()
            except Exception as e:
                debug(f'{name} is still not removed: {e}')
                # Behind the others: a pass that ends early leaves them to the next one
                self._held[name] = self._held.pop(name)
                refused += 1
                if refused == CONST_LEFTOVERS_REFUSED_PER_PASS:
                    return
                continue
            del self._held[name]
            debug(f'{name} is gone')
            for then in (gone, *self._followers.pop(name, ())):
                if then is None:
                    continue
                try:
                    then()
                except Exception as e:  # the pass goes on to what else is held
                    debug(f'{name} is gone, and what followed it failed: {e}')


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

    def when_removed(self, then: Callable[[], None]) -> None:
        """
        Have ``then`` called once nothing the launch made can still run. Asked after ``cleanup``.

        A runtime whose ``cleanup`` leaves nothing behind calls it at once. One that hands what it could not
        remove to its leftovers calls it when their removal has succeeded, which may be never.

        Args:
            then: Called once.
        """
        then()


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

    # What the runtime could not remove; a runtime that leaves nothing behind has none
    _leftovers: Optional[Leftovers] = None

    @property
    def leftovers(self) -> List[str]:
        """The containers or Jobs that may still run although their task ended: the runtime goes on removing them."""
        return self._leftovers.names() if self._leftovers is not None else []

    async def prepare(self) -> None:
        """One-time work before the first task; ``TaskServer`` runs it at start."""

    def cleanup_leftovers(self) -> None:
        """
        Remove what an earlier removal could not; ``TaskServer`` asks once a minute, and does not wait.

        A runtime that leaves nothing behind has nothing to do.
        """

    async def remove_all(self) -> None:
        """Remove every task this engine instance started, as its server stops."""

    @property
    @abc.abstractmethod
    def task_data_path(self) -> str:
        """The engine's data directory as the task sees it (``paths.base`` in the task file)."""

    @abc.abstractmethod
    async def start(self, spec: LaunchSpec) -> Launch:
        """
        Start a task; on any failure release what was taken and raise.

        A runtime calls ``spec.hand_over()`` right before the step after which the task can work: without it, a
        start cut short later tells the caller that nothing ran.
        """

    async def start_box(self, spec: BoxSpec) -> Launch:
        """
        Start a box and give its host the link; on any failure release what was taken and raise.

        It returns once the box runs, which is before its host listens: whoever dials ``address`` tries again
        until the host answers. The box is labelled as a task is, so the sweep at the next start removes one
        whose server went away.

        Args:
            spec: Which box.

        Returns:
            The running box. ``address`` is where to dial its host, and stdout and stderr are the host's own.

        Raises:
            RuntimeError: This runtime cannot start a box, or the start failed.
        """
        raise RuntimeError(f'The {self.name or type(self).__name__} runtime cannot start a container for a custom node')
