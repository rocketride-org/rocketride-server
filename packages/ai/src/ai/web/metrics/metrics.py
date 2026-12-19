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
      (``_set_current_trace`` / ``current_trace``): asyncio carries it into
      tasks and callbacks, ``asyncio.to_thread`` and ``copy_context`` carry
      it into threads, so everything booked while it is set lands in that
      request's bucket as well as the totals. Only the engine binds it and
      only the engine closes a tree: a tree's GPU is billed to its
      caller, so node code that named another tree would bill another
      caller, and node code that closed its own would leave the GPU it
      books after unpaid. The variable holds an opaque binding the engine
      minted (``_Binding``), never a bare trace id, and one whose tree was
      delivered books nothing. A request step also marks its thread
      (``_begin_step``), so work the step runs in a context of its own on
      that thread is still its request's.
    - ``timer()`` captures perf_counter locally; only touches shared
      state under the lock on exit — safe for concurrent pipe threads.
    - ``add_time()`` accepts a dict of a node's own timer values in a
      single lock acquisition; the engine's (ModelClient's server-reported
      perf, the local wrappers' timing, the hold) go through
      ``_add_engine_time()``.
    - Every figure is checked as it is booked (a valid UTF-8 name, a
      finite, non-negative, bounded value; an event of plain JSON values),
      so the engine can always write the snapshot: one value it could not
      write would stop every snapshot after it.
    - ``_build_snapshot()`` returns a snapshot (shallow copies) without
      clearing; the engine alone builds it, writes it, and only then calls
      ``_snapshot_written()``, which delivers its closed trees.

Public surface: node code shares this manager, so its public methods
are only those node code may call: booking a node's own figures on its own
request's context (``timer``, ``add_time``, ``counter``, ``event``; a name
the engine books, ``is_engine_name``, is refused) and reads that change
nothing (``current_trace``, ``has_open_traces``). Every method that names a
tree, books an engine-measured figure, moves CPU between requests, wipes
figures, closes a tree or takes the snapshot is the engine's, named with a
leading underscore. The manager's attributes are slots, so no method can be
replaced on it.

THE LIMIT. Closed: every public call node code can make, and the
accidents: a figure, name or event the engine could not write, a snapshot
too long for the server's line (events are bounded and cleared once
written, names are capped, and a line over the reader's limit is never
marked written), a context captured in one request and run in another's
step (the step's mark wins). Not closed, and node review's to catch: node
code that deliberately rebinds module attributes, calls private names
(every name with a leading underscore), rewrites this module's classes, or
runs work on a stdlib ``threading.Thread`` it started itself or in a
``contextvars.Context()`` on a thread of its own (that work carries no
request and is charged to none; GPU or CPU engine code books so while a
request runs is named in the snapshot's ``unattributed`` block); and the
LLM token counters ``ai.common.llm_adapter`` books from what a provider
answered, which are shown, never priced. Orgs sharing one engine process
are R304's. ``tests/ai/web/metrics/test_public_surface.py`` fails on any new
public name.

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
        metrics._add_engine_time(
            {
                'gpu_preprocess': t_pre,
                'gpu_compute': t_gpu,
                'gpu_postprocess': t_post,
                'gpu_queue_wait': 0,
                'gpu_memory': model_gpu_gb(model) * inference_sec,
            }
        )
        metrics._count_engine('gpu_inference_count', 1)

    Model server mode (ModelClient records server-reported perf)::

        # In ModelClient.send_command(), after receiving response:
        perf = body.get('perf')
        if perf:
            metrics._add_engine_time(perf)

    Node-level (nodes report what they own)::

        metrics.counter('pages', page_count)
        metrics.event({'llamaparse_pages': 10, 'mode': 'precise'})
"""

import json
import math
import numbers
import threading
import time
from collections import deque
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Callable, Dict, List, Optional, Tuple

from ai.constants import CONST_COUNTER_MAX, CONST_TIMER_MAX
from ai.constants import CONST_SUBPROCESS_BUFFER_LIMIT as _LINE_LIMIT
from ai.llm_usage import (
    is_llm_model_name as _is_llm_model_name,
    is_llm_overflow_name as _is_llm_overflow_name,
    llm_model_name_within as _llm_model_name_within,
)


# ============================================================================
# CONSTANTS
# ============================================================================

#: The most a timer (ms) and a counter may book at once or hold in all
#: (``CONST_TIMER_MAX``, ``CONST_COUNTER_MAX``) are ``ai.constants``'s, read
#: above: the task server takes no snapshot figure above the same two bounds

#: The longest timer, counter or event key, in characters
CONST_NAME_MAX = 256

#: How deeply an event's lists and dicts may nest
CONST_EVENT_DEPTH = 16

#: The most items one event's list or dict keeps; the rest are left out
CONST_EVENT_BREADTH = 256

#: The longest string an event keeps, in characters; a longer one is cut there
CONST_EVENT_STRING_MAX = 4096

#: The most events held between written snapshots. Each written snapshot
#: clears the events it carried, so these bound one snapshot's events, not a
#: task's: a node that books one event per document (llamaparse) never grows
#: the snapshot. An event past this, or past ``CONST_EVENTS_BYTES``, is left
#: out and counted (``events_dropped``)
CONST_EVENTS_MAX = 1000

#: The most bytes, as JSON, the events held between written snapshots may take
CONST_EVENTS_BYTES = 1024 * 1024

#: The most distinct names a node may book (CONST_ENGINE_NAMES and the
#: prefixes aside: the engine's own are a fixed few): in the engine's timers,
#: in its counters, and in one request tree's. A new name past this is left
#: out and counted (``names_dropped``), so a node that names a counter per
#: document grows no snapshot without bound
CONST_NODE_NAMES_MAX = 1024
CONST_TREE_NAMES_MAX = 256

#: The most bytes a snapshot may take as JSON: half the line the server's
#: reader takes (``CONST_SUBPROCESS_BUFFER_LIMIT``, 16 MB; a longer line is
#: dropped unread). Half, because the engine writes a float with up to 17
#: digits where Python writes the fewest. A snapshot over it leaves its
#: events out (counted, ``events_dropped``), never a request tree; the engine
#: checks the line it writes against the full limit and never marks a longer
#: one written
CONST_SNAPSHOT_BYTES = _LINE_LIMIT // 2

#: The names the engine alone books, with ``CONST_ENGINE_PREFIXES``:
#: every figure the server prices, splits a shared engine's CPU by, or reads
#: from a snapshot (``task_metrics``: ``CONST_TREE_PRICED``,
#: ``CONST_SPLIT_TIMERS``, ``CONST_BILLABLE_METRICS``; the hold and its bytes;
#: the request count). ``test_public_surface`` checks every name task_metrics
#: prices or splits on is covered. The public ``timer``, ``add_time`` and
#: ``counter`` refuse them: a node that booked one could move another
#: caller's charge, erase its own, or book GPU no engine measured
CONST_ENGINE_NAMES = frozenset({'hold_time', 'bytes_in', 'requests', 'events_dropped', 'names_dropped'})

#: The engine-measured names (GPU and CPU) that, booked by engine code while
#: no request is current and a request tree is open, also go to the named
#: ``unattributed`` block of the snapshot and are logged: never priced to a
#: caller, never silently mixed into the totals
CONST_UNATTRIBUTED_PREFIXES = ('gpu_', 'cpu_')

#: The name prefixes the engine alone books: CPU, GPU, LLM tokens and egress
CONST_ENGINE_PREFIXES = ('cpu_', 'gpu_', 'llm_', 'llm.', 'egress.')

#: How many delivered request trees are remembered, so a late booking for one
#: (a thread or child that outlived its request by many requests)
#: is kept out of a bucket that would otherwise be created again and never close
CONST_DELIVERED_TRACES = 65536

#: The only timers ``_add_time_to`` books onto a named request tree: the CPU of
#: a request's child processes and of its threads' stopwatches, which
#: ``rocketlib.process`` measures outside the request's own context. Any other
#: key named onto a tree goes to the engine totals alone, attributed to nobody,
#: so no node can book work onto another caller's request through it
CONST_TRACE_TIMERS = frozenset({'cpu_child', 'cpu_thread'})

# The checks' own copies of the bounds and names above, taken as this module
# loads: node code that rebound a public constant could not loosen a
# check, or let a figure through that would stop every snapshot
_TIMER_MAX = CONST_TIMER_MAX
_COUNTER_MAX = CONST_COUNTER_MAX
_NAME_MAX = CONST_NAME_MAX
_EVENT_DEPTH = CONST_EVENT_DEPTH
_EVENT_BREADTH = CONST_EVENT_BREADTH
_EVENT_STRING_MAX = CONST_EVENT_STRING_MAX
_EVENTS_MAX = CONST_EVENTS_MAX
_EVENTS_BYTES = CONST_EVENTS_BYTES
_NODE_NAMES_MAX = CONST_NODE_NAMES_MAX
_TREE_NAMES_MAX = CONST_TREE_NAMES_MAX
_SNAPSHOT_BYTES = CONST_SNAPSHOT_BYTES
_ENGINE_NAMES = CONST_ENGINE_NAMES
_ENGINE_PREFIXES = CONST_ENGINE_PREFIXES
_UNATTRIBUTED_PREFIXES = CONST_UNATTRIBUTED_PREFIXES
_TRACE_TIMERS = CONST_TRACE_TIMERS


# ============================================================================
# VALUES
# ============================================================================


def is_engine_name(name: str) -> bool:
    """
    Whether a timer or counter name is one the engine alone books.

    Args:
        name: The name.

    Returns:
        True for a name in ``CONST_ENGINE_NAMES`` or under a prefix in
        ``CONST_ENGINE_PREFIXES``.
    """
    if not isinstance(name, str):
        return False
    # The plain string itself: a str subclass's own __eq__ or startswith answers nothing here
    plain = str.__str__(name)
    return plain in _ENGINE_NAMES or str.startswith(plain, _ENGINE_PREFIXES)


def _valid_name(name: Any) -> Optional[str]:
    """
    A timer, counter or event key the engine can write: a string of 1 to ``CONST_NAME_MAX`` characters, valid UTF-8.

    Every check runs on the plain string taken first (``str.__str__``), never
    on the object handed in: a str subclass could answer ``len``,
    ``encode`` or ``startswith`` one way and be written another.

    Args:
        name: The key.

    Returns:
        The key as a plain string, or None when it is not one.
    """
    if not isinstance(name, str):
        return None
    plain = str.__str__(name)
    if not 0 < len(plain) <= _NAME_MAX:
        return None
    try:
        str.encode(plain, 'utf-8')
    except UnicodeEncodeError:
        # A lone surrogate: the engine could not write the snapshot
        return None
    return plain


def _valid_ms(value: Any) -> Optional[float]:
    """
    Milliseconds the engine can write: a finite, non-negative real number, held at ``CONST_TIMER_MAX``.

    Args:
        value: The figure.

    Returns:
        The figure as a float, or None when it is not one.
    """
    if isinstance(value, bool) or not isinstance(value, numbers.Real):
        return None
    try:
        ms = float(value)
    except (OverflowError, ValueError):
        return None
    if not math.isfinite(ms) or ms < 0:
        return None
    return min(ms, _TIMER_MAX)


def _valid_count(value: Any) -> Optional[int]:
    """
    A count the engine can write: a whole, non-negative number, held at ``CONST_COUNTER_MAX``.

    Args:
        value: The figure (an integer, or a float with no fraction).

    Returns:
        The figure as an int, or None when it is not one.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, numbers.Integral):
        count = int(value)
    elif isinstance(value, numbers.Real) and math.isfinite(float(value)) and float(value).is_integer():
        count = int(value)
    else:
        return None
    if count < 0:
        return None
    return min(count, _COUNTER_MAX)


def _bounded(kind: str, total: Any) -> Any:
    """
    A running total held at its bound, so no sum of valid bookings becomes one the engine cannot write.

    Args:
        kind: ``'timers'`` or ``'counters'``.
        total: The running total.

    Returns:
        The total, at most ``CONST_TIMER_MAX`` (timers) or ``CONST_COUNTER_MAX`` (counters).
    """
    return min(total, _TIMER_MAX if kind == 'timers' else _COUNTER_MAX)


def _node_names(table: Dict[str, Any]) -> int:
    """How many of a table's names are a node's own (not the engine's)."""
    return sum(1 for name in table if not is_engine_name(name))


class _EventTooLarge(Exception):
    """An event found, while it was copied, to take more than ``CONST_EVENTS_BYTES`` as JSON: it can never be held."""


def _spend(budget: List[int], size: int) -> None:
    """
    Take ``size`` bytes from an event's budget (a one-item list); past zero, the event cannot fit.

    Raises:
        _EventTooLarge: The budget is spent.
    """
    budget[0] -= size
    if budget[0] < 0:
        raise _EventTooLarge()


def _plain_event(value: Any, depth: int = 0, budget: Optional[List[int]] = None) -> Any:
    """
    A deep, plain copy of an event value the engine can write as JSON.

    Copied, so node code that changes the dict afterwards cannot change what
    was recorded; checked, so nothing in it stops a snapshot. Bounded:
    a string is cut at ``CONST_EVENT_STRING_MAX`` characters and a list or
    dict keeps its first ``CONST_EVENT_BREADTH`` items, so no event of
    innocent data is refused for its size. The copy stops as soon as the
    fewest bytes its JSON could take pass ``budget``: one list repeated in
    every position fits the depth and breadth bounds and still copies and
    writes into gigabytes.

    Args:
        value: The value.
        depth: How deeply it is nested.
        budget: The bytes left, a one-item list shared by the whole copy;
            None for ``CONST_EVENTS_BYTES``.

    Returns:
        The copy: None, a bool, an int, a float, a str, a list or a dict.

    Raises:
        ValueError: Something in it the engine cannot write.
        _EventTooLarge: Its JSON would take more than the budget.
    """
    if budget is None:
        budget = [_EVENTS_BYTES]
    if depth > _EVENT_DEPTH:
        raise ValueError(f'an event nests at most {_EVENT_DEPTH} levels')
    if value is None or isinstance(value, bool):
        _spend(budget, 4)
        return value
    if isinstance(value, numbers.Integral):
        number = int(value)
        if abs(number) > _COUNTER_MAX:
            raise ValueError(f'an event holds whole numbers up to {_COUNTER_MAX} either way')
        _spend(budget, 1)
        return number
    if isinstance(value, numbers.Real):
        real = float(value)
        if not math.isfinite(real):
            raise ValueError('an event holds finite numbers only')
        _spend(budget, 1)
        return real
    if isinstance(value, str):
        # The plain string itself, cut to its bound: a str subclass decides nothing
        text = str.__str__(value)[:_EVENT_STRING_MAX]
        try:
            str.encode(text, 'utf-8')
        except UnicodeEncodeError:
            raise ValueError('an event holds valid UTF-8 strings only') from None
        _spend(budget, len(text) + 2)
        return text
    if isinstance(value, (list, tuple)):
        _spend(budget, 2)
        return [_plain_event(item, depth + 1, budget) for _, item in zip(range(_EVENT_BREADTH), value)]
    if isinstance(value, dict):
        _spend(budget, 2)
        plain = {}
        for _, (key, item) in zip(range(_EVENT_BREADTH), value.items()):
            name = _valid_name(key)
            if name is None:
                raise ValueError(f'an event key is a string of 1 to {_NAME_MAX} characters, valid UTF-8')
            _spend(budget, len(name) + 3)
            plain[name] = _plain_event(item, depth + 1, budget)
        return plain
    raise ValueError(f'an event holds None, booleans, numbers, strings, lists and dicts, not {type(value).__name__}')


# ============================================================================
# REQUEST BINDINGS
# ============================================================================


class _Binding:
    """
    The binding of one request tree, minted by the engine: what the request context variable holds.

    Opaque: a bare trace id is a counter anyone can guess, so node code that
    set the context variable to one would bill another request. A booking is
    taken only from a binding this manager issued for a tree it has not
    delivered; node code would need the very object minted for another live
    request, and a context captured in a request that has ended books
    nothing. Both fields are private slots, read through properties: no
    public attribute of a binding can be written.
    """

    __slots__ = ('_trace_id', '_ended')

    def __init__(self, trace_id: int) -> None:
        """
        Args:
            trace_id: The engine's bare traceId of the tree.
        """
        self._trace_id = trace_id
        self._ended = False

    @property
    def trace_id(self) -> int:
        """The engine's bare traceId of the tree."""
        return self._trace_id

    @property
    def ended(self) -> bool:
        """Whether the tree was delivered (or the task reset): the binding books nothing more."""
        return self._ended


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

    Its attributes are slots: no attribute can be added to the
    manager, and no method replaced on it, so node code that writes
    ``metrics.add_time = ...`` redirects nothing the engine calls.
    """

    __slots__ = (
        '_timers',
        '_counters',
        '_events',
        '_event_sizes',
        '_events_bytes',
        '_events_first',
        '_built',
        '_lock',
        '_traces',
        '_dirty_traces',
        '_llm_models',
        '_request',
        '_issued',
        '_step',
        '_delivered',
        '_delivered_order',
        '_engine_reader',
        '_excluded',
        '_unattributed',
        '_warned',
    )

    def __init__(self):
        """Initialize empty accumulators and the thread lock."""
        # Timer accumulators — values are cumulative milliseconds
        self._timers: Dict[str, float] = {}

        # Counter accumulators — values are cumulative integers
        self._counters: Dict[str, int] = {}

        # Event log — list of structured dicts, appended in order; each
        # written snapshot clears the ones it carried. Their JSON sizes, their
        # bytes in all, and the absolute index of the first
        self._events: list = []
        self._event_sizes: List[int] = []
        self._events_bytes = 0
        self._events_first = 0
        # Per snapshot built and not yet written (by id): the absolute index
        # of the first event it did not carry, so _snapshot_written clears
        # exactly what was written
        self._built: Dict[int, int] = {}
        # GPU and CPU engine code booked with no request current while a tree
        # was open: named, logged, never priced
        self._unattributed: Dict[str, Dict[str, Any]] = {'timers': {}, 'counters': {}}
        # The names already warned of (unattributed, dropped), once each
        self._warned: set = set()

        # Single lock protects all three collections
        self._lock = threading.Lock()
        # Per REQUEST TREE (plan 8.2): the same timers and counters, bucketed by
        # the engine's bare traceId, so the host attributes each request's work
        # to the control that owns it. A bucket is marked closed at putPipe and
        # leaves with the next snapshot (one-shot delivery of its final state).
        self._traces: Dict[int, Dict[str, Any]] = {}
        # The binding of the request tree the current work belongs to
        # (data_conn sets it around each step of a binding); None outside a
        # binding. A context variable, so it follows the work into asyncio
        # tasks and into the threads that copy the context. It holds an
        # engine-minted _Binding, never a bare trace id
        self._request: ContextVar[Optional[_Binding]] = ContextVar(f'rr_metrics_request_{id(self)}', default=None)
        # The bindings issued, by trace id, for the trees not yet delivered
        self._issued: Dict[int, _Binding] = {}
        # Per thread: the binding of the request step running on it
        # (_begin_step), so work the step runs in a context of its own
        # (contextvars.Context().run) is still its request's
        self._step = threading.local()
        # Per-tree buckets that changed since the last written snapshot (plus any
        # undelivered closed trees), so _build_snapshot() only ships dirty/closed
        # traces instead of re-emitting every idle open trace on every request.
        self._dirty_traces: set = set()
        # Per-kind [model_count, overflow_count] for _timers/_counters
        self._llm_models: Dict[str, List[int]] = {'timers': [0, 0], 'counters': [0, 0]}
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

    def _reset(self):
        """
        Clear all accumulators.

        Called by ``_taskMetricsBegin`` at the start of each task to
        ensure a clean slate for the new task's metrics. The engine's alone:
        cleared while requests run, every tree's figures restart
        below what the server already holds, and the server keeps a figure
        at its highest, so the work booked after goes unpaid until it
        climbs past the old figure.
        """
        with self._lock:
            self._timers.clear()
            self._counters.clear()
            self._events.clear()
            self._event_sizes.clear()
            self._events_bytes = 0
            self._events_first = 0
            self._built.clear()
            self._unattributed = {'timers': {}, 'counters': {}}
            self._traces.clear()
            self._dirty_traces.clear()
            self._llm_models = {'timers': [0, 0], 'counters': [0, 0]}
            self._delivered.clear()
            self._delivered_order.clear()
            # A binding of the task before books nothing more
            for binding in self._issued.values():
                binding._ended = True
            self._issued.clear()

    # ========================================================================
    # REQUEST TREES
    # ========================================================================

    def _mint(self, trace_id: int) -> Optional[_Binding]:
        """
        The binding issued for a tree, minted on first use; None for a tree already delivered (caller holds the lock).

        Args:
            trace_id: The engine's bare traceId.

        Returns:
            The binding, or None.
        """
        if trace_id in self._delivered:
            return None
        binding = self._issued.get(trace_id)
        if binding is None:
            binding = self._issued[trace_id] = _Binding(trace_id)
        return binding

    def _live(self, binding: Any) -> Optional[int]:
        """
        The tree a binding names, if this manager issued it and has not delivered its tree.

        Args:
            binding: What a context holds.

        Returns:
            The trace id, or None for anything else (a bare id, a forged or ended binding).
        """
        if not isinstance(binding, _Binding) or binding.ended:
            return None
        return binding.trace_id if self._issued.get(binding.trace_id) is binding else None

    def _set_current_trace(self, trace: Any) -> Any:
        """
        Bind the current context to a request tree; every timer and counter
        recorded in it until unbound is ALSO booked to that tree (plan 8.2).

        The engine's alone: data_conn binds each step of a binding to
        the tree the engine stamped on its pipe, and ``rocketlib.process``
        unbinds engine work and restores the binding after it. Node code
        works in the binding it is given and never names a tree. The context
        holds the binding the manager minted for the tree, never the bare id.

        Args:
            trace: The engine's bare traceId, a binding this returned before
                (to restore it), or None to unbind.

        Returns:
            The previous binding, for the caller to restore.
        """
        with self._lock:
            if trace is None:
                binding = None
            elif isinstance(trace, _Binding):
                binding = trace if self._live(trace) is not None else None
            else:
                binding = self._mint(int(trace))
        previous = self._request.get()
        self._request.set(binding)
        return previous

    def _begin_step(self, trace_id: int) -> Tuple[Any, Any]:
        """
        Run a request step on this thread: bind the context and mark the thread.

        Work the step then runs in a context of its own on this thread
        (``contextvars.Context().run``) still books to the step's request:
        node code cannot step out of its request on the thread it was given.

        Args:
            trace_id: The engine's bare traceId of the step's tree.

        Returns:
            What ``_end_step`` restores.
        """
        previous = self._set_current_trace(trace_id)
        step = getattr(self._step, 'binding', None)
        self._step.binding = self._request.get()
        return previous, step

    def _end_step(self, token: Tuple[Any, Any]) -> None:
        """
        End a request step on this thread: restore the context and the thread's mark.

        Args:
            token: What ``_begin_step`` returned.
        """
        previous, step = token
        self._step.binding = step
        self._set_current_trace(previous)

    def _detach(self) -> Tuple[Any, Any]:
        """
        Make no request current on this thread, the step's mark included: engine work runs here.

        Returns:
            What ``_restore`` puts back.
        """
        token = (self._request.get(), getattr(self._step, 'binding', None))
        self._request.set(None)
        self._step.binding = None
        return token

    def _restore(self, token: Tuple[Any, Any]) -> bool:
        """
        Put back what ``_detach`` took.

        Args:
            token: What ``_detach`` returned.

        Returns:
            Whether a request is current again.
        """
        context, step = token
        self._step.binding = step
        self._set_current_trace(context)
        return self._current() is not None

    def _current(self) -> Optional[int]:
        """
        The tree the current work books to: the request step on this thread, or else the context's live binding.

        On a thread running a request step, the step's mark wins: work
        the step runs in any context of its own (a fresh one, or one captured
        in another request, live or ended) books to the step's request, never
        to nobody and never to another. Elsewhere the context's binding counts
        only while it is live: a bare id, a forged binding or one whose tree
        was delivered books nothing.

        Returns:
            The trace id, or None outside a request.
        """
        step = self._live(getattr(self._step, 'binding', None))
        if step is not None:
            return step
        return self._live(self._request.get())

    def _exclude_thread_cpu(self, ms: float) -> None:
        """
        Keep CPU this thread spent on engine work off the current request step's stopwatch.

        The engine's alone: ``rocketlib.process`` calls it for engine
        work and for the coroutine steps it books itself. A request's thread
        CPU is its weight in a shared engine's CPU split, so node code that
        kept its own CPU off would move its share onto the other callers.

        Args:
            ms: Milliseconds of this thread's CPU.
        """
        self._excluded.ms = getattr(self._excluded, 'ms', 0.0) + ms

    def _take_excluded_thread_cpu(self) -> float:
        """
        The CPU this thread spent on engine work since the last call, in ms (then zero).

        The engine's alone, with ``_exclude_thread_cpu``: taken by
        anyone else, engine work would land on a request's stopwatch.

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
        return self._current()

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
                'llm_models': {'timers': [0, 0], 'counters': [0, 0]},
            }
            self._dirty_traces.add(trace_id)
        return bucket

    def _book_trace(self, kind: str, name: str, value: float, trace_id: Optional[int] = None) -> None:
        """
        Book ``value`` under ``name`` for a tree (caller holds the lock).

        Args:
            kind: ``'timers'`` or ``'counters'``.
            name: The key.
            value: The amount.
            trace_id: The tree, or None for the current work's (a binding the
                manager issued and has not ended, ``_current``).
        """
        if trace_id is None:
            trace_id = self._current()
        # Unbound (or a binding this manager did not issue, or one ended), or
        # the tree's final state is already delivered: totals only
        if trace_id is None or trace_id in self._delivered:
            return
        bucket = self._bucket(trace_id)
        table = bucket[kind]
        llm_counts = bucket['llm_models'][kind]
        # A model past the tree's per-model LLM bound books under its provider's overflow
        name = _llm_model_name_within(table, name, held=llm_counts[0], overflow_held=llm_counts[1])
        # A node's new name past the tree's bound is left out and counted
        if name not in table and not is_engine_name(name) and _node_names(table) >= _TREE_NAMES_MAX:
            self._drop_name(name)
            return
        if name not in table:
            if _is_llm_model_name(name):
                llm_counts[0] += 1
            elif _is_llm_overflow_name(name):
                llm_counts[1] += 1
        table[name] = _bounded(kind, table.get(name, 0) + value)
        self._dirty_traces.add(trace_id)

    def _drop_name(self, name: str) -> None:
        """A node's name past its bound is left out: counted (``names_dropped``) and logged once (caller holds the lock)."""
        self._counters['names_dropped'] = _bounded('counters', self._counters.get('names_dropped', 0) + 1)
        self._warn_once(
            ('name', name),
            f'[metrics] {name!r} was left out: a node books at most {_NODE_NAMES_MAX} names, and {_TREE_NAMES_MAX} per request (R389)',
        )

    def _warn_once(self, key: Any, message: str) -> None:
        """Log ``message`` the first time ``key`` is seen in this task (caller holds the lock)."""
        if key in self._warned:
            return
        self._warned.add(key)
        try:
            from rocketlib import warning

            warning(message)
        except Exception:
            pass

    def _book_unattributed(self, kind: str, name: str, value: Any) -> None:
        """
        Engine code booked GPU or CPU with no request current while a request tree is open: name it (caller holds the lock).

        Booked to the totals as ever, and to the snapshot's ``unattributed``
        block too, logged once per name: priced to no caller, and never
        silently mixed into the totals. Not refused: a background
        worker's GPU is legitimate engine work.

        Args:
            kind: ``'timers'`` or ``'counters'``.
            name: A checked name.
            value: A checked figure.
        """
        if not str.startswith(name, _UNATTRIBUTED_PREFIXES) or self._current() is not None:
            return
        if not any(not bucket['closed'] for bucket in self._traces.values()):
            return
        table = self._unattributed[kind]
        table[name] = _bounded(kind, table.get(name, 0) + value)
        self._warn_once(
            ('unattributed', name),
            f"[metrics] {name!r} was booked with no request current while a request ran: it is in the snapshot's unattributed block, charged to no caller (R389)",
        )

    def _add_time_to(self, trace_id: int, timers: Dict[str, float]) -> None:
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

        The engine's alone: only ``rocketlib.process``'s meter calls
        it, with the request it took from the engine-bound context when the
        work started. A tree's CPU is its caller's weight in a shared
        engine's CPU split, so node code that named another tree here would
        move CPU onto that caller.

        Args:
            trace_id: The engine's bare traceId.
            timers: ``{name: ms, ...}``.
        """
        with self._lock:
            for name, ms in timers.items():
                name, ms = _valid_name(name), _valid_ms(ms)
                if name is None or ms is None:
                    continue
                self._book('timers', name, ms, trace_id, tree=name in _TRACE_TIMERS)

    def _book(self, kind: str, name: str, value: Any, trace_id: Optional[int] = None, tree: bool = True) -> None:
        """
        Book a checked figure to the engine's totals and, with ``tree``, to its tree (caller holds the lock).

        Args:
            kind: ``'timers'`` or ``'counters'``.
            name: A checked name.
            value: A checked, non-negative figure.
            trace_id: The tree, or None for the current work's.
            tree: Also book it to the tree.
        """
        table = self._timers if kind == 'timers' else self._counters
        # A node's new name past the bound is left out and counted
        if name not in table and not is_engine_name(name) and _node_names(table) >= _NODE_NAMES_MAX:
            self._drop_name(name)
            return
        # A model past the engine's per-model LLM bound books under its provider's overflow; the
        # tree applies its own bound to the name as it came
        llm_counts = self._llm_models[kind]
        booked = _llm_model_name_within(table, name, held=llm_counts[0], overflow_held=llm_counts[1])
        if booked not in table:
            if _is_llm_model_name(booked):
                llm_counts[0] += 1
            elif _is_llm_overflow_name(booked):
                llm_counts[1] += 1
        table[booked] = _bounded(kind, table.get(booked, 0) + value)
        if tree:
            self._book_trace(kind, name, value, trace_id)

    def _hold_trace_open(self, trace_id: int) -> None:
        """
        Keep a request tree open past its close until ``_release_trace_hold``.

        The engine's alone: ``rocketlib.process`` holds a tree for each
        child process linked to it.

        Args:
            trace_id: The engine's bare traceId.
        """
        with self._lock:
            if trace_id in self._delivered:
                return
            self._bucket(trace_id)['holds'] += 1

    def _release_trace_hold(self, trace_id: int) -> None:
        """
        Drop one hold; a tree whose close was asked for closes with its last hold.

        The engine's alone: ``rocketlib.process`` releases a hold when
        the child it was taken for is reaped or unlinked. Released by anyone
        else, a held tree would close while its child still runs, and the
        child's CPU after would reach the engine totals only.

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
                self._dirty_traces.add(trace_id)

    def _close_all_traces(self) -> None:
        """
        Close every request tree, held or not: the engine is ending.

        A tree held open by a child process or a thread that is still running
        is delivered with what it has booked so far, so its request is never
        lost with the engine. The engine's alone, at the task's end:
        a tree closed while its request runs is delivered, and the GPU its
        request books after reaches the engine totals only.
        """
        with self._lock:
            for bucket in self._traces.values():
                bucket['holds'] = 0
                bucket['closed'] = True
            self._dirty_traces.update(self._traces)

    def has_open_traces(self) -> bool:
        """
        Whether any request tree is still open (its pipe out, or work holding it).

        Returns:
            True while a tree's bucket is not yet closed.
        """
        with self._lock:
            return any(not bucket['closed'] for bucket in self._traces.values())

    def _has_undelivered_traces(self) -> bool:
        """
        Whether any request tree is still here: open, or closed and not yet carried by a written snapshot.

        The engine's alone: the periodic snapshot sends while this
        holds, so a closed tree whose snapshot could not be written is sent
        again while the engine is idle, not only when the next object ends.

        Returns:
            True while a tree's bucket remains.
        """
        with self._lock:
            return bool(self._traces)

    def _trace_timer(self, trace_id: int, name: str) -> float:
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

    def _close_trace(self, trace_id: int) -> None:
        """
        The request tree ended (its last pipe was put back): its bucket is
        final and leaves with the next snapshot. While work still holds it
        (``_hold_trace_open``), the close waits for the last hold's release.

        The engine's alone: data_conn closes a tree when its binding
        ends. A delivered tree takes no more bookings (a late one reaches the
        engine totals only), so a close while the request still runs would
        leave the GPU it books after unpaid on a shared engine.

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
            self._dirty_traces.add(trace_id)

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
        # The name is checked before the block runs: a refused one runs nothing
        name = self._public_name(name)
        # Capture start time locally — no shared state involved
        start = time.perf_counter()
        try:
            yield
        finally:
            # Compute elapsed and accumulate under the lock
            elapsed_ms = _valid_ms((time.perf_counter() - start) * 1000)
            if elapsed_ms is not None:
                with self._lock:
                    self._book('timers', name, elapsed_ms)

    def add_time(self, timers: Dict[str, float]):
        """
        Add milliseconds to one or more of a node's own timers from a dict.

        Accumulates all entries in a single lock acquisition — more
        efficient than calling ``timer()`` multiple times. Each name is the
        node's own: one the engine books (``is_engine_name``: CPU, GPU, the
        hold, LLM tokens, egress) is refused, as is a figure that is not a
        finite, non-negative number. Nothing is booked when any entry
        is refused. The engine and ``ai.common.models`` book theirs through
        ``_add_engine_time``.

        Args:
            timers: ``{name: ms, ...}`` — values to accumulate into
                    the corresponding timer keys.

        Raises:
            ValueError: A name the engine books, or one it cannot write; a
                figure that is negative, not finite, or not a number.
        """
        entries = []
        for name, ms in dict(timers).items():
            checked = _valid_ms(ms)
            if checked is None:
                raise ValueError(f'timer {name!r}: {ms!r} is not a finite, non-negative number of milliseconds')
            entries.append((self._public_name(name), checked))
        with self._lock:
            # Accumulate each timer, engine-wide and for the current work's request tree
            for name, ms in entries:
                self._book('timers', name, ms)

    def _add_engine_time(self, timers: Dict[str, float]) -> None:
        """
        Add milliseconds the engine measured to one or more timers, its own names included.

        The engine's alone: ``ai.common.models`` (local timing, and the
        model server's perf via ``ModelClient``) and data_conn (the hold, a
        step's thread CPU). An entry the engine could not write (a bad name,
        a negative or non-finite figure) is dropped, never raised into the
        request; a figure above ``CONST_TIMER_MAX`` is held there. GPU or CPU
        booked with no request current while a request tree is open also
        goes to the snapshot's ``unattributed`` block, logged once per name.

        Args:
            timers: ``{name: ms, ...}``.
        """
        with self._lock:
            for name, ms in dict(timers).items():
                name, ms = _valid_name(name), _valid_ms(ms)
                if name is not None and ms is not None:
                    self._book('timers', name, ms)
                    self._book_unattributed('timers', name, ms)

    def _public_name(self, name: Any) -> str:
        """
        A name node code may book under: one the engine can write, and not one the engine books itself.

        Args:
            name: The name.

        Returns:
            The name as a plain string.

        Raises:
            ValueError: The engine books it, or cannot write it.
        """
        checked = _valid_name(name)
        if checked is None:
            raise ValueError(f'a metric name is a string of 1 to {_NAME_MAX} characters, valid UTF-8: {name!r}')
        if is_engine_name(checked):
            raise ValueError(
                f'{checked!r} is booked by the engine alone (R389): only engine-measured figures are billed'
            )
        return checked

    # ========================================================================
    # COUNTERS
    # ========================================================================

    def counter(self, name: str, value: int):
        """
        Increment one of a node's own counters by the given value.

        The name is the node's own: one the engine books
        (``is_engine_name``) is refused, as is a value that is not a whole,
        non-negative number. A value above ``CONST_COUNTER_MAX`` is
        held there. The engine and ``ai.common`` book theirs through
        ``_count_engine``.

        Args:
            name: Counter key (e.g. ``'pages'``).
            value: Amount to add (typically 1).

        Raises:
            ValueError: A name the engine books, or one it cannot write; a
                value that is negative or not a whole number.
        """
        name = self._public_name(name)
        count = _valid_count(value)
        if count is None:
            raise ValueError(f'counter {name!r}: {value!r} is not a whole, non-negative number')
        with self._lock:
            self._book('counters', name, count)

    def _count_engine(self, name: str, value: int) -> None:
        """
        Increment a counter the engine counted, its own names included.

        The engine's alone: ``ai.common.models`` (inference counts),
        ``ai.common.llm_adapter`` (LLM tokens), data_conn (bytes) and the task
        hooks (requests). A value the engine could not write is dropped. A
        GPU or CPU count with no request current while a request tree is
        open also goes to the ``unattributed`` block.

        Args:
            name: Counter key.
            value: Amount to add.
        """
        name, count = _valid_name(name), _valid_count(value)
        if name is None or count is None:
            return
        with self._lock:
            self._book('counters', name, count)
            self._book_unattributed('counters', name, count)

    # ========================================================================
    # EVENTS
    # ========================================================================

    def event(self, data: Dict[str, Any]):
        """
        Record a structured event dict.

        Events are appended in order and ride the next written snapshot,
        which clears them: a snapshot carries the events booked since
        the last one, never a task's whole log. Used by nodes to log events
        with metadata (e.g. llamaparse page counts, model names, parsing
        modes); the server prices nothing in an event. A plain copy is
        recorded, and only what the engine can write as JSON: one value it
        could not write would otherwise stop every snapshot on the engine.
        Bounded: strings and breadth are cut (``_plain_event``), and an event
        past ``CONST_EVENTS_MAX`` or ``CONST_EVENTS_BYTES`` held is left out
        and counted (``events_dropped``), never raised.

        Args:
            data: Event dict (e.g. ``{'llamaparse_pages': 10, ...}``).

        Raises:
            ValueError: Not a dict, or something in it the engine cannot
                write (a whole number beyond ``CONST_COUNTER_MAX``, a number
                that is not finite, a string that is not valid UTF-8, an
                object of another type, nesting deeper than
                ``CONST_EVENT_DEPTH``).
        """
        if not isinstance(data, dict):
            raise ValueError(f'an event is a dict, not {type(data).__name__}')
        try:
            plain = _plain_event(data)
        except _EventTooLarge:
            # Too large to hold even alone: left out as soon as that is known, never copied whole
            with self._lock:
                self._drop_events(1)
            return
        size = len(json.dumps(plain, ensure_ascii=False).encode('utf-8'))
        with self._lock:
            if len(self._events) >= _EVENTS_MAX or self._events_bytes + size > _EVENTS_BYTES:
                self._drop_events(1)
                return
            self._events.append(plain)
            self._event_sizes.append(size)
            self._events_bytes += size

    def _drop_events(self, count: int) -> None:
        """Events left out: counted (``events_dropped``) and logged once (caller holds the lock)."""
        self._counters['events_dropped'] = _bounded('counters', self._counters.get('events_dropped', 0) + count)
        self._warn_once(
            'events',
            f'[metrics] events were left out: a snapshot carries at most {_EVENTS_MAX} events, '
            f"{_EVENTS_BYTES} bytes, and fits the server's line (R389); events_dropped counts them",
        )

    # ========================================================================
    # REPORT
    # ========================================================================

    def _set_engine_reader(self, reader: Optional[Callable[[], Dict[str, float]]]) -> None:
        """
        Set what reads the engine's own figures into each snapshot.

        The engine's alone: the task hooks set it. Each snapshot calls
        the reader, so one set by node code could stall or fake every
        snapshot the engine sends.

        Args:
            reader: Returns ``{name: value, ...}`` running totals for the
                snapshot's ``engine`` block, or None for no block.
        """
        self._engine_reader = reader

    def _take_snapshot(self) -> dict:
        """
        Build a snapshot and deliver its closed trees at once: ``_build_snapshot`` then ``_snapshot_written``.

        For Python callers that consume the snapshot themselves (tests). The
        engine builds, writes, and only then delivers.

        Returns:
            The snapshot, as ``_build_snapshot`` returns it.
        """
        snapshot = self._build_snapshot()
        self._snapshot_written(snapshot)
        return snapshot

    def _snapshot_written(self, snapshot: dict) -> None:
        """
        A snapshot was written: the closed trees it carried are delivered, and leave.

        The engine's alone: ``rocketlib.monitorMetrics()`` calls it
        after the ``>MET`` line is written, never before, so a snapshot that
        could not be written loses no tree: its closed trees ride the next.
        A delivered tree takes no more bookings (a late one reaches the
        totals only), and its binding is ended: a context still holding it
        books nothing to it. A closed tree booked to since this snapshot was
        built is kept, so the next snapshot carries what was booked meanwhile
        (and delivers it then). The events it carried are cleared.

        Args:
            snapshot: The snapshot ``_build_snapshot`` returned.
        """
        with self._lock:
            # The events it carried leave: the next snapshot carries the ones booked since
            upto = self._built.pop(id(snapshot), None)
            if upto is not None:
                gone = min(max(0, upto - self._events_first), len(self._events))
                if gone:
                    del self._events[:gone]
                    self._events_bytes -= sum(self._event_sizes[:gone])
                    del self._event_sizes[:gone]
                    self._events_first += gone
            for raw_id, carried in (snapshot.get('traces') or {}).items():
                trace_id = int(raw_id)
                bucket = self._traces.get(trace_id)
                if bucket is None:
                    self._dirty_traces.discard(trace_id)
                    continue
                if not carried.get('closed'):
                    # Open trace: mark clean only if nothing changed, it is not
                    # closed, and no close is waiting on a child hold (a held
                    # close_requested trace stays dirty so periodic snapshots keep
                    # refreshing TaskMetrics._ending while the child runs).
                    if (
                        not bucket['closed']
                        and not bucket['close_requested']
                        and bucket['timers'] == carried.get('timers')
                        and bucket['counters'] == carried.get('counters')
                    ):
                        self._dirty_traces.discard(trace_id)
                    continue
                # Still closed and still here: another snapshot may have delivered it already
                if not bucket['closed']:
                    continue
                # Booked to since it was built: the next snapshot carries the rest, then it leaves
                if bucket['timers'] != carried.get('timers') or bucket['counters'] != carried.get('counters'):
                    continue
                del self._traces[trace_id]
                self._dirty_traces.discard(trace_id)
                self._delivered.add(trace_id)
                self._delivered_order.append(trace_id)
                binding = self._issued.pop(trace_id, None)
                if binding is not None:
                    binding._ended = True
            while len(self._delivered_order) > CONST_DELIVERED_TRACES:
                self._delivered.discard(self._delivered_order.popleft())

    def _build_snapshot(self) -> dict:
        """
        Return a cumulative snapshot for the ``>MET*`` protocol.

        The parent process (``task_metrics.py``) replaces its previous
        snapshot with each new report via ``merge_subprocess_metrics()``,
        so values here must be running totals — not deltas.

        The engine calls this itself when ``rocketlib.monitorMetrics()`` is
        asked to send a snapshot, writes what it returns, and then calls
        ``_snapshot_written``: no caller hands the engine a snapshot,
        so none names a tree or a figure this manager did not book. Building
        one delivers nothing; every figure in it was checked as it was
        booked, so the engine can always write it. One that would take more
        than ``CONST_SNAPSHOT_BYTES`` as JSON leaves its events out (counted,
        ``events_dropped``), never a tree; GPU or CPU booked with no request
        current while a tree was open rides it as ``unattributed``.

        The snapshot contains shallow copies of all three collections
        so the caller can safely use/serialize them outside the lock.

        Returns:
            ``{'timers': {name: ms, ...},
              'counters': {name: int, ...},
              'events': [dict, ...],
              'traces': {traceId: {'timers': {...}, 'counters': {...}, 'closed': bool}, ...}}``
            plus ``'engine': {name: value, ...}`` while an engine reader is
            set. The per-tree buckets are cumulative like the rest; a closed
            tree rides every snapshot until one is written, and then leaves.
        """
        # The engine's own figures are read outside the lock: the reader may
        # walk the process tree, and a reader that fails must not cost the
        # snapshot its timers. Only figures the engine can write are kept
        engine = None
        if self._engine_reader is not None:
            try:
                engine = {
                    _valid_name(name): _valid_ms(value)
                    for name, value in dict(self._engine_reader()).items()
                    if _valid_name(name) is not None and _valid_ms(value) is not None
                }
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
                    for trace_id in self._dirty_traces
                    if (bucket := self._traces.get(trace_id)) is not None
                },
            }
            if engine is not None:
                snapshot['engine'] = engine
            if self._unattributed['timers'] or self._unattributed['counters']:
                snapshot['unattributed'] = {kind: dict(table) for kind, table in self._unattributed.items()}
            # The events it carries, for _snapshot_written to clear once it is written
            upto = self._events_first + len(self._events)
            # Too long for the server's line: the events go, never a tree. The
            # events left out are cleared now, or every snapshot after would be too.
            # Guard on snapshot['events'] first so we never serialize the snapshot when empty.
            if snapshot['events'] and len(json.dumps(snapshot, ensure_ascii=False).encode('utf-8')) > _SNAPSHOT_BYTES:
                self._drop_events(len(snapshot['events']))
                self._events.clear()
                self._event_sizes.clear()
                self._events_bytes = 0
                self._events_first = upto
                snapshot['events'] = []
                snapshot['counters'] = dict(self._counters)
            self._built[id(snapshot)] = upto
            # A snapshot built and never written (its line failed) is forgotten
            while len(self._built) > 64:
                self._built.pop(next(iter(self._built)))
            return snapshot


# ============================================================================
# GLOBAL SINGLETON
# ============================================================================

# Single instance used throughout the subprocess by wrappers, nodes,
# and taskhook.  Imported as: ``from ai.web.metrics import metrics``
metrics = MetricsManager()
