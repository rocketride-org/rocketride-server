# =============================================================================
# RocketRide Engine
# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""A DeepAgent run never waits on the worker threads of the run that called it.

The run's LLM and tool calls each hold a worker thread until they return. A
tool may be another agent, whose own run needs workers too. On the node
engine's one shared pool, parent calls waiting on nested runs can hold every
worker, and the nested runs never start. Each run gets a metered pool of its
own instead (``_run_on_own_pool``). These tests run the real ``rocketlib``
process API with every pool cut down to one worker, the shared one and each
run's own, so a nested run that waits on the shared pool, or on one pool every
run reuses, fails at once instead of hanging.
"""

from __future__ import annotations

import asyncio
import importlib
import threading
import time

import pytest

from .._real_langchain import DEEPAGENT_SYMBOLS, load_adapter

process = importlib.import_module('rocketlib.process')

#: Seconds a nested run's call waits for a worker before the test calls it starved
CONST_STARVED_SECONDS = 5.0


@pytest.fixture(scope='module')
def adapter():
    return load_adapter('agent_deepagent/deepagent.py', '_agent_deepagent_run_pool', DEEPAGENT_SYMBOLS)


@pytest.fixture
def one_worker(monkeypatch):
    """Every pool with a single worker: the node engine's shared one (shut down after the test) and each new_executor's."""
    shared = process.MeteredExecutor(max_workers=1)
    monkeypatch.setattr(process, 'METERED_EXECUTOR', shared)
    # The engine's own reference, which self.process submits to (R389)
    monkeypatch.setattr(process, '_EXECUTOR', shared)
    monkeypatch.setattr(
        process.ProcessApi,
        'new_executor',
        lambda self, max_workers=None, thread_name_prefix='rr-process': process.MeteredExecutor(
            max_workers=1, thread_name_prefix=thread_name_prefix
        ),
    )
    yield shared
    shared.shutdown(wait=True)


def test_a_nested_run_does_not_wait_on_the_workers_its_parent_holds(adapter, one_worker):
    """The parent's tool call holds a worker while an agent runs inside it; that agent's calls still get workers."""
    api = process.ProcessApi()

    async def nested() -> str:
        # The nested agent's LLM call, on a worker; bounded, so a starved run fails instead of hanging
        return await asyncio.wait_for(asyncio.to_thread(lambda: 'answer'), timeout=CONST_STARVED_SECONDS)

    async def parent() -> str:
        # The parent's tool call: a worker held until the agent it calls has answered
        return await asyncio.to_thread(adapter._run_on_own_pool, api, nested())

    assert adapter._run_on_own_pool(api, parent()) == 'answer'


def test_a_runs_calls_are_charged_to_the_request_that_started_it(adapter, one_worker, monkeypatch):
    """The run's own pool is still metered: what its workers use is booked to the request current at the run."""
    booked = []
    request = threading.local()

    class _Meter:
        """The current request as a thread's own, as the engine's is per context."""

        def current_request(self):
            return getattr(request, 'id', None)

        def add_time_to(self, trace_id, timers):
            booked.append((trace_id, timers.get('cpu_thread', 0.0)))

        def take_excluded(self):
            return 0.0

    monkeypatch.setattr(process, '_meter', _Meter())
    api = process.ProcessApi()

    def work() -> None:
        # Enough CPU to read on a coarse thread clock
        until = time.thread_time() + 0.05
        while time.thread_time() < until:
            pass

    async def run() -> None:
        await asyncio.to_thread(work)

    request.id = 31
    try:
        adapter._run_on_own_pool(api, run())
    finally:
        request.id = None

    assert booked and all(trace_id == 31 for trace_id, _ in booked)
    assert sum(ms for _, ms in booked) >= 30.0
