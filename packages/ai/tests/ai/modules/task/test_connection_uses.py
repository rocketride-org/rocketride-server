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
What a version uses: read from its pipelines, refused when a node names no connection, checked against a level.

Each node that takes a connection (the start's own decision) is one entry: its id, title, provider, connection
type and label, the name it gives, the scoped settings it stores, and whether it is a platform node. A pipeline in
which such a node names none is refused before it becomes a version. Publishing to a level lists the entries no
connection there or above provides.
"""

from __future__ import annotations

from typing import Any, Dict, List

import pytest
import rocketlib

from ai.common import node_config
from ai.credentials.consent import ConsentRecord, ConsentSubject, set_consent_backend
from ai.credentials.keyring import AccountRef, name_key, set_keyring_backend
from ai.modules.task import connection_uses, task_credentials
from ai.modules.task.connection_uses import (
    app_uses,
    publication_levels,
    recorded_uses,
    unavailable_at,
    unnamed_problems,
    uses_of,
    with_uses,
)
from ai.modules.task.component_checks import publish_problem
from ai.modules.task.task_credentials import CredentialDecl, ScopeField

#: A model node of the platform, one of another namespace, and a database node that takes a connection only when
#: its auth setting asks for one.
MODEL, OUTSIDE, DATABASE = 'rocketride.llm_test', 'acme.llm_test', 'rocketride.db_test'

#: What each service declares of its connection.
DECLS: Dict[str, CredentialDecl] = {
    MODEL: CredentialDecl('anthropic', (ScopeField('model'),)),
    OUTSIDE: CredentialDecl('anthropic', (ScopeField('model'),)),
    DATABASE: CredentialDecl('postgres', when=(('auth', ('password',)),)),
}

#: The services' titles.
TITLES = {MODEL: 'Test model', OUTSIDE: 'Outside model', DATABASE: 'Test database'}

ORG, USER, HOME = 'org-1', 'user-a', 'team-1'


@pytest.fixture
def services(monkeypatch):
    """The three services: their declarations, titles, and configs that resolve as stored."""
    monkeypatch.setattr(task_credentials, 'service_credential', lambda provider: DECLS.get(provider))
    # Any other node (the pipe's webhook) keeps the engine's own definition, as validate and publish read it
    engine = rocketlib.getServiceDefinition
    monkeypatch.setattr(
        rocketlib,
        'getServiceDefinition',
        lambda provider: {'title': TITLES[provider]} if provider in TITLES else engine(provider),
    )

    def unresolved(provider, config):
        raise ValueError('not resolved here')

    monkeypatch.setattr(node_config, 'resolve_node_config', unresolved)
    monkeypatch.setattr(node_config, 'node_schema', lambda provider: None)


def _pipe(*components: Dict[str, Any]) -> Dict[str, Any]:
    """A pipeline of a webhook and ``components``."""
    hook = {'id': 'webhook_1', 'provider': 'rocketride.webhook', 'config': {'mode': 'Source'}}
    return {'schema': 2, 'project_id': 'p', 'source': 'webhook_1', 'components': [hook, *components]}


def test_a_platform_node_naming_a_connection_is_one_entry(services):
    pipeline = _pipe({'id': 'llm_1', 'provider': MODEL, 'config': {'connection': 'Anthropic'}})

    assert uses_of(pipeline) == [
        {
            'node': 'llm_1',
            'title': 'Test model',
            'provider': MODEL,
            'type': 'anthropic',
            'label': task_credentials._type_label('anthropic'),
            'name': 'Anthropic',
            'settings': {},
            'platformNode': True,
        }
    ]


def test_the_components_own_name_is_its_title(services):
    pipeline = _pipe({'id': 'llm_1', 'name': 'Writer', 'provider': MODEL, 'config': {'connection': 'Anthropic'}})

    assert [use['title'] for use in uses_of(pipeline)] == ['Writer']


def test_a_node_whose_declaration_does_not_apply_is_not_listed(services):
    pipeline = _pipe(
        {'id': 'db_open', 'provider': DATABASE, 'config': {'auth': 'none'}},
        {'id': 'db_login', 'provider': DATABASE, 'config': {'auth': 'password', 'connection': 'Sales'}},
    )

    assert [use['node'] for use in uses_of(pipeline)] == ['db_login']


def test_a_node_of_another_namespace_is_no_platform_node(services):
    pipeline = _pipe(
        {'id': 'llm_1', 'provider': MODEL, 'config': {'connection': 'Anthropic'}},
        {'id': 'llm_2', 'provider': OUTSIDE, 'config': {'connection': 'Anthropic'}},
    )

    assert [(use['node'], use['platformNode']) for use in uses_of(pipeline)] == [('llm_1', True), ('llm_2', False)]


def test_a_scoped_setting_carries_the_value_the_pipeline_stores(services):
    pipeline = _pipe(
        {'id': 'llm_1', 'provider': MODEL, 'config': {'connection': 'Anthropic', 'model': 'claude-haiku-4-5'}},
        {'id': 'llm_2', 'provider': MODEL, 'config': {'connection': 'Anthropic', 'temperature': 0.2}},
    )

    assert [use['settings'] for use in uses_of(pipeline)] == [{'model': 'claude-haiku-4-5'}, {}]


def test_a_model_typed_for_the_custom_choice_is_carried_as_typed(services, monkeypatch):
    """What consent shows and keeps is the id the node uses, never the word naming the choice."""
    typed = {
        'name': 'model',
        'path': 'model',
        'type': 'string',
        'enum': {
            'claude-haiku-4-5': {'title': 'Claude Haiku 4.5'},
            'custom': {
                'title': 'Custom model',
                'properties': [
                    {'name': 'customModel', 'path': 'custom.customModel', 'type': 'string', 'required': True}
                ],
            },
        },
    }
    monkeypatch.setattr(node_config, 'node_schema', lambda provider: {'properties': [typed], 'params': []})
    config = {'connection': 'Anthropic', 'model': 'custom', 'customModel': 'my-own-model'}

    [use] = uses_of(_pipe({'id': 'llm_1', 'provider': MODEL, 'config': config}))

    assert use['settings'] == {'model': 'my-own-model'}


def test_a_node_that_names_no_connection_is_listed_with_no_name_and_refused(services):
    pipeline = _pipe(
        {'id': 'llm_1', 'provider': MODEL, 'config': {}},
        {'id': 'llm_2', 'provider': MODEL, 'config': {'connection': '  '}},
        {'id': 'llm_3', 'provider': MODEL, 'config': {'connection': 'Anthropic'}},
    )

    assert [use['name'] for use in uses_of(pipeline)] == [None, None, 'Anthropic']
    assert [problem['id'] for problem in unnamed_problems(pipeline)] == ['llm_1', 'llm_2']
    assert 'Node "llm_1" takes a' in unnamed_problems(pipeline)[0]['message']


def test_publishing_refuses_a_node_that_names_no_connection_naming_it(services):
    # The test services are none of the engine's, so publish refuses each pipe for them too: what is checked is
    # whether the refusal names the node that names no connection
    named = publish_problem(_pipe({'id': 'llm_1', 'provider': MODEL, 'config': {'connection': 'Anthropic'}}))
    unnamed = publish_problem(_pipe({'id': 'llm_1', 'provider': MODEL, 'config': {}}))

    assert 'takes a' not in str(named)
    assert unnamed is not None and 'Node "llm_1" takes a' in unnamed and 'names none' in unnamed


def test_an_app_records_every_pipeline_with_its_file(services):
    first = _pipe({'id': 'llm_1', 'provider': MODEL, 'config': {'connection': 'Anthropic'}})
    second = _pipe({'id': 'db_1', 'provider': DATABASE, 'config': {'auth': 'password', 'connection': 'Sales'}})

    uses = app_uses([('pipelines/a.pipe', first), ('shared/b.pipe', second)])

    assert [(use['pipe'], use['node'], use['type']) for use in uses] == [
        ('pipelines/a.pipe', 'llm_1', 'anthropic'),
        ('shared/b.pipe', 'db_1', 'postgres'),
    ]


def test_a_version_without_a_record_is_not_recorded_never_uses_nothing():
    assert recorded_uses({'metadata': {'manifest': {}}}) is None
    assert recorded_uses({'metadata': {'uses': []}}) == []
    assert with_uses({'version': 1}, {'metadata': {}}) == {'version': 1}
    assert with_uses({'version': 1}, {'metadata': {'uses': [{'node': 'a'}]}}) == {
        'version': 1,
        'uses': [{'node': 'a'}],
    }


# =============================================================================
# THE LEVELS OF A PUBLICATION, AND WHAT NOBODY THERE HAS
# =============================================================================


def test_each_audience_reads_its_own_level_and_those_above_it():
    assert publication_levels('=team/team-2', org_id=ORG) == (('team', 'team-2'), ('org', ORG))
    assert publication_levels(f'=org/{ORG}', org_id=ORG) == (('org', ORG),)
    assert publication_levels('@public', org_id=ORG) == (('org', ORG),)
    assert publication_levels(f'=user/{USER}', org_id=ORG, user_id=USER, home_team=HOME) == (
        ('user', USER),
        ('team', HOME),
        ('org', ORG),
    )


class _Ring:
    """A keyring holding connections by owner; ``named`` finds a name at the first level that holds one."""

    def __init__(self) -> None:
        self.rows: List[tuple] = []
        self.asked: List[list] = []

    def add(self, scope: str, owner: str, name: str = 'Anthropic', status: str = 'active') -> None:
        self.rows.append((AccountRef(f'{scope}-{owner}', scope, 'anthropic', name, '', {}, {}, status=status), owner))

    def named(self, *, org_id, levels, provider, name):
        self.asked.append(list(levels))
        for kind, owner in levels:
            for ref, held_by in self.rows:
                if (ref.scope, held_by, ref.provider) == (kind, owner, provider) and name_key(ref.name) == name_key(
                    name
                ):
                    return ref
        return None


@pytest.fixture
def ring():
    """The registered keyring; removed after."""
    backend = _Ring()
    set_keyring_backend(backend)
    yield backend
    set_keyring_backend(None)


#: A version that uses one Anthropic connection named "Anthropic".
USES = [{'node': 'llm_1', 'type': 'anthropic', 'name': 'Anthropic', 'settings': {}, 'platformNode': True}]

#: The agent a publication's uses are judged for.
SUBJECT = ConsentSubject(kind='pipeline', publisher_org_id=ORG, publisher='acme', name='acme.docs')

#: What a publication is judged for: its agent, and the publisher whose levels serve its nodes.
_FOR: Dict[str, Any] = {'subject': SUBJECT, 'account_info': None}


def _lacking(reason: str) -> List[Dict[str, Any]]:
    """The version's one use, as ``unavailable`` lists it with the reason the start would give."""
    return [{**USES[0], 'reason': reason}]


@pytest.mark.asyncio
async def test_a_team_publication_lacks_what_only_the_publisher_has(ring):
    ring.add('user', USER)
    levels = publication_levels('=team/team-2', org_id=ORG)

    assert await unavailable_at(USES, org_id=ORG, levels=levels, **_FOR) == _lacking('name_not_found')
    # The publisher's own level was never read: a team's people do not have it
    assert ring.asked == [[('team', 'team-2'), ('org', ORG)]]


@pytest.mark.asyncio
@pytest.mark.parametrize(('scope', 'owner'), [('team', 'team-2'), ('org', ORG)])
async def test_a_team_publication_lacks_nothing_the_team_or_the_workspace_has(ring, scope, owner):
    ring.add(scope, owner, name='anthropic')

    assert await unavailable_at(USES, org_id=ORG, levels=publication_levels('=team/team-2', org_id=ORG), **_FOR) == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('status', 'reason'), [('disabled', 'connection_disabled'), ('auth_required', 'sign_in_needed')]
)
async def test_a_disabled_or_signed_out_connection_provides_nothing_and_says_why(ring, status, reason):
    ring.add('org', ORG, status=status)

    levels = publication_levels('@public', org_id=ORG)
    assert await unavailable_at(USES, org_id=ORG, levels=levels, **_FOR) == _lacking(reason)


@pytest.mark.asyncio
async def test_a_use_that_names_no_connection_is_lacking_for_that_reason(ring):
    unnamed = [{**USES[0], 'name': None}]

    assert await unavailable_at(unnamed, org_id=ORG, levels=(('org', ORG),), **_FOR) == [
        {**unnamed[0], 'reason': 'no_connection_name'}
    ]
    # Nothing is looked up for it
    assert ring.asked == []


#: A version's use of a node that is not a platform node, on the team's connection.
CUSTOM_USES = [{**USES[0], 'node': 'llm_2', 'provider': 'acme.llm', 'platformNode': False}]


class _Consents:
    """A consent store holding granted records; ``covering`` answers an owner's records for one subject."""

    def __init__(self, *records: ConsentRecord) -> None:
        self.records = list(records)

    def covering(self, *, org_id, owners, publisher_org_id, subject_kind, subject_name):
        return [
            record
            for record in self.records
            if (record.owner_kind, record.owner_id) in set(owners)
            and record.publisher_org_id == publisher_org_id
            and (record.subject_kind, record.subject_name) == (subject_kind, subject_name)
        ]


def _team_grant(node_level: str) -> ConsentRecord:
    """The team admin's grant of the team's connection to ``acme.llm`` from one level, for :data:`SUBJECT`."""
    use = {
        'type': 'anthropic',
        'name': 'anthropic',
        'connectionId': 'team-team-2',
        'settings': {},
        'provider': 'acme.llm',
        'platformNode': False,
        'nodeLevel': node_level,
    }
    return ConsentRecord(
        id='consent-1',
        org_id=ORG,
        owner_kind='team',
        owner_id='team-2',
        subject_kind='pipeline',
        publisher_org_id=ORG,
        publisher='acme',
        subject_name='acme.docs',
        version=1,
        grants=(use,),
    )


@pytest.fixture
def served(monkeypatch):
    """The node store serves ``acme.llm`` from the team's level."""
    from ai.modules.task import node_store

    async def resolve_kinds(account_info, pipeline, *, strict=True, engine_rows=True):
        row = {'nodeId': 'acme.llm', 'version': 3, 'sha256': 'c' * 64, 'orgId': ORG, 'artifactPath': 'p'}
        return {'acme.llm': {**row, 'audience': '=team/team-2'}}, {}

    monkeypatch.setattr(node_store, 'resolve_kinds', resolve_kinds)


async def _unavailable(uses, store) -> Any:
    """What a team publication of :data:`SUBJECT` lacks, with ``store`` registered as the consent store."""
    levels = publication_levels('=team/team-2', org_id=ORG)
    set_consent_backend(store)
    try:
        return await unavailable_at(uses, org_id=ORG, levels=levels, subject=SUBJECT, account_info=object())
    finally:
        set_consent_backend(None)


@pytest.mark.asyncio
async def test_a_node_that_is_not_a_platform_node_waits_for_an_admins_consent_before_a_run_with_no_person(ring, served):
    """The level provides the connection, but a run with no person hands it to a node that is not a platform node
    only once its owner allowed that node for the agent: the publisher learns it at publish.
    """
    ring.add('team', 'team-2', name='anthropic')

    assert await _unavailable([*USES, *CUSTOM_USES], _Consents()) == [
        {**CUSTOM_USES[0], 'reason': 'admin_consent_needed'}
    ]
    # A server that keeps no consents never asks, so nothing waits
    assert await _unavailable([*USES, *CUSTOM_USES], None) == []


@pytest.mark.asyncio
async def test_publish_says_nothing_waits_for_a_use_an_existing_grant_already_covers(ring, served):
    """The team's admin already allowed the team's node for this agent: a run with no person starts, so nothing
    is said to wait. A grant for the node from another level covers nothing, so the use still waits.
    """
    ring.add('team', 'team-2', name='anthropic')

    assert await _unavailable(CUSTOM_USES, _Consents(_team_grant('=team/team-2'))) == []
    assert await _unavailable(CUSTOM_USES, _Consents(_team_grant('=user/user-a'))) == [
        {**CUSTOM_USES[0], 'reason': 'admin_consent_needed'}
    ]


@pytest.mark.asyncio
async def test_nothing_is_said_of_a_version_that_records_nothing(ring):
    assert await unavailable_at(None, org_id=ORG, levels=(('org', ORG),), **_FOR) is None
    assert ring.asked == []


def test_the_module_names_one_key_for_the_record():
    assert connection_uses.USES_KEY == 'uses'
