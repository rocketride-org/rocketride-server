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
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""
CProfileManager: Process-Level yappi Profiler Singleton.

Provides a single, thread-safe profiling session per Python process using
yappi.  Unlike cProfile, yappi profiles more than the calling thread — but
only threads that exist when the session starts or that start through
``threading.Thread``.  A thread that first enters Python mid-session (e.g.
an engine worker thread) must call ``register_current_thread()``.

Any DAP connection handler can import the module-level ``profiler``
instance and call start/stop/status/report.

Only one profiling session can be active at a time.  The connection
that starts a session "owns" it — other connections can query status
and read reports but cannot stop someone else's session.

Usage:
    from ai.common.cprofile_manager import profiler

    result = profiler.start('task:42', session='my_test')
    # ... server handles requests across all threads ...
    result = profiler.stop('task:42')
    report = profiler.report()
"""

import functools
import heapq
import os
import sys
import threading
import time
from typing import Dict, Any, List, Optional, Tuple

import yappi


# =============================================================================
# PATH RELATIVIZATION (strip absolute paths from profiler output)
# =============================================================================

# Derive the dist server root from sys.executable
# e.g. <install>\dist\server\engine.exe → <install>\dist\server
_SERVER_ROOT = os.path.dirname(sys.executable).replace('\\', '/').rstrip('/') + '/'

# Source-tree markers — when running in dev mode, yappi reports paths from
# the source tree (e.g. .../rocketride-server/packages/ai/src/ai/common/foo.py).
# We strip everything up to and including the marker so the result is ./ai/common/foo.py.
_SOURCE_MARKERS = [
    '/packages/ai/src/',  # .../packages/ai/src/ai/...         → ./ai/...
    '/nodes/src/',  # .../nodes/src/nodes/...            → ./nodes/...
    '/packages/rocketlib/lib/',  # .../packages/rocketlib/lib/rocketlib/  → ./rocketlib/...
]


# Cached: stop() calls this for every entry and callee of every capture, under
# _lock, over a few hundred distinct paths. The answer depends only on the path,
# and a cached one is also a single string object shared by all those entries
@functools.lru_cache(maxsize=4096)
def _relativize_path(path: str) -> str:
    """
    Strip absolute prefixes from a module path, returning a relative './...' path.

    Handles two cases:
    1. Dist paths:   <install>/dist/server/Lib/...  → ./Lib/...
    2. Source paths:  .../rocketride-server/packages/ai/src/ai/common/foo.py → ./ai/common/foo.py
                      .../rocketride-server/nodes/src/nodes/agent/foo.py    → ./nodes/agent/foo.py

    Args:
        path: Absolute or relative module file path from yappi.

    Returns:
        Relative path prefixed with './', or the original if no prefix matched.
    """
    normalised = path.replace('\\', '/')

    # Case 1: dist server root
    if normalised.startswith(_SERVER_ROOT):
        return './' + normalised[len(_SERVER_ROOT) :]

    # Case 2: source tree dev-mode paths
    for marker in _SOURCE_MARKERS:
        idx = normalised.find(marker)
        if idx >= 0:
            # Strip up to and including the marker
            return './' + normalised[idx + len(marker) :]

    # Final guard: never expose absolute host paths
    if normalised.startswith('/') or (len(normalised) >= 2 and normalised[1] == ':'):
        return './<system>'
    return normalised


# Maximum length for a caller-supplied profiling session name.
MAX_SESSION_NAME_LENGTH = 256

# Prefixes that identify project code (not system/stdlib).
# Used by report_tree() to filter when include_system=False.
_PROJECT_PREFIXES = (
    './nodes/',  # pipeline node implementations
    './ai/',  # AI server code
    './libs/',  # additional native libraries
    './rocketlib/',  # engine rocketlib Python wrappers (source tree)
    './rocketride/',  # RocketRide Python SDK
    './rocketride_common/',  # RocketRide shared Python models
    'engLib:',  # engine C library functions
)


def _is_project_code(path: str) -> bool:
    """Check whether a relativized module path belongs to project code."""
    if '/site-packages/' in path or '/site-libs/' in path:
        return False
    if path == 'engLib' or path.startswith(_PROJECT_PREFIXES):
        return True
    # Per-run isolated node folders: ./envs/<pid>/<n>/nodes/...
    if path.startswith('./envs/') and '/nodes/' in path:
        return True
    # Bundled rocketlib inside the embedded stdlib directory (e.g. ./lib/python3.12/rocketlib/...)
    if path.startswith(('./lib/', './Lib/')) and '/rocketlib/' in path:
        return True
    return False


def _thread_name() -> Optional[str]:
    """
    Name the current thread for yappi's per-thread stats.

    yappi's default names a context after its thread's class, so every worker
    reads 'Thread' (or '_DummyThread' for an engine worker).  Reads
    threading._active directly, as that default does: current_thread() would
    deadlock when the profiled call is _active_limbo_lock.acquire() (yappi
    issue #48).

    Returns None while the thread is not registered yet, and yappi asks again.
    Once it has a name it keeps it, so a thread renamed later keeps its old one.
    """
    try:
        return threading._active[threading.get_ident()].name
    except KeyError:
        return None


# Hard cap on nodes emitted by report_tree() (excluding the synthetic <root>).
# With min_pct=0, a dense call DAG expands exponentially into hundreds of
# thousands of path copies (45–100+ MB JSON). 10,000 nodes is ~1.2–2 MB JSON —
# well above default (50, 0.1) server trees (~3k nodes) while keeping response
# size and build/serialization time bounded.
MAX_TREE_NODES = 10_000


def _no_tree(message: str) -> Dict[str, Any]:
    """Build the report_tree() result that carries no tree, only an error."""
    return {'tree': None, 'functions': [], 'total_time': 0, 'total_calls': 0, 'truncated': False, 'error': message}


def _whole_calls(ncall: float) -> int:
    """A tree node's share of a call count, as a count: at least 1 when any call came this way."""
    return max(1, round(ncall)) if ncall > 0 else 0


def _components(lookup: Dict[Tuple[str, int, str], Dict]) -> Dict[Tuple[str, int, str], int]:
    """
    Number the strongly connected components of a call graph (Tarjan).

    Functions in one component can reach each other through calls, so a call
    inside a component is recursion.  Iterative: call chains run deep.

    Args:
        lookup: Function key -> stat entry from _capture_stats_data().

    Returns:
        Function key -> component number.
    """
    index: Dict[Tuple[str, int, str], int] = {}
    low: Dict[Tuple[str, int, str], int] = {}
    on_stack: set = set()
    stack: List[Tuple[str, int, str]] = []
    component: Dict[Tuple[str, int, str], int] = {}
    numbered = 0

    def visit(key: Tuple[str, int, str]) -> Tuple[Tuple[str, int, str], Any]:
        """Open a function's frame: number it and queue its callees."""
        index[key] = low[key] = len(index)
        stack.append(key)
        on_stack.add(key)
        return key, iter([c['key'] for c in lookup[key]['children'] if c['key'] in lookup])

    for start in lookup:
        if start in index:
            continue
        work = [visit(start)]
        while work:
            key, callees = work[-1]
            for callee in callees:
                if callee not in index:
                    work.append(visit(callee))
                    break
                if callee in on_stack:
                    low[key] = min(low[key], index[callee])
            else:
                # Every callee done: close the frame, and the component it roots
                work.pop()
                if work:
                    caller = work[-1][0]
                    low[caller] = min(low[caller], low[key])
                if low[key] == index[key]:
                    while True:
                        member = stack.pop()
                        on_stack.discard(member)
                        component[member] = numbered
                        if member == key:
                            break
                    numbered += 1
    return component


class _CallGraph:
    """One thread's caller -> callee stats, prepared for building the tree from them."""

    def __init__(self, stats_data: List[Dict]) -> None:
        """
        Index the stats and work out how each function's callees are split.

        Args:
            stats_data: List of stat dicts from _capture_stats_data().
        """
        self.lookup: Dict[Tuple[str, int, str], Dict] = {entry['key']: entry for entry in stats_data}
        lookup = self.lookup

        # Heaviest callee time reachable below each function.  A node's own
        # time says little about its subtree: yappi books time on return, so
        # frames still running at stop() (thread entry points, worker loops)
        # read ~0, and a coroutine is booked its whole lifetime while the loop
        # step resuming it is not.  Pruning on this keeps a light node that
        # leads to real work.  Iterated to a fixpoint — the graph has cycles
        self.reach: Dict[Tuple[str, int, str], float] = {
            key: max((child['ttot'] for child in entry['children']), default=0.0) for key, entry in lookup.items()
        }
        changed = True
        while changed:
            changed = False
            for key, entry in lookup.items():
                best = max((self.reach.get(child['key'], 0.0) for child in entry['children']), default=0.0)
                if best > self.reach[key]:
                    self.reach[key] = best
                    changed = True

        # Recursion: a call from inside the callee's own component.  Its time
        # is nested in an outer call's, which yappi counts once in the
        # function's total but again on the caller -> callee pair
        component = _components(lookup)
        called: Dict[Tuple[str, int, str], List[float]] = {}
        self.recursive_calls: Dict[Tuple[str, int, str], int] = {}
        for key, entry in lookup.items():
            for child in entry['children']:
                calls_and_time = called.setdefault(child['key'], [0, 0.0])
                calls_and_time[0] += child['ncall']
                if child['key'] in component and component[child['key']] == component[key]:
                    self.recursive_calls[child['key']] = self.recursive_calls.get(child['key'], 0) + child['ncall']
                else:
                    # Only outer calls' time: a recursive call's is nested in theirs
                    calls_and_time[1] += child['ttot']

        # How a function's callee totals are split between its copies in the
        # tree.  By time when every call returned: the callers' times then add
        # up to the function's own.  A frame still running at stop() has
        # booked no time while its callees have, which shows as callees
        # outweighing the function; such a function is split by calls.
        # Recursive callees overlap the function's time by design, so they
        # do not count as outweighing it
        self.split_by_time: Dict[Tuple[str, int, str], bool] = {
            key: entry['ttot'] > 0
            and sum(child['ttot'] for child in entry['children'] if component.get(child['key']) != component[key])
            <= entry['ttot'] * (1 + 1e-6) + 1e-9
            for key, entry in lookup.items()
        }

        # Functions no recorded function called
        self.roots = [key for key in lookup if key not in called]

        # Calls no recorded caller made: a frame already on the stack at
        # start() (a worker loop, a thread's run) made them, so yappi has no
        # edge for them.  They become a root of their own; otherwise the
        # callers' shares fall short of the function's totals and the rest
        # vanishes from the tree
        self.orphans: Dict[Tuple[str, int, str], Tuple[float, float]] = {
            key: (lookup[key]['ncall'] - ncall, max(lookup[key]['ttot'] - ttot, 0.0))
            for key, (ncall, ttot) in called.items()
            if key in lookup and lookup[key]['ncall'] - ncall >= 1
        }

        # Last resort — pick highest cumtime functions
        if not self.roots and not self.orphans:
            self.roots = [e['key'] for e in sorted(stats_data, key=lambda e: e['ttot'], reverse=True)[:5]]

    def share(self, key: Tuple[str, int, str], ncall: float, ttot: float) -> float:
        """Fraction of the function's calls and time that one tree node stands for."""
        entry = self.lookup.get(key)
        if entry is None:
            return 1.0
        if self.split_by_time[key]:
            share = ttot / entry['ttot']
        else:
            # Recursive calls are nested in an outer one; only the outer
            # calls divide the callees between the copies
            outer = entry['ncall'] - self.recursive_calls.get(key, 0)
            share = ncall / outer if outer > 0 else 1.0
        return min(max(share, 0.0), 1.0)


class _TreeBuilder:
    """Best-first bounded call-tree builder holding heap, count, and truncation state in one place."""

    def __init__(self, limit: int, min_time: float, max_depth: int) -> None:
        self.limit = limit
        self.min_time = min_time
        self.max_depth = max_depth
        self.heap: List[Tuple[Any, ...]] = []
        self.seq = 0
        self.node_count = 0
        self.truncated = False

    def enqueue(
        self,
        func_key: Tuple[str, int, str],
        contributions: List[Tuple[_CallGraph, float, float, float]],
        depth: int,
        ancestors: frozenset,
        parent_children: List[Dict[str, Any]],
    ) -> bool:
        """Schedule a node for best-first expansion, trimming the heap when fan-out exceeds the cap."""
        shares = [graph.share(func_key, ncall, ttot) for graph, ncall, ttot, _ in contributions]
        ncall = sum(c[1] for c in contributions)
        ttot = sum(c[2] for c in contributions)
        tsub = sum(c[3] for c in contributions)

        reach = sum(c[0].reach.get(func_key, 0.0) * share for c, share in zip(contributions, shares))
        priority = max(ttot, reach)
        if depth > 1 and priority < self.min_time:
            return False

        if self.node_count >= self.limit:
            self.truncated = True
            return True

        heapq.heappush(
            self.heap,
            (
                -priority,
                self.seq,
                func_key,
                contributions,
                shares,
                ncall,
                ttot,
                tsub,
                depth,
                ancestors,
                parent_children,
            ),
        )
        self.seq += 1
        if len(self.heap) > 2 * self.limit:
            remaining = self.limit - self.node_count
            self.heap = heapq.nsmallest(remaining, self.heap)
            heapq.heapify(self.heap)
            self.truncated = True
        return True

    def expand(self, root_children: List[Dict[str, Any]]) -> None:
        """Drain the priority heap up to ``self.limit`` nodes and sort each sibling list by ``cumtime``."""
        children_lists: List[List[Dict[str, Any]]] = [root_children]

        while self.heap:
            _, _, func_key, contributions, shares, ncall, ttot, tsub, depth, ancestors, parent_children = heapq.heappop(
                self.heap
            )
            if self.node_count >= self.limit:
                self.truncated = True
                break
            self.node_count += 1

            module, lineno, name = func_key

            if func_key in ancestors:
                parent_children.append(
                    {
                        'name': f'{name} [cycle]',
                        'file': module,
                        'line': lineno,
                        'ncalls': _whole_calls(ncall),
                        'tottime': round(tsub, 6),
                        'cumtime': round(ttot, 6),
                        'children': [],
                    }
                )
                continue

            children: List[Dict[str, Any]] = []
            parent_children.append(
                {
                    'name': name,
                    'file': module,
                    'line': lineno,
                    'ncalls': _whole_calls(ncall),
                    'tottime': round(tsub, 6),
                    'cumtime': round(ttot, 6),
                    'children': children,
                }
            )

            if self.node_count == self.limit and (self.heap or self.truncated):
                self.truncated = True
                break

            if depth < self.max_depth:
                children_lists.append(children)
                callees: Dict[Tuple[str, int, str], List[Tuple[_CallGraph, float, float, float]]] = {}
                for (graph, _, _, _), share in zip(contributions, shares):
                    entry = graph.lookup.get(func_key)
                    for child in entry['children'] if entry else ():
                        callees.setdefault(child['key'], []).append(
                            (graph, child['ncall'] * share, child['ttot'] * share, child['tsub'] * share)
                        )
                path = ancestors | {func_key}
                for child_key, parts in callees.items():
                    if self.enqueue(child_key, parts, depth + 1, path, children) and self.node_count == self.limit:
                        break

        for children in children_lists:
            if len(children) > 1:
                children.sort(key=lambda n: n['cumtime'], reverse=True)


# Text report column layout.  Numeric widths and the two-space gap are yappi's
# print_all() defaults (yappi.py:1015-1025); the name column is deliberately
# wider than its 36, which truncated almost every row to an unidentifiable tail
# ("..' of '_queue.SimpleQueue' objects>").  Safe to widen: profiler-ui renders
# the report in a <pre> with pre-wrap, so longer lines wrap (ReportText.tsx:59).
_COLUMNS = (('name', 72), ('ncall', 5), ('tsub', 8), ('ttot', 8), ('tavg', 8))
_COLUMN_GAP = '  '

# Unpacked once so rows and the header cannot drift apart
_NAME_W, _NCALL_W, _TSUB_W, _TTOT_W, _TAVG_W = (width for _, width in _COLUMNS)


def _ltrim(text: Any, size: int) -> str:
    """Drop the head behind '..' when too long, else pad to size (yappi.py:393)."""
    text = str(text)
    if len(text) > size:
        return '..' + text[-size:][2:]
    return text.ljust(size)


def _rtrim(text: Any, size: int) -> str:
    """Drop the tail after '..' when too long, else pad to size (yappi.py:393).

    Padding is right-hand in both directions — yappi's StatString pads short
    values identically whichever trim was asked for, so columns read as left
    aligned.  Kept as-is: the report is user-visible and this is not the commit
    to restyle it.
    """
    text = str(text)
    if len(text) > size:
        return text[:size][:-2] + '..'
    return text.ljust(size)


def _fmt_time(value: float) -> str:
    """Format a duration to fit a column, dropping precision as needed."""
    for precision in range(6, 0, -1):
        formatted = f'{value:0.{precision}f}'
        if len(formatted) <= 8:
            return formatted
    return formatted


# Column header line for the text report sections
_COLUMN_HEADER = _COLUMN_GAP.join(
    _ltrim(name, size) if name == 'name' else _rtrim(name, size) for name, size in _COLUMNS
)


# =============================================================================
# CPROFILE MANAGER
# =============================================================================


class CProfileManager:
    """
    Process-level singleton managing a single yappi profiling session.

    Thread-safe via a threading.RLock — safe to call from asyncio handlers
    and from worker threads in the model server.

    yappi is process-global (start/stop are module-level), so this manager
    provides ownership tracking and prevents concurrent sessions.

    Attributes:
        _active: Whether a profiling session is currently running.
        _owner_id: Identifier of the connection that started the session.
        _session_name: Human-readable name for the session.
        _start_time: Unix timestamp when profiling started.
        _last_report: Cached report text, built on demand by report().
        _last_stats_data: Structured stats from the last session for report_tree().
        _last_thread_data: The same stats split by thread, for threads().
        _last_session_name: Session name of the last completed session.
        _last_owner_id: Owner of the last completed session.
        _last_runtime: Duration of the last completed session.
        _last_clock_type: yappi clock the last session's timings came from.
        _session_seq: Counter bumped by every stop(), used to detect stale builds.
        _lock: Guards all mutable state.
    """

    def __init__(self) -> None:
        """Initialize an idle CProfileManager with no active session."""
        # Whether profiling is currently active
        self._active: bool = False

        # Connection that owns the current session
        self._owner_id: Optional[str] = None

        # Human-readable session label
        self._session_name: Optional[str] = None

        # When profiling started (unix timestamp)
        self._start_time: Optional[float] = None

        # Most recent completed report text. Built lazily by report() — stop()
        # only captures the data, so it never formats while holding the lock
        self._last_report: Optional[str] = None

        # Header fields of the last completed session, kept for the lazy report
        self._last_session_name: Optional[str] = None
        self._last_owner_id: Optional[str] = None
        self._last_runtime: Optional[float] = None
        self._last_clock_type: Optional[str] = None

        # Bumped by every stop(); lets report() detect that the data it built
        # from has since been replaced, and skip caching a stale result
        self._session_seq: int = 0

        # Structured stats from the last completed session for report_tree().
        # Stored as a list of dicts, each with:
        #   key: (module, lineno, name)
        #   ncall: int
        #   ttot: float (cumulative time)
        #   tsub: float (self time)
        #   builtin: bool (affects how the text report names it)
        #   children: list of (child_key, ncall, ttot, tsub)
        self._last_stats_data: Optional[List[Dict]] = None

        # Per-thread stats from the last completed session, captured next to
        # _last_stats_data. A list of dicts, one per thread, each with:
        #   id: int (yappi context id — what report_tree(thread=...) takes)
        #   name: str or None
        #   tid: int (threading.get_ident() — tells apart threads sharing a name)
        #   ttot: float (time yappi attributed to the thread)
        #   sched_count: int
        #   stats: list shaped like _last_stats_data, for this thread only
        self._last_thread_data: Optional[List[Dict]] = None

        # Guards all mutable state. Reentrant because register_current_thread()
        # is reachable from the engine's GIL-attach path on every thread.
        self._lock = threading.RLock()

    def start(
        self,
        owner_id: str,
        session: Optional[str] = None,
        clock_type: str = 'wall',
    ) -> Dict[str, Any]:
        """
        Start a new yappi profiling session across all threads.

        Creates a fresh profiling session, clears any prior data, and begins
        profiling.  Returns an error dict if a session is already active.

        Args:
            owner_id: Identifier for the connection claiming ownership
                      (e.g. "task:42", "model:3").
            session: Optional human-readable name for the session.
                     Defaults to "session_{timestamp}" if not provided.
            clock_type: Clock type for timing — 'wall' (default) for
                        wall-clock time or 'cpu' for CPU time.

        Returns:
            Dict with status, session name, owner, and start_time on success,
            or status='error' with a message on failure.
        """
        with self._lock:
            # Reject if a session is already running
            if self._active:
                return {
                    'status': 'error',
                    'message': f'Profiling already active (owned by {self._owner_id})',
                    'owner': self._owner_id,
                }

            # Validate inputs before mutating state or clearing prior stats
            if session is not None:
                if not isinstance(session, str):
                    return {
                        'status': 'error',
                        'message': f'Invalid session name: expected string, got {type(session).__name__}',
                    }
                if len(session) > MAX_SESSION_NAME_LENGTH:
                    return {
                        'status': 'error',
                        'message': f'Session name too long ({len(session)} chars; max {MAX_SESSION_NAME_LENGTH})',
                    }

            if clock_type not in ('wall', 'cpu'):
                return {
                    'status': 'error',
                    'message': f"Invalid clock_type '{clock_type}': must be 'wall' or 'cpu'",
                }

            # Assign session name (auto-generate if not provided)
            self._session_name = session or f'session_{int(time.time())}'
            self._owner_id = owner_id
            self._start_time = time.time()

            # Clear any stale data from prior sessions
            yappi.clear_stats()

            # Set clock type — 'wall' for wall-clock, 'cpu' for CPU time
            yappi.set_clock_type(clock_type)

            # Name threads by Thread.name, not by class, so workers differ
            yappi.set_context_name_callback(_thread_name)

            # Start profiling all threads (including builtins)
            yappi.start(builtins=True)
            self._active = True

            return {
                'status': 'started',
                'session': self._session_name,
                'owner': self._owner_id,
                'start_time': self._start_time,
            }

    def stop(
        self,
        owner_id: str,
        *,
        expected_session: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Stop the active profiling session and generate reports.

        Only the owner that started the session may stop it. The generated
        report and structured stats are stored for later retrieval.

        Args:
            owner_id: Must match the owner that started the session.
            expected_session: Optional session name that must match the active
                session; when provided and mismatched, the stop is refused.

        Returns:
            Dict with status, session name, and runtime on success,
            or status='error' on failure.
        """
        with self._lock:
            # Reject if nothing is running
            if not self._active:
                return {
                    'status': 'error',
                    'message': 'No active profiling session',
                }

            # Only the owner can stop
            if self._owner_id != owner_id:
                return {
                    'status': 'error',
                    'message': f'Session owned by {self._owner_id}, not {owner_id}',
                    'owner': self._owner_id,
                }

            if expected_session is not None and self._session_name != expected_session:
                return {
                    'status': 'error',
                    'message': f"Active profiling session is '{self._session_name}', not '{expected_session}'",
                    'session': self._session_name,
                    'owner': self._owner_id,
                }

            # Stop profiling
            yappi.stop()
            end_time = time.time()
            runtime = end_time - self._start_time

            # Capture function stats before clearing
            func_stats = yappi.get_func_stats()

            # Build structured stats data for report_tree()
            self._last_stats_data = self._capture_stats_data(func_stats)

            # Same again per thread, while yappi still holds the data
            self._last_thread_data = self._capture_thread_data()

            # Clear yappi's internal data to free memory
            yappi.clear_stats()

            # Ours is process-global; hand yappi its own default back
            yappi.set_context_name_callback(None)

            # Capture session info before clearing ownership
            session_name = self._session_name

            # Keep what the report header needs; the text itself is formatted on
            # demand in report(), so no cold worker thread blocks on _lock here
            # waiting for a full sort-and-format of every profiled function
            self._last_session_name = session_name
            self._last_owner_id = self._owner_id
            self._last_runtime = runtime
            # yappi printed this per section; keep it, the default is not 'wall'
            self._last_clock_type = yappi.get_clock_type()
            self._last_report = None
            self._session_seq += 1

            # Reset state
            self._active = False
            self._owner_id = None
            self._session_name = None
            self._start_time = None

            return {
                'status': 'completed',
                'session': session_name,
                'runtime': runtime,
            }

    def status(self) -> Dict[str, Any]:
        """
        Return the current profiling status.

        Anyone can call this — no ownership check.

        Returns:
            Dict with active flag, owner, session name, and runtime
            (if active), or history info (if inactive).
        """
        with self._lock:
            if self._active:
                # Active session
                runtime = time.time() - self._start_time if self._start_time else 0
                return {
                    'active': True,
                    'owner': self._owner_id,
                    'session': self._session_name,
                    'runtime': runtime,
                }
            else:
                # No active session
                return {
                    'active': False,
                    'owner': None,
                    'session': None,
                    'runtime': None,
                    # Captured data counts as a report — the text is built on demand
                    'has_report': self._last_report is not None or self._last_stats_data is not None,
                }

    def report(self) -> Dict[str, Any]:
        """
        Return the last completed profiling report.

        Anyone can call this — no ownership check.

        The text is formatted here rather than in stop(), so stop() never holds
        _lock across a full sort-and-format — every engine worker thread's first
        Python entry would otherwise block on it.  Follows the same "copy under
        lock, process outside" shape as report_tree().

        Returns:
            Dict with 'report' key containing the full report text,
            or a placeholder message if no report is available.
        """
        with self._lock:
            # No session has ever completed
            if self._last_stats_data is None:
                return {'report': 'No profiling data available. Run a session first.'}

            # Already formatted for this session
            if self._last_report is not None:
                return {'report': self._last_report}

            stats_data = list(self._last_stats_data)
            session_name = self._last_session_name
            owner_id = self._last_owner_id
            runtime = self._last_runtime
            clock_type = self._last_clock_type
            built_from = self._session_seq

        # Format outside the lock (read-only on the copied data)
        text = self._build_text_report_from_data(stats_data, session_name, owner_id, runtime, clock_type)

        with self._lock:
            # Cache only if this is still the current session. A newer stop()
            # owns the cache slot; this text is still the right answer for the
            # session that was current when the call arrived, so return it
            if self._session_seq == built_from:
                self._last_report = text

        return {'report': text}

    def report_tree(
        self,
        max_depth: int = 50,
        min_pct: float = 0.1,
        include_system: bool = True,
        thread: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Build a hierarchical call-tree from the last completed profiling session.

        Uses yappi's callee data to produce a parent→children tree suitable
        for flame graph / sunburst / icicle visualisations.  yappi records
        caller → callee pairs, not whole paths, so below the first level a
        node's numbers are its share of the pair's totals (see _build_tree);
        'functions' carries the exact per-function totals.

        Args:
            max_depth: Maximum tree depth before pruning (default 50).
            min_pct:   Minimum percentage of total cumtime a node must have
                       to be included in the tree (default 0.1).
            include_system: If False, filter out system/stdlib functions and
                            only return project code (./ai/, ./nodes/, etc.).
                            System nodes are collapsed — their project-code
                            children are promoted to the nearest project ancestor.
            thread: Thread id from threads() to build the tree of that thread
                    alone, or None (default) for all threads merged.

        Returns:
            Dict with 'tree' (root node), 'functions' (per-function totals,
            filtered like the tree by include_system, never pruned),
            'total_time' (how long the selected thread ran, or all threads
            summed), 'total_calls', and 'truncated' (True if the tree was
            capped at MAX_TREE_NODES), or an error message if no stats data
            is available or the thread is unknown.
        """
        # Validate thread — unlike the knobs below, a bad one must not fall
        # back silently: the caller would get all threads, labelled as one
        if thread is not None:
            try:
                # bool is an int, and True must not quietly select thread 1;
                # nor may int() truncate 1.9 into thread 1.  A JSON 2.0 is fine
                if isinstance(thread, bool) or (isinstance(thread, float) and not thread.is_integer()):
                    raise TypeError
                thread = int(thread)
            except (TypeError, ValueError):
                return _no_tree(f'Invalid thread id: {thread!r}')

        # Validate and clamp max_depth
        try:
            max_depth = int(max_depth)
        except (TypeError, ValueError):
            max_depth = 50
        max_depth = max(1, min(max_depth, 500))

        # Validate and clamp min_pct
        try:
            min_pct = float(min_pct)
        except (TypeError, ValueError):
            min_pct = 0.1
        min_pct = max(0.0, min(min_pct, 100.0))

        with self._lock:
            if self._last_stats_data is None:
                return _no_tree('No profiling data available. Run a session first.')

            # Copy data under lock, process outside.  The total is the time
            # the threads ran: yappi measures it per thread, and the function
            # stats cannot give it without counting nested calls again
            if thread is None:
                stats_data = list(self._last_stats_data)
                thread_data = list(self._last_thread_data or ())
                total_time = sum(t['ttot'] for t in thread_data)
            else:
                found = next((t for t in self._last_thread_data or () if t['id'] == thread), None)
                if found is None:
                    return _no_tree(f'Thread {thread} not found in the last session')
                stats_data = list(found['stats'])
                thread_data = []
                total_time = found['ttot']

        # Build the tree outside the lock (read-only on stats_data); a zero
        # total means no thread data, so fall back to the self times.  All
        # threads is built from the threads' own stats, not the merged ones:
        # those join the threads at every function they share, handing one
        # thread's callees to another's callers, and yappi names a shared
        # method after the first class each thread saw, so a recursion hides
        # behind two names
        if thread_data and total_time:
            result = self._build_combined_tree([t['stats'] for t in thread_data], max_depth, min_pct, total_time)
        else:
            result = self._build_tree(stats_data, max_depth, min_pct, total_time or None)

        # Filter out system calls if requested
        if not include_system and result.get('tree'):
            result['tree'] = self._filter_system_calls(result['tree'])

        result['functions'] = self._flat_functions(stats_data, include_system)
        return result

    def threads(self) -> Dict[str, Any]:
        """
        List the threads profiled in the last completed session.

        Anyone can call this — no ownership check.

        Returns:
            Dict with 'threads', busiest first.  Each has id (pass it to
            report_tree() as thread), name, tid, ttot, sched_count, and the
            number of functions and calls recorded on it.  When no session has
            completed, the list is empty and 'error' says so.
        """
        with self._lock:
            if self._last_thread_data is None:
                return {'threads': [], 'error': 'No profiling data available. Run a session first.'}

            # Copy data under lock, process outside
            thread_data = list(self._last_thread_data)

        threads = [
            {
                'id': thread['id'],
                'name': thread['name'],
                'tid': thread['tid'],
                'ttot': round(thread['ttot'], 6),
                'sched_count': thread['sched_count'],
                'functions': len(thread['stats']),
                'calls': sum(entry['ncall'] for entry in thread['stats']),
            }
            for thread in thread_data
        ]
        # Id breaks ties so idle threads keep a stable order
        threads.sort(key=lambda t: (-t['ttot'], t['id']))

        return {'threads': threads}

    @staticmethod
    def _filter_system_calls(node: Dict[str, Any]) -> Dict[str, Any]:
        """
        Filter a tree node to only include project code.

        System nodes are collapsed out — their project-code children are
        promoted up to the nearest project-code ancestor.

        Args:
            node: A tree node dict with name, file, children, etc.

        Returns:
            A new tree node with only project-code descendants.
        """

        def collect_project_children(n: Dict[str, Any]) -> List[Dict[str, Any]]:
            """Recursively collect project-code descendants, skipping system nodes."""
            result = []
            for child in n.get('children', []):
                if _is_project_code(child.get('file', '')):
                    # Keep this child, recursively filter its children
                    filtered = dict(child)
                    filtered['children'] = collect_project_children(child)
                    result.append(filtered)
                else:
                    # Skip this system node, promote its project-code descendants
                    result.extend(collect_project_children(child))
            return result

        filtered = dict(node)
        filtered['children'] = collect_project_children(node)
        return filtered

    @staticmethod
    def _flat_functions(stats_data: List[Dict], include_system: bool) -> List[Dict[str, Any]]:
        """
        Per-function totals of a session: the numbers the text report prints.

        The tree holds a function once per path that reaches it, so its nodes
        do not add up to the function's totals; these are those totals.  Not
        pruned, so a table still finds a function the tree's threshold dropped.

        Args:
            stats_data: List of stat dicts from _capture_stats_data().
            include_system: If False, only project code (as the tree filters).

        Returns:
            List of dicts with name, file, line, ncalls, tottime, and cumtime.
        """
        functions = []
        for entry in stats_data:
            module, lineno, name = entry['key']
            if include_system or _is_project_code(module):
                functions.append(
                    {
                        'name': name,
                        'file': module,
                        'line': lineno,
                        'ncalls': entry['ncall'],
                        'tottime': round(entry['tsub'], 6),
                        'cumtime': round(entry['ttot'], 6),
                    }
                )
        return functions

    def release(self, owner_id: str) -> None:
        """
        Release ownership if this connection owns the active session.

        Called on connection disconnect to auto-stop an abandoned session.
        If the owner_id doesn't match, this is a silent no-op.

        Args:
            owner_id: The disconnecting connection's identifier.
        """
        with self._lock:
            # Only release if this connection owns the session
            if self._active and self._owner_id == owner_id:
                # Stop yappi and clear without generating a report
                yappi.stop()
                yappi.clear_stats()
                yappi.set_context_name_callback(None)
                self._active = False
                self._owner_id = None
                self._session_name = None
                self._start_time = None

    def register_current_thread(self) -> bool:
        """
        Hook the calling thread into the active profiling session.

        yappi only hooks threads that exist at start() or that start through
        threading.Thread.  Engine worker threads get their PyThreadState lazily
        on first Python entry, so one entering mid-session stays invisible
        unless it registers itself here (the engine calls this once per thread).

        The check and the install must stay under _lock: stop() and release()
        call yappi.clear_stats(), and installing the bootstrap after that sends
        the next profile event into freed memory and crashes the process.

        Returns:
            True if the thread was hooked into an active session, False if no
            session is running.
        """
        with self._lock:
            # Installing the hook with no session active breaks yappi globally
            if not self._active:
                return False

            # yappi's per-thread bootstrap; its first event registers the context
            sys.setprofile(yappi._profile_thread_callback)
            return True

    # =========================================================================
    # PRIVATE HELPERS
    # =========================================================================

    @staticmethod
    def _build_text_report_from_data(
        stats_data: List[Dict],
        session_name: Optional[str],
        owner_id: Optional[str],
        runtime: Optional[float],
        clock_type: Optional[str] = None,
    ) -> str:
        """
        Generate a pstats-style text report from captured stats data.

        Works from the plain dicts captured by _capture_stats_data() rather than
        a live yappi stats object, so it can run outside the lock and long after
        yappi.clear_stats() freed the C-level data.  Reproduces yappi's
        print_all() layout: entries are in whatever order yappi yielded them, so
        each section sorts explicitly.

        Args:
            stats_data: Captured entries, each with key/ncall/ttot/tsub.
            session_name: Human-readable session name.
            owner_id: Connection that owned the session.
            runtime: Total profiling duration in seconds.
            clock_type: yappi clock the timings came from ('wall' or 'cpu').

        Returns:
            Formatted report string.
        """
        lines = [
            f'Session: {session_name}',
            f'Owner: {owner_id}',
            f'Duration: {runtime or 0.0:.2f}s',
            f'Clock: {clock_type or "unknown"}',
            '=' * 80,
            '',
        ]

        def section(title: str, entries: List[Dict]) -> None:
            """Append one sorted, formatted stats section."""
            lines.append(f'{title}:')
            lines.append('-' * 50)
            lines.append(_COLUMN_HEADER)
            for entry in entries:
                module, lineno, func = entry['key']
                # Match yappi's full_name: dotted for builtins, located otherwise
                full_name = f'{module}.{func}' if entry.get('builtin') else f'{module}:{lineno} {func}'
                ncall = entry['ncall']
                # yappi derives tavg; guard the division it never has to
                tavg = entry['ttot'] / ncall if ncall else 0.0
                lines.append(
                    _COLUMN_GAP.join(
                        (
                            _ltrim(full_name, _NAME_W),
                            _rtrim(ncall, _NCALL_W),
                            _rtrim(_fmt_time(entry['tsub']), _TSUB_W),
                            _rtrim(_fmt_time(entry['ttot']), _TTOT_W),
                            _rtrim(_fmt_time(tavg), _TAVG_W),
                        )
                    )
                )
            lines.append('')

        by_ttot = sorted(stats_data, key=lambda e: e['ttot'], reverse=True)
        section('FUNCTIONS BY CUMULATIVE TIME', by_ttot)

        by_tsub = sorted(stats_data, key=lambda e: e['tsub'], reverse=True)
        section('TOP 30 BY TOTAL TIME', by_tsub[:30])

        return '\n'.join(lines)

    @staticmethod
    def _capture_stats_data(func_stats: yappi.YFuncStats) -> List[Dict]:
        """
        Capture yappi function stats into a serializable structure.

        Iterates all profiled functions and their callees to build a
        list of dicts that report_tree() can use to construct the
        call-tree hierarchy.

        Args:
            func_stats: yappi's function statistics object.

        Returns:
            List of dicts, each with key, ncall, ttot, tsub, and children.
        """
        stats_list = []
        for stat in func_stats:
            # Build the unique key — relativize module path to strip server root
            func_key = (_relativize_path(stat.module), stat.lineno, stat.name)

            # Capture children (callees) with their timing.
            # NOTE: stat.children is a PROPERTY (YChildFuncStats), not a method.
            children = []
            for child in stat.children:
                child_key = (_relativize_path(child.module), child.lineno, child.name)
                children.append(
                    {
                        'key': child_key,
                        'ncall': child.ncall,
                        'ttot': child.ttot,
                        'tsub': child.tsub,
                    }
                )

            stats_list.append(
                {
                    'key': func_key,
                    'ncall': stat.ncall,
                    'ttot': stat.ttot,
                    'tsub': stat.tsub,
                    # Builtins are named 'module.name', not 'module:lineno name'
                    # (yappi.py:167). Only the text report needs this, so it is
                    # not carried on children, which only the tree consumes.
                    'builtin': bool(stat.builtin),
                    'children': children,
                }
            )

        return stats_list

    @classmethod
    def _capture_thread_data(cls) -> List[Dict]:
        """
        Capture every profiled thread together with its own function stats.

        Like _capture_stats_data(), must run before yappi.clear_stats().

        Returns:
            List of dicts, each with id, name, tid, ttot, sched_count, and
            stats — this thread's entries, shaped as _capture_stats_data()
            returns them.
        """
        threads = []
        for thread in yappi.get_thread_stats():
            # A filter dict, not get_func_stats(ctx_id=...): that drops a falsy
            # id, so thread 0 would get every thread's functions
            func_stats = yappi.get_func_stats(filter={'ctx_id': thread.id})
            threads.append(
                {
                    'id': thread.id,
                    'name': thread.name,
                    'tid': thread.tid,
                    'ttot': thread.ttot,
                    'sched_count': thread.sched_count,
                    'stats': cls._capture_stats_data(func_stats),
                }
            )

        return threads

    @staticmethod
    def _build_tree(
        stats_data: List[Dict],
        max_depth: int,
        min_pct: float,
        total_time: Optional[float] = None,
        max_nodes: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Transform captured yappi stats into a JSON-serializable call tree.

        Uses the children (callee) relationships directly provided by yappi
        to build a top-down tree.  Those are caller → callee totals, not
        paths: a function reached from several callers has one set of callee
        totals for all of them.  Each copy of the function in the tree gets
        its share of them, so the copies add up to the totals and a child
        never outweighs its parent.  Exact when the function's calls cost
        alike; an estimate otherwise.

        Args:
            stats_data: List of stat dicts from _capture_stats_data().
            max_depth: Maximum recursion depth for tree building.
            min_pct: Minimum cumtime percentage threshold for inclusion.
            total_time: Time the profiled threads ran — the base for min_pct
                        and the root's cumtime.  None sums the self times.
            max_nodes: Maximum non-root tree nodes to emit (defaults to
                       MAX_TREE_NODES).

        Returns:
            Dict with 'tree', 'total_time', 'total_calls', and 'truncated'.
        """
        return CProfileManager._build_combined_tree([stats_data], max_depth, min_pct, total_time, max_nodes=max_nodes)

    @staticmethod
    def _build_combined_tree(
        stats_sets: List[List[Dict]],
        max_depth: int,
        min_pct: float,
        total_time: Optional[float] = None,
        max_nodes: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Build one call tree over several threads' stats.

        Each node carries every thread's contribution to that path: a thread's
        contribution expands only that thread's callees, so threads never mix,
        and pruning weighs the contributions summed, so work spread thinly over
        a worker pool survives when it is significant in total.

        Args:
            stats_sets: One list of stat dicts from _capture_stats_data() per thread.
            max_depth: Maximum recursion depth for tree building.
            min_pct: Minimum cumtime percentage threshold for inclusion.
            total_time: Time the profiled threads ran — the base for min_pct
                        and the root's cumtime.  None sums the self times.
            max_nodes: Maximum non-root tree nodes to emit (defaults to
                       MAX_TREE_NODES).

        Returns:
            Dict with 'tree', 'total_time', 'total_calls', and 'truncated'.
        """
        graphs = [_CallGraph(stats_data) for stats_data in stats_sets]

        # Totals for the threshold.  Not a sum of ttot: that counts every
        # nested call again (a 5 s session summed to 412 s), which inflates
        # the threshold until real work is pruned
        if total_time is None:
            total_time = sum(entry['tsub'] for stats_data in stats_sets for entry in stats_data)
        total_calls = sum(entry['ncall'] for stats_data in stats_sets for entry in stats_data)
        min_time = total_time * (min_pct / 100.0) if total_time > 0 else 0
        limit = MAX_TREE_NODES if max_nodes is None else max(0, max_nodes)

        # A contribution is one thread's part of a node: (graph, ncall, ttot, tsub).
        # Expand best-first by max(ttot, reach) so hitting the node cap keeps the
        # heaviest paths across all roots rather than exhausting the budget on one
        # cold branch.  Iterative so tree building cannot hit recursion limits at
        # max_depth up to 500.
        builder = _TreeBuilder(limit=limit, min_time=min_time, max_depth=max_depth)

        # Root children: functions no recorded function called, with their
        # totals, and calls no recorded caller made (orphans), per thread
        starts: Dict[Tuple[str, int, str], List[Tuple[_CallGraph, float, float, float]]] = {}
        orphan_only: Dict[Tuple[str, int, str], bool] = {}
        for graph in graphs:
            for key in graph.roots:
                entry = graph.lookup[key]
                starts.setdefault(key, []).append((graph, entry['ncall'], entry['ttot'], entry['tsub']))
                orphan_only[key] = False
            for key, (ncall, ttot) in graph.orphans.items():
                tsub = graph.lookup[key]['tsub'] * graph.share(key, ncall, ttot)
                starts.setdefault(key, []).append((graph, ncall, ttot, tsub))
                orphan_only.setdefault(key, True)

        root_children: List[Dict[str, Any]] = []
        for key, parts in starts.items():
            # Orphan calls are pruned like any node unless real work hangs below
            if orphan_only[key]:
                ttot = sum(p[2] for p in parts)
                reach = sum(p[0].reach.get(key, 0.0) * p[0].share(key, p[1], p[2]) for p in parts)
                if max(ttot, reach) < min_time:
                    continue
            if builder.enqueue(key, parts, 0, frozenset(), root_children) and builder.node_count == builder.limit:
                break

        builder.expand(root_children)

        # Wrap in synthetic root node
        root = {
            'name': '<root>',
            'file': '',
            'line': 0,
            'ncalls': total_calls,
            'tottime': 0.0,
            'cumtime': round(total_time, 6),
            'children': root_children,
        }

        return {
            'tree': root,
            'total_time': round(total_time, 6),
            'total_calls': total_calls,
            'truncated': builder.truncated,
        }


# =============================================================================
# MODULE-LEVEL SINGLETON
# =============================================================================

# Every process that imports this module gets its own CProfileManager.
# eaas, model_server, and engine subprocesses each have their own instance.
profiler = CProfileManager()
