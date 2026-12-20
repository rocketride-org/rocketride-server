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
        abandoned_profile_owners=set(),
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
        abandoned_profile_owners=set(),
    )
    server = _server_for(control)
    server.ensure_engine = AsyncMock(return_value=restarted)
    conn = _make_conn(account_info=_account_info(), server=server)

    await CProfileCommands.on_rrext_cprofile_start(conn, {'arguments': {'target': TARGET}})

    restarted._send_data.assert_awaited_once()
    control.task._send_data.assert_not_awaited()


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


# ---------------------------------------------------------------------------
# Proxied session ownership (R14-C10-09-b3)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_proxy_injects_connection_owner_and_overwrites_client_spoof():
    """Proxy forwards the real client connection id as _owner, never trusting a caller-supplied value."""
    control = _running_control()
    server = _server_for(control)
    conn = _make_conn(account_info=_account_info(), server=server, connection_id=42)
    req = {'command': 'rrext_cprofile_start', 'arguments': {'target': TARGET, 'session': 's', '_owner': 'task:1'}}

    await CProfileCommands.on_rrext_cprofile_start(conn, req)

    forwarded = control.task._send_data.await_args.args[0]
    assert forwarded['arguments']['_owner'] == 'task:42'
    # Original caller dict is untouched
    assert req['arguments']['_owner'] == 'task:1'


@pytest.mark.asyncio
async def test_proxy_status_reports_owned_flag_per_connection():
    """Status adds owned=True only for the connection whose owner id matches."""
    control = _running_control()
    control.task._send_data = AsyncMock(
        return_value={'body': {'active': True, 'owner': 'task:11', 'session': 'held-by-A', 'runtime': 1.2}}
    )
    server = _server_for(control)

    conn_a = _make_conn(account_info=_account_info(), server=server, connection_id=11)
    conn_b = _make_conn(account_info=_account_info(), server=server, connection_id=12)

    status_a = (await CProfileCommands.on_rrext_cprofile_status(conn_a, {'arguments': {'target': TARGET}}))['body']
    status_b = (await CProfileCommands.on_rrext_cprofile_status(conn_b, {'arguments': {'target': TARGET}}))['body']

    assert status_a['owned'] is True
    assert status_b['owned'] is False


@pytest.mark.asyncio
async def test_data_conn_enforces_forwarded_owner_on_start_and_stop(monkeypatch):
    """Engine subprocess DataConn attributes sessions to _owner so a second client cannot stop them."""
    from ai.common.cprofile_manager import CProfileManager
    from ai.modules.data import data_conn as data_conn_mod

    local_profiler = CProfileManager()
    monkeypatch.setattr(data_conn_mod, 'profiler', local_profiler)

    dc = data_conn_mod.DataConn.__new__(data_conn_mod.DataConn)
    dc.build_response = MagicMock(side_effect=lambda req, body=None: {'type': 'response', 'body': body})

    try:
        start_a = (
            await data_conn_mod.DataConn.on_rrext_cprofile_start(
                dc, {'arguments': {'session': 'held-by-A', '_owner': 'task:11'}}
            )
        )['body']
        assert start_a['status'] == 'started'
        assert start_a['owner'] == 'task:11'

        stop_b = (await data_conn_mod.DataConn.on_rrext_cprofile_stop(dc, {'arguments': {'_owner': 'task:12'}}))['body']
        assert stop_b['status'] == 'error'
        assert 'task:11' in stop_b['message'] and 'task:12' in stop_b['message']

        stop_a = (await data_conn_mod.DataConn.on_rrext_cprofile_stop(dc, {'arguments': {'_owner': 'task:11'}}))['body']
        assert stop_a['status'] == 'completed'
    finally:
        local_profiler.release('task:11')


# ---------------------------------------------------------------------------
# Disconnect releases proxied task profiling sessions (R14-C10-09-b4)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_release_profiler_releases_proxied_task_session_on_disconnect():
    """Disconnecting a client that started a proxied session sends a _release stop to that engine."""
    import asyncio

    control = _running_control()
    server = _server_for(control)
    bg_tasks = []
    server._in_background = lambda coro, _what: bg_tasks.append(asyncio.ensure_future(coro))
    conn = _make_conn(account_info=_account_info(), server=server, connection_id=19)

    await CProfileCommands.on_rrext_cprofile_start(conn, {'arguments': {'target': TARGET, 'session': 'abandoned'}})
    control.task._send_data.reset_mock()

    CProfileCommands.release_profiler(conn)
    assert len(bg_tasks) == 1
    await asyncio.gather(*bg_tasks)

    control.task._send_data.assert_awaited_once()
    sent = control.task._send_data.await_args.args[0]
    assert sent['command'] == 'rrext_cprofile_stop'
    assert sent['arguments'] == {'_owner': 'task:19', '_release': True}


@pytest.mark.asyncio
async def test_normal_stop_untracks_target_and_strips_client_release_flag():
    """Explicit stop strips any client-supplied _release flag and clears tracking so disconnect is a no-op."""
    control = _running_control()
    control.task._send_data = AsyncMock(
        side_effect=[{'body': {'status': 'started'}}, {'body': {'status': 'completed'}}]
    )
    server = _server_for(control)
    server._in_background = MagicMock()
    conn = _make_conn(account_info=_account_info(), server=server, connection_id=21)

    await CProfileCommands.on_rrext_cprofile_start(conn, {'arguments': {'target': TARGET}})
    await CProfileCommands.on_rrext_cprofile_stop(conn, {'arguments': {'target': TARGET, '_release': True}})

    stop_sent = control.task._send_data.await_args_list[1].args[0]
    assert '_release' not in stop_sent['arguments']

    CProfileCommands.release_profiler(conn)
    server._in_background.assert_not_called()


@pytest.mark.asyncio
async def test_data_conn_release_stops_only_matching_owner(monkeypatch):
    """DataConn _release=True releases the owning session without generating a report, ignoring other owners."""
    from ai.common.cprofile_manager import CProfileManager
    from ai.modules.data import data_conn as data_conn_mod

    local_profiler = CProfileManager()
    monkeypatch.setattr(data_conn_mod, 'profiler', local_profiler)

    dc = data_conn_mod.DataConn.__new__(data_conn_mod.DataConn)
    dc.build_response = MagicMock(side_effect=lambda req, body=None: {'type': 'response', 'body': body})

    try:
        await data_conn_mod.DataConn.on_rrext_cprofile_start(
            dc, {'arguments': {'session': 'abandoned', '_owner': 'task:31'}}
        )
        # Wrong owner is a no-op
        await data_conn_mod.DataConn.on_rrext_cprofile_stop(dc, {'arguments': {'_owner': 'task:32', '_release': True}})
        assert local_profiler.status()['active'] is True

        # Matching owner releases cleanly without producing a report
        res = (
            await data_conn_mod.DataConn.on_rrext_cprofile_stop(
                dc, {'arguments': {'_owner': 'task:31', '_release': True}}
            )
        )['body']
        assert res == {'status': 'released'}
        st = local_profiler.status()
        assert st['active'] is False and st['has_report'] is False
    finally:
        local_profiler.release('task:31')


@pytest.mark.asyncio
async def test_release_profiler_skips_completed_or_terminating_engines():
    """Disconnect cleanup does not send stop frames to already-completed or terminating engines."""
    control_done = _running_control()
    control_done.task.is_task_complete = lambda: True
    control_dead = _running_control()
    control_dead.task.is_live = False
    control_term = _running_control()
    control_term.task._is_terminating = True

    server = MagicMock()
    server._in_background = MagicMock()
    conn = _make_conn(account_info=_account_info(), server=server, connection_id=25)
    for task in (control_done.task, control_dead.task, control_term.task):
        gen = conn._state().begin_start(task)
        conn._state().finish_start(task, gen, outcome='started')

    CProfileCommands.release_profiler(conn)
    server._in_background.assert_not_called()


@pytest.mark.asyncio
async def test_disconnect_during_inflight_start_releases_once_start_completes():
    """If release_profiler runs while on_rrext_cprofile_start is in flight, the session is released immediately."""
    import asyncio

    control = _running_control()
    server = _server_for(control)
    bg_tasks = []
    server._in_background = lambda coro, _what: bg_tasks.append(asyncio.ensure_future(coro))
    conn = _make_conn(account_info=_account_info(), server=server, connection_id=27)

    async def slow_start(req):
        # Simulate disconnect arriving before the engine replies to start
        CProfileCommands.release_profiler(conn)
        return {'body': {'status': 'started'}}

    control.task._send_data = AsyncMock(side_effect=slow_start)
    await CProfileCommands.on_rrext_cprofile_start(conn, {'arguments': {'target': TARGET}})
    assert len(bg_tasks) == 1
    control.task._send_data = AsyncMock(return_value={'body': {'status': 'released'}})
    await asyncio.gather(*bg_tasks)

    control.task._send_data.assert_awaited_once()
    assert control.task._send_data.await_args.args[0]['arguments'] == {'_owner': 'task:27', '_release': True}


@pytest.mark.asyncio
async def test_detached_proxied_session_outlives_disconnect_and_can_be_stopped_by_another_conn(monkeypatch):
    """CLI `profile start --token` uses detached=True so separate invocations can inspect and stop it."""
    from ai.common.cprofile_manager import CProfileManager
    from ai.modules.data import data_conn as data_conn_mod

    local_profiler = CProfileManager()
    monkeypatch.setattr(data_conn_mod, 'profiler', local_profiler)

    dc = data_conn_mod.DataConn.__new__(data_conn_mod.DataConn)
    dc.build_response = MagicMock(side_effect=lambda req, body=None: {'type': 'response', 'body': body})

    async def route_to_dataconn(req):
        cmd = req['command']
        handler = getattr(data_conn_mod.DataConn, f'on_{cmd}')
        return await handler(dc, req)

    control = _running_control()
    control.task._send_data = AsyncMock(side_effect=route_to_dataconn)
    server = _server_for(control)
    server._in_background = MagicMock()

    try:
        # Invocation 1: profile start --token (detached=True), then disconnects
        conn_start = _make_conn(account_info=_account_info(), server=server, connection_id=101)
        started = (
            await CProfileCommands.on_rrext_cprofile_start(
                conn_start,
                {
                    'command': 'rrext_cprofile_start',
                    'arguments': {'target': TARGET, 'session': 'ts-cli', 'detached': True},
                },
            )
        )['body']
        assert started['status'] == 'started'
        assert started['owner'].startswith('data:')

        CProfileCommands.release_profiler(conn_start)
        server._in_background.assert_not_called()

        # Invocation 2: profile status --token on a brand new connection
        conn_status = _make_conn(account_info=_account_info(), server=server, connection_id=102)
        status = (
            await CProfileCommands.on_rrext_cprofile_status(
                conn_status,
                {'command': 'rrext_cprofile_status', 'arguments': {'target': TARGET}},
            )
        )['body']
        assert status['active'] is True
        assert status['session'] == 'ts-cli'
        assert status['owned'] is True
        assert 'detached_owned' not in status

        # Invocation 3: profile stop --token on a third connection
        conn_stop = _make_conn(account_info=_account_info(), server=server, connection_id=103)
        stopped = (
            await CProfileCommands.on_rrext_cprofile_stop(
                conn_stop,
                {'command': 'rrext_cprofile_stop', 'arguments': {'target': TARGET}},
            )
        )['body']
        assert stopped['status'] == 'completed'
        assert stopped['session'] == 'ts-cli'
    finally:
        local_profiler.release(f'data:{id(dc)}')


@pytest.mark.asyncio
async def test_control_move_retains_previous_engine_for_disconnect_release():
    """Starting profiling after a control moves to a new engine still releases the old draining engine."""
    import asyncio

    control_1 = _running_control()
    control_2 = _running_control()
    current = {'control': control_1}
    server = MagicMock()
    server.control_by_id = MagicMock(side_effect=lambda *_args, **_kw: current['control'])
    server.ensure_engine = AsyncMock(side_effect=lambda ctrl, **_kw: ctrl.task)
    bg_tasks = []
    server._in_background = lambda coro, _what: bg_tasks.append(asyncio.ensure_future(coro))
    conn = _make_conn(account_info=_account_info(), server=server, connection_id=41)

    await CProfileCommands.on_rrext_cprofile_start(conn, {'arguments': {'target': TARGET}})
    current['control'] = control_2
    await CProfileCommands.on_rrext_cprofile_start(conn, {'arguments': {'target': TARGET}})

    control_1.task._send_data.reset_mock()
    control_2.task._send_data.reset_mock()

    CProfileCommands.release_profiler(conn)
    assert len(bg_tasks) == 2
    await asyncio.gather(*bg_tasks)

    control_1.task._send_data.assert_awaited_once()
    control_2.task._send_data.assert_awaited_once()
    assert control_1.task._send_data.await_args.args[0]['arguments'] == {'_owner': 'task:41', '_release': True}
    assert control_2.task._send_data.await_args.args[0]['arguments'] == {'_owner': 'task:41', '_release': True}


@pytest.mark.asyncio
async def test_stale_stop_completion_does_not_untrack_newer_start():
    """A stop whose reply suspends while a newer start runs must not untrack the newer session."""
    import asyncio

    control = _running_control()
    server = _server_for(control)
    bg_tasks = []
    server._in_background = lambda coro, _what: bg_tasks.append(asyncio.ensure_future(coro))
    conn = _make_conn(account_info=_account_info(), server=server, connection_id=42)

    stop_entered = asyncio.Event()
    release_stop = asyncio.Event()

    async def send_data(req):
        if req.get('command') == 'rrext_cprofile_stop':
            stop_entered.set()
            await release_stop.wait()
            return {'body': {'status': 'completed'}}
        return {'body': {'status': 'started'}}

    control.task._send_data = AsyncMock(side_effect=send_data)
    await CProfileCommands.on_rrext_cprofile_start(
        conn, {'command': 'rrext_cprofile_start', 'arguments': {'target': TARGET}}
    )

    stop_task = asyncio.create_task(
        CProfileCommands.on_rrext_cprofile_stop(
            conn, {'command': 'rrext_cprofile_stop', 'arguments': {'target': TARGET}}
        )
    )
    await stop_entered.wait()

    # A new start arrives before the suspended stop returns
    await CProfileCommands.on_rrext_cprofile_start(
        conn, {'command': 'rrext_cprofile_start', 'arguments': {'target': TARGET}}
    )
    release_stop.set()
    await stop_task

    control.task._send_data = AsyncMock(return_value={'body': {'status': 'released'}})
    CProfileCommands.release_profiler(conn)
    assert len(bg_tasks) == 1
    await asyncio.gather(*bg_tasks)
    control.task._send_data.assert_awaited_once()
    assert control.task._send_data.await_args.args[0]['arguments'] == {'_owner': 'task:42', '_release': True}


@pytest.mark.asyncio
async def test_failed_disconnect_release_is_recovered_on_next_proxied_command(monkeypatch):
    """When disconnect release fails transiently, the abandoned owner is drained on the next command."""
    import asyncio

    from ai.modules.task.commands import cmd_cprofile as cmd_cprofile_mod

    monkeypatch.setattr(cmd_cprofile_mod, '_PROXIED_RELEASE_RETRY_DELAYS', ())

    control = _running_control()
    server = _server_for(control)
    bg_tasks = []
    server._in_background = lambda coro, _what: bg_tasks.append(asyncio.ensure_future(coro))

    conn_a = _make_conn(account_info=_account_info(), server=server, connection_id=51)
    await CProfileCommands.on_rrext_cprofile_start(
        conn_a, {'command': 'rrext_cprofile_start', 'arguments': {'target': TARGET}}
    )

    # Disconnect release fails
    control.task._send_data = AsyncMock(side_effect=RuntimeError('pipe temporarily busy'))
    CProfileCommands.release_profiler(conn_a)
    assert len(bg_tasks) == 1
    await asyncio.gather(*bg_tasks)
    assert 'task:51' in control.task.abandoned_profile_owners

    # Next connection recovers the abandoned release before forwarding its own start
    calls = []

    async def healthy_send(req):
        calls.append(req)
        if req['arguments'].get('_release'):
            return {'body': {'status': 'released'}}
        return {'body': {'status': 'started', 'owner': req['arguments'].get('_owner')}}

    control.task._send_data = AsyncMock(side_effect=healthy_send)
    conn_b = _make_conn(account_info=_account_info(), server=server, connection_id=52)
    started = (
        await CProfileCommands.on_rrext_cprofile_start(
            conn_b, {'command': 'rrext_cprofile_start', 'arguments': {'target': TARGET}}
        )
    )['body']
    assert started['status'] == 'started'
    assert started['owner'] == 'task:52'
    assert calls[0]['command'] == 'rrext_cprofile_stop'
    assert calls[0]['arguments'] == {'_owner': 'task:51', '_release': True}
    assert calls[1]['command'] == 'rrext_cprofile_start'
    assert calls[1]['arguments']['_owner'] == 'task:52'
    assert not control.task.abandoned_profile_owners


@pytest.mark.asyncio
async def test_failed_start_send_keeps_tracking_so_disconnect_still_releases():
    """If a non-detached start raises after reaching the engine, disconnect still sends idempotent release."""
    import asyncio

    control = _running_control()
    control.task._send_data = AsyncMock(side_effect=RuntimeError('reply lost'))
    server = _server_for(control)
    bg_tasks = []
    server._in_background = lambda coro, _what: bg_tasks.append(asyncio.ensure_future(coro))
    conn = _make_conn(account_info=_account_info(), server=server, connection_id=61)

    with pytest.raises(RuntimeError, match='reply lost'):
        await CProfileCommands.on_rrext_cprofile_start(
            conn, {'command': 'rrext_cprofile_start', 'arguments': {'target': TARGET}}
        )

    control.task._send_data = AsyncMock(return_value={'body': {'status': 'released'}})
    CProfileCommands.release_profiler(conn)
    assert len(bg_tasks) == 1
    await asyncio.gather(*bg_tasks)
    control.task._send_data.assert_awaited_once()
    assert control.task._send_data.await_args.args[0]['arguments'] == {'_owner': 'task:61', '_release': True}


@pytest.mark.asyncio
async def test_duplicate_start_refusal_keeps_active_session_tracked_for_disconnect():
    """A rejected repeat start from the same connection must not erase disconnect tracking for the active session."""
    import asyncio

    control = _running_control()
    control.task._send_data = AsyncMock(
        side_effect=[
            {'body': {'status': 'started', 'owner': 'task:71', 'session': 'first'}},
            {'body': {'status': 'error', 'message': 'Profiling already active (owned by task:71)', 'owner': 'task:71'}},
        ]
    )
    server = _server_for(control)
    bg_tasks = []
    server._in_background = lambda coro, _what: bg_tasks.append(asyncio.ensure_future(coro))
    conn = _make_conn(account_info=_account_info(), server=server, connection_id=71)

    first = (
        await CProfileCommands.on_rrext_cprofile_start(
            conn, {'command': 'rrext_cprofile_start', 'arguments': {'target': TARGET, 'session': 'first'}}
        )
    )['body']
    assert first['status'] == 'started'

    second = (
        await CProfileCommands.on_rrext_cprofile_start(
            conn, {'command': 'rrext_cprofile_start', 'arguments': {'target': TARGET, 'session': 'second'}}
        )
    )['body']
    assert second['status'] == 'error'

    control.task._send_data = AsyncMock(return_value={'body': {'status': 'released'}})
    CProfileCommands.release_profiler(conn)
    assert len(bg_tasks) == 1
    await asyncio.gather(*bg_tasks)
    control.task._send_data.assert_awaited_once()
    assert control.task._send_data.await_args.args[0]['arguments'] == {'_owner': 'task:71', '_release': True}


@pytest.mark.asyncio
async def test_remote_release_attempts_are_bounded_by_timeout(monkeypatch):
    """Both background release retries and foreground drain time out stalled sends and keep owner pending."""
    import asyncio
    from ai.modules.task.commands import cmd_cprofile as cmd_cprofile_mod

    monkeypatch.setattr(cmd_cprofile_mod, '_PROXIED_RELEASE_RETRY_DELAYS', (0.01,))
    monkeypatch.setattr(cmd_cprofile_mod, '_PROXIED_RELEASE_TIMEOUT_SECONDS', 0.03)

    control = _running_control()
    server = _server_for(control)
    bg_tasks = []
    server._in_background = lambda coro, _what: bg_tasks.append(asyncio.ensure_future(coro))
    conn_a = _make_conn(account_info=_account_info(), server=server, connection_id=81)

    await CProfileCommands.on_rrext_cprofile_start(
        conn_a, {'command': 'rrext_cprofile_start', 'arguments': {'target': TARGET}}
    )

    # Background release: first attempt hangs, second retry succeeds
    attempts = 0

    async def hang_then_release(req):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            await asyncio.sleep(30)
        return {'body': {'status': 'released'}}

    control.task._send_data = AsyncMock(side_effect=hang_then_release)
    CProfileCommands.release_profiler(conn_a)
    assert len(bg_tasks) == 1
    await asyncio.wait_for(asyncio.gather(*bg_tasks), timeout=2.0)
    assert attempts == 2
    assert not control.task.abandoned_profile_owners

    # Foreground drain: stalled release times out, keeps owner pending, and forwards status command
    control.task.abandoned_profile_owners.add('task:82')
    calls = []

    async def hang_release_answer_status(req):
        calls.append(req['command'])
        if req['command'] == 'rrext_cprofile_stop' and req['arguments'].get('_release'):
            await asyncio.sleep(30)
        return {'body': {'active': False, 'owner': None}}

    control.task._send_data = AsyncMock(side_effect=hang_release_answer_status)
    conn_b = _make_conn(account_info=_account_info(), server=server, connection_id=83)
    res = await asyncio.wait_for(
        CProfileCommands.on_rrext_cprofile_status(
            conn_b, {'command': 'rrext_cprofile_status', 'arguments': {'target': TARGET}}
        ),
        timeout=2.0,
    )
    assert res['body']['active'] is False
    assert calls == ['rrext_cprofile_stop', 'rrext_cprofile_status']
    assert 'task:82' in control.task.abandoned_profile_owners


@pytest.mark.asyncio
async def test_replacement_data_link_does_not_claim_detached_ownership_of_old_link(monkeypatch):
    """Status on a replacement DataConn link reports owned=False for a detached session owned by an older link."""
    from ai.common.cprofile_manager import CProfileManager
    from ai.modules.data import data_conn as data_conn_mod

    local_profiler = CProfileManager()
    monkeypatch.setattr(data_conn_mod, 'profiler', local_profiler)

    old_dc = data_conn_mod.DataConn.__new__(data_conn_mod.DataConn)
    old_dc.build_response = MagicMock(side_effect=lambda req, body=None: {'type': 'response', 'body': body})
    new_dc = data_conn_mod.DataConn.__new__(data_conn_mod.DataConn)
    new_dc.build_response = MagicMock(side_effect=lambda req, body=None: {'type': 'response', 'body': body})

    active_dc = {'dc': old_dc}

    async def route_to_active_dc(req):
        handler = getattr(data_conn_mod.DataConn, f'on_{req["command"]}')
        return await handler(active_dc['dc'], req)

    control = _running_control()
    control.task._send_data = AsyncMock(side_effect=route_to_active_dc)
    server = _server_for(control)
    conn = _make_conn(account_info=_account_info(), server=server, connection_id=91)

    try:
        started = (
            await CProfileCommands.on_rrext_cprofile_start(
                conn,
                {
                    'command': 'rrext_cprofile_start',
                    'arguments': {'target': TARGET, 'detached': True, 'session': 'old-link'},
                },
            )
        )['body']
        assert started['status'] == 'started'

        # Owning link reports owned=True
        st_old = (
            await CProfileCommands.on_rrext_cprofile_status(
                conn, {'command': 'rrext_cprofile_status', 'arguments': {'target': TARGET}}
            )
        )['body']
        assert st_old['owned'] is True

        # Replacement link cannot stop the old link's session and must report owned=False
        active_dc['dc'] = new_dc
        st_new = (
            await CProfileCommands.on_rrext_cprofile_status(
                conn, {'command': 'rrext_cprofile_status', 'arguments': {'target': TARGET}}
            )
        )['body']
        assert st_new['active'] is True
        assert st_new['owned'] is False

        stop_new = (
            await CProfileCommands.on_rrext_cprofile_stop(
                conn, {'command': 'rrext_cprofile_stop', 'arguments': {'target': TARGET}}
            )
        )['body']
        assert stop_new['status'] == 'error'
    finally:
        local_profiler.release(f'data:{id(old_dc)}')


@pytest.mark.asyncio
async def test_stop_with_session_rejects_mismatched_active_session(monkeypatch):
    """Timed stops carrying expected session must not stop a newer replacement session."""
    from ai.common.cprofile_manager import CProfileManager
    from ai.modules.data import data_conn as data_conn_mod

    local_profiler = CProfileManager()
    monkeypatch.setattr(data_conn_mod, 'profiler', local_profiler)

    dc = data_conn_mod.DataConn.__new__(data_conn_mod.DataConn)
    dc.build_response = MagicMock(side_effect=lambda req, body=None: {'type': 'response', 'body': body})

    async def route_to_dc(req):
        handler = getattr(data_conn_mod.DataConn, f'on_{req["command"]}')
        return await handler(dc, req)

    control = _running_control()
    control.task._send_data = AsyncMock(side_effect=route_to_dc)
    server = _server_for(control)
    conn = _make_conn(account_info=_account_info(), server=server, connection_id=95)

    try:
        started_b = (
            await CProfileCommands.on_rrext_cprofile_start(
                conn,
                {
                    'command': 'rrext_cprofile_start',
                    'arguments': {'target': TARGET, 'detached': True, 'session': 'sess-B'},
                },
            )
        )['body']
        assert started_b['status'] == 'started'

        # Delayed stop from sess-A must be refused
        refused = (
            await CProfileCommands.on_rrext_cprofile_stop(
                conn, {'command': 'rrext_cprofile_stop', 'arguments': {'target': TARGET, 'session': 'sess-A'}}
            )
        )['body']
        assert refused['status'] == 'error'
        assert local_profiler.status()['active'] is True
        assert local_profiler.status()['session'] == 'sess-B'

        # Matching session stops cleanly
        stopped = (
            await CProfileCommands.on_rrext_cprofile_stop(
                conn, {'command': 'rrext_cprofile_stop', 'arguments': {'target': TARGET, 'session': 'sess-B'}}
            )
        )['body']
        assert stopped['status'] == 'completed'
        assert stopped['session'] == 'sess-B'
    finally:
        local_profiler.release(f'data:{id(dc)}')
