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
The key service: runs the k8s runtime's kubectl, and keeps the cluster's credentials in one container.

For an engine that runs some tasks beside itself and others as Kubernetes Jobs.
It is a second container of the engine's own pod, from the same image, and only
it mounts the credentials::

    ./engine -m ai.modules.task.launcher.key_service

Both containers get ``RR_K8S_KEY_URL`` (``ws://127.0.0.1:<port>``), the same
``RR_K8S_KEY_TOKEN`` and the same ``RR_K8S_*`` settings. In the engine,
``KeyCli`` takes the place of ``KubectlCli`` and the launcher does not notice.

One WebSocket carries one command. The password is never sent: each side proves
that it knows it, and the engine sends no input before the service has. Then
the engine sends ``{"eof"}`` or binary input, and gets ``{"took"}`` per message
of input, binary output led by its file descriptor, and last ``{"exit"}``. A
connection that ends ends its kubectl, and with it the engine's death ends them
all.

Only the commands the launcher sends are run, only on this engine instance's
Jobs and pods, and a Job only as the launcher writes one from these settings.
The sweep of abandoned starts therefore reaches this instance's Pending pods
alone: what another instance left is not the service's to delete.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import json
import os
import re
import secrets
import signal
from types import SimpleNamespace
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set, Tuple
from urllib.parse import urlsplit

from websockets.asyncio.client import connect
from websockets.asyncio.server import ServerConnection, serve
from websockets.exceptions import ConnectionClosed, WebSocketException

from .base import LaunchSpec, drain_killed
from .docker import LABEL_EAS
from .k8s import (
    ANNOTATION_TASK,
    CGROUP_CPU_FILES,
    CONST_ABANDONED_PER_DELETE,
    CGROUP_SELF,
    CONST_BOX_NAMESPACE_ENV,
    CONST_CONTAINER_NAME,
    CONST_KEY_URL_ENV,
    CONST_TERMINATE_GRACE,
    END_REASON_PATH,
    EXIT_CODE_PATH,
    LABEL_BOX,
    K8sError,
    K8sLauncher,
    KubectlCli,
    cgroup_cat_command,
    k8s_config,
    kubectl_env,
    pending_pods_command,
)

# The password both sides know
CONST_KEY_TOKEN_ENV = 'RR_K8S_KEY_TOKEN'
# The shortest password taken
CONST_KEY_TOKEN_MIN = 32

# The most one message carries of a command's input or output
CONST_CHUNK = 64 * 1024
# Messages of input on their way at once: below the 16 a connection queues, or it stops reading and misses its end
CONST_IN_FLIGHT = 8
# The largest Job taken: one is some 3 KB
CONST_MANIFEST_LIMIT = 1024 * 1024
# Seconds a new connection may take to prove itself
CONST_HELLO_TIMEOUT = 10.0
# The largest message before it has: a request is a few hundred bytes
CONST_HELLO_LIMIT = 8 * 1024
# Connections at once, one per command
CONST_MAX_CONNECTIONS = 64

# Loopback on both sides: a peer that goes is seen by its closed socket, and a reader that waits is no dead peer
CONNECTION: Dict[str, Any] = {
    'compression': None,
    'ping_interval': None,
    'close_timeout': 1,
    'max_size': 2 * CONST_CHUNK,
}

# The commands that name one Job or pod (None is the name)
_REMOVE = ['--ignore-not-found', '--wait=false']
NAMED_COMMANDS: List[List[Optional[str]]] = [
    ['delete', 'job', None, *_REMOVE],
    ['delete', 'job', None, *_REMOVE, '-o', 'name'],
    ['delete', 'pod', None, f'--grace-period={CONST_TERMINATE_GRACE}', *_REMOVE],
    ['delete', 'pod', None, '--grace-period=0', '--force', *_REMOVE],
    ['get', 'pod', None, '-o', f'jsonpath={{{EXIT_CODE_PATH}}}|{{{END_REASON_PATH}}}'],
    ['attach', '-i', '-q', '-c', CONST_CONTAINER_NAME, None],
    # The files a container's CPU total is read from, and no other
    *(cgroup_cat_command(None, path) for path in (*CGROUP_CPU_FILES, CGROUP_SELF)),
]
# A Job's name (job_name) or that of its pod
JOB_NAME = re.compile(r'rr-[a-z0-9-]{1,80}')
LABEL_PATH = '{.metadata.labels.' + LABEL_EAS.replace('.', r'\.') + '}'


def key_settings(environ: Mapping[str, str]) -> Tuple[str, int, bytes]:
    """
    Where the key service listens, and the password.

    Args:
        environ: The environment of the engine or of the service.

    Returns:
        ``(url, port, password)``.

    Raises:
        ValueError: If the address is not this machine's loopback one, or the password is missing or short.
    """
    url = environ.get(CONST_KEY_URL_ENV, '').strip()
    parts = urlsplit(url)
    if parts.scheme != 'ws' or parts.hostname != '127.0.0.1' or not parts.port:
        raise ValueError(f'{CONST_KEY_URL_ENV} must be ws://127.0.0.1:<port>')
    token = environ.get(CONST_KEY_TOKEN_ENV, '').strip()
    if len(token) < CONST_KEY_TOKEN_MIN:
        raise ValueError(f'{CONST_KEY_TOKEN_ENV} must hold a password of at least {CONST_KEY_TOKEN_MIN} characters')
    return url, parts.port, token.encode()


def _proof(token: bytes, side: str, nonce: str, request: str) -> str:
    """
    What only a side that knows the password can say about this request on this connection.

    Args:
        token: The password.
        side: Who says it, so one side's proof is not the other's.
        nonce: The service's random value for this connection.
        request: The request, with the engine's random value in it.

    Returns:
        The proof, in hex.
    """
    return hmac.new(token, json.dumps([side, nonce, request]).encode(), hashlib.sha256).hexdigest()


# ---------------------------------------------------------------------------
# The engine's side
# ---------------------------------------------------------------------------

# The tasks behind the running commands: the event loop itself keeps no hold of them
_tasks: set = set()


class _Pipe(asyncio.Transport):
    """One stream of a command, as asyncio's stream reader and writer use it."""

    def __init__(self, command: '_KeyCommand', fd: int) -> None:
        """
        Belong to a command.

        Args:
            command: The command.
            fd: 0 for its input, 1 or 2 for an output.
        """
        super().__init__()
        self._command = command
        self._fd = fd
        self._closed = False

    def write(self, data: bytes) -> None:
        """Send input."""
        if not self._closed:
            self._command.write(bytes(data))

    def close(self) -> None:
        """End the input, after what was written; an output ends with the command."""
        if not self._closed and self._fd == 0:
            self._command.write_eof()
        self._closed = True

    def is_closing(self) -> bool:
        """Whether it was closed here."""
        return self._closed

    def pause_reading(self) -> None:
        """Take no more output: the reader's buffer is full."""
        self._command.readable.clear()

    def resume_reading(self) -> None:
        """Take output again."""
        self._command.readable.set()


class _KeyCommand(asyncio.SubprocessTransport):
    """A kubectl the key service runs, behind asyncio's own ``Process`` as a child process is."""

    def __init__(self, connection: Any, protocol: Any, fds: Sequence[int]) -> None:
        """
        Carry a command that has just started.

        Args:
            connection: Its connection.
            protocol: The ``SubprocessStreamProtocol`` that holds its streams.
            fds: Which of its streams are carried.
        """
        super().__init__()
        self._connection = connection
        self._protocol = protocol
        self._pipes = {fd: _Pipe(self, fd) for fd in fds}
        self._exited = asyncio.get_running_loop().create_future()
        self._input: asyncio.Queue = asyncio.Queue()
        self._in_flight = asyncio.Semaphore(CONST_IN_FLIGHT)
        # Messages of input kubectl has not taken yet
        self._untaken = 0
        self._writing_paused = False
        self.readable = asyncio.Event()
        self.readable.set()
        protocol.connection_made(self)
        self._running = [self._background(self._receive()), self._background(self._send())]

    @staticmethod
    def _background(work: Any) -> asyncio.Task:
        """Run a coroutine to its end on its own."""
        task = asyncio.create_task(work)
        _tasks.add(task)
        task.add_done_callback(_tasks.discard)
        return task

    def get_pid(self) -> Optional[int]:
        """No process of this machine to signal."""
        return None

    def get_returncode(self) -> Optional[int]:
        """The exit code, or None while it runs."""
        return self._exited.result() if self._exited.done() else None

    def get_pipe_transport(self, fd: int) -> Optional[_Pipe]:
        """One of its streams, or None."""
        return self._pipes.get(fd)

    async def _wait(self) -> int:
        """Wait for its end, as ``Process.wait`` asks for it."""
        return await asyncio.shield(self._exited)

    def kill(self) -> None:
        """End it: the service kills the kubectl whose connection ends."""
        self._end(-9)

    def terminate(self) -> None:
        """As ``kill``: kubectl has nothing to finish."""
        self.kill()

    def send_signal(self, _signal: int) -> None:
        """As ``kill``."""
        self.kill()

    def close(self) -> None:
        """Nothing is left to release once it ended."""

    def write(self, data: bytes) -> None:
        """Queue input, and hold the writer's ``drain`` back while kubectl has not taken it."""
        for at in range(0, len(data), CONST_CHUNK):
            self._untaken += 1
            self._input.put_nowait(data[at : at + CONST_CHUNK])
        if self._untaken > 1 and not self._writing_paused:
            self._writing_paused = True
            self._protocol.pause_writing()

    def write_eof(self) -> None:
        """Queue the end of the input."""
        self._input.put_nowait(None)

    async def _send(self) -> None:
        """Send the queued input up to its end."""
        try:
            while (chunk := await self._input.get()) is not None:
                await self._in_flight.acquire()
                await self._connection.send(chunk)
            await self._connection.send('{"eof": true}')
        except ConnectionClosed:
            # The receiver ends the command
            return
        self._protocol.pipe_connection_lost(0, None)
        del self._pipes[0]

    def _took(self) -> None:
        """One message of input reached kubectl."""
        self._in_flight.release()
        self._untaken -= 1
        if self._writing_paused and self._untaken <= 1:
            self._writing_paused = False
            self._protocol.resume_writing()

    async def _receive(self) -> None:
        """Hand on the output until the exit code comes, or the connection ends without one."""
        code: Optional[int] = None
        try:
            async for message in self._connection:
                if isinstance(message, bytes):
                    self._protocol.pipe_data_received(message[0], message[1:])
                    await self.readable.wait()
                    continue
                said = json.loads(message)
                if 'exit' in said:
                    code = int(said['exit'])
                    break
                self._took()
        except (ConnectionClosed, ValueError, KeyError, TypeError, IndexError):
            pass
        finally:
            if code is None and not self._exited.done():
                self._protocol.pipe_data_received(max(self._pipes), b'the key service ended the connection\n')
            self._end(255 if code is None else code)

    def _end(self, code: int) -> None:
        """
        Show the command's end to whoever waits for it or reads it.

        Args:
            code: Its exit code; the first one stays.
        """
        if self._exited.done():
            return
        self._exited.set_result(code)
        self.readable.set()
        if 0 in self._pipes:
            self._protocol.pipe_connection_lost(0, BrokenPipeError() if self._untaken else None)
        for fd in sorted(self._pipes.keys() - {0}):
            self._protocol.pipe_connection_lost(fd, None)
        self._protocol.process_exited()
        for task in self._running:
            if task is not asyncio.current_task():
                task.cancel()
        # On its own: a kill does not wait, and may come before the receiver ever ran
        self._background(self._connection.close())


class KeyCli(KubectlCli):
    """The kubectl CLI of an engine that does not hold the cluster's key: every command goes to the key service."""

    # The service runs commands about this engine instance's Jobs and pods, and no other's
    own_only = True

    def __init__(self, environ: Mapping[str, str]) -> None:
        """
        Remember where the service is. The cluster and the namespace are the service's to choose.

        Args:
            environ: The engine's environment.

        Raises:
            ValueError: If the address or the password cannot be used.
        """
        super().__init__()
        self._url, _, self._token = key_settings(environ)

    def in_namespace(self, namespace: str) -> KubectlCli:
        """
        Refused: the service serves the one namespace it is set up for.

        Raises:
            K8sError: Always.
        """
        raise K8sError(f'The key service serves one namespace: unset {CONST_BOX_NAMESPACE_ENV}, or set it to that one')

    async def start(self, args: Sequence[str], **stdio: Any) -> asyncio.subprocess.Process:
        """
        Start one command at the service.

        Args:
            args: The command and its arguments.
            stdio: As ``KubectlCli.start`` takes them.

        Returns:
            The running process; it has no pid.

        Raises:
            OSError: If the service cannot be reached, or refuses. The command did not start.
        """
        fds = [1] if stdio.get('stderr') == asyncio.subprocess.STDOUT else [1, 2]
        if stdio.get('stdin') == asyncio.subprocess.PIPE:
            fds.insert(0, 0)
        request = json.dumps({'args': list(args), 'fds': fds, 'nonce': secrets.token_hex(32)})
        connection = None
        try:
            # Never through a proxy the environment names
            connection = await connect(self._url, proxy=None, **CONNECTION)
            async with asyncio.timeout(CONST_HELLO_TIMEOUT):
                nonce = str(await connection.recv())
                proof = _proof(self._token, 'engine', nonce, request)
                await connection.send(json.dumps({'request': request, 'proof': proof}))
                answer = json.loads(await connection.recv())
            if 'refused' in answer:
                raise PermissionError(f'the key service refused: {answer["refused"]}')
            if not hmac.compare_digest(str(answer['proof']), _proof(self._token, 'service', nonce, request)):
                raise PermissionError('what listens at the address of the key service does not know its password')
        except BaseException as e:
            if connection is not None:
                await connection.close()
            if isinstance(e, (WebSocketException, ValueError, KeyError, TypeError, TimeoutError)):
                raise ConnectionError(f'the key service cannot be used: {e or type(e).__name__}') from e
            raise
        loop = asyncio.get_running_loop()
        protocol = asyncio.subprocess.SubprocessStreamProtocol(limit=stdio.get('limit', 2**16), loop=loop)
        return asyncio.subprocess.Process(_KeyCommand(connection, protocol, fds), protocol, loop)


# ---------------------------------------------------------------------------
# The service's side
# ---------------------------------------------------------------------------


class _CountedConnection(ServerConnection):
    """A connection to the service, dropped unread when there are ``CONST_MAX_CONNECTIONS`` already."""

    # Those of this process, which runs one service
    open: Set['_CountedConnection'] = set()

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        """Take the connection, or drop it."""
        if len(self.open) >= CONST_MAX_CONNECTIONS:
            transport.abort()
            return
        self.open.add(self)
        super().connection_made(transport)

    def connection_lost(self, exc: Optional[Exception]) -> None:
        """Give its place back."""
        if self in self.open:
            self.open.discard(self)
            super().connection_lost(exc)


class KeyService:
    """Runs the launcher's kubectl commands for the one engine that knows the password."""

    def __init__(self, environ: Mapping[str, str], cli: Optional[KubectlCli] = None) -> None:
        """
        Settle what may be run.

        Args:
            environ: The service's environment, with the engine's ``RR_K8S_*`` settings.
            cli: The kubectl CLI; tests pass one that starts something else.

        Raises:
            ValueError: If a setting cannot be used: without a password there is no service.
        """
        _, self.port, self._token = key_settings(environ)
        config = k8s_config({}, environ)
        self._cli = cli or KubectlCli(
            context=config['context'], namespace=config['namespace'], env=kubectl_env(environ)
        )
        # Never prepared nor started: it says which commands this instance's launcher sends, and how it writes a Job
        self._launcher = K8sLauncher(SimpleNamespace(_config={}), config=config, cli=self._cli, environ=environ)
        selector = self._launcher._selector
        self._commands = [
            ['create', '-f', '-'],
            ['delete', 'jobs', '-l', selector, *_REMOVE],
            ['get', 'jobs', '-l', selector, '-o', 'name'],
            ['get', 'pods', '-l', selector, '-o', 'jsonpath={.items[*].metadata.name}'],
            ['get', '--raw', self._launcher.pod_metrics._path],
            self._launcher._watcher.watch_args(),
            # The sweep of abandoned starts: this instance's Pending pods, as the launcher lists them
            pending_pods_command(selector),
        ]
        # The names of those pods: the sweep deletes none but them
        self._pending_names = pending_pods_command(selector, 'jsonpath={.items[*].metadata.name}')

    async def run(self) -> None:
        """Listen on loopback until SIGTERM."""
        stopped = asyncio.Event()
        asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, stopped.set)
        async with self.listen():
            print(f'[k8s] the key service listens on 127.0.0.1:{self.port}', flush=True)
            await stopped.wait()

    def listen(self) -> serve:
        """The listening server, as a context manager; what a caller may send before its proof is bounded."""
        limits = {**CONNECTION, 'max_size': CONST_HELLO_LIMIT, 'create_connection': _CountedConnection}
        return serve(self.handle, '127.0.0.1', self.port, **limits)

    async def handle(self, connection: ServerConnection) -> None:
        """
        Serve one connection: one command.

        Args:
            connection: The connection.
        """
        try:
            nonce = secrets.token_hex(32)
            await connection.send(nonce)
            try:
                async with asyncio.timeout(CONST_HELLO_TIMEOUT):
                    hello = json.loads(await connection.recv())
                request = str(hello['request'])
                known = hmac.compare_digest(
                    str(hello['proof']).encode(), _proof(self._token, 'engine', nonce, request).encode()
                )
            except (ValueError, KeyError, TypeError, TimeoutError):
                known = False
            if not known:
                await self._refuse(connection, 'wrong password')
                return
            connection.protocol.max_message_size = CONNECTION['max_size']
            command = json.loads(request)
            # A command is its arguments and the streams to carry: anything else is refused as an unknown command is
            if not (
                isinstance(command, dict)
                and isinstance(command.get('args'), list)
                and all(isinstance(arg, str) for arg in command['args'])
                and isinstance(command.get('fds'), list)
                and all(type(fd) is int for fd in command['fds'])
            ):
                await self._refuse(connection, 'not a command of the launcher')
                return
            args, fds = command['args'], command['fds']
            refusal = await self._refusal(args)
            if refusal:
                await self._refuse(connection, refusal)
                return
            await connection.send(json.dumps({'proof': _proof(self._token, 'service', nonce, request)}))
            job = await self._job(connection) if args[0] == 'create' else None
            await self._relay(connection, args, fds, job)
        except ConnectionClosed:
            pass
        except (OSError, ValueError) as e:
            # No kubectl, or a Job this service does not make: its command's end, with the reason on stderr
            print(f'[k8s] the key service could not run a command: {e}', flush=True)
            with contextlib.suppress(ConnectionClosed):
                await connection.send(b'\x02' + f'key service: {e}\n'.encode())
                await connection.send('{"exit": 1}')

    async def _refuse(self, connection: ServerConnection, reason: str) -> None:
        """
        Say in the answer and in the log that a command is not run.

        Args:
            connection: The connection.
            reason: Why.
        """
        print(f'[k8s] the key service refused a command: {reason}', flush=True)
        await connection.send(json.dumps({'refused': reason}))

    async def _refusal(self, args: Sequence[str]) -> Optional[str]:
        """
        Why a command is not run.

        Args:
            args: The command and its arguments.

        Returns:
            The reason, or None for a command the launcher sends about its own Jobs.
        """
        if args in self._commands:
            return None
        # The sweep of abandoned starts deletes several pods at once: each a Pending pod of this instance, as the
        # cluster says now, and not one more than the launcher names in one command
        names = args[2 : -len(_REMOVE)]
        if (
            args[:2] == ['delete', 'pod']
            and args[-len(_REMOVE) :] == _REMOVE
            and 0 < len(names) <= CONST_ABANDONED_PER_DELETE
            and all(JOB_NAME.fullmatch(name) for name in names)
        ):
            try:
                look = await self._cli.run(self._pending_names, check=False)
            except K8sError as e:
                return f'cannot look at the pending pods: {e}'
            if look.returncode != 0:
                return f'cannot look at the pending pods: {look.stderr.strip()}'
            others = sorted(set(names) - set(look.stdout.split()))
            return f'pod {others[0]} is not a pending pod of this engine' if others else None
        # The sweep names a Job as `get jobs -o name` prints it
        if args[:1] == ['delete'] and len(args) > 1 and args[1].startswith('job.batch/'):
            args = ['delete', 'job', args[1].removeprefix('job.batch/'), *args[2:]]
        for shape in NAMED_COMMANDS:
            name = args[shape.index(None)] if len(args) == len(shape) else ''
            if [name if part is None else part for part in shape] == args and JOB_NAME.fullmatch(name):
                kind = 'job' if 'job' in shape else 'pod'
                look = await self._cli.run(['get', kind, name, '-o', f'jsonpath={LABEL_PATH}'], check=False)
                if look.returncode != 0:
                    # One that is gone is refused by the cluster itself, in the words the launcher looks for
                    return None if '(NotFound)' in look.stderr else f'cannot look at {name}: {look.stderr.strip()}'
                if f'{LABEL_EAS}={look.stdout.strip()}' == self._launcher._selector:
                    return None
                return f'{kind} {name} is not one of this engine'
        return f'not a command of the launcher: {" ".join(map(str, args[:2]))[:100]}'

    async def _job(self, connection: ServerConnection) -> bytes:
        """
        Read the Job of a ``create``, and check it.

        It is written again from this service's own settings, and must come out the same: so only its name, its
        task's id, the size of the start stream and the engine's arguments are the caller's. No volume, host
        access, account, other image, user, machine or limit gets through. Of a box's Job only the id and the kind
        are the caller's (``K8sLauncher.box_manifest``).

        Args:
            connection: The connection.

        Returns:
            The Job as this service wrote it.

        Raises:
            ValueError: If it is another one.
        """
        received, settings = bytearray(), 'RR_K8S_*'
        async for message in connection:
            if isinstance(message, str):
                break
            received += message
            if len(received) > CONST_MANIFEST_LIMIT:
                raise ValueError('the Job is too large')
            await connection.send('{"took": true}')
        try:
            given = json.loads(received)
            name = given['metadata']['name']
            box = given['metadata']['labels'].get(LABEL_BOX)
            if box is not None:
                settings = 'RR_K8S_* and RR_NODE_BOX_*'
                jobs = [self._launcher.box_manifest(name, box)] if box in ('node', 'build') else []
            else:
                task_id = given['metadata']['annotations'][ANNOTATION_TASK]
                args = given['spec']['template']['spec']['containers'][0]['args']
                # sh -c <script> rr-task <size> <timeout> <engine argv>; every $ in it is doubled for Kubernetes
                size, task_args = int(args[4]), [arg.replace('$$', '$') for arg in args[6:]]
                # With the limits of a task that runs custom nodes, or of one that runs none
                specs = [
                    LaunchSpec(task_id=task_id, task_file=b'', token_sha256='', env={}, custom_nodes=custom_nodes)
                    for custom_nodes in (True, False)
                ]
                jobs = [self._launcher.manifest(spec, name, size, task_args) for spec in specs]
            same = [written for written in map(json.dumps, jobs) if json.loads(written) == given]
            if not JOB_NAME.fullmatch(name):
                same = []
        except (ValueError, KeyError, IndexError, TypeError, AttributeError, RecursionError):
            same = []
        if not same:
            raise ValueError(f'not a Job as this service makes them; both containers need the same {settings} settings')
        return same[0].encode()

    async def _relay(
        self, connection: ServerConnection, args: Sequence[str], fds: Sequence[int], job: Optional[bytes]
    ) -> None:
        """
        Run a command, and carry its streams until it ends or the connection does.

        Args:
            connection: The connection.
            args: The command and its arguments.
            fds: The streams the engine carries.
            job: The input of a ``create``, which is read already.
        """
        pipe = asyncio.subprocess.PIPE
        process = await self._cli.start(
            args,
            stdin=pipe if 0 in fds else asyncio.subprocess.DEVNULL,
            stdout=pipe,
            stderr=pipe if 2 in fds else asyncio.subprocess.STDOUT,
        )

        async def feed() -> None:
            try:
                if job is not None:
                    process.stdin.write(job)
                    process.stdin.close()
                    return
                async for message in connection:
                    if isinstance(message, str):
                        process.stdin.close()
                        return
                    process.stdin.write(message)
                    await process.stdin.drain()
                    await connection.send('{"took": true}')
            except (OSError, ConnectionClosed):
                # kubectl takes no more: its end is on its way
                pass

        async def tell(fd: int, stream: asyncio.StreamReader) -> None:
            while chunk := await stream.read(CONST_CHUNK):
                await connection.send(bytes([fd]) + chunk)

        async def follow() -> None:
            # A group: when the connection ends under one, the other stops reading too
            async with asyncio.TaskGroup() as group:
                for fd, stream in ((1, process.stdout), (2, process.stderr)):
                    if fd in fds:
                        group.create_task(tell(fd, stream))
            await connection.send(json.dumps({'exit': await process.wait()}))

        running = [asyncio.create_task(work) for work in (follow(), connection.wait_closed())]
        feeding = asyncio.create_task(feed()) if 0 in fds else None
        try:
            await asyncio.wait(running, return_when=asyncio.FIRST_COMPLETED)
        finally:
            tasks = [*running, *filter(None, [feeding])]
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            if process.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    process.kill()
            # Its pipes are read to their end, or it is never reaped; not for longer than a helper of its own holds them
            await drain_killed(process)


if __name__ == '__main__':
    asyncio.run(KeyService(os.environ).run())
