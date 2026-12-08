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
- :meth:`~EgressService.revoke_engine` when the engine ends.

It issues engine tokens and runs a :class:`~ai.egress.core.ProxyCore` (its
own thread, loop and worker pool), which it keeps until the database doors'
listener is wired onto it; an engine is to prove itself there with its token
(:class:`~ai.egress.task_identity.TaskIdentity`). The doors' code is present,
but this service opens no listener (:data:`LISTENERS` is empty), so the task
file's ``ports`` map is empty and an engine's first door call is refused
before it opens a socket.

Only the spawn runtime is wired: docker and k8s add the address map and,
under k8s, TLS when they are.
"""

from __future__ import annotations

import ipaddress
import secrets
import threading
from typing import Any, Dict, Mapping, Optional, Tuple

from rocketlib import warning

from .core import DEFAULT_WORKERS, ProxyCore, ProxyCoreError
from .task_identity import TaskIdentity

#: The listeners this service may open; a configured port is used as is, else the system picks one. Empty until the
#: database doors' listener is wired: the service opens no listener.
LISTENERS: Tuple[str, ...] = ()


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


class EgressService:
    """The engines' tokens, and the core their listeners run on."""

    def __init__(
        self,
        *,
        host: str = '127.0.0.1',
        ports: Optional[Mapping[str, int]] = None,
        workers: int = DEFAULT_WORKERS,
        hosted: bool = False,
    ) -> None:
        """
        Args:
            host: The address the listeners bind. Under spawn engines connect
                from this machine, so it is a loopback or a wildcard address.
            ports: A port per listener; a listener not named gets one the system picks.
            workers: The worker pool's size, for calls that block.
            hosted: True on the hosted server.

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

    # ==== Lifecycle ===================================================================

    def start(self) -> None:
        """
        Start the service's core. It opens no listener: :attr:`ports` is empty until the doors listener is wired.

        Raises:
            ProxyCoreError: Already started, or the core could not start.
        """
        with self._lifecycle:
            if self._core is not None:
                raise ProxyCoreError('The egress service is already started')
            # The operator's CA bundles, read and checked once, before anything starts: a bundle setting
            # that names a path that does not load refuses the start (OperatorBundleError), and the
            # database doors' gate trusts this snapshot beside the system's roots
            from .doors import pg_gate
            from .trust import operator_roots

            pg_gate._ROOTS = operator_roots()
            core = self._core = ProxyCore(workers=self._workers, name='egress')
            try:
                core.start()
            except BaseException:
                self._shutdown()
                raise
            self._ports = {}

    def stop(self) -> None:
        """Stop the core. Safe to call twice, or before start."""
        with self._lifecycle:
            self._shutdown()

    def _shutdown(self) -> None:
        """Stop the core; the caller holds the lifecycle lock."""
        core = self._core
        self._core, self._ports = None, {}
        if core is not None:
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
        Refuse an engine's token from now on.

        Args:
            engine_id: The engine's id.
        """
        self._tasks.revoke(engine_id)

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
