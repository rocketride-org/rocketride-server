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

"""A run belongs to its owner: naming it never reuses or replaces another owner's run.

Develop's #2988 pinned this for caller-supplied task tokens. Tokens are gone
(a run is addressed by ``developerId.pipelineId.source`` and keyed
``runKind.ownerId.address``), so the same guarantees are pinned on the
address model:

- a caller cannot name a registry key (``token`` is refused on execute);
- another user's run of the same address is a different control: it is
  neither reused (``useExisting``) nor replaced once it finishes;
- a personal (@me) deploy and the same user's sent run of the same address
  are one control: a start of the publication beside the sent run is refused;
- the owner still reuses its own live run.
"""

from __future__ import annotations

import itertools
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from ai.modules.task.engine_key import engine_content
from ai.modules.task.task_engine import TaskEngine, component_facts
from ai.modules.task.task_control import DeploymentRef, TaskControl, config_hash, mint_control_id
from ai.modules.task.task_server import ControlRegistry, EngineRegistry, TaskServer
from ai.modules.task.trace_owner import TraceOwners
from ai.modules.task.types import EngineState, TaskError

ADDRESS = 'acme.proj-tk.src'

PIPELINE = {
    'schema': 2,
    'project_id': 'proj-tk',
    'source': 'src',
    'components': [{'id': 'src', 'provider': 'rocketride.webhook', 'config': {}}],
}


# =============================================================================
# Helpers
# =============================================================================


@pytest.fixture
def no_launch(monkeypatch):
    """The run is "up": the subprocess launch is not under test."""

    async def _start(self, *args, **kwargs):
        return None

    monkeypatch.setattr(TaskEngine, 'start_task', _start)


def _server():
    """A TaskServer with ``__init__`` bypassed and no real account service."""
    ts = TaskServer.__new__(TaskServer)
    ts._engines_stopping = set()
    ts._task_control = ControlRegistry()
    ts._engines = EngineRegistry()
    ts._engine_unavailable = {}
    ts.trace_owners = TraceOwners()
    ts._deployment_revoked = {}
    ts._engine_ids = itertools.count(1)
    ts._node_id = 1
    ts._engine_restarts = {}
    ts._restart_tasks = set()
    ts._release_tasks = set()
    ts._control_expiry = []
    ts._engine_expiry = []
    ts._expiry_gen = 0
    ts._connections = {}
    ts._connection_id = 0
    ts._unauthed_by_ip = {}
    ts._allocated_ports = []
    ts._reserved_ports = set()
    ts._store_instance = None
    ts._config = {}
    ts._launcher = None
    ts._server = MagicMock()
    ts.debug_message = MagicMock()
    ts._debug_task_started = lambda *args: None
    return ts


def _request(**arguments):
    return {'command': 'execute', 'arguments': {'pipeline': json.loads(json.dumps(PIPELINE)), **arguments}}


async def _start(ts, user_id='user-1', deployment=None, owner_kind='', **arguments):
    """Start ``user_id``'s sent pipeline, or with ``deployment`` a publication's run as the trusted dispatch does."""
    return await ts.start_task(
        _request(**arguments),
        MagicMock(),
        client_id=user_id,
        user_id=user_id,
        team_id='team-1',
        org_id='org-1',
        owner_kind=owner_kind,
        deployment=deployment,
        # The rung is stamped from the audience; a personal deploy answers on @me, for its caller
        rung='' if deployment is None else {'user': 'me', 'team': 'team'}[owner_kind or 'team'],
        caller_id=None if deployment is None else user_id,
        developer_id='acme',
    )


def _live_run(user_id='user-1', complete=False):
    """A registered run of a pipeline ``user_id`` sent, at ADDRESS."""
    control = TaskControl()
    control.client_id = user_id
    control.userId = user_id
    control.caller_id = user_id
    control.teamId = 'team-1'
    control.orgId = 'org-1'
    control.owner_kind = 'user'
    control.developer_id = 'acme'
    control.pipeline = json.loads(json.dumps(PIPELINE))
    control.source = 'src'
    control.provider = 'rocketride.webhook'
    control.project_id = 'proj-tk'
    control.address = ADDRESS
    control.id = ADDRESS
    control.control_id = control.key = mint_control_id()
    content = engine_content(control.pipeline, 'src', component_facts)
    control.config = content.config_by_index
    control.config_hash = config_hash(content)
    control.task = SimpleNamespace(
        is_task_complete=lambda: complete,
        state=EngineState.STOPPED if complete else EngineState.RUNNING,
        dormant_reason=None,
        # The engine of the run's own shape: reuse compares the key
        engine_key=content.key(owner_id=user_id),
        wait_for_running=AsyncMock(),
        stop_task=AsyncMock(),
        # A launch that reuses the run records activity on its engine too (TaskControl.touch)
        note_activity=MagicMock(),
    )
    return control


# =============================================================================
# A run is bound to its owner
# =============================================================================


@pytest.mark.asyncio
async def test_another_users_session_cannot_reuse_a_run_by_naming_its_id(no_launch):
    """The ``token`` of a spec call overrides the project_id segment, and a control id is not one: its ``=control/``
    form is refused by the segment grammar, so naming another user's control can never reach or reuse it.
    """
    ts = _server()
    control = _live_run(user_id='user-1')
    ts._task_control[control.key] = control

    with pytest.raises(TaskError, match='not a valid address segment'):
        await _start(ts, user_id='user-2', token=control.key)
    control.task.wait_for_running.assert_not_awaited()
    assert list(ts._task_control) == [control.key] and ts._task_control[control.key] is control


@pytest.mark.asyncio
async def test_another_users_session_does_not_reuse_a_run_of_the_same_address(no_launch):
    ts = _server()
    control = _live_run(user_id='user-1')
    ts._task_control[control.key] = control

    result = await _start(ts, user_id='user-2')
    assert result['reused'] is False
    assert ts._task_control[control.key] is control
    assert ts._task_control[result['token']].userId == 'user-2'
    control.task.wait_for_running.assert_not_awaited()


@pytest.mark.asyncio
async def test_another_user_cannot_take_over_a_finished_run(no_launch):
    ts = _server()
    control = _live_run(user_id='user-1', complete=True)
    ts._task_control[control.key] = control

    result = await _start(ts, user_id='user-2')
    assert ts._task_control[control.key] is control
    assert ts._task_control[result['token']].index_key == f'me.user-2.user-2.{ADDRESS}'


@pytest.mark.asyncio
async def test_a_personal_deploy_start_beside_the_same_users_sent_run_is_refused(no_launch):
    """
    Same user and address on @me is one control: the sent run holds the key.

    A start of the publication beside it is refused (a name call answers with the sent run before it would
    start one).
    """
    ts = _server()
    control = _live_run(user_id='user-1')
    ts._task_control[control.key] = control
    deployment = DeploymentRef(org_id='org-1', team_id='=user/user-1', project_id='acme.proj-tk')

    with pytest.raises(ValueError, match='already running'):
        await _start(ts, user_id='user-1', deployment=deployment, owner_kind='user')
    assert list(ts._task_control) == [control.key] and ts._task_control[control.key] is control
    assert control.index_key == f'me.user-1.user-1.{ADDRESS}'
    control.task.wait_for_running.assert_not_awaited()


@pytest.mark.asyncio
async def test_the_owner_still_reuses_its_run():
    ts = _server()
    control = _live_run(user_id='user-1')
    ts._task_control[control.key] = control

    result = await _start(ts, user_id='user-1')
    assert result['reused'] is True and result['token'] == control.key and result['address'] == ADDRESS


# =============================================================================
# A finished run does not block the next one of its publication
# =============================================================================


@pytest.fixture
def publisher_in_org(monkeypatch):
    """The publisher is still a member of the organization: that check is not under test."""
    monkeypatch.setattr('ai.modules.task.task_server.require_publisher', AsyncMock())


async def _run_now(ts):
    """A run-now or a schedule of an ``@me`` publication: a deployment's run with no caller."""
    return await ts.start_task(
        _request(),
        MagicMock(),
        client_id='user-1',
        user_id='user-1',
        team_id='team-1',
        org_id='org-1',
        owner_kind='user',
        deployment=DeploymentRef(org_id='org-1', team_id='=user/user-1', project_id='acme.proj-tk'),
        rung='me',
        caller_id='',
        developer_id='acme',
    )


@pytest.mark.asyncio
@pytest.mark.parametrize('reason', [None, 'ttl', 'crash'])
async def test_a_finished_unattended_run_is_replaced_by_the_next(no_launch, publisher_in_org, reason):
    """However its engine ended, a run nobody called has no next request to wait for: the next start takes its place."""
    ts = _server()
    first = ts._task_control[(await _run_now(ts))['token']]
    first.task.state = EngineState.STOPPED
    first.task.dormant_reason = reason

    second = await _run_now(ts)
    assert second['token'] != first.key
    assert list(ts._task_control) == [second['token']]


@pytest.mark.asyncio
async def test_a_running_unattended_run_still_refuses_a_second(no_launch, publisher_in_org):
    """Only a finished run is replaced: one that runs is never doubled."""
    ts = _server()
    first = ts._task_control[(await _run_now(ts))['token']]
    first.task.state = EngineState.RUNNING

    with pytest.raises(ValueError, match='already running'):
        await _run_now(ts)
    assert list(ts._task_control) == [first.key]
