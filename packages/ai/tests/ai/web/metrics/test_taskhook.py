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
Unit tests for the task hooks' periodic snapshot and engine block wiring.

The hooks' ``metrics`` singleton and ``monitorMetrics`` are replaced with a
fresh ``MetricsManager`` and a recorder that reads that manager's snapshot,
as the engine does, so nothing reaches stdout.
"""

import importlib
import threading
from types import SimpleNamespace

import pytest

from ai.web.metrics.metrics import MetricsManager

taskhook = importlib.import_module('ai.web.metrics.taskhook')
cpu = importlib.import_module('ai.web.metrics.cpu')


@pytest.fixture
def hooked(monkeypatch):
    """A fresh MetricsManager and a recorder of every snapshot sent."""
    manager = MetricsManager()
    sent = []
    arrived = threading.Event()

    def record():
        # The engine reads the snapshot itself: no hook hands it one
        sent.append(manager._take_snapshot())
        arrived.set()

    monkeypatch.setattr(taskhook, '_metrics', manager)
    monkeypatch.setattr(taskhook, '_monitor', record)
    return manager, sent, arrived


class TestPeriodicReport:
    """A snapshot each interval while a request tree is open, and none after stop()."""

    @pytest.mark.full
    def test_sends_only_while_a_tree_is_open(self, hooked):
        manager, sent, arrived = hooked
        periodic = taskhook._PeriodicReport(0.01)
        periodic.start()
        try:
            assert not arrived.wait(0.1)  # nothing open: nothing sent
            manager._hold_trace_open(3)
            assert arrived.wait(2.0)
            assert '3' in sent[-1]['traces']
        finally:
            periodic.stop()
        count = len(sent)
        threading.Event().wait(0.05)
        assert len(sent) == count  # nothing after stop()

    @pytest.mark.full
    def test_a_closed_tree_not_yet_delivered_is_sent_while_nothing_is_open(self, hooked):
        """A closed tree whose object-end snapshot failed is sent by the next interval, not left until the next object."""
        manager, sent, arrived = hooked
        manager._close_trace(4)  # closed, and still here: its snapshot was never written
        periodic = taskhook._PeriodicReport(0.01)
        periodic.start()
        try:
            assert arrived.wait(2.0)
            assert sent[0]['traces']['4']['closed'] is True
        finally:
            periodic.stop()
        assert manager._build_snapshot()['traces'] == {}  # delivered: nothing more to send

    def test_stop_without_start_is_harmless(self, hooked):
        taskhook._PeriodicReport(0.01).stop()

    def test_the_engine_sends_several_snapshots_per_billing_report(self):
        """A running step's CPU reaches each report's split as of its last snapshot: the engine's are more frequent."""
        from ai.constants import CONST_BILLING_REPORT_INTERVAL, CONST_ENGINE_SNAPSHOT_INTERVAL

        assert taskhook._periodic._interval == CONST_ENGINE_SNAPSHOT_INTERVAL
        assert CONST_ENGINE_SNAPSHOT_INTERVAL * 3 <= CONST_BILLING_REPORT_INTERVAL


class TestHooks:
    """_taskMetricsBegin wires the engine block and starts the snapshot; _taskMetricsEnd stops it before the final one."""

    def test_begin_and_end(self, hooked, monkeypatch):
        steps = []

        class Periodic:
            def start(self):
                steps.append('start')

            def stop(self):
                steps.append('stop')

        monkeypatch.setattr(taskhook, '_periodic', Periodic())
        monkeypatch.setattr(
            taskhook, '_monitor', lambda: steps.append(('final', hooked[0]._take_snapshot().get('engine')))
        )
        monkeypatch.setattr(taskhook, 'EngineCpuReader', lambda: lambda: {'children_cpu_ms': 1.0})

        taskhook._taskMetricsBegin('task')
        assert steps == ['start']
        taskhook._taskMetricsEnd('task')
        assert steps == ['start', 'stop', ('final', {'children_cpu_ms': 1.0})]

    def test_the_first_object_sends_the_starting_snapshot_once_per_task(self, hooked, monkeypatch):
        """The task's first object sends one snapshot before it is even counted; later objects send none."""
        _manager, sent, _arrived = hooked
        monkeypatch.setattr(taskhook, '_periodic', SimpleNamespace(start=lambda: None, stop=lambda: None))
        monkeypatch.setattr(taskhook, 'EngineCpuReader', lambda: lambda: {'children_cpu_ms': 7.0, 'busy_cpu_ms': 0.0})

        taskhook._taskMetricsBegin('task')
        taskhook._taskMetricsObjectBegin('task', 0, None)
        taskhook._taskMetricsObjectBegin('task', 1, None)
        assert [report['engine'] for report in sent] == [{'children_cpu_ms': 7.0, 'busy_cpu_ms': 0.0}]
        assert 'requests' not in sent[0]['counters']

        # The next task starts again
        taskhook._taskMetricsBegin('task')
        taskhook._taskMetricsObjectBegin('task', 0, None)
        assert len(sent) == 2

    def test_a_failed_starting_snapshot_never_fails_the_object(self, hooked, monkeypatch):
        manager, sent, _arrived = hooked
        monkeypatch.setattr(taskhook, '_periodic', SimpleNamespace(start=lambda: None, stop=lambda: None))
        taskhook._taskMetricsBegin('task')

        def broken(self):
            raise RuntimeError('stdout closed')

        # On the class: the manager's attributes are slots, so no method is replaced on one
        monkeypatch.setattr(MetricsManager, '_take_snapshot', broken)
        taskhook._taskMetricsObjectBegin('task', 0, None)

        assert sent == [] and taskhook._started.is_set()

    def test_the_engine_pools_close_before_the_final_sample_and_snapshot(self, hooked, monkeypatch):
        """The pools' processes end first, so the final sample books their CPU and the final snapshot carries it."""
        steps = []
        monkeypatch.setattr(
            taskhook, '_periodic', SimpleNamespace(start=lambda: None, stop=lambda: steps.append('stop'))
        )
        monkeypatch.setattr(taskhook, '_ENGINE_POOLS', SimpleNamespace(close=lambda: steps.append('pools')))
        monkeypatch.setattr(taskhook, '_CHILDREN', SimpleNamespace(sample=lambda: steps.append('sample')))
        monkeypatch.setattr(taskhook, 'EngineCpuReader', lambda: lambda: {'children_cpu_ms': 0.0})
        monkeypatch.setattr(taskhook, '_monitor', lambda: steps.append('final'))

        taskhook._taskMetricsEnd('task')

        assert steps == ['stop', 'pools', 'sample', 'final']

    def test_the_final_snapshot_reads_the_engine_afresh(self, hooked, monkeypatch):
        """A snapshot within the gap reuses the last walk; the final one walks again, whatever the gap."""
        _manager, sent, _arrived = hooked
        children = iter([1.0, 2.0])
        monkeypatch.setattr(cpu, 'children_cpu_ms', lambda: next(children))
        monkeypatch.setattr(cpu, 'busy_cpu_ms', lambda: None)
        monkeypatch.setattr(taskhook, 'EngineCpuReader', lambda: cpu.EngineCpuReader(min_gap=3600.0))
        monkeypatch.setattr(taskhook, '_periodic', SimpleNamespace(start=lambda: None, stop=lambda: None))

        taskhook._taskMetricsBegin('task')
        taskhook._taskMetricsObjectEnd('task', 0, None)
        taskhook._taskMetricsEnd('task')

        assert [report['engine']['children_cpu_ms'] for report in sent] == [1.0, 2.0]
