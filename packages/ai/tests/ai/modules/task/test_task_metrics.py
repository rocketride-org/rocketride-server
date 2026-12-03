"""
Unit tests for ai.modules.task.task_metrics.TaskMetrics.

TaskMetrics samples CPU / memory / GPU usage of a process tree at a regular
interval and aggregates the data into a Pydantic TASK_STATUS object plus
internal billing accumulators. The class is mostly pure arithmetic on top
of psutil and (optional) pynvml; tests mock those two external surfaces.

Test strategy:

- ``psutil`` is replaced with a ``MagicMock`` for the whole module via
  monkeypatch. Construction is then safe and ``Process(pid)`` returns a
  controllable mock with ``.cpu_percent`` / ``.memory_info`` / ``.children``
  attributes set per test.
- ``pynvml`` is registered in ``sys.modules`` so the ``import pynvml`` inside
  ``_detect_gpu`` and ``_sample_gpu`` resolves to a fake.
- ``TASK_STATUS`` is faked with a ``SimpleNamespace`` carrying nested
  ``metrics`` and ``tokens`` namespaces — the only attributes TaskMetrics
  actually reads or writes.
- The background ``asyncio`` monitor loop is exercised via
  ``start_monitoring`` / ``stop_monitoring`` in a single asyncio test so
  background-task teardown is deterministic.
"""

from __future__ import annotations

import asyncio
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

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


@pytest.fixture
def no_gpu(monkeypatch):
    """
    Make ``import pynvml`` raise ImportError so GPU detection falls into the
    no-GPU branch — the simplest setup for tests that do not care about GPU.

    Args:
        monkeypatch: pytest's monkeypatch fixture.
    """
    monkeypatch.setitem(sys.modules, 'pynvml', None)  # importing None raises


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
# __init__ — happy path and GPU detection branches
# ---------------------------------------------------------------------------


def test_init_defaults_use_sample_interval_constant(fake_psutil, no_gpu):
    """When ``sample_interval=None``, the constant default is used."""
    status = make_status()
    tm = task_metrics.TaskMetrics(pid=1, task_status=status, sample_interval=None)
    assert tm.sample_interval == task_metrics.CONST_METRICS_SAMPLE_INTERVAL


def test_init_no_pynvml_disables_gpu_billing(fake_psutil, no_gpu):
    """ImportError on pynvml is caught and GPU tracking is disabled cleanly."""
    tm, _ = _make_metrics(fake_psutil)
    assert tm._gpu_available is False
    assert tm._pynvml_available is False
    assert tm._gpu_count == 0


def test_init_gpu_available_records_count_and_baseline(monkeypatch, fake_psutil):
    """When pynvml reports GPUs, the count and per-GPU baseline are captured."""
    pynvml = MagicMock()
    pynvml.nvmlDeviceGetCount.return_value = 2
    pynvml.nvmlSystemGetDriverVersion.return_value = '535.171.04'

    handle_0, handle_1 = MagicMock(name='h0'), MagicMock(name='h1')
    pynvml.nvmlDeviceGetHandleByIndex.side_effect = [handle_0, handle_1]

    # Two GPUs with different baseline usage.
    pynvml.nvmlDeviceGetMemoryInfo.side_effect = [
        SimpleNamespace(used=1024 * 1024 * 200),  # 200 MB
        SimpleNamespace(used=1024 * 1024 * 400),  # 400 MB
    ]
    monkeypatch.setitem(sys.modules, 'pynvml', pynvml)

    tm, _ = _make_metrics(fake_psutil)
    assert tm._gpu_count == 2
    assert tm._gpu_available is True
    assert tm._pynvml_available is True
    assert tm._gpu_baseline_memory_mb == [200.0, 400.0]


def test_init_gpu_nvml_init_failure_disables_gpu(monkeypatch, fake_psutil):
    """If pynvml.nvmlInit() raises, GPU tracking is disabled (no crash)."""
    pynvml = MagicMock()
    pynvml.nvmlInit.side_effect = RuntimeError('NVML init failed')
    monkeypatch.setitem(sys.modules, 'pynvml', pynvml)

    tm, _ = _make_metrics(fake_psutil)
    assert tm._gpu_available is False
    assert tm._gpu_count == 0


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


def test_sample_cpu_memory_counts_children_on_the_dashboard_only(monkeypatch, fake_psutil, no_gpu):
    """A child's CPU since the last sample reaches the dashboard; billing's raw figure stays the main process."""
    proc = MagicMock(name='proc')
    proc.cpu_percent.return_value = 80.0
    proc.memory_info.return_value = SimpleNamespace(rss=100 * 1024 * 1024)  # 100 MB
    child_a = _child(11, [(1.0, 0.0), (1.5, 0.1)], rss_mb=50)  # +0.6 s between samples
    child_b = _child(12, [(2.0, 0.0), (2.2, 0.0)], rss_mb=10)  # +0.2 s between samples
    proc.children.return_value = [child_a, child_b]
    fake_psutil.Process.return_value = proc

    tm, status = _make_metrics(fake_psutil)
    _clock(monkeypatch, 100.0, 102.0)  # after construction, which reads the clock too

    # First sample: the children's totals are the baseline, nothing new yet
    tm._sample_cpu_memory()
    assert status.metrics.cpu_percent == pytest.approx(20.0)  # 80 / 4 cpus
    assert tm._cpu_percent_raw == pytest.approx(80.0)
    assert status.metrics.cpu_memory_mb == pytest.approx(160.0)  # 100 + 50 + 10

    # Second sample, 2 s later: 0.8 s of child CPU = 40%
    tm._sample_cpu_memory()
    assert status.metrics.cpu_percent == pytest.approx(30.0)  # (80 + 40) / 4 cpus
    assert tm._cpu_percent_raw == pytest.approx(80.0)


def test_sample_cpu_memory_counts_a_child_started_since_the_last_sample(monkeypatch, fake_psutil, no_gpu):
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
    assert tm._cpu_percent_raw == pytest.approx(0.0)


def test_sample_cpu_memory_counts_a_new_child_on_a_reused_pid_as_new(monkeypatch, fake_psutil, no_gpu):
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


def test_sample_cpu_memory_skips_dead_children(monkeypatch, fake_psutil, no_gpu):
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
    assert tm._cpu_percent_raw == pytest.approx(10.0)
    assert status.metrics.cpu_memory_mb == pytest.approx(25.0)


def test_sample_cpu_memory_silently_handles_dead_parent(fake_psutil, no_gpu):
    """A NoSuchProcess on the parent leaves status fields untouched."""
    proc = MagicMock()
    proc.cpu_percent.side_effect = _NoSuchProcess('gone')
    fake_psutil.Process.return_value = proc

    tm, status = _make_metrics(fake_psutil)
    # Pre-condition: both fields are zero from construction.
    assert status.metrics.cpu_percent == 0.0
    tm._sample_cpu_memory()  # must not raise
    assert status.metrics.cpu_percent == 0.0
    assert status.metrics.cpu_memory_mb == 0.0


# ---------------------------------------------------------------------------
# _sample_gpu
# ---------------------------------------------------------------------------


def test_sample_gpu_no_pynvml_sets_zero(fake_psutil, no_gpu):
    """Without pynvml, gpu_memory_mb is forced to 0.0 (billing disabled)."""
    tm, status = _make_metrics(fake_psutil)
    status.metrics.gpu_memory_mb = 999.0  # poison: must be cleared
    tm._sample_gpu()
    assert status.metrics.gpu_memory_mb == 0.0


def test_sample_gpu_uses_per_process_memory_when_available(monkeypatch, fake_psutil):
    """Driver reports per-process usedGpuMemory; sum across our pid set."""
    pynvml = MagicMock()
    pynvml.nvmlDeviceGetCount.return_value = 1
    handle = MagicMock()
    pynvml.nvmlDeviceGetHandleByIndex.return_value = handle
    pynvml.nvmlDeviceGetMemoryInfo.return_value = SimpleNamespace(used=0)
    pynvml.nvmlSystemGetDriverVersion.return_value = '535.0'

    # Our pid is 1234. Some processes belong to us, others don't.
    our_proc = SimpleNamespace(pid=1234, usedGpuMemory=300 * 1024 * 1024)  # 300 MB
    other = SimpleNamespace(pid=9999, usedGpuMemory=500 * 1024 * 1024)
    pynvml.nvmlDeviceGetComputeRunningProcesses.return_value = [our_proc, other]

    monkeypatch.setitem(sys.modules, 'pynvml', pynvml)

    proc = MagicMock()
    proc.children.return_value = []
    fake_psutil.Process.return_value = proc

    tm, status = _make_metrics(fake_psutil, pid=1234)
    tm._sample_gpu()
    assert status.metrics.gpu_memory_mb == pytest.approx(300.0)


def test_sample_gpu_falls_back_when_driver_reports_none(monkeypatch, fake_psutil):
    """
    WDDM driver reports usedGpuMemory=None for every process. Fallback:
    total GPU memory minus the baseline captured at init.
    """
    pynvml = MagicMock()
    pynvml.nvmlDeviceGetCount.return_value = 1
    handle = MagicMock()
    pynvml.nvmlDeviceGetHandleByIndex.return_value = handle
    # Baseline captured at __init__ time:
    baseline = SimpleNamespace(used=200 * 1024 * 1024)  # 200 MB
    # Current usage at sample time:
    sample_now = SimpleNamespace(used=800 * 1024 * 1024)  # 800 MB total
    pynvml.nvmlDeviceGetMemoryInfo.side_effect = [baseline, sample_now]
    pynvml.nvmlSystemGetDriverVersion.return_value = '535.0'

    our_proc = SimpleNamespace(pid=1234, usedGpuMemory=None)
    pynvml.nvmlDeviceGetComputeRunningProcesses.return_value = [our_proc]

    monkeypatch.setitem(sys.modules, 'pynvml', pynvml)

    proc = MagicMock()
    proc.children.return_value = []
    fake_psutil.Process.return_value = proc

    tm, status = _make_metrics(fake_psutil, pid=1234)
    tm._sample_gpu()
    # 800 (current) - 200 (baseline) = 600 MB
    assert status.metrics.gpu_memory_mb == pytest.approx(600.0)


def test_sample_gpu_swallows_sampling_errors(monkeypatch, fake_psutil):
    """If pynvml raises mid-sample, the error is logged once and value reset to 0."""
    pynvml = MagicMock()
    pynvml.nvmlDeviceGetCount.return_value = 1
    pynvml.nvmlDeviceGetHandleByIndex.side_effect = RuntimeError('nvml dead')
    pynvml.nvmlDeviceGetMemoryInfo.return_value = SimpleNamespace(used=0)
    pynvml.nvmlSystemGetDriverVersion.return_value = '535.0'

    monkeypatch.setitem(sys.modules, 'pynvml', pynvml)

    proc = MagicMock()
    proc.children.return_value = []
    fake_psutil.Process.return_value = proc

    tm, status = _make_metrics(fake_psutil, pid=1234)
    status.metrics.gpu_memory_mb = 123.0  # poison
    tm._sample_gpu()
    # The per-GPU loop swallows the exception (continue), so total stays 0.0.
    assert status.metrics.gpu_memory_mb == pytest.approx(0.0)


# ---------------------------------------------------------------------------
# _accumulate_sample — arithmetic over time
# ---------------------------------------------------------------------------


def test_accumulate_sample_updates_internal_counters(fake_psutil, no_gpu):
    """Internal cpu_seconds, memory_mb_seconds, duration_seconds increase as expected."""
    tm, status = _make_metrics(fake_psutil)
    tm.set_service_up(True)  # ungate billing accumulators
    tm._cpu_percent_raw = 200.0  # raw across cores
    status.metrics.cpu_memory_mb = 150.0
    status.metrics.gpu_memory_mb = 0.0  # gpu not available anyway

    tm._accumulate_sample(interval=2.0)

    assert tm._sample_count == 1
    assert tm._duration_seconds == pytest.approx(2.0)
    # cpu_seconds = 200% * 2s / 100 = 4.0 vCPU-seconds
    assert tm._cpu_seconds == pytest.approx(4.0)
    # memory_mb_seconds = 150 * 2 = 300
    assert tm._memory_mb_seconds == pytest.approx(300.0)


def test_accumulate_sample_tracks_peaks(fake_psutil, no_gpu):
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


def test_accumulate_sample_keeps_totals_and_computes_no_averages(fake_psutil, no_gpu):
    """The status is summable: totals accumulate, avg_* stay at 0 (plan 7.5, ALB seam 3)."""
    tm, status = _make_metrics(fake_psutil)
    tm.set_service_up(True)  # ungate billing accumulators
    tm._cpu_percent_raw = 200.0
    status.metrics.cpu_memory_mb = 100.0
    tm._accumulate_sample(2.0)
    assert tm._cpu_seconds == pytest.approx(4.0)
    assert tm._memory_mb_seconds == pytest.approx(200.0)
    assert status.metrics.avg_cpu_percent == 0
    assert status.metrics.avg_cpu_memory_mb == 0


# ---------------------------------------------------------------------------
# _update_tokens — rate math
# ---------------------------------------------------------------------------


def test_update_tokens_converts_resource_accumulators_via_db_rates(fake_psutil, no_gpu):
    """Tokens = raw_value * DB rate; total = sum of components."""
    tm, status = _make_metrics(fake_psutil)
    tm.set_service_up(True)  # ungate billing accumulators
    # Inject accumulators directly to bypass arithmetic noise.
    # 100 CPU-seconds = 100_000 ms * 0.001 tokens/ms = 100 tokens
    tm._cpu_seconds = 100.0
    # 10240 MB-sec = 10 GB-sec * 0.05 tokens/GB-sec = 0.5 tokens
    tm._memory_mb_seconds = 10240.0
    # GPU memory comes from subprocess timer, not OS sampling
    # Simulate 5 GB-sec of inference VRAM (stored as GB-sec, not ms)
    tm._subprocess_timers['gpu_memory'] = 5.0

    tm._update_tokens()

    expected_cpu = round(100.0 * 1000.0 * _TEST_BILLING_RATES['cpu_compute'], 1)
    expected_mem = round(10.0 * _TEST_BILLING_RATES['cpu_memory'], 1)
    expected_gpu_mem = round(5.0 * _TEST_BILLING_RATES['gpu_memory'], 1)
    assert status.tokens.cpu_utilization == expected_cpu
    assert status.tokens.cpu_memory == expected_mem
    assert status.tokens.gpu_memory == expected_gpu_mem
    expected_total = round(expected_cpu + expected_mem + expected_gpu_mem, 1)
    assert status.tokens.total == expected_total


# ---------------------------------------------------------------------------
# _report_to_billing_system — delta computation + state advancement
# ---------------------------------------------------------------------------


def test_report_to_billing_system_advances_last_report_state(fake_psutil, no_gpu):
    """After a report, the _last_report_* tracking matches the current accumulators."""
    tm, status = _make_metrics(fake_psutil)
    tm._cpu_seconds = 100.0
    tm._memory_mb_seconds = 200.0
    tm._gpu_memory_mb_seconds = 50.0
    status.tokens.cpu_utilization = 10.0
    status.tokens.cpu_memory = 20.0
    status.tokens.gpu_memory = 5.0
    status.tokens.total = 35.0

    asyncio.run(tm._report_to_billing_system())

    # State advanced — the next report's delta starts from these.
    assert tm._last_report_cpu_seconds == 100.0
    assert tm._last_report_memory_mb_seconds == 200.0
    assert tm._last_report_gpu_memory_mb_seconds == 50.0
    assert tm._last_report_tokens_cpu == 10.0
    assert tm._last_report_tokens_memory == 20.0
    assert tm._last_report_tokens_gpu == 5.0


def test_report_to_billing_system_handles_consecutive_reports(fake_psutil, no_gpu):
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


def test_start_monitoring_resets_state(fake_psutil, no_gpu):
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


def test_start_monitoring_is_idempotent(fake_psutil, no_gpu):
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


def test_stop_monitoring_on_idle_is_a_noop(fake_psutil, no_gpu):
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


def test_a_closed_tree_becomes_one_request_of_its_paying_unit(fake_psutil, no_gpu, mock_billing_rates):
    """The engine's final bucket for a tree is converted at the rates and queued under the caller's row."""
    sink = task_metrics.UsageSink(post=None)
    tm, _ = _make_metrics(fake_psutil)
    tm._attribute = lambda trace_id: _usage(trace_id)
    tm.usage_sink = sink
    tm.merge_subprocess_metrics(
        {
            'timers': {'hold_time': 500.0},
            'counters': {'bytes_in': 10},
            'traces': {'7': {'timers': {'hold_time': 500.0}, 'counters': {'bytes_in': 10}, 'closed': True}},
        }
    )
    key = _key()
    assert list(sink.pending) == [key]
    pending = sink.pending[key]
    assert pending['amount'] == 0.5 and pending['request_count'] == 1  # 500 ms x 0.001; bytes_in bills nothing
    assert pending['row']['org_id'] == 'org-1' and pending['row']['team_id'] == 'team-home'
    context = pending['row']['context']
    assert (context['rung'], context['team'], context['version']) == ('team', 'team-1', 5) and 7 not in tm.traces


def test_two_publications_used_by_one_caller_are_two_rows(fake_psutil, no_gpu, mock_billing_rates):
    """The publication that answered is in the key: Staging and Production never share a row (plan 8.2)."""
    sink = task_metrics.UsageSink(post=None)
    sink.post(_usage(1, team='staging', version=5), {'hold_time': 0.5})
    sink.post(_usage(2, team='production', version=4), {'hold_time': 0.25})
    sink.post(_usage(3, team='production', version=4), {'hold_time': 0.25})
    assert set(sink.pending) == {_key(publication='production', version=4), _key(publication='staging')}
    production = sink.pending[_key(publication='production', version=4)]
    assert production['request_count'] == 2 and production['row']['context']['team'] == 'production'


def test_a_dev_run_serves_through_no_publication(fake_psutil, no_gpu, mock_billing_rates):
    """A dev run names no publication: its key hashes none and its context carries None for slot and version."""
    sink = task_metrics.UsageSink(post=None)
    usage = task_metrics.TraceUsage(
        control_key='dev.user-a.acme.docBrain.chat', billing=_attribution(), address='acme.docBrain.chat', rung='dev'
    )
    sink.post(usage, {'hold_time': 0.5})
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
    sink.post(_usage(1), {'hold_time': 0.5})
    monkeypatch.setattr(task_metrics.time, 'time', lambda: 20773 * 86400 + 10)
    sink.post(_usage(2), {'hold_time': 0.25})
    assert list(sink.pending) == [_key()] and sink.pending[_key()]['request_count'] == 2
    assert 'day' not in sink.pending[_key()]['row']['context']


def test_an_open_tree_is_tracked_and_an_unclaimed_tree_stays_engine_level(fake_psutil, no_gpu, mock_billing_rates):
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


def test_tokens_for_bills_gpu_under_tokens_and_metered_keys_under_their_own_name(
    fake_psutil, no_gpu, mock_billing_rates
):
    tm, _ = _make_metrics(fake_psutil)
    usage = _usage(1)
    usage.timers = {'gpu_compute': 200.0, 'gpu_memory': 1.0, 'hold_time': 1000.0, 'gpu_queue_wait': 999.0}
    usage.counters = {'bytes_in': 4096}
    assert tm.tokens_for(usage) == {'tokens': 3.0, 'hold_time': 1.0}


@pytest.mark.asyncio
async def test_the_sink_coalesces_increments_and_retries_a_failed_write_under_its_own_id():
    """Increments of one row add up in an OPEN entry; a flush detaches it and sends it under its increment id; a
    failed write is retried on the next flush with the SAME id (the ledger refuses a repeat), while increments
    posted meanwhile form a new entry with a new id.
    """
    writes = []
    fail = {'on': True}

    async def post(**row):
        if fail['on']:
            raise RuntimeError('ledger down')
        writes.append(row)
        return True

    sink = task_metrics.UsageSink(post=post)
    sink.post(_usage(1), {'hold_time': 0.5})
    sink.post(_usage(2), {'hold_time': 0.25, 'tokens': 2.0})
    key = _key()
    assert sink.pending[key]['amount'] == 0.75 and sink.pending[key]['request_count'] == 2
    assert sink.pending[_key(resource='tokens')]['request_count'] == 1
    first_id = sink.pending[key]['increment_id']

    await sink.flush()
    assert writes == [] and sink.pending == {} and len(sink.unconfirmed) == 2, 'detached, unconfirmed, nothing lost'
    # Posted while the first write is out: a NEW entry under a new id
    sink.post(_usage(3), {'hold_time': 0.75})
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
    sink.post(usage, {'hold_time': 1.0})
    sink.post(_usage(2, billing=_attribution(org='')), {'hold_time': 1.0})
    assert sink.pending == {}


def test_a_run_with_no_caller_is_posted_with_its_team_and_no_user():
    """A scheduled or run-now team run has no caller: its row carries the team and no user."""
    sink = task_metrics.UsageSink(post=None)
    sink.post(_usage(1, billing=_attribution(user='', team='team-1')), {'hold_time': 0.5})
    key = _key(user=None, team='team-1')
    assert list(sink.pending) == [key]
    row = sink.pending[key]['row']
    assert (row['org_id'], row['user_id'], row['team_id']) == ('org-1', None, 'team-1')


def test_a_run_with_no_caller_and_no_team_is_posted_for_its_org_alone():
    """An org-owned run (plan 8.3) names neither a user nor a team."""
    sink = task_metrics.UsageSink(post=None)
    sink.post(_usage(1, billing=_attribution(user='', team=''), team=''), {'hold_time': 0.5})
    [pending] = sink.pending.values()
    assert (pending['row']['org_id'], pending['row']['user_id'], pending['row']['team_id']) == ('org-1', None, None)


def test_two_paying_units_never_share_a_key():
    """One user calling from two orgs: the org is in the key, so each org's usage is its own row."""
    writes = []

    async def post(**row):
        writes.append(row)
        return True

    sink = task_metrics.UsageSink(post=post)
    sink.post(_usage(1, billing=_attribution(org='org-1')), {'hold_time': 0.5})
    sink.post(_usage(2, billing=_attribution(org='org-1')), {'hold_time': 0.25})
    sink.post(_usage(3, billing=_attribution(org='org-2', team='team-b')), {'hold_time': 1.0})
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
    sink.post(_usage(1), {'hold_time': 0.5})
    asyncio.run(sink.flush())

    assert len(errors) == 1 and 'ledger down' in errors[0] and _key() in errors[0]
    assert len(sink.unconfirmed) == 1


# ---------------------------------------------------------------------------
# A spec run started for an app: the key, the rows and the owner's debit
# ---------------------------------------------------------------------------


def _app_usage(app_id='store.viewer', project='docBrain'):
    """A spec run's tree in an app's namespace, started for that app ('' for none)."""
    return task_metrics.TraceUsage(
        control_key='=control/1',
        billing=_attribution(),
        address=f'store.{project}.chat',
        rung='spec',
        app_id=app_id,
    )


def test_the_usage_key_without_an_app_is_the_key_of_before():
    """No app hashes exactly the eight facts it always did: the ledger's existing rows keep their keys."""
    import hashlib

    facts = ('org-1', 'user-a', 'team-home', 'acme.docBrain', 'spec', '', '', 'tokens')
    expected = 'usage:' + hashlib.sha256('\x1f'.join(facts).encode('utf-8')).hexdigest()
    plain = task_metrics.usage_key('org-1', 'user-a', 'team-home', 'acme.docBrain', 'spec', None, None, 'tokens')
    assert plain == expected
    for absent in (None, ''):
        assert (
            task_metrics.usage_key(
                'org-1', 'user-a', 'team-home', 'acme.docBrain', 'spec', None, None, 'tokens', absent
            )
            == expected
        )


def test_the_usage_key_changes_with_the_app():
    """An app is a fact of the key: two apps, and an app and none, are different rows of one fixed length."""
    args = ('org-1', 'user-a', 'team-home', 'store.docBrain', 'spec', None, None, 'tokens')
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
    sink.post(_app_usage(), {'tokens': 2.0})
    [pending] = sink.pending.values()
    row = pending['row']
    assert row['app_id'] == 'store.viewer'
    assert (row['org_id'], row['user_id'], row['team_id']) == ('org-1', 'user-a', 'team-home')
    assert row['idempotency_key'] == task_metrics.usage_key(
        'org-1', 'user-a', 'team-home', 'store.docBrain', 'spec', None, None, 'tokens', 'store.viewer'
    )
    assert row['context'] == {
        'address': 'store.docBrain.chat',
        'pipe': 'store.docBrain',
        'rung': 'spec',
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
    sink.post(_usage(1), {'hold_time': 0.5})
    sink.post(_app_usage(app_id=''), {'tokens': 1.0})
    rows = [pending['row'] for pending in sink.pending.values()]
    assert ['app_id' in row for row in rows] == [False, False]
    assert [row['context']['app_id'] for row in rows] == [None, None]
    # The named pipe's key is the one it had before the app existed
    assert rows[0]['idempotency_key'] == _key()


def test_the_same_spec_for_two_apps_is_two_rows():
    """One caller, one pipe, two apps: each app's usage adds into its own row and never into the other's."""
    sink = task_metrics.UsageSink(post=None)
    sink.post(_app_usage('store.viewer'), {'tokens': 1.0})
    sink.post(_app_usage('store.editor'), {'tokens': 2.0})
    sink.post(_app_usage('store.viewer'), {'tokens': 4.0})
    sink.post(_app_usage(''), {'tokens': 8.0})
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
    sink.post(_app_usage(), {'tokens': 2.0})
    sink.post(_usage(1), {'hold_time': 0.5})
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
    sink.post(_usage(1), {'hold_time': 0.5})
    asyncio.run(sink.flush())
    assert writes == ['hold_time'] and not sink._unconfirmed


def test_the_engine_debit_names_the_app_its_run_was_started_for(fake_psutil, no_gpu, monkeypatch):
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
        status.tokens.cpu_utilization = 2.0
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


def test_the_engine_debit_of_a_run_with_no_user_names_its_team(fake_psutil, no_gpu, monkeypatch):
    """A team-owned run's engine line is written with the team and no user (plan 8.3)."""
    import sys

    tm, status = _make_metrics(fake_psutil)
    tm.org_id, tm.user_id, tm.team_id, tm.billing_run_id = 'org-1', '', 'team-1', 'run-1'
    status.tokens.cpu_utilization = 2.0
    rows = []

    async def apply_debit(**row):
        rows.append(row)
        return True

    monkeypatch.setattr(sys.modules['ai.account'].account, 'apply_debit', apply_debit)
    asyncio.run(tm._report_to_billing_system())

    assert [(row['org_id'], row['user_id'], row['team_id']) for row in rows] == [('org-1', None, 'team-1')]


def test_a_shared_engine_writes_no_remainder_debit(fake_psutil, no_gpu, monkeypatch):
    """A shared engine has no owner: its callers' cost rides their usage rows, its CPU split across them."""
    import sys

    tm, status = _make_metrics(fake_psutil)
    tm.org_id, tm.user_id, tm.team_id, tm.billing_run_id = 'org-1', 'user-1', 'team-1', 'run-1'
    tm.debit_remainder = False
    status.tokens.cpu_utilization = 2.0
    apply_debit = AsyncMock(return_value=True)

    monkeypatch.setattr(sys.modules['ai.account'].account, 'apply_debit', apply_debit)
    asyncio.run(tm._report_to_billing_system())

    apply_debit.assert_not_awaited()


def test_a_failed_engine_debit_is_logged_as_an_error(fake_psutil, no_gpu, monkeypatch):
    import sys

    tm, status = _make_metrics(fake_psutil)
    tm.org_id, tm.user_id, tm.team_id, tm.billing_run_id = 'org-1', 'user-1', 'team-1', 'run-1'
    status.tokens.cpu_utilization = 2.0
    errors = []
    monkeypatch.setattr(task_metrics, 'error', errors.append)

    async def apply_debit(**row):
        raise RuntimeError('ledger down')

    monkeypatch.setattr(sys.modules['ai.account'].account, 'apply_debit', apply_debit)
    asyncio.run(tm._report_to_billing_system())

    assert len(errors) == 1 and 'ledger down' in errors[0]


def test_a_zero_replacement_stays_eligible_until_its_write_succeeds(fake_psutil, no_gpu, monkeypatch):
    """A line an earlier report charged is written as ZERO once attribution empties it; a failed zero write is
    retried by the next report, so the owner's old debit never outlives the callers' charge.
    """
    import sys

    tm, status = _make_metrics(fake_psutil)
    tm.org_id, tm.user_id, tm.team_id, tm.billing_run_id = 'org-1', 'user-1', 'team-1', 'run-1'
    status.tokens.custom = {'hold_time': 5.0}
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
    assert ('hold_time', 5.0) in debits and 'hold_time' in tm._debited

    # Every ms of that hold was a caller's: the owner's line is now zero
    tm._attributed['hold_time'] = 5.0
    fail['on'] = True
    asyncio.run(tm._report_to_billing_system())
    assert 'hold_time' in tm._debited, 'the failed zero write keeps the line eligible'

    fail['on'] = False
    asyncio.run(tm._report_to_billing_system())
    assert debits[-1] == ('hold_time', 0.0) and 'hold_time' not in tm._debited
    # Nothing left to replace: the next report writes no zero
    asyncio.run(tm._report_to_billing_system())
    assert debits[-1] == ('hold_time', 0.0) and len([d for d in debits if d == ('hold_time', 0.0)]) == 1


# ---------------------------------------------------------------------------
# The engine's CPU from its own figures (busy CPU + children), split on a shared engine
# ---------------------------------------------------------------------------


def _owned_by(control_key):
    """An attribution callback's answer: a fresh accumulator owned by ``control_key``."""
    return task_metrics.TraceUsage(
        control_key=control_key,
        billing=SimpleNamespace(org_id='org-1', user_id=f'user-{control_key}', team_id=''),
        address='dev.pipe.src',
        rung='public',
    )


def _engine_metrics(fake_psutil, owners, shared=True, start=True):
    """A TaskMetrics whose trees belong to ``owners[trace_id]``, recording every usage post.

    With ``start``, the pipeline is up and the first object's starting
    snapshot has arrived with no CPU before it, so the engine's figures count
    from zero; without, the test brings the pipeline up itself.
    """
    tm, status = _make_metrics(fake_psutil)
    tm.org_id, tm.user_id, tm.team_id, tm.billing_run_id = 'org-1', 'user-1', '', 'run-1'
    tm.debit_remainder = not shared
    tm._attribute = lambda trace_id: _owned_by(owners[trace_id]) if trace_id in owners else None
    posts = []
    tm.usage_sink.post = lambda usage, tokens, requests=1: posts.append((usage.control_key, dict(tokens), requests))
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


def _cpu_shares(posts):
    """The CPU shares a report posted, by control (``requests=0`` posts under 'tokens')."""
    shares = {}
    for key, tokens, requests in posts:
        if requests == 0 and 'tokens' in tokens:
            shares[key] = shares.get(key, 0.0) + tokens['tokens']
    return shares


def _report(tm, monkeypatch):
    """Run one billing report with the ledger write recorded."""
    import sys

    debit = AsyncMock(return_value=True)
    monkeypatch.setattr(sys.modules['ai.account'].account, 'apply_debit', debit)
    asyncio.run(tm._report_to_billing_system())
    return debit


def test_a_shared_engines_cpu_is_split_by_its_requests_thread_cpu(fake_psutil, no_gpu, monkeypatch):
    """3 s of engine CPU, 0.2 s and 1.8 s measured on the requests' threads: 0.3 s and 2.7 s charged."""
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a', 2: 'b'})
    tm.merge_subprocess_metrics(
        _snapshot(3000.0, 0.0, t1=(200.0, 0.0, 12000.0, False), t2=(1800.0, 0.0, 6000.0, False))
    )
    debit = _report(tm, monkeypatch)

    shares = _cpu_shares(posts)
    assert shares == pytest.approx({'a': 0.3, 'b': 2.7})  # 0.001 tokens per ms
    assert sum(shares.values()) == pytest.approx(3000.0 * 0.001)  # the whole engine, nothing more
    debit.assert_not_awaited()


def test_a_requests_own_children_are_split_with_the_rest_not_charged_to_it(fake_psutil, no_gpu, monkeypatch):
    """A's 0.5 s child is split with the 0.6 s busy CPU by equal thread CPU: 0.55 s each, not 0.8 s to A.

    A's child figure comes from inside the engine process, where node code can
    forge it: it charges nothing. The window's total is still busy + children.
    """
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a', 2: 'b'})
    tm.merge_subprocess_metrics(_snapshot(600.0, 500.0, t1=(100.0, 500.0, 0.0, False), t2=(100.0, 0.0, 0.0, False)))
    _report(tm, monkeypatch)

    assert _cpu_shares(posts) == pytest.approx({'a': 0.55, 'b': 0.55})


def test_a_control_with_no_work_in_the_window_is_charged_nothing(fake_psutil, no_gpu, monkeypatch):
    """A worked in the first window only: the second window's CPU is all B's."""
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a', 2: 'b'})
    tm.merge_subprocess_metrics(_snapshot(1000.0, 0.0, t1=(100.0, 0.0, 0.0, True)))
    _report(tm, monkeypatch)
    posts.clear()

    tm.merge_subprocess_metrics(_snapshot(2000.0, 0.0, t2=(500.0, 0.0, 0.0, False)))
    _report(tm, monkeypatch)

    assert _cpu_shares(posts) == pytest.approx({'b': 1.0})


def test_hold_time_splits_when_no_request_measured_thread_cpu(fake_psutil, no_gpu, monkeypatch):
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a', 2: 'b'})
    tm.merge_subprocess_metrics(_snapshot(400.0, 0.0, t1=(0.0, 0.0, 1000.0, False), t2=(0.0, 0.0, 3000.0, False)))
    _report(tm, monkeypatch)

    assert _cpu_shares(posts) == pytest.approx({'a': 0.1, 'b': 0.3})


def test_cpu_in_a_window_no_request_ran_in_is_charged_to_nobody(fake_psutil, no_gpu, monkeypatch):
    tm, _, posts = _engine_metrics(fake_psutil, {})
    tm.merge_subprocess_metrics(_snapshot(5000.0, 0.0))
    debit = _report(tm, monkeypatch)

    assert _cpu_shares(posts) == {}
    debit.assert_not_awaited()


def test_child_cpu_in_a_window_with_no_split_weight_is_charged_to_nobody(fake_psutil, no_gpu, monkeypatch):
    """A's tree reports 0.5 s of child CPU and no thread CPU or hold: the window has no weight, nobody pays.

    The per-trace child figure comes from inside the engine process, so it
    names no payer; until the server's own held-binding time (R190 v3) can,
    a window with no split weight is an undercount, and a later window's
    callers never pay it.
    """
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a', 2: 'b'})
    tm.merge_subprocess_metrics(_snapshot(0.0, 500.0, t1=(0.0, 500.0, 0.0, False)))
    debit = _report(tm, monkeypatch)
    assert _cpu_shares(posts) == {}
    debit.assert_not_awaited()

    # The next window's caller pays its own window only
    tm.merge_subprocess_metrics(_snapshot(300.0, 500.0, t1=(0.0, 500.0, 0.0, False), t2=(100.0, 0.0, 0.0, False)))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'b': 0.3})


def test_a_private_engines_cpu_is_its_owners_and_memory_is_not_charged(fake_psutil, no_gpu, monkeypatch):
    """Busy 2 s + children 0.5 s on a private engine: 2.5 tokens on the owner's line; no memory line."""
    tm, status, posts = _engine_metrics(fake_psutil, {}, shared=False)
    status.tokens.cpu_utilization = 99.0  # the sampled figure: not what is billed
    status.tokens.cpu_memory = 7.0
    tm.merge_subprocess_metrics(_snapshot(2000.0, 500.0))
    debit = _report(tm, monkeypatch)

    lines = {call.kwargs['description']: call.kwargs['amount'] for call in debit.await_args_list}
    assert lines['cpu_utilization'] == pytest.approx(2.5)
    assert 'cpu_memory' not in lines
    assert _cpu_shares(posts) == {}


def test_an_engine_without_the_busy_counter_keeps_the_sampled_cpu(fake_psutil, no_gpu, monkeypatch):
    tm, status, _ = _engine_metrics(fake_psutil, {}, shared=False, start=False)
    tm.merge_subprocess_metrics({'timers': {}, 'counters': {}, 'traces': {}})
    status.tokens.cpu_utilization = 4.0  # the sampled figure (after the merge, which recomputes it)
    debit = _report(tm, monkeypatch)

    lines = {call.kwargs['description']: call.kwargs['amount'] for call in debit.await_args_list}
    assert lines['cpu_utilization'] == 4.0


def test_the_tasks_tokens_show_what_the_reports_bill(fake_psutil, no_gpu, monkeypatch):
    """Private: the owner's engine CPU; shared: the callers' shares; no memory tokens either way.

    The report itself brings the tokens up to what it billed: the final report
    gets no later snapshot or sample to do it.
    """
    tm, status, _ = _engine_metrics(fake_psutil, {}, shared=False)
    tm._cpu_seconds, tm._memory_mb_seconds = 99.0, 99999.0  # the psutil sample: not billed
    tm.merge_subprocess_metrics(_snapshot(2000.0, 500.0))
    _report(tm, monkeypatch)
    assert status.tokens.cpu_utilization == pytest.approx(2.5)
    assert status.tokens.cpu_memory == 0.0
    assert status.tokens.total == pytest.approx(2.5)

    tm, status, _ = _engine_metrics(fake_psutil, {1: 'a', 2: 'b'})
    tm.merge_subprocess_metrics(_snapshot(3000.0, 0.0, t1=(200.0, 0.0, 0.0, False), t2=(1800.0, 0.0, 0.0, False)))
    _report(tm, monkeypatch)
    assert status.tokens.cpu_utilization == pytest.approx(3.0)


def test_a_requests_gpu_comes_off_the_owners_gpu_lines_not_its_cpu(fake_psutil, no_gpu, monkeypatch):
    """A request's GPU tokens come off the owner's GPU lines, never off its CPU line.

    Private engine, 2.5 s of CPU, and a request whose 600 ms of GPU (3 tokens)
    is on its own row already: the owner's CPU line keeps all 2.5 tokens and
    its GPU line drops to zero.
    """
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a'}, shared=False)
    snapshot = _snapshot(2000.0, 500.0)
    snapshot['timers'] = {'gpu_compute': 600.0}
    snapshot['traces'] = {'1': {'timers': {'gpu_compute': 600.0}, 'counters': {}, 'closed': True}}
    tm.merge_subprocess_metrics(snapshot)
    debit = _report(tm, monkeypatch)

    assert ('a', {'tokens': 3.0}, 1) in posts  # 600 ms at 0.005 tokens/ms, on the request's row
    lines = {call.kwargs['description']: call.kwargs['amount'] for call in debit.await_args_list}
    assert lines == {'cpu_utilization': pytest.approx(2.5)}


def test_an_older_snapshot_never_takes_a_requests_figures_back(fake_psutil, no_gpu, monkeypatch):
    """Snapshots can arrive out of order: the split counts each ms of thread CPU once.

    A report runs between the older snapshot and the newer one: had the older
    one taken A's 500 ms down to 100, that report would lower A's baseline and
    the newer snapshot would give A a second share.
    """
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a', 2: 'b'})
    tm.merge_subprocess_metrics(_snapshot(1000.0, 0.0, t1=(500.0, 0.0, 0.0, False), t2=(500.0, 0.0, 0.0, False)))
    _report(tm, monkeypatch)
    posts.clear()

    # An older snapshot of tree 1 arrives late, and a report runs before the next one
    tm.merge_subprocess_metrics(_snapshot(1000.0, 0.0, t1=(100.0, 0.0, 0.0, False)))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == {}

    # Then the engine works for B only
    tm.merge_subprocess_metrics(_snapshot(2000.0, 0.0, t1=(500.0, 0.0, 0.0, False), t2=(900.0, 0.0, 0.0, False)))
    _report(tm, monkeypatch)

    assert _cpu_shares(posts) == pytest.approx({'b': 1.0})


def test_an_older_snapshot_never_takes_the_engines_cpu_back(fake_psutil, no_gpu, monkeypatch):
    """A's 1 s arrives, then an older snapshot showing none, then a report: A pays its 1 s; B later pays only its own."""
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a', 2: 'b'})
    tm.merge_subprocess_metrics(_snapshot(1000.0, 0.0, t1=(500.0, 0.0, 0.0, False)))
    tm.merge_subprocess_metrics(_snapshot(0.0, 0.0, t1=(0.0, 0.0, 0.0, False)))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'a': 1.0})
    posts.clear()

    tm.merge_subprocess_metrics(_snapshot(2000.0, 0.0, t1=(500.0, 0.0, 0.0, False), t2=(500.0, 0.0, 0.0, False)))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'b': 1.0})


def test_a_childs_cpu_is_split_in_the_window_the_engines_children_total_shows_it(fake_psutil, no_gpu, monkeypatch):
    """A's child's 500 ms reaches A's figures before the engine's children total (read at most once a second).

    A's figure charges nothing: A pays its 200 ms of busy CPU. The 500 ms is
    charged when the engine's total shows it, split by that window's weights:
    B, the only request with thread CPU there, pays it with its own 400 ms.
    Nothing is carried between the windows; together they charge the
    engine's 1.1 s, once.
    """
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a', 2: 'b'})
    tm.merge_subprocess_metrics(_snapshot(200.0, 0.0, t1=(200.0, 500.0, 0.0, True)))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'a': 0.2})
    posts.clear()

    # The engine's children total now shows the child; B ran 400 ms on its threads
    tm.merge_subprocess_metrics(_snapshot(600.0, 500.0, t2=(400.0, 0.0, 0.0, True)))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'b': 0.9})


def test_a_child_figure_on_a_tree_not_yet_claimed_holds_nothing_for_its_claim(fake_psutil, no_gpu, monkeypatch):
    """X's tree 3 closes with a 500 ms child figure before its claim lands; the engine's total already shows the child.

    The 500 ms is split with the busy CPU by the window's weights: X's tree
    measured no thread CPU, so A, the only weight, pays it. Nothing is held
    for X, and its claim lands with nothing reserved.
    """
    owners = {2: 'a'}
    tm, _, posts = _engine_metrics(fake_psutil, owners)
    tm.merge_subprocess_metrics(_snapshot(200.0, 500.0, t2=(200.0, 0.0, 0.0, False), t3=(0.0, 500.0, 0.0, True)))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'a': 0.7})
    posts.clear()

    owners[3] = 'x'  # the claim lands
    tm.merge_subprocess_metrics(_snapshot(600.0, 500.0, t2=(600.0, 0.0, 0.0, False)))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'a': 0.4})
    assert tm._reserved == {} and tm._weighed == {}


def test_an_open_trees_child_figure_holds_nothing_for_its_claim(fake_psutil, no_gpu, monkeypatch):
    """The same while the tree is still open: its child's 500 ms, then 300 ms more, is split, not held for X.

    X's tree measured no thread CPU in either window, so A, the only weight,
    pays each window's busy and children's CPU.
    """
    owners = {2: 'a'}
    tm, _, posts = _engine_metrics(fake_psutil, owners)
    tm.merge_subprocess_metrics(_snapshot(200.0, 500.0, t2=(200.0, 0.0, 0.0, False), t3=(0.0, 500.0, 0.0, False)))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'a': 0.7})
    posts.clear()

    owners[3] = 'x'
    tm.merge_subprocess_metrics(_snapshot(600.0, 800.0, t2=(600.0, 0.0, 0.0, False), t3=(0.0, 800.0, 0.0, True)))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'a': 0.7})
    assert tm._reserved == {} and tm._weighed == {}


def test_the_child_cpu_of_a_tree_given_up_is_split_in_its_own_window(fake_psutil, no_gpu, monkeypatch):
    """The orphan's 500 ms child is split in the window the engine's total shows it (A's, the only weight), not held.

    Its grace lapsing later moves nothing more: A pays the engine's 600 ms,
    then its own 100 ms.
    """
    tm, _, posts = _engine_metrics(fake_psutil, {2: 'a'})
    tm.merge_subprocess_metrics(_snapshot(100.0, 500.0, t2=(100.0, 0.0, 0.0, False), t3=(0.0, 500.0, 0.0, True)))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'a': 0.6})
    posts.clear()

    bucket, arrived = tm._orphans[3]
    tm._orphans[3] = (bucket, arrived - task_metrics.CONST_ORPHAN_BUCKET_SECONDS - 1.0)  # its grace lapses
    tm.merge_subprocess_metrics(_snapshot(200.0, 500.0, t2=(200.0, 0.0, 0.0, False)))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'a': 0.1})


def test_the_final_report_holds_no_child_cpu_for_trees_still_unclaimed(fake_psutil, no_gpu, monkeypatch):
    """No claim can land after the engine's last report; the unclaimed tree's child was split in its own window.

    A pays that window's 600 ms, then the final report's 100 ms: nothing is
    left held to split at the end.
    """
    tm, _, posts = _engine_metrics(fake_psutil, {2: 'a'})
    tm.merge_subprocess_metrics(_snapshot(100.0, 500.0, t2=(100.0, 0.0, 0.0, False), t3=(0.0, 500.0, 0.0, True)))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'a': 0.6})
    posts.clear()

    tm.merge_subprocess_metrics(_snapshot(200.0, 500.0, t2=(200.0, 0.0, 0.0, True)))
    asyncio.run(tm.stop_monitoring())
    assert _cpu_shares(posts) == pytest.approx({'a': 0.1})


def test_the_busy_cpu_of_a_tree_not_yet_claimed_waits_for_its_claim(fake_psutil, no_gpu, monkeypatch):
    """A measures 200 ms and X's unclaimed closed tree 500 ms of a 700 ms engine: A pays its 200 ms, X its 500 ms.

    X's busy CPU is held out of A's share until X's claim lands, then split
    with X's thread CPU as its weight; nothing is left carried.
    """
    owners = {1: 'a'}
    tm, _, posts = _engine_metrics(fake_psutil, owners)
    tm.merge_subprocess_metrics(_snapshot(700.0, 0.0, t1=(200.0, 0.0, 0.0, False), t2=(500.0, 0.0, 0.0, True)))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'a': 0.2})
    posts.clear()

    owners[2] = 'x'  # the claim lands
    tm.merge_subprocess_metrics(_snapshot(700.0, 0.0, t1=(200.0, 0.0, 0.0, False)))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'x': 0.5})
    assert tm._reserved == {} and tm._weighed == {}


def test_an_unclaimed_tree_weighs_in_the_split_of_the_window_it_ran_in(fake_psutil, no_gpu, monkeypatch):
    """1 s of busy CPU, 100 ms measured by A and 100 ms by X's unclaimed tree: each pays 500 ms.

    X's share is reserved in the window it ran in and posted when its claim
    lands, with no new work since: as if it had been claimed all along.
    """
    owners = {1: 'a'}
    tm, _, posts = _engine_metrics(fake_psutil, owners)
    tm.merge_subprocess_metrics(_snapshot(1000.0, 0.0, t1=(100.0, 0.0, 0.0, False), t2=(100.0, 0.0, 0.0, True)))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'a': 0.5})
    posts.clear()

    owners[2] = 'x'
    tm.merge_subprocess_metrics(_snapshot(1000.0, 0.0, t1=(100.0, 0.0, 0.0, False)))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'x': 0.5})


def test_a_delayed_copy_claimed_late_never_lowers_what_was_weighed(fake_psutil, no_gpu, monkeypatch):
    """X's open tree is weighed at 500 ms unclaimed; a delayed copy showing 100 ms is the one its claim lands with.

    The 500 ms stays X's: A pays its own 400 ms, and when the newer copy
    shows X's 500 ms again it is not weighed a second time.
    """
    owners = {}
    tm, _, posts = _engine_metrics(fake_psutil, owners)
    tm.merge_subprocess_metrics(_snapshot(500.0, 0.0, t2=(500.0, 0.0, 0.0, False)))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == {}

    owners.update({1: 'a', 2: 'x'})
    tm.merge_subprocess_metrics(_snapshot(900.0, 0.0, t1=(400.0, 0.0, 0.0, False), t2=(100.0, 0.0, 0.0, False)))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'a': 0.4, 'x': 0.5})
    posts.clear()

    tm.merge_subprocess_metrics(_snapshot(1200.0, 0.0, t1=(700.0, 0.0, 0.0, False), t2=(500.0, 0.0, 0.0, False)))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'a': 0.3})


def test_an_open_trees_busy_cpu_waits_for_its_claim(fake_psutil, no_gpu, monkeypatch):
    """The same while X's tree is open: its 500 ms, then 800 ms, of thread CPU is X's alone once claimed."""
    owners = {1: 'a'}
    tm, _, posts = _engine_metrics(fake_psutil, owners)
    tm.merge_subprocess_metrics(_snapshot(700.0, 0.0, t1=(200.0, 0.0, 0.0, False), t2=(500.0, 0.0, 0.0, False)))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'a': 0.2})
    posts.clear()

    owners[2] = 'x'
    tm.merge_subprocess_metrics(_snapshot(1000.0, 0.0, t1=(200.0, 0.0, 0.0, False), t2=(800.0, 0.0, 0.0, True)))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'x': 0.8})


def test_the_busy_cpu_held_for_a_tree_given_up_joins_the_split(fake_psutil, no_gpu, monkeypatch):
    """An orphan past its grace is the engine's own work: the 500 ms of busy CPU held for it goes to the window's caller."""
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a'})
    tm.merge_subprocess_metrics(_snapshot(600.0, 0.0, t1=(100.0, 0.0, 0.0, False), t2=(500.0, 0.0, 0.0, True)))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'a': 0.1})
    posts.clear()

    bucket, arrived = tm._orphans[2]
    tm._orphans[2] = (bucket, arrived - task_metrics.CONST_ORPHAN_BUCKET_SECONDS - 1.0)  # its grace lapses
    tm.merge_subprocess_metrics(_snapshot(700.0, 0.0, t1=(200.0, 0.0, 0.0, False)))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'a': 0.6})


def test_the_final_report_splits_the_busy_cpu_held_for_trees_still_unclaimed(fake_psutil, no_gpu, monkeypatch):
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a'})
    tm.merge_subprocess_metrics(_snapshot(600.0, 0.0, t1=(100.0, 0.0, 0.0, False), t2=(500.0, 0.0, 0.0, True)))
    _report(tm, monkeypatch)
    posts.clear()

    tm.merge_subprocess_metrics(_snapshot(700.0, 0.0, t1=(200.0, 0.0, 0.0, True)))
    asyncio.run(tm.stop_monitoring())
    assert _cpu_shares(posts) == pytest.approx({'a': 0.6})


def test_a_tree_given_up_is_charged_to_the_callers_of_its_window_not_a_later_one(fake_psutil, no_gpu, monkeypatch):
    """R97: A and the never-claimed S each measure 100 ms of 1 s; later only B works. B never pays S's window."""
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a', 3: 'b'})
    tm.merge_subprocess_metrics(_snapshot(1000.0, 0.0, t1=(100.0, 0.0, 0.0, True), t2=(100.0, 0.0, 0.0, True)))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'a': 0.5})
    posts.clear()

    # S's grace lapses; B's request is the only one of the next window
    bucket, arrived = tm._orphans[2]
    tm._orphans[2] = (bucket, arrived - task_metrics.CONST_ORPHAN_BUCKET_SECONDS - 1.0)
    tm.merge_subprocess_metrics(_snapshot(1100.0, 0.0, t3=(100.0, 0.0, 0.0, True)))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'a': 0.5, 'b': 0.1})


@pytest.mark.parametrize('claimed_first', [False, True], ids=['claim_after_report', 'claim_before_report'])
def test_who_pays_for_a_tree_given_up_does_not_depend_on_when_a_claim_lands(
    fake_psutil, no_gpu, monkeypatch, claimed_first
):
    """CodeRabbit on #3606: A, B and the never-claimed S each measure 100 ms of a 900 ms window: A and B pay 450 each."""
    owners = {1: 'a'}
    tm, _, posts = _engine_metrics(fake_psutil, owners)
    if claimed_first:
        owners[2] = 'b'
    tm.merge_subprocess_metrics(
        _snapshot(900.0, 0.0, t1=(100.0, 0.0, 0.0, True), t2=(100.0, 0.0, 0.0, True), t3=(100.0, 0.0, 0.0, True))
    )
    _report(tm, monkeypatch)

    # B's claim lands (if it had not), and S's grace lapses
    owners[2] = 'b'
    bucket, arrived = tm._orphans[3]
    tm._orphans[3] = (bucket, arrived - task_metrics.CONST_ORPHAN_BUCKET_SECONDS - 1.0)
    tm.merge_subprocess_metrics(_snapshot(900.0, 0.0))
    _report(tm, monkeypatch)

    assert _cpu_shares(posts) == pytest.approx({'a': 0.45, 'b': 0.45})
    assert tm._windows == {} and tm._held == {}


def _lapse(tm, trace_id):
    """The orphan's grace lapses: the next report gives it up."""
    bucket, arrived = tm._orphans[trace_id]
    tm._orphans[trace_id] = (bucket, arrived - task_metrics.CONST_ORPHAN_BUCKET_SECONDS - 1.0)


def test_a_tree_given_up_is_split_with_a_co_tree_claimed_after_the_report(fake_psutil, no_gpu, monkeypatch):
    """Status on #3606: A, S1 (claimed by X after the report) and S2 (given up) each 100 ms of 1.5 s: A and X 750 each."""
    owners = {1: 'a'}
    tm, _, posts = _engine_metrics(fake_psutil, owners)
    tm.merge_subprocess_metrics(
        _snapshot(1500.0, 0.0, t1=(100.0, 0.0, 0.0, True), t2=(100.0, 0.0, 0.0, True), t3=(100.0, 0.0, 0.0, True))
    )
    _report(tm, monkeypatch)

    owners[2] = 'x'
    _lapse(tm, 3)
    tm.merge_subprocess_metrics(_snapshot(1500.0, 0.0))
    _report(tm, monkeypatch)

    assert _cpu_shares(posts) == pytest.approx({'a': 0.75, 'x': 0.75})


def test_a_tree_given_up_beside_only_a_co_tree_goes_to_that_co_trees_claimer(fake_psutil, no_gpu, monkeypatch):
    """Status on #3606: only S1 (later X's) and S2 (given up) ran in a 1 s window; X pays all of it, D its own 100 ms."""
    owners = {4: 'd'}
    tm, _, posts = _engine_metrics(fake_psutil, owners)
    tm.merge_subprocess_metrics(_snapshot(1000.0, 0.0, t2=(100.0, 0.0, 0.0, True), t3=(100.0, 0.0, 0.0, True)))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == {}

    owners[2] = 'x'
    _lapse(tm, 3)
    tm.merge_subprocess_metrics(_snapshot(1100.0, 0.0, t4=(100.0, 0.0, 0.0, True)))
    _report(tm, monkeypatch)

    # Nothing of the engine's 1.1 s is lost or charged to a party that was not there
    assert _cpu_shares(posts) == pytest.approx({'x': 1.0, 'd': 0.1})


def test_a_control_that_released_the_engine_stays_until_its_part_of_a_tree_given_up_is_posted(
    fake_psutil, no_gpu, monkeypatch
):
    """A ended while S's window still names it: A's entry survives the prune, pays its part, then goes (R111)."""
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a'})
    tm.merge_subprocess_metrics(_snapshot(1000.0, 0.0, t1=(100.0, 0.0, 0.0, True), t2=(100.0, 0.0, 0.0, True)))
    _report(tm, monkeypatch)
    tm.release_control('a')
    tm.merge_subprocess_metrics(_snapshot(1000.0, 0.0))
    _report(tm, monkeypatch)
    assert 'a' in tm._controls

    _lapse(tm, 2)
    tm.merge_subprocess_metrics(_snapshot(1000.0, 0.0))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'a': 1.0})
    tm.merge_subprocess_metrics(_snapshot(1000.0, 0.0))
    _report(tm, monkeypatch)
    assert 'a' not in tm._controls and tm._windows == {}


def test_a_long_open_tree_alone_keeps_no_window_per_report(fake_psutil, no_gpu, monkeypatch):
    """R238: an unclaimed tree open for many reports beside one caller keeps what it owes per caller, not per report."""
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a'})
    for n in range(1, 51):
        tm.merge_subprocess_metrics(
            _snapshot(1000.0 * n, 0.0, t1=(100.0 * n, 0.0, 0.0, False), t2=(100.0 * n, 0.0, 0.0, False))
        )
        _report(tm, monkeypatch)
    assert tm._windows == {} and tm._held == {}
    assert list(tm._owed) == [2] and list(tm._owed[2]) == ['a']

    # A paid half of each window as it went; at the end it pays S's half too, as the engine's own work
    assert _cpu_shares(posts) == pytest.approx({'a': 25.0})
    posts.clear()
    tm.merge_subprocess_metrics(_snapshot(50000.0, 0.0, t1=(5000.0, 0.0, 0.0, True)))
    asyncio.run(tm.stop_monitoring())
    assert _cpu_shares(posts) == pytest.approx({'a': 25.0})
    assert tm._owed == {}


def test_overlapping_unclaimed_trees_keep_their_windows_until_settled(fake_psutil, no_gpu, monkeypatch):
    """R238: beside another unclaimed tree a window is kept (a claim may still land); it goes once both settle."""
    owners = {1: 'a'}
    tm, _, posts = _engine_metrics(fake_psutil, owners)
    tm.merge_subprocess_metrics(
        _snapshot(1500.0, 0.0, t1=(100.0, 0.0, 0.0, True), t2=(100.0, 0.0, 0.0, True), t3=(100.0, 0.0, 0.0, True))
    )
    _report(tm, monkeypatch)
    assert len(tm._windows) == 1 and sorted(tm._held) == [2, 3] and tm._owed == {}

    owners[2] = 'x'
    _lapse(tm, 3)
    tm.merge_subprocess_metrics(_snapshot(1500.0, 0.0))
    _report(tm, monkeypatch)
    assert tm._windows == {} and tm._held == {}
    assert _cpu_shares(posts) == pytest.approx({'a': 0.75, 'x': 0.75})


def test_a_late_copy_of_a_tree_given_up_is_never_billed_again(fake_psutil, no_gpu, monkeypatch):
    """Status on #3606: S's closed bucket arrives again after it was given up; A pays the engine's 900 ms, once."""
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a'})
    tm.merge_subprocess_metrics(_snapshot(100.0, 500.0, t1=(100.0, 0.0, 0.0, False), t2=(0.0, 500.0, 0.0, True)))
    _report(tm, monkeypatch)
    _lapse(tm, 2)
    tm.merge_subprocess_metrics(_snapshot(200.0, 500.0, t1=(200.0, 0.0, 0.0, False)))
    _report(tm, monkeypatch)

    # The late copy, then more of A's work
    tm.merge_subprocess_metrics(_snapshot(300.0, 500.0, t1=(300.0, 0.0, 0.0, False), t2=(0.0, 500.0, 0.0, True)))
    _report(tm, monkeypatch)
    assert 2 not in tm._orphans
    tm.merge_subprocess_metrics(_snapshot(400.0, 500.0, t1=(400.0, 0.0, 0.0, False)))
    _report(tm, monkeypatch)

    assert _cpu_shares(posts) == pytest.approx({'a': 0.9})


def test_a_tree_given_up_whose_windows_had_no_caller_is_charged_to_nobody(fake_psutil, no_gpu, monkeypatch):
    """R97: S runs alone for two windows and is never claimed; C, in a later window, pays only its own 100 ms."""
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'c'})
    tm.merge_subprocess_metrics(_snapshot(1000.0, 400.0, t2=(100.0, 400.0, 0.0, False)))
    _report(tm, monkeypatch)
    tm.merge_subprocess_metrics(_snapshot(2000.0, 400.0, t2=(200.0, 400.0, 0.0, True)))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == {}

    # S's grace lapses; C's request is the only one of the next window, with no CPU of S's in it
    bucket, arrived = tm._orphans[2]
    tm._orphans[2] = (bucket, arrived - task_metrics.CONST_ORPHAN_BUCKET_SECONDS - 1.0)
    tm.merge_subprocess_metrics(_snapshot(2100.0, 400.0, t1=(100.0, 0.0, 0.0, False)))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'c': 0.1})


def test_the_tasks_shared_cpu_tokens_keep_the_rate_each_share_was_posted_at(fake_psutil, no_gpu, monkeypatch):
    """1 s at 0.001 tokens/ms, then 1 s at 0.002: the callers were posted 3 tokens, and the task shows 3, not 4."""
    import sys

    tm, status, posts = _engine_metrics(fake_psutil, {1: 'a'})
    tm.merge_subprocess_metrics(_snapshot(1000.0, 0.0, t1=(100.0, 0.0, 0.0, False)))
    _report(tm, monkeypatch)
    rates = {**_TEST_BILLING_RATES, 'cpu_compute': 0.002}
    monkeypatch.setattr(sys.modules['ai.account'].account.get_billing_rates, 'return_value', rates)
    tm.merge_subprocess_metrics(_snapshot(2000.0, 0.0, t1=(200.0, 0.0, 0.0, False)))
    _report(tm, monkeypatch)

    assert _cpu_shares(posts) == pytest.approx({'a': 3.0})
    assert status.tokens.cpu_utilization == pytest.approx(3.0)


def test_a_late_open_copy_of_a_closed_tree_never_opens_it_again(fake_psutil, no_gpu, monkeypatch):
    """A snapshot built before tree 1 closed and sent after the closing one: A's split counts its final 500 ms once."""
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a', 2: 'b'})
    tm.merge_subprocess_metrics(_snapshot(1000.0, 0.0, t1=(500.0, 0.0, 0.0, True), t2=(500.0, 0.0, 0.0, False)))
    tm.merge_subprocess_metrics(_snapshot(1000.0, 0.0, t1=(300.0, 0.0, 0.0, False)))
    _report(tm, monkeypatch)

    assert 1 not in tm.traces
    assert _cpu_shares(posts) == pytest.approx({'a': 0.5, 'b': 0.5})


def test_a_closed_tree_is_forgotten_after_its_window(fake_psutil, no_gpu, monkeypatch):
    """The closed trees are remembered for CONST_CLOSED_TREE_SECONDS, not for the engine's life."""
    tm, _, _ = _engine_metrics(fake_psutil, {1: 'a', 2: 'a'})
    _clock(monkeypatch, 1000.0, 1000.0 + task_metrics.CONST_CLOSED_TREE_SECONDS)  # tree 1 closes, then tree 2
    tm.merge_subprocess_metrics(_snapshot(0.0, 0.0, t1=(0.0, 0.0, 0.0, True)))
    tm.merge_subprocess_metrics(_snapshot(0.0, 0.0, t2=(0.0, 0.0, 0.0, True)))

    assert tm._closed_trees == {2}


def test_a_report_walks_the_open_trees_once_whatever_the_number_of_controls(fake_psutil, no_gpu, monkeypatch):
    """The open trees are summed per control in one pass, not once per control."""
    owners = {n: f'c{n}' for n in range(1, 6)}
    tm, _, posts = _engine_metrics(fake_psutil, owners)
    tm.merge_subprocess_metrics(_snapshot(1000.0, 0.0, **{f't{n}': (100.0, 0.0, 0.0, n > 3) for n in owners}))
    walks = []

    class _Traces(dict):
        def values(self):
            walks.append(1)
            return super().values()

    tm.traces = _Traces(tm.traces)
    _report(tm, monkeypatch)

    assert len(walks) == 1
    assert _cpu_shares(posts) == pytest.approx({key: 0.2 for key in owners.values()})


def test_a_dip_in_the_childrens_total_is_never_counted_twice(fake_psutil, no_gpu, monkeypatch):
    """Children 1000 → 900 (a child between reads) → 1100: 1100 ms in all, not 1300."""
    tm, _, _ = _engine_metrics(fake_psutil, {}, shared=False)
    for children in (1000.0, 900.0, 1100.0):
        tm.merge_subprocess_metrics(_snapshot(0.0, children))
        _report(tm, monkeypatch)
    assert tm._owner_cpu_ms == pytest.approx(1100.0)


def test_usage_added_for_a_control_is_posted_at_the_next_report(fake_psutil, no_gpu, monkeypatch):
    """add_control_usage: converted at the rates, posted under the control with requests=0; an unknown control's is dropped."""
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a'})
    tm.merge_subprocess_metrics(_snapshot(0.0, 0.0, t1=(0.0, 0.0, 0.0, False)))
    assert tm.add_control_usage('a', timers={'gpu_compute': 100.0}) is True
    assert tm.add_control_usage('nobody', timers={'gpu_compute': 100.0}) is False  # dropped, and says so
    _report(tm, monkeypatch)

    assert ('a', {'tokens': 0.5}, 0) in posts  # 100 ms at 0.005 tokens/ms
    assert all(key != 'nobody' for key, _, _ in posts)
    posts.clear()
    _report(tm, monkeypatch)
    assert [p for p in posts if p[2] == 0] == []  # posted once


def test_usage_for_a_control_with_no_request_yet_is_booked_to_the_controls_attribution(
    fake_psutil, no_gpu, monkeypatch
):
    """R90: a listener's own-loop provider calls have no request on the engine; they are booked, not dropped."""
    tm, _, posts = _engine_metrics(fake_psutil, {}, shared=False)
    asked = []
    tm._attribute_control = lambda key: asked.append(key) or (_owned_by(key) if key == 'listener' else None)

    assert tm.add_control_usage('listener', timers={'gpu_compute': 100.0}) is True
    assert tm.add_control_usage('listener', timers={'gpu_compute': 100.0}) is True  # known from now on
    assert tm.add_control_usage('nobody', timers={'gpu_compute': 100.0}) is False  # not a control
    _report(tm, monkeypatch)

    assert asked == ['listener', 'nobody']
    assert posts == [('listener', {'tokens': 1.0}, 0)]  # 200 ms at 0.005 tokens/ms, under its own row


def test_a_shared_engines_status_shows_the_viewers_own_share(fake_psutil, no_gpu, monkeypatch):
    """R107: each control's status shows what it was charged (the GPU added for it, its CPU share), not the sum.

    A's tree also reports 200 ms of GPU from inside the engine: on a shared
    engine that charges nothing and shows nowhere. The 200 ms the server
    measured for A (add_control_usage) is charged, and shows on A alone.
    """
    tm, status, posts = _engine_metrics(fake_psutil, {1: 'a', 2: 'b'})
    snapshot = _snapshot(1000.0, 0.0, t1=(200.0, 0.0, 0.0, True), t2=(800.0, 0.0, 0.0, False))
    snapshot['traces']['1']['timers']['gpu_compute'] = 200.0  # reported in-process: charges nothing
    tm.merge_subprocess_metrics(snapshot)
    tm.add_control_usage('a', timers={'gpu_compute': 200.0})  # measured by the server: charged
    _report(tm, monkeypatch)

    assert [tokens for _, tokens, requests in posts if requests == 1] == [{}]
    a, b = tm.control_tokens('a'), tm.control_tokens('b')
    assert a['cpu_utilization'] == pytest.approx(0.2) and a['gpu_inference'] == pytest.approx(1.0)
    assert a['total'] == pytest.approx(1.2)
    assert b['cpu_utilization'] == pytest.approx(0.8) and b['gpu_inference'] == 0.0 and b['total'] == pytest.approx(0.8)
    assert status.tokens.cpu_utilization == pytest.approx(1.0)  # the engine's own view: the sum
    assert tm.control_tokens('nobody') is None


def test_a_share_whose_control_has_no_org_is_not_in_the_tasks_tokens(fake_psutil, no_gpu, monkeypatch):
    """R107, N2: the sink drops a share with no org to charge; the task's tokens and that control's status leave it out."""
    tm, status, _ = _engine_metrics(fake_psutil, {})
    tm.usage_sink = task_metrics.UsageSink(post=AsyncMock())
    orgless = task_metrics.TraceUsage(control_key='b', billing=SimpleNamespace(org_id='', user_id='u-b', team_id=''))
    tm._attribute = lambda trace_id: {1: _owned_by('a'), 2: orgless}.get(trace_id)
    tm.merge_subprocess_metrics(_snapshot(1000.0, 0.0, t1=(500.0, 0.0, 0.0, False), t2=(500.0, 0.0, 0.0, False)))
    _report(tm, monkeypatch)

    (pending,) = tm.usage_sink.pending.values()  # only A's share reached a row
    assert pending['row']['user_id'] == 'user-a' and pending['amount'] == pytest.approx(0.5)
    assert status.tokens.cpu_utilization == pytest.approx(0.5)  # B's 0.5 was charged to nobody
    assert tm.control_tokens('b')['total'] == 0.0


def test_a_control_that_released_the_engine_is_forgotten_once_its_usage_is_posted(fake_psutil, no_gpu, monkeypatch):
    """A long-lived shared engine keeps no entry per caller it ever served; a control still holding it keeps its own."""
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a', 2: 'b', 3: 'a'})
    tm.merge_subprocess_metrics(_snapshot(1000.0, 0.0, t1=(500.0, 0.0, 0.0, False), t2=(500.0, 0.0, 0.0, True)))
    tm.release_control('a')  # its tree 1 is still open
    tm.release_control('b')  # its tree closed; its last window is not split yet
    tm.add_control_usage('b', timers={'gpu_compute': 100.0})
    _report(tm, monkeypatch)

    assert set(tm._controls) == {'a'}  # B's share and added usage are posted, then B goes; A's tree is open
    assert _cpu_shares(posts) == pytest.approx({'a': 0.5, 'b': 0.5 + 0.5})
    tm.merge_subprocess_metrics(_snapshot(1500.0, 0.0, t1=(700.0, 0.0, 0.0, True)))
    _report(tm, monkeypatch)
    assert tm._controls == {}

    # A claim that lands late for a control that ended is posted, and its entry goes with the next report
    tm.merge_subprocess_metrics(_snapshot(1500.0, 0.0, t3=(10.0, 0.0, 0.0, True)))
    assert 'a' in tm._controls and tm._controls['a'].ended
    _report(tm, monkeypatch)
    assert tm._controls == {}


def test_a_control_that_holds_the_engine_again_keeps_its_entry(fake_psutil, no_gpu, monkeypatch):
    tm, _, _ = _engine_metrics(fake_psutil, {1: 'a'})
    tm.merge_subprocess_metrics(_snapshot(1000.0, 0.0, t1=(500.0, 0.0, 0.0, True)))
    tm.release_control('a')
    tm.hold_control('a')
    _report(tm, monkeypatch)

    assert set(tm._controls) == {'a'} and tm.control_tokens('a')['cpu_utilization'] == pytest.approx(1.0)


def test_a_share_posted_with_no_request_leaves_the_request_count_alone():
    sink = task_metrics.UsageSink(post=AsyncMock())
    usage = _owned_by('a')
    sink.post(usage, {'tokens': 1.0})
    sink.post(usage, {'tokens': 2.0}, requests=0)
    (pending,) = sink.pending.values()
    assert pending['amount'] == pytest.approx(3.0) and pending['request_count'] == 1


def test_every_controls_share_is_read_after_the_final_report(fake_psutil, no_gpu, monkeypatch):
    """R234: once stop_monitoring's final report is through, all_control_tokens holds each control's last share."""
    tm, _, _ = _engine_metrics(fake_psutil, {1: 'a', 2: 'b'})
    tm.merge_subprocess_metrics(_snapshot(1000.0, 0.0, t1=(200.0, 0.0, 0.0, True), t2=(800.0, 0.0, 0.0, False)))
    monkeypatch.setattr(sys.modules['ai.account'].account, 'apply_debit', AsyncMock(return_value=True))
    asyncio.run(tm.stop_monitoring())

    shares = tm.all_control_tokens()
    assert set(shares) == {'a', 'b'} and shares['a'] == tm.control_tokens('a')
    assert shares['a']['cpu_utilization'] == pytest.approx(0.2) and shares['b']['cpu_utilization'] == pytest.approx(0.8)


# ---------------------------------------------------------------------------
# A per-trace child figure moves no charge: it comes from inside the engine
# process, where node code can post any figure on any trace
# ---------------------------------------------------------------------------


def _three_callers(fake_psutil, monkeypatch, child):
    """Two windows of A, B and C on a shared engine, A's trace posting ``child`` ms of child CPU: each window's shares.

    The first window (900 ms busy + 300 ms children) splits by thread CPU
    100:200:300; the second (600 + 200, no new thread CPU) by hold time 1:3.
    """
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a', 2: 'b', 3: 'c'})
    tm.merge_subprocess_metrics(
        _snapshot(900.0, 300.0, t1=(100.0, child, 0.0, False), t2=(200.0, 0.0, 0.0, False), t3=(300.0, 0.0, 0.0, False))
    )
    _report(tm, monkeypatch)
    first = _cpu_shares(posts)
    posts.clear()

    tm.merge_subprocess_metrics(
        _snapshot(
            1500.0,
            500.0,
            t1=(100.0, 2 * child, 1000.0, False),
            t2=(200.0, 0.0, 3000.0, False),
            t3=(300.0, 0.0, 0.0, True),
        )
    )
    _report(tm, monkeypatch)
    return first, _cpu_shares(posts)


@pytest.mark.parametrize('forged', [1e9, -1e9])
def test_a_child_figure_forged_on_a_requests_own_trace_moves_no_charge(fake_psutil, no_gpu, monkeypatch, forged):
    """A's node posts any child CPU on its own trace: A, B and C each pay exactly what they pay with none."""
    honest = _three_callers(fake_psutil, monkeypatch, 0.0)
    assert honest[0] == pytest.approx({'a': 0.2, 'b': 0.4, 'c': 0.6})
    assert honest[1] == pytest.approx({'a': 0.2, 'b': 0.6})

    first, second = _three_callers(fake_psutil, monkeypatch, forged)
    assert first == pytest.approx(honest[0])
    assert second == pytest.approx(honest[1])


@pytest.mark.parametrize('forged', [0.0, 1e9], ids=['honest', 'forged'])
def test_a_child_figure_forged_on_another_callers_trace_moves_no_charge(fake_psutil, no_gpu, monkeypatch, forged):
    """A's node adds child CPU to B's trace and to X's tree before X's claim lands: nobody's charge moves.

    Trace ids are sequential, so a node can name another caller's. 1.2 s
    split 1:1:2 (X's 600 ms reserved, posted when its claim lands), then
    0.6 s split 1:2, the same with the forged figures as without.
    """
    owners = {1: 'a', 2: 'b'}
    tm, _, posts = _engine_metrics(fake_psutil, owners)
    tm.merge_subprocess_metrics(
        _snapshot(
            1000.0,
            200.0,
            t1=(100.0, 0.0, 0.0, False),
            t2=(100.0, forged, 0.0, False),
            t4=(200.0, forged, 0.0, False),
        )
    )
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'a': 0.3, 'b': 0.3})
    posts.clear()

    owners[4] = 'x'  # X's claim lands with its closed tree
    tm.merge_subprocess_metrics(
        _snapshot(
            1400.0,
            400.0,
            t1=(200.0, 0.0, 0.0, False),
            t2=(300.0, 2 * forged, 0.0, False),
            t4=(200.0, 2 * forged, 0.0, True),
        )
    )
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'a': 0.2, 'b': 0.4, 'x': 0.6})


@pytest.mark.parametrize(
    'children',
    [(0.0, 0.0, 0.0), (1e9, 0.0, 0.0), (0.0, 2500.0, 7000.0), (1e12, 1e12, 1e12), (-5000.0, 0.0, 1e6)],
)
def test_a_windows_charges_total_the_engines_busy_and_children_cpu_whatever_the_child_figures_say(
    fake_psutil, no_gpu, monkeypatch, children
):
    """1234.5 ms busy + 678.9 ms children: the shares total 1913.4 ms, split 100:250:400 by thread CPU, whatever each trace's child says."""
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a', 2: 'b', 3: 'c'})
    one, two, three = children
    tm.merge_subprocess_metrics(
        _snapshot(1234.5, 678.9, t1=(100.0, one, 0.0, False), t2=(250.0, two, 0.0, True), t3=(400.0, three, 0.0, False))
    )
    _report(tm, monkeypatch)

    shares = _cpu_shares(posts)
    assert sum(shares.values()) == pytest.approx((1234.5 + 678.9) * 0.001)
    assert shares == pytest.approx(
        {key: 1.9134 * weight / 750.0 for key, weight in (('a', 100.0), ('b', 250.0), ('c', 400.0))}
    )


def test_an_unclaimed_trees_reserved_share_takes_the_childrens_cpu_by_its_weight(fake_psutil, no_gpu, monkeypatch):
    """A 100 ms and X's unclaimed tree 300 ms of thread CPU, of 600 ms busy + 400 ms children: A pays 250, X's 750 is reserved.

    X's tree posts 400 ms, then 9e8, as its child CPU: neither moves its
    reserved share, which is posted to X when its claim lands.
    """
    owners = {1: 'a'}
    tm, _, posts = _engine_metrics(fake_psutil, owners)
    tm.merge_subprocess_metrics(_snapshot(600.0, 400.0, t1=(100.0, 0.0, 0.0, False), t2=(300.0, 400.0, 0.0, False)))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'a': 0.25})
    assert tm._reserved == pytest.approx({2: 750.0})
    posts.clear()

    owners[2] = 'x'  # the claim lands with the closed tree, its child figure forged up
    tm.merge_subprocess_metrics(_snapshot(600.0, 400.0, t1=(100.0, 0.0, 0.0, False), t2=(300.0, 9e8, 0.0, True)))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'x': 0.75})
    assert tm._reserved == {} and tm._weighed == {}


@pytest.mark.parametrize('beside_co_tree', [False, True], ids=['alone', 'beside_a_co_tree'])
def test_a_tree_given_up_splits_its_reserved_share_with_no_child_term(fake_psutil, no_gpu, monkeypatch, beside_co_tree):
    """S (never claimed) posts 9e8 ms of child CPU; it holds its weight's share of busy + children, nothing more.

    Alone with A (100) and B (300): S's 200 of 1.2 s holds 400 ms, given up
    to A and B 1:3. Beside X's tree (200, claimed after the report) of 1.6 s,
    S's 400 ms goes to A, B and X 1:3:2, X's part with its own reserved 400.
    """
    owners = {1: 'a', 2: 'b'}
    tm, _, posts = _engine_metrics(fake_psutil, owners)
    traces = {'t1': (100.0, 0.0, 0.0, True), 't2': (300.0, 0.0, 0.0, True), 't3': (200.0, 9e8, 0.0, True)}
    busy = 800.0
    if beside_co_tree:
        traces['t4'] = (200.0, 9e8, 0.0, True)
        busy = 1200.0
    tm.merge_subprocess_metrics(_snapshot(busy, 400.0, **traces))
    _report(tm, monkeypatch)
    assert _cpu_shares(posts) == pytest.approx({'a': 0.2, 'b': 0.6})
    assert tm._reserved[3] == pytest.approx(400.0)

    owners[4] = 'x'
    _lapse(tm, 3)
    tm.merge_subprocess_metrics(_snapshot(busy, 400.0))
    _report(tm, monkeypatch)
    if beside_co_tree:
        expected = {'a': 0.2 + 0.4 / 6, 'b': 0.6 + 0.4 / 2, 'x': 0.4 + 0.4 / 3}
    else:
        expected = {'a': 0.2 + 0.1, 'b': 0.6 + 0.3}
    assert _cpu_shares(posts) == pytest.approx(expected)
    assert tm._reserved == {} and tm._held == {} and tm._owed == {} and tm._windows == {}


def test_a_private_engines_owner_pays_busy_and_children_whatever_the_child_figures_say(
    fake_psutil, no_gpu, monkeypatch
):
    """The owner path is unchanged: busy + children on the owner's line (2.5 s, then 4 s in all), no shares, forged figures or not."""
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a'}, shared=False)
    tm.merge_subprocess_metrics(_snapshot(2000.0, 500.0, t1=(100.0, 9e8, 0.0, False), t2=(0.0, 9e8, 0.0, True)))
    debit = _report(tm, monkeypatch)
    lines = {call.kwargs['description']: call.kwargs['amount'] for call in debit.await_args_list}
    assert lines['cpu_utilization'] == pytest.approx(2.5)

    tm.merge_subprocess_metrics(_snapshot(3000.0, 1000.0, t1=(200.0, 2e9, 0.0, True)))
    debit = _report(tm, monkeypatch)
    lines = {call.kwargs['description']: call.kwargs['amount'] for call in debit.await_args_list}
    assert lines['cpu_utilization'] == pytest.approx(4.0)
    assert tm._owner_cpu_ms == pytest.approx(4000.0)
    assert _cpu_shares(posts) == {}


# ---------------------------------------------------------------------------
# A request's own priced figures charge nothing on a shared engine: they come
# from inside the engine process, where node code can post any figure on any
# trace (until R190 v3's server-measured allow-list)
# ---------------------------------------------------------------------------

#: A priced figure a tree's bucket can carry: (bucket half, name, posted resource, owner's line, value, rate)
_PRICED_FIGURES = [
    ('timers', 'gpu_compute', 'tokens', 'gpu_inference', 400.0, 0.005),
    ('timers', 'gpu_memory', 'tokens', 'gpu_memory', 2.0, 2.0),
    ('timers', 'hold_time', 'hold_time', 'hold_time', 1500.0, 0.001),
    ('counters', 'bytes_in', 'bytes_in', 'bytes_in', 1000, 0.001),
    ('counters', 'llm_tokens', 'llm_tokens', 'llm_tokens', 100, 0.01),
    ('timers', 'custom_ms', 'custom_ms', 'custom_ms', 1000.0, 0.001),
]


def _with_rate_rows(monkeypatch):
    """The test rates plus a rate row for bytes in, a custom counter and a custom timer."""
    rates = {**_TEST_BILLING_RATES, 'bytes_in': 0.001, 'llm_tokens': 0.01, 'custom_ms': 0.001}
    monkeypatch.setattr(sys.modules['ai.account'].account.get_billing_rates, 'return_value', rates)


@pytest.mark.parametrize('on', ['1', '2'], ids=['own_trace', 'another_callers_trace'])
@pytest.mark.parametrize(
    ('half', 'name', 'resource', 'line', 'value', 'rate'), _PRICED_FIGURES, ids=[f[1] for f in _PRICED_FIGURES]
)
def test_a_priced_figure_a_node_posts_on_any_trace_charges_nobody_on_a_shared_engine(
    fake_psutil, no_gpu, monkeypatch, half, name, resource, line, value, rate, on
):
    """A's node posts a priced figure (a million times over) on its own trace or on B's: nobody is charged for it.

    Both closed trees post 0 tokens (no row), neither control's status nor
    the task's shows it, and the CPU split is A and B 0.5 each, as without it.
    """
    _with_rate_rows(monkeypatch)
    tm, status, posts = _engine_metrics(fake_psutil, {1: 'a', 2: 'b'})
    snapshot = _snapshot(1000.0, 0.0, t1=(500.0, 0.0, 0.0, True), t2=(500.0, 0.0, 0.0, True))
    snapshot[half][name] = value * 1e6  # the engine's total too, as the engine sums its trees
    snapshot['traces'][on][half][name] = value * 1e6
    tm.merge_subprocess_metrics(snapshot)
    _report(tm, monkeypatch)

    assert [tokens for _, tokens, requests in posts if requests == 1] == [{}, {}]
    assert _cpu_shares(posts) == pytest.approx({'a': 0.5, 'b': 0.5})
    assert _posted_tokens(posts) == pytest.approx(1.0)  # the CPU split alone
    for key in ('a', 'b'):
        shown = tm.control_tokens(key)
        assert (shown['gpu_inference'], shown['gpu_memory'], shown['custom']) == (0.0, 0.0, {})
        assert shown['total'] == pytest.approx(0.5)
    assert (status.tokens.gpu_inference, status.tokens.gpu_memory, status.tokens.custom) == (0.0, 0.0, {})

    # tokens_for, the per-tree conversion, says the same
    usage = _owned_by('a')
    getattr(usage, half)[name] = value
    assert tm.tokens_for(usage) == {}


@pytest.mark.parametrize(
    ('half', 'name', 'resource', 'line', 'value', 'rate'), _PRICED_FIGURES, ids=[f[1] for f in _PRICED_FIGURES]
)
def test_a_private_engine_still_charges_a_requests_figures_and_its_owners_lines_are_unchanged(
    fake_psutil, no_gpu, monkeypatch, half, name, resource, line, value, rate
):
    """The same figure on a private engine: A's row is charged it, and the owner's line is the engine's total less A's part.

    The engine counted twice A's figure (A's request and work of its own):
    A's row takes A's part, the owner's line the other half, and the owner's
    CPU line is its 2.5 s as ever.
    """
    _with_rate_rows(monkeypatch)
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a'}, shared=False)
    snapshot = _snapshot(2000.0, 500.0, t1=(500.0, 0.0, 0.0, True))
    snapshot[half][name] = 2 * value
    snapshot['traces']['1'][half][name] = value
    tm.merge_subprocess_metrics(snapshot)
    debit = _report(tm, monkeypatch)

    (request,) = [tokens for _, tokens, requests in posts if requests == 1]
    assert request == pytest.approx({resource: value * rate})
    lines = {call.kwargs['description']: call.kwargs['amount'] for call in debit.await_args_list}
    assert lines == pytest.approx({'cpu_utilization': 2.5, line: value * rate})
    assert _cpu_shares(posts) == {}

    usage = _owned_by('a')
    getattr(usage, half)[name] = value
    assert tm.tokens_for(usage) == pytest.approx({resource: value * rate})


def test_the_shared_cpu_split_is_the_same_with_or_without_the_requests_priced_figures(fake_psutil, no_gpu, monkeypatch):
    """Every priced figure at once on A's and B's trees: the shared engine's CPU split is A 0.3, B 0.9 either way."""
    _with_rate_rows(monkeypatch)
    shares = []
    for priced in (False, True):
        tm, _, posts = _engine_metrics(fake_psutil, {1: 'a', 2: 'b'})
        snapshot = _snapshot(900.0, 300.0, t1=(100.0, 0.0, 0.0, True), t2=(300.0, 0.0, 0.0, False))
        if priced:
            for half, name, _resource, _line, value, _rate in _PRICED_FIGURES:
                for trace in ('1', '2'):
                    snapshot['traces'][trace][half][name] = value
        tm.merge_subprocess_metrics(snapshot)
        _report(tm, monkeypatch)
        shares.append(_cpu_shares(posts))
        assert _posted_tokens(posts) == pytest.approx(1.2)

    assert shares[0] == pytest.approx({'a': 0.3, 'b': 0.9}) and shares[1] == pytest.approx(shares[0])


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


def test_tokens_for_rounds_each_metric_and_drops_one_that_rounds_to_nothing(fake_psutil, no_gpu, mock_billing_rates):
    """0.008 ms of GPU is 0.00004 tokens: rounded to 4 places it is nothing, so no 'tokens' entry; the hold is kept."""
    tm, _ = _make_metrics(fake_psutil)
    usage = _usage(1)
    usage.timers = {'gpu_compute': 0.008, 'hold_time': 1000.0}
    assert tm.tokens_for(usage) == {'hold_time': 1.0}


def test_a_shared_engine_shows_none_of_what_rounded_to_no_charge(fake_psutil, no_gpu, monkeypatch):
    """2,500 requests at 0.00004 GPU tokens (and 0.00004 held) each: each charge rounds to 0, so 0 is posted and 0 shown.

    Unrounded, the control and the task would show 0.1 of GPU and 0.1 held that nobody was charged.
    """
    tm, status, posts = _engine_metrics(fake_psutil, {n: 'a' for n in range(1, 2501)})
    # 0.008 ms at 0.005 tokens/ms, and 0.04 ms held at 0.001 tokens/ms: 0.00004 tokens each
    tm.merge_subprocess_metrics(_gpu_requests(2500, 0.008, 0.04))
    _report(tm, monkeypatch)

    assert _posted_tokens(posts) == 0.0
    a = tm.control_tokens('a')
    assert (a['gpu_inference'], a['custom'], a['total']) == (0.0, {}, 0.0)
    assert (status.tokens.gpu_inference, status.tokens.custom, status.tokens.total) == (0.0, {}, 0.0)


def test_a_shared_engine_posts_none_of_its_requests_rounded_charges_and_shows_none(fake_psutil, no_gpu, monkeypatch):
    """2,500 requests at 0.00016 GPU tokens each, reported from inside the engine: a shared engine posts 0 and shows 0.

    The rounding still applies where a request's figures charge: on a
    private engine each caller's row is posted 0.0002, 0.5 in all, not the
    unrounded 0.4.
    """
    tm, status, posts = _engine_metrics(fake_psutil, {n: 'a' for n in range(1, 2501)})
    tm.merge_subprocess_metrics(_gpu_requests(2500, 0.032))  # 0.032 ms at 0.005 tokens/ms
    _report(tm, monkeypatch)

    assert _posted_tokens(posts) == 0.0
    a = tm.control_tokens('a')
    assert a['gpu_inference'] == 0.0 and a['total'] == 0.0
    assert status.tokens.gpu_inference == 0.0 and status.tokens.total == 0.0

    tm, _, posts = _engine_metrics(fake_psutil, {n: 'a' for n in range(1, 2501)}, shared=False)
    tm.merge_subprocess_metrics(_gpu_requests(2500, 0.032))
    assert _posted_tokens(posts) == pytest.approx(0.5)


def test_a_shared_engine_shows_a_metered_name_as_posted_under_its_own_resource(fake_psutil, no_gpu, monkeypatch):
    """A request's own hold and GPU post nothing on a shared engine and show nowhere.

    The same figures added for its control (measured by the server) post
    under 'tokens' and 'hold_time' and show under their fields, on the
    control and on the task, as posted.
    """
    tm, status, posts = _engine_metrics(fake_psutil, {1: 'a'})
    snapshot = _snapshot(0.0, 0.0)
    snapshot['traces'] = {'1': {'timers': {'gpu_compute': 200.0, 'hold_time': 1500.0}, 'counters': {}, 'closed': True}}
    tm.merge_subprocess_metrics(snapshot)

    assert posts == [('a', {}, 1)]
    a = tm.control_tokens('a')
    assert (a['gpu_inference'], a['custom'], a['total']) == (0.0, {}, 0.0)
    assert (status.tokens.gpu_inference, status.tokens.custom, status.tokens.total) == (0.0, {}, 0.0)

    tm.add_control_usage('a', timers={'gpu_compute': 200.0, 'hold_time': 1500.0})
    _report(tm, monkeypatch)
    assert ('a', {'tokens': 1.0, 'hold_time': 1.5}, 0) in posts
    a = tm.control_tokens('a')
    assert (a['gpu_inference'], a['custom'], a['total']) == (1.0, {'hold_time': 1.5}, 2.5)
    assert (status.tokens.gpu_inference, status.tokens.custom, status.tokens.total) == (1.0, {'hold_time': 1.5}, 2.5)


def test_a_new_monitoring_session_starts_with_no_posted_totals(fake_psutil, no_gpu, monkeypatch):
    """R235: the posted totals a shared engine's status shows belong to their session: a new monitoring session
    starts at nothing, and a start on a monitor still running changes nothing.
    """
    import contextlib

    tm, status, posts = _engine_metrics(fake_psutil, {1: 'a'})
    tm.merge_subprocess_metrics(_snapshot(0.0, 0.0, t1=(0.0, 0.0, 0.0, False)))
    tm.add_control_usage('a', timers={'gpu_compute': 200.0, 'hold_time': 1500.0})
    _report(tm, monkeypatch)
    assert tm._posted_fields == {'gpu_inference': 1.0} and tm._posted_custom == {'hold_time': 1.5}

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


def test_usage_added_for_a_control_shows_what_was_posted(fake_psutil, no_gpu, monkeypatch):
    """add_control_usage takes the same conversion: 0.008 ms of GPU posts nothing and shows nothing; 100 ms posts 0.5."""
    tm, status, posts = _engine_metrics(fake_psutil, {1: 'a'})
    tm.merge_subprocess_metrics(_snapshot(0.0, 0.0, t1=(0.0, 0.0, 0.0, False)))
    tm.add_control_usage('a', timers={'gpu_compute': 0.008})
    _report(tm, monkeypatch)
    assert _posted_tokens(posts) == 0.0 and tm.control_tokens('a')['gpu_inference'] == 0.0

    tm.add_control_usage('a', timers={'gpu_compute': 100.0})
    _report(tm, monkeypatch)
    assert ('a', {'tokens': 0.5}, 0) in posts
    assert tm.control_tokens('a')['gpu_inference'] == pytest.approx(0.5)
    assert status.tokens.gpu_inference == pytest.approx(0.5)


def test_a_private_engine_shows_the_gpu_its_owner_is_debited(fake_psutil, no_gpu, monkeypatch):
    """The same 2,500 requests on a private engine: their rows carry 0, the owner's GPU line the 0.1, and the task shows that 0.1."""
    tm, status, posts = _engine_metrics(fake_psutil, {n: 'a' for n in range(1, 2501)}, shared=False)
    tm.merge_subprocess_metrics(_gpu_requests(2500, 0.008))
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


def test_cpu_in_an_unlinked_child_puts_a_health_line_on_the_ops_stream(fake_psutil, no_gpu, monkeypatch):
    """5 s of children's CPU with only 0.2 s measured on the request's thread: measured 0.04."""
    tm, _, _ = _engine_metrics(fake_psutil, {1: 'a'})
    lines = _ops_lines(tm)
    tm.merge_subprocess_metrics(_snapshot(300.0, 5000.0, t1=(200.0, 0.0, 9000.0, False)))
    _report(tm, monkeypatch)

    assert lines == [('cpu_measured', {'engineCpuMs': 5300.0, 'measuredMs': 200.0, 'measured': 0.038})]


def test_a_private_engine_sends_the_health_line_too(fake_psutil, no_gpu, monkeypatch):
    tm, _, _ = _engine_metrics(fake_psutil, {1: 'a'}, shared=False)
    lines = _ops_lines(tm)
    tm.merge_subprocess_metrics(_snapshot(2000.0, 0.0, t1=(100.0, 0.0, 0.0, False)))
    _report(tm, monkeypatch)

    assert [kind for kind, _ in lines] == ['cpu_measured']


def test_no_health_line_when_the_requests_measured_most_of_the_cpu(fake_psutil, no_gpu, monkeypatch):
    """A linked child counts as measured: 0.5 s thread + 3 s child of 4 s is 0.875."""
    tm, _, _ = _engine_metrics(fake_psutil, {1: 'a'})
    lines = _ops_lines(tm)
    tm.merge_subprocess_metrics(_snapshot(1000.0, 3000.0, t1=(500.0, 3000.0, 0.0, False)))
    _report(tm, monkeypatch)

    assert lines == []


def test_no_health_line_for_an_engine_that_used_under_a_second(fake_psutil, no_gpu, monkeypatch):
    tm, _, _ = _engine_metrics(fake_psutil, {})
    lines = _ops_lines(tm)
    tm.merge_subprocess_metrics(_snapshot(900.0, 0.0))
    _report(tm, monkeypatch)

    assert lines == []


def test_a_health_line_goes_out_once_per_report(fake_psutil, no_gpu, monkeypatch):
    tm, _, _ = _engine_metrics(fake_psutil, {})
    lines = _ops_lines(tm)
    tm.merge_subprocess_metrics(_snapshot(2000.0, 0.0))
    _report(tm, monkeypatch)
    _report(tm, monkeypatch)  # no CPU since the last report

    assert len(lines) == 1


def _with_unheld(snapshot, unheld_ms):
    """A snapshot whose engine block also carries the busy CPU counted while no request held a pipe."""
    snapshot['engine']['unheld_busy_ms'] = unheld_ms
    return snapshot


def test_a_busy_window_open_with_no_request_pipe_held_puts_a_line_on_the_ops_stream(fake_psutil, no_gpu, monkeypatch):
    """R106: 400 ms counted busy while the engine held no pipe for a request: a pipe nobody put back."""
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a'})
    lines = _ops_lines(tm)
    tm.merge_subprocess_metrics(_with_unheld(_snapshot(1000.0, 0.0, t1=(900.0, 0.0, 0.0, False)), 400.0))
    _report(tm, monkeypatch)

    assert lines == [('cpu_busy_unheld', {'unheldBusyMs': 400.0, 'engineCpuMs': 1000.0})]
    assert _cpu_shares(posts) == pytest.approx({'a': 1.0})  # a diagnostic: the billing is unchanged

    tm.merge_subprocess_metrics(_with_unheld(_snapshot(1500.0, 0.0, t1=(1400.0, 0.0, 0.0, False)), 400.0))
    _report(tm, monkeypatch)
    assert len(lines) == 1  # nothing more counted with no pipe held: no second line


def test_no_busy_window_line_on_an_engine_that_takes_pipes_of_its_own(fake_psutil, no_gpu, monkeypatch):
    """A listener's or a scan's engine holds pipes no request holds: its own work, not a pipe left out."""
    tm, _, _ = _engine_metrics(fake_psutil, {}, shared=False)
    tm._own_pipes = True
    lines = _ops_lines(tm)
    tm.merge_subprocess_metrics(_with_unheld(_snapshot(900.0, 0.0), 800.0))
    _report(tm, monkeypatch)

    assert lines == []


def test_busy_cpu_with_no_request_pipe_held_while_starting_up_puts_no_line(fake_psutil, no_gpu, monkeypatch):
    """What the engine counted before its CPU's starting point is startup: taken as seen, never judged."""
    tm, _, _ = _engine_metrics(fake_psutil, {}, start=False)
    lines = _ops_lines(tm)
    tm.merge_subprocess_metrics(_with_unheld(_snapshot(0.0, 0.0), 500.0))
    tm.set_service_up(True)
    tm.merge_subprocess_metrics(_with_unheld(_snapshot(0.0, 0.0), 500.0))
    tm.merge_subprocess_metrics(_with_unheld(_snapshot(900.0, 0.0), 550.0))
    _report(tm, monkeypatch)

    assert lines == []  # 50 ms since the starting point: under the line's floor


def test_a_failed_health_line_is_logged_and_the_report_still_bills(fake_psutil, no_gpu, monkeypatch):
    tm, _, _ = _engine_metrics(fake_psutil, {}, shared=False)
    logged = []
    monkeypatch.setattr(task_metrics, 'error', logged.append)

    async def ops(kind, body):
        raise RuntimeError('ops stream down')

    tm._ops = ops
    tm.merge_subprocess_metrics(_snapshot(2000.0, 0.0))
    debit = _report(tm, monkeypatch)

    assert any('health line' in line for line in logged)
    lines = {call.kwargs['description']: call.kwargs['amount'] for call in debit.await_args_list}
    assert lines['cpu_utilization'] == pytest.approx(2.0)


# ---------------------------------------------------------------------------
# Startup: the engine's CPU starts from the first figures once the pipeline is up
# ---------------------------------------------------------------------------


def test_startup_cpu_is_never_charged_to_a_private_engines_owner(fake_psutil, no_gpu, monkeypatch):
    """5 s of children's CPU while starting up, 1 s more before the first object: the owner pays only the 2.5 s after."""
    tm, _, _ = _engine_metrics(fake_psutil, {}, shared=False, start=False)
    tm.merge_subprocess_metrics(_snapshot(0.0, 5000.0))  # models loading, a dependency installing
    _report(tm, monkeypatch)  # a report while the pipeline is still starting
    assert tm._owner_cpu_ms == 0.0

    tm.set_service_up(True)
    tm.merge_subprocess_metrics(_snapshot(0.0, 6000.0))  # the first object's starting snapshot
    tm.merge_subprocess_metrics(_snapshot(2000.0, 6500.0))
    debit = _report(tm, monkeypatch)

    lines = {call.kwargs['description']: call.kwargs['amount'] for call in debit.await_args_list}
    assert lines['cpu_utilization'] == pytest.approx(2.5)


def test_startup_cpu_is_never_split_among_a_shared_engines_callers(fake_psutil, no_gpu, monkeypatch):
    """The same on a shared engine: A's share is the 1 s the engine used after the pipeline came up."""
    tm, _, posts = _engine_metrics(fake_psutil, {1: 'a'}, start=False)
    tm.merge_subprocess_metrics(_snapshot(0.0, 5000.0))
    tm.set_service_up(True)
    tm.merge_subprocess_metrics(_snapshot(0.0, 5000.0))
    tm.merge_subprocess_metrics(_snapshot(1000.0, 5000.0, t1=(500.0, 0.0, 0.0, False)))
    _report(tm, monkeypatch)

    assert _cpu_shares(posts) == pytest.approx({'a': 1.0})


@pytest.mark.parametrize('shared', [False, True])
def test_an_engine_whose_pipeline_never_came_up_is_charged_nothing(fake_psutil, no_gpu, monkeypatch, shared):
    """A startup that fails: its final snapshot's CPU is all startup, charged to nobody, with no health line."""
    tm, _, posts = _engine_metrics(fake_psutil, {}, shared=shared, start=False)
    lines = _ops_lines(tm)
    tm.merge_subprocess_metrics(_snapshot(300.0, 5000.0))
    debit = _report(tm, monkeypatch)

    assert tm._owner_cpu_ms == 0.0 and _cpu_shares(posts) == {} and lines == []
    debits = {call.kwargs['description']: call.kwargs['amount'] for call in debit.await_args_list}
    assert debits.get('cpu_utilization', 0.0) == 0.0


def test_the_report_after_the_pipeline_went_down_charges_what_it_used_while_up(fake_psutil, no_gpu, monkeypatch):
    """The final snapshot comes after the pipeline goes down: the CPU since the last report is still charged."""
    tm, _, _ = _engine_metrics(fake_psutil, {}, shared=False, start=False)
    tm.set_service_up(True)
    tm.merge_subprocess_metrics(_snapshot(0.0, 1000.0))  # starting snapshot: 1 s of startup
    tm.merge_subprocess_metrics(_snapshot(1000.0, 1000.0))
    tm.set_service_up(False)
    tm.merge_subprocess_metrics(_snapshot(1500.0, 1200.0))  # the final snapshot
    debit = _report(tm, monkeypatch)

    lines = {call.kwargs['description']: call.kwargs['amount'] for call in debit.await_args_list}
    assert lines['cpu_utilization'] == pytest.approx(1.7)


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


def _make_sampled(fake_psutil, sampler, sample_interval=1.0):
    """Build a TaskMetrics fed by a sampler instead of a pid."""
    status = make_status()
    tm = task_metrics.TaskMetrics(task_status=status, sample_interval=sample_interval, sampler=sampler)
    return tm, status


@pytest.mark.parametrize('kwargs', [{}, {'pid': 1, 'sampler': _Sampler([])}])
def test_init_needs_exactly_one_of_pid_and_sampler(fake_psutil, no_gpu, kwargs):
    """Neither or both is a programming error, not a silent zero."""
    with pytest.raises(ValueError, match='exactly one'):
        task_metrics.TaskMetrics(task_status=make_status(), **kwargs)


def test_sampler_never_touches_psutil_process(fake_psutil, no_gpu):
    """With a sampler there is no local process to open."""
    tm, _ = _make_sampled(fake_psutil, _Sampler([]))
    fake_psutil.Process.assert_not_called()
    assert tm._process is None and tm.pid is None


def test_sampler_sets_its_own_minimum_interval(fake_psutil, no_gpu):
    """A docker stats call takes about a second, so the interval is not shorter."""
    tm, _ = _make_sampled(fake_psutil, _Sampler([], min_interval=1.0), sample_interval=0.25)
    assert tm.sample_interval == 1.0


def test_sampler_reading_is_recorded_like_psutil(fake_psutil, no_gpu):
    """CPU is normalized by core count (4 in the fixture), memory becomes MB, raw CPU is kept for billing."""
    tm, status = _make_sampled(fake_psutil, _Sampler([]))
    tm._apply_sampler_reading((150.0, 512 * 1024 * 1024))
    assert status.metrics.cpu_percent == pytest.approx(37.5)
    assert status.metrics.cpu_memory_mb == pytest.approx(512.0)
    assert tm._cpu_percent_raw == pytest.approx(150.0)


def test_sampler_reading_none_keeps_the_last_values(fake_psutil, no_gpu):
    """A failed reading does not zero the gauges."""
    tm, status = _make_sampled(fake_psutil, _Sampler([]))
    tm._apply_sampler_reading((40.0, 1024 * 1024))
    tm._apply_sampler_reading(None)
    assert status.metrics.cpu_percent == pytest.approx(10.0)
    assert status.metrics.cpu_memory_mb == pytest.approx(1.0)


def test_sampler_gpu_half_reads_zero(monkeypatch, fake_psutil):
    """No local PID: nothing to match against NVML's processes, even with a GPU present."""
    fake_nvml = MagicMock()
    fake_nvml.nvmlDeviceGetCount.return_value = 1
    monkeypatch.setitem(sys.modules, 'pynvml', fake_nvml)
    tm, status = _make_sampled(fake_psutil, _Sampler([]))
    status.metrics.gpu_memory_mb = 99.0
    tm._sample_gpu()
    assert status.metrics.gpu_memory_mb == 0.0
    fake_nvml.nvmlDeviceGetComputeRunningProcesses.assert_not_called()


async def test_monitoring_loop_reads_the_sampler(fake_psutil, no_gpu):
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


async def test_monitoring_loop_bills_nothing_without_a_reading(fake_psutil, no_gpu):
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


async def test_monitoring_loop_counts_the_time_a_reading_takes(fake_psutil, no_gpu, monkeypatch):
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
