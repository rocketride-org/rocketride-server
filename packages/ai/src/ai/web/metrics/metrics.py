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
Metrics collection singleton for pipeline billing and monitoring.

Provides a flat, thread-safe metrics accumulator.  Multiple pipe threads
can call ``timer()``, ``add_time()``, ``counter()``, and ``event()``
concurrently — each method acquires the lock only briefly.

Accumulated metrics are emitted to the parent process via the ``>MET*``
stdout protocol (see ``taskhook.py``).  The parent replaces its snapshot
on each report, so values here are cumulative totals for the current task.

Architecture:
    - One subprocess = one task.  No task_id tracking needed.
    - Timers store accumulated milliseconds as floats.
    - Counters store accumulated integer values.
    - Events store structured dicts (e.g. llamaparse page counts).
    - All mutations are protected by a single threading.Lock.
    - The request a piece of work belongs to is a context variable
      (``set_current_trace`` / ``current_trace``): asyncio carries it into
      tasks and callbacks, ``asyncio.to_thread`` and ``copy_context`` carry
      it into threads, so everything booked while it is set lands in that
      request's bucket as well as the totals.
    - ``timer()`` captures perf_counter locally; only touches shared
      state under the lock on exit — safe for concurrent pipe threads.
    - ``add_time()`` accepts a dict of timer values, used by ModelClient
      to record server-reported perf counters in a single lock acquisition.
    - ``report()`` returns a snapshot (shallow copies) without clearing.

Usage:
    Local mode (wrapper times inference locally)::

        t0 = time.perf_counter()
        preprocessed = Loader.preprocess(model, inputs, metadata)
        t_pre = (time.perf_counter() - t0) * 1000

        t0 = time.perf_counter()
        raw_output = Loader.inference(model, preprocessed, metadata)
        t_gpu = (time.perf_counter() - t0) * 1000

        t0 = time.perf_counter()
        results = Loader.postprocess(model, raw_output, len(inputs), fields)
        t_post = (time.perf_counter() - t0) * 1000

        # Keys match model server's build_dap_result() perf dict
        metrics.add_time(
            {
                'gpu_preprocess': t_pre,
                'gpu_compute': t_gpu,
                'gpu_postprocess': t_post,
                'gpu_queue_wait': 0,
                'gpu_memory': model_gpu_gb(model) * inference_sec,
            }
        )
        metrics.counter('gpu_inference_count', 1)

    Model server mode (ModelClient records server-reported perf)::

        # In ModelClient.send_command(), after receiving response:
        perf = body.get('perf')
        if perf:
            metrics.add_time(perf)

    Node-level (nodes report what they own)::

        metrics.counter('pages', page_count)
        metrics.event({'llamaparse_pages': 10, 'mode': 'precise'})
"""

import threading
import time
from collections import deque
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Callable, Dict, Optional


# ============================================================================
# CONSTANTS
# ============================================================================

#: How many delivered request trees are remembered, so a late booking for one
#: (a thread or child that outlived its request by many requests)
#: is kept out of a bucket that would otherwise be created again and never close
CONST_DELIVERED_TRACES = 65536

#: The only timers ``add_time_to`` books onto a named request tree: the CPU of
#: a request's child processes and of its threads' stopwatches, which
#: ``rocketlib.process`` measures outside the request's own context. Any other
#: key named onto a tree goes to the engine totals alone, attributed to nobody,
#: so no node can book work onto another caller's request through it
CONST_TRACE_TIMERS = frozenset({'cpu_child', 'cpu_thread'})


# ============================================================================
# METRICS MANAGER
# ============================================================================


class MetricsManager:
    """
    Thread-safe metrics accumulator for a single subprocess task.

    One subprocess = one task.  The parent process knows which task
    owns the ``>MET*`` output, so no task_id tracking is needed here.

    Attributes:
        _timers: Accumulated milliseconds per named timer (e.g. 'gpu').
        _counters: Accumulated integer values per named counter.
        _events: List of structured event dicts.
        _lock: Threading lock protecting all shared state.
    """

    def __init__(self):
        """Initialize empty accumulators and the thread lock."""
        # Timer accumulators — values are cumulative milliseconds
        self._timers: Dict[str, float] = {}

        # Counter accumulators — values are cumulative integers
        self._counters: Dict[str, int] = {}

        # Event log — list of structured dicts, appended in order
        self._events: list = []

        # Single lock protects all three collections
        self._lock = threading.Lock()
        # Per REQUEST TREE (plan 8.2): the same timers and counters, bucketed by
        # the engine's bare traceId, so the host attributes each request's work
        # to the control that owns it. A bucket is marked closed at putPipe and
        # leaves with the next snapshot (one-shot delivery of its final state).
        self._traces: Dict[int, Dict[str, Any]] = {}
        # The request tree the current work belongs to (data_conn sets it
        # around each step of a binding); None outside a binding. A context
        # variable, so it follows the work into asyncio tasks and into the
        # threads that copy the context
        self._request: ContextVar[Optional[int]] = ContextVar(f'rr_metrics_request_{id(self)}', default=None)
        # The trees whose final state has been delivered, oldest first
        self._delivered: set = set()
        self._delivered_order: deque = deque()
        # Reads the engine's own figures for each snapshot (the task hooks set it)
        self._engine_reader: Optional[Callable[[], Dict[str, float]]] = None
        # Per thread: CPU (ms) a request step spent on engine work (a node
        # global's begin or end), which that step's stopwatch leaves out
        self._excluded = threading.local()

    # ========================================================================
    # RESET
    # ========================================================================

    def reset(self):
        """
        Clear all accumulators.

        Called by ``taskMetricsBegin`` at the start of each task to
        ensure a clean slate for the new task's metrics.
        """
        with self._lock:
            self._timers.clear()
            self._counters.clear()
            self._events.clear()
            self._traces.clear()
            self._delivered.clear()
            self._delivered_order.clear()

    # ========================================================================
    # REQUEST TREES
    # ========================================================================

    def set_current_trace(self, trace_id: Optional[int]) -> Optional[int]:
        """
        Bind the current context to a request tree; every timer and counter
        recorded in it until unbound is ALSO booked to that tree (plan 8.2).

        Args:
            trace_id: The engine's bare traceId, or None to unbind.

        Returns:
            The previous binding, for the caller to restore.
        """
        previous = self._request.get()
        self._request.set(trace_id)
        return previous

    def exclude_thread_cpu(self, ms: float) -> None:
        """
        Keep CPU this thread spent on engine work off the current request step's stopwatch.

        Args:
            ms: Milliseconds of this thread's CPU.
        """
        self._excluded.ms = getattr(self._excluded, 'ms', 0.0) + ms

    def take_excluded_thread_cpu(self) -> float:
        """
        The CPU this thread spent on engine work since the last call, in ms (then zero).

        Returns:
            Milliseconds the request step's stopwatch leaves out.
        """
        ms = getattr(self._excluded, 'ms', 0.0)
        self._excluded.ms = 0.0
        return ms

    def current_trace(self) -> Optional[int]:
        """
        The request tree the current work belongs to.

        Returns:
            The engine's bare traceId, or None outside a binding.
        """
        return self._request.get()

    def _bucket(self, trace_id: int) -> Dict[str, Any]:
        """The tree's bucket, created on first use (caller holds the lock)."""
        bucket = self._traces.get(trace_id)
        if bucket is None:
            bucket = self._traces[trace_id] = {
                'timers': {},
                'counters': {},
                'closed': False,
                # Work still charging the tree (a child process it started):
                # a close waits for the last one to be released
                'holds': 0,
                'close_requested': False,
            }
        return bucket

    def _book_trace(self, kind: str, name: str, value: float, trace_id: Optional[int] = None) -> None:
        """
        Book ``value`` under ``name`` for a tree (caller holds the lock).

        Args:
            kind: ``'timers'`` or ``'counters'``.
            name: The key.
            value: The amount.
            trace_id: The tree, or None for the current context's.
        """
        if trace_id is None:
            trace_id = self._request.get()
        # Unbound, or the tree's final state is already delivered: totals only
        if trace_id is None or trace_id in self._delivered:
            return
        table = self._bucket(trace_id)[kind]
        table[name] = table.get(name, 0) + value

    def add_time_to(self, trace_id: int, timers: Dict[str, float]) -> None:
        """
        Add milliseconds to one or more timers of a named request tree, from any thread.

        Booked to the engine's totals as well, like ``add_time``. Used where
        the work being charged runs outside the request's own context (a
        child process the request started, a thread's stopwatch). Only the
        keys ``rocketlib.process`` books there (``CONST_TRACE_TIMERS``) reach
        the named tree; any other key reaches the totals alone. A tree's
        GPU figures are billed to its caller, and a trace id is a plain
        counter, so a GPU key named onto any tree here would bill a
        neighbour's caller; GPU work books onto its own request through
        ``add_time``, on the request's context.

        Args:
            trace_id: The engine's bare traceId.
            timers: ``{name: ms, ...}``.
        """
        with self._lock:
            for name, ms in timers.items():
                self._timers[name] = self._timers.get(name, 0.0) + ms
                if name in CONST_TRACE_TIMERS:
                    self._book_trace('timers', name, ms, trace_id)

    def hold_trace_open(self, trace_id: int) -> None:
        """
        Keep a request tree open past its close until ``release_trace_hold``.

        Args:
            trace_id: The engine's bare traceId.
        """
        with self._lock:
            if trace_id in self._delivered:
                return
            self._bucket(trace_id)['holds'] += 1

    def release_trace_hold(self, trace_id: int) -> None:
        """
        Drop one hold; a tree whose close was asked for closes with its last hold.

        Args:
            trace_id: The engine's bare traceId.
        """
        with self._lock:
            bucket = self._traces.get(trace_id)
            if bucket is None or bucket['holds'] <= 0:
                return
            bucket['holds'] -= 1
            if bucket['holds'] == 0 and bucket['close_requested']:
                bucket['closed'] = True

    def close_all_traces(self) -> None:
        """
        Close every request tree, held or not: the engine is ending.

        A tree held open by a child process or a thread that is still running
        is delivered with what it has booked so far, so its request is never
        lost with the engine.
        """
        with self._lock:
            for bucket in self._traces.values():
                bucket['holds'] = 0
                bucket['closed'] = True

    def has_open_traces(self) -> bool:
        """
        Whether any request tree is still open (its pipe out, or work holding it).

        Returns:
            True while a tree's bucket is not yet closed.
        """
        with self._lock:
            return any(not bucket['closed'] for bucket in self._traces.values())

    def trace_timer(self, trace_id: int, name: str) -> float:
        """
        The milliseconds booked under ``name`` for one request tree so far.

        Args:
            trace_id: The engine's bare traceId.
            name: The timer key.

        Returns:
            Accumulated milliseconds, 0.0 when nothing was booked.
        """
        with self._lock:
            bucket = self._traces.get(trace_id)
            return float(bucket['timers'].get(name, 0.0)) if bucket else 0.0

    def close_trace(self, trace_id: int) -> None:
        """
        The request tree ended (its last pipe was put back): its bucket is
        final and leaves with the next snapshot. While work still holds it
        (``hold_trace_open``), the close waits for the last hold's release.

        Args:
            trace_id: The engine's bare traceId.
        """
        with self._lock:
            if trace_id in self._delivered:
                return
            bucket = self._bucket(trace_id)
            if bucket['holds'] > 0:
                bucket['close_requested'] = True
            else:
                bucket['closed'] = True

    # ========================================================================
    # TIMERS
    # ========================================================================

    @contextmanager
    def timer(self, name: str):
        """
        Context manager to time a block and accumulate milliseconds.

        Fully thread-safe: timing is captured locally via ``perf_counter``,
        the shared dict is only touched under the lock on exit.  Two pipe
        threads timing ``'gpu'`` concurrently each accumulate independently.

        Args:
            name: Timer key (e.g. ``'gpu'``, ``'preprocess'``).

        Usage::

            with metrics.timer('gpu'):
                result = model(inputs)
        """
        # Capture start time locally — no shared state involved
        start = time.perf_counter()
        try:
            yield
        finally:
            # Compute elapsed and accumulate under the lock
            elapsed_ms = (time.perf_counter() - start) * 1000
            with self._lock:
                self._timers[name] = self._timers.get(name, 0.0) + elapsed_ms
                self._book_trace('timers', name, elapsed_ms)

    def add_time(self, timers: Dict[str, float]):
        """
        Add milliseconds to one or more timers from a dict.

        Accumulates all entries in a single lock acquisition — more
        efficient than calling ``timer()`` multiple times.  Used by:

        - **Local-mode wrappers**: report ``preprocess``, ``gpu``,
          ``postprocess``, ``queue_wait``, and ``latency`` after
          manually timing each phase with ``perf_counter``.
        - **ModelClient**: relay server-reported perf counters from
          the model server's ``build_dap_result()`` response.

        Args:
            timers: ``{name: ms, ...}`` — values to accumulate into
                    the corresponding timer keys.
        """
        with self._lock:
            # Walk the dict and accumulate each timer, engine-wide and for
            # the calling thread's request tree
            for name, ms in timers.items():
                self._timers[name] = self._timers.get(name, 0.0) + ms
                self._book_trace('timers', name, ms)

    # ========================================================================
    # COUNTERS
    # ========================================================================

    def counter(self, name: str, value: int):
        """
        Increment a named counter by the given value.

        Args:
            name: Counter key (e.g. ``'gpu_inference_count'``,
                  ``'requests'``, ``'pages'``).
            value: Amount to add (typically 1).
        """
        with self._lock:
            self._counters[name] = self._counters.get(name, 0) + value
            self._book_trace('counters', name, value)

    # ========================================================================
    # EVENTS
    # ========================================================================

    def event(self, data: Dict[str, Any]):
        """
        Record a structured event dict.

        Events are appended in order and included in every ``report()``
        snapshot.  Used by nodes to log billable events with metadata
        (e.g. llamaparse page counts, model names, parsing modes).

        Args:
            data: Event dict (e.g. ``{'llamaparse_pages': 10, ...}``).
        """
        with self._lock:
            self._events.append(data)

    # ========================================================================
    # REPORT
    # ========================================================================

    def set_engine_reader(self, reader: Optional[Callable[[], Dict[str, float]]]) -> None:
        """
        Set what reads the engine's own figures into each snapshot.

        Args:
            reader: Returns ``{name: value, ...}`` running totals for the
                snapshot's ``engine`` block, or None for no block.
        """
        self._engine_reader = reader

    def report(self) -> dict:
        """
        Return a cumulative snapshot for the ``>MET*`` protocol.

        The parent process (``task_metrics.py``) replaces its previous
        snapshot with each new report via ``merge_subprocess_metrics()``,
        so values here must be running totals — not deltas.

        The snapshot contains shallow copies of all three collections
        so the caller can safely use/serialize them outside the lock.

        Returns:
            ``{'timers': {name: ms, ...},
              'counters': {name: int, ...},
              'events': [dict, ...],
              'traces': {traceId: {'timers': {...}, 'counters': {...}, 'closed': bool}, ...}}``
            plus ``'engine': {name: value, ...}`` while an engine reader is
            set. The per-tree buckets are cumulative like the rest; a closed
            tree rides exactly one snapshot and is then dropped.
        """
        # The engine's own figures are read outside the lock: the reader may
        # walk the process tree, and a reader that fails must not cost the
        # snapshot its timers
        engine = None
        if self._engine_reader is not None:
            try:
                engine = dict(self._engine_reader())
            except Exception:
                engine = None
        with self._lock:
            # Shallow-copy each collection so the snapshot is independent
            snapshot = {
                'timers': dict(self._timers),
                'counters': dict(self._counters),
                'events': list(self._events),
                'traces': {
                    str(trace_id): {
                        'timers': dict(bucket['timers']),
                        'counters': dict(bucket['counters']),
                        'closed': bucket['closed'],
                    }
                    for trace_id, bucket in self._traces.items()
                },
            }
            if engine is not None:
                snapshot['engine'] = engine
            # A closed tree has been delivered: its final state is in this
            # snapshot, and a late booking for it goes to the totals only
            for trace_id in [t for t, b in self._traces.items() if b['closed']]:
                del self._traces[trace_id]
                self._delivered.add(trace_id)
                self._delivered_order.append(trace_id)
            while len(self._delivered_order) > CONST_DELIVERED_TRACES:
                self._delivered.discard(self._delivered_order.popleft())
            return snapshot


# ============================================================================
# GLOBAL SINGLETON
# ============================================================================

# Single instance used throughout the subprocess by wrappers, nodes,
# and taskhook.  Imported as: ``from ai.web.metrics import metrics``
metrics = MetricsManager()
