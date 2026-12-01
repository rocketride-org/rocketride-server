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
import contextvars
import importlib
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from rocketlib.filters import IGlobalBase, IInstanceBase

process = importlib.import_module('rocketlib.process')

#: A child that burns the given CPU seconds, then exits
BURN = 'import time\nend = time.process_time() + {seconds}\nwhile time.process_time() < end:\n    pass\n'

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
        self.excluded = []
        self._local = threading.local()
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

    def restore(self, previous, excluded_ms):
        self.request.set(previous)
        if previous is not None:
            with self._lock:
                self.excluded.append((previous, excluded_ms))
            self._local.ms = getattr(self._local, 'ms', 0.0) + excluded_ms

    def take_excluded(self):
        ms = getattr(self._local, 'ms', 0.0)
        self._local.ms = 0.0
        return ms

    def total(self, request, name):
        with self._lock:
            return sum(timers.get(name, 0.0) for booked, timers in self.booked if booked == request)


@pytest.fixture
def meter():
    """Register a recording meter for the test; the previous one comes back after."""
    recording = RecordingMeter()
    previous = process._meter
    process.set_meter(recording)
    yield recording
    process.set_meter(previous)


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


# ============================================================================
# Child processes
# ============================================================================


class TestChildren:
    """A child is charged to the request that started it, and holds that request open until it is reaped."""

    def test_a_child_is_charged_to_the_request_that_started_it(self, meter):
        meter.request.set(7)
        child = process.MeteredPopen([sys.executable, '-c', BURN.format(seconds=0.5)])
        assert meter.holds == {7: 1}
        if not process.HAS_WAIT4:
            # No reap report on this platform: the live reads are what charge it
            while child.poll() is None:
                process.CHILDREN.sample()
                time.sleep(0.05)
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


class TestRun:
    """ProcessApi.run behaves as subprocess.run."""

    def test_captures_the_output(self, meter):
        done = process.ProcessApi().run([sys.executable, '-c', 'print(42)'], capture_output=True, text=True)
        assert done.returncode == 0 and done.stdout.strip() == '42'

    def test_check_raises_on_a_failed_child(self, meter):
        with pytest.raises(subprocess.CalledProcessError) as raised:
            process.ProcessApi().run([sys.executable, '-c', 'raise SystemExit(3)'], check=True)
        assert raised.value.returncode == 3

    def test_a_timeout_kills_the_child(self, meter):
        with pytest.raises(subprocess.TimeoutExpired):
            process.ProcessApi().run([sys.executable, '-c', 'import time; time.sleep(30)'], timeout=3)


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
        seen = process.METERED_EXECUTOR.submit_detached(meter.current_request).result()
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
        pool = scope._pools['w']
        scope.close()
        assert idle.closed and not out.closed
        pool.put(out)
        assert out.closed
        with pytest.raises(KeyError):
            scope.get('w')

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
        process.HELD.request_ended(9)
        meter.request.set(None)
        assert scope.get('w', timeout=0.1) is item

    def test_a_pool_items_process_is_charged_to_the_request_holding_it(self, meter):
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
        assert meter.holds == {11: 1}  # made with no request: only the get links it
        worker.stdin.write('go\n')
        worker.stdin.flush()
        assert worker.stdout.readline().strip() == 'done'
        scope.put('w', worker)
        charged = meter.total(11, 'cpu_child')
        assert 400.0 <= charged < 1500.0  # its 0.5 s job, not its start-up
        assert meter.holds == {11: 0}
        scope.close()
        assert worker.poll() is not None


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
        assert node_global.process.engine._scope is process.ENGINE_POOLS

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
        """No request inside the hooks (what they start is charged to none); their CPU is kept off the request."""
        seen = []

        class Global(IGlobalBase):
            def beginGlobal(self):
                seen.append(process._meter.current_request())
                self.process.thread(lambda: seen.append(process._meter.current_request())).join()
                _burn(0.05)

        meter.request.set(7)
        Global().beginGlobal()

        assert seen == [None, None]
        assert meter.request.get() == 7
        ((request, excluded_ms),) = meter.excluded
        assert request == 7 and excluded_ms >= 40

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
        assert len(meter.excluded) == 1  # one engine-work block, not one per class
        with pytest.raises(KeyError):
            node_global.process.iglobal.get('w')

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
        broken.put.side_effect = ValueError('already put back')
        held = process.HeldItems()
        held.add(5, broken, SimpleNamespace(value='a'))
        held.add(5, healthy, SimpleNamespace(value='b'))

        held.request_ended(5)

        healthy.put.assert_called_once_with('b')
        assert any('failed' in line for line in logged)

    def test_engine_pool_names_are_each_node_types_own(self, monkeypatch):
        monkeypatch.setattr(process, 'ENGINE_POOLS', process.PoolScope(shared=True))
        transcoder_a, transcoder_b = process.ProcessApi('nodes.a'), process.ProcessApi('nodes.b')
        transcoder_a.engine.define_pool('transcoder', create=_Thing, max_items=1)
        transcoder_b.engine.define_pool('transcoder', create=_Thing, max_items=4)  # another node type: no clash

        # Two node globals of one type share it, and must agree on its size
        process.ProcessApi('nodes.a').engine.define_pool('transcoder', create=_Thing, max_items=1)
        with pytest.raises(ValueError):
            process.ProcessApi('nodes.a').engine.define_pool('transcoder', create=_Thing, max_items=2)
        with transcoder_b.engine.pool('transcoder') as item:
            assert isinstance(item, _Thing)


class TestChildIdentity:
    """A child is tied to its pid by its start time; a reaper's lock is respected."""

    def test_a_pid_reused_by_another_process_is_released_without_charging(self, meter, monkeypatch):
        table = process.ChildTable()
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
        table = process.ChildTable()
        monkeypatch.setattr(process, '_process_state', lambda pid: (100.0, True))
        table.link(5, 9)
        table.link(5, 10)  # the first ended unseen; its pid went to a new child
        assert meter.holds == {9: 0, 10: 1}

    def test_a_gone_child_is_released(self, meter, monkeypatch):
        table = process.ChildTable()
        monkeypatch.setattr(process, '_process_state', lambda pid: (100.0, True))
        table.link(5, 9)
        monkeypatch.setattr(process, '_process_state', lambda pid: (None, False))
        table.sample()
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
