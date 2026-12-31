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

"""WorkerPermit: a permit kept until the worker thread that uses it exits, even when its caller is cancelled."""

import asyncio
import threading

import pytest

from ai.common.utils.worker_permit import WorkerPermit


async def _wait_for(predicate, seconds=5.0):
    """Poll ``predicate`` on the loop until it is true or ``seconds`` pass."""
    for _ in range(int(seconds / 0.01)):
        if predicate():
            return True
        await asyncio.sleep(0.01)
    return predicate()


@pytest.mark.asyncio
async def test_a_finished_call_leaves_the_release_to_the_caller():
    """A call that returns hands nothing to the worker: the caller's release_unless_handed releases, once."""
    released = []
    permit = WorkerPermit(lambda: released.append(1))
    assert await permit.run(lambda a, b=0: a + b, 2, b=3) == 5
    assert permit.handed_to_worker is False
    assert released == []
    permit.release_unless_handed()
    permit.release_unless_handed()
    permit.release()
    assert released == [1]


@pytest.mark.asyncio
async def test_a_cancelled_caller_hands_the_release_to_the_running_thread():
    """Cancelled while the thread runs: the caller's release does nothing; the thread releases as it exits."""
    released = []
    entered = threading.Event()
    gate = threading.Event()
    permit = WorkerPermit(lambda: released.append(1))

    def work():
        entered.set()
        gate.wait(timeout=5.0)

    caller = asyncio.create_task(permit.run(work))
    assert await asyncio.to_thread(entered.wait, 5.0)
    caller.cancel()
    with pytest.raises(asyncio.CancelledError):
        await caller
    assert permit.handed_to_worker is True
    permit.release_unless_handed()
    assert released == []

    gate.set()
    assert await _wait_for(lambda: released == [1])


@pytest.mark.asyncio
async def test_an_error_in_the_thread_is_raised_and_the_caller_releases():
    """An error the function raises reaches the caller; the thread has exited, so the caller still releases."""
    released = []
    permit = WorkerPermit(lambda: released.append(1))

    def fail():
        raise ValueError('boom')

    with pytest.raises(ValueError, match='boom'):
        await permit.run(fail)
    # The thread's exit callback may not have run yet when the error reaches the caller
    await asyncio.sleep(0.05)
    permit.release_unless_handed()
    await asyncio.sleep(0.05)
    assert released == [1]
