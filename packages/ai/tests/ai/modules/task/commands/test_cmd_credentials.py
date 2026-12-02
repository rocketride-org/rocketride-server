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
``rrext_credentials``, the caller's keyring (``cmd_credentials``; egress proxy plan §4, E2).

One command, a subcommand per operation. Every subcommand acts for the caller
of the connection, read from the session: the arguments name no org, person
or team, so nothing crosses an org. A pick is kept only of a credential the
caller may use, under the key the dev run reads it under. A credential is
listed only to the people who can see it, and changed or deleted only by
those whose role create asks for; every other case gets one refusal. Secret
fields reach the keyring as one JSON object, and no secret comes back in any
answer or error. Tests bypass the multi-mixin ``TaskConn`` and drive the mixin
with a fake keyring, then once with the OSS file keyring.
"""

from __future__ import annotations

import dataclasses
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Tuple

import pytest

from ai.account import account
from ai.account.models import AccountInfo
from ai.egress.credentials_file import FileKeyringBackend
from ai.egress.keyring import AccountRef, KeyringAdmin, keyring_backend, secret_fields, set_keyring_backend
from ai.modules.task.commands.cmd_credentials import (
    NOT_YOURS,
    NOT_YOURS_TO_CHANGE,
    SESSION_CHANGED,
    CredentialsCommands,
)
from ai.modules.task.task_credentials import dev_pipeline_key
from ai.modules.task.types import TaskError

ORG = 'org-1'
USER = 'user-1'
HOME = 'team-1'
OTHER_TEAM = 'team-2'

#: Every subcommand, in the order the refusal of an unknown one names them.
SUBCOMMANDS = ('usable', 'state', 'pick', 'create', 'test', 'list', 'update', 'delete')

#: Secret values the tests send: none may come back in an answer or an error.
APIKEY = 'qd-live-THIS-IS-THE-SECRET-0123456789'  # gitleaks:allow (a fixture: the tests prove it never comes back)
PASSWORD = 'pw-THIS-IS-ALSO-SECRET'  # gitleaks:allow (a fixture)
ROTATED = 'qd-live-THE-ROTATED-SECRET-9876543210'  # gitleaks:allow (a fixture)

#: When the fake keyring's rows were added: a naive datetime, as the database keeps them (UTC).
ADDED = datetime(2026, 11, 30, 18, 4, 5)


# =============================================================================
# HARNESS
# =============================================================================


def _info(
    *,
    user: str = USER,
    org: str = ORG,
    org_permissions: tuple = (),
    team_permissions: tuple = ('task.control',),
    teams: Optional[List[str]] = None,
) -> AccountInfo:
    """A session: a person in an org, a member of two teams, the first their home team."""
    teams = [HOME, OTHER_TEAM] if teams is None else teams
    names = {HOME: 'Builders', OTHER_TEAM: 'Research'}
    return AccountInfo(
        userId=user,
        displayName='Ada Lovelace',
        teamOrder=list(teams),
        organization={
            'id': org,
            'name': 'Acme',
            'permissions': list(org_permissions),
            'teams': [{'id': t, 'name': names.get(t, ''), 'permissions': list(team_permissions)} for t in teams],
        },
    )


#: The roles the permission matrix runs as.
MEMBER = {}
TEAM_ADMIN = {'team_permissions': ('team.admin', 'task.control')}
ORG_ADMIN = {'org_permissions': ('org.admin',)}


def _conn(info: Optional[AccountInfo] = None) -> CredentialsCommands:
    """The mixin alone, its session set, answering as the DAP base does."""
    conn = CredentialsCommands.__new__(CredentialsCommands)
    CredentialsCommands.__init__(conn, 1, None, None)
    conn._account_info = _info() if info is None else info
    conn.build_response = lambda request, body=None: {
        'type': 'response',
        'command': request.get('command'),
        'success': True,
        'body': body,
    }
    return conn


async def _call(conn: CredentialsCommands, subcommand: Any, **arguments: Any) -> Dict[str, Any]:
    """Send one ``rrext_credentials`` subcommand to the mixin and return its answer's body."""
    if subcommand is not None:
        arguments['subcommand'] = subcommand
    response = await conn.on_rrext_credentials(
        {'type': 'request', 'command': 'rrext_credentials', 'arguments': arguments}
    )
    return response['body']


@dataclasses.dataclass(frozen=True)
class _Row:
    """One row of the fake keyring: the ``StoredRow`` shape both real keyrings answer with."""

    id: str
    org_id: str
    scope_kind: str
    scope_id: str
    provider: str
    name: str
    origin: str
    fields: Dict[str, Any]
    scopes: Tuple[str, ...]
    status: str
    created_at: Any
    updated_at: Any

    def ref(self) -> AccountRef:
        """The row as ``get`` and ``usable`` answer it."""
        return AccountRef(self.id, self.scope_kind, self.provider, self.name, self.origin, self.fields, self.scopes)


class _Keyring:
    """
    An in-memory keyring that keeps rows by org and owner, as the protocol says a store does.

    It serves picking only (no ``KeyringAdmin``). ``usable`` also answers a
    row of another type, which the server must leave out; ``secret`` fails
    the test, since no picking subcommand reads one.
    """

    def __init__(self) -> None:
        self.rows: Dict[str, _Row] = {}
        self.picks: Dict[tuple, str] = {}
        self.calls: List[tuple] = []

    def add(
        self, row_id: str, org_id: str, scope_kind: str, scope_id: str, provider: str = 'qdrant', status: str = 'active'
    ) -> None:
        self.rows[row_id] = _Row(
            id=row_id,
            org_id=org_id,
            scope_kind=scope_kind,
            scope_id=scope_id,
            provider=provider,
            name=row_id,
            origin=f'https://{row_id}.example.com',
            fields={f'{provider}.url': f'https://{row_id}.example.com'},
            scopes=(),
            status=status,
            created_at=ADDED,
            updated_at=ADDED,
        )

    def get(self, row_id):
        self.calls.append(('get', row_id))
        found = self.rows.get(row_id)
        return found.ref() if found is not None and found.status == 'active' else None

    def usable(self, *, org_id, user_id, team_id, provider):
        self.calls.append(('usable', {'org_id': org_id, 'user_id': user_id, 'team_id': team_id, 'provider': provider}))
        found = []
        for kind, owner in (('user', user_id), ('team', team_id), ('org', org_id)):
            if owner:
                found += [
                    row.ref()
                    for row in self.rows.values()
                    if row.org_id == org_id
                    and row.scope_kind == kind
                    and row.scope_id == owner
                    and row.provider == provider
                    and row.status == 'active'
                ]
        return found + [AccountRef('row-x', 'org', 'openai', 'llm', '', {}, ())]

    def secret(self, row_id):
        raise AssertionError('no command reads a secret: only the proxy does')

    def pick(self, *, org_id, user_id, pipeline_key, node_id):
        self.calls.append(('pick', (org_id, user_id, pipeline_key, node_id)))
        return self.picks.get((org_id, user_id, pipeline_key, node_id))

    def set_pick(self, *, org_id, user_id, pipeline_key, node_id, row_id):
        self.calls.append(('set_pick', (org_id, user_id, pipeline_key, node_id, row_id)))
        if row_id not in self.rows:
            raise KeyError(row_id)
        self.picks[(org_id, user_id, pipeline_key, node_id)] = row_id


class _AdminKeyring(_Keyring):
    """
    A keyring people can manage credentials in: it keeps what each management call was handed.

    Every row keeps a sealed secret: one it was given, else ``APIKEY`` under
    ``<type>.apikey``, so an answer that ever carried a kept secret fails
    ``_no_secret``. ``secret`` opens an active row's alone, as both real
    keyrings do.
    """

    def __init__(self) -> None:
        super().__init__()
        self.created: List[Dict[str, Any]] = []
        self.updated: List[Dict[str, Any]] = []
        self.deleted: List[Tuple[str, str]] = []
        self.secrets: Dict[str, str] = {}

    def secret(self, row_id):
        self.calls.append(('secret', row_id))
        row = self.rows.get(row_id)
        if row is None or row.status != 'active':
            raise KeyError(row_id)
        return self.secrets.get(row_id) or json.dumps({f'{row.provider}.apikey': APIKEY})

    def create(self, org_id, scope_kind, scope_id, provider, name, secret, origin='', fields=None, scopes=()):
        row_id = f'new-{len(self.created) + 1}'
        self.secrets[row_id] = secret
        self.created.append(
            {
                'org_id': org_id,
                'scope_kind': scope_kind,
                'scope_id': scope_id,
                'provider': provider,
                'name': name,
                'secret': secret,
                'origin': origin,
                'fields': dict(fields or {}),
                'scopes': tuple(scopes),
            }
        )
        self.rows[row_id] = _Row(
            row_id, org_id, scope_kind, scope_id, provider, name, origin, dict(fields or {}), (), 'active', ADDED, ADDED
        )
        return SimpleNamespace(id=row_id)

    def update(self, row_id, *, org_id, name=None, secret=None, origin=None, fields=None, scopes=None, status=None):
        given = {'name': name, 'secret': secret, 'origin': origin, 'fields': fields, 'scopes': scopes, 'status': status}
        self.updated.append({'row_id': row_id, 'org_id': org_id, **{k: v for k, v in given.items() if v is not None}})
        row = self.rows.get(row_id)
        if row is None or row.org_id != org_id:
            raise KeyError(row_id)
        changes = {k: v for k, v in given.items() if v is not None and k != 'secret'}
        if secret is not None:
            self.secrets[row_id] = secret
        row = dataclasses.replace(row, updated_at=ADDED + timedelta(hours=1), **changes)
        self.rows[row_id] = row
        return row

    def delete(self, row_id, *, org_id):
        self.deleted.append((row_id, org_id))
        row = self.rows.get(row_id)
        if row is None or row.org_id != org_id:
            raise KeyError(row_id)
        del self.rows[row_id]
        self.picks = {key: picked for key, picked in self.picks.items() if picked != row_id}

    def list(self, *, org_id, scope_kind=None, scope_id=None, provider=None):
        self.calls.append(('list', (org_id, scope_kind, scope_id, provider)))
        wanted = {'org_id': org_id, 'scope_kind': scope_kind, 'scope_id': scope_id, 'provider': provider}
        return [
            row
            for row in self.rows.values()
            if all(value is None or getattr(row, key) == value for key, value in wanted.items())
        ]


@pytest.fixture
def keyring():
    """A keyring with the caller's rows beside other people's, teams' and orgs', registered for the test."""
    ring = _AdminKeyring()
    ring.add('own', ORG, 'user', USER)
    ring.add('home-team', ORG, 'team', HOME)
    ring.add('org-wide', ORG, 'org', ORG)
    ring.add('someone-else', ORG, 'user', 'user-2')
    ring.add('other-team', ORG, 'team', OTHER_TEAM)
    ring.add('other-org', 'org-2', 'org', 'org-2')
    # The same person's own row in another org: never theirs here
    ring.add('own-other-org', 'org-2', 'user', USER)
    ring.add('own-google', ORG, 'user', USER, provider='google')
    ring.add('own-disabled', ORG, 'user', USER, status='disabled')
    before = keyring_backend()
    set_keyring_backend(ring)
    yield ring
    set_keyring_backend(before)


def _create_args(**over: Any) -> Dict[str, Any]:
    """The Add credential form's arguments, a personal qdrant credential by default."""
    args: Dict[str, Any] = {
        'type': 'qdrant',
        'scope': 'user',
        'name': 'prod-vectors',
        'fields': {'qdrant.url': 'https://q.example.com'},
        'secretFields': {'qdrant.apikey': APIKEY},
    }
    args.update(over)
    return args


def _no_secret(*values: Any) -> None:
    """No answer or message holds a secret the tests sent."""
    text = json.dumps(values, default=str)
    assert APIKEY not in text and PASSWORD not in text and ROTATED not in text


def _ids(body: Dict[str, Any]) -> List[str]:
    """The ids of the credentials an answer lists, in its order."""
    return [row['id'] for row in body['credentials']]


# =============================================================================
# ONE COMMAND
# =============================================================================


@pytest.mark.asyncio
@pytest.mark.parametrize('subcommand', [None, '', 'remove', 'USABLE', 'usable ', 7, {'name': 'usable'}, ['list']])
async def test_a_missing_or_unknown_subcommand_is_refused_naming_the_valid_ones(keyring, subcommand):
    with pytest.raises(TaskError) as refused:
        await _call(_conn(), subcommand, type='qdrant')

    assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, 'subcommand')
    assert ', '.join(SUBCOMMANDS) in str(refused.value)
    assert keyring.calls == []


def test_every_connection_serves_rrext_credentials_and_none_of_the_old_commands():
    """TaskConn dispatches rrext_credentials to this mixin; the five commands it replaced are gone."""
    from ai.modules.task.task_conn import TaskConn

    assert TaskConn.on_rrext_credentials is CredentialsCommands.on_rrext_credentials
    assert [name for name in dir(TaskConn) if name.startswith('on_rrext_credentials_')] == []


def test_init_builds_the_subcommand_table():
    """CredentialsCommands.__init__ takes the standard args and maps every subcommand."""
    instance = CredentialsCommands.__new__(CredentialsCommands)
    CredentialsCommands.__init__(instance, connection_id=1, server=None, transport=None)

    assert tuple(instance._credentials_subcommands) == SUBCOMMANDS


def test_the_file_keyring_is_a_keyring_people_can_manage(tmp_path):
    """The OSS keyring implements every call of KeyringAdmin; the picking-only fake does not."""
    assert isinstance(FileKeyringBackend(str(tmp_path / 'credentials.json')), KeyringAdmin)
    assert isinstance(_AdminKeyring(), KeyringAdmin)
    assert not isinstance(_Keyring(), KeyringAdmin)


# =============================================================================
# USABLE
# =============================================================================


@pytest.mark.asyncio
async def test_usable_lists_the_callers_own_home_team_and_org_credentials_with_their_owners(keyring):
    body = await _call(_conn(), 'usable', type='qdrant')

    assert body == {
        'credentials': [
            {
                'id': 'own',
                'scope': 'user',
                'scopeName': 'Ada Lovelace',
                'type': 'qdrant',
                'name': 'own',
                'origin': 'https://own.example.com',
                'status': 'active',
            },
            {
                'id': 'home-team',
                'scope': 'team',
                'scopeName': 'Builders',
                'type': 'qdrant',
                'name': 'home-team',
                'origin': 'https://home-team.example.com',
                'status': 'active',
            },
            {
                'id': 'org-wide',
                'scope': 'org',
                'scopeName': 'Acme',
                'type': 'qdrant',
                'name': 'org-wide',
                'origin': 'https://org-wide.example.com',
                'status': 'active',
            },
        ]
    }


@pytest.mark.asyncio
async def test_usable_asks_for_the_sessions_org_person_and_home_team_whatever_the_arguments_say(keyring):
    # A request naming another org, person or team is answered for the session's
    body = await _call(_conn(), 'usable', type='qdrant', orgId='org-2', userId='user-2', teamId=OTHER_TEAM)

    assert _ids(body) == ['own', 'home-team', 'org-wide']
    assert [arguments for name, arguments in keyring.calls if name == 'usable'] == [
        {'org_id': ORG, 'user_id': USER, 'team_id': HOME, 'provider': 'qdrant'}
    ]


@pytest.mark.asyncio
async def test_usable_shows_an_owner_by_id_when_the_session_has_no_name_for_it(keyring):
    info = _info()
    info.displayName = ''
    info.organization['name'] = ''
    info.organization['teams'][0]['name'] = ''

    body = await _call(_conn(info), 'usable', type='qdrant')

    assert [row['scopeName'] for row in body['credentials']] == [USER, HOME, ORG]


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', [None, '', 'Qdrant', 'q drant', 'x' * 65, 7])
async def test_usable_refuses_what_is_no_credential_type(keyring, kind):
    with pytest.raises(TaskError) as refused:
        await _call(_conn(), 'usable', type=kind)

    assert refused.value.code == TaskError.INVALID_ARGUMENT
    assert refused.value.field == 'type'


@pytest.mark.asyncio
@pytest.mark.parametrize('subcommand', SUBCOMMANDS)
async def test_a_session_with_no_org_has_no_credentials(keyring, subcommand):
    info = AccountInfo(userId=USER, displayName='Ada')

    with pytest.raises(PermissionError):
        await _call(_conn(info), subcommand, type='qdrant', credentialId='own', status='disabled')
    assert keyring.calls == []


@pytest.mark.asyncio
async def test_a_server_with_no_keyring_says_so(keyring):
    set_keyring_backend(None)

    with pytest.raises(RuntimeError, match='no keyring'):
        await _call(_conn(), 'usable', type='qdrant')


# =============================================================================
# STATE AND PICK
# =============================================================================


@pytest.mark.asyncio
async def test_a_node_with_no_pick_is_missing(keyring):
    body = await _call(_conn(), 'state', projectId='docBrain', nodeId='qdrant_1', type='qdrant')

    assert body == {'nodeId': 'qdrant_1', 'type': 'qdrant', 'scopes': [], 'state': 'missing'}


@pytest.mark.asyncio
async def test_a_pick_is_kept_under_the_dev_runs_key_and_satisfies_the_node(keyring):
    conn = _conn()

    picked = await _call(conn, 'pick', projectId='docBrain', nodeId='qdrant_1', credentialId='org-wide')
    state = await _call(conn, 'state', projectId='docBrain', nodeId='qdrant_1', type='qdrant')

    # The key the dev run of the pipeline reads its picks under (task_credentials.pipeline_key)
    assert dev_pipeline_key('docBrain') == 'dev:docBrain'
    assert keyring.picks == {(ORG, USER, 'dev:docBrain', 'qdrant_1'): 'org-wide'}
    assert picked == {'nodeId': 'qdrant_1', 'pickId': 'org-wide'}
    assert state == {'nodeId': 'qdrant_1', 'type': 'qdrant', 'pickId': 'org-wide', 'scopes': [], 'state': 'satisfied'}


@pytest.mark.asyncio
async def test_a_pick_the_caller_can_no_longer_use_is_missing_and_still_named(keyring):
    # Picked when it was theirs; the row has since moved out of their reach
    keyring.picks[(ORG, USER, 'dev:docBrain', 'qdrant_1')] = 'other-team'

    body = await _call(_conn(), 'state', projectId='docBrain', nodeId='qdrant_1', type='qdrant')

    assert body['state'] == 'missing'
    assert body['pickId'] == 'other-team'


@pytest.mark.asyncio
async def test_a_pick_of_another_type_does_not_satisfy_the_node(keyring):
    keyring.picks[(ORG, USER, 'dev:docBrain', 'qdrant_1')] = 'own-google'

    body = await _call(_conn(), 'state', projectId='docBrain', nodeId='qdrant_1', type='qdrant')

    assert body['state'] == 'missing'


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'row_id',
    [
        'other-org',  # another org's
        'own-other-org',  # the same person's own, in another org
        'someone-else',  # another person's
        'other-team',  # a team of theirs, but not their home team
        'own-disabled',  # their own, but disabled
        'gone',  # no such row
    ],
)
async def test_only_a_usable_credential_is_picked(keyring, row_id):
    with pytest.raises(PermissionError) as refused:
        await _call(_conn(), 'pick', projectId='docBrain', nodeId='qdrant_1', credentialId=row_id)

    # One message for all of them: nothing tells another org's row from a missing one
    assert str(refused.value) == NOT_YOURS
    assert keyring.picks == {}
    assert not [call for call in keyring.calls if call[0] == 'set_pick']


@pytest.mark.asyncio
async def test_a_row_deleted_between_the_check_and_the_pick_is_refused(keyring):
    original = keyring.set_pick

    def deleted_meanwhile(**arguments):
        del keyring.rows[arguments['row_id']]
        return original(**arguments)

    keyring.set_pick = deleted_meanwhile

    with pytest.raises(PermissionError, match=NOT_YOURS):
        await _call(_conn(), 'pick', projectId='docBrain', nodeId='qdrant_1', credentialId='own')


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'arguments, field',
    [
        ({'projectId': 'doc.Brain', 'nodeId': 'qdrant_1', 'credentialId': 'own'}, 'projectId'),
        ({'projectId': 'docBrain', 'nodeId': 'qdrant 1', 'credentialId': 'own'}, 'nodeId'),
        ({'projectId': 'docBrain', 'nodeId': 'qdrant_1', 'credentialId': ''}, 'credentialId'),
        ({'projectId': 'docBrain', 'nodeId': 'qdrant_1'}, 'credentialId'),
    ],
)
async def test_a_pick_names_a_pipeline_a_node_and_a_credential(keyring, arguments, field):
    with pytest.raises(TaskError) as refused:
        await _call(_conn(), 'pick', **arguments)

    assert refused.value.field == field
    assert keyring.picks == {}


@pytest.mark.asyncio
async def test_picks_are_each_persons_own(keyring):
    await _call(_conn(), 'pick', projectId='docBrain', nodeId='qdrant_1', credentialId='org-wide')

    # Another person of the same org, same pipeline and node: nothing picked for them
    other = _info(user='user-2')
    body = await _call(_conn(other), 'state', projectId='docBrain', nodeId='qdrant_1', type='qdrant')

    assert body['state'] == 'missing'
    assert 'pickId' not in body


# =============================================================================
# CREATE
# =============================================================================


@pytest.mark.asyncio
async def test_create_seals_the_secret_fields_as_one_json_object_apart_from_the_fields(keyring):
    body = await _call(_conn(), 'create', **_create_args())

    [created] = keyring.created
    secrets = {'qdrant.apikey': APIKEY}
    assert json.loads(created['secret']) == secrets
    assert secret_fields(created['secret']) == secrets
    assert created['fields'] == {'qdrant.url': 'https://q.example.com'}
    assert APIKEY not in json.dumps(created['fields'])
    assert (created['org_id'], created['scope_kind'], created['scope_id']) == (ORG, 'user', USER)
    assert (created['provider'], created['name'], created['origin'], created['scopes']) == (
        'qdrant',
        'prod-vectors',
        '',
        (),
    )
    assert body == {
        'id': 'new-1',
        'scope': 'user',
        'scopeName': 'Ada Lovelace',
        'type': 'qdrant',
        'name': 'prod-vectors',
        'origin': '',
        'status': 'active',
    }
    _no_secret(body)


@pytest.mark.asyncio
async def test_a_created_credential_is_usable_and_pickable_at_once(keyring):
    conn = _conn()
    body = await _call(conn, 'create', **_create_args(origin='https://q.example.com'))

    usable = await _call(conn, 'usable', type='qdrant')
    await _call(conn, 'pick', projectId='docBrain', nodeId='qdrant_1', credentialId=body['id'])

    assert body['origin'] == 'https://q.example.com'
    assert body['id'] in _ids(usable)
    assert keyring.picks[(ORG, USER, 'dev:docBrain', 'qdrant_1')] == body['id']


@pytest.mark.asyncio
async def test_a_team_credential_is_the_home_teams_and_needs_team_admin(keyring):
    member = _conn(_info(**MEMBER))
    with pytest.raises(PermissionError, match='team admin'):
        await _call(member, 'create', **_create_args(scope='team'))
    assert keyring.created == []

    admin = _conn(_info(**TEAM_ADMIN))
    body = await _call(admin, 'create', **_create_args(scope='team'))

    assert (keyring.created[0]['scope_kind'], keyring.created[0]['scope_id']) == ('team', HOME)
    assert (body['scope'], body['scopeName']) == ('team', 'Builders')


@pytest.mark.asyncio
async def test_an_org_credential_is_the_callers_org_and_needs_org_admin(keyring):
    with pytest.raises(PermissionError, match='org admin'):
        await _call(_conn(), 'create', **_create_args(scope='org', orgId='org-2'))
    assert keyring.created == []

    admin = _conn(_info(**ORG_ADMIN))
    body = await _call(admin, 'create', **_create_args(scope='org', orgId='org-2'))

    # The session's org, never the one the arguments name
    assert (keyring.created[0]['org_id'], keyring.created[0]['scope_id']) == (ORG, ORG)
    assert (body['scope'], body['scopeName']) == ('org', 'Acme')


@pytest.mark.asyncio
async def test_a_person_with_no_home_team_adds_no_team_credential(keyring):
    alone = _conn(_info(teams=[], **ORG_ADMIN))

    with pytest.raises(PermissionError, match='no home team'):
        await _call(alone, 'create', **_create_args(scope='team'))
    assert keyring.created == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'over, field',
    [
        ({'secretFields': {'qdrant.apikey': ''}}, 'secretFields'),
        ({'secretFields': {'qdrant.apikey': APIKEY, 'qdrant.port': 6333}}, 'secretFields'),
        # An unpaired surrogate, as a request's JSON escape decodes: no request to the provider can carry it
        ({'secretFields': {'qdrant.apikey': APIKEY + '\ud800'}}, 'secretFields'),
        ({'secretFields': {}}, 'secretFields'),
        ({'secretFields': APIKEY}, 'secretFields'),
        ({'secretFields': [APIKEY]}, 'secretFields'),
        ({'secretFields': None}, 'secretFields'),
        ({'fields': {'qdrant.apikey': 'x'}}, 'fields'),
        ({'fields': ['qdrant.url']}, 'fields'),
        ({'scope': 'everyone'}, 'scope'),
        ({'name': '  '}, 'name'),
        ({'type': 'Qdrant!'}, 'type'),
        ({'origin': 7}, 'origin'),
    ],
)
async def test_create_refuses_a_malformed_form_without_quoting_a_secret(keyring, over, field):
    with pytest.raises(TaskError) as refused:
        await _call(_conn(), 'create', **_create_args(**over))

    assert refused.value.code == TaskError.INVALID_ARGUMENT
    assert refused.value.field == field
    assert keyring.created == []
    _no_secret(str(refused.value))


@pytest.mark.asyncio
async def test_a_credential_with_several_secret_fields_is_refused_before_any_keyring_holds_it(keyring):
    # The proxy places one key per request and refuses such a credential at every one
    args = _create_args(secretFields={'qdrant.apikey': APIKEY, 'qdrant.password': PASSWORD})

    with pytest.raises(TaskError, match='multi-field secrets are not supported by the proxy yet') as refused:
        await _call(_conn(), 'create', **args)

    assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, 'secretFields')
    assert keyring.created == []
    _no_secret(str(refused.value))


@pytest.mark.asyncio
async def test_a_field_both_secret_and_not_is_named_never_its_value(keyring):
    args = _create_args(fields={'qdrant.apikey': APIKEY}, secretFields={'qdrant.apikey': APIKEY})

    with pytest.raises(TaskError, match='qdrant.apikey') as refused:
        await _call(_conn(), 'create', **args)
    _no_secret(str(refused.value))


@pytest.mark.asyncio
async def test_a_keyring_no_one_can_manage_refuses_management_and_serves_picking(keyring):
    read_only = _Keyring()
    read_only.rows = dict(keyring.rows)
    set_keyring_backend(read_only)

    with pytest.raises(RuntimeError, match='cannot add credentials'):
        await _call(_conn(), 'create', **_create_args())
    with pytest.raises(RuntimeError, match='cannot list credentials'):
        await _call(_conn(), 'list')
    with pytest.raises(RuntimeError, match='cannot change credentials'):
        await _call(_conn(), 'update', credentialId='own', status='disabled')
    with pytest.raises(RuntimeError, match='cannot delete credentials'):
        await _call(_conn(), 'delete', credentialId='own')
    body = await _call(_conn(), 'usable', type='qdrant')

    assert _ids(body) == ['own', 'home-team', 'org-wide']


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'missing, refused',
    [
        # create alone: a store registered before it implemented the rest still adds credentials
        (('list', 'update', 'delete'), {'list', 'update', 'delete'}),
        (('create',), {'create'}),
        # update and delete find the row through list first
        (('list',), {'list', 'update', 'delete'}),
        (('update',), {'update'}),
        (('delete',), {'delete'}),
    ],
)
async def test_each_management_subcommand_needs_only_the_keyring_calls_it_makes(keyring, missing, refused):
    for call in missing:
        setattr(keyring, call, None)
    verbs = {'create': 'add', 'list': 'list', 'update': 'change', 'delete': 'delete'}
    requests = {
        'create': _create_args(),
        'list': {},
        'update': {'credentialId': 'own', 'status': 'disabled'},
        'delete': {'credentialId': 'own-google'},
    }

    for subcommand, arguments in requests.items():
        if subcommand in refused:
            with pytest.raises(RuntimeError, match=f'cannot {verbs[subcommand]} credentials'):
                await _call(_conn(), subcommand, **arguments)
        else:
            await _call(_conn(), subcommand, **arguments)

    assert len(keyring.created) == (0 if 'create' in refused else 1)
    assert len(keyring.updated) == (0 if 'update' in refused else 1)
    assert len(keyring.deleted) == (0 if 'delete' in refused else 1)


@pytest.mark.asyncio
async def test_create_is_refused_when_the_session_changes_during_the_role_check(keyring, monkeypatch):
    # A member asks for a team credential; while the role check runs, the
    # connection signs in as a team admin of the same team
    conn = _conn(_info(**MEMBER))
    check = account.credential_scope_refusal

    async def signed_in_again(connection, scope_kind, scope_id):
        connection._account_info = _info(user='user-2', **TEAM_ADMIN)
        return await check(connection, scope_kind, scope_id)

    monkeypatch.setattr(account, 'credential_scope_refusal', signed_in_again)

    with pytest.raises(PermissionError) as refused:
        await _call(conn, 'create', **_create_args(scope='team'))

    assert str(refused.value) == SESSION_CHANGED
    assert keyring.created == []


# =============================================================================
# TEST
# =============================================================================


@pytest.mark.asyncio
async def test_testing_a_usable_credential_says_it_is_not_available_yet(keyring):
    body = await _call(_conn(), 'test', credentialId='home-team')

    # No catalog test yet: `available` is False, so `ok` is no verdict on the credential
    assert body == {'ok': False, 'available': False, 'message': 'Testing is not available for qdrant yet'}


@pytest.mark.asyncio
@pytest.mark.parametrize('row_id', ['other-org', 'own-other-org', 'someone-else', 'other-team', 'own-disabled', 'gone'])
async def test_testing_a_credential_that_is_not_the_callers_is_refused(keyring, row_id):
    with pytest.raises(PermissionError) as refused:
        await _call(_conn(), 'test', credentialId=row_id)

    assert str(refused.value) == NOT_YOURS


# =============================================================================
# LIST
# =============================================================================


@pytest.mark.asyncio
async def test_list_shows_every_credential_the_caller_can_see_whatever_its_status(keyring):
    body = await _call(_conn(), 'list')

    # Their own (by type, then name), their home team's, the org's; never
    # another person's, another team's or another org's
    assert _ids(body) == ['own-google', 'own', 'own-disabled', 'home-team', 'org-wide']
    assert body['credentials'][1] == {
        'id': 'own',
        'scope': 'user',
        'scopeName': 'Ada Lovelace',
        'type': 'qdrant',
        'name': 'own',
        'origin': 'https://own.example.com',
        'fields': {'qdrant.url': 'https://own.example.com'},
        'scopes': [],
        'status': 'active',
        'createdAt': '2026-11-30T18:04:05Z',
        'updatedAt': '2026-11-30T18:04:05Z',
        'canEdit': True,
    }
    assert body['credentials'][2]['status'] == 'disabled'


@pytest.mark.asyncio
async def test_list_asks_the_keyring_for_the_sessions_layers_in_its_org_whatever_the_arguments_say(keyring):
    await _call(_conn(), 'list', orgId='org-2', userId='user-2', teamId=OTHER_TEAM)

    assert [arguments for name, arguments in keyring.calls if name == 'list'] == [
        (ORG, 'user', USER, None),
        (ORG, 'team', HOME, None),
        (ORG, 'org', ORG, None),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'filters, ids',
    [
        ({'type': 'google'}, ['own-google']),
        ({'type': 'qdrant'}, ['own', 'own-disabled', 'home-team', 'org-wide']),
        ({'scope': 'team'}, ['home-team']),
        ({'scope': 'user', 'type': 'qdrant'}, ['own', 'own-disabled']),
        ({'status': 'disabled'}, ['own-disabled']),
        ({'status': 'auth_required'}, []),
        ({'scope': 'org', 'status': 'active'}, ['org-wide']),
    ],
)
async def test_list_filters_by_type_scope_and_status(keyring, filters, ids):
    body = await _call(_conn(), 'list', **filters)

    assert _ids(body) == ids


@pytest.mark.asyncio
async def test_a_scope_filter_asks_the_keyring_for_that_layer_alone(keyring):
    await _call(_conn(), 'list', scope='org', type='qdrant')

    assert [arguments for name, arguments in keyring.calls if name == 'list'] == [(ORG, 'org', ORG, 'qdrant')]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'filters, field',
    [
        ({'type': 'Qdrant'}, 'type'),
        ({'type': 7}, 'type'),
        ({'scope': 'everyone'}, 'scope'),
        ({'status': 'gone'}, 'status'),
    ],
)
async def test_list_refuses_a_malformed_filter(keyring, filters, field):
    with pytest.raises(TaskError) as refused:
        await _call(_conn(), 'list', **filters)

    assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, field)
    assert keyring.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'role, editable',
    [
        (MEMBER, {'own', 'own-google', 'own-disabled'}),
        (TEAM_ADMIN, {'own', 'own-google', 'own-disabled', 'home-team'}),
        (ORG_ADMIN, {'own', 'own-google', 'own-disabled', 'home-team', 'org-wide'}),
    ],
)
async def test_can_edit_follows_the_roles_create_asks_for(keyring, role, editable):
    body = await _call(_conn(_info(**role)), 'list')

    assert {row['id'] for row in body['credentials'] if row['canEdit']} == editable


@pytest.mark.asyncio
async def test_list_leaves_out_what_the_keyring_answers_beyond_its_filters(keyring):
    # A store that ignores the filters: still nothing of another org, person or team
    keyring.list = lambda **_: list(keyring.rows.values())

    body = await _call(_conn(_info(**ORG_ADMIN)), 'list')

    assert _ids(body) == ['own-google', 'own', 'own-disabled', 'home-team', 'org-wide']


@pytest.mark.asyncio
async def test_a_person_with_no_home_team_lists_no_team_layer(keyring):
    body = await _call(_conn(_info(teams=[])), 'list')

    assert _ids(body) == ['own-google', 'own', 'own-disabled', 'org-wide']
    assert [arguments[1] for name, arguments in keyring.calls if name == 'list'] == ['user', 'org']


@pytest.mark.asyncio
async def test_list_answers_every_time_in_utc_text(keyring):
    # The database keeps naive UTC datetimes or aware ones; the file keyring ISO text; an unknown time is None
    aware = datetime(2026, 12, 1, 9, 30, 0, tzinfo=timezone(timedelta(hours=2)))
    keyring.rows['own'] = dataclasses.replace(keyring.rows['own'], created_at=aware, updated_at=None)
    keyring.rows['org-wide'] = dataclasses.replace(keyring.rows['org-wide'], created_at='2026-11-29T01:02:03Z')

    body = await _call(_conn(), 'list', type='qdrant', status='active')
    times = {row['id']: (row['createdAt'], row['updatedAt']) for row in body['credentials']}

    assert times == {
        'own': ('2026-12-01T07:30:00Z', None),
        'home-team': ('2026-11-30T18:04:05Z', '2026-11-30T18:04:05Z'),
        'org-wide': ('2026-11-29T01:02:03Z', '2026-11-30T18:04:05Z'),
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'kept, answered',
    [
        # The ISO 8601 text a keyring may answer: any offset, a fraction, a Z, none (UTC)
        ('2026-12-01T07:30:00.123+00:00', '2026-12-01T07:30:00Z'),
        ('2026-12-01T09:30:00.999999+02:00', '2026-12-01T07:30:00Z'),
        ('2026-12-01T02:30:00-05:00', '2026-12-01T07:30:00Z'),
        ('2026-12-01T07:30:00.5Z', '2026-12-01T07:30:00Z'),
        ('2026-12-01T07:30:00Z', '2026-12-01T07:30:00Z'),
        ('2026-12-01T07:30:00', '2026-12-01T07:30:00Z'),
        # What is no time is unknown, never passed on as it came
        ('yesterday', None),
        ('2026-13-01T07:30:00Z', None),
        ('', None),
        (1764574200, None),
    ],
)
async def test_list_answers_a_keyrings_time_text_in_utc_to_the_second_or_not_at_all(keyring, kept, answered):
    keyring.rows['own'] = dataclasses.replace(keyring.rows['own'], created_at=kept, updated_at=kept)

    body = await _call(_conn(), 'list', scope='user', type='qdrant', status='active')

    assert [(row['id'], row['createdAt'], row['updatedAt']) for row in body['credentials']] == [
        ('own', answered, answered)
    ]


# =============================================================================
# UPDATE
# =============================================================================


@pytest.mark.asyncio
async def test_update_renames_reseals_moves_and_disables_in_the_callers_org(keyring):
    body = await _call(
        _conn(),
        'update',
        credentialId='own',
        orgId='org-2',
        name='  prod-vectors  ',
        fields={'qdrant.url': 'https://q2.example.com'},
        secretFields={'qdrant.apikey': ROTATED},
        origin='https://q2.example.com',
        status='disabled',
    )

    [updated] = keyring.updated
    assert updated['row_id'] == 'own'
    # The session's org, never the one the arguments name
    assert updated['org_id'] == ORG
    assert (updated['name'], updated['origin'], updated['status']) == (
        'prod-vectors',
        'https://q2.example.com',
        'disabled',
    )
    assert updated['fields'] == {'qdrant.url': 'https://q2.example.com'}
    # New secret fields, sealed as create seals them: one JSON object
    assert secret_fields(updated['secret']) == {'qdrant.apikey': ROTATED}
    assert body == {
        'id': 'own',
        'scope': 'user',
        'scopeName': 'Ada Lovelace',
        'type': 'qdrant',
        'name': 'prod-vectors',
        'origin': 'https://q2.example.com',
        'fields': {'qdrant.url': 'https://q2.example.com'},
        'scopes': [],
        'status': 'disabled',
        'createdAt': '2026-11-30T18:04:05Z',
        'updatedAt': '2026-11-30T19:04:05Z',
        'canEdit': True,
    }
    _no_secret(body)


@pytest.mark.asyncio
async def test_update_hands_the_keyring_only_what_it_changes(keyring):
    await _call(_conn(), 'update', credentialId='own', name='renamed', fields=None, origin=None)
    await _call(_conn(), 'update', credentialId='own', origin='')

    assert keyring.updated == [
        {'row_id': 'own', 'org_id': ORG, 'name': 'renamed'},
        # An empty origin is a change: back to the type's fixed one
        {'row_id': 'own', 'org_id': ORG, 'origin': ''},
    ]


@pytest.mark.asyncio
async def test_a_disabled_credential_stops_being_usable_and_comes_back_when_enabled(keyring):
    conn = _conn()
    await _call(conn, 'pick', projectId='docBrain', nodeId='qdrant_1', credentialId='own')

    await _call(conn, 'update', credentialId='own', status='disabled')
    disabled = await _call(conn, 'state', projectId='docBrain', nodeId='qdrant_1', type='qdrant')
    assert 'own' not in _ids(await _call(conn, 'usable', type='qdrant'))

    await _call(conn, 'update', credentialId='own', status='active')
    enabled = await _call(conn, 'state', projectId='docBrain', nodeId='qdrant_1', type='qdrant')

    # The pick is kept through it, and counts again once the credential is active
    assert (disabled['state'], disabled['pickId']) == ('missing', 'own')
    assert (enabled['state'], enabled['pickId']) == ('satisfied', 'own')


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'over, field',
    [
        ({'name': '  '}, 'name'),
        ({'name': 7}, 'name'),
        ({'fields': ['qdrant.url']}, 'fields'),
        ({'origin': 7}, 'origin'),
        # A person enables or disables; auth_required is the proxy's to set
        ({'status': 'auth_required'}, 'status'),
        ({'status': 'gone'}, 'status'),
        ({'secretFields': {}}, 'secretFields'),
        ({'secretFields': {'qdrant.apikey': ''}}, 'secretFields'),
        ({'secretFields': APIKEY}, 'secretFields'),
        ({'secretFields': {'qdrant.apikey': APIKEY, 'qdrant.password': PASSWORD}}, 'secretFields'),
        ({'fields': {'qdrant.apikey': 'x'}, 'secretFields': {'qdrant.apikey': APIKEY}}, 'fields'),
        ({'credentialId': '', 'status': 'disabled'}, 'credentialId'),
        ({'credentialId': None, 'status': 'disabled'}, 'credentialId'),
    ],
)
@pytest.mark.parametrize('row_id', ['own', 'other-org'])
async def test_update_refuses_a_malformed_request_alike_for_every_id_before_looking_one_up(
    keyring, over, field, row_id
):
    # The same refusal for the caller's own credential and another org's: the
    # arguments are checked before anything is looked up, so it tells nothing
    args = {'credentialId': row_id, **over}

    with pytest.raises(TaskError) as refused:
        await _call(_conn(), 'update', **args)

    assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, field)
    assert keyring.calls == [] and keyring.updated == []
    _no_secret(str(refused.value))


@pytest.mark.asyncio
@pytest.mark.parametrize('over', [{}, {'name': None, 'fields': None, 'secretFields': None, 'origin': None}])
async def test_an_update_that_changes_nothing_is_refused(keyring, over):
    with pytest.raises(TaskError, match='name, fields, secretFields, origin, status') as refused:
        await _call(_conn(), 'update', credentialId='own', **over)

    assert refused.value.code == TaskError.INVALID_ARGUMENT
    assert keyring.updated == []


@pytest.mark.asyncio
async def test_a_name_the_keyring_refuses_is_its_refusal(keyring):
    def taken(row_id, **_):
        raise ValueError('This scope already has a qdrant account named org-wide')

    keyring.update = taken

    with pytest.raises(ValueError, match='already has'):
        await _call(_conn(), 'update', credentialId='own', name='org-wide')


@pytest.mark.asyncio
async def test_new_fields_naming_a_kept_secret_field_are_refused_naming_it_never_a_value(keyring):
    # 'own' keeps the secret field qdrant.apikey; this update sends fields alone
    fields = {'qdrant.url': 'https://q2.example.com', 'qdrant.apikey': PASSWORD}

    with pytest.raises(TaskError, match='qdrant.apikey') as refused:
        await _call(_conn(), 'update', credentialId='own', fields=fields)

    assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, 'fields')
    assert keyring.updated == []
    _no_secret(str(refused.value))


@pytest.mark.asyncio
async def test_new_secret_fields_naming_a_kept_field_are_refused_naming_it_never_a_value(keyring):
    # 'own' keeps the field qdrant.url; this rotation sends secret fields alone
    with pytest.raises(TaskError, match='qdrant.url') as refused:
        await _call(_conn(), 'update', credentialId='own', secretFields={'qdrant.url': ROTATED})

    assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, 'secretFields')
    assert keyring.updated == []
    _no_secret(str(refused.value))


@pytest.mark.asyncio
async def test_partial_updates_apart_from_what_is_kept_go_through_and_only_new_fields_open_the_secret(keyring):
    conn = _conn()

    fields = await _call(conn, 'update', credentialId='own', fields={'qdrant.url': 'https://q2.example.com'})
    rotated = await _call(conn, 'update', credentialId='own', secretFields={'qdrant.apikey': ROTATED})

    # The rotation is checked against the fields kept; new fields against the
    # kept secret's names, read once and never answered
    assert [call for call in keyring.calls if call[0] == 'secret'] == [('secret', 'own')]
    assert [call['row_id'] for call in keyring.updated] == ['own', 'own']
    _no_secret(fields, rotated)


@pytest.mark.asyncio
async def test_new_fields_for_a_credential_not_active_come_with_new_secret_fields(keyring):
    # The keyring opens no secret of a disabled credential, so its names are unknown
    with pytest.raises(TaskError) as refused:
        await _call(_conn(), 'update', credentialId='own-disabled', fields={'qdrant.url': 'https://q2.example.com'})

    assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, 'fields')
    assert keyring.updated == []

    await _call(
        _conn(),
        'update',
        credentialId='own-disabled',
        fields={'qdrant.url': 'https://q2.example.com'},
        secretFields={'qdrant.apikey': ROTATED},
    )
    assert [call['row_id'] for call in keyring.updated] == ['own-disabled']


@pytest.mark.asyncio
async def test_a_credential_not_active_is_refused_before_its_secret_is_asked_for(keyring, monkeypatch):
    # A keyring that would open a disabled credential's secret: the protocol
    # does not require it to refuse, so the command must not rely on that
    monkeypatch.setattr(keyring, 'secret', lambda row_id: (keyring.calls.append(('secret', row_id)), '{"x": "y"}')[1])

    with pytest.raises(TaskError) as refused:
        await _call(_conn(), 'update', credentialId='own-disabled', fields={'qdrant.url': 'https://q2.example.com'})

    assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, 'fields')
    assert [call for call in keyring.calls if call[0] == 'secret'] == []
    assert keyring.updated == []


# =============================================================================
# UPDATE AND DELETE: WHO MAY
# =============================================================================


async def _update(conn: CredentialsCommands, row_id: str) -> Dict[str, Any]:
    """Disable a credential."""
    return await _call(conn, 'update', credentialId=row_id, status='disabled')


async def _delete(conn: CredentialsCommands, row_id: str) -> Dict[str, Any]:
    """Delete a credential."""
    return await _call(conn, 'delete', credentialId=row_id)


@pytest.mark.asyncio
@pytest.mark.parametrize('operation', [_update, _delete], ids=['update', 'delete'])
@pytest.mark.parametrize(
    'row_id, role, allowed',
    [
        # Their own: the person alone, no role
        ('own', MEMBER, True),
        ('own-disabled', MEMBER, True),
        # Their home team's: team.admin on it (an org admin holds it on every team)
        ('home-team', MEMBER, False),
        ('home-team', TEAM_ADMIN, True),
        ('home-team', ORG_ADMIN, True),
        # Their org's: an org admin
        ('org-wide', MEMBER, False),
        ('org-wide', TEAM_ADMIN, False),
        ('org-wide', ORG_ADMIN, True),
        # Never another person's, a team that is not their home team, or another org's: not even an org admin
        ('someone-else', ORG_ADMIN, False),
        ('other-team', ORG_ADMIN, False),
        ('other-org', ORG_ADMIN, False),
        ('own-other-org', ORG_ADMIN, False),
        ('gone', ORG_ADMIN, False),
    ],
)
async def test_who_may_change_or_delete_a_credential(keyring, operation, row_id, role, allowed):
    conn = _conn(_info(**role))

    if allowed:
        await operation(conn, row_id)
        assert [call['row_id'] for call in keyring.updated] + [call[0] for call in keyring.deleted] == [row_id]
        return

    with pytest.raises(PermissionError) as refused:
        await operation(conn, row_id)

    # One message for every case: nothing tells another org's credential from
    # none, or one the caller sees from one they cannot
    assert str(refused.value) == NOT_YOURS_TO_CHANGE
    assert keyring.updated == [] and keyring.deleted == []


@pytest.mark.asyncio
@pytest.mark.parametrize('operation', [_update, _delete], ids=['update', 'delete'])
async def test_a_credential_deleted_between_the_check_and_the_change_is_refused(keyring, operation):
    original = keyring.list

    def deleted_after_listing(**arguments):
        rows = original(**arguments)
        keyring.rows.pop('own', None)
        return rows

    keyring.list = deleted_after_listing

    with pytest.raises(PermissionError) as refused:
        await operation(_conn(), 'own')

    assert str(refused.value) == NOT_YOURS_TO_CHANGE


@pytest.mark.asyncio
@pytest.mark.parametrize('operation', [_update, _delete], ids=['update', 'delete'])
@pytest.mark.parametrize(
    'replacement',
    [
        # Another person, team admin of the caller's home team
        _info(user='user-2', **TEAM_ADMIN),
        # The same person in another org, its admin
        _info(org='org-2', **ORG_ADMIN),
        # Signed out
        None,
    ],
    ids=['another-person', 'another-org', 'signed-out'],
)
async def test_a_change_is_refused_when_the_session_changes_while_the_keyring_is_read(keyring, operation, replacement):
    # A member asks to change their home team's credential; while the keyring
    # read is pending, the connection's session is replaced
    conn = _conn(_info(**MEMBER))
    original = keyring.list

    def signed_in_again(**arguments):
        conn._account_info = replacement
        return original(**arguments)

    keyring.list = signed_in_again

    with pytest.raises(PermissionError) as refused:
        await operation(conn, 'home-team')

    assert str(refused.value) == NOT_YOURS_TO_CHANGE
    assert keyring.updated == [] and keyring.deleted == []


@pytest.mark.asyncio
async def test_an_update_is_refused_when_the_session_changes_while_the_kept_secret_names_are_read(keyring):
    conn = _conn()
    original = keyring.secret

    def signed_in_again(row_id):
        conn._account_info = _info(user='user-2')
        return original(row_id)

    keyring.secret = signed_in_again

    with pytest.raises(PermissionError, match=NOT_YOURS_TO_CHANGE):
        await _call(conn, 'update', credentialId='own', fields={'qdrant.url': 'https://q2.example.com'})
    assert keyring.updated == []


@pytest.mark.asyncio
async def test_a_refresh_of_the_same_persons_session_while_a_change_waits_still_holds(keyring):
    # The same person, org and home team, with their roles as they are now
    conn = _conn(_info(**TEAM_ADMIN))
    original = keyring.list

    def refreshed(**arguments):
        conn._account_info = _info(**TEAM_ADMIN)
        return original(**arguments)

    keyring.list = refreshed

    await _update(conn, 'home-team')

    assert [call['row_id'] for call in keyring.updated] == ['home-team']


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'arguments, field',
    [({'credentialId': ''}, 'credentialId'), ({}, 'credentialId'), ({'credentialId': 'x' * 257}, 'credentialId')],
)
async def test_delete_names_a_credential(keyring, arguments, field):
    with pytest.raises(TaskError) as refused:
        await _call(_conn(), 'delete', **arguments)

    assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, field)
    assert keyring.calls == [] and keyring.deleted == []


# =============================================================================
# DELETE
# =============================================================================


@pytest.mark.asyncio
async def test_delete_removes_the_credential_and_its_picks_in_the_callers_org(keyring):
    conn = _conn()
    await _call(conn, 'pick', projectId='docBrain', nodeId='qdrant_1', credentialId='own')

    body = await _call(conn, 'delete', credentialId='own', orgId='org-2')
    state = await _call(conn, 'state', projectId='docBrain', nodeId='qdrant_1', type='qdrant')

    assert body == {'id': 'own'}
    assert keyring.deleted == [('own', ORG)]
    assert 'own' not in keyring.rows
    assert 'own' not in _ids(await _call(conn, 'list'))
    assert state == {'nodeId': 'qdrant_1', 'type': 'qdrant', 'scopes': [], 'state': 'missing'}


# =============================================================================
# NO SECRET COMES BACK
# =============================================================================


@pytest.mark.asyncio
async def test_no_answer_holds_a_secret_and_no_subcommand_reads_one(keyring):
    conn = _conn(_info(**ORG_ADMIN))
    answers = []

    for scope in ('user', 'team', 'org'):
        created = await _call(conn, 'create', **_create_args(scope=scope, name=f'{scope}-store'))
        answers.append(created)
        answers.append(await _call(conn, 'pick', projectId='docBrain', nodeId=f'{scope}_1', credentialId=created['id']))
        answers.append(await _call(conn, 'test', credentialId=created['id']))
        answers.append(await _call(conn, 'state', projectId='docBrain', nodeId=f'{scope}_1', type='qdrant'))
        answers.append(await _call(conn, 'update', credentialId=created['id'], secretFields={'qdrant.apikey': ROTATED}))
    answers.append(await _call(conn, 'usable', type='qdrant'))
    answers.append(await _call(conn, 'list'))
    answers.append(await _call(conn, 'delete', credentialId='new-1'))

    # No subcommand here opens a kept secret (a rotation is checked against
    # the fields kept); every answer is free of the secrets sent
    _no_secret(*answers)
    assert not [call for call in keyring.calls if call[0] == 'secret']
    assert len(keyring.created) == 3 and len(keyring.updated) == 3


# =============================================================================
# THE OSS KEYRING
# =============================================================================


@pytest.fixture
def file_keyring(tmp_path):
    """The OSS file keyring, registered for the test."""
    ring = FileKeyringBackend(str(tmp_path / 'credentials.json'))
    before = keyring_backend()
    set_keyring_backend(ring)
    yield ring
    set_keyring_backend(before)


@pytest.mark.asyncio
async def test_the_file_keyring_adds_lists_picks_and_seals_through_the_command(file_keyring):
    conn = _conn()

    created = await _call(conn, 'create', **_create_args(origin='https://q.example.com'))
    usable = await _call(conn, 'usable', type='qdrant')
    await _call(conn, 'pick', projectId='docBrain', nodeId='qdrant_1', credentialId=created['id'])
    state = await _call(conn, 'state', projectId='docBrain', nodeId='qdrant_1', type='qdrant')

    assert usable == {'credentials': [created]}
    assert state['state'] == 'satisfied' and state['pickId'] == created['id']
    # Sealed as one JSON object: the form the proxy reads back
    assert secret_fields(file_keyring.secret(created['id'])) == {'qdrant.apikey': APIKEY}
    # Nothing in the clear on disk
    with open(file_keyring.path, encoding='utf-8') as f:
        _no_secret(f.read())

    # A person of another org sees none of it and picks none of it
    stranger = _conn(_info(org='org-2'))
    assert await _call(stranger, 'usable', type='qdrant') == {'credentials': []}
    with pytest.raises(PermissionError, match=NOT_YOURS):
        await _call(stranger, 'pick', projectId='docBrain', nodeId='qdrant_1', credentialId=created['id'])


@pytest.mark.asyncio
async def test_the_file_keyring_lists_changes_and_deletes_through_the_command(file_keyring):
    conn = _conn(_info(**ORG_ADMIN))
    own = await _call(conn, 'create', **_create_args())
    org = await _call(conn, 'create', **_create_args(scope='org', name='shared'))
    await _call(conn, 'pick', projectId='docBrain', nodeId='qdrant_1', credentialId=own['id'])

    # Listed with the file keyring's times and fields, never a secret
    listed = await _call(conn, 'list')
    assert _ids(listed) == [own['id'], org['id']]
    assert listed['credentials'][0]['fields'] == {'qdrant.url': 'https://q.example.com'}
    assert listed['credentials'][0]['createdAt'].endswith('Z')
    assert all(row['canEdit'] for row in listed['credentials'])

    # Rename, rotate and disable: the new secret is what the proxy reads once it is active again
    updated = await _call(
        conn,
        'update',
        credentialId=own['id'],
        name='renamed',
        secretFields={'qdrant.apikey': ROTATED},
        status='disabled',
    )
    assert (updated['name'], updated['status']) == ('renamed', 'disabled')
    await _call(conn, 'update', credentialId=own['id'], status='active')
    assert secret_fields(file_keyring.secret(own['id'])) == {'qdrant.apikey': ROTATED}
    with open(file_keyring.path, encoding='utf-8') as f:
        _no_secret(f.read())

    # A person of another org sees none of it, and changes and deletes none of it
    stranger = _conn(_info(org='org-2', **ORG_ADMIN))
    assert await _call(stranger, 'list') == {'credentials': []}
    for operation in (_update, _delete):
        with pytest.raises(PermissionError) as refused:
            await operation(stranger, own['id'])
        assert str(refused.value) == NOT_YOURS_TO_CHANGE

    # A member of the org sees the org's credential and may not delete it
    member = _conn(_info())
    assert [row['canEdit'] for row in (await _call(member, 'list', scope='org'))['credentials']] == [False]
    with pytest.raises(PermissionError, match=NOT_YOURS_TO_CHANGE):
        await _delete(member, org['id'])

    # Deleting takes its picks with it
    assert await _call(conn, 'delete', credentialId=own['id']) == {'id': own['id']}
    state = await _call(conn, 'state', projectId='docBrain', nodeId='qdrant_1', type='qdrant')
    assert _ids(await _call(conn, 'list')) == [org['id']]
    assert state['state'] == 'missing' and 'pickId' not in state


@pytest.mark.asyncio
async def test_the_file_keyring_never_keeps_a_field_both_secret_and_not_through_an_update(file_keyring):
    conn = _conn()
    created = await _call(conn, 'create', **_create_args())

    # New fields naming the sealed field (its value would be kept in the
    # clear), and a rotation naming a field kept in the clear
    for arguments, field in (
        ({'fields': {'qdrant.url': 'https://q.example.com', 'qdrant.apikey': APIKEY}}, 'fields'),
        ({'secretFields': {'qdrant.url': ROTATED}}, 'secretFields'),
    ):
        with pytest.raises(TaskError) as refused:
            await _call(conn, 'update', credentialId=created['id'], **arguments)
        assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, field)
        _no_secret(str(refused.value))

    # Nothing changed, and nothing is in the clear
    [row] = (await _call(conn, 'list'))['credentials']
    assert row['fields'] == {'qdrant.url': 'https://q.example.com'}
    assert secret_fields(file_keyring.secret(created['id'])) == {'qdrant.apikey': APIKEY}
    with open(file_keyring.path, encoding='utf-8') as f:
        _no_secret(f.read())
