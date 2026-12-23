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

"""A credentials block's ``when``: one auth mode of a node on a connection, its other modes on none (D10).

``"when": {"<root setting>": ["value", ...]}`` makes the declaration apply
only to a node whose resolved config holds, for every listed setting, one of
its values. A node it does not apply to is a node whose service declares no
credential: no connection looked up, no refusal at validate or start, and a
connection name in its config is an unknown key. One function decides
(``node_credential``, through ``applies``), and a block without ``when`` reads
and decides exactly as one with no ``when`` at all.
"""

from __future__ import annotations

import copy
import re
from typing import Any, Dict

import pytest
import rocketlib

from ai.common import node_config
from ai.modules.task import task_credentials
from ai.modules.task.task_credentials import (
    CredentialDecl,
    applies,
    check_credentials,
    credential_decl,
    node_credential,
    service_credential,
)
from ai.modules.task.types import TaskError

from . import test_connection_names as names_tests
from . import test_node_credentials as fetching
from . import test_task_engine_sharing as sharing
from .test_connection_names import _row
from .test_task_engine_sharing import _caller, _pipeline, _server, _start

# The runtime-model fixtures and the keyring, under their own names
catalog = sharing.catalog
engines = sharing.engines
ring = names_tests.ring

# =============================================================================
# A NODE WITH A CREDENTIAL
# =============================================================================

#: A vector store whose service declares a qdrant credential.
STORE = 'rocketride.store_when'

#: Its credentials block: two settings a connection narrows, a text one and a choice.
BLOCK = {'type': 'qdrant', 'scopes': [{'field': 'collection'}, {'field': 'access'}]}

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

#: What a connection of the tests allows: its collection, and every access.
ALLOWED = {'collection': ['docs'], 'access': '*'}


@pytest.fixture
def stores(catalog, monkeypatch):
    """The small catalog with STORE beside its nodes: defaults, a credentials block and a schema."""
    monkeypatch.setitem(sharing.DEFAULTS, STORE, {'collection': 'docs', 'access': 'readonly', 'k': 3})
    monkeypatch.setitem(sharing.PATHS, STORE, 'nodes.store_when')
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


def _node(node_id: str = 'store_1', **config: Any) -> Dict[str, Any]:
    """A STORE component reading the webhook's questions."""
    return {'id': node_id, 'provider': STORE, 'config': config, 'input': [{'lane': 'questions', 'from': 'webhook_1'}]}


def _stored(*nodes: Dict[str, Any]) -> Dict[str, Any]:
    """The webhook -> prompt pipeline with ``nodes`` beside the prompt."""
    pipeline = _pipeline()
    pipeline['components'].extend(nodes)
    return pipeline


# =============================================================================
# A NODE WITH TWO AUTH MODES
# =============================================================================

#: The mode setting: its key on the node, or a connection.
AUTH = {
    'name': 'auth',
    'path': 'auth',
    'type': 'string',
    'enum': [['key', 'API key'], ['connection', 'Connection']],
    'default': 'key',
}

#: A setting in a group, so not at the root of the node's settings.
ADVANCED = {'name': 'advanced', 'properties': [{'name': 'region', 'path': 'advanced.region', 'type': 'string'}]}

#: A root setting with no default: absent from a .pipe that does not set it.
HOOK = {'name': 'hook', 'path': 'hook', 'type': 'string'}

#: Root settings a when may list only null for: a secret one (a saved pipe holds it encrypted), and
#: ones that never hold text (L2).
SECRET_HOOK = {'name': 'secretHook', 'path': 'secretHook', 'type': 'string', 'secret': True}
NO_TEXT = [
    {'name': 'flag', 'path': 'flag', 'type': 'boolean'},
    {'name': 'limit', 'path': 'limit', 'type': 'integer'},
    {'name': 'ratio', 'path': 'ratio', 'type': 'number'},
    {'name': 'tags', 'path': 'tags', 'type': 'array', 'item': {'name': 'tag', 'type': 'string'}},
]

#: STORE's schema with the mode setting, the group, the hook and the null-only settings beside its own.
MODED_SCHEMA = {**SCHEMA, 'properties': [*SCHEMA['properties'], AUTH, ADVANCED, HOOK, SECRET_HOOK, *NO_TEXT]}

#: The declaration applies in the connection mode only.
WHEN = {'auth': ['connection']}


@pytest.fixture
def moded(stores, monkeypatch):
    """STORE with a mode setting (default ``key``), whose declaration applies in the connection mode only."""
    monkeypatch.setitem(sharing.DEFAULTS, STORE, {**sharing.DEFAULTS[STORE], 'auth': 'key'})
    monkeypatch.setitem(BLOCK, 'when', copy.deepcopy(WHEN))
    monkeypatch.setattr(
        node_config, 'node_schema', lambda provider: copy.deepcopy(MODED_SCHEMA) if provider == STORE else None
    )


def _moded_block(**changes: Any) -> Dict[str, Any]:
    """STORE's service with its block changed."""
    return {**SERVICE, 'credentials': {**BLOCK, **changes}}


# =============================================================================
# THE DECLARATION: WHEN IS READ, AND A BAD ONE REFUSED
# =============================================================================


def test_a_when_is_read_into_its_settings_and_values_in_order():
    decl = credential_decl(_moded_block(when={'auth': ['connection'], 'access': ['write', 'readonly']}), MODED_SCHEMA)
    assert decl.when == (('auth', ('connection',)), ('access', ('write', 'readonly')))


def test_a_null_is_one_more_value_of_any_setting_and_an_enum_lists_only_the_texts():
    when = {'hook': [None], 'auth': ['connection', None]}
    decl = credential_decl(_moded_block(when=when), MODED_SCHEMA)
    assert decl.when == (('hook', (None,)), ('auth', ('connection', None)))


def test_a_block_without_when_reads_as_it_did_before_when_existed():
    """Condition 1: the declaration equals the one built with no ``when``, and every decision is the old one."""
    decl = credential_decl(SERVICE, SCHEMA)

    assert decl.when == ()
    assert decl == CredentialDecl(decl.type, decl.scopes, decl.login, decl.matches, decl.needs)
    assert credential_decl({'credentials': {'type': 'openai'}}, SCHEMA) == CredentialDecl('openai')


@pytest.mark.parametrize(
    'when, said',
    [
        ('auth', "is an object of the node's root setting to the values it holds for"),
        # An explicit null is no when, refused as the engine's checkWhen refuses it (L-2)
        (None, "is an object of the node's root setting"),
        (['auth'], "is an object of the node's root setting"),
        ({}, "is an object of the node's root setting"),
        ({'': ['key']}, 'names a setting with no name'),
        ({'auth': 'connection'}, 'gives "auth" no list of values, each non-empty text or null, and each once'),
        ({'auth': []}, 'gives "auth" no list of values'),
        ({'auth': ['']}, 'gives "auth" no list of values'),
        ({'auth': [7]}, 'gives "auth" no list of values'),
        ({'auth': [False]}, 'gives "auth" no list of values'),
        ({'auth': ['connection', 'connection']}, 'gives "auth" no list of values'),
        ({'auth': [None, None]}, 'gives "auth" no list of values'),
        ({'nope': ['x']}, 'names "nope", which is no setting of the node'),
        ({'region': ['eu']}, 'names "region", which is not at the root of the node\'s settings: when reads root'),
        ({'auth': ['vault']}, 'gives "auth" \'vault\', which is not one of its values'),
        # A call's value would switch the mode after the connection was decided
        ({'k': ['3']}, 'names "k", which is a parameter: a when setting must be configuration, which no call can set'),
        # L2: a setting that never holds text never equals one
        ({'flag': ['true']}, 'gives "flag" a text, but "flag" is a boolean setting, which never holds one'),
        ({'limit': ['3']}, 'is an integer setting'),
        ({'ratio': ['0.5', None]}, 'is a number setting'),
        ({'tags': ['a']}, 'is an array setting'),
    ],
)
def test_a_when_that_breaks_a_rule_is_refused(when, said):
    with pytest.raises(ValueError, match=re.escape(said)):
        credential_decl(_moded_block(when=when), MODED_SCHEMA)


def test_a_when_on_a_setting_with_no_enum_takes_any_text_and_no_schema_checks_the_shape_only():
    assert credential_decl(_moded_block(when={'collection': ['docs']}), MODED_SCHEMA).when == (
        ('collection', ('docs',)),
    )
    # No schema: the keys and values are not checked against one, the shape still is
    assert credential_decl(_moded_block(when={'nope': ['x']}), None).when == (('nope', ('x',)),)
    with pytest.raises(ValueError, match='gives "nope" no list of values'):
        credential_decl(_moded_block(when={'nope': []}), None)


# =============================================================================
# THE ONE DECISION: applies AND node_credential
# =============================================================================


@pytest.fixture
def resolved(monkeypatch):
    """The real resolver over STORE's moded schema: no catalog fixture, the node's schema alone."""
    monkeypatch.setattr(
        node_config, 'node_schema', lambda provider: copy.deepcopy(MODED_SCHEMA) if provider == STORE else None
    )
    return credential_decl(_moded_block(when=WHEN), MODED_SCHEMA)


@pytest.mark.parametrize(
    'stored, expected',
    [
        # Resolved: the default mode, then the one the .pipe stores
        ({}, False),
        (None, False),
        ({'auth': 'key'}, False),
        ({'auth': 'connection'}, True),
        # Not resolved (an unknown key): the stored root value, else the schema default
        ({'bogus': 1}, False),
        ({'bogus': 1, 'auth': 'connection'}, True),
        ({'bogus': 1, 'auth': 'key'}, False),
    ],
)
def test_the_declaration_applies_by_the_nodes_resolved_mode(resolved, stored, expected):
    assert applies(resolved, STORE, stored) is expected


def test_a_config_that_cannot_be_read_at_all_applies_so_the_connection_is_asked_for(resolved, monkeypatch):
    # No schema to resolve against or to give a default, and no stored value: fail closed
    monkeypatch.setattr(node_config, 'node_schema', lambda provider: None)
    assert applies(resolved, STORE, {}) is True
    assert applies(resolved, STORE, {'auth': 'key'}) is False
    # An explicit null is known empty, not unknown: the connection mode is not it, a null is
    assert applies(resolved, STORE, {'auth': None}) is False
    assert applies(CredentialDecl('qdrant', when=(('auth', (None,)),)), STORE, {'auth': None}) is True


def test_a_key_known_to_rule_the_node_out_wins_over_one_whose_value_is_unknown(resolved):
    decl = CredentialDecl('qdrant', when=(('ghost', ('x',)), ('access', ('write',))))
    # Not resolved (an unknown key): the schema says nothing of ghost and the config holds none, so
    # it cannot be determined and counts as held; access is its default, readonly (known, not listed): out
    assert applies(decl, STORE, {'bogus': 1}) is False
    assert applies(decl, STORE, {'bogus': 1, 'access': 'write'}) is True


@pytest.mark.parametrize('listed', [(None,), ('x',)])
def test_a_set_value_is_compared_as_written_so_neither_null_nor_another_text_holds(resolved, listed):
    # A Slack pipe with its webhook URL written is in webhook mode, never asked for a connection;
    # resolved or not, the value is compared as written
    decl = CredentialDecl('qdrant', when=(('hook', listed),))
    assert applies(decl, STORE, {'hook': 'https://example.com/h'}) is False
    assert applies(decl, STORE, {'bogus': 1, 'hook': 'https://example.com/h'}) is False


def test_only_a_key_that_cannot_be_determined_at_all_applies_the_declaration(resolved):
    decl = CredentialDecl('qdrant', when=(('hook', ('x',)),))
    # Resolved, the hook absent: empty, which "x" does not hold
    assert applies(decl, STORE, {}) is False
    # L5: not resolved, the hook declared with no default and not stored: empty too, as the
    # resolver reads it, so the two readings of one key agree
    assert applies(decl, STORE, {'bogus': 1}) is False
    assert applies(CredentialDecl('qdrant', when=(('hook', (None,)),)), STORE, {'bogus': 1}) is True
    # Not resolved, and no schema declares the key: undeterminable, so it applies (fail closed)
    assert applies(CredentialDecl('qdrant', when=(('ghost', ('x',)),)), STORE, {'bogus': 1}) is True


@pytest.mark.parametrize(
    'stored, expected',
    [
        # Absent, explicitly empty, or whitespace only (the resolver keeps a
        # string as stored, and a node reads whitespace as no value): null holds
        ({}, True),
        ({'hook': ''}, True),
        ({'hook': '   '}, True),
        ({'hook': '\t\n'}, True),
        # A value: null does not hold
        ({'hook': 'https://example.com/h'}, False),
    ],
)
def test_a_null_holds_for_a_setting_absent_or_empty_once_resolved(resolved, stored, expected):
    decl = CredentialDecl('qdrant', when=(('hook', (None,)),))
    assert applies(decl, STORE, stored) is expected


@pytest.mark.parametrize(
    'stored, expected',
    [
        ({}, True),
        ({'hook': ''}, True),
        ({'hook': 'x'}, True),
        ({'hook': 'y'}, False),
    ],
)
def test_a_null_beside_a_text_holds_for_either(resolved, stored, expected):
    decl = CredentialDecl('qdrant', when=(('hook', ('x', None)),))
    assert applies(decl, STORE, stored) is expected


def test_a_null_beside_a_mode_needs_both_and_an_unresolved_config_reads_the_stored_values(resolved):
    # The connection mode, with no hook of its own: {"auth": ["connection"], "hook": [null]}
    decl = CredentialDecl('qdrant', when=(('auth', ('connection',)), ('hook', (None,))))
    assert applies(decl, STORE, {'auth': 'connection'}) is True
    assert applies(decl, STORE, {'auth': 'connection', 'hook': 'https://example.com/h'}) is False
    assert applies(decl, STORE, {'hook': ''}) is False
    # Not resolved (an unknown key): an explicitly empty stored value is still empty, and a
    # key the schema declares with no default and the config does not set is empty too (L5)
    assert applies(decl, STORE, {'bogus': 1, 'auth': 'connection', 'hook': ' '}) is True
    assert applies(decl, STORE, {'bogus': 1, 'auth': 'connection', 'hook': 'h'}) is False
    assert applies(decl, STORE, {'bogus': 1, 'auth': 'connection'}) is True


@pytest.mark.parametrize(
    'stored',
    [
        # Resolved: absent, and an explicit None
        {},
        {'hook': None, 'tags': None},
        # An empty list, and (not resolved: a stored object, which no hook leaf takes) an empty object
        {'tags': []},
        {'bogus': 1, 'hook': {}, 'tags': []},
    ],
)
def test_a_null_holds_for_an_absent_none_empty_list_or_empty_object(resolved, stored):
    decl = CredentialDecl('qdrant', when=(('hook', (None,)), ('tags', (None,))))
    assert applies(decl, STORE, stored) is True
    assert applies(decl, STORE, {**stored, 'tags': ['a']}) is False


def test_a_when_lists_only_null_for_a_setting_that_never_holds_text():
    when = {'flag': [None], 'limit': [None], 'tags': [None]}
    decl = credential_decl(_moded_block(when=when), MODED_SCHEMA)
    assert dict(decl.when) == {key: (None,) for key in when}


@pytest.mark.parametrize(
    'stored, expected',
    [
        # A secret that lived only in a sealed block is EMPTY: the block is never read
        ({'secureParameters': {'secure': ['secretHook'], 'token': 'CT'}}, True),
        # A plain value in the tree is read as any value
        ({'secretHook': 'https://hooks.example.com/x'}, False),
        ({'secretHook': ''}, True),
        ({}, True),
        # A plain value beside a block that lists its path: the tree's value, the list says nothing
        (
            {
                'secretHook': 'https://hooks.example.com/x',
                'secureParameters': {'secure': ['secretHook'], 'token': 'CT'},
            },
            False,
        ),
        ({'secretHook': '', 'secureParameters': {'secure': ['secretHook'], 'token': 'CT'}}, True),
        ({'secretHook': None, 'secureParameters': {'secure': ['secretHook'], 'token': 'CT'}}, True),
        # Not resolved: read as stored, and the block is not stored settings either
        ({'bogus': 1, 'secureParameters': {'secure': ['secretHook'], 'token': 'CT'}}, True),
    ],
)
def test_a_secret_setting_only_a_sealed_block_names_is_empty(resolved, stored, expected):
    decl = CredentialDecl('qdrant', when=(('secretHook', (None,)),))
    assert applies(decl, STORE, stored) is expected


def test_a_listed_setting_the_schema_does_not_declare_secret_is_read_as_its_value(resolved):
    """A block's list never switches a mode: the setting's own value (here its default) is read."""
    decl = CredentialDecl('qdrant', when=(('auth', ('key',)),))
    edited = {'secureParameters': {'secure': ['auth'], 'token': 'CT'}}
    # auth is no secret: the listing is ignored, its default (key) is read, and the declaration applies
    assert applies(decl, STORE, edited) is True
    assert applies(decl, STORE, {'auth': 'connection', **edited}) is False


def test_a_declaration_without_when_applies_to_every_node_and_resolves_nothing(stores, monkeypatch):
    """Condition 1: node_credential is service_credential for a block without ``when``, read from no config."""

    def never(*arguments):
        raise AssertionError('a declaration without when resolves no config')

    monkeypatch.setattr(node_config, 'resolve_node_config', never)
    decl = service_credential(STORE)
    assert decl is not None and decl.when == ()
    for stored in ({}, None, 'not a config', {'collection': 'stinky'}, {'bogus': 1}):
        assert applies(decl, STORE, stored) is True
        assert node_credential(STORE, stored) == decl


def test_node_credential_is_the_services_declaration_only_where_it_applies(moded):
    assert node_credential(STORE, {}) is None
    assert node_credential(STORE, {'auth': 'connection'}) == service_credential(STORE)
    # A service with no block, or none known: none either way
    assert node_credential('rocketride.webhook', {'auth': 'connection'}) is None


def test_a_bad_when_is_refused_where_a_bad_block_always_was(moded, monkeypatch):
    monkeypatch.setitem(BLOCK, 'when', {'auth': ['vault']})
    with pytest.raises(ValueError, match='is not one of its values'):
        node_credential(STORE, {'auth': 'connection'})


def test_a_bad_when_is_reported_when_the_services_are_loaded():
    """L3: the loaders (the catalog, the node store) run the schema rules once per load, in the run's words."""
    services = {
        'good': _moded_block(when=WHEN),
        'bad': _moded_block(when={'auth': ['vault']}),
        'plain': {'properties': []},
    }
    problems = task_credentials.declaration_problems(services, lambda provider: MODED_SCHEMA)
    assert problems == [
        'The services.json of bad declares its credential wrongly: "credentials.when" gives "auth" '
        "'vault', which is not one of its values"
    ]


@pytest.mark.asyncio
async def test_a_node_versions_expansion_logs_a_bad_when_once(monkeypatch):
    from collections import OrderedDict

    from ai.modules.task import node_store

    warned = []
    monkeypatch.setattr(node_store, 'warning', warned.append)
    monkeypatch.setattr(node_store, '_expanded', OrderedDict())
    # The engine takes the block (it checks the shape); its when names a value the node's setting does not have
    monkeypatch.setattr(node_store, 'engine_entry', lambda definition: copy.deepcopy(MODED_SCHEMA))
    definition = {**_moded_block(when={'auth': ['vault']}), 'protocol': 'store_bad://'}
    node = {'nodeId': 'store_bad', 'sha256': 'bad', 'services': {'services.json': definition}, 'icons': {}}

    await node_store.expanded(node)
    await node_store.expanded(node)

    assert warned == [
        'NODE_CREDENTIALS_INVALID: The services.json of store_bad declares its credential wrongly: '
        '"credentials.when" gives "auth" \'vault\', which is not one of its values'
    ]


# =============================================================================
# EVERY PER-NODE READER: validation, start, credential fetch
# =============================================================================


@pytest.mark.asyncio
async def test_a_validation_looks_up_no_connection_of_a_node_whose_declaration_does_not_apply(moded, ring):
    check = await check_credentials(
        [_node('store_1'), _node('store_2', auth='connection', connection='Docs')],
        org_id='org-1',
        user_id='user-a',
        team_id='team-1',
        told=_caller('user-a'),
    )

    assert [entry['node'] for entry in check.bindings] == ['store_2']
    assert check.errors == [{'id': 'store_2', 'message': 'no Qdrant connection called "Docs" is available to you'}]
    assert len(ring.levels_asked()) == 1


@pytest.mark.asyncio
async def test_a_validation_refuses_a_connection_on_a_node_whose_declaration_does_not_apply(moded, ring):
    """The key mode takes no connection: a name there is an unknown key, and nothing is looked up for it."""
    check = await check_credentials(
        [_node('store_1', auth='key', connection='Docs')],
        org_id='org-1',
        user_id='user-a',
        team_id='team-1',
        told=_caller('user-a'),
    )

    assert check.bindings == []
    assert check.errors == [
        {
            'id': 'store_1',
            'message': 'Node "store_1": unknown config key "connection": the node takes no connection here',
        }
    ]
    assert ring.called() == []


@pytest.mark.asyncio
async def test_a_start_looks_up_no_connection_of_a_node_whose_declaration_does_not_apply(catalog, engines, moded, ring):
    # The key mode: no connection held, and none looked up
    control = await _start(_server(), _stored(_node('store_1')))
    assert control.credentials == {}
    assert ring.called() == []

    # The connection mode: refused naming the node, as any credentialed node is
    with pytest.raises(TaskError) as refused:
        await _start(_server(), _stored(_node('store_1'), _node('store_2', auth='connection', connection='Docs')))

    assert refused.value.code == TaskError.AUTH_REQUIRED
    assert [entry['node'] for entry in refused.value.wire_fields()['missing']] == ['store_2']


@pytest.mark.asyncio
async def test_a_start_refuses_a_connection_on_a_node_whose_declaration_does_not_apply(catalog, engines, moded, ring):
    with pytest.raises(TaskError) as refused:
        await _start(_server(), _stored(_node('store_1', auth='key', connection='Docs')))

    assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, 'store_1')
    assert str(refused.value) == 'Node "store_1": unknown config key "connection": the node takes no connection here'
    assert ring.called() == []


@pytest.mark.asyncio
async def test_every_per_node_reader_goes_through_node_credential(catalog, engines, moded, ring, monkeypatch):
    """Condition 4: a validation, the start and a credential fetch all ask the one function."""
    import inspect

    asked = []
    real = task_credentials.node_credential

    def counting(provider, stored):
        caller = inspect.stack()[1]
        asked.append((caller.function, caller.lineno))
        return real(provider, stored)

    monkeypatch.setattr(task_credentials, 'node_credential', counting)
    await check_credentials(
        [_node('store_1', auth='connection'), _node('store_2')],
        org_id='org-1',
        user_id='user-a',
        team_id='team-1',
        told=_caller('user-a'),
    )
    await _start(_server(), _stored(_node('store_2')))
    ring.add(_row('row-1', 'user', scopes=ALLOWED), 'user-a')
    control = fetching._control('row-1', provider=STORE)
    control.config = [{'auth': 'connection', 'connection': 'Docs'}]
    assert (await fetching._fetch(fetching._bound(control), 'cid-1'))['type'] == 'qdrant'

    callers = {function for function, _line in asked}
    assert callers == {'check_credentials', 'resolve_credentials', '_declaration'}
    # check_credentials asks it from one place, once for each node
    validation = [line for function, line in asked if function == 'check_credentials']
    assert len(validation) == 2 and len(set(validation)) == 1


@pytest.mark.asyncio
async def test_a_validation_and_a_start_read_a_repeated_providers_declaration_once(
    catalog, engines, moded, ring, monkeypatch
):
    """R07-C07-03-b2: check_credentials and resolve_credentials each read one provider's block once per pass."""
    calls = []
    real = task_credentials.credential_decl

    def counting(service, schema):
        calls.append(service.get('protocol'))
        return real(service, schema)

    monkeypatch.setattr(task_credentials, 'credential_decl', counting)
    nodes = [_node('store_1'), _node('store_2'), _node('store_3')]

    # Removing the scope from either caller reads the block once per node (3)
    await check_credentials(nodes, org_id='org-1', user_id='user-a', team_id='team-1', told=_caller('user-a'))
    assert len(calls) == 1

    calls.clear()
    await _start(_server(), _stored(*nodes))
    assert len(calls) == 1


# =============================================================================
# SAVED PIPES WITH A SEALED secureParameters BLOCK: THE BLOCK COUNTS FOR NOTHING
# =============================================================================

#: tool_slack's shape: a secret webhook URL; with one the node posts to it, with none it needs a connection.
SLACK = 'rocketride.slack_fx'
SLACK_SCHEMA = {
    'capabilities': 0,
    'params': [],
    'properties': [
        {'name': 'webhookUrl', 'path': 'webhookUrl', 'type': 'string', 'secret': True},
        {'name': 'channel', 'path': 'channel', 'type': 'string'},
    ],
}

#: tool_github's shape: a PAT under pat, a secret credential map; a PAT with no map needs a connection.
GITHUB = 'rocketride.github_fx'
GITHUB_SCHEMA = {
    'capabilities': 0,
    'params': [],
    'properties': [
        {
            'name': 'authType',
            'path': 'authType',
            'type': 'string',
            'default': 'pat',
            'enum': {
                'pat': {'properties': [{'name': 'token', 'path': 'pat.token', 'type': 'string', 'secret': True}]},
                'app': {'properties': [{'name': 'appId', 'path': 'app.appId', 'type': 'string'}]},
            },
        },
        {
            'name': 'credentialMap',
            'path': 'credentialMap',
            'type': 'array',
            'secret': True,
            'item': {'name': 'row', 'type': 'string'},
            'default': [],
        },
    ],
}

#: Each node's block, as the shipped services files declare it (the type is a fixture's).
SAVED_BLOCKS = {
    SLACK: {'type': 'openai', 'when': {'webhookUrl': [None]}},
    GITHUB: {'type': 'openai', 'when': {'authType': ['pat'], 'credentialMap': [None]}},
}


#: A stand-in ciphertext: base64 of the word "encrypted", no key.
_CIPHERTEXT = 'ZW5jcnlwdGVk'  # gitleaks:allow


def _encrypted(*paths: str) -> Dict[str, Any]:
    """A saved config's encrypted block: the paths in plain text, the values in a ciphertext the server never opens."""
    return {'secureParameters': {'secure': list(paths), 'token': _CIPHERTEXT}}


#: Each fixture's ``"secret": true`` settings, by path, as the engine registers them.
SECRET_PATHS = {SLACK: ('webhookUrl',), GITHUB: ('pat.token', 'credentialMap')}


def _is_empty(value: Any) -> bool:
    """What the engine's encrypt leaves in the tree: null, blank text, an empty array or object."""
    return value is None or (isinstance(value, str) and not value.strip()) or value in ([], {})


def _saved(provider: str, config: Dict[str, Any]) -> Dict[str, Any]:
    """
    ``config`` as an earlier engine sealed it when the pipe was saved.

    Each secret setting that holds a value moves into ``secureParameters``
    (its path listed, the value in a ciphertext the server never opens); an
    EMPTY one stays in the tree as typed, unlisted, so the server reads it
    empty as the node does. Listed, an empty secret read as set on the
    server while the node read it empty (the saved-empty review finding).
    """
    out = copy.deepcopy(config)
    listed = []
    for path in SECRET_PATHS[provider]:
        *parents, leaf = path.split('.')
        node = out
        for part in parents:
            node = node.get(part) if isinstance(node, dict) else None
        if not isinstance(node, dict) or leaf not in node or _is_empty(node[leaf]):
            continue
        del node[leaf]
        listed.append(path)
    return {**out, **_encrypted(*listed)} if listed else out


#: (node id, provider, config, whether it needs a connection): each pipe plaintext, then as an earlier
#: engine saved it. Nothing reads the sealed block: a secret that lived only in it is empty, so a
#: mode it chose (Slack's webhook, GitHub's credential map) is no longer chosen, and the node needs its
#: connection. A secret saved EMPTY stays in the tree, so its pipe needs what it needed typed.
SAVED_CASES = [
    ('slack_hook', SLACK, {'webhookUrl': 'https://hooks.slack.com/services/T/B/X', 'channel': 'c'}, False),
    ('slack_hook_saved', SLACK, _saved(SLACK, {'webhookUrl': 'https://hooks.slack.com/services/T/B/X'}), True),
    ('slack_bot', SLACK, {'channel': 'c'}, True),
    ('slack_bot_saved_empty_url', SLACK, _saved(SLACK, {'webhookUrl': '', 'channel': 'c'}), True),
    ('gh_map', GITHUB, {'pat': {'token': 't'}, 'credentialMap': ['acme/*']}, False),
    ('gh_map_saved', GITHUB, _saved(GITHUB, {'pat': {'token': 't'}, 'credentialMap': ['acme/*']}), True),
    ('gh_pat_saved', GITHUB, _saved(GITHUB, {'pat': {'token': 't'}}), True),
    ('gh_pat_saved_empty_map', GITHUB, _saved(GITHUB, {'pat': {'token': 't'}, 'credentialMap': []}), True),
    ('gh_app', GITHUB, {'authType': 'app', 'app': {'appId': '7'}}, False),
]


def test_the_saved_cases_are_saved_as_the_engine_stores_them():
    """The model of the encrypt: a set secret is listed and leaves the tree, an empty one stays unlisted."""
    cases = {node_id: config for node_id, _provider, config, _needs in SAVED_CASES}
    assert cases['slack_hook_saved'] == _encrypted('webhookUrl')
    assert cases['slack_bot_saved_empty_url'] == {'webhookUrl': '', 'channel': 'c'}
    assert cases['gh_map_saved'] == {'pat': {}, **_encrypted('pat.token', 'credentialMap')}
    assert cases['gh_pat_saved_empty_map'] == {'pat': {}, 'credentialMap': [], **_encrypted('pat.token')}


@pytest.fixture
def saved(catalog, monkeypatch):
    """The Slack- and GitHub-shaped fixture services in the small catalog, each with its when."""
    defaults = {SLACK: {'channel': ''}, GITHUB: {'authType': 'pat', 'credentialMap': []}}
    schemas = {SLACK: SLACK_SCHEMA, GITHUB: GITHUB_SCHEMA}
    for provider in (SLACK, GITHUB):
        monkeypatch.setitem(sharing.DEFAULTS, provider, defaults[provider])
        monkeypatch.setitem(sharing.PATHS, provider, f'nodes.{provider.rpartition(".")[2]}')
        monkeypatch.setitem(sharing.CLASSES, provider, ['tool'])
    base = rocketlib.getServiceDefinition

    def definition(provider):
        declared = base(provider)
        if provider in SAVED_BLOCKS:
            declared['credentials'] = copy.deepcopy(SAVED_BLOCKS[provider])
        return declared

    monkeypatch.setattr(rocketlib, 'getServiceDefinition', definition)
    monkeypatch.setattr(node_config, 'node_schema', lambda provider: copy.deepcopy(schemas.get(provider)))


def _component(node_id: str, provider: str, config: Dict[str, Any]) -> Dict[str, Any]:
    return {
        'id': node_id,
        'provider': provider,
        'config': copy.deepcopy(config),
        'input': [{'lane': 'questions', 'from': 'webhook_1'}],
    }


#: The nodes that need a connection, plaintext or saved.
NEEDING = [node_id for node_id, _provider, _config, needs in SAVED_CASES if needs]


@pytest.mark.asyncio
async def test_a_sealed_pipes_validation_asks_for_a_connection_where_a_sealed_secret_chose_none(saved, ring):
    check = await check_credentials(
        [_component(*case[:3]) for case in SAVED_CASES],
        org_id='org-1',
        user_id='user-a',
        team_id='team-1',
        told=_caller('user-a'),
    )
    assert [entry['node'] for entry in check.bindings] == NEEDING
    assert sorted(error['id'] for error in check.errors) == sorted(NEEDING), check.errors


@pytest.mark.asyncio
async def test_a_sealed_pipe_starts_only_where_its_plain_settings_need_no_connection(catalog, engines, saved, ring):
    # The modes that need no connection start with none found, saved or not
    quiet = [_component(*case[:3]) for case in SAVED_CASES if not case[3]]
    control = await _start(_server(), _stored(*quiet))
    assert control.credentials == {}

    # The ones that need one are refused, naming exactly them
    with pytest.raises(TaskError) as refused:
        await _start(_server(), _stored(*(_component(*case[:3]) for case in SAVED_CASES)))
    assert refused.value.code == TaskError.AUTH_REQUIRED
    # In the control's run order, which need not be the pipeline's
    assert sorted(entry['node'] for entry in refused.value.wire_fields()['missing']) == sorted(NEEDING)
