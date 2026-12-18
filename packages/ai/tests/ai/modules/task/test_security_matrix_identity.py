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

"""Named-pipes security matrix, identity rows (plan section 14, Step 3).

Rows S1, S4, S6, S10 and S13: task tokens are gone, every lookup runs with
the request's account, the address grammar is enforced at execute and
publish, the HTTP door takes header credentials only, and the task-file
identity names the authenticated user. Every test here was RED before the
identity work landed and is GREEN after it.
"""

from __future__ import annotations

import itertools
import asyncio
from types import MethodType, SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from rocketride import EVENT_TYPE
from starlette.datastructures import QueryParams

from ai.account.base import AccountBase
from ai.account.models import AccountInfo
from ai.modules.task.address import (
    build_address,
    check_endpoint_scope,
    control_in_endpoint_scope,
    parse_address,
    validate_component_ids,
    validate_identity,
)
from ai.modules.task.commands.cmd_misc import MiscCommands
from ai.modules.task.commands.cmd_monitor import MonitorCommands, owner_key
from ai.modules.task.task_control import RESOLVE_ATTACH, TaskControl, mint_control_id
from ai.modules.task.task_server import ControlRegistry, EngineRegistry, TaskServer
from ai.modules.task.types import TaskError
from ai.modules.task.trace_owner import TraceOwners


# =============================================================================
# HELPERS
# =============================================================================


def _server() -> TaskServer:
    """A TaskServer shell holding only the registries the resolver reads."""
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
    ts.broadcast_server_event = AsyncMock()
    return ts


def _account(*, user_id='user-a', team_id='team-1', developer_id='acme', endpoints=None):
    """An AccountInfo with one team membership carrying the task permissions."""
    return AccountInfo(
        auth='rr_key',
        userId=user_id,
        devTeam=team_id,
        organization={
            'id': 'org-1',
            'name': 'Acme',
            'permissions': [],
            'teams': [{'id': team_id, 'name': 'Dev', 'permissions': ['task.control', 'task.data', 'task.monitor']}],
            'developerId': developer_id,
        },
        endpoints=endpoints,
    )


async def _attach(ts: TaskServer, target: str, account: AccountInfo, require=None) -> TaskControl:
    """The control ``resolve_target`` attaches to for ``target``: registered controls only, nothing starts."""
    return (await ts.resolve_target(account, target, require, mode=RESOLVE_ATTACH)).control


def _control(
    ts: TaskServer,
    *,
    run_kind='dev',
    owner_kind='',
    user_id='user-a',
    team_id='team-1',
    developer_id='acme',
    project_id='docBrain',
    source='parsePDF',
    rung='',
    caller_id=None,
) -> TaskControl:
    """
    Register a live control on ``ts`` the way start_task stamps one (``rung`` = a trusted dispatch's stamp).

    The caller is the ledger user unless given: a team control with no user
    is a run with no caller (a schedule), which no caller's walk answers.
    """
    control = TaskControl()
    control.run_kind = run_kind
    control.owner_kind = owner_kind or ('team' if run_kind == 'deploy' else 'user')
    control.userId = user_id
    control.caller_id = user_id if caller_id is None else caller_id
    control.teamId = team_id
    control.orgId = 'org-1'
    control.developer_id = developer_id
    control.project_id = project_id
    control.source = source
    control.address = build_address(developer_id, project_id, source)
    control.id = control.address
    # The rung is stamped from the audience; these tests stamp the one each owner kind answers on
    control.rung = rung or (
        'spec' if run_kind == 'dev' else {'user': 'me', 'team': 'team', 'org': 'org'}[control.owner_kind]
    )
    control.control_id = control.key = mint_control_id()
    control.task = MagicMock()
    control.task.is_task_complete.return_value = False
    control.task.dormant_reason = None
    control.task.stop_task = AsyncMock()
    control.task.left_running = False
    control.task.wait_terminated = AsyncMock()
    ts._task_control[control.key] = control
    return control


def _pipeline(*components: str, source='parsePDF', project_id='docBrain'):
    """A minimal pipeline whose components carry the given ids."""
    return {
        'schema': 2,
        'project_id': project_id,
        'source': source,
        'components': [{'id': cid, 'provider': 'rocketride.webhook', 'config': {}} for cid in components],
    }


def _launch_request(pipeline, **extra):
    return {'command': 'execute', 'arguments': {'pipeline': pipeline, **extra}}


# =============================================================================
# S1 — tokens are gone: nothing mints one, nothing accepts one
# =============================================================================


def test_s1_account_base_has_no_token_minter():
    """No code path mints a task token: the digest helper is deleted."""
    assert not hasattr(AccountBase, 'generate_token')


def test_s1_task_server_registers_no_token_authenticator():
    """The task server no longer answers credentials at all."""
    assert not hasattr(TaskServer, 'authenticate')
    assert not hasattr(TaskServer, 'get_task_control_by_public_key')
    assert not hasattr(TaskServer, 'get_task_control')
    assert not hasattr(TaskServer, 'get_task')


@pytest.mark.asyncio
@pytest.mark.parametrize('credential', ['tk_0123456789abcdef', 'pk_0123456789abcdef'])
async def test_s1_legacy_token_strings_are_an_auth_error(credential):
    """A tk_/pk_ string fails the credential chain outright (hard break, no flag)."""
    from ai.web.server import WebServer

    web = WebServer.__new__(WebServer)
    web._authenticators = []
    web.account = SimpleNamespace(authenticate=AsyncMock(return_value=None))

    result = await web.authenticate_credential(credential)

    assert result == (401, 'Invalid authorization provided')


def test_s1_control_carries_no_token_fields():
    """The control is addressed, never tokened."""
    fields = set(TaskControl.__dataclass_fields__)
    assert 'token' not in fields
    assert 'public_auth' not in fields
    assert {'address', 'key', 'developer_id'} <= fields


# =============================================================================
# S4 — every lookup runs with the request's account; no owner qualifier exists
# =============================================================================


def test_s4_unscoped_lookup_no_longer_exists():
    """There is ONE resolver: the project/source lookup beside it is gone (plan 3.2, C.6b)."""
    assert not hasattr(TaskServer, 'get_task_control_by_project')


async def test_s4_user_b_never_resolves_user_a_dev_control():
    """B's resolution of A's @spec address walks B's rungs and finds nothing."""
    ts = _server()
    a_control = _control(ts, user_id='user-a')

    resolved = await _attach(ts, a_control.address, _account(user_id='user-a'), 'task.data')
    assert resolved is a_control

    with pytest.raises(TaskError) as denied:
        await _attach(ts, a_control.address, _account(user_id='user-b'), 'task.data')
    assert denied.value.code == TaskError.NOT_REGISTERED


async def test_s4_resolution_requires_the_permission_on_every_call():
    """A caller without the required permission is refused even on their own run."""
    ts = _server()
    control = _control(ts)
    viewer = AccountInfo(
        auth='rr_key',
        userId='user-a',
        organization={'id': 'org-1', 'name': '', 'permissions': [], 'teams': [], 'developerId': 'acme'},
    )
    # A user-owned run grants its owner everything by identity ...
    assert await _attach(ts, control.address, viewer, 'task.control') is control
    # ... but a TEAM-owned run resolves through membership, and the viewer has
    # none: the run is simply not on any rung they can reach (no existence leak).
    team_run = _control(ts, run_kind='deploy', owner_kind='team', project_id='nightly')
    with pytest.raises(TaskError) as denied:
        await _attach(ts, team_run.address, viewer, 'task.monitor')
    assert denied.value.code == TaskError.NOT_REGISTERED
    # A member holding task.monitor on that team reaches it, and only with the
    # permission the request names.
    member = _account(team_id='team-1', developer_id='acme')
    assert await _attach(ts, team_run.address, member, 'task.monitor') is team_run
    with pytest.raises(PermissionError):
        await _attach(ts, team_run.address, member, 'task.store')


async def test_s4_a_foreign_developer_prefix_is_not_the_callers_dev_rung():
    """The @spec rung matches only when the address prefix is the caller's developer id."""
    ts = _server()
    control = _control(ts, developer_id='acme')
    with pytest.raises(TaskError):
        await _attach(ts, 'globex.docBrain.parsePDF', _account(developer_id='globex'), 'task.data')
    assert await _attach(ts, control.address, _account(developer_id='acme'), 'task.data') is control


async def test_s4_two_teams_running_one_address_resolve_in_the_callers_team_order():
    """The address carries no owner, so two teams can each run it. A member of
    both reaches the run of the FIRST team in their STORED team order that runs
    it (teams joined since follow in membership order); teams running nothing
    are skipped, a team root (``@<team>/``, ``=team/<tid>/``) names one team
    for one call, and there is no ambiguity error: the order is total.
    """
    ts = _server()
    run_1 = _control(ts, run_kind='deploy', owner_kind='team', team_id='team-1')
    run_2 = _control(ts, run_kind='deploy', owner_kind='team', team_id='team-2')
    perms = ['task.control', 'task.data', 'task.monitor']

    def member(dev_team: str, team_order: 'list[str] | None' = None) -> AccountInfo:
        return AccountInfo(
            auth='rr_key',
            userId='user-a',
            devTeam=dev_team,
            teamOrder=team_order if team_order is not None else [dev_team],
            organization={
                'id': 'org-1',
                'name': 'Acme',
                'permissions': [],
                'teams': [
                    {'id': 'team-1', 'name': 'One', 'permissions': perms},
                    {'id': 'team-2', 'name': 'Two', 'permissions': perms},
                    {'id': 'team-3', 'name': 'Three', 'permissions': perms},
                ],
                'developerId': 'acme',
            },
        )

    assert await _attach(ts, run_1.address, member('team-1'), 'task.monitor') is run_1
    assert await _attach(ts, run_2.address, member('team-2'), 'task.monitor') is run_2
    # team-3 first holds nothing and is skipped: team-1 comes next in membership order
    assert await _attach(ts, run_1.address, member('team-3'), 'task.monitor') is run_1
    assert await _attach(ts, f'=team/team-2/{run_1.address}', member('team-1'), 'task.monitor') is run_2
    assert await _attach(ts, f'@two/{run_1.address}', member('team-1'), 'task.monitor') is run_2
    # devTeam and the stored order disagree: the STORED order decides (team-2 first)
    assert await _attach(ts, run_1.address, member('team-1', ['team-2', 'team-1']), 'task.monitor') is run_2
    with pytest.raises(PermissionError):
        await _attach(ts, f'=team/team-9/{run_1.address}', member('team-1'), 'task.monitor')
    # A team root walks only its team: team-3 runs nothing, and nothing falls through
    with pytest.raises(TaskError) as err:
        await _attach(ts, f'@Three/{run_1.address}', member('team-1'), 'task.monitor')
    assert err.value.code == TaskError.NOT_REGISTERED and err.value.rungsTried == ['@Three']


async def test_s4_a_store_pointers_deploy_rail_run_never_answers_the_team_rung():
    """A store schedule or run-now is org-owned with no caller (plan 8.3) and sits on the public rung: a
    member of the publishing team calling the address is never served through it on @team, nor on @org
    (only the org's admins watch an unattended org run), nor on @public (which answers only the caller's
    own control).
    """
    ts = _server()
    store = _control(ts, run_kind='deploy', owner_kind='org', user_id='', caller_id='', team_id='', rung='public')
    member = _account(user_id='user-a', team_id='team-1')
    with pytest.raises(TaskError) as err:
        await _attach(ts, store.address, member, 'task.monitor')
    assert err.value.rungsTried == ['@spec', '@me', '@team', '@org', '@public']
    # The team's own deploy of the address still answers on @team
    own = _control(ts, run_kind='deploy', owner_kind='team', team_id='team-1')
    assert await _attach(ts, own.address, member, 'task.monitor') is own


async def test_a_root_holds_the_walk_to_one_rung():
    """A subscription keyed to the caller's dev run never reads their personal deploy of the address, nor the
    reverse: a root holds the walk to the continuum it names (a live @spec would otherwise answer first),
    and a rooted walk never falls through.
    """
    ts = _server()
    dev = _control(ts, run_kind='dev')
    me = _control(ts, run_kind='deploy', owner_kind='user')
    caller = _account(developer_id='acme')
    assert await _attach(ts, dev.address, caller, 'task.monitor') is dev
    assert await _attach(ts, f'@spec/{dev.address}', caller, 'task.monitor') is dev
    assert await _attach(ts, f'@me/{dev.address}', caller, 'task.monitor') is me
    assert await _attach(ts, f'@ME/{dev.address}', caller, 'task.monitor') is me
    with pytest.raises(TaskError) as err:
        await _attach(ts, f'=team/team-1/{dev.address}', caller, 'task.monitor')
    assert err.value.code == TaskError.NOT_REGISTERED and err.value.rungsTried == ['=team/team-1']
    with pytest.raises(TaskError) as err:
        await _attach(ts, f'@public/{dev.address}', caller, 'task.monitor')
    assert err.value.rungsTried == ['@public']


# =============================================================================
# S4 — live controls answer first; a stopped @spec control ends with its run
# =============================================================================


def _finish(control: TaskControl) -> TaskControl:
    """Mark ``control`` as a stopped run still waiting for the cleanup pass."""
    control.task.is_task_complete.return_value = True
    control.task.is_live = False
    control.task.accepting_holds = False
    return control


@pytest.mark.asyncio
async def test_s4_a_stopped_dev_control_does_not_shadow_a_live_team_control():
    """A dead @spec falls through (plan 3.2): terminate, status and monitor
    reach the live team run at the same address, never the stopped dev run.
    """
    ts = _server()
    dev_run = _finish(_control(ts, source='webhook_1'))
    team_run = _control(ts, run_kind='deploy', owner_kind='team', source='webhook_1')
    account = _account()

    for permission in ('task.control', 'task.data', 'task.monitor'):
        assert await _attach(ts, team_run.address, account, permission) is team_run

    # Terminate lands on the team run; the stopped dev run is left alone.
    await ts.stop_task((await _attach(ts, team_run.address, account, 'task.control')).key)
    team_run.task.stop_task.assert_awaited_once()
    dev_run.task.stop_task.assert_not_awaited()


async def test_s4_a_dead_source_never_makes_a_two_segment_address_ambiguous():
    """One finished and one live source: the two-segment address is the live one."""
    ts = _server()
    _finish(_control(ts, source='parsePDF'))
    webhook = _control(ts, source='webhook_1')

    assert await _attach(ts, 'acme.docBrain', _account(), 'task.data') is webhook


async def test_s4_a_finished_run_stays_readable_when_nothing_live_answers():
    """With no live control on any rung, the finished run answers its address."""
    ts = _server()
    finished = _finish(_control(ts, run_kind='deploy', owner_kind='team'))

    assert await _attach(ts, finished.address, _account(), 'task.monitor') is finished


@pytest.mark.asyncio
async def test_s4_terminating_a_dev_control_removes_it_after_teardown():
    """Stop on @spec removes the control immediately (plan 7.1), once the
    run's teardown has delivered its final events; a deploy run stays for the
    cleanup pass.
    """
    ts = _server()
    dev_run = _control(ts)
    team_run = _control(ts, run_kind='deploy', owner_kind='team', project_id='nightly')

    await ts.stop_task(dev_run.key)
    dev_run.task.stop_task.assert_any_await('user')
    dev_run.task.wait_terminated.assert_awaited_once()
    assert dev_run.key not in ts._task_control

    await ts.stop_task(team_run.key)
    team_run.task.wait_terminated.assert_not_awaited()
    assert team_run.key in ts._task_control


@pytest.mark.asyncio
async def test_s4_terminating_a_dev_control_leaves_a_new_run_of_the_same_address():
    """A run started at the same address while the old one tore down is kept: only the old control goes."""
    ts = _server()
    old_run = _control(ts)
    started = []

    async def restarted() -> None:
        started.append(_control(ts))

    old_run.task.wait_terminated = AsyncMock(side_effect=restarted)
    await ts.stop_task(old_run.key)

    assert old_run.key not in ts._task_control
    assert list(ts._task_control.values()) == started


@pytest.mark.asyncio
async def test_s4_a_dev_teardown_past_the_timeout_leaves_the_control_for_cleanup():
    """A teardown that never finishes does not hold the caller: stop_task
    returns once the bounded wait expires and the control stays registered
    for the cleanup pass rather than being removed mid-teardown. The stop
    says it did not finish, and the control stays marked stopping.
    """
    ts = _server()
    stalled_run = _control(ts)

    async def never_terminates() -> None:
        await asyncio.Event().wait()

    stalled_run.task.wait_terminated = AsyncMock(side_effect=never_terminates)
    with patch('ai.modules.task.task_server.CONST_TEARDOWN_WAIT_TIMEOUT', 0.01):
        finished = await asyncio.wait_for(ts.stop_task(stalled_run.key), timeout=5)

    stalled_run.task.stop_task.assert_any_await('user')
    assert ts._task_control.get(stalled_run.key) is stalled_run
    assert finished is False and stalled_run.stopping == 1


# =============================================================================
# S6 — address grammar: dot-free segments, validated at execute AND publish
# =============================================================================


@pytest.mark.parametrize('bad', ['a.b', 'with space', 'slash/id', '', 'tilde~id', 'unié'])
def test_s6_component_ids_are_dot_free_segments(bad):
    """A component id outside [A-Za-z0-9_-]+ is an invalid-argument error."""
    with pytest.raises(TaskError) as err:
        validate_component_ids(_pipeline('ok_1', bad))
    assert err.value.code == TaskError.INVALID_ARGUMENT


@pytest.mark.asyncio
async def test_s6_execute_rejects_a_dotted_component_id():
    """start_task refuses the pipeline before any task is created."""
    ts = _server()
    with pytest.raises(TaskError) as err:
        await ts.start_task(
            _launch_request(_pipeline('parsePDF', 'llm.gpt')),
            conn=MagicMock(),
            client_id='user-a',
            user_id='user-a',
            team_id='team-1',
            org_id='org-1',
            developer_id='acme',
        )
    assert err.value.code == TaskError.INVALID_ARGUMENT
    assert ts._task_control == {}


@pytest.mark.asyncio
async def test_s6_execute_rejects_a_dotted_project_id():
    """The .pipe carries the SHORT id; a dotted project id never becomes an address."""
    ts = _server()
    with pytest.raises(TaskError) as err:
        await ts.start_task(
            _launch_request(_pipeline('parsePDF', project_id='acme.docBrain')),
            conn=MagicMock(),
            client_id='user-a',
            user_id='user-a',
            team_id='team-1',
            org_id='org-1',
            developer_id='acme',
        )
    assert err.value.code == TaskError.INVALID_ARGUMENT


@pytest.mark.asyncio
async def test_s6_publish_rejects_a_dotted_component_id():
    """The registry refuses a pipe artifact whose ids break the grammar."""
    from ai.account.deployment_backend import FileDeploymentBackend

    backend = FileDeploymentBackend(MagicMock())
    with pytest.raises(TaskError):
        await backend.publish('org-1', 'acme.docBrain', _pipeline('parsePDF', 'llm.gpt'), {'userId': 'user-a'})
    with pytest.raises(TaskError):
        await backend.publish('org-1', 'acme.docBrain', _pipeline('parsePDF', project_id='acme.docBrain'), {})


async def test_s6_two_sources_are_two_controls():
    """acme.docBrain.parsePDF and acme.docBrain.webhook_1 are distinct controls."""
    ts = _server()
    parse_pdf = _control(ts, source='parsePDF')
    webhook = _control(ts, source='webhook_1')
    account = _account()

    assert await _attach(ts, 'acme.docBrain.parsePDF', account, 'task.data') is parse_pdf
    assert await _attach(ts, 'acme.docBrain.webhook_1', account, 'task.data') is webhook
    # Two live sources and no source given: the caller must name one.
    with pytest.raises(TaskError) as err:
        await _attach(ts, 'acme.docBrain', account, 'task.data')
    assert err.value.code == TaskError.SOURCE_REQUIRED
    assert sorted(err.value.sources) == ['parsePDF', 'webhook_1']


@pytest.mark.asyncio
async def test_s6_terminating_one_source_leaves_the_others_monitors():
    """Monitor-key removal is address-equality: the sibling source keeps its subscriptions."""
    ts = _server()
    parse_pdf = _control(ts, source='parsePDF')
    webhook = _control(ts, source='webhook_1')
    conn = SimpleNamespace(
        _monitors={
            owner_key('dev', 'user-a', 'docBrain', 'parsePDF'): 1,
            owner_key('dev', 'user-a', 'docBrain', 'parsePDF') + '.3': 1,
            owner_key('dev', 'user-a', 'docBrain', 'webhook_1'): 1,
            owner_key('dev', 'user-a', 'docBrain', 'webhook_1') + '.7': 1,
        }
    )
    ts._connections = {1: conn}

    await ts.remove_task(parse_pdf.key)

    assert set(conn._monitors) == {
        owner_key('dev', 'user-a', 'docBrain', 'webhook_1'),
        owner_key('dev', 'user-a', 'docBrain', 'webhook_1') + '.7',
    }
    assert webhook.key in ts._task_control


def test_s6_address_parses_on_exact_segments():
    """Only 2 or 3 dot-free segments parse; anything else is an invalid argument."""
    assert parse_address('acme.docBrain') == ('acme', 'docBrain', None)
    assert parse_address('acme.docBrain.parsePDF') == ('acme', 'docBrain', 'parsePDF')
    for bad in ('acme', 'acme.docBrain.a.b', 'acme..x', '.acme.x', 'acme.doc Brain', 'tk_abc'):
        with pytest.raises(TaskError) as err:
            parse_address(bad)
        assert err.value.code == TaskError.INVALID_ARGUMENT


@pytest.mark.parametrize('bad', ['acme.docBrain.parsePDF\n', 'acme\n.docBrain', 'acme.docBrain\n'])
def test_s6_a_trailing_newline_is_not_a_segment(bad):
    """Segments match in full: a `$` anchor would let a trailing newline
    through to registry keys and run-log paths.
    """
    with pytest.raises(TaskError) as err:
        parse_address(bad)
    assert err.value.code == TaskError.INVALID_ARGUMENT
    with pytest.raises(TaskError):
        build_address('acme', 'docBrain', 'parsePDF\n')


@pytest.mark.parametrize('bad', ['a/b', 'a b', 'id~1', ' lead', 'tab\tid', ''])
def test_s6_identity_boundary_rejects_path_and_scope_characters(bad):
    """userId/teamId ingestion rejects '/', whitespace and '~'."""
    with pytest.raises(TaskError):
        validate_identity(bad, 'userId')


@pytest.mark.asyncio
async def test_s6_start_task_returns_the_control_id_in_the_token_slot_and_the_address_beside_it():
    """use() hands back the control id where the token used to be, the address beside it (plan section 1)."""
    ts = _server()
    with patch('ai.modules.task.task_server.TaskEngine') as task_cls:
        task = task_cls.return_value
        task.start_task = AsyncMock()
        task.wait_for_running = AsyncMock()
        task.is_live = True
        task.left_running = False
        task.release.return_value = 0
        result = await ts.start_task(
            _launch_request(_pipeline('parsePDF')),
            conn=MagicMock(),
            client_id='user-a',
            user_id='user-a',
            team_id='team-1',
            org_id='org-1',
            developer_id='acme',
        )
    assert result['address'] == 'acme.docBrain.parsePDF'
    assert 'publicToken' not in result
    assert result['id'] == 'acme.docBrain.parsePDF'
    assert list(ts._task_control) == [result['token']]
    assert ts._task_control[result['token']].index_key == 'spec.user-a.acme.docBrain.parsePDF'


async def _start(ts: TaskServer, request: dict, *, user_id='user-a', developer_id='acme') -> dict:
    """Run start_task with a stubbed TaskEngine, as the authenticated dev user."""
    with patch('ai.modules.task.task_server.TaskEngine') as task_cls:
        task = task_cls.return_value
        task.start_task = AsyncMock()
        task.wait_for_running = AsyncMock()
        task.is_task_complete.return_value = False
        task.is_live = True
        task.left_running = False
        task.release.return_value = 0
        task.dormant_reason = None

        def construct(*args, **kwargs):
            # The stub carries the key it was built under: reuse compares it
            task.engine_key = kwargs.get('engine_key', '')
            return task

        task_cls.side_effect = construct
        return await ts.start_task(
            request,
            conn=MagicMock(),
            client_id=user_id,
            user_id=user_id,
            team_id='team-1',
            org_id='org-1',
            developer_id=developer_id,
        )


@pytest.mark.asyncio
async def test_s6_token_overrides_the_pipeline_id_of_the_address():
    """use(spec, token=X) runs at developerId.X.source and returns that address."""
    ts = _server()
    pipeline = _pipeline('parsePDF')

    result = await _start(ts, _launch_request(pipeline, token='runA'))

    # Step 1: the token replaced the spec's project_id in the address
    assert result['address'] == 'acme.runA.parsePDF'
    assert result['id'] == 'acme.runA.parsePDF'
    assert result['projectId'] == 'runA'
    control = ts._task_control[result['token']]
    assert [c.index_key for c in ts._task_control.values()] == ['spec.user-a.acme.runA.parsePDF']

    # Step 2: the control records the overridden spec; the caller's object is untouched
    assert control.pipeline['project_id'] == 'runA'
    assert pipeline['project_id'] == 'docBrain'


@pytest.mark.asyncio
@pytest.mark.parametrize('bad', ['run.A', 'run/A', 'run A', '', 'run\n'])
async def test_s6_token_override_obeys_the_segment_grammar(bad):
    """A token that is not one address segment is the project_id grammar error, naming token."""
    ts = _server()
    with pytest.raises(TaskError) as err:
        await _start(ts, _launch_request(_pipeline('parsePDF'), token=bad))
    assert err.value.code == TaskError.INVALID_ARGUMENT
    assert err.value.field == 'token'
    assert 'is not a valid address segment' in str(err.value)
    assert ts._task_control == {}


@pytest.mark.asyncio
async def test_s6_different_tokens_on_one_spec_are_two_controls():
    """Two use() calls with different tokens on the same spec start two private runs."""
    ts = _server()
    first = await _start(ts, _launch_request(_pipeline('parsePDF'), token='runA'))
    second = await _start(ts, _launch_request(_pipeline('parsePDF'), token='runB'))

    assert first['address'] == 'acme.runA.parsePDF'
    assert second['address'] == 'acme.runB.parsePDF'
    assert first['token'] != second['token']
    assert sorted(c.index_key for c in ts._task_control.values()) == [
        'spec.user-a.acme.runA.parsePDF',
        'spec.user-a.acme.runB.parsePDF',
    ]


@pytest.mark.asyncio
async def test_s6_a_second_call_with_the_same_token_answers_with_the_live_control():
    """The same identity (owner, project_id, configuration) answers with the live control and its id."""
    ts = _server()
    first = await _start(ts, _launch_request(_pipeline('parsePDF'), token='runA'))
    live = ts._task_control[first['token']]

    again = await _start(ts, _launch_request(_pipeline('parsePDF'), token='runA'))

    assert again['token'] == first['token'] and again['address'] == 'acme.runA.parsePDF'
    assert again['reused'] is True
    assert ts._task_control == {first['token']: live}


@pytest.mark.asyncio
async def test_s6_token_override_stays_inside_the_callers_namespace():
    """The override names a pipeline id only: developer id and owner still come from the account."""
    ts = _server()
    result = await _start(
        ts, _launch_request(_pipeline('parsePDF'), token='runA'), user_id='user-b', developer_id='globex'
    )

    assert result['address'] == 'globex.runA.parsePDF'
    assert [c.index_key for c in ts._task_control.values()] == ['spec.user-b.globex.runA.parsePDF']


# =============================================================================
# S10 — the HTTP door: header credentials only, scoped keys, no reserved params
# =============================================================================


@pytest.mark.asyncio
async def test_s10_query_string_credential_is_refused():
    """?auth= is retired on every HTTP door: a credential only in the query is 'none'."""
    from ai.web.server import WebServer

    web = WebServer.__new__(WebServer)
    web._authenticators = []
    web.account = SimpleNamespace(authenticate=AsyncMock(return_value=_account()))
    request = MagicMock()
    request.headers = {}
    request.query_params = {'auth': 'rr_real_key'}
    request.url.path = '/task/data/acme.docBrain.parsePDF'

    result = await web.authenticate_request(request, return_tuple=True)

    assert result == (401, 'No authorization provided')
    web.account.authenticate.assert_not_awaited()


def test_s10_scoped_key_is_bound_to_its_addresses():
    """endpoints=['acme.docBrain.chat'] allows exactly that address; '*' allows any source."""
    check_endpoint_scope(['acme.docBrain.chat'], 'acme.docBrain.chat')
    check_endpoint_scope(['acme.docBrain.*'], 'acme.docBrain.parsePDF')
    check_endpoint_scope(None, 'anyone.anything.anywhere')
    for address in ('acme.docBrain.parsePDF', 'acme.other.chat', 'globex.docBrain.chat'):
        with pytest.raises(PermissionError):
            check_endpoint_scope(['acme.docBrain.chat'], address)
    with pytest.raises(PermissionError):
        check_endpoint_scope([], 'acme.docBrain.chat')


async def test_s10_scoped_key_skips_the_dev_rung_and_is_refused_elsewhere():
    """A production webhook key never lands on the owner's Play'd run, and
    cannot reach any address outside its scope.
    """
    ts = _server()
    dev_run = _control(ts, source='chat')
    me_run = _control(ts, run_kind='deploy', owner_kind='user', source='chat', project_id='docBrain')
    scoped = _account(endpoints=['acme.docBrain.chat'])

    assert await _attach(ts, 'acme.docBrain.chat', scoped, 'task.data') is me_run
    assert await _attach(ts, 'acme.docBrain.chat', _account(), 'task.data') is dev_run
    _control(ts, run_kind='deploy', owner_kind='user', source='parsePDF')
    with pytest.raises(PermissionError):
        await _attach(ts, 'acme.docBrain.parsePDF', scoped, 'task.data')


def test_s10_scoped_key_lists_only_the_runs_inside_its_scope():
    """The dashboard/list snapshot walks every run: a scoped key sees only its addresses."""
    ts = _server()
    inside = _control(ts, run_kind='deploy', owner_kind='user', source='chat')
    _control(ts, run_kind='deploy', owner_kind='user', source='parsePDF')
    _control(ts, run_kind='deploy', owner_kind='user', project_id='other', source='chat')

    scoped = SimpleNamespace(_server=ts, _account_info=_account(endpoints=['acme.docBrain.chat']))
    assert MiscCommands._scoped_state(scoped)[0] == [inside]

    unscoped = SimpleNamespace(_server=ts, _account_info=_account())
    assert len(MiscCommands._scoped_state(unscoped)[0]) == 3


@pytest.mark.asyncio
async def test_s10_scoped_key_receives_no_events_from_runs_outside_its_scope():
    """A '*' monitor on a scoped key is still bound to its addresses at delivery."""
    ts = _server()
    inside = _control(ts, run_kind='deploy', owner_kind='user', source='chat')
    outside = _control(ts, run_kind='deploy', owner_kind='user', source='parsePDF')
    conn = SimpleNamespace(
        _server=ts,
        _account_info=_account(endpoints=['acme.docBrain.chat']),
        _monitors={'*': EVENT_TYPE.TASK},
        _task_order=asyncio.Lock(),
        verify_permission=MagicMock(),
        send_event=AsyncMock(),
    )
    # The real admission behind send_task_event, bound to the stand-in
    conn._deliver_task_event = MethodType(MonitorCommands._deliver_task_event, conn)
    conn._credential_admits = MethodType(MonitorCommands._credential_admits, conn)
    event = {'event': 'apaevt_task', 'body': {}}

    await MonitorCommands.send_task_event(conn, EVENT_TYPE.TASK, outside.key, event)
    conn.send_event.assert_not_awaited()

    await MonitorCommands.send_task_event(conn, EVENT_TYPE.TASK, inside.key, event)
    conn.send_event.assert_awaited_once()


@pytest.mark.asyncio
async def test_s10_scoped_key_never_reaches_spec_run_by_control_id_or_listings():
    """An endpoints-scoped key cannot reach an @spec run even via control id, listings, or events."""
    ts = _server()
    spec_run = _control(ts, run_kind='dev', owner_kind='user', source='chat')
    me_run = _control(ts, run_kind='deploy', owner_kind='user', source='chat')
    scoped_info = _account(endpoints=['acme.docBrain.chat'])
    unscoped_info = _account()

    assert not control_in_endpoint_scope(scoped_info.endpoints, spec_run)
    assert control_in_endpoint_scope(scoped_info.endpoints, me_run)
    assert control_in_endpoint_scope(None, spec_run)

    with pytest.raises(PermissionError, match='not your control, or it no longer exists'):
        ts.control_by_id(spec_run.control_id, scoped_info)
    assert ts.control_by_id(me_run.control_id, scoped_info) is me_run
    assert ts.control_by_id(spec_run.control_id, unscoped_info) is spec_run

    scoped = SimpleNamespace(_server=ts, _account_info=scoped_info)
    assert MiscCommands._scoped_state(scoped)[0] == [me_run]

    conn = SimpleNamespace(
        _server=ts,
        _account_info=scoped_info,
        _monitors={'*': EVENT_TYPE.TASK},
        _task_order=asyncio.Lock(),
        verify_permission=MagicMock(),
        send_event=AsyncMock(),
    )
    conn._deliver_task_event = MethodType(MonitorCommands._deliver_task_event, conn)
    conn._credential_admits = MethodType(MonitorCommands._credential_admits, conn)
    conn._may_monitor = MethodType(MonitorCommands._may_monitor, conn)
    spec_run.status_view = lambda: {'state': 3}
    me_run.status_view = lambda: {'state': 3}

    await MonitorCommands.send_task_event(conn, EVENT_TYPE.TASK, spec_run.key, {'event': 'apaevt_task', 'body': {}})
    conn.send_event.assert_not_awaited()
    await MonitorCommands.send_task_event(conn, EVENT_TYPE.TASK, me_run.key, {'event': 'apaevt_task', 'body': {}})
    conn.send_event.assert_awaited_once()

    conn.send_event.reset_mock()
    await MonitorCommands._send_running_snapshot(conn)
    snapshot_ids = [t['controlId'] for t in conn.send_event.await_args.kwargs['body']['tasks']]
    assert snapshot_ids == [me_run.control_id]


def test_s10_scoped_key_permissions_cap_owner_access_on_me_run():
    """An endpoints-scoped key cannot exceed its own team grants on the owner's user-owned @me run."""
    ts = _server()
    me_run = _control(ts, run_kind='deploy', owner_kind='user', source='chat')

    def _scoped(perms):
        info = _account(endpoints=['acme.docBrain.chat'])
        info.organization['teams'][0]['permissions'] = list(perms)
        return info

    data_only = _scoped(['task.data'])
    assert ts.control_by_id(me_run.control_id, data_only, 'task.data') is me_run
    with pytest.raises(PermissionError, match='not your control, or it no longer exists'):
        ts.control_by_id(me_run.control_id, data_only, 'task.control')

    monitor_only = _scoped(['task.monitor'])
    with pytest.raises(PermissionError, match='not your control, or it no longer exists'):
        ts.control_by_id(me_run.control_id, monitor_only, 'task.data')
    with pytest.raises(PermissionError, match='not your control, or it no longer exists'):
        ts.control_by_id(me_run.control_id, monitor_only, 'task.control')

    empty_perms = _scoped([])
    with pytest.raises(PermissionError, match='not your control, or it no longer exists'):
        ts.control_by_id(me_run.control_id, empty_perms, 'task.data')

    empty_teams = _account(endpoints=['acme.docBrain.chat'])
    empty_teams.organization['teams'] = []
    with pytest.raises(PermissionError, match='not your control, or it no longer exists'):
        ts.control_by_id(me_run.control_id, empty_teams, 'task.data')
    with pytest.raises(PermissionError, match='not your control, or it no longer exists'):
        ts.control_by_id(me_run.control_id, empty_teams, 'task.control')

    org_admin_no_teams = _account(endpoints=['acme.docBrain.chat'])
    org_admin_no_teams.organization['permissions'] = ['org.admin']
    org_admin_no_teams.organization['teams'] = []
    with pytest.raises(PermissionError, match='not your control, or it no longer exists'):
        ts.control_by_id(me_run.control_id, org_admin_no_teams, 'task.data')
    with pytest.raises(PermissionError, match='not your control, or it no longer exists'):
        ts.control_by_id(me_run.control_id, org_admin_no_teams, 'task.control')

    org_admin_with_teams = _scoped(['task.data'])
    org_admin_with_teams.organization['permissions'] = ['org.admin']
    assert ts.control_by_id(me_run.control_id, org_admin_with_teams, 'task.data') is me_run
    assert ts.control_by_id(me_run.control_id, org_admin_with_teams, 'task.control') is me_run

    multi_team = _account(endpoints=['acme.docBrain.chat'])
    multi_team.organization['teams'] = [
        {'id': 'team-1', 'name': 'Dev', 'permissions': ['task.data']},
        {'id': 'team-2', 'name': 'Ops', 'permissions': ['task.monitor']},
    ]
    assert ts.control_by_id(me_run.control_id, multi_team, 'task.data') is me_run
    assert ts.control_by_id(me_run.control_id, multi_team, 'task.monitor') is me_run
    with pytest.raises(PermissionError, match='not your control, or it no longer exists'):
        ts.control_by_id(me_run.control_id, multi_team, 'task.control')

    # A control-capable scoped key and the unscoped owner still hold task.control.
    assert ts.control_by_id(me_run.control_id, _scoped(['task.control']), 'task.control') is me_run
    assert ts.control_by_id(me_run.control_id, _account(), 'task.control') is me_run


@pytest.mark.asyncio
@pytest.mark.parametrize('reserved', ['teamId', 'runKind', 'auth', 'token'])
async def test_s10_reserved_query_names_never_reach_the_door(reserved):
    """teamId/runKind/auth/token are not parameters: the door refuses the request."""
    from ai.modules.task_http.task_data import task_Data

    request = MagicMock()
    request.path_params = {'address': 'acme.docBrain.parsePDF'}
    # The door reads repeated keys through starlette's QueryParams, as a live request carries
    request.query_params = QueryParams({reserved: 'x', 'question': 'hi'})
    request.state.account = _account()
    request.app.state.server.get_port = MagicMock(return_value=9999)
    request.headers = {'Content-Type': 'application/octet-stream'}

    with patch('ai.modules.task_http.task_data.RocketRideClient') as client_cls:
        result = await task_Data(request, authorization='Bearer rr_x')

    client_cls.assert_not_called()
    body = result.body.decode()
    assert reserved in body
    assert 'Error' in body


@pytest.mark.asyncio
async def test_s10_bare_door_needs_a_single_endpoint_key():
    """/webhook with no address works only for a key scoped to exactly one address."""
    from ai.modules.task_http.task_data import task_Data

    def _request(account):
        request = MagicMock()
        request.path_params = {}
        request.query_params = QueryParams('')
        request.state.account = account
        request.app.state.server.get_port = MagicMock(return_value=9999)
        request.headers = {'Content-Type': 'application/octet-stream'}
        return request

    with patch('ai.modules.task_http.task_data.RocketRideClient') as client_cls:
        client = client_cls.return_value
        client.connect = AsyncMock()
        client.disconnect = AsyncMock()
        client.debug_message = MagicMock()
        with patch('ai.modules.task_http.task_data.RequestProcessing') as proc_cls:
            proc_cls.return_value.process = AsyncMock(return_value='ok')
            await task_Data(_request(_account(endpoints=['acme.docBrain.chat'])), authorization='Bearer rr_x')
            assert proc_cls.call_args.args[1] == 'acme.docBrain.chat'

    with patch('ai.modules.task_http.task_data.RocketRideClient') as client_cls:
        result = await task_Data(_request(_account()), authorization='Bearer rr_x')
        client_cls.assert_not_called()
        assert 'address' in result.body.decode()

    with patch('ai.modules.task_http.task_data.RocketRideClient') as client_cls:
        result = await task_Data(_request(_account(endpoints=['acme.docBrain.*'])), authorization='Bearer rr_x')
        client_cls.assert_not_called()
        assert 'address' in result.body.decode()


# =============================================================================
# S13 — identity: the launch path names the authenticated user
# =============================================================================


@pytest.mark.asyncio
async def test_s13_dev_launch_asserts_client_id_is_the_user():
    """The identity block is filled from client_id; a dev launch must pass the authenticated user."""
    ts = _server()
    with pytest.raises(TaskError) as err:
        await ts.start_task(
            _launch_request(_pipeline('parsePDF')),
            conn=MagicMock(),
            client_id='user-z',
            user_id='user-a',
            team_id='team-1',
            org_id='org-1',
            developer_id='acme',
        )
    assert err.value.code == TaskError.INVALID_ARGUMENT


@pytest.mark.asyncio
async def test_s13_dev_launch_requires_a_developer_id():
    """The address exists from the first run: no developer id, no run.

    The refusal is the same one the app doors give (develop #3077): it names
    the ways an org admin actually registers, never a raw DAP verb.
    """
    ts = _server()
    with pytest.raises(TaskError) as err:
        await ts.start_task(
            _launch_request(_pipeline('parsePDF')),
            conn=MagicMock(),
            client_id='user-a',
            user_id='user-a',
            team_id='team-1',
            org_id='org-1',
            developer_id='',
        )
    assert err.value.code == TaskError.INVALID_ARGUMENT
    assert err.value.field == 'developerId'
    # What the account LACKS, on the wire: a client tells this refusal apart
    # by it, never by the field (a malformed developer segment names it too)
    assert err.value.wire_fields() == {'field': 'developerId', 'requires': 'developerId'}
    message = str(err.value)
    assert message.startswith('Running a pipeline requires a registered developer id')
    assert 'Rocket Builder or the VS Code extension' in message
    assert 'rocketride app developer register <id>' in message
    assert 'register_developer(id)' in message
    assert 'rrext_' not in message


# =============================================================================
# AccountInfo — the endpoints scope rides the session
# =============================================================================


def test_endpoints_scope_is_part_of_account_info_and_never_echoed_as_auth():
    """A scoped key hydrates its endpoints onto the session; the connect result carries them."""
    info = _account(endpoints=['acme.docBrain.chat'])
    assert info.endpoints == ['acme.docBrain.chat']
    assert info.to_connect_result()['endpoints'] == ['acme.docBrain.chat']
    assert _account().endpoints is None


def test_s7_pipe_registry_name_is_two_segments():
    """A pipe is registered as developerId.pipeId: one dot, two valid segments."""
    from ai.modules.task.address import validate_pipe_name

    name = validate_pipe_name('acme.docBrain')
    assert (name.developer_id, name.pipe_id, name.source) == ('acme', 'docBrain', None)
    for bad in ('docBrain', 'acme.docBrain.parsePDF', 'acme.doc brain', '', None, 7):
        with pytest.raises(TaskError) as err:
            validate_pipe_name(bad)
        assert err.value.code == TaskError.INVALID_ARGUMENT


@pytest.mark.asyncio
async def test_s7_publish_refuses_a_file_id_that_is_not_the_names_pipe_segment():
    """The .pipe keeps the short id, and it must be the registry name's pipe segment."""
    from ai.account.deployment_backend import FileDeploymentBackend

    backend = FileDeploymentBackend(MagicMock())
    with pytest.raises(ValueError, match='does not match the registry name'):
        await backend.publish('org-1', 'acme.docBrain', _pipeline('parsePDF', project_id='other'), {})
    with pytest.raises(TaskError):
        await backend.publish('org-1', 'docBrain', _pipeline('parsePDF'), {})
