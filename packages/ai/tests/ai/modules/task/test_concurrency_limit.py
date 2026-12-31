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

"""An org's limit on active task controls (its concurrency), enforced when a new control starts.

The account says how many controls an org may hold at once
(``concurrency_limit``; None is no limit, and open source has none). The
server counts the registered controls the org pays for, idle and dormant ones
included until the ttl sweep removes them, and refuses a start that would
register one more with ``TASK_ENGINE_UNAVAILABLE``, ``reason='concurrency_limit'``
and the ``limit``: nothing is registered and no engine is built or held. Using,
attaching to, restarting or waking a control already registered is never
refused, and another org's controls do not count.

On the hosted engine, engines with published custom nodes have places of their
own (``reason='custom_node_slots'``): an engine takes one,
however many controls hold it. So does a box, the container of one custom node
for one caller, on every server; an org's own limits count both together.
"""

from __future__ import annotations

import asyncio
import copy
from types import SimpleNamespace
from typing import Any, Dict, Optional
from unittest.mock import AsyncMock, MagicMock

import pytest

import ai.account
from ai.account.base import AccountBase
from ai.account.state_store import MemoryStateStore, StateError, install_state_store, state_store
from ai.constants import CONST_CUSTOM_NODE_IDLE_TTL
from ai.modules.task import custom_node_control, task_engine, task_server
from ai.modules.task.custom_node_control import CustomNodeControl, relay_box_log
from ai.modules.task.task_control import DeploymentRef, unattended_attribution
from ai.modules.task.task_server_facade import start_server_task_as_team
from ai.modules.task.types import EngineState, TaskError

from tests.loop_sleep import LoopBreak, break_after, patch_module_sleep

from . import test_task_engine_sharing as sharing
from .test_task_engine_sharing import _account, _copy, _idle_out, _pipeline, _server, _start

# The runtime-model fixtures, shared with the engine-sharing tests
catalog = sharing.catalog
clock = sharing.clock
deployments = sharing.deployments
engines = sharing.engines
serving = sharing.serving


# =============================================================================
# HELPERS
# =============================================================================


def _other_shape(project_id: str) -> Dict[str, Any]:
    """A pipeline wired on another lane: another shape, so a start of it builds an engine of its own."""
    pipeline = _pipeline(project_id=project_id)
    pipeline['components'][1]['input'] = [{'lane': 'text', 'from': 'webhook_1'}]
    return pipeline


def _limited(monkeypatch, limit: Optional[int]) -> AsyncMock:
    """The account answers ``limit`` for every org; the mock, to read who was asked."""
    asked = AsyncMock(return_value=limit)
    monkeypatch.setattr(ai.account.account, 'concurrency_limit', asked, raising=False)
    return asked


def _assert_refused_at(err: pytest.ExceptionInfo, limit: int, address: str) -> None:
    """The refusal a start at the limit raises: its code, reason, limit and address, the limit in its message."""
    assert err.value.code == TaskError.ENGINE_UNAVAILABLE
    assert (err.value.reason, err.value.limit, err.value.address) == ('concurrency_limit', limit, address)
    assert f'limit of {limit}' in str(err.value)


async def _restart(ts, control, pipeline) -> Dict[str, Any]:
    """Restart ``control`` with ``pipeline`` as its own person, user-a of org-1; the reply body."""
    conn = MagicMock()
    conn._account_info = _account('user-a')
    request = {'arguments': {'token': control.control_id, 'pipeline': copy.deepcopy(pipeline)}}
    return await ts.restart_task(request, conn=conn)


# =============================================================================
# THE ACCOUNT
# =============================================================================


@pytest.mark.asyncio
async def test_open_source_sets_no_limit():
    """The base account answers None for every org: no limit."""
    assert await AccountBase.concurrency_limit(MagicMock(), 'org-1') is None


# =============================================================================
# A NEW CONTROL AT THE LIMIT
# =============================================================================


@pytest.mark.asyncio
@pytest.mark.parametrize('builds', [False, True], ids=['joins-a-live-engine', 'builds-an-engine'])
async def test_a_new_control_at_the_limit_is_refused_with_nothing_registered_and_no_engine_built(
    catalog, engines, monkeypatch, builds
):
    """Two controls of org-1 at a limit of 2: a third is refused, whether it would join their engine or build one."""
    ts = _server()
    asked = _limited(monkeypatch, 2)
    first = await _start(ts, _pipeline())
    second = await _start(ts, _copy())
    engine = first.task
    assert second.task is engine

    third = _other_shape('docThird') if builds else _pipeline(project_id='docThird')
    with pytest.raises(TaskError) as err:
        await _start(ts, third)

    _assert_refused_at(err, 2, 'acme.docThird.webhook_1')
    asked.assert_awaited_with('org-1')
    assert set(ts._task_control) == {first.key, second.key}
    assert list(ts._engines.values()) == [engine] and engine.holds == {first.key, second.key}
    assert engines == []


@pytest.mark.asyncio
async def test_using_attaching_restarting_and_waking_a_control_at_the_limit_is_never_refused(
    catalog, engines, clock, monkeypatch
):
    """At a limit of 1, the one control is used, attached to, restarted and woken; only a new control is refused."""
    ts = _server()
    _limited(monkeypatch, 1)
    control = await _start(ts, _pipeline(), ttl=3600)

    # The same spec again, and an attach whatever the spec: the control the caller has
    assert await _start(ts, _pipeline(), ttl=3600) is control
    assert await _start(ts, _pipeline(instructions=['Be brief.']), useExisting=True) is control

    # A restart with another configuration, in place
    reply = await _restart(ts, control, _pipeline(instructions=['Be thorough.']))
    assert reply['token'] == control.control_id

    # Its engine idles out, and its next request starts it again
    await _idle_out(ts, clock)
    assert control.dormant
    engine = await ts.ensure_engine(control)
    assert control.task is engine and not control.dormant
    assert list(ts._task_control) == [control.key]

    # A new control is the one thing refused
    with pytest.raises(TaskError) as err:
        await _start(ts, _copy())
    _assert_refused_at(err, 1, 'acme.docBrainCopy.webhook_1')


@pytest.mark.asyncio
async def test_another_orgs_controls_do_not_count(catalog, engines, monkeypatch):
    """Each org at a limit of 1: org-b starts beside org-a's control; org-a's second is refused."""
    ts = _server()
    _limited(monkeypatch, 1)
    mine = await _start(ts, _pipeline(), user='user-a', org='org-a')

    theirs = await _start(ts, _copy(), user='user-b', org='org-b')
    assert theirs.billing.org_id == 'org-b' and theirs is not mine

    with pytest.raises(TaskError) as err:
        await _start(ts, _pipeline(project_id='docThird'), user='user-a', org='org-a')
    _assert_refused_at(err, 1, 'acme.docThird.webhook_1')
    assert set(ts._task_control) == {mine.key, theirs.key}


@pytest.mark.asyncio
async def test_an_idle_control_counts_until_the_ttl_sweep_removes_it(catalog, engines, clock, monkeypatch):
    """A dormant control holds its place under the limit; once its own ttl removes it, a new control starts."""
    ts = _server()
    _limited(monkeypatch, 1)
    idle = await _start(ts, _pipeline(), ttl=24 * 3600)
    await _idle_out(ts, clock)
    assert idle.dormant and ts._task_control[idle.key] is idle

    with pytest.raises(TaskError) as err:
        await _start(ts, _copy())
    _assert_refused_at(err, 1, 'acme.docBrainCopy.webhook_1')

    clock.advance(24 * 3600)
    await ts._ttl_cycle()
    assert idle.key not in ts._task_control
    assert (await _start(ts, _copy())).billing.org_id == 'org-1'


@pytest.mark.asyncio
async def test_a_control_its_ttl_ended_takes_no_place_while_it_waits_for_the_cleanup(
    catalog, engines, clock, monkeypatch
):
    """A ttl stop leaves the ended control registered for the cleanup pass: it is no active run, so it is not counted.

    A dormant control, whose next request starts its engine again, still counts
    (``test_an_idle_control_counts_until_the_ttl_sweep_removes_it``).
    """
    ts = _server()
    _limited(monkeypatch, 1)
    ended = await _start(ts, _pipeline(), ttl=60)
    clock.advance(61)
    await ts._ttl_cycle()
    assert ts._task_control.get(ended.key) is ended and not ended.live

    started = await _start(ts, _copy())

    assert started.live and set(ts._task_control) == {ended.key, started.key}


@pytest.mark.asyncio
async def test_a_schedule_fire_counts_and_is_refused_at_the_limit(catalog, engines, deployments):
    """A fire is a new control of its org: it fills the org's one place, and the next fire is refused."""
    deployments.concurrency_limit = AsyncMock(return_value=1)
    ts = _server()

    async def fire(audience: str):
        deployments.deploy(audience, billing='team-1')
        pipeline = await deployments.deployments_artifact('org-1', 'acme.docBrain', 1)
        pipeline['source'] = 'webhook_1'
        return await start_server_task_as_team(
            ts,
            pipeline,
            attribution=unattended_attribution(audience, org_id='org-1', billing_stamp='team-1'),
            deployment=DeploymentRef(org_id='org-1', team_id=audience, project_id='acme.docBrain'),
            trigger='schedule',
        )

    fired = ts.control_by_key(await fire('=team/team-1'))
    assert fired.billing.org_id == 'org-1'

    with pytest.raises(TaskError) as err:
        await fire('=org/org-1')
    _assert_refused_at(err, 1, 'acme.docBrain.webhook_1')
    deployments.concurrency_limit.assert_awaited_with('org-1')
    assert list(ts._task_control) == [fired.key]


@pytest.mark.asyncio
async def test_no_limit_admits_every_start_and_the_account_is_asked_for_each(catalog, engines, monkeypatch):
    """None from the account is no limit: five controls of one org start, the account asked at each."""
    ts = _server()
    asked = _limited(monkeypatch, None)

    for index in range(5):
        await _start(ts, _pipeline(project_id=f'doc{index}'))

    assert len(ts._task_control) == 5
    assert [call.args for call in asked.await_args_list] == [('org-1',)] * 5


@pytest.mark.asyncio
async def test_a_control_with_no_paying_org_is_not_limited_and_asks_nothing(catalog, engines, monkeypatch):
    """Runs with no paying org pass at a limit of 1 and ask no limit; org-1's second control is refused."""
    ts = _server()
    asked = _limited(monkeypatch, 1)
    for index in range(2):
        assert (await _start(ts, _pipeline(project_id=f'doc{index}'), org='')).billing.org_id == ''
    asked.assert_not_awaited()

    await _start(ts, _pipeline(), org='org-1')
    with pytest.raises(TaskError) as err:
        await _start(ts, _copy(), org='org-1')
    _assert_refused_at(err, 1, 'acme.docBrainCopy.webhook_1')


@pytest.mark.asyncio
async def test_the_census_counts_each_paying_orgs_controls_dormant_ones_included(catalog, engines, clock):
    """The census line names each paying org with its registered controls; a run with no paying org is in none."""
    ts = _server()
    await _start(ts, _pipeline(), org='org-a', ttl=24 * 3600)
    await _start(ts, _copy(), org='org-a', ttl=24 * 3600)
    await _start(ts, _pipeline(project_id='docThird'), user='user-b', org='org-b', ttl=24 * 3600)
    await _start(ts, _pipeline(project_id='docFourth'), user='user-c', org='', ttl=24 * 3600)
    await _idle_out(ts, clock)

    ts.debug_message.reset_mock()
    ts._debug_task_census()

    lines = [call.args[0] for call in ts.debug_message.call_args_list]
    assert 'Controls by paying org: org-a: 2, org-b: 1' in lines


@pytest.mark.asyncio
async def test_two_concurrent_starts_one_below_the_limit_admit_exactly_one(catalog, engines, monkeypatch):
    """Both starts read the limit before either registers; the count under the gate admits one, refuses the other.

    One would join the live engine and the other build its own, so they pass
    through two different start locks: the count does not rely on either.
    """
    ts = _server()
    _limited(monkeypatch, 2)
    first = await _start(ts, _pipeline())

    # Each start's read of the limit waits until both have asked
    arrived = []
    both = asyncio.Event()

    async def limit(org_id: str) -> int:
        arrived.append(org_id)
        if len(arrived) == 2:
            both.set()
        await asyncio.wait_for(both.wait(), 5)
        return 2

    monkeypatch.setattr(ai.account.account, 'concurrency_limit', limit, raising=False)
    results = await asyncio.gather(
        _start(ts, _pipeline(project_id='docJoin')),
        _start(ts, _other_shape('docBuild')),
        return_exceptions=True,
    )

    refused = [result for result in results if isinstance(result, TaskError)]
    admitted = [result for result in results if not isinstance(result, BaseException)]
    assert len(refused) == 1 and len(admitted) == 1, results
    assert (refused[0].reason, refused[0].limit) == ('concurrency_limit', 2)
    assert set(ts._task_control) == {first.key, admitted[0].key}


# =============================================================================
# ENGINES WITH PUBLISHED CUSTOM NODES
# =============================================================================


@pytest.fixture
def custom_nodes(monkeypatch):
    """The hosted engine with 3 places; ``docOrdinary...`` projects have no custom node."""

    async def resolve_kinds(account_info, pipeline, *, strict=True, engine_rows=True):
        if not engine_rows or str(pipeline.get('project_id', '')).startswith('docOrdinary'):
            return {}, {}
        # The version is part of the engine key: one engine per project
        return {'acme.echo': {'sha256': pipeline['project_id'], 'module': 'acme__echo'}}, {}

    monkeypatch.setattr(task_server.node_store, 'resolve_kinds', resolve_kinds)
    monkeypatch.setattr(task_server.node_store, 'requirement_files', AsyncMock(return_value={}))
    monkeypatch.setattr(task_server, '_is_saas_engine', lambda: True)
    monkeypatch.setattr(task_engine, '_is_saas_engine', lambda: True)
    monkeypatch.setenv('RR_CUSTOM_NODE_RUNTIME', 'docker')
    monkeypatch.setenv('RR_CUSTOM_NODE_MAX', '3')
    # These tests run at any time of day: what ran counts whole, also in the first minutes of a day
    monkeypatch.setattr(CustomNodeControl, 'in_day', staticmethod(lambda seconds: seconds))
    # What the orgs used is kept in the store of the process: each test starts with none
    install_state_store(MemoryStateStore())
    yield
    install_state_store(None)


async def _custom(ts, project_id: str, org: str = 'org-1', ttl: int = 0):
    """Start a pipeline of ``project_id`` as the person ``user-<org>`` of ``org``."""
    return await _start(ts, _pipeline(project_id=project_id), user=f'user-{org}', org=org, ttl=ttl)


@pytest.mark.asyncio
async def test_engines_with_custom_nodes_are_refused_when_every_place_is_taken(catalog, engines, custom_nodes):
    """An engine takes one place whoever joins it, a stopping one keeps its own, and an ordinary one takes none."""
    ts = _server()
    first = await _custom(ts, 'docA')
    await _custom(ts, 'docB')

    await _custom(ts, 'docC', org='org-3')
    with pytest.raises(TaskError, match='All custom node slots are busy') as err:
        await _custom(ts, 'docD', org='org-4')
    assert (err.value.code, err.value.reason) == (TaskError.ENGINE_UNAVAILABLE, 'custom_node_slots')

    # Joining an engine that runs, and an ordinary pipeline, take none
    assert (await _custom(ts, 'docA', org='org-2')).task is first.task
    await _custom(ts, 'docOrdinary')

    # An engine being stopped has left the pool but still holds its place, until it has ended
    ts._engines.unregister(first.task)
    ts._engines_stopping.add(first.task)
    first.task.state = EngineState.STOPPING
    with pytest.raises(TaskError, match='All custom node slots are busy'):
        await _custom(ts, 'docD', org='org-4')
    first.task.state = EngineState.STOPPED
    # So does a container its runtime could not remove, until the removal that the refusal starts
    launcher = ts._custom_node_launcher
    launcher._leftovers.hold('container c0ffee', AsyncMock(), RuntimeError('refused'))
    with pytest.raises(TaskError, match='All custom node slots are busy'):
        await _custom(ts, 'docD', org='org-4')
    await launcher._leftovers._pass
    await _custom(ts, 'docD', org='org-4')


@pytest.mark.full  # real time: it sleeps, then expects the restarts to have been tried
@pytest.mark.asyncio
async def test_a_listener_with_no_slot_to_restart_in_waits_for_one_and_keeps_its_tries(
    catalog, engines, custom_nodes, monkeypatch
):
    """Others took the free places while it was down: it comes back when one is free, however long that takes."""
    ts = _server()
    listener = await _custom(ts, 'docA')
    crashed = listener.task
    crashed._holds[listener.key] = False
    crashed._emit_listener_restart_notice = AsyncMock()
    crashed.state, crashed.dormant_reason = EngineState.STOPPED, 'crash'
    ts._engines.unregister(crashed)
    others = [await _custom(ts, f'docX{i}', org=f'org-{i}') for i in (2, 3, 4)]

    monkeypatch.setattr(task_server, 'CONST_ENGINE_RESTART_BACKOFF', 0.001)
    monkeypatch.setattr(task_server, 'CONST_CUSTOM_NODE_RETRY_SECONDS', 0.01)
    ts._schedule_listener_restart(crashed)
    await asyncio.sleep(0.3)
    assert listener.dormant and len(ts._engine_restarts[listener.key]) == 1
    assert crashed._emit_listener_restart_notice.await_count == 1

    await ts.remove_task(others[0].key)
    await asyncio.sleep(0.1)
    assert listener.task.is_live and not ts._restart_tasks


@pytest.mark.full  # real time: it sleeps, then expects the restarts to have been tried
@pytest.mark.asyncio
async def test_a_listener_whose_restart_may_have_run_in_part_uses_up_its_tries(
    catalog, engines, custom_nodes, monkeypatch
):
    """Each such start is a try of the hour's few: it does not come back every minute without end."""
    ts = _server()
    listener = await _custom(ts, 'docA')
    crashed = listener.task
    crashed._holds[listener.key] = False
    crashed._emit_listener_restart_notice = AsyncMock()
    crashed.state, crashed.dormant_reason = EngineState.STOPPED, 'crash'
    ts._engines.unregister(crashed)
    in_part = TaskError(TaskError.ENGINE_UNAVAILABLE, 'in part', reason='custom_node_start_failed', mayHaveRun=True)
    monkeypatch.setattr(ts, 'ensure_engine', AsyncMock(side_effect=in_part))
    monkeypatch.setattr(task_server, 'CONST_ENGINE_RESTART_BACKOFF', 0.001)
    monkeypatch.setattr(task_server, 'CONST_CUSTOM_NODE_RETRY_SECONDS', 0.01)

    ts._schedule_listener_restart(crashed)
    await asyncio.sleep(0.3)

    assert len(ts._engine_restarts[listener.key]) > 1 and not ts._restart_tasks
    assert crashed._emit_listener_restart_notice.await_args.args[0]['capped']


@pytest.mark.asyncio
async def test_an_idle_engine_with_custom_nodes_stops_sooner_and_whatever_its_callers_ttl(
    catalog, engines, clock, custom_nodes, monkeypatch
):
    """It frees its place after its own idle time, a ttl of 0 included; the control's next request starts it again."""
    ts = _server()
    control = await _custom(ts, 'docA', ttl=0)
    ordinary = await _custom(ts, 'docOrdinary', ttl=0)

    clock.advance(CONST_CUSTOM_NODE_IDLE_TTL)
    await ts._ttl_cycle()

    assert engines == [(control.task, 'ttl')] and control.dormant
    assert ordinary.task.is_live
    assert (await ts.ensure_engine(control)).is_live

    # A self-hosted server keeps the ttl its docs promise
    monkeypatch.setattr(task_engine, '_is_saas_engine', lambda: False)
    monkeypatch.setattr(task_server, '_is_saas_engine', lambda: False)
    ts = _server()
    control = await _custom(ts, 'docA', ttl=0)
    clock.advance(CONST_CUSTOM_NODE_IDLE_TTL)
    await ts._ttl_cycle()
    assert control.task.is_live


def _policies(monkeypatch, answers: Dict[str, Any]) -> Dict[str, Any]:
    """The account answers ``answers[org]`` for the custom nodes of ``org`` (an exception is raised); None if absent."""

    async def policy(org_id, user_id, nodes):
        answer = answers.get(org_id)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(ai.account.account, 'custom_node_policy', policy, raising=False)
    return answers


@pytest.mark.asyncio
async def test_the_account_says_who_runs_custom_nodes_and_how_much(catalog, engines, custom_nodes, monkeypatch):
    """A refusal, an answer nobody could read and each of an org's own limits build nothing; other pipelines start."""
    ts = _server()
    monkeypatch.setenv('RR_CUSTOM_NODE_RESERVED', '2')
    answers = _policies(monkeypatch, {})

    # Not allowed, unreadable and malformed all refuse; a pipeline without custom nodes is not asked about
    for answer, said in (
        ({'refusal': 'Custom nodes are not on for your organization.'}, 'not on for your organization'),
        (RuntimeError('no answer'), "can't be started right now"),
        ({'maxRunning': 'one'}, "can't be started right now"),
    ):
        answers['org-1'] = answer
        with pytest.raises(TaskError, match=said) as err:
            await _custom(ts, 'docA')
        assert (err.value.code, err.value.reason) == (TaskError.ENGINE_UNAVAILABLE, 'custom_node_policy')
        assert not ts._engines
    assert (await _custom(ts, 'docOrdinary')).task.is_live

    # One at a time, and two starts an hour
    answers['org-1'] = {'maxRunning': 1, 'startsPerHour': 2}
    first = await _custom(ts, 'docA')
    with pytest.raises(TaskError, match='at a time') as err:
        await _custom(ts, 'docB')
    assert (err.value.reason, err.value.limit) == ('custom_node_policy', 'maxRunning')

    # Without priority only 3 - 2 places are open; an org with it takes a reserved one
    answers['org-2'] = {'priority': False}
    with pytest.raises(TaskError, match='All custom node slots are busy'):
        await _custom(ts, 'docC', org='org-2')
    assert (await _custom(ts, 'docC', org='org-3')).task.is_live

    await ts.remove_task(first.key)
    second = await _custom(ts, 'docB')
    await ts.remove_task(second.key)
    with pytest.raises(TaskError, match='2 times an hour') as err:
        await _custom(ts, 'docD')
    assert err.value.limit == 'startsPerHour'


@pytest.mark.asyncio
async def test_a_switch_thrown_stops_the_runs_that_are_up_at_the_next_cleanup_pass(
    catalog, engines, custom_nodes, monkeypatch
):
    """Only the engines of the org switched off stop; its next start is refused, and nothing else is touched."""
    ts = _server()
    answers = _policies(monkeypatch, {})
    off = (await _custom(ts, 'docA')).task
    other = await _custom(ts, 'docB', org='org-2')
    ordinary = await _custom(ts, 'docOrdinary')

    # An answer that cannot be read stops nothing that runs
    answers['org-1'] = RuntimeError('no answer')
    await ts._enforce_custom_node_policy()
    assert engines == []

    answers['org-1'] = {'refusal': 'Custom nodes are switched off for your organization.'}
    await ts._enforce_custom_node_policy()

    assert engines == [(off, 'custom_nodes_off')]
    assert other.task.is_live and ordinary.task.is_live
    with pytest.raises(TaskError, match='switched off'):
        await _custom(ts, 'docA')


@pytest.mark.asyncio
@pytest.mark.parametrize('answer', [{'refusal': 'Switched off.'}, {'hoursPerDay': 0}], ids=['off', 'hours-used'])
async def test_a_refusal_for_one_org_of_a_shared_engine_takes_only_its_control_away(
    catalog, engines, custom_nodes, monkeypatch, answer
):
    """The engine goes on for the orgs the account allows; it stops with the org it counts for, or with its last."""
    ts = _server()
    answers = _policies(monkeypatch, {})
    why = 'custom_node_hours' if 'hoursPerDay' in answer else 'custom_nodes_off'
    first = await _custom(ts, 'docA')
    joined = await _custom(ts, 'docA', org='org-2')
    third = await _custom(ts, 'docA', org='org-3')
    engine = first.task
    assert joined.task is engine and third.task is engine and engine.custom_node_org == 'org-1'
    ended = []
    monkeypatch.setattr(ts, '_announce_ended', AsyncMock(side_effect=lambda control, reason: ended.append(reason)))

    # An org that joined is refused: its control goes, told why, and the others keep the engine
    answers['org-2'] = answer
    await ts._enforce_custom_node_policy()
    assert engines == [] and engine.is_live
    assert ts._task_control.get(joined.key) is None and joined.key not in engine.holds and ended == [why]
    assert ts._task_control.get(first.key) is first and ts._task_control.get(third.key) is third
    assert {first.key, third.key} <= set(engine.holds)
    assert ts._custom_nodes.counters[f'stopped:{why}'] == 1

    # The org the engine counts for is refused: the engine stops, as one nobody else holds does
    answers['org-1'] = answer
    await ts._enforce_custom_node_policy()
    assert engines == [(engine, why)]


@pytest.mark.asyncio
async def test_a_shared_engine_stops_when_no_org_that_holds_it_is_allowed(catalog, engines, custom_nodes, monkeypatch):
    """Every other holder is refused in the same pass: nobody is left to run it for."""
    ts = _server()
    answers = _policies(monkeypatch, {})
    first = await _custom(ts, 'docA')
    await _custom(ts, 'docA', org='org-2')
    await _custom(ts, 'docA', org='org-3')
    engine = first.task
    # The org it counts for no longer holds it
    await ts.remove_task(first.key)
    assert engine.is_live and engines == []

    off = {'refusal': 'Switched off.'}
    answers.update({'org-2': off, 'org-3': off})
    await ts._enforce_custom_node_policy()
    assert engines == [(engine, 'custom_nodes_off')]


# =============================================================================
# BOXES: ONE CUSTOM NODE, ONE CALLER
# =============================================================================


async def _boxed(ts, project_id: str, org: str = 'org-1'):
    """A control of ``org`` whose pipeline has a custom node that runs in a box, its policy read as at its start."""
    control = await _custom(ts, f'docOrdinary{project_id}', org=org)
    control.box_nodes = {'acme.box': {'sha256': 'b0'}}
    await ts._require_custom_nodes_allowed(control)
    return control


@pytest.mark.asyncio
async def test_a_box_takes_a_place_until_it_ends_and_counts_with_the_orgs_engines(
    catalog, engines, custom_nodes, monkeypatch
):
    """Each limit refuses one box more, a refused one takes nothing, and orgs without priority share fewer places."""
    ts = _server()
    monkeypatch.setenv('RR_NODE_BOX_MAX', '3')
    monkeypatch.setenv('RR_NODE_BOX_FREE_MAX', '1')
    _policies(
        monkeypatch,
        {'org-1': {'maxRunning': 2, 'startsPerHour': 3}, 'org-2': {'priority': False}, 'org-3': {'priority': False}},
    )
    mine = await _boxed(ts, 'A')

    # An engine and a box fill the org's two; the box's end gives its place back, once
    await _custom(ts, 'docWhole')
    ts._require_node_box_room(mine, 'rr-box-1')
    with pytest.raises(TaskError, match='2 custom nodes at a time') as err:
        ts._require_node_box_room(mine, 'rr-box-2')
    assert (err.value.reason, err.value.limit) == ('custom_node_policy', 'maxRunning')
    # One told to end no longer counts in the org, though its container is still there
    ts.node_box_ending('rr-box-1')
    ts._require_node_box_room(mine, 'rr-box-3')
    ts.node_box_ended(mine, 'rr-box-1', 30, 'idle')
    ts.node_box_ended(mine, 'rr-box-1', 30, 'idle')
    ts.node_box_ended(mine, 'rr-box-3', 1, 'start_failed')
    with pytest.raises(TaskError, match='3 times an hour'):
        ts._require_node_box_room(mine, 'rr-box-4')
    assert ts._custom_nodes.hours_in_day('org-1') == pytest.approx(31 / 3600)

    # One place for every org without priority, three in all
    ts._require_node_box_room(await _boxed(ts, 'B', org='org-2'), 'rr-box-5')
    with pytest.raises(TaskError, match='slots are busy') as err:
        ts._require_node_box_room(await _boxed(ts, 'C', org='org-3'), 'rr-box-6')
    assert (err.value.reason, err.value.limit) == ('custom_node_slots', 1)
    # A box is asked for when the request reaches its node: the nodes before it may have run
    assert 'Nothing ran' not in str(err.value)
    favoured = await _boxed(ts, 'D', org='org-4')
    ts._require_node_box_room(favoured, 'rr-box-7')
    ts._require_node_box_room(favoured, 'rr-box-8')
    with pytest.raises(TaskError, match='slots are busy') as err:
        ts._require_node_box_room(favoured, 'rr-box-9')
    assert err.value.limit == 3


@pytest.mark.asyncio
async def test_a_box_whose_container_was_not_removed_keeps_its_place_on_the_server_until_it_is(
    catalog, engines, custom_nodes, monkeypatch
):
    """It has ended for its org, which may start another; the server counts it until its runtime says it is gone."""
    ts = _server()
    monkeypatch.setenv('RR_NODE_BOX_MAX', '2')
    monkeypatch.setenv('RR_NODE_BOX_FREE_MAX', '1')
    _policies(monkeypatch, {'org-1': {'maxRunning': 1}, 'org-2': {'priority': False}})
    mine, plain = await _boxed(ts, 'A'), await _boxed(ts, 'B', org='org-2')
    launcher = ts.custom_node_launcher()
    launcher.cleanup_leftovers = MagicMock()

    ts._require_node_box_room(mine, 'rr-box-1')
    ts.node_box_ended(mine, 'rr-box-1', 30, 'idle', kept=True)
    ts.node_box_ended(mine, 'rr-box-1', 30, 'idle', kept=True)
    assert ts._custom_nodes.hours_in_day('org-1') == pytest.approx(30 / 3600)
    # Its org's one place is free again; of the server's two, one is still its container's
    ts._require_node_box_room(mine, 'rr-box-2')
    with pytest.raises(TaskError, match='slots are busy') as err:
        ts._require_node_box_room(plain, 'rr-box-3')
    assert (err.value.reason, err.value.limit) == ('custom_node_slots', 2)
    # The refusal has the runtime try the removal again now, not a minute later
    launcher.cleanup_leftovers.assert_called_once_with()

    ts.node_box_removed('rr-box-1')
    ts.node_box_removed('rr-box-1')
    ts._require_node_box_room(plain, 'rr-box-3')

    # One of an org without priority goes on counting among theirs
    ts.node_box_ended(plain, 'rr-box-3', 1, 'idle', kept=True)
    ts.node_box_ended(mine, 'rr-box-2', 1, 'idle')
    with pytest.raises(TaskError, match='slots are busy') as err:
        ts._require_node_box_room(plain, 'rr-box-4')
    assert err.value.limit == 1
    ts._require_node_box_room(mine, 'rr-box-5')


@pytest.mark.asyncio
@pytest.mark.parametrize('answer', [{'refusal': 'Switched off.'}, {'hoursPerDay': 0.5}], ids=['off', 'hours-used'])
async def test_a_box_the_account_no_longer_allows_is_stopped_at_the_next_cleanup_pass(
    catalog, engines, custom_nodes, monkeypatch, answer
):
    """Only that org's box stops, with the reason its caller reads; the engine its pipeline runs on goes on."""
    ts = _server()
    answers = _policies(monkeypatch, {})
    stopped = []

    def stop(box_id):
        async def _stop(why):
            stopped.append((box_id, why))

        return _stop

    mine, other = await _boxed(ts, 'A'), await _boxed(ts, 'B', org='org-2')
    ts._require_node_box_room(mine, 'rr-box-1', stop('rr-box-1'))
    ts._require_node_box_room(other, 'rr-box-2', stop('rr-box-2'))
    ts._custom_nodes.boxes['rr-box-1'].started -= 1801

    await ts._enforce_custom_node_policy()
    assert stopped == []
    answers['org-1'] = answer
    await ts._enforce_custom_node_policy()

    assert stopped == [('rr-box-1', 'hours' if 'hoursPerDay' in answer else 'policy')] and engines == []


@pytest.mark.asyncio
async def test_a_box_that_was_told_to_end_is_not_stopped_or_recorded_again(catalog, engines, custom_nodes, monkeypatch):
    """Its container may take some passes to go: each of them leaves it alone."""
    ts = _server()
    answers, stopped = _policies(monkeypatch, {}), []
    audit = AsyncMock()
    monkeypatch.setattr(ai.account.account, 'audit', audit, raising=False)

    async def stop(why):
        stopped.append(why)
        ts.node_box_ending('rr-box-1')

    ts._require_node_box_room(await _boxed(ts, 'A'), 'rr-box-1', stop)
    answers['org-1'] = {'refusal': 'Switched off.'}
    for _ in range(3):
        await ts._enforce_custom_node_policy()
    assert stopped == ['policy'] and audit.await_count == 1
    assert ts._custom_nodes.counters['stopped:custom_nodes_off'] == 1


@pytest.mark.asyncio
async def test_a_stop_the_pass_has_no_time_left_for_goes_on_to_its_end_and_is_recorded(
    catalog, engines, custom_nodes, monkeypatch
):
    """The pass has a time limit, and a stop may take longer: only the wait for it is given up."""
    ts = _server()
    answers = _policies(monkeypatch, {})
    began, go_on, stopped, audit = asyncio.Event(), asyncio.Event(), [], AsyncMock()
    monkeypatch.setattr(ai.account.account, 'audit', audit, raising=False)

    async def stop(why):
        began.set()
        await go_on.wait()
        stopped.append(why)

    ts._require_node_box_room(await _boxed(ts, 'A'), 'rr-box-1', stop)
    answers['org-1'] = {'refusal': 'Switched off.'}
    checking = asyncio.ensure_future(ts._enforce_custom_node_policy())
    await asyncio.wait_for(began.wait(), 5)
    checking.cancel()  # as the pass's time limit does
    with pytest.raises(asyncio.CancelledError):
        await checking
    assert stopped == []

    go_on.set()
    await asyncio.wait_for(asyncio.gather(*ts._custom_node_stops), 5)
    assert stopped == ['policy'] and audit.await_count == 1


@pytest.mark.asyncio
async def test_a_cleanup_pass_that_fails_part_way_still_ends_boxes_and_asks_the_account(
    catalog, engines, custom_nodes, monkeypatch
):
    """Whatever failed before them in the pass, and each whatever the other did."""
    ts = _server()
    answers = _policies(monkeypatch, {})
    off = (await _custom(ts, 'docA')).task
    answers['org-1'] = {'refusal': 'Switched off.'}
    patch_module_sleep(monkeypatch, task_server, break_after(0))
    ts._custom_node_launcher.cleanup_leftovers = MagicMock(side_effect=RuntimeError('no daemon'))
    ts.node_boxes = SimpleNamespace(cleanup=MagicMock(side_effect=RuntimeError('no runtime')))

    with pytest.raises(LoopBreak):
        await ts._cleanup_tasks()

    ts._custom_node_launcher.cleanup_leftovers.assert_called_once_with()
    ts.node_boxes.cleanup.assert_called_once_with()
    assert engines == [(off, 'custom_nodes_off')]


async def _no_answer(*_: Any) -> None:
    """A state store that takes a read and never answers it."""
    await asyncio.Event().wait()


@pytest.mark.asyncio
async def test_a_refusal_holds_however_slow_the_read_of_what_the_org_used(catalog, engines, custom_nodes, monkeypatch):
    """No figure changes a refusal, so none is read for it: the run stops in this pass, and a start is refused at once."""
    ts = _server()
    answers = _policies(monkeypatch, {})
    off = (await _custom(ts, 'docA')).task
    answers['org-1'] = {'refusal': 'Switched off.', 'startsPerHour': 5, 'hoursPerDay': 2}
    monkeypatch.setattr(state_store(), 'get', _no_answer)

    await asyncio.wait_for(ts._enforce_custom_node_policy(), 5)
    assert engines == [(off, 'custom_nodes_off')]
    with pytest.raises(TaskError, match='Switched off'):
        await asyncio.wait_for(_custom(ts, 'docB'), 5)
    assert ts._custom_nodes.counters['usage_unreadable'] == 0


@pytest.mark.asyncio
async def test_a_read_of_what_an_org_used_that_does_not_come_is_given_up(custom_nodes, monkeypatch):
    """The last figures stay, as for a store that answers with an error: no start waits for the store for good."""
    used = CustomNodeControl()
    used.note_start('org-1')
    await used.flush()
    monkeypatch.setattr(state_store(), 'get', _no_answer)
    monkeypatch.setattr(custom_node_control, 'CONST_USAGE_READ_SECONDS', 0.01)

    await asyncio.wait_for(used.read_usage('org-1'), 5)
    assert used.starts_in_hour('org-1') == 1 and used.counters['usage_unreadable'] == 1


@pytest.mark.asyncio
async def test_what_an_org_used_outlives_the_server_and_a_store_that_does_not_answer(custom_nodes, monkeypatch):
    """Another replica, or the server started again, counts on from the store; with none, this process still counts."""
    first, second = CustomNodeControl(), CustomNodeControl()
    for _ in range(3):
        first.note_start('org-1')
    first.note_end('org-1', 1799.2)
    assert first.starts_in_hour('org-1') == 3
    await first.flush()

    await second.read_usage('org-1')
    assert (second.starts_in_hour('org-1'), second.hours_in_day('org-1')) == (3, 0.5)
    assert second.starts_in_hour('org-2') == 0

    monkeypatch.setattr(state_store(), 'incr', AsyncMock(side_effect=StateError('down')))
    monkeypatch.setattr(state_store(), 'get', AsyncMock(side_effect=StateError('down')))
    second.note_start('org-1')
    await second.flush()
    await second.read_usage('org-1')
    assert second.starts_in_hour('org-1') == 4

    # An error of the store's client is no answer either: the last figures hold
    monkeypatch.setattr(state_store(), 'get', AsyncMock(side_effect=ConnectionError('reset')))
    await second.read_usage('org-1')
    assert second.starts_in_hour('org-1') == 4


@pytest.mark.asyncio
@pytest.mark.parametrize('error', [ConnectionError('reset'), asyncio.CancelledError()])
async def test_a_write_that_ends_in_any_error_leaves_its_count_settled(custom_nodes, monkeypatch, error):
    """An error of the store's client, or a cancel: the start stays counted here, and none is left waiting."""
    monkeypatch.setattr(state_store(), 'incr', AsyncMock(side_effect=error))
    used = CustomNodeControl()
    used.note_start('org-1')
    await used.flush()
    count = used._count('org-1', 'starts')
    assert (count.total, count.saving, count.writing) == (1, 0, False)


@pytest.mark.asyncio
async def test_starts_counted_while_a_write_is_under_way_are_counted_once(monkeypatch):
    """One write of a count at a time: what is added meanwhile waits, and no answer holds what still counts as waiting."""
    install_state_store(MemoryStateStore())
    try:
        written, answer = [], asyncio.Event()
        incr = state_store().incr

        async def slow(scope, key, amount, ttl, max_keys):
            written.append(amount)
            await answer.wait()
            return await incr(scope, key, amount, ttl, max_keys)

        monkeypatch.setattr(state_store(), 'incr', slow)
        used = CustomNodeControl()
        used.note_start('org-1')
        await asyncio.sleep(0)
        used.note_start('org-1')
        used.note_start('org-1')
        await asyncio.sleep(0)
        assert (written, used.starts_in_hour('org-1')) == ([1], 3)

        answer.set()
        await used.flush()
        assert (written, used.starts_in_hour('org-1')) == ([1, 2], 3)
        other = CustomNodeControl()
        await other.read_usage('org-1')
        assert other.starts_in_hour('org-1') == 3
    finally:
        install_state_store(None)


@pytest.mark.asyncio
async def test_what_ran_before_the_day_began_is_not_counted_in_the_day(monkeypatch):
    """A box or engine that runs across the start of a day counts, in that day, from the start of the day."""
    from ai.modules.task import custom_node_control
    from ai.modules.task.custom_node_control import NodeBox

    install_state_store(MemoryStateStore())
    try:
        # A quarter of an hour into a day
        day = 86400 * 20000
        monkeypatch.setattr(custom_node_control.time, 'time', lambda: day + 900.0)
        used = CustomNodeControl()
        used.note_end('org-1', 1800)
        assert used.hours_in_day('org-1') == 0.25
        used.boxes['rr-box-1'] = NodeBox('rr-box-1', CustomNodeControl.key('org-1', 'u', ['acme.box']))
        used.boxes['rr-box-1'].started -= 1800
        assert used.hours_in_day('org-1', used.in_day(1800)) == pytest.approx(0.75, abs=0.01)
        # One that began in the day counts whole
        used.note_end('org-1', 360)
        used.boxes.clear()
        assert used.hours_in_day('org-1') == 0.35
        await used.flush()
    finally:
        install_state_store(None)


@pytest.mark.asyncio
async def test_an_answer_that_does_not_come_keeps_no_other_org_from_being_asked(
    catalog, engines, custom_nodes, monkeypatch
):
    """Every answer is read before the first stop, each with its own time: a slow one stops nothing and delays nobody."""
    ts = _server()
    slow = (await _custom(ts, 'docA')).task
    off = (await _custom(ts, 'docB', org='org-2')).task
    asked = []

    async def policy(org_id, user_id, nodes):
        asked.append(org_id)
        if org_id == 'org-1':
            await asyncio.Event().wait()
        return {'refusal': 'Switched off.'}

    monkeypatch.setattr(ai.account.account, 'custom_node_policy', policy, raising=False)
    monkeypatch.setattr(task_server, 'CONST_CUSTOM_NODE_POLICY_READ_SECONDS', 0.05)
    await asyncio.wait_for(ts._enforce_custom_node_policy(), 5)

    assert sorted(asked) == ['org-1', 'org-2']
    assert engines == [(off, 'custom_nodes_off')] and slow.is_live


@pytest.mark.asyncio
async def test_a_control_whose_nodes_changed_while_the_account_answered_is_not_stopped_on_the_old_answer(
    catalog, engines, custom_nodes, monkeypatch
):
    """The answer is for the nodes it was asked for: other nodes on the control are asked about at the next pass."""
    ts = _server()
    control = await _custom(ts, 'docA')

    async def policy(org_id, user_id, nodes):
        if nodes == ['acme.echo']:
            control.nodes = {'acme.other': {'sha256': 'docA', 'module': 'acme__other'}}
            return {'refusal': 'Switched off.'}
        return None

    monkeypatch.setattr(ai.account.account, 'custom_node_policy', policy, raising=False)
    await ts._enforce_custom_node_policy()
    assert engines == [] and control.task.is_live


@pytest.mark.asyncio
async def test_a_line_longer_than_what_is_left_of_the_limit_is_cut_to_it():
    """What is passed on never exceeds the limit: the last line shown ends where the limit does."""
    said = []

    async def say(text):
        said.append(text)

    stream = asyncio.StreamReader()
    stream.feed_data(b'1234\n' + 'é'.encode() + b'x' * 100 + b'\nlost\n')
    stream.feed_eof()
    await asyncio.wait_for(relay_box_log(stream, str, say, 10), 5)

    assert said == ['1234', 'éxxx', 'This custom node wrote more than 0 KB of output: the rest is not shown.']


@pytest.mark.parametrize('value', [float('nan'), float('inf'), -1, True, '1'])
def test_a_limit_that_is_no_count_is_refused_and_lifts_nothing(value):
    from ai.modules.task.custom_node_control import parse_policy

    with pytest.raises(ValueError, match='hoursPerDay is a number, zero or more, or None'):
        parse_policy({'hoursPerDay': value})
    assert parse_policy({'hoursPerDay': None}).hours_per_day is None
    assert parse_policy({'hoursPerDay': 0.5, 'startsPerHour': 10**400}).hours_per_day == 0.5


@pytest.mark.asyncio
async def test_what_a_box_writes_reaches_the_log_masked_and_up_to_its_limit():
    """Lines cut anywhere arrive whole and masked, an endless line is cut, and what is over the limit is read and dropped."""
    said = []

    async def say(text):
        said.append(text)

    stream = asyncio.StreamReader()
    relay = asyncio.ensure_future(relay_box_log(stream, lambda text: text.replace('hunter2', '***'), say, 50_010))
    for piece in (
        b'key hun',
        b'ter2\nsecond\n',
        b'x' * 20_000,
        b'y' * 20_000 + b'\nafter\n',
        b'z' * 9_990 + b'\nlost\n',
    ):
        stream.feed_data(piece)
        await asyncio.sleep(0)
        await asyncio.sleep(0)
    stream.feed_data(b'lost too')
    stream.feed_eof()
    await asyncio.wait_for(relay, 5)

    assert said[:2] == ['key ***', 'second']
    assert said[2] == 'x' * 8192 and said[3] == 'after' and said[4] == 'z' * 8192
    assert said[5:] == ['This custom node wrote more than 48 KB of output: the rest is not shown.']


@pytest.mark.asyncio
async def test_a_box_whose_output_stops_at_the_limit_is_told_so():
    """The stand-in passes on no more than the limit, and may stop inside a line: the notice comes then, not never."""
    said = []

    async def say(text):
        said.append(text)

    stream = asyncio.StreamReader()
    relay = asyncio.ensure_future(relay_box_log(stream, str, say, 2048))
    stream.feed_data((b'a line\n' * 300)[:2048])
    for _ in range(10):
        await asyncio.sleep(0)
    relay.cancel()

    # The line cut at the limit ('a li') is withheld: only a whole line is masked whole
    assert said[-2:] == ['a line', 'This custom node wrote more than 2 KB of output: the rest is not shown.']


@pytest.mark.asyncio
async def test_a_line_cut_at_the_limit_shows_no_part_of_a_value_it_was_cut_in():
    said = []

    async def say(text):
        said.append(text)

    stream = asyncio.StreamReader()
    stream.feed_data(b'ok\nkey hun')
    stream.feed_eof()
    await asyncio.wait_for(relay_box_log(stream, lambda text: text.replace('hunter2', '***'), say, 10), 5)

    assert said == ['ok', 'This custom node wrote more than 0 KB of output: the rest is not shown.']
