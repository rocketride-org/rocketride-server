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
# =============================================================================
"""The id of a run, asked with a deployment row's ``teamId`` passed back unchanged (``rrext_get_token``).

Every row ``deploy.list`` returns names its place: ``=team/<tid>``,
``=user/<uid>``, ``=org/<oid>`` or ``@public``. The lookup reads that one
place, and reaches no run that watching the same rooted address does not
reach. The user, the team and the organization have three different ids here:
on a local install all three are ``local``, which hides a mix-up of them.
"""

from __future__ import annotations

import asyncio
import itertools
from pathlib import Path
from types import MethodType
from unittest.mock import AsyncMock, MagicMock

import pytest

from ai.account.models import AccountInfo
from ai.modules.task.commands.cmd_monitor import MonitorCommands
from ai.modules.task.commands.cmd_task import TaskCommands
from ai.modules.task.task_conn import TaskConn
from ai.modules.task.types import TaskError

from rocketride import EVENT_TYPE

from .test_security_matrix_identity import _control, _server

USER, TEAM, ORG = 'user-7', 'team-4', 'org-9'
ADDRESS = 'acme.docBrain.parsePDF'
EVERYTHING = ('task.control', 'task.data', 'task.monitor')

# ==== Who asks ================================================================


def _reader(
    user_id=USER, *, org_id=ORG, org_perms=(), team_perms=EVERYTHING, teams=True, endpoints=None, sys_perms=()
) -> AccountInfo:
    """A signed-in person of ``org_id``, a member of the team unless ``teams`` is False."""
    return AccountInfo(
        auth='rr_key',
        userId=user_id,
        devTeam=TEAM,
        organization={
            'id': org_id,
            'name': 'Acme',
            'permissions': list(org_perms),
            'developerId': 'acme',
            'teams': [{'id': TEAM, 'name': 'Development', 'permissions': list(team_perms)}] if teams else [],
        },
        endpoints=endpoints,
        sysPermissions=list(sys_perms),
    )


READERS = {
    'the caller of the runs': _reader(),
    'an admin': _reader('user-admin', org_perms=['org.admin']),
    'an admin whose own runs they are': _reader(org_perms=['org.admin']),
    'a member who may watch the team': _reader('user-member'),
    'a member without the right to watch': _reader('user-member', team_perms=['task.data']),
    'an admin who is in no team': _reader('user-admin', org_perms=['org.admin'], teams=False),
    'the caller of the runs, in no team now': _reader(teams=False),
    'a key of the caller without a task right': _reader(team_perms=['pipeline.publish']),
    'a key of the caller with task.data only': _reader(team_perms=['task.data']),
    'another organization, its admin': _reader('user-z', org_id='org-2', org_perms=['org.admin']),
    'another organization, a platform operator': _reader('user-ops', org_id='org-2', sys_perms=['sys.admin']),
}

# ==== What runs ===============================================================

#: Every kind of run that can be live at the address: name -> how it is stamped. ``caller`` '' is a schedule's.
#: A pipeline the caller sends runs on ``me`` with no deployment, under the key their own run of their personal
#: publication takes (``sent_key``): one control per caller and pipe, so ``sent`` and ``me`` are never live together.
RUNS = {
    'sent': dict(run_kind='dev', owner_kind='user', user_id=USER, team_id=TEAM, rung='me'),
    'me': dict(run_kind='deploy', owner_kind='user', user_id=USER, team_id='', rung='me'),
    'team': dict(run_kind='deploy', owner_kind='team', user_id='', team_id=TEAM, rung='team'),
    'org, own': dict(run_kind='deploy', owner_kind='org', user_id=USER, team_id='', rung='org'),
    'org, scheduled': dict(run_kind='deploy', owner_kind='org', user_id='', team_id='', rung='org'),
    'public, own': dict(run_kind='deploy', owner_kind='user', user_id=USER, team_id='', rung='public'),
    'public, scheduled': dict(run_kind='deploy', owner_kind='org', user_id='', team_id='', rung='public'),
}


def _live(*names: str):
    """A server with those runs live, each stamped with the organization's own id."""
    server = _server()
    controls = {}
    for name in names:
        control = _control(server, **RUNS[name])
        # The helper stamps org-1; these runs are the organization under test's
        del server._task_control[control.key]
        control.orgId = ORG
        server._task_control[control.key] = control
        controls[name] = control
    return server, controls


def _conn(cls, server, account):
    """A connection signed in as ``account``, its permission checks the real ones."""
    conn = cls.__new__(cls)
    conn._account_info, conn._server, conn._session_epoch, conn._connection_id = account, server, 0, 1
    conn._authenticated = True
    conn._monitors, conn._task_order, conn._client_info = {}, asyncio.Lock(), {'name': 'test'}
    # MonitorCommands.__init__ is skipped: the monitors a project wildcard keeps live across runs start empty
    conn._continuum_monitors = set()
    conn.build_response = lambda request, body=None: {'body': body}
    conn.debug_message = MagicMock()
    conn.send_event = AsyncMock()
    conn.get_connection_id = lambda: 1
    for name in ('has_permission', 'verify_permission', 'verify_team_permission'):
        setattr(conn, name, MethodType(getattr(TaskConn, name), conn))
    return conn


async def _token(server, controls, account, team_id) -> str:
    """The name of the run whose id ``teamId`` brings back, or the class of the refusal."""
    conn = _conn(TaskCommands, server, account)
    arguments = {'projectId': 'docBrain', 'source': 'parsePDF', **({'teamId': team_id} if team_id is not None else {})}
    try:
        body = (await conn.on_rrext_get_token({'arguments': arguments}))['body']
    except Exception as e:
        return type(e).__name__
    return next(name for name, control in controls.items() if control.control_id == body['token'])


async def _watched(server, controls, account, target) -> str:
    """
    The name of the run watching ``target`` brings events of, the class of the refusal, or ``nothing arrives``.

    Being subscribed is not yet watching: the delivery asks again what the
    credential carries, so a subscription can stand and bring nothing. One
    event of the run is sent through the real delivery.
    """
    conn = _conn(MonitorCommands, server, account)
    conn.get_token_slot = lambda request: target
    # The run the subscription was made for is the one it is caught up with
    conn._send_updates = AsyncMock()
    try:
        await conn.on_rrext_monitor({'arguments': {'types': ['SUMMARY']}})
    except Exception as e:
        return type(e).__name__
    watched = conn._send_updates.await_args.args[0]
    try:
        await conn.send_task_event(EVENT_TYPE.SUMMARY, watched.key, {'event': 'apaevt_status_update', 'body': {}})
    except PermissionError:
        return 'nothing arrives'
    if not conn.send_event.await_count:
        return 'nothing arrives'
    return next(name for name, control in controls.items() if control is watched)


# ==== Tests ===================================================================

#: The caller's one control on @me: a pipeline they sent, or their run of their personal publication
ON_ME = ('sent', 'me')

#: Every run live, the caller's control on @me a pipeline they sent
ALL = tuple(name for name in RUNS if name != 'me')

#: Every run live, the caller's control on @me their run of their personal publication
ALL_ME = tuple(name for name in RUNS if name != 'sent')


def _sets_of_runs():
    """Every set of runs that can be live together: never two controls of the caller's on @me."""
    for size in range(len(RUNS) + 1):
        for live in itertools.combinations(RUNS, size):
            if not set(ON_ME) <= set(live):
                yield live


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'live, reader, team_id, finds',
    [
        # The organization's row: your own run there first, then, for who may watch it, the scheduled one
        (ALL, 'the caller of the runs', f'=org/{ORG}', 'org, own'),
        (ALL, 'an admin whose own runs they are', f'=org/{ORG}', 'org, own'),
        (ALL, 'an admin', f'=org/{ORG}', 'org, scheduled'),
        (('org, scheduled',), 'an admin', f'=org/{ORG}', 'org, scheduled'),
        (('org, scheduled',), 'the caller of the runs', f'=org/{ORG}', 'TaskError'),
        (ALL, 'a member who may watch the team', f'=org/{ORG}', 'TaskError'),
        (ALL, 'a member without the right to watch', f'=org/{ORG}', 'TaskError'),
        (ALL, 'another organization, its admin', f'=org/{ORG}', 'TaskPermissionDenied'),
        # A credential that carries no task right gets no event of any run, so no id either, its own run's included
        (ALL, 'a key of the caller without a task right', f'=org/{ORG}', 'PermissionError'),
        (ALL, 'a key of the caller without a task right', '@public', 'PermissionError'),
        (ALL, 'an admin who is in no team', f'=org/{ORG}', 'PermissionError'),
        (ALL, 'the caller of the runs, in no team now', '@public', 'PermissionError'),
        (ALL, 'a key of the caller with task.data only', f'=org/{ORG}', 'org, own'),
        (ALL, 'another organization, a platform operator', f'=org/{ORG}', 'TaskPermissionDenied'),
        # Another organization's place, or an id that is the user's or the team's, is never yours
        (ALL, 'an admin', '=org/org-2', 'TaskPermissionDenied'),
        (ALL, 'an admin', f'=org/{TEAM}', 'TaskPermissionDenied'),
        # The store's row: your own run there, and nothing else
        (ALL, 'the caller of the runs', '@public', 'public, own'),
        (ALL, 'an admin', '@public', 'TaskError'),
        (('public, scheduled',), 'an admin', '@public', 'TaskError'),
        (ALL, 'another organization, its admin', '@public', 'TaskError'),
        # A run on another place never answers instead
        (('sent', 'team', 'public, own'), 'the caller of the runs', f'=org/{ORG}', 'TaskError'),
        (('me', 'team', 'public, own'), 'the caller of the runs', f'=org/{ORG}', 'TaskError'),
        (('sent', 'team', 'org, own', 'org, scheduled'), 'the caller of the runs', '@public', 'TaskError'),
        (('me', 'team', 'org, own', 'org, scheduled'), 'the caller of the runs', '@public', 'TaskError'),
        # The forms that worked before. Your own row (=user/<uid>) is @me, where a pipeline you sent and your run of
        # your personal publication are one control: the one you have answers
        (ALL, 'the caller of the runs', None, 'sent'),
        (ALL, 'the caller of the runs', '', 'sent'),
        (ALL_ME, 'the caller of the runs', None, 'me'),
        (ALL, 'the caller of the runs', f'=user/{USER}', 'sent'),
        (ALL_ME, 'the caller of the runs', f'=user/{USER}', 'me'),
        (ALL, 'the caller of the runs', TEAM, 'team'),
        (ALL, 'the caller of the runs', f'=team/{TEAM}', 'team'),
        (ALL, 'a member without the right to watch', f'=team/{TEAM}', 'TaskPermissionDenied'),
    ],
)
async def test_a_rows_team_id_finds_the_run_on_its_own_place(live, reader, team_id, finds):
    server, controls = _live(*live)
    assert await _token(server, controls, READERS[reader], team_id) == finds


@pytest.mark.asyncio
async def test_a_place_with_no_run_says_so_and_names_the_place():
    """Nothing there is today's "not running", with the one place that was looked at."""
    server, _controls = _live('me', 'team')
    for team_id, label in ((f'=org/{ORG}', f'=org/{ORG}'), ('@public', '@public')):
        conn = _conn(TaskCommands, server, READERS['the caller of the runs'])
        with pytest.raises(TaskError) as err:
            await conn.on_rrext_get_token(
                {'arguments': {'projectId': 'docBrain', 'source': 'parsePDF', 'teamId': team_id}}
            )
        assert err.value.code == TaskError.NOT_REGISTERED and label in str(err.value)


@pytest.mark.asyncio
async def test_it_reaches_no_run_that_watching_the_same_address_does_not_reach():
    """Every set of live runs, every reader, both places: the id is that of the run whose events arrive, or none comes."""
    reached, silent = set(), set()
    for live in _sets_of_runs():
        server, controls = _live(*live)
        for name, reader in READERS.items():
            for team_id, root in ((f'=org/{ORG}', f'=org/{ORG}'), (f'=org/{ORG}', '@org'), ('@public', '@public')):
                token = await _token(server, controls, reader, team_id)
                if root == '@org' and 'another' in name:
                    # Their @org is their own organization's place: nothing of this one answers on either
                    assert token == 'TaskPermissionDenied'
                    assert await _watched(server, controls, reader, f'@org/{ADDRESS}') not in controls
                    continue
                watched = await _watched(server, controls, reader, f'{root}/{ADDRESS}')
                if token == 'PermissionError':
                    # The credential carries no task right: whatever stands there, nothing of it arrives
                    assert watched not in controls, (live, name, root)
                    silent.add(watched)
                    continue
                assert token == watched, (live, name, root)
                reached.add(token)
    # Every answer was met, and the subscription that stands and brings nothing too
    assert {'org, own', 'org, scheduled', 'public, own', 'TaskError', 'TaskPermissionDenied'} == reached
    assert 'nothing arrives' in silent


@pytest.mark.asyncio
async def test_a_scoped_key_gets_no_id_outside_its_endpoints():
    server, controls = _live(*ALL)
    inside = _reader(endpoints=[ADDRESS])
    outside = _reader(endpoints=['acme.other.x'])
    for team_id, finds in ((f'=org/{ORG}', 'org, own'), ('@public', 'public, own')):
        assert await _token(server, controls, inside, team_id) == finds
        assert await _token(server, controls, outside, team_id) not in controls


@pytest.mark.asyncio
async def test_another_users_space_and_an_unknown_team_stay_refused():
    server, controls = _live(*ALL)
    for team_id, refusal in (
        ('=user/user-admin', 'AudienceError'),
        (f'=user/{ORG}', 'AudienceError'),
        ('=control/' + 'a' * 32, 'AudienceError'),
        ('@me', 'AudienceError'),
        ('public', 'PermissionError'),
        (ORG, 'PermissionError'),
    ):
        assert await _token(server, controls, READERS['the caller of the runs'], team_id) == refusal, team_id


@pytest.mark.asyncio
@pytest.mark.parametrize('reader', list(READERS))
async def test_a_text_that_names_no_team_finds_no_run_for_anyone(reader):
    """Any text without a root is read as a team id, so one that names no team of the reader is refused, as it was."""
    server, controls = _live(*ALL)
    # An operator passes the team check, and the resolver then knows no such team of theirs
    refusal = 'TaskPermissionDenied' if 'operator' in reader else 'PermissionError'
    for team_id in ('public', 'org', USER, ORG, 'no-such-team'):
        assert await _token(server, controls, READERS[reader], team_id) == refusal, team_id


@pytest.mark.asyncio
async def test_on_a_local_install_the_stores_row_finds_a_scheduled_run_too(monkeypatch):
    """There the user, the team and the organization are one id, and watching finds the same run."""
    local = dict(user_id='local', team_id='local')
    for name, stamps in (
        ('mine', {'owner_kind': 'user', **local}),
        ('scheduled', {'owner_kind': 'org', 'user_id': '', 'team_id': ''}),
    ):
        monkeypatch.setitem(RUNS, name, dict(run_kind='deploy', rung='public', **stamps))
    monkeypatch.setitem(globals(), 'ORG', 'local')
    monkeypatch.setitem(globals(), 'TEAM', 'local')
    person = _reader('local', org_id='local', org_perms=['org.admin'])
    for live in (('mine',), ('scheduled',)):
        server, controls = _live(*live)
        assert await _token(server, controls, person, '@public') == live[0]
        assert await _watched(server, controls, person, f'@public/{ADDRESS}') == live[0]


# ==== No place named ==========================================================


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'live, reader, finds',
    [
        # @me first: the caller's one control there, a pipeline they sent or their run of their personal publication
        (ALL, 'the caller of the runs', 'sent'),
        (ALL_ME, 'the caller of the runs', 'me'),
        (ALL[1:], 'the caller of the runs', 'team'),
        (ALL[2:], 'the caller of the runs', 'org, own'),
        (ALL[4:], 'the caller of the runs', 'public, own'),
        # A run nobody called answers whoever may watch it
        (ALL, 'a member who may watch the team', 'team'),
        (ALL[2:], 'an admin', 'org, scheduled'),
    ],
)
async def test_without_a_team_id_the_first_place_with_a_run_answers(live, reader, finds):
    """Not a pipeline you sent alone: with none live, the id is a deployment's."""
    server, controls = _live(*live)
    assert await _token(server, controls, READERS[reader], None) == finds


def test_every_text_about_the_lookup_says_so():
    root = Path(__file__).resolve().parents[6]

    def read(path: str) -> str:
        return (root / path).read_text(encoding='utf-8')

    def row(path: str) -> str:
        return next(line for line in read(path).splitlines() if line.startswith('| `rrext_get_token`'))

    texts = {
        'the wire page': row('docs/public/product/connect/websocket/observability.md'),
        'the agents wire page': row('docs/agents/context/ROCKETRIDE_OBSERVABILITY.md'),
        'the Python page': read('docs/agents/context/ROCKETRIDE_python_API.md')
        .split('### `async get_task_token')[1]
        .split('\n### ')[0],
        'the TypeScript page': read('docs/agents/context/ROCKETRIDE_typescript_API.md')
        .split('### `getTaskToken(')[1]
        .split('\n### ')[0],
        'the Python client': read('packages/client-python/src/rocketride/client.py')
        .split('async def get_task_token')[1]
        .split('async def ')[0],
        'the TypeScript client': read('packages/client-typescript/src/client/client.ts')
        .split('async getTaskToken(')[0]
        .rsplit('/**', 1)[1],
    }
    # Without teamId the first run that answers, a deployment's too, and on @me a pipeline you sent: there is no
    # dev rung. Each text's whole statement of the walk: a negated or detached half fails.
    rungs = "your own run of a pipeline you sent, your own deployment's, your teams' in team order, your organization's, then yours on the store"
    walk = {
        'the wire page': 'Without it, it walks your rungs in order (@me, each of your teams in team order, @org, @public) and answers with the first run found: on each rung your own run there (on @me, a pipeline you sent or your run of your personal publication)',
        'the agents wire page': f"omitted = the first run that answers: {rungs}, so the id may be a deployment's",
        'the Python page': f'Omit it and you get the first run that answers: {rungs}',
        'the TypeScript page': f'Omit it and you get the first run that answers: {rungs}',
        'the Python client': f"Omit it and the first run that answers is resolved: {rungs}, so it may be a deployment's",
        'the TypeScript client': f"Omit it and the first run that answers is resolved: {rungs}, so it may be a deployment's",
    }
    # A store row (@public) finds only your own run there, and a scheduled run only on a local install, where the
    # ids are one. Each text's whole statement, tied to @public: a negated or detached half fails.
    local = 'only on a local install, where you and the organization have one id'
    page = f"the store's (@public) finds the run on that place and no other (on the store's, your own run; one a schedule or a run-now started there is found {local})"
    client = f"of the store (@public) finds the run there; on the store's, only your own run, and a schedule's or a run-now's run there {local})"
    store = {
        'the wire page': f'on @public only your own run (one a schedule or a run-now started there is found {local})',
        'the agents wire page': f"(on the store's, @public, only your own run; one a schedule or a run-now started there is found {local})",
        'the Python page': page,
        'the TypeScript page': page,
        'the Python client': client,
        'the TypeScript client': client,
    }
    # Every text is read, and every one that falls short is named
    wrong = []
    for where, text in texts.items():
        text = ' '.join(text.replace('*', ' ').split()).replace('`', '')
        checks = {
            'the walk': walk[where] in text,
            'no dev run': 'dev run' not in text,
            'the full name': 'full name' in text and "another publisher's store pipeline" in text,
            'the store row': store[where] in text,
            'no "not only"': 'not only' not in text,
        }
        wrong += [f'{where}: {check}' for check, holds in checks.items() if not holds]
    assert not wrong, wrong


# ==== The pipeline by its full name ===========================================


def _globex(developer_id='globex') -> AccountInfo:
    """A person of another organization and of a team there, who runs acme's store pipeline."""
    reader = _reader('user-z', org_id='org-2', org_perms=['org.admin'])
    reader.organization['developerId'] = developer_id
    reader.organization['teams'][0]['id'] = reader.devTeam = 'team-z'
    return reader


async def _address(server, account, project_id, team_id) -> str:
    """The address of the run ``projectId`` finds on that place."""
    arguments = {'projectId': project_id, 'source': 'parsePDF', **({'teamId': team_id} if team_id else {})}
    return (await _conn(TaskCommands, server, account).on_rrext_get_token({'arguments': arguments}))['body']['address']


@pytest.mark.asyncio
@pytest.mark.parametrize('developer_id', ['globex', None])
@pytest.mark.parametrize('team_id', ['@public', None])
async def test_your_run_of_another_publishers_store_pipeline_is_found_by_its_full_name(developer_id, team_id):
    """It is live under the publisher's namespace; an organization with no developer id of its own can have one too."""
    server = _server()
    theirs = dict(run_kind='deploy', owner_kind='user', user_id='user-z', team_id='', rung='public')
    control = _control(server, **theirs)
    reader = _globex(developer_id)
    assert await _address(server, reader, 'acme.docBrain', team_id) == ADDRESS
    # It is the run whose events arrive when they watch that address
    assert await _watched(server, {'theirs': control}, reader, f'@public/{ADDRESS}') == 'theirs'

    # The short id is the caller's own namespace, where nothing runs yet
    with pytest.raises((TaskError, ValueError)):
        await _address(server, reader, 'docBrain', team_id)
    if developer_id:
        # Their own pipeline of the same id is another publication: each name finds its own
        _control(server, **theirs, developer_id='globex')
        assert await _address(server, reader, 'docBrain', team_id) == 'globex.docBrain.parsePDF'
        assert await _address(server, reader, 'acme.docBrain', team_id) == ADDRESS


@pytest.mark.asyncio
async def test_the_full_name_reaches_what_the_short_id_reaches_and_nothing_of_anyone_else():
    server, _controls = _live(*ALL)
    reader = READERS['the caller of the runs']
    for team_id in (None, f'=user/{USER}', f'=team/{TEAM}', f'=org/{ORG}', '@public'):
        arguments = {'source': 'parsePDF', **({'teamId': team_id} if team_id else {})}
        ids = [
            (
                await _conn(TaskCommands, server, reader).on_rrext_get_token(
                    {'arguments': {**arguments, 'projectId': p}}
                )
            )['body']['token']
            for p in ('docBrain', 'acme.docBrain')
        ]
        assert ids[0] == ids[1], team_id
        # Another organization's person names the same pipeline: none of these runs is theirs
        with pytest.raises((TaskError, PermissionError, ValueError)):
            await _address(server, _globex(), 'acme.docBrain', team_id)


@pytest.mark.asyncio
@pytest.mark.parametrize('project_id', ['acme.docBrain.parsePDF', '.docBrain', 'acme.', 'acme.doc Brain', 1.5])
async def test_a_text_that_is_no_pipeline_name_is_refused(project_id):
    server, _controls = _live(*ALL)
    server.resolve_target = AsyncMock()
    with pytest.raises(TaskError) as err:
        await _address(server, READERS['the caller of the runs'], project_id, '@public')
    assert err.value.code == TaskError.INVALID_ARGUMENT
    server.resolve_target.assert_not_awaited()


# ==== The retired team option =================================================


@pytest.mark.asyncio
@pytest.mark.parametrize('team', [TEAM, f'=team/{TEAM}', '@Development', '@me', 0, ['x']])
async def test_team_is_refused_and_no_run_is_looked_up(team):
    """Ignored, the caller's own run answered for the team's, and a stop stopped it."""
    server, _controls = _live(*ALL)
    server.resolve_target = AsyncMock()
    conn = _conn(TaskCommands, server, READERS['the caller of the runs'])
    with pytest.raises(TaskError) as err:
        await conn.on_rrext_get_token({'arguments': {'projectId': 'docBrain', 'source': 'parsePDF', 'team': team}})
    assert err.value.code == TaskError.INVALID_ARGUMENT and err.value.field == 'team'
    assert 'pass teamId' in str(err.value) and 'rooted address' not in str(err.value)
    server.resolve_target.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('team', [TEAM, f'=team/{TEAM}', '@Development'])
@pytest.mark.parametrize('token', ['', ADDRESS])
async def test_a_subscription_with_team_is_refused_and_nothing_is_watched(team, token):
    server, _controls = _live(*ALL)
    conn = _conn(MonitorCommands, server, READERS['the caller of the runs'])
    conn.get_token_slot = lambda request: token
    arguments = {'types': ['SUMMARY'], 'team': team, **({} if token else {'projectId': 'docBrain', 'source': '*'})}
    with pytest.raises(TaskError) as err:
        await conn.on_rrext_monitor({'arguments': arguments})
    assert err.value.code == TaskError.INVALID_ARGUMENT and err.value.field == 'team'
    assert 'rooted address' in str(err.value)
    assert conn._monitors == {}


@pytest.mark.asyncio
@pytest.mark.parametrize('empty', [None, ''])
async def test_an_empty_team_changes_nothing_and_team_id_keeps_its_meaning(empty):
    server, controls = _live(*ALL)
    reader = READERS['the caller of the runs']
    for team_id, finds in ((None, 'sent'), (f'=team/{TEAM}', 'team')):
        conn = _conn(TaskCommands, server, reader)
        arguments = {'projectId': 'docBrain', 'source': 'parsePDF', 'team': empty}
        body = (
            await conn.on_rrext_get_token({'arguments': {**arguments, **({'teamId': team_id} if team_id else {})}})
        )['body']
        assert body['token'] == controls[finds].control_id

    conn = _conn(MonitorCommands, server, reader)
    conn.get_token_slot = lambda request: ''
    await conn.on_rrext_monitor(
        {'arguments': {'types': ['SUMMARY'], 'team': empty, 'projectId': 'docBrain', 'source': '*', 'teamId': TEAM}}
    )
    assert len(conn._monitors) == 1
