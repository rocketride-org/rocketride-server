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

"""A node's credential on its control (egress proxy plan §4; credentials add-on spec §1, §2, §4, §5, §6).

A node whose service declares a ``credentials`` block names its connection at
the root of its config (``"connection": "work"``). When a spec is put on a
control the server looks each such node's name up on the run's levels, and
resolves its scopes (catalog names that travel in the label, and targets read
from its config that never do) and the value its config carries under the
reserved key ``credential``, which names the control. The stored config never
holds that value, a pipeline that writes the key is refused, and every node
that cannot run is named in one refusal, told to each person only as far as
their own credentials list shows the connection. The global key hashes the
value, so a control with a credential gets an IGlobal of its own while two
controls without one still share.
"""

from __future__ import annotations

import contextlib
import copy
import dataclasses
import json
import re
import threading
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock

import pytest
import rocketlib

from ai.common import node_config
from ai.credentials.credential_types import CredentialTypes
from ai.credentials.keyring import AccountRef, name_key, set_keyring_backend
from ai.common.scopes import target_refusal
from ai.modules.task import task_engine
from ai.modules.task.task_control import DeploymentRef, global_key_of
from ai.modules.task.task_credentials import (
    CONNECTION_DISABLED,
    CONNECTION_MISMATCH,
    KEYRING_SILENT,
    NAME_NOT_FOUND,
    NO_CONNECTION_NAME,
    NO_KEYRING,
    NOT_ALLOWED,
    REASON_CODES,
    SIGN_IN_NEEDED,
    UNAVAILABLE,
    CredentialDecl,
    CredentialMissing,
    Mismatch,
    NodeCredential,
    NodeScopes,
    ScopeField,
    check_credentials,
    credential_decl,
    look_up,
    match_problem,
    missing_text,
    node_refusal,
    node_scopes,
    not_allowed,
    read_scopes,
)
from ai.modules.task.types import TaskError

from . import test_global_key as global_key_tests
from . import test_task_engine_sharing as sharing
from .test_restart_in_place import _restart
from .test_task_engine_sharing import _caller, _pipeline, _publish, _server, _start

# The runtime-model fixtures, under their own names
catalog = sharing.catalog
engines = sharing.engines
released = global_key_tests.released
# The deployment surface a name resolves through, and what serves it (a submit by name)
deployments = sharing.deployments
serving = sharing.serving

# =============================================================================
# A NODE WITH A CREDENTIAL
# =============================================================================

#: A vector store whose service declares a qdrant credential.
STORE = 'rocketride.store_q'

#: Its credentials block, a reference to the shared qdrant type: two settings a connection narrows, a text one
#: (the collection) and a choice (the access).
BLOCK = {'type': 'qdrant', 'scopes': [{'field': 'collection', 'segment': True}, {'field': 'access'}]}

#: Its engine-resolved schema: the collection is configuration, ``k`` a parameter.
SCHEMA = {
    'properties': [
        {'name': 'collection', 'path': 'collection', 'type': 'string', 'default': 'docs'},
        {
            'name': 'access',
            'path': 'access',
            'type': 'string',
            'enum': [['readonly', 'Read'], ['write', 'Read and write']],
            'default': 'readonly',
        },
        {'name': 'k', 'path': 'k', 'type': 'integer', 'default': 3},
    ],
    'params': [{'field': 'k'}],
}

#: Its service as authored.
SERVICE = {
    'credentials': BLOCK,
    'properties': ['vector.collection', 'store.access', {'base': 'vector.k', 'param': True}],
}

#: The org, the person, their home team.
ORG, USER, HOME = 'org-1', 'user-a', 'team-1'

#: Each level's owner in the tests: a connection the keyring holds belongs to its level's owner unless it says otherwise.
LEVEL_OWNERS = {'user': USER, 'team': HOME, 'org': ORG}

#: What the tests' connections allow: the collections the tests use, and every access.
ALLOWED = {'collection': ['docs', 'stinky', 'other'], 'access': '*'}

#: The name the tests' nodes give their connection.
WORK = 'work'

#: The connections the tests use: the person's own, their home team's and the org's, each called "work".
ROW = AccountRef('row-1', 'user', 'qdrant', WORK, '', {'url': 'https://q.example.com'}, ALLOWED)
TEAM_ROW = AccountRef('row-2', 'team', 'qdrant', WORK, '', {'url': 'https://t.example.com'}, ALLOWED)
ORG_ROW = AccountRef('row-3', 'org', 'qdrant', WORK, '', {'url': 'https://o.example.com'}, ALLOWED)

#: A second connection of the person's own, under another name.
SECOND_ROW = AccountRef('row-4', 'user', 'qdrant', 'second', '', {'url': 'https://s.example.com'}, ALLOWED)

#: The refusal of a node whose own connection, which its person sees, does not allow its collection "docs".
LACKS_DOCS = 'The pipeline needs a credential for "{node}" (qdrant: work (yours) does not allow collection docs)'

#: The refusal of a node whose team connection the person told cannot view.
TEAM_HIDDEN = (
    'The pipeline needs a credential for "store_1" (qdrant: work (your team\'s) does not allow everything the node '
    'needs)'
)

#: The refusal told to someone other than the run's person, whatever their lookup found.
ANOTHER_PERSON = (
    'The pipeline needs a credential for "store_1" (qdrant: the node has no connection of this type in this run)'
)

#: Every scoped value the tests' default node stores, from the .pipe: what a refusal lists to anyone who may not see
#: its row.
FULL_NEEDS = [{'field': 'collection', 'value': 'docs'}, {'field': 'access', 'value': 'readonly'}]


def _bare(message: str) -> str:
    """
    The one node's own sentence a refusal's message wraps: what its validation entry and error say.

    Args:
        message: ``The pipeline needs a credential for "<node>" (<type>: <sentence>)``.

    Returns:
        ``<sentence>``.
    """
    return message.split(': ', 1)[1][:-1]


def _missing_entry(node_id: str = 'store_1', reason: str = NOT_ALLOWED, name: Optional[str] = WORK, **rest) -> Dict:
    """One ``missing`` entry of a STORE node, its ``text`` set aside (``_entries``); its title is its service's."""
    entry: Dict[str, Any] = {
        'node': node_id,
        'title': STORE,
        'type': 'qdrant',
        'label': 'Qdrant',
        'reason': reason,
        **rest,
    }
    if name is not None:
        entry['name'] = name
    return entry


#: The one entry of a node on another person's run, whatever their lookup found.
UNAVAILABLE_ENTRY = _missing_entry(reason=UNAVAILABLE)


class _Keyring:
    """
    An in-memory keyring: connections by id, each with its owner and org, and every call with the thread it ran on.

    ``named`` finds a name at the first level that holds a connection of the type by it, names compared without
    regard to case, whatever its status, as the protocol says. ``get`` answers active connections only. A
    connection belongs to the owner ``owners`` names, else its level's owner (:data:`LEVEL_OWNERS`), in the org
    ``orgs`` names, else org-1. No other keyring call exists here, so a call of one fails the test.
    """

    def __init__(self, *rows: AccountRef, owners: Any = None) -> None:
        self.rows: Dict[str, AccountRef] = {row.row_id: row for row in rows}
        self.owners: Dict[str, str] = dict(owners or {})
        self.orgs: Dict[str, str] = {}
        self.calls: List[tuple] = []
        self.threads = set()

    def _note(self, call: str, **arguments: Any) -> None:
        self.calls.append((call, arguments))
        self.threads.add(threading.get_ident())

    def add(self, row: AccountRef, owner: Optional[str] = None, org: str = ORG) -> AccountRef:
        """Hold ``row``, owned by ``owner`` (its level's owner when None) in ``org``."""
        self.rows[row.row_id] = row
        if owner is not None:
            self.owners[row.row_id] = owner
        self.orgs[row.row_id] = org
        return row

    def named(self, *, org_id, levels, provider, name):
        self._note('named', org_id=org_id, levels=list(levels), provider=provider, name=name)
        for kind, owner in levels:
            for row in self.rows.values():
                held = (
                    row.scope,
                    self.owners.get(row.row_id, LEVEL_OWNERS.get(row.scope)),
                    self.orgs.get(row.row_id, ORG),
                )
                if held == (kind, owner, org_id) and row.provider == provider and name_key(row.name) == name_key(name):
                    return row
        return None

    def get(self, row_id):
        self._note('get', row_id=row_id)
        row = self.rows.get(row_id)
        return row if row is not None and row.status == 'active' else None

    def secret(self, row_id):
        raise AssertionError('a control never reads a secret: only the proxy does')

    def called(self) -> List[str]:
        """The names of every call made, in order."""
        return [name for name, _ in self.calls]

    def levels_asked(self) -> List[List[tuple]]:
        """The levels of every ``named`` call, in order."""
        return [arguments['levels'] for name, arguments in self.calls if name == 'named']


@pytest.fixture
def stores(catalog, monkeypatch):
    """The small catalog with STORE beside its nodes: defaults, a credentials block and a schema."""
    monkeypatch.setitem(sharing.DEFAULTS, STORE, {'collection': 'docs', 'access': 'readonly', 'k': 3})
    monkeypatch.setitem(sharing.PATHS, STORE, 'nodes.store_q')
    monkeypatch.setitem(sharing.CLASSES, STORE, ['store'])
    base = rocketlib.getServiceDefinition

    def definition(provider):
        declared = base(provider)
        if provider == STORE:
            declared.update(copy.deepcopy(SERVICE))
        return declared

    monkeypatch.setattr(rocketlib, 'getServiceDefinition', definition)
    monkeypatch.setattr(
        node_config, 'node_schema', lambda provider: copy.deepcopy(SCHEMA) if provider == STORE else None
    )


@pytest.fixture
def keyring():
    """The registered keyring, holding ROW (the person's own "work"); removed after."""
    ring = _Keyring(ROW)
    set_keyring_backend(ring)
    yield ring
    set_keyring_backend(None)


def _node(node_id: str = 'store_1', connection: Optional[str] = WORK, **config: Any) -> Dict[str, Any]:
    """A STORE component reading the webhook's questions, naming ``connection`` (no name when None)."""
    if connection is not None:
        config = {'connection': connection, **config}
    return {'id': node_id, 'provider': STORE, 'config': config, 'input': [{'lane': 'questions', 'from': 'webhook_1'}]}


def _stored(*nodes: Dict[str, Any], project_id: str = 'docBrain') -> Dict[str, Any]:
    """The webhook -> prompt pipeline with STORE nodes beside the prompt (one naming "work" by default)."""
    pipeline = _pipeline(project_id=project_id)
    pipeline['components'].extend(nodes or [_node()])
    return pipeline


def _proxied():
    """A TaskServer shell (kept by name: its tests once needed a running egress service)."""
    return _server()


def _entries(error: TaskError) -> List[Dict[str, Any]]:
    """
    A refusal's ``missing`` entries, each entry's own sentence checked and set aside.

    Every entry carries ``label`` and ``text``, the bare sentence, which names no node: checked here
    to be, wrapped with its node and type (``node_refusal``), exactly one of the message's parts,
    then left out so the entries compare by their fields.
    """
    message = str(error)
    entries = list(error.wire_fields().get('missing') or [])
    for entry in entries:
        assert isinstance(entry.get('label'), str) and entry['label'], entry
        assert isinstance(entry.get('text'), str) and entry['text'], entry
        assert entry['node'] not in entry['text'], entry
        assert node_refusal(entry) in message, entry
    return [{key: value for key, value in entry.items() if key != 'text'} for entry in entries]


async def _start_told(ts, pipeline, told=None, *, user=USER, team=HOME):
    """
    Start a dev control as ``user`` the way on_execute does: the refusal goes to ``told``, by default their own session.

    ``_start`` passes no session, as a run no person is told of; this one passes the caller's, as
    ``cmd_task`` does, so a refusal may name the connections their own list shows.
    """
    request = {'command': 'execute', 'arguments': {'pipeline': copy.deepcopy(pipeline)}}
    result = await ts.start_task(
        request,
        MagicMock(),
        client_id=user,
        user_id=user,
        team_id=team,
        org_id=ORG,
        developer_id='acme',
        owner_account=told or _caller(user),
    )
    return ts._task_control[result['token']]


# =============================================================================
# THE DECLARATION AND ITS LOADER RULES (spec §1, §2)
# =============================================================================


def test_a_block_reads_into_its_type_and_each_scoped_setting_with_its_kind():
    decl = credential_decl(SERVICE, SCHEMA)

    assert decl == CredentialDecl('qdrant', (ScopeField('collection', 'text', True), ScopeField('access', 'choice')))
    assert credential_decl({'properties': []}, SCHEMA) is None and credential_decl(None) is None


def test_a_block_declaring_a_type_of_its_own_is_read_for_its_type_and_scopes_only():
    """The engine reads a declared type's members; the server reads which type, and what the node asks of it."""
    declared = {
        'type': 'acme',
        'label': 'Acme',
        'properties': ['acme.url', 'acme.apikey'],
        'origin': '$url',
        'auth': [{'type': 'header', 'name': 'authorization', 'value': 'Bearer $apikey'}],
        'scopes': [{'field': 'collection'}],
    }
    acme = {
        'label': 'Acme',
        'properties': [{'name': 'url', 'path': 'url'}, {'name': 'apikey', 'path': 'apikey', 'secret': True}],
        'origin': '$url',
        'auth': declared['auth'],
    }
    types = CredentialTypes.from_mapping({'acme': acme}, strict=True)

    assert credential_decl({'credentials': declared}, SCHEMA, types, {'acme': acme}) == CredentialDecl(
        'acme', (ScopeField('collection'),)
    )


def test_a_type_the_server_cannot_read_is_refused_saying_why():
    types = CredentialTypes(refused={'qdrant': 'Credential type qdrant names a field twice'})

    with pytest.raises(ValueError, match='cannot read: .*names a field twice'):
        credential_decl(SERVICE, SCHEMA, types)


def _breaking(**changes: Any) -> Dict[str, Any]:
    """SERVICE with its block's members (or, under ``service``, its own) changed."""
    service = copy.deepcopy(SERVICE)
    service.update(changes.pop('service', {}))
    service['credentials'].update(changes)
    return service


@pytest.mark.parametrize(
    'service, error',
    [
        ({'credentials': [BLOCK, BLOCK]}, 'at most one credential'),
        (_breaking(type='nosuch'), 'no credential type the server knows'),
        (_breaking(type='Qdrant'), 'lowercase'),
        (_breaking(scopes=['write', {'field': 'collection'}]), r"is \{\"field\": \"<setting>\"\}, not 'write'"),
        (_breaking(scopes=[{'field': 'collection', 'perCall': True}]), 'the unknown member "perCall"'),
        (_breaking(scopes=[{'field': 'access', 'map': {'readonly': ['a']}}]), 'the unknown member "map"'),
        (_breaking(scopes=[{'field': 'collection', 'title': ''}]), '"title" is text'),
        (_breaking(scopes=[{'field': 'collection', 'title': 3}]), '"title" is text'),
        (_breaking(scopes=[{'field': 'nosuch'}]), 'no setting of the node'),
        (_breaking(scopes=[{'field': 'collection'}, {'field': 'collection'}]), 'declared twice'),
        (_breaking(scopes=[{'collection': True}]), r'is \{"field": "<setting>"\}'),
        (_breaking(scopes='read'), r'is a list of \{"field": "<setting>"\}'),
        (_breaking(scopes=1), r'is a list of \{"field": "<setting>"\}'),
    ],
    ids=[
        'two blocks',
        'a type the proxy does not know',
        'a type no label carries',
        'a fixed word',
        'per call',
        'a map',
        'a blank title',
        'a title that is no text',
        'a setting the node does not have',
        'a setting twice',
        'an entry with no field',
        'scopes as one string, never its letters',
        'scopes as a number',
    ],
)
def test_a_block_that_breaks_a_loader_rule_is_refused(service, error):
    with pytest.raises(ValueError, match=error):
        credential_decl(service, SCHEMA)


def test_a_process_that_has_not_read_the_declarations_reports_no_type_unknown_and_every_other_problem(monkeypatch):
    """A seed's engine has no node of its own: a type only the rail's declarations hold is not "unknown" there."""
    from ai.modules.task import node_store
    from ai.modules.task.task_credentials import declaration_problems

    # A type only the rail's declarations hold (this test's engine holds every type its node sources declare)
    services = {'railonly': _breaking(type='railonly'), 'bad': _breaking(type='railonly', scopes=[{'field': 'nosuch'}])}
    warned: List[str] = []
    monkeypatch.setattr(node_store, 'warning', warned.append)

    # Not read in this process (the seed): the type is not judged, the scope that is no setting still is
    monkeypatch.setattr(node_store, '_declarations', None)
    problems = declaration_problems(services, lambda provider: SCHEMA)
    assert (
        len(problems) == 1
        and problems[0].startswith('The services.json of bad ')
        and 'no setting of the node' in problems[0]
    )
    # The node store's log line on an expansion says the same
    node_store._report_declaration({**services['railonly'], 'protocol': 'rocketride.railonly://'}, SCHEMA)
    assert warned == []

    # Read (here: none declared), the server knows its types: one it does not hold is unknown
    monkeypatch.setattr(node_store, '_declarations', [])
    problems = declaration_problems(services, lambda provider: SCHEMA)
    assert [('no credential type the server knows' in problem) for problem in problems] == [True, True]


def test_an_unknown_type_names_why_the_declarations_are_not_known_when_they_are_not(monkeypatch):
    # A type only a rail node declares is unknown while the declarations could not be read: the refusal says
    # why, so an operator reads the store's reason, not only a services.json that is right
    from ai.modules.task import node_store

    monkeypatch.setattr(node_store, '_declarations_unreadable', False)
    with pytest.raises(ValueError, match='no credential type the server knows') as plain:
        credential_decl(_breaking(type='nosuch'), SCHEMA)
    assert 'not known' not in str(plain.value)

    monkeypatch.setattr(node_store, '_declarations_unreadable', True)
    with pytest.raises(ValueError) as named:
        credential_decl(_breaking(type='nosuch'), SCHEMA)
    assert str(named.value).endswith(
        "no credential type the server knows; the server's node credential types are not known: "
        f'{node_store.DECLARATIONS_UNREADABLE}'
    )


def _collection(path: str) -> Dict[str, Any]:
    """A collection field at ``path``."""
    return {'name': 'collection', 'path': path, 'type': 'string', 'default': 'docs'}


def _selected(params: List[str], *, nested: bool = False) -> Dict[str, Any]:
    """
    A schema whose collection lies in each branch of the selector ``mode``: a.collection and b.collection.

    Nested, ``mode`` itself lies in the branch ``x`` of the selector ``outer``, whose other branch has none.
    """
    prefix = 'x.' if nested else ''
    mode = {
        'name': 'mode',
        'path': f'{prefix}mode',
        'type': 'string',
        'default': 'a',
        'enum': {
            'a': {'properties': [_collection(f'{prefix}a.collection')]},
            'b': {'properties': [_collection(f'{prefix}b.collection')]},
        },
    }
    if nested:
        mode = {
            'name': 'outer',
            'path': 'outer',
            'type': 'string',
            'default': 'x',
            'enum': {'x': {'properties': [mode]}, 'y': {'properties': []}},
        }
    return {'properties': [mode], 'params': [{'field': field} for field in params]}


#: The schema with the collection a parameter: a caller names a collection with each request.
PARAM_SCHEMA = {**SCHEMA, 'params': [{'field': 'k'}, {'field': 'collection'}]}


@pytest.mark.parametrize(
    'schema',
    [PARAM_SCHEMA, _selected(['mode']), _selected(['outer'], nested=True)],
    ids=['the setting itself', 'the selector over it', 'a selector over that one'],
)
def test_a_scoped_setting_may_be_a_parameter_or_lie_under_a_selector_that_is_one(schema):
    """The node checks every value it uses against its connection, so a caller's value never widens what is allowed."""
    decl = credential_decl(_breaking(scopes=[{'field': 'collection'}]), schema)
    assert decl.scopes == (ScopeField('collection'),)


@pytest.mark.parametrize('schema', [_selected([]), _selected([], nested=True)], ids=['one selector', 'nested'])
def test_a_scope_field_under_selectors_that_are_configuration_is_read(schema):
    assert credential_decl(_breaking(scopes=[{'field': 'collection'}]), schema).scopes == (ScopeField('collection'),)


@pytest.mark.asyncio
async def test_a_node_whose_connection_allows_none_of_its_collection_is_refused_naming_it(
    catalog, engines, stores, keyring
):
    keyring.rows['row-1'] = AccountRef('row-1', 'user', 'qdrant', WORK, '', {}, {'access': '*'})
    ts = _proxied()

    with pytest.raises(TaskError) as refused:
        await _start_told(ts, _stored())

    assert refused.value.code == TaskError.AUTH_REQUIRED
    assert _entries(refused.value) == [
        _missing_entry(level='user', credentialId='row-1', scopes=[{'field': 'collection', 'value': 'docs'}]),
    ]
    assert str(refused.value) == LACKS_DOCS.format(node='store_1')
    assert len(ts._task_control) == 0


def test_a_block_with_no_scopes_or_an_empty_list_has_none():
    without = copy.deepcopy(SERVICE)
    del without['credentials']['scopes']

    assert credential_decl(without, SCHEMA).scopes == ()
    assert credential_decl(_breaking(scopes=[]), SCHEMA).scopes == ()


def test_a_type_whose_services_scope_nothing_takes_a_block_asking_none():
    without = _breaking(type='openai')
    del without['credentials']['scopes']
    assert credential_decl(_breaking(type='openai', scopes=[]), SCHEMA) == CredentialDecl('openai')
    assert credential_decl(without, SCHEMA) == CredentialDecl('openai')


def test_a_login_types_database_is_the_one_its_login_opens_stripped_as_the_node_strips_it():
    """Each database node strips its database setting before login, so " sales " asks for sales."""
    login = CredentialDecl('postgres', (ScopeField('database'),), True)
    assert node_scopes(login, {'database': ' sales '}, 'db_1').values == (('database', 'sales'),)
    # One left blank is no value: the connection decides (exactly one database, or refused)
    assert node_scopes(login, {'database': '   '}, 'db_1').values == (('database', None),)
    # The words read and write are databases like any other: no tier shares the map
    assert node_scopes(login, {'database': 'write'}, 'db_1').values == (('database', 'write'),)


def test_a_scoped_setting_may_say_its_value_is_one_path_segment_and_nothing_else():
    decl = credential_decl(_breaking(scopes=[{'field': 'collection', 'segment': True}, {'field': 'access'}]), SCHEMA)
    assert [(scope.field, getattr(scope, 'segment', None)) for scope in decl.scopes] == [
        ('collection', True),
        ('access', False),
    ]
    with pytest.raises(ValueError, match='"segment" is true or false'):
        credential_decl(_breaking(scopes=[{'field': 'collection', 'segment': 'yes'}]), SCHEMA)


def test_a_scoped_setting_may_carry_the_title_its_connection_screen_names_it_by():
    # One type serving several products (Gmail, Drive...) titles each product's setting on its scope
    decl = credential_decl(
        _breaking(scopes=[{'field': 'collection', 'segment': True, 'title': 'Qdrant collection'}]), SCHEMA
    )
    assert [scope.field for scope in decl.scopes] == ['collection']


def test_off_a_path_segment_a_text_value_holding_a_slash_is_read_and_matched_by_a_pattern():
    """A free-text model id holds "/": stored and checked; a pattern names a family of them."""
    decl = CredentialDecl('openai_api', (ScopeField('model', 'text'),))
    read = node_scopes(decl, {'model': 'meta-llama/llama-3-70b'}, 'llm_1')
    assert read.values == (('model', 'meta-llama/llama-3-70b'),)
    assert not_allowed({'model': ['meta-llama/*']}, read) == []
    with pytest.raises(TaskError, match='holds a value no connection can allow'):
        node_scopes(decl, {'model': 'a%2Fb'}, 'llm_1')


def test_a_setting_with_no_value_stored_is_not_judged_by_its_declared_default():
    """The node checks its default at use: the start refuses an unstored setting only where nothing is allowed."""
    schema = {
        'properties': [
            {'name': 'model', 'path': 'model', 'type': 'string', 'enum': ['m1', 'm2', 'm3'], 'default': 'm2'},
            {'name': 'database', 'path': 'database', 'type': 'string'},
        ]
    }
    decl = CredentialDecl('acme', (ScopeField('model', 'choice'), ScopeField('database', 'text')))

    scopes = node_scopes(decl, {}, 'node_1', schema)

    assert scopes.values == (('model', None), ('database', None))
    assert scopes.defaulted == frozenset({'model'})
    assert not_allowed({'model': ['m1', 'm2'], 'database': ['sales']}, scopes) == []
    assert not_allowed({'model': ['m1', 'm3'], 'database': ['sales']}, scopes) == []
    assert not_allowed({'model': [], 'database': ['sales']}, scopes) == [{'field': 'model', 'value': None}]


def test_a_choice_value_holding_a_slash_is_read_and_a_text_value_holding_one_is_refused():
    """A choice is the node's own (a model id such as models/gemini-2.5-pro); a path segment's value is one plain name."""
    decl = CredentialDecl('google', (ScopeField('model', 'choice'), ScopeField('collection', 'text', True)))

    read = node_scopes(decl, {'model': 'models/gemini-2.5-pro', 'collection': 'docs'}, 'llm_1')
    assert read.values == (('model', 'models/gemini-2.5-pro'), ('collection', 'docs'))
    with pytest.raises(TaskError) as refused:
        node_scopes(decl, {'model': 'models/gemini-2.5-pro', 'collection': 'a/b'}, 'llm_1')
    assert str(refused.value) == f'Node "llm_1": {target_refusal("collection")}'


@pytest.mark.parametrize(
    'collection',
    ['a/b', 'a\\b', '.', '..', 'a%62', 'a\tb', 'a\x7fb', ['docs', 'x/y']],
    ids=['a slash', 'a backslash', 'a dot', 'two dots', 'an escape', 'a tab', 'a delete', 'one of a list'],
)
def test_a_target_the_proxy_could_never_match_is_refused_naming_the_field_never_the_value(collection):
    """The proxy's own rule (rules.usable_target) and message: a node that starts is one the proxy can serve."""
    with pytest.raises(TaskError) as refused:
        node_scopes(credential_decl(SERVICE, SCHEMA), {'collection': collection, 'access': 'readonly'}, 'store_1')

    assert refused.value.code == TaskError.INVALID_ARGUMENT and refused.value.field == 'store_1'
    assert str(refused.value) == f'Node "store_1": {target_refusal("collection")}'


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'origin', ['https://elsewhere.example.com', 'https://api.openai.com', ''], ids=['its own', 'the old one', 'none']
)
async def test_a_named_connection_is_found_whatever_address_it_was_saved_with(keyring, origin):
    """A row's own saved address is not read: the node reads the connection's fields itself."""
    keyring.rows['row-9'] = AccountRef('row-9', 'user', 'openai', 'llm', origin, {}, {})

    found = await look_up(
        'llm_1',
        CredentialDecl('openai'),
        {'connection': 'llm'},
        NodeScopes(),
        org_id=ORG,
        levels=(('user', USER),),
    )

    assert found.row_id == 'row-9'


def test_each_scoped_value_is_read_in_declaration_order_an_empty_one_as_none():
    decl = credential_decl(SERVICE, SCHEMA)

    assert node_scopes(decl, {'collection': 'stinky', 'access': 'write'}, 'store_1').values == (
        ('collection', 'stinky'),
        ('access', 'write'),
    )
    assert node_scopes(decl, {'collection': '', 'access': 'readonly'}, 'store_1').values == (
        ('collection', None),
        ('access', 'readonly'),
    )
    # A setting holding several values keeps them all
    assert node_scopes(decl, {'collection': ['a', 'b'], 'access': 'readonly'}, 'store_1').values[0] == (
        'collection',
        ('a', 'b'),
    )


def test_a_text_value_that_is_not_a_name_is_refused_naming_the_node_never_the_value():
    secret = 'not-for-the-log-7f3a'
    with pytest.raises(TaskError, match='not a name') as refused:
        node_scopes(credential_decl(SERVICE, SCHEMA), {'collection': [secret, 7], 'access': 'readonly'}, 'store_1')
    assert refused.value.code == TaskError.INVALID_ARGUMENT and refused.value.field == 'store_1'
    assert secret not in str(refused.value) and secret not in repr(refused.value.wire_fields())


@pytest.mark.parametrize(
    ('allowed', 'values', 'lacks'),
    [
        ({'collection': ['docs'], 'access': '*'}, {'collection': 'docs', 'access': 'readonly'}, []),
        ({'collection': ['do*'], 'access': ['readonly']}, {'collection': 'docs', 'access': 'readonly'}, []),
        (
            {'collection': ['docs'], 'access': ['readonly']},
            {'collection': 'other', 'access': 'write'},
            [{'field': 'collection', 'value': 'other'}, {'field': 'access', 'value': 'write'}],
        ),
        ({'access': '*'}, {'collection': 'docs', 'access': 'write'}, [{'field': 'collection', 'value': 'docs'}]),
        # No value stored: refused at start only when the connection allows nothing there; the node checks the
        # value it uses, or takes the one exact value
        ({'collection': ['sales'], 'access': '*'}, {'collection': '', 'access': 'write'}, []),
        ({'collection': ['sales', 'hr'], 'access': '*'}, {'collection': '', 'access': 'write'}, []),
        ({'collection': ['s*'], 'access': '*'}, {'collection': '', 'access': 'write'}, []),
        (
            {'collection': [], 'access': '*'},
            {'collection': '', 'access': 'write'},
            [{'field': 'collection', 'value': None}],
        ),
    ],
    ids=['all', 'a-pattern', 'both-outside', 'absent-setting', 'one-value', 'two-values', 'a-pattern', 'none'],
)
def test_what_a_connection_does_not_allow_is_each_value_outside_its_map(allowed, values, lacks):
    scopes = node_scopes(credential_decl(SERVICE, SCHEMA), values, 'store_1')
    assert not_allowed(allowed, scopes) == lacks


def test_a_nested_scope_field_is_read_by_its_short_name(monkeypatch):
    """The resolver flattens vector.collection to its short name, so the nested field is the node's scope."""
    nested = copy.deepcopy(SCHEMA)
    nested['properties'][0] = {
        'name': 'vector',
        'properties': [{'name': 'collection', 'path': 'vector.collection', 'type': 'string', 'default': 'docs'}],
    }
    monkeypatch.setattr(
        node_config, 'resolve_node_config', lambda provider, config: rocketlib.resolveConfig(nested, config)
    )
    decl = credential_decl(SERVICE, nested)

    assert read_scopes(decl, STORE, {'vector': {'collection': 'stinky'}}, 'store_1').values[0] == (
        'collection',
        'stinky',
    )


# =============================================================================
# THE LOOKUP AND THE KEYRING
# =============================================================================


@pytest.mark.asyncio
async def test_the_keyring_is_called_off_the_servers_loop(keyring):
    await look_up('store_1', CredentialDecl('qdrant'), {'connection': WORK}, None, org_id=ORG, levels=(('user', USER),))

    assert keyring.called() == ['named']
    assert threading.get_ident() not in keyring.threads


@pytest.mark.asyncio
@pytest.mark.parametrize('tamper', ['copy-seal', 'name', 'org_id', 'scope_id'])
async def test_a_connection_whose_seal_fails_or_owner_changed_is_refused(tmp_path, tamper):
    """Tampering with a connection's seal refuses it at start; with its name, org or owner, the name finds nothing."""
    from ai.credentials.credentials_file import FileKeyringBackend

    path = tmp_path / 'credentials.json'
    ring = FileKeyringBackend(str(path))
    x = ring.create(
        org_id=ORG,
        scope_kind='user',
        scope_id=USER,
        provider='qdrant',
        name='row-x',
        secret=json.dumps({'apikey': 'x'}),
    )
    y = ring.create(
        org_id=ORG,
        scope_kind='user',
        scope_id=USER,
        provider='qdrant',
        name='row-y',
        secret=json.dumps({'apikey': 'y'}),
    )
    doc = json.loads(path.read_text())
    rows = {a['id']: a for a in doc['accounts']}
    if tamper == 'copy-seal':
        rows[y.id]['nonce'] = rows[x.id]['nonce']
        rows[y.id]['ciphertext'] = rows[x.id]['ciphertext']
    elif tamper == 'name':
        rows[y.id]['name'] = 'row-y-renamed'
    else:
        rows[y.id][tamper] = 'someone-else'
    path.write_text(json.dumps(doc))

    set_keyring_backend(ring)
    try:
        with pytest.raises(CredentialMissing) as missing:
            await look_up(
                'store_1', CredentialDecl('qdrant'), {'connection': 'row-y'}, None, org_id=ORG, levels=(('user', USER),)
            )
        # A seal that no longer opens is fixed by entering the secret again: it needs signing in, it is not disabled
        assert missing.value.code == (SIGN_IN_NEEDED if tamper == 'copy-seal' else NAME_NOT_FOUND)
        if tamper == 'copy-seal':
            assert missing.value.entry['text'] == 'row-y (yours) needs signing in again'
    finally:
        set_keyring_backend(None)


@pytest.mark.asyncio
async def test_a_backend_that_answers_every_name_is_not_taken_to_check_seals():
    """An object whose ``__getattr__`` answers any name has no seal check: its active connection is found."""

    class _Answering(_Keyring):
        def __getattr__(self, method):
            if method.startswith('__'):
                raise AttributeError(method)

            def call(**arguments):
                self.calls.append((method, arguments))

            return call

    ring = _Answering(ROW)
    set_keyring_backend(ring)
    try:
        account = await look_up(
            'store_1', CredentialDecl('qdrant'), {'connection': WORK}, None, org_id=ORG, levels=(('user', USER),)
        )
    finally:
        set_keyring_backend(None)

    assert account.row_id == ROW.row_id
    assert ring.called() == ['named']


@pytest.mark.asyncio
async def test_a_keyring_that_fails_a_lookup_is_no_missing_credential(keyring):
    def failing(**arguments):
        raise OSError('the keyring file cannot be read')

    keyring.named = failing
    with pytest.raises(OSError):
        await look_up(
            'store_1', CredentialDecl('qdrant'), {'connection': WORK}, None, org_id=ORG, levels=(('user', USER),)
        )


# =============================================================================
# THE CONTROL'S CREDENTIALS (spec §5)
# =============================================================================


@pytest.mark.asyncio
async def test_the_node_carries_its_resolved_value_and_the_stored_config_never_does(catalog, engines, stores, keyring):
    ts = _proxied()
    control = await _start(ts, _stored(_node(collection='stinky')))
    index = control.index_map.to_index('store_1')

    # The row, the scoped values and the value, by node id, as one record; the value names the node, its control
    # and its type, and nothing more (never the row nor the values kept for the check)
    value = {'node': 'store_1', 'control': control.control_id, 'type': 'qdrant'}
    scopes = NodeScopes((('collection', 'stinky'), ('access', 'readonly')), frozenset({'collection'}))
    assert control.credentials == {'store_1': NodeCredential(ROW, scopes, value)}

    # The open carries it under the reserved key, and so does what the key hashes
    assert control.caller_config()[index] == {'connection': WORK, 'collection': 'stinky', 'credential': value}
    assert control.resolved_caller_config()[index]['credential'] == value
    assert control.global_key == global_key_of(control.resolved_caller_config())
    # The other nodes carry none, and nothing stored holds it
    assert all('credential' not in entry for i, entry in enumerate(control.caller_config()) if i != index)
    assert control.config[index] == {'connection': WORK, 'collection': 'stinky'}
    assert all('credential' not in (component.get('config') or {}) for component in control.pipeline['components'])


def test_a_pinned_endpoint_key_reaches_the_engine_only_as_its_connection_fills_it(monkeypatch):
    """O14/A9: the stored pin never goes to the engine as stored; the key goes while the connection is the old store."""
    from types import SimpleNamespace

    from ai.modules.task import state_key, task_credentials
    from ai.modules.task.task_control import TaskControl

    monkeypatch.setattr(
        task_credentials,
        'load_credential_types',
        lambda: {
            's3': {
                'properties': [
                    {'name': 'accessKeyId', 'path': 'accessKeyId'},
                    {'name': 'secretAccessKey', 'path': 'secretAccessKey', 'secret': True},
                ]
            }
        },
    )
    # The pin is checked against the node's own rule, looked up by its provider
    monkeypatch.setattr(
        state_key, 'state_key_rule', lambda provider: S3_STATE_RULE if provider == 'rocketride.objstore' else None
    )
    pin = {'key': 'http://127.0.0.1:9000/{=accessKeyId}', 'store': ['127.0.0.1:9000']}

    def connection(origin):
        return AccountRef(
            row_id='r',
            scope='user',
            provider='s3',
            name='Store',
            origin=origin,
            fields={'accessKeyId': 'minio-id'},
            scopes={},
        )

    photos = NodeScopes((('buckets', 'photos'),))
    control = SimpleNamespace(
        credentials={
            'same_1': NodeCredential(connection('http://127.0.0.1:9000'), photos, {'url': 'x'}),
            'moved_1': NodeCredential(connection('http://127.0.0.1:9001'), photos, {'url': 'x'}),
        },
        # The control resolved no rail node: its lookups see the engine's alone (TaskControl.own_nodes)
        own_nodes=contextlib.nullcontext,
    )
    components = [{'id': i, 'provider': 'rocketride.objstore'} for i in ('same_1', 'moved_1', 'plain_1')]
    entries = [{'buckets': ['photos'], 'stateKey': dict(pin)} for _ in components]

    TaskControl._with_credentials(control, entries, components)

    # The old store: the key the old node made; another store: no key, so the node keys by its buckets
    assert entries[0]['stateKey'] == 'http://127.0.0.1:9000/minio-id'
    assert 'stateKey' not in entries[1]
    # A node with no credential carries neither the pin nor a key
    assert entries[2] == {'buckets': ['photos']}


def test_a_pin_follows_the_endpoint_the_proxy_routes_to_and_fills_the_access_key_id_only(monkeypatch):
    """The store a pin holds for is judged where the proxy sends the connection; a pin naming another field gives no key."""
    from ai.modules.task import task_credentials
    from ai.modules.task.task_credentials import fill_state_key

    monkeypatch.setattr(
        task_credentials,
        'load_credential_types',
        lambda: {
            's3': {
                'properties': [
                    {'name': 'endpoint', 'path': 'endpoint'},
                    {'name': 'region', 'path': 'region'},
                    {'name': 'accessKeyId', 'path': 'accessKeyId'},
                    {'name': 'secretAccessKey', 'path': 'secretAccessKey', 'secret': True},
                ]
            }
        },
    )
    pin = {'key': 'http://127.0.0.1:9000/{=accessKeyId}', 'store': ['127.0.0.1:9000']}

    def connection(origin, **fields):
        return AccountRef(
            row_id='r', scope='user', provider='s3', name='Store', origin=origin, fields=fields, scopes={}
        )

    # Saved with its endpoint in a field and no origin of its own: the proxy sends it there, so the pin holds
    fresh = connection('', endpoint='http://127.0.0.1:9000', accessKeyId='minio-id')
    assert fill_state_key(pin, fresh, S3_STATE_RULE) == 'http://127.0.0.1:9000/minio-id'
    # The endpoint field wins over a saved origin, as at the proxy: another store, no key
    moved = connection('http://127.0.0.1:9000', endpoint='http://127.0.0.1:9001', accessKeyId='minio-id')
    assert fill_state_key(pin, moved, S3_STATE_RULE) is None
    # A pin naming any field but the access key ID gives no key, even a plain one the connection holds
    other = {'key': 'http://127.0.0.1:9000/{=region}', 'store': ['127.0.0.1:9000']}
    assert (
        fill_state_key(other, connection('', endpoint='http://127.0.0.1:9000', region='us-east-1'), S3_STATE_RULE)
        is None
    )
    # The same pin under a rule that names {=region} itself: the rule makes it, so only the access-key-only
    # allowlist stands between a plain region and the key (CodeRabbit #3745, T25)
    region_rule = {**S3_STATE_RULE, 'key': '{parameters.url}/{=region}'}
    from ai.modules.task.state_key import pin_store

    assert pin_store(region_rule, other) == ['127.0.0.1:9000']
    assert (
        fill_state_key(other, connection('', endpoint='http://127.0.0.1:9000', region='us-east-1'), region_rule) is None
    )


def test_a_pin_holds_only_for_the_base_path_its_old_url_named(monkeypatch):
    """
    CodeRabbit T24 on #3745: an S3 store off AWS may sit at a path (MinIO behind a proxy at /live), and the relay
    sends every request under it. A pin made for /archive on the same host and port never keys a connection at
    /live; one at /archive keeps it; an AWS endpoint, which has no path, keeps its pin as before.
    """
    from ai.modules.task import task_credentials
    from ai.modules.task.state_key import make_state_key
    from ai.modules.task.task_credentials import fill_state_key

    monkeypatch.setattr(
        task_credentials,
        'load_credential_types',
        lambda: {
            's3': {
                'properties': [
                    {'name': 'endpoint', 'path': 'endpoint'},
                    {'name': 'region', 'path': 'region'},
                    {'name': 'accessKeyId', 'path': 'accessKeyId'},
                    {'name': 'secretAccessKey', 'path': 'secretAccessKey', 'secret': True},
                ]
            }
        },
    )

    def connection(endpoint):
        fields = {'endpoint': endpoint, 'accessKeyId': 'minio-id'}
        return AccountRef(row_id='r', scope='user', provider='s3', name='Store', origin='', fields=fields, scopes={})

    def pin_of(url):
        return make_state_key(S3_STATE_RULE, {'parameters': {'url': url}})

    archive = pin_of('https://minio.example:9000/archive')
    assert fill_state_key(archive, connection('https://minio.example:9000/live'), S3_STATE_RULE) is None
    assert fill_state_key(archive, connection('https://minio.example:9000/archive/'), S3_STATE_RULE) == (
        'https://minio.example:9000/archive/minio-id'
    )
    aws = pin_of('https://s3.us-east-1.amazonaws.com')
    assert fill_state_key(aws, connection('https://s3.us-east-1.amazonaws.com'), S3_STATE_RULE) == (
        'https://s3.us-east-1.amazonaws.com/minio-id'
    )


S3_STATE_RULE = {
    'key': '{parameters.url}/{=accessKeyId}',
    'store': '{parameters.url}',
    'storeWhenEmpty': ['.amazonaws.com', '.amazonaws.com.cn'],
}


@pytest.mark.parametrize(
    'endpoint, holds',
    [
        # The S3 service endpoints the old node's default reached: regional, legacy dashed, dualstack, FIPS,
        # us-east-1's global and external names, GovCloud, China, and an S3 interface endpoint (PrivateLink)
        ('https://s3.amazonaws.com', True),
        ('https://s3.us-east-1.amazonaws.com', True),
        ('https://s3-us-west-2.amazonaws.com', True),
        ('https://s3.dualstack.eu-west-1.amazonaws.com', True),
        ('https://s3-fips.us-east-2.amazonaws.com', True),
        ('https://s3-fips.dualstack.us-east-2.amazonaws.com', True),
        ('https://s3-external-1.amazonaws.com', True),
        ('https://s3.us-gov-west-1.amazonaws.com', True),
        ('https://s3.cn-north-1.amazonaws.com.cn', True),
        ('https://bucket.vpce-0a1b2c3d4e5f.s3.us-east-1.vpce.amazonaws.com', True),
        # Any other host under amazonaws.com is not S3's service: a load balancer named s3-something in front of
        # someone's own store, an EC2 name, an access point, a bucket's own virtual host, or S3 on another port
        ('https://s3-x-123.us-east-1.elb.amazonaws.com', False),
        ('https://s3.us-east-1.elb.amazonaws.com', False),
        ('https://ec2-1-2-3-4.compute-1.amazonaws.com', False),
        ('https://ap-123456789012.s3-accesspoint.us-east-1.amazonaws.com', False),
        ('https://victim-bucket.s3.us-east-1.amazonaws.com', False),
        ('https://s3.us-east-1.amazonaws.com:8443', False),
    ],
)
def test_an_empty_url_pin_holds_only_for_an_s3_service_endpoint(monkeypatch, endpoint, holds):
    """
    The old node with no url reached S3's own service endpoint, so only one of those keeps its key (Status's review of 299).

    The fallback's patterns are domain suffixes in the pin (so every pin already written still matches its rule),
    but a suffix alone would take any host AWS serves: a load balancer named ``s3-x`` in front of the
    caller's own store passes the signer's endpoint check and ``.amazonaws.com`` alike.
    """
    from ai.modules.task import task_credentials
    from ai.modules.task.task_credentials import fill_state_key

    monkeypatch.setattr(
        task_credentials,
        'load_credential_types',
        lambda: {
            's3': {
                'properties': [
                    {'name': 'endpoint', 'path': 'endpoint'},
                    {'name': 'accessKeyId', 'path': 'accessKeyId'},
                    {'name': 'secretAccessKey', 'path': 'secretAccessKey', 'secret': True},
                ]
            }
        },
    )
    pin = {'key': '/{=accessKeyId}', 'store': ['.amazonaws.com', '.amazonaws.com.cn']}
    row = AccountRef(
        row_id='r',
        scope='user',
        provider='s3',
        name='Store',
        origin='',
        fields={'endpoint': endpoint, 'accessKeyId': 'AKIAOLDKEY'},
        scopes={},
    )
    assert fill_state_key(pin, row, S3_STATE_RULE) == ('/AKIAOLDKEY' if holds else None)


def test_a_pin_is_filled_only_when_it_is_one_the_nodes_rule_makes(monkeypatch):
    """
    A hand-written pin cannot pick another store's key while reading its own.

    The key names the node's object URLs and its service key, so the pin must be exactly what the node's own rule
    makes from some old url, its store derived from that url.
    """
    from ai.modules.task import task_credentials
    from ai.modules.task.task_credentials import fill_state_key

    monkeypatch.setattr(
        task_credentials,
        'load_credential_types',
        lambda: {
            's3': {
                'properties': [
                    {'name': 'endpoint', 'path': 'endpoint'},
                    {'name': 'accessKeyId', 'path': 'accessKeyId'},
                    {'name': 'secretAccessKey', 'path': 'secretAccessKey', 'secret': True},
                ]
            }
        },
    )
    aws = AccountRef(
        row_id='r',
        scope='user',
        provider='s3',
        name='Store',
        origin='',
        fields={'endpoint': 'https://s3.us-east-1.amazonaws.com', 'accessKeyId': 'AKIAMINE'},
        scopes={},
    )
    # The rule's own pins hold: no url (AWS), and a url
    assert (
        fill_state_key({'key': '/{=accessKeyId}', 'store': ['.amazonaws.com', '.amazonaws.com.cn']}, aws, S3_STATE_RULE)
        == '/AKIAMINE'
    )
    minio = AccountRef(
        row_id='r',
        scope='user',
        provider='s3',
        name='Store',
        origin='',
        fields={'endpoint': 'https://minio.lan', 'accessKeyId': 'AKIAMINE'},
        scopes={},
    )
    pin = {'key': 'https://minio.lan//{=accessKeyId}', 'store': ['minio.lan']}
    assert fill_state_key(pin, minio, S3_STATE_RULE) == 'https://minio.lan//AKIAMINE'

    # Forged: another store's key, or a fixed access key, with patterns that match this connection
    for forged in (
        {'key': 'https://other-store//AKIAOTHER', 'store': ['.com']},
        {'key': 'https://other-store//{=accessKeyId}', 'store': ['.amazonaws.com']},
        {'key': 'https://other-store//{=accessKeyId}', 'store': ['other-store', '.amazonaws.com']},
        {'key': '/AKIAOTHER', 'store': ['.amazonaws.com', '.amazonaws.com.cn']},
        {'key': '/{=accessKeyId}', 'store': ['.com']},
    ):
        assert fill_state_key(forged, aws, S3_STATE_RULE) is None, forged
    # A node with no rule (an unknown provider, or one that never pinned) fills nothing
    assert (
        fill_state_key({'key': '/{=accessKeyId}', 'store': ['.amazonaws.com', '.amazonaws.com.cn']}, aws, None) is None
    )


def test_a_pin_with_no_store_takes_the_store_its_key_makes_and_a_placeholder_key_fills_none(monkeypatch):
    """
    A pin with no ``store`` is held to the store the node's own rule makes from its key.

    Its key must still be exactly one the rule makes: the same url gives the key a pin with its store written gives,
    byte for byte; another url gives its own key, held only while the run's connection is for that store; an empty
    url gives the old node's default store. A key written as a ``${...}`` placeholder holds a brace, so it parses as
    no key: nothing fills it.
    """
    from ai.modules.task import task_credentials
    from ai.modules.task.task_credentials import fill_state_key

    monkeypatch.setattr(
        task_credentials,
        'load_credential_types',
        lambda: {
            's3': {
                'properties': [
                    {'name': 'endpoint', 'path': 'endpoint'},
                    {'name': 'region', 'path': 'region'},
                    {'name': 'accessKeyId', 'path': 'accessKeyId'},
                    {'name': 'secretAccessKey', 'path': 'secretAccessKey', 'secret': True},
                ]
            }
        },
    )

    def connection(endpoint):
        return AccountRef(
            row_id='r',
            scope='user',
            provider='s3',
            name='Store',
            origin='',
            fields={'endpoint': endpoint, 'accessKeyId': 'AKIAMINE'},
            scopes={},
        )

    minio = connection('https://minio.lan')
    other = connection('https://other.lan')
    aws = connection('https://s3.us-east-1.amazonaws.com')
    storeless = {'key': 'https://minio.lan//{=accessKeyId}'}
    written = {'key': 'https://minio.lan//{=accessKeyId}', 'store': ['minio.lan']}

    # The same url: the key a pin with its store written gives
    same = fill_state_key(storeless, minio, S3_STATE_RULE)
    assert same == fill_state_key(written, minio, S3_STATE_RULE) == 'https://minio.lan//AKIAMINE'
    # Another url: its own key, and only for a connection to that store
    changed = {'key': 'https://other.lan//{=accessKeyId}'}
    assert fill_state_key(changed, minio, S3_STATE_RULE) is None
    assert fill_state_key(changed, other, S3_STATE_RULE) == 'https://other.lan//AKIAMINE'
    # An empty url: the old node's default store, AWS
    assert fill_state_key({'key': '/{=accessKeyId}'}, aws, S3_STATE_RULE) == '/AKIAMINE'

    # Forged, or written as a placeholder: nothing the rule would not make for some url
    for forged in (
        {'key': 'https://minio.lan//AKIAOTHER'},
        {'key': 'https://minio.lan//{=region}'},
        {'key': 'https://minio.lan//{=accessKeyId}', 'store': ['.lan']},
        {'key': 'https://minio.lan//{=accessKeyId}', 'store': 'minio.lan'},
        {'key': '${ROCKETRIDE_S3_URL}/{=accessKeyId}'},
        {'key': '${ROCKETRIDE_S3_URL}/{=accessKeyId}', 'store': ['minio.lan']},
        {'key': '${OTHER_SECRET}/{=accessKeyId}'},
    ):
        assert fill_state_key(forged, minio, S3_STATE_RULE) is None, forged


@pytest.mark.asyncio
async def test_the_credential_value_in_a_self_driven_engines_task_file_is_the_descriptor_only(
    catalog, engines, stores, keyring, monkeypatch, tmp_path
):
    """A self-driven engine's file carries the node's resolved value and nothing of its row.

    The value names the node, its control, its type and its scope names; the
    keyring row it runs on (its id and fields) and the targets kept for the
    type's rules stay on the control. The connection's name is the ``.pipe``'s
    own. The file names no launch line and holds no ``egress`` block.
    """
    monkeypatch.setattr(task_engine, 'CONST_TASK_DATA_PATH', str(tmp_path))
    ts = _proxied()
    control = await _start(ts, _stored(_node(collection='stinky')), source='prompt_1')
    engine = control.task
    assert engine.self_driven and engine.holds == {control.key}
    assert control.credentials['store_1'].account is ROW

    # The bytes the subprocess runtime writes to its 0600 task file
    data = engine._task_file_bytes(engine._pipeline, str(tmp_path))
    task = json.loads(data)
    written = {component['id']: component['config'] for component in task['config']['pipeline']['components']}

    # Exactly the descriptor, key for key, under the reserved key of the credentialed node alone
    value = {'node': 'store_1', 'control': control.control_id, 'type': 'qdrant'}
    assert written['store_1'] == {'connection': WORK, 'collection': 'stinky', 'credential': value}
    assert sorted(written['store_1']['credential']) == ['control', 'node', 'type']
    assert all('credential' not in config for node, config in written.items() if node != 'store_1')
    assert 'egress' not in task and 'launchLine' not in task

    # Nothing of the keyring row: not its id nor any of its fields
    for kept in (ROW.row_id, *ROW.fields.values()):
        assert str(kept).encode('utf-8') not in data, kept


@pytest.mark.asyncio
async def test_a_pipeline_that_writes_the_credential_key_is_refused(catalog, engines, stores, keyring):
    ts = _proxied()
    # On a node with a credential and on one without: the key is the server's on every node
    forged = {'url': 'https://evil.example.com'}
    plain = _pipeline(instructions=['x'])
    plain['components'][1]['config']['credential'] = forged
    for spec, node_id in ((_stored(_node(credential=forged)), 'store_1'), (plain, 'prompt_1')):
        with pytest.raises(TaskError, match='that key is the server') as refused:
            await _start(ts, spec)
        assert refused.value.code == TaskError.INVALID_ARGUMENT and refused.value.field == node_id
    assert len(ts._task_control) == 0


@pytest.mark.asyncio
async def test_every_node_that_cannot_run_is_named_in_one_refusal(catalog, engines, stores, keyring):
    """A name nothing holds, no name, and a connection short of a collection: three nodes, one refusal, in order."""
    ts = _proxied()
    nodes = (_node('store_1', 'gone'), _node('store_2', None), _node('store_3', collection='absent'), _node('store_4'))

    with pytest.raises(TaskError) as refused:
        await _start_told(ts, _stored(*nodes))

    assert refused.value.code == TaskError.AUTH_REQUIRED
    assert _entries(refused.value) == [
        _missing_entry('store_1', NAME_NOT_FOUND, 'gone'),
        _missing_entry('store_2', NO_CONNECTION_NAME, None),
        _missing_entry(
            'store_3', level='user', credentialId='row-1', scopes=[{'field': 'collection', 'value': 'absent'}]
        ),
    ]
    missing = refused.value.wire_fields()['missing']
    assert [entry['text'] for entry in missing] == [
        'no Qdrant connection called "gone" is available to you',
        'has no connection yet: pick one in its settings, or add one',
        'work (yours) does not allow collection absent',
    ]
    nodes = ', '.join(node_refusal(entry) for entry in missing)
    assert str(refused.value) == f'The pipeline needs a credential for {nodes}'
    assert len(ts._task_control) == 0 and len(ts._engines) == 0


@pytest.mark.asyncio
async def test_two_callers_with_a_credential_share_the_engine_and_never_the_key(catalog, engines, stores, keyring):
    """One published shape, one configuration, two callers: one engine, and each control its own IGlobal and row."""
    bobs = keyring.add(AccountRef('row-5', 'user', 'qdrant', WORK, '', {'url': 'https://b.example.com'}, ALLOWED), 'b')
    ts = _proxied()
    a = await _publish(ts, _stored(), user=USER)
    b = await _publish(ts, _stored(), user='b')

    assert a is not b and a.task is b.task and a.config_hash == b.config_hash
    assert a.global_key != b.global_key
    index = a.index_map.to_index('store_1')
    assert a.caller_config()[index]['credential']['control'] == a.control_id
    assert b.caller_config()[index]['credential']['control'] == b.control_id
    # Each caller's own connection of the name, looked up on their own levels
    assert (a.credentials['store_1'].account, b.credentials['store_1'].account) == (ROW, bobs)
    assert [levels[0] for levels in keyring.levels_asked()] == [('user', USER), ('user', 'b')]


@pytest.mark.asyncio
async def test_two_people_run_on_their_own_and_a_schedule_never_reads_a_persons(catalog, engines, stores, keyring):
    """
    Two users on one shared instance each run on their own connections, and a schedule cannot read a person's.

    The plan's case: a scheduled run of an agent with a node that reads one
    person's mail. A schedule has no person, so its lookup starts at the
    team: a person's connection is never its (refused at start, nothing
    running, while the team and the org have none), and the team's is the
    one it gets.
    """
    bobs = keyring.add(AccountRef('row-5', 'user', 'qdrant', WORK, '', {'url': 'https://b.example.com'}, ALLOWED), 'b')
    ts = _proxied()

    # Step 1: one published agent, one engine, each person's own connection on their own control
    a = await _publish(ts, _stored(), user=USER)
    b = await _publish(ts, _stored(), user='b')
    assert a.task is b.task
    assert (a.credentials['store_1'].account, b.credentials['store_1'].account) == (ROW, bobs)
    assert a.credentials['store_1'].value['control'] != b.credentials['store_1'].value['control']

    # Step 2: the team's schedule, with no person: neither person's connection is its own
    async def scheduled():
        return await ts.start_task(
            {'command': 'execute', 'arguments': {'pipeline': _stored()}},
            MagicMock(),
            client_id='',
            user_id='',
            team_id=HOME,
            org_id=ORG,
            owner_kind='team',
            rung='team',
            developer_id='acme',
            deployment=_team_deployment(),
        )

    running = len(ts._task_control)
    keyring.calls.clear()
    with pytest.raises(TaskError) as refused:
        await scheduled()
    assert refused.value.code == TaskError.AUTH_REQUIRED
    assert _entries(refused.value) == [_missing_entry(reason=NAME_NOT_FOUND)]
    assert len(ts._task_control) == running

    # Step 3: the team's connection is what it reads, never a person's, though the org has one too
    keyring.add(TEAM_ROW)
    keyring.add(ORG_ROW)
    control = ts._task_control[(await scheduled())['token']]
    assert control.credentials['store_1'].account == TEAM_ROW
    assert keyring.levels_asked() == [[('team', HOME), ('org', ORG)]] * 2


@pytest.mark.asyncio
async def test_two_callers_without_a_credential_still_share_one_key(catalog, engines, stores, keyring):
    ts = _proxied()
    a = await _publish(ts, _pipeline(), user='user-a')
    b = await _publish(ts, _pipeline(), user='user-b')

    assert a is not b and a.task is b.task
    assert a.global_key == b.global_key


@pytest.mark.asyncio
async def test_a_restart_resolves_the_credentials_again(catalog, engines, stores, keyring, released):
    ts = _proxied()
    control = await _start(ts, _stored())
    plain = await _start(ts, _pipeline(project_id='plain'))
    keyring.add(SECOND_ROW)

    await _restart(ts, control, _stored(_node(connection='second', collection='other')))
    await _restart(ts, plain, _pipeline(project_id='plain', instructions=['x']))
    await global_key_tests._drain(ts)

    # The new name's connection and scopes are the control's, and its values still name it
    credential = control.credentials['store_1']
    assert list(control.credentials) == ['store_1'] and credential.account == SECOND_ROW
    assert credential.scopes.values[0] == ('collection', 'other')
    assert credential.value['control'] == control.control_id


@pytest.mark.asyncio
async def test_a_spec_checked_on_another_control_names_this_one_once_put_on_it(catalog, engines, stores, keyring):
    """A submit checks its spec on the call's own control: put on the live one, its values and key become that one's."""
    ts = _proxied()
    live = await _start(ts, _stored())
    checked = await _start(ts, _stored(project_id='docBrainCopy'))
    assert live.control_id != checked.control_id

    live.put_spec(checked)

    mine, theirs = live.credentials['store_1'], checked.credentials['store_1']
    assert (mine.account, mine.scopes) == (theirs.account, theirs.scopes)
    assert mine.value['control'] == live.control_id
    assert theirs.value['control'] == checked.control_id
    assert live.global_key == global_key_of(live.resolved_caller_config()) != checked.global_key


# =============================================================================
# WHAT THE CONNECTION ALLOWS (Appendix M.3.3)
# =============================================================================


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'allowed, beyond, lacks',
    [
        ({'access': '*'}, [{'field': 'collection', 'value': 'docs'}], 'collection docs'),
        ({'collection': ['docs']}, [{'field': 'access', 'value': 'readonly'}], 'access readonly'),
        ({}, FULL_NEEDS, 'collection docs, access readonly'),
    ],
    ids=['a collection it does not allow', 'a choice it does not allow', 'a connection that allows nothing'],
)
async def test_a_node_needing_more_than_its_connection_allows_is_not_allowed_naming_what_it_lacks(
    catalog, engines, stores, keyring, allowed, beyond, lacks
):
    """The run's one refusal names what is missing and the connection, so a client can offer to change it."""
    keyring.rows['row-1'] = AccountRef('row-1', 'user', 'qdrant', WORK, '', {}, allowed)
    ts = _proxied()

    with pytest.raises(TaskError) as refused:
        await _start_told(ts, _stored())

    assert refused.value.code == TaskError.AUTH_REQUIRED
    assert _entries(refused.value) == [_missing_entry(level='user', credentialId='row-1', scopes=beyond)]
    assert str(refused.value) == (
        f'The pipeline needs a credential for "store_1" (qdrant: work (yours) does not allow {lacks})'
    )
    assert len(ts._task_control) == 0


@pytest.mark.asyncio
async def test_every_node_needing_more_access_is_in_one_refusal(catalog, engines, stores, keyring):
    keyring.rows['row-1'] = AccountRef('row-1', 'user', 'qdrant', WORK, '', {}, {'access': '*'})
    ts = _proxied()

    with pytest.raises(TaskError) as refused:
        await _start_told(ts, _stored(_node('store_1'), _node('store_2')))

    entry = {'level': 'user', 'credentialId': 'row-1', 'scopes': [{'field': 'collection', 'value': 'docs'}]}
    assert _entries(refused.value) == [_missing_entry('store_1', **entry), _missing_entry('store_2', **entry)]


# =============================================================================
# A SCOPE FIELD IS A LITERAL (spec §2 rule 6)
# =============================================================================


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'collection',
    ['a/b', 'a%62', 'db*prod', 'db?prod', 'db[prod', 'db]prod'],
    ids=['a slash', 'an escape', 'a star', 'a question mark', 'an opening bracket', 'a closing bracket'],
)
async def test_a_start_and_a_validation_refuse_a_target_the_proxy_could_never_match_alike(
    catalog, engines, stores, keyring, collection
):
    """A configuration error, never a connection that does not allow it."""
    ts = _proxied()
    node = _node(collection=collection)

    with pytest.raises(TaskError) as refused:
        await _start(ts, _stored(node))

    assert refused.value.code == TaskError.INVALID_ARGUMENT and refused.value.field == 'store_1'
    assert str(refused.value) == f'Node "store_1": {target_refusal("collection")}'
    # The refusal names the field, never the value
    assert collection not in str(refused.value)
    assert keyring.calls == [] and len(ts._task_control) == 0
    # The validation of the same node says the same, and nothing more
    errors = (await _bindings([node])).errors
    assert errors == [{'id': 'store_1', 'message': str(refused.value)}]


@pytest.mark.asyncio
@pytest.mark.parametrize('changed', [True, False], ids=['the session changed', 'the same session'])
async def test_a_validation_whose_keyring_fails_answers_what_it_found_only_while_the_session_holds(
    stores, keyring, changed
):
    """store_1's lookup finds access it needs; store_2's fails, as the session changes: only the .pipe's own checks then."""
    session = {'current': True}
    original = keyring.named

    def failing(**arguments):
        if arguments['name'] == 'broken':
            session['current'] = not changed
            raise OSError('the keyring file cannot be read')
        return original(**arguments)

    keyring.named = failing
    keyring.rows['row-1'] = AccountRef('row-1', 'user', 'qdrant', WORK, '', {}, {'access': '*'})
    nodes = [_node('store_1'), _node('store_2', 'broken'), _node('store_3', collection='a/b')]

    check = await _bindings(nodes, current=lambda: session['current'])

    pipe_only = [{'id': 'store_3', 'message': f'Node "store_3": {target_refusal("collection")}'}]
    found = [{'id': 'store_1', 'message': _bare(LACKS_DOCS.format(node='store_1'))}]
    assert check.errors == (pipe_only if changed else pipe_only + found)
    # The failure is said while the session holds: the connections were not all checked
    assert check.warnings == ([] if changed else [{'message': KEYRING_SILENT}])


@pytest.mark.asyncio
async def test_a_validation_whose_first_lookup_fails_warns_and_finds_nothing(stores, keyring):
    """No finding is never read as all checked: the warning says the keyring did not answer, with no error text."""

    def failing(**arguments):
        raise OSError('the keyring file at /secret/path cannot be read')

    keyring.named = failing

    check = await _bindings([_node('store_1'), _node('store_2')])

    assert check.errors == [] and check.warnings == [{'message': KEYRING_SILENT}]
    assert '/secret/path' not in str(check.warnings)


@pytest.mark.asyncio
async def test_a_bad_literal_target_alone_is_the_target_refusal_at_a_start_and_a_validation(
    catalog, engines, stores, keyring
):
    node = _node('store_1', collection='a/b')

    with pytest.raises(TaskError) as refused:
        await _start(_proxied(), _stored(node))
    check = await _bindings([node])

    assert str(refused.value) == f'Node "store_1": {target_refusal("collection")}'
    assert check.errors == [{'id': 'store_1', 'message': str(refused.value)}]


@pytest.mark.asyncio
async def test_a_dotted_node_id_is_refused_by_a_start(catalog, engines, stores, keyring):
    """Start refuses it as an address segment before the node runs (a validation refuses it in its own pass)."""
    node = _node('qdrant.store', collection='stinky')

    with pytest.raises(TaskError, match='not a valid address segment'):
        await _start(_proxied(), _stored(node))


# =============================================================================
# THE LLM NODES: A KEY OF THEIR CONNECTION'S, NEVER THEIR OWN
# =============================================================================

#: The LLM nodes that reach their providers through a connection, and the type each declares
#: (``"credentials": {"type": ...}`` in nodes/src/nodes/<node>/services.json): no scopes.
LLMS = {
    'rocketride.llm_openai': 'openai',
    'rocketride.llm_anthropic': 'anthropic',
    'rocketride.llm_gemini': 'google',
    'rocketride.llm_mistral': 'mistral',
    'rocketride.llm_xai': 'xai',
    'rocketride.llm_perplexity': 'perplexity',
    'rocketride.llm_deepseek': 'deepseek',
    'rocketride.llm_qwen': 'dashscope',
    'rocketride.llm_openai_api': 'openai_compatible',
    'rocketride.llm_nebius': 'nebius',
}


@pytest.fixture
def llms(catalog, monkeypatch):
    """The LLM nodes beside the catalog's: a model leaf and the credentials block of their service."""
    for provider in LLMS:
        monkeypatch.setitem(sharing.DEFAULTS, provider, {'model': 'gpt-4o'})
        monkeypatch.setitem(sharing.PATHS, provider, f'nodes.{provider.rpartition(".")[2]}')
        monkeypatch.setitem(sharing.CLASSES, provider, ['llm'])
    base = rocketlib.getServiceDefinition

    def definition(provider):
        declared = base(provider)
        if provider in LLMS:
            declared['credentials'] = {'type': LLMS[provider]}
        return declared

    monkeypatch.setattr(rocketlib, 'getServiceDefinition', definition)
    monkeypatch.setattr(node_config, 'node_schema', lambda provider: None)


@pytest.mark.asyncio
@pytest.mark.parametrize('provider, kind', sorted(LLMS.items()))
async def test_an_llm_node_whose_name_finds_no_connection_of_its_type_cannot_start(
    catalog, engines, llms, provider, kind
):
    """The person has a connection of the name, of another type only: the run is refused naming the node."""
    ring = _Keyring(AccountRef('row-9', 'user', 'elsewhere', 'llm', '', {}, {}))
    set_keyring_backend(ring)
    llm = {
        'id': 'llm_1',
        'provider': provider,
        'config': {'connection': 'llm'},
        'input': [{'lane': 'questions', 'from': 'webhook_1'}],
    }
    ts = _proxied()
    try:
        with pytest.raises(TaskError) as refused:
            await _start_told(ts, _pipeline(extra=llm))
    finally:
        set_keyring_backend(None)

    assert refused.value.code == TaskError.AUTH_REQUIRED
    [entry] = _entries(refused.value)
    # Its service, stood in here, gives no title: its provider is its title
    assert entry == {
        'node': 'llm_1',
        'title': provider,
        'type': kind,
        'label': entry['label'],
        'name': 'llm',
        'reason': NAME_NOT_FOUND,
    }
    assert str(refused.value) == (
        f'The pipeline needs a credential for "llm_1" ({kind}: no {entry["label"]} connection called "llm" is '
        'available to you)'
    )
    assert [arguments['provider'] for name, arguments in ring.calls if name == 'named'] == [kind]
    assert len(ts._task_control) == 0 and len(ts._engines) == 0


# =============================================================================
# A VALIDATION'S ENTRIES (R344 group 4a): each credentialed node bound or not, and why
# =============================================================================


async def _bindings(nodes, **arguments):
    """The check of ``nodes`` for user-a of org-1, home team-1, told to themselves, unless the arguments say otherwise."""
    called = {'org_id': ORG, 'user_id': USER, 'team_id': HOME, 'told': _caller(USER), **arguments}
    return await check_credentials(nodes, **called)


def _entry(node_id: str = 'store_1', name: Optional[str] = WORK, **rest) -> Dict[str, Any]:
    """A validation entry of a STORE node (its type is qdrant; its service gives no title, so its provider is it)."""
    return {'node': node_id, 'title': STORE, 'type': 'qdrant', 'label': 'Qdrant', 'name': name, **rest}


@pytest.mark.asyncio
async def test_a_bound_node_names_its_connection_and_the_level_whose_it_is(stores, keyring):
    keyring.add(TEAM_ROW)
    keyring.add(ORG_ROW)
    nodes = [_node('store_1')]

    # The person's own, then (with none of their own) the home team's, then the org's
    found = []
    for gone in (None, ROW.row_id, TEAM_ROW.row_id):
        if gone is not None:
            del keyring.rows[gone]
        check = await _bindings(nodes)
        assert check.errors == [] and check.warnings == []
        found.extend(check.bindings)

    assert found == [
        _entry(status='bound', level='user', connection={'id': 'row-1', 'name': WORK}),
        _entry(status='bound', level='team', connection={'id': 'row-2', 'name': WORK}),
        _entry(status='bound', level='org', connection={'id': 'row-3', 'name': WORK}),
    ]


@pytest.mark.asyncio
async def test_a_connection_of_the_name_and_another_type_is_not_found(stores):
    ring = _Keyring(AccountRef('row-x', 'user', 'openai', WORK, '', {}, {}))
    set_keyring_backend(ring)
    try:
        check = await _bindings([_node('store_1')])
    finally:
        set_keyring_backend(None)

    message = 'no Qdrant connection called "work" is available to you'
    assert check.bindings == [_entry(status='unbound', reason=NAME_NOT_FOUND, message=message)]
    assert check.errors == [{'id': 'store_1', 'message': message}]


@pytest.fixture
def no_default(stores, monkeypatch):
    """STORE's collection declared with no default, so a node storing none has no value."""
    collection = {name: value for name, value in SCHEMA['properties'][0].items() if name != 'default'}
    monkeypatch.setitem(SCHEMA, 'properties', [collection, *SCHEMA['properties'][1:]])
    monkeypatch.setitem(sharing.DEFAULTS, STORE, {'access': 'readonly', 'k': 3})


@pytest.mark.asyncio
async def test_a_node_storing_no_collection_is_not_judged_by_its_default(stores, keyring):
    """The node checks its declared default at use: a connection that does not list it binds, with no warning."""
    allowed = {'collection': ['hr', 'payroll'], 'access': '*'}
    keyring.rows['row-1'] = AccountRef('row-1', 'user', 'qdrant', WORK, '', {}, allowed)

    check = await _bindings([_node('store_1', collection='')])

    assert check.errors == [] and check.warnings == []
    assert [entry['status'] for entry in check.bindings] == ['bound']


@pytest.mark.asyncio
async def test_a_node_storing_no_collection_is_bound_when_its_connection_allows_exactly_one(no_default, keyring):
    """The node then uses the connection's one value (Credential.only): validation and the start agree."""
    keyring.rows['row-1'] = AccountRef(
        'row-1', 'user', 'qdrant', WORK, '', {}, {'collection': ['sales'], 'access': '*'}
    )

    check = await _bindings([_node('store_1', collection='')])

    assert check.errors == []
    assert check.bindings == [_entry(status='bound', level='user', connection={'id': 'row-1', 'name': WORK})]


@pytest.mark.asyncio
async def test_a_node_storing_no_collection_is_bound_and_warned_when_its_connection_allows_two(no_default, keyring):
    """The value may arrive with each call, which the node checks: validation warns, the start does not refuse."""
    allowed = {'collection': ['sales', 'hr'], 'access': '*'}
    keyring.rows['row-1'] = AccountRef('row-1', 'user', 'qdrant', WORK, '', {}, allowed)

    check = await _bindings([_node('store_1', collection='')])

    assert check.errors == []
    assert check.warnings == [
        {
            'id': 'store_1',
            'message': 'work allows more than one collection: choose one for this node, or each call must name one',
        }
    ]
    assert check.bindings == [_entry(status='bound', level='user', connection={'id': 'row-1', 'name': WORK})]


@pytest.mark.asyncio
async def test_a_node_storing_no_collection_is_insufficient_when_its_connection_allows_none(no_default, keyring):
    allowed = {'collection': [], 'access': '*'}
    keyring.rows['row-1'] = AccountRef('row-1', 'user', 'qdrant', WORK, '', {}, allowed)

    check = await _bindings([_node('store_1', collection='')])

    message = 'work (yours) does not allow any collection'
    assert check.errors == [{'id': 'store_1', 'message': message}]
    assert check.bindings == [
        _entry(
            status='insufficient',
            reason=NOT_ALLOWED,
            message=message,
            level='user',
            connection={'id': 'row-1', 'name': WORK},
            missing=[{'field': 'collection', 'value': None}],
        )
    ]


@pytest.mark.asyncio
async def test_a_connection_short_of_scopes_is_insufficient_and_its_error_is_its_message(stores, keyring):
    keyring.rows['row-1'] = AccountRef('row-1', 'user', 'qdrant', WORK, '', {}, {'access': '*'})

    check = await _bindings([_node('store_1')])

    message = _bare(LACKS_DOCS.format(node='store_1'))
    assert check.bindings == [
        _entry(
            status='insufficient',
            reason=NOT_ALLOWED,
            message=message,
            level='user',
            connection={'id': 'row-1', 'name': WORK},
            missing=[{'field': 'collection', 'value': 'docs'}],
        )
    ]
    assert check.errors == [{'id': 'store_1', 'message': message}]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'arguments',
    [{'org_id': ''}, {'user_id': ''}, {'current': lambda: False}],
    ids=['no organization', 'no person', 'a session no longer theirs'],
)
async def test_a_validation_with_no_person_looks_nothing_up_and_lists_no_entry(stores, keyring, arguments):
    check = await _bindings([_node('store_1'), _node('store_2', collection='a/b')], **arguments)

    assert check.bindings == [] and check.warnings == []
    # The .pipe's own errors alone
    assert check.errors == [{'id': 'store_2', 'message': f'Node "store_2": {target_refusal("collection")}'}]
    assert keyring.calls == []


@pytest.mark.asyncio
async def test_a_keyring_that_stops_answering_leaves_the_rest_unchecked_and_a_changed_session_answers_none(
    stores, keyring
):
    original = keyring.named

    def failing(**arguments):
        if arguments['name'] == 'broken':
            raise OSError('the keyring file cannot be read')
        return original(**arguments)

    keyring.named = failing
    nodes = [_node('store_1'), _node('store_2', 'broken'), _node('store_3')]

    check = await _bindings(nodes)
    assert [
        (entry['node'], entry['status'], entry.get('reason'), entry.get('message')) for entry in check.bindings
    ] == [
        ('store_1', 'bound', None, None),
        ('store_2', 'unchecked', NO_KEYRING, 'The keyring did not answer, so this connection was not looked up'),
        ('store_3', 'unchecked', NO_KEYRING, 'The keyring did not answer, so this connection was not looked up'),
    ]
    assert check.warnings == [{'message': KEYRING_SILENT}] and check.errors == []

    # A session replaced during the lookups is answered no finding of that keyring
    session = {'current': True}
    keyring.named = lambda **arguments: (session.update(current=False), original(**arguments))[1]
    changed = await _bindings(nodes, current=lambda: session['current'])
    assert changed.bindings == [] and changed.errors == [] and changed.warnings == []


@pytest.mark.asyncio
async def test_a_second_component_of_the_same_id_keeps_its_own_errors_and_adds_no_entry(stores, keyring):
    # R357: the errors are what they are alone; the answer keeps one entry per id, the first's
    alone = await _bindings([_node('store_1', collection='a/b')])
    twice = await _bindings([_node('store_1'), _node('store_1', collection='a/b')])

    assert [entry['node'] for entry in twice.bindings] == ['store_1']
    assert alone.errors and all(error in twice.errors for error in alone.errors)


@pytest.mark.asyncio
async def test_a_second_component_of_the_same_id_never_writes_its_lookup_into_the_firsts_entry(stores, keyring):
    # The first is bound; the second, under the same id, asks for a collection the connection
    # does not allow. Its error stands, but the one entry the answer keeps is the first's own
    keyring.rows['row-1'] = AccountRef('row-1', 'user', 'qdrant', WORK, '', {}, {'collection': ['docs'], 'access': '*'})
    check = await _bindings([_node('store_1'), _node('store_1', collection='elsewhere')])

    assert check.bindings == [_entry(status='bound', level='user', connection={'id': 'row-1', 'name': WORK})]
    assert any('does not allow collection elsewhere' in error['message'] for error in check.errors)


@pytest.mark.asyncio
async def test_a_node_refused_for_its_own_settings_is_still_looked_up_and_keeps_its_error(stores, keyring):
    check = await _bindings([_node('store_1', collection='a/b'), _node('store_2')])

    assert check.errors == [{'id': 'store_1', 'message': f'Node "store_1": {target_refusal("collection")}'}]
    assert [(entry['node'], entry['status'], entry.get('level')) for entry in check.bindings] == [
        ('store_1', 'bound', 'user'),
        ('store_2', 'bound', 'user'),
    ]


@pytest.mark.asyncio
async def test_every_reason_an_entry_carries_is_one_of_the_closed_set(stores, keyring):
    keyring.add(AccountRef('row-6', 'user', 'qdrant', 'off', '', {}, ALLOWED, status='disabled'))
    keyring.add(AccountRef('row-7', 'user', 'qdrant', 'stale', '', {}, ALLOWED, status='auth_required'))
    keyring.add(AccountRef('row-8', 'user', 'qdrant', 'narrow', '', {}, {'access': '*'}))
    nodes = [
        _node('store_1', None),
        _node('store_2', 'nope'),
        _node('store_3', 'off'),
        _node('store_4', 'stale'),
        _node('store_5', 'narrow'),
    ]

    check = await _bindings(nodes)
    set_keyring_backend(None)
    silent = await _bindings([_node('store_6')])

    reasons = [entry['reason'] for entry in [*check.bindings, *silent.bindings]]
    assert reasons == [NO_CONNECTION_NAME, NAME_NOT_FOUND, CONNECTION_DISABLED, SIGN_IN_NEEDED, NOT_ALLOWED, NO_KEYRING]
    assert set(reasons) <= REASON_CODES
    assert REASON_CODES == {
        NO_CONNECTION_NAME,
        NAME_NOT_FOUND,
        CONNECTION_DISABLED,
        SIGN_IN_NEEDED,
        NOT_ALLOWED,
        CONNECTION_MISMATCH,
        NO_KEYRING,
        UNAVAILABLE,
        'consent_needed',
        'admin_consent_needed',
    }
    # No keyring is said, and is not an error: the validation could not look
    assert silent.bindings[0]['status'] == 'unchecked' and silent.errors == []


# =============================================================================
# A NODE'S CONNECTION IS FOR THE VALUE ITS CONFIG NAMES (R344 A2: azure's account label)
# =============================================================================


def test_a_blocks_matches_reads_its_field_to_path_pairs_and_refuses_a_secret_or_unknown_field():
    service = {'credentials': {**BLOCK, 'matches': {'url': 'collection'}}}
    assert credential_decl(service, SCHEMA).matches == (('url', 'collection'),)
    assert credential_decl(SERVICE, SCHEMA).matches == ()

    for matches, said in (
        ('url', 'is an object'),
        ({}, 'is an object'),
        ({'nope': 'collection'}, 'no field of the qdrant type'),
        ({'apikey': 'collection'}, 'a secret field of the qdrant type'),
        ({'url': ' '}, 'no node config path'),
    ):
        with pytest.raises(ValueError, match=said):
            credential_decl({'credentials': {**BLOCK, 'matches': matches}}, SCHEMA)


def test_a_mismatch_is_the_first_pair_that_differs_and_a_side_with_no_text_is_not_compared():
    decl = CredentialDecl('qdrant', matches=(('url', 'collection'),))

    assert match_problem(decl, ROW, {'collection': 'docs'}) == Mismatch('url', 'collection', 'docs', ROW.fields['url'])
    assert match_problem(decl, ROW, {'collection': ROW.fields['url']}) is None
    # The node's value absent or empty, or the connection's: nothing to compare
    assert match_problem(decl, ROW, {}) is None and match_problem(decl, ROW, {'collection': ''}) is None
    assert match_problem(decl, dataclasses.replace(ROW, fields={}), {'collection': 'docs'}) is None


# ==== A node that takes only some of its type's credential modes (credentialModes) ====


def _moded_types():
    """The arangoish type (a Basic user or a JWT, each a credential mode) and qdrant's (no modes), as the server reads them."""
    from ...credentials.types_fixture import arangoish, bearer

    schemas = {'arangoish': {**arangoish(), 'type': 'arangoish'}, 'plain': {**bearer(), 'type': 'plain'}}
    return CredentialTypes.from_mapping(schemas, strict=True), schemas


def _modes_decl(modes: Any, kind: str = 'arangoish'):
    types, schemas = _moded_types()
    return credential_decl({'credentials': {'type': kind, 'credentialModes': modes}}, SCHEMA, types, schemas)


def test_a_blocks_credential_modes_are_read_in_its_order_and_none_takes_every_mode():
    types, schemas = _moded_types()

    assert _modes_decl(['jwt']).credential_modes == ('jwt',)
    assert _modes_decl(['jwt', 'basic']).credential_modes == ('jwt', 'basic')
    assert credential_decl({'credentials': {'type': 'arangoish'}}, SCHEMA, types, schemas).credential_modes == ()
    # Part of the declaration: two nodes taking different modes declare differently
    assert _modes_decl(['jwt']) != _modes_decl(['basic'])


@pytest.mark.parametrize(
    'modes, kind, said',
    [
        ('jwt', 'arangoish', 'is a list of the credential modes the node takes'),
        ([], 'arangoish', 'is a list of the credential modes the node takes'),
        ([7], 'arangoish', 'is a list of the credential modes the node takes'),
        ([''], 'arangoish', 'is a list of the credential modes the node takes'),
        (None, 'arangoish', 'is a list of the credential modes the node takes'),
        (['jwt', 'jwt'], 'arangoish', 'names a credential mode twice'),
        (['jwt', 'ldap'], 'arangoish', 'names "ldap", which is no credential mode of the arangoish type: basic, jwt'),
        (['jwt'], 'plain', 'is given for the plain type, which has no credential modes'),
    ],
    ids=['text', 'empty', 'a number', 'an empty name', 'null', 'a mode twice', 'an unknown mode', 'a type with none'],
)
def test_credential_modes_that_are_not_a_list_of_the_types_modes_each_once_are_refused(modes, kind, said):
    with pytest.raises(ValueError, match=re.escape(said)):
        _modes_decl(modes, kind)


def test_a_mode_check_needs_the_type_a_process_that_cannot_know_it_reads_the_list_alone():
    """A seed has not read the rail's declarations: the type's modes are unknown, so only the list's shape is read."""
    decl = credential_decl(
        {'credentials': {'type': 'railonly', 'credentialModes': ['user']}},
        SCHEMA,
        CredentialTypes(),
        {},
        types_known=False,
    )
    assert decl.credential_modes == ('user',)


#: A connection of the arangoish type in each mode, and one stating none.
ARANGO = 'https://arango.example.com:8529'
JWT_ROW = AccountRef('row-j', 'user', 'arangoish', WORK, '', {'url': ARANGO, 'credentialMode': 'jwt'}, {})
BASIC_ROW = AccountRef(
    'row-b', 'user', 'arangoish', WORK, '', {'url': ARANGO, 'credentialMode': 'basic', 'basic.user': 'root'}, {}
)
NO_MODE_ROW = AccountRef('row-n', 'user', 'arangoish', WORK, '', {'url': ARANGO}, {})


def test_a_connection_in_a_mode_the_node_does_not_take_differs_first_its_wanted_value_the_modes_it_takes():
    basic_only = CredentialDecl('arangoish', credential_modes=('basic',))
    either = CredentialDecl('arangoish', credential_modes=('basic', 'jwt'))

    assert match_problem(basic_only, JWT_ROW, {}) == Mismatch('credentialMode', '', 'basic', 'jwt')
    assert match_problem(basic_only, NO_MODE_ROW, {}) == Mismatch('credentialMode', '', 'basic', '')
    assert match_problem(basic_only, BASIC_ROW, {}) is None
    assert (
        match_problem(either, JWT_ROW, {}) is None and match_problem(CredentialDecl('arangoish'), JWT_ROW, {}) is None
    )
    # The mode is compared before the matches: a node taking another mode is refused for it
    both = CredentialDecl('arangoish', matches=(('url', 'collection'),), credential_modes=('basic',))
    assert match_problem(both, JWT_ROW, {'collection': 'elsewhere'}).field == 'credentialMode'
    assert match_problem(both, BASIC_ROW, {'collection': 'elsewhere'}).field == 'url'


@pytest.mark.asyncio
@pytest.mark.parametrize('seen', [frozenset({('user', USER)}), frozenset()], ids=['shown', 'not shown'])
async def test_a_lookup_finding_a_connection_in_a_mode_the_node_does_not_take_refuses_it_naming_the_modes(
    keyring, seen
):
    """``connection_mismatch``, and a sentence naming the modes the node takes, never the connection's own."""
    from ai.modules.task.task_credentials import CredentialMissing

    keyring.rows = {JWT_ROW.row_id: JWT_ROW}
    decl = CredentialDecl('arangoish', credential_modes=('basic',))

    with pytest.raises(CredentialMissing) as refused:
        await look_up('graph_1', decl, {'connection': WORK}, None, org_id=ORG, levels=(('user', USER),), seen=seen)

    assert refused.value.code == CONNECTION_MISMATCH
    assert refused.value.entry['reason'] == CONNECTION_MISMATCH
    assert refused.value.entry['text'] == 'work (yours) is not in a credential mode this node takes (basic)'
    assert refused.value.entry['text'] == missing_text(
        decl, CONNECTION_MISMATCH, name=WORK, level='user', mismatch=Mismatch('credentialMode', '', 'basic', 'jwt')
    )
    # A node taking the connection's mode is handed it
    taken = CredentialDecl('arangoish', credential_modes=('basic', 'jwt'))
    found = await look_up('graph_1', taken, {'connection': WORK}, None, org_id=ORG, levels=(('user', USER),))
    assert found.row_id == JWT_ROW.row_id


#: The sentence a connection of a type with modes that states none of them is refused with, at a start and a fetch.
NO_MODE = 'work (yours) states no credential mode: save it again with one'


@pytest.fixture
def shipped_types(monkeypatch):
    """The start reads the shipped types (GitHub's pat or app, Google's user, serviceAccount or apiKey)."""
    from ai.modules.task import task_credentials

    from ...credentials.types_fixture import fixture_types

    table = fixture_types()
    monkeypatch.setattr(task_credentials, 'credential_types', lambda: table)
    return table


#: GitHub connections saved before the type had modes (no mode), with one the type does not have, and in its pat mode.
GITHUB_NO_MODE = AccountRef('row-g', 'user', 'github', WORK, '', {'apiUrl': 'https://api.github.com'}, {})
GITHUB_ODD_MODE = dataclasses.replace(GITHUB_NO_MODE, fields={**GITHUB_NO_MODE.fields, 'credentialMode': 'oauth'})
GITHUB_PAT = dataclasses.replace(GITHUB_NO_MODE, fields={**GITHUB_NO_MODE.fields, 'credentialMode': 'pat'})

#: A Google connection saved before the type had modes: it states none.
GOOGLE_NO_MODE = AccountRef('row-o', 'user', 'google', WORK, '', {}, {})


def test_a_node_listing_no_modes_takes_every_mode_of_its_type_and_no_connection_stating_none(shipped_types):
    """A node with no ``credentialModes`` is compared with every mode of its type: a connection in none differs."""
    github = CredentialDecl('github')
    every = ' or '.join(shipped_types.get('github').modes)

    assert match_problem(github, GITHUB_NO_MODE, {}) == Mismatch('credentialMode', '', every, '')
    assert match_problem(github, GITHUB_ODD_MODE, {}) == Mismatch('credentialMode', '', every, 'oauth')
    assert match_problem(github, GITHUB_PAT, {}) is None
    # A type with no modes asks no mode of its connection
    assert match_problem(CredentialDecl('qdrant'), ROW, {}) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'decl, row',
    [
        (CredentialDecl('github'), GITHUB_NO_MODE),
        (CredentialDecl('github'), GITHUB_ODD_MODE),
        (CredentialDecl('google', credential_modes=('user', 'serviceAccount')), GOOGLE_NO_MODE),
    ],
    ids=['a node listing no modes', 'a mode the type does not have', 'a node listing modes'],
)
async def test_a_lookup_finding_a_connection_that_states_no_mode_refuses_it_saying_to_save_it_again(
    keyring, shipped_types, decl, row
):
    """``connection_mismatch``, in the fetch's own words: the owner saves the connection again with a mode."""
    keyring.rows = {row.row_id: row}

    with pytest.raises(CredentialMissing) as refused:
        await look_up('node_1', decl, {'connection': WORK}, None, org_id=ORG, levels=(('user', USER),))

    assert (refused.value.code, refused.value.entry['reason']) == (CONNECTION_MISMATCH, CONNECTION_MISMATCH)
    assert refused.value.entry['text'] == NO_MODE
    # One text, the fetch's (node_credentials) and the start's
    from ai.modules.task.task_credentials import NO_MODE_TEXT

    assert NO_MODE == f'work (yours) {NO_MODE_TEXT}'


@pytest.mark.asyncio
async def test_a_lookup_finding_a_connection_in_a_mode_of_its_type_hands_it_to_a_node_listing_none(
    keyring, shipped_types
):
    keyring.rows = {GITHUB_PAT.row_id: GITHUB_PAT}

    found = await look_up(
        'node_1', CredentialDecl('github'), {'connection': WORK}, None, org_id=ORG, levels=(('user', USER),)
    )

    assert found.row_id == GITHUB_PAT.row_id


@pytest.fixture
def matched(stores, monkeypatch):
    """STORE's block names its collection as the connection's url (any non-secret field serves the test)."""
    monkeypatch.setitem(SERVICE['credentials'], 'matches', {'url': 'collection'})


@pytest.mark.asyncio
async def test_a_validation_of_a_connection_for_another_value_is_insufficient_naming_both(matched, keyring):
    check = await _bindings([_node('store_1', collection='docs')])

    message = 'work (yours) is for the url "https://q.example.com", not "docs"'
    assert check.errors == [{'id': 'store_1', 'message': message}]
    assert check.bindings == [
        _entry(
            status='insufficient',
            reason=CONNECTION_MISMATCH,
            message=message,
            level='user',
            connection={'id': 'row-1', 'name': WORK},
        )
    ]


@pytest.mark.asyncio
async def test_a_connection_whose_value_agrees_is_bound(matched, keyring):
    keyring.rows['row-1'] = AccountRef('row-1', 'user', 'qdrant', WORK, '', {'url': 'docs'}, ALLOWED)

    check = await _bindings([_node('store_1', collection='docs')])

    assert check.errors == []
    assert [entry['status'] for entry in check.bindings] == ['bound']


# ==== Targets are names ==============================================================


def test_a_connection_admits_a_bucket_by_its_name_or_a_pattern_it_lists():
    decl = CredentialDecl('buckets', (ScopeField('bucket', 'text', True),))
    buckets = node_scopes(decl, {'bucket': ['logs-a', 'docs']}, 'store_1')
    # Every value of an array setting must be allowed: by its name, or by a pattern the connection lists
    assert not_allowed({'bucket': ['logs-*', 'docs']}, buckets) == []
    assert not_allowed({'bucket': ['*']}, buckets) == []
    assert not_allowed({'bucket': ['docs']}, buckets) == [{'field': 'bucket', 'value': ['logs-a', 'docs']}]


@pytest.mark.parametrize('bucket', ['logs-*', 'logs-?', 'logs-[a]', 'logs-]'])
def test_a_node_that_names_a_target_holding_a_pattern_character_is_refused_naming_the_field(bucket):
    decl = CredentialDecl('buckets', (ScopeField('bucket', 'text', True),))
    with pytest.raises(TaskError) as refused:
        node_scopes(decl, {'bucket': ['docs', bucket]}, 'store_1')

    # The pattern characters are a connection's to write: a node names buckets, and no bucket's name holds one
    assert refused.value.code == TaskError.INVALID_ARGUMENT and refused.value.field == 'store_1'
    assert str(refused.value) == f'Node "store_1": {target_refusal("bucket")}'
    assert bucket not in str(refused.value)


@pytest.fixture
def patterned(stores, keyring):
    """STORE on a connection "contoso" that lists its collections by a pattern alone (``logs-*``)."""
    keyring.rows['row-1'] = AccountRef(
        'row-1',
        'user',
        'qdrant',
        'contoso',
        '',
        {'url': 'https://q.example'},
        {'collection': ['logs-*'], 'access': '*'},
    )


@pytest.mark.asyncio
async def test_a_run_starts_a_node_whose_collection_its_connections_pattern_matches(patterned):
    check = await _bindings([_node('store_1', 'contoso', collection='logs-2026')])

    assert check.errors == []
    assert [entry['status'] for entry in check.bindings] == ['bound']


@pytest.mark.asyncio
async def test_a_run_refuses_a_node_whose_collection_its_connections_pattern_does_not_match(patterned):
    check = await _bindings([_node('store_1', 'contoso', collection='docs')])

    [error] = check.errors
    assert error['message'] == 'contoso (yours) does not allow collection docs'


# ==== What a node needs of its database ("needs", postgres item 14) ==================


def test_a_nodes_declared_need_of_its_database_is_read_and_one_its_type_cannot_meet_refused():
    from ai.credentials.credential_types import parse_type

    from ...credentials.types_fixture import login

    postgres = parse_type('postgres', login())
    service = {'credentials': {'type': 'postgres', 'scopes': [{'field': 'database'}], 'needs': ['pgvector']}}
    schema = {'properties': [{'name': 'database', 'path': 'database', 'type': 'string'}]}
    decl = credential_decl(service, schema, CredentialTypes([postgres]), schemas={'postgres': login()})
    assert decl.needs == ('pgvector',)
    # none declared: none needed
    assert credential_decl(SERVICE, SCHEMA).needs == ()

    # pgvector is a postgres connection's: a qdrant node cannot need it
    with pytest.raises(ValueError, match='names pgvector, which only a postgres connection has, not a qdrant one'):
        credential_decl(_breaking(needs=['pgvector']), SCHEMA)
    for needs in ('pgvector', ['pgvector', 'pgvector'], ['postgis'], [7]):
        with pytest.raises(ValueError, match='is a list of what the node needs of its database, each once: pgvector'):
            credential_decl(_breaking(needs=needs), SCHEMA)


# ==== A database node's run against what its connection allows =======================


def _database_node_scopes(database):
    """What a database node asks of its connection: its database."""
    decl = CredentialDecl('postgres', (ScopeField('database'),), True)
    return node_scopes(decl, {'database': database}, 'db_1')


def test_a_database_node_whose_connection_does_not_list_its_database_is_not_allowed():
    scopes = _database_node_scopes('sales')
    # The run start refuses it: the database is not among those the connection lists
    assert not_allowed({'database': ['reports']}, scopes) == [{'field': 'database', 'value': 'sales'}]
    # Listed by name, it starts. A pattern in the connection's database list admits the names it
    # matches, as on every setting: sa* admits sales and not reports, and * admits any database
    assert not_allowed({'database': ['sales']}, scopes) == []
    assert not_allowed({'database': ['sa*']}, scopes) == []
    assert not_allowed({'database': ['sa*']}, _database_node_scopes('reports')) == [
        {'field': 'database', 'value': 'reports'}
    ]
    assert not_allowed({'database': ['*']}, scopes) == []


# ==== The connection a node runs on (R377) ===========================================


@pytest.mark.asyncio
async def test_the_connection_id_comes_from_the_keyring_and_none_without_one(monkeypatch):
    """A keyring that offers ids gives the row's; one that does not (or none at all) gives none, so none is sent."""
    from ai.modules.task import task_credentials

    class Offers:
        def connection_id(self, row_id):
            return 'c' * 32 if row_id == 'row-1' else 'd' * 32

    monkeypatch.setattr(task_credentials, 'keyring_backend', lambda: Offers())
    assert await task_credentials.connection_id_of('row-1') == 'c' * 32
    monkeypatch.setattr(task_credentials, 'keyring_backend', lambda: object())
    assert await task_credentials.connection_id_of('row-1') is None
    monkeypatch.setattr(task_credentials, 'keyring_backend', lambda: None)
    assert await task_credentials.connection_id_of('row-1') is None


# ==== The refusal's words ==============================================================

#: The tests' store node, as its refusals are worded.
QDRANT = CredentialDecl('qdrant', (ScopeField('collection', 'text', True), ScopeField('access', 'choice')))

#: Every reason, with what its sentence is given and the sentence, to one who may see the connection.
SENTENCES = [
    (NO_CONNECTION_NAME, {}, 'has no connection yet: pick one in its settings, or add one'),
    (NAME_NOT_FOUND, {'name': WORK}, 'no Qdrant connection called "work" is available to you'),
    (CONNECTION_DISABLED, {'name': WORK, 'level': 'user'}, 'work (yours) is disabled'),
    (SIGN_IN_NEEDED, {'name': WORK, 'level': 'team'}, "work (your team's) needs signing in again"),
    (
        NOT_ALLOWED,
        {
            'name': WORK,
            'level': 'org',
            'lacks': [{'field': 'access', 'value': 'write'}, {'field': 'collection', 'value': 'docs'}],
        },
        "work (the organization's) does not allow access write, collection docs",
    ),
    (
        CONNECTION_MISMATCH,
        {'name': WORK, 'level': 'user', 'mismatch': Mismatch('url', 'collection', 'docs', 'https://q.example.com')},
        'work (yours) is for the url "https://q.example.com", not "docs"',
    ),
    (NO_KEYRING, {'name': WORK}, 'no keyring on this server'),
    (UNAVAILABLE, {'name': WORK}, 'the node has no connection of this type in this run'),
]


@pytest.mark.parametrize('reason, given, said', SENTENCES, ids=[reason for reason, _, _ in SENTENCES])
def test_each_reason_is_one_short_sentence_naming_the_nodes_connection_and_no_place(reason, given, said):
    """The sentence a person reads; the entry's reason stays machine-readable, and no menu path is named."""
    text = missing_text(QDRANT, reason, shown=True, **given)

    assert text == said
    assert node_refusal({'node': 'store_1', 'type': 'qdrant', 'text': text}) == f'"store_1" (qdrant: {said})'
    assert 'Settings' not in text and 'Agent Connections' not in text


def test_every_reason_has_its_sentence():
    """A lookup's reasons are said by ``missing_text``; the two consent reasons by the consent check's own words."""
    from ai.modules.task import task_consent

    consent = {'consent_needed', 'admin_consent_needed'}
    assert {reason for reason, _, _ in SENTENCES} == REASON_CODES - consent
    assert set(task_consent._SENTENCES) == consent


def test_a_type_with_no_label_is_named_by_its_own_name(monkeypatch):
    from ai.modules.task import task_credentials

    monkeypatch.setattr(task_credentials, 'credential_types', lambda: {})

    assert missing_text(CredentialDecl('nosuchtype'), NAME_NOT_FOUND, name='X') == (
        'no nosuchtype connection called "X" is available to you'
    )


# ==== What a refusal says of a connection, and to whom ================================

#: A database node: the database it names.
PG = CredentialDecl('postgres', (ScopeField('database'),), True)


@pytest.mark.parametrize(
    ('lacks', 'level', 'shown', 'reason', 'said'),
    [
        ([{'field': 'database', 'value': 'hr'}], 'user', True, NOT_ALLOWED, 'pg (yours) does not allow database hr'),
        (
            [{'field': 'database', 'value': ['hr', 'sales']}],
            'team',
            True,
            NOT_ALLOWED,
            "pg (your team's) does not allow database hr, sales",
        ),
        (
            [{'field': 'database', 'value': None}],
            'org',
            True,
            NOT_ALLOWED,
            "pg (the organization's) does not allow any database",
        ),
        (
            [{'field': 'database', 'value': 'hr'}],
            'team',
            False,
            NOT_ALLOWED,
            "pg (your team's) does not allow everything the node needs",
        ),
        ([], None, False, UNAVAILABLE, 'the node has no connection of this type in this run'),
    ],
    ids=['own', 'a team connection they see, several values', 'no value', 'one they cannot see', 'another persons'],
)
def test_the_refusal_says_what_the_connection_lacks_only_to_one_who_sees_it(lacks, level, shown, reason, said):
    """The sentences, word for word: what a connection lacks to one who sees it, its level to others, nothing on another's run."""
    assert missing_text(PG, reason, name='pg', level=level, shown=shown, lacks=lacks) == said


def test_a_settings_name_is_said_in_words():
    from ai.modules.task import task_credentials

    assert task_credentials.setting_words('bucketName') == 'bucket name'
    assert task_credentials.setting_words('user_principal_name') == 'user principal name'


def _no_home_team():
    """user-a through a key scoped to no one team: no home team, so their own list shows no team's connections."""
    return _caller(USER, dev_team=HOME, teams=(HOME, 'team-2'), endpoints=['acme.*'])


#: The team's connection, which allows the node's names but not its collection. Its own spelling of the name
#: differs from the node's ("work"), so a sentence that names it shows whose words it uses.
TEAM_SHORT = AccountRef('row-2', 'team', 'qdrant', 'Work', '', {}, {'access': '*'})


def _team_short(keyring) -> None:
    """TEAM_SHORT the only connection the name finds: the person holds none of their own."""
    keyring.rows = {TEAM_SHORT.row_id: TEAM_SHORT}


@pytest.mark.asyncio
async def test_a_start_names_a_home_team_connection_its_caller_sees(catalog, engines, stores, keyring):
    """Their own list shows their home team's connection, so the refusal says what it lacks, in the node's words."""
    _team_short(keyring)

    with pytest.raises(TaskError) as refused:
        await _start_told(_proxied(), _stored())

    docs = [{'field': 'collection', 'value': 'docs'}]
    assert _entries(refused.value) == [_missing_entry(level='team', credentialId='row-2', scopes=docs)]
    assert str(refused.value) == (
        'The pipeline needs a credential for "store_1" (qdrant: work (your team\'s) does not allow collection docs)'
    )


@pytest.mark.asyncio
async def test_a_team_connection_its_caller_cannot_see_is_named_by_its_level_alone(catalog, engines, stores, keyring):
    """No home team on the key: the run still looks in team-1, whose connections the caller's own list does not show."""
    _team_short(keyring)

    with pytest.raises(TaskError) as refused:
        await _start_told(_proxied(), _stored(), _no_home_team())

    assert _entries(refused.value) == [_missing_entry(level='team', scopes=FULL_NEEDS)]
    assert str(refused.value) == TEAM_HIDDEN
    assert 'Work' not in str(refused.value) and 'row-2' not in str(refused.value)


def _team_deployment() -> DeploymentRef:
    """The team publication the tests' team runs resolve through."""
    return DeploymentRef(org_id=ORG, team_id=f'=team/{HOME}', project_id='docBrain')


async def _team_run(ts, *, user='', trigger='', pipeline=None):
    """A team-owned run of ``pipeline`` (the tests' by default): a caller's on the team rung, or one no person is told of."""
    result = await ts.start_task(
        {'command': 'execute', 'arguments': {'pipeline': copy.deepcopy(pipeline) if pipeline else _stored()}},
        MagicMock(),
        client_id=user,
        user_id=user,
        team_id=HOME,
        org_id=ORG,
        owner_kind='team',
        rung='team',
        developer_id='acme',
        caller_id=user,
        trigger=trigger,
        deployment=_team_deployment(),
    )
    return ts._task_control[result['token']]


@pytest.mark.asyncio
async def test_a_restart_by_another_member_names_nothing_of_the_callers_own_connection(
    catalog, engines, stores, keyring, released
):
    """user-b restarts user-a's team control: the lookup is user-a's, so user-b is told nothing of its connection."""
    ts = _proxied()
    control = await _team_run(ts, user=USER)
    # user-a's own connection, which only user-a's list shows, no longer allows the collection
    keyring.rows['row-1'] = AccountRef('row-1', 'user', 'qdrant', WORK, '', {}, {'access': '*'})

    with pytest.raises(TaskError) as refused:
        await _restart(ts, control, _stored(), user='user-b')

    assert _entries(refused.value) == [UNAVAILABLE_ENTRY]
    assert str(refused.value) == ANOTHER_PERSON
    # The run's own person restarting it is told what their own connection lacks
    with pytest.raises(TaskError) as own:
        await _restart(ts, control, _stored(), user=USER)
    assert _entries(own.value)[0]['credentialId'] == 'row-1'
    assert str(own.value) == LACKS_DOCS.format(node='store_1')


@pytest.mark.asyncio
async def test_the_runs_own_person_signed_into_another_org_is_told_as_another_person(
    catalog, engines, stores, keyring, released
):
    """user-a restarts their own org-1 sent run while signed into org-2: that org's list shows nothing of org-1's."""
    ts = _proxied()
    control = await _start_told(ts, _stored())
    assert control.owner_kind == 'user' and control.orgId == ORG
    # user-a's own org-1 connection, which their org-1 list shows, no longer allows the collection
    keyring.rows['row-1'] = AccountRef('row-1', 'user', 'qdrant', WORK, '', {}, {'access': '*'})
    conn = MagicMock()
    conn._account_info = _caller(USER, org='org-2', teams=('team-9',), dev_team='team-9')
    request = {'arguments': {'token': control.control_id, 'pipeline': copy.deepcopy(_stored())}}

    with pytest.raises(TaskError) as refused:
        await ts.restart_task(request, conn=conn)

    assert _entries(refused.value) == [UNAVAILABLE_ENTRY]
    assert str(refused.value) == ANOTHER_PERSON
    # Signed into org-1, the same person is told what their own connection lacks
    own = MagicMock()
    own._account_info = _caller(USER)
    with pytest.raises(TaskError) as told:
        await ts.restart_task(request, conn=own)
    assert _entries(told.value)[0]['credentialId'] == 'row-1'


async def _run_refusal(path: str, ts, keyring) -> TaskError:
    """The refusal a run path gives for a connection its person told may not see, as raised."""
    if path == 'restart':
        control = await _team_run(ts, user=USER)
        keyring.rows['row-1'] = AccountRef('row-1', 'user', 'qdrant', WORK, '', {}, {'access': '*'})
        with pytest.raises(TaskError) as refused:
            await _restart(ts, control, _stored(), user='user-b')
        return refused.value
    _team_short(keyring)
    with pytest.raises(TaskError) as refused:
        if path == 'start':
            await _start_told(ts, _stored(), _no_home_team())
        else:
            await _team_run(ts, trigger={'run-now': 'manual', 'scheduled': 'schedule'}[path])
    return refused.value


async def _refused_entry(path: str, ts, keyring) -> tuple:
    """The structured entry one path gives for a connection its person told may not see, and the node's sentence."""
    if path != 'validation':
        refusal = await _run_refusal(path, ts, keyring)
        return _entries(refusal)[0], _bare(str(refusal))

    # A validation: the same team connection, for a person whose own list does not show it
    _team_short(keyring)
    check = await _bindings([_node('store_1')], told=_no_home_team())
    binding = dict(check.bindings[0])
    # The validation's entry names the connection by ``connection``, and what it needs by ``missing``
    binding['scopes'] = binding.pop('missing')
    assert binding['message'] == check.errors[0]['message']
    return binding, check.errors[0]['message']


@pytest.mark.asyncio
@pytest.mark.parametrize('path', ['start', 'restart', 'run-now', 'scheduled', 'validation'])
async def test_a_refusal_for_one_who_cannot_see_the_connection_carries_no_id_and_nothing_it_lacks(
    catalog, engines, stores, keyring, released, path
):
    """No connection id on any path; the node's whole needs from the .pipe, or on another's run no scopes at all."""
    entry, text = await _refused_entry(path, _proxied(), keyring)

    assert 'credentialId' not in entry and 'connection' not in entry
    if path == 'restart':
        assert entry == UNAVAILABLE_ENTRY and text == _bare(ANOTHER_PERSON)
    else:
        assert entry['scopes'] == FULL_NEEDS and entry['level'] == 'team' and text == _bare(TEAM_HIDDEN)


@pytest.mark.asyncio
@pytest.mark.parametrize('path', ['start', 'restart', 'run-now', 'scheduled'])
async def test_a_hidden_connections_entry_text_is_the_message_sentence_and_names_nothing_of_the_row(
    catalog, engines, stores, keyring, released, path
):
    """The entry's own sentence is built from the same reduced entry: no connection id, its own name, or any scope."""
    refusal = await _run_refusal(path, _proxied(), keyring)
    [entry] = refusal.wire_fields()['missing']

    assert str(refusal) == f'The pipeline needs a credential for {node_refusal(entry)}'
    assert entry['label'] == 'Qdrant' and 'store_1' not in entry['text']
    for hidden in ('row-1', 'row-2', 'Work', *(need['value'] for need in FULL_NEEDS)):
        assert hidden not in entry['text'], hidden


@pytest.mark.asyncio
async def test_a_submit_by_name_through_the_trusted_dispatch_tells_its_caller_what_their_own_list_shows(
    catalog, engines, stores, keyring, released, deployments
):
    """
    submit(name) on a team publication: resolve_target starts it through start_server_task_as_team.

    The caller's session rides that dispatch (``caller_account``) to the start, so the refusal is told to
    them: their home team's connection, which their own list shows, is named with what it lacks.
    """
    deployments.deploy('=team/team-1', pipeline=_stored())
    _team_short(keyring)

    with pytest.raises(TaskError) as refused:
        await sharing._resolve(_proxied(), sharing.ADDRESS, _caller(USER), 'task.data')

    [entry] = _entries(refused.value)
    assert entry['credentialId'] == TEAM_SHORT.row_id
    assert entry['scopes'] == [{'field': 'collection', 'value': 'docs'}]


@pytest.mark.asyncio
@pytest.mark.parametrize('trigger', ['manual', 'schedule'], ids=['run-now', 'scheduled'])
async def test_a_run_through_the_trusted_dispatch_with_no_caller_names_no_connection(
    catalog, engines, stores, keyring, released, deployments, trigger
):
    """
    A run-now (cmd_pipe) and a scheduled run (the scheduler) start through start_server_task_as_team with no caller.

    Neither passes a ``caller_account`` (pinned in test_cmd_deploy and test_task_scheduler), so no person
    is told: even the team's own connection is named by its level alone, and the entry asks the node's
    whole needs.
    """
    from ai.modules.task.task_control import unattended_attribution
    from ai.modules.task.task_server_facade import start_server_task_as_team

    _team_short(keyring)
    pipeline = _stored()
    pipeline['source'] = 'webhook_1'

    with pytest.raises(TaskError) as refused:
        await start_server_task_as_team(
            _proxied(),
            pipeline,
            attribution=unattended_attribution('=team/team-1', org_id=ORG, billing_stamp=HOME),
            deployment=DeploymentRef(org_id=ORG, team_id='=team/team-1', project_id='acme.docBrain'),
            trigger=trigger,
        )

    assert _entries(refused.value) == [_missing_entry(level='team', scopes=FULL_NEEDS)]
    assert str(refused.value) == TEAM_HIDDEN


@pytest.mark.asyncio
async def test_a_key_scoped_to_endpoints_is_told_no_connection_since_it_may_list_none(
    catalog, engines, stores, keyring, released, deployments
):
    """A key whose endpoints scope may not send rrext_credentials lists nothing, so its refusal names nothing."""
    from ai.modules.task import task_credentials

    scoped = _caller(USER, endpoints=['acme.docBrain.*'])
    assert await task_credentials.levels_seen(scoped) == frozenset()
    # Its submit by name of a team publication, the run its scope admits: the home team's connection, which the
    # same person's unscoped session is told of (the submit-by-name test above), is named by its level alone
    deployments.deploy('=team/team-1', pipeline=_stored())
    _team_short(keyring)

    with pytest.raises(TaskError) as refused:
        await sharing._resolve(_proxied(), sharing.ADDRESS, scoped, 'task.data')

    assert _entries(refused.value) == [_missing_entry(level='team', scopes=FULL_NEEDS)]
    assert str(refused.value) == TEAM_HIDDEN


#: Two team connections short of the node's values: one lacks its collection, the other its access.
TEAM_NO_TARGET = AccountRef('row-2', 'team', 'qdrant', WORK, '', {}, {'access': '*'})
TEAM_NO_READ = AccountRef('row-2', 'team', 'qdrant', WORK, '', {}, {'collection': ['docs']})


@pytest.mark.asyncio
async def test_a_hidden_connection_is_told_alike_whatever_it_lacks(catalog, engines, stores, keyring, released):
    """What a connection the person cannot view lacks is the connection's: the same refusal either way."""

    async def told(row: AccountRef) -> tuple:
        keyring.rows = {row.row_id: row}
        with pytest.raises(TaskError) as refused:
            await _start_told(_proxied(), _stored(), _no_home_team())
        check = await _bindings([_node('store_1')], told=_no_home_team())
        return refused.value.wire_fields(), str(refused.value), check.bindings, check.errors

    no_target, no_read = await told(TEAM_NO_TARGET), await told(TEAM_NO_READ)

    assert no_target == no_read
    wire, message, bindings, _errors = no_target
    assert wire['missing'][0]['reason'] == NOT_ALLOWED and 'credentialId' not in wire['missing'][0]
    assert wire['missing'][0]['scopes'] == FULL_NEEDS
    assert bindings[0]['status'] == 'insufficient' and 'connection' not in bindings[0]
    assert 'collection docs' not in message and 'access readonly' not in message


@pytest.mark.asyncio
async def test_a_validation_told_no_person_names_no_connection(catalog, engines, stores, keyring):
    """``told`` left out is no one: even the validating user's home-team connection is named by its level alone."""
    _team_short(keyring)

    check = await check_credentials([_node('store_1')], org_id=ORG, user_id=USER, team_id=HOME)

    [binding] = check.bindings
    assert binding['status'] == 'insufficient' and binding['level'] == 'team' and 'connection' not in binding
    assert binding['missing'] == FULL_NEEDS
    assert 'row-2' not in json.dumps(check.errors) and 'Work' not in json.dumps(check.errors)


def _two_team_session():
    """user-a, home team-1, and admin of team-2 by the team's stored permission."""
    session = _caller(USER, teams=(HOME, 'team-2'))
    for team in session.organization['teams']:
        if team['id'] == 'team-2':
            team['permissions'] = [*team['permissions'], 'team.admin']
    return session


@pytest.mark.asyncio
async def test_levels_seen_are_the_list_commands_reach_under_an_accounts_own_scope_rule(monkeypatch):
    """The account's scope rule decides the administered teams, as for the list itself: a refusal there hides that team."""
    from ai.modules.task import task_credentials
    from ai.modules.task.commands import cmd_credentials

    session = _two_team_session()
    assert ('team', 'team-2') in await task_credentials.levels_seen(session)

    async def refuses_team_two(conn, kind, owner):
        # Another account implementation: it refuses team-2, and reads the session from the connection
        assert conn._account_info is session
        return 'not an admin here' if (kind, owner) == ('team', 'team-2') else None

    monkeypatch.setattr(cmd_credentials.account, 'credential_scope_refusal', refuses_team_two)
    seen = await task_credentials.levels_seen(session)

    assert ('team', 'team-2') not in seen
    assert {('user', USER), ('team', HOME), ('org', ORG)} <= seen


@pytest.mark.asyncio
async def test_a_scope_rule_that_fails_names_no_connection_and_says_so_in_the_servers_log(
    catalog, engines, stores, keyring, released, monkeypatch
):
    """An account whose scope rule raises (its database down): nothing is named, and one log line gives the error's type."""
    from ai.modules.task import task_credentials
    from ai.modules.task.commands import cmd_credentials

    async def database_down(conn, kind, owner):
        raise ConnectionError('db-host-7 refused: row-2')

    monkeypatch.setattr(cmd_credentials.account, 'credential_scope_refusal', database_down)
    warned: List[str] = []
    monkeypatch.setattr('ai.modules.task.task_credentials.warning', warned.append)
    # The caller's own home-team connection, which they would see by name
    _team_short(keyring)

    assert await task_credentials.levels_seen(_caller(USER)) == frozenset()
    with pytest.raises(TaskError) as refused:
        await _start_told(_proxied(), _stored())

    assert _entries(refused.value) == [_missing_entry(level='team', scopes=FULL_NEEDS)]
    assert warned and all(
        line == 'The connections a refusal may name were not read: ConnectionError' for line in warned
    )
    assert not any('row-2' in line or 'db-host' in line for line in warned)


# ==== Another person's run: one entry, whatever their lookup found ====================

#: user-a's own connection, for the collection their node names (``matched`` compares its url with it).
FOR_DOCS = AccountRef('row-1', 'user', 'qdrant', WORK, '', {'url': 'docs'}, ALLOWED)

#: What each outcome of user-a's lookup makes of FOR_DOCS once their team control runs.
OUTCOMES = {
    'none at all': None,
    'disabled': dataclasses.replace(FOR_DOCS, status='disabled'),
    'needs signing in': dataclasses.replace(FOR_DOCS, status='auth_required'),
    'not allowed': dataclasses.replace(FOR_DOCS, scopes={'access': '*'}),
    'wrong connection': dataclasses.replace(FOR_DOCS, fields={'url': 'https://q.example.com'}),
}


def _docs(node_id: str = 'store_1', name: str = WORK) -> Dict[str, Any]:
    """A STORE node that writes its collection out, so ``matched`` compares it with its connection's url."""
    return _node(node_id, name, collection='docs')


def _come_to(keyring, outcome: str) -> None:
    """user-a's "work", which ran as FOR_DOCS, as it stands after ``outcome``."""
    row = OUTCOMES[outcome]
    if row is None:
        keyring.rows.pop('row-1', None)
    else:
        keyring.rows['row-1'] = row


async def _another_persons_refusal(keyring, outcome: str) -> TaskError:
    """user-b restarts user-a's team control once user-a's lookup came to ``outcome``: the refusal user-b gets."""
    keyring.rows = {'row-1': FOR_DOCS}
    ts = _proxied()
    control = await _team_run(ts, user=USER, pipeline=_stored(_docs()))
    _come_to(keyring, outcome)
    with pytest.raises(TaskError) as refused:
        await _restart(ts, control, _stored(_docs()), user='user-b')
    return refused.value


@pytest.mark.asyncio
async def test_on_another_persons_run_every_outcome_is_one_byte_identical_entry(
    catalog, engines, matched, keyring, released
):
    """None at all, disabled, signed out, too little access and another value: user-b cannot tell them apart."""
    refusals = {outcome: await _another_persons_refusal(keyring, outcome) for outcome in OUTCOMES}

    told = {
        outcome: (error.code, str(error), json.dumps(error.wire_fields(), sort_keys=True))
        for outcome, error in refusals.items()
    }
    assert len(set(told.values())) == 1, told
    error = refusals['wrong connection']
    assert error.code == TaskError.AUTH_REQUIRED
    assert _entries(error) == [UNAVAILABLE_ENTRY]
    assert str(error) == ANOTHER_PERSON
    # Nothing of user-a's connection: not its field or its value, or its id
    assert not any(word in str(error) for word in ('url', 'q.example.com', 'row-1'))


@pytest.mark.asyncio
async def test_on_another_persons_run_a_wrong_connection_joins_the_refusal_and_the_rest_are_checked(
    catalog, engines, matched, keyring, released
):
    """A wrong connection does not stop the run's checks there: every node is one entry, the same but for its id."""
    second = AccountRef('row-4', 'user', 'qdrant', 'second', '', {'url': 'docs'}, ALLOWED)
    keyring.rows = {'row-1': FOR_DOCS, 'row-4': second}
    pipeline = _stored(_docs('store_1'), _docs('store_2', 'second'))
    ts = _proxied()
    control = await _team_run(ts, user=USER, pipeline=pipeline)
    # store_1's connection is for another url now; store_2's no longer allows its collection
    _come_to(keyring, 'wrong connection')
    keyring.rows['row-4'] = dataclasses.replace(second, scopes={'access': '*'})

    with pytest.raises(TaskError) as refused:
        await _restart(ts, control, pipeline, user='user-b')

    assert refused.value.code == TaskError.AUTH_REQUIRED
    assert _entries(refused.value) == [UNAVAILABLE_ENTRY, _missing_entry('store_2', UNAVAILABLE, 'second')]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'outcome, reason, level',
    [
        ('a person holds one', NAME_NOT_FOUND, None),
        ('none at all', NAME_NOT_FOUND, None),
        ('the teams disabled', CONNECTION_DISABLED, 'team'),
    ],
)
async def test_a_team_run_no_one_is_told_of_names_the_teams_connection_by_its_level_alone(
    catalog, engines, stores, keyring, outcome, reason, level
):
    """A run-now of a team publication: a person's connection is never looked at; the team's keeps its own reason."""
    if outcome == 'none at all':
        keyring.rows = {}
    elif outcome == 'the teams disabled':
        keyring.rows = {TEAM_ROW.row_id: dataclasses.replace(TEAM_ROW, status='disabled')}

    with pytest.raises(TaskError) as refused:
        await _team_run(_proxied(), trigger='manual')

    assert refused.value.code == TaskError.AUTH_REQUIRED
    assert _entries(refused.value) == [_missing_entry(reason=reason, **({'level': level} if level else {}))]
    assert 'row-' not in str(refused.value)


@pytest.mark.asyncio
async def test_a_person_run_no_one_is_told_of_gives_the_one_entry_for_their_own_connection(
    catalog, engines, stores, keyring, deployments, monkeypatch
):
    """An @me publication's run started with no one told: its person's own connection is no one else's to hear of."""

    async def member_home_team(org_id, user_id):
        return HOME if (org_id, user_id) == (ORG, USER) else ''

    monkeypatch.setattr(deployments, 'member_home_team', member_home_team, raising=False)
    keyring.rows['row-1'] = AccountRef('row-1', 'user', 'qdrant', WORK, '', {}, {'access': '*'})
    ts = _proxied()

    with pytest.raises(TaskError) as refused:
        await ts.start_task(
            {'command': 'execute', 'arguments': {'pipeline': _stored()}},
            MagicMock(),
            client_id=USER,
            user_id=USER,
            team_id=HOME,
            org_id=ORG,
            owner_kind='user',
            rung='me',
            developer_id='acme',
            deployment=DeploymentRef(org_id=ORG, team_id=f'=user/{USER}', project_id='docBrain'),
        )

    assert _entries(refused.value) == [UNAVAILABLE_ENTRY]
    assert str(refused.value) == ANOTHER_PERSON


@pytest.mark.asyncio
async def test_no_keyring_on_the_server_is_said_to_anyone(catalog, engines, stores, keyring):
    """A server with no keyring is no one's lookup, so even a run no one is told of says so."""
    set_keyring_backend(None)

    with pytest.raises(TaskError) as refused:
        await _team_run(_proxied(), trigger='manual')

    assert [entry['reason'] for entry in _entries(refused.value)] == [NO_KEYRING]


@pytest.mark.asyncio
@pytest.mark.parametrize('where', ['lookup', 'connection_id'])
async def test_a_damaged_keyring_refuses_with_auth_required_and_no_host_path(
    catalog, engines, stores, keyring, monkeypatch, where
):
    """A keyring fault becomes TASK_AUTH_REQUIRED (NO_KEYRING) without host paths and logs a server warning."""
    from ai.credentials.keyring import CredentialsFileError
    from ai.modules.task import task_credentials

    logged = []
    monkeypatch.setattr(task_credentials, 'warning', logged.append)
    path = '/srv/secret-host-path/credentials.key'

    def damaged(*args, **kwargs):
        raise CredentialsFileError(f'The keyring key file {path} is missing')

    keyring.rows = {TEAM_ROW.row_id: TEAM_ROW}
    if where == 'lookup':
        keyring.named = damaged
    else:
        keyring.connection_id = damaged

    with pytest.raises(TaskError) as refused:
        await _team_run(_proxied(), trigger='manual')

    assert refused.value.code == TaskError.AUTH_REQUIRED
    assert path not in str(refused.value)
    assert [entry['reason'] for entry in _entries(refused.value)] == [NO_KEYRING]
    assert any('keyring' in msg.lower() and path in msg for msg in logged)


#: The team's connection, for another url than the collection the node names.
TEAM_ELSEWHERE = AccountRef('row-2', 'team', 'qdrant', 'Work', '', {'url': 'https://t.example.com'}, ALLOWED)

#: The mismatch refusal that names the connection's level alone.
TEAM_ELSEWHERE_SAID = 'The pipeline needs a credential for "store_1" (qdrant: work (your team\'s) is for another url)'


def _team_elsewhere(keyring) -> None:
    """TEAM_ELSEWHERE the only connection the name finds: the person holds none of their own."""
    keyring.rows = {TEAM_ELSEWHERE.row_id: TEAM_ELSEWHERE}


def _names_nothing_of_the_row(text: str) -> bool:
    """Whether a refusal holds neither the team connection's own spelling of its name nor its value."""
    return 'Work' not in text and 't.example.com' not in text


@pytest.mark.asyncio
async def test_a_run_no_one_is_told_of_names_the_level_of_a_connection_for_another_value_alone(
    catalog, engines, matched, keyring
):
    _team_elsewhere(keyring)

    with pytest.raises(TaskError) as refused:
        await _team_run(_proxied(), trigger='manual', pipeline=_stored(_docs()))

    assert refused.value.code == TaskError.AUTH_REQUIRED
    assert _entries(refused.value) == [_missing_entry(reason=CONNECTION_MISMATCH, level='team')]
    assert str(refused.value) == TEAM_ELSEWHERE_SAID and _names_nothing_of_the_row(str(refused.value))


@pytest.mark.asyncio
async def test_a_start_whose_caller_cannot_view_the_team_connection_names_its_level_alone(
    catalog, engines, matched, keyring
):
    _team_elsewhere(keyring)

    with pytest.raises(TaskError) as refused:
        await _start_told(_proxied(), _stored(_docs()), _no_home_team())

    assert _entries(refused.value) == [_missing_entry(reason=CONNECTION_MISMATCH, level='team')]
    assert str(refused.value) == TEAM_ELSEWHERE_SAID and _names_nothing_of_the_row(str(refused.value))


@pytest.mark.asyncio
async def test_a_validation_whose_person_cannot_view_the_team_connection_names_its_level_alone(matched, keyring):
    """The entry keeps its code, connection_mismatch; its words name the level alone."""
    _team_elsewhere(keyring)

    check = await _bindings([_docs()], told=_no_home_team())

    said = _bare(TEAM_ELSEWHERE_SAID)
    assert check.errors == [{'id': 'store_1', 'message': said}]
    assert check.bindings == [_entry(status='insufficient', reason=CONNECTION_MISMATCH, message=said, level='team')]


@pytest.mark.asyncio
async def test_a_publication_whose_scheduled_run_is_refused_for_credentials_still_serves_a_caller(
    catalog, engines, stores, keyring, released, deployments
):
    """
    R590: the scheduler pauses a schedule its unattended run cannot start for credentials, and leaves the
    deployment serving, because a caller's run looks the name up on the caller's own levels.

    The team holds no connection of the name, so the run a schedule starts (no caller) is refused; the same
    publication, called by name by a person whose own connection the node can use, starts.
    """
    from ai.modules.task.task_control import unattended_attribution
    from ai.modules.task.task_server_facade import start_server_task_as_team

    deployments.deploy('=team/team-1', pipeline=_stored())
    pipeline = _stored()
    pipeline['source'] = 'webhook_1'

    # The scheduled run: no person, the team and the org hold nothing of the name
    with pytest.raises(TaskError) as refused:
        await start_server_task_as_team(
            _proxied(),
            pipeline,
            attribution=unattended_attribution('=team/team-1', org_id=ORG, billing_stamp=HOME),
            deployment=DeploymentRef(org_id=ORG, team_id='=team/team-1', project_id='acme.docBrain'),
            trigger='schedule',
        )
    assert refused.value.code == TaskError.AUTH_REQUIRED
    assert _entries(refused.value) == [_missing_entry(reason=NAME_NOT_FOUND)]

    # A caller of the same publication, with a connection of their own: it runs
    control = await sharing._resolve(_proxied(), sharing.ADDRESS, _caller(USER), 'task.data')
    assert control is not None and control.live
    assert control.credentials['store_1'].account == ROW


@pytest.mark.asyncio
async def test_keyless_pipeline_starts_without_loading_credentials_file_module(catalog, engines, monkeypatch):
    """A server whose credentials_file module cannot load keeps its no-keyring fallback for keyless pipelines."""
    import sys

    monkeypatch.setitem(sys.modules, 'ai.credentials.credentials_file', None)

    keyless = {
        'schema': 2,
        'project_id': 'proj-keyless',
        'source': 'webhook_1',
        'components': [{'id': 'webhook_1', 'provider': 'rocketride.webhook', 'config': {}}],
    }
    control = await _start(_proxied(), keyless)
    assert control.live and control.control_id
