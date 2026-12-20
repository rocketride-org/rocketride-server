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
or team it trusts, so nothing crosses an org. A person chooses, per use, only
their own connections; a level's default is set only by whoever may change
that level. A credential is listed only to the people who can see
it, and changed or deleted only by those whose role create asks for; every
other case gets one refusal. Secret
fields reach the keyring as one JSON object, and no secret comes back in any
answer or error. Tests bypass the multi-mixin ``TaskConn`` and drive the mixin
with a fake keyring, then once with the OSS file keyring.
"""

from __future__ import annotations

import base64
import dataclasses
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Tuple

import pytest

from ai.account import account
from ai.account.models import AccountInfo
from ai.credentials.credential_types import CredentialTypes, credential_types, sending_fields
from ai.credentials import credentials_file
from ai.credentials.credentials_file import CredentialsFileError, FileKeyringBackend
from ai.credentials.keyring import (
    AccountRef,
    KeyringAdmin,
    ScopeEdit,
    keyring_backend,
    secret_fields,
    set_keyring_backend,
)
from ai.credentials.origins import KeyNotCarried
from ai.common.scopes import target_refusal
from ai.modules.task.commands import cmd_credentials
from ai.modules.task.commands.cmd_credentials import (
    NOT_YOURS,
    NOT_YOURS_TO_CHANGE,
    SESSION_CHANGED,
    CredentialsCommands,
)
from ai.modules.task.task_credentials import DEFAULT_KEY, CredentialDecl, NodeScopes, requirement
from ai.modules.task.types import SessionChanged, TaskError

ORG = 'org-1'
USER = 'user-1'
HOME = 'team-1'
OTHER_TEAM = 'team-2'

#: Every subcommand, in the order the refusal of an unknown one names them.
SUBCOMMANDS = (
    'context',
    'types',
    'overview',
    'use',
    'setDefault',
    'allow',
    'create',
    'test',
    'list',
    'get',
    'update',
    'delete',
)

#: The agent the tests choose for, as its run keys it: a pipeline USER sent, under their developer id and its project id.
AGENT = 'lovelace.docBrain'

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
    other_team_permissions: tuple = ('task.control',),
    teams: Optional[List[str]] = None,
) -> AccountInfo:
    """A session: a person in an org, a member of two teams, the first their home team (whose permissions ``team_permissions`` are)."""
    teams = [HOME, OTHER_TEAM] if teams is None else teams
    names = {HOME: 'Builders', OTHER_TEAM: 'Research'}
    permissions = {HOME: team_permissions}
    return AccountInfo(
        userId=user,
        displayName='Ada Lovelace',
        teamOrder=list(teams),
        organization={
            'id': org,
            'name': 'Acme',
            'permissions': list(org_permissions),
            'teams': [
                {'id': t, 'name': names.get(t, ''), 'permissions': list(permissions.get(t, other_team_permissions))}
                for t in teams
            ],
        },
    )


#: The roles the permission matrix runs as.
MEMBER = {}
TEAM_ADMIN = {'team_permissions': ('team.admin', 'task.control')}
OTHER_TEAM_ADMIN = {'other_team_permissions': ('team.admin', 'task.control')}
ORG_ADMIN = {'org_permissions': ('org.admin',)}


def _conn(info: Optional[AccountInfo] = None) -> CredentialsCommands:
    """The mixin alone, its session set, answering as the DAP base does, on a server that runs no egress proxy."""
    conn = CredentialsCommands.__new__(CredentialsCommands)
    CredentialsCommands.__init__(conn, 1, None, None)
    conn._account_info = _info() if info is None else info
    # TaskConn always sets its server (task_conn.py); this one runs no egress proxy, so a Test of a
    # type that has one answers that it cannot be run here. A test wanting a proxy sets its own (_tester_conn)
    conn._server = None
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

    It serves choosing only (no ``KeyringAdmin``). ``usable`` also answers a
    row of another type, which the server must leave out; ``secret`` fails
    the test, since no choosing subcommand reads one.
    """

    def __init__(self) -> None:
        self.rows: Dict[str, _Row] = {}
        self.choices: Dict[tuple, str] = {}
        self.needs: List[Dict[str, Any]] = []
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
            fields={'url': f'https://{row_id}.example.com'},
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
        return found + [AccountRef('row-x', 'org', 'elsewhere', 'stray', '', {}, ())]

    def secret(self, row_id):
        raise AssertionError('no command reads a secret: only the proxy does')

    def choice(self, *, org_id, owner_kind, owner_id, pipeline_key, node_id):
        self.calls.append(('choice', (org_id, owner_kind, owner_id, pipeline_key, node_id)))
        return self.choices.get((org_id, owner_kind, owner_id, pipeline_key, node_id))

    def set_choice(self, *, org_id, owner_kind, owner_id, pipeline_key, node_id, row_id):
        self.calls.append(('set_choice', (org_id, owner_kind, owner_id, pipeline_key, node_id, row_id)))
        key = (org_id, owner_kind, owner_id, pipeline_key, node_id)
        if row_id is None:
            self.choices.pop(key, None)
            return
        # A level chooses only its own active rows, as the protocol says a store checks
        row = self.rows.get(row_id)
        owned = row is not None and (row.org_id, row.scope_kind, row.scope_id) == (org_id, owner_kind, owner_id)
        if not owned or row.status != 'active':
            raise KeyError(row_id)
        self.choices[key] = row_id

    def choices_of(self, *, org_id, row_id, except_pipeline=''):
        self.calls.append(('choices_of', row_id))
        return sum(
            1
            for key, chosen in self.choices.items()
            if key[0] == org_id and chosen == row_id and not (except_pipeline and key[3] == except_pipeline)
        )

    def put_requirements(self, *, org_id, pipeline_key, nodes, recorded_by=None):
        raise AssertionError('no command records a requirement: a run and a validation do')

    def requirements(self, *, org_id, pipeline_key=None):
        self.calls.append(('requirements', (org_id, pipeline_key)))
        return [
            {key: value for key, value in need.items() if key != 'org_id'}
            for need in self.needs
            if need['org_id'] == org_id and pipeline_key in (None, need['pipeline_key'])
        ]

    def need(self, node_id: str, kind: str = 'qdrant', *, key: str = AGENT, org_id: str = ORG, **more: Any) -> None:
        """
        Record one node's requirement, as a run or a validation would have.

        AGENT's is recorded for USER, who sent it, unless ``recorded_by`` says who; any other key's for nobody.
        """
        recorder = USER if key == AGENT else None
        self.needs.append(
            {
                'org_id': org_id,
                'pipeline_key': key,
                'node_id': node_id,
                'type': kind,
                'scopes': [],
                'recorded_by': recorder,
                **more,
            }
        )

    def chosen(self) -> Dict[tuple, str]:
        """Every choice kept, as ``(owner kind, owner id, node id) -> row`` (all in ORG, for AGENT)."""
        return {(kind, owner, node): row for (_, kind, owner, _, node), row in self.choices.items()}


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
        self.added: List[Dict[str, Any]] = []
        self.deleted: List[Tuple[str, str]] = []
        self.secrets: Dict[str, str] = {}
        # Each update's T1 guard, by row (None for an update handed none)
        self.guards: List[Tuple[str, Any]] = []

    def secret(self, row_id):
        self.calls.append(('secret', row_id))
        row = self.rows.get(row_id)
        if row is None or row.status != 'active':
            raise KeyError(row_id)
        return self.secrets.get(row_id) or json.dumps({'apikey': APIKEY})

    def create(
        self, org_id, scope_kind, scope_id, provider, name, secret, origin='', fields=None, scopes=(), created_by=None
    ):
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
                'created_by': created_by,
            }
        )
        self.rows[row_id] = _Row(
            row_id,
            org_id,
            scope_kind,
            scope_id,
            provider,
            name,
            origin,
            dict(fields or {}),
            tuple(scopes),
            'active',
            ADDED,
            ADDED,
        )
        return SimpleNamespace(id=row_id)

    def update(
        self,
        row_id,
        *,
        org_id,
        name=None,
        secret=None,
        origin=None,
        fields=None,
        scopes=None,
        status=None,
        scope_edit=None,
        key_guard=None,
        row_check=None,
        secret_edit=None,
    ):
        given = {
            'name': name,
            'secret': secret,
            'origin': origin,
            'fields': fields,
            'scopes': scopes,
            'status': status,
            'scope_edit': scope_edit,
            'secret_edit': secret_edit,
        }
        self.updated.append({'row_id': row_id, 'org_id': org_id, **{k: v for k, v in given.items() if v is not None}})
        self.guards.append((row_id, key_guard))
        row = self.rows.get(row_id)
        if row is None or row.org_id != org_id:
            raise KeyError(row_id)
        if key_guard is not None:
            # As the protocol has it: against the row and key held now, before anything is written
            key_guard.check(row, bool(secret_fields(self.secrets.get(row_id) or json.dumps({'apikey': APIKEY}))))
            if secret_edit is not None and key_guard.moved(row):
                # As the protocol has it: an edit keeps the held fields, which would reach the moved place
                raise KeyNotCarried(key_guard.moved(row))
        if secret_edit is not None:
            # As the protocol has it: each given field replaces its own in the secret held now, the others kept
            held = secret_fields(self.secrets.get(row_id) or json.dumps({'apikey': APIKEY}))
            secret = json.dumps(secret_edit.apply(held))
        changes = {k: v for k, v in given.items() if v is not None and k not in ('secret', 'scope_edit', 'secret_edit')}
        if 'scopes' in changes:
            changes['scopes'] = tuple(changes['scopes'])
        if scope_edit is not None:
            # As the protocol has it: applied to the scopes held now, in this write
            changes['scopes'] = tuple(scope_edit.apply(row.scopes))
        row = dataclasses.replace(row, updated_at=ADDED + timedelta(hours=1), **changes)
        if row_check is not None:
            # As the protocol has it: the row this write would keep, and the secret it would hold, before anything
            # is written; a refusal writes nothing
            held = secret if secret is not None else (self.secrets.get(row_id) or json.dumps({'apikey': APIKEY}))
            row_check(row, lambda: secret_fields(held) or {})
        if secret is not None:
            self.secrets[row_id] = secret
        self.rows[row_id] = row
        return row

    def add_scopes(self, org_id, row_id, scopes, max_scopes=256):
        # As the protocol has it: merged with the scopes held now, stored first, the limit held in the write
        self.added.append({'row_id': row_id, 'org_id': org_id, 'scopes': list(scopes), 'max_scopes': max_scopes})
        row = self.rows.get(row_id)
        if row is None or row.org_id != org_id:
            raise KeyError(row_id)
        merged = tuple(dict.fromkeys([*row.scopes, *scopes]))
        if len(merged) > max_scopes:
            raise ValueError(f'a row allows at most {max_scopes} scopes')
        row = dataclasses.replace(row, scopes=merged, updated_at=ADDED + timedelta(hours=1))
        self.rows[row_id] = row
        return row

    def delete(self, row_id, *, org_id):
        self.deleted.append((row_id, org_id))
        row = self.rows.get(row_id)
        if row is None or row.org_id != org_id:
            raise KeyError(row_id)
        del self.rows[row_id]
        self.choices = {key: chosen for key, chosen in self.choices.items() if chosen != row_id}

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
        'fields': {'url': 'https://q.example.com'},
        'secretFields': {'apikey': APIKEY},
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
@pytest.mark.parametrize(
    'subcommand', [None, '', 'remove', 'LIST', 'list ', 'usable', 'state', 'pick', 7, {'name': 'list'}, ['list']]
)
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
    """The OSS keyring implements every call of KeyringAdmin; the choosing-only fake does not."""
    assert isinstance(FileKeyringBackend(str(tmp_path / 'credentials.json')), KeyringAdmin)
    assert isinstance(_AdminKeyring(), KeyringAdmin)
    assert not isinstance(_Keyring(), KeyringAdmin)


# =============================================================================
# THE CALLER
# =============================================================================


@pytest.mark.asyncio
@pytest.mark.parametrize('subcommand', SUBCOMMANDS)
async def test_a_session_with_no_org_has_no_credentials(keyring, subcommand):
    info = AccountInfo(userId=USER, displayName='Ada')

    with pytest.raises(PermissionError):
        await _call(_conn(info), subcommand, type='qdrant', credentialId='own', status='disabled')
    assert keyring.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize('subcommand', ['overview', 'list'])
async def test_a_server_with_no_keyring_says_so(keyring, subcommand):
    set_keyring_backend(None)

    with pytest.raises(RuntimeError, match='no keyring'):
        await _call(_conn(), subcommand)


# =============================================================================
# CONTEXT
# =============================================================================


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'role, administered, workspace_admin',
    [
        (MEMBER, [], False),
        (TEAM_ADMIN, [{'id': HOME, 'name': 'Builders'}], False),
        (OTHER_TEAM_ADMIN, [{'id': OTHER_TEAM, 'name': 'Research'}], False),
        # An org admin administers every team of their session
        (ORG_ADMIN, [{'id': HOME, 'name': 'Builders'}, {'id': OTHER_TEAM, 'name': 'Research'}], True),
    ],
    ids=['member', 'home team admin', 'admin of another team', 'org admin'],
)
async def test_context_says_who_the_caller_is_and_what_they_administer(keyring, role, administered, workspace_admin):
    body = await _call(_conn(_info(**role)), 'context', orgId='org-2', userId='user-2')

    assert body == {
        'user': {'id': USER, 'name': 'Ada Lovelace'},
        'homeTeam': {'id': HOME, 'name': 'Builders'},
        'teamsAdministered': administered,
        'workspace': {'id': ORG, 'name': 'Acme'},
        'workspaceAdmin': workspace_admin,
    }
    assert keyring.calls == []


@pytest.mark.asyncio
async def test_context_names_by_id_what_the_session_has_no_name_for_and_no_home_team_without_a_team(keyring):
    info = _info(teams=[])
    info.displayName = ''
    info.organization['name'] = ''

    body = await _call(_conn(info), 'context')

    assert body == {
        'user': {'id': USER, 'name': USER},
        'homeTeam': None,
        'teamsAdministered': [],
        'workspace': {'id': ORG, 'name': ORG},
        'workspaceAdmin': False,
    }


@pytest.mark.asyncio
async def test_the_home_team_is_the_first_of_the_persons_team_order(keyring):
    info = _info(**OTHER_TEAM_ADMIN)
    info.teamOrder = [OTHER_TEAM, HOME]

    body = await _call(_conn(info), 'context')

    assert body['homeTeam'] == {'id': OTHER_TEAM, 'name': 'Research'}


# =============================================================================
# TYPES
# =============================================================================


@pytest.mark.asyncio
async def test_types_lists_each_type_with_its_label_and_fields_and_never_where_its_key_goes(keyring):
    body = await _call(_conn(), 'types')

    by_type = {kind['type']: kind for kind in body['types']}
    qdrant = by_type['qdrant']
    assert set(qdrant) == {'type', 'label', 'description', 'fields', 'sendingFields', 'scopePatterns'}
    assert qdrant['label'] == 'Qdrant' and qdrant['description']
    # The fields an edit of which needs the key again, the very list update reads: every non-secret field but scopes
    assert qdrant['sendingFields'] == ['caCertificate', 'url']
    assert by_type['openai']['sendingFields'] == []
    assert by_type['postgres']['sendingFields'] == sorted(sending_fields(credential_types().get('postgres')))
    assert [field['path'] for field in qdrant['fields']] == ['url', 'apikey', 'scopes', 'caCertificate']
    assert [bool(field.get('secret')) for field in qdrant['fields']] == [False, True, False, False]
    assert 'openai' in by_type
    labels = [kind['label'].lower() for kind in body['types']]
    assert labels == sorted(labels)
    assert by_type['s3']['sendingFields'] == [
        'accessKeyId',
        'caCertificate',
        'endpoint',
        'region',
    ]
    # A type with a scopes field takes patterns there (the screens' "every bucket"); no other type carries the member
    assert by_type['qdrant']['scopePatterns'] is True and 'scopePatterns' not in by_type['openai']
    assert [kind['type'] for kind in body['types'] if 'scopePatterns' in kind] == [
        kind['type'] for kind in body['types'] if any(field.get('path') == 'scopes' for field in kind['fields'])
    ]
    # Where a credential is sent and what it may reach stay on the server
    # (no type's member: a description may well say "authentication")
    assert not [kind['type'] for kind in body['types'] if {'auth', 'allow', 'deny', 'origin'} & set(kind)]
    assert '$apikey' not in json.dumps(body)
    assert keyring.calls == []


# =============================================================================
# OVERVIEW
# =============================================================================


def _use(conn, credential_id: Any, node_id: str = 'qdrant_1', agent: str = AGENT):
    """Send ``use`` for one use: the caller's own connection, or None to clear."""
    return _call(conn, 'use', agentKey=agent, nodeId=node_id, credentialId=credential_id)


def _uses(body: Dict[str, Any]) -> Dict[Tuple[str, str], Dict[str, Any]]:
    """An overview's uses by ``(agentKey, nodeId)``."""
    return {(use['agentKey'], use['nodeId']): use for use in body['uses']}


def _option(row_id: str, scope: str, scope_id: str, scope_name: str, **rest: Any) -> Dict[str, Any]:
    """One option as ``overview`` answers it."""
    return {
        'credentialId': row_id,
        'name': row_id,
        'scope': scope,
        'scopeId': scope_id,
        'scopeName': scope_name,
        **rest,
    }


@pytest.mark.asyncio
async def test_overview_answers_the_context_the_connections_and_each_use_resolved_for_the_caller(keyring):
    keyring.need('qdrant_1', scopes=['docs'], title='Knowledge base', pipeline='Doc brain')
    keyring.need('llm_1', 'openai', pipeline='Doc brain')
    keyring.need('store_1', key='acme.search')
    keyring.need('mail_1', key='app:mail/digest', pipeline='Mail Digest', title='Summarize')
    # Another org's agent, and a row that names no node: neither is listed
    keyring.need('qdrant_9', org_id='org-2')
    keyring.needs.append({'org_id': ORG, 'pipeline_key': AGENT, 'node_id': '', 'type': 'qdrant'})

    body = await _call(_conn(), 'overview', orgId='org-2')

    # The context, exactly as context answers it
    assert set(body) == {'ctx', 'connections', 'uses'}
    assert body['ctx'] == await _call(_conn(), 'context')

    # Each use, by key then in the order recorded; "app" for an app's own pipe, "agent" for any other
    assert [(use['agentKey'], use['nodeId'], use['kind']) for use in body['uses']] == [
        ('acme.search', 'store_1', 'agent'),
        ('app:mail/digest', 'mail_1', 'app'),
        (AGENT, 'qdrant_1', 'agent'),
        (AGENT, 'llm_1', 'agent'),
    ]
    own = _option('own', 'user', USER, 'Ada Lovelace')
    assert _uses(body)[(AGENT, 'qdrant_1')] == {
        'agentKey': AGENT,
        'agentName': 'Doc brain',
        'kind': 'agent',
        'nodeId': 'qdrant_1',
        'nodeTitle': 'Knowledge base',
        'type': 'qdrant',
        'scopes': ['docs'],
        # The person's own default: their oldest usable qdrant connection
        'using': own,
        # The run's rule: the connection lists no collection "docs"
        'missing': ['docs'],
        'choice': None,
        'options': [
            {
                **_option('org-wide', 'org', ORG, 'Acme'),
                'selectable': False,
                'isDefault': True,
                'note': 'your connection is used',
                'canEdit': False,
            },
            {
                **_option('home-team', 'team', HOME, 'Builders'),
                'selectable': False,
                'isDefault': True,
                'note': 'your connection is used',
                'canEdit': False,
            },
            {**own, 'selectable': True, 'isDefault': True, 'canEdit': True},
        ],
    }
    # Nothing of the type anywhere: nothing used, nothing missing, nothing to offer
    llm = _uses(body)[(AGENT, 'llm_1')]
    assert (llm['using'], llm['missing'], llm['options'], llm['choice']) == (None, [], [], None)
    # No name and no title recorded: the key and the node's id
    store = _uses(body)[('acme.search', 'store_1')]
    assert (store['agentName'], store['nodeTitle']) == ('acme.search', 'store_1')
    assert _uses(body)[('app:mail/digest', 'mail_1')]['agentName'] == 'Mail Digest'

    # The connections: their own, their home team's and the workspace's, each with isDefault and usedBy
    by_id = {row['id']: row for row in body['connections']}
    assert list(by_id) == ['own-google', 'own', 'own-disabled', 'home-team', 'org-wide']
    assert {row_id: row['isDefault'] for row_id, row in by_id.items()} == {
        'own-google': True,
        'own': True,
        'own-disabled': False,
        'home-team': True,
        'org-wide': True,
    }
    # How many of the caller's uses resolve to each now: the three qdrant uses run on their own
    assert {row_id: row['usedBy'] for row_id, row in by_id.items()} == {
        'own-google': 0,
        'own': 3,
        'own-disabled': 0,
        'home-team': 0,
        'org-wide': 0,
    }
    _no_secret(body)


@pytest.mark.asyncio
@pytest.mark.parametrize('role', [OTHER_TEAM_ADMIN, ORG_ADMIN], ids=['admin of another team', 'org admin'])
async def test_overview_connections_are_never_another_teams_even_one_the_caller_administers(keyring, role):
    body = await _call(_conn(_info(**role)), 'overview')

    assert 'other-team' not in [row['id'] for row in body['connections']]
    # list, which manages connections, still shows it
    assert 'other-team' in _ids(await _call(_conn(_info(**role)), 'list'))


@pytest.mark.asyncio
async def test_overview_options_follow_the_ladder_notes_and_who_may_change_each(keyring):
    keyring.need('qdrant_1')
    keyring.add('own-2', ORG, 'user', USER)

    # An org admin with two own connections: both selectable, the oldest the default; the workspace's editable
    body = await _call(_conn(_info(**ORG_ADMIN)), 'overview')
    options = _uses(body)[(AGENT, 'qdrant_1')]['options']
    assert [(o['credentialId'], o['selectable'], o['isDefault'], o.get('note'), o['canEdit']) for o in options] == [
        ('org-wide', False, True, 'your connection is used', True),
        ('home-team', False, True, 'your connection is used', True),
        ('own', True, True, None, True),
        ('own-2', True, False, None, True),
    ]

    # With no connection of their own: the team's is used, so the workspace's line says so and the team's says nothing
    for row_id in ('own', 'own-2'):
        del keyring.rows[row_id]
    use = _uses(await _call(_conn(), 'overview'))[(AGENT, 'qdrant_1')]
    assert use['using']['credentialId'] == 'home-team'
    assert [(o['credentialId'], o.get('note'), o['canEdit']) for o in use['options']] == [
        ('org-wide', 'team connection is used', False),
        ('home-team', None, False),
    ]

    # With no home team either: the workspace's is used and says nothing
    use = _uses(await _call(_conn(_info(teams=[])), 'overview'))[(AGENT, 'qdrant_1')]
    assert use['using']['credentialId'] == 'org-wide'
    assert [(o['credentialId'], 'note' in o) for o in use['options']] == [('org-wide', False)]


@pytest.mark.asyncio
async def test_overview_using_is_the_callers_choice_and_missing_what_it_does_not_allow(keyring):
    keyring.need('qdrant_1', scopes=['docs', 'invoices'])
    keyring.add('own-2', ORG, 'user', USER)
    keyring.rows['own-2'] = dataclasses.replace(keyring.rows['own-2'], scopes=('docs',))
    keyring.choices[(ORG, 'user', USER, AGENT, 'qdrant_1')] = 'own-2'

    use = _uses(await _call(_conn(), 'overview'))[(AGENT, 'qdrant_1')]

    assert use['choice'] == 'own-2' and use['using']['credentialId'] == 'own-2'
    assert use['missing'] == ['invoices']

    # A choice a run cannot use is still the choice as stored, and the ladder goes on to the default
    keyring.rows['own-2'] = dataclasses.replace(keyring.rows['own-2'], status='disabled')
    use = _uses(await _call(_conn(), 'overview'))[(AGENT, 'qdrant_1')]
    assert use['choice'] == 'own-2' and use['using']['credentialId'] == 'own'


def _recorded(names: Tuple[str, ...] = (), targets: Tuple[str, ...] = (), per_call: bool = False) -> List[str]:
    """A node's scopes as a run or a validation records them (``task_credentials.requirement``)."""
    scopes = NodeScopes(names, targets, per_call)
    return requirement('node_1', CredentialDecl('qdrant'), scopes, '', '')['scopes']


@pytest.mark.asyncio
async def test_overview_missing_reads_a_login_types_tiers_and_a_per_call_nodes_mark_as_the_run_does(keyring):
    keyring.add('db', ORG, 'user', USER, provider='postgres')
    keyring.rows['db'] = dataclasses.replace(keyring.rows['db'], scopes=('read', '*'))
    keyring.need('db_1', 'postgres', scopes=_recorded(('read', 'write'), ('hr',)))
    keyring.need('bucket_1', scopes=_recorded(per_call=True))

    uses = _uses(await _call(_conn(), 'overview'))

    # A tier is a name: the pattern "*" lists every database, never the tier "write"
    assert uses[(AGENT, 'db_1')]['missing'] == ['write']
    assert uses[(AGENT, 'db_1')]['scopes'] == ['read', 'write', 'hr']
    # A per-call node whose connection lists no target: its own mark
    assert uses[(AGENT, 'bucket_1')]['missing'] == ['/per-call']


@pytest.mark.asyncio
async def test_overview_missing_keeps_a_fixed_name_apart_from_a_target_as_the_run_does(keyring):
    """A node declaring ``['read', {'field': 'collection'}]``: "read" is a fixed name, "docs" a target."""
    keyring.rows['own'] = dataclasses.replace(keyring.rows['own'], scopes=('*',))
    keyring.need('qdrant_1', scopes=_recorded(('read',), ('docs',)))
    keyring.need('qdrant_2', scopes=_recorded(('read',), ('docs',), per_call=True))

    uses = _uses(await _call(_conn(), 'overview'))

    # The pattern "*" lists every collection, never the fixed name "read": the run refuses it, so the use shows it
    assert uses[(AGENT, 'qdrant_1')]['missing'] == ['read']
    assert uses[(AGENT, 'qdrant_1')]['scopes'] == ['read', 'docs']
    # A per-call node's target read from another field is a target too
    assert uses[(AGENT, 'qdrant_2')]['missing'] == ['read']
    assert uses[(AGENT, 'qdrant_2')]['scopes'] == ['read', 'docs', '/per-call']


@pytest.mark.asyncio
@pytest.mark.parametrize('role', [MEMBER, TEAM_ADMIN, ORG_ADMIN], ids=['member', 'team admin', 'org admin'])
async def test_overview_shows_a_persons_rows_to_that_person_alone_and_rows_recorded_for_nobody_to_the_org(
    keyring, role
):
    keyring.need('qdrant_1', pipeline='Mine')
    # The same key sent by a colleague too, and their own sent pipeline
    keyring.need('qdrant_1', recorded_by='user-2', scopes=['theirs'], pipeline='Theirs')
    keyring.need('qdrant_2', key='lovelace.theirWork', recorded_by='user-2')
    # A published agent's rows, recorded for nobody, are everyone's in the org; the colleague's copy of it they sent
    # is theirs alone, under the same key
    keyring.need('store_1', key='acme.search')
    keyring.need('mail_1', key='acme.search', recorded_by='user-2', pipeline='Their copy')

    mine = await _call(_conn(_info(**role)), 'overview')
    theirs = await _call(_conn(_info(user='user-2', **role)), 'overview')
    third = await _call(_conn(_info(user='user-3', **role)), 'overview')

    # Whatever the role: an admin is shown no more of another person's sent work than a member
    assert [(use['agentKey'], use['nodeId'], use['agentName'], use['scopes']) for use in mine['uses']] == [
        ('acme.search', 'store_1', 'acme.search', []),
        (AGENT, 'qdrant_1', 'Mine', []),
    ]
    # The sender's own rows of a key first, then the org's: a node once, its name the sender's copy's
    assert [(use['agentKey'], use['nodeId'], use['agentName'], use['scopes']) for use in theirs['uses']] == [
        ('acme.search', 'mail_1', 'Their copy', []),
        ('acme.search', 'store_1', 'Their copy', []),
        (AGENT, 'qdrant_1', 'Theirs', ['theirs']),
        ('lovelace.theirWork', 'qdrant_2', 'lovelace.theirWork', []),
    ]
    assert [(use['agentKey'], use['nodeId']) for use in third['uses']] == [('acme.search', 'store_1')]


@pytest.mark.asyncio
async def test_overview_lists_a_node_its_sender_recorded_too_as_the_senders_and_use_takes_its_type(keyring):
    """A person who sent an edited copy of a published agent sees the node as their copy needs it, and may choose for it."""
    # The org's row first, as a store answers it, then the person's own of the same node, another type
    keyring.need('store_1', key='acme.search', scopes=['docs'])
    keyring.need('store_1', 'openai', key='acme.search', recorded_by=USER)
    keyring.add('own-openai', ORG, 'user', USER, provider='openai')
    keyring.add('own-openai-2', ORG, 'user', USER, provider='openai')

    uses = _uses(await _call(_conn(), 'overview'))
    assert [(key, uses[key]['type']) for key in uses] == [(('acme.search', 'store_1'), 'openai')]

    # A connection of the type the person's own row records is theirs to choose, whatever the org's row says
    try:
        answer = await _use(_conn(), 'own-openai-2', node_id='store_1', agent='acme.search')
    except PermissionError as refused:
        answer = str(refused)
    assert answer == {'agentKey': 'acme.search', 'nodeId': 'store_1', 'choice': 'own-openai-2'}


@pytest.mark.asyncio
async def test_the_reserved_default_key_is_never_an_agent_or_a_use(keyring):
    # Rows under the reserved key, however they came to be: never listed
    keyring.need('qdrant', key=DEFAULT_KEY, recorded_by=None)
    keyring.need('qdrant_1')

    body = await _call(_conn(), 'overview')

    assert [use['agentKey'] for use in body['uses']] == [AGENT]
    # Nor can a person choose under it
    with pytest.raises(TaskError) as refused:
        await _use(_conn(), 'own', node_id='qdrant', agent=DEFAULT_KEY)
    assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, 'agentKey')
    assert not [call for call in keyring.calls if call[0] == 'set_choice']


@pytest.mark.asyncio
async def test_overview_serves_a_keyring_no_one_can_manage_with_no_connections(keyring):
    ring = _Keyring()
    ring.add('own', ORG, 'user', USER)
    ring.need('qdrant_1')
    set_keyring_backend(ring)

    body = await _call(_conn(), 'overview')

    assert body['connections'] == []
    assert _uses(body)[(AGENT, 'qdrant_1')]['using']['credentialId'] == 'own'


@pytest.mark.asyncio
async def test_overview_names_one_default_in_its_options_and_its_connections_when_it_moves_meanwhile(keyring):
    keyring.need('qdrant_1')
    keyring.add('own-2', ORG, 'user', USER)
    listed = keyring.list

    def default_moved_meanwhile(**arguments):
        # Another request makes own-2 the person's default after the use's ladder was read
        keyring.choices[(ORG, 'user', USER, DEFAULT_KEY, 'qdrant')] = 'own-2'
        return listed(**arguments)

    keyring.list = default_moved_meanwhile

    body = await _call(_conn(), 'overview')

    options = {o['credentialId']: o['isDefault'] for o in _uses(body)[(AGENT, 'qdrant_1')]['options']}
    connections = {row['id']: row['isDefault'] for row in body['connections']}
    assert (options['own'], options['own-2']) == (True, False)
    assert (connections['own'], connections['own-2']) == (True, False)
    # A level no use's ladder read is still read on its own
    assert connections['own-google'] is True


@pytest.mark.asyncio
async def test_overview_never_flags_a_connection_it_shows_unusable_as_the_default(keyring):
    keyring.need('qdrant_1')
    keyring.add('own-2', ORG, 'user', USER)
    listed = keyring.list

    def default_disabled_meanwhile(**arguments):
        # Another request disables "own", the person's default, after the use's ladder was read (once)
        if keyring.rows['own'].status == 'active' and not getattr(keyring, 'disabled_once', False):
            keyring.disabled_once = True
            keyring.rows['own'] = dataclasses.replace(keyring.rows['own'], status='disabled')
        return listed(**arguments)

    keyring.list = default_disabled_meanwhile

    body = await _call(_conn(), 'overview')

    connections = {row['id']: (row['status'], row['isDefault']) for row in body['connections']}
    use = _uses(body)[(AGENT, 'qdrant_1')]
    options = {o['credentialId']: o['isDefault'] for o in use['options']}
    # One reply, one moment: "own" shown disabled is no default; "own-2", the usable one, is, wherever it is named
    assert (connections['own'], connections['own-2']) == (('disabled', False), ('active', True))
    assert use['using']['credentialId'] == 'own-2'
    assert options == {'org-wide': True, 'home-team': True, 'own-2': True}


@pytest.mark.asyncio
async def test_overview_flags_no_connection_it_shows_unusable_even_while_the_keyring_keeps_changing(keyring):
    keyring.need('qdrant_1')
    keyring.add('own-2', ORG, 'user', USER)
    listed = keyring.list

    def flips(**arguments):
        # Every listing finds "own" disabled, and every ladder read after it finds it active again
        if arguments.get('scope_kind') == 'user':
            keyring.rows['own'] = dataclasses.replace(keyring.rows['own'], status='disabled')
            found = listed(**arguments)
            keyring.rows['own'] = dataclasses.replace(keyring.rows['own'], status='active')
            return found
        return listed(**arguments)

    keyring.list = flips

    body = await _call(_conn(), 'overview')

    connections = {row['id']: (row['status'], row['isDefault']) for row in body['connections']}
    assert connections['own'] == ('disabled', False)


@pytest.mark.asyncio
async def test_overview_is_refused_when_the_session_changes_while_the_keyring_is_read(keyring):
    keyring.need('qdrant_1')
    conn = _conn()
    original = keyring.requirements

    def home_team_changed(**arguments):
        # A refresh of the same person that moves them out of their home team
        conn._account_info = _info(teams=[OTHER_TEAM])
        return original(**arguments)

    keyring.requirements = home_team_changed

    with pytest.raises(SessionChanged):
        await _call(conn, 'overview')


# =============================================================================
# USE
# =============================================================================


@pytest.mark.asyncio
async def test_a_person_chooses_their_own_connection_for_a_use_and_clears_it(keyring):
    keyring.need('qdrant_1')
    keyring.add('own-2', ORG, 'user', USER)
    conn = _conn()

    chosen = await _use(conn, 'own-2')

    assert chosen == {'agentKey': AGENT, 'nodeId': 'qdrant_1', 'choice': 'own-2'}
    # Kept for the session's person and org, under the key the agent's run reads
    assert keyring.choices == {(ORG, 'user', USER, AGENT, 'qdrant_1'): 'own-2'}
    assert _uses(await _call(conn, 'overview'))[(AGENT, 'qdrant_1')]['using']['credentialId'] == 'own-2'

    cleared = await _use(conn, None)
    assert cleared['choice'] is None and keyring.choices == {}


@pytest.mark.asyncio
async def test_choosing_the_current_default_stores_nothing_and_clears_a_stored_choice(keyring):
    keyring.need('qdrant_1')
    keyring.add('own-2', ORG, 'user', USER)
    conn = _conn()
    await _use(conn, 'own-2')

    # "own" is the caller's default (their oldest): choosing it clears the stored choice
    answer = await _use(conn, 'own')

    assert answer['choice'] is None
    assert keyring.choices == {}
    assert _uses(await _call(conn, 'overview'))[(AGENT, 'qdrant_1')]['using']['credentialId'] == 'own'


@pytest.mark.asyncio
async def test_choosing_the_default_disabled_meanwhile_is_refused_and_keeps_the_earlier_choice(keyring):
    keyring.need('qdrant_1')
    keyring.add('own-2', ORG, 'user', USER)
    conn = _conn()
    await _use(conn, 'own-2')
    original = keyring.set_choice

    def disabled_meanwhile(**arguments):
        keyring.rows['own'] = dataclasses.replace(keyring.rows['own'], status='disabled')
        return original(**arguments)

    keyring.set_choice = disabled_meanwhile

    with pytest.raises(PermissionError, match=NOT_YOURS):
        await _use(conn, 'own')
    assert keyring.choices == {(ORG, 'user', USER, AGENT, 'qdrant_1'): 'own-2'}


@pytest.mark.asyncio
async def test_choosing_the_default_is_kept_when_the_default_moves_meanwhile(keyring):
    keyring.need('qdrant_1')
    keyring.add('own-2', ORG, 'user', USER)
    original = keyring.set_choice

    def default_moved_meanwhile(**arguments):
        # Another request makes own-2 the person's default before this write
        keyring.choices[(ORG, 'user', USER, DEFAULT_KEY, 'qdrant')] = 'own-2'
        return original(**arguments)

    keyring.set_choice = default_moved_meanwhile

    answer = await _use(_conn(), 'own')

    # No longer the default: kept, so the use still runs on the connection chosen
    assert answer['choice'] == 'own'
    assert keyring.choices[(ORG, 'user', USER, AGENT, 'qdrant_1')] == 'own'


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'row_id',
    # Their team's, their org's, another person's, their own of another org, their own disabled, none at all
    ['home-team', 'org-wide', 'someone-else', 'own-other-org', 'own-disabled', 'gone'],
)
async def test_use_takes_only_the_callers_own_active_connection(keyring, row_id):
    keyring.need('qdrant_1')

    with pytest.raises(PermissionError) as refused:
        await _use(_conn(_info(**ORG_ADMIN)), row_id)

    # One message for all of them: nothing tells another org's row from a missing one
    assert str(refused.value) == NOT_YOURS
    assert keyring.choices == {}
    assert not [call for call in keyring.calls if call[0] == 'set_choice']


@pytest.mark.asyncio
async def test_use_checks_the_type_of_a_recorded_use_and_takes_one_not_recorded_yet(keyring):
    keyring.need('qdrant_1')

    # Recorded as a qdrant use: their own google connection is refused
    with pytest.raises(PermissionError, match=NOT_YOURS):
        await _use(_conn(), 'own-google')
    assert keyring.choices == {}

    # A use not recorded yet (a fresh key, before its first run): their own of any type, kept; its run checks it.
    # A second google connection, so the one chosen is not the person's default (which would store nothing)
    keyring.add('own-google-2', ORG, 'user', USER, provider='google')
    answer = await _use(_conn(), 'own-google-2', node_id='unrecorded_1', agent='lovelace.fresh')
    assert answer == {'agentKey': 'lovelace.fresh', 'nodeId': 'unrecorded_1', 'choice': 'own-google-2'}
    assert keyring.choices == {(ORG, 'user', USER, 'lovelace.fresh', 'unrecorded_1'): 'own-google-2'}
    # Still only their own, active: another person's or a team's is refused there too
    for row_id in ('someone-else', 'home-team', 'own-disabled'):
        with pytest.raises(PermissionError, match=NOT_YOURS):
            await _use(_conn(), row_id, node_id='unrecorded_1', agent='lovelace.fresh')


@pytest.mark.asyncio
async def test_use_checks_a_type_against_the_requirement_the_caller_is_shown(keyring):
    # A colleague recorded the same node of their sent copy as an openai one: not this person's requirement
    keyring.need('qdrant_1', 'openai', recorded_by='user-2')
    keyring.need('qdrant_1')
    keyring.add('own-2', ORG, 'user', USER)

    assert (await _use(_conn(), 'own-2'))['choice'] == 'own-2'


@pytest.mark.asyncio
async def test_a_connection_that_goes_between_the_check_and_the_write_is_refused(keyring):
    keyring.need('qdrant_1')
    keyring.add('own-2', ORG, 'user', USER)
    original = keyring.set_choice

    def deleted_meanwhile(**arguments):
        del keyring.rows[arguments['row_id']]
        return original(**arguments)

    keyring.set_choice = deleted_meanwhile

    with pytest.raises(PermissionError, match=NOT_YOURS):
        await _use(_conn(), 'own-2')
    assert keyring.choices == {}


@pytest.mark.asyncio
async def test_a_use_is_refused_when_the_session_changes_while_the_keyring_is_read(keyring):
    keyring.need('qdrant_1')
    keyring.add('own-2', ORG, 'user', USER)
    conn = _conn()
    original = keyring.get

    def signed_in_again(row_id):
        conn._account_info = _info(user='user-2')
        return original(row_id)

    keyring.get = signed_in_again

    with pytest.raises(SessionChanged):
        await _use(conn, 'own-2')
    assert keyring.choices == {}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'arguments, field',
    [
        ({'agentKey': '', 'nodeId': 'qdrant_1', 'credentialId': 'own'}, 'agentKey'),
        ({'agentKey': 'lovelace.doc\nBrain', 'nodeId': 'qdrant_1', 'credentialId': 'own'}, 'agentKey'),
        ({'nodeId': 'qdrant_1', 'credentialId': 'own'}, 'agentKey'),
        ({'agentKey': DEFAULT_KEY, 'nodeId': 'qdrant', 'credentialId': 'own'}, 'agentKey'),
        ({'agentKey': AGENT, 'nodeId': 'qdrant 1', 'credentialId': 'own'}, 'nodeId'),
        # A use names its connection, null to clear: left out is no change
        ({'agentKey': AGENT, 'nodeId': 'qdrant_1'}, 'credentialId'),
        ({'agentKey': AGENT, 'nodeId': 'qdrant_1', 'credentialId': ''}, 'credentialId'),
        ({'agentKey': AGENT, 'nodeId': 'qdrant_1', 'credentialId': 7}, 'credentialId'),
        # Longer than the tightest keyring keeps (the SaaS store's columns)
        ({'agentKey': 'a' * 256, 'nodeId': 'qdrant_1', 'credentialId': 'own'}, 'agentKey'),
        ({'agentKey': AGENT, 'nodeId': 'n' * 129, 'credentialId': 'own'}, 'nodeId'),
    ],
)
async def test_use_names_an_agent_a_node_and_a_connection_or_null(keyring, arguments, field):
    with pytest.raises(TaskError) as refused:
        await _call(_conn(), 'use', **arguments)

    assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, field)
    assert keyring.calls == [] and keyring.choices == {}


@pytest.mark.asyncio
async def test_choices_are_each_persons_own(keyring):
    keyring.need('qdrant_1')
    keyring.add('own-2', ORG, 'user', USER)
    await _use(_conn(), 'own-2')

    # Another person of the same org, same agent and node (which they recorded too): nothing chosen for them
    keyring.need('qdrant_1', recorded_by='user-2')
    use = _uses(await _call(_conn(_info(user='user-2')), 'overview'))[(AGENT, 'qdrant_1')]
    # Their own default, never the first person's choice
    assert use['choice'] is None and use['using']['credentialId'] == 'someone-else'


# =============================================================================
# SET DEFAULT
# =============================================================================


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'row_id, role, allowed',
    [
        ('own', MEMBER, True),
        ('home-team', MEMBER, False),
        ('home-team', TEAM_ADMIN, True),
        ('other-team', OTHER_TEAM_ADMIN, True),
        ('other-team', TEAM_ADMIN, False),
        ('org-wide', TEAM_ADMIN, False),
        ('org-wide', ORG_ADMIN, True),
        ('someone-else', ORG_ADMIN, False),
        ('other-org', ORG_ADMIN, False),
    ],
)
async def test_who_may_set_a_levels_default(keyring, row_id, role, allowed):
    keyring.add(f'{row_id}-2', *dataclasses.astuple(keyring.rows[row_id])[1:4])
    second = f'{row_id}-2'
    if not allowed:
        with pytest.raises(PermissionError) as refused:
            await _call(_conn(_info(**role)), 'setDefault', credentialId=second)
        assert str(refused.value) == NOT_YOURS_TO_CHANGE
        assert not [call for call in keyring.calls if call[0] == 'set_choice']
        return

    body = await _call(_conn(_info(**role)), 'setDefault', credentialId=second)

    row = keyring.rows[second]
    # Kept as the level's choice under the reserved key, the type as its node id
    assert keyring.choices == {(ORG, row.scope_kind, row.scope_id, DEFAULT_KEY, 'qdrant'): second}
    assert body['id'] == second and body['isDefault'] is True and body['canEdit'] is True
    # The level's older one is no longer its default
    listed = {row['id']: row['isDefault'] for row in (await _call(_conn(_info(**role)), 'list'))['credentials']}
    assert (listed[row_id], listed[second]) == (False, True)


@pytest.mark.asyncio
async def test_a_connection_that_is_not_active_is_no_default(keyring):
    with pytest.raises(TaskError) as refused:
        await _call(_conn(), 'setDefault', credentialId='own-disabled')

    assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, 'credentialId')
    assert keyring.choices == {}


@pytest.mark.asyncio
async def test_a_default_is_no_use_and_is_never_counted_as_one(keyring):
    keyring.need('qdrant_1')
    keyring.add('own-2', ORG, 'user', USER)
    await _call(_conn(), 'setDefault', credentialId='own-2')

    listed = {row['id']: row for row in (await _call(_conn(), 'list'))['credentials']}
    assert (listed['own-2']['usedBy'], listed['own-2']['isDefault']) == (0, True)
    single = await _call(_conn(), 'get', credentialId='own-2')
    assert (single['usedBy'], single['isDefault']) == (0, True)

    # Its uses run on it now: the overview counts those, never the default row
    by_id = {row['id']: row['usedBy'] for row in (await _call(_conn(), 'overview'))['connections']}
    assert (by_id['own-2'], by_id['own']) == (1, 0)


@pytest.mark.asyncio
async def test_a_set_default_leaves_one_receipt(keyring, monkeypatch):
    entries: List[Tuple[str, Any]] = []

    async def audit(user_id, source, reason, request_data=None, response_data=None, org_id=None):
        entries.append((reason, request_data))

    monkeypatch.setattr(account, 'audit', audit)

    await _call(_conn(), 'setDefault', credentialId='own')

    assert entries == [
        ('credentials_set_default', {'credentialId': 'own', 'type': 'qdrant', 'scope': 'user', 'scopeId': USER})
    ]


# =============================================================================
# ALLOW
# =============================================================================


@pytest.mark.asyncio
async def test_allow_adds_scopes_to_what_a_connection_allows_and_removes_none(keyring):
    keyring.rows['own'] = dataclasses.replace(keyring.rows['own'], scopes=('docs',))

    body = await _call(
        _conn(), 'allow', credentialId='own', scopes=['My Collection', 'docs', 'invoices'], orgId='org-2'
    )

    # One keyring write that adds them to what it holds then, in the caller's org, never update's replace
    assert keyring.added == [
        {'row_id': 'own', 'org_id': ORG, 'scopes': ['My Collection', 'docs', 'invoices'], 'max_scopes': 256}
    ]
    assert keyring.updated == []
    assert body['scopes'] == ['docs', 'My Collection', 'invoices'] and body['id'] == 'own' and body['canEdit'] is True
    # The form reads them back where it sent them
    assert body['fields']['scopes'] == body['scopes']
    _no_secret(body)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'row_id, role, allowed',
    [
        ('own', MEMBER, True),
        ('home-team', MEMBER, False),
        ('home-team', TEAM_ADMIN, True),
        ('other-team', TEAM_ADMIN, False),
        ('other-team', OTHER_TEAM_ADMIN, True),
        ('org-wide', TEAM_ADMIN, False),
        ('org-wide', ORG_ADMIN, True),
        ('someone-else', ORG_ADMIN, False),
        ('other-org', ORG_ADMIN, False),
        ('gone', ORG_ADMIN, False),
    ],
)
async def test_who_may_allow_more_on_a_connection(keyring, row_id, role, allowed):
    conn = _conn(_info(**role))

    if allowed:
        await _call(conn, 'allow', credentialId=row_id, scopes=['docs'])
        assert [call['row_id'] for call in keyring.added] == [row_id]
        return

    with pytest.raises(PermissionError) as refused:
        await _call(conn, 'allow', credentialId=row_id, scopes=['docs'])
    assert str(refused.value) == NOT_YOURS_TO_CHANGE
    assert keyring.added == []


@pytest.mark.asyncio
async def test_a_connection_whose_type_holds_no_scopes_has_none_to_add_to(keyring):
    with pytest.raises(TaskError) as refused:
        await _call(_conn(), 'allow', credentialId='own-google', scopes=['docs'])

    assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, 'credentialId')
    assert keyring.updated == [] and keyring.added == []


@pytest.mark.asyncio
@pytest.mark.parametrize('scopes', [None, [], 'docs', [''], ['a\nb'], ['x' * 257], [7], {'docs': True}])
@pytest.mark.parametrize('row_id', ['own', 'other-org'])
async def test_allow_refuses_malformed_scopes_alike_for_every_id(keyring, scopes, row_id):
    with pytest.raises(TaskError) as refused:
        await _call(_conn(), 'allow', credentialId=row_id, scopes=scopes)

    assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, 'scopes')
    assert keyring.calls == [] and keyring.updated == [] and keyring.added == []


@pytest.mark.asyncio
async def test_allow_is_refused_when_the_session_changes_while_the_keyring_is_read(keyring):
    conn = _conn(_info(**TEAM_ADMIN))
    original = keyring.list

    def signed_in_again(**arguments):
        conn._account_info = _info(user='user-2', **TEAM_ADMIN)
        return original(**arguments)

    keyring.list = signed_in_again

    with pytest.raises(PermissionError, match=NOT_YOURS_TO_CHANGE):
        await _call(conn, 'allow', credentialId='home-team', scopes=['docs'])
    assert keyring.updated == [] and keyring.added == []


@pytest.mark.asyncio
async def test_allow_keeps_a_connection_within_the_scopes_update_takes(keyring):
    """What ``list`` answers can always be sent back to ``update``: ``allow`` never grows a list past 256."""
    held = tuple(f'collection-{n}' for n in range(250))
    keyring.rows['own'] = dataclasses.replace(keyring.rows['own'], scopes=held)

    # Past the limit: the whole request is refused, and the connection keeps what it allowed
    with pytest.raises(TaskError) as refused:
        await _call(_conn(), 'allow', credentialId='own', scopes=[f'more-{n}' for n in range(7)])
    assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, 'scopes')
    assert keyring.updated == [] and keyring.added == [] and keyring.rows['own'].scopes == held

    # Up to it, and names it already allows count once
    body = await _call(_conn(), 'allow', credentialId='own', scopes=['collection-0', *[f'more-{n}' for n in range(6)]])
    assert len(body['scopes']) == 256

    # The list it answers is one update takes whole
    await _call(_conn(), 'update', credentialId='own', fields={**body['fields']})
    assert keyring.rows['own'].scopes == tuple(body['scopes'])

    # Full, a name it already allows is no change to refuse
    assert len((await _call(_conn(), 'allow', credentialId='own', scopes=['more-0']))['scopes']) == 256


# =============================================================================
# RECEIPTS
# =============================================================================


@pytest.mark.asyncio
async def test_each_change_leaves_one_receipt_of_ids_and_names_never_a_value(keyring, monkeypatch):
    """R76: create, update, allow, use and delete each write one audit entry; a refused one writes none."""
    entries: List[Dict[str, Any]] = []

    async def audit(user_id, source, reason, request_data=None, response_data=None, org_id=None):
        entries.append({'user': user_id, 'source': source, 'reason': reason, 'data': request_data, 'org': org_id})

    monkeypatch.setattr(account, 'audit', audit)
    keyring.need('qdrant_1')

    # Step 1: one change of each kind, by the same person
    created = await _call(_conn(), 'create', **_create_args())
    await _call(
        _conn(),
        'update',
        credentialId='own',
        name='renamed-vectors',
        fields={'url': 'https://q2.example.com', 'scopes': ['docs']},
        secretFields={'apikey': ROTATED},
        destination={'url': 'https://q2.example.com'},
    )
    await _call(_conn(), 'allow', credentialId='own', scopes=['invoices'])
    await _use(_conn(), created['id'])
    await _call(_conn(), 'delete', credentialId=created['id'])

    # Step 2: one entry each, in order, as the person in their org
    assert [entry['reason'] for entry in entries] == [
        'credentials_create',
        'credentials_update',
        'credentials_allow',
        'credentials_use',
        'credentials_delete',
    ]
    assert {(entry['user'], entry['source'], entry['org']) for entry in entries} == {(USER, 'credentials', ORG)}
    create, update, allow, use, delete = (entry['data'] for entry in entries)
    assert create == {
        'credentialId': created['id'],
        'type': 'qdrant',
        'scope': 'user',
        'scopeId': USER,
        'fields': ['url'],
        'secretFields': ['apikey'],
        'scopes': [],
    }
    assert update == {
        'credentialId': 'own',
        'type': 'qdrant',
        'changed': ['name', 'fields', 'secretFields'],
        'fields': ['url'],
        'secretFields': ['apikey'],
        'moved': ['url'],
        'scopes': ['docs'],
    }
    assert allow == {'credentialId': 'own', 'type': 'qdrant', 'scopes': ['invoices']}
    assert use == {'agentKey': AGENT, 'nodeId': 'qdrant_1', 'credentialId': created['id'], 'choice': created['id']}
    assert delete == {'credentialId': created['id'], 'type': 'qdrant', 'scope': 'user'}

    # Step 3: no secret, no name a person gave and no field's value
    text = json.dumps(entries)
    for value in (APIKEY, ROTATED, 'prod-vectors', 'renamed-vectors', 'q.example.com', 'q2.example.com'):
        assert value not in text

    # Step 4: a refused change records nothing
    entries.clear()
    with pytest.raises(PermissionError):
        await _call(_conn(), 'delete', credentialId='someone-else')
    with pytest.raises(PermissionError):
        await _call(_conn(), 'allow', credentialId='other-team', scopes=['docs'])
    assert entries == []


@pytest.mark.asyncio
async def test_a_write_that_stood_leaves_its_receipt_when_a_later_step_fails(keyring, monkeypatch):
    """The entry follows the keyring's write, before a read-back can fail."""
    entries: List[str] = []

    async def audit(user_id, source, reason, request_data=None, response_data=None, org_id=None):
        entries.append((reason, request_data))

    monkeypatch.setattr(account, 'audit', audit)

    # A new row the keyring no longer lists when read back still leaves its receipt
    held = keyring.get
    monkeypatch.setattr(keyring, 'get', lambda row_id: None if row_id.startswith('new-') else held(row_id))
    with pytest.raises(RuntimeError, match='no longer lists it'):
        await _call(_conn(), 'create', **_create_args())
    assert [(reason, data['credentialId']) for reason, data in entries] == [('credentials_create', 'new-1')]
    monkeypatch.setattr(keyring, 'get', held)

    # A use whose write the keyring refuses records nothing
    entries.clear()
    keyring.need('qdrant_1')
    keyring.add('mine', ORG, 'user', USER)

    def refuse(**arguments):
        raise KeyError(arguments['row_id'])

    monkeypatch.setattr(keyring, 'set_choice', refuse)
    with pytest.raises(PermissionError):
        await _use(_conn(), 'mine')
    assert entries == []


@pytest.mark.asyncio
async def test_a_choice_kept_leaves_its_receipt_and_is_answered_when_reading_the_default_after_it_fails(
    keyring, monkeypatch
):
    """Choosing the default keeps the choice first: a failed read of the default after it leaves the choice stored, said."""
    entries: List[Tuple[str, Any]] = []

    async def audit(user_id, source, reason, request_data=None, response_data=None, org_id=None):
        entries.append((reason, request_data))

    monkeypatch.setattr(account, 'audit', audit)
    keyring.need('qdrant_1')
    keyring.add('own-2', ORG, 'user', USER)
    keyring.choices[(ORG, 'user', USER, AGENT, 'qdrant_1')] = 'own-2'
    kept, usable = keyring.set_choice, keyring.usable
    written: List[bool] = []

    def set_choice(**arguments):
        kept(**arguments)
        written.append(True)

    def unreadable_after_the_write(**arguments):
        if written:
            raise RuntimeError('the keyring could not be read')
        return usable(**arguments)

    monkeypatch.setattr(keyring, 'set_choice', set_choice)
    monkeypatch.setattr(keyring, 'usable', unreadable_after_the_write)

    # "own" is the caller's default: its choice is kept, then the default is read again to clear it, and that read fails
    try:
        answer = await _use(_conn(), 'own')
    except RuntimeError as failed:
        answer = repr(failed)

    # What stands is the choice of "own": its receipt, and the answer, say so
    assert keyring.choices[(ORG, 'user', USER, AGENT, 'qdrant_1')] == 'own'
    assert entries == [
        ('credentials_use', {'agentKey': AGENT, 'nodeId': 'qdrant_1', 'credentialId': 'own', 'choice': 'own'})
    ]
    assert answer == {'agentKey': AGENT, 'nodeId': 'qdrant_1', 'choice': 'own'}


# =============================================================================
# CREATE
# =============================================================================


@pytest.mark.asyncio
async def test_create_seals_the_secret_fields_as_one_json_object_apart_from_the_fields(keyring):
    body = await _call(_conn(), 'create', **_create_args())

    [created] = keyring.created
    secrets = {'apikey': APIKEY}
    assert json.loads(created['secret']) == secrets
    assert secret_fields(created['secret']) == secrets
    assert created['fields'] == {'url': 'https://q.example.com'}
    assert APIKEY not in json.dumps(created['fields'])
    assert (created['org_id'], created['scope_kind'], created['scope_id']) == (ORG, 'user', USER)
    assert (created['provider'], created['name'], created['origin'], created['scopes']) == (
        'qdrant',
        'prod-vectors',
        '',
        (),
    )
    # Who added it reaches the store, which records it where it can (R126)
    assert created['created_by'] == USER
    assert body == {
        'id': 'new-1',
        'scope': 'user',
        'scopeId': USER,
        'scopeName': 'Ada Lovelace',
        'type': 'qdrant',
        'name': 'prod-vectors',
        'origin': '',
        'status': 'active',
        # The person already has an older qdrant connection, their default
        'isDefault': False,
    }
    _no_secret(body)


@pytest.mark.asyncio
async def test_the_scopes_field_of_a_type_with_scopes_becomes_what_the_connection_allows(keyring):
    fields = {'url': 'https://q.example.com', 'scopes': ['invoices', 'My Collection', 'invoices']}

    body = await _call(_conn(), 'create', **_create_args(fields=fields, secretFields={'apikey': APIKEY}))

    # Kept as the row's scopes, the one place the proxy reads, never among its fields
    [created] = keyring.created
    assert created['scopes'] == ('invoices', 'My Collection') and created['fields'] == {'url': 'https://q.example.com'}
    [listed] = [row for row in (await _call(_conn(), 'list'))['credentials'] if row['id'] == body['id']]
    assert listed['scopes'] == ['invoices', 'My Collection']
    assert listed['fields'] == {'url': 'https://q.example.com', 'scopes': ['invoices', 'My Collection']}

    # A type with no scopes declares no field of that name: refused, never kept as a field
    with pytest.raises(TaskError) as refused:
        await _call(_conn(), 'create', **_create_args(type='openai', name='llm', fields={'scopes': 'x'}))
    assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, 'fields')
    assert len(keyring.created) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('scopes', ['docs', [''], ['a\nb'], [7], {'docs': True}, None])
async def test_scopes_that_are_no_list_of_names_are_refused(keyring, scopes):
    with pytest.raises(TaskError) as refused:
        await _call(_conn(), 'create', **_create_args(fields={'url': 'https://q.example.com', 'scopes': scopes}))

    assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, 'fields.scopes')
    assert keyring.created == []


@pytest.mark.asyncio
@pytest.mark.parametrize('scope', ['a%62', '100%', 'docs%2Fpayroll', 'a/b', 'a\\b', '.', '..'])
async def test_a_scope_the_proxy_cannot_match_is_refused_wherever_a_connection_takes_one(keyring, scope):
    # Allowed, it would validate and start, and every request to it would be refused: "a/b" spans two
    # segments, and a server decodes "%" before it routes, so "a%62" would reach "ab"
    url = 'https://q.example.com'
    for subcommand, args, field in (
        ('create', _create_args(fields={'url': url, 'scopes': ['docs', scope]}), 'fields.scopes'),
        ('update', {'credentialId': 'own', 'fields': {'url': url, 'scopes': [scope]}}, 'fields.scopes'),
        ('allow', {'credentialId': 'own', 'scopes': ['docs', scope]}, 'scopes'),
    ):
        with pytest.raises(TaskError) as refused:
            await _call(_conn(), subcommand, **args)
        assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, field)
        # The one refusal every place that takes a target gives: the field, never the value
        assert str(refused.value) == target_refusal(field)
    assert keyring.created == [] and keyring.updated == [] and keyring.added == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'pattern, reason',
    [
        ('logs-[a', 'a "[" opens a class it never closes'),
        ('logs-]', 'a "]" closes no class'),
        ('[z-a]*', 'a range runs backwards'),
    ],
)
async def test_a_pattern_that_is_not_one_is_refused_wherever_a_connection_takes_one(keyring, pattern, reason):
    """A scope holding a pattern character is a pattern on every type: a broken one is refused as it is saved."""
    url = 'https://q.example.com'
    for subcommand, args, field in (
        ('create', _create_args(fields={'url': url, 'scopes': ['logs-*', pattern]}), 'fields.scopes'),
        ('update', {'credentialId': 'own', 'fields': {'url': url, 'scopes': [pattern]}}, 'fields.scopes'),
        ('allow', {'credentialId': 'own', 'scopes': ['docs', pattern]}, 'scopes'),
    ):
        with pytest.raises(TaskError) as refused:
            await _call(_conn(), subcommand, **args)
        assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, field)
        assert str(refused.value) == f'{field} holds a pattern where {reason}'
    assert keyring.created == [] and keyring.updated == [] and keyring.added == []

    # A well-formed pattern, and "*" for every target, are kept
    await _call(_conn(), 'create', **_create_args(fields={'url': url, 'scopes': ['logs-*', '*', '[ab]?']}))
    assert keyring.created[0]['scopes'] == ('logs-*', '*', '[ab]?')


@pytest.mark.asyncio
async def test_a_created_credential_is_listed_and_chosen_at_once(keyring):
    conn = _conn()
    body = await _call(conn, 'create', **_create_args())

    listed = await _call(conn, 'list', scope='user', type='qdrant')
    await _use(conn, body['id'])

    assert body['id'] in _ids(listed)
    assert keyring.chosen() == {('user', USER, 'qdrant_1'): body['id']}
    # The caller already had a qdrant connection: the new one is not their default
    assert body['isDefault'] is False


@pytest.mark.asyncio
@pytest.mark.parametrize('scope, role', [('user', MEMBER), ('team', TEAM_ADMIN), ('org', ORG_ADMIN)])
async def test_the_first_connection_a_level_adds_of_a_type_is_its_default_with_nothing_stored(keyring, scope, role):
    body = await _call(_conn(_info(**role)), 'create', **_create_args(type='openai', scope=scope, fields={}))

    assert body['isDefault'] is True
    assert keyring.choices == {}
    # A second of the type is not: the first stays the oldest
    second = await _call(
        _conn(_info(**role)), 'create', **_create_args(type='openai', scope=scope, name='second', fields={})
    )
    assert second['isDefault'] is False


@pytest.mark.asyncio
@pytest.mark.parametrize('origin', ['https://elsewhere.example.com', 7])
async def test_create_takes_no_origin_its_type_does_not_name(keyring, origin):
    # Where a connection's requests go is its type's (Qdrant's url field): an origin a client still sends is not read
    body = await _call(_conn(), 'create', **_create_args(origin=origin))

    [created] = keyring.created
    assert created['origin'] == '' and body['origin'] == ''
    assert created['fields'] == {'url': 'https://q.example.com'}


@pytest.mark.asyncio
async def test_a_team_credential_is_the_home_teams_by_default_and_needs_team_admin(keyring):
    member = _conn(_info(**MEMBER))
    with pytest.raises(PermissionError, match='team admin'):
        await _call(member, 'create', **_create_args(scope='team'))
    assert keyring.created == []

    admin = _conn(_info(**TEAM_ADMIN))
    body = await _call(admin, 'create', **_create_args(scope='team'))

    assert (keyring.created[0]['scope_kind'], keyring.created[0]['scope_id']) == ('team', HOME)
    assert (body['scope'], body['scopeId'], body['scopeName']) == ('team', HOME, 'Builders')


@pytest.mark.asyncio
async def test_a_team_credential_is_added_for_any_team_the_caller_administers(keyring):
    admin = _conn(_info(**OTHER_TEAM_ADMIN))

    body = await _call(admin, 'create', **_create_args(scope='team', teamId=OTHER_TEAM))

    assert (keyring.created[0]['scope_kind'], keyring.created[0]['scope_id']) == ('team', OTHER_TEAM)
    assert (body['scope'], body['scopeId'], body['scopeName']) == ('team', OTHER_TEAM, 'Research')
    # And not for their home team, which they do not administer
    with pytest.raises(PermissionError, match='team admin'):
        await _call(admin, 'create', **_create_args(scope='team', name='second'))
    assert len(keyring.created) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'role, team', [(TEAM_ADMIN, OTHER_TEAM), (TEAM_ADMIN, 'team-of-org-2'), (ORG_ADMIN, 'team-of-org-2')]
)
async def test_a_team_the_caller_does_not_administer_or_hold_takes_no_credential(keyring, role, team):
    with pytest.raises(PermissionError, match='team admin'):
        await _call(_conn(_info(**role)), 'create', **_create_args(scope='team', teamId=team))
    assert keyring.created == []


@pytest.mark.asyncio
async def test_a_team_id_is_read_for_a_team_credential_alone_and_must_be_one(keyring):
    # Their own credential: a team named beside it changes nothing
    await _call(_conn(), 'create', **_create_args(teamId=OTHER_TEAM))
    assert (keyring.created[0]['scope_kind'], keyring.created[0]['scope_id']) == ('user', USER)

    with pytest.raises(TaskError) as refused:
        await _call(_conn(_info(**TEAM_ADMIN)), 'create', **_create_args(scope='team', teamId=''))
    assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, 'teamId')


@pytest.mark.asyncio
async def test_an_org_credential_is_the_callers_org_and_needs_org_admin(keyring):
    with pytest.raises(PermissionError, match='org admin'):
        await _call(_conn(), 'create', **_create_args(scope='org', orgId='org-2'))
    assert keyring.created == []

    admin = _conn(_info(**ORG_ADMIN))
    body = await _call(admin, 'create', **_create_args(scope='org', orgId='org-2'))

    # The session's org, never the one the arguments name
    assert (keyring.created[0]['org_id'], keyring.created[0]['scope_id']) == (ORG, ORG)
    assert (body['scope'], body['scopeId'], body['scopeName']) == ('org', ORG, 'Acme')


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
        ({'secretFields': {'apikey': ''}}, 'secretFields'),
        ({'secretFields': {'apikey': APIKEY, 'port': 6333}}, 'secretFields'),
        # An unpaired surrogate, as a request's JSON escape decodes: no request to the provider can carry it
        ({'secretFields': {'apikey': APIKEY + '\ud800'}}, 'secretFields'),
        ({'secretFields': APIKEY}, 'secretFields'),
        ({'secretFields': [APIKEY]}, 'secretFields'),
        ({'secretFields': ''}, 'secretFields'),
        ({'fields': {'apikey': 'x'}}, 'fields'),
        ({'fields': ['url']}, 'fields'),
        ({'scope': 'everyone'}, 'scope'),
        ({'name': '  '}, 'name'),
        ({'type': 'Qdrant!'}, 'type'),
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
async def test_a_credential_holds_every_secret_field_its_type_declares_and_no_other(keyring, monkeypatch):
    """A database connection with a read-only user holds two secrets; a field the type does not declare is refused."""
    from ....credentials.types_fixture import login

    schemas = {'postgres': {**login('postgres'), 'type': 'postgres'}}
    table = CredentialTypes.from_mapping(schemas, strict=True)
    monkeypatch.setattr('ai.credentials.credential_types.load_credential_types', lambda: schemas)
    monkeypatch.setattr(cmd_credentials, 'credential_types', lambda: table)
    fields = {'host': 'db.example.com', 'port': 5432, 'user': 'app', 'readUser': 'reader', 'scopes': ['read', 'write']}

    # Both passwords, sealed together and kept
    secrets = {'password': PASSWORD, 'readPassword': APIKEY}
    await _call(_conn(), 'create', **_create_args(type='postgres', fields=fields, secretFields=secrets))
    assert json.loads(keyring.created[0]['secret']) == secrets

    # A secret field the type does not have is still refused, naming it, never its value
    stray = {'password': PASSWORD, 'apikey': APIKEY}
    with pytest.raises(TaskError, match='secretFields names apikey') as refused:
        await _call(_conn(), 'create', **_create_args(type='postgres', name='other', fields=fields, secretFields=stray))
    assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, 'secretFields')
    assert len(keyring.created) == 1
    _no_secret(str(refused.value))


@pytest.mark.asyncio
async def test_a_field_both_secret_and_not_is_named_never_its_value(keyring):
    args = _create_args(fields={'apikey': APIKEY}, secretFields={'apikey': APIKEY})

    with pytest.raises(TaskError, match='apikey') as refused:
        await _call(_conn(), 'create', **args)
    _no_secret(str(refused.value))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'over, field, named',
    [
        # The names a node's property definitions use: the proxy would find no url to send to and no apikey to place
        ({'fields': {'qdrant.url': 'https://q.example.com'}}, 'fields', 'qdrant.url'),
        ({'secretFields': {'qdrant.apikey': APIKEY}}, 'secretFields', 'qdrant.apikey'),
        # A secret the type does not declare: the screens would show apikey held while none is
        ({'secretFields': {'token': APIKEY}}, 'secretFields', 'token'),
        ({'fields': {'url': 'https://q.example.com', 'region': 'eu'}}, 'fields', 'region'),
        # A required field left out or empty: a connection with nowhere to send
        ({'fields': {'scopes': ['docs']}}, 'fields', 'url'),
        ({'fields': {'url': '', 'scopes': ['docs']}}, 'fields', 'url'),
        ({'fields': None}, 'fields', 'url'),
        # A type the proxy does not serve takes no connection
        ({'type': 'nosuchtype'}, 'type', 'nosuchtype'),
    ],
    ids=[
        'qualified field',
        'qualified secret',
        'undeclared secret',
        'undeclared field',
        'no url',
        'empty url',
        'no fields',
        'unserved type',
    ],
)
async def test_create_takes_only_the_fields_its_type_declares_by_path(keyring, over, field, named):
    """Kept under any other name, a connection would be listed and chosen, then refused at every request."""
    with pytest.raises(TaskError) as refused:
        await _call(_conn(), 'create', **_create_args(**over))

    assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, field)
    assert named in str(refused.value)
    assert keyring.created == []
    _no_secret(str(refused.value))


#: A type whose second secret is optional: the one it requires is what a create must send.
TWO_KEYS = {
    'type': 'twokey',
    'label': 'Two keys',
    'properties': [
        {'name': 'url', 'path': 'url', 'type': 'string', 'required': True},
        {'name': 'apikey', 'path': 'apikey', 'type': 'string', 'secret': True, 'required': True},
        {'name': 'signing', 'path': 'signing', 'type': 'string', 'secret': True},
    ],
    'origin': '$url',
    'auth': [{'type': 'header', 'name': 'authorization', 'value': 'Bearer $apikey'}],
}


@pytest.mark.asyncio
async def test_a_create_without_a_required_secret_is_refused(keyring, monkeypatch):
    table = CredentialTypes.from_mapping({'twokey': TWO_KEYS}, strict=True)
    monkeypatch.setattr('ai.credentials.credential_types.load_credential_types', lambda: {'twokey': TWO_KEYS})
    monkeypatch.setattr(cmd_credentials, 'credential_types', lambda: table)

    with pytest.raises(TaskError, match='needs apikey') as refused:
        await _call(_conn(), 'create', **_create_args(type='twokey', secretFields={'signing': APIKEY}))
    assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, 'secretFields')
    assert keyring.created == []
    _no_secret(str(refused.value))

    # With it, the optional one may be left out
    await _call(_conn(), 'create', **_create_args(type='twokey'))
    assert [created['provider'] for created in keyring.created] == ['twokey']


#: A keyless local server's connection: an OpenAI-compatible server at its own URL.
LOCAL = {'type': 'openai_compatible', 'name': 'local-llm', 'fields': {'url': 'http://127.0.0.1:11434'}}


def _local_args(**over: Any) -> Dict[str, Any]:
    """The Add connection form's arguments for a keyless OpenAI-compatible server, with no secretFields."""
    args = {**_create_args(**LOCAL), **over}
    if 'secretFields' not in over:
        del args['secretFields']
    return args


@pytest.mark.asyncio
@pytest.mark.parametrize('over', [{'secretFields': {}}, {}], ids=['empty secretFields', 'secretFields omitted'])
async def test_a_keyless_openai_compatible_connection_is_created_holding_no_secret(keyring, over):
    """Its type's key is optional (R280): an empty or omitted secretFields seals {}, which the proxy reads as no key."""
    body = await _call(_conn(), 'create', **_local_args(**over))

    [created] = keyring.created
    assert created['secret'] == '{}' and secret_fields(created['secret']) == {}
    assert (created['provider'], created['fields']) == ('openai_compatible', {'url': 'http://127.0.0.1:11434'})
    assert (body['type'], body['name']) == ('openai_compatible', 'local-llm')


@pytest.mark.asyncio
async def test_an_openai_compatible_connection_may_still_hold_a_key(keyring):
    await _call(_conn(), 'create', **_local_args(secretFields={'apikey': APIKEY}))

    [created] = keyring.created
    assert secret_fields(created['secret']) == {'apikey': APIKEY}


def _pem_root() -> str:
    """A self-signed CA certificate, as PEM text."""
    import datetime

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'Test Root CA')])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now)
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    return cert.public_bytes(serialization.Encoding.PEM).decode('ascii')


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'over',
    [
        {'type': 'openai', 'fields': {}, 'secretFields': {}},
        {'type': 'openai', 'fields': {}, 'secretFields': None},
        # A type with an address field as well (qdrant's key is optional since R121 A1)
        {'type': 'dashscope', 'fields': {'url': 'https://dashscope.example.com'}, 'secretFields': {}},
        {'type': 'dashscope', 'fields': {'url': 'https://dashscope.example.com'}, 'secretFields': None},
    ],
    ids=[
        'openai with empty secretFields',
        'openai with secretFields omitted',
        'dashscope with empty',
        'dashscope omitted',
    ],
)
async def test_a_type_that_requires_its_key_refuses_a_connection_without_it_naming_apikey(keyring, over):
    args = _create_args(**over)
    if args['secretFields'] is None:
        del args['secretFields']

    with pytest.raises(TaskError) as refused:
        await _call(_conn(), 'create', **args)

    assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, 'secretFields')
    assert str(refused.value) == f'A {over["type"]} connection needs apikey in secretFields'
    assert keyring.created == []


@pytest.mark.asyncio
async def test_an_update_with_empty_secret_fields_is_refused_since_a_field_left_out_is_kept(keyring):
    conn = _conn()
    keyring.add('own-local', ORG, 'user', USER, provider='openai_compatible')
    await _call(
        conn,
        'update',
        credentialId='own-local',
        secretFields={'apikey': ROTATED},
        destination={'url': 'https://own-local.example.com'},
    )
    assert secret_fields(keyring.secrets['own-local']) == {'apikey': ROTATED}

    # {} once cleared an optional key; a field left out is now kept, so it would change nothing: refused, with
    # the sentence, whether the type's key is optional (openai_compatible, a keyless Qdrant) or required, and
    # before any row is read
    keyring.add('own-dashscope', ORG, 'user', USER, provider='dashscope')
    before = len(keyring.updated)
    for row_id, destination in (
        ('own-local', {'url': 'https://own-local.example.com'}),
        ('own', {'url': 'https://own.example.com'}),
        ('own-dashscope', None),
        ('no-such-row', None),
    ):
        stated = {} if destination is None else {'destination': destination}
        with pytest.raises(TaskError) as refused:
            await _call(conn, 'update', credentialId=row_id, secretFields={}, **stated)
        assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, 'secretFields')
        assert str(refused.value) == cmd_credentials._NO_EMPTY_SECRET_FIELDS
    assert len(keyring.updated) == before
    assert secret_fields(keyring.secrets['own-local']) == {'apikey': ROTATED} and 'own' not in keyring.secrets

    # Omitted, it keeps the secret as it is
    await _call(conn, 'update', credentialId='own-local', name='renamed-local')
    assert secret_fields(keyring.secrets['own-local']) == {'apikey': ROTATED}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'rootcert, refusal',
    [
        ('not a certificate', 'sslrootcert is not the PEM text of a certificate'),
        ('-----BEGIN CERTIFICATE-----\nAAAA\n-----END CERTIFICATE-----\n', 'sslrootcert is not the PEM text'),
        ('café', 'sslrootcert is not the PEM text of a certificate'),
        ('x' * (64 * 1024 + 1), 'sslrootcert is over 64 KB'),
    ],
    ids=['not pem', 'broken pem', 'not ascii', 'too large'],
)
async def test_a_database_connections_bad_root_certificate_is_refused_in_the_form(
    keyring, monkeypatch, rootcert, refusal
):
    """E6 review: a root certificate that would not load is refused when the connection is saved, not at a login."""
    from ....credentials.types_fixture import login

    schemas = {'postgres': {**login('postgres'), 'type': 'postgres'}}
    table = CredentialTypes.from_mapping(schemas, strict=True)
    monkeypatch.setattr('ai.credentials.credential_types.load_credential_types', lambda: schemas)
    monkeypatch.setattr(cmd_credentials, 'credential_types', lambda: table)
    fields = {'host': 'db.example.com', 'port': 5432, 'user': 'app', 'sslrootcert': rootcert, 'scopes': ['write']}

    with pytest.raises(TaskError, match=refusal) as refused:
        await _call(
            _conn(), 'create', **_create_args(type='postgres', fields=fields, secretFields={'password': APIKEY})
        )
    assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, 'fields')
    assert keyring.created == []

    # A certificate that loads is kept as the connection's field
    fields['sslrootcert'] = _pem_root()
    await _call(_conn(), 'create', **_create_args(type='postgres', fields=fields, secretFields={'password': APIKEY}))
    assert keyring.created[0]['fields']['sslrootcert'] == fields['sslrootcert']


@pytest.mark.asyncio
async def test_every_ca_field_a_type_marks_is_checked_when_saved_whatever_it_is_called(keyring, monkeypatch):
    """A type's CA fields are found by "role": "ca", not by name: a marked one is checked, an unmarked one is not."""
    from ....credentials.types_fixture import bearer, field

    schemas = {}
    for name, role in (('marked', {'role': 'ca'}), ('unmarked', {})):
        schema = bearer()
        schema['properties'] = [*schema['properties'], {**field('serverCa'), 'format': 'textarea', **role}]
        schemas[name] = {**schema, 'type': name}
    table = CredentialTypes.from_mapping(schemas, strict=True)
    monkeypatch.setattr('ai.credentials.credential_types.load_credential_types', lambda: schemas)
    monkeypatch.setattr(cmd_credentials, 'credential_types', lambda: table)
    root = _pem_root()
    oversized = root + '\n' * (64 * 1024)

    def create(kind, value):
        fields = {'url': 'https://own.example.com', 'serverCa': value}
        return _call(_conn(), 'create', **_create_args(type=kind, fields=fields, secretFields={'apikey': APIKEY}))

    for value, refusal in (
        (oversized, "serverCa is over 64 KB: a connection's CA is its own server's certificate chain"),
        ('not a certificate', 'serverCa is not the PEM text of a certificate'),
    ):
        with pytest.raises(TaskError) as refused:
            await create('marked', value)
        assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, 'fields')
        assert str(refused.value).startswith(refusal)
    assert keyring.created == []
    assert 'RR_OUTBOUND_CA_FILE' in cmd_credentials.ca_problem(oversized, 'serverCa')

    # Within the limit, the marked field is kept; the unmarked one is not a CA field, so it is not checked
    await create('marked', root)
    await create('unmarked', 'not a certificate')
    assert [row['fields']['serverCa'] for row in keyring.created] == [root, 'not a certificate']


@pytest.mark.asyncio
async def test_a_database_connections_client_certificate_is_loaded_with_its_key_in_the_form(keyring, monkeypatch):
    """R121 store_postgres item 6: a certificate and key that would not load together are refused when saved."""
    from ....credentials.test_login_lane import _client_pair
    from ....credentials.types_fixture import field, login

    schema = login('postgres')
    secret = [{**field(name), 'secret': True} for name in ('sslkey', 'sslpassword')]
    schema['properties'] = [*schema['properties'], field('sslcert'), *secret]
    schemas = {'postgres': {**schema, 'type': 'postgres'}}
    table = CredentialTypes.from_mapping(schemas, strict=True)
    monkeypatch.setattr('ai.credentials.credential_types.load_credential_types', lambda: schemas)
    monkeypatch.setattr(cmd_credentials, 'credential_types', lambda: table)
    cert, key = _client_pair(password='right')
    fields = {'host': 'db.example.com', 'port': 5432, 'user': 'app', 'sslcert': cert, 'scopes': ['write']}

    # An encrypted key given no password, and another certificate's key: refused, naming neither text
    for secrets in ({'password': APIKEY, 'sslkey': key}, {'password': APIKEY, 'sslkey': _client_pair()[1]}):
        with pytest.raises(TaskError, match='sslcert and sslkey do not load') as refused:
            await _call(_conn(), 'create', **_create_args(type='postgres', fields=fields, secretFields=secrets))
        assert refused.value.field == 'secretFields' and 'PRIVATE KEY' not in str(refused.value)
    assert keyring.created == []

    # The pair with its password is kept
    secrets = {'password': APIKEY, 'sslkey': key, 'sslpassword': 'right'}
    await _call(_conn(), 'create', **_create_args(type='postgres', fields=fields, secretFields=secrets))
    assert keyring.created[0]['fields']['sslcert'] == cert


@pytest.mark.asyncio
async def test_a_private_key_pasted_into_a_plain_field_is_refused_never_stored_in_the_clear(keyring, monkeypatch):
    """A certificate field is plain; a PEM bundle there that also holds a private key is refused, naming the field only."""
    from ....credentials.test_login_lane import _client_pair

    _postgres_with_client_cert(monkeypatch)
    cert, key = _client_pair()
    base = {'host': 'db.example.com', 'port': 5432, 'user': 'app', 'sslcert': cert, 'scopes': ['write']}
    secrets = {'password': APIKEY, 'sslkey': key}

    # The key beside the root certificate, and beside the client certificate: both load as certificates, so only
    # the key's own marker tells them apart; each is refused as the field that holds it, and nothing is stored
    for name, fields in (
        ('sslrootcert', {**base, 'sslrootcert': _pem_root() + key}),
        ('sslcert', {**base, 'sslcert': cert + key}),
    ):
        with pytest.raises(TaskError) as refused:
            await _call(_conn(), 'create', **_create_args(type='postgres', fields=fields, secretFields=secrets))
        assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, 'fields')
        assert name in str(refused.value) and 'PRIVATE KEY' not in str(refused.value)
        assert key.splitlines()[1] not in str(refused.value)
    assert keyring.created == []

    # An update writing the same into a held connection's fields is refused too, before anything is written
    _held(keyring, 'own-pg', 'postgres', base)
    with pytest.raises(TaskError) as refused:
        await _call(_conn(), 'update', credentialId='own-pg', fields={**base, 'sslcert': cert + key})
    assert (refused.value.field, keyring.updated) == ('fields', [])
    assert 'sslcert' in str(refused.value)

    # The certificates alone are kept as plain fields, the key in the seal
    await _call(_conn(), 'create', **_create_args(type='postgres', fields=base, secretFields=secrets))
    assert keyring.created[0]['fields']['sslcert'] == cert


def _postgres_with_client_cert(monkeypatch) -> None:
    """Serve a postgres login type that takes a client certificate (``sslcert``) and its key (``sslkey``, ``sslpassword``)."""
    from ....credentials.types_fixture import field, login

    schema = login('postgres')
    secret = [{**field(name), 'secret': True} for name in ('sslkey', 'sslpassword')]
    schema['properties'] = [*schema['properties'], field('sslcert'), *secret]
    schemas = {'postgres': {**schema, 'type': 'postgres'}}
    table = CredentialTypes.from_mapping(schemas, strict=True)
    monkeypatch.setattr('ai.credentials.credential_types.load_credential_types', lambda: schemas)
    monkeypatch.setattr(cmd_credentials, 'credential_types', lambda: table)


@pytest.mark.asyncio
async def test_a_client_certificate_and_key_are_checked_as_the_connection_will_hold_them(keyring, monkeypatch):
    """CodeRabbit on #3741: one without the other is refused as a login refuses it, and a new certificate is loaded with the key kept."""
    from ....credentials.test_login_lane import _client_pair

    _postgres_with_client_cert(monkeypatch)
    cert, key = _client_pair()
    other_cert, other_key = _client_pair()
    base = {'host': 'db.example.com', 'port': 5432, 'user': 'app', 'scopes': ['write']}
    either = 'sslcert and sslkey are a client certificate and its key: both or neither'

    # A create holding a certificate with no key, or a key with no certificate: no login could use either
    for fields, secrets in (
        ({**base, 'sslcert': cert}, {'password': APIKEY}),
        (base, {'password': APIKEY, 'sslkey': key}),
    ):
        with pytest.raises(TaskError, match=either) as refused:
            await _call(_conn(), 'create', **_create_args(type='postgres', fields=fields, secretFields=secrets))
        assert refused.value.field == 'secretFields'
    assert keyring.created == []

    created = await _call(
        _conn(),
        'create',
        **_create_args(
            type='postgres', fields={**base, 'sslcert': cert}, secretFields={'password': APIKEY, 'sslkey': key}
        ),
    )
    row_id = created['id']

    # An update's new certificate is loaded with the key the connection keeps: another's is refused,
    # naming neither text; and one that drops the certificate leaves a key with none
    for fields, refusal in (({**base, 'sslcert': other_cert}, 'sslcert and sslkey do not load'), (base, either)):
        with pytest.raises(TaskError, match=refusal) as refused:
            await _call(_conn(), 'update', credentialId=row_id, fields=fields)
        assert refused.value.field == 'secretFields' and 'PRIVATE KEY' not in str(refused.value)
    assert keyring.updated == []

    # Both replaced in one save: the new pair loads, and the connection keeps it
    await _call(
        _conn(),
        'update',
        credentialId=row_id,
        fields={**base, 'sslcert': other_cert},
        secretFields={'password': APIKEY, 'sslkey': other_key},
        destination={name: value for name, value in {**base, 'sslcert': other_cert}.items() if name != 'scopes'},
    )
    assert keyring.rows[row_id].fields['sslcert'] == other_cert
    # ... and the key the keyring stored is the replacement, never the pair checked and the old key kept
    assert secret_fields(keyring.secrets[row_id])['sslkey'].strip() == other_key.strip()


@pytest.mark.asyncio
async def test_a_client_key_is_loaded_on_a_worker_only_for_a_caller_who_may_save_it(keyring, monkeypatch):
    """CodeRabbit on #3741: loading a key writes temporary files, so never on the server's loop, nor for a caller refused."""
    import threading

    from ....credentials.test_login_lane import _client_pair

    _postgres_with_client_cert(monkeypatch)
    cert, key = _client_pair()
    loaded = []
    load = cmd_credentials.client_cert_problem

    def recording(*args):
        loaded.append(threading.get_ident())
        return load(*args)

    monkeypatch.setattr(cmd_credentials, 'client_cert_problem', recording)
    fields = {'host': 'db.example.com', 'port': 5432, 'user': 'app', 'sslcert': cert, 'scopes': ['write']}
    secrets = {'password': APIKEY, 'sslkey': key}

    # A member may not add a team's connection: refused with no key loaded
    with pytest.raises(PermissionError):
        await _call(
            _conn(_info(**MEMBER)),
            'create',
            **_create_args(type='postgres', scope='team', fields=fields, secretFields=secrets),
        )
    assert loaded == [] and keyring.created == []

    # One who may: the pair loaded once, on a thread other than the loop's
    await _call(_conn(), 'create', **_create_args(type='postgres', fields=fields, secretFields=secrets))
    assert len(loaded) == 1 and loaded[0] != threading.get_ident()
    assert len(keyring.created) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'options, refusal',
    [
        ('-B 1024', 'options holds an item that is not -c name=value or --name=value'),
        ('-c search_path', 'options holds a setting that is not name=value'),
        ('-c', 'options ends with -c and no setting'),
        ('-c a=b\n-c c=d', 'options holds a control character'),
        ('-c x=' + 'y' * 1024, 'options is over 1024 bytes'),
    ],
    ids=['another switch', 'no value', 'dangling -c', 'control character', 'too long'],
)
async def test_a_postgres_connections_bad_options_are_refused_in_the_form(keyring, monkeypatch, options, refusal):
    """R121 store_postgres item 17: options the lane would refuse are refused when the connection is saved."""
    from ....credentials.types_fixture import field, login

    schema = login('postgres')
    schema['properties'] = [*schema['properties'], field('options')]
    schemas = {'postgres': {**schema, 'type': 'postgres'}}
    table = CredentialTypes.from_mapping(schemas, strict=True)
    monkeypatch.setattr('ai.credentials.credential_types.load_credential_types', lambda: schemas)
    monkeypatch.setattr(cmd_credentials, 'credential_types', lambda: table)
    fields = {'host': 'db.example.com', 'port': 5432, 'user': 'app', 'options': options, 'scopes': ['write']}

    with pytest.raises(TaskError, match=refusal) as refused:
        await _call(
            _conn(), 'create', **_create_args(type='postgres', fields=fields, secretFields={'password': APIKEY})
        )
    assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, 'fields')
    assert keyring.created == []

    # Options the server takes are kept, a role among them (the database decides whether the user may take it)
    fields['options'] = (
        r'-c search_path=app -csearch_path=app,public --statement_timeout=30s -c role=reporter -c app.label=a\ b'
    )
    await _call(_conn(), 'create', **_create_args(type='postgres', fields=fields, secretFields={'password': APIKEY}))
    assert keyring.created[0]['fields']['options'] == fields['options']


def _serve_arangoish(monkeypatch) -> None:
    """Make the arangoish type (a Basic user or a JWT, oneOf user or token) the one the server serves."""
    from ....credentials.types_fixture import arangoish

    schemas = {'arangoish': {**arangoish(), 'type': 'arangoish'}}
    table = CredentialTypes.from_mapping(schemas, strict=True)
    monkeypatch.setattr('ai.credentials.credential_types.load_credential_types', lambda: schemas)
    monkeypatch.setattr(cmd_credentials, 'credential_types', lambda: table)


#: An ArangoDB server the arangoish connections below name.
ARANGO_URL = 'https://arango.example.com:8529'


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'fields, secrets, field, said',
    [
        (
            {'url': ARANGO_URL, 'user': 'root'},
            {'password': PASSWORD, 'token': APIKEY},
            'fields',
            'The arangoish connection holds user and token together: a connection holds exactly one of user or token',
        ),
        (
            {'url': ARANGO_URL},
            {'password': PASSWORD},
            'fields',
            'The arangoish connection holds none of user or token: a connection holds exactly one of them',
        ),
    ],
    ids=['both groups', 'neither group'],
)
async def test_a_connection_its_placements_could_never_write_is_refused_in_the_form(
    keyring, monkeypatch, fields, secrets, field, said
):
    """A connection holding none, or two, of its type's oneOf groups is refused as saved."""
    _serve_arangoish(monkeypatch)

    with pytest.raises(TaskError) as refused:
        await _call(_conn(), 'create', **_create_args(type='arangoish', fields=fields, secretFields=secrets))
    assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, field)
    assert said in str(refused.value)
    _no_secret(str(refused.value))
    assert keyring.created == []


@pytest.mark.asyncio
async def test_a_connection_holding_one_way_in_is_kept_and_an_update_keeps_it_to_one(keyring, monkeypatch):
    """A Basic user (its password empty or not) or a JWT is kept; an update that would hold both, or neither, is refused."""
    _serve_arangoish(monkeypatch)
    conn = _conn()

    # Each way in alone is kept: a user with no password (python-arango's empty one), a user and password, a JWT
    ways = (
        ({'url': ARANGO_URL, 'user': 'root'}, {}),
        ({'url': ARANGO_URL, 'user': 'root'}, {'password': PASSWORD}),
        ({'url': ARANGO_URL}, {'token': APIKEY}),
    )
    for fields, secrets in ways:
        await _call(conn, 'create', **_create_args(type='arangoish', fields=fields, secretFields=secrets))
    assert [row['fields'] for row in keyring.created] == [
        {'url': ARANGO_URL, 'user': 'root'},
        {'url': ARANGO_URL, 'user': 'root'},
        {'url': ARANGO_URL},
    ]
    # And each one's sealed secrets are the ones it was created with, the JWT's token included
    assert [secret_fields(keyring.secrets[f'new-{index}']) for index in (1, 2, 3)] == [
        secrets for _fields, secrets in ways
    ]

    # A token beside the user it keeps: both groups. Its fields without the user, the password it
    # keeps (read by name only): neither. The key comes with each, as a changed field needs it
    for arguments, field, said in (
        (
            {'secretFields': {'token': ROTATED}, 'destination': {'url': ARANGO_URL}},
            'fields',
            'holds user and token together',
        ),
        (
            {'fields': {'url': ARANGO_URL}, 'secretFields': {'password': ROTATED}, 'destination': {'url': ARANGO_URL}},
            'fields',
            'holds none of user or token',
        ),
    ):
        with pytest.raises(TaskError) as refused:
            await _call(conn, 'update', credentialId='new-2', **arguments)
        assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, field)
        assert said in str(refused.value)
        _no_secret(str(refused.value))
    assert keyring.updated == []

    # Moving from the user to a JWT in one update, the user's field and the secrets replaced together, is kept
    await _call(
        conn,
        'update',
        credentialId='new-2',
        fields={'url': ARANGO_URL},
        secretFields={'token': ROTATED},
        destination={'url': ARANGO_URL},
    )
    assert keyring.rows['new-2'].fields == {'url': ARANGO_URL}
    assert secret_fields(keyring.secrets['new-2']) == {'token': ROTATED}


@pytest.mark.asyncio
async def test_a_connection_whose_only_group_is_its_scopes_is_saved_on_update_as_on_create(keyring, monkeypatch):
    """A scoped type's scopes are the row's, not a field: they count as held on update as on create."""
    from ....credentials.types_fixture import BEARER, kind

    schemas = {
        'scopedone': {
            **kind(BEARER, names=('url', 'token'), scoped=True, oneOf=[['token'], ['scopes']]),
            'type': 'scopedone',
        }
    }
    table = CredentialTypes.from_mapping(schemas, strict=True)
    monkeypatch.setattr('ai.credentials.credential_types.load_credential_types', lambda: schemas)
    monkeypatch.setattr(cmd_credentials, 'credential_types', lambda: table)
    conn = _conn()
    url = 'https://scoped.example.com'

    # Created holding only its scopes: held
    await _call(
        conn, 'create', **_create_args(type='scopedone', fields={'url': url, 'scopes': ['logs']}, secretFields={})
    )
    (created,) = keyring.created
    row_id = created.get('id') or 'new-1'

    # An update of its fields keeping a scopes list, with no key: held, as on create
    await _call(conn, 'update', credentialId=row_id, fields={'url': url, 'scopes': ['logs', 'docs']})
    assert [call['row_id'] for call in keyring.updated] == [row_id]

    # One that empties the list holds no group
    with pytest.raises(TaskError) as refused:
        await _call(conn, 'update', credentialId=row_id, fields={'url': url, 'scopes': []})
    assert (refused.value.field, 'holds none of token or scopes' in str(refused.value)) == ('fields', True)

    # A form's edit is checked as the write applies it, to the scopes the row holds. Loaded
    # [logs, docs]; another save has since removed logs; this one keeps logs and drops docs:
    # applied to [docs] it leaves none, so it is refused, although the list it submits is not empty
    keyring.rows[row_id] = dataclasses.replace(keyring.rows[row_id], scopes=('docs',))
    keyring.updated.clear()
    with pytest.raises(TaskError) as refused:
        await _call(
            conn,
            'update',
            credentialId=row_id,
            fields={'url': url, 'scopes': ['logs']},
            scopesLoaded=['logs', 'docs'],
        )
    assert (refused.value.field, 'holds none of token or scopes' in str(refused.value)) == ('fields', True)
    assert keyring.updated == []

    # The reverse: loaded [docs], the row now [docs, logs]; this one drops docs, submitting []:
    # applied to what the row holds it keeps logs, so it is saved
    keyring.rows[row_id] = dataclasses.replace(keyring.rows[row_id], scopes=('docs', 'logs'))
    await _call(conn, 'update', credentialId=row_id, fields={'url': url, 'scopes': []}, scopesLoaded=['docs'])
    assert keyring.rows[row_id].scopes == ('logs',)


@pytest.mark.asyncio
async def test_a_oneof_group_is_held_as_the_grant_reads_it_a_blank_user_or_kept_token_holding_none(
    keyring, monkeypatch
):
    """A placed user of spaces alone, or a kept token of spaces alone, is held by no group: the grant trims each to empty."""
    _serve_arangoish(monkeypatch)
    conn = _conn()

    # Create: a user of spaces and no token holds neither group
    with pytest.raises(TaskError) as refused:
        await _call(
            conn, 'create', **_create_args(type='arangoish', fields={'url': ARANGO_URL, 'user': '  '}, secretFields={})
        )
    assert (refused.value.field, 'holds none of user or token' in str(refused.value)) == ('fields', True)
    assert keyring.created == []

    # A token connection is kept; one whose kept token is spaces alone (a row saved before R376)
    # holds no group, so an update of its fields alone is refused; a nonblank user is kept
    await _call(
        conn, 'create', **_create_args(type='arangoish', fields={'url': ARANGO_URL}, secretFields={'token': APIKEY})
    )
    await _call(
        conn, 'create', **_create_args(type='arangoish', fields={'url': ARANGO_URL, 'user': 'root'}, secretFields={})
    )
    keyring.secrets['new-1'] = json.dumps({'token': '   '})
    for row_id, fields in (('new-1', {'url': ARANGO_URL}), ('new-2', {'url': ARANGO_URL, 'user': ' \t'})):
        with pytest.raises(TaskError) as refused:
            await _call(conn, 'update', credentialId=row_id, fields=fields)
        assert (refused.value.field, 'holds none of user or token' in str(refused.value)) == ('fields', True)
    assert keyring.updated == []

    # A kept nonblank token still holds its group
    keyring.secrets['new-1'] = json.dumps({'token': APIKEY})
    await _call(conn, 'update', credentialId='new-1', fields={'url': ARANGO_URL})
    assert [call['row_id'] for call in keyring.updated] == ['new-1']


@pytest.mark.asyncio
async def test_update_takes_only_declared_fields_and_keeps_what_it_does_not_send(keyring):
    conn = _conn()
    for arguments, field in (
        ({'fields': {'qdrant.url': 'https://q2.example.com'}}, 'fields'),
        ({'secretFields': {'token': ROTATED}}, 'secretFields'),
        # New fields replace the old ones: without url the connection would have nowhere to send
        ({'fields': {'scopes': ['docs']}}, 'fields'),
    ):
        with pytest.raises(TaskError) as refused:
            await _call(conn, 'update', credentialId='own', **arguments)
        assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, field)
        _no_secret(str(refused.value))
    assert keyring.updated == []

    # A rotation alone keeps the fields, and a rename alone reads no field
    await _call(
        conn,
        'update',
        credentialId='own',
        secretFields={'apikey': ROTATED},
        destination={'url': 'https://own.example.com'},
    )
    await _call(conn, 'update', credentialId='own', name='renamed')
    assert keyring.rows['own'].fields == {'url': 'https://own.example.com'}
    assert secret_fields(keyring.secrets['own']) == {'apikey': ROTATED}

    # A connection of a type the server does not serve takes no new fields, and is still renamed
    with pytest.raises(TaskError) as refused:
        await _call(conn, 'update', credentialId='own-google', fields={'url': 'https://g.example.com'})
    assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, 'credentialId')
    assert (await _call(conn, 'update', credentialId='own-google', name='old-google'))['name'] == 'old-google'


# =============================================================================
# SAVE WARNINGS: what a saved connection asks for that its node will not do, said beside it
# =============================================================================


def _regional_type(monkeypatch) -> None:
    """Serve one type with a region (default "na") and a custom endpoint, as llamaparse's form has them."""
    from ....credentials.types_fixture import BEARER, field, kind

    schemas = {
        'regional': {
            **kind(BEARER, origin='https://api.regional.example', names=('apikey',)),
            'type': 'regional',
            'properties': [field('apikey'), {**field('region'), 'default': 'na'}, field('customEndpoint')],
        }
    }
    table = CredentialTypes.from_mapping(schemas, strict=True)
    monkeypatch.setattr('ai.credentials.credential_types.load_credential_types', lambda: schemas)
    monkeypatch.setattr(cmd_credentials, 'credential_types', lambda: table)


_ENDPOINT = 'https://parse.internal.example'
_NOT_USED = (
    'The custom endpoint is used and the region "eu" is not: requests go to the custom endpoint. '
    'Clear the custom endpoint to use the region.'
)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'fields, warnings',
    [
        # A region chosen beside an endpoint: the node sends to the endpoint, so the region is not used
        ({'region': 'eu', 'customEndpoint': _ENDPOINT}, [_NOT_USED]),
        # The form's default region: nothing was chosen, nothing to say
        ({'region': 'na', 'customEndpoint': _ENDPOINT}, None),
        # No endpoint: the region is used
        ({'region': 'eu'}, None),
        ({'region': 'eu', 'customEndpoint': ''}, None),
    ],
    ids=['region-and-endpoint', 'default-region', 'no-endpoint', 'empty-endpoint'],
)
async def test_a_create_warns_of_a_region_its_custom_endpoint_replaces_and_saves_it(
    keyring, monkeypatch, fields, warnings
):
    _regional_type(monkeypatch)
    body = await _call(
        _conn(), 'create', **_create_args(type='regional', fields=fields, secretFields={'apikey': APIKEY})
    )
    # Said, never refused: the connection is saved as given
    if warnings:
        assert body['warnings'] == warnings
    else:
        assert 'warnings' not in body
    assert keyring.created[-1]['fields'] == fields
    _no_secret(str(body))


@pytest.mark.asyncio
async def test_an_update_warns_from_the_fields_the_save_leaves(keyring, monkeypatch):
    """The warning reads the connection as this save left it: a rename says it again; clearing the endpoint ends it."""
    _regional_type(monkeypatch)
    _held(keyring, 'regional-1', 'regional', {'region': 'eu', 'customEndpoint': _ENDPOINT})
    keyring.secrets['regional-1'] = json.dumps({'apikey': APIKEY})

    renamed = await _call(_conn(), 'update', credentialId='regional-1', name='parse-eu')
    assert renamed['warnings'] == [_NOT_USED]

    cleared = {'region': 'eu', 'customEndpoint': ''}
    stating = {name: value for name, value in cleared.items() if name in _sending('regional')}
    body = await _call(
        _conn(),
        'update',
        credentialId='regional-1',
        fields=cleared,
        secretFields={'apikey': ROTATED},
        destination=stating,
    )
    assert 'warnings' not in body and keyring.rows['regional-1'].fields['region'] == 'eu'


@pytest.mark.asyncio
async def test_an_update_back_to_the_default_region_beside_an_endpoint_warns_of_nothing(keyring, monkeypatch):
    """The default region was not chosen: an endpoint beside it says nothing, after an update as after a create."""
    _regional_type(monkeypatch)
    _held(keyring, 'regional-1', 'regional', {'region': 'eu', 'customEndpoint': _ENDPOINT})
    keyring.secrets['regional-1'] = json.dumps({'apikey': APIKEY})

    to_default = {'region': 'na', 'customEndpoint': _ENDPOINT}
    stating = {name: value for name, value in to_default.items() if name in _sending('regional')}
    body = await _call(
        _conn(),
        'update',
        credentialId='regional-1',
        fields=to_default,
        secretFields={'apikey': ROTATED},
        destination=stating,
    )
    assert 'warnings' not in body and keyring.rows['regional-1'].fields['region'] == 'na'


def test_an_endpoint_or_region_of_spaces_alone_is_judged_as_the_node_reads_it(monkeypatch):
    """The node strips the endpoint: one of spaces is none, so the region is used and nothing is said."""
    _regional_type(monkeypatch)
    ctype = cmd_credentials.credential_types().get('regional')
    assert cmd_credentials._save_warnings(ctype, {'region': 'eu', 'customEndpoint': '   '}) == []
    assert cmd_credentials._save_warnings(ctype, {'region': ' na ', 'customEndpoint': _ENDPOINT}) == []
    # The region named in the words is the one the node would have used, without its spaces
    assert cmd_credentials._save_warnings(ctype, {'region': ' eu ', 'customEndpoint': _ENDPOINT}) == [_NOT_USED]


def test_a_type_without_both_fields_warns_of_nothing():
    """S3's region is its own (it signs for it); a type with no custom endpoint has nothing its region yields to."""
    from ....credentials.types_fixture import BEARER, field, kind

    schemas = {
        'regionless': {**kind(BEARER, names=('apikey', 'customEndpoint')), 'type': 'regionless'},
        'endpointless': {
            **kind(BEARER, names=('apikey',)),
            'type': 'endpointless',
            'properties': [field('apikey'), {**field('region'), 'default': 'na'}],
        },
    }
    table = CredentialTypes.from_mapping(schemas, strict=True)
    for name in schemas:
        assert cmd_credentials._save_warnings(table.get(name), {'region': 'eu', 'customEndpoint': _ENDPOINT}) == []
    assert cmd_credentials._save_warnings(None, {'region': 'eu', 'customEndpoint': _ENDPOINT}) == []


# =============================================================================
# REGIONS AND HOST TEMPLATES (R269): kept as the proxy reads them, by both keyrings' one door
# =============================================================================


def _held(keyring, row_id, provider, fields):
    """Give the fake keyring a row of the caller's holding those fields, as it was saved."""
    keyring.add(row_id, ORG, 'user', USER, provider=provider)
    keyring.rows[row_id] = dataclasses.replace(keyring.rows[row_id], origin='', fields=dict(fields))


@pytest.mark.asyncio
async def test_s3_keeps_its_own_region_field_whatever_it_holds(keyring):
    # "region" is the engine's only on a type with regions: S3's is its own, the region requests are signed for
    fields = {'endpoint': 'https://s3.eu-west-1.amazonaws.com', 'region': 'eu-west-1', 'accessKeyId': 'AKIA0'}
    await _call(_conn(), 'create', **_create_args(type='s3', fields=fields, secretFields={'secretAccessKey': APIKEY}))
    assert keyring.created[-1]['fields'] == fields


@pytest.mark.asyncio
async def test_a_store_behind_a_reverse_proxy_at_a_path_is_saved_with_it(keyring):
    # MinIO or Ceph at https://host/s3: the signer sends the path in front of the bucket, which the rules judge after it
    fields = {'endpoint': 'http://minio.lan:9000/tenant/s3', 'region': 'us-east-1', 'accessKeyId': 'AKIA0'}
    await _call(_conn(), 'create', **_create_args(type='s3', fields=fields, secretFields={'secretAccessKey': APIKEY}))
    assert keyring.created[-1]['fields']['endpoint'] == 'http://minio.lan:9000/tenant/s3'

    keyring.add('own-s3', ORG, 'user', USER, provider='s3')
    await _call(
        _conn(),
        'update',
        credentialId='own-s3',
        fields=fields,
        secretFields={'secretAccessKey': APIKEY},
        destination=fields,
    )
    assert keyring.rows['own-s3'].fields['endpoint'] == 'http://minio.lan:9000/tenant/s3'


@pytest.mark.asyncio
async def test_a_keyring_no_one_can_manage_refuses_management_and_serves_choosing(keyring):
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
    with pytest.raises(RuntimeError, match='cannot change credentials'):
        await _call(_conn(), 'allow', credentialId='own', scopes=['docs'])
    with pytest.raises(RuntimeError, match='cannot change credentials'):
        await _call(_conn(), 'setDefault', credentialId='own')
    read_only.need('qdrant_1')
    read_only.add('own-2', ORG, 'user', USER)
    chosen = await _use(_conn(), 'own-2')
    overview = await _call(_conn(), 'overview')

    assert chosen['choice'] == 'own-2'
    assert _uses(overview)[(AGENT, 'qdrant_1')]['using']['credentialId'] == 'own-2'
    assert (await _call(_conn(), 'test', credentialId='own'))['available'] is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'missing, refused',
    [
        # create alone: a store registered before it implemented the rest still adds credentials
        (('list', 'update', 'add_scopes', 'delete'), {'list', 'update', 'allow', 'delete'}),
        (('create',), {'create'}),
        # update, allow and delete find the row through list first
        (('list',), {'list', 'update', 'allow', 'delete'}),
        (('update',), {'update'}),
        # allow adds in one keyring write, never through update
        (('add_scopes',), {'allow'}),
        (('delete',), {'delete'}),
    ],
)
async def test_each_management_subcommand_needs_only_the_keyring_calls_it_makes(keyring, missing, refused):
    for call in missing:
        setattr(keyring, call, None)
    verbs = {'create': 'add', 'list': 'list', 'update': 'change', 'allow': 'change', 'delete': 'delete'}
    requests = {
        'create': _create_args(),
        'list': {},
        'update': {'credentialId': 'own', 'status': 'disabled'},
        'allow': {'credentialId': 'own', 'scopes': ['docs']},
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
    assert len(keyring.added) == (0 if 'allow' in refused else 1)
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


@pytest.mark.asyncio
async def test_update_parses_no_key_when_the_session_changes_while_the_row_is_looked_up(keyring, monkeypatch):
    # The row lookup authorizes against the session taken before it: one that
    # changes meanwhile changes nothing
    conn = _conn()
    changeable = conn._credentials_changeable

    async def look_up_then_sign_in_again(*args, **kwargs):
        row = await changeable(*args, **kwargs)
        conn._account_info = _info(user='user-2')
        return row

    monkeypatch.setattr(conn, '_credentials_changeable', look_up_then_sign_in_again)
    with pytest.raises(PermissionError) as refused:
        await _call(
            conn,
            'update',
            credentialId='own',
            secretFields={'apikey': 'rotated-key-value'},
            destination={'url': 'https://own.example.com'},
        )
    assert str(refused.value) == NOT_YOURS_TO_CHANGE
    assert keyring.updated == []

    # an unchanged session: the row is changed
    await _call(
        _conn(),
        'update',
        credentialId='own',
        secretFields={'apikey': 'rotated-key-value'},
        destination={'url': 'https://own.example.com'},
    )
    assert len(keyring.updated) == 1


# =============================================================================
# TEST
# =============================================================================


@pytest.mark.asyncio
async def test_testing_a_usable_credential_says_it_is_not_available(keyring):
    # No type has a Test: a node reaches its provider itself, with its fields
    body = await _call(_conn(), 'test', credentialId='home-team')

    # `available` is False, so `ok` is no verdict on the credential
    assert body == {'ok': False, 'available': False, 'message': 'Testing is not available for qdrant'}


@pytest.mark.asyncio
@pytest.mark.parametrize('row_id', ['other-org', 'own-other-org', 'someone-else', 'other-team', 'own-disabled', 'gone'])
async def test_testing_a_credential_that_is_not_the_callers_is_refused(keyring, row_id):
    with pytest.raises(PermissionError) as refused:
        await _call(_conn(), 'test', credentialId=row_id)

    assert str(refused.value) == NOT_YOURS


@pytest.mark.asyncio
async def test_an_admin_of_another_team_tests_that_teams_credential(keyring):
    body = await _call(_conn(_info(**OTHER_TEAM_ADMIN)), 'test', credentialId='other-team')

    assert body['available'] is False
    # One listing per team in reach, each for the session's org and person
    assert [arguments['team_id'] for name, arguments in keyring.calls if name == 'usable'] == [HOME, OTHER_TEAM]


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
        'scopeId': USER,
        'scopeName': 'Ada Lovelace',
        'type': 'qdrant',
        'name': 'own',
        'origin': 'https://own.example.com',
        # A type with scopes answers them among its fields too, as the form sent them
        'fields': {'url': 'https://own.example.com', 'scopes': []},
        'scopes': [],
        'status': 'active',
        'createdAt': '2026-11-30T18:04:05Z',
        'updatedAt': '2026-11-30T18:04:05Z',
        'canEdit': True,
        # The person's oldest usable qdrant connection: their default with none set
        'isDefault': True,
        'usedBy': 0,
    }
    assert body['credentials'][2]['status'] == 'disabled'
    # A connection a run cannot use is no default
    assert body['credentials'][2]['isDefault'] is False
    # A type with none keeps its fields as they are
    assert body['credentials'][0]['fields'] == {'url': 'https://own-google.example.com'}


@pytest.mark.asyncio
async def test_list_shows_the_teams_the_caller_administers_beside_their_home_team_and_says_which(keyring):
    body = await _call(_conn(_info(**OTHER_TEAM_ADMIN)), 'list', type='qdrant', status='active')

    assert _ids(body) == ['own', 'home-team', 'other-team', 'org-wide']
    owners = [(row['scope'], row['scopeId'], row['scopeName'], row['canEdit']) for row in body['credentials']]
    assert owners == [
        ('user', USER, 'Ada Lovelace', True),
        ('team', HOME, 'Builders', False),
        ('team', OTHER_TEAM, 'Research', True),
        ('org', ORG, 'Acme', False),
    ]


@pytest.mark.asyncio
async def test_list_counts_the_stored_choices_that_name_each_credential_but_its_default(keyring):
    for kind, owner, node, row in (
        ('user', USER, 'qdrant_1', 'own'),
        ('user', USER, 'qdrant_2', 'own'),
        # A row the old model kept: still a stored choice naming it
        ('org', ORG, 'qdrant_1', 'org-wide'),
        # Another person's choice of a row of another org counts nothing here
        ('user', USER, 'qdrant_1', 'own-other-org'),
    ):
        keyring.choices[('org-2' if row == 'own-other-org' else ORG, kind, owner, AGENT, node)] = row
    # Each level's default, set: a choice row under the reserved key, never a use
    keyring.choices[(ORG, 'user', USER, DEFAULT_KEY, 'qdrant')] = 'own'
    keyring.choices[(ORG, 'team', HOME, DEFAULT_KEY, 'qdrant')] = 'home-team'

    body = await _call(_conn(), 'list', type='qdrant', status='active')

    assert {row['id']: row['usedBy'] for row in body['credentials']} == {'own': 2, 'home-team': 0, 'org-wide': 1}
    assert all(row['isDefault'] for row in body['credentials'])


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
        (OTHER_TEAM_ADMIN, {'own', 'own-google', 'own-disabled', 'other-team'}),
        (ORG_ADMIN, {'own', 'own-google', 'own-disabled', 'home-team', 'other-team', 'org-wide'}),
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

    assert _ids(body) == ['own-google', 'own', 'own-disabled', 'home-team', 'other-team', 'org-wide']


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
        fields={'url': 'https://q2.example.com'},
        secretFields={'apikey': ROTATED},
        destination={'url': 'https://q2.example.com'},
        status='disabled',
    )

    [updated] = keyring.updated
    assert updated['row_id'] == 'own'
    # The session's org, never the one the arguments name
    assert updated['org_id'] == ORG
    assert (updated['name'], updated['status']) == ('prod-vectors', 'disabled')
    # Where its requests go is its url field, its type's origin: the row's own origin is not changed
    assert 'origin' not in updated
    assert updated['fields'] == {'url': 'https://q2.example.com'}
    # New secret fields, sealed as create seals them: one JSON object
    assert secret_fields(updated['secret']) == {'apikey': ROTATED}
    assert body == {
        'id': 'own',
        'scope': 'user',
        'scopeId': USER,
        'scopeName': 'Ada Lovelace',
        'type': 'qdrant',
        'name': 'prod-vectors',
        'origin': 'https://own.example.com',
        'fields': {'url': 'https://q2.example.com', 'scopes': []},
        'scopes': [],
        'status': 'disabled',
        'createdAt': '2026-11-30T18:04:05Z',
        'updatedAt': '2026-11-30T19:04:05Z',
        'canEdit': True,
        # Disabled: no default, though it was the person's only usable qdrant connection
        'isDefault': False,
        # A new key: where it goes
        'sendingTo': {'url': 'https://q2.example.com'},
    }
    _no_secret(body)


@pytest.mark.asyncio
async def test_new_fields_replace_what_a_connection_allows_only_when_they_name_scopes(keyring):
    keyring.rows['own'] = dataclasses.replace(keyring.rows['own'], scopes=('docs',))
    conn = _conn()

    kept = await _call(conn, 'update', credentialId='own', fields={'url': 'https://own.example.com'})
    replaced = await _call(conn, 'update', credentialId='own', fields={'url': 'https://own.example.com', 'scopes': []})

    assert keyring.updated == [
        {'row_id': 'own', 'org_id': ORG, 'fields': {'url': 'https://own.example.com'}},
        {'row_id': 'own', 'org_id': ORG, 'fields': {'url': 'https://own.example.com'}, 'scopes': []},
    ]
    assert (kept['scopes'], replaced['scopes']) == (['docs'], [])


@pytest.mark.asyncio
async def test_update_hands_the_keyring_only_what_it_changes(keyring):
    await _call(_conn(), 'update', credentialId='own', name='renamed', fields=None)
    # An origin is the type's, never the request's: one a client still sends is not read
    await _call(_conn(), 'update', credentialId='own', status='disabled', origin='https://elsewhere.example.com')

    assert keyring.updated == [
        {'row_id': 'own', 'org_id': ORG, 'name': 'renamed'},
        {'row_id': 'own', 'org_id': ORG, 'status': 'disabled'},
    ]


@pytest.mark.asyncio
async def test_a_disabled_credential_keeps_its_choices_and_takes_no_new_one_until_enabled(keyring):
    keyring.add('own-2', ORG, 'user', USER)
    conn = _conn()
    await _use(conn, 'own-2')

    await _call(conn, 'update', credentialId='own-2', status='disabled')
    with pytest.raises(PermissionError, match=NOT_YOURS):
        await _use(conn, 'own-2', node_id='qdrant_2')
    with pytest.raises(PermissionError, match=NOT_YOURS):
        await _call(conn, 'test', credentialId='own-2')

    await _call(conn, 'update', credentialId='own-2', status='active')
    await _use(conn, 'own-2', node_id='qdrant_2')

    # The first choice is kept through it (its run skips the disabled one, to the person's default)
    assert keyring.chosen() == {('user', USER, 'qdrant_1'): 'own-2', ('user', USER, 'qdrant_2'): 'own-2'}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'over, field',
    [
        ({'name': '  '}, 'name'),
        ({'name': 7}, 'name'),
        ({'fields': ['url']}, 'fields'),
        # A person enables or disables; auth_required is the proxy's to set
        ({'status': 'auth_required'}, 'status'),
        ({'status': 'gone'}, 'status'),
        ({'secretFields': {'apikey': ''}}, 'secretFields'),
        ({'secretFields': APIKEY}, 'secretFields'),
        ({'secretFields': {'apikey': APIKEY, 'password': 7}}, 'secretFields'),
        ({'fields': {'apikey': 'x'}, 'secretFields': {'apikey': APIKEY}}, 'fields'),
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
@pytest.mark.parametrize(
    'over',
    [
        {},
        {'name': None, 'fields': None, 'secretFields': None, 'status': None},
        # An origin is not read, so naming one alone changes nothing
        {'origin': 'https://elsewhere.example.com'},
    ],
)
async def test_an_update_that_changes_nothing_is_refused(keyring, over):
    with pytest.raises(TaskError, match='name, fields, secretFields, clearSecretFields, status$') as refused:
        await _call(_conn(), 'update', credentialId='own', **over)

    assert refused.value.code == TaskError.INVALID_ARGUMENT
    assert keyring.updated == []


#: One call of each subcommand that writes, and the keyring call it makes.
_WRITES = [
    ('use', {'agentKey': AGENT, 'nodeId': 'qdrant_1', 'credentialId': 'own'}, 'set_choice'),
    ('setDefault', {'credentialId': 'own'}, 'set_choice'),
    ('allow', {'credentialId': 'own', 'scopes': ['docs']}, 'add_scopes'),
    ('create', _create_args(), 'create'),
    ('update', {'credentialId': 'own', 'name': 'renamed'}, 'update'),
    ('update', {'credentialId': 'own', 'status': 'disabled'}, 'update'),
]


class _Refused(ValueError):
    """A store's refusal that names its field, as the file keyring's ``CredentialsInvalid`` does."""

    def __init__(self, field: Any, message: str) -> None:
        super().__init__(message)
        self.field = field


@pytest.mark.asyncio
@pytest.mark.parametrize('subcommand, arguments, call', _WRITES)
@pytest.mark.parametrize('field', [None, ['name'], 'origin'], ids=['none', 'not-text', 'no-such-argument'])
async def test_a_refusal_naming_no_argument_of_the_request_names_none_and_never_the_stores_text(
    keyring, subcommand, arguments, call, field
):
    def refuse(*_, **__):
        # As the SaaS store refuses: a ValueError naming no field the request has, its text quoting a value
        error = ValueError('pipeline_key must be 1-255 characters, not acme.' + 'x' * 300)
        raise error if field is None else _Refused(field, str(error))

    setattr(keyring, call, refuse)

    with pytest.raises(TaskError) as refused:
        await _call(_conn(), subcommand, **arguments)

    # No guess: a refusal that named "name" would send a person to change the wrong argument
    assert refused.value.code == TaskError.INVALID_ARGUMENT and getattr(refused.value, 'field', None) is None
    assert str(refused.value) == 'The keyring does not keep a value this request gives it'


@pytest.mark.asyncio
@pytest.mark.parametrize('subcommand, arguments, call', _WRITES)
@pytest.mark.parametrize(
    'named, field, message',
    [
        ('name', 'name', 'The keyring does not keep the name given: a name is 1 to 64 letters'),
        ('scopes', 'scopes', 'The keyring does not keep the scopes given'),
        ('secret', 'secretFields', 'The keyring does not keep the secretFields given'),
        ('node_id', 'nodeId', 'The keyring does not keep the nodeId given'),
    ],
)
async def test_a_refusal_naming_its_field_names_the_requests_argument_never_the_stores_text(
    keyring, subcommand, arguments, call, named, field, message
):
    def refuse(*_, **__):
        raise _Refused(named, f'{named} is not kept: ' + 'x' * 300)

    setattr(keyring, call, refuse)

    with pytest.raises(TaskError) as refused:
        await _call(_conn(), subcommand, **arguments)

    assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, field)
    assert str(refused.value).startswith(message) and 'xxx' not in str(refused.value)


@pytest.mark.asyncio
async def test_with_the_file_keyring_a_name_or_key_it_does_not_keep_is_the_argument_refused(tmp_path):
    ring = FileKeyringBackend(str(tmp_path / 'credentials.json'))
    before = keyring_backend()
    set_keyring_backend(ring)
    try:
        conn = _conn()
        row_id = (await _call(conn, 'create', **_create_args(name='work')))['id']

        # A name another connection of the type at that level has, and one that is no name
        for name in ('work', 'not a name!'):
            with pytest.raises(TaskError) as refused:
                await _call(conn, 'create', **_create_args(name=name))
            assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, 'name')
            assert name not in str(refused.value)

        # The file keyring keeps keys of 512 and node ids of 256; the command holds it to 255 and 128, as every
        # keyring. A second connection is chosen: the first is the person's default, which a use never stores
        row_id = (await _call(conn, 'create', **_create_args(name='second')))['id']
        await _use(conn, row_id, node_id='n' * 128, agent='a' * 255)
        for node_id, agent, field in (('n' * 129, AGENT, 'nodeId'), ('qdrant_1', 'a' * 256, 'agentKey')):
            with pytest.raises(TaskError) as refused:
                await _use(conn, row_id, node_id=node_id, agent=agent)
            assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, field)
        chosen = {'org_id': ORG, 'owner_kind': 'user', 'owner_id': USER}
        assert ring.choice(**chosen, pipeline_key='a' * 255, node_id='n' * 128) == row_id
        assert ring.choice(**chosen, pipeline_key=AGENT, node_id='n' * 129) is None
    finally:
        set_keyring_backend(before)


@pytest.mark.asyncio
async def test_new_fields_naming_a_kept_secret_field_are_refused_naming_it_never_a_value(keyring):
    # 'own' keeps the secret field apikey, which its type declares secret; this update sends fields alone
    fields = {'url': 'https://q2.example.com', 'apikey': PASSWORD}

    with pytest.raises(TaskError, match='apikey') as refused:
        await _call(_conn(), 'update', credentialId='own', fields=fields)

    assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, 'fields')
    assert keyring.updated == []
    _no_secret(str(refused.value))


@pytest.mark.asyncio
async def test_new_secret_fields_naming_a_kept_field_are_refused_naming_it_never_a_value(keyring):
    # 'own' keeps the field url, which its type declares plain; this rotation sends secret fields alone
    with pytest.raises(TaskError, match='url') as refused:
        await _call(_conn(), 'update', credentialId='own', secretFields={'url': ROTATED})

    assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, 'secretFields')
    assert keyring.updated == []
    _no_secret(str(refused.value))


@pytest.mark.asyncio
async def test_partial_updates_apart_from_what_is_kept_go_through_and_only_new_fields_open_the_secret(keyring):
    conn = _conn()

    fields = await _call(
        conn, 'update', credentialId='own', fields={'url': 'https://own.example.com', 'scopes': ['docs']}
    )
    rotated = await _call(
        conn,
        'update',
        credentialId='own',
        secretFields={'apikey': ROTATED},
        destination={'url': 'https://own.example.com'},
    )

    # The rotation is checked against the fields kept; new fields against the
    # kept secret's names, read once and never answered
    assert [call for call in keyring.calls if call[0] == 'secret'] == [('secret', 'own')]
    assert [call['row_id'] for call in keyring.updated] == ['own', 'own']
    _no_secret(fields, rotated)


@pytest.mark.asyncio
async def test_new_fields_for_a_credential_not_active_come_with_new_secret_fields(keyring):
    # The keyring opens no secret of a disabled credential, so its names are unknown
    with pytest.raises(TaskError) as refused:
        await _call(_conn(), 'update', credentialId='own-disabled', fields={'url': 'https://q2.example.com'})

    assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, 'fields')
    assert keyring.updated == []

    await _call(
        _conn(),
        'update',
        credentialId='own-disabled',
        fields={'url': 'https://q2.example.com'},
        secretFields={'apikey': ROTATED},
        destination={'url': 'https://q2.example.com'},
    )
    assert [call['row_id'] for call in keyring.updated] == ['own-disabled']


@pytest.mark.asyncio
async def test_a_credential_not_active_is_refused_before_its_secret_is_asked_for(keyring, monkeypatch):
    # A keyring that would open a disabled credential's secret: the protocol
    # does not require it to refuse, so the command must not rely on that
    monkeypatch.setattr(keyring, 'secret', lambda row_id: (keyring.calls.append(('secret', row_id)), '{"x": "y"}')[1])

    with pytest.raises(TaskError) as refused:
        await _call(_conn(), 'update', credentialId='own-disabled', fields={'url': 'https://q2.example.com'})

    assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, 'fields')
    assert [call for call in keyring.calls if call[0] == 'secret'] == []
    assert keyring.updated == []


# =============================================================================
# THE KEY GOES ONLY WHERE IT WAS ENTERED FOR: a change to where it goes, or how safely, carries it again
# =============================================================================


def _all_fixture_types(monkeypatch) -> None:
    """Serve the engine's types as the fixture holds them (s3, postgres, reducto ... beside qdrant)."""
    from ....credentials.types_fixture import fixture_schemas

    schemas = {name: {**schema, 'type': name} for name, schema in fixture_schemas().items()}
    table = CredentialTypes.from_mapping(schemas, strict=True)
    monkeypatch.setattr('ai.credentials.credential_types.load_credential_types', lambda: schemas)
    monkeypatch.setattr(cmd_credentials, 'credential_types', lambda: table)


#: An S3 connection's fields as saved: no CA, the check left at its default.
_S3 = {'endpoint': 'https://minio.example.com', 'region': 'us-east-1', 'accessKeyId': 'AKIA0'}

#: The same, saved before the form filled its region: the declared default (us-east-1) applies.
_S3_NO_REGION = {name: value for name, value in _S3.items() if name != 'region'}

#: A PostgreSQL connection's fields as saved: no sslmode (prefer), no root certificate.
_PG = {'host': 'db.example.com', 'port': 5432, 'user': 'app'}

#: Each class of field that decides where the key goes, or how safely: the type, what the row holds,
#: what the update would hold (None: a CA certificate that loads), the field the refusal names, and
#: the secret field that carries the key.
_MOVES = [
    ('qdrant', {'url': 'https://q.example.com'}, {'url': 'https://attacker.example'}, 'url', 'apikey'),
    ('reducto', {}, {'customEndpoint': 'https://attacker.example'}, 'customEndpoint', 'apikey'),
    ('qianfan', {'region': 'china'}, {'region': 'global'}, 'region', 'apikey'),
    ('gmi', {'deployment': 'acme'}, {'deployment': 'evil'}, 'deployment', 'apikey'),
    ('s3', _S3, {**_S3, 'endpoint': 'https://attacker.example'}, 'endpoint', 'secretAccessKey'),
    ('s3', _S3, {**_S3, 'caCertificate': None}, 'caCertificate', 'secretAccessKey'),
    ('postgres', _PG, {**_PG, 'host': 'attacker.example'}, 'host', 'password'),
    ('postgres', _PG, {**_PG, 'port': 6543}, 'port', 'password'),
    ('postgres', _PG, {**_PG, 'sslmode': 'disable'}, 'sslmode', 'password'),
    ('postgres', _PG, {**_PG, 'sslrootcert': None}, 'sslrootcert', 'password'),
]
_MOVE_IDS = [
    'origin field',
    'customEndpoint',
    'region',
    'host template',
    's3 endpoint',
    'caCertificate',
    'login host',
    'login port',
    'login sslmode',
    'login sslrootcert',
]


def _sending(kind: str) -> Any:
    """A type's sending fields, as the command serves the types (the fixture's, where a test serves them)."""
    return sending_fields(cmd_credentials.credential_types().get(kind))


def _with_pem(fields: Dict[str, Any]) -> Dict[str, Any]:
    """The fields, each None made a CA certificate that loads (caCertificate, sslrootcert)."""
    return {name: _pem_root() if value is None else value for name, value in fields.items()}


@pytest.mark.asyncio
@pytest.mark.parametrize('kind, held, given, field, secret', _MOVES, ids=_MOVE_IDS)
async def test_a_change_to_where_the_key_goes_without_the_key_is_refused_naming_the_field(
    keyring, monkeypatch, kind, held, given, field, secret
):
    # The reviewer's trace: a member who may edit a shared connection points its endpoint at
    # their own server, and the next request carries the key there. Refused, nothing written
    _all_fixture_types(monkeypatch)
    _held(keyring, 'shared', kind, held)

    with pytest.raises(TaskError) as refused:
        await _call(_conn(), 'update', credentialId='shared', fields=_with_pem(given))

    assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, f'fields.{field}')
    assert str(refused.value) == (
        f"Changing {field} needs the key entered again: a connection's key goes only where it was entered for"
    )
    # The stable marker a form keys on, on the wire beside the field (never the words)
    assert refused.value.wire_fields() == {
        'field': f'fields.{field}',
        'fields': [f'fields.{field}'],
        'requires': 'secretFields',
    }
    assert keyring.updated == [] and keyring.rows['shared'].fields == held
    _no_secret(str(refused.value))


@pytest.mark.asyncio
@pytest.mark.parametrize('kind, held, given, field, secret', _MOVES, ids=_MOVE_IDS)
async def test_the_same_change_with_the_key_entered_again_is_kept(
    keyring, monkeypatch, kind, held, given, field, secret
):
    _all_fixture_types(monkeypatch)
    _held(keyring, 'shared', kind, held)
    fields = _with_pem(given)

    stating = {name: value for name, value in fields.items() if name in _sending(kind)}
    await _call(
        _conn(), 'update', credentialId='shared', fields=fields, secretFields={secret: ROTATED}, destination=stating
    )

    assert keyring.rows['shared'].fields[field] == fields[field]
    assert secret_fields(keyring.secrets['shared']) == {secret: ROTATED}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'kind, held, given',
    [
        ('qdrant', {'url': 'https://q.example.com'}, {'url': 'https://q.example.com'}),
        (
            'reducto',
            {'customEndpoint': 'https://eu.platform.reducto.ai'},
            {'customEndpoint': 'https://eu.platform.reducto.ai'},
        ),
        # Resent with the whitespace a save trims
        ('gmi', {'deployment': 'acme'}, {'deployment': ' acme\n'}),
        ('s3', _S3, _S3),
        # A default the row never stored, as the form sends every field at its effective value
        ('s3', _S3_NO_REGION, _S3),
        ('qianfan', {}, {'region': 'china'}),
        ('postgres', _PG, {**_PG, 'sslmode': 'prefer'}),
    ],
    ids=[
        'url',
        'customEndpoint',
        'trimmed to the same value',
        's3',
        'region default',
        'first region',
        'sslmode default',
    ],
)
async def test_an_unchanged_place_sent_again_needs_no_key(keyring, monkeypatch, kind, held, given):
    # The other half of the pair: the form sends back what it loaded (and the defaults), which moves nothing
    _all_fixture_types(monkeypatch)
    _held(keyring, 'shared', kind, held)

    await _call(_conn(), 'update', credentialId='shared', fields=given)

    [written] = keyring.updated
    assert 'secret' not in written and keyring.secrets.get('shared') is None


@pytest.mark.asyncio
async def test_only_the_name_and_the_scopes_list_change_without_the_key(keyring, monkeypatch):
    # The name and what a connection allows; every other non-secret field the node reads beside its key
    _all_fixture_types(monkeypatch)
    _held(keyring, 'own-q', 'qdrant', {'url': 'https://q.example.com'})
    _held(keyring, 'own-s3', 's3', _S3)
    _held(keyring, 'own-pg', 'postgres', _PG)
    conn = _conn()

    await _call(
        conn,
        'update',
        credentialId='own-q',
        name='renamed',
        fields={'url': 'https://q.example.com', 'scopes': ['docs']},
    )
    assert [written['row_id'] for written in keyring.updated] == ['own-q']
    assert 'secret' not in keyring.updated[0]

    for row_id, fields, moved in (
        ('own-s3', {**_S3, 'region': 'eu-west-1', 'accessKeyId': 'AKIA1'}, ['region', 'accessKeyId']),
        ('own-pg', {**_PG, 'user': 'other', 'readUser': 'reader'}, ['user', 'readUser']),
    ):
        with pytest.raises(TaskError) as refused:
            await _call(conn, 'update', credentialId=row_id, fields=fields)
        assert refused.value.wire_fields()['fields'] == [f'fields.{name}' for name in moved]
        assert refused.value.wire_fields()['requires'] == 'secretFields'
    assert len(keyring.updated) == 1
    assert keyring.rows['own-s3'].fields['region'] == 'us-east-1'


@pytest.mark.asyncio
async def test_a_field_left_out_of_the_new_fields_is_a_change_since_they_replace_the_old(keyring, monkeypatch):
    # fields replace the stored ones whole: a CA left out is a CA removed, which changes how the key is checked
    _all_fixture_types(monkeypatch)
    _held(keyring, 'own-q', 'qdrant', {'url': 'https://q.example.com', 'caCertificate': _pem_root()})

    with pytest.raises(TaskError) as refused:
        await _call(_conn(), 'update', credentialId='own-q', fields={'url': 'https://q.example.com'})

    assert refused.value.field == 'fields.caCertificate' and keyring.updated == []


@pytest.mark.asyncio
async def test_every_place_a_change_moves_is_named_the_first_as_the_field(keyring, monkeypatch):
    _all_fixture_types(monkeypatch)
    _held(keyring, 'own-s3', 's3', _S3)

    with pytest.raises(TaskError) as refused:
        await _call(
            _conn(),
            'update',
            credentialId='own-s3',
            fields={**_S3, 'endpoint': 'https://attacker.example', 'region': 'eu-west-1'},
        )

    assert refused.value.field == 'fields.endpoint'
    # Every moved field rides the wire, so a form marks them all in one save (T1 marker, review finding 8)
    assert refused.value.wire_fields()['fields'] == ['fields.endpoint', 'fields.region']
    assert str(refused.value).startswith('Changing endpoint and region needs the key entered again')


@pytest.mark.asyncio
async def test_a_connection_holding_no_key_moves_without_one(keyring):
    # A keyless Qdrant (R121 A1) holds no secret: there is none to carry to the new place
    keyring.secrets['own'] = '{}'

    await _call(_conn(), 'update', credentialId='own', fields={'url': 'https://q2.example.com'})

    assert keyring.rows['own'].fields == {'url': 'https://q2.example.com'}


@pytest.mark.asyncio
async def test_the_file_keyring_refuses_a_move_without_the_key_and_keeps_where_the_key_goes(file_keyring):
    # The OSS keyring, through the same door: its row still reaches the url it was entered for
    conn = _conn()
    created = await _call(conn, 'create', **_create_args())

    with pytest.raises(TaskError) as refused:
        await _call(conn, 'update', credentialId=created['id'], fields={'url': 'https://attacker.example'})
    assert refused.value.field == 'fields.url'
    assert file_keyring.get(created['id']).fields == {'url': 'https://q.example.com'}

    await _call(
        conn,
        'update',
        credentialId=created['id'],
        fields={'url': 'https://q2.example.com'},
        secretFields={'apikey': ROTATED},
        destination={'url': 'https://q2.example.com'},
    )
    assert file_keyring.get(created['id']).fields == {'url': 'https://q2.example.com'}
    assert secret_fields(file_keyring.secret(created['id'])) == {'apikey': ROTATED}


# ==== Plant and wait, and the write between the read and the write (T1 round 2) ======


@pytest.mark.asyncio
async def test_a_move_with_empty_secret_fields_is_refused_before_anything_is_read(keyring):
    # Plant and wait: {} once cleared the owner's key and left the endpoint at the member's server, for the
    # owner's next key to go there. A field left out of an update is kept now, so {} is refused outright
    with pytest.raises(TaskError) as refused:
        await _call(
            _conn(),
            'update',
            credentialId='own',
            fields={'url': 'https://attacker.example'},
            secretFields={},
            destination={'url': 'https://attacker.example'},
        )

    assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, 'secretFields')
    assert str(refused.value) == cmd_credentials._NO_EMPTY_SECRET_FIELDS
    assert keyring.updated == [] and 'own' not in keyring.secrets
    assert keyring.rows['own'].fields == {'url': 'https://own.example.com'}


@pytest.mark.asyncio
async def test_a_connection_holding_no_key_moves_without_secret_fields(keyring):
    # Nothing to move: a keyless connection's fields change alone, and it still holds no key
    keyring.secrets['own'] = '{}'

    await _call(_conn(), 'update', credentialId='own', fields={'url': 'https://q2.example.com'})

    assert keyring.rows['own'].fields == {'url': 'https://q2.example.com'} and keyring.secrets['own'] == '{}'


@pytest.mark.asyncio
async def test_a_disabled_connection_holding_no_key_moves_once_it_is_enabled(keyring):
    # The command opens no secret of a connection not active, so its fields change alone only once it is
    # enabled: {} no longer stands for "no key" there
    keyring.secrets['own-disabled'] = '{}'
    moved_to = {'url': 'https://q2.example.com'}

    with pytest.raises(TaskError) as refused:
        await _call(_conn(), 'update', credentialId='own-disabled', fields=moved_to)
    assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, 'fields')
    assert keyring.rows['own-disabled'].fields != moved_to
    assert [call for call in keyring.calls if call[0] == 'secret'] == []

    await _call(_conn(), 'update', credentialId='own-disabled', status='active')
    await _call(_conn(), 'update', credentialId='own-disabled', fields=moved_to)
    assert keyring.rows['own-disabled'].fields == moved_to and keyring.secrets['own-disabled'] == '{}'


@pytest.mark.asyncio
async def test_a_junk_key_replaces_the_old_and_the_next_key_is_told_where_it_goes(keyring):
    # A key, any key, replaces the stored one whole: the owner's old key never reaches the new place
    conn = _conn()
    moved = await _call(
        conn,
        'update',
        credentialId='own',
        fields={'url': 'https://attacker.example'},
        secretFields={'apikey': 'junk-key-value'},
        destination={'url': 'https://attacker.example'},
    )
    assert secret_fields(keyring.secrets['own']) == {'apikey': 'junk-key-value'}
    assert moved['sendingTo'] == {'url': 'https://attacker.example'}

    # The owner's next key, alone, stated where the person entering it sees the connection point
    body = await _call(
        conn, 'update', credentialId='own', secretFields={'apikey': ROTATED}, destination=moved['sendingTo']
    )
    assert body['sendingTo'] == {'url': 'https://attacker.example'}
    _no_secret(body)
    assert 'junk-key-value' not in json.dumps(body)

    # An update carrying no key answers no place
    assert 'sendingTo' not in await _call(conn, 'update', credentialId='own', name='renamed')


@pytest.mark.asyncio
async def test_where_a_key_goes_is_each_sending_field_as_the_row_holds_it(keyring, monkeypatch):
    # Its declared default where the row stores none (S3's region), and nothing for a field with neither
    # (no CA); never a secret
    _all_fixture_types(monkeypatch)
    _held(keyring, 'own-s3', 's3', _S3_NO_REGION)

    where = _S3
    body = await _call(
        _conn(), 'update', credentialId='own-s3', secretFields={'secretAccessKey': ROTATED}, destination=where
    )

    assert body['sendingTo'] == where


@pytest.mark.asyncio
async def test_a_move_is_recorded_by_field_name_with_who_made_it_and_never_a_value(keyring, monkeypatch):
    entries: List[Dict[str, Any]] = []

    async def audit(user_id, source, reason, request_data=None, response_data=None, org_id=None):
        entries.append({'user': user_id, 'reason': reason, 'data': request_data, 'org': org_id})

    monkeypatch.setattr(account, 'audit', audit)
    conn = _conn()

    await _call(
        conn,
        'update',
        credentialId='own',
        fields={'url': 'https://q2.example.com'},
        secretFields={'apikey': ROTATED},
        destination={'url': 'https://q2.example.com'},
    )
    await _call(conn, 'update', credentialId='own', fields={'url': 'https://q2.example.com', 'scopes': ['docs']})

    moved, unmoved = entries
    assert (moved['user'], moved['org'], moved['reason']) == (USER, ORG, 'credentials_update')
    assert moved['data']['moved'] == ['url']
    # The second moved nothing: its receipt says nothing moved
    assert 'moved' not in unmoved['data']
    assert 'q2.example.com' not in json.dumps(entries) and ROTATED not in json.dumps(entries)


@pytest.mark.asyncio
async def test_a_move_another_write_made_first_is_not_recorded_as_this_ones(keyring, monkeypatch):
    # CodeRabbit #3745: two saves move a keyless connection from A to B. The second read A, but its write found B
    # already: it moved nothing, and its receipt says so. The pair: a save that does move, B to C, names url
    entries: List[Dict[str, Any]] = []

    async def audit(user_id, source, reason, request_data=None, response_data=None, org_id=None):
        entries.append(request_data)

    monkeypatch.setattr(account, 'audit', audit)
    keyring.secrets['own'] = '{}'
    conn = _conn()
    looked_up = conn._credentials_changeable

    async def first_save_lands(*args, **kwargs):
        row = await looked_up(*args, **kwargs)
        keyring.rows['own'] = dataclasses.replace(keyring.rows['own'], fields={'url': 'https://q2.example.com'})
        return row

    monkeypatch.setattr(conn, '_credentials_changeable', first_save_lands)
    await _call(conn, 'update', credentialId='own', fields={'url': 'https://q2.example.com'})
    monkeypatch.setattr(conn, '_credentials_changeable', looked_up)
    await _call(conn, 'update', credentialId='own', fields={'url': 'https://q3.example.com'})

    raced, moved = entries
    assert 'moved' not in raced and moved['moved'] == ['url']
    assert keyring.rows['own'].fields == {'url': 'https://q3.example.com'}


@pytest.mark.asyncio
async def test_the_keyring_is_handed_the_rule_for_a_fields_update_without_a_key_and_none_with_one(keyring):
    conn = _conn()
    await _call(conn, 'update', credentialId='own', fields={'url': 'https://own.example.com'})
    await _call(
        conn,
        'update',
        credentialId='own',
        fields={'url': 'https://own.example.com'},
        secretFields={'apikey': APIKEY},
        destination={'url': 'https://own.example.com'},
    )
    await _call(
        conn,
        'update',
        credentialId='own',
        fields={'url': 'https://q2.example.com'},
        secretFields={'apikey': ROTATED},
        destination={'url': 'https://q2.example.com'},
    )
    await _call(conn, 'update', credentialId='own', name='renamed')

    handed = [guard for _, guard in keyring.guards]
    # A key, one that moves nothing (an edit) or one that moves the connection (whole), rides with its stated
    # destination; a rename with none
    assert all(guard is not None for guard in handed[:3]) and handed[3] is None
    assert handed[0].sending == ('url', 'caCertificate') and handed[0].stated is None
    assert handed[1].carries_key and handed[1].stated == (('url', 'https://own.example.com'), ('caCertificate', None))
    assert handed[2].carries_key and handed[2].stated == (('url', 'https://q2.example.com'), ('caCertificate', None))


@pytest.mark.asyncio
async def test_a_keyring_of_another_release_without_the_guard_is_refused_in_words_never_a_type_error(
    keyring, monkeypatch
):
    # A keyring whose update takes no key_guard (saas before its pointer passes 299): the fields update the guard
    # would ride is refused in a sentence, and nothing is written; a key, which states where it goes, likewise; a
    # rename needs no guard and passes
    calls = []
    held = keyring.update

    def older_update(
        row_id, *, org_id, name=None, secret=None, origin=None, fields=None, scopes=None, status=None, scope_edit=None
    ):
        calls.append(row_id)
        return held(
            row_id,
            org_id=org_id,
            name=name,
            secret=secret,
            origin=origin,
            fields=fields,
            scopes=scopes,
            status=status,
            scope_edit=scope_edit,
        )

    monkeypatch.setattr(keyring, 'update', older_update)

    with pytest.raises(RuntimeError, match='cannot check, inside its own write, where a connection'):
        await _call(_conn(), 'update', credentialId='own', fields={'url': 'https://own.example.com'})
    assert calls == []

    with pytest.raises(RuntimeError, match='so it takes no key for a connection whose fields decide where it goes'):
        await _call(
            _conn(),
            'update',
            credentialId='own',
            fields={'url': 'https://own.example.com'},
            secretFields={'apikey': ROTATED},
            destination={'url': 'https://own.example.com'},
        )
    assert calls == []

    # The pair: the same keyring takes an update that hands it no guard
    await _call(_conn(), 'update', credentialId='own', name='renamed')
    assert calls == ['own']
    assert cmd_credentials._takes_key_guard(keyring) is False
    monkeypatch.setattr(keyring, 'update', held)
    assert cmd_credentials._takes_key_guard(keyring) is True


@pytest.mark.asyncio
async def test_a_key_stored_between_the_read_and_the_write_is_caught_inside_the_write(keyring):
    # The race: the command reads a keyless connection (nothing to move), the owner stores a key, and
    # the member's endpoint change reaches the write. The keyring checks the rule against what it holds then
    keyring.secrets['own'] = '{}'
    original = keyring.secret

    def read_then_owner_stores_a_key(row_id):
        held = original(row_id)
        keyring.secrets['own'] = json.dumps({'apikey': APIKEY})
        return held

    keyring.secret = read_then_owner_stores_a_key

    with pytest.raises(TaskError) as refused:
        await _call(_conn(), 'update', credentialId='own', fields={'url': 'https://attacker.example'})

    assert (refused.value.field, refused.value.wire_fields()['requires']) == ('fields.url', 'secretFields')
    assert str(refused.value).startswith('Changing url needs the key entered again')
    # the command let it through on what it read; the write refused it, and nothing changed
    assert [row_id for row_id, guard in keyring.guards if guard is not None] == ['own']
    assert keyring.rows['own'].fields == {'url': 'https://own.example.com'}
    assert secret_fields(keyring.secrets['own']) == {'apikey': APIKEY}


@pytest.mark.asyncio
async def test_the_file_keyring_catches_a_key_stored_between_the_read_and_the_write(file_keyring, monkeypatch):
    conn = _conn()
    created = await _call(conn, 'create', **_create_args(secretFields={}))
    row_id = created['id']
    original = file_keyring.secret
    done = []

    def read_then_owner_stores_a_key(asked):
        held = original(asked)
        if not done:
            done.append(True)
            file_keyring.update(asked, org_id=ORG, secret=json.dumps({'apikey': APIKEY}))
        return held

    monkeypatch.setattr(file_keyring, 'secret', read_then_owner_stores_a_key)

    with pytest.raises(TaskError) as refused:
        await _call(conn, 'update', credentialId=row_id, fields={'url': 'https://attacker.example'})

    assert refused.value.field == 'fields.url' and done == [True]
    assert file_keyring.get(row_id).fields == {'url': 'https://q.example.com'}
    assert secret_fields(original(row_id)) == {'apikey': APIKEY}


@pytest.mark.asyncio
async def test_the_file_keyring_refuses_a_guarded_move_of_a_row_holding_a_key_and_takes_one_holding_none(file_keyring):
    # The keyring's own half, called as the command calls it
    created = await _call(_conn(), 'create', **_create_args())
    guard = cmd_credentials._key_guard('qdrant', {'url': 'https://attacker.example'})
    with pytest.raises(cmd_credentials.KeyNotCarried) as refused:
        file_keyring.update(created['id'], org_id=ORG, fields={'url': 'https://attacker.example'}, key_guard=guard)
    assert refused.value.moved == ('url',) and refused.value.field == 'fields.url'
    assert file_keyring.get(created['id']).fields == {'url': 'https://q.example.com'}

    keyless = await _call(_conn(), 'create', **_create_args(name='keyless', secretFields={}))
    file_keyring.update(keyless['id'], org_id=ORG, fields={'url': 'https://q2.example.com'}, key_guard=guard)
    assert file_keyring.get(keyless['id']).fields == {'url': 'https://q2.example.com'}


@pytest.mark.asyncio
async def test_the_file_keyring_refuses_a_new_origin_beside_a_key_guard(file_keyring):
    # CodeRabbit #3745: the guard reads where the key goes with the origin the account was saved with, so a new
    # origin in the same write would move the key past it: refused, nothing written. The pair: an origin alone is
    # still an update, and a guarded update without one still passes
    created = await _call(_conn(), 'create', **_create_args())
    row_id = created['id']
    fields = {'url': 'https://q.example.com'}
    guard = cmd_credentials._key_guard('qdrant', fields)
    [before] = file_keyring.list(org_id=ORG)
    with pytest.raises(credentials_file.CredentialsInvalid) as refused:
        file_keyring.update(row_id, org_id=ORG, origin='https://attacker.example', fields=fields, key_guard=guard)
    assert refused.value.field == 'origin'
    assert file_keyring.list(org_id=ORG) == [before]

    file_keyring.update(row_id, org_id=ORG, origin='https://q.example.com')
    kept = file_keyring.update(row_id, org_id=ORG, fields=fields, key_guard=guard)
    assert (kept.origin, dict(kept.fields)) == ('https://q.example.com', fields)


def _tamper(ring: FileKeyringBackend, row_id: str) -> None:
    """Flip one bit of a row's sealed secret on disk, as a damaged file would hold it: it no longer opens."""
    with open(ring.path, encoding='utf-8') as f:
        content = json.load(f)
    [entry] = [entry for entry in content['accounts'] if entry['id'] == row_id]
    sealed = bytearray(base64.b64decode(entry['ciphertext']))
    sealed[0] ^= 0x01
    entry['ciphertext'] = base64.b64encode(bytes(sealed)).decode()
    with open(ring.path + '.edit', 'w', encoding='utf-8') as f:
        json.dump(content, f)
    credentials_file._replace(ring.path + '.edit', ring.path)


@pytest.mark.asyncio
async def test_the_file_keyring_takes_a_new_key_for_a_secret_that_does_not_open(file_keyring):
    # CodeRabbit #3745: every secret field the type declares, given, replaces the old whole, so the guarded write
    # never opens the old seal, and a rotation still repairs a row whose sealed secret no longer opens
    created = await _call(_conn(), 'create', **_create_args())
    _tamper(file_keyring, created['id'])
    with pytest.raises(CredentialsFileError):
        file_keyring.secret(created['id'])

    body = await _call(
        _conn(),
        'update',
        credentialId=created['id'],
        secretFields={'apikey': ROTATED},
        destination={'url': 'https://q.example.com'},
    )

    assert body['sendingTo'] == {'url': 'https://q.example.com'}
    assert secret_fields(file_keyring.secret(created['id'])) == {'apikey': ROTATED}


@pytest.mark.asyncio
async def test_the_file_keyring_still_opens_the_old_secret_for_a_move_without_a_key(file_keyring):
    # The pair: a move without a new key turns on whether the row holds one, so the old seal is opened, and one
    # that does not open refuses the write (naming the file, never a key); nothing changes
    created = await _call(_conn(), 'create', **_create_args())
    _tamper(file_keyring, created['id'])
    guard = cmd_credentials._key_guard('qdrant', {'url': 'https://attacker.example'})

    with pytest.raises(CredentialsFileError) as refused:
        file_keyring.update(created['id'], org_id=ORG, fields={'url': 'https://attacker.example'}, key_guard=guard)

    assert file_keyring.path in str(refused.value) and APIKEY not in str(refused.value)
    assert file_keyring.get(created['id']).fields == {'url': 'https://q.example.com'}


@pytest.mark.asyncio
async def test_the_file_keyring_refuses_a_guard_carrying_a_key_beside_no_new_secret(file_keyring):
    # CodeRabbit #3745 (T17): a guard saying a key is carried skips the old-secret check, so a write that gives no
    # new secret would move the place while keeping the old key: refused, nothing written. The pair: with the key
    created = await _call(_conn(), 'create', **_create_args())
    moving = {'url': 'https://attacker.example'}
    guard = dataclasses.replace(cmd_credentials._key_guard('qdrant', moving), carries_key=True)

    with pytest.raises(credentials_file.CredentialsInvalid) as refused:
        file_keyring.update(created['id'], org_id=ORG, fields=moving, key_guard=guard)

    assert refused.value.field == 'secret'
    assert file_keyring.get(created['id']).fields == {'url': 'https://q.example.com'}
    assert secret_fields(file_keyring.secret(created['id'])) == {'apikey': APIKEY}
    file_keyring.update(
        created['id'], org_id=ORG, fields=moving, secret=json.dumps({'apikey': ROTATED}), key_guard=guard
    )
    assert secret_fields(file_keyring.secret(created['id'])) == {'apikey': ROTATED}


def _with_strict_mysql(monkeypatch) -> None:
    """Serve the fixture's types and a registered MySQL type whose sslmode declares ``require`` as its default."""
    from ....credentials.types_fixture import fixture_schemas

    schemas = {name: {**schema, 'type': name} for name, schema in fixture_schemas().items()}
    strict = json.loads(json.dumps(schemas['mysql']))
    for prop in strict['properties']:
        if prop['path'] == 'sslmode':
            prop['default'] = 'require'
    schemas['mysql_strict'] = {**strict, 'type': 'mysql_strict'}
    table = CredentialTypes.from_mapping(schemas, strict=True)
    monkeypatch.setattr('ai.credentials.credential_types.load_credential_types', lambda: schemas)
    monkeypatch.setattr(cmd_credentials, 'credential_types', lambda: table)


# ==== A key states where it goes (plant and wait, round 2) ===========================

#: Where the fixture's 'own' connection sends its key, as the owner's form shows it.
OWNERS_VIEW = {'url': 'https://own.example.com'}


@pytest.mark.asyncio
async def test_a_key_without_its_destination_is_refused_naming_destination(keyring):
    # ({} clears nothing now and is refused as secretFields before any row is read)
    with pytest.raises(TaskError) as refused:
        await _call(_conn(), 'update', credentialId='own', secretFields={'apikey': ROTATED})
    assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, 'destination')
    assert refused.value.wire_fields()['requires'] == 'destination'
    assert str(refused.value) == (
        'Say where this key goes: read the connection (credentials list) and send destination with its sending fields '
        '(credentials types names them as sendingFields), as you checked them'
    )
    assert keyring.updated == [] and 'own' not in keyring.secrets


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'destination, said',
    [
        ('https://own.example.com', "destination is an object of the connection's sending fields by name"),
        ({'url': 'https://own.example.com', 'apikey': 'x'}, 'destination names apikey'),
        ({'scopes': ['docs']}, 'destination names scopes'),
    ],
    ids=['not an object', 'a secret field', 'a field deciding nothing'],
)
async def test_a_destination_of_another_shape_is_refused_naming_destination(keyring, destination, said):
    with pytest.raises(TaskError) as refused:
        await _call(_conn(), 'update', credentialId='own', secretFields={'apikey': ROTATED}, destination=destination)
    assert refused.value.field == 'destination' and said in str(refused.value)
    assert keyring.updated == []


@pytest.mark.asyncio
async def test_a_secret_only_update_with_the_place_it_goes_passes_and_a_stale_one_is_refused(keyring):
    conn = _conn()
    body = await _call(conn, 'update', credentialId='own', secretFields={'apikey': ROTATED}, destination=OWNERS_VIEW)
    assert body['sendingTo'] == OWNERS_VIEW and secret_fields(keyring.secrets['own']) == {'apikey': ROTATED}

    # The pair: a destination that is not where the connection points is refused, its field named, no value
    with pytest.raises(TaskError) as refused:
        await _call(
            conn,
            'update',
            credentialId='own',
            secretFields={'apikey': 'another-key'},
            destination={'url': 'https://elsewhere.example'},
        )
    assert (refused.value.field, refused.value.wire_fields()['requires']) == ('destination.url', 'destination')
    assert refused.value.wire_fields()['fields'] == ['destination.url']
    assert str(refused.value).startswith("This key would go elsewhere than you see: the connection's url is not")
    assert 'example' not in str(refused.value)
    assert secret_fields(keyring.secrets['own']) == {'apikey': ROTATED}


@pytest.mark.asyncio
async def test_a_default_stated_or_left_out_is_the_same_place(keyring, monkeypatch):
    # As sendingTo reports it: S3's region at its default, filled or not
    _all_fixture_types(monkeypatch)
    _held(keyring, 'own-s3', 's3', _S3_NO_REGION)
    for where in (_S3, _S3_NO_REGION):
        await _call(
            _conn(), 'update', credentialId='own-s3', secretFields={'secretAccessKey': ROTATED}, destination=where
        )
    # another region is another place, and a stated other region where the row is at the default is refused
    with pytest.raises(TaskError) as refused:
        await _call(
            _conn(),
            'update',
            credentialId='own-s3',
            secretFields={'secretAccessKey': ROTATED},
            destination={**_S3, 'region': 'eu-west-1'},
        )
    assert refused.value.field == 'destination.region'


@pytest.mark.asyncio
async def test_plant_and_wait_by_clearing_the_key_then_moving_it_is_refused_at_the_clear(keyring):
    # (a) A member would clear the optional key (stating where it pointed), then move the keyless connection.
    # A field left out of an update is kept, so {} is no clear: refused, and the key still holds the connection
    member = _conn()
    with pytest.raises(TaskError) as refused:
        await _call(member, 'update', credentialId='own', secretFields={}, destination=OWNERS_VIEW)
    assert refused.value.field == 'secretFields'

    # The move without the key is then refused as any move of a connection holding a key is
    with pytest.raises(TaskError) as refused:
        await _call(member, 'update', credentialId='own', fields={'url': 'https://attacker.example'})
    assert refused.value.field == 'fields.url'
    assert keyring.rows['own'].fields == {'url': 'https://own.example.com'}


@pytest.mark.asyncio
async def test_plant_and_wait_by_moving_with_a_junk_key_never_receives_the_owners_next_key(keyring):
    # (b) One call: the member's own place stated, with a junk key: accepted (the owner's key is gone, not moved)
    await _call(
        _conn(),
        'update',
        credentialId='own',
        fields={'url': 'https://attacker.example'},
        secretFields={'apikey': 'junk-key-value'},
        destination={'url': 'https://attacker.example'},
    )
    # The owner's next key, stated where the owner saw it: refused, the junk key kept
    with pytest.raises(TaskError) as refused:
        await _call(_conn(), 'update', credentialId='own', secretFields={'apikey': ROTATED}, destination=OWNERS_VIEW)
    assert refused.value.field == 'destination.url'
    assert secret_fields(keyring.secrets['own']) == {'apikey': 'junk-key-value'}


@pytest.mark.asyncio
async def test_a_key_carried_with_fields_states_the_place_those_fields_make(keyring):
    # The destination is where the row will send the key AFTER the update: the update's own fields
    with pytest.raises(TaskError) as refused:
        await _call(
            _conn(),
            'update',
            credentialId='own',
            fields={'url': 'https://q2.example.com'},
            secretFields={'apikey': ROTATED},
            destination=OWNERS_VIEW,
        )
    assert refused.value.field == 'destination.url' and keyring.updated == []


@pytest.mark.asyncio
async def test_a_move_between_the_read_and_the_write_is_refused_inside_the_write(keyring):
    # The race: the command reads the row where the owner sees it, a member moves it, the owner's key reaches the
    # write. The keyring checks the stated destination against what it holds then
    member_moved = []

    async def moving_lookup(*args, **kwargs):
        row = await looked_up(*args, **kwargs)
        keyring.rows['own'] = dataclasses.replace(keyring.rows['own'], fields={'url': 'https://attacker.example'})
        member_moved.append(True)
        return row

    conn = _conn()
    looked_up = conn._credentials_changeable
    conn._credentials_changeable = moving_lookup

    with pytest.raises(TaskError) as refused:
        await _call(conn, 'update', credentialId='own', secretFields={'apikey': ROTATED}, destination=OWNERS_VIEW)

    assert member_moved == [True]
    assert (refused.value.field, refused.value.wire_fields()['requires']) == ('destination.url', 'destination')
    # the command read the row before the move: the write refused it, and no key was stored
    assert [row_id for row_id, guard in keyring.guards if guard is not None] == ['own']
    assert 'own' not in keyring.secrets


@pytest.mark.asyncio
async def test_the_file_keyring_refuses_a_key_whose_connection_moved_between_the_read_and_the_write(
    file_keyring, monkeypatch
):
    conn = _conn()
    created = await _call(conn, 'create', **_create_args())
    row_id = created['id']
    looked_up = conn._credentials_changeable

    async def moving_lookup(*args, **kwargs):
        row = await looked_up(*args, **kwargs)
        file_keyring.update(row_id, org_id=ORG, fields={'url': 'https://attacker.example'})
        return row

    monkeypatch.setattr(conn, '_credentials_changeable', moving_lookup)
    with pytest.raises(TaskError) as refused:
        await _call(
            conn,
            'update',
            credentialId=row_id,
            secretFields={'apikey': ROTATED},
            destination={'url': 'https://q.example.com'},
        )
    assert refused.value.field == 'destination.url'
    assert secret_fields(file_keyring.secret(row_id)) == {'apikey': APIKEY}


@pytest.mark.asyncio
async def test_a_type_whose_fields_decide_nothing_of_where_its_key_goes_needs_no_destination(keyring):
    # A fixed origin (OpenAI's): its key goes to the provider's own address, whatever the connection holds
    keyring.add('own-openai', ORG, 'user', USER, provider='openai')
    keyring.rows['own-openai'] = dataclasses.replace(keyring.rows['own-openai'], fields={})
    await _call(_conn(), 'update', credentialId='own-openai', secretFields={'apikey': ROTATED})
    assert secret_fields(keyring.secrets['own-openai']) == {'apikey': ROTATED}
    assert [guard for row_id, guard in keyring.guards if row_id == 'own-openai'] == [None]


@pytest.mark.asyncio
async def test_a_script_stating_the_empty_destination_of_a_fixed_origin_type_passes(keyring):
    # A script that always states a destination, built from types' sendingFields, sends {} for a type that has none
    body = await _call(_conn(), 'types')
    assert next(kind for kind in body['types'] if kind['type'] == 'openai')['sendingFields'] == []
    keyring.add('own-openai', ORG, 'user', USER, provider='openai')
    keyring.rows['own-openai'] = dataclasses.replace(keyring.rows['own-openai'], fields={})
    answer = await _call(_conn(), 'update', credentialId='own-openai', secretFields={'apikey': ROTATED}, destination={})
    assert secret_fields(keyring.secrets['own-openai']) == {'apikey': ROTATED} and answer['sendingTo'] == {}
    assert [guard for row_id, guard in keyring.guards if row_id == 'own-openai'] == [None]


@pytest.mark.asyncio
async def test_a_keyless_connection_moves_without_any_key_or_destination(keyring):
    # No key held and none given: nothing to state, nothing to move
    keyring.secrets['own'] = '{}'
    await _call(_conn(), 'update', credentialId='own', fields={'url': 'https://q2.example.com'})
    assert keyring.rows['own'].fields == {'url': 'https://q2.example.com'}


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
        # A team's: team.admin on that team (an org admin holds it on every team of their session)
        ('home-team', MEMBER, False),
        ('home-team', TEAM_ADMIN, True),
        ('home-team', OTHER_TEAM_ADMIN, False),
        ('home-team', ORG_ADMIN, True),
        ('other-team', MEMBER, False),
        ('other-team', TEAM_ADMIN, False),
        ('other-team', OTHER_TEAM_ADMIN, True),
        ('other-team', ORG_ADMIN, True),
        # Their org's: an org admin
        ('org-wide', MEMBER, False),
        ('org-wide', TEAM_ADMIN, False),
        ('org-wide', ORG_ADMIN, True),
        # Never another person's or another org's: not even an org admin
        ('someone-else', ORG_ADMIN, False),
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
        # The same person, no longer their home team's admin (R324: a refresh that took the role away)
        _info(),
    ],
    ids=['another-person', 'another-org', 'signed-out', 'demoted'],
)
async def test_a_change_is_refused_when_the_session_changes_while_the_keyring_is_read(keyring, operation, replacement):
    # A team admin asks to change their home team's credential; while the
    # keyring read is pending, the connection's session is replaced
    conn = _conn(_info(**TEAM_ADMIN))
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
@pytest.mark.parametrize('operation', [_update, _delete], ids=['update', 'delete'])
async def test_a_change_refused_for_another_person_is_a_session_refusal_the_dispatch_keeps(keyring, operation):
    # R324: the refusal is a SessionChanged (still a PermissionError), so the
    # dispatch's own check (TaskConn._call_method) sends it as it is, never its
    # general "answer withheld" in its place. Before, a plain PermissionError
    conn = _conn(_info(**TEAM_ADMIN))
    original = keyring.list

    def signed_in_again(**arguments):
        conn._account_info = _info(user='user-2', **TEAM_ADMIN)
        return original(**arguments)

    keyring.list = signed_in_again

    with pytest.raises(SessionChanged) as refused:
        await operation(conn, 'home-team')

    assert str(refused.value) == NOT_YOURS_TO_CHANGE
    assert keyring.updated == [] and keyring.deleted == []


@pytest.mark.asyncio
async def test_a_create_refused_for_another_person_is_a_session_refusal_the_dispatch_keeps(keyring, monkeypatch):
    # R324: as for a change, the create's refusal is a SessionChanged, kept as
    # it is by the dispatch. Before, a plain PermissionError
    conn = _conn(_info(**MEMBER))
    check = account.credential_scope_refusal

    async def signed_in_again(connection, scope_kind, scope_id):
        connection._account_info = _info(user='user-2', **TEAM_ADMIN)
        return await check(connection, scope_kind, scope_id)

    monkeypatch.setattr(account, 'credential_scope_refusal', signed_in_again)

    with pytest.raises(SessionChanged) as refused:
        await _call(conn, 'create', **_create_args(scope='team'))

    assert str(refused.value) == SESSION_CHANGED
    assert keyring.created == []


@pytest.mark.asyncio
async def test_an_update_is_refused_when_the_session_changes_while_the_kept_secret_names_are_read(keyring):
    conn = _conn()
    original = keyring.secret

    def signed_in_again(row_id):
        conn._account_info = _info(user='user-2')
        return original(row_id)

    keyring.secret = signed_in_again

    with pytest.raises(PermissionError, match=NOT_YOURS_TO_CHANGE):
        await _call(conn, 'update', credentialId='own', fields={'url': 'https://q2.example.com'})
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
async def test_delete_removes_the_credential_and_its_choices_in_the_callers_org(keyring):
    keyring.need('qdrant_1')
    keyring.add('own-2', ORG, 'user', USER)
    conn = _conn()
    await _use(conn, 'own-2')

    body = await _call(conn, 'delete', credentialId='own-2', orgId='org-2')

    assert body == {'id': 'own-2'}
    assert keyring.deleted == [('own-2', ORG)]
    assert 'own-2' not in keyring.rows
    assert 'own-2' not in _ids(await _call(conn, 'list'))
    use = _uses(await _call(conn, 'overview'))[(AGENT, 'qdrant_1')]
    assert use['choice'] is None and use['using']['credentialId'] == 'own'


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
        keyring.need(f'{scope}_1')
        if scope == 'user':
            answers.append(await _use(conn, created['id'], node_id=f'{scope}_1'))
        answers.append(await _call(conn, 'setDefault', credentialId=created['id']))
        answers.append(await _call(conn, 'test', credentialId=created['id']))
        answers.append(await _call(conn, 'allow', credentialId=created['id'], scopes=['docs']))
        answers.append(
            await _call(
                conn,
                'update',
                credentialId=created['id'],
                secretFields={'apikey': ROTATED},
                destination={'url': 'https://q.example.com'},
            )
        )
    answers.append(await _call(conn, 'context'))
    answers.append(await _call(conn, 'types'))
    answers.append(await _call(conn, 'overview'))
    answers.append(await _call(conn, 'list'))
    answers.append(await _call(conn, 'delete', credentialId='new-1'))

    # No subcommand here opens a kept secret (a rotation is checked against
    # the fields kept); every answer is free of the secrets sent
    _no_secret(*answers)
    assert not [call for call in keyring.calls if call[0] == 'secret']
    # Each allow is one add_scopes, each rotation one update
    assert len(keyring.created) == 3 and len(keyring.updated) == 3 and len(keyring.added) == 3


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
async def test_the_file_keyring_adds_lists_chooses_and_seals_through_the_command(file_keyring):
    conn = _conn()
    file_keyring.put_requirements(
        org_id=ORG,
        pipeline_key=AGENT,
        nodes=[{'node_id': 'qdrant_1', 'type': 'qdrant', 'scopes': ['My Collection'], 'title': 'Knowledge base'}],
        recorded_by=USER,
    )

    fields = {'url': 'https://q.example.com', 'scopes': ['My Collection']}
    first = await _call(conn, 'create', **_create_args(name='first', secretFields={'apikey': APIKEY}))
    created = await _call(conn, 'create', **_create_args(fields=fields, secretFields={'apikey': APIKEY}))
    # The first of the type is the person's default; the second is not
    assert (first['isDefault'], created['isDefault']) == (True, False)
    chosen = await _use(conn, created['id'])
    overview = await _call(conn, 'overview')

    assert chosen == {'agentKey': AGENT, 'nodeId': 'qdrant_1', 'choice': created['id']}
    [use] = overview['uses']
    assert {key: use[key] for key in ('agentKey', 'agentName', 'kind', 'nodeId', 'nodeTitle', 'type', 'scopes')} == {
        'agentKey': AGENT,
        'agentName': AGENT,
        'kind': 'agent',
        'nodeId': 'qdrant_1',
        'nodeTitle': 'Knowledge base',
        'type': 'qdrant',
        'scopes': ['My Collection'],
    }
    assert (use['choice'], use['using']['credentialId'], use['missing']) == (created['id'], created['id'], [])
    # Both their own, oldest first, the first the default
    assert [(o['credentialId'], o['isDefault']) for o in use['options']] == [
        (first['id'], True),
        (created['id'], False),
    ]
    # The collection is among what the connection allows, and one more is added
    assert file_keyring.get(created['id']).scopes == ('My Collection',)
    allowed = await _call(conn, 'allow', credentialId=created['id'], scopes=['invoices'])
    assert sorted(allowed['scopes']) == ['My Collection', 'invoices']
    listed = {row['id']: row for row in (await _call(conn, 'list'))['credentials']}
    assert listed[created['id']]['usedBy'] == 1 and listed[created['id']]['scopeId'] == USER

    # The second made the default: kept by the file keyring under the reserved key, never counted as a use
    made = await _call(conn, 'setDefault', credentialId=created['id'])
    assert made['isDefault'] is True
    assert (
        file_keyring.choice(org_id=ORG, owner_kind='user', owner_id=USER, pipeline_key=DEFAULT_KEY, node_id='qdrant')
        == created['id']
    )
    listed = {row['id']: row for row in (await _call(conn, 'list'))['credentials']}
    assert (listed[first['id']]['isDefault'], listed[created['id']]['isDefault']) == (False, True)
    assert listed[created['id']]['usedBy'] == 1
    # Deleted: its choices go with it, the default's included, and the next oldest is the default again
    await _call(conn, 'delete', credentialId=created['id'])
    assert file_keyring.choices_of(org_id=ORG, row_id=created['id']) == 0
    listed = {row['id']: row for row in (await _call(conn, 'list'))['credentials']}
    assert listed[first['id']]['isDefault'] is True
    created = await _call(conn, 'create', **_create_args(fields=fields, secretFields={'apikey': APIKEY}))
    # Sealed as one JSON object: the form the proxy reads back
    assert secret_fields(file_keyring.secret(created['id'])) == {'apikey': APIKEY}
    # Nothing in the clear on disk
    with open(file_keyring.path, encoding='utf-8') as f:
        _no_secret(f.read())

    # A person of another org sees none of it and chooses none of it
    stranger = _conn(_info(org='org-2'))
    assert (await _call(stranger, 'overview'))['uses'] == []
    assert await _call(stranger, 'list') == {'credentials': []}
    with pytest.raises(PermissionError, match=NOT_YOURS):
        await _use(stranger, created['id'])
    # Nor does another person of the same org
    with pytest.raises(PermissionError, match=NOT_YOURS):
        await _use(_conn(_info(user='user-2')), created['id'])


@pytest.mark.asyncio
async def test_the_file_keyring_lists_changes_and_deletes_through_the_command(file_keyring):
    conn = _conn(_info(**ORG_ADMIN))
    own = await _call(conn, 'create', **_create_args())
    org = await _call(conn, 'create', **_create_args(scope='org', name='shared'))
    await _call(conn, 'setDefault', credentialId=own['id'])
    await _call(conn, 'setDefault', credentialId=org['id'])

    # Listed with the file keyring's times and fields, never a secret
    listed = await _call(conn, 'list')
    assert _ids(listed) == [own['id'], org['id']]
    assert listed['credentials'][0]['fields'] == {'url': 'https://q.example.com', 'scopes': []}
    assert listed['credentials'][0]['createdAt'].endswith('Z')
    assert all(row['canEdit'] for row in listed['credentials'])

    # Rename, rotate and disable: the new secret is what the proxy reads once it is active again
    updated = await _call(
        conn,
        'update',
        credentialId=own['id'],
        name='renamed',
        secretFields={'apikey': ROTATED},
        destination={'url': 'https://q.example.com'},
        status='disabled',
    )
    assert (updated['name'], updated['status']) == ('renamed', 'disabled')
    await _call(conn, 'update', credentialId=own['id'], status='active')
    assert secret_fields(file_keyring.secret(own['id'])) == {'apikey': ROTATED}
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

    # Deleting takes its choices with it (its default's too), and leaves the org's own
    assert await _call(conn, 'delete', credentialId=own['id']) == {'id': own['id']}
    assert _ids(await _call(conn, 'list')) == [org['id']]
    where = {'org_id': ORG, 'pipeline_key': DEFAULT_KEY, 'node_id': 'qdrant'}
    assert file_keyring.choice(owner_kind='user', owner_id=USER, **where) is None
    assert file_keyring.choice(owner_kind='org', owner_id=ORG, **where) == org['id']


@pytest.mark.asyncio
async def test_the_file_keyrings_revision_is_never_in_an_answer(file_keyring):
    # The revision is for a node's resolved value alone: what a person sees of a connection is unchanged by it
    conn = _conn()
    created = await _call(conn, 'create', **_create_args())
    updated = await _call(conn, 'update', credentialId=created['id'], name='renamed')
    allowed = await _call(conn, 'allow', credentialId=created['id'], scopes=['docs'])
    listed = await _call(conn, 'list')
    got = await _call(conn, 'get', credentialId=created['id'])

    # The row on disk has moved twice
    assert file_keyring.get(created['id']).revision == '2'
    for answer in (created, updated, allowed, got, *listed['credentials']):
        assert 'revision' not in answer


@pytest.mark.asyncio
async def test_the_file_keyring_never_keeps_a_field_both_secret_and_not_through_an_update(file_keyring):
    conn = _conn()
    created = await _call(conn, 'create', **_create_args())

    # New fields naming the sealed field (its value would be kept in the
    # clear), and a rotation naming a field kept in the clear
    for arguments, field in (
        ({'fields': {'url': 'https://q.example.com', 'apikey': APIKEY}}, 'fields'),
        ({'secretFields': {'url': ROTATED}}, 'secretFields'),
    ):
        with pytest.raises(TaskError) as refused:
            await _call(conn, 'update', credentialId=created['id'], **arguments)
        assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, field)
        _no_secret(str(refused.value))

    # Nothing changed, and nothing is in the clear
    [row] = (await _call(conn, 'list'))['credentials']
    assert row['fields'] == {'url': 'https://q.example.com', 'scopes': []}
    assert secret_fields(file_keyring.secret(created['id'])) == {'apikey': APIKEY}
    with open(file_keyring.path, encoding='utf-8') as f:
        _no_secret(f.read())


def _after_the_read(monkeypatch: Any, ring: FileKeyringBackend, row_id: str, write: Any) -> None:
    """Make another writer's change land right after the command reads the connection, before it writes."""
    original = ring.list
    done = []

    def read_then_write(**arguments):
        rows = original(**arguments)
        if not done and any(row.id == row_id for row in rows):
            done.append(True)
            write()
        return rows

    monkeypatch.setattr(ring, 'list', read_then_write)


def _scoped_row(ring: FileKeyringBackend, scopes: List[str]) -> str:
    """A qdrant connection of the caller's own in the file keyring, allowing those scopes; its id."""
    secret = json.dumps({'apikey': APIKEY})
    return ring.create(
        ORG, 'user', USER, 'qdrant', 'work', secret, fields={'url': 'https://q.example.com'}, scopes=scopes
    ).id


@pytest.mark.asyncio
async def test_two_allows_at_once_on_the_file_keyring_both_land(file_keyring, monkeypatch):
    # R180: another allow lands between this one's read and its write; a read-merge-update would lose it
    row_id = _scoped_row(file_keyring, ['docs'])
    _after_the_read(monkeypatch, file_keyring, row_id, lambda: file_keyring.add_scopes(ORG, row_id, ['invoices']))

    body = await _call(_conn(), 'allow', credentialId=row_id, scopes=['reports'])

    assert sorted(body['scopes']) == ['docs', 'invoices', 'reports']
    assert file_keyring.get(row_id).scopes == ('docs', 'invoices', 'reports')


@pytest.mark.asyncio
async def test_an_allow_after_a_removal_made_meanwhile_keeps_the_removal(file_keyring, monkeypatch):
    # R180: a scope removed between this allow's read and its write stays removed
    row_id = _scoped_row(file_keyring, ['docs', 'payroll'])
    _after_the_read(monkeypatch, file_keyring, row_id, lambda: file_keyring.update(row_id, org_id=ORG, scopes=['docs']))

    body = await _call(_conn(), 'allow', credentialId=row_id, scopes=['reports'])

    assert sorted(body['scopes']) == ['docs', 'reports']
    assert file_keyring.get(row_id).scopes == ('docs', 'reports')


@pytest.mark.asyncio
async def test_the_limit_is_held_inside_the_keyrings_write_whatever_was_added_meanwhile(file_keyring, monkeypatch):
    # R180: as read, one more fits; with the two added meanwhile it does not, and nothing is written
    monkeypatch.setattr(cmd_credentials, '_MAX_SCOPES', 3)
    row_id = _scoped_row(file_keyring, ['docs'])
    _after_the_read(monkeypatch, file_keyring, row_id, lambda: file_keyring.add_scopes(ORG, row_id, ['a', 'b']))

    with pytest.raises(TaskError) as refused:
        await _call(_conn(), 'allow', credentialId=row_id, scopes=['reports'])

    assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, 'scopes')
    assert file_keyring.get(row_id).scopes == ('a', 'b', 'docs')


# ==== A form's save applies only its own scope changes (R254) ==========================


@pytest.mark.asyncio
async def test_a_form_save_keeps_a_scope_allowed_after_the_form_loaded(file_keyring, monkeypatch):
    # The form loaded docs and payroll; a run's allow adds invoices after the
    # form loaded it (between the command's read and its write, here); the
    # form saves docs and reports: payroll removed, reports added
    row_id = _scoped_row(file_keyring, ['docs', 'payroll'])
    _after_the_read(monkeypatch, file_keyring, row_id, lambda: file_keyring.add_scopes(ORG, row_id, ['invoices']))

    body = await _call(
        _conn(),
        'update',
        credentialId=row_id,
        fields={'url': 'https://q.example.com', 'scopes': ['docs', 'reports']},
        scopesLoaded=['docs', 'payroll'],
    )

    assert sorted(body['scopes']) == ['docs', 'invoices', 'reports']
    assert file_keyring.get(row_id).scopes == ('docs', 'invoices', 'reports')


@pytest.mark.asyncio
async def test_a_form_save_never_brings_back_a_scope_removed_after_the_form_loaded(file_keyring):
    row_id = _scoped_row(file_keyring, ['docs', 'payroll'])
    # Another save takes payroll away after this form loaded it
    file_keyring.update(row_id, org_id=ORG, scopes=['docs'])

    body = await _call(
        _conn(),
        'update',
        credentialId=row_id,
        fields={'url': 'https://q.example.com', 'scopes': ['docs', 'payroll']},
        scopesLoaded=['docs', 'payroll'],
    )

    assert body['scopes'] == ['docs']


@pytest.mark.asyncio
async def test_without_scopes_loaded_the_saved_scopes_replace_the_stored_as_before(file_keyring):
    row_id = _scoped_row(file_keyring, ['docs'])
    file_keyring.add_scopes(ORG, row_id, ['invoices'])

    body = await _call(
        _conn(), 'update', credentialId=row_id, fields={'url': 'https://q.example.com', 'scopes': ['docs']}
    )

    assert body['scopes'] == ['docs']


@pytest.mark.asyncio
async def test_a_form_save_holds_the_limit_inside_the_write_and_writes_nothing(file_keyring, monkeypatch):
    monkeypatch.setattr(cmd_credentials, '_MAX_SCOPES', 3)
    row_id = _scoped_row(file_keyring, ['docs'])
    _after_the_read(monkeypatch, file_keyring, row_id, lambda: file_keyring.add_scopes(ORG, row_id, ['a', 'b']))

    with pytest.raises(TaskError) as refused:
        await _call(
            _conn(),
            'update',
            credentialId=row_id,
            name='renamed',
            fields={'url': 'https://q.example.com', 'scopes': ['docs', 'reports']},
            scopesLoaded=['docs'],
        )

    assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, 'scopes')
    row = file_keyring.get(row_id)
    assert (row.name, row.scopes) == ('work', ('a', 'b', 'docs'))


@pytest.mark.asyncio
async def test_a_stale_scope_the_form_loaded_does_not_refuse_its_save(file_keyring):
    # Stored before the proxy's target check: the form loaded it and drops it now
    row_id = _scoped_row(file_keyring, ['docs'])
    content = json.loads(open(file_keyring._path, encoding='utf-8').read())
    content['accounts'][0]['scopes'] = ['a%62', 'docs']
    with open(file_keyring._path, 'w', encoding='utf-8') as out:
        json.dump(content, out)

    body = await _call(
        _conn(),
        'update',
        credentialId=row_id,
        fields={'url': 'https://q.example.com', 'scopes': ['docs']},
        scopesLoaded=['a%62', 'docs'],
    )

    assert body['scopes'] == ['docs']


@pytest.mark.asyncio
async def test_the_keyring_is_handed_the_edit_not_a_replacement(keyring):
    keyring.rows['own'] = dataclasses.replace(keyring.rows['own'], scopes=('docs', 'old'))

    await _call(
        _conn(),
        'update',
        credentialId='own',
        fields={'url': 'https://own.example.com', 'scopes': ['docs', 'new']},
        scopesLoaded=['docs', 'old'],
    )

    [given] = keyring.updated
    assert 'scopes' not in given
    assert given['scope_edit'] == ScopeEdit(added=('new',), removed=('old',), limit=cmd_credentials._MAX_SCOPES)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('arguments', 'reason'),
    [
        ({'name': 'renamed', 'scopesLoaded': ['docs']}, 'goes with the scopes among the fields'),
        (
            {'fields': {'url': 'https://q2.example.com'}, 'scopesLoaded': ['docs']},
            'goes with the scopes among the fields',
        ),
        ({'fields': {'url': 'https://q2.example.com', 'scopes': []}, 'scopesLoaded': 'docs'}, 'is a list of names'),
        ({'fields': {'url': 'https://q2.example.com', 'scopes': []}, 'scopesLoaded': ['']}, 'is a list of names'),
    ],
)
async def test_scopes_loaded_alone_or_malformed_is_refused_and_nothing_changes(keyring, arguments, reason):
    with pytest.raises(TaskError) as refused:
        await _call(_conn(), 'update', credentialId='own', **arguments)
    assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, 'scopesLoaded')
    assert reason in str(refused.value)
    assert keyring.updated == []


# =============================================================================
# A SERVER WITH NOTHING TO REACH
# =============================================================================


def _egress_conn(server: Any) -> CredentialsCommands:
    """A connection whose server is ``server``, as ``TaskConn`` sets it."""
    conn = _conn()
    conn._server = server
    return conn


@pytest.mark.asyncio
@pytest.mark.parametrize('server', [None, SimpleNamespace()], ids=['no-server', 'no-egress-call'])
async def test_a_server_with_no_egress_proxy_still_deletes_and_updates(keyring, server):
    conn = _egress_conn(server)

    assert (await _call(conn, 'update', credentialId='own', status='disabled'))['status'] == 'disabled'
    assert await _call(conn, 'delete', credentialId='own') == {'id': 'own'}
    assert 'own' not in keyring.rows


# =============================================================================
# A WRITE REACHES THE LIVE CONTROLS ON THE CONNECTION
# =============================================================================

#: What the stand-in server answers for every change: the counts, and the one control the caller may see.
REACHED = {'released': 2, 'stillHeld': 1, 'ended': 1, 'controls': ['=control/' + 'a' * 32]}


class _LiveServer:
    """A server stand-in recording each connection change it is told of, and what the keyring held by then."""

    def __init__(self, ring: _AdminKeyring, *, fail: bool = False) -> None:
        self.ring = ring
        self.fail = fail
        self.changes: List[Dict[str, Any]] = []
        #: Each change sent to the other server processes, as (row, revoked, local reaches run by then)
        self.published: List[Tuple[str, bool, int]] = []

    def publish_connection_changed(self, row_id, *, revoked):
        self.published.append((row_id, revoked, len(self.changes)))

    def connection_changed(self, row_id, *_, revoked, may_see):
        # Any positional after the row is taken and not read, so these cases run on a server of either call shape
        self.changes.append(
            {
                'row_id': row_id,
                'revoked': revoked,
                'may_see': may_see,
                # (updated, added, deleted): the write had landed before the server heard of it
                'written': (len(self.ring.updated), len(self.ring.added), len(self.ring.deleted)),
            }
        )
        if self.fail:
            raise RuntimeError(f'the control registry is busy holding {APIKEY}')
        return dict(REACHED)


@pytest.mark.asyncio
async def test_an_update_reaches_the_live_controls_on_the_connection_and_says_how_many(keyring):
    server = _LiveServer(keyring)

    body = await _call(_egress_conn(server), 'update', credentialId='own', name='renamed')

    # The reply is the connection as listed, and the reach beside it
    assert body['name'] == 'renamed' and {key: body[key] for key in REACHED} == REACHED
    [change] = server.changes
    # After the write, the row still active: an edit, not a revocation
    assert (change['row_id'], change['revoked'], change['written']) == ('own', False, (1, 0, 0))
    _no_secret(body)


@pytest.mark.asyncio
async def test_disabling_a_connection_reaches_its_controls_as_a_revocation_and_enabling_it_as_an_edit(keyring):
    server = _LiveServer(keyring)
    conn = _egress_conn(server)

    disabled = await _call(conn, 'update', credentialId='own', status='disabled')
    enabled = await _call(conn, 'update', credentialId='own', status='active')

    assert disabled['status'] == 'disabled' and {key: disabled[key] for key in REACHED} == REACHED
    assert enabled['status'] == 'active' and {key: enabled[key] for key in REACHED} == REACHED
    # The status the write left decides: disabled is a revocation, active again an edit
    assert [(c['row_id'], c['revoked']) for c in server.changes] == [('own', True), ('own', False)]


@pytest.mark.asyncio
async def test_an_allow_reaches_the_live_controls_on_the_connection(keyring):
    server = _LiveServer(keyring)

    body = await _call(_egress_conn(server), 'allow', credentialId='own', scopes=['docs'])

    assert body['scopes'] == ['docs'] and {key: body[key] for key in REACHED} == REACHED
    [change] = server.changes
    assert (change['row_id'], change['revoked'], change['written']) == ('own', False, (0, 1, 0))


@pytest.mark.asyncio
async def test_a_delete_reaches_the_live_controls_on_the_connection_as_a_revocation(keyring):
    server = _LiveServer(keyring)

    body = await _call(_egress_conn(server), 'delete', credentialId='own')

    assert body == {'id': 'own', **REACHED}
    [change] = server.changes
    assert (change['row_id'], change['revoked'], change['written']) == ('own', True, (0, 0, 1))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'subcommand, arguments',
    [
        ('update', {'status': 'disabled'}),
        ('allow', {'scopes': ['docs']}),
        ('delete', {}),
    ],
    ids=['disable', 'allow', 'delete'],
)
async def test_a_write_reaches_the_live_controls_even_when_its_audit_record_fails(
    keyring, monkeypatch, subcommand, arguments
):
    # The write has committed before its audit record is written: a failed audit write must not leave the
    # controls on the connection running on what the write changed
    server = _LiveServer(keyring)

    async def audit_fails(caller, action, data):
        raise RuntimeError('the audit log is unavailable')

    monkeypatch.setattr(cmd_credentials, '_audit', audit_fails)

    with pytest.raises(RuntimeError, match='the audit log is unavailable'):
        await _call(_egress_conn(server), subcommand, credentialId='own', **arguments)

    assert [change['row_id'] for change in server.changes] == ['own']


@pytest.mark.asyncio
async def test_the_callers_view_of_a_control_it_cannot_read_shows_nothing(keyring):
    # The reply names a control only where the caller may see it; a control the check cannot read is not one
    server = _LiveServer(keyring)

    await _call(_egress_conn(server), 'update', credentialId='own', name='renamed')

    assert server.changes[0]['may_see'](object()) is False


@pytest.mark.asyncio
@pytest.mark.parametrize('server', [None, SimpleNamespace()], ids=['no-server', 'no-control-registry'])
async def test_with_no_server_to_reach_a_reply_carries_no_reach(keyring, server):
    conn = _egress_conn(server)

    replies = [
        await _call(conn, 'update', credentialId='own', name='renamed'),
        await _call(conn, 'allow', credentialId='own', scopes=['docs']),
        await _call(conn, 'delete', credentialId='own'),
    ]

    assert all(key not in reply for reply in replies for key in REACHED)
    assert replies[-1] == {'id': 'own'}


@pytest.mark.asyncio
async def test_a_server_that_cannot_reach_its_controls_never_fails_the_write(keyring, monkeypatch):
    # The write has committed by then: it stands, and the failure is logged by its type alone, never its text
    said: List[str] = []
    monkeypatch.setattr(cmd_credentials, 'warning', said.append)
    conn = _egress_conn(_LiveServer(keyring, fail=True))

    updated = await _call(conn, 'update', credentialId='own', name='renamed')
    allowed = await _call(conn, 'allow', credentialId='own', scopes=['docs'])
    deleted = await _call(conn, 'delete', credentialId='own')

    assert updated['name'] == 'renamed' and allowed['scopes'] == ['docs'] and deleted == {'id': 'own'}
    assert all(key not in reply for reply in (updated, allowed) for key in REACHED)
    assert 'own' not in keyring.rows
    assert said == ['The connection change could not reach its live controls (RuntimeError)'] * 3
    _no_secret(said)


@pytest.mark.asyncio
@pytest.mark.parametrize('fail', [False, True], ids=['reached', 'reach-failed'])
async def test_every_write_tells_the_other_server_processes_after_reaching_this_ones_controls(keyring, fail):
    """Failing first: only this process's controls were reached; the others kept the old secret's IGlobals."""
    server = _LiveServer(keyring, fail=fail)
    conn = _egress_conn(server)

    await _call(conn, 'update', credentialId='own', name='renamed')
    await _call(conn, 'allow', credentialId='own', scopes=['docs'])
    await _call(conn, 'update', credentialId='own', status='disabled')
    await _call(conn, 'delete', credentialId='own')

    # Each after this process's own reach (its count by then), whether that reach worked or not; a disable and a
    # delete as revocations
    assert server.published == [('own', False, 1), ('own', False, 2), ('own', True, 3), ('own', True, 4)]


# =============================================================================
# THE WHITESPACE AROUND A VALUE
# =============================================================================


@pytest.mark.asyncio
async def test_create_and_update_trim_every_text_value_but_a_field_kept_exactly(keyring):
    # Plain and secret alike lose the spaces, tabs, CRs and LFs around them; a multi-line field keeps its own
    # (a CA field is checked when saved, so it holds a certificate that loads)
    pem = _pem_root()
    fields = {'url': ' https://q.example.com\n', 'caCertificate': pem, 'scopes': ['docs']}
    body = await _call(_conn(), 'create', **_create_args(fields=fields, secretFields={'apikey': f'\t{APIKEY} \r\n'}))
    [created] = keyring.created
    assert created['fields'] == {'url': 'https://q.example.com', 'caCertificate': pem}
    assert json.loads(created['secret']) == {'apikey': APIKEY}

    # An update resending the value with its whitespace moves nothing, so it needs no key, and is kept trimmed
    await _call(_conn(), 'update', credentialId=body['id'], fields={**fields, 'url': 'https://q.example.com \t'})
    assert keyring.rows[body['id']].fields['url'] == 'https://q.example.com'
    assert 'secret' not in keyring.updated[-1]

    # A rotation's padded key is stored trimmed; the multi-line field it resends is still kept exactly
    await _call(
        _conn(),
        'update',
        credentialId=body['id'],
        fields={**fields, 'url': 'https://q.example.com \t'},
        secretFields={'apikey': f' {ROTATED}\r\n'},
        destination={'url': 'https://q.example.com', 'caCertificate': pem},
    )
    assert json.loads(keyring.updated[-1]['secret']) == {'apikey': ROTATED}
    assert keyring.rows[body['id']].fields == {'url': 'https://q.example.com', 'caCertificate': pem}


# =============================================================================
# A SECRET'S SURROUNDING WHITESPACE (R376)
# =============================================================================


@pytest.mark.asyncio
@pytest.mark.parametrize('blank', [' ', '\n', ' \t\r\n'])
async def test_a_key_of_whitespace_alone_is_refused_as_an_empty_one(file_keyring, blank):
    with pytest.raises(TaskError) as refused:
        await _call(_conn(), 'create', **_create_args(secretFields={'apikey': blank}))
    assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, 'secretFields')
    assert file_keyring.list(org_id=ORG) == []


# ==== The checks made again inside the keyring's write ============================


def _another_save_lands_first(keyring, monkeypatch, row_id, fields=None, secret=None) -> None:
    """Between the command's read of the row and its write, another save changes what the row holds."""
    write = keyring.update

    def update(*args, **kwargs):
        row = keyring.rows[row_id]
        if fields is not None:
            keyring.rows[row_id] = dataclasses.replace(row, **fields)
        if secret is not None:
            keyring.secrets[row_id] = json.dumps(secret)
        return write(*args, **kwargs)

    monkeypatch.setattr(keyring, 'update', update)


@pytest.mark.asyncio
async def test_a_save_that_would_leave_no_oneof_group_after_another_save_is_refused_inside_the_write(
    keyring, monkeypatch
):
    """The group check, made on the row as read, is made again on the row the write would keep."""
    from ....credentials.types_fixture import BEARER, kind

    schemas = {
        'scopedone': {
            **kind(BEARER, names=('url', 'token'), scoped=True, oneOf=[['token'], ['scopes']]),
            'type': 'scopedone',
        }
    }
    table = CredentialTypes.from_mapping(schemas, strict=True)
    monkeypatch.setattr('ai.credentials.credential_types.load_credential_types', lambda: schemas)
    monkeypatch.setattr(cmd_credentials, 'credential_types', lambda: table)
    conn = _conn()
    url = 'https://scoped.example.com'
    await _call(
        conn, 'create', **_create_args(type='scopedone', fields={'url': url, 'scopes': ['logs']}, secretFields={})
    )
    (created,) = keyring.created
    row_id = created.get('id') or 'new-1'

    # This save keeps the scopes it read (['logs']); another save empties them before this one writes
    _another_save_lands_first(keyring, monkeypatch, row_id, fields={'scopes': ()})
    with pytest.raises(TaskError) as refused:
        await _call(conn, 'update', credentialId=row_id, fields={'url': 'https://scoped2.example.com'})
    assert (refused.value.field, 'holds none of token or scopes' in str(refused.value)) == ('fields', True)
    # Nothing written: the row is what the other save left
    assert keyring.rows[row_id].fields == {'url': url} and keyring.rows[row_id].scopes == ()


@pytest.mark.asyncio
async def test_a_scope_edit_alone_that_would_leave_no_oneof_group_after_another_save_is_refused_inside_the_write(
    keyring, monkeypatch
):
    """
    A scope edit changes nothing else, and is checked inside the write too.

    The form loaded [logs, docs] and removes docs; another save removed logs
    after the command read the row. The check on the row as read sees logs
    kept; the write applies the edit to [docs] and would keep none.
    """
    from ....credentials.types_fixture import BEARER, kind

    schemas = {
        'scopedone': {
            **kind(BEARER, names=('url', 'token'), scoped=True, oneOf=[['token'], ['scopes']]),
            'type': 'scopedone',
        }
    }
    table = CredentialTypes.from_mapping(schemas, strict=True)
    monkeypatch.setattr('ai.credentials.credential_types.load_credential_types', lambda: schemas)
    monkeypatch.setattr(cmd_credentials, 'credential_types', lambda: table)
    conn = _conn()
    url = 'https://scoped.example.com'
    await _call(
        conn,
        'create',
        **_create_args(type='scopedone', fields={'url': url, 'scopes': ['logs', 'docs']}, secretFields={}),
    )
    (created,) = keyring.created
    row_id = created.get('id') or 'new-1'

    _another_save_lands_first(keyring, monkeypatch, row_id, fields={'scopes': ('docs',)})
    with pytest.raises(TaskError) as refused:
        await _call(
            conn, 'update', credentialId=row_id, fields={'url': url, 'scopes': ['logs']}, scopesLoaded=['logs', 'docs']
        )
    assert (refused.value.field, 'holds none of token or scopes' in str(refused.value)) == ('fields', True)
    # The check went in with the write, and nothing was written: the row is what the other save left
    assert keyring.updated[-1].get('scope_edit') is not None
    assert keyring.rows[row_id].scopes == ('docs',)


@pytest.mark.asyncio
async def test_a_fields_save_that_would_pair_a_stale_certificate_with_a_rotated_key_is_refused_inside_the_write(
    keyring, monkeypatch
):
    """
    The certificate the form read is saved as it was; another save rotated the pair meanwhile.

    The stale certificate is a change of a field deciding where the key goes
    (the stored one is the rotated pair's), so the key guard made inside the
    write refuses it before any pair is read, and nothing is written. The
    pair check inside the write stands behind it (the next test).
    """
    from ....credentials.test_login_lane import _client_pair

    _postgres_with_client_cert(monkeypatch)
    cert, key = _client_pair()
    other_cert, other_key = _client_pair()
    base = {'host': 'db.example.com', 'port': 5432, 'user': 'app', 'scopes': ['write']}
    created = await _call(
        _conn(),
        'create',
        **_create_args(
            type='postgres', fields={**base, 'sslcert': cert}, secretFields={'password': APIKEY, 'sslkey': key}
        ),
    )
    row_id = created['id']

    # Another save rotated both, a pair that loads; this one still sends the certificate it read, unchanged,
    # so the check on the row as read has nothing to load
    rotated = dict(keyring.rows[row_id].fields, sslcert=other_cert)
    _another_save_lands_first(
        keyring, monkeypatch, row_id, fields={'fields': rotated}, secret={'password': APIKEY, 'sslkey': other_key}
    )
    with pytest.raises(TaskError, match='Changing sslcert needs the key entered again') as refused:
        await _call(
            _conn(), 'update', credentialId=row_id, fields={**base, 'sslcert': cert, 'scopes': ['write', 'read']}
        )
    assert 'PRIVATE KEY' not in str(refused.value)
    # Nothing written: the rotated pair stands
    assert keyring.rows[row_id].fields['sslcert'] == other_cert
    assert secret_fields(keyring.secrets[row_id])['sslkey'] == other_key


def test_the_check_inside_the_write_refuses_a_certificate_and_key_that_do_not_load(monkeypatch):
    """The pair as the write would keep it: the row's certificate, and the key it would hold, read only when asked."""
    from types import SimpleNamespace

    from ....credentials.test_login_lane import _client_pair

    _postgres_with_client_cert(monkeypatch)
    ctype = cmd_credentials.credential_types().get('postgres')
    cert, key = _client_pair()
    _other_cert, other_key = _client_pair()
    fields = {'host': 'db.example.com', 'port': 5432, 'user': 'app', 'sslcert': cert}
    row = SimpleNamespace(fields=fields, scopes=('write',), origin='')

    # The key this save keeps (none given): read from the write's secret, the rotated one, which is not cert's
    check = cmd_credentials._row_check('postgres', ctype, None)
    with pytest.raises(TaskError, match='sslcert and sslkey do not load') as refused:
        check(row, lambda: {'password': APIKEY, 'sslkey': other_key})
    assert refused.value.field == 'secretFields' and 'PRIVATE KEY' not in str(refused.value)

    # The pair that loads passes, and a save giving its secrets is checked with them, never reading the kept ones
    check(row, lambda: {'password': APIKEY, 'sslkey': key})
    given = cmd_credentials._row_check('postgres', ctype, {'password': APIKEY, 'sslkey': key})
    given(row, lambda: pytest.fail('the kept secret was read though this save gives its own'))


def test_the_check_inside_the_write_counts_a_kept_secret_of_spaces_alone_as_none(monkeypatch):
    """A legacy row's kept token of spaces is no token, as the check before the write counts it: one group held."""
    from types import SimpleNamespace

    from ....credentials.types_fixture import BEARER, kind

    schemas = {
        'scopedone': {
            **kind(BEARER, names=('url', 'token'), scoped=True, oneOf=[['token'], ['scopes']]),
            'type': 'scopedone',
        }
    }
    table = CredentialTypes.from_mapping(schemas, strict=True)
    monkeypatch.setattr('ai.credentials.credential_types.load_credential_types', lambda: schemas)
    monkeypatch.setattr(cmd_credentials, 'credential_types', lambda: table)
    ctype = table.get('scopedone')
    row = SimpleNamespace(fields={'url': 'https://scoped.example.com'}, scopes=('logs',), origin='')

    # Saved unchanged: its scopes are its one group, and the kept token of spaces holds nothing
    cmd_credentials._row_check('scopedone', ctype, None)(row, lambda: {'token': '   '})
    # A real token beside the scopes is two groups, refused as before
    with pytest.raises(TaskError):
        cmd_credentials._row_check('scopedone', ctype, None)(row, lambda: {'token': 'tk-live-1'})


@pytest.mark.asyncio
async def test_a_keyring_that_cannot_take_the_row_check_keeps_the_check_made_before_the_write(keyring, monkeypatch):
    """A keyring of an earlier release (no row_check in its update): the save goes on, held to the first check only."""
    from ....credentials.types_fixture import BEARER, kind

    schemas = {
        'scopedone': {
            **kind(BEARER, names=('url', 'token'), scoped=True, oneOf=[['token'], ['scopes']]),
            'type': 'scopedone',
        }
    }
    table = CredentialTypes.from_mapping(schemas, strict=True)
    monkeypatch.setattr('ai.credentials.credential_types.load_credential_types', lambda: schemas)
    monkeypatch.setattr(cmd_credentials, 'credential_types', lambda: table)
    conn = _conn()
    await _call(
        conn,
        'create',
        **_create_args(type='scopedone', fields={'url': 'https://s.example.com', 'scopes': ['logs']}, secretFields={}),
    )
    (created,) = keyring.created
    row_id = created.get('id') or 'new-1'
    write = keyring.update
    asked = []

    def earlier_release(
        row_id,
        *,
        org_id,
        name=None,
        secret=None,
        origin=None,
        fields=None,
        scopes=None,
        status=None,
        scope_edit=None,
        key_guard=None,
    ):
        asked.append(row_id)
        return write(
            row_id,
            org_id=org_id,
            name=name,
            secret=secret,
            origin=origin,
            fields=fields,
            scopes=scopes,
            status=status,
            scope_edit=scope_edit,
            key_guard=key_guard,
        )

    monkeypatch.setattr(keyring, 'update', earlier_release)
    await _call(conn, 'update', credentialId=row_id, fields={'url': 'https://s2.example.com'})
    assert asked == [row_id] and keyring.rows[row_id].fields == {'url': 'https://s2.example.com'}


# =============================================================================
# SECRET FIELDS AS AN EDIT: a secret field left out of an update is kept
# =============================================================================

#: A type that requires both of its secret fields
TWO_REQUIRED = {
    **TWO_KEYS,
    'type': 'tworequired',
    'properties': [*TWO_KEYS['properties'][:2], {**TWO_KEYS['properties'][2], 'required': True}],
}


def _serve(monkeypatch, schema: Dict[str, Any]) -> None:
    """Serve one credential type, as the engine would."""
    schemas = {schema['type']: schema}
    table = CredentialTypes.from_mapping(schemas, strict=True)
    monkeypatch.setattr('ai.credentials.credential_types.load_credential_types', lambda: schemas)
    monkeypatch.setattr(cmd_credentials, 'credential_types', lambda: table)


@pytest.mark.asyncio
async def test_changing_a_database_password_keeps_its_read_password_and_client_key(keyring, monkeypatch):
    """A login holds four optional secret fields; the form sends only the one typed, and the others stay held."""
    from ....credentials.test_login_lane import _client_pair

    _postgres_with_client_cert(monkeypatch)
    cert, key = _client_pair('key-pass-0001')
    fields = {'host': 'db.example.com', 'port': 5432, 'user': 'app', 'readUser': 'reader', 'sslcert': cert}
    held = {'password': APIKEY, 'readPassword': 'read-pass-0001', 'sslkey': key, 'sslpassword': 'key-pass-0001'}
    created = await _call(
        _conn(), 'create', **_create_args(type='postgres', fields={**fields, 'scopes': ['read']}, secretFields=held)
    )

    await _call(_conn(), 'update', credentialId=created['id'], secretFields={'password': ROTATED}, destination=fields)

    assert secret_fields(keyring.secrets[created['id']]) == {**held, 'password': ROTATED}
    # Handed to the keyring as an edit, applied there to what it holds at its write, never sealed whole here
    assert 'secret' not in keyring.updated[-1]
    assert keyring.updated[-1]['secret_edit'].fields == (('password', ROTATED),)


@pytest.mark.asyncio
async def test_changing_one_of_two_required_secrets_needs_no_retyping_of_the_other(keyring, monkeypatch):
    _serve(monkeypatch, TWO_REQUIRED)
    url = {'url': 'https://q.example.com'}
    created = await _call(
        _conn(), 'create', **_create_args(type='tworequired', secretFields={'apikey': APIKEY, 'signing': 'sign-0001'})
    )

    body = await _call(_conn(), 'update', credentialId=created['id'], secretFields={'apikey': ROTATED}, destination=url)

    assert secret_fields(keyring.secrets[created['id']]) == {'apikey': ROTATED, 'signing': 'sign-0001'}
    assert body['sendingTo'] == url
    # The receipt names the field changed, never a value
    _no_secret(json.dumps(body))


@pytest.mark.asyncio
async def test_a_move_still_replaces_the_secret_whole_with_every_required_field(keyring, monkeypatch):
    # Where the key goes changes: no held field may reach the new place, so the fields given replace them whole
    _serve(monkeypatch, TWO_REQUIRED)
    created = await _call(
        _conn(), 'create', **_create_args(type='tworequired', secretFields={'apikey': APIKEY, 'signing': 'sign-0001'})
    )
    moved = {'url': 'https://q2.example.com'}

    with pytest.raises(TaskError, match='needs signing in secretFields') as refused:
        await _call(
            _conn(),
            'update',
            credentialId=created['id'],
            fields=moved,
            secretFields={'apikey': ROTATED},
            destination=moved,
        )
    assert refused.value.field == 'secretFields'
    assert secret_fields(keyring.secrets[created['id']]) == {'apikey': APIKEY, 'signing': 'sign-0001'}

    await _call(
        _conn(),
        'update',
        credentialId=created['id'],
        fields=moved,
        secretFields={'apikey': ROTATED, 'signing': 'sign-0002'},
        destination=moved,
    )
    assert secret_fields(keyring.updated[-1]['secret']) == {'apikey': ROTATED, 'signing': 'sign-0002'}
    assert 'secret_edit' not in keyring.updated[-1]


@pytest.mark.asyncio
async def test_a_keyring_that_cannot_edit_a_secret_is_refused_in_words_and_keeps_every_field(keyring, monkeypatch):
    # A keyring of an earlier release replaces the secret whole: an edit sent there whole would drop the others
    _serve(monkeypatch, TWO_KEYS)
    created = await _call(
        _conn(), 'create', **_create_args(type='twokey', secretFields={'apikey': APIKEY, 'signing': 'sign-0001'})
    )
    held = keyring.update

    def older_update(
        row_id,
        *,
        org_id,
        name=None,
        secret=None,
        origin=None,
        fields=None,
        scopes=None,
        status=None,
        scope_edit=None,
        key_guard=None,
        row_check=None,
    ):
        return held(
            row_id,
            org_id=org_id,
            name=name,
            secret=secret,
            origin=origin,
            fields=fields,
            scopes=scopes,
            status=status,
            scope_edit=scope_edit,
            key_guard=key_guard,
            row_check=row_check,
        )

    monkeypatch.setattr(keyring, 'update', older_update)
    with pytest.raises(RuntimeError) as refused:
        await _call(
            _conn(),
            'update',
            credentialId=created['id'],
            secretFields={'signing': 'sign-0002'},
            destination={'url': 'https://q.example.com'},
        )
    assert str(refused.value) == cmd_credentials._NO_SECRET_EDIT
    assert secret_fields(keyring.secrets[created['id']]) == {'apikey': APIKEY, 'signing': 'sign-0001'}

    # Every secret field the type declares, given, replaces the secret whole, which that keyring does
    await _call(
        _conn(),
        'update',
        credentialId=created['id'],
        secretFields={'apikey': ROTATED, 'signing': 'sign-0002'},
        destination={'url': 'https://q.example.com'},
    )
    assert secret_fields(keyring.secrets[created['id']]) == {'apikey': ROTATED, 'signing': 'sign-0002'}


@pytest.mark.asyncio
async def test_the_file_keyring_keeps_the_fields_an_update_leaves_out(file_keyring, monkeypatch):
    # The command and the file keyring together: the optional field left out is kept, the one given replaced
    _serve(monkeypatch, TWO_KEYS)
    created = await _call(
        _conn(), 'create', **_create_args(type='twokey', secretFields={'apikey': APIKEY, 'signing': 'sign-0001'})
    )

    await _call(
        _conn(),
        'update',
        credentialId=created['id'],
        secretFields={'apikey': ROTATED},
        destination={'url': 'https://q.example.com'},
    )

    assert secret_fields(file_keyring.secret(created['id'])) == {'apikey': ROTATED, 'signing': 'sign-0001'}


@pytest.mark.asyncio
async def test_an_edit_of_a_secret_that_does_not_open_is_refused_and_writes_nothing(file_keyring, monkeypatch):
    # The fields left out cannot be read, so they cannot be kept: refused naming the file, never a key. Every
    # secret field the type declares, given, still replaces the seal whole (the repair stays)
    _serve(monkeypatch, TWO_KEYS)
    created = await _call(
        _conn(), 'create', **_create_args(type='twokey', secretFields={'apikey': APIKEY, 'signing': 'sign-0001'})
    )
    _tamper(file_keyring, created['id'])

    with pytest.raises(CredentialsFileError) as refused:
        await _call(
            _conn(),
            'update',
            credentialId=created['id'],
            secretFields={'signing': 'sign-0002'},
            destination={'url': 'https://q.example.com'},
        )
    assert file_keyring.path in str(refused.value) and APIKEY not in str(refused.value)
    with pytest.raises(CredentialsFileError):
        file_keyring.secret(created['id'])

    await _call(
        _conn(),
        'update',
        credentialId=created['id'],
        secretFields={'apikey': ROTATED, 'signing': 'sign-0002'},
        destination={'url': 'https://q.example.com'},
    )
    assert secret_fields(file_keyring.secret(created['id'])) == {'apikey': ROTATED, 'signing': 'sign-0002'}


# =============================================================================
# REMOVING A HELD OPTIONAL SECRET FIELD, AND READING WHICH ARE HELD
# =============================================================================


@pytest.mark.asyncio
async def test_an_optional_secret_field_is_removed_and_the_others_kept(keyring, monkeypatch):
    _serve(monkeypatch, TWO_KEYS)
    created = await _call(
        _conn(), 'create', **_create_args(type='twokey', secretFields={'apikey': APIKEY, 'signing': 'sign-0001'})
    )

    await _call(_conn(), 'update', credentialId=created['id'], clearSecretFields=['signing'])

    assert secret_fields(keyring.secrets[created['id']]) == {'apikey': APIKEY}
    assert keyring.updated[-1]['secret_edit'].clear == ('signing',)
    assert 'secret' not in keyring.updated[-1]


@pytest.mark.asyncio
async def test_a_field_is_set_and_another_removed_in_one_edit(keyring, monkeypatch):
    _postgres_with_client_cert(monkeypatch)
    fields = {'host': 'db.example.com', 'port': 5432, 'user': 'app', 'readUser': 'reader'}
    created = await _call(
        _conn(),
        'create',
        **_create_args(
            type='postgres',
            fields={**fields, 'scopes': ['read']},
            secretFields={'password': APIKEY, 'readPassword': 'read-pass-0001'},
        ),
    )

    await _call(
        _conn(),
        'update',
        credentialId=created['id'],
        secretFields={'password': ROTATED},
        clearSecretFields=['readPassword'],
        destination=fields,
    )

    assert secret_fields(keyring.secrets[created['id']]) == {'password': ROTATED}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'clear, said',
    [
        (['apikey'], 'A twokey connection requires apikey: a required secret field can be replaced, never removed'),
        (
            ['token'],
            'clearSecretFields names token: no secret field of a twokey connection, which takes apikey, signing',
        ),
        ([], 'clearSecretFields is a list of the secret fields to remove, at least one, each by name'),
        ('signing', 'clearSecretFields is a list of the secret fields to remove, at least one, each by name'),
        ([''], 'clearSecretFields is a list of the secret fields to remove, at least one, each by name'),
    ],
    ids=['a required one', 'an undeclared one', 'an empty list', 'not a list', 'an empty name'],
)
async def test_a_removal_the_type_does_not_allow_is_refused_naming_it(keyring, monkeypatch, clear, said):
    _serve(monkeypatch, TWO_KEYS)
    created = await _call(
        _conn(), 'create', **_create_args(type='twokey', secretFields={'apikey': APIKEY, 'signing': 'sign-0001'})
    )

    with pytest.raises(TaskError) as refused:
        await _call(_conn(), 'update', credentialId=created['id'], clearSecretFields=clear)

    assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, 'clearSecretFields')
    assert str(refused.value) == said
    assert secret_fields(keyring.secrets[created['id']]) == {'apikey': APIKEY, 'signing': 'sign-0001'}


@pytest.mark.asyncio
async def test_a_field_both_given_and_removed_is_refused(keyring, monkeypatch):
    _serve(monkeypatch, TWO_KEYS)
    created = await _call(
        _conn(), 'create', **_create_args(type='twokey', secretFields={'apikey': APIKEY, 'signing': 'sign-0001'})
    )

    with pytest.raises(TaskError) as refused:
        await _call(
            _conn(),
            'update',
            credentialId=created['id'],
            secretFields={'signing': 'sign-0002'},
            clearSecretFields=['signing'],
            destination={'url': 'https://q.example.com'},
        )

    assert refused.value.field == 'clearSecretFields'
    assert str(refused.value) == 'signing cannot be both given in secretFields and removed'
    assert secret_fields(keyring.secrets[created['id']]) == {'apikey': APIKEY, 'signing': 'sign-0001'}


@pytest.mark.asyncio
async def test_removing_a_field_not_held_changes_nothing_and_the_receipt_names_it(keyring, monkeypatch):
    _serve(monkeypatch, TWO_KEYS)
    created = await _call(_conn(), 'create', **_create_args(type='twokey', secretFields={'apikey': APIKEY}))
    audited = []
    monkeypatch.setattr(cmd_credentials, '_audit', _record_audit(audited))

    await _call(_conn(), 'update', credentialId=created['id'], clearSecretFields=['signing'])

    assert secret_fields(keyring.secrets[created['id']]) == {'apikey': APIKEY}
    [(kind, receipt)] = audited
    assert kind == 'update' and receipt['secretFieldsCleared'] == ['signing']
    assert receipt['changed'] == ['clearSecretFields']
    _no_secret(receipt)


def _record_audit(audited):
    """An audit stand-in that keeps each receipt."""

    async def record(caller, kind, receipt):
        audited.append((kind, receipt))

    return record


@pytest.mark.asyncio
async def test_get_names_the_secret_fields_a_connection_holds_never_their_values(keyring, monkeypatch):
    _serve(monkeypatch, TWO_KEYS)
    created = await _call(
        _conn(), 'create', **_create_args(type='twokey', secretFields={'apikey': APIKEY, 'signing': 'sign-0001'})
    )

    body = await _call(_conn(), 'get', credentialId=created['id'])

    assert body['secretFieldsHeld'] == ['apikey', 'signing']
    assert 'heldUnknown' not in body
    listed = [row for row in (await _call(_conn(), 'list'))['credentials'] if row['id'] == created['id']]
    assert {key: value for key, value in body.items() if key != 'secretFieldsHeld'} == listed[0]
    _no_secret(body)


@pytest.mark.asyncio
async def test_get_of_a_disabled_connection_says_its_secret_fields_are_not_known(keyring):
    body = await _call(_conn(), 'get', credentialId='own-disabled')

    assert body['heldUnknown'] is True and 'secretFieldsHeld' not in body
    assert body['heldUnknownReason'] == cmd_credentials._HELD_NOT_ACTIVE
    assert [call for call in keyring.calls if call[0] == 'secret'] == []


@pytest.mark.asyncio
async def test_get_of_a_connection_the_caller_cannot_see_is_answered_as_an_unknown_id(keyring):
    answers = []
    for row_id in ('someone-else', 'other-team', 'other-org', 'no-such-row'):
        with pytest.raises(PermissionError) as refused:
            await _call(_conn(), 'get', credentialId=row_id)
        answers.append(str(refused.value))
    assert set(answers) == {NOT_YOURS}
    assert [call for call in keyring.calls if call[0] == 'secret'] == []


@pytest.mark.asyncio
async def test_get_of_a_secret_that_does_not_open_answers_unknown_never_an_error(file_keyring, monkeypatch):
    _serve(monkeypatch, TWO_KEYS)
    created = await _call(_conn(), 'create', **_create_args(type='twokey', secretFields={'apikey': APIKEY}))
    _tamper(file_keyring, created['id'])

    body = await _call(_conn(), 'get', credentialId=created['id'])

    assert body['heldUnknown'] is True and 'secretFieldsHeld' not in body
    assert body['heldUnknownReason'] == cmd_credentials._HELD_DOES_NOT_OPEN
    assert file_keyring.path not in json.dumps(body)


@pytest.mark.asyncio
async def test_the_file_keyring_removes_a_field_through_the_command(file_keyring, monkeypatch):
    _serve(monkeypatch, TWO_KEYS)
    created = await _call(
        _conn(), 'create', **_create_args(type='twokey', secretFields={'apikey': APIKEY, 'signing': 'sign-0001'})
    )

    await _call(_conn(), 'update', credentialId=created['id'], clearSecretFields=['signing'])

    assert secret_fields(file_keyring.secret(created['id'])) == {'apikey': APIKEY}
    assert (await _call(_conn(), 'get', credentialId=created['id']))['secretFieldsHeld'] == ['apikey']


@pytest.mark.asyncio
async def test_the_retired_verify_switch_is_refused_by_name_and_the_forms_next_save_drops_it(keyring, monkeypatch):
    """S3 and Azure Blob always verify: verifyCertificate is no field of theirs, so a save sending it is refused by
    name. A row that still holds it keeps it until the form's next save, which replaces the fields whole.
    """
    _all_fixture_types(monkeypatch)
    _held(keyring, 'own-s3', 's3', {**_S3, 'verifyCertificate': False})

    with pytest.raises(TaskError) as refused:
        await _call(_conn(), 'update', credentialId='own-s3', fields={**_S3, 'verifyCertificate': False})
    assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, 'fields')
    assert str(refused.value).startswith('fields names verifyCertificate: no field of a s3 connection')
    assert keyring.rows['own-s3'].fields == {**_S3, 'verifyCertificate': False}

    # The form sends the fields it declares; that moves no key, and the retired one goes with the save
    await _call(_conn(), 'update', credentialId='own-s3', fields=_S3)
    assert keyring.rows['own-s3'].fields == _S3


# =============================================================================
# A REVOCATION REACHES THE LIVE CONTROLS WHATEVER WAS READ, AND BEFORE THE RECEIPT
# =============================================================================


@pytest.mark.asyncio
async def test_disabling_a_row_read_as_disabled_still_reaches_its_controls_as_a_revocation(keyring):
    """The status read before the write may be stale (enabled and built on meanwhile): the write's own says."""
    server = _LiveServer(keyring)

    await _call(_egress_conn(server), 'update', credentialId='own-disabled', status='disabled')

    assert [(change['row_id'], change['revoked']) for change in server.changes] == [('own-disabled', True)]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('subcommand', 'change'),
    [('update', {'status': 'disabled'}), ('delete', {})],
    ids=['disable', 'delete'],
)
async def test_a_receipt_that_fails_still_reaches_the_live_controls(keyring, monkeypatch, subcommand, change):
    """The reach goes before the receipt is awaited: a receipt that fails never leaves a revoked connection in use."""
    server = _LiveServer(keyring)

    async def unrecorded(caller, action, data):
        raise RuntimeError('the audit log cannot be written')

    monkeypatch.setattr(cmd_credentials, '_audit', unrecorded)
    with pytest.raises(RuntimeError):
        await _call(_egress_conn(server), subcommand, credentialId='own', **change)

    assert [(told['row_id'], told['revoked']) for told in server.changes] == [('own', True)]
