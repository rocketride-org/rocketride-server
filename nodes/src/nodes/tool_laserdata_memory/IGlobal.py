# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
LaserData memory node - global (per-pipe) state.

Owns the LaserData connection lifecycle and the async-to-sync bridge. The Laser
SDK is a native (PyO3) async client whose futures must be created from a
thread with a running event loop, so this module starts one persistent loop
in a daemon thread and submits every SDK call to it via
``run_coroutine_threadsafe``. The connection itself is opened lazily on the
first tool call (a pipeline may never invoke the tool) and closed in
``endGlobal``. A node on the "connection" profile connects with its LaserData
connection's connection string instead, held on the instance.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import os
import threading
import time
from typing import Any, Coroutine

from rocketlib import IGlobalBase, debug, error, warning

#: The credential type the connection profile asks the server for (services.json "credentials")
CONNECTION_TYPE = 'laserdata'

#: The profile whose connection string is the node's LaserData connection's (services.json "when")
CONNECTION_PROFILE = 'connection'

# Bound the instance applies to the agent's per-call recall limit (the schema
# bounds the configured default the same way).
MAX_RECALL_LIMIT = 200
# endGlobal must not hang a pipe teardown on a wedged connection close.
_CLOSE_TIMEOUT = 5
# Seconds beginGlobal waits for the bridge loop to start running
_START_TIMEOUT = 5


class IGlobal(IGlobalBase):
    """Global state for tool_laserdata_memory: the bridge loop and the shared connection.

    The namespace, its override gate, the recall defaults and the operation timeout
    are each call's settings, read by the instance.
    """

    connection_string: str = ''
    stream: str = 'rocketride-memory'

    _loop: asyncio.AbstractEventLoop | None = None
    _loop_thread: threading.Thread | None = None  # noqa: TID251 - annotation only; started by self.process.thread
    _loop_started: threading.Event | None = None
    # Which of the loop's thread and endGlobal closes the loop (see _run_loop)
    _loop_owner: threading.Lock | None = None
    # Guards lazy connect: agents issue parallel tool calls, and an
    # unsynchronized check-then-act would open two connections and leak one.
    _connect_lock: threading.Lock | None = None
    _laser: Any = None
    # Teardown coordination: endGlobal flips _closing and cancels the futures
    # still in _pending so concurrent tool calls fail fast instead of waiting
    # out their full op_timeout against a stopped loop.
    _closing: bool = False
    _pending: Any = None
    #: Guards the in-flight set and the open/closing transition (beginGlobal makes one per global)
    _pending_lock: threading.Lock = threading.Lock()

    def beginGlobal(self) -> None:
        """Read the resolved config and start the bridge loop (once per pipe).

        Raises:
            ValueError: On the connection profile, no LaserData connection could
                be had (the server's words) or it holds no connection string; on
                the local and cloud profiles, the node's own is empty.
        """
        # Install the node-local laser-sdk dependency before it is imported
        # (lazily, on the first connect).
        from depends import depends  # type: ignore

        depends(os.path.join(os.path.dirname(os.path.realpath(__file__)), 'requirements.txt'))

        # The resolved config: the selected deployment's connection string
        # flattened beside the shared leaves, bounds and types validated
        cfg = self.config

        # The same rule as the services.json "when": only the connection profile
        # asks the server; the local and cloud profiles read the node's own
        # connection string, as before, and there is no process-env fallback
        on_connection = cfg.get('profile') == CONNECTION_PROFILE
        if on_connection:
            connection_string = self._fetch_connection()
        else:
            connection_string = str(cfg.connection_string or '').strip()
            if not connection_string:
                error('laserdata: connection_string is required (user:password@host:port)')
                raise ValueError('laserdata: connection_string is required')
        self.connection_string = connection_string

        # The Iggy stream the memory topics live in; the SDK requires a default
        # stream pinned at connect before laser.memory() can be used.
        self.stream = cfg.stream.strip()

        self._closing = False
        self._pending = set()
        self._pending_lock = threading.Lock()
        self._connect_lock = threading.Lock()
        self._loop = self.process.new_event_loop()
        # run() refuses a loop that is not running yet: the bridge loop runs before beginGlobal returns
        self._loop_started = threading.Event()
        self._loop.call_soon(self._loop_started.set)
        # Whoever takes it first closes the loop: its thread, or endGlobal when the thread has not started yet
        self._loop_owner = threading.Lock()
        self._loop_thread = self.process.thread(
            self._run_loop, self._loop, self._loop_owner, name='tool_laserdata_memory-loop', daemon=True
        )
        if not self._loop_started.wait(_START_TIMEOUT):
            # The engine never ends a global whose start failed: this start cleans up after itself
            self.endGlobal()
            raise LaserdataError(f'laserdata: the bridge loop did not start within {_START_TIMEOUT}s')

    def _fetch_connection(self) -> str:
        """
        The node's LaserData connection, fetched from the server for this control: its connection string.

        The node's own local and cloud connection strings are not read beside
        it; the namespace, stream and recall settings stay the node's.

        Returns:
            The connection's connection string (``user:password@host:port``), stripped.

        Raises:
            ValueError: No connection could be had (the server's words, and what
                to do), or the connection's connection string is empty. Never
                quotes the connection string.
        """
        try:
            fields = self.server.credentials(CONNECTION_TYPE).fields
        except Exception as e:
            raise ValueError(
                f'laserdata connects with a LaserData connection, but none could be had ({e}); choose a '
                'connection for this node in its settings, or add one under Settings > Agent Connections'
            ) from None
        connection_string = str(fields.get('connection_string') or '').strip()
        if not connection_string:
            raise ValueError("laserdata: the LaserData connection's connection string is empty")
        return connection_string

    def _run_loop(self, loop: asyncio.AbstractEventLoop, owner: threading.Lock) -> None:
        """Thread body: pin the bridge loop to this thread, run it until it is stopped, then close it.

        Args:
            loop: The bridge loop.
            owner: Taken by this thread or by endGlobal, whichever comes first: a thread that starts
                after endGlobal took it (a start that timed out) leaves the loop alone.
        """
        if not owner.acquire(blocking=False):
            return
        asyncio.set_event_loop(loop)
        try:
            loop.run_forever()
        finally:
            loop.close()

    def run(self, coro: Coroutine, *, timeout: float) -> Any:
        """Run an SDK coroutine on the bridge loop and wait for the result.

        Called from the engine's synchronous tool-dispatch thread, never from
        the bridge loop itself (that would deadlock).

        Args:
            coro: The SDK coroutine.
            timeout: Seconds to wait: what is left of the calling tool's ``op_timeout``.
        """
        # A budget already spent (the connect used it all) is refused before the
        # coroutine is submitted: work that has started cannot be undone by
        # cancelling it, so the caller would see a timeout for a write that ran
        if timeout <= 0:
            coro.close()
            raise LaserdataError("laserdata: operation timed out (the call's op_timeout was spent before it started)")
        budget = timeout
        loop, started = self._loop, self._loop_started
        if self._closing or loop is None or started is None:
            coro.close()
            raise LaserdataError('laserdata: node is not open')
        remaining = budget
        if not loop.is_running():
            # The first call can arrive before the bridge thread runs. Wait before
            # submitting so a timed-out operation cannot start later.
            start = time.monotonic()
            ready = started.wait(remaining)
            remaining -= time.monotonic() - start
            if not ready or remaining <= 0:
                coro.close()
                raise LaserdataError(f'laserdata: operation timed out after {budget:.3g}s')
        # The open-state check, the scheduling and the registration are one
        # step under the lock teardown takes to close and snapshot the set,
        # so a future is never scheduled after the snapshot it is missing from
        with self._pending_lock:
            pending = self._pending
            if self._closing or loop is not self._loop or pending is None or not loop.is_running():
                coro.close()
                raise LaserdataError('laserdata: node is not open')
            future = asyncio.run_coroutine_threadsafe(coro, loop)
            pending.add(future)
        try:
            return future.result(remaining)
        except concurrent.futures.CancelledError:
            raise LaserdataError('laserdata: node is closing') from None
        except concurrent.futures.TimeoutError:
            future.cancel()
            raise LaserdataError(f'laserdata: operation timed out after {budget:.3g}s') from None
        finally:
            with self._pending_lock:
                pending.discard(future)

    def get_laser(self, *, timeout: float) -> Any:
        """Return the shared Laser connection, opening it on first use.

        A cold call spends its own budget on the connect: the wait for another
        call's connect in flight and its own connect both end within
        ``timeout``, so one tool call's ``op_timeout`` bounds its first connect
        and its operation together.

        Args:
            timeout: Seconds the calling tool may still wait (what is left of its ``op_timeout``).

        Raises:
            RuntimeError: The connection did not open within ``timeout``.
        """
        laser = self._laser
        if laser is None:
            # Step 1: wait for the connect lock no longer than the caller's budget
            deadline = time.monotonic() + timeout
            if not self._connect_lock.acquire(timeout=max(timeout, 0)):
                raise LaserdataError(f'laserdata: connect timed out after {max(timeout, 0):.3g}s')
            try:
                # Step 2: connect in what is left of it, unless the call ahead of us already did
                if self._laser is None:
                    self._laser = self.run(
                        _connect(self.connection_string, self.stream), timeout=deadline - time.monotonic()
                    )
                    debug('laserdata: connected')
                laser = self._laser
            finally:
                self._connect_lock.release()
        return laser

    def endGlobal(self) -> None:
        """Close the connection, stop the bridge loop, and clear secrets."""
        # The closing transition and the snapshot of in-flight futures happen
        # under the lock run() registers under (see run)
        with self._pending_lock:
            self._closing = True
            laser, self._laser = self._laser, None
            loop, self._loop = self._loop, None
            owner, self._loop_owner = self._loop_owner, None
            thread, self._loop_thread = self._loop_thread, None
            pending, self._pending = self._pending, None
            started, self._loop_started = self._loop_started, None
        if started is not None:
            started.set()  # Wake a call still waiting for startup.

        # Fail concurrent in-flight tool calls fast: a cancelled future raises
        # in its waiting thread immediately instead of sitting out op_timeout
        # against a loop that is about to stop.
        for future in list(pending or ()):
            future.cancel()

        if loop is not None and loop.is_running():
            if laser is not None:
                try:
                    asyncio.run_coroutine_threadsafe(_close(laser), loop).result(_CLOSE_TIMEOUT)
                except Exception as e:
                    # The engine is tearing the pipe down regardless; a failed
                    # close only leaks a connection the process exit reclaims.
                    # Scrubbed: a close error may quote the connection string, password included
                    warning(f'laserdata: connection close failed: {_safe_error(self, e)}')
        # Queued also before the loop runs: a thread that took the loop but has not run it yet stops at once
        if loop is not None and not loop.is_closed():
            loop.call_soon_threadsafe(loop.stop)
        if thread is not None:
            thread.join(timeout=_CLOSE_TIMEOUT)
        # The thread closes the loop it ran; a loop its thread never took is closed here
        if owner is not None and owner.acquire(blocking=False):
            loop.close()

        self.connection_string = ''


def _safe_error(cfg: Any, exc: BaseException) -> str:
    """Render an SDK exception without leaking connection-string credentials.

    The connection string is a secure field of the form ``user:password@host``;
    a native client error could echo the DSN it was given, so both the full
    string and the bare password are scrubbed before the text reaches tool
    results or logs. Kept here, beside the connection it scrubs, so the node's
    own close warning (endGlobal) and IInstance's SDK failures share it.

    Args:
        cfg: The node (or anything holding its ``connection_string``).
        exc: The exception to render.

    Returns:
        The exception's text (its type name when it has none) with the
        connection string and its password replaced.
    """
    msg = str(exc) or type(exc).__name__
    cs = getattr(cfg, 'connection_string', '') or ''
    if cs:
        msg = msg.replace(cs, '<connection-string>')
        userinfo = cs.split('@', 1)[0]
        if '@' in cs and ':' in userinfo:
            password = userinfo.split(':', 1)[1]
            if password:
                msg = msg.replace(password, '****')
    return msg


class LaserdataError(RuntimeError):
    """A failure the node itself raises, worded for the caller (a timeout, a node not open): passed on as it is.

    Any other exception out of the SDK is not: its text may quote the connection string, so the caller gets a
    fixed sentence instead (``IInstance._laser``, ``IInstance._run``).
    """


async def _connect(connection_string: str, stream: str) -> Any:
    """Open the Laser connection with a pinned default stream (bridge loop).

    laser-sdk is imported here - after ``depends()`` has installed it and only
    when a tool call actually needs the connection. The default stream must be
    pinned at connect for ``laser.memory(namespace)`` to resolve its topics.
    """
    import laser_sdk

    return await laser_sdk.Laser.connect(connection_string, stream=stream)


async def _close(laser: Any) -> None:
    """Close a Laser connection via its async context-manager exit."""
    await laser.__aexit__(None, None, None)
