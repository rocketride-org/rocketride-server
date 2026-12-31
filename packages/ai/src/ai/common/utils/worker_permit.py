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
A permit held until the worker thread that uses it exits, even when its caller is cancelled.

A caller takes a permit (a semaphore slot, a lock) and runs blocking work on
the executor. When the caller is cancelled the thread keeps running, so
releasing the permit then would let more work in than the permit allows.
``WorkerPermit.run`` shields the thread's future; on a cancel or error while
the thread still runs, the release is handed to the thread, which makes it
when it exits. The caller's own ``finally`` calls ``release_unless_handed``.
"""

import asyncio
from typing import Any, Callable


class WorkerPermit:
    """
    One permit, released once, by its caller or by the worker thread it was handed to.

    Args:
        release: Releases the permit. Called at most once.
    """

    def __init__(self, release: Callable[[], None]) -> None:
        """Hold ``release`` until ``release`` or ``release_unless_handed`` makes it."""
        self._release = release
        self._released = False
        self.handed_to_worker = False

    def release(self) -> None:
        """Release the permit, once; later calls do nothing."""
        if self._released:
            return
        self._released = True
        self._release()

    def release_unless_handed(self) -> None:
        """Release the permit unless a worker thread still running holds it (it releases on exit)."""
        if not self.handed_to_worker:
            self.release()

    async def run(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        """
        Run ``fn(*args, **kwargs)`` on the default executor, keeping the permit until the thread exits.

        Returns:
            What ``fn`` returned.

        Raises:
            Exception: What ``fn`` raised; a cancel of the caller is raised at once, the thread running on.
        """
        loop = asyncio.get_running_loop()
        worker_done = False

        def _on_worker_exit() -> None:
            nonlocal worker_done
            worker_done = True
            if self.handed_to_worker:
                self.release()

        def _wrapped() -> Any:
            try:
                return fn(*args, **kwargs)
            finally:
                if not loop.is_closed():
                    try:
                        loop.call_soon_threadsafe(_on_worker_exit)
                    except RuntimeError:
                        pass

        fut = loop.run_in_executor(None, _wrapped)
        try:
            return await asyncio.shield(fut)
        except BaseException:
            if not worker_done:
                self.handed_to_worker = True
            raise
