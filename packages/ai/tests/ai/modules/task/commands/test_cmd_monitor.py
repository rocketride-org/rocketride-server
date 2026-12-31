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
Unit tests for ai.modules.task.commands.cmd_monitor.MonitorCommands.

Focus areas: ``send_server_event`` wildcard + tenant scoping,
``send_task_event`` permission + cross-tenant + key resolution + merged
preferences, ``_send_updates`` SUMMARY catch-up branches, ``set_monitor``
token/project/wildcard variants, ``on_rrext_monitor`` argument parsing
(string-list, int, str-of-int, legacy listenType).
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from rocketride import EVENT_TYPE, TASK_STATE
from ai.modules.task.commands.cmd_monitor import MonitorCommands, owner_key
from ai.modules.task.task_control import RESOLVE_ATTACH, TaskControl


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_conn(*, account_info=None, server=None, monitors=None, connection_id=1):
    """Build a MonitorCommands instance with __init__ bypassed."""
    conn = MonitorCommands.__new__(MonitorCommands)
    conn._task_order = asyncio.Lock()
    conn._account_info = account_info
    conn._server = server or MagicMock()
    conn._connection_id = connection_id
    conn._monitors = monitors if monitors is not None else {}
    conn._continuum_monitors = set()
    conn._client_info = {'name': 'test', 'version': '1.0'}
    conn.send_event = AsyncMock()
    conn.build_response = MagicMock(side_effect=lambda req, body=None: {'type': 'response', 'body': body})
    conn.debug_message = MagicMock()
    conn.verify_permission = MagicMock()
    conn.get_connection_id = MagicMock(return_value=connection_id)
    conn.get_token_slot = MagicMock(return_value='')
    return conn


# The one control every helper describes: its address, and the registry key
# (its control id) the engine reports events under.
ADDRESS = 'acme.proj-1.src-1'
KEY = '=control/1234abcd1234abcd1234abcd1234abcd'
#: The subscription key a subscription by token holds: the control's own (``control_key``)
BY_TOKEN = f'c.{KEY}'


def _account_info(*, user_id='user-1', team_id='team-1', sys_permissions=()):
    """
    Build an AccountInfo stub with a single org/team membership.

    Args:
        user_id: stable user identifier.
        team_id: the team that the caller has ``task.monitor``/``task.data``/``task.control``
            permissions on. Any control whose ``teamId`` matches this value will be
            visible; controls with a different ``teamId`` are filtered out.
        sys_permissions: platform permissions (``sys.admin`` makes the caller an
            operator, who alone receives the DASHBOARD and OPS streams, B31).
    """
    return SimpleNamespace(
        userId=user_id,
        userToken='token-' + user_id,
        sysPermissions=list(sys_permissions),
        organization={
            'id': 'org-1',
            'developerId': 'acme',
            'permissions': [],
            'teams': [
                {
                    'id': team_id,
                    'permissions': ['task.monitor', 'task.data', 'task.control'],
                }
            ],
        },
    )


# ---------------------------------------------------------------------------
# send_server_event
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_send_server_event_skipped_without_wildcard_subscription():
    """If '*' is not in the monitors dict, send_server_event is a no-op."""
    conn = _make_conn(monitors={})
    await MonitorCommands.send_server_event(conn, EVENT_TYPE.DASHBOARD, {'event': 'x', 'body': {}})
    conn.send_event.assert_not_called()


@pytest.mark.asyncio
async def test_send_server_event_skipped_when_bit_not_subscribed():
    """A '*' subscription that does not include the event_type bit is skipped."""
    conn = _make_conn(monitors={'*': EVENT_TYPE.SUMMARY})
    await MonitorCommands.send_server_event(conn, EVENT_TYPE.DASHBOARD, {'event': 'x', 'body': {}})
    conn.send_event.assert_not_called()


@pytest.mark.asyncio
async def test_send_server_event_dispatches_when_subscribed():
    """Matching '*' subscription + bit causes the event to be dispatched (to an operator, for DASHBOARD)."""
    conn = _make_conn(
        monitors={'*': EVENT_TYPE.DASHBOARD},
        account_info=_account_info(sys_permissions=['sys.admin']),
    )
    await MonitorCommands.send_server_event(conn, EVENT_TYPE.DASHBOARD, {'event': 'evt', 'body': {'x': 1}})
    conn.send_event.assert_awaited_once_with('evt', body={'x': 1})


@pytest.mark.asyncio
async def test_a_retained_subscription_is_masked_once_its_permission_lapses():
    """DASHBOARD and OPS are checked at DELIVERY: the subscription outlives the permission, the stream does not (B31)."""
    conn = _make_conn(monitors={'*': EVENT_TYPE.DASHBOARD | EVENT_TYPE.OPS}, account_info=_account_info())
    conn.verify_permission = MagicMock(side_effect=PermissionError('no task.monitor'))
    await MonitorCommands.send_server_event(conn, EVENT_TYPE.DASHBOARD, {'event': 'evt', 'body': {}})
    await MonitorCommands.send_server_event(conn, EVENT_TYPE.OPS, {'event': 'apaevt_ops', 'body': {}})
    conn.send_event.assert_not_called()


@pytest.mark.asyncio
async def test_task_monitor_receives_the_dashboard_stream_but_nothing_that_is_an_operators():
    """DASHBOARD needs task.monitor; OPS, and a dashboard event about the platform, need sys.admin."""
    conn = _make_conn(monitors={'*': EVENT_TYPE.DASHBOARD | EVENT_TYPE.OPS}, account_info=_account_info())

    await MonitorCommands.send_server_event(conn, EVENT_TYPE.OPS, {'event': 'apaevt_ops', 'body': {}})
    await MonitorCommands.send_server_event(
        conn, EVENT_TYPE.DASHBOARD, {'event': 'apaevt_dashboard', 'body': {'action': 'auth_failed'}}, operator=True
    )
    conn.send_event.assert_not_called()

    await MonitorCommands.send_server_event(
        conn, EVENT_TYPE.DASHBOARD, {'event': 'apaevt_dashboard', 'body': {'action': 'connection_added'}}
    )
    conn.send_event.assert_awaited_once_with('apaevt_dashboard', body={'action': 'connection_added'})


@pytest.mark.asyncio
async def test_an_operator_receives_a_dashboard_event_about_the_platform():
    """A failed sign-in is told to operators."""
    conn = _make_conn(monitors={'*': EVENT_TYPE.DASHBOARD}, account_info=_account_info(sys_permissions=('sys.admin',)))

    await MonitorCommands.send_server_event(
        conn, EVENT_TYPE.DASHBOARD, {'event': 'apaevt_dashboard', 'body': {'action': 'auth_failed'}}, operator=True
    )

    conn.send_event.assert_awaited_once()


@pytest.mark.asyncio
async def test_send_server_event_filters_by_user_id_tenant_scoping():
    """A tenant-scoped event (user_id set) is filtered against the caller's userId."""
    account = SimpleNamespace(userId='user-1', userToken='ak_mine', sysPermissions=['sys.admin'])
    conn = _make_conn(monitors={'*': EVENT_TYPE.DASHBOARD}, account_info=account)
    # Mismatched user_id: should be filtered out.
    await MonitorCommands.send_server_event(
        conn, EVENT_TYPE.DASHBOARD, {'event': 'evt', 'body': {}}, user_id='other-user'
    )
    conn.send_event.assert_not_called()
    # Matching user_id: delivered.
    await MonitorCommands.send_server_event(conn, EVENT_TYPE.DASHBOARD, {'event': 'evt', 'body': {}}, user_id='user-1')
    conn.send_event.assert_awaited_once()


# ---------------------------------------------------------------------------
# send_task_event
# ---------------------------------------------------------------------------


def _control(
    *,
    user_id='user-1',
    project_id='proj-1',
    source='src-1',
    task_id='task-1',
    team_id='team-1',
    run_kind='dev',
    owner_kind='',
    pinned_version=None,
):
    """Build a TaskControl stub for send_task_event tests.

    Mirrors TaskControl's owner model: the owner of a dev run (and of a
    user-owned @me deploy) is its user, the owner of a team deploy is its
    team — monitor keys scope by owner.
    """
    kind = owner_kind or ('team' if run_kind == 'deploy' else 'user')
    ctrl = SimpleNamespace(
        userId=user_id,
        teamId=team_id,
        project_id=project_id,
        source=source,
        id=task_id,
        address=ADDRESS,
        key=KEY,
        control_id=KEY,
        index_key=f'me.{user_id}.{user_id}.{ADDRESS}',
        run_kind=run_kind,
        # A publication's run names who it answers for; a sent pipeline's has none
        audience=(f'=team/{team_id}' if kind == 'team' else f'=user/{user_id}') if run_kind == 'deploy' else '',
        owner_kind=kind,
        owner_id=team_id if kind == 'team' else user_id,
        owner=f'={kind}/{team_id if kind == "team" else user_id}',
        caller_id=user_id,
        pinned_version=pinned_version,
        # Where the run lives, as TaskControl.run_identity tells it (a pinned
        # run carries its version and pinned: True)
        run_identity=lambda: {
            'address': ADDRESS,
            'rung': 'team' if kind == 'team' else 'me',
            **({'version': pinned_version, 'pinned': True} if pinned_version is not None else {}),
        },
        # No end told yet: a running snapshot lists it (TaskControl.run_ended)
        run_ended=False,
        # Its own share of a shared engine's tokens (R107): none on these private runs
        own_tokens=lambda: None,
        # Its own measured counts (R520): none on these runs
        own_advisory=lambda: None,
    )
    ctrl.status_view = lambda: ctrl.project_status(
        ctrl.task.get_status().model_dump(),
        bool(ctrl.task.shared),
        ctrl.own_tokens(),
        ctrl.own_advisory(),
    )
    return ctrl


@pytest.mark.asyncio
async def test_send_task_event_skipped_when_caller_lacks_team_access():
    """Another caller's deploy events for a team the person is not a member of are silently dropped."""
    server = MagicMock()
    # Team-owned deploy run of team-other, run for user-2; the person's account only grants team-1.
    foreign = _control(team_id='team-other', run_kind='deploy')
    foreign.caller_id = 'user-2'
    server.control_by_key = MagicMock(return_value=foreign)
    conn = _make_conn(account_info=_account_info(), server=server, monitors={'*': EVENT_TYPE.SUMMARY})
    await MonitorCommands.send_task_event(conn, EVENT_TYPE.SUMMARY, KEY, {'event': 'evt', 'body': {}})
    conn.send_event.assert_not_called()


@pytest.mark.asyncio
async def test_send_task_event_skipped_for_a_teammates_private_run():
    """A user-owned run (dev or @me deploy) delivers ONLY to its owner: a
    teammate on the very same billing team never receives its events.
    """
    server = MagicMock()
    # user-2's @me deploy, billed to the CALLER's own team — still private.
    server.control_by_key = MagicMock(
        return_value=_control(user_id='user-2', team_id='team-1', run_kind='deploy', owner_kind='user')
    )
    conn = _make_conn(account_info=_account_info(user_id='user-1'), server=server, monitors={'*': EVENT_TYPE.SUMMARY})
    await MonitorCommands.send_task_event(conn, EVENT_TYPE.SUMMARY, KEY, {'event': 'evt', 'body': {}})
    conn.send_event.assert_not_called()


@pytest.mark.asyncio
async def test_send_task_event_uses_project_key_subscription():
    """A p.<proj>.<src> subscription receives matching task events."""
    server = MagicMock()
    server.control_by_key = MagicMock(return_value=_control())
    conn = _make_conn(
        account_info=_account_info(),
        server=server,
        monitors={'p.dev.user-1.proj-1.src-1': EVENT_TYPE.SUMMARY},
    )
    await MonitorCommands.send_task_event(conn, EVENT_TYPE.SUMMARY, KEY, {'event': 'status', 'body': {'x': 1}})
    conn.send_event.assert_awaited_once()
    args, kwargs = conn.send_event.await_args
    assert args[0] == 'status'
    assert kwargs['id'] == 'task-1'


def test_a_pinned_runs_monitor_key_carries_its_version():
    """C.36: ``p.<runKind>.<ownerId>.<projectId>.<source>:<version>``; the published-version run's has none."""
    assert owner_key('deploy', 'team-1', 'docBrain', 'webhook_1', 12) == 'p.deploy.team-1.docBrain.webhook_1:12'
    assert owner_key('deploy', 'team-1', 'docBrain', 'webhook_1') == 'p.deploy.team-1.docBrain.webhook_1'


@pytest.mark.asyncio
async def test_a_pinned_run_reaches_its_own_key_and_the_project_wildcard_never_the_published_runs_key():
    """C.36: the project wildcard matches a pinned run; the published-version run's subscribers never see it."""
    server = MagicMock()
    pinned = _control(run_kind='deploy', owner_kind='team', pinned_version=3)
    server.control_by_key = MagicMock(return_value=pinned)
    for monitors, delivered in (
        ({'p.deploy.team-1.proj-1.src-1': EVENT_TYPE.SUMMARY}, False),
        ({'p.deploy.team-1.proj-1.src-1:3': EVENT_TYPE.SUMMARY}, True),
        ({'p.deploy.team-1.proj-1.*': EVENT_TYPE.SUMMARY}, True),
        ({'p.deploy.team-1.proj-1.src-1:3.7': EVENT_TYPE.SSE}, True),
    ):
        conn = _make_conn(account_info=_account_info(), server=server, monitors=monitors)
        event_type = EVENT_TYPE.SSE if any(key.endswith('.7') for key in monitors) else EVENT_TYPE.SUMMARY
        body = {'pipeId': 7} if event_type == EVENT_TYPE.SSE else {}
        await MonitorCommands.send_task_event(conn, event_type, KEY, {'event': 'status', 'body': body})
        assert conn.send_event.await_count == (1 if delivered else 0), monitors


def test_a_runs_monitor_keys_are_its_own_its_projects_and_its_pinned_versions():
    """One definition of the keys a run's events reach: its own key first, then the wider ones."""
    from ai.modules.task.commands.cmd_monitor import control_monitor_keys

    assert control_monitor_keys(_control()) == ['p.dev.user-1.proj-1.src-1', 'p.dev.user-1.proj-1.*', BY_TOKEN]
    assert control_monitor_keys(_control(run_kind='deploy', owner_kind='team', pinned_version=3)) == [
        'p.deploy.team-1.proj-1.src-1:3',
        'p.deploy.team-1.proj-1.*',
        'p.deploy.team-1.proj-1.*:3',
        BY_TOKEN,
    ]


@pytest.mark.parametrize(
    'key, watching',
    [
        ('p.deploy.team-1.proj-1.src-1:3', True),
        ('p.deploy.team-1.proj-1.*', True),
        ('p.deploy.team-1.proj-1.*:3', True),
        ('p.deploy.team-1.proj-1.src-1:3.7', True),
        (BY_TOKEN, True),
        (f'{BY_TOKEN}.7', True),
        ('*', False),
        ('p.deploy.team-1.proj-1.src-1', False),
        ('p.deploy.team-1.proj-1.src-2', False),
        ('p.dev.user-1.proj-1.src-1', False),
    ],
)
def test_a_connection_watches_a_run_when_a_subscription_names_it(key, watching):
    """The keys delivery uses, or a pipe under the run's own: never the bare wildcard, another source or version."""
    pinned = _control(run_kind='deploy', owner_kind='team', pinned_version=3)
    conn = _make_conn(account_info=_account_info(), monitors={key: EVENT_TYPE.SUMMARY})

    assert MonitorCommands.watches(conn, pinned) is watching


@pytest.mark.asyncio
async def test_send_task_event_merges_global_wildcard_and_project_subscriptions():
    """When both '*' and a project key match, their bitmasks are OR-ed."""
    server = MagicMock()
    server.control_by_key = MagicMock(return_value=_control())
    conn = _make_conn(
        account_info=_account_info(),
        server=server,
        monitors={
            '*': EVENT_TYPE.TASK,
            'p.dev.user-1.proj-1.src-1': EVENT_TYPE.SUMMARY,
        },
    )
    # SUMMARY only matches the project key — but the merge ensures it fires.
    await MonitorCommands.send_task_event(conn, EVENT_TYPE.SUMMARY, KEY, {'event': 'status', 'body': {}})
    conn.send_event.assert_awaited_once()


@pytest.mark.asyncio
async def test_send_task_event_checks_data_permission_for_sse():
    """SSE of a run seen through the team view requires task.data permission, not task.monitor."""
    server = MagicMock()
    teammate_run = _control(run_kind='deploy', owner_kind='team')
    teammate_run.caller_id = 'user-2'
    server.control_by_key = MagicMock(return_value=teammate_run)
    conn = _make_conn(
        account_info=_account_info(),
        server=server,
        monitors={'*': EVENT_TYPE.SSE},
    )
    await MonitorCommands.send_task_event(conn, EVENT_TYPE.SSE, KEY, {'event': 'x', 'body': {}})
    conn.verify_permission.assert_called_with('task.data')


def _org_control(*, caller_id='user-1'):
    """An @org run of org-1 that runs for ``caller_id`` (plan 8.3: org-owned, one control per caller)."""
    control = _control(run_kind='deploy', owner_kind='org', team_id='')
    control.owner_id = 'org-1'
    control.owner = '=org/org-1'
    control.caller_id = caller_id
    return control


def _org_admin():
    """An org admin of org-1 (full permissions on every org-owned run)."""
    account = _account_info()
    account.organization['permissions'] = ['org.admin']
    return account


@pytest.mark.asyncio
async def test_an_org_runs_caller_receives_its_own_events_and_another_member_none():
    """The caller of an @org run sees their own run in full (run_view 'own'); another member of the org nothing."""
    server = MagicMock()
    server.control_by_key = MagicMock(return_value=_org_control())
    conn = _make_conn(account_info=_account_info(), server=server, monitors={'*': EVENT_TYPE.SUMMARY | EVENT_TYPE.SSE})
    await MonitorCommands.send_task_event(conn, EVENT_TYPE.SUMMARY, KEY, {'event': 'status', 'body': {}})
    conn.send_event.assert_awaited_once()
    await MonitorCommands.send_task_event(conn, EVENT_TYPE.SSE, KEY, {'event': 'sse', 'body': {}})
    assert conn.send_event.await_count == 2

    # Another member of the org, even one holding task.monitor and task.data on a team, receives nothing of it
    other = _make_conn(
        account_info=_account_info(user_id='user-2'), server=server, monitors={'*': EVENT_TYPE.SUMMARY | EVENT_TYPE.SSE}
    )
    for event_type in (EVENT_TYPE.SUMMARY, EVENT_TYPE.SSE):
        await MonitorCommands.send_task_event(other, event_type, KEY, {'event': 'x', 'body': {}})
    other.send_event.assert_not_called()

    # An org admin watches it (plan 8.3)
    admin = _make_conn(account_info=_org_admin(), server=server, monitors={'*': EVENT_TYPE.SUMMARY})
    await MonitorCommands.send_task_event(admin, EVENT_TYPE.SUMMARY, KEY, {'event': 'status', 'body': {}})
    admin.send_event.assert_awaited_once()


@pytest.mark.asyncio
async def test_the_catch_up_holds_an_org_run_to_the_live_rule():
    """The TASK list and the SUMMARY snapshot follow run_view: another member gets nothing, the caller and an admin get it."""
    status_dict = {'state': TASK_STATE.RUNNING.value, 'name': 'Org run'}
    status = SimpleNamespace(**status_dict, model_dump=lambda: dict(status_dict))
    control = _org_control()
    control.task = MagicMock()
    control.task.get_status = MagicMock(return_value=status)
    control.task.shared = False
    control.status_view = lambda: dict(status_dict)
    control.project_status = lambda body, shared, tokens=None, advisory=None: body
    server = MagicMock()
    server._task_control = {'org.org-1.user-1.acme.proj-1.src-1': control}

    member = _make_conn(account_info=_account_info(user_id='user-2'), server=server)
    await MonitorCommands._send_updates(member, control, EVENT_TYPE.NONE, EVENT_TYPE.TASK)
    _, kwargs = member.send_event.await_args
    assert kwargs['body']['tasks'] == []
    member.send_event.reset_mock()
    await MonitorCommands._send_updates(member, control, EVENT_TYPE.NONE, EVENT_TYPE.SUMMARY)
    member.send_event.assert_not_called()

    # The caller it runs for sees their own run (it was left out before)
    caller = _make_conn(account_info=_account_info(), server=server)
    await MonitorCommands._send_updates(caller, control, EVENT_TYPE.NONE, EVENT_TYPE.TASK)
    _, kwargs = caller.send_event.await_args
    assert [task['id'] for task in kwargs['body']['tasks']] == ['task-1']

    admin = _make_conn(account_info=_org_admin(), server=server)
    await MonitorCommands._send_updates(admin, control, EVENT_TYPE.NONE, EVENT_TYPE.TASK)
    _, kwargs = admin.send_event.await_args
    assert [task['id'] for task in kwargs['body']['tasks']] == ['task-1']
    # The same fixture serves the SUMMARY snapshot, so the member's empty answer above is the gate's
    admin.send_event.reset_mock()
    await MonitorCommands._send_updates(admin, control, EVENT_TYPE.NONE, EVENT_TYPE.SUMMARY)
    _, kwargs = admin.send_event.await_args
    assert kwargs['event'] == 'apaevt_status_update'
    assert {name: kwargs['body'][name] for name in status_dict} == status_dict


@pytest.mark.asyncio
async def test_send_task_event_pipe_scoped_subscription():
    """A p.<proj>.<src>.<pipe> subscription matches when the event body carries that pipe_id."""
    server = MagicMock()
    server.control_by_key = MagicMock(return_value=_control())
    conn = _make_conn(
        account_info=_account_info(),
        server=server,
        monitors={'p.dev.user-1.proj-1.src-1.42': EVENT_TYPE.SSE},
    )
    await MonitorCommands.send_task_event(
        conn, EVENT_TYPE.SSE, KEY, {'event': 'sse', 'body': {'pipeId': 42, 'message': 'hi'}}
    )
    conn.send_event.assert_awaited_once()


def _team_run(*, caller_id, team_id='team-1', task_id='task-1'):
    """A run of ``team_id``'s publication that runs for ``caller_id`` (one control per caller)."""
    control = _control(run_kind='deploy', owner_kind='team', team_id=team_id, task_id=task_id)
    control.caller_id = caller_id
    return control


def _member_of(*teams, user_id='user-1'):
    """A person holding the given permissions on each team: ``(team_id, [permissions])`` pairs."""
    account = _account_info(user_id=user_id)
    account.organization['teams'] = [{'id': team, 'permissions': list(perms)} for team, perms in teams]
    return account


async def _delivered(account, control, event_type=EVENT_TYPE.FLOW, *, monitors=None, direct=False, verify=None):
    """Deliver one event of ``control`` to a connection of ``account``; True when it was sent."""
    server = MagicMock()
    server.control_by_key = MagicMock(return_value=control)
    conn = _make_conn(account_info=account, server=server, monitors={'*': event_type} if monitors is None else monitors)
    if verify is not None:
        conn.verify_permission = MagicMock(side_effect=verify)
    await MonitorCommands.send_task_event(conn, event_type, KEY, {'event': 'apaevt_flow', 'body': {}}, direct=direct)
    return conn.send_event.await_count == 1


@pytest.mark.asyncio
async def test_a_plain_org_caller_holding_only_task_data_receives_their_own_flow():
    """Break (b): the opener of an org run whose credential holds task.data alone receives its own flow."""
    caller = _member_of(('team-1', ['task.data']))
    assert await _delivered(caller, _org_control(), direct=True, verify=_deny_monitor)
    assert await _delivered(caller, _org_control(), verify=_deny_monitor)
    # A credential holding neither still receives nothing
    assert not await _delivered(caller, _org_control(), direct=True, verify=_deny_monitor_and_data)


@pytest.mark.asyncio
async def test_an_org_admin_receives_a_members_sent_run_as_their_me_run():
    """A member's sent run and their @me run are both the org's to watch: an admin sees one as the other."""
    sent = _control(user_id='user-2', run_kind='dev')
    me = _control(user_id='user-2', run_kind='deploy', owner_kind='user')
    for run in (sent, me):
        run.orgId = 'org-1'
    assert await _delivered(_org_admin(), sent)
    assert await _delivered(_org_admin(), me)


@pytest.mark.asyncio
async def test_a_task_monitor_holder_on_team_t_receives_ts_runs_and_not_team_us():
    """task.monitor on T is the team view of T: another caller's run of T is delivered, of U never."""
    watcher = _member_of(('team-1', ['task.monitor']), ('team-2', ['task.data']))
    assert await _delivered(watcher, _team_run(caller_id='user-2', team_id='team-1'))
    assert not await _delivered(watcher, _team_run(caller_id='user-2', team_id='team-2'))


@pytest.mark.asyncio
async def test_a_team_admin_receives_the_teams_runs_but_no_members_personal_run():
    """team.admin is the team view too; a member's personal run on that team stays the member's."""
    admin = _member_of(('team-1', ['team.admin']))
    assert await _delivered(admin, _team_run(caller_id='user-2'))
    # Failing first: the credential was asked for task.monitor alone, so an admin's key holding team.admin and
    # neither task.monitor nor task.data was refused the team's runs its own view grants
    assert await _delivered(admin, _team_run(caller_id='user-2'), verify=_deny_monitor_and_data)
    personal = _control(user_id='user-2', run_kind='deploy', owner_kind='user')
    assert not await _delivered(admin, personal)


@pytest.mark.asyncio
async def test_a_member_without_the_view_receives_nothing_of_another_caller():
    """A plain member gets their own run of the team and nothing of a teammate's, even as the direct opener."""
    member = _member_of(('team-1', ['task.data', 'task.control']))
    assert await _delivered(member, _team_run(caller_id='user-1'), verify=_deny_monitor)
    assert not await _delivered(member, _team_run(caller_id='user-2'))
    assert not await _delivered(member, _team_run(caller_id='user-2'), direct=True)


@pytest.mark.asyncio
async def test_a_wildcard_subscription_receives_exactly_the_runs_its_person_sees():
    """'*' carries the union of own, team view and org view, and nothing else."""
    person = _member_of(('team-1', ['task.monitor']), ('team-2', ['task.data']))
    runs = {
        'own team-2 run': (_team_run(caller_id='user-1', team_id='team-2'), True),
        'team-1 teammate': (_team_run(caller_id='user-2', team_id='team-1'), True),
        'team-2 teammate': (_team_run(caller_id='user-2', team_id='team-2'), False),
        'own org run': (_org_control(caller_id='user-1'), True),
        'org run of another': (_org_control(caller_id='user-2'), False),
        'teammate personal': (_control(user_id='user-2', team_id='team-1'), False),
    }
    for name, (control, seen) in runs.items():
        assert await _delivered(person, control, EVENT_TYPE.SUMMARY) is seen, name


@pytest.mark.asyncio
async def test_a_task_data_member_hears_no_other_callers_run_of_the_team_sse_included():
    """A member whose role is task.data alone receives neither the flow nor the SSE of a teammate's run."""
    member = _member_of(('team-1', ['task.data']))
    for event_type in (EVENT_TYPE.FLOW, EVENT_TYPE.SSE):
        assert not await _delivered(member, _team_run(caller_id='user-2'), event_type, verify=_deny_monitor)
    # The team view (task.monitor) receives the same run's SSE
    watcher = _member_of(('team-1', ['task.monitor', 'task.data']), user_id='user-3')
    assert await _delivered(watcher, _team_run(caller_id='user-2'), EVENT_TYPE.SSE)


@pytest.mark.asyncio
async def test_a_task_data_member_receives_the_flow_and_sse_of_their_own_team_run():
    """The same member, whose credential holds no task.monitor, receives every event of the run that runs for them."""
    member = _member_of(('team-1', ['task.data']))
    for event_type in (EVENT_TYPE.FLOW, EVENT_TYPE.SSE):
        assert await _delivered(member, _team_run(caller_id='user-1'), event_type, verify=_deny_monitor)


@pytest.mark.asyncio
async def test_a_team_run_with_no_caller_reaches_the_team_view_only():
    """A schedule's or run-now's run runs for nobody: a task.data member hears none of it, the team view all of it."""
    member = _member_of(('team-1', ['task.data']))
    for event_type in (EVENT_TYPE.FLOW, EVENT_TYPE.SSE):
        assert not await _delivered(member, _team_run(caller_id=''), event_type, verify=_deny_monitor)
    watcher = _member_of(('team-1', ['task.monitor']), user_id='user-3')
    assert await _delivered(watcher, _team_run(caller_id=''))


# ---------------------------------------------------------------------------
# _send_updates — catch-up SUMMARY / TASK branches
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_send_updates_summary_with_running_control():
    """Newly-enabled SUMMARY bit emits an apaevt_status_update for the running task."""
    status_dict = {'name': 'task-1', 'state': 3}
    status = MagicMock()
    status.model_dump = MagicMock(return_value=status_dict)
    task = MagicMock()
    task.get_status = MagicMock(return_value=status)
    task.shared = False
    # The caller's own run, on a private engine whose status passes through
    # the projection unchanged
    control = _control()
    control.task = task
    control.status_view = lambda: dict(status_dict)

    conn = _make_conn(account_info=_account_info())
    await MonitorCommands._send_updates(conn, control, EVENT_TYPE.NONE, EVENT_TYPE.SUMMARY)

    conn.send_event.assert_awaited_once()
    args, kwargs = conn.send_event.await_args
    assert kwargs['event'] == 'apaevt_status_update'
    assert kwargs['id'] == 'task-1'
    # The status as the control reads it, with the identity a live status update carries
    body = kwargs['body']
    assert {name: body[name] for name in status_dict} == status_dict
    assert body['runKind'] == 'dev' and body['controlId'] == KEY and body['rung'] == 'me'
    assert body['project_id'] == 'proj-1' and body['source'] == 'src-1' and body['address'] == ADDRESS


@pytest.mark.asyncio
async def test_the_current_status_of_a_publications_run_says_it_is_one():
    """The status a newly enabled SUMMARY sends for a publication's run names it a deploy run, as its live status does.

    A canvas tells the person's sent run from a publication's by ``runKind``: an unstamped status was drawn as
    the sent run's, with a Stop that ended the publication's run.
    """
    control = _control(run_kind='deploy', owner_kind='user')
    control.status_view = lambda: {'name': 'example', 'state': 3}

    conn = _make_conn(account_info=_account_info())
    await MonitorCommands._send_updates(conn, control, EVENT_TYPE.NONE, EVENT_TYPE.SUMMARY)

    body = conn.send_event.await_args.kwargs['body']
    assert body['runKind'] == 'deploy'
    assert body['rung'] == 'me' and body['controlId'] == KEY and body['audience'] == '=user/user-1'


@pytest.mark.asyncio
async def test_the_current_status_carries_the_controls_own_measured_counts():
    """R520: the status a newly enabled SUMMARY sends is projected with the control's own_advisory(), as the live one is."""
    counts = {'llm.input:deepseek:deepseek-chat': 120}
    status = MagicMock()
    status.model_dump = MagicMock(return_value={'name': 'task-1', 'state': 3})
    task = MagicMock()
    task.get_status = MagicMock(return_value=status)
    task.shared = False
    control = _control()
    control.task = task
    control.moved = False
    control.own_advisory = lambda: counts
    projected = []

    def project(body, shared, tokens=None, advisory=None, *, multi_holder=False):
        projected.append(advisory)
        return {**body, 'advisoryUsage': dict(advisory or {})}

    control.project_status = project
    control.status_view = lambda: TaskControl.status_view(control)

    conn = _make_conn(account_info=_account_info())
    await MonitorCommands._send_updates(conn, control, EVENT_TYPE.NONE, EVENT_TYPE.SUMMARY)

    assert projected == [counts]
    assert conn.send_event.await_args.kwargs['body']['advisoryUsage'] == counts


@pytest.mark.asyncio
async def test_send_updates_summary_uses_moved_status_view():
    """Initial SUMMARY on a moved control sends the stopped awaitingRequestAfterRestart view, not the old engine's."""
    control = _control()
    control.moved = True
    control.display_name = 'Moved pipe'
    control.task = MagicMock()
    control.task.get_status.side_effect = AssertionError('moved control must not read old engine status')
    control.project_status = lambda body, shared, tokens=None, advisory=None: body
    control.status_view = lambda: TaskControl.status_view(control)

    conn = _make_conn(account_info=_account_info())
    await MonitorCommands._send_updates(conn, control, EVENT_TYPE.NONE, EVENT_TYPE.SUMMARY)

    body = conn.send_event.await_args.kwargs['body']
    assert body['awaitingRequestAfterRestart'] is True
    assert body['state'] == TASK_STATE.CANCELLED.value
    assert body['completed'] is True


@pytest.mark.asyncio
async def test_send_updates_summary_without_control_sends_empty_state():
    """If the task is not running but project_id/source are known, send an empty state."""
    conn = _make_conn()
    await MonitorCommands._send_updates(
        conn,
        None,
        EVENT_TYPE.NONE,
        EVENT_TYPE.SUMMARY,
        project_id='proj-1',
        source='src-1',
    )
    conn.send_event.assert_awaited_once()
    args, kwargs = conn.send_event.await_args
    assert kwargs['id'] == 'proj-1.src-1'


@pytest.mark.asyncio
async def test_a_project_subscription_of_one_continuum_that_finds_another_sends_the_empty_status():
    """A default (sent-pipeline) subscription whose lookup finds the caller's personal deploy sends the dev "not running"."""
    deploy, server = _running_control()
    deploy.run_kind = 'deploy'
    server.resolve_target = AsyncMock(return_value=SimpleNamespace(control=deploy))
    server.broadcast_server_event = AsyncMock()
    conn = _make_conn(account_info=_account_info(), server=server)

    event_id = await MonitorCommands.set_monitor(conn, project_id='proj-1', source='src-1', type=EVENT_TYPE.SUMMARY)

    assert event_id is None and list(conn._monitors) == ['p.dev.user-1.proj-1.src-1']
    deploy.task.get_status.assert_not_called()
    conn.send_event.assert_awaited_once()
    kwargs = conn.send_event.await_args.kwargs
    assert kwargs['id'] == 'proj-1.src-1' and kwargs['body']['state'] == TASK_STATE.NONE.value


@pytest.mark.asyncio
async def test_send_updates_no_new_bits_is_noop():
    """If curr equals prev, no events are sent."""
    conn = _make_conn()
    await MonitorCommands._send_updates(conn, None, EVENT_TYPE.SUMMARY, EVENT_TYPE.SUMMARY)
    conn.send_event.assert_not_called()


def _deny_monitor(perm):
    """Stand in for verify_permission on a data key: it holds task.data and nothing else (no task.monitor, team.admin)."""
    if perm != 'task.data':
        raise PermissionError(f'Permission {perm!r} denied')


def _deny_monitor_and_data(perm):
    """Stand in for verify_permission on a credential that holds neither task.monitor nor task.data."""
    if perm in ('task.monitor', 'task.data'):
        raise PermissionError(f'Permission {perm!r} denied')


def _running_control():
    """Build the caller's own running dev run, registered on a server stub."""
    control = _control()
    control.task = MagicMock()
    control.task.get_status = MagicMock(return_value=SimpleNamespace(state=TASK_STATE.RUNNING.value, name='My run'))
    # The caller's view of it (TaskControl.status_view, the projection every list reads)
    control.status_view = lambda: vars(control.task.get_status())
    server = MagicMock()
    server._task_control = {'dev.user-1.acme.proj-1.src-1': control}
    return control, server


@pytest.mark.asyncio
async def test_send_updates_summary_withheld_without_monitor_permission():
    """Without task.monitor or task.data, a newly-enabled SUMMARY bit sends no snapshot of the running task."""
    control, server = _running_control()
    conn = _make_conn(account_info=_account_info(), server=server)
    conn.verify_permission = MagicMock(side_effect=_deny_monitor_and_data)

    # project_id/source are given too: a running task must not fall through
    # to the "not running" state either.
    await MonitorCommands._send_updates(
        conn, control, EVENT_TYPE.NONE, EVENT_TYPE.SUMMARY, project_id='proj-1', source='src-1'
    )

    conn.verify_permission.assert_any_call('task.monitor')
    control.task.get_status.assert_not_called()
    conn.send_event.assert_not_called()


@pytest.mark.asyncio
async def test_send_updates_task_list_withheld_without_monitor_permission():
    """Without task.monitor or task.data, a newly-enabled TASK bit sends no active-task list."""
    control, server = _running_control()
    conn = _make_conn(account_info=_account_info(), server=server)
    conn.verify_permission = MagicMock(side_effect=_deny_monitor_and_data)

    await MonitorCommands._send_updates(conn, control, EVENT_TYPE.NONE, EVENT_TYPE.TASK)

    conn.verify_permission.assert_any_call('task.monitor')
    conn.send_event.assert_not_called()


@pytest.mark.asyncio
async def test_a_data_key_catches_up_on_its_own_run_and_no_one_elses():
    """A credential holding task.data alone lists its own running run, never a teammate's team run."""
    control, server = _running_control()
    teammate = _control(run_kind='deploy', owner_kind='team', task_id='task-2')
    teammate.caller_id = 'user-2'
    teammate.task = control.task
    teammate.status_view = control.status_view
    server._task_control['team.team-1.user-2.acme.proj-1.src-1'] = teammate
    conn = _make_conn(account_info=_account_info(), server=server)
    conn.verify_permission = MagicMock(side_effect=_deny_monitor)

    await MonitorCommands._send_updates(conn, control, EVENT_TYPE.NONE, EVENT_TYPE.TASK)

    _, kwargs = conn.send_event.await_args
    assert [task['id'] for task in kwargs['body']['tasks']] == ['task-1']


@pytest.mark.asyncio
async def test_send_updates_task_list_sent_with_monitor_permission():
    """With task.monitor, a newly-enabled TASK bit lists the caller's active runs."""
    control, server = _running_control()
    conn = _make_conn(account_info=_account_info(), server=server)

    await MonitorCommands._send_updates(conn, control, EVENT_TYPE.NONE, EVENT_TYPE.TASK)

    conn.send_event.assert_awaited_once()
    _, kwargs = conn.send_event.await_args
    assert kwargs['event'] == 'apaevt_task'
    assert kwargs['body']['action'] == 'running'
    assert [task['id'] for task in kwargs['body']['tasks']] == ['task-1']
    # Each row names its control as the begin and end events do, so a client can match them (R60)
    assert [task['controlId'] for task in kwargs['body']['tasks']] == [control.control_id]


# ---------------------------------------------------------------------------
# set_monitor
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_set_monitor_wildcard_token():
    """token='*' registers the global wildcard with the given EVENT_TYPE."""
    server = MagicMock()
    server.broadcast_server_event = AsyncMock()
    conn = _make_conn(account_info=_account_info(), server=server)
    result = await MonitorCommands.set_monitor(conn, token='*', type=EVENT_TYPE.SUMMARY)
    assert result is None  # no event_id for wildcard
    assert conn._monitors == {'*': EVENT_TYPE.SUMMARY}


@pytest.mark.asyncio
async def test_set_monitor_with_token_resolves_to_project_key():
    """When an address is supplied, the registry key names the resolved control."""
    server = MagicMock()
    server.resolve_target = AsyncMock(return_value=SimpleNamespace(control=_control()))
    server.broadcast_server_event = AsyncMock()
    conn = _make_conn(account_info=_account_info(), server=server)
    event_id = await MonitorCommands.set_monitor(conn, token=ADDRESS, type=EVENT_TYPE.SUMMARY)
    assert event_id == 'task-1'
    assert list(conn._monitors) == [BY_TOKEN]


@pytest.mark.asyncio
async def test_set_monitor_unsubscribe_removes_key():
    """Setting EVENT_TYPE.NONE deletes the key from the registry."""
    server = MagicMock()
    server.resolve_target = AsyncMock(return_value=SimpleNamespace(control=_control()))
    server.broadcast_server_event = AsyncMock()
    conn = _make_conn(
        account_info=_account_info(),
        server=server,
        monitors={BY_TOKEN: EVENT_TYPE.SUMMARY},
    )
    await MonitorCommands.set_monitor(conn, token=ADDRESS, type=EVENT_TYPE.NONE)
    assert BY_TOKEN not in conn._monitors


@pytest.mark.asyncio
async def test_set_monitor_rejects_token_and_project_id_together():
    """Specifying BOTH token and project_id raises ValueError."""
    conn = _make_conn(account_info=_account_info())
    with pytest.raises(ValueError, match='either token or project_id/source'):
        await MonitorCommands.set_monitor(conn, token=ADDRESS, project_id='proj-1', source='src-1')


@pytest.mark.asyncio
async def test_set_monitor_rejects_no_target():
    """Neither token nor project_id/source given raises ValueError."""
    conn = _make_conn(account_info=_account_info())
    with pytest.raises(ValueError, match='either token or project_id/source'):
        await MonitorCommands.set_monitor(conn)


@pytest.mark.asyncio
async def test_set_monitor_with_pipe_id_narrows_key():
    """A pipe_id appends '.<pipe_id>' to the registry key."""
    server = MagicMock()
    server.resolve_target = AsyncMock(return_value=SimpleNamespace(control=_control()))
    server.broadcast_server_event = AsyncMock()
    conn = _make_conn(account_info=_account_info(), server=server)
    await MonitorCommands.set_monitor(conn, token=ADDRESS, type=EVENT_TYPE.SUMMARY, pipe_id=42)
    assert f'{BY_TOKEN}.42' in conn._monitors


@pytest.mark.asyncio
async def test_set_monitor_cross_tenant_token_raises():
    """An address the resolver refuses for this caller raises PermissionError
    and registers nothing — the resolver's verdict is final here.
    """
    server = MagicMock()
    server.resolve_target = AsyncMock(side_effect=PermissionError('Access denied: no permissions for this task'))
    conn = _make_conn(account_info=_account_info(user_id='user-1'), server=server)
    with pytest.raises(PermissionError, match='Access denied'):
        await MonitorCommands.set_monitor(conn, token=ADDRESS, type=EVENT_TYPE.SUMMARY)
    server.resolve_target.assert_awaited_once_with(conn._account_info, ADDRESS, 'task.monitor', mode=RESOLVE_ATTACH)
    assert conn._monitors == {}


def _replaced_while_resolving(conn, asked):
    """A resolver that answers for the session it was asked for while a second auth replaces the connection's."""

    async def resolve_target(account_info, target, perm, mode=None):
        asked.append(account_info)
        # What TaskConn._end_session and on_auth do to the connection
        conn._session_epoch += 1
        conn._monitors.clear()
        conn._account_info = _account_info(user_id='user-2', team_id='team-9')
        return SimpleNamespace(control=_control())

    return resolve_target


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'scope',
    [{'token': ADDRESS}, {'project_id': 'proj-1', 'source': 'src-1'}],
    ids=['by token', 'by project and source'],
)
async def test_set_monitor_registers_nothing_when_the_session_is_replaced_while_it_resolves(scope):
    """R314: the key and the control are the asking session's; a second auth during the resolver's await
    leaves no subscription (its events) on the next session's connection, and sends it nothing.
    """
    from ai.modules.task.types import SessionChanged

    server = MagicMock()
    server.broadcast_server_event = AsyncMock()
    conn = _make_conn(account_info=_account_info(user_id='user-1'), server=server)
    conn._session_epoch = 0
    info, asked = conn._account_info, []
    server.resolve_target = _replaced_while_resolving(conn, asked)

    with pytest.raises(SessionChanged, match='session changed.*set it again'):
        await MonitorCommands.set_monitor(conn, type=EVENT_TYPE.SUMMARY, **scope)
    assert asked == [info]
    assert conn._monitors == {}
    conn.send_event.assert_not_called()
    server.broadcast_server_event.assert_not_called()


@pytest.mark.asyncio
async def test_set_monitor_sends_no_catch_up_when_the_session_is_replaced_after_it_registered():
    """A second auth during the dashboard broadcast clears the subscription; the catch-up of the previous
    session's run is not sent to the next one.
    """
    from ai.modules.task.types import SessionChanged

    server = MagicMock()
    server.resolve_target = AsyncMock(return_value=SimpleNamespace(control=_control()))
    conn = _make_conn(account_info=_account_info(user_id='user-1'), server=server)
    conn._session_epoch = 0
    conn._send_updates = AsyncMock()

    async def broadcast_then_replaced(*args, **kwargs):
        conn._session_epoch += 1
        conn._monitors.clear()
        conn._account_info = _account_info(user_id='user-2', team_id='team-9')

    server.broadcast_server_event = broadcast_then_replaced
    with pytest.raises(SessionChanged, match='session changed'):
        await MonitorCommands.set_monitor(conn, token=ADDRESS, type=EVENT_TYPE.SUMMARY)
    assert conn._monitors == {}
    conn._send_updates.assert_not_awaited()


@pytest.mark.asyncio
async def test_set_monitor_reports_no_unsubscribe_to_a_session_that_replaced_it_during_the_broadcast():
    """The removal is done and stays done; its completion (the control's id, the success reply) is the asking
    session's alone. An unchanged session still gets it.
    """
    from ai.modules.task.types import SessionChanged

    key = BY_TOKEN
    server = MagicMock()
    server.resolve_target = AsyncMock(return_value=SimpleNamespace(control=_control()))
    conn = _make_conn(account_info=_account_info(user_id='user-1'), server=server, monitors={key: EVENT_TYPE.SUMMARY})
    conn._session_epoch = 0

    async def broadcast_then_replaced(*args, **kwargs):
        conn._session_epoch += 1
        conn._account_info = _account_info(user_id='user-2', team_id='team-9')

    server.broadcast_server_event = broadcast_then_replaced
    with pytest.raises(SessionChanged, match='session changed'):
        await MonitorCommands.set_monitor(conn, token=ADDRESS, type=EVENT_TYPE.NONE)
    assert key not in conn._monitors

    # The same unsubscribe in a session nothing replaced answers as before
    server.broadcast_server_event = AsyncMock()
    conn._monitors[key] = EVENT_TYPE.SUMMARY
    assert await MonitorCommands.set_monitor(conn, token=ADDRESS, type=EVENT_TYPE.NONE) == 'task-1'


@pytest.mark.asyncio
async def test_set_monitor_sends_no_running_snapshot_to_a_session_that_replaced_it_during_the_lock_wait():
    """A TASK catch-up waits for the lifecycle order: a second auth during that wait is refused after the lock is
    taken, so the replacing session (which may monitor too) is sent no snapshot and gets no success.
    """
    from ai.modules.task.types import SessionChanged

    server = MagicMock()
    server.resolve_target = AsyncMock(return_value=SimpleNamespace(control=_control()))
    server.broadcast_server_event = AsyncMock()
    conn = _make_conn(account_info=_account_info(user_id='user-1'), server=server)
    conn._session_epoch = 0
    conn._send_running_snapshot = AsyncMock()

    await conn._task_order.acquire()
    pending = asyncio.ensure_future(MonitorCommands.set_monitor(conn, token=ADDRESS, type=EVENT_TYPE.TASK))
    for _ in range(10):
        await asyncio.sleep(0)
    assert not pending.done()
    # A second auth while the catch-up waits; the replacing session may monitor as well
    conn._session_epoch += 1
    conn._monitors.clear()
    conn._account_info = _account_info(user_id='user-2', team_id='team-9')
    conn._task_order.release()

    with pytest.raises(SessionChanged, match='session changed'):
        await pending
    conn._send_running_snapshot.assert_not_awaited()


# ---------------------------------------------------------------------------
# on_rrext_monitor — argument parsing
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_on_rrext_monitor_with_string_list_types():
    """A list of EVENT_TYPE name strings is converted to a bitmask."""
    server = MagicMock()
    server.resolve_target = AsyncMock(return_value=SimpleNamespace(control=_control()))
    server.broadcast_server_event = AsyncMock()
    conn = _make_conn(account_info=_account_info(), server=server)
    conn.get_token_slot = MagicMock(return_value=ADDRESS)

    request = {'arguments': {'types': ['SUMMARY', 'TASK']}}
    await MonitorCommands.on_rrext_monitor(conn, request)

    monitor_value = conn._monitors.get(BY_TOKEN)
    assert monitor_value is not None
    assert monitor_value & EVENT_TYPE.SUMMARY
    assert monitor_value & EVENT_TYPE.TASK


@pytest.mark.asyncio
async def test_on_rrext_monitor_with_int_types():
    """An int `types` value is used directly as the bitmask."""
    server = MagicMock()
    server.resolve_target = AsyncMock(return_value=SimpleNamespace(control=_control()))
    server.broadcast_server_event = AsyncMock()
    conn = _make_conn(account_info=_account_info(), server=server)
    conn.get_token_slot = MagicMock(return_value=ADDRESS)

    request = {'arguments': {'types': EVENT_TYPE.SUMMARY.value}}
    await MonitorCommands.on_rrext_monitor(conn, request)
    assert conn._monitors.get(BY_TOKEN) == EVENT_TYPE.SUMMARY


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('arguments', 'expected'),
    [
        ({'types': 36.0}, EVENT_TYPE.SUMMARY | EVENT_TYPE.TASK),
        ({'types': 4.0}, EVENT_TYPE.SUMMARY),
        ({'types': '36'}, EVENT_TYPE.SUMMARY | EVENT_TYPE.TASK),
        ({'listenType': 36.0}, EVENT_TYPE.SUMMARY | EVENT_TYPE.TASK),
        ({'listenType': '32'}, EVENT_TYPE.TASK),
    ],
)
async def test_on_rrext_monitor_accepts_whole_float_and_digit_str_bitmasks(arguments, expected):
    """Whole-number floats and digit strings subscribe consistently across types and listenType."""
    conn = _make_conn(account_info=_account_info())
    conn.set_monitor = AsyncMock()
    conn.get_token_slot = MagicMock(return_value=ADDRESS)

    await MonitorCommands.on_rrext_monitor(conn, {'arguments': arguments})
    assert conn.set_monitor.await_args.kwargs['type'] == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'arguments',
    [
        {'types': True},
        {'types': False},
        {'types': 32.5},
        {'types': float('nan')},
        {'types': float('inf')},
        {'types': {'TASK': 1}},
        {'listenType': True},
        {'listenType': False},
        {'listenType': 32.5},
        {'listenType': {'TASK': 1}},
    ],
)
async def test_on_rrext_monitor_rejects_bool_fractional_float_and_object_bitmasks(arguments):
    """Booleans, non-whole floats, and objects are rejected without touching subscriptions."""
    from ai.modules.task.types import TaskError

    conn = _make_conn(account_info=_account_info())
    conn.set_monitor = AsyncMock()
    conn.get_token_slot = MagicMock(return_value=ADDRESS)

    with pytest.raises(TaskError) as raised:
        await MonitorCommands.on_rrext_monitor(conn, {'arguments': arguments})
    assert raised.value.code == TaskError.INVALID_ARGUMENT
    assert raised.value.field == next(iter(arguments))
    conn.set_monitor.assert_not_awaited()


@pytest.mark.asyncio
async def test_on_rrext_monitor_rejects_unknown_string_in_list_and_preserves_subscription():
    """An unknown name in types raises TASK_INVALID_ARGUMENT and leaves any existing monitor untouched."""
    from ai.modules.task.types import TaskError

    server = MagicMock()
    server.resolve_target = AsyncMock(return_value=SimpleNamespace(control=_control()))
    server.broadcast_server_event = AsyncMock()
    conn = _make_conn(account_info=_account_info(), server=server)
    conn.get_token_slot = MagicMock(return_value=ADDRESS)
    key = BY_TOKEN
    conn._monitors[key] = EVENT_TYPE.TASK | EVENT_TYPE.SUMMARY

    for bad_types in (
        ['SUMMARY', 'NOPE_NOT_AN_EVENT'],
        ['apaevt_status_upload', 'apaevt_status_error'],
        'TASK',
        '²',
        True,
        [123],
        4096,
        -1,
    ):
        with pytest.raises(TaskError) as raised:
            await MonitorCommands.on_rrext_monitor(conn, {'arguments': {'types': bad_types}})
        assert raised.value.code == TaskError.INVALID_ARGUMENT
        assert raised.value.field == 'types'
        assert conn._monitors[key] == (EVENT_TYPE.TASK | EVENT_TYPE.SUMMARY)

    # Explicit empty list still unsubscribes cleanly
    await MonitorCommands.on_rrext_monitor(conn, {'arguments': {'types': []}})
    assert key not in conn._monitors


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('team', 'scope'),
    [
        # A deployment row's teamId (its audience, plan 2.5) passed back unchanged
        ('=team/team-1', ('team-1', 'deploy')),
        ('=user/user-1', ('', 'deploy')),
        # A team id, as before
        ('team-1', ('team-1', '')),
    ],
)
async def test_on_rrext_monitor_reads_a_rows_audience_as_its_deploy_scope(team, scope):
    conn = _make_conn(account_info=_account_info())
    conn.set_monitor = AsyncMock()
    request = {'arguments': {'projectId': 'proj-1', 'source': '*', 'teamId': team, 'types': ['TASK']}}
    await MonitorCommands.on_rrext_monitor(conn, request)
    kwargs = conn.set_monitor.await_args.kwargs
    assert (kwargs['team_id'], kwargs['run_kind']) == scope


@pytest.mark.asyncio
@pytest.mark.parametrize('team', ['=user/other', '@public'])
async def test_on_rrext_monitor_refuses_an_audience_with_no_deploy_scope(team):
    conn = _make_conn(account_info=_account_info())
    conn.set_monitor = AsyncMock()
    request = {'arguments': {'projectId': 'proj-1', 'source': '*', 'teamId': team, 'types': ['TASK']}}
    with pytest.raises(ValueError):
        await MonitorCommands.on_rrext_monitor(conn, request)
    conn.set_monitor.assert_not_awaited()


@pytest.mark.asyncio
async def test_the_orgs_admins_watch_its_runs_by_project_and_nobody_else_does():
    """Plan 8.3: an org-owned run's watchers are the org's admins; the subscription keys on the org."""
    request = {'arguments': {'projectId': 'proj-1', 'source': '*', 'teamId': '=org/org-1', 'types': ['TASK']}}
    member = _make_conn(account_info=_account_info())
    with pytest.raises(PermissionError, match='admins'):
        await MonitorCommands.on_rrext_monitor(member, request)
    assert member._monitors == {}

    admin_info = _account_info()
    admin_info.organization['permissions'] = ['org.admin']
    admin = _make_conn(account_info=admin_info)
    admin._server.resolve_target = AsyncMock(side_effect=RuntimeError('not running'))
    admin._server.broadcast_server_event = AsyncMock()
    await MonitorCommands.on_rrext_monitor(admin, request)
    assert list(admin._monitors) == ['p.deploy.org-1.proj-1.*']
    with pytest.raises(PermissionError, match='admins'):
        await MonitorCommands.on_rrext_monitor(admin, {'arguments': {**request['arguments'], 'teamId': '=org/org-2'}})


# ---------------------------------------------------------------------------
# Owner scoping — dev keys are user-scoped, deploy keys are team-scoped
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_send_task_event_deploy_run_delivers_to_team_key():
    """A deploy run's events land on the TEAM-scoped key, not a user key."""
    server = MagicMock()
    server.control_by_key = MagicMock(return_value=_control(run_kind='deploy'))
    conn = _make_conn(
        account_info=_account_info(),
        server=server,
        monitors={'p.deploy.team-1.proj-1.src-1': EVENT_TYPE.SUMMARY},
    )
    await MonitorCommands.send_task_event(conn, EVENT_TYPE.SUMMARY, KEY, {'event': 'status', 'body': {}})
    conn.send_event.assert_awaited_once()


@pytest.mark.asyncio
async def test_send_task_event_dev_run_not_delivered_to_other_owner_key():
    """A dev run's events never match another owner's subscription key."""
    server = MagicMock()
    server.control_by_key = MagicMock(return_value=_control(user_id='user-1'))
    # Subscriber holds a key for user-2's dev run of the SAME project/source.
    conn = _make_conn(
        account_info=_account_info(),
        server=server,
        monitors={'p.dev.user-2.proj-1.src-1': EVENT_TYPE.SUMMARY},
    )
    await MonitorCommands.send_task_event(conn, EVENT_TYPE.SUMMARY, KEY, {'event': 'status', 'body': {}})
    conn.send_event.assert_not_called()


@pytest.mark.asyncio
async def test_send_task_event_dev_vs_deploy_keys_never_alias():
    """A dev subscription of a pipeline does NOT receive its deploy run's events."""
    server = MagicMock()
    server.control_by_key = MagicMock(return_value=_control(run_kind='deploy'))
    conn = _make_conn(
        account_info=_account_info(),
        server=server,
        # The caller's own dev subscription for the same project/source.
        monitors={'p.dev.user-1.proj-1.src-1': EVENT_TYPE.SUMMARY},
    )
    await MonitorCommands.send_task_event(conn, EVENT_TYPE.SUMMARY, KEY, {'event': 'status', 'body': {}})
    conn.send_event.assert_not_called()


@pytest.mark.asyncio
async def test_set_monitor_project_scope_binds_caller_as_owner():
    """A project/source subscription without team_id binds the CALLER's userId."""
    server = MagicMock()
    server.resolve_target = AsyncMock(return_value=SimpleNamespace(control=_control()))
    server.broadcast_server_event = AsyncMock()
    conn = _make_conn(account_info=_account_info(user_id='user-1'), server=server)
    await MonitorCommands.set_monitor(conn, project_id='proj-1', source='src-1', type=EVENT_TYPE.SUMMARY)
    assert 'p.dev.user-1.proj-1.src-1' in conn._monitors


@pytest.mark.asyncio
async def test_set_monitor_team_scope_binds_team_as_owner():
    """A project/source subscription WITH team_id builds the team-scoped key."""
    server = MagicMock()
    server.resolve_target = AsyncMock(return_value=SimpleNamespace(control=_control(run_kind='deploy')))
    server.broadcast_server_event = AsyncMock()
    conn = _make_conn(account_info=_account_info(), server=server)
    await MonitorCommands.set_monitor(
        conn, project_id='proj-1', source='src-1', type=EVENT_TYPE.SUMMARY, team_id='team-1'
    )
    assert 'p.deploy.team-1.proj-1.src-1' in conn._monitors
    # The lookup went through the ONE resolver, rooted at the team: registered controls only.
    args, kwargs = server.resolve_target.call_args
    assert args[1] == '=team/team-1/acme.proj-1.src-1' and kwargs == {'mode': RESOLVE_ATTACH}


@pytest.mark.asyncio
async def test_set_monitor_token_for_deploy_run_builds_team_key():
    """An address subscription to a deploy run lands on the control's own key, never the team-scoped one."""
    server = MagicMock()
    server.resolve_target = AsyncMock(return_value=SimpleNamespace(control=_control(run_kind='deploy')))
    server.broadcast_server_event = AsyncMock()
    conn = _make_conn(account_info=_account_info(), server=server)
    await MonitorCommands.set_monitor(conn, token=ADDRESS, type=EVENT_TYPE.SUMMARY)
    assert list(conn._monitors) == [BY_TOKEN]


@pytest.mark.asyncio
async def test_on_rrext_monitor_passes_team_id_through():
    """The wire teamId argument reaches set_monitor's team scope."""
    server = MagicMock()
    server.resolve_target = AsyncMock(return_value=SimpleNamespace(control=_control(run_kind='deploy')))
    server.broadcast_server_event = AsyncMock()
    conn = _make_conn(account_info=_account_info(), server=server)
    conn.get_token_slot = MagicMock(return_value='')

    request = {'arguments': {'projectId': 'proj-1', 'source': 'src-1', 'teamId': 'team-1', 'types': ['SUMMARY']}}
    await MonitorCommands.on_rrext_monitor(conn, request)
    assert 'p.deploy.team-1.proj-1.src-1' in conn._monitors


# ---------------------------------------------------------------------------
# Team-scope authorization (security) — a team_id subscription requires
# membership, checked BEFORE the not-running swallow can register the key.
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_set_monitor_foreign_team_scope_denied_even_when_not_running():
    """Subscribing to another team's deploy scope is rejected up front -- even
    when no run exists yet. Regression: the resolver raises a not-registered
    error (not a PermissionError) on the not-running path, which the
    except-Exception branch swallows; without the membership check the foreign
    subscription would still be registered under p.<foreignTeam>.<proj>.<src>.
    """
    server = MagicMock()
    # Subscribe-before-launch: no live run -> RuntimeError, NOT PermissionError.
    server.resolve_target = AsyncMock(side_effect=RuntimeError('Your pipeline is not running'))
    server.broadcast_server_event = AsyncMock()
    conn = _make_conn(account_info=_account_info(team_id='team-1'), server=server)

    with pytest.raises(PermissionError, match='no permissions for this team'):
        await MonitorCommands.set_monitor(
            conn, project_id='proj-1', source='src-1', type=EVENT_TYPE.SUMMARY, team_id='team-other'
        )

    # Nothing registered under the foreign key, and the run lookup was never
    # reached (the membership check fires first).
    assert 'p.deploy.team-other.proj-1.src-1' not in conn._monitors
    assert conn._monitors == {}
    server.resolve_target.assert_not_called()


@pytest.mark.asyncio
async def test_set_monitor_own_team_scope_allowed_before_a_run_exists():
    """The caller's OWN team scope still subscribes before any run exists: the
    not-running RuntimeError is tolerated once membership is established.
    """
    server = MagicMock()
    server.resolve_target = AsyncMock(side_effect=RuntimeError('not running'))
    server.broadcast_server_event = AsyncMock()
    conn = _make_conn(account_info=_account_info(team_id='team-1'), server=server)

    await MonitorCommands.set_monitor(
        conn, project_id='proj-1', source='src-1', type=EVENT_TYPE.SUMMARY, team_id='team-1'
    )
    assert 'p.deploy.team-1.proj-1.src-1' in conn._monitors


# ---------------------------------------------------------------------------
# Constructor
# ---------------------------------------------------------------------------


def test_monitor_commands_init_creates_empty_monitor_registry():
    """The constructor seeds _monitors as an empty dict and _continuum_monitors as an empty set."""
    conn = MonitorCommands.__new__(MonitorCommands)
    conn._task_order = asyncio.Lock()
    MonitorCommands.__init__(conn, connection_id=1, server=None, transport=None)
    assert conn._monitors == {}
    assert conn._continuum_monitors == set()


@pytest.mark.asyncio
async def test_set_monitor_with_a_control_id_in_the_token_slot_finds_the_control_by_id():
    """The monitor key builders send the control id they were handed or an address (plan 7.5): both resolve."""
    server = MagicMock()
    server.resolve_target = AsyncMock(return_value=SimpleNamespace(control=_control()))
    server.broadcast_server_event = AsyncMock()
    conn = _make_conn(account_info=_account_info(), server=server)

    event_id = await MonitorCommands.set_monitor(conn, token=KEY, type=EVENT_TYPE.SUMMARY)

    assert event_id == 'task-1'
    server.resolve_target.assert_awaited_once_with(conn._account_info, KEY, 'task.monitor', mode=RESOLVE_ATTACH)
    assert list(conn._monitors) == [BY_TOKEN]


# ---------------------------------------------------------------------------
# on_rrext_monitor — a refusal for want of permission carries its code (F67)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_resolver_permission_refusal_of_rrext_monitor_carries_the_permission_code():
    """The resolver's refusal (no such control, not the caller's) keeps its message and gains TASK_PERMISSION_DENIED."""
    from ai.modules.task.types import TaskError, TaskPermissionDenied

    server = MagicMock()
    server.resolve_target = AsyncMock(
        side_effect=PermissionError('Access denied: not your control, or it no longer exists')
    )
    conn = _make_conn(account_info=_account_info(), server=server)
    conn.get_token_slot = MagicMock(return_value=KEY)

    with pytest.raises(TaskPermissionDenied) as raised:
        await MonitorCommands.on_rrext_monitor(conn, {'arguments': {'types': ['SUMMARY']}})
    assert raised.value.code == TaskError.PERMISSION_DENIED == 'TASK_PERMISSION_DENIED'
    assert str(raised.value) == 'Access denied: not your control, or it no longer exists'
    # Still a PermissionError, so every except PermissionError handles it as before
    assert isinstance(raised.value, PermissionError)


@pytest.mark.asyncio
async def test_a_team_the_caller_may_not_watch_is_refused_with_the_permission_code():
    from ai.modules.task.types import TaskPermissionDenied

    conn = _make_conn(account_info=_account_info(team_id='team-1'))
    request = {'arguments': {'projectId': 'proj-1', 'source': 'src-1', 'teamId': 'team-9', 'types': ['SUMMARY']}}

    with pytest.raises(TaskPermissionDenied, match='no permissions for this team') as raised:
        await MonitorCommands.on_rrext_monitor(conn, request)
    assert raised.value.code == 'TASK_PERMISSION_DENIED'


@pytest.mark.asyncio
async def test_ops_on_a_control_is_refused_with_the_permission_code():
    from ai.modules.task.types import TaskPermissionDenied

    conn = _make_conn(account_info=_account_info())
    conn.get_token_slot = MagicMock(return_value=KEY)

    with pytest.raises(TaskPermissionDenied, match='OPS is subscribed on the wildcard'):
        await MonitorCommands.on_rrext_monitor(conn, {'arguments': {'types': ['OPS']}})


@pytest.mark.asyncio
async def test_model_on_a_control_is_refused_with_the_permission_code():
    """MODEL is the model server's, no run's: on a control it is refused as OPS is, naming itself."""
    from ai.modules.task.types import TaskPermissionDenied

    conn = _make_conn(account_info=_account_info())
    conn.get_token_slot = MagicMock(return_value=KEY)

    with pytest.raises(TaskPermissionDenied, match='MODEL is subscribed on the wildcard'):
        await MonitorCommands.on_rrext_monitor(conn, {'arguments': {'types': ['model']}})


@pytest.mark.asyncio
async def test_wildcard_all_refusal_without_task_monitor_mentions_dashboard_and_alternative():
    from ai.modules.task.types import TaskPermissionDenied

    conn = _make_conn(account_info=_account_info())
    conn.verify_permission = MagicMock(side_effect=PermissionError('no task.monitor'))
    conn.get_token_slot = MagicMock(return_value='*')

    for args in ({'types': ['ALL']}, {'types': 1023}, {'types': 255}, {'listenType': 1023}):
        with pytest.raises(TaskPermissionDenied) as raised:
            await MonitorCommands.on_rrext_monitor(conn, {'arguments': args})
        assert raised.value.code == 'TASK_PERMISSION_DENIED'
        msg = str(raised.value)
        assert 'ALL includes DASHBOARD' in msg
        assert 'name individual event types' in msg

    with pytest.raises(TaskPermissionDenied) as raised:
        await MonitorCommands.on_rrext_monitor(conn, {'arguments': {'types': ['OPS']}})
    assert str(raised.value) == 'OPS and MODEL subscriptions require sys.admin'


@pytest.mark.asyncio
async def test_a_wildcard_dashboard_subscription_needs_task_monitor_and_no_more():
    """A credential with task.monitor subscribes the dashboard; one without it is refused and nothing is registered."""
    from ai.modules.task.engine_map import feed_of

    admitted = _make_conn(account_info=_account_info(), server=_map_server())
    admitted._server.broadcast_server_event = AsyncMock()
    try:
        await MonitorCommands.set_monitor(admitted, token='*', type=EVENT_TYPE.DASHBOARD)
    finally:
        feed_of(admitted._server).stop()
    assert admitted._monitors == {'*': EVENT_TYPE.DASHBOARD}

    refused = _make_conn(account_info=_account_info(), server=_map_server())
    refused.verify_permission = MagicMock(side_effect=PermissionError('no task.monitor'))
    with pytest.raises(PermissionError, match='DASHBOARD subscriptions require task.monitor'):
        await MonitorCommands.set_monitor(refused, token='*', type=EVENT_TYPE.DASHBOARD)
    assert refused._monitors == {}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'bad_key,expected_hint',
    [
        ('pipe_id', 'pipeId'),
        ('project_id', 'projectId'),
        ('team_id', 'teamId'),
        ('run_kind', 'runKind'),
        ('bogusKey', None),
    ],
)
async def test_on_rrext_monitor_rejects_unknown_argument_keys(bad_key, expected_hint):
    from ai.modules.task.types import TaskError

    conn = _make_conn(account_info=_account_info())
    request = {
        'arguments': {
            'projectId': 'proj-1',
            'source': 'src-1',
            bad_key: 99,
            'types': ['FLOW'],
        }
    }

    with pytest.raises(TaskError) as raised:
        await MonitorCommands.on_rrext_monitor(conn, request)
    assert raised.value.code == TaskError.INVALID_ARGUMENT
    assert raised.value.field == bad_key
    if expected_hint:
        assert expected_hint in str(raised.value)
    assert conn._monitors == {}


@pytest.mark.asyncio
async def test_on_rrext_monitor_answers_the_retired_team_key_with_the_rooted_address_hint():
    """An older client's non-empty team= gets the rooted-address hint, not 'Unknown monitor argument'."""
    from ai.modules.task.address import TEAM_OPTION_RETIRED
    from ai.modules.task.types import TaskError

    conn = _make_conn(account_info=_account_info())
    conn.set_monitor = AsyncMock()
    request = {'arguments': {'projectId': 'proj-1', 'source': 'src-1', 'team': 'team-1', 'types': ['FLOW']}}

    with pytest.raises(TaskError) as raised:
        await MonitorCommands.on_rrext_monitor(conn, request)
    assert raised.value.code == TaskError.INVALID_ARGUMENT
    assert raised.value.field == 'team'
    assert str(raised.value) == TEAM_OPTION_RETIRED
    conn.set_monitor.assert_not_awaited()


@pytest.mark.asyncio
async def test_on_rrext_monitor_ignores_an_empty_team_key():
    """An empty team= subscribes exactly as the call without it."""
    base = {'projectId': 'proj-1', 'source': 'src-1', 'types': ['FLOW']}

    plain = _make_conn(account_info=_account_info())
    plain.set_monitor = AsyncMock()
    await MonitorCommands.on_rrext_monitor(plain, {'arguments': dict(base)})

    with_team = _make_conn(account_info=_account_info())
    with_team.set_monitor = AsyncMock()
    await MonitorCommands.on_rrext_monitor(with_team, {'arguments': {**base, 'team': ''}})

    with_team.set_monitor.assert_awaited_once()
    assert with_team.set_monitor.await_args == plain.set_monitor.await_args


@pytest.mark.asyncio
async def test_a_changed_session_keeps_its_own_refusal_without_the_permission_code():
    from ai.modules.task.types import SessionChanged, TaskPermissionDenied

    conn = _make_conn(account_info=_account_info())
    conn.get_token_slot = MagicMock(return_value=KEY)
    conn.set_monitor = AsyncMock(side_effect=SessionChanged('the session changed'))

    with pytest.raises(SessionChanged) as raised:
        await MonitorCommands.on_rrext_monitor(conn, {'arguments': {'types': ['SUMMARY']}})
    assert not isinstance(raised.value, TaskPermissionDenied)


def test_the_permission_refusal_rides_the_error_packet_as_code():
    """build_exception puts TASK_PERMISSION_DENIED beside the message, as the SDKs read it."""
    from ai.modules.task.task_conn import TaskConn
    from ai.modules.task.types import TaskPermissionDenied

    conn = TaskConn.__new__(TaskConn)
    conn._next_seq = lambda: 7
    packet = TaskConn.build_exception(
        conn,
        {'seq': 3, 'command': 'rrext_monitor'},
        TaskPermissionDenied('Access denied: no permissions for this team'),
    )
    assert packet['success'] is False
    assert packet['code'] == 'TASK_PERMISSION_DENIED'
    assert packet['message'] == 'Access denied: no permissions for this team'


@pytest.mark.asyncio
async def test_set_monitor_wildcard_summary_seeds_live_controls_and_falls_back_when_idle():
    """SUMMARY on projectId + source '*' seeds live controls' status instead of 'Not running', falling back when none match."""
    from rocketride import TASK_STATUS

    running = _control(project_id='proj-1', source='webhook_1', user_id='user-1')
    running.run_ended = False
    running.address = 'dev.proj-1.webhook_1'
    running.task = MagicMock(shared=False)
    running.task.get_status.return_value = TASK_STATUS(
        state=TASK_STATE.RUNNING.value,
        project_id='proj-1',
        source='webhook_1',
        status='Webhook ready',
    )
    running.own_tokens = MagicMock(return_value={})
    running.own_advisory = MagicMock(return_value={})
    running.project_status = MagicMock(side_effect=lambda body, *_args: body)

    other_project = _control(project_id='proj-2', source='webhook_1', user_id='user-1')
    other_project.run_ended = False
    other_project.address = 'dev.proj-2.webhook_1'
    other_project.task = MagicMock(shared=False)

    server = MagicMock()
    server.broadcast_server_event = AsyncMock()
    server._task_control = {'k1': running, 'k2': other_project}

    conn = _make_conn(account_info=_account_info(), server=server)
    await MonitorCommands.set_monitor(conn, project_id='proj-1', source='*', type=EVENT_TYPE.SUMMARY)

    conn.send_event.assert_awaited_once()
    call = conn.send_event.await_args.kwargs
    assert call['event'] == 'apaevt_status_update'
    assert call['id'] == running.id
    assert call['body']['state'] == TASK_STATE.RUNNING.value
    assert call['body']['source'] == 'webhook_1'

    # With no live matching controls, falls back to the 'Not running' placeholder
    conn2 = _make_conn(account_info=_account_info(), server=server)
    await MonitorCommands.set_monitor(conn2, project_id='proj-idle', source='*', type=EVENT_TYPE.SUMMARY)

    conn2.send_event.assert_awaited_once()
    idle = conn2.send_event.await_args.kwargs
    assert idle['body']['state'] == TASK_STATE.NONE.value
    assert idle['body']['status'] == 'Not running'
    assert idle['body']['source'] == '*'


@pytest.mark.asyncio
async def test_wildcard_summary_catchup_skips_ended_targets_and_uses_status_view_and_pipe_scope():
    """Wildcard catch-up respects pipe_id narrowing, skips targets ended mid-loop, and uses status_view()."""
    first = _control(project_id='proj-1', source='webhook_1', task_id='t-1', user_id='user-1')
    first.address = 'acme.proj-1.webhook_1'
    first.task = MagicMock(shared=False)
    first.status_view = MagicMock(return_value={'state': TASK_STATE.RUNNING.value, 'source': 'webhook_1'})

    second = _control(project_id='proj-1', source='webhook_2', task_id='t-2', user_id='user-1')
    second.address = 'acme.proj-1.webhook_2'
    second.task = MagicMock(shared=False)
    second.status_view = MagicMock(return_value={'state': TASK_STATE.RUNNING.value, 'source': 'webhook_2'})

    server = MagicMock()
    server.broadcast_server_event = AsyncMock()
    server._task_control = {'k1': first, 'k2': second}

    # Pipe-scoped wildcard subscription must NOT send task-wide SUMMARY catch-up for live controls
    pipe_conn = _make_conn(account_info=_account_info(), server=server)
    await MonitorCommands.set_monitor(pipe_conn, project_id='proj-1', source='*', pipe_id=42, type=EVENT_TYPE.SUMMARY)
    pipe_conn.send_event.assert_awaited_once()
    assert pipe_conn.send_event.await_args.kwargs['body']['state'] == TASK_STATE.NONE.value

    # When second target ends while first target's send awaits, second is skipped; first uses status_view()
    conn = _make_conn(account_info=_account_info(), server=server)
    sent = []

    async def send_and_end_second(**kwargs):
        sent.append(kwargs)
        second.run_ended = True

    conn.send_event = AsyncMock(side_effect=send_and_end_second)
    await MonitorCommands.set_monitor(conn, project_id='proj-1', source='*', type=EVENT_TYPE.SUMMARY)

    assert [item['id'] for item in sent] == ['t-1']
    first.status_view.assert_called_once()
    second.status_view.assert_not_called()


@pytest.mark.asyncio
async def test_explicit_control_summary_catchup_sends_terminal_status_after_run_ended():
    """An explicitly resolved completed control still sends its final status_view() before cleanup."""
    ended = _control(project_id='proj-1', source='webhook_1', task_id='t-ended', user_id='user-1')
    ended.run_ended = True
    ended.address = 'acme.proj-1.webhook_1'
    ended.task = MagicMock(shared=False)
    terminal = {'state': TASK_STATE.COMPLETED.value, 'source': 'webhook_1', 'completed': True}
    ended.status_view = MagicMock(return_value=terminal)

    conn = _make_conn(account_info=_account_info())
    await MonitorCommands._send_updates(
        conn,
        ended,
        EVENT_TYPE.NONE,
        EVENT_TYPE.SUMMARY,
        project_id='proj-1',
        source='webhook_1',
    )

    conn.send_event.assert_awaited_once()
    call = conn.send_event.await_args.kwargs
    assert call['event'] == 'apaevt_status_update'
    assert call['id'] == 't-ended'
    assert call['body'] == terminal
    ended.status_view.assert_called_once()


@pytest.mark.asyncio
async def test_prepared_broadcast_event_serializes_once_across_many_subscribers(monkeypatch):
    """Regression R14-C07-04-b2: fan-out across N TaskConn subscribers serializes JSON
    and runs run_log_seal.backstop once per protocol instead of N times, produces valid
    per-connection seq frames, handles body=None, and skips unsubscribed connections.
    """
    import json
    from ai.modules.task import run_log_seal
    from ai.modules.task.commands import cmd_monitor as cm_mod
    from ai.modules.task.commands.cmd_monitor import PreparedBroadcastEvent
    from ai.modules.task.task_conn import TaskConn
    from ai.modules.task.task_server import TaskServer

    control = _control()
    event = {'event': 'apaevt_flow', 'body': {'pipeId': 1, 'op': 'begin', 'seq': 42}}

    # Verify body=None does not crash for_task() or render()
    empty_prep = PreparedBroadcastEvent.for_task(control, {'event': 'apaevt_flow', 'body': None})
    parsed_empty = json.loads(empty_prep.render(2, 9))
    assert parsed_empty == {'type': 'event', 'seq': 9, 'event': 'apaevt_flow', 'body': {'__id': control.id}}

    # Build a minimal TaskServer with 20 subscribed TaskConns (18 proto-2, 2 proto-1) + 5 unsubscribed
    ts = TaskServer.__new__(TaskServer)
    ts._connections = {}
    ts._task_control = {KEY: control}
    ts.debug_message = MagicMock()
    ts.control_by_key = lambda k: control

    sent_raw: list[tuple[int, str]] = []
    project_key = owner_key(
        control.run_kind, control.owner_id, control.project_id, control.source, control.pinned_version
    )

    for idx in range(25):
        conn = TaskConn.__new__(TaskConn)
        conn._server = ts
        conn._account_info = _account_info()
        conn._protocol = 1 if idx in (18, 19) else 2
        conn._messages_out = 0
        conn._last_activity = 0.0
        conn._task_order = asyncio.Lock()
        seq_counter = idx * 100
        conn._next_seq = lambda s=seq_counter: s + 1
        conn._monitors = {project_key: EVENT_TYPE.FLOW} if idx < 20 else {}

        class _FakeTransport:
            def __init__(self, cid: int) -> None:
                self.cid = cid

            def _debug_protocol_on(self) -> bool:
                return False

            async def send_text_raw(self, text: str) -> None:
                sent_raw.append((self.cid, text))

        conn._transport = _FakeTransport(idx)
        ts._connections[idx] = conn

    dumps_calls = 0
    real_dumps = json.dumps

    def counting_dumps(*args, **kwargs):
        nonlocal dumps_calls
        dumps_calls += 1
        return real_dumps(*args, **kwargs)

    backstop_calls = 0
    backstop_depth = 0
    real_backstop = run_log_seal.backstop

    def counting_backstop(val):
        nonlocal backstop_calls, backstop_depth
        if backstop_depth == 0:
            backstop_calls += 1
        backstop_depth += 1
        try:
            return real_backstop(val)
        finally:
            backstop_depth -= 1

    monkeypatch.setattr(cm_mod.json, 'dumps', counting_dumps)
    monkeypatch.setattr(run_log_seal, 'backstop', counting_backstop)

    await TaskServer._fan_out_task_event(ts, EVENT_TYPE.FLOW, KEY, event, opener=None)

    assert len(sent_raw) == 20
    # Once for protocol 2, once for protocol 1 (2 instead of 20)
    assert dumps_calls == 2
    assert backstop_calls == 2
    # Each subscriber received its own distinct DAP seq and intact body
    for cid, text in sent_raw:
        parsed = json.loads(text)
        assert parsed['type'] == 'event'
        assert parsed['seq'] == cid * 100 + 1
        assert parsed['event'] == 'apaevt_flow'
        assert parsed['body']['__id'] == control.id
        assert parsed['body']['op'] == 'begin'

    # Verify protocol-1 legacy translation (apaevt_sse adds pipe_id) and binary STREAM_EVENT fallback
    from ai.modules.task import legacy_wire
    from rocketride.core.constants import STREAM_EVENT

    sse_prep = PreparedBroadcastEvent.for_task(control, {'event': 'apaevt_sse', 'body': {'pipeId': 7, 'type': 'chunk'}})
    p1 = json.loads(sse_prep.render(1, 3, encode_wire=legacy_wire.encode))
    p2 = json.loads(sse_prep.render(2, 4))
    assert p1['body']['pipe_id'] == 7 and p1['body']['pipeId'] == 7
    assert 'pipe_id' not in p2['body'] and p2['body']['pipeId'] == 7

    bin_prep = PreparedBroadcastEvent.for_task(control, {'event': STREAM_EVENT, 'body': {'data': b'raw'}})
    assert bin_prep.is_binary is True

    # Verify a prepared delivery is dropped if the control was removed or replaced before delivery
    sent_raw.clear()
    ts._task_control.clear()

    def missing_control(k):
        raise KeyError(k)

    ts.control_by_key = missing_control
    with pytest.raises(KeyError):
        await ts._connections[0].send_task_event(
            EVENT_TYPE.FLOW, key=KEY, event=event, prepared=PreparedBroadcastEvent.for_task(control, event)
        )
    replacement = _control()
    ts.control_by_key = lambda k: replacement
    await ts._connections[0].send_task_event(
        EVENT_TYPE.FLOW, key=KEY, event=event, prepared=PreparedBroadcastEvent.for_task(control, event)
    )
    assert sent_raw == []


@pytest.mark.asyncio
async def test_pipe_scoped_monitor_delivers_flow_and_sse_for_matching_pipe_only():
    """Pipe-scoped subscriptions match SSE via body.pipeId and FLOW via body.id (including slot 0)."""
    control = _control(project_id='proj-1', source='src-1')
    server = MagicMock()
    server.control_by_key = MagicMock(return_value=control)

    conn = _make_conn(account_info=_account_info(), server=server)
    pipe_key_0 = owner_key('dev', 'user-1', 'proj-1', 'src-1') + '.0'
    conn._monitors = {pipe_key_0: EVENT_TYPE.FLOW | EVENT_TYPE.SSE | EVENT_TYPE.TASK}

    flow_0 = {'event': 'apaevt_flow', 'body': {'id': 0, 'op': 'enter', 'pipes': ['a'], 'component': 'a'}}
    flow_1 = {'event': 'apaevt_flow', 'body': {'id': 1, 'op': 'enter', 'pipes': ['a'], 'component': 'a'}}
    sse_0 = {'event': 'apaevt_sse', 'body': {'pipeId': 0, 'type': 'x', 'data': {}}}
    task_with_id = {'event': 'apaevt_task', 'body': {'id': 0, 'action': 'begin'}}

    await MonitorCommands._deliver_task_event(conn, EVENT_TYPE.FLOW, KEY, flow_0)
    await MonitorCommands._deliver_task_event(conn, EVENT_TYPE.FLOW, KEY, flow_1)
    await MonitorCommands._deliver_task_event(conn, EVENT_TYPE.SSE, KEY, sse_0)
    await MonitorCommands._deliver_task_event(conn, EVENT_TYPE.TASK, KEY, task_with_id)

    delivered = [call.args[0] for call in conn.send_event.await_args_list]
    assert delivered == ['apaevt_flow', 'apaevt_sse']


# ---------------------------------------------------------------------------
# _send_updates — DASHBOARD catch-up: the engine map
# ---------------------------------------------------------------------------


#: Another user's own run, which user-1 does not see
OTHER_KEY = '=control/9999abcd9999abcd9999abcd9999abcd'


def _map_server():
    """A server with user-1's own run and another user's own run, neither holding an engine, and no connection."""
    own = TaskControl(
        id=ADDRESS, control_id=KEY, key=KEY, address=ADDRESS, userId='user-1', owner_kind='user', source='src-1'
    )
    other = TaskControl(
        id='acme.proj-2.src-1',
        control_id=OTHER_KEY,
        key=OTHER_KEY,
        address='acme.proj-2.src-1',
        userId='user-2',
        owner_kind='user',
        source='src-1',
    )
    server = MagicMock()
    server._task_control = {KEY: own, OTHER_KEY: other}
    server._connections = {}
    return server


async def _subscribe_dashboard(conn, prev=EVENT_TYPE.NONE):
    """
    Run the catch-up of a DASHBOARD subscription on ``conn``, then end the feed's timer.

    The connection is set up as ``set_monitor`` leaves it before its catch-up: open on its server, with the
    wildcard subscription registered (the feed judges the snapshot by both).
    """
    from ai.modules.task.engine_map import feed_of

    conn._server._connections[conn.get_connection_id()] = conn
    conn._monitors['*'] = EVENT_TYPE.DASHBOARD
    try:
        await MonitorCommands._send_updates(conn, None, prev, EVENT_TYPE.DASHBOARD, wildcard=True)
    finally:
        feed_of(conn._server).stop()


@pytest.mark.asyncio
async def test_subscribing_to_dashboard_sends_an_operator_the_whole_engine_map():
    """The first DASHBOARD subscription answers with every control, engine and IGlobal set in one event."""
    conn = _make_conn(account_info=_account_info(sys_permissions=('sys.admin',)), server=_map_server())

    await _subscribe_dashboard(conn)

    conn.send_event.assert_awaited_once()
    assert conn.send_event.await_args.args == ('apaevt_dashboard',)
    body = conn.send_event.await_args.kwargs['body']
    assert (body['action'], body['seq']) == ('engine_map', 0)
    assert [row['controlId'] for row in body['controls']] == [KEY, OTHER_KEY]
    assert body['controls'][0]['engineId'] is None
    assert (body['engines'], body['globalSets']) == ([], [])


@pytest.mark.asyncio
async def test_subscribing_to_dashboard_again_sends_a_new_snapshot():
    """Asking again is how a client gets a new snapshot: a subscription already held is answered too."""
    conn = _make_conn(account_info=_account_info(sys_permissions=('sys.admin',)), server=_map_server())

    await _subscribe_dashboard(conn, prev=EVENT_TYPE.DASHBOARD)

    conn.send_event.assert_awaited_once()
    assert conn.send_event.await_args.kwargs['body']['action'] == 'engine_map'


@pytest.mark.asyncio
async def test_a_subscription_to_one_run_that_names_every_type_is_sent_no_map():
    """'all' on one run carries the DASHBOARD bit, but the map is the wildcard subscription's."""
    conn = _make_conn(account_info=_account_info(sys_permissions=('sys.admin',)), server=_map_server())

    await MonitorCommands._send_updates(conn, None, EVENT_TYPE.NONE, EVENT_TYPE.DASHBOARD)

    conn.send_event.assert_not_awaited()


@pytest.mark.asyncio
async def test_task_monitor_is_sent_the_map_of_the_runs_it_sees_and_no_other():
    """Without sys.admin the map holds the runs ``run_view`` shows the caller: their own, not another user's."""
    conn = _make_conn(account_info=_account_info(), server=_map_server())

    await _subscribe_dashboard(conn)

    body = conn.send_event.await_args.kwargs['body']
    assert [row['controlId'] for row in body['controls']] == [KEY]
    assert OTHER_KEY not in str(body)


def test_the_one_person_of_a_standalone_server_is_sent_shared_engine_figures_and_a_cloud_viewer_is_not():
    """The figures flag follows the session's edition tag; what each viewer sees (their own runs) is the same."""
    server = _map_server()
    controls = list(server._task_control.values())

    cloud_account = _account_info()
    cloud_account.capabilities = ['saas']
    cloud = _make_conn(account_info=cloud_account, server=server)

    standalone_account = _account_info()
    standalone_account.capabilities = ['oss']
    standalone = _make_conn(account_info=standalone_account, server=server)

    untagged = _make_conn(account_info=_account_info(), server=server)

    assert MonitorCommands.engine_map_scope(cloud, controls) == ({KEY}, False)
    assert MonitorCommands.engine_map_scope(standalone, controls) == ({KEY}, True)
    # A session with no edition tag is never taken for a standalone one
    assert MonitorCommands.engine_map_scope(untagged, controls) == ({KEY}, False)


@pytest.mark.asyncio
async def test_the_engine_map_is_not_sent_without_task_monitor_nor_to_an_endpoints_key():
    """No task.monitor: an empty map that says so. A key scoped to endpoints (which receives no server event): nothing."""
    without = _make_conn(account_info=_account_info(), server=_map_server())
    without.verify_permission = MagicMock(side_effect=PermissionError('no task.monitor'))
    await _subscribe_dashboard(without)
    without.send_event.assert_awaited_once()
    body = without.send_event.await_args.kwargs['body']
    assert (body['action'], body['lapsed']) == ('engine_map', True)
    assert (body['controls'], body['engines'], body['globalSets']) == ([], [], [])

    scoped_account = _account_info()
    scoped_account.endpoints = [ADDRESS]
    scoped = _make_conn(account_info=scoped_account, server=_map_server())
    await _subscribe_dashboard(scoped)
    scoped.send_event.assert_not_awaited()


@pytest.mark.asyncio
async def test_an_endpoints_key_is_not_kept_as_a_viewer_and_a_lapsed_permission_is():
    """A key scoped to endpoints can never be sent the map, so the feed keeps no viewer for it; a permission can return."""
    from ai.modules.task.engine_map import feed_of

    scoped_account = _account_info()
    scoped_account.endpoints = [ADDRESS]
    scoped = _make_conn(account_info=scoped_account, server=_map_server())
    lapsed = _make_conn(account_info=_account_info(), server=_map_server())
    lapsed.verify_permission = MagicMock(side_effect=PermissionError('no task.monitor'))

    viewers = []
    for conn in (scoped, lapsed):
        conn._server._connections[conn.get_connection_id()] = conn
        conn._monitors['*'] = EVENT_TYPE.DASHBOARD
        try:
            await MonitorCommands._send_updates(conn, None, EVENT_TYPE.NONE, EVENT_TYPE.DASHBOARD, wildcard=True)
            viewers.append(feed_of(conn._server).viewers)
        finally:
            feed_of(conn._server).stop()

    assert viewers == [0, 1]
