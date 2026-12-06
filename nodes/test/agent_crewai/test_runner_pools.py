# =============================================================================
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
Nested CrewAI kickoffs never run the runner's workers dry (R113): each kickoff has a metered pool of its own.

A crew called as another crew's tool blocks a worker of its caller's pool on
the nested kickoff (``CrewAgent._run`` -> ``runner.submit`` -> ``future.result()``),
while the nested crew's own LLM call needs a worker (``asyncio.to_thread``).
With one pool for every kickoff, enough concurrent nested kickoffs held every
worker and the engine hung every CrewAI request. The runner loads from
``nodes/src`` by file path, as the listener test loads it; the real rocketlib
``ProcessApi`` makes its pools, forced small so the case needs few kickoffs.
No crewai import: the coroutines do what a crew's ``akickoff`` does on the
runner loop.
"""

from __future__ import annotations

import asyncio
import importlib.util
import sys
import threading
import time
import types
from pathlib import Path
from typing import Any, List

import pytest

from rocketlib import process

_NODE_DIR = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'agent_crewai'
_PKG = 'agent_crewai_runner_pools_under_test'

#: The workers each pool gets: small, so two concurrent nested kickoffs fill one pool.
POOL_SIZE = 2


class _SmallPools(process.ProcessApi):
    """The node's ``self.process``, every pool it makes forced to ``POOL_SIZE`` workers."""

    def new_executor(self, max_workers: Any = None, thread_name_prefix: str = 'rr-process') -> Any:
        return super().new_executor(max_workers=POOL_SIZE, thread_name_prefix=thread_name_prefix)


@pytest.fixture
def runner_module(monkeypatch: pytest.MonkeyPatch) -> Any:
    """``crewai_runner`` loaded by file path under a package whose ``__init__`` never runs."""
    package = types.ModuleType(_PKG)
    package.__path__ = [str(_NODE_DIR)]
    monkeypatch.setitem(sys.modules, _PKG, package)
    spec = importlib.util.spec_from_file_location(f'{_PKG}.crewai_runner', _NODE_DIR / 'crewai_runner.py')
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, f'{_PKG}.crewai_runner', module)
    spec.loader.exec_module(module)
    return module


def _nested_kickoffs(runner: Any, outer_kickoffs: int, timeout: float) -> List[str]:
    """Run ``outer_kickoffs`` concurrent crews whose tool is another crew; the answers that came back in time."""
    loop = runner._loop

    async def inner_crew() -> str:
        # The nested crew's LLM call (HostInvokeLLM.acall)
        return await asyncio.to_thread(lambda: 'llm answer')

    # The outer crews' tool calls are in flight together; the barrier makes the overlap certain
    together = threading.Barrier(outer_kickoffs, timeout=2.0)

    def host_tool_run() -> str:
        # HostTool._run -> run_agent of a nested CrewAI agent: blocks this worker on the nested kickoff
        try:
            together.wait()
        except threading.BrokenBarrierError:
            pass
        return runner.submit(None, inner_crew())

    async def outer_crew() -> str:
        # The outer crew's tool call (CrewStructuredTool.ainvoke)
        return await loop.run_in_executor(None, host_tool_run)

    answers: List[str] = []
    threads = [
        threading.Thread(target=lambda: answers.append(runner.submit(None, outer_crew())), daemon=True)
        for _ in range(outer_kickoffs)
    ]
    for thread in threads:
        thread.start()
    deadline = time.monotonic() + timeout
    for thread in threads:
        thread.join(max(0.0, deadline - time.monotonic()))
    return answers


def test_nested_kickoffs_that_fill_a_pool_all_finish(runner_module):
    """As many concurrent nested kickoffs as a pool has workers: each answers.

    Before: the outer tool calls held both workers of the runner's one pool,
    each waiting on a nested kickoff whose LLM call needed a worker of that
    same pool, and none ever answered (a deadlock).
    """
    runner = runner_module.CrewRunner(_SmallPools())

    answers = _nested_kickoffs(runner, outer_kickoffs=POOL_SIZE, timeout=20.0)

    assert answers == ['llm answer'] * POOL_SIZE


def test_more_nested_kickoffs_than_workers_all_finish(runner_module):
    """Twice as many as one pool's workers: each kickoff's pool is its own, so none waits on another's."""
    runner = runner_module.CrewRunner(_SmallPools())

    answers = _nested_kickoffs(runner, outer_kickoffs=2 * POOL_SIZE, timeout=20.0)

    assert answers == ['llm answer'] * (2 * POOL_SIZE)


def test_work_a_finished_kickoff_leaves_runs_on_the_runners_pool(runner_module):
    """A kickoff's pool is shut when it ends; executor work its context submits later still runs."""
    runner = runner_module.CrewRunner(_SmallPools())
    left: List[Any] = []

    async def kickoff() -> str:
        # A task the kickoff starts and leaves running: it keeps the kickoff's context
        async def later() -> str:
            await asyncio.sleep(0.05)
            return await asyncio.to_thread(lambda: 'later')

        left.append(asyncio.ensure_future(later()))
        return 'done'

    assert runner.submit(None, kickoff()) == 'done'
    assert asyncio.run_coroutine_threadsafe(asyncio.wait_for(left[0], 10.0), runner._loop).result(15.0) == 'later'
