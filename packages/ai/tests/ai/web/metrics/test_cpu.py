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
Unit tests for the node engine's own CPU figures (``ai.web.metrics.cpu``).

psutil, ``os.times`` and rocketlib are replaced with stand-ins: the figures
are sums over what those report, and the tests pin the sums.
"""

import importlib
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

cpu = importlib.import_module('ai.web.metrics.cpu')


class _NoSuchProcess(Exception):
    """Stand-in for psutil.NoSuchProcess."""


class _AccessDenied(Exception):
    """Stand-in for psutil.AccessDenied."""


def _times(user, system, children_user=0.0, children_system=0.0):
    """A ``cpu_times()`` result."""
    return SimpleNamespace(user=user, system=system, children_user=children_user, children_system=children_system)


@pytest.fixture
def fake_psutil(monkeypatch):
    """Replace cpu.psutil with a MagicMock whose exception types behave like psutil's."""
    fake = MagicMock()
    fake.NoSuchProcess = _NoSuchProcess
    fake.AccessDenied = _AccessDenied
    monkeypatch.setattr(cpu, 'psutil', fake)
    return fake


class TestChildrenCpu:
    """children_cpu_ms(): the reaped children's counters plus each live child's subtree."""

    def test_reaped_plus_live(self, monkeypatch, fake_psutil):
        monkeypatch.setattr(
            cpu, 'os', SimpleNamespace(times=lambda: SimpleNamespace(children_user=1.0, children_system=0.5))
        )
        fake_psutil.Process.return_value.children.return_value = [SimpleNamespace(pid=1), SimpleNamespace(pid=2)]
        monkeypatch.setattr(cpu, 'subtree_cpu_ms', lambda pid: {1: 100.0, 2: None}[pid])  # 2 exited meanwhile
        assert cpu.children_cpu_ms() == pytest.approx(1600.0)

    def test_no_children(self, monkeypatch, fake_psutil):
        monkeypatch.setattr(
            cpu, 'os', SimpleNamespace(times=lambda: SimpleNamespace(children_user=0.0, children_system=0.0))
        )
        fake_psutil.Process.return_value.children.return_value = []
        assert cpu.children_cpu_ms() == 0.0


class TestBusyCpu:
    """busy_cpu_ms(): the engine's pipe counter, once rocketlib provides it."""

    def test_absent_counter_reads_none(self, monkeypatch):
        monkeypatch.setitem(sys.modules, 'rocketlib', SimpleNamespace())
        assert cpu.busy_cpu_ms() is None

    def test_the_counter_is_read(self, monkeypatch):
        monkeypatch.setitem(sys.modules, 'rocketlib', SimpleNamespace(busyCpuMs=lambda: 42))
        assert cpu.busy_cpu_ms() == 42.0


class TestEngineCpuReader:
    """EngineCpuReader: the engine block, read at most once per gap."""

    def test_reads_at_most_once_per_gap(self, monkeypatch):
        reads = []
        monkeypatch.setattr(cpu, 'children_cpu_ms', lambda: reads.append(1) or float(len(reads)))
        monkeypatch.setattr(cpu, 'busy_cpu_ms', lambda: None)
        moments = iter([0.0, 0.5, 1.0])
        reader = cpu.EngineCpuReader(min_gap=1.0, clock=lambda: next(moments))
        assert reader() == {'children_cpu_ms': 1.0}
        assert reader() == {'children_cpu_ms': 1.0}  # within the gap: the last read
        assert reader() == {'children_cpu_ms': 2.0}
        assert len(reads) == 2

    def test_the_busy_counter_is_current_within_the_gap(self, monkeypatch):
        """Within the gap the children's walk is reused; the busy counter (one clock read) is read every time."""
        busy = iter([10.0, 25.0])
        monkeypatch.setattr(cpu, 'children_cpu_ms', lambda: 5.0)
        monkeypatch.setattr(cpu, 'busy_cpu_ms', lambda: next(busy))
        moments = iter([0.0, 0.5])
        reader = cpu.EngineCpuReader(min_gap=1.0, clock=lambda: next(moments))
        assert reader() == {'children_cpu_ms': 5.0, 'busy_cpu_ms': 10.0}
        assert reader() == {'children_cpu_ms': 5.0, 'busy_cpu_ms': 25.0}

    def test_each_walk_books_the_linked_children_right_after(self, monkeypatch):
        """A child runs on between the two reads: its request's booking still holds all the CPU the walk saw.

        A reused read within the gap walks and books nothing.
        """
        child = {'cpu': 100.0, 'booked': 0.0}
        steps = []

        def sample():
            child['cpu'] += 5.0  # the child ran on until this read
            child['booked'] = child['cpu']
            steps.append('sample')

        def walk():
            child['cpu'] += 5.0
            steps.append('walk')
            return child['cpu']

        monkeypatch.setattr(cpu, 'CHILDREN', SimpleNamespace(sample=sample))
        monkeypatch.setattr(cpu, 'children_cpu_ms', walk)
        monkeypatch.setattr(cpu, 'busy_cpu_ms', lambda: None)
        moments = iter([0.0, 0.5, 1.0])
        reader = cpu.EngineCpuReader(min_gap=1.0, clock=lambda: next(moments))
        for _ in range(3):
            block = reader()
            assert child['booked'] >= block['children_cpu_ms']
        assert steps == ['walk', 'sample', 'walk', 'sample']

    def test_busy_cpu_joins_the_block_when_provided(self, monkeypatch):
        monkeypatch.setattr(cpu, 'children_cpu_ms', lambda: 5.0)
        monkeypatch.setattr(cpu, 'busy_cpu_ms', lambda: 7.0)
        assert cpu.EngineCpuReader()() == {'children_cpu_ms': 5.0, 'busy_cpu_ms': 7.0}
