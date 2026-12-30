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
Consent at start: a connection is handed to an agent from outside, or to a node that is not a platform node, only
once its owner has allowed it.

Driven through the server's own start (``TaskServer.start_task``): a pipeline the person sent, a publication run by
a person (the trusted dispatch's arguments), and a run with no person. The keyring and the consent store are
in-memory fakes of their protocols; the account answers the roles (``credential_scope_refusal``) and the platform's
organization.

- No question: the person's own organization's publication of platform nodes, the platform's, a pipeline the
  person sent of platform nodes, a run with no person, and a server with no consent store.
- A question (``TASK_AUTH_REQUIRED`` with ``consent``): another organization's publication, every use listed with
  ``answerable`` and ``granted``; a team's connection is answerable by its admin and not by a member; a later
  version with one more use; a name that now finds another connection; a node that is not a platform node, even
  inside the person's own organization, which a trust of the publisher does not cover; a wider setting than granted,
  for each kind of value, a new version whose only use widens carrying what was granted before.
- A grant covers the next start; one the owner revoked does not.
- A revoke's walk, with the nodes as a hosted server has them (the rail serves them to the start's request alone):
  a run it cannot judge ends; a run with no person is left running. The command's revokes are
  ``commands/test_cmd_consent``'s.
"""

from __future__ import annotations

import asyncio
import contextvars
import copy
from datetime import datetime
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Tuple
from unittest.mock import MagicMock

import pytest
import rocketlib

import ai.account
from ai.common import node_config
from ai.credentials import consent as consent_seam
from ai.credentials.consent import (
    GRANTED,
    PUBLISHER,
    WAITING,
    ConsentRecord,
    ConsentSubject,
    merged,
    set_consent_backend,
    without,
)
from ai.account.models import AccountInfo
from ai.credentials.keyring import AccountRef, name_key, set_keyring_backend
from ai.modules.task import connection_uses, node_store
from ai.modules.task.task_consent import Revoked
from ai.modules.task.task_control import AppPipeRef, DeploymentRef
from ai.modules.task.task_origin import run_origin
from ai.modules.task.types import TaskError

from . import test_task_engine_sharing as sharing
from .test_task_engine_sharing import _caller, _pipeline, _server

catalog = sharing.catalog
engines = sharing.engines
deployments = sharing.deployments
serving = sharing.serving

#: A platform node that takes a qdrant connection, and one of the same kind that is not a platform node.
STORE = 'rocketride.consent_store'
CUSTOM = 'rocketride.consent_custom'

#: The organizations: the person's, another publisher's, and the platform's.
ORG, PUB, PLATFORM = 'org-1', 'org-pub', 'org-platform'

#: The person, their home team, another member, and the admin of the team and the organization.
USER, HOME, MEMBER, ADMIN = 'user-a', 'team-1', 'user-m', 'user-admin'

#: The stores' credentials block: a qdrant connection that may narrow the collection.
BLOCK = {'type': 'qdrant', 'scopes': [{'field': 'collection'}]}

#: What every connection of the tests allows.
ALLOWED = {'collection': ['docs', 'payroll']}

#: When the in-memory store says a waiting request was last asked.
ASKED_AT = datetime(2026, 12, 20, 9, 30)


class _Ring:
    """A keyring of qdrant connections by owner: ``named`` finds a name at the first level that holds one."""

    def __init__(self) -> None:
        self.rows: List[Tuple[AccountRef, str]] = []

    def add(self, row_id: str, scope: str, owner: str, name: str = 'Docs') -> AccountRef:
        ref = AccountRef(row_id, scope, 'qdrant', name, '', {'url': 'https://q.example.com'}, ALLOWED)
        self.rows.append((ref, owner))
        return ref

    def drop(self, row_id: str) -> None:
        self.rows = [(ref, owner) for ref, owner in self.rows if ref.row_id != row_id]

    def named(self, *, org_id, levels, provider, name):
        for kind, owner in levels:
            for ref, held_by in self.rows:
                if (ref.scope, held_by) == (kind, owner) and org_id == ORG and ref.provider == provider:
                    if name_key(ref.name) == name_key(name):
                        return ref
        return None

    def get(self, row_id):
        return next((ref for ref, _ in self.rows if ref.row_id == row_id), None)

    def list(self, *, org_id, scope_kind=None, scope_id=None, provider=None):
        """Every connection of one owner, as ``KeyringAdmin.list`` answers (the rows ``rrext_credentials`` sees)."""
        return [
            SimpleNamespace(
                id=ref.row_id,
                org_id=ORG,
                scope_kind=ref.scope,
                scope_id=owner,
                provider=ref.provider,
                name=ref.name,
                status=ref.status,
            )
            for ref, owner in self.rows
            if org_id == ORG
            and (scope_kind is None or ref.scope == scope_kind)
            and (scope_id is None or owner == scope_id)
            and (provider is None or ref.provider == provider)
        ]

    def connection_id(self, row_id):
        return f'{row_id:0>32}'[-32:]

    def secret(self, row_id):
        return '{"apikey": "k"}'


class _Consents:
    """The consent store in memory, as the protocol says a store keeps records."""

    def __init__(self) -> None:
        self.records: List[ConsentRecord] = []
        self.count = 0

    def _find(self, org_id, owner_kind, owner_id, publisher_org_id, kind, name, state) -> Optional[ConsentRecord]:
        for record in self.records:
            if (
                record.org_id,
                record.owner_kind,
                record.owner_id,
                record.publisher_org_id,
                record.subject_kind,
                record.subject_name,
                record.state,
            ) == (org_id, owner_kind, owner_id, publisher_org_id, kind, name, state):
                return record
        return None

    def _put(self, old: Optional[ConsentRecord], **fields: Any) -> ConsentRecord:
        if old is not None:
            self.records.remove(old)
            fields = {**old.__dict__, **fields}
        else:
            self.count += 1
            fields.setdefault('id', f'c{self.count}')
        record = ConsentRecord(**fields)
        self.records.append(record)
        return record

    def covering(self, *, org_id, owners, publisher_org_id, subject_kind, subject_name):
        owners = set(map(tuple, owners))
        return [
            record
            for record in self.records
            if record.org_id == org_id
            and (record.owner_kind, record.owner_id) in owners
            and record.publisher_org_id == publisher_org_id
            and record.state == GRANTED
            and (
                (record.subject_kind, record.subject_name) == (subject_kind, subject_name)
                or record.subject_kind == PUBLISHER
            )
        ]

    def grant(self, *, org_id, owner_kind, owner_id, subject, scope, uses, by):
        asked = self._find(org_id, owner_kind, owner_id, subject.publisher_org_id, subject.kind, subject.name, WAITING)
        if asked is not None:
            left = without(asked.grants, uses)
            self.records.remove(asked)
            if left:
                self._put(None, **{**asked.__dict__, 'grants': tuple(left)})
        kind, name = (PUBLISHER, '') if scope == PUBLISHER else (subject.kind, subject.name)
        old = self._find(org_id, owner_kind, owner_id, subject.publisher_org_id, kind, name, GRANTED)
        # A grant that answers a request keeps who asked
        requested_by = asked.requested_by if asked is not None else (old.requested_by if old else '')
        return self._put(
            old,
            org_id=org_id,
            owner_kind=owner_kind,
            owner_id=owner_id,
            subject_kind=kind,
            publisher_org_id=subject.publisher_org_id,
            publisher=subject.publisher,
            subject_name=name,
            version=subject.version,
            grants=tuple(merged(old.grants if old else (), uses)),
            state=GRANTED,
            requested_by=requested_by,
            answered_by=by,
        )

    def request(self, *, org_id, owner_kind, owner_id, subject, uses, by):
        old = self._find(org_id, owner_kind, owner_id, subject.publisher_org_id, subject.kind, subject.name, WAITING)
        return self._put(
            old,
            org_id=org_id,
            owner_kind=owner_kind,
            owner_id=owner_id,
            subject_kind=subject.kind,
            publisher_org_id=subject.publisher_org_id,
            publisher=subject.publisher,
            subject_name=subject.name,
            version=subject.version,
            grants=tuple(merged(old.grants if old else (), uses)),
            state=WAITING,
            requested_by=by,
            updated_at=ASKED_AT,
        )

    def listing(self, *, org_id, owners):
        owners = set(map(tuple, owners))
        return [r for r in reversed(self.records) if r.org_id == org_id and (r.owner_kind, r.owner_id) in owners]

    def revoke(self, *, org_id, record_id):
        return self._drop(org_id, record_id, GRANTED)

    def refuse(self, *, org_id, record_id):
        return self._drop(org_id, record_id, WAITING)

    def _drop(self, org_id, record_id, state):
        for record in self.records:
            if (record.id, record.org_id, record.state) == (record_id, org_id, state):
                self.records.remove(record)
                return True
        return False


@pytest.fixture
def nodes(catalog, monkeypatch):
    """STORE and CUSTOM beside the small catalog's nodes, each declaring a qdrant credential; CUSTOM is not a
    platform node.
    """
    for provider in (STORE, CUSTOM):
        monkeypatch.setitem(sharing.DEFAULTS, provider, {'collection': 'docs'})
        monkeypatch.setitem(sharing.PATHS, provider, f'nodes.{provider.partition(".")[2]}')
        monkeypatch.setitem(sharing.CLASSES, provider, ['store'])
    base = rocketlib.getServiceDefinition

    def definition(provider):
        declared = base(provider)
        if provider in (STORE, CUSTOM):
            declared.update({'credentials': copy.deepcopy(BLOCK), 'properties': ['vector.collection']})
        return declared

    monkeypatch.setattr(rocketlib, 'getServiceDefinition', definition)
    schema = {'properties': [{'name': 'collection', 'path': 'collection', 'type': 'string', 'default': 'docs'}]}
    monkeypatch.setattr(
        node_config, 'node_schema', lambda provider: copy.deepcopy(schema) if provider in (STORE, CUSTOM) else None
    )
    monkeypatch.setattr(connection_uses, 'is_platform_node', lambda provider: provider != CUSTOM)


@pytest.fixture
def ring():
    """The registered keyring; removed after."""
    backend = _Ring()
    set_keyring_backend(backend)
    yield backend
    set_keyring_backend(None)


@pytest.fixture
def consents():
    """The registered consent store; removed after."""
    backend = _Consents()
    set_consent_backend(backend)
    yield backend
    set_consent_backend(None)


#: How each organization is shown: the publisher's by name; the person's own organization has none on record.
ORG_NAMES = {PUB: 'Pub Analytics', PLATFORM: 'RocketRide'}

#: The registry versions the tests' agents and apps run, by the name each version's manifest gives it.
REGISTRY_TITLES = {
    (PUB, 'pubdev.docBrain', 3): 'Doc brain agent',
    (PUB, 'pubdev.helper', 2): 'Helper app',
    (PUB, 'pubdev.payroll', 1): 'Payroll (private)',
}

#: The review state of each registry version: every one is ready for the store but the publisher's private draft.
REGISTRY_STATES = {(PUB, 'pubdev.payroll', 1): 'draft'}


@pytest.fixture
def roles(deployments, monkeypatch):
    """
    The platform's organization; every person a member. Who administers what is each session's own (_person).

    Organizations are named by :data:`ORG_NAMES`, and registry versions by :data:`REGISTRY_TITLES`.
    """

    async def is_org_member(org_id, user_id):
        return True

    async def org_names(org_ids):
        return {org: ORG_NAMES[org] for org in org_ids if org in ORG_NAMES}

    async def version_entries(wanted):
        return {
            tuple(key): {
                'state': REGISTRY_STATES.get(tuple(key), 'ready'),
                'metadata': {'manifest': {'name': REGISTRY_TITLES[tuple(key)]}},
            }
            for key in wanted
            if tuple(key) in REGISTRY_TITLES
        }

    async def no_policy(org_id, user_id, nodes):
        return None

    monkeypatch.setattr(ai.account.account, 'platform_org_id', lambda: PLATFORM, raising=False)
    monkeypatch.setattr(ai.account.account, 'is_org_member', is_org_member, raising=False)
    monkeypatch.setattr(ai.account.account, 'custom_node_policy', no_policy, raising=False)
    monkeypatch.setattr(ai.account.account, 'org_names', org_names, raising=False)
    monkeypatch.setattr(ai.account.account, 'deployments_version_entries', version_entries, raising=False)


def _person(user: str) -> AccountInfo:
    """A person of ORG whose home team is HOME: ADMIN administers the team and the organization, others nothing."""
    session = _caller(user, org=ORG)
    if user == ADMIN:
        session.organization['permissions'] = ['org.admin']
        for team in session.organization['teams']:
            team['permissions'] = [*team['permissions'], 'team.admin']
    return session


def _node(node_id: str = 'store_1', provider: str = STORE, connection: str = 'Docs', **config: Any) -> Dict[str, Any]:
    """A store node reading the webhook's questions, naming its connection."""
    return {
        'id': node_id,
        'provider': provider,
        'config': {'connection': connection, **config},
        'input': [{'lane': 'questions', 'from': 'webhook_1'}],
    }


def _stored(*extra: Dict[str, Any]) -> Dict[str, Any]:
    """The webhook -> prompt pipeline with store nodes beside it (one platform node naming "Docs" by default)."""
    pipeline = _pipeline()
    pipeline['components'].extend(extra or [_node()])
    return pipeline


async def _outcome(call) -> Any:
    """What ``call`` answered, or what it raised."""
    try:
        return await call
    except Exception as raised:
        return raised


async def _sent(ts, pipeline, *, user: str = USER) -> Any:
    """A pipeline the person sent; the control or the refusal."""
    request = {'command': 'execute', 'arguments': {'pipeline': copy.deepcopy(pipeline)}}

    async def start():
        result = await ts.start_task(
            request,
            MagicMock(),
            client_id=user,
            user_id=user,
            team_id=HOME,
            org_id=ORG,
            developer_id='acme',
            owner_account=_person(user),
        )
        return ts._task_control[result['token']]

    return await _outcome(start())


async def _published(
    ts, pipeline, *, publisher: str = PUB, user: str = USER, version: int = 3, name: str = 'pubdev.docBrain'
) -> Any:
    """A person's run of a public publication of ``publisher``; the control or the refusal."""
    request = {'command': 'execute', 'arguments': {'pipeline': copy.deepcopy(pipeline)}}
    session = _person(user)

    async def start():
        result = await ts.start_task(
            request,
            MagicMock(),
            client_id=user,
            user_id=user,
            team_id='',
            org_id=ORG,
            owner_kind='user',
            developer_id=name.partition('.')[0],
            deployment=DeploymentRef(org_id=publisher, team_id='@public', project_id=name),
            rung='public',
            version=version,
            caller_id=user,
            env_team=HOME,
            owner_account=session,
        )
        return ts._task_control[result['token']]

    return await _outcome(start())


async def _unattended(ts, pipeline) -> Any:
    """A team publication's run with no person (a schedule's); the control or the refusal."""
    request = {'command': 'execute', 'arguments': {'pipeline': copy.deepcopy(pipeline)}}

    async def start():
        result = await ts.start_task(
            request,
            MagicMock(),
            client_id='',
            user_id='',
            team_id=HOME,
            org_id=ORG,
            owner_kind='team',
            developer_id='acme',
            deployment=DeploymentRef(org_id=ORG, team_id=f'=team/{HOME}', project_id='acme.docBrain'),
            rung='team',
            caller_id='',
            env_team=HOME,
        )
        return ts._task_control[result['token']]

    return await _outcome(start())


def _asked(refusal: Any) -> Dict[str, Any]:
    """The ``consent`` of a refusal; fails the test when the start was not refused for consent."""
    assert isinstance(refusal, TaskError), f'the start ran; it should have asked for consent: {refusal!r}'
    assert refusal.code == TaskError.AUTH_REQUIRED, refusal
    fields = refusal.wire_fields()
    assert 'consent' in fields, f'the refusal carries no consent: {fields}'
    return fields['consent']


def _uses(asked: Dict[str, Any]) -> List[Tuple[Any, ...]]:
    """Each use of a question as ``(node, name, level, connectionId, answerable, granted)``."""
    return [
        (use['node'], use['name'], use['level'], use['connectionId'], use['answerable'], use['granted'])
        for use in asked['uses']
    ]


def _ran(control: Any) -> bool:
    """Whether the start ran (answered a control)."""
    return not isinstance(control, Exception)


def _grant(
    consents: _Consents, owner: Tuple[str, str], subject: ConsentSubject, *uses: Dict[str, Any], scope='subject'
):
    """An owner's grant, written as the store writes it."""
    return consents.grant(
        org_id=ORG, owner_kind=owner[0], owner_id=owner[1], subject=subject, scope=scope, uses=list(uses), by=owner[1]
    )


def _use(row_id: str = 'row-1', name: str = 'Docs', provider: str = STORE, **settings: Any) -> Dict[str, Any]:
    """A use as the question lists it and an answer sends it back."""
    return {
        'type': 'qdrant',
        'name': name,
        'connectionId': row_id,
        'settings': settings or {'collection': 'docs'},
        'provider': provider,
        'platformNode': provider != CUSTOM,
        'node': 'store_1',
    }


#: The publication the tests' people run, at version 3.
DOC_BRAIN = ConsentSubject(kind='pipeline', publisher_org_id=PUB, publisher='pubdev', name='pubdev.docBrain', version=3)


# =============================================================================
# NO QUESTION
# =============================================================================


@pytest.mark.asyncio
async def test_no_question_for_a_pipeline_the_person_sent_of_platform_nodes(
    catalog, engines, nodes, ring, consents, roles
):
    ring.add('row-1', 'user', USER)
    assert _ran(await _sent(_server(), _stored()))


@pytest.mark.asyncio
async def test_no_question_for_the_persons_own_organizations_publication_of_platform_nodes(
    catalog, engines, nodes, ring, consents, roles
):
    ring.add('row-1', 'user', USER)
    assert _ran(await _published(_server(), _stored(), publisher=ORG, name='acme.docBrain'))


@pytest.mark.asyncio
async def test_no_question_for_the_platforms_publication_of_platform_nodes(
    catalog, engines, nodes, ring, consents, roles
):
    ring.add('row-1', 'user', USER)
    assert _ran(await _published(_server(), _stored(), publisher=PLATFORM, name='rocketride.docBrain'))


@pytest.mark.asyncio
async def test_a_run_with_no_person_of_platform_nodes_on_its_own_organizations_connections_asks_nothing(
    catalog, engines, nodes, ring, consents, roles
):
    ring.add('row-team', 'team', HOME)
    assert _ran(await _unattended(_server(), _stored()))


@pytest.mark.asyncio
async def test_a_run_with_no_person_is_refused_until_the_connections_owner_allowed_a_node_that_is_not_a_platform_node(
    catalog, engines, nodes, ring, consents, roles
):
    """A schedule's run of a team publication hands the team's connection to a node that is not a platform node only
    once the team's admin allowed that node for the publication. Nobody is there to ask, so the refusal carries no
    question, only the use that waits for an admin.
    """
    ring.add('row-team', 'team', HOME)
    pipeline = _stored(_node(provider=CUSTOM))

    refusal = await _unattended(_server(), pipeline)

    assert isinstance(refusal, TaskError), f'the run started with nobody allowing its node: {refusal!r}'
    assert refusal.code == TaskError.AUTH_REQUIRED
    assert 'consent' not in refusal.wire_fields()
    assert [(m['node'], m['reason']) for m in refusal.missing] == [('store_1', 'admin_consent_needed')]

    # The team's admin allows the node for the publication: the next unattended run starts
    subject = ConsentSubject(kind='pipeline', publisher_org_id=ORG, publisher='acme', name='acme.docBrain')
    _grant(consents, ('team', HOME), subject, {**_use('row-team', provider=CUSTOM), 'settings': {}})
    assert _ran(await _unattended(_server(), pipeline))


@pytest.mark.asyncio
async def test_a_persons_restart_of_a_run_with_no_person_is_judged_as_the_run_with_no_person(
    catalog, engines, nodes, ring, consents, roles, monkeypatch
):
    """The publisher restarts their personal publication's scheduled run: it goes on with nobody behind it, so it is
    judged as the schedule's start is: no question, and the use waits for its owner's grant.
    """
    from ai.modules.task import task_consent

    async def member_home_team(org_id, user_id):
        return HOME

    monkeypatch.setattr(ai.account.account, 'member_home_team', member_home_team, raising=False)
    ring.add('row-1', 'user', USER)
    subject = ConsentSubject(kind='pipeline', publisher_org_id=ORG, publisher='acme', name='acme.docBrain')
    granted = _grant(consents, ('user', USER), subject, {**_use(provider=CUSTOM), 'settings': {}})
    request = {'command': 'execute', 'arguments': {'pipeline': _stored(_node(provider=CUSTOM))}}
    ts = _server()

    async def start():
        result = await ts.start_task(
            request,
            MagicMock(),
            client_id=USER,
            user_id=USER,
            team_id=HOME,
            org_id=ORG,
            owner_kind='user',
            developer_id='acme',
            deployment=DeploymentRef(org_id=ORG, team_id=f'=user/{USER}', project_id='acme.docBrain'),
            rung='me',
            caller_id='',
            env_team=HOME,
        )
        return ts._task_control[result['token']]

    control = await _outcome(start())
    assert _ran(control)
    consents.revoke(org_id=ORG, record_id=granted.id)

    refusal = await _outcome(task_consent.require_consent(control, _person(USER)))

    assert isinstance(refusal, TaskError) and 'consent' not in refusal.wire_fields(), refusal
    assert [m['reason'] for m in refusal.missing] == ['admin_consent_needed']


@pytest.mark.asyncio
async def test_a_server_with_no_consent_store_never_asks(catalog, engines, nodes, ring, roles):
    set_consent_backend(None)
    ring.add('row-1', 'user', USER)
    assert _ran(await _published(_server(), _stored()))
    assert _ran(await _sent(_server(), _stored(_node(provider=CUSTOM))))


# =============================================================================
# ANOTHER ORGANIZATION'S PUBLICATION
# =============================================================================


@pytest.mark.asyncio
async def test_another_organizations_publication_asks_listing_every_use(catalog, engines, nodes, ring, consents, roles):
    ring.add('row-1', 'user', USER)
    ring.add('row-team', 'team', HOME, 'Notes')

    refusal = await _published(_server(), _stored(_node(), _node('store_2', connection='Notes')))

    asked = _asked(refusal)
    # The ids, and how a person is shown each: the publishing organization's name and the agent's
    assert asked['subject'] == {
        'kind': 'pipeline',
        'publisherOrgId': PUB,
        'publisher': 'pubdev',
        'publisherName': 'Pub Analytics',
        'name': 'pubdev.docBrain',
        'title': 'Doc brain agent',
        'version': 3,
    }
    assert _uses(asked) == [
        ('store_1', 'Docs', 'user', 'row-1', True, False),
        ('store_2', 'Notes', 'team', 'row-team', False, False),
    ]
    first = asked['uses'][0]
    assert (first['type'], first['label'], first['provider'], first['platformNode']) == (
        'qdrant',
        'Qdrant',
        STORE,
        True,
    )
    # The settings the node stores: none, so the node uses its default
    assert first['settings'] == {}
    # One missing entry per use not granted, by whether the person may answer it
    assert [(m['node'], m['reason'], m['text']) for m in refusal.missing] == [
        ('store_1', 'consent_needed', 'Docs (yours) has not been allowed for this agent'),
        ('store_2', 'admin_consent_needed', "Notes (your team's) needs an admin's approval for this agent"),
    ]


@pytest.mark.asyncio
async def test_a_teams_connection_is_answerable_by_its_admin(catalog, engines, nodes, ring, consents, roles):
    ring.add('row-team', 'team', HOME)

    member = _asked(await _published(_server(), _stored(), user=MEMBER))
    admin = _asked(await _published(_server(), _stored(), user=ADMIN))

    assert _uses(member) == [('store_1', 'Docs', 'team', 'row-team', False, False)]
    assert _uses(admin) == [('store_1', 'Docs', 'team', 'row-team', True, False)]


@pytest.mark.asyncio
async def test_a_grant_for_the_agent_covers_its_next_start_and_a_revoked_one_does_not(
    catalog, engines, nodes, ring, consents, roles
):
    ring.add('row-1', 'user', USER)
    pipeline = _stored(_node(collection='docs'))
    _asked(await _published(_server(), pipeline))

    granted = _grant(consents, ('user', USER), DOC_BRAIN, _use())
    # Any version of the same agent
    assert _ran(await _published(_server(), pipeline, version=4))

    consents.revoke(org_id=ORG, record_id=granted.id)
    assert _uses(_asked(await _published(_server(), pipeline))) == [('store_1', 'Docs', 'user', 'row-1', True, False)]


@pytest.mark.asyncio
async def test_a_later_version_with_one_more_use_asks_listing_every_use(catalog, engines, nodes, ring, consents, roles):
    ring.add('row-1', 'user', USER)
    ring.add('row-2', 'user', USER, 'Notes')
    _grant(consents, ('user', USER), DOC_BRAIN, _use())

    refusal = await _published(
        _server(), _stored(_node(collection='docs'), _node('store_2', connection='Notes')), version=4
    )

    asked = _asked(refusal)
    assert asked['subject']['version'] == 4
    assert _uses(asked) == [
        ('store_1', 'Docs', 'user', 'row-1', True, True),
        ('store_2', 'Notes', 'user', 'row-2', True, False),
    ]
    assert [m['node'] for m in refusal.missing] == ['store_2']


@pytest.mark.asyncio
async def test_a_name_that_now_finds_another_connection_asks_again(catalog, engines, nodes, ring, consents, roles):
    ring.add('row-1', 'user', USER)
    _grant(consents, ('user', USER), DOC_BRAIN, _use())
    ring.drop('row-1')
    ring.add('row-3', 'user', USER)

    asked = _asked(await _published(_server(), _stored()))

    assert _uses(asked) == [('store_1', 'Docs', 'user', 'row-3', True, False)]


@pytest.mark.asyncio
async def test_a_wider_setting_than_granted_asks_again(catalog, engines, nodes, ring, consents, roles):
    ring.add('row-1', 'user', USER)
    _grant(consents, ('user', USER), DOC_BRAIN, _use(collection='docs'))

    asked = _asked(await _published(_server(), _stored(_node(collection='payroll'))))

    assert _uses(asked) == [('store_1', 'Docs', 'user', 'row-1', True, False)]
    assert asked['uses'][0]['settings'] == {'collection': 'payroll'}


@pytest.mark.asyncio
async def test_a_connection_granted_twice_with_other_settings_covers_both_and_a_third_asks(
    catalog, engines, nodes, ring, consents, roles, monkeypatch
):
    monkeypatch.setitem(ALLOWED, 'collection', ['docs', 'payroll', 'hr'])
    ring.add('row-1', 'user', USER)
    _grant(consents, ('user', USER), DOC_BRAIN, _use(collection='docs'))
    _grant(consents, ('user', USER), DOC_BRAIN, _use(collection='payroll'))

    assert _ran(await _published(_server(), _stored(_node(collection='docs'))))
    assert _ran(await _published(_server(), _stored(_node(collection='payroll'))))
    asked = _asked(await _published(_server(), _stored(_node(collection='hr'))))
    assert _uses(asked) == [('store_1', 'Docs', 'user', 'row-1', True, False)]


def test_a_grant_keeps_each_settings_variant_once_and_none_a_wider_one_covers():
    docs, payroll = _use(collection='docs'), _use(collection='payroll')
    both = _use(collection=['docs', 'payroll'])

    assert [use['settings'] for use in merged([docs], [payroll])] == [{'collection': 'docs'}, {'collection': 'payroll'}]
    assert [use['settings'] for use in merged([docs, payroll], [docs])] == [
        {'collection': 'payroll'},
        {'collection': 'docs'},
    ]
    assert [use['settings'] for use in merged([docs, payroll], [both])] == [{'collection': ['docs', 'payroll']}]
    assert [use['settings'] for use in merged([both], [docs])] == [{'collection': ['docs', 'payroll']}]


def test_an_answer_leaves_waiting_only_the_variants_it_does_not_cover():
    docs, payroll = _use(collection='docs'), _use(collection='payroll')

    assert [use['settings'] for use in without([docs, payroll], [payroll])] == [{'collection': 'docs'}]
    assert without([docs, payroll], [_use(collection=['docs', 'payroll'])]) == []


@pytest.mark.asyncio
async def test_a_use_that_now_wants_more_carries_what_was_granted_before(
    catalog, engines, nodes, ring, consents, roles
):
    """The question lists, for a use an earlier grant covers in part, the settings granted then, so a screen can
    show the old against the new; a use no grant names carries none.
    """
    ring.add('row-1', 'user', USER)
    ring.add('row-2', 'user', USER, 'Notes')
    _grant(consents, ('user', USER), DOC_BRAIN, _use(collection='docs'))

    asked = _asked(
        await _published(_server(), _stored(_node(collection='payroll'), _node('store_2', connection='Notes')))
    )

    wider, new = asked['uses']
    assert (wider['granted'], wider['settings'], wider.get('grantedSettings')) == (
        False,
        {'collection': 'payroll'},
        {'collection': 'docs'},
    )
    assert (new['granted'], 'grantedSettings' in new) == (False, False)


@pytest.mark.asyncio
async def test_a_new_version_that_widens_its_only_use_carries_what_the_version_before_was_granted(
    catalog, engines, nodes, ring, consents, roles
):
    """Version 4 asks for another value of the one setting version 3 was allowed for: its one use is not granted, and
    carries the settings granted then, so a screen tells it apart from a first question.
    """
    ring.add('row-1', 'user', USER)
    _grant(consents, ('user', USER), DOC_BRAIN, _use(collection='docs'))

    asked = _asked(await _published(_server(), _stored(_node(collection='payroll')), version=4))

    [use] = asked['uses']
    assert asked['subject']['version'] == 4
    assert (use['granted'], use['settings'], use.get('grantedSettings')) == (
        False,
        {'collection': 'payroll'},
        {'collection': 'docs'},
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'stored, granted, wider',
    [
        # The same value, or fewer of the granted values: covered
        ({'collection': 'docs'}, {'collection': 'docs'}, False),
        ({'collection': 'docs'}, {'collection': ['docs', 'payroll']}, False),
        ({'collection': ['docs']}, {'collection': ['docs', 'payroll']}, False),
        # Nothing stored then and now: the node's default both times
        ({}, {}, False),
        # A different value, and a value added to those granted
        ({'collection': 'payroll'}, {'collection': 'docs'}, True),
        ({'collection': ['docs', 'payroll']}, {'collection': ['docs']}, True),
        # A value stored now where the grant was for the node's default
        ({'collection': 'docs'}, {}, True),
        # The node's default now, where the grant was for a value: the default is not known to be among them
        ({}, {'collection': 'docs'}, True),
    ],
    ids=['same', 'one of several', 'fewer', 'default both', 'different', 'added', 'stored now', 'default now'],
)
async def test_what_wider_than_a_grant_is_for_each_kind_of_setting_value(
    catalog, engines, nodes, ring, consents, roles, stored, granted, wider
):
    """A use is covered when every setting it stores was granted with each of its values among the granted ones, and
    it leaves no granted setting to the node's default; anything else is wider, and asks again.
    """
    ring.add('row-1', 'user', USER)
    _grant(consents, ('user', USER), DOC_BRAIN, {**_use(), 'settings': granted})

    outcome = await _published(_server(), _stored(_node(**stored)), version=4)

    if not wider:
        assert _ran(outcome)
        return
    [use] = _asked(outcome)['uses']
    assert (use['granted'], use.get('grantedSettings')) == (False, granted)


@pytest.mark.asyncio
async def test_a_trust_of_the_publisher_covers_its_other_agents(catalog, engines, nodes, ring, consents, roles):
    ring.add('row-1', 'user', USER)
    _grant(consents, ('user', USER), DOC_BRAIN, _use(), scope=PUBLISHER)

    assert _ran(await _published(_server(), _stored(), name='pubdev.leads'))
    # Another publisher with the same developer id's name: not covered
    _asked(await _published(_server(), _stored(), publisher='org-elsewhere'))


# =============================================================================
# A NODE THAT IS NOT A PLATFORM NODE
# =============================================================================


@pytest.mark.asyncio
async def test_a_node_that_is_not_a_platform_node_asks_its_connections_owner_inside_the_organization(
    catalog, engines, nodes, ring, consents, roles
):
    ring.add('row-1', 'user', USER)
    ring.add('row-2', 'user', USER, 'Notes')

    refusal = await _sent(_server(), _stored(_node(), _node('store_2', CUSTOM, 'Notes')))

    asked = _asked(refusal)
    # A pipeline the person sent is in no registry: its own name shows it; their organization has no name on record
    assert asked['subject'] == {
        'kind': 'pipeline',
        'publisherOrgId': ORG,
        'publisher': 'acme',
        'publisherName': None,
        'name': 'docBrain',
        'title': 'Doc brain',
        'version': None,
    }
    # Only the node that is not a platform node is asked about
    assert _uses(asked) == [('store_2', 'Notes', 'user', 'row-2', True, False)]
    assert asked['uses'][0]['platformNode'] is False and asked['uses'][0]['provider'] == CUSTOM

    # A publication of the person's own organization asks the same
    published = _asked(await _published(_server(), _stored(_node('store_2', CUSTOM, 'Notes')), publisher=ORG))
    assert _uses(published) == [('store_2', 'Notes', 'user', 'row-2', True, False)]


@pytest.mark.asyncio
async def test_a_trust_of_the_publisher_never_covers_a_node_that_is_not_a_platform_node(
    catalog, engines, nodes, ring, consents, roles
):
    ring.add('row-2', 'user', USER, 'Notes')
    pipeline = _stored(_node('store_2', CUSTOM, 'Notes', collection='docs'))
    custom = {**_use('row-2', 'Notes', CUSTOM), 'node': 'store_2'}
    _grant(consents, ('user', USER), DOC_BRAIN, custom, scope=PUBLISHER)

    assert _uses(_asked(await _published(_server(), pipeline))) == [('store_2', 'Notes', 'user', 'row-2', True, False)]

    # A grant for this agent covers it
    _grant(consents, ('user', USER), DOC_BRAIN, custom)
    assert _ran(await _published(_server(), pipeline))


@pytest.mark.asyncio
async def test_a_grant_for_one_node_never_covers_another_node_on_the_same_connection(
    catalog, engines, nodes, ring, consents, roles
):
    ring.add('row-2', 'user', USER, 'Notes')
    subject = ConsentSubject(kind='pipeline', publisher_org_id=ORG, publisher='acme', name='docBrain')
    _grant(
        consents, ('user', USER), subject, {**_use('row-2', 'Notes', 'rocketride.other_custom'), 'platformNode': False}
    )

    asked = _asked(await _sent(_server(), _stored(_node('store_2', CUSTOM, 'Notes'))))

    assert _uses(asked) == [('store_2', 'Notes', 'user', 'row-2', True, False)]


def _serve_custom(monkeypatch, version: int, sha256: str, audience: str) -> None:
    """The node store serves CUSTOM at one version from one level: its row, as ``resolve_nodes`` answers it."""

    async def resolve_kinds(account_info, pipeline, *, strict=True, engine_rows=True):
        named = {component.get('provider') for component in pipeline.get('components') or []}
        row = {
            'nodeId': CUSTOM,
            'version': version,
            'sha256': sha256,
            'orgId': ORG,
            'artifactPath': 'p',
            'audience': audience,
        }
        return ({CUSTOM: row} if CUSTOM in named else {}), {}

    async def run_requirements(pipeline, nodes):
        return {}

    monkeypatch.setattr(node_store, 'resolve_kinds', resolve_kinds)
    monkeypatch.setattr(node_store, 'run_requirements', run_requirements)


@pytest.mark.asyncio
async def test_a_grant_for_a_teams_node_still_covers_the_teams_new_upload_of_it(
    catalog, engines, nodes, ring, consents, roles, monkeypatch
):
    """The owner allowed the team's node: the team uploads new code of it, and nobody is asked again."""
    ring.add('row-2', 'user', USER, 'Notes')
    pipeline = _stored(_node('store_2', CUSTOM, 'Notes'))
    _serve_custom(monkeypatch, 1, 'a' * 64, f'=team/{HOME}')

    [use] = _asked(await _sent(_server(), pipeline))['uses']
    subject = ConsentSubject(kind='pipeline', publisher_org_id=ORG, publisher='acme', name='docBrain')
    _grant(consents, ('user', USER), subject, use)
    assert _ran(await _sent(_server(), pipeline))

    _serve_custom(monkeypatch, 2, 'b' * 64, f'=team/{HOME}')
    assert _ran(await _sent(_server(), pipeline)), (
        'the team uploaded new code of its node; the grant should still cover'
    )


@pytest.mark.asyncio
async def test_a_grant_for_a_teams_node_never_covers_a_members_own_copy_of_it(
    catalog, engines, nodes, ring, consents, roles, monkeypatch
):
    """A member's own copy under the same name, even of the same code, is another node: its owner is asked."""
    ring.add('row-2', 'user', USER, 'Notes')
    pipeline = _stored(_node('store_2', CUSTOM, 'Notes'))
    _serve_custom(monkeypatch, 1, 'a' * 64, f'=team/{HOME}')

    [use] = _asked(await _sent(_server(), pipeline))['uses']
    subject = ConsentSubject(kind='pipeline', publisher_org_id=ORG, publisher='acme', name='docBrain')
    _grant(consents, ('user', USER), subject, use)
    assert _ran(await _sent(_server(), pipeline))

    _serve_custom(monkeypatch, 1, 'a' * 64, f'=user/{USER}')
    [again] = _asked(await _sent(_server(), pipeline))['uses']
    assert again['granted'] is False


@pytest.mark.asyncio
async def test_consent_is_judged_on_the_connection_the_start_found_not_on_a_second_lookup(
    catalog, engines, nodes, ring, consents, roles
):
    """The name finds the team's connection when the start looks it up; a rename then makes it find the person's own,
    which their own grant covers. The run holds the team's, so the team's admin is asked.
    """
    ring.add('row-team', 'team', HOME, 'Notes')
    ring.add('row-own', 'user', USER, 'Notes-x')
    subject = ConsentSubject(kind='pipeline', publisher_org_id=ORG, publisher='acme', name='docBrain')
    _grant(consents, ('user', USER), subject, {**_use('row-own', 'Notes', CUSTOM), 'node': 'store_2', 'settings': {}})
    named = ring.named

    def rename_after_the_first_lookup(**kwargs):
        found = named(**kwargs)
        # The person renames their own connection to the name the node gives, once the start has looked it up
        ring.drop('row-own')
        ring.add('row-own', 'user', USER, 'Notes')
        return found

    ring.named = rename_after_the_first_lookup
    refusal = await _sent(_server(), _stored(_node('store_2', CUSTOM, 'Notes')))

    assert _uses(_asked(refusal)) == [('store_2', 'Notes', 'team', 'row-team', False, False)]


@pytest.mark.asyncio
async def test_a_revoke_while_a_run_starts_refuses_the_run(catalog, engines, nodes, ring, consents, roles):
    """The grant is revoked after the start's consent check and before its control is registered: the revoke's walk
    finds no control, and the registration refuses the run.
    """
    ring.add('row-1', 'user', USER)
    granted = _grant(consents, ('user', USER), DOC_BRAIN, _use())
    ts = _server()
    limit_of = ts._concurrency_limit_of

    async def revoked_meanwhile(control):
        assert await _revoke(ts, consents, granted) == 0
        return await limit_of(control)

    ts._concurrency_limit_of = revoked_meanwhile
    refusal = await _published(ts, _stored(_node(collection='docs')))

    assert isinstance(refusal, TaskError), f'the run started on a revoked grant: {refusal!r}'
    assert (refusal.code, getattr(refusal, 'reason', None)) == (TaskError.ENGINE_UNAVAILABLE, 'consent revoked')
    assert not ts._task_control.values()


# =============================================================================
# AN APP, AS A WHOLE
# =============================================================================


async def _app_run(publisher: str = PUB, app_id: str = 'pubdev.helper', sent_from: Optional[str] = None) -> Any:
    """
    A person's by-reference run of an app's own pipe, as ``on_execute`` starts it: the origin the start reads
    (``task_origin.run_origin``) from the app pipe the server loaded and the call's mark, then the start. The
    control or the refusal.
    """
    ref = AppPipeRef(app_id=app_id, version=2, path='a.pipe', project_id='docBrain', org_id=publisher)
    marked = {} if sent_from is None else {'sentFrom': sent_from}
    origin = await run_origin(marked, by_reference=ref, own_developer_id='acme', own_org_id=ORG)
    request = {'command': 'execute', 'arguments': {'pipeline': _stored()}}
    ts = _server()

    async def start():
        result = await ts.start_task(
            request,
            MagicMock(),
            client_id=USER,
            user_id=USER,
            team_id=HOME,
            org_id=ORG,
            developer_id=app_id.partition('.')[0],
            owner_account=_person(USER),
            app_id=app_id,
            by_reference=ref,
            sent_from=origin,
        )
        return ts._task_control[result['token']]

    return await _outcome(start())


@pytest.mark.asyncio
async def test_an_apps_packaged_pipeline_asks_for_every_use_the_app_records(
    catalog, engines, nodes, ring, consents, roles, monkeypatch
):
    from ai.modules.task import task_consent

    ring.add('row-1', 'user', USER)
    ring.add('row-2', 'user', USER, 'Notes')
    recorded = [
        {**connection_uses.uses_of(_stored())[0], 'pipe': 'a.pipe'},
        {**connection_uses.uses_of(_stored(_node('store_9', connection='Notes')))[0], 'pipe': 'b.pipe'},
    ]

    async def app_uses(ref):
        assert (ref.app_id, ref.version) == ('pubdev.helper', 2)
        return recorded

    monkeypatch.setattr(task_consent, 'recorded_app_uses', app_uses)

    asked = _asked(await _app_run())
    assert asked['subject'] == {
        'kind': 'app',
        'publisherOrgId': PUB,
        'publisher': 'pubdev',
        'publisherName': 'Pub Analytics',
        'name': 'pubdev.helper',
        'title': 'Helper app',
        'version': 2,
    }
    assert [(use['pipe'], use['node'], use['name'], use['granted']) for use in asked['uses']] == [
        ('a.pipe', 'store_1', 'Docs', False),
        ('b.pipe', 'store_9', 'Notes', False),
    ]


@pytest.mark.asyncio
async def test_an_app_of_the_persons_own_organization_or_the_platform_does_not_ask(
    catalog, engines, nodes, ring, consents, roles, monkeypatch
):
    from ai.modules.task import task_consent

    async def app_uses(ref):
        return [{**connection_uses.uses_of(_stored())[0], 'pipe': 'a.pipe'}]

    monkeypatch.setattr(task_consent, 'recorded_app_uses', app_uses)
    ring.add('row-1', 'user', USER)

    assert _ran(await _app_run(publisher=ORG, app_id='acme.helper'))
    assert _ran(await _app_run(publisher=PLATFORM, app_id='rocketride.helper'))


@pytest.mark.asyncio
async def test_an_outside_apps_pipe_run_from_an_app_of_the_persons_own_organization_asks_for_the_outside_app(
    catalog, engines, nodes, ring, consents, roles, monkeypatch
):
    """An own app runs another organization's packaged pipe by reference: the pipe that runs is the outside app's,
    so the person is asked about that app, not about the own app that sent it.
    """
    from ai.modules.task import task_consent

    async def app_uses(ref):
        return [{**connection_uses.uses_of(_stored())[0], 'pipe': 'a.pipe'}]

    monkeypatch.setattr(task_consent, 'recorded_app_uses', app_uses)
    ring.add('row-1', 'user', USER)

    asked = _asked(await _app_run(sent_from='acme.tool'))

    assert (asked['subject']['kind'], asked['subject']['name'], asked['subject']['publisherOrgId']) == (
        'app',
        'pubdev.helper',
        PUB,
    )
    # An own app's pipe sent from another own app still asks nothing
    assert _ran(await _app_run(publisher=ORG, app_id='acme.helper', sent_from='acme.tool'))


@pytest.mark.asyncio
async def test_an_app_whose_publisher_no_organization_claims_is_refused_with_no_question(
    catalog, engines, nodes, ring, consents, roles, monkeypatch
):
    """No answer can be written for a publisher the server cannot name, so the person is not asked one."""
    from ai.modules.task import task_consent

    async def app_uses(ref):
        return [{**connection_uses.uses_of(_stored())[0], 'pipe': 'a.pipe'}]

    async def unclaimed(namespace):
        return None

    monkeypatch.setattr(task_consent, 'recorded_app_uses', app_uses)
    monkeypatch.setattr(ai.account.account, 'get_org_of_developer_id', unclaimed, raising=False)
    ring.add('row-1', 'user', USER)

    refusal = await _app_run(publisher='', app_id='nobody.helper')

    assert isinstance(refusal, TaskError) and refusal.code == TaskError.AUTH_REQUIRED, refusal
    assert 'consent' not in refusal.wire_fields()
    assert [(m['node'], m['reason']) for m in refusal.missing] == [('store_1', 'admin_consent_needed')]


# =============================================================================
# A REVOKE
# =============================================================================


@pytest.fixture
def rail(nodes, monkeypatch):
    """
    The nodes as a hosted server has them: the engine knows neither STORE nor CUSTOM (it has no node sources), and
    the rail serves each to the request that resolves it (``node_store.resolve_kinds``, then ``node_store.use``), as
    it serves the platform's model nodes.
    """
    known = rocketlib.getServiceDefinition
    schema = node_config.node_schema
    rows = {
        provider: {'definition': known(provider), 'entry': {}, 'schema': schema(provider)}
        for provider in (STORE, CUSTOM)
    }

    async def resolve_kinds(account_info, pipeline, *, strict=True, engine_rows=True):
        named = {component.get('provider') for component in pipeline.get('components') or []}
        return {}, {provider: copy.deepcopy(row) for provider, row in rows.items() if provider in named}

    async def run_requirements(pipeline, nodes):
        return {}

    monkeypatch.setattr(
        rocketlib, 'getServiceDefinition', lambda provider: None if provider in rows else known(provider)
    )
    monkeypatch.setattr(node_config, 'node_schema', node_store.schema)
    monkeypatch.setattr(node_store, 'resolve_kinds', resolve_kinds)
    monkeypatch.setattr(node_store, 'run_requirements', run_requirements)


async def _revoke(ts, consents: _Consents, record: ConsentRecord) -> int:
    """
    Revoke a grant as ``rrext_consent`` ``revoke`` does: the record deleted, then this process's runs walked.

    The walk runs as the revoke request runs, in a context of its own: the nodes the run's start resolved were served
    to that start's request alone.

    Returns:
        The number of runs the walk ended, once each stop it started has run.
    """
    assert consents.revoke(org_id=ORG, record_id=record.id)
    ended = await asyncio.create_task(ts.consent_revoked(Revoked.of(record)), context=contextvars.Context())
    await asyncio.gather(*list(ts._release_tasks))
    return ended


def _stops(engines: List[tuple]) -> List[str]:
    """The reason of each engine stop the test saw."""
    return [reason for _, reason in engines]


#: The agent the revoke tests run: one platform node on "Docs", storing the collection the grants name.
AGENT = _stored(_node(collection='docs'))


@pytest.mark.asyncio
@pytest.mark.parametrize('unknown', ['store', 'node'], ids=['the store fails', "the node's declaration is gone"])
async def test_a_revoke_ends_a_run_it_cannot_decide_for(
    catalog, engines, nodes, rail, ring, consents, roles, monkeypatch, unknown
):
    """The walk cannot judge the run (the consent store fails, or what its node declares cannot be read again): the
    run ends, a revoke errs toward ending.
    """
    ring.add('row-1', 'user', USER)
    granted = _grant(consents, ('user', USER), DOC_BRAIN, _use())
    ts = _server()
    control = await _published(ts, AGENT)
    assert _ran(control)

    if unknown == 'store':

        def unreadable(**_: Any):
            raise ConnectionError('the store is down')

        monkeypatch.setattr(consents, 'covering', unreadable)
    else:
        control.platform_nodes = {}
    assert await _revoke(ts, consents, granted) == 1

    assert _stops(engines) == ['consent revoked']


@pytest.mark.asyncio
async def test_a_revoke_judges_the_spec_a_restart_put_in_place_while_it_judged_the_old_one(
    catalog, engines, nodes, rail, ring, consents, roles, monkeypatch
):
    """A restart replaced the spec while the walk read the old one: the old spec's verdict ends nothing.

    The restart was held to the revoke as it took effect (``TaskServer._spec_revoked``).
    """
    from ai.modules.task import task_server

    ring.add('row-1', 'user', USER)
    granted = _grant(consents, ('user', USER), DOC_BRAIN, _use())
    ts = _server()
    control = await _published(ts, AGENT)
    assert _ran(control)

    async def judged(judged_control, revoked):
        # The old spec rested on the grant; a restart lands while it was read
        judged_control.pipeline = copy.deepcopy(judged_control.pipeline)
        return True

    monkeypatch.setattr(task_server, 'rests_on', judged)
    ended = await _revoke(ts, consents, granted)

    assert (_stops(engines), ended) == ([], 0)


@pytest.mark.asyncio
async def test_a_revoke_ends_a_run_with_no_person_that_rested_on_it(
    catalog, engines, nodes, rail, ring, consents, roles
):
    """A run with no person started on the team admin's grant for its node; revoking the grant ends it."""
    ring.add('row-team', 'team', HOME)
    subject = ConsentSubject(kind='pipeline', publisher_org_id=ORG, publisher='acme', name='acme.docBrain')
    granted = _grant(
        consents, ('team', HOME), subject, {**_use('row-team', provider=CUSTOM), 'node': 'store_1', 'settings': {}}
    )
    ts = _server()
    control = await _unattended(ts, _stored(_node(provider=CUSTOM)))
    assert _ran(control)

    assert await _revoke(ts, consents, granted) == 1

    assert _stops(engines) == ['consent revoked']


def test_the_seam_starts_with_no_consent_store():
    """A server that registers none never asks: the open-source server registers none."""
    assert consent_seam.consent_backend() is None
