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

"""
The node engine's own CPU figures, for the ``engine`` block of each metrics snapshot.

Both are running totals in milliseconds, read from the operating system's
own counters, which only advance while a thread is on a CPU:

- ``children_cpu_ms``: every child process the engine has started, live or
  exited. An exited child's CPU is in the engine's children counters once
  it has been reaped (``os.times``); a live child's is its own running
  total, with its descendants'. A child's total moves from the live read to
  the children counters at the moment it is reaped, so each CPU-second is
  counted once. Reaped CPU is read first, so a child reaped between the two
  reads is missed by that read and found by the next: the total can dip for
  one read, and never counts a child twice.
- ``busy_cpu_ms``: the engine process's own CPU while at least one pipe was
  open, from the engine's pipe counter (``rocketlib.busyCpuMs``). Absent
  until the engine provides the counter.

On Windows the children counters stay zero, so an exited child's CPU is not
counted there.
"""

import os
import threading
import time
from typing import Callable, Dict, Optional

import psutil


# ============================================================================
# CONSTANTS
# ============================================================================

#: The shortest gap between two reads of the process tree; snapshots taken in
#: between reuse the last read (a snapshot goes out at every object's end)
CONST_ENGINE_CPU_READ_SECONDS = 1.0


# ============================================================================
# READS
# ============================================================================


def subtree_cpu_ms(pid: int) -> Optional[float]:
    """
    The CPU a live process and its live descendants have used, including the descendants they reaped.

    Args:
        pid: The process.

    Returns:
        Milliseconds, or None when the process is gone or cannot be read.
    """
    # Step 1: the process and every live descendant
    try:
        root = psutil.Process(pid)
        processes = [root] + root.children(recursive=True)
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return None

    # Step 2: each one's running total, with the descendants it has reaped
    total = 0.0
    for process in processes:
        try:
            times = process.cpu_times()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
        total += (
            times.user + times.system + getattr(times, 'children_user', 0.0) + getattr(times, 'children_system', 0.0)
        )
    return total * 1000.0


def children_cpu_ms() -> float:
    """
    The CPU every child process of this process has used, live or exited.

    Returns:
        Milliseconds, a running total.
    """
    # Step 1: the children already reaped (read first: see the module notes)
    times = os.times()
    total = (times.children_user + times.children_system) * 1000.0

    # Step 2: the children still running, each with its own descendants
    try:
        children = psutil.Process().children()
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        children = []
    for child in children:
        total += subtree_cpu_ms(child.pid) or 0.0
    return total


def busy_cpu_ms() -> Optional[float]:
    """
    The engine process's own CPU while at least one pipe was open.

    Returns:
        Milliseconds, a running total, or None when the engine does not
        provide the counter.
    """
    try:
        import rocketlib
    except ImportError:
        return None
    reader = getattr(rocketlib, 'busyCpuMs', None)
    return float(reader()) if reader is not None else None


# ============================================================================
# ENGINE BLOCK
# ============================================================================


class EngineCpuReader:
    """
    Reads the snapshot's ``engine`` block, at most once per ``CONST_ENGINE_CPU_READ_SECONDS``.

    Snapshots go out at every object's end; walking the process tree for each
    would cost more than the figures are worth, so a read within the gap
    returns the previous one. Both figures are running totals, so a reused
    read is only late, never wrong.
    """

    def __init__(
        self,
        min_gap: float = CONST_ENGINE_CPU_READ_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """
        Args:
            min_gap: Seconds between two reads of the process tree.
            clock: A monotonic clock (injectable for tests).
        """
        self._min_gap = min_gap
        self._clock = clock
        self._lock = threading.Lock()
        self._last_read: Optional[float] = None
        self._block: Dict[str, float] = {}

    def __call__(self) -> Dict[str, float]:
        """
        The engine block for a snapshot.

        Returns:
            ``{'children_cpu_ms': ms}``, with ``'busy_cpu_ms': ms`` when the
            engine provides its pipe counter.
        """
        with self._lock:
            now = self._clock()
            if self._last_read is None or now - self._last_read >= self._min_gap:
                block: Dict[str, float] = {'children_cpu_ms': children_cpu_ms()}
                busy = busy_cpu_ms()
                if busy is not None:
                    block['busy_cpu_ms'] = busy
                self._block = block
                self._last_read = now
            return dict(self._block)
