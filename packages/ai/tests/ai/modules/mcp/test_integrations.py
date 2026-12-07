# Copyright 2026 Aparavi Software AG. MIT License.
"""Tests for the integration-discovery tool (`tools/integrations.py`):
`list_integrations`.
"""

import json

import pytest

from ai.modules.mcp import credentials as credentials_mod
from ai.modules.mcp.tooling import ToolRegistry
from ai.modules.mcp.tools import integrations
from ai.modules.mcp.tools import register_all

from .conftest import FakeEngineClient


# Credentials are declared on the properties themselves, so these definitions
# are the whole input: a node with no `env` property is not an integration.
def _services_with_catalog_nodes():
    return {
        'services': {
            'ocr': {
                'title': 'OCR',
                'protocol': 'ocr',
                'classType': ['source'],
                'description': 'Optical character recognition component',
                # No `env` anywhere -- must never appear as an integration.
                'properties': [{'name': 'language', 'type': 'string'}],
            },
            'store_qdrant': {
                'title': 'Qdrant',
                'protocol': 'qdrant',
                'classType': ['store'],
                'description': 'Vector store',
                'documentation': 'https://qdrant.tech/documentation/',
                'properties': [
                    {'name': 'url', 'title': 'Cluster URL', 'type': 'string', 'env': 'ROCKETRIDE_QDRANT_URL'},
                    {
                        'name': 'apikey',
                        'title': 'API key',
                        'type': 'string',
                        'secret': True,
                        'env': 'ROCKETRIDE_QDRANT_APIKEY',
                    },
                ],
            },
            'store_pinecone': {
                'title': 'Pinecone',
                'protocol': 'pinecone',
                'classType': ['store'],
                'description': 'Vector store',
                'documentation': 'https://docs.pinecone.io/',
                'properties': [
                    {
                        'name': 'apikey',
                        'title': 'API key',
                        'type': 'string',
                        'secret': True,
                        'env': 'ROCKETRIDE_PINECONE_APIKEY',
                    },
                ],
            },
        },
        'version': 'x',
    }


# --- registration -----------------------------------------------------------


def test_register_all_registers_list_integrations_last():
    registry = ToolRegistry()

    register_all(registry)

    assert 'list_integrations' in registry.names()
    assert registry.names()[-1] == 'list_integrations'


def test_integrations_register_binds_handler_directly():
    registry = ToolRegistry()

    integrations.register(registry)

    assert registry.handler('list_integrations') is not None


def test_list_integrations_description_mentions_setup_and_variable_relay():
    registry = ToolRegistry()

    integrations.register(registry)

    description = next(t.description for t in registry.tools() if t.name == 'list_integrations')
    assert (
        'Entries include setup instructions you can relay to the user; unconfirmed entries list the '
        "caller's variable names so you can propose a binding and confirm with the user before using it." in description
    )


# --- bare call: compact list --------------------------------------------------


@pytest.mark.asyncio
async def test_list_integrations_bare_lists_only_credentialed_nodes(monkeypatch):
    engine = FakeEngineClient(
        services=_services_with_catalog_nodes(),
        env_keys=['ROCKETRIDE_QDRANT_URL', 'ROCKETRIDE_QDRANT_APIKEY'],
    )
    registry = ToolRegistry()
    integrations.register(registry)

    result = await registry.handler('list_integrations')(engine, None, {})

    assert result['ok'] is True
    assert 'note' in result
    # 'ocr' declares no `env` property, so it needs no setup and must not be
    # listed as an integration at all.
    names = [row['name'] for row in result['integrations']]
    assert names == ['store_pinecone', 'store_qdrant']
    by_name = {row['name']: row for row in result['integrations']}
    assert by_name['store_qdrant'] == {
        'name': 'store_qdrant',
        'title': 'Qdrant',
        'status': 'configured',
        'missing_count': 0,
    }
    assert by_name['store_pinecone']['status'] == 'available'


@pytest.mark.asyncio
async def test_list_integrations_bare_sorted_by_name(monkeypatch):
    services = {
        'services': {
            'store_qdrant': {
                'title': 'Qdrant',
                'protocol': 'qdrant',
                'classType': ['store'],
                'properties': [{'name': 'apikey', 'secret': True, 'env': 'ROCKETRIDE_QDRANT_APIKEY'}],
            },
            'store_pinecone': {
                'title': 'Pinecone',
                'protocol': 'pinecone',
                'classType': ['store'],
                'properties': [{'name': 'apikey', 'secret': True, 'env': 'ROCKETRIDE_PINECONE_APIKEY'}],
            },
        },
        'version': 'x',
    }
    engine = FakeEngineClient(services=services, env_keys=[])
    registry = ToolRegistry()
    integrations.register(registry)

    result = await registry.handler('list_integrations')(engine, None, {})

    names = [row['name'] for row in result['integrations']]
    assert names == sorted(names)
    assert names == ['store_pinecone', 'store_qdrant']


@pytest.mark.asyncio
async def test_list_integrations_bare_skips_env_call_when_no_catalog_overlap(monkeypatch):
    # Default fixture services ('ocr', 'anthropic') don't collide with the
    # fake catalog -- the extra get_environment_keys round trip must not fire.
    engine = FakeEngineClient()
    registry = ToolRegistry()
    integrations.register(registry)

    result = await registry.handler('list_integrations')(engine, None, {})

    assert result['ok'] is True
    assert result['integrations'] == []
    assert engine.get_environment_keys_calls == 0


@pytest.mark.asyncio
async def test_list_integrations_bare_env_error_marks_every_row_unconfirmed(monkeypatch):
    engine = FakeEngineClient(
        services=_services_with_catalog_nodes(),
        env_keys=RuntimeError('scope denied'),
    )
    registry = ToolRegistry()
    integrations.register(registry)

    result = await registry.handler('list_integrations')(engine, None, {})

    assert result['ok'] is True
    assert len(result['integrations']) == 2
    assert {row['status'] for row in result['integrations']} == {'unconfirmed'}


# --- name detail --------------------------------------------------------------


@pytest.mark.asyncio
async def test_list_integrations_detail_configured_has_wiring_no_setup(monkeypatch):
    engine = FakeEngineClient(
        services=_services_with_catalog_nodes(), env_keys=['ROCKETRIDE_QDRANT_URL', 'ROCKETRIDE_QDRANT_APIKEY']
    )
    registry = ToolRegistry()
    integrations.register(registry)

    result = await registry.handler('list_integrations')(engine, None, {'name': 'store_qdrant'})

    assert result['ok'] is True
    assert result['name'] == 'store_qdrant'
    assert result['title'] == 'Qdrant'
    assert result['status'] == 'configured'
    assert result['missing'] == []
    assert result['candidates'] == []
    assert result['caller_variables'] == ['ROCKETRIDE_QDRANT_URL', 'ROCKETRIDE_QDRANT_APIKEY']
    assert result['wiring'] == {
        'url': '${ROCKETRIDE_QDRANT_URL}',
        'apikey': '${ROCKETRIDE_QDRANT_APIKEY}',
    }
    assert 'setup' not in result
    assert result['fields'] == [
        {
            'path': 'url',
            'title': 'Cluster URL',
            'kind': 'text',
            'required': True,
            'suggests': 'ROCKETRIDE_QDRANT_URL',
        },
        {
            'path': 'apikey',
            'title': 'API key',
            'kind': 'secret',
            'required': True,
            'suggests': 'ROCKETRIDE_QDRANT_APIKEY',
        },
    ]


@pytest.mark.asyncio
async def test_list_integrations_detail_available_has_setup_block(monkeypatch):
    engine = FakeEngineClient(
        services=_services_with_catalog_nodes(), env_keys=[]
    )  # nothing set, no candidates -> 'available'
    registry = ToolRegistry()
    integrations.register(registry)

    result = await registry.handler('list_integrations')(engine, None, {'name': 'store_qdrant'})

    assert result['ok'] is True
    assert result['status'] == 'available'
    assert result['missing'] == ['ROCKETRIDE_QDRANT_URL', 'ROCKETRIDE_QDRANT_APIKEY']
    assert result['candidates'] == []
    assert result['caller_variables'] == []
    assert 'wiring' not in result
    assert result['setup'] == {
        'variables': ['ROCKETRIDE_QDRANT_URL', 'ROCKETRIDE_QDRANT_APIKEY'],
        'how': credentials_mod.SETUP_HOW,
        'docs': 'https://qdrant.tech/documentation/',
    }


@pytest.mark.asyncio
async def test_list_integrations_detail_unconfirmed_has_candidates_and_caller_variables(monkeypatch):
    # A near-miss variable name (token match on QDRANT) but not the exact
    # suggested name -> 'unconfirmed' with a surfaced candidate.
    engine = FakeEngineClient(services=_services_with_catalog_nodes(), env_keys=['MY_QDRANT_KEY'])
    registry = ToolRegistry()
    integrations.register(registry)

    result = await registry.handler('list_integrations')(engine, None, {'name': 'store_qdrant'})

    assert result['ok'] is True
    assert result['status'] == 'unconfirmed'
    assert result['candidates'] == ['MY_QDRANT_KEY']
    assert result['caller_variables'] == ['MY_QDRANT_KEY']
    assert 'wiring' not in result
    assert 'setup' in result


@pytest.mark.asyncio
async def test_list_integrations_detail_env_error_is_unconfirmed_with_empty_caller_variables(monkeypatch):
    engine = FakeEngineClient(services=_services_with_catalog_nodes(), env_keys=RuntimeError('scope denied'))
    registry = ToolRegistry()
    integrations.register(registry)

    result = await registry.handler('list_integrations')(engine, None, {'name': 'store_qdrant'})

    assert result['ok'] is True
    assert result['status'] == 'unconfirmed'
    assert result['caller_variables'] == []
    assert 'setup' in result
    assert 'wiring' not in result


@pytest.mark.asyncio
async def test_list_integrations_unknown_name_is_bad_request(monkeypatch):
    engine = FakeEngineClient()
    registry = ToolRegistry()
    integrations.register(registry)

    result = await registry.handler('list_integrations')(engine, None, {'name': 'nope'})

    assert result['ok'] is False
    assert result['error_type'] == 'BadRequest'
    assert 'nope' in result['message']
    assert result['hint']


def test_two_auth_method_node_still_asks_for_its_default_token_without_env():
    # A node with two auth methods (tool_github: PAT or GitHub App) keeps the PAT as the
    # wired default. If every credential were optional the surface would report
    # 'configured' with an empty wiring, so the PAT stays required and the App fields
    # optional. Credentials are read from the node's own properties (no catalog file).
    definitions = {
        'tool_github': {
            'title': 'GitHub',
            'properties': [
                {'name': 'token', 'type': 'string', 'secret': True, 'env': 'ROCKETRIDE_GITHUB_TOKEN'},
                {'name': 'appId', 'type': 'string', 'required': False, 'env': 'ROCKETRIDE_GITHUB_APP_ID'},
                {
                    'name': 'appKey',
                    'type': 'string',
                    'secret': True,
                    'required': False,
                    'env': 'ROCKETRIDE_GITHUB_APP_KEY',
                },
            ],
        }
    }
    spec = credentials_mod.catalog_from_definitions(definitions)['tool_github']

    result = credentials_mod.evaluate(spec, [])

    assert result['status'] != 'configured'
    assert result['missing'] == ['ROCKETRIDE_GITHUB_TOKEN']


def _shipped_tool_github_spec():
    """The catalog entry derived from the engine's resolved tool_github definition."""
    pytest.importorskip('engLib', reason='the shipped definitions come from the engine')
    import rocketlib
    from rocketlib import IJson

    definitions = IJson.toDict(rocketlib.getServiceDefinitions())['services']
    return credentials_mod.catalog_from_definitions(definitions)['tool_github']


def test_shipped_tool_github_runs_on_a_github_connection_and_wires_no_variable():
    # tool_github's PAT mode (no credential map) runs on a GitHub connection, so it is judged
    # by connections alone: no variable becomes a binding, the token's included (the node
    # reads its token only beside a credential map), nor those named after the map's rows.
    spec = _shipped_tool_github_spec()

    assert spec.connection == 'github'
    result = credentials_mod.evaluate(
        spec, ['ROCKETRIDE_GITHUB_TOKEN', 'ROCKETRIDE_GITHUB_CREDENTIAL_REPOSITORY', 'ROCKETRIDE_GITHUB_CREDENTIAL']
    )

    assert result['status'] == 'unconfirmed'
    assert 'wiring' not in result
    assert result['missing'] == []


def test_shipped_tool_github_asks_for_no_token_variable_without_env():
    # The token is the connection's: nothing is missing from the caller's variables
    spec = _shipped_tool_github_spec()

    result = credentials_mod.evaluate(spec, [])

    assert result['status'] != 'configured'
    assert result['missing'] == []


# --- nodes that run on a keyring connection (R276) ----------------------------


def _services_with_connection_nodes():
    """An env node beside three converted nodes: no `env` property, a `credentials` block each."""
    services = _services_with_catalog_nodes()
    services['services'].update(
        {
            'llm_openai': {
                'title': 'OpenAI',
                'protocol': 'llm_openai',
                'classType': ['llm'],
                'properties': [{'name': 'model', 'type': 'string'}],
                'credentials': {'type': 'openai', 'label': 'OpenAI'},
            },
            'llm_anthropic': {
                'title': 'Anthropic',
                'protocol': 'llm_anthropic',
                'classType': ['llm'],
                'credentials': {'type': 'anthropic', 'label': 'Anthropic'},
            },
            'llm_xai': {
                'title': 'xAI',
                'protocol': 'llm_xai',
                'classType': ['llm'],
                'credentials': {'type': 'xai', 'label': 'xAI'},
            },
        }
    )
    return services


def _openai_record(**extra):
    """A credentials.list record whose non-secret fields carry values no reply may repeat."""
    return {
        'id': 'conn-1',
        'name': 'Team OpenAI',
        'scope': 'team',
        'scopeId': 'team-secret-id',
        'scopeName': 'Research',
        'type': 'openai',
        'origin': 'https://private.example',
        'status': 'active',
        'fields': {'url': 'https://private.example'},
        'scopes': [],
        'canEdit': False,
        **extra,
    }


def _connection_engine(**overrides):
    kwargs = {
        'services': _services_with_connection_nodes(),
        'env_keys': [],
        # xai is not served here; anthropic is served but nobody has one
        'credential_types': [{'type': 'openai', 'label': 'OpenAI'}, {'type': 'anthropic', 'label': 'Anthropic'}],
        # The record is the caller's home team's, so it serves their own runs
        'credential_records': [_openai_record()],
        'credential_context': {'homeTeam': {'id': 'team-secret-id', 'name': 'Research'}},
    }
    kwargs.update(overrides)
    return FakeEngineClient(**kwargs)


@pytest.mark.asyncio
async def test_list_integrations_lists_connection_nodes_with_their_readiness():
    engine = _connection_engine()
    registry = ToolRegistry()
    integrations.register(registry)

    result = await registry.handler('list_integrations')(engine, None, {})

    by_name = {row['name']: row for row in result['integrations']}
    assert by_name['llm_openai'] == {
        'name': 'llm_openai',
        'title': 'OpenAI',
        'status': 'connected',
        'missing_count': 0,
        'connection': 'openai',
    }
    assert by_name['llm_anthropic']['status'] == 'available'
    assert by_name['llm_xai']['status'] == 'unavailable here'
    # The env nodes keep their own readiness and carry no connection
    assert by_name['store_pinecone']['status'] == 'available'
    assert 'connection' not in by_name['store_pinecone']
    # Three round trips whatever the number of types: types, one unfiltered
    # list and the context
    assert engine.credential_types_calls == 1
    assert engine.credential_list_calls == 1
    assert engine.credential_context_calls == 1


@pytest.mark.asyncio
async def test_list_integrations_does_not_count_a_team_the_caller_only_administers():
    # The caller administers 'team-secret-id' but their home team is another:
    # the ladder never resolves their runs to the administered team
    engine = _connection_engine(credential_context={'homeTeam': {'id': 'team-other', 'name': 'Other'}})
    registry = ToolRegistry()
    integrations.register(registry)

    result = await registry.handler('list_integrations')(engine, None, {'name': 'llm_openai'})

    assert result['status'] == 'available'
    assert result['setup']['connections'] == []


@pytest.mark.asyncio
async def test_list_integrations_a_failed_context_read_is_unconfirmed():
    engine = _connection_engine(credential_context=RuntimeError('no session'))
    registry = ToolRegistry()
    integrations.register(registry)

    result = await registry.handler('list_integrations')(engine, None, {})

    by_name = {row['name']: row for row in result['integrations']}
    assert by_name['llm_openai']['status'] == 'unconfirmed'
    assert by_name['llm_anthropic']['status'] == 'unconfirmed'
    # A type this server does not serve is still known to be unserved
    assert by_name['llm_xai']['status'] == 'unavailable here'


@pytest.mark.asyncio
async def test_list_integrations_a_failed_keyring_read_is_unconfirmed():
    engine = _connection_engine(credential_types=RuntimeError('no keyring'))
    registry = ToolRegistry()
    integrations.register(registry)

    result = await registry.handler('list_integrations')(engine, None, {})

    by_name = {row['name']: row for row in result['integrations']}
    assert {by_name[n]['status'] for n in ('llm_openai', 'llm_anthropic', 'llm_xai')} == {'unconfirmed'}


@pytest.mark.asyncio
async def test_list_integrations_detail_of_a_connection_node_names_connections_only():
    engine = _connection_engine()
    registry = ToolRegistry()
    integrations.register(registry)

    result = await registry.handler('list_integrations')(engine, None, {'name': 'llm_openai'})

    assert result['ok'] is True
    assert result['status'] == 'connected'
    assert result['connection'] == 'openai'
    assert result['scopes'] == []
    assert result['fields'] == []
    assert 'wiring' not in result
    assert result['setup']['connections'] == [{'id': 'conn-1', 'name': 'Team OpenAI', 'level': 'team'}]
    assert 'Settings > Agent Connections' in result['setup']['how']
    # No value of the connection reaches the model: not its fields, origin or owner
    reply = json.dumps(result)
    for leaked in ('https://private.example', 'team-secret-id', 'Research'):
        assert leaked not in reply, leaked
    # A connection node needs no variable read
    assert engine.get_environment_keys_calls == 0


@pytest.mark.asyncio
async def test_list_integrations_only_connection_nodes_skip_the_variable_read():
    services = {'services': {k: v for k, v in _services_with_connection_nodes()['services'].items() if 'llm' in k}}
    engine = _connection_engine(services=services)
    registry = ToolRegistry()
    integrations.register(registry)

    await registry.handler('list_integrations')(engine, None, {})

    assert engine.get_environment_keys_calls == 0
