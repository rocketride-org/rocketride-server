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
or team it trusts, so nothing crosses an org. Each level (a person, a team,
the org) chooses only its own connections, and only whoever may change a
level chooses for it. A credential is listed only to the people who can see
it, and changed or deleted only by those whose role create asks for; every
other case gets one refusal. Secret
fields reach the keyring as one JSON object, and no secret comes back in any
answer or error. Tests bypass the multi-mixin ``TaskConn`` and drive the mixin
with a fake keyring, then once with the OSS file keyring.
"""

from __future__ import annotations

import asyncio
import base64
import dataclasses
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Tuple

import pytest

from ai.account import account
from ai.account.models import AccountInfo
from ai.egress.credential_types import CredentialTypes, credential_types, sending_fields
from ai.egress import credentials_file
from ai.egress.credentials_file import CredentialsFileError, FileKeyringBackend
from ai.egress.http_relay import render_auth
from ai.egress.keyring import AccountRef, KeyringAdmin, ScopeEdit, keyring_backend, secret_fields, set_keyring_backend
from ai.egress.rules import target_refusal
from ai.egress.task_identity import KeyringAccountStore
from ai.modules.task import task_credentials
from ai.modules.task.commands import cmd_credentials
from ai.modules.task.commands.cmd_credentials import (
    NOT_YOUR_LEVEL,
    NOT_YOURS,
    NOT_YOURS_TO_CHANGE,
    SESSION_CHANGED,
    CredentialsCommands,
)
from ai.modules.task.types import SessionChanged, TaskError

ORG = 'org-1'
USER = 'user-1'
HOME = 'team-1'
OTHER_TEAM = 'team-2'

#: Every subcommand, in the order the refusal of an unknown one names them.
SUBCOMMANDS = ('context', 'types', 'agents', 'choose', 'allow', 'create', 'test', 'list', 'update', 'delete')

#: The agent (a dev pipeline) the tests choose for, as its run keys it.
AGENT = 'dev:docBrain'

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
        return found + [AccountRef('row-x', 'org', 'openai', 'llm', '', {}, ())]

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

    def choices_of(self, *, org_id, row_id):
        self.calls.append(('choices_of', row_id))
        return sum(1 for key, chosen in self.choices.items() if key[0] == org_id and chosen == row_id)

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

        A dev pipeline's is recorded for USER unless ``recorded_by`` says who; a published one's for nobody.
        """
        recorder = USER if key.startswith('dev:') else None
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
    ):
        given = {
            'name': name,
            'secret': secret,
            'origin': origin,
            'fields': fields,
            'scopes': scopes,
            'status': status,
            'scope_edit': scope_edit,
        }
        self.updated.append({'row_id': row_id, 'org_id': org_id, **{k: v for k, v in given.items() if v is not None}})
        self.guards.append((row_id, key_guard))
        row = self.rows.get(row_id)
        if row is None or row.org_id != org_id:
            raise KeyError(row_id)
        if key_guard is not None:
            # As the protocol has it: against the row and key held now, before anything is written
            key_guard.check(row, bool(secret_fields(self.secrets.get(row_id) or json.dumps({'apikey': APIKEY}))))
        changes = {k: v for k, v in given.items() if v is not None and k not in ('secret', 'scope_edit')}
        if 'scopes' in changes:
            changes['scopes'] = tuple(changes['scopes'])
        if scope_edit is not None:
            # As the protocol has it: applied to the scopes held now, in this write
            changes['scopes'] = tuple(scope_edit.apply(row.scopes))
        if secret is not None:
            self.secrets[row_id] = secret
        row = dataclasses.replace(row, updated_at=ADDED + timedelta(hours=1), **changes)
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
@pytest.mark.parametrize('subcommand', ['agents', 'list'])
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
    assert set(qdrant) == {'type', 'label', 'description', 'fields', 'sendingFields', 'normalizedFields'}
    assert qdrant['label'] == 'Qdrant' and qdrant['description']
    # The fields an edit of which needs the key again (T1), the very list update reads; a fixed origin has none
    assert qdrant['sendingFields'] == ['caCertificate', 'url']
    assert by_type['openai']['sendingFields'] == []
    # Those kept in the server's own form, left to update's refusal by a form: a host template's field, no other
    assert by_type['pipedrive']['normalizedFields'] == ['company']
    assert 'company' in by_type['pipedrive']['sendingFields']
    assert qdrant['normalizedFields'] == [] and by_type['openai']['normalizedFields'] == []
    assert all(set(kind['normalizedFields']) <= set(kind['sendingFields']) for kind in body['types'])
    assert by_type['postgres']['sendingFields'] == sorted(sending_fields(credential_types().get('postgres')))
    assert [field['path'] for field in qdrant['fields']] == ['url', 'apikey', 'scopes', 'caCertificate']
    assert [bool(field.get('secret')) for field in qdrant['fields']] == [False, True, False, False]
    assert 'openai' in by_type
    labels = [kind['label'].lower() for kind in body['types']]
    assert labels == sorted(labels)
    # A storage type says its scopes may be patterns ("*" is every bucket); no other type carries the flag
    assert by_type['s3']['scopePatterns'] is True and by_type['azure_blob']['scopePatterns'] is True
    assert [kind['type'] for kind in body['types'] if 'scopePatterns' in kind] == sorted(
        ['s3', 'azure_blob', 'google_storage'], key=lambda name: by_type[name]['label'].lower()
    )
    # Where a credential is sent and what it may reach stay on the server
    # (no type's member: a description may well say "authentication")
    assert not [kind['type'] for kind in body['types'] if {'auth', 'allow', 'deny', 'origin'} & set(kind)]
    assert '$apikey' not in json.dumps(body)
    assert keyring.calls == []


# =============================================================================
# AGENTS
# =============================================================================


def _choose(conn, node_id: str = 'qdrant_1', agent: str = AGENT, **levels: Any):
    """Send ``choose`` for one node: ``user=``, ``org=`` a connection id (or None), ``teams={team id: id}``."""
    changes = [{'level': {'kind': kind}, 'connectionId': levels[kind]} for kind in ('user', 'org') if kind in levels]
    changes += [
        {'level': {'kind': 'team', 'teamId': team}, 'connectionId': chosen}
        for team, chosen in (levels.get('teams') or {}).items()
    ]
    return _call(conn, 'choose', agentKey=agent, nodeId=node_id, changes=changes)


@pytest.mark.asyncio
async def test_agents_lists_each_pipelines_credentialed_nodes_with_what_they_need(keyring):
    keyring.need('qdrant_1', scopes=['read', 'invoices'], title='Knowledge base', pipeline='Doc brain')
    keyring.need('llm_1', 'openai', pipeline='Doc brain')
    keyring.need('store_1', key='acme.search')
    # Another org's agent, and a row that names no node: neither is listed
    keyring.need('qdrant_9', org_id='org-2')
    keyring.needs.append({'org_id': ORG, 'pipeline_key': AGENT, 'node_id': '', 'type': 'qdrant'})

    body = await _call(_conn(), 'agents', orgId='org-2')

    assert body == {
        'agents': [
            {
                'key': 'acme.search',
                # No name and no title recorded: the key and the node's id
                'name': 'acme.search',
                'nodes': [
                    {'nodeId': 'store_1', 'title': 'store_1', 'type': 'qdrant', 'scopes': [], 'choices': {'teams': {}}}
                ],
            },
            {
                'key': AGENT,
                'name': 'Doc brain',
                'nodes': [
                    {
                        'nodeId': 'qdrant_1',
                        'title': 'Knowledge base',
                        'type': 'qdrant',
                        'scopes': ['read', 'invoices'],
                        'choices': {'teams': {}},
                    },
                    {'nodeId': 'llm_1', 'title': 'llm_1', 'type': 'openai', 'scopes': [], 'choices': {'teams': {}}},
                ],
            },
        ]
    }
    assert ('requirements', (ORG, None)) in keyring.calls


@pytest.mark.asyncio
@pytest.mark.parametrize('role', [MEMBER, TEAM_ADMIN, ORG_ADMIN], ids=['member', 'team admin', 'org admin'])
async def test_agents_shows_a_dev_pipeline_to_the_person_who_recorded_it_alone(keyring, role):
    keyring.need('qdrant_1', pipeline='Mine')
    # The same dev key recorded by a colleague too, their own dev pipeline, and one recorded for nobody
    keyring.need('qdrant_1', recorded_by='user-2', scopes=['theirs'], pipeline='Theirs')
    keyring.need('qdrant_2', key='dev:theirWork', recorded_by='user-2')
    keyring.need('qdrant_3', key='dev:nobodys', recorded_by=None)
    # A published agent is everyone's in the org
    keyring.need('store_1', key='acme.search')

    mine = await _call(_conn(_info(**role)), 'agents')
    theirs = await _call(_conn(_info(user='user-2', **role)), 'agents')
    third = await _call(_conn(_info(user='user-3', **role)), 'agents')

    # Whatever the role: an admin is shown no more of another person's dev work than a member
    assert [(agent['key'], agent['name']) for agent in mine['agents']] == [
        ('acme.search', 'acme.search'),
        (AGENT, 'Mine'),
    ]
    assert [node['scopes'] for node in mine['agents'][1]['nodes']] == [[]]
    assert [(agent['key'], agent['name']) for agent in theirs['agents']] == [
        ('acme.search', 'acme.search'),
        (AGENT, 'Theirs'),
        ('dev:theirWork', 'dev:theirWork'),
    ]
    assert [node['scopes'] for node in theirs['agents'][1]['nodes']] == [['theirs']]
    assert [agent['key'] for agent in third['agents']] == ['acme.search']


@pytest.mark.asyncio
async def test_choose_checks_a_connections_type_against_the_requirement_the_caller_is_shown(keyring):
    # A colleague recorded the same dev node as an openai one: not this person's requirement
    keyring.need('qdrant_1', 'openai', recorded_by='user-2')
    keyring.need('qdrant_1')

    assert (await _choose(_conn(), user='own'))['choices'] == {'user': 'own', 'teams': {}}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'role, seen',
    [
        # A member: their own, their home team's and the org's
        (MEMBER, {'user': 'own', 'teams': {HOME: 'home-team'}, 'org': 'org-wide'}),
        # An admin of another team sees that team's too
        (OTHER_TEAM_ADMIN, {'user': 'own', 'teams': {HOME: 'home-team', OTHER_TEAM: 'other-team'}, 'org': 'org-wide'}),
        (ORG_ADMIN, {'user': 'own', 'teams': {HOME: 'home-team', OTHER_TEAM: 'other-team'}, 'org': 'org-wide'}),
    ],
    ids=['member', 'admin of another team', 'org admin'],
)
async def test_agents_shows_the_choices_of_the_levels_the_caller_sees_and_no_others(keyring, role, seen):
    keyring.need('qdrant_1')
    for kind, owner, row in (
        ('user', USER, 'own'),
        ('team', HOME, 'home-team'),
        ('team', OTHER_TEAM, 'other-team'),
        ('org', ORG, 'org-wide'),
        # Another person's choice is nobody else's to see
        ('user', 'user-2', 'someone-else'),
    ):
        keyring.choices[(ORG, kind, owner, AGENT, 'qdrant_1')] = row

    body = await _call(_conn(_info(**role)), 'agents')

    assert body['agents'][0]['nodes'][0]['choices'] == seen


# =============================================================================
# CHOOSE
# =============================================================================


@pytest.mark.asyncio
async def test_a_person_chooses_their_own_connection_for_a_node_and_clears_it(keyring):
    keyring.need('qdrant_1')
    conn = _conn()

    chosen = await _choose(conn, user='own')

    assert chosen == {'agentKey': AGENT, 'nodeId': 'qdrant_1', 'choices': {'user': 'own', 'teams': {}}}
    # Kept for the session's person and org, under the key the agent's run reads
    assert keyring.choices == {(ORG, 'user', USER, AGENT, 'qdrant_1'): 'own'}
    assert (await _call(conn, 'agents'))['agents'][0]['nodes'][0]['choices'] == {'user': 'own', 'teams': {}}

    cleared = await _choose(conn, user=None)
    assert cleared['choices'] == {'teams': {}} and keyring.choices == {}


@pytest.mark.asyncio
async def test_each_level_is_chosen_by_whoever_may_change_it_in_one_request(keyring):
    conn = _conn(_info(**ORG_ADMIN))

    body = await _choose(conn, user='own', org='org-wide', teams={HOME: 'home-team', OTHER_TEAM: 'other-team'})

    assert body['choices'] == {'user': 'own', 'teams': {HOME: 'home-team', OTHER_TEAM: 'other-team'}, 'org': 'org-wide'}
    assert keyring.chosen() == {
        ('user', USER, 'qdrant_1'): 'own',
        ('team', HOME, 'qdrant_1'): 'home-team',
        ('team', OTHER_TEAM, 'qdrant_1'): 'other-team',
        ('org', ORG, 'qdrant_1'): 'org-wide',
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'role, levels',
    [
        (MEMBER, {'teams': {HOME: 'home-team'}}),
        (MEMBER, {'org': 'org-wide'}),
        (TEAM_ADMIN, {'org': 'org-wide'}),
        # Admin of the home team, not of the other one
        (TEAM_ADMIN, {'teams': {OTHER_TEAM: 'other-team'}}),
        # A team of another org, or none at all
        (ORG_ADMIN, {'teams': {'team-of-org-2': 'other-org'}}),
        # Clearing takes the same right as choosing
        (MEMBER, {'teams': {HOME: None}}),
        # One level the caller may not change refuses the whole request
        (MEMBER, {'user': 'own', 'org': 'org-wide'}),
    ],
    ids=[
        'a member for their team',
        'a member for the org',
        'a team admin for the org',
        'a team admin for another team',
        'an org admin for a team not theirs',
        'a member clearing their team',
        'their own with one not theirs',
    ],
)
async def test_a_level_the_caller_may_not_change_is_refused_and_nothing_is_kept(keyring, role, levels):
    keyring.choices[(ORG, 'team', HOME, AGENT, 'qdrant_1')] = 'home-team'

    with pytest.raises(PermissionError) as refused:
        await _choose(_conn(_info(**role)), **levels)

    # One message, whatever the level: nothing tells a team of another org from one not administered
    assert str(refused.value) == NOT_YOUR_LEVEL
    assert keyring.chosen() == {('team', HOME, 'qdrant_1'): 'home-team'}
    assert not [call for call in keyring.calls if call[0] == 'set_choice']


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'levels',
    [
        # A person's own level takes their own connections only: not their team's, their org's or another's
        {'user': 'home-team'},
        {'user': 'org-wide'},
        {'user': 'someone-else'},
        {'user': 'own-other-org'},
        {'user': 'own-disabled'},
        {'user': 'gone'},
        # A team's level takes that team's own, the org's its own
        {'teams': {HOME: 'own'}},
        {'teams': {HOME: 'other-team'}},
        {'teams': {HOME: 'org-wide'}},
        {'org': 'own'},
        {'org': 'other-org'},
    ],
    ids=str,
)
async def test_a_level_chooses_only_its_own_active_connections(keyring, levels):
    with pytest.raises(PermissionError) as refused:
        await _choose(_conn(_info(**ORG_ADMIN)), **levels)

    # One message for all of them: nothing tells another org's row from a missing one
    assert str(refused.value) == NOT_YOURS
    assert keyring.choices == {}


@pytest.mark.asyncio
async def test_a_connection_of_another_type_than_the_node_needs_is_refused(keyring):
    keyring.need('qdrant_1')

    with pytest.raises(PermissionError, match=NOT_YOURS):
        await _choose(_conn(), user='own-google')
    assert keyring.choices == {}

    # A node whose requirement is not recorded yet takes any type: its run checks it
    await _choose(_conn(), node_id='unrecorded_1', user='own-google')
    assert keyring.chosen() == {('user', USER, 'unrecorded_1'): 'own-google'}


@pytest.mark.asyncio
async def test_a_connection_that_stops_being_the_levels_between_the_check_and_the_write_is_refused(keyring):
    original = keyring.set_choice

    def deleted_meanwhile(**arguments):
        del keyring.rows[arguments['row_id']]
        return original(**arguments)

    keyring.set_choice = deleted_meanwhile

    with pytest.raises(PermissionError, match=NOT_YOURS):
        await _choose(_conn(), user='own')
    assert keyring.choices == {}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'changes',
    [
        # Their own, then their home team's level given another team's connection of the right type
        [
            {'level': {'kind': 'user'}, 'connectionId': 'own'},
            {'level': {'kind': 'team', 'teamId': HOME}, 'connectionId': 'other-team'},
        ],
        # The org's, then their own level given another person's
        [
            {'level': {'kind': 'org'}, 'connectionId': 'org-wide'},
            {'level': {'kind': 'user'}, 'connectionId': 'someone-else'},
        ],
        # Their own, then the org's level given another org's
        [
            {'level': {'kind': 'user'}, 'connectionId': 'own'},
            {'level': {'kind': 'org'}, 'connectionId': 'other-org'},
        ],
    ],
    ids=['another teams', 'another persons', 'another orgs'],
)
async def test_a_request_whose_later_change_names_another_owners_connection_keeps_nothing(keyring, changes):
    """Each connection is checked against its level's exact owner before any choice is kept, not at the write."""
    keyring.need('qdrant_1')

    with pytest.raises(PermissionError) as refused:
        await _call(_conn(_info(**ORG_ADMIN)), 'choose', agentKey=AGENT, nodeId='qdrant_1', changes=changes)

    assert str(refused.value) == NOT_YOURS
    assert keyring.choices == {}
    assert not [call for call in keyring.calls if call[0] == 'set_choice']


@pytest.mark.asyncio
async def test_a_choice_is_refused_when_the_session_changes_while_the_keyring_is_read(keyring):
    # A team admin chooses for their team; while the connection is checked, the session becomes another person's
    conn = _conn(_info(**TEAM_ADMIN))
    original = keyring.get

    def signed_in_again(row_id):
        conn._account_info = _info(user='user-2')
        return original(row_id)

    keyring.get = signed_in_again

    with pytest.raises(PermissionError) as refused:
        await _choose(conn, teams={HOME: 'home-team'})

    assert str(refused.value) == NOT_YOUR_LEVEL
    assert keyring.choices == {}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'arguments, field',
    [
        ({'agentKey': '', 'nodeId': 'qdrant_1'}, 'agentKey'),
        ({'agentKey': 'x' * 513, 'nodeId': 'qdrant_1'}, 'agentKey'),
        ({'agentKey': 'dev:doc\nBrain', 'nodeId': 'qdrant_1'}, 'agentKey'),
        ({'nodeId': 'qdrant_1'}, 'agentKey'),
        ({'agentKey': AGENT, 'nodeId': 'qdrant 1'}, 'nodeId'),
        ({'agentKey': AGENT, 'nodeId': 'qdrant_1', 'changes': []}, 'changes'),
        ({'agentKey': AGENT, 'nodeId': 'qdrant_1', 'changes': 'own'}, 'changes'),
        ({'agentKey': AGENT, 'nodeId': 'qdrant_1', 'changes': None}, 'changes'),
        ({'agentKey': AGENT, 'nodeId': 'qdrant_1', 'changes': ['own']}, 'changes'),
        # A change names its connection, null to clear: left out is no change
        ({'agentKey': AGENT, 'nodeId': 'qdrant_1', 'changes': [{'level': {'kind': 'user'}}]}, 'changes'),
        ({'agentKey': AGENT, 'nodeId': 'qdrant_1', 'changes': [{'level': 'user', 'connectionId': 'own'}]}, 'level'),
        (
            {'agentKey': AGENT, 'nodeId': 'qdrant_1', 'changes': [{'level': {'kind': 'all'}, 'connectionId': 'own'}]},
            'level',
        ),
        (
            {'agentKey': AGENT, 'nodeId': 'qdrant_1', 'changes': [{'level': {'kind': 'team'}, 'connectionId': 'own'}]},
            'teamId',
        ),
        (
            {'agentKey': AGENT, 'nodeId': 'qdrant_1', 'changes': [{'level': {'kind': 'user'}, 'connectionId': ''}]},
            'credentialId',
        ),
        (
            {
                'agentKey': AGENT,
                'nodeId': 'qdrant_1',
                'changes': [
                    {'level': {'kind': 'user'}, 'connectionId': 'own'},
                    {'level': {'kind': 'user'}, 'connectionId': None},
                ],
            },
            'changes',
        ),
        # Longer than the tightest keyring keeps (the SaaS store's columns)
        ({'agentKey': 'a' * 256, 'nodeId': 'qdrant_1'}, 'agentKey'),
        ({'agentKey': AGENT, 'nodeId': 'n' * 129}, 'nodeId'),
    ],
)
async def test_choose_names_an_agent_a_node_and_one_change_per_level(keyring, arguments, field):
    with pytest.raises(TaskError) as refused:
        await _call(_conn(), 'choose', **{'changes': [{'level': {'kind': 'user'}, 'connectionId': 'own'}], **arguments})

    assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, field)
    assert keyring.calls == [] and keyring.choices == {}


@pytest.mark.asyncio
async def test_choices_are_each_persons_own(keyring):
    keyring.need('qdrant_1')
    await _choose(_conn(), user='own')

    # Another person of the same org, same agent and node (which they recorded too): nothing chosen for them
    keyring.need('qdrant_1', recorded_by='user-2')
    other = _conn(_info(user='user-2'))
    assert (await _call(other, 'agents'))['agents'][0]['nodes'][0]['choices'] == {'teams': {}}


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
    """R76: create, update, allow, choose and delete each write one audit entry; a refused one writes none."""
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
    await _choose(_conn(), user='own')
    await _call(_conn(), 'delete', credentialId=created['id'])

    # Step 2: one entry each, in order, as the person in their org
    assert [entry['reason'] for entry in entries] == [
        'credentials_create',
        'credentials_update',
        'credentials_allow',
        'credentials_choose',
        'credentials_delete',
    ]
    assert {(entry['user'], entry['source'], entry['org']) for entry in entries} == {(USER, 'credentials', ORG)}
    create, update, allow, choose, delete = (entry['data'] for entry in entries)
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
    assert choose == {
        'agentKey': AGENT,
        'nodeId': 'qdrant_1',
        'changes': [{'level': 'user', 'ownerId': USER, 'connectionId': 'own'}],
    }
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
    """R76: the entry follows the keyring's write, before the proxy's forget, a read-back or a later level can fail."""
    entries: List[str] = []

    async def audit(user_id, source, reason, request_data=None, response_data=None, org_id=None):
        entries.append((reason, request_data))

    monkeypatch.setattr(account, 'audit', audit)

    # Step 1: the request is cancelled while the proxy's forget runs, after an update
    # and a delete stood (a forget that FAILS is only warned of: the command answers)
    class _Cancelled(_EgressServer):
        def egress_forget_row(self, row_id: str) -> None:
            raise asyncio.CancelledError

    conn = _egress_conn(_Cancelled(keyring))
    with pytest.raises(asyncio.CancelledError):
        await _call(conn, 'update', credentialId='own', status='disabled')
    with pytest.raises(asyncio.CancelledError):
        await _call(conn, 'delete', credentialId='own')
    assert [reason for reason, _ in entries] == ['credentials_update', 'credentials_delete']

    # Step 2: a new row the keyring no longer lists when read back still leaves its receipt
    entries.clear()
    held = keyring.get
    monkeypatch.setattr(keyring, 'get', lambda row_id: None if row_id.startswith('new-') else held(row_id))
    with pytest.raises(RuntimeError, match='no longer lists it'):
        await _call(_conn(), 'create', **_create_args())
    assert [(reason, data['credentialId']) for reason, data in entries] == [('credentials_create', 'new-1')]
    monkeypatch.setattr(keyring, 'get', held)

    # Step 3: choose: the person's level is kept, then the org's write is refused; the kept one is recorded
    entries.clear()
    keyring.need('qdrant_1')
    keyring.add('mine', ORG, 'user', USER)
    kept = keyring.set_choice

    def refuse_the_org(**arguments):
        if arguments['owner_kind'] == 'org':
            raise KeyError(arguments['row_id'])
        return kept(**arguments)

    monkeypatch.setattr(keyring, 'set_choice', refuse_the_org)
    with pytest.raises(PermissionError):
        await _choose(_conn(_info(**ORG_ADMIN)), user='mine', org='org-wide')
    assert entries == [
        (
            'credentials_choose',
            {
                'agentKey': AGENT,
                'nodeId': 'qdrant_1',
                'changes': [{'level': 'user', 'ownerId': USER, 'connectionId': 'mine'}],
            },
        )
    ]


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
async def test_a_created_credential_is_listed_and_chosen_at_once(keyring):
    conn = _conn()
    body = await _call(conn, 'create', **_create_args())

    listed = await _call(conn, 'list', scope='user', type='qdrant')
    await _choose(conn, user=body['id'])

    assert body['id'] in _ids(listed)
    assert keyring.chosen() == {('user', USER, 'qdrant_1'): body['id']}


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
    from ....egress.types_fixture import login

    schemas = {'postgres': {**login('postgres'), 'type': 'postgres'}}
    table = CredentialTypes.from_mapping(schemas, strict=True)
    monkeypatch.setattr('ai.egress.credential_types.load_credential_types', lambda: schemas)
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
    monkeypatch.setattr('ai.egress.credential_types.load_credential_types', lambda: {'twokey': TWO_KEYS})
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
async def test_an_update_with_empty_secret_fields_clears_an_optional_key_and_is_refused_for_a_required_one(keyring):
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

    # The key of a type that does not require one is cleared, stating where it went
    listed = await _call(
        conn, 'update', credentialId='own-local', secretFields={}, destination={'url': 'https://own-local.example.com'}
    )
    assert keyring.secrets['own-local'] == '{}' and listed['type'] == 'openai_compatible'

    # Omitted, it keeps the secret as it is
    await _call(
        conn,
        'update',
        credentialId='own-local',
        secretFields={'apikey': ROTATED},
        destination={'url': 'https://own-local.example.com'},
    )
    await _call(conn, 'update', credentialId='own-local', name='renamed-local')
    assert secret_fields(keyring.secrets['own-local']) == {'apikey': ROTATED}

    # A type that requires its key keeps it: the update is refused, naming the field
    keyring.add('own-dashscope', ORG, 'user', USER, provider='dashscope')
    before = len(keyring.updated)
    with pytest.raises(TaskError) as refused:
        await _call(conn, 'update', credentialId='own-dashscope', secretFields={})
    assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, 'secretFields')
    assert str(refused.value) == 'A dashscope connection needs apikey in secretFields'
    assert len(keyring.updated) == before and 'own-dashscope' not in keyring.secrets

    # A qdrant connection's key is optional (a keyless Qdrant, R121 A1): cleared as well
    listed = await _call(
        conn, 'update', credentialId='own', secretFields={}, destination={'url': 'https://own.example.com'}
    )
    assert keyring.secrets['own'] == '{}' and listed['type'] == 'qdrant'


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
    from ....egress.types_fixture import login

    schemas = {'postgres': {**login('postgres'), 'type': 'postgres'}}
    table = CredentialTypes.from_mapping(schemas, strict=True)
    monkeypatch.setattr('ai.egress.credential_types.load_credential_types', lambda: schemas)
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
async def test_a_database_connections_client_certificate_is_loaded_with_its_key_in_the_form(keyring, monkeypatch):
    """R121 store_postgres item 6: a certificate and key that would not load together are refused when saved."""
    from ....egress.test_login_lane import _client_pair
    from ....egress.types_fixture import field, login

    schema = login('postgres')
    secret = [{**field(name), 'secret': True} for name in ('sslkey', 'sslpassword')]
    schema['properties'] = [*schema['properties'], field('sslcert'), *secret]
    schemas = {'postgres': {**schema, 'type': 'postgres'}}
    table = CredentialTypes.from_mapping(schemas, strict=True)
    monkeypatch.setattr('ai.egress.credential_types.load_credential_types', lambda: schemas)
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


def _postgres_with_client_cert(monkeypatch) -> None:
    """Serve a postgres login type that takes a client certificate (``sslcert``) and its key (``sslkey``, ``sslpassword``)."""
    from ....egress.types_fixture import field, login

    schema = login('postgres')
    secret = [{**field(name), 'secret': True} for name in ('sslkey', 'sslpassword')]
    schema['properties'] = [*schema['properties'], field('sslcert'), *secret]
    schemas = {'postgres': {**schema, 'type': 'postgres'}}
    table = CredentialTypes.from_mapping(schemas, strict=True)
    monkeypatch.setattr('ai.egress.credential_types.load_credential_types', lambda: schemas)
    monkeypatch.setattr(cmd_credentials, 'credential_types', lambda: table)


@pytest.mark.asyncio
async def test_a_client_certificate_and_key_are_checked_as_the_connection_will_hold_them(keyring, monkeypatch):
    """CodeRabbit on #3741: one without the other is refused as a login refuses it, and a new certificate is loaded with the key kept."""
    from ....egress.test_login_lane import _client_pair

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
        destination={'host': 'db.example.com', 'port': 5432},
    )
    assert keyring.rows[row_id].fields['sslcert'] == other_cert
    # ... and the key the keyring stored is the replacement, never the pair checked and the old key kept
    assert json.loads(keyring.updated[-1]['secret'])['sslkey'].strip() == other_key.strip()


@pytest.mark.asyncio
async def test_a_client_key_is_loaded_on_a_worker_only_for_a_caller_who_may_save_it(keyring, monkeypatch):
    """CodeRabbit on #3741: loading a key writes temporary files, so never on the server's loop, nor for a caller refused."""
    import threading

    from ....egress.test_login_lane import _client_pair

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
    from ....egress.types_fixture import field, login

    schema = login('postgres')
    schema['properties'] = [*schema['properties'], field('options')]
    schemas = {'postgres': {**schema, 'type': 'postgres'}}
    table = CredentialTypes.from_mapping(schemas, strict=True)
    monkeypatch.setattr('ai.egress.credential_types.load_credential_types', lambda: schemas)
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


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'fields, field, refusal',
    [
        ({'caCertificate': 'not a certificate'}, 'fields.caCertificate', 'caCertificate is not the PEM text'),
        ({'caCertificate': 'x' * (64 * 1024 + 1)}, 'fields.caCertificate', 'caCertificate is over 64 KB'),
        ({'verifyCertificate': 'no'}, 'fields.verifyCertificate', 'verifyCertificate is true or false'),
    ],
    ids=['not pem', 'too large', 'verify not a boolean'],
)
async def test_a_stores_bad_tls_fields_are_refused_in_the_form(keyring, monkeypatch, fields, field, refusal):
    """O7: a CA that would not load, or a verify switch that is not true or false, is refused as it is saved."""
    from ....egress.types_fixture import fixture_schemas

    schemas = {'s3': {**fixture_schemas()['s3'], 'type': 's3'}}
    table = CredentialTypes.from_mapping(schemas, strict=True)
    monkeypatch.setattr('ai.egress.credential_types.load_credential_types', lambda: schemas)
    monkeypatch.setattr(cmd_credentials, 'credential_types', lambda: table)
    base = {'endpoint': 'https://minio.example.com', 'region': 'us-east-1', 'accessKeyId': 'AKIA', 'scopes': ['b']}

    with pytest.raises(TaskError, match=refusal) as refused:
        await _call(
            _conn(),
            'create',
            **_create_args(type='s3', fields={**base, **fields}, secretFields={'secretAccessKey': APIKEY}),
        )
    assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, field)
    assert keyring.created == []

    # A CA that loads, and the check turned off, are kept as the connection's fields
    good = {**base, 'caCertificate': _pem_root(), 'verifyCertificate': False}
    await _call(_conn(), 'create', **_create_args(type='s3', fields=good, secretFields={'secretAccessKey': APIKEY}))
    kept = keyring.created[0]['fields']
    assert kept['caCertificate'] == good['caCertificate'] and kept['verifyCertificate'] is False


@pytest.mark.asyncio
async def test_a_custom_endpoint_that_is_no_url_is_refused_in_the_form_and_one_that_is_kept(keyring, monkeypatch):
    """A connection's own origin (customOrigin) is checked as it is saved, not at the first request."""
    from ....egress.types_fixture import fixture_schemas

    schemas = {'reducto': {**fixture_schemas()['reducto'], 'type': 'reducto'}}
    table = CredentialTypes.from_mapping(schemas, strict=True)
    monkeypatch.setattr('ai.egress.credential_types.load_credential_types', lambda: schemas)
    monkeypatch.setattr(cmd_credentials, 'credential_types', lambda: table)

    with pytest.raises(TaskError, match='customEndpoint is an http or https URL') as refused:
        await _call(
            _conn(),
            'create',
            **_create_args(type='reducto', fields={'customEndpoint': 'eu.platform'}, secretFields={'apikey': APIKEY}),
        )
    assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, 'fields.customEndpoint')

    good = {'customEndpoint': 'https://eu.platform.reducto.ai'}
    await _call(_conn(), 'create', **_create_args(type='reducto', fields=good, secretFields={'apikey': APIKEY}))
    assert keyring.created[0]['fields']['customEndpoint'] == good['customEndpoint']


def _serve_arangoish(monkeypatch) -> None:
    """Make the arangoish type (a Basic user or a JWT, oneOf user or token) the one the server serves."""
    from ....egress.types_fixture import arangoish

    schemas = {'arangoish': {**arangoish(), 'type': 'arangoish'}}
    table = CredentialTypes.from_mapping(schemas, strict=True)
    monkeypatch.setattr('ai.egress.credential_types.load_credential_types', lambda: schemas)
    monkeypatch.setattr(cmd_credentials, 'credential_types', lambda: table)


#: An ArangoDB server the arangoish connections below name.
ARANGO_URL = 'https://arango.example.com:8529'


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'fields, secrets, field, said',
    [
        (
            {'url': ARANGO_URL, 'user': 'ro:ot'},
            {'password': PASSWORD},
            'fields.user',
            'The arangoish connection\'s user holds a ":", which the user of a Basic credential cannot hold',
        ),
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
    ids=['user holding a colon', 'both groups', 'neither group'],
)
async def test_a_connection_its_placements_could_never_write_is_refused_in_the_form(
    keyring, monkeypatch, fields, secrets, field, said
):
    """A Basic user holding ":", and a connection holding none or two of its type's oneOf groups, are refused as saved."""
    _serve_arangoish(monkeypatch)

    with pytest.raises(TaskError) as refused:
        await _call(_conn(), 'create', **_create_args(type='arangoish', fields=fields, secretFields=secrets))
    assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, field)
    assert said in str(refused.value)
    _no_secret(str(refused.value))
    assert 'ro:ot' not in str(refused.value)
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
    # keeps (read by name only): neither. A new user holding ":": refused, naming the field
    for arguments, field, said in (
        (
            {'secretFields': {'token': ROTATED}, 'destination': {'url': ARANGO_URL}},
            'fields',
            'holds user and token together',
        ),
        ({'fields': {'url': ARANGO_URL}}, 'fields', 'holds none of user or token'),
        ({'fields': {'url': ARANGO_URL, 'user': 'ro:ot'}}, 'fields.user', 'user holds a ":"'),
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
# REGIONS AND HOST TEMPLATES (R269): kept as the proxy reads them, by both keyrings' one door
# =============================================================================


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'pasted',
    [
        'acme',
        'ACME',
        'acme.pipedrive.com',
        'https://acme.pipedrive.com/',
        'HTTPS://Acme.Pipedrive.com/api',
        'http://acme.pipedrive.com/api/',
    ],
)
async def test_create_keeps_a_pasted_pipedrive_domain_as_its_label(keyring, pasted):
    await _call(_conn(), 'create', **_create_args(type='pipedrive', fields={'company': pasted}))
    assert keyring.created[-1]['fields'] == {'company': 'acme'}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'pasted',
    # PINNED (Status): evil.com is two labels where Pipedrive takes one, so it is refused
    ['evil.com', 'https://acme.example.com', 'https://acme.pipedrive.com/api/v1', 'acme corp', '-acme', 7],
)
async def test_create_refuses_a_pipedrive_domain_that_is_no_label_as_a_field_error(keyring, pasted):
    with pytest.raises(TaskError) as refused:
        await _call(_conn(), 'create', **_create_args(type='pipedrive', fields={'company': pasted}))

    assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, 'fields.company')
    assert 'company' in str(refused.value) and str(pasted) not in str(refused.value)
    assert keyring.created == []
    _no_secret(str(refused.value))


@pytest.mark.asyncio
async def test_update_keeps_a_pasted_domain_as_its_label_and_refuses_one_that_is_none(keyring):
    keyring.add('own-pipedrive', ORG, 'user', USER, provider='pipedrive')
    conn = _conn()

    # A new company is a new host: the key comes again with it
    body = await _call(
        conn,
        'update',
        credentialId='own-pipedrive',
        fields={'company': 'https://ACME.pipedrive.com/'},
        secretFields={'apikey': ROTATED},
        # Stated as pasted: compared as it will be kept
        destination={'company': 'https://ACME.pipedrive.com/'},
    )
    assert keyring.rows['own-pipedrive'].fields == {'company': 'acme'} and body['fields'] == {'company': 'acme'}

    with pytest.raises(TaskError) as refused:
        await _call(conn, 'update', credentialId='own-pipedrive', fields={'company': 'evil.com'})
    assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, 'fields.company')
    assert keyring.rows['own-pipedrive'].fields == {'company': 'acme'}


@pytest.mark.asyncio
async def test_a_gmi_endpoint_url_is_kept_as_its_host_labels(keyring):
    await _call(_conn(), 'create', **_create_args(type='gmi', fields={'deployment': 'https://x.gmi-serving.com/v1'}))
    assert keyring.created[-1]['fields'] == {'deployment': 'x'}
    # PINNED (Status): gmi takes up to three labels, and the suffix is always appended by
    # design: evil.com is kept, and its requests go to evil.com.gmi-serving.com, never evil.com
    await _call(_conn(), 'create', **_create_args(type='gmi', name='second', fields={'deployment': 'evil.com'}))
    assert keyring.created[-1]['fields'] == {'deployment': 'evil.com'}
    # An empty one is kept for the field's default, the serverless API
    await _call(_conn(), 'create', **_create_args(type='gmi', name='third', fields={'deployment': ''}))
    assert keyring.created[-1]['fields'] == {'deployment': ''}


def _held(keyring, row_id, provider, fields):
    """Give the fake keyring a row of the caller's holding those fields, as it was saved."""
    keyring.add(row_id, ORG, 'user', USER, provider=provider)
    keyring.rows[row_id] = dataclasses.replace(keyring.rows[row_id], origin='', fields=dict(fields))


async def _reaches(keyring, row_id, provider):
    """The origin the proxy's own lookup grants the row now."""
    ref = keyring.get(row_id)
    store = KeyringAccountStore(lambda control_id, node_id: (ref, (), ()) if node_id == 'n_1' else None)
    return (await store.lookup('=control/' + 'a' * 32, 'n_1', provider)).origin


@pytest.mark.asyncio
async def test_a_create_keeps_its_one_pass_of_paste_rules_on_a_suffix_ending_value(keyring):
    # R269 round 2: no change on create. A bare value ending with the suffix loses it once: these are its labels
    await _call(
        _conn(), 'create', **_create_args(type='gmi', fields={'deployment': 'a.gmi-serving.com.gmi-serving.com'})
    )
    assert keyring.created[-1]['fields'] == {'deployment': 'a.gmi-serving.com'}


@pytest.mark.asyncio
async def test_an_update_resending_a_stored_host_keeps_it_and_a_new_paste_is_still_reduced(keyring):
    # R269 round 2: gmi's stored labels may end with its suffix (pasted as
    # https://a.gmi-serving.com.gmi-serving.com/v1). The form sends back what it loaded:
    # that value is kept, never stripped again, so the connection is not retargeted
    _held(keyring, 'own-gmi', 'gmi', {'deployment': 'a.gmi-serving.com'})
    conn = _conn()
    body = await _call(conn, 'update', credentialId='own-gmi', fields={'deployment': 'a.gmi-serving.com'})
    assert keyring.rows['own-gmi'].fields == {'deployment': 'a.gmi-serving.com'} == body['fields']
    assert await _reaches(keyring, 'own-gmi', 'gmi') == 'https://a.gmi-serving.com.gmi-serving.com'

    # ... also when the update changes something else beside it (its name, its key)
    await _call(
        conn,
        'update',
        credentialId='own-gmi',
        name='renamed-gmi',
        fields={'deployment': 'a.gmi-serving.com'},
        secretFields={'apikey': ROTATED},
        destination={'deployment': 'a.gmi-serving.com'},
    )
    assert keyring.rows['own-gmi'].fields == {'deployment': 'a.gmi-serving.com'}
    assert keyring.rows['own-gmi'].name == 'renamed-gmi'
    assert await _reaches(keyring, 'own-gmi', 'gmi') == 'https://a.gmi-serving.com.gmi-serving.com'

    # A value the update changes goes through the paste rules as on a create (a new host: the key comes again)
    await _call(
        conn,
        'update',
        credentialId='own-gmi',
        fields={'deployment': 'https://x.gmi-serving.com/v1'},
        secretFields={'apikey': ROTATED},
        destination={'deployment': 'x'},
    )
    assert keyring.rows['own-gmi'].fields == {'deployment': 'x'}
    assert await _reaches(keyring, 'own-gmi', 'gmi') == 'https://x.gmi-serving.com'
    # and one it changes to something no host is, is refused, keeping what was there
    with pytest.raises(TaskError) as refused:
        await _call(conn, 'update', credentialId='own-gmi', fields={'deployment': 'https://outside.example/v1'})
    assert refused.value.field == 'fields.deployment' and keyring.rows['own-gmi'].fields == {'deployment': 'x'}


@pytest.mark.asyncio
async def test_an_update_resending_the_listed_host_of_a_row_saved_before_templates_keeps_its_origin(keyring):
    # R269 round 3: a gmi row saved with only an origin lists its labels from that origin; the
    # form sends them back, and the update compares them with what list showed, so the row
    # still reaches the origin it was saved with
    keyring.add('legacy-gmi', ORG, 'user', USER, provider='gmi')
    keyring.rows['legacy-gmi'] = dataclasses.replace(
        keyring.rows['legacy-gmi'], origin='https://a.gmi-serving.com.gmi-serving.com', fields={}
    )
    conn = _conn()
    [listed] = [row for row in (await _call(conn, 'list', type='gmi'))['credentials'] if row['id'] == 'legacy-gmi']
    assert listed['fields'] == {'deployment': 'a.gmi-serving.com'}

    await _call(conn, 'update', credentialId='legacy-gmi', fields=listed['fields'])
    assert keyring.rows['legacy-gmi'].fields == {'deployment': 'a.gmi-serving.com'}
    assert await _reaches(keyring, 'legacy-gmi', 'gmi') == 'https://a.gmi-serving.com.gmi-serving.com'


@pytest.mark.asyncio
async def test_an_update_resending_a_stored_pipedrive_company_keeps_it_and_a_new_paste_is_still_reduced(keyring):
    _held(keyring, 'own-pipedrive', 'pipedrive', {'company': 'acme'})
    conn = _conn()
    await _call(conn, 'update', credentialId='own-pipedrive', fields={'company': 'acme'})
    assert keyring.rows['own-pipedrive'].fields == {'company': 'acme'}
    assert await _reaches(keyring, 'own-pipedrive', 'pipedrive') == 'https://acme.pipedrive.com'
    await _call(
        conn,
        'update',
        credentialId='own-pipedrive',
        fields={'company': 'https://Beta.pipedrive.com/api/'},
        secretFields={'apikey': ROTATED},
        destination={'company': 'beta'},
    )
    assert keyring.rows['own-pipedrive'].fields == {'company': 'beta'}
    assert await _reaches(keyring, 'own-pipedrive', 'pipedrive') == 'https://beta.pipedrive.com'


@pytest.mark.asyncio
async def test_an_update_resending_a_stored_region_keeps_it(keyring):
    _held(keyring, 'own-qianfan', 'qianfan', {'region': 'global'})
    await _call(_conn(), 'update', credentialId='own-qianfan', fields={'region': 'global'})
    assert keyring.rows['own-qianfan'].fields == {'region': 'global'}
    assert await _reaches(keyring, 'own-qianfan', 'qianfan') == 'https://api.baiduqianfan.ai/v1'


@pytest.mark.asyncio
async def test_a_region_the_type_does_not_offer_is_refused_at_create_and_at_update(keyring):
    with pytest.raises(TaskError) as refused:
        await _call(_conn(), 'create', **_create_args(type='qianfan', fields={'region': 'mars'}))
    assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, 'fields.region')
    assert 'mars' not in str(refused.value) and 'china, global' in str(refused.value)
    assert keyring.created == []

    # One it offers, or none (its first), is kept
    await _call(_conn(), 'create', **_create_args(type='qianfan', fields={'region': 'global'}))
    await _call(_conn(), 'create', **_create_args(type='qianfan', name='second', fields={}))
    assert [created['fields'] for created in keyring.created] == [{'region': 'global'}, {}]

    keyring.add('own-qianfan', ORG, 'user', USER, provider='qianfan')
    with pytest.raises(TaskError) as refused:
        await _call(_conn(), 'update', credentialId='own-qianfan', fields={'region': 'mars'})
    assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, 'fields.region')
    await _call(_conn(), 'update', credentialId='own-qianfan', fields={'region': 'china'})
    assert keyring.rows['own-qianfan'].fields == {'region': 'china'}


@pytest.mark.asyncio
async def test_s3_keeps_its_own_region_field_whatever_it_holds(keyring):
    # "region" is the engine's only on a type with regions: S3's is its own, the region requests are signed for
    fields = {'endpoint': 'https://s3.eu-west-1.amazonaws.com', 'region': 'eu-west-1', 'accessKeyId': 'AKIA0'}
    await _call(_conn(), 'create', **_create_args(type='s3', fields=fields, secretFields={'secretAccessKey': APIKEY}))
    assert keyring.created[-1]['fields'] == fields


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'endpoint, said',
    [
        # A bucket's own virtual host on AWS: its name in the path would be a key prefix in that bucket
        ('https://my-bucket.s3.us-east-1.amazonaws.com', "a bucket's own host"),
        # A path on AWS's own domains could name a bucket the rules never judged
        ('https://s3.us-east-1.amazonaws.com/tenant', 'holds a path'),
        # Another store's path prefix is plain segments: no escape, no dot segment
        ('http://minio.lan:9000/te%2Fnant', 'not plain segments'),
        ('http://minio.lan:9000/tenant/..', 'not plain segments'),
    ],
)
async def test_an_s3_endpoint_its_requests_could_not_be_judged_under_is_refused_when_saved(keyring, endpoint, said):
    # R344 O5: the proxy's own origin check, run as the connection is saved, never left to the first run's 400
    fields = {'endpoint': endpoint, 'region': 'us-east-1', 'accessKeyId': 'AKIA0'}
    with pytest.raises(TaskError) as refused:
        await _call(
            _conn(), 'create', **_create_args(type='s3', fields=fields, secretFields={'secretAccessKey': APIKEY})
        )
    assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, 'fields.endpoint')
    assert said in str(refused.value)
    assert keyring.created == []
    _no_secret(str(refused.value))

    # The same refused on an update
    keyring.add('own-s3', ORG, 'user', USER, provider='s3')
    with pytest.raises(TaskError) as refused:
        await _call(_conn(), 'update', credentialId='own-s3', fields=fields)
    assert refused.value.field == 'fields.endpoint'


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
        destination={'endpoint': fields['endpoint']},
    )
    assert keyring.rows['own-s3'].fields['endpoint'] == 'http://minio.lan:9000/tenant/s3'


@pytest.mark.asyncio
async def test_an_azure_blob_endpoint_is_its_service_root_or_an_emulators_account_path(keyring):
    secret = {'accountKey': 'a2V5'}
    for name, endpoint in (
        ('cloud', 'https://acct.blob.core.windows.net'),
        ('azurite', 'http://127.0.0.1:10000/acct'),
    ):
        fields = {'endpoint': endpoint, 'account': 'acct'}
        await _call(_conn(), 'create', **_create_args(type='azure_blob', name=name, fields=fields, secretFields=secret))
    assert [created['fields']['endpoint'] for created in keyring.created] == [
        'https://acct.blob.core.windows.net',
        'http://127.0.0.1:10000/acct',
    ]

    # Another account's path on an emulator, or a container in front of every request's
    for endpoint in ('http://127.0.0.1:10000/other', 'https://acct.blob.core.windows.net/photos'):
        with pytest.raises(TaskError) as refused:
            await _call(
                _conn(),
                'create',
                **_create_args(
                    type='azure_blob', name='bad', fields={'endpoint': endpoint, 'account': 'acct'}, secretFields=secret
                ),
            )
        assert refused.value.field == 'fields.endpoint', endpoint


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
    read_only.need('qdrant_1')
    chosen = await _choose(_conn(), user='own')
    agents = await _call(_conn(), 'agents')

    assert chosen['choices'] == {'user': 'own', 'teams': {}}
    assert agents['agents'][0]['nodes'][0]['choices'] == {'user': 'own', 'teams': {}}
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
async def test_create_writes_nothing_when_the_session_changes_while_the_flow_checks_the_key(keyring, monkeypatch):
    # The flow's key check runs on a worker thread after the role check: a
    # session that changes while it runs adds nothing (CodeRabbit on #3675)
    conn = _conn()
    checked = []

    async def check_then_sign_in_again(kind, secrets):
        checked.append(kind)
        conn._account_info = _info(user='user-2')

    monkeypatch.setattr(cmd_credentials, '_check_flow_secret', check_then_sign_in_again)
    with pytest.raises(PermissionError) as refused:
        await _call(conn, 'create', **_create_args())
    assert str(refused.value) == SESSION_CHANGED
    assert checked == ['qdrant'] and keyring.created == []


@pytest.mark.asyncio
async def test_create_writes_once_the_flow_has_checked_the_key_for_an_unchanged_session(keyring, monkeypatch):
    checked = []

    async def check(kind, secrets):
        checked.append(kind)

    monkeypatch.setattr(cmd_credentials, '_check_flow_secret', check)
    await _call(_conn(), 'create', **_create_args())
    assert checked == ['qdrant'] and len(keyring.created) == 1


@pytest.mark.asyncio
async def test_update_parses_no_key_when_the_session_changes_while_the_row_is_looked_up(keyring, monkeypatch):
    # The row lookup authorizes against the session taken before it: one that
    # changes meanwhile has no key parsed and changes nothing (CodeRabbit on #3675)
    conn = _conn()
    checked = []
    changeable = conn._credentials_changeable

    async def look_up_then_sign_in_again(*args, **kwargs):
        row = await changeable(*args, **kwargs)
        conn._account_info = _info(user='user-2')
        return row

    async def check(kind, secrets):
        checked.append(kind)

    monkeypatch.setattr(conn, '_credentials_changeable', look_up_then_sign_in_again)
    monkeypatch.setattr(cmd_credentials, '_check_flow_secret', check)
    with pytest.raises(PermissionError) as refused:
        await _call(
            conn,
            'update',
            credentialId='own',
            secretFields={'apikey': 'rotated-key-value'},
            destination={'url': 'https://own.example.com'},
        )
    assert str(refused.value) == NOT_YOURS_TO_CHANGE
    assert checked == [] and keyring.updated == []

    # an unchanged session: the key is checked, then the row changed
    await _call(
        _conn(),
        'update',
        credentialId='own',
        secretFields={'apikey': 'rotated-key-value'},
        destination={'url': 'https://own.example.com'},
    )
    assert checked == ['qdrant'] and len(keyring.updated) == 1


# =============================================================================
# TEST
# =============================================================================


@pytest.mark.asyncio
async def test_testing_a_usable_credential_says_it_is_not_available_yet(keyring, monkeypatch):
    # A type that declares no test (qdrant has one since R261, so this one is given none)
    served = credential_types()
    qdrant = dataclasses.replace(served.get('qdrant'), test=None, test_list=None)
    untested = SimpleNamespace(get=lambda name: qdrant if name == 'qdrant' else served.get(name))
    monkeypatch.setattr(cmd_credentials, 'credential_types', lambda: untested)
    body = await _call(_conn(), 'test', credentialId='home-team')

    # No catalog test yet: `available` is False, so `ok` is no verdict on the credential
    assert body == {'ok': False, 'available': False, 'message': 'Testing is not available for qdrant yet'}


@pytest.mark.asyncio
async def test_testing_on_a_server_with_no_egress_proxy_says_it_cannot_be_tested_here(keyring):
    # qdrant declares a test; this server runs no proxy, so no verdict on the credential either
    body = await _call(_conn(), 'test', credentialId='home-team')

    assert body == {
        'ok': False,
        'available': False,
        'message': 'This server runs no egress proxy, so a connection cannot be tested here',
    }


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


class _Tester:
    """A server stand-in whose egress proxy runs a Test: each call recorded, its audit line said once."""

    def __init__(self) -> None:
        self.calls: List[Tuple[str, str, List[str], bool]] = []
        self.release: Optional[Any] = None
        # None: each Test's guard is released as it ends; a list: held there, as a lingering worker holds it
        self.held: Optional[List[Any]] = None

    @property
    def _egress(self) -> '_Tester':
        return self

    async def test_connection(self, provider, row_id, targets=(), *, listing=False, audit=None, release=None, needs=()):
        self.calls.append((provider, row_id, list(targets), listing))
        self.needs = list(needs)
        audit('connection test: HEAD /alpha 200')
        try:
            if self.release is not None:
                await self.release.wait()
            return {'ok': True, 'available': True, 'message': 'passed', 'results': []}
        finally:
            # As the service does: the guard goes when the Test no longer holds the connection
            if self.held is None:
                release()
            else:
                self.held.append(release)


@pytest.fixture
def testable(monkeypatch):
    """The qdrant type declares a test and a listing test, as a type that has them is served."""
    probe = SimpleNamespace(method='HEAD')

    async def no_services():
        return {'services': {}}

    monkeypatch.setattr(cmd_credentials.services_catalog, 'get_definitions', no_services)
    monkeypatch.setattr(
        cmd_credentials,
        'credential_types',
        lambda: SimpleNamespace(get=lambda name: SimpleNamespace(test=probe, test_list=probe) if name else None),
    )


def _tester_conn(server: _Tester) -> Tuple[CredentialsCommands, List[str]]:
    """A connection whose server is ``server``, and the debug lines it says."""
    conn, said = _egress_conn(server), []
    conn.debug_message = said.append
    return conn, said


@pytest.mark.asyncio
async def test_a_test_runs_for_the_targets_named_else_the_connections_own_and_its_lines_are_egress_lines(
    keyring, testable
):
    keyring.rows['own'] = dataclasses.replace(keyring.rows['own'], scopes=('alpha', 'beta'))
    server = _Tester()
    conn, said = _tester_conn(server)

    named = await _call(conn, 'test', credentialId='own', scopes=['gamma'])
    own = await _call(conn, 'test', credentialId='own')

    assert named == own == {'ok': True, 'available': True, 'message': 'passed', 'results': []}
    assert server.calls == [('qdrant', 'own', ['gamma'], False), ('qdrant', 'own', ['alpha', 'beta'], False)]
    assert said == ['[egress] connection test: HEAD /alpha 200'] * 2


@pytest.mark.asyncio
async def test_the_connections_own_scopes_are_tested_less_the_names_its_nodes_declare(keyring, testable, monkeypatch):
    # Status's review, item 4: "read" and "points_read" are scope names, no target a request may name
    async def definitions():
        return {'services': {'qdrant_node': {}, 'other_node': {}}}

    asked = []

    def names(type_name, providers):
        asked.append((type_name, sorted(providers)))
        return frozenset({'read', 'points_read'})

    monkeypatch.setattr(cmd_credentials.services_catalog, 'get_definitions', definitions)
    monkeypatch.setattr(cmd_credentials, 'declared_names', names)
    keyring.rows['own'] = dataclasses.replace(keyring.rows['own'], scopes=('read', 'points_read', 'docs'))
    server = _Tester()
    conn, _ = _tester_conn(server)

    await _call(conn, 'test', credentialId='own')
    # Targets named by the caller are a node's own, tested as given
    await _call(conn, 'test', credentialId='own', scopes=['read'])

    assert server.calls == [('qdrant', 'own', ['docs'], False), ('qdrant', 'own', ['read'], False)]
    assert asked == [('qdrant', ['other_node', 'qdrant_node'])]


def test_declared_names_are_every_fixed_and_mapped_name_of_the_types_nodes(monkeypatch):
    decls = {
        'reader': task_credentials.CredentialDecl('qdrant', ('read', task_credentials.ScopeField('collection'))),
        'mapped': task_credentials.CredentialDecl(
            'qdrant', (task_credentials.ScopeMap('access', (('ro', ('points_read',)), ('rw', ('points_write',)))),)
        ),
        'other': task_credentials.CredentialDecl('s3', ('admin',)),
        'none': None,
    }

    def decl(provider):
        if provider == 'broken':
            raise ValueError('a loader rule')
        return decls[provider]

    monkeypatch.setattr(task_credentials, 'service_credential', decl)
    names = task_credentials.declared_names('qdrant', [*decls, 'broken'])
    assert names == {'read', 'points_read', 'points_write'}


@pytest.mark.asyncio
async def test_the_guard_is_held_until_the_service_releases_it_after_a_lingering_worker(keyring, testable):
    # R357: a gRPC Test's worker thread can outlive the answer; a second Test waits for it to end
    server = _Tester()
    server.held = []
    conn, _ = _tester_conn(server)

    first = await _call(conn, 'test', credentialId='own')
    busy = await _call(conn, 'test', credentialId='own')
    (release,) = server.held
    release()
    again = await _call(conn, 'test', credentialId='own')
    # The guard is module state: the last Test's goes too, so no later test finds it held
    server.held[-1]()

    assert first['ok'] and again['ok']
    assert busy == {'ok': False, 'available': False, 'message': 'A test of this connection is already running'}
    assert len(server.calls) == 2


@pytest.mark.asyncio
async def test_a_test_sends_nothing_when_the_session_changes_while_its_targets_are_looked_up(
    keyring, testable, monkeypatch
):
    # CodeRabbit on #3705: the catalog lookup awaits; a session signed in again meanwhile is not the caller's
    server = _Tester()
    conn, _ = _tester_conn(server)

    async def definitions_then_sign_in_again():
        conn._account_info = _info(user='user-2')
        return {'services': {}}

    monkeypatch.setattr(cmd_credentials.services_catalog, 'get_definitions', definitions_then_sign_in_again)
    with pytest.raises(PermissionError) as refused:
        await _call(conn, 'test', credentialId='own')
    assert str(refused.value) == cmd_credentials.TEST_SESSION_CHANGED
    assert server.calls == []


@pytest.mark.asyncio
async def test_a_pattern_among_the_targets_runs_the_listing_test_with_none(keyring, testable):
    server = _Tester()
    conn, _ = _tester_conn(server)

    await _call(conn, 'test', credentialId='own', scopes=['alpha', 'docs-*'])

    assert server.calls == [('qdrant', 'own', [], True)]


@pytest.mark.asyncio
@pytest.mark.parametrize('scopes', ['alpha', [''], [3], {'a': 1}])
async def test_scopes_that_are_not_a_list_of_names_are_refused(keyring, testable, scopes):
    with pytest.raises(TaskError, match='scopes is a list of the target names to test'):
        await _call(_tester_conn(_Tester())[0], 'test', credentialId='own', scopes=scopes)


@pytest.mark.asyncio
async def test_a_second_test_of_a_connection_while_one_runs_is_told_so(keyring, testable):
    server = _Tester()
    server.release = asyncio.Event()
    conn, _ = _tester_conn(server)

    first = asyncio.ensure_future(_call(conn, 'test', credentialId='own'))
    while not server.calls:
        await asyncio.sleep(0)
    second = await _call(conn, 'test', credentialId='own')
    other = asyncio.ensure_future(_call(conn, 'test', credentialId='home-team'))
    while len(server.calls) < 2:
        await asyncio.sleep(0)
    server.release.set()

    assert second == {'ok': False, 'available': False, 'message': 'A test of this connection is already running'}
    assert (await first)['ok'] and (await other)['ok']
    # Done, the connection is testable again
    server.release = None
    assert (await _call(conn, 'test', credentialId='own'))['ok']


@pytest.mark.asyncio
async def test_a_server_with_no_egress_proxy_has_no_test(keyring, testable):
    body = await _call(_egress_conn(SimpleNamespace(_egress=None)), 'test', credentialId='own')

    assert body == {
        'ok': False,
        'available': False,
        'message': 'This server runs no egress proxy, so a connection cannot be tested here',
    }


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
        'usedBy': 0,
    }
    assert body['credentials'][2]['status'] == 'disabled'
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
async def test_list_counts_the_choices_that_name_each_credential_whoever_made_them(keyring):
    for kind, owner, node, row in (
        ('user', USER, 'qdrant_1', 'own'),
        ('user', USER, 'qdrant_2', 'own'),
        ('org', ORG, 'qdrant_1', 'org-wide'),
        # Another person's choice of a row of another org counts nothing here
        ('user', USER, 'qdrant_1', 'own-other-org'),
    ):
        keyring.choices[('org-2' if row == 'own-other-org' else ORG, kind, owner, AGENT, node)] = row

    body = await _call(_conn(), 'list', type='qdrant', status='active')

    assert {row['id']: row['usedBy'] for row in body['credentials']} == {'own': 2, 'home-team': 0, 'org-wide': 1}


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
async def test_a_row_saved_with_another_address_than_its_types_is_listed_with_why_and_stays_the_owners(keyring):
    # R198: a row saved before the types with its own address, where its type's origin is now fixed
    saved = {'provider': 'openai', 'fields': {}}
    keyring.rows['legacy'] = dataclasses.replace(
        keyring.rows['own'], id='legacy', name='legacy', origin='https://elsewhere.example', **saved
    )
    keyring.rows['served'] = dataclasses.replace(
        keyring.rows['own'], id='served', name='served', origin='https://api.openai.com', **saved
    )
    conn = _conn()

    listed = {row['id']: row for row in (await _call(conn, 'list'))['credentials']}

    problem = 'This connection was saved with its own address, which OpenAI connections no longer take: create it again'
    assert listed['legacy']['problem'] == problem and 'elsewhere' not in problem
    # Listed, and the person's to change or delete as any
    assert listed['legacy']['canEdit'] is True and listed['legacy']['status'] == 'active'
    # Saved with the type's own address, or none: no problem
    assert 'problem' not in listed['served'] and 'problem' not in listed['own']
    assert (await _call(conn, 'update', credentialId='legacy', status='disabled'))['problem'] == problem
    await _call(conn, 'delete', credentialId='legacy')
    assert keyring.deleted == [('legacy', ORG)]


@pytest.mark.asyncio
@pytest.mark.parametrize('held', [None, ''], ids=['missing', 'empty'])
async def test_a_row_saved_with_its_own_origin_before_the_types_lists_it_in_the_field_its_type_reads(keyring, held):
    # R198: qdrant's origin is its url field; a row saved with an origin column and no url shows it there
    fields = {} if held is None else {'url': held}
    keyring.rows['own'] = dataclasses.replace(keyring.rows['own'], origin='https://legacy.example:6333', fields=fields)

    [row] = [row for row in (await _call(_conn(), 'list', type='qdrant'))['credentials'] if row['id'] == 'own']

    assert row['fields']['url'] == 'https://legacy.example:6333' and 'problem' not in row
    # Read so, never written: the row is as it was saved
    assert keyring.rows['own'].fields == fields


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
    conn = _conn()
    await _choose(conn, user='own')

    await _call(conn, 'update', credentialId='own', status='disabled')
    with pytest.raises(PermissionError, match=NOT_YOURS):
        await _choose(conn, node_id='qdrant_2', user='own')
    with pytest.raises(PermissionError, match=NOT_YOURS):
        await _call(conn, 'test', credentialId='own')

    await _call(conn, 'update', credentialId='own', status='active')
    await _choose(conn, node_id='qdrant_2', user='own')

    # The first choice is kept through it (its run is refused while the credential is disabled)
    assert keyring.chosen() == {('user', USER, 'qdrant_1'): 'own', ('user', USER, 'qdrant_2'): 'own'}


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
    with pytest.raises(TaskError, match='name, fields, secretFields, status$') as refused:
        await _call(_conn(), 'update', credentialId='own', **over)

    assert refused.value.code == TaskError.INVALID_ARGUMENT
    assert keyring.updated == []


#: One call of each subcommand that writes, and the keyring call it makes.
_WRITES = [
    (
        'choose',
        {'agentKey': AGENT, 'nodeId': 'qdrant_1', 'changes': [{'level': {'kind': 'user'}, 'connectionId': 'own'}]},
        'set_choice',
    ),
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
        error = ValueError('pipeline_key must be 1-255 characters, not dev:' + 'x' * 300)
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

        # The file keyring keeps keys of 512 and node ids of 256; the command holds it to 255 and 128, as every keyring
        await _choose(conn, node_id='n' * 128, agent='a' * 255, user=row_id)
        for node_id, agent, field in (('n' * 129, AGENT, 'nodeId'), ('qdrant_1', 'a' * 256, 'agentKey')):
            with pytest.raises(TaskError) as refused:
                await _choose(conn, node_id=node_id, agent=agent, user=row_id)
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
    from ....egress.types_fixture import fixture_schemas

    schemas = {name: {**schema, 'type': name} for name, schema in fixture_schemas().items()}
    table = CredentialTypes.from_mapping(schemas, strict=True)
    monkeypatch.setattr('ai.egress.credential_types.load_credential_types', lambda: schemas)
    monkeypatch.setattr(cmd_credentials, 'credential_types', lambda: table)


#: An S3 connection's fields as saved: no CA, the check left at its default.
_S3 = {'endpoint': 'https://minio.example.com', 'region': 'us-east-1', 'accessKeyId': 'AKIA0'}

#: A PostgreSQL connection's fields as saved: no sslmode (prefer), no root certificate.
_PG = {'host': 'db.example.com', 'port': 5432, 'user': 'app'}

#: Each class of field that decides where the key goes, or how safely: the type, what the row holds,
#: what the update would hold (None: a CA certificate that loads), the field the refusal names, and
#: the secret field that carries the key.
_MOVES = [
    ('qdrant', {'url': 'https://q.example.com'}, {'url': 'https://attacker.example'}, 'url', 'apikey'),
    ('reducto', {}, {'customEndpoint': 'https://attacker.example'}, 'customEndpoint', 'apikey'),
    ('qianfan', {'region': 'china'}, {'region': 'global'}, 'region', 'apikey'),
    ('pipedrive', {'company': 'acme'}, {'company': 'evil'}, 'company', 'apikey'),
    ('s3', _S3, {**_S3, 'endpoint': 'https://attacker.example'}, 'endpoint', 'secretAccessKey'),
    ('s3', _S3, {**_S3, 'caCertificate': None}, 'caCertificate', 'secretAccessKey'),
    ('s3', _S3, {**_S3, 'verifyCertificate': False}, 'verifyCertificate', 'secretAccessKey'),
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
    'verifyCertificate off',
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
        ('pipedrive', {'company': 'acme'}, {'company': 'https://acme.pipedrive.com/'}),
        ('s3', _S3, _S3),
        # A default the row never stored, as the form sends every field at its effective value
        ('s3', _S3, {**_S3, 'verifyCertificate': True}),
        ('qianfan', {}, {'region': 'china'}),
        ('postgres', _PG, {**_PG, 'sslmode': 'prefer'}),
    ],
    ids=[
        'url',
        'customEndpoint',
        'pasted to the same label',
        's3',
        'verify default',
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
async def test_a_login_port_sent_as_text_is_the_port_the_login_lane_reads(keyring, monkeypatch):
    # CodeRabbit #3745: the login lane reads 5432 and "5432" as one port, so the held port resent as text moves
    # nothing, and a key states it either way against a row holding either
    _all_fixture_types(monkeypatch)
    _held(keyring, 'own-pg', 'postgres', _PG)
    conn = _conn()

    await _call(conn, 'update', credentialId='own-pg', fields={**_PG, 'port': '5432'})
    assert keyring.rows['own-pg'].fields['port'] == '5432' and 'own-pg' not in keyring.secrets
    await _call(
        conn,
        'update',
        credentialId='own-pg',
        secretFields={'password': ROTATED},
        destination={'host': 'db.example.com', 'port': 5432},
    )
    assert secret_fields(keyring.secrets['own-pg']) == {'password': ROTATED}

    # The pair: another port as text, or text that is no port, still moves the key
    for port in ('6543', '5432.5', 'port'):
        with pytest.raises(TaskError) as refused:
            await _call(conn, 'update', credentialId='own-pg', fields={**_PG, 'port': port})
        assert (refused.value.field, refused.value.wire_fields()['requires']) == ('fields.port', 'secretFields')
    assert keyring.rows['own-pg'].fields['port'] == '5432'


@pytest.mark.asyncio
async def test_a_change_to_a_field_that_decides_nothing_needs_no_key(keyring, monkeypatch):
    # A name, what a connection allows, the region S3 signs for and a login's users decide nothing about where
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
    await _call(conn, 'update', credentialId='own-s3', fields={**_S3, 'region': 'eu-west-1', 'accessKeyId': 'AKIA1'})
    await _call(conn, 'update', credentialId='own-pg', fields={**_PG, 'user': 'other', 'readUser': 'reader'})

    assert [written['row_id'] for written in keyring.updated] == ['own-q', 'own-s3', 'own-pg']
    assert all('secret' not in written for written in keyring.updated)
    assert keyring.rows['own-s3'].fields['region'] == 'eu-west-1'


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
            fields={**_S3, 'endpoint': 'https://attacker.example', 'verifyCertificate': False},
        )

    assert refused.value.field == 'fields.endpoint'
    # Every moved field rides the wire, so a form marks them all in one save (T1 marker, review finding 8)
    assert refused.value.wire_fields()['fields'] == ['fields.endpoint', 'fields.verifyCertificate']
    assert str(refused.value).startswith('Changing endpoint and verifyCertificate needs the key entered again')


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
async def test_a_move_with_empty_secret_fields_is_refused_as_without_the_key(keyring):
    # Plant and wait: {} would clear the owner's key and leave the endpoint at the member's server,
    # for the owner's next key to go there. {} is no key
    with pytest.raises(TaskError) as refused:
        await _call(
            _conn(),
            'update',
            credentialId='own',
            fields={'url': 'https://attacker.example'},
            secretFields={},
            destination={'url': 'https://attacker.example'},
        )

    assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, 'fields.url')
    assert refused.value.wire_fields()['requires'] == 'secretFields'
    assert keyring.updated == [] and 'own' not in keyring.secrets
    assert keyring.rows['own'].fields == {'url': 'https://own.example.com'}


@pytest.mark.asyncio
async def test_a_connection_holding_no_key_moves_with_empty_secret_fields(keyring):
    # Nothing to move: a keyless connection's {} is what it already holds
    keyring.secrets['own'] = '{}'

    await _call(
        _conn(),
        'update',
        credentialId='own',
        fields={'url': 'https://q2.example.com'},
        secretFields={},
        destination={'url': 'https://q2.example.com'},
    )

    assert keyring.rows['own'].fields == {'url': 'https://q2.example.com'} and keyring.secrets['own'] == '{}'


@pytest.mark.asyncio
async def test_a_disabled_connection_holding_no_key_moves_with_empty_secret_fields(keyring):
    # CodeRabbit #3745: the command opens no secret of a connection not active, so whether it holds a key is the
    # keyring's to say inside its write: one holding none moves with {}, and stays disabled
    keyring.secrets['own-disabled'] = '{}'
    moved_to = {'url': 'https://q2.example.com'}

    await _call(_conn(), 'update', credentialId='own-disabled', fields=moved_to, secretFields={}, destination=moved_to)

    held = keyring.rows['own-disabled']
    assert (held.fields, held.status, keyring.secrets['own-disabled']) == (moved_to, 'disabled', '{}')
    assert [call for call in keyring.calls if call[0] == 'secret'] == []

    # The pair: one holding a key is refused inside the write, as without the key; nothing changes
    keyring.secrets['own-disabled'] = json.dumps({'apikey': APIKEY})
    elsewhere = {'url': 'https://attacker.example'}
    with pytest.raises(TaskError) as refused:
        await _call(
            _conn(), 'update', credentialId='own-disabled', fields=elsewhere, secretFields={}, destination=elsewhere
        )
    assert (refused.value.field, refused.value.wire_fields()['requires']) == ('fields.url', 'secretFields')
    assert keyring.rows['own-disabled'].fields == moved_to
    assert secret_fields(keyring.secrets['own-disabled']) == {'apikey': APIKEY}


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
async def test_where_a_key_goes_is_each_sending_field_as_the_proxy_reads_it(keyring, monkeypatch):
    # Its declared default where the row stores none (S3 checks its certificate), and nothing for a field
    # with neither (no CA); never a field that decides nothing, nor a secret
    _all_fixture_types(monkeypatch)
    _held(keyring, 'own-s3', 's3', _S3)

    where = {'endpoint': 'https://minio.example.com', 'verifyCertificate': True}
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
        secretFields={},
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
    # A key, or a key cleared, rides with its stated destination; a rename with none
    assert all(guard is not None for guard in handed[:3]) and handed[3] is None
    assert handed[0].sending == ('url', 'caCertificate') and handed[0].stated is None
    assert handed[1].stated == (('url', 'https://own.example.com'), ('caCertificate', None))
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
    # CodeRabbit #3745: a new key replaces the old whole, so the guarded write never opens the old seal, and a
    # rotation still repairs a row whose sealed secret no longer opens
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
async def test_a_cleared_key_that_moves_nothing_never_opens_the_old_secret(file_keyring):
    # CodeRabbit #3745 (T11): clearing an optional key while resending the place it goes moves nothing, so whether
    # the row holds a key decides nothing: the old seal is never opened, and one that does not open is still cleared
    created = await _call(_conn(), 'create', **_create_args())
    _tamper(file_keyring, created['id'])

    await _call(
        _conn(),
        'update',
        credentialId=created['id'],
        fields={'url': 'https://q.example.com'},
        secretFields={},
        destination={'url': 'https://q.example.com'},
    )

    assert secret_fields(file_keyring.secret(created['id'])) == {}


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
    from ....egress.types_fixture import fixture_schemas

    schemas = {name: {**schema, 'type': name} for name, schema in fixture_schemas().items()}
    strict = json.loads(json.dumps(schemas['mysql']))
    for prop in strict['properties']:
        if prop['path'] == 'sslmode':
            prop['default'] = 'require'
    schemas['mysql_strict'] = {**strict, 'type': 'mysql_strict'}
    table = CredentialTypes.from_mapping(schemas, strict=True)
    monkeypatch.setattr('ai.egress.credential_types.load_credential_types', lambda: schemas)
    monkeypatch.setattr(cmd_credentials, 'credential_types', lambda: table)


@pytest.mark.asyncio
async def test_a_login_tls_mode_left_out_reads_as_the_login_lanes_prefer_whatever_the_type_declares(
    keyring, monkeypatch
):
    # CodeRabbit #3745 (T18): the login lane reads a missing sslmode as prefer (TlsPolicy.mode_for), never the
    # type's declared default, so leaving out a stored require lowers TLS: it needs the key
    _with_strict_mysql(monkeypatch)
    login = {'host': 'db.example.com', 'port': 3306, 'user': 'app'}
    _held(keyring, 'strict', 'mysql_strict', {**login, 'sslmode': 'require'})

    with pytest.raises(TaskError) as refused:
        await _call(_conn(), 'update', credentialId='strict', fields=login)

    assert (refused.value.field, refused.value.wire_fields()['requires']) == ('fields.sslmode', 'secretFields')
    assert keyring.updated == []

    # The pair: a row holding none and one stating prefer log in alike, so neither moves the key
    _held(keyring, 'loose', 'mysql_strict', login)
    await _call(_conn(), 'update', credentialId='loose', fields={**login, 'sslmode': 'prefer'})
    assert [written['row_id'] for written in keyring.updated] == ['loose']


@pytest.mark.asyncio
async def test_a_legacy_verify_switch_is_compared_as_the_relay_reads_it(keyring, monkeypatch):
    # CodeRabbit #3745 (T19): a row saved before the switch was checked can hold 0, which the relay reads as
    # verification ON (only false or "false" turns it off): setting false lowers it, so it needs the key
    _all_fixture_types(monkeypatch)
    _held(keyring, 'legacy-0', 's3', {**_S3, 'verifyCertificate': 0})

    with pytest.raises(TaskError) as refused:
        await _call(_conn(), 'update', credentialId='legacy-0', fields={**_S3, 'verifyCertificate': False})

    assert (refused.value.field, refused.value.wire_fields()['requires']) == (
        'fields.verifyCertificate',
        'secretFields',
    )
    assert keyring.updated == []

    # The pair: legacy text the relay reads as on, resent as true, moves nothing
    _held(keyring, 'legacy-text', 's3', {**_S3, 'verifyCertificate': 'true'})
    await _call(_conn(), 'update', credentialId='legacy-text', fields={**_S3, 'verifyCertificate': True})
    assert [written['row_id'] for written in keyring.updated] == ['legacy-text']


@pytest.mark.asyncio
async def test_a_stated_verify_switch_is_true_or_false(keyring, monkeypatch):
    # CodeRabbit #3745 (T9): a destination stating the switch as 0 names no setting the form shows: refused, as
    # a field's own switch is at save; left out, it is still read as its default
    _all_fixture_types(monkeypatch)
    _held(keyring, 'off', 's3', {**_S3, 'verifyCertificate': False})
    where = {'endpoint': 'https://minio.example.com'}

    with pytest.raises(TaskError) as refused:
        await _call(
            _conn(),
            'update',
            credentialId='off',
            secretFields={'secretAccessKey': ROTATED},
            destination={**where, 'verifyCertificate': 0},
        )

    assert refused.value.field == 'destination.verifyCertificate' and keyring.updated == []
    await _call(
        _conn(),
        'update',
        credentialId='off',
        secretFields={'secretAccessKey': ROTATED},
        destination={**where, 'verifyCertificate': False},
    )
    assert secret_fields(keyring.secrets['off']) == {'secretAccessKey': ROTATED}


@pytest.mark.asyncio
async def test_a_login_port_that_is_no_port_differs_from_every_port(keyring, monkeypatch):
    # CodeRabbit #3745 (T8): true is no port the login lane reads, so it is never port 1, though Python says so
    _all_fixture_types(monkeypatch)
    _held(keyring, 'port-1', 'postgres', {**_PG, 'port': 1})

    with pytest.raises(TaskError) as refused:
        await _call(_conn(), 'update', credentialId='port-1', fields={**_PG, 'port': True})

    assert (refused.value.field, refused.value.wire_fields()['requires']) == ('fields.port', 'secretFields')
    assert keyring.updated == []
    # The pair: the same port as text is the same port
    await _call(_conn(), 'update', credentialId='port-1', fields={**_PG, 'port': '1'})
    assert [written['row_id'] for written in keyring.updated] == ['port-1']


# ==== A key states where it goes (plant and wait, round 2) ===========================

#: Where the fixture's 'own' connection sends its key, as the owner's form shows it.
OWNERS_VIEW = {'url': 'https://own.example.com'}


@pytest.mark.asyncio
async def test_a_key_or_a_key_cleared_without_its_destination_is_refused_naming_destination(keyring):
    for secrets in ({'apikey': ROTATED}, {}):
        with pytest.raises(TaskError) as refused:
            await _call(_conn(), 'update', credentialId='own', secretFields=secrets)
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
    # As sendingTo reports it: S3's verify switch on by default, filled or not
    _all_fixture_types(monkeypatch)
    _held(keyring, 'own-s3', 's3', _S3)
    for where in (
        {'endpoint': 'https://minio.example.com', 'verifyCertificate': True},
        {'endpoint': 'https://minio.example.com'},
    ):
        await _call(
            _conn(), 'update', credentialId='own-s3', secretFields={'secretAccessKey': ROTATED}, destination=where
        )
    # the check turned off is another place, and a stated off where it is on is refused
    with pytest.raises(TaskError) as refused:
        await _call(
            _conn(),
            'update',
            credentialId='own-s3',
            secretFields={'secretAccessKey': ROTATED},
            destination={'endpoint': 'https://minio.example.com', 'verifyCertificate': False},
        )
    assert refused.value.field == 'destination.verifyCertificate'


@pytest.mark.asyncio
async def test_plant_and_wait_by_clearing_the_key_then_moving_it_never_receives_the_owners_next_key(keyring):
    # (a) A member clears the optional key (stating where it pointed), then moves the keyless connection
    member = _conn()
    await _call(member, 'update', credentialId='own', secretFields={}, destination=OWNERS_VIEW)
    await _call(member, 'update', credentialId='own', fields={'url': 'https://attacker.example'})
    assert keyring.rows['own'].fields == {'url': 'https://attacker.example'}

    # The owner's form loaded before: its next key, stated where the owner saw it, is refused
    with pytest.raises(TaskError) as refused:
        await _call(_conn(), 'update', credentialId='own', secretFields={'apikey': ROTATED}, destination=OWNERS_VIEW)
    assert refused.value.field == 'destination.url'
    assert keyring.secrets['own'] == '{}'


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


#: Qianfan's International region, the origin a row saved before regions may hold.
QIANFAN_GLOBAL = 'https://api.baiduqianfan.ai/v1'


def _legacy_qianfan(keyring, fields: Dict[str, Any]) -> None:
    """Give the fake keyring the caller's Qianfan row saved with the International origin, holding those fields."""
    keyring.add('legacy-qianfan', ORG, 'user', USER, provider='qianfan')
    keyring.rows['legacy-qianfan'] = dataclasses.replace(
        keyring.rows['legacy-qianfan'], origin=QIANFAN_GLOBAL, fields=dict(fields)
    )


@pytest.mark.asyncio
async def test_a_key_carried_with_fields_leaving_the_region_blank_states_the_region_the_saved_origin_keeps(keyring):
    # CodeRabbit #3745: an update writing fields keeps the row's saved origin, so a region left blank still reads
    # International there. China (the first region, the field's default) stated, or nothing stated, is refused
    _legacy_qianfan(keyring, {})
    for stated in ({'region': 'china'}, {}):
        with pytest.raises(TaskError) as refused:
            await _call(
                _conn(),
                'update',
                credentialId='legacy-qianfan',
                fields={},
                secretFields={'apikey': ROTATED},
                destination=stated,
            )
        assert (refused.value.field, refused.value.wire_fields()['requires']) == ('destination.region', 'destination')
    assert 'legacy-qianfan' not in keyring.secrets

    # The pair: the region the key will really go to, stated, passes, and the answer says the same place
    body = await _call(
        _conn(),
        'update',
        credentialId='legacy-qianfan',
        fields={},
        secretFields={'apikey': ROTATED},
        destination={'region': 'global'},
    )
    assert body['sendingTo'] == {'region': 'global'}
    assert await _reaches(keyring, 'legacy-qianfan', 'qianfan') == QIANFAN_GLOBAL


@pytest.mark.asyncio
async def test_a_fields_update_blanking_a_region_reads_the_saved_origin_for_where_the_key_goes(keyring):
    # The no-key rule reads the row the keyring will hold too: an explicit china, blanked, falls back to the saved
    # International origin, so the key would move without being entered again: refused
    _legacy_qianfan(keyring, {'region': 'china'})
    with pytest.raises(TaskError) as refused:
        await _call(_conn(), 'update', credentialId='legacy-qianfan', fields={})
    assert (refused.value.field, refused.value.wire_fields()['requires']) == ('fields.region', 'secretFields')
    assert keyring.updated == [] and keyring.rows['legacy-qianfan'].fields == {'region': 'china'}

    # The pair: a row already reading the saved origin's region keeps it, blank or stated: nothing moves
    keyring.rows['legacy-qianfan'] = dataclasses.replace(keyring.rows['legacy-qianfan'], fields={})
    await _call(_conn(), 'update', credentialId='legacy-qianfan', fields={})
    await _call(_conn(), 'update', credentialId='legacy-qianfan', fields={'region': 'global'})
    assert [written['row_id'] for written in keyring.updated] == ['legacy-qianfan', 'legacy-qianfan']
    assert await _reaches(keyring, 'legacy-qianfan', 'qianfan') == QIANFAN_GLOBAL


@pytest.mark.asyncio
async def test_a_stale_gmi_label_ending_with_the_suffix_is_never_read_as_the_label_the_row_holds_now(keyring):
    # CodeRabbit #3745: the owner's form showed a.gmi-serving.com (host a.gmi-serving.com.gmi-serving.com); a
    # member moved the connection to a (host a.gmi-serving.com). A destination's labels read the same whatever the
    # row holds, never stripped of the suffix again, so the owner's key stated as the owner saw it is refused
    _held(keyring, 'own-gmi', 'gmi', {'deployment': 'a'})
    with pytest.raises(TaskError) as refused:
        await _call(
            _conn(),
            'update',
            credentialId='own-gmi',
            secretFields={'apikey': ROTATED},
            destination={'deployment': 'a.gmi-serving.com'},
        )
    assert refused.value.field == 'destination.deployment' and 'own-gmi' not in keyring.secrets

    # The pair: where it points now, stated as its labels (any case) or as the URL it is, passes
    for where in ({'deployment': 'a'}, {'deployment': 'A.'}, {'deployment': 'https://a.gmi-serving.com/v1'}):
        body = await _call(
            _conn(), 'update', credentialId='own-gmi', secretFields={'apikey': ROTATED}, destination=where
        )
        assert body['sendingTo']['deployment'] == 'a'
    assert await _reaches(keyring, 'own-gmi', 'gmi') == 'https://a.gmi-serving.com'


@pytest.mark.asyncio
async def test_a_company_domain_pasted_as_the_destination_is_read_as_the_label_it_names(keyring):
    # CodeRabbit #3745: the form sends what was pasted as fields and destination alike. beta.pipedrive.com is no
    # label Pipedrive's company holds (one label), so it names one place only: beta, as the fields keep it
    _held(keyring, 'own-pipedrive', 'pipedrive', {'company': 'acme'})
    body = await _call(
        _conn(),
        'update',
        credentialId='own-pipedrive',
        fields={'company': 'beta.pipedrive.com'},
        secretFields={'apikey': ROTATED},
        destination={'company': 'Beta.Pipedrive.com.'},
    )
    assert keyring.rows['own-pipedrive'].fields == {'company': 'beta'} and body['sendingTo'] == {'company': 'beta'}

    # The pair: the paste of another company, or a domain off the suffix, is still another place
    for stated in ('acme.pipedrive.com', 'beta.example.com'):
        with pytest.raises(TaskError) as refused:
            await _call(
                _conn(),
                'update',
                credentialId='own-pipedrive',
                secretFields={'apikey': 'another-key'},
                destination={'company': stated},
            )
        assert refused.value.field == 'destination.company'
    assert secret_fields(keyring.secrets['own-pipedrive']) == {'apikey': ROTATED}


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
    conn = _conn()
    await _choose(conn, user='own')

    body = await _call(conn, 'delete', credentialId='own', orgId='org-2')

    assert body == {'id': 'own'}
    assert keyring.deleted == [('own', ORG)]
    assert 'own' not in keyring.rows
    assert 'own' not in _ids(await _call(conn, 'list'))
    assert (await _call(conn, 'agents'))['agents'][0]['nodes'][0]['choices'] == {'teams': {}}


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
        level = {'teams': {HOME: created['id']}} if scope == 'team' else {scope: created['id']}
        answers.append(await _choose(conn, node_id=f'{scope}_1', **level))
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
    answers.append(await _call(conn, 'agents'))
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
    created = await _call(conn, 'create', **_create_args(fields=fields, secretFields={'apikey': APIKEY}))
    chosen = await _choose(conn, user=created['id'])
    agents = await _call(conn, 'agents')

    assert chosen['choices'] == {'user': created['id'], 'teams': {}}
    assert agents == {
        'agents': [
            {
                'key': AGENT,
                'name': AGENT,
                'nodes': [
                    {
                        'nodeId': 'qdrant_1',
                        'title': 'Knowledge base',
                        'type': 'qdrant',
                        'scopes': ['My Collection'],
                        'choices': {'user': created['id'], 'teams': {}},
                    }
                ],
            }
        ]
    }
    # The collection is among what the connection allows, and one more is added
    assert file_keyring.get(created['id']).scopes == ('My Collection',)
    allowed = await _call(conn, 'allow', credentialId=created['id'], scopes=['invoices'])
    assert sorted(allowed['scopes']) == ['My Collection', 'invoices']
    [listed] = (await _call(conn, 'list'))['credentials']
    assert listed['usedBy'] == 1 and listed['scopeId'] == USER
    # Sealed as one JSON object: the form the proxy reads back
    assert secret_fields(file_keyring.secret(created['id'])) == {'apikey': APIKEY}
    # Nothing in the clear on disk
    with open(file_keyring.path, encoding='utf-8') as f:
        _no_secret(f.read())

    # A person of another org sees none of it and chooses none of it
    stranger = _conn(_info(org='org-2'))
    assert await _call(stranger, 'agents') == {'agents': []}
    assert await _call(stranger, 'list') == {'credentials': []}
    with pytest.raises(PermissionError, match=NOT_YOURS):
        await _choose(stranger, user=created['id'])
    # Nor does another person of the same org, for their own level
    with pytest.raises(PermissionError, match=NOT_YOURS):
        await _choose(_conn(_info(user='user-2')), user=created['id'])


@pytest.mark.asyncio
async def test_the_file_keyring_lists_changes_and_deletes_through_the_command(file_keyring):
    conn = _conn(_info(**ORG_ADMIN))
    own = await _call(conn, 'create', **_create_args())
    org = await _call(conn, 'create', **_create_args(scope='org', name='shared'))
    await _choose(conn, user=own['id'], org=org['id'])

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

    # Deleting takes its choices with it, and leaves the org's own
    assert await _call(conn, 'delete', credentialId=own['id']) == {'id': own['id']}
    assert _ids(await _call(conn, 'list')) == [org['id']]
    where = {'org_id': ORG, 'pipeline_key': AGENT, 'node_id': 'qdrant_1'}
    assert file_keyring.choice(owner_kind='user', owner_id=USER, **where) is None
    assert file_keyring.choice(owner_kind='org', owner_id=ORG, **where) == org['id']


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


@pytest.mark.asyncio
async def test_a_connection_saved_through_the_command_is_one_the_proxy_can_use(file_keyring):
    """
    The proxy's own lookup of a row the command kept in the OSS keyring's file: its origin, its key placed, its collection.

    The command keeps the fields under the paths the proxy reads, so the
    lookup a node's request makes finds where to send and what to place.
    """
    conn = _conn()
    # The port written: the lookup is what this is about, not a type's default port
    url = 'https://q.example.com:6333'
    created = await _call(conn, 'create', **_create_args(fields={'url': url, 'scopes': ['docs']}))
    ref = file_keyring.get(created['id'])
    store = KeyringAccountStore(lambda control_id, node_id: (ref, (), ('docs',)) if node_id == 'qdrant_1' else None)
    control = '=control/' + 'a' * 32

    grant = await store.lookup(control, 'qdrant_1', 'qdrant')

    assert grant is not None and grant.origin == url
    assert dict(grant.secrets) == {'apikey': APIKEY} and grant.targets == ('docs',)
    assert render_auth(credential_types().get('qdrant'), grant).headers == (('api-key', APIKEY),)

    # A rotation through the command is the key the next lookup places
    await _call(conn, 'update', credentialId=created['id'], secretFields={'apikey': ROTATED}, destination={'url': url})
    rotated = await store.lookup(control, 'qdrant_1', 'qdrant')
    assert render_auth(credential_types().get('qdrant'), rotated).headers == (('api-key', ROTATED),)


@pytest.mark.asyncio
@pytest.mark.parametrize('over', [{'secretFields': {}}, {}], ids=['empty secretFields', 'secretFields omitted'])
async def test_a_keyless_connection_saved_through_the_command_places_no_key_until_it_holds_one(file_keyring, over):
    """A keyless OpenAI-compatible server (R280): the OSS keyring keeps {}, and the proxy writes no Authorization."""
    conn = _conn()
    created = await _call(conn, 'create', **_local_args(**over))
    assert file_keyring.secret(created['id']) == '{}'
    ref = file_keyring.get(created['id'])
    store = KeyringAccountStore(lambda control_id, node_id: (ref, (), ()) if node_id == 'llm_1' else None)
    control = '=control/' + 'a' * 32
    compatible = credential_types().get('openai_compatible')

    grant = await store.lookup(control, 'llm_1', 'openai_compatible')
    assert grant is not None and grant.origin == 'http://127.0.0.1:11434' and dict(grant.secrets) == {}
    assert render_auth(compatible, grant).headers == ()

    # Given a key, the next lookup places it; cleared again, it places none
    local = {'url': 'http://127.0.0.1:11434'}
    await _call(conn, 'update', credentialId=created['id'], secretFields={'apikey': APIKEY}, destination=local)
    keyed = await store.lookup(control, 'llm_1', 'openai_compatible')
    assert render_auth(compatible, keyed).headers == (('authorization', f'Bearer {APIKEY}'),)
    await _call(conn, 'update', credentialId=created['id'], secretFields={}, destination=local)
    cleared = await store.lookup(control, 'llm_1', 'openai_compatible')
    assert render_auth(compatible, cleared).headers == ()


@pytest.mark.asyncio
async def test_a_row_the_file_keyring_saved_with_its_own_origin_is_served_from_it_and_listed_with_it(file_keyring):
    # R198: saved before the types, with an origin column and no url field; read so at lookup and in list, never migrated
    row_id = file_keyring.create(
        ORG, 'user', USER, 'qdrant', 'legacy', json.dumps({'apikey': APIKEY}), origin='https://legacy.example:6333'
    ).id
    ref = file_keyring.get(row_id)
    store = KeyringAccountStore(lambda control_id, node_id: (ref, (), ()) if node_id == 'qdrant_1' else None)

    grant = await store.lookup('=control/' + 'a' * 32, 'qdrant_1', 'qdrant')

    assert grant.origin == 'https://legacy.example:6333'
    [listed] = (await _call(_conn(), 'list'))['credentials']
    assert listed['fields']['url'] == 'https://legacy.example:6333' and 'problem' not in listed
    assert dict(file_keyring.get(row_id).fields) == {}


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
# THE EGRESS PROXY HEARS OF A DELETED OR CHANGED ROW (R312)
# =============================================================================


class _EgressServer:
    """A server stand-in recording each row the egress proxy is told to forget, and what the keyring held by then."""

    def __init__(self, ring: _AdminKeyring, *, fail: bool = False) -> None:
        self.ring = ring
        self.fail = fail
        self.forgotten: List[str] = []
        self.written_by_then: List[Tuple[int, int]] = []

    def egress_forget_row(self, row_id: str) -> None:
        self.forgotten.append(row_id)
        self.written_by_then.append((len(self.ring.deleted), len(self.ring.updated)))
        if self.fail:
            raise TimeoutError(f'the proxy loop is busy holding {APIKEY}')


def _egress_conn(server: Any) -> CredentialsCommands:
    """A connection whose server is ``server``, as ``TaskConn`` sets it."""
    conn = _conn()
    conn._server = server
    return conn


@pytest.mark.asyncio
async def test_a_delete_tells_the_egress_proxy_to_forget_the_row_after_the_keyrings_write(keyring):
    server = _EgressServer(keyring)

    body = await _call(_egress_conn(server), 'delete', credentialId='own')

    assert body == {'id': 'own'}
    assert server.forgotten == ['own']
    # Told after the row was removed, never before
    assert server.written_by_then == [(1, 0)]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'arguments',
    [
        {'secretFields': {'apikey': ROTATED}, 'destination': {'url': 'https://own.example.com'}},
        {'fields': {'url': 'https://own.example.com'}},
        {'fields': {'url': 'https://own.example.com', 'scopes': []}},
        {'status': 'disabled'},
        {'name': 'renamed', 'status': 'disabled'},
    ],
    ids=['secret', 'fields', 'scopes', 'status', 'name-and-status'],
)
async def test_an_update_of_what_the_row_opens_tells_the_egress_proxy_after_the_keyrings_write(keyring, arguments):
    server = _EgressServer(keyring)

    await _call(_egress_conn(server), 'update', credentialId='own', **arguments)

    assert server.forgotten == ['own']
    assert server.written_by_then == [(0, 1)]


@pytest.mark.asyncio
async def test_a_rename_alone_does_not_tell_the_egress_proxy(keyring):
    server = _EgressServer(keyring)

    body = await _call(_egress_conn(server), 'update', credentialId='own', name='renamed')

    assert body['name'] == 'renamed'
    assert server.forgotten == []


@pytest.mark.asyncio
@pytest.mark.parametrize('subcommand', ['delete', 'update'])
async def test_a_refused_change_of_a_row_not_the_callers_tells_the_egress_proxy_nothing(keyring, subcommand):
    server = _EgressServer(keyring)
    arguments = {'status': 'disabled'} if subcommand == 'update' else {}

    with pytest.raises(PermissionError):
        await _call(_egress_conn(server), subcommand, credentialId='someone-else', **arguments)

    assert server.forgotten == []
    assert 'someone-else' in keyring.rows


@pytest.mark.asyncio
async def test_a_write_the_keyring_refuses_tells_the_egress_proxy_nothing(keyring, monkeypatch):
    # The row is deleted between the check and the write: the keyring's KeyError
    server = _EgressServer(keyring)

    def gone(row_id, *, org_id):
        raise KeyError(row_id)

    monkeypatch.setattr(keyring, 'delete', gone)
    with pytest.raises(PermissionError):
        await _call(_egress_conn(server), 'delete', credentialId='own')
    assert server.forgotten == []


@pytest.mark.asyncio
@pytest.mark.parametrize('server', [None, SimpleNamespace()], ids=['no-server', 'no-egress-call'])
async def test_a_server_with_no_egress_proxy_still_deletes_and_updates(keyring, server):
    conn = _egress_conn(server)

    assert (await _call(conn, 'update', credentialId='own', status='disabled'))['status'] == 'disabled'
    assert await _call(conn, 'delete', credentialId='own') == {'id': 'own'}
    assert 'own' not in keyring.rows


@pytest.mark.asyncio
async def test_an_egress_proxy_that_cannot_be_told_still_answers_success_and_logs_no_secret(keyring, monkeypatch):
    said: List[str] = []
    monkeypatch.setattr(cmd_credentials, 'warning', said.append)
    server = _EgressServer(keyring, fail=True)
    conn = _egress_conn(server)

    updated = await _call(
        conn,
        'update',
        credentialId='own',
        secretFields={'apikey': ROTATED},
        destination={'url': 'https://own.example.com'},
    )
    deleted = await _call(conn, 'delete', credentialId='own')

    assert updated['id'] == 'own' and deleted == {'id': 'own'}
    assert server.forgotten == ['own', 'own']
    assert len(said) == 2 and all('own' in line for line in said)
    _no_secret(said)


@pytest.mark.asyncio
async def test_a_buckets_pattern_is_kept_and_one_that_is_not_a_pattern_is_refused_in_the_form(keyring, monkeypatch):
    """A connection's bucket may be a pattern (logs-*, * for every bucket); a broken one is refused as it is saved."""
    from ....egress.types_fixture import fixture_schemas

    schemas = {'s3': {**fixture_schemas()['s3'], 'type': 's3', 'scopePatterns': True}}
    table = CredentialTypes.from_mapping(schemas, strict=True)
    monkeypatch.setattr('ai.egress.credential_types.load_credential_types', lambda: schemas)
    monkeypatch.setattr(cmd_credentials, 'credential_types', lambda: table)
    base = {'endpoint': 'https://minio.example.com', 'region': 'us-east-1', 'accessKeyId': 'AKIA'}

    for scopes, field in ((['logs-*', 'logs-[a'], 'fields.scopes'),):
        with pytest.raises(TaskError) as refused:
            await _call(
                _conn(),
                'create',
                **_create_args(type='s3', fields={**base, 'scopes': scopes}, secretFields={'secretAccessKey': APIKEY}),
            )
        assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, field)
        assert 'holds a pattern where a "[" opens a class it never closes' in str(refused.value)
    assert keyring.created == []

    await _call(
        _conn(),
        'create',
        **_create_args(type='s3', fields={**base, 'scopes': ['logs-*', '*']}, secretFields={'secretAccessKey': APIKEY}),
    )
    assert keyring.created[0]['scopes'] == ('logs-*', '*')


@pytest.mark.asyncio
async def test_a_login_type_is_tested_though_it_declares_no_test(keyring, monkeypatch):
    # postgres item 14: a login type's Test is the protocol's own (a login and SELECT 1 per database)
    async def no_services():
        return {'services': {}}

    monkeypatch.setattr(cmd_credentials.services_catalog, 'get_definitions', no_services)
    login = SimpleNamespace(test=None, test_list=None, protocol='postgres')
    monkeypatch.setattr(cmd_credentials, 'credential_types', lambda: SimpleNamespace(get=lambda name: login))
    keyring.rows['own'] = dataclasses.replace(keyring.rows['own'], scopes=('write', 'sales'))
    server = _Tester()
    conn, _said = _tester_conn(server)

    answer = await _call(conn, 'test', credentialId='own')

    assert answer['available'] is True and server.calls == [('qdrant', 'own', ['write', 'sales'], False)]
    # a type with neither a test nor a protocol still has none
    plain = SimpleNamespace(test=None, test_list=None, protocol=None)
    monkeypatch.setattr(cmd_credentials, 'credential_types', lambda: SimpleNamespace(get=lambda name: plain))
    assert (await _call(conn, 'test', credentialId='own'))['available'] is False


@pytest.mark.asyncio
async def test_a_login_types_database_named_with_pattern_characters_is_tested_as_a_database(keyring, monkeypatch):
    # A login type runs no listing test: report[2026] is a database to log in to, and app beside it is tested too
    async def no_services():
        return {'services': {}}

    monkeypatch.setattr(cmd_credentials.services_catalog, 'get_definitions', no_services)
    login = SimpleNamespace(test=None, test_list=None, protocol='postgres')
    monkeypatch.setattr(cmd_credentials, 'credential_types', lambda: SimpleNamespace(get=lambda name: login))
    keyring.rows['own'] = dataclasses.replace(keyring.rows['own'], scopes=('write', 'app', 'report[2026]'))
    server = _Tester()
    conn, _said = _tester_conn(server)

    await _call(conn, 'test', credentialId='own')
    await _call(conn, 'test', credentialId='own', scopes=['logs_*'])

    assert server.calls == [
        ('qdrant', 'own', ['write', 'app', 'report[2026]'], False),
        ('qdrant', 'own', ['logs_*'], False),
    ]


@pytest.mark.asyncio
async def test_a_test_run_for_a_node_carries_what_it_needs_and_a_node_of_another_type_is_refused(keyring, monkeypatch):
    # store_postgres needs pgvector: a Test run for it fails a database without it. The catalog is
    # the engine's resolved schema, which carries a block's scopes and never its needs; the needs are
    # the service's as authored, read as a run's loader reads them (service_credential)
    async def services():
        return {
            'services': {
                'store_like': {'credentials': {'type': 'qdrant', 'scopes': ['write']}},
                'other_like': {'credentials': {'type': 'openai'}},
            }
        }

    authored = {
        'store_like': task_credentials.CredentialDecl('qdrant', needs=('pgvector',)),
        'other_like': task_credentials.CredentialDecl('openai'),
    }
    monkeypatch.setattr(cmd_credentials.services_catalog, 'get_definitions', services)
    monkeypatch.setattr(cmd_credentials, 'service_credential', lambda provider: authored.get(provider))
    probe = SimpleNamespace(method='HEAD')
    served = SimpleNamespace(test=probe, test_list=probe, protocol='postgres')
    monkeypatch.setattr(cmd_credentials, 'credential_types', lambda: SimpleNamespace(get=lambda name: served))
    server = _Tester()
    conn, _said = _tester_conn(server)

    await _call(conn, 'test', credentialId='own', scopes=['alpha'], node='store_like')
    assert server.needs == ['pgvector']
    await _call(conn, 'test', credentialId='own', scopes=['alpha'])
    assert server.needs == []

    # Each refused request runs no Test: the tester's calls do not grow, checked after each one
    for node in ('other_like', 'missing', 'Not A Name'):
        before = len(server.calls)
        with pytest.raises(TaskError) as refused:
            await _call(conn, 'test', credentialId='own', node=node)
        assert refused.value.field == 'node'
        assert len(server.calls) == before, node

    # A service whose block breaks a loader rule is refused in the loader's words, as a run refuses the node
    def breaking(provider):
        raise ValueError('"credentials.needs" is a list of what the node needs of its database, each once: pgvector')

    monkeypatch.setattr(cmd_credentials, 'service_credential', breaking)
    before = len(server.calls)
    with pytest.raises(TaskError) as refused:
        await _call(conn, 'test', credentialId='own', scopes=['alpha'], node='store_like')
    assert refused.value.field == 'node' and 'The services.json of store_like declares its credential wrongly' in str(
        refused.value
    )
    assert len(server.calls) == before
    monkeypatch.setattr(cmd_credentials, 'service_credential', lambda provider: authored.get(provider))

    # pgvector on a connection whose protocol cannot have it (MySQL): refused as a run's loader refuses it, never passed
    served.protocol = 'mysql'
    before = len(server.calls)
    with pytest.raises(TaskError) as refused:
        await _call(conn, 'test', credentialId='own', scopes=['alpha'], node='store_like')
    assert refused.value.field == 'node'
    assert 'node needs pgvector, which only a postgres connection has, not a qdrant one' in str(refused.value)
    assert len(server.calls) == before


# =============================================================================
# A SECRET'S SURROUNDING WHITESPACE (R376)
# =============================================================================

#: A control a lookup is made for, as a run's label names one.
_TRIM_CONTROL = '=control/' + 'b' * 32


def _lookup(ring, row_id, node_id, provider, targets=()):
    """The grant a run's request gets for a row: the one place a secret is placed from."""
    ref = ring.get(row_id)
    store = KeyringAccountStore(lambda control_id, node: (ref, (), tuple(targets)) if node == node_id else None)
    return store.lookup(_TRIM_CONTROL, node_id, provider)


@pytest.mark.asyncio
@pytest.mark.parametrize('pasted', [APIKEY + '\n', ' ' + APIKEY + ' ', '\t' + APIKEY + '\r\n'])
async def test_a_key_pasted_with_whitespace_is_saved_and_placed_without_it_on_an_http_type(file_keyring, pasted):
    """Qdrant (HTTP): its node stripped its key; the connection's is saved and sent trimmed."""
    conn = _conn()
    fields = {'url': 'https://q.example.com', 'scopes': ['docs']}
    created = await _call(conn, 'create', **_create_args(fields=fields, secretFields={'apikey': pasted}))

    assert secret_fields(file_keyring.secret(created['id'])) == {'apikey': APIKEY}
    grant = await _lookup(file_keyring, created['id'], 'qdrant_1', 'qdrant', ('docs',))
    assert render_auth(credential_types().get('qdrant'), grant).headers == (('api-key', APIKEY),)

    # An update trims as a create does
    await _call(
        conn,
        'update',
        credentialId=created['id'],
        secretFields={'apikey': ROTATED + '\n'},
        destination={'url': 'https://q.example.com'},
    )
    assert secret_fields(file_keyring.secret(created['id'])) == {'apikey': ROTATED}


@pytest.mark.asyncio
async def test_a_key_pasted_with_a_trailing_newline_is_placed_without_it_on_a_grpc_type(file_keyring):
    """Milvus (gRPC): the key the relay writes into the call's metadata has no newline."""
    conn = _conn()
    created = await _call(
        conn,
        'create',
        **_create_args(type='milvus', fields={'url': 'https://m.example.com'}, secretFields={'apikey': APIKEY + '\n'}),
    )

    assert secret_fields(file_keyring.secret(created['id'])) == {'apikey': APIKEY}
    grant = await _lookup(file_keyring, created['id'], 'milvus_1', 'milvus')
    (header,) = render_auth(credential_types().get('milvus'), grant).headers
    assert header == ('authorization', base64.b64encode(APIKEY.encode('ascii')).decode('ascii'))


@pytest.mark.asyncio
async def test_a_login_password_keeps_its_whitespace_saved_and_placed(file_keyring):
    """A database password's leading or trailing space is its own: the database nodes never stripped it."""
    conn = _conn()
    fields = {'host': 'db.example.com', 'port': 5432, 'user': 'app', 'scopes': ['write', 'sales']}
    spaced = ' ' + PASSWORD + ' \n'
    created = await _call(
        conn, 'create', **_create_args(type='postgres', fields=fields, secretFields={'password': spaced})
    )

    assert secret_fields(file_keyring.secret(created['id'])) == {'password': spaced}
    grant = await _lookup(file_keyring, created['id'], 'db_1', 'postgres', ('sales',))
    assert grant.secrets['password'] == spaced


@pytest.mark.asyncio
@pytest.mark.parametrize('blank', [' ', '\n', ' \t\r\n'])
async def test_a_key_of_whitespace_alone_is_refused_as_an_empty_one(file_keyring, blank):
    with pytest.raises(TaskError) as refused:
        await _call(_conn(), 'create', **_create_args(secretFields={'apikey': blank}))
    assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, 'secretFields')
    assert file_keyring.list(org_id=ORG) == []


@pytest.mark.asyncio
async def test_a_row_saved_untrimmed_before_the_rule_is_placed_trimmed_its_pem_and_password_untouched(file_keyring):
    """No migration: a row the keyring kept as pasted is placed as its node placed it; a multi-line value as given."""
    pem = '-----BEGIN PRIVATE KEY-----\nAAAA\n-----END PRIVATE KEY-----\n'
    old_key = file_keyring.create(
        ORG,
        'user',
        USER,
        'qdrant',
        'old-vectors',
        json.dumps({'apikey': APIKEY + '\r\n'}),
        fields={'url': 'https://q.example.com'},
        scopes=['docs'],
    )
    old_db = file_keyring.create(
        ORG,
        'user',
        USER,
        'postgres',
        'old-db',
        json.dumps({'password': PASSWORD + ' ', 'sslkey': pem}),
        fields={'host': 'db.example.com', 'port': 5432, 'user': 'app'},
        scopes=['write', 'sales'],
    )

    grant = await _lookup(file_keyring, old_key.id, 'qdrant_1', 'qdrant', ('docs',))
    assert render_auth(credential_types().get('qdrant'), grant).headers == (('api-key', APIKEY),)
    grant = await _lookup(file_keyring, old_db.id, 'db_1', 'postgres', ('sales',))
    assert grant.secrets['password'] == PASSWORD + ' ' and grant.secrets['sslkey'] == pem
    # the row itself is left as it was: nothing is written back
    assert secret_fields(file_keyring.secret(old_key.id)) == {'apikey': APIKEY + '\r\n'}
