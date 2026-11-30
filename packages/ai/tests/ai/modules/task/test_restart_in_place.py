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
"""

from __future__ import annotations

import asyncio
import copy
from types import SimpleNamespace
from typing import Any, Dict, Optional
from unittest.mock import AsyncMock, MagicMock

import pytest
from rocketride import EVENT_TYPE
from rocketride.types.task import TASK_STATE

from ai.modules.task.commands import cmd_submit
from ai.modules.task.commands.cmd_data import DataCommands
from ai.modules.task.commands.cmd_monitor import MonitorCommands
from ai.modules.task.commands.cmd_task import TaskCommands
from ai.modules.task.task_engine import TaskEngine
from ai.modules.task.types import EngineState, TaskError

from . import test_global_key as global_key_tests
from . import test_task_engine_sharing as sharing
from .commands import test_cmd_data as data_tests
from .commands import test_cmd_submit as submit_tests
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

    # Same id, same engine, same hold; the old key's IGlobals are released there
    assert result['token'] == control.control_id and control.task is engine and engine.holds == {control.key}
    assert control.global_key != old_key and released == [(engine, old_key)]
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
async def test_a_key_another_holder_runs_on_is_not_released(catalog, engines, released):
    """The old key stays while another control of the engine still runs on it."""
    ts = _server()
    control = await _start(ts, _pipeline())
    await _start(ts, sharing._copy())

    await _restart(ts, control, _pipeline(instructions=['Be brief.']))
    await global_key_tests._drain(ts)

    assert released == []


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
    """The engine another control holds runs on for it; the moved control's key is released there."""
    ts = _server()
    control = await _start(ts, _pipeline())
    other = await _start(ts, global_key_tests._other())
    old, old_key = control.task, control.global_key

    await _restart(ts, control, _rewired())
    await global_key_tests._drain(ts)

    assert engines == [] and old.holds == {other.key} and other.task is old
    assert released == [(old, old_key)]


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

    async def failing(self, *, credential=None):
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
    assert released == [(engine, old_key)]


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
    assert control.global_key != old_key and released == [(engine, old_key)]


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
    assert released == [(engine, old_key)]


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


@pytest.mark.asyncio
@pytest.mark.parametrize('broken', [_unknown_node, _dotted_id, _renamed_project, _bad_parameters])
async def test_a_restart_that_fails_a_check_leaves_the_control_as_it_was(catalog, engines, broken):
    """The spec, the keys, the env, the engine, the hold: all as before, and nothing started or stopped."""
    ts = _server()
    control = await _start(ts, _pipeline())
    before = _snapshot(control)

    with pytest.raises(Exception):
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
        get_control=lambda request, perm: ts.control_by_id(request['arguments']['token'], account, perm),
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

    async def slow_acquire(key, build, hold, *, credential=None):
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
