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

"""A version deleted from the registry takes no new request on its runs, on every server process; what is open finishes."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from ai.account.server_bus import TOPIC_VERSION_DELETED, MemoryServerBus, install_server_bus
from ai.account.store import StorageError
from ai.modules.task import deploy_events, task_server
from ai.modules.task.task_control import DeploymentRef, unattended_attribution
from ai.modules.task.task_server_facade import start_server_task_as_team
from ai.modules.task.types import TaskError

from . import test_resolve_target as calls
from . import test_task_engine_sharing as sharing
from .test_resolve_target import ME, PUBLIC, TEAM, _call, _nothing_left, _once, _Rungs
from .test_task_engine_sharing import ADDRESS, _caller

# The runtime-model fixtures, shared with the resolver's tests
catalog = sharing.catalog
deployments = sharing.deployments
engines = sharing.engines
serving = sharing.serving
ticking = calls.ticking
rungs = calls.rungs

NAME = 'acme.docBrain'
AUDIENCES = pytest.mark.parametrize('audience', [ME, TEAM, PUBLIC])


@pytest.fixture(autouse=True)
def bus():
    """A server bus for each test."""
    fresh = MemoryServerBus()
    install_server_bus(fresh)
    yield fresh
    install_server_bus(None)


@pytest.fixture(autouse=True)
def history(deployments):
    """The history the registry keeps of each delete."""
    rows = []

    async def deployments_history(org_id, project_id, team_id=None, list_args=None):
        wanted = list_args['filters']
        found = [r for r in rows if r['project'] == (org_id, project_id) and r['version'] == wanted['version']]
        return {'rows': [r for r in found if r['action'] == wanted['action']]}

    real = deployments.deployments_artifact

    async def deployments_artifact(org_id, project_id, version):
        """A version the registry does not hold is a storage error, as the account layer raises it."""
        try:
            return await real(org_id, project_id, version)
        except KeyError:
            raise StorageError(f'{project_id} v{version}: not in the registry') from None

    deployments.deployments_artifact = deployments_artifact
    deployments.deployments_history = deployments_history
    return rows


def _forget(world, history, version=1):
    """The registry's half of a delete: the version is gone, its history line is there, no process was told."""
    world.deployments.states.pop(('org-1', NAME, version))
    world.deployments.artifacts.pop(('org-1', NAME, version))
    history.append({'project': ('org-1', NAME), 'action': 'delete', 'version': version})


async def _delete(world, history, version=1):
    """A whole delete, as ``deploy.delete`` runs it on this process."""
    _forget(world, history, version)
    await deploy_events.refuse_deleted_version(world.ts, 'org-1', NAME, version)


async def _run_on_1(rungs, audience=ME, **arguments):
    """The caller's run on version 1 of ``audience``, whose place publishes version 2 since; its id."""
    rungs.publish(audience, 1)
    token = (await _call(rungs, **arguments))['token']
    rungs.publish(audience, 2)
    return token


#: How the refusal names each place to call by name
ROOT = {ME: '@me', TEAM: '=team/team-1', PUBLIC: '@public'}


def _refused_as_deleted(error, version=1, audience=ME):
    """The refusal of a deleted version: its code, and a sentence that says what to do, on the run's own place."""
    assert error.code == TaskError.NOT_REGISTERED
    assert str(error) == (
        f'Version {version} of {NAME} was deleted and takes no new requests; '
        f"call '{ROOT[audience]}/{ADDRESS}' by name, without a version"
    )


async def _settle(*servers):
    """Let what a message or a gap started on each server finish."""
    for _ in range(5):
        await asyncio.sleep(0)
        for ts in servers:
            await asyncio.gather(*list(ts._release_tasks), return_exceptions=True)


# ---- A run id ----------------------------------------------------------------


@pytest.mark.parametrize('door', ['submit', 'open', 'process', 'tool'])
@AUDIENCES
async def test_a_run_of_a_deleted_version_takes_no_new_request_by_its_id(rungs, history, door, audience):
    """D7, D8. Before: the deleted version kept answering anyone with the run's id."""
    token = await _run_on_1(rungs, audience)
    await _call(rungs, door, token)  # the id works while the version is there
    rungs.sent.clear()

    await _delete(rungs, history)
    with pytest.raises(TaskError) as refused:
        await _call(rungs, door, token)

    _refused_as_deleted(refused.value, audience=audience)
    assert rungs.sent == []


async def test_a_submit_that_only_asks_for_the_run_to_stream_to_is_refused_too(rungs, history):
    """D8: the client sends a large input to the id this reply would name."""
    token = await _run_on_1(rungs)
    await _delete(rungs, history)
    with pytest.raises(TaskError) as refused:
        await _call(rungs, name=token, data=None)
    _refused_as_deleted(refused.value)


async def test_the_next_call_by_name_moves_the_run_and_its_id_works_again(rungs, history):
    """D8."""
    token = await _run_on_1(rungs)
    await _delete(rungs, history)

    by_name = await _call(rungs)
    assert (by_name['version'], by_name['token']) == (2, token)
    assert (await _call(rungs, name=token))['version'] == 2


async def test_a_run_of_a_named_version_is_refused_by_name_and_by_id(rungs, history):
    """D7: ``:1`` has a run of its own, which no call moves."""
    rungs.publish(ME, 1)
    rungs.publish(ME, 2)
    token = (await _call(rungs, name=f'{ADDRESS}:1'))['token']
    await _delete(rungs, history)

    with pytest.raises(TaskError) as refused:
        await _call(rungs, name=token)
    _refused_as_deleted(refused.value)
    with pytest.raises(TaskError, match='has no version 1') as refused:
        await _call(rungs, name=f'{ADDRESS}:1')
    assert refused.value.code == TaskError.NOT_REGISTERED


async def test_another_version_pipe_and_a_test_run_are_untouched(rungs, history):
    """D10: only runs of exactly the deleted version are refused."""
    token = await _run_on_1(rungs)
    test_run = await sharing._start(rungs.ts, sharing._pipeline(), user='user-a')
    for other in (('org-1', NAME, 2), ('org-1', 'acme.other', 1), ('org-2', NAME, 1)):
        rungs.ts.mark_version_deleted(*other)

    assert (await _call(rungs, name=token))['version'] == 1
    rungs.ts.mark_version_deleted('org-1', NAME, 1)
    assert (await _call(rungs, name=test_run.control_id))['resolved'] == '@spec'


# ---- What was running --------------------------------------------------------


async def test_an_open_request_finishes_and_status_and_stop_work(rungs, history):
    """D9."""
    from .commands.test_cmd_submit import _conn

    token = await _run_on_1(rungs)
    opened = await _call(rungs, 'open', token)
    control = rungs.ts._task_control[token]
    await _delete(rungs, history)

    conn = _conn(rungs.ts, _caller())
    for step in ('write', 'close'):
        frame = {'token': token, 'subcommand': step, 'pipeId': opened['pipeId'], 'traceId': opened['traceId']}
        if step == 'write':
            frame['data'] = b'more'
        await conn.on_rrext_process(conn.build_request('rrext_process', arguments=frame))
    assert [step for _, step, _ in rungs.sent[-2:]] == ['write', 'close']

    assert rungs.ts.control_by_id(token, _caller(), 'task.monitor') is control and control.live
    assert await rungs.ts.stop_task(token)


@pytest.mark.parametrize('door', ['submit', 'open', 'process', 'tool'])
async def test_a_refused_request_does_not_keep_the_run_in_use(rungs, history, door):
    """D9: the run ends by its idle time however often it is asked."""
    token = await _run_on_1(rungs)
    control = rungs.ts._task_control[token]
    await _delete(rungs, history)
    last = control.last_activity
    with pytest.raises(TaskError):
        await _call(rungs, door, token)
    assert control.last_activity == last and not control.inflight


@pytest.mark.parametrize('by', ['submit-by-id', 'tool-by-name'])
async def test_a_request_refused_after_its_wait_for_the_engine_does_not_keep_the_run_in_use(
    rungs, history, monkeypatch, by
):
    """D9: the delete comes while the request waits for the run's engine; its refusal moves neither idle clock."""
    from ai.modules.task.task_engine import TaskEngine

    if by == 'submit-by-id':
        target = await _run_on_1(rungs)
        control, door = rungs.ts._task_control[target], 'submit'
    else:
        # The caller's listener of the published version, which a call by name joins before its admission (and so
        # waits for its engine); version 2 is published and version 1 deleted during that wait
        rungs.publish(ME, 1)
        control, target, door = await _fire(rungs), LISTENER, 'tool'
    engine = control.task

    async def deleted():
        rungs.publish(ME, 2)
        await _delete(rungs, history)

    _once(monkeypatch, TaskEngine, 'wait_for_running', deleted)
    clocks = (control.last_activity, engine._last_activity)
    with pytest.raises(TaskError) as refused:
        await _call(rungs, door, target)
    assert refused.value.code == TaskError.NOT_REGISTERED
    assert (control.last_activity, engine._last_activity) == clocks and not control.inflight


@pytest.mark.parametrize('door', ['submit', 'tool'])
async def test_a_stopped_engine_is_not_started_again_for_a_deleted_version(rungs, history, monkeypatch, door):
    """D7: refused before the engine, not after it."""
    token = await _run_on_1(rungs)
    await _delete(rungs, history)
    woken = AsyncMock()
    monkeypatch.setattr(rungs.ts, 'ensure_engine', woken)
    with pytest.raises(TaskError) as refused:
        await _call(rungs, door, token)
    _refused_as_deleted(refused.value)
    woken.assert_not_awaited()


@pytest.mark.parametrize('door', ['submit', 'open', 'process', 'tool'])
async def test_a_delete_while_a_stopped_engine_is_about_to_start_starts_none(rungs, history, monkeypatch, door):
    """D7: the version is deleted in the last wait before the engine's start."""
    from ai.modules.task.task_server import TaskServer
    from ai.modules.task.types import EngineState

    token = await _run_on_1(rungs)
    control = rungs.ts._task_control[token]
    control.task.state, control.task.dormant_reason = EngineState.STOPPED, 'ttl'
    rungs.ts._drop_engine(control.task)
    build = MagicMock()
    monkeypatch.setattr(rungs.ts, '_new_engine', build)
    _once(monkeypatch, TaskServer, 'settle_drains', lambda: _delete(rungs, history))
    with pytest.raises(TaskError) as refused:
        await _call(rungs, door, token)
    _refused_as_deleted(refused.value)
    build.assert_not_called()
    assert not control.inflight


@pytest.mark.parametrize('door', ['submit', 'tool'])
async def test_a_delete_while_waiting_in_the_engine_start_gate_starts_none(rungs, history, monkeypatch, door):
    """D7: the version is deleted after the last check before the start gate, while the request waits in it."""
    from ai.modules.task.types import EngineState

    token = await _run_on_1(rungs)
    control = rungs.ts._task_control[token]
    control.task.state, control.task.dormant_reason = EngineState.STOPPED, 'ttl'
    rungs.ts._drop_engine(control.task)
    build = MagicMock()
    monkeypatch.setattr(rungs.ts, '_new_engine', build)
    gate = rungs.ts._acquire_engine

    async def deleted_in_the_gate(*args, **kwargs):
        await _delete(rungs, history)
        return await gate(*args, **kwargs)

    monkeypatch.setattr(rungs.ts, '_acquire_engine', deleted_in_the_gate)
    with pytest.raises(TaskError) as refused:
        await _call(rungs, door, token)
    _refused_as_deleted(refused.value)
    build.assert_not_called()
    assert not control.inflight


# ---- A run that deploy.run or a schedule fired --------------------------------

LISTENER = 'acme.docBrain.prompt_1'


async def _fire(world, *, read=1, meanwhile=None, audience=ME):
    """A run of the place's listener as ``deploy.run`` starts it, of the version ``read`` before ``meanwhile``."""
    epoch = task_server.time.monotonic()  # the fixture's clock: the server's own
    pipeline = {**world.deployments.artifacts[('org-1', NAME, read)], 'source': 'prompt_1'}
    if meanwhile is not None:
        await meanwhile()
    key = await start_server_task_as_team(
        world.ts,
        pipeline,
        attribution=unattended_attribution(audience, org_id='org-1', billing_stamp='team-1'),
        deployment=DeploymentRef('org-1', audience, NAME),
        version=read,
        deployment_epoch=epoch,
        trigger='manual',
    )
    return world.ts.control_by_key(key)


def _says_to_stop_it_first(error, audience=ME):
    """The refusal of a run that no call moves: it must stop before a call by name is served."""
    assert error.code == TaskError.NOT_REGISTERED
    assert str(error) == (
        f'Version 1 of {NAME} was deleted and takes no new requests; '
        f"stop this run, then call '{ROOT[audience]}/{LISTENER}' by name, without a version"
    )


@pytest.mark.parametrize('by', ['id', 'name'])
async def test_a_fired_run_of_a_deleted_version_takes_no_new_request(rungs, history, by):
    """
    D7: a tool call is the one request such a run takes.

    By name the newer version published answers first: the old run is in its way, and once its version is deleted
    the call is refused as by its id.
    """
    rungs.publish(ME, 1)
    control = await _fire(rungs)
    target = control.control_id if by == 'id' else LISTENER
    await _call(rungs, 'tool', target)
    rungs.publish(ME, 2)
    assert len(rungs.sent) == 1

    await _delete(rungs, history)

    with pytest.raises(TaskError) as refused:
        await _call(rungs, 'tool', target)
    _says_to_stop_it_first(refused.value)
    assert len(rungs.sent) == 1
    assert control.live and control.task.is_live
    # A call by name is answered at once: it would find the same run on every look, and no move is logged
    assert rungs.moves() == []


@pytest.mark.parametrize('kind', ['fired-for-the-team', 'fired-for-the-store', 'pinned'])
async def test_a_run_that_is_in_no_calls_way_is_not_to_be_stopped(rungs, history, kind):
    """A shared place's run with no caller, and a listener started as ``:1``: a call by name is served beside either."""
    audience = {'fired-for-the-team': TEAM, 'fired-for-the-store': PUBLIC}.get(kind, ME)
    rungs.publish(audience, 1)
    if audience != ME:
        control = await _fire(rungs, audience=audience)
        rungs.publish(audience, 2)
    else:
        rungs.publish(audience, 2)
        await _call(rungs, 'tool', f'{LISTENER}:1')
        control = rungs.control('me')
    assert control.task.self_driven
    await _delete(rungs, history)

    admin = _caller()
    admin.organization['permissions'] = ['org.admin']  # a run with no caller on the store is its admins' to call by id
    with pytest.raises(TaskError, match='takes no new requests') as refused:
        await _call(rungs, 'tool', control.control_id, account=admin)
    assert 'stop this run' not in str(refused.value)
    await _call(rungs, 'tool', LISTENER)
    assert control.live and sorted(c.version for c in rungs.ts._task_control.values()) == [1, 2]


@AUDIENCES
async def test_a_listener_the_caller_started_by_name_is_to_be_stopped_first(rungs, history, audience):
    """It is in the way of the caller's next call by name, on every place."""
    rungs.publish(audience, 1)
    await _call(rungs, 'tool', LISTENER)
    [control] = rungs.ts._task_control.values()
    rungs.publish(audience, 2)
    await _delete(rungs, history)

    with pytest.raises(TaskError) as refused:
        await _call(rungs, 'tool', control.control_id)
    _says_to_stop_it_first(refused.value, audience)
    # By name as by id: the deleted version's code, not the superseded one (before: TASK_ENGINE_UNAVAILABLE)
    with pytest.raises(TaskError) as refused:
        await _call(rungs, 'tool', LISTENER)
    _says_to_stop_it_first(refused.value, audience)
    assert rungs.moves() == []


async def test_a_fired_start_overtaken_by_the_delete_registers_nothing(rungs, history):
    """D7: it read version 1; the delete returned before the run was registered."""
    rungs.publish(ME, 1)

    async def deleted():
        rungs.publish(ME, 2)
        await _delete(rungs, history)

    with pytest.raises(Exception, match='Version 1 of acme.docBrain was deleted'):
        await _fire(rungs, meanwhile=deleted)
    assert list(rungs.ts._task_control.values()) == []


@pytest.mark.parametrize('when', ['held', 'starting'])
async def test_a_fired_run_is_checked_after_a_gap(rungs, history, bus, when):
    """D10: a fired run held at the gap, and one that read its version before the gap and registers after it."""
    other = await _other_process(rungs)
    other.publish(ME, 1)

    async def lost():
        _forget(rungs, history)
        bus._subscribers.gap()
        await _settle(other.ts)

    if when == 'held':
        control = await _fire(other)
        await lost()
    else:
        control = await _fire(other, meanwhile=lost)
        await _settle(other.ts)

    assert other.ts._versions_deleted == {('org-1', NAME, 1)}
    with pytest.raises(TaskError) as refused:
        await _call(other, 'tool', control.control_id)
    _says_to_stop_it_first(refused.value)


@pytest.mark.parametrize('read, expected', [('before', [('org-1', NAME, 2)]), ('after', [])])
async def test_only_a_fire_that_read_before_the_gap_asks_and_for_its_own_version(
    rungs, history, bus, monkeypatch, read, expected
):
    """Schedules go on firing for days after a gap: one that read the registry after it has nothing to ask."""
    other = await _other_process(rungs)
    await _run_on_1(other)  # held, of version 1; the place publishes 2 now
    asked = []

    async def gap():
        bus._subscribers.gap()
        await _settle(other.ts)
        asked.clear()  # what the gap itself asked, for the runs held

    async def read_version_deleted(*version):
        asked.append(version)
        return False

    monkeypatch.setattr(deploy_events, 'read_version_deleted', read_version_deleted)
    if read == 'after':
        await gap()
    await _fire(other, read=2, meanwhile=gap if read == 'before' else None)
    await _settle(other.ts)
    assert asked == expected


# ---- A run that deploy.run or a schedule fired, and a newer version ------------


def _says_the_old_version_runs(error):
    """The refusal of a call by name whose place published version 2 while version 1 still runs."""
    assert (error.code, error.reason, error.version) == (
        TaskError.ENGINE_UNAVAILABLE,
        'superseded',
        1,
    )
    assert str(error).startswith(f"Version 1 of '{LISTENER}' still runs on the me rung; version 2 answers once that")
    assert str(error).endswith('stop it and call it again to run the new version')


@pytest.fixture(params=['run now', 'schedule'])
def fires(request, rungs, monkeypatch):
    """One firing of the place's listener through the code of its door: ``deploy.run``'s or the scheduler's own."""
    from ai.modules.task import task_scheduler
    from ai.modules.task.commands import cmd_pipe

    from .commands.test_cmd_deploy import _account_info, _make_conn

    store = rungs.deployments
    for name in ('deployments_mark_run', 'audit', 'deployments_record'):
        setattr(store, name, AsyncMock())
    for module in (cmd_pipe, task_scheduler):
        monkeypatch.setattr(module, 'account', store)
    rungs.ts.broadcast_server_event = AsyncMock()
    scheduler = task_scheduler.TaskScheduler(rungs.ts)

    async def fire(audience=ME):
        place = ('org-1', audience, NAME)
        # The fake keeps a store listing apart from the pointers: the fire reads its pointer row, for the fire only
        listing = store.publics.get(('org-1', NAME)) if audience == PUBLIC else None
        if listing is not None:
            store.deployments[place] = {'teamId': PUBLIC, 'version': listing['version'], 'state': listing['state']}
        store.deployments[place]['schedules'] = {'prompt_1': {'cron': '* * * * *', 'ttl': 600}}
        # Only a source takes a run-now or a schedule: the pipeline marks its listener as one, as a real pipeline does
        for artifact in store.artifacts.values():
            for component in artifact['components']:
                if component['id'] == 'prompt_1':
                    component['config'] = {**component.get('config', {}), 'mode': 'Source'}
        before = set(rungs.ts._task_control)
        if request.param == 'run now':
            conn = _make_conn(_account_info(user_id='user-a'), scheduler=scheduler)
            conn._server = rungs.ts
            monkeypatch.setattr(type(conn), '_scheduler', scheduler, raising=False)
            await conn._deploy_run({}, {'projectId': NAME, 'sourceId': 'prompt_1', 'teamId': audience})
        else:
            record = {**store.deployments[('org-1', audience, NAME)], 'projectId': NAME}
            scheduler.sync('org-1', record)
            await scheduler._start_run(scheduler._entries[(audience, NAME, 'prompt_1')])
        if listing is not None:
            del store.deployments[place]
        (started,) = set(rungs.ts._task_control) - before
        return rungs.ts._task_control[started]

    return fire


async def test_a_fired_run_says_its_version(rungs, fires):
    """Its events, its usage row and a reply name the version it was started on."""
    rungs.publish(ME, 1)
    control = await fires()
    assert control.version == 1 and not control.pinned
    assert control.run_identity()['version'] == 1 and 'pinned' not in control.run_identity()
    assert control.publication() == (ME, 1)


@pytest.mark.parametrize('name', [LISTENER, f'{LISTENER}:1', f'@me/{LISTENER}'])
async def test_a_call_joins_a_fired_run_of_the_published_version(rungs, name):
    """By plain name, or with the version it is on: the one run, not a second beside it."""
    rungs.publish(ME, 1)
    control = await _fire(rungs)
    await _call(rungs, 'tool', name)
    assert [engine for engine, _, _ in rungs.sent] == [control.task]
    assert list(rungs.ts._task_control.values()) == [control]


async def test_a_newer_version_leaves_a_fired_run_alone_and_a_name_is_told(rungs, fires):
    """R01-C04-06-b1. Before: the call was answered by version 1, with nothing in the reply to say so."""
    rungs.publish(ME, 1)
    control = await fires()
    engine, token = control.task, control.control_id
    rungs.publish(ME, 2)

    for _ in range(2):
        with pytest.raises(TaskError) as refused:
            await _call(rungs, 'tool', LISTENER)
        _says_the_old_version_runs(refused.value)
    assert rungs.sent == []
    assert (control.task, control.control_id, control.version, control.live) == (engine, token, 1, True)

    # By its id it still answers
    await _call(rungs, 'tool', token)
    assert [sent for sent, _, _ in rungs.sent] == [engine]


async def test_the_next_run_is_of_the_new_version(rungs, fires):
    """Once the old run is stopped, a call by name and a fire both start version 2."""
    rungs.publish(ME, 1)
    old = await fires()
    rungs.publish(ME, 2)
    assert await rungs.ts.stop_task(old.control_id)

    await _call(rungs, 'tool', LISTENER)
    assert rungs.control('me').version == 2
    assert await rungs.ts.stop_task(rungs.control('me').control_id)
    assert (await fires()).version == 2


async def test_a_callers_own_team_run_is_apart_from_the_fired_one(rungs, fires):
    """On a team each caller has a run of their own: the fired one neither answers nor refuses it."""
    rungs.publish(TEAM, 1)
    fired = await fires(TEAM)
    rungs.publish(TEAM, 2)
    await _call(rungs, 'tool', LISTENER)
    mine = next(c for c in rungs.ts._task_control.values() if c is not fired)
    assert (fired.version, fired.live, mine.version) == (1, True, 2)


# Fired by the scheduler, through its own code: deploy.run on @public needs an org admin, which the fixture's caller is not
@pytest.mark.parametrize('fires', ['schedule'], indirect=True)
async def test_on_a_server_with_one_user_a_fired_store_run_is_in_the_way_too(rungs, fires):
    """
    The one user's id is the org's too (on such a server all are 'local'): their own @public run and the fired one
    are the same run, so a newer version is refused by name, as on @me. Another caller is served beside it
    (``test_a_run_that_is_in_no_calls_way_is_not_to_be_stopped``).
    """
    one_user = _caller('org-1', org='org-1')
    one_user.organization['permissions'] = ['org.admin']  # the one user administers the one org
    rungs.publish(PUBLIC, 1)
    control = await fires(PUBLIC)
    rungs.publish(PUBLIC, 2)

    with pytest.raises(TaskError) as refused:
        await _call(rungs, 'tool', LISTENER, account=one_user)
    error = refused.value
    assert (error.code, error.reason, error.version) == (TaskError.ENGINE_UNAVAILABLE, 'superseded', 1)
    assert str(error).startswith(f"Version 1 of '{LISTENER}' still runs on the public rung; version 2 answers once")
    assert rungs.sent == [] and list(rungs.ts._task_control.values()) == [control]
    assert (control.version, control.live) == (1, True)


async def test_a_publication_switched_off_while_a_fired_run_starts_refuses_it(rungs):
    """The fire read the publication before the switch: no run is left behind it."""
    rungs.publish(ME, 1)

    async def switched_off():
        await rungs.ts.release_deployment_holds(DeploymentRef('org-1', ME, NAME))

    with pytest.raises(Exception, match='while it started'):
        await _fire(rungs, meanwhile=switched_off)
    assert list(rungs.ts._task_control.values()) == []


# ---- A delete while a call is under way --------------------------------------


@pytest.mark.parametrize('door', ['submit', 'open', 'process', 'tool'])
@pytest.mark.parametrize('point', ['read', 'fetched', 'starting', 'waiting'])
@pytest.mark.parametrize('name, version', [(ADDRESS, 2), (f'@me/{ADDRESS}', 2), (f'{ADDRESS}:1', None)])
async def test_a_delete_at_any_step_of_a_call_by_name(rungs, history, monkeypatch, name, version, point, door):
    """
    D7: the place moves to version 2 and version 1 is deleted while a call that read version 1 is under way.

    A name is answered by version 2, at once; a name that gave ``:1`` is refused.
    """
    from ai.modules.task import task_server as task_server_module
    from ai.modules.task.task_engine import TaskEngine

    rungs.publish(ME, 1)

    async def delete():
        rungs.publish(ME, 2)
        await _delete(rungs, history)

    owner, step = {
        'read': (task_server_module, 'resolve_pins'),
        'fetched': (rungs.deployments, 'deployments_artifact'),
        'starting': (TaskEngine, 'start_task'),
        'waiting': (TaskEngine, 'wait_for_running'),
    }[point]
    _once(monkeypatch, owner, step, delete)

    if version is None:
        with pytest.raises(TaskError) as refused:
            await _call(rungs, door, name)
        assert refused.value.code == TaskError.NOT_REGISTERED
        assert rungs.sent == []
        if point in ('starting', 'waiting'):
            # Not "has no version 1" from one more look: the sentence that says what to call
            assert str(refused.value).endswith('by name, without a version')
        if point in ('read', 'fetched'):
            # Deleted before it registered: no run is left of it
            assert list(rungs.ts._task_control.values()) == []
    else:
        await _call(rungs, door, name)
        assert [engine.engine_key for engine, _, _ in rungs.sent] == [rungs.control('me').task.engine_key]
        assert rungs.control('me').version == version
    _nothing_left(rungs)


async def test_a_call_by_id_under_way_is_refused_at_its_admission(rungs, history, monkeypatch):
    """D7: the last check is the admission, with no wait after it."""
    from ai.modules.task.task_engine import TaskEngine

    token = await _run_on_1(rungs)
    rungs.sent.clear()

    async def delete():
        await _delete(rungs, history)

    _once(monkeypatch, TaskEngine, 'wait_for_running', delete)
    with pytest.raises(TaskError) as refused:
        await _call(rungs, name=token)
    _refused_as_deleted(refused.value)
    assert rungs.sent == []
    _nothing_left(rungs)


async def test_an_artifact_that_cannot_be_read_is_said_as_it_is(rungs, history, monkeypatch):
    """D7, its limit: only the history's delete line makes a missing artifact a deleted version."""
    rungs.publish(ME, 1)
    monkeypatch.setattr(rungs.deployments, 'deployments_artifact', AsyncMock(side_effect=StorageError('disk')))
    with pytest.raises(StorageError, match='disk'):
        await _call(rungs)


async def test_a_delete_heard_here_is_known_when_the_history_cannot_be_read(rungs, history, monkeypatch):
    """D7: what this process heard of the delete comes before the history."""
    from ai.modules.task import task_server as task_server_module

    rungs.publish(ME, 1)

    async def delete():
        rungs.publish(ME, 2)
        await _delete(rungs, history)
        monkeypatch.setattr(rungs.deployments, 'deployments_history', AsyncMock(side_effect=StorageError('disk')))

    _once(monkeypatch, task_server_module, 'resolve_pins', delete)
    await _call(rungs)
    assert rungs.control('me').version == 2


async def test_a_delete_a_call_learns_from_the_history_refuses_the_runs_held_here(rungs, history, monkeypatch):
    """D7, D10: another process deleted version 1 and this one never heard; a call reads its history meanwhile."""
    from ai.modules.task import task_server as task_server_module

    # A run of ``:1`` beside the published version 2; then the place rolls back to 1
    rungs.publish(ME, 1)
    rungs.publish(ME, 2)
    token = (await _call(rungs, name=f'{ADDRESS}:1'))['token']
    rungs.publish(ME, 1)

    async def deleted_elsewhere():
        rungs.publish(ME, 2)
        _forget(rungs, history)

    # A call by name reads version 1, which is gone when its artifact is read: the history says it was deleted
    _once(monkeypatch, task_server_module, 'resolve_pins', deleted_elsewhere)
    assert (await _call(rungs))['version'] == 2

    # Known here now: the run of ``:1`` takes no new request by its id (before: version 1 answered)
    assert rungs.ts._versions_deleted == {('org-1', NAME, 1)}
    with pytest.raises(TaskError) as refused:
        await _call(rungs, name=token)
    _refused_as_deleted(refused.value)


# ---- The other server processes ----------------------------------------------


async def _other_process(rungs):
    """A second server process on the same registry and bus, as ``_Rungs`` is the first."""
    other = _Rungs(rungs.deployments)
    other.sent, other.admitted = rungs.sent, rungs.admitted
    other.ts.subscribe_server_bus()
    return other


async def test_every_process_refuses_the_version_once_it_hears(rungs, history):
    """D10."""
    other = await _other_process(rungs)
    token = await _run_on_1(other)

    await _delete(rungs, history)
    await _settle(other.ts)

    with pytest.raises(TaskError) as refused:
        await _call(other, name=token)
    _refused_as_deleted(refused.value)
    assert (await _call(other))['version'] == 2


async def test_after_a_gap_a_held_version_deleted_meanwhile_is_refused(rungs, history, bus):
    """D10: the message was lost; the history of each version held says what it said."""
    other = await _other_process(rungs)
    token = await _run_on_1(other)
    _forget(rungs, history)
    assert (await _call(other, name=token))['version'] == 1  # nothing was heard yet

    bus._subscribers.gap()
    await _settle(other.ts)

    with pytest.raises(TaskError) as refused:
        await _call(other, name=token)
    _refused_as_deleted(refused.value)
    assert other.ts._versions_deleted == {('org-1', NAME, 1)}


async def test_a_start_under_way_during_a_gap_is_checked_when_it_registers(rungs, history, bus, monkeypatch):
    """D10: the re-check after the gap cannot see a run that is not registered yet."""
    other = await _other_process(rungs)
    other.publish(ME, 1)

    async def lost_meanwhile():
        other.publish(ME, 2)
        _forget(rungs, history)
        bus._subscribers.gap()
        await _settle(other.ts)
        assert other.ts._versions_deleted == frozenset()

    _once(monkeypatch, rungs.deployments, 'deployments_artifact', lost_meanwhile)
    body = await _call(other)
    await _settle(other.ts)

    assert other.ts._versions_deleted == {('org-1', NAME, 1)}
    # The call itself waited for the history of its run's version: refused before its frame, it looked again and
    # moved the run to the published version (before: it was taken on version 1, and only the next request refused)
    assert body['version'] == 2 and other.control('me').control_id == body['token']
    assert other.moves() == [f'Call to "{ADDRESS}" moved from @me v1 to @me v2: its version was deleted']
    assert (await _call(other, name=body['token']))['version'] == 2


async def test_a_move_under_way_during_a_gap_is_checked_on_its_new_version(rungs, history, bus, monkeypatch):
    """D10: the re-check after the gap sees the version the run was on, not the one a call is moving it to."""
    other = await _other_process(rungs)
    token = await _run_on_1(other)
    real, reads = other.ts._left_version, []

    async def left_version(*args):
        """The last read of the rung before the move; version 2 is replaced and deleted while the bus is away."""
        left = await real(*args)
        reads.append(left)
        if len(reads) == 2:
            other.publish(ME, 3)
            _forget(rungs, history, 2)
            bus._subscribers.gap()
            await _settle(other.ts)
            assert other.ts._versions_deleted == frozenset()
        return left

    monkeypatch.setattr(other.ts, '_left_version', left_version)
    body = await _call(other)
    await _settle(other.ts)

    assert other.ts._versions_deleted == {('org-1', NAME, 2)}
    # The call waited for the history of version 2, the one it moved the run to: refused before its frame, it looked
    # again and moved the run on to version 3 (before: it was taken on version 2, and only the next request refused)
    assert (body['version'], body['token'], len(reads)) == (3, token, 4)
    assert other.moves() == [f'Call to "{ADDRESS}" moved from @me v2 to @me v3: its version was deleted']


async def test_a_history_that_cannot_be_read_after_a_gap_refuses_nothing_and_says_so(rungs, bus, monkeypatch):
    """D10: an unreadable history is no evidence of a delete."""
    said = []
    monkeypatch.setattr(deploy_events, 'warning', said.append)
    other = await _other_process(rungs)
    token = await _run_on_1(other)
    monkeypatch.setattr(rungs.deployments, 'deployments_history', AsyncMock(side_effect=StorageError('disk')))
    bus._subscribers.gap()
    await _settle(other.ts)
    assert (await _call(other, name=token))['version'] == 1
    assert said == [f'[DEPLOY] {NAME} v1: whether it was deleted could not be read: StorageError']


async def test_a_history_that_could_not_be_read_after_a_gap_is_read_again(rungs, history, bus, monkeypatch):
    """D10: the history comes back after the gap's re-check failed to read it; the deleted version is refused then."""
    from ai.modules.task import task_server as task_server_module

    monkeypatch.setattr(task_server_module, 'CONST_VERSION_RECHECK_RETRY', 0)
    other = await _other_process(rungs)
    token = await _run_on_1(other)
    _forget(rungs, history)
    readable = rungs.deployments.deployments_history
    reads = []

    async def down_once(*args, **kwargs):
        reads.append(1)
        if len(reads) == 1:
            raise StorageError('disk')
        return await readable(*args, **kwargs)

    monkeypatch.setattr(rungs.deployments, 'deployments_history', down_once)
    bus._subscribers.gap()
    await _settle(other.ts)
    # Before: one read, which failed; the deleted version kept answering by id for as long as the run lived
    for _ in range(5):
        await asyncio.sleep(0)
        await _settle(other.ts)

    assert len(reads) == 2 and other.ts._versions_deleted == {('org-1', NAME, 1)}
    with pytest.raises(TaskError) as refused:
        await _call(other, name=token)
    _refused_as_deleted(refused.value)
    assert other.ts._versions_retry is None


async def test_a_history_read_again_is_given_up_once_no_run_is_on_the_version(rungs, history, bus, monkeypatch):
    """D10: the re-read is for the runs held here; once none is on the version, nothing is read again."""
    other = await _other_process(rungs)
    token = await _run_on_1(other)
    reads = []

    async def down(*args, **kwargs):
        reads.append(1)
        raise StorageError('disk')

    monkeypatch.setattr(rungs.deployments, 'deployments_history', down)
    bus._subscribers.gap()
    await _settle(other.ts)
    retry = other.ts._versions_retry
    assert len(reads) == 1 and retry is not None and other.ts._versions_unread == {('org-1', NAME, 1)}

    # The run is removed before the re-read is due; when it is due, nothing is read
    await other.ts.remove_task(token)
    retry.cancel()
    other.ts._recheck_unread_versions()
    await _settle(other.ts)
    assert len(reads) == 1 and other.ts._versions_retry is None and other.ts._versions_unread == frozenset()


def _history_held_back(monkeypatch):
    """The history read a re-check starts, held until the test answers it: ``answer(True|False|None)``."""
    asked, gate = [], asyncio.get_running_loop().create_future()

    async def read_version_deleted(*version):
        asked.append(version)
        return await asyncio.shield(gate)

    monkeypatch.setattr(deploy_events, 'read_version_deleted', read_version_deleted)
    return asked, gate.set_result


async def _turns(n=20):
    """Let the loop run without waiting for what is in the background."""
    for _ in range(n):
        await asyncio.sleep(0)


@pytest.mark.parametrize('answer', [True, False, None], ids=['deleted', 'not-deleted', 'unreadable'])
@pytest.mark.parametrize('door', ['submit', 'stream', 'tool'])
async def test_a_request_during_the_history_read_after_a_gap_waits_for_its_answer(
    rungs, history, bus, monkeypatch, door, answer
):
    """D10: before, the request was taken on the deleted version while the re-check was still reading its history."""
    other = await _other_process(rungs)
    token = await _run_on_1(other)
    _forget(rungs, history)
    asked, read = _history_held_back(monkeypatch)
    bus._subscribers.gap()
    await _turns()
    assert asked == [('org-1', NAME, 1)]
    other.sent.clear()
    control = other.ts._task_control[token]
    clocks = (control.last_activity, control.task._last_activity)

    if door == 'stream':
        request = asyncio.ensure_future(_call(other, name=token, data=None))
    else:
        request = asyncio.ensure_future(_call(other, door, token))
    await _turns()
    assert not request.done() and other.sent == []

    read(answer)
    if answer:
        with pytest.raises(TaskError) as refused:
            await request
        _refused_as_deleted(refused.value)
        assert other.sent == []
        # The refused request moved neither idle clock
        assert (control.last_activity, control.task._last_activity) == clocks and not control.inflight
        # Refused before any frame: the name finds the published version
        assert (await _call(other))['version'] == 2
    else:
        # Not deleted, or a history that cannot be read: taken, as before the gap
        await request
        assert other.ts._versions_deleted == frozenset()
        assert other.ts._versions_unread == (frozenset() if answer is False else {('org-1', NAME, 1)})
    await _settle(other.ts)


@pytest.mark.parametrize('door', ['submit', 'open', 'process', 'tool'])
async def test_a_stopped_engine_is_not_started_again_before_the_history_read_after_a_gap_answers(
    rungs, history, bus, monkeypatch, door
):
    """D7: before, the request started the engine of the deleted version, and was refused only at its admission."""
    from ai.modules.task.types import EngineState

    other = await _other_process(rungs)
    token = await _run_on_1(other)
    control = other.ts._task_control[token]
    control.task.state, control.task.dormant_reason = EngineState.STOPPED, 'ttl'
    other.ts._drop_engine(control.task)
    build = MagicMock()
    monkeypatch.setattr(other.ts, '_new_engine', build)
    _forget(rungs, history)
    asked, read = _history_held_back(monkeypatch)
    bus._subscribers.gap()
    await _turns()
    assert asked == [('org-1', NAME, 1)]

    request = asyncio.ensure_future(_call(other, door, token))
    await _turns()
    build.assert_not_called()
    assert not request.done()
    read(True)
    with pytest.raises(TaskError) as refused:
        await request
    _refused_as_deleted(refused.value)
    build.assert_not_called()
    assert not control.inflight
    await _settle(other.ts)


@pytest.mark.parametrize('by', ['id', 'name'])
@pytest.mark.parametrize('door', ['submit', 'stream', 'open', 'process', 'tool'])
async def test_a_request_waiting_for_the_history_read_keeps_its_run_past_its_idle_time(
    rungs, history, bus, monkeypatch, door, by
):
    """Before, a run whose idle time ran out during the wait was ended, and the request refused or sent to a new run."""
    other = await _other_process(rungs)
    other.publish(ME, 1)
    token = (await _call(other))['token']
    control = other.ts._task_control[token]
    _, read = _history_held_back(monkeypatch)
    bus._subscribers.gap()
    await _turns()
    other.sent.clear()

    name = token if by == 'id' else ADDRESS
    if door == 'stream':
        request = asyncio.ensure_future(_call(other, name=name, data=None))
    else:
        request = asyncio.ensure_future(_call(other, door, name))
    await _turns()
    assert not request.done()

    # The run's idle time runs out while the request waits: the run stays, and the request is taken on it
    await other.ts._ttl_cycle(now=control.last_activity + control.ttl + 1)
    read(False)
    answer = await asyncio.wait_for(request, 5)
    assert answer.get('token', token) == token and other.ts._task_control.get(token) is control and control.live
    assert not control.inflight
    await _settle(other.ts)


@pytest.mark.parametrize('answer', [True, None], ids=['deleted', 'unreadable'])
async def test_the_first_request_on_a_run_that_registers_after_a_gap_waits_for_its_history(
    rungs, history, bus, monkeypatch, answer
):
    """D10: the start's re-check reads in the background; the first request on the run waits for the answer."""
    other = await _other_process(rungs)
    other.publish(ME, 1)
    asked, read = [], None

    async def gap_meanwhile():
        """The bus is away after the start read its version; nothing is held yet, so nothing is read."""
        nonlocal asked, read
        bus._subscribers.gap()
        await _settle(other.ts)
        asked, read = _history_held_back(monkeypatch)

    control = await _fire(other, meanwhile=gap_meanwhile)
    _forget(rungs, history)
    await _turns()
    assert asked == [('org-1', NAME, 1)]

    request = asyncio.ensure_future(_call(other, 'tool', control.control_id))
    await _turns()
    assert not request.done() and other.sent == []

    read(answer)
    if answer:
        with pytest.raises(TaskError) as refused:
            await request
        _says_to_stop_it_first(refused.value)
        assert other.sent == []
    else:
        await request
        assert len(other.sent) == 1
    await _settle(other.ts)


async def test_a_streamed_submit_has_its_params_checked_on_the_version_it_is_told(rungs, history, bus, monkeypatch):
    """
    Before, the params were checked before the wait for a history read: a run moved to another version during the
    wait was told it had begun there, with params that version does not take.
    """
    other = await _other_process(rungs)
    other.publish(ME, 1, pipeline={**sharing._pipeline(), 'parameters': {'tone': 'prompt_1.instructions'}})
    await _call(other)
    _, read = _history_held_back(monkeypatch)
    bus._subscribers.gap()
    await _turns()

    request = asyncio.ensure_future(_call(other, name=f'@me/{ADDRESS}', data=None, params={'tone': ['Be brief.']}))
    await _turns()
    assert not request.done()
    # Meanwhile a call by name moves the run onto version 2, which has no parameter
    other.publish(ME, 2)
    assert (await asyncio.wait_for(_call(other), 5))['version'] == 2
    read(False)

    with pytest.raises(TaskError) as refused:
        await request
    assert refused.value.code == TaskError.PARAM_REJECTED
    assert str(refused.value) == f"params rejected on '{ADDRESS}' (@me, version 2): tone"
    await _settle(other.ts)


async def test_a_history_read_under_way_holds_up_no_other_version(rungs, history, bus, monkeypatch):
    """A read of version 1 that has not answered: a call by name on version 2 is served at once."""
    other = await _other_process(rungs)
    token = await _run_on_1(other)
    asked, read = _history_held_back(monkeypatch)
    bus._subscribers.gap()
    await _turns()
    assert asked == [('org-1', NAME, 1)]

    # The call moves the run onto version 2, which no read is about
    assert (await asyncio.wait_for(_call(other), 5))['version'] == 2
    assert other.control('me').control_id == token
    read(False)
    await _settle(other.ts)


async def test_a_history_read_that_does_not_answer_in_time_takes_the_request(rungs, history, bus, monkeypatch):
    """D10: a read that hangs counts as one that could not be read: the request is taken, and the version read again."""
    from ai.modules.task import task_server as task_server_module

    monkeypatch.setattr(task_server_module, 'CONST_VERSION_READ_TIMEOUT', 0.05)
    said = []
    monkeypatch.setattr(task_server_module, 'warning', said.append)
    other = await _other_process(rungs)
    token = await _run_on_1(other)
    _history_held_back(monkeypatch)
    bus._subscribers.gap()
    await _turns()

    assert (await asyncio.wait_for(_call(other, name=token), 5))['version'] == 1
    assert other.ts._versions_unread == {('org-1', NAME, 1)}
    assert f'[DEPLOY] {NAME} v1: whether it was deleted was not read in time' in said
    other.ts._versions_retry.cancel()


async def test_a_request_waits_for_history_reads_no_longer_than_the_read_timeout_in_all(
    rungs, history, bus, monkeypatch
):
    """Before, each gap that read the version again began a new wait: gaps that kept coming held the request for ever."""
    from ai.modules.task import task_server as task_server_module

    monkeypatch.setattr(task_server_module, 'warning', lambda *_: None)
    other = await _other_process(rungs)
    token = await _run_on_1(other)
    reads = []

    async def read_version_deleted(*version):
        """Each read is held until the test answers it, never by a timer: a read gives up only when told."""
        reads.append(asyncio.get_running_loop().create_future())
        return await asyncio.shield(reads[-1])

    monkeypatch.setattr(deploy_events, 'read_version_deleted', read_version_deleted)
    # The reads are given a minute: none of them ends by itself during the test
    monkeypatch.setattr(task_server_module, 'CONST_VERSION_READ_TIMEOUT', 60)
    bus._subscribers.gap()
    await _turns()
    assert len(reads) == 1

    # The request's own wait is given 0.05 s in all: the one deadline this test is about
    monkeypatch.setattr(task_server_module, 'CONST_VERSION_READ_TIMEOUT', 0.05)
    request = asyncio.ensure_future(_call(other, name=token))
    await _turns()
    assert not request.done()
    monkeypatch.setattr(task_server_module, 'CONST_VERSION_READ_TIMEOUT', 60)
    try:
        # The bus goes away again and again: each gap reads the version again, and the read before it then answers.
        # A request that began a new wait on each read would wait on the newest for its whole minute.
        for _ in range(3):
            bus._subscribers.gap()
            await _turns()
            reads[-2].set_result(False)
            await _turns()
        assert (await asyncio.wait_for(asyncio.shield(request), 5))['version'] == 1
    finally:
        request.cancel()
        for held in reads:
            if not held.done():
                held.set_result(None)
        await _settle(other.ts)
        if other.ts._versions_retry is not None:
            other.ts._versions_retry.cancel()


@pytest.mark.parametrize('door', ['submit', 'tool'])
async def test_a_request_waits_for_history_reads_no_longer_than_the_read_timeout_over_both_its_waits(
    rungs, history, bus, monkeypatch, door
):
    """The wait before the engine ran out; a read that begins before the wait at the admission does not begin a new one."""
    from ai.modules.task import task_server as task_server_module
    from ai.modules.task.task_server import TaskServer

    monkeypatch.setattr(task_server_module, 'CONST_VERSION_READ_TIMEOUT', 0.05)
    monkeypatch.setattr(task_server_module, 'warning', lambda *_: None)
    other = await _other_process(rungs)
    token = await _run_on_1(other)
    _, read = _history_held_back(monkeypatch)
    bus._subscribers.gap()
    await _turns()

    async def another_gap():
        """The bus goes away again while the engine is looked up: its read would hold a new wait for a minute."""
        monkeypatch.setattr(task_server_module, 'CONST_VERSION_READ_TIMEOUT', 60)
        bus._subscribers.gap()
        await _turns()

    _once(monkeypatch, TaskServer, 'ensure_engine', another_gap)
    try:
        assert (await asyncio.wait_for(_call(other, door, token), 5)) is not None
    finally:
        read(None)
        await _settle(other.ts)
        if other.ts._versions_retry is not None:
            other.ts._versions_retry.cancel()


async def test_a_message_the_bus_does_not_carry_is_said_and_the_delete_goes_on(rungs, history, monkeypatch):
    """D10: logged as an unpublish's is; this process refuses all the same."""

    class _Down(MemoryServerBus):
        def publish(self, *_, **__):
            raise ConnectionError('secret host')

    said = []
    monkeypatch.setattr(deploy_events, 'error', said.append)
    monkeypatch.setattr(deploy_events, 'CONST_RELEASE_PUBLISH_BACKOFF', 0)
    install_server_bus(_Down())
    token = await _run_on_1(rungs)
    await _delete(rungs, history)
    assert len(said) == 1 and 'ConnectionError' in said[0] and 'secret host' not in said[0]
    with pytest.raises(TaskError):
        await _call(rungs, name=token)


async def test_a_message_without_a_version_number_marks_nothing(rungs, bus, monkeypatch):
    """A message is data: one that names no number is dropped, and the server's log says so."""
    from ai.modules.task import task_server as task_server_module

    said = []
    monkeypatch.setattr(task_server_module, 'warning', said.append)
    rungs.ts.subscribe_server_bus()
    for version in ('1x', '-1', '²'):
        payload = {'org_id': 'org-1', 'project_id': NAME, 'version': version}
        bus.publish(TOPIC_VERSION_DELETED, payload, sender='another-process')
    await _settle(rungs.ts)
    assert rungs.ts._versions_deleted == frozenset()
    assert len([line for line in said if 'names no version number' in line]) == 3
