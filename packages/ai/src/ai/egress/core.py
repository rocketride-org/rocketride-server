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
The proxy core: its own thread, event loop, worker pool and listeners (egress proxy plan §2).

The proxy lives inside the EaaS server process but never on the server's own
event loop (R7 C2; panda §6.5's "dedicated async loopback service, not on the
DAP loop"): a large stream or a slow upstream must not delay a client's DAP
traffic. :class:`ProxyCore` owns:

- one thread running one asyncio event loop, on which every listener and every
  relay runs;
- a bounded worker pool (16 threads by default) for calls that block, such as
  a database driver or a keyring decryption;
- the listeners, each on an address of its own: an HTTP app served by uvicorn
  on the proxy's loop, and plain TCP listeners for what ASGI cannot carry
  (CONNECT, gRPC, the database protocols).

The server talks to the core from its own thread through :meth:`ProxyCore.call`
(run a coroutine on the proxy's loop and wait for it) and
:meth:`ProxyCore.call_soon` (schedule a plain function there), so nothing in
the proxy is touched from two threads.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import os
import socket
import threading
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, List, Optional, Set

import uvicorn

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

    def add_http_app(self, name: str, app: Any, host: str, port: int = 0) -> Listener:
        """
        Serve an ASGI app on the proxy's loop.

        uvicorn runs with ``proxy_headers`` off: the proxy recognises a calling
        engine by the address its connection comes from, so an
        ``X-Forwarded-For`` header must never stand in for that address. Its
        HTTP parser is h11, whatever else is installed: the parser production
        runs, on every machine.

        Args:
            name: What the listener serves.
            app: The ASGI app.
            host: The address to bind.
            port: The port, or 0 for one the system picks.

        Returns:
            The listener.

        Raises:
            ProxyCoreError: The socket could not be bound.
        """
        # Step 1: the socket, bound here so the real port is known at once.
        # SO_REUSEADDR only off Windows: there it would let another process
        # bind the same port and take the engines' connections
        try:
            family = socket.AF_INET6 if ':' in host else socket.AF_INET
            sock = socket.socket(family, socket.SOCK_STREAM)
            if os.name != 'nt':
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((host, port))
            sock.listen(1024)
            sock.setblocking(False)
        except OSError as error:
            raise ProxyCoreError(f'The {name} listener could not bind {host}:{port}: {error}') from None
        bound = sock.getsockname()[1]

        # Step 2: uvicorn on the proxy's loop; signals stay the server's (uvicorn
        # installs no handler off the main thread), and so does logging
        # (_ServerLoggingConfig): a request line through the proxy goes to the
        # server's own uvicorn.access setup, redaction included, when it has one.
        #
        # The parser is pinned to h11, the one production runs (R310): the
        # server's requirements name plain `uvicorn` (ai/web/requirements.txt),
        # httptools is installed only by the ai test task (from
        # packages/ai/tests/requirements.txt), and uvicorn's default
        # http='auto' takes h11 wherever httptools is absent
        # (uvicorn.protocols.http.auto: ImportError -> H11Protocol). Pinned,
        # every dev and CI machine parses exactly what production parses,
        # and a node whose dependencies bring httptools at run time
        # (uvicorn[standard], via chromadb) cannot change the parser under a
        # running deployment. h11 also hands the app an absolute target as
        # sent, where httptools drops its scheme and authority
        config = _ServerLoggingConfig(
            app,
            http='h11',
            lifespan='off',
            proxy_headers=False,
            server_header=False,
            date_header=False,
            timeout_keep_alive=75,
        )
        server = _ReadyServer(config)

        # Step 3: serve, and come back once it accepts or has failed to start
        async def begin() -> asyncio.Task:
            task = asyncio.ensure_future(server.serve(sockets=[sock]))
            waiter = asyncio.ensure_future(server.ready.wait())
            done, _ = await asyncio.wait({task, waiter}, timeout=_THREAD_WAIT, return_when=asyncio.FIRST_COMPLETED)
            if waiter in done:
                return task
            waiter.cancel()
            if not task.done():
                task.cancel()
            raise ProxyCoreError(f'The {name} listener did not start')

        try:
            task = self.call(begin(), _THREAD_WAIT + 1)
        except Exception as error:
            sock.close()
            raise ProxyCoreError(f'The {name} listener did not start: {error}') from None

        async def close() -> None:
            server.should_exit = True
            try:
                await asyncio.wait_for(task, _THREAD_WAIT)
            except Exception:
                task.cancel()
            sock.close()

        listener = Listener(name, host, bound, close)
        self._listeners.append(listener)
        return listener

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


class _ServerLoggingConfig(uvicorn.Config):
    """
    A uvicorn configuration that leaves the process's logging exactly as the server set it up.

    ``uvicorn.Config`` configures logging process-wide when it is built: it runs
    ``dictConfig`` with its default ``log_config``, sets the uvicorn loggers'
    levels for a ``log_level``, and with ``access_log=False`` empties
    ``uvicorn.access``'s handlers and stops its propagation. Inside the EaaS
    server any of these would undo the server's own access log and its
    credential redaction. Whether a connection writes access lines is decided
    per connection by ``uvicorn.access`` having handlers, so nothing is lost by
    configuring nothing here.
    """

    def configure_logging(self) -> None:
        """Configure nothing: logging belongs to the server."""


class _ReadyServer(uvicorn.Server):
    """A uvicorn server that says when it has started accepting, instead of being polled for it."""

    def __init__(self, config: uvicorn.Config) -> None:
        """
        Args:
            config: The server's configuration.
        """
        super().__init__(config)
        self.ready = asyncio.Event()

    async def startup(self, sockets: Optional[List[socket.socket]] = None) -> None:
        """
        Start as uvicorn does, then signal that the listener accepts.

        Args:
            sockets: The pre-bound sockets to serve.
        """
        await super().startup(sockets=sockets)
        self.ready.set()
