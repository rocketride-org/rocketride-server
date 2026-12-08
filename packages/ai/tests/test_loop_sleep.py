# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""What ``tests.loop_sleep`` promises: a fake wait reaches one module, and still yields.

Both claims are shown against the alternative rather than asserted, because the alternative is
what the node tests did until now: installing the fake on the asyncio module itself.
"""

import asyncio

import pytest

from tests.loop_sleep import LoopBreak, break_after, instantly, patch_module_sleep


class _Module:
    """Stands in for a module that does ``import asyncio`` and waits through it."""

    def __init__(self):
        self.asyncio = asyncio

    async def poll(self, passes: int = 100):
        """A loop that waits between passes, as a background monitor does."""
        seen = 0
        while seen < passes:
            seen += 1
            await self.asyncio.sleep(60)
        return seen


async def _a_sleeper_somewhere_else():
    """A coroutine with nothing to do with the module under test, which waits once."""
    await asyncio.sleep(0)
    return 'finished'


@pytest.mark.asyncio
async def test_a_waiting_fake_holds_only_the_module_it_is_installed_on():
    """A fake that waits for a gate holds every sleeper when it is installed process-wide.

    This is the hazard in the clearest shape I can put it, and it is the one case of the three
    that can really hang: a test fake that does not return until the test lets it (the restart
    backoff held open on a gate) becomes, under a patch of the asyncio module, the wait of every
    coroutine in the process. A sleeper that has nothing to do with the module under test is then
    held by a gate it has never heard of, for as long as the test keeps it shut.

    Both halves run here, bounded, so neither can hang the suite: process-wide, the unrelated
    sleeper does not finish inside half a second; module-scoped, the same fake leaves it alone.
    """
    gate = asyncio.Event()

    async def held(_delay=None):
        await gate.wait()

    try:
        # Installed on asyncio itself: the stranger is held too
        with pytest.MonkeyPatch.context() as process_wide:
            process_wide.setattr(asyncio, 'sleep', held)
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(_a_sleeper_somewhere_else(), timeout=0.5)

        # Installed on the module: the same fake, and the stranger is untouched
        module = _Module()
        with pytest.MonkeyPatch.context() as scoped:
            patch_module_sleep(scoped, module, held)
            assert await asyncio.wait_for(_a_sleeper_somewhere_else(), timeout=5) == 'finished'
    finally:
        gate.set()


@pytest.mark.asyncio
async def test_the_fake_still_yields_so_a_polling_loop_can_be_interleaved():
    """A fake that returns without awaiting anything stops the loop it runs in from yielding.

    The fakes written by hand were ``async def f(_delay): ...`` with nothing awaited, which is not
    a suspension point: a loop polling through one spins where it used to wait, and nothing else
    on the event loop gets a turn until the loop ends. ``break_after`` and ``instantly`` wait on
    the real ``asyncio.sleep(0)`` before returning, so the loop still interleaves.
    """
    module = _Module()
    ran = 0

    async def neighbour():
        nonlocal ran
        while True:
            ran += 1
            await asyncio.sleep(0)

    beside = asyncio.ensure_future(neighbour())
    try:
        with pytest.MonkeyPatch.context() as scoped:
            patch_module_sleep(scoped, module, instantly())
            await module.poll(passes=20)
        # The neighbour got turns while the loop polled, which a non-yielding fake would deny it
        assert ran > 1, 'the fake did not yield: nothing else ran while the loop polled'
    finally:
        beside.cancel()
        with pytest.raises(asyncio.CancelledError):
            await beside


@pytest.mark.asyncio
async def test_break_after_counts_waits_and_then_ends_the_loop():
    """``break_after(n)`` lets n waits through, so a body ending in a wait runs n + 1 times."""
    module = _Module()
    with pytest.MonkeyPatch.context() as scoped:
        patch_module_sleep(scoped, module, break_after(0))
        with pytest.raises(LoopBreak):
            await module.poll()

    module = _Module()
    with pytest.MonkeyPatch.context() as scoped:
        patch_module_sleep(scoped, module, break_after(2, RuntimeError))
        with pytest.raises(RuntimeError):
            await module.poll()


@pytest.mark.asyncio
async def test_the_shim_is_asyncio_in_every_other_respect():
    """Only ``sleep`` is replaced; a module that reads anything else through it is unaffected."""
    module = _Module()
    with pytest.MonkeyPatch.context() as scoped:
        patch_module_sleep(scoped, module, instantly())
        assert module.asyncio.Event is asyncio.Event
        assert module.asyncio.get_event_loop is asyncio.get_event_loop
        assert module.asyncio.sleep is not asyncio.sleep
    # And the real one was never touched
    assert asyncio.sleep.__module__ == 'asyncio.tasks'
