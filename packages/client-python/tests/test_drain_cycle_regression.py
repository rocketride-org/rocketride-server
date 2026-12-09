# MIT License
#
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""Regression tests for the disconnect-cycle bug.

The bug manifests as
  RecursionError: maximum recursion depth exceeded
inside _GatheringFuture.cancel during shutdown / cancellation. Root cause is
a cycle in asyncio's await graph formed when a handler awaits the transport
disconnect while it is itself a member of _message_tasks.

test_drain_cycle_does_not_recurse builds the smallest task graph that
exhibits the cycle. Pinned by Fix A: `_drain_message_tasks` must filter out
tasks whose await-chain reaches the drainer.
"""

import asyncio

import pytest

from rocketride.core.transport_websocket import TransportWebSocket


async def test_drain_cycle_does_not_recurse():
    """A handler awaiting transport.disconnect() must not deadlock or recurse.

    Pre-fix: _drain_message_tasks gathers over _message_tasks without
    excluding the task that is awaiting the drainer. The structure
    X -> Y -> G -> X forms; cancellation walks it until RecursionError.

    Post-Fix-A: the drain filters X out of `pending`; gather is empty;
    Y returns; X resumes; everything completes within milliseconds.
    """
    transport = TransportWebSocket()
    transport._connected = True
    transport._websocket = object()  # any truthy placeholder

    async def handler():
        await transport.disconnect()

    X = asyncio.create_task(handler())
    transport._message_tasks.add(X)
    X.add_done_callback(transport._on_message_task_done)

    # Poll for completion. Avoid asyncio.wait_for here: when the cycle deadlocks
    # the task, wait_for's own cancel-on-timeout walks the same cycle and can
    # itself wedge — making the test hang at the harness-level timeout instead
    # of failing cleanly.
    for _ in range(40):  # 40 * 0.05s = 2.0s budget
        if X.done():
            # Surface any exception X raised (e.g., RecursionError from the cycle).
            X.result()
            return
        await asyncio.sleep(0.05)

    pytest.fail('drain did not complete within 2s — self-await cycle deadlocked')
