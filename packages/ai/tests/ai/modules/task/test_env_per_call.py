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

"""No environment per call: every caller runs the pipeline as written.

Nothing fills a ``${...}`` in a pipeline: it is text, passed on as written, and
nothing is filled from any environment. An ``env`` a request still sends
(an older client's) refuses nothing and fills nothing: the reply lists it in
``ignored``. No control keeps an env, no frame's ``_caller`` carries one, and
the task file and the engine key are the same whoever starts or calls the run.
"""

from __future__ import annotations

from typing import Any, Dict, List
from unittest.mock import MagicMock

import pytest

from ai.modules.task.task_control import DeploymentRef
from ai.modules.task.task_engine import TaskEngine
from ai.modules.task.task_server_facade import _InProcessConn

from . import test_task_engine_sharing as sharing
from .test_task_engine_sharing import ADDRESS, _caller, _pipeline, _server, _start, frame_written

catalog = sharing.catalog
engines = sharing.engines
deployments = sharing.deployments
serving = sharing.serving


# =============================================================================
# HELPERS
# =============================================================================


async def _execute(ts, pipeline, **arguments) -> Dict[str, Any]:
    """A spec call as user-a, the way on_execute makes it; the reply (its ``token`` names the control)."""
    request = {'command': 'execute', 'arguments': {'pipeline': pipeline, **arguments}}
    return await ts.start_task(
        request,
        MagicMock(),
        client_id='user-a',
        user_id='user-a',
        team_id='team-1',
        org_id='org-1',
        developer_id='acme',
    )


@pytest.fixture
def frames(monkeypatch):
    """The engine's data path, in memory: every frame's arguments, in order."""
    sent: List[Dict[str, Any]] = []

    async def send(self, request, *, on_send=None):
        frame_written(on_send)
        arguments = request['arguments']
        sent.append(arguments)
        if arguments['subcommand'] == 'open':
            return {'body': {'pipeId': 1, 'traceId': 'n.e.1'}}
        if arguments['subcommand'] == 'close':
            return {'body': {'objects': 1}}
        return {'body': {}}

    monkeypatch.setattr(TaskEngine, '_send_data', send)
    return sent


def _person(user_id, home, *teams, org='org-1'):
    """``user_id`` acting in ``org``, home team ``home``, with task permissions on ``home`` and ``teams``."""
    return _caller(user_id, dev_team=home, teams=(home, *teams), org=org)


def _org_admin(user_id='user-admin'):
    """An org admin of org-1 who is in team-1 with no stored team permissions of their own."""
    account = _person(user_id, 'team-a', 'team-1')
    account.organization['permissions'] = ['org.admin']
    for team in account.organization['teams']:
        team['permissions'] = []
    return account


def _sys_admin(*teams):
    """sys.admin acting in org-1, home team the first of ``teams`` (none when empty)."""
    account = _caller('user-sys', dev_team='', teams=())
    account.organization['teams'] = [{'id': team, 'name': team, 'permissions': []} for team in teams]
    account.sysPermissions = ['sys.admin']
    return account


def _conn(ts, account) -> _InProcessConn:
    """A connection of ``account`` on ``ts``: its control ids go through ``control_by_id``."""
    conn = _InProcessConn(ts)
    conn._account_info = account
    conn._authenticated = True
    return conn


async def _open(ts, account, control, sent) -> Dict[str, Any]:
    """``account`` opens a pipe on ``control`` by its id; the ``_caller`` the engine received."""
    conn = _conn(ts, account)
    await conn.on_rrext_process(
        conn.build_request('rrext_process', arguments={'subcommand': 'open', 'token': control.control_id})
    )
    return sent[-1]['_caller']


async def _team_run(ts, deployments, person):
    """``person``'s control of team-1's publication, whose prompt holds one written instruction."""
    deployments.deploy('=team/team-1', pipeline=_pipeline(instructions=['Be brief.']))
    return await sharing._resolve(ts, ADDRESS, person, 'task.data')


def _instructions(control, stamp):
    """The prompt's instructions as the stamp's config carries them."""
    return stamp['config'][control.index_map.to_index('prompt_1')]['instructions']


# =============================================================================
# A REQUEST'S ENV IS LISTED, NEVER APPLIED
# =============================================================================


@pytest.mark.asyncio
async def test_a_requests_env_is_ignored_and_listed_on_a_start_and_on_a_reuse(catalog, engines):
    """An ``env`` refuses nothing: the start and the reuse both answer, and both list it in ``ignored``."""
    ts = _server()

    started = await _execute(ts, _pipeline(instructions=['Be brief.']), env={'ROCKETRIDE_TONE': 'dry'})
    reused = await _execute(ts, _pipeline(instructions=['Be brief.']), env={'ROCKETRIDE_TONE': 'warm'})
    plain = await _execute(ts, _pipeline(instructions=['Be brief.']))

    assert (started['converged'], started['ignored']) == ('started', ['env'])
    assert (reused['converged'], reused['ignored']) == ('none', ['env'])
    assert (plain['converged'], plain['ignored']) == ('none', [])
    # One control, whatever env was sent: it keeps none
    assert started['token'] == reused['token'] == plain['token']
    control = ts._task_control[started['token']]
    assert not hasattr(control, 'env')


@pytest.mark.asyncio
async def test_an_empty_env_is_not_listed(catalog, engines):
    """Only an env that names something is listed: an empty one changes nothing to report."""
    ts = _server()

    result = await _execute(ts, _pipeline(), env={})

    assert result['ignored'] == []


@pytest.mark.asyncio
async def test_a_use_existing_attach_lists_the_env_beside_the_pipeline_it_kept(catalog, engines):
    """``useExisting`` on a live control of another spec: the env and the pipeline are both named."""
    ts = _server()
    running = await _execute(ts, _pipeline(instructions=['Be brief.']))

    attached = await _execute(
        ts, _pipeline(instructions=['Be thorough.']), useExisting=True, env={'ROCKETRIDE_TONE': 'dry'}
    )

    assert attached['token'] == running['token'] and attached['converged'] == 'none'
    assert attached['ignored'] == ['env', 'pipeline']


# =============================================================================
# THE TASK FILE AND THE ENGINE KEY ARE EVERY CALLER'S
# =============================================================================


@pytest.mark.asyncio
async def test_the_task_file_and_engine_key_are_the_same_for_every_caller(catalog, engines, deployments):
    """Two people's controls of one publication: one engine, one key, one task file with an empty env section."""
    ts = _server()
    x = await _team_run(ts, deployments, _person('user-x', 'team-x', 'team-1'))
    y = await _team_run(ts, deployments, _person('user-y', 'team-y', 'team-1'))

    assert x is not y and x.task is y.task and x.task.shared
    task = x.task._build_task(x.task._pipeline)
    assert task['config']['env'] == {}
    assert 'user-x' not in str(task) and 'user-y' not in str(task)


@pytest.mark.asyncio
async def test_an_env_sent_with_a_start_changes_neither_the_engine_nor_its_task_file(catalog, engines):
    """One owner's spec started twice, under two project ids, once with an env: one engine, one task file."""
    ts = _server()
    plain = await _start(ts, _pipeline(instructions=['Be brief.']))
    sent = await _start(
        ts, _pipeline(project_id='docBrainCopy', instructions=['Be brief.']), env={'ROCKETRIDE_TONE': 'dry'}
    )

    assert sent.task is plain.task and sent.global_key == plain.global_key
    assert 'ROCKETRIDE_TONE' not in str(plain.task._build_task(plain.task._pipeline))


# =============================================================================
# NO FRAME CARRIES AN ENV
# =============================================================================


@pytest.mark.asyncio
async def test_no_callers_open_carries_an_env(catalog, engines, deployments, frames):
    """The run's person, a teammate, an org admin and sys.admin: every open carries the config as written."""
    ts = _server()
    person = _person('user-x', 'team-x', 'team-1')
    control = await _team_run(ts, deployments, person)

    for account in (person, _person('user-y', 'team-y', 'team-1'), _org_admin(), _sys_admin('team-s')):
        stamp = await _open(ts, account, control, frames)
        assert 'env' not in stamp
        assert _instructions(control, stamp) == ['Be brief.']
        # One configuration whoever calls: the control's own key, byte for byte
        assert stamp['globalKey'] == control.global_key


@pytest.mark.asyncio
async def test_the_person_acting_in_another_org_gets_the_config_as_written(catalog, engines, deployments, frames):
    """The same user in another org is another caller; the run is still the pipeline as written."""
    ts = _server()
    control = await _start(ts, _pipeline(instructions=['Be brief.']), user='user-x', team='team-x')

    stamp = await _open(ts, _person('user-x', 'team-z', org='org-2'), control, frames)

    assert 'env' not in stamp and stamp['globalKey'] == control.global_key
    assert _instructions(control, stamp) == ['Be brief.']


@pytest.mark.asyncio
async def test_a_submit_to_another_persons_control_by_id_carries_no_env(catalog, engines, deployments, frames):
    """submit(name='=control/<id>') by a teammate: the round trip's one frame carries no env."""
    ts = _server()
    control = await _team_run(ts, deployments, _person('user-x', 'team-x', 'team-1'))
    conn = _conn(ts, _person('user-y', 'team-y', 'team-1'))

    await conn.on_rrext_submit(conn.build_request('rrext_submit', arguments={'name': control.control_id, 'data': 'q'}))

    assert [f['subcommand'] for f in frames] == ['process']
    assert all('env' not in f['_caller'] for f in frames)
    assert all(f['_caller']['globalKey'] == control.global_key for f in frames)
    assert _instructions(control, frames[0]['_caller']) == ['Be brief.']


@pytest.mark.asyncio
async def test_the_later_frames_of_another_callers_pipe_carry_no_env(catalog, engines, deployments, frames):
    """Y's write and close name Y's pipe: like the open, they carry no env."""
    ts = _server()
    control = await _team_run(ts, deployments, _person('user-x', 'team-x', 'team-1'))
    teammate = _person('user-y', 'team-y', 'team-1')
    await _open(ts, teammate, control, frames)

    for arguments in (
        {'subcommand': 'write', 'pipeId': 1, 'traceId': 'n.e.1', 'data': b'q', 'token': control.control_id},
        {'subcommand': 'close', 'pipeId': 1, 'traceId': 'n.e.1', 'token': control.control_id},
    ):
        conn = _conn(ts, teammate)
        await conn.on_rrext_process(conn.build_request('rrext_process', arguments=arguments))

    assert [f['subcommand'] for f in frames] == ['open', 'write', 'close']
    assert all('env' not in f['_caller'] for f in frames)


@pytest.mark.asyncio
async def test_an_unattended_run_carries_its_config_as_written_for_every_caller(catalog, engines, deployments, frames):
    """A run with no person (a schedule, a run-now): every caller's open carries the same config and no env."""
    ts = _server()
    deployment = DeploymentRef(org_id='org-1', team_id='=team/team-1', project_id='docBrain')
    control = await _start(
        ts,
        _pipeline(instructions=['Be brief.']),
        user='',
        run_kind='deploy',
        owner_kind='team',
        deployment=deployment,
    )
    assert control.caller_id == ''

    for account in (_person('user-y', 'team-y', 'team-1'), _org_admin()):
        stamp = await _open(ts, account, control, frames)
        assert 'env' not in stamp
        assert _instructions(control, stamp) == ['Be brief.']
