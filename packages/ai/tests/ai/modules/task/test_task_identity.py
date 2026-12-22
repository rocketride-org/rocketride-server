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

"""Owner-scoped task identity: the index key matrix and whose control a call reaches.

A control is one per caller and pipe. Its index key is
``<rung>.<ownerId>.<callerId>.<address>`` on ``me``, ``team`` and ``org``
(``-`` for a run with no caller) and ``<rung>.<ownerId>.<address>`` on
``public``. A pipeline the caller sends runs on ``me`` under the caller, the
key their own call of their ``@me`` publication takes too; their scheduled
``@me`` run, which has no caller, sits under ``-`` beside it. These tests
pin the keys, the owner, and which control a name call, an attach and a
sent pipeline of the publisher reach.

Resolution itself (team scope, owner-match access) is
``TaskServer.resolve_target``'s and is pinned by the security matrix.
"""

from __future__ import annotations

from types import SimpleNamespace

import itertools

import pytest

from ai.modules.task.address import build_address
from ai.modules.task.trace_owner import TraceOwners
from ai.modules.task.task_control import RESOLVE_ATTACH, DeploymentRef, TaskControl, unattended_attribution
from ai.modules.task.task_server import ControlRegistry, EngineRegistry, TaskServer
from ai.modules.task.task_server_facade import start_server_task_as_team
from ai.modules.task.commands.cmd_monitor import owner_key

from . import test_task_engine_sharing as sharing
from .test_task_engine_sharing import ADDRESS, _caller, _pipeline, _resolve, _start

catalog = sharing.catalog
deployments = sharing.deployments
engines = sharing.engines
serving = sharing.serving


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _control(*, team_owned=False, user_id='user-1', team_id='team-1', project_id='proj-1', source='src-1'):
    """Build a real TaskControl carrying the owner model: a user's sent run, or a team's publication run."""
    control = TaskControl()
    control.userId = user_id
    control.teamId = team_id
    control.caller_id = user_id
    control.project_id = project_id
    control.source = source
    control.developer_id = 'acme'
    control.address = build_address('acme', project_id, source)
    control.id = control.address
    if team_owned:
        control.owner_kind, control.rung = 'team', 'team'
        control.deployment = DeploymentRef('org-1', f'=team/{team_id}', f'acme.{project_id}')
    else:
        control.owner_kind, control.rung = 'user', 'me'
    control.key = control.index_key
    return control


def _account(*, user_id='user-1', team_id='team-1', permissions=('task.monitor', 'task.data', 'task.control')):
    """AccountInfo stub with a single team membership."""
    return SimpleNamespace(
        userId=user_id,
        organization={
            'id': 'org-1',
            'permissions': [],
            'teams': [{'id': team_id, 'permissions': list(permissions)}],
        },
    )


def _server(*controls) -> TaskServer:
    """A TaskServer shell holding only the task-control registry."""
    server = TaskServer.__new__(TaskServer)
    server._engines_stopping = set()
    server._task_control = ControlRegistry({c.key: c for c in controls})
    server._engines = EngineRegistry()
    server._engine_unavailable = {}
    server.trace_owners = TraceOwners()
    server._deployment_revoked = {}
    server._engine_ids = itertools.count(1)
    server._node_id = 1
    server._engine_restarts = {}
    server._restart_tasks = set()
    server._release_tasks = set()
    server._control_expiry = []
    server._engine_expiry = []
    server._expiry_gen = 0
    return server


# ---------------------------------------------------------------------------
# Registry key matrix — what may collide and what must not
# ---------------------------------------------------------------------------


def test_sent_keys_differ_across_users():
    """Two users' sent runs of the same pipeline never share a key."""
    assert _control(user_id='user-1').index_key != _control(user_id='user-2').index_key


def test_team_keys_differ_across_teams():
    """Two teams' publication runs of the same pipeline never share a key."""
    assert _control(team_owned=True, team_id='team-1').index_key != (
        _control(team_owned=True, team_id='team-2').index_key
    )


def test_same_owner_and_caller_collide_deterministically():
    """The SAME owner, caller and address regenerate the SAME key: one control per caller and pipe."""
    assert _control().index_key == _control().index_key


def test_a_sent_run_is_keyed_on_me_under_its_caller():
    """A sent run's key names the caller after the owner, as the caller's own call of their @me publication does."""
    assert _control().index_key == 'me.user-1.user-1.acme.proj-1.src-1'


# ---------------------------------------------------------------------------
# TaskControl.owner_id — the single owner derivation
# ---------------------------------------------------------------------------


def test_owner_id_is_the_user_of_a_user_owned_run_and_the_team_of_a_team_owned_one():
    """Monitor keys and lookups scope by this owner, never by attribution."""
    assert _control().owner_id == 'user-1'
    assert _control(team_owned=True).owner_id == 'team-1'


def test_a_user_owned_publication_run_is_its_users():
    """owner_kind is the authority: a user-owned publication run (@me) resolves to its USER even though it
    has a deployment: the billing teamId never becomes the visibility owner of a personal run.
    """
    me_run = _control(team_owned=True)
    me_run.owner_kind = 'user'
    assert me_run.owner_id == 'user-1'


def test_an_unstamped_owner_kind_is_a_user():
    """A control whose start stamped no owner kind is a user's, whatever it serves."""
    control = TaskControl(userId='user-1', teamId='team-1')
    control.deployment = DeploymentRef('org-1', '=team/team-1', 'acme.proj-1')
    assert control.owner_type == 'user' and control.owner_id == 'user-1'


def test_owner_key_grammar():
    """The monitor key is p.{runKind}.{owner}.{project}.{source} — the runKind
    segment separates a user's sent run from that SAME user's @me publication run
    of the same pipeline (both user-owned, so owner alone would alias them).
    """
    assert owner_key('dev', 'user-1', 'proj-1', 'src-1') == 'p.dev.user-1.proj-1.src-1'
    assert owner_key('deploy', 'team-1', 'proj-1', 'src-1') == 'p.deploy.team-1.proj-1.src-1'
    # The @me case: same owner as dev, distinct key via the segment.
    assert owner_key('deploy', 'user-1', 'proj-1', 'src-1') == 'p.deploy.user-1.proj-1.src-1'
    assert owner_key('deploy', 'user-1', 'proj-1', 'src-1') != owner_key('dev', 'user-1', 'proj-1', 'src-1')


# ---------------------------------------------------------------------------
# The publisher's own control beside their scheduled @me run
# ---------------------------------------------------------------------------


async def _scheduled_me_run(ts, deployments):
    """Publish ``ADDRESS`` to user-a's @me and fire it the way the scheduler does: a run with no caller."""
    deployments.deploy('=user/user-a', billing='team-1')
    pipeline = await deployments.deployments_artifact('org-1', 'acme.docBrain', 1)
    pipeline['source'] = 'webhook_1'
    key = await start_server_task_as_team(
        ts,
        pipeline,
        attribution=unattended_attribution('=user/user-a', org_id='org-1', billing_stamp='team-1'),
        deployment=DeploymentRef(org_id='org-1', team_id='=user/user-a', project_id='acme.docBrain'),
        trigger='schedule',
    )
    return ts.control_by_key(key)


@pytest.mark.asyncio
async def test_a_sent_pipeline_runs_on_me_under_its_caller(catalog, engines):
    """The caller's sent pipeline is their control on @me, keyed with them as owner and caller."""
    control = await _start(sharing._server(), _pipeline(), user='user-a')

    assert control.rung == 'me' and control.index_key == f'me.user-a.user-a.{ADDRESS}'


@pytest.mark.asyncio
async def test_the_scheduled_me_run_sits_under_no_caller(catalog, engines, deployments):
    """A schedule's @me run has no caller: its key names ``-``, never the publisher as a caller."""
    scheduled = await _scheduled_me_run(sharing._server(), deployments)

    assert scheduled.caller_id == '' and scheduled.index_key == f'me.user-a.-.{ADDRESS}'


@pytest.mark.asyncio
async def test_the_publishers_name_call_gets_a_control_of_their_own_beside_their_scheduled_run(
    catalog, engines, deployments
):
    """The publisher calling their @me pipe by name starts their own control; the scheduled run is untouched."""
    ts = sharing._server()
    scheduled = await _scheduled_me_run(ts, deployments)

    mine = await _resolve(ts, ADDRESS, _caller('user-a'), 'task.data')

    assert mine is not scheduled and mine.caller_id == 'user-a' and mine.rung == 'me'
    assert mine.index_key == f'me.user-a.user-a.{ADDRESS}'
    assert ts._task_control.get(scheduled.key) is scheduled and scheduled.live


@pytest.mark.asyncio
async def test_the_publisher_still_watches_their_scheduled_run_by_name(catalog, engines, deployments):
    """
    An attach by name (a monitor, a stop, a status) falls back to the scheduled run.

    It does so while the publisher has no control of their own there, and reaches their own once they have one.
    """
    ts = sharing._server()
    scheduled = await _scheduled_me_run(ts, deployments)

    watched = (await ts.resolve_target(_caller('user-a'), ADDRESS, 'task.monitor', mode=RESOLVE_ATTACH)).control
    assert watched is scheduled

    mine = await _resolve(ts, ADDRESS, _caller('user-a'), 'task.data')
    watched = (await ts.resolve_target(_caller('user-a'), ADDRESS, 'task.monitor', mode=RESOLVE_ATTACH)).control
    assert watched is mine


@pytest.mark.asyncio
async def test_a_pipeline_the_publisher_sends_finds_their_own_control_down_the_ladder(catalog, engines, deployments):
    """The publisher's scheduled @me run is not theirs to answer with: the walk goes on to their team control."""
    ts = sharing._server()
    await _scheduled_me_run(ts, deployments)
    deployments.deploy('=team/team-1', billing='team-1')
    team_control = await _resolve(ts, f'@Team-1/{ADDRESS}', _caller('user-a'), 'task.data')
    assert team_control.rung == 'team'

    result = await ts.start_task(
        {'command': 'execute', 'arguments': {'pipeline': _pipeline()}},
        None,
        client_id='user-a',
        user_id='user-a',
        team_id='team-1',
        org_id='org-1',
        developer_id='acme',
        owner_account=_caller('user-a'),
    )

    assert result['converged'] == 'none' and ts._task_control[result['token']] is team_control


@pytest.mark.asyncio
async def test_an_isolated_name_call_by_the_publisher_isolates_their_own_control(catalog, engines, deployments):
    """``--isolated`` by name reaches the publisher's own control, never their scheduled run."""
    ts = sharing._server()
    scheduled = await _scheduled_me_run(ts, deployments)

    resolution = await ts.resolve_target(
        _caller('user-a'), ADDRESS, 'task.data', launch={'args': ['--isolated'], 'threads': 2}
    )

    mine = resolution.control
    assert mine is not scheduled and mine.caller_id == 'user-a' and mine.isolated
    assert not scheduled.isolated
