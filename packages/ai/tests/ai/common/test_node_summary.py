# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""A node version's summary and credential declaration, as its rail row holds them."""

import pytest
import rocketlib

from ai.common import node_summary
from ai.common.node_summary import declaration_of, secret_fields, summary_of

# ==== secret_fields: every secret setting, however nested ===============================


def test_secrets_found_inside_enum_branch_group_and_array():
    properties = [
        {
            'name': 'authType',
            'type': 'string',
            'enum': {
                'cloud': {
                    'title': 'Cloud',
                    'properties': [{'name': 'pat', 'path': 'cloud.pat', 'title': 'Access token', 'secret': True}],
                },
                'local': {'title': 'Local', 'properties': [{'name': 'endpoint'}]},
            },
        },
        {
            'name': 'advanced',
            'properties': [
                {'name': 'seed', 'path': 'advanced.seed', 'env': 'ROCKETRIDE_THING_SEED'},
                {'name': 'signingKey', 'path': 'advanced.signingKey', 'secret': True},
            ],
        },
        {'name': 'hosts', 'type': 'array', 'item': {'name': 'hostKey', 'secret': True}},
    ]

    # A nested leaf is named by the path the schema stamps on it, a leaf without one by its name; a leaf
    # without a title is titled by its name; the array's item is read in each row, so never required
    assert secret_fields(properties) == [
        {'path': 'cloud.pat', 'title': 'Access token', 'required': True},
        {'path': 'advanced.signingKey', 'title': 'signingKey', 'required': True},
        {'path': 'hostKey', 'title': 'hostKey', 'required': False},
    ]


def test_a_leaf_with_a_non_string_name_or_path_is_left_out_not_fatal():
    properties = [
        {'name': 'ok', 'path': 'ok', 'secret': True},
        {'name': 'bad_path', 'path': 7, 'secret': True},
        {'name': ['bad_name'], 'path': 'bad_name', 'secret': True},
        {'name': '', 'path': 'empty_name', 'secret': True},
        {'name': 'group', 'properties': [{'name': 'inner', 'path': 'group.inner', 'secret': True}]},
    ]

    assert [field['path'] for field in secret_fields(properties)] == ['ok', 'group.inner']


@pytest.mark.parametrize(
    'required_setting', [{}, {'required': True}, {'required': False}], ids=['omitted', 'true', 'false']
)
def test_an_array_rows_secret_is_described_but_never_required(required_setting):
    properties = [
        {'name': 'token', 'title': 'Token', 'secret': True},
        {
            'name': 'rows',
            'type': 'array',
            'item': {
                'type': 'object',
                'properties': [
                    {
                        'name': 'rowValue',
                        'path': 'rows.rowValue',
                        'title': 'Row value',
                        'secret': True,
                        **required_setting,
                    }
                ],
            },
        },
    ]

    assert secret_fields(properties) == [
        {'path': 'token', 'title': 'Token', 'required': True},
        {'path': 'rows.rowValue', 'title': 'Row value', 'required': False},
    ]


@pytest.mark.parametrize(
    'properties',
    [
        [{'name': 'theme', 'type': 'string'}],
        [{'name': 'url', 'type': 'string', 'env': 'ROCKETRIDE_THING_URL'}],
        [{'name': 'token', 'type': 'string', 'secret': False}],
        [{'name': 'token', 'type': 'string', 'secret': 'true'}],
        [],
        None,
    ],
    ids=['plain', 'env_only', 'secret_false', 'secret_string', 'none', 'not_a_list'],
)
def test_only_a_secret_flag_of_true_makes_a_secret(properties):
    assert secret_fields(properties) == []


def test_a_top_level_secret_not_marked_required_false_is_required():
    assert secret_fields([{'name': 'key', 'secret': True, 'required': False}]) == [
        {'path': 'key', 'title': 'key', 'required': False}
    ]


# ==== summary_of: what the list shows of a node =========================================

ENTRY = {
    'title': 'Qdrant',
    'protocol': 'store_qdrant://',
    'capabilities': 4,
    'classType': ['store'],
    'description': 'A vector store',
    'documentation': 'https://qdrant.tech/documentation/',
    'icon': '/srv/nodes/store_qdrant/qdrant.svg',
    'properties': [{'name': 'apikey', 'path': 'apikey', 'title': 'API key', 'secret': True}],
    'params': [],
}


def test_a_summary_holds_the_display_fields_and_the_icon_and_no_schema():
    summary = summary_of(ENTRY, '<svg id="q"/>')

    # Written out, not derived from SUMMARY_FIELDS: a field dropped from the list fails here. The secret
    # setting is listed because the entry has no credentials block
    assert summary == {
        'title': 'Qdrant',
        'protocol': 'store_qdrant://',
        'capabilities': 4,
        'classType': ['store'],
        'description': 'A vector store',
        'documentation': 'https://qdrant.tech/documentation/',
        'iconSvg': '<svg id="q"/>',
        'secrets': [{'path': 'apikey', 'title': 'API key', 'required': True}],
    }
    # The schema and the server's icon path never ride a summary
    for absent in ('properties', 'params', 'icon'):
        assert absent not in summary


def test_every_display_field_an_entry_has_rides_its_summary():
    # The fields the canvas, the SDKs and the MCP tools read from the list, each by name
    fields = {
        'title': 'T',
        'protocol': 't://',
        'prefix': 't',
        'plans': ['pro'],
        'capabilities': 0,
        'classType': ['text'],
        'actions': 1,
        'description': 'd',
        'lanes': {'text': ['text']},
        'input': [{'lane': 'text'}],
        'invoke': {'tool': {}},
        'tile': ['x'],
        'documentation': 'https://example.com',
        'sourceKind': 'request',
        'permission': 'read',
    }

    assert summary_of({**fields, 'params': [], 'sections': []}, None) == fields


def test_a_node_without_a_credentials_block_lists_its_secret_settings():
    summary = summary_of(ENTRY, None)

    assert summary['secrets'] == [{'path': 'apikey', 'title': 'API key', 'required': True}]
    assert 'credentials' not in summary and 'iconSvg' not in summary


def test_a_node_with_a_credentials_block_lists_its_type_label_and_scopes_and_no_secret():
    resolved = {
        'type': 'qdrant',
        'label': 'Qdrant',
        'description': 'A Qdrant cluster',
        'properties': [{'name': 'apikey', 'path': 'apikey', 'secret': True}],
        'scopes': [{'field': 'collection'}],
    }
    summary = summary_of({**ENTRY, 'credentials': resolved}, None)

    assert summary['credentials'] == {'type': 'qdrant', 'label': 'Qdrant', 'scopes': [{'field': 'collection'}]}
    assert 'secrets' not in summary


def test_a_node_with_no_secret_and_no_block_has_neither():
    summary = summary_of({**ENTRY, 'properties': [{'name': 'theme'}]}, None)

    assert 'secrets' not in summary and 'credentials' not in summary


def test_a_summary_is_a_copy_the_entry_does_not_share():
    summary = summary_of(ENTRY, None)
    summary['classType'].append('changed')

    assert ENTRY['classType'] == ['store']


# ==== declaration_of: the least the engine settles a type from ===========================


def test_a_definition_that_declares_a_form_gives_a_declaration_of_what_settles_the_type():
    definition = {
        'title': 'Echo',
        'protocol': 'acme.echo://',
        'path': 'nodes.acme__echo',
        'capabilities': ['experimental'],
        'lanes': {'text': ['text']},
        'propertyDefinitions': {'echo.apikey': {'type': 'string', 'secret': True}},
        'properties': ['echo.model'],
        'icon': 'echo.svg',
        'credentials': {'type': 'echokey', 'label': 'Echo key', 'properties': ['echo.apikey']},
    }

    assert declaration_of(definition) == {
        'protocol': 'acme.echo://',
        'title': 'Echo',
        'properties': [],
        'propertyDefinitions': {'echo.apikey': {'type': 'string', 'secret': True}},
        'capabilities': ['experimental'],
        'credentials': {'type': 'echokey', 'label': 'Echo key', 'properties': ['echo.apikey']},
    }


@pytest.mark.parametrize(
    'definition',
    [
        {'protocol': 'plain://', 'properties': []},
        {'protocol': 'ref://', 'properties': [], 'credentials': {'type': 'openai', 'scopes': ['chat']}},
        {'protocol': 'bad://', 'properties': [], 'credentials': 'openai'},
    ],
    ids=['no_block', 'references_a_type', 'not_an_object'],
)
def test_a_definition_whose_block_declares_no_form_gives_no_declaration(definition):
    assert declaration_of(definition) is None


def _declaring(name: str) -> dict:
    """A definition of a node that declares the form of a type no node of the engine declares."""
    return {
        'title': 'Summary Probe',
        'protocol': f'{name}://',
        'path': f'nodes.{name}',
        'prefix': name,
        'register': 'filter',
        'node': 'python',
        'classType': ['text'],
        'capabilities': [],
        'lanes': {'text': ['text']},
        'propertyDefinitions': {f'{name}.apikey': {'type': 'string', 'title': 'Key', 'secret': True}},
        'properties': [],
        'credentials': {'type': 'summaryprobe', 'properties': [f'{name}.apikey']},
    }


def test_the_engine_settles_the_same_type_from_the_declaration_as_from_the_whole_definition():
    definition = _declaring('summary_probe_node')

    whole = rocketlib.IJson.toDict(rocketlib.getCredentialTypes([definition]))
    declared = rocketlib.IJson.toDict(rocketlib.getCredentialTypes([declaration_of(definition)]))

    assert 'summaryprobe' in whole
    assert declared['summaryprobe'] == whole['summaryprobe']
    # The form has no label of its own: it takes the node's title, which the declaration carries
    assert declared['summaryprobe']['label'] == 'Summary Probe'


def test_a_summary_from_a_definition_is_the_engines_expansion_of_it():
    definition = {**_declaring('summary_probe_listed'), 'icon': 'probe.svg'}

    summary = node_summary.summary_from_definition(definition, '<svg id="p"/>')

    assert summary['title'] == 'Summary Probe' and summary['protocol'] == 'summary_probe_listed://'
    assert summary['credentials']['type'] == 'summaryprobe' and summary['credentials']['label'] == 'Summary Probe'
    assert summary['iconSvg'] == '<svg id="p"/>'
    assert isinstance(summary['capabilities'], int)


def _probe(name: str, **block) -> dict:
    """
    A definition that declares a form (``apikey`` secret, ``account`` shown) and has four root settings, its block
    given the members of ``block``: ``authMode`` (an enum), ``region`` (a parameter), ``host`` (text) and
    ``verify`` (a boolean).
    """
    definition = _declaring(name)
    definition['propertyDefinitions'] = {
        **definition['propertyDefinitions'],
        f'{name}.account': {'type': 'string', 'title': 'Account'},
        f'{name}.authMode': {
            'type': 'string',
            'title': 'Sign in with',
            'default': 'settings',
            'enum': [['settings', 'These settings'], ['connection', 'A connection']],
        },
        f'{name}.region': {'type': 'string', 'title': 'Region', 'param': True},
        f'{name}.host': {'type': 'string', 'title': 'Host'},
        f'{name}.verify': {'type': 'boolean', 'title': 'Verify', 'default': True},
    }
    definition['properties'] = [f'{name}.authMode', f'{name}.region', f'{name}.host', f'{name}.verify']
    definition['credentials'] = {**definition['credentials'], 'properties': [f'{name}.apikey', f'{name}.account']}
    definition['credentials'].update(block)
    return definition


def _checked(definition: dict) -> None:
    """The seed's check of a definition's credentials block, on the entry the engine lists for it."""
    node_summary.refuse_bad_credentials(definition, node_summary.entry_of(definition))


def _seed_verdict(definition: dict):
    """What the seed says of the block (``seed_nodes.node_summary_of``): None when it is taken, else its sentence."""
    import json

    from ai.account.seed_nodes import node_summary_of

    entry = {'moduleId': 'probe', 'services': 'services.json'}
    try:
        node_summary_of(entry, {'services.json': json.dumps(definition).encode('utf-8')})
    except ValueError as exc:
        return str(exc)
    return None


async def _validate_verdict(definition: dict, monkeypatch):
    """
    What a validation says of the block once the node is on the rail: None when it is taken, else its sentence.

    The node is served as the rail serves it (``node_store.expanded``, then ``node_store.using``), the server
    holds its declaration as a read of the rail leaves it, and the block is read through the door every
    validation and start reads it through (``node_credential``), whose refusal a validation words with
    ``declared_wrongly``.
    """
    from collections import OrderedDict

    from ai.credentials.credential_types import forget_credential_types
    from ai.modules.task import node_store
    from ai.modules.task.task_credentials import declared_wrongly, node_credential

    provider = node_summary.provider_of(definition)
    monkeypatch.setattr(node_store, '_expanded', OrderedDict())
    monkeypatch.setattr(node_store, '_declarations', [declaration_of(definition)])
    node = {'nodeId': provider, 'sha256': provider, 'services': {'services.json': definition}, 'icons': {}}
    forget_credential_types()
    try:
        served = {**node, **(await node_store.expanded(node))}
        with node_store.using({provider: served}):
            node_credential(provider, {})
    except ValueError as exc:
        return declared_wrongly(provider, exc)
    finally:
        forget_credential_types()
    return None


#: Blocks a validation takes. A scope may name a parameter (since #4551 a node checks each value it uses).
TAKEN = [
    pytest.param({}, id='type_alone'),
    pytest.param({'when': {'authMode': ['connection', None]}}, id='when_on_a_root_enum_setting'),
    pytest.param({'when': {'verify': [None]}}, id='when_null_on_a_boolean'),
    pytest.param({'scopes': [{'field': 'host'}]}, id='scope_on_a_setting'),
    pytest.param({'scopes': [{'field': 'region'}]}, id='scope_on_a_parameter'),
    pytest.param({'scopes': [{'field': 'host', 'segment': True}]}, id='scope_as_a_segment'),
    pytest.param({'scopes': [{'field': 'host', 'title': 'Host name'}]}, id='scope_with_a_title'),
    pytest.param({'matches': {'account': 'host'}}, id='matches_a_shown_field'),
]

#: Blocks the engine takes (it checks the shape) and every validation refuses, with what the refusal says.
REFUSED = [
    pytest.param(
        {'when': {'noSuch': ['x']}},
        '"credentials.when" names "noSuch", which is no setting of the node',
        id='when_on_no_setting',
    ),
    pytest.param(
        {'when': {'authMode': ['bogus']}},
        '"credentials.when" gives "authMode" \'bogus\', which is not one of its values',
        id='when_outside_the_enum',
    ),
    pytest.param(
        {'when': {'region': ['eu']}},
        '"credentials.when" names "region", which is a parameter',
        id='when_on_a_parameter',
    ),
    pytest.param(
        {'when': {'verify': ['yes']}},
        '"verify" is a boolean setting, which never holds one',
        id='when_text_on_a_boolean',
    ),
    pytest.param(
        {'scopes': [{'field': 'noSuch'}]},
        'a scope names "noSuch", which is no setting of the node',
        id='scope_on_no_setting',
    ),
    pytest.param(
        {'scopes': [{'field': 'authMode', 'map': {'settings': ['a'], 'connection': ['b']}}]},
        'The scope of "authMode" has the unknown member "map"',
        id='scope_with_a_map',
    ),
    pytest.param(
        {'scopes': [{'field': 'region', 'perCall': True}]},
        'The scope of "region" has the unknown member "perCall"',
        id='scope_per_call',
    ),
    pytest.param(
        {'scopes': [{'field': 'host'}, {'field': 'host'}]}, 'The scope of "host" is declared twice', id='scope_twice'
    ),
    pytest.param(
        {'scopes': [{'field': 'host', 'segment': 'yes'}]},
        'The scope of "host": "segment" is true or false',
        id='segment_not_a_boolean',
    ),
    pytest.param(
        {'scopes': [{'field': 'host', 'title': ' '}]},
        'The scope of "host": "title" is text',
        id='title_not_text',
    ),
    pytest.param(
        {'scopes': ['read']},
        'A "credentials.scopes" entry is {"field": "<setting>"}, not \'read\'',
        id='scope_a_bare_word',
    ),
    pytest.param(
        {'matches': {'nosuch': 'host'}},
        '"credentials.matches" names "nosuch", which is no field of the summaryprobe type',
        id='matches_no_field',
    ),
    pytest.param(
        {'matches': {'apikey': 'host'}},
        '"credentials.matches" names "apikey", a secret field',
        id='matches_a_secret_field',
    ),
    pytest.param(
        {'needs': ['pgvector']},
        '"credentials.needs" names pgvector, which only a postgres connection has',
        id='needs_another_type',
    ),
]


@pytest.mark.parametrize('block', TAKEN)
def test_a_block_a_validation_takes_is_taken(block):
    _checked(_probe('summary_probe_taken', **block))


def test_a_definition_with_no_block_is_taken_without_the_engine():
    node_summary.refuse_bad_credentials({'protocol': 'x://'}, {})


@pytest.mark.parametrize('block, says', REFUSED)
def test_a_block_a_validation_refuses_is_refused_naming_the_node(block, says):
    """The engine takes the block; the server's parser refuses it, in the words a validation gives."""
    definition = _probe('summary_probe_refused', **block)
    # The engine takes it
    node_summary.engine_entry(definition)
    with pytest.raises(ValueError) as refused:
        _checked(definition)
    assert str(refused.value).startswith('The services.json of summary_probe_refused declares its credential wrongly: ')
    assert says in str(refused.value)


@pytest.mark.asyncio
@pytest.mark.parametrize('block', [*TAKEN, *(pytest.param(case.values[0], id=case.id) for case in REFUSED)])
async def test_the_seed_and_a_validation_give_one_verdict_on_a_block(block, monkeypatch):
    definition = _probe('summary_probe_verdict', **block)

    assert _seed_verdict(definition) == await _validate_verdict(definition, monkeypatch)


def test_a_definition_the_engine_refuses_raises_the_engines_sentence():
    with pytest.raises(Exception, match='properties'):
        node_summary.summary_from_definition({'protocol': 'summary_probe_old://', 'shape': []}, None)


def test_scan_resistant_cache_index_edge_cases():
    """R09-C07-02-b3: capacity<=0/1, shrink on update, manual delete+re-put, clear, and dict replacement."""
    from collections import OrderedDict

    idx = node_summary.ScanResistantCacheIndex()
    cache = OrderedDict()

    # capacity == 1
    idx.put(cache, 'a', 1, 1)
    idx.put(cache, 'b', 2, 1)
    assert list(cache) == ['b'] and len(idx._keys) == 1

    # capacity <= 0 clears on both put and get
    idx.put(cache, 'c', 3, 0)
    assert cache == OrderedDict() and idx._keys == []
    cache['d'] = 4
    assert idx.get(cache, 'd', 0) is None and cache == OrderedDict()

    # Manual del + re-put keeps _keys/_pos duplicate-free and consistent
    for k in ('k1', 'k2', 'k3', 'k4'):
        idx.put(cache, k, k, 4)
    for _ in range(5):
        del cache['k2']
        idx.put(cache, 'k2', 'k2-new', 4)
        assert len(idx._keys) == len(set(idx._keys)) == len(idx._pos) == len(cache)
        assert all(idx._keys[pos] == k for k, pos in idx._pos.items())

    # Stale key miss cleans up index entry
    del cache['k3']
    assert idx.get(cache, 'k3', 4) is None
    assert 'k3' not in idx._pos

    # Capacity shrink on existing-key update preserves the updated key
    cache['ext'] = 'ext'
    idx.put(cache, 'ext', 'ext2', 2)
    assert len(cache) == 2 and cache['ext'] == 'ext2'
    assert 'ext' in idx._pos

    # cache.clear() and external OrderedDict replacement both resync cleanly
    cache.clear()
    assert idx.get(cache, 'ext', 2) is None and idx._keys == []
    cache2 = OrderedDict([('x', 10)])
    assert idx.get(cache2, 'x', 2) == 10 and idx._keys == ['x']


def test_a_definitions_permission_rides_the_engines_expansion_into_its_summary():
    definition = {**_declaring('summary_probe_permission'), 'permission': 'write'}

    assert node_summary.summary_from_definition(definition, None)['permission'] == 'write'


def test_a_definition_with_a_permission_the_engine_does_not_know_is_refused():
    # The seed (seed_nodes.node_summary_of) and an upload (node_deploy.summary_record) both refuse it so
    definition = {**_declaring('summary_probe_admin'), 'permission': 'admin'}

    with pytest.raises(Exception, match='permission'):
        node_summary.summary_from_definition(definition, None)
