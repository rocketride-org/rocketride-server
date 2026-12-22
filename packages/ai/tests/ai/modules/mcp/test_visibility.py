# Copyright 2026 Aparavi Software AG. MIT License.
"""Tests for the visibility tools (`tools/visibility.py`): `monitor` and
`list_running_pipelines`.

`monitor` is a **bounded poll** of `get_task_status` (not event streaming --
see tool-specs.md Visibility section for why the original event-based design
was abandoned). These tests replace the poll loop's wait with one that returns
at once, so it never actually waits in the test suite -- on the `visibility`
module alone, through `tests.loop_sleep`, rather than on asyncio itself.
"""

import asyncio
import itertools
import time

import pytest

from ai.modules.mcp.registry import TaskRegistry
from ai.modules.mcp.tools import register_all
from ai.modules.mcp.tools import visibility
from ai.modules.mcp.tooling import ToolRegistry
from tests.loop_sleep import instantly, patch_module_sleep


def _no_sleep(monkeypatch):
    """Take the waiting out of the monitor's poll loop, for that module alone.

    The wait is `visibility.py`'s own (`await asyncio.sleep(interval)` in its poll loop), so the
    fake is installed there. Installed on asyncio itself it was the sleep of every coroutine in
    the process, which is both wider than the test's subject and a trap: a no-op sleep never
    yields, so any other loop polling through it stops giving the event loop its turn.
    """
    patch_module_sleep(monkeypatch, visibility, instantly())


# --- registration ------------------------------------------------------------


def test_register_all_registers_monitor():
    registry = ToolRegistry()

    register_all(registry)

    assert 'monitor' in set(registry.names())


def test_visibility_register_binds_handler_directly():
    registry = ToolRegistry()

    visibility.register(registry)

    assert registry.handler('monitor') is not None


def test_register_all_yields_the_expected_tool_surface():
    registry = ToolRegistry(local_engine=True)

    register_all(registry)

    from .conftest import EXPECTED_TOOL_NAMES

    # A set diff names the tool that changed, unlike a bare count.
    assert set(registry.names()) == set(EXPECTED_TOOL_NAMES)


# --- monitor -------------------------------------------------------------


@pytest.mark.asyncio
async def test_monitor_requires_address(fake_engine):
    registry = ToolRegistry()
    visibility.register(registry)

    result = await registry.handler('monitor')(fake_engine, None, {})

    assert result['ok'] is False
    assert result['error_type'] == 'BadRequest'
    assert fake_engine.get_task_status_calls == []


@pytest.mark.asyncio
async def test_monitor_polls_until_terminal_state(fake_engine, monkeypatch):
    _no_sleep(monkeypatch)
    fake_engine._task_statuses = [
        {'state': 3, 'completed': False},
        {'state': 5, 'completed': True, 'completedCount': 1, 'totalCount': 1},
    ]

    registry = ToolRegistry()
    visibility.register(registry)
    tasks = TaskRegistry()
    tasks.add('tok-1', instance='c1', pipeline_ref='p.pipe')

    result = await registry.handler('monitor')(fake_engine, tasks, {'address': 'tok-1'})

    assert result['ok'] is True
    assert result['address'] == 'tok-1'
    assert result['state'] == 5
    assert result['state_label'] == 'completed'
    assert result['completed'] is True
    assert result['terminal'] is True
    assert result['polls'] >= 2
    assert result['counts'] == {'completedCount': 1, 'failedCount': 0, 'totalCount': 1}
    assert result['errors'] == []
    assert result['warnings'] == []
    assert fake_engine.get_task_status_calls == ['tok-1', 'tok-1']
    # Terminal -> the registry should no longer be tracking this token (#1: leak fix).
    assert tasks.get('tok-1') is None


@pytest.mark.asyncio
async def test_monitor_terminates_on_cancelled_state(fake_engine, monkeypatch):
    _no_sleep(monkeypatch)
    fake_engine._task_statuses = [{'state': 6, 'completed': False}]

    registry = ToolRegistry()
    visibility.register(registry)
    tasks = TaskRegistry()
    tasks.add('tok-1', instance='c1', pipeline_ref='p.pipe')

    result = await registry.handler('monitor')(fake_engine, tasks, {'address': 'tok-1'})

    assert result['ok'] is True
    assert result['state'] == 6
    assert result['state_label'] == 'cancelled'
    assert result['terminal'] is True
    assert tasks.get('tok-1') is None


@pytest.mark.asyncio
async def test_monitor_terminates_when_status_completed_flag_true_even_if_state_not_terminal(fake_engine, monkeypatch):
    """A `status.completed` truthy flag is terminal even if `state` itself
    hasn't reached 5/6 -- the spec ORs the two signals.
    """
    _no_sleep(monkeypatch)
    fake_engine._task_statuses = [{'state': 3, 'completed': True}]

    registry = ToolRegistry()
    visibility.register(registry)
    tasks = TaskRegistry()
    tasks.add('tok-1', instance='c1', pipeline_ref='p.pipe')

    result = await registry.handler('monitor')(fake_engine, tasks, {'address': 'tok-1'})

    assert result['ok'] is True
    assert result['terminal'] is True
    assert result['completed'] is True
    assert tasks.get('tok-1') is None


@pytest.mark.asyncio
async def test_monitor_always_running_returns_non_terminal_snapshot_at_timeout(fake_engine, monkeypatch):
    """Long-lived sources (e.g. webhook) stay at running(3) forever -- monitor
    must bound the poll by `timeout` and return the current (non-terminal)
    snapshot rather than hang.
    """
    _no_sleep(monkeypatch)
    fake_engine._task_statuses = [{'state': 3, 'completed': False}]

    # A deterministic counter, not a finite iterator: the event loop and
    # pytest internals also read time.monotonic during the test, and a
    # finite clock would make the outcome depend on who reads it first.
    ticks = itertools.count(start=0.0, step=0.5)
    monkeypatch.setattr('time.monotonic', lambda: next(ticks))

    registry = ToolRegistry()
    visibility.register(registry)

    result = await registry.handler('monitor')(fake_engine, None, {'address': 'tok-1', 'timeout': 2, 'interval': 1})

    assert result['ok'] is True
    assert result['terminal'] is False
    assert result['state'] == 3
    assert result['state_label'] == 'running'
    assert fake_engine.get_task_status_calls  # at least one poll happened


@pytest.mark.asyncio
async def test_monitor_handles_get_task_status_raising(fake_engine, monkeypatch):
    """`get_task_status` may raise on a terminated/unknown token -- monitor
    must tolerate this and normalize rather than crash.
    """
    _no_sleep(monkeypatch)
    fake_engine._task_statuses = [RuntimeError('task not found')]

    registry = ToolRegistry()
    visibility.register(registry)

    result = await registry.handler('monitor')(fake_engine, None, {'address': 'tok-1'})

    assert result['ok'] is False
    assert result['error_type'] == 'RuntimeError'


@pytest.mark.asyncio
async def test_monitor_polls_counter_matches_call_count(fake_engine, monkeypatch):
    _no_sleep(monkeypatch)
    fake_engine._task_statuses = [
        {'state': 1, 'completed': False},
        {'state': 3, 'completed': False},
        {'state': 5, 'completed': True},
    ]

    registry = ToolRegistry()
    visibility.register(registry)
    tasks = TaskRegistry()
    tasks.add('tok-1', instance='c1', pipeline_ref='p.pipe')

    result = await registry.handler('monitor')(fake_engine, tasks, {'address': 'tok-1'})

    assert result['polls'] == len(fake_engine.get_task_status_calls) == 3
    assert tasks.get('tok-1') is None


@pytest.mark.asyncio
async def test_monitor_default_counts_when_status_lacks_them(fake_engine, monkeypatch):
    _no_sleep(monkeypatch)
    fake_engine._task_statuses = [{'state': 5, 'completed': True}]

    registry = ToolRegistry()
    visibility.register(registry)
    tasks = TaskRegistry()
    tasks.add('tok-1', instance='c1', pipeline_ref='p.pipe')

    result = await registry.handler('monitor')(fake_engine, tasks, {'address': 'tok-1'})

    assert result['counts'] == {'completedCount': 0, 'failedCount': 0, 'totalCount': 0}
    assert result['status'] == {'state': 5, 'completed': True}
    assert tasks.get('tok-1') is None


@pytest.mark.asyncio
async def test_monitor_single_poll_timeout_returns_current_snapshot_not_hard_error(fake_engine, monkeypatch):
    """A single `get_task_status` call exceeding the per-poll budget must not
    surface as a hard error (#2) -- it should break the loop and return the
    current (necessarily non-terminal) snapshot instead.
    """
    _no_sleep(monkeypatch)
    fake_engine._task_statuses = [asyncio.TimeoutError()]

    registry = ToolRegistry()
    visibility.register(registry)
    tasks = TaskRegistry()
    tasks.add('tok-1', instance='c1', pipeline_ref='p.pipe')

    result = await registry.handler('monitor')(fake_engine, tasks, {'address': 'tok-1'})

    assert result['ok'] is True
    assert result['terminal'] is False
    # The marker is the only way a caller separates "the poll timed out"
    # from "the engine reports state none".
    assert result['poll_timed_out'] is True
    assert fake_engine.get_task_status_calls == ['tok-1']
    # Not terminal -- the token must remain registered.
    assert tasks.get('tok-1') is not None


@pytest.mark.asyncio
async def test_monitor_returns_within_its_timeout_when_the_interval_is_longer(fake_engine):
    """The wait between polls ends at the deadline: an interval past it is cut to the time left."""
    fake_engine._task_statuses = [{'state': 3, 'completed': False}]
    registry = ToolRegistry()
    visibility.register(registry)

    started = time.monotonic()
    result = await registry.handler('monitor')(fake_engine, None, {'address': 'tok-1', 'timeout': 0.3, 'interval': 5})
    elapsed = time.monotonic() - started

    assert result['ok'] is True and result['terminal'] is False
    assert elapsed < 1.3  # the timeout plus scheduling slack, far below the 5 s interval


@pytest.mark.asyncio
async def test_monitor_returns_within_its_timeout_when_a_status_call_hangs(fake_engine):
    """A status call under way at the deadline is given the grace, never the whole per-poll budget."""
    calls = []

    async def _hangs(token):
        calls.append(token)
        await asyncio.Event().wait()

    fake_engine.get_task_status = _hangs
    registry = ToolRegistry()
    visibility.register(registry)

    started = time.monotonic()
    result = await registry.handler('monitor')(fake_engine, None, {'address': 'tok-1', 'timeout': 0.2})
    elapsed = time.monotonic() - started

    assert result['ok'] is True and result['poll_timed_out'] is True
    assert elapsed < 1.5


@pytest.mark.asyncio
async def test_monitor_reports_a_run_that_left_the_engine_while_it_watched(fake_engine, monkeypatch):
    """A run removed between two polls (terminated elsewhere, its ttl expired) is refused by the
    engine as an unknown control: monitor reports it ended, not an error, and forgets it.
    """
    _no_sleep(monkeypatch)
    fake_engine._task_statuses = [
        {'state': 3, 'completed': False, 'completedCount': 2},
        _refused('Access denied: not your control, or it no longer exists', 'TASK_PERMISSION_DENIED'),
    ]
    registry = ToolRegistry()
    visibility.register(registry)
    tasks = TaskRegistry()
    tasks.add('acme.proj.src', instance='tok-1')

    result = await registry.handler('monitor')(fake_engine, tasks, {'address': 'tok-1'})

    assert result['ok'] is True, result
    assert result['terminal'] is True and result['ended'] is True
    assert result['counts']['completedCount'] == 2  # the last status the run reported
    assert result['polls'] == 1
    assert tasks.get('tok-1') is None


def _refused(message, code=None):
    """The exception the SDK raises for an engine refusal: its message, and the server's code when it sent one."""
    from rocketride.core.exceptions import CommandException

    return CommandException({'success': False, 'message': message, **({'code': code} if code else {})})


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'error',
    [
        RuntimeError('engine error: the status could not be read'),
        _refused('the status could not be read', 'TASK_NOT_REGISTERED'),
        _refused('Access denied: not your control, or it no longer exists'),
    ],
    ids=['uncoded-runtime-error', 'other-code', 'permission-message-without-the-code'],
)
async def test_monitor_an_engine_error_after_a_poll_is_not_read_as_the_run_ending(fake_engine, monkeypatch, error):
    """Only the coded permission refusal means the run is gone: any other error is returned and the run stays tracked."""
    _no_sleep(monkeypatch)
    fake_engine._task_statuses = [{'state': 3, 'completed': False}, error]
    registry = ToolRegistry()
    visibility.register(registry)
    tasks = TaskRegistry()
    tasks.add('acme.proj.src', instance='tok-1')

    result = await registry.handler('monitor')(fake_engine, tasks, {'address': 'tok-1'})

    # The error is surfaced, never an ended run, and the run's upload links survive
    assert result['ok'] is False, result
    assert 'ended' not in result
    assert tasks.get('tok-1') is not None


@pytest.mark.asyncio
async def test_monitor_lost_connection_after_a_poll_is_not_read_as_the_run_ending(fake_engine, monkeypatch):
    """Only the engine's own refusal means the run is gone; a status call that got no answer stays an error."""
    from ai.modules.mcp.errors import HardError

    _no_sleep(monkeypatch)
    fake_engine._task_statuses = [{'state': 3, 'completed': False}, ConnectionError('socket closed')]
    registry = ToolRegistry()
    visibility.register(registry)
    tasks = TaskRegistry()
    tasks.add('acme.proj.src', instance='tok-1')

    with pytest.raises(HardError):
        await registry.handler('monitor')(fake_engine, tasks, {'address': 'tok-1'})
    assert tasks.get('tok-1') is not None


# --- list_running_pipelines ---------------------------------------------


@pytest.mark.asyncio
async def test_list_running_pipelines_returns_tasks(fake_engine):
    registry = ToolRegistry()
    visibility.register(registry)

    result = await registry.handler('list_running_pipelines')(fake_engine, None, {})

    assert result['ok'] is True
    assert result['count'] == len(result['tasks'])
    assert result['tasks'][0]['token']


@pytest.mark.asyncio
async def test_list_running_pipelines_strips_pipeline_spec(fake_engine):
    """`list_running_pipelines` must omit `pipeline` so inline node secrets never transit MCP."""
    original = {
        'name': 'bedrock_pipe',
        'description': 'desc',
        'source': 'chat_1',
        'token': '=control/abc',
        'controlId': '=control/abc',
        'address': 'dev.proj.chat_1',
        'status': 'running',
        'engineState': 'running',
        'pipeline': {
            'schema': 2,
            # a key the node declares, so the literal stays in the current config format; its value
            # stands in for anything sensitive a spec can carry
            'components': [{'id': 'llm_1', 'provider': 'rocketride.llm_bedrock', 'config': {'region': 'SUPER-SECRET'}}],
        },
    }
    fake_engine._tasks = [original]
    registry = ToolRegistry()
    visibility.register(registry)

    result = await registry.handler('list_running_pipelines')(fake_engine, None, {})

    assert result['ok'] is True
    assert result['count'] == 1
    row = result['tasks'][0]
    assert 'pipeline' not in row
    assert 'SUPER-SECRET' not in str(result)
    assert row == {k: v for k, v in original.items() if k != 'pipeline'}
    assert 'pipeline' in original


def test_list_running_pipelines_registered():
    registry = ToolRegistry()

    visibility.register(registry)

    assert 'list_running_pipelines' in set(registry.names())


@pytest.mark.asyncio
async def test_monitor_clamps_poll_parameters(fake_engine, monkeypatch):
    """`interval: 0` (or negative) must not busy-loop, and an oversized
    `timeout` is capped — pins the clamps on the caller-supplied bounds.
    """
    slept = []

    # The durations the poll loop asks for, which is what the clamps are about. On the visibility
    # module alone, so the list holds its waits and not every wait in the event loop.
    patch_module_sleep(monkeypatch, visibility, instantly(slept))
    # Two non-terminal polls, then terminal so the loop exits.
    fake_engine._task_statuses = [
        {'state': 3, 'completed': False},
        {'state': 3, 'completed': False},
        {'state': 5, 'completed': True},
    ]

    registry = ToolRegistry()
    visibility.register(registry)

    result = await registry.handler('monitor')(
        fake_engine, TaskRegistry(), {'address': 'tok-1', 'timeout': 999999, 'interval': 0}
    )

    assert result['ok'] is True
    assert slept, 'expected at least one inter-poll sleep'
    assert all(s >= visibility.MIN_INTERVAL_SECONDS for s in slept)


@pytest.mark.asyncio
async def test_monitor_oversized_timeout_is_clamped_to_max(fake_engine, monkeypatch):
    """A never-terminal task with `timeout: 999999` must stop polling at
    MAX_TIMEOUT_SECONDS. The clamp test above only pins the interval floor
    (its status sequence turns terminal before any deadline applies); this
    one pins the timeout cap itself, deterministically via a fake clock.
    """
    _no_sleep(monkeypatch)
    # Always-running: exhaustion repeats the last status, so the poll loop
    # can only be ended by the (clamped) deadline.
    fake_engine._task_statuses = [{'state': 3, 'completed': False}]

    # Each clock read advances 100s: the MAX_TIMEOUT_SECONDS=300 deadline is
    # crossed within a handful of polls, while an unclamped 999999s deadline
    # would need thousands.
    ticks = itertools.count(start=0.0, step=100.0)
    monkeypatch.setattr('time.monotonic', lambda: next(ticks))

    registry = ToolRegistry()
    visibility.register(registry)

    result = await registry.handler('monitor')(
        fake_engine, None, {'address': 'tok-1', 'timeout': 999999, 'interval': 1}
    )

    assert result['ok'] is True
    assert result['terminal'] is False
    assert len(fake_engine.get_task_status_calls) <= 10, 'deadline was not clamped to MAX_TIMEOUT_SECONDS'
