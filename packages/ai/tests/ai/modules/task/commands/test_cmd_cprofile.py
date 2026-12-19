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
# Control-scoped ownership & release on hold drop (R14-C04-04-b1)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_proxy_start_and_stop_stamp_control_owner_and_track_state():
    """Proxy start/stop overwrite _owner with control:<key> and record the claimant on the engine."""
    control = _running_control()
    control.key = TARGET
    control.task.holds = {TARGET: True}
    control.task._profile_controls = set()
    server = _server_for(control)
    conn = _make_conn(account_info=_account_info(), server=server)

    await CProfileCommands.on_rrext_cprofile_start(
        conn, {'arguments': {'target': TARGET, 'session': 's', '_owner': 'spoof'}}
    )
    sent_start = control.task._send_data.await_args.args[0]
    assert sent_start['arguments']['_owner'] == f'control:{TARGET}'
    assert TARGET in control.task._profile_controls

    control.task._send_data.return_value = {'body': {'status': 'completed'}}
    await CProfileCommands.on_rrext_cprofile_stop(conn, {'arguments': {'target': TARGET}})
    sent_stop = control.task._send_data.await_args.args[0]
    assert sent_stop['arguments']['_owner'] == f'control:{TARGET}'
    assert TARGET in control.task._profile_controls


@pytest.mark.asyncio
async def test_proxy_start_refuses_when_hold_dropped_before_send():
    """If the hold is gone before _send_data, start refuses without invoking the engine."""
    control = _running_control()
    control.key = TARGET
    control.task.holds = {}
    control.task._profile_controls = set()
    server = _server_for(control)
    conn = _make_conn(account_info=_account_info(), server=server)

    with pytest.raises(PermissionError, match='Access denied'):
        await CProfileCommands.on_rrext_cprofile_start(conn, {'arguments': {'target': TARGET}})

    control.task._send_data.assert_not_awaited()


class _SnapshotHoldsTask:
    """Stand-in matching TaskEngine.holds returning a fresh frozenset snapshot on every access."""

    def __init__(self, initial_holds):
        self._holds = set(initial_holds)
        self._profile_controls = set()
        self._pending_profile_releases = set()
        self.engine_key = 'hash-1:user-1'
        self.shared = False
        self.wait_for_running = AsyncMock()
        self._send_data = AsyncMock(return_value={'body': {'status': 'started'}})
        self.release_profiler = AsyncMock(return_value=True)

    @property
    def holds(self):
        return frozenset(self._holds)


@pytest.mark.asyncio
async def test_proxy_start_releases_and_refuses_if_hold_dropped_mid_flight():
    """If the hold drops while start is in flight, the proxy re-reads snapshot holds, releases, and refuses."""
    control = _running_control()
    control.key = TARGET
    task = _SnapshotHoldsTask([TARGET])
    control.task = task

    async def drop_hold_during_send(_req):
        task._holds.discard(TARGET)
        return {'body': {'status': 'started'}}

    task._send_data = AsyncMock(side_effect=drop_hold_during_send)
    server = _server_for(control)
    conn = _make_conn(account_info=_account_info(), server=server)

    with pytest.raises(PermissionError, match='Access denied'):
        await CProfileCommands.on_rrext_cprofile_start(conn, {'arguments': {'target': TARGET}})

    task.release_profiler.assert_awaited_once_with(TARGET, force=True)


@pytest.mark.asyncio
async def test_proxy_start_releases_on_send_exception_if_hold_dropped_mid_flight():
    """If the hold drops and _send_data raises, the post-await except branch re-reads snapshot holds and releases."""
    control = _running_control()
    control.key = TARGET
    task = _SnapshotHoldsTask([TARGET])
    control.task = task

    async def drop_and_fail(_req):
        task._holds.discard(TARGET)
        raise RuntimeError('transient send error')

    task._send_data = AsyncMock(side_effect=drop_and_fail)
    server = _server_for(control)
    conn = _make_conn(account_info=_account_info(), server=server)

    with pytest.raises(RuntimeError, match='transient send error'):
        await CProfileCommands.on_rrext_cprofile_start(conn, {'arguments': {'target': TARGET}})

    task.release_profiler.assert_awaited_once_with(TARGET, force=True)


@pytest.mark.asyncio
async def test_unconfirmed_profiler_release_is_retried_before_surviving_control_starts():
    """A failed bounded release stays queued on TaskEngine and flushes before a surviving control starts."""
    from ai.modules.task.task_engine import EngineState, TaskEngine

    engine = TaskEngine.__new__(TaskEngine)
    engine.engine_key = 'shared-key'
    engine.shared = True
    engine.state = EngineState.RUNNING
    engine._holds = {'ctrl-a': True, 'ctrl-b': True}
    engine._profile_controls = {'ctrl-a'}
    engine._pending_profile_releases = set()
    engine.debug_message = MagicMock()
    engine.wait_for_running = AsyncMock()

    sent = []

    async def flaky_send(frame):
        sent.append(frame)
        if len(sent) == 1:
            raise TimeoutError('data channel busy')
        return {'body': {'status': 'started' if frame['command'] == 'rrext_cprofile_start' else 'released'}}

    engine._send_data = AsyncMock(side_effect=flaky_send)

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

    from ai.modules.task.task_engine import EngineState, TaskEngine

    engine = TaskEngine.__new__(TaskEngine)
    engine.engine_key = 'shared-key'
    engine.shared = True
    engine.state = EngineState.RUNNING
    engine._holds = {'ctrl-a': True}
    engine._profile_controls = {'ctrl-a'}
    engine._pending_profile_releases = set()
    engine.debug_message = MagicMock()
    engine.wait_for_running = AsyncMock()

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

    engine._send_data = AsyncMock(side_effect=gated_send)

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
    assert 'ctrl-a' in engine._profile_controls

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
    assert 'ctrl-a' in engine._profile_controls
    assert 'ctrl-a' not in engine._pending_profile_releases


# ---------------------------------------------------------------------------
# Crashed engine reporting instead of silent restart (R14-C05-08-b1)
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
    control.key = TARGET
    crashed_engine = control.task
    crashed_engine.holds = {TARGET: True}
    crashed_engine._profile_controls = set()
    server = _server_for(control)
    conn = _make_conn(account_info=_account_info(), server=server)

    # Start an active session on engine 1.
    await CProfileCommands.on_rrext_cprofile_start(conn, {'arguments': {'target': TARGET, 'session': 's1'}})
    assert control._profile_engine is crashed_engine

    # Engine 1 crashes and another request has already replaced it with a live engine 2.
    crashed_engine.dormant_reason = 'crash'
    fresh_engine = SimpleNamespace(
        wait_for_running=AsyncMock(),
        _send_data=AsyncMock(return_value={'body': {'status': 'started'}}),
        engine_key='hash-1:user-1',
        shared=False,
        holds={TARGET: True},
        _profile_controls=set(),
    )
    control.task = fresh_engine

    with pytest.raises(TaskError, match='crashed') as err:
        await CProfileCommands.on_rrext_cprofile_status(conn, {'arguments': {'target': TARGET}})
    assert err.value.code == TaskError.ENGINE_UNAVAILABLE
    fresh_engine._send_data.assert_not_awaited()

    # Starting a new session on a crashed-dormant control calls ensure_engine and binds the fresh engine.
    control.task = crashed_engine
    control.dormant = True
    server.ensure_engine = AsyncMock(return_value=fresh_engine)
    conn.verify_team_permission = MagicMock()

    response = await CProfileCommands.on_rrext_cprofile_start(conn, {'arguments': {'target': TARGET, 'session': 's2'}})
    assert response['body'] == {'status': 'started'}
    server.ensure_engine.assert_awaited_once()
    assert control._profile_engine is fresh_engine

    # Stopping the active session clears _profile_engine.
    control.task = fresh_engine
    control.dormant = False
    fresh_engine._send_data.return_value = {'body': {'status': 'completed'}}
    await CProfileCommands.on_rrext_cprofile_stop(conn, {'arguments': {'target': TARGET}})
    assert control._profile_engine is None


@pytest.mark.asyncio
async def test_cancelled_profiler_release_remains_pending_for_next_start_retry():
    """Cancelling release_profiler while waiting to send records the owner in _pending_profile_releases for retry."""
    import asyncio

    from ai.modules.task.task_engine import EngineState, TaskEngine

    engine = TaskEngine.__new__(TaskEngine)
    engine.engine_key = 'shared-key'
    engine.shared = True
    engine.state = EngineState.RUNNING
    engine._holds = {'ctrl-b': True}
    engine._profile_controls = {'ctrl-a'}
    engine._pending_profile_releases = set()
    engine.debug_message = MagicMock()

    started = asyncio.Event()
    calls = []

    async def send_data(frame):
        calls.append(frame)
        if len(calls) == 1:
            started.set()
            await asyncio.Future()
        return {'body': {'status': 'released'}}

    engine._send_data = AsyncMock(side_effect=send_data)

    release_task = asyncio.create_task(engine.release_profiler('ctrl-a'))
    await asyncio.wait_for(started.wait(), timeout=2)
    release_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await release_task

    assert 'ctrl-a' in engine._pending_profile_releases
    assert 'ctrl-a' not in engine._profile_controls
    assert not engine.__dict__.get('_inflight_profile_releases')

    await engine.flush_pending_profiler_releases(for_control='ctrl-b')
    assert len(calls) == 2
    assert calls[1]['arguments']['_owner'] == 'control:ctrl-a'
    assert 'ctrl-a' not in engine._pending_profile_releases


@pytest.mark.asyncio
async def test_non_start_profiler_refuses_engine_that_crashed_during_drain_settlement_without_waking():
    """If the engine crashes while ensure_engine settles drains, non-start profiler calls refuse before waking a replacement."""
    from ai.modules.task.types import TaskError

    control = _running_control()
    control.key = TARGET
    control.dormant = False
    crashed_engine = control.task
    control._profile_engine = crashed_engine
    woke = False

    async def ensure_engine_crash_during_drain(ctrl, authorize=None):
        nonlocal woke
        ctrl.dormant = True
        ctrl.task.dormant_reason = 'crash'
        if authorize is not None:
            authorize(SimpleNamespace(key='hash-1:user-1', shared=False, self_driven=False))
        woke = True
        return SimpleNamespace(wait_for_running=AsyncMock(), _send_data=AsyncMock())

    server = _server_for(control)
    server.ensure_engine = AsyncMock(side_effect=ensure_engine_crash_during_drain)
    conn = _make_conn(account_info=_account_info(), server=server)

    with pytest.raises(TaskError, match='crashed') as err:
        await CProfileCommands.on_rrext_cprofile_status(conn, {'arguments': {'target': TARGET}})

    assert err.value.code == TaskError.ENGINE_UNAVAILABLE
    assert err.value.reason == 'crash'
    assert not woke

    # TTL expiry still wakes on non-start calls.
    control.dormant = False
    control.task.dormant_reason = None
    control._profile_engine = None
    woke = False

    async def ensure_engine_ttl_during_drain(ctrl, authorize=None):
        nonlocal woke
        ctrl.dormant = True
        ctrl.task.dormant_reason = 'ttl'
        if authorize is not None:
            authorize(SimpleNamespace(key='hash-1:user-1', shared=False, self_driven=False))
        woke = True
        return SimpleNamespace(
            wait_for_running=AsyncMock(),
            _send_data=AsyncMock(return_value={'body': {'active': False}}),
        )

    server.ensure_engine = AsyncMock(side_effect=ensure_engine_ttl_during_drain)
    resp = await CProfileCommands.on_rrext_cprofile_status(conn, {'arguments': {'target': TARGET}})
    assert woke
    assert resp['body'] == {'active': False}
