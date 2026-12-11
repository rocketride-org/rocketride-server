# MIT License
#
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""A restart keeps its control, and the environment rules of a spec call.

A restart puts the new spec on the SAME control: its id, its registry entry
and its monitors stay. Everything a start checks is checked first, on a copy
of the control's identity, so a refusal touches nothing. Then the two keys
decide: both unchanged, nothing restarts; the global key changed, the same
engine runs on under the new key (the old key's IGlobals are released, the
requests already open finish on theirs), other environment values on an
engine of request sources included; the engine key changed (or the engine
cannot serve the new values: other databases, or a source that drives itself
on the values its engine started with), the control's next request starts or
joins the engine of the new key, and the engine it left keeps the control's
hold only while requests through it are still open there. Nothing is started
by the restart, a ttl-0 control included.

A spec call whose live control runs with other ``${ROCKETRIDE_*}`` values is
never served with the old ones in silence: a submit applies them in place,
``useExisting`` attaches and lists ``env`` in ``ignored``, anything else is
``TASK_ENV_CHANGED`` naming the variables.

A run that belongs to a person is restarted with a changed pipeline by that
person only: a teammate, an org admin or sys.admin restarts it with the
pipeline it runs, and their ``env`` values are dropped. A run with no person
is restarted with changes by anyone its permission check admits.
"""

from __future__ import annotations

import asyncio
import copy
import re
from types import SimpleNamespace
from typing import Any, Dict, Optional
from unittest.mock import AsyncMock, MagicMock

import pytest
from rocketride import EVENT_TYPE
from rocketride.types.task import TASK_STATE

from ai.account.models import AccountInfo
from ai.constants import CONST_ENGINE_IDLE_TTL
from ai.modules.task import task_server as task_server_module
from ai.modules.task.commands import cmd_submit
from ai.modules.task.commands.cmd_data import DataCommands
from ai.modules.task.commands.cmd_monitor import MonitorCommands
from ai.modules.task.commands.cmd_task import TaskCommands
from ai.modules.task.task_control import DeploymentRef
from ai.modules.task.task_engine import TaskEngine
from ai.modules.task.types import EngineState, TaskError
from tests.loop_sleep import break_after, patch_module_sleep

from . import test_global_key as global_key_tests
from . import test_task_engine_sharing as sharing
from .commands import test_cmd_data as data_tests
from .commands import test_cmd_submit as submit_tests
from .test_task_engine import _reach_or_join
from .test_task_engine_sharing import ADDRESS, _account, _attach, _caller, _data_conn, _pipeline, _server, _start

# The runtime-model fixtures, under their own names
catalog = sharing.catalog
engines = sharing.engines
clock = sharing.clock
deployments = sharing.deployments
serving = sharing.serving
restarts = sharing.restarts
released = global_key_tests.released
engine_log = data_tests.engine_log
data_path = submit_tests.data_path

# =============================================================================
# HELPERS
# =============================================================================

#: The one environment value the toned pipeline reads
TONE = 'ROCKETRIDE_TONE'


def _rewired(lane: str = 'text') -> Dict[str, Any]:
    """The same components wired on another lane: another shape, so another engine key."""
    pipeline = _pipeline()
    pipeline['components'][1]['input'] = [{'lane': lane, 'from': 'webhook_1'}]
    return pipeline


def _toned() -> Dict[str, Any]:
    """The pipeline whose prompt instructions are one ``${ROCKETRIDE_TONE}`` placeholder."""
    return _pipeline(instructions=['${' + TONE + '}'])


async def _restart(ts, control, pipeline, *, user='user-a', **arguments) -> Dict[str, Any]:
    """Restart ``control`` with ``pipeline`` as ``user``, the way on_restart does; the reply body."""
    conn = MagicMock()
    conn._account_info = _account(user)
    request = {'arguments': {'token': control.control_id, 'pipeline': copy.deepcopy(pipeline), **arguments}}
    return await ts.restart_task(request, conn=conn)


async def _frame(conn, **arguments) -> Any:
    """One data frame through ``conn``; the response body."""
    response = await DataCommands.on_rrext_process(conn, {'command': 'rrext_process', 'arguments': arguments})
    return response['body']


async def _open(conn) -> Any:
    """Open a pipe through ``conn``'s control; the slot the engine answered."""
    return (await _frame(conn, subcommand='open', object={'name': 'x'}, mimeType='text/plain'))['pipeId']


async def _close(conn, pipe) -> None:
    """Write to the pipe, then close it."""
    await _frame(conn, subcommand='write', pipeId=pipe, data=b'x')
    await _frame(conn, subcommand='close', pipeId=pipe)


def _snapshot(control) -> tuple:
    """Everything a refused restart must leave as it was."""
    return (
        copy.deepcopy(control.pipeline),
        control.config_hash,
        control.global_key,
        dict(control.env),
        dict(control.parameters),
        control.roots,
        control.task,
        control.task.holds,
        control.moved_to,
        list(control.draining),
        control.ttl,
        control.trace_level,
    )


async def _execute(conn, pipeline, **arguments) -> Dict[str, Any]:
    """A ``use()``: the dev execute path of ``conn``; the reply body."""
    request = conn.build_request('execute', arguments={'pipeline': copy.deepcopy(pipeline), **arguments})
    return (await conn.on_execute(request))['body']


# =============================================================================
# BOTH KEYS UNCHANGED
# =============================================================================


@pytest.mark.asyncio
async def test_a_restart_whose_keys_both_hold_restarts_nothing_and_keeps_the_id(catalog, engines, released):
    """The parameters map, the name, the ttl and the trace level change; the engine, the hold and the key stay."""
    ts = _server()
    control = await _start(ts, _pipeline(), ttl=600)
    engine, key = control.task, control.global_key
    renamed = _pipeline(parameters={'tone': 'prompt_1.instructions'}, name='Renamed')

    result = await _restart(ts, control, renamed, ttl=60, pipelineTraceLevel='full')
    await global_key_tests._drain(ts)

    # The same control answers, with the reply's shape
    assert result['token'] == control.control_id and ts._task_control[control.key] is control
    assert (result['converged'], result['reused'], result['engineKey']) == ('none', True, engine.engine_key)
    # Nothing restarted, nothing released
    assert control.task is engine and engine.holds == {control.key} and engines == [] and released == []
    assert control.global_key == key and not control.moved and control.draining == []
    # What belongs to the control alone follows the request
    assert control.parameters == {'tone': 'prompt_1.instructions'} and control.pipeline['name'] == 'Renamed'
    assert (control.ttl, control.trace_level, engine.ages) == (60, 'full', True)


# =============================================================================
# THE GLOBAL KEY CHANGED, THE ENGINE KEY HELD
# =============================================================================


@pytest.mark.asyncio
async def test_another_configuration_keeps_the_engine_and_the_hold_and_releases_the_old_key(
    catalog, engines, engine_log, released
):
    """An open request finishes on the engine it opened on; the next open carries the new key."""
    ts = _server()
    control = await _start(ts, _pipeline())
    engine, old_key = control.task, control.global_key
    conn = _data_conn(ts, control)
    pipe = await _open(conn)

    result = await _restart(ts, control, _pipeline(instructions=['Be brief.']))
    await global_key_tests._drain(ts)

    # Same id, same engine, same hold; every caller IGlobal of the control
    # is released there, because its configuration changed
    assert result['token'] == control.control_id and control.task is engine and engine.holds == {control.key}
    assert control.global_key != old_key and released == [(engine, control.key)]
    assert engines == [] and control.engine_state == 'running'

    # The request opened before the restart finishes there
    await _close(conn, pipe)
    assert all(frame['engine'] is engine for frame in engine_log)

    # The next open carries the new key and the new configuration
    await _open(conn)
    assert engine_log[-1]['_caller']['globalKey'] == control.global_key
    prompt = control.index_map.to_index('prompt_1')
    assert engine_log[-1]['_caller']['config'][prompt]['instructions'] == ['Be brief.']


@pytest.mark.asyncio
async def test_another_holder_of_the_engine_keeps_its_own_iglobals(catalog, engines, released):
    """A restart releases the restarted control's IGlobals, and only its own.

    Two controls of the SAME configuration used to share one IGlobal, so a
    restart of one released nothing while the other still ran on it. An
    IGlobal now belongs to one caller of one control, so the restarted
    control's go and the other control's are untouched - which is what the
    release names.
    """
    ts = _server()
    control = await _start(ts, _pipeline())
    other = await _start(ts, sharing._copy())
    engine = control.task

    await _restart(ts, control, _pipeline(instructions=['Be brief.']))
    await global_key_tests._drain(ts)

    assert released == [(engine, control.key)]
    assert other.key not in [key for _engine, key in released]
    assert ts._task_control[other.key] is other and other.task is engine


# =============================================================================
# THE ENGINE KEY CHANGED
# =============================================================================


@pytest.mark.asyncio
async def test_another_shape_keeps_the_old_hold_only_while_a_request_is_open_there(catalog, engines, engine_log):
    """Nothing starts; the open request finishes on the old engine, whose hold goes at its close; the next request starts the new one."""
    ts = _server()
    control = await _start(ts, _pipeline())
    old = control.task
    conn = _data_conn(ts, control)
    pipe = await _open(conn)

    result = await _restart(ts, control, _rewired())

    # The same control, moved: nothing is started and the old engine keeps its hold for the open request
    assert result['token'] == control.control_id and result['converged'] == 'none'
    assert result['engineKey'] == control.spec_engine_key != old.engine_key
    assert list(ts._engines) == [old.engine_key] and engines == []
    assert old.is_live and old.holds == {control.key} and control.finishing_on(old)

    # The control reads stopped meanwhile, whatever the engine it left is doing
    status = control.status_view()
    assert control.engine_state == 'stopped' and status['engine'] == {'availability': 'stopped'}
    assert (status['state'], status['status'], status['completed']) == (TASK_STATE.CANCELLED.value, 'Stopped', True)

    # The old engine's own events no longer reach it; its open request's still do
    assert old._route(EVENT_TYPE.SUMMARY, 'apaevt_status_update', {}) == []
    assert [key for key, _, _ in old._route(EVENT_TYPE.FLOW, 'apaevt_flow', {'traceId': '1.1.7'})] == [control.key]

    # The request finishes on the engine it opened on; its close was the last: the hold goes, the engine stops
    await _close(conn, pipe)
    assert all(frame['engine'] is old for frame in engine_log)
    assert engines == [(old, 'restart')] and control.draining == [] and old.holds == frozenset()

    # The next request starts the engine of the new key, and the control holds it
    await _open(conn)
    new = control.task
    assert new is not old and new.engine_key == result['engineKey'] and new.holds == {control.key}
    assert engine_log[-1]['engine'] is new and not control.moved and control.engine_state == 'running'


@pytest.mark.asyncio
async def test_a_slot_open_on_both_engines_of_a_moved_control_keeps_a_record_for_each(catalog, engines, monkeypatch):
    """Slots are numbered per engine: the pipe finishing on the engine left and one opened on the new engine share one.

    Both records are kept while their pipes are open. A frame naming its tree reaches its own pipe on its own
    engine; a frame naming the slot alone (an older SDK) cannot say which and is refused, never sent to either.
    """
    # Every engine answers slot 1 to every open, on a tree of its own
    sent, trees = [], {}

    async def send(self, request):
        """The engine's data path: slot 1, under the tree of this engine's launch."""
        arguments = request['arguments']
        sent.append((self, arguments.get('subcommand')))
        if arguments.get('subcommand') == 'open':
            return {'body': {'pipeId': 1, 'traceId': f'1.{trees.setdefault(self, len(trees) + 1)}.7'}}
        return {'body': {'ok': True}}

    monkeypatch.setattr(TaskEngine, '_send_data', send)
    monkeypatch.setattr(TaskEngine, 'wait_for_running', AsyncMock())
    ts = _server()
    control = await _start(ts, _pipeline())
    conn = _data_conn(ts, control)

    # A pipe open on the first engine, a restart onto another shape, then an open there: slot 1 both times
    old = control.task
    first = await _frame(conn, subcommand='open', object={'name': 'x'}, mimeType='text/plain')
    await _restart(ts, control, _rewired())
    second = await _frame(conn, subcommand='open', object={'name': 'y'}, mimeType='text/plain')
    new = control.task
    assert first['pipeId'] == second['pipeId'] == 1 and new is not old and first['traceId'] != second['traceId']
    assert [record.engine for record in control.open_pipes[1]] == [old, new]

    # Each tree reaches its own engine
    sent.clear()
    await _frame(conn, subcommand='write', pipeId=1, traceId=first['traceId'], data=b'x')
    await _frame(conn, subcommand='write', pipeId=1, traceId=second['traceId'], data=b'x')
    assert sent == [(old, 'write'), (new, 'write')]

    # The slot alone names neither pipe: refused, nothing sent
    sent.clear()
    with pytest.raises(PermissionError, match='traceId'):
        await _frame(conn, subcommand='write', pipeId=1, data=b'x')
    assert sent == []

    # The first pipe closes on its engine and retires its record alone; the slot then names the other pipe
    await _frame(conn, subcommand='close', pipeId=1, traceId=first['traceId'])
    assert [record.engine for record in control.open_pipes[1]] == [new]
    await _frame(conn, subcommand='write', pipeId=1, data=b'x')
    assert sent == [(old, 'close'), (new, 'write')]


@pytest.mark.asyncio
async def test_another_shape_with_nothing_open_lets_go_at_once_and_starts_nothing(catalog, engines, serving):
    """No request open: the hold goes at once by the hold rule; the next request starts the new engine."""
    ts = _server()
    control = await _start(ts, _pipeline())
    old = control.task

    await _restart(ts, control, _rewired())

    assert engines == [(old, 'restart')] and dict(ts._engines) == {}
    assert ts._task_control[control.key] is control and control.moved and control.dormant
    new = await ts.ensure_engine(control)
    assert new.engine_key == control.spec_engine_key and new.holds == {control.key} and control.task is new


@pytest.mark.asyncio
async def test_another_shape_leaves_the_engine_its_other_holder_keeps(catalog, engines, released):
    """The engine another control holds runs on for it; the moved control's IGlobals are released there."""
    ts = _server()
    control = await _start(ts, _pipeline())
    other = await _start(ts, global_key_tests._other())
    old = control.task

    await _restart(ts, control, _rewired())
    await global_key_tests._drain(ts)

    assert engines == [] and old.holds == {other.key} and other.task is old
    assert released == [(old, control.key)]


@pytest.mark.asyncio
@pytest.mark.parametrize('ended', [EngineState.FAILED, EngineState.STOPPED])
async def test_a_restart_of_a_control_whose_engine_ended_comes_back_on_its_next_request(catalog, engines, ended):
    """The same spec on an engine that failed or finished: nothing can serve it there, so the next request starts one."""
    ts = _server()
    control = await _start(ts, _pipeline())
    old = control.task
    old.state = ended

    await _restart(ts, control, _pipeline())

    assert control.moved and control.engine_state == 'stopped' and ts._task_control[control.key] is control
    engine = await ts.ensure_engine(control)
    assert engine is not old and engine.engine_key == old.engine_key and engine.holds == {control.key}


@pytest.mark.asyncio
async def test_a_next_request_whose_new_engine_fails_to_start_leaves_the_control_moved(catalog, engines, monkeypatch):
    """The request fails; the control holds nothing of the failed engine, and the request after it tries again."""
    ts = _server()
    control = await _start(ts, _pipeline())
    old = control.task
    await _restart(ts, control, _rewired())
    started = TaskEngine.start_task

    async def failing(self):
        """An engine start that never comes up."""
        raise RuntimeError('the engine did not start')

    monkeypatch.setattr(TaskEngine, 'start_task', failing)
    with pytest.raises(RuntimeError):
        await ts.ensure_engine(control)

    assert control.moved and control.task is old and control.key not in old.holds and dict(ts._engines) == {}
    monkeypatch.setattr(TaskEngine, 'start_task', started)
    engine = await ts.ensure_engine(control)
    assert engine.engine_key == control.spec_engine_key and not control.moved and engine.holds == {control.key}


@pytest.mark.asyncio
async def test_a_second_restart_while_a_request_is_open_on_the_first_engine(catalog, engines, engine_log):
    """The drain stays on the engine the request opened on; the newest spec is what the next request starts."""
    ts = _server()
    control = await _start(ts, _pipeline())
    first = control.task
    conn = _data_conn(ts, control)
    pipe = await _open(conn)

    await _restart(ts, control, _rewired('text'))
    second = await _restart(ts, control, _rewired('table'))

    assert [drain.engine for drain in control.draining] == [first] and first.holds == {control.key}
    assert control.spec_engine_key == second['engineKey'] and list(ts._engines) == [first.engine_key]

    await _close(conn, pipe)
    assert engines == [(first, 'restart')] and control.draining == []
    await _open(conn)
    assert control.task.engine_key == second['engineKey']


@pytest.mark.asyncio
async def test_a_restart_back_onto_the_engine_it_drains_rejoins_it(catalog, engines, engine_log):
    """The next request joins the drained engine: its hold is the control's own again, never released twice."""
    ts = _server()
    control = await _start(ts, _pipeline())
    first = control.task
    conn = _data_conn(ts, control)
    pipe = await _open(conn)

    await _restart(ts, control, _rewired())
    await _restart(ts, control, _pipeline())
    await _open(conn)
    await _close(conn, pipe)

    assert control.task is first and control.draining == [] and not control.moved
    assert first.holds == {control.key} and first.is_live and engines == []


@pytest.mark.asyncio
async def test_a_terminate_releases_the_engine_a_restart_left_draining(catalog, engines, engine_log):
    """Every hold goes with the control: the drained engine's too."""
    ts = _server()
    control = await _start(ts, _pipeline())
    first = control.task
    conn = _data_conn(ts, control)
    await _open(conn)
    await _restart(ts, control, _rewired())

    await ts.stop_task(control.key)

    assert control.key not in ts._task_control and first.holds == frozenset()
    assert engines == [(first, 'user')]


@pytest.mark.asyncio
async def test_an_operator_stop_of_the_drained_engine_leaves_the_moved_control_usable(catalog, engines, engine_log):
    """The engine a control only finishes requests on is not its engine: its next request is not refused."""
    ts = _server()
    control = await _start(ts, _pipeline())
    first = control.task
    conn = _data_conn(ts, control)
    await _open(conn)
    await _restart(ts, control, _rewired())

    await ts.stop_engine(first.engine_key)

    assert control.key not in ts._engine_unavailable
    engine = await ts.ensure_engine(control)
    assert engine.engine_key == control.spec_engine_key and control.draining == []


@pytest.mark.asyncio
@pytest.mark.parametrize('ttl, restart_ttl', [(0, 0), (600, 0)])
async def test_a_drained_engine_ages_and_lets_go_once_its_open_pipe_goes_quiet(
    catalog, engines, engine_log, clock, ttl, restart_ttl
):
    """A pipe the engine reaps idle ends nowhere the server sees: the drain's hold ages, so the engine stops and the drain goes.

    The control holds its new engine with a ttl of 0, which never ages (whether it started with one, or a restart
    set it). The hold on the engine it moved off ages whatever that ttl, so the open pipe's binding, still recorded
    because the engine tells nobody it reaped the pipe, ends with that engine's stop on its timer. A frame still
    going to that engine is its activity, so a pipe in use there is never cut short.
    """
    # A control with a pipe open, moved to another engine by a restart that leaves it a ttl of 0
    ts = _server()
    control = await _start(ts, _pipeline(), ttl=ttl)
    old = control.task
    conn = _data_conn(ts, control)
    pipe = await _open(conn)
    await _restart(ts, control, _rewired(), ttl=restart_ttl)
    new = await ts.ensure_engine(control)
    assert control.finishing_on(old) and old.bindings_of(control.key) == 1
    assert old.ages and not new.ages

    # A frame of the pipe still finishing there is that engine's activity: its timer runs from the frame
    clock.advance(600)
    await _frame(conn, subcommand='write', pipeId=pipe, data=b'x')
    clock.advance(CONST_ENGINE_IDLE_TTL - 1)
    await ts._ttl_cycle()
    assert engines == [] and old.is_live

    # Then the client goes quiet and the engine reaps the pipe, telling nobody: at its timer the engine stops,
    # and the drain lets go in the same pass, with no request of the control's needed
    clock.advance(1)
    await ts._ttl_cycle()
    assert engines == [(old, 'ttl')]
    assert control.draining == [] and old.holds == frozenset() and new.holds == {control.key} and new.is_live


@pytest.mark.asyncio
async def test_a_request_on_the_new_engine_never_keeps_the_drained_one_from_stopping(catalog, engines, clock):
    """A long request through the control runs on the engine its spec moved to: that is no work of the engine it left.

    The engine left still records a pipe it reaped idle, so the drain stays; at its timer it stops all the same, and
    the drain goes with it. The engine the request runs on is kept.
    """
    # A pipe recorded open on the first engine, a restart onto another shape, and the engine of that shape started
    ts = _server()
    control = await _start(ts, _pipeline(), ttl=24 * 3600)
    old = control.task
    old.admit_binding('reaped', control.key, None)
    await _restart(ts, control, _rewired())
    new = await ts.ensure_engine(control)
    assert control.finishing_on(old) and control.task is new

    # A request through the control runs on its new engine past the timer
    control.begin_request()
    clock.advance(CONST_ENGINE_IDLE_TTL)
    await ts._ttl_cycle()

    # The engine it left stopped and the drain went; the engine its request runs on runs on
    assert engines == [(old, 'ttl')] and control.draining == [] and new.is_live and new.holds == {control.key}


@pytest.mark.asyncio
async def test_a_request_still_running_on_the_drained_engine_keeps_it_past_its_timer(catalog, engines, clock):
    """A write the engine the control left has not answered yet is that engine's own work: it is not stopped under it."""
    # A pipe open on the first engine when a restart moves the control off it
    ts = _server()
    control = await _start(ts, _pipeline(), ttl=24 * 3600)
    old = control.task
    old.admit_binding('writing', control.key, None)
    await _restart(ts, control, _rewired())

    # A request the engine has not answered yet, past its timer: the engine runs on
    old._data_client = SimpleNamespace(_pending_requests={1: None})
    clock.advance(CONST_ENGINE_IDLE_TTL)
    await ts._ttl_cycle()
    assert engines == [] and old.is_live and control.finishing_on(old)

    # Answered, with nothing else since: the engine stops when it is looked at again
    old._data_client = None
    clock.advance(CONST_ENGINE_IDLE_TTL)
    await ts._ttl_cycle()
    assert engines == [(old, 'ttl')] and control.draining == []


class _OnePass(BaseException):
    """Ends the cleanup loop at its wait between passes: a BaseException, so its own ``except Exception`` lets it by."""


@pytest.mark.asyncio
async def test_the_cleanup_pass_lets_go_of_a_drained_engine_an_operator_stopped(catalog, engines, monkeypatch):
    """No request of the control's may come to settle the drain of an engine an operator stopped: the cleanup pass does.

    Only that hold goes: the control stays registered, holding the engine its spec runs on.
    """
    # A request open on the first engine when the restart moves the control, and the engine of the new shape started
    ts = _server()
    control = await _start(ts, _pipeline())
    old = control.task
    old.admit_binding('still-open', control.key, None)
    await _restart(ts, control, _rewired())
    new = await ts.ensure_engine(control)

    # An operator stops the first engine: the drain is still there after the stop
    await ts.stop_engine(old.engine_key)
    assert control.finishing_on(old)

    # One cleanup pass: the body runs once and its trailing wait raises. The fake belongs to
    # task_server alone, so nothing else sleeping in this event loop can take the raise instead.
    patch_module_sleep(monkeypatch, task_server_module, break_after(0, _OnePass))
    with pytest.raises(_OnePass):
        await ts._cleanup_tasks()

    # The drain went with its hold; the control is still registered, on the engine of its spec
    assert control.draining == [] and old.holds == frozenset()
    assert ts._task_control[control.key] is control and control.task is new and new.holds == {control.key}


def _tool_toned() -> Dict[str, Any]:
    """The Pipeline Tool -> prompt pipeline whose prompt instructions are one ``${ROCKETRIDE_TONE}`` placeholder."""
    return sharing._tool_pipeline(instructions=['${' + TONE + '}'])


async def _start_toned(ts, *, source: str = 'webhook_1', tone: str = 'dry', base: Optional[Dict[str, Any]] = None):
    """
    Start the toned pipeline on @spec as user-a with ``tone`` as the call's own value.

    Args:
        ts: The server.
        source: The entry source: ``webhook_1`` is a request source (a door),
            ``prompt_1`` one that drives itself in the small catalog.
        tone: The ``ROCKETRIDE_TONE`` override.
        base: The toned pipeline to start; ``_toned()`` when None.

    Returns:
        The started control.
    """
    # The spec names its source, so a restart of it keeps the same one
    pipeline = dict(base if base is not None else _toned(), source=source)
    started = await ts.start_task(
        {'command': 'execute', 'arguments': {'pipeline': pipeline}},
        MagicMock(),
        client_id='user-a',
        user_id='user-a',
        team_id='team-1',
        org_id='org-1',
        developer_id='acme',
        caller_env={TONE: tone},
    )
    return ts._task_control[started['token']]


@pytest.mark.asyncio
async def test_a_restart_with_other_values_on_a_request_source_keeps_the_engine_and_its_hold(
    catalog, engines, deployments, released
):
    """A door's engine runs no work of its own: other values change the global key only, never the engine."""
    ts = _server()
    control = await _start_toned(ts)
    engine, old_key = control.task, control.global_key
    assert not engine.shared and not engine.self_driven

    result = await _restart(ts, control, _toned(), env={TONE: 'warm'})
    await global_key_tests._drain(ts)

    # The same engine object keeps running under the same hold; nothing stopped or moved
    assert result['engineKey'] == engine.engine_key and control.task is engine and engine.is_live
    assert engine.holds == {control.key} and not control.moved and control.draining == [] and engines == []
    # Only the global key changed, and the old one's IGlobals are released there
    assert control.env == {TONE: 'warm'} and control.global_key != old_key
    assert released == [(engine, control.key)]


@pytest.mark.asyncio
async def test_a_submit_with_other_values_on_a_request_source_keeps_the_running_engine(
    catalog, engines, deployments, data_path, released
):
    """The same engine object, the same hold: the second request opens there under the new global key."""
    ts = _server()
    conn = submit_tests._conn(ts, _caller())
    first = await submit_tests._submit(conn, pipeline=_toned(), data=b'a', env={TONE: 'dry'})
    control = ts._task_control[first['token']]
    engine, old_key = control.task, control.global_key

    second = await submit_tests._submit(conn, pipeline=_toned(), data=b'b', env={TONE: 'warm'})
    await global_key_tests._drain(ts)

    # Nothing restarted: the same control on the same engine object, holding it as before
    assert second['token'] == first['token'] and control.task is engine and engine.is_live
    assert engine.holds == {control.key} and not control.moved and control.draining == [] and engines == []

    # Both opens went to that engine, each under its own global key; the old key is released
    opens = [(sent_to, arguments) for sent_to, sub, arguments in data_path if sub == 'open']
    assert [sent_to for sent_to, _ in opens] == [engine, engine]
    assert [arguments['_caller']['globalKey'] for _, arguments in opens] == [old_key, control.global_key]
    assert control.global_key != old_key and released == [(engine, control.key)]


@pytest.mark.asyncio
async def test_a_restart_with_other_values_on_a_pipeline_tool_source_swaps_them_in_place(
    catalog, engines, deployments, released
):
    """The Pipeline Tool declares ``request``: other values change its global key on the same engine, nothing moves."""
    # A @spec control whose entry source is the Pipeline Tool, on an engine that is not self-driven
    ts = _server()
    control = await _start_toned(ts, source='run', base=_tool_toned())
    engine, old_key = control.task, control.global_key
    assert not engine.self_driven

    result = await _restart(ts, control, dict(_tool_toned(), source='run'), env={TONE: 'warm'})
    await global_key_tests._drain(ts)

    # The same engine object keeps running under the same hold; only the key the IGlobals share by changed
    assert result['engineKey'] == engine.engine_key and control.task is engine and engine.is_live
    assert engine.holds == {control.key} and not control.moved and engines == []
    assert control.env == {TONE: 'warm'} and control.global_key != old_key
    assert released == [(engine, control.key)]


@pytest.mark.asyncio
async def test_a_self_driven_source_whose_values_changed_moves_to_a_new_engine(catalog, engines, deployments):
    """A listener's engine runs work no caller sent, on the values it started with: new values are an engine change."""
    ts = _server()
    control = await _start_toned(ts, source='prompt_1')
    old = control.task
    assert old.self_driven and not old.shared

    result = await _restart(ts, control, dict(_toned(), source='prompt_1'), env={TONE: 'warm'})

    # The same key, but the engine it started on is let go: nothing was open there
    assert result['engineKey'] == old.engine_key and control.moved and control.env == {TONE: 'warm'}
    assert engines == [(old, 'restart')]

    # The next request starts an engine of the same key for the new values
    new = await ts.ensure_engine(control)
    assert new is not old and new.engine_key == old.engine_key and new.holds == {control.key}
    assert new.self_driven


@pytest.mark.asyncio
@pytest.mark.parametrize('started_on, moves', [('dry', False), ('stale', True)])
async def test_a_self_driven_restart_is_held_to_the_values_its_engine_started_with(
    catalog, engines, deployments, started_on, moves
):
    """A stored value changed before the engine's start sets its values apart from the control's: the engine's decide.

    A restart asking for the values the control already has keeps an engine that runs on them, and moves the
    control off one that started on others, as a join would refuse it.
    """
    # A listener's control with dry, on an engine that loaded ``started_on`` at its start
    ts = _server()
    control = await _start_toned(ts, source='prompt_1')
    old = control.task
    old.started_env = {TONE: started_on}
    assert control.env == {TONE: 'dry'}

    # A restart asking for the control's own value
    await _restart(ts, control, dict(_toned(), source='prompt_1'), env={TONE: 'dry'})

    # Kept where the engine runs on it; moved, the engine let go, where it runs on another
    assert control.moved is moves and control.env == {TONE: 'dry'}
    assert engines == ([(old, 'restart')] if moves else [])


def _tokened(token: str) -> Dict[str, Any]:
    """A listener's pipeline (entry ``prompt_1``) whose config holds a literal token: no value of the environment."""
    return dict(_pipeline(instructions=[token]), source='prompt_1')


async def _listening(ts, token: str):
    """A listener's control on its engine, the engine's task file written as its start writes it."""
    control = await _start_toned(ts, source='prompt_1', base=_tokened(token))
    engine = control.task
    engine._build_task(engine._pipeline, engine.started_env)
    assert engine.self_driven and engine.started_config is not None
    return control, engine


@pytest.mark.asyncio
@pytest.mark.parametrize('token, moves', [('token-one', False), ('token-two', True)])
async def test_a_self_driven_restart_that_changes_only_a_literal_config_value_moves_to_a_new_engine(
    catalog, engines, deployments, token, moves
):
    """R284: a listener's engine runs on the configs its task file was written with, so a literal change moves it.

    The engine key is the shape and the control, and no value of the
    environment changed: only the digest of the configs as written tells
    the engine cannot serve the new spec. The same config keeps the engine.
    """
    ts = _server()
    control, old = await _listening(ts, 'token-one')

    result = await _restart(ts, control, _tokened(token))

    # The same key either way; moved, the engine let go, only for another literal
    assert result['engineKey'] == old.engine_key and control.moved is moves
    assert engines == ([(old, 'restart')] if moves else [])
    if not moves:
        assert control.task is old and old.is_live
        return

    # The next request starts an engine of the same key, whose file carries the new token
    new = await ts.ensure_engine(control)
    assert new is not old and new.engine_key == old.engine_key and new.holds == {control.key}
    written = new._build_task(new._pipeline, new.started_env)['config']['pipeline']['components']
    assert {c['id']: c['config'] for c in written}['prompt_1'] == {'instructions': ['token-two']}
    assert new.started_config != old.started_config


@pytest.mark.asyncio
@pytest.mark.parametrize('same', [True, False])
async def test_a_moved_self_driven_control_joins_a_live_engine_of_its_key_only_on_the_config_it_wrote(
    catalog, engines, deployments, same
):
    """R284, the join rule: a live engine of the key written with other configs is refused, never joined."""
    ts = _server()
    control, engine = await _listening(ts, 'token-one')

    # Moved onto the shape of its own live engine, as a restart leaves it while a request is still open there
    control.moved_to = ts._shape_of(engine)
    if not same:
        engine.started_config = 'f' * 64

    if same:
        joined = await ts.ensure_engine(control)
        assert joined is engine and not control.moved and engine.holds == {control.key}
    else:
        with pytest.raises(TaskError, match='restarted with another configuration') as refused:
            await ts.ensure_engine(control)
        assert refused.value.code == TaskError.ENGINE_UNAVAILABLE and control.moved


# =============================================================================
# A REFUSED RESTART TOUCHES NOTHING
# =============================================================================


def _unknown_node() -> Dict[str, Any]:
    """A pipeline with a component no catalog knows: it cannot be keyed."""
    return _pipeline(extra={'id': 'x_1', 'provider': 'no_such_node', 'config': {}})


def _dotted_id() -> Dict[str, Any]:
    """A pipeline whose component id breaks the address grammar."""
    pipeline = _pipeline()
    pipeline['components'][1]['id'] = 'prompt.1'
    return pipeline


def _renamed_project() -> Dict[str, Any]:
    """The project id is part of the identity."""
    return _pipeline(project_id='another')


def _bad_parameters() -> Dict[str, Any]:
    """A parameters map naming a component the pipeline does not have."""
    return _pipeline(parameters={'tone': 'no_such_node.instructions'})


def _unmarked() -> Dict[str, Any]:
    """The pipeline without its format marker."""
    pipeline = _pipeline()
    pipeline.pop('schema', None)
    return pipeline


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'broken, refused, says',
    [
        (_unknown_node, TaskError, 'no_such_node'),
        (_dotted_id, TaskError, 'prompt.1'),
        (_renamed_project, ValueError, "project_id is part of the task's identity"),
        (_bad_parameters, TaskError, 'no_such_node'),
        (_unmarked, TaskError, 'add "schema": 2 to the pipeline'),
    ],
)
async def test_a_restart_that_fails_a_check_leaves_the_control_as_it_was(catalog, engines, broken, refused, says):
    """Each check refuses in its own words; the spec, the keys, the env, the engine, the hold: all as before."""
    ts = _server()
    control = await _start(ts, _pipeline())
    before = _snapshot(control)

    # The refusal is the check's own, not an error raised before any check ran
    with pytest.raises(refused, match=re.escape(says)):
        await _restart(ts, control, broken())

    assert _snapshot(control) == before and ts._task_control[control.key] is control
    assert engines == [] and list(ts._engines) == [control.task.engine_key]


@pytest.mark.asyncio
async def test_a_restart_whose_value_does_not_fit_its_typed_leaf_touches_nothing(catalog, engines, deployments):
    """The typed-value check runs before anything moves: a string on an integer leaf is refused, naming the leaf."""
    ts = _server()
    typed = _pipeline()
    typed['components'][1]['config'] = {'maxTokens': '${ROCKETRIDE_LIMIT}'}
    control = await _start(ts, _pipeline())
    before = _snapshot(control)

    with pytest.raises(TaskError) as err:
        await _restart(ts, control, typed, env={'ROCKETRIDE_LIMIT': 'lots'})

    assert (err.value.code, err.value.field) == (TaskError.INVALID_ARGUMENT, 'maxTokens')
    assert _snapshot(control) == before and engines == []


@pytest.mark.asyncio
async def test_a_restart_of_a_foreign_control_is_refused(catalog, engines):
    """Every verb that names a control id re-checks the caller (plan section 1)."""
    ts = _server()
    control = await _start(ts, _pipeline(), user='user-a')

    with pytest.raises(PermissionError):
        await _restart(ts, control, _rewired(), user='user-b')
    assert ts._task_control[control.key] is control and not control.moved and engines == []


# =============================================================================
# NOTHING IS STARTED: A TTL-0 CONTROL COMES BACK ON ITS FIRST REQUEST
# =============================================================================


@pytest.mark.asyncio
async def test_a_ttl_0_control_restarted_onto_another_engine_comes_back_on_its_first_request(
    catalog, engines, restarts
):
    """No listener restart is scheduled: the first request starts the new engine, which still does not age."""
    ts = _server()
    control = await _start(ts, _pipeline(), ttl=0)
    old = control.task

    await _restart(ts, control, _rewired())
    await sharing._settle(ts)

    assert engines == [(old, 'restart')] and dict(ts._engines) == {}
    assert ts._restart_tasks == set() and ts._engine_restarts == {} and restarts.slept == []
    assert control.dormant and control.engine_state == 'stopped' and control.ttl == 0

    engine = await ts.ensure_engine(control)
    assert engine.engine_key == control.spec_engine_key and engine.holds == {control.key} and not engine.ages


# =============================================================================
# STATUS, TOKEN AND MONITORS ON THE SAME ID
# =============================================================================


@pytest.mark.asyncio
async def test_status_the_token_lookup_and_the_monitors_answer_on_the_same_id(catalog, engines):
    """The id answers status and the token lookup before and after; the monitors stay and are told it stopped."""
    ts = _server()
    control = await _start(ts, _pipeline())
    watcher = MagicMock()
    watcher._monitors = {'p.dev.user-a.docBrain.webhook_1': 4}
    watcher.send_task_event = AsyncMock()
    ts._connections = {1: watcher}
    account = _account('user-a')
    status_conn = SimpleNamespace(
        _account_info=account,
        get_control=lambda request, perm: ts.control_by_id(request['arguments']['token'], account, perm),
        verify_permission=lambda perm: None,
        build_response=lambda request, body: {'body': body},
        debug_message=MagicMock(),
    )

    async def status() -> Dict[str, Any]:
        """The status body ``rrext_get_task_status`` answers for the control's id."""
        response = await TaskCommands.on_rrext_get_task_status(
            status_conn, {'arguments': {'token': control.control_id}}
        )
        return response['body']

    await _restart(ts, control, _rewired())

    # The monitors stay and hear the stopped status, named for the control
    assert watcher._monitors == {'p.dev.user-a.docBrain.webhook_1': 4}
    sent = [call.kwargs['event'] for call in watcher.send_task_event.await_args_list]
    told = [event['body'] for event in sent if event['event'] == 'apaevt_status_update']
    assert told and told[-1]['controlId'] == control.key and told[-1]['state'] == TASK_STATE.CANCELLED.value
    assert told[-1]['engine'] == {'availability': 'stopped'} and told[-1]['project_id'] == 'docBrain'

    # Status by the same id reads stopped; the token lookup finds the same control
    body = await status()
    assert (body['engineState'], body['controlId']) == ('stopped', control.control_id)
    assert await _attach(ts, ADDRESS, account, 'task.monitor') is control

    # The next request starts the new engine: the same id reads running
    await ts.ensure_engine(control)
    assert (await status())['engineState'] == 'running'
    assert await _attach(ts, ADDRESS, account, 'task.monitor') is control


def _task_listener(ts) -> MonitorCommands:
    """A connection of user-a subscribed to every run's task channel only, as a list of running pipelines is."""
    # The real subscription routing: '*' with the task bit, nothing else
    listener = MonitorCommands.__new__(MonitorCommands)
    listener._task_order = asyncio.Lock()
    listener._server = ts
    listener._monitors = {'*': EVENT_TYPE.TASK}
    listener._account_info = _account('user-a')
    listener.verify_permission = MagicMock()
    listener.send_event = AsyncMock()
    ts._connections = {1: listener}
    return listener


@pytest.mark.asyncio
async def test_a_moved_control_is_announced_ended_on_the_task_channel(catalog, engines):
    """A listener of the task channel alone hears the run end, saying it was restarted; it gets no status."""
    # A running control, and a connection listening to the task channel only
    ts = _server()
    control = await _start(ts, _pipeline())
    listener = _task_listener(ts)

    await _restart(ts, control, _rewired())

    # Exactly the lifecycle end, in the engine's shape, with the control's identity and the reason
    sent = [(call.args[0], call.kwargs['body']) for call in listener.send_event.await_args_list]
    assert [name for name, _ in sent] == ['apaevt_task']
    body = sent[0][1]
    assert (body['action'], body['reason'], body['projectId'], body['source']) == (
        'end',
        'restart',
        'docBrain',
        'webhook_1',
    )
    assert (body['project_id'], body['runKind'], body['controlId']) == ('docBrain', 'dev', control.key)
    assert body['name'] == control.display_name


@pytest.mark.asyncio
async def test_a_moved_controls_status_says_it_awaits_its_next_request(catalog, engines, released):
    """The explicit field is on the moved control's status only: never before the move, gone once a request runs it."""
    # A running control's status carries no such field
    ts = _server()
    control = await _start(ts, _pipeline())
    assert 'awaitingRequestAfterRestart' not in control.status_view()

    # A restart that keeps the engine says nothing of the kind
    await _restart(ts, control, _pipeline(instructions=['Be brief.']))
    await global_key_tests._drain(ts)
    assert 'awaitingRequestAfterRestart' not in control.status_view()

    # A restart that moves it: stopped, and saying why
    await _restart(ts, control, _rewired())
    status = control.status_view()
    assert status['awaitingRequestAfterRestart'] is True and status['state'] == TASK_STATE.CANCELLED.value

    # The next request starts the new engine: the field goes with the move
    await ts.ensure_engine(control)
    assert 'awaitingRequestAfterRestart' not in control.status_view()


@pytest.mark.asyncio
async def test_task_env_changed_carries_the_variable_names_on_the_wire(catalog, engines, deployments):
    """The DAP error packet names the variables in a list beside its code, never their values."""
    # A live control of the toned spec, running with one value
    ts = _server()
    conn = submit_tests._conn(ts, _caller())
    await _execute(conn, _toned(), env={TONE: 'dry'})

    # Through the dispatch, as a client's request goes: the handler's exception becomes the packet
    request = conn.build_request('execute', arguments={'pipeline': copy.deepcopy(_toned()), 'env': {TONE: 'warm'}})
    handled, packet = await conn._call_method(request, 'on_execute', None)

    assert handled and packet['success'] is False
    assert (packet['code'], packet['names']) == (TaskError.ENV_CHANGED, [TONE])
    assert 'warm' not in str(packet) and 'dry' not in str(packet)


@pytest.mark.asyncio
async def test_an_error_of_another_code_carries_no_extra_field_on_the_wire():
    """Only the fields a code declares ride the packet; the rest stay on the exception."""
    conn = submit_tests._conn(_server(), _caller())
    error = TaskError(TaskError.ENGINE_UNAVAILABLE, 'stopped', address='acme.docBrain.webhook_1', engineKey='k')

    packet = conn.build_exception({'seq': 1, 'command': 'execute'}, error)

    assert packet['code'] == TaskError.ENGINE_UNAVAILABLE
    assert not {'address', 'engineKey', 'names'} & set(packet)


@pytest.mark.asyncio
async def test_a_request_waiting_for_its_engine_when_a_restart_moves_the_spec_is_refused(catalog, engines, clock):
    """A start of the old key never takes the moved spec back onto it: the waiting request is told to send again."""
    ts = _server()
    control = await _start(ts, _pipeline(), ttl=3600)
    await sharing._idle_out(ts, clock)
    assert control.dormant

    async def slow_acquire(key, build, hold, address=''):
        """The start gate, with a restart landing while the request waits in it."""
        # The restart lands while this request is in the start gate
        await _restart(ts, control, _rewired())
        engine = build()
        hold(engine)
        return engine

    ts._acquire_engine = slow_acquire
    with pytest.raises(TaskError) as err:
        await ts.ensure_engine(control)

    assert err.value.code == TaskError.ENGINE_UNAVAILABLE and control.moved and not control.engine_starting


# =============================================================================
# A RESTART BETWEEN A REQUEST'S ENGINE AND ITS ADMISSION
# =============================================================================


@pytest.mark.asyncio
async def test_an_open_whose_engine_a_restart_let_go_during_its_credit_check_is_refused_to_send_again(
    catalog, engines, engine_log
):
    """The drain decided with no binding of the control there: the open is admitted nowhere; sent again, it runs on the new engine."""
    ts = _server()
    control = await _start(ts, _pipeline())
    old = control.task
    conn = _data_conn(ts, control)
    restarted = []

    async def credit_during_a_restart(checked):
        """The credit check, with a restart moving the control while it waits."""
        # Only the first open races; the second is the caller sending again
        if not restarted:
            restarted.append(await _restart(ts, checked, _rewired()))

    conn._require_credit = credit_during_a_restart
    with pytest.raises(TaskError) as err:
        await _open(conn)

    # Refused, to be sent again: nothing admitted on, or sent to, the engine the drain let go
    assert err.value.code == TaskError.ENGINE_UNAVAILABLE and 'send the request again' in str(err.value)
    assert engines == [(old, 'restart')] and old._bindings == {} and engine_log == []
    assert control.moved and control.draining == []

    # Sent again, the open starts the engine of the new key and runs there, held
    await _open(conn)
    new = control.task
    assert new is not old and new.engine_key == restarted[0]['engineKey'] and new.holds == {control.key}
    assert engine_log[-1]['engine'] is new and new.bindings_of(control.key) == 1


@pytest.mark.asyncio
async def test_a_submit_whose_engine_a_restart_moved_off_while_it_waited_for_running_never_runs_unheld(
    catalog, engines, deployments, data_path, monkeypatch
):
    """Another holder keeps the old engine running: the request is refused rather than run there without a hold."""
    ts = _server()
    conn = submit_tests._conn(ts, _caller())
    first = await submit_tests._submit(conn, pipeline=_pipeline(), data=b'a')
    control = ts._task_control[first['token']]
    old = control.task
    keeper = await _start(ts, sharing._copy())
    sent_before = len(data_path)
    waited = cmd_submit.wait_running

    async def a_restart_after_the_wait(engine):
        """The wait for running, and a restart moving the control just after it."""
        # The engine is running; the restart lands before the binding is admitted
        await waited(engine)
        await _restart(ts, control, _rewired())

    monkeypatch.setattr(cmd_submit, 'wait_running', a_restart_after_the_wait)
    with pytest.raises(TaskError) as err:
        await submit_tests._submit(conn, pipeline=_pipeline(), data=b'b')

    # Refused: nothing reached the engine its control no longer holds, and the request let go of the idle clock
    assert err.value.code == TaskError.ENGINE_UNAVAILABLE
    assert old.is_live and old.holds == {keeper.key} and old._bindings == {} and len(data_path) == sent_before
    assert control.moved and control.inflight == 0 and engines == []


@pytest.mark.asyncio
async def test_a_cleanup_close_that_outlives_its_submit_settles_the_drain_when_it_finishes(
    catalog, engines, deployments, monkeypatch
):
    """No further request is needed: the close ending is the last binding on the engine the control moved off."""
    ts = _server()
    monkeypatch.setattr(cmd_submit, 'CONST_SUBMIT_CLOSE_SECONDS', 0.05)
    closing = asyncio.Event()
    seen: Dict[str, Any] = {}

    async def send(self, request):
        """The engine: a restart lands during the write, which fails; the cleanup close waits."""
        arguments = request['arguments']
        sub = arguments['subcommand']
        if sub == 'write':
            # The control moves while its request is open here: this engine drains it
            seen['engine'] = self
            seen['control'] = ts._task_control[arguments['_caller']['controlId']]
            await _restart(ts, seen['control'], _rewired())
            raise TaskError(TaskError.CANCELLED, 'Pipe 1: the request was cancelled')
        if sub == 'close':
            await closing.wait()
        return {'body': {'pipeId': 1}}

    monkeypatch.setattr(TaskEngine, '_send_data', send)
    with pytest.raises(TaskError):
        await submit_tests._submit(submit_tests._conn(ts, _caller()), pipeline=_pipeline(), data=b'x')

    # The submit returned with its close still running: the drained engine keeps the hold
    old, control = seen['engine'], seen['control']
    assert control.finishing_on(old) and old.holds == {control.key} and engines == []

    # The close finishes: its binding ends and the drain lets go, with no request through the control
    closing.set()
    for _ in range(100):
        if engines:
            break
        await asyncio.sleep(0.01)
    await global_key_tests._drain(ts)
    assert engines == [(old, 'restart')] and control.draining == [] and old.holds == frozenset()


@pytest.mark.asyncio
async def test_a_control_told_its_engine_stopped_lets_go_of_the_engine_it_drained(catalog, engines):
    """The control is dropped on its next resolution, and its holds go by the hold rule: the drained engine stops."""
    ts = _server()
    control = await _start(ts, _pipeline())
    first = control.task
    # A request still open on the first engine when the restart moves the control
    first.admit_binding('still-open', control.key, None)
    await _restart(ts, control, _rewired())
    second = await ts.ensure_engine(control)
    assert control.finishing_on(first) and first.holds == {control.key} and second.holds == {control.key}

    # An operator stops the engine its spec runs on; its next resolution is refused
    await ts.stop_engine(second.engine_key)
    with pytest.raises(TaskError):
        await _attach(ts, ADDRESS, _account('user-a'), 'task.data')
    await global_key_tests._drain(ts)

    # Gone, and the engine it only finished a request on stopped with it, never left to its timer
    assert control.key not in ts._task_control
    assert engines == [(second, 'ops'), (first, 'ops')] and first.holds == frozenset()


# =============================================================================
# THE ENVIRONMENT RULES OF A SPEC CALL
# =============================================================================


@pytest.mark.asyncio
async def test_a_submit_with_other_values_puts_them_on_the_live_control_in_place(
    catalog, engines, deployments, data_path
):
    """The same control id answers, and the request runs with the new values."""
    ts = _server()
    conn = submit_tests._conn(ts, _caller())

    first = await submit_tests._submit(conn, pipeline=_toned(), data=b'a', env={TONE: 'dry'})
    second = await submit_tests._submit(conn, pipeline=_toned(), data=b'b', env={TONE: 'warm'})

    control = ts._task_control[first['token']]
    assert second['token'] == first['token'] and list(ts._task_control) == [control.key]
    assert control.env == {TONE: 'warm'} and second['ignored'] == []
    opens = [arguments for _engine, sub, arguments in data_path if sub == 'open']
    prompt = control.index_map.to_index('prompt_1')
    assert [o['_caller']['config'][prompt]['instructions'] for o in opens] == [['dry'], ['warm']]
    assert [o['_caller']['env'] for o in opens] == [{TONE: 'dry'}, {TONE: 'warm'}]


@pytest.mark.asyncio
async def test_a_submit_whose_values_move_a_self_driven_control_tells_the_end_before_the_new_engine_starts(
    catalog, engines, deployments, monkeypatch
):
    """A submit's values move a listener's control as a restart would, and are told as a restart tells them.

    The task channel hears the moved run end before the submit's own request starts the engine of the new values.
    """
    # A listener's control running with dry, a task-channel listener, and what happened recorded in order
    ts = _server()
    control = await _start_toned(ts, source='prompt_1')
    old = control.task
    listener = _task_listener(ts)
    order = []
    announce = ts._announce_moved
    started = TaskEngine.start_task

    async def recorded_announcement(moved):
        """The move's announcement, recorded once told."""
        await announce(moved)
        order.append('end told')

    async def recorded_start(self):
        """The engine start, recorded in the order of what happened."""
        order.append('engine started')
        await started(self)

    ts._announce_moved = recorded_announcement
    monkeypatch.setattr(TaskEngine, 'start_task', recorded_start)

    # The same spec submitted with warm: put on the live control in place, which moves it
    result = await ts.start_task(
        {'command': 'execute', 'arguments': {'pipeline': dict(_toned(), source='prompt_1')}},
        MagicMock(),
        client_id='user-a',
        user_id='user-a',
        team_id='team-1',
        org_id='org-1',
        developer_id='acme',
        caller_env={TONE: 'warm'},
        apply_env=True,
    )

    # The same control, on a new engine of its values; its move was told first, and the barrier is down
    assert result['token'] == control.control_id and control.env == {TONE: 'warm'}
    assert control.task is not old and not control.moved and control.restarting is None
    assert order == ['end told', 'engine started']
    assert [(action, key) for action, key, _ in _task_events(listener)] == [('end', control.key)]


@pytest.mark.asyncio
async def test_a_use_with_other_values_and_use_existing_attaches_and_lists_env(catalog, engines, deployments):
    """The live control keeps its values; the reply names what was not applied."""
    ts = _server()
    conn = submit_tests._conn(ts, _caller())
    first = await _execute(conn, _toned(), env={TONE: 'dry'})

    again = await _execute(conn, _toned(), env={TONE: 'warm'}, useExisting=True)

    control = ts._task_control[first['token']]
    assert again['token'] == first['token'] and again['ignored'] == ['env'] and control.env == {TONE: 'dry'}
    assert first['ignored'] == []


@pytest.mark.asyncio
async def test_use_existing_on_another_spec_lists_pipeline(catalog, engines, deployments):
    """The running spec is kept, and the reply says the submitted one was not applied."""
    ts = _server()
    conn = submit_tests._conn(ts, _caller())
    first = await _execute(conn, _pipeline())

    again = await _execute(conn, _pipeline(instructions=['Be brief.']), useExisting=True)

    assert again['token'] == first['token'] and again['ignored'] == ['pipeline']


@pytest.mark.asyncio
async def test_a_use_with_other_values_is_refused_naming_the_variables_never_the_values(catalog, engines, deployments):
    """TASK_ENV_CHANGED names which variables differ and both ways out; nothing changes."""
    ts = _server()
    conn = submit_tests._conn(ts, _caller())
    first = await _execute(conn, _toned(), env={TONE: 'dry'})
    control = ts._task_control[first['token']]

    with pytest.raises(TaskError) as err:
        await _execute(conn, _toned(), env={TONE: 'warm'})

    message = str(err.value)
    assert err.value.code == TaskError.ENV_CHANGED and err.value.names == [TONE] and TONE in message
    assert 'dry' not in message and 'warm' not in message
    assert 'restart' in message and 'useExisting' in message
    assert list(ts._task_control) == [control.key] and control.env == {TONE: 'dry'}

    # The same values reuse it as before
    same = await _execute(conn, _toned(), env={TONE: 'dry'})
    assert same['token'] == first['token'] and same['ignored'] == []


@pytest.mark.asyncio
async def test_a_changed_stored_setting_counts_as_other_values(catalog, engines, deployments, monkeypatch):
    """No override at all: the team's saved value changed, so the newly resolved values differ."""
    values = {'tone': 'dry'}

    async def merged(user_id, org_id, team_id):
        """The saved settings as they are now."""
        return {TONE: values['tone']}

    monkeypatch.setattr(deployments, 'get_merged_env', merged)
    ts = _server()
    conn = submit_tests._conn(ts, _caller())
    await _execute(conn, _toned())

    values['tone'] = 'warm'
    with pytest.raises(TaskError) as err:
        await _execute(conn, _toned())
    assert err.value.code == TaskError.ENV_CHANGED and err.value.names == [TONE]


@pytest.mark.asyncio
async def test_a_name_call_ignores_an_env_and_says_so(catalog, engines, deployments, data_path):
    """A published rung never takes a caller's values: they are listed in ``ignored``, the control's stay."""
    ts = _server()
    deployments.deploy('=team/team-1', pipeline=_toned())
    conn = submit_tests._conn(ts, _caller())

    body = await submit_tests._submit(conn, name=ADDRESS, data=b'x', env={TONE: 'warm'})

    control = ts._task_control[body['token']]
    assert body['ignored'] == ['env'] and control.env.get(TONE) != 'warm'


# =============================================================================
# TWO CALLS IN THE START GATE: THE VALUES DECIDE THERE TOO
# =============================================================================


async def _racing_toned(ts, monkeypatch, tones, **arguments):
    """
    Start the toned pipeline once per tone, all of them passing the lookup before any registers.

    Another project of the same shape holds the engine's start gate while the calls pass the lookup (no control of
    theirs exists yet) and queue behind it; only then is the gate released.

    Args:
        ts: The server.
        monkeypatch: pytest's monkeypatch, for the held engine start.
        tones: One ``ROCKETRIDE_TONE`` value per call.
        **arguments: Further ``start_task`` keyword arguments for every call (``apply_env``).

    Returns:
        Each call's result or exception, in the order of ``tones``, after the holder's.

    Raises:
        AssertionError: A call ended before every call reached the gate (it failed early), or not every call
            reached it within the deadline; every call still running is then cancelled and joined first, since one
            that never reached the gate would never end on the gate's release.
    """
    # Step 1: the engine start waits for the release; every arrival at the gate is counted, and the last one
    # expected says so
    release = asyncio.Event()
    expected = 1 + len(tones)
    all_arrived = asyncio.Event()

    async def held_start(self):
        """An engine that comes up once released."""
        await release.wait()
        self.state = EngineState.STARTING
        self._confirm_running()

    monkeypatch.setattr(TaskEngine, 'start_task', held_start)
    arrivals = []
    try_start_lock = ts._engines.try_start_lock

    async def counting(key):
        """The gate's lock, counting who reached it and signalling when everyone has."""
        arrivals.append(key)
        if len(arrivals) == expected:
            all_arrived.set()
        return await try_start_lock(key)

    monkeypatch.setattr(ts._engines, 'try_start_lock', counting)

    # Step 2: the holder, then the calls, every one of them queued at the gate before it opens
    def start(pipeline, tone):
        """One spec call of the toned pipeline with its own value."""
        return ts.start_task(
            {'command': 'execute', 'arguments': {'pipeline': pipeline}},
            MagicMock(),
            client_id='user-a',
            user_id='user-a',
            team_id='team-1',
            org_id='org-1',
            developer_id='acme',
            caller_env={TONE: tone},
            **arguments,
        )

    holder = asyncio.ensure_future(start(sharing._copy(instructions=['${' + TONE + '}']), tones[0]))
    calls = [asyncio.ensure_future(start(_toned(), tone)) for tone in tones]
    tasks = [holder, *calls]

    # Step 3: wait, with a deadline, for every call at the gate or for a call ending first: nothing can end
    # before the gate opens, so one that did failed before it reached the gate
    arrived = asyncio.ensure_future(all_arrived.wait())
    reached = False
    try:
        done, _ = await asyncio.wait([arrived, *tasks], timeout=5, return_when=asyncio.FIRST_COMPLETED)
        early = [task for task in tasks if task in done]
        assert not early, f'a call ended before every call reached the gate: {early[0].exception()!r}'
        assert arrived in done, f'only {len(arrivals)} of {expected} calls reached the gate'
        reached = True
    finally:
        # Step 4: the gate opens either way. Every call reached it: each ends on the release and is collected.
        # The checkpoint failed: a call stalled before the gate never ends on the release, so every call still
        # running is cancelled. Either way every call and the arrival wait are joined, so none outlives the test:
        # an engine start runs inside the call that began it (a cancelled one rolls back there), so no start or
        # registration is left running once the calls are joined
        arrived.cancel()
        release.set()
        if not reached:
            for task in tasks:
                task.cancel()
        results = await asyncio.gather(*tasks, return_exceptions=True)
        await asyncio.gather(arrived, return_exceptions=True)
    return results


@pytest.mark.asyncio
async def test_two_uses_of_other_values_in_the_gate_are_one_control_and_one_refusal(catalog, deployments, monkeypatch):
    """The second use finds the first registered in the gate: it is refused naming the variable, as it would be in sequence."""
    ts = _server()

    _, first, second = await _racing_toned(ts, monkeypatch, ['dry', 'warm'])

    # One control of the spec runs, with the first call's value; the second call is refused, naming the variable
    assert isinstance(second, TaskError) and second.code == TaskError.ENV_CHANGED and second.names == [TONE]
    controls = [c for c in ts._task_control.values() if c.project_id == 'docBrain']
    assert len(controls) == 1 and controls[0].control_id == first['token'] and controls[0].env == {TONE: 'dry'}


@pytest.mark.asyncio
async def test_two_submits_of_other_values_in_the_gate_put_the_second_values_on_the_one_control(
    catalog, deployments, monkeypatch, released
):
    """The second submit finds the first registered in the gate: its values go on that control in place."""
    ts = _server()

    _, first, second = await _racing_toned(ts, monkeypatch, ['dry', 'warm'], apply_env=True)
    await global_key_tests._drain(ts)

    # One control, the same id answered to both, running with the second call's value
    controls = [c for c in ts._task_control.values() if c.project_id == 'docBrain']
    assert len(controls) == 1 and first['token'] == second['token'] == controls[0].control_id
    assert controls[0].env == {TONE: 'warm'}


# =============================================================================
# WHAT A RESTART CHECKS AGAIN, AND WHAT IT LEAVES TO THE NEXT REQUEST
# =============================================================================


@pytest.mark.asyncio
async def test_a_restart_of_a_public_control_never_installs_a_spec_with_roots(catalog, engines):
    """@public runs no pipeline that declares roots: a restart of a caller's public control is refused as a start is."""
    # A caller's own control on the store rung, and everything a refused restart must leave as it was
    ts = _server()
    control = await sharing._publish(ts, _pipeline(), user='user-a')
    before = _snapshot(control)

    with pytest.raises(PermissionError, match='declares roots'):
        await _restart(ts, control, dict(_pipeline(), roots=['@team/kb']))

    assert _snapshot(control) == before and ts._task_control[control.key] is control


@pytest.mark.asyncio
async def test_a_restart_that_shortens_the_ttl_runs_it_from_the_restart(catalog, engines, clock):
    """A ttl lowered at a restart counts from the restart, not from the control's last request."""
    ts = _server()
    control = await _start(ts, _pipeline(), ttl=600)

    # 100 s after the last request, the restart sets 60 s
    clock.advance(100)
    await _restart(ts, control, _pipeline(), ttl=60)

    # 59 s on it is still there; at 60 s it goes
    clock.advance(59)
    await ts._ttl_cycle()
    assert ts._task_control[control.key] is control
    clock.advance(1)
    await ts._ttl_cycle()
    assert control.key not in ts._task_control


@pytest.mark.asyncio
async def test_a_restart_that_omits_its_settings_keeps_those_a_restart_set_while_it_was_checked(catalog, engines):
    """The first restart sends no ttl and no trace level; a second sets both while the first is checked: they stay."""
    # A running control, and the restart checks, during the first of which a second restart lands
    ts = _server()
    control = await _start(ts, _pipeline(), ttl=600)
    checks = ts._build_spec
    checked = []

    async def a_restart_during_the_first_checks(candidate, *args, **kwargs):
        """The checks of a restart; while the first one's run, another restart sets both settings."""
        # Only the first restart's checks host the other one, whose own checks come through here too
        checked.append(candidate)
        if len(checked) == 1:
            await _restart(ts, control, _pipeline(), ttl=60, pipelineTraceLevel='full')
        return await checks(candidate, *args, **kwargs)

    ts._build_spec = a_restart_during_the_first_checks
    await _restart(ts, control, _pipeline())

    # Both settings are the second restart's: the first one omitted them, so it keeps what the control has
    assert len(checked) == 2 and (control.ttl, control.trace_level) == (60, 'full')


@pytest.mark.asyncio
async def test_a_restart_whose_engine_an_operator_stopped_during_its_checks_is_refused(catalog, engines):
    """The restart is refused as the next lookup would refuse it, never applied to a control about to be dropped."""
    # A running control, and the restart's own checks, which an operator's stop interrupts below
    ts = _server()
    control = await _start(ts, _pipeline())
    engine = control.task
    checks = ts._build_spec

    async def stopped_during_the_checks(*args, **kwargs):
        """The restart's checks, with an operator stopping the engine while they run."""
        await ts.stop_engine(engine.engine_key)
        return await checks(*args, **kwargs)

    ts._build_spec = stopped_during_the_checks
    with pytest.raises(TaskError) as err:
        await _restart(ts, control, _rewired())

    assert err.value.code == TaskError.ENGINE_UNAVAILABLE and control.key not in ts._task_control
    assert not control.moved


@pytest.mark.asyncio
async def test_a_control_terminated_while_its_restart_settles_the_drains_is_refused(catalog, engines):
    """The restart is refused as for any control that is gone."""
    # A started control, and the restart's drain settling, after which the control is terminated
    ts = _server()
    started = await ts.start_task(
        {'command': 'execute', 'arguments': {'pipeline': _pipeline()}},
        MagicMock(),
        client_id='user-a',
        user_id='user-a',
        team_id='team-1',
        org_id='org-1',
        developer_id='acme',
    )
    control = ts._task_control[started['token']]
    settle = ts.settle_drains

    async def terminated_while_settling(settled):
        """The drains settling, with the control terminated before the restart goes on."""
        # The settling itself, then the terminate that lands while the restart is suspended here
        await settle(settled)
        await ts.stop_task(settled.key)

    # The restart moves the control, so it settles the drains, and comes back to a control that is gone
    ts.settle_drains = terminated_while_settling
    with pytest.raises(PermissionError):
        await _restart(ts, control, _rewired())

    # Gone, and its barrier is down
    assert control.key not in ts._task_control and control.restarting is None


def _held_stop(monkeypatch) -> SimpleNamespace:
    """
    Hold every engine stop at a gate, the way a slow process exit holds a real one.

    A stop marks its engine stopping, says it is under way (``entered``),
    waits for ``gate``, then ends the engine; each engine's teardown ends
    with its own stop. Every engine a caller waits on for its teardown is
    recorded in ``waited``, every stop in ``stopped``.

    Args:
        monkeypatch: The test's monkeypatch, over the ``engines`` fixture's stop.

    Returns:
        A namespace of ``entered``, ``gate``, ``stopped`` and ``waited``.
    """
    # Step 1: the events the test drives, and what happened
    held = SimpleNamespace(entered=asyncio.Event(), gate=asyncio.Event(), stopped=[], waited=[])
    torn_down: Dict[int, asyncio.Event] = {}

    def teardown_of(engine) -> asyncio.Event:
        """The event set once ``engine``'s own stop has finished."""
        return torn_down.setdefault(id(engine), asyncio.Event())

    async def stop(self, reason='user'):
        """A stop held at the gate: the engine reads stopping until the test releases it."""
        held.stopped.append((self, reason))
        self.state = EngineState.STOPPING
        held.entered.set()
        await held.gate.wait()
        self._stop_reason = reason
        self.state = EngineState.STOPPED
        self._status.state = 6  # CANCELLED
        teardown_of(self).set()

    async def terminated(self):
        """The wait for this engine's teardown, recorded by engine."""
        held.waited.append(self)
        await teardown_of(self).wait()

    # Step 2: every engine stop and teardown wait goes through them
    monkeypatch.setattr(TaskEngine, 'stop_task', stop)
    monkeypatch.setattr(TaskEngine, 'wait_terminated', terminated)
    return held


@pytest.mark.asyncio
async def test_a_restart_while_a_terminate_stops_the_engine_is_refused_and_the_stop_waits_on_that_engine(
    catalog, engines, monkeypatch
):
    """The terminate ends the engine it stopped: a restart meanwhile is refused, and no new engine keeps the task up."""
    # A running control whose engine stop the test holds
    ts = _server()
    control = await _start(ts, _pipeline())
    engine = control.task
    held = _held_stop(monkeypatch)

    # The terminate is under way, held inside the engine's stop
    stop = asyncio.ensure_future(ts.stop_task(control.key))
    await asyncio.wait_for(held.entered.wait(), 5)

    # A restart now is refused: it would move the control onto an engine the stop never stops. A request through
    # the control then finds no new engine to start either
    with pytest.raises(TaskError) as err:
        await _restart(ts, control, _pipeline())
    assert err.value.code == TaskError.STOPPED and not control.moved
    assert await ts.ensure_engine(control) is engine

    # Released, the stop ends at once (never the 30 s teardown bound), having waited on the engine it stopped
    held.gate.set()
    assert await asyncio.wait_for(stop, 5) is True
    assert held.waited == [engine] and held.stopped == [(engine, 'user')]
    assert control.key not in ts._task_control and dict(ts._engines) == {}


@pytest.mark.asyncio
async def test_a_restart_while_an_idle_expiry_stops_the_engine_is_refused_and_the_control_goes(
    catalog, engines, clock, monkeypatch
):
    """The idle expiry stops through the same path: a restart meanwhile cannot keep the expired task alive."""
    # A control with a 60 s ttl whose engine stop the test holds
    ts = _server()
    control = await _start(ts, _pipeline(), ttl=60)
    engine = control.task
    held = _held_stop(monkeypatch)

    # Its ttl passes: the pass releases it, held inside the engine's stop
    clock.advance(60)
    cycle = asyncio.ensure_future(ts._ttl_cycle())
    await asyncio.wait_for(held.entered.wait(), 5)

    # A restart now is refused
    with pytest.raises(TaskError) as err:
        await _restart(ts, control, _pipeline())
    assert err.value.code == TaskError.STOPPED and not control.moved

    # Released, the pass and its stop, which runs as a task of its own (_ttl_stop), end at once: the control
    # removed and its engine the only one stopped or waited on
    held.gate.set()
    await asyncio.wait_for(cycle, 5)
    await asyncio.wait_for(asyncio.gather(*ts._ttl_stops), 5)
    assert held.stopped == [(engine, 'ttl')] and held.waited == [engine]
    assert control.key not in ts._task_control


@pytest.mark.asyncio
async def test_a_terminate_whose_engine_does_not_finish_stopping_says_so_and_keeps_refusing_restarts(
    catalog, engines, monkeypatch
):
    """A teardown past its bound is no success: the control stays for the cleanup pass, still refusing a restart."""
    # A running control whose engine's teardown never finishes, under a short bound
    ts = _server()
    control = await _start(ts, _pipeline())
    engine = control.task

    async def never_torn_down(self):
        """A teardown that never finishes."""
        await asyncio.Event().wait()

    monkeypatch.setattr(TaskEngine, 'wait_terminated', never_torn_down)
    monkeypatch.setattr(task_server_module, 'CONST_TEARDOWN_WAIT_TIMEOUT', 0.05)

    # The stop says it did not finish, and leaves the control registered and marked
    assert await asyncio.wait_for(ts.stop_task(control.key), 5) is False
    assert ts._task_control.get(control.key) is control and control.stopping == 1
    assert engines == [(engine, 'user')]

    # A restart afterwards is still refused: the control is ending
    with pytest.raises(TaskError) as err:
        await _restart(ts, control, _pipeline())
    assert err.value.code == TaskError.STOPPED and not control.moved


def _removals(ts) -> list:
    """Record the id of every control the server announces removed (its ``task_removed`` dashboard event)."""
    removed: list = []
    broadcast = ts.broadcast_server_event

    async def recording(event_type, body, **kwargs):
        """Note a removal, then broadcast as before."""
        if body.get('body', {}).get('action') == 'task_removed':
            removed.append(body['body']['taskId'])
        return await broadcast(event_type, body, **kwargs)

    ts.broadcast_server_event = recording
    return removed


@pytest.mark.asyncio
async def test_a_release_while_a_terminate_stops_the_engine_removes_the_control_once(catalog, engines, monkeypatch):
    """A team release landing while a terminate's engine stop is held: one removal, one stop, nothing comes back."""
    # A running control whose engine stop the test holds, its terminate under way
    ts = _server()
    control = await _start(ts, _pipeline())
    engine = control.task
    held = _held_stop(monkeypatch)
    removed = _removals(ts)
    stop = asyncio.ensure_future(ts.stop_task(control.key))
    await asyncio.wait_for(held.entered.wait(), 5)

    # The team's release (another process's deletion, heard on the bus) comes in meanwhile
    release = asyncio.ensure_future(ts.release_team_holds('org-1', 'team-1'))
    await asyncio.sleep(0)

    # Released, both end: the release removed the control, the stop finds it gone and removes nothing more
    held.gate.set()
    assert await asyncio.wait_for(release, 5) == 1
    assert await asyncio.wait_for(stop, 5) is True
    assert removed == [control.id]
    assert held.stopped == [(engine, 'user')]
    assert control.key not in ts._task_control and dict(ts._engines) == {}

    # Nothing brings it back: a restart is refused, and so is the next request through it
    with pytest.raises((TaskError, PermissionError)):
        await _restart(ts, control, _pipeline())
    assert control.key not in ts._task_control


@pytest.mark.asyncio
async def test_a_release_racing_a_terminate_to_remove_the_control_is_no_failure(catalog, engines, monkeypatch):
    """A stop and a release both removing one control: one removal, and the release reports no failed hold."""
    # Two controls sharing an engine (the terminate only removes its own), the end of a run held at a gate
    ts = _server()
    first = await _start(ts, _pipeline(), user='user-a')
    second = await _start(ts, sharing._copy(), user='user-a')
    assert first.task is second.task
    removed = _removals(ts)
    entered, gate = asyncio.Event(), asyncio.Event()
    announce = ts._announce_ended

    async def held_announce(control, reason):
        """The run's end, told to its listeners, held until the test releases it."""
        entered.set()
        await gate.wait()
        return await announce(control, reason)

    monkeypatch.setattr(ts, '_announce_ended', held_announce)

    # The terminate of the first is under way, and the team's release reaches the same control meanwhile
    stop = asyncio.ensure_future(ts.stop_task(first.key))
    await asyncio.wait_for(entered.wait(), 5)
    release = asyncio.ensure_future(ts.release_team_holds('org-1', 'team-1'))
    await asyncio.sleep(0)

    # Released: the stop removes the first, the release finds it gone (no failure) and removes the second
    gate.set()
    assert await asyncio.wait_for(stop, 5) is True
    assert await asyncio.wait_for(release, 5) == 1
    assert sorted(removed) == sorted([first.id, second.id])
    assert dict(ts._task_control) == {}


@pytest.mark.asyncio
async def test_a_submit_waiting_to_apply_its_values_when_a_terminate_begins_is_refused(
    catalog, engines, deployments, monkeypatch
):
    """A submit's values would move the control as a restart does: refused while the terminate ends it."""
    # A control running the toned spec with dry, its barrier held as a request telling its begin would hold it
    ts = _server()
    control = await _start_toned(ts)
    engine = control.task
    held = _held_stop(monkeypatch)
    gate, (waiting, _) = _barrier_held(control)

    # A submit of the running spec with warm waits on the barrier; a terminate begins meanwhile
    submit = asyncio.ensure_future(_submit_toned(ts, 'warm'))
    stop = None
    finished = None
    try:
        await asyncio.wait_for(waiting.wait(), 5)
        stop = asyncio.ensure_future(ts.stop_task(control.key))
        await asyncio.wait_for(held.entered.wait(), 5)
    finally:
        # The barrier lifts as its holder lifts it, the submit is joined, then the stop is released and joined
        gate.set()
        control.restarting = None
        (refused,) = await asyncio.wait_for(asyncio.gather(submit, return_exceptions=True), 5)
        held.gate.set()
        if stop is not None:
            finished = await asyncio.wait_for(stop, 5)

    # Refused with none of the submitted values on the control; the stop ended the engine it stopped
    assert isinstance(refused, TaskError) and refused.code == TaskError.STOPPED
    assert control.env == {TONE: 'dry'} and not control.moved
    assert finished is True and held.waited == [engine] and control.key not in ts._task_control


@pytest.mark.asyncio
async def test_the_moved_runs_end_reaches_listeners_before_the_new_engine_starts(catalog, engines, monkeypatch):
    """A request racing the restart waits for the announcement: the end is told before the new engine's begin."""
    # A running control with a task-channel listener; what happened is recorded in order
    ts = _server()
    control = await _start(ts, _pipeline())
    listener = _task_listener(ts)
    order, racing = [], []
    announce = ts._announce_moved
    started = TaskEngine.start_task

    async def slow_announcement(moved):
        """The announcement, with a request through the control arriving just before it is told."""
        # The request reaches the control while the move is committed but not yet told
        racing.append(asyncio.ensure_future(ts.ensure_engine(moved)))
        await asyncio.sleep(0)
        await announce(moved)
        order.append('end told')

    async def recorded_start(self):
        """The engine start, recorded in the order of what happened."""
        order.append('engine started')
        await started(self)

    ts._announce_moved = slow_announcement
    monkeypatch.setattr(TaskEngine, 'start_task', recorded_start)
    await _restart(ts, control, _rewired())
    await racing[0]

    # The end was told first; the racing request then started the engine of the new key
    assert order == ['end told', 'engine started'] and not control.moved
    assert listener.send_event.await_args_list[0].args[0] == 'apaevt_task'


def _task_events(listener) -> list:
    """The ``(action, controlId, engineKey)`` of every task-channel event ``listener`` received, in order."""
    # Each event the listener was sent, read off its body
    bodies = [call.kwargs['body'] for call in listener.send_event.await_args_list if call.args[0] == 'apaevt_task']
    return [(body['action'], body['controlId'], body.get('engineKey')) for body in bodies]


@pytest.mark.asyncio
async def test_a_moved_control_joining_a_running_engine_is_told_begun_once(catalog, engines):
    """The engine of its new key already runs for another control: the join starts nothing, so the server tells the begin.

    Two requests race to wake the control; only the one whose hold moved it onto the engine tells it, once.
    """
    # The moved control's new shape already runs, for another project of the same owner
    ts = _server()
    control = await _start(ts, _pipeline())
    other = await _start(ts, dict(_rewired(), project_id='docBrainCopy'))
    await _restart(ts, control, _rewired())
    assert control.moved and control.spec_engine_key == other.task.engine_key
    listener = _task_listener(ts)

    first, second = await asyncio.gather(ts.ensure_engine(control), ts.ensure_engine(control))

    # Both answer the running engine; the listener heard the control's run begin, once, on that engine
    assert first is second is other.task and control.task is other.task and not control.moved
    assert _task_events(listener) == [('begin', control.key, other.task.engine_key)]


@pytest.mark.asyncio
async def test_a_dormant_control_joining_the_engine_another_holder_started_again_is_told_begun(catalog, engines, clock):
    """Its engine stopped on its timer and another holder's request started it again: the join tells the begin."""
    # Two controls of one engine, both dormant once it stops on its inactivity timer
    ts = _server()
    control = await _start(ts, _pipeline(), ttl=3600)
    keeper = await _start(ts, sharing._copy(), ttl=3600)
    await sharing._idle_out(ts, clock)
    assert control.dormant and keeper.dormant

    # The keeper's request starts the engine again (that start tells its own holders); the control's joins it
    started = await ts.ensure_engine(keeper)
    listener = _task_listener(ts)
    joined = await ts.ensure_engine(control)

    # The join told the control's begin, once, naming the engine
    assert joined is started and control.task is started
    assert _task_events(listener) == [('begin', control.key, started.engine_key)]


@pytest.mark.asyncio
async def test_a_restart_during_a_joins_begin_waits_for_it_so_its_end_comes_after(catalog, engines):
    """The join's begin is still on its way when a restart moves the control again: the restart waits for it.

    Every listener is sent the begin before the later move's end, never the end first and a stale begin after it.
    """
    # A moved control whose new shape already runs for another project of the same owner, and a listener
    ts = _server()
    control = await _start(ts, _pipeline())
    other = await _start(ts, dict(_rewired(), project_id='docBrainCopy'))
    await _restart(ts, control, _rewired())
    listener = _task_listener(ts)
    reached, release = asyncio.Event(), asyncio.Event()
    announce = ts._announce_joined

    async def held_begin(joined, engine):
        """The join's begin, held on its way until the test lets it go."""
        reached.set()
        await release.wait()
        await announce(joined, engine)

    # The request joins the running engine; its begin is held while being told
    ts._announce_joined = held_begin
    calls = [asyncio.ensure_future(ts.ensure_engine(control))]
    try:
        await asyncio.wait_for(reached.wait(), 5)
        barrier = control.restarting
        assert barrier is not None and control.task is other.task and not control.moved

        # The restart's wait on the join's barrier is seen, so the test knows it is waiting
        waiting = asyncio.Event()
        wait = barrier.wait

        async def seen_wait():
            """The barrier's wait, saying someone waits on it."""
            waiting.set()
            return await wait()

        barrier.wait = seen_wait

        # A restart moving the control again arrives meanwhile: it waits, nothing of it applied yet
        calls.append(asyncio.ensure_future(_restart(ts, control, _rewired('table'))))
        await asyncio.wait_for(waiting.wait(), 5)
        assert not calls[1].done() and not control.moved
    finally:
        # The begin goes on whatever was checked above, and every call made is joined, the restart when there is one
        release.set()
        results = await asyncio.wait_for(asyncio.gather(*calls, return_exceptions=True), 5)

    # The begin went first, then the move's end; the barrier is down and the control moved
    assert not [result for result in results if isinstance(result, BaseException)]
    assert [(action, key) for action, key, _ in _task_events(listener)] == [
        ('begin', control.key),
        ('end', control.key),
    ]
    assert control.restarting is None and control.moved


@pytest.mark.asyncio
async def test_a_request_whose_spec_a_restart_replaced_in_the_gate_builds_nothing(catalog, engines, monkeypatch):
    """A restart under the same key while the request waited in the start gate: its captured pair is refused, not built.

    The key alone cannot tell: the restart put a new spec and a new pending shape on the control under the same
    engine key, and the request would build the new spec with the old shape's default values.
    """
    # A moved control, and the start gate of its new key held as another starter of that key would hold it
    ts = _server()
    control = await _start(ts, _pipeline())
    await _restart(ts, control, _rewired())
    key = control.spec_engine_key
    take = ts._engines.try_start_lock
    await take(key)
    arrived = asyncio.Event()

    async def arriving(gate_key):
        """The gate's lock, saying when the request reached it."""
        arrived.set()
        return await take(gate_key)

    monkeypatch.setattr(ts._engines, 'try_start_lock', arriving)
    request = asyncio.ensure_future(ts.ensure_engine(control))
    try:
        # The request waits in the gate; a restart of the same spec lands: the same key, a new spec and shape
        await asyncio.wait_for(arrived.wait(), 5)
        await _restart(ts, control, _rewired())
        assert control.spec_engine_key == key
    finally:
        ts._engines.release_lock(key)

    # The request is refused as a restart during its start, and nothing was built for the pair it held
    with pytest.raises(TaskError) as err:
        await asyncio.wait_for(request, 5)
    assert err.value.code == TaskError.ENGINE_UNAVAILABLE and 'restarted' in str(err.value)
    assert key not in dict(ts._engines) and control.moved

    # The next request starts the engine of the spec on the control now
    engine = await ts.ensure_engine(control)
    assert engine.engine_key == key and control.task is engine and not control.moved


@pytest.mark.asyncio
async def test_a_later_restart_waits_for_an_earlier_one_still_telling_its_move(catalog, engines, monkeypatch):
    """The earlier restart's barrier stays until its end is told: a later restart neither replaces nor clears it.

    A request arriving meanwhile waits on that barrier too, so no engine starts before the moved run's end is told.
    """
    # A running control whose first restart is held inside the announcement of its move
    ts = _server()
    control = await _start(ts, _pipeline())
    reached, release = asyncio.Event(), asyncio.Event()
    order = []
    announce = ts._announce_moved
    started = TaskEngine.start_task

    async def held_announcement(moved):
        """The move's announcement, held until the test lets it go, recorded when told."""
        reached.set()
        await release.wait()
        await announce(moved)
        order.append('end told')

    async def recorded_start(self):
        """The engine start, recorded in the order of what happened."""
        order.append('engine started')
        await started(self)

    ts._announce_moved = held_announcement
    monkeypatch.setattr(TaskEngine, 'start_task', recorded_start)
    first = asyncio.ensure_future(_restart(ts, control, _rewired()))
    await _reach_or_join(reached, first)
    barrier = control.restarting

    # Every wait on the first restart's barrier is counted, so the test knows when both latecomers are waiting
    waiting = asyncio.Event()
    waiters = []
    wait = barrier.wait

    async def counted_wait():
        """The barrier's wait, counting who waits on it."""
        waiters.append(True)
        if len(waiters) == 2:
            waiting.set()
        return await wait()

    barrier.wait = counted_wait

    # A second restart and a request arrive while the first is still telling its move: both wait on its barrier
    second = asyncio.ensure_future(_restart(ts, control, _rewired('table')))
    request = asyncio.ensure_future(ts.ensure_engine(control))
    try:
        await asyncio.wait_for(waiting.wait(), 5)
        assert control.restarting is barrier and not second.done() and not request.done()
    finally:
        # The announcement goes on whatever was checked above, and every call is joined
        release.set()
        results = await asyncio.wait_for(asyncio.gather(first, second, request, return_exceptions=True), 5)

    # Both restarts finish, the barrier is cleared by its own restart, and the engine started only after the end
    assert not [result for result in results if isinstance(result, BaseException)]
    assert control.restarting is None
    assert order.index('end told') < order.index('engine started')


@pytest.mark.asyncio
async def test_a_restarted_self_driven_control_never_shares_an_engine_with_another_holder(
    catalog, engines, deployments
):
    """One owner's two self-driven controls of one shape run two engines (R199); a restart moves only its own.

    A self-driven source's engine serves exactly one control, so a listener restarted on other values
    never finds another holder's engine running its old values: the keeper's engine runs on untouched,
    and the restarted control's next request runs on the new values.
    """
    # Two controls of one owner, one self-driven shape, both started with dry: two engines
    ts = _server()
    control = await _start_toned(ts, source='prompt_1')
    keeper = await _start_toned(ts, source='prompt_1', base=sharing._copy(instructions=['${' + TONE + '}']))
    old, kept = control.task, keeper.task
    assert old is not kept and old.self_driven and kept.self_driven
    assert old.holds == {control.key} and kept.holds == {keeper.key}

    # Restarted with warm: only the control moves; the keeper's engine runs on as it was
    await _restart(ts, control, dict(_toned(), source='prompt_1'), env={TONE: 'warm'})
    assert control.moved and kept.is_live and kept.holds == {keeper.key} and keeper.task is kept

    # The control's next request runs on the new values, on an engine of its own
    new = await ts.ensure_engine(control)
    assert new is not kept and new.started_env == {TONE: 'warm'} and new.holds == {control.key}


@pytest.mark.asyncio
async def test_a_restart_during_a_start_that_fails_keeps_its_own_pending_shape(catalog, engines, monkeypatch):
    """The failed start's rollback leaves the restart's shape in place: the next request starts the newest spec."""
    # A control moved by one restart; the start its next request makes is interrupted by a second restart
    ts = _server()
    control = await _start(ts, _pipeline())
    await _restart(ts, control, _rewired('text'))
    started = TaskEngine.start_task
    restarted = []

    async def failing_after_a_restart(self):
        """An engine start during which the control is restarted again, and which then fails."""
        restarted.append(await _restart(ts, control, _rewired('table')))
        raise RuntimeError('the engine did not start')

    monkeypatch.setattr(TaskEngine, 'start_task', failing_after_a_restart)
    with pytest.raises(RuntimeError):
        await ts.ensure_engine(control)

    # The restart's shape is the pending one, and the next request starts it
    assert control.moved and control.moved_to.key == restarted[0]['engineKey'] == control.spec_engine_key
    monkeypatch.setattr(TaskEngine, 'start_task', started)
    engine = await ts.ensure_engine(control)
    assert engine.engine_key == restarted[0]['engineKey'] and not control.moved


def _held_start(monkeypatch) -> tuple:
    """
    Hold every engine start until the test lets it go, then start it.

    Args:
        monkeypatch: pytest's monkeypatch, for the engine start.

    Returns:
        ``(reached, release, held)``: set when a start is waiting; set it to let the start go on; every engine whose
        start came here, in order.
    """
    # Step 1: the two signals, the engines held, and the start being held
    reached, release = asyncio.Event(), asyncio.Event()
    held = []
    started = TaskEngine.start_task

    async def held_start(self):
        """An engine start that waits for the test, then comes up."""
        held.append(self)
        reached.set()
        await release.wait()
        await started(self)

    # Step 2: every start goes through it
    monkeypatch.setattr(TaskEngine, 'start_task', held_start)
    return reached, release, held


@pytest.mark.asyncio
async def test_a_request_cancelled_while_its_engine_starts_rolls_the_control_back(catalog, engines, monkeypatch):
    """A request withdrawn mid-start ends cancelled and leaves the control as a failed start leaves it.

    The rollback runs in the request itself: the control is still moved and holds nothing of the engine that never
    finished starting, which left the pool, and the next request starts the engine of its spec.
    """
    # A moved control whose next request's engine start is held
    ts = _server()
    control = await _start(ts, _pipeline())
    old = control.task
    await _restart(ts, control, _rewired())
    reached, release, held = _held_start(monkeypatch)

    # The request is cancelled while its engine starts: it ends cancelled. One that never gets there is joined
    request = asyncio.ensure_future(ts.ensure_engine(control))
    await _reach_or_join(reached, request)
    request.cancel()
    with pytest.raises(asyncio.CancelledError):
        await request

    # Rolled back by then: still moved, on the engine it ran before; the unstarted engine holds nothing, out of the pool
    (unstarted,) = held
    assert control.moved and control.task is old and not control.engine_starting
    assert unstarted.holds == frozenset() and dict(ts._engines) == {}

    # The next request starts the engine of its spec
    release.set()
    engine = await ts.ensure_engine(control)
    assert engine is not unstarted and not control.moved and engine.state is EngineState.RUNNING
    assert dict(ts._engines) == {engine.engine_key: engine} and engine.holds == {control.key}


@pytest.mark.asyncio
async def test_a_request_cancelled_in_the_gate_leaves_the_hold_another_request_took(catalog, engines, monkeypatch):
    """Only what a request took is rolled back: one cancelled while it waits behind another's start undoes nothing.

    Two requests wake the moved control together; the first takes the hold and starts the engine, the second waits in
    the gate behind it and is withdrawn. The control stays on the engine being started, which then comes up.
    """
    # A moved control, the gate of its new key held so both requests queue in it, and every engine start held
    ts = _server()
    control = await _start(ts, _pipeline())
    await _restart(ts, control, _rewired())
    key = control.spec_engine_key
    reached, release, held = _held_start(monkeypatch)
    take = ts._engines.try_start_lock
    await take(key)
    callers, queued = [], asyncio.Event()

    async def counted(gate_key):
        """The gate's lock, saying when both requests wait for it, in the order they will get it."""
        # Each request is recorded as it reaches the lock, and the second one says both are there
        callers.append(asyncio.current_task())
        if len(callers) == 2:
            queued.set()
        return await take(gate_key)

    monkeypatch.setattr(ts._engines, 'try_start_lock', counted)
    requests = [asyncio.ensure_future(ts.ensure_engine(control)) for _ in range(2)]
    try:
        # Both wait in the gate; let go of it, and the first one in takes the hold and starts the engine
        try:
            await asyncio.wait_for(queued.wait(), 5)
        finally:
            ts._engines.release_lock(key)
        await asyncio.wait_for(reached.wait(), 5)
        starter, waiter = callers

        # The request still waiting in the gate is withdrawn: the hold the other took stays
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter
        (starting,) = held
        assert control.task is starting and starting.holds == {control.key} and not control.moved
    finally:
        # The held start goes on whatever was checked above, and both requests are joined
        release.set()
        results = await asyncio.wait_for(asyncio.gather(*requests, return_exceptions=True), 5)

    # The start came up, and the request that made it answers with it
    engine = results[requests.index(starter)]
    assert engine is starting and control.task is engine and engine.state is EngineState.RUNNING


@pytest.mark.asyncio
async def test_a_control_reads_starting_while_another_request_still_waits_in_the_gate(catalog, engines, monkeypatch):
    """Two requests wait to start the moved control's engine; the one withdrawn leaves the other's start reported.

    The control reads 'starting' while any request through it is in the start gate, not until the first one leaves.
    """
    # A moved control, and the start gate of its new key held so both requests queue in it
    ts = _server()
    control = await _start(ts, _pipeline())
    await _restart(ts, control, _rewired())
    key = control.spec_engine_key
    take = ts._engines.try_start_lock
    await take(key)
    arrivals, queued = [], asyncio.Event()

    async def counted(gate_key):
        """The gate's lock, saying when both requests wait for it."""
        # Each request is counted as it reaches the lock, and the second one says both are there
        arrivals.append(gate_key)
        if len(arrivals) == 2:
            queued.set()
        return await take(gate_key)

    monkeypatch.setattr(ts._engines, 'try_start_lock', counted)
    requests = [asyncio.ensure_future(ts.ensure_engine(control)) for _ in range(2)]
    try:
        # Both wait in the gate; one is withdrawn, and the control still reads starting for the other
        await asyncio.wait_for(queued.wait(), 5)
        requests[0].cancel()
        await asyncio.gather(requests[0], return_exceptions=True)
        assert control.engine_state == 'starting'
    finally:
        # The gate lets go whatever was checked above, and both requests are joined
        ts._engines.release_lock(key)
        results = await asyncio.wait_for(asyncio.gather(*requests, return_exceptions=True), 5)

    # The other request started the engine, and once it left the gate nothing reads starting
    assert results[1] is control.task and control.engine_state == 'running' and not control.engine_starting


@pytest.mark.asyncio
async def test_a_start_cancelled_while_its_engine_starts_leaves_nothing_registered(catalog, engines, monkeypatch):
    """The call that creates the control is withdrawn mid-start: no control and no engine stay.

    Nothing the call registered outlives it.
    """
    # The engine start of a new control is held
    ts = _server()
    reached, release, held = _held_start(monkeypatch)
    conn = MagicMock()

    def launch():
        """The start of the pipeline through ``conn``."""
        return ts.start_task(
            {'command': 'execute', 'arguments': {'pipeline': _pipeline()}},
            conn,
            client_id='user-a',
            user_id='user-a',
            team_id='team-1',
            org_id='org-1',
            developer_id='acme',
        )

    # The call is cancelled while the engine starts; one that never gets there is joined, its own error raised
    call = asyncio.ensure_future(launch())
    await _reach_or_join(reached, call)
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call

    # Rolled back in the call: nothing registered, and the unstarted engine holds nothing, out of the pool
    (unstarted,) = held
    assert list(ts._task_control.values()) == []
    assert unstarted.holds == frozenset() and dict(ts._engines) == {}

    # The same launch again starts the pipeline from the beginning
    release.set()
    result = await launch()
    control = ts._task_control[result['token']]
    assert control.task.state is EngineState.RUNNING


@pytest.mark.asyncio
async def test_a_submit_whose_control_a_restart_moved_while_it_waited_is_refused(catalog, engines, deployments):
    """The submit chose the control for running its spec; a restart queued ahead of it put another spec on it first.

    The submit is refused as a request is whose control was restarted while its engine started, never putting its
    spec back over the restart's: the control keeps the restart's spec, and no second control is made.
    """
    # A control running the toned spec with dry, its barrier held as a request telling its begin would hold it
    ts = _server()
    control = await _start_toned(ts)
    gate = asyncio.Event()
    control.restarting = gate
    first, second = asyncio.Event(), asyncio.Event()
    waiters = []
    wait = gate.wait

    async def counted_wait():
        """The barrier's wait, saying when the first and the second caller wait on it."""
        # Each waiter is counted as it arrives, and says which one it is
        waiters.append(True)
        (first if len(waiters) == 1 else second).set()
        return await wait()

    gate.wait = counted_wait

    # A restart onto another spec waits first; then a submit of the running spec with warm
    calls = []
    try:
        calls.append(asyncio.ensure_future(_restart(ts, control, _rewired())))
        await asyncio.wait_for(first.wait(), 5)
        calls.append(
            asyncio.ensure_future(
                ts.start_task(
                    {'command': 'execute', 'arguments': {'pipeline': _toned()}},
                    MagicMock(),
                    client_id='user-a',
                    user_id='user-a',
                    team_id='team-1',
                    org_id='org-1',
                    developer_id='acme',
                    caller_env={TONE: 'warm'},
                    apply_env=True,
                )
            )
        )
        await asyncio.wait_for(second.wait(), 5)
    finally:
        # The barrier lifts as its holder lifts it, and every call made is joined whatever was checked above
        gate.set()
        control.restarting = None
        results = await asyncio.wait_for(asyncio.gather(*calls, return_exceptions=True), 5)

    # The restart went first and applied; the submit was refused, and the control keeps the restart's spec
    restarted, refused = results
    assert not isinstance(restarted, BaseException) and restarted['token'] == control.control_id
    assert isinstance(refused, TaskError) and refused.code == TaskError.ENGINE_UNAVAILABLE
    assert control.moved and control.spec_engine_key == restarted['engineKey'] and control.env.get(TONE) != 'warm'
    assert list(ts._task_control) == [control.key]


def _barrier_held(control) -> tuple:
    """
    Raise ``control``'s barrier as a request telling its begin would, saying when the first and second caller wait.

    Args:
        control: The control whose barrier the test holds.

    Returns:
        ``(gate, (first, second))``: the barrier, which the test lifts by setting it and clearing
        ``control.restarting``, and the events set as the first and the second caller wait on it.
    """
    # Step 1: the barrier, up as its holder would raise it, and one event per waiter
    gate = asyncio.Event()
    control.restarting = gate
    arrived = (asyncio.Event(), asyncio.Event())
    waiters = []
    wait = gate.wait

    async def counted_wait():
        """The barrier's wait, saying when the first and the second caller wait on it."""
        # Each waiter is counted as it arrives, and says which one it is
        waiters.append(True)
        arrived[min(len(waiters), 2) - 1].set()
        return await wait()

    # Step 2: every wait on it goes through the count
    gate.wait = counted_wait
    return gate, arrived


def _submit_toned(ts, tone: str):
    """A submit of the toned pipeline as user-a with ``tone``, applying other values in place: the call, not awaited."""
    # The same spec call _start_toned makes, as a submit (apply_env) with the caller's own value
    return ts.start_task(
        {'command': 'execute', 'arguments': {'pipeline': _toned()}},
        MagicMock(),
        client_id='user-a',
        user_id='user-a',
        team_id='team-1',
        org_id='org-1',
        developer_id='acme',
        caller_env={TONE: tone},
        apply_env=True,
    )


@pytest.mark.asyncio
async def test_a_submit_whose_parameters_map_a_restart_changed_while_it_waited_is_refused(
    catalog, engines, deployments
):
    """A restart that keeps both keys still put another pipeline on the control: the submit never puts its own back.

    The submitted spec still matches by its configuration, roots and engine; only the parameters map differs, and the
    submit would have restored the one the restart replaced, with the parameter the restart exposed gone.
    """
    # A control running the toned spec with dry, its barrier held as a request telling its begin would hold it
    ts = _server()
    control = await _start_toned(ts)
    gate, (first, second) = _barrier_held(control)
    exposed = _pipeline(instructions=['${' + TONE + '}'], parameters={'tone': 'prompt_1.instructions'})

    # A restart exposing a parameter, with the same values, waits first; then a submit of the running spec with warm
    calls = []
    try:
        calls.append(asyncio.ensure_future(_restart(ts, control, exposed, env={TONE: 'dry'})))
        await asyncio.wait_for(first.wait(), 5)
        calls.append(asyncio.ensure_future(_submit_toned(ts, 'warm')))
        await asyncio.wait_for(second.wait(), 5)
    finally:
        # The barrier lifts as its holder lifts it, and every call made is joined whatever was checked above
        gate.set()
        control.restarting = None
        results = await asyncio.wait_for(asyncio.gather(*calls, return_exceptions=True), 5)

    # The restart applied in place; the submit was refused, and the control keeps the parameter and the values
    restarted, refused = results
    assert not isinstance(restarted, BaseException) and not control.moved
    assert isinstance(refused, TaskError) and refused.code == TaskError.ENGINE_UNAVAILABLE
    assert control.parameters == {'tone': 'prompt_1.instructions'} and control.env == {TONE: 'dry'}


@pytest.mark.asyncio
async def test_a_submit_whose_engine_an_operator_stopped_while_it_waited_is_refused(catalog, engines, deployments):
    """The submit is refused once, as a restart is, never applied to a control the next lookup would drop."""
    # A control running the toned spec with dry, its barrier held as a request telling its begin would hold it
    ts = _server()
    control = await _start_toned(ts)
    engine = control.task
    gate, (waiting, _) = _barrier_held(control)

    # A submit of the running spec with warm waits on the barrier; an operator stops the engine meanwhile
    submit = asyncio.ensure_future(_submit_toned(ts, 'warm'))
    try:
        await asyncio.wait_for(waiting.wait(), 5)
        await ts.stop_engine(engine.engine_key)
    finally:
        # The barrier lifts as its holder lifts it, and the submit is joined whatever was checked above
        gate.set()
        control.restarting = None
        (refused,) = await asyncio.wait_for(asyncio.gather(submit, return_exceptions=True), 5)

    # Refused as the stop is told, the control dropped with none of the submitted values on it and nothing started
    assert isinstance(refused, TaskError) and refused.code == TaskError.ENGINE_UNAVAILABLE
    assert control.key not in ts._task_control and control.env == {TONE: 'dry'} and not control.moved
    assert list(ts._engines) == []


@pytest.mark.asyncio
async def test_a_flow_event_from_the_drained_engine_names_components_as_its_request_opened_them(
    catalog, engines, engine_log
):
    """The request still open on the engine a restart left reports by the old pipeline's ids, the next one by the new."""
    # A request open on the first engine, then a restart onto another shape whose prompt is called brief_1
    ts = _server()
    control = await _start(ts, _pipeline())
    old = control.task
    conn = _data_conn(ts, control)
    await _open(conn)
    index = control.index_map.to_index('prompt_1')
    renamed = _rewired()
    renamed['components'][1]['id'] = 'brief_1'
    await _restart(ts, control, renamed)
    assert control.finishing_on(old) and control.index_map.to_id(index) != 'prompt_1'

    # The old engine's event is named by the pipeline its request opened under; the control's own by the new one
    from_old = {'op': 'enter', 'component': str(index)}
    old._author_flow(control.key, from_old)
    assert from_old['component'] == 'prompt_1'
    own = control.author_flow({'op': 'enter', 'component': str(index)})
    assert own['component'] == control.index_map.to_id(index)


# =============================================================================
# A RESTART BY ANOTHER PERSON KEEPS THE PIPELINE
# =============================================================================


def _person(user: str, *, org: str = 'org-1', org_admin: bool = False, sys_admin: bool = False) -> AccountInfo:
    """
    A session of ``user`` in ``org``: a member of team-1 with task.control there.

    Args:
        user: The user id.
        org: The active org.
        org_admin: The session holds org.admin in that org (and no team permission of its own).
        sys_admin: The session holds sys.admin.

    Returns:
        The account.
    """
    team_permissions = [] if org_admin else ['task.control', 'task.data', 'task.monitor']
    return AccountInfo(
        auth='rr_key',
        userId=user,
        devTeam='team-1',
        sysPermissions=['sys.admin'] if sys_admin else [],
        organization={
            'id': org,
            'name': '',
            'permissions': ['org.admin'] if org_admin else [],
            'teams': [{'id': 'team-1', 'name': '', 'permissions': team_permissions}],
            'developerId': 'acme',
        },
    )


async def _restart_as(ts, control, pipeline, account: AccountInfo, *, conn=None, **arguments) -> Dict[str, Any]:
    """Restart ``control`` with ``pipeline`` as ``account`` through ``conn`` (a new one when None); the reply body."""
    conn = conn if conn is not None else MagicMock()
    conn._account_info = account
    request = {'arguments': {'token': control.control_id, 'pipeline': copy.deepcopy(pipeline), **arguments}}
    return await ts.restart_task(request, conn=conn)


async def _team_run(ts, pipeline, *, person: str = 'user-a'):
    """
    A team-1 publication's run on the team rung: ``person``'s own control of it, or an unattended one.

    Args:
        ts: The server.
        pipeline: The published pipeline.
        person: The caller the control runs for; '' for an unattended run
            (a run-now or a schedule), which has no person.

    Returns:
        The control.
    """
    request = {'command': 'execute', 'arguments': {'pipeline': copy.deepcopy(pipeline)}}
    result = await ts.start_task(
        request,
        MagicMock(),
        client_id=person,
        user_id=person,
        team_id='team-1',
        org_id='org-1',
        run_kind='deploy',
        owner_kind='team',
        rung='team',
        developer_id='acme',
        deployment=DeploymentRef(org_id='org-1', team_id='=team/team-1', project_id=pipeline['project_id']),
        caller_id=person,
        env_team='team-1',
    )
    return ts._task_control[result['token']]


def _by_component_id(pipeline: Dict[str, Any]) -> Dict[str, Any]:
    """The pipeline with its components listed by id: the order the engine gives them no meaning."""
    return {**pipeline, 'components': sorted(pipeline['components'], key=lambda component: component['id'])}


def _one_more_node() -> Dict[str, Any]:
    """The pipeline with one more node wired to the webhook."""
    return _pipeline(
        extra={
            'id': 'prompt_2',
            'provider': 'prompt',
            'config': {},
            'input': [{'lane': 'questions', 'from': 'webhook_1'}],
        }
    )


@pytest.mark.asyncio
async def test_another_person_restarting_a_persons_team_run_with_another_node_is_refused(catalog, engines):
    """A teammate with task.control restarts user-a's team run with one more node: refused, the run as it was."""
    ts = _server()
    control = await _team_run(ts, _pipeline())
    before = _snapshot(control)

    with pytest.raises(PermissionError) as err:
        await _restart_as(ts, control, _one_more_node(), _person('user-b'))

    assert 'Only the person this run belongs to' in str(err.value)
    assert getattr(err.value, 'code', None) == TaskError.PERMISSION_DENIED
    assert _snapshot(control) == before and engines == []


@pytest.mark.asyncio
async def test_another_person_restarting_with_a_changed_config_value_is_refused(catalog, engines):
    """One config value apart is a changed pipeline: refused for a teammate."""
    ts = _server()
    control = await _team_run(ts, _pipeline(instructions=['Be brief.']))
    before = _snapshot(control)

    with pytest.raises(PermissionError):
        await _restart_as(ts, control, _pipeline(instructions=['Be thorough.']), _person('user-b'))

    assert _snapshot(control) == before


@pytest.mark.asyncio
async def test_another_person_restarting_with_another_source_provider_is_refused(catalog, engines):
    """The source id held, its provider changed: a changed pipeline, refused for a teammate."""
    ts = _server()
    control = await _team_run(ts, _pipeline())
    before = _snapshot(control)
    swapped = _pipeline()
    swapped['components'][0]['provider'] = 'tool_pipe'

    with pytest.raises(PermissionError):
        await _restart_as(ts, control, swapped, _person('user-b'))

    assert _snapshot(control) == before and control.provider == 'webhook'


@pytest.mark.asyncio
async def test_another_person_restarting_with_the_same_pipeline_reordered_is_accepted(catalog, engines):
    """The components listed in another order, every object's keys in another order: the same pipeline."""
    ts = _server()
    control = await _team_run(ts, _pipeline(instructions=['Be brief.']))
    stored = copy.deepcopy(control.pipeline)
    reordered = _pipeline(instructions=['Be brief.'])
    reordered['components'] = [
        {key: component[key] for key in reversed(list(component))} for component in reversed(reordered['components'])
    ]
    reordered = {key: reordered[key] for key in reversed(list(reordered))}

    result = await _restart_as(ts, control, reordered, _person('user-b'))

    assert result['token'] == control.control_id and ts._task_control[control.key] is control
    assert _by_component_id(control.pipeline) == _by_component_id(stored)


@pytest.mark.asyncio
async def test_another_persons_accepted_restart_leaves_whose_run_it_is_unchanged(catalog, engines):
    """
    A teammate restarts user-a's team run unchanged: the run is still user-a's, and the restarter owns nothing of it.

    No connection owns a control (``_set_caller_settings`` takes the restarter's conn and keeps nothing of it), so
    every field that says whose run this is, who pays and whose environment it reads stays as its start set it.
    """
    ts = _server()
    control = await _team_run(ts, _pipeline())
    fields = ('client_id', 'userId', 'caller_id', 'teamId', 'orgId', 'env_team', 'owner_kind', 'run_kind', 'key')
    before = {field: getattr(control, field) for field in fields}
    assert before['client_id'] == 'user-a'

    result = await _restart_as(ts, control, _pipeline(), _person('user-b'))

    assert result['token'] == control.control_id and ts._task_control[control.key] is control
    assert {field: getattr(control, field) for field in fields} == before


@pytest.mark.asyncio
async def test_another_person_restarting_unchanged_keeps_the_runs_environment_exactly(
    catalog, engines, deployments, monkeypatch
):
    """sys.admin restarts user-a's @spec run unchanged with values of their own: the run's values stay as they were."""
    chains = []

    async def merged(user_id, org_id, team_id):
        chains.append(user_id)
        return {TONE: f'from {user_id}'}

    monkeypatch.setattr(deployments, 'get_merged_env', merged)
    ts = _server()
    control = await _start_toned(ts)
    before_env, before_key = dict(control.env), control.global_key
    assert before_env == {TONE: 'dry'}
    chains.clear()

    result = await _restart_as(ts, control, _toned(), _person('user-z', sys_admin=True), env={TONE: 'loud'})

    # Accepted, and the rebuilt run resolves the environment it had: not the
    # restarter's request values, not a chain of the restarter's
    assert result['token'] == control.control_id
    assert control.env == before_env and control.global_key == before_key
    assert 'user-z' not in chains and all(user == 'user-a' for user in chains)


@pytest.mark.asyncio
async def test_another_persons_restart_installs_the_runs_values_with_no_chain_read(
    catalog, engines, deployments, monkeypatch
):
    """
    The run's values go on as they are: a chain that fails now keeps them, and a name its start left unresolved stays so.

    Resolved again through a chain, a failure would answer no values at all, and a value saved since would fill a name
    the run ran without: either changes the run another person only restarted.
    """
    extra = 'ROCKETRIDE_EXTRA'
    pipeline = _pipeline(instructions=['${' + TONE + '}', '${' + extra + '}'])

    async def without_extra(user_id, org_id, team_id):
        return {}

    monkeypatch.setattr(deployments, 'get_merged_env', without_extra)
    ts = _server()
    control = await _start_toned(ts, base=pipeline)
    before_env, before_key = dict(control.env), control.global_key
    assert before_env == {TONE: 'dry'}

    # A value saved since the start: another person's restart never picks it up
    async def with_extra(user_id, org_id, team_id):
        return {extra: 'saved since'}

    monkeypatch.setattr(deployments, 'get_merged_env', with_extra)
    await _restart_as(ts, control, pipeline, _person('user-z', sys_admin=True))
    assert control.env == before_env and control.global_key == before_key

    # The chain failing now: the run's values are still installed whole
    async def broken(user_id, org_id, team_id):
        raise ConnectionError('the account cannot answer')

    monkeypatch.setattr(deployments, 'get_merged_env', broken)
    await _restart_as(ts, control, pipeline, _person('user-z', sys_admin=True))
    assert control.env == before_env and control.global_key == before_key


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'owner_type, self_driven, frozen',
    [
        # The run's own engine: a user-owned one, or a source that drives itself (one engine per control)
        ('user', False, True),
        ('user', True, True),
        ('team', True, True),
        ('org', True, True),
        # An engine every caller of the publication shares: its default stays its owner's chain
        ('team', False, False),
        ('org', False, False),
    ],
)
async def test_another_persons_restart_freezes_the_engine_default_only_where_the_engine_is_the_runs(
    catalog, engines, deployments, monkeypatch, owner_type, self_driven, frozen
):
    """
    With the run's values kept, the engine's default environment is that snapshot wherever the engine is the run's alone.

    A chain read again would fill a name the run left unresolved with a value saved since, and a self-driven source
    reads the engine's default, not the control's values.
    """

    async def saved_since(user_id, org_id, team_id):
        return {'ROCKETRIDE_EXTRA': 'saved since'}

    monkeypatch.setattr(deployments, 'get_merged_env', saved_since)
    ts = _server()
    control = await _team_run(ts, _pipeline())
    monkeypatch.setattr(type(control), 'owner_type', property(lambda self: owner_type), raising=False)
    kept = {TONE: 'dry'}

    source = ts._engine_env_source(control, dict(kept), False, self_driven, kept)

    # Not frozen: a team- or org-owned shared engine's default is its owner's chain alone (no person's values)
    assert (await source()) == (kept if frozen else {'ROCKETRIDE_EXTRA': 'saved since'})
    # No values kept (an own-person restart, a start): the owner's chain, read now
    assert (await ts._engine_env_source(control, {}, False, self_driven, None)()) == {'ROCKETRIDE_EXTRA': 'saved since'}
    # A shared engine has no default environment
    assert ts._engine_env_source(control, {}, True, self_driven, kept) is None


@pytest.mark.asyncio
async def test_another_persons_restart_records_no_requirements_and_the_persons_own_restart_does(
    catalog, engines, monkeypatch
):
    """Another person's restart runs the run's own pipeline: it records none, so a refused one cannot overwrite the person's."""
    calls = []
    real = task_server_module.resolve_credentials

    async def resolve(control, told=None, *, record=True):
        calls.append(record)
        return await real(control, told, record=record)

    monkeypatch.setattr(task_server_module, 'resolve_credentials', resolve)
    ts = _server()
    control = await _team_run(ts, _pipeline())
    calls.clear()

    await _restart_as(ts, control, _pipeline(), _person('user-b'))
    await _restart_as(ts, control, _pipeline(), _person('user-a'))

    assert calls == [False, True]


@pytest.mark.asyncio
async def test_another_persons_restart_is_refused_when_the_runs_person_restarted_it_meanwhile(
    catalog, engines, monkeypatch
):
    """
    A teammate's restart compared with P0 waits in its build while user-a restarts with P1: it never installs P0.

    The comparison is made again after the awaits, before the barrier goes up, so the teammate is told to restart
    again and the run keeps user-a's newer pipeline.
    """
    ts = _server()
    control = await _team_run(ts, _pipeline(instructions=['Be brief.']))
    build = task_server_module.TaskServer._build_spec
    entered, gate = asyncio.Event(), asyncio.Event()

    async def held(self, candidate, launch_args, **kwargs):
        # Only another person's restart carries the run's values to keep: that one waits in its build
        if kwargs.get('kept_env') is not None:
            entered.set()
            await gate.wait()
        return await build(self, candidate, launch_args, **kwargs)

    monkeypatch.setattr(task_server_module.TaskServer, '_build_spec', held)
    teammate = asyncio.ensure_future(_restart_as(ts, control, _pipeline(instructions=['Be brief.']), _person('user-b')))
    await asyncio.wait_for(entered.wait(), timeout=5)

    await _restart_as(ts, control, _pipeline(instructions=['Be thorough.']), _person('user-a'))
    newer = copy.deepcopy(control.pipeline)
    gate.set()

    with pytest.raises(PermissionError) as err:
        await asyncio.wait_for(teammate, timeout=5)
    assert 'restarted it while your restart was being prepared' in str(err.value)
    assert getattr(err.value, 'code', None) == TaskError.PERMISSION_DENIED
    assert control.pipeline == newer and 'Be thorough.' in str(control.pipeline)


@pytest.mark.asyncio
async def test_sys_admin_restarting_a_persons_run_with_a_change_is_refused(catalog, engines):
    """sys.admin reaches every run, and is no exception: user-a's @spec run is not changed by them."""
    ts = _server()
    control = await _start(ts, _pipeline(), user='user-a')
    before = _snapshot(control)

    with pytest.raises(PermissionError):
        await _restart_as(ts, control, _rewired(), _person('user-z', sys_admin=True))

    assert _snapshot(control) == before and engines == []


@pytest.mark.asyncio
async def test_an_org_admin_restarting_a_persons_team_run_with_a_change_is_refused(catalog, engines):
    """An org admin holds task.control on every team run of the org, and still restarts user-a's run unchanged only."""
    ts = _server()
    control = await _team_run(ts, _pipeline())
    before = _snapshot(control)

    with pytest.raises(PermissionError):
        await _restart_as(ts, control, _rewired(), _person('user-c', org_admin=True))

    assert _snapshot(control) == before


@pytest.mark.asyncio
async def test_the_runs_own_person_restarts_it_with_a_change(catalog, engines):
    """user-a restarts their own team run with another node: accepted, as before."""
    ts = _server()
    control = await _team_run(ts, _pipeline())

    result = await _restart_as(ts, control, _one_more_node(), _person('user-a'))

    assert result['token'] == control.control_id
    assert [component['id'] for component in control.pipeline['components']] == ['webhook_1', 'prompt_1', 'prompt_2']


@pytest.mark.asyncio
async def test_the_runs_own_person_in_another_org_restarts_it_unchanged_only(catalog, engines):
    """The person is the user in the run's org: user-a acting in another org restarts their @spec run unchanged only."""
    ts = _server()
    control = await _start(ts, _pipeline(), user='user-a')
    before = _snapshot(control)

    with pytest.raises(PermissionError):
        await _restart_as(ts, control, _rewired(), _person('user-a', org='org-2'))

    assert _snapshot(control) == before


@pytest.mark.asyncio
async def test_a_run_with_no_person_is_restarted_with_a_change_by_a_teammate(catalog, engines):
    """An unattended team run walks no personal layer: a teammate with task.control changes it."""
    ts = _server()
    control = await _team_run(ts, _pipeline(), person='')
    assert control.userId == '' and control.caller_id == ''

    result = await _restart_as(ts, control, _one_more_node(), _person('user-b'))

    assert result['token'] == control.control_id
    assert [component['id'] for component in control.pipeline['components']] == ['webhook_1', 'prompt_1', 'prompt_2']


@pytest.mark.asyncio
async def test_a_refused_restart_writes_no_requirement_and_names_no_connection(catalog, engines, monkeypatch):
    """Refused before anything resolves: the person's requirements are not written and no connection id goes out."""
    written = []

    async def resolve(control):
        # What the credential step does for a node of the person's: it writes
        # the pipeline's nodes as the person's requirements, then refuses
        # naming the person's connection
        written.append((control.userId, [component['id'] for component in control.pipeline['components']]))
        raise TaskError(
            TaskError.AUTH_REQUIRED,
            'The pipeline needs a credential for prompt_2',
            missing=[{'node': 'prompt_2', 'credentialId': 'row-of-user-a'}],
        )

    ts = _server()
    control = await _team_run(ts, _pipeline())
    monkeypatch.setattr(task_server_module, 'resolve_credentials', resolve)

    with pytest.raises(PermissionError) as err:
        await _restart_as(ts, control, _one_more_node(), _person('user-b'))

    assert written == []
    assert getattr(err.value, 'missing', None) is None and 'row-of-user-a' not in str(err.value)


@pytest.mark.asyncio
async def test_another_persons_restart_keeps_the_runs_threads(catalog, engines):
    """user-a's @spec run on 8 threads, restarted by sys.admin asking for 2: it stays on its engine of 8."""
    ts = _server()
    control = await _start(ts, _pipeline(), user='user-a', threads=8)
    engine = control.task
    assert engine._threads == 8

    result = await _restart_as(ts, control, _pipeline(), _person('user-z', sys_admin=True), threads=2)

    assert result['engineKey'] == engine.engine_key and control.task is engine and not control.moved


@pytest.mark.asyncio
async def test_another_persons_restart_keeps_the_runs_arguments(catalog, engines):
    """user-a's @spec run with its own engine arguments, restarted by sys.admin with others: the run's stay."""
    ts = _server()
    control = await _start(ts, _pipeline(), user='user-a', args=['--alpha'])
    engine = control.task

    result = await _restart_as(ts, control, _pipeline(), _person('user-z', sys_admin=True), args=['--beta'])

    assert result['engineKey'] == engine.engine_key and control.task is engine and not control.moved
    assert engine._launch_args.get('args') == ['--alpha']


@pytest.mark.asyncio
async def test_another_persons_restart_keeps_the_runs_trace_level(catalog, engines):
    """A teammate's restart asking for full tracing leaves user-a's run at its own trace level."""
    ts = _server()
    control = await _team_run(ts, _pipeline())
    level = control.trace_level
    assert level != 'full'

    await _restart_as(ts, control, _pipeline(), _person('user-b'), pipelineTraceLevel='full')

    assert control.trace_level == level


@pytest.mark.asyncio
async def test_another_persons_restart_keeps_the_roots_its_person_resolved(catalog, engines):
    """A root declared by team name resolved through user-a's session at the start, never through the restarter's."""
    ts = _server()
    owner = _person('user-a')
    owner.organization['teams'] = [
        {'id': 'team-1', 'name': 'Development', 'permissions': ['task.control', 'task.store']}
    ]
    pipeline = dict(_pipeline(), roots=['@Development/kb'])
    started = await ts.start_task(
        {'command': 'execute', 'arguments': {'pipeline': copy.deepcopy(pipeline)}},
        MagicMock(),
        client_id='user-a',
        user_id='user-a',
        team_id='team-1',
        org_id='org-1',
        developer_id='acme',
        owner_account=owner,
    )
    control = ts._task_control[started['token']]
    roots = control.roots
    assert [root.ref_id for root in roots] == ['team-1']

    # sys.admin's own session names no team "Development"
    result = await _restart_as(ts, control, pipeline, _person('user-z', sys_admin=True))

    assert result['token'] == control.control_id and control.roots == roots


@pytest.mark.asyncio
async def test_another_persons_restart_names_the_request_fields_it_ignored(catalog, engines):
    """The reply lists the fields the run kept its own of, by name; the log line names them and quotes no value."""
    ts = _server()
    control = await _team_run(ts, _pipeline())

    result = await _restart_as(
        ts,
        control,
        _pipeline(),
        _person('user-b'),
        env={TONE: 'loud'},
        threads=2,
        args=['--beta'],
        pipelineTraceLevel='full',
    )

    assert result['ignored'] == ['env', 'threads', 'args', 'pipelineTraceLevel']
    logged = [str(call.args[0]) for call in ts.debug_message.call_args_list if 'kept its own' in str(call.args[0])]
    assert len(logged) == 1 and 'pipelineTraceLevel' in logged[0]
    assert not any(value in logged[0] for value in ('loud', '--beta', 'full'))
    # And the env names it did not apply, by name
    assert result['droppedEnv'] == [TONE]


def _dropped_lines(ts) -> list:
    """The server's log lines naming a restart's dropped env names."""
    return [
        str(call.args[0]) for call in ts.debug_message.call_args_list if 'without the env values' in str(call.args[0])
    ]


@pytest.mark.asyncio
async def test_a_restart_of_a_team_deployments_run_names_the_env_names_it_dropped(catalog, engines):
    """A team deployment's run takes no caller values: its own person's restart drops every name sent, and says so."""
    ts = _server()
    control = await _team_run(ts, _pipeline())
    before = dict(control.env)

    result = await _restart_as(ts, control, _pipeline(), _person('user-a'), env={TONE: 'loud', 'PLAIN_NAME': 'quiet'})

    assert result['droppedEnv'] == ['PLAIN_NAME', TONE] and 'ignored' not in result
    assert control.env == before and TONE not in control.env
    # The log names them, and quotes no value
    [line] = _dropped_lines(ts)
    assert TONE in line and 'PLAIN_NAME' in line and 'loud' not in line and 'quiet' not in line


@pytest.mark.asyncio
async def test_a_spec_restart_names_only_the_names_outside_the_namespace(catalog, engines):
    """A spec run's own restart applies its ROCKETRIDE_* values; a name outside the namespace is dropped, named."""
    ts = _server()
    control = await _start_toned(ts)

    result = await _restart(ts, control, _toned(), env={TONE: 'warm', 'PLAIN_NAME': 'quiet'})

    assert control.env == {TONE: 'warm'}
    assert result['droppedEnv'] == ['PLAIN_NAME']
    assert 'quiet' not in str(result) and 'quiet' not in ' '.join(_dropped_lines(ts))


@pytest.mark.asyncio
async def test_a_spec_restart_that_applies_every_name_names_none(catalog, engines):
    ts = _server()
    control = await _start_toned(ts)

    result = await _restart(ts, control, _toned(), env={TONE: 'warm'})

    assert control.env == {TONE: 'warm'} and 'droppedEnv' not in result and _dropped_lines(ts) == []


@pytest.mark.asyncio
async def test_another_persons_restart_keeps_the_runs_ttl_and_names_it(catalog, engines):
    """A teammate's restart asking for another ttl leaves user-a's run on its own, and says so."""
    ts = _server()
    control = await _team_run(ts, _pipeline())
    ttl = control.ttl
    assert ttl != 5

    result = await _restart_as(ts, control, _pipeline(), _person('user-b'), ttl=5)

    assert control.ttl == ttl and result['ignored'] == ['ttl']


@pytest.mark.asyncio
async def test_a_restart_that_resolves_another_version_of_a_published_node_moves_to_its_engine(
    catalog, engines, serving, monkeypatch
):
    """The version a restart resolves is the control's from then on; its next request starts that version's engine."""
    versions = iter(['sha-1', 'sha-2'])

    async def resolve(account_info, pipeline):
        return {'acme.echo': {'sha256': next(versions), 'module': 'acme__echo'}}

    monkeypatch.setattr(task_server_module.node_store, 'resolve', resolve)
    ts = _server()
    control = await _start(ts, _pipeline())

    await _restart(ts, control, _pipeline())

    assert control.nodes['acme.echo']['sha256'] == 'sha-2' and control.moved
    new = await ts.ensure_engine(control)
    assert new.nodes == control.nodes
