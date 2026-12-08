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
The service core: its own thread, event loop, worker pool and listeners.

It lives inside the EaaS server process but never on the server's own event
loop: a large reply or a slow database must not delay a client's DAP
traffic. :class:`ProxyCore` owns:

- one thread running one asyncio event loop, on which every listener and every
  relay runs;
- a bounded worker pool (16 threads by default) for calls that block, such as
  a database driver or a keyring decryption;
- the listeners, each a plain TCP listener on an address of its own (the
  database doors'). The doors' listener is not wired by default: the egress
  service starts the core and opens no listener on it.

The server talks to the core from its own thread through :meth:`ProxyCore.call`
(run a coroutine on the core's loop and wait for it) and
:meth:`ProxyCore.call_soon` (schedule a plain function there), so nothing in
the core is touched from two threads.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import threading
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, List, Optional, Set

#: Blocking calls the proxy may run at once (R7 §7.2, "Where it runs").
DEFAULT_WORKERS = 16

#: How long start() waits for the loop, and stop() for the thread, in seconds.
_THREAD_WAIT = 10.0

StreamHandler = Callable[[asyncio.StreamReader, asyncio.StreamWriter], Awaitable[None]]


class ProxyCoreError(RuntimeError):
    """The core is not running, or a listener could not start."""


@dataclass
class Listener:
    """
    One listener of the proxy.

    Attributes:
        name: What it serves (``http``, ``connect``, ``postgres`` …).
        host: The address it is bound to.
        port: The port it is bound to (the real one when 0 was asked for).
    """

    name: str
    host: str
    port: int
    _close: Callable[[], Awaitable[None]] = field(repr=False, default=None)  # type: ignore[assignment]


class ProxyCore:
    """The proxy's own thread, event loop, worker pool and listeners."""

    def __init__(self, *, workers: int = DEFAULT_WORKERS, name: str = 'egress') -> None:
        """
        Args:
            workers: The worker pool's size, for calls that block.
            name: A name for the thread and the pool's threads.
        """
        self._name = name
        self._workers = workers
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None
        self._pool: Optional[concurrent.futures.ThreadPoolExecutor] = None
        self._listeners: List[Listener] = []
        self._ready = threading.Event()

    # ==== Lifecycle ===================================================================

    def start(self) -> None:
        """
        Start the thread and its loop, and wait until the loop runs.

        Raises:
            ProxyCoreError: Already started, or the loop did not start in time.
        """
        # Step 1: one start per core
        if self._thread is not None:
            raise ProxyCoreError('The proxy core is already started')

        # Step 2: the worker pool, the loop's default executor
        self._pool = concurrent.futures.ThreadPoolExecutor(
            max_workers=self._workers, thread_name_prefix=f'{self._name}-worker'
        )

        # Step 3: the thread that owns the loop
        def run() -> None:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            loop.set_default_executor(self._pool)
            self._loop = loop
            loop.call_soon(self._ready.set)
            try:
                loop.run_forever()
            finally:
                loop.run_until_complete(loop.shutdown_asyncgens())
                loop.close()

        self._thread = threading.Thread(target=run, name=f'{self._name}-loop', daemon=True)
        self._thread.start()
        if not self._ready.wait(_THREAD_WAIT):
            raise ProxyCoreError('The proxy core loop did not start')

    def stop(self) -> None:
        """Close every listener, stop the loop, join the thread and shut the pool down. Safe to call twice."""
        # Step 1: nothing to stop
        loop, thread = self._loop, self._thread
        if loop is None or thread is None:
            return

        # Step 2: the listeners close on the loop, newest first
        if loop.is_running():
            future = asyncio.run_coroutine_threadsafe(self._close_listeners(), loop)
            try:
                future.result(_THREAD_WAIT)
            except Exception:
                pass
            loop.call_soon_threadsafe(loop.stop)
        thread.join(_THREAD_WAIT)

        # Step 3: the pool, without waiting on calls still blocked in it
        if self._pool is not None:
            self._pool.shutdown(wait=False, cancel_futures=True)
        self._loop, self._thread, self._pool = None, None, None
        self._ready.clear()

    async def _close_listeners(self) -> None:
        """Close the listeners on the loop, newest first."""
        while self._listeners:
            listener = self._listeners.pop()
            try:
                await listener._close()
            except Exception:
                pass

    # ==== Crossing into the proxy's thread ============================================

    @property
    def loop(self) -> asyncio.AbstractEventLoop:
        """
        The proxy's event loop.

        Raises:
            ProxyCoreError: The core is not running.
        """
        if self._loop is None:
            raise ProxyCoreError('The proxy core is not running')
        return self._loop

    def call(self, coro: Awaitable[Any], timeout: Optional[float] = None) -> Any:
        """
        Run a coroutine on the proxy's loop from another thread, and wait for its result.

        Args:
            coro: The coroutine.
            timeout: Seconds to wait, or None for no limit.

        Returns:
            The coroutine's result.
        """
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    def call_soon(self, fn: Callable[..., Any], *args: Any) -> None:
        """
        Schedule a plain function on the proxy's loop from another thread.

        Args:
            fn: The function.
            *args: Its arguments.
        """
        self.loop.call_soon_threadsafe(fn, *args)

    def run_blocking(self, fn: Callable[..., Any], *args: Any) -> Awaitable[Any]:
        """
        Run a blocking call on the worker pool, from the proxy's loop.

        Args:
            fn: The blocking function.
            *args: Its arguments.

        Returns:
            An awaitable of its result.
        """
        return self.loop.run_in_executor(self._pool, fn, *args)

    # ==== Listeners ===================================================================

    @property
    def listeners(self) -> List[Listener]:
        """The listeners now open."""
        return list(self._listeners)

    def add_tcp_listener(self, name: str, handler: StreamHandler, host: str, port: int = 0) -> Listener:
        """
        Serve plain TCP on the proxy's loop, for what ASGI cannot carry.

        The listener keeps the task serving each accepted connection: closing
        it stops accepting, then cancels those tasks and waits for their
        cleanup, so a connection still logging in or relaying is not left
        pending on a loop that stops.

        Args:
            name: What the listener serves.
            handler: Called with each connection's reader and writer.
            host: The address to bind.
            port: The port, or 0 for one the system picks.

        Returns:
            The listener.

        Raises:
            ProxyCoreError: The socket could not be bound.
        """
        # Step 1: each accepted connection's task, kept while it serves, so
        # closing the listener can cancel it. A connection whose task first
        # runs once the close has begun is closed unserved: the close may
        # already have taken the tasks it cancels, and would miss this one
        serving: Set[asyncio.Task] = set()
        closing = False

        async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            if closing:
                writer.close()
                return
            task = asyncio.current_task()
            serving.add(task)
            try:
                await handler(reader, writer)
            finally:
                serving.discard(task)

        # Step 2: the server, started on the proxy's loop (asyncio's default
        # address reuse: on off Windows, off on it, for the reason above)
        async def start() -> asyncio.base_events.Server:
            return await asyncio.start_server(serve, host, port)

        try:
            server = self.call(start(), _THREAD_WAIT)
        except OSError as error:
            raise ProxyCoreError(f'The {name} listener could not bind {host}:{port}: {error}') from None

        # Step 3: recorded with its real port, closed on stop: no new
        # connection first, then the open ones cancelled and their cleanup
        # awaited, since wait_closed waits for every connection to end
        async def close() -> None:
            nonlocal closing
            closing = True
            server.close()
            tasks = list(serving)
            for task in tasks:
                task.cancel()
            if tasks:
                await asyncio.wait(tasks, timeout=_THREAD_WAIT)
            await server.wait_closed()

        listener = Listener(name, host, server.sockets[0].getsockname()[1], close)
        self._listeners.append(listener)
        return listener
