"""Tests for ai.common.utils.run_sync."""

from __future__ import annotations

import asyncio
import contextvars

import pytest


from ai.common.utils import run_sync


async def _add_async(a: int, b: int) -> int:
    await asyncio.sleep(0)
    return a + b


async def _raise_error() -> None:
    await asyncio.sleep(0)
    raise ValueError('boom')


def test_run_sync_without_running_loop() -> None:
    """run_sync executes a coroutine when no event loop is running in the caller thread."""
    result = run_sync(_add_async(2, 3))
    assert result == 5


def test_run_sync_with_running_loop() -> None:
    """run_sync executes a coroutine when the caller thread already drives an active loop."""

    async def _caller() -> int:
        return run_sync(_add_async(10, 20))

    result = asyncio.run(_caller())
    assert result == 30


def test_run_sync_propagates_exceptions() -> None:
    """Exceptions raised inside the coroutine propagate to the caller in both loop modes."""
    with pytest.raises(ValueError, match='boom'):
        run_sync(_raise_error())

    async def _caller_raises() -> None:
        run_sync(_raise_error())

    with pytest.raises(ValueError, match='boom'):
        asyncio.run(_caller_raises())


def test_run_sync_preserves_contextvars() -> None:
    """run_sync preserves caller ContextVar values in both direct and worker-thread modes."""
    var: contextvars.ContextVar[str] = contextvars.ContextVar('test_var', default='unset')

    async def _read_var() -> str:
        await asyncio.sleep(0)
        return var.get()

    token = var.set('scoped-value')
    try:
        assert run_sync(_read_var()) == 'scoped-value'

        async def _caller() -> str:
            return run_sync(_read_var())

        assert asyncio.run(_caller()) == 'scoped-value'
    finally:
        var.reset(token)
