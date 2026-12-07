# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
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
Process-wide CrewAI kickoff runner.

CrewAI's process-global singletons (`crewai_event_bus`, `EventListener`,
`ConsoleFormatter`, `Telemetry`) are not safe under concurrent kickoffs from
multiple threads.  This module funnels every `crew.akickoff(...)` call from
every CrewAI node in the process onto a single asyncio event loop running on
one daemon thread.  Asyncio's single-threaded cooperative scheduling guarantees
that CrewAI internals only ever execute on that one thread, eliminating the
race entirely.  True concurrency still happens at await points (LLM calls
mainly), so multiple chats can overlap their IO without ever stepping on each
other.

Per-call routing is handled by `crewContext`, a `ContextVar` set inside the
submission wrapper.  CrewAI's bus already propagates contextvars across the
worker-thread boundary when it dispatches event handlers, so the persistent
listener in `crewai_listener.py` can read `crewContext.get()` from any handler
worker thread and find the originating run's `AgentContext`.
"""

from __future__ import annotations

import asyncio
import contextvars
import threading
from concurrent.futures import Future, ThreadPoolExecutor  # noqa: TID251 - set_default_executor takes only a ThreadPoolExecutor; _KickoffExecutor starts no thread, its work goes to self.process.new_executor pools
from typing import TYPE_CHECKING, Any, Coroutine, Optional

if TYPE_CHECKING:
    from ai.common.agent import AgentContext


# ── Per-task routing context ──────────────────────────────────────────────────

# Set by `CrewRunner.submit` inside the wrapper coroutine for each run.  Read
# by the persistent listener's dispatcher (in crewai_listener.py) to find the
# AgentContext that owns whatever event the bus is dispatching.  CrewAI's bus
# uses `contextvars.copy_context().run(...)` when submitting sync handlers to
# its `_sync_executor`, which means our value automatically propagates to
# handler worker threads without any extra plumbing.
crewContext: contextvars.ContextVar[Optional['AgentContext']] = contextvars.ContextVar('crewContext', default=None)

# The current kickoff's own metered pool (R113), set beside `crewContext`: the
# runner loop's default executor sends each `to_thread` / `run_in_executor(None, ...)`
# of a kickoff to it. One pool per kickoff, so a crew called as another crew's
# tool (its worker blocked on the nested kickoff) never waits on a worker of a
# pool its own caller holds: nesting at any depth cannot run the workers dry.
_kickoffPool: contextvars.ContextVar[Optional[ThreadPoolExecutor]] = contextvars.ContextVar(
    'crewKickoffPool', default=None
)


class _KickoffExecutor(ThreadPoolExecutor):
    """
    The runner loop's default executor: each submit goes to the submitting kickoff's own pool (R113).

    A ``ThreadPoolExecutor`` because ``set_default_executor`` takes nothing
    else; it starts no thread of its own. ``loop.run_in_executor`` calls
    ``submit`` on the loop thread inside the submitting task, so the task's
    ``_kickoffPool`` is the one read. Work with no kickoff (none today), or
    left by a kickoff that has ended, goes to the runner's own pool.
    """

    def __init__(self, fallback: ThreadPoolExecutor) -> None:
        super().__init__(max_workers=1)
        self._fallback = fallback

    def submit(self, fn: Any, /, *args: Any, **kwargs: Any) -> Future:
        pool = _kickoffPool.get()
        if pool is not None:
            try:
                return pool.submit(fn, *args, **kwargs)
            except RuntimeError:
                pass  # Its kickoff ended and shut it: the work goes to the runner's pool
        return self._fallback.submit(fn, *args, **kwargs)

    def shutdown(self, wait: bool = True, *, cancel_futures: bool = False) -> None:
        self._fallback.shutdown(wait=wait, cancel_futures=cancel_futures)
        super().shutdown(wait=wait, cancel_futures=cancel_futures)


# ── CrewRunner ────────────────────────────────────────────────────────────────


class CrewRunner:
    """
    Owns one daemon thread running an asyncio event loop, dedicated to running
    CrewAI kickoff coroutines submitted from arbitrary worker threads.

    Submit a `crew.akickoff(...)` coroutine via `submit(context, coro)`.  The
    runner schedules the coroutine on its loop thread, blocks the calling
    worker on the result, and returns the kickoff's output once it completes.
    Two concurrent submits run cooperatively on the same loop thread; their
    coroutines interleave at await points and never step on CrewAI's globals.
    """

    def __init__(self, process: Any) -> None:
        """Create the loop and start the daemon thread that runs it forever.

        Args:
            process: The node global's ``self.process``, which makes the loop and starts its thread.
        """
        self._process = process
        self._loop: asyncio.AbstractEventLoop = process.new_event_loop()
        # Each kickoff's to_thread / run_in_executor goes to a metered pool of
        # that kickoff's own (_KickoffExecutor, R113): a crew called as another
        # crew's tool holds a worker of its caller's pool while its own kickoff
        # needs one, so one pool for every kickoff deadlocked once nested
        # kickoffs held all of its workers
        self._loop.set_default_executor(_KickoffExecutor(process.new_executor(thread_name_prefix='crew-kickoff')))
        self._thread = process.thread(
            self._run_loop,
            name='CrewKickoffLoop',
            daemon=True,
        )

    def _run_loop(self) -> None:
        """Daemon-thread entry point: bind the loop and run it forever."""
        asyncio.set_event_loop(self._loop)
        self._loop.run_forever()

    def submit(self, context: 'AgentContext', coro: Coroutine[Any, Any, Any]) -> Any:
        """
        Submit a kickoff coroutine bound to a per-run context.

        Wraps `coro` in an inner coroutine that sets `crewContext = context`
        before awaiting it.  Each wrapper becomes its own asyncio Task with
        its own contextvar slot, so concurrent submits never see each other's
        context.  Blocks the calling worker thread on the kickoff's result.

        Args:
            context: The current run's AgentContext (carries invoker for SSE routing).
            coro: A coroutine, typically `crew.akickoff(inputs=...)`.

        Returns:
            The kickoff's return value (CrewOutput or CrewStreamingOutput).

        Raises:
            Whatever the kickoff raises -- propagated through `future.result()`.
        """

        async def _wrapper() -> Any:
            crewContext.set(context)
            # This kickoff's own metered pool (R113), shut when it ends; work it
            # leaves running finishes, and later work goes to the runner's pool
            pool = self._process.new_executor(thread_name_prefix='crew-kickoff')
            _kickoffPool.set(pool)
            try:
                return await coro
            finally:
                pool.shutdown(wait=False)

        future: Future[Any] = asyncio.run_coroutine_threadsafe(_wrapper(), self._loop)
        return future.result()


# ── Process-wide singleton accessor ───────────────────────────────────────────

_shared_runner: Optional[CrewRunner] = None
_shared_runner_lock = threading.Lock()


def get_shared_runner(process: Any) -> CrewRunner:
    """
    Return the process-wide `CrewRunner`, creating it lazily on first call.

    Also installs the persistent CrewAI event listener (via the lazy import
    of `crewai_listener.ensure_registered`) and the planning patch (via
    `crewai_base._patch_crewai_planning`, which starts its worker through
    `process`) so that callers don't need to do these initialization steps
    separately.  The lazy import of the listener avoids the circular
    dependency that would otherwise exist between this module and
    `crewai_listener.py` (which imports `crewContext` from here).

    Idempotent and thread-safe -- subsequent calls just return the cached
    runner under the fast path.

    Args:
        process: The calling node global's ``self.process``; the first call starts the runner through it.
    """
    global _shared_runner
    if _shared_runner is None:
        with _shared_runner_lock:
            if _shared_runner is None:
                # Lazy import to avoid the crewai_listener -> crewai_runner cycle.
                from .crewai_listener import ensure_registered

                ensure_registered()

                from .crewai_base import _patch_crewai_planning

                _patch_crewai_planning(process)
                _shared_runner = CrewRunner(process)
    return _shared_runner
