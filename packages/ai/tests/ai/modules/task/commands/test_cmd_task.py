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
Unit tests for ai.modules.task.commands.cmd_task.TaskCommands and the
file-storage handlers extracted into ai.modules.task.commands.cmd_store.StoreCommands.

Coverage focus: ``on_execute``, ``on_restart``, ``on_rrext_get_task_status``,
``on_rrext_get_token``, ``on_rrext_get_tasks`` (TaskCommands) and the
``on_rrext_store`` dispatch plus ``_store_fs_*`` handlers (StoreCommands).
The file-store handlers are exercised by mocking the underlying
``FileStore`` returned by ``_get_file_store``.

The multi-mixin __init__ is bypassed via ``__new__``; tests seed
``_server``, ``_account_info``, ``_connection_id``, and the dispatch
table ``_store_subcommand_handlers`` directly.
"""

from __future__ import annotations

import copy
from types import MethodType, SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from ai.modules.task.commands.cmd_task import TaskCommands
from ai.modules.task.task_control import RESOLVE_ATTACH
from ai.modules.task.types import TaskError

from .. import test_task_engine_sharing as sharing

#: The control id the requests name in their token slot.
CONTROL_ID = '=control/0123456789abcdef0123456789abcdef'
from ai.modules.task.commands.cmd_store import StoreCommands


def _patch_store_file_store(monkeypatch, fs):
    """Route the Store.file_store classmethod (the singleton one-liner the
    handlers call) at the mocked FileStore for this test.
    """
    from ai.account.store import Store

    # Mirrors the real classmethod signature (ctx, client_id=None, root=None)
    # so a call site passing the engine storage anchor exercises the handler
    # instead of dying in the patch with an opaque TypeError.
    monkeypatch.setattr(Store, 'file_store', classmethod(lambda cls, ctx, client_id=None, root=None: fs))


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_conn(*, account_info=None, server=None, connection_id=1):
    """Build a TaskCommands instance with __init__ bypassed."""
    conn = TaskCommands.__new__(TaskCommands)
    conn._account_info = account_info
    conn._server = server or MagicMock()
    conn._connection_id = connection_id
    conn._authenticated = account_info is not None
    conn._session_epoch = 0
    conn.build_response = MagicMock(side_effect=lambda req, body=None: {'type': 'response', 'body': body})
    conn.debug_message = MagicMock()
    conn.verify_permission = MagicMock()  # granted by default
    conn.verify_team_permission = MagicMock()  # granted by default
    conn.verify_plans = MagicMock(return_value=True)
    conn.get_task = MagicMock()
    conn.get_control = MagicMock()
    # on_terminate reads its token slot.
    conn.get_token_slot = MagicMock(return_value=CONTROL_ID)
    # Bind the REAL org resolver (defined on TaskConn, next to
    # verify_team_permission) so on_execute exercises real membership-based
    # resolution against the stub AccountInfo's organization.
    from ai.modules.task.task_conn import TaskConn

    conn.resolve_org_for_team = MethodType(TaskConn.resolve_org_for_team, conn)
    # Identity context builder (TaskConn.request_context) — the file store is
    # mocked in these tests, so a stub ctx suffices.
    conn.request_context = MagicMock(return_value=SimpleNamespace(account_info=account_info))
    # File-store access lives on StoreCommands; bind the real methods so the
    # fs_* handlers can resolve them on this __init__-bypassed stub.
    conn._get_file_store = MethodType(StoreCommands._get_file_store, conn)
    conn._virtual_scope_mounts = MethodType(StoreCommands._virtual_scope_mounts, conn)
    conn._list_scope_mount = MethodType(StoreCommands._list_scope_mount, conn)
    conn._is_scope_root = StoreCommands._is_scope_root  # staticmethod — no binding

    # Re-build the dispatch table that StoreCommands.__init__ would have created.
    conn._store_subcommand_handlers = {
        'fs_open': lambda req, args: StoreCommands._store_fs_open(conn, req, args),
        'fs_read': lambda req, args: StoreCommands._store_fs_read(conn, req, args),
        'fs_write': lambda req, args: StoreCommands._store_fs_write(conn, req, args),
        'fs_close': lambda req, args: StoreCommands._store_fs_close(conn, req, args),
        'fs_delete': lambda req, args: StoreCommands._store_fs_delete(conn, req, args),
        'fs_list_dir': lambda req, args: StoreCommands._store_fs_list_dir(conn, req, args),
        'fs_mkdir': lambda req, args: StoreCommands._store_fs_mkdir(conn, req, args),
        'fs_rmdir': lambda req, args: StoreCommands._store_fs_rmdir(conn, req, args),
        'fs_stat': lambda req, args: StoreCommands._store_fs_stat(conn, req, args),
        'fs_rename': lambda req, args: StoreCommands._store_fs_rename(conn, req, args),
        'fs_geturl': lambda req, args: StoreCommands._store_fs_geturl(conn, req, args),
    }
    return conn


def _account_info(*, user_id='user-1', auth='ak_x', dev_team='team-1', organization=None):
    """Build an AccountInfo-shaped stub.

    The default organization contains the default team so the real org
    resolver (resolve_org_for_team) succeeds via membership; pass an explicit
    organization to model other shapes.
    """
    return SimpleNamespace(
        userId=user_id,
        auth=auth,
        userToken='token-' + user_id,
        devTeam=dev_team,
        organization=organization
        if organization is not None
        else {'id': 'org-1', 'teams': [{'id': dev_team}], 'developerId': 'acme'},
        sysPermissions=[],
    )


# ---------------------------------------------------------------------------
# on_execute
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_on_execute_starts_task_with_resolved_org_id():
    """on_execute resolves org_id from the user's default team and calls start_task."""
    organization = {'id': 'org-B', 'teams': [{'id': 'team-1'}, {'id': 'team-other'}], 'developerId': 'acme'}
    account = _account_info(user_id='user-1', dev_team='team-1', organization=organization)

    server = MagicMock()
    server.start_task = AsyncMock(return_value={'token': 'acme.pipe.new'})

    conn = _make_conn(account_info=account, server=server)
    response = await TaskCommands.on_execute(conn, {'arguments': {'pipeline': {'components': []}}})

    server.start_task.assert_awaited_once()
    call_kwargs = server.start_task.call_args.kwargs
    assert call_kwargs['org_id'] == 'org-B'
    assert call_kwargs['team_id'] == 'team-1'
    assert call_kwargs['user_id'] == 'user-1'
    # The session org's developer id is the address namespace start_task requires
    assert call_kwargs['developer_id'] == 'acme'
    assert call_kwargs['wait_for_running'] is True
    assert response == {'type': 'response', 'body': {'token': 'acme.pipe.new'}}


def _assert_says_how_to_set_a_dev_team(message: str) -> None:
    """Keep the UI message short and point at the real profile control."""
    assert message == 'No development team selected. Open Account > Profile and choose your development team.'


@pytest.mark.asyncio
async def test_on_execute_refuses_without_a_dev_team():
    """An empty devTeam denies the execute outright, before any permission check,
    and the refusal says how to choose a development team.
    """
    server = MagicMock()
    server.start_task = AsyncMock()
    conn = _make_conn(account_info=_account_info(dev_team=''), server=server)

    with pytest.raises(PermissionError) as excinfo:
        await TaskCommands.on_execute(conn, {'arguments': {'pipeline': {'components': []}}})

    _assert_says_how_to_set_a_dev_team(str(excinfo.value))
    conn.verify_team_permission.assert_not_called()
    server.start_task.assert_not_awaited()


@pytest.mark.asyncio
async def test_on_execute_refuses_endpoints_scoped_key_without_trusted_attribution():
    """Defense in depth: direct on_execute calls refuse endpoints-scoped keys before touching start_task."""
    server = MagicMock()
    server.start_task = AsyncMock()
    account = _account_info()
    account.endpoints = ['acme.pipe.src']
    conn = _make_conn(account_info=account, server=server)
    conn._trusted_attribution = None

    with pytest.raises(PermissionError, match='^Command not permitted for an API key with an endpoints scope$'):
        await TaskCommands.on_execute(conn, {'arguments': {'pipeline': {'components': []}}})

    conn.verify_team_permission.assert_not_called()
    server.start_task.assert_not_awaited()


@pytest.mark.asyncio
async def test_on_execute_requires_task_control_permission():
    """A PermissionError from the team permission check bubbles up after logging."""
    conn = _make_conn(account_info=_account_info())
    conn.verify_team_permission = MagicMock(side_effect=PermissionError('no control'))
    with pytest.raises(PermissionError, match='no control'):
        await TaskCommands.on_execute(conn, {'arguments': {}})
    conn.debug_message.assert_called()


@pytest.mark.asyncio
async def test_on_execute_ignores_client_team_override(monkeypatch):
    """A client-supplied teamId that differs from the session's team context
    (the profile-assigned development team) is IGNORED, not honored — a client
    cannot choose which team a run is billed/authorized/secret-resolved under.
    The run proceeds under the session's default team.
    """
    organization = {'id': 'org-1', 'teams': [{'id': 'team-1'}, {'id': 'team-target'}]}
    server = MagicMock()
    server.start_task = AsyncMock(return_value={'token': 'acme.pipe.new'})
    conn = _make_conn(account_info=_account_info(dev_team='team-1', organization=organization), server=server)

    # A stray teamId must NOT raise — it is silently ignored.
    await TaskCommands.on_execute(conn, {'arguments': {'teamId': 'team-target'}})

    # Authorization AND the run both use the session's default team, never the
    # client-supplied one.
    conn.verify_team_permission.assert_called_once_with('team-1', 'task.control')
    assert server.start_task.await_args.kwargs['team_id'] == 'team-1'


@pytest.mark.asyncio
@pytest.mark.parametrize('team', ['team-target', '@Development', '=team/team-target'])
async def test_on_execute_refuses_the_retired_team_option_and_starts_nothing(team):
    """Ignored, the run started on the caller's own rung while they meant the team's."""
    server = MagicMock()
    server.start_task = AsyncMock(return_value={})
    conn = _make_conn(account_info=_account_info(), server=server)
    with pytest.raises(TaskError) as err:
        await TaskCommands.on_execute(conn, {'arguments': {'pipeline': {'components': []}, 'team': team}})
    assert err.value.code == TaskError.INVALID_ARGUMENT and err.value.field == 'team'
    # execute takes no address itself, so the sentence names the call that does
    assert 'rooted address' in str(err.value) and 'with submit()' in str(err.value)
    server.start_task.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('empty', [None, ''])
async def test_on_execute_with_an_empty_team_starts_as_before(empty):
    server = MagicMock()
    server.start_task = AsyncMock(return_value={})
    conn = _make_conn(account_info=_account_info(), server=server)
    await TaskCommands.on_execute(conn, {'arguments': {'pipeline': {'components': []}, 'team': empty}})
    server.start_task.assert_awaited_once()


@pytest.mark.asyncio
async def test_on_execute_accepts_team_id_matching_session_team(monkeypatch):
    """A teamId EQUAL to the session's team passes (the trusted in-process
    dispatch sends teamId = the synthesized devTeam) and task.control is
    verified on that team.
    """
    server = MagicMock()
    server.start_task = AsyncMock(return_value={'token': 'acme.pipe.new'})
    conn = _make_conn(account_info=_account_info(dev_team='team-1'), server=server)

    await TaskCommands.on_execute(conn, {'arguments': {'teamId': 'team-1'}})

    conn.verify_team_permission.assert_called_once_with('team-1', 'task.control')


@pytest.mark.asyncio
async def test_on_execute_foreign_team_resolves_to_dev_team():
    """A foreign teamId is ignored, so the run's team and its team layer are
    the SESSION's default team — never the client-supplied one: a client
    cannot point the run at another team at all.
    """
    server = MagicMock()
    server.start_task = AsyncMock(return_value={'token': 'acme.pipe.new'})
    conn = _make_conn(account_info=_account_info(dev_team='team-1'), server=server)

    await TaskCommands.on_execute(conn, {'arguments': {'teamId': 'team-foreign'}})

    # The session's home team is the run's team layer, never the foreign one
    kwargs = server.start_task.await_args.kwargs
    assert (kwargs['team_id'], kwargs['env_team']) == ('team-1', 'team-1')


@pytest.mark.asyncio
async def test_on_execute_a_deployment_is_never_taken_from_dap_arguments(monkeypatch):
    """arguments.deployment/runKind/trigger are IGNORED: what makes a run a
    publication's (its deployment) rides only the trusted in-process dispatch
    attributes, so a remote client can never write into the deploy continuum,
    serve through another's publication or claim a scheduled trigger.
    """
    server = MagicMock()
    server.start_task = AsyncMock(return_value={'token': 'acme.pipe.new'})
    conn = _make_conn(account_info=_account_info(), server=server)
    spoofed = {'orgId': 'org-1', 'teamId': '=team/team-1', 'projectId': 'acme.pipe'}

    await TaskCommands.on_execute(
        conn,
        {
            'arguments': {
                'pipeline': {'components': []},
                'deployment': spoofed,
                'runKind': 'deploy',
                'run_kind': 'deploy',
                'trigger': 'schedule',
            }
        },
    )

    # A client's own run is always a pipeline it sent: nothing it sends classifies it
    kwargs = server.start_task.call_args.kwargs
    assert not {'deployment', 'run_kind', 'trigger', 'rung'} & set(kwargs)


@pytest.mark.asyncio
async def test_on_execute_a_trusted_start_with_no_deployment_is_refused():
    """The dispatch's run is a publication's: one with no deployment would be taken for a sent pipeline, so it is refused."""
    from ai.modules.task.task_control import unattended_attribution

    server = MagicMock()
    server.start_task = AsyncMock(return_value={'token': 'acme.pipe.new'})
    conn = _make_conn(account_info=_account_info(), server=server)
    conn._trusted_attribution = unattended_attribution('=team/team-1', org_id='org-1')

    with pytest.raises(ValueError, match='names the deployment'):
        await TaskCommands.on_execute(conn, {'arguments': {'pipeline': {'components': []}}})
    server.start_task.assert_not_awaited()


@pytest.mark.asyncio
async def test_on_execute_trusted_attributes_classify_deploy_runs(monkeypatch):
    """The in-process dispatch sets the run's row of the rung table on its
    connection (plan 8.3); on_execute forwards it to start_task whole: an
    unattended team run has no user layer and no caller. A request's env is
    passed to nothing.
    """
    from ai.modules.task.task_control import DeploymentRef, unattended_attribution

    server = MagicMock()
    server.start_task = AsyncMock(return_value={'token': 'acme.pipe.new'})
    conn = _make_conn(account_info=_account_info(), server=server)
    conn._trusted_attribution = unattended_attribution('=team/team-1', org_id='org-1')
    conn._trusted_trigger = 'schedule'
    conn._trusted_deployment = DeploymentRef(org_id='org-1', team_id='=team/team-1', project_id='acme.pipe')

    await TaskCommands.on_execute(
        conn, {'arguments': {'pipeline': {'components': []}, 'env': {'ROCKETRIDE_X': 'spoofed'}}}
    )

    kwargs = server.start_task.call_args.kwargs
    assert (kwargs['deployment'], kwargs['trigger'], kwargs['rung']) == (
        conn._trusted_deployment,
        'schedule',
        'team',
    )
    assert 'run_kind' not in kwargs
    assert (kwargs['owner_kind'], kwargs['user_id'], kwargs['team_id'], kwargs['org_id']) == (
        'team',
        '',
        'team-1',
        'org-1',
    )
    assert (kwargs['caller_id'], kwargs['env_team']) == ('', 'team-1')
    assert not {'env', 'caller_env', 'apply_env'} & set(kwargs)
    conn.verify_team_permission.assert_not_called()


@pytest.mark.asyncio
async def test_on_execute_passes_a_requests_env_to_nothing():
    """An older client's env is applied to nothing: on_execute builds no caller env and asks for no in-place apply.

    The request goes to start_task as sent, which lists ``env`` in its reply's ``ignored``
    (``TaskServer.start_task``).
    """
    server = MagicMock()
    server.start_task = AsyncMock(return_value={'token': 'acme.pipe.new'})
    conn = _make_conn(account_info=_account_info(), server=server)
    request = {'arguments': {'pipeline': {'components': []}, 'env': {'ROCKETRIDE_B': 'caller', 'OTHER': 'x'}}}

    await TaskCommands.on_execute(conn, request)

    kwargs = server.start_task.await_args.kwargs
    assert not {'env', 'env_source', 'caller_env', 'apply_env'} & set(kwargs)
    assert server.start_task.await_args.args[0] is request


@pytest.mark.asyncio
async def test_on_execute_checks_plan_for_pipeline():
    """When the request includes a pipeline, verify_plans is invoked."""
    account = _account_info()
    server = MagicMock()
    server.start_task = AsyncMock(return_value={'token': 'acme.pipe.new'})

    conn = _make_conn(account_info=account, server=server)
    await TaskCommands.on_execute(conn, {'arguments': {'pipeline': {'components': []}}})

    conn.verify_plans.assert_called_once_with(account, {'components': []})


@pytest.mark.asyncio
async def test_on_execute_skips_plan_check_without_pipeline():
    """If the request omits pipeline, verify_plans is not invoked."""
    server = MagicMock()
    server.start_task = AsyncMock(return_value={'token': 'acme.pipe.new'})

    conn = _make_conn(account_info=_account_info(), server=server)
    await TaskCommands.on_execute(conn, {'arguments': {}})

    conn.verify_plans.assert_not_called()


@pytest.mark.parametrize('pipeline', ['x.pipe', ['a']], ids=['string', 'list'])
@pytest.mark.asyncio
async def test_on_execute_passes_a_non_object_pipeline_on_to_the_server_guard(pipeline):
    """A pipeline that is not an object (a .pipe path or a list sent as
    ``pipeline``) skips the plan check, which reads the object's keys, so the
    request reaches start_task, whose guard says what to pass. Before, the
    real plan check died first with ``'str' object has no attribute 'get'``.
    """
    from ai.modules.task.task_conn import TaskConn

    server = MagicMock()
    server.start_task = AsyncMock(return_value={'token': 'tk_new'})
    conn = _make_conn(account_info=_account_info(), server=server)
    conn.verify_plans = MethodType(TaskConn.verify_plans, conn)

    request = {'arguments': {'pipeline': pipeline}}
    await TaskCommands.on_execute(conn, request)

    server.start_task.assert_awaited_once()
    assert server.start_task.await_args.args[0] is request


# ---------------------------------------------------------------------------
# on_terminate
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_on_terminate_stops_the_control_the_request_names():
    """on_terminate stops the control the request's token slot names, by its key (its id)."""
    server = MagicMock()
    server.stop_task = AsyncMock()
    conn = _make_conn(account_info=_account_info(), server=server)
    conn.get_control = MagicMock(return_value=SimpleNamespace(key=CONTROL_ID))

    request = {'arguments': {'token': CONTROL_ID}}
    response = await TaskCommands.on_terminate(conn, request)

    conn.get_control.assert_called_once_with(request, 'task.control')
    server.stop_task.assert_awaited_once_with(CONTROL_ID)
    assert response['type'] == 'response'


@pytest.mark.asyncio
async def test_on_terminate_denied_does_not_stop_the_task():
    """A failed authorization must stop the handler before stop_task runs.

    get_control is what enforces task.control ownership here, so a caller
    without it must not be able to terminate someone else's task — the
    refusal has to happen before any side effect.
    """
    server = MagicMock()
    server.stop_task = AsyncMock()
    conn = _make_conn(account_info=_account_info(), server=server)
    conn.get_control = MagicMock(side_effect=PermissionError("Permission 'task.control' denied"))

    request = {'arguments': {'token': CONTROL_ID}}
    with pytest.raises(PermissionError, match='denied'):
        await TaskCommands.on_terminate(conn, request)

    # Pin the permission itself, not just that some check ran — the mock
    # raises on any call, so without this the test would pass even if
    # on_terminate asked for the wrong right.
    conn.get_control.assert_called_once_with(request, 'task.control')
    server.stop_task.assert_not_awaited()


@pytest.mark.asyncio
async def test_on_terminate_refuses_scoped_key_without_task_control_via_real_has_permission():
    """An endpoints-scoped key without task.control is rejected by real has_permission before get_control."""
    from ai.account.models import AccountInfo
    from ai.modules.task.task_conn import TaskConn

    scoped_data_only = AccountInfo(
        userId='user-1',
        endpoints=['acme.pipe.chat'],
        organization={
            'id': 'org-1',
            'name': 'Acme',
            'permissions': [],
            'teams': [{'id': 'team-1', 'name': 'Dev', 'permissions': ['task.data']}],
        },
    )
    server = MagicMock()
    server.stop_task = AsyncMock(return_value=True)
    conn = _make_conn(account_info=scoped_data_only, server=server)
    conn.has_permission = MethodType(TaskConn.has_permission, conn)
    conn.verify_permission = MethodType(TaskConn.verify_permission, conn)
    conn.get_control = MagicMock(return_value=SimpleNamespace(key=CONTROL_ID))

    request = {'arguments': {'token': CONTROL_ID}}
    with pytest.raises(PermissionError, match="'task.control' denied"):
        await TaskCommands.on_terminate(conn, request)

    conn.get_control.assert_not_called()
    server.stop_task.assert_not_awaited()


@pytest.mark.asyncio
async def test_on_terminate_allows_unscoped_owner_after_org_switch_via_real_auth():
    """An unscoped owner with no task.control on their current org's teams can still stop their own user-owned run."""
    from ai.account.models import AccountInfo
    from ai.modules.task.task_conn import TaskConn
    from ai.modules.task.task_server import TaskServer

    switched_owner = AccountInfo(
        userId='user-1',
        endpoints=None,
        organization={
            'id': 'org-other',
            'name': 'Other Org',
            'permissions': [],
            'teams': [{'id': 'team-other', 'name': 'ReadOnly', 'permissions': ['task.data']}],
        },
    )
    own_control = SimpleNamespace(
        key=CONTROL_ID,
        id=CONTROL_ID,
        owner_kind='user',
        owner_id='user-1',
        teamId='team-old',
        rung='me',
        address='acme.pipe.chat',
    )
    team_control = SimpleNamespace(
        key='=control/fedcba9876543210fedcba9876543210',
        id='=control/fedcba9876543210fedcba9876543210',
        owner_kind='team',
        owner_id='team-old',
        teamId='team-old',
        rung='team',
        address='acme.pipe.chat',
    )
    server = TaskServer.__new__(TaskServer)
    server._task_control = {own_control.key: own_control, team_control.key: team_control}
    server._check_engine_available = lambda control, **_: control
    server.stop_task = AsyncMock(return_value=True)

    conn = _make_conn(account_info=switched_owner, server=server)
    conn.has_permission = MethodType(TaskConn.has_permission, conn)
    conn.verify_permission = MethodType(TaskConn.verify_permission, conn)
    conn.get_token_slot = MethodType(TaskConn.get_token_slot, conn)
    conn.get_control = MethodType(TaskConn.get_control, conn)

    assert conn.has_permission('task.control') is False
    response = await TaskCommands.on_terminate(conn, {'arguments': {'token': own_control.key}})
    assert response['type'] == 'response'
    server.stop_task.assert_awaited_once_with(own_control.key)

    with pytest.raises(PermissionError, match='not your control, or it no longer exists'):
        await TaskCommands.on_terminate(conn, {'arguments': {'token': team_control.key}})
    assert server.stop_task.await_count == 1


@pytest.mark.asyncio
async def test_on_terminate_whose_engine_did_not_finish_stopping_is_not_a_success():
    """A stop that timed out waiting for its engine's teardown fails the request instead of acknowledging it."""
    server = MagicMock()
    server.stop_task = AsyncMock(return_value=False)
    conn = _make_conn(account_info=_account_info(), server=server)
    conn.get_control = MagicMock(return_value=SimpleNamespace(key=CONTROL_ID, id=CONTROL_ID))

    with pytest.raises(RuntimeError, match='did not finish stopping'):
        await TaskCommands.on_terminate(conn, {'arguments': {'token': CONTROL_ID}})

    server.stop_task.assert_awaited_once_with(CONTROL_ID)


# ---------------------------------------------------------------------------
# on_rrext_release_task (through the handler, on a real TaskServer)
# ---------------------------------------------------------------------------

catalog = sharing.catalog
engines = sharing.engines


async def _execute_on(ts, conn_id, pipeline):
    """Attach connection ``conn_id`` to the sent-pipeline control of ``pipeline`` the way on_execute does."""
    caller_conn = MagicMock()
    caller_conn.get_connection_id.return_value = conn_id
    result = await ts.start_task(
        {'command': 'execute', 'arguments': {'pipeline': copy.deepcopy(pipeline)}},
        conn=caller_conn,
        client_id='user-a',
        user_id='user-a',
        team_id='team-1',
        org_id='org-1',
        developer_id='acme',
    )
    return result, ts.control_by_key(result['token'])


def _release_conn(ts, conn_id, account_info):
    """A TaskCommands on ``ts`` whose control lookup and connection id are the real TaskConn ones."""
    from ai.modules.task.task_conn import TaskConn

    conn = TaskCommands.__new__(TaskCommands)
    conn._server = ts
    conn._connection_id = conn_id
    conn._account_info = account_info
    conn.get_token_slot = MethodType(TaskConn.get_token_slot, conn)
    conn.get_control = MethodType(TaskConn.get_control, conn)
    conn.get_connection_id = MethodType(TaskConn.get_connection_id, conn)
    conn.build_response = lambda request, body=None: {'type': 'response', 'body': body}
    conn.debug_message = MagicMock()
    return conn


def _release_request(control, created):
    return {'command': 'rrext_release_task', 'arguments': {'token': control.control_id, 'created': created}}


@pytest.mark.asyncio
async def test_on_rrext_release_task_without_task_control_is_refused_and_keeps_the_control(catalog, engines):
    """A caller who can reach the run but lacks task.control on it is refused; the control stays as it was."""
    ts = sharing._server()
    _, control = await _execute_on(ts, 101, sharing._pipeline(project_id='release-refused'))
    stranger = _release_conn(ts, 101, sharing._caller('user-b'))

    # Another user's sent-pipeline run: not theirs to release
    with pytest.raises(PermissionError):
        await TaskCommands.on_rrext_release_task(stranger, _release_request(control, True))
    assert ts._task_control.get(control.key) is control
    assert control.attached_conns == {101: 1}
    assert control.release_on_empty is False


@pytest.mark.asyncio
async def test_on_rrext_release_task_asks_for_task_control_not_mere_reachability(catalog, engines):
    """On a team-owned run a member who holds only task.data/task.monitor is refused; one with task.control is not."""
    ts = sharing._server()
    deployment = sharing.DeploymentRef(org_id='org-1', team_id='=team/team-1', project_id='docBrain')
    control = await sharing._start(
        ts, sharing._pipeline(), user='', run_kind='deploy', owner_kind='team', deployment=deployment
    )
    reader = sharing._caller('user-b')
    for team in reader.organization['teams']:
        team['permissions'] = ['task.data', 'task.monitor']

    with pytest.raises(PermissionError, match='not your control'):
        await TaskCommands.on_rrext_release_task(_release_conn(ts, 7, reader), _release_request(control, True))
    assert ts._task_control.get(control.key) is control

    # The same member with task.control reaches the handler's release (a no-op on a publication's run)
    response = await TaskCommands.on_rrext_release_task(
        _release_conn(ts, 7, sharing._caller('user-b')), _release_request(control, True)
    )
    assert response['body'] == {'terminated': False}
    assert ts._task_control.get(control.key) is control


@pytest.mark.asyncio
async def test_on_rrext_release_task_by_the_creator_of_an_unshared_idle_control_stops_it(catalog, engines):
    """The connection that created the control releases with created: true; nothing else holds it, so it stops."""
    ts = sharing._server()
    result, control = await _execute_on(ts, 101, sharing._pipeline(project_id='release-unshared'))
    conn = _release_conn(ts, 101, sharing._caller('user-a'))

    response = await TaskCommands.on_rrext_release_task(conn, _release_request(control, True))

    assert response['body'] == {'terminated': True}
    assert result['token'] not in ts._task_control


@pytest.mark.asyncio
async def test_on_rrext_release_task_keeps_a_control_another_connection_is_attached_to(catalog, engines):
    """While a second connection is still attached, the creator's release answers terminated: false and the run goes on."""
    ts = sharing._server()
    pipeline = sharing._pipeline(project_id='release-shared')
    result, control = await _execute_on(ts, 101, pipeline)
    second, _ = await _execute_on(ts, 102, pipeline)
    assert second['converged'] == 'none' and second['token'] == result['token']
    conn = _release_conn(ts, 101, sharing._caller('user-a'))

    response = await TaskCommands.on_rrext_release_task(conn, _release_request(control, True))

    assert response['body'] == {'terminated': False}
    assert ts._task_control.get(result['token']) is control and control.task.is_live
    assert control.attached_conns == {102: 1}
    assert control.release_on_empty is True


@pytest.mark.asyncio
async def test_a_failed_reuse_gives_its_attachment_back_and_the_creator_still_stops_the_control(catalog, engines):
    """A second execute whose engine never comes up is not left attached: the creator's release still stops the run."""
    ts = sharing._server()
    pipeline = sharing._pipeline(project_id='release-failed-reuse')
    result, control = await _execute_on(ts, 101, pipeline)

    # Connection 102 reuses the control, and its engine fails to come up
    ts._bring_up = AsyncMock(side_effect=RuntimeError('engine failed'))
    with pytest.raises(RuntimeError, match='engine failed'):
        await _execute_on(ts, 102, pipeline)
    ts._bring_up.assert_awaited()
    assert control.attached_conns == {101: 1}

    response = await TaskCommands.on_rrext_release_task(
        _release_conn(ts, 101, sharing._caller('user-a')), _release_request(control, True)
    )

    assert response['body'] == {'terminated': True}
    assert result['token'] not in ts._task_control


@pytest.mark.asyncio
@pytest.mark.parametrize('created', ['false', 1, None])
async def test_on_rrext_release_task_takes_only_a_json_true_as_created(catalog, engines, created):
    """A non-boolean ``created`` (the string "false" included) never marks a control for release this caller did not create."""
    ts = sharing._server()
    pipeline = sharing._pipeline(project_id='release-created-type')
    result, control = await _execute_on(ts, 101, pipeline)
    await _execute_on(ts, 102, pipeline)
    conn = _release_conn(ts, 102, sharing._caller('user-a'))

    response = await TaskCommands.on_rrext_release_task(conn, _release_request(control, created))

    assert response['body'] == {'terminated': False}
    assert control.release_on_empty is False
    assert ts._task_control.get(result['token']) is control


# ---------------------------------------------------------------------------
# on_restart
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_on_restart_rechecks_the_callers_access_to_the_team():
    """A restart decrypts the team's current secrets again, so a caller who
    passes get_control (the run's owner) but no longer holds task.control on
    the team is refused before the task restarts and loads anything. The team
    is the CONTROL's: the engine may be held by controls of other teams.
    """
    server = MagicMock()
    server.restart_task = AsyncMock()
    conn = _make_conn(account_info=_account_info(), server=server)
    conn.get_control = MagicMock(return_value=SimpleNamespace(teamId='team-9', sent_from=None))
    conn.verify_team_permission = MagicMock(side_effect=PermissionError("Permission 'task.control' denied"))

    with pytest.raises(PermissionError, match='denied'):
        await TaskCommands.on_restart(conn, {'arguments': {'token': 'acme.pipe.x'}})
    conn.verify_team_permission.assert_called_once_with('team-9', 'task.control')
    server.restart_task.assert_not_awaited()


@pytest.mark.asyncio
async def test_on_restart_delegates_to_restart_task():
    """on_restart forwards to TaskServer.restart_task and returns its body."""
    server = MagicMock()
    server.restart_task = AsyncMock(return_value={'restarted': True})
    conn = _make_conn(account_info=_account_info(), server=server)
    response = await TaskCommands.on_restart(conn, {'arguments': {'token': 'acme.pipe.x'}})
    server.restart_task.assert_awaited_once()
    assert response == {'type': 'response', 'body': {'restarted': True}}


@pytest.mark.asyncio
async def test_on_restart_propagates_server_errors():
    """If restart_task raises, on_restart logs and re-raises."""
    server = MagicMock()
    server.restart_task = AsyncMock(side_effect=RuntimeError('cannot restart'))
    conn = _make_conn(account_info=_account_info(), server=server)
    with pytest.raises(RuntimeError, match='cannot restart'):
        await TaskCommands.on_restart(conn, {'arguments': {}})
    conn.debug_message.assert_called()


@pytest.mark.asyncio
async def test_on_restart_authorizes_against_the_tasks_team():
    """on_restart routes authorization through get_control (task-team
    resolution) and never reaches restart_task when the caller lacks
    task.control on the TASK's team — the cross-team restart hole this closes.
    """
    server = MagicMock()
    server.restart_task = AsyncMock()
    conn = _make_conn(account_info=_account_info(), server=server)
    conn.get_control = MagicMock(side_effect=PermissionError('denied for this task'))

    with pytest.raises(PermissionError, match='denied for this task'):
        await TaskCommands.on_restart(conn, {'arguments': {'token': 'acme.pipe.other_team'}})

    conn.get_control.assert_called_once()
    assert conn.get_control.call_args.args[1] == 'task.control'
    server.restart_task.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize('extra', [{}, {'token': None}, {'token': ''}, {'token': 'rocketride.pipe.webhook_1'}])
async def test_on_restart_without_control_id_returns_coded_migration_hint(extra):
    """A 1.x restart() without a control id gets TASK_INVALID_ARGUMENT naming get_task_token/getTaskToken (not submit())."""
    from ai.modules.task.task_conn import TaskConn
    from ai.modules.task.task_server import TaskServer
    from ai.modules.task.types import TaskError

    server = MagicMock()
    server.restart_task = AsyncMock()
    server.control_by_id = MagicMock(
        side_effect=lambda token, account, require: TaskServer.control_by_id(server, token, account, require)
    )
    conn = _make_conn(account_info=_account_info(), server=server)
    conn.get_control = lambda req, perm='': TaskConn.get_control(conn, req, perm)
    conn.get_token_slot = lambda req: TaskConn.get_token_slot(conn, req)

    with pytest.raises(TaskError) as excinfo:
        await TaskCommands.on_restart(conn, {'arguments': {'projectId': 'pipe', 'source': 'webhook_1', **extra}})

    msg = str(excinfo.value)
    assert excinfo.value.code == TaskError.INVALID_ARGUMENT
    assert excinfo.value.field == 'token'
    assert 'get_task_token' in msg and 'getTaskToken' in msg and 'submit()' not in msg
    server.restart_task.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize('message', ['Not authenticated', 'a refusal that mentions a control id'])
async def test_on_restart_keeps_other_permission_errors_whatever_their_wording(message):
    """Only the typed NotAControlId becomes the migration hint: a plain PermissionError is re-raised as it came."""
    from ai.modules.task.types import TaskError

    server = MagicMock()
    server.restart_task = AsyncMock()
    conn = _make_conn(account_info=_account_info(), server=server)
    conn.get_control = MagicMock(side_effect=PermissionError(message))
    conn.get_token_slot = MagicMock(return_value='acme.pipe.x')

    with pytest.raises(PermissionError, match=message) as excinfo:
        await TaskCommands.on_restart(conn, {'arguments': {'token': 'acme.pipe.x'}})
    assert not isinstance(excinfo.value, TaskError)
    server.restart_task.assert_not_called()


def test_control_by_id_refuses_a_token_that_is_not_a_control_id_with_its_own_type():
    """The shape refusal is NotAControlId (still a PermissionError), so on_restart tells it apart by type."""
    from ai.modules.task.task_server import TaskServer
    from ai.modules.task.types import NotAControlId

    with pytest.raises(NotAControlId) as excinfo:
        TaskServer.control_by_id(MagicMock(), 'acme.pipe.x', _account_info(), 'task.control')
    assert isinstance(excinfo.value, PermissionError)


# ---------------------------------------------------------------------------
# on_rrext_get_task_status
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_on_rrext_get_task_status_returns_task_status_dict():
    """Resolves the caller's control and returns its own view of the status."""
    conn = _make_conn(account_info=_account_info())
    # The control's view (``status_view``: its engine's status projected to it)
    conn.get_control = MagicMock(
        return_value=SimpleNamespace(
            engine_state='running',
            status_view=lambda: {'name': 'task-1', 'state': 3},
            control_id=CONTROL_ID,
            address='acme.pipe.x',
        )
    )

    response = await TaskCommands.on_rrext_get_task_status(conn, {'arguments': {'token': CONTROL_ID}})
    conn.get_control.assert_called_once_with({'arguments': {'token': CONTROL_ID}}, 'task.monitor')
    # The body names the control: its id and its address beside the status
    assert response == {
        'type': 'response',
        'body': {
            'name': 'task-1',
            'state': 3,
            'engineState': 'running',
            'controlId': CONTROL_ID,
            'address': 'acme.pipe.x',
        },
    }


# ---------------------------------------------------------------------------
# on_rrext_get_token
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_on_rrext_get_token_resolves_the_address_through_the_one_resolver():
    """The handler forms the address from the caller's developer id and resolves it like every verb."""
    server = MagicMock()
    server.resolve_target = AsyncMock(
        return_value=SimpleNamespace(control=SimpleNamespace(address='acme.proj-1.src-1', control_id=CONTROL_ID))
    )

    conn = _make_conn(account_info=_account_info(), server=server)
    response = await TaskCommands.on_rrext_get_token(conn, {'arguments': {'projectId': 'proj-1', 'source': 'src-1'}})
    assert response == {'type': 'response', 'body': {'token': CONTROL_ID, 'address': 'acme.proj-1.src-1'}}
    server.resolve_target.assert_awaited_once_with(
        conn._account_info, 'acme.proj-1.src-1', 'task.monitor', mode=RESOLVE_ATTACH
    )


@pytest.mark.asyncio
async def test_on_rrext_get_token_team_scope_roots_the_address_at_that_team():
    """A teamId argument scopes the permission check and roots the resolution at that team."""
    server = MagicMock()
    server.resolve_target = AsyncMock(
        return_value=SimpleNamespace(control=SimpleNamespace(address='acme.proj-1.src-1', control_id=CONTROL_ID))
    )

    conn = _make_conn(account_info=_account_info(), server=server)
    conn.verify_team_permission = MagicMock()
    response = await TaskCommands.on_rrext_get_token(
        conn, {'arguments': {'projectId': 'proj-1', 'source': 'src-1', 'teamId': 'team-1'}}
    )
    assert response == {'type': 'response', 'body': {'token': CONTROL_ID, 'address': 'acme.proj-1.src-1'}}
    conn.verify_team_permission.assert_called_once_with('team-1', 'task.monitor')
    server.resolve_target.assert_awaited_once_with(
        conn._account_info, '=team/team-1/acme.proj-1.src-1', 'task.monitor', mode=RESOLVE_ATTACH
    )


@pytest.mark.asyncio
async def test_on_rrext_get_token_a_rows_audience_roots_the_address_at_its_rung():
    """A deployment row's audience passed back unchanged: a team's at its team, the caller's own at @me."""
    server = MagicMock()
    server.resolve_target = AsyncMock(
        return_value=SimpleNamespace(control=SimpleNamespace(address='acme.proj-1.src-1', control_id=CONTROL_ID))
    )
    conn = _make_conn(account_info=_account_info(), server=server)
    conn.verify_team_permission = MagicMock()
    conn.verify_permission = MagicMock()
    user_id = conn._account_info.userId
    for team_id, target in (
        ('=team/team-1', '=team/team-1/acme.proj-1.src-1'),
        (f'=user/{user_id}', '@me/acme.proj-1.src-1'),
    ):
        server.resolve_target.reset_mock()
        await TaskCommands.on_rrext_get_token(
            conn, {'arguments': {'projectId': 'proj-1', 'source': 'src-1', 'teamId': team_id}}
        )
        server.resolve_target.assert_awaited_once_with(conn._account_info, target, 'task.monitor', mode=RESOLVE_ATTACH)


@pytest.mark.asyncio
async def test_on_rrext_get_token_without_a_developer_id_cannot_form_an_address():
    """No developer id, no address: the handler says so instead of resolving a malformed one."""
    server = MagicMock()
    conn = _make_conn(
        account_info=_account_info(organization={'id': 'org-1', 'teams': [{'id': 'team-1'}]}), server=server
    )
    with pytest.raises(ValueError, match='developer id'):
        await TaskCommands.on_rrext_get_token(conn, {'arguments': {'projectId': 'proj-1', 'source': 'src-1'}})
    server.resolve_target.assert_not_called()


# ---------------------------------------------------------------------------
# on_rrext_get_tasks
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_on_rrext_get_tasks_filters_to_caller_and_running_only():
    """The list includes only live tasks the caller has team access to; a finished run is not listed."""
    from rocketride import TASK_STATE

    running_status = SimpleNamespace(state=TASK_STATE.RUNNING.value, status='running')
    completed_status = SimpleNamespace(state=TASK_STATE.COMPLETED.value, status='completed')

    def _ctrl(token, team_id, status, run_kind='dev'):
        """Build a TaskControl stub with the given team_id + status (running, or finished and not dormant)."""
        task = MagicMock()
        task.get_status = MagicMock(return_value=status)
        # owner_kind/owner_id mirror TaskControl: the team owns a deploy
        # run, the user owns a dev run.
        owner_kind = 'team' if run_kind == 'deploy' else 'user'
        owner_id = team_id if run_kind == 'deploy' else 'user-1'
        return SimpleNamespace(
            address=token,
            control_id=f'{abs(hash(token)):032x}'[:32],
            userId='user-1',
            teamId=team_id,
            run_kind=run_kind,
            owner_kind=owner_kind,
            owner_id=owner_id,
            owner=f'={owner_kind}/{owner_id}',
            pinned_version=None,
            run_identity=lambda: {'address': token, 'rung': 'team' if run_kind == 'deploy' else 'me'},
            audience=f'=team/{team_id}' if run_kind == 'deploy' else '',
            source='src',
            pipeline={'name': 'my-pipeline', 'description': 'desc'},
            deployment=None,
            task=task,
            engine_state='running' if status is running_status else 'stopped',
            status_view=lambda: vars(status),
            dormant=False,
        )

    server = MagicMock()
    # tk_running_other is a TEAM-owned deploy run in a team the caller cannot
    # access — the only run here the caller neither owns nor has team rights to.
    server._task_control = {
        'acme.pipe.running_mine': _ctrl('acme.pipe.running_mine', 'team-1', running_status),
        'acme.pipe.done_mine': _ctrl('acme.pipe.done_mine', 'team-1', completed_status),
        'acme.pipe.running_other': _ctrl('acme.pipe.running_other', 'team-other', running_status, run_kind='deploy'),
    }

    # Caller has access to team-1 only; team-other is invisible.
    organization = {
        'id': 'org-1',
        'permissions': [],
        'teams': [{'id': 'team-1', 'permissions': ['task.monitor']}],
    }
    conn = _make_conn(account_info=_account_info(user_id='user-1', organization=organization), server=server)
    response = await TaskCommands.on_rrext_get_tasks(conn, {})

    assert [t['address'] for t in response['body']['tasks']] == ['acme.pipe.running_mine']
    # The token slot carries the control id, and the row names it beside the address
    (row,) = response['body']['tasks']
    assert row['token'] == row['controlId'] == server._task_control['acme.pipe.running_mine'].control_id
    assert row['name'] == 'my-pipeline'
    # Run classification rides every row — clients must not infer deploy-ness
    # from a non-empty teamId (dev runs carry an attribution team too).
    assert response['body']['tasks'][0]['runKind'] == 'dev'
    assert response['body']['tasks'][0]['engineState'] == 'running'
    # The owner and the audience as the server composes them (plan 2.5): a
    # dev run is its user's and serves through no publication
    assert (row['owner'], row['audience']) == ('=user/user-1', '')


@pytest.mark.asyncio
async def test_on_rrext_get_tasks_falls_back_to_source_name():
    """Without pipeline.name, the task name defaults to the source id."""
    from rocketride import TASK_STATE

    status = SimpleNamespace(state=TASK_STATE.RUNNING.value, status='running')
    task = MagicMock()
    task.get_status = MagicMock(return_value=status)
    control = SimpleNamespace(
        address='acme.pipe.1',
        control_id=CONTROL_ID,
        userId='user-1',
        teamId='team-1',
        run_kind='dev',
        owner_kind='user',
        owner_id='user-1',
        owner='=user/user-1',
        pinned_version=None,
        run_identity=lambda: {'address': 'acme.pipe.1', 'rung': 'me'},
        audience='',
        source='my-source',
        pipeline=None,
        deployment=None,
        task=task,
        engine_state='running',
        status_view=lambda: vars(status),
        dormant=False,
    )

    server = MagicMock()
    server._task_control = {'acme.pipe.1': control}

    organization = {
        'id': 'org-1',
        'permissions': [],
        'teams': [{'id': 'team-1', 'permissions': ['task.monitor']}],
    }
    conn = _make_conn(account_info=_account_info(user_id='user-1', organization=organization), server=server)
    response = await TaskCommands.on_rrext_get_tasks(conn, {})
    assert response['body']['tasks'][0]['name'] == 'my-source'
    assert response['body']['tasks'][0]['description'] == 'RocketRide DTC MCP Tool'


def _visible_run(address, owner_kind, caller_id, *, team_id='team-1', org_id='org-1', run_kind=None):
    """A running control as the task list reads it, for the visibility cases below."""
    from rocketride import TASK_STATE

    status = SimpleNamespace(state=TASK_STATE.RUNNING.value, status='running')
    owner_id = {'user': caller_id, 'team': team_id, 'org': org_id}[owner_kind]
    return SimpleNamespace(
        address=address,
        control_id=f'{abs(hash(address)):032x}'[:32],
        userId=caller_id,
        teamId=team_id if owner_kind != 'org' else '',
        orgId=org_id,
        caller_id=caller_id,
        run_kind=run_kind or ('dev' if owner_kind == 'user' else 'deploy'),
        owner_kind=owner_kind,
        owner_id=owner_id,
        owner=f'={owner_kind}/{owner_id}',
        pinned_version=None,
        run_identity=lambda: {'address': address, 'rung': owner_kind},
        audience='',
        source='src',
        pipeline={'name': address},
        deployment=None,
        task=MagicMock(),
        engine_state='running',
        status_view=lambda: vars(status),
        dormant=False,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'team_perms, org_admin, expected',
    [
        # own: a plain member lists only their own runs, their call of an org publication included
        (['task.data'], False, {'acme.p.own_org_call'}),
        # team: task.monitor or team.admin on team-1 adds the team's other callers, never a personal run
        (['task.monitor'], False, {'acme.p.own_org_call', 'acme.p.teammate_team_run'}),
        (['team.admin'], False, {'acme.p.own_org_call', 'acme.p.teammate_team_run'}),
        # org: an org admin lists every run of org-1, a member's sent run and @me run included, never org-2's
        (
            [],
            True,
            {
                'acme.p.own_org_call',
                'acme.p.teammate_team_run',
                'acme.p.teammate_personal',
                'acme.p.teammate_me',
                'acme.p.teammate_org_call',
            },
        ),
    ],
)
async def test_on_rrext_get_tasks_lists_what_run_view_sees(team_perms, org_admin, expected):
    """The task list asks run_view: own, team and org views each list what they see, and nothing else."""
    runs = [
        _visible_run('acme.p.own_org_call', 'org', 'user-1'),
        _visible_run('acme.p.teammate_team_run', 'team', 'user-2'),
        _visible_run('acme.p.teammate_personal', 'user', 'user-2'),
        _visible_run('acme.p.teammate_me', 'user', 'user-2', run_kind='deploy'),
        _visible_run('acme.p.teammate_org_call', 'org', 'user-2'),
        _visible_run('acme.p.other_org_personal', 'user', 'user-3', team_id='team-9', org_id='org-2'),
    ]
    server = MagicMock()
    server._task_control = {run.address: run for run in runs}
    organization = {
        'id': 'org-1',
        'permissions': ['org.admin'] if org_admin else [],
        'teams': [{'id': 'team-1', 'permissions': team_perms}],
    }
    conn = _make_conn(account_info=_account_info(user_id='user-1', organization=organization), server=server)

    response = await TaskCommands.on_rrext_get_tasks(conn, {})

    assert {task['address'] for task in response['body']['tasks']} == expected


@pytest.mark.asyncio
async def test_on_rrext_get_tasks_lists_nothing_to_a_person_who_sees_nothing():
    """A member of another org, its admin included, lists none of these runs."""
    runs = [_visible_run('acme.p.org_call', 'org', 'user-2'), _visible_run('acme.p.team_run', 'team', 'user-2')]
    server = MagicMock()
    server._task_control = {run.address: run for run in runs}
    organization = {'id': 'org-7', 'permissions': ['org.admin'], 'teams': []}
    conn = _make_conn(account_info=_account_info(user_id='user-8', organization=organization), server=server)

    assert (await TaskCommands.on_rrext_get_tasks(conn, {}))['body']['tasks'] == []


# ---------------------------------------------------------------------------
# A published pipeline's source is its publisher's (R176)
# ---------------------------------------------------------------------------

#: The caller's organization in the tests below
_ORG = {'id': 'org-1', 'permissions': [], 'teams': [{'id': 'team-1', 'permissions': ['task.monitor']}]}


def _published_control(publisher_org, *, version=None, pinned=False):
    """A running control of the caller's, serving through a publication of ``publisher_org`` (None: the caller's spec)."""
    from rocketride import TASK_STATE

    from ai.modules.task.task_control import DeploymentRef

    status = SimpleNamespace(state=TASK_STATE.RUNNING.value, status='running')
    deployment = (
        None if publisher_org is None else DeploymentRef(org_id=publisher_org, team_id='@public', project_id='docBrain')
    )
    # Where the run lives, as TaskControl.run_identity tells it (test_run_identity.py pins the real one)
    identity = {'address': 'acme.docBrain.webhook_1', 'rung': 'public' if deployment else 'me'}
    if deployment and version is not None:
        identity['version'] = version
        if pinned:
            identity['pinned'] = True
    return SimpleNamespace(
        address='acme.docBrain.webhook_1',
        control_id=CONTROL_ID,
        userId='user-1',
        teamId='team-1',
        run_kind='deploy' if deployment else 'dev',
        owner_kind='user',
        owner_id='user-1',
        owner='=user/user-1',
        pinned_version=version if pinned else None,
        run_identity=lambda: identity,
        audience='@public' if deployment else '',
        source='webhook_1',
        pipeline={
            'schema': 2,
            'name': 'Doc brain',
            'components': [{'id': 'webhook_1', 'provider': 'rocketride.webhook'}],
        },
        deployment=deployment,
        task=MagicMock(),
        engine_state='running',
        status_view=lambda: vars(status),
        dormant=False,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('publisher_org', 'reads'), [(None, True), ('org-1', True), ('org-2', False)], ids=['spec', 'own-org', 'other-org']
)
async def test_a_pipeline_is_read_by_its_spec_owner_or_its_publishers_org_only(publisher_org, reads):
    """rrext_get_pipeline answers the caller's own spec and their own org's publication; another org's is refused."""
    control = _published_control(publisher_org)
    conn = _make_conn(account_info=_account_info(user_id='user-1', organization=_ORG))
    conn.get_control = MagicMock(return_value=control)

    if reads:
        response = await TaskCommands.on_rrext_get_pipeline(conn, {'arguments': {'token': CONTROL_ID}})
        assert response['body']['pipeline'] is control.pipeline
    else:
        with pytest.raises(PermissionError, match='published by another organization'):
            await TaskCommands.on_rrext_get_pipeline(conn, {'arguments': {'token': CONTROL_ID}})


@pytest.mark.asyncio
async def test_the_caller_of_an_org_run_sees_it_and_never_reads_its_pipeline():
    """Seeing a run is not reading its source: an @org run's caller, who holds task.data on it, is refused its
    pipeline and lists the run without it; an org admin reads both.
    """
    # Failing first: run_view answered 'own' for the caller, and the pipeline read asked nothing more
    control = _published_control('org-1')
    control.owner_kind, control.owner_id, control.owner = 'org', 'org-1', '=org/org-1'
    control.caller_id, control.teamId = 'user-1', ''
    server = MagicMock()
    server._task_control = {'org-run': control}
    caller = _make_conn(account_info=_account_info(user_id='user-1', organization=_ORG), server=server)
    caller.get_control = MagicMock(return_value=control)

    with pytest.raises(PermissionError, match="'task.monitor' denied"):
        await TaskCommands.on_rrext_get_pipeline(caller, {'arguments': {'token': CONTROL_ID}})
    [row] = (await TaskCommands.on_rrext_get_tasks(caller, {}))['body']['tasks']
    assert row['pipeline'] is None

    admin = _make_conn(
        account_info=_account_info(user_id='user-9', organization={**_ORG, 'permissions': ['org.admin']}), server=server
    )
    admin.get_control = MagicMock(return_value=control)
    response = await TaskCommands.on_rrext_get_pipeline(admin, {'arguments': {'token': CONTROL_ID}})
    assert response['body']['pipeline'] is control.pipeline
    [row] = (await TaskCommands.on_rrext_get_tasks(admin, {}))['body']['tasks']
    assert row['pipeline'] is control.pipeline


@pytest.mark.asyncio
async def test_a_key_holding_neither_monitor_nor_data_gets_no_status_or_row_of_its_owners_run():
    """A key's own scope binds it on its owner's own run: without task.monitor or task.data, no status and no row."""
    # Failing first: run_view answered 'own' for the run's caller, and neither read asked the credential
    control = _published_control(None)
    control.owner_kind, control.owner_id, control.owner = 'team', 'team-1', '=team/team-1'
    control.caller_id = 'user-1'
    server = MagicMock()
    server._task_control = {'own': control}
    conn = _make_conn(account_info=_account_info(user_id='user-1', organization=_ORG), server=server)
    conn.get_control = MagicMock(return_value=control)

    def store_only(perm):
        if perm != 'task.store':
            raise PermissionError(f'Permission {perm!r} denied')

    conn.verify_permission = MagicMock(side_effect=store_only)
    with pytest.raises(PermissionError):
        await TaskCommands.on_rrext_get_task_status(conn, {'arguments': {'token': CONTROL_ID}})
    assert (await TaskCommands.on_rrext_get_tasks(conn, {}))['body']['tasks'] == []

    # The same caller's key holding task.data reads both
    conn.verify_permission = MagicMock()
    await TaskCommands.on_rrext_get_task_status(conn, {'arguments': {'token': CONTROL_ID}})
    assert len((await TaskCommands.on_rrext_get_tasks(conn, {}))['body']['tasks']) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('held', [(), ('task.data',)], ids=['neither', 'data-only'])
async def test_a_key_without_monitor_reads_no_pipeline_of_its_owners_own_run(held):
    """
    The pipeline source needs task.monitor on the key too: the owner's own dev run included, which grants its
    owner everything by identity.
    """
    # Failing first: the source gates asked the run's permissions only, which the owner holds in full
    control = _published_control(None)
    server = MagicMock()
    server._task_control = {'own': control}
    conn = _make_conn(account_info=_account_info(user_id='user-1', organization=_ORG), server=server)
    conn.get_control = MagicMock(return_value=control)

    def scoped(perm):
        if perm not in held:
            raise PermissionError(f'Permission {perm!r} denied')

    conn.verify_permission = MagicMock(side_effect=scoped)
    with pytest.raises(PermissionError):
        await TaskCommands.on_rrext_get_pipeline(conn, {'arguments': {'token': CONTROL_ID}})
    rows = (await TaskCommands.on_rrext_get_tasks(conn, {}))['body']['tasks']
    assert all(row['pipeline'] is None for row in rows)


@pytest.mark.asyncio
async def test_the_task_list_withholds_the_source_of_another_orgs_published_pipeline():
    """The row of a run of another org's agent lists the run, with no pipeline; the caller's own rows keep theirs."""
    server = MagicMock()
    server._task_control = {'mine': _published_control('org-1'), 'theirs': _published_control('org-2')}
    conn = _make_conn(account_info=_account_info(user_id='user-1', organization=_ORG), server=server)

    rows = (await TaskCommands.on_rrext_get_tasks(conn, {}))['body']['tasks']

    assert [row['pipeline'] is not None for row in rows] == [True, False]
    assert rows[1]['name'] == 'Doc brain' and rows[1]['address'] == 'acme.docBrain.webhook_1'


@pytest.mark.asyncio
async def test_the_task_list_tells_a_runs_rung_version_and_pin_as_its_events_do():
    """One meaning in every list: ``version`` is the version SERVED, and ``pinned`` says the caller pinned it."""
    server = MagicMock()
    server._task_control = {
        'sent': _published_control(None),
        'published': _published_control('org-1', version=3),
        'pinned': _published_control('org-1', version=3, pinned=True),
    }
    conn = _make_conn(account_info=_account_info(user_id='user-1', organization=_ORG), server=server)

    rows = (await TaskCommands.on_rrext_get_tasks(conn, {}))['body']['tasks']

    # A sent pipeline (on @me) serves no version; a publication's run names the
    # one it serves; only a `:N` run is pinned (and only its version opens a
    # pinned run's own monitor key and log stream)
    assert [(row['rung'], row['version'], row['pinned']) for row in rows] == [
        ('me', None, False),
        ('public', 3, False),
        ('public', 3, True),
    ]


# ---------------------------------------------------------------------------
# on_rrext_store dispatcher
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_on_rrext_store_dispatches_to_known_subcommand(monkeypatch):
    """A known subcommand is dispatched via _store_subcommand_handlers."""
    server = MagicMock()
    server.store = MagicMock()
    fs = MagicMock()
    fs.stat = AsyncMock(return_value={'exists': True, 'size': 0})
    _patch_store_file_store(monkeypatch, fs)

    conn = _make_conn(account_info=_account_info(), server=server)
    response = await StoreCommands.on_rrext_store(conn, {'arguments': {'subcommand': 'fs_stat', 'path': 'foo.txt'}})
    assert response['body'] == {'exists': True, 'size': 0}


@pytest.mark.asyncio
async def test_on_rrext_store_unknown_subcommand_raises():
    """An unknown subcommand raises ValueError."""
    conn = _make_conn(account_info=_account_info())
    with pytest.raises(ValueError, match='Unknown subcommand'):
        await StoreCommands.on_rrext_store(conn, {'arguments': {'subcommand': 'nope'}})


@pytest.mark.asyncio
async def test_on_rrext_store_missing_subcommand_raises():
    """A missing subcommand raises ValueError early."""
    conn = _make_conn(account_info=_account_info())
    with pytest.raises(ValueError, match='Subcommand is required'):
        await StoreCommands.on_rrext_store(conn, {'arguments': {}})


def _then_signed_in(conn, info, answer):
    """An awaited store call that answers ``answer`` once a second `auth` installed ``info`` on the connection."""

    async def step(*args, **kwargs):
        conn._session_epoch += 1
        conn._account_info = info
        if isinstance(answer, Exception):
            raise answer
        return answer

    return step


@pytest.mark.asyncio
async def test_a_store_read_answers_no_one_once_another_person_holds_the_connection(monkeypatch):
    """R324: what the store read was the asker's; the next person gets a refusal, never the bytes or the stat."""
    from ai.modules.task.types import SessionChanged

    conn = _make_conn(account_info=_account_info())
    fs = MagicMock()
    fs.stat = _then_signed_in(conn, _account_info(user_id='user-2'), {'exists': True, 'size': 7})
    _patch_store_file_store(monkeypatch, fs)

    with pytest.raises(SessionChanged, match='its answer was not sent: send it again'):
        await StoreCommands.on_rrext_store(conn, {'arguments': {'subcommand': 'fs_stat', 'path': 'foo.txt'}})


@pytest.mark.asyncio
async def test_a_store_read_spanning_a_refresh_of_the_same_persons_session_is_answered(monkeypatch):
    """A token refresh leaves the person and their rights: the read is answered, as it was before R324."""
    conn = _make_conn(account_info=_account_info())
    fs = MagicMock()
    fs.stat = _then_signed_in(conn, _account_info(), {'exists': True, 'size': 7})
    _patch_store_file_store(monkeypatch, fs)

    response = await StoreCommands.on_rrext_store(conn, {'arguments': {'subcommand': 'fs_stat', 'path': 'foo.txt'}})
    assert response['body'] == {'exists': True, 'size': 7}


@pytest.mark.asyncio
async def test_a_store_change_refused_after_a_sign_in_says_to_look_at_what_stands(monkeypatch):
    """A delete may have been made: sending it again is not the advice, and its error (a path) is not passed on."""
    from ai.modules.task.types import SessionChanged

    conn = _make_conn(account_info=_account_info())
    fs = MagicMock()
    fs.delete = _then_signed_in(conn, _account_info(user_id='user-2'), FileNotFoundError('users/user-1/foo.txt'))
    _patch_store_file_store(monkeypatch, fs)

    with pytest.raises(SessionChanged) as refused:
        await StoreCommands.on_rrext_store(conn, {'arguments': {'subcommand': 'fs_delete', 'path': 'foo.txt'}})
    assert 'look at the file' in str(refused.value)
    assert 'user-1' not in str(refused.value)


@pytest.mark.asyncio
async def test_an_open_spanning_a_sign_in_ends_its_handle_unsaved_and_is_refused_as_a_read(monkeypatch):
    """An open spanning a session change ends its handle: a write handle is discarded, so nothing was changed."""
    from ai.modules.task.types import SessionChanged

    conn = _make_conn(account_info=_account_info())
    fs = MagicMock()
    fs.open_write = _then_signed_in(conn, _account_info(user_id='user-2'), 'handle-1')
    fs.close_write = AsyncMock()
    fs.discard_write = AsyncMock()
    _patch_store_file_store(monkeypatch, fs)
    with pytest.raises(SessionChanged, match='its answer was not sent: send it again'):
        await StoreCommands.on_rrext_store(
            conn, {'arguments': {'subcommand': 'fs_open', 'path': 'foo.txt', 'mode': 'w'}}
        )
    fs.discard_write.assert_awaited_once_with('handle-1')
    fs.close_write.assert_not_awaited()

    conn = _make_conn(account_info=_account_info())
    fs = MagicMock()
    fs.open_read = _then_signed_in(conn, _account_info(user_id='user-2'), {'handle': 'handle-2', 'size': 7})
    fs.close_read = AsyncMock()
    _patch_store_file_store(monkeypatch, fs)
    with pytest.raises(SessionChanged, match='its answer was not sent: send it again'):
        await StoreCommands.on_rrext_store(conn, {'arguments': {'subcommand': 'fs_open', 'path': 'foo.txt'}})
    fs.close_read.assert_awaited_once_with('handle-2')


# ---------------------------------------------------------------------------
# Selected _store_fs_* handlers
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_store_fs_open_write_returns_handle_id(monkeypatch):
    """fs_open with mode='w' creates a write handle and returns its id."""
    server = MagicMock()
    fs = MagicMock()
    fs.open_write = AsyncMock(return_value='h-123')
    _patch_store_file_store(monkeypatch, fs)

    conn = _make_conn(account_info=_account_info(), server=server, connection_id=42)
    args = {'path': 'foo.txt', 'mode': 'w'}
    response = await StoreCommands._store_fs_open(conn, {}, args)
    fs.open_write.assert_awaited_once_with('foo.txt')
    assert response['body'] == {'handle': 'h-123'}


@pytest.mark.asyncio
async def test_store_fs_close_with_discard_ends_a_write_without_committing_it(monkeypatch):
    """fs_close commits a write handle; with discard it ends the write and the file keeps what it had."""
    fs = MagicMock()
    fs.close_write = AsyncMock()
    fs.discard_write = AsyncMock()
    _patch_store_file_store(monkeypatch, fs)
    conn = _make_conn(account_info=_account_info())

    await StoreCommands._store_fs_close(conn, {}, {'handle': 'h-1', 'mode': 'w', 'discard': True})
    await StoreCommands._store_fs_close(conn, {}, {'handle': 'h-2', 'mode': 'w'})

    fs.discard_write.assert_awaited_once_with('h-1')
    fs.close_write.assert_awaited_once_with('h-2')


@pytest.mark.asyncio
async def test_store_fs_open_read_returns_metadata(monkeypatch):
    """fs_open default mode opens for reading and returns the metadata dict."""
    server = MagicMock()
    fs = MagicMock()
    fs.open_read = AsyncMock(return_value={'handle': 'h-456', 'size': 1024})
    _patch_store_file_store(monkeypatch, fs)

    conn = _make_conn(account_info=_account_info(), server=server, connection_id=7)
    response = await StoreCommands._store_fs_open(conn, {}, {'path': 'foo.txt'})
    fs.open_read.assert_awaited_once_with('foo.txt')
    assert response['body'] == {'handle': 'h-456', 'size': 1024}


@pytest.mark.asyncio
async def test_store_fs_read_clamps_negative_offset(monkeypatch):
    """Negative offset is reset to 0 before forwarding to FileStore."""
    server = MagicMock()
    fs = MagicMock()
    fs.read_chunk = AsyncMock(return_value=b'data')
    _patch_store_file_store(monkeypatch, fs)

    conn = _make_conn(account_info=_account_info(), server=server)
    args = {'handle': 'h-1', 'offset': -50, 'length': 100}
    await StoreCommands._store_fs_read(conn, {}, args)
    fs.read_chunk.assert_awaited_once()
    call_args = fs.read_chunk.call_args
    # The clamped offset is the second positional or 'offset' kwarg.
    if 'offset' in call_args.kwargs:
        assert call_args.kwargs['offset'] == 0
    else:
        assert call_args.args[1] == 0


# ---------------------------------------------------------------------------
# Virtual roots ('@' lists one entry per root) in fs_list_dir / fs_stat
# ---------------------------------------------------------------------------


def _org_account(*, teams=None, org_perms=()):
    """Account stub with an organization for scope-mount tests."""
    return _account_info(
        organization={
            'id': 'org-1',
            'name': 'Acme',
            'permissions': list(org_perms),
            'teams': teams
            if teams is not None
            else [{'id': 'team-1', 'name': 'Development', 'permissions': ['task.store']}],
        }
    )


@pytest.mark.asyncio
async def test_root_listing_is_pure_and_filters_reserved_names(monkeypatch):
    """Simple mode: the root listing is the caller's own tree ONLY — no
    injected mounts — and reserved '@'/'=' physical names are dropped.
    """
    server = MagicMock()
    fs = MagicMock()
    fs.list_dir = AsyncMock(
        return_value={
            'entries': [
                {'name': 'docs', 'type': 'dir'},
                {'name': '@legacy', 'type': 'dir'},
                {'name': '=old', 'type': 'file'},
            ],
            'count': 3,
        }
    )
    _patch_store_file_store(monkeypatch, fs)

    conn = _make_conn(account_info=_org_account(org_perms=['org.admin']), server=server)
    response = await StoreCommands._store_fs_list_dir(conn, {}, {'path': ''})

    names = [e['name'] for e in response['body']['entries']]
    assert names == ['docs']
    assert response['body']['count'] == 1


@pytest.mark.asyncio
async def test_at_listing_shows_one_entry_per_root_by_capability(monkeypatch):
    """'@' lists one entry per root (plan 2.5): @me always, one @<team> per
    membership, @org only for org.admin.
    """
    server = MagicMock()
    fs = MagicMock()
    fs.list_dir = AsyncMock()
    _patch_store_file_store(monkeypatch, fs)

    conn = _make_conn(account_info=_org_account(org_perms=['org.admin']), server=server)
    response = await StoreCommands._store_fs_list_dir(conn, {}, {'path': '@'})
    assert [e['name'] for e in response['body']['entries']] == ['@me', '@Development', '@org']

    conn = _make_conn(account_info=_org_account(), server=server)
    response = await StoreCommands._store_fs_list_dir(conn, {}, {'path': '@'})
    assert [e['name'] for e in response['body']['entries']] == ['@me', '@Development']

    # The roots are virtual — the store is never consulted.
    fs.list_dir.assert_not_called()


@pytest.mark.asyncio
async def test_at_listing_names_teams_with_their_ids_not_storage(monkeypatch):
    """A team's entry is VIRTUAL: its root by display name with the id in the
    entry body — never a physical teams/ listing. An = root is never listed,
    and a team whose name the grammar cannot carry stays reachable by id only.
    """
    server = MagicMock()
    fs = MagicMock()
    fs.list_dir = AsyncMock()
    _patch_store_file_store(monkeypatch, fs)

    account = _org_account()
    account.organization['teams'].append({'id': 'team-9', 'name': 'Public', 'permissions': ['task.store']})
    conn = _make_conn(account_info=account, server=server)
    response = await StoreCommands._store_fs_list_dir(conn, {}, {'path': '@'})

    fs.list_dir.assert_not_called()
    assert response['body']['entries'] == [
        {'name': '@me', 'type': 'dir', 'virtual': True},
        {'name': '@Development', 'type': 'dir', 'id': 'team-1', 'virtual': True},
    ]


@pytest.mark.asyncio
async def test_stat_scope_mounts_synthesize_directories(monkeypatch):
    """fs_stat on '@' and on the @me and @org roots reports a virtual directory."""
    server = MagicMock()
    fs = MagicMock()
    fs.stat = AsyncMock()
    _patch_store_file_store(monkeypatch, fs)

    conn = _make_conn(account_info=_org_account(), server=server)
    for path in ('@', '@me', '@ME', '@org', '/@me/', '\\@org'):
        response = await StoreCommands._store_fs_stat(conn, {}, {'path': path})
        assert response['body'] == {'exists': True, 'type': 'dir', 'virtual': True}
    fs.stat.assert_not_called()


@pytest.mark.asyncio
async def test_no_org_session_at_listing(monkeypatch):
    """A session without an organization still gets @me (it has no teams)
    but never @org.
    """
    server = MagicMock()
    fs = MagicMock()
    fs.list_dir = AsyncMock()
    _patch_store_file_store(monkeypatch, fs)

    conn = _make_conn(account_info=_account_info(), server=server)
    response = await StoreCommands._store_fs_list_dir(conn, {}, {'path': '@'})

    assert [e['name'] for e in response['body']['entries']] == ['@me']


# ---------------------------------------------------------------------------
# System trees (.logs / .deployments) hidden from listings
# ---------------------------------------------------------------------------


def _fs_with_system_entries():
    """File-store mock whose listing includes the system trees."""
    fs = MagicMock()
    fs.list_dir = AsyncMock(
        return_value={
            'entries': [
                {'name': '.logs', 'type': 'dir'},
                {'name': '.deployments', 'type': 'dir'},
                {'name': 'docs', 'type': 'dir'},
            ],
            'count': 3,
        }
    )
    return fs


@pytest.mark.asyncio
async def test_listing_hides_system_trees_from_ordinary_sessions(monkeypatch):
    """.logs/.deployments are system-owned: invisible at every scope root
    for callers without sys.admin.
    """
    fs = _fs_with_system_entries()
    _patch_store_file_store(monkeypatch, fs)

    conn = _make_conn(account_info=_org_account(), server=MagicMock())
    # The tail of the matrix is the normalization-bypass family: spellings
    # that reach a scope root only AFTER normalize_path collapses them
    # ('@me//', '/@me/.', '\\@me', '/'). The filter and the store must judge
    # the SAME normalized path — filtering on the raw spelling would let
    # these list the user root with the system trees visible.
    for path in (
        '',
        '@me',
        '@ME',
        '@org',
        '@Development',
        '=team/team-1',
        '=org/org-1',
        '=user/other-user',
        '@me//',
        '/@me/.',
        '\\@me',
        '\\=team\\team-1',
        '/',
    ):
        response = await StoreCommands._store_fs_list_dir(conn, {}, {'path': path})
        names = [e['name'] for e in response['body']['entries']]
        assert '.logs' not in names and '.deployments' not in names
        assert 'docs' in names


@pytest.mark.asyncio
async def test_listing_shows_system_trees_to_sys_admin(monkeypatch):
    """sys.admin may do anything with the system trees — including see them."""
    fs = _fs_with_system_entries()
    _patch_store_file_store(monkeypatch, fs)

    account = _org_account()
    account.sysPermissions = ['sys.admin']
    conn = _make_conn(account_info=account, server=MagicMock())
    response = await StoreCommands._store_fs_list_dir(conn, {}, {'path': ''})

    names = [e['name'] for e in response['body']['entries']]
    assert '.logs' in names and '.deployments' in names


@pytest.mark.asyncio
async def test_nested_listing_keeps_user_dirs_named_like_system_trees(monkeypatch):
    """Only SCOPE ROOTS host system trees — a nested dir a user happened to
    name '.logs' stays visible (the store would resolve it normally too).
    """
    fs = _fs_with_system_entries()
    _patch_store_file_store(monkeypatch, fs)

    conn = _make_conn(account_info=_org_account(), server=MagicMock())
    response = await StoreCommands._store_fs_list_dir(conn, {}, {'path': 'docs/sub'})

    names = [e['name'] for e in response['body']['entries']]
    assert '.logs' in names and '.deployments' in names


# ---------------------------------------------------------------------------
# Constructor — exercises the dispatch-table population
# ---------------------------------------------------------------------------


def test_store_commands_init_builds_subcommand_dispatch_table():
    """StoreCommands.__init__ stores a fully-populated _store_subcommand_handlers dict."""
    conn = StoreCommands.__new__(StoreCommands)
    StoreCommands.__init__(conn, connection_id=1, server=None, transport=None)
    assert set(conn._store_subcommand_handlers.keys()) == {
        'fs_open',
        'fs_read',
        'fs_read_many',
        'fs_write',
        'fs_close',
        'fs_delete',
        'fs_list_dir',
        'fs_mkdir',
        'fs_rmdir',
        'fs_stat',
        'fs_rename',
        # Whole-document JSON in ONE operation (no open-handle window — the
        # zero-byte global.json fix); see cmd_store.fs_put_json.
        'fs_get_json',
        'fs_put_json',
        'fs_geturl',
    }


@pytest.mark.asyncio
async def test_on_execute_never_exposes_server_settings_to_sys_admin(monkeypatch):
    """A run is handed no environment at all, even a sys.admin's: no server RR_* setting rides into it.

    Nothing fills a ``${...}`` in a pipeline, so there is no layer of values for a setting to reach a node
    config through.
    """
    monkeypatch.setenv('RR_TEST_INTERNAL_SECRET', 'must-not-leak')

    account = _account_info(dev_team='team-1')
    account.sysPermissions = ['sys.admin']
    server = MagicMock()
    server.start_task = AsyncMock(return_value={'token': 'acme.pipe.new'})
    conn = _make_conn(account_info=account, server=server)

    await TaskCommands.on_execute(conn, {'arguments': {'pipeline': {'components': []}}})

    call = server.start_task.await_args
    assert not {'env', 'env_source', 'caller_env', 'apply_env'} & set(call.kwargs)
    assert 'must-not-leak' not in repr(call)


# ---------------------------------------------------------------------------
# R314: a session replaced while a handler awaits
# ---------------------------------------------------------------------------


def _replace_session(conn) -> None:
    """What a second `auth` on the connection does: TaskConn._end_session bumps the epoch, on_auth installs the next identity."""
    conn._session_epoch += 1
    conn._account_info = _account_info(
        user_id='user-2',
        dev_team='team-9',
        organization={'id': 'org-2', 'teams': [{'id': 'team-9'}], 'developerId': 'other'},
    )


def _foreign_team_conn(server):
    """A session whose dev team is outside its own team list, so the org lookup awaits the account backend."""
    organization = {'id': 'org-1', 'teams': [{'id': 'team-other'}], 'developerId': 'acme'}
    return _make_conn(account_info=_account_info(dev_team='team-1', organization=organization), server=server)


@pytest.mark.asyncio
async def test_on_execute_starts_nothing_when_the_session_is_replaced_while_the_org_resolves(monkeypatch):
    """The plain (non-app) path: a second auth during the org lookup is refused, no run mixing two sessions."""
    from ai.account import account as account_mod
    from ai.modules.task.types import SessionChanged

    server = MagicMock()
    server.start_task = AsyncMock(return_value={'token': 'acme.pipe.new'})
    conn = _foreign_team_conn(server)

    async def get_team(team_id):
        _replace_session(conn)
        return {'orgId': 'org-1'}

    monkeypatch.setattr(account_mod, 'get_team', get_team)
    with pytest.raises(SessionChanged, match='session changed.*run it again'):
        await TaskCommands.on_execute(conn, {'arguments': {'pipeline': {'components': []}}})
    server.start_task.assert_not_called()


@pytest.mark.asyncio
async def test_on_execute_starts_with_one_sessions_identity_when_the_org_resolves_from_the_backend(monkeypatch):
    """The same lookup without a replacement starts the run with the snapshot's user, team, org and owner."""
    from ai.account import account as account_mod

    server = MagicMock()
    server.start_task = AsyncMock(return_value={'token': 'acme.pipe.new'})
    conn = _foreign_team_conn(server)
    info = conn._account_info
    monkeypatch.setattr(account_mod, 'get_team', AsyncMock(return_value={'orgId': 'org-1'}))

    await TaskCommands.on_execute(conn, {'arguments': {'pipeline': {'components': []}}})
    kwargs = server.start_task.await_args.kwargs
    assert (kwargs['user_id'], kwargs['team_id'], kwargs['org_id'], kwargs['developer_id']) == (
        'user-1',
        'team-1',
        'org-1',
        'acme',
    )
    assert kwargs['owner_account'] is info


@pytest.mark.asyncio
async def test_on_execute_answers_no_one_when_the_session_is_replaced_while_the_run_starts():
    """The start awaits (the wait for running can take seconds): the run is the first session's, and the next
    session never receives its control id and address.
    """
    from ai.modules.task.types import SessionChanged

    server = MagicMock()
    conn = _make_conn(account_info=_account_info(), server=server)

    async def started_then_replaced(*args, **kwargs):
        _replace_session(conn)
        return {'token': CONTROL_ID, 'address': 'acme.pipe.src'}

    server.start_task = AsyncMock(side_effect=started_then_replaced)
    with pytest.raises(SessionChanged, match="session changed.*previous session's"):
        await TaskCommands.on_execute(conn, {'arguments': {'pipeline': {'components': []}}})
    # The run started for the first session, and nothing carrying it was built for the next
    assert server.start_task.await_args.kwargs['user_id'] == 'user-1'
    conn.build_response.assert_not_called()


@pytest.mark.asyncio
async def test_on_rrext_get_token_issues_nothing_when_the_session_is_replaced_while_it_resolves():
    """The control was resolved for the session that asked: one replaced during the resolver's await gets no token."""
    from ai.modules.task.types import SessionChanged

    server = MagicMock()
    conn = _make_conn(account_info=_account_info(), server=server)
    info = conn._account_info
    asked = []

    async def resolve_target(account_info, target, perm, mode=None):
        asked.append(account_info)
        _replace_session(conn)
        return SimpleNamespace(control=SimpleNamespace(address='acme.proj-1.src-1', control_id=CONTROL_ID))

    server.resolve_target = resolve_target
    with pytest.raises(SessionChanged, match='session changed.*token again'):
        await TaskCommands.on_rrext_get_token(conn, {'arguments': {'projectId': 'proj-1', 'source': 'src-1'}})
    conn.build_response.assert_not_called()
    # The resolution was asked for the snapshot's session
    assert asked == [info]


@pytest.mark.asyncio
async def test_a_listing_whose_session_is_replaced_while_it_reads_goes_to_no_one(monkeypatch):
    """The tree was the first session's, filtered by its permissions: a second auth meanwhile (here a sys.admin) gets nothing."""
    from ai.modules.task.types import SessionChanged

    fs = _fs_with_system_entries()
    listed = fs.list_dir.return_value
    _patch_store_file_store(monkeypatch, fs)
    conn = _make_conn(account_info=_org_account(), server=MagicMock())

    async def listed_then_replaced(path):
        _replace_session(conn)
        conn._account_info.sysPermissions = ['sys.admin']
        return listed

    fs.list_dir = AsyncMock(side_effect=listed_then_replaced)
    with pytest.raises(SessionChanged, match='session changed.*list it again'):
        await StoreCommands._store_fs_list_dir(conn, {}, {'path': '@me'})
    conn.build_response.assert_not_called()
