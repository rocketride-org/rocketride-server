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

"""
Starting a team's listener or scan pipe is controlling a task: it needs task.control on the pipe's team.

A request-style call (a webhook, a chat, a tool) runs on task.data even when it
starts an engine underneath. A source that drives itself (a listener, or a
scan, which is what a source that declares no kind is) is started by name only
by a member holding task.control on the pipe's team, and a dormant run of one is
woken by a data frame only for such a member. Stops already need task.control
and are not touched here.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Iterable, List
from unittest.mock import MagicMock

import pytest

from ai.account.models import AccountInfo
from ai.modules.task.commands.cmd_data import DataCommands
from ai.modules.task import task_engine
from ai.modules.task.task_control import DeploymentRef
from ai.modules.task.task_server import TaskServer
from ai.modules.task.types import TaskError

from . import test_task_engine_sharing as sharing
from .test_task_engine_sharing import ADDRESS, _crash, _data_conn, _pipeline, _resolve, _server, _start

# The sharing module's fixtures, under their own names
catalog = sharing.catalog
engines = sharing.engines
deployments = sharing.deployments
serving = sharing.serving
clock = sharing.clock
members = sharing.members

#: A listener (it waits for messages of its own) and a scan (it declares no kind, so it reads on its own)
LISTENER = 'rocketride.telegram_src'
SCAN = 'rocketride.folder_src'
#: The address of the test publication when its entry source is ``src_1``
SELF_DRIVEN_ADDRESS = 'acme.docBrain'


@pytest.fixture
def sources(monkeypatch):
    """The catalog gains a listener source (it declares ``listener``) and a scan source (it declares no kind)."""
    for provider, path in ((LISTENER, 'nodes.telegram_src'), (SCAN, 'nodes.folder_src')):
        monkeypatch.setitem(sharing.DEFAULTS, provider, {'mode': 'Source'})
        monkeypatch.setitem(sharing.PATHS, provider, path)
        monkeypatch.setitem(sharing.CLASSES, provider, ['source'])
    monkeypatch.setitem(sharing.KINDS, LISTENER, 'listener')


def _self_driven(provider: str) -> dict:
    """A pipeline whose entry source is ``provider``, feeding a prompt."""
    return {
        'schema': 2,
        'project_id': 'docBrain',
        'name': 'Doc brain',
        'source': 'src_1',
        'components': [
            {'id': 'src_1', 'provider': provider, 'config': {}},
            {
                'id': 'prompt_1',
                'provider': 'rocketride.prompt',
                'config': {},
                'input': [{'lane': 'questions', 'from': 'src_1'}],
            },
        ],
    }


def _member(
    perms: Iterable[str], *, user: str = 'user-a', team: str = 'team-1', org_admin: bool = False
) -> AccountInfo:
    """A member of ``team`` holding ``perms`` there (an org admin when asked)."""
    return AccountInfo(
        auth='rr_key',
        userId=user,
        devTeam=team,
        teamOrder=[team],
        organization={
            'id': 'org-1',
            'name': '',
            'permissions': ['org.admin'] if org_admin else [],
            'teams': [{'id': team, 'name': team.capitalize(), 'permissions': list(perms)}],
            'developerId': 'acme',
        },
    )


def _verifier(perms: Iterable[str]):
    """A connection's ``verify_team_permission`` for a member holding ``perms`` on every team, worded as the real one."""
    held = set(perms)

    def verify(team_id: str, perm: str) -> None:
        if perm not in held:
            raise PermissionError(f'Permission {perm!r} denied for team {team_id!r}')

    return verify


# ==== A call by name ===========================================================


@pytest.mark.asyncio
@pytest.mark.parametrize('provider', [LISTENER, SCAN])
async def test_a_data_only_member_calling_a_team_listener_or_scan_by_name_is_refused_and_nothing_starts(
    catalog, engines, deployments, sources, provider
):
    """Before, task.data on the team was enough: the call started the source, which then ran on its own."""
    ts = _server()
    deployments.deploy('=team/team-1', pipeline=_self_driven(provider))

    with pytest.raises(PermissionError, match="Permission 'task.control' denied for this task"):
        await _resolve(ts, SELF_DRIVEN_ADDRESS, _member(['task.data']), 'task.data')

    assert list(ts._task_control) == []
    assert ts._engines == {}


@pytest.mark.asyncio
async def test_the_refusal_to_start_a_team_listener_carries_the_permission_code(catalog, engines, deployments, sources):
    """A client tells this refusal from a passing failure by its code, as every resolver permission refusal."""
    deployments.deploy('=team/team-1', pipeline=_self_driven(LISTENER))

    with pytest.raises(PermissionError) as excinfo:
        await _resolve(_server(), SELF_DRIVEN_ADDRESS, _member(['task.data']), 'task.data')

    assert getattr(excinfo.value, 'code', None) == 'TASK_PERMISSION_DENIED'


@pytest.mark.asyncio
async def test_a_data_only_member_calling_a_team_webhook_by_name_still_starts_it(
    catalog, engines, deployments, sources
):
    """A request source is unchanged: task.data on the team is enough, and the call starts its engine."""
    ts = _server()
    deployments.deploy('=team/team-1')

    control = await _resolve(ts, ADDRESS, _member(['task.data']), 'task.data')

    assert control.rung == 'team' and control.owner_id == 'team-1'
    assert control.engine_state == 'running' and not control.task.self_driven


@pytest.mark.asyncio
@pytest.mark.parametrize('provider', [LISTENER, SCAN])
@pytest.mark.parametrize('admin', [False, True], ids=['task-control', 'org-admin'])
async def test_a_member_with_task_control_or_an_org_admin_starts_a_team_listener_or_scan_by_name(
    catalog, engines, deployments, sources, provider, admin
):
    """task.control on the pipe's team starts it; an org admin holds every permission on every team."""
    ts = _server()
    deployments.deploy('=team/team-1', pipeline=_self_driven(provider))
    perms = ['task.data'] if admin else ['task.control', 'task.data']

    control = await _resolve(ts, SELF_DRIVEN_ADDRESS, _member(perms, org_admin=admin), 'task.data')

    assert control.rung == 'team' and control.owner_id == 'team-1'
    assert control.engine_state == 'running' and control.task.self_driven


@pytest.mark.asyncio
async def test_a_data_open_by_a_listeners_address_is_refused_for_a_data_only_member(
    catalog, engines, deployments, sources, serving
):
    """The MCP send tools and the SDK's send reach the server as this frame: a data open naming the address.

    Before, it started the listener for a data-only member; now it is refused and nothing starts.
    """
    ts = _server()
    deployments.deploy('=team/team-1', pipeline=_self_driven(LISTENER))
    conn = DataCommands.__new__(DataCommands)
    conn._server = ts
    conn._connection_id = 1
    conn._account_info = _member(['task.data'])
    conn.build_response = lambda request, body: {'body': body}
    conn.debug_message = MagicMock()
    conn.verify_team_permission = _verifier(['task.data'])

    with pytest.raises(PermissionError, match="Permission 'task.control' denied for this task"):
        await DataCommands.on_rrext_process(
            conn,
            {
                'arguments': {
                    'token': SELF_DRIVEN_ADDRESS,
                    'subcommand': 'open',
                    'object': {'name': 'x'},
                    'mimeType': 'text/plain',
                }
            },
        )

    assert list(ts._task_control) == []
    assert ts._engines == {}


@pytest.mark.parametrize(('provider', 'drives_itself'), [('rocketride.webhook', False), (LISTENER, True), (SCAN, True)])
def test_a_stored_config_the_schema_no_longer_accepts_does_not_change_the_kind_of_source(
    catalog, sources, monkeypatch, provider, drives_itself
):
    """An older artifact can hold a key its node's schema dropped: the kind is the service's, read without it."""

    def refuse(provider_name, config):
        raise ValueError(f'{provider_name}: profile is not a property of this node')

    monkeypatch.setattr(task_engine, 'resolve_node_config', refuse)
    components = [{'id': 'src_1', 'provider': provider, 'config': {'profile': 'default'}}]

    assert TaskServer._drives_itself(components, 'src_1') is drives_itself


@pytest.mark.parametrize('provider', ['webhook', 'telegram_src'])
def test_a_platform_source_named_without_its_namespace_is_no_node_and_drives_itself(catalog, sources, provider):
    """``webhook`` is no node's name (``rocketride.webhook`` is): its kind cannot be read, so it drives itself."""
    components = [{'id': 'src_1', 'provider': provider, 'config': {}}]

    assert TaskServer._drives_itself(components, 'src_1') is True


def test_an_unknown_provider_or_a_missing_source_counts_as_driving_itself(catalog):
    """Where the kind cannot be read, the start asks the stricter permission."""
    assert (
        TaskServer._drives_itself([{'id': 'src_1', 'provider': 'rocketride.no_such_node', 'config': {}}], 'src_1')
        is True
    )
    assert TaskServer._drives_itself([], 'src_1') is True


# ==== Waking a dormant run =====================================================


async def _dormant_team_run(ts, pipeline):
    """A team deployment's run of ``pipeline``, crashed after it confirmed running: dormant until its next request."""
    deployment = DeploymentRef(org_id='org-1', team_id='=team/team-1', project_id='docBrain')
    control = await _start(ts, pipeline, user='', run_kind='deploy', owner_kind='team', deployment=deployment, ttl=3600)
    stopped = control.task
    await _crash(stopped)
    assert control.dormant
    return control, stopped


async def _open(conn, control) -> dict:
    """One data open through ``conn`` on ``control``."""
    return await DataCommands.on_rrext_process(conn, {'arguments': {'token': control.address, 'subcommand': 'open'}})


async def _tool(conn, control) -> dict:
    """One standalone tool call through ``conn`` on ``control``: a request a source that drives itself still takes."""
    return await DataCommands.on_rrext_process(
        conn, {'arguments': {'token': control.address, 'subcommand': 'tool', 'name': 'lookup', 'input': {}}}
    )


@pytest.mark.asyncio
@pytest.mark.parametrize('provider', [LISTENER, SCAN])
async def test_a_data_only_frame_does_not_wake_a_dormant_listener_or_scan_and_a_control_holder_does(
    catalog, engines, sources, serving, provider
):
    """Before, the frame's own task.data was the only check, and it started the source again."""
    ts = _server()
    control, stopped = await _dormant_team_run(ts, _self_driven(provider))
    assert stopped.self_driven

    data_only = _data_conn(ts, control)
    data_only.verify_team_permission = _verifier(['task.data'])
    with pytest.raises(PermissionError, match="Permission 'task.control' denied for team 'team-1'"):
        await _tool(data_only, control)
    assert control.dormant and control.task is stopped and ts._engines == {}

    holder = _data_conn(ts, control)
    holder.verify_team_permission = _verifier(['task.control', 'task.data'])
    assert await _tool(holder, control) == {'body': {'ok': True}}
    assert not control.dormant and control.task is not stopped
    assert control.engine_state == 'running'


@pytest.mark.asyncio
@pytest.mark.parametrize('provider', [LISTENER, SCAN])
async def test_data_for_a_dormant_listener_or_scan_is_refused_without_waking_it(
    catalog, engines, sources, serving, provider
):
    """A source that drives itself takes no data: the open is a bad target, and the dormant run stays as it was."""
    ts = _server()
    control, stopped = await _dormant_team_run(ts, _self_driven(provider))

    holder = _data_conn(ts, control)
    holder.verify_team_permission = _verifier(['task.control', 'task.data'])
    with pytest.raises(TaskError) as refused:
        await _open(holder, control)

    assert refused.value.code == TaskError.INVALID_ARGUMENT and 'src_1' in str(refused.value)
    assert control.dormant and control.task is stopped and ts._engines == {}


@pytest.mark.asyncio
async def test_a_data_only_frame_still_wakes_a_dormant_request_style_run(catalog, engines, sources, serving):
    """A webhook run is request-style use: its dormant engine starts again on the frame's task.data, as before."""
    ts = _server()
    control, stopped = await _dormant_team_run(ts, _pipeline())
    assert not stopped.self_driven

    data_only = _data_conn(ts, control)
    checked: List[str] = []

    def verify(team_id, perm):
        checked.append(perm)

    data_only.verify_team_permission = verify
    assert await _open(data_only, control) == {'body': {'ok': True}}
    assert checked == ['task.data'] and not control.dormant


@pytest.mark.asyncio
async def test_a_data_only_member_wakes_their_own_dormant_me_listener(catalog, engines, sources, serving, members):
    """A person's own run is not a team pipe: its teamId is only its billing team, and its owner wakes it on task.data."""
    ts = _server()
    deployment = DeploymentRef(org_id='org-1', team_id='=user/user-a', project_id='docBrain')
    control = await _start(
        ts, _self_driven(LISTENER), user='user-a', run_kind='deploy', owner_kind='user', deployment=deployment, ttl=3600
    )
    assert control.rung == 'me' and control.task.self_driven
    stopped = control.task
    await _crash(stopped)
    assert control.dormant

    data_only = _data_conn(ts, control)
    data_only.verify_team_permission = _verifier(['task.data'])
    assert await _tool(data_only, control) == {'body': {'ok': True}}
    assert not control.dormant and control.task is not stopped


@pytest.mark.asyncio
async def test_a_restart_that_moves_a_dormant_team_run_onto_a_listener_while_the_wake_waits_is_judged_on_the_listener(
    catalog, engines, sources, serving, monkeypatch
):
    """The wake authorizes the engine that will actually start, read after its waits, not the one it saw before them."""
    ts = _server()
    control, stopped = await _dormant_team_run(ts, _pipeline())
    assert not stopped.self_driven
    moved_onto = SimpleNamespace(self_driven=True, key='moved-onto-a-listener')

    async def restart_meanwhile(waiting):
        # A restart by the team's owner lands while the wake waits for drains
        waiting.moved_to = moved_onto

    monkeypatch.setattr(ts, 'settle_drains', restart_meanwhile)
    data_only = _data_conn(ts, control)
    data_only.verify_team_permission = _verifier(['task.data'])

    with pytest.raises(PermissionError, match="Permission 'task.control' denied for team 'team-1'"):
        await _open(data_only, control)
    assert control.task is stopped and ts._engines == {}


@pytest.mark.asyncio
async def test_data_for_a_run_a_restart_moved_onto_a_listener_is_refused_to_a_caller_who_may_control_it(
    catalog, engines, sources, serving, monkeypatch
):
    """The data refusal is made on the engine that will actually start, after the permission, and starts nothing.

    The permission comes first (the test above): a caller without task.control is told only that. A caller who
    holds it and sends data is told the source takes none, where the listener would otherwise start and leave
    the data waiting for a target it never binds.
    """
    ts = _server()
    control, stopped = await _dormant_team_run(ts, _pipeline())
    moved_onto = SimpleNamespace(self_driven=True, key='moved-onto-a-listener')

    async def restart_meanwhile(waiting):
        waiting.moved_to = moved_onto

    monkeypatch.setattr(ts, 'settle_drains', restart_meanwhile)
    controller = _data_conn(ts, control)
    controller.verify_team_permission = _verifier(['task.data', 'task.control'])

    with pytest.raises(TaskError, match='drives itself') as refused:
        await _open(controller, control)
    assert refused.value.code == TaskError.INVALID_ARGUMENT
    assert control.task is stopped and ts._engines == {}
