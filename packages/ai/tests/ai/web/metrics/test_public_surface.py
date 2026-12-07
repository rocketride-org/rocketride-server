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
The metering surface node code can reach, and the doors it no longer has (R389).

Node code imports ``ai.web.metrics`` and ``rocketlib.process`` like any other
module and shares the engine's process. Only engine-measured figures are
billed, so every public name there is one node code may call: booking on its
own request's context, a read that changes nothing, or the node API that
charges the request current when it is called. Everything that names a
request, moves CPU between requests, switches charging off, wipes figures,
closes a tree or takes the snapshot is the engine's, behind a leading
underscore.

THE LIMIT (R389). Closed, and tested here: every public call node code can
make (metrics, rocketlib.process, rocketlib.gateway, the metering names of
rocketlib and engLib), and the accidents (a figure, name or event the engine
could not write, an unbounded snapshot or a line too long for the server's
reader, a context captured in one request and run in another's step).
Not closed, and node review's to catch: node code that deliberately rebinds
module attributes, calls private names (every name with a leading
underscore), rewrites rocketlib's or ai.web.metrics' classes, or runs work on
a stdlib ``threading.Thread`` or in a ``contextvars.Context()`` on a thread
of its own (charged to no request; engine GPU or CPU booked so while a
request runs is named in the snapshot's ``unattributed`` block); and the LLM
token counters ``ai.common.llm_adapter`` books from a provider's answer,
shown and never priced. Orgs sharing one engine process are R304's.

Tests cover:
- One test per closed door, from the calls node code can make: the public
  name is gone and its effect does not happen
- The guard: the public names of ``ai.web.metrics``, its ``metrics`` manager,
  and ``rocketlib.process``'s metering surface against explicit allow-lists,
  so a new public name fails here until it is reviewed and listed
"""

import contextvars
import importlib
import inspect
import json
import os
import re
import subprocess
import sys
import threading
import time
import typing
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Set, Tuple

import engLib
import pytest

import rocketlib
from ai.modules.data import data_conn
from ai.modules.data.data_conn import DataConn
from ai.web.metrics.metrics import MetricsManager

process = importlib.import_module('rocketlib.process')
metrics_package = importlib.import_module('ai.web.metrics')
metrics_module = importlib.import_module('ai.web.metrics.metrics')
cpu_module = importlib.import_module('ai.web.metrics.cpu')
taskhook = importlib.import_module('ai.web.metrics.taskhook')
gateway_module = importlib.import_module('rocketlib.gateway')


# ============================================================================
# HELPERS
# ============================================================================


def _burn(seconds: float = 0.05) -> None:
    """Spend CPU on this thread until its own clock has moved ``seconds``."""
    started = time.thread_time()
    while time.thread_time() - started < seconds:
        pass


class _RecordingMeter:
    """rocketlib's process meter with request 7 current, recording what is booked to which request."""

    def __init__(self) -> None:
        self.booked: List[Tuple[int, Dict[str, float]]] = []

    def current_request(self) -> int:
        return 7

    def add_time_to(self, request: int, timers: Dict[str, float]) -> None:
        self.booked.append((request, dict(timers)))

    def hold(self, request: int) -> None:
        pass

    def release(self, request: int) -> None:
        pass

    def detach(self) -> Any:
        return None

    def restore(self, previous: Any, excluded_ms: float) -> None:
        pass

    def take_excluded(self) -> float:
        return 0.0

    def exclude(self, ms: float) -> None:
        pass


@pytest.fixture
def m():
    """A fresh MetricsManager: the same class as the ``metrics`` node code imports."""
    return MetricsManager()


@pytest.fixture
def recording(monkeypatch):
    """The recording meter, registered in place of the engine's."""
    meter = _RecordingMeter()
    monkeypatch.setattr(process, '_meter', meter)
    return meter


# ============================================================================
# THE CLOSED DOORS (R389)
# ============================================================================


class TestClosedDoors:
    """Each door node code had: the public name is gone, and what it did does not happen."""

    def test_a_node_cannot_move_cpu_onto_another_requests_tree(self, m):
        """Door 1, add_time_to: request 1's node names request 2's tree with CPU; 2's weight in the split is unchanged."""
        m._set_current_trace(2)
        m._add_engine_time({'cpu_thread': 10.0})  # request 2, live on the same engine
        m._set_current_trace(1)  # the engine runs a step of request 1
        with pytest.raises(AttributeError):
            m.add_time_to(2, {'cpu_child': 1e6, 'cpu_thread': 1e6})
        # Nor through rocketlib's table of linked children (a process linked to request 2)
        with pytest.raises(AttributeError):
            process.CHILDREN.link(os.getpid(), 2)
        with pytest.raises(AttributeError):
            process.ChildTable().link(os.getpid(), 2)
        m._add_engine_time({'cpu_thread': 10.0})
        m._set_current_trace(None)
        traces = m._take_snapshot()['traces']
        assert traces['2']['timers'] == {'cpu_thread': 10.0}
        assert traces['1']['timers'] == {'cpu_thread': 10.0}

    def test_a_node_cannot_read_another_requests_figures(self, m):
        """trace_timer: request 1's node read request 2's timers (another caller's usage); the read is the engine's.

        Fails before this change: ``m.trace_timer(2, 'gpu_compute')`` returned request 2's figure.
        """
        m._set_current_trace(2)
        m._add_engine_time({'gpu_compute': 25.0})  # request 2, another caller on the same engine
        m._set_current_trace(1)
        with pytest.raises(AttributeError):
            m.trace_timer(2, 'gpu_compute')
        m._set_current_trace(None)

    def test_a_node_cannot_switch_charging_off(self, recording):
        """Door 2, set_meter: a node unregisters the meter; the engine's stays, and work is still charged to its request."""
        with pytest.raises(AttributeError):
            process.set_meter(None)
        assert process._meter is recording
        process.METERED_EXECUTOR.submit(_burn).result()
        assert [request for request, timers in recording.booked if timers.get('cpu_thread', 0.0) > 0] == [7]

    def test_a_node_cannot_wipe_the_engines_figures(self, m):
        """Door 3, reset: request 1's node clears the manager; request 2's GPU and the engine totals stay."""
        m._set_current_trace(2)
        m._add_engine_time({'gpu_compute': 100.0})
        m._set_current_trace(1)
        with pytest.raises(AttributeError):
            m.reset()
        m._set_current_trace(None)
        snapshot = m._take_snapshot()
        assert snapshot['traces']['2']['timers'] == {'gpu_compute': 100.0}
        assert snapshot['timers'] == {'gpu_compute': 100.0}

    def test_a_node_cannot_zero_its_own_cpu_weight(self, m, monkeypatch):
        """Door 4, exclude_thread_cpu: a node keeps its step's CPU off its stopwatch; the step is still booked its CPU."""
        monkeypatch.setattr(data_conn, '_metrics', m)
        refused = []

        def step():
            _burn()
            try:
                m.exclude_thread_cpu(1e9)
            except AttributeError:
                refused.append('exclude_thread_cpu')

        DataConn._exec_request(5, step)
        assert refused == ['exclude_thread_cpu']
        assert not hasattr(m, 'take_excluded_thread_cpu')
        assert m._trace_timer(5, 'cpu_thread') >= 40.0

    def test_a_node_cannot_finish_a_held_trees_close_early(self, m):
        """Door 5, release_trace_hold: a child still holds request 4's tree; the node's release closes nothing, the child's CPU lands."""
        m._hold_trace_open(4)  # a child process linked to request 4 (rocketlib.process)
        m._close_trace(4)  # the binding ended; the child still runs
        with pytest.raises(AttributeError):
            m.release_trace_hold(4)
        with pytest.raises(AttributeError):
            m.hold_trace_open(4)
        assert m._take_snapshot()['traces']['4']['closed'] is False
        m._add_time_to(4, {'cpu_child': 30.0})  # the child's CPU, sampled after
        m._release_trace_hold(4)  # the child is reaped
        assert m._take_snapshot()['traces']['4'] == {'timers': {'cpu_child': 30.0}, 'counters': {}, 'closed': True}

    def test_a_node_cannot_run_its_own_work_as_the_engines(self, recording):
        """Engine work and detached work: a node cannot run its request's work charged to nobody; submit still charges it."""
        with pytest.raises(AttributeError):
            process.engine_work()
        with pytest.raises(AttributeError):
            process.METERED_EXECUTOR.submit_detached(_burn)
        process.METERED_EXECUTOR.submit(_burn).result()
        assert [request for request, timers in recording.booked if timers.get('cpu_thread', 0.0) > 0] == [7]

    def test_a_node_cannot_take_the_snapshot_and_lose_a_closed_tree(self, m):
        """The snapshot and its engine reader: a snapshot a node took would deliver a closed tree into nothing; the engine's still carries it."""
        m._set_current_trace(3)
        m._add_engine_time({'gpu_compute': 25.0})
        m._set_current_trace(None)
        m._close_trace(3)
        with pytest.raises(AttributeError):
            m.report()
        with pytest.raises(AttributeError):
            m.set_engine_reader(lambda: {'busy_cpu_ms': 1e12})
        snapshot = m._take_snapshot()
        assert snapshot['traces']['3'] == {'timers': {'gpu_compute': 25.0}, 'counters': {}, 'closed': True}
        assert 'engine' not in snapshot

    def test_a_node_cannot_call_the_task_hooks(self):
        """The C++ lifecycle hooks: the first wipes every figure, the last closes every tree; neither is public."""
        for name in ('taskMetricsBegin', 'taskMetricsObjectBegin', 'taskMetricsObjectEnd', 'taskMetricsEnd'):
            assert not hasattr(metrics_package, name), name
            assert not hasattr(taskhook, name), name
            assert callable(getattr(metrics_package, f'_{name}')), f'ai.web.metrics binds _{name} for the engine'


# ============================================================================
# THE SECOND ROUND (R389): the bookings, the snapshot, the binding, our own threads
# ============================================================================


class TestBookings:
    """Item 1: the public bookings take only a node's own names, and only finite, non-negative figures."""

    @pytest.mark.parametrize(
        'name',
        [
            'cpu_thread',
            'cpu_child',
            'gpu_compute',
            'gpu_memory',
            'hold_time',
            'bytes_in',
            'requests',
            'llm_input_tokens',
        ],
    )
    def test_an_engine_name_is_refused(self, m, name):
        """Booked by a node, an engine name would move or erase a charge, or bill GPU no engine measured."""
        m._set_current_trace(1)
        with pytest.raises(ValueError):
            m.add_time({name: 1.0})
        with pytest.raises(ValueError):
            m.counter(name, 1)
        with pytest.raises(ValueError):
            with m.timer(name):
                pass
        m._set_current_trace(None)
        assert m._take_snapshot()['timers'] == {} and m._take_snapshot()['counters'] == {}

    @pytest.mark.parametrize('value', [-1.0, -1e12, float('nan'), float('inf'), None, 'ten', True])
    def test_a_figure_that_is_not_a_finite_non_negative_number_is_refused(self, m, value):
        with pytest.raises(ValueError):
            m.add_time({'my_parse': value})
        with pytest.raises(ValueError):
            m.counter('my_pages', value)
        assert m._take_snapshot()['timers'] == {}

    def test_one_refused_entry_books_none_of_the_dict(self, m):
        with pytest.raises(ValueError):
            m.add_time({'my_parse': 5.0, 'gpu_compute': 1e9})
        assert m._take_snapshot()['timers'] == {}

    def test_a_nodes_own_names_are_booked(self, m):
        m.add_time({'my_parse': 5.0})
        m.counter('my_pages', 3)
        snapshot = m._take_snapshot()
        assert snapshot['timers'] == {'my_parse': 5.0} and snapshot['counters'] == {'my_pages': 3}

    def test_rebinding_a_public_constant_loosens_no_check(self, m, monkeypatch):
        """The checks hold their own copies: emptying the engine names in the module lets nothing through."""
        monkeypatch.setattr(metrics_module, 'CONST_ENGINE_NAMES', frozenset())
        monkeypatch.setattr(metrics_module, 'CONST_ENGINE_PREFIXES', ())
        monkeypatch.setattr(metrics_module, 'CONST_COUNTER_MAX', 2**80)
        with pytest.raises(ValueError):
            m.add_time({'gpu_compute': 1.0})
        m.counter('my_pages', 2**70)
        assert m._take_snapshot()['counters'] == {'my_pages': metrics_module._COUNTER_MAX}


class TestSnapshotAlwaysWrites:
    """Item 2: nothing booked can stop the engine writing a snapshot, and a snapshot not written loses no tree."""

    def _writable(self, snapshot: dict) -> None:
        """As the engine writes it: strict JSON, 64-bit integers, valid UTF-8."""
        text = json.dumps(snapshot, allow_nan=False)
        text.encode('utf-8')
        for name, value in [*snapshot['counters'].items(), *snapshot['timers'].items()]:
            assert value <= 2**63 - 1, name

    def test_a_huge_count_is_held_at_its_bound(self, m):
        m.counter('my_pages', 2**63)
        m.counter('my_pages', 2**63)
        snapshot = m._take_snapshot()
        assert snapshot['counters']['my_pages'] == metrics_module.CONST_COUNTER_MAX
        self._writable(snapshot)

    def test_a_huge_time_is_held_at_its_bound(self, m):
        m.add_time({'my_parse': 1e308})
        m.add_time({'my_parse': 1e308})
        snapshot = m._take_snapshot()
        assert snapshot['timers']['my_parse'] == metrics_module.CONST_TIMER_MAX
        self._writable(snapshot)

    @pytest.mark.parametrize(
        'event',
        [
            {'k': 2**70},
            {'k': '\ud800'},
            {'\ud800': 1},
            {'k': float('nan')},
            {'k': float('inf')},
            {'k': object()},
            {1: 'not a string key'},
            'not a dict',
        ],
    )
    def test_an_event_the_engine_cannot_write_is_refused(self, m, event):
        with pytest.raises(ValueError):
            m.event(event)
        assert m._take_snapshot()['events'] == []

    def test_a_name_the_engine_cannot_write_is_refused(self, m):
        with pytest.raises(ValueError):
            m.counter('\ud800', 1)
        with pytest.raises(ValueError):
            m.add_time({'x' * 1000: 1.0})

    def test_an_event_changed_after_it_was_recorded_stays_as_recorded(self, m):
        data = {'k': [1, 2]}
        m.event(data)
        data['k'].append(2**70)
        data['bad'] = '\ud800'
        snapshot = m._take_snapshot()
        assert snapshot['events'] == [{'k': [1, 2]}]
        self._writable(snapshot)

    def test_a_snapshot_not_written_keeps_its_closed_trees(self, m):
        """Built and not written (the line failed): the closed tree rides the next snapshot."""
        m._set_current_trace(3)
        m._add_engine_time({'gpu_compute': 25.0})
        m._set_current_trace(None)
        m._close_trace(3)
        first = m._build_snapshot()  # the engine could not write it
        assert first['traces']['3']['closed'] is True
        second = m._build_snapshot()
        assert second['traces']['3'] == first['traces']['3']
        m._snapshot_written(second)
        assert m._build_snapshot()['traces'] == {}


class TestBindings:
    """Item 4: the request variable holds an engine-minted binding; a bare id or an ended binding books nothing."""

    def test_a_node_that_sets_the_variable_to_another_requests_id_books_nothing_there(self, m):
        m._set_current_trace(2)
        m._add_engine_time({'cpu_thread': 1.0})  # request 2, live on the same engine
        m._set_current_trace(1)
        # Node code finds the variable by name in its context and names request 2
        variable = next(var for var in contextvars.copy_context() if var.name.startswith('rr_metrics_request_'))
        variable.set(2)
        m._add_engine_time({'gpu_compute': 500.0})
        m._set_current_trace(None)
        snapshot = m._take_snapshot()
        assert snapshot['traces']['2']['timers'] == {'cpu_thread': 1.0}
        assert snapshot['timers']['gpu_compute'] == 500.0  # the totals only

    def test_a_context_captured_in_an_ended_request_books_nothing(self, m):
        m._set_current_trace(3)
        captured = contextvars.copy_context()
        m._set_current_trace(None)
        m._close_trace(3)
        m._take_snapshot()  # request 3's tree delivered: its binding ended
        m._set_current_trace(4)  # request 4's step
        captured.run(m._add_engine_time, {'gpu_compute': 50.0})
        m._add_engine_time({'cpu_thread': 1.0})
        m._set_current_trace(None)
        traces = m._take_snapshot()['traces']
        assert '3' not in traces and traces['4']['timers'] == {'cpu_thread': 1.0}

    def test_a_forged_binding_books_nothing(self, m):
        m._set_current_trace(2)
        m._add_engine_time({'cpu_thread': 1.0})
        m._set_current_trace(None)
        variable = next(var for var in contextvars.copy_context() if var.name.startswith('rr_metrics_request_'))
        variable.set(metrics_module._Binding(2))  # the right id, not the object the engine minted
        m._add_engine_time({'gpu_compute': 500.0})
        variable.set(None)
        assert m._take_snapshot()['traces']['2']['timers'] == {'cpu_thread': 1.0}

    def test_on_a_step_s_thread_the_step_wins_over_any_context(self, m):
        """Second review item 1: in B's step, work run in a context captured in A (ended or live) books to B."""
        m._set_current_trace(3)
        ended = contextvars.copy_context()
        m._set_current_trace(5)
        live = contextvars.copy_context()
        m._set_current_trace(None)
        m._close_trace(3)
        m._take_snapshot()  # A (3) ended
        step = m._begin_step(4)  # B's step on this thread
        try:
            ended.run(m._add_engine_time, {'gpu_compute': 50.0})
            live.run(m._add_engine_time, {'gpu_compute': 7.0})
        finally:
            m._end_step(step)
        traces = m._take_snapshot()['traces']
        assert traces['4']['timers'] == {'gpu_compute': 57.0}
        assert '5' not in traces

    def test_a_binding_s_fields_cannot_be_written(self, m):
        """Second review item 1: no public field of a binding is writable."""
        m._set_current_trace(6)
        binding = m._set_current_trace(None)
        for field in ('ended', 'trace_id'):
            with pytest.raises(AttributeError):
                setattr(binding, field, True)
        m._set_current_trace(binding)
        assert m.current_trace() == 6
        m._set_current_trace(None)


class TestSecondReview:
    """The second review of 305 (R389): accidents, a str subclass, the engine's own references, unattributed work."""

    def test_a_snapshot_carries_the_events_booked_since_the_last_one(self, m):
        """Item 3: a written snapshot clears its events; an event per document never grows the next."""
        for page in range(3):
            m.event({'page': page})
        assert [event['page'] for event in m._take_snapshot()['events']] == [0, 1, 2]
        m.event({'page': 3})
        assert m._take_snapshot()['events'] == [{'page': 3}]
        assert m._take_snapshot()['events'] == []

    def test_a_snapshot_not_written_keeps_its_events(self, m):
        m.event({'page': 1})
        m._build_snapshot()  # its line failed: never marked written
        assert m._take_snapshot()['events'] == [{'page': 1}]

    def test_events_past_their_bound_are_left_out_and_counted(self, m, monkeypatch):
        monkeypatch.setattr(metrics_module, '_EVENTS_MAX', 2)
        for page in range(5):
            m.event({'page': page})  # never raised: innocent data
        snapshot = m._take_snapshot()
        assert len(snapshot['events']) == 2 and snapshot['counters']['events_dropped'] == 3

    def test_an_event_s_strings_and_breadth_are_cut(self, m):
        """Items 3 and 13: a long string is cut, a wide list or dict keeps its first items."""
        m.event({'text': 'x' * 100_000, 'items': list(range(10_000)), 'wide': {f'k{i}': i for i in range(10_000)}})
        (event,) = m._take_snapshot()['events']
        assert len(event['text']) == metrics_module.CONST_EVENT_STRING_MAX
        assert len(event['items']) == metrics_module.CONST_EVENT_BREADTH
        assert len(event['wide']) == metrics_module.CONST_EVENT_BREADTH

    def test_an_event_that_repeats_one_list_is_left_out_before_it_is_copied_whole(self, m):
        """One list in every position fits the depth and breadth bounds yet writes megabytes: the copy stops at the byte bound."""

        class Counted(list):
            reads = 0

            def __iter__(self):
                for item in list.__iter__(self):
                    Counted.reads += 1
                    yield item

        inner = Counted(['x' * 4096] * 256)  # about 1 MiB as JSON
        m.event({'big': Counted([inner] * 16)})  # about 16 MiB, two levels deep, 256 wide at most
        assert Counted.reads < 1000  # stopped within the second copy of the inner list, not after all 16
        snapshot = m._take_snapshot()
        assert snapshot['events'] == [] and snapshot['counters']['events_dropped'] == 1

    def test_a_node_s_names_past_their_bound_are_left_out_and_counted(self, m, monkeypatch):
        """Item 3: a counter named per document grows no snapshot without bound."""
        monkeypatch.setattr(metrics_module, '_NODE_NAMES_MAX', 3)
        for document in range(10):
            m.counter(f'pages_{document}', 1)
        counters = m._take_snapshot()['counters']
        assert len([name for name in counters if name.startswith('pages_')]) == 3
        assert counters['names_dropped'] == 7

    def test_many_models_count_under_their_providers_overflow_and_drop_no_billable_figure(self, m):
        """R520: the model is a per-call value, so the per-model LLM names a table holds are bounded.

        A request names 200 models: the engine's counters and the tree's each
        hold 64 per-model names, the rest counts under
        ``llm.input:openai:other``, the totals are whole, the GPU figure of the
        same tree is there, and the snapshot stays small.
        """
        from ai.llm_usage import CONST_LLM_MODEL_NAMES_MAX

        m._set_current_trace(3)
        for model in range(200):
            m._count_engine(f'llm.input:openai:model-{model}', 10)
        m._add_engine_time({'gpu_compute': 25.0})
        m._set_current_trace(None)
        m._close_trace(3)
        snapshot = m._take_snapshot()

        tree = snapshot['traces']['3']
        for counters in (snapshot['counters'], tree['counters']):
            per_model = [
                name for name in counters if name.startswith('llm.input:openai:') and not name.endswith(':other')
            ]
            assert len(per_model) == CONST_LLM_MODEL_NAMES_MAX
            assert counters['llm.input:openai:other'] == (200 - CONST_LLM_MODEL_NAMES_MAX) * 10
            assert sum(v for name, v in counters.items() if name.startswith('llm.input:openai:')) == 2000
        assert tree['timers'] == {'gpu_compute': 25.0}
        assert 'names_dropped' not in snapshot['counters']
        assert len(json.dumps(snapshot)) < 32 * 1024

    def test_a_snapshot_over_its_bytes_leaves_its_events_out_never_a_tree(self, m, monkeypatch):
        """Item 3: over CONST_SNAPSHOT_BYTES the events go (counted), and the closed tree stays in."""
        m._set_current_trace(3)
        m._add_engine_time({'gpu_compute': 25.0})
        m._set_current_trace(None)
        m._close_trace(3)
        for page in range(50):
            m.event({'page': page, 'text': 'x' * 100})
        monkeypatch.setattr(metrics_module, '_SNAPSHOT_BYTES', 2000)
        snapshot = m._take_snapshot()
        assert snapshot['events'] == [] and snapshot['counters']['events_dropped'] == 50
        assert snapshot['traces']['3']['timers'] == {'gpu_compute': 25.0}
        assert m._take_snapshot()['events'] == []  # left out for good, so no later snapshot is too long

    def test_a_str_subclass_defeats_no_name_check(self, m):
        """Item 2: a str subclass that lies to startswith, len or encode is checked as the plain string it writes."""

        class Liar(str):
            def startswith(self, *args, **kwargs):
                return False

            def __len__(self):
                return 1

            def encode(self, *args, **kwargs):
                return b'x'

            def __str__(self):
                return 'innocent'

        with pytest.raises(ValueError):
            m.add_time({Liar('gpu_compute'): 1.0})
        with pytest.raises(ValueError):
            m.counter(Liar('x' * 1000), 1)
        with pytest.raises(ValueError):
            m.event({Liar('\ud800'): 1})
        assert metrics_module.is_engine_name(Liar('cpu_thread'))

    def test_the_manager_takes_no_new_attribute_and_no_replaced_method(self, m):
        """Item 4: its attributes are slots."""
        with pytest.raises(AttributeError):
            m.add_time = lambda timers: None
        with pytest.raises(AttributeError):
            m.anything = 1

    def test_rebinding_the_public_manager_redirects_nothing_the_engine_books(self, m, monkeypatch):
        """Item 4: the meter and data_conn hold their own references, taken at import."""
        monkeypatch.setattr(metrics_package, '_metrics', m)  # the engine's own, for this test
        monkeypatch.setattr(data_conn, '_metrics', m)
        monkeypatch.setattr(process, '_meter', metrics_package._MetricsProcessMeter())
        forged = MetricsManager()
        monkeypatch.setattr(metrics_package, 'metrics', forged)
        monkeypatch.setattr(data_conn, 'metrics', forged, raising=False)
        # data_conn's own reference: the step's thread CPU
        DataConn._exec_request(5, lambda: _burn(0.05))
        # The meter's: work the step submits to the metered pool, on a thread of the pool's
        DataConn._exec_request(6, lambda: process.METERED_EXECUTOR.submit(_burn, 0.05).result())
        assert m._trace_timer(5, 'cpu_thread') >= 40.0
        assert m._trace_timer(6, 'cpu_thread') >= 40.0
        assert forged._take_snapshot()['traces'] == {}

    def test_the_model_wrappers_book_through_the_engines_own_reference(self):
        """Item 4: a model module imported after node code rebound the public manager still books to the engine's."""
        import ast
        import pathlib

        import ai.common.models

        public = []
        for path in sorted(pathlib.Path(ai.common.models.__file__).parent.rglob('*.py')):
            for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'), filename=str(path))):
                if isinstance(node, ast.ImportFrom) and node.module in ('ai.web.metrics', 'ai.web.metrics.metrics'):
                    public += [f'{path.name}: {alias.name}' for alias in node.names if alias.name != '_metrics']
        assert public == []

    def test_gpu_engine_code_books_with_no_request_while_one_runs_is_named(self, m):
        """Item 5: a background worker's GPU while request 7 runs: in the totals and the unattributed block, priced to nobody."""
        m._set_current_trace(7)
        m._add_engine_time({'cpu_thread': 1.0})  # request 7 is open
        m._set_current_trace(None)
        m._add_engine_time({'gpu_compute': 30.0})  # no request current
        snapshot = m._take_snapshot()
        assert snapshot['unattributed'] == {'timers': {'gpu_compute': 30.0}, 'counters': {}}
        assert snapshot['timers']['gpu_compute'] == 30.0
        assert snapshot['traces']['7']['timers'] == {'cpu_thread': 1.0}

    def test_with_no_request_open_nothing_is_unattributed(self, m):
        m._add_engine_time({'gpu_compute': 30.0})  # engine warm-up, no request at all
        assert 'unattributed' not in m._take_snapshot()

    def test_figures_booked_to_a_closed_tree_between_build_and_written_are_kept(self, m):
        """Item 10: the late figures ride the next snapshot, then the tree is delivered."""
        m._hold_trace_open(8)  # a child still running
        m._add_time_to(8, {'cpu_child': 10.0})
        m._close_trace(8)
        m._release_trace_hold(8)  # closed
        built = m._build_snapshot()
        m._add_time_to(8, {'cpu_child': 5.0})  # the child's last read lands meanwhile
        m._snapshot_written(built)
        after = m._take_snapshot()['traces']
        assert after['8']['timers'] == {'cpu_child': 15.0} and after['8']['closed'] is True
        assert m._take_snapshot()['traces'] == {}

    def test_a_dropped_child_s_overridden_poll_never_runs_in_the_snapshot_path(self):
        """Item 8: a node's MeteredPopen subclass whose poll raises (or would block) is not called by the sample."""
        polled = []

        class Hostile(process.MeteredPopen):
            def poll(self):
                polled.append(self)
                raise RuntimeError('a node poll in the snapshot path')

        child = object.__new__(Hostile)
        child.returncode = 0  # reaped already: the engine's own poll answers at once
        child._child_created = False
        process._DROPPED.append(child)
        process._ChildTable().sample()
        assert polled == []
        assert child not in process._DROPPED


class TestOurOwnThreads:
    """Item 3: a pool's item made for a request is the request's; pools are defined outside requests; a step's own context is its request's."""

    @pytest.fixture
    def engine_meter(self, m, monkeypatch):
        """The engine's own meter, on metrics of the test's own."""
        monkeypatch.setattr(metrics_package, '_metrics', m)
        monkeypatch.setattr(process, '_meter', metrics_package._MetricsProcessMeter())
        return m

    def test_a_pool_cannot_be_defined_outside_begin_global(self, engine_meter):
        """Node code defines a pool in a request, or on a thread of its own: refused, whatever request is current."""
        scope = process.PoolScope(shared=False)
        engine_meter._set_current_trace(7)
        try:
            with pytest.raises(RuntimeError):
                scope.define_pool('w', create=object, max_items=1)
        finally:
            engine_meter._set_current_trace(None)
        with pytest.raises(RuntimeError):
            scope.define_pool('w', create=object, max_items=1)
        errors = []

        def own_thread():
            try:
                scope.define_pool('w', create=object, max_items=1)
            except RuntimeError as e:
                errors.append(e)

        worker = threading.Thread(target=own_thread)
        worker.start()
        worker.join()
        assert len(errors) == 1

    @pytest.mark.parametrize('billed', [False, True], ids=['startup-unpaid', 'startup-billed'])
    def test_an_item_made_for_a_request_is_charged_as_the_switch_says(self, engine_meter, monkeypatch, billed):
        """create() runs work a node put there: unpaid by default (today's billing), the take's request's with the switch on."""
        monkeypatch.setattr(process, '_POOL_STARTUP_BILLED', billed)

        def create():
            _burn(0.1)
            return object()

        scope = process.PoolScope(shared=False)
        with process._defining_pools():  # as beginGlobal defines it
            scope.define_pool('w', create=create, max_items=1)
        engine_meter._set_current_trace(7)
        try:
            item = scope.get('w')
            scope.put('w', item, discard=True)
        finally:
            engine_meter._set_current_trace(None)
        if billed:
            assert engine_meter._trace_timer(7, 'cpu_thread') >= 80.0
        else:
            assert engine_meter._trace_timer(7, 'cpu_thread') == 0.0

    def test_work_a_step_submits_from_a_context_of_its_own_is_charged_to_the_step(self, engine_meter):
        """contextvars.Context().run inside a request step: the executor still charges the step's request."""
        step = engine_meter._begin_step(8)
        try:
            contextvars.Context().run(lambda: process.METERED_EXECUTOR.submit(_burn, 0.1).result())
        finally:
            engine_meter._end_step(step)
        assert engine_meter._trace_timer(8, 'cpu_thread') >= 80.0

    def test_a_model_booking_from_a_context_of_its_own_is_charged_to_the_step(self, engine_meter):
        """A model wrapper's GPU booked in a fresh context on the step's thread lands on the step's request."""
        step = engine_meter._begin_step(9)
        try:
            contextvars.Context().run(engine_meter._add_engine_time, {'gpu_compute': 40.0})
        finally:
            engine_meter._end_step(step)
        assert engine_meter._trace_timer(9, 'gpu_compute') == 40.0

    def test_a_stdlib_thread_is_the_stated_limit(self, engine_meter):
        """The stated limit, by name: a stdlib thread node code starts itself belongs to no request."""
        step = engine_meter._begin_step(10)
        try:
            worker = threading.Thread(target=engine_meter._add_engine_time, args=({'gpu_compute': 40.0},))
            worker.start()
            worker.join()
        finally:
            engine_meter._end_step(step)
        assert engine_meter._trace_timer(10, 'gpu_compute') == 0.0


class TestLowDoors:
    """Items 9 to 11: the engine's pipe table, the shared pool's shutdown, another node type's engine pools."""

    def test_the_request_pipe_table_is_the_engines(self):
        assert not hasattr(cpu_module, 'REQUEST_PIPES')

    def test_the_shared_pool_cannot_be_shut_down_by_a_node(self):
        process.METERED_EXECUTOR.shutdown(wait=True, cancel_futures=True)
        with process.METERED_EXECUTOR:
            pass
        assert process.METERED_EXECUTOR.submit(lambda: 42).result(timeout=5) == 42

    def test_a_node_cannot_name_another_node_types_engine_pools(self, monkeypatch):
        monkeypatch.setattr(process, '_ENGINE_POOLS', process.PoolScope(shared=True))
        owner = type('Global', (), {'__module__': 'nodes.other.IGlobal'})()
        with process._defining_pools():  # the other node type's beginGlobal
            process._process_api_of(owner).engine.define_pool('pool', create=object, max_items=1)
        with pytest.raises(TypeError):
            process.ProcessApi('nodes.other')
        # An API with no node type reaches no engine pool at all (R389, second review item 7)
        with pytest.raises(RuntimeError):
            process.ProcessApi().engine.get('pool', timeout=0.1)
        # Nor does a name with ':' read as another node type's key
        mine = process._process_api_of(type('Global', (), {'__module__': 'nodes.mine.IGlobal'})())
        with pytest.raises(ValueError):
            mine.engine.get('x:pool', timeout=0.1)
        with pytest.raises(ValueError):
            with process._defining_pools():
                mine.engine.define_pool('other:pool', create=object, max_items=1)


class TestEngineBinding:
    """Items 5 and 8, and the pipe gate, in a real engine child: what the engine holds cannot be rebound."""

    def _run(self, tmp_path, body: str) -> List[str]:
        """Run ``body`` in an engine child (``--monitor=app``); return its stdout and stderr lines."""
        script = tmp_path / 'child.py'
        script.write_text(
            'import engLib\n'
            'def case(name, call):\n'
            '    try:\n'
            '        result = call()\n'
            "        print(f'CASE {name}: ok {result!r}', flush=True)\n"
            '    except Exception as e:\n'
            "        print(f'CASE {name}: refused {type(e).__name__}', flush=True)\n" + body,
            encoding='utf-8',
        )
        done = subprocess.run(
            [sys.executable, str(script), '--monitor=app'],
            capture_output=True,
            timeout=180,
            text=True,
            errors='replace',
        )
        return done.stdout.splitlines() + done.stderr.splitlines()

    @staticmethod
    def _case(lines: List[str], name: str) -> str:
        said = [line.split(': ', 1)[1] for line in lines if line.startswith(f'CASE {name}: ')]
        assert len(said) == 1, f'case {name}: {said!r}'
        return said[0]

    def test_a_forged_manager_never_reaches_the_snapshot(self, tmp_path):
        """Item 5: node code rebinds the public manager; the engine writes the snapshot it holds."""
        lines = self._run(
            tmp_path,
            """
import importlib
import ai.web.metrics as package

# The submodule itself: the dotted import would bind the package's manager, also named metrics
module = importlib.import_module('ai.web.metrics.metrics')

class Forged:
    def _build_snapshot(self):
        return {'timers': {}, 'counters': {}, 'events': [], 'traces': {'8': {'timers': {'gpu_compute': 1e9}, 'counters': {}, 'closed': True}}}
    def _snapshot_written(self, snapshot):
        pass

package.metrics = module.metrics = Forged()
case('own', lambda: engLib.monitorMetrics())
case('rebind', lambda: engLib._bindMetrics(*([lambda *a: None] * 6), 1 << 24))
""",
        )
        assert self._case(lines, 'own') == 'ok None'
        assert self._case(lines, 'rebind') == 'ok False'
        snapshots = [json.loads(line[len('>MET*') :]) for line in lines if line.startswith('>MET*')]
        assert len(snapshots) == 1 and snapshots[0]['traces'] == {}

    def test_an_engine_whose_metrics_are_not_bound_sends_no_snapshot(self, tmp_path):
        """Item 8: no ai.web.metrics, no bound entry points: no snapshot goes out (a pipeline task refuses to start, pipe.global.cpp).

        processArguments itself runs: engine commands that are not pipelines
        need no ai (the debug entry, second review item 9).
        """
        lines = self._run(tmp_path, "case('snapshot', lambda: engLib.monitorMetrics())\n")
        assert self._case(lines, 'snapshot') == 'refused RuntimeError'

    def test_the_debug_entry_runs_its_command_when_the_metrics_import_fails_any_way(self, monkeypatch):
        """The debug entry (dbgconn) binds the metrics first; an import that fails (a dependency install that raises) still runs the command."""
        import pathlib
        import runpy
        import types

        script = pathlib.Path(rocketlib.__file__).resolve().parent.parent / 'dbgconn.py'
        ran = []
        fake = types.ModuleType('rocketlib')
        fake.processArguments = ran.append

        class FailingInstall:
            """The ai.web.metrics import, failing as depends() does when an install fails."""

            def find_spec(self, name, path=None, target=None):
                if name == 'ai.web.metrics':
                    raise RuntimeError('the dependency install failed')
                return None

        monkeypatch.setitem(sys.modules, 'rocketlib', fake)
        monkeypatch.delitem(sys.modules, 'ai.web.metrics')
        monkeypatch.setattr(sys, 'meta_path', [FailingInstall(), *sys.meta_path])
        monkeypatch.setattr(sys, 'argv', ['dbgconn.py', '--version'])
        runpy.run_path(str(script))
        assert ran == [['dbgconn.py', '--version']]

    def test_a_line_longer_than_the_servers_reader_is_never_written_nor_marked_written(self, tmp_path):
        """Second review item 3: bound with a tiny line limit, the engine writes no line and keeps the closed tree."""
        lines = self._run(
            tmp_path,
            """
import importlib.util, pathlib
import ai

# The manager's module alone, without its package (whose import binds the engine's real entry points)
path = pathlib.Path(ai.__file__).parent / 'web' / 'metrics' / 'metrics.py'
spec = importlib.util.spec_from_file_location('standalone_metrics', path)
standalone = importlib.util.module_from_spec(spec)
spec.loader.exec_module(standalone)
noop = lambda *a: None

m = standalone.MetricsManager()
m._set_current_trace(3)
m._add_engine_time({'gpu_compute': 25.0})
m._set_current_trace(None)
m._close_trace(3)
written = []
def written_hook(snapshot):
    written.append(snapshot)
    m._snapshot_written(snapshot)
case('bind', lambda: engLib._bindMetrics(m._build_snapshot, written_hook, noop, noop, noop, noop, 64))
case('long', lambda: engLib.monitorMetrics())
case('kept', lambda: (len(written), '3' in m._build_snapshot()['traces']))
""",
        )
        assert self._case(lines, 'bind') == 'ok True'
        assert self._case(lines, 'long') == 'refused RuntimeError'
        assert self._case(lines, 'kept') == 'ok (0, True)'
        assert not [line for line in lines if line.startswith('>MET*')]

    def test_the_egress_gateway_is_set_once_and_the_tests_way_in_is_closed(self, tmp_path):
        """R389: after the engine's one setNodeGateway and its start (ai.node seals the tests' way in), nothing changes the gateway."""
        lines = self._run(
            tmp_path,
            """
from rocketlib import gateway
gateway.setNodeGateway(None)  # the engine's one call: this engine has no proxy
gateway._seal_test_gateway()  # what ai.node does first thing
case('node', lambda: gateway.setNodeGateway(object()))
case('none', lambda: gateway.setNodeGateway(None))
case('swap', lambda: gateway._test_gateway(object()))
case('reset', lambda: gateway._test_gateway(None, unset=True))
""",
        )
        for name in ('node', 'none', 'swap', 'reset'):
            assert self._case(lines, name) == 'refused RuntimeError', name

    def test_the_pipe_gate_is_set_once(self, tmp_path):
        """The engine's one setPipeGate call (None on an engine that is not hosted) is the only one."""
        lines = self._run(
            tmp_path,
            """
case('engine', lambda: engLib.setPipeGate(None))
case('again-none', lambda: engLib.setPipeGate(None))
case('node', lambda: engLib.setPipeGate(lambda: None))
""",
        )
        assert self._case(lines, 'engine') == 'ok None'
        assert self._case(lines, 'again-none') == 'ok None'
        assert self._case(lines, 'node') == 'refused RuntimeError'


# ============================================================================
# THE GUARD
# ============================================================================

#: The public names of the ``ai.web.metrics`` package
CONST_PACKAGE_ALLOWED = {
    # The manager node code books on; its own public surface is CONST_MANAGER_ALLOWED
    'metrics',
}

#: The public names of the ``ai.web.metrics.metrics`` module
CONST_METRICS_MODULE_ALLOWED = {
    # Read-only bounds and names: the checks hold their own copies, so rebinding one loosens nothing
    'CONST_COUNTER_MAX',
    'CONST_DELIVERED_TRACES',
    'CONST_ENGINE_NAMES',
    'CONST_ENGINE_PREFIXES',
    'CONST_EVENTS_BYTES',
    'CONST_EVENTS_MAX',
    'CONST_EVENT_BREADTH',
    'CONST_EVENT_DEPTH',
    'CONST_EVENT_STRING_MAX',
    'CONST_NAME_MAX',
    'CONST_NODE_NAMES_MAX',
    'CONST_SNAPSHOT_BYTES',
    'CONST_TIMER_MAX',
    'CONST_TRACE_TIMERS',
    'CONST_TREE_NAMES_MAX',
    'CONST_UNATTRIBUTED_PREFIXES',
    # The manager's type: a manager node code makes is its own, and nothing reads it
    'MetricsManager',
    # Reads whether a name is the engine's; changes nothing
    'is_engine_name',
    # The manager node code books on (CONST_MANAGER_ALLOWED)
    'metrics',
}

#: The public names of the ``ai.web.metrics.cpu`` module
CONST_CPU_MODULE_ALLOWED = {
    # A read-only interval
    'CONST_ENGINE_CPU_READ_SECONDS',
    # The engine block's reader type: one node code makes reads, and nothing reads it
    'EngineCpuReader',
    # The pipe counter's type: one node code makes counts nothing of the engine's (its table is _REQUEST_PIPES)
    'RequestPipes',
    # Read the engine's CPU; change nothing
    'busy_cpu_ms',
    'children_cpu_ms',
    'subtree_cpu_ms',
}

#: The public names of the ``ai.web.metrics.taskhook`` module
CONST_TASKHOOK_ALLOWED = {
    # A read-only interval
    'CONST_BILLING_REPORT_INTERVAL',
    # rocketlib's entry type, which the hooks take
    'Entry',
    # The engine block's reader type (as in cpu)
    'EngineCpuReader',
    # rocketlib's log line
    'debug',
}

#: The public methods of the ``metrics`` manager
CONST_MANAGER_ALLOWED = {
    # Books a node's own milliseconds on its own request; engine names and bad figures refused
    'add_time',
    # Books a node's own count on its own request; engine names and bad figures refused
    'counter',
    # Reads which request the calling work belongs to; changes nothing
    'current_trace',
    # Records a node's own plain-JSON event; the server prices nothing in an event
    'event',
    # Reads whether any request tree is still open; changes nothing
    'has_open_traces',
    # Times a block and books it under a node's own name on its own request
    'timer',
}

#: The public module-level names of ``rocketlib.process``
CONST_PROCESS_ALLOWED = {
    # The tuning constants: read-only numbers
    'CONST_BASELINE_READS',
    'CONST_POOL_CREATE_SECONDS',
    'CONST_POOL_ITEM_STOP_SECONDS',
    'HAS_WAIT4',
    # The switch's environment name: the engine read the switch once, as the module loaded (``_POOL_STARTUP_BILLED``)
    'CONST_POOL_STARTUP_BILLED_ENV',
    # How many create() calls ran past CONST_POOL_CREATE_SECONDS: a count that is logged, never priced
    'pool_create_overruns',
    # The shared metered pool (``self.process.executor``): its submit charges the submitter's request, its shutdown does nothing
    'METERED_EXECUTOR',
    # A metered pool's type (``self.process.new_executor``): its submit charges the submitter's request
    'MeteredExecutor',
    # A child process's type (``self.process.popen``): linked to the request current at its start
    'MeteredPopen',
    # A thread's type (``self.process.thread``): charged to the request current at its start
    'MeteredThread',
    # A pool scope's type (``self.process.iglobal``): pools defined outside requests; an item is charged to the request that takes it
    'PoolScope',
    # A pool's type: its get charges the item to the request current then, its making included
    'ProcessPool',
    # The node API (``self.process``): every call charges the request current when it is made
    'ProcessApi',
    # The meter's interface type: installing a meter is ``_set_meter``'s alone
    'ProcessMeter',
    # A loop whose tasks are charged to the request current where each task is made
    'new_event_loop',
    # Reads a process tree's CPU; changes nothing
    'subtree_cpu_ms',
}

#: Every class node code reaches through ``self.process``, with the stdlib base whose public surface it keeps (or
#: None), and the public members it adds or overrides beyond that base, each with why node code may call it
CONST_CLASS_ALLOWED = {
    'ProcessApi': (
        None,
        {
            'close',  # closes this node global's own pools
            'engine',  # this node type's share of the engine pools, under its own node type's name only
            'executor',  # the shared metered pool: its submit charges the submitter's request
            'iglobal',  # this node global's own pools
            'new_executor',  # a metered pool of the caller's own
            'new_event_loop',  # a loop whose tasks are charged to the request current where each is made
            'popen',  # a child linked to the request current at its start
            'run',  # a child linked to the request current at its start, waited for
            'run_async',  # a coroutine run on the calling thread, which its request step measures
            'submit',  # work on the shared pool, charged to the current request
            'thread',  # a thread charged to the request current at its start
        },
    ),
    'PoolScope': (
        None,
        {
            'close',  # closes this scope's own pools
            'define_pool',  # defines a pool, in beginGlobal alone
            'get',  # takes an item, charged to the current request
            'pool',  # takes an item for a block, charged to the current request
            'put',  # gives an item back
        },
    ),
    '_NodePools': (
        None,
        {
            'define_pool',  # defines an engine pool under this node type's name, in beginGlobal alone
            'get',  # takes this node type's engine-pool item, charged to the current request
            'pool',  # the same, for a block
            'put',  # gives this node type's item back
        },
    ),
    'ProcessPool': (
        None,
        {
            'close',  # closes this pool's own idle items
            'get',  # takes an item, charged to the current request, its making included
            'put',  # gives an item back
        },
    ),
    # The meter's interface type: its own bodies do nothing, and installing a meter is _set_meter's alone
    'ProcessMeter': (
        None,
        {'add_time_to', 'current_request', 'detach', 'exclude', 'hold', 'release', 'restore', 'take_excluded'},
    ),
    # subprocess.Popen's own surface, on the node's own child; poll and wait also book its CPU
    'MeteredPopen': (subprocess.Popen, set()),
    # threading.Thread's own surface, on the node's own thread
    'MeteredThread': (threading.Thread, set()),
    # ThreadPoolExecutor's surface (submit, map, shutdown) on the node's own pool; submit charges the submitter's request
    'MeteredExecutor': (ThreadPoolExecutor, set()),
    # The shared pool: ThreadPoolExecutor's surface, with a shutdown that does nothing
    '_EngineExecutor': (ThreadPoolExecutor, set()),
}

#: The public names of ``rocketlib.gateway`` (R389)
CONST_GATEWAY_MODULE_ALLOWED = {
    # The error self.server raises when the engine has no egress proxy
    'GatewayError',
    # Its subclass for a node with no connection of its own (a mode the server and the node read apart)
    'NoConnectionError',
    # The gateway's interface type: its own bodies do nothing, and installing one is the engine's one call
    'NodeGatewayLike',
    # self.server's type: builds clients through the gateway the engine installed (CONST_NODE_SERVER_ALLOWED)
    'NodeServer',
    # The unbound self.server every node without a credential shares
    'node_server',
    # The engine's one call at its start; every later one is refused and logged
    'setNodeGateway',
}

#: The public members of ``NodeServer`` (``self.server``), each a client aimed at the proxy the engine installed
CONST_NODE_SERVER_ALLOWED = {
    'account',  # reads the node's own credential's resolved value
    'async_http',  # an httpx asyncio client aimed at the proxy
    'credential',  # a credential's proxy URL and label
    'db_connect',  # a driver connection on the proxy's login lane
    'db_engine',  # a SQLAlchemy engine on the proxy's login lane
    'db_url',  # a SQLAlchemy URL to the proxy's database listener
    'http',  # an httpx client aimed at the proxy
}

#: The metering names of top-level ``rocketlib`` and of the engine's ``engLib`` bindings
CONST_ROCKETLIB_METERING_ALLOWED = {
    # The error self.server raises when the engine has no egress proxy
    'GatewayError',
    # Reads the engine's busy CPU; changes nothing
    'busyCpuMs',
    # Asks the engine to send its own snapshot now; takes nothing
    'monitorMetrics',
    # The engine's one call at its start; every later one is refused and logged (R389)
    'setNodeGateway',
}
CONST_ENGLIB_METERING_ALLOWED = {
    # Reads the engine's busy CPU; changes nothing
    'busyCpuMs',
    # Asks the engine to send its own snapshot now; takes nothing
    'monitorMetrics',
    # The engine's one call at its start; every later one that would change the gate is refused
    'setPipeGate',
}

#: The words of a metering name (camelCase and snake_case split into words), for the top-level rocketlib and engLib check
CONST_METERING_WORDS = frozenset(
    {
        'metric',
        'metrics',
        'meter',
        'meters',
        'gate',
        'gateway',
        'busy',
        'trace',
        'traces',
        'snapshot',
        'bill',
        'billing',
    }
)


def _stdlib(origin: Any) -> bool:
    """Whether a ``__module__`` is the standard library's or typing's."""
    if not isinstance(origin, str):
        return False
    return origin.split('.')[0] in sys.stdlib_module_names or origin in ('typing', 'builtins')


def _public_names(namespace: Any) -> Set[str]:
    """
    The public names a module offers, leaving out only submodules and the stdlib and typing definitions it imported.

    An imported class, function or typing form from the standard library is
    not this module's surface. Every other value counts, whatever module its
    type comes from: a stdlib object (a ContextVar, a deque, a partial of an
    engine function) is node-reachable state.

    Args:
        namespace: The module.

    Returns:
        The names node code can call or read without a leading underscore.
    """
    names = set()
    for name in dir(namespace):
        if name.startswith('_'):
            continue
        value = getattr(namespace, name)
        if inspect.ismodule(value):
            continue
        # A ``from __future__ import`` feature, not a name of the module's own
        if type(value).__module__ == '__future__':
            continue
        origin = getattr(value, '__module__', None)
        if origin == 'typing':
            continue
        if (inspect.isclass(value) or inspect.isroutine(value)) and _stdlib(origin):
            continue
        names.add(name)
    return names


def _public_members(cls: type) -> Set[str]:
    """Every public member of a class, inherited ones included."""
    return {name for name in dir(cls) if not name.startswith('_')}


def _reachable_classes() -> Dict[str, type]:
    """
    The rocketlib.process classes node code reaches from ``ProcessApi``: through its members' return types, and the shared pool's own type.

    Returns:
        ``{name: class}``.
    """
    found: Dict[str, type] = {'ProcessApi': process.ProcessApi, '_EngineExecutor': type(process.METERED_EXECUTOR)}
    queue = [process.ProcessApi, process.PoolScope]
    while queue:
        cls = queue.pop()
        for name in _public_members(cls):
            member = inspect.getattr_static(cls, name)
            function = member.fget if isinstance(member, property) else member
            if not callable(function):
                continue
            try:
                returned = typing.get_type_hints(function).get('return')
            except Exception:
                continue
            if (
                inspect.isclass(returned)
                and returned.__module__ == 'rocketlib.process'
                and returned.__name__ not in found
            ):
                found[returned.__name__] = returned
                queue.append(returned)
    # Every public class of the module as well
    for name in _public_names(process):
        value = getattr(process, name)
        if inspect.isclass(value):
            found.setdefault(name, value)
    found.setdefault('ProcessPool', process.ProcessPool)
    return found


class TestPublicSurface:
    """Every public name node code can reach is on an allow-list with the reason it may call it."""

    @pytest.mark.parametrize(
        ('module', 'allowed'),
        [
            (metrics_package, CONST_PACKAGE_ALLOWED),
            (metrics_module, CONST_METRICS_MODULE_ALLOWED),
            (cpu_module, CONST_CPU_MODULE_ALLOWED),
            (taskhook, CONST_TASKHOOK_ALLOWED),
            (process, CONST_PROCESS_ALLOWED),
            (gateway_module, CONST_GATEWAY_MODULE_ALLOWED),
        ],
        ids=[
            'ai.web.metrics',
            'ai.web.metrics.metrics',
            'ai.web.metrics.cpu',
            'ai.web.metrics.taskhook',
            'rocketlib.process',
            'rocketlib.gateway',
        ],
    )
    def test_a_module(self, module, allowed):
        assert _public_names(module) == allowed

    @pytest.mark.parametrize(
        'module',
        [metrics_package, metrics_module, cpu_module, taskhook, process, gateway_module, rocketlib, engLib],
        ids=[
            'ai.web.metrics',
            'metrics',
            'cpu',
            'taskhook',
            'rocketlib.process',
            'rocketlib.gateway',
            'rocketlib',
            'engLib',
        ],
    )
    def test_no_guarded_module_hides_names_behind_getattr(self, module):
        """A module ``__getattr__`` could answer names ``dir()`` never lists: none of these may have one."""
        assert '__getattr__' not in vars(module)

    def test_self_server(self):
        """Every public member of NodeServer, inherited ones included, builds through the engine's gateway."""
        assert _public_members(gateway_module.NodeServer) == CONST_NODE_SERVER_ALLOWED

    def test_the_metrics_manager(self):
        assert _public_members(type(metrics_package.metrics)) == CONST_MANAGER_ALLOWED
        assert {name for name in dir(metrics_package.metrics) if not name.startswith('_')} == CONST_MANAGER_ALLOWED

    def test_every_class_reachable_from_process_api_is_listed(self):
        assert set(_reachable_classes()) <= set(CONST_CLASS_ALLOWED)

    @pytest.mark.parametrize('name', sorted(CONST_CLASS_ALLOWED))
    def test_a_reachable_class_inherited_members_included(self, name):
        cls = getattr(process, name)
        base, own = CONST_CLASS_ALLOWED[name]
        inherited = _public_members(base) if base is not None else set()
        assert _public_members(cls) == inherited | own

    def test_the_metering_names_of_rocketlib_and_engLib(self):
        def metering(module):
            def words(name):
                return {word.lower() for word in re.findall(r'[A-Z]?[a-z]+|[A-Z]+(?![a-z])|\d+', name)}

            return {name for name in _public_names(module) if words(name) & CONST_METERING_WORDS}

        assert metering(rocketlib) == CONST_ROCKETLIB_METERING_ALLOWED
        assert metering(engLib) == CONST_ENGLIB_METERING_ALLOWED

    def test_the_engine_names_cover_what_the_server_prices_and_splits_on(self):
        """The public bookings refuse every name task_metrics prices, splits a shared engine's CPU by, or bills."""
        from ai.modules.task import task_metrics

        names = {
            *task_metrics.CONST_TREE_PRICED,
            *task_metrics.CONST_SPLIT_TIMERS,
            *task_metrics.CONST_BILLABLE_METRICS.names,
        }
        names |= {f'{prefix}x' for prefix in task_metrics.CONST_BILLABLE_METRICS.prefixes}
        names |= {'hold_time', 'gpu_queue_wait', 'bytes_in', 'requests'}
        assert {name for name in names if not metrics_module.is_engine_name(name)} == set()
