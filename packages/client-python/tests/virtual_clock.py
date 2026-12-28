# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""A clock the test owns: it moves only when the event loop has nothing left to run.

A sleep then costs no real time and always ends after everything that was ready before it, however slow the machine
is. Only for code that waits for nothing outside the loop: a thread or a socket gets no real time to answer.
"""

from __future__ import annotations

import asyncio
import selectors
from typing import Any, Coroutine, List, Optional, Tuple
from unittest import mock

#: Loop turns and clock reads in a row, the clock standing still, before the test fails: code that spins never waits
_MAX_STEPS = 10_000


class VirtualClock:
    """The event loop's time and a ``time.time()`` to go with it, both moved by the loop's own waits."""

    def __init__(self, start: float) -> None:
        self.start = start
        # Apart from `start`: added to an epoch time, the loop's 1 ns timer tolerance is lost and a due timer never runs
        self.elapsed = 0.0
        self._steps = 0

    def time(self) -> float:
        """The current time: stands in for ``time.time()`` where this clock is patched in as ``time``."""
        self.step()
        return self.start + self.elapsed

    def advance(self, seconds: float) -> None:
        """Move the clock on."""
        self.elapsed += seconds
        self._steps = 0

    def step(self) -> None:
        """Count one loop turn or clock read, and fail code that makes too many without waiting."""
        self._steps += 1
        if self._steps > _MAX_STEPS:
            self._steps = 0  # the loop's own cleanup still has to run
            raise AssertionError(f'the code never waits: {_MAX_STEPS} steps and the clock did not move')

    def run(self, main: Coroutine[Any, Any, Any]) -> Any:
        """``asyncio.run(main)`` on this clock."""
        with mock.patch('asyncio.events.new_event_loop', lambda: _Loop(self)):
            return asyncio.run(main)


class _Selector(selectors.DefaultSelector):
    """Never waits: with nothing ready it moves the clock by the time it was asked to wait."""

    def __init__(self, clock: VirtualClock) -> None:
        super().__init__()
        self._clock = clock

    def select(self, timeout: Optional[float] = None) -> List[Tuple[selectors.SelectorKey, int]]:
        ready = super().select(0)
        if ready or timeout == 0:
            self._clock.step()
            return ready
        if timeout is None:
            raise AssertionError('nothing is left to run: the test waits for something that never comes')
        self._clock.advance(timeout)
        return ready


class _Loop(asyncio.SelectorEventLoop):
    """An event loop whose timers follow the clock."""

    def __init__(self, clock: VirtualClock) -> None:
        self._clock = clock
        super().__init__(_Selector(clock))
        # Windows' 15.6 ms would run a shorter sleep's end before what is ready
        self._clock_resolution = 1e-9

    def time(self) -> float:
        return self._clock.elapsed
