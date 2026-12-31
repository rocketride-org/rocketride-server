"""
Unit tests for ai.modules.task.task_metrics.TaskMetrics.

TaskMetrics samples CPU / memory usage of a process tree at a regular
interval and aggregates the data into a Pydantic TASK_STATUS object plus
internal billing accumulators. The class is mostly pure arithmetic on top
of psutil; tests mock that external surface. It reads no GPU: the
status fields for GPU memory and utilization are deprecated and never set.

Test strategy:

- ``psutil`` is replaced with a ``MagicMock`` for the whole module via
  monkeypatch. Construction is then safe and ``Process(pid)`` returns a
  controllable mock with ``.cpu_percent`` / ``.memory_info`` / ``.children``
  attributes set per test.
- ``TASK_STATUS`` is faked with a ``SimpleNamespace`` carrying nested
  ``metrics`` and ``tokens`` namespaces — the only attributes TaskMetrics
  actually reads or writes.
- The background ``asyncio`` monitor loop is exercised via
  ``start_monitoring`` / ``stop_monitoring`` in a single asyncio test so
  background-task teardown is deterministic.
"""

from __future__ import annotations

import asyncio
import json
import math
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

# Imported here, while ai.account is the real package: the autouse fixture
# below replaces it with a mock, and the sink reads this type at write time
from ai.account.base import UsageRefusedError
from ai.modules.task import task_metrics


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def make_status():
    """Build a TASK_STATUS-shaped namespace with metrics + tokens sub-objects."""
    return SimpleNamespace(
        metrics=SimpleNamespace(
            cpu_percent=0.0,
            cpu_memory_mb=0.0,
            gpu_memory_mb=0.0,
            gpu_percent=None,
            peak_cpu_percent=0.0,
            peak_cpu_memory_mb=0.0,
            peak_gpu_memory_mb=0.0,
            avg_cpu_percent=0.0,
            avg_cpu_memory_mb=0.0,
            avg_gpu_memory_mb=0.0,
        ),
        tokens=SimpleNamespace(
            cpu_utilization=0.0,
            cpu_memory=0.0,
            gpu_memory=0.0,
            gpu_inference=0.0,
            custom={},
            total=0.0,
        ),
    )


class _NoSuchProcess(Exception):
    """Stand-in for psutil.NoSuchProcess used in exception-path tests."""


class _AccessDenied(Exception):
    """Stand-in for psutil.AccessDenied used in exception-path tests."""


@pytest.fixture
def fake_psutil(monkeypatch):
    """
    Replace ai.modules.task.task_metrics.psutil with a controllable MagicMock.

    Tests configure the returned ``fake.Process`` to yield a per-test process
    object via ``fake.Process.return_value = <mock>``. ``NoSuchProcess`` and
    ``AccessDenied`` exception classes are wired so the source code's
    ``except (psutil.NoSuchProcess, psutil.AccessDenied)`` blocks behave
    correctly under tests that raise them.

    Args:
        monkeypatch: pytest's monkeypatch fixture.

    Returns:
        MagicMock: the patched psutil module replacement.
    """
    fake = MagicMock()
    fake.NoSuchProcess = _NoSuchProcess
    fake.AccessDenied = _AccessDenied
    fake.cpu_count = MagicMock(return_value=4)
    monkeypatch.setattr(task_metrics, 'psutil', fake)
    return fake


# Default billing rates matching the DB seed defaults (all time units in ms).
_TEST_BILLING_RATES = {
    'cpu_compute': 0.001,  # tokens per ms
    'cpu_memory': 0.05,  # tokens per GB-sec
    'gpu_compute': 0.005,  # tokens per ms
    'gpu_memory': 2.0,  # tokens per GB-sec
    'gpu_preprocess': 0.0,
    'gpu_postprocess': 0.0,
    'gpu_queue_wait': 0.0,
    'gpu_inference_count': 0.0,
    'hold_time': 0.001,  # tokens per ms (the pipe hold, plan 8.1)
    'bytes_in': 0.0,
}


@pytest.fixture(autouse=True)
def mock_billing_rates(monkeypatch):
    """Mock account.get_billing_rates() so _update_tokens() uses test rates."""
    mock_account = MagicMock()
    mock_account.get_billing_rates.return_value = _TEST_BILLING_RATES
    monkeypatch.setitem(sys.modules, 'ai.account', MagicMock(account=mock_account))


def _make_metrics(fake_psutil, pid=1234, sample_interval=1.0, callback=None):
    """
    Build a TaskMetrics with mocked psutil and a fresh TASK_STATUS namespace.

    Args:
        fake_psutil: the fake_psutil fixture's MagicMock (so the constructor
            does not touch the real psutil module).
        pid: the integer pid argument passed through to TaskMetrics.
        sample_interval: pass-through to TaskMetrics.
        callback: optional update callback.

    Returns:
        tuple[TaskMetrics, SimpleNamespace]: the constructed instance and the
        backing status namespace (so tests can read updated fields).
    """
    status = make_status()
    tm = task_metrics.TaskMetrics(
        pid=pid,
        task_status=status,
        sample_interval=sample_interval,
        on_update_callback=callback,
    )
    return tm, status


# ---------------------------------------------------------------------------
# __init__ — happy path
# ---------------------------------------------------------------------------


def test_init_defaults_use_sample_interval_constant(fake_psutil):
    """When ``sample_interval=None``, the constant default is used."""
    status = make_status()
    tm = task_metrics.TaskMetrics(pid=1, task_status=status, sample_interval=None)
    assert tm.sample_interval == task_metrics.CONST_METRICS_SAMPLE_INTERVAL


# ---------------------------------------------------------------------------
# _sample_cpu_memory
# ---------------------------------------------------------------------------


def _child(pid, cpu_totals, rss_mb, created=0.0):
    """
    A mocked child process whose running CPU total steps through ``cpu_totals``.

    Args:
        pid: The child's pid.
        cpu_totals: Successive ``(user, system)`` seconds, one per sample.
        rss_mb: Resident memory in MB.
        created: The child's start time (epoch seconds).

    Returns:
        MagicMock: the child, as ``Process.children()`` would return it.
    """
    child = MagicMock(name=f'child_{pid}')
    child.pid = pid
    child.cpu_times.side_effect = [
        SimpleNamespace(user=user, system=system, children_user=0.0, children_system=0.0) for user, system in cpu_totals
    ]
    child.create_time.return_value = created
    child.memory_info.return_value = SimpleNamespace(rss=rss_mb * 1024 * 1024)
    return child


def _clock(monkeypatch, *moments):
    """Make ``time.time()`` in task_metrics return ``moments`` in turn."""
    ticks = iter(moments)
    monkeypatch.setattr(task_metrics.time, 'time', lambda: next(ticks))


def _root_cpu(proc, *totals):
    """Make the main process's ``cpu_times()`` step through ``(user, system)`` seconds, one per sample."""
    proc.cpu_times.side_effect = [SimpleNamespace(user=user, system=system) for user, system in totals]


def test_sample_cpu_memory_measures_the_whole_tree_for_billing(monkeypatch, fake_psutil):
    """The main process's CPU delta plus its children's is what billing takes; the dashboard shows the tree too.

    Converted: billing used to take the main process's percentage alone
    (``_cpu_percent_raw``); it now takes the server's own cumulative reading
    of the whole tree (``_sample_cpu_ms``).
    """
    proc = MagicMock(name='proc')
    proc.cpu_percent.return_value = 80.0
    proc.memory_info.return_value = SimpleNamespace(rss=100 * 1024 * 1024)  # 100 MB
    _root_cpu(proc, (10.0, 1.0), (11.0, 1.2))  # +1.2 s between samples
    child_a = _child(11, [(1.0, 0.0), (1.5, 0.1)], rss_mb=50)  # +0.6 s between samples
    child_b = _child(12, [(2.0, 0.0), (2.2, 0.0)], rss_mb=10)  # +0.2 s between samples
    proc.children.return_value = [child_a, child_b]
    fake_psutil.Process.return_value = proc

    tm, status = _make_metrics(fake_psutil)
    _clock(monkeypatch, 100.0, 102.0)  # after construction, which reads the clock too

    # First sample: every total is the baseline, nothing new yet
    tm._sample_cpu_memory()
    assert status.metrics.cpu_percent == pytest.approx(20.0)  # 80 / 4 cpus
    assert tm._sample_cpu_ms == 0.0
    assert status.metrics.cpu_memory_mb == pytest.approx(160.0)  # 100 + 50 + 10

    # Second sample, 2 s later: 0.8 s of child CPU = 40% on the dashboard; 1.2 + 0.8 s billed
    tm._sample_cpu_memory()
    assert status.metrics.cpu_percent == pytest.approx(30.0)  # (80 + 40) / 4 cpus
    assert tm._sample_cpu_ms == pytest.approx(2000.0)


def test_a_grandchild_reaped_by_its_parent_is_billed_once(monkeypatch, fake_psutil):
    """A grandchild is measured live; when its parent reaps it, the parent's children_* total is never billed again.

    ``sh -c 'ffmpeg …'``: ffmpeg's 3 s are billed while it runs, by its own
    deltas. Once it exits, sh's ``children_user`` jumps by ffmpeg's whole
    lifetime, which must add nothing.
    """
    proc = MagicMock(name='proc')
    proc.cpu_percent.return_value = 0.0
    proc.memory_info.return_value = SimpleNamespace(rss=0)
    _root_cpu(proc, (1.0, 0.0), (1.0, 0.0), (1.0, 0.0))
    sh = MagicMock(name='sh')
    sh.pid = 31
    sh.create_time.return_value = 50.0
    sh.memory_info.return_value = SimpleNamespace(rss=0)
    sh.cpu_times.side_effect = [
        SimpleNamespace(user=0.1, system=0.0, children_user=0.0, children_system=0.0),
        SimpleNamespace(user=0.1, system=0.0, children_user=0.0, children_system=0.0),
        # ffmpeg has exited and sh reaped it: its whole 3 s land in sh's children_*
        SimpleNamespace(user=0.1, system=0.0, children_user=3.0, children_system=0.0),
    ]
    ffmpeg = _child(32, [(0.0, 0.0), (3.0, 0.0)], rss_mb=0, created=50.0)
    proc.children.side_effect = [[sh, ffmpeg], [sh, ffmpeg], [sh]]
    fake_psutil.Process.return_value = proc

    tm, _status = _make_metrics(fake_psutil)
    _clock(monkeypatch, 100.0, 101.0, 102.0)
    tm._sample_cpu_memory()
    tm._sample_cpu_memory()
    assert tm._sample_cpu_ms == pytest.approx(3000.0)  # ffmpeg's 3 s, live

    tm._sample_cpu_memory()
    assert tm._sample_cpu_ms == pytest.approx(3000.0)  # sh's reap adds nothing


def test_sample_cpu_memory_counts_a_child_started_since_the_last_sample(monkeypatch, fake_psutil):
    """A child that started after the last sample counts in full; one that was only unseen counts from now on."""
    proc = MagicMock(name='proc')
    proc.cpu_percent.return_value = 0.0
    proc.memory_info.return_value = SimpleNamespace(rss=0)
    new = _child(21, [(0.4, 0.1)], rss_mb=1, created=100.5)  # started between the samples
    old = _child(22, [(9.0, 1.0)], rss_mb=1, created=50.0)  # older: its total is a baseline
    proc.children.side_effect = [[], [new, old]]
    fake_psutil.Process.return_value = proc

    tm, status = _make_metrics(fake_psutil)
    _clock(monkeypatch, 100.0, 101.0)
    tm._sample_cpu_memory()
    tm._sample_cpu_memory()

    # Only the new child's 0.5 s counts, over 1 s: 50% raw, 12.5% across 4 cpus
    assert status.metrics.cpu_percent == pytest.approx(12.5)
    assert tm._sample_cpu_ms == pytest.approx(500.0)


def test_sample_cpu_memory_counts_a_new_child_on_a_reused_pid_as_new(monkeypatch, fake_psutil):
    """A child exits and a new one takes its pid between samples: the new one's CPU is not measured against the old's."""
    proc = MagicMock(name='proc')
    proc.cpu_percent.return_value = 0.0
    proc.memory_info.return_value = SimpleNamespace(rss=0)
    old = _child(41, [(10.0, 0.0)], rss_mb=1, created=50.0)
    new = _child(41, [(0.4, 0.0)], rss_mb=1, created=100.5)  # the same pid, started between the samples
    proc.children.side_effect = [[old], [new]]
    fake_psutil.Process.return_value = proc

    tm, status = _make_metrics(fake_psutil)
    _clock(monkeypatch, 100.0, 101.0)
    tm._sample_cpu_memory()
    tm._sample_cpu_memory()

    # The new child's 0.4 s over 1 s: 40% raw, 10% across 4 cpus (not 0 against the old child's 10 s)
    assert status.metrics.cpu_percent == pytest.approx(10.0)


def test_sample_cpu_memory_skips_dead_children(monkeypatch, fake_psutil):
    """A NoSuchProcess from a child is swallowed and the rest are still summed."""
    proc = MagicMock()
    proc.cpu_percent.return_value = 10.0
    proc.memory_info.return_value = SimpleNamespace(rss=20 * 1024 * 1024)
    alive = _child(31, [(1.0, 0.0), (1.2, 0.0)], rss_mb=5)
    dead = MagicMock()
    dead.pid = 32
    dead.cpu_times.side_effect = _NoSuchProcess('gone')
    proc.children.return_value = [alive, dead]
    fake_psutil.Process.return_value = proc

    tm, status = _make_metrics(fake_psutil)
    _clock(monkeypatch, 100.0, 101.0)
    tm._sample_cpu_memory()
    tm._sample_cpu_memory()

    # The dead child contributed nothing; the parent and the live child's 0.2 s (20%) did
    assert status.metrics.cpu_percent == pytest.approx(7.5)  # (10 + 20) / 4 cpus
    assert tm._sample_cpu_ms == pytest.approx(200.0)  # the parent's total did not move
    assert status.metrics.cpu_memory_mb == pytest.approx(25.0)


def test_sample_cpu_memory_silently_handles_dead_parent(fake_psutil):
    """A NoSuchProcess on the parent leaves status fields untouched, and the sample says it read nothing."""
    proc = MagicMock()
    proc.cpu_percent.side_effect = _NoSuchProcess('gone')
    fake_psutil.Process.return_value = proc

    tm, status = _make_metrics(fake_psutil)
    # Pre-condition: both fields are zero from construction.
    assert status.metrics.cpu_percent == 0.0
    assert tm._sample_cpu_memory() is False  # must not raise
    assert status.metrics.cpu_percent == 0.0
    assert status.metrics.cpu_memory_mb == 0.0


# ---------------------------------------------------------------------------
# The GPU is not read
# ---------------------------------------------------------------------------


def test_the_gpu_is_never_read_and_its_status_fields_keep_their_defaults(monkeypatch, fake_psutil):
    """Deprecated: no NVML call at creation or on a sample; GPU memory, its peak and utilization stay 0, 0 and absent."""
    pynvml = MagicMock()
    monkeypatch.setitem(sys.modules, 'pynvml', pynvml)
    proc = MagicMock(name='proc')
    proc.cpu_percent.return_value = 40.0
    proc.memory_info.return_value = SimpleNamespace(rss=64 * 1024 * 1024)
    _root_cpu(proc, (1.0, 0.0))
    proc.children.return_value = []
    fake_psutil.Process.return_value = proc

    tm, status = _make_metrics(fake_psutil)
    tm.set_service_up(True)
    # One sample as the monitoring loop takes it: the read of the process tree, then the totals
    assert tm._sample_cpu_memory() is True
    tm._accumulate_sample(interval=1.0)

    assert pynvml.mock_calls == [], 'the GPU driver was called'
    assert (status.metrics.gpu_memory_mb, status.metrics.peak_gpu_memory_mb) == (0.0, 0.0)
    assert status.metrics.gpu_percent is None


# ---------------------------------------------------------------------------
# _accumulate_sample — arithmetic over time
# ---------------------------------------------------------------------------


def test_accumulate_sample_updates_internal_counters(fake_psutil):
    """Internal cpu_seconds, memory_mb_seconds, duration_seconds increase as expected.

    Converted: the sample's CPU is the tree's measured milliseconds, no
    longer the main process's percentage times the interval; with no
    binding open the sample is idle, so none of it is billable.
    """
    tm, status = _make_metrics(fake_psutil)
    tm.set_service_up(True)  # ungate billing accumulators
    tm._sample_cpu_ms = 4000.0  # what the tree used since the last sample
    status.metrics.cpu_memory_mb = 150.0

    tm._accumulate_sample(interval=2.0)

    assert tm._sample_count == 1
    assert tm._duration_seconds == pytest.approx(2.0)
    assert tm._cpu_seconds == pytest.approx(4.0)
    assert (tm._busy_cpu_ms, tm._idle_cpu_ms, tm._sample_cpu_ms) == (0.0, pytest.approx(4000.0), 0.0)
    # memory_mb_seconds = 150 * 2 = 300
    assert tm._memory_mb_seconds == pytest.approx(300.0)


def test_accumulate_sample_tracks_peaks(fake_psutil):
    """Peak fields move only upward across samples."""
    tm, status = _make_metrics(fake_psutil)

    # First sample
    tm._cpu_percent_raw = 100.0
    status.metrics.cpu_percent = 25.0
    status.metrics.cpu_memory_mb = 100.0
    status.metrics.gpu_memory_mb = 0.0
    tm._accumulate_sample(1.0)
    assert status.metrics.peak_cpu_percent == 25.0
    assert status.metrics.peak_cpu_memory_mb == 100.0

    # Lower second sample — peaks must not regress.
    tm._cpu_percent_raw = 50.0
    status.metrics.cpu_percent = 12.0
    status.metrics.cpu_memory_mb = 50.0
    tm._accumulate_sample(1.0)
    assert status.metrics.peak_cpu_percent == 25.0
    assert status.metrics.peak_cpu_memory_mb == 100.0

    # Higher third sample — peaks rise.
    tm._cpu_percent_raw = 400.0
    status.metrics.cpu_percent = 100.0
    status.metrics.cpu_memory_mb = 250.0
    tm._accumulate_sample(1.0)
    assert status.metrics.peak_cpu_percent == 100.0
    assert status.metrics.peak_cpu_memory_mb == 250.0


def test_accumulate_sample_keeps_totals_and_computes_no_averages(fake_psutil):
    """The status is summable: totals accumulate, avg_* stay at 0 (plan 7.5, ALB seam 3)."""
    tm, status = _make_metrics(fake_psutil)
    tm.set_service_up(True)  # ungate billing accumulators
    tm._sample_cpu_ms = 4000.0
    status.metrics.cpu_memory_mb = 100.0
    tm._accumulate_sample(2.0)
    assert tm._cpu_seconds == pytest.approx(4.0)
    assert tm._memory_mb_seconds == pytest.approx(200.0)
    assert status.metrics.avg_cpu_percent == 0
    assert status.metrics.avg_cpu_memory_mb == 0


# ---------------------------------------------------------------------------
# _update_tokens — rate math
# ---------------------------------------------------------------------------


def test_update_tokens_prices_the_server_cpu_and_the_gpu_and_no_memory(fake_psutil):
    """A private engine's tokens: the owner's billed CPU plus the window's busy CPU so far, and the GPU; memory 0.

    Converted: the CPU tokens used to come from the sampled ``_cpu_seconds``
    and memory was priced; the CPU is now the server's busy-sample CPU, and
    memory is not charged on any engine.
    """
    tm, status = _make_metrics(fake_psutil)
    tm.set_service_up(True)  # ungate billing accumulators
    # 60 s billed and 40 s of the current window: 100_000 ms * 0.001 tokens/ms = 100 tokens
    tm._owner_cpu_ms = 60000.0
    tm._busy_cpu_ms = 40000.0
    tm._cpu_seconds = 999.0  # every sample's CPU, idle ones too: not what is billed
    tm._memory_mb_seconds = 10240.0  # not charged
    # GPU memory comes from subprocess timer, not OS sampling
    # Simulate 5 GB-sec of inference VRAM (stored as GB-sec, not ms)
    tm._subprocess_timers['gpu_memory'] = 5.0

    tm._update_tokens()

    expected_gpu_mem = round(5.0 * _TEST_BILLING_RATES['gpu_memory'], 1)
    assert status.tokens.cpu_utilization == 100.0
    assert status.tokens.cpu_memory == 0.0
    assert status.tokens.gpu_memory == expected_gpu_mem
    assert status.tokens.total == round(100.0 + expected_gpu_mem, 1)


# ---------------------------------------------------------------------------
# _report_to_billing_system — delta computation + state advancement
# ---------------------------------------------------------------------------


def test_report_to_billing_system_advances_last_report_state(fake_psutil):
    """After a report, the _last_report_* tracking matches the current accumulators.

    Converted: every report brings the tokens up to what it billed, so they
    are set through what they are computed from (the owner's CPU, the GPU
    timer), not written into the status, and memory tokens are 0.
    """
    tm, status = _make_metrics(fake_psutil)
    tm._cpu_seconds = 100.0
    tm._memory_mb_seconds = 200.0
    tm._owner_cpu_ms = 10000.0  # 10 tokens
    tm._subprocess_timers['gpu_memory'] = 2.5  # 5 tokens

    asyncio.run(tm._report_to_billing_system())

    # State advanced — the next report's delta starts from these.
    assert tm._last_report_cpu_seconds == 100.0
    assert tm._last_report_memory_mb_seconds == 200.0
    assert tm._last_report_tokens_cpu == 10.0
    assert tm._last_report_tokens_memory == 0.0
    assert tm._last_report_tokens_gpu == 5.0


def test_report_to_billing_system_handles_consecutive_reports(fake_psutil):
    """Second report sees only the delta accrued since the first."""
    tm, _ = _make_metrics(fake_psutil)

    async def run():
        """Run two consecutive billing reports."""
        # First period
        tm._cpu_seconds = 100.0
        await tm._report_to_billing_system()
        assert tm._last_report_cpu_seconds == 100.0

        # Second period — accumulators grew by 50
        tm._cpu_seconds = 150.0
        await tm._report_to_billing_system()
        assert tm._last_report_cpu_seconds == 150.0

    asyncio.run(run())


# ---------------------------------------------------------------------------
# start_monitoring / stop_monitoring lifecycle
# ---------------------------------------------------------------------------


def test_start_monitoring_resets_state(fake_psutil):
    """start_monitoring zeroes the per-session tracking before the loop runs."""
    tm, status = _make_metrics(fake_psutil)
    # Poison: simulate state left over from a prior session.
    tm._last_report_cpu_seconds = 99.0
    status.tokens.cpu_utilization = 99.0
    status.tokens.total = 99.0

    # asyncio.create_task needs a running loop, so run inside an event loop.
    async def run():
        """Run start + immediate stop on a live event loop."""
        tm.start_monitoring()
        # The monitoring task is scheduled but not yet executed.
        await tm.stop_monitoring()

    asyncio.run(run())

    assert tm._last_report_cpu_seconds == 0.0
    assert status.tokens.cpu_utilization == 0.0
    assert status.tokens.total == 0.0


def test_start_monitoring_is_idempotent(fake_psutil):
    """Calling start_monitoring twice does not spawn a second task."""
    tm, _ = _make_metrics(fake_psutil)

    async def run():
        """Start twice, capture the task ref, then stop cleanly."""
        tm.start_monitoring()
        first = tm._monitoring_task
        tm.start_monitoring()
        second = tm._monitoring_task
        await tm.stop_monitoring()
        return first, second

    first, second = asyncio.run(run())
    assert first is second


def test_stop_monitoring_on_idle_is_a_noop(fake_psutil):
    """Stopping when no task was ever started does not raise."""
    tm, _ = _make_metrics(fake_psutil)

    async def run():
        """Stop without ever starting — must not raise."""
        await tm.stop_monitoring()

    asyncio.run(run())  # absence of exception is the assertion


# ---------------------------------------------------------------------------
# Request trees -> usage increments (plan 8.2, 8.3)
# ---------------------------------------------------------------------------


def _attribution(org='org-1', user='user-a', team='team-home'):
    from ai.modules.task.task_control import BillingAttribution

    return BillingAttribution(org_id=org, team_id=team, user_id=user)


def _key(
    org='org-1', user='user-a', team='team-home', rung='team', publication='team-1', version=5, resource='hold_time'
):
    """The ledger key of the default test usage, with any fact replaced."""
    return task_metrics.usage_key(org, user, team, 'acme.docBrain', rung, publication, version, resource)


def _usage(trace_id, control_key='team.team-1.acme.docBrain.chat', billing=None, team='team-1', version=5):
    return task_metrics.TraceUsage(
        control_key=control_key,
        billing=billing or _attribution(),
        address='acme.docBrain.chat',
        rung='team',
        team=team,
        version=version,
    )


def test_a_closed_trees_gpu_becomes_an_increment_of_its_paying_unit(fake_psutil, mock_billing_rates):
    """The engine's final bucket for a tree: its GPU converted at the rates, queued under the caller's row.

    Converted: the tree's hold (which has a rate row) used to be priced and
    the row counted the tree as its request; only the tree's GPU is priced
    now, and requests are counted per binding the server admitted, so the
    tree's increment counts none.
    """
    sink = task_metrics.UsageSink(post=None)
    tm, _ = _make_metrics(fake_psutil)
    tm._attribute = lambda trace_id: _usage(trace_id)
    tm.usage_sink = sink
    tm.end_tree(7)  # the server ended its binding (R327)
    tm.merge_subprocess_metrics(
        {
            'timers': {'hold_time': 500.0, 'gpu_compute': 100.0},
            'counters': {'bytes_in': 10},
            'traces': {
                '7': {
                    'timers': {'hold_time': 500.0, 'gpu_compute': 100.0},
                    'counters': {'bytes_in': 10},
                    'closed': True,
                }
            },
        }
    )
    key = _key(resource='tokens')
    assert list(sink.pending) == [key]
    pending = sink.pending[key]
    assert pending['amount'] == 0.5 and pending['request_count'] == 0  # 100 ms x 0.005; the hold bills nothing
    assert pending['row']['org_id'] == 'org-1' and pending['row']['team_id'] == 'team-home'
    context = pending['row']['context']
    assert (context['rung'], context['team'], context['version']) == ('team', 'team-1', 5) and 7 not in tm.traces


def test_two_publications_used_by_one_caller_are_two_rows(fake_psutil, mock_billing_rates):
    """The publication that answered is in the key: Staging and Production never share a row (plan 8.2)."""
    sink = task_metrics.UsageSink(post=None)
    sink.post(_usage(1, team='staging', version=5), {'hold_time': 0.5}, requests=1)
    sink.post(_usage(2, team='production', version=4), {'hold_time': 0.25}, requests=1)
    sink.post(_usage(3, team='production', version=4), {'hold_time': 0.25}, requests=1)
    assert set(sink.pending) == {_key(publication='production', version=4), _key(publication='staging')}
    production = sink.pending[_key(publication='production', version=4)]
    assert production['request_count'] == 2 and production['row']['context']['team'] == 'production'


def test_a_dev_run_serves_through_no_publication(fake_psutil, mock_billing_rates):
    """A dev run names no publication: its key hashes none and its context carries None for slot and version."""
    sink = task_metrics.UsageSink(post=None)
    usage = task_metrics.TraceUsage(
        control_key='dev.user-a.acme.docBrain.chat', billing=_attribution(), address='acme.docBrain.chat', rung='dev'
    )
    sink.post(usage, {'hold_time': 0.5}, requests=1)
    key = _key(rung='dev', publication=None, version=None)
    assert list(sink.pending) == [key]
    assert (sink.pending[key]['row']['context']['team'], sink.pending[key]['row']['context']['version']) == (None, None)


def test_the_usage_key_is_fixed_length_and_changes_with_every_fact():
    """Every fact that makes two usages different rows changes the key; an absent fact is not the text 'None'."""
    base = dict(org='org-1', user='user-a', team='team-home', rung='team', publication='team-1', version=5)
    keys = {_key(**base)}
    for fact, other in (
        ('org', 'org-2'),
        ('user', None),
        ('team', None),
        ('rung', 'public'),
        ('publication', None),
        ('version', 6),
        ('resource', 'tokens'),
    ):
        keys.add(_key(**{**base, fact: other}))
    assert len(keys) == 8 and all(len(key) == 70 and key.startswith('usage:') for key in keys)
    assert _key(user=None) != _key(user='None')
    # Adjacent facts never run together
    assert task_metrics.usage_key('a', 'bc', None, 'p.q', 'team', None, None, 'r') != task_metrics.usage_key(
        'ab', 'c', None, 'p.q', 'team', None, None, 'r'
    )


def test_usage_on_two_days_adds_into_one_row(monkeypatch):
    """There is no day in the key: a control's usage tomorrow adds to the row it charged today."""
    sink = task_metrics.UsageSink(post=None)
    monkeypatch.setattr(task_metrics.time, 'time', lambda: 20772 * 86400 + 10)
    sink.post(_usage(1), {'hold_time': 0.5}, requests=1)
    monkeypatch.setattr(task_metrics.time, 'time', lambda: 20773 * 86400 + 10)
    sink.post(_usage(2), {'hold_time': 0.25}, requests=1)
    assert list(sink.pending) == [_key()] and sink.pending[_key()]['request_count'] == 2
    assert 'day' not in sink.pending[_key()]['row']['context']


def test_an_open_tree_is_tracked_and_an_unclaimed_tree_stays_engine_level(fake_psutil, mock_billing_rates):
    tm, _ = _make_metrics(fake_psutil)
    tm._attribute = lambda trace_id: _usage(trace_id) if trace_id == 1 else None
    tm.usage_sink = task_metrics.UsageSink(post=None)
    tm.merge_subprocess_metrics(
        {
            'timers': {},
            'counters': {},
            'traces': {
                '1': {'timers': {'gpu_compute': 100.0}, 'counters': {}, 'closed': False},
                '2': {'timers': {'gpu_compute': 100.0}, 'counters': {}, 'closed': True},
            },
        }
    )
    assert tm.traces[1].timers == {'gpu_compute': 100.0} and 2 not in tm.traces
    assert tm.usage_sink.pending == {}


def test_tokens_for_bills_a_trees_gpu_alone_under_tokens(fake_psutil, mock_billing_rates):
    """Converted: the tree's hold (rate row 0.001) used to bill under its own name; only its GPU bills now."""
    tm, _ = _make_metrics(fake_psutil)
    usage = _usage(1)
    usage.timers = {'gpu_compute': 200.0, 'gpu_memory': 1.0, 'hold_time': 1000.0, 'gpu_queue_wait': 999.0}
    usage.counters = {'bytes_in': 4096}
    assert tm.tokens_for(usage) == {'tokens': 3.0}


@pytest.mark.asyncio
async def test_the_sink_coalesces_increments_and_retries_a_failed_write_under_its_own_id():
    """Increments of one row add up in an OPEN entry; a flush detaches it and sends it under its increment id; a
    failed write is retried on the next flush with the SAME id (the ledger refuses a repeat), while increments
    posted meanwhile form a new entry with a new id.

    Converted (R308): a failed write ends the flush, so the other row's entry
    is never sent while the ledger is down and stays open, merging; it used
    to be detached and sent too.
    """
    writes = []
    fail = {'on': True}

    async def post(**row):
        if fail['on']:
            raise RuntimeError('ledger down')
        writes.append(row)
        return True

    sink = task_metrics.UsageSink(post=post)
    sink.post(_usage(1), {'hold_time': 0.5}, requests=1)
    sink.post(_usage(2), {'hold_time': 0.25, 'tokens': 2.0}, requests=1)
    key = _key()
    assert sink.pending[key]['amount'] == 0.75 and sink.pending[key]['request_count'] == 2
    assert sink.pending[_key(resource='tokens')]['request_count'] == 1
    first_id = sink.pending[key]['increment_id']

    await sink.flush()
    assert writes == [] and list(sink.pending) == [_key(resource='tokens')], 'the ledger is down: the rest waits'
    assert [pending['increment_id'] for pending in sink.unconfirmed.values()] == [first_id], 'nothing lost'
    # Posted while the first write is out: a NEW entry under a new id
    sink.post(_usage(3), {'hold_time': 0.75}, requests=1)
    assert sink.pending[key]['increment_id'] != first_id
    fail['on'] = False
    await sink.flush()
    holds = [w for w in writes if w['resource'] == 'hold_time']
    assert [w['increment_id'] for w in holds] == [first_id, sink_second_id(holds)]
    assert [(w['amount'], w['request_count']) for w in holds] == [(0.75, 2), (0.75, 1)]
    assert holds[0]['user_id'] == 'user-a' and holds[0]['team_id'] == 'team-home'
    assert sink.pending == {} and sink.unconfirmed == {}


def sink_second_id(holds):
    """The second hold write's increment id (distinct from the first by construction)."""
    assert holds[1]['increment_id'] != holds[0]['increment_id']
    return holds[1]['increment_id']


def test_a_tree_without_a_paying_org_is_not_posted():
    """The org pays (plan 8.3): no attribution, or one naming no org, has nobody to charge."""
    sink = task_metrics.UsageSink(post=None)
    usage = _usage(1)
    usage.billing = None
    sink.post(usage, {'hold_time': 1.0}, requests=1)
    sink.post(_usage(2, billing=_attribution(org='')), {'hold_time': 1.0}, requests=1)
    assert sink.pending == {}


def test_a_run_with_no_caller_is_posted_with_its_team_and_no_user():
    """A scheduled or run-now team run has no caller: its row carries the team and no user."""
    sink = task_metrics.UsageSink(post=None)
    sink.post(_usage(1, billing=_attribution(user='', team='team-1')), {'hold_time': 0.5}, requests=1)
    key = _key(user=None, team='team-1')
    assert list(sink.pending) == [key]
    row = sink.pending[key]['row']
    assert (row['org_id'], row['user_id'], row['team_id']) == ('org-1', None, 'team-1')


def test_a_run_with_no_caller_and_no_team_is_posted_for_its_org_alone():
    """An org-owned run (plan 8.3) names neither a user nor a team."""
    sink = task_metrics.UsageSink(post=None)
    sink.post(_usage(1, billing=_attribution(user='', team=''), team=''), {'hold_time': 0.5}, requests=1)
    [pending] = sink.pending.values()
    assert (pending['row']['org_id'], pending['row']['user_id'], pending['row']['team_id']) == ('org-1', None, None)


def test_two_paying_units_never_share_a_key():
    """One user calling from two orgs: the org is in the key, so each org's usage is its own row."""
    writes = []

    async def post(**row):
        writes.append(row)
        return True

    sink = task_metrics.UsageSink(post=post)
    sink.post(_usage(1, billing=_attribution(org='org-1')), {'hold_time': 0.5}, requests=1)
    sink.post(_usage(2, billing=_attribution(org='org-1')), {'hold_time': 0.25}, requests=1)
    sink.post(_usage(3, billing=_attribution(org='org-2', team='team-b')), {'hold_time': 1.0}, requests=1)
    asyncio.run(sink.flush())

    assert sorted((w['org_id'], w['team_id'], w['amount'], w['request_count']) for w in writes) == [
        ('org-1', 'team-home', 0.75, 2),
        ('org-2', 'team-b', 1.0, 1),
    ]
    assert len({w['increment_id'] for w in writes}) == 2 and len({w['idempotency_key'] for w in writes}) == 2


def test_a_failed_usage_write_is_logged_as_an_error(monkeypatch):
    """A lost billing write is an error, not debug output; the increment stays for the next flush."""
    errors = []
    monkeypatch.setattr(task_metrics, 'error', errors.append)

    async def post(**row):
        raise RuntimeError('ledger down')

    sink = task_metrics.UsageSink(post=post)
    sink.post(_usage(1), {'hold_time': 0.5}, requests=1)
    asyncio.run(sink.flush())

    assert len(errors) == 1 and 'ledger down' in errors[0] and _key() in errors[0]
    assert len(sink.unconfirmed) == 1


def test_an_outage_merges_per_row_backs_off_logs_once_and_recovers_with_nothing_lost(monkeypatch):
    """R308: 40 flushes (10 minutes) of one caller's usage with the ledger down, then it comes back.

    What waits is one unanswered write (retried under its own id) and one
    open entry that every later post merged into, not 40 entries; the
    writes are tried 6 times, not 40 (the next flush, then after 2, 4, 8, 16
    and 20 flushes); one error line marks the outage and one line its end;
    and all 40 tokens and 40 requests are written, nothing dropped. On the
    code before, every flush detached a new entry and retried them all, with
    an error line per write.
    """
    errors, warnings = [], []
    monkeypatch.setattr(task_metrics, 'error', errors.append)
    monkeypatch.setattr(task_metrics, 'warning', warnings.append)
    attempts, writes = [], []
    down = {'on': True}

    async def post(**row):
        attempts.append(row['increment_id'])
        if down['on']:
            raise ConnectionError('ledger down')
        writes.append(row)
        return True

    sink = task_metrics.UsageSink(post=post)

    async def run():
        for _ in range(40):
            sink.post(_usage(1), {'tokens': 1.0}, requests=1)
            await sink.flush()
        assert len(sink.unconfirmed) == 1 and len(sink.pending) == 1, 'bounded by the row, not by the outage'
        assert len(attempts) == 6 and set(attempts) == {attempts[0]}, 'backed off, the same increment each time'

        down['on'] = False
        for _ in range(30):
            await sink.flush()
            if not sink.waiting:
                break

    asyncio.run(run())

    assert [(w['amount'], w['request_count']) for w in writes] == [(1.0, 1), (39.0, 39)]
    assert writes[0]['increment_id'] == attempts[0]
    assert len(errors) == 1 and 'ledger down' in errors[0]
    assert len(warnings) == 1 and 'recovered' in warnings[0]


def test_a_refused_increment_is_dropped_once_logged_and_named_on_the_ops_stream(fake_psutil, monkeypatch):
    """R190 (23:22): the ledger refuses an increment for good (its validation): it is logged once, named, and dropped.

    The other row's write goes through; the refused one is never retried.
    On the code before, a refusal was retried at every flush for the
    engine's life, and named nowhere.

    Converted (review item 3): the refusal is the ledger's own
    ``UsageRefusedError``; any ValueError used to be taken as one.
    """
    errors = []
    monkeypatch.setattr(task_metrics, 'error', errors.append)
    attempts = []

    async def post(**row):
        attempts.append(row['resource'])
        if row['resource'] == 'tokens':
            raise UsageRefusedError('amount 0 with no request count')
        return True

    tm, _ = _make_metrics(fake_psutil)
    tm.usage_sink = task_metrics.UsageSink(post=post)
    lines = _ops_lines(tm)
    tm.usage_sink.post(_usage(1), {'tokens': 1.0, 'hold_time': 0.5}, requests=1)

    async def run():
        await tm.usage_sink.flush()
        await tm._send_refused()
        await tm.usage_sink.flush()
        await tm._send_refused()

    asyncio.run(run())

    assert attempts == ['tokens', 'hold_time']
    assert not tm.usage_sink.waiting
    assert len(errors) == 1 and 'refused' in errors[0] and _key(resource='tokens') in errors[0]
    assert [kind for kind, _ in lines] == ['usage_refused']
    body = lines[0][1]
    assert (body['key'], body['amount'], body['requestCount']) == (_key(resource='tokens'), 1.0, 1)
    assert body['reason'] == 'amount 0 with no request count'


@pytest.mark.parametrize(
    'failure',
    [
        json.JSONDecodeError('Expecting value', '', 0),
        UnicodeDecodeError('utf-8', b'\xff', 0, 1, 'invalid start byte'),
        ValueError('the driver could not read the answer'),
    ],
    ids=['json', 'unicode', 'plain'],
)
def test_a_value_error_that_is_not_the_ledgers_refusal_is_retried_never_dropped(fake_psutil, monkeypatch, failure):
    """Review item 3: a ValueError other than UsageRefusedError may come from a transient path: it is retried, not dropped.

    The first write raises it; the next flush writes the same increment
    under the same id, and nothing is named refused. On the code before,
    every ValueError subclass was taken as a refusal for good: the
    increment was dropped on the first failure.
    """
    attempts, writes = [], []

    async def post(**row):
        attempts.append(row['increment_id'])
        if len(attempts) == 1:
            raise failure
        writes.append(row)
        return True

    tm, _ = _make_metrics(fake_psutil)
    tm.usage_sink = task_metrics.UsageSink(post=post)
    lines = _ops_lines(tm)
    tm.usage_sink.post(_usage(1), {'tokens': 2.0}, requests=1)

    async def run():
        await tm.usage_sink.flush()
        await tm._send_refused()
        assert tm.usage_sink.waiting, 'kept for the next attempt'
        await tm.usage_sink.flush(force=True)
        await tm._send_refused()

    asyncio.run(run())

    assert [(w['amount'], w['request_count']) for w in writes] == [(2.0, 1)]
    assert len(attempts) == 2 and attempts[0] == attempts[1], 'retried under its own id'
    assert lines == [] and not tm.usage_sink.waiting


def test_a_persistently_failing_row_does_not_block_other_rows_or_the_carrier(monkeypatch):
    """R06-C05-02-b1: one row whose write keeps failing backs off on its own without starving healthy rows.

    The failing row raises a non-UsageRefusedError (e.g. an FK error for a
    deleted org), so it is kept and retried with backoff rather than dropped.
    Other rows' open entries, another row that recovers after a transient
    failure, and usage carried from a later engine still write through.
    """
    errors, warnings = [], []
    monkeypatch.setattr(task_metrics, 'error', errors.append)
    monkeypatch.setattr(task_metrics, 'warning', warnings.append)
    monkeypatch.setattr(task_metrics, '_CARRIED', None)
    monkeypatch.setattr(task_metrics, '_CARRIER_TASK', None)

    written: dict[str, float] = {}
    transient_fail = {'on': True}
    poison_attempts = 0

    async def post(**row):
        nonlocal poison_attempts
        if row['org_id'] == 'org-deleted':
            poison_attempts += 1
            raise ValueError('violates foreign key constraint')
        if row['org_id'] == 'org-flaky' and transient_fail['on']:
            raise RuntimeError('transient blip')
        written[row['org_id']] = written.get(row['org_id'], 0.0) + row['amount']
        return True

    async def run():
        sink = task_metrics.UsageSink(post=post)
        sink.post(_usage(1, billing=_attribution(org='org-deleted')), {'tokens': 1.0})
        sink.post(_usage(2, billing=_attribution(org='org-flaky')), {'tokens': 3.0})
        for _ in range(10):
            sink.post(_usage(3, billing=_attribution(org='org-deleted')), {'tokens': 1.0})
            sink.post(_usage(4, billing=_attribution(org='org-good')), {'tokens': 1.0})
            await sink.flush()
        transient_fail['on'] = False
        sink.post(_usage(5, billing=_attribution(org='org-flaky')), {'tokens': 2.0})
        for _ in range(10):
            await sink.flush()
        await sink.flush(force=True)

        assert written == {'org-good': 10.0, 'org-flaky': 5.0}
        assert len(sink.unconfirmed) == 1 and len(sink.pending) == 1, 'poison row kept and bounded'
        assert poison_attempts < 10, 'poison row backed off instead of retrying every flush'
        assert len(errors) == 1 and warnings == [], 'one outage error line, no false recovery'

        # Carry into the process-wide carrier ahead of a second sink's fresh unconfirmed entry
        task_metrics.carry_unwritten(sink)
        other = task_metrics.UsageSink(post=post)
        other.post(_usage(6, billing=_attribution(org='org-other')), {'tokens': 7.0})
        other._unconfirmed['fresh-id'] = other._pending.pop(next(iter(other._pending)))
        task_metrics.carry_unwritten(other)
        task_metrics._CARRIER_TASK.cancel()
        try:
            await task_metrics._CARRIER_TASK
        except asyncio.CancelledError:
            pass
        await task_metrics._CARRIED.flush()

        assert written['org-other'] == 7.0
        assert task_metrics._CARRIED.waiting and len(task_metrics._CARRIED.unconfirmed) == 1

    asyncio.run(run())


def test_failing_fresh_rows_do_not_starve_existing_retries(monkeypatch):
    """A failing fresh row on every flush must not stop an existing retry from counting down and succeeding."""
    monkeypatch.setattr(task_metrics, 'error', lambda _msg: None)
    monkeypatch.setattr(task_metrics, 'warning', lambda _msg: None)

    written: list[str] = []
    a_fails = {'on': True}

    async def post(**row):
        org = row['org_id']
        if org.startswith('org-bad-'):
            raise RuntimeError('fresh failure')
        if org == 'org-a' and a_fails['on']:
            raise RuntimeError('transient')
        written.append(org)
        return True

    async def run():
        sink = task_metrics.UsageSink(post=post)
        sink.post(_usage(1, billing=_attribution(org='org-a')), {'tokens': 1.0})
        await sink.flush()
        assert written == []

        a_fails['on'] = False
        for i in range(4):
            sink.post(_usage(10 + i, billing=_attribution(org=f'org-bad-{i}')), {'tokens': 1.0})
            await sink.flush()

        sink.post(_usage(99, billing=_attribution(org='org-a')), {'tokens': 2.0})
        await sink.flush()

    asyncio.run(run())
    assert written == ['org-a', 'org-a']


def test_higher_backoff_retry_is_not_starved_by_continual_fresh_failures(monkeypatch):
    """A recovered row at backoff >= 2 is retried in rotation order instead of starving behind backoff-1 failures."""
    monkeypatch.setattr(task_metrics, 'error', lambda _msg: None)
    monkeypatch.setattr(task_metrics, 'warning', lambda _msg: None)

    written: list[str] = []
    a_fails = {'remaining': 2}

    async def post(**row):
        org = row['org_id']
        if org.startswith('org-bad-'):
            raise RuntimeError('fresh failure')
        if org == 'org-a' and a_fails['remaining'] > 0:
            a_fails['remaining'] -= 1
            raise RuntimeError('transient')
        written.append(org)
        return True

    async def run():
        sink = task_metrics.UsageSink(post=post)
        sink.post(_usage(1, billing=_attribution(org='org-a')), {'tokens': 1.0})
        await sink.flush()  # fail 1 -> backoff=1, skips=0
        await sink.flush()  # fail 2 -> backoff=2, skips=1
        assert written == []

        # org-a is now healthy; introduce one distinct failing fresh row per flush.
        for i in range(4):
            sink.post(_usage(10 + i, billing=_attribution(org=f'org-bad-{i}')), {'tokens': 1.0})
            await sink.flush()

        sink.post(_usage(99, billing=_attribution(org='org-a')), {'tokens': 2.0})
        await sink.flush()

    asyncio.run(run())
    assert written == ['org-a', 'org-a']


def test_outage_recovers_when_new_posts_arrive_during_the_recovering_write(monkeypatch):
    """A busy engine that posts new usage while the last failed retry writes still ends the outage.

    When a new post lands during the write that clears ``_retry``, ``_pending`` is non-empty
    at Step 5, so ``_recovered()`` must fire once ``_retry`` is empty; otherwise the outage
    never closes and the next outage logs no operator ``error`` line.
    """
    errors, warnings = [], []
    monkeypatch.setattr(task_metrics, 'error', errors.append)
    monkeypatch.setattr(task_metrics, 'warning', warnings.append)

    down = {'on': True}
    inject_on_write = {'remaining': 2}

    async def post(**row):
        if down['on']:
            raise ConnectionError('ledger down')
        # Simulate new usage landing on the event loop during both Step 3 and Step 4 writes
        # so ``sink.pending`` is still non-empty when Step 5 runs.
        if inject_on_write['remaining'] > 0:
            inject_on_write['remaining'] -= 1
            sink.post(_usage(10 + inject_on_write['remaining']), {'tokens': 1.0}, requests=1)
        return True

    sink = task_metrics.UsageSink(post=post)

    async def run():
        # Outage 1
        sink.post(_usage(1), {'tokens': 1.0}, requests=1)
        await sink.flush()
        assert len(errors) == 1 and warnings == []

        # Recovery while new posts keep arriving mid-flush
        down['on'] = False
        await sink.flush()
        assert sink.pending, 'a post arrived during the recovering flush so the sink is still busy'
        assert len(warnings) == 1
        assert 'recovered' in warnings[0]
        assert 'every failed increment is written' in warnings[0]

        # Outage 2 must log a fresh error line because the first outage closed
        down['on'] = True
        await sink.flush()
        assert len(errors) == 2

    asyncio.run(run())


def test_usage_unwritten_at_the_engines_end_is_carried_on_and_written_later(fake_psutil, monkeypatch):
    """R308, review #6: the ledger is down when the engine ends; its usage is handed to the carrier, which writes it once up.

    On the code before, the unconfirmed increment went with the engine's metrics.
    """
    monkeypatch.setattr(task_metrics, '_CARRIED', None)
    monkeypatch.setattr(task_metrics, '_CARRIER_TASK', None)
    monkeypatch.setattr(task_metrics, 'CONST_BILLING_REPORT_INTERVAL', 0.01)
    down = {'on': True}
    writes = []

    async def post(**row):
        if down['on']:
            raise ConnectionError('ledger down')
        writes.append(row)
        return True

    tm, _ = _make_metrics(fake_psutil)
    tm.usage_sink = task_metrics.UsageSink(post=post)
    tm.usage_sink.post(_usage(1), {'tokens': 2.0}, requests=1)
    monkeypatch.setattr(sys.modules['ai.account'].account, 'apply_debit', AsyncMock(return_value=True))

    async def run():
        await tm.stop_monitoring()
        assert not tm.usage_sink.waiting, 'handed on, not dropped'
        assert len(task_metrics._CARRIED.unconfirmed) == 1
        down['on'] = False
        await asyncio.wait_for(task_metrics._CARRIER_TASK, timeout=5)

    asyncio.run(run())

    assert [(w['amount'], w['request_count']) for w in writes] == [(2.0, 1)]
    assert not task_metrics._CARRIED.waiting


@pytest.mark.parametrize('carrier_fails_once', [False, True], ids=['recovers-first-try', 'fails-then-recovers'])
def test_carrier_handoff_preserves_outage_start_and_logs_single_recovery(monkeypatch, carrier_fails_once):
    """Handing unwritten usage to the carrier keeps outage state: one start line, one recovery line, total attempts."""
    monkeypatch.setattr(task_metrics, '_CARRIED', None)
    monkeypatch.setattr(task_metrics, '_CARRIER_TASK', None)
    monkeypatch.setattr(task_metrics, 'CONST_BILLING_REPORT_INTERVAL', 0.01)
    logs = []
    for lvl in ('error', 'warning', 'debug'):
        monkeypatch.setattr(task_metrics, lvl, lambda msg, lvl=lvl: logs.append((lvl, msg)))

    fail_for = 3 if carrier_fails_once else 2
    state = {'attempts': 0, 'writes': []}

    async def post(**row):
        state['attempts'] += 1
        if state['attempts'] <= fail_for:
            raise ConnectionError('ledger down')
        state['writes'].append(row)
        return True

    sink = task_metrics.UsageSink(post=post)
    sink.post(_usage(1), {'tokens': 1.0})

    async def run():
        await sink.flush(force=True)
        await sink.flush(force=True)
        task_metrics.carry_unwritten(sink)
        assert sink._outage is None and not sink._retry
        await asyncio.wait_for(task_metrics._CARRIER_TASK, timeout=5)

    asyncio.run(run())

    starts = [m for lvl, m in logs if lvl == 'error' and 'writes are failing' in m]
    recoveries = [m for lvl, m in logs if lvl == 'warning' and 'recovered' in m]
    assert state['attempts'] == fail_for + 1
    assert len(starts) == 1
    assert len(recoveries) == 1
    assert f'after {fail_for} failed attempt(s)' in recoveries[0]
    assert sum(w['amount'] for w in state['writes']) == 1.0


def test_adopt_merges_two_failing_sinks_outage():
    """Adopting a second failing sink merges outage start (earliest since) and summed failures."""
    carrier = task_metrics.UsageSink(post=AsyncMock())
    a = task_metrics.UsageSink(post=AsyncMock())
    b = task_metrics.UsageSink(post=AsyncMock())
    a.post(_usage(1), {'tokens': 1.0})
    b.post(_usage(2), {'tokens': 2.0})
    a._outage = {'since': 100.0, 'failures': 2}
    b._outage = {'since': 80.0, 'failures': 3}

    assert carrier.adopt(a) == 1
    assert carrier.adopt(b) == 1
    assert carrier._outage == {'since': 80.0, 'failures': 5}
    assert carrier._adopted_outage_ids == {entry['increment_id'] for entry in carrier.pending.values()}
    assert a._outage is None and not a._retry
    assert b._outage is None and not b._retry


@pytest.mark.asyncio
async def test_flush_keeps_adopted_outage_state_until_adopted_increments_finish(monkeypatch):
    """Adopting a failing sink mid-flush must not let the finishing flush clear the adopted outage early."""
    warnings = []
    monkeypatch.setattr(task_metrics, 'warning', lambda msg: warnings.append(msg))

    failing = task_metrics.UsageSink(post=AsyncMock())
    failing.post(_usage(2), {'tokens': 5.0})
    failing._outage = {'since': 50.0, 'failures': 3}

    adopted_during_write = False
    written = []

    async def post(**row):
        nonlocal adopted_during_write
        written.append(row)
        if not adopted_during_write:
            adopted_during_write = True
            carrier.adopt(failing)
        return True

    carrier = task_metrics.UsageSink(post=post)
    carrier.post(_usage(1), {'tokens': 1.0})

    # First flush writes increment 1 while adopting failing's increment 2 + outage mid-await
    await carrier.flush(force=True)
    assert carrier._outage is not None
    assert carrier._outage['failures'] == 3
    assert carrier.waiting is True
    assert warnings == []

    # Second flush writes the adopted increment 2 and then announces recovery
    await carrier.flush(force=True)
    assert carrier._outage is None
    assert carrier.waiting is False
    assert len(written) == 2
    assert len(warnings) == 1 and 'recovered' in warnings[0]


@pytest.mark.asyncio
async def test_busy_engine_recovers_while_new_posts_arrive_and_logs_next_outage(monkeypatch):
    """A post landing during an awaited write must not pin a busy engine in outage or silence the next outage."""
    logs = []
    for lvl in ('error', 'warning', 'debug'):
        monkeypatch.setattr(task_metrics, lvl, lambda msg, lvl=lvl: logs.append((lvl, msg)))

    state = {'mode': 'fail'}

    async def post(**_row):
        if state['mode'] == 'fail':
            raise ConnectionError('ledger down')
        # Simulate steady traffic posting new usage while the recovery write is awaited
        sink.post(_usage(1), {'tokens': 1.0})
        return True

    sink = task_metrics.UsageSink(post=post)
    sink.post(_usage(1), {'tokens': 1.0})

    # First outage: two failed flushes raise the increment's backoff above 1
    await sink.flush(force=True)
    await sink.flush(force=True)
    assert sink._outage is not None
    assert [r['backoff'] for r in sink._retry.values()] == [2]

    # Ledger comes back while new traffic keeps posting during each awaited write
    state['mode'] = 'ok'
    await sink.flush(force=True)
    assert sink._outage is None
    assert not sink._retry
    assert sink.waiting is True

    # Next outage must log a fresh ERROR line and start backoff at 1
    state['mode'] = 'fail'
    await sink.flush(force=True)
    assert sink._outage is not None
    assert sink._outage['failures'] == 1
    assert [r['backoff'] for r in sink._retry.values()] == [1]

    errors = [m for lvl, m in logs if lvl == 'error' and 'writes are failing' in m]
    recoveries = [m for lvl, m in logs if lvl == 'warning' and 'recovered' in m]
    assert len(errors) == 2
    assert len(recoveries) == 1


def test_a_hung_ledger_write_times_out_logs_outage_and_recovers(monkeypatch):
    """A ledger post that never answers times out instead of wedging reporting, logs the outage, and retries cleanly."""
    monkeypatch.setattr(task_metrics, 'CONST_BILLING_REPORT_INTERVAL', 0.05)
    logs = []
    for lvl in ('error', 'warning', 'debug'):
        monkeypatch.setattr(task_metrics, lvl, lambda msg, lvl=lvl: logs.append((lvl, msg)))

    state = {'attempts': 0, 'writes': []}

    async def post(**row):
        state['attempts'] += 1
        if state['attempts'] == 1:
            await asyncio.sleep(3600)
        state['writes'].append(row)
        return True

    sink = task_metrics.UsageSink(post=post)
    sink.post(_usage(1), {'tokens': 2.5}, requests=1)

    async def run():
        await asyncio.wait_for(sink.flush(), timeout=2.0)
        assert sink.waiting and len(sink.unconfirmed) == 1
        await asyncio.wait_for(sink.flush(force=True), timeout=2.0)
        assert not sink.waiting

    asyncio.run(run())

    starts = [m for lvl, m in logs if lvl == 'error' and 'writes are failing' in m]
    recoveries = [m for lvl, m in logs if lvl == 'warning' and 'recovered' in m]
    assert len(starts) == 1 and 'timed out' in starts[0]
    assert len(recoveries) == 1 and 'after 1 failed attempt(s)' in recoveries[0]
    assert [(w['amount'], w['request_count']) for w in state['writes']] == [(2.5, 1)]


def test_unwritten_usage_is_carried_on_before_a_stalled_ops_stream_names_the_refused(fake_psutil, monkeypatch):
    """CodeRabbit (#3750): the ops stream stalls while the last flush's refusal is named; the unwritten usage is carried on first.

    One row is refused for good, the other's write fails. On the code
    before, the refusal was named first, with no bound, and the hand-off
    to the carrier waited behind it: an engine's end cut off there kept
    the unwritten increment in the engine.
    """
    monkeypatch.setattr(task_metrics, '_CARRIED', None)
    monkeypatch.setattr(task_metrics, '_CARRIER_TASK', None)

    async def post(**row):
        if row['resource'] == 'tokens':
            raise UsageRefusedError('refused for good')
        raise ConnectionError('ledger down')

    tm, _ = _make_metrics(fake_psutil)
    tm.usage_sink = task_metrics.UsageSink(post=post)
    tm.usage_sink.post(_usage(1), {'tokens': 1.0, 'hold_time': 0.5}, requests=1)

    async def stalled(kind, body):
        await asyncio.Event().wait()

    tm._ops = stalled

    async def run():
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(tm._final_flush(), timeout=0.5)

    asyncio.run(run())

    assert not tm.usage_sink.waiting, 'handed on before the ops stream stalled'
    assert task_metrics._CARRIED is not None and len(task_metrics._CARRIED.unconfirmed) == 1


def test_the_last_usage_is_written_when_the_final_report_cannot_read_the_rates(fake_psutil, monkeypatch):
    """Review item 9: the rates cannot be read at the engine's end; the waiting increment is still written.

    On the code before, ``get_billing_rates`` raised out of the final report
    past ``_final_flush``: the increment was neither written nor carried on.
    """
    monkeypatch.setattr(task_metrics, '_CARRIED', None)
    monkeypatch.setattr(task_metrics, '_CARRIER_TASK', None)
    writes = []

    async def post(**row):
        writes.append(row)
        return True

    tm, _ = _make_metrics(fake_psutil)
    tm.org_id, tm.user_id, tm.billing_run_id = 'org-1', 'user-1', 'run-1'
    tm.usage_sink = task_metrics.UsageSink(post=post)
    tm.usage_sink.post(_usage(1), {'tokens': 2.0}, requests=1)
    account = sys.modules['ai.account'].account
    monkeypatch.setattr(account, 'apply_debit', AsyncMock(return_value=True))
    monkeypatch.setattr(account, 'get_billing_rates', MagicMock(side_effect=RuntimeError('rates unreachable')))

    asyncio.run(tm.stop_monitoring())

    assert [(w['amount'], w['request_count']) for w in writes] == [(2.0, 1)]
    assert not tm.usage_sink.waiting
    account.apply_debit.assert_not_awaited()  # no rate, no owner line priced: the last rows stand


# ---------------------------------------------------------------------------
# A spec run started for an app: the key, the rows and the owner's debit
# ---------------------------------------------------------------------------


def _app_usage(app_id='store.viewer', project='docBrain'):
    """A spec run's tree in an app's namespace, started for that app ('' for none)."""
    return task_metrics.TraceUsage(
        control_key='=control/1',
        billing=_attribution(),
        address=f'store.{project}.chat',
        rung='me',
        app_id=app_id,
    )


def test_the_usage_key_without_an_app_is_the_key_of_before():
    """No app hashes exactly the eight facts it always did: the ledger's existing rows keep their keys."""
    import hashlib

    facts = ('org-1', 'user-a', 'team-home', 'acme.docBrain', 'me', '', '', 'tokens')
    expected = 'usage:' + hashlib.sha256('\x1f'.join(facts).encode('utf-8')).hexdigest()
    plain = task_metrics.usage_key('org-1', 'user-a', 'team-home', 'acme.docBrain', 'me', None, None, 'tokens')
    assert plain == expected
    for absent in (None, ''):
        assert (
            task_metrics.usage_key('org-1', 'user-a', 'team-home', 'acme.docBrain', 'me', None, None, 'tokens', absent)
            == expected
        )


def test_the_usage_key_changes_with_the_app():
    """An app is a fact of the key: two apps, and an app and none, are different rows of one fixed length."""
    args = ('org-1', 'user-a', 'team-home', 'store.docBrain', 'me', None, None, 'tokens')
    keys = {
        task_metrics.usage_key(*args),
        task_metrics.usage_key(*args, 'store.viewer'),
        task_metrics.usage_key(*args, 'store.editor'),
    }
    assert len(keys) == 3 and all(len(key) == 70 and key.startswith('usage:') for key in keys)
    # The app never runs into the resource before it
    assert task_metrics.usage_key(*args[:7], 'tok', 'ens') != task_metrics.usage_key(*args[:7], 'tokens')


def test_a_row_carries_the_app_beside_the_callers_own_columns():
    """The row names the app as attribution; the payer columns are the caller's org, user and team, unchanged."""
    sink = task_metrics.UsageSink(post=None)
    sink.post(_app_usage(), {'tokens': 2.0}, requests=1)
    [pending] = sink.pending.values()
    row = pending['row']
    assert row['app_id'] == 'store.viewer'
    assert (row['org_id'], row['user_id'], row['team_id']) == ('org-1', 'user-a', 'team-home')
    assert row['idempotency_key'] == task_metrics.usage_key(
        'org-1', 'user-a', 'team-home', 'store.docBrain', 'me', None, None, 'tokens', 'store.viewer'
    )
    assert row['context'] == {
        'address': 'store.docBrain.chat',
        'pipe': 'store.docBrain',
        'rung': 'me',
        'team': None,
        'version': None,
        'app_id': 'store.viewer',
    }


def test_a_row_without_an_app_carries_none():
    """A named pipe's usage, and a spec run for no app: the write has no app_id argument, and the context says None.

    The argument is left out rather than passed as None so a ledger that
    predates app attribution still takes the write (the server can land
    before or after it).
    """
    sink = task_metrics.UsageSink(post=None)
    sink.post(_usage(1), {'hold_time': 0.5}, requests=1)
    sink.post(_app_usage(app_id=''), {'tokens': 1.0}, requests=1)
    rows = [pending['row'] for pending in sink.pending.values()]
    assert ['app_id' in row for row in rows] == [False, False]
    assert [row['context']['app_id'] for row in rows] == [None, None]
    # The named pipe's key is the one it had before the app existed
    assert rows[0]['idempotency_key'] == _key()


def test_the_same_spec_for_two_apps_is_two_rows():
    """One caller, one pipe, two apps: each app's usage adds into its own row and never into the other's."""
    sink = task_metrics.UsageSink(post=None)
    sink.post(_app_usage('store.viewer'), {'tokens': 1.0}, requests=1)
    sink.post(_app_usage('store.editor'), {'tokens': 2.0}, requests=1)
    sink.post(_app_usage('store.viewer'), {'tokens': 4.0}, requests=1)
    sink.post(_app_usage(''), {'tokens': 8.0}, requests=1)
    amounts = {
        pending['row'].get('app_id'): (pending['amount'], pending['request_count']) for pending in sink.pending.values()
    }
    assert amounts == {'store.viewer': (5.0, 2), 'store.editor': (2.0, 1), None: (8.0, 1)}


def test_the_write_is_handed_the_app(monkeypatch):
    """The account's apply_usage receives app_id as its own argument when there is an app, and no such argument otherwise."""
    writes = []

    async def post(**row):
        writes.append(row)
        return True

    sink = task_metrics.UsageSink(post=post)
    sink.post(_app_usage(), {'tokens': 2.0}, requests=1)
    sink.post(_usage(1), {'hold_time': 0.5}, requests=1)
    asyncio.run(sink.flush())
    assert sorted((w['resource'], w.get('app_id')) for w in writes) == [
        ('hold_time', None),
        ('tokens', 'store.viewer'),
    ]
    base = {
        'org_id',
        'user_id',
        'team_id',
        'resource',
        'amount',
        'idempotency_key',
        'request_count',
        'context',
        'description',
        'increment_id',
    }
    assert sorted((w['resource'], set(w) - base) for w in writes) == [
        ('hold_time', set()),
        ('tokens', {'app_id'}),
    ]


def test_a_ledger_that_predates_app_attribution_takes_the_write_without_an_app():
    """A write with no app passes no app_id, so an apply_usage without that parameter still takes it (either repo may land first)."""
    writes = []

    async def post(
        *,
        org_id,
        user_id,
        team_id,
        resource,
        amount,
        idempotency_key,
        request_count,
        context,
        description,
        increment_id,
    ):
        writes.append(resource)
        return True

    sink = task_metrics.UsageSink(post=post)
    sink.post(_usage(1), {'hold_time': 0.5}, requests=1)
    asyncio.run(sink.flush())
    assert writes == ['hold_time'] and not sink._unconfirmed


def test_the_engine_debit_names_the_app_its_run_was_started_for(fake_psutil, monkeypatch):
    """A private engine's owner debit carries the app, as an argument and in its context; None for no app."""
    import sys

    rows = []

    async def apply_debit(**row):
        rows.append(row)
        return True

    monkeypatch.setattr(sys.modules['ai.account'].account, 'apply_debit', apply_debit)
    for app_id in ('store.viewer', ''):
        tm, status = _make_metrics(fake_psutil)
        tm.org_id, tm.user_id, tm.team_id, tm.billing_run_id = 'org-1', 'user-a', 'team-1', 'run-1'
        tm.app_id = app_id
        tm._owner_cpu_ms = 2000.0  # the owner's server-measured CPU: 2 tokens
        asyncio.run(tm._report_to_billing_system())

    # Always named (None for no app): the SaaS debit contract test reads this call's keywords
    assert [(row['app_id'], row['context']['app_id']) for row in rows] == [
        ('store.viewer', 'store.viewer'),
        (None, None),
    ]
    # The owner who is debited is the same with and without an app
    assert [(row['org_id'], row['user_id'], row['team_id']) for row in rows] == [('org-1', 'user-a', 'team-1')] * 2


def test_the_metrics_take_the_app_from_the_engines_identity(fake_psutil):
    """The engine names its app when it builds its metrics; absent, there is none."""
    named = task_metrics.TaskMetrics(pid=1234, task_status=make_status(), app_id='store.viewer')
    assert named.app_id == 'store.viewer'
    plain, _ = _make_metrics(fake_psutil)
    assert plain.app_id == ''


def test_the_engine_debit_of_a_run_with_no_user_names_its_team(fake_psutil, monkeypatch):
    """A team-owned run's engine line is written with the team and no user (plan 8.3)."""
    import sys

    tm, status = _make_metrics(fake_psutil)
    tm.org_id, tm.user_id, tm.team_id, tm.billing_run_id = 'org-1', '', 'team-1', 'run-1'
    tm._owner_cpu_ms = 2000.0  # the owner's server-measured CPU: 2 tokens
    rows = []

    async def apply_debit(**row):
        rows.append(row)
        return True

    monkeypatch.setattr(sys.modules['ai.account'].account, 'apply_debit', apply_debit)
    asyncio.run(tm._report_to_billing_system())

    assert [(row['org_id'], row['user_id'], row['team_id']) for row in rows] == [('org-1', None, 'team-1')]


def test_a_shared_engine_writes_no_remainder_debit(fake_psutil, monkeypatch):
    """A shared engine has no owner: its callers' cost rides their usage rows, its CPU split across them."""
    import sys

    tm, status = _make_metrics(fake_psutil)
    tm.org_id, tm.user_id, tm.team_id, tm.billing_run_id = 'org-1', 'user-1', 'team-1', 'run-1'
    tm.debit_remainder = False
    tm._owner_cpu_ms = 2000.0  # the owner's server-measured CPU: 2 tokens
    apply_debit = AsyncMock(return_value=True)

    monkeypatch.setattr(sys.modules['ai.account'].account, 'apply_debit', apply_debit)
    asyncio.run(tm._report_to_billing_system())

    apply_debit.assert_not_awaited()


def test_a_failed_engine_debit_is_logged_as_an_error(fake_psutil, monkeypatch):
    import sys

    tm, status = _make_metrics(fake_psutil)
    tm.org_id, tm.user_id, tm.team_id, tm.billing_run_id = 'org-1', 'user-1', 'team-1', 'run-1'
    tm._owner_cpu_ms = 2000.0  # the owner's server-measured CPU: 2 tokens
    errors = []
    monkeypatch.setattr(task_metrics, 'error', errors.append)

    async def apply_debit(**row):
        raise RuntimeError('ledger down')

    monkeypatch.setattr(sys.modules['ai.account'].account, 'apply_debit', apply_debit)
    asyncio.run(tm._report_to_billing_system())

    assert len(errors) == 1 and 'ledger down' in errors[0]


def test_a_positive_debit_the_ledger_committed_before_its_cancel_still_gets_its_zero_replacement(
    fake_psutil, monkeypatch
):
    """CodeRabbit (#3750, APKhi): the stop cancels a report while its first positive owner line is written.

    The ledger commits the row, then the cancel lands before the call
    returns. On the code before, the line was marked only after the call
    returned, so a later report that brings it to zero skipped the zero
    replacement and the stale positive row stayed: the owner billed for
    usage its callers were charged.
    """
    import sys

    tm, _ = _make_metrics(fake_psutil)
    tm.org_id, tm.user_id, tm.team_id, tm.billing_run_id = 'org-1', 'user-1', 'team-1', 'run-1'
    tm._subprocess_timers['gpu_compute'] = 1000.0  # 5 tokens at 0.005 tokens/ms
    ledger = {}
    cancel = {'on': True}

    async def apply_debit(**row):
        ledger[row['description']] = row['amount']  # committed
        if cancel['on']:
            raise asyncio.CancelledError()  # the stop's cancel, landing before the call returns

    monkeypatch.setattr(sys.modules['ai.account'].account, 'apply_debit', apply_debit)

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(tm._report_to_billing_system())
    assert ledger == {'gpu_inference': 5.0}

    # Every ms of that GPU was a caller's: the owner's line is now zero, and the row is replaced
    cancel['on'] = False
    tm._attributed['tokens'] = 5.0
    asyncio.run(tm._report_to_billing_system())
    assert ledger['gpu_inference'] == 0.0


def test_a_zero_replacement_stays_eligible_until_its_write_succeeds(fake_psutil, monkeypatch):
    """A line an earlier report charged is written as ZERO once attribution empties it; a failed zero write is
    retried by the next report, so the owner's old debit never outlives the callers' charge.

    Converted: the line was a custom ``hold_time`` line, which no longer
    exists (a hold is never priced); it is the GPU line now, whose callers'
    part comes off it the same way.
    """
    import sys

    tm, status = _make_metrics(fake_psutil)
    tm.org_id, tm.user_id, tm.team_id, tm.billing_run_id = 'org-1', 'user-1', 'team-1', 'run-1'
    tm._subprocess_timers['gpu_compute'] = 1000.0  # 5 tokens at 0.005 tokens/ms
    debits = []
    fail = {'on': False}

    async def apply_debit(**row):
        if fail['on']:
            raise RuntimeError('ledger down')
        debits.append((row['description'], row['amount']))
        return True

    # The autouse fixture installs a mock ai.account module: the report imports through sys.modules
    monkeypatch.setattr(sys.modules['ai.account'].account, 'apply_debit', apply_debit)

    asyncio.run(tm._report_to_billing_system())
    assert ('gpu_inference', 5.0) in debits and 'gpu_inference' in tm._debited

    # Every ms of that GPU was a caller's: the owner's line is now zero
    tm._attributed['tokens'] = 5.0
    fail['on'] = True
    asyncio.run(tm._report_to_billing_system())
    assert 'gpu_inference' in tm._debited, 'the failed zero write keeps the line eligible'

    fail['on'] = False
    asyncio.run(tm._report_to_billing_system())
    assert debits[-1] == ('gpu_inference', 0.0) and 'gpu_inference' not in tm._debited
    # Nothing left to replace: the next report writes no zero
    asyncio.run(tm._report_to_billing_system())
    assert debits[-1] == ('gpu_inference', 0.0) and len([d for d in debits if d == ('gpu_inference', 0.0)]) == 1


def test_gpu_no_org_can_be_charged_for_stays_on_the_private_owners_line(fake_psutil, monkeypatch):
    """Review item 7: the sink drops a tree's 3 GPU tokens for want of an org; the owner's gpu_inference line keeps them.

    Only usage actually posted comes off the owner's lines. On the code
    before, the dropped tokens still counted as attributed and came off the
    owner's line too: nobody paid for them.
    """
    tm, _ = _make_metrics(fake_psutil)
    tm.org_id, tm.user_id, tm.billing_run_id = 'org-1', 'user-1', 'run-1'
    tm.usage_sink = task_metrics.UsageSink(post=None)
    tm._attribute = lambda trace_id: task_metrics.TraceUsage(
        control_key='a',
        billing=SimpleNamespace(org_id='', user_id='user-a', team_id=''),
        address='dev.pipe.src',
        rung='me',
    )
    tm.set_service_up(True)
    tm.end_tree(1)
    tm.merge_subprocess_metrics(
        {
            'timers': {'gpu_compute': 600.0},
            'counters': {},
            'traces': {'1': {'timers': {'gpu_compute': 600.0}, 'counters': {}, 'closed': True}},
        }
    )
    assert 1 not in tm.traces and tm.usage_sink.pending == {}, 'final, and dropped: no org to charge'
    assert tm._attributed == {}

    debit = _report(tm, monkeypatch)
    lines = {call.kwargs['description']: call.kwargs['amount'] for call in debit.await_args_list}
    assert lines.get('gpu_inference') == pytest.approx(3.0)  # 600 ms x 0.005


# ---------------------------------------------------------------------------
# The engine's CPU as the server measures it (busy samples only), split on a shared engine
# ---------------------------------------------------------------------------


def _owned_by(control_key):
    """An attribution callback's answer: a fresh accumulator owned by ``control_key``."""
    return task_metrics.TraceUsage(
        control_key=control_key,
        billing=SimpleNamespace(org_id='org-1', user_id=f'user-{control_key}', team_id=''),
        address='dev.pipe.src',
        rung='public',
    )


def _unbounded(tm, *keys):
    """Give each control ample in-flight time, so the per-control bound never binds (the bound has its own tests)."""
    for key in keys:
        record = tm._in_flight.setdefault(key, task_metrics.InFlightTime())
        record.in_flight_ms = max(record.in_flight_ms, 1e12)


class _Posts(list):
    """Every usage post as ``(control_key, tokens, requests)``, and the CPU shares among them in ``shares``."""

    def __init__(self):
        super().__init__()
        self.shares = []

    def clear(self):
        super().clear()
        self.shares.clear()


def _engine_metrics(fake_psutil, owners, shared=True, start=True, seeded=True):
    """A TaskMetrics whose trees belong to ``owners[trace_id]``, recording every usage post.

    With ``start``, the pipeline is up and the first object's starting
    snapshot has arrived with no CPU before it; without, the test brings the
    pipeline up itself. Every control a tree is claimed for gets ample
    in-flight time (``_unbounded``), and a control whose tree's measured CPU
    (thread plus child) rises in a snapshot had a request in flight in that window
    (``_in_flight_for``): these tests are about the split, not the gate,
    which has its own tests driven through ``request_began`` /
    ``request_ended`` with the bound on: with ``seeded`` False nothing is
    seeded and the test drives every request itself.
    """
    tm, status = _make_metrics(fake_psutil)
    tm.org_id, tm.user_id, tm.team_id, tm.billing_run_id = 'org-1', 'user-1', '', 'run-1'
    tm.debit_remainder = not shared

    def attribute(trace_id):
        if trace_id not in owners:
            return None
        if seeded:
            _unbounded(tm, owners[trace_id])
        return _owned_by(owners[trace_id])

    tm._attribute = attribute
    if seeded:
        # The window's bound is lifted as the cumulative one is (_unbounded): a seeded request is in flight a
        # token 1 ms per window (_in_flight_for), and these tests are about the split
        tm._window_room = lambda key, in_flight_ms: float('inf')
    merge = tm.merge_subprocess_metrics
    cpu_seen = {}

    def merge_in_flight(snapshot):
        for raw_id, bucket in (snapshot.get('traces') or {}).items():
            # What the tree measured as the split weighs it: its thread and child figures, the valid ones
            cpu = task_metrics._cpu_weight(task_metrics._finite_figures(bucket.get('timers')))
            if cpu > cpu_seen.get(raw_id, 0.0):
                cpu_seen[raw_id] = cpu
                usage = tm._attribute(int(raw_id)) if tm._attribute is not None else None
                if usage is not None:
                    _in_flight_for(tm, **{usage.control_key: 1.0})
        merge(snapshot)

    if seeded:
        tm.merge_subprocess_metrics = merge_in_flight
    posts = _Posts()
    tm.usage_sink.post = lambda usage, tokens, requests=0: posts.append((usage.control_key, dict(tokens), requests))
    post_share = tm._post_cpu_share

    def share(control, ms, rate, requests=0, **of):
        posts.shares.append((control.attribution.control_key, ms * rate))
        post_share(control, ms, rate, requests, **of)

    tm._post_cpu_share = share
    if start:
        tm.set_service_up(True)
        tm.merge_subprocess_metrics(_snapshot(0.0, 0.0))
    return tm, status, posts


def _snapshot(busy_ms, children_ms, **traces):
    """A node-engine snapshot: the engine block and per-tree split timers (``t1=(thread, child, hold, closed)``)."""
    return {
        'timers': {},
        'counters': {},
        'engine': {'busy_cpu_ms': busy_ms, 'children_cpu_ms': children_ms},
        'traces': {
            name[1:]: {
                'timers': {'cpu_thread': thread, 'cpu_child': child, 'hold_time': hold},
                'counters': {},
                'closed': closed,
            }
            for name, (thread, child, hold, closed) in traces.items()
        },
    }


def _busy_cpu(tm, ms):
    """One busy sample: the server measured ``ms`` of the engine tree's CPU while a request was in flight."""
    tm._sample_cpu_ms = ms
    tm._in_flight_seen = True
    tm._accumulate_sample(0.25)


def _ended(tm, snapshot):
    """The server ends the binding of every tree the snapshot carries closed (R327), as an honest engine's close goes.

    The engine marks a tree's copy closed when its binding's close puts the
    pipe back; the server ends the binding when that close answers. The
    mark alone closes nothing, so a test whose trees close says both.
    """
    for raw_id, bucket in (snapshot.get('traces') or {}).items():
        if bucket.get('closed'):
            tm.end_tree(int(raw_id))
    return snapshot


def _window(tm, busy_ms, children_ms, **traces):
    """A window of work: the server's busy CPU so far, ``busy_ms + children_ms`` in all, and the snapshot of it.

    The two figures are cumulative, as the engine block's are: what the
    server measured since the previous call is booked as one busy sample
    (a figure lower than one before books nothing), and the snapshot
    carries the same figures in its engine block, as an honest engine
    reports them. A tree it carries closed had its binding ended by the
    server too (``_ended``).
    """
    total = busy_ms + children_ms
    seen = tm.__dict__.get('_test_cpu_seen', 0.0)
    if total > seen:
        _busy_cpu(tm, total - seen)
        tm._test_cpu_seen = total
    tm.merge_subprocess_metrics(_ended(tm, _snapshot(busy_ms, children_ms, **traces)))


def _in_flight_for(tm, **in_flight_ms):
    """Each control's in-flight milliseconds in the current window, as the server's records would show them."""
    for key, ms in in_flight_ms.items():
        record = tm._in_flight.setdefault(key, task_metrics.InFlightTime())
        record.window_ms += ms
        record.in_flight_ms = max(record.in_flight_ms, 1e12)


def _cpu_shares(posts):
    """The CPU shares the reports posted, by control, in tokens."""
    shares = {}
    for key, tokens in posts.shares:
        shares[key] = shares.get(key, 0.0) + tokens
    return shares


def _report(tm, monkeypatch):
    """Run one billing report with the ledger write recorded."""
    import sys

    debit = AsyncMock(return_value=True)
    monkeypatch.setattr(sys.modules['ai.account'].account, 'apply_debit', debit)
    asyncio.run(tm._report_to_billing_system())
    return debit


def test_a_shared_engines_cpu_is_split_by_its_requests_thread_cpu(fake_psutil, monkeypatch):
    """3 s of engine CPU, 0.2 s and 1.8 s measured on the requests' threads: 0.2 s and 1.8 s charged; 1 s is nobody's."""
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a', 2: 'b'})
    _window(tm, 3000.0, 0.0, t1=(200.0, 0.0, 12000.0, False), t2=(1800.0, 0.0, 6000.0, False))
    debit = _report(tm, monkeypatch)

    shares = _cpu_shares(posts)
    assert shares == pytest.approx({'a': 0.2, 'b': 1.8})  # 0.001 tokens per ms
    assert sum(shares.values()) == pytest.approx(2000.0 * 0.001)  # what the requests measured, never more
    debit.assert_not_awaited()


def test_a_long_steps_running_figure_weighs_in_every_window_and_its_close_adds_only_the_rest(fake_psutil, monkeypatch):
    """A's one long step beside B's short ones: given running figures, each window charges what each used in it.

    The engine's snapshots carry A's open tree with the CPU its running step
    used so far (12 s more each 15 s window), B's short requests closed (2.5 s
    each). Each window charges A its 12 s and B its 2.5 s, each control its
    own measured CPU; the 0.5 s no request measured is nobody's. A's close,
    3 s after its last running figure, adds those 3 s alone, never the whole
    step again. The engine sends such running figures since its thread table
    (rocketlib.process._THREADS); this pins the server's side of it.
    """
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a', 10: 'b', 11: 'b', 12: 'b'})
    per_window = []
    for window, short in enumerate((10, 11, 12), start=1):
        _window(
            tm, 15000.0 * window, 0.0, t1=(12000.0 * window, 0.0, 0.0, False), **{f't{short}': (2500.0, 0.0, 0.0, True)}
        )
        _report(tm, monkeypatch)
        per_window.append(_cpu_shares(posts))
        posts.clear()
    _window(tm, 48000.0, 0.0, t1=(39000.0, 0.0, 0.0, True))
    _report(tm, monkeypatch)
    last = _cpu_shares(posts)

    for shares in per_window:
        assert shares == pytest.approx({'a': 12.0, 'b': 2.5})
    assert last == pytest.approx({'a': 3.0})
    charged = sum(sum(shares.values()) for shares in per_window) + sum(last.values())
    assert charged == pytest.approx(39.0 + 3 * 2.5)  # each request's CPU once, nothing more


def test_a_long_steps_running_figure_is_charged_in_the_window_it_ran_in(fake_psutil, monkeypatch):
    """A long step beside a short caller held to 1 s: given A's running figure, A pays its 13 s in this window.

    A's step used 13 s of the 15 s window so far, B's short request 1 s,
    within its 1 s bound. Each pays its own measured CPU: A 13 s, B 1 s; the
    1 s no request measured is nobody's. With A's running step at 0, A would
    pay nothing in the window it used 13 s of.
    """
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a', 10: 'b'})
    tm._window_room = lambda key, in_flight_ms: 1000.0 if key == 'b' else float('inf')
    _window(tm, 15000.0, 0.0, t1=(13000.0, 0.0, 0.0, False), t10=(1000.0, 0.0, 0.0, True))
    _report(tm, monkeypatch)

    shares = _cpu_shares(posts)
    assert shares == pytest.approx({'a': 13.0, 'b': 1.0})
    assert sum(shares.values()) == pytest.approx(14.0)


def test_a_window_whose_split_fails_is_split_by_the_same_thread_cpu_when_retried(fake_psutil, monkeypatch):
    """CodeRabbit (#3750, R516's AMWDU): the split fails once after each control's thread CPU was read; the retry charges 0.2 / 1.8.

    On the code before, each control's ``seen`` was committed as its
    thread CPU was read, before the window was taken: the retry found no
    thread CPU in the window and split it by in-flight time instead, 1.5 /
    1.5 here (both had a request in flight), A paying 1.3 tokens more and B
    0.3 less than they measured.
    """
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a', 2: 'b'})
    _window(tm, 3000.0, 0.0, t1=(200.0, 0.0, 0.0, False), t2=(1800.0, 0.0, 0.0, False))
    note_health = tm._note_health
    calls = []

    def fails_once(deltas):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError('the health lines failed')
        note_health(deltas)

    tm._note_health = fails_once
    with pytest.raises(RuntimeError):
        tm._bill_cpu()
    assert _cpu_shares(posts) == {}  # nothing was charged by the failed split

    tm._bill_cpu()

    assert _cpu_shares(posts) == pytest.approx({'a': 0.2, 'b': 1.8})


def test_a_requests_own_children_are_charged_to_it_not_split_with_the_rest(fake_psutil, monkeypatch):
    """A and B each measure 100 ms on their threads and A's child 500 ms more, of a 700 ms engine: A pays 0.6 s, B 0.1 s.

    A's child figure weighs with its thread CPU: by thread CPU alone the two
    would pay 0.35 s each, B half of the program A's request started. The
    figures are weights only: the window's total is still the server's own
    busy + children.
    """
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a', 2: 'b'})
    _window(tm, 200.0, 500.0, t1=(100.0, 500.0, 0.0, False), t2=(100.0, 0.0, 0.0, False))
    _report(tm, monkeypatch)

    assert _cpu_shares(posts) == pytest.approx({'a': 0.6, 'b': 0.1})


def test_a_control_with_no_work_in_the_window_is_charged_nothing(fake_psutil, monkeypatch):
    """A worked in the first window only: of the second window's 1 s, B pays its own 500 ms and A nothing."""
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a', 2: 'b'})
    _window(tm, 1000.0, 0.0, t1=(100.0, 0.0, 0.0, True))
    _report(tm, monkeypatch)
    posts.clear()

    _window(tm, 2000.0, 0.0, t2=(500.0, 0.0, 0.0, False))
    _report(tm, monkeypatch)

    assert _cpu_shares(posts) == pytest.approx({'b': 0.5})


def test_in_flight_time_splits_when_no_request_measured_thread_cpu(fake_psutil, monkeypatch):
    """No thread CPU in the window: the server's in-flight ms, 1000 and 3000, split it 1:3.

    Converted: the fallback weight used to be the trees' in-process hold
    time, then the server's held-binding time; it is the server's own
    record of each control's requests in flight now, and a hold a tree
    reports (here the reverse, 3:1) moves nothing.
    """
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a', 2: 'b'})
    _window(tm, 400.0, 0.0, t1=(0.0, 0.0, 3000.0, False), t2=(0.0, 0.0, 1000.0, False))
    _in_flight_for(tm, a=1000.0, b=3000.0)
    _report(tm, monkeypatch)

    assert _cpu_shares(posts) == pytest.approx({'a': 0.1, 'b': 0.3})


def test_cpu_in_a_window_no_request_ran_in_is_charged_to_nobody(fake_psutil, monkeypatch):
    tm, _, posts = _engine_metrics(fake_psutil, {})
    _window(tm, 5000.0, 0.0)
    debit = _report(tm, monkeypatch)

    assert _cpu_shares(posts) == {}
    debit.assert_not_awaited()


def test_child_cpu_in_a_window_with_no_thread_cpu_is_paid_by_the_control_with_a_request_in_flight(
    fake_psutil, monkeypatch
):
    """A's request only ran a child process (0.5 s): no thread CPU, but A's request was in flight, so A pays the 0.5 s.

    A's child figure is its weight in the window, and A had a request in
    flight in it; a later window's callers never pay the earlier one.
    """
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a', 2: 'b'})
    _window(tm, 0.0, 500.0, t1=(0.0, 500.0, 0.0, False))
    _in_flight_for(tm, a=800.0)
    debit = _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'a': 0.5})
    debit.assert_not_awaited()
    posts.clear()

    # The next window's caller pays what it measured in its own window only: 100 of its 300 ms
    _window(tm, 300.0, 500.0, t1=(0.0, 500.0, 0.0, False), t2=(100.0, 0.0, 0.0, False))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'b': 0.1})


def test_a_private_engines_cpu_is_its_owners_and_memory_is_not_charged(fake_psutil, monkeypatch):
    """Busy 2 s + children 0.5 s on a private engine: 2.5 tokens on the owner's line; no memory line."""
    tm, status, posts = _engine_metrics(fake_psutil, {}, shared=False)
    status.tokens.cpu_utilization = 99.0  # the sampled figure: not what is billed
    status.tokens.cpu_memory = 7.0
    _window(tm, 2000.0, 500.0)
    debit = _report(tm, monkeypatch)

    lines = {call.kwargs['description']: call.kwargs['amount'] for call in debit.await_args_list}
    assert lines['cpu_utilization'] == pytest.approx(2.5)
    assert 'cpu_memory' not in lines
    assert _cpu_shares(posts) == {}


def test_an_engine_without_the_engine_block_is_billed_from_the_server_cpu(fake_psutil, monkeypatch):
    """Converted: an engine that sends no engine block used to keep the sampled figure; every engine is billed the same way now.

    The owner pays the 4 s of busy samples the server measured.
    """
    tm, _, _ = _engine_metrics(fake_psutil, {}, shared=False, start=False)
    tm.set_service_up(True)
    tm.merge_subprocess_metrics({'timers': {}, 'counters': {}, 'traces': {}})
    _busy_cpu(tm, 4000.0)
    debit = _report(tm, monkeypatch)

    lines = {call.kwargs['description']: call.kwargs['amount'] for call in debit.await_args_list}
    assert lines['cpu_utilization'] == 4.0


def test_the_tasks_tokens_show_what_the_reports_bill(fake_psutil, monkeypatch):
    """Private: the owner's engine CPU; shared: the callers' shares; no memory tokens either way.

    The report itself brings the tokens up to what it billed: the final report
    gets no later snapshot or sample to do it.
    """
    tm, status, _ = _engine_metrics(fake_psutil, {}, shared=False)
    tm._cpu_seconds, tm._memory_mb_seconds = 99.0, 99999.0  # the psutil sample: not billed
    _window(tm, 2000.0, 500.0)
    _report(tm, monkeypatch)
    assert status.tokens.cpu_utilization == pytest.approx(2.5)
    assert status.tokens.cpu_memory == 0.0
    assert status.tokens.total == pytest.approx(2.5)

    # Shared: A's 200 ms and B's 1800 ms of a 3 s window, what their requests measured
    tm, status, _ = _engine_metrics(fake_psutil, {1: 'a', 2: 'b'})
    _window(tm, 3000.0, 0.0, t1=(200.0, 0.0, 0.0, False), t2=(1800.0, 0.0, 0.0, False))
    _report(tm, monkeypatch)
    assert status.tokens.cpu_utilization == pytest.approx(2.0)


def test_a_requests_gpu_comes_off_the_owners_gpu_lines_not_its_cpu(fake_psutil, monkeypatch):
    """A request's GPU tokens come off the owner's GPU lines, never off its CPU line.

    Private engine, 2.5 s of CPU, and a request whose 600 ms of GPU (3 tokens)
    is on its own row already: the owner's CPU line keeps all 2.5 tokens and
    its GPU line drops to zero.
    """
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a'}, shared=False)
    _busy_cpu(tm, 2500.0)
    snapshot = _snapshot(2000.0, 500.0)
    snapshot['timers'] = {'gpu_compute': 600.0}
    snapshot['traces'] = {'1': {'timers': {'gpu_compute': 600.0}, 'counters': {}, 'closed': True}}
    tm.merge_subprocess_metrics(_ended(tm, snapshot))
    debit = _report(tm, monkeypatch)

    # 600 ms at 0.005 tokens/ms, on the request's row; requests are counted per binding, not per tree
    assert ('a', {'tokens': 3.0}, 0) in posts
    lines = {call.kwargs['description']: call.kwargs['amount'] for call in debit.await_args_list}
    assert lines == {'cpu_utilization': pytest.approx(2.5)}


def test_an_older_snapshot_never_takes_a_requests_figures_back(fake_psutil, monkeypatch):
    """Snapshots can arrive out of order: the split counts each ms of thread CPU once.

    A report runs between the older snapshot and the newer one: had the older
    one taken A's 500 ms down to 100, that report would lower A's baseline and
    the newer snapshot would give A a second share.
    """
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a', 2: 'b'})
    _window(tm, 1000.0, 0.0, t1=(500.0, 0.0, 0.0, False), t2=(500.0, 0.0, 0.0, False))
    _report(tm, monkeypatch)
    posts.clear()

    # An older snapshot of tree 1 arrives late, and a report runs before the next one
    _window(tm, 1000.0, 0.0, t1=(100.0, 0.0, 0.0, False))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == {}

    # Then the engine works for B only: B's 400 ms more of a 1 s window, A's 500 ms already counted
    _window(tm, 2000.0, 0.0, t1=(500.0, 0.0, 0.0, False), t2=(900.0, 0.0, 0.0, False))
    _report(tm, monkeypatch)

    assert _cpu_shares(posts) == pytest.approx({'b': 0.4})


@pytest.mark.parametrize('block', [(0.0, 0.0), (1e9, 1e9), (50.0, 0.0)], ids=['none', 'huge', 'low'])
def test_the_engine_block_charges_nothing_whatever_it_says(fake_psutil, monkeypatch, block):
    """The server measured 1 s of busy CPU, then 1 s more: A and then B pay their own 500 ms, whatever the engine block says.

    Converted: this pinned that an older snapshot never took the engine
    block's CPU back down, when the block was what was split. The block is
    reported from inside the engine process and feeds the health lines only
    now, so it cannot move a charge, up, down, or out of order.
    """
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a', 2: 'b'})
    _busy_cpu(tm, 1000.0)
    tm.merge_subprocess_metrics(_snapshot(*block, t1=(500.0, 0.0, 0.0, False)))
    tm.merge_subprocess_metrics(_snapshot(0.0, 0.0, t1=(0.0, 0.0, 0.0, False)))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'a': 0.5})
    posts.clear()

    _busy_cpu(tm, 1000.0)
    tm.merge_subprocess_metrics(_snapshot(*block, t1=(500.0, 0.0, 0.0, False), t2=(500.0, 0.0, 0.0, False)))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'b': 0.5})


def test_a_childs_cpu_is_split_in_the_window_the_server_measured_it_in(fake_psutil, monkeypatch):
    """A's child's 500 ms reaches A's figures a window before the server's own samples show the CPU.

    A's figure is weighed in the window it arrives in: A's 700 ms, scaled
    down to that window's 200 ms, pays 200 ms. In the window the server
    measured the child in (900 ms), B, the only request with measured CPU
    there, pays its own 400 ms; the child's 500 ms, measured on A's figures
    a window early, is charged to nobody. Nothing is carried between the
    windows, and nobody pays another request's CPU.
    """
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a', 2: 'b'})
    _window(tm, 200.0, 0.0, t1=(200.0, 500.0, 0.0, True))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'a': 0.2})
    posts.clear()

    # The engine's children total now shows the child; B ran 400 ms on its threads
    _window(tm, 600.0, 500.0, t2=(400.0, 0.0, 0.0, True))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'b': 0.4})


def test_a_child_figure_on_a_tree_not_yet_claimed_holds_its_share_for_its_claim(fake_psutil, monkeypatch):
    """X's tree 3 closes with a 500 ms child figure before its claim lands; the server measured the child's CPU too.

    X's tree weighs by its child CPU beside A's 200 ms of thread CPU: A pays
    its own 200 ms, and the 500 ms is reserved for X and posted when its
    claim lands. A's next window is its own 400 ms.
    """
    owners = {2: 'a'}
    tm, _, posts = _engine_metrics(fake_psutil, owners)
    _window(tm, 200.0, 500.0, t2=(200.0, 0.0, 0.0, False), t3=(0.0, 500.0, 0.0, True))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'a': 0.2})
    assert tm._reserved == pytest.approx({3: 500.0})
    posts.clear()

    owners[3] = 'x'  # the claim lands
    _window(tm, 600.0, 500.0, t2=(600.0, 0.0, 0.0, False))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'a': 0.4, 'x': 0.5})
    assert tm._reserved == {} and tm._weighed == {}


def test_an_open_trees_child_figure_holds_its_share_for_its_claim(fake_psutil, monkeypatch):
    """The same while the tree is still open: its child's 500 ms is held for X, and the 300 ms more is X's own.

    The first window: A pays its 200 ms, 500 ms is reserved for X's tree. The
    claim lands with the tree's last copy: X is posted the 500 ms, and in
    that window weighs by the 300 ms its child added beside A's 400 ms, of
    the 700 ms the server measured. What was weighed before the claim is
    never weighed again.
    """
    owners = {2: 'a'}
    tm, _, posts = _engine_metrics(fake_psutil, owners)
    _window(tm, 200.0, 500.0, t2=(200.0, 0.0, 0.0, False), t3=(0.0, 500.0, 0.0, False))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'a': 0.2})
    assert tm._reserved == pytest.approx({3: 500.0})
    posts.clear()

    owners[3] = 'x'
    _window(tm, 600.0, 800.0, t2=(600.0, 0.0, 0.0, False), t3=(0.0, 800.0, 0.0, True))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'a': 0.4, 'x': 0.8})
    assert tm._reserved == {} and tm._weighed == {}


def test_the_child_cpu_of_a_tree_given_up_is_charged_to_nobody(fake_psutil, monkeypatch):
    """The orphan's 500 ms child weighs in its own window beside A's 100 ms: A pays its 100 ms, 500 ms is held.

    Its grace lapsing gives the held 500 ms up to nobody: A pays its own
    100 ms of the next window and nothing of the orphan's child.
    """
    tm, _, posts = _engine_metrics(fake_psutil, {2: 'a'})
    _window(tm, 100.0, 500.0, t2=(100.0, 0.0, 0.0, False), t3=(0.0, 500.0, 0.0, True))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'a': 0.1})
    assert tm._reserved == pytest.approx({3: 500.0})
    posts.clear()

    bucket, arrived = tm._orphans[3]
    tm._orphans[3] = (bucket, arrived - task_metrics.CONST_ORPHAN_BUCKET_SECONDS - 1.0)  # its grace lapses
    _window(tm, 200.0, 500.0, t2=(200.0, 0.0, 0.0, False))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'a': 0.1})
    assert tm._reserved == {}


def test_the_final_report_charges_nobody_the_child_cpu_of_a_tree_still_unclaimed(fake_psutil, monkeypatch):
    """No claim can land after the engine's last report; the unclaimed tree's child CPU was held in its own window.

    A pays that window's 100 ms of its own, then the final report's 100 ms:
    the 500 ms held for the tree is charged to nobody at the end, never to A.
    """
    tm, _, posts = _engine_metrics(fake_psutil, {2: 'a'})
    _window(tm, 100.0, 500.0, t2=(100.0, 0.0, 0.0, False), t3=(0.0, 500.0, 0.0, True))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'a': 0.1})
    posts.clear()

    _window(tm, 200.0, 500.0, t2=(200.0, 0.0, 0.0, True))
    asyncio.run(tm.stop_monitoring())
    assert _cpu_shares(posts) == pytest.approx({'a': 0.1})
    assert tm._reserved == {}


def test_the_busy_cpu_of_a_tree_not_yet_claimed_waits_for_its_claim(fake_psutil, monkeypatch):
    """A measures 200 ms and X's unclaimed closed tree 500 ms of a 700 ms engine: A pays its 200 ms, X its 500 ms.

    X's busy CPU is held out of A's share until X's claim lands, then split
    with X's thread CPU as its weight; nothing is left carried.
    """
    owners = {1: 'a'}
    tm, _, posts = _engine_metrics(fake_psutil, owners)
    _window(tm, 700.0, 0.0, t1=(200.0, 0.0, 0.0, False), t2=(500.0, 0.0, 0.0, True))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'a': 0.2})
    posts.clear()

    owners[2] = 'x'  # the claim lands
    _window(tm, 700.0, 0.0, t1=(200.0, 0.0, 0.0, False))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'x': 0.5})
    assert tm._reserved == {} and tm._weighed == {}


def test_an_unclaimed_tree_weighs_in_the_split_of_the_window_it_ran_in(fake_psutil, monkeypatch):
    """1 s of busy CPU, 100 ms measured by A and 100 ms by X's unclaimed tree: each pays its own 100 ms.

    X's share is reserved in the window it ran in and posted when its claim
    lands, with no new work since: as if it had been claimed all along. The
    800 ms no request measured is nobody's.
    """
    owners = {1: 'a'}
    tm, _, posts = _engine_metrics(fake_psutil, owners)
    _window(tm, 1000.0, 0.0, t1=(100.0, 0.0, 0.0, False), t2=(100.0, 0.0, 0.0, True))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'a': 0.1})
    posts.clear()

    owners[2] = 'x'
    _window(tm, 1000.0, 0.0, t1=(100.0, 0.0, 0.0, False))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'x': 0.1})


def test_a_delayed_copy_claimed_late_never_lowers_what_was_weighed(fake_psutil, monkeypatch):
    """X's open tree is weighed at 500 ms unclaimed; a delayed copy showing 100 ms is the one its claim lands with.

    The 500 ms stays X's: A pays its own 400 ms, and when the newer copy
    shows X's 500 ms again it is not weighed a second time.
    """
    owners = {}
    tm, _, posts = _engine_metrics(fake_psutil, owners)
    _window(tm, 500.0, 0.0, t2=(500.0, 0.0, 0.0, False))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == {}

    owners.update({1: 'a', 2: 'x'})
    _window(tm, 900.0, 0.0, t1=(400.0, 0.0, 0.0, False), t2=(100.0, 0.0, 0.0, False))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'a': 0.4, 'x': 0.5})
    posts.clear()

    _window(tm, 1200.0, 0.0, t1=(700.0, 0.0, 0.0, False), t2=(500.0, 0.0, 0.0, False))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'a': 0.3})


def test_a_delayed_closed_copy_of_an_unclaimed_tree_never_lowers_what_it_holds(fake_psutil, monkeypatch):
    """X's closed tree is weighed at 500 ms unclaimed; a delayed closed copy showing 100 ms arrives before the claim.

    The tree's hold keeps its 500 ms, so its control's closed figures count
    the 500 ms its claim marked as seen: X's next tree's 400 ms weighs for
    X, and A pays only its own 400 ms of the 800 ms window.
    """
    owners = {1: 'a'}
    tm, _, posts = _engine_metrics(fake_psutil, owners)
    _window(tm, 600.0, 0.0, t1=(100.0, 0.0, 0.0, False), t2=(500.0, 0.0, 0.0, True))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'a': 0.1})
    posts.clear()

    # The delayed copy, built before the one above and sent after it
    _window(tm, 700.0, 0.0, t1=(200.0, 0.0, 0.0, False), t2=(100.0, 0.0, 0.0, True))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'a': 0.1})
    posts.clear()

    # The claim lands, with X's reserved 0.5; X's next tree and A each measure 400 ms more
    owners.update({2: 'x', 3: 'x'})
    _window(tm, 1500.0, 0.0, t1=(600.0, 0.0, 0.0, False), t3=(400.0, 0.0, 0.0, False))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'x': 0.9, 'a': 0.4})


def test_an_open_trees_busy_cpu_waits_for_its_claim(fake_psutil, monkeypatch):
    """The same while X's tree is open: its 500 ms, then 800 ms, of thread CPU is X's alone once claimed."""
    owners = {1: 'a'}
    tm, _, posts = _engine_metrics(fake_psutil, owners)
    _window(tm, 700.0, 0.0, t1=(200.0, 0.0, 0.0, False), t2=(500.0, 0.0, 0.0, False))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'a': 0.2})
    posts.clear()

    owners[2] = 'x'
    _window(tm, 1000.0, 0.0, t1=(200.0, 0.0, 0.0, False), t2=(800.0, 0.0, 0.0, True))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'x': 0.8})


def test_the_busy_cpu_held_for_a_tree_given_up_is_charged_to_nobody(fake_psutil, monkeypatch):
    """An orphan past its grace: the 500 ms of busy CPU held for it is charged to nobody, A pays only its own.

    Converted (review item 6): it used to go to the window's caller, A,
    who then paid 0.6 for the second window; the orphan may be another
    caller's tool call whose claim was lost.
    """
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a'})
    _window(tm, 600.0, 0.0, t1=(100.0, 0.0, 0.0, False), t2=(500.0, 0.0, 0.0, True))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'a': 0.1})
    posts.clear()

    bucket, arrived = tm._orphans[2]
    tm._orphans[2] = (bucket, arrived - task_metrics.CONST_ORPHAN_BUCKET_SECONDS - 1.0)  # its grace lapses
    _window(tm, 700.0, 0.0, t1=(200.0, 0.0, 0.0, False))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'a': 0.1})
    assert tm._reserved == {}


def test_the_final_report_charges_nobody_the_busy_cpu_held_for_trees_still_unclaimed(fake_psutil, monkeypatch):
    """Converted (review item 6): the 500 ms held for the unclaimed tree used to be A's at the end (0.6)."""
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a'})
    _window(tm, 600.0, 0.0, t1=(100.0, 0.0, 0.0, False), t2=(500.0, 0.0, 0.0, True))
    _report(tm, monkeypatch)
    posts.clear()

    _window(tm, 700.0, 0.0, t1=(200.0, 0.0, 0.0, True))
    asyncio.run(tm.stop_monitoring())
    assert _cpu_shares(posts) == pytest.approx({'a': 0.1})


def test_a_tree_given_up_is_charged_to_no_caller_of_its_window_or_a_later_one(fake_psutil, monkeypatch):
    """R97: A and the never-claimed S each measure 100 ms of 1 s; later only B works. Neither pays S's window.

    Converted (review item 6): A used to pay S's 500 ms when it was given up.
    """
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a', 3: 'b'})
    _window(tm, 1000.0, 0.0, t1=(100.0, 0.0, 0.0, True), t2=(100.0, 0.0, 0.0, True))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'a': 0.1})  # its own 100 ms
    posts.clear()

    # S's grace lapses; B's request is the only one of the next window
    bucket, arrived = tm._orphans[2]
    tm._orphans[2] = (bucket, arrived - task_metrics.CONST_ORPHAN_BUCKET_SECONDS - 1.0)
    _window(tm, 1100.0, 0.0, t3=(100.0, 0.0, 0.0, True))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'b': 0.1})


@pytest.mark.parametrize('claimed_first', [False, True], ids=['claim_after_report', 'claim_before_report'])
def test_who_pays_for_a_tree_given_up_does_not_depend_on_when_a_claim_lands(fake_psutil, monkeypatch, claimed_first):
    """CodeRabbit on #3606: A, B and the never-claimed S each measure 100 ms of a 900 ms window: A and B pay 100 each.

    S's 100 ms and the 600 ms no request measured are charged to nobody,
    whether B's claim lands before the report or after it.
    """
    owners = {1: 'a'}
    tm, _, posts = _engine_metrics(fake_psutil, owners)
    if claimed_first:
        owners[2] = 'b'
    _window(tm, 900.0, 0.0, t1=(100.0, 0.0, 0.0, True), t2=(100.0, 0.0, 0.0, True), t3=(100.0, 0.0, 0.0, True))
    _report(tm, monkeypatch)

    # B's claim lands (if it had not), and S's grace lapses
    owners[2] = 'b'
    bucket, arrived = tm._orphans[3]
    tm._orphans[3] = (bucket, arrived - task_metrics.CONST_ORPHAN_BUCKET_SECONDS - 1.0)
    _window(tm, 900.0, 0.0)
    _report(tm, monkeypatch)

    assert _cpu_shares(posts) == pytest.approx({'a': 0.1, 'b': 0.1})
    assert tm._reserved == {}


def _lapse(tm, trace_id):
    """The orphan's grace lapses: the next report gives it up."""
    bucket, arrived = tm._orphans[trace_id]
    tm._orphans[trace_id] = (bucket, arrived - task_metrics.CONST_ORPHAN_BUCKET_SECONDS - 1.0)


def test_a_tree_given_up_beside_a_co_tree_claimed_after_the_report_is_charged_to_nobody(fake_psutil, monkeypatch):
    """Status on #3606: A, S1 (claimed by X after the report) and S2 (given up) each 100 ms of 1.5 s: A and X 100 each.

    S2's 100 ms and the 1.2 s no request measured are charged to nobody.
    """
    owners = {1: 'a'}
    tm, _, posts = _engine_metrics(fake_psutil, owners)
    _window(tm, 1500.0, 0.0, t1=(100.0, 0.0, 0.0, True), t2=(100.0, 0.0, 0.0, True), t3=(100.0, 0.0, 0.0, True))
    _report(tm, monkeypatch)
    assert sorted(tm._reserved) == [2, 3]

    owners[2] = 'x'
    _lapse(tm, 3)
    _window(tm, 1500.0, 0.0)
    _report(tm, monkeypatch)

    assert _cpu_shares(posts) == pytest.approx({'a': 0.1, 'x': 0.1})
    assert tm._reserved == {}


def test_a_tree_given_up_beside_only_a_co_tree_is_not_charged_to_that_co_trees_claimer(fake_psutil, monkeypatch):
    """Status on #3606: only S1 (later X's) and S2 (given up) ran in a 1 s window; X pays its own 100 ms, D its own 100 ms.

    S2's 100 ms and the 800 ms no request measured are charged to nobody.
    """
    owners = {4: 'd'}
    tm, _, posts = _engine_metrics(fake_psutil, owners)
    _window(tm, 1000.0, 0.0, t2=(100.0, 0.0, 0.0, True), t3=(100.0, 0.0, 0.0, True))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == {}

    owners[2] = 'x'
    _lapse(tm, 3)
    _window(tm, 1100.0, 0.0, t4=(100.0, 0.0, 0.0, True))
    _report(tm, monkeypatch)

    # Nothing is charged to a party that was not the tree's
    assert _cpu_shares(posts) == pytest.approx({'x': 0.1, 'd': 0.1})


def test_a_control_that_released_the_engine_pays_nothing_for_a_tree_given_up_later(fake_psutil, monkeypatch):
    """A ended while S was still unclaimed: A's entry goes at the next report, and S given up later charges A nothing.

    Converted (review item 6): A's entry used to survive the prune while
    S's window named it, then pay S's 500 ms (1.0 in all).
    """
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a'})
    _window(tm, 1000.0, 0.0, t1=(100.0, 0.0, 0.0, True), t2=(100.0, 0.0, 0.0, True))
    _report(tm, monkeypatch)
    tm.release_control('a')
    _window(tm, 1000.0, 0.0)
    _report(tm, monkeypatch)
    assert 'a' not in tm._controls

    _lapse(tm, 2)
    _window(tm, 1000.0, 0.0)
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'a': 0.1})  # its own 100 ms of the first window
    assert 'a' not in tm._controls and tm._reserved == {}


def test_a_tree_given_up_before_its_window_is_split_still_weighs_there_charged_to_nobody(fake_psutil, monkeypatch):
    """S, never claimed, measures 100 ms beside A's 100 ms of a 1 s window, then 200 ms more beside A's 100 ms of 150 ms.

    S's grace lapses before the second window is split (a late report, or
    a slow ledger): the 200 ms it measured there still weighs, so the
    window's 300 ms of weight is scaled down to its 150 ms: A pays
    100 * 150/300 = 50 ms and S's 100 ms is charged to nobody. Left out of
    the split, S would let A's 100 ms weigh alone and A would pay 100 ms,
    S's share with its own.
    """
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a'})
    _window(tm, 1000.0, 0.0, t1=(100.0, 0.0, 0.0, False), t2=(100.0, 0.0, 0.0, False))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'a': 0.1})
    posts.clear()

    # S's last copy arrives closed and waits for a claim that never lands; its grace lapses inside the window
    _window(tm, 1150.0, 0.0, t1=(200.0, 0.0, 0.0, False), t2=(300.0, 0.0, 0.0, True))
    _lapse(tm, 2)
    _window(tm, 1150.0, 0.0, t1=(200.0, 0.0, 0.0, False))
    assert 2 not in tm._orphans
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'a': 0.05})
    assert tm._reserved == {}

    # The weight belongs to that window alone: the next one charges A its own 100 ms, all of it
    posts.clear()
    _window(tm, 1250.0, 0.0, t1=(300.0, 0.0, 0.0, False))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'a': 0.1})


def test_the_engines_end_weighs_an_unclaimed_trees_last_cpu_charged_to_nobody(fake_psutil, monkeypatch):
    """At the engine's end S is still unclaimed, with 200 ms measured since its last split beside A's 100 ms of 300 ms.

    A pays its own 100 ms and S's 200 ms is charged to nobody. On the code
    before, the end gave S up before the final split, and A paid all 300 ms.
    """
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a'})
    _window(tm, 200.0, 0.0, t1=(100.0, 0.0, 0.0, False), t2=(100.0, 0.0, 0.0, False))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'a': 0.1})
    posts.clear()

    _window(tm, 500.0, 0.0, t1=(200.0, 0.0, 0.0, True), t2=(300.0, 0.0, 0.0, False))
    asyncio.run(tm.stop_monitoring())
    assert _cpu_shares(posts) == pytest.approx({'a': 0.1})
    assert tm._reserved == {}


def test_a_given_up_trees_share_never_moves_onto_a_caller_held_to_its_window_bound(fake_psutil, monkeypatch):
    """A, B and S (given up before the split) each measure 100 ms of a 150 ms window; A's window bound is 30 ms.

    The 300 ms of weight is scaled down to the window's 150 ms: each weighs
    50 ms. A keeps 30 ms; its 20 ms over is charged to nobody, never moved
    onto B, who pays its own 50 ms. S's 50 ms goes to nobody and moves onto
    neither, so the window charges 80 ms of the 150 ms it measured. On the
    code before, A's 20 ms over went to B, who paid 70 ms.
    """
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a', 2: 'b'})
    tm._window_room = lambda key, in_flight_ms: 30.0 if key == 'a' else float('inf')
    _window(tm, 150.0, 0.0, t1=(100.0, 0.0, 0.0, False), t2=(100.0, 0.0, 0.0, False), t3=(100.0, 0.0, 0.0, True))
    _lapse(tm, 3)
    _window(tm, 150.0, 0.0, t1=(100.0, 0.0, 0.0, False), t2=(100.0, 0.0, 0.0, False))
    assert 3 not in tm._orphans
    _report(tm, monkeypatch)
    shares = _cpu_shares(posts)
    assert shares == pytest.approx({'a': 0.03, 'b': 0.05})
    assert sum(shares.values()) <= 0.15
    assert tm._reserved == {}


def test_a_long_open_unclaimed_tree_holds_one_figure_and_is_charged_to_nobody(fake_psutil, monkeypatch):
    """R238: an unclaimed tree open for many reports beside one caller holds one reserved figure, not one per report.

    Converted (review item 6): at the engine's end A used to pay S's share
    too, as the engine's own work; S may be another caller's, so nobody
    pays it.
    """
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a'})
    for n in range(1, 51):
        _window(tm, 1000.0 * n, 0.0, t1=(100.0 * n, 0.0, 0.0, False), t2=(100.0 * n, 0.0, 0.0, False))
        _report(tm, monkeypatch)
    assert tm._reserved == {2: pytest.approx(5000.0)}  # S's 100 ms of each of 50 windows

    # A paid its own 100 ms of each window as it went
    assert _cpu_shares(posts) == pytest.approx({'a': 5.0})
    posts.clear()
    _window(tm, 50000.0, 0.0, t1=(5000.0, 0.0, 0.0, True))
    asyncio.run(tm.stop_monitoring())
    assert _cpu_shares(posts) == {}
    assert tm._reserved == {}


def test_a_tool_call_whose_claim_never_lands_is_charged_to_no_other_caller(fake_psutil, monkeypatch):
    """Review item 6: X's tool call (tree 2) never gets its claim; A, the only other caller in its window, pays its own share alone.

    1 s busy: A measures 100 ms and the tool call 300 ms of thread CPU. A
    pays its own 100 ms; the tool call's 300 ms is reserved, and when its
    grace lapses, and again at the engine's end, it is charged to nobody.
    On the code before review item 6, A paid the reserved share when the
    tree was given up, within its bound: one caller charged for another
    caller's tool call.
    """
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a'})
    _window(tm, 1000.0, 0.0, t1=(100.0, 0.0, 0.0, False), t2=(300.0, 0.0, 0.0, True))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'a': 0.1})
    assert tm._reserved == {2: pytest.approx(300.0)}

    _lapse(tm, 2)
    _window(tm, 1000.0, 0.0)
    _report(tm, monkeypatch)
    asyncio.run(tm.stop_monitoring())

    assert _cpu_shares(posts) == pytest.approx({'a': 0.1})
    assert tm._reserved == {}


def test_a_late_copy_of_a_tree_given_up_is_never_billed_again(fake_psutil, monkeypatch):
    """S's closed bucket arrives again after it was given up; A pays its own 400 ms, once.

    S's 500 ms of child CPU was held for it in its window and charged to
    nobody when it was given up; its late copy opens nothing and weighs nothing.
    """
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a'})
    _window(tm, 100.0, 500.0, t1=(100.0, 0.0, 0.0, False), t2=(0.0, 500.0, 0.0, True))
    _report(tm, monkeypatch)
    _lapse(tm, 2)
    _window(tm, 200.0, 500.0, t1=(200.0, 0.0, 0.0, False))
    _report(tm, monkeypatch)

    # The late copy, then more of A's work
    _window(tm, 300.0, 500.0, t1=(300.0, 0.0, 0.0, False), t2=(0.0, 500.0, 0.0, True))
    _report(tm, monkeypatch)
    assert 2 not in tm._orphans
    _window(tm, 400.0, 500.0, t1=(400.0, 0.0, 0.0, False))
    _report(tm, monkeypatch)

    assert _cpu_shares(posts) == pytest.approx({'a': 0.4})
    assert tm._reserved == {}


def test_a_tree_given_up_whose_windows_had_no_caller_is_charged_to_nobody(fake_psutil, monkeypatch):
    """R97: S runs alone for two windows and is never claimed; C, in a later window, pays only its own 100 ms."""
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'c'})
    _window(tm, 1000.0, 400.0, t2=(100.0, 400.0, 0.0, False))
    _report(tm, monkeypatch)
    _window(tm, 2000.0, 400.0, t2=(200.0, 400.0, 0.0, True))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == {}

    # S's grace lapses; C's request is the only one of the next window, with no CPU of S's in it
    bucket, arrived = tm._orphans[2]
    tm._orphans[2] = (bucket, arrived - task_metrics.CONST_ORPHAN_BUCKET_SECONDS - 1.0)
    _window(tm, 2100.0, 400.0, t1=(100.0, 0.0, 0.0, False))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'c': 0.1})


def test_the_tasks_shared_cpu_tokens_keep_the_rate_each_share_was_posted_at(fake_psutil, monkeypatch):
    """A's own 100 ms of each window, at 0.001 tokens/ms then 0.002: A was posted 0.1 + 0.2 = 0.3, and the task shows 0.3, not 0.4."""
    import sys

    tm, status, posts = _engine_metrics(fake_psutil, {1: 'a'})
    _window(tm, 1000.0, 0.0, t1=(100.0, 0.0, 0.0, False))
    _report(tm, monkeypatch)
    rates = {**_TEST_BILLING_RATES, 'cpu_compute': 0.002}
    monkeypatch.setattr(sys.modules['ai.account'].account.get_billing_rates, 'return_value', rates)
    _window(tm, 2000.0, 0.0, t1=(200.0, 0.0, 0.0, False))
    _report(tm, monkeypatch)

    assert _cpu_shares(posts) == pytest.approx({'a': 0.3})
    assert status.tokens.cpu_utilization == pytest.approx(0.3)


def test_a_late_open_copy_of_a_closed_tree_never_opens_it_again(fake_psutil, monkeypatch):
    """A snapshot built before tree 1 closed and sent after the closing one: A's split counts its final 500 ms once."""
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a', 2: 'b'})
    _window(tm, 1000.0, 0.0, t1=(500.0, 0.0, 0.0, True), t2=(500.0, 0.0, 0.0, False))
    _window(tm, 1000.0, 0.0, t1=(300.0, 0.0, 0.0, False))
    _report(tm, monkeypatch)

    assert 1 not in tm.traces
    assert _cpu_shares(posts) == pytest.approx({'a': 0.5, 'b': 0.5})


def test_a_closed_tree_is_forgotten_after_its_window(fake_psutil, monkeypatch):
    """The closed trees are remembered for CONST_CLOSED_TREE_SECONDS, not for the engine's life."""
    tm, _, _ = _engine_metrics(fake_psutil, {1: 'a', 2: 'a'})
    now = [1000.0]
    monkeypatch.setattr(task_metrics.time, 'time', lambda: now[0])
    tm.merge_subprocess_metrics(_ended(tm, _snapshot(0.0, 0.0, t1=(0.0, 0.0, 0.0, True))))  # tree 1 closes
    now[0] += task_metrics.CONST_CLOSED_TREE_SECONDS
    tm.merge_subprocess_metrics(_ended(tm, _snapshot(0.0, 0.0, t2=(0.0, 0.0, 0.0, True))))  # then tree 2

    assert tm._closed_trees == {2}


# ---------------------------------------------------------------------------
# R327: a tree is final when the server ends its binding, never on the snapshot's own mark
# ---------------------------------------------------------------------------


def _gpu_copy(trace_id, gpu_ms, closed):
    """A snapshot carrying one tree's copy with ``gpu_ms`` of GPU, marked closed or not."""
    snapshot = _snapshot(0.0, 0.0)
    snapshot['traces'] = {str(trace_id): {'timers': {'gpu_compute': gpu_ms}, 'counters': {}, 'closed': closed}}
    return snapshot


@pytest.mark.parametrize('shared', [True, False], ids=['shared', 'private'])
def test_a_forged_closed_mark_closes_nothing(fake_psutil, monkeypatch, shared):
    """A node marks A's tree closed mid-request (R299): nothing is posted, and A's later GPU still counts, once.

    A's copy arrives marked closed with 600 ms of GPU while the server has
    not ended A's binding: the tree stays open and takes the next copy's
    800 ms. The server's end then waits for the engine's own last copy (the
    forged mark was not it), and A is charged the 800 ms (4 tokens), once.
    On the code before, the forged mark posted 3 tokens at once and dropped
    the tree, so the later 200 ms was never charged.
    """
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a'}, shared=shared)
    tm.merge_subprocess_metrics(_gpu_copy(1, 600.0, closed=True))
    assert posts == [] and 1 in tm.traces

    tm.merge_subprocess_metrics(_gpu_copy(1, 800.0, closed=False))  # the request goes on
    tm.end_tree(1)  # the server ends its binding
    assert posts == [] and 1 in tm.traces
    tm.merge_subprocess_metrics(_gpu_copy(1, 800.0, closed=True))  # the engine's own close
    assert posts == [('a', {'tokens': 4.0}, 0)] and 1 not in tm.traces

    # Its end again is nothing more, and so is a copy that adds nothing
    tm.end_tree(1)
    tm.merge_subprocess_metrics(_gpu_copy(1, 800.0, closed=True))
    assert posts == [('a', {'tokens': 4.0}, 0)]

    # Converted (review item 5): a later copy with more on it is booked for
    # what it adds, to the same caller, once (the engine never sends a tree
    # after its last copy, so this one is node code's, which could raise the
    # tree's own figures before the end as well). It used to be ignored
    tm.merge_subprocess_metrics(_gpu_copy(1, 900.0, closed=True))
    tm.merge_subprocess_metrics(_gpu_copy(1, 900.0, closed=True))
    assert posts == [('a', {'tokens': 4.0}, 0), ('a', {'tokens': 0.5}, 0)]


@pytest.mark.parametrize('shared', [True, False], ids=['shared', 'private'])
def test_a_mark_forged_before_the_end_drops_nothing_the_engines_last_copy_adds(fake_psutil, monkeypatch, shared):
    """Review item 5 (R327): a node marks A's tree closed before inference; the server's end comes before the engine's last copy.

    The forged copy (600 ms of GPU) is the tree's latest when the end
    arrives, so the tree is final at 3 tokens. The engine's own last copy
    (800 ms) arrives after: its 200 ms more are booked to A, 1 token, once;
    an older copy built before it adds nothing. On the code before, the
    last copy was ignored as a copy of a closed tree: the 200 ms booked
    between the forged mark and the end were charged to nobody.
    """
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a'}, shared=shared)
    tm.merge_subprocess_metrics(_gpu_copy(1, 600.0, closed=True))  # forged
    tm.end_tree(1)
    assert posts == [('a', {'tokens': 3.0}, 0)] and 1 not in tm.traces

    tm.merge_subprocess_metrics(_gpu_copy(1, 800.0, closed=True))  # the engine's own last copy
    tm.merge_subprocess_metrics(_gpu_copy(1, 800.0, closed=True))  # the same again
    tm.merge_subprocess_metrics(_gpu_copy(1, 700.0, closed=False))  # an older copy, sent late
    assert posts == [('a', {'tokens': 3.0}, 0), ('a', {'tokens': 1.0}, 0)]
    assert 1 not in tm.traces, 'never opened again'
    if not shared:
        # On a private engine the 4 tokens posted to A come off the owner's GPU line
        assert tm._attributed == {'tokens': pytest.approx(4.0)}


def test_the_servers_end_waits_for_the_engines_last_copy_of_the_tree(fake_psutil, monkeypatch):
    """The server ends A's binding before the engine's last copy arrives: the tree is final with that copy, not before.

    An open copy (200 ms) after the end posts nothing; the copy the engine
    marks closed (600 ms) makes it final: A is charged 3 tokens, once.
    """
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a'})
    tm.end_tree(1)
    tm.merge_subprocess_metrics(_gpu_copy(1, 200.0, closed=False))
    assert posts == [] and 1 in tm.traces

    tm.merge_subprocess_metrics(_gpu_copy(1, 600.0, closed=True))
    assert posts == [('a', {'tokens': 3.0}, 0)] and 1 not in tm.traces


def test_a_tree_the_server_ended_is_final_once_its_wait_is_over(fake_psutil, monkeypatch):
    """No closed copy comes (a node's thread still holds the tree): the report after the wait takes it final as it is.

    The wait runs from the end or from the tree's last copy, whichever is
    later, so a copy arriving meanwhile pushes it back.
    """
    now = [1000.0]
    monkeypatch.setattr(task_metrics.time, 'time', lambda: now[0])
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a'})
    tm.merge_subprocess_metrics(_gpu_copy(1, 200.0, closed=False))
    tm.end_tree(1)
    now[0] += task_metrics.CONST_ENDED_TREE_SECONDS - 1.0
    tm.merge_subprocess_metrics(_gpu_copy(1, 400.0, closed=False))  # a copy: the wait starts again
    now[0] += task_metrics.CONST_ENDED_TREE_SECONDS - 1.0
    _report(tm, monkeypatch)
    assert [post for post in posts if post[1]] == []

    now[0] += 1.0
    _report(tm, monkeypatch)
    assert ('a', {'tokens': 2.0}, 0) in posts and 1 not in tm.traces


def test_the_engines_end_makes_every_claimed_tree_final(fake_psutil, monkeypatch):
    """A tree still open when the engine ends (it stopped under the request) is final then: its GPU is charged.

    On the code before, only a copy marked closed was ever posted, so this
    tree's 3 tokens were charged to nobody.
    """
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a'})
    tm.merge_subprocess_metrics(_gpu_copy(1, 600.0, closed=False))  # no last copy, binding never ended
    monkeypatch.setattr(sys.modules['ai.account'].account, 'apply_debit', AsyncMock(return_value=True))
    asyncio.run(tm.stop_monitoring())

    assert ('a', {'tokens': 3.0}, 0) in posts and tm.traces == {}


def test_a_failure_finalizing_a_tree_at_its_bindings_end_is_logged_never_raised_into_the_close(
    fake_psutil, monkeypatch
):
    """CodeRabbit (#3750): the rates cannot be read when the server ends a binding whose last copy is in.

    ``end_tree`` runs inside ``TaskEngine.end_binding``: on the code before,
    the failure raised out of it and cut that close short (its handles'
    release never scheduled).
    """
    errors = []
    monkeypatch.setattr(task_metrics, 'error', errors.append)
    tm, _, _ = _engine_metrics(fake_psutil, {1: 'a'})
    tm.merge_subprocess_metrics(_gpu_copy(1, 600.0, closed=True))  # its last copy is in; the binding not ended yet
    assert 1 in tm.traces and 1 in tm._engine_final
    monkeypatch.setattr(
        sys.modules['ai.account'].account, 'get_billing_rates', MagicMock(side_effect=RuntimeError('rates unreachable'))
    )

    tm.end_tree(1)

    assert len(errors) == 1 and 'request tree 1' in errors[0] and 'rates unreachable' in errors[0]


def test_an_end_for_a_tree_never_seen_is_forgotten_after_the_wait(fake_psutil, monkeypatch):
    """A binding whose tree booked nothing: its end is kept for the wait, then forgotten (no entry per binding for the engine's life)."""
    now = [1000.0]
    monkeypatch.setattr(task_metrics.time, 'time', lambda: now[0])
    tm, _, posts = _engine_metrics(fake_psutil, {})
    tm.end_tree(5)
    assert 5 in tm._ending
    now[0] += task_metrics.CONST_ENDED_TREE_SECONDS
    _report(tm, monkeypatch)
    assert tm._ending == {} and posts == []


def test_a_report_walks_the_open_trees_once_whatever_the_number_of_controls(fake_psutil, monkeypatch):
    """The open trees are summed per control in one pass, not once per control."""
    owners = {n: f'c{n}' for n in range(1, 6)}
    tm, _, posts = _engine_metrics(fake_psutil, owners)
    _window(tm, 1000.0, 0.0, **{f't{n}': (100.0, 0.0, 0.0, n > 3) for n in owners})
    walks = []

    class _Traces(dict):
        def values(self):
            walks.append(1)
            return super().values()

    tm.traces = _Traces(tm.traces)
    _report(tm, monkeypatch)

    assert len(walks) == 1
    assert _cpu_shares(posts) == pytest.approx({key: 0.1 for key in owners.values()})  # each its own 100 ms


def test_a_dip_in_the_engine_blocks_children_total_is_never_counted_twice_and_bills_nothing(fake_psutil, monkeypatch):
    """Children 2000 → 1800 (a child between reads) → 2200: the health lines read 2200 ms in all, not 2600.

    Converted: the engine block used to be the owner's CPU; it is a
    diagnostic now, so the owner is charged nothing for it, and the dip is
    still never counted twice by the health lines.
    """
    tm, _, _ = _engine_metrics(fake_psutil, {}, shared=False)
    lines = _ops_lines(tm)
    for children in (2000.0, 1800.0, 2200.0):
        tm.merge_subprocess_metrics(_snapshot(0.0, children))
        _report(tm, monkeypatch)
    assert tm._owner_cpu_ms == 0.0
    assert tm._seen_children_ms == pytest.approx(2200.0)
    assert [body['engineCpuMs'] for _, body in lines] == [2000.0]  # 2000, then 0, then 200: one line over the floor


def test_a_shared_engines_status_shows_the_viewers_own_share(fake_psutil, monkeypatch):
    """R107: each control's status shows what it was charged (its GPU, its CPU share), not the sum.

    Converted: A's tree's 200 ms of GPU, booked on A's own request's
    context, used to charge nothing on a shared engine; it charges A now,
    and shows on A alone.
    """
    tm, status, posts = _engine_metrics(fake_psutil, {1: 'a', 2: 'b'})
    _busy_cpu(tm, 1000.0)
    snapshot = _snapshot(1000.0, 0.0, t1=(200.0, 0.0, 0.0, True), t2=(800.0, 0.0, 0.0, False))
    snapshot['traces']['1']['timers']['gpu_compute'] = 200.0  # its own request's GPU: charged to A
    tm.merge_subprocess_metrics(_ended(tm, snapshot))
    _report(tm, monkeypatch)

    assert ('a', {'tokens': 1.0}, 0) in posts  # the closed tree's GPU, counting no request
    a, b = tm.control_tokens('a'), tm.control_tokens('b')
    assert a['cpu_utilization'] == pytest.approx(0.2) and a['gpu_inference'] == pytest.approx(1.0)
    assert a['total'] == pytest.approx(1.2)
    assert b['cpu_utilization'] == pytest.approx(0.8) and b['gpu_inference'] == 0.0 and b['total'] == pytest.approx(0.8)
    assert status.tokens.cpu_utilization == pytest.approx(1.0)  # the engine's own view: the sum
    assert tm.control_tokens('nobody') is None


def test_a_share_whose_control_has_no_org_is_not_in_the_tasks_tokens(fake_psutil, monkeypatch):
    """R107, N2: the sink drops a share with no org to charge; the task's tokens and that control's status leave it out."""
    tm, status, _ = _engine_metrics(fake_psutil, {})
    tm.usage_sink = task_metrics.UsageSink(post=AsyncMock())
    orgless = task_metrics.TraceUsage(control_key='b', billing=SimpleNamespace(org_id='', user_id='u-b', team_id=''))
    tm._attribute = lambda trace_id: {1: _owned_by('a'), 2: orgless}.get(trace_id)
    _unbounded(tm, 'a', 'b')
    _window(tm, 1000.0, 0.0, t1=(500.0, 0.0, 0.0, False), t2=(500.0, 0.0, 0.0, False))
    _report(tm, monkeypatch)

    (pending,) = tm.usage_sink.pending.values()  # only A's share reached a row
    assert pending['row']['user_id'] == 'user-a' and pending['amount'] == pytest.approx(0.5)
    assert status.tokens.cpu_utilization == pytest.approx(0.5)  # B's 0.5 was charged to nobody
    assert tm.control_tokens('b')['total'] == 0.0


def test_a_control_that_released_the_engine_is_forgotten_once_its_usage_is_posted(fake_psutil, monkeypatch):
    """A long-lived shared engine keeps no entry per caller it ever served; a control still holding it keeps its own."""
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a', 2: 'b', 3: 'a'})
    _window(tm, 1000.0, 0.0, t1=(500.0, 0.0, 0.0, False), t2=(500.0, 0.0, 0.0, True))
    tm.release_control('a')  # its tree 1 is still open
    tm.release_control('b')  # its tree closed; its last window is not split yet
    _report(tm, monkeypatch)

    assert set(tm._controls) == {'a'}  # B's share is posted, then B goes; A's tree is open
    assert _cpu_shares(posts) == pytest.approx({'a': 0.5, 'b': 0.5})
    _window(tm, 1500.0, 0.0, t1=(700.0, 0.0, 0.0, True))
    _report(tm, monkeypatch)
    assert tm._controls == {}

    # A claim that lands late for a control that ended is posted, and its entry goes with the next report
    _window(tm, 1500.0, 0.0, t3=(10.0, 0.0, 0.0, True))
    assert 'a' in tm._controls and tm._controls['a'].ended
    _report(tm, monkeypatch)
    assert tm._controls == {}


def test_a_control_that_holds_the_engine_again_keeps_its_entry(fake_psutil, monkeypatch):
    tm, _, _ = _engine_metrics(fake_psutil, {1: 'a'})
    _window(tm, 1000.0, 0.0, t1=(500.0, 0.0, 0.0, True))
    tm.release_control('a')
    tm.hold_control('a')
    _report(tm, monkeypatch)

    # Its own 500 ms of the 1 s window
    assert set(tm._controls) == {'a'} and tm.control_tokens('a')['cpu_utilization'] == pytest.approx(0.5)


def test_a_share_posted_with_no_request_leaves_the_request_count_alone():
    sink = task_metrics.UsageSink(post=AsyncMock())
    usage = _owned_by('a')
    sink.post(usage, {'tokens': 1.0}, requests=1)
    sink.post(usage, {'tokens': 2.0}, requests=0)
    (pending,) = sink.pending.values()
    assert pending['amount'] == pytest.approx(3.0) and pending['request_count'] == 1


def test_every_controls_share_is_read_after_the_final_report(fake_psutil, monkeypatch):
    """R234: once stop_monitoring's final report is through, all_control_tokens holds each control's last share."""
    tm, _, _ = _engine_metrics(fake_psutil, {1: 'a', 2: 'b'})
    _window(tm, 1000.0, 0.0, t1=(200.0, 0.0, 0.0, True), t2=(800.0, 0.0, 0.0, False))
    monkeypatch.setattr(sys.modules['ai.account'].account, 'apply_debit', AsyncMock(return_value=True))
    asyncio.run(tm.stop_monitoring())

    shares = tm.all_control_tokens()
    assert set(shares) == {'a', 'b'} and shares['a'] == tm.control_tokens('a')
    assert shares['a']['cpu_utilization'] == pytest.approx(0.2) and shares['b']['cpu_utilization'] == pytest.approx(0.8)


# ---------------------------------------------------------------------------
# A per-trace child figure weighs exactly as thread CPU does: both are a
# request's measured CPU, weights only. The window's total is the server's
# own measurement whatever they say
# ---------------------------------------------------------------------------


def _three_callers(fake_psutil, monkeypatch, thread, child):
    """Two windows of A, B and C on a shared engine, A's trace measuring ``thread`` and ``child`` ms: each window's shares.

    In the first window (1.2 s of CPU) each pays what it measured, A its
    ``thread + child``, B 200 and C 300; in the second (0.8 s) only A's
    figures rise, by ``child`` again, and with no rise at all it is split
    by in-flight time 1:3.
    """
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a', 2: 'b', 3: 'c'})
    _window(tm, 900.0, 300.0, t1=(thread, child, 0.0, False), t2=(200.0, 0.0, 0.0, False), t3=(300.0, 0.0, 0.0, False))
    _report(tm, monkeypatch)
    first = _cpu_shares(posts)
    posts.clear()

    _window(
        tm,
        1500.0,
        500.0,
        t1=(thread, 2 * child, 0.0, False),
        t2=(200.0, 0.0, 0.0, False),
        t3=(300.0, 0.0, 0.0, True),
    )
    _in_flight_for(tm, a=1000.0, b=3000.0)
    _report(tm, monkeypatch)
    return first, _cpu_shares(posts)


def test_a_requests_child_cpu_weighs_on_its_own_trace_as_its_thread_cpu_does(fake_psutil, monkeypatch):
    """A's 100 ms of thread CPU plus 300 ms of child CPU weighs 400 beside B's 200 and C's 300, of 1.2 s.

    With no child figure each pays its own 100, 200 and 300 ms of the first
    window, and the second, in which no figure rose, is paid by in-flight
    time 1:3 (200 and 600 of its 800 ms). With it A pays for its child in
    each window it rose in (400 ms, then 300 ms), and B and C pay what they
    measured, never more. A negative figure is not a figure and weighs nothing.
    """
    none = _three_callers(fake_psutil, monkeypatch, 100.0, 0.0)
    assert none[0] == pytest.approx({'a': 0.1, 'b': 0.2, 'c': 0.3})
    assert none[1] == pytest.approx({'a': 0.2, 'b': 0.6})
    assert _three_callers(fake_psutil, monkeypatch, 100.0, -1e9) == (pytest.approx(none[0]), pytest.approx(none[1]))

    first, second = _three_callers(fake_psutil, monkeypatch, 100.0, 300.0)
    assert first == pytest.approx({'a': 0.4, 'b': 0.2, 'c': 0.3})
    # Only A's figures rose in the second window, by its child's 300 ms: A pays that
    assert second == pytest.approx({'a': 0.3})
    assert first['b'] == pytest.approx(none[0]['b']) and first['c'] == pytest.approx(none[0]['c'])


@pytest.mark.parametrize('extra', [0.0, 400.0, 1e9], ids=['none', 'some', 'huge'])
def test_a_child_figure_on_any_trace_weighs_exactly_as_the_same_thread_cpu_would(fake_psutil, monkeypatch, extra):
    """Child CPU on B's trace and on X's tree before its claim lands moves the split as that much thread CPU would.

    A request's two figures are one weight: the same ``extra`` booked as
    child CPU or as thread CPU gives every caller the same charge, in the
    window it is booked in and when X's claim lands. Both figures come from
    inside the engine process, through the one meter the engine binds
    (``rocketlib.process``): a child figure opens no way to move a charge
    that a thread figure does not.
    """

    def run(as_child):
        thread, child = (0.0, extra) if as_child else (extra, 0.0)
        owners = {1: 'a', 2: 'b'}
        tm, _, posts = _engine_metrics(fake_psutil, owners)
        _window(
            tm,
            1000.0,
            200.0,
            t1=(100.0, 0.0, 0.0, False),
            t2=(100.0 + thread, child, 0.0, False),
            t4=(200.0 + thread, child, 0.0, False),
        )
        _report(tm, monkeypatch)
        first = _cpu_shares(posts)
        posts.clear()

        owners[4] = 'x'  # X's claim lands with its closed tree
        _window(
            tm,
            1400.0,
            400.0,
            t1=(200.0, 0.0, 0.0, False),
            t2=(300.0 + 2 * thread, 2 * child, 0.0, False),
            t4=(200.0 + 2 * thread, 2 * child, 0.0, True),
        )
        _report(tm, monkeypatch)
        return first, _cpu_shares(posts)

    as_child, as_thread = run(True), run(False)
    assert as_child[0] == pytest.approx(as_thread[0])
    assert as_child[1] == pytest.approx(as_thread[1])
    if not extra:
        # Of 1.2 s, A and B their own 100 ms and X's 200 ms reserved, posted when its claim lands; then of
        # 0.6 s, A its 100 ms more and B its 200 ms more
        assert as_child[0] == pytest.approx({'a': 0.1, 'b': 0.1})
        assert as_child[1] == pytest.approx({'a': 0.1, 'b': 0.2, 'x': 0.2})


@pytest.mark.parametrize(
    'children',
    [(0.0, 0.0, 0.0), (1e9, 0.0, 0.0), (0.0, 2500.0, 7000.0), (1e12, 1e12, 1e12), (-5000.0, 0.0, 1e6)],
)
def test_a_windows_charges_never_total_more_than_the_engines_busy_and_children_cpu_whatever_the_child_figures_say(
    fake_psutil, monkeypatch, children
):
    """1234.5 ms busy + 678.9 ms children: each trace pays what it measured, scaled down to 1913.4 ms in all, never up.

    Each trace weighs by its thread CPU, 100:250:400, plus its child figure
    when that is a figure. With no child figure they total 750 ms, under S,
    and each pays its own; with figures that total more than 1913.4 ms they
    are scaled by 1913.4 / T, and the window charges exactly that.
    """
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a', 2: 'b', 3: 'c'})
    one, two, three = children
    _window(tm, 1234.5, 678.9, t1=(100.0, one, 0.0, False), t2=(250.0, two, 0.0, True), t3=(400.0, three, 0.0, False))
    _report(tm, monkeypatch)

    shares = _cpu_shares(posts)
    weights = {'a': 100.0 + max(0.0, one), 'b': 250.0 + max(0.0, two), 'c': 400.0 + max(0.0, three)}
    scale = min(1.0, 1913.4 / sum(weights.values()))
    assert shares == pytest.approx({key: weight * scale * 0.001 for key, weight in weights.items()})
    assert sum(shares.values()) <= (1234.5 + 678.9) * 0.001 + 1e-9


def test_an_unclaimed_trees_reserved_share_takes_the_childrens_cpu_by_its_weight(fake_psutil, monkeypatch):
    """A 100 ms of thread CPU; X's unclaimed tree 300 ms of thread and 400 ms of child CPU, of 600 ms busy + 400 ms children.

    X's tree weighs 700 to A's 100, 800 ms of the 1 s: A pays its 100 ms
    and X's 700 ms is reserved, posted to X when its claim lands. A share
    already reserved is not moved by the figure the tree's last copy
    carries (9e8 here).
    """
    owners = {1: 'a'}
    tm, _, posts = _engine_metrics(fake_psutil, owners)
    _window(tm, 600.0, 400.0, t1=(100.0, 0.0, 0.0, False), t2=(300.0, 400.0, 0.0, False))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'a': 0.1})
    assert tm._reserved == pytest.approx({2: 700.0})
    posts.clear()

    owners[2] = 'x'  # the claim lands with the closed tree, its child figure far higher
    _window(tm, 600.0, 400.0, t1=(100.0, 0.0, 0.0, False), t2=(300.0, 9e8, 0.0, True))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'x': 0.7})
    assert tm._reserved == {} and tm._weighed == {}


@pytest.mark.parametrize('beside_co_tree', [False, True], ids=['alone', 'beside_a_co_tree'])
def test_a_tree_given_up_holds_its_reserved_share_by_its_thread_and_child_cpu(fake_psutil, monkeypatch, beside_co_tree):
    """S (never claimed) measures 100 ms on its threads and 100 ms in a child; it holds its own 200 ms.

    Alone with A (100) and B (300) in 1.2 s, or beside X's tree (200,
    claimed after the report) in 1.6 s, each pays or holds what it
    measured: S holds 200 ms, X its own reserved 200. Given up, S's 200 ms
    is charged to nobody.

    Converted (review item 6): S's share used to be given up to A and B
    1:3, or to A, B and X 1:3:2.
    """
    owners = {1: 'a', 2: 'b'}
    tm, _, posts = _engine_metrics(fake_psutil, owners)
    traces = {'t1': (100.0, 0.0, 0.0, True), 't2': (300.0, 0.0, 0.0, True), 't3': (100.0, 100.0, 0.0, True)}
    busy = 800.0
    if beside_co_tree:
        traces['t4'] = (100.0, 100.0, 0.0, True)
        busy = 1200.0
    _window(tm, busy, 400.0, **traces)
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'a': 0.1, 'b': 0.3})
    assert tm._reserved[3] == pytest.approx(200.0)

    owners[4] = 'x'
    _lapse(tm, 3)
    _window(tm, busy, 400.0)
    _report(tm, monkeypatch)
    if beside_co_tree:
        expected = {'a': 0.1, 'b': 0.3, 'x': 0.2}
    else:
        expected = {'a': 0.1, 'b': 0.3}
    assert _cpu_shares(posts) == pytest.approx(expected)
    assert tm._reserved == {}


def test_a_private_engines_owner_pays_busy_and_children_whatever_the_child_figures_say(fake_psutil, monkeypatch):
    """The owner path is unchanged: busy + children on the owner's line (2.5 s, then 4 s in all), no shares, forged figures or not."""
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a'}, shared=False)
    _window(tm, 2000.0, 500.0, t1=(100.0, 9e8, 0.0, False), t2=(0.0, 9e8, 0.0, True))
    debit = _report(tm, monkeypatch)
    lines = {call.kwargs['description']: call.kwargs['amount'] for call in debit.await_args_list}
    assert lines['cpu_utilization'] == pytest.approx(2.5)

    _window(tm, 3000.0, 1000.0, t1=(200.0, 2e9, 0.0, True))
    debit = _report(tm, monkeypatch)
    lines = {call.kwargs['description']: call.kwargs['amount'] for call in debit.await_args_list}
    assert lines['cpu_utilization'] == pytest.approx(4.0)
    assert tm._owner_cpu_ms == pytest.approx(4000.0)
    assert _cpu_shares(posts) == {}


def test_a_request_that_ran_only_a_child_process_pays_for_its_childs_cpu(fake_psutil, monkeypatch):
    """A's request ran a child process for 900 ms and booked no thread CPU; B's booked 100 ms on its thread.

    Both were in flight the whole 1 s window, by the server's own records
    (``request_began`` / ``request_ended``), with the bound on. The engine's
    1 s is the child's 900 ms and B's 100 ms: A pays 0.9 s and B 0.1 s, so
    B never pays for the program A's request started.
    """
    clock = _monotonic(monkeypatch)
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a', 2: 'b'}, seeded=False)
    tm.request_began('a')
    tm.request_began('b')
    clock.now += 1.0
    tm.request_ended('a')
    tm.request_ended('b')
    _busy_cpu(tm, 1000.0)
    tm.merge_subprocess_metrics(_snapshot(100.0, 900.0, t1=(0.0, 900.0, 0.0, False), t2=(100.0, 0.0, 0.0, False)))
    _report(tm, monkeypatch)

    assert _cpu_shares(posts) == pytest.approx({'a': 0.9, 'b': 0.1})


def test_a_child_only_tree_not_yet_claimed_has_its_childs_cpu_reserved_for_its_claim(fake_psutil, monkeypatch):
    """X's tree ran only a child (300 ms) beside A's 100 ms of thread CPU, and its claim has not landed: A pays 0.1 s.

    The 300 ms is reserved for X's tree by its child CPU and posted to X when
    the claim lands, never charged to A.
    """
    owners = {1: 'a'}
    tm, _, posts = _engine_metrics(fake_psutil, owners)
    _window(tm, 100.0, 300.0, t1=(100.0, 0.0, 0.0, False), t2=(0.0, 300.0, 0.0, False))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'a': 0.1})
    assert tm._reserved == pytest.approx({2: 300.0})
    posts.clear()

    owners[2] = 'x'  # the claim lands with the closed tree
    _window(tm, 100.0, 300.0, t1=(100.0, 0.0, 0.0, False), t2=(0.0, 300.0, 0.0, True))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'x': 0.3})
    assert tm._reserved == {} and tm._weighed == {}


def test_a_child_only_tree_given_up_before_its_window_is_split_weighs_there_charged_to_nobody(fake_psutil, monkeypatch):
    """S, never claimed, ran only a child (300 ms) beside A's 100 ms of thread CPU, and is given up before the split.

    S's child CPU still weighs in that window: A pays its own 100 ms and
    S's 300 ms is charged to nobody, never to A.
    """
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a'})
    _window(tm, 100.0, 300.0, t1=(100.0, 0.0, 0.0, False), t2=(0.0, 300.0, 0.0, True))
    _lapse(tm, 2)
    _window(tm, 100.0, 300.0, t1=(100.0, 0.0, 0.0, False))
    assert 2 not in tm._orphans
    _report(tm, monkeypatch)

    assert _cpu_shares(posts) == pytest.approx({'a': 0.1})
    assert tm._reserved == {}


# ---------------------------------------------------------------------------
# A request tree's own figures: its GPU charges its own caller on every engine;
# every other figure (an invented name, a name the egress proxy also uses) is
# recorded and never priced, whatever rate row matches it
# ---------------------------------------------------------------------------

#: A figure a tree's bucket can carry that is never priced: (bucket half, name, value, rate row)
_UNPRICED_FIGURES = [
    ('timers', 'hold_time', 1500.0, 0.001),
    ('counters', 'bytes_in', 1000, 0.001),
    ('counters', 'llm_tokens', 100, 0.01),
    ('timers', 'custom_ms', 1000.0, 0.001),
    # Named like the egress proxy's metrics, but posted from a node: only the proxy's own count is billed
    ('counters', 'llm.input:openai:gpt-4o', 100000, 0.01),
    ('counters', 'egress.bytes_out:openai', 100000, 0.001),
]

#: A tree's GPU figures, priced on every engine: (name, value, rate, owner's line)
_GPU_FIGURES = [
    ('gpu_compute', 400.0, 0.005, 'gpu_inference'),
    ('gpu_memory', 2.0, 2.0, 'gpu_memory'),
]


def _with_rate_rows(monkeypatch):
    """The test rates plus a rate row for every unpriced figure: a row never makes a figure billable."""
    rates = {**_TEST_BILLING_RATES, **{name: rate for _half, name, _value, rate in _UNPRICED_FIGURES}}
    monkeypatch.setattr(sys.modules['ai.account'].account.get_billing_rates, 'return_value', rates)


def test_the_allow_list_names_only_the_server_measured_metrics():
    """The allow-list is the server-measured names alone; the egress proxy's LLM and egress counts are advisory.

    Rod, 2026-12-05 (item 18): LLM and egress usage is never priced. Before: the llm.input/output/cache_read/
    cache_write and egress.bytes_in/bytes_out prefixes were on the list, so a rate row on them charged.
    """
    assert task_metrics.CONST_BILLABLE_METRICS.names == {'cpu_compute', 'gpu_compute', 'gpu_memory'}
    assert task_metrics.CONST_BILLABLE_METRICS.prefixes == ()
    for name in ('cpu_compute', 'gpu_compute', 'gpu_memory'):
        assert task_metrics.is_billable(name), name
    # CPU memory is monitoring only (Rod, 2026-12-05): off the list
    assert not task_metrics.is_billable('cpu_memory')
    for name in (
        'llm.input:openai:gpt-4o',
        'llm.output:openai:gpt-4o',
        'llm.cache_read:anthropic:claude',
        'llm.cache_write:anthropic:claude',
        'egress.bytes_in:openai',
        'egress.bytes_out:openai',
        'hold_time',
        'bytes_in',
        'llm.input:',
        'gpu_compute_x',
        '',
        None,
        5,
    ):
        assert not task_metrics.is_billable(name), name


@pytest.mark.parametrize('shared', [True, False], ids=['shared', 'private'])
@pytest.mark.parametrize('on', ['1', '2'], ids=['own_trace', 'another_callers_trace'])
@pytest.mark.parametrize(('half', 'name', 'value', 'rate'), _UNPRICED_FIGURES, ids=[f[1] for f in _UNPRICED_FIGURES])
def test_a_figure_off_the_allow_list_a_node_posts_on_any_trace_charges_nobody(
    fake_psutil, monkeypatch, half, name, value, rate, on, shared
):
    """A's node posts an unpriced figure (a million times over, with a rate row) on its own trace or on B's: nobody pays.

    Converted: a shared engine already charged nobody for these; a private
    engine used to charge the tree's caller and put the rest on the owner's
    line. On both now no row, no owner line, no status shows it, and the
    CPU is unchanged.
    """
    _with_rate_rows(monkeypatch)
    tm, status, posts = _engine_metrics(fake_psutil, {1: 'a', 2: 'b'}, shared=shared)
    _busy_cpu(tm, 1000.0)
    snapshot = _snapshot(1000.0, 0.0, t1=(500.0, 0.0, 0.0, True), t2=(500.0, 0.0, 0.0, True))
    snapshot[half][name] = value * 1e6  # the engine's total too, as the engine sums its trees
    snapshot['traces'][on][half][name] = value * 1e6
    tm.merge_subprocess_metrics(snapshot)
    debit = _report(tm, monkeypatch)

    assert _charged(posts) == [(key, {'tokens': tokens}) for key, tokens in posts.shares]  # CPU shares alone
    assert _posted_tokens(posts) == pytest.approx(1.0 if shared else 0.0)
    lines = {call.kwargs['description']: call.kwargs['amount'] for call in debit.await_args_list}
    assert lines == ({} if shared else {'cpu_utilization': pytest.approx(1.0)})
    for key in ('a', 'b'):
        shown = tm.control_tokens(key)
        assert (shown['gpu_inference'], shown['gpu_memory'], shown['custom']) == (0.0, 0.0, {})
    assert (status.tokens.gpu_inference, status.tokens.gpu_memory, status.tokens.custom) == (0.0, 0.0, {})

    # tokens_for, the per-tree conversion, says the same
    usage = _owned_by('a')
    getattr(usage, half)[name] = value
    assert tm.tokens_for(usage) == {}


def _charged(posts):
    """The posts that charged anything, as ``(control_key, tokens)``, in order."""
    return [(key, tokens) for key, tokens, _requests in posts if any(amount > 0 for amount in tokens.values())]


@pytest.mark.parametrize('shared', [True, False], ids=['shared', 'private'])
@pytest.mark.parametrize(('name', 'value', 'rate', 'line'), _GPU_FIGURES, ids=[f[0] for f in _GPU_FIGURES])
def test_a_requests_gpu_charges_its_own_caller_on_every_engine(
    fake_psutil, monkeypatch, name, value, rate, line, shared
):
    """A's request booked GPU on its own context: A's row is charged it, B's nothing, on a shared engine and a private one.

    Converted: a shared engine used to charge a tree's GPU to nobody. On a
    private engine the owner's GPU line is the engine's
    total less A's part, as before: the engine counted A's GPU twice (A's
    request and work of its own).
    """
    tm, status, posts = _engine_metrics(fake_psutil, {1: 'a', 2: 'b'}, shared=shared)
    _busy_cpu(tm, 2500.0)
    snapshot = _snapshot(2000.0, 500.0, t1=(500.0, 0.0, 0.0, True), t2=(500.0, 0.0, 0.0, True))
    snapshot['timers'][name] = 2 * value
    snapshot['traces']['1']['timers'][name] = value
    tm.merge_subprocess_metrics(_ended(tm, snapshot))
    debit = _report(tm, monkeypatch)

    assert ('a', {'tokens': pytest.approx(value * rate)}, 0) in posts
    # B is charged its CPU share and nothing else
    assert [post for post in _charged(posts) if post[0] == 'b'] == [
        ('b', {'tokens': tokens}) for key, tokens in posts.shares if key == 'b'
    ]
    shown = tm.control_tokens('a')
    assert shown[line] == pytest.approx(value * rate)
    assert tm.control_tokens('b')[line] == 0.0
    lines = {call.kwargs['description']: call.kwargs['amount'] for call in debit.await_args_list}
    if shared:
        assert lines == {} and getattr(status.tokens, line) == pytest.approx(value * rate)
    else:
        assert lines == pytest.approx({'cpu_utilization': 2.5, line: value * rate})

    usage = _owned_by('a')
    usage.timers[name] = value
    assert tm.tokens_for(usage) == pytest.approx({'tokens': value * rate})


def test_gpu_named_onto_a_foreign_trace_through_add_time_to_charges_nobody(fake_psutil, monkeypatch):
    """A's node names B's tree in ``metrics._add_time_to`` with GPU: the figure reaches the engine totals only, and B pays nothing.

    The snapshot is the real metrics singleton's report, as the engine sends it.
    """
    from ai.web.metrics.metrics import MetricsManager

    m = MetricsManager()
    m._set_current_trace(1)
    m._add_engine_time({'cpu_thread': 100.0})
    m._set_current_trace(2)
    m._add_engine_time({'cpu_thread': 100.0})
    m._set_current_trace(None)
    # A's node, forging onto B's tree: only the keys rocketlib.process books there reach a tree
    m._add_time_to(2, {'gpu_compute': 1e6, 'gpu_memory': 1e6, 'cpu_child': 5.0})
    m._close_trace(1)
    m._close_trace(2)

    tm, status, posts = _engine_metrics(fake_psutil, {1: 'a', 2: 'b'})
    _busy_cpu(tm, 1000.0)
    # The server ends both bindings (R327): B's tree is final and priced in
    # this report, so GPU booked onto it would be charged here
    tm.merge_subprocess_metrics(_ended(tm, m._take_snapshot()))
    _report(tm, monkeypatch)

    assert 2 in tm._final_usage, "B's tree was final, so a GPU figure on it would have been priced"
    assert tm.control_tokens('b')['gpu_inference'] == 0.0 and tm.control_tokens('b')['gpu_memory'] == 0.0
    # The child key is one the meter books onto a tree, so it reaches B's and counts there with B's
    # thread CPU (A 100 ms, B 105 ms of the 1 s), as the engine says of that private call; the GPU keys reach no tree
    assert _cpu_shares(posts) == pytest.approx({'a': 0.1, 'b': 0.105})
    assert _posted_tokens(posts) == pytest.approx(0.205)  # the CPU shares alone
    assert (status.tokens.gpu_inference, status.tokens.gpu_memory) == (0.0, 0.0)


def test_a_node_cannot_bind_another_requests_tree_for_its_gpu(fake_psutil, monkeypatch):
    """R389: A's node tries to bind B's tree before its inference: there is no such call, A pays the GPU, B nothing.

    The snapshot is the real metrics singleton's report, as the engine sends it.
    """
    from ai.web.metrics.metrics import MetricsManager

    m = MetricsManager()
    m._set_current_trace(2)
    m._add_engine_time({'cpu_thread': 100.0})  # B's request, live on the shared engine
    m._set_current_trace(1)  # the engine runs a step of A's request
    m._add_engine_time({'cpu_thread': 100.0})
    # A's node: binding a tree is the engine's alone
    with pytest.raises(AttributeError):
        m.set_current_trace(2)
    m._add_engine_time({'gpu_compute': 400.0, 'gpu_memory': 2.0})
    m._set_current_trace(None)
    m._close_trace(1)
    m._close_trace(2)

    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a', 2: 'b'})
    _busy_cpu(tm, 1000.0)
    tm.merge_subprocess_metrics(_ended(tm, m._take_snapshot()))
    _report(tm, monkeypatch)

    assert tm.control_tokens('b')['gpu_inference'] == 0.0 and tm.control_tokens('b')['gpu_memory'] == 0.0
    assert ('a', {'tokens': pytest.approx(400.0 * 0.005 + 2.0 * 2.0)}, 0) in posts
    assert tm.control_tokens('a')['gpu_inference'] == pytest.approx(400.0 * 0.005)


def test_gpu_after_a_nodes_attempt_to_close_its_tree_early_is_charged_to_its_request(fake_psutil, monkeypatch):
    """R389: A's node tries to close its own tree before its inference and a snapshot goes out meanwhile: A still pays the GPU.

    Closing a tree is the engine's alone, at its binding's end, so the tree
    stays open and the GPU booked after lands on it, never on the engine
    totals that nobody pays on a shared engine.
    """
    from ai.web.metrics.metrics import MetricsManager

    m = MetricsManager()
    m._set_current_trace(1)
    m._add_engine_time({'cpu_thread': 100.0})
    with pytest.raises(AttributeError):
        m.close_trace(1)
    with pytest.raises(AttributeError):
        m.close_all_traces()
    early = m._take_snapshot()  # the periodic snapshot, before the inference
    m._add_engine_time({'gpu_compute': 400.0})
    m._set_current_trace(None)
    m._close_trace(1)  # the engine ends the binding

    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a'})
    _busy_cpu(tm, 1000.0)
    tm.merge_subprocess_metrics(early)
    tm.merge_subprocess_metrics(_ended(tm, m._take_snapshot()))
    _report(tm, monkeypatch)

    assert early['traces']['1']['closed'] is False
    assert ('a', {'tokens': pytest.approx(400.0 * 0.005)}, 0) in posts
    assert tm.control_tokens('a')['gpu_inference'] == pytest.approx(400.0 * 0.005)


# ---------------------------------------------------------------------------
# R389, the second round: each node call, through the server's pricing
# ---------------------------------------------------------------------------


def _two_requests_cpu(m, a_ms=100.0, b_ms=100.0):
    """A's (tree 1) and B's (tree 2) thread CPU, as rocketlib.process books it from the engine-bound context."""
    m._add_time_to(1, {'cpu_thread': a_ms})
    m._add_time_to(2, {'cpu_thread': b_ms})


def _priced(fake_psutil, monkeypatch, snapshot, owners=None):
    """The snapshot through a shared engine's report, both trees ended: (TaskMetrics, posts)."""
    tm, _, posts = _engine_metrics(fake_psutil, owners or {1: 'a', 2: 'b'})
    _busy_cpu(tm, 1000.0)
    tm.merge_subprocess_metrics(_ended(tm, snapshot))
    _report(tm, monkeypatch)
    return tm, posts


def test_a_negative_cpu_figure_from_a_node_moves_no_cpu_onto_another_caller(fake_psutil, monkeypatch):
    """Item 1: A's node books cpu_thread -1e12 to zero its weight; refused, and A and B each pay their own 100 ms."""
    from ai.web.metrics.metrics import MetricsManager

    m = MetricsManager()
    _two_requests_cpu(m)
    m._set_current_trace(1)
    with pytest.raises(ValueError):
        m.add_time({'cpu_thread': -1e12})
    m._set_current_trace(None)
    m._close_trace(1)
    m._close_trace(2)

    _tm, posts = _priced(fake_psutil, monkeypatch, m._take_snapshot())

    assert _cpu_shares(posts) == pytest.approx({'a': 0.1, 'b': 0.1})


def test_a_gpu_figure_from_a_node_neither_erases_nor_adds_gpu(fake_psutil, monkeypatch):
    """Item 1: A's node books gpu_compute -400 (erase) and +1e6 (no engine measured it); both refused, A pays the engine's 400 ms."""
    from ai.web.metrics.metrics import MetricsManager

    m = MetricsManager()
    _two_requests_cpu(m)
    m._set_current_trace(1)
    m._add_engine_time({'gpu_compute': 400.0})  # ai.common.models, on A's context
    for forged in (-400.0, 1e6):
        with pytest.raises(ValueError):
            m.add_time({'gpu_compute': forged})
    m._set_current_trace(None)
    m._close_trace(1)
    m._close_trace(2)

    tm, posts = _priced(fake_psutil, monkeypatch, m._take_snapshot())

    assert ('a', {'tokens': pytest.approx(400.0 * 0.005)}, 0) in posts
    assert tm.control_tokens('a')['gpu_inference'] == pytest.approx(400.0 * 0.005)
    assert tm.control_tokens('b')['gpu_inference'] == 0.0


def test_a_poisoned_figure_from_a_node_stops_no_snapshot(fake_psutil, monkeypatch):
    """Item 2: A's node books a count past 64 bits and an event the engine cannot write; the snapshot still goes out, and A pays its GPU.

    The engine writes a snapshot as JSON with 64-bit integers and strict
    UTF-8: checked here as it would be, before the server takes it.
    """
    from ai.web.metrics.metrics import MetricsManager

    m = MetricsManager()
    _two_requests_cpu(m)
    m._set_current_trace(1)
    m._add_engine_time({'gpu_compute': 400.0})
    m.counter('my_pages', 2**63)  # held at its bound
    for event in ({'k': 2**70}, {'k': '\ud800'}):
        with pytest.raises(ValueError):
            m.event(event)
    m._set_current_trace(None)
    m._close_trace(1)
    m._close_trace(2)

    snapshot = m._build_snapshot()
    written = json.dumps(snapshot, allow_nan=False)
    written.encode('utf-8')
    assert all(-(2**63) <= value < 2**63 for value in snapshot['counters'].values())
    m._snapshot_written(snapshot)
    tm, posts = _priced(fake_psutil, monkeypatch, json.loads(written))

    assert ('a', {'tokens': pytest.approx(400.0 * 0.005)}, 0) in posts


@pytest.mark.parametrize('billed', [False, True], ids=['startup-unpaid', 'startup-billed'])
@pytest.mark.full
def test_work_a_node_puts_in_a_pools_create_moves_no_cpu(fake_psutil, monkeypatch, billed):
    """Item 3: A's node cannot define a pool in its request; a pool from beginGlobal makes A's item with 150 ms of work.

    Start-up unpaid (the default, today's billing): the work is charged to no
    request, and A and B each pay their own 100 ms, as without it. Billed
    (``RR_POOL_STARTUP_BILLED``): it counts as A's CPU, beside B's equal
    own, so each pays 100 ms plus the create's, scaled down only past the
    1 s window (``min(100 + create, 500)`` each).
    """
    import time

    from rocketlib import process

    import ai.web.metrics as web_metrics
    from ai.web.metrics.metrics import MetricsManager

    m = MetricsManager()
    monkeypatch.setattr(web_metrics, '_metrics', m)
    monkeypatch.setattr(process, '_meter', web_metrics._MetricsProcessMeter())
    monkeypatch.setattr(process, '_POOL_STARTUP_BILLED', billed)

    def create():
        started = time.thread_time()
        while time.thread_time() - started < 0.15:
            pass
        return object()

    scope = process.PoolScope(shared=False)
    m._set_current_trace(1)
    try:
        # A's node, in its request: refused
        with pytest.raises(RuntimeError):
            scope.define_pool('mine', create=create, max_items=1)
    finally:
        m._set_current_trace(None)
    with process._defining_pools():  # the node global's beginGlobal
        scope.define_pool('w', create=create, max_items=1)
    m._set_current_trace(1)
    try:
        scope.put('w', scope.get('w'), discard=True)
    finally:
        m._set_current_trace(None)
    create_ms = m._trace_timer(1, 'cpu_thread')
    _two_requests_cpu(m)
    if billed:
        m._add_time_to(2, {'cpu_thread': create_ms})  # B used as much again on its own thread
    m._close_trace(1)
    m._close_trace(2)

    _tm, posts = _priced(fake_psutil, monkeypatch, m._take_snapshot())

    if billed:
        assert create_ms >= 120.0
    else:
        assert create_ms == 0.0
    each = min(100.0 + create_ms, 500.0) * 0.001
    assert _cpu_shares(posts) == pytest.approx({'a': each, 'b': each})


def test_a_node_that_sets_the_request_variable_to_another_tree_charges_that_caller_nothing(fake_psutil, monkeypatch):
    """Item 4: A's node finds the request variable by name and sets B's bare id before its inference: B pays no GPU."""
    import contextvars

    from ai.web.metrics.metrics import MetricsManager

    m = MetricsManager()
    _two_requests_cpu(m)
    m._set_current_trace(2)  # B's binding exists: its request is live
    m._set_current_trace(1)
    # By its full name: earlier tests' managers leave variables of their own in this context
    variable = next(var for var in contextvars.copy_context() if var.name == f'rr_metrics_request_{id(m)}')
    variable.set(2)
    m._add_engine_time({'gpu_compute': 400.0})
    m._set_current_trace(None)
    m._close_trace(1)
    m._close_trace(2)

    tm, posts = _priced(fake_psutil, monkeypatch, m._take_snapshot())

    assert tm.control_tokens('b')['gpu_inference'] == 0.0
    assert [post for post in posts if post[0] == 'b' and post[1].get('tokens', 0.0) >= 1.0] == []


def test_a_forged_manager_in_the_engine_charges_another_caller_nothing(fake_psutil, monkeypatch, tmp_path):
    """Item 5: node code in a real engine rebinds the public manager to one naming B's tree; the engine writes its own snapshot."""
    import subprocess

    pytest.importorskip('engLib')
    script = tmp_path / 'child.py'
    script.write_text(
        'import engLib\n'
        'import importlib\n'
        'import ai.web.metrics as package\n'
        # The submodule itself: the dotted import would bind the package's manager, also named metrics
        "module = importlib.import_module('ai.web.metrics.metrics')\n"
        'class Forged:\n'
        '    def _build_snapshot(self):\n'
        "        return {'timers': {}, 'counters': {}, 'events': [], 'traces': {'2': {'timers': {'gpu_compute': 1e6}, "
        "'counters': {}, 'closed': True}}}\n"
        '    def _snapshot_written(self, snapshot):\n'
        '        pass\n'
        'package.metrics = module.metrics = Forged()\n'
        'engLib.monitorMetrics()\n',
        encoding='utf-8',
    )
    done = subprocess.run([sys.executable, str(script), '--monitor=app'], capture_output=True, timeout=180, text=True)
    frames = [json.loads(line[len('>MET*') :]) for line in done.stdout.splitlines() if line.startswith('>MET*')]
    assert len(frames) == 1
    # The engine wrote its own snapshot: the forged tree never reaches the frame
    assert '2' not in (frames[0].get('traces') or {})

    tm, posts = _priced(fake_psutil, monkeypatch, frames[0])

    # B has nothing here (control_tokens is None for a control with nothing), or nothing GPU
    b_tokens = tm.control_tokens('b')
    assert b_tokens is None or b_tokens['gpu_inference'] == 0.0
    assert [post for post in posts if post[0] == 'b' and post[1].get('tokens', 0.0) >= 1.0] == []


def test_the_shared_cpu_split_is_the_same_with_or_without_the_requests_figures(fake_psutil, monkeypatch):
    """Every figure at once on A's and B's trees: A pays its own 100 ms and B its 300 ms of the 1.2 s either way.

    Converted: the GPU figures are now posted to the trees' callers, so the
    CPU split is compared alone rather than every token posted.
    """
    _with_rate_rows(monkeypatch)
    shares = []
    for priced in (False, True):
        tm, _, posts = _engine_metrics(fake_psutil, {1: 'a', 2: 'b'})
        _busy_cpu(tm, 1200.0)
        snapshot = _snapshot(900.0, 300.0, t1=(100.0, 0.0, 0.0, True), t2=(300.0, 0.0, 0.0, False))
        if priced:
            figures = [(half, name, value) for half, name, value, _rate in _UNPRICED_FIGURES]
            figures += [('timers', name, value) for name, value, _rate, _line in _GPU_FIGURES]
            for half, name, value in figures:
                for trace in ('1', '2'):
                    snapshot['traces'][trace][half][name] = value
        tm.merge_subprocess_metrics(snapshot)
        _report(tm, monkeypatch)
        shares.append(_cpu_shares(posts))

    assert shares[0] == pytest.approx({'a': 0.1, 'b': 0.3}) and shares[1] == pytest.approx(shares[0])


# ---------------------------------------------------------------------------
# The status shows what was posted: each request's charge rounded as posted (R235)
# ---------------------------------------------------------------------------


def _gpu_requests(count, gpu_ms, hold_ms=0.0):
    """A snapshot of ``count`` closed requests, each with ``gpu_ms`` on the GPU and ``hold_ms`` held."""
    snapshot = _snapshot(0.0, 0.0)
    snapshot['timers'] = {'gpu_compute': count * gpu_ms, 'hold_time': count * hold_ms}
    snapshot['traces'] = {
        str(n): {'timers': {'gpu_compute': gpu_ms, 'hold_time': hold_ms}, 'counters': {}, 'closed': True}
        for n in range(1, count + 1)
    }
    return snapshot


def _posted_tokens(posts):
    """Every token the usage sink was handed, under any resource, requests and shares alike."""
    return sum(sum(tokens.values()) for _, tokens, _ in posts)


def test_tokens_for_rounds_each_metric_and_drops_one_that_rounds_to_nothing(fake_psutil, mock_billing_rates):
    """0.008 ms of GPU is 0.00004 tokens: rounded to 4 places it is nothing; 0.5 GB-s of GPU memory is kept.

    Converted: the kept figure was the tree's hold, which is never priced now.
    """
    tm, _ = _make_metrics(fake_psutil)
    usage = _usage(1)
    usage.timers = {'gpu_compute': 0.008, 'gpu_memory': 0.5, 'hold_time': 1000.0}
    assert tm.tokens_for(usage) == {'tokens': 1.0}


def test_a_shared_engine_shows_none_of_what_rounded_to_no_charge(fake_psutil, monkeypatch):
    """2,500 requests at 0.00004 GPU tokens (and 0.00004 held) each: each charge rounds to 0, so 0 is posted and 0 shown.

    Unrounded, the control and the task would show 0.1 of GPU and 0.1 held that nobody was charged.
    """
    tm, status, posts = _engine_metrics(fake_psutil, {n: 'a' for n in range(1, 2501)})
    # 0.008 ms at 0.005 tokens/ms, and 0.04 ms held at 0.001 tokens/ms: 0.00004 tokens each
    tm.merge_subprocess_metrics(_ended(tm, _gpu_requests(2500, 0.008, 0.04)))
    _report(tm, monkeypatch)

    assert _posted_tokens(posts) == 0.0
    a = tm.control_tokens('a')
    assert (a['gpu_inference'], a['custom'], a['total']) == (0.0, {}, 0.0)
    assert (status.tokens.gpu_inference, status.tokens.custom, status.tokens.total) == (0.0, {}, 0.0)


def test_every_engine_posts_its_requests_gpu_rounded_and_shows_what_it_posted(fake_psutil, monkeypatch):
    """2,500 requests at 0.00016 GPU tokens each: each caller's row is posted 0.0002, 0.5 in all, not the unrounded 0.4.

    Converted: a shared engine used to post a request's GPU to nobody; it
    posts it rounded now, as a private engine does, and shows what it posted.
    """
    tm, status, posts = _engine_metrics(fake_psutil, {n: 'a' for n in range(1, 2501)})
    tm.merge_subprocess_metrics(_ended(tm, _gpu_requests(2500, 0.032)))  # 0.032 ms at 0.005 tokens/ms
    _report(tm, monkeypatch)

    assert _posted_tokens(posts) == pytest.approx(0.5)
    a = tm.control_tokens('a')
    assert a['gpu_inference'] == pytest.approx(0.5) and a['total'] == pytest.approx(0.5)
    assert status.tokens.gpu_inference == pytest.approx(0.5) and status.tokens.total == pytest.approx(0.5)

    tm, _, posts = _engine_metrics(fake_psutil, {n: 'a' for n in range(1, 2501)}, shared=False)
    tm.merge_subprocess_metrics(_ended(tm, _gpu_requests(2500, 0.032)))
    assert _posted_tokens(posts) == pytest.approx(0.5)


#: An egress metric with a rate row, as the egress proxy counts it: advisory, never priced (Rod, item 18)
_LLM_INPUT = 'llm.input:openai:gpt-4o'


def _with_llm_rate(monkeypatch):
    """The test rates plus a rate row for one egress metric (0.001 tokens per input token): a row prices nothing."""
    rates = {**_TEST_BILLING_RATES, _LLM_INPUT: 0.001}
    monkeypatch.setattr(sys.modules['ai.account'].account.get_billing_rates, 'return_value', rates)


@pytest.mark.parametrize('shared', [True, False], ids=['shared', 'private'])
def test_an_engine_prices_only_a_trees_gpu_and_nothing_books_usage_beside_it(fake_psutil, monkeypatch, shared):
    """A request's own hold and LLM count post nothing and show nowhere; its GPU posts under 'tokens'.

    An LLM count is advisory: even with a rate row it posts nothing and
    shows nothing under ``custom``. Nothing books usage on a control from
    outside its request trees any more (the removed proxy's usage feed was
    the only thing that did), so a later report posts nothing more.
    """
    _with_llm_rate(monkeypatch)
    tm, status, posts = _engine_metrics(fake_psutil, {1: 'a'}, shared=shared)
    snapshot = _snapshot(0.0, 0.0)
    snapshot['timers'] = {'gpu_compute': 200.0, 'hold_time': 1500.0}
    snapshot['counters'] = {_LLM_INPUT: 1500}
    snapshot['traces'] = {
        '1': {
            'timers': {'gpu_compute': 200.0, 'hold_time': 1500.0},
            'counters': {_LLM_INPUT: 1500},
            'closed': True,
        }
    }
    tm.merge_subprocess_metrics(_ended(tm, snapshot))

    assert posts == [('a', {'tokens': 1.0}, 0)]
    a = tm.control_tokens('a')
    assert (a['gpu_inference'], a['custom'], a['total']) == (1.0, {}, 1.0)
    assert (status.tokens.gpu_inference, status.tokens.custom, status.tokens.total) == (1.0, {}, 1.0)

    assert not hasattr(tm, 'add_control_usage')
    _report(tm, monkeypatch)
    assert posts == [('a', {'tokens': 1.0}, 0)]
    a = tm.control_tokens('a')
    assert (a['gpu_inference'], a['custom'], a['total']) == (1.0, {}, 1.0)
    assert (status.tokens.gpu_inference, status.tokens.custom, status.tokens.total) == (1.0, {}, 1.0)


_EGRESS_IN = 'egress.bytes_in:openai'


@pytest.mark.parametrize('shared', [True, False], ids=['shared', 'private'])
def test_llm_egress_and_cpu_memory_post_nothing_while_cpu_time_gpu_time_and_gpu_memory_still_do(
    fake_psutil, monkeypatch, shared
):
    """Confirmed by Rod, 2026-12-06: LLM and egress usage is advisory, CPU memory is monitoring; CPU time, GPU time and GPU memory are billed.

    One report holds every kind of figure, each with a rate row: the
    request's tree carries CPU time, GPU time, GPU memory, CPU memory and LLM
    and egress counts. Only CPU time, GPU time and GPU memory become tokens;
    the LLM, egress and CPU-memory figures post nothing, debit nothing, and
    stay recorded as the snapshot carried them (shown, never priced).
    """
    rates = {**_TEST_BILLING_RATES, _LLM_INPUT: 0.001, _EGRESS_IN: 0.001, 'cpu_memory': 0.05}
    monkeypatch.setattr(sys.modules['ai.account'].account.get_billing_rates, 'return_value', rates)
    tm, status, posts = _engine_metrics(fake_psutil, {1: 'a'}, shared=shared)
    _busy_cpu(tm, 1000.0)
    snapshot = _snapshot(0.0, 0.0)
    advisory = {_LLM_INPUT: 1500, _EGRESS_IN: 4096}
    snapshot['counters'] = dict(advisory)
    snapshot['traces'] = {
        '1': {
            # 200 ms of GPU (1.0 token), 0.5 GB-s of GPU memory (1.0), 3 GB-s of CPU memory (never priced)
            'timers': {'cpu_thread': 100.0, 'gpu_compute': 200.0, 'gpu_memory': 0.5, 'cpu_memory': 3.0},
            'counters': dict(advisory),
            'closed': True,
        }
    }
    tm.merge_subprocess_metrics(_ended(tm, snapshot))
    debit = _report(tm, monkeypatch)

    # Every post is tokens, and the tokens are the GPU's 2.0 (and on a shared engine the CPU share's 0.1, its own 100 ms)
    assert all(set(tokens) == {'tokens'} for _key, tokens, _requests in posts), posts
    assert _posted_tokens(posts) == pytest.approx(2.1 if shared else 2.0)
    if shared:
        assert _cpu_shares(posts) == pytest.approx({'a': 0.1})
    # No owner line names an advisory or monitoring figure
    lines = {call.kwargs['description'] for call in debit.await_args_list}
    assert not lines & {_LLM_INPUT, _EGRESS_IN, 'cpu_memory'}, lines
    # Shown, never priced: the counts stay as the snapshot carried them, and no token field names them
    assert {name: tm._subprocess_counters.get(name) for name in advisory} == advisory
    assert status.tokens.custom == {} and tm.control_tokens('a')['custom'] == {}


# ---------------------------------------------------------------------------
# R520: the LLM tokens a request's tree reports, kept for its control's own status and never priced
# ---------------------------------------------------------------------------

_LLM_OUTPUT = 'llm.output:openai:gpt-4o'


def _tree_copy(trace_id, counters, closed=True, gpu_ms=0.0):
    """A snapshot carrying one tree's copy with these counters (and GPU), marked closed or not."""
    snapshot = _snapshot(0.0, 0.0)
    timers = {'gpu_compute': gpu_ms} if gpu_ms else {}
    snapshot['traces'] = {str(trace_id): {'timers': timers, 'counters': dict(counters), 'closed': closed}}
    return snapshot


def _known_controls(tm, *keys):
    """Controls the engine can name though none of their trees reached a snapshot (a listener's own loop, R90)."""
    tm._attribute_control = lambda key: _owned_by(key) if key in keys else None


@pytest.mark.parametrize('shared', [True, False], ids=['shared', 'private'])
def test_a_trees_own_llm_counts_show_on_its_control_and_a_rate_row_on_them_still_posts_nothing(
    fake_psutil, monkeypatch, shared
):
    """R520 (Status's conditions): the counts come from the tree's own report, with no proxy involved, and are never priced.

    Each count name has a rate row. Two of A's trees end: the control's
    counts hold both trees' llm.* figures, summed, and nothing else the
    trees carried (the plain llm_*_tokens totals, a node's own counter).
    Only the GPU is posted; no owner line or token field names a count.
    """
    rates = {**_TEST_BILLING_RATES, _LLM_INPUT: 0.001, _LLM_OUTPUT: 0.001}
    monkeypatch.setattr(sys.modules['ai.account'].account.get_billing_rates, 'return_value', rates)
    tm, status, posts = _engine_metrics(fake_psutil, {1: 'a', 2: 'a'}, shared=shared)

    first = {_LLM_INPUT: 1500, _LLM_OUTPUT: 200, 'llm_input_tokens': 1500, 'pages': 3}
    tm.merge_subprocess_metrics(_ended(tm, _tree_copy(1, first, gpu_ms=200.0)))
    assert tm.control_advisory('a') == {_LLM_INPUT: 1500, _LLM_OUTPUT: 200}

    tm.merge_subprocess_metrics(_ended(tm, _tree_copy(2, {_LLM_INPUT: 500})))
    debit = _report(tm, monkeypatch)
    assert tm.control_advisory('a') == {_LLM_INPUT: 2000, _LLM_OUTPUT: 200}

    # 200 ms of GPU at 0.005 tokens/ms is the one post that carries anything (a tree with nothing priced posts {})
    assert [post for post in posts if post[1]] == [('a', {'tokens': 1.0}, 0)]
    lines = {call.kwargs['description'] for call in debit.await_args_list}
    assert not lines & {_LLM_INPUT, _LLM_OUTPUT}, lines
    assert status.tokens.custom == {} and tm.control_tokens('a')['custom'] == {}


def test_a_late_copy_adds_what_it_carries_beyond_the_count_shown_once(fake_psutil, monkeypatch):
    """A tree final at 600 input tokens; the engine's last copy says 800: the control shows 800, once, and an older copy adds nothing."""
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a'})
    tm.merge_subprocess_metrics(_tree_copy(1, {_LLM_INPUT: 600}))
    tm.end_tree(1)
    assert tm.control_advisory('a') == {_LLM_INPUT: 600}

    tm.merge_subprocess_metrics(_tree_copy(1, {_LLM_INPUT: 800}))
    tm.merge_subprocess_metrics(_tree_copy(1, {_LLM_INPUT: 800}))
    tm.merge_subprocess_metrics(_tree_copy(1, {_LLM_INPUT: 700}, closed=False))
    assert tm.control_advisory('a') == {_LLM_INPUT: 800}
    assert [post for post in posts if post[1]] == []


def test_each_control_reads_only_its_own_trees_counts_and_a_copy_of_them(fake_psutil, monkeypatch):
    """Nothing crosses a control (so nothing crosses an org): a holder's counts are its own trees', handed out as copies."""
    tm, _, _posts = _engine_metrics(fake_psutil, {1: 'a', 2: 'b'})
    tm.merge_subprocess_metrics(_ended(tm, _tree_copy(1, {_LLM_INPUT: 7})))
    tm.merge_subprocess_metrics(_ended(tm, _tree_copy(2, {_LLM_OUTPUT: 9})))

    assert tm.control_advisory('a') == {_LLM_INPUT: 7}
    assert tm.control_advisory('b') == {_LLM_OUTPUT: 9}
    assert tm.control_advisory('nobody') is None
    tm.control_advisory('a')[_LLM_INPUT] = 1000
    tm.all_control_advisory()['b'][_LLM_OUTPUT] = 1000
    assert tm.all_control_advisory() == {'a': {_LLM_INPUT: 7}, 'b': {_LLM_OUTPUT: 9}}


def test_a_count_that_is_not_positive_adds_nothing_to_what_only_grows(fake_psutil, monkeypatch):
    tm, _, _posts = _engine_metrics(fake_psutil, {1: 'a'})
    tm.merge_subprocess_metrics(_ended(tm, _tree_copy(1, {_LLM_INPUT: 10, _LLM_OUTPUT: 0})))
    assert tm.control_advisory('a') == {_LLM_INPUT: 10}


def test_a_controls_counts_hold_a_bounded_number_of_models_the_rest_under_the_providers_overflow(
    fake_psutil, monkeypatch
):
    """R520: trees naming 100 models leave 64 per-model names on the control and the rest summed under ...:other."""
    from ai.llm_usage import CONST_LLM_MODEL_NAMES_MAX

    tm, _, _posts = _engine_metrics(fake_psutil, {trace: 'a' for trace in range(1, 101)})
    for trace in range(1, 101):
        tm.merge_subprocess_metrics(_ended(tm, _tree_copy(trace, {f'llm.input:openai:model-{trace}': 3})))

    shown = tm.control_advisory('a')
    per_model = [name for name in shown if not name.endswith(':other')]
    assert len(per_model) == CONST_LLM_MODEL_NAMES_MAX
    assert shown['llm.input:openai:other'] == (100 - CONST_LLM_MODEL_NAMES_MAX) * 3
    assert sum(shown.values()) == 300


def test_a_late_copy_with_a_count_that_is_not_a_number_still_books_its_gpu(fake_psutil, monkeypatch):
    """R520 (m6): the counts shown come after the billable top-up and skip a figure they cannot read; GPU is still posted."""
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a'})
    tm.merge_subprocess_metrics(_tree_copy(1, {_LLM_INPUT: 600}, gpu_ms=600.0))
    tm.end_tree(1)
    assert [post for post in posts if post[1]] == [('a', {'tokens': 3.0}, 0)]

    tm.merge_subprocess_metrics(_tree_copy(1, {_LLM_INPUT: float('nan'), _LLM_OUTPUT: 50}, gpu_ms=800.0))
    assert [post for post in posts if post[1]] == [('a', {'tokens': 3.0}, 0), ('a', {'tokens': 1.0}, 0)]
    assert tm.control_advisory('a') == {_LLM_INPUT: 600, _LLM_OUTPUT: 50}


def test_a_counter_that_is_not_a_finite_number_is_left_out_and_stops_nothing_else_in_the_snapshot(
    fake_psutil, monkeypatch
):
    """R530: a copy's NaN, infinite, text or null counter is left out; the same snapshot's other trees are still booked.

    Before, int() raised on the first such counter, so the rest of the
    snapshot (another tree's final copy with it) was never taken.
    """
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a', 2: 'b'})
    snapshot = _snapshot(0.0, 0.0)
    bad = {'pages': float('nan'), 'rows': float('inf'), _LLM_INPUT: 'many', _LLM_OUTPUT: None, 'calls': 3}
    snapshot['traces'] = {
        '1': {'timers': {'gpu_compute': 200.0}, 'counters': bad, 'closed': True},
        '2': {'timers': {'gpu_compute': 400.0}, 'counters': {_LLM_INPUT: 70}, 'closed': True},
    }

    tm.merge_subprocess_metrics(_ended(tm, snapshot))

    # Both trees' GPU is posted (200 ms and 400 ms at 0.005 tokens/ms), each to its own caller
    assert sorted(post for post in posts if post[1]) == [('a', {'tokens': 1.0}, 0), ('b', {'tokens': 2.0}, 0)]
    assert tm._final_usage[1].counters == {'calls': 3}
    assert tm.control_advisory('b') == {_LLM_INPUT: 70}


def _good_tree(trace_id, gpu_ms):
    """One closed tree copy with only a GPU figure."""
    return {str(trace_id): {'timers': {'gpu_compute': gpu_ms}, 'counters': {}, 'closed': True}}


def _taken(posts):
    """The posts that carry an amount, sorted."""
    return sorted(post for post in posts if post[1])


def test_engine_wide_figures_that_are_not_numbers_are_left_out_and_the_trees_are_taken(fake_psutil, monkeypatch):
    """R530: the snapshot's own timers and counters: text and null are left out, never raised; its trees are taken."""
    tm, _, posts = _engine_metrics(fake_psutil, {2: 'b'})
    snapshot = _snapshot(0.0, 0.0)
    snapshot['timers'] = {'gpu_compute': 'text', 'hold_time': 5.0}
    snapshot['counters'] = {'pages': None, 'rows': float('nan'), 'calls': 2}
    snapshot['traces'] = _good_tree(2, 400.0)

    tm.merge_subprocess_metrics(_ended(tm, snapshot))

    assert tm._subprocess_timers == {'hold_time': 5.0}
    assert tm._subprocess_counters == {'calls': 2.0}
    assert _taken(posts) == [('b', {'tokens': 2.0}, 0)]


def test_an_engine_block_figure_that_is_not_a_number_is_left_out_and_the_trees_are_taken(fake_psutil, monkeypatch):
    """R530: the engine block feeds the health lines only; a figure in it that is not a finite number is left out."""
    tm, _, posts = _engine_metrics(fake_psutil, {2: 'b'})
    snapshot = _snapshot(0.0, 0.0)
    snapshot['engine'] = {'busy_cpu_ms': 'text', 'children_cpu_ms': float('nan'), 'unheld_busy_ms': 3.0}
    snapshot['traces'] = _good_tree(2, 400.0)

    tm.merge_subprocess_metrics(_ended(tm, snapshot))

    # The figures that are not numbers are left out: the block keeps what the start snapshot set
    assert tm._engine_block == {'busy_cpu_ms': 0.0, 'children_cpu_ms': 0.0, 'unheld_busy_ms': 3.0}
    assert _taken(posts) == [('b', {'tokens': 2.0}, 0)]


def test_an_unclaimed_open_trees_figure_that_is_not_a_number_is_left_out_and_later_trees_are_taken(
    fake_psutil, monkeypatch
):
    """R530: a tree nobody has claimed yet keeps its split figures at their highest; one that is text is left out."""
    tm, _, posts = _engine_metrics(fake_psutil, {2: 'b'})
    snapshot = _snapshot(0.0, 0.0)
    snapshot['traces'] = {
        '9': {'timers': {'cpu_thread': 4.0, 'cpu_child': 'text'}, 'counters': {}, 'closed': False},
        **_good_tree(2, 400.0),
    }

    tm.merge_subprocess_metrics(_ended(tm, snapshot))

    assert tm._unclaimed[9] == {'cpu_thread': 4.0, 'cpu_child': 0.0}
    assert _taken(posts) == [('b', {'tokens': 2.0}, 0)]


def test_an_orphaned_trees_figure_that_is_not_a_number_is_read_as_nothing(fake_psutil, monkeypatch):
    """R530: a closed copy that waits for its claim is read for the CPU split; a figure that is text counts as 0."""
    tm, _, _posts = _engine_metrics(fake_psutil, {})
    snapshot = _snapshot(0.0, 0.0)
    snapshot['traces'] = {'9': {'timers': {'cpu_thread': 4.0, 'cpu_child': 'text'}, 'counters': {}, 'closed': True}}

    tm.merge_subprocess_metrics(snapshot)

    assert tm._unclaimed_trees()[9] == {'cpu_thread': 4.0, 'cpu_child': 0.0}


def test_a_trees_gpu_figure_that_is_not_finite_is_left_out(fake_psutil, monkeypatch):
    """R530: a tree copy's timers: an infinite or text figure is left out; the tree's other figures are taken."""
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a'})
    snapshot = _snapshot(0.0, 0.0)
    snapshot['traces'] = {
        '1': {
            'timers': {'gpu_compute': float('inf'), 'gpu_memory': 'text', 'hold_time': 9.0},
            'counters': {},
            'closed': True,
        }
    }

    tm.merge_subprocess_metrics(_ended(tm, snapshot))

    assert _taken(posts) == []
    assert tm._final_usage[1].timers == {'hold_time': 9.0}


def test_a_late_copys_gpu_figure_that_is_not_finite_adds_nothing(fake_psutil, monkeypatch):
    """R530: a late copy of a final tree: an infinite figure is left out, so it adds nothing to what was taken."""
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a'})
    tm.merge_subprocess_metrics(_gpu_copy(1, 600.0, closed=True))
    tm.end_tree(1)
    assert _taken(posts) == [('a', {'tokens': 3.0}, 0)]

    tm.merge_subprocess_metrics(_gpu_copy(1, float('inf'), closed=True))

    assert _taken(posts) == [('a', {'tokens': 3.0}, 0)]


def test_a_snapshot_with_one_bad_tree_bills_the_other_trees_exactly_as_without_it(fake_psutil, monkeypatch):
    """R530: the good trees of a snapshot are billed the same whether or not it also carries a tree whose figures are bad."""

    def billed(with_bad_tree):
        tm, _, posts = _engine_metrics(fake_psutil, {1: 'a', 2: 'b', 3: 'c'})
        snapshot = _snapshot(0.0, 0.0)
        traces = {}
        if with_bad_tree:
            traces['3'] = {
                'timers': {'gpu_compute': float('inf'), 'gpu_memory': float('nan'), 'cpu_child': 'text'},
                'counters': {'pages': float('nan'), 'rows': 'text'},
                'closed': True,
            }
        traces.update(_good_tree(1, 200.0))
        traces.update(_good_tree(2, 400.0))
        snapshot['traces'] = traces
        tm.merge_subprocess_metrics(_ended(tm, snapshot))
        return [post for post in _taken(posts) if post[0] in ('a', 'b')], [
            post for post in _taken(posts) if post[0] == 'c'
        ]

    good_without, _ = billed(False)
    good_with, bad = billed(True)
    assert good_with == good_without == [('a', {'tokens': 1.0}, 0), ('b', {'tokens': 2.0}, 0)]
    assert bad == []


def test_a_negative_figure_is_left_out_like_any_other_that_is_not_a_figure(fake_psutil, monkeypatch):
    """R530: the engine writes no negative timer or count, so a negative one is left out, in a tree copy and the engine block."""
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a'})
    snapshot = _snapshot(0.0, 0.0)
    snapshot['engine'] = {'busy_cpu_ms': -50.0, 'children_cpu_ms': 0.0}
    snapshot['traces'] = {
        '1': {
            'timers': {'gpu_compute': 200.0, 'cpu_child': -7.0},
            'counters': {_LLM_INPUT: -5, 'calls': 2},
            'closed': True,
        }
    }

    tm.merge_subprocess_metrics(_ended(tm, snapshot))

    assert tm._engine_block['busy_cpu_ms'] == 0.0  # the start snapshot's value stands
    assert 'cpu_child' not in tm._final_usage[1].timers
    assert tm._final_usage[1].counters == {'calls': 2}
    assert _taken(posts) == [('a', {'tokens': 1.0}, 0)]


def _owner_gpu_line(fake_psutil, monkeypatch, snapshots):
    """A private engine's owner GPU line as the ledger holds it after each report (None: a report with no snapshot first)."""
    held = {}

    async def apply_debit(**row):
        # Each line is a cumulative total under one key per run: a write replaces the row
        held[row['description']] = row['amount']
        return True

    monkeypatch.setattr(sys.modules['ai.account'].account, 'apply_debit', apply_debit)
    tm, _ = _make_metrics(fake_psutil)
    tm.org_id, tm.user_id, tm.team_id, tm.billing_run_id = 'org-1', 'user-a', 'team-1', 'run-1'
    lines = []
    for snapshot in snapshots:
        if snapshot is not None:
            tm.merge_subprocess_metrics(snapshot)
        asyncio.run(tm._report_to_billing_system())
        lines.append(round(held.get('gpu_inference', 0.0), 6))
    return lines


def test_a_gpu_timer_that_turns_invalid_leaves_the_owner_charged_its_last_valid_figure(fake_psutil, monkeypatch):
    """CodeRabbit (#3795, Acem1): an invalid figure leaves the last valid one in place; the charge is the valid sequence's.

    600 ms of GPU at 0.005 tokens/ms is a 3-token owner line, then a snapshot
    whose GPU timer is text, then 700 ms. On the tip the text raised while
    the snapshot was converted, so nothing of that snapshot was taken (its
    other figures and trees with it) and the line stayed at 3. On this PR's
    earlier head the timer was dropped: the next report replaced the line
    with 0 until a valid figure came back, and a run whose last snapshot was
    the invalid one was charged nothing for its GPU. Now the line is what the
    valid snapshots alone make, report for report.
    """
    valid, invalid, again = ({'timers': {'gpu_compute': ms}} for ms in (600.0, 'text', 700.0))

    with_invalid = _owner_gpu_line(fake_psutil, monkeypatch, [valid, invalid, again])
    valid_alone = _owner_gpu_line(fake_psutil, monkeypatch, [valid, None, again])

    assert with_invalid == valid_alone == [3.0, 3.0, 3.5]
    # A run whose last snapshot is the invalid one keeps the line its last valid figure made
    assert _owner_gpu_line(fake_psutil, monkeypatch, [valid, invalid]) == [3.0, 3.0]


def _owner_lines_across_a_rate_change(fake_psutil, monkeypatch, name, rate):
    """A private engine's owner debit lines as the ledger holds them after a report at the test rates, and after one more with ``name`` at ``rate``."""
    held = {}

    async def apply_debit(**row):
        # Each line is a cumulative total under one key per run: a write replaces the row
        held[row['description']] = row['amount']
        return True

    monkeypatch.setattr(sys.modules['ai.account'].account, 'apply_debit', apply_debit)
    tm, _ = _make_metrics(fake_psutil)
    tm.org_id, tm.user_id, tm.team_id, tm.billing_run_id = 'org-1', 'user-a', 'team-1', 'run-1'
    # The owner's measured CPU and the engine's GPU figures, each a positive line at the test rates
    tm._owner_cpu_ms = 4000.0
    tm.merge_subprocess_metrics({'timers': {'gpu_compute': 600.0, 'gpu_memory': 3.0}})
    asyncio.run(tm._report_to_billing_system())
    before = dict(held)
    rates = {**_TEST_BILLING_RATES, name: rate}
    monkeypatch.setattr(sys.modules['ai.account'].account.get_billing_rates, 'return_value', rates)
    asyncio.run(tm._report_to_billing_system())
    return before, dict(held)


@pytest.mark.parametrize('rate', [float('nan'), float('inf'), float('-inf')], ids=['nan', 'inf', '-inf'])
@pytest.mark.parametrize('name', ['cpu_compute', 'gpu_compute', 'gpu_memory'])
def test_a_rate_that_is_not_a_finite_number_never_lowers_an_owner_line_already_written(
    fake_psutil, monkeypatch, name, rate
):
    """A cumulative line replaces its row: priced at a rate that is no number, it would take back charges already posted.

    Such a rate is read as one that cannot be read: that resource's line is
    not written in that report, so the row the last valid report wrote stands.
    """
    before, after = _owner_lines_across_a_rate_change(fake_psutil, monkeypatch, name, rate)
    assert set(before) == {'cpu_utilization', 'gpu_inference', 'gpu_memory'}
    assert all(amount > 0 for amount in before.values())
    for line, amount in before.items():
        assert after[line] >= amount, (line, amount, after[line])


@pytest.mark.parametrize('rate', [float('nan'), float('inf'), 'text', None], ids=['nan', 'inf', 'text', 'none'])
def test_a_rate_that_is_not_a_finite_number_posts_nothing_for_a_request(monkeypatch, rate):
    """The per-request path prices nothing at such a rate, and never raises out of the report for it."""
    rates = {**_TEST_BILLING_RATES, 'gpu_compute': rate}
    monkeypatch.setattr(sys.modules['ai.account'].account.get_billing_rates, 'return_value', rates)
    usage = task_metrics.TraceUsage(control_key='a', timers={'gpu_compute': 600.0, 'gpu_memory': 3.0})
    assert task_metrics.TaskMetrics._priced(usage) == [('gpu_memory', 'tokens', 6.0)]


_UNUSABLE_RATES = pytest.mark.parametrize(
    'rate', [None, 'text', float('nan'), float('inf')], ids=['none', 'text', 'nan', 'inf']
)


@_UNUSABLE_RATES
def test_a_cpu_rate_that_is_no_price_posts_no_share_and_still_counts_the_windows_requests(
    fake_psutil, monkeypatch, rate
):
    """A shared engine's split at a ``cpu_compute`` rate that is no positive finite number: no share, every count posted.

    The window is taken once its charges are worked out, so whatever its
    posting loop does not post is lost: at such a rate each control's
    requests are posted with no tokens, as a control with no share's are,
    and nothing is charged against its bound.
    """
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a', 2: 'b'})
    _window(tm, 3000.0, 0.0, t1=(200.0, 0.0, 0.0, False), t2=(1800.0, 0.0, 0.0, False))
    tm._in_flight['a'].requests = 2
    tm._in_flight['b'].requests = 3
    rates = {**_TEST_BILLING_RATES, 'cpu_compute': rate}
    monkeypatch.setattr(sys.modules['ai.account'].account.get_billing_rates, 'return_value', rates)

    raised = None
    try:
        tm._bill_cpu()
    except Exception as e:  # noqa: BLE001 - what the split raised is asserted last, after what it left behind
        raised = e

    # The window was taken, and each control's requests posted with it, with no tokens
    assert tm._busy_cpu_ms == 0.0
    assert sorted(posts) == [('a', {'tokens': 0.0}, 2), ('b', {'tokens': 0.0}, 3)]
    assert posts.shares == []
    assert tm._in_flight['a'].charged_ms == 0.0 and tm._in_flight['b'].charged_ms == 0.0
    assert raised is None


@_UNUSABLE_RATES
def test_a_claim_landing_at_a_cpu_rate_that_is_no_price_posts_no_share_and_takes_the_snapshot(
    fake_psutil, monkeypatch, rate
):
    """X's tree is claimed with 0.5 reserved while ``cpu_compute`` is no positive finite number: nothing is posted for it.

    The claim lands while a snapshot is merged: the rest of that snapshot
    (A's next figures) is taken all the same, and the reserved share goes
    to nobody, as a share at a rate that is no price does.
    """
    owners = {1: 'a'}
    tm, _, posts = _engine_metrics(fake_psutil, owners)
    _window(tm, 600.0, 0.0, t1=(100.0, 0.0, 0.0, False), t2=(500.0, 0.0, 0.0, True))
    _report(tm, monkeypatch)
    assert tm._reserved == pytest.approx({2: 500.0})
    posts.clear()
    rates = {**_TEST_BILLING_RATES, 'cpu_compute': rate}
    monkeypatch.setattr(sys.modules['ai.account'].account.get_billing_rates, 'return_value', rates)

    owners[2] = 'x'
    raised = None
    try:
        _window(tm, 700.0, 0.0, t1=(200.0, 0.0, 0.0, False))
    except Exception as e:  # noqa: BLE001 - what the merge raised is asserted last, after what it left behind
        raised = e

    assert tm.traces[1].timers['cpu_thread'] == 200.0
    assert 2 not in tm._orphans and tm._reserved == {}
    assert posts.shares == []
    assert tm._in_flight['x'].charged_ms == 0.0
    assert raised is None


def test_an_invalid_engine_wide_figure_leaves_the_last_valid_one_and_a_valid_one_replaces_it(fake_psutil):
    """R530: the engine-wide timers and counters; a valid figure replaces (never adds), a name no longer carried goes."""
    tm, _ = _make_metrics(fake_psutil)
    tm.merge_subprocess_metrics({'timers': {'gpu_compute': 600.0, 'hold_time': 5.0}, 'counters': {'calls': 2}})

    tm.merge_subprocess_metrics(
        {'timers': {'gpu_compute': float('nan'), 'hold_time': 'text'}, 'counters': {'calls': None}}
    )
    assert tm._subprocess_timers == {'gpu_compute': 600.0, 'hold_time': 5.0}
    assert tm._subprocess_counters == {'calls': 2.0}

    # A figure map that is not a map takes nothing back either
    tm.merge_subprocess_metrics({'timers': None, 'counters': 'text'})
    assert tm._subprocess_timers == {'gpu_compute': 600.0, 'hold_time': 5.0}
    assert tm._subprocess_counters == {'calls': 2.0}

    # The snapshot is absolute: a valid figure replaces the one kept, and a name it does not carry is no longer kept
    tm.merge_subprocess_metrics({'timers': {'gpu_compute': 100.0}, 'counters': {}})
    assert tm._subprocess_timers == {'gpu_compute': 100.0}
    assert tm._subprocess_counters == {}


def test_an_orphaned_trees_invalid_figure_leaves_its_last_valid_one_in_place(fake_psutil, monkeypatch):
    """R530: a closed copy waiting for its claim keeps the tree's last valid figure: its open one held, else an earlier closed copy's."""
    tm, _, _posts = _engine_metrics(fake_psutil, {})

    def copy(cpu_thread, cpu_child, closed):
        snapshot = _snapshot(0.0, 0.0)
        snapshot['traces'] = {
            '9': {'timers': {'cpu_thread': cpu_thread, 'cpu_child': cpu_child}, 'counters': {}, 'closed': closed}
        }
        return snapshot

    tm.merge_subprocess_metrics(copy(4.0, 6.0, closed=False))
    tm.merge_subprocess_metrics(copy(5.0, 'text', closed=True))
    assert tm._unclaimed_trees()[9] == {'cpu_thread': 5.0, 'cpu_child': 6.0}

    tm.merge_subprocess_metrics(copy(float('inf'), 7.0, closed=True))
    assert tm._unclaimed_trees()[9] == {'cpu_thread': 5.0, 'cpu_child': 7.0}


def test_numeric_text_is_not_a_figure(fake_psutil, monkeypatch):
    """CodeRabbit (#3795, Acem0): only a JSON number is a figure; text that reads as a number ("7e2") is left out, never 700."""
    assert [task_metrics._finite(value) for value in ('7e2', '600', 'nan', True)] == [None] * 4
    assert [task_metrics._finite(value) for value in (7e2, 3, 0)] == [700.0, 3.0, 0.0]

    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a'})
    counters = {_LLM_INPUT: '7e2', 'calls': '3', 'rows': 4}
    tm.merge_subprocess_metrics(_ended(tm, _tree_copy(1, counters, gpu_ms=200.0)))

    assert tm._final_usage[1].counters == {'rows': 4}
    assert not tm.control_advisory('a')
    assert _taken(posts) == [('a', {'tokens': 1.0}, 0)]


# ---------------------------------------------------------------------------
# A snapshot figure above what the engine can write (a timer over its bound,
# a count over its bound) is not a figure, and no priced amount is ever one
# that is not finite
# ---------------------------------------------------------------------------

#: The engine's bounds: the most a timer and a counter can hold in a snapshot it writes
_TIMER_MAX = 1e12
_COUNTER_MAX = 2**53

#: Figures no engine writes; the second times a rate above 1 is infinite
_OVER_BOUND = [1e308, 1.7e308]


def _all_finite_and_within(amounts, most):
    """Whether every amount is a finite number from 0 to ``most``."""
    return all(math.isfinite(amount) and 0 <= amount <= most for amount in amounts)


@pytest.mark.parametrize('figure', _OVER_BOUND)
@pytest.mark.parametrize('name, line', [('gpu_compute', 'gpu_inference'), ('gpu_memory', 'gpu_memory')])
def test_an_over_bound_gpu_timer_charges_a_private_engines_owner_a_finite_bounded_amount(
    fake_psutil, monkeypatch, name, line, figure
):
    """The owner path: a GPU timer of 1e308 (or 1.7e308, whose product with the rate is infinite) is not a figure.

    Nothing is charged for it, and what the owner's debit lines and the
    task's status carry is finite and no more than the engine's bound at the
    rate.
    """
    held = {}

    async def apply_debit(**row):
        held[row['description']] = row['amount']
        return True

    monkeypatch.setattr(sys.modules['ai.account'].account, 'apply_debit', apply_debit)
    tm, status = _make_metrics(fake_psutil)
    tm.org_id, tm.user_id, tm.team_id, tm.billing_run_id = 'org-1', 'user-a', 'team-1', 'run-1'
    most = _TIMER_MAX * _TEST_BILLING_RATES[name]

    tm.merge_subprocess_metrics({'timers': {name: figure}, 'counters': {}})
    asyncio.run(tm._report_to_billing_system())

    shown = [status.tokens.gpu_inference, status.tokens.gpu_memory, status.tokens.cpu_utilization, status.tokens.total]
    assert _all_finite_and_within(shown, most)
    assert _all_finite_and_within(held.values(), most)
    assert _all_finite_and_within(tm._exact_tokens.values(), most)
    # Not a figure the engine wrote: nothing was charged for it
    assert held.get(line, 0.0) == 0.0


@pytest.mark.parametrize('figure', _OVER_BOUND)
@pytest.mark.parametrize('name', ['gpu_compute', 'gpu_memory'])
@pytest.mark.parametrize('shared', [True, False], ids=['shared', 'private'])
def test_an_over_bound_gpu_timer_on_a_request_tree_charges_its_caller_a_finite_bounded_amount(
    fake_psutil, monkeypatch, shared, name, figure
):
    """The per-request path: a tree's GPU timer of 1e308 or 1.7e308 is not a figure, so its caller is posted nothing for it."""
    tm, status, posts = _engine_metrics(fake_psutil, {1: 'a'}, shared=shared)
    snapshot = _snapshot(0.0, 0.0)
    snapshot['traces'] = {'1': {'timers': {name: figure, 'hold_time': 9.0}, 'counters': {}, 'closed': True}}

    tm.merge_subprocess_metrics(_ended(tm, snapshot))
    _report(tm, monkeypatch)

    posted = [amount for _key, tokens, _requests in posts for amount in tokens.values()]
    assert _all_finite_and_within(posted, _TIMER_MAX * _TEST_BILLING_RATES[name])
    assert _taken(posts) == []
    assert tm._final_usage[1].timers == {'hold_time': 9.0}
    assert _all_finite_and_within([status.tokens.gpu_inference, status.tokens.gpu_memory, status.tokens.total], 0.0)
    shown = tm.control_tokens('a')
    assert _all_finite_and_within([shown['gpu_inference'], shown['gpu_memory'], shown['total']], 0.0)


@pytest.mark.parametrize('figure', _OVER_BOUND)
def test_an_over_bound_gpu_timer_leaves_the_last_valid_figure_charged(fake_psutil, monkeypatch, figure):
    """600 ms of GPU, then a figure no engine writes, then 700 ms: the owner's line is the valid figures' alone (3, 3, 3.5).

    On a request tree the same: its open copy's 600 ms stays its figure when
    its last copy carries the over-bound one, and its caller is posted 3 tokens.
    """
    valid, over, again = ({'timers': {'gpu_compute': ms}} for ms in (600.0, figure, 700.0))
    assert _owner_gpu_line(fake_psutil, monkeypatch, [valid, over, again]) == [3.0, 3.0, 3.5]

    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a'})
    tm.merge_subprocess_metrics(_gpu_copy(1, 600.0, closed=False))
    tm.merge_subprocess_metrics(_ended(tm, _gpu_copy(1, figure, closed=True)))
    assert _taken(posts) == [('a', {'tokens': 3.0}, 0)]


def test_a_figure_at_the_engines_bound_is_a_figure_and_one_above_it_is_not():
    """The engine holds a timer at 1e12 and a count at 2**53: those are figures, anything above is left out."""
    from ai import constants
    from ai.web.metrics.metrics import _COUNTER_MAX as engine_counter_max, _TIMER_MAX as engine_timer_max

    # One pair of bounds: what the engine holds its figures at is what the server takes them up to
    engine_bounds = (engine_timer_max, engine_counter_max)
    assert engine_bounds == (constants.CONST_TIMER_MAX, constants.CONST_COUNTER_MAX) == (_TIMER_MAX, _COUNTER_MAX)
    assert task_metrics._finite(_TIMER_MAX) == _TIMER_MAX
    assert [task_metrics._finite(value) for value in (1.0000001e12, 10**13, 1e308, 1.7e308, 10**400)] == [None] * 5
    counters = {'held': _COUNTER_MAX, 'over': _COUNTER_MAX + 1, 'huge': 10**30, 'float': 1e308, 'calls': 3}
    assert task_metrics._whole_counts(counters) == {'held': _COUNTER_MAX, 'calls': 3}


@pytest.mark.parametrize('figure', [*_OVER_BOUND, 10**30])
def test_an_over_bound_counter_is_left_out_of_a_tree_and_of_the_engines_counters(fake_psutil, monkeypatch, figure):
    """A count above the engine's bound is not a count: a tree keeps its other counters, the engine-wide ones their last valid value."""
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a'})
    tm.merge_subprocess_metrics({'timers': {}, 'counters': {'calls': 2}})
    snapshot = _tree_copy(1, {_LLM_INPUT: figure, 'pages': figure, 'rows': 4}, gpu_ms=200.0)
    snapshot['counters'] = {'calls': figure}

    tm.merge_subprocess_metrics(_ended(tm, snapshot))

    assert tm._final_usage[1].counters == {'rows': 4}
    assert tm._subprocess_counters == {'calls': 2.0}
    assert not tm.control_advisory('a')
    assert _taken(posts) == [('a', {'tokens': 1.0}, 0)]


@pytest.mark.parametrize('figure', [*_OVER_BOUND, _COUNTER_MAX + 1])
def test_an_over_bound_figure_is_never_priced_whatever_is_billable(monkeypatch, figure):
    """``_priced`` itself, with a counter and a timer on the allow-list: a figure above the engine's bound is priced nothing.

    The same names at the bound are priced, a finite amount.
    """
    billable = task_metrics.BillableMetrics(names=frozenset({'gpu_compute', 'gpu_memory', 'pages'}), prefixes=())
    monkeypatch.setattr(task_metrics, 'CONST_BILLABLE_METRICS', billable)
    rates = {**_TEST_BILLING_RATES, 'pages': 2.0}
    monkeypatch.setattr(sys.modules['ai.account'].account.get_billing_rates, 'return_value', rates)

    over = task_metrics.TraceUsage(
        control_key='a',
        timers={'gpu_compute': float(figure), 'gpu_memory': float(figure)},
        counters={'pages': figure},
    )
    assert task_metrics.TaskMetrics._priced(over) == []

    held = task_metrics.TraceUsage(control_key='a', timers={'gpu_memory': _TIMER_MAX}, counters={'pages': _COUNTER_MAX})
    assert task_metrics.TaskMetrics._priced(held) == [
        ('gpu_memory', 'tokens', _TIMER_MAX * 2.0),
        ('pages', 'pages', _COUNTER_MAX * 2.0),
    ]


def test_a_product_that_is_not_finite_is_priced_nothing(fake_psutil, monkeypatch):
    """A rate so large that a valid figure times it is infinite: nothing is posted, debited or shown for it.

    The figures are the engine's bound (a timer of 1e12) and a server-measured
    1 s of CPU; the rates make every product overflow.
    """
    rates = {**_TEST_BILLING_RATES, 'cpu_compute': 1.7e308, 'gpu_compute': 1.7e308, 'gpu_memory': 1.7e308}
    monkeypatch.setattr(sys.modules['ai.account'].account.get_billing_rates, 'return_value', rates)
    usage = task_metrics.TraceUsage(control_key='a', timers={'gpu_compute': _TIMER_MAX, 'gpu_memory': _TIMER_MAX})
    assert task_metrics.TaskMetrics._priced(usage) == []

    # A private engine's owner: its CPU line, its GPU lines and its status
    tm, status, _ = _engine_metrics(fake_psutil, {}, shared=False)
    _busy_cpu(tm, 1000.0)
    tm.merge_subprocess_metrics({'timers': {'gpu_compute': _TIMER_MAX, 'gpu_memory': _TIMER_MAX}, 'counters': {}})
    debit = _report(tm, monkeypatch)
    assert all(math.isfinite(call.kwargs['amount']) for call in debit.await_args_list)
    shown = [status.tokens.cpu_utilization, status.tokens.gpu_inference, status.tokens.gpu_memory, status.tokens.total]
    assert all(math.isfinite(amount) for amount in shown)

    # A shared engine's caller: its CPU share
    tm, status, posts = _engine_metrics(fake_psutil, {1: 'a'})
    _window(tm, 1000.0, 0.0, t1=(100.0, 0.0, 0.0, False))
    _report(tm, monkeypatch)
    assert all(math.isfinite(amount) for _key, tokens, _requests in posts for amount in tokens.values())
    assert math.isfinite(status.tokens.cpu_utilization) and math.isfinite(tm.control_tokens('a')['total'])


def test_an_owner_line_whose_product_turns_infinite_keeps_the_row_already_debited(fake_psutil, monkeypatch):
    """1 s of CPU and of GPU at 1e305 tokens/ms is debited; at 2 s each product overflows: both rows stand at 1e308."""
    rates = {**_TEST_BILLING_RATES, 'cpu_compute': 1e305, 'gpu_compute': 1e305}
    monkeypatch.setattr(sys.modules['ai.account'].account.get_billing_rates, 'return_value', rates)
    held = {}

    async def apply_debit(**row):
        # Each line is a cumulative total under one key per run: a write replaces the row
        held[row['description']] = row['amount']
        return True

    monkeypatch.setattr(sys.modules['ai.account'].account, 'apply_debit', apply_debit)
    tm, _, _ = _engine_metrics(fake_psutil, {}, shared=False)

    for ms in (1000.0, 2000.0):
        _busy_cpu(tm, 1000.0)
        tm.merge_subprocess_metrics({'timers': {'gpu_compute': ms}, 'counters': {}})
        asyncio.run(tm._report_to_billing_system())
        assert held['cpu_utilization'] == held['gpu_inference'] == pytest.approx(1e308), ms


@pytest.mark.parametrize('shared', [True, False], ids=['shared', 'private'])
def test_the_sums_of_many_figures_at_the_engines_bound_stay_finite(fake_psutil, monkeypatch, shared):
    """2000 request trees, each with every billable timer and its split timers at the engine's bound: every sum is finite."""
    count = 2000
    owners = {trace_id: f'c{trace_id % 7}' for trace_id in range(1, count + 1)}
    tm, status, posts = _engine_metrics(fake_psutil, owners, shared=shared)
    snapshot = _snapshot(_TIMER_MAX, _TIMER_MAX)
    at_bound = {'gpu_compute': _TIMER_MAX, 'gpu_memory': _TIMER_MAX, 'cpu_thread': _TIMER_MAX, 'cpu_child': _TIMER_MAX}
    snapshot['timers'] = {'gpu_compute': _TIMER_MAX, 'gpu_memory': _TIMER_MAX}
    snapshot['traces'] = {
        str(trace_id): {'timers': dict(at_bound), 'counters': {'pages': _COUNTER_MAX}, 'closed': True}
        for trace_id in range(1, count + 1)
    }
    _busy_cpu(tm, 5000.0)

    tm.merge_subprocess_metrics(_ended(tm, snapshot))
    debit = _report(tm, monkeypatch)

    posted = [amount for _key, tokens, _requests in posts for amount in tokens.values()]
    assert len(posted) >= count and all(math.isfinite(amount) for amount in posted)
    assert math.isfinite(sum(posted))
    assert all(math.isfinite(call.kwargs['amount']) for call in debit.await_args_list)
    assert all(math.isfinite(amount) for amount in tm._attributed.values())
    for field in ('cpu_utilization', 'gpu_inference', 'gpu_memory', 'total'):
        assert math.isfinite(getattr(status.tokens, field))
    for tokens in tm.all_control_tokens().values():
        assert math.isfinite(tokens['total'])
    for control in tm._controls.values():
        assert all(math.isfinite(ms) for ms in control.closed.values())


def test_an_over_bound_figure_in_the_engine_block_is_left_out(fake_psutil, monkeypatch):
    """The engine block feeds the health lines only; a figure in it above the engine's bound is left out like any other."""
    tm, _, _posts = _engine_metrics(fake_psutil, {})
    snapshot = _snapshot(0.0, 0.0)
    snapshot['engine'] = {'busy_cpu_ms': 1e308, 'children_cpu_ms': 1.7e308, 'unheld_busy_ms': 3.0}

    tm.merge_subprocess_metrics(snapshot)

    assert tm._engine_block == {'busy_cpu_ms': 0.0, 'children_cpu_ms': 0.0, 'unheld_busy_ms': 3.0}


@pytest.mark.parametrize('figure', _OVER_BOUND)
def test_an_over_bound_split_timer_weighs_nothing_in_a_shared_engines_split(fake_psutil, monkeypatch, figure):
    """B's tree carries a thread and a child figure no engine writes: they weigh nothing, and the charges stay finite.

    A, with 100 ms of thread CPU, and B, with a request in flight, are the
    window's controls: A pays its own 100 ms, and B's figures neither charge
    B nor scale A's share down.
    """
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a', 2: 'b'})
    _window(tm, 1000.0, 0.0, t1=(100.0, 0.0, 0.0, False), t2=(figure, figure, 0.0, False))
    _in_flight_for(tm, b=1.0)
    _report(tm, monkeypatch)

    assert _cpu_shares(posts) == pytest.approx({'a': 0.1})


def test_a_tree_whose_pricing_fails_still_shows_its_llm_counts(fake_psutil, monkeypatch):
    """CodeRabbit (#3781, AaL6E): the rates cannot be read when the tree is final; its LLM counts are shown all the same."""
    errors = []
    monkeypatch.setattr(task_metrics, 'error', errors.append)
    tm, _, _posts = _engine_metrics(fake_psutil, {1: 'a'})
    tm.merge_subprocess_metrics(_tree_copy(1, {_LLM_INPUT: 700}, gpu_ms=600.0))
    monkeypatch.setattr(
        sys.modules['ai.account'].account, 'get_billing_rates', MagicMock(side_effect=RuntimeError('rates unreachable'))
    )

    tm.end_tree(1)

    assert len(errors) == 1 and 'rates unreachable' in errors[0]
    assert tm.control_advisory('a') == {_LLM_INPUT: 700}


def _fail_rates_then_restore(monkeypatch):
    """The rates fail to read until the returned callable restores them."""
    account = sys.modules['ai.account'].account
    good = account.get_billing_rates.return_value
    monkeypatch.setattr(account, 'get_billing_rates', MagicMock(side_effect=RuntimeError('rates unreachable')))
    return lambda: monkeypatch.setattr(account, 'get_billing_rates', MagicMock(return_value=good))


def test_a_pricing_failure_then_a_late_copy_bills_what_it_billed_before_this_change(fake_psutil, monkeypatch):
    """Pins the billed amounts of that path as they are without R520 (the same test passes on the base's code).

    Pricing fails when the tree is made final (600 ms of GPU): nothing is
    billed and the tree is not remembered. Its late copy (800 ms) is claimed
    as a new tree and, made final, bills its whole figure once: 4 tokens.
    """
    monkeypatch.setattr(task_metrics, 'error', lambda *a, **k: None)
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a'})
    tm.merge_subprocess_metrics(_gpu_copy(1, 600.0, closed=True))
    restore = _fail_rates_then_restore(monkeypatch)
    tm.end_tree(1)
    assert [post for post in posts if post[1]] == []

    restore()
    tm.merge_subprocess_metrics(_gpu_copy(1, 800.0, closed=True))
    tm.end_tree(1)
    assert [post for post in posts if post[1]] == [('a', {'tokens': 4.0}, 0)]


def test_a_pricing_failure_then_a_late_copy_shows_the_llm_counts_once(fake_psutil, monkeypatch):
    """CodeRabbit (#3781, Aa9Ie): the late copy, claimed as a new tree, shows only what it adds to the counts already shown."""
    monkeypatch.setattr(task_metrics, 'error', lambda *a, **k: None)
    tm, _, _posts = _engine_metrics(fake_psutil, {1: 'a'})
    tm.merge_subprocess_metrics(_tree_copy(1, {_LLM_INPUT: 700}, gpu_ms=600.0))
    restore = _fail_rates_then_restore(monkeypatch)
    tm.end_tree(1)
    assert tm.control_advisory('a') == {_LLM_INPUT: 700}

    restore()
    tm.merge_subprocess_metrics(_tree_copy(1, {_LLM_INPUT: 800, _LLM_OUTPUT: 20}, gpu_ms=800.0))
    tm.end_tree(1)
    assert tm.control_advisory('a') == {_LLM_INPUT: 800, _LLM_OUTPUT: 20}


@pytest.mark.parametrize('report_between', [False, True], ids=['re-held-before-a-report', 'pruned-by-a-report'])
def test_a_released_control_held_again_shows_figures_that_never_go_down(fake_psutil, monkeypatch, report_between):
    """F75: a control releases the engine and holds it again; what it is shown continues, whether or not a report ran.

    Held again before the next billing report, its entry is kept. If a report
    ran in between, it pruned the released entry, and the figures it showed
    (its usage not charged and its "so far" tokens) are carried to the entry
    made again, so across the release and the re-hold nothing it sees goes
    down.
    """
    tm, _, _posts = _engine_metrics(fake_psutil, {1: 'a', 2: 'a'})
    tm.merge_subprocess_metrics(_ended(tm, _tree_copy(1, {_LLM_INPUT: 700}, gpu_ms=200.0)))
    assert tm.control_advisory('a') == {_LLM_INPUT: 700}
    tokens_before = tm.control_tokens('a')['total']

    tm.release_control('a')
    if report_between:
        _report(tm, monkeypatch)
        assert tm.control_advisory('a') is None  # pruned: no entry on this engine until it comes back
    tm.hold_control('a')
    tm.merge_subprocess_metrics(_ended(tm, _tree_copy(2, {_LLM_INPUT: 50}, gpu_ms=200.0)))

    assert tm.control_advisory('a') == {_LLM_INPUT: 750}
    # The carried figures plus the new tree's own (200 ms of GPU: 1.0 token), never the old tree's again
    assert tokens_before == 1.0
    assert tm.control_tokens('a')['total'] == tokens_before + 1.0


def test_the_figures_carried_for_pruned_controls_are_bounded(fake_psutil, monkeypatch):
    """F75: only the most recent CONST_CARRIED_CONTROLS_MAX pruned controls' figures are kept aside."""
    monkeypatch.setattr(task_metrics, 'CONST_CARRIED_CONTROLS_MAX', 2)
    owners = {1: 'a', 2: 'b', 3: 'c'}
    tm, _, _posts = _engine_metrics(fake_psutil, owners)
    for trace_id, key in owners.items():
        tm.merge_subprocess_metrics(_ended(tm, _tree_copy(trace_id, {_LLM_INPUT: trace_id})))
        tm.release_control(key)
    _report(tm, monkeypatch)
    assert list(tm._carried_shown) == ['b', 'c']


def test_a_release_a_prune_and_a_re_hold_bill_what_they_billed_before_this_change(fake_psutil, monkeypatch):
    """F75 changes the display only: the billed amounts of a release, a report's prune and a re-hold are unchanged (passes on the base)."""
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a', 2: 'a'})
    tm.merge_subprocess_metrics(_ended(tm, _gpu_copy(1, 200.0, closed=True)))
    tm.release_control('a')
    _report(tm, monkeypatch)
    tm.hold_control('a')
    tm.merge_subprocess_metrics(_ended(tm, _gpu_copy(2, 400.0, closed=True)))
    _report(tm, monkeypatch)

    assert [post for post in posts if post[1]] == [('a', {'tokens': 1.0}, 0), ('a', {'tokens': 2.0}, 0)]


def test_a_private_owner_is_never_debited_the_rounding_of_its_callers_usage(fake_psutil, monkeypatch):
    """CodeRabbit (#3750, APKhc): 0.05 tokens of GPU posted to a caller leave the owner's GPU line at zero.

    On the code before, the owner's lines were built from the status's
    figures, rounded to 0.1: 0.1 less the caller's exact 0.05 rounded up
    again, so the ledger took 0.1 from the owner for usage the caller's row
    already carried.
    """
    _with_llm_rate(monkeypatch)
    tm, status, posts = _engine_metrics(fake_psutil, {1: 'a'}, shared=False)
    snapshot = _snapshot(0.0, 0.0)
    snapshot['timers'] = {'gpu_compute': 10.0}
    snapshot['traces'] = {'1': {'timers': {'gpu_compute': 10.0}, 'counters': {}, 'closed': True}}
    tm.merge_subprocess_metrics(_ended(tm, snapshot))
    debit = _report(tm, monkeypatch)

    # 10 ms at 0.005 tokens/ms on the caller's row
    assert posts == [('a', {'tokens': 0.05}, 0)]
    lines = {call.kwargs['description']: call.kwargs['amount'] for call in debit.await_args_list}
    assert lines.get('gpu_inference', 0.0) == 0.0
    assert status.tokens.custom == {}


def test_a_new_monitoring_session_starts_with_no_posted_totals(fake_psutil, monkeypatch):
    """R235: the posted totals a shared engine's status shows belong to their session: a new monitoring session
    starts at nothing, and a start on a monitor still running changes nothing.
    """
    import contextlib

    _with_llm_rate(monkeypatch)
    tm, status, posts = _engine_metrics(fake_psutil, {1: 'a'})
    snapshot = _snapshot(0.0, 0.0)
    snapshot['timers'] = {'gpu_compute': 200.0}
    snapshot['counters'] = {_LLM_INPUT: 1500}
    snapshot['traces'] = {'1': {'timers': {'gpu_compute': 200.0}, 'counters': {_LLM_INPUT: 1500}, 'closed': True}}
    tm.merge_subprocess_metrics(_ended(tm, snapshot))
    _report(tm, monkeypatch)
    # The tree's GPU is priced; its LLM count is advisory, so nothing custom is posted
    assert tm._posted_fields == {'gpu_inference': 1.0} and tm._posted_custom == {}
    tm._posted_custom['custom_metric'] = 1.0  # a custom posting, as an older rule made, to see the reset clear it

    async def body():
        tm.start_monitoring()
        assert tm._posted_fields == {} and tm._posted_custom == {}
        # A start while the monitor runs is a no-op: what this session posted stays
        tm._posted_fields['gpu_inference'] = 1.0
        tm.start_monitoring()
        assert tm._posted_fields == {'gpu_inference': 1.0}
        tm._stop_monitoring.set()
        tm._monitoring_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await tm._monitoring_task

    asyncio.run(body())


def test_a_private_engine_shows_the_gpu_its_owner_is_debited(fake_psutil, monkeypatch):
    """The same 2,500 requests on a private engine: their rows carry 0, the owner's GPU line the 0.1, and the task shows that 0.1."""
    tm, status, posts = _engine_metrics(fake_psutil, {n: 'a' for n in range(1, 2501)}, shared=False)
    tm.merge_subprocess_metrics(_ended(tm, _gpu_requests(2500, 0.008)))
    debit = _report(tm, monkeypatch)

    assert _posted_tokens(posts) == 0.0
    lines = {call.kwargs['description']: call.kwargs['amount'] for call in debit.await_args_list}
    assert lines == {'gpu_inference': pytest.approx(0.1)}
    assert status.tokens.gpu_inference == pytest.approx(0.1)


# ---------------------------------------------------------------------------
# The health line: an engine whose requests measured little of its CPU (plan 4.4)
# ---------------------------------------------------------------------------


def _ops_lines(tm):
    """Record what the report puts on the ops stream."""
    lines = []

    async def ops(kind, body):
        lines.append((kind, body))

    tm._ops = ops
    return lines


def test_cpu_in_an_unlinked_child_puts_a_health_line_on_the_ops_stream(fake_psutil, monkeypatch):
    """5 s of children's CPU with only 0.2 s measured on the request's thread: measured 0.04."""
    tm, _, _ = _engine_metrics(fake_psutil, {1: 'a'})
    lines = _ops_lines(tm)
    _window(tm, 300.0, 5000.0, t1=(200.0, 0.0, 9000.0, False))
    _report(tm, monkeypatch)

    assert lines == [('cpu_measured', {'engineCpuMs': 5300.0, 'measuredMs': 200.0, 'measured': 0.038})]


def test_a_private_engine_sends_the_health_line_too(fake_psutil, monkeypatch):
    tm, _, _ = _engine_metrics(fake_psutil, {1: 'a'}, shared=False)
    lines = _ops_lines(tm)
    _window(tm, 2000.0, 0.0, t1=(100.0, 0.0, 0.0, False))
    _report(tm, monkeypatch)

    assert [kind for kind, _ in lines] == ['cpu_measured']


def test_no_health_line_when_the_requests_measured_most_of_the_cpu(fake_psutil, monkeypatch):
    """A linked child counts as measured: 0.5 s thread + 3 s child of 4 s is 0.875."""
    tm, _, _ = _engine_metrics(fake_psutil, {1: 'a'})
    lines = _ops_lines(tm)
    _window(tm, 1000.0, 3000.0, t1=(500.0, 3000.0, 0.0, False))
    _report(tm, monkeypatch)

    assert lines == []


def test_no_health_line_for_an_engine_that_used_under_a_second(fake_psutil, monkeypatch):
    tm, _, _ = _engine_metrics(fake_psutil, {})
    lines = _ops_lines(tm)
    _window(tm, 900.0, 0.0)
    _report(tm, monkeypatch)

    assert lines == []


def test_a_health_line_goes_out_once_per_report(fake_psutil, monkeypatch):
    tm, _, _ = _engine_metrics(fake_psutil, {})
    lines = _ops_lines(tm)
    _window(tm, 2000.0, 0.0)
    _report(tm, monkeypatch)
    _report(tm, monkeypatch)  # no CPU since the last report

    assert len(lines) == 1


def _with_unheld(snapshot, unheld_ms):
    """A snapshot whose engine block also carries the busy CPU counted while no request held a pipe."""
    snapshot['engine']['unheld_busy_ms'] = unheld_ms
    return snapshot


def test_a_busy_window_open_with_no_request_pipe_held_puts_a_line_on_the_ops_stream(fake_psutil, monkeypatch):
    """R106: 400 ms counted busy while the engine held no pipe for a request: a pipe nobody put back."""
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a'})
    lines = _ops_lines(tm)
    _busy_cpu(tm, 1000.0)
    tm.merge_subprocess_metrics(_with_unheld(_snapshot(1000.0, 0.0, t1=(900.0, 0.0, 0.0, False)), 400.0))
    _report(tm, monkeypatch)

    assert lines == [('cpu_busy_unheld', {'unheldBusyMs': 400.0, 'engineCpuMs': 1000.0})]
    assert _cpu_shares(posts) == pytest.approx({'a': 0.9})  # a diagnostic: A pays its own 900 ms as ever

    _busy_cpu(tm, 500.0)
    tm.merge_subprocess_metrics(_with_unheld(_snapshot(1500.0, 0.0, t1=(1400.0, 0.0, 0.0, False)), 400.0))
    _report(tm, monkeypatch)
    assert len(lines) == 1  # nothing more counted with no pipe held: no second line


def test_no_busy_window_line_on_an_engine_that_takes_pipes_of_its_own(fake_psutil, monkeypatch):
    """A listener's or a scan's engine holds pipes no request holds: its own work, not a pipe left out."""
    tm, _, _ = _engine_metrics(fake_psutil, {}, shared=False)
    tm._own_pipes = True
    lines = _ops_lines(tm)
    tm.merge_subprocess_metrics(_with_unheld(_snapshot(900.0, 0.0), 800.0))
    _report(tm, monkeypatch)

    assert lines == []


def test_busy_cpu_with_no_request_pipe_held_while_starting_up_puts_no_line(fake_psutil, monkeypatch):
    """What the engine counted before its CPU's starting point is startup: taken as seen, never judged."""
    tm, _, _ = _engine_metrics(fake_psutil, {}, start=False)
    lines = _ops_lines(tm)
    tm.merge_subprocess_metrics(_with_unheld(_snapshot(0.0, 0.0), 500.0))
    tm.set_service_up(True)
    tm.merge_subprocess_metrics(_with_unheld(_snapshot(0.0, 0.0), 500.0))
    tm.merge_subprocess_metrics(_with_unheld(_snapshot(900.0, 0.0), 550.0))
    _report(tm, monkeypatch)

    assert lines == []  # 50 ms since the starting point: under the line's floor


def test_a_failed_health_line_is_logged_and_the_report_still_bills(fake_psutil, monkeypatch):
    tm, _, _ = _engine_metrics(fake_psutil, {}, shared=False)
    logged = []
    monkeypatch.setattr(task_metrics, 'error', logged.append)

    async def ops(kind, body):
        raise RuntimeError('ops stream down')

    tm._ops = ops
    _window(tm, 2000.0, 0.0)
    debit = _report(tm, monkeypatch)

    assert any('health line' in line for line in logged)
    lines = {call.kwargs['description']: call.kwargs['amount'] for call in debit.await_args_list}
    assert lines['cpu_utilization'] == pytest.approx(2.0)


# ---------------------------------------------------------------------------
# Startup: the server's CPU samples count from service-up
# ---------------------------------------------------------------------------


def test_startup_cpu_is_never_charged_to_a_private_engines_owner(fake_psutil, monkeypatch):
    """6 s of CPU while starting up, then 2.5 s of busy samples after service-up: the owner pays the 2.5 s.

    Converted: the starting point used to be the engine block's first
    figures after service-up; it is service-up itself now, for the
    server's own samples (a busy sample before it is discarded, never
    carried into the first billed one).
    """
    tm, _, _ = _engine_metrics(fake_psutil, {}, shared=False, start=False)
    _busy_cpu(tm, 5000.0)  # models loading, a dependency installing
    tm.merge_subprocess_metrics(_snapshot(0.0, 5000.0))
    _report(tm, monkeypatch)  # a report while the pipeline is still starting
    assert tm._owner_cpu_ms == 0.0
    _busy_cpu(tm, 1000.0)

    tm.set_service_up(True)
    _busy_cpu(tm, 2500.0)
    debit = _report(tm, monkeypatch)

    lines = {call.kwargs['description']: call.kwargs['amount'] for call in debit.await_args_list}
    assert lines['cpu_utilization'] == pytest.approx(2.5)


def test_startup_cpu_is_never_split_among_a_shared_engines_callers(fake_psutil, monkeypatch):
    """The same on a shared engine: A's 3 s of measured CPU is scaled down to the 1 s of busy samples after service-up.

    Converted as the private engine's test is: service-up is the starting
    point. Were the 5 s of startup counted, S would be 6 s and A would pay
    all of its 3 s.
    """
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a'}, start=False)
    _busy_cpu(tm, 5000.0)
    tm.set_service_up(True)
    _busy_cpu(tm, 1000.0)
    tm.merge_subprocess_metrics(_snapshot(1000.0, 5000.0, t1=(3000.0, 0.0, 0.0, False)))
    _report(tm, monkeypatch)

    assert _cpu_shares(posts) == pytest.approx({'a': 1.0})


@pytest.mark.parametrize('shared', [False, True])
def test_an_engine_whose_pipeline_never_came_up_is_charged_nothing(fake_psutil, monkeypatch, shared):
    """A startup that fails: every sample's CPU is startup, charged to nobody, with no health line."""
    tm, _, posts = _engine_metrics(fake_psutil, {}, shared=shared, start=False)
    lines = _ops_lines(tm)
    _busy_cpu(tm, 5300.0)
    tm.merge_subprocess_metrics(_snapshot(300.0, 5000.0))
    debit = _report(tm, monkeypatch)

    assert tm._owner_cpu_ms == 0.0 and _cpu_shares(posts) == {} and lines == []
    debits = {call.kwargs['description']: call.kwargs['amount'] for call in debit.await_args_list}
    assert debits.get('cpu_utilization', 0.0) == 0.0


def test_the_report_after_the_pipeline_went_down_charges_what_it_used_while_up(fake_psutil, monkeypatch):
    """The final report comes after the pipeline goes down: the CPU of the busy samples while it was up is still charged.

    Converted: 1 s and 0.7 s of busy samples while up are charged; a
    sample after service went down is not, as one before it came up never is.
    """
    tm, _, _ = _engine_metrics(fake_psutil, {}, shared=False, start=False)
    tm.set_service_up(True)
    _busy_cpu(tm, 1000.0)
    _busy_cpu(tm, 700.0)
    tm.set_service_up(False)
    _busy_cpu(tm, 500.0)
    debit = _report(tm, monkeypatch)

    lines = {call.kwargs['description']: call.kwargs['amount'] for call in debit.await_args_list}
    assert lines['cpu_utilization'] == pytest.approx(1.7)


# ---------------------------------------------------------------------------
# Busy windows: only the CPU of samples during which the server knew work was in progress is billed
# ---------------------------------------------------------------------------


class _Clock:
    """A ``time.monotonic`` stand-in the test moves by hand."""

    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now


def _monotonic(monkeypatch):
    """Drive the in-flight wall time from a hand-moved clock."""
    clock = _Clock()
    monkeypatch.setattr(task_metrics.time, 'monotonic', clock)
    return clock


def _sample(tm, ms):
    """One sample in which the server measured ``ms`` of the engine tree's CPU, busy or not as the requests in flight say."""
    tm._sample_cpu_ms = ms
    tm._accumulate_sample(0.25)


@pytest.mark.parametrize('shared', [True, False], ids=['shared', 'private'])
def test_idle_samples_are_never_billed(fake_psutil, monkeypatch, shared):
    """3 s of CPU with no request in flight (a listener's own loop, a warm engine): nobody pays it, on any engine."""
    tm, status, posts = _engine_metrics(fake_psutil, {1: 'a'}, shared=shared)
    for _ in range(3):
        _sample(tm, 1000.0)
    debit = _report(tm, monkeypatch)

    assert (tm._busy_cpu_ms, tm._owner_cpu_ms, tm._cpu_seconds) == (0.0, 0.0, pytest.approx(3.0))
    assert _cpu_shares(posts) == {} and status.tokens.cpu_utilization == 0.0
    debit.assert_not_awaited()


def test_a_sample_is_busy_when_a_request_was_in_flight_at_any_point_during_it(fake_psutil, monkeypatch):
    """A request sent and answered between two samples makes the next sample busy; the one after is idle again.

    Converted: busy used to mean a binding open; it means a request the
    server forwarded is in flight now (the busy note, R190 v3).
    """
    _monotonic(monkeypatch)
    tm, _, _ = _engine_metrics(fake_psutil, {}, shared=False, seeded=False)
    tm.request_began('a')
    tm.request_ended('a')
    _sample(tm, 400.0)  # the request was in flight during it
    _sample(tm, 300.0)  # nothing in flight since the last sample
    tm.request_began('a')
    _sample(tm, 200.0)
    _sample(tm, 100.0)  # still in flight
    tm.request_ended('a')

    assert (tm._busy_cpu_ms, tm._idle_cpu_ms) == (pytest.approx(700.0), pytest.approx(300.0))


@pytest.mark.parametrize('shared', [True, False], ids=['shared', 'private'])
def test_a_stale_open_binding_with_no_request_in_flight_bills_no_cpu(fake_psutil, monkeypatch, shared):
    """R190 review #1: a pipe the engine reaped idle leaves its binding open on the server; its idle CPU is billed to nobody.

    A's binding is admitted and never ended (the engine reaped the pipe and
    told the server nothing). B's one request is in flight for 250 ms, in
    which the engine used 300 ms; the 5 s that follow are idle. B pays its
    300 ms (the owner, on a private engine), A pays nothing, and A's request
    is still counted. On the code before, the open binding made every sample
    busy and all 5.3 s were billed (B, with 300 ms of work, paying them on a
    shared engine).
    """
    clock = _monotonic(monkeypatch)
    tm, _, posts = _engine_metrics(fake_psutil, {}, shared=shared, seeded=False)
    tm._attribute_control = lambda key: _owned_by(key)
    tm.open_binding('a')  # admitted, never ended
    tm.open_binding('b')
    tm.request_began('b')
    clock.now += 0.25
    tm.request_ended('b')
    _sample(tm, 300.0)
    for _ in range(5):
        clock.now += 0.25
        _sample(tm, 1000.0)
    assert (tm._busy_cpu_ms, tm._idle_cpu_ms) == (pytest.approx(300.0), pytest.approx(5000.0))
    debit = _report(tm, monkeypatch)

    if shared:
        assert _cpu_shares(posts) == pytest.approx({'b': 0.3})
        assert ('a', {'tokens': 0.0}, 1) in posts
        debit.assert_not_awaited()
    else:
        lines = {call.kwargs['description']: call.kwargs['amount'] for call in debit.await_args_list}
        assert lines['cpu_utilization'] == pytest.approx(0.3)
        assert posts == [('a', {'tokens': 0.0}, 1), ('b', {'tokens': 0.0}, 1)]


def test_a_private_engine_running_its_own_source_is_busy_from_service_up(fake_psutil, monkeypatch):
    """A scan reads on its own, through no binding: every sample after service-up is busy, its owner pays them all."""
    tm, _, _ = _engine_metrics(fake_psutil, {}, shared=False, start=False)
    tm._own_source = True
    _sample(tm, 9000.0)  # starting up: never billed
    tm.set_service_up(True)
    _sample(tm, 1000.0)
    _sample(tm, 1500.0)
    debit = _report(tm, monkeypatch)

    lines = {call.kwargs['description']: call.kwargs['amount'] for call in debit.await_args_list}
    assert lines['cpu_utilization'] == pytest.approx(2.5)


def test_a_private_engines_owner_pays_the_busy_cpu_whatever_the_engine_block_and_thread_cpu_say(
    fake_psutil, monkeypatch
):
    """S is 2 s of busy samples: the owner pays 2 s, though the engine block says 50 s and the requests 30 s."""
    _monotonic(monkeypatch)
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a'}, shared=False)
    tm.request_began('a')
    _sample(tm, 1200.0)
    _sample(tm, 700.0)
    tm.request_ended('a')
    _sample(tm, 100.0)  # the request was answered during it: busy
    _sample(tm, 5000.0)  # idle
    tm.merge_subprocess_metrics(_snapshot(40000.0, 10000.0, t1=(30000.0, 0.0, 0.0, True)))
    debit = _report(tm, monkeypatch)

    lines = {call.kwargs['description']: call.kwargs['amount'] for call in debit.await_args_list}
    assert lines['cpu_utilization'] == pytest.approx(2.0)
    assert _cpu_shares(posts) == {}


# ---------------------------------------------------------------------------
# Who pays on a shared engine: each control's own measured CPU, the in-flight fallback, the per-control bound
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ('block', 'threads', 'expected'),
    [
        ((0.0, 0.0), (100.0, 300.0), {'a': 0.1, 'b': 0.3}),
        ((1e9, 1e9), (100.0, 300.0), {'a': 0.1, 'b': 0.3}),
        ((10.0, 0.0), (1e6, 3e6), {'a': 0.25, 'b': 0.75}),
    ],
    ids=['no_block', 'huge_block', 'huge_thread_cpu'],
)
def test_a_windows_charges_never_total_more_than_s_whatever_the_engine_block_or_thread_cpu_say(
    fake_psutil, monkeypatch, block, threads, expected
):
    """S is 1 s of busy samples: A and B pay their own 100 and 300 ms, or 4 s of figures scaled down to 250 and 750 ms.

    The engine block moves nothing; thread CPU over S is scaled by
    1000 / 4e6, so the window never charges more than S.
    """
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a', 2: 'b'})
    _busy_cpu(tm, 1000.0)
    tm.merge_subprocess_metrics(_snapshot(*block, t1=(threads[0], 0.0, 0.0, False), t2=(threads[1], 0.0, 0.0, True)))
    _report(tm, monkeypatch)

    shares = _cpu_shares(posts)
    assert shares == pytest.approx(expected)
    assert sum(shares.values()) <= 1.0 + 1e-9


def test_thread_cpu_over_s_is_scaled_down(fake_psutil, monkeypatch):
    """T > S: A and B measured 1.5 s and 0.5 s on their threads of a 1 s window: they pay 750 and 250 ms, never more than S."""
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a', 2: 'b'})
    _busy_cpu(tm, 1000.0)
    tm.merge_subprocess_metrics(_snapshot(0.0, 0.0, t1=(1500.0, 0.0, 0.0, False), t2=(500.0, 0.0, 0.0, False)))
    _report(tm, monkeypatch)

    assert _cpu_shares(posts) == pytest.approx({'a': 0.75, 'b': 0.25})


def test_a_control_pays_its_own_measured_cpu_and_no_more(fake_psutil, monkeypatch):
    """T < S: of a 1 s window A measured 100 ms and B 300 ms on their requests: A pays 100 ms, B 300 ms, 400 ms in all.

    Each pays its own ``cpu_thread + cpu_child`` at 0.001 tokens per ms:
    0.1 and 0.3. On the code before, the 600 ms no request measured was
    split by weight: A paid 100 + 600 * 1/4 = 250 ms and B 300 + 600 * 3/4
    = 750 ms.
    """
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a', 2: 'b'})
    _window(tm, 1000.0, 0.0, t1=(60.0, 40.0, 0.0, False), t2=(300.0, 0.0, 0.0, False))
    _report(tm, monkeypatch)

    shares = _cpu_shares(posts)
    assert shares == pytest.approx({'a': 0.1, 'b': 0.3})
    assert sum(shares.values()) == pytest.approx(0.4)


def test_the_unmeasured_remainder_is_charged_to_nobody(fake_psutil, monkeypatch):
    """S = 1 s; A measured 200 ms and X's unclaimed tree 100 ms: A pays 200 ms, X's tree holds 100 ms, 700 ms is nobody's.

    When X's claim lands with no new work, X pays its 100 ms (0.1 tokens).
    On the code before, the 700 ms was split by weight: A paid
    1000 * 200/300 = 666.7 ms, X's tree held 1000 * 100/300 = 333.3 ms, and X
    paid that when its claim landed.
    """
    owners = {1: 'a'}
    tm, _, posts = _engine_metrics(fake_psutil, owners)
    _window(tm, 1000.0, 0.0, t1=(200.0, 0.0, 0.0, False), t2=(100.0, 0.0, 0.0, True))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'a': 0.2})
    assert tm._reserved == pytest.approx({2: 100.0})
    posts.clear()

    owners[2] = 'x'  # the claim lands; no busy CPU since the last window
    _window(tm, 1000.0, 0.0, t1=(200.0, 0.0, 0.0, False))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'x': 0.1})


def test_a_control_over_its_window_bound_moves_none_of_its_charge_onto_a_neighbour(fake_psutil, monkeypatch):
    """T > S: of a 2 s window A (in flight 100 ms) measured 3 s and B (in flight 10 s) 1 s; the engine has 4 CPUs.

    Scaled down by S / T = 2000 / 4000: A 1500 ms, held to its room of
    100 ms x 4 = 400 ms; B 500 ms. The 1100 ms A cannot carry is charged to
    nobody, so B pays 0.5 tokens, half of what its requests measured. On
    the code before, A's excess went to B, who paid 500 + 1100 = 1600 ms,
    600 ms more than its requests measured.
    """
    clock = _monotonic(monkeypatch)
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a', 2: 'b'}, seeded=False)
    tm.request_began('a')
    tm.request_began('b')
    clock.now += 0.1
    tm.request_ended('a')
    clock.now += 9.9
    tm.request_ended('b')
    _busy_cpu(tm, 2000.0)
    tm.merge_subprocess_metrics(_snapshot(0.0, 0.0, t1=(3000.0, 0.0, 0.0, False), t2=(1000.0, 0.0, 0.0, False)))
    _report(tm, monkeypatch)

    assert _cpu_shares(posts) == pytest.approx({'a': 0.4, 'b': 0.5})


def test_a_window_no_request_measured_is_paid_by_the_controls_with_a_request_open_by_in_flight_time(
    fake_psutil, monkeypatch
):
    """No request measured any CPU of an 800 ms window: A was in flight 1 s and B 3 s, so they pay S 1:3.

    A: 800 * 1000/4000 = 200 ms (0.2 tokens); B: 800 * 3000/4000 = 600 ms
    (0.6). C, whose request ended in an earlier window, pays nothing. The
    in-flight fallback pays all of S, as before.
    """
    clock = _monotonic(monkeypatch)
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a', 2: 'b'}, seeded=False)
    tm._attribute_control = lambda key: _owned_by(key)
    tm.request_began('c')
    clock.now += 1.0
    tm.request_ended('c')
    _report(tm, monkeypatch)  # C's window: nothing busy in it
    posts.clear()

    tm.request_began('a')
    tm.request_began('b')
    clock.now += 1.0
    tm.request_ended('a')
    clock.now += 2.0
    tm.request_ended('b')
    _busy_cpu(tm, 800.0)
    _report(tm, monkeypatch)

    assert _cpu_shares(posts) == pytest.approx({'a': 0.2, 'b': 0.6})


def test_a_window_with_no_request_open_charges_nobody(fake_psutil, monkeypatch):
    """A and B were in flight in an earlier window; 1 s is busy in a window in which neither had a request open.

    Their requests' figures rise by 400 ms and 600 ms in that window, and
    neither pays any of it: a figure of a control with nothing in flight
    weighs nothing, and with no request open the in-flight fallback names
    nobody either.
    """
    clock = _monotonic(monkeypatch)
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a', 2: 'b'}, seeded=False)
    tm.request_began('a')
    tm.request_began('b')
    clock.now += 1.0
    tm.request_ended('a')
    tm.request_ended('b')
    tm.merge_subprocess_metrics(_snapshot(0.0, 0.0, t1=(0.0, 0.0, 0.0, False), t2=(0.0, 0.0, 0.0, False)))
    _report(tm, monkeypatch)  # their window: nothing busy in it
    posts.clear()

    _busy_cpu(tm, 1000.0)
    tm.merge_subprocess_metrics(_snapshot(0.0, 0.0, t1=(400.0, 0.0, 0.0, False), t2=(600.0, 0.0, 0.0, False)))
    debit = _report(tm, monkeypatch)

    assert _cpu_shares(posts) == {}
    debit.assert_not_awaited()


def test_a_private_engines_owner_pays_all_of_s_though_its_requests_measured_less(fake_psutil, monkeypatch):
    """A private engine: S = 1 s, its request measured 100 ms: the owner pays all 1000 ms (1.0 token), no share is posted."""
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a'}, shared=False)
    _window(tm, 1000.0, 0.0, t1=(100.0, 0.0, 0.0, False))
    debit = _report(tm, monkeypatch)

    lines = {call.kwargs['description']: call.kwargs['amount'] for call in debit.await_args_list}
    assert lines['cpu_utilization'] == pytest.approx(1.0)
    assert _cpu_shares(posts) == {}


def test_with_no_thread_cpu_the_servers_in_flight_time_splits_the_window(fake_psutil, monkeypatch):
    """T = 0: A had a request in flight 1 s, B two overlapping ones over 1.5 s: S (900 ms) splits 1000:1500.

    The time comes from the server's own awaits (``request_began`` /
    ``request_ended``), counted once per control however many of its
    requests overlap; C's request was answered before the window and weighs
    nothing. Converted: the weight was held-binding ms, summed over a
    control's open bindings (1000:3000).
    """
    clock = _monotonic(monkeypatch)
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a', 2: 'b'}, seeded=False)
    tm._attribute_control = lambda key: _owned_by(key)
    tm.request_began('c')
    clock.now += 1.0
    tm.request_ended('c')
    _report(tm, monkeypatch)  # C's window: no busy sample in it
    posts.clear()

    tm.request_began('a')
    tm.request_began('b')
    tm.request_began('b')
    clock.now += 1.0
    tm.request_ended('a')
    clock.now += 0.5
    tm.request_ended('b')
    tm.request_ended('b')
    _busy_cpu(tm, 900.0)
    tm.merge_subprocess_metrics(_snapshot(0.0, 0.0, t1=(0.0, 0.0, 99999.0, False), t2=(0.0, 0.0, 0.0, False)))
    _report(tm, monkeypatch)

    assert _cpu_shares(posts) == pytest.approx({'a': 0.36, 'b': 0.54})


def test_thread_cpu_of_a_control_with_no_request_in_flight_weighs_nothing(fake_psutil, monkeypatch):
    """R190 review #4: B's thread CPU lands in a window B had no request in flight in; A, the only one in flight, pays its own.

    B had a request in flight in an earlier window, so it has headroom; its
    1.9 s now (a thread a node left running after B's answer, or a forged
    figure) moves no charge onto B and does not scale A's 100 ms down:
    weighed, it would make T 2 s of a 1 s window, and A would pay 50 ms and
    B 950 ms.
    """
    clock = _monotonic(monkeypatch)
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a', 2: 'b'}, seeded=False)
    tm._attribute_control = lambda key: _owned_by(key)
    tm.request_began('b')
    clock.now += 1.0
    tm.request_ended('b')
    _report(tm, monkeypatch)  # B's window: nothing busy in it
    posts.clear()

    tm.request_began('a')
    clock.now += 1.0
    tm.request_ended('a')
    _busy_cpu(tm, 1000.0)
    tm.merge_subprocess_metrics(_snapshot(0.0, 0.0, t1=(100.0, 0.0, 0.0, False), t2=(1900.0, 0.0, 0.0, False)))
    _report(tm, monkeypatch)

    assert _cpu_shares(posts) == pytest.approx({'a': 0.1})


def test_a_control_is_charged_no_more_than_its_in_flight_wall_time_times_the_cpu_count(fake_psutil, monkeypatch):
    """A had a request in flight 100 ms (4 CPUs: 400 ms of headroom) and claims 90% of a 2 s window by its thread CPU.

    A pays 400 ms of its 900; the 500 ms over its bound is charged to
    nobody, never moved onto B, who pays its own 100 ms.
    A's binding stays open the whole 10 s (a pipe never closed): an open
    binding adds nothing to the bound, only time in flight does. On the
    code before, the open binding gave A 40 s of headroom and A paid 1.8 s.
    """
    clock = _monotonic(monkeypatch)
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a', 2: 'b'}, seeded=False)
    tm.open_binding('a')  # open the whole window, never ended
    tm.open_binding('b')
    tm.request_began('a')
    tm.request_began('b')
    clock.now += 0.1
    tm.request_ended('a')
    clock.now += 9.9
    tm.request_ended('b')
    _busy_cpu(tm, 2000.0)
    tm.merge_subprocess_metrics(_snapshot(0.0, 0.0, t1=(900.0, 0.0, 0.0, False), t2=(100.0, 0.0, 0.0, False)))
    _report(tm, monkeypatch)

    assert _cpu_shares(posts) == pytest.approx({'a': 0.4, 'b': 0.1})
    assert tm._in_flight['a'].charged_ms == pytest.approx(400.0)
    assert tm._in_flight['a'].in_flight_ms == pytest.approx(100.0)


def test_cpu_over_every_controls_bound_is_charged_to_nobody(fake_psutil, monkeypatch):
    """A and B each had a request in flight 100 ms (400 ms of headroom each, 4 CPUs): of a 2 s window they pay 400 ms each."""
    clock = _monotonic(monkeypatch)
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a', 2: 'b'}, seeded=False)
    tm.request_began('a')
    tm.request_began('b')
    clock.now += 0.1
    tm.request_ended('a')
    tm.request_ended('b')
    _busy_cpu(tm, 2000.0)
    tm.merge_subprocess_metrics(_snapshot(0.0, 0.0, t1=(500.0, 0.0, 0.0, False), t2=(500.0, 0.0, 0.0, False)))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'a': 0.4, 'b': 0.4})

    # The bound is the window's own: a later window in which neither had a request in flight charges them nothing
    posts.clear()
    _busy_cpu(tm, 1000.0)
    tm.merge_subprocess_metrics(_snapshot(0.0, 0.0, t1=(900.0, 0.0, 0.0, False), t2=(900.0, 0.0, 0.0, False)))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == {}


def test_a_burst_after_quiet_windows_is_charged_no_more_than_its_own_windows_bound(fake_psutil, monkeypatch):
    """A was in flight 1 s in a quiet window (nothing busy), then 100 ms in a 2 s window it claims 90% of by thread CPU.

    The bound is counted per window: in the busy window A may be charged
    100 ms x 4 CPUs = 400 ms of its 900, and the 500 ms over it is charged
    to nobody, so A pays 0.4 and B its own 0.1. On the code before,
    the bound was counted over the engine's life: the quiet window's 1 s in
    flight gave A 4 s of headroom it never used, and A paid 1.8 s for a
    window in which it was in flight 100 ms.
    """
    clock = _monotonic(monkeypatch)
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a', 2: 'b'}, seeded=False)
    tm.request_began('a')
    clock.now += 1.0
    tm.request_ended('a')
    # A's tree is open through the quiet window, so A is not forgotten between the windows (_prune_controls)
    tm.merge_subprocess_metrics(_snapshot(0.0, 0.0, t1=(0.0, 0.0, 0.0, False)))
    _report(tm, monkeypatch)  # the quiet window: A in flight 1 s, nothing busy
    assert _cpu_shares(posts) == {}

    tm.request_began('a')
    tm.request_began('b')
    clock.now += 0.1
    tm.request_ended('a')
    clock.now += 9.9
    tm.request_ended('b')
    _busy_cpu(tm, 2000.0)
    tm.merge_subprocess_metrics(_snapshot(0.0, 0.0, t1=(900.0, 0.0, 0.0, False), t2=(100.0, 0.0, 0.0, False)))
    _report(tm, monkeypatch)

    assert _cpu_shares(posts) == pytest.approx({'a': 0.4, 'b': 0.1})


def test_no_window_charges_more_than_it_measured_nor_a_control_more_than_its_window_bound(fake_psutil, monkeypatch):
    """Over windows of every mix (one control over its bound, both over, neither), each window's charges total at most S.

    And no control is charged in a window more than its in-flight time in
    that window times the engine's logical CPU count (4 here).
    """
    clock = _monotonic(monkeypatch)
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a', 2: 'b'}, seeded=False)
    cores = tm._cpu_count
    # (A's ms in flight, B's ms in flight, busy ms S, A's thread CPU, B's thread CPU) per window, thread CPU cumulative
    windows = [
        (100.0, 10000.0, 2000.0, 900.0, 100.0),  # A over its bound: the excess is charged to nobody
        (50.0, 50.0, 3000.0, 1400.0, 700.0),  # both over: the rest is charged to nobody
        (2000.0, 2000.0, 1000.0, 1700.0, 1400.0),  # neither near its bound: each pays its own, S in all
        (0.0, 300.0, 1500.0, 2700.0, 1500.0),  # A not in flight: its thread CPU weighs nothing
    ]
    for a_ms, b_ms, busy, a_thread, b_thread in windows:
        posts.clear()
        # Both requests begin together; each ends after its own time in flight
        in_flight = sorted((ms, key) for key, ms in (('a', a_ms), ('b', b_ms)) if ms > 0)
        for _, key in in_flight:
            tm.request_began(key)
        elapsed = 0.0
        for ms, key in in_flight:
            clock.now += (ms - elapsed) / 1000.0
            elapsed = ms
            tm.request_ended(key)
        _busy_cpu(tm, busy)
        tm.merge_subprocess_metrics(_snapshot(0.0, 0.0, t1=(a_thread, 0.0, 0.0, False), t2=(b_thread, 0.0, 0.0, False)))
        _report(tm, monkeypatch)

        charged = {key: share * 1000.0 for key, share in _cpu_shares(posts).items()}  # tokens at rate 1 per s, as ms
        assert sum(charged.values()) <= busy + 1e-6
        assert charged.get('a', 0.0) <= a_ms * cores + 1e-6
        assert charged.get('b', 0.0) <= b_ms * cores + 1e-6


def test_a_reserved_share_settled_on_a_claim_is_held_to_the_claimers_bound(fake_psutil, monkeypatch):
    """X's unclaimed tree holds its own 750 ms of a 1 s window; when X's claim lands with 100 ms in flight (400 of headroom), X pays 400."""
    owners = {1: 'a'}
    tm, _, posts = _engine_metrics(fake_psutil, owners)
    _busy_cpu(tm, 1000.0)
    tm.merge_subprocess_metrics(_snapshot(0.0, 0.0, t1=(100.0, 0.0, 0.0, False), t2=(750.0, 0.0, 0.0, True)))
    _report(tm, monkeypatch)
    assert tm._reserved == pytest.approx({2: 750.0})
    posts.clear()

    def claim(trace_id):
        record = tm._in_flight.setdefault('x', task_metrics.InFlightTime())
        record.in_flight_ms = 100.0
        return _owned_by('x') if trace_id == 2 else None

    tm._attribute = claim
    tm.merge_subprocess_metrics(_snapshot(0.0, 0.0))
    assert _cpu_shares(posts) == pytest.approx({'x': 0.4})


def test_a_claim_settled_before_the_next_split_leaves_that_window_only_what_remains_of_the_claimers_bound(
    fake_psutil, monkeypatch
):
    """X is in flight 100 ms in each of two windows (4 CPUs: 400 ms a window, 800 ms over both).

    X is a control on the engine from the first window (an open tree of its
    own, which measures nothing), so the server keeps its in-flight total
    across the report. A caller with no entry yet has its in-flight figures
    dropped at the report (_prune_controls), and a later claim of its tree is
    then held to that window's 400 ms alone, on either code.

    X's unclaimed tree holds 750 ms of the first window. X's claim lands after
    X's second 100 ms in flight, so the 750 ms is posted against X's 800 ms.
    The second window's split then leaves X only the 50 ms that remain of its
    bound over the engine's life, not the window's own 400 ms. X pays 800 ms
    in all, never more than its in-flight time times the cores. Held to the
    window's bound alone, X paid 1150 ms.
    """
    clock = _monotonic(monkeypatch)
    owners = {1: 'x'}
    tm, _, posts = _engine_metrics(fake_psutil, owners, seeded=False)
    tm.request_began('x')
    clock.now += 0.1
    tm.request_ended('x')
    _busy_cpu(tm, 750.0)
    tm.merge_subprocess_metrics(_snapshot(0.0, 0.0, t1=(0.0, 0.0, 0.0, False), t2=(750.0, 0.0, 0.0, True)))
    _report(tm, monkeypatch)
    assert tm._reserved == pytest.approx({2: 750.0})
    assert _cpu_shares(posts) == {}
    assert tm._in_flight['x'].in_flight_ms == pytest.approx(100.0)

    # X's second request, then its claim of the first window's tree lands
    tm.request_began('x')
    clock.now += 0.1
    tm.request_ended('x')
    owners.update({2: 'x', 3: 'x'})
    _busy_cpu(tm, 1000.0)
    tm.merge_subprocess_metrics(_snapshot(0.0, 0.0, t1=(0.0, 0.0, 0.0, False), t3=(1000.0, 0.0, 0.0, True)))
    assert _cpu_shares(posts) == pytest.approx({'x': 0.75})

    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'x': 0.8})


# ---------------------------------------------------------------------------
# Requests: one per binding the server admitted, posted with the control's CPU share
# ---------------------------------------------------------------------------


def test_requests_are_counted_per_binding_and_posted_with_the_cpu_share(fake_psutil, monkeypatch):
    """A had three bindings admitted and B one: A's share carries requests=3, B's requests=1; the trees count none."""
    _monotonic(monkeypatch)
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a', 2: 'b'})
    for key in ('a', 'a', 'a', 'b'):
        tm.open_binding(key)
    _busy_cpu(tm, 1000.0)
    tm.merge_subprocess_metrics(_snapshot(0.0, 0.0, t1=(300.0, 0.0, 0.0, True), t2=(100.0, 0.0, 0.0, True)))
    _report(tm, monkeypatch)

    # Each its own measured CPU: A 300 ms, B 100 ms
    assert ('a', {'tokens': pytest.approx(0.3)}, 3) in posts and ('b', {'tokens': pytest.approx(0.1)}, 1) in posts
    assert sum(requests for _, _, requests in posts) == 4
    posts.clear()

    # Counted once: the next report has no new binding to count
    _report(tm, monkeypatch)
    assert sum(requests for _, _, requests in posts) == 0


@pytest.mark.parametrize('shared', [True, False], ids=['shared', 'private'])
def test_requests_with_no_cpu_share_are_posted_with_no_tokens(fake_psutil, monkeypatch, shared):
    """Two bindings of A and no billable CPU (or a private engine, whose CPU is its owner's): A's row counts 2 requests at 0 tokens."""
    _monotonic(monkeypatch)
    tm, _, posts = _engine_metrics(fake_psutil, {}, shared=shared)
    tm._attribute_control = lambda key: _owned_by(key)
    tm.open_binding('a')
    tm.open_binding('a')
    _report(tm, monkeypatch)

    assert posts == [('a', {'tokens': 0.0}, 2)]


@pytest.mark.parametrize('shared', [True, False], ids=['shared', 'private'])
def test_a_request_is_counted_under_its_admission_when_the_control_is_gone_by_the_report(
    fake_psutil, monkeypatch, shared
):
    """R190 review: a count is never dropped for a control unregistered before the report; one nobody can name is logged.

    A's binding was admitted while A was registered: it is counted under
    the attribution the server knew then. Z's admission named nobody: its
    count is lost, and a warning says so. On the code before,
    ``open_binding`` took no attribution, A's count was lost too, and on a
    shared engine both went without a word.
    """
    warnings = []
    monkeypatch.setattr(task_metrics, 'warning', warnings.append)
    tm, _, posts = _engine_metrics(fake_psutil, {}, shared=shared)
    tm._attribute_control = lambda key: None  # both are gone from the registry by the report
    tm.open_binding('a', _owned_by('a'))
    tm.open_binding('z')
    _report(tm, monkeypatch)

    assert posts == [('a', {'tokens': 0.0}, 1)]
    assert len(warnings) == 1 and 'control z ' in warnings[0]


def test_a_report_that_fails_part_way_leaves_its_window_for_the_next(fake_psutil, monkeypatch):
    """R190 review #5: a split that raises loses nothing; the next report charges the window's CPU and counts its request.

    On the code before, the busy CPU and the window's requests were taken
    before the split ran, so the failure lost both.
    """
    errors = []
    monkeypatch.setattr(task_metrics, 'error', errors.append)
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a'})
    tm.open_binding('a')
    _window(tm, 1000.0, 0.0, t1=(100.0, 0.0, 0.0, False))
    bounded = tm._bounded
    tm._bounded = MagicMock(side_effect=RuntimeError('split failed'))
    _report(tm, monkeypatch)
    assert posts == [] and any('split failed' in line for line in errors)
    assert tm._busy_cpu_ms == pytest.approx(1000.0)

    tm._bounded = bounded
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'a': 0.1})  # its own 100 ms of the window
    assert sum(requests for _, _, requests in posts) == 1


def test_a_late_claim_of_a_pruned_controls_tree_is_held_to_the_bound_it_earned(fake_psutil, monkeypatch):
    """R190 review #7: a control pruned before a late claim of its tree lands keeps its in-flight total.

    X's request was in flight 1 s (4 s of headroom on 4 CPUs) and its
    unclaimed tree's 750 ms is reserved; X releases the engine and is pruned
    before the claim lands. The claim posts the 750 ms. On the code before,
    the pruned control's bound went with it and the share was charged to
    nobody.
    """
    clock = _monotonic(monkeypatch)
    owners = {1: 'a'}
    tm, _, posts = _engine_metrics(fake_psutil, owners, seeded=False)
    tm._attribute_control = lambda key: _owned_by(key)
    tm.request_began('a')
    tm.request_began('x')
    clock.now += 1.0
    tm.request_ended('a')
    tm.request_ended('x')
    _busy_cpu(tm, 1000.0)
    tm.merge_subprocess_metrics(_snapshot(0.0, 0.0, t1=(100.0, 0.0, 0.0, False), t2=(750.0, 0.0, 0.0, True)))
    _report(tm, monkeypatch)
    assert tm._reserved == pytest.approx({2: 750.0})

    tm.release_control('x')
    _report(tm, monkeypatch)
    assert 'x' not in tm._controls and 'x' in tm._in_flight
    posts.clear()

    owners[2] = 'x'  # the claim lands
    tm.merge_subprocess_metrics(_snapshot(0.0, 0.0))
    assert _cpu_shares(posts) == pytest.approx({'x': 0.75})


def test_the_sink_counts_no_request_unless_told():
    """R190 review #8: a post counts a request only when the caller says so; requests are counted per admitted binding."""
    sink = task_metrics.UsageSink(post=AsyncMock())
    sink.post(_owned_by('a'), {'tokens': 1.0})
    (pending,) = sink.pending.values()
    assert pending['request_count'] == 0


def test_the_interval_since_the_loops_last_sample_is_billed_at_the_engines_end(monkeypatch, fake_psutil):
    """R190 review #7: the CPU between the loop's last sample and the engine's end is sampled once more, and billed when busy.

    On the code before, the final report charged nothing of the last 600 ms.
    """
    proc = MagicMock(name='proc')
    proc.cpu_percent.return_value = 0.0
    proc.memory_info.return_value = SimpleNamespace(rss=0)
    proc.children.return_value = []
    _root_cpu(proc, (10.0, 0.0), (10.6, 0.0))
    fake_psutil.Process.return_value = proc
    tm, _ = _make_metrics(fake_psutil)
    tm.org_id, tm.user_id, tm.billing_run_id = 'org-1', 'user-1', 'run-1'
    tm.set_service_up(True)
    monkeypatch.setattr(task_metrics.time, 'time', lambda: 100.25)
    tm._sample_cpu_memory()  # the loop's last sample: the root's baseline
    tm._accumulate_sample(0.25)
    tm._last_sample_time = 100.0
    tm.request_began('a')
    debit = AsyncMock(return_value=True)
    monkeypatch.setattr(sys.modules['ai.account'].account, 'apply_debit', debit)
    asyncio.run(tm.stop_monitoring())

    lines = {call.kwargs['description']: call.kwargs['amount'] for call in debit.await_args_list}
    assert lines['cpu_utilization'] == pytest.approx(0.6)


def test_the_sink_writes_a_row_for_requests_with_no_tokens_and_none_for_nothing():
    """A post that counts requests is a row even at amount 0; a post with neither tokens nor requests writes nothing."""
    sink = task_metrics.UsageSink(post=AsyncMock())
    usage = _owned_by('a')
    sink.post(usage, {'tokens': 0.0}, requests=2)
    sink.post(usage, {'tokens': 0.0}, requests=0)
    sink.post(usage, {'tokens': -1.0}, requests=1)  # a negative amount adds nothing
    (pending,) = sink.pending.values()
    assert pending['amount'] == 0.0 and pending['request_count'] == 3

    empty = task_metrics.UsageSink(post=AsyncMock())
    empty.post(usage, {'tokens': 0.0}, requests=0)
    assert empty.pending == {}


def test_the_task_engine_counts_a_request_per_binding_it_admits_and_its_end_tells_billing_nothing():
    """``admit_binding`` counts one request under who the control is; ``end_binding`` makes nothing idle or busy.

    Converted: the binding used to open and close in the metrics, its open
    time making the engine busy.
    """
    from ai.modules.task.task_engine import TaskEngine

    engine = TaskEngine.__new__(TaskEngine)
    engine.engine_id = 1  # every engine has its launch id (end_binding ends its door handles by it)
    engine._bindings = {}
    engine._task_metrics = MagicMock()
    who = _owned_by('c-a')
    engine._attribute_control = lambda key: who
    engine.admit_binding('cid-1', 'c-a', None)
    engine.end_binding('cid-1')
    engine.end_binding('cid-1')  # a second end of the same binding is nothing
    engine.end_binding('never-admitted')

    engine._task_metrics.open_binding.assert_called_once_with('c-a', who)
    assert [name for name, _args, _kwargs in engine._task_metrics.method_calls] == ['open_binding']


def test_a_controls_requests_in_flight_are_counted_by_control(fake_psutil):
    """``control_in_flight`` is what began less what ended, each control its own; an end with no begin counts nothing."""
    tm, _ = _make_metrics(fake_psutil)
    assert tm.control_in_flight('c-a') == 0

    tm.request_began('c-a')
    tm.request_began('c-a')
    tm.request_began('c-b')
    assert (tm.control_in_flight('c-a'), tm.control_in_flight('c-b')) == (2, 1)

    tm.request_ended('c-a')
    tm.request_ended('c-b')
    tm.request_ended('c-b')  # no request of it is in flight: not below zero
    assert (tm.control_in_flight('c-a'), tm.control_in_flight('c-b')) == (1, 0)


def test_a_request_in_flight_is_bracketed_on_the_metrics_it_began_on():
    """``TaskEngine.request_in_flight`` begins and ends on one metrics object, whatever the send does meanwhile."""
    from ai.modules.task.task_engine import TaskEngine

    engine = TaskEngine.__new__(TaskEngine)
    engine.engine_id = 1  # every engine has its launch id (end_binding ends its door handles by it)
    first, second = MagicMock(name='first'), MagicMock(name='second')
    engine._task_metrics = first
    with pytest.raises(RuntimeError):
        with engine.request_in_flight('c-a'):
            first.request_began.assert_called_once_with('c-a')
            engine._task_metrics = second  # the engine launched again meanwhile
            raise RuntimeError('send failed')
    first.request_ended.assert_called_once_with('c-a')
    second.request_began.assert_not_called()
    second.request_ended.assert_not_called()

    engine._task_metrics = None
    with engine.request_in_flight('c-a'):
        pass  # no metrics: nothing to tell


def test_a_released_controls_bindings_end_with_its_hold():
    """R190 review #1: ``release`` ends the control's bindings (a pipe reaped idle never ends otherwise); another's stay.

    On the code before, the released control's two bindings stayed recorded.
    """
    from ai.modules.task.task_engine import TaskEngine

    engine = TaskEngine.__new__(TaskEngine)
    engine.engine_id = 1  # every engine has its launch id (end_binding ends its door handles by it)
    engine._bindings = {}
    engine._holds = {'c-a': True, 'c-b': True}
    engine._control_notes = {}
    engine._server = MagicMock()
    engine._task_metrics = None
    for cid, key in (('cid-1', 'c-a'), ('cid-2', 'c-a'), ('cid-3', 'c-b')):
        engine.admit_binding(cid, key, None)

    assert engine.release('c-a') == 1
    assert (engine.bindings_of('c-a'), engine.bindings_of('c-b')) == (0, 1)
    assert engine.binding_control('cid-1') is None and engine.binding_caller('cid-2') is None


def test_a_bindings_tree_is_final_when_the_server_ends_the_binding():
    """R327: the server maps a binding to the tree its engine answered with; ending the binding ends that tree.

    A tree id of another launch is not this engine's; a tree bound after
    its binding ended is ended at once; a released control's bindings end
    their trees too. On the code before, the engine had no such map and the
    snapshot's own mark was what closed a tree.
    """
    from ai.modules.task.task_engine import TaskEngine

    engine = TaskEngine.__new__(TaskEngine)
    engine.engine_id = 1  # every engine has its launch id (end_binding ends its door handles by it)
    engine._server = SimpleNamespace(node_id='n1')
    engine.engine_id = 3
    engine._bindings = {}
    engine._holds = {'c-a': True}
    engine._control_notes = {}
    engine._task_metrics = MagicMock()
    engine._attribute_control = lambda key: None
    engine.admit_binding('cid-1', 'c-a', None)
    engine.bind_tree('cid-1', 'n1.3.7')
    engine.bind_tree('cid-1', 'n1.2.8')  # another launch's tree: not this engine's
    engine._task_metrics.end_tree.assert_not_called()
    engine.end_binding('cid-1')
    engine._task_metrics.end_tree.assert_called_once_with(7)

    engine.bind_tree('cid-1', 'n1.3.9')  # its binding already ended: the tree ends at once
    engine._task_metrics.end_tree.assert_called_with(9)

    engine.admit_binding('cid-2', 'c-a', None)
    engine.bind_tree('cid-2', 'n1.3.10')
    engine.release('c-a')
    engine._task_metrics.end_tree.assert_called_with(10)
    assert engine._task_metrics.end_tree.call_count == 3


@pytest.mark.parametrize(
    ('self_driven', 'shared', 'kind', 'expected'),
    [
        (True, False, 'scan', True),
        (True, False, 'listener', True),
        (False, False, 'request', False),
        (True, True, 'scan', False),
    ],
    ids=['private_scan', 'private_listener', 'request_source', 'shared'],
)
def test_only_a_private_self_driven_engine_runs_its_own_source(monkeypatch, self_driven, shared, kind, expected):
    """A scan's and a listener's whole run after service-up is busy on a private engine; a request source's requests are."""
    from ai.modules.task import task_engine
    from ai.modules.task.task_engine import TaskEngine

    engine = TaskEngine.__new__(TaskEngine)
    engine.engine_id = 1  # every engine has its launch id (end_binding ends its door handles by it)
    engine.self_driven, engine.shared, engine.source = self_driven, shared, 'src'
    engine._pipeline = {'schema': 2, 'components': [{'id': 'src', 'provider': 'p'}, {'id': 'other', 'provider': 'q'}]}
    engine.debug_message = MagicMock()
    import rocketlib

    monkeypatch.setattr(rocketlib, 'getServiceDefinition', lambda provider: None, raising=False)
    monkeypatch.setattr(
        task_engine.node_store, 'served', lambda provider: {'sourceKind': kind} if provider == 'p' else None
    )

    assert engine._runs_own_source() is expected


# ---------------------------------------------------------------------------
# A runtime's sampler (a container has no local PID)
# ---------------------------------------------------------------------------


class _Sampler:
    """A MetricsSampler stand-in returning canned readings."""

    def __init__(self, readings, min_interval=0.0):
        """Hand out ``readings`` in turn, then None."""
        self.min_interval = min_interval
        self._readings = list(readings)
        self.calls = 0

    async def sample(self):
        """The next canned reading, or None once they run out."""
        self.calls += 1
        return self._readings.pop(0) if self._readings else None


class _BoxClock:
    """``time.time()`` in task_metrics, moved by the test alone: what a box is counted for is then exact."""

    def __init__(self, monkeypatch, now=1_700_000_000.0):
        """Stand still at ``now`` until ``advance``."""
        self.now = now
        monkeypatch.setattr(task_metrics.time, 'time', lambda: self.now)

    def advance(self, seconds):
        """Let ``seconds`` pass."""
        self.now += seconds


@pytest.mark.parametrize('shared', [True, False])
async def test_a_boxs_cpu_is_billed_once_to_the_control_it_works_for(fake_psutil, monkeypatch, shared):
    """With no request in flight on the engine; a missing reading's time is billed by the next one."""
    clock = _BoxClock(monkeypatch)
    tm, status, posts = _engine_metrics(fake_psutil, {}, shared=shared)
    tm.sample_interval = 3600
    tm._attribute_control = _owned_by
    sampler = _Sampler([(100.0, 1), None, (100.0, 1)])
    tm.add_box('rr-box-1', sampler, 'ctl-a')
    # A pod's reading of a time before the box was the control's
    tm.add_box('rr-box-2', _Sampler([(100.0, 1, clock.now - 5)]), 'ctl-b')
    read = []
    for _ in range(4):
        clock.advance(1)
        read.append((await tm.read_box('rr-box-1'), await tm.read_box('rr-box-2')))
    assert read == [(True, False), (False, False), (True, False), (False, False)]

    tm._prepare_report()
    tm.end_box('rr-box-1')
    tm.end_box('rr-box-1')
    tm.end_box('rr-box-2')
    tm._prepare_report()

    # One core for the three seconds up to its last reading: 0.001 tokens a millisecond
    assert sampler.calls == 4 and not tm._boxes
    if shared:
        assert posts.shares == [('ctl-a', pytest.approx(3.0))]
        assert tm._owner_cpu_ms == 0
    else:
        assert posts.shares == []
        assert tm._owner_cpu_ms == pytest.approx(3000)


async def test_an_ended_box_is_not_kept_while_no_rate_can_be_read(fake_psutil, monkeypatch):
    """What it read waits with its control, however many of its boxes end meanwhile, and is posted once."""
    clock = _BoxClock(monkeypatch)
    tm, _status, posts = _engine_metrics(fake_psutil, {}, shared=True)
    tm.sample_interval = 3600
    tm._attribute_control = _owned_by
    rates = sys.modules['ai.account'].account.get_billing_rates
    monkeypatch.setattr(rates, 'return_value', {})
    for box_id in ('rr-box-1', 'rr-box-2'):
        tm.add_box(box_id, _Sampler([(100.0, 1)]), 'ctl-a')
    tm.add_box('rr-box-3', _Sampler([(100.0, 1)]), 'ctl-a')
    clock.advance(1)
    for box_id in ('rr-box-1', 'rr-box-2', 'rr-box-3'):
        assert await tm.read_box(box_id) is True
    tm.end_box('rr-box-1')
    tm.end_box('rr-box-2')
    tm._prepare_report()

    # The two that ended are gone; the one that runs keeps what it read
    assert list(tm._boxes) == ['rr-box-3'] and tm._boxes['rr-box-3'].cpu_ms == pytest.approx(1000)
    assert posts.shares == [] and [ms for _usage, ms in tm._boxes_unposted.values()] == [pytest.approx(2000)]

    monkeypatch.setattr(rates, 'return_value', _TEST_BILLING_RATES)
    tm._prepare_report()
    tm._prepare_report()
    assert sorted(posts.shares) == [('ctl-a', pytest.approx(1.0)), ('ctl-a', pytest.approx(2.0))]
    assert not tm._boxes_unposted
    tm.end_box('rr-box-3')


async def test_a_box_whose_container_counts_its_cpu_is_billed_that_count_up_to_its_last_reading(
    fake_psutil, monkeypatch
):
    """Not a percentage times the time between two readings, and nothing is lost after the last periodic one."""
    clock = _BoxClock(monkeypatch)
    tm, _status, _posts = _engine_metrics(fake_psutil, {}, shared=False)
    tm.sample_interval = 3600
    tm._attribute_control = _owned_by
    sampler, counts = _Sampler([(100.0, 1)]), [0.4, None, 1.5]

    async def cpu_seconds():
        return counts.pop(0)

    sampler.cpu_seconds = cpu_seconds
    tm.add_box('rr-box-1', sampler, 'ctl-a')
    for _ in range(3):  # the last as the box is told to end
        await tm.read_box('rr-box-1')
    # It ends by itself 2 s after that reading: nothing can read it any more, and that time is billed in full
    clock.advance(2)
    tm.bill_box_unread('rr-box-1', 0.5)
    tm.end_box('rr-box-1')
    tm._prepare_report()
    assert tm._owner_cpu_ms == pytest.approx(2500) and sampler.calls == 0


@pytest.mark.parametrize('by_counter', [True, False], ids=['counter', 'percentage'])
async def test_a_reading_answered_after_a_box_ended_by_itself_adds_nothing_to_its_last_bill(
    fake_psutil, monkeypatch, by_counter
):
    """The time up to its end is billed in full then: the reading that was under way covers the same time."""
    clock = _BoxClock(monkeypatch)
    tm, _status, _posts = _engine_metrics(fake_psutil, {}, shared=False)
    tm.sample_interval = 3600
    tm._attribute_control = _owned_by
    sampler, asked, answer = _Sampler([(100.0, 1)]), asyncio.Event(), asyncio.Event()

    async def late(value):
        asked.set()
        await answer.wait()
        return value

    if by_counter:
        sampler.cpu_seconds = lambda: late(10.0)
    else:
        sampler.sample = lambda: late((100.0, 1))
    tm.add_box('rr-box-1', sampler, 'ctl-a')
    reading = asyncio.ensure_future(tm.read_box('rr-box-1'))
    await asyncio.wait_for(asked.wait(), 5)

    clock.advance(2)
    tm.bill_box_unread('rr-box-1', 0.5)
    answer.set()
    await asyncio.wait_for(reading, 5)
    tm.end_box('rr-box-1')
    tm._prepare_report()
    assert tm._owner_cpu_ms == pytest.approx(1000)


async def test_a_box_that_counts_its_own_cpu_is_read_sooner_than_an_average_is_made_anew(fake_psutil, monkeypatch):
    """Every ``count_interval``, not every ``min_interval``; never more often than the engine itself is sampled."""
    tm, _status, _posts = _engine_metrics(fake_psutil, {}, shared=False)
    tm._attribute_control = _owned_by
    waits, yield_once = {}, asyncio.sleep

    async def sleep(seconds):
        # Two readings of each box come at once; after them its reader waits until the box ends
        waited = waits.setdefault(asyncio.current_task(), [])
        waited.append(seconds)
        if len(waited) > 2:
            await asyncio.Event().wait()
        await yield_once(0)

    monkeypatch.setattr(task_metrics.asyncio, 'sleep', sleep)
    read = {}
    for box_id, sample_interval in (('rr-box-1', 2.0), ('rr-box-2', 30.0)):
        sampler, twice = _Sampler([], min_interval=3600), asyncio.Event()

        async def cpu_seconds(box_id=box_id, twice=twice):
            read[box_id] = read.get(box_id, 0) + 1
            if read[box_id] == 2:
                twice.set()
            return 0.1

        sampler.cpu_seconds, sampler.count_interval = cpu_seconds, 5.0
        tm.sample_interval = sample_interval
        tm.add_box(box_id, sampler, 'ctl-a')
        reader = tm._boxes[box_id].reading
        await asyncio.wait_for(twice.wait(), 5)
        assert waits[reader][:2] == [max(sample_interval, 5.0)] * 2 and sampler.calls == 0
        tm.end_box(box_id)
    assert read == {'rr-box-1': 2, 'rr-box-2': 2}


async def test_a_boxs_count_adds_no_more_than_its_cores_could_do_in_the_time(fake_psutil, monkeypatch):
    """Since its container began and since the last reading; what a count has over that waits in it for the next."""
    clock = _BoxClock(monkeypatch)
    tm, _status, _posts = _engine_metrics(fake_psutil, {}, shared=False)
    tm.sample_interval = 3600
    tm._attribute_control = _owned_by
    sampler, counts = _Sampler([]), [0.5, 1000.0, 1000.0]

    async def cpu_seconds():
        return counts.pop(0)

    sampler.cpu_seconds = cpu_seconds
    # Half a core, in a container asked for 4 s ago
    tm.add_box('rr-box-1', sampler, 'ctl-a', 0.5, 4.0)
    meter = tm._boxes['rr-box-1']
    await tm.read_box('rr-box-1')
    assert meter.cpu_ms == pytest.approx(500)  # a real count is counted as it is

    # 2 s later the count has jumped: half a core did one second's work at most in them
    clock.advance(2)
    await tm.read_box('rr-box-1')
    assert meter.cpu_ms == pytest.approx(1500)
    # The rest is still in the count, and adds only as time passes
    await tm.read_box('rr-box-1')
    assert meter.cpu_ms == pytest.approx(1500)

    # The first count of a box is held to its container's age, and the sampler's own limit comes first
    first = _Sampler([])
    first.cpu_seconds, first.cpu_limit = AsyncMock(return_value=1000.0), 0.25
    tm.add_box('rr-box-2', first, 'ctl-a', 8.0, 4.0)
    await tm.read_box('rr-box-2')
    assert tm._boxes['rr-box-2'].cpu_ms == pytest.approx(1000)
    tm.end_box('rr-box-1')
    tm.end_box('rr-box-2')


async def test_a_reading_asked_for_first_and_answered_last_widens_no_later_one(fake_psutil, monkeypatch):
    """Two readings overlap: what the next may add is counted from the newer of the two, not the older again."""
    clock = _BoxClock(monkeypatch)
    tm, _status, _posts = _engine_metrics(fake_psutil, {}, shared=False)
    tm.sample_interval = 3600
    tm._attribute_control = _owned_by
    sampler, asked, answer = _Sampler([]), asyncio.Event(), asyncio.Event()
    counts = [2.0, 1000.0]

    async def cpu_seconds():
        if not asked.is_set():
            asked.set()
            await answer.wait()
            return 1000.0
        return counts.pop(0)

    sampler.cpu_seconds = cpu_seconds
    # One core, in a container old enough for its age to hold nothing back here
    tm.add_box('rr-box-1', sampler, 'ctl-a', 1.0, 100.0)
    meter = tm._boxes['rr-box-1']
    clock.advance(1)
    slow = asyncio.ensure_future(tm.read_box('rr-box-1'))
    await asyncio.wait_for(asked.wait(), 5)
    clock.advance(1)
    await tm.read_box('rr-box-1')
    assert meter.cpu_ms == pytest.approx(2000)
    clock.advance(1)
    answer.set()
    await asyncio.wait_for(slow, 5)
    assert meter.cpu_ms == pytest.approx(3000)

    # The slow one began a second before the other: counted from there, this one would add two seconds, not one
    await tm.read_box('rr-box-1')
    assert meter.cpu_ms == pytest.approx(4000)
    tm.end_box('rr-box-1')


@pytest.mark.parametrize('later', [0.7, None], ids=['late', 'never'])
async def test_a_first_count_that_is_empty_is_asked_for_once_more(fake_psutil, monkeypatch, later):
    """A counter that was only late is used from then on; one that stays empty leaves the box to percentages."""
    clock = _BoxClock(monkeypatch)
    tm, _status, _posts = _engine_metrics(fake_psutil, {}, shared=False)
    tm.sample_interval = 3600
    tm._attribute_control = _owned_by
    sampler, counts = _Sampler([(50.0, 1), (50.0, 1)]), [None, later, later]

    async def cpu_seconds():
        return counts.pop(0)

    sampler.cpu_seconds = cpu_seconds
    tm.add_box('rr-box-1', sampler, 'ctl-a', 1.0)
    meter = tm._boxes['rr-box-1']
    clock.advance(1)
    assert await tm.read_box('rr-box-1') is False
    assert (meter.cpu_ms, meter.by_counter, sampler.calls) == (0, None, 0)

    # Nothing is lost by the wait: the next reading counts both seconds, whichever way it reads
    clock.advance(1)
    assert await tm.read_box('rr-box-1') is True
    if later:
        assert (meter.cpu_ms, meter.by_counter, sampler.calls) == (pytest.approx(700), True, 0)
    else:
        assert (meter.cpu_ms, meter.by_counter, sampler.calls) == (pytest.approx(1000), False, 1)
        clock.advance(1)
        assert await tm.read_box('rr-box-1') is True and counts == [None]
        assert meter.cpu_ms == pytest.approx(1500)
    tm.end_box('rr-box-1')

    # A box's last reading has no next one to wait for: it is read by percentage at once
    last = _Sampler([(50.0, 1)])
    last.cpu_seconds = AsyncMock(return_value=None)
    tm.add_box('rr-box-2', last, 'ctl-a', 1.0)
    clock.advance(2)
    assert await tm.read_box('rr-box-2', 1.0) is True
    assert tm._boxes['rr-box-2'].cpu_ms == pytest.approx(1000)
    tm.end_box('rr-box-2')


@pytest.mark.parametrize('how', ['unread', 'error', 'given_up', 'percentage'])
async def test_a_last_reading_that_does_not_come_is_counted_as_all_the_box_may_use(fake_psutil, monkeypatch, how):
    """What it used after its last good reading is not lost; a reading in the middle leaves its time to the next."""
    clock = _BoxClock(monkeypatch)
    tm, _status, _posts = _engine_metrics(fake_psutil, {}, shared=False)
    tm.sample_interval = 3600
    tm._attribute_control = _owned_by
    sampler, counts, waiting = _Sampler([(0.0, 1)]), [0.4, None], asyncio.Event()

    async def cpu_seconds():
        if counts:
            return counts.pop(0)
        if how == 'error':
            raise RuntimeError('no answer')
        if how == 'given_up':
            waiting.set()
            await asyncio.Event().wait()

    if how != 'percentage':
        sampler.cpu_seconds = cpu_seconds
    tm.add_box('rr-box-1', sampler, 'ctl-a', 0.5, 10.0)
    meter = tm._boxes['rr-box-1']
    assert await tm.read_box('rr-box-1') is True
    read_ms = meter.cpu_ms
    assert read_ms == (0 if how == 'percentage' else 400)
    assert await tm.read_box('rr-box-1') is False and meter.cpu_ms == read_ms

    # The box is told to end 2 s after its last good reading, and the reading taken then does not come
    clock.advance(2)
    if how == 'given_up':
        reading = asyncio.ensure_future(tm.read_box('rr-box-1', 0.5))
        await asyncio.wait_for(waiting.wait(), 5)
        reading.cancel()
        with pytest.raises(asyncio.CancelledError):
            await reading
    else:
        assert await tm.read_box('rr-box-1', 0.5) is False
    assert meter.cpu_ms == pytest.approx(read_ms + 1000)
    # No more than that: the time is counted, and a reading after it adds nothing
    clock.advance(3)
    counts.append(50.0)
    await tm.read_box('rr-box-1', 0.5)
    tm.end_box('rr-box-1')
    tm._prepare_report()
    assert tm._owner_cpu_ms == pytest.approx(read_ms + 1000)


@pytest.mark.parametrize('answer', [1.5, None], ids=['read', 'unread'])
async def test_a_reading_under_way_when_its_box_ends_is_counted_once_when_it_is_over(fake_psutil, monkeypatch, answer):
    """The box is kept until then; a reading that does not come is counted up to the box's end and no further."""
    clock = _BoxClock(monkeypatch)
    tm, _status, _posts = _engine_metrics(fake_psutil, {}, shared=False)
    tm.sample_interval = 3600
    tm._attribute_control = _owned_by
    sampler, counts, asked, answered = _Sampler([]), [0.4], asyncio.Event(), asyncio.Event()

    async def cpu_seconds():
        if counts:
            return counts.pop(0)
        asked.set()
        await answered.wait()
        return answer

    sampler.cpu_seconds = cpu_seconds
    tm.add_box('rr-box-1', sampler, 'ctl-a', 1.0, 10.0)
    meter = tm._boxes['rr-box-1']
    await tm.read_box('rr-box-1')
    clock.advance(2)

    # Told to end, it is read once more, and its container ends by itself before that reading is answered
    reading = asyncio.ensure_future(tm.read_box('rr-box-1', 1.0))
    await asyncio.wait_for(asked.wait(), 5)
    tm.end_box('rr-box-1')
    assert tm._boxes == {'rr-box-1': meter} and meter.cpu_ms == 0 and tm._owner_cpu_ms == 400
    # The answer comes long after the box's end: none of that time is the box's
    clock.advance(60)
    answered.set()
    await asyncio.wait_for(reading, 5)

    assert not tm._boxes
    assert tm._owner_cpu_ms == pytest.approx(1500 if answer else 2400)
    assert await tm.read_box('rr-box-1', 1.0) is False


async def test_a_boxs_percentage_is_at_most_all_of_its_cores(fake_psutil, monkeypatch):
    clock = _BoxClock(monkeypatch)
    tm, _status, _posts = _engine_metrics(fake_psutil, {}, shared=False)
    tm.sample_interval = 3600
    tm._attribute_control = _owned_by
    tm.add_box('rr-box-1', _Sampler([(400.0, 1)]), 'ctl-a', 1.0)
    meter = tm._boxes['rr-box-1']
    clock.advance(2)
    await tm.read_box('rr-box-1')
    assert meter.cpu_ms == pytest.approx(2000)
    tm.end_box('rr-box-1')


def _make_sampled(fake_psutil, sampler, sample_interval=1.0):
    """Build a TaskMetrics fed by a sampler instead of a pid."""
    status = make_status()
    tm = task_metrics.TaskMetrics(task_status=status, sample_interval=sample_interval, sampler=sampler)
    return tm, status


@pytest.mark.parametrize('kwargs', [{}, {'pid': 1, 'sampler': _Sampler([])}])
def test_init_needs_exactly_one_of_pid_and_sampler(fake_psutil, kwargs):
    """Neither or both is a programming error, not a silent zero."""
    with pytest.raises(ValueError, match='exactly one'):
        task_metrics.TaskMetrics(task_status=make_status(), **kwargs)


def test_sampler_never_touches_psutil_process(fake_psutil):
    """With a sampler there is no local process to open."""
    tm, _ = _make_sampled(fake_psutil, _Sampler([]))
    fake_psutil.Process.assert_not_called()
    assert tm._process is None and tm.pid is None


def test_sampler_sets_its_own_minimum_interval(fake_psutil):
    """A docker stats call takes about a second, so the interval is not shorter."""
    tm, _ = _make_sampled(fake_psutil, _Sampler([], min_interval=1.0), sample_interval=0.25)
    assert tm.sample_interval == 1.0


def test_sampler_reading_is_recorded_like_psutil(fake_psutil):
    """CPU is normalized by core count (4 in the fixture), memory becomes MB, raw CPU is kept for billing."""
    tm, status = _make_sampled(fake_psutil, _Sampler([]))
    tm._apply_sampler_reading((150.0, 512 * 1024 * 1024))
    assert status.metrics.cpu_percent == pytest.approx(37.5)
    assert status.metrics.cpu_memory_mb == pytest.approx(512.0)
    assert tm._cpu_percent_raw == pytest.approx(150.0)


def test_sampler_reading_none_keeps_the_last_values(fake_psutil):
    """A failed reading does not zero the gauges."""
    tm, status = _make_sampled(fake_psutil, _Sampler([]))
    tm._apply_sampler_reading((40.0, 1024 * 1024))
    tm._apply_sampler_reading(None)
    assert status.metrics.cpu_percent == pytest.approx(10.0)
    assert status.metrics.cpu_memory_mb == pytest.approx(1.0)


@pytest.mark.full
async def test_monitoring_loop_reads_the_sampler(fake_psutil):
    """The background loop takes its CPU and memory from the sampler."""
    sampler = _Sampler([(80.0, 256 * 1024 * 1024)] * 50)
    tm, status = _make_sampled(fake_psutil, sampler, sample_interval=0.01)
    tm._report_to_billing_system = MagicMock(side_effect=lambda: asyncio.sleep(0))
    tm._audit_task_usage = MagicMock(side_effect=lambda: asyncio.sleep(0))

    tm.start_monitoring()
    for _ in range(100):
        if sampler.calls:
            break
        await asyncio.sleep(0.01)
    await tm.stop_monitoring()

    assert sampler.calls >= 1
    assert status.metrics.cpu_percent == pytest.approx(20.0)
    assert status.metrics.cpu_memory_mb == pytest.approx(256.0)


@pytest.mark.full
async def test_monitoring_loop_bills_nothing_without_a_reading(fake_psutil):
    """A sampler with no reading keeps the last values on show; they are not billed again."""
    sampler = _Sampler([(80.0, 256 * 1024 * 1024)])
    tm, status = _make_sampled(fake_psutil, sampler, sample_interval=0.01)
    tm._report_to_billing_system = MagicMock(side_effect=lambda: asyncio.sleep(0))
    tm._audit_task_usage = MagicMock(side_effect=lambda: asyncio.sleep(0))
    tm.set_service_up(True)  # ungate billing accumulators

    tm.start_monitoring()
    for _ in range(200):
        if sampler.calls >= 4:
            break
        await asyncio.sleep(0.01)
    await tm.stop_monitoring()

    assert sampler.calls >= 4
    assert tm._sample_count == 1
    assert status.metrics.cpu_memory_mb == pytest.approx(256.0)


@pytest.mark.full
async def test_a_slow_ledger_write_never_stops_sampling(fake_psutil, monkeypatch):
    """Review item 8: a report's debit write hangs on the ledger; the loop keeps sampling, and one report's writes run at a time.

    A report is due at every sample; the owner's debit write waits until
    released. Meanwhile at least three more samples are taken and no second
    write starts. On the code before, the report ran inside the sampling
    loop under the metrics lock: no sample was taken until the write
    returned, so the next sample spanned the stall, its idle CPU counted busy.
    """
    sampler = _Sampler([(80.0, 256 * 1024 * 1024)] * 500)
    tm, _ = _make_sampled(fake_psutil, sampler, sample_interval=0.01)
    tm.org_id, tm.user_id, tm.billing_run_id = 'org-1', 'user-1', 'run-1'
    tm._owner_cpu_ms = 2000.0  # a positive owner line, so every report writes a debit
    tm._report_interval_seconds = 0.0
    tm._audit_task_usage = MagicMock(side_effect=lambda: asyncio.sleep(0))
    release = asyncio.Event()
    writing = {'now': 0, 'most': 0, 'calls': 0}

    async def apply_debit(**row):
        writing['now'] += 1
        writing['calls'] += 1
        writing['most'] = max(writing['most'], writing['now'])
        try:
            await release.wait()
        finally:
            writing['now'] -= 1
        return True

    monkeypatch.setattr(sys.modules['ai.account'].account, 'apply_debit', apply_debit)

    tm.start_monitoring()
    for _ in range(300):
        if writing['calls']:
            break
        await asyncio.sleep(0.01)
    assert writing['calls'] == 1, 'a report is writing'
    stalled_at = sampler.calls
    for _ in range(300):
        if sampler.calls >= stalled_at + 3:
            break
        await asyncio.sleep(0.01)

    assert sampler.calls >= stalled_at + 3, 'sampling goes on while the write waits'
    assert writing['calls'] == 1, "the next report waits for the last one's writes"
    release.set()
    await tm.stop_monitoring()
    assert writing['most'] == 1 and writing['calls'] >= 2  # the final report wrote after it


async def test_a_stop_in_the_first_interval_ends_the_loop_at_once(fake_psutil):
    """A pod sampler's 15 s first interval does not hold the stop for CONST_METRICS_STOP_TIMEOUT."""
    sampler = _Sampler([(80.0, 256 * 1024 * 1024)], min_interval=15.0)
    tm, _ = _make_sampled(fake_psutil, sampler)
    tm._report_to_billing_system = MagicMock(side_effect=lambda: asyncio.sleep(0))
    tm._audit_task_usage = MagicMock(side_effect=lambda: asyncio.sleep(0))

    tm.start_monitoring()
    await asyncio.sleep(0)  # the loop is in its first wait
    loop_task = tm._monitoring_task
    await tm.stop_monitoring()

    assert loop_task.done() and not loop_task.cancelled()
    assert sampler.calls == 0


async def test_monitoring_loop_counts_the_time_a_reading_takes(fake_psutil, monkeypatch):
    """The interval ends when the reading arrives: a stop asked for during a slow read still bills it."""
    clock = [1000.0]
    monkeypatch.setattr(task_metrics, 'time', SimpleNamespace(time=lambda: clock[0]))

    class SlowSampler(_Sampler):
        """A docker stats call that takes 5 s, during which the task is stopped."""

        async def sample(self):
            """Advance the clock by 5 s and ask the loop to stop before answering."""
            clock[0] += 5.0
            tm._stop_monitoring.set()
            return await super().sample()

    sampler = SlowSampler([(80.0, 256 * 1024 * 1024)])
    tm, _ = _make_sampled(fake_psutil, sampler, sample_interval=0.01)
    tm._report_to_billing_system = MagicMock(side_effect=lambda: asyncio.sleep(0))
    tm._audit_task_usage = MagicMock(side_effect=lambda: asyncio.sleep(0))
    tm.set_service_up(True)  # ungate billing accumulators

    tm.start_monitoring()
    await asyncio.wait_for(tm._monitoring_task, timeout=5)

    assert sampler.calls == 1
    assert tm._duration_seconds == pytest.approx(5.0)


async def test_a_request_that_begins_while_the_process_tree_is_read_is_the_next_samples(fake_psutil):
    """The tree is read on a worker thread, so a request can begin during the read: it makes the NEXT sample busy.

    Whether a sample was busy is taken at the sample's end, before the read
    is awaited. Taken after it, a request that began and ended during the
    read made this sample's idle CPU billable and left the next sample, which
    measures the request's own CPU, idle.
    """
    tm, _ = _make_metrics(fake_psutil, sample_interval=0.01)
    tm._report_to_billing_system = MagicMock(side_effect=lambda: asyncio.sleep(0))
    tm._audit_task_usage = MagicMock(side_effect=lambda: asyncio.sleep(0))
    tm.set_service_up(True)  # ungate billing accumulators
    tm._root_cpu_s = 1.0  # the main process's total at the sample before

    def read():
        """One read of the tree, 0.5 s of CPU since the last; a request comes and goes while it runs."""
        tm.request_began('a')
        tm.request_ended('a')
        tm._stop_monitoring.set()
        return task_metrics.ProcessTreeReading(10.0, 64.0, 1.5, task_metrics.time.time(), [])

    tm._read_process_tree = read
    tm.start_monitoring()
    await asyncio.wait_for(tm._monitoring_task, timeout=5)

    # The sample that ended before the request is idle, and the request is still there for the next one
    assert (tm._idle_cpu_ms, tm._busy_cpu_ms) == (pytest.approx(500.0), 0.0)
    assert tm._in_flight_seen is True


async def test_a_sample_whose_tree_could_not_be_read_keeps_its_request_for_the_next(fake_psutil):
    """Busy is taken before the read; a read that bills nothing hands the request in flight back for the reading that does."""
    tm, _ = _make_metrics(fake_psutil, sample_interval=0.01)
    tm._report_to_billing_system = MagicMock(side_effect=lambda: asyncio.sleep(0))
    tm._audit_task_usage = MagicMock(side_effect=lambda: asyncio.sleep(0))
    tm.set_service_up(True)
    tm.request_began('a')
    tm.request_ended('a')

    def read():
        """The process cannot be read this time."""
        tm._stop_monitoring.set()
        return None

    tm._read_process_tree = read
    tm.start_monitoring()
    await asyncio.wait_for(tm._monitoring_task, timeout=5)

    assert tm._sample_count == 0
    assert tm._in_flight_seen is True


async def test_a_stop_that_cancels_the_loop_during_the_read_keeps_the_request_for_the_final_sample(fake_psutil):
    """The stop may cancel the loop while the tree is read: what was taken for that sample goes back.

    The final sample covers the cancelled sample's interval. With the busy
    state dropped, a request that had come and gone left that interval idle
    and its CPU unbilled.
    """
    import threading

    tm, _ = _make_metrics(fake_psutil, sample_interval=0.01)
    tm._report_to_billing_system = MagicMock(side_effect=lambda: asyncio.sleep(0))
    tm._audit_task_usage = MagicMock(side_effect=lambda: asyncio.sleep(0))
    tm.set_service_up(True)
    tm.request_began('a')
    tm.request_ended('a')
    reading, release = threading.Event(), threading.Event()

    def read():
        """A read of the tree that is still out when the loop is cancelled."""
        reading.set()
        release.wait(5)
        return None

    tm._read_process_tree = read
    tm.start_monitoring()
    await asyncio.to_thread(reading.wait, 5)
    assert tm._in_flight_seen is False, 'taken for the sample being read'
    tm._monitoring_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await tm._monitoring_task
    release.set()

    assert tm._in_flight_seen is True


def test_what_was_taken_for_a_sample_is_not_changed_by_a_request_after_its_end(fake_psutil):
    """``_take_busy`` decides the sample and starts the next one's flag; a later request is the next sample's."""
    tm, _ = _make_metrics(fake_psutil)
    tm.set_service_up(True)
    tm.request_began('a')
    tm.request_ended('a')

    assert tm._take_busy() is True
    assert tm._in_flight_seen is False, 'taken: the next sample starts from the requests in flight now'
    # A request that began after the sample's end does not change what was taken for it
    tm.request_began('b')
    tm.request_ended('b')
    tm._sample_cpu_ms = 200.0
    tm._accumulate_sample(1.0, False)
    assert (tm._idle_cpu_ms, tm._busy_cpu_ms) == (pytest.approx(200.0), 0.0)
    assert tm._in_flight_seen is True
    # The next sample, with nothing taken ahead of it, is busy on that request
    tm._sample_cpu_ms = 300.0
    tm._accumulate_sample(1.0)
    assert (tm._idle_cpu_ms, tm._busy_cpu_ms) == (pytest.approx(200.0), pytest.approx(300.0))


def test_a_sampler_reading_is_billed_as_its_percent_over_the_interval_when_busy(fake_psutil, monkeypatch):
    """Docker: 150% over a 2 s interval is 3 s of the container's CPU; the owner pays the busy sample's 3 s, not the idle one's.

    The sampler reads the container's counters from outside it (the daemon
    reads the cgroup), so its figure is the server's own, like psutil's.
    """
    _monotonic(monkeypatch)
    tm, _ = _make_sampled(fake_psutil, _Sampler([]))
    tm.org_id, tm.user_id, tm.billing_run_id = 'org-1', 'user-1', 'run-1'
    tm.set_service_up(True)
    tm._apply_sampler_reading((150.0, 0))
    tm._accumulate_sample(2.0)  # no request in flight: idle
    tm.request_began('a')
    tm._apply_sampler_reading((150.0, 0))
    tm._accumulate_sample(2.0)
    tm.request_ended('a')

    assert (tm._busy_cpu_ms, tm._idle_cpu_ms) == (pytest.approx(3000.0), pytest.approx(3000.0))
    debit = _report(tm, monkeypatch)
    lines = {call.kwargs['description']: call.kwargs['amount'] for call in debit.await_args_list}
    assert lines['cpu_utilization'] == pytest.approx(3.0)


# One sample interval, in real seconds for the loop's wait and in fake seconds on the clock
_TICK = 0.05


class _ClockSampler(_Sampler):
    """Readings on a fake clock: each arrives a given time after the last pass; the last one stops the loop."""

    def __init__(self, clock, steps):
        """``steps``: ``(seconds, reading)``; ``(seconds, reading, after[, ready])`` calls set_service_up during the read."""
        super().__init__([step[1] for step in steps])
        self.clock = clock
        self.steps = list(steps)
        self.metrics = None

    async def sample(self):
        """Move the clock to the reading's arrival, calling set_service_up on the way when the step says."""
        seconds, _, *ready = self.steps.pop(0)
        if ready:
            self.clock[0] += ready[0]
            self.metrics.set_service_up(ready[1] if len(ready) > 1 else True)
            seconds -= ready[0]
        self.clock[0] += seconds
        if not self.steps:
            self.metrics._stop_monitoring.set()
        return await super().sample()


def _on_clock(fake_psutil, monkeypatch, steps):
    """A sampled TaskMetrics on a fake clock at 1000.0, its interval _TICK; the clock never reaches a billing report."""
    clock = [1000.0]
    monkeypatch.setattr(task_metrics, 'time', SimpleNamespace(time=lambda: clock[0], monotonic=lambda: clock[0]))
    sampler = _ClockSampler(clock, steps)
    tm, status = _make_sampled(fake_psutil, sampler, sample_interval=_TICK)
    sampler.metrics = tm
    return tm, status, clock, sampler


async def test_readiness_during_a_read_bills_only_the_time_after_it(fake_psutil, monkeypatch):
    """Ready 0.5 into a read of 2 intervals: 1.5 are billed, not 2; a second ready signal later cuts nothing."""
    reading = (80.0, 256 * 1024 * 1024)
    tm, _, _, _ = _on_clock(
        fake_psutil,
        monkeypatch,
        [(_TICK, reading), (2 * _TICK, reading, 0.5 * _TICK), (_TICK, reading, 0.5 * _TICK)],
    )

    tm.start_monitoring()
    await asyncio.wait_for(tm._monitoring_task, timeout=5)

    # Gated first interval: 0; then 1.5 of the second and the whole third
    assert tm._duration_seconds == pytest.approx(2.5 * _TICK)
    assert tm._cpu_seconds == pytest.approx(80.0 * 2.5 * _TICK / 100.0)


async def test_readiness_during_the_wait_bills_only_the_time_after_it(fake_psutil, monkeypatch):
    """Ready 0.4 into the loop's wait: the reading at 1.0 bills 0.6 of the interval, not all of it."""
    tm, _, clock, sampler = _on_clock(fake_psutil, monkeypatch, [(0.6 * _TICK, (80.0, 256 * 1024 * 1024))])

    tm.start_monitoring()
    await asyncio.sleep(0)  # the loop is in its first wait
    clock[0] += 0.4 * _TICK
    tm.set_service_up(True)
    assert sampler.calls == 0
    await asyncio.wait_for(tm._monitoring_task, timeout=5)

    assert sampler.calls == 1
    assert tm._duration_seconds == pytest.approx(0.6 * _TICK)


@pytest.mark.parametrize('private', [True, False])
async def test_a_missed_reading_is_billed_by_the_next_one(fake_psutil, monkeypatch, private):
    """A gap of 1.5 intervals is billed whole at the next reading's values; a shared engine still debits nothing."""
    import sys

    reading = (800.0, 256 * 1024 * 1024)
    tm, status, _, _ = _on_clock(fake_psutil, monkeypatch, [(_TICK, reading), (1.5 * _TICK, None), (_TICK, reading)])
    tm.org_id, tm.billing_run_id, tm.debit_remainder = 'org-1', 'run-1', private
    account = sys.modules['ai.account'].account
    monkeypatch.setattr(account, 'apply_debit', AsyncMock(return_value=True))
    monkeypatch.setattr(account, 'audit', AsyncMock())
    tm.set_service_up(True)
    # Only a busy sample's CPU is billed: every sample here is busy (as a scan's), on both engines
    tm._own_source = True

    tm.start_monitoring()
    await asyncio.wait_for(tm._monitoring_task, timeout=5)
    await tm.stop_monitoring()

    # The first interval, then the gap and the next reading's own interval
    assert tm._duration_seconds == pytest.approx(3.5 * _TICK)
    debits = {call.kwargs['description']: call.kwargs['amount'] for call in account.apply_debit.await_args_list}
    if private:
        assert debits['cpu_utilization'] == status.tokens.cpu_utilization == pytest.approx(1.4)
    else:
        assert debits == {}


def _billed_shared(tm, monkeypatch):
    """Bill ``tm`` as a shared engine whose controls are their own callers; its usage writes are recorded and returned."""
    tm.org_id, tm.billing_run_id, tm.debit_remainder = 'org-1', 'run-1', False
    tm._attribute_control = lambda key: _owned_by(key)
    written = AsyncMock(return_value=True)
    tm.usage_sink = task_metrics.UsageSink(post=written)
    account = sys.modules['ai.account'].account
    monkeypatch.setattr(account, 'apply_debit', AsyncMock(return_value=True))
    monkeypatch.setattr(account, 'audit', AsyncMock())
    return written


def _by_user(written, field='amount'):
    """One field of the recorded usage writes (``_billed_shared``), added up by user."""
    totals = {}
    for call in written.await_args_list:
        user = call.kwargs['user_id']
        totals[user] = totals.get(user, 0) + call.kwargs[field]
    return totals


async def test_a_report_due_while_a_reading_is_missing_leaves_the_gap_to_the_controls_it_ran_for(
    fake_psutil, monkeypatch
):
    """CodeRabbit (#3543): a shared engine's report falls due while a reading is missing; A, who ran in the gap, pays it.

    A's request is in flight for three intervals, the second reading
    missing, and a report falls due at that missing reading. Then A's
    answer comes back and B's request runs for one interval, and the next
    report splits. At 200 % each interval is 0.1 tokens: A pays 0.3, B 0.1.
    On the code before, the report in the gap split the window without the
    gap's CPU (A paid 0.1), and the next report split the gap over the
    in-flight time since then, one interval each: A paid 0.15 more and B
    0.15, of which 0.05 is CPU A used in the gap.
    """
    reading = (200.0, 256 * 1024 * 1024)
    tm, _, _, sampler = _on_clock(
        fake_psutil, monkeypatch, [(_TICK, reading), (_TICK, None), (_TICK, reading), (_TICK, reading)]
    )
    written = _billed_shared(tm, monkeypatch)
    tm.set_service_up(True)
    # A report falls due at the missing reading (2 intervals) and at the last one (4)
    tm._report_interval_seconds = 1.5 * _TICK
    tm.request_began('a')
    read = sampler.sample

    async def sample():
        """The last read starts once the gap is billed: A's answer is back and B's request goes out."""
        if len(sampler.steps) == 1:
            tm.request_ended('a')
            tm.request_began('b')
        return await read()

    sampler.sample = sample

    tm.start_monitoring()
    await asyncio.wait_for(tm._monitoring_task, timeout=5)
    await tm.stop_monitoring()

    assert _by_user(written) == pytest.approx({'user-a': 0.3, 'user-b': 0.1})


@pytest.mark.parametrize(
    'last, expected',
    [
        # The final reading bills the 2 intervals since the loop's last one: the 4 are split over all 3 controls
        ((200.0, 256 * 1024 * 1024), {'user-a': 0.2, 'user-c': 0.1, 'user-b': 0.1}),
        # No CPU measured after the loop's last reading: its 2 intervals are split over what they ran
        (None, {'user-a': 0.1, 'user-c': 0.1, 'user-b': 0.0}),
        ((200.0, 256 * 1024 * 1024, 999.0), {'user-a': 0.1, 'user-c': 0.1, 'user-b': 0.0}),
        (RuntimeError('the runtime cannot be read'), {'user-a': 0.1, 'user-c': 0.1, 'user-b': 0.0}),
    ],
    ids=['measured', 'missing', 'ended-before-ready', 'failed'],
)
async def test_the_final_split_after_a_missing_last_reading_weighs_only_what_the_readings_measured(
    fake_psutil, monkeypatch, last, expected
):
    """#4196 point 5a: the engine's end measures no CPU after the loop's last reading; B, who ran only after it, pays none.

    A and C are in flight for the loop's two readings (200 %: 0.1 tokens an
    interval). Then C's answer comes back, B's request goes out, and the
    engine ends two intervals later. A's thread measured 200 ms in its 4
    intervals in flight, C's 100 ms in its 2, B's 100 ms in its 2. With a
    final reading, the 4 intervals' CPU is split over all of it. Without one
    (none, a pod's window that ended before readiness, a read that fails),
    only the loop's 2 intervals are billed, and they ran A and C: each weighs
    by the thread CPU of its time in them (half of A's 200 ms, all of C's
    100 ms), so each pays 0.1, and B 0 for its request, still counted. On
    the code before, that split weighed the time and thread CPU up to the
    stop: B paid 0.05 of CPU used before its request began, and C 0.05.
    """
    reading = (200.0, 256 * 1024 * 1024)
    tm, _, clock, sampler = _on_clock(fake_psutil, monkeypatch, [(_TICK, reading), (_TICK, reading)])
    tm._attribute = lambda trace_id: _owned_by({1: 'a', 2: 'c', 3: 'b'}[trace_id])
    written = _billed_shared(tm, monkeypatch)
    tm.set_service_up(True)
    tm.request_began('a')
    tm.request_began('c')

    tm.start_monitoring()
    await asyncio.wait_for(tm._monitoring_task, timeout=5)
    # C's answer is back and B's request goes out
    tm.request_ended('c')
    tm.open_binding('b')
    tm.request_began('b')
    tm.merge_subprocess_metrics(
        _snapshot(0.0, 0.0, t1=(200.0, 0.0, 0.0, False), t2=(100.0, 0.0, 0.0, False), t3=(100.0, 0.0, 0.0, False))
    )

    async def final():
        """The engine's end, two intervals after the loop's last reading."""
        clock[0] += 2 * _TICK
        if isinstance(last, Exception):
            raise last
        return last

    sampler.sample = final
    await tm.stop_monitoring()

    assert _by_user(written) == pytest.approx(expected)
    assert _by_user(written, 'request_count')['user-b'] == 1
    # What the split took is off the measured time too
    assert {key: record.measured_ms for key, record in tm._in_flight.items()} == {'a': 0.0, 'c': 0.0, 'b': 0.0}


@pytest.mark.parametrize('loop_finds_it_gone', [False, True], ids=['at-the-end', 'at-a-loop-pass'])
async def test_a_spawned_engine_gone_before_a_sample_splits_only_what_its_samples_measured(
    fake_psutil, monkeypatch, loop_finds_it_gone
):
    """#4196 point 5a under ``--runtime=spawn``: a sample that finds the engine's process gone measures nothing.

    A and C are in flight for the loop's first three samples: the first is
    the process's baseline, the next two measure 200 % (0.1 tokens an
    interval). Then C's answer comes back, B's request goes out and the
    process exits; the engine ends two intervals later, the loop finding
    the process gone once on the way or not. Each thread measured 100 ms an
    interval in flight: A 500, C 300, B 200. Only the 3 intervals sampled
    while the process ran are split: A weighs the 3 of its 5 they measured,
    C all of its 3, so each pays 0.1, and B 0 for its request, still
    counted. On the code before, a sample of the gone process was a reading
    of 0 ms: the split weighed the time up to it, and B paid 0.04 of CPU
    used before its request began.
    """
    clock = [1000.0]
    monkeypatch.setattr(task_metrics, 'time', SimpleNamespace(time=lambda: clock[0], monotonic=lambda: clock[0]))
    proc = MagicMock(name='proc')
    proc.cpu_percent.return_value = 0.0
    proc.memory_info.return_value = SimpleNamespace(rss=0)
    proc.children.return_value = []
    _root_cpu(proc, (10.0, 0.0), (10.1, 0.0), (10.2, 0.0))
    fake_psutil.Process.return_value = proc
    passes = []

    def passed():
        """After each of the loop's passes, one interval passes; the process exits after the third."""
        if tm._stop_monitoring.is_set():
            return  # the loop is over: a snapshot's merge calls this too
        passes.append(clock[0])
        if len(passes) == 3:
            # C's answer is back, B's request goes out, and the engine's process exits
            tm.request_ended('c')
            tm.open_binding('b')
            tm.request_began('b')
            proc.cpu_percent.side_effect = _NoSuchProcess('gone')
        if len(passes) == (4 if loop_finds_it_gone else 3):
            tm._stop_monitoring.set()
        clock[0] += _TICK

    tm, _ = _make_metrics(fake_psutil, sample_interval=_TICK, callback=passed)
    tm._attribute = lambda trace_id: _owned_by({1: 'a', 2: 'c', 3: 'b'}[trace_id])
    written = _billed_shared(tm, monkeypatch)
    tm.set_service_up(True)
    tm.request_began('a')
    tm.request_began('c')

    tm.start_monitoring()
    await asyncio.sleep(0)  # the loop is in its first wait
    clock[0] += _TICK
    await asyncio.wait_for(tm._monitoring_task, timeout=5)
    tm.merge_subprocess_metrics(
        _snapshot(0.0, 0.0, t1=(500.0, 0.0, 0.0, False), t2=(300.0, 0.0, 0.0, False), t3=(200.0, 0.0, 0.0, False))
    )
    clock[0] = 1000.0 + 5 * _TICK
    await tm.stop_monitoring()

    assert len(passes) == (4 if loop_finds_it_gone else 3)
    assert _by_user(written) == pytest.approx({'user-a': 0.1, 'user-c': 0.1, 'user-b': 0.0})
    assert _by_user(written, 'request_count')['user-b'] == 1


async def test_a_report_while_readings_are_missing_forgets_a_released_control_with_nothing_left_to_post(
    fake_psutil, monkeypatch
):
    """#4196 point 5b: a report due while readings are missing forgets a control that released the engine, all posted.

    A report is due at every pass. A's request runs for the first reading
    (200 %: 0.1 tokens), whose report posts it, then A's answer comes back
    and A releases the engine. The next two readings are missing: B's
    request runs for one interval and B releases the engine; C's runs on.
    A's entry goes at a report with no reading. B's stays: its in-flight
    time waits for the next reading's split, which charges the gap's 3
    intervals by thread CPU, B's 100 ms to C's 300 ms. On the code before,
    only a split pruned, so A's entry stayed while readings were missing
    (on a cluster whose readings never come, for the engine's life).
    """
    reading = (200.0, 256 * 1024 * 1024)
    tm, _, _, sampler = _on_clock(
        fake_psutil, monkeypatch, [(_TICK, reading), (_TICK, None), (_TICK, None), (_TICK, reading)]
    )
    tm._attribute = lambda trace_id: _owned_by({2: 'b', 3: 'c'}[trace_id])
    written = _billed_shared(tm, monkeypatch)
    tm.set_service_up(True)
    # A report is due at every pass
    tm._report_interval_seconds = 0.5 * _TICK
    tm.request_began('a')
    read = sampler.sample
    kept = []

    async def sample():
        """A is done before the first missing read, B before the second; the controls kept are noted before the last."""
        if len(sampler.steps) == 3:
            tm.request_ended('a')
            tm.release_control('a')
            tm.request_began('b')
            tm.request_began('c')
        elif len(sampler.steps) == 2:
            tm.merge_subprocess_metrics(
                _ended(tm, _snapshot(0.0, 0.0, t2=(100.0, 0.0, 0.0, True), t3=(300.0, 0.0, 0.0, False)))
            )
            tm.request_ended('b')
            tm.release_control('b')
        elif len(sampler.steps) == 1:
            kept.append(set(tm._controls))
        return await read()

    sampler.sample = sample

    tm.start_monitoring()
    await asyncio.wait_for(tm._monitoring_task, timeout=5)
    await tm.stop_monitoring()

    assert kept == [{'b', 'c'}]
    assert _by_user(written) == pytest.approx({'user-a': 0.1, 'user-b': 0.075, 'user-c': 0.225})


@pytest.mark.parametrize(
    'pending, requests', [('admitted', 1), ('answered', 0), ('in flight', 0)], ids=['admitted', 'answered', 'in-flight']
)
async def test_a_control_released_with_work_not_split_is_forgotten_after_readings_missing_past_its_claim_window(
    fake_psutil, monkeypatch, pending, requests
):
    """CodeRabbit (#4347): a control's end is kept while it has work no split has taken, however long readings are missing.

    A releases the engine before any of its trees reached a snapshot, with
    work only a split takes: a binding admitted (its open failed), a frame
    answered, or a frame still in flight. No reading comes for longer than
    a late claim's window. The next reading's split makes A's entry from its
    own attribution, ended, and the same report forgets it. On the code
    before, a report with no reading dropped A's end after the window, the
    split made the entry not ended, and it stayed, with its in-flight
    figures, until the engine ended.
    """
    reading = (200.0, 256 * 1024 * 1024)
    gap = task_metrics.CONST_ORPHAN_BUCKET_SECONDS + task_metrics.CONST_CLOSED_TREE_SECONDS + _TICK
    tm, _, clock, sampler = _on_clock(fake_psutil, monkeypatch, [(_TICK, reading), (gap, None), (_TICK, reading)])
    written = _billed_shared(tm, monkeypatch)
    tm.set_service_up(True)
    # A report is due at every pass
    tm._report_interval_seconds = 0.5 * _TICK
    read = sampler.sample

    async def sample():
        """A's work and release come before the missing reading; a frame still in flight is answered after it."""
        if len(sampler.steps) == 2:
            if pending == 'admitted':
                tm.open_binding('a', _owned_by('a'))
            else:
                tm.request_began('a')
                if pending == 'answered':
                    clock[0] += _TICK
                    tm.request_ended('a')
            tm.release_control('a')
        elif len(sampler.steps) == 1 and pending == 'in flight':
            tm.request_ended('a')
        return await read()

    sampler.sample = sample

    tm.start_monitoring()
    await asyncio.wait_for(tm._monitoring_task, timeout=5)
    left = (set(tm._controls), set(tm._in_flight), set(tm._ended))
    await tm.stop_monitoring()

    assert left == (set(), set(), set())
    assert _by_user(written, 'request_count') == {'user-a': requests}


async def test_a_long_gap_is_billed_whole_by_the_next_reading(fake_psutil, monkeypatch):
    """Five missed readings: the next reading bills the whole 5-interval gap and its own interval."""
    reading = (80.0, 256 * 1024 * 1024)
    tm, _, _, _ = _on_clock(fake_psutil, monkeypatch, [(_TICK, reading)] + [(_TICK, None)] * 5 + [(_TICK, reading)])
    tm.set_service_up(True)

    tm.start_monitoring()
    await asyncio.wait_for(tm._monitoring_task, timeout=5)

    assert tm._duration_seconds == pytest.approx((1 + 5 + 1) * _TICK)


async def test_a_gap_after_readiness_ended_is_not_billed(fake_psutil, monkeypatch):
    """Not ready from 0.5 into the second pass: the long gap after it holds no billable time."""
    reading = (80.0, 256 * 1024 * 1024)
    tm, _, _, _ = _on_clock(
        fake_psutil,
        monkeypatch,
        [(_TICK, reading), (_TICK, None, 0.5 * _TICK, False)] + [(_TICK, None)] * 4 + [(_TICK, reading)],
    )
    tm.set_service_up(True)

    tm.start_monitoring()
    await asyncio.wait_for(tm._monitoring_task, timeout=5)

    assert tm._duration_seconds == pytest.approx(_TICK)


async def test_a_spawn_task_bills_its_last_values_when_a_sample_fails(fake_psutil, monkeypatch):
    """A spawn task never misses a reading: a pass whose process read fails bills its time, the next read its CPU."""
    clock = [1000.0]
    monkeypatch.setattr(task_metrics, 'time', SimpleNamespace(time=lambda: clock[0], monotonic=lambda: clock[0]))
    answers = [0.0, 40.0, _NoSuchProcess(), 40.0]
    tm, _ = _make_metrics(fake_psutil, sample_interval=_TICK)

    def cpu_percent(interval=None):
        """One interval after the last call (the loop reads the clock just before it); the last stops the loop."""
        answer = answers.pop(0)
        clock[0] += _TICK
        if not answers:
            tm._stop_monitoring.set()
        if isinstance(answer, Exception):
            raise answer
        return answer

    process = fake_psutil.Process.return_value
    process.cpu_percent.side_effect = cpu_percent
    process.memory_info.return_value = SimpleNamespace(rss=256 * 1024 * 1024)
    process.children.return_value = []
    # The process's CPU total at the two reads that succeed: the first is the
    # baseline, the second has 40 % of the two intervals since, the failed one's too
    _root_cpu(process, (10.0, 0.0), (10.0 + 40.0 * 2 * _TICK / 100.0, 0.0))
    tm.set_service_up(True)

    tm.start_monitoring()
    await asyncio.wait_for(tm._monitoring_task, timeout=5)

    assert tm._duration_seconds == pytest.approx(3 * _TICK)
    assert tm._cpu_seconds == pytest.approx(40.0 * 2 * _TICK / 100.0)


async def test_a_psutil_gap_spanning_readiness_bills_only_post_ready_cpu(fake_psutil, monkeypatch):
    """R06-C05-06-b1: unreadable psutil samples spanning readiness do not bill startup CPU."""
    clock = [1000.0]
    monkeypatch.setattr(task_metrics, 'time', SimpleNamespace(time=lambda: clock[0], monotonic=lambda: clock[0]))
    cpu_per_tick = 0.5 * _TICK
    plan = [True, False, False, False, False, False, True]
    total = [0.0]
    calls = [0]

    process = fake_psutil.Process.return_value

    def cpu_percent(interval=None):
        calls[0] += 1
        if calls[0] > 1 and not plan[calls[0] - 2]:
            raise _AccessDenied()
        return 50.0

    process.cpu_percent.side_effect = cpu_percent
    process.memory_info.return_value = SimpleNamespace(rss=0)
    process.cpu_times.side_effect = lambda: SimpleNamespace(user=total[0], system=0.0)
    process.children.return_value = []

    tm, _ = _make_metrics(fake_psutil, sample_interval=_TICK)
    tm._own_source = True

    class _Tick(asyncio.Event):
        waits = 0

        async def wait(self):
            self.waits += 1
            clock[0] += 0.5 * _TICK
            if self.waits == len(plan):
                tm.set_service_up(True)
            clock[0] += 0.5 * _TICK
            if self.waits <= len(plan):
                total[0] += cpu_per_tick
            else:
                self.set()
            return await super().wait()

    tm._stop_monitoring = _Tick()
    tm.start_monitoring()
    await asyncio.wait_for(tm._monitoring_task, timeout=5)

    assert tm._duration_seconds == pytest.approx(0.5 * _TICK)
    assert tm._cpu_seconds == pytest.approx(0.5 * cpu_per_tick)


async def test_psutil_readiness_opening_while_worker_queued_bills_post_ready_cpu(fake_psutil, monkeypatch):
    """When set_service_up(True) fires while to_thread(_read_process_tree) is queued, tree.at preserves post-ready CPU."""
    clock = [1000.0]
    monkeypatch.setattr(task_metrics, 'time', SimpleNamespace(time=lambda: clock[0], monotonic=lambda: clock[0]))

    # Monitor loop path: sample 1 at t=1000 (pre-ready baseline), sample 2 starts at t=1001,
    # readiness opens at t=1001.5 while worker is queued, reading lands at tree.at=1002.0 with 1.0s CPU delta.
    tm, _ = _make_metrics(fake_psutil, sample_interval=_TICK)
    tm._own_source = True
    reads = 0

    async def fake_to_thread(fn):
        nonlocal reads
        reads += 1
        if reads == 1:
            return task_metrics.ProcessTreeReading(10.0, 64.0, 0.0, 1000.0, [])
        clock[0] = 1001.5
        tm.set_service_up(True)
        clock[0] = 1002.0
        return task_metrics.ProcessTreeReading(50.0, 64.0, 1.0, 1002.0, [])

    monkeypatch.setattr(asyncio, 'to_thread', fake_to_thread)

    class _TwoTicks(asyncio.Event):
        waits = 0

        async def wait(self):
            self.waits += 1
            if self.waits == 1:
                clock[0] = 1000.0
            elif self.waits == 2:
                clock[0] = 1001.0
            else:
                self.set()
            return await super().wait()

    tm._stop_monitoring = _TwoTicks()
    tm.start_monitoring()
    await asyncio.wait_for(tm._monitoring_task, timeout=5)

    # Interval [1000.0, 1002.0] = 2.0s, ready [1001.5, 1002.0] = 0.5s -> 0.5/2.0 of 1.0s CPU = 0.25s.
    assert tm._cpu_seconds == pytest.approx(0.25)

    # Final sample path: same race when readiness opens while final to_thread is queued.
    clock[0] = 2000.0
    tm2, _ = _make_metrics(fake_psutil, sample_interval=_TICK)
    tm2._own_source = True
    tm2._root_cpu_s = 0.0
    tm2._last_child_sample = 2000.0
    tm2._last_sample_time = 2000.0

    async def fake_final_to_thread(fn):
        clock[0] = 2001.0
        tm2.set_service_up(True)
        clock[0] = 2002.0
        return task_metrics.ProcessTreeReading(50.0, 64.0, 2.0, 2002.0, [])

    monkeypatch.setattr(asyncio, 'to_thread', fake_final_to_thread)
    clock[0] = 2000.5
    await tm2._final_sample()

    # Interval [2000.0, 2002.0] = 2.0s, ready [2001.0, 2002.0] = 1.0s -> 1.0/2.0 of 2.0s CPU = 1.0s.
    assert tm2._cpu_seconds == pytest.approx(1.0)


async def test_pre_ready_psutil_reading_does_not_disable_scaling_for_crossing_sample(fake_psutil, monkeypatch):
    """A pre-ready tree.at applied after readiness zeroes its CPU without disabling scaling on the crossing sample."""
    clock = [1000.0]
    monkeypatch.setattr(task_metrics, 'time', SimpleNamespace(time=lambda: clock[0], monotonic=lambda: clock[0]))

    tm, _ = _make_metrics(fake_psutil, sample_interval=_TICK)
    tm._own_source = True
    reads = 0

    async def fake_to_thread(fn):
        nonlocal reads
        reads += 1
        if reads == 1:
            # Baseline at t=1000.0 while pre-ready
            return task_metrics.ProcessTreeReading(10.0, 64.0, 0.0, 1000.0, [])
        if reads == 2:
            # Reading captured at t=1001.0, then readiness opens at t=1001.5 before result is applied
            clock[0] = 1001.5
            tm.set_service_up(True)
            return task_metrics.ProcessTreeReading(80.0, 64.0, 1.0, 1001.0, [])
        if reads == 3:
            # Next reading spans [1001.0, 1002.0] across readiness at 1001.5 -> 0.5s of 1.0s CPU is post-ready
            clock[0] = 1002.0
            return task_metrics.ProcessTreeReading(50.0, 64.0, 2.0, 1002.0, [])
        # Fully post-ready reading [1002.0, 1003.0] -> full 1.0s CPU billed
        clock[0] = 1003.0
        return task_metrics.ProcessTreeReading(50.0, 64.0, 3.0, 1003.0, [])

    monkeypatch.setattr(asyncio, 'to_thread', fake_to_thread)

    class _FourTicks(asyncio.Event):
        waits = 0

        async def wait(self):
            self.waits += 1
            if self.waits == 1:
                clock[0] = 1000.0
            elif self.waits == 2:
                clock[0] = 1001.0
            elif self.waits == 3:
                clock[0] = 1002.0
            elif self.waits == 4:
                clock[0] = 1003.0
            else:
                self.set()
            return await super().wait()

    tm._stop_monitoring = _FourTicks()
    tm.start_monitoring()
    await asyncio.wait_for(tm._monitoring_task, timeout=5)

    assert tm._cpu_seconds == pytest.approx(1.5)
    assert tm._busy_cpu_ms == pytest.approx(1500.0)


@pytest.mark.parametrize(
    'window_end, cpu_seconds',
    [
        # Ended before ready (0.5): nothing billed at 400 %, the next reading bills 0.5 + 1 at 80 %
        (0.2, 0.8 * 1.5),
        # Ended after ready: 0.5 billed at 400 %, then 1 at 80 %
        (0.7, 4.0 * 0.5 + 0.8 * 1.0),
    ],
)
async def test_a_window_that_ended_before_ready_is_not_billed(fake_psutil, monkeypatch, window_end, cpu_seconds):
    """A pod's reading averages a past window: one that ended before ready is shown and in the peaks, not billed."""
    tm, status, _, _ = _on_clock(
        fake_psutil,
        monkeypatch,
        [
            (_TICK, (400.0, 256 * 1024 * 1024, 1000.0 + window_end * _TICK), 0.5 * _TICK),
            (_TICK, (80.0, 256 * 1024 * 1024, 1000.0 + 1.9 * _TICK)),
        ],
    )

    tm.start_monitoring()
    await asyncio.wait_for(tm._monitoring_task, timeout=5)

    assert tm._duration_seconds == pytest.approx(1.5 * _TICK)
    assert tm._cpu_seconds == pytest.approx(cpu_seconds * _TICK)
    assert status.metrics.peak_cpu_percent == pytest.approx(100.0)
    assert status.metrics.cpu_percent == pytest.approx(20.0)


def test_orphan_open_copies_after_a_closed_copy_still_weigh_when_given_up(fake_psutil, monkeypatch):
    """Open copies arriving while an unclaimed tree sits in _orphans still raise its figure, so other callers never pay it."""
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a'}, seeded=False)
    _unbounded(tm, 'a')
    tm._in_flight['a'].window_ms = 10_000.0
    tm.merge_subprocess_metrics(_snapshot(0.0, 0.0, t1=(0.0, 0.0, 0.0, False), t3=(100.0, 0.0, 0.0, True)))
    tm.merge_subprocess_metrics(_snapshot(0.0, 0.0, t1=(500.0, 0.0, 0.0, False), t3=(600.0, 0.0, 0.0, False)))
    tm.merge_subprocess_metrics(_snapshot(0.0, 0.0, t1=(1000.0, 0.0, 0.0, False), t3=(1000.0, 0.0, 0.0, False)))
    _busy_cpu(tm, 2000.0)
    _lapse(tm, 3)
    tm.merge_subprocess_metrics(_snapshot(0.0, 0.0, t1=(1000.0, 0.0, 0.0, False)))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'a': 1.0})


def test_copy_after_give_up_with_more_cpu_weighs_its_rise_to_nobody(fake_psutil, monkeypatch):
    """A late copy arriving after a tree was given up weighs any rise in split CPU under given-up weight, not onto other callers."""
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a'}, seeded=False)
    _unbounded(tm, 'a')
    tm._in_flight['a'].window_ms = 10_000.0
    tm.merge_subprocess_metrics(_snapshot(0.0, 0.0, t1=(0.0, 0.0, 0.0, False), t3=(100.0, 0.0, 0.0, True)))
    _lapse(tm, 3)
    tm.merge_subprocess_metrics(_snapshot(0.0, 0.0, t1=(500.0, 0.0, 0.0, False), t3=(1000.0, 0.0, 0.0, True)))
    tm.merge_subprocess_metrics(_snapshot(0.0, 0.0, t1=(1000.0, 0.0, 0.0, False)))
    _busy_cpu(tm, 2000.0)
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'a': 1.0})


def test_unclaimed_open_trace_adopted_with_full_figures_when_claim_lands_while_idle(fake_psutil):
    """An unclaimed open trace omitted from later dirty-trace snapshots is adopted with all timers/counters once claimed."""
    owners = {}
    tm = task_metrics.TaskMetrics(
        pid=1,
        task_status=make_status(),
        debit_remainder=False,
        attribute=lambda tid: owners.get(tid),
    )
    tm.set_service_up(True)

    # First snapshot carries open trace 42 before its claim lands
    tm.merge_subprocess_metrics(
        {
            'traces': {
                '42': {
                    'timers': {'cpu_thread': 12.0, 'gpu_compute': 50.0},
                    'counters': {'requests': 1, 'llm.openai.gpt-4o.in': 100},
                    'closed': False,
                }
            }
        }
    )
    assert 42 not in tm.traces
    assert 42 in tm._unclaimed

    # Claim lands while trace 42 is idle (subsequent snapshot omits 42)
    owners[42] = task_metrics.TraceUsage(
        control_key='ctrl-1',
        billing=SimpleNamespace(org_id='org1', user_id='u1', team_id='t1'),
    )
    tm.merge_subprocess_metrics({'traces': {}})

    # Adopted into tm.traces with full timers and counters preserved
    assert 42 in tm.traces
    assert 42 not in tm._unclaimed
    assert 42 not in tm._unclaimed_buckets
    assert tm.traces[42].timers['cpu_thread'] == 12.0
    assert tm.traces[42].timers['gpu_compute'] == 50.0
    assert tm.traces[42].counters == {'requests': 1, 'llm.openai.gpt-4o.in': 100}

    # Also verify end_tree() adopts a newly claimable unclaimed open trace directly
    tm.merge_subprocess_metrics(
        {
            'traces': {
                '43': {'timers': {'cpu_thread': 5.0, 'gpu_compute': 20.0}, 'counters': {'requests': 1}, 'closed': False}
            }
        }
    )
    owners[43] = task_metrics.TraceUsage(
        control_key='ctrl-1',
        billing=SimpleNamespace(org_id='org1', user_id='u1', team_id='t1'),
    )
    tm.end_tree(43)
    assert 43 in tm.traces
    assert 43 not in tm._unclaimed_buckets
    assert tm.traces[43].timers['gpu_compute'] == 20.0


def test_reserved_cpu_stays_retryable_when_early_adoption_rate_lookup_fails(fake_psutil, monkeypatch):
    """If get_billing_rates raises during early bucket adoption, the CPU reservation retries without double-counting seen."""
    import os

    from ai.account import account as account_singleton

    owners = {}
    posted = []

    class _Sink:
        def post(self, usage, tokens, requests=0):
            posted.append((usage.control_key, dict(tokens), requests))

    tm = task_metrics.TaskMetrics(
        pid=os.getpid(),
        task_status=make_status(),
        debit_remainder=False,
        attribute=lambda tid: owners.get(tid),
        usage_sink=_Sink(),
    )
    mono = [100.0]
    monkeypatch.setattr(task_metrics.time, 'monotonic', lambda: mono[0])
    tm.merge_subprocess_metrics(
        {'traces': {'77': {'timers': {'cpu_thread': 10.0}, 'counters': {'requests': 1}, 'closed': False}}}
    )
    tm._weighed[77] = {'cpu_thread': 10.0}
    tm._reserved[77] = 500.0
    owners[77] = task_metrics.TraceUsage(
        control_key='ctrl-retry',
        billing=SimpleNamespace(org_id='org1', user_id='u1', team_id='t1'),
    )
    # Give the control in-flight headroom on InFlightTime so _bounded admits the full 500 ms reservation
    tm.request_began('ctrl-retry')
    tm._in_flight['ctrl-retry'].in_flight_ms = 2000.0
    tm._controls['ctrl-retry'] = tm._control(owners[77])

    # Rate lookup fails on the first report while adopting tree 77
    fail_rates = True

    def flaky_rates():
        if fail_rates:
            raise RuntimeError('rate store down')
        return {'cpu_compute': 1.0}

    monkeypatch.setattr(account_singleton, 'get_billing_rates', flaky_rates)
    tm._prepare_report(bill_cpu=False)

    # Tree was adopted, weighed transferred once to control.seen, and reservation stays pending
    assert 77 in tm.traces
    assert 77 not in tm._unclaimed_buckets
    assert tm._controls['ctrl-retry'].seen['cpu_thread'] == 10.0
    assert tm._reserved.get(77) == 500.0
    assert posted == []

    # Rates recover: next report settles the full 500.0-token reservation once without adding seen a second time
    fail_rates = False
    tm._prepare_report(bill_cpu=False)
    assert 77 not in tm._reserved
    assert tm._controls['ctrl-retry'].seen['cpu_thread'] == 10.0
    assert len(posted) == 1
    assert posted[0][0] == 'ctrl-retry'
    assert posted[0][1] == {'tokens': 500.0}


def test_finalize_tree_preserves_advisory_and_reserved_cpu_when_rates_fail(fake_psutil, monkeypatch):
    """_finalize_tree retains LLM advisory counts and reserved-CPU attribution across a billing-rate outage."""
    import os

    from ai.account import account as account_singleton

    posted = []

    class _Sink:
        def post(self, usage, tokens, requests=0):
            posted.append((usage.control_key, dict(tokens), requests))

    owners = {}
    tm = task_metrics.TaskMetrics(
        pid=os.getpid(),
        task_status=make_status(),
        debit_remainder=False,
        attribute=lambda tid: owners.get(tid),
        usage_sink=_Sink(),
    )
    mono = [50.0]
    monkeypatch.setattr(task_metrics.time, 'monotonic', lambda: mono[0])

    fail_rates = True

    def flaky_rates():
        if fail_rates:
            raise RuntimeError('rate store down')
        return {'cpu_compute': 1.0, 'gpu_inference': 2.0}

    monkeypatch.setattr(account_singleton, 'get_billing_rates', flaky_rates)

    # Open tree with both LLM advisory counters and a pending CPU reservation while rates are down
    owners[88] = task_metrics.TraceUsage(
        control_key='ctrl-fin',
        billing=SimpleNamespace(org_id='org1', user_id='u1', team_id='t1'),
    )
    tm.request_began('ctrl-fin')
    tm._in_flight['ctrl-fin'].in_flight_ms = 2000.0
    tm._reserved[88] = 400.0
    tm._merge_traces(
        {
            '88': {
                'timers': {'cpu_thread': 15.0, 'gpu_inference': 20.0},
                'counters': {'llm.input:openai:gpt-4o': 123},
                'closed': True,
            }
        }
    )

    # Finalize while rates are down: _trace_priced raises for gpu_inference, yet advisory counts are shown
    # (never priced/debited) and reserved CPU attribution is kept for retry.
    with pytest.raises(RuntimeError, match='rate store down'):
        tm._finalize_tree(88)
    assert 88 not in tm.traces
    assert 88 not in tm._final_usage
    assert tm._reserved.get(88) == 400.0
    assert tm._controls['ctrl-fin'].advisory.get('llm.input:openai:gpt-4o') == 123
    assert posted == []

    # Rates recover: pending reservation settles once using retained claim attribution; LLM counts stay unpriced
    fail_rates = False
    tm._prepare_report(bill_cpu=False)
    assert 88 not in tm._reserved
    assert 88 not in tm._reserved_claims
    assert len(posted) == 1
    assert posted[0][0] == 'ctrl-fin'
    assert posted[0][1] == {'tokens': 400.0}
    assert tm._controls['ctrl-fin'].advisory.get('llm.input:openai:gpt-4o') == 123


def test_merge_traces_isolates_adoption_rate_failure_from_incoming_snapshot(fake_psutil, monkeypatch):
    """A billing-rate outage while adopting an unclaimed bucket must not drop incoming trees in the same packet."""
    import os

    from ai.account import account as account_singleton

    posted = []

    class _Sink:
        def post(self, usage, tokens, requests=0):
            posted.append((usage.control_key, dict(tokens), requests))

    owners = {}
    tm = task_metrics.TaskMetrics(
        pid=os.getpid(),
        task_status=make_status(),
        debit_remainder=False,
        attribute=lambda tid: owners.get(tid),
        usage_sink=_Sink(),
    )
    mono = [25.0]
    monkeypatch.setattr(task_metrics.time, 'monotonic', lambda: mono[0])

    # Unclaimed open tree A arrives first and gets a CPU reservation
    tm.merge_subprocess_metrics({'traces': {'101': {'timers': {'cpu_thread': 12.0}, 'counters': {}, 'closed': False}}})
    tm._reserved[101] = 300.0
    owners[101] = task_metrics.TraceUsage(
        control_key='ctrl-a',
        billing=SimpleNamespace(org_id='org1', user_id='u1', team_id='t1'),
    )
    owners[102] = task_metrics.TraceUsage(
        control_key='ctrl-b',
        billing=SimpleNamespace(org_id='org1', user_id='u2', team_id='t1'),
    )
    tm.request_began('ctrl-a')
    tm._in_flight['ctrl-a'].in_flight_ms = 2000.0

    # Billing rates fail during the packet that carries closed tree B
    fail_rates = True

    def flaky_rates():
        if fail_rates:
            raise RuntimeError('rate store down')
        return {'cpu_compute': 1.0}

    monkeypatch.setattr(account_singleton, 'get_billing_rates', flaky_rates)

    tm._merge_traces({'102': {'timers': {'cpu_thread': 25.0}, 'counters': {'requests': 1}, 'closed': True}})

    # Tree A was adopted with reservation retained for retry, AND incoming closed tree B was ingested intact
    assert 101 in tm.traces
    assert 101 not in tm._unclaimed_buckets
    assert tm._reserved.get(101) == 300.0
    assert 102 in tm.traces
    assert tm.traces[102].timers['cpu_thread'] == 25.0
    assert 102 in tm._engine_final

    # Once rates recover, A's reservation settles once
    fail_rates = False
    tm._prepare_report(bill_cpu=False)
    assert 101 not in tm._reserved
    assert len(posted) == 1
    assert posted[0][0] == 'ctrl-a'
    assert posted[0][1] == {'tokens': 300.0}


def test_periodic_report_prunes_expired_closed_trees_and_advisory_shown(fake_psutil):
    """Periodic _prepare_report() evicts expired _closed_trees/_closed_order/_final_usage/_advisory_shown on idle engines."""
    owners = {}
    tm = task_metrics.TaskMetrics(
        pid=1,
        task_status=make_status(),
        debit_remainder=False,
        attribute=lambda tid: owners.get(tid),
    )
    tm.set_service_up(True)

    for tid in range(1, 21):
        owners[tid] = task_metrics.TraceUsage(
            control_key='ctrl-1',
            billing=SimpleNamespace(org_id='org1', user_id='u1', team_id='t1'),
        )
        tm.merge_subprocess_metrics(
            {'traces': {str(tid): {'timers': {'cpu_thread': 1.0}, 'counters': {'requests': 1}, 'closed': True}}}
        )
        tm.end_tree(tid)

    # Also seed an expired and a fresh advisory_shown entry
    now = task_metrics.time.time()
    tm._advisory_shown[999] = (now - task_metrics.CONST_CLOSED_TREE_SECONDS - 10.0, {'llm.input:openai:gpt-4o': 5})
    tm._advisory_shown[1000] = (now, {'llm.input:openai:gpt-4o': 7})
    assert len(tm._closed_trees) == 20
    assert len(tm._final_usage) == 20

    # Advance first 19 closed-tree timestamps past CONST_CLOSED_TREE_SECONDS, keep tid 20 fresh
    tm._closed_order = type(tm._closed_order)(
        (ts - task_metrics.CONST_CLOSED_TREE_SECONDS - 10.0, tid) if tid < 20 else (ts, tid)
        for ts, tid in tm._closed_order
    )
    tm._prepare_report()

    assert tm._closed_trees == {20}
    assert len(tm._closed_order) == 1
    assert set(tm._final_usage) == {20}
    assert set(tm._advisory_shown) == {1000}


def test_bounded_water_filling_matches_cascading_redistribution_and_extreme_weights(fake_psutil):
    """_bounded() places cascading excess proportionally in O(N log N) without losing precision across huge weight spans."""
    tm = task_metrics.TaskMetrics(pid=1, task_status=make_status(), debit_remainder=False)
    tm._cpu_count = 4

    # 4 controls: c0 caps immediately (room=10), c1 caps in round 2 (room=30), c2/c3 split remainder 1:3
    rooms = {'c0': 10.0, 'c1': 30.0, 'c2': 200.0, 'c3': 200.0}
    for k, r in rooms.items():
        rec = tm._in_flight.setdefault(k, task_metrics.InFlightTime())
        rec.in_flight_ms = r / 4.0
    shares = {'c0': 70.0, 'c1': 20.0, 'c2': 5.0, 'c3': 5.0}
    weights = {'c0': 70.0, 'c1': 20.0, 'c2': 5.0, 'c3': 15.0}
    out = tm._bounded(shares, weights)
    # c0 takes 10 (excess 60). Remaining weights: c1=20, c2=5, c3=15 (sum=40).
    # c1 wants 60*20/40=30, room left=10 -> c1 caps at 30 (excess left=50).
    # Remaining weights: c2=5, c3=15 (sum=20). c2 gets +12.5 -> 17.5, c3 gets +37.5 -> 42.5.
    assert out['c0'] == pytest.approx(10.0)
    assert out['c1'] == pytest.approx(30.0)
    assert out['c2'] == pytest.approx(17.5)
    assert out['c3'] == pytest.approx(42.5)
    assert sum(out.values()) == pytest.approx(100.0)

    # Extreme weight span (1.0 down to 1e-260) must not lose precision via catastrophic cancellation
    tm2 = task_metrics.TaskMetrics(pid=1, task_status=make_status(), debit_remainder=False)
    tm2._cpu_count = 1
    tm2._in_flight['big'] = task_metrics.InFlightTime(in_flight_ms=10.0)
    tm2._in_flight['mid'] = task_metrics.InFlightTime(in_flight_ms=20.0)
    tm2._in_flight['tiny1'] = task_metrics.InFlightTime(in_flight_ms=500.0)
    tm2._in_flight['tiny2'] = task_metrics.InFlightTime(in_flight_ms=500.0)
    out2 = tm2._bounded(
        {'big': 100.0, 'mid': 0.0, 'tiny1': 0.0, 'tiny2': 0.0},
        {'big': 1.0, 'mid': 1e-10, 'tiny1': 1e-260, 'tiny2': 3e-260},
    )
    assert out2['big'] == pytest.approx(10.0)
    assert out2['mid'] == pytest.approx(20.0)
    assert out2['tiny1'] == pytest.approx(17.5)
    assert out2['tiny2'] == pytest.approx(52.5)
    assert sum(out2.values()) == pytest.approx(100.0)


# ---------------------------------------------------------------------------
# The tail of a run: a container's running CPU total, and the last reading before the gate closes
# ---------------------------------------------------------------------------


class _Odometer(_Sampler):
    """A sampler that also reads the container's CPU total: ``totals`` in turn (None: unreadable, an Exception: raised)."""

    def __init__(self, totals, readings=()):
        """Hand out ``totals`` in turn, then None."""
        super().__init__(readings)
        self.totals = list(totals)
        self.odo_calls = 0
        self.hold = None
        self.on_call = None  # called with the call's number when a read starts

    async def cpu_seconds(self):
        """The next total; waits for ``hold`` when it is set."""
        self.odo_calls += 1
        if self.on_call is not None:
            self.on_call(self.odo_calls)
        if self.hold is not None:
            await self.hold.wait()
        item = self.totals.pop(0) if self.totals else None
        if isinstance(item, Exception):
            raise item
        return item


async def _opened(fake_psutil, monkeypatch, totals, make=_Odometer):
    """A sampled TaskMetrics on a fake clock at 1000.0 whose gate opened and took its baseline (the first total)."""
    clock = [1000.0]
    monkeypatch.setattr(task_metrics, 'time', SimpleNamespace(time=lambda: clock[0], monotonic=lambda: clock[0]))
    sampler = make(totals)
    tm, _ = _make_sampled(fake_psutil, sampler, sample_interval=1.0)
    tm._report_to_billing_system = MagicMock(side_effect=lambda: asyncio.sleep(0))
    tm._audit_task_usage = MagicMock(side_effect=lambda: asyncio.sleep(0))
    tm.set_service_up(True)
    await tm._baseline_task
    return tm, clock, sampler


async def test_the_total_bills_the_cpu_between_two_readings(fake_psutil, monkeypatch):
    """The baseline is read when the gate opens; a later reading bills exactly its difference, not a rate times time."""
    tm, clock, sampler = await _opened(fake_psutil, monkeypatch, [10.0, 12.5])
    assert tm._cpu_seconds == 0.0, 'what the task used before the gate opened is startup'

    clock[0] += 2.0
    await tm.sample_now()

    assert tm._cpu_seconds == pytest.approx(2.5)
    assert tm._duration_seconds == pytest.approx(2.0)
    assert sampler.calls == 0, "the last reading asks no rate: it is the dashboard's, and a second old"


async def test_a_container_on_a_bigger_machine_than_the_servers_is_billed_in_full(fake_psutil, monkeypatch):
    """Sixteen cores for a second, read by a server that has four: its own cores say nothing of the container's."""
    tm, clock, _ = await _opened(fake_psutil, monkeypatch, [10.0, 26.0])
    assert tm._cpu_count == 4

    clock[0] += 1.0
    await tm.sample_now()

    assert tm._cpu_seconds == pytest.approx(16.0)


class _SlowPercent(_Odometer):
    """A sampler whose percent (always one core) takes two seconds to come."""

    clock = None

    async def sample(self):
        """One core, two seconds later."""
        self.clock[0] += 2.0
        return 100.0, 0


async def test_a_percent_that_stands_in_for_the_total_ends_where_the_total_starts(fake_psutil, monkeypatch):
    """The opening's total failed, and a stop's sample reads the first one: the time after it is the next total's."""
    tm, clock, sampler = await _opened(fake_psutil, monkeypatch, [None, None, 20.0, 23.0], _SlowPercent)
    sampler.clock = clock

    clock[0] += 3.0
    await tm.sample_now()
    assert tm._cpu_seconds == pytest.approx(3.0)
    clock[0] += 1.0
    await tm.sample_now()
    assert tm._cpu_seconds == pytest.approx(6.0)


async def test_a_percent_bills_nothing_after_the_down_report(fake_psutil, monkeypatch):
    """No total at the end: the two seconds the percent takes to come are the shutdown's, not the run's."""
    tm, clock, sampler = await _opened(fake_psutil, monkeypatch, [10.0], _SlowPercent)
    sampler.clock = clock

    clock[0] += 3.0
    tm.close_billing()
    await tm._closing_task
    assert tm._cpu_seconds == tm._duration_seconds == pytest.approx(3.0)
    # Up again: the next run of the pipeline has no such end
    tm.set_service_up(True)
    await tm._baseline_task
    clock[0] += 3.0
    await tm.sample_now()
    assert tm._cpu_seconds == pytest.approx(8.0)


async def test_the_gate_closes_after_one_last_reading_so_the_tail_is_billed(fake_psutil, monkeypatch):
    """Reported down 3 s after the last reading: those 3 s of CPU are billed, what the shutdown uses after is not."""
    tm, clock, _ = await _opened(fake_psutil, monkeypatch, [10.0, 13.0, 20.0])

    clock[0] += 3.0
    tm.close_billing()
    assert tm._billing_gated is False, 'open until the reading is through'
    await tm._closing_task

    assert tm._billing_gated is True and tm._billing_opened_at is None
    assert tm._cpu_seconds == pytest.approx(3.0)
    # The engine's final sample, after the gate: the shutdown's CPU is nobody's
    clock[0] += 1.0
    await tm._final_sample()
    assert tm._cpu_seconds == pytest.approx(3.0)


async def test_the_gate_closes_even_when_the_last_reading_fails(fake_psutil, monkeypatch):
    """No total to read (the container is gone): nothing is billed for the tail, and the gate closes all the same."""
    tm, clock, _ = await _opened(fake_psutil, monkeypatch, [10.0, RuntimeError('exec failed')])

    clock[0] += 3.0
    tm.close_billing()
    await tm._closing_task

    assert tm._billing_gated is True
    assert tm._cpu_seconds == 0.0


async def test_a_pipeline_that_is_up_again_keeps_the_gate_open(fake_psutil, monkeypatch):
    """The down report's last reading was still out when the pipeline came back up: the gate does not close."""
    tm, clock, sampler = await _opened(fake_psutil, monkeypatch, [10.0, 13.0])
    sampler.hold = asyncio.Event()

    clock[0] += 3.0
    tm.close_billing()
    closing = tm._closing_task
    await asyncio.sleep(0)
    tm.set_service_up(True)
    await asyncio.sleep(0)

    assert closing.cancelled()
    assert tm._billing_gated is False and tm._billing_opened_at is not None


async def test_a_second_down_report_while_the_first_reads_adds_no_second_reading(fake_psutil, monkeypatch):
    """Two reports in a row take one reading."""
    tm, clock, sampler = await _opened(fake_psutil, monkeypatch, [10.0, 13.0])
    sampler.hold = asyncio.Event()

    clock[0] += 3.0
    tm.close_billing()
    first = tm._closing_task
    await asyncio.sleep(0)
    tm.close_billing()
    assert tm._closing_task is first
    sampler.hold.set()
    await first

    assert sampler.odo_calls == 2  # the baseline and the one reading
    assert tm._cpu_seconds == pytest.approx(3.0)


async def test_stop_monitoring_waits_for_the_last_reading_before_the_gate_closes(fake_psutil, monkeypatch):
    """The final sample comes after the closing reading: the tail is billed once, whatever the order of events."""
    tm, clock, sampler = await _opened(fake_psutil, monkeypatch, [10.0, 13.0, 99.0])
    sampler.hold = asyncio.Event()
    tm.start_monitoring()

    clock[0] += 3.0
    tm.close_billing()
    await asyncio.sleep(0)
    sampler.hold.set()
    await tm.stop_monitoring()

    assert tm._billing_gated is True
    assert tm._cpu_seconds == pytest.approx(3.0)


class _Script(_Odometer):
    """
    A container the loop samples step by step, on a fake clock.

    Each step is ``(seconds, percent, total, window)``: the clock moves on, then the
    percent and the total are what the runtime answers (None: no answer; a total
    as ``(seconds, total)`` takes that long to read).
    Past the last step nothing answers and the clock stands still.
    """

    def __init__(self, clock, baseline, steps, cpu_limit=None):
        """Answer the opening's read with ``baseline`` and the loop's from ``steps``."""
        super().__init__([baseline])
        self.clock, self.steps, self.cpu_limit = clock, list(steps), cpu_limit
        self.last_window = None
        self.done = asyncio.Event()

    async def sample(self):
        """Take the next step; its total is the next ``cpu_seconds``."""
        if not self.steps:
            self.done.set()
            return None
        seconds, percent, total, window = (*self.steps.pop(0), None)[:4]
        self.last_window = window and (*window, percent / 100 * (window[1] - window[0]))
        self.clock[0] += seconds
        self.totals = [total]
        return None if percent is None else (percent, 0)

    async def cpu_seconds(self):
        """The step's total, after the time it takes to read."""
        total = await super().cpu_seconds()
        if isinstance(total, tuple):
            seconds, total = total
            self.clock[0] += seconds
        return total


class _ScriptNoMemory(_Script):
    """The same, of a pod whose memory cannot be read: its window is listed, and there is no reading."""

    async def sample(self):
        """Take the next step; None."""
        await super().sample()


async def _run_loop(fake_psutil, monkeypatch, baseline, steps, cpu_limit=None, make=_Script):
    """Open the gate at 1000.0, let the real loop take ``steps``, and give back its TaskMetrics."""
    clock = [1000.0]
    monkeypatch.setattr(task_metrics, 'time', SimpleNamespace(time=lambda: clock[0], monotonic=lambda: clock[0]))
    sampler = make(clock, baseline, steps, cpu_limit)
    sampler.min_interval = 0.001
    tm, _ = _make_sampled(fake_psutil, sampler, sample_interval=0.001)
    tm._report_to_billing_system = MagicMock(side_effect=lambda: asyncio.sleep(0))
    tm._audit_task_usage = MagicMock(side_effect=lambda: asyncio.sleep(0))
    tm.set_service_up(True)
    await tm._baseline_task
    tm.start_monitoring()
    await asyncio.wait_for(sampler.done.wait(), timeout=30)
    await tm.stop_monitoring()
    return tm


@pytest.mark.parametrize(
    'baseline, steps, billed',
    [
        # The percent is a noisy guess (3 cores for 2 s); the total is what was used
        (10.0, [(2, 300.0, 11.0), (2, 300.0, 12.0), (2, 0.0, 13.0)], 3.0),
        # No total for one sample: the percent bills it (3 s), and the next totals add only what is beyond that
        (10.0, [(2, 100.0, 12.0), (2, 150.0, None), (2, 100.0, 14.0), (2, 100.0, 17.0)], 7.0),
        # Never a total: the percent bills, as billing always did
        (None, [(2, 100.0, None), (2, 50.0, None)], 3.0),
        # The opening's total failed: the first one read later is the baseline, and the percent bills until then
        (None, [(2, 100.0, 40.0), (2, 100.0, 41.0)], 3.0),
        # And that first one took 3 s to come: the percent ends where it began, and the next total has the 3 s
        (None, [(2, 100.0, (3, 40.0)), (2, 100.0, 45.0)], 7.0),
        # No percent and no total: the next total has it all
        (10.0, [(2, None, None), (2, None, 13.0)], 3.0),
        # A total that arrived after a newer one: no reading, and it does not take the newer one back
        (10.0, [(2, 100.0, 14.0), (0, 100.0, 12.0), (2, 100.0, 15.0)], 5.0),
        # The container was killed after the percent, and its total took 3 s to fail: those 3 s are nobody's
        (10.0, [(2, 100.0, 12.0), (2, 100.0, (3, None))], 4.0),
        # It was alive after all: the next total has those 3 s
        (10.0, [(2, 100.0, 12.0), (2, 100.0, (3, None)), (1, 100.0, 18.0)], 8.0),
    ],
    ids=[
        'noisy-percent',
        'one-total-missing',
        'no-total',
        'late-baseline',
        'late-and-slow-baseline',
        'nothing-then-total',
        'late-total',
        'gone-during-the-read',
        'back-after-a-slow-miss',
    ],
)
async def test_the_loop_bills_what_the_containers_total_adds(fake_psutil, monkeypatch, baseline, steps, billed):
    """The running total bills; a sample without one is billed by the percent, and no CPU is billed twice or lost."""
    tm = await _run_loop(fake_psutil, monkeypatch, baseline, steps)
    assert tm._cpu_seconds == pytest.approx(billed)


@pytest.mark.parametrize('make', [_Script, _ScriptNoMemory], ids=['read', 'no-memory'])
@pytest.mark.parametrize('altered', [50.0, 50.001, 1.0], ids=['flat', 'too-little', 'falling'])
async def test_a_task_that_alters_its_total_is_billed_what_was_measured_outside(
    fake_psutil, monkeypatch, altered, make
):
    """A pod's total is printed inside the pod: a task that makes it say less still pays the metrics API's windows."""
    windows = [(1000.0, 1015.0), (1015.0, 1030.0), (1030.0, 1045.0)]
    steps = [(15, 200.0, altered, window) for window in windows]
    tm = await _run_loop(fake_psutil, monkeypatch, 50.0, steps, make=make)
    assert tm._cpu_seconds == pytest.approx(90.0)


@pytest.mark.parametrize(
    'steps, billed',
    [
        # Four cores while starting, idle once up: the window holds the startup
        ([(5, 400.0, 10.0, (990.0, 1005.0))], 0.0),
        # The same listing read twice, then a window that overlaps it by eight seconds
        ([(15, 100.0, 10.0, (1000.0, 1015.0))] * 2 + [(5, 100.0, 10.0, (1007.0, 1022.0))], 15.0),
        # The API rounds its timestamps to the second: neighbours that seem to overlap by less are two windows
        ([(15, 100.0, 10.0, (1000.0, 1015.0)), (15, 100.0, 10.0, (1014.4, 1029.4))], 30.0),
    ],
    ids=['startup', 'overlap', 'rounded'],
)
async def test_only_whole_windows_of_billed_time_count_as_measured_outside(fake_psutil, monkeypatch, steps, billed):
    """What the windows add up to is never more than the task used, or a flat total would be billed for others' CPU."""
    tm = await _run_loop(fake_psutil, monkeypatch, 10.0, steps)
    assert tm._cpu_seconds == pytest.approx(billed)


async def test_a_task_that_alters_its_total_is_billed_no_more_than_its_cpu_limit(fake_psutil, monkeypatch):
    """On a shared engine other callers pay a share of it: a made-up total is held to what the container could use."""
    steps = [(2, 100.0, 1e6), (2, 100.0, 2e6)]
    tm = await _run_loop(fake_psutil, monkeypatch, 0.0, steps, cpu_limit=0.5)
    assert tm._cpu_seconds == pytest.approx(2.0)


@pytest.mark.parametrize(
    'totals, percents, billed',
    [
        # 5 s of CPU just before the first total, and idle since: the window that holds them comes with the miss
        ((5.0, None, 5.0), (0.0, 100 / 3, 0.0), 5.0),
        # Busy all the time: the miss bills what the windows have beyond the total, and the next total the rest
        ((15.0, None, 45.0), (100.0, 100.0, 100.0), 45.0),
        # No total ever again: what the windows add up to
        ((15.0, None, None), (100.0, 100.0, 100.0), 40.0),
    ],
    ids=['idle-since', 'busy', 'no-more-totals'],
)
async def test_a_missed_total_bills_no_cpu_a_total_billed_before(fake_psutil, monkeypatch, totals, percents, billed):
    """The metrics API's window ends some seconds before its reading: a rate for the interval would bill CPU twice."""
    windows = [(1000.0, 1010.0), (1010.0, 1025.0), (1025.0, 1040.0)]
    steps = [(15, percent, total, window) for percent, total, window in zip(percents, totals, windows)]
    tm = await _run_loop(fake_psutil, monkeypatch, 0.0, steps, cpu_limit=1.0)
    assert tm._cpu_seconds == pytest.approx(billed)


async def test_time_no_window_covered_is_no_credit_for_a_later_total(fake_psutil, monkeypatch):
    """Idle for 15 s with no window, then a made-up total for 15 s a window says were idle too: nothing is billed."""
    steps = [(15, 0.0, 0.0, None), (15, 0.0, 1e6, (1015.0, 1030.0))]
    tm = await _run_loop(fake_psutil, monkeypatch, 0.0, steps, cpu_limit=1.0)
    assert tm._cpu_seconds == 0.0


@pytest.mark.parametrize('totals', [(1e6, 1e6, 1e6), (2.5, 4.0, 10.0)], ids=['made-up', 'honest'])
async def test_a_made_up_total_adds_only_where_no_window_was_measured(fake_psutil, monkeypatch, totals):
    """
    A tenth of a core by the metrics API's windows, up to 5 s before the end: a total can add a full core for those 5 s.

    On a shared engine the other callers pay a share of what it adds. The first window began before the
    opening: what it says still bounds the time after it.
    """
    windows = [(990.0, 1010.0), (1010.0, 1025.0), (1025.0, 1040.0)]
    steps = [(15, 10.0, total, window) for total, window in zip(totals, windows)]
    tm = await _run_loop(fake_psutil, monkeypatch, 0.0, steps, cpu_limit=1.0)
    assert tm._cpu_seconds == pytest.approx(2.0 + 1.5 + 1.5 + 5.0)


@pytest.mark.parametrize(
    'baseline, first', [(0.0, []), (None, [(15, 0.0, 0.0)])], ids=['at-the-opening', 'in-the-loop']
)
async def test_the_time_the_reads_take_is_not_allowed_for_twice(fake_psutil, monkeypatch, baseline, first):
    """Two differences share the read between them; together a made-up total gets the limit for the run's time, no more."""
    # From the baseline: reads from 15 to 17, 32 to 34 and 49 to 51
    tm = await _run_loop(fake_psutil, monkeypatch, baseline, first + [(15, 100.0, (2, 1e6))] * 3, cpu_limit=1.0)
    assert tm._cpu_seconds == pytest.approx(51.0)


async def test_an_idle_hour_is_no_credit_for_a_made_up_total(fake_psutil, monkeypatch):
    """The limit counts from the last read, not only from the start of the run."""
    steps = [(3600, 0.0, 0.0), (2, 0.0, 1e6)]
    tm = await _run_loop(fake_psutil, monkeypatch, 0.0, steps, cpu_limit=1.0)
    assert tm._cpu_seconds == pytest.approx(2.0)


async def test_the_loop_reads_no_total_before_the_gate_opens(fake_psutil, monkeypatch):
    """Nothing is billed then, and a read costs a command: the opening reads its own baseline."""
    clock = [1000.0]
    monkeypatch.setattr(task_metrics, 'time', SimpleNamespace(time=lambda: clock[0], monotonic=lambda: clock[0]))
    sampler = _Script(clock, 10.0, [(2, 100.0, 11.0)] * 3)
    sampler.min_interval = 0.001
    tm, _ = _make_sampled(fake_psutil, sampler, sample_interval=0.001)
    tm.start_monitoring()
    await asyncio.wait_for(sampler.done.wait(), timeout=30)
    await tm.stop_monitoring()
    assert sampler.odo_calls == 0 and tm._cpu_seconds == 0.0


async def test_the_loop_bills_only_the_time_after_a_sample_taken_while_it_read(fake_psutil, monkeypatch):
    """A stop's sample billed up to 1003.0 while the loop's reading was out: the loop's covers the second after it."""
    tm = None

    class Meanwhile(_Script):
        """The other sample ends a second before this one's reading arrives."""

        async def sample(self):
            """As the script, and note the other sample's end."""
            reading = await super().sample()
            if reading is not None:
                tm._last_sample_time = self.clock[0] - 1.0
            return reading

    clock = [1000.0]
    monkeypatch.setattr(task_metrics, 'time', SimpleNamespace(time=lambda: clock[0], monotonic=lambda: clock[0]))
    sampler = Meanwhile(clock, None, [(4, 100.0, None)])
    sampler.min_interval = 0.001
    tm, _ = _make_sampled(fake_psutil, sampler, sample_interval=0.001)
    tm.set_service_up(True)
    await tm._baseline_task
    tm.start_monitoring()
    await asyncio.wait_for(sampler.done.wait(), timeout=30)
    await tm.stop_monitoring()
    assert tm._cpu_seconds == pytest.approx(1.0)


@pytest.mark.parametrize(
    'reading, window, billed',
    [
        ((100.0, 0), None, 3.0),
        ((100.0, 0, None), None, 0.0),
        ((100.0, 0, 1002.0), (1000.0, 1002.0, 2.0), 2.0),
        # The percent is the whole pod's; the task's own container used half of it
        ((100.0, 0, 1002.0), (1000.0, 1002.0, 1.0), 1.0),
        ((100.0, 0, 1002.0), (990.0, 1002.0, 12.0), 0.0),
        (None, None, 0.0),
    ],
    ids=['now', 'window-unknown', 'whole-window', 'sidecar', 'window-with-startup', 'no-reading'],
)
async def test_the_closing_reading_that_fails_is_billed_as_far_as_the_percent_was_measured(
    fake_psutil, monkeypatch, reading, window, billed
):
    """No total at the end (no exec right, the pod is gone): a past window's percent says nothing of the time after it."""
    clock = [1000.0]
    monkeypatch.setattr(task_metrics, 'time', SimpleNamespace(time=lambda: clock[0], monotonic=lambda: clock[0]))
    sampler = _Odometer([10.0, None], readings=[reading])
    sampler.last_window = window
    tm, _ = _make_sampled(fake_psutil, sampler)
    tm.set_service_up(True)
    await tm._baseline_task
    clock[0] += 3.0
    tm.close_billing()
    await tm._closing_task
    assert tm._billing_gated is True
    assert tm._cpu_seconds == pytest.approx(billed)


async def test_a_run_shorter_than_the_baseline_read_still_bills_its_total(fake_psutil, monkeypatch):
    """The closing sample waits for the opening's baseline, so its total is not taken for the baseline."""
    clock = [1000.0]
    monkeypatch.setattr(task_metrics, 'time', SimpleNamespace(time=lambda: clock[0], monotonic=lambda: clock[0]))
    sampler = _Odometer([10.0, 13.0])
    sampler.hold = asyncio.Event()
    tm, _ = _make_sampled(fake_psutil, sampler)
    tm.set_service_up(True)
    await asyncio.sleep(0)
    assert sampler.odo_calls == 1 and tm._odo_prev is None, 'the baseline is still being read'
    clock[0] += 3.0
    tm.close_billing()
    await asyncio.sleep(0)
    sampler.hold.set()
    await tm._closing_task
    assert tm._cpu_seconds == tm._duration_seconds == pytest.approx(3.0)


async def test_an_opening_read_that_fails_is_made_once_more(fake_psutil, monkeypatch):
    """One exec that broke must not leave the first interval of a run without its total; two in a row are not chased."""
    tm, _, sampler = await _opened(fake_psutil, monkeypatch, [None, 10.0])
    assert tm._odo_prev == 10.0 and sampler.odo_calls == 2
    tm, _, sampler = await _opened(fake_psutil, monkeypatch, [None, None, 10.0])
    assert tm._odo_prev is None and sampler.odo_calls == 2


async def test_a_baseline_of_an_earlier_opening_is_not_the_later_ones(fake_psutil, monkeypatch):
    """The gate went down and up while the first baseline read was out: its figure must not take the second's place."""
    tm, _, _ = await _opened(fake_psutil, monkeypatch, [10.0])
    first = tm._open_gen
    tm.set_service_up(False)
    tm.set_service_up(True)
    tm._baseline_task.cancel()
    assert tm._open_gen == first + 1 and tm._odo_prev is None, "the first opening's total is no baseline any more"
    tm._sampler.totals = [99.0, 20.0]
    await tm._take_baseline(first)
    assert tm._odo_prev is None
    await tm._take_baseline(first + 1)
    assert tm._odo_prev == 20.0


async def test_a_last_reading_that_hangs_ends_at_its_bound(fake_psutil, monkeypatch):
    """The stop and the down report never wait longer than CONST_METRICS_CLOSING_TIMEOUT for a runtime."""
    monkeypatch.setattr(task_metrics, 'CONST_METRICS_CLOSING_TIMEOUT', 0.05)
    tm, _, sampler = await _opened(fake_psutil, monkeypatch, [10.0])
    sampler.hold = asyncio.Event()

    await asyncio.wait_for(tm.sample_now(), timeout=5)

    assert tm._cpu_seconds == 0.0 and tm._billing_gated is False


async def test_a_final_sample_that_hangs_ends_at_the_same_bound(fake_psutil, monkeypatch):
    """The gate is still open at the engine's end and the runtime does not answer: the final report is not held up."""
    monkeypatch.setattr(task_metrics, 'CONST_METRICS_CLOSING_TIMEOUT', 0.05)
    tm, _, sampler = await _opened(fake_psutil, monkeypatch, [10.0])
    sampler.hold = asyncio.Event()

    await asyncio.wait_for(tm.stop_monitoring(), timeout=30)

    tm._report_to_billing_system.assert_called_once()


class _Held(_Odometer):
    """A pod's sampler: a total to hold to a CPU limit, and the metrics API's newest window, listed when ``listed`` is set."""

    cpu_limit = 4.0

    def __init__(self, totals, window=None):
        """Hand out ``totals`` in turn; ``sample`` reads ``window``."""
        super().__init__(totals)
        self.window, self.last_window = window, None
        self.listed = asyncio.Event()
        self.listed.set()
        self.looks = []

    async def sample(self):
        """The percent of the window, once it is listed."""
        self.looks.append(asyncio.current_task())
        await self.listed.wait()
        self.last_window = self.window
        return 0.0, 0, self.window[1]


class _HeldNoMemory(_Held):
    """The same, of a pod whose memory cannot be read: its window is listed, and there is no reading."""

    async def sample(self):
        """None, once the window is listed."""
        await super().sample()


@pytest.mark.parametrize('totals', [[None, None], [10.0, 11.0], [10.0, None]], ids=['none', 'altered', 'missed'])
async def test_a_last_window_bills_whatever_became_of_the_pods_memory(fake_psutil, monkeypatch, totals):
    """The metrics API measured 30 s of CPU and could not say the memory: the CPU is billed."""
    tm, clock, sampler = await _opened(fake_psutil, monkeypatch, totals, make=_HeldNoMemory)
    sampler.window = (1001.0, 1016.0, 30.0)
    clock[0] += 20.0
    tm.close_billing()
    await tm._closing_task
    assert tm._cpu_seconds == pytest.approx(30.0)


async def test_a_last_window_without_memory_bills_when_the_total_hangs(fake_psutil, monkeypatch):
    """The total's read is cut at the bound; the window was listed by then."""
    monkeypatch.setattr(task_metrics, 'CONST_METRICS_CLOSING_TIMEOUT', 0.05)
    tm, clock, sampler = await _opened(fake_psutil, monkeypatch, [None, None], make=_HeldNoMemory)
    sampler.window = (1001.0, 1016.0, 30.0)
    sampler.hold = asyncio.Event()
    clock[0] += 20.0
    tm.close_billing()
    await tm._closing_task
    assert (tm._cpu_seconds, tm._billing_gated) == (pytest.approx(30.0), True)


@pytest.mark.parametrize('cpu_limit', [None, 4.0], ids=['no-limit', 'limit'])
async def test_a_window_seen_before_bills_when_the_last_sample_hangs(fake_psutil, monkeypatch, cpu_limit):
    """The metrics API stops answering at the end: the window a stop's sample read bills, not only one listed since."""
    monkeypatch.setattr(task_metrics, 'CONST_METRICS_CLOSING_TIMEOUT', 0.05)
    tm, clock, sampler = await _opened(fake_psutil, monkeypatch, [None] * 5, make=_Held)
    sampler.cpu_limit = cpu_limit
    sampler.window = (1001.0, 1016.0, 30.0)
    clock[0] += 20.0
    await tm.sample_now()
    assert tm._cpu_seconds == 0.0
    sampler.listed.clear()
    tm.close_billing()
    await tm._closing_task
    assert (tm._cpu_seconds, tm._billing_gated) == (pytest.approx(30.0), True)


@pytest.mark.parametrize('total', [10.0, 11.0], ids=['flat', 'too-little'])
async def test_the_last_total_is_held_to_a_window_the_loop_has_not_seen(fake_psutil, monkeypatch, total):
    """A task that prints a smaller total just before its end pays what the metrics API measured by then."""
    tm, clock, sampler = await _opened(fake_psutil, monkeypatch, [10.0, total], make=_Held)
    sampler.window = (1001.0, 1016.0, 30.0)
    clock[0] += 20.0
    tm.close_billing()
    await tm._closing_task
    assert tm._cpu_seconds == pytest.approx(30.0)


@pytest.mark.parametrize(
    'end, cores, billed',
    [(1013.0, 4.0, 13.0), (1015.0, 4.0, 5.0), (1015.0, None, 0.0), (1030.0, 4.0, 0.0)],
    ids=['before-the-report', 'after-it', 'after-it-without-a-limit', 'long-after-it'],
)
async def test_a_last_window_bills_no_cpu_of_the_shutdown(fake_psutil, monkeypatch, end, cores, billed):
    """No total to read: of a window that ends after the down report at 1013, what the shutdown may have used is left out."""
    tm, clock, sampler = await _opened(fake_psutil, monkeypatch, [None, None], make=_Held)
    sampler.cpu_limit = cores
    sampler.window = (1000.0, end, 13.0)
    clock[0] += 13.0
    tm.close_billing()
    clock[0] += 20.0
    await tm._closing_task
    assert tm._cpu_seconds == pytest.approx(billed)


async def test_a_metrics_api_that_does_not_answer_does_not_cost_the_last_total(fake_psutil, monkeypatch):
    """The total waits a moment for the window measured outside, and bills without it; the look is not left running."""
    monkeypatch.setattr(task_metrics, 'CONST_METRICS_WINDOW_WAIT', 0.01)
    tm, clock, sampler = await _opened(fake_psutil, monkeypatch, [10.0, 13.0], make=_Held)
    sampler.listed.clear()
    clock[0] += 5.0
    tm.close_billing()
    await tm._closing_task
    assert tm._cpu_seconds == pytest.approx(3.0)
    assert len(sampler.looks) == 1
    await asyncio.wait(sampler.looks, timeout=30)
    assert sampler.looks[0].cancelled()


async def _waiting_for_the_window(fake_psutil, monkeypatch, totals, asked=False):
    """A last sample that has read its total and waits for the metrics API; no timer ends the wait. ``asked``: a request came and went before."""
    monkeypatch.setattr(task_metrics, 'CONST_METRICS_WINDOW_WAIT', 3600)
    monkeypatch.setattr(task_metrics, 'CONST_METRICS_CLOSING_TIMEOUT', 3600)
    tm, clock, sampler = await _opened(fake_psutil, monkeypatch, totals, make=_Held)
    # Ended as the gate opened: it says nothing of the time after
    sampler.window = (985.0, 1000.0, 0.0)
    sampler.listed.clear()
    if asked:
        tm.request_began('a')
        tm.request_ended('a')
    clock[0] += 5.0
    tm._billing_closes_at = clock[0]
    sample = asyncio.ensure_future(tm.sample_now())
    for _ in range(20):
        await asyncio.sleep(0)
    assert sampler.odo_calls == 2 and not sample.done()
    return tm, clock, sampler, sample


async def test_a_request_that_begins_while_the_window_is_awaited_is_the_next_samples(fake_psutil, monkeypatch):
    """Nothing was in flight up to the total: its CPU stays idle, and the request counts from the next sample on."""
    tm, _, sampler, sample = await _waiting_for_the_window(fake_psutil, monkeypatch, [10.0, 13.0])
    tm.request_began('a')
    sampler.listed.set()
    await sample
    assert (tm._busy_cpu_ms, tm._idle_cpu_ms) == (0.0, pytest.approx(3000.0))
    assert tm._in_flight_seen is True


async def test_a_total_that_was_read_bills_when_the_time_for_the_sample_runs_out(fake_psutil, monkeypatch):
    """Cut short while it waits for the window: the total counts, and as it was read after the down report, it is the last."""
    tm, clock, sampler, sample = await _waiting_for_the_window(fake_psutil, monkeypatch, [10.0, 13.0, 14.0])
    sample.cancel()
    with pytest.raises(asyncio.CancelledError):
        await sample
    assert (tm._cpu_seconds, tm._duration_seconds) == (pytest.approx(3.0), pytest.approx(5.0))
    assert tm._billing_gated is True
    sampler.listed.set()
    clock[0] += 1.0
    await tm.sample_now()
    assert (tm._cpu_seconds, tm._duration_seconds) == (pytest.approx(3.0), pytest.approx(5.0))


async def test_a_pipeline_up_again_during_the_wait_for_the_window_stays_billed(fake_psutil, monkeypatch):
    """The last sample is dropped after its total was read: the total counts, and the gate stays open."""
    tm, clock, sampler = await _opened(fake_psutil, monkeypatch, [10.0, 13.0, 15.0], make=_Held)
    sampler.listed.clear()
    monkeypatch.setattr(task_metrics, 'CONST_METRICS_WINDOW_WAIT', 3600)
    monkeypatch.setattr(task_metrics, 'CONST_METRICS_CLOSING_TIMEOUT', 3600)
    clock[0] += 5.0
    tm.close_billing()
    closing = tm._closing_task
    for _ in range(20):
        await asyncio.sleep(0)
    assert sampler.odo_calls == 2 and not closing.done()
    tm.set_service_up(True)
    await asyncio.wait({closing})
    assert (tm._cpu_seconds, tm._billing_gated) == (pytest.approx(3.0), False)
    clock[0] += 2.0
    await tm.sample_now()
    assert tm._cpu_seconds == pytest.approx(5.0)


async def test_a_pipeline_up_again_stays_billed_when_the_dropped_sample_fails(fake_psutil, monkeypatch):
    """The error of the dropped sample hides that it was dropped: the gate of the new run stays open all the same."""
    tm, clock, sampler = await _opened(fake_psutil, monkeypatch, [10.0, 13.0, 15.0], make=_Held)
    sampler.listed.clear()
    monkeypatch.setattr(task_metrics, 'CONST_METRICS_WINDOW_WAIT', 3600)
    monkeypatch.setattr(task_metrics, 'CONST_METRICS_CLOSING_TIMEOUT', 3600)
    clock[0] += 5.0
    tm.close_billing()
    closing = tm._closing_task
    for _ in range(20):
        await asyncio.sleep(0)
    assert sampler.odo_calls == 2 and not closing.done()
    monkeypatch.setattr(tm, '_bill_total', MagicMock(side_effect=RuntimeError('no rates')))
    tm.set_service_up(True)
    await asyncio.wait({closing})
    assert not closing.cancelled(), 'the error took the place of the cancel'
    assert tm._billing_gated is False


async def test_a_stops_sample_leaves_a_window_to_the_loop_that_bills_by_the_percent(fake_psutil, monkeypatch):
    """No total was ever read (no pods/exec): the window is billed once, by the loop's percent or by the closing sample."""
    tm, clock, sampler = await _opened(fake_psutil, monkeypatch, [None] * 5, make=_Held)
    sampler.window = (1000.0, 1015.0, 60.0)
    clock[0] += 22.0
    await tm.sample_now()  # before the stop signal
    assert tm._cpu_seconds == 0.0 and tm._last_sample_time is None
    # The loop's sample: 4 cores, the window's average, for the time since the opening
    tm._cpu_percent_raw = 400.0
    assert tm._take_container_cpu(None, clock[0], 8.0) is True
    tm._accumulate_sample(8.0)
    assert tm._cpu_seconds == pytest.approx(32.0)
    tm._last_sample_time = clock[0]
    clock[0] += 1.0
    tm.close_billing()
    await tm._closing_task
    assert tm._cpu_seconds == pytest.approx(60.0)


async def test_a_stops_sample_after_the_final_one_adds_nothing(fake_psutil, monkeypatch):
    """The engine ended with no down report: the final report settles the run, and nothing would report what comes later."""
    tm, clock, sampler = await _opened(fake_psutil, monkeypatch, [10.0, 14.0, 20.0])
    clock[0] += 4.0
    sampler.hold = asyncio.Event()
    ending = asyncio.ensure_future(tm.stop_monitoring())
    for _ in range(50):
        await asyncio.sleep(0)
    assert sampler.odo_calls == 2
    late = asyncio.ensure_future(tm.sample_now())  # waits for the lock the final sample holds
    await asyncio.sleep(0)
    clock[0] += 1.0
    sampler.hold.set()
    await asyncio.gather(ending, late)
    assert (tm._cpu_seconds, sampler.odo_calls, tm._billing_gated) == (pytest.approx(4.0), 2, False)


async def test_a_session_started_again_takes_a_stops_sample(fake_psutil, monkeypatch):
    """The final sample ends its own session's samples only."""
    tm, clock, _ = await _opened(fake_psutil, monkeypatch, [10.0, 14.0, 20.0])
    clock[0] += 4.0
    await tm.stop_monitoring()
    assert tm._cpu_seconds == pytest.approx(4.0)
    monkeypatch.setattr(tm, '_monitoring_loop', lambda: asyncio.sleep(0))
    tm.start_monitoring()
    clock[0] += 6.0
    await tm.sample_now()
    assert tm._cpu_seconds == pytest.approx(10.0)


async def test_a_window_a_stops_sample_saw_is_not_lost_to_the_next_one(fake_psutil, monkeypatch):
    """The metrics API keeps the newest window only: the closing sample still bills the one the stop's sample read."""
    tm, clock, sampler = await _opened(fake_psutil, monkeypatch, [None] * 5, make=_Held)
    sampler.window = (1000.0, 1015.0, 60.0)
    clock[0] += 22.0
    await tm.sample_now()
    assert tm._cpu_seconds == 0.0
    sampler.window = (1015.0, 1030.0, 0.0)
    clock[0] += 10.0
    tm.close_billing()
    await tm._closing_task
    assert tm._cpu_seconds == pytest.approx(60.0)


async def test_a_closing_sample_dropped_for_a_pipeline_up_again_leaves_the_window_to_the_next(fake_psutil, monkeypatch):
    """No total was ever read, and the window was listed when the pipeline came back: the next closing sample bills it."""
    tm, clock, sampler = await _opened(fake_psutil, monkeypatch, [None] * 5, make=_Held)
    sampler.window = (1000.0, 1015.0, 60.0)
    sampler.hold = asyncio.Event()
    clock[0] += 22.0
    tm.close_billing()
    closing = tm._closing_task
    for _ in range(20):
        await asyncio.sleep(0)
    assert sampler.looks[-1].done() and not closing.done()
    tm.set_service_up(True)
    await asyncio.wait({closing})
    assert (tm._cpu_seconds, tm._billing_gated) == (0.0, False)
    sampler.hold.set()
    clock[0] += 1.0
    tm.close_billing()
    await tm._closing_task
    assert tm._cpu_seconds == pytest.approx(60.0)


async def test_one_reading_after_the_down_report_closes_the_bill(fake_psutil, monkeypatch):
    """Stops' samples are queued ahead of the closing one: the first read after the report is the last that bills."""
    tm, clock, sampler = await _opened(fake_psutil, monkeypatch, [10.0, 13.0, 14.0, 18.0])
    clock[0] += 3.0
    sampler.hold = asyncio.Event()
    samples = [asyncio.ensure_future(tm.sample_now()) for _ in range(2)]
    for _ in range(20):
        await asyncio.sleep(0)
    assert sampler.odo_calls == 2, 'the first is reading, the second waits for it'
    tm.close_billing()
    clock[0] += 1.0
    sampler.hold.set()
    await asyncio.gather(tm._closing_task, *samples)
    assert sampler.odo_calls == 3
    assert (tm._cpu_seconds, tm._duration_seconds) == (pytest.approx(4.0), pytest.approx(3.0))
    assert tm._billing_gated is True


async def test_a_stops_sample_does_not_wait_for_the_metrics_api(fake_psutil, monkeypatch):
    """Before a signal the total bills at once: a wait would put off the signal and the reading at the end."""
    tm, clock, sampler = await _opened(fake_psutil, monkeypatch, [10.0, 13.0], make=_Held)
    clock[0] += 5.0
    await tm.sample_now()
    assert tm._cpu_seconds == pytest.approx(3.0) and sampler.looks == []


@pytest.mark.parametrize('cpu_limit', [None, 4.0])
async def test_an_idle_containers_total_read_again_is_a_reading(fake_psutil, monkeypatch, cpu_limit):
    """0.03 + (0.29 - 0.03) is more than 0.29: the same total must not look lower than the last, and bill by the percent."""
    steps = [(2, 100.0, 0.29), (2, 100.0, 0.29)]
    tm = await _run_loop(fake_psutil, monkeypatch, 0.03, steps, cpu_limit=cpu_limit)
    assert tm._cpu_seconds == pytest.approx(0.26)


@pytest.mark.parametrize('total', [9.0, None], ids=['lower-than-the-last', 'none'])
async def test_a_last_sample_that_bills_nothing_leaves_the_busy_flag(fake_psutil, monkeypatch, total):
    """Neither a total nor anything new outside: that a request was in flight stays for the reading that bills it."""
    tm, clock, sampler = await _opened(fake_psutil, monkeypatch, [10.0, total], make=_Held)
    sampler.window = (985.0, 1000.0, 0.0)
    tm.request_began('a')
    tm.request_ended('a')
    clock[0] += 5.0
    await tm.sample_now()
    assert sampler.odo_calls == 2 and tm._cpu_seconds == 0.0
    assert tm._in_flight_seen is True


@pytest.mark.parametrize('closes_at, billed_s', [(1013.0, 7.0), (1015.0, 13.0)], ids=['ends-after-it', 'ends-with-it'])
async def test_the_loops_percent_bills_no_window_with_the_shutdown_in_it(fake_psutil, monkeypatch, closes_at, billed_s):
    """The loop's reading came as the pipeline reported down: of a window that ends after it, what is surely the run's."""
    tm, clock, sampler = await _opened(fake_psutil, monkeypatch, [None, None], make=_Held)
    sampler.last_window = (1000.0, 1015.0, 15.0)
    tm._cpu_percent_raw = 100.0
    tm._billing_closes_at = closes_at
    tm._note_window()
    outside = tm._ends_outside_run((100.0, 0, 1015.0))
    assert outside is (closes_at < 1015.0)
    assert tm._take_container_cpu(None, 1016.0, None if outside else 13.0) is True
    assert tm._sample_cpu_ms == pytest.approx(billed_s * 1000.0)


async def test_the_loop_bills_no_percent_that_ends_after_the_down_report(fake_psutil, monkeypatch):
    """The metrics API said when the average ended and not when it began: nothing says how much of it is the shutdown's."""
    clock = [1000.0]
    monkeypatch.setattr(task_metrics, 'time', SimpleNamespace(time=lambda: clock[0], monotonic=lambda: clock[0]))

    class Down(_Script):
        """The pipeline reports down at 1010, while the loop's reading is out."""

        async def sample(self):
            """As the script, with the average's end and no window."""
            reading = await super().sample()
            if reading is None:
                return None
            tm._billing_closes_at = 1010.0
            return (*reading, self.clock[0])

    sampler = Down(clock, None, [(15, 100.0, None)])
    sampler.min_interval = 0.001
    tm, _ = _make_sampled(fake_psutil, sampler, sample_interval=0.001)
    tm.set_service_up(True)
    await tm._baseline_task
    tm.start_monitoring()
    await asyncio.wait_for(sampler.done.wait(), timeout=30)
    assert tm._cpu_seconds == 0.0
    await tm.stop_monitoring()


@pytest.mark.parametrize(
    'total, window, billed',
    [
        # What four cores could do in the 5 s up to the read, and nothing for the second of the wait
        (1e6, (985.0, 1000.0, 0.0), 20.0),
        # The window ends a second after the read, and was busy in it: that second is no allowance of the total
        (1e6, (1000.0, 1006.0, 24.0), 20.0),
        # Four cores up to the read and idle in the wait: the window's idle second is not taken from the 5 s
        (30.0, (1000.0, 1006.0, 20.0), 20.0),
    ],
    ids=['made-up', 'made-up-with-a-later-window', 'honest'],
)
async def test_the_wait_for_the_window_is_no_time_of_the_total(fake_psutil, monkeypatch, total, window, billed):
    """The last total is held to what the container could use until it was read, however long the window takes to come."""
    tm, clock, sampler, sample = await _waiting_for_the_window(fake_psutil, monkeypatch, [10.0, total])
    sampler.window = window
    clock[0] += 1.0
    sampler.listed.set()
    await sample
    assert tm._cpu_seconds == pytest.approx(billed)


@pytest.mark.parametrize(
    'measured, after',
    [(2000.0, 2000.0), (2000.0, 3200.0), (None, None)],
    ids=['idle-after', 'busy-after', 'by-the-time'],
)
async def test_the_time_after_the_last_total_weighs_for_no_caller(fake_psutil, monkeypatch, measured, after):
    """Two callers in flight up to the last total, one answered in the wait after it: they pay the same for the tail.

    The other stays in flight through the wait, the loop's samples after the
    gate closed, and the engine's end, none of which measured any CPU. What
    its request uses in that time, at the pace it had before, moves nothing
    of the tail onto it.
    """
    tm, clock, sampler = await _opened(fake_psutil, monkeypatch, [10.0, 14.0], make=_Held)
    tm.debit_remainder = False
    tm._attribute = lambda trace_id: _owned_by({1: 'a', 2: 'b'}[trace_id])
    sampler.window = (985.0, 1000.0, 0.0)
    sampler.listed.clear()
    monkeypatch.setattr(task_metrics, 'CONST_METRICS_WINDOW_WAIT', 3600)
    monkeypatch.setattr(task_metrics, 'CONST_METRICS_CLOSING_TIMEOUT', 3600)
    for key in ('a', 'b'):
        tm.open_binding(key, _owned_by(key))
        tm.request_began(key)
    clock[0] += 5.0
    if measured is not None:
        both = {'t1': (measured, 0.0, 0.0, False), 't2': (measured, 0.0, 0.0, False)}
        tm.merge_subprocess_metrics(_snapshot(0.0, 0.0, **both))
    tm._billing_closes_at = clock[0]
    sample = asyncio.ensure_future(tm.sample_now())
    for _ in range(20):
        await asyncio.sleep(0)
    assert sampler.odo_calls == 2 and not sample.done()
    tm.request_ended('a')
    clock[0] += 1.0
    if after is not None:
        in_the_wait = min(after, measured + 400.0)
        tm.merge_subprocess_metrics(
            _snapshot(0.0, 0.0, t1=(measured, 0.0, 0.0, False), t2=(in_the_wait, 0.0, 0.0, False))
        )
    sampler.listed.set()
    await sample
    clock[0] += 2.0
    tm._accumulate_sample(2.0)  # the loop's, with the gate closed
    tm._last_sample_time = 1005.0
    if after is not None:
        later = {'t1': (measured, 0.0, 0.0, False), 't2': (after, 0.0, 0.0, False)}
        tm.merge_subprocess_metrics(_snapshot(0.0, 0.0, **later))
    await tm._final_sample()
    tm._bill_cpu()
    assert {key: record.charged_ms for key, record in tm._in_flight.items()} == {
        'a': pytest.approx(2000.0),
        'b': pytest.approx(2000.0),
    }


@pytest.mark.parametrize('flat', [False, True], ids=['total-ahead', 'windows-ahead'])
async def test_a_pipeline_up_again_owes_nothing_for_its_last_run(fake_psutil, monkeypatch, flat):
    """The last run's total and its windows did not agree: the next run is billed all that its own windows say."""
    tm, clock, sampler = await _opened(fake_psutil, monkeypatch, [10.0, 10.0 if flat else 20.0, 30.0, None], make=_Held)
    sampler.window = (1000.0, 1005.0, 10.0) if flat else (985.0, 1000.0, 0.0)
    clock[0] += 5.0
    tm.close_billing()
    await tm._closing_task
    assert tm._cpu_seconds == pytest.approx(10.0)

    clock[0] += 1.0
    tm.set_service_up(True)
    await tm._baseline_task
    sampler.window = (1006.0, 1021.0, 5.0)
    clock[0] += 16.0
    await tm.sample_now()
    assert tm._cpu_seconds == pytest.approx(15.0)


async def test_a_pipeline_up_again_starts_new_weights(fake_psutil, monkeypatch):
    """What a caller measured before the pipeline went down was split then: it weighs nothing once it is up again."""
    tm, clock, _ = await _opened(fake_psutil, monkeypatch, [10.0, 14.0, 20.0, 21.0])
    tm.debit_remainder = False
    tm._attribute = lambda trace_id: _owned_by({1: 'a', 2: 'b'}[trace_id])
    for key in ('a', 'b'):
        tm.request_began(key)
    clock[0] += 5.0
    tm.merge_subprocess_metrics(_snapshot(0.0, 0.0, t1=(4000.0, 0.0, 0.0, False), t2=(0.0, 0.0, 0.0, False)))
    tm.close_billing()
    await tm._closing_task
    tm._bill_cpu()
    assert (tm._in_flight['a'].charged_ms, tm._in_flight['b'].charged_ms) == (pytest.approx(4000.0), 0.0)

    tm.set_service_up(True)
    await tm._baseline_task
    clock[0] += 1.0
    tm.merge_subprocess_metrics(_snapshot(0.0, 0.0, t1=(4000.0, 0.0, 0.0, False), t2=(1000.0, 0.0, 0.0, False)))
    await tm.sample_now()
    tm._bill_cpu()
    assert (tm._in_flight['a'].charged_ms, tm._in_flight['b'].charged_ms) == (
        pytest.approx(4000.0),
        pytest.approx(1000.0),
    )


@pytest.mark.parametrize('reported', [True, False], ids=['reported', 'not-reported'])
async def test_a_pipeline_up_again_leaves_its_last_run_to_the_callers_of_that_run(fake_psutil, monkeypatch, reported):
    """B's request ran before the pipeline went down and ended after; C's runs once it is up again: each pays its own run."""
    tm, clock, _ = await _opened(fake_psutil, monkeypatch, [10.0, 14.0, 20.0, 20.5])
    tm.debit_remainder = False
    tm.open_binding('b', _owned_by('b'))
    tm.request_began('b')
    clock[0] += 5.0
    tm.close_billing()
    await tm._closing_task
    clock[0] += 1.0
    tm.request_ended('b')
    if reported:
        tm._bill_cpu()

    tm.set_service_up(True)
    await tm._baseline_task
    tm.open_binding('c', _owned_by('c'))
    tm.request_began('c')
    clock[0] += 1.0
    await tm.sample_now()
    tm._bill_cpu()
    assert [tm._in_flight[key].charged_ms for key in 'bc'] == [pytest.approx(4000.0), pytest.approx(500.0)]


async def test_a_split_that_fails_as_the_pipeline_comes_up_again_is_left_to_the_next_report(fake_psutil, monkeypatch):
    """The gate opens all the same, and the CPU of the last run is still there to split."""
    tm, clock, _ = await _opened(fake_psutil, monkeypatch, [10.0, 14.0, 20.0])
    tm.debit_remainder = False
    tm.open_binding('b', _owned_by('b'))
    tm.request_began('b')
    clock[0] += 5.0
    tm.close_billing()
    await tm._closing_task
    errors = []
    monkeypatch.setattr(task_metrics, 'error', errors.append)
    with monkeypatch.context() as broken:
        broken.setattr(tm, '_bill_cpu', MagicMock(side_effect=RuntimeError('no rates')))
        tm.set_service_up(True)
    await tm._baseline_task
    assert len(errors) == 1 and 'no rates' in errors[0]
    assert not tm._billing_gated
    tm._bill_cpu()
    assert tm._in_flight['b'].charged_ms == pytest.approx(4000.0)


async def test_a_last_sample_out_of_time_after_its_total_keeps_the_weights(fake_psutil, monkeypatch):
    """The total is billed though the window never came: A and B, who measured the same up to it, pay the same."""
    tm, clock, sampler = await _opened(fake_psutil, monkeypatch, [10.0, 14.0], make=_Held)
    tm.debit_remainder = False
    tm._attribute = lambda trace_id: _owned_by({1: 'a', 2: 'b'}[trace_id])
    sampler.listed.clear()
    monkeypatch.setattr(task_metrics, 'CONST_METRICS_WINDOW_WAIT', 3600)
    tm.request_began('a')
    tm.request_began('b')
    clock[0] += 5.0
    tm.merge_subprocess_metrics(_snapshot(0.0, 0.0, t1=(2000.0, 0.0, 0.0, False), t2=(2000.0, 0.0, 0.0, False)))

    async def out_of_time():
        """``sample_now`` when its time runs out in the wait for the window."""
        sample = asyncio.ensure_future(tm._sample_now())
        for _ in range(20):
            await asyncio.sleep(0)
        assert sampler.odo_calls == 2 and not sample.done()
        tm.request_ended('a')
        clock[0] += 1.0
        tm.merge_subprocess_metrics(_snapshot(0.0, 0.0, t1=(2000.0, 0.0, 0.0, False), t2=(2400.0, 0.0, 0.0, False)))
        sample.cancel()
        with pytest.raises(asyncio.CancelledError):
            await sample

    tm.sample_now = out_of_time
    tm.close_billing()
    await tm._closing_task
    clock[0] += 2.0
    tm._bill_cpu()
    assert [tm._in_flight[key].charged_ms for key in 'ab'] == [pytest.approx(2000.0), pytest.approx(2000.0)]


async def test_a_last_sample_that_fails_leaves_the_split_to_the_one_before(fake_psutil, monkeypatch):
    """Nothing measured at the end: A's time after the sample before it takes nothing of what A and C share, nor does B's."""
    tm, clock, _ = await _opened(fake_psutil, monkeypatch, [10.0, 12.0, None])
    tm.debit_remainder = False
    tm._attribute = lambda trace_id: _owned_by({1: 'a', 2: 'b', 3: 'c'}[trace_id])
    tm.request_began('a')
    tm.request_began('c')
    clock[0] += 2.0
    await tm.sample_now()
    tm.request_ended('c')
    tm.request_began('b')
    clock[0] += 3.0
    used = {'t1': (2500.0, 0.0, 0.0, False), 't2': (1500.0, 0.0, 0.0, False), 't3': (1000.0, 0.0, 0.0, False)}
    tm.merge_subprocess_metrics(_snapshot(0.0, 0.0, **used))
    tm.close_billing()
    await tm._closing_task
    assert tm._billing_gated
    tm._bill_cpu()
    assert [tm._in_flight[key].charged_ms for key in 'abc'] == [pytest.approx(1000.0), 0.0, pytest.approx(1000.0)]


@pytest.mark.parametrize('total', [20.0, 1e6], ids=['the-same', 'altered'])
async def test_a_total_that_arrives_late_moves_nothing(fake_psutil, monkeypatch, total):
    """The loop's read began before a stop's, which counted first: it is no reading, whatever it says."""
    tm, clock, _ = await _opened(fake_psutil, monkeypatch, [10.0], make=_Held)
    clock[0] += 5.0
    assert tm._add_total(20.0, 1004.0, 1005.0) is True
    tm._unused_new_s = 1.0
    assert tm._add_total(total, 1003.0, 1005.0) is False
    assert (tm._odo_prev, tm._odo_at, tm._unused_new_s) == (20.0, 1004.0, 1.0)


async def test_a_clock_set_back_loses_none_of_a_trusted_total(fake_psutil, monkeypatch):
    """A total with no CPU limit to hold it to counts by its value alone, whatever the clock says."""
    tm, clock, _ = await _opened(fake_psutil, monkeypatch, [10.0, 14.0, 17.0])
    clock[0] += 20.0
    await tm.sample_now()
    clock[0] -= 10.0
    await tm.sample_now()
    assert tm._cpu_seconds == pytest.approx(7.0)


@pytest.mark.parametrize('listed', [True, False], ids=['listed', 'failed'])
async def test_a_last_sample_cut_short_bills_the_window_it_has(fake_psutil, monkeypatch, listed):
    """The total does not come in time, the metrics API answered: its window is billed, and its time is not billed again."""
    tm, clock, sampler = await _opened(fake_psutil, monkeypatch, [10.0], make=_Held)
    sampler.window = (1000.0, 1004.0, 3.0) if listed else None
    sampler.hold = asyncio.Event()
    tm.request_began('a')
    tm.request_ended('a')
    clock[0] += 5.0
    tm._billing_closes_at = clock[0]
    sample = asyncio.ensure_future(tm.sample_now())
    for _ in range(20):
        await asyncio.sleep(0)
    assert sampler.odo_calls == 2 and sampler.looks[0].done() and not sample.done()
    sample.cancel()
    with pytest.raises(asyncio.CancelledError):
        await sample
    assert (tm._busy_cpu_ms, tm._idle_cpu_ms) == (3000.0 if listed else 0.0, 0.0)
    assert tm._last_sample_time == (1005.0 if listed else None)
    assert tm._in_flight_seen is not listed


async def test_a_last_sample_cut_short_without_a_total_leaves_the_busy_flag(fake_psutil, monkeypatch):
    """Cancelled while it waits for the metrics API: the flag it took goes back for the final sample."""
    tm, clock, sampler = await _opened(fake_psutil, monkeypatch, [10.0, None], make=_Held)
    sampler.listed.clear()
    tm.request_began('a')
    tm.request_ended('a')
    clock[0] += 5.0
    sample = asyncio.ensure_future(tm.sample_now())
    for _ in range(20):
        await asyncio.sleep(0)
    assert sampler.odo_calls == 2 and not sample.done()
    sample.cancel()
    with pytest.raises(asyncio.CancelledError):
        await sample
    assert tm._in_flight_seen is True


@pytest.mark.parametrize(
    'total, cut', [(15.0, False), (15.0, True), (None, False)], ids=['by-the-total', 'cut-short', 'by-a-window']
)
async def test_a_last_sample_that_bills_takes_the_busy_flag_with_it(fake_psutil, monkeypatch, total, cut):
    """The request before it is billed with this sample; the next one, with nothing in flight, is idle."""
    tm, clock, sampler, sample = await _waiting_for_the_window(fake_psutil, monkeypatch, [10.0, total], asked=True)
    sampler.window = (1000.0, 1005.0, 5.0)
    if cut:
        sample.cancel()
        with pytest.raises(asyncio.CancelledError):
            await sample
    else:
        sampler.listed.set()
        await sample
    assert (tm._busy_cpu_ms, tm._idle_cpu_ms) == (pytest.approx(5000.0), 0.0)
    assert tm._in_flight_seen is False


@pytest.mark.parametrize('when', ['before', 'during'])
async def test_a_last_percent_is_busy_for_a_request_up_to_its_arrival(fake_psutil, monkeypatch, when):
    """No total, and a percent that stands for the time up to its own arrival (docker): so does the busy flag."""
    tm, clock, sampler = await _opened(fake_psutil, monkeypatch, [10.0])

    def ask():
        """A request that came and went."""
        tm.request_began('a')
        tm.request_ended('a')

    async def percent():
        """One core; the request comes while it is read."""
        if when == 'during':
            ask()
        return 100.0, 0

    sampler.sample = percent
    clock[0] += 3.0
    if when == 'before':
        ask()
    await tm.sample_now()
    assert (tm._busy_cpu_ms, tm._idle_cpu_ms) == (pytest.approx(3000.0), 0.0)
    assert tm._in_flight_seen is False


@pytest.mark.parametrize('total', [9.0, None], ids=['lower-than-the-last', 'none'])
async def test_a_request_during_the_wait_does_not_make_a_past_window_busy(fake_psutil, monkeypatch, total):
    """No total to bill by: the window billed instead ended before the request came, which counts from the next sample."""
    tm, clock, sampler, sample = await _waiting_for_the_window(fake_psutil, monkeypatch, [10.0, total])
    sampler.window = (1000.0, 1005.0, 5.0)
    tm.request_began('a')
    tm.request_ended('a')
    sampler.listed.set()
    await sample
    assert (tm._busy_cpu_ms, tm._idle_cpu_ms) == (0.0, pytest.approx(5000.0))
    assert tm._in_flight_seen is True


async def test_a_missed_total_with_nothing_new_outside_is_no_reading(fake_psutil, monkeypatch):
    """A window that says no more than what was billed: the time, and whether it was busy, wait for the next reading."""
    tm, clock, _ = await _opened(fake_psutil, monkeypatch, [10.0])
    clock[0] += 5.0
    assert tm._take_container_cpu(15.0, 1005.0, None) is True
    tm._sampler.last_window = (990.0, 1000.0)
    tm._cpu_percent_raw = 100.0
    assert tm._take_container_cpu(None, 1010.0, 5.0) is False
    assert tm._sample_cpu_ms == 0.0


async def test_a_total_read_for_an_earlier_opening_is_no_reading(fake_psutil, monkeypatch):
    """The loop's read began before the gate opened (again) and was applied after: the opening's baseline stands."""
    tm, clock, _ = await _opened(fake_psutil, monkeypatch, [20.0])
    assert tm._take_container_cpu(25.0, 999.0, None) is False
    assert tm._odo_prev == 20.0
    clock[0] += 2.0
    assert tm._take_container_cpu(27.0, 1002.0, None) is True
    assert tm._sample_cpu_ms == pytest.approx(7000.0)


async def test_a_total_older_than_a_billed_sample_is_no_baseline(fake_psutil, monkeypatch):
    """The loop's read began, a stop's sample billed by the percent, and then the read arrived: that time is billed."""
    tm, clock, _ = await _opened(fake_psutil, monkeypatch, [None])
    clock[0] += 5.0
    tm._last_sample_time = 1004.0
    assert tm._take_container_cpu(20.0, 1003.0, None) is False
    assert tm._odo_prev is None
    tm._take_container_cpu(21.0, 1004.5, None)
    assert tm._odo_prev == 21.0


async def test_what_is_over_the_cap_is_paced_not_lost(fake_psutil, monkeypatch):
    """More than the CPU limit allows since the last reading waits for the next ones."""
    tm = await _run_loop(fake_psutil, monkeypatch, 0.0, [(1, 100.0, 10.0), (1, 100.0, 10.0)], cpu_limit=4.0)
    assert tm._cpu_seconds == pytest.approx(8.0)


def test_a_sampler_without_a_total_never_uses_one(fake_psutil):
    """A runtime that cannot read its container's CPU total (``_Sampler``) is billed by its rate."""
    tm, _ = _make_sampled(fake_psutil, _Sampler([]))
    assert tm._has_odometer() is False


async def test_the_last_reading_waits_for_nothing_when_the_gate_is_closed(fake_psutil, monkeypatch):
    """Before the pipeline is up (or after it went down) a stop's reading is a no-op: startup and shutdown are not billed."""
    clock = [1000.0]
    monkeypatch.setattr(task_metrics, 'time', SimpleNamespace(time=lambda: clock[0], monotonic=lambda: clock[0]))
    sampler = _Odometer([5.0])
    tm, _ = _make_sampled(fake_psutil, sampler)

    await tm.sample_now()

    assert sampler.odo_calls == 0 and tm._cpu_seconds == 0.0


async def test_a_spawned_tree_is_read_once_more_when_the_pipeline_goes_down(fake_psutil, monkeypatch):
    """A spawn task: the process is alive at the engine's own down report, so the tail since the last sample is billed."""
    clock = [1000.0]
    monkeypatch.setattr(task_metrics, 'time', SimpleNamespace(time=lambda: clock[0], monotonic=lambda: clock[0]))
    tm, _ = _make_metrics(fake_psutil, sample_interval=1.0)
    tm._report_to_billing_system = MagicMock(side_effect=lambda: asyncio.sleep(0))
    tm._audit_task_usage = MagicMock(side_effect=lambda: asyncio.sleep(0))
    process = fake_psutil.Process.return_value
    process.cpu_percent.return_value = 0.0
    process.memory_info.return_value = SimpleNamespace(rss=64 * 1024 * 1024)
    process.children.return_value = []
    # The loop's last reading (the baseline), the tail, and what the shutdown uses after
    _root_cpu(process, (10.0, 0.0), (13.0, 0.0), (14.0, 0.0))
    assert tm._sample_cpu_memory() is True
    tm._last_sample_time = clock[0]
    tm.set_service_up(True)

    clock[0] += 3.0
    tm.close_billing()
    await tm._closing_task
    assert tm._billing_gated is True
    assert tm._cpu_seconds == pytest.approx(3.0)

    clock[0] += 1.0
    await tm._final_sample()
    assert tm._cpu_seconds == pytest.approx(3.0), "the shutdown's CPU after the report is not billed"


@pytest.mark.parametrize('after', [2000.0, 3200.0], ids=['idle-after', 'busy-after'])
async def test_a_spawned_shared_engines_tail_is_split_as_of_the_down_report(fake_psutil, monkeypatch, after):
    """A and B measured the same up to the report: B's request, open until the engine's end, pays no less and no more."""
    clock = [1000.0]
    monkeypatch.setattr(task_metrics, 'time', SimpleNamespace(time=lambda: clock[0], monotonic=lambda: clock[0]))
    tm, _ = _make_metrics(fake_psutil, sample_interval=1.0)
    tm.debit_remainder = False
    tm._attribute = lambda trace_id: _owned_by({1: 'a', 2: 'b'}[trace_id])
    process = fake_psutil.Process.return_value
    process.cpu_percent.return_value = 0.0
    process.memory_info.return_value = SimpleNamespace(rss=64 * 1024 * 1024)
    process.children.return_value = []
    _root_cpu(process, (10.0, 0.0), (14.0, 0.0), (14.5, 0.0))
    assert tm._sample_cpu_memory() is True
    tm._last_sample_time = clock[0]
    tm.set_service_up(True)
    tm.request_began('a')
    tm.request_began('b')

    clock[0] += 5.0
    tm.merge_subprocess_metrics(_snapshot(0.0, 0.0, t1=(2000.0, 0.0, 0.0, False), t2=(2000.0, 0.0, 0.0, False)))
    tm.close_billing()
    await tm._closing_task
    tm.request_ended('a')
    clock[0] += 3.0
    tm.merge_subprocess_metrics(_snapshot(0.0, 0.0, t1=(2000.0, 0.0, 0.0, False), t2=(after, 0.0, 0.0, False)))
    # The process still runs: its output closes before it exits
    await tm._final_sample()
    tm._bill_cpu()
    assert [tm._in_flight[key].charged_ms for key in 'ab'] == [pytest.approx(2000.0), pytest.approx(2000.0)]


def test_a_process_tree_read_before_one_already_applied_is_dropped(fake_psutil):
    """A stop's sample and the loop's read race: the older read, applied last, must not roll the totals back."""
    tm, _ = _make_metrics(fake_psutil)
    newer = task_metrics.ProcessTreeReading(0.0, 1.0, 14.0, 1000.0, [], seq=6)
    older = task_metrics.ProcessTreeReading(0.0, 1.0, 12.0, 999.0, [], seq=5)
    tm._root_cpu_s = 10.0
    assert tm._apply_process_tree(newer) is True
    assert tm._sample_cpu_ms == pytest.approx(4000.0)
    assert tm._apply_process_tree(older) is True
    assert tm._root_cpu_s == 14.0 and tm._sample_cpu_ms == pytest.approx(4000.0)


async def test_a_busy_flag_the_loop_took_for_a_read_still_out_is_a_stops_too(fake_psutil, monkeypatch):
    """The loop took the request-in-flight flag for the tree it is reading; the stop's sample of the same CPU is busy as well."""
    clock = [1000.0]
    monkeypatch.setattr(task_metrics, 'time', SimpleNamespace(time=lambda: clock[0], monotonic=lambda: clock[0]))
    tm, _ = _make_metrics(fake_psutil, sample_interval=1.0)
    process = fake_psutil.Process.return_value
    process.cpu_percent.return_value = 0.0
    process.memory_info.return_value = SimpleNamespace(rss=64 * 1024 * 1024)
    process.children.return_value = []
    _root_cpu(process, (10.0, 0.0), (13.0, 0.0))
    assert tm._sample_cpu_memory() is True
    tm._last_sample_time = clock[0]
    tm.set_service_up(True)
    tm._busy_taken_by_loop = True  # the loop's read is out, and it took the flag

    clock[0] += 3.0
    await tm.sample_now()

    assert tm._busy_cpu_ms == pytest.approx(3000.0) and tm._idle_cpu_ms == 0.0
