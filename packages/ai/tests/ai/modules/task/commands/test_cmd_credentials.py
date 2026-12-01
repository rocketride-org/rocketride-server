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
The per-node credential picker's keyring commands (``cmd_credentials``; egress proxy plan §4, E2).

Every command acts for the caller of the connection, read from the session:
the arguments name no org, person or team, so nothing crosses an org. A pick
is kept only of a credential the caller may use, under the key the dev run
reads it under. A new credential's secret fields reach the keyring as one
JSON object, and no secret comes back in any answer or error. Tests bypass
the multi-mixin ``TaskConn`` and drive the mixin with a fake keyring, then
once with the OSS file keyring.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

import pytest

from ai.account.models import AccountInfo
from ai.egress.credentials_file import FileKeyringBackend
from ai.egress.keyring import AccountRef, keyring_backend, secret_fields, set_keyring_backend
from ai.modules.task.commands.cmd_credentials import NOT_YOURS, CredentialsCommands
from ai.modules.task.task_credentials import dev_pipeline_key
from ai.modules.task.types import TaskError

ORG = 'org-1'
USER = 'user-1'
HOME = 'team-1'
OTHER_TEAM = 'team-2'

#: Secret values the tests send: none may come back in an answer or an error.
APIKEY = 'qd-live-THIS-IS-THE-SECRET-0123456789'  # gitleaks:allow (a fixture: the tests prove it never comes back)
PASSWORD = 'pw-THIS-IS-ALSO-SECRET'  # gitleaks:allow (a fixture)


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


async def _call(conn: CredentialsCommands, command: str, **arguments: Any) -> Dict[str, Any]:
    """Send one command to the mixin and return its answer's body."""
    handler = getattr(conn, f'on_{command}')
    response = await handler({'type': 'request', 'command': command, 'arguments': arguments})
    return response['body']


class _Keyring:
    """
    An in-memory keyring that keeps rows by org and owner, as the protocol says a store does.

    ``usable`` also answers a row of another type, which the server must leave
    out; ``secret`` fails the test, since only the proxy reads one.
    """

    def __init__(self) -> None:
        self.rows: Dict[str, tuple] = {}
        self.picks: Dict[tuple, str] = {}
        self.calls: List[tuple] = []

    def add(self, row_id: str, org_id: str, scope_kind: str, scope_id: str, provider: str = 'qdrant') -> None:
        ref = AccountRef(row_id, scope_kind, provider, row_id, f'https://{row_id}.example.com', {}, ())
        self.rows[row_id] = (org_id, scope_kind, scope_id, ref)

    def get(self, row_id):
        self.calls.append(('get', row_id))
        found = self.rows.get(row_id)
        return found[3] if found else None

    def usable(self, *, org_id, user_id, team_id, provider):
        self.calls.append(('usable', {'org_id': org_id, 'user_id': user_id, 'team_id': team_id, 'provider': provider}))
        found = []
        for kind, owner in (('user', user_id), ('team', team_id), ('org', org_id)):
            if owner:
                found += [
                    ref
                    for org, scope_kind, scope_id, ref in self.rows.values()
                    if org == org_id and scope_kind == kind and scope_id == owner and ref.provider == provider
                ]
        return found + [AccountRef('row-x', 'org', 'openai', 'llm', '', {}, ())]

    def secret(self, row_id):
        raise AssertionError('the picker never reads a secret: only the proxy does')

    def pick(self, *, org_id, user_id, pipeline_key, node_id):
        self.calls.append(('pick', (org_id, user_id, pipeline_key, node_id)))
        return self.picks.get((org_id, user_id, pipeline_key, node_id))

    def set_pick(self, *, org_id, user_id, pipeline_key, node_id, row_id):
        self.calls.append(('set_pick', (org_id, user_id, pipeline_key, node_id, row_id)))
        if row_id not in self.rows:
            raise KeyError(row_id)
        self.picks[(org_id, user_id, pipeline_key, node_id)] = row_id


class _AdminKeyring(_Keyring):
    """A keyring a person can add to: ``create`` keeps the row and the secret it was handed."""

    def __init__(self) -> None:
        super().__init__()
        self.created: List[Dict[str, Any]] = []

    def create(self, org_id, scope_kind, scope_id, provider, name, secret, origin='', fields=None, scopes=()):
        row_id = f'new-{len(self.created) + 1}'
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
        ref = AccountRef(row_id, scope_kind, provider, name, origin, dict(fields or {}), ())
        self.rows[row_id] = (org_id, scope_kind, scope_id, ref)
        return SimpleNamespace(id=row_id)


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
    assert APIKEY not in text and PASSWORD not in text


# =============================================================================
# USABLE
# =============================================================================


@pytest.mark.asyncio
async def test_usable_lists_the_callers_own_home_team_and_org_credentials_with_their_owners(keyring):
    body = await _call(_conn(), 'rrext_credentials_usable', type='qdrant')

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
    body = await _call(
        _conn(), 'rrext_credentials_usable', type='qdrant', orgId='org-2', userId='user-2', teamId=OTHER_TEAM
    )

    assert [row['id'] for row in body['credentials']] == ['own', 'home-team', 'org-wide']
    assert [arguments for name, arguments in keyring.calls if name == 'usable'] == [
        {'org_id': ORG, 'user_id': USER, 'team_id': HOME, 'provider': 'qdrant'}
    ]


@pytest.mark.asyncio
async def test_usable_shows_an_owner_by_id_when_the_session_has_no_name_for_it(keyring):
    info = _info()
    info.displayName = ''
    info.organization['name'] = ''
    info.organization['teams'][0]['name'] = ''

    body = await _call(_conn(info), 'rrext_credentials_usable', type='qdrant')

    assert [row['scopeName'] for row in body['credentials']] == [USER, HOME, ORG]


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', [None, '', 'Qdrant', 'q drant', 'x' * 65, 7])
async def test_usable_refuses_what_is_no_credential_type(keyring, kind):
    with pytest.raises(TaskError) as refused:
        await _call(_conn(), 'rrext_credentials_usable', type=kind)

    assert refused.value.code == TaskError.INVALID_ARGUMENT
    assert refused.value.field == 'type'


@pytest.mark.asyncio
async def test_a_session_with_no_org_has_no_credentials(keyring):
    info = AccountInfo(userId=USER, displayName='Ada')

    with pytest.raises(PermissionError):
        await _call(_conn(info), 'rrext_credentials_usable', type='qdrant')
    assert keyring.calls == []


@pytest.mark.asyncio
async def test_a_server_with_no_keyring_says_so(keyring):
    set_keyring_backend(None)

    with pytest.raises(RuntimeError, match='no keyring'):
        await _call(_conn(), 'rrext_credentials_usable', type='qdrant')


# =============================================================================
# STATE AND PICK
# =============================================================================


@pytest.mark.asyncio
async def test_a_node_with_no_pick_is_missing(keyring):
    body = await _call(_conn(), 'rrext_credentials_state', projectId='docBrain', nodeId='qdrant_1', type='qdrant')

    assert body == {'nodeId': 'qdrant_1', 'type': 'qdrant', 'scopes': [], 'state': 'missing'}


@pytest.mark.asyncio
async def test_a_pick_is_kept_under_the_dev_runs_key_and_satisfies_the_node(keyring):
    conn = _conn()

    picked = await _call(
        conn, 'rrext_credentials_pick', projectId='docBrain', nodeId='qdrant_1', credentialId='org-wide'
    )
    state = await _call(conn, 'rrext_credentials_state', projectId='docBrain', nodeId='qdrant_1', type='qdrant')

    # The key the dev run of the pipeline reads its picks under (task_credentials.pipeline_key)
    assert dev_pipeline_key('docBrain') == 'dev:docBrain'
    assert keyring.picks == {(ORG, USER, 'dev:docBrain', 'qdrant_1'): 'org-wide'}
    assert picked == {'nodeId': 'qdrant_1', 'pickId': 'org-wide'}
    assert state == {'nodeId': 'qdrant_1', 'type': 'qdrant', 'pickId': 'org-wide', 'scopes': [], 'state': 'satisfied'}


@pytest.mark.asyncio
async def test_a_pick_the_caller_can_no_longer_use_is_missing_and_still_named(keyring):
    # Picked when it was theirs; the row has since moved out of their reach
    keyring.picks[(ORG, USER, 'dev:docBrain', 'qdrant_1')] = 'other-team'

    body = await _call(_conn(), 'rrext_credentials_state', projectId='docBrain', nodeId='qdrant_1', type='qdrant')

    assert body['state'] == 'missing'
    assert body['pickId'] == 'other-team'


@pytest.mark.asyncio
async def test_a_pick_of_another_type_does_not_satisfy_the_node(keyring):
    keyring.picks[(ORG, USER, 'dev:docBrain', 'qdrant_1')] = 'own-google'

    body = await _call(_conn(), 'rrext_credentials_state', projectId='docBrain', nodeId='qdrant_1', type='qdrant')

    assert body['state'] == 'missing'


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'row_id',
    [
        'other-org',  # another org's
        'own-other-org',  # the same person's own, in another org
        'someone-else',  # another person's
        'other-team',  # a team of theirs, but not their home team
        'gone',  # no such row
    ],
)
async def test_only_a_usable_credential_is_picked(keyring, row_id):
    with pytest.raises(PermissionError) as refused:
        await _call(_conn(), 'rrext_credentials_pick', projectId='docBrain', nodeId='qdrant_1', credentialId=row_id)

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
        await _call(_conn(), 'rrext_credentials_pick', projectId='docBrain', nodeId='qdrant_1', credentialId='own')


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
        await _call(_conn(), 'rrext_credentials_pick', **arguments)

    assert refused.value.field == field
    assert keyring.picks == {}


@pytest.mark.asyncio
async def test_picks_are_each_persons_own(keyring):
    await _call(_conn(), 'rrext_credentials_pick', projectId='docBrain', nodeId='qdrant_1', credentialId='org-wide')

    # Another person of the same org, same pipeline and node: nothing picked for them
    other = _info(user='user-2')
    body = await _call(_conn(other), 'rrext_credentials_state', projectId='docBrain', nodeId='qdrant_1', type='qdrant')

    assert body['state'] == 'missing'
    assert 'pickId' not in body


# =============================================================================
# CREATE
# =============================================================================


@pytest.mark.asyncio
async def test_create_seals_the_secret_fields_as_one_json_object_apart_from_the_fields(keyring):
    body = await _call(_conn(), 'rrext_credentials_create', **_create_args())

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
    body = await _call(conn, 'rrext_credentials_create', **_create_args(origin='https://q.example.com'))

    usable = await _call(conn, 'rrext_credentials_usable', type='qdrant')
    await _call(conn, 'rrext_credentials_pick', projectId='docBrain', nodeId='qdrant_1', credentialId=body['id'])

    assert body['origin'] == 'https://q.example.com'
    assert body['id'] in [row['id'] for row in usable['credentials']]
    assert keyring.picks[(ORG, USER, 'dev:docBrain', 'qdrant_1')] == body['id']


@pytest.mark.asyncio
async def test_a_team_credential_is_the_home_teams_and_needs_team_admin(keyring):
    member = _conn(_info(team_permissions=('task.control',)))
    with pytest.raises(PermissionError, match='team admin'):
        await _call(member, 'rrext_credentials_create', **_create_args(scope='team'))
    assert keyring.created == []

    admin = _conn(_info(team_permissions=('team.admin', 'task.control')))
    body = await _call(admin, 'rrext_credentials_create', **_create_args(scope='team'))

    assert (keyring.created[0]['scope_kind'], keyring.created[0]['scope_id']) == ('team', HOME)
    assert (body['scope'], body['scopeName']) == ('team', 'Builders')


@pytest.mark.asyncio
async def test_an_org_credential_is_the_callers_org_and_needs_org_admin(keyring):
    with pytest.raises(PermissionError, match='org admin'):
        await _call(_conn(), 'rrext_credentials_create', **_create_args(scope='org', orgId='org-2'))
    assert keyring.created == []

    admin = _conn(_info(org_permissions=('org.admin',)))
    body = await _call(admin, 'rrext_credentials_create', **_create_args(scope='org', orgId='org-2'))

    # The session's org, never the one the arguments name
    assert (keyring.created[0]['org_id'], keyring.created[0]['scope_id']) == (ORG, ORG)
    assert (body['scope'], body['scopeName']) == ('org', 'Acme')


@pytest.mark.asyncio
async def test_a_person_with_no_home_team_adds_no_team_credential(keyring):
    alone = _conn(_info(teams=[], org_permissions=('org.admin',)))

    with pytest.raises(PermissionError, match='no home team'):
        await _call(alone, 'rrext_credentials_create', **_create_args(scope='team'))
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
        await _call(_conn(), 'rrext_credentials_create', **_create_args(**over))

    assert refused.value.code == TaskError.INVALID_ARGUMENT
    assert refused.value.field == field
    assert keyring.created == []
    _no_secret(str(refused.value))


@pytest.mark.asyncio
async def test_a_credential_with_several_secret_fields_is_refused_before_any_keyring_holds_it(keyring):
    # The proxy places one key per request and refuses such a credential at every one
    args = _create_args(secretFields={'qdrant.apikey': APIKEY, 'qdrant.password': PASSWORD})

    with pytest.raises(TaskError, match='multi-field secrets are not supported by the proxy yet') as refused:
        await _call(_conn(), 'rrext_credentials_create', **args)

    assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, 'secretFields')
    assert keyring.created == []
    _no_secret(str(refused.value))


@pytest.mark.asyncio
async def test_a_field_both_secret_and_not_is_named_never_its_value(keyring):
    args = _create_args(fields={'qdrant.apikey': APIKEY}, secretFields={'qdrant.apikey': APIKEY})

    with pytest.raises(TaskError, match='qdrant.apikey') as refused:
        await _call(_conn(), 'rrext_credentials_create', **args)
    _no_secret(str(refused.value))


@pytest.mark.asyncio
async def test_a_keyring_no_one_can_add_to_refuses_create_and_serves_the_rest(keyring):
    read_only = _Keyring()
    read_only.rows = dict(keyring.rows)
    set_keyring_backend(read_only)

    with pytest.raises(RuntimeError, match='cannot add credentials'):
        await _call(_conn(), 'rrext_credentials_create', **_create_args())
    body = await _call(_conn(), 'rrext_credentials_usable', type='qdrant')

    assert [row['id'] for row in body['credentials']] == ['own', 'home-team', 'org-wide']


# =============================================================================
# TEST
# =============================================================================


@pytest.mark.asyncio
async def test_testing_a_usable_credential_says_it_is_not_available_yet(keyring):
    body = await _call(_conn(), 'rrext_credentials_test', credentialId='home-team')

    # No catalog test yet: `available` is False, so `ok` is no verdict on the credential
    assert body == {'ok': False, 'available': False, 'message': 'Testing is not available for qdrant yet'}


@pytest.mark.asyncio
@pytest.mark.parametrize('row_id', ['other-org', 'own-other-org', 'someone-else', 'other-team', 'gone'])
async def test_testing_a_credential_that_is_not_the_callers_is_refused(keyring, row_id):
    with pytest.raises(PermissionError) as refused:
        await _call(_conn(), 'rrext_credentials_test', credentialId=row_id)

    assert str(refused.value) == NOT_YOURS


# =============================================================================
# NO SECRET COMES BACK
# =============================================================================


@pytest.mark.asyncio
async def test_no_answer_holds_a_secret_and_no_command_reads_one(keyring):
    conn = _conn(_info(org_permissions=('org.admin',)))
    answers = []

    for scope in ('user', 'team', 'org'):
        created = await _call(conn, 'rrext_credentials_create', **_create_args(scope=scope, name=f'{scope}-store'))
        answers.append(created)
        answers.append(
            await _call(
                conn, 'rrext_credentials_pick', projectId='docBrain', nodeId=f'{scope}_1', credentialId=created['id']
            )
        )
        answers.append(await _call(conn, 'rrext_credentials_test', credentialId=created['id']))
        answers.append(
            await _call(conn, 'rrext_credentials_state', projectId='docBrain', nodeId=f'{scope}_1', type='qdrant')
        )
    answers.append(await _call(conn, 'rrext_credentials_usable', type='qdrant'))

    # _Keyring.secret fails the test when called; every answer is free of the secrets sent
    _no_secret(*answers)
    assert len(keyring.created) == 3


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
async def test_the_file_keyring_adds_lists_picks_and_seals_through_the_commands(file_keyring):
    conn = _conn()

    created = await _call(conn, 'rrext_credentials_create', **_create_args(origin='https://q.example.com'))
    usable = await _call(conn, 'rrext_credentials_usable', type='qdrant')
    await _call(conn, 'rrext_credentials_pick', projectId='docBrain', nodeId='qdrant_1', credentialId=created['id'])
    state = await _call(conn, 'rrext_credentials_state', projectId='docBrain', nodeId='qdrant_1', type='qdrant')

    assert usable == {'credentials': [created]}
    assert state['state'] == 'satisfied' and state['pickId'] == created['id']
    # Sealed as one JSON object: the form the proxy reads back
    assert secret_fields(file_keyring.secret(created['id'])) == {'qdrant.apikey': APIKEY}
    # Nothing in the clear on disk
    with open(file_keyring.path, encoding='utf-8') as f:
        _no_secret(f.read())

    # A person of another org sees none of it and picks none of it
    stranger = _conn(_info(org='org-2'))
    assert await _call(stranger, 'rrext_credentials_usable', type='qdrant') == {'credentials': []}
    with pytest.raises(PermissionError, match=NOT_YOURS):
        await _call(
            stranger, 'rrext_credentials_pick', projectId='docBrain', nodeId='qdrant_1', credentialId=created['id']
        )


# =============================================================================
# THE MIXIN
# =============================================================================


def test_credentials_commands_init_is_noop():
    """CredentialsCommands.__init__ accepts the standard args and does nothing."""
    instance = CredentialsCommands.__new__(CredentialsCommands)
    CredentialsCommands.__init__(instance, connection_id=1, server=None, transport=None)


@pytest.mark.parametrize('operation', ['usable', 'state', 'pick', 'create', 'test'])
def test_every_connection_serves_the_credentials_commands(operation):
    """TaskConn dispatches each rrext_credentials_* command to this mixin's handler."""
    from ai.modules.task.task_conn import TaskConn

    handler = f'on_rrext_credentials_{operation}'
    assert getattr(TaskConn, handler) is getattr(CredentialsCommands, handler)
