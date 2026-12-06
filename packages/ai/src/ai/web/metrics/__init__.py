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
Metrics package — public API for pipeline billing and monitoring.

Exports:
    metrics: Global MetricsManager singleton (used by wrappers and nodes).

The engine's own entry points are private (R389): the C++ lifecycle hooks
``_taskMetricsBegin``, ``_taskMetricsObjectBegin``, ``_taskMetricsObjectEnd``
and ``_taskMetricsEnd``, the snapshot's ``_build_snapshot`` and
``_snapshot_written``, and the process meter registered with
``rocketlib.process``. This package hands the engine the hooks, the
snapshot calls and the server's line limit ONCE, as it is first imported
(``engLib._bindMetrics``; the node engine imports it first thing,
``ai.node.run``): the engine holds them from then on and never looks a name
up again, and a second binding is refused. An engine without the binding
fails this import, at its start; an engine whose metrics were never bound
refuses to start a pipeline task. The meter and the engine's own callers
hold private references taken at import (``_metrics``), so rebinding a
public name here redirects nothing the engine calls.

THE LIMIT (R389). Closed: every public call node code can make, and the
accidents (a figure or a name the engine could not write, an unbounded
snapshot, a context captured in one request and run in another's step).
Not closed, and node review's to catch: node code that deliberately
rebinds module attributes or calls private names (every name here with a
leading underscore), rewrites rocketlib or this package's classes, or runs
work on a stdlib ``threading.Thread`` or in a ``contextvars.Context()`` on
a thread of its own (that work carries no request and is charged to none);
and the LLM token counters ``ai.common.llm_adapter`` books from what a
provider answered, which are shown, never priced. Orgs sharing one engine
process are R304's. ``tests/ai/web/metrics/test_public_surface.py`` fails
on any new public name.
"""

from typing import Any, Dict, Optional

import engLib
from rocketlib.process import _set_meter

from ai.constants import CONST_SUBPROCESS_BUFFER_LIMIT as _LINE_LIMIT

from .metrics import metrics
from .taskhook import _taskMetricsBegin, _taskMetricsObjectBegin, _taskMetricsObjectEnd, _taskMetricsEnd


# The engine's own reference, taken at import: rebinding the package's public
# ``metrics`` name redirects nothing the meter calls (R389)
_metrics = metrics


class _MetricsProcessMeter:
    """What ``self.process`` (rocketlib) charges requests through: this engine's metrics."""

    def current_request(self) -> Optional[int]:
        return _metrics._current()

    def add_time_to(self, request: int, timers: Dict[str, float]) -> None:
        _metrics._add_time_to(request, timers)

    def hold(self, request: int) -> None:
        _metrics._hold_trace_open(request)

    def release(self, request: int) -> None:
        _metrics._release_trace_hold(request)

    def detach(self) -> Any:
        # No request current on this thread: neither its context's nor its step's
        return _metrics._detach()

    def restore(self, previous: Any, excluded_ms: float) -> None:
        if _metrics._restore(previous) and excluded_ms > 0:
            _metrics._exclude_thread_cpu(excluded_ms)

    def take_excluded(self) -> float:
        return _metrics._take_excluded_thread_cpu()

    def exclude(self, ms: float) -> None:
        if ms > 0:
            _metrics._exclude_thread_cpu(ms)


# rocketlib does not import ai: the process API charges through what is
# registered here, once, when the engine loads this package (ai.node.run
# imports it first thing; pipe.global.cpp at the task's start otherwise)
_set_meter(_MetricsProcessMeter())

# The engine's own entry points, handed to the engine once and held there
# (R389): the snapshot is built, written and only then marked written, and
# the task hooks are called through what is held, never by name
engLib._bindMetrics(
    _metrics._build_snapshot,
    _metrics._snapshot_written,
    _taskMetricsBegin,
    _taskMetricsObjectBegin,
    _taskMetricsObjectEnd,
    _taskMetricsEnd,
    # The longest line the server's reader takes: a longer snapshot is never written, nor marked written
    _LINE_LIMIT,
)

__all__ = ['metrics']
