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


def _moded(name: str, when) -> dict:
    """A declaring definition with a root ``authMode`` setting (settings / connection), its block's ``when`` set."""
    definition = _declaring(name)
    definition['propertyDefinitions'] = {
        **definition['propertyDefinitions'],
        f'{name}.authMode': {
            'type': 'string',
            'title': 'Sign in with',
            'default': 'settings',
            'enum': [['settings', 'These settings'], ['connection', 'A connection']],
        },
    }
    # A per-call parameter at the root: a when may not name it, since a call could switch the mode
    definition['propertyDefinitions'][f'{name}.region'] = {'type': 'string', 'title': 'Region', 'param': True}
    definition['properties'] = [f'{name}.authMode', f'{name}.region']
    definition['credentials'] = {**definition['credentials'], 'when': when}
    return definition


def _checked(definition: dict) -> None:
    """The seed's check of a definition's credentials block, on the entry the engine lists for it."""
    node_summary.refuse_bad_credentials(definition, node_summary.entry_of(definition))


def test_a_when_on_a_root_setting_and_its_value_is_taken():
    definition = _moded('summary_probe_when', {'authMode': ['connection', None]})
    _checked(definition)
    assert node_summary.summary_from_definition(definition, None)['credentials']['type'] == 'summaryprobe'


@pytest.mark.parametrize(
    'definition',
    [{'protocol': 'x://'}, {'protocol': 'x://', 'credentials': {'type': 'openai', 'scopes': ['read', {'oops': 1}]}}],
    ids=['no_block', 'no_when_and_no_field_scope'],
)
def test_a_block_with_nothing_the_schema_rules_check_is_taken(definition):
    # A fixed name and an entry of the wrong shape are the full check's, which needs the credential type
    node_summary.refuse_bad_credentials(definition, {})


@pytest.mark.parametrize(
    'when, says',
    [
        ({'noSuchSetting': ['connection']}, '"noSuchSetting", which is no setting of the node'),
        ({'authMode': ['bogusMode']}, "'bogusMode', which is not one of its values"),
        ({'region': ['eu']}, '"region", which is a parameter'),
    ],
    ids=['unknown_setting', 'value_outside_the_enum', 'a_parameter'],
)
def test_a_when_that_breaks_a_server_rule_is_refused_naming_the_node(when, says):
    """The engine takes the block (it checks the shape); the rules that need the schema refuse it, as a run would."""
    with pytest.raises(ValueError) as refused:
        _checked(_moded('summary_probe_badwhen', when))
    assert str(refused.value).startswith(
        'The services.json of summary_probe_badwhen declares its credential wrongly: "credentials.when"'
    )
    assert says in str(refused.value)


def _scoped(name: str, scopes: list) -> dict:
    """A moded definition, with no when and a text setting ``host``, whose block declares ``scopes``."""
    definition = _moded(name, None)
    del definition['credentials']['when']
    definition['propertyDefinitions'][f'{name}.host'] = {'type': 'string', 'title': 'Host'}
    definition['properties'].append(f'{name}.host')
    definition['credentials']['scopes'] = scopes
    return definition


@pytest.mark.parametrize(
    'scopes',
    [
        [{'field': 'authMode', 'map': {'settings': ['a'], 'connection': ['b']}}],
        [{'field': 'region', 'perCall': True}],
        [{'field': 'authMode'}],
    ],
    ids=['a_map_covering_the_enum', 'a_per_call_parameter', 'a_setting'],
)
def test_a_scope_on_a_field_of_the_node_is_taken(scopes):
    _checked(_scoped('summary_probe_scope', scopes))


@pytest.mark.parametrize(
    'scopes, says',
    [
        ([{'field': 'noSuchField'}], 'a scope names "noSuchField", which is no field of the node'),
        ([{'field': 'region'}], 'a scope names "region", which is a parameter: a scope field must be configuration'),
        (
            ['read', {'field': 'authMode', 'map': {'settings': ['a']}}],
            'the scope map of "authMode" lists nothing for connection',
        ),
        ([{'field': 'host', 'map': {'x': ['a']}}], 'a scope maps "host", which is not an enum'),
    ],
    ids=['no_such_field', 'a_parameter', 'a_map_missing_a_value', 'a_map_on_no_enum'],
)
def test_a_scope_that_breaks_a_server_rule_is_refused_naming_the_node(scopes, says):
    with pytest.raises(ValueError) as refused:
        _checked(_scoped('summary_probe_badscope', scopes))
    assert str(refused.value) == f'The services.json of summary_probe_badscope declares its credential wrongly: {says}'


def test_a_definition_the_engine_refuses_raises_the_engines_sentence():
    with pytest.raises(Exception, match='properties'):
        node_summary.summary_from_definition({'protocol': 'summary_probe_old://', 'shape': []}, None)
