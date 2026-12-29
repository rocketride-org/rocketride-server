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
suite pins closed). Direct mode (no target) targets the shared server
process, so it also requires ``sys.admin`` or ``internal``.

The profiler gate (plan 7.5): an engine profile is engine-level signal, so a
caller other than ``sys.admin``/``internal`` may profile only a private engine
whose key names them. The target is a control id, re-checked against the
caller (plan section 1).

Same harness conventions as the sibling suites: __init__ bypassed via
``__new__``; ``_server``/``_account_info`` seeded; DAP helpers mocked.
"""

from __future__ import annotations

import asyncio
import threading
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


def _account_info(*, sys_permissions=None):
    """AccountInfo-shaped stub for an apikey session."""
    return SimpleNamespace(
        userId='user-1',
        auth='ak_x',
        userToken='token-user-1',
        devTeam='team-1',
        organization={'id': 'org-1', 'teams': [{'id': 'team-1', 'permissions': ['task.control']}]},
        sysPermissions=list(sys_permissions) if sys_permissions is not None else [],
    )


def _make_engine(
    *,
    engine_key='hash-1:user-1',
    shared=False,
    holds=None,
    send_return=None,
    send_side_effect=None,
):
    """Build a real TaskEngine with stubbed _send_data and wait_for_running."""
    from ai.modules.task.task_engine import EngineState, TaskEngine

    engine = TaskEngine.__new__(TaskEngine)
    engine.engine_key = engine_key
    engine.shared = shared
    engine.state = EngineState.RUNNING
    engine._holds = {k: True for k in (holds if holds is not None else [TARGET])}
    engine._reset_profiler_state()
    # Nobody profiles it yet (TaskEngine.profiling)
    engine.profiling = None
    engine.debug_message = MagicMock()
    engine.wait_for_running = AsyncMock()
    if send_side_effect is not None:
        engine._send_data = AsyncMock(side_effect=send_side_effect)
    else:
        engine._send_data = AsyncMock(
            return_value=send_return if send_return is not None else {'body': {'status': 'started'}}
        )
    return engine


def _running_control(*, rung='me', owner_id='user-1', engine_key='hash-1:user-1', shared=False, holds=None):
    """TaskControl stub whose task is a real TaskEngine with stubbed _send_data."""
    task = _make_engine(engine_key=engine_key, shared=shared, holds=holds)
    return SimpleNamespace(
        key=TARGET,
        teamId='team-1',
        rung=rung,
        owner_id=owner_id,
        task=task,
        profile_engine=None,
        # No restart moved its spec to another engine
        moved_to=None,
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
async def test_proxy_settles_a_released_control_once_its_request_ends():
    """The ended request may have been the last open on a control its creator released: it settles then."""
    control = _running_control()
    server = _server_for(control)
    conn = _make_conn(account_info=_account_info(), server=server)

    await CProfileCommands.on_rrext_cprofile_status(conn, {'arguments': {'target': TARGET}})

    server.settle_drains_soon.assert_called_once_with(control)


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', [TimeoutError('silent'), RuntimeError('send failed')], ids=['wait', 'send'])
async def test_proxy_settles_a_released_control_when_its_request_fails(monkeypatch, failure):
    """A failed wait for running or a failed send still ends the request and settles; the failure is raised as is."""
    control = _running_control()
    server = _server_for(control)
    conn = _make_conn(account_info=_account_info(), server=server)
    if isinstance(failure, TimeoutError):
        monkeypatch.setattr(cmd_cprofile, 'wait_running', AsyncMock(side_effect=failure))
    else:
        control.task._send_data = AsyncMock(side_effect=failure)

    with pytest.raises(type(failure)) as err:
        await CProfileCommands.on_rrext_cprofile_status(conn, {'arguments': {'target': TARGET}})

    assert err.value is failure
    control.end_request.assert_called_once_with()
    server.settle_drains_soon.assert_called_once_with(control)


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
        {'rung': 'me', 'owner_id': 'user-1', 'engine_key': 'hash-1', 'shared': True},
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
@pytest.mark.parametrize(
    'shape',
    [
        {'rung': 'me', 'owner_id': 'user-1', 'engine_key': 'hash-1+0123456789ab:user-1'},
        {'rung': 'me', 'owner_id': 'user-1', 'engine_key': 'hash-1:user-1'},
        {'rung': 'public', 'owner_id': 'user-1', 'engine_key': 'hash-1~' + 'a' * 32 + ':user-1'},
        {'rung': 'team', 'owner_id': 'team-1', 'engine_key': 'hash-1+0123456789ab:user-1'},
    ],
    ids=['isolated-spec', 'private-me', 'self-driven-public', 'isolated-team'],
)
async def test_a_user_may_profile_a_private_engine_whose_key_names_them(shape):
    """A plain user profiles any private engine keyed by them: their isolated run's, their own scan's."""
    control = _running_control(**shape)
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
        {'rung': 'org', 'owner_id': 'org-1', 'engine_key': 'hash-1~' + 'a' * 32 + ':org-1'},
        {'rung': 'me', 'owner_id': 'user-1', 'engine_key': 'hash-1', 'shared': True},
        {'rung': 'me', 'owner_id': 'user-1', 'engine_key': 'hash-1:user-2'},
    ],
    ids=['team', 'org', 'shared-engine', 'another-owners-engine'],
)
async def test_a_plain_user_is_refused_anything_but_a_private_engine(shape):
    """A team's or an org's engine, a shared engine and another user's are refused before anything reaches it."""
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
    restarted = _make_engine()
    server = _server_for(control)
    server.ensure_engine = AsyncMock(return_value=restarted)
    conn = _make_conn(account_info=_account_info(), server=server)

    await CProfileCommands.on_rrext_cprofile_start(conn, {'arguments': {'target': TARGET}})

    restarted._send_data.assert_awaited_once()
    control.task._send_data.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_control_moved_to_a_shared_engine_is_refused_before_it_starts():
    """A restart moved the spec off the caller's private engine onto a shared one: refused before the start."""
    control = _running_control()
    control.moved_to = SimpleNamespace(key='hash-2', shared=True)
    shared = SimpleNamespace(
        wait_for_running=AsyncMock(),
        _send_data=AsyncMock(return_value={'body': {'status': 'started'}}),
        engine_key='hash-2',
        shared=True,
        profiling=None,
    )
    server = _server_for(control)
    server.ensure_engine = AsyncMock(return_value=shared)
    conn = _make_conn(account_info=_account_info(), server=server)

    with pytest.raises(PermissionError, match='Profiling requires a private engine or sys.admin'):
        await CProfileCommands.on_rrext_cprofile_start(conn, {'arguments': {'target': TARGET}})

    server.ensure_engine.assert_not_awaited()
    shared._send_data.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'engine',
    [{'engine_key': 'hash-2', 'shared': True}, {'engine_key': 'hash-2:user-2', 'shared': False}],
    ids=['shared', 'another-owners'],
)
async def test_the_engine_the_request_is_forwarded_to_is_the_one_judged(engine):
    """The start hands back another engine than the one judged first (a restart during its waits): judged again, refused."""
    control = _running_control()
    started = SimpleNamespace(
        wait_for_running=AsyncMock(),
        _send_data=AsyncMock(return_value={'body': {'status': 'started'}}),
        profiling=None,
        **engine,
    )
    server = _server_for(control)
    server.ensure_engine = AsyncMock(return_value=started)
    conn = _make_conn(account_info=_account_info(), server=server)

    with pytest.raises(PermissionError, match='Profiling requires a private engine or sys.admin'):
        await CProfileCommands.on_rrext_cprofile_start(conn, {'arguments': {'target': TARGET}})

    started._send_data.assert_not_awaited()
    started.wait_for_running.assert_not_awaited()
    control.begin_request.assert_not_called()
    assert started.profiling is None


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
    # Status adds whether this caller can stop the session (``owned``) to the process's own answer
    assert {k: v for k, v in response['body'].items() if k != 'owned'} == {'status': 'started', 'owner': 'model:1'}
    # A registered name is no control: nothing is looked up, no engine is touched
    server.control_by_id.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize('active', [True, False], ids=['active', 'idle'])
async def test_a_registered_process_status_says_owned_exactly_while_it_is_active(process_proxy, active):
    """A registered process's session stops for any operator, as an engine's does: owned is active."""
    process_proxy.return_value = {'active': active, 'owner': 'model:1', 'session': 's' if active else None}
    account = _account_info(sys_permissions=['sys.admin'])
    conn = _make_conn(account_info=account)

    response = await CProfileCommands.on_rrext_cprofile_status(conn, {'arguments': {'target': PROCESS}})

    assert response['body']['owned'] is active
    assert response['body']['owner'] == 'model:1'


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
# The engine's record of who profiles it
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_started_session_is_recorded_on_the_engine_and_a_refused_one_is_not():
    """A start the engine answered 'started' records who opened the session; one it refused records nothing."""
    control = _running_control()
    conn = _make_conn(account_info=_account_info(), server=_server_for(control))

    await CProfileCommands.on_rrext_cprofile_start(conn, {'arguments': {'target': TARGET}})
    assert control.task.profiling == 'user-1'

    other = _running_control()
    other.task._send_data = AsyncMock(return_value={'body': {'status': 'error', 'message': 'already active'}})
    await CProfileCommands.on_rrext_cprofile_start(
        _make_conn(account_info=_account_info(), server=_server_for(other)), {'arguments': {'target': TARGET}}
    )
    assert other.task.profiling is None


@pytest.mark.asyncio
@pytest.mark.parametrize('fails', [False, True], ids=['answered', 'failed'])
async def test_a_stop_from_any_connection_ends_the_engines_session(fails):
    """A stop on the control ends the engine's session, from another connection too, also when it failed on the way."""
    control = _running_control()
    control.task.profiling = 'user-1'
    if fails:
        control.task._send_data = AsyncMock(side_effect=RuntimeError('Task is terminating'))
    conn = _make_conn(account_info=_account_info(), server=_server_for(control), connection_id=8)

    if fails:
        with pytest.raises(RuntimeError):
            await CProfileCommands.on_rrext_cprofile_stop(conn, {'arguments': {'target': TARGET}})
    else:
        await CProfileCommands.on_rrext_cprofile_stop(conn, {'arguments': {'target': TARGET}})

    assert control.task.profiling is None


@pytest.mark.asyncio
async def test_a_stop_refused_because_another_control_holds_the_session_leaves_the_record():
    """A stop the engine refused naming another control's session keeps who profiles it, so the run stays watched."""
    control = _running_control()
    control.task.profiling = 'user-1'
    control.task._send_data = AsyncMock(
        return_value={
            'body': {
                'status': 'error',
                'message': 'Session owned by control:other, not control:mine',
                'owner': 'control:other',
            }
        }
    )
    conn = _make_conn(account_info=_account_info(), server=_server_for(control), connection_id=8)

    resp = await CProfileCommands.on_rrext_cprofile_stop(conn, {'arguments': {'target': TARGET}})

    assert resp['body']['owner'] == 'control:other'
    assert control.task.profiling == 'user-1'


@pytest.mark.asyncio
async def test_a_stop_error_naming_no_owner_ends_the_record():
    """An error without ``owner`` (no session open) is not a refusal: nobody profiles the engine after it."""
    control = _running_control()
    control.task.profiling = 'user-1'
    control.task._send_data = AsyncMock(
        return_value={'body': {'status': 'error', 'message': 'No active profiling session'}}
    )
    conn = _make_conn(account_info=_account_info(), server=_server_for(control))

    await CProfileCommands.on_rrext_cprofile_stop(conn, {'arguments': {'target': TARGET}})

    assert control.task.profiling is None


@pytest.mark.asyncio
async def test_releasing_the_confirmed_session_clears_who_profiles_the_engine():
    """release_profiler on the control whose session is confirmed sets ``profiling`` to None."""
    engine = _make_engine(holds=['ctrl-a', 'ctrl-b'], send_return={'body': {'status': 'released'}})
    gen, _ = engine.claim_profiler('ctrl-a')
    assert engine.confirm_profiler('ctrl-a', gen)
    engine.profiling = 'user-1'

    assert await engine.release_profiler('ctrl-a') is True

    assert engine.profiling is None


@pytest.mark.asyncio
async def test_releasing_another_control_leaves_who_profiles_the_engine():
    """release_profiler on a control that does not hold the confirmed session leaves ``profiling`` alone."""
    engine = _make_engine(holds=['ctrl-a', 'ctrl-b'], send_return={'body': {'status': 'released'}})
    gen, _ = engine.claim_profiler('ctrl-a')
    assert engine.confirm_profiler('ctrl-a', gen)
    engine.profiling = 'user-1'

    # ctrl-b has only a provisional claim, and ctrl-c none (a forced release)
    engine.claim_profiler('ctrl-b')
    assert await engine.release_profiler('ctrl-b') is True
    assert await engine.release_profiler('ctrl-c', force=True) is True

    assert engine.profiling == 'user-1'
    assert 'ctrl-a' in engine._profile_confirmed


def test_a_closing_connection_ends_only_the_servers_own_session_and_tells_no_engine(monkeypatch):
    """A session on an engine outlives the connection that opened it: the close releases the server process's alone."""
    released = []
    monkeypatch.setattr(cmd_cprofile.profiler, 'release', lambda owner: released.append(owner))
    engine = _running_control().task
    engine.profiling = 'user-1'
    server = MagicMock()
    conn = _make_conn(account_info=_account_info(), server=server)

    CProfileCommands.release_profiler(conn)

    assert released == ['task:7'] and engine.profiling == 'user-1'
    engine._send_data.assert_not_awaited()


# ---------------------------------------------------------------------------
# Direct mode: server process requires sys.admin or internal
# ---------------------------------------------------------------------------

_DIRECT_HANDLERS = [
    (CProfileCommands.on_rrext_cprofile_start, 'start'),
    (CProfileCommands.on_rrext_cprofile_stop, 'stop'),
    (CProfileCommands.on_rrext_cprofile_status, 'status'),
    (CProfileCommands.on_rrext_cprofile_report, 'report'),
    (CProfileCommands.on_rrext_cprofile_report_tree, 'report_tree'),
    (CProfileCommands.on_rrext_cprofile_threads, 'threads'),
]


@pytest.mark.asyncio
@pytest.mark.parametrize('handler, method_name', _DIRECT_HANDLERS)
@pytest.mark.parametrize('arguments', [{}, {'target': None}, {'target': ''}], ids=['omitted', 'none', 'empty'])
async def test_direct_mode_refuses_non_operator(monkeypatch, handler, method_name, arguments):
    """Without sys.admin / internal, every direct-mode handler refuses before touching the profiler."""
    mock_fn = MagicMock()
    monkeypatch.setattr(cmd_cprofile.profiler, method_name, mock_fn)
    server = MagicMock()
    conn = _make_conn(account_info=_account_info(), server=server)

    with pytest.raises(PermissionError, match='Profiling requires a private engine or sys.admin') as refused:
        await handler(conn, {'arguments': arguments})

    assert refused.value.required == 'private engine or sys.admin'
    mock_fn.assert_not_called()
    server.control_by_id.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize('sys_permissions', [['sys.admin'], ['internal']])
@pytest.mark.parametrize('handler, method_name', _DIRECT_HANDLERS)
async def test_direct_mode_allows_operators(monkeypatch, sys_permissions, handler, method_name):
    """sys.admin and internal may run every direct-mode handler against the server process."""
    mock_fn = MagicMock(return_value={'ok': method_name})
    monkeypatch.setattr(cmd_cprofile.profiler, method_name, mock_fn)
    server = MagicMock()
    conn = _make_conn(account_info=_account_info(sys_permissions=sys_permissions), server=server)

    response = await handler(conn, {'arguments': {}})

    # Status adds whether this caller can stop the session (``owned``) to the profiler's own answer
    assert {k: v for k, v in response['body'].items() if k != 'owned'} == {'ok': method_name}
    mock_fn.assert_called_once()
    server.control_by_id.assert_not_called()


@pytest.mark.asyncio
async def test_direct_mode_does_not_touch_task_lookup():
    """Without a target, an operator runs the local profiler and no task lookup happens."""
    server = MagicMock()
    conn = _make_conn(account_info=_account_info(sys_permissions=['sys.admin']), server=server)

    response = await CProfileCommands.on_rrext_cprofile_status(conn, {'arguments': {}})

    server.control_by_id.assert_not_called()
    assert 'active' in (response['body'] or {})


@pytest.mark.asyncio
async def test_direct_threads_checks_permission_and_lists():
    """The new verb is gated like the others and answers from the local profiler."""
    conn = _make_conn(account_info=_account_info(sys_permissions=['sys.admin']))

    response = await CProfileCommands.on_rrext_cprofile_threads(conn, {'arguments': {}})

    conn.verify_permission.assert_called_once_with('task.control')
    assert 'threads' in (response['body'] or {})


@pytest.mark.asyncio
@pytest.mark.parametrize('arguments, expected', [({}, None), ({'thread': 0}, 0), ({'thread': 3}, 3)])
async def test_direct_report_tree_forwards_the_thread(monkeypatch, arguments, expected):
    """The thread argument reaches the profiler as sent, 0 included, else None."""
    report_tree = MagicMock(return_value={'tree': None})
    monkeypatch.setattr(cmd_cprofile.profiler, 'report_tree', report_tree)
    conn = _make_conn(account_info=_account_info(sys_permissions=['sys.admin']))

    await CProfileCommands.on_rrext_cprofile_report_tree(conn, {'arguments': arguments})

    assert report_tree.call_args.kwargs['thread'] == expected


# ---------------------------------------------------------------------------
# Control-scoped ownership & release on hold drop (R14-C04-04-b1), proxied session ownership (R14-C10-09-b3)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_proxy_start_and_stop_stamp_control_owner_and_track_state():
    """Proxy start/stop overwrite _owner with control:<key>, track claims, and retire them on completed stop."""
    control = _running_control()
    server = _server_for(control)
    conn = _make_conn(account_info=_account_info(), server=server)

    await CProfileCommands.on_rrext_cprofile_start(
        conn, {'arguments': {'target': TARGET, 'session': 's', '_owner': 'spoof'}}
    )
    sent_start = control.task._send_data.await_args.args[0]
    assert sent_start['arguments']['_owner'] == f'control:{TARGET}'
    assert TARGET in control.task._profile_claims
    assert TARGET in control.task._profile_confirmed
    assert control.profile_engine is control.task

    control.task._send_data.return_value = {'body': {'status': 'completed'}}
    await CProfileCommands.on_rrext_cprofile_stop(conn, {'arguments': {'target': TARGET}})
    sent_stop = control.task._send_data.await_args.args[0]
    assert sent_stop['arguments']['_owner'] == f'control:{TARGET}'
    assert TARGET not in control.task._profile_claims
    assert TARGET not in control.task._profile_confirmed
    assert control.profile_engine is None


@pytest.mark.asyncio
async def test_proxy_start_refuses_when_hold_dropped_before_send():
    """If the hold is gone before _send_data, start refuses without invoking the engine."""
    control = _running_control(holds=[])
    server = _server_for(control)
    conn = _make_conn(account_info=_account_info(), server=server)

    with pytest.raises(PermissionError, match='Access denied'):
        await CProfileCommands.on_rrext_cprofile_start(
            conn, {'command': 'rrext_cprofile_start', 'arguments': {'target': TARGET}}
        )

    control.task._send_data.assert_not_awaited()


@pytest.mark.asyncio
async def test_proxy_start_releases_and_refuses_if_hold_dropped_mid_flight():
    """If the hold drops while start is in flight, the proxy re-reads snapshot holds, releases, and refuses."""
    control = _running_control()
    task = control.task
    sent = []

    async def drop_hold_during_send(req):
        sent.append(req['command'])
        if req['command'] == 'rrext_cprofile_start':
            task._holds.pop(TARGET, None)
            return {'body': {'status': 'started'}}
        return {'body': {'status': 'released'}}

    task._send_data = AsyncMock(side_effect=drop_hold_during_send)
    server = _server_for(control)
    conn = _make_conn(account_info=_account_info(), server=server)

    with pytest.raises(PermissionError, match='Access denied'):
        await CProfileCommands.on_rrext_cprofile_start(
            conn, {'command': 'rrext_cprofile_start', 'arguments': {'target': TARGET}}
        )

    assert sent == ['rrext_cprofile_start', 'rrext_cprofile_release']
    assert control.profile_engine is None
    assert TARGET not in task._profile_claims


@pytest.mark.asyncio
async def test_proxy_start_releases_on_send_exception_if_hold_dropped_mid_flight():
    """If the hold drops and _send_data raises, the post-await except branch re-reads snapshot holds and releases."""
    control = _running_control()
    task = control.task
    sent = []

    async def drop_and_fail(req):
        sent.append(req['command'])
        if req['command'] == 'rrext_cprofile_start':
            task._holds.pop(TARGET, None)
            raise RuntimeError('transient send error')
        return {'body': {'status': 'released'}}

    task._send_data = AsyncMock(side_effect=drop_and_fail)
    server = _server_for(control)
    conn = _make_conn(account_info=_account_info(), server=server)

    with pytest.raises(RuntimeError, match='transient send error'):
        await CProfileCommands.on_rrext_cprofile_start(
            conn, {'command': 'rrext_cprofile_start', 'arguments': {'target': TARGET}}
        )

    assert sent == ['rrext_cprofile_start', 'rrext_cprofile_release']


@pytest.mark.asyncio
async def test_unconfirmed_profiler_release_is_retried_before_surviving_control_starts():
    """A failed bounded release stays queued on TaskEngine and flushes before a surviving control starts."""
    sent = []

    async def flaky_send(frame):
        sent.append(frame)
        if len(sent) == 1:
            raise TimeoutError('data channel busy')
        return {'body': {'status': 'started' if frame['command'] == 'rrext_cprofile_start' else 'released'}}

    engine = _make_engine(engine_key='shared-key', shared=True, holds=['ctrl-a', 'ctrl-b'], send_side_effect=flaky_send)
    engine.claim_profiler('ctrl-a')

    # Control A drops its hold and bounded release fails transiently
    engine._holds.pop('ctrl-a')
    assert await engine.release_profiler('ctrl-a') is False
    assert 'ctrl-a' in engine._pending_profile_releases

    # Surviving Control B starts profiling: pending release for ctrl-a flushes first, then start proceeds
    control_b = _running_control()
    control_b.key = 'ctrl-b'
    control_b.task = engine
    server = _server_for(control_b)
    acct = _account_info()
    acct.sysPermissions = ['sys.admin']
    conn = _make_conn(account_info=acct, server=server)

    resp = await CProfileCommands.on_rrext_cprofile_start(
        conn, {'command': 'rrext_cprofile_start', 'arguments': {'target': TARGET, 'session': 'b'}}
    )
    assert resp['body']['status'] == 'started'
    assert 'ctrl-a' not in engine._pending_profile_releases
    assert [f['command'] for f in sent] == [
        'rrext_cprofile_release',
        'rrext_cprofile_release',
        'rrext_cprofile_start',
    ]
    assert sent[1]['arguments']['_owner'] == 'control:ctrl-a'
    assert sent[2]['arguments']['_owner'] == 'control:ctrl-b'


@pytest.mark.asyncio
async def test_in_flight_profiler_release_waits_and_does_not_clear_newer_claim():
    """A new start waits for an in-flight release, and an older release cannot discard a newer profiler claim."""
    import asyncio

    release_started = asyncio.Event()
    finish_release = asyncio.Event()
    sent = []

    async def gated_send(frame):
        sent.append(frame['command'])
        if frame['command'] == 'rrext_cprofile_release' and len(sent) == 1:
            release_started.set()
            await finish_release.wait()
            return {'body': {'status': 'released'}}
        return {'body': {'status': 'started'}}

    engine = _make_engine(engine_key='shared-key', shared=True, holds=['ctrl-a'], send_side_effect=gated_send)
    engine.claim_profiler('ctrl-a')

    # An older release is still in flight when ctrl-a rejoins and starts profiling again.
    old_release = asyncio.create_task(engine.release_profiler('ctrl-a'))
    await asyncio.wait_for(release_started.wait(), timeout=2)

    control_a = _running_control()
    control_a.key = 'ctrl-a'
    control_a.task = engine
    server = _server_for(control_a)
    acct = _account_info()
    acct.sysPermissions = ['sys.admin']
    conn = _make_conn(account_info=acct, server=server)

    start_task = asyncio.create_task(
        CProfileCommands.on_rrext_cprofile_start(
            conn, {'command': 'rrext_cprofile_start', 'arguments': {'target': TARGET, 'session': 's2'}}
        )
    )
    await asyncio.sleep(0)
    assert sent == ['rrext_cprofile_release']

    finish_release.set()
    assert await old_release is True
    resp = await asyncio.wait_for(start_task, timeout=2)
    assert resp['body']['status'] == 'started'
    assert sent == ['rrext_cprofile_release', 'rrext_cprofile_start']
    assert 'ctrl-a' in engine._profile_claims

    # Even if an older release overlaps directly with a newer claim_profiler, completing or failing it preserves the claim.
    overlap_started = asyncio.Event()
    overlap_finish = asyncio.Event()

    async def overlapping_release(_frame):
        overlap_started.set()
        await overlap_finish.wait()
        return {'body': {'status': 'released'}}

    engine._send_data = AsyncMock(side_effect=overlapping_release)
    stale_ok = asyncio.create_task(engine.release_profiler('ctrl-a'))
    await asyncio.wait_for(overlap_started.wait(), timeout=2)
    engine.claim_profiler('ctrl-a')
    overlap_finish.set()
    assert await stale_ok is True
    assert 'ctrl-a' in engine._profile_claims
    assert 'ctrl-a' not in engine._pending_profile_releases


# ---------------------------------------------------------------------------
# Crashed engine reporting instead of silent restart (R14-C05-08-b1)


@pytest.mark.asyncio
async def test_proxy_strips_the_engine_side_owner_release_and_detached_keys_a_client_sends():
    """A client may not name the engine-side owner or ask for a release: the server names the control (R14-C04-04-b1)."""
    control = _running_control()
    server = _server_for(control)
    conn = _make_conn(account_info=_account_info(), server=server, connection_id=42)
    arguments = {'target': TARGET, 'session': 's', '_owner': 'task:1', '_release': True, 'detached': True}
    req = {'command': 'rrext_cprofile_start', 'arguments': arguments}

    await CProfileCommands.on_rrext_cprofile_start(conn, req)

    forwarded = control.task._send_data.await_args.args[0]
    assert forwarded['arguments'] == {'target': TARGET, 'session': 's', '_owner': f'control:{TARGET}'}
    # Original caller dict is untouched
    assert req['arguments']['_owner'] == 'task:1'


@pytest.mark.asyncio
async def test_proxy_status_reports_owned_as_can_stop_for_every_connection_of_the_owning_control():
    """An engine's session stops through the control that started it: every connection on that control reads owned."""
    control = _running_control()
    server = _server_for(control)
    conn_a = _make_conn(account_info=_account_info(), server=server, connection_id=11)
    conn_b = _make_conn(account_info=_account_info(), server=server, connection_id=12)

    control.task._send_data = AsyncMock(
        return_value={'body': {'active': True, 'owner': f'control:{TARGET}', 'session': 'held', 'runtime': 1.2}}
    )
    status_a = (await CProfileCommands.on_rrext_cprofile_status(conn_a, {'arguments': {'target': TARGET}}))['body']
    status_b = (await CProfileCommands.on_rrext_cprofile_status(conn_b, {'arguments': {'target': TARGET}}))['body']
    assert status_a['owned'] is True
    assert status_b['owned'] is True

    # Another control's session on the shared engine is not this control's to stop
    control.task._send_data = AsyncMock(
        return_value={'body': {'active': True, 'owner': 'control:other', 'session': 'held', 'runtime': 1.2}}
    )
    other = (await CProfileCommands.on_rrext_cprofile_status(conn_a, {'arguments': {'target': TARGET}}))['body']
    assert other['owned'] is False

    control.task._send_data = AsyncMock(return_value={'body': {'active': False, 'owner': None, 'session': None}})
    idle = (await CProfileCommands.on_rrext_cprofile_status(conn_a, {'arguments': {'target': TARGET}}))['body']
    assert idle['owned'] is False


# ---------------------------------------------------------------------------
# Engine sessions outlive the connection: stops and later CLI invocations
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'handler',
    [
        CProfileCommands.on_rrext_cprofile_stop,
        CProfileCommands.on_rrext_cprofile_status,
        CProfileCommands.on_rrext_cprofile_report,
        CProfileCommands.on_rrext_cprofile_report_tree,
        CProfileCommands.on_rrext_cprofile_threads,
    ],
)
async def test_crashed_dormant_engine_fails_non_start_profiler_calls_without_restarting(handler):
    """Non-start profiler calls fail with TASK_ENGINE_UNAVAILABLE instead of silently spawning a fresh engine."""
    from ai.modules.task.types import TaskError

    control = _running_control()
    control.dormant = True
    control.task.dormant_reason = 'crash'
    server = _server_for(control)
    conn = _make_conn(account_info=_account_info(), server=server)

    with pytest.raises(TaskError, match='crashed') as err:
        await handler(conn, {'arguments': {'target': TARGET}})

    assert err.value.code == TaskError.ENGINE_UNAVAILABLE
    server.ensure_engine.assert_not_awaited()
    control.task._send_data.assert_not_awaited()


@pytest.mark.asyncio
async def test_cprofile_start_restarts_crashed_dormant_engine_and_recovers_after_data_restart():
    """start() restarts a crashed engine; non-start calls also flag a lost active session after a data restart."""
    from ai.modules.task.types import TaskError

    control = _running_control()
    crashed_engine = control.task
    server = _server_for(control)
    conn = _make_conn(account_info=_account_info(), server=server)

    # Start an active session on engine 1.
    await CProfileCommands.on_rrext_cprofile_start(conn, {'arguments': {'target': TARGET, 'session': 's1'}})
    assert control.profile_engine is crashed_engine

    # Engine 1 crashes and another request has already replaced it with a live engine 2.
    crashed_engine.dormant_reason = 'crash'
    fresh_engine = _make_engine()
    control.task = fresh_engine

    with pytest.raises(TaskError, match='crashed') as err:
        await CProfileCommands.on_rrext_cprofile_status(conn, {'arguments': {'target': TARGET}})
    assert err.value.code == TaskError.ENGINE_UNAVAILABLE
    assert err.value.wire_fields() == {'reason': 'crash'}
    fresh_engine._send_data.assert_not_awaited()

    # Starting a new session on a crashed-dormant control calls ensure_engine and binds the fresh engine.
    control.task = crashed_engine
    control.dormant = True
    server.ensure_engine = AsyncMock(return_value=fresh_engine)
    conn.verify_team_permission = MagicMock()

    response = await CProfileCommands.on_rrext_cprofile_start(conn, {'arguments': {'target': TARGET, 'session': 's2'}})
    assert response['body'] == {'status': 'started'}
    server.ensure_engine.assert_awaited_once()
    assert control.profile_engine is fresh_engine

    # Stopping the active session clears profile_engine.
    control.task = fresh_engine
    control.dormant = False
    fresh_engine._send_data.return_value = {'body': {'status': 'completed'}}
    await CProfileCommands.on_rrext_cprofile_stop(conn, {'arguments': {'target': TARGET}})
    assert control.profile_engine is None


@pytest.mark.asyncio
async def test_cancelled_profiler_release_remains_pending_for_next_start_retry():
    """Cancelling release_profiler while waiting to send records the owner in _pending_profile_releases for retry."""
    import asyncio

    started = asyncio.Event()
    calls = []

    async def send_data(frame):
        calls.append(frame)
        if len(calls) == 1:
            started.set()
            await asyncio.Future()
        return {'body': {'status': 'released'}}

    engine = _make_engine(engine_key='shared-key', shared=True, holds=['ctrl-b'], send_side_effect=send_data)
    engine.claim_profiler('ctrl-a')

    release_task = asyncio.create_task(engine.release_profiler('ctrl-a'))
    await asyncio.wait_for(started.wait(), timeout=2)
    release_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await release_task

    assert 'ctrl-a' in engine._pending_profile_releases
    assert 'ctrl-a' not in engine._profile_claims
    assert not engine._inflight_profile_releases

    await engine.flush_pending_profiler_releases(for_control='ctrl-b')
    assert len(calls) == 2
    assert calls[1]['arguments']['_owner'] == 'control:ctrl-a'
    assert 'ctrl-a' not in engine._pending_profile_releases


@pytest.mark.asyncio
async def test_non_start_profiler_refuses_engine_that_crashed_during_drain_settlement_without_waking():
    """If the engine crashes while ensure_engine settles drains, non-start profiler calls refuse before waking a replacement."""
    from ai.modules.task.task_conn import TaskConn
    from ai.modules.task.types import TaskError

    control = _running_control()
    crashed_engine = control.task
    control.profile_engine = crashed_engine
    woke = False

    async def ensure_engine_crash_during_drain(ctrl, authorize=None):
        nonlocal woke
        ctrl.dormant = True
        ctrl.task.dormant_reason = 'crash'
        if authorize is not None:
            authorize(SimpleNamespace(key='hash-1:user-1', shared=False, self_driven=False))
        woke = True
        return _make_engine()

    server = _server_for(control)
    server.ensure_engine = AsyncMock(side_effect=ensure_engine_crash_during_drain)
    conn = _make_conn(account_info=_account_info(), server=server)

    with pytest.raises(TaskError, match='crashed') as err:
        await CProfileCommands.on_rrext_cprofile_status(conn, {'arguments': {'target': TARGET}})

    assert err.value.code == TaskError.ENGINE_UNAVAILABLE
    assert err.value.reason == 'crash'
    assert not woke

    # TaskConn.build_exception serializes reason='crash' onto the DAP error packet.
    task_conn = TaskConn.__new__(TaskConn)
    packet = task_conn.build_exception({'seq': 1, 'command': 'rrext_cprofile_status'}, err.value)
    assert packet['code'] == TaskError.ENGINE_UNAVAILABLE
    assert packet['reason'] == 'crash'

    # TTL expiry still wakes on non-start calls.
    control.dormant = False
    control.task.dormant_reason = None
    control.profile_engine = None
    woke = False

    async def ensure_engine_ttl_during_drain(ctrl, authorize=None):
        nonlocal woke
        ctrl.dormant = True
        ctrl.task.dormant_reason = 'ttl'
        if authorize is not None:
            authorize(SimpleNamespace(key='hash-1:user-1', shared=False, self_driven=False))
        woke = True
        return _make_engine(send_return={'body': {'active': False}})

    server.ensure_engine = AsyncMock(side_effect=ensure_engine_ttl_during_drain)
    resp = await CProfileCommands.on_rrext_cprofile_status(conn, {'arguments': {'target': TARGET}})
    assert woke
    assert resp['body'] == {'active': False, 'owned': False}


@pytest.mark.asyncio
async def test_proxy_start_refuses_when_released_and_rejoined_while_start_pending():
    """#4987417833: a start whose session was released mid-flight must not report started even after rejoin."""
    import asyncio

    start_sent = asyncio.Event()
    finish_start = asyncio.Event()

    async def send_data(frame):
        if frame['command'] == 'rrext_cprofile_start':
            start_sent.set()
            await finish_start.wait()
            return {'body': {'status': 'started'}}
        return {'body': {'status': 'released'}}

    control = _running_control()
    task = control.task
    task._send_data = AsyncMock(side_effect=send_data)
    server = _server_for(control)
    conn = _make_conn(account_info=_account_info(), server=server)

    start_task = asyncio.create_task(
        CProfileCommands.on_rrext_cprofile_start(
            conn, {'command': 'rrext_cprofile_start', 'arguments': {'target': TARGET}}
        )
    )
    await asyncio.wait_for(start_sent.wait(), timeout=2)

    # Control moves off (releasing its profiler session) and rejoins before start responds.
    task._holds.pop(TARGET)
    assert await task.release_profiler(TARGET) is True
    task._holds[TARGET] = True

    finish_start.set()
    with pytest.raises(PermissionError, match='Access denied'):
        await asyncio.wait_for(start_task, timeout=2)
    assert control.profile_engine is None
    assert TARGET not in task._profile_claims


@pytest.mark.asyncio
async def test_retired_profiler_release_is_retried_even_after_control_rejoins_for_data():
    """#4987417837: rejoining for normal data does not suppress retrying a retired profiler release; a new claim does."""
    sent = []

    async def send_data(frame):
        sent.append(frame)
        if len(sent) == 1:
            raise TimeoutError('channel busy')
        return {'body': {'status': 'released'}}

    engine = _make_engine(engine_key='shared-key', shared=True, holds=['ctrl-a', 'ctrl-b'], send_side_effect=send_data)
    engine.claim_profiler('ctrl-a')
    engine._holds.pop('ctrl-a')
    assert await engine.release_profiler('ctrl-a') is False
    assert 'ctrl-a' in engine._pending_profile_releases

    # Control A rejoins for normal data (hold restored, no new profiler claim): B's flush still retries A's retired session.
    engine._holds['ctrl-a'] = True
    await engine.flush_pending_profiler_releases(for_control='ctrl-b')
    assert len(sent) == 2
    assert sent[1]['arguments']['_owner'] == 'control:ctrl-a'
    assert 'ctrl-a' not in engine._pending_profile_releases

    # Conversely, if A fails a release and then starts a NEWER profiler claim, B's flush preserves A's newer claim.
    sent.clear()
    engine.claim_profiler('ctrl-a')
    assert await engine.release_profiler('ctrl-a') is False  # fails on len(sent) == 1
    assert 'ctrl-a' in engine._pending_profile_releases
    engine.claim_profiler('ctrl-a')
    await engine.flush_pending_profiler_releases(for_control='ctrl-b')
    assert len(sent) == 1  # did NOT release the newer claim
    assert 'ctrl-a' in engine._profile_claims
    assert 'ctrl-a' not in engine._pending_profile_releases


@pytest.mark.asyncio
async def test_definitive_start_refusal_drops_provisional_claim_and_preserves_confirmed_claim():
    """A definitive status='error' removes only a provisional claim, keeping any earlier confirmed claim and retiring keys."""
    engine = _make_engine(engine_key='shared-key', shared=True, holds=['ctrl-a', 'ctrl-b'])
    acct = _account_info()
    acct.sysPermissions = ['sys.admin']

    # Control A starts and confirms profiling.
    control_a = _running_control()
    control_a.key = 'ctrl-a'
    control_a.task = engine
    conn_a = _make_conn(account_info=acct, server=_server_for(control_a))
    await CProfileCommands.on_rrext_cprofile_start(
        conn_a, {'command': 'rrext_cprofile_start', 'arguments': {'target': TARGET}}
    )
    assert 'ctrl-a' in engine._profile_claims
    assert 'ctrl-a' in engine._profile_confirmed

    # Control B attempts to start while A is active -> child refuses with status='error'.
    engine._send_data.return_value = {'body': {'status': 'error', 'message': 'already active'}}
    control_b = _running_control()
    control_b.key = 'ctrl-b'
    control_b.task = engine
    conn_b = _make_conn(account_info=acct, server=_server_for(control_b))
    resp_b = await CProfileCommands.on_rrext_cprofile_start(
        conn_b, {'command': 'rrext_cprofile_start', 'arguments': {'target': TARGET}}
    )
    assert resp_b['body']['status'] == 'error'
    assert 'ctrl-b' not in engine._profile_claims
    assert control_b.profile_engine is None

    # Control A also hits a refused duplicate start -> earlier confirmed claim survives.
    resp_a2 = await CProfileCommands.on_rrext_cprofile_start(
        conn_a, {'command': 'rrext_cprofile_start', 'arguments': {'target': TARGET}}
    )
    assert resp_a2['body']['status'] == 'error'
    assert 'ctrl-a' in engine._profile_claims
    assert 'ctrl-a' in engine._profile_confirmed
    assert control_a.profile_engine is engine

    # Releasing A retires all per-control tracking keys cleanly.
    engine._send_data.return_value = {'body': {'status': 'released'}}
    assert await engine.release_profiler('ctrl-a') is True
    assert not engine._profile_claims
    assert not engine._profile_confirmed
    assert not engine._pending_profile_releases
    assert not engine._inflight_profile_releases


@pytest.mark.asyncio
async def test_ensure_engine_rechecks_profiler_crash_veto_under_start_gate():
    """#4987417834: if the profiled engine crashes while waiting on the start lock, ensure_engine refuses before building/holding."""
    import asyncio

    from ai.modules.task.task_control import EngineShape
    from ai.modules.task.task_server import ControlRegistry, EngineRegistry, TaskServer, _RejoinReleases
    from ai.modules.task.types import TaskError

    ts = TaskServer.__new__(TaskServer)
    ts._task_control = ControlRegistry()
    ts._rejoin_releases = _RejoinReleases(ts._release_control_globals)
    ts._engines = EngineRegistry(on_unregister=ts._rejoin_releases.forget_engine)
    ts._engines_stopping = set()
    ts._engine_unavailable = {}
    ts._release_tasks = set()
    ts.debug_message = MagicMock()
    ts.is_stopping = MagicMock(return_value=False)

    built_engines = []
    ts._new_engine = MagicMock(side_effect=lambda *a, **kw: built_engines.append(a))

    old_engine = _make_engine(engine_key='hash-1:user-1')
    old_engine.dormant_reason = None
    shape = EngineShape(key='hash-2:user-1', shared=False, threads=1, self_driven=False)

    control = SimpleNamespace(
        id='dev.pipe.wh',
        key=TARGET,
        address='dev.pipe.wh',
        teamId='team-1',
        rung='spec',
        owner_id='user-1',
        pipeline={'components': []},
        platform_nodes={},
        nodes={},
        deployment=None,
        by_reference=None,
        release_on_empty=False,
        task=old_engine,
        profile_engine=old_engine,
        moved_to=shape,
        moved=True,
        dormant=True,
        draining=[],
        restarting=None,
        engine_starting=0,
        spec_engine_key=shape.key,
        ttl=60,
        ages_engine=True,
        finishing_on=lambda _eng: False,
        begin_request=MagicMock(),
        end_request=MagicMock(),
    )
    ts._task_control._by_key[control.key] = control
    ts.control_by_id = MagicMock(return_value=control)
    # The start credit is not what this asks about: the veto is
    ts._require_start_credit = AsyncMock()

    conn = _make_conn(account_info=_account_info(), server=ts)
    conn.verify_team_permission = MagicMock()

    # Hold the start lock so ensure_engine blocks after the initial before_start check.
    async with ts._engines.start_lock(shape.key):
        req_task = asyncio.create_task(
            CProfileCommands.on_rrext_cprofile_status(conn, {'arguments': {'target': TARGET}})
        )
        await asyncio.sleep(0.02)
        assert not req_task.done()
        # Old profiled engine crashes while the status request is waiting on the start gate.
        old_engine.dormant_reason = 'crash'

    with pytest.raises(TaskError, match='crashed') as err:
        await asyncio.wait_for(req_task, timeout=2)
    assert err.value.code == TaskError.ENGINE_UNAVAILABLE
    assert err.value.reason == 'crash'
    assert built_engines == []
    assert control.task is old_engine
    assert control.moved_to is shape


@pytest.mark.asyncio
async def test_overlapping_starts_and_stop_start_serialize_cleanly_without_losing_ownership():
    """#4993874536 / #4993874544: per-control serialization preserves ownership across concurrent starts and stop+start."""
    import asyncio

    engine = _make_engine(engine_key='hash-1:user-1')
    control = SimpleNamespace(
        id='dev.pipe.wh',
        key=TARGET,
        address='dev.pipe.wh',
        teamId='team-1',
        rung='spec',
        owner_id='user-1',
        task=engine,
        profile_engine=None,
        moved_to=None,
        dormant=False,
        draining=[],
        begin_request=MagicMock(),
        end_request=MagicMock(),
    )
    engine._holds[TARGET] = control

    first_started = asyncio.Event()
    allow_first = asyncio.Event()
    calls = []

    async def fake_send_data(req):
        cmd = req.get('command')
        calls.append(cmd)
        if cmd == 'rrext_cprofile_start':
            if len([c for c in calls if c == 'rrext_cprofile_start']) == 1:
                first_started.set()
                await allow_first.wait()
                return {'body': {'status': 'started'}}
            if len([c for c in calls if c == 'rrext_cprofile_start']) == 2:
                return {'body': {'status': 'error', 'message': 'already active'}}
            return {'body': {'status': 'started'}}
        if cmd == 'rrext_cprofile_stop':
            return {'body': {'status': 'completed'}}
        return {'body': {}}

    engine._send_data = fake_send_data

    conn = _make_conn(account_info=_account_info(), server=_server_for(control))

    # 1. Two overlapping starts: first succeeds, second gets duplicate error; ownership stays intact.
    t1 = asyncio.create_task(
        CProfileCommands.on_rrext_cprofile_start(
            conn, {'command': 'rrext_cprofile_start', 'arguments': {'target': TARGET}}
        )
    )
    await asyncio.wait_for(first_started.wait(), timeout=2.0)
    t2 = asyncio.create_task(
        CProfileCommands.on_rrext_cprofile_start(
            conn, {'command': 'rrext_cprofile_start', 'arguments': {'target': TARGET}}
        )
    )
    await asyncio.sleep(0.01)
    allow_first.set()
    r1, r2 = await asyncio.gather(t1, t2)
    assert r1['body']['status'] == 'started'
    assert r2['body']['status'] == 'error'
    assert TARGET in engine._profile_claims
    assert TARGET in engine._profile_confirmed
    assert control.profile_engine is engine

    # 2. Overlapping stop + start: stop completes and clears its own generation before start claims a fresh one.
    stop_task = asyncio.create_task(
        CProfileCommands.on_rrext_cprofile_stop(
            conn, {'command': 'rrext_cprofile_stop', 'arguments': {'target': TARGET}}
        )
    )
    start_task = asyncio.create_task(
        CProfileCommands.on_rrext_cprofile_start(
            conn, {'command': 'rrext_cprofile_start', 'arguments': {'target': TARGET}}
        )
    )
    r_stop, r_start = await asyncio.gather(stop_task, start_task)
    assert r_stop['body']['status'] == 'completed'
    assert r_start['body']['status'] == 'started'
    assert TARGET in engine._profile_claims
    assert TARGET in engine._profile_confirmed
    assert control.profile_engine is engine


def test_profiler_generation_reports_the_current_claim():
    """``profiler_generation`` is the public read of a control's claim generation (None when it holds none)."""
    engine = _make_engine(engine_key='shared-key', shared=True, holds=['ctrl-a'])
    assert engine.profiler_generation('ctrl-a') is None
    assert engine.profiler_generation('') is None
    first, _ = engine.claim_profiler('ctrl-a')
    assert engine.profiler_generation('ctrl-a') == first
    second, _ = engine.claim_profiler('ctrl-a')
    assert engine.profiler_generation('ctrl-a') == second != first
    assert engine.complete_profiler('ctrl-a', generation=second) is True
    assert engine.profiler_generation('ctrl-a') is None


@pytest.mark.asyncio
async def test_a_retried_release_of_the_engines_session_clears_who_profiles_the_engine():
    """The release of the confirmed session fails and stays retired; the retry that releases it leaves nobody
    profiling the engine, as the first release would have.
    """
    engine = _make_engine(holds=['ctrl-a', 'ctrl-b'], send_side_effect=RuntimeError('pipe closed'))
    gen, _ = engine.claim_profiler('ctrl-a')
    assert engine.confirm_profiler('ctrl-a', gen)
    engine.profiling = 'user-1'

    assert await engine.release_profiler('ctrl-a') is False
    assert engine._pending_profile_releases == {'ctrl-a': gen}
    assert engine.profiling == 'user-1'

    engine._send_data = AsyncMock(return_value={'body': {'status': 'released'}})
    await engine.flush_pending_profiler_releases(for_control='ctrl-b')

    assert engine._send_data.await_count == 1
    assert engine._pending_profile_releases == {}
    assert engine.profiling is None


@pytest.mark.asyncio
async def test_a_start_refused_by_the_controls_own_open_session_keeps_it_for_the_hold_release():
    """A first start whose answer was lost (cancelled) left the control's session open in the engine; the retry is
    refused naming that same control. The session stays the control's, so releasing its hold ends it.
    """
    engine = _make_engine(engine_key='shared-key', shared=True, holds=['ctrl-a', 'ctrl-b'])
    acct = _account_info()
    acct.sysPermissions = ['sys.admin']
    control = _running_control()
    control.key = 'ctrl-a'
    control.task = engine
    conn = _make_conn(account_info=acct, server=_server_for(control))

    # The cancelled first start: claimed, never confirmed
    engine.claim_profiler('ctrl-a')
    engine._send_data.return_value = {
        'body': {
            'status': 'error',
            'message': 'Profiling already active (owned by control:ctrl-a)',
            'owner': 'control:ctrl-a',
        }
    }
    resp = await CProfileCommands.on_rrext_cprofile_start(
        conn, {'command': 'rrext_cprofile_start', 'arguments': {'target': TARGET}}
    )
    assert resp['body']['status'] == 'error'
    assert 'ctrl-a' in engine._profile_confirmed
    assert control.profile_engine is engine
    assert engine.profiling == 'user-1'

    # Another control's refusal is still only a refusal
    other = _running_control()
    other.key = 'ctrl-b'
    other.task = engine
    await CProfileCommands.on_rrext_cprofile_start(
        _make_conn(account_info=acct, server=_server_for(other)),
        {'command': 'rrext_cprofile_start', 'arguments': {'target': TARGET}},
    )
    assert 'ctrl-b' not in engine._profile_claims

    # The hold's release sends the session's release, and nobody profiles the engine after it
    engine._send_data.reset_mock()
    engine._send_data.return_value = {'body': {'status': 'released'}}
    assert await engine.release_profiler('ctrl-a') is True
    assert [c.args[0]['command'] for c in engine._send_data.await_args_list] == ['rrext_cprofile_release']
    assert engine.profiling is None


@pytest.mark.asyncio
async def test_a_stop_strips_a_client_release_flag_and_a_later_close_tells_no_engine():
    """An explicit stop forwards no client-supplied _release flag, and the connection's close sends the engine nothing."""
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
async def test_a_proxied_session_outlives_disconnect_and_can_be_stopped_by_another_conn(monkeypatch):
    """A session on an engine outlives the connection that opened it: separate CLI invocations inspect and stop it."""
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
        # Invocation 1: profile start --token, then disconnects
        conn_start = _make_conn(account_info=_account_info(), server=server, connection_id=101)
        started = (
            await CProfileCommands.on_rrext_cprofile_start(
                conn_start,
                {
                    'command': 'rrext_cprofile_start',
                    'arguments': {'target': TARGET, 'session': 'ts-cli'},
                },
            )
        )['body']
        assert started['status'] == 'started'
        assert started['owner'] == f'control:{TARGET}'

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
        local_profiler.release(f'control:{TARGET}')
        local_profiler.release(data_conn_mod.PROFILE_OWNER)


@pytest.mark.asyncio
async def test_a_stop_through_a_reconnected_data_link_ends_the_engine_session(monkeypatch):
    """A session started through one data link stops through the next one a reconnect of the data channel brings."""
    from ai.common.cprofile_manager import CProfileManager
    from ai.modules.data import data_conn as data_conn_mod

    local_profiler = CProfileManager()
    monkeypatch.setattr(data_conn_mod, 'profiler', local_profiler)

    def _link():
        dc = data_conn_mod.DataConn.__new__(data_conn_mod.DataConn)
        dc.build_response = MagicMock(side_effect=lambda req, body=None: {'type': 'response', 'body': body})
        return dc

    first, second = _link(), _link()
    links = [first]

    async def route_to_current_link(req):
        handler = getattr(data_conn_mod.DataConn, f'on_{req["command"]}')
        return await handler(links[-1], req)

    control = _running_control()
    control.task._send_data = AsyncMock(side_effect=route_to_current_link)
    server = _server_for(control)
    conn = _make_conn(account_info=_account_info(), server=server, connection_id=77)

    try:
        started = (
            await CProfileCommands.on_rrext_cprofile_start(
                conn, {'command': 'rrext_cprofile_start', 'arguments': {'target': TARGET, 'session': 'recon'}}
            )
        )['body']
        assert started['status'] == 'started'

        # The data channel reconnects: the engine now answers through a new DataConn
        links.append(second)
        assert id(first) != id(second)

        status = (
            await CProfileCommands.on_rrext_cprofile_status(
                conn, {'command': 'rrext_cprofile_status', 'arguments': {'target': TARGET}}
            )
        )['body']
        assert status['active'] is True and status['owned'] is True

        stopped = (
            await CProfileCommands.on_rrext_cprofile_stop(
                conn, {'command': 'rrext_cprofile_stop', 'arguments': {'target': TARGET}}
            )
        )['body']
        assert stopped['status'] == 'completed'
        assert stopped['session'] == 'recon'
        assert local_profiler.status()['active'] is False
        assert control.task.profiling is None
    finally:
        local_profiler.release(f'control:{TARGET}')
        local_profiler.release(data_conn_mod.PROFILE_OWNER)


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
                    'arguments': {'target': TARGET, 'session': 'sess-B'},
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
        # sess-B runs on, so the engine still records who profiles it
        assert control.task.profiling == 'user-1'

        # Matching session stops cleanly
        stopped = (
            await CProfileCommands.on_rrext_cprofile_stop(
                conn, {'command': 'rrext_cprofile_stop', 'arguments': {'target': TARGET, 'session': 'sess-B'}}
            )
        )['body']
        assert stopped['status'] == 'completed'
        assert stopped['session'] == 'sess-B'
        assert control.task.profiling is None
    finally:
        local_profiler.release(f'control:{TARGET}')
        local_profiler.release(data_conn_mod.PROFILE_OWNER)


@pytest.mark.asyncio
async def test_direct_report_tree_runs_off_event_loop(monkeypatch):
    """Direct report_tree() runs in a worker thread so the event loop stays responsive."""
    loop_tid = threading.get_ident()
    worker_tid = None
    entered = threading.Event()
    release = threading.Event()

    def slow_report_tree(**kwargs):
        nonlocal worker_tid
        worker_tid = threading.get_ident()
        entered.set()
        assert release.wait(timeout=5.0), 'test timed out waiting to release worker'
        return {'tree': None, 'truncated': False}

    monkeypatch.setattr(cmd_cprofile.profiler, 'report_tree', slow_report_tree)
    conn = _make_conn(account_info=_account_info(sys_permissions=['sys.admin']))

    task = asyncio.create_task(
        CProfileCommands.on_rrext_cprofile_report_tree(conn, {'arguments': {'max_depth': 500, 'min_pct': 0}})
    )
    ticks = 0
    while not entered.is_set() and ticks < 500:
        await asyncio.sleep(0.005)
        ticks += 1

    assert entered.is_set(), 'report_tree did not start without blocking the event loop'
    assert worker_tid != loop_tid
    release.set()

    response = await task
    assert response['body'] == {'tree': None, 'truncated': False}
