# =============================================================================
# MIT License
# Copyright (c) 2024 RocketRide Inc.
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
The egress service: the one object the server holds for its engines' tokens, and the core a doors listener runs on.

:class:`EgressService` gives the server the few calls it needs:

- :meth:`~EgressService.start` and :meth:`~EgressService.stop`, with the server;
- :meth:`~EgressService.register_engine` at each engine launch, which mints the
  engine's per-launch token, and :meth:`~EgressService.task_file_block`, the
  task file's ``egress`` section carrying it (read in the engine by
  ``ProxyEndpoints.from_task_file``);
- :meth:`~EgressService.revoke_engine` when the engine ends;
- :meth:`~EgressService.retire_door_target` when the account retires an
  owner's database, which ends the door handles open on it.

It issues engine tokens and runs a :class:`~ai.egress.core.ProxyCore` (its
own thread, loop and worker pool), the core the database doors' listener runs
on; an engine proves itself there with its token
(:class:`~ai.egress.task_identity.TaskIdentity`). Given the server's engines
(``engine_of``), it opens the doors listener (:mod:`ai.egress.doors.service`,
R7 §7.2), whose handles close when the engine's token is revoked, and the task
file's ``ports`` map names it; without them it opens no listener, the map is
empty, and an engine's first door call is refused before it opens a socket.

Only the spawn runtime is wired: docker and k8s add the address map and,
under k8s, TLS when they are.
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import secrets
import threading
from typing import Any, Callable, Dict, Mapping, Optional, Tuple

from rocketlib import warning

from .core import DEFAULT_WORKERS, ProxyCore, ProxyCoreError
from .doors import pg_gate
from .doors import service as doors_service
from .doors.service import DoorsService
from .task_identity import TaskIdentity

#: The listeners this service may open; a configured port is used as is, else the system picks one. The doors
#: listener (R7) opens only when the server names its engines.
LISTENERS: Tuple[str, ...] = ('doors',)

#: Seconds a call into the core's loop is waited for.
_CALL_WAIT = 10.0

#: Why the doors do not open when the service is started from no running loop: they decide on the server's loop.
DOORS_NEED_THE_SERVER_LOOP = "the doors decide on the server's loop: start the egress service from it"

_log = logging.getLogger(__name__)


def _engine_host(host: str) -> str:
    """
    The address an engine under spawn connects to, for a bind address.

    Engines under spawn run on this machine and the identity refuses any
    connection that is not from loopback, so the bind address must be a
    loopback or an unspecified (wildcard) one; a wildcard is reached at the
    loopback address of its family. Parsed, so every spelling of an address
    (``::0``, ``0:0::0``) is judged alike.

    Args:
        host: The configured bind address.

    Returns:
        The address the task file names.

    Raises:
        ValueError: Any other address: engines would reach it from a
            non-loopback address and every request would be refused.
    """
    if host == 'localhost':
        return host
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        raise ValueError(f'The egress service binds a loopback or wildcard address under spawn, not {host!r}') from None
    if address.is_unspecified:
        return '127.0.0.1' if address.version == 4 else '::1'
    if not address.is_loopback:
        raise ValueError(f'The egress service binds a loopback or wildcard address under spawn, not {host!r}')
    return host


def _raise_open_files() -> None:
    """
    Raise this process's soft open-file limit to its hard one, where there is one to raise (POSIX).

    Every door handle holds its own backend connection (a PostgreSQL socket or
    a SQLite file), up to :data:`~ai.egress.doors.service.MAX_BINDING_HANDLES`
    a binding, beside up to
    :data:`~ai.egress.doors.service.MAX_CONNECTIONS_PER_ENGINE` connections from
    each engine, all in the server's process: a default soft limit of 1024 would
    be met by about ten busy engines, long before the hard one. Best effort: a
    limit that cannot be raised is left as it is, and Windows has none to raise.
    """
    try:
        import resource
    except ImportError:
        return
    try:
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        # An unlimited hard limit is not a value setrlimit takes everywhere (macOS): a large finite one is
        target = hard if hard != resource.RLIM_INFINITY else max(soft, 1 << 20)
        if soft != resource.RLIM_INFINITY and soft < target:
            resource.setrlimit(resource.RLIMIT_NOFILE, (target, hard))
    except (ValueError, OSError):
        pass


class EgressService:
    """The engines' tokens, and the core their listeners run on."""

    def __init__(
        self,
        *,
        host: str = '127.0.0.1',
        ports: Optional[Mapping[str, int]] = None,
        workers: int = DEFAULT_WORKERS,
        hosted: bool = False,
        engine_of: Optional[Callable[[str], Any]] = None,
    ) -> None:
        """
        Args:
            host: The address the listeners bind. Under spawn engines connect
                from this machine, so it is a loopback or a wildcard address.
            ports: A port per listener; a listener not named gets one the system picks.
            workers: The worker pool's size, for calls that block.
            hosted: True on the hosted server: a door's PostgreSQL gate reaches
                a public database over ``verify-full`` TLS only
                (:func:`~ai.egress.doors.pg_gate.set_hosted`).
            engine_of: The ``TaskEngine`` of an engine launch's id (the id
                ``register_engine`` was given), or None once it ended; called
                on the server's loop. With it the doors listener (R7 §7.2)
                opens, its handles decided on the loop ``start`` is called
                from; without it there is none, and an engine's task file
                names no ``doors`` port.

        Raises:
            ValueError: ``host`` is neither a loopback nor a wildcard address.
        """
        # Step 1: a port named for a listener this service does not open (one the removed proxy opened, kept in
        # an older config) is ignored with a warning, never a server that does not start
        configured = dict(ports or {})
        unknown = sorted(set(configured) - set(LISTENERS))
        if unknown:
            warning(f'The egress service opens no {", ".join(unknown)} listener: those ports are ignored')
            configured = {name: port for name, port in configured.items() if name in LISTENERS}

        self._hosted = hosted
        self._host = host
        # Checked here, so a bad setting is a service that does not start (the server logs it)
        self._engine_host = _engine_host(host)
        self._configured = {name: int(configured.get(name, 0)) for name in LISTENERS}
        self._workers = workers

        # Step 2: the identity exists before the service starts, so an engine can
        # be registered whenever the server launches one
        self._tasks = TaskIdentity()

        # Step 3: what start() builds; start and stop take the lock
        self._lifecycle = threading.Lock()
        self._core: Optional[ProxyCore] = None
        self._ports: Dict[str, int] = {}
        # The doors listener (R7): its service and its idle sweep, when the server names its engines
        self._engine_of = engine_of
        self._doors: Optional[DoorsService] = None
        self._doors_sweeper: Optional[asyncio.Task] = None

    # ==== Lifecycle ===================================================================

    def start(self) -> None:
        """
        Start the service's core, and the doors listener on it when the server names its engines.

        Without ``engine_of`` it opens no listener and :attr:`ports` is empty.

        Raises:
            ProxyCoreError: Already started, the core could not start, or the
                doors were asked for from no running loop
                (:data:`DOORS_NEED_THE_SERVER_LOOP`).
        """
        with self._lifecycle:
            if self._core is not None:
                raise ProxyCoreError('The egress service is already started')
            # The operator's CA certificates (RR_OUTBOUND_CA_FILE), read and checked once, before anything
            # starts: a file the setting cannot use refuses the start (OperatorBundleError), and the
            # database doors' gate trusts this snapshot beside the system's roots
            from .trust import operator_roots, warn_retired_ca_variables

            # A CA variable the doors read before RR_OUTBOUND_CA_FILE became their only one is named here, so a
            # private CA that reached a database through it is not first heard of as a certificate failure
            warn_retired_ca_variables()
            pg_gate._ROOTS = operator_roots()
            # The loop the server starts the service from: where the doors decide on bindings and the account
            try:
                server_loop: Optional[asyncio.AbstractEventLoop] = asyncio.get_running_loop()
            except RuntimeError:
                server_loop = None
            core = self._core = ProxyCore(workers=self._workers, name='egress')
            try:
                core.start()

                # The doors listener (R7 §7.2), when the server names its engines: the token proven by the
                # engines' identity, the handles decided on the server's loop, their backends on the worker
                # pool; its idle sweep on the core's loop, and the server's end calls
                # (doors.service.end_binding / end_engine) reach it
                doors_port: Dict[str, int] = {}
                if self._engine_of is not None:
                    # The doors decide on bindings and ask the account on the server's loop: started from no loop,
                    # they would decide on the core's thread instead, so they do not open
                    if server_loop is None:
                        raise ProxyCoreError(DOORS_NEED_THE_SERVER_LOOP)
                    # Each door handle holds a backend connection in this process: the soft open-file limit
                    # is raised to the hard one before the listener opens
                    _raise_open_files()
                    doors = self._doors = DoorsService(
                        identity=self._tasks, engine_of=self._engine_of, server_loop=server_loop
                    )
                    # A door's PostgreSQL gate reaches a public database over verify-full TLS on the hosted
                    # server, whatever its DSN's sslmode (R75). Said once the doors exist, so a failure building
                    # them leaves nothing said (the gate keeps the hosted rule)
                    pg_gate.set_hosted(self._hosted)
                    bind_host = '127.0.0.1' if self._host == 'localhost' else self._host
                    doors_port['doors'] = core.add_tcp_listener(
                        'doors', doors.serve, bind_host, self._configured['doors']
                    ).port

                    async def start_doors_sweeper() -> asyncio.Task:
                        return asyncio.get_running_loop().create_task(doors.sweep_forever())

                    self._doors_sweeper = core.call(start_doors_sweeper(), _CALL_WAIT)
                    doors_service.install(doors, core.loop)
            except BaseException:
                self._shutdown()
                raise
            self._ports = doors_port

    def stop(self) -> None:
        """Stop the core. Safe to call twice, or before start."""
        with self._lifecycle:
            self._shutdown()

    def _shutdown(self) -> None:
        """Close the doors, then stop the core; the caller holds the lifecycle lock."""
        # Step 1: nothing running
        core, doors, doors_sweeper = self._core, self._doors, self._doors_sweeper
        self._core, self._ports = None, {}
        self._doors, self._doors_sweeper = None, None
        if doors is not None:
            doors_service.install(None)
            # Not said again: a gate opened after the stop takes the hosted rule (fails closed)
            pg_gate.set_hosted(None)
        if core is None:
            return

        # Step 2: the doors' sweeper, cancelled on its own loop before the loop stops
        if doors_sweeper is not None:
            core.call_soon(doors_sweeper.cancel)

        # Step 3: every door handle closed, rolling back, before the pool goes; a close that fails or runs past
        # its wait is logged (the stop goes on: the handles' connections end with the pool)
        if doors is not None:
            try:
                core.call(doors.aclose(), _CALL_WAIT)
            except Exception as error:  # noqa: BLE001 - its type is logged; the stop goes on
                _log.warning('The doors did not close every handle at the stop: %s', type(error).__name__)

        # Step 4: the core, its listeners with it
        core.stop()

    @property
    def ports(self) -> Dict[str, int]:
        """
        The bound port of each listener.

        Raises:
            ProxyCoreError: The service is not running.
        """
        if self._core is None:
            raise ProxyCoreError('The egress service is not running')
        return dict(self._ports)

    # ==== Engines =====================================================================

    def register_engine(self, engine_id: str) -> str:
        """
        Mint an engine's per-launch token; registering an engine again replaces its token.

        Only the token's digest is kept. The token itself goes into the
        engine's task file (:meth:`task_file_block`) and nowhere else.

        Args:
            engine_id: The engine's id.

        Returns:
            The token.
        """
        token = secrets.token_urlsafe(32)
        self._tasks.register(engine_id, token)
        return token

    def revoke_engine(self, engine_id: str) -> None:
        """
        Refuse an engine's token from now on, and close its door handles.

        Args:
            engine_id: The engine's id.
        """
        # The token first, so no new doors connection is proven by it; then a revoked engine's door handles close,
        # rolling back, and its doors connections drop, on the core's loop (R7)
        self._tasks.revoke(engine_id)
        core, doors = self._core, self._doors
        if core is not None and doors is not None:
            try:
                core.call_soon(doors.end_engine_now, engine_id)
            except (ProxyCoreError, RuntimeError):
                # The core's loop has stopped: its handles ended with it
                pass

    def retire_door_target(self, target_key: str) -> bool:
        """
        A database was retired (its team deleted, its user gone from the organization): the doors let go of it.

        Its cached DSN is dropped at once, so its next open asks the
        provisioner and is refused as retired; every door handle open on it
        closes, rolling back, on the core's loop (``end_target_now``, posted
        and not waited for). Safe from any thread: the server's loop (the
        account's retirement) and the server bus's thread alike.

        Args:
            target_key: The retired database's key (``targets.provisioner_key``).

        Returns:
            True when the doors listener runs and the end was posted to it;
            False when none runs, or its core's loop has stopped (its handles
            ended with it).
        """
        core, doors = self._core, self._doors
        if core is None or doors is None:
            return False
        doors.forget_target(target_key)
        try:
            core.call_soon(doors.end_target_now, target_key)
        except (ProxyCoreError, RuntimeError):
            # The core's loop has stopped: its handles ended with it
            return False
        return True

    def task_file_block(self, token: str, runtime: str = 'spawn') -> Dict[str, Any]:
        """
        The task file's ``egress`` section for one engine, as ``ProxyEndpoints.from_task_file`` reads it.

        Args:
            token: The engine's token, from :meth:`register_engine`.
            runtime: The engine's runtime.

        Returns:
            ``{'runtime', 'host', 'ports', 'token'}``.

        Raises:
            ValueError: A runtime other than spawn: docker and k8s are not wired yet.
            ProxyCoreError: The service is not running.
        """
        host, ports = self._reach(runtime)
        return {'runtime': runtime, 'host': host, 'ports': ports, 'token': token}

    def _reach(self, runtime: str) -> Tuple[str, Dict[str, int]]:
        """
        The address and ports an engine of one runtime reaches the service at.

        Args:
            runtime: The engine's runtime.

        Returns:
            ``(host, {listener: port})``.

        Raises:
            ValueError: A runtime other than spawn: docker and k8s are not wired yet.
            ProxyCoreError: The service is not running.
        """
        if runtime in ('docker', 'k8s'):
            raise ValueError(f'The {runtime} runtime is not wired to the egress service yet; only spawn is')
        if runtime != 'spawn':
            raise ValueError(f'Unknown engine runtime {runtime!r}')
        return self._engine_host, self.ports
