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

A node whose service declares a ``credentials`` block runs on the keyring row
a level chose for it: the ``.pipe`` names none. When a spec is put on a
control the server resolves each such node's row (the person's own choice,
else their home team's, else the org's; nothing is chosen for anyone), its
scopes (catalog
names that travel in the label, and targets read from its config that never
do) and the value its config carries under the reserved key ``credential``,
which names the control. The stored config never holds that value, a
pipeline that writes the key is refused, and every node with no row is named
in one refusal. What each node needs is recorded as the pipeline's
requirements, a refused run's too. The global key hashes the value, so a control with a
credential gets an IGlobal of its own while two controls without one still
share.
"""

from __future__ import annotations

import copy
import json
import re
import threading
from typing import Any, Dict, List
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
import rocketlib
from rocketride.types.task import TASK_STATE

from ai.common import node_config
from ai.egress.credential_types import CredentialTypes, load_credential_types
from ai.egress.keyring import AccountRef, set_keyring_backend
from ai.common.scopes import target_refusal
from ai.modules.task import task_engine
from ai.modules.task.launcher.base import LaunchLine
from ai.modules.task.task_engine import TaskEngine
from ai.modules.task.task_control import TaskControl, global_key_of
from ai.modules.task.task_credentials import (
    PER_CALL_SCOPE,
    REASON_LISTS_NOTHING,
    REASON_NEEDS_ACCESS,
    REASON_NO_KEYRING,
    REASON_CHOICE_UNUSABLE,
    REASON_NONE,
    REASON_NOT_CHOSEN,
    KEYRING_SILENT,
    LITERAL_RULE,
    MAX_PIPELINE_KEY,
    CredentialDecl,
    CredentialMissing,
    NodeCredential,
    NodeScopes,
    ScopeField,
    ScopeFromEnvironment,
    ScopeMap,
    check_credentials,
    credential_decl,
    env_scope_refusals,
    is_dev_key,
    ladder_account,
    needs_beyond,
    node_scopes,
    requirement,
    pipeline_key,
    pipeline_key_for,
    pipeline_requirements,
    read_scopes,
    record_requirements,
    select_account,
)
from ai.modules.task.types import TaskError

from . import test_global_key as global_key_tests
from . import test_task_engine_sharing as sharing
from .test_restart_in_place import _restart
from .test_task_engine_sharing import _caller, _pipeline, _publish, _server, _start

# The real start, captured before the engines fixture replaces it
_REAL_START = TaskEngine.start_task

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
STORE = 'store_q'

#: Its credentials block, a reference to the shared qdrant type: a fixed name, a field value and a field map.
BLOCK = {
    'type': 'qdrant',
    'scopes': [
        'read',
        {'field': 'collection'},
        {'field': 'access', 'map': {'readonly': ['points_read'], 'write': ['points_read', 'points_write']}},
    ],
}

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

#: What the tests' connections allow: every name the node may ask for, and the collections the tests use.
ALLOWED = ('read', 'points_read', 'points_write', 'docs', 'stinky', 'other')

#: The rows the tests' keyring holds: a person's own, their home team's and the org's.
ROW = AccountRef('row-1', 'user', 'qdrant', 'work', '', {'url': 'https://q.example.com'}, ALLOWED)
OTHER_ROW = AccountRef('row-2', 'team', 'qdrant', 'team-store', '', {'url': 'https://t.example.com'}, ALLOWED)
ORG_ROW = AccountRef('row-3', 'org', 'qdrant', 'org-store', '', {'url': 'https://o.example.com'}, ALLOWED)

#: A second row of the person's own, for a choice that changes.
SECOND_ROW = AccountRef('row-2', 'user', 'qdrant', 'second', '', {'url': 'https://s.example.com'}, ALLOWED)

#: The key the choices and requirements of a dev run of the tests' pipeline are kept under.
DEV_KEY = 'dev:docBrain'

#: The refusal of a node whose own connection, which its person sees, does not list its collection "docs".
LACKS_DOCS = (
    'The pipeline needs a credential for "{node}" (qdrant: your Qdrant connection chosen for it does not list '
    'collection docs; add it to that connection, or choose another)'
)

#: The refusal of a node whose connection its team chose, which the person told cannot view (case 6).
TEAM_HIDDEN = (
    'The pipeline needs a credential for "store_1" (qdrant: the Qdrant connection your team chose for it does not '
    "allow everything the node needs; ask that team's admin to change it, or choose a connection of your own)"
)

#: The refusal told to someone other than the run's person, whatever their ladder found: nothing of it (case 7).
ANOTHER_PERSON = (
    'The pipeline needs a credential for "store_1" (qdrant: the node has no connection of this type in this run)'
)

#: Everything the tests' default node needs, from the .pipe: what a refusal lists to anyone who may not see its row.
FULL_NEEDS = ['read', 'points_read', 'docs']

#: The one entry of a node on another person's ladder, whatever that ladder found.
UNAVAILABLE = {'node': 'store_1', 'type': 'qdrant', 'reason': 'no connection in this run', 'scopes': FULL_NEEDS}


class _Keyring:
    """
    An in-memory keyring: rows, each level's choices, requirements, and every call with the thread it ran on.

    ``everyone`` is a row every person has chosen for every node (the
    tests that are not about choosing run on it); None for no such choice.
    """

    def __init__(self, *rows: AccountRef, everyone: Any = None) -> None:
        self.rows: Dict[str, AccountRef] = {row.row_id: row for row in rows}
        self.choices: Dict[tuple, str] = {}
        self.everyone = everyone
        self.needs: Dict[tuple, List[Dict[str, Any]]] = {}
        self.calls: List[tuple] = []
        self.threads = set()

    def _note(self, name: str, **arguments: Any) -> None:
        self.calls.append((name, arguments))
        self.threads.add(threading.get_ident())

    def get(self, row_id):
        self._note('get', row_id=row_id)
        return self.rows.get(row_id)

    def usable(self, *, org_id, user_id, team_id, provider):
        self._note('usable', org_id=org_id, user_id=user_id, team_id=team_id, provider=provider)
        # Another type's row too: the server must never count it
        return [row for row in self.rows.values()] + [AccountRef('row-x', 'org', 'openai', 'llm', '', {}, ())]

    def secret(self, row_id):
        raise AssertionError('a control never reads a secret: only the proxy does')

    def choice(self, *, org_id, owner_kind, owner_id, pipeline_key, node_id):
        self._note('choice', owner_kind=owner_kind, owner_id=owner_id, pipeline_key=pipeline_key, node_id=node_id)
        chosen = self.choices.get((org_id, owner_kind, owner_id, pipeline_key, node_id))
        return chosen or (self.everyone if owner_kind == 'user' else None)

    def set_choice(self, **arguments):
        raise AssertionError('a run never keeps a choice: only a person does')

    def choose(self, kind: str, owner: str, node_id: str, row_id: str, key: str = DEV_KEY) -> None:
        """Keep one level's choice, as ``rrext_credentials`` ``choose`` would have."""
        self.choices[('org-1', kind, owner, key, node_id)] = row_id

    def put_requirements(self, *, org_id, pipeline_key, nodes, recorded_by=None):
        self._note('put_requirements', org_id=org_id, pipeline_key=pipeline_key, recorded_by=recorded_by)
        self.needs[self._needs_key(org_id, pipeline_key, recorded_by)] = [dict(node) for node in nodes]

    def requirements(self, *, org_id, pipeline_key=None):
        self._note('requirements', org_id=org_id, pipeline_key=pipeline_key)
        return [
            {'pipeline_key': held[1], 'recorded_by': held[2] if len(held) > 2 else None, **node}
            for held, nodes in self.needs.items()
            if held[0] == org_id and pipeline_key in (None, held[1])
            for node in nodes
        ]

    @staticmethod
    def _needs_key(org_id, pipeline_key, recorded_by):
        """``(org, key)`` for rows recorded for nobody, ``(org, key, person)`` for a person's."""
        return (org_id, pipeline_key) if recorded_by is None else (org_id, pipeline_key, recorded_by)

    def named(self, name: str) -> List[Dict[str, Any]]:
        """The arguments of every call of one name, in order."""
        return [arguments for called, arguments in self.calls if called == name]


class _Egress:
    """The running egress service, as far as a control reads it: each node's value, and every forget."""

    #: The types it serves: the tests' store's, and the LLM nodes'
    SERVED = (
        'qdrant',
        'openai',
        'anthropic',
        'gemini',
        'mistral',
        'xai',
        'perplexity',
        'deepseek',
        'dashscope',
        'openai_compatible',
        'nebius',
    )

    def __init__(self) -> None:
        self.forgotten: List[str] = []

    def forget_control(self, control_id):
        self.forgotten.append(control_id)


@pytest.fixture
def stores(catalog, monkeypatch):
    """The small catalog with STORE beside its nodes: defaults, a credentials block and a schema."""
    monkeypatch.setitem(sharing.DEFAULTS, STORE, {'collection': 'docs', 'access': 'readonly', 'k': 3})
    monkeypatch.setitem(sharing.PATHS, STORE, f'nodes.{STORE}')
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
def keyring(monkeypatch):
    """
    The registered keyring, holding ROW, which every person chose for every node; removed after.

    A published or app key's rows are the served-versions recompute's
    (``served_requirements``), which a run only asks for: each ask is
    recorded in ``ring.recomputes`` as ``(org, key)``.
    """
    from ai.modules.task import served_requirements

    ring = _Keyring(ROW, everyone=ROW.row_id)
    ring.recomputes = []
    ring.publishers = []

    async def on_run(org_id, key, served_org=''):
        ring.recomputes.append((org_id, key))
        ring.publishers.append(served_org)

    monkeypatch.setattr(served_requirements, 'on_run', on_run)
    set_keyring_backend(ring)
    yield ring
    set_keyring_backend(None)


def _node(node_id: str = 'store_1', **config: Any) -> Dict[str, Any]:
    """A STORE component reading the webhook's questions."""
    return {'id': node_id, 'provider': STORE, 'config': config, 'input': [{'lane': 'questions', 'from': 'webhook_1'}]}


def _stored(*nodes: Dict[str, Any], project_id: str = 'docBrain') -> Dict[str, Any]:
    """The webhook -> prompt pipeline with STORE nodes beside the prompt (one by default)."""
    pipeline = _pipeline(project_id=project_id)
    pipeline['components'].extend(nodes or [_node()])
    return pipeline


def _proxied():
    """A TaskServer shell with an egress service running."""
    ts = _server()
    ts._egress = _Egress()
    return ts


def _wire(error: TaskError) -> Dict[str, Any]:
    """
    A refusal's wire fields, each ``missing`` entry's own sentence checked and set aside.

    Every entry carries ``text``, the sentence the message joins for it: checked here to be
    exactly one of the message's parts, then left out so the entries compare as they did.
    """
    fields = dict(error.wire_fields())
    if 'missing' in fields:
        message = str(error)
        for entry in fields['missing']:
            assert entry['text'].startswith(f'"{entry["node"]}" ({entry["type"]}: ') and entry['text'] in message
        fields['missing'] = [
            {key: value for key, value in entry.items() if key != 'text'} for entry in fields['missing']
        ]
    return fields


async def _start_told(ts, pipeline, told=None, *, user='user-a', team='team-1'):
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
        org_id='org-1',
        run_kind='dev',
        developer_id='acme',
        owner_account=told or _caller(user),
    )
    return ts._task_control[result['token']]


def _control(*nodes: Dict[str, Any], user: str = 'user-a') -> TaskControl:
    """A control of ``user`` (none: a run with no caller) on the STORE pipeline, as select_account reads one."""
    return TaskControl(
        developer_id='acme',
        project_id='docBrain',
        orgId='org-1',
        userId=user,
        env_team='team-1',
        pipeline=_stored(*nodes),
    )


# =============================================================================
# THE DECLARATION AND ITS LOADER RULES (spec §1, §2)
# =============================================================================


def test_a_block_reads_into_its_type_and_three_forms_of_scope():
    decl = credential_decl(SERVICE, SCHEMA)

    assert decl == CredentialDecl(
        'qdrant',
        (
            'read',
            ScopeField('collection'),
            ScopeMap('access', (('readonly', ('points_read',)), ('write', ('points_read', 'points_write')))),
        ),
    )
    assert credential_decl({'properties': []}, SCHEMA) is None and credential_decl(None) is None


def test_a_block_declaring_a_type_of_its_own_is_read_for_its_type_and_scopes_only():
    """The engine reads a declared type's members; the server reads which type, and what the node asks of it."""
    declared = {
        'type': 'acme',
        'label': 'Acme',
        'properties': ['acme.url', 'acme.apikey'],
        'origin': '$url',
        'auth': [{'type': 'header', 'name': 'authorization', 'value': 'Bearer $apikey'}],
        'scopes': ['read'],
    }
    acme = {
        'label': 'Acme',
        'properties': [
            {'name': 'url', 'path': 'url'},
            {'name': 'apikey', 'path': 'apikey', 'secret': True},
            {'name': 'scopes', 'path': 'scopes', 'type': 'array', 'item': {'name': 'scope', 'type': 'string'}},
        ],
        'origin': '$url',
        'auth': declared['auth'],
    }
    types = CredentialTypes.from_mapping({'acme': acme}, strict=True)

    assert credential_decl({'credentials': declared}, SCHEMA, types, {'acme': acme}) == CredentialDecl(
        'acme', ('read',)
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
        (_breaking(scopes=['Read.All']), 'lowercase'),
        (_breaking(scopes=[{'field': 'access', 'map': {'readonly': ['Bad-Name'], 'write': []}}]), 'lowercase'),
        (_breaking(scopes=[{'field': 'nosuch'}]), 'no field of the node'),
        (_breaking(scopes=[{'field': 'k'}]), 'is a parameter'),
        (_breaking(scopes=[{'field': 'access', 'map': {'readonly': ['points_read']}}]), 'lists nothing for write'),
        (_breaking(scopes=[{'field': 'collection', 'map': {'docs': ['points_read']}}]), 'not an enum'),
        (_breaking(scopes=[{'collection': True}]), 'names a "field"'),
        (_breaking(scopes='read'), 'is a list of scopes'),
        (_breaking(scopes=1), 'is a list of scopes'),
    ],
    ids=[
        'two blocks',
        'a type the proxy does not know',
        'a type no label carries',
        'a fixed name no label carries',
        'a map name no label carries',
        'a field the node does not have',
        'a field that is a parameter',
        'a map that misses an enum value',
        'a map on a field that is no enum',
        'an entry that is neither',
        'scopes as one string, never its letters',
        'scopes as a number',
    ],
)
def test_a_block_that_breaks_a_loader_rule_is_refused(service, error):
    with pytest.raises(ValueError, match=error):
        credential_decl(service, SCHEMA)


def test_an_unknown_type_names_why_the_node_store_serves_nothing_when_it_does(monkeypatch):
    # A type only a served node declares is unknown while the store serves none: the refusal says why, so an
    # operator reads the store's reason, not only a services.json that is right
    from ai.modules.task import node_store

    monkeypatch.setattr(node_store, '_unavailable', None)
    with pytest.raises(ValueError, match='no credential type the server knows') as plain:
        credential_decl(_breaking(type='nosuch'), SCHEMA)
    assert 'node store' not in str(plain.value)

    reason = 'NODE_VERSION_MISMATCH: node index contract 3, engine reads 2'
    monkeypatch.setattr(node_store, '_unavailable', reason)
    with pytest.raises(ValueError) as named:
        credential_decl(_breaking(type='nosuch'), SCHEMA)
    assert str(named.value).endswith(
        f'no credential type the server knows; the node store serves no nodes in this process: {reason}'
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


@pytest.mark.parametrize(
    'schema, selector',
    [(_selected(['mode']), 'mode'), (_selected(['outer'], nested=True), 'outer')],
    ids=['the selector over it', 'a selector over that one'],
)
def test_a_scope_field_under_a_selector_that_is_a_parameter_is_refused(schema, selector):
    """A per-call value would switch the leaf read (a.collection or b.collection), not the control's stored scope."""
    with pytest.raises(ValueError, match=f'"collection", which lies under "{selector}", a parameter'):
        credential_decl(_breaking(scopes=[{'field': 'collection'}]), schema)


@pytest.mark.parametrize('schema', [_selected([]), _selected([], nested=True)], ids=['one selector', 'nested'])
def test_a_scope_field_under_selectors_that_are_configuration_is_read(schema):
    assert credential_decl(_breaking(scopes=[{'field': 'collection'}]), schema).scopes == (ScopeField('collection'),)


# ==== Per-call scopes (D3 amended) ======================================================

#: The schema with collection a parameter (the caller chooses it per call) and a second plain field.
PER_CALL_SCHEMA = {
    **SCHEMA,
    'properties': [*SCHEMA['properties'], {'name': 'second', 'path': 'second', 'type': 'string', 'default': 'x'}],
    'params': [{'field': 'k'}, {'field': 'collection'}],
}


def test_a_per_call_scope_may_read_a_parameter_and_without_per_call_d3_still_refuses_it():
    decl = credential_decl(_breaking(scopes=['read', {'field': 'collection', 'perCall': True}]), PER_CALL_SCHEMA)
    assert decl.scopes == ('read', ScopeField('collection', True))
    with pytest.raises(ValueError, match='"collection", which is a parameter'):
        credential_decl(_breaking(scopes=['read', {'field': 'collection'}]), PER_CALL_SCHEMA)


@pytest.mark.parametrize(
    'changes, error',
    [
        ({'scopes': [{'field': 'collection', 'perCall': 'yes'}]}, 'takes "perCall": true or false'),
        (
            {'scopes': [{'field': 'access', 'perCall': True, 'map': {'readonly': ['points_read']}}]},
            'never with a map',
        ),
        (
            {'scopes': [{'field': 'collection', 'perCall': True}, {'field': 'second'}]},
            'A per-call scope is the only scope a node reads from a field',
        ),
        ({'type': 'openai', 'scopes': [{'field': 'collection', 'perCall': True}]}, 'holds no scopes'),
    ],
    ids=['not a boolean', 'with a map', 'beside another field', 'a type with no scopes'],
)
def test_a_per_call_scope_that_breaks_a_rule_is_refused(changes, error):
    with pytest.raises(ValueError, match=error):
        credential_decl(_breaking(**changes), PER_CALL_SCHEMA)


def test_a_per_call_scope_reads_no_value_so_one_from_the_environment_is_no_refusal():
    decl = credential_decl(_breaking(scopes=['read', {'field': 'collection', 'perCall': True}]), PER_CALL_SCHEMA)
    scopes = node_scopes(decl, {'collection': '${ROCKETRIDE_BUCKET}'}, 'store_1', env_keys=['collection'])
    assert scopes == NodeScopes(('read',), (), True)


def test_a_per_call_nodes_requirement_and_refusal_say_any_target_its_connection_lists():
    decl = credential_decl(_breaking(scopes=['read', {'field': 'collection', 'perCall': True}]), PER_CALL_SCHEMA)
    scopes = NodeScopes(('read',), (), True)
    assert requirement('store_1', decl, scopes, 'Store', 'Pipe')['scopes'] == ['read', PER_CALL_SCOPE]
    entry = CredentialMissing('store_1', 'qdrant', REASON_NOT_CHOSEN).asking(scopes)
    assert entry['scopes'] == ['read', PER_CALL_SCOPE]


@pytest.mark.asyncio
async def test_a_per_call_node_whose_connection_lists_no_target_is_refused_with_its_own_reason(
    catalog, engines, stores, keyring, monkeypatch
):
    """Not "needs additional access": no target to allow for; the connection's owner must list one."""
    monkeypatch.setitem(BLOCK, 'scopes', ['read', {'field': 'collection', 'perCall': True}])
    keyring.rows['row-1'] = AccountRef('row-1', 'user', 'qdrant', 'work', '', {}, ('read',))
    ts = _proxied()

    with pytest.raises(TaskError) as refused:
        await _start_told(ts, _stored())

    assert refused.value.code == TaskError.AUTH_REQUIRED
    entry = {'node': 'store_1', 'type': 'qdrant', 'reason': REASON_LISTS_NOTHING, 'scopes': [PER_CALL_SCOPE]}
    assert _wire(refused.value) == {'missing': [{**entry, 'credentialId': 'row-1'}], 'pipelineKey': DEV_KEY}
    assert str(refused.value) == (
        'The pipeline needs a credential for "store_1" (qdrant: your Qdrant connection chosen for it lists no '
        'collection, and the node uses only the collections its connection lists; add one to it, or choose '
        'another connection)'
    )
    assert len(ts._task_control) == 0


def test_a_block_with_no_scopes_or_an_empty_list_has_none():
    without = copy.deepcopy(SERVICE)
    del without['credentials']['scopes']

    assert credential_decl(without, SCHEMA).scopes == ()
    assert credential_decl(_breaking(scopes=[]), SCHEMA).scopes == ()


def _qdrant_taking(**item: Any) -> Dict[str, Any]:
    """The engine's types, with Qdrant's scopes field's item declaring ``item`` (an enum, a pattern)."""
    schemas = copy.deepcopy(dict(load_credential_types()))
    [scopes] = [prop for prop in schemas['qdrant']['properties'] if prop['path'] == 'scopes']
    scopes['item'].update(item)
    return schemas


@pytest.mark.parametrize(
    'service, schemas, error',
    [
        # A type with no scopes field knows no scope at all
        (_breaking(type='openai'), None, "names 'read', but the openai type holds no scopes"),
        # A type whose scopes field lists its scopes knows those alone: a fixed name, then a map value
        (SERVICE, {'item': {'enum': ['points_read', 'points_write']}}, "A fixed scope names 'read'"),
        (
            SERVICE,
            {'item': {'enum': ['read', 'points_read']}},
            'The scope map of "access" names \'points_write\', which is no scope the qdrant type knows',
        ),
        # One whose scopes field declares a pattern knows the names that match it
        (SERVICE, {'item': {'pattern': '^points_'}}, "A fixed scope names 'read'"),
    ],
    ids=['a type with no scopes', 'a fixed name it does not list', 'a map value it does not list', 'a pattern'],
)
def test_a_fixed_name_or_map_value_the_type_does_not_know_is_refused(service, schemas, error):
    """Spec §2 rule 3: every fixed name and map value is a scope the type knows, one its scopes field takes."""
    with pytest.raises(ValueError, match=re.escape(error)):
        credential_decl(service, SCHEMA, schemas=_qdrant_taking(**schemas['item']) if schemas else None)


def test_a_scope_field_on_a_type_with_no_scopes_field_is_refused_and_a_block_asking_none_is_read():
    """Its targets could never be allowed: every run and validation would ask for access no connection can give."""
    with pytest.raises(ValueError, match='reads the field "collection", but the openai type holds no scopes'):
        credential_decl(_breaking(type='openai', scopes=[{'field': 'collection'}]), SCHEMA)

    # Asking no scope of such a type stays valid, whether the list is empty or omitted
    without = _breaking(type='openai')
    del without['credentials']['scopes']
    assert credential_decl(_breaking(type='openai', scopes=[]), SCHEMA) == CredentialDecl('openai')
    assert credential_decl(without, SCHEMA) == CredentialDecl('openai')


def test_names_a_types_scopes_field_takes_are_read():
    taking = _qdrant_taking(enum=['read', 'points_read', 'points_write', 'docs'], pattern='^[a-z_]+$')

    decl = credential_decl(SERVICE, SCHEMA, schemas=taking)

    assert decl == credential_decl(SERVICE, SCHEMA)
    assert decl.rule.values == frozenset({'read', 'points_read', 'points_write', 'docs'})
    # A type whose scopes field declares neither (Qdrant's collections) takes any name
    assert credential_decl(SERVICE, SCHEMA).rule.takes('My Collection')


@pytest.mark.parametrize('database', ['read', 'write', ['sales', 'write']])
def test_a_login_types_database_named_as_a_tier_is_refused(database):
    """E6 D1: a login connection's tiers and databases share one scopes list, so a database named
    read or write would grant that tier too: refused at the run and the validation alike.
    """
    decl = CredentialDecl('postgres', ('write', ScopeField('database')), None, True)
    with pytest.raises(TaskError) as refused:
        node_scopes(decl, {'database': database}, 'db_1')
    assert refused.value.code == TaskError.INVALID_ARGUMENT and refused.value.field == 'db_1'
    assert "read and write are the tier names; a database with that name can't be granted" in str(refused.value)


def test_a_login_types_other_databases_and_a_tier_named_target_of_another_type_pass():
    login = CredentialDecl('postgres', ('write', ScopeField('database')), None, True)
    assert node_scopes(login, {'database': 'sales'}, 'db_1') == NodeScopes(('write',), ('sales',))
    # Only a login type shares its list with tiers: a collection named write is a collection
    other = CredentialDecl('qdrant', (ScopeField('collection'),), None, False)
    assert node_scopes(other, {'collection': 'write'}, 'store_1').targets == ('write',)


def test_a_login_types_database_is_the_one_its_login_opens_stripped_as_the_node_strips_it():
    """Each database node strips its database field before login, so " sales " asks for sales,
    and " write " is the tier-named database the lane refuses.
    """
    login = CredentialDecl('postgres', ('write', ScopeField('database')), None, True)
    assert node_scopes(login, {'database': ' sales '}, 'db_1') == NodeScopes(('write',), ('sales',))
    with pytest.raises(TaskError, match='tier names'):
        node_scopes(login, {'database': ' write '}, 'db_1')
    with pytest.raises(TaskError, match='not a name'):
        node_scopes(login, {'database': '   '}, 'db_1')


def test_a_target_a_types_scopes_field_cannot_hold_is_refused_naming_the_field_never_the_value():
    """V3: a collection a connection of the type could never allow, refused at the run and the validation alike."""
    decl = credential_decl(SERVICE, SCHEMA, schemas=_qdrant_taking(pattern='^[a-z_]+$'))

    assert node_scopes(decl, {'collection': 'stinky', 'access': 'readonly'}, 'store_1').targets == ('stinky',)
    with pytest.raises(TaskError) as refused:
        node_scopes(decl, {'collection': ['docs', 'My Collection'], 'access': 'readonly'}, 'store_1')
    assert refused.value.code == TaskError.INVALID_ARGUMENT and refused.value.field == 'store_1'
    assert 'collection holds a value a qdrant connection cannot allow' in str(refused.value)
    assert 'My Collection' not in str(refused.value)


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


def test_a_scopes_pattern_re2_does_not_run_refuses_the_block():
    """The pattern is the type's and the value the pipeline's: only a linear-time pattern runs on it."""
    with pytest.raises(ValueError, match="qdrant type's scopes pattern cannot be used"):
        credential_decl(SERVICE, SCHEMA, schemas=_qdrant_taking(pattern=r'(a)\1'))


def test_an_app_id_is_never_part_of_a_key():
    """A spec run naming an app keys as any unpublished run: the app id is the caller's word, and the body the caller's."""
    control = _control()
    control.app_id = 'acme.helpdesk'
    assert pipeline_key(control) == DEV_KEY == pipeline_key_for('docBrain')
    assert is_dev_key(pipeline_key(control))

    # A publication keys on its registry name, an app id or not
    control.run_kind = 'deploy'
    assert pipeline_key(control) == 'acme.docBrain' == pipeline_key_for('docBrain', 'acme')


@pytest.mark.asyncio
async def test_an_apps_run_reads_its_choices_and_records_its_requirements_under_the_callers_dev_key(
    catalog, engines, stores, keyring
):
    """Naming an app reaches no choice made for anyone else: the person's own, as for any unpublished run."""
    ts = _proxied()
    request = {'command': 'execute', 'arguments': {'pipeline': _stored()}}
    result = await ts.start_task(
        request,
        MagicMock(),
        client_id='user-a',
        user_id='user-a',
        team_id='team-1',
        org_id='org-1',
        developer_id='acme',
        app_id='acme.helpdesk',
    )

    control = ts._task_control[result['token']]
    assert control.app_id == 'acme.helpdesk' and control.credentials['store_1'].account == ROW
    assert {call['pipeline_key'] for call in keyring.named('choice')} == {DEV_KEY}
    # Recorded for the caller, as a dev pipeline's are: no row the whole org sees
    assert set(keyring.needs) == {('org-1', DEV_KEY, 'user-a')}


@pytest.mark.asyncio
async def test_a_key_longer_than_a_keyring_keeps_is_refused_before_any_keyring_read(catalog, engines, stores, keyring):
    """No choice could ever be kept under it: a configuration error naming the lengths, never a run asking forever."""
    ts = _proxied()
    project_id = 'p' * 260
    request = {'command': 'execute', 'arguments': {'pipeline': _stored(project_id=project_id)}}

    with pytest.raises(TaskError) as refused:
        await ts.start_task(
            request,
            MagicMock(),
            client_id='user-a',
            user_id='user-a',
            team_id='team-1',
            org_id='org-1',
            developer_id='acme',
        )

    assert refused.value.code == TaskError.INVALID_ARGUMENT and refused.value.field == 'project_id'
    assert f'{len(pipeline_key_for(project_id))} characters' in str(refused.value)
    assert f'longer than the {MAX_PIPELINE_KEY}' in str(refused.value)
    assert keyring.calls == [] and len(ts._task_control) == 0
    # A validation of the same pipeline says the same on its credentialed node, and reads no keyring either
    check = await check_credentials(
        [_node()],
        org_id='org-1',
        user_id='user-a',
        team_id='team-1',
        key=pipeline_key_for(project_id),
        told=_caller('user-a'),
    )
    assert check.errors == [{'id': 'store_1', 'message': str(refused.value)}]
    assert keyring.calls == []
    # A pipeline with no credentialed node needs no key, so runs with the same project id as it always did
    await ts.start_task(
        {'command': 'execute', 'arguments': {'pipeline': _pipeline(project_id=project_id)}},
        MagicMock(),
        client_id='user-a',
        user_id='user-a',
        team_id='team-1',
        org_id='org-1',
        developer_id='acme',
    )


@pytest.mark.asyncio
async def test_a_run_with_a_token_override_reads_its_choices_under_dev_and_the_token(catalog, engines, stores):
    """The token overrides the spec's project_id (start_task), so the key is dev:<token>, never dev:<the pipe's project_id>.

    What the live SDK chat tests rely on (R272): their helper chooses the LLM
    node's connection under dev:<token>, the token their use() passes.
    """
    ring = _Keyring(ROW)
    set_keyring_backend(ring)
    try:
        # Chosen under the pipeline's own project id only: the run with a token finds nothing there
        ring.choose('user', 'user-a', 'store_1', ROW.row_id, key=DEV_KEY)
        request = {'command': 'execute', 'arguments': {'pipeline': _stored(), 'token': 'chat-1234'}}
        start = dict(client_id='user-a', user_id='user-a', team_id='team-1', org_id='org-1', developer_id='acme')
        with pytest.raises(TaskError) as refused:
            await _proxied().start_task(copy.deepcopy(request), MagicMock(), **start)
        assert refused.value.code == TaskError.AUTH_REQUIRED and refused.value.pipelineKey == 'dev:chat-1234'

        # Chosen under dev:<token>, as the chat helpers choose it: the run resolves
        ring.choose('user', 'user-a', 'store_1', ROW.row_id, key='dev:chat-1234')
        ts = _proxied()
        result = await ts.start_task(copy.deepcopy(request), MagicMock(), **start)
        assert ts._task_control[result['token']].credentials['store_1'].account == ROW
        assert {call['pipeline_key'] for call in ring.named('choice')} == {'dev:chat-1234'}
    finally:
        set_keyring_backend(None)


async def _start_by_reference(ts, app_id: str, publisher: str = '') -> Dict[str, Any]:
    """Start the store pipeline as ``app_id``'s own pipe, marked by-reference as the resolver marks it (R252)."""
    from ai.modules.task.task_control import AppPipeRef

    return await ts.start_task(
        {'command': 'execute', 'arguments': {'pipeline': _stored()}},
        MagicMock(),
        client_id='user-a',
        user_id='user-a',
        team_id='team-1',
        org_id='org-1',
        developer_id=app_id.split('.')[0],
        app_id=app_id,
        by_reference=AppPipeRef(
            app_id=app_id, version=3, path='pipelines/doc.pipe', project_id='docBrain', org_id=publisher
        ),
    )


@pytest.mark.asyncio
async def test_a_by_reference_run_reads_the_apps_choices_and_records_its_requirements_for_the_org(
    catalog, engines, stores, keyring
):
    """R252: the server's own load of an app's pipe keys as app:<appId>/<project_id>; its rows are the org's recompute."""
    ts = _proxied()
    result = await _start_by_reference(ts, 'store.viewer')

    control = ts._task_control[result['token']]
    assert control.credentials['store_1'].account == ROW
    assert {call['pipeline_key'] for call in keyring.named('choice')} == {'app:store.viewer/docBrain'}
    # The run writes no rows of its own (R301): it asks for the served versions' recompute
    assert keyring.recomputes == [('org-1', 'app:store.viewer/docBrain')] and keyring.needs == {}


@pytest.mark.asyncio
async def test_a_by_reference_run_of_another_orgs_app_recomputes_from_the_apps_publisher(
    catalog, engines, stores, keyring
):
    """Review of 299, item 3: a by-reference run is a spec run (no deployment); its publisher is the ref's org."""
    ts = _proxied()
    result = await _start_by_reference(ts, 'store.viewer', publisher='org-pub')

    assert ts._task_control[result['token']].deployment is None
    assert keyring.recomputes == [('org-1', 'app:store.viewer/docBrain')]
    assert keyring.publishers == ['org-pub']


@pytest.mark.asyncio
async def test_a_by_reference_run_whose_app_key_is_too_long_is_refused_before_any_keyring_read(
    catalog, engines, stores, keyring
):
    """app: + appId + / + project id over the keyring's 255: the run's own refusal, no keyring read, no control."""
    ts = _proxied()
    long_app = 'store.' + 'v' * 250
    with pytest.raises(TaskError) as refused:
        await _start_by_reference(ts, long_app)

    assert refused.value.code == TaskError.INVALID_ARGUMENT and refused.value.field == 'project_id'
    assert f'longer than the {MAX_PIPELINE_KEY}' in str(refused.value)
    assert keyring.calls == [] and len(ts._task_control) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'origin', ['https://elsewhere.example.com', 'https://api.openai.com', ''], ids=['its own', 'the old one', 'none']
)
async def test_a_chosen_connection_is_usable_whatever_address_it_was_saved_with(keyring, origin):
    """A row's own saved address is not read: the node reads the connection's fields itself."""
    decl = CredentialDecl('openai')
    keyring.rows['row-9'] = AccountRef('row-9', 'user', 'openai', 'llm', origin, {}, ())
    keyring.choose('user', 'user-a', 'llm_1', 'row-9')

    assert (await select_account(_control(), 'llm_1', decl)).row_id == 'row-9'
    found = await ladder_account(
        org_id='org-1', user_id='user-a', team_id='team-1', key=DEV_KEY, node_id='llm_1', decl=decl
    )
    assert found.row_id == 'row-9'


def test_choices_are_kept_under_the_registry_name_of_a_publication_and_the_dev_form_of_any_other_run():
    # A dev run: no source path reaches a control, so the dev form is its project id alone,
    # the key a validation records a dev pipeline's requirements under
    assert pipeline_key(_control()) == DEV_KEY == pipeline_key_for('docBrain')

    # A run of a publication: its registry name, whatever its rung or version
    published = _control()
    published.run_kind, published.rung, published.version = 'deploy', 'team', 3
    assert pipeline_key(published) == 'acme.docBrain'


def test_scope_names_travel_and_targets_are_kept_each_in_order_without_repeats():
    decl = credential_decl(SERVICE, SCHEMA)

    assert node_scopes(decl, {'collection': 'stinky', 'access': 'write'}, 'store_1') == NodeScopes(
        ('read', 'points_read', 'points_write'), ('stinky',)
    )
    # A field holding several targets gives each once
    listed = CredentialDecl('qdrant', (ScopeField('collection'), ScopeField('collection')))
    assert node_scopes(listed, {'collection': ['a', 'b', 'a']}, 'store_1') == NodeScopes((), ('a', 'b'))


@pytest.mark.parametrize(
    'values, error',
    [
        ({'collection': '', 'access': 'readonly'}, 'collection is empty'),
        ({'access': 'readonly'}, 'collection is empty'),
        ({'collection': 'docs', 'access': 'admin'}, 'access holds a value for which'),
        ({'collection': ['docs', 7], 'access': 'readonly'}, 'not a name'),
    ],
)
def test_a_scope_the_config_cannot_give_is_refused_naming_the_node(values, error):
    with pytest.raises(TaskError, match=error) as refused:
        node_scopes(credential_decl(SERVICE, SCHEMA), values, 'store_1')
    assert refused.value.code == TaskError.INVALID_ARGUMENT and refused.value.field == 'store_1'


def test_a_mapped_value_with_no_scope_is_refused_naming_the_field_never_the_value():
    """An env expansion may fill the field with a value the caller runs with but may not read."""
    secret = 'team-env-value-7f3a'

    with pytest.raises(TaskError) as refused:
        node_scopes(credential_decl(SERVICE, SCHEMA), {'collection': 'docs', 'access': secret}, 'store_1')
    assert 'access' in str(refused.value) and secret not in str(refused.value)
    assert secret not in repr(_wire(refused.value))


@pytest.mark.parametrize(
    'values, env_keys, field',
    [
        ({'collection': '${ROCKETRIDE_COLLECTION}', 'access': 'readonly'}, {'collection'}, 'collection'),
        ({'collection': ['docs', '${ROCKETRIDE_COLLECTION}'], 'access': 'readonly'}, {'collection'}, 'collection'),
        ({'collection': 'team-env-value-${ROCKETRIDE_SUFFIX}', 'access': 'readonly'}, {'collection'}, 'collection'),
        # A name outside ROCKETRIDE_*, which the resolver never fills and env_keys never counts
        ({'collection': '${HOME}', 'access': 'readonly'}, set(), 'collection'),
        # A mapped field, with a value its map lists: still the caller's, so still refused
        ({'collection': 'docs', 'access': '${ROCKETRIDE_ACCESS}'}, {'access'}, 'access'),
        # The resolver's record alone: what env_keys names was set from the environment, whatever it holds now
        ({'collection': 'docs', 'access': 'write'}, {'access'}, 'access'),
    ],
    ids=['the whole value', 'one of a list', 'part of a value', 'another name', 'a mapped field', 'env_keys alone'],
)
def test_a_scope_field_set_from_the_environment_is_refused_naming_the_field_never_the_value(values, env_keys, field):
    """Spec §2 rule 6: a scope is what the .pipe says, the same for every caller."""
    with pytest.raises(TaskError) as refused:
        node_scopes(credential_decl(SERVICE, SCHEMA), values, 'store_1', env_keys=env_keys)

    assert refused.value.code == TaskError.INVALID_ARGUMENT and refused.value.field == 'store_1'
    assert 'a scope field must be a literal' in str(refused.value)
    assert '"store_1"' in str(refused.value) and field in str(refused.value)
    assert '${' not in str(refused.value) and 'team-env-value' not in str(refused.value)


def test_a_nested_scope_field_set_from_the_environment_is_refused(monkeypatch):
    """The resolver flattens vector.collection to its short name and lists it among the keys the environment sets."""
    nested = copy.deepcopy(SCHEMA)
    nested['properties'][0] = {
        'name': 'vector',
        'properties': [{'name': 'collection', 'path': 'vector.collection', 'type': 'string', 'default': 'docs'}],
    }
    monkeypatch.setattr(
        node_config, 'resolve_node_config', lambda provider, config: rocketlib.resolveConfig(nested, config)
    )
    decl = credential_decl(SERVICE, nested)

    with pytest.raises(TaskError, match='a scope field must be a literal') as refused:
        read_scopes(decl, STORE, {'vector': {'collection': '${ROCKETRIDE_X}'}}, 'store_1')
    assert refused.value.code == TaskError.INVALID_ARGUMENT and refused.value.field == 'store_1'
    assert 'collection' in str(refused.value) and '${' not in str(refused.value)

    # Written in, the nested field is the node's scope
    assert read_scopes(decl, STORE, {'vector': {'collection': 'stinky'}}, 'store_1').targets == ('stinky',)


def test_a_literal_scope_field_beside_a_field_no_scope_reads_set_from_the_environment_is_read():
    """Only a field a scope reads must be a literal: k is no scope, so the environment may set it."""
    scopes = node_scopes(
        credential_decl(SERVICE, SCHEMA),
        {'collection': 'stinky', 'access': 'write', 'k': '${ROCKETRIDE_K}'},
        'store_1',
        env_keys={'k'},
    )

    assert scopes == NodeScopes(('read', 'points_read', 'points_write'), ('stinky',))


def test_a_boolean_map_keyed_by_its_json_text_matches_a_literal_and_its_text():
    """A literal reaches the scopes as ``True``, or as the text ``"true"`` a .pipe may hold."""
    schema = copy.deepcopy(SCHEMA)
    schema['properties'][1] = {
        'name': 'access',
        'path': 'access',
        'type': 'boolean',
        'enum': [[True, 'Read and write'], [False, 'Read']],
        'default': False,
    }
    mapped = {'field': 'access', 'map': {'true': ['points_write'], 'false': ['points_read']}}
    decl = credential_decl(_breaking(scopes=[mapped]), schema)

    for value in (True, 'true'):
        assert node_scopes(decl, {'access': value}, 'store_1').names == ('points_write',)
    for value in (False, 'false'):
        assert node_scopes(decl, {'access': value}, 'store_1').names == ('points_read',)


# =============================================================================
# THE CHOICE: the person's own, else their home team's, else the org's
# =============================================================================

DECL = CredentialDecl('qdrant')


@pytest.fixture
def ladder():
    """The registered keyring holding a row of each level, with nobody having chosen; removed after."""
    ring = _Keyring(ROW, OTHER_ROW, ORG_ROW)
    set_keyring_backend(ring)
    yield ring
    set_keyring_backend(None)


@pytest.mark.asyncio
async def test_the_persons_own_choice_wins_over_their_teams_and_the_orgs(stores, ladder):
    ladder.choose('user', 'user-a', 'store_1', 'row-1')
    ladder.choose('team', 'team-1', 'store_1', 'row-2')
    ladder.choose('org', 'org-1', 'store_1', 'row-3')

    assert await select_account(_control(), 'store_1', DECL) == ROW
    # The walk stops at the first level that chose
    assert [call['owner_kind'] for call in ladder.named('choice')] == ['user']


@pytest.mark.asyncio
async def test_with_no_choice_of_their_own_the_home_teams_is_used_then_the_orgs(stores, ladder):
    ladder.choose('org', 'org-1', 'store_1', 'row-3')
    assert await select_account(_control(), 'store_1', DECL) == ORG_ROW

    ladder.choose('team', 'team-1', 'store_1', 'row-2')
    assert await select_account(_control(), 'store_1', DECL) == OTHER_ROW
    # Each level is asked for its own choice, under the run's key
    assert ladder.named('choice')[-2:] == [
        {'owner_kind': 'user', 'owner_id': 'user-a', 'pipeline_key': DEV_KEY, 'node_id': 'store_1'},
        {'owner_kind': 'team', 'owner_id': 'team-1', 'pipeline_key': DEV_KEY, 'node_id': 'store_1'},
    ]


@pytest.mark.asyncio
async def test_only_the_home_teams_choice_counts_never_another_teams(stores, ladder):
    ladder.choose('team', 'team-2', 'store_1', 'row-2')

    with pytest.raises(CredentialMissing) as missing:
        await select_account(_control(), 'store_1', DECL)
    assert missing.value.entry['reason'] == REASON_NOT_CHOSEN


@pytest.mark.asyncio
async def test_a_choice_is_per_node_and_per_pipeline(stores, ladder):
    ladder.choose('user', 'user-a', 'store_2', 'row-1')
    ladder.choose('user', 'user-a', 'store_1', 'row-1', key='dev:another')

    with pytest.raises(CredentialMissing) as missing:
        await select_account(_control(_node('store_1'), _node('store_2')), 'store_1', DECL)
    assert missing.value.entry['reason'] == REASON_NOT_CHOSEN


@pytest.mark.asyncio
async def test_nothing_is_chosen_for_anyone_even_with_one_row_to_choose(stores):
    ring = _Keyring(ROW)
    set_keyring_backend(ring)
    try:
        with pytest.raises(CredentialMissing) as missing:
            await select_account(_control(), 'store_1', DECL)
    finally:
        set_keyring_backend(None)
    assert missing.value.entry == {'node': 'store_1', 'type': 'qdrant', 'reason': REASON_NOT_CHOSEN}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'row',
    [
        None,
        AccountRef('row-1', 'team', 'qdrant', 'work', '', {}, ALLOWED),
        AccountRef('row-1', 'user', 'openai', 'work', '', {}, ()),
    ],
    ids=['gone or disabled', 'a row of another level', 'a row of another type'],
)
async def test_a_choice_that_is_no_longer_usable_is_missing_and_never_passed_over_for_a_lower_level(
    stores, ladder, row
):
    """The person's own choice went bad; their team's good one is not used behind their back."""
    ladder.choose('user', 'user-a', 'store_1', 'row-1')
    ladder.choose('team', 'team-1', 'store_1', 'row-2')
    if row is None:
        del ladder.rows['row-1']
    else:
        ladder.rows['row-1'] = row

    with pytest.raises(CredentialMissing) as missing:
        await select_account(_control(), 'store_1', DECL)
    assert missing.value.entry == {'node': 'store_1', 'type': 'qdrant', 'reason': REASON_CHOICE_UNUSABLE}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'rows, registered, reason',
    [([ROW, OTHER_ROW], True, REASON_NOT_CHOSEN), ([], True, REASON_NONE), ([ROW], False, REASON_NO_KEYRING)],
    ids=['rows and no choice', 'no row of the type', 'no keyring'],
)
async def test_with_no_choice_the_node_is_missing_with_its_type_and_why(stores, rows, registered, reason):
    ring = _Keyring(*rows)
    set_keyring_backend(ring if registered else None)
    try:
        with pytest.raises(CredentialMissing) as missing:
            await select_account(_control(), 'store_1', DECL)
    finally:
        set_keyring_backend(None)

    assert missing.value.entry == {'node': 'store_1', 'type': 'qdrant', 'reason': reason}
    if registered:
        # Whether a connection of the type is open to the person: their own, their home team's, the org's
        usable = {'org_id': 'org-1', 'user_id': 'user-a', 'team_id': 'team-1', 'provider': 'qdrant'}
        assert ring.named('usable') == [usable]


@pytest.mark.asyncio
async def test_a_run_with_no_person_reads_its_teams_choice_then_the_orgs(stores, ladder):
    ladder.choose('user', '', 'store_1', 'row-1')
    ladder.choose('org', 'org-1', 'store_1', 'row-3')

    assert await select_account(_control(user=''), 'store_1', DECL) == ORG_ROW
    assert [call['owner_kind'] for call in ladder.named('choice')] == ['team', 'org']


@pytest.mark.asyncio
async def test_the_keyring_is_called_off_the_servers_loop(stores, ladder):
    with pytest.raises(CredentialMissing):
        await select_account(_control(), 'store_1', DECL)

    assert {'choice', 'usable'} <= {name for name, _ in ladder.calls}
    assert threading.get_ident() not in ladder.threads


@pytest.mark.asyncio
async def test_a_storage_failure_reading_a_choice_is_no_missing_credential(stores, ladder):
    def failing(**arguments):
        raise OSError('the keyring file cannot be read')

    ladder.choice = failing
    with pytest.raises(OSError):
        await select_account(_control(), 'store_1', DECL)


# =============================================================================
# THE REQUIREMENTS: what each credentialed node needs, recorded for the screens
# =============================================================================


def _need(node_id: str = 'store_1', scopes=('read', 'points_read', 'docs'), title: str = '') -> Dict[str, Any]:
    """One STORE node's requirement, as the keyring is given it."""
    return {'node_id': node_id, 'type': 'qdrant', 'scopes': list(scopes), 'title': title, 'pipeline': ''}


@pytest.mark.asyncio
async def test_a_run_records_what_its_credentialed_nodes_need_under_the_runs_key(catalog, engines, stores, keyring):
    pipeline = _stored({**_node(collection='stinky'), 'name': 'Knowledge base'})
    pipeline['name'] = 'Doc brain'
    await _start(_proxied(), pipeline)

    # A dev pipeline's, recorded for the person who ran it
    need = {**_need(scopes=('read', 'points_read', 'stinky'), title='Knowledge base'), 'pipeline': 'Doc brain'}
    assert keyring.needs == {('org-1', DEV_KEY, 'user-a'): [need]}


@pytest.mark.asyncio
async def test_a_refused_run_has_recorded_its_nodes_so_they_can_be_chosen_for(catalog, engines, stores):
    ring = _Keyring(ROW)
    set_keyring_backend(ring)
    try:
        with pytest.raises(TaskError) as refused:
            await _start(_proxied(), _stored(_node('store_1'), _node('store_2')))
    finally:
        set_keyring_backend(None)

    assert refused.value.code == TaskError.AUTH_REQUIRED
    named = [{**_need(node), 'pipeline': 'Doc brain'} for node in ('store_1', 'store_2')]
    assert ring.needs == {('org-1', DEV_KEY, 'user-a'): named}


@pytest.mark.asyncio
async def test_a_run_whose_requirements_did_not_change_writes_nothing(catalog, engines, stores, keyring):
    ts = _proxied()
    await _start(ts, _stored())
    await _publish(ts, _stored(), user='user-b')
    await _start(ts, _stored(_node(collection='other')))
    await _start(ts, _stored(_node(collection='other')))

    # The first dev run (the person's) and the dev pipeline again once its
    # collection changed; the publication's run writes none (its rows are the recompute's)
    assert [(call['pipeline_key'], call['recorded_by']) for call in keyring.named('put_requirements')] == [
        (DEV_KEY, 'user-a'),
        (DEV_KEY, 'user-a'),
    ]
    assert keyring.recomputes == [('org-1', 'acme.docBrain')]


@pytest.mark.asyncio
async def test_two_people_running_one_dev_pipeline_each_keep_their_own_requirements(catalog, engines, stores, keyring):
    ts = _proxied()
    await _start(ts, _stored())
    await _start(ts, _stored(_node(collection='other')), user='user-b')
    await _start(ts, _stored())

    # The second person's run neither replaces the first's nor makes theirs be written again
    assert [call['recorded_by'] for call in keyring.named('put_requirements')] == ['user-a', 'user-b']
    assert keyring.needs[('org-1', DEV_KEY, 'user-a')][0]['scopes'][-1] == 'docs'
    assert keyring.needs[('org-1', DEV_KEY, 'user-b')][0]['scopes'][-1] == 'other'


@pytest.mark.asyncio
async def test_a_pipeline_that_lost_its_credentialed_nodes_loses_its_requirements(catalog, engines, stores, keyring):
    ts = _proxied()
    await _start(ts, _stored())
    await _start(ts, _pipeline())
    assert keyring.needs == {('org-1', DEV_KEY, 'user-a'): []}

    # One with none, and none recorded (for this person), writes nothing
    keyring.calls.clear()
    await _start(ts, _pipeline(project_id='plain'), user='user-b')
    await _start(ts, _pipeline(), user='user-b')
    assert keyring.named('put_requirements') == []


@pytest.mark.asyncio
async def test_recording_requirements_never_fails_a_run_and_needs_a_keyring_and_an_org(stores, keyring, monkeypatch):
    warned: List[str] = []
    monkeypatch.setattr('ai.modules.task.task_credentials.warning', warned.append)

    def failing(**arguments):
        raise OSError('the keyring file at /secret/path cannot be written')

    keyring.put_requirements = failing
    await record_requirements('org-1', DEV_KEY, [_need()], 'user-a')
    # The error's type only: its text may name a row or a path
    assert len(warned) == 1 and 'OSError' in warned[0] and '/secret/path' not in warned[0]

    # No org, a dev pipeline with no person (nobody would be shown it), or no keyring: nothing is asked
    keyring.calls.clear()
    await record_requirements('', DEV_KEY, [_need()], 'user-a')
    await record_requirements('org-1', DEV_KEY, [_need()])
    await record_requirements('org-1', DEV_KEY, [_need()], '')
    set_keyring_backend(None)
    await record_requirements('org-1', DEV_KEY, [_need()], 'user-a')
    assert keyring.calls == []


@pytest.mark.asyncio
async def test_a_published_pipelines_run_writes_no_rows_and_asks_for_the_served_recompute(stores, keyring):
    # R76 gap 1, R301: a published key's rows are a function of its served versions alone
    await record_requirements('org-1', 'acme.docBrain', [_need()], 'user-a')

    assert keyring.named('put_requirements') == []
    assert keyring.recomputes == [('org-1', 'acme.docBrain')]


@pytest.mark.asyncio
async def test_a_store_that_keeps_no_titles_is_not_written_again_for_them(stores, keyring):
    """The SaaS store answers node id, type and scopes only: a title it dropped is no change."""
    keyring.needs[('org-1', DEV_KEY, 'user-a')] = [{'node_id': 'store_1', 'type': 'qdrant', 'scopes': ['read', 'docs']}]

    await record_requirements('org-1', DEV_KEY, [_need(scopes=('read', 'docs'), title='Knowledge base')], 'user-a')
    assert keyring.named('put_requirements') == []

    await record_requirements('org-1', DEV_KEY, [_need(scopes=('read', 'other'), title='Knowledge base')], 'user-a')
    assert len(keyring.named('put_requirements')) == 1


@pytest.mark.asyncio
async def test_the_same_nodes_in_another_order_are_recorded_again(stores, keyring):
    """``agents`` lists a pipeline's nodes in the order recorded: a reorder alone is a change, a dropped title none."""
    keyring.needs[('org-1', DEV_KEY, 'user-a')] = [
        {'node_id': 'store_1', 'type': 'qdrant', 'scopes': ['read', 'docs']},
        {'node_id': 'store_2', 'type': 'qdrant', 'scopes': ['read', 'docs']},
    ]
    in_order = [_need('store_1', ('read', 'docs'), 'First'), _need('store_2', ('read', 'docs'), 'Second')]

    await record_requirements('org-1', DEV_KEY, in_order, 'user-a')
    assert keyring.named('put_requirements') == []

    await record_requirements('org-1', DEV_KEY, in_order[::-1], 'user-a')
    assert len(keyring.named('put_requirements')) == 1
    assert [node['node_id'] for node in keyring.needs[('org-1', DEV_KEY, 'user-a')]] == ['store_2', 'store_1']


def test_a_validated_pipelines_requirements_are_read_from_its_components_as_submitted(stores):
    pipeline = _stored(
        # Not the schema's default collection (docs): the literal the .pipe holds
        {**_node('store_1', collection='stinky'), 'name': 'Knowledge base'},
        _node('store_2', access='write'),
        # A node being edited: its scope field is empty, so only its fixed names are known
        _node('store_3', collection=''),
    )
    pipeline['name'] = 'Doc brain'

    needs = pipeline_requirements(pipeline)

    assert needs == [
        {**_need(scopes=('read', 'points_read', 'stinky'), title='Knowledge base'), 'pipeline': 'Doc brain'},
        {**_need('store_2', scopes=('read', 'points_read', 'points_write', 'docs')), 'pipeline': 'Doc brain'},
        {**_need('store_3', scopes=('read',)), 'pipeline': 'Doc brain'},
    ]
    # A pipeline with no credentialed node, or one that is no pipeline yet, needs nothing
    assert pipeline_requirements(_pipeline()) == []
    assert pipeline_requirements({'components': [None, {'id': 7}, {'id': 'x'}]}) == []


def test_a_validated_scope_field_set_from_the_environment_never_reaches_the_requirement(stores):
    """Rule 6: neither the reference nor a value a caller's environment holds is recorded; the fixed names are."""
    pipeline = _stored(_node('store_1', collection='${ROCKETRIDE_COLLECTION}', access='write'))

    assert pipeline_requirements(pipeline) == [{**_need(scopes=('read',)), 'pipeline': 'Doc brain'}]


# =============================================================================
# THE CONTROL'S CREDENTIALS (spec §5)
# =============================================================================


@pytest.mark.asyncio
async def test_the_node_carries_its_resolved_value_and_the_stored_config_never_does(catalog, engines, stores, keyring):
    ts = _proxied()
    control = await _start(ts, _stored(_node(collection='stinky')))
    index = control.index_map.to_index('store_1')

    # The row, the scopes and the value, by node id, as one record; the value names the node, its control,
    # its type and its scope names, and nothing more (never the row nor the targets kept for the rules)
    value = {'node': 'store_1', 'control': control.control_id, 'type': 'qdrant', 'scopes': ['read', 'points_read']}
    scopes = NodeScopes(('read', 'points_read'), ('stinky',))
    assert control.credentials == {'store_1': NodeCredential(ROW, scopes, value)}

    # The open carries it under the reserved key, and so does what the key hashes
    assert control.caller_config()[index] == {'collection': 'stinky', 'credential': value}
    assert control.resolved_caller_config()[index]['credential'] == value
    assert control.global_key == global_key_of(control.resolved_caller_config())
    # The other nodes carry none, and nothing stored holds it
    assert all('credential' not in entry for i, entry in enumerate(control.caller_config()) if i != index)
    assert control.config[index] == {'collection': 'stinky'}
    assert all('credential' not in (component.get('config') or {}) for component in control.pipeline['components'])


def test_a_pinned_endpoint_key_reaches_the_engine_only_as_its_connection_fills_it(monkeypatch):
    """O14/A9: the stored pin never goes to the engine as stored; the key goes while the connection is the old store."""
    from types import SimpleNamespace

    from ai.egress.keyring import AccountRef
    from ai.modules.task import task_convert, task_credentials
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
        task_convert, 'state_key_rule', lambda provider: S3_STATE_RULE if provider == 'objstore' else None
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
            scopes=(),
        )

    control = SimpleNamespace(
        credentials={
            'same_1': NodeCredential(connection('http://127.0.0.1:9000'), NodeScopes((), ('photos',)), {'url': 'x'}),
            'moved_1': NodeCredential(connection('http://127.0.0.1:9001'), NodeScopes((), ('photos',)), {'url': 'x'}),
        }
    )
    components = [{'id': i, 'provider': 'objstore'} for i in ('same_1', 'moved_1', 'plain_1')]
    entries = [{'buckets': ['photos'], 'stateKey': dict(pin)} for _ in components]

    TaskControl._with_credentials(control, entries, components)

    # The old store: the key the old node made; another store: no key, so the node keys by its buckets
    assert entries[0]['stateKey'] == 'http://127.0.0.1:9000/minio-id'
    assert 'stateKey' not in entries[1]
    # A node with no credential carries neither the pin nor a key
    assert entries[2] == {'buckets': ['photos']}


def test_a_pin_follows_the_endpoint_the_proxy_routes_to_and_fills_the_access_key_id_only(monkeypatch):
    """The store a pin holds for is judged where the proxy sends the connection; a pin naming another field gives no key."""
    from ai.egress.keyring import AccountRef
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
            row_id='r', scope='user', provider='s3', name='Store', origin=origin, fields=fields, scopes=()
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
    from ai.modules.task.task_convert import pin_store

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
    from ai.egress.keyring import AccountRef
    from ai.modules.task import task_credentials
    from ai.modules.task.task_convert import _Component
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
        return AccountRef(row_id='r', scope='user', provider='s3', name='Store', origin='', fields=fields, scopes=())

    def pin_of(url):
        return _Component('n', 'objstore', {}, {'stateKey': S3_STATE_RULE}).state_key({'parameters': {'url': url}})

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
    from ai.egress.keyring import AccountRef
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
        scopes=(),
    )
    assert fill_state_key(pin, row, S3_STATE_RULE) == ('/AKIAOLDKEY' if holds else None)


def test_a_pin_is_filled_only_when_it_is_one_the_conversion_makes(monkeypatch):
    """
    A hand-written pin cannot pick another store's key while reading its own.

    The key names the node's object URLs and its service key, so the pin must be exactly what the node's own rule
    makes from some old url, its store derived from that url.
    """
    from ai.egress.keyring import AccountRef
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
        scopes=(),
    )
    # The conversion's own pins hold: no url (AWS), and a url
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
        scopes=(),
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


def test_a_pin_kept_from_a_variable_is_derived_from_the_value_the_run_resolves(monkeypatch):
    """
    A pin whose url was a ${ROCKETRIDE_*} variable is derived at the run, never given up (the parity ruling).

    The run resolves the variable with the very substitution every node's config gets (resolve_pipeline_env, as
    TaskControl.caller_config fills the stored config), and the key and store come from the node's own rule over that
    value. The same value gives the key a written url pinned, byte for byte; a changed one gives a new key, held only
    while the run's connection is for the new store; an unset one gives none.
    """
    from ai.egress.keyring import AccountRef
    from ai.modules.task import task_credentials
    from ai.modules.task.pipeline import resolve_pipeline_env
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
            scopes=(),
        )

    def run(pin, env):
        # What a run's config holds: the stored config through the run's own substitution
        return resolve_pipeline_env({'config': {'stateKey': pin}}, env)['config']['stateKey']

    minio = connection('https://minio.lan')
    other = connection('https://other.lan')
    aws = connection('https://s3.us-east-1.amazonaws.com')
    kept = {'key': '${ROCKETRIDE_S3_URL}/{=accessKeyId}'}
    written = {'key': 'https://minio.lan//{=accessKeyId}', 'store': ['minio.lan']}

    # The same value: the key a written url pinned
    same = fill_state_key(run(kept, {'ROCKETRIDE_S3_URL': 'https://minio.lan/'}), minio, S3_STATE_RULE)
    assert same == fill_state_key(written, minio, S3_STATE_RULE) == 'https://minio.lan//AKIAMINE'
    # A changed value: a new key, and only for a connection to that store
    changed = run(kept, {'ROCKETRIDE_S3_URL': 'https://other.lan/'})
    assert fill_state_key(changed, minio, S3_STATE_RULE) is None
    assert fill_state_key(changed, other, S3_STATE_RULE) == 'https://other.lan//AKIAMINE'
    # An empty value: the old node's default store, AWS
    assert fill_state_key(run(kept, {'ROCKETRIDE_S3_URL': ''}), aws, S3_STATE_RULE) == '/AKIAMINE'
    # Unset: no key
    assert fill_state_key(run(kept, {}), minio, S3_STATE_RULE) is None

    # Forged: the variable form gives nothing the rule would not make for the resolved value
    env = {'ROCKETRIDE_S3_URL': 'https://minio.lan/'}
    for forged in (
        {'key': 'https://minio.lan//AKIAOTHER'},
        {'key': '${ROCKETRIDE_S3_URL}/AKIAOTHER'},
        {'key': '${ROCKETRIDE_S3_URL}/{=region}'},
        {'key': '${ROCKETRIDE_S3_URL}/{=accessKeyId}', 'store': ['.lan']},
        {'key': '${ROCKETRIDE_S3_URL}/{=accessKeyId}', 'store': 'minio.lan'},
        {'key': '${OTHER_SECRET}/{=accessKeyId}'},
    ):
        assert fill_state_key(run(forged, env), minio, S3_STATE_RULE) is None, forged


@pytest.mark.asyncio
async def test_the_credential_value_in_a_self_driven_engines_task_file_is_the_descriptor_only(
    catalog, engines, stores, keyring, monkeypatch, tmp_path
):
    """A self-driven engine's file carries the node's resolved value and nothing of its row.

    The value names the node, its control, its type and its scope names; the
    keyring row it runs on (its id, name and fields) and the targets kept for
    the type's rules stay on the control. The launch's own token rides the
    launch line only, never the file's ``egress`` block.
    """
    monkeypatch.setattr(task_engine, 'CONST_TASK_DATA_PATH', str(tmp_path))
    ts = _proxied()
    control = await _start(ts, _stored(_node(collection='stinky')), source='prompt_1')
    engine = control.task
    assert engine.self_driven and engine.holds == {control.key}
    assert control.credentials['store_1'].account is ROW

    # The bytes the subprocess runtime writes to its 0600 task file
    egress = {'runtime': 'spawn', 'host': '127.0.0.1', 'ports': {'http': 7480, 'connect': 7481}, 'token': 'launch-tok'}
    line = LaunchLine()
    data = engine._task_file_bytes(engine._pipeline, str(tmp_path), env={}, egress=egress, line=line)
    task = json.loads(data)
    written = {component['id']: component['config'] for component in task['config']['pipeline']['components']}

    # Exactly the descriptor, key for key, under the reserved key of the credentialed node alone
    value = {'node': 'store_1', 'control': control.control_id, 'type': 'qdrant', 'scopes': ['read', 'points_read']}
    assert written['store_1'] == {'collection': 'stinky', 'credential': value}
    assert sorted(written['store_1']['credential']) == ['control', 'node', 'scopes', 'type']
    assert all('credential' not in config for node, config in written.items() if node != 'store_1')
    assert task['egress'] == {key: value for key, value in egress.items() if key != 'token'}
    assert b'launch-tok' not in data and task['launchLine'] == 1
    assert line.egress == egress and line.encode().count(b'launch-tok') == 1

    # Nothing of the keyring row: not its id, its name nor any of its fields
    for kept in (ROW.row_id, ROW.name, *ROW.fields.values()):
        assert str(kept).encode('utf-8') not in data, kept


#: A secure parameter's value once the deployment secret decrypts it: what no task file may ever hold.
PLAIN_SECRET = 'decrypted-api-key-5ec7e7-never-in-a-task-file'


@pytest.mark.asyncio
@pytest.mark.parametrize('decrypting', [True, False])
async def test_a_restart_adding_secure_parameters_while_a_self_driven_engine_starts_writes_no_task_file(
    catalog, engines, monkeypatch, tmp_path, decrypting
):
    """The race (R286 not built yet): a spec with secure parameters put on the control while its engine starts.

    The request that builds an engine raises no restart barrier, so a
    restart can put another spec on the control during the start's await of
    its default values. The engine's own spec has no secure parameters, and
    with the deployment secret set the control's config is decrypted and
    keeps no secureParameters key; its stored spec always does. The writer
    reads that spec and refuses: no file is written, decrypted or not.
    """
    monkeypatch.setattr(task_engine, 'CONST_TASK_DATA_PATH', str(tmp_path))

    # A listener's control on its engine, which is about to start for real
    ts = _server()
    control = await _start(ts, _pipeline(instructions=['dry']), source='prompt_1')
    engine = control.task
    assert engine.self_driven and not task_engine.secure_parameter_nodes(engine._pipeline)
    engine._status.state = TASK_STATE.NONE.value
    engine._launcher = SimpleNamespace(name='spawn', task_data_path=str(tmp_path), start=AsyncMock())
    engine._terminated = AsyncMock()
    engine._send_status_update = AsyncMock()

    # The restart lands during the await of the default values: a new spec object with a secure block, and the
    # control's config as put_spec leaves it (decrypted with the secret set, the block kept without it)
    secured = copy.deepcopy(control.pipeline)
    prompt = next(component for component in secured['components'] if component['id'] == 'prompt_1')
    prompt['config'] = {'secureParameters': {'secure': ['instructions'], 'token': 'encrypted-blob'}}
    index = control.index_map.to_index('prompt_1')

    async def racing(_spec):
        control.pipeline = secured
        config = copy.deepcopy(control.config)
        config[index] = {'instructions': [PLAIN_SECRET]} if decrypting else copy.deepcopy(prompt['config'])
        control.config = config
        control.param_views.clear()
        return {}

    engine._default_env = racing

    with pytest.raises(RuntimeError) as refused:
        await _REAL_START(engine)

    # Refused with the fixed message; the runtime never got a task file, and nothing was kept as written
    assert str(refused.value) == task_engine.CONST_SELF_DRIVEN_SECURE_PARAMETERS
    engine._launcher.start.assert_not_awaited()
    engine._terminated.assert_awaited_once()
    assert engine.started_config is None
    # The control's config is what would have been written: decrypted with the secret set
    assert (PLAIN_SECRET in json.dumps(control.caller_config())) is decrypting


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
async def test_every_node_without_a_row_is_named_in_one_refusal(catalog, engines, stores, keyring):
    """store_1's choice is gone and nobody chose for store_2: both nodes, each with its reason and what it needs, in one refusal."""
    keyring.everyone = None
    keyring.choose('user', 'user-a', 'store_1', 'row-gone')
    ts = _proxied()

    with pytest.raises(TaskError) as refused:
        await _start_told(ts, _stored(_node('store_1'), _node('store_2', collection='stinky', access='write')))

    # Every entry carries the node's scopes, not only one that needs additional access
    missing = [
        {
            'node': 'store_1',
            'type': 'qdrant',
            'reason': REASON_CHOICE_UNUSABLE,
            'scopes': ['read', 'points_read', 'docs'],
        },
        {
            'node': 'store_2',
            'type': 'qdrant',
            'reason': REASON_NOT_CHOSEN,
            'scopes': ['read', 'points_read', 'points_write', 'stinky'],
        },
    ]
    assert refused.value.code == TaskError.AUTH_REQUIRED
    assert _wire(refused.value) == {'missing': missing, 'pipelineKey': DEV_KEY}
    assert '"store_1"' in str(refused.value) and '"store_2"' in str(refused.value)
    assert len(ts._task_control) == 0 and len(ts._engines) == 0


@pytest.mark.asyncio
async def test_two_callers_with_a_credential_share_the_engine_and_never_the_key(catalog, engines, stores, keyring):
    """One published shape, one configuration, two callers: one engine, and each control its own IGlobal."""
    ts = _proxied()
    a = await _publish(ts, _stored(), user='user-a')
    b = await _publish(ts, _stored(), user='user-b')

    assert a is not b and a.task is b.task and a.config_hash == b.config_hash
    assert a.global_key != b.global_key
    index = a.index_map.to_index('store_1')
    assert a.caller_config()[index]['credential']['control'] == a.control_id
    assert b.caller_config()[index]['credential']['control'] == b.control_id
    # Each caller's own choice is read under the publication's registry name, the key its requirements are under
    asked = [(call['owner_id'], call['pipeline_key']) for call in keyring.named('choice')]
    assert asked == [('user-a', 'acme.docBrain'), ('user-b', 'acme.docBrain')]
    # Its rows are the served versions' recompute, which each run asks for (once per process, there)
    assert keyring.recomputes == [('org-1', 'acme.docBrain')] * 2 and keyring.needs == {}


@pytest.mark.asyncio
async def test_step_9_exit_two_people_run_on_their_own_and_a_schedule_never_reads_a_persons(
    catalog, engines, stores, ladder
):
    """
    Step 9's exit (R76): two users on one shared instance each run on their own credentials, and a schedule cannot read a person's.

    The plan's case: a scheduled run of an agent with a node that reads one
    person's mail. A schedule has no person, so the ladder skips the person
    rung: a choice only a person made is not chosen for it (refused at
    start, nothing running), and a team's choice is the one it gets.
    """
    from ai.modules.task.task_control import DeploymentRef

    bobs = AccountRef('row-4', 'user', 'qdrant', 'bobs', '', {'url': 'https://b.example.com'}, ALLOWED)
    ladder.rows[bobs.row_id] = bobs
    ladder.choose('user', 'user-a', 'store_1', ROW.row_id, key='acme.docBrain')
    ladder.choose('user', 'user-b', 'store_1', bobs.row_id, key='acme.docBrain')
    ts = _proxied()

    # Step 1: one published agent, one engine, each person's own connection on their own control
    a = await _publish(ts, _stored(), user='user-a')
    b = await _publish(ts, _stored(), user='user-b')
    assert a.task is b.task
    assert (a.credentials['store_1'].account, b.credentials['store_1'].account) == (ROW, bobs)
    assert a.credentials['store_1'].value['control'] != b.credentials['store_1'].value['control']

    # Step 2: the team's schedule, with no person: neither person's choice is its own
    async def scheduled():
        return await ts.start_task(
            {'command': 'execute', 'arguments': {'pipeline': _stored()}},
            MagicMock(),
            client_id='',
            user_id='',
            team_id='team-1',
            org_id='org-1',
            run_kind='deploy',
            owner_kind='team',
            rung='team',
            developer_id='acme',
            deployment=DeploymentRef(org_id='org-1', team_id='team-1', project_id='docBrain'),
        )

    running = len(ts._task_control)
    with pytest.raises(TaskError) as refused:
        await scheduled()
    assert refused.value.code == TaskError.AUTH_REQUIRED
    assert [entry['node'] for entry in _wire(refused.value)['missing']] == ['store_1']
    assert len(ts._task_control) == running

    # Step 3: what the team chose for it is what it reads, never a person's
    ladder.choose('team', 'team-1', 'store_1', OTHER_ROW.row_id, key='acme.docBrain')
    control = ts._task_control[(await scheduled())['token']]
    assert control.credentials['store_1'].account == OTHER_ROW
    asked = {(call['owner_kind'], call['owner_id']) for call in ladder.named('choice') if call['owner_kind'] == 'user'}
    assert asked == {('user', 'user-a'), ('user', 'user-b')}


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
    keyring.rows['row-2'] = SECOND_ROW
    keyring.choose('user', 'user-a', 'store_1', 'row-2')

    await _restart(ts, control, _stored(_node(collection='other')))
    await _restart(ts, plain, _pipeline(project_id='plain', instructions=['x']))
    await global_key_tests._drain(ts)

    # The new choice and scopes are the control's, and its values still name it
    credential = control.credentials['store_1']
    assert list(control.credentials) == ['store_1'] and credential.account == SECOND_ROW
    assert credential.scopes.targets == ('other',)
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
        (
            ('read', 'points_read'),
            ['docs'],
            'does not list collection docs; add it to that connection, or choose another',
        ),
        (
            ('docs',),
            ['read', 'points_read'],
            'does not allow read, points_read; add them to it, or choose another connection',
        ),
        (
            (),
            ['read', 'points_read', 'docs'],
            'does not allow read, points_read and does not list collection docs; add them to it, or choose another '
            'connection',
        ),
    ],
    ids=['a collection it does not allow', 'names it does not allow', 'a connection that allows nothing'],
)
async def test_a_node_needing_more_than_its_connection_allows_is_a_missing_entry_to_allow(
    catalog, engines, stores, keyring, allowed, beyond, lacks
):
    """The run's one refusal names what is missing and the connection, so a client can offer "Allow"."""
    keyring.rows['row-1'] = AccountRef('row-1', 'user', 'qdrant', 'work', '', {}, allowed)
    ts = _proxied()

    with pytest.raises(TaskError) as refused:
        await _start_told(ts, _stored())

    assert refused.value.code == TaskError.AUTH_REQUIRED
    entry = {'node': 'store_1', 'type': 'qdrant', 'reason': REASON_NEEDS_ACCESS, 'scopes': beyond}
    assert _wire(refused.value) == {'missing': [{**entry, 'credentialId': 'row-1'}], 'pipelineKey': DEV_KEY}
    assert str(refused.value) == (
        f'The pipeline needs a credential for "store_1" (qdrant: your Qdrant connection chosen for it {lacks})'
    )
    assert len(ts._task_control) == 0


@pytest.mark.asyncio
async def test_nodes_without_a_row_and_nodes_needing_access_are_named_in_one_refusal(catalog, engines, stores, keyring):
    keyring.rows['row-1'] = AccountRef('row-1', 'user', 'qdrant', 'work', '', {}, ('read', 'points_read'))
    keyring.choose('user', 'user-a', 'store_2', 'row-gone')
    ts = _proxied()

    with pytest.raises(TaskError) as refused:
        await _start_told(ts, _stored(_node('store_1'), _node('store_2')))

    assert _wire(refused.value)['missing'] == [
        {
            'node': 'store_1',
            'type': 'qdrant',
            'reason': REASON_NEEDS_ACCESS,
            'scopes': ['docs'],
            'credentialId': 'row-1',
        },
        {
            'node': 'store_2',
            'type': 'qdrant',
            'reason': REASON_CHOICE_UNUSABLE,
            'scopes': ['read', 'points_read', 'docs'],
        },
    ]


# =============================================================================
# A SCOPE FIELD IS A LITERAL (spec §2 rule 6)
# =============================================================================


def _caller_env(monkeypatch, env: Dict[str, str]) -> None:
    """The caller's environment chain answers ``env``."""
    import ai.account

    monkeypatch.setattr(ai.account.account, 'get_merged_env', AsyncMock(return_value=env))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'env', [{}, {'ROCKETRIDE_COLLECTION': 'stinky', 'ROCKETRIDE_ACCESS': 'write'}], ids=['not set', 'set']
)
@pytest.mark.parametrize(
    'config, field',
    [
        ({'collection': '${ROCKETRIDE_COLLECTION}'}, 'collection'),
        ({'access': '${ROCKETRIDE_ACCESS}'}, 'access'),
    ],
    ids=['a target', 'a mapped field'],
)
async def test_a_start_refuses_a_scope_field_set_from_the_environment_before_any_keyring_read(
    catalog, engines, stores, keyring, monkeypatch, env, config, field
):
    """Set or not, the caller's value never becomes a scope: the node and the field, never an access request."""
    _caller_env(monkeypatch, env)
    ts = _proxied()

    with pytest.raises(TaskError) as refused:
        await _start(ts, _stored(_node(**config)))

    assert refused.value.code == TaskError.INVALID_ARGUMENT and refused.value.field == 'store_1'
    assert 'a scope field must be a literal' in str(refused.value)
    assert '"store_1"' in str(refused.value) and field in str(refused.value)
    assert 'stinky' not in str(refused.value) and '${' not in str(refused.value)
    assert 'missing' not in _wire(refused.value)
    # Refused before anything is read or recorded: no requirement row, no choice asked for
    assert keyring.calls == []
    assert len(ts._task_control) == 0


@pytest.mark.asyncio
async def test_a_restart_refuses_a_scope_field_set_from_the_environment_and_keeps_the_control(
    catalog, engines, stores, keyring, monkeypatch
):
    _caller_env(monkeypatch, {'ROCKETRIDE_COLLECTION': 'stinky'})
    ts = _proxied()
    control = await _start(ts, _stored(_node(collection='docs')))
    keyring.calls.clear()

    with pytest.raises(TaskError, match='a scope field must be a literal') as refused:
        await _restart(ts, control, _stored(_node(collection='${ROCKETRIDE_COLLECTION}')))

    assert refused.value.code == TaskError.INVALID_ARGUMENT and refused.value.field == 'store_1'
    assert keyring.calls == []
    # The control keeps running on what it had
    assert control.credentials['store_1'].scopes == NodeScopes(('read', 'points_read'), ('docs',))


@pytest.mark.asyncio
@pytest.mark.parametrize('collection', ['a/b', 'a%62'], ids=['a slash', 'an escape'])
async def test_a_start_and_a_validation_refuse_a_target_the_proxy_could_never_match_alike(
    catalog, engines, stores, keyring, collection
):
    """A configuration error, never "needs additional access", which allow would then refuse."""
    ts = _proxied()
    node = _node(collection=collection)

    with pytest.raises(TaskError) as refused:
        await _start(ts, _stored(node))

    assert refused.value.code == TaskError.INVALID_ARGUMENT and refused.value.field == 'store_1'
    assert str(refused.value) == f'Node "store_1": {target_refusal("collection")}'
    assert keyring.calls == [] and len(ts._task_control) == 0
    # The validation of the same node says the same, and reads no connection either
    errors = (
        await check_credentials(
            [node], org_id='org-1', user_id='user-a', team_id='team-1', key=DEV_KEY, told=_caller('user-a')
        )
    ).errors
    assert errors == [{'id': 'store_1', 'message': str(refused.value)}]
    assert keyring.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize('changed', [True, False], ids=['the session changed', 'the same session'])
async def test_a_validation_whose_keyring_fails_answers_what_it_found_only_while_the_session_holds(
    stores, keyring, changed
):
    """store_1's lookup finds access it needs; store_2's fails, as the session changes: only the .pipe's own checks then."""
    session = {'current': True}
    original = keyring.choice

    def failing(**arguments):
        if arguments['node_id'] == 'store_2':
            session['current'] = not changed
            raise OSError('the keyring file cannot be read')
        return original(**arguments)

    keyring.choice = failing
    keyring.rows['row-1'] = AccountRef('row-1', 'user', 'qdrant', 'work', '', {}, ('read', 'points_read'))
    nodes = [_node('store_1'), _node('store_2'), _node('store_3', collection='a/b')]

    check = await check_credentials(
        nodes,
        org_id='org-1',
        user_id='user-a',
        team_id='team-1',
        key=DEV_KEY,
        current=lambda: session['current'],
        told=_caller('user-a'),
    )

    pipe_only = [{'id': 'store_3', 'message': f'Node "store_3": {target_refusal("collection")}'}]
    found = [{'id': 'store_1', 'message': LACKS_DOCS.format(node='store_1')}]
    assert check.errors == (pipe_only if changed else pipe_only + found)
    # The failure is said while the session holds: the connections were not all checked
    assert check.warnings == ([] if changed else [{'message': KEYRING_SILENT}])


@pytest.mark.asyncio
async def test_a_validation_whose_first_lookup_fails_warns_and_finds_nothing(stores, keyring):
    """No finding is never read as all checked: the warning says the keyring did not answer, with no error text."""

    def failing(**arguments):
        raise OSError('the keyring file at /secret/path cannot be read')

    keyring.choice = failing

    check = await check_credentials(
        [_node('store_1'), _node('store_2')],
        org_id='org-1',
        user_id='user-a',
        team_id='team-1',
        key=DEV_KEY,
        told=_caller('user-a'),
    )

    assert check.errors == [] and check.warnings == [{'message': KEYRING_SILENT}]
    assert '/secret/path' not in str(check.warnings)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'nodes, env_node, bad_node',
    [
        # A bad literal target before an env-set field of the same node
        ([_node('store_1', collection='a/b', access='${ROCKETRIDE_ACCESS}')], 'store_1', None),
        # A bad literal target on node 1, an env-set field on node 2
        ([_node('store_1', collection='a/b'), _node('store_2', collection='${ROCKETRIDE_X}')], 'store_2', 'store_1'),
    ],
    ids=['one node', 'two nodes'],
)
async def test_a_scope_set_from_the_environment_wins_over_a_bad_literal_at_a_start_and_a_validation(
    catalog, engines, stores, keyring, monkeypatch, nodes, env_node, bad_node
):
    """Rule 6 is looked for in every node first: the pipeline is refused as that, and no keyring is read."""
    _caller_env(monkeypatch, {'ROCKETRIDE_ACCESS': 'write', 'ROCKETRIDE_X': 'stinky'})

    with pytest.raises(ScopeFromEnvironment) as refused:
        await _start(_proxied(), _stored(*nodes))
    check = await check_credentials(
        nodes, org_id='org-1', user_id='user-a', team_id='team-1', key=DEV_KEY, told=_caller('user-a')
    )

    assert refused.value.field == env_node and 'a scope field must be a literal' in str(refused.value)
    assert check.from_env and check.errors[0] == {'id': env_node, 'message': str(refused.value)}
    # The other node's bad target is still reported, after it; the env node is refused as rule 6 alone
    assert [entry['id'] for entry in check.errors] == [env_node] + ([bad_node] if bad_node else [])
    assert 'a/b' not in str(refused.value) and keyring.calls == []


def test_the_env_scan_reads_a_scope_field_as_stored_when_the_config_does_not_fit_its_schema(stores, monkeypatch):
    """An access the enum does not list fails the resolver: the collection is read as stored, and ${...} there still refuses."""
    monkeypatch.setattr(
        node_config, 'resolve_node_config', lambda provider, config: rocketlib.resolveConfig(SCHEMA, config)
    )

    refused = env_scope_refusals(
        [
            ('store_1', STORE, {'collection': '${ROCKETRIDE_X}', 'access': 'bogus'}),
            ('store_2', STORE, {'collection': 'docs', 'access': 'bogus'}),
        ]
    )

    assert list(refused) == ['store_1']
    assert str(refused['store_1']) == 'Node "store_1": collection is set from the environment, and ' + LITERAL_RULE


@pytest.mark.asyncio
async def test_a_bad_literal_target_alone_is_the_target_refusal_at_a_start_and_a_validation(
    catalog, engines, stores, keyring
):
    node = _node('store_1', collection='a/b')

    with pytest.raises(TaskError) as refused:
        await _start(_proxied(), _stored(node))
    check = await check_credentials(
        [node], org_id='org-1', user_id='user-a', team_id='team-1', key=DEV_KEY, told=_caller('user-a')
    )

    assert not isinstance(refused.value, ScopeFromEnvironment)
    assert str(refused.value) == f'Node "store_1": {target_refusal("collection")}'
    assert not check.from_env and check.errors == [{'id': 'store_1', 'message': str(refused.value)}]


@pytest.mark.asyncio
async def test_one_scope_field_set_from_the_environment_stops_every_keyring_read_at_a_start_and_a_validation(
    catalog, engines, stores, keyring, monkeypatch
):
    """Rule 6 refuses the whole pipeline before any keyring read: the literal node beside it is not looked up either."""
    _caller_env(monkeypatch, {'ROCKETRIDE_X': 'stinky'})
    nodes = [_node('store_1', collection='docs'), _node('store_2', collection='${ROCKETRIDE_X}')]

    with pytest.raises(TaskError, match='a scope field must be a literal'):
        await _start(_proxied(), _stored(*nodes))
    check = await check_credentials(
        nodes, org_id='org-1', user_id='user-a', team_id='team-1', key=DEV_KEY, told=_caller('user-a')
    )

    assert keyring.calls == []
    assert check.from_env and [entry['id'] for entry in check.errors] == ['store_2']

    # Every scope a literal: the validation reaches the person's connections again
    literal = await check_credentials(
        nodes[:1], org_id='org-1', user_id='user-a', team_id='team-1', key=DEV_KEY, told=_caller('user-a')
    )
    assert not literal.from_env and keyring.named('choice')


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
    'llm_openai': 'openai',
    'llm_anthropic': 'anthropic',
    'llm_gemini': 'gemini',
    'llm_mistral': 'mistral',
    'llm_xai': 'xai',
    'llm_perplexity': 'perplexity',
    'llm_deepseek': 'deepseek',
    'llm_qwen': 'dashscope',
    'llm_openai_api': 'openai_compatible',
    'llm_nebius': 'nebius',
}


@pytest.fixture
def llms(catalog, monkeypatch):
    """The LLM nodes beside the catalog's: a model leaf and the credentials block of their service."""
    for provider in LLMS:
        monkeypatch.setitem(sharing.DEFAULTS, provider, {'model': 'gpt-4o'})
        monkeypatch.setitem(sharing.PATHS, provider, f'nodes.{provider}')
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
async def test_an_llm_node_with_no_connection_chosen_cannot_start(catalog, engines, llms, provider, kind):
    """A connection of the node's type exists and nobody chose it: the run is refused naming the node."""
    ring = _Keyring(AccountRef('row-9', 'user', kind, 'llm', '', {}, ()))
    set_keyring_backend(ring)
    llm = {'id': 'llm_1', 'provider': provider, 'config': {}, 'input': [{'lane': 'questions', 'from': 'webhook_1'}]}
    ts = _proxied()
    try:
        with pytest.raises(TaskError) as refused:
            await _start_told(ts, _pipeline(extra=llm))
    finally:
        set_keyring_backend(None)

    assert refused.value.code == TaskError.AUTH_REQUIRED
    missing = [{'node': 'llm_1', 'type': kind, 'reason': REASON_NOT_CHOSEN, 'scopes': []}]
    assert _wire(refused.value) == {'missing': missing, 'pipelineKey': DEV_KEY}
    assert '"llm_1"' in str(refused.value) and REASON_NOT_CHOSEN in str(refused.value)
    assert len(ts._task_control) == 0 and len(ts._engines) == 0


# =============================================================================
# A VALIDATION'S BINDINGS (R344 group 4a): each credentialed node bound or not, and why
# =============================================================================


async def _bindings(nodes, **arguments):
    """The check of ``nodes`` for user-a of org-1, home team-1, under the dev key, unless the arguments say otherwise."""
    called = {
        'org_id': 'org-1',
        'user_id': 'user-a',
        'team_id': 'team-1',
        'key': DEV_KEY,
        'told': _caller('user-a'),
        **arguments,
    }
    return await check_credentials(nodes, **called)


def _entry(node_id='store_1', **rest):
    """A binding entry of a STORE node (its type is qdrant)."""
    return {'id': node_id, 'provider': STORE, 'type': 'qdrant', **rest}


@pytest.mark.asyncio
async def test_a_bound_node_names_its_connection_and_the_level_that_chose_it(stores, keyring):
    keyring.rows[OTHER_ROW.row_id] = OTHER_ROW
    keyring.rows[ORG_ROW.row_id] = ORG_ROW
    keyring.everyone = None
    keyring.choose('user', 'user-a', 'store_1', ROW.row_id)
    keyring.choose('team', 'team-1', 'store_2', OTHER_ROW.row_id)
    keyring.choose('org', 'org-1', 'store_3', ORG_ROW.row_id)

    check = await _bindings([_node('store_1'), _node('store_2'), _node('store_3')])

    assert check.errors == [] and check.warnings == []
    assert check.bindings == [
        _entry('store_1', status='bound', level='user', connection={'id': 'row-1', 'name': 'work'}),
        _entry('store_2', status='bound', level='team', connection={'id': 'row-2', 'name': 'team-store'}),
        _entry('store_3', status='bound', level='org', connection={'id': 'row-3', 'name': 'org-store'}),
    ]


@pytest.mark.asyncio
async def test_an_unbound_node_says_why_by_code_with_the_errors_own_sentence(stores, keyring):
    keyring.everyone = None
    # store_1: a connection of the type is open to the person, none chosen
    # store_2: the chosen row is gone or disabled; store_3: it is another level's row
    keyring.choose('user', 'user-a', 'store_2', 'row-gone')
    keyring.rows[ORG_ROW.row_id] = ORG_ROW
    keyring.choose('user', 'user-a', 'store_3', ORG_ROW.row_id)

    check = await _bindings([_node('store_1'), _node('store_2'), _node('store_3')])

    reasons = [(entry['id'], entry['status'], entry['reason']) for entry in check.bindings]
    assert reasons == [
        ('store_1', 'unbound', 'none_chosen'),
        ('store_2', 'unbound', 'disabled'),
        ('store_3', 'unbound', 'chosen_unusable'),
    ]
    # Each sentence is the error's own, and the errors are what they always were
    assert [entry['message'] for entry in check.bindings] == [entry['message'] for entry in check.errors]
    assert [entry['message'] for entry in check.errors] == [
        f'The pipeline needs a credential for "store_1" (qdrant: {REASON_NOT_CHOSEN}: choose a Qdrant connection)',
        f'The pipeline needs a credential for "store_2" (qdrant: {REASON_CHOICE_UNUSABLE})',
        f'The pipeline needs a credential for "store_3" (qdrant: {REASON_CHOICE_UNUSABLE})',
    ]
    assert all('level' not in entry and 'connection' not in entry for entry in check.bindings)


@pytest.mark.asyncio
async def test_no_connection_of_the_type_is_its_own_code(stores):
    ring = _Keyring(everyone=None)
    ring.usable = lambda **_: [AccountRef('row-x', 'org', 'openai', 'llm', '', {}, ())]
    set_keyring_backend(ring)
    try:
        check = await _bindings([_node('store_1')])
    finally:
        set_keyring_backend(None)
    assert [(entry['status'], entry['reason']) for entry in check.bindings] == [('unbound', 'no_connection_of_type')]
    assert 'no Qdrant connection yet: create one' in check.errors[0]['message']


@pytest.mark.asyncio
async def test_a_per_call_node_is_bound_when_its_connection_lists_a_target_of_its_own(stores, keyring, monkeypatch):
    # Proxy's per-call scopes (8a207b9907): the node has no targets, so never "insufficient" for them
    monkeypatch.setitem(BLOCK, 'scopes', ['read', {'field': 'collection', 'perCall': True}])
    keyring.rows['row-1'] = AccountRef('row-1', 'user', 'qdrant', 'work', '', {}, ('read', 'docs'))

    check = await _bindings([_node('store_1')])

    assert check.errors == []
    assert check.bindings == [_entry(status='bound', level='user', connection={'id': 'row-1', 'name': 'work'})]


@pytest.mark.asyncio
async def test_a_per_call_node_whose_connection_lists_no_target_is_unbound_by_its_own_code(
    stores, keyring, monkeypatch
):
    # The start's own refusal (REASON_LISTS_NOTHING), with the connection that lists nothing
    monkeypatch.setitem(BLOCK, 'scopes', ['read', {'field': 'collection', 'perCall': True}])
    keyring.rows['row-1'] = AccountRef('row-1', 'user', 'qdrant', 'work', '', {}, ('read',))

    check = await _bindings([_node('store_1')])

    message = (
        'The pipeline needs a credential for "store_1" (qdrant: your Qdrant connection chosen for it lists no '
        'collection, and the node uses only the collections its connection lists; add one to it, or choose '
        'another connection)'
    )
    assert check.errors == [{'id': 'store_1', 'message': message}]
    assert check.bindings == [
        _entry(
            status='unbound',
            level='user',
            connection={'id': 'row-1', 'name': 'work'},
            reason='lists_no_target',
            message=message,
        )
    ]


@pytest.mark.asyncio
async def test_a_connection_short_of_scopes_is_insufficient_naming_what_is_missing(stores, keyring):
    keyring.rows['row-1'] = AccountRef('row-1', 'user', 'qdrant', 'work', '', {}, ('read', 'points_read'))

    check = await _bindings([_node('store_1')])

    assert check.bindings == [
        _entry(status='insufficient', level='user', connection={'id': 'row-1', 'name': 'work'}, missing=['docs'])
    ]
    assert check.errors == [{'id': 'store_1', 'message': LACKS_DOCS.format(node='store_1')}]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'arguments, code',
    [
        ({'org_id': ''}, 'signed_out'),
        ({'user_id': ''}, 'signed_out'),
        ({'key': ''}, 'no_project_id'),
        ({'key': '', 'single': True}, 'single_component'),
        ({'key': 'dev:' + 'k' * MAX_PIPELINE_KEY}, 'pipeline_key_too_long'),
        ({'unchecked': 'session_changed'}, 'session_changed'),
    ],
)
async def test_a_node_not_looked_up_says_why(stores, keyring, arguments, code):
    check = await _bindings([_node('store_1')], **arguments)

    assert [(entry['status'], entry['reason']) for entry in check.bindings] == [('unchecked', code)]
    assert check.bindings[0]['message']
    if code != 'pipeline_key_too_long':
        assert keyring.calls == []


@pytest.mark.asyncio
async def test_a_keyring_that_stops_answering_leaves_the_rest_unchecked_and_a_changed_session_answers_none(
    stores, keyring
):
    original = keyring.choice

    def failing(**arguments):
        if arguments['node_id'] == 'store_2':
            raise OSError('the keyring file cannot be read')
        return original(**arguments)

    keyring.choice = failing
    nodes = [_node('store_1'), _node('store_2'), _node('store_3')]

    check = await _bindings(nodes)
    assert [(entry['id'], entry['status'], entry.get('reason')) for entry in check.bindings] == [
        ('store_1', 'bound', None),
        ('store_2', 'unchecked', 'keyring_silent'),
        ('store_3', 'unchecked', 'keyring_silent'),
    ]
    assert check.warnings == [{'message': KEYRING_SILENT}]

    # A session replaced during the lookups is answered no finding of that keyring
    session = {'current': True}
    keyring.choice = lambda **arguments: (session.update(current=False), original(**arguments))[1]
    changed = await _bindings(nodes, current=lambda: session['current'])
    assert {(entry['status'], entry['reason']) for entry in changed.bindings} == {('unchecked', 'session_changed')}
    assert changed.errors == [] and changed.warnings == []


@pytest.mark.asyncio
async def test_a_second_component_of_the_same_id_keeps_its_own_errors_and_adds_no_entry(stores, keyring):
    # R357: the errors are what they were before the bindings; the answer keeps one entry per id, the first's
    alone = await _bindings([_node('store_1', collection='a/b')])
    twice = await _bindings([_node('store_1'), _node('store_1', collection='a/b')])

    assert [entry['id'] for entry in twice.bindings] == ['store_1']
    assert alone.errors and all(error in twice.errors for error in alone.errors)


@pytest.mark.asyncio
async def test_a_second_component_of_the_same_id_never_writes_its_lookup_into_the_firsts_entry(stores, keyring):
    # The first is bound; the second, under the same id, asks for a collection the connection
    # does not list. Its error stands, but the one entry the answer keeps is the first's own
    check = await _bindings([_node('store_1'), _node('store_1', collection='elsewhere')])

    assert check.bindings == [_entry(status='bound', level='user', connection={'id': 'row-1', 'name': 'work'})]
    assert any('does not list collection elsewhere' in error['message'] for error in check.errors)


@pytest.mark.asyncio
async def test_a_node_refused_for_its_own_settings_or_rule_6_is_not_looked_up(stores, keyring, monkeypatch):
    check = await _bindings([_node('store_1', collection='a/b'), _node('store_2')])
    assert [(entry['id'], entry['status'], entry.get('reason')) for entry in check.bindings] == [
        ('store_1', 'unchecked', 'node_error'),
        ('store_2', 'bound', None),
    ]

    _caller_env(monkeypatch, {'ROCKETRIDE_X': 'stinky'})
    from_env = await _bindings([_node('store_1', collection='${ROCKETRIDE_X}'), _node('store_2')])
    assert {(entry['status'], entry['reason']) for entry in from_env.bindings} == {
        ('unchecked', 'scope_from_environment')
    }


@pytest.mark.asyncio
async def test_every_reason_a_binding_carries_is_one_of_the_closed_set(stores, keyring):
    from ai.modules.task.task_credentials import BINDING_REASONS, UNCHECKED_REASONS

    keyring.everyone = None
    check = await _bindings([_node('store_1')])
    unchecked = await _bindings([_node('store_1')], key='')

    for entry in [*check.bindings, *unchecked.bindings]:
        assert entry['reason'] in BINDING_REASONS
    assert set(UNCHECKED_REASONS) <= BINDING_REASONS
    assert BINDING_REASONS == {
        'none_chosen',
        'chosen_unusable',
        'no_connection_of_type',
        'no_keyring',
        'disabled',
        'connection_mismatch',
        'lists_no_target',
        *UNCHECKED_REASONS,
    }


# =============================================================================
# A NODE'S CONNECTION IS THE ONE ITS CONFIG NAMES (R344 A2: azure's account label)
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


@pytest.fixture
def matched(stores, monkeypatch):
    """STORE's block names its collection as the connection's url (any non-secret field serves the test)."""
    monkeypatch.setitem(SERVICE['credentials'], 'matches', {'url': 'collection'})


@pytest.mark.asyncio
async def test_a_start_refuses_a_connection_for_another_value_naming_both(catalog, engines, matched, keyring):
    with pytest.raises(TaskError) as refused:
        await _start_told(_proxied(), _stored(_node('store_1', collection='docs')))

    expected = (
        'Node "store_1": its collection is "docs", but its qdrant connection "work" is for the url '
        '"https://q.example.com": choose a qdrant connection for "docs", or set collection to "https://q.example.com"'
    )
    assert refused.value.code == TaskError.INVALID_ARGUMENT and refused.value.field == 'store_1'
    assert str(refused.value) == expected


@pytest.mark.asyncio
async def test_a_validation_says_the_same_and_the_binding_names_the_connection(matched, keyring):
    check = await _bindings([_node('store_1', collection='docs')])

    message = check.errors[0]['message']
    assert (
        check.errors == [{'id': 'store_1', 'message': message}] and 'is for the url "https://q.example.com"' in message
    )
    assert check.bindings == [
        _entry(
            status='unbound',
            level='user',
            connection={'id': 'row-1', 'name': 'work'},
            reason='connection_mismatch',
            message=message,
        )
    ]


@pytest.mark.asyncio
async def test_a_connection_whose_value_agrees_is_bound(matched, keyring):
    keyring.rows['row-1'] = AccountRef('row-1', 'user', 'qdrant', 'work', '', {'url': 'docs'}, ALLOWED)

    check = await _bindings([_node('store_1', collection='docs')])

    assert check.errors == []
    assert [entry['status'] for entry in check.bindings] == ['bound']


# ==== Targets are names ==============================================================


def test_a_connection_admits_a_target_by_its_name_or_a_pattern_it_lists():
    from ai.egress.credential_types import parse_type

    from ...egress.types_fixture import bearer

    ctype = parse_type('buckets', bearer(scoped=True))
    decl = CredentialDecl('buckets', (ScopeField('bucket'),), None, False)
    assert node_scopes(decl, {'bucket': ['logs-*', 'logs-[a']}, 'store_1').targets == ('logs-*', 'logs-[a')
    # A connection allows a target by its name, or by a pattern it lists (the same rule for every type)
    assert needs_beyond(ctype, ['logs-*'], NodeScopes((), ('logs-a', 'logs-*'))) == []
    assert needs_beyond(ctype, ['*'], NodeScopes((), ('logs-a',))) == []
    assert needs_beyond(ctype, ['docs'], NodeScopes((), ('logs-a', 'docs'))) == ['logs-a']


def _acting_user_scopes(user):
    """What a Microsoft 365 node in app mode asks of its users connection: its acting user."""
    decl = CredentialDecl('microsoft_users', (ScopeField('userPrincipalName'),), None, False)
    return node_scopes(decl, {'userPrincipalName': user}, 'excel_1')


def test_a_microsoft_users_connection_listing_a_pattern_admits_the_acting_users_it_matches():
    from ...egress.types_fixture import fixture_types

    users = fixture_types().get('microsoft_users')
    # A users connection's list is read with the one rule, as every type's: *@contoso.com admits
    # an acting user of that domain and no other, and a listed name admits that user alone
    assert needs_beyond(users, ['*@contoso.com'], _acting_user_scopes('alice@contoso.com')) == []
    assert needs_beyond(users, ['*@contoso.com'], _acting_user_scopes('bob@fabrikam.com')) == ['bob@fabrikam.com']
    assert needs_beyond(users, ['alice@contoso.com'], _acting_user_scopes('alice@contoso.com')) == []
    assert needs_beyond(users, ['alice@contoso.com'], _acting_user_scopes('eve@contoso.com')) == ['eve@contoso.com']


@pytest.fixture
def acting_user(stores, keyring, monkeypatch):
    """STORE as a Microsoft 365 node in app mode, on a users connection listing ``*@contoso.com``."""
    block = {'type': 'microsoft_users', 'scopes': [{'field': 'userPrincipalName'}]}
    monkeypatch.setitem(SERVICE, 'credentials', block)
    monkeypatch.setitem(
        SCHEMA, 'properties', [{'name': 'userPrincipalName', 'path': 'userPrincipalName', 'type': 'string'}]
    )
    monkeypatch.setitem(SCHEMA, 'params', [])
    monkeypatch.setitem(sharing.DEFAULTS, STORE, {'userPrincipalName': ''})
    fields = {'tenantId': 'contoso.onmicrosoft.com', 'clientId': 'app-1'}
    keyring.rows['row-1'] = AccountRef('row-1', 'user', 'microsoft_users', 'contoso', '', fields, ('*@contoso.com',))


@pytest.mark.asyncio
async def test_a_run_starts_a_node_whose_acting_user_its_users_connections_pattern_matches(acting_user):
    check = await _bindings([_node('store_1', userPrincipalName='alice@contoso.com')])

    assert check.errors == []
    assert [entry['status'] for entry in check.bindings] == ['bound']


@pytest.mark.asyncio
async def test_a_run_refuses_a_node_whose_acting_user_its_users_connections_pattern_does_not_match(acting_user):
    check = await _bindings([_node('store_1', userPrincipalName='bob@fabrikam.com')])

    [error] = check.errors
    assert error['message'] == (
        'The pipeline needs a credential for "store_1" (microsoft_users: your Microsoft 365 users (app) connection '
        'chosen for it does not list user principal name bob@fabrikam.com; add it to that connection, or choose '
        'another)'
    )


# ==== What a node needs of its database ("needs", postgres item 14) ==================


def test_a_nodes_declared_need_of_its_database_is_read_and_one_its_type_cannot_meet_refused():
    from ai.egress.credential_types import CredentialTypes, parse_type

    from ...egress.types_fixture import login

    postgres = parse_type('postgres', login())
    service = {'credentials': {'type': 'postgres', 'scopes': ['write', {'field': 'database'}], 'needs': ['pgvector']}}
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
    """What a converted database node asks of its connection: the write tier and its database."""
    decl = CredentialDecl('postgres', ('write', ScopeField('database')), None, True)
    return node_scopes(decl, {'database': database}, 'db_1')


def test_a_database_node_whose_connection_does_not_list_its_database_needs_additional_access():
    from ai.egress.credential_types import parse_type

    from ...egress.types_fixture import login

    postgres = parse_type('postgres', login())
    scopes = _database_node_scopes('sales')
    # The run start refuses it: the database is not among those the connection lists
    assert needs_beyond(postgres, ['write', 'reports'], scopes) == ['sales']
    # Listed by name, it starts. A pattern in the connection's database list admits the names it
    # matches, as on every type: sa* admits sales and not reports, and * admits any database
    assert needs_beyond(postgres, ['write', 'sales'], scopes) == []
    assert needs_beyond(postgres, ['write', 'sa*'], scopes) == []
    assert needs_beyond(postgres, ['write', 'sa*'], _database_node_scopes('reports')) == ['reports']
    assert needs_beyond(postgres, ['write', '*'], scopes) == []


def test_a_read_only_connection_cannot_start_a_node_that_declares_write():
    from ai.egress.credential_types import parse_type

    from ...egress.types_fixture import login

    postgres = parse_type('postgres', login())
    scopes = _database_node_scopes('sales')
    # The node declares write; a connection granting only read does not start it, and never falls back to read
    assert needs_beyond(postgres, ['read', 'sales'], scopes) == ['write']
    assert needs_beyond(postgres, ['sales'], scopes) == ['write']
    assert needs_beyond(postgres, ['read', 'write', 'sales'], scopes) == []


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


@pytest.mark.parametrize(
    ('reason', 'said'),
    [
        # The two a person fixes by choosing or creating a connection: what to do, by the type's label
        (REASON_NOT_CHOSEN, 'no connection chosen: choose a Qdrant connection'),
        (REASON_NONE, 'no Qdrant connection yet: create one'),
        # The rest as they are
        (REASON_CHOICE_UNUSABLE, REASON_CHOICE_UNUSABLE),
        (REASON_NEEDS_ACCESS, REASON_NEEDS_ACCESS),
        (REASON_NO_KEYRING, REASON_NO_KEYRING),
    ],
)
def test_the_refusal_says_what_to_do_by_the_types_label_and_names_no_place(reason, said):
    """The sentence a person reads; the entry's reason stays machine-readable, and no menu path is named."""
    from ai.modules.task import task_credentials

    entry = {'node': 'store_1', 'type': 'qdrant', 'reason': reason}

    assert task_credentials.missing_text(entry) == f'"store_1" (qdrant: {said})'
    assert entry['reason'] == reason
    assert 'Settings' not in task_credentials.missing_text(entry)


def test_a_type_with_no_label_is_named_by_its_own_name(monkeypatch):
    from ai.modules.task import task_credentials

    monkeypatch.setattr(task_credentials, 'credential_types', lambda: {})

    assert task_credentials.missing_text({'node': 'x_1', 'type': 'nosuchtype', 'reason': REASON_NOT_CHOSEN}) == (
        '"x_1" (nosuchtype: no connection chosen: choose a nosuchtype connection)'
    )


# ==== What a refusal says of a connection, and to whom ================================

#: A database node that writes: the write tier and the database it names.
PG_WRITE = CredentialDecl('postgres', ('write', ScopeField('database')), None, True)

#: A database node that reads.
PG_READ = CredentialDecl('postgres', ('read', ScopeField('database')), None, True)

#: A store whose collection is chosen per call.
QDRANT_PER_CALL = CredentialDecl('qdrant', ('read', ScopeField('collection', True)))


@pytest.mark.parametrize(
    ('decl', 'database', 'reason', 'beyond', 'level', 'shown', 'said'),
    [
        (
            PG_WRITE,
            'hr',
            REASON_NEEDS_ACCESS,
            ['write', 'hr'],
            'user',
            True,
            '"db_1" (postgres: your PostgreSQL connection chosen for it does not allow write and does not list '
            'database hr; add them to it, or choose another connection)',
        ),
        (
            PG_WRITE,
            'hr',
            REASON_NEEDS_ACCESS,
            ['write'],
            'team',
            True,
            '"db_1" (postgres: your team\'s PostgreSQL connection chosen for it does not allow write; add it to that '
            'connection, or choose another)',
        ),
        (
            PG_READ,
            'hr',
            REASON_NEEDS_ACCESS,
            ['read'],
            'org',
            True,
            '"db_1" (postgres: the organization\'s PostgreSQL connection chosen for it does not allow read; add it to '
            'that connection, or choose another)',
        ),
        (
            PG_WRITE,
            ['hr', 'sales'],
            REASON_NEEDS_ACCESS,
            ['hr', 'sales'],
            'user',
            True,
            '"db_1" (postgres: your PostgreSQL connection chosen for it does not list database hr, sales; add them to '
            'it, or choose another connection)',
        ),
        (
            QDRANT_PER_CALL,
            None,
            REASON_LISTS_NOTHING,
            [],
            'user',
            True,
            '"db_1" (qdrant: your Qdrant connection chosen for it lists no collection, and the node uses only the '
            'collections its connection lists; add one to it, or choose another connection)',
        ),
        (
            PG_WRITE,
            'hr',
            REASON_NEEDS_ACCESS,
            ['write'],
            'team',
            False,
            '"db_1" (postgres: the PostgreSQL connection your team chose for it does not allow everything the node '
            "needs; ask that team's admin to change it, or choose a connection of your own)",
        ),
        (
            PG_WRITE,
            'hr',
            REASON_NEEDS_ACCESS,
            ['write'],
            'org',
            False,
            '"db_1" (postgres: the PostgreSQL connection your organization chose for it does not allow everything the '
            'node needs; ask an organization admin to change it, or choose a connection of your own)',
        ),
        (
            PG_WRITE,
            'hr',
            'no connection in this run',
            [],
            'user',
            False,
            '"db_1" (postgres: the node has no connection of this type in this run)',
        ),
    ],
    ids=[
        '1 own: a tier and a database',
        '2 a team connection they see',
        '3 the orgs, read',
        '4 several databases',
        '5 per-call: no collection listed',
        '6 a team connection they cannot see',
        '6 the orgs, which they cannot see',
        '7 another persons ladder',
    ],
)
def test_the_refusal_says_what_the_connection_lacks_only_to_one_who_sees_it(
    decl, database, reason, beyond, level, shown, said
):
    """The approved sentences, word for word: what a row lacks to one who sees it, its level to others, nothing on another's ladder."""
    from ai.modules.task import task_credentials

    scopes = node_scopes(decl, {} if database is None else {'database': database}, 'db_1')
    entry = {'node': 'db_1', 'type': decl.type, 'reason': reason}
    detail = task_credentials.missing_detail(decl, scopes, beyond, level, shown=shown)

    assert task_credentials.missing_text(entry, detail) == said
    # The server names no place: the client says where connections are changed
    assert 'Agent Connections' not in said and entry['reason'] == reason


def test_a_targets_noun_is_its_one_scope_fields_name_in_words():
    from ai.modules.task import task_credentials

    assert task_credentials.target_noun(CredentialDecl('s3', (ScopeField('bucketName'),))) == 'bucket name'
    assert task_credentials.target_noun(PG_WRITE) == 'database'
    two = CredentialDecl('s3', (ScopeField('bucket'), ScopeField('prefix')))
    assert task_credentials.target_noun(two) == 'target'


def _no_home_team():
    """user-a through a key scoped to no one team: no home team, so the ladder's team is their dev team, team-1."""
    return _caller('user-a', dev_team='team-1', teams=('team-1', 'team-2'), endpoints=['acme.*'])


#: The team's connection, which allows the node's names but not its collection.
TEAM_SHORT = AccountRef('row-2', 'team', 'qdrant', 'team-store', '', {}, ('read', 'points_read'))


@pytest.mark.asyncio
async def test_a_start_names_a_home_team_connection_its_caller_sees(catalog, engines, stores, keyring):
    """Case 2 end to end: the caller's home team chose it, so their own list shows it, and the refusal says what it lacks."""
    keyring.everyone = None
    keyring.rows[TEAM_SHORT.row_id] = TEAM_SHORT
    keyring.choose('team', 'team-1', 'store_1', TEAM_SHORT.row_id)

    with pytest.raises(TaskError) as refused:
        await _start_told(_proxied(), _stored())

    assert _wire(refused.value)['missing'] == [
        {
            'node': 'store_1',
            'type': 'qdrant',
            'reason': REASON_NEEDS_ACCESS,
            'scopes': ['docs'],
            'credentialId': 'row-2',
        }
    ]
    assert str(refused.value) == (
        'The pipeline needs a credential for "store_1" (qdrant: your team\'s Qdrant connection chosen for it does not '
        'list collection docs; add it to that connection, or choose another)'
    )


@pytest.mark.asyncio
async def test_a_team_connection_reached_through_the_dev_team_its_caller_cannot_see_is_reduced(
    catalog, engines, stores, keyring
):
    """No home team: the ladder reads the dev team, whose connections the caller's own list does not show."""
    keyring.everyone = None
    keyring.rows[TEAM_SHORT.row_id] = TEAM_SHORT
    keyring.choose('team', 'team-1', 'store_1', TEAM_SHORT.row_id)

    with pytest.raises(TaskError) as refused:
        await _start_told(_proxied(), _stored(), _no_home_team())

    entry = {'node': 'store_1', 'type': 'qdrant', 'reason': REASON_NEEDS_ACCESS, 'scopes': FULL_NEEDS}
    assert _wire(refused.value) == {'missing': [entry], 'pipelineKey': DEV_KEY}
    assert str(refused.value) == TEAM_HIDDEN
    assert 'team-store' not in str(refused.value) and 'row-2' not in str(refused.value)


async def _team_run(ts, *, user='', trigger='', pipeline=None):
    """A team-owned run of ``pipeline`` (the tests' by default): a caller's on the team rung, or one no person is told of."""
    from ai.modules.task.task_control import DeploymentRef

    result = await ts.start_task(
        {'command': 'execute', 'arguments': {'pipeline': copy.deepcopy(pipeline) if pipeline else _stored()}},
        MagicMock(),
        client_id=user,
        user_id=user,
        team_id='team-1',
        org_id='org-1',
        run_kind='deploy',
        owner_kind='team',
        rung='team',
        developer_id='acme',
        caller_id=user,
        trigger=trigger,
        deployment=DeploymentRef(org_id='org-1', team_id='team-1', project_id='docBrain'),
    )
    return ts._task_control[result['token']]


@pytest.mark.asyncio
async def test_a_restart_by_another_member_names_nothing_of_the_callers_own_connection(
    catalog, engines, stores, keyring, released
):
    """user-b restarts user-a's team control: the ladder is user-a's, so user-b is told nothing of its connection."""
    ts = _proxied()
    control = await _team_run(ts, user='user-a')
    # user-a's own connection, which only user-a's list shows, no longer lists the collection
    keyring.rows['row-1'] = AccountRef('row-1', 'user', 'qdrant', 'work', '', {}, ('read', 'points_read'))

    with pytest.raises(TaskError) as refused:
        await _restart(ts, control, _stored(), user='user-b')

    assert _wire(refused.value) == {'missing': [UNAVAILABLE], 'pipelineKey': 'acme.docBrain'}
    assert str(refused.value) == ANOTHER_PERSON
    # The run's own person restarting it is told what their own connection lacks
    with pytest.raises(TaskError) as own:
        await _restart(ts, control, _stored(), user='user-a')
    assert _wire(own.value)['missing'][0]['credentialId'] == 'row-1'
    assert str(own.value) == LACKS_DOCS.format(node='store_1')


def _team_short(keyring) -> None:
    """A team connection short of the collection, chosen for store_1 at team-1: one a person told may not see."""
    keyring.everyone = None
    keyring.rows[TEAM_SHORT.row_id] = TEAM_SHORT
    keyring.choose('team', 'team-1', 'store_1', TEAM_SHORT.row_id)
    keyring.choose('team', 'team-1', 'store_1', TEAM_SHORT.row_id, key='acme.docBrain')


@pytest.mark.asyncio
async def test_the_runs_own_person_signed_into_another_org_is_told_as_another_person(
    catalog, engines, stores, keyring, released
):
    """user-a restarts their own org-1 dev run while signed into org-2: that org's list shows nothing of org-1's."""
    ts = _proxied()
    control = await _start_told(ts, _stored())
    assert control.owner_kind == 'user' and control.orgId == 'org-1'
    # user-a's own org-1 connection, which their org-1 list shows, no longer lists the collection
    keyring.rows['row-1'] = AccountRef('row-1', 'user', 'qdrant', 'work', '', {}, ('read', 'points_read'))
    conn = MagicMock()
    conn._account_info = _caller('user-a', org='org-2', teams=('team-9',), dev_team='team-9')
    request = {'arguments': {'token': control.control_id, 'pipeline': copy.deepcopy(_stored())}}

    with pytest.raises(TaskError) as refused:
        await ts.restart_task(request, conn=conn)

    assert _wire(refused.value) == {'missing': [UNAVAILABLE], 'pipelineKey': DEV_KEY}
    assert str(refused.value) == ANOTHER_PERSON
    # Signed into org-1, the same person is told what their own connection lacks
    own = MagicMock()
    own._account_info = _caller('user-a')
    with pytest.raises(TaskError) as told:
        await ts.restart_task(request, conn=own)
    assert _wire(told.value)['missing'][0]['credentialId'] == 'row-1'


async def _run_refusal(path: str, ts, keyring) -> TaskError:
    """The refusal a run path gives for a connection its person told may not see, as raised."""
    if path == 'restart':
        control = await _team_run(ts, user='user-a')
        keyring.rows['row-1'] = AccountRef('row-1', 'user', 'qdrant', 'work', '', {}, ('read', 'points_read'))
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
    """The structured entry one path gives for a connection its person told may not see, and the refusal's text."""
    if path != 'validation':
        refusal = await _run_refusal(path, ts, keyring)
        return _wire(refusal)['missing'][0], str(refusal)

    # A validation: the same team connection, for a person whose own list does not show it
    _team_short(keyring)
    check = await check_credentials(
        [_node('store_1')], org_id='org-1', user_id='user-a', team_id='team-1', key=DEV_KEY, told=_no_home_team()
    )
    binding = dict(check.bindings[0])
    # The validation's entry names the row by ``connection``, and what it needs by ``missing``
    binding['scopes'] = binding.pop('missing')
    return binding, check.errors[0]['message']


@pytest.mark.asyncio
@pytest.mark.parametrize('path', ['start', 'restart', 'run-now', 'scheduled', 'validation'])
async def test_a_refusal_for_one_who_cannot_see_the_connection_carries_no_id_and_nothing_of_the_row(
    catalog, engines, stores, keyring, released, path
):
    """Cases 6 and 7 on every path: no connection id, and the node's whole needs from the .pipe, never what the row lacks."""
    entry, text = await _refused_entry(path, _proxied(), keyring)

    assert 'credentialId' not in entry and 'connection' not in entry
    assert entry['scopes'] == FULL_NEEDS
    assert text == (ANOTHER_PERSON if path == 'restart' else TEAM_HIDDEN)


@pytest.mark.asyncio
@pytest.mark.parametrize('path', ['start', 'restart', 'run-now', 'scheduled'])
async def test_a_hidden_connections_entry_text_is_the_message_sentence_and_names_nothing_of_the_row(
    catalog, engines, stores, keyring, released, path
):
    """The entry's own sentence is built from the same reduced entry: no connection id or name, and no scope at all."""
    refusal = await _run_refusal(path, _proxied(), keyring)
    [entry] = refusal.wire_fields()['missing']

    assert str(refusal) == f'The pipeline needs a credential for {entry["text"]}'
    for hidden in ('row-1', 'row-2', 'work', 'team-store', *FULL_NEEDS):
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
        await sharing._resolve(_proxied(), sharing.ADDRESS, _caller('user-a'), 'task.data')

    [entry] = _wire(refused.value)['missing']
    assert entry['credentialId'] == TEAM_SHORT.row_id
    assert 'docs' in entry['scopes'] and 'points_read' not in entry['scopes']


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
    from ai.modules.task.task_control import DeploymentRef, unattended_attribution
    from ai.modules.task.task_server_facade import start_server_task_as_team

    _team_short(keyring)
    pipeline = _stored()
    pipeline['source'] = 'webhook_1'

    with pytest.raises(TaskError) as refused:
        await start_server_task_as_team(
            _proxied(),
            pipeline,
            attribution=unattended_attribution('=team/team-1', org_id='org-1', billing_stamp='team-1'),
            deployment=DeploymentRef(org_id='org-1', team_id='=team/team-1', project_id='acme.docBrain'),
            trigger=trigger,
        )

    [entry] = _wire(refused.value)['missing']
    assert 'credentialId' not in entry and entry['scopes'] == FULL_NEEDS
    assert str(refused.value) == TEAM_HIDDEN


@pytest.mark.asyncio
async def test_a_key_scoped_to_endpoints_is_told_no_connection_since_it_may_list_none(
    catalog, engines, stores, keyring, released, deployments
):
    """A key whose endpoints scope may not send rrext_credentials lists nothing, so its refusal names nothing."""
    from ai.modules.task import task_credentials

    scoped = _caller('user-a', endpoints=['acme.docBrain.*'])
    assert await task_credentials.levels_seen(scoped) == frozenset()
    # Its submit by name of a team publication, the run its scope admits: the home team's row, which the same
    # person's unscoped session is told of (the submit-by-name test above), is named by its level alone
    deployments.deploy('=team/team-1', pipeline=_stored())
    _team_short(keyring)

    with pytest.raises(TaskError) as refused:
        await sharing._resolve(_proxied(), sharing.ADDRESS, scoped, 'task.data')

    [entry] = _wire(refused.value)['missing']
    assert 'credentialId' not in entry and entry['scopes'] == FULL_NEEDS
    assert str(refused.value) == TEAM_HIDDEN


#: A team row for a per-call node that lists no target, and one that lists a target but lacks the fixed name.
TEAM_NO_TARGET = AccountRef('row-2', 'team', 'qdrant', 'team-store', '', {}, ('read',))
TEAM_NO_READ = AccountRef('row-2', 'team', 'qdrant', 'team-store', '', {}, ('points_read', 'docs'))


@pytest.mark.asyncio
async def test_a_hidden_row_that_lists_no_target_is_told_as_any_hidden_row_short_of_the_nodes_needs(
    catalog, engines, stores, keyring, released, monkeypatch
):
    """Whether a row the person cannot view lists a target is the row's: the same refusal and binding either way."""
    monkeypatch.setitem(BLOCK, 'scopes', ['read', {'field': 'collection', 'perCall': True}])

    async def told(row: AccountRef) -> tuple:
        keyring.everyone = None
        keyring.rows = {row.row_id: row}
        keyring.choose('team', 'team-1', 'store_1', row.row_id)
        with pytest.raises(TaskError) as refused:
            await _start_told(_proxied(), _stored(), _no_home_team())
        check = await check_credentials(
            [_node('store_1')], org_id='org-1', user_id='user-a', team_id='team-1', key=DEV_KEY, told=_no_home_team()
        )
        return refused.value.wire_fields(), str(refused.value), check.bindings, check.errors

    no_target, no_read = await told(TEAM_NO_TARGET), await told(TEAM_NO_READ)

    assert no_target == no_read
    wire, _message, bindings, _errors = no_target
    assert wire['missing'][0]['reason'] == 'needs additional access' and 'credentialId' not in wire['missing'][0]
    assert bindings[0]['status'] == 'insufficient' and 'connection' not in bindings[0]
    assert 'lists_no_target' not in json.dumps(no_target) and REASON_LISTS_NOTHING not in json.dumps(no_target)


@pytest.mark.asyncio
async def test_a_validation_told_no_person_names_no_connection(catalog, engines, stores, keyring):
    """``told`` left out is no one: even the validating user's home-team connection is named by its level alone."""
    _team_short(keyring)

    check = await check_credentials([_node('store_1')], org_id='org-1', user_id='user-a', team_id='team-1', key=DEV_KEY)

    [binding] = check.bindings
    assert binding['status'] == 'insufficient' and 'connection' not in binding
    assert binding['missing'] == FULL_NEEDS
    assert 'row-2' not in json.dumps(check.errors) and 'team-store' not in json.dumps(check.errors)


def _two_team_session():
    """user-a, home team-1, and admin of team-2 by the team's stored permission."""
    session = _caller('user-a', teams=('team-1', 'team-2'))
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
    assert {('user', 'user-a'), ('team', 'team-1'), ('org', 'org-1')} <= seen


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
    keyring.everyone = None
    keyring.rows[TEAM_SHORT.row_id] = TEAM_SHORT
    keyring.choose('team', 'team-1', 'store_1', TEAM_SHORT.row_id)

    assert await task_credentials.levels_seen(_caller('user-a')) == frozenset()
    with pytest.raises(TaskError) as refused:
        await _start_told(_proxied(), _stored())

    [entry] = refused.value.wire_fields()['missing']
    assert 'credentialId' not in entry and entry['scopes'] == FULL_NEEDS
    assert warned and all(
        line == 'The connections a refusal may name were not read: ConnectionError' for line in warned
    )
    assert not any('row-2' in line or 'db-host' in line for line in warned)


# ==== Another person's ladder: one entry, whatever it found ===========================

#: user-a's own connection, for the collection their node names (``matched`` compares its url with it).
FOR_DOCS = AccountRef('row-1', 'user', 'qdrant', 'work', '', {'url': 'docs'}, ALLOWED)

#: What each outcome of user-a's ladder makes of FOR_DOCS once their team control runs.
LADDER_OUTCOMES = ['none chosen', 'none at all', 'chosen no longer usable', 'needs access', 'wrong connection']


def _docs(node_id: str = 'store_1') -> Dict[str, Any]:
    """A STORE node that writes its collection out, so ``matched`` compares it with its connection's url."""
    return _node(node_id, collection='docs')


def _come_to(keyring, outcome: str, node_id: str = 'store_1') -> None:
    """user-a's ladder for ``node_id``, which ran on FOR_DOCS, as it stands after ``outcome``."""
    if outcome == 'none chosen':
        keyring.everyone = None
    elif outcome == 'none at all':
        keyring.everyone = None
        keyring.usable = lambda **_: []
    elif outcome == 'chosen no longer usable':
        keyring.choose('user', 'user-a', node_id, 'row-gone', key='acme.docBrain')
    elif outcome == 'needs access':
        keyring.rows['row-1'] = AccountRef('row-1', 'user', 'qdrant', 'work', '', {'url': 'docs'}, ('read',))
    else:
        keyring.rows['row-1'] = AccountRef(
            'row-1', 'user', 'qdrant', 'work', '', {'url': 'https://q.example.com'}, ALLOWED
        )


async def _another_persons_refusal(keyring, outcome: str) -> TaskError:
    """user-b restarts user-a's team control once user-a's ladder came to ``outcome``: the refusal user-b gets."""
    keyring.rows, keyring.choices, keyring.everyone = {'row-1': FOR_DOCS}, {}, 'row-1'
    keyring.__dict__.pop('usable', None)
    ts = _proxied()
    control = await _team_run(ts, user='user-a', pipeline=_stored(_docs()))
    _come_to(keyring, outcome)
    with pytest.raises(TaskError) as refused:
        await _restart(ts, control, _stored(_docs()), user='user-b')
    return refused.value


@pytest.mark.asyncio
async def test_on_another_persons_ladder_every_outcome_is_one_byte_identical_entry(
    catalog, engines, matched, keyring, released
):
    """None chosen, none at all, a choice gone, too little access and the wrong connection: user-b cannot tell them apart."""
    refusals = {outcome: await _another_persons_refusal(keyring, outcome) for outcome in LADDER_OUTCOMES}

    told = {outcome: (error.code, str(error), json.dumps(_wire(error))) for outcome, error in refusals.items()}
    assert len(set(told.values())) == 1, told
    error = refusals['wrong connection']
    assert error.code == TaskError.AUTH_REQUIRED
    assert _wire(error) == {'missing': [UNAVAILABLE], 'pipelineKey': 'acme.docBrain'}
    assert str(error) == ANOTHER_PERSON
    # Nothing of user-a's connection: not its name, its field or its value
    assert not any(word in str(error) for word in ('work', 'url', 'q.example.com', 'row-1'))


@pytest.mark.asyncio
async def test_on_another_persons_ladder_a_wrong_connection_joins_the_refusal_and_the_rest_are_checked(
    catalog, engines, matched, keyring, released
):
    """A wrong connection no longer stops the run's checks there: every node is one entry, the same but for its id."""
    second = AccountRef('row-4', 'user', 'qdrant', 'second', '', {'url': 'docs'}, ALLOWED)
    keyring.rows = {'row-1': FOR_DOCS, 'row-4': second}
    keyring.everyone = None
    keyring.choose('user', 'user-a', 'store_1', 'row-1', key='acme.docBrain')
    keyring.choose('user', 'user-a', 'store_2', 'row-4', key='acme.docBrain')
    pipeline = _stored(_docs('store_1'), _docs('store_2'))
    ts = _proxied()
    control = ts._task_control[
        (
            await ts.start_task(
                {'command': 'execute', 'arguments': {'pipeline': copy.deepcopy(pipeline)}},
                MagicMock(),
                client_id='user-a',
                user_id='user-a',
                team_id='team-1',
                org_id='org-1',
                run_kind='deploy',
                owner_kind='team',
                rung='team',
                developer_id='acme',
                caller_id='user-a',
                deployment=_team_deployment(),
            )
        )['token']
    ]
    # store_1's connection is for another url now; store_2's no longer allows its collection
    _come_to(keyring, 'wrong connection')
    keyring.rows['row-4'] = AccountRef('row-4', 'user', 'qdrant', 'second', '', {'url': 'docs'}, ('read',))

    with pytest.raises(TaskError) as refused:
        await _restart(ts, control, pipeline, user='user-b')

    assert refused.value.code == TaskError.AUTH_REQUIRED
    assert _wire(refused.value)['missing'] == [UNAVAILABLE, {**UNAVAILABLE, 'node': 'store_2'}]


def _team_deployment():
    """The team publication the tests' team runs resolve through."""
    from ai.modules.task.task_control import DeploymentRef

    return DeploymentRef(org_id='org-1', team_id='team-1', project_id='docBrain')


@pytest.mark.asyncio
@pytest.mark.parametrize('outcome', ['none chosen', 'none at all', 'chosen no longer usable'])
async def test_a_run_no_one_is_told_of_gives_the_one_entry_for_every_outcome_with_no_usable_choice(
    catalog, engines, stores, keyring, outcome
):
    """A run-now of a team publication: the runner learns nothing of whether the team holds or chose a connection."""
    keyring.everyone = None
    if outcome == 'none at all':
        keyring.usable = lambda **_: []
    elif outcome == 'chosen no longer usable':
        keyring.choose('team', 'team-1', 'store_1', 'row-gone', key='acme.docBrain')

    with pytest.raises(TaskError) as refused:
        await _team_run(_proxied(), trigger='manual')

    assert refused.value.code == TaskError.AUTH_REQUIRED
    assert _wire(refused.value) == {'missing': [UNAVAILABLE], 'pipelineKey': 'acme.docBrain'}
    assert str(refused.value) == ANOTHER_PERSON


@pytest.mark.asyncio
async def test_a_person_run_no_one_is_told_of_gives_the_one_entry_for_their_own_connection(
    catalog, engines, stores, keyring
):
    """An @me run started with no one told: its person's own connection is no one else's to hear of."""
    keyring.rows['row-1'] = AccountRef('row-1', 'user', 'qdrant', 'work', '', {}, ('read', 'points_read'))
    ts = _proxied()
    from ai.modules.task.task_control import DeploymentRef

    with pytest.raises(TaskError) as refused:
        await ts.start_task(
            {'command': 'execute', 'arguments': {'pipeline': _stored()}},
            MagicMock(),
            client_id='user-a',
            user_id='user-a',
            team_id='team-1',
            org_id='org-1',
            run_kind='deploy',
            owner_kind='user',
            rung='me',
            developer_id='acme',
            deployment=DeploymentRef(org_id='org-1', team_id='=user/user-a', project_id='docBrain'),
        )

    assert _wire(refused.value) == {'missing': [UNAVAILABLE], 'pipelineKey': 'acme.docBrain'}
    assert str(refused.value) == ANOTHER_PERSON


@pytest.mark.asyncio
async def test_no_keyring_on_the_server_is_said_to_anyone(catalog, engines, stores, keyring):
    """A guard: a server with no keyring is no one's ladder, so even a run no one is told of says so."""
    set_keyring_backend(None)

    with pytest.raises(TaskError) as refused:
        await _team_run(_proxied(), trigger='manual')

    assert [entry['reason'] for entry in _wire(refused.value)['missing']] == [REASON_NO_KEYRING]


#: The team's connection, for another url than the collection the node names.
TEAM_ELSEWHERE = AccountRef('row-2', 'team', 'qdrant', 'team-store', '', {'url': 'https://t.example.com'}, ALLOWED)

#: The wrong-connection refusal that names the level that chose it alone (the middle tier).
TEAM_CHOSE_ELSEWHERE = (
    'Node "store_1": its collection is "docs", but the Qdrant connection your team chose for it is for another url: '
    'ask that team\'s admin to change it, or choose a Qdrant connection of your own for "docs"'
)


def _team_chose_elsewhere(keyring, key: str) -> None:
    """team-1 chose TEAM_ELSEWHERE for store_1 under ``key``, and no person chose anything."""
    keyring.everyone = None
    keyring.rows[TEAM_ELSEWHERE.row_id] = TEAM_ELSEWHERE
    keyring.choose('team', 'team-1', 'store_1', TEAM_ELSEWHERE.row_id, key=key)


def _names_nothing_of_the_row(text: str) -> bool:
    """Whether a refusal holds neither the team connection's name nor its value."""
    return 'team-store' not in text and 't.example.com' not in text


@pytest.mark.asyncio
async def test_a_run_no_one_is_told_of_names_the_level_that_chose_a_wrong_connection_alone(
    catalog, engines, matched, keyring
):
    _team_chose_elsewhere(keyring, 'acme.docBrain')

    with pytest.raises(TaskError) as refused:
        await _team_run(_proxied(), trigger='manual', pipeline=_stored(_docs()))

    assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, 'store_1')
    assert str(refused.value) == TEAM_CHOSE_ELSEWHERE and _names_nothing_of_the_row(str(refused.value))


@pytest.mark.asyncio
async def test_a_start_through_a_dev_team_its_caller_cannot_view_names_the_level_alone(
    catalog, engines, matched, keyring
):
    _team_chose_elsewhere(keyring, DEV_KEY)

    with pytest.raises(TaskError) as refused:
        await _start_told(_proxied(), _stored(_docs()), _no_home_team())

    assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, 'store_1')
    assert str(refused.value) == TEAM_CHOSE_ELSEWHERE and _names_nothing_of_the_row(str(refused.value))


@pytest.mark.asyncio
async def test_a_validation_through_a_dev_team_its_person_cannot_view_names_the_level_alone(matched, keyring):
    """The binding keeps its code, connection_mismatch, so a client reads it as before; its words name the level alone."""
    _team_chose_elsewhere(keyring, DEV_KEY)

    check = await _bindings([_docs()], told=_no_home_team())

    assert check.errors == [{'id': 'store_1', 'message': TEAM_CHOSE_ELSEWHERE}]
    assert check.bindings == [
        _entry(status='unbound', level='team', reason='connection_mismatch', message=TEAM_CHOSE_ELSEWHERE)
    ]


@pytest.mark.asyncio
async def test_a_publication_whose_scheduled_run_is_refused_for_credentials_still_serves_a_caller(
    catalog, engines, stores, keyring, released, deployments
):
    """
    R590: the scheduler pauses a schedule its unattended run cannot start for credentials, and leaves the
    deployment serving, because a caller's run reads the caller's own connections.

    The team chose no connection, so the run a schedule starts (no caller) is refused; the same publication,
    called by name by a person whose own connection the node can use, starts.
    """
    from ai.modules.task.task_control import DeploymentRef, unattended_attribution
    from ai.modules.task.task_server_facade import start_server_task_as_team

    deployments.deploy('=team/team-1', pipeline=_stored())
    pipeline = _stored()
    pipeline['source'] = 'webhook_1'

    # The scheduled run: no person, the team's ladder holds nothing
    with pytest.raises(TaskError) as refused:
        await start_server_task_as_team(
            _proxied(),
            pipeline,
            attribution=unattended_attribution('=team/team-1', org_id='org-1', billing_stamp='team-1'),
            deployment=DeploymentRef(org_id='org-1', team_id='=team/team-1', project_id='acme.docBrain'),
            trigger='schedule',
        )
    assert refused.value.code == TaskError.AUTH_REQUIRED
    assert 'row-1' not in str(refused.value)

    # A caller of the same publication, with a connection of their own: it runs
    control = await sharing._resolve(_proxied(), sharing.ADDRESS, _caller('user-a'), 'task.data')
    assert control is not None and control.live
