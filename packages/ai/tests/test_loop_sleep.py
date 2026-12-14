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
        #: How many times the body ran. Kept on the instance rather than returned, because the
        #: loop usually ends by raising and a return value never arrives.
        self.passes = 0

    async def poll(self, limit: int = 100):
        """A loop that waits between passes, as a background monitor does."""
        while self.passes < limit:
            self.passes += 1
            await self.asyncio.sleep(60)
        return self.passes


async def _a_sleeper_somewhere_else():
    """A coroutine with nothing to do with the module under test, which waits once."""
    await asyncio.sleep(0)
    return 'finished'


@pytest.mark.asyncio
async def test_a_waiting_fake_holds_only_the_module_it_is_installed_on():
    """A fake that waits for a gate holds every sleeper when it is installed process-wide.

    This is the hazard in its clearest shape, and the one case of the three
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
            # asyncio.TimeoutError, not the builtin: they are the same class only from 3.11, and
            # this suite runs under older interpreters too
            with pytest.raises(asyncio.TimeoutError):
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
            await module.poll(limit=20)
        # The neighbour got turns while the loop polled, which a non-yielding fake would deny it
        assert ran > 1, 'the fake did not yield: nothing else ran while the loop polled'
    finally:
        beside.cancel()
        with pytest.raises(asyncio.CancelledError):
            await beside


@pytest.mark.asyncio
async def test_break_after_counts_waits_and_then_ends_the_loop():
    """``break_after(n)`` lets n waits through, so a body ending in a wait runs n + 1 times.

    The COUNT is the claim, so the count is what is asserted. Checking only that something was
    raised would pass for ``break_after(0)``, for ``break_after(2)`` and for a fake that raised on
    every call alike — the numbers in the docstring would go unmeasured.
    """
    module = _Module()
    with pytest.MonkeyPatch.context() as scoped:
        patch_module_sleep(scoped, module, break_after(0))
        with pytest.raises(LoopBreak):
            await module.poll()
    assert module.passes == 1, 'break_after(0) lets the body run once'

    module = _Module()
    with pytest.MonkeyPatch.context() as scoped:
        patch_module_sleep(scoped, module, break_after(2, RuntimeError))
        with pytest.raises(RuntimeError):
            await module.poll()
    assert module.passes == 3, 'break_after(2) lets the body run three times'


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


@pytest.mark.asyncio
async def test_the_default_break_survives_a_loop_that_catches_exception():
    """A background loop catches ``Exception`` around its body, so the break must not be one.

    This is why ``LoopBreak`` derives from ``BaseException``. The loops this helper drives are
    background loops, and such a loop wraps its body so that one bad pass does not end it --
    ``_monitor_ttl`` does. An ``Exception`` raised to break the loop is caught by the loop itself:
    the raise ends nothing, the fake never yields, and the loop spins while the test waits for it.
    The failure is a hang, not an assertion, which is the expensive kind.

    Every converted site passes its own type, so none of them met this. The default was the trap,
    for whoever reached for it next.
    """
    module = _Module()

    async def swallows_exceptions(limit: int = 50):
        while module.passes < limit:
            module.passes += 1
            try:
                await module.asyncio.sleep(60)
            except Exception:  # noqa: BLE001 - the whole point: a background loop does this
                pass
        return module.passes

    with pytest.MonkeyPatch.context() as scoped:
        patch_module_sleep(scoped, module, break_after(1))
        # Bounded, so a regression here fails rather than hanging the suite
        with pytest.raises(LoopBreak):
            await asyncio.wait_for(swallows_exceptions(), timeout=5)

    assert module.passes == 2, 'the break should have ended the loop on its second wait'
