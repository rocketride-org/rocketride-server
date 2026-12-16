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
The egress service: the one object the server holds for its nodes' database, vector and graph doors.

:class:`EgressService` gives the server the few calls it needs:

- :meth:`~EgressService.start` and :meth:`~EgressService.stop`, with the server;
- :meth:`~EgressService.end_engine` when an engine ends, which closes its door
  handles;
- :meth:`~EgressService.retire_door_target` when the account retires an
  owner's database, which ends the door handles open on it.

It runs a :class:`~ai.egress.core.ProxyCore` (its own thread, loop and worker
pool) and, given the server's engines (``engine_of``), the doors service on it
(:mod:`ai.egress.doors.service`, R7 §7.2). It opens no listener and issues no
token: an engine's door request arrives on the data channel the server already
holds to that engine (``ai.modules.task.node_doors_channel``), which is how
the engine is known. Without ``engine_of`` there are no doors, and every door
request is answered closed.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from typing import Any, Callable, Optional

from .core import DEFAULT_WORKERS, ProxyCore, ProxyCoreError
from .doors import backend as doors_backend
from .doors import service as doors_service
from .doors.service import DoorsService

#: Seconds a call into the core's loop is waited for.
_CALL_WAIT = 10.0

#: Why the doors do not open when the service is started from no running loop: they decide on the server's loop.
DOORS_NEED_THE_SERVER_LOOP = "the doors decide on the server's loop: start the egress service from it"

_log = logging.getLogger(__name__)


def _raise_open_files() -> None:
    """
    Raise this process's soft open-file limit to its hard one, where there is one to raise (POSIX).

    Every door handle holds its own backend connection (a PostgreSQL socket or
    a SQLite file), up to :data:`~ai.egress.doors.service.MAX_BINDING_HANDLES`
    a binding, all in the server's process: a default soft limit of 1024 would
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
    """The doors, and the core they run on."""

    def __init__(
        self,
        *,
        workers: int = DEFAULT_WORKERS,
        hosted: bool = False,
        engine_of: Optional[Callable[[str], Any]] = None,
    ) -> None:
        """
        Args:
            workers: The worker pool's size, for calls that block.
            hosted: True on the hosted server: a door's PostgreSQL connection reaches
                a public database over ``verify-full`` TLS only
                (:func:`~ai.egress.doors.backend.set_hosted`).
            engine_of: The ``TaskEngine`` of an engine launch's id, or None
                once it ended; called on the server's loop. With it the doors
                run, their handles decided on the loop ``start`` is called
                from; without it there are none.
        """
        self._hosted = hosted
        self._workers = workers

        # What start() builds; start and stop take the lock
        self._lifecycle = threading.Lock()
        self._core: Optional[ProxyCore] = None
        # The doors: their service and its idle sweep, when the server names its engines
        self._engine_of = engine_of
        self._doors: Optional[DoorsService] = None
        self._doors_sweeper: Optional[asyncio.Task] = None

    # ==== Lifecycle ===================================================================

    def start(self) -> None:
        """
        Start the service's core, and the doors on it when the server names its engines.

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
            # database doors read the same file when they connect
            from .trust import operator_roots, warn_retired_ca_variables

            # A CA variable the doors read before RR_OUTBOUND_CA_FILE became their only one is named here, so a
            # private CA that reached a database through it is not first heard of as a certificate failure
            warn_retired_ca_variables()
            operator_roots()
            # The loop the server starts the service from: where the doors decide on bindings and the account
            try:
                server_loop: Optional[asyncio.AbstractEventLoop] = asyncio.get_running_loop()
            except RuntimeError:
                server_loop = None
            core = self._core = ProxyCore(workers=self._workers, name='egress')
            try:
                core.start()

                # The doors, when the server names its engines: the handles decided on the server's loop, their
                # backends on the worker pool; their idle sweep on the core's loop, and the server's end calls
                # (doors.service.end_binding / end_engine) and the data channel's gw command (doors.service.answer)
                # reach them
                if self._engine_of is not None:
                    # The doors decide on bindings and ask the account on the server's loop: started from no loop,
                    # they would decide on the core's thread instead, so they do not open
                    if server_loop is None:
                        raise ProxyCoreError(DOORS_NEED_THE_SERVER_LOOP)
                    # Each door handle holds a backend connection in this process: the soft open-file limit
                    # is raised to the hard one before the first is opened
                    _raise_open_files()
                    doors = self._doors = DoorsService(engine_of=self._engine_of, server_loop=server_loop)
                    # A door's PostgreSQL connection reaches a public database over verify-full TLS on the hosted
                    # server, whatever its DSN's sslmode. Said once the doors exist, so a failure building
                    # them leaves nothing said (the hosted rule stays)
                    doors_backend.set_hosted(self._hosted)

                    async def start_doors_sweeper() -> asyncio.Task:
                        return asyncio.get_running_loop().create_task(doors.sweep_forever())

                    self._doors_sweeper = core.call(start_doors_sweeper(), _CALL_WAIT)
                    doors_service.install(doors, core.loop)
            except BaseException:
                self._shutdown()
                raise

    def stop(self) -> None:
        """Stop the core. Safe to call twice, or before start."""
        with self._lifecycle:
            self._shutdown()

    def _shutdown(self) -> None:
        """Close the doors, then stop the core; the caller holds the lifecycle lock."""
        # Step 1: nothing running
        core, doors, doors_sweeper = self._core, self._doors, self._doors_sweeper
        self._core = None
        self._doors, self._doors_sweeper = None, None
        if doors is not None:
            doors_service.install(None)
            # Not said again: a connection opened after the stop takes the hosted rule (fails closed)
            doors_backend.set_hosted(None)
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

        # Step 4: the core
        core.stop()

    @property
    def running(self) -> bool:
        """Whether the service is started and not stopped."""
        return self._core is not None

    # ==== Engines =====================================================================

    def end_engine(self, engine_id: str) -> None:
        """
        An engine ended: its door handles close, rolling back.

        Posted to the core's loop and not waited for; a no-op with no doors or
        once the core's loop has stopped (its handles ended with it).

        Args:
            engine_id: The engine launch's id.
        """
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
            True when the doors run and the end was posted to them; False when
            none run, or their core's loop has stopped (its handles ended with it).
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
