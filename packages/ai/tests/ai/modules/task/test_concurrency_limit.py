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
"""

from __future__ import annotations

import asyncio
import copy
from typing import Any, Dict, Optional
from unittest.mock import AsyncMock, MagicMock

import pytest

import ai.account
from ai.account.base import AccountBase
from ai.modules.task.task_control import DeploymentRef, unattended_attribution
from ai.modules.task.task_server_facade import start_server_task_as_team
from ai.modules.task.types import TaskError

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
