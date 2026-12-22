# Copyright 2026 Aparavi Software AG. MIT License.
"""Tests for the introspection tools (`tools/introspection.py`):
`list_components`, `describe_component`, `validate_pipeline`,
`describe_pipeline`.
"""

import json

import pytest

from ai.modules.mcp import credentials as credentials_mod
from ai.modules.mcp.tooling import ToolRegistry
from ai.modules.mcp.tools import introspection


# A credentialed node declares its secret on the properties themselves, so the
# readiness catalog comes straight out of these definitions. Each setting still
# names an account variable ("env"), as definitions did before the variable
# path was removed: no tool reads the caller's variables or wires one.
_QDRANT_PROPERTIES = [
    {'name': 'url', 'title': 'Cluster URL', 'type': 'string', 'env': 'ROCKETRIDE_QDRANT_URL'},
    {'name': 'apikey', 'title': 'API key', 'type': 'string', 'secret': True, 'env': 'ROCKETRIDE_QDRANT_APIKEY'},
]


#: Qdrant's secret setting, as the server lists it in the node's summary (``secrets``).
_QDRANT_SECRETS = [{'path': 'apikey', 'title': 'API key', 'required': True}]


def _catalog_definitions():
    return {
        'rocketride.ocr': {
            'title': 'OCR',
            'protocol': 'rocketride.ocr',
            'classType': ['source'],
            'description': 'Optical character recognition component',
        },
        'rocketride.store_qdrant': {
            'title': 'Qdrant',
            'protocol': 'qdrant',
            'classType': ['store'],
            'description': 'Vector store',
            'documentation': 'https://qdrant.tech/documentation/',
            'properties': _QDRANT_PROPERTIES,
        },
    }


def _engine(definitions, **kwargs):
    """An engine that lists ``definitions`` as summaries and serves each in full by name.

    Each summary is its definition without ``properties``; Qdrant's carries
    its ``secrets``, as the server lists them for a node with no credentials
    block.
    """
    from .conftest import FakeEngineClient

    services = {}
    for name, definition in definitions.items():
        summary = {key: value for key, value in definition.items() if key != 'properties'}
        if name == 'rocketride.store_qdrant' and 'credentials' not in definition:
            summary['secrets'] = _QDRANT_SECRETS
        services[name] = summary
    return FakeEngineClient(services={'services': services, 'version': 'x'}, service_defs=definitions, **kwargs)


# --- list_components -----------------------------------------------------


@pytest.mark.asyncio
async def test_list_components_slims_services(fake_engine):
    registry = ToolRegistry()
    introspection.register(registry)

    result = await registry.handler('list_components')(fake_engine, None, {})

    assert result['ok'] is True
    # The services list alone: no node's full definition is read
    assert fake_engine.get_services_calls == 1
    assert fake_engine.get_service_calls == []
    by_name = {c['name']: c for c in result['components']}
    assert by_name['rocketride.ocr'] == {
        'name': 'rocketride.ocr',
        'category': ['source'],
        'summary': 'Optical character recognition component',
    }
    # No config schema or other engine metadata leaked into the slim menu:
    # the exact key set fails if a future change widens it.
    for comp in result['components']:
        assert set(comp) == {'name', 'category', 'summary'}


@pytest.mark.asyncio
async def test_list_components_lists_a_secret_only_node_without_a_wiring():
    """A node that takes its secret in its own setting is listed like any other:
    its secret is written in its config, and no entry wires one as a ${NAME}
    placeholder.
    """
    engine = _engine(_catalog_definitions())
    registry = ToolRegistry()
    introspection.register(registry)

    result = await registry.handler('list_components')(engine, None, {})

    assert result['ok'] is True
    assert 'note' not in result
    by_name = {c['name']: c for c in result['components']}
    assert by_name['rocketride.store_qdrant'] == {
        'name': 'rocketride.store_qdrant',
        'category': ['store'],
        'summary': 'Vector store',
    }
    assert '${' not in json.dumps(result)


# --- describe_component ---------------------------------------------------


@pytest.mark.asyncio
async def test_describe_component_requires_name(fake_engine):
    registry = ToolRegistry()
    introspection.register(registry)

    result = await registry.handler('describe_component')(fake_engine, None, {})

    assert result['ok'] is False
    assert result['error_type'] == 'BadRequest'
    assert fake_engine.get_service_calls == []


@pytest.mark.asyncio
async def test_describe_component_returns_full_definition(fake_engine):
    registry = ToolRegistry()
    introspection.register(registry)

    result = await registry.handler('describe_component')(fake_engine, None, {'name': 'rocketride.ocr'})

    assert result['ok'] is True
    assert result['name'] == 'rocketride.ocr'
    assert result['title'] == 'OCR'
    assert result['classType'] == ['source']
    assert fake_engine.get_service_calls == ['rocketride.ocr']
    # A zero-config node carries no readiness block.
    assert 'credentials' not in result


@pytest.mark.asyncio
async def test_describe_component_unknown_name_returns_bad(fake_engine):
    registry = ToolRegistry()
    introspection.register(registry)

    result = await registry.handler('describe_component')(fake_engine, None, {'name': 'nope'})

    assert result['ok'] is False
    assert result['error_type'] == 'BadRequest'
    assert 'nope' in result['message']


@pytest.mark.asyncio
async def test_describe_component_of_a_secret_only_node_is_set_on_the_node_with_no_wiring():
    # A catalog that still wired the definition's variables would answer
    # ${ROCKETRIDE_...} here
    engine = _engine(_catalog_definitions())
    registry = ToolRegistry()
    introspection.register(registry)

    result = await registry.handler('describe_component')(engine, None, {'name': 'rocketride.store_qdrant'})

    assert result['ok'] is True
    assert result['credentials'] == {
        'status': 'set on the node',
        'setup': {
            'settings': [{'title': 'API key', 'path': 'apikey', 'required': True}],
            'how': credentials_mod.SECRET_SETUP_HOW,
            'docs': 'https://qdrant.tech/documentation/',
        },
    }
    assert '${' not in json.dumps(result)


# --- nodes that run on a keyring connection (R276) ------------------------


def _connection_definitions():
    """The secret-only node, a zero-config node and llm_openai, which has a `credentials` block."""
    definitions = _catalog_definitions()
    definitions['llm_openai'] = {
        'title': 'OpenAI',
        'protocol': 'llm_openai',
        'classType': ['llm'],
        'description': 'OpenAI LLM',
        'properties': [{'name': 'model', 'type': 'string'}],
        # As the engine resolves it: the type's members, the auth template included
        'credentials': {
            'type': 'openai',
            'label': 'OpenAI',
            'auth': [{'type': 'header', 'name': 'authorization', 'value': 'Bearer $apikey'}],
        },
    }
    return definitions


def _connection_engine(records):
    return _engine(
        _connection_definitions(),
        credential_types=[{'type': 'openai', 'label': 'OpenAI'}],
        credential_records=records,
    )


#: The caller's own OpenAI connection under the type's standard name, which their lookup finds.
_ACTIVE = {
    'id': 'c1',
    'name': 'OpenAI',
    'scope': 'user',
    'type': 'openai',
    'status': 'active',
    'fields': {},
    'used': True,
}


@pytest.mark.asyncio
async def test_list_components_lists_a_connected_node_with_its_type_and_name_and_no_wiring():
    engine = _connection_engine([_ACTIVE])
    registry = ToolRegistry()
    introspection.register(registry)

    result = await registry.handler('list_components')(engine, None, {})

    listed = {c['name']: c for c in result['components']}.get('llm_openai', {})
    assert (listed.get('connectionType'), listed.get('connectionName')) == ('openai', 'OpenAI')
    assert 'connection' not in listed and 'wiring' not in listed


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'records',
    [[], [{**_ACTIVE, 'name': 'Mine'}], [{**_ACTIVE, 'used': False}]],
    ids=['none', 'another name', 'not the one found'],
)
async def test_list_components_omits_a_connection_node_its_standard_name_finds_nothing_for(records):
    # Before R276 the node was listed as zero-config, and its start was then
    # refused AUTH_REQUIRED
    engine = _connection_engine(records)
    registry = ToolRegistry()
    introspection.register(registry)

    result = await registry.handler('list_components')(engine, None, {})

    names = {c['name'] for c in result['components']}
    assert 'llm_openai' not in names
    # The secret-only node is listed: its secret is set on the node
    assert {'rocketride.ocr', 'rocketride.store_qdrant'} <= names
    # llm_openai alone
    assert result['note'] == '1 integrations need setup - call list_integrations.'


@pytest.mark.asyncio
async def test_describe_component_of_a_connection_node_has_the_connection_readiness():
    engine = _connection_engine([_ACTIVE])
    registry = ToolRegistry()
    introspection.register(registry)

    result = await registry.handler('describe_component')(engine, None, {'name': 'llm_openai'})

    assert result['ok'] is True
    credentials = result['credentials']
    assert credentials['status'] == 'connected'
    assert (credentials.get('connectionType'), credentials.get('connectionName')) == ('openai', 'OpenAI')
    assert credentials['setup']['connections'] == [{'id': 'c1', 'name': 'OpenAI', 'level': 'user', 'status': 'active'}]
    assert '"connection": "<name>"' in credentials['setup']['how']
    assert 'wiring' not in credentials
    assert 'auth' not in credentials


@pytest.mark.parametrize('tool', ['list_components', 'describe_component', 'validate_pipeline'])
def test_the_authoring_tools_tell_an_agent_to_name_a_nodes_connection_in_its_config(tool):
    registry = ToolRegistry()
    introspection.register(registry)

    description = next(t for t in registry.tools() if t.name == tool).description

    assert '"connection": "<name>"' in description


# --- validate_pipeline -----------------------------------------------------


@pytest.mark.asyncio
async def test_validate_pipeline_ok_true_when_no_errors(fake_engine):
    registry = ToolRegistry()
    introspection.register(registry)
    pipeline = {'schema': 2, 'source': 'a', 'components': []}

    result = await registry.handler('validate_pipeline')(fake_engine, None, {'pipeline': pipeline})

    assert result == {'ok': True, 'errors': [], 'warnings': [], 'credentials': []}
    assert fake_engine.validate_calls == [
        {'pipeline': {'pipeline': {'schema': 2, 'source': 'a', 'components': [], 'version': 1}}, 'source': None}
    ]


@pytest.mark.asyncio
async def test_validate_pipeline_wraps_flat_config_exactly_once(fake_engine):
    registry = ToolRegistry()
    introspection.register(registry)
    flat = {'schema': 2, 'source': 'a', 'components': [], 'version': 2}

    await registry.handler('validate_pipeline')(fake_engine, None, {'pipeline': {'pipeline': flat}})

    assert fake_engine.validate_calls == [{'pipeline': {'pipeline': flat}, 'source': None}]


@pytest.mark.asyncio
async def test_validate_pipeline_keeps_explicit_version(fake_engine):
    registry = ToolRegistry()
    introspection.register(registry)
    flat = {'schema': 2, 'source': 'a', 'components': [], 'version': 3}

    await registry.handler('validate_pipeline')(fake_engine, None, {'pipeline': flat})

    assert fake_engine.validate_calls == [{'pipeline': {'pipeline': flat}, 'source': None}]


@pytest.mark.asyncio
async def test_validate_pipeline_returns_each_nodes_connection_as_the_engine_answers_it(fake_engine):
    bound = {
        'node': 'llm_1',
        'type': 'openai',
        'label': 'OpenAI',
        'name': 'OpenAI',
        'status': 'bound',
        'level': 'user',
        'connection': {'id': 'c1', 'name': 'OpenAI'},
    }
    unbound = {
        'node': 'db_1',
        'type': 'postgres',
        'label': 'PostgreSQL',
        'name': None,
        'status': 'unbound',
        'reason': 'no_connection_name',
        'message': 'names no connection',
    }
    fake_engine._validate_result = {'errors': [], 'warnings': [], 'credentials': [bound, unbound, 'not an entry']}
    registry = ToolRegistry()
    introspection.register(registry)

    result = await registry.handler('validate_pipeline')(fake_engine, None, {'pipeline': {'components': []}})

    assert result.get('credentials') == [bound, unbound]


# --- describe_pipeline -----------------------------------------------------


@pytest.mark.asyncio
async def test_describe_pipeline_parses_source_and_components(fake_engine):
    registry = ToolRegistry()
    introspection.register(registry)
    pipeline = {
        'schema': 2,
        'source': 'my-pipe',
        'components': [
            {'id': 'c1', 'provider': 'rocketride.ocr', 'input': ['c0']},
        ],
    }

    result = await registry.handler('describe_pipeline')(fake_engine, None, {'pipeline': pipeline})

    assert result['ok'] is True
    assert result['source'] == 'my-pipe'
    assert result['components'] == [
        {
            'id': 'c1',
            'provider': 'rocketride.ocr',
            'title': 'OCR',
            'classType': ['source'],
            'inputs': ['c0'],
        }
    ]
    assert fake_engine.get_service_calls == ['rocketride.ocr']


@pytest.mark.asyncio
async def test_describe_pipeline_tolerates_unknown_provider(fake_engine):
    registry = ToolRegistry()
    introspection.register(registry)
    pipeline = {
        'schema': 2,
        'source': 'my-pipe',
        'components': [
            {'id': 'c1', 'provider': 'not_a_real_provider', 'input': []},
        ],
    }

    result = await registry.handler('describe_pipeline')(fake_engine, None, {'pipeline': pipeline})

    assert result['ok'] is True
    assert result['components'] == [
        {
            'id': 'c1',
            'provider': 'not_a_real_provider',
            'title': None,
            'classType': None,
            'inputs': [],
        }
    ]


@pytest.mark.asyncio
async def test_describe_pipeline_caches_get_service_per_provider(fake_engine):
    registry = ToolRegistry()
    introspection.register(registry)
    pipeline = {
        'schema': 2,
        'source': 'my-pipe',
        'components': [
            {'id': 'c1', 'provider': 'rocketride.ocr', 'input': []},
            {'id': 'c2', 'provider': 'rocketride.ocr', 'input': ['c1']},
        ],
    }

    result = await registry.handler('describe_pipeline')(fake_engine, None, {'pipeline': pipeline})

    assert len(result['components']) == 2
    assert fake_engine.get_service_calls == ['rocketride.ocr']  # called once, cached for the 2nd component


# ---------------------------------------------------------------------------
# resolve_config
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_resolve_config_passes_provider_and_config_through(fake_engine):
    """The tool is a thin pass-through: resolution has to happen engine-side."""
    fake_engine._resolve_config_result = {
        'provider': 'rocketride.llm_openai',
        'resolved': {'model': 'gpt-4o'},
        'paths': {'model': 'model'},
        'params': [],
        'paramKeys': [],
    }
    registry = ToolRegistry()
    introspection.register(registry)

    result = await registry.handler('resolve_config')(
        fake_engine, None, {'provider': 'rocketride.llm_openai', 'config': {'model': 'gpt-4o'}}
    )

    assert result['ok'] is True
    assert result['resolved'] == {'model': 'gpt-4o'}
    assert result['paths'] == {'model': 'model'}
    assert fake_engine.resolve_config_calls == [{'provider': 'rocketride.llm_openai', 'config': {'model': 'gpt-4o'}}]


@pytest.mark.asyncio
async def test_resolve_config_explains_per_call_parameters(fake_engine):
    """A param-flagged key's resolved value is only the default a caller gets; the tool says so."""
    fake_engine._resolve_config_result = {
        'provider': 'rocketride.depth_estimate',
        'resolved': {'maxEdge': 1024, 'model': 'small'},
        'paths': {'maxEdge': 'maxEdge', 'model': 'model'},
        'params': [{'name': 'maxEdge', 'path': 'maxEdge', 'type': 'integer'}],
        'paramKeys': ['maxEdge'],
    }
    registry = ToolRegistry()
    introspection.register(registry)

    result = await registry.handler('resolve_config')(fake_engine, None, {'provider': 'rocketride.depth_estimate'})

    assert result['paramKeys'] == ['maxEdge']
    assert 'maxEdge' in result['hint'] and 'per-call' in result['hint']


@pytest.mark.asyncio
async def test_resolve_config_rejects_a_missing_provider(fake_engine):
    registry = ToolRegistry()
    introspection.register(registry)

    result = await registry.handler('resolve_config')(fake_engine, None, {})

    assert result['ok'] is False
    assert result['error_type'] == 'BadRequest'
    assert fake_engine.resolve_config_calls == [], 'a bad request must not reach the engine'


@pytest.mark.asyncio
async def test_resolve_config_rejects_a_non_object_config(fake_engine):
    registry = ToolRegistry()
    introspection.register(registry)

    result = await registry.handler('resolve_config')(
        fake_engine, None, {'provider': 'rocketride.ocr', 'config': 'nope'}
    )

    assert result['ok'] is False
    assert fake_engine.resolve_config_calls == []
