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
Unit tests for MetricsManager.

Tests cover:
- timer() context manager — timing and accumulation
- add_time() — dict-based timer accumulation
- counter() — counter increment
- event() — structured event recording
- _reset() — clearing all accumulators
- _take_snapshot() — snapshot generation
- Thread safety — concurrent access from multiple threads
- Both paths combine — timer() and add_time() accumulate into same key
- The request link — a context variable, carried by copied contexts
- _add_time_to() — booking to a named request tree
- Holds — a tree's close waits for the work still holding it
- Delivered trees — a late booking goes to the totals only
- Node code names no tree — binding and closing a tree are the engine's
- The engine block — the engine's own figures in each snapshot
"""

import asyncio
import contextvars
import importlib
import threading
import time

import pytest

from ai.web.metrics.metrics import MetricsManager

# The module itself (the package re-exports the singleton under the same name)
metrics_module = importlib.import_module('ai.web.metrics.metrics')


# ============================================================================
# FIXTURES
# ============================================================================


@pytest.fixture
def m():
    """Create a fresh MetricsManager for each test."""
    return MetricsManager()


# ============================================================================
# TIMER TESTS
# ============================================================================


class TestTimer:
    """Tests for the timer() context manager."""

    def test_timer_basic(self, m):
        """timer() should record positive elapsed milliseconds."""
        with m.timer('gpu'):
            time.sleep(0.01)  # 10ms

        report = m._take_snapshot()
        assert 'gpu' in report['timers']
        assert report['timers']['gpu'] > 0

    def test_timer_accumulates(self, m):
        """Multiple timer() calls with the same name should accumulate."""
        # First call
        with m.timer('gpu'):
            time.sleep(0.01)

        first = m._take_snapshot()['timers']['gpu']

        # Second call — should add to the first
        with m.timer('gpu'):
            time.sleep(0.01)

        second = m._take_snapshot()['timers']['gpu']
        assert second > first

    def test_timer_different_names(self, m):
        """timer() with different names should create separate entries."""
        with m.timer('gpu'):
            time.sleep(0.005)
        with m.timer('preprocess'):
            time.sleep(0.005)

        report = m._take_snapshot()
        assert 'gpu' in report['timers']
        assert 'preprocess' in report['timers']


# ============================================================================
# ADD_TIME TESTS
# ============================================================================


class TestAddTime:
    """Tests for the add_time() dict-based timer accumulation."""

    def test_add_time_single_key(self, m):
        """add_time() should set a timer value."""
        m.add_time({'gpu': 42.5})

        report = m._take_snapshot()
        assert report['timers']['gpu'] == 42.5

    def test_add_time_multiple_keys(self, m):
        """add_time() should set multiple timer values in one call."""
        m.add_time(
            {
                'preprocess': 5.0,
                'gpu': 100.0,
                'postprocess': 3.0,
                'queue_wait': 12.0,
                'latency': 120.0,
            }
        )

        report = m._take_snapshot()
        assert report['timers']['preprocess'] == 5.0
        assert report['timers']['gpu'] == 100.0
        assert report['timers']['postprocess'] == 3.0
        assert report['timers']['queue_wait'] == 12.0
        assert report['timers']['latency'] == 120.0

    def test_add_time_accumulates(self, m):
        """Multiple add_time() calls should accumulate values."""
        m.add_time({'gpu': 50.0})
        m.add_time({'gpu': 30.0})

        report = m._take_snapshot()
        assert report['timers']['gpu'] == 80.0

    def test_timer_and_add_time_combine(self, m):
        """timer() and add_time() should accumulate into the same key."""
        # Start with add_time
        m.add_time({'gpu': 50.0})

        # Then use timer context manager
        with m.timer('gpu'):
            time.sleep(0.01)

        report = m._take_snapshot()
        # Should be 50ms + whatever the timer measured (~10ms)
        assert report['timers']['gpu'] > 50.0


# ============================================================================
# COUNTER TESTS
# ============================================================================


class TestCounter:
    """Tests for the counter() method."""

    def test_counter_basic(self, m):
        """counter() should record an integer value."""
        m._count_engine('gpu_inference_count', 1)

        report = m._take_snapshot()
        assert report['counters']['gpu_inference_count'] == 1

    def test_counter_accumulates(self, m):
        """Multiple counter() calls should accumulate."""
        m._count_engine('gpu_inference_count', 1)
        m._count_engine('gpu_inference_count', 1)
        m._count_engine('gpu_inference_count', 1)

        report = m._take_snapshot()
        assert report['counters']['gpu_inference_count'] == 3

    def test_counter_arbitrary_value(self, m):
        """counter() should accept values other than 1."""
        m.counter('pages', 42)

        report = m._take_snapshot()
        assert report['counters']['pages'] == 42


# ============================================================================
# EVENT TESTS
# ============================================================================


class TestEvent:
    """Tests for the event() method."""

    def test_event_basic(self, m):
        """event() should append a structured dict."""
        m.event({'llamaparse_pages': 10, 'mode': 'precise'})

        report = m._take_snapshot()
        assert len(report['events']) == 1
        assert report['events'][0]['llamaparse_pages'] == 10

    def test_event_preserves_order(self, m):
        """Multiple events should be recorded in order."""
        m.event({'seq': 1})
        m.event({'seq': 2})
        m.event({'seq': 3})

        report = m._take_snapshot()
        assert len(report['events']) == 3
        assert [e['seq'] for e in report['events']] == [1, 2, 3]


# ============================================================================
# RESET TESTS
# ============================================================================


class TestReset:
    """Tests for the _reset() method."""

    def test_reset_clears_everything(self, m):
        """_reset() should clear all timers, counters, and events."""
        # Populate all three collections
        m.add_time({'gpu': 100.0})
        m._count_engine('gpu_inference_count', 5)
        m.event({'test': True})

        # Verify they're populated; built, not written, so the event stays for _reset() to clear
        report = m._build_snapshot()
        assert len(report['timers']) > 0
        assert len(report['counters']) > 0
        assert len(report['events']) > 0

        # Reset
        m._reset()

        # Verify everything is empty
        report = m._take_snapshot()
        assert report['timers'] == {}
        assert report['counters'] == {}
        assert report['events'] == []


# ============================================================================
# REPORT TESTS
# ============================================================================


class TestReport:
    """Tests for the _take_snapshot() method."""

    def test_report_returns_snapshot(self, m):
        """_take_snapshot() should return a snapshot independent of future mutations."""
        m.add_time({'gpu': 100.0})
        report1 = m._take_snapshot()

        # Mutate after snapshot
        m.add_time({'gpu': 50.0})
        report2 = m._take_snapshot()

        # First snapshot should be unchanged
        assert report1['timers']['gpu'] == 100.0
        assert report2['timers']['gpu'] == 150.0

    def test_report_empty(self, m):
        """_take_snapshot() on a fresh manager should return empty collections."""
        report = m._take_snapshot()
        assert report == {'timers': {}, 'counters': {}, 'events': [], 'traces': {}}

    def test_report_shape(self, m):
        """_take_snapshot() should always have timers, counters, and events keys."""
        report = m._take_snapshot()
        assert 'timers' in report
        assert 'counters' in report
        assert 'events' in report


# ============================================================================
# THREAD SAFETY TESTS
# ============================================================================


class TestThreadSafety:
    """Tests for concurrent access from multiple threads."""

    def test_concurrent_timers(self, m):
        """N threads calling timer('gpu') concurrently should all accumulate."""
        num_threads = 20
        sleep_ms = 10  # Each thread sleeps 10ms
        barrier = threading.Barrier(num_threads)

        def worker():
            """Each worker times a sleep and accumulates into 'gpu'."""
            barrier.wait()  # Synchronize start
            with m.timer('gpu'):
                time.sleep(sleep_ms / 1000)

        # Launch all threads
        threads = [threading.Thread(target=worker) for _ in range(num_threads)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        report = m._take_snapshot()
        # Each thread added ~10ms, total should be roughly 200ms
        # (they run in parallel so wall-clock is ~10ms, but accumulated is ~200ms)
        assert report['timers']['gpu'] >= num_threads * sleep_ms * 0.5  # Allow some slack

    def test_concurrent_counters(self, m):
        """N threads incrementing the same counter should all be counted."""
        num_threads = 100
        increments_per_thread = 100
        barrier = threading.Barrier(num_threads)

        def worker():
            """Each worker increments the counter many times."""
            barrier.wait()  # Synchronize start
            for _ in range(increments_per_thread):
                m._count_engine('gpu_inference_count', 1)

        # Launch all threads
        threads = [threading.Thread(target=worker) for _ in range(num_threads)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        report = m._take_snapshot()
        # Must be exactly num_threads * increments_per_thread — no lost updates
        assert report['counters']['gpu_inference_count'] == num_threads * increments_per_thread

    def test_concurrent_mixed(self, m):
        """Mixed timer + counter + add_time from multiple threads."""
        num_threads = 20
        barrier = threading.Barrier(num_threads)

        def worker():
            """Each worker does a bit of everything."""
            barrier.wait()
            with m.timer('gpu'):
                time.sleep(0.005)
            m._count_engine('gpu_inference_count', 1)
            m.add_time({'preprocess': 1.0, 'postprocess': 0.5})

        # Launch all threads
        threads = [threading.Thread(target=worker) for _ in range(num_threads)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        report = m._take_snapshot()
        # All counters should equal num_threads
        assert report['counters']['gpu_inference_count'] == num_threads
        # All add_time values should accumulate correctly
        assert report['timers']['preprocess'] == num_threads * 1.0
        assert report['timers']['postprocess'] == num_threads * 0.5
        # timer('gpu') should have some positive value from all threads
        assert report['timers']['gpu'] > 0


# ============================================================================
# REQUEST TREE TESTS (plan 8.2)
# ============================================================================


class TestTraces:
    """A thread bound to a request tree books into that tree's bucket as well as the totals."""

    def test_a_bound_thread_books_into_its_tree(self, m):
        previous = m._set_current_trace(7)
        assert previous is None
        m._add_engine_time({'gpu_compute': 10.0})
        m._count_engine('bytes_in', 5)
        m._set_current_trace(None)
        m._add_engine_time({'gpu_compute': 2.0})  # unbound: totals only
        report = m._take_snapshot()
        assert report['timers']['gpu_compute'] == 12.0
        assert report['traces'] == {
            '7': {'timers': {'gpu_compute': 10.0}, 'counters': {'bytes_in': 5}, 'closed': False}
        }

    def test_trace_timer_reads_one_trees_timer(self, m):
        m._set_current_trace(3)
        m._add_engine_time({'gpu_queue_wait': 30.0})
        m._set_current_trace(None)
        assert m._trace_timer(3, 'gpu_queue_wait') == 30.0
        assert m._trace_timer(3, 'other') == 0.0 and m._trace_timer(99, 'gpu_queue_wait') == 0.0

    def test_a_closed_tree_rides_one_snapshot_then_leaves(self, m):
        m._set_current_trace(4)
        m._add_engine_time({'hold_time': 50.0})
        m._set_current_trace(None)
        m._close_trace(4)
        first = m._take_snapshot()
        assert first['traces']['4']['closed'] is True and first['traces']['4']['timers'] == {'hold_time': 50.0}
        assert m._take_snapshot()['traces'] == {}
        # The engine totals keep what the tree booked
        assert m._take_snapshot()['timers']['hold_time'] == 50.0

    def test_reset_clears_the_trees(self, m):
        m._set_current_trace(1)
        m._count_engine('bytes_in', 1)
        m._set_current_trace(None)
        m._reset()
        assert m._take_snapshot()['traces'] == {}


# ============================================================================
# REQUEST LINK TESTS
# ============================================================================


class TestRequestLink:
    """The current request is a context variable: copied contexts carry it, a bare new thread does not."""

    def test_current_trace_reads_the_binding(self, m):
        assert m.current_trace() is None
        assert m._set_current_trace(5) is None
        assert m.current_trace() == 5
        previous = m._set_current_trace(None)
        assert m.current_trace() is None
        # What comes back restores the binding: the engine-minted object, never the bare id
        assert previous != 5
        m._set_current_trace(previous)
        assert m.current_trace() == 5

    def test_a_new_thread_starts_unbound(self, m):
        m._set_current_trace(9)
        seen = []
        thread = threading.Thread(target=lambda: seen.append(m.current_trace()))
        thread.start()
        thread.join()
        m._set_current_trace(None)
        assert seen == [None]

    def test_a_copied_context_carries_the_binding_into_a_thread(self, m):
        m._set_current_trace(9)
        context = contextvars.copy_context()
        m._set_current_trace(None)
        thread = threading.Thread(target=context.run, args=(m._add_engine_time, {'cpu_thread': 3.0}))
        thread.start()
        thread.join()
        assert m._take_snapshot()['traces']['9']['timers'] == {'cpu_thread': 3.0}

    def test_asyncio_to_thread_carries_the_binding(self, m):
        async def main():
            m._set_current_trace(11)
            await asyncio.to_thread(m._add_engine_time, {'cpu_thread': 2.0})

        asyncio.run(main())
        assert m.current_trace() is None  # the task's binding stayed in the task
        assert m._take_snapshot()['traces']['11']['timers'] == {'cpu_thread': 2.0}


# ============================================================================
# ADD_TIME_TO TESTS
# ============================================================================


class TestAddTimeTo:
    """_add_time_to() books to a named tree, whatever the current binding."""

    def test_books_to_the_named_tree_and_the_totals(self, m):
        m._add_time_to(3, {'cpu_child': 40.0})
        report = m._take_snapshot()
        assert report['timers']['cpu_child'] == 40.0
        assert report['traces']['3']['timers'] == {'cpu_child': 40.0}

    def test_ignores_the_current_binding(self, m):
        m._set_current_trace(1)
        m._add_time_to(2, {'cpu_child': 5.0})
        m._set_current_trace(None)
        assert set(m._take_snapshot()['traces']) == {'2'}

    def test_any_key_but_the_process_cpu_reaches_the_totals_only(self, m):
        """GPU (or anything else) named onto a tree goes to the engine totals: no node can bill a neighbour's caller."""
        m._add_time_to(2, {'gpu_compute': 100.0, 'gpu_memory': 3.0, 'hold_time': 9.0, 'cpu_thread': 1.0})
        m._add_time_to(4, {'gpu_compute': 100.0})
        report = m._take_snapshot()
        assert report['timers'] == {'gpu_compute': 200.0, 'gpu_memory': 3.0, 'hold_time': 9.0, 'cpu_thread': 1.0}
        assert report['traces'] == {'2': {'timers': {'cpu_thread': 1.0}, 'counters': {}, 'closed': False}}

    def test_the_trace_keys_are_the_ones_rocketlib_process_books(self):
        assert metrics_module.CONST_TRACE_TIMERS == {'cpu_child', 'cpu_thread'}


# ============================================================================
# HOLD TESTS
# ============================================================================


class TestTraceHolds:
    """Work holding a tree (a child process it started) keeps its close waiting."""

    def test_a_held_tree_closes_with_its_last_hold(self, m):
        m._hold_trace_open(6)
        m._hold_trace_open(6)
        m._close_trace(6)
        assert m._take_snapshot()['traces']['6']['closed'] is False
        m._release_trace_hold(6)
        assert m._take_snapshot()['traces']['6']['closed'] is False
        m._release_trace_hold(6)
        assert m._take_snapshot()['traces']['6']['closed'] is True
        assert m._take_snapshot()['traces'] == {}

    def test_a_release_before_the_close_leaves_it_open(self, m):
        m._hold_trace_open(8)
        m._release_trace_hold(8)
        assert m._take_snapshot()['traces']['8']['closed'] is False
        m._close_trace(8)
        assert m._take_snapshot()['traces']['8']['closed'] is True

    def test_the_hold_fields_stay_out_of_the_snapshot(self, m):
        m._hold_trace_open(2)
        assert m._take_snapshot()['traces']['2'] == {'timers': {}, 'counters': {}, 'closed': False}

    def test_has_open_traces(self, m):
        assert m.has_open_traces() is False
        m._hold_trace_open(4)
        assert m.has_open_traces() is True
        m._close_trace(4)
        m._release_trace_hold(4)
        assert m.has_open_traces() is False


# ============================================================================
# DELIVERED TREE TESTS
# ============================================================================


class TestDeliveredTrees:
    """A tree whose final state was delivered is never created again by a late booking."""

    def test_a_late_booking_goes_to_the_totals_only(self, m):
        m._add_time_to(5, {'cpu_thread': 1.0})
        m._close_trace(5)
        m._take_snapshot()  # delivers it
        m._add_time_to(5, {'cpu_thread': 2.0})
        m._set_current_trace(5)
        m._count_engine('bytes_in', 1)
        m._set_current_trace(None)
        m._hold_trace_open(5)
        m._close_trace(5)
        report = m._take_snapshot()
        assert report['traces'] == {}
        assert report['timers']['cpu_thread'] == 3.0
        assert report['counters']['bytes_in'] == 1

    def test_only_the_most_recent_trees_are_remembered(self, m, monkeypatch):
        monkeypatch.setattr(metrics_module, 'CONST_DELIVERED_TRACES', 2)
        for trace_id in (1, 2, 3):
            m._close_trace(trace_id)
        m._take_snapshot()
        # The key is one _add_time_to books onto a tree (an arbitrary key now reaches the totals only)
        m._add_time_to(1, {'cpu_thread': 1.0})  # forgotten: it has a bucket again
        m._add_time_to(3, {'cpu_thread': 1.0})  # remembered: totals only
        assert set(m._take_snapshot()['traces']) == {'1'}

    def test_reset_forgets_the_delivered_trees(self, m):
        m._close_trace(7)
        m._take_snapshot()
        m._reset()
        m._add_time_to(7, {'cpu_thread': 1.0})
        assert set(m._take_snapshot()['traces']) == {'7'}


# ============================================================================
# NODE CODE NAMES NO TREE
# ============================================================================


class TestNodeCodeNamesNoTree:
    """Only the engine binds a context to a tree and closes one: node code books into the binding it is given."""

    def test_a_node_cannot_book_gpu_onto_another_requests_tree(self, m):
        """Request 1's node tries to bind request 2's tree before its inference: its GPU lands on 1, never on 2."""
        m._set_current_trace(2)
        m._add_engine_time({'hold_time': 5.0})  # request 2, live on the same engine
        m._set_current_trace(1)  # the engine runs a step of request 1
        with pytest.raises(AttributeError):
            m.set_current_trace(2)
        m._add_engine_time({'gpu_compute': 100.0, 'gpu_memory': 4.0})
        m._set_current_trace(None)
        traces = m._take_snapshot()['traces']
        assert traces['1']['timers'] == {'gpu_compute': 100.0, 'gpu_memory': 4.0}
        assert traces['2']['timers'] == {'hold_time': 5.0}

    def test_gpu_after_an_attempted_early_close_stays_on_the_request(self, m):
        """A node tries to close its own tree (or every tree) before its inference: the tree stays open and takes the GPU."""
        m._set_current_trace(3)
        m._add_engine_time({'cpu_thread': 1.0})
        with pytest.raises(AttributeError):
            m.close_trace(3)
        with pytest.raises(AttributeError):
            m.close_all_traces()
        assert m._take_snapshot()['traces']['3']['closed'] is False  # a snapshot meanwhile delivers nothing
        m._add_engine_time({'gpu_compute': 30.0})
        m._set_current_trace(None)
        m._close_trace(3)  # the engine ends the binding
        tree = m._take_snapshot()['traces']['3']
        assert tree == {'timers': {'cpu_thread': 1.0, 'gpu_compute': 30.0}, 'counters': {}, 'closed': True}


# ============================================================================
# ENGINE BLOCK TESTS
# ============================================================================


class TestEngineBlock:
    """The engine's own figures ride each snapshot while a reader is set."""

    def test_no_reader_no_block(self, m):
        assert 'engine' not in m._take_snapshot()

    def test_the_reader_fills_the_block(self, m):
        m._set_engine_reader(lambda: {'children_cpu_ms': 12.0, 'busy_cpu_ms': 3.0})
        assert m._take_snapshot()['engine'] == {'children_cpu_ms': 12.0, 'busy_cpu_ms': 3.0}

    def test_a_failing_reader_costs_only_the_block(self, m):
        def broken():
            raise RuntimeError('cannot read')

        m._set_engine_reader(broken)
        m.add_time({'gpu': 1.0})
        report = m._take_snapshot()
        assert 'engine' not in report
        assert report['timers'] == {'gpu': 1.0}


class TestEngineWorkAndEngineEnd:
    """CPU of engine work kept off a request step; every tree delivered when the engine ends."""

    def test_excluded_cpu_is_taken_once_per_thread(self, m):
        m._exclude_thread_cpu(10.0)
        m._exclude_thread_cpu(5.0)
        seen = []
        worker = threading.Thread(target=lambda: seen.append(m._take_excluded_thread_cpu()))
        worker.start()
        worker.join()
        assert seen == [0.0], "another thread's engine work is not this one's"
        assert m._take_excluded_thread_cpu() == 15.0
        assert m._take_excluded_thread_cpu() == 0.0

    def test_close_all_traces_delivers_held_and_open_trees(self, m):
        m._add_time_to(1, {'cpu_child': 3.0})
        m._hold_trace_open(1)
        m._close_trace(1)  # held: stays open
        m._add_time_to(2, {'cpu_thread': 4.0})  # never closed
        assert m.has_open_traces()

        m._close_all_traces()

        traces = m._take_snapshot()['traces']
        assert traces['1']['closed'] and traces['2']['closed']
        assert not m.has_open_traces()


class TestIncrementalTraceSnapshots:
    """Dirty-trace snapshots omit unchanged idle open traces and skip json.dumps when events is empty."""

    def test_build_snapshot_skips_json_dumps_when_events_empty(self, m, monkeypatch):
        dumps_calls = []
        orig_dumps = metrics_module.json.dumps

        def counting_dumps(*args, **kwargs):
            dumps_calls.append(1)
            return orig_dumps(*args, **kwargs)

        monkeypatch.setattr(metrics_module.json, 'dumps', counting_dumps)
        m._add_time_to(1, {'cpu_thread': 1.5})

        snap = m._build_snapshot()
        assert snap['events'] == []
        assert len(dumps_calls) == 0, 'empty events must not trigger json.dumps under lock'

        m.event({'k': 'v'})  # calls json.dumps once for event size
        before = len(dumps_calls)
        snap2 = m._build_snapshot()
        assert len(snap2['events']) == 1
        assert len(dumps_calls) == before + 1

    def test_idle_open_traces_omitted_after_written_until_mutated_or_closed(self, m):
        m._add_time_to(1, {'cpu_thread': 1.0})
        m._add_time_to(2, {'cpu_thread': 2.0})

        # Unwritten snapshot keeps both traces dirty (failed write retry safety)
        s0 = m._build_snapshot()
        assert set(s0['traces']) == {'1', '2'}
        s1 = m._build_snapshot()
        assert set(s1['traces']) == {'1', '2'}

        # Book to trace 2 between build and written: trace 1 turns clean, trace 2 stays dirty
        m._add_time_to(2, {'cpu_thread': 0.5})
        m._snapshot_written(s1)

        s2 = m._take_snapshot()
        assert set(s2['traces']) == {'2'}
        assert s2['traces']['2']['timers']['cpu_thread'] == 2.5

        # Both open traces are now clean: subsequent snapshot sends neither, though both remain open
        assert m.has_open_traces() is True
        assert m._has_undelivered_traces() is True
        assert m._take_snapshot()['traces'] == {}

        # Closing trace 1 emits only trace 1, leaving clean idle trace 2 untouched
        m._close_trace(1)
        s3 = m._take_snapshot()
        assert set(s3['traces']) == {'1'}
        assert s3['traces']['1']['closed'] is True
        assert m._take_snapshot()['traces'] == {}
        assert m.has_open_traces() is True

    def test_close_requested_held_trace_stays_dirty_until_closed(self, m):
        """A trace held by a child after close_requested stays dirty so periodic snapshots refresh TaskMetrics._ending."""
        m._add_time_to(9, {'cpu_thread': 1.0})
        m._hold_trace_open(9)
        m._take_snapshot()
        # Non-closing hold change on a clean open trace does not re-dirty it
        m._hold_trace_open(9)
        m._release_trace_hold(9)
        assert m._take_snapshot()['traces'] == {}

        # Once close is requested while a hold remains, trace stays dirty across snapshots
        m._close_trace(9)
        assert m._take_snapshot()['traces']['9']['closed'] is False
        assert m._take_snapshot()['traces']['9']['closed'] is False

        # Releasing final hold closes and delivers it once
        m._release_trace_hold(9)
        assert m._take_snapshot()['traces']['9']['closed'] is True
        assert m._take_snapshot()['traces'] == {}
