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
Pipeline billing hooks called by C++ rocketlib at well-defined lifecycle points.

These four functions are invoked by the C++ engine at task/object boundaries.
Their signatures must not change (they are part of the C++/Python contract).

Lifecycle::

    taskMetricsBegin(taskId)                       # once per task
        taskMetricsObjectBegin(taskId, pipe_id, obj)   # once per object per pipe; the first emits the starting snapshot
        ... node processes the object ...
        taskMetricsObjectEnd(taskId, pipe_id, obj)     # emits >MET* snapshot
    taskMetricsEnd(taskId)                         # emits final >MET* snapshot

The ``>MET*`` protocol emits cumulative metric snapshots to stdout via
``rocketlib.monitorMetrics``.  The parent process (``TaskMetrics``) replaces
its previous snapshot on each report — values are running totals.

Between ``taskMetricsBegin`` and ``taskMetricsEnd`` a snapshot also goes out
every ``CONST_BILLING_REPORT_INTERVAL`` seconds while a request is open, so a
long request (one object for minutes, a child process still running) reaches
the parent's billing report without waiting for its object to end. Each
snapshot carries the engine's own CPU figures (``EngineCpuReader``). The
task's first object sends one before it runs: the parent's starting point
for the engine's CPU, so startup is never charged.
"""

import threading
from typing import Optional

from rocketlib import Entry, debug, monitorMetrics
from rocketlib.process import CHILDREN, ENGINE_POOLS

from ai.constants import CONST_BILLING_REPORT_INTERVAL

from .cpu import EngineCpuReader
from .metrics import metrics


# ============================================================================
# PERIODIC SNAPSHOT
# ============================================================================


class _PeriodicReport:
    """A snapshot every ``interval`` seconds while a request tree is open, on a thread of its own."""

    def __init__(self, interval: float) -> None:
        """
        Args:
            interval: Seconds between snapshots.
        """
        self._interval = interval
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        """Start the snapshot thread, replacing one still running."""
        self.stop()
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._run,
            args=(self._stop,),
            name='rr-metrics-report',
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        """Stop the snapshot thread, if one runs; it sends nothing after this returns."""
        if self._thread is None:
            return
        self._stop.set()
        self._thread.join()
        self._thread = None

    def _run(self, stop: threading.Event) -> None:
        """
        Send a snapshot each interval while a request tree is open, until stopped.

        Args:
            stop: Set to end the loop.
        """
        while not stop.wait(self._interval):
            # Nothing is open: the object-end snapshots already carry everything
            if not metrics.has_open_traces():
                continue
            try:
                # The linked child processes' CPU so far, booked to their requests
                CHILDREN.sample()
                report = metrics.report()
                if report:
                    monitorMetrics(report)
            except Exception as e:
                # A snapshot that fails is retried by the next one
                debug(f'[metrics] Periodic snapshot failed: {e}')


_periodic = _PeriodicReport(CONST_BILLING_REPORT_INTERVAL)


# ============================================================================
# STARTING SNAPSHOT
# ============================================================================

#: Set once the task's starting snapshot has gone out (taskMetricsBegin clears it)
_started = threading.Event()
_start_lock = threading.Lock()


def _send_start_snapshot() -> None:
    """
    Send one snapshot at the task's first object, before any request has worked.

    The pipeline is up (its source is reading) and nothing has run in it
    yet: the engine's CPU in this snapshot is all startup (node globals
    loading models, installing dependencies, warming pools). The parent takes
    it as the point the task's CPU starts from, so startup is never charged.
    An object that begins meanwhile on another thread waits until it is sent.
    """
    if _started.is_set():
        return
    with _start_lock:
        if _started.is_set():
            return
        try:
            report = metrics.report()
            if report:
                monitorMetrics(report)
        except Exception as e:
            # The object runs regardless; the parent then starts from the next snapshot
            debug(f'[metrics] Starting snapshot failed: {e}')
        finally:
            _started.set()


# ============================================================================
# TASK LIFECYCLE HOOKS
# ============================================================================


def taskMetricsBegin(taskId: str):
    """
    Signal beginning of a task in a pipeline.

    Resets all metric accumulators so the new task starts with a clean
    slate, has every snapshot carry the engine's own CPU figures, and starts
    the periodic snapshot.  Called on the main thread by C++ rocketlib.

    Args:
        taskId: Unique identifier for the task.
    """
    # Clear any leftover state from a previous task
    metrics.reset()
    metrics.set_engine_reader(EngineCpuReader())
    _started.clear()
    _periodic.start()


def taskMetricsObjectBegin(taskId: str, pipe_id: int, obj: Entry):
    """
    Signal beginning of an object in a pipeline.

    The task's first object first sends the starting snapshot (startup is
    never charged). Increments the ``requests`` counter to track total
    objects processed. Called on the pipe's instance thread by C++ rocketlib.

    Args:
        taskId: Task identifier.
        pipe_id: Pipe instance identifier.
        obj: The rocketlib Entry being processed.
    """
    # The first object: the engine's CPU so far is startup
    _send_start_snapshot()

    # Count each object entering the pipeline
    metrics.counter('requests', 1)


def taskMetricsObjectEnd(taskId: str, pipe_id: int, obj: Entry):
    """
    Signal end of an object in a pipeline.

    Emits a cumulative ``>MET*`` billing snapshot via ``monitorMetrics``
    so the parent process can track progress.  Called on the pipe's
    instance thread by C++ rocketlib.

    Args:
        taskId: Task identifier.
        pipe_id: Pipe instance identifier.
        obj: The rocketlib Entry that was processed.
    """
    # Build a cumulative snapshot of all metrics collected so far
    report = metrics.report()

    # Emit to parent process via the >MET* stdout protocol
    if report:
        monitorMetrics(report)


def taskMetricsEnd(taskId: str):
    """
    Signal end of a task in a pipeline.

    Stops the periodic snapshot, then emits a final ``>MET*`` billing
    snapshot capturing any metrics accumulated after the last report, with
    the engine's own CPU read afresh. Called on the main thread by C++
    rocketlib.

    Args:
        taskId: Task identifier.
    """
    # No periodic snapshot may follow the final one
    _periodic.stop()

    # Emit final snapshot — captures any trailing metrics, the child
    # processes' CPU so far included; every tree goes out closed, a tree
    # a still-running child holds open included
    # The engine pools end with the engine: their items close (processes end) first
    ENGINE_POOLS.close()
    CHILDREN.sample()
    metrics.close_all_traces()
    # A new reader walks the process tree at once: the final snapshot carries
    # the children's CPU up to now, not as of the last walk (up to a second
    # earlier), which no later snapshot could bring
    metrics.set_engine_reader(EngineCpuReader())
    report = metrics.report()
    if report:
        monitorMetrics(report)
