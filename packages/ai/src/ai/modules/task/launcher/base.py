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
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from hosting import (
    HOSTED_FLAG,
    MEDIA_FFMPEG_FLAG,
    MEDIA_FFMPEG_TIMEOUT_FLAG,
    MODEL_SERVER_FLAG,
    OAUTH_BROKER_FLAG,
    SHARED_HOST_FLAG,
)

# Task subprocesses of a hosted engine get these flags on their command line
# (see the hosting module): --hosted always, --shared-host when the task shares
# the engine's host. Pipeline-supplied args can add flags but not remove these,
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

#: Every option ``task_argv`` sets for a task, by name (no ``=``), but ``--hosted``, ``--shared-host`` and
#: ``--modelserver``: a pipeline's own copy of one never reaches the task (task_engine
#: ``CONST_OPERATOR_ONLY_ARGS``). The two hosting flags only make a task stricter, and ``--modelserver`` is the
#: pipeline's on a self-hosted engine that names none (task_engine ``CONST_SHARED_ENGINE_ONLY_ARGS``).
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
    )
)


@dataclass
class LaunchSpec:
    """Everything a runtime needs to start one task; the runtime decides how."""

    # The task's id, for names and labels
    task_id: str
    # The resolved task file; secrets are in it, so it is never logged
    task_file: bytes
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
    # The task shares the engine's host: it gets --shared-host
    shared_host: bool = False
    # Attach the VS Code debugger to the task (subprocess runtime only)
    debug_attach: bool = False


def task_argv(
    spec: LaunchSpec, script: str, task_file: str, port: int, host: str, modelserver: Optional[str]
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
    # The server's settings for its tasks, each only when the operator set it
    for flag, value in (
        (OAUTH_BROKER_FLAG, spec.oauth_broker),
        (MEDIA_FFMPEG_FLAG, spec.media_ffmpeg),
        (MEDIA_FFMPEG_TIMEOUT_FLAG, spec.media_ffmpeg_timeout),
    ):
        if value:
            args.append(f'{flag}{value}')
    args.extend(spec.args)
    return args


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

    @property
    @abc.abstractmethod
    def task_data_path(self) -> str:
        """The engine's data directory as the task sees it (``paths.base`` in the task file)."""

    @abc.abstractmethod
    async def start(self, spec: LaunchSpec) -> Launch:
        """Start a task; on any failure release what was taken and raise."""
