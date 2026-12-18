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

"""A step that burns CPU on its own thread and waits halfway, so a test can read what was booked while it ran.

A running step must weigh in every snapshot, not only in the one after it ends. A test starts ``work`` on
the path it checks (a request step, a pool item), reads the booked figure while the step waits, lets the
step finish and reads again.
"""

import threading
import time
from typing import Callable, Tuple


def burn(seconds: float) -> None:
    """Burn CPU on the calling thread for about ``seconds`` of its own CPU time."""
    until = time.thread_time() + seconds
    while time.thread_time() < until:
        pass


def run_long_step(
    start: Callable[[Callable[[], None]], Callable[[], None]], read: Callable[[], float]
) -> Tuple[float, float, float]:
    """
    Run a step that burns 300 ms, waits until it has been read, then burns 100 ms more.

    Args:
        start: Starts the step's work on the path under test; returns what waits for it to end.
        read: The ``cpu_thread`` booked to the step's request so far (ms).

    Returns:
        What was booked while the step waited, what was booked once it ended, and the step's own thread CPU (ms).
    """
    burnt, release = threading.Event(), threading.Event()
    own = []

    def work() -> None:
        started = time.thread_time()
        burn(0.3)
        burnt.set()
        assert release.wait(30)
        burn(0.1)
        own.append((time.thread_time() - started) * 1000.0)

    join = start(work)
    try:
        assert burnt.wait(30)
        running = read()
    finally:
        release.set()
        join()
    return running, read(), own[0]


def assert_booked_once(final: float, own: float) -> None:
    """The step's CPU once: what a snapshot took while it ran plus what its end booked, to the clock's tick."""
    assert own - 20.0 <= final <= own + 40.0


def another_thread_reads_cpu() -> bool:
    """Whether a thread's CPU can be read from another thread here: where not, a step books it at its end only."""
    from rocketlib import process

    return process._clock_of_this_thread() is not None
