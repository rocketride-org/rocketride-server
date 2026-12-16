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
The service core: its own thread, event loop and worker pool.

It lives inside the EaaS server process but never on the server's own event
loop: a large reply or a slow database must not delay a client's DAP
traffic. :class:`ProxyCore` owns:

- one thread running one asyncio event loop, on which the doors service runs;
- a bounded worker pool (16 threads by default) for calls that block, such as
  a database driver or a keyring decryption.

It opens no listener: a door request reaches the doors from the server's
loop, which hands it to this one.

The server talks to the core from its own thread through :meth:`ProxyCore.call`
(run a coroutine on the core's loop and wait for it) and
:meth:`ProxyCore.call_soon` (schedule a plain function there), so nothing in
the core is touched from two threads.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import threading
from typing import Any, Awaitable, Callable, Optional

#: Blocking calls the core may run at once ("Where it runs").
DEFAULT_WORKERS = 16

#: How long start() waits for the loop, and stop() for the thread, in seconds.
_THREAD_WAIT = 10.0


class ProxyCoreError(RuntimeError):
    """The core is not running, or could not start."""


class ProxyCore:
    """The core's own thread, event loop and worker pool."""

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
        """Stop the loop, join the thread and shut the pool down. Safe to call twice."""
        # Step 1: nothing to stop
        loop, thread = self._loop, self._thread
        if loop is None or thread is None:
            return

        # Step 2: the loop, and the thread that owns it
        if loop.is_running():
            loop.call_soon_threadsafe(loop.stop)
        thread.join(_THREAD_WAIT)

        # Step 3: the pool, without waiting on calls still blocked in it
        if self._pool is not None:
            self._pool.shutdown(wait=False, cancel_futures=True)
        self._loop, self._thread, self._pool = None, None, None
        self._ready.clear()

    # ==== Crossing into the core's thread =============================================

    @property
    def loop(self) -> asyncio.AbstractEventLoop:
        """
        The core's event loop.

        Raises:
            ProxyCoreError: The core is not running.
        """
        if self._loop is None:
            raise ProxyCoreError('The proxy core is not running')
        return self._loop

    def call(self, coro: Awaitable[Any], timeout: Optional[float] = None) -> Any:
        """
        Run a coroutine on the core's loop from another thread, and wait for its result.

        Args:
            coro: The coroutine.
            timeout: Seconds to wait, or None for no limit.

        Returns:
            The coroutine's result.
        """
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    def call_soon(self, fn: Callable[..., Any], *args: Any) -> None:
        """
        Schedule a plain function on the core's loop from another thread.

        Args:
            fn: The function.
            *args: Its arguments.
        """
        self.loop.call_soon_threadsafe(fn, *args)

    def run_blocking(self, fn: Callable[..., Any], *args: Any) -> Awaitable[Any]:
        """
        Run a blocking call on the worker pool, from the core's loop.

        Args:
            fn: The blocking function.
            *args: Its arguments.

        Returns:
            An awaitable of its result.
        """
        return self.loop.run_in_executor(self._pool, fn, *args)
