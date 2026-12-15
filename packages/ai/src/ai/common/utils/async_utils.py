"""
Helpers for bridging asynchronous coroutines into synchronous code.
"""

from __future__ import annotations

import asyncio
import contextvars
from collections.abc import Coroutine
from concurrent.futures import ThreadPoolExecutor
from typing import Any, TypeVar

T = TypeVar('T')


def run_sync(coro: Coroutine[Any, Any, T]) -> T:
    """
    Execute an async coroutine synchronously and return its result.

    - If the calling thread has no running event loop, runs ``coro`` directly
      via ``asyncio.run()``.
    - If the calling thread already drives an active event loop, runs ``coro``
      in a dedicated worker thread with its own event loop so it does not raise
      ``RuntimeError: asyncio.run() cannot be called from a running event loop``.
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        # No running event loop in the current thread
        return asyncio.run(coro)

    # An event loop is already running in this thread; execute in a fresh thread
    ctx = contextvars.copy_context()
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(ctx.run, asyncio.run, coro)
        return future.result()
