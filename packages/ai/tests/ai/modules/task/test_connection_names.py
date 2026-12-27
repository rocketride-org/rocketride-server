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
A node names its connection; the name is looked up for whoever runs.

A node whose service declares ``credentials`` names its connection at the root of its config
(``"connection": "Docs"``). A person's run looks the name up as theirs, then their home team's, then their
organization's; a run with no person starts at the level its publication is on. The first connection of that
name is the one: a disabled or signed-out one, or one that does not allow what the node needs, refuses the run
and never falls through. The same lookup answers a start, a validation and another caller's fetch.
"""

from __future__ import annotations

import asyncio
import copy
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Tuple
from unittest.mock import MagicMock

import pytest
import rocketlib

from ai.common import node_config
from ai.credentials.keyring import AccountRef, KeyringOff, name_key, set_keyring_backend
from ai.modules.task import task_credentials
from ai.modules.task.commands import cmd_misc
from ai.modules.task.commands.cmd_misc import MiscCommands
from ai.modules.task.component_checks import publish_problem
from ai.modules.task.task_control import DeploymentRef
from ai.modules.task.task_credentials import resolve_credentials
from ai.modules.task.types import TaskError

from . import test_node_credentials as fetching
from . import test_task_engine_sharing as sharing
from .test_task_engine_sharing import _caller, _pipeline, _publish, _server

catalog = sharing.catalog
engines = sharing.engines
deployments = sharing.deployments
serving = sharing.serving

#: A vector store whose service declares a qdrant credential, its collection a setting a connection narrows.
STORE = 'rocketride.store_names'

#: Its credentials block: the collection, a scoped setting.
BLOCK = {'type': 'qdrant', 'scopes': [{'field': 'collection', 'segment': True}]}

#: Its engine-resolved schema.
SCHEMA = {'properties': [{'name': 'collection', 'path': 'collection', 'type': 'string', 'default': 'docs'}]}

#: What the tests' connections allow, unless a case narrows one.
ALLOWED = {'collection': ['docs']}

#: What a narrowed connection allows: another collection, never the node's "docs".
NARROW = {'collection': ['other']}

#: The org, the person, their home team and another team.
ORG, USER, HOME, OTHER_TEAM = 'org-1', 'user-a', 'team-1', 'team-2'


def _row(
    row_id: str, scope: str, name: str = 'Docs', *, status: str = 'active', scopes=ALLOWED, **fields
) -> AccountRef:
    """One connection of the qdrant type."""
    return AccountRef(
        row_id, scope, 'qdrant', name, '', {'url': 'https://q.example.com', **fields}, scopes, status=status
    )


class _Ring:
    """
    A keyring: connections by owner, every call recorded by name.

    ``named`` finds a name at the first level that holds one, whatever its status, as the protocol says; ``get``
    answers active connections only.
    """

    def __init__(self) -> None:
        self.rows: List[Tuple[AccountRef, str, str]] = []
        self.calls: List[Tuple[str, Dict[str, Any]]] = []

    def add(self, ref: AccountRef, owner: str, org: str = ORG) -> AccountRef:
        self.rows.append((ref, owner, org))
        return ref

    def named(self, *, org_id, levels, provider, name):
        self.calls.append(('named', {'org_id': org_id, 'levels': list(levels), 'provider': provider, 'name': name}))
        for kind, owner in levels:
            for ref, held_by, org in self.rows:
                if (ref.scope, held_by, org) == (kind, owner, org_id) and ref.provider == provider:
                    if name_key(ref.name) == name_key(name):
                        return ref
        return None

    def get(self, row_id):
        self.calls.append(('get', {'row_id': row_id}))
        return next((ref for ref, _, _ in self.rows if ref.row_id == row_id and ref.status == 'active'), None)

    def connection_id(self, row_id):
        return f'{row_id:0>32}'[-32:]

    def secret(self, row_id):
        return '{"apikey": "key-of-' + row_id + '"}'

    def __getattr__(self, method):
        # Any other call is recorded by its name and answers nothing, so a case can say none was made
        if method.startswith('__'):
            raise AttributeError(method)

        def call(**arguments):
            self.calls.append((method, arguments))

        return call

    def called(self) -> List[str]:
        """The names of every call made, in order."""
        return [name for name, _ in self.calls]

    def levels_asked(self) -> List[List[Tuple[str, str]]]:
        """The levels of every ``named`` call, in order."""
        return [arguments['levels'] for name, arguments in self.calls if name == 'named']


@pytest.fixture
def stores(catalog, monkeypatch):
    """STORE beside the small catalog's nodes: its defaults, its credentials block and its schema."""
    monkeypatch.setitem(sharing.DEFAULTS, STORE, {'collection': 'docs'})
    monkeypatch.setitem(sharing.PATHS, STORE, 'nodes.store_names')
    monkeypatch.setitem(sharing.CLASSES, STORE, ['store'])
    base = rocketlib.getServiceDefinition

    def definition(provider):
        declared = base(provider)
        if provider == STORE:
            declared.update({'credentials': copy.deepcopy(BLOCK), 'properties': ['vector.collection']})
        return declared

    monkeypatch.setattr(rocketlib, 'getServiceDefinition', definition)
    monkeypatch.setattr(
        node_config, 'node_schema', lambda provider: copy.deepcopy(SCHEMA) if provider == STORE else None
    )


@pytest.fixture
def ring():
    """The registered keyring; removed after."""
    backend = _Ring()
    set_keyring_backend(backend)
    yield backend
    set_keyring_backend(None)


def _node(node_id: str = 'store_1', **config: Any) -> Dict[str, Any]:
    """A STORE component reading the webhook's questions."""
    return {'id': node_id, 'provider': STORE, 'config': config, 'input': [{'lane': 'questions', 'from': 'webhook_1'}]}


def _stored(*nodes: Dict[str, Any], project_id: str = 'docBrain') -> Dict[str, Any]:
    """The webhook -> prompt pipeline with STORE nodes beside the prompt (one naming "Docs" by default)."""
    pipeline = _pipeline(project_id=project_id)
    pipeline['components'].extend(nodes or [_node(connection='Docs')])
    return pipeline


async def _outcome(call) -> Any:
    """What ``call`` answered, or what it raised."""
    try:
        return await call
    except Exception as raised:
        return raised


async def _start(ts, pipeline, *, user: str = USER, org: str = ORG, told: Any = 'self') -> Any:
    """A sent run of ``user``, refused to their own session unless ``told`` names another; the control or the error."""
    request = {'command': 'execute', 'arguments': {'pipeline': copy.deepcopy(pipeline)}}
    session = _caller(user, org=org) if told == 'self' else told

    async def start():
        result = await ts.start_task(
            request,
            MagicMock(),
            client_id=user,
            user_id=user,
            team_id=HOME,
            org_id=org,
            developer_id='acme',
            owner_account=session,
        )
        return ts._task_control[result['token']]

    return await _outcome(start())


async def _unattended(ts, pipeline, audience: str, *, user: str = '', team: str = '', stamp: str = '') -> Any:
    """A publication's run with no person (a schedule's), as the trusted dispatch starts one; the control or the error."""
    request = {'command': 'execute', 'arguments': {'pipeline': copy.deepcopy(pipeline)}}
    kind = audience.split('/', 1)[0].lstrip('=')
    owner_kind = {'user': 'user', 'team': 'team', 'org': 'org'}[kind]

    async def start():
        result = await ts.start_task(
            request,
            MagicMock(),
            client_id=user,
            user_id=user,
            team_id=team or stamp,
            org_id=ORG,
            owner_kind=owner_kind,
            developer_id='acme',
            deployment=DeploymentRef(org_id=ORG, team_id=audience, project_id='docBrain'),
            rung={'user': 'me', 'team': 'team', 'org': 'org'}[kind],
            caller_id='',
            env_team=stamp or team,
        )
        return ts._task_control[result['token']]

    return await _outcome(start())


def _missing(refusal: Any) -> List[Tuple[Any, ...]]:
    """
    Each ``missing`` entry of a refusal as ``(node, reason, name, level)``; [] for anything else.

    Every entry carries the type's label and its own bare sentence (``text``), which names no node: a client
    prints it after the node's id. The message wraps each one.
    """
    entries = getattr(refusal, 'missing', None) or []
    for entry in entries:
        assert entry.get('label') == 'Qdrant', entry
        text = entry.get('text')
        assert isinstance(text, str) and text and entry['node'] not in text and not text.startswith('"'), entry
        assert f'"{entry["node"]}" ({entry["type"]}: {text})' in str(refusal)
    return [(entry.get('node'), entry.get('reason'), entry.get('name'), entry.get('level')) for entry in entries]


def _row_of(control: Any, node_id: str = 'store_1') -> Optional[str]:
    """The connection a started control's node runs on, or None when the start was refused."""
    credentials = getattr(control, 'credentials', None) or {}
    return credentials[node_id].account.row_id if node_id in credentials else None


# =============================================================================
# THE REFUSAL'S REASONS
# =============================================================================


@pytest.mark.asyncio
async def test_a_node_that_names_no_connection_is_refused_by_its_own_code(catalog, engines, stores, ring):
    ring.add(_row('row-1', 'user'), USER)

    refusal = await _start(_server(), _stored(_node()))

    assert _missing(refusal) == [('store_1', 'no_connection_name', None, None)]
    assert refusal.missing[0]['text'] == 'has no connection yet: pick one in its settings, or add one'


@pytest.mark.asyncio
async def test_a_name_no_level_holds_is_refused_naming_the_name(catalog, engines, stores, ring):
    ring.add(_row('row-1', 'user', 'Work'), USER)

    refusal = await _start(_server(), _stored(_node(connection='Docs')))

    assert _missing(refusal) == [('store_1', 'name_not_found', 'Docs', None)]
    assert refusal.missing[0]['text'] == 'no Qdrant connection called "Docs" is available to you'


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'status, reason, said',
    [
        ('disabled', 'connection_disabled', 'Docs (yours) is disabled'),
        ('auth_required', 'sign_in_needed', 'Docs (yours) needs signing in again'),
    ],
)
async def test_a_connection_that_is_not_active_is_refused_by_its_own_code(
    catalog, engines, stores, ring, status, reason, said
):
    ring.add(_row('row-1', 'user', status=status), USER)

    refusal = await _start(_server(), _stored())

    assert _missing(refusal) == [('store_1', reason, 'Docs', 'user')]
    assert refusal.missing[0]['text'] == said
    assert refusal.missing[0].get('credentialId') == 'row-1'


@pytest.mark.asyncio
async def test_a_connection_that_does_not_allow_what_the_node_needs_is_not_allowed(catalog, engines, stores, ring):
    ring.add(_row('row-1', 'user', scopes=NARROW), USER)

    refusal = await _start(_server(), _stored())

    assert _missing(refusal) == [('store_1', 'not_allowed', 'Docs', 'user')]
    assert refusal.missing[0]['scopes'] == [{'field': 'collection', 'value': 'docs'}]
    assert refusal.missing[0]['text'] == 'Docs (yours) does not allow collection docs'


@pytest.mark.asyncio
async def test_a_connection_for_another_value_is_a_mismatch(catalog, engines, stores, ring, monkeypatch):
    monkeypatch.setitem(BLOCK, 'matches', {'url': 'collection'})
    ring.add(_row('row-1', 'user'), USER)

    refusal = await _start(_server(), _stored(_node(connection='Docs', collection='docs')))

    assert _missing(refusal) == [('store_1', 'connection_mismatch', 'Docs', 'user')]
    assert refusal.missing[0]['text'] == 'Docs (yours) is for the url "https://q.example.com", not "docs"'


@pytest.mark.asyncio
async def test_a_server_with_no_keyring_says_so(catalog, engines, stores):
    set_keyring_backend(None)

    refusal = await _start(_server(), _stored())

    assert _missing(refusal) == [('store_1', 'no_keyring', 'Docs', None)]


@pytest.mark.asyncio
async def test_a_keyring_that_is_switched_off_says_so_and_never_that_the_name_was_not_found(
    catalog, engines, stores, ring, monkeypatch
):
    def off(**arguments):
        raise KeyringOff('credentials are off: no master key')

    monkeypatch.setattr(ring, 'named', off)

    refusal = await _start(_server(), _stored())

    assert _missing(refusal) == [('store_1', 'no_keyring', 'Docs', None)]
    assert 'master key' not in str(refusal)


@pytest.mark.asyncio
async def test_another_persons_run_is_unavailable_whatever_their_lookup_found(catalog, engines, stores, ring):
    ring.add(_row('row-1', 'user'), USER)
    control = await _start(ts := _server(), _stored())
    assert _row_of(control) == 'row-1'
    ring.rows.clear()

    refusal = await _outcome(resolve_credentials(control, _caller('user-b')))

    assert _missing(refusal) == [('store_1', 'unavailable', 'Docs', None)]
    assert 'credentialId' not in refusal.missing[0] and 'scopes' not in refusal.missing[0]
    assert ts is not None


@pytest.mark.asyncio
async def test_the_refusal_carries_no_pipeline_key_and_points_at_the_connections_page(
    catalog, engines, stores, ring, monkeypatch
):
    monkeypatch.setenv('RR_APP_URL', 'https://app.example.com')

    refusal = await _start(_server(), _stored())

    fields = refusal.wire_fields() if isinstance(refusal, TaskError) else {}
    assert 'missing' in fields and 'pipelineKey' not in fields
    assert fields.get('authUrl', '').endswith('settings=agent-connections%3Aagents')


# =============================================================================
# THE LOOKUP: FIRST LEVEL WINS, NO FALL-THROUGH, NAMES IGNORE CASE
# =============================================================================


@pytest.mark.asyncio
async def test_the_first_level_that_holds_the_name_wins(catalog, engines, stores, ring):
    ring.add(_row('row-org', 'org'), ORG)
    ring.add(_row('row-team', 'team'), HOME)
    ring.add(_row('row-other', 'user', 'Other'), USER)
    ring.add(_row('row-mine', 'user'), USER)

    control = await _start(_server(), _stored())

    assert _row_of(control) == 'row-mine'
    assert ring.levels_asked() == [[('user', USER), ('team', HOME), ('org', ORG)]]


@pytest.mark.asyncio
async def test_a_disabled_connection_of_mine_refuses_although_my_team_has_an_active_one(catalog, engines, stores, ring):
    ring.add(_row('row-team', 'team'), HOME)
    ring.add(_row('row-mine', 'user', status='disabled'), USER)

    refusal = await _start(_server(), _stored())

    assert _missing(refusal) == [('store_1', 'connection_disabled', 'Docs', 'user')]


@pytest.mark.asyncio
async def test_a_connection_of_mine_that_does_not_allow_enough_refuses_although_my_teams_would(
    catalog, engines, stores, ring
):
    ring.add(_row('row-team', 'team'), HOME)
    ring.add(_row('row-mine', 'user', scopes=NARROW), USER)

    refusal = await _start(_server(), _stored())

    assert _missing(refusal) == [('store_1', 'not_allowed', 'Docs', 'user')]


@pytest.mark.asyncio
async def test_names_compare_without_regard_to_case(catalog, engines, stores, ring):
    ring.add(_row('row-other', 'user', 'Work'), USER)
    ring.add(_row('row-docs', 'user', 'Sales DB'), USER)

    control = await _start(_server(), _stored(_node(connection='sales db')))

    assert _row_of(control) == 'row-docs'


@pytest.mark.asyncio
async def test_a_name_the_name_rule_refuses_is_a_name_nothing_has(catalog, engines, stores, ring):
    ring.add(_row('row-1', 'user'), USER)

    refusal = await _start(_server(), _stored(_node(connection='Docs/../x')))

    assert _missing(refusal) == [('store_1', 'name_not_found', 'Docs/../x', None)]
    assert 'named' not in ring.called()


# =============================================================================
# WHOSE LEVELS: A RUN WITH NO PERSON, ANOTHER ORGANIZATION, ANOTHER CALLER
# =============================================================================


@pytest.mark.asyncio
async def test_a_team_publications_run_with_no_person_never_reads_a_persons_connection(catalog, engines, stores, ring):
    ring.add(_row('row-person', 'user'), USER)
    ring.add(_row('row-team', 'team'), OTHER_TEAM)

    control = await _unattended(_server(), _stored(), f'=team/{OTHER_TEAM}', team=OTHER_TEAM)

    assert _row_of(control) == 'row-team'
    assert ring.levels_asked() == [[('team', OTHER_TEAM), ('org', ORG)]]


@pytest.mark.asyncio
async def test_an_org_publications_run_with_no_person_reads_the_organizations_alone(catalog, engines, stores, ring):
    ring.add(_row('row-org', 'org'), ORG)

    control = await _unattended(_server(), _stored(), f'=org/{ORG}')

    assert _row_of(control) == 'row-org'
    assert ring.levels_asked() == [[('org', ORG)]]


@pytest.mark.asyncio
async def test_a_person_of_another_organization_calling_a_public_publication_gets_their_own(
    catalog, engines, stores, ring
):
    ring.add(_row('row-ours', 'org'), ORG)
    ring.add(_row('row-their-other', 'user', 'Other'), 'user-b', org='org-b')
    ring.add(_row('row-theirs', 'user'), 'user-b', org='org-b')

    control = await _outcome(_publish(_server(), _stored(), user='user-b', rung='public', org='org-b'))

    assert _row_of(control) == 'row-theirs'
    assert [arguments['org_id'] for name, arguments in ring.calls if name == 'named'] == ['org-b']


def _home_team(deployments: Any, monkeypatch: Any, home: str) -> None:
    """The account answers ``home`` as USER's home team in ORG now, '' for anyone else."""

    async def member_home_team(org_id, user_id):
        return home if (org_id, user_id) == (ORG, USER) else ''

    monkeypatch.setattr(deployments, 'member_home_team', member_home_team, raising=False)


@pytest.mark.asyncio
async def test_a_personal_publications_run_with_no_person_uses_its_publishers_levels(
    catalog, engines, stores, ring, deployments, monkeypatch
):
    _home_team(deployments, monkeypatch, HOME)
    ring.add(_row('row-team', 'team'), HOME)
    ring.add(_row('row-mine', 'user'), USER)

    control = await _unattended(_server(), _stored(), f'=user/{USER}', user=USER, stamp=HOME)

    assert _row_of(control) == 'row-mine'
    assert ring.levels_asked() == [[('user', USER), ('team', HOME), ('org', ORG)]]


@pytest.mark.asyncio
async def test_a_personal_publications_run_with_no_person_reads_the_publishers_home_team_now(
    catalog, engines, stores, ring, deployments, monkeypatch
):
    """The publisher made another team their home team since publishing, and is still in both: the run reads the
    home team they have now, never the team stamped on the publication.
    """

    async def person_teams(org_id, user_id):
        teams = [
            {'id': HOME, 'name': 'Home', 'permissions': []},
            {'id': OTHER_TEAM, 'name': 'Other', 'permissions': []},
        ]
        return teams if (org_id, user_id) == (ORG, USER) else []

    monkeypatch.setattr(deployments, 'person_teams', person_teams, raising=False)
    _home_team(deployments, monkeypatch, OTHER_TEAM)
    ring.add(_row('row-stamped', 'team'), HOME)
    ring.add(_row('row-home-now', 'team'), OTHER_TEAM)

    control = await _unattended(_server(), _stored(), f'=user/{USER}', user=USER, stamp=HOME)

    assert ring.levels_asked() == [[('user', USER), ('team', OTHER_TEAM), ('org', ORG)]]
    assert _row_of(control) == 'row-home-now'


def _departed(deployments: Any, monkeypatch: Any) -> List[Tuple[str, str]]:
    """The account answers that nobody is a member of any organization; the pairs it was asked, in order."""
    asked: List[Tuple[str, str]] = []

    async def is_org_member(org_id, user_id):
        asked.append((org_id, user_id))
        return False

    monkeypatch.setattr(deployments, 'is_org_member', is_org_member, raising=False)
    return asked


@pytest.mark.asyncio
async def test_a_departed_publishers_personal_schedule_is_refused(
    catalog, engines, stores, ring, deployments, monkeypatch
):
    asked = _departed(deployments, monkeypatch)
    ring.add(_row('row-mine', 'user'), USER)

    refusal = await _unattended(_server(), _stored(), f'=user/{USER}', user=USER, stamp=HOME)

    assert getattr(refusal, 'code', None) == TaskError.AUTH_REQUIRED
    assert getattr(refusal, 'reason', None) == 'publisher_left'
    assert getattr(refusal, 'missing', None) == []
    assert asked == [(ORG, USER)]
    assert 'named' not in ring.called()


@pytest.mark.asyncio
async def test_a_departed_publishers_personal_schedule_is_refused_although_no_node_takes_a_connection(
    catalog, engines, ring, deployments, monkeypatch
):
    asked = _departed(deployments, monkeypatch)

    refusal = await _unattended(_server(), _pipeline(), f'=user/{USER}', user=USER, stamp=HOME)

    assert getattr(refusal, 'code', None) == TaskError.AUTH_REQUIRED
    assert getattr(refusal, 'reason', None) == 'publisher_left'
    assert getattr(refusal, 'missing', None) == []
    assert asked == [(ORG, USER)]


@pytest.mark.asyncio
async def test_a_team_publications_schedule_never_asks_whether_a_person_is_a_member(
    catalog, engines, ring, deployments, monkeypatch
):
    asked = _departed(deployments, monkeypatch)

    control = await _unattended(_server(), _pipeline(), f'=team/{OTHER_TEAM}', team=OTHER_TEAM)

    assert not isinstance(control, Exception), control
    assert asked == []


@pytest.mark.asyncio
async def test_a_publisher_in_no_team_who_is_no_admin_still_runs_their_personal_schedule(
    catalog, engines, stores, ring, deployments, monkeypatch
):
    async def is_org_member(org_id, user_id):
        return (org_id, user_id) == (ORG, USER)

    _home_team(deployments, monkeypatch, '')
    monkeypatch.setattr(deployments, 'is_org_member', is_org_member, raising=False)
    ring.add(_row('row-mine', 'user'), USER)

    control = await _unattended(_server(), _stored(), f'=user/{USER}', user=USER, stamp=HOME)

    assert not isinstance(control, Exception), control
    assert _row_of(control) == 'row-mine'
    assert ring.levels_asked() == [[('user', USER), ('org', ORG)]]


@pytest.mark.asyncio
async def test_another_caller_on_a_running_control_gets_their_own_connection(ring, monkeypatch):
    monkeypatch.setattr(
        task_credentials,
        'node_credential',
        lambda provider, stored: task_credentials.CredentialDecl('qdrant', ()),
    )
    ring.add(_row('row-a', 'user'), USER)
    ring.add(_row('row-b-other', 'user', 'Other'), 'user-b')
    ring.add(_row('row-b', 'user'), 'user-b')
    control = fetching._control('row-a')
    control.config = [{'connection': 'Docs'}]
    control.env_team = HOME
    engine = fetching._bound(control, fetching._caller('user-b', teams=('team-b',)))

    body = await _outcome(fetching._fetch(engine, 'cid-1'))

    assert getattr(body, 'get', lambda _: None)('fields', {}).get('apikey') == 'key-of-row-b'
    assert ring.levels_asked() == [[('user', 'user-b'), ('team', 'team-b'), ('org', ORG)]]


# =============================================================================
# THE CONNECTION KEY: NEVER A PARAMETER, NEVER ON A NODE THAT TAKES NONE
# =============================================================================


def test_no_parameter_can_target_the_connection_key(monkeypatch):
    from ai.common.parameters import validate_parameters

    monkeypatch.setattr(
        node_config,
        'resolve_node_config',
        lambda provider, config: rocketlib.resolveConfig(copy.deepcopy(SCHEMA), copy.deepcopy(config or {})),
    )
    pipeline = {
        'schema': 2,
        'components': [{'id': 'store_1', 'provider': STORE, 'config': {'connection': 'Docs'}}],
        'parameters': {'which': 'store_1.connection'},
    }

    errors = validate_parameters(pipeline)

    assert [error['id'] for error in errors] == ['store_1']
    assert "has no config key 'connection'" in errors[0]['message']


@pytest.mark.asyncio
async def test_a_connection_on_a_node_that_takes_none_is_refused_as_an_unknown_key(catalog, engines, stores, ring):
    pipeline = _stored()
    pipeline['components'][1]['config'] = {'connection': 'Docs'}

    refusal = await _start(_server(), pipeline)

    assert getattr(refusal, 'code', None) == TaskError.INVALID_ARGUMENT
    assert 'prompt_1' in str(refusal) and 'unknown config key "connection"' in str(refusal)


def test_publishing_refuses_a_connection_on_a_node_that_takes_none_in_the_starts_words(catalog):
    pipeline = _pipeline()
    pipeline['components'][1]['config'] = {'connection': 'Docs'}

    problem = publish_problem(pipeline)

    assert problem is not None and task_credentials.stray_connection('prompt_1', {'connection': 'Docs'}) in problem


@pytest.mark.asyncio
async def test_a_connection_that_is_not_text_is_refused(catalog, engines, stores, ring):
    refusal = await _start(_server(), _stored(_node(connection={'name': 'Docs'})))

    assert getattr(refusal, 'code', None) == TaskError.INVALID_ARGUMENT and 'store_1' in str(refusal)


# =============================================================================
# THE START REPLY
# =============================================================================


@pytest.mark.asyncio
async def test_the_start_reply_names_each_nodes_connection_by_id_name_and_level(catalog, engines, stores, ring):
    ring.add(_row('row-team', 'team', 'Team docs'), HOME)
    ts = _server()
    request = {'command': 'execute', 'arguments': {'pipeline': _stored(_node(connection='team DOCS'))}}

    reply = await ts.start_task(
        request,
        MagicMock(),
        client_id=USER,
        user_id=USER,
        team_id=HOME,
        org_id=ORG,
        developer_id='acme',
        owner_account=_caller(USER),
    )

    assert reply.get('credentials') == {'store_1': {'id': 'row-team', 'name': 'Team docs', 'level': 'team'}}


@pytest.mark.asyncio
async def test_the_start_reply_names_no_connection_to_a_key_that_may_not_list_them(catalog, engines, stores, ring):
    """A key whose endpoints scope may not send rrext_credentials is told no connection id or name, as a refusal
    tells it none (``levels_seen``); the run starts as before.
    """
    ring.add(_row('row-team', 'team', 'Team docs'), HOME)
    ts = _server()
    request = {'command': 'execute', 'arguments': {'pipeline': _stored(_node(connection='team DOCS'))}}

    reply = await ts.start_task(
        request,
        MagicMock(),
        client_id=USER,
        user_id=USER,
        team_id=HOME,
        org_id=ORG,
        developer_id='acme',
        owner_account=_caller(USER, endpoints=['docBrain']),
    )

    assert reply.get('token') and ts._task_control[reply['token']] is not None
    assert 'credentials' not in reply


# =============================================================================
# A RUN WHOSE CONNECTION GOES
# =============================================================================


async def _reply(ts, pipeline, *, isolated: bool) -> Dict[str, Any]:
    """The start reply of user-a's sent run: on an engine of their own when ``isolated``, else on a shared one."""
    arguments: Dict[str, Any] = {'pipeline': copy.deepcopy(pipeline)}
    if isolated:
        arguments['args'] = ['--isolated']
    return await ts.start_task(
        {'command': 'execute', 'arguments': arguments},
        MagicMock(),
        client_id=USER,
        user_id=USER,
        team_id=HOME,
        org_id=ORG,
        developer_id='acme',
        owner_account=_caller(USER),
    )


async def _drain(ts) -> None:
    """Let every stop and release the server started in the background finish."""
    while ts._release_tasks:
        await asyncio.gather(*list(ts._release_tasks))
        await asyncio.sleep(0)


@pytest.fixture
def told(monkeypatch) -> None:
    """Every engine takes the release frame as a running engine's data channel does: no subprocess is needed."""
    from ai.modules.task.task_engine import TaskEngine

    async def release(self, control_id, global_key=None):
        return True

    monkeypatch.setattr(TaskEngine, 'release_globals', release)


@pytest.mark.asyncio
@pytest.mark.parametrize('isolated', [False, True], ids=['shared engine', 'own engine'])
async def test_a_run_whose_own_connection_is_deleted_ends_and_the_next_start_finds_the_teams(
    catalog, engines, stores, ring, told, isolated
):
    """A person's own "Docs" goes while their run is live: that run ends, and the next start runs on the team's.

    A run left alive on a connection that is gone answers every request with the node's refusal; ended, the
    caller's next start looks the name up again and says which level it found.
    """
    mine = ring.add(_row('row-mine', 'user'), USER)
    ring.add(_row('row-team', 'team'), HOME)
    ts = _server()
    first = await _reply(ts, _stored(), isolated=isolated)
    control = ts._task_control[first['token']]
    assert first['credentials']['store_1']['level'] == 'user'
    assert control.task.shared is not isolated

    # Her own connection is deleted: the keyring no longer holds it, and the write reaches the live controls
    ring.rows = [entry for entry in ring.rows if entry[0] is not mine]
    ts.connection_changed('row-mine', revoked=True, may_see=lambda c: True)
    await _drain(ts)

    again = await _reply(ts, _stored(), isolated=isolated)

    assert again['credentials'] == {'store_1': {'id': 'row-team', 'name': 'Docs', 'level': 'team'}}
    assert again['token'] != first['token'] and again['converged'] == 'started'
    assert not control.live


@pytest.mark.asyncio
@pytest.mark.parametrize('isolated', [False, True], ids=['shared engine', 'own engine'])
async def test_a_run_whose_own_connection_is_disabled_ends_and_the_next_start_is_refused_in_words(
    catalog, engines, stores, ring, told, isolated
):
    """Disabled, the name still finds that connection: the next start is refused for it, never on the team's."""
    ring.add(_row('row-mine', 'user'), USER)
    ring.add(_row('row-team', 'team'), HOME)
    ts = _server()
    first = await _reply(ts, _stored(), isolated=isolated)
    control = ts._task_control[first['token']]

    ring.rows = [
        (_row('row-mine', 'user', status='disabled'), owner, org) if ref.row_id == 'row-mine' else (ref, owner, org)
        for ref, owner, org in ring.rows
    ]
    ts.connection_changed('row-mine', revoked=True, may_see=lambda c: True)
    await _drain(ts)

    refusal = await _outcome(_reply(ts, _stored(), isolated=isolated))

    assert _missing(refusal) == [('store_1', 'connection_disabled', 'Docs', 'user')]
    assert not control.live


# =============================================================================
# VALIDATION
# =============================================================================


def _validating(monkeypatch, info: Any):
    """A connection signed in as ``info``, with the engine's validator stood in."""
    monkeypatch.setattr(cmd_misc, 'validatePipeline', lambda payload, custom=(): {'errors': [], 'warnings': []})
    conn = MiscCommands.__new__(MiscCommands)
    conn._account_info = info
    conn.debug_message = MagicMock()
    conn.build_response = lambda request, body=None: {'body': body}
    return conn


def _person(*, developer_id: Optional[str] = 'acme') -> SimpleNamespace:
    """user-a of org-1, home team team-1; with no developer id when ``developer_id`` is None."""
    organization = {'id': ORG, 'teams': [{'id': HOME, 'name': 'Home', 'permissions': []}], 'permissions': []}
    if developer_id:
        organization['developerId'] = developer_id
    return SimpleNamespace(userId=USER, devTeam=HOME, teamOrder=[HOME], organization=organization)


def _projection(entries: Any) -> List[Tuple[Any, ...]]:
    """Each validation entry as ``(node, name, status, reason, level)``."""
    return [
        (entry.get('node'), entry.get('name'), entry.get('status'), entry.get('reason'), entry.get('level'))
        for entry in entries or []
    ]


@pytest.mark.asyncio
async def test_validating_one_component_with_no_project_id_looks_its_connection_up(stores, ring, monkeypatch):
    ring.add(_row('row-1', 'user'), USER)
    conn = _validating(monkeypatch, _person())

    result = await _outcome(
        MiscCommands.on_rrext_validate(
            conn, {'arguments': {'pipeline': {'version': 1, 'component': _node(connection='Docs')}}}
        )
    )

    body = (result or {}).get('body') if isinstance(result, dict) else {}
    assert _projection((body or {}).get('credentials')) == [('store_1', 'Docs', 'bound', None, 'user')]


@pytest.mark.asyncio
async def test_validation_needs_no_developer_id_and_reports_each_reason(stores, ring, monkeypatch):
    ring.add(_row('row-1', 'user'), USER)
    ring.add(_row('row-2', 'user', 'Narrow', scopes=NARROW), USER)
    ring.add(_row('row-3', 'user', 'Off', status='disabled'), USER)
    conn = _validating(monkeypatch, _person(developer_id=None))
    pipeline = {
        'schema': 2,
        'source': 'store_1',
        'components': [
            _node('store_1', connection='Docs'),
            _node('store_2'),
            _node('store_3', connection='Nope'),
            _node('store_4', connection='Narrow'),
            _node('store_5', connection='Off'),
        ],
    }

    result = await _outcome(MiscCommands.on_rrext_validate(conn, {'arguments': {'pipeline': pipeline}}))

    body = (result or {}).get('body') if isinstance(result, dict) else {}
    assert _projection((body or {}).get('credentials')) == [
        ('store_1', 'Docs', 'bound', None, 'user'),
        ('store_2', None, 'unbound', 'no_connection_name', None),
        ('store_3', 'Nope', 'unbound', 'name_not_found', None),
        ('store_4', 'Narrow', 'insufficient', 'not_allowed', 'user'),
        ('store_5', 'Off', 'unbound', 'connection_disabled', 'user'),
    ]
    # Exactly the keys the spec lists: the node by "node" and "title", its type by "label", never "id" or "provider"
    spec_keys = {
        'node',
        'title',
        'type',
        'label',
        'name',
        'status',
        'reason',
        'message',
        'level',
        'connection',
        'missing',
    }
    for entry in body['credentials']:
        assert set(entry) <= spec_keys and {'node', 'title', 'type', 'label', 'name', 'status'} <= set(entry), entry
    entries = {entry['node']: entry for entry in body['credentials']}
    assert entries['store_1']['connection'] == {'id': 'row-1', 'name': 'Docs'}
    assert entries['store_1']['label'] == 'Qdrant'
    assert entries['store_4']['missing'] == [{'field': 'collection', 'value': 'docs'}]


@pytest.mark.asyncio
async def test_saving_one_node_its_connection_does_not_allow_answers_the_entry_and_never_raises(
    stores, ring, monkeypatch
):
    """The node screen's Save checks one component: a choice the connection does not allow is an entry, in words.

    The entry carries what the screen's button needs: the connection's id and name (the person may see their own),
    its level, what it does not allow, and the bare sentence the gear shows.
    """
    ring.add(_row('row-2', 'user', 'Narrow', scopes=NARROW), USER)
    conn = _validating(monkeypatch, _person())
    component = {**_node(connection='Narrow'), 'name': 'Product docs'}

    result = await _outcome(
        MiscCommands.on_rrext_validate(conn, {'arguments': {'pipeline': {'version': 1, 'component': component}}})
    )

    assert isinstance(result, dict), result
    assert result['body']['credentials'] == [
        {
            'node': 'store_1',
            'title': 'Product docs',
            'type': 'qdrant',
            'label': 'Qdrant',
            'name': 'Narrow',
            'status': 'insufficient',
            'reason': 'not_allowed',
            'message': 'Narrow (yours) does not allow collection docs',
            'level': 'user',
            'connection': {'id': 'row-2', 'name': 'Narrow'},
            'missing': [{'field': 'collection', 'value': 'docs'}],
        }
    ]


@pytest.mark.asyncio
async def test_every_validation_entry_and_refusal_entry_names_the_node_by_the_title_a_person_gave_it(
    catalog, engines, stores, ring, monkeypatch
):
    """The name the pipeline gives the component, else its service's title: never the node's id alone."""
    monkeypatch.setitem(sharing.DEFAULTS, STORE, {'collection': 'docs'})
    base = rocketlib.getServiceDefinition
    monkeypatch.setattr(rocketlib, 'getServiceDefinition', lambda provider: {**base(provider), 'title': 'Vector store'})
    ring.add(_row('row-3', 'user', 'Off', status='disabled'), USER)
    named = {**_node('store_1', connection='Off'), 'name': 'Product docs'}
    unnamed = _node('store_2', connection='Nope')
    conn = _validating(monkeypatch, _person())
    pipeline = {'schema': 2, 'source': 'store_1', 'components': [named, unnamed]}

    result = await _outcome(MiscCommands.on_rrext_validate(conn, {'arguments': {'pipeline': pipeline}}))
    refusal = await _start(_server(), _stored(named, unnamed))

    entries = (result or {}).get('body', {}).get('credentials') if isinstance(result, dict) else None
    assert [(entry['node'], entry.get('title')) for entry in entries or []] == [
        ('store_1', 'Product docs'),
        ('store_2', 'Vector store'),
    ]
    assert [(entry['node'], entry.get('title')) for entry in getattr(refusal, 'missing', None) or []] == [
        ('store_1', 'Product docs'),
        ('store_2', 'Vector store'),
    ]


@pytest.mark.asyncio
async def test_validation_writes_nothing(stores, ring, monkeypatch):
    ring.add(_row('row-1', 'user'), USER)
    conn = _validating(monkeypatch, _person())
    pipeline = {'schema': 2, 'project_id': 'docBrain', 'source': 'store_1', 'components': [_node(connection='Docs')]}

    await _outcome(MiscCommands.on_rrext_validate(conn, {'arguments': {'pipeline': pipeline}}))

    assert set(ring.called()) == {'named'}


@pytest.mark.asyncio
async def test_validation_refuses_a_connection_on_a_node_that_takes_none(stores, ring, monkeypatch):
    conn = _validating(monkeypatch, _person())
    pipeline = {
        'schema': 2,
        'source': 'webhook_1',
        'components': [{'id': 'webhook_1', 'provider': 'rocketride.webhook', 'config': {'connection': 'Docs'}}],
    }

    result = await _outcome(MiscCommands.on_rrext_validate(conn, {'arguments': {'pipeline': pipeline}}))

    body = (result or {}).get('body') if isinstance(result, dict) else {}
    assert any(
        error.get('id') == 'webhook_1' and 'unknown config key "connection"' in error.get('message', '')
        for error in (body or {}).get('errors') or []
    )
