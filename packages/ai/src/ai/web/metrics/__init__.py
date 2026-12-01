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
    metrics:                 Global MetricsManager singleton (used by wrappers and nodes).
    taskMetricsBegin:        C++ lifecycle hook — called at task start.
    taskMetricsObjectBegin:  C++ lifecycle hook — called at object start (per pipe).
    taskMetricsObjectEnd:    C++ lifecycle hook — called at object end (per pipe).
    taskMetricsEnd:          C++ lifecycle hook — called at task end.
"""

from typing import Dict, Optional

from rocketlib.process import set_meter

from .metrics import metrics
from .taskhook import taskMetricsBegin, taskMetricsObjectBegin, taskMetricsObjectEnd, taskMetricsEnd


class _MetricsProcessMeter:
    """What ``self.process`` (rocketlib) charges requests through: this engine's metrics."""

    def current_request(self) -> Optional[int]:
        return metrics.current_trace()

    def add_time_to(self, request: int, timers: Dict[str, float]) -> None:
        metrics.add_time_to(request, timers)

    def hold(self, request: int) -> None:
        metrics.hold_trace_open(request)

    def release(self, request: int) -> None:
        metrics.release_trace_hold(request)

    def detach(self) -> Optional[int]:
        return metrics.set_current_trace(None)

    def restore(self, previous: Optional[int], excluded_ms: float) -> None:
        metrics.set_current_trace(previous)
        if previous is not None and excluded_ms > 0:
            metrics.exclude_thread_cpu(excluded_ms)

    def take_excluded(self) -> float:
        return metrics.take_excluded_thread_cpu()

    def exclude(self, ms: float) -> None:
        if ms > 0:
            metrics.exclude_thread_cpu(ms)


# rocketlib does not import ai: the process API charges through what is registered here
set_meter(_MetricsProcessMeter())

__all__ = [
    'metrics',
    'taskMetricsBegin',
    'taskMetricsObjectBegin',
    'taskMetricsObjectEnd',
    'taskMetricsEnd',
]
