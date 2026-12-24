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

"""A deleted version of a pipeline ends its runs, in every server process (R02-C01-01-b1).

Before, a run of a deleted version went on answering by its run id: a ``:1`` run, and a caller's run still on the
version after a newer one was published. The delete is now the kill switch a disable or a remove already is: every
run of the version ends, on every rung and in every process, and a run of it the pass did not reach, or one that
registered while the delete ran, is refused on its next request with the reason. Two task servers on one in-process
bus stand for two processes of one server, as in ``test_release_bus``.

No test waits on the clock: a stamp is compared with the epochs a test hands it.
"""

from __future__ import annotations

import asyncio
import copy
from typing import Any, Dict, List
from unittest.mock import MagicMock

import pytest

import ai.account
from ai.account.server_bus import TOPIC_HOLDS_RELEASE_VERSION, MemoryServerBus, install_server_bus
from ai.modules.task import deploy_events
from ai.modules.task.task_control import DeploymentRef
from ai.modules.task.task_server import VERSION_DELETED_REASON, TaskServer
from ai.modules.task.types import TaskError

from . import test_task_engine_sharing as sharing
from .test_task_engine_sharing import _pipeline, _server

# The runtime-model fixtures, shared with the engine-sharing tests
catalog = sharing.catalog
engines = sharing.engines

NAME = 'acme.docBrain'
ME = DeploymentRef(org_id='org-1', team_id='=user/user-a', project_id=NAME)
TEAM = DeploymentRef(org_id='org-1', team_id='=team/team-1', project_id=NAME)
TEAM2 = DeploymentRef(org_id='org-1', team_id='=team/team-2', project_id=NAME)
OTHER = DeploymentRef(org_id='org-1', team_id='=team/team-1', project_id='acme.other')


@pytest.fixture(autouse=True)
def bus():
    """A fresh in-process server bus for every test, so no subscription outlives its test."""
    fresh = MemoryServerBus()
    install_server_bus(fresh)
    yield fresh
    install_server_bus(None)


@pytest.fixture(autouse=True)
def versions(monkeypatch) -> Dict[str, List[int]]:
    """The versions the registry lists, by registry name, as ``account.deployments_versions`` reads them."""
    table: Dict[str, List[int]] = {NAME: [1, 2, 3], 'acme.other': [1]}

    async def deployments_versions(org_id, project_id):
        return [{'version': v, 'kind': 'pipe', 'state': 'ready'} for v in table.get(project_id, [])]

    async def is_org_member(org_id, user_id):
        # A personal publication's run with no person behind it runs while its publisher is a member
        return True

    monkeypatch.setattr(ai.account.account, 'deployments_versions', deployments_versions, raising=False)
    monkeypatch.setattr(ai.account.account, 'is_org_member', is_org_member, raising=False)
    return table


# =============================================================================
# HELPERS
# =============================================================================


async def _process() -> TaskServer:
    """One server process: a task server subscribed to the bus."""
    ts = _server()
    ts.subscribe_server_bus()
    return ts


async def _settle(*servers: TaskServer) -> None:
    """Let every release a bus message handed to a server's loop run to its end."""
    for _ in range(5):
        await asyncio.sleep(0)
        pending = [task for ts in servers for task in list(ts._release_tasks)]
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)


async def _run(
    ts, deployment: DeploymentRef, version: int, *, pinned=False, user='user-a', instructions='v', deployment_epoch=None
):
    """A run of ``version`` of ``deployment``'s pipeline, as a call by name (or by ``:<version>``) starts one."""
    owner_kind = 'user' if deployment.team_id.startswith('=user/') else 'team'
    pipeline = _pipeline(project_id=deployment.project_id.split('.', 1)[1], instructions=[f'{instructions}{version}'])
    result = await ts.start_task(
        {'command': 'execute', 'arguments': {'pipeline': copy.deepcopy(pipeline)}},
        MagicMock(),
        client_id=user,
        user_id=user,
        team_id=deployment.team_id.split('/', 1)[1] if owner_kind == 'team' else 'team-1',
        org_id=deployment.org_id,
        owner_kind=owner_kind,
        developer_id='acme',
        deployment=deployment,
        rung={'user': 'me', 'team': 'team'}[owner_kind],
        version=version,
        pinned=pinned,
        deployment_epoch=deployment_epoch,
    )
    control = ts._task_control[result['token']]
    assert (control.version, control.deployment) == (version, deployment)
    return control


async def _sent(ts):
    """A pipeline the caller sent: it resolved through no deployment."""
    result = await ts.start_task(
        {'command': 'execute', 'arguments': {'pipeline': _pipeline(instructions=['sent'])}},
        MagicMock(),
        client_id='user-a',
        user_id='user-a',
        team_id='team-1',
        org_id='org-1',
        developer_id='acme',
    )
    return ts._task_control[result['token']]


def _removals(ts: TaskServer) -> List[Any]:
    """Record each ``remove_task`` call's key and reason; the removal still runs."""
    calls: List[Any] = []
    real = ts.remove_task

    async def recorded(key, **kwargs):
        calls.append((key, kwargs.get('reason')))
        return await real(key, **kwargs)

    ts.remove_task = recorded
    return calls


# =============================================================================
# THE RUNS A DELETE ENDS
# =============================================================================


async def test_a_delete_ends_every_run_of_the_version_and_no_other(catalog, engines):
    """A ``:1`` run, a caller's run still on version 1, and a team's run of it end; every other run stays."""
    ts = _server()
    pinned = await _run(ts, TEAM, 1, pinned=True, user='user-b')
    behind = await _run(ts, ME, 1)
    team_run = await _run(ts, TEAM2, 1, user='user-c', instructions='t')
    newer = await _run(ts, TEAM, 2, user='user-d')
    other_pipe = await _run(ts, OTHER, 1, user='user-e')
    sent = await _sent(ts)
    removed = _removals(ts)

    assert await ts.release_version_holds('org-1', NAME, 1) == 3

    for gone in (pinned, behind, team_run):
        assert gone.key not in ts._task_control
    for kept in (newer, other_pipe, sent):
        assert ts._task_control[kept.key] is kept
        assert ts._revoked_after(kept, kept.registered_at) is None
    # Each ended with the reason its openers are told
    assert sorted(removed) == sorted((c.key, VERSION_DELETED_REASON) for c in (pinned, behind, team_run))


async def test_a_delete_of_another_orgs_pipeline_of_the_same_name_ends_nothing_here(catalog, engines):
    """The version is the org's: org 2's ``acme.docBrain`` v1 is another pipeline."""
    ts = _server()
    ours = await _run(ts, TEAM, 1)
    assert await ts.release_version_holds('org-2', NAME, 1) == 0
    assert ts._task_control[ours.key] is ours
    assert ts._revoked_after(ours, ours.registered_at - 1) is None


async def test_a_second_delete_message_releases_nothing_more_and_raises_nothing(catalog, engines):
    """A delete is final: a release run again (a repeated or late message) finds nothing left to end."""
    ts = _server()
    run = await _run(ts, TEAM, 1)
    assert await ts.release_version_holds('org-1', NAME, 1) == 1
    assert await ts.release_version_holds('org-1', NAME, 1) == 0
    assert run.key not in ts._task_control


# =============================================================================
# A RUN THE PASS DID NOT REACH, OR ONE THAT REGISTERED WHILE IT RAN
# =============================================================================


async def test_a_run_of_the_version_whose_start_read_it_before_the_delete_is_refused_at_registration(catalog, engines):
    """Its start read the version before the delete and registers after it: refused there, saying why; nothing runs."""
    ts = _server()
    await ts.release_version_holds('org-1', NAME, 1)
    stamp = ts._version_deleted[('org-1', NAME, 1)]

    with pytest.raises(TaskError) as refused:
        await _run(ts, TEAM, 1, deployment_epoch=stamp - 1)
    assert (refused.value.code, refused.value.reason) == (TaskError.ENGINE_UNAVAILABLE, VERSION_DELETED_REASON)
    assert str(refused.value).startswith("The version of 'acme.docBrain")
    assert str(refused.value).endswith('the run started from was deleted while it started')
    assert not list(ts._task_control.values())

    # Another version read at the same moment registers: the delete was of version 1 alone
    other = await _run(ts, TEAM, 2, deployment_epoch=stamp - 1)
    assert other.live and ts._revoked_after(other, stamp - 1) is None


async def test_a_run_the_delete_is_ending_is_never_moved_to_another_version(catalog, engines):
    """
    Marked stopping before the removal's first await: a repoint of the run to the published version, waiting meanwhile,
    is refused (``_refuse_stopping``), so the removal never ends a run that moved on to a version still published.
    """
    ts = _server()
    run = await _run(ts, TEAM, 1)
    seen: List[Any] = []
    announce = ts._announce_ended

    async def announce_then_try_a_repoint(control, reason):
        try:
            ts._refuse_stopping(control)
        except TaskError as refused:
            seen.append(refused.code)
        return await announce(control, reason)

    ts._announce_ended = announce_then_try_a_repoint
    assert await ts.release_version_holds('org-1', NAME, 1) == 1
    assert seen == [TaskError.STOPPED]
    assert run.key not in ts._task_control and run.stopping == 0


async def test_a_run_the_release_could_not_end_is_refused_on_its_next_request(catalog, engines):
    """One removal fails: the others still go, the release says so, and the one left is refused on its next request."""
    ts = _server()
    stuck = await _run(ts, TEAM, 1)
    other = await _run(ts, TEAM2, 1, user='user-b')
    real = ts.remove_task

    async def failing(key, **kwargs):
        if key == stuck.key:
            raise RuntimeError('the engine did not answer')
        return await real(key, **kwargs)

    ts.remove_task = failing
    with pytest.raises(RuntimeError, match='1 hold\\(s\\) of acme.docBrain v1 could not be released'):
        await ts.release_version_holds('org-1', NAME, 1)
    assert other.key not in ts._task_control

    # Registered before the stamp: its next request is refused with the reason, and it goes
    stuck.registered_at = ts._version_deleted[('org-1', NAME, 1)] - 1
    with pytest.raises(TaskError) as refused:
        ts._check_engine_available(stuck)
    assert (refused.value.code, refused.value.reason) == (TaskError.ENGINE_UNAVAILABLE, VERSION_DELETED_REASON)
    assert stuck.key not in ts._task_control


# =============================================================================
# EVERY PROCESS
# =============================================================================


async def test_a_delete_on_one_process_ends_the_other_processes_runs_of_the_version(catalog, engines):
    """The delete is handled by process A; process B's runs of the version go too, and only those."""
    a, b = await _process(), await _process()
    on_a = await _run(a, TEAM, 1)
    on_b = await _run(b, ME, 1)
    kept = await _run(b, TEAM2, 2)

    await deploy_events.release_version_holds(a, 'org-1', NAME, 1)

    # A released before the call returned; B on its own time, and B stamped it too
    assert on_a.key not in a._task_control
    await _settle(a, b)
    assert on_b.key not in b._task_control
    assert b._task_control[kept.key] is kept
    assert ('org-1', NAME, 1) in b._version_deleted


async def test_the_processs_own_message_does_not_release_twice(catalog, engines):
    """A skips its own message: its release ran once, before the message went out."""
    a = await _process()
    calls: List[Any] = []
    real = a.release_version_holds

    async def counted(*args):
        calls.append(args)
        return await real(*args)

    a.release_version_holds = counted
    await deploy_events.release_version_holds(a, 'org-1', NAME, 1)
    await _settle(a)
    assert calls == [('org-1', NAME, 1)]


@pytest.mark.parametrize('version', ['1x', '-1', ' 1', '\u00b2'])
async def test_a_message_whose_version_is_no_number_releases_nothing(catalog, engines, bus, version):
    """The bus checks the fields are strings; the version must also be a number, or the message is dropped."""
    b = await _process()
    run = await _run(b, TEAM, 1)
    bus.publish(
        TOPIC_HOLDS_RELEASE_VERSION, {'org_id': 'org-1', 'project_id': NAME, 'version': version}, sender='another'
    )
    await _settle(b)
    assert b._task_control[run.key] is run
    assert not b._version_deleted
    # Dropped where it is read, before anything turns it into a number
    b._apply_bus_release(TOPIC_HOLDS_RELEASE_VERSION, {'org_id': 'org-1', 'project_id': NAME, 'version': version})
    await _settle(b)
    assert b._task_control[run.key] is run


async def test_a_release_with_no_task_server_is_still_published(bus):
    """A process with no task server (a CLI) still tells the others."""
    heard: List[Any] = []
    bus.subscribe(TOPIC_HOLDS_RELEASE_VERSION, lambda message: heard.append(dict(message.payload)))
    await deploy_events.release_version_holds(None, 'org-1', NAME, 4)
    assert heard == [{'org_id': 'org-1', 'project_id': NAME, 'version': '4'}]


# =============================================================================
# AFTER A BUS GAP
# =============================================================================


async def test_after_a_gap_the_held_versions_are_read_again_and_those_deleted_meanwhile_released(
    catalog, engines, versions
):
    """B missed the delete of version 1: after the gap it reads the registry, which no longer lists it."""
    b = await _process()
    old = await _run(b, TEAM, 1)
    current = await _run(b, TEAM2, 2, user='user-b')
    other_pipe = await _run(b, OTHER, 1, user='user-c')
    versions[NAME] = [2, 3]

    b._on_bus_gap(TOPIC_HOLDS_RELEASE_VERSION)
    await _settle(b)

    assert old.key not in b._task_control
    assert b._task_control[current.key] is current
    assert b._task_control[other_pipe.key] is other_pipe
    assert ('org-1', NAME, 1) in b._version_deleted


async def test_after_a_gap_a_registry_that_cannot_be_read_keeps_the_runs_and_says_so(catalog, engines, monkeypatch):
    """An unreadable registry is no evidence of a delete: the runs stay, and the server log says why."""
    from ai.modules.task import task_server as task_server_module

    b = await _process()
    run = await _run(b, TEAM, 1)
    warned: List[str] = []
    monkeypatch.setattr(task_server_module, 'warning', warned.append)

    async def unreadable(org_id, project_id):
        raise ConnectionError('the registry is away')

    monkeypatch.setattr(ai.account.account, 'deployments_versions', unreadable, raising=False)
    b._on_bus_gap(TOPIC_HOLDS_RELEASE_VERSION)
    await _settle(b)

    assert b._task_control[run.key] is run
    assert any('the versions of acme.docBrain could not be read: ConnectionError' in line for line in warned)
