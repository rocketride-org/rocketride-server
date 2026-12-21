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

"""Unpublish, team deletion and org deletion release held runs in EVERY server process.

Each release runs in the process that handled it, then is published on the
server bus; every other process's task server hears it and releases the
runs it holds of the deployment, team or org. Two task servers on one
in-process bus stand for two processes of one server: each has its own
registry, its own engines and its own id on the bus, so each skips only its
own message.
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any, Callable, Dict, List, Optional
from unittest.mock import MagicMock

import pytest

import ai.account
from ai.account.server_bus import (
    TOPIC_DOORS_RETIRE_TARGET,
    TOPIC_HOLDS_RELEASE_DEPLOYMENT,
    TOPIC_HOLDS_RELEASE_ORG,
    TOPIC_HOLDS_RELEASE_TEAM,
    MemoryServerBus,
    install_server_bus,
)
from ai.modules.task import deploy_events, task_server
from ai.modules.task.task_control import DeploymentRef
from ai.modules.task.task_server import TaskServer
from ai.modules.task.types import TaskError

from . import test_task_engine_sharing as sharing
from .test_task_engine_sharing import _copy, _pipeline, _server, _start

# The runtime-model fixtures, shared with the engine-sharing tests
catalog = sharing.catalog
engines = sharing.engines

#: The deployment most tests unpublish, and one that stays published.
DEPLOYMENT = DeploymentRef(org_id='org-1', team_id='=team/team-1', project_id='docBrain')
OTHER_DEPLOYMENT = DeploymentRef(org_id='org-1', team_id='=team/team-1', project_id='other')

#: Long enough for the monotonic clock to move between a registration and a release (a tick is 15 ms on Windows).
TICK = 0.05


@pytest.fixture(autouse=True)
def bus():
    """A fresh in-process server bus for every test, so no subscription outlives its test."""
    fresh = MemoryServerBus()
    install_server_bus(fresh)
    yield fresh
    install_server_bus(None)


@pytest.fixture(autouse=True)
def states(monkeypatch) -> Dict[str, Any]:
    """
    The deployments' states as ``account.deployments_get`` reads them, by project id.

    A process that hears another's unpublish reads the deployment again before
    it releases; a project with no entry reads as gone (``None``), so a
    release goes through unless a test says the deployment serves.
    """
    table: Dict[str, Any] = {}

    async def deployments_get(org_id, team_id, project_id):
        return table.get(project_id)

    monkeypatch.setattr(ai.account.account, 'deployments_get', deployments_get, raising=False)
    return table


# =============================================================================
# HELPERS
# =============================================================================


async def _process() -> TaskServer:
    """One server process: a task server subscribed to the bus, as eaas.run subscribes it after init_account."""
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


async def _deployed(ts: TaskServer, deployment: DeploymentRef = DEPLOYMENT):
    """A team-rung run resolved through ``deployment``, as the trusted dispatch starts one."""
    return await _start(
        ts,
        _pipeline(project_id=deployment.project_id),
        user='',
        run_kind='deploy',
        owner_kind='team',
        deployment=deployment,
    )


def _counting(ts: TaskServer, name: str) -> List[Any]:
    """Count the calls of one of ``ts``'s release methods, which still runs; returns the list of arguments."""
    calls: List[Any] = []
    real: Callable = getattr(ts, name)

    async def counted(*args):
        calls.append(args)
        return await real(*args)

    setattr(ts, name, counted)
    return calls


# =============================================================================
# ONE RELEASE, EVERY PROCESS
# =============================================================================


async def test_an_unpublish_on_one_process_releases_the_other_processes_runs_of_the_deployment(catalog, engines):
    """The disable is handled by process A; process B's runs of the deployment go too, and only those."""
    a, b = await _process(), await _process()
    on_a = await _deployed(a)
    on_b = await _deployed(b)
    kept = await _deployed(b, OTHER_DEPLOYMENT)

    await deploy_events.release_deployment_holds(a, 'org-1', '=team/team-1', 'docBrain', 'disabled')

    # A released before the call returned; B on its own time
    assert on_a.key not in a._task_control
    await _settle(a, b)
    assert on_b.key not in b._task_control
    assert b._task_control[kept.key] is kept
    # B stamped the revocation too: a run of it B registers late is refused there as well
    assert DEPLOYMENT in b._deployment_revoked


async def test_an_action_that_releases_nothing_publishes_nothing(catalog, engines):
    """Enabling a deployment is not a release: no process is told anything, though the same process hears a disable."""
    a, b = await _process(), await _process()
    on_b = await _deployed(b)
    heard = _counting(b, 'release_deployment_holds')

    await deploy_events.release_deployment_holds(a, 'org-1', '=team/team-1', 'docBrain', 'enabled')
    await _settle(a, b)

    assert heard == []
    assert b._task_control[on_b.key] is on_b

    # B was listening all along: the disable that follows reaches it
    await deploy_events.release_deployment_holds(a, 'org-1', '=team/team-1', 'docBrain', 'disabled')
    await _settle(a, b)
    assert heard == [(DEPLOYMENT,)]
    assert on_b.key not in b._task_control


async def test_a_late_disable_never_releases_a_deployment_enabled_again(catalog, engines, bus, states):
    """A disables, then enables again; B runs it since, then hears the disable: B reads it serving and keeps its run."""
    b = await _process()
    states['docBrain'] = {'state': 'enabled'}
    run = await _deployed(b)
    payload = {'org_id': 'org-1', 'team_id': '=team/team-1', 'project_id': 'docBrain'}

    bus.publish(TOPIC_HOLDS_RELEASE_DEPLOYMENT, payload, sender='another-process')
    await _settle(b)

    assert b._task_control[run.key] is run
    assert DEPLOYMENT not in b._deployment_revoked

    # Disabled for real now: the same message releases it
    states['docBrain'] = {'state': 'disabled'}
    bus.publish(TOPIC_HOLDS_RELEASE_DEPLOYMENT, payload, sender='another-process')
    await _settle(b)
    assert run.key not in b._task_control


async def test_a_team_deletion_on_one_process_releases_the_other_processes_runs_of_the_team_of_every_rung(
    catalog, engines
):
    """A member's @spec run billed to the team and the team's own deployment run go; another team's run stays."""
    a, b = await _process(), await _process()
    spec_run = await _start(b, _pipeline(), user='user-a', team='team-1')
    team_run = await _deployed(b)
    other_team = await _start(b, _copy(), user='user-b', team='team-2')

    await deploy_events.release_team_holds(a, 'org-1', 'team-1')
    await _settle(a, b)

    assert spec_run.key not in b._task_control
    assert team_run.key not in b._task_control
    assert b._task_control[other_team.key] is other_team
    assert (task_server.SCOPE_TEAM, 'org-1', 'team-1') in b._scope_revoked


async def test_a_team_id_two_orgs_share_is_deleted_only_in_its_own_org(catalog, engines):
    """Org 1 deletes team-1: org 2's team-1 runs stay, on both processes, and are never refused for it."""
    a, b = await _process(), await _process()
    theirs_on_a = await _start(a, _pipeline(), user='user-b', team='team-1', org='org-2')
    ours_on_b = await _start(b, _pipeline(), user='user-a', team='team-1', org='org-1')
    theirs_on_b = await _start(b, _copy(), user='user-b', team='team-1', org='org-2')
    # A run through org 2's deployment to its own team-1
    theirs_deployed = await _start(
        b,
        _pipeline(project_id='theirs'),
        user='',
        org='org-2',
        run_kind='deploy',
        owner_kind='team',
        deployment=DeploymentRef(org_id='org-2', team_id='=team/team-1', project_id='theirs'),
    )
    await asyncio.sleep(TICK)  # the deletion comes later than the registrations

    await deploy_events.release_team_holds(a, 'org-1', 'team-1')
    await _settle(a, b)

    # Org 1's team-1 run went on the other process (the subscriber released it)
    assert ours_on_b.key not in b._task_control
    # Org 2's stayed everywhere, and the stamp never refuses them
    for ts, run in ((a, theirs_on_a), (b, theirs_on_b), (b, theirs_deployed)):
        assert ts._task_control[run.key] is run
        assert ts._revoked_after(run, run.registered_at) is None
        assert ts._check_engine_available(run) is run


async def test_an_org_deletion_on_one_process_releases_the_other_processes_runs_of_the_org(catalog, engines):
    """Every run the org pays for goes, on every process; another org's run stays."""
    a, b = await _process(), await _process()
    on_a = await _start(a, _pipeline(), user='user-a', org='org-1')
    on_b = await _start(b, _pipeline(), user='user-a', org='org-1')
    deployed_b = await _deployed(b)
    other_org = await _start(b, _copy(), user='user-b', team='team-2', org='org-2')

    await deploy_events.release_org_holds(a, 'org-1')

    assert on_a.key not in a._task_control
    await _settle(a, b)
    assert on_b.key not in b._task_control
    assert deployed_b.key not in b._task_control
    assert b._task_control[other_org.key] is other_org


@pytest.mark.parametrize(
    ('method', 'release'),
    [
        pytest.param(
            'release_deployment_holds',
            lambda ts: deploy_events.release_deployment_holds(ts, 'org-1', '=team/team-1', 'docBrain', 'removed'),
            id='deployment',
        ),
        pytest.param(
            'release_team_holds', lambda ts: deploy_events.release_team_holds(ts, 'org-1', 'team-1'), id='team'
        ),
        pytest.param('release_org_holds', lambda ts: deploy_events.release_org_holds(ts, 'org-1'), id='org'),
    ],
)
async def test_the_publishers_own_message_does_not_release_twice(catalog, engines, method, release):
    """The publisher hears its own message on the bus and skips it by its sender; the other process releases once."""
    a, b = await _process(), await _process()
    await _deployed(a)
    await _deployed(b)
    on_a = _counting(a, method)
    on_b = _counting(b, method)

    await release(a)
    await _settle(a, b)

    assert len(on_a) == 1 and len(on_b) == 1
    assert a._release_tasks == set()


async def test_a_server_subscribed_twice_hears_each_message_once_and_none_once_unsubscribed(catalog, engines, bus):
    """A second subscribe replaces the first; the shutdown's unsubscribe ends them."""
    b = await _process()
    b.subscribe_server_bus()
    heard = _counting(b, 'release_org_holds')

    bus.publish(TOPIC_HOLDS_RELEASE_ORG, {'org_id': 'org-1'}, sender='another-process')
    await _settle(b)
    assert heard == [('org-1',)]

    b.unsubscribe_server_bus()
    bus.publish(TOPIC_HOLDS_RELEASE_ORG, {'org_id': 'org-1'}, sender='another-process')
    await _settle(b)
    assert heard == [('org-1',)]


# =============================================================================
# THE KILL SWITCH OF A DELETION
# =============================================================================


async def test_a_run_of_a_deleted_team_that_started_before_the_release_is_never_registered(catalog, engines):
    """Its start began before the team's release landed: refused like a run of a revoked deployment."""
    ts = _server()
    state_epoch = time.monotonic()
    await asyncio.sleep(TICK)  # the start is under way
    await ts.release_team_holds('org-1', 'team-1')  # the deletion lands meanwhile

    with pytest.raises(TaskError) as err:
        await ts.start_task(
            {'command': 'execute', 'arguments': {'pipeline': _pipeline()}},
            MagicMock(),
            client_id='user-a',
            user_id='user-a',
            team_id='team-1',
            org_id='org-1',
            developer_id='acme',
            deployment_epoch=state_epoch,
        )
    assert (err.value.code, err.value.reason) == (TaskError.ENGINE_UNAVAILABLE, task_server.CONST_DELETED_REASON)
    assert ts._task_control == {}

    # Another team's run is untouched by the stamp
    await asyncio.sleep(TICK)
    other = await _start(ts, _pipeline(), user='user-b', team='team-2')
    assert other.key in ts._task_control


async def test_a_hold_the_org_release_could_not_drop_is_refused_on_its_next_request(catalog, engines, monkeypatch):
    """One failed remove never leaves a deleted org's run serving: the pass reports it, and the resolver refuses it."""
    ts = _server()
    first = await _start(ts, _pipeline(), user='user-a', org='org-1')
    second = await _start(ts, _copy(), user='user-a', org='org-1')
    await asyncio.sleep(TICK)  # the deletion comes later than the registrations

    real_remove = ts.remove_task

    async def flaky_remove(key, **kwargs):
        if key == first.key:
            raise RuntimeError('store hiccup')
        await real_remove(key, **kwargs)

    monkeypatch.setattr(ts, 'remove_task', flaky_remove)
    with pytest.raises(RuntimeError, match='1 hold'):
        await ts.release_org_holds('org-1')

    assert second.key not in ts._task_control
    with pytest.raises(TaskError) as err:
        ts._check_engine_available(first)
    assert (err.value.code, err.value.reason) == (TaskError.ENGINE_UNAVAILABLE, task_server.CONST_DELETED_REASON)
    assert first.key not in ts._task_control
    await _settle(ts)


# =============================================================================
# FAILURES AND BAD MESSAGES
# =============================================================================


class _DownBus(MemoryServerBus):
    """A networked bus whose transport fails its first ``failures`` sends (every one by default), then delivers."""

    def __init__(self, failures: int = 1_000) -> None:
        super().__init__()
        self.failures = failures
        self.sends = 0

    def publish(self, topic, payload, *, sender):
        self.sends += 1
        if self.sends <= self.failures:
            raise ConnectionError('redis://secret-host:6379 refused the connection')
        super().publish(topic, payload, sender=sender)


@pytest.fixture
def no_backoff(monkeypatch):
    """The publish retries without waiting between sends."""
    monkeypatch.setattr(deploy_events, 'CONST_RELEASE_PUBLISH_BACKOFF', 0)


@pytest.mark.parametrize(
    'release',
    [
        pytest.param(
            lambda ts: deploy_events.release_deployment_holds(ts, 'org-1', '=team/team-1', 'docBrain', 'removed'),
            id='deployment',
        ),
        pytest.param(lambda ts: deploy_events.release_team_holds(ts, 'org-1', 'team-1'), id='team'),
        pytest.param(lambda ts: deploy_events.release_org_holds(ts, 'org-1'), id='org'),
    ],
)
async def test_a_publish_failure_leaves_the_local_release_done_and_the_command_unbroken(
    catalog, engines, monkeypatch, no_backoff, release
):
    """The bus stays down: every send is tried, the call returns, this process's run is gone, and one error names the type only."""
    down = _DownBus()
    install_server_bus(down)
    logged: List[str] = []
    monkeypatch.setattr(deploy_events, 'error', logged.append)
    ts = _server()
    run = await _deployed(ts)

    assert await release(ts) is None

    assert run.key not in ts._task_control
    assert down.sends == deploy_events.CONST_RELEASE_PUBLISH_ATTEMPTS
    assert len(logged) == 1
    assert 'ConnectionError' in logged[0] and 'secret-host' not in logged[0]
    # What is true of the other processes, never "until they idle out"
    assert 'its own ttl' in logged[0] and 'ttl-0' in logged[0]


async def test_a_publish_that_fails_then_goes_through_reaches_the_other_process(
    catalog, engines, monkeypatch, no_backoff
):
    """Two failed sends, then the bus is back: the third send releases the other process's run, and nothing is logged."""
    down = _DownBus(failures=2)
    install_server_bus(down)
    logged: List[str] = []
    monkeypatch.setattr(deploy_events, 'error', logged.append)
    a, b = await _process(), await _process()
    on_b = await _start(b, _pipeline(), user='user-a', org='org-1')

    await deploy_events.release_org_holds(a, 'org-1')
    await _settle(a, b)

    assert down.sends == 3
    assert on_b.key not in b._task_control
    assert logged == []


async def test_a_release_the_bus_refuses_is_sent_once_and_logged(monkeypatch, no_backoff):
    """An id over the bus's bound: another send would be refused the same way, so none is made."""
    down = _DownBus(failures=0)
    install_server_bus(down)
    logged: List[str] = []
    monkeypatch.setattr(deploy_events, 'error', logged.append)

    await deploy_events.release_org_holds(None, 'o' * 1_000)

    assert down.sends == 1
    assert len(logged) == 1 and 'ServerBusError' in logged[0]


async def test_a_release_with_no_task_server_is_still_published(bus):
    """A process with no task server (a CLI) holds nothing; the other processes are told all the same."""
    heard: List[Dict[str, str]] = []
    bus.subscribe(TOPIC_HOLDS_RELEASE_TEAM, lambda message: heard.append(dict(message.payload)))

    await deploy_events.release_team_holds(None, 'org-1', 'team-1')

    assert heard == [{'org_id': 'org-1', 'team_id': 'team-1'}]


@pytest.mark.parametrize(
    'envelope',
    [
        pytest.param(
            {
                'topic': TOPIC_HOLDS_RELEASE_TEAM,
                'sender': 'p',
                'payload': {'org_id': 'org-1', 'team_id': 'team-1', 'x': 'y'},
            },
            id='extra-field',
        ),
        pytest.param({'topic': TOPIC_HOLDS_RELEASE_TEAM, 'sender': 'p', 'payload': {'team_id': 'team-1'}}, id='no-org'),
        pytest.param({'topic': TOPIC_HOLDS_RELEASE_ORG, 'sender': 'p', 'payload': {'org_id': ''}}, id='empty-org'),
        pytest.param(
            {
                'topic': TOPIC_HOLDS_RELEASE_DEPLOYMENT,
                'sender': 'p',
                'payload': {'org_id': 'org-1', 'team_id': ['=team/team-1'], 'project_id': 'docBrain'},
            },
            id='deployment-team-a-list',
        ),
        pytest.param(
            {'topic': 'holds.release_user', 'sender': 'p', 'payload': {'org_id': 'org-1'}}, id='unknown-topic'
        ),
    ],
)
async def test_a_bad_release_message_is_dropped_and_releases_nothing(catalog, engines, bus, envelope):
    """What a networked backend receives is data: a message of the wrong shape never reaches the task server."""
    b = await _process()
    team_run = await _start(b, _pipeline(), user='user-a', team='team-1', org='org-1')
    deployed = await _deployed(b)

    assert bus._subscribers.deliver_encoded(json.dumps(envelope)) == 0
    await _settle(b)

    assert b._task_control[team_run.key] is team_run
    assert b._task_control[deployed.key] is deployed
    assert b._release_tasks == set()

    # The same server takes a well-formed message on the wire: the drop was the shape's, not a deaf subscriber's
    good = {'topic': TOPIC_HOLDS_RELEASE_TEAM, 'sender': 'p', 'payload': {'org_id': 'org-1', 'team_id': 'team-1'}}
    assert bus._subscribers.deliver_encoded(json.dumps(good)) == 1
    await _settle(b)
    assert team_run.key not in b._task_control


class _FailsOn(MemoryServerBus):
    """A bus whose subscribe to one topic (every topic, for None) fails, its text naming the transport."""

    def __init__(self, topic=None) -> None:
        super().__init__()
        self.topic = topic

    def subscribe(self, topic, handler, *, on_gap=None):
        if self.topic is None or topic == self.topic:
            raise ConnectionError('redis://secret-host:6379 refused the connection')
        return super().subscribe(topic, handler, on_gap=on_gap)


@pytest.mark.parametrize(
    'failing', [None, TOPIC_HOLDS_RELEASE_TEAM, TOPIC_HOLDS_RELEASE_ORG, TOPIC_DOORS_RETIRE_TARGET]
)
async def test_a_bus_that_cannot_subscribe_is_an_error_and_not_a_stopped_boot(catalog, engines, monkeypatch, failing):
    """All four subscriptions or none: one that fails ends those taken before it, and the error says so truly."""
    failing_bus = _FailsOn(failing)
    install_server_bus(failing_bus)
    logged: List[str] = []
    monkeypatch.setattr(task_server, 'error', logged.append)
    ts = _server()
    run = await _deployed(ts)

    ts.subscribe_server_bus()

    assert ts._bus_unsubscribes == ()
    assert len(logged) == 1 and 'ConnectionError' in logged[0] and 'secret-host' not in logged[0]
    assert 'not subscribed' in logged[0] and 'its own ttl' in logged[0]
    # Nothing is left subscribed: a deployment's release from another process reaches nothing here
    assert failing_bus._subscribers._entries == {}
    failing_bus.publish(
        TOPIC_HOLDS_RELEASE_DEPLOYMENT,
        {'org_id': 'org-1', 'team_id': '=team/team-1', 'project_id': 'docBrain'},
        sender='another-process',
    )
    await _settle(ts)
    assert ts._task_control[run.key] is run


# =============================================================================
# THE GAP
# =============================================================================


async def test_after_a_gap_the_held_deployments_are_read_again_and_those_revoked_meanwhile_released(
    catalog, engines, bus, monkeypatch
):
    """Disabled or gone: released; enabled: kept; unreadable: kept, and said. No team or org is named gone: kept."""
    gone = DeploymentRef(org_id='org-1', team_id='=team/team-1', project_id='gone')
    disabled = DeploymentRef(org_id='org-1', team_id='=team/team-1', project_id='disabled')
    live = DeploymentRef(org_id='org-1', team_id='=team/team-1', project_id='live')
    unreadable = DeploymentRef(org_id='org-1', team_id='=team/team-1', project_id='unreadable')
    states = {'gone': None, 'disabled': {'state': 'disabled'}, 'live': {'state': 'enabled'}}

    async def deployments_get(org_id, team_id, project_id):
        if project_id == 'unreadable':
            raise ConnectionError('the database is away')
        return states[project_id]

    # Over the states fixture's reader: this one can also fail
    monkeypatch.setattr(ai.account.account, 'deployments_get', deployments_get, raising=False)
    warned: List[str] = []
    monkeypatch.setattr(task_server, 'warning', warned.append)
    b = await _process()
    runs = {deployment.project_id: await _deployed(b, deployment) for deployment in (gone, disabled, live, unreadable)}

    # What a networked backend calls once it listens again
    bus._subscribers.gap()
    await _settle(b)

    assert runs['gone'].key not in b._task_control
    assert runs['disabled'].key not in b._task_control
    assert b._task_control[runs['live'].key] is runs['live']
    assert b._task_control[runs['unreadable'].key] is runs['unreadable']
    assert any('unreadable' in line and 'ConnectionError' in line for line in warned)
    # The team-and-org re-check ran with the account's default (nothing deleted): nothing more released, nothing said
    assert not any('teams and orgs' in line for line in warned)


def _scopes_gone(monkeypatch, gone=(), error: Optional[Exception] = None) -> List[List[Any]]:
    """
    ``account.scopes_gone`` answering ``gone`` (or raising ``error``); returns the list of what each call asked.
    """
    asked: List[List[Any]] = []

    async def scopes_gone(scopes):
        asked.append(sorted(scopes))
        if error is not None:
            raise error
        return set(gone)

    monkeypatch.setattr(ai.account.account, 'scopes_gone', scopes_gone, raising=False)
    return asked


async def _gap(bus, *servers: TaskServer) -> None:
    """What a networked backend calls once it listens again, and the re-checks it starts, run to their end."""
    bus._subscribers.gap()
    for _ in range(3):
        await _settle(*servers)


async def test_after_a_gap_a_team_deleted_meanwhile_releases_that_teams_runs_only(catalog, engines, bus, monkeypatch):
    """Failing first: a team deleted on another process while the bus was away kept its runs here for good."""
    asked = _scopes_gone(monkeypatch, gone={('org-1', 'team-1')})
    b = await _process()
    team_1 = await _start(b, _pipeline(), user='user-a', team='team-1', org='org-1')
    team_2 = await _start(b, _copy(), user='user-b', team='team-2', org='org-1')
    other_org = await _start(b, _pipeline(project_id='other'), user='user-c', team='team-1', org='org-2')

    await _gap(bus, b)

    assert team_1.key not in b._task_control
    assert b._task_control[team_2.key] is team_2
    assert b._task_control[other_org.key] is other_org
    # Asked once (the team and the org topics report one gap), about every team and org held, '' naming an org
    assert len(asked) == 1
    assert {('org-1', 'team-1'), ('org-1', 'team-2'), ('org-1', ''), ('org-2', 'team-1'), ('org-2', '')} <= set(
        asked[0]
    )
    assert (task_server.SCOPE_TEAM, 'org-1', 'team-1') in b._scope_revoked


async def test_a_gap_during_a_re_check_gets_a_pass_of_its_own_with_a_fresh_read(catalog, engines, bus, monkeypatch):
    # Failing first: a second gap while the first re-check ran was dropped, and the first pass's answer (read before
    # the second gap's lost messages) kept team-2's runs here, deleted during the second gap
    calls: List[List[Any]] = []

    async def scopes_gone(scopes):
        calls.append(sorted(scopes))
        if len(calls) == 1:
            # Another gap, while this pass runs
            bus._subscribers.gap()
            await asyncio.sleep(0)
            return {('org-1', 'team-1')}
        return {('org-1', 'team-2')}

    monkeypatch.setattr(ai.account.account, 'scopes_gone', scopes_gone, raising=False)
    b = await _process()
    team_1 = await _start(b, _pipeline(), user='user-a', team='team-1', org='org-1')
    team_2 = await _start(b, _copy(), user='user-b', team='team-2', org='org-1')

    await _gap(bus, b)

    assert team_1.key not in b._task_control and team_2.key not in b._task_control
    # Two passes, two reads: the first gap's team and org topics folded into one, the second gap its own
    assert len(calls) == 2
    assert not b._scope_recheck_running


async def test_after_a_gap_an_org_deleted_meanwhile_releases_every_run_of_it(catalog, engines, bus, monkeypatch):
    """The org's team runs and its deployment's run go; another org's run stays."""
    _scopes_gone(monkeypatch, gone={('org-1', '')})
    b = await _process()
    spec_run = await _start(b, _pipeline(), user='user-a', team='team-1', org='org-1')
    deployed = await _deployed(b)
    other_org = await _start(b, _copy(), user='user-b', team='team-2', org='org-2')

    await _gap(bus, b)

    assert spec_run.key not in b._task_control
    assert deployed.key not in b._task_control
    assert b._task_control[other_org.key] is other_org
    assert (task_server.SCOPE_ORG, 'org-1', '') in b._scope_revoked


async def test_after_a_gap_the_default_account_releases_no_team_or_org(catalog, engines, bus):
    """The account's own default (this edition deletes neither): every run stays."""
    b = await _process()
    run = await _start(b, _pipeline(), user='user-a', team='team-1', org='org-1')

    assert await ai.account.account.scopes_gone([('org-1', 'team-1'), ('org-1', '')]) == set()
    await _gap(bus, b)

    assert b._task_control[run.key] is run


async def test_after_a_gap_a_read_that_fails_releases_nothing_and_says_so(catalog, engines, bus, monkeypatch):
    """The account cannot answer: every hold is kept, and the log names the failure by its type."""
    _scopes_gone(monkeypatch, error=ConnectionError('the database is away'))
    warned: List[str] = []
    monkeypatch.setattr(task_server, 'warning', warned.append)
    b = await _process()
    run = await _start(b, _pipeline(), user='user-a', team='team-1', org='org-1')

    await _gap(bus, b)

    assert b._task_control[run.key] is run
    assert any('teams and orgs could not be re-checked' in line and 'ConnectionError' in line for line in warned)
    assert not any('the database is away' in line for line in warned)


async def test_after_a_gap_an_answer_naming_a_scope_not_asked_about_releases_nothing_more(
    catalog, engines, bus, monkeypatch
):
    """Only a pair this process asked about is released: an org it holds no run of, named gone, changes nothing."""
    _scopes_gone(monkeypatch, gone={('org-9', ''), ('org-9', 'team-1')})
    b = await _process()
    run = await _start(b, _pipeline(), user='user-a', team='team-1', org='org-1')

    await _gap(bus, b)

    assert b._task_control[run.key] is run
    assert not b._scope_revoked


# =============================================================================
# A PUBLISHER WHO LEFT
# =============================================================================


def _members(monkeypatch, members: set) -> set:
    """``account.is_org_member`` answering from ``members``, ``(org, user)`` pairs the test may change."""

    async def is_org_member(org_id, user_id):
        return (org_id, user_id) in members

    monkeypatch.setattr(ai.account.account, 'is_org_member', is_org_member, raising=False)
    return members


async def _personal(ts: TaskServer, user: str, project: str = 'docBrain', org: str = 'org-1'):
    """A personal publication's run with no person (a schedule's), as the trusted dispatch starts one."""
    request = {'command': 'execute', 'arguments': {'pipeline': _pipeline(project_id=project)}}
    result = await ts.start_task(
        request,
        MagicMock(),
        client_id=user,
        user_id=user,
        team_id='team-1',
        org_id=org,
        owner_kind='user',
        developer_id='acme',
        deployment=DeploymentRef(org_id=org, team_id=f'=user/{user}', project_id=f'acme.{project}'),
        rung='me',
        caller_id='',
        env_team='team-1',
    )
    return ts._task_control[result['token']]


async def test_after_a_gap_a_personal_run_whose_publisher_left_meanwhile_is_released(
    catalog, engines, bus, states, monkeypatch
):
    """A publisher who left while the bus was away: their runs with no person go; another publisher's stay, and so
    does a run the person who left sent themself (a person's run is not a publication's).
    """
    members = _members(monkeypatch, {('org-1', 'user-a'), ('org-1', 'user-b')})
    _scopes_gone(monkeypatch)
    # Both publications still serve: the deployments' own re-check after the gap keeps them
    states.update({'acme.docBrain': {'state': 'enabled'}, 'acme.leads': {'state': 'enabled'}})
    b = await _process()
    left = await _personal(b, 'user-a')
    stays = await _personal(b, 'user-b', 'leads')
    sent = await _start(b, _copy(), user='user-a')
    members.discard(('org-1', 'user-a'))

    await _gap(bus, b)

    assert left.key not in b._task_control
    assert b._task_control[stays.key] is stays
    assert b._task_control[sent.key] is sent


async def test_a_publisher_who_left_on_one_process_has_their_personal_runs_ended_on_every_process(
    catalog, engines, monkeypatch
):
    """The account tells the process that removed the member; every process ends the person's runs with no
    person once the account says they are no longer a member, each run of an organization they are still in kept.
    """
    members = _members(monkeypatch, {('org-1', 'user-a'), ('org-2', 'user-a'), ('org-1', 'user-b')})
    a, b = await _process(), await _process()
    on_a = await _personal(a, 'user-a')
    on_b = await _personal(b, 'user-a', 'leads')
    still_in = await _personal(b, 'user-a', 'other', org='org-2')
    another = await _personal(b, 'user-b')
    members.discard(('org-1', 'user-a'))

    await deploy_events.release_publisher_holds(a, 'user-a')

    assert on_a.key not in a._task_control
    await _settle(a, b)
    assert on_b.key not in b._task_control
    assert b._task_control[still_in.key] is still_in
    assert b._task_control[another.key] is another


async def test_a_publisher_who_leaves_while_their_run_starts_has_the_run_refused(catalog, engines, monkeypatch):
    """The start read the publisher as a member, then they left before the control was registered: the release's
    walk found no control, and the registration refuses the run.
    """
    members = _members(monkeypatch, {('org-1', 'user-a')})
    b = await _process()
    limit_of = b._concurrency_limit_of

    async def left_meanwhile(control):
        members.discard(('org-1', 'user-a'))
        assert await b.release_publisher_holds('user-a') == 0
        return await limit_of(control)

    b._concurrency_limit_of = left_meanwhile
    try:
        run = await _personal(b, 'user-a')
    except TaskError as refused:
        run = refused

    assert isinstance(run, TaskError) and getattr(run, 'reason', None) == 'publisher_left', run
    assert not b._task_control.values()


async def test_a_publisher_who_is_still_a_member_keeps_their_runs(catalog, engines, monkeypatch):
    """A message for someone still a member (a disable undone, a message heard late) ends nothing."""
    _members(monkeypatch, {('org-1', 'user-a')})
    b = await _process()
    run = await _personal(b, 'user-a')

    released = await b.release_publisher_holds('user-a')

    assert released == 0
    assert b._task_control[run.key] is run


async def test_a_publisher_whose_membership_cannot_be_read_has_their_personal_runs_ended(catalog, engines, monkeypatch):
    """The account cannot say whether the person is still a member: their runs with no person there end, a release
    errs toward ending; a run of another publisher stays.
    """
    _members(monkeypatch, {('org-1', 'user-a'), ('org-1', 'user-b')})
    b = await _process()
    run = await _personal(b, 'user-a')
    another = await _personal(b, 'user-b', 'leads')

    async def unreadable(org_id, user_id):
        raise ConnectionError('the account is down')

    monkeypatch.setattr(ai.account.account, 'is_org_member', unreadable, raising=False)
    released = await b.release_publisher_holds('user-a')

    assert released == 1
    assert run.key not in b._task_control
    assert b._task_control[another.key] is another
