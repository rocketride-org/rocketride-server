# =============================================================================
# RocketRide Engine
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

"""Drive one module's background loop without stopping the clock for everything else.

A test that wants a forever-loop to run a pass or two patches the sleep the loop waits on. Done
the obvious way it reaches far further than the loop:

.. code-block:: python

    monkeypatch.setattr(ts_mod.asyncio, 'sleep', fake)  # DO NOT

``ts_mod.asyncio`` is not a copy of asyncio, it IS the module, so that line replaces
``asyncio.sleep`` for every coroutine in the process. Two things follow, both shown in
``test_loop_sleep.py`` against the process-wide alternative rather than asserted:

* a fake written as ``async def f(_delay): ...`` never awaits anything, so it is not a suspension
  point: a loop polling through it spins where it used to wait, and nothing else on the event loop
  gets a turn until that loop ends;
* **a fake that waits is the wait of every coroutine in the process.** This is the one that can
  hang. A fake held open on a gate until the test opens it -- the restart backoff in
  ``test_task_engine_sharing.py`` -- holds any sleeper anywhere, on a gate it has never heard of,
  for as long as the test keeps it shut.

A note on what this is NOT. It is not known to be the cause of
``test_monitor_ttl_ages_a_silent_task`` hanging under load, and the first version of this module
said it was. The argument was that a stranger spends the pass a counting fake is counting and
takes the raise; it does not hold, because once a counting fake's count is spent it raises for
every caller, which makes the loop under test end sooner rather than never. That hang is still
unexplained and its row is still open.

What this module does instead is replace the module-under-test's *view* of asyncio:

.. code-block:: python

    patch_module_sleep(monkeypatch, ts_mod, break_after(1))

Only code reading ``asyncio`` through that module's globals sees the fake, which is exactly the
code whose loop is being driven -- including its own background tasks, since they resolve the name
the same way. Every other module, and pytest's own machinery, keeps the real one.

The fakes here always yield through the real ``asyncio.sleep(0)`` before returning, so a loop that
polls still gives the event loop its turn.
"""

from __future__ import annotations

import asyncio
from typing import Any, Callable, Coroutine, Optional, Type

#: The real one, captured at import: a fake must not yield through whatever is patched in later.
_REAL_SLEEP = asyncio.sleep


class LoopBreak(BaseException):
    """Raised out of a patched sleep to end a loop that would otherwise run forever.

    A **BaseException**, and that is the whole point of it. The loops this drives are background
    loops, and a background loop catches ``Exception`` around its body so that one bad pass does
    not end it -- ``_monitor_ttl`` does exactly that. An ``Exception`` raised to break such a loop
    is swallowed by the loop itself: the raise does not end anything, the fake never yields, and
    the loop spins instead of stopping. The test then hangs rather than failing.

    Every site converted so far passes its own type, so none of them met this; the default was the
    trap, for whoever used it next.

    It deliberately does not inherit from ``asyncio.CancelledError`` either, which a loop may catch
    as part of its own shutdown and swallow for the same reason.
    """


class _AsyncioWithSleep:
    """asyncio, with ``sleep`` replaced: everything else is forwarded to the real module.

    Only the module this is installed on sees it, which is the whole point -- the reach of the
    patch is the reach of the code under test.
    """

    def __init__(self, sleep: Callable[..., Coroutine[Any, Any, Any]]) -> None:
        # An instance attribute, so ordinary lookup finds it and __getattr__ is never asked
        self.sleep = sleep

    def __getattr__(self, name: str) -> Any:
        """Everything that is not ``sleep``, from the real asyncio."""
        return getattr(asyncio, name)


def patch_module_sleep(monkeypatch, module, sleep: Callable[..., Coroutine[Any, Any, Any]]) -> None:
    """Make ``module``'s ``asyncio.sleep`` be ``sleep``, for that module alone.

    Args:
        monkeypatch: the test's fixture; the patch is undone when it goes out of scope.
        module: the module whose loop is under test -- the one that does ``import asyncio`` and
            then ``await asyncio.sleep(...)``.
        sleep: the coroutine function to use in its place. The builders below cover the usual
            shapes; a test with its own needs (a gate to hold the sleep open, a recorder for the
            delays asked for) passes its own.
    """
    monkeypatch.setattr(module, 'asyncio', _AsyncioWithSleep(sleep))


def break_after(passes: int, exception: Type[BaseException] = LoopBreak) -> Callable:
    """A sleep that lets ``passes`` waits through and then raises, ending the loop.

    Counted in WAITS, not in passes of the body, because that is what the loop reaches: a loop
    whose body ends in a wait runs its body ``passes + 1`` times, the last run ending in the raise.
    So ``break_after(0)`` lets the body run once and raises on its first wait, and
    ``break_after(1)`` lets it run twice with one completed wait between -- which is what a fake
    that counted and raised on the second call always did.

    The count belongs to this fake alone, and the fake is only reachable from the module it was
    installed on, so nothing else in the event loop can spend a pass that the test is counting on.
    """
    seen = {'n': 0}

    async def _sleep(_delay: Optional[float] = None) -> None:
        seen['n'] += 1
        if seen['n'] > passes:
            raise exception()
        # Still a suspension point: a loop that polls must not become a spin
        await _REAL_SLEEP(0)

    return _sleep


def instantly(record: Optional[list] = None) -> Callable:
    """A sleep that returns at once, optionally recording each delay it was asked for.

    For a test whose subject is what the code does between waits rather than how long it waits.
    It yields, so the loop it runs in can still be interleaved with anything else.
    """

    async def _sleep(delay: Optional[float] = None) -> None:
        if record is not None:
            record.append(delay)
        await _REAL_SLEEP(0)

    return _sleep
