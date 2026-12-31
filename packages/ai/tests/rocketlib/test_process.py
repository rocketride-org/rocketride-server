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
Unit tests for ``rocketlib.process``: the node API that starts processes, threads and event loops.

A recording meter stands in for the engine's metrics: its current request is
a context variable, as the real one is, so the tests see exactly what is
charged to which request. Child processes are real (the engine's own
interpreter, running a short script), so their CPU is the operating
system's, read the way the engine reads it.
"""

import asyncio
import concurrent.futures
import contextvars
import importlib
import os
import subprocess
import sys
import threading
import time
from collections import deque
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from rocketlib.filters import IGlobalBase, IInstanceBase
from tests.thread_cpu import another_thread_reads_cpu, assert_booked_once, run_long_step

process = importlib.import_module('rocketlib.process')

#: A child that burns the given CPU seconds, then exits
BURN = 'import time\nend = time.process_time() + {seconds}\nwhile time.process_time() < end:\n    pass\n'

#: A child that burns the given CPU seconds, then waits for its stdin to close before it exits
BURN_THEN_WAIT = BURN + 'import sys\nsys.stdin.read()\n'

#: A worker that burns 0.5 s of CPU for each line it reads, then answers
WORKER = (
    'import sys, time\n'
    'for line in sys.stdin:\n'
    '    end = time.process_time() + 0.5\n'
    '    while time.process_time() < end:\n'
    '        pass\n'
    "    print('done', flush=True)\n"
)


def _burn(seconds):
    """Burn ``seconds`` of the calling thread's CPU."""
    end = time.thread_time() + seconds
    while time.thread_time() < end:
        pass


class RecordingMeter:
    """A meter whose current request is a context variable, recording every charge and hold."""

    def __init__(self):
        self.request = contextvars.ContextVar('test_request', default=None)
        self.booked = []
        self.holds = {}
        self.restored = []
        self._lock = threading.Lock()

    def current_request(self):
        return self.request.get()

    def add_time_to(self, request, timers):
        with self._lock:
            self.booked.append((request, dict(timers)))

    def hold(self, request):
        with self._lock:
            self.holds[request] = self.holds.get(request, 0) + 1

    def release(self, request):
        with self._lock:
            self.holds[request] = self.holds.get(request, 0) - 1

    def detach(self):
        previous = self.request.get()
        self.request.set(None)
        return previous

    def restore(self, previous):
        self.request.set(previous)
        # The request an engine-work block was detached from (a block nested in one detaches from none)
        if previous is not None:
            with self._lock:
                self.restored.append(previous)

    def total(self, request, name):
        with self._lock:
            return sum(timers.get(name, 0.0) for booked, timers in self.booked if booked == request)


@pytest.fixture
def meter():
    """Register a recording meter for the test; the previous one comes back after."""
    recording = RecordingMeter()
    previous = process._meter
    process._set_meter(recording)
    yield recording
    process._set_meter(previous)


@pytest.fixture(autouse=True)
def pools_definable():
    """
    Let a test define pools outside a node global's beginGlobal: the test-only way in.

    Pools are defined in beginGlobal alone; these tests define them on a
    scope of their own, as beginGlobal would. A test that checks the rule
    itself enters ``process._defining_pools(False)``. The flag is a context
    variable, so threads the test starts do not carry it.
    """
    with process._defining_pools():
        yield


@pytest.fixture(params=[False, True], ids=['startup-unpaid', 'startup-billed'])
def startup_billed(request, monkeypatch):
    """Both positions of the operator's switch (RR_POOL_STARTUP_BILLED): unpaid is the default."""
    monkeypatch.setattr(process, '_POOL_STARTUP_BILLED', request.param)
    return request.param


# ============================================================================
# subtree_cpu_ms
# ============================================================================


class _NoSuchProcess(Exception):
    """Stand-in for psutil.NoSuchProcess."""


class _AccessDenied(Exception):
    """Stand-in for psutil.AccessDenied."""


@pytest.fixture
def fake_psutil(monkeypatch):
    """Replace process.psutil with a MagicMock whose exception types behave like psutil's."""
    fake = MagicMock()
    fake.NoSuchProcess = _NoSuchProcess
    fake.AccessDenied = _AccessDenied
    monkeypatch.setattr(process, 'psutil', fake)
    return fake


def _times(user, system, children_user=0.0, children_system=0.0):
    """A ``cpu_times()`` result."""
    return SimpleNamespace(user=user, system=system, children_user=children_user, children_system=children_system)


class TestSubtreeCpu:
    """subtree_cpu_ms(): a live process, its live descendants, and what they reaped."""

    def test_sums_the_process_and_its_descendants(self, fake_psutil):
        root = MagicMock()
        root.cpu_times.return_value = _times(1.0, 0.5, children_user=0.25)  # a reaped grandchild included
        descendant = MagicMock()
        descendant.cpu_times.return_value = _times(2.0, 0.0)
        root.children.return_value = [descendant]
        fake_psutil.Process.return_value = root
        assert process.subtree_cpu_ms(10) == pytest.approx(3750.0)

    def test_a_gone_process_reads_none(self, fake_psutil):
        fake_psutil.Process.side_effect = _NoSuchProcess('gone')
        assert process.subtree_cpu_ms(10) is None

    def test_a_descendant_that_vanishes_is_skipped(self, fake_psutil):
        root = MagicMock()
        root.cpu_times.return_value = _times(1.0, 0.0)
        vanished = MagicMock()
        vanished.cpu_times.side_effect = _NoSuchProcess('gone')
        root.children.return_value = [vanished]
        fake_psutil.Process.return_value = root
        assert process.subtree_cpu_ms(10) == pytest.approx(1000.0)

    def test_a_whole_read_refuses_a_descendant_it_could_not_read(self, fake_psutil):
        root = MagicMock()
        root.cpu_times.return_value = _times(1.0, 0.0)  # read before its parent reaped it: not in here either
        vanished = MagicMock()
        vanished.cpu_times.side_effect = _NoSuchProcess('reaped')
        unreadable = MagicMock()
        unreadable.cpu_times.side_effect = _AccessDenied('another user')
        fake_psutil.Process.return_value = root
        root.children.return_value = [vanished]
        assert process.subtree_cpu_ms(10, whole=True) is None
        # Its CPU reaches the parent's reaped counters once the parent waits for it
        root.children.return_value = [unreadable]
        assert process.subtree_cpu_ms(10, whole=True) is None
        assert process.subtree_cpu_ms(10) == pytest.approx(1000.0)  # a periodic read stays best effort

    @pytest.mark.parametrize('failure', [_AccessDenied('denied'), _NoSuchProcess('gone')])
    def test_a_process_whose_own_cpu_cannot_be_read_has_no_figure(self, fake_psutil, failure):
        root = MagicMock()
        root.cpu_times.side_effect = failure
        root.children.return_value = []
        fake_psutil.Process.return_value = root
        assert process.subtree_cpu_ms(10) is None  # not a measured zero
        assert process.subtree_cpu_ms(10, whole=True) is None
        root.cpu_times.side_effect = None
        root.cpu_times.return_value = _times(0.0, 0.0)
        assert process.subtree_cpu_ms(10) == 0.0  # a process that used nothing still reads zero


# ============================================================================
# Child processes
# ============================================================================


class TestChildren:
    """A child is charged to the request that started it, and holds that request open until it is reaped."""

    def test_a_child_is_charged_to_the_request_that_started_it(self, meter):
        meter.request.set(7)
        child = process.MeteredPopen([sys.executable, '-c', BURN_THEN_WAIT.format(seconds=0.5)], stdin=subprocess.PIPE)
        assert meter.holds == {7: 1}
        # Live reads while it is alive (without os.wait4 its reap reports nothing):
        # it waits for the test, so a late first read still sees it running
        deadline = time.monotonic() + 30
        while meter.total(7, 'cpu_child') < 400.0 and time.monotonic() < deadline:
            process._CHILDREN.sample()
            time.sleep(0.05)
        child.stdin.close()
        child.wait()
        assert meter.total(7, 'cpu_child') >= 400.0
        assert meter.holds == {7: 0}

    @pytest.mark.skipif(not process.HAS_WAIT4, reason='the reap reports a child CPU only where os.wait4 exists')
    def test_the_reap_reports_the_childs_whole_cpu(self, meter):
        meter.request.set(8)
        child = process.MeteredPopen([sys.executable, '-c', BURN.format(seconds=0.5)])
        child.wait()  # no live read at all: the reap alone charges it
        assert meter.total(8, 'cpu_child') >= 450.0
        assert meter.holds == {8: 0}

    def test_a_child_started_outside_any_request_is_charged_to_none(self, meter):
        child = process.MeteredPopen([sys.executable, '-c', 'pass'])
        child.wait()
        assert meter.booked == [] and meter.holds == {}

    def test_a_child_dropped_before_it_is_reaped_is_charged_at_its_reap(self, meter):
        meter.request.set(14)
        child = process.MeteredPopen([sys.executable, '-c', BURN.format(seconds=0.3)])
        pid = child.pid
        del child  # dropped while it runs, never waited for
        deadline = time.monotonic() + 30
        while process._process_state(pid)[1] and time.monotonic() < deadline:
            time.sleep(0.05)
        # The next Popen reaps what subprocess was left to reap (with waitpid, which reports no CPU)
        subprocess.run([sys.executable, '-c', 'pass'])
        process._CHILDREN.sample()
        assert meter.holds == {14: 0}
        if process.HAS_WAIT4:
            assert meter.total(14, 'cpu_child') >= 250.0


class TestRun:
    """ProcessApi.run behaves as subprocess.run."""

    def test_captures_the_output(self, meter):
        done = process.ProcessApi().run([sys.executable, '-c', 'print(42)'], capture_output=True, text=True)
        assert done.returncode == 0 and done.stdout.strip() == '42'

    def test_check_raises_on_a_failed_child(self, meter):
        with pytest.raises(subprocess.CalledProcessError) as raised:
            process.ProcessApi().run([sys.executable, '-c', 'raise SystemExit(3)'], check=True)
        assert raised.value.returncode == 3

    @pytest.mark.full
    def test_a_timeout_kills_the_child(self, meter):
        with pytest.raises(subprocess.TimeoutExpired):
            process.ProcessApi().run([sys.executable, '-c', 'import time; time.sleep(30)'], timeout=3)

    def test_conflicting_options_are_refused_before_a_child_starts(self, meter, monkeypatch):
        started = MagicMock(side_effect=AssertionError('a child was started'))
        monkeypatch.setattr(process, 'MeteredPopen', started)
        with pytest.raises(ValueError):
            process.ProcessApi().run([sys.executable, '-c', 'pass'], input='x', stdin=subprocess.PIPE)
        with pytest.raises(ValueError):
            process.ProcessApi().run([sys.executable, '-c', 'pass'], capture_output=True, stderr=subprocess.STDOUT)
        started.assert_not_called()

    @pytest.mark.skipif(os.name == 'nt', reason='Windows collects the output after the kill, as subprocess.run does')
    @pytest.mark.full
    def test_a_timeout_is_kept_when_a_descendant_holds_the_output_open(self, meter):
        # The child's own child inherits its stdout and outlives the kill
        script = (
            'import subprocess, sys, time\n'
            "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(8)'])\n"
            'time.sleep(30)\n'
        )
        started = time.monotonic()
        with pytest.raises(subprocess.TimeoutExpired):
            process.ProcessApi().run([sys.executable, '-c', script], capture_output=True, timeout=1)
        assert time.monotonic() - started < 5.0


# ============================================================================
# Threads and event loops
# ============================================================================


class TestThreads:
    """Work handed to a thread runs in its starter's context and is charged to its starter's request."""

    def test_submit_charges_the_submitting_request(self, meter):
        meter.request.set(5)
        release = threading.Event()

        def work():
            release.wait()
            _burn(0.2)
            return meter.current_request()

        future = process.ProcessApi().submit(work)
        meter.request.set(6)  # a later request on this thread changes nothing for the submitted work
        release.set()
        assert future.result() == 5
        assert meter.total(5, 'cpu_thread') >= 150.0
        assert meter.total(6, 'cpu_thread') == 0.0

    def test_a_thread_charges_its_starters_request(self, meter):
        meter.request.set(4)
        started = process.ProcessApi().thread(_burn, 0.2)
        started.join()
        assert meter.total(4, 'cpu_thread') >= 150.0

    def test_detached_work_is_charged_to_none(self, meter):
        meter.request.set(3)
        seen = process.METERED_EXECUTOR._submit_detached(meter.current_request).result()
        assert seen is None and meter.booked == []

    def test_run_async_uses_the_metered_pool_and_leaves_it_running(self, meter):
        meter.request.set(2)

        async def main():
            await asyncio.to_thread(_burn, 0.2)
            return 'ok'

        assert process.ProcessApi().run_async(main()) == 'ok'
        assert meter.total(2, 'cpu_thread') >= 150.0
        # The loop's shutdown left the shared pool running
        assert process.ProcessApi().submit(lambda: 'still running').result() == 'still running'

    def test_run_async_waits_for_the_work_its_loop_left_running(self, meter, monkeypatch):
        release, finished = threading.Event(), threading.Event()
        jobs_waited_for = []
        wait_all = process.wait_all

        def probe(jobs):
            # The shutdown has reached its wait: only now may the work end
            jobs_waited_for.append([job.done() for job in jobs])
            release.set()
            return wait_all(jobs)

        monkeypatch.setattr(process, 'wait_all', probe)

        def work():
            assert release.wait(30)
            finished.set()

        async def main():
            asyncio.get_running_loop().run_in_executor(None, work)  # never awaited

        try:
            process.ProcessApi().run_async(main())
        finally:
            release.set()  # a shutdown that never waited leaves the work blocked
        # As asyncio.run does: the loop's shutdown waited for this loop's job, still running then
        assert jobs_waited_for == [[False]]
        assert finished.is_set()

    def test_a_pool_of_the_nodes_own_is_metered_and_shut_down_by_the_node(self, meter):
        meter.request.set(12)
        pool = process.ProcessApi().new_executor(max_workers=1)
        assert pool.submit(_burn, 0.2).result() is None
        pool.shutdown(wait=True, cancel_futures=True)
        assert meter.total(12, 'cpu_thread') >= 150.0
        # Its shutdown is its own: the shared pool still runs
        assert process.ProcessApi().submit(lambda: 'still running').result() == 'still running'

    def test_a_loop_of_the_nodes_own_uses_the_metered_pool_and_closes_alone(self, meter):
        meter.request.set(13)
        loop = process.ProcessApi().new_event_loop()
        try:
            loop.run_until_complete(loop.run_in_executor(None, _burn, 0.2))
        finally:
            loop.close()
        assert meter.total(13, 'cpu_thread') >= 150.0
        assert process.ProcessApi().submit(lambda: 'still running').result() == 'still running'


class _HandClocks:
    """Thread clocks a test moves by hand (ms), readable from any thread: the table's clock maker."""

    def __init__(self):
        self.now = {}
        self.failing = False

    def __call__(self):
        ident = threading.get_ident()
        self.now.setdefault(ident, 0.0)

        def read():
            if self.failing:
                raise OSError('the clock cannot be read')
            return self.now[ident]

        return read

    def use(self, ms):
        """The calling thread uses ``ms`` of CPU, also before the table first reads it."""
        ident = threading.get_ident()
        self.now[ident] = self.now.get(ident, 0.0) + ms


class TestThreadTable:
    """_THREADS: a thread's CPU goes to its innermost frame's request, settled at each frame edge and each snapshot."""

    def test_a_sample_books_a_running_frames_cpu_and_its_end_only_the_rest(self, meter):
        clocks = _HandClocks()
        table = process._ThreadTable(clocks)
        frame = table.begin(5)
        clocks.use(300.0)
        table.sample()  # the step still runs: what it used so far is its request's now
        assert meter.booked == [(5, {'cpu_thread': 300.0})]
        clocks.use(200.0)
        table.end(frame)
        clocks.use(700.0)  # after its end the thread's CPU is nobody's
        table.sample()
        assert meter.booked == [(5, {'cpu_thread': 300.0}), (5, {'cpu_thread': 200.0})]

    def test_the_innermost_frame_takes_the_threads_cpu(self, meter):
        """A step (5) runs engine work (None) and a coroutine step (6): each ms goes to one frame, once."""
        clocks = _HandClocks()
        table = process._ThreadTable(clocks)
        step = table.begin(5)
        clocks.use(100.0)
        engine = table.begin(None)
        clocks.use(50.0)
        table.sample()
        clocks.use(50.0)
        table.end(engine)
        coroutine = table.begin(6)
        clocks.use(30.0)
        table.end(coroutine)
        clocks.use(20.0)
        table.end(step)
        assert meter.total(5, 'cpu_thread') == 120.0
        assert meter.total(6, 'cpu_thread') == 30.0
        assert sum(timers['cpu_thread'] for _, timers in meter.booked) == 150.0  # the engine work's 100: none's

    def test_a_threads_cpu_outside_its_frames_is_nobodys(self, meter):
        clocks = _HandClocks()
        table = process._ThreadTable(clocks)
        clocks.use(1000.0)  # a pool thread's life before the item
        frame = table.begin(5)
        clocks.use(10.0)
        table.end(frame)
        clocks.use(500.0)  # between two items
        frame = table.begin(5)
        clocks.use(10.0)
        table.end(frame)
        assert meter.total(5, 'cpu_thread') == 20.0

    def test_a_read_that_fails_is_skipped_and_the_frames_end_books_it(self, meter):
        clocks = _HandClocks()
        table = process._ThreadTable(clocks)
        frame = table.begin(5)
        clocks.use(100.0)
        clocks.failing = True
        table.sample()
        assert meter.booked == []
        clocks.failing = False
        clocks.use(50.0)
        table.end(frame)
        assert meter.total(5, 'cpu_thread') == 150.0

    def test_a_read_that_fails_as_a_frame_begins_never_books_the_time_before_it(self, meter):
        clocks = _HandClocks()
        table = process._ThreadTable(clocks)
        frame = table.begin(5)
        table.end(frame)  # marked at 0
        clocks.use(1000.0)  # between two items: nobody's
        clocks.failing = True
        frame = table.begin(6)
        clocks.failing = False
        clocks.use(10.0)
        table.sample()  # the first read of this frame: its mark
        clocks.use(20.0)
        table.end(frame)
        assert meter.total(6, 'cpu_thread') == 20.0  # never the 1000 ms before it

    def test_an_edge_left_unread_gives_neither_frame_the_others_cpu(self, meter):
        """A read that fails where a frame begins or ends inside another: the CPU around that edge is nobody's."""
        clocks = _HandClocks()
        table = process._ThreadTable(clocks)
        outer = table.begin(5)
        clocks.use(100.0)
        table.sample()  # 5: 100
        clocks.use(10.0)  # 5's, but its edge is left unread
        clocks.failing = True
        inner = table.begin(6)
        clocks.failing = False
        clocks.use(20.0)  # 6's, before its first read
        table.sample()  # the first read inside 6: its mark
        clocks.use(30.0)
        table.sample()  # 6: 30
        clocks.use(5.0)  # 6's, but its end is left unread
        clocks.failing = True
        table.end(inner)
        clocks.failing = False
        clocks.use(40.0)  # 5's again, before the next read
        table.sample()  # the first read after the edge: its mark
        clocks.use(60.0)
        table.end(outer)  # 5: 60
        assert meter.total(5, 'cpu_thread') == 160.0  # never 6's 5 ms
        assert meter.total(6, 'cpu_thread') == 30.0  # never 5's 10 ms

    def test_a_frame_ended_out_of_turn_leaves_the_frame_inside_it_running(self, meter):
        clocks = _HandClocks()
        table = process._ThreadTable(clocks)
        outer = table.begin(5)
        inner = table.begin(6)
        clocks.use(10.0)
        table.end(outer)  # not the innermost: the inner frame keeps the thread
        clocks.use(20.0)
        table.end(inner)
        clocks.use(40.0)
        table.sample()
        assert meter.total(5, 'cpu_thread') == 0.0
        assert meter.total(6, 'cpu_thread') == 30.0

    def test_a_thread_whose_clock_only_it_can_read_is_settled_at_its_frames_edges(self, meter):
        """A platform with no way to read another thread's clock: the frame books at its end, as before."""
        table = process._ThreadTable(lambda: None)
        burnt, release = threading.Event(), threading.Event()

        def work():
            frame = table.begin(5)
            _burn(0.2)
            burnt.set()
            assert release.wait(30)
            table.end(frame)

        worker = threading.Thread(target=work)
        worker.start()
        try:
            assert burnt.wait(30)
            table.sample()
            assert meter.booked == []
        finally:
            release.set()
            worker.join()
        assert meter.total(5, 'cpu_thread') >= 150.0

    def test_every_supported_platform_reads_a_threads_cpu_from_another(self):
        """Linux, Windows and macOS: no fallback to booking at the end (macOS is checked in CI only)."""
        if sys.platform.startswith('linux') or sys.platform in ('win32', 'darwin'):
            assert process._clock_of_this_thread() is not None

    def test_another_threads_clock_reads_its_own_cpu(self):
        """The reader a thread made, called from another thread, agrees with the thread's own clock."""
        made, burnt, release = [], threading.Event(), threading.Event()

        def work():
            made.append(process._clock_of_this_thread())
            _burn(0.2)
            made.append(time.thread_time() * 1000.0)
            burnt.set()
            assert release.wait(30)

        worker = threading.Thread(target=work)
        worker.start()
        try:
            assert burnt.wait(30)
            clock, own = made
            if clock is None:
                pytest.skip('no reader of another thread here')
            read = clock()  # from this thread, while the worker waits
        finally:
            release.set()
            worker.join()
        # The same counter read later from outside: no lower, and at most a clock tick plus the last steps higher
        assert own - 0.5 <= read <= own + 25.0
        assert read >= 150.0

    def test_a_long_item_on_the_metered_pool_weighs_while_it_runs(self, meter):
        """The snapshot path: _THREADS.sample() books what a running item used so far, the end the rest."""
        if not another_thread_reads_cpu():
            pytest.skip('no reader of another thread here: an item books its CPU at its end only')
        meter.request.set(5)

        def read():
            process._THREADS.sample()
            return meter.total(5, 'cpu_thread')

        running, final, own = run_long_step(lambda work: process.ProcessApi().submit(work).result, read)
        assert running >= 250.0, 'the running item weighed before its end'
        assert len([request for request, _ in meter.booked if request == 5]) == 2
        assert_booked_once(final, own)

    def test_a_thread_that_outlives_its_forgotten_tree_never_reopens_it(self, monkeypatch):
        """The engine's own meter: once the thread's tree is delivered and forgotten, its CPU goes to the totals only."""
        package = importlib.import_module('ai.web.metrics')
        module = importlib.import_module('ai.web.metrics.metrics')
        monkeypatch.setattr(module, 'CONST_DELIVERED_TRACES', 2)
        manager = module.MetricsManager()
        monkeypatch.setattr(package, '_metrics', manager)
        monkeypatch.setattr(process, '_meter', package._MetricsProcessMeter())
        clocks = _HandClocks()
        monkeypatch.setattr(process, '_THREADS', process._ThreadTable(clocks))
        started, release = threading.Event(), threading.Event()

        def work():
            clocks.use(100.0)
            started.set()
            release.wait(30)

        previous = manager._set_current_trace(1)
        worker = process.ProcessApi().thread(work)
        manager._set_current_trace(previous)
        try:
            assert started.wait(30)
            process._THREADS.sample()
            manager._close_trace(1)
            # The request is still tracked: its thread's CPU is on its tree
            assert manager._take_snapshot()['traces']['1']['timers'] == {'cpu_thread': 100.0}
            for later in (2, 3):  # enough deliveries to push tree 1 out of the remembered ones
                manager._close_trace(later)
                manager._take_snapshot()
            clocks.now[worker.ident] += 50.0  # the thread runs on
            process._THREADS.sample()
            report = manager._take_snapshot()
        finally:
            release.set()
            worker.join()
        assert report['traces'] == {}
        assert report['timers']['cpu_thread'] == 150.0
        assert manager._has_undelivered_traces() is False  # nothing keeps the periodic snapshot going

    def test_a_reader_that_is_made_but_cannot_read_leaves_the_thread_to_its_own_clock(self, monkeypatch):
        """A reader that fails its first read is not used: the thread settles at its frames' edges, and it is said once."""

        def unreadable(clock):
            raise OSError('the clock cannot be read')

        said = []
        clocks = SimpleNamespace(pthread_getcpuclockid=lambda ident: 7, clock_gettime=unreadable)
        monkeypatch.setattr(process, 'time', clocks)
        monkeypatch.setattr(process, '_clock_unavailable', said.append)
        assert process._clock_of_this_thread() is None
        assert len(said) == 1


class TestLoops:
    """A loop of the node's own books each task's steps to the request the task was made in, once."""

    @staticmethod
    def _start(api):
        """A new_event_loop loop running forever on a self.process thread, as a runner keeps one."""
        loop = api.new_event_loop()
        return loop, api.thread(loop.run_forever)

    @staticmethod
    def _stop(loop, runner):
        loop.call_soon_threadsafe(loop.stop)
        runner.join()
        loop.close()

    @pytest.mark.full
    def test_a_coroutine_handed_to_a_loop_thread_is_charged_to_its_submitter_once(self, meter):
        api = process.ProcessApi()
        meter.request.set(31)  # the loop's thread starts inside request 31: its own meter charges 31
        loop, runner = self._start(api)

        async def work():
            _burn(0.2)
            await asyncio.sleep(0)
            _burn(0.1)
            return 'done'

        try:
            meter.request.set(32)
            assert asyncio.run_coroutine_threadsafe(work(), loop).result(timeout=30) == 'done'
        finally:
            self._stop(loop, runner)
        assert meter.total(32, 'cpu_thread') >= 250.0
        # The thread's own meter, booked as the thread ends, leaves out what the steps booked
        assert meter.total(31, 'cpu_thread') < 100.0

    def test_a_task_made_with_no_request_books_nothing(self, meter):
        api = process.ProcessApi()
        meter.request.set(33)
        loop, runner = self._start(api)

        async def work():
            _burn(0.1)

        try:
            meter.request.set(None)
            asyncio.run_coroutine_threadsafe(work(), loop).result(timeout=30)
        finally:
            self._stop(loop, runner)
        # Nothing for the task itself; the meter around its thread still has its CPU
        assert {request for request, _ in meter.booked} == {33}
        assert meter.total(33, 'cpu_thread') >= 70.0

    def test_a_metered_task_keeps_a_tasks_semantics(self, meter):
        meter.request.set(34)
        marker = contextvars.ContextVar('marker', default=None)
        loop = process.ProcessApi().new_event_loop()

        async def returns():
            _burn(0.05)
            await asyncio.sleep(0)
            return marker.get()

        async def raises():
            await asyncio.sleep(0)
            raise ValueError('boom')

        async def absorbs_cancel():
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                return 'cleaned up'

        async def driver():
            marker.set('seen')
            seen = await asyncio.create_task(returns())  # a copy of the context it was made in
            with pytest.raises(ValueError, match='boom'):
                await asyncio.create_task(raises())
            sleeper = asyncio.create_task(asyncio.sleep(30))
            await asyncio.sleep(0)
            sleeper.cancel()
            with pytest.raises(asyncio.CancelledError):
                await sleeper
            absorbing = asyncio.create_task(absorbs_cancel())
            await asyncio.sleep(0)
            absorbing.cancel()
            return seen, sleeper.cancelled(), await absorbing, asyncio.current_task().get_coro().__qualname__

        try:
            seen, cancelled, absorbed, name = loop.run_until_complete(driver())
        finally:
            loop.close()
        assert (seen, cancelled, absorbed) == ('seen', True, 'cleaned up')
        assert name.endswith('driver')  # the task still shows its coroutine
        assert meter.total(34, 'cpu_thread') >= 30.0

    def test_cancellation_and_exceptions_cross_the_loop_thread_unchanged(self, meter):
        api = process.ProcessApi()
        meter.request.set(35)
        loop, runner = self._start(api)
        started, cancelled = threading.Event(), threading.Event()

        async def raises():
            await asyncio.sleep(0)
            raise ValueError('boom')

        async def waits():
            started.set()
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                cancelled.set()
                raise

        try:
            with pytest.raises(ValueError, match='boom'):
                asyncio.run_coroutine_threadsafe(raises(), loop).result(timeout=30)
            future = asyncio.run_coroutine_threadsafe(waits(), loop)
            assert started.wait(30)
            future.cancel()
            assert cancelled.wait(30)
            with pytest.raises(concurrent.futures.CancelledError):
                future.result(timeout=30)
        finally:
            self._stop(loop, runner)

    def test_a_task_made_inside_its_own_context_is_metered(self, meter):
        meter.request.set(37)
        loop = process.ProcessApi().new_event_loop()

        async def work():
            _burn(0.05)
            return 'done'

        try:
            context = contextvars.copy_context()
            task = context.run(loop.create_task, work(), context=context)  # made from inside the context it runs in
            assert loop.run_until_complete(task) == 'done'
        finally:
            loop.close()
        assert meter.total(37, 'cpu_thread') >= 30.0

    @pytest.mark.full
    def test_the_engines_own_meter_counts_each_ms_once(self, meter, monkeypatch):
        """_metered, a loop's step meter and engine work through ai.web.metrics' meter, on metrics of the test's own."""
        import ai.web.metrics as web_metrics
        from ai.web.metrics.metrics import MetricsManager

        fresh = MetricsManager()
        monkeypatch.setattr(web_metrics, '_metrics', fresh)
        monkeypatch.setattr(process, '_meter', web_metrics._MetricsProcessMeter())
        api = process.ProcessApi()

        async def step():
            _burn(0.5)

        def work():
            with process._engine_work():  # a node global built on this thread: not the request's
                _burn(0.5)
            loop = api.new_event_loop()
            try:
                loop.run_until_complete(step())  # the step is the innermost frame: its CPU is not this thread's frame's
            finally:
                loop.close()
            _burn(0.05)

        previous = fresh._set_current_trace(42)
        try:
            api.thread(work).join()
        finally:
            fresh._set_current_trace(previous)
        # 500 for the step and 50 on the thread; engine work or a step counted twice would add 500. _burn spins on
        # the thread's own CPU, so load never shrinks a burn, it only adds overhead, and the clock reads in ticks
        # (15.625 ms on Windows): one count reads 550 plus overhead, a double count at least 1050 less a tick. The
        # bound sits between them with room on both sides, so a failure says which one it was
        assert 500.0 <= fresh._trace_timer(42, 'cpu_thread') < 800.0

    @pytest.mark.full
    def test_engine_work_left_on_a_pooled_thread_is_not_taken_off_the_next_item(self, monkeypatch):
        """N1: engine work a pool thread ran before an item is neither the item's nor taken off it."""
        import ai.web.metrics as web_metrics
        from ai.web.metrics.metrics import MetricsManager

        fresh = MetricsManager()
        monkeypatch.setattr(web_metrics, '_metrics', fresh)
        monkeypatch.setattr(process, '_meter', web_metrics._MetricsProcessMeter())

        def engine_work():
            with process._engine_work():
                _burn(0.3)

        # The pool's one thread runs 300 ms of engine work before it runs anything
        pool = process.MeteredExecutor(max_workers=1, initializer=engine_work)

        previous = fresh._set_current_trace(43)
        try:
            pool.submit(_burn, 0.1).result()
        finally:
            fresh._set_current_trace(previous)
            pool.shutdown()
        # Taken off the item, the pool thread's 300 ms of engine work would leave it nothing
        assert 80.0 <= fresh._trace_timer(43, 'cpu_thread') < 200.0

    @pytest.mark.full
    def test_engine_work_in_a_loop_step_on_a_metered_thread_counts_once(self, monkeypatch):
        """N1: a step's engine work comes off the step, and the step off the thread's own meter: each ms counted once."""
        import ai.web.metrics as web_metrics
        from ai.web.metrics.metrics import MetricsManager

        fresh = MetricsManager()
        monkeypatch.setattr(web_metrics, '_metrics', fresh)
        monkeypatch.setattr(process, '_meter', web_metrics._MetricsProcessMeter())
        api = process.ProcessApi()

        async def step():
            with process._engine_work():  # a node global built inside the step: not the request's
                _burn(0.2)
            _burn(0.1)

        def work():
            loop = api.new_event_loop()
            try:
                loop.run_until_complete(step())  # the step books 100; its 300 are none's (innermost frames)
            finally:
                loop.close()
            _burn(0.05)

        previous = fresh._set_current_trace(44)
        try:
            api.thread(work).join()
        finally:
            fresh._set_current_trace(previous)
        # 100 for the step and 50 on the thread; the engine work counted would add 200, the step twice 100
        assert 120.0 <= fresh._trace_timer(44, 'cpu_thread') < 240.0

    @pytest.mark.full
    def test_engine_work_inside_a_step_is_not_the_requests(self, meter):
        meter.request.set(36)
        loop = process.ProcessApi().new_event_loop()

        async def builds():
            with process._engine_work():
                _burn(0.15)
            _burn(0.1)

        try:
            loop.run_until_complete(builds())
        finally:
            loop.close()
        assert 70.0 <= meter.total(36, 'cpu_thread') < 200.0

    def test_a_meter_registered_inside_the_block_does_not_take_the_previous_ones_place(self):
        """R579: the block must detach and restore on ONE meter, whichever is current at its start.

        ai.web.metrics registers the real meter when it first loads, and what
        runs inside this block is beginGlobal - where a node does its first
        imports and asks for its credential. So a node importing an SDK that
        pulls metrics in transitively rebinds the global mid-block. Reading it
        twice gave the NEW meter the OLD one's detach value: starting under
        the no-op meter, whose detach returns None, and finishing under a real
        one raised TypeError out of the finally, which also masked whatever
        the block was doing.
        """
        restored = []

        class _TupleMeter(process._NoMeter):
            """A meter whose detach value is a TUPLE, as the real one's is.

            This is the part that makes the bug bite rather than pass
            quietly: ai.web.metrics hands its own state back through
            restore and unpacks it, so being given another meter's None
            raises instead of being ignored.
            """

            def detach(self):
                return (41, 0.0)

            def restore(self, previous):
                request, charged = previous  # raises on another meter's None
                restored.append((request, charged))

        started = process._NoMeter()  # detach() returns None
        arrived = _TupleMeter()
        previous = process._meter
        process._set_meter(started)
        try:
            with process._engine_work():
                # The import that registers the real meter, as it happens
                process._set_meter(arrived)
                _burn(0.02)
        finally:
            process._set_meter(previous)

        # The meter that arrived mid-block was never asked to restore
        # something it had not detached. Before the fix this did not get
        # this far: its restore unpacked the no-op meter's None
        assert restored == [], 'the arriving meter restored nothing of the previous one'


# ============================================================================
# Pools
# ============================================================================


class _Thing:
    """A pool item with a close() of its own."""

    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True


class TestPools:
    """get/put, the cap, waiting, closing, and an item a request forgot."""

    def test_get_put_and_the_cap(self, meter):
        scope = process.PoolScope(shared=False)
        scope.define_pool('w', create=_Thing, max_items=2)
        first = scope.get('w')
        scope.get('w')  # the second item: the pool is now at its cap
        with pytest.raises(TimeoutError):
            scope.get('w', timeout=0.1)
        scope.put('w', first)
        assert scope.get('w', timeout=0.1) is first  # the idle item is reused, none is made

    def test_a_waiting_get_receives_the_item_put_back(self, meter):
        scope = process.PoolScope(shared=False)
        scope.define_pool('w', create=_Thing, max_items=1)
        held = scope.get('w')
        threading.Timer(0.1, scope.put, args=('w', held)).start()
        assert scope.get('w', timeout=5) is held

    def test_put_refuses_an_item_twice_or_a_stranger(self, meter):
        scope = process.PoolScope(shared=False)
        scope.define_pool('w', create=_Thing, max_items=1)
        item = scope.get('w')
        scope.put('w', item)
        with pytest.raises(ValueError):
            scope.put('w', item)
        with pytest.raises(ValueError):
            scope.put('w', _Thing())

    def test_discard_and_validate_close_the_item(self, meter):
        scope = process.PoolScope(shared=False)
        scope.define_pool('w', create=_Thing, max_items=1, validate=lambda thing: not getattr(thing, 'bad', False))
        item = scope.get('w')
        scope.put('w', item, discard=True)
        assert item.closed
        other = scope.get('w')
        assert other is not item
        other.bad = True
        scope.put('w', other)
        assert other.closed

    def test_the_with_form_puts_back(self, meter):
        scope = process.PoolScope(shared=False)
        scope.define_pool('w', create=_Thing, max_items=1)
        with scope.pool('w') as item:
            pass
        assert scope.get('w', timeout=0.1) is item

    def test_close_closes_idle_items_now_and_out_items_when_put_back(self, meter):
        scope = process.PoolScope(shared=False)
        scope.define_pool('w', create=_Thing, max_items=2)
        idle, out = scope.get('w'), scope.get('w')
        scope.put('w', idle)
        scope.close()
        assert idle.closed and not out.closed
        scope.put('w', out)  # through the closed scope, to the pool it came from
        assert out.closed
        with pytest.raises(KeyError):
            scope.get('w')

    def test_the_with_form_gives_back_an_item_its_scope_closed_under(self, meter):
        scope = process.PoolScope(shared=False)
        scope.define_pool('w', create=_Thing, max_items=1)
        with scope.pool('w') as item:
            scope.close()
        assert item.closed
        # A pool defined again under the name after the close keeps its own items
        scope.define_pool('w', create=_Thing, max_items=1)
        fresh = scope.get('w')
        scope.put('w', fresh)
        assert not fresh.closed

    def test_an_object_already_out_is_refused_as_a_second_item(self, meter):
        shared = _Thing()
        scope = process.PoolScope(shared=False)
        scope.define_pool('w', create=lambda: shared, max_items=2)
        assert scope.get('w') is shared
        with pytest.raises(ValueError):
            scope.get('w')  # create() returned the same object again
        # The first lease is intact and the refused one's slot is free again
        scope.put('w', shared)
        assert scope.get('w', timeout=0.1) is shared
        assert scope._pools['w']._count == 1

    def test_an_item_made_while_its_pool_closed_is_not_handed_out(self, meter):
        gate, made, outcome = threading.Event(), [], []

        def create():
            assert gate.wait(30)
            made.append(_Thing())
            return made[-1]

        scope = process.PoolScope(shared=False)
        scope.define_pool('w', create=create, max_items=1)
        pool = scope._pools['w']

        def take():
            try:
                outcome.append(scope.get('w'))
            except RuntimeError as e:
                outcome.append(e)

        taker = threading.Thread(target=take)
        taker.start()
        deadline = time.monotonic() + 30
        while pool._count == 0 and time.monotonic() < deadline:
            time.sleep(0.01)  # until the item is being made
        scope.close()
        gate.set()
        taker.join(30)
        assert isinstance(outcome[0], RuntimeError)
        assert made[0].closed and pool._count == 0

    def test_an_object_out_of_a_closed_pool_is_refused_by_its_successor(self, meter):
        shared = _Thing()
        scope = process.PoolScope(shared=False)
        scope.define_pool('w', create=lambda: shared, max_items=1)
        assert scope.get('w') is shared
        scope.close()
        scope.define_pool('w', create=lambda: shared, max_items=1)  # the same name, after the close
        with pytest.raises(ValueError):
            scope.get('w')  # the object is still out of the closed pool
        assert scope._pools['w']._count == 0
        scope.put('w', shared)  # the first lease goes back to the pool it came from
        assert shared.closed

    def test_a_scope_closing_stops_every_pool_before_any_teardown(self, meter):
        tearing_down, finish_teardown, gate = threading.Event(), threading.Event(), threading.Event()
        outcome = []

        class _SlowToClose(_Thing):
            def close(self):
                tearing_down.set()
                assert finish_teardown.wait(30)
                super().close()

        def create_b():
            assert gate.wait(30)
            return _Thing()

        scope = process.PoolScope(shared=False)
        scope.define_pool('a', create=_SlowToClose, max_items=1)
        scope.define_pool('b', create=create_b, max_items=1)
        scope.put('a', scope.get('a'))  # an idle item whose teardown takes a while

        def take():
            try:
                outcome.append(scope.get('b'))
            except RuntimeError as e:
                outcome.append(e)

        taker = threading.Thread(target=take)
        taker.start()
        deadline = time.monotonic() + 30
        while scope._pools['b']._count == 0 and time.monotonic() < deadline:
            time.sleep(0.01)  # until b's item is being made
        closer = threading.Thread(target=scope.close)
        closer.start()
        try:
            assert tearing_down.wait(30)  # the close is inside a's teardown
            gate.set()  # b's item is made now
            taker.join(30)
            assert isinstance(outcome[0], RuntimeError)  # b stopped with a, before a's teardown
        finally:
            gate.set()
            finish_teardown.set()
            closer.join(30)

    def test_an_object_given_back_to_a_closed_pool_is_refused_until_it_is_closed(self, meter):
        closing, finish_closing = threading.Event(), threading.Event()

        class _SlowToClose(_Thing):
            def close(self):
                closing.set()
                assert finish_closing.wait(30)
                super().close()

        shared = _SlowToClose()
        scope = process.PoolScope(shared=False)
        scope.define_pool('w', create=lambda: shared, max_items=1)
        assert scope.get('w') is shared
        scope.close()
        scope.define_pool('w', create=lambda: shared, max_items=1)  # its successor makes the same object
        returner = threading.Thread(target=scope.put, args=('w', shared))  # the old lease comes back: closed
        returner.start()
        try:
            assert closing.wait(30)  # no longer out of the old pool, but still being closed
            with pytest.raises(ValueError):
                scope.get('w')
        finally:
            finish_closing.set()
            returner.join(30)
        assert shared.closed
        assert scope._pools['w']._count == 0

    def test_an_object_idle_in_the_pool_is_refused_as_a_second_item(self, meter):
        shared, gate, outcome = _Thing(), threading.Event(), []
        calls = []

        def create():
            calls.append(None)
            if len(calls) == 2:
                assert gate.wait(30)  # the second item is made while the first goes back idle
            return shared

        scope = process.PoolScope(shared=False)
        scope.define_pool('w', create=create, max_items=2)
        pool = scope._pools['w']
        assert scope.get('w') is shared

        def take():
            try:
                outcome.append(scope.get('w'))
            except ValueError as e:
                outcome.append(e)

        taker = threading.Thread(target=take)
        taker.start()
        deadline = time.monotonic() + 30
        while len(calls) < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
        scope.put('w', shared)  # idle now
        gate.set()
        taker.join(30)
        assert isinstance(outcome[0], ValueError)
        assert pool._count == 1 and not shared.closed
        assert scope.get('w', timeout=0.1) is shared  # the idle one is still the pool's one item

    def test_a_retired_idle_object_is_refused_until_its_teardown_ends(self, meter):
        closing, finish_closing = threading.Event(), threading.Event()

        class _SlowToClose(_Thing):
            def close(self):
                closing.set()
                assert finish_closing.wait(30)
                super().close()

        shared = _SlowToClose()
        scope = process.PoolScope(shared=False)
        scope.define_pool('w', create=lambda: shared, max_items=1)
        scope.put('w', scope.get('w'))  # idle when the scope closes
        closer = threading.Thread(target=scope.close)
        closer.start()
        try:
            assert closing.wait(30)  # the old pool is still closing it
            scope.define_pool('w', create=lambda: shared, max_items=1)  # a successor that makes the same object
            with pytest.raises(ValueError):
                scope.get('w')
        finally:
            finish_closing.set()
            closer.join(30)
        assert shared.closed
        scope.define_pool('v', create=_Thing, max_items=1)
        assert isinstance(scope.get('v'), _Thing)  # a distinct object is lent as ever

    def test_an_item_that_fails_to_close_leaves_the_rest_closing(self, meter, monkeypatch):
        logged = []
        monkeypatch.setattr('rocketlib.engine.warning', logged.append)
        scope = process.PoolScope(shared=False)
        scope.define_pool('w', create=_Thing, max_items=2)
        first, second = scope.get('w'), scope.get('w')
        scope.put('w', first)
        scope.put('w', second)
        close_item = process._close_item

        def failing_once(item):
            if item.value is first:
                raise OSError('terminate failed')
            close_item(item)

        monkeypatch.setattr(process, '_close_item', failing_once)
        scope.close()  # the first idle item fails; the one after it still closes
        assert second.closed
        assert any('closing an item failed' in line for line in logged)

    def test_a_failed_create_ends_the_processes_it_started(self, meter):
        started = []

        def create():
            started.append(process.MeteredPopen([sys.executable, '-c', 'import time; time.sleep(30)']))
            raise RuntimeError('setup failed')

        scope = process.PoolScope(shared=False)
        scope.define_pool('w', create=create, max_items=1)
        try:
            with pytest.raises(RuntimeError, match='setup failed'):
                scope.get('w')
            assert started[0].poll() is not None
            assert scope._pools['w']._count == 0
        finally:
            for proc in started:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()

    def test_a_worker_of_the_metered_pool_can_take_a_cold_item(self, meter, monkeypatch):
        # One worker: an item made on the metered pool would wait for the worker waiting for it
        executor = process.MeteredExecutor(max_workers=1)
        monkeypatch.setattr(process, 'METERED_EXECUTOR', executor)
        scope = process.PoolScope(shared=False)
        scope.define_pool('w', create=_Thing, max_items=1)
        try:
            item = executor.submit(scope.get, 'w').result(timeout=10)
        finally:
            executor.shutdown(wait=False, cancel_futures=True)
        assert isinstance(item, _Thing)

    def test_definitions(self, meter):
        node_global = process.PoolScope(shared=False)
        node_global.define_pool('w', create=_Thing, max_items=1)
        with pytest.raises(ValueError):
            node_global.define_pool('w', create=_Thing, max_items=1)
        engine = process.PoolScope(shared=True)
        engine.define_pool('w', create=_Thing, max_items=2)
        engine.define_pool('w', create=_Thing, max_items=2)  # every node global defines it: the first is kept
        with pytest.raises(ValueError):
            engine.define_pool('w', create=_Thing, max_items=3)

    def test_an_item_a_request_forgot_goes_back_when_the_request_ends(self, meter):
        scope = process.PoolScope(shared=False)
        scope.define_pool('w', create=_Thing, max_items=1)
        meter.request.set(9)
        item = scope.get('w')
        process._HELD.request_ended(9)
        meter.request.set(None)
        assert scope.get('w', timeout=0.1) is item

    def test_a_request_ending_after_its_item_moved_on_leaves_the_next_lease_alone(self, meter):
        scope = process.PoolScope(shared=False)
        scope.define_pool('w', create=_Thing, max_items=1)
        pool = scope._pools['w']
        meter.request.set(21)
        item = scope.get('w')
        # Request 21's end took its list of items out just as its own thread put the item back...
        ended = process._HeldItems()
        ended.add(21, pool, pool._out[id(item)])
        scope.put('w', item)
        # ... and request 22 took it next
        meter.request.set(22)
        assert scope.get('w') is item
        ended.request_ended(21)
        with pytest.raises(TimeoutError):
            scope.get('w', timeout=0.1)  # still out to 22
        scope.put('w', item)  # 22 gives it back itself

    def test_a_pool_items_baseline_is_a_whole_read(self, meter, monkeypatch, startup_billed):
        scope = process.PoolScope(shared=False)
        scope.define_pool(
            'w', create=lambda: process.MeteredPopen([sys.executable, '-c', 'import time; time.sleep(30)']), max_items=1
        )
        # Made with no request (engine work warming the pool), so the take below reuses an idle item
        scope.put('w', scope.get('w'))
        # The first read lost a descendant reaped mid-read; the next is whole; the give-back reads 100 ms more
        reads = iter([None, 1000.0, 1100.0])
        monkeypatch.setattr(process, 'subtree_cpu_ms', lambda pid, whole=False: next(reads))
        meter.request.set(15)
        try:
            worker = scope.get('w')
            scope.put('w', worker)
            assert meter.total(15, 'cpu_child') == pytest.approx(100.0)
            assert meter.holds == {15: 0}
        finally:
            scope.close()

    def test_a_pool_items_process_that_cannot_be_read_is_not_charged(self, meter, monkeypatch, startup_billed):
        scope = process.PoolScope(shared=False)
        scope.define_pool(
            'w', create=lambda: process.MeteredPopen([sys.executable, '-c', 'import time; time.sleep(30)']), max_items=1
        )
        monkeypatch.setattr(process, 'subtree_cpu_ms', lambda pid, whole=False: None)
        meter.request.set(16)
        try:
            worker = scope.get('w')
            assert meter.holds == {}  # no baseline, no link: nothing it used before is this request's
            scope.put('w', worker)
            if startup_billed:
                # Only the thread create() ran on may be booked; no process CPU
                assert [timers for _request, timers in meter.booked if 'cpu_child' in timers] == []
            else:
                assert meter.booked == []  # start-up unpaid: create() is charged to no request
        finally:
            scope.close()

    @pytest.mark.full
    def test_a_pool_items_process_is_charged_to_the_request_holding_it(self, meter, startup_billed):
        scope = process.PoolScope(shared=False)
        scope.define_pool(
            'w',
            create=lambda: process.MeteredPopen(
                [sys.executable, '-c', WORKER], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
            ),
            max_items=1,
        )
        meter.request.set(11)
        worker = scope.get('w')
        assert meter.holds == {11: 1}  # made with no request current: only the get links it
        worker.stdin.write('go\n')
        worker.stdin.flush()
        assert worker.stdout.readline().strip() == 'done'
        scope.put('w', worker)
        charged = meter.total(11, 'cpu_child')
        if startup_billed:
            # Made for this take, so its start-up is this request's too, with its 0.5 s job
            assert 400.0 <= charged < 2500.0
        else:
            assert 400.0 <= charged < 1500.0  # its 0.5 s job, not its start-up
        assert meter.holds == {11: 0}
        scope.close()
        assert worker.poll() is not None

    def test_the_switch_unset_reads_unpaid(self, tmp_path):
        """Today's billing is the default: an engine started with RR_POOL_STARTUP_BILLED unset reads it unpaid."""
        script = tmp_path / 'child.py'
        script.write_text(
            "from rocketlib import process\nprint(f'BILLED {process._POOL_STARTUP_BILLED!r}', flush=True)\n",
            encoding='utf-8',
        )
        env = {name: value for name, value in os.environ.items() if name != process.CONST_POOL_STARTUP_BILLED_ENV}
        done = subprocess.run(
            [sys.executable, str(script)], capture_output=True, env=env, timeout=180, text=True, errors='replace'
        )
        assert 'BILLED False' in done.stdout.splitlines(), done.stdout + done.stderr

    def test_start_up_is_unpaid_with_the_switch_off(self, meter, monkeypatch):
        """With the switch off (its default), create() is charged to no request, whatever this test process was started with."""
        monkeypatch.setattr(process, '_POOL_STARTUP_BILLED', False)

        def create():
            _burn(0.1)
            return _Thing()

        scope = process.PoolScope(shared=False)
        scope.define_pool('w', create=create, max_items=1)
        meter.request.set(17)
        scope.put('w', scope.get('w'), discard=True)
        assert meter.total(17, 'cpu_thread') == 0.0


class TestPoolRules:
    """Pools are defined in beginGlobal alone, and create() is capped."""

    def test_a_pool_is_defined_in_begin_global_and_nowhere_else(self, meter):
        defined = []

        class Global(IGlobalBase):
            def beginGlobal(self):
                self.process.iglobal.define_pool('w', create=_Thing, max_items=1)
                defined.append('begin')

            def endGlobal(self):
                with pytest.raises(RuntimeError):
                    self.process.iglobal.define_pool('late', create=_Thing, max_items=1)
                defined.append('end refused')

        with process._defining_pools(False):  # node code, outside any beginGlobal
            node_global = Global()
            node_global.beginGlobal()
            meter.request.set(18)  # during a request
            with pytest.raises(RuntimeError):
                node_global.process.iglobal.define_pool('other', create=_Thing, max_items=1)
            meter.request.set(None)  # and outside one
            with pytest.raises(RuntimeError):
                process.PoolScope(shared=False).define_pool('free', create=_Thing, max_items=1)
            node_global.endGlobal()
        assert defined == ['begin', 'end refused']

    @pytest.mark.full
    def test_a_create_past_the_cap_is_named_and_waited_for_never_failed(self, meter, monkeypatch):
        """A slow legitimate create() (a cold model download) gets its item: the overrun is logged once and counted."""
        monkeypatch.setattr(process, 'CONST_POOL_CREATE_SECONDS', 0.2)
        monkeypatch.setattr(process, 'pool_create_overruns', 0)
        warned = []
        from rocketlib import engine

        monkeypatch.setattr(engine, 'warning', lambda message, *a, **k: warned.append(message))

        def create():
            time.sleep(0.5)  # past the cap
            return _Thing()

        scope = process.PoolScope(shared=False)
        scope.define_pool('w', create=create, max_items=2)
        item = scope.get('w', timeout=5)
        assert not item.closed
        second = scope.get('w', timeout=5)
        scope.put('w', item)
        scope.put('w', second)
        scope.close()
        assert process.pool_create_overruns == 2
        assert len(warned) == 1 and 'still running' in warned[0]

    def test_a_create_that_raises_timeout_error_is_its_own_failure_not_an_overrun(self, meter, monkeypatch):
        """On Python 3.11+ a future's timeout is the builtin TimeoutError: create() raising it at once is no overrun."""
        monkeypatch.setattr(process, 'pool_create_overruns', 0)

        def create():
            raise TimeoutError('the model server did not answer')

        scope = process.PoolScope(shared=False)
        scope.define_pool('w', create=create, max_items=1)
        with pytest.raises(TimeoutError, match='did not answer'):
            scope.get('w', timeout=5)
        assert process.pool_create_overruns == 0
        scope.close()

    def test_a_billed_creates_cpu_is_booked_before_the_take_returns(self, meter, monkeypatch):
        """The item is handed over only after create()'s CPU is booked: the take's request carries it as get returns."""
        monkeypatch.setattr(process, '_POOL_STARTUP_BILLED', True)
        book = meter.add_time_to

        def slow_booking(request, timers):
            time.sleep(0.3)  # the maker's booking lands late
            book(request, timers)

        monkeypatch.setattr(meter, 'add_time_to', slow_booking)

        def create():
            _burn(0.05)
            return _Thing()

        scope = process.PoolScope(shared=False)
        scope.define_pool('w', create=create, max_items=1)
        meter.request.set(19)
        item = scope.get('w', timeout=5)
        assert meter.total(19, 'cpu_thread') >= 40.0
        scope.put('w', item, discard=True)
        scope.close()

    def test_a_thread_started_in_begin_global_cannot_define_a_pool_after_it(self, meter):
        """The window closes with beginGlobal: a thread that copied its context then is refused once it has ended."""
        go = threading.Event()
        outcome = []

        def later():
            go.wait(5)
            try:
                process.PoolScope(shared=False).define_pool('late', create=_Thing, max_items=1)
                outcome.append('defined')
            except RuntimeError:
                outcome.append('refused')

        with process._defining_pools():  # as beginGlobal runs
            worker = process.MeteredThread(later)
            worker.start()
        go.set()
        worker.join(5)
        assert outcome == ['refused']


# ============================================================================
# The node API on the node base classes
# ============================================================================


class TestNodeApi:
    """self.process on a node global and its instances; the node global's pools close after its endGlobal."""

    def test_one_api_per_node_global_shared_by_its_instances(self):
        class Global(IGlobalBase):
            pass

        node_global = Global()
        instance = IInstanceBase()
        instance.IGlobal = node_global
        assert node_global.process is node_global.process
        assert instance.process is node_global.process
        assert node_global.process.engine._scope is process._ENGINE_POOLS

    def test_the_pools_close_after_the_nodes_own_end_global(self):
        events = []

        class Global(IGlobalBase):
            def endGlobal(self):
                # The node may still use its pools here
                with self.process.iglobal.pool('w') as item:
                    events.append(('used', item.closed))

        node_global = Global()
        node_global.process.iglobal.define_pool('w', create=_Thing, max_items=1)
        node_global.endGlobal()
        assert events == [('used', False)]
        with pytest.raises(KeyError):
            node_global.process.iglobal.get('w')

    def test_a_node_without_its_own_end_global_closes_its_pools_too(self):
        class Global(IGlobalBase):
            pass

        node_global = Global()
        node_global.process.iglobal.define_pool('w', create=_Thing, max_items=1)
        node_global.endGlobal()
        with pytest.raises(KeyError):
            node_global.process.iglobal.get('w')

    def test_begin_and_end_global_run_as_engine_work(self, meter):
        """No request inside the hooks (what they start is charged to none); their CPU is not the request's."""
        seen = []

        class Global(IGlobalBase):
            def beginGlobal(self):
                seen.append(process._meter.current_request())
                self.process.thread(lambda: seen.append(process._meter.current_request())).join()
                _burn(0.2)

        meter.request.set(7)
        frame = process._THREADS.begin(7)  # the request step the hook runs in
        try:
            Global().beginGlobal()
        finally:
            process._THREADS.end(frame)

        assert seen == [None, None]
        assert meter.request.get() == 7
        assert meter.restored == [7]
        # The hook's 200 ms are booked to none; what is left is the step's own overhead, in clock ticks
        assert meter.total(7, 'cpu_thread') < 100.0

    def test_a_subclass_hook_calling_super_closes_the_pools_once_after_it_ends(self, meter):
        events = []

        class Base(IGlobalBase):
            def endGlobal(self):
                with self.process.iglobal.pool('w') as item:
                    events.append(('base', item.closed))

        class Sub(Base):
            def endGlobal(self):
                super().endGlobal()
                # The pools are still open after the base's endGlobal returned
                with self.process.iglobal.pool('w') as item:
                    events.append(('sub', item.closed))

        node_global = Sub()
        node_global.process.iglobal.define_pool('w', create=_Thing, max_items=1)
        meter.request.set(3)
        node_global.endGlobal()

        assert events == [('base', False), ('sub', False)]
        assert meter.restored == [3]  # one engine-work block, not one per class
        with pytest.raises(KeyError):
            node_global.process.iglobal.get('w')

    @pytest.mark.parametrize('own_end_global', [True, False])
    def test_an_end_global_called_inside_begin_global_closes_the_pools(self, meter, own_end_global):
        ended = []

        class Global(IGlobalBase):
            def beginGlobal(self):
                self.process.iglobal.define_pool('w', create=_Thing, max_items=1)
                self.endGlobal()  # undoing a start that failed, as tool_redis does

            if own_end_global:

                def endGlobal(self):
                    ended.append(process._meter.current_request())

        node_global = Global()
        meter.request.set(8)
        node_global.beginGlobal()

        assert ended == ([None] if own_end_global else [])
        with pytest.raises(KeyError):
            node_global.process.iglobal.get('w')

    @pytest.mark.parametrize('ended_first', [False, True])
    def test_a_begin_global_that_fails_closes_its_pools(self, meter, ended_first):
        made = []

        class Global(IGlobalBase):
            def beginGlobal(self):
                pools = self.process.iglobal
                pools.define_pool('w', create=_Thing, max_items=1)
                made.append(pools.get('w'))
                pools.put('w', made[0])  # an idle worker the engine would never end
                if ended_first:
                    self.endGlobal()  # its own undo first: the close after it finds nothing left
                raise RuntimeError('cannot start')

        node_global = Global()
        meter.request.set(10)
        with pytest.raises(RuntimeError, match='cannot start'):
            node_global.beginGlobal()

        assert made[0].closed
        with pytest.raises(KeyError):
            node_global.process.iglobal.get('w')
        assert meter.restored == [10]  # closed inside the hook's engine work

    def test_a_begin_global_that_fails_before_giving_an_item_back_ends_its_worker(self, meter):
        taken = []

        class Global(IGlobalBase):
            def beginGlobal(self):
                pools = self.process.iglobal
                pools.define_pool(
                    'w',
                    create=lambda: process.MeteredPopen([sys.executable, '-c', 'import time; time.sleep(30)']),
                    max_items=1,
                )
                taken.append(pools.get('w'))  # taken with no request, never put back
                raise RuntimeError('cannot start')

        node_global = Global()
        try:
            with pytest.raises(RuntimeError, match='cannot start'):
                node_global.beginGlobal()
            assert taken[0].poll() is not None  # nothing would ever give it back: it is ended
        finally:
            if taken and taken[0].poll() is None:
                taken[0].kill()
                taken[0].wait()

    def test_a_begin_global_that_ends_itself_then_fails_still_ends_what_it_took(self, meter):
        """R97: its endGlobal closed the pools without abandon; the abandon after the failure still reaches them."""
        taken = []

        class Global(IGlobalBase):
            def beginGlobal(self):
                pools = self.process.iglobal
                pools.define_pool('w', create=_Thing, max_items=1)
                taken.append(pools.get('w'))  # taken with no request, never put back
                self.endGlobal()  # its own undo first, as tool_redis does
                raise RuntimeError('cannot start')

            def endGlobal(self):
                pass

        node_global = Global()
        with pytest.raises(RuntimeError, match='cannot start'):
            node_global.beginGlobal()
        assert taken[0].closed

    def test_abandoning_a_pool_leaves_the_items_a_request_holds(self, meter):
        pool = process.ProcessPool('w', _Thing, 2, None)
        unheld = pool.get()  # no request: what a failed beginGlobal took
        meter.request.set(24)
        held = pool.get()
        pool.close(abandon=True)
        assert unheld.closed and not held.closed
        pool.put(held)  # its request gives it back: closed then, as after any close
        assert held.closed

    def test_a_subclass_begin_global_calling_super_runs_the_base_plain(self, meter):
        seen = []

        class Base(IGlobalBase):
            def beginGlobal(self):
                seen.append(('base', process._meter.current_request()))

        class Sub(Base):
            def beginGlobal(self):
                super().beginGlobal()
                seen.append(('sub', process._meter.current_request()))

        meter.request.set(9)
        Sub().beginGlobal()

        assert seen == [('base', None), ('sub', None)]
        assert meter.restored == [9]  # one engine-work block, not one per class

    @pytest.mark.parametrize('own_end_global', [True, False])
    def test_closing_the_pools_is_engine_work_too(self, meter, own_end_global):
        seen = []

        class _Costly(_Thing):
            def close(self):
                seen.append(process._meter.current_request())
                _burn(0.2)

        class Global(IGlobalBase):
            if own_end_global:

                def endGlobal(self):
                    pass

        node_global = Global()
        node_global.process.iglobal.define_pool('w', create=_Costly, max_items=1)
        node_global.process.iglobal.put('w', node_global.process.iglobal.get('w'))  # one idle item to close
        meter.request.set(6)
        frame = process._THREADS.begin(6)  # the request step the teardown runs in
        try:
            node_global.endGlobal()
        finally:
            process._THREADS.end(frame)

        assert seen == [None]  # no request current while the pools close
        assert meter.request.get() == 6
        assert meter.restored == [6]  # one engine-work block, the teardown in it
        assert meter.total(6, 'cpu_thread') < 100.0  # its 200 ms are booked to none

    @pytest.mark.full
    def test_a_node_global_built_on_a_metered_worker_is_not_the_requests_cpu(self, meter):
        class Global(IGlobalBase):
            def beginGlobal(self):
                _burn(0.3)

        def tool_call():
            Global().beginGlobal()  # first touched from a worker: built there
            _burn(0.05)

        meter.request.set(4)
        process.ProcessApi().submit(tool_call).result()

        assert 30 <= meter.total(4, 'cpu_thread') < 200

    def test_the_base_end_global_reached_through_super_leaves_the_pools_open(self, meter):
        events = []

        class Global(IGlobalBase):
            def endGlobal(self):
                super().endGlobal()  # reaches IGlobalBase.endGlobal first
                with self.process.iglobal.pool('w') as item:
                    events.append(item.closed)

        node_global = Global()
        node_global.process.iglobal.define_pool('w', create=_Thing, max_items=1)
        node_global.endGlobal()

        assert events == [False]
        with pytest.raises(KeyError):
            node_global.process.iglobal.get('w')

    def test_a_failed_put_back_at_request_end_is_logged_and_the_rest_go_back(self, meter, monkeypatch):
        logged = []
        monkeypatch.setattr('rocketlib.engine.warning', logged.append)
        broken, healthy = MagicMock(), MagicMock()
        broken._put_held.side_effect = ValueError('closing failed')
        held = process._HeldItems()
        first, second = SimpleNamespace(value='a'), SimpleNamespace(value='b')
        held.add(5, broken, first)
        held.add(5, healthy, second)

        held.request_ended(5)

        healthy._put_held.assert_called_once_with(second, 5)
        assert any('failed' in line for line in logged)

    def test_engine_pool_names_are_each_node_types_own(self, monkeypatch):
        monkeypatch.setattr(process, '_ENGINE_POOLS', process.PoolScope(shared=True))

        def api_of(node_type):
            # A node global of that node type: its API names the type from the global's own module
            owner = type('Global', (), {'__module__': f'{node_type}.IGlobal'})()
            return process._process_api_of(owner)

        transcoder_a, transcoder_b = api_of('nodes.a'), api_of('nodes.b')
        transcoder_a.engine.define_pool('transcoder', create=_Thing, max_items=1)
        transcoder_b.engine.define_pool('transcoder', create=_Thing, max_items=4)  # another node type: no clash

        # Two node globals of one type share it, and must agree on its size
        api_of('nodes.a').engine.define_pool('transcoder', create=_Thing, max_items=1)
        with pytest.raises(ValueError):
            api_of('nodes.a').engine.define_pool('transcoder', create=_Thing, max_items=2)
        with transcoder_b.engine.pool('transcoder') as item:
            assert isinstance(item, _Thing)


class TestChildIdentity:
    """A child is tied to its pid by its start time; a reaper's lock is respected."""

    def test_a_pid_reused_by_another_process_is_released_without_charging(self, meter, monkeypatch):
        table = process._ChildTable()
        monkeypatch.setattr(process, '_process_state', lambda pid: (100.0, True))
        table.link(5, 9)
        assert meter.holds == {9: 1}

        # The child ended unseen and the kernel gave its pid to another process
        monkeypatch.setattr(process, '_process_state', lambda pid: (200.0, True))
        monkeypatch.setattr(process, 'subtree_cpu_ms', lambda pid: 99999.0)
        table.sample()

        assert meter.holds == {9: 0}
        assert meter.total(9, 'cpu_child') == 0.0

    def test_linking_a_pid_again_releases_the_entry_it_replaces(self, meter, monkeypatch):
        table = process._ChildTable()
        monkeypatch.setattr(process, '_process_state', lambda pid: (100.0, True))
        table.link(5, 9)
        table.link(5, 10)  # the first ended unseen; its pid went to a new child
        assert meter.holds == {9: 0, 10: 1}

    def test_a_gone_child_is_released(self, meter, monkeypatch):
        table = process._ChildTable()
        monkeypatch.setattr(process, '_process_state', lambda pid: (100.0, True))
        table.link(5, 9)
        monkeypatch.setattr(process, '_process_state', lambda pid: (None, False))
        table.sample()
        assert meter.holds == {9: 0}

    def test_a_link_holds_its_request_before_a_sample_can_release_it(self, meter, monkeypatch):
        table = process._ChildTable()
        monkeypatch.setattr(process, '_process_state', lambda pid: (None, False))  # the child already ended
        hold, release = meter.hold, meter.release

        def hold_while_sampling(request):
            table.sample()  # a sample on another thread, as the link takes its hold
            hold(request)

        def release_held_only(request):
            # As metrics._release_trace_hold: a release with no hold to drop does nothing
            if meter.holds.get(request, 0) > 0:
                release(request)

        monkeypatch.setattr(meter, 'hold', hold_while_sampling)
        monkeypatch.setattr(meter, 'release', release_held_only)
        table.link(5, 9)
        table.sample()
        assert meter.holds == {9: 0}  # released, never left held by an entry that is gone

    @staticmethod
    def _fake_wait4(monkeypatch, wait4):
        """Reap through ``wait4`` (any platform): os.wait4's stand-in, on a child table of the test's own."""
        monkeypatch.setattr(process, 'HAS_WAIT4', True)
        monkeypatch.setattr(
            process,
            'os',
            SimpleNamespace(wait4=wait4, WNOHANG=1, waitstatus_to_exitcode=lambda status: status, name=os.name),
        )

    def test_a_sample_inside_a_reap_leaves_the_childs_cpu_to_the_reap(self, meter, monkeypatch):
        gone = []
        monkeypatch.setattr(process, '_CHILDREN', process._ChildTable())
        monkeypatch.setattr(process, '_DROPPED', deque())
        monkeypatch.setattr(process, '_process_state', lambda pid: (None, False) if gone else (100.0, True))
        meter.request.set(18)
        child = process.MeteredPopen([sys.executable, '-c', 'pass'])

        def wait4(pid, flags):
            gone.append(pid)  # the kernel reaped it: until reaped() runs, it is gone
            process._CHILDREN.sample()  # a sample in that gap
            return pid, 0, SimpleNamespace(ru_utime=0.3, ru_stime=0.1)

        with monkeypatch.context() as patched:
            self._fake_wait4(patched, wait4)
            assert child.poll() == 0
        if os.name != 'nt':
            os.waitpid(child.pid, 0)  # the real reap the stand-in took the place of
        assert meter.total(18, 'cpu_child') == pytest.approx(400.0)
        assert meter.holds == {18: 0}

    def test_a_poll_that_finds_the_child_running_leaves_it_to_the_next_sample(self, meter, monkeypatch):
        gone = []
        monkeypatch.setattr(process, '_CHILDREN', process._ChildTable())
        monkeypatch.setattr(process, '_DROPPED', deque())
        monkeypatch.setattr(process, '_process_state', lambda pid: (None, False) if gone else (100.0, True))
        meter.request.set(19)
        child = process.MeteredPopen([sys.executable, '-c', 'import time; time.sleep(30)'])
        try:
            with monkeypatch.context() as patched:
                self._fake_wait4(patched, lambda pid, flags: (0, 0, SimpleNamespace(ru_utime=0.0, ru_stime=0.0)))
                assert child.poll() is None  # not reaped: no longer marked as inside its reap
            gone.append(child.pid)  # then reaped elsewhere
            process._CHILDREN.sample()
            assert meter.holds == {19: 0}
            assert meter.booked == []
        finally:
            child.kill()
            child.wait()

    def test_a_read_of_a_pid_that_changed_hands_mid_read_is_dropped(self, meter, monkeypatch):
        table = process._ChildTable()
        # The link, the check before the read, the check after it: reaped and reused in between
        states = iter([(100.0, True), (100.0, True), (200.0, True)])
        monkeypatch.setattr(process, '_process_state', lambda pid: next(states))
        table.link(5, 9)
        monkeypatch.setattr(process, 'subtree_cpu_ms', lambda pid, whole=False: 9999.0)  # the newcomer's CPU
        table.sample()
        assert meter.booked == []
        assert meter.holds == {9: 1}  # left to its reap, or to the next sample

    def test_a_worker_handed_on_during_a_blocking_reap_keeps_its_last_charge(self, meter, monkeypatch):
        gone = []
        monkeypatch.setattr(process, '_CHILDREN', process._ChildTable())
        monkeypatch.setattr(process, '_DROPPED', deque())
        monkeypatch.setattr(process, '_process_state', lambda pid: (None, False) if gone else (100.0, True))
        monkeypatch.setattr(process, 'subtree_cpu_ms', lambda pid, whole=False: 100.0)
        meter.request.set(21)
        worker = process.MeteredPopen([sys.executable, '-c', 'pass'])

        def wait4(pid, flags):
            # During the wait the worker is given back by request 21 and taken by request 22
            process._CHILDREN.unlink(pid, worker._rr_child)
            worker._rr_child = process._CHILDREN.link(pid, 22, baseline=100.0)
            gone.append(pid)  # then the kernel reaps it
            process._CHILDREN.sample()  # a sample before reaped() books it
            return pid, 0, SimpleNamespace(ru_utime=0.3, ru_stime=0.1)

        with monkeypatch.context() as patched:
            self._fake_wait4(patched, wait4)
            assert worker.poll() == 0
        if os.name != 'nt':
            os.waitpid(worker.pid, 0)  # the real reap the stand-in took the place of
        assert meter.total(21, 'cpu_child') == pytest.approx(100.0)
        assert meter.total(22, 'cpu_child') == pytest.approx(300.0)  # 400 in all, 100 of it before 22 took it
        assert meter.holds == {21: 0, 22: 0}

    def test_a_give_back_during_a_reap_leaves_the_entry_to_the_reap(self, meter, monkeypatch):
        table = process._ChildTable()
        monkeypatch.setattr(process, '_process_state', lambda pid: (100.0, True))
        child = table.link(5, 9)
        table.mark_reaping(5, True)  # a wait on it has reaped it, not yet booked ...
        monkeypatch.setattr(process, '_process_state', lambda pid: (200.0, True))  # ... and its pid has a new owner
        monkeypatch.setattr(process, 'subtree_cpu_ms', lambda pid, whole=False: 9999.0)  # the new owner's CPU
        assert table.unlink(5, child) is False
        assert meter.booked == [] and meter.holds == {9: 1}
        table.reaped(5, 400.0, child)
        table.mark_reaping(5, False)
        assert meter.total(9, 'cpu_child') == pytest.approx(400.0)
        assert meter.holds == {9: 0}

    def test_a_give_back_inside_a_blocking_wait_books_the_live_workers_last_cpu(self, meter, monkeypatch):
        table = process._ChildTable()
        monkeypatch.setattr(process, '_process_state', lambda pid: (100.0, True))  # alive throughout
        child = table.link(5, 9, baseline=100.0)
        table.mark_reaping(5, True)  # a wait on it is still blocked: nothing reaped yet
        monkeypatch.setattr(process, 'subtree_cpu_ms', lambda pid, whole=False: 250.0)
        assert table.unlink(5, child) is True
        table.mark_reaping(5, False)
        assert meter.total(9, 'cpu_child') == pytest.approx(150.0)
        assert meter.holds == {9: 0}

    def test_a_give_back_books_only_a_read_of_the_linked_process(self, meter, monkeypatch):
        table = process._ChildTable()
        # The link, then the check after the give-back's read: reaped and reused in between
        states = iter([(100.0, True), (200.0, True)])
        monkeypatch.setattr(process, '_process_state', lambda pid: next(states))
        monkeypatch.setattr(process, 'subtree_cpu_ms', lambda pid, whole=False: 9999.0)
        child = table.link(5, 9)
        assert table.unlink(5, child) is True
        assert meter.booked == [] and meter.holds == {9: 0}

    def test_a_pool_return_during_a_reap_lets_the_reap_settle_it(self, meter, monkeypatch):
        scope = process.PoolScope(shared=False)
        scope.define_pool(
            'w', create=lambda: process.MeteredPopen([sys.executable, '-c', 'import time; time.sleep(30)']), max_items=1
        )
        reads = iter([100.0, 5000.0])  # the baseline; then whatever the pid names after the reap
        monkeypatch.setattr(process, 'subtree_cpu_ms', lambda pid, whole=False: next(reads))
        meter.request.set(23)
        worker = scope.get('w')
        try:
            process._CHILDREN.mark_reaping(worker.pid, True)  # a wait on it has reaped it, not yet booked
            monkeypatch.setattr(process, '_process_state', lambda pid: (None, False))
            scope.put('w', worker)
            assert meter.booked == [] and meter.holds == {23: 1}
            process._CHILDREN.reaped(worker.pid, 400.0, worker._rr_child)  # what that reap books
            assert meter.total(23, 'cpu_child') == pytest.approx(300.0)
            assert meter.holds == {23: 0}
        finally:
            process._CHILDREN.mark_reaping(worker.pid, False)
            scope.close()

    def test_a_zombie_is_charged_its_final_total_and_released(self, meter, monkeypatch):
        table = process._ChildTable()
        monkeypatch.setattr(process, '_process_state', lambda pid: (100.0, True))
        table.link(5, 9, baseline=100.0)
        monkeypatch.setattr(process, '_process_state', lambda pid: (100.0, False))  # exited, not yet reaped
        monkeypatch.setattr(process, 'subtree_cpu_ms', lambda pid, whole=False: 350.0)
        table.sample()
        assert meter.total(9, 'cpu_child') == pytest.approx(250.0)
        assert meter.holds == {9: 0}
        table.sample()  # nothing of it is left to read or release
        assert meter.total(9, 'cpu_child') == pytest.approx(250.0)
        assert meter.holds == {9: 0}

    def test_a_zombie_whose_pid_is_linked_again_during_a_sample_keeps_the_new_entry(self, meter, monkeypatch):
        """N9: read as a zombie, then reaped elsewhere and its pid linked to a new child before step 3: the new entry stays."""
        table = process._ChildTable()
        monkeypatch.setattr(process, '_process_state', lambda pid: (100.0, True))
        first = table.link(5, 9, baseline=100.0)
        reads = []

        def state(pid):
            reads.append(pid)
            if len(reads) == 2:
                # Step 2's check of the read: the zombie is still the linked
                # process here; right after, its parent reaps it and the
                # kernel hands its pid to a child of request 10
                table.reaped(5, 400.0, first)
                monkeypatch.setattr(process, '_process_state', lambda pid: (200.0, True))
                table.link(5, 10)
            return 100.0, False  # what was read: the first child, exited and not yet reaped

        monkeypatch.setattr(process, '_process_state', state)
        monkeypatch.setattr(process, 'subtree_cpu_ms', lambda pid, whole=False: 350.0)
        table.sample()

        # Request 9 is settled once, by its reap; request 10's new child is still linked and held
        assert meter.total(9, 'cpu_child') == pytest.approx(300.0)
        assert meter.holds == {9: 0, 10: 1}
        assert meter.total(10, 'cpu_child') == 0.0
        assert table._by_pid[5].request == 10

    def test_a_zombie_inside_its_reap_is_left_to_the_reap(self, meter, monkeypatch):
        table = process._ChildTable()
        monkeypatch.setattr(process, '_process_state', lambda pid: (100.0, True))
        child = table.link(5, 9)
        table.mark_reaping(5, True)
        monkeypatch.setattr(process, '_process_state', lambda pid: (100.0, False))
        monkeypatch.setattr(process, 'subtree_cpu_ms', lambda pid, whole=False: 300.0)
        table.sample()
        assert meter.holds == {9: 1}  # still held: the reap releases it
        table.reaped(5, 320.0, child)
        assert meter.total(9, 'cpu_child') == pytest.approx(320.0)
        assert meter.holds == {9: 0}

    def test_a_reap_settles_only_the_child_it_reaped(self, meter, monkeypatch):
        table = process._ChildTable()
        monkeypatch.setattr(process, '_process_state', lambda pid: (100.0, True))
        first = table.link(5, 9)
        # The first child was reaped, and before its reap was booked its pid went to a child of request 10
        second = table.link(5, 10)
        table.reaped(5, 1000.0, first)
        table.unlink(5, first)  # nor does a give-back naming the first
        assert meter.holds == {9: 0, 10: 1}
        assert meter.booked == []
        table.reaped(5, 400.0, second)
        assert meter.total(10, 'cpu_child') == pytest.approx(400.0)
        assert meter.holds == {9: 0, 10: 0}

    @pytest.mark.full
    def test_a_live_reads_charge_is_on_the_request_before_a_reap_can_release_it(self, meter, monkeypatch):
        table = process._ChildTable()
        monkeypatch.setattr(process, '_process_state', lambda pid: (100.0, True))
        monkeypatch.setattr(process, 'subtree_cpu_ms', lambda pid, whole=False: 300.0)
        child = table.link(5, 9)
        held_when_booked, reapers = [], []
        book = meter.add_time_to

        def add_time_to(request, timers):
            # The child is reaped on another thread while the live read's charge is being booked
            if not reapers:
                reapers.append(threading.Thread(target=table.reaped, args=(5, 500.0, child)))
                reapers[0].start()
                reapers[0].join(0.2)  # a reap free to run is done well within this
                held_when_booked.append(meter.holds[9])
            book(request, timers)

        monkeypatch.setattr(meter, 'add_time_to', add_time_to)
        table.sample()
        reapers[0].join()
        assert held_when_booked == [1]
        assert meter.total(9, 'cpu_child') == pytest.approx(500.0)
        assert meter.holds == {9: 0}

    @pytest.mark.skipif(not process.HAS_WAIT4, reason='poll reaps through os.wait4 only where it exists')
    def test_poll_leaves_the_reap_to_a_thread_inside_wait(self, meter):
        child = process.MeteredPopen([sys.executable, '-c', 'import time; time.sleep(30)'])
        try:
            with child._waitpid_lock:
                assert child.poll() is None
        finally:
            child.kill()
            child.wait()
