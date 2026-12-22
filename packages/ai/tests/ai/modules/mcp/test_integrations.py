# Copyright 2026 Aparavi Software AG. MIT License.
"""Tests for the integration-discovery tool (`tools/integrations.py`):
`list_integrations`.
"""

import dataclasses
import json

import pytest

from ai.common.node_summary import summary_of
from ai.modules.mcp import credentials as credentials_mod
from ai.modules.mcp.errors import normalize_error
from ai.modules.mcp.tooling import ToolRegistry
from ai.modules.mcp.tools import integrations
from ai.modules.mcp.tools import register_all

from .conftest import FakeEngineClient


def _listing(definitions):
    """The services list the server serves for ``definitions``.

    Each node's summary is the one the server makes of it (``summary_of``):
    its display fields, and its credentials block or else its ``secrets``.
    """
    services = {name: summary_of(definition, None) for name, definition in definitions.items()}
    return {'services': services, 'version': 'x'}


def _engine(definitions, **kwargs):
    """An engine that lists ``definitions`` (`_listing`) and serves each in full by name."""
    return FakeEngineClient(services=_listing(definitions), service_defs=definitions, **kwargs)


# Credentials are declared on the properties themselves, so these definitions
# are the whole input. Each setting still names an account variable ("env"),
# as definitions did before the variable path was removed: the tool must
# neither read the caller's variables nor wire one as a ${NAME} placeholder.
def _catalog_definitions():
    return {
        'rocketride.ocr': {
            'title': 'OCR',
            'protocol': 'rocketride.ocr',
            'classType': ['source'],
            'description': 'Optical character recognition component',
            # No secret anywhere -- must never appear as an integration.
            'properties': [{'name': 'language', 'type': 'string'}],
        },
        'rocketride.store_qdrant': {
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
        'rocketride.store_pinecone': {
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


def test_list_integrations_description_names_the_set_on_the_node_status_and_no_variable():
    registry = ToolRegistry()

    integrations.register(registry)

    tool = next(t for t in registry.tools() if t.name == 'list_integrations')
    assert 'Entries include setup instructions you can relay to the user.' in tool.description
    assert 'status "set on the node"' in tool.description
    assert 'stored with the pipeline' in tool.description
    # A coding agent names the connection in the node's config; no default is used
    assert '"connection": "<name>"' in tool.description
    assert 'default' not in tool.description.lower()
    for text in (tool.description, registry.hints('list_integrations').reason):
        assert 'variable' not in text.lower()


# --- bare call: compact list --------------------------------------------------


@pytest.mark.asyncio
async def test_list_integrations_bare_lists_only_credentialed_nodes():
    engine = _engine(_catalog_definitions())
    registry = ToolRegistry()
    integrations.register(registry)

    result = await registry.handler('list_integrations')(engine, None, {})

    assert result['ok'] is True
    assert 'note' in result
    # 'rocketride.ocr' declares no secret, so it needs no setup and must not be listed
    # as an integration at all.
    assert result['integrations'] == [
        {'name': 'rocketride.store_pinecone', 'title': 'Pinecone', 'status': 'set on the node'},
        {'name': 'rocketride.store_qdrant', 'title': 'Qdrant', 'status': 'set on the node'},
    ]


@pytest.mark.asyncio
async def test_list_integrations_bare_reads_the_services_list_alone():
    # The list's summaries carry each node's credential needs: no node's full
    # definition is read, and the list is read once
    engine = _engine(_catalog_definitions())
    registry = ToolRegistry()
    integrations.register(registry)

    await registry.handler('list_integrations')(engine, None, {})

    assert engine.get_services_calls == 1
    assert engine.get_service_calls == []


@pytest.mark.asyncio
async def test_list_integrations_bare_lists_a_node_by_its_listed_secrets_not_its_definition():
    # A summary's secrets list the node, whatever its full definition holds;
    # a definition's secret setting that the list does not carry lists nothing
    definitions = _catalog_definitions()
    listing = _listing(definitions)
    del listing['services']['rocketride.store_qdrant']['secrets']
    listing['services']['rocketride.ocr']['secrets'] = [{'path': 'token', 'title': 'Token', 'required': True}]
    engine = FakeEngineClient(services=listing, service_defs=definitions)
    registry = ToolRegistry()
    integrations.register(registry)

    result = await registry.handler('list_integrations')(engine, None, {})

    assert [row['name'] for row in result['integrations']] == ['rocketride.ocr', 'rocketride.store_pinecone']


@pytest.mark.asyncio
async def test_list_integrations_bare_sorted_by_name():
    definitions = {
        'rocketride.store_qdrant': {
            'title': 'Qdrant',
            'protocol': 'qdrant',
            'classType': ['store'],
            'properties': [{'name': 'apikey', 'secret': True}],
        },
        'rocketride.store_pinecone': {
            'title': 'Pinecone',
            'protocol': 'pinecone',
            'classType': ['store'],
            'properties': [{'name': 'apikey', 'secret': True}],
        },
    }
    engine = _engine(definitions)
    registry = ToolRegistry()
    integrations.register(registry)

    result = await registry.handler('list_integrations')(engine, None, {})

    names = [row['name'] for row in result['integrations']]
    assert names == sorted(names)
    assert names == ['rocketride.store_pinecone', 'rocketride.store_qdrant']


@pytest.mark.asyncio
async def test_list_integrations_bare_with_no_credentialed_node_reads_nothing():
    # Default fixture services ('rocketride.ocr', 'anthropic') declare no credential
    engine = FakeEngineClient()
    registry = ToolRegistry()
    integrations.register(registry)

    result = await registry.handler('list_integrations')(engine, None, {})

    assert result['ok'] is True
    assert result['integrations'] == []
    assert engine.credential_types_calls == 0


# --- name detail --------------------------------------------------------------


@pytest.mark.asyncio
async def test_list_integrations_detail_of_a_secret_only_node_names_its_settings():
    engine = _engine(_catalog_definitions())
    registry = ToolRegistry()
    integrations.register(registry)

    result = await registry.handler('list_integrations')(engine, None, {'name': 'rocketride.store_qdrant'})

    # The secret setting by title and path, never a value, a variable or a wiring;
    # the plain setting that names a variable is not a credential
    assert result == {
        'ok': True,
        'name': 'rocketride.store_qdrant',
        'title': 'Qdrant',
        'fields': [{'path': 'apikey', 'title': 'API key', 'required': True}],
        'status': 'set on the node',
        'setup': {
            'settings': [{'title': 'API key', 'path': 'apikey', 'required': True}],
            'how': credentials_mod.SECRET_SETUP_HOW,
            'docs': 'https://qdrant.tech/documentation/',
        },
    }
    # The detail reads that one node's full definition, and not the list
    assert engine.get_service_calls == ['rocketride.store_qdrant']
    assert engine.get_services_calls == 0


@pytest.mark.asyncio
async def test_list_integrations_detail_of_a_node_with_no_credential_is_bad_request():
    engine = _engine(_catalog_definitions())
    registry = ToolRegistry()
    integrations.register(registry)

    result = await registry.handler('list_integrations')(engine, None, {'name': 'rocketride.ocr'})

    assert result['ok'] is False
    assert result['error_type'] == 'BadRequest'
    assert engine.get_service_calls == ['rocketride.ocr']


@pytest.mark.asyncio
async def test_no_reply_of_the_catalog_or_the_tool_holds_a_placeholder():
    # A catalog that still wired the variables the definitions name would
    # answer ${ROCKETRIDE_...} for each node here
    definitions = _catalog_definitions()
    engine = _engine(definitions)
    registry = ToolRegistry()
    integrations.register(registry)
    handler = registry.handler('list_integrations')

    replies = [await handler(engine, None, {})]
    for name in ('rocketride.store_qdrant', 'rocketride.store_pinecone'):
        replies.append(await handler(engine, None, {'name': name}))
    catalogs = (
        credentials_mod.catalog_from_definitions(definitions),
        credentials_mod.catalog_from_summaries(_listing(definitions)['services']),
    )
    for spec in (spec for catalog in catalogs for spec in catalog.values()):
        state = credentials_mod.evaluate(spec)
        replies.append(dataclasses.asdict(spec))
        replies.append(credentials_mod.describe_state(spec, state))
        replies.append(credentials_mod.setup_block(spec, state))

    text = json.dumps(replies)
    assert '${' not in text
    assert 'ROCKETRIDE_' not in text
    assert '"wiring"' not in text


@pytest.mark.asyncio
async def test_list_integrations_unknown_name_is_bad_request():
    engine = FakeEngineClient()
    registry = ToolRegistry()
    integrations.register(registry)

    result = await registry.handler('list_integrations')(engine, None, {'name': 'nope'})

    assert result['ok'] is False
    assert result['error_type'] == 'BadRequest'
    assert 'nope' in result['message']
    assert result['hint']


class _Refused(RuntimeError):
    """The SDK's refusal of a command (its ``CommandException`` is a RuntimeError holding the DAP result)."""

    def __init__(self, message):
        """Keep the server's failed response as the SDK does."""
        super().__init__(message)
        self.dap_result = {'success': False, 'message': message}


@pytest.mark.asyncio
async def test_list_integrations_unknown_name_the_server_refuses_still_says_where_the_names_are():
    # The server answers an unknown name with a refusal, which the SDK raises: it does not answer None
    said = "Service 'nope' not found. Please check the service name and try again."

    class Engine(FakeEngineClient):
        async def get_service(self, name):
            self.get_service_calls.append(name)
            raise _Refused(said)

    registry = ToolRegistry()
    integrations.register(registry)

    try:
        result = await registry.handler('list_integrations')(Engine(), None, {'name': 'nope'})
    except RuntimeError as exc:
        # What the dispatch layer makes of a handler's exception (handlers._on_call_tool)
        result = normalize_error(exc)

    assert result['ok'] is False
    assert result['message'] == said
    assert result['hint'] == 'call list_integrations for valid names'


@pytest.mark.asyncio
async def test_list_integrations_a_lost_connection_during_the_detail_is_still_raised():
    # Only the server's refusal is answered in band: the dispatch layer still sees a transport failure
    class Engine(FakeEngineClient):
        async def get_service(self, name):
            raise ConnectionResetError('engine went away')

    registry = ToolRegistry()
    integrations.register(registry)

    with pytest.raises(ConnectionError):
        await registry.handler('list_integrations')(Engine(), None, {'name': 'rocketride.store_qdrant'})


@pytest.mark.asyncio
async def test_list_integrations_detail_of_an_internal_node_is_unknown_as_the_bare_list_leaves_it_out():
    # A pipeline may name an internal node, so the server answers its full definition by name; the
    # services list never carries it, and the detail names no integration the list does not
    from rocketlib import PROTOCOL_CAPS

    definitions = _connection_definitions()
    definitions['azure'] = {
        'title': 'Azure Blob',
        'protocol': 'azure',
        'classType': ['source'],
        'capabilities': int(PROTOCOL_CAPS.INTERNAL) | int(PROTOCOL_CAPS.NETWORK),
        'credentials': {'type': 'azure_blob', 'label': 'Azure Blob'},
    }
    engine = _connection_engine(definitions)
    registry = ToolRegistry()
    integrations.register(registry)

    result = await registry.handler('list_integrations')(engine, None, {'name': 'azure'})

    assert result['ok'] is False
    assert result['error_type'] == 'BadRequest'
    assert result['hint'] == 'call list_integrations for valid names'
    assert engine.get_service_calls == ['azure']
    # The same node without the internal bit is an integration: the bit alone leaves it out
    definitions['azure']['capabilities'] = int(PROTOCOL_CAPS.NETWORK)
    assert (await registry.handler('list_integrations')(engine, None, {'name': 'azure'}))['ok'] is True


def test_two_auth_method_node_names_its_default_token_required_and_the_app_key_optional():
    # A node with two auth methods (PAT or an app) and no credentials block: the
    # PAT stays required and the app key optional. A plain setting is not listed.
    definitions = {
        'tool_github': {
            'title': 'GitHub',
            'properties': [
                {'name': 'token', 'type': 'string', 'secret': True},
                {'name': 'appId', 'type': 'string', 'required': False},
                {'name': 'appKey', 'type': 'string', 'secret': True, 'required': False},
            ],
        }
    }
    spec = credentials_mod.catalog_from_definitions(definitions)['tool_github']

    assert credentials_mod.evaluate(spec)['status'] == credentials_mod.SET_ON_NODE
    assert credentials_mod.setup_block(spec)['settings'] == [
        {'title': 'token', 'path': 'token', 'required': True},
        {'title': 'appKey', 'path': 'appKey', 'required': False},
    ]


def test_shipped_tool_github_runs_on_a_github_connection_and_wires_nothing():
    # tool_github carries a credentials block, so it is judged by connections
    # alone: never configured, no wiring and no secret setting of its own listed
    pytest.importorskip('engLib', reason='the shipped definitions come from the engine')
    import rocketlib
    from rocketlib import IJson

    definitions = IJson.toDict(rocketlib.getServiceDefinitions())['services']
    spec = credentials_mod.catalog_from_definitions(definitions)['rocketride.tool_github']

    assert spec.connection == 'github'
    assert spec.fields == ()
    described = credentials_mod.describe_state(spec, credentials_mod.evaluate(spec))
    assert described['status'] == credentials_mod.UNCONFIRMED
    assert 'wiring' not in described
    assert '${' not in json.dumps(described)


# --- nodes that run on a keyring connection (R276) ----------------------------


def _connection_definitions():
    """Two nodes that take their secret in their own setting beside three with a `credentials` block each."""
    definitions = _catalog_definitions()
    definitions.update(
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
    return definitions


def _openai_record(**extra):
    """A credentials.list record whose non-secret fields carry values no reply may repeat."""
    return {
        'id': 'conn-1',
        'name': 'OpenAI',
        'scope': 'team',
        'scopeId': 'team-secret-id',
        'scopeName': 'Research',
        'teamId': 'team-secret-id',
        'type': 'openai',
        'origin': 'https://private.example',
        'status': 'active',
        'fields': {'url': 'https://private.example'},
        'scopes': [],
        'canEdit': False,
        # The caller's own lookup of the name finds it
        'used': True,
        **extra,
    }


def _connection_engine(definitions=None, **overrides):
    kwargs = {
        # xai is not served here; anthropic is served but nobody has one
        'credential_types': [{'type': 'openai', 'label': 'OpenAI'}, {'type': 'anthropic', 'label': 'Anthropic'}],
        'credential_records': [_openai_record()],
    }
    kwargs.update(overrides)
    return _engine(_connection_definitions() if definitions is None else definitions, **kwargs)


@pytest.mark.asyncio
async def test_list_integrations_lists_connection_nodes_with_their_readiness_by_name():
    engine = _connection_engine()
    registry = ToolRegistry()
    integrations.register(registry)

    result = await registry.handler('list_integrations')(engine, None, {})

    by_name = {row['name']: row for row in result['integrations']}
    assert by_name['llm_openai'] == {
        'name': 'llm_openai',
        'title': 'OpenAI',
        'status': 'connected',
        'connectionType': 'openai',
        'connectionName': 'OpenAI',
    }
    assert by_name['llm_anthropic']['status'] == 'available'
    assert by_name['llm_xai']['status'] == 'unavailable here'
    # The secret-only nodes keep their own status and carry no connection
    assert by_name['rocketride.store_pinecone']['status'] == 'set on the node'
    assert not {'connection', 'connectionType', 'connectionName'} & set(by_name['rocketride.store_pinecone'])
    # Two round trips whatever the number of types: types and one unfiltered list
    assert (engine.credential_types_calls, engine.credential_list_calls) == (1, 1)


@pytest.mark.asyncio
async def test_list_integrations_lists_a_secret_only_node_through_its_block_once_it_gains_one():
    # The same Pinecone definition with a credentials block added: listed as a
    # connection node, with nothing else changed
    definitions = _connection_definitions()
    definitions['rocketride.store_pinecone']['credentials'] = {'type': 'pinecone', 'label': 'Pinecone'}
    engine = _connection_engine(
        definitions,
        credential_types=[{'type': 'openai', 'label': 'OpenAI'}, {'type': 'pinecone', 'label': 'Pinecone'}],
        credential_records=[_openai_record(id='conn-2', name='Pinecone', type='pinecone', scope='user')],
    )
    registry = ToolRegistry()
    integrations.register(registry)

    rows = {row['name']: row for row in (await registry.handler('list_integrations')(engine, None, {}))['integrations']}
    detail = await registry.handler('list_integrations')(engine, None, {'name': 'rocketride.store_pinecone'})

    assert rows['rocketride.store_pinecone'] == {
        'name': 'rocketride.store_pinecone',
        'title': 'Pinecone',
        'status': 'connected',
        'connectionType': 'pinecone',
        'connectionName': 'Pinecone',
    }
    assert detail['fields'] == []
    assert detail['connectionType'] == 'pinecone'
    assert detail['setup']['connections'] == [{'id': 'conn-2', 'name': 'Pinecone', 'level': 'user', 'status': 'active'}]
    assert 'settings' not in detail['setup']
    # The node without a block is still set on the node
    assert rows['rocketride.store_qdrant']['status'] == 'set on the node'


@pytest.mark.asyncio
async def test_list_integrations_does_not_count_a_row_the_callers_lookup_does_not_find():
    # A team the caller only administers, or a team's they have overridden: list answers it as not used
    engine = _connection_engine(credential_records=[_openai_record(used=False)])
    registry = ToolRegistry()
    integrations.register(registry)

    result = await registry.handler('list_integrations')(engine, None, {'name': 'llm_openai'})

    assert result['status'] == 'available'
    assert result['setup']['connections'] == []


@pytest.mark.asyncio
async def test_list_integrations_does_not_count_a_connection_under_another_name():
    engine = _connection_engine(credential_records=[_openai_record(name='Team OpenAI')])
    registry = ToolRegistry()
    integrations.register(registry)

    result = await registry.handler('list_integrations')(engine, None, {'name': 'llm_openai'})

    assert result['status'] == 'available'
    assert '"connection": "<name>"' in result['setup']['how']


@pytest.mark.asyncio
async def test_list_integrations_a_failed_list_read_is_unconfirmed():
    engine = _connection_engine(credential_records=RuntimeError('no session'))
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
    assert (result['connectionType'], result['connectionName']) == ('openai', 'OpenAI')
    assert result['scopes'] == []
    assert result['fields'] == []
    assert 'wiring' not in result
    assert result['setup']['connections'] == [{'id': 'conn-1', 'name': 'OpenAI', 'level': 'team', 'status': 'active'}]
    assert 'Settings > Agent Connections' in result['setup']['how']
    # No value of the connection reaches the model: not its fields, origin or owner
    reply = json.dumps(result)
    for leaked in ('https://private.example', 'team-secret-id', 'Research'):
        assert leaked not in reply, leaked
