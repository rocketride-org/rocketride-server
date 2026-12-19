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

"""Unit tests for ai.modules.task.commands.cmd_cprofile.CProfileCommands.

Coverage focus: PROXY-MODE AUTHORIZATION. The proxy path forwards profiler
commands into a pipeline's engine subprocess, so the target lookup must
require ``task.control`` on the TARGET TASK'S team — a devTeam holder
must not be able to profile another team's engine (the cross-team hole this
suite pins closed). Direct mode (no target) keeps its devTeam check.

The profiler gate (plan 7.5): an engine profile is engine-level signal, so a
caller other than ``sys.admin``/``internal`` may profile only a ``@spec`` or
``@me`` control whose engine is private to its owner. The target is a control
id, re-checked against the caller (plan section 1).

Same harness conventions as the sibling suites: __init__ bypassed via
``__new__``; ``_server``/``_account_info`` seeded; DAP helpers mocked.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from ai.modules.task.commands import cmd_cprofile
from ai.modules.task.commands.cmd_cprofile import CProfileCommands

#: The control id a proxy request names in ``target``.
TARGET = '=control/0123456789abcdef0123456789abcdef'


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_conn(*, account_info=None, server=None, connection_id=7):
    """Build a CProfileCommands instance with __init__ bypassed."""
    conn = CProfileCommands.__new__(CProfileCommands)
    conn._account_info = account_info
    conn._server = server or MagicMock()
    conn._connection_id = connection_id
    conn.build_response = MagicMock(side_effect=lambda req, body=None: {'type': 'response', 'body': body})
    conn.verify_permission = MagicMock()  # devTeam gate, granted by default
    return conn


def _account_info():
    """AccountInfo-shaped stub for an apikey session."""
    return SimpleNamespace(
        userId='user-1',
        auth='ak_x',
        userToken='token-user-1',
        devTeam='team-1',
        organization={'id': 'org-1', 'teams': [{'id': 'team-1', 'permissions': ['task.control']}]},
        sysPermissions=[],
    )


def _running_control(*, rung='spec', owner_id='user-1', engine_key='hash-1:user-1', shared=False):
    """TaskControl stub whose task is running and echoes _send_data calls."""
    task = SimpleNamespace(
        wait_for_running=AsyncMock(),
        _send_data=AsyncMock(return_value={'body': {'status': 'started'}}),
        engine_key=engine_key,
        shared=shared,
    )
    return SimpleNamespace(
        teamId='team-1',
        rung=rung,
        owner_id=owner_id,
        task=task,
        dormant=False,
        touch=MagicMock(),
        begin_request=MagicMock(),
        end_request=MagicMock(),
    )


def _server_for(control):
    """A server stub that finds ``control`` by its id and hands back its running engine."""
    server = MagicMock()
    server.control_by_id = MagicMock(return_value=control)
    server.ensure_engine = AsyncMock(side_effect=lambda c, **_: c.task)
    return server


# ---------------------------------------------------------------------------
# Proxy-mode authorization
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_proxy_requires_task_control_on_the_targets_team():
    """The target lookup passes account_info + require='task.control' so
    authorization resolves against the TASK's team, not devTeam.
    """
    account = _account_info()
    server = _server_for(_running_control())
    conn = _make_conn(account_info=account, server=server)

    response = await CProfileCommands.on_rrext_cprofile_start(conn, {'arguments': {'target': TARGET, 'session': 's'}})

    server.control_by_id.assert_called_once_with(TARGET, account, 'task.control')
    assert response['body'] == {'status': 'started'}


@pytest.mark.asyncio
async def test_proxy_is_activity_of_the_resolved_control():
    """A request into the engine restarts the idle clock of the control it came through."""
    control = _running_control()
    server = _server_for(control)
    conn = _make_conn(account_info=_account_info(), server=server)

    await CProfileCommands.on_rrext_cprofile_start(conn, {'arguments': {'target': TARGET, 'session': 's'}})

    # In flight through the control from before the engine is awaited to after it answers
    control.begin_request.assert_called_once_with()
    control.end_request.assert_called_once_with()


@pytest.mark.asyncio
async def test_proxy_cross_team_target_denied_before_forwarding():
    """A denied target lookup aborts BEFORE anything reaches the engine
    subprocess — the cross-team profiling hole this closes.
    """
    server = MagicMock()
    server.control_by_id = MagicMock(side_effect=PermissionError('denied for this task'))
    conn = _make_conn(account_info=_account_info(), server=server)

    with pytest.raises(PermissionError, match='denied for this task'):
        await CProfileCommands.on_rrext_cprofile_stop(conn, {'arguments': {'target': TARGET}})


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'handler',
    [
        CProfileCommands.on_rrext_cprofile_start,
        CProfileCommands.on_rrext_cprofile_stop,
        CProfileCommands.on_rrext_cprofile_status,
        CProfileCommands.on_rrext_cprofile_report,
        CProfileCommands.on_rrext_cprofile_report_tree,
        CProfileCommands.on_rrext_cprofile_threads,
    ],
)
async def test_every_proxy_handler_authorizes_the_target(handler):
    """All six cprofile handlers route proxy targets through the authorized
    lookup — none may keep an unchecked lookup of the target.
    """
    account = _account_info()
    server = _server_for(_running_control())
    conn = _make_conn(account_info=account, server=server)

    await handler(conn, {'arguments': {'target': TARGET}})

    server.control_by_id.assert_called_once_with(TARGET, account, 'task.control')


# ---------------------------------------------------------------------------
# The profiler gate: a private engine or sys.admin
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize('sys_permissions', [['sys.admin'], ['internal']])
@pytest.mark.parametrize(
    'shape',
    [
        {'rung': 'team', 'owner_id': 'team-1', 'engine_key': 'hash-1:team-1'},
        {'rung': 'public', 'owner_id': 'user-1', 'engine_key': 'hash-1', 'shared': True},
        {'rung': 'spec', 'owner_id': 'user-1', 'engine_key': 'hash-1', 'shared': True},
    ],
    ids=['team', 'public', 'shared-engine'],
)
async def test_operators_may_profile_any_engine(sys_permissions, shape):
    """sys.admin / internal profile @team, @public and shared engines."""
    control = _running_control(**shape)
    account = _account_info()
    account.sysPermissions = sys_permissions
    server = _server_for(control)
    conn = _make_conn(account_info=account, server=server)

    response = await CProfileCommands.on_rrext_cprofile_start(conn, {'arguments': {'target': TARGET}})

    assert response['body'] == {'status': 'started'}
    control.task._send_data.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize('rung', ['spec', 'me'])
async def test_an_owner_may_profile_their_own_private_engine(rung):
    """A plain user profiles their own @spec / @me control on a hash:owner engine."""
    control = _running_control(rung=rung, owner_id='user-1', engine_key='hash-1:user-1')
    server = _server_for(control)
    conn = _make_conn(account_info=_account_info(), server=server)

    response = await CProfileCommands.on_rrext_cprofile_start(conn, {'arguments': {'target': TARGET}})

    assert response['body'] == {'status': 'started'}
    # The engine is ensured for the control alone: no credential goes along; only the check of the
    # engine that will actually start rides with it
    server.ensure_engine.assert_awaited_once()
    args, kwargs = server.ensure_engine.await_args
    assert args == (control,) and set(kwargs) == {'authorize'} and callable(kwargs['authorize'])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'shape',
    [
        {'rung': 'team', 'owner_id': 'team-1', 'engine_key': 'hash-1:team-1'},
        {'rung': 'public', 'owner_id': 'user-1', 'engine_key': 'hash-1:user-1'},
        {'rung': 'spec', 'owner_id': 'user-1', 'engine_key': 'hash-1', 'shared': True},
        {'rung': 'me', 'owner_id': 'user-1', 'engine_key': 'hash-1:user-2'},
    ],
    ids=['team', 'public', 'shared-engine', 'another-owners-engine'],
)
async def test_a_plain_user_is_refused_anything_but_a_private_engine(shape):
    """@team, @public and shared engines are refused before anything reaches the engine."""
    control = _running_control(**shape)
    server = _server_for(control)
    conn = _make_conn(account_info=_account_info(), server=server)

    with pytest.raises(PermissionError, match='Profiling requires a private engine or sys.admin') as refused:
        await CProfileCommands.on_rrext_cprofile_start(conn, {'arguments': {'target': TARGET}})

    assert refused.value.required == 'private engine or sys.admin'
    server.ensure_engine.assert_not_awaited()
    control.task._send_data.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_stopped_engine_is_started_again_before_the_profile():
    """The proxy profiles the engine ensure_engine hands back, not the stopped one."""
    control = _running_control()
    restarted = SimpleNamespace(
        wait_for_running=AsyncMock(),
        _send_data=AsyncMock(return_value={'body': {'status': 'started'}}),
    )
    server = _server_for(control)
    server.ensure_engine = AsyncMock(return_value=restarted)
    conn = _make_conn(account_info=_account_info(), server=server)

    await CProfileCommands.on_rrext_cprofile_start(conn, {'arguments': {'target': TARGET}})

    restarted._send_data.assert_awaited_once()
    control.task._send_data.assert_not_awaited()


# ---------------------------------------------------------------------------
# A registered profile target: a process the server fronts, sys.admin only
# ---------------------------------------------------------------------------

#: The name a deployment registers for the process it fronts.
PROCESS = 'modelserver'


@pytest.fixture
def process_proxy():
    """A registered profile target whose proxy records what it was sent; unregistered after the test."""
    proxy = AsyncMock(return_value={'status': 'started', 'owner': 'model:1'})
    cmd_cprofile.register_profile_target(PROCESS, proxy)
    yield proxy
    cmd_cprofile.unregister_profile_target(PROCESS)


@pytest.mark.asyncio
@pytest.mark.parametrize('sys_permissions', [['sys.admin'], ['internal']])
@pytest.mark.parametrize(
    'handler',
    [
        CProfileCommands.on_rrext_cprofile_start,
        CProfileCommands.on_rrext_cprofile_stop,
        CProfileCommands.on_rrext_cprofile_status,
        CProfileCommands.on_rrext_cprofile_report,
        CProfileCommands.on_rrext_cprofile_report_tree,
        CProfileCommands.on_rrext_cprofile_threads,
    ],
)
async def test_an_operator_profiles_a_registered_process(process_proxy, handler, sys_permissions):
    """Every cprofile handler carries a request naming the process to its proxy, and answers with its body."""
    account = _account_info()
    account.sysPermissions = sys_permissions
    server = MagicMock()
    conn = _make_conn(account_info=account, server=server)
    request = {'arguments': {'target': PROCESS, 'session': 's'}}

    response = await handler(conn, request)

    process_proxy.assert_awaited_once_with(conn, request)
    assert response['body'] == {'status': 'started', 'owner': 'model:1'}
    # A registered name is no control: nothing is looked up, no engine is touched
    server.control_by_id.assert_not_called()


@pytest.mark.asyncio
async def test_a_plain_user_cannot_profile_a_registered_process(process_proxy):
    """The process serves every tenant: anyone but sys.admin is refused before the proxy is called."""
    conn = _make_conn(account_info=_account_info())

    with pytest.raises(PermissionError, match='requires sys.admin') as refused:
        await CProfileCommands.on_rrext_cprofile_start(conn, {'arguments': {'target': PROCESS}})

    assert refused.value.required == 'sys.admin'
    process_proxy.assert_not_awaited()


@pytest.mark.asyncio
async def test_an_unregistered_name_is_looked_up_as_a_control(process_proxy):
    """Only the registered name reaches the proxy: any other target is a control id, as before."""
    cmd_cprofile.unregister_profile_target(PROCESS)
    server = MagicMock()
    server.control_by_id = MagicMock(side_effect=PermissionError('no such control'))
    account = _account_info()
    account.sysPermissions = ['sys.admin']
    conn = _make_conn(account_info=account, server=server)

    with pytest.raises(PermissionError, match='no such control'):
        await CProfileCommands.on_rrext_cprofile_start(conn, {'arguments': {'target': PROCESS}})

    process_proxy.assert_not_awaited()


@pytest.mark.parametrize('name', ['', None, TARGET, '=control/anything'])
def test_a_profile_target_is_never_registered_under_a_control_id(name):
    """A registered name could otherwise shadow a control, and route its profile elsewhere."""
    with pytest.raises(ValueError):
        cmd_cprofile.register_profile_target(name, AsyncMock())
    assert name not in cmd_cprofile._PROFILE_TARGETS


# ---------------------------------------------------------------------------
# Direct mode is untouched
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_direct_mode_does_not_touch_task_lookup():
    """Without a target, the local profiler runs and no task lookup happens."""
    server = MagicMock()
    conn = _make_conn(account_info=_account_info(), server=server)

    response = await CProfileCommands.on_rrext_cprofile_status(conn, {'arguments': {}})

    server.control_by_id.assert_not_called()
    assert 'active' in (response['body'] or {})


@pytest.mark.asyncio
async def test_direct_threads_checks_permission_and_lists():
    """The new verb is gated like the others and answers from the local profiler."""
    conn = _make_conn(account_info=_account_info())

    response = await CProfileCommands.on_rrext_cprofile_threads(conn, {'arguments': {}})

    conn.verify_permission.assert_called_once_with('task.control')
    assert 'threads' in (response['body'] or {})


@pytest.mark.asyncio
@pytest.mark.parametrize('arguments, expected', [({}, None), ({'thread': 0}, 0), ({'thread': 3}, 3)])
async def test_direct_report_tree_forwards_the_thread(monkeypatch, arguments, expected):
    """The thread argument reaches the profiler as sent, 0 included, else None."""
    report_tree = MagicMock(return_value={'tree': None})
    monkeypatch.setattr(cmd_cprofile.profiler, 'report_tree', report_tree)
    conn = _make_conn(account_info=_account_info())

    await CProfileCommands.on_rrext_cprofile_report_tree(conn, {'arguments': arguments})

    assert report_tree.call_args.kwargs['thread'] == expected
