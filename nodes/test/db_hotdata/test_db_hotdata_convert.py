# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
A saved Hotdata pipe converts onto its connection: the key, the workspace and the endpoint leave the node.

The node's key, workspace and endpoint are its Hotdata connection's now. A
pipe saved with them still opens: the convert drops all three (never refuses
the pipe), says nothing of the key, and names the workspace and an endpoint
other than the default, so the person who chooses the node's connection
makes one for them. These run the real converter over the node's real schema
and definition (the engine's, read from this tree's services.json).
"""

import json

import pytest
import rocketlib

from ai.modules.task.task_convert import convert_pipeline

_LOGICAL_TYPE = 'db_hotdata'

#: A literal key a pipe might have stored: never named by the convert.
_KEY = 'hd-REAL-key-0123456789'

#: The example's component config (examples/db_hotdata.pipe), in the old profile shape.
_EXAMPLE = {
    'profile': 'default',
    'default': {
        'apikey': '${ROCKETRIDE_DB_HOTDATA_KEY}',
        'workspace_id': '${ROCKETRIDE_DB_HOTDATA_WORKSPACE_ID}',
        'api_url': '',
        'ttl': '24h',
        'table': 'pipeline_data',
        'db_description': 'Scratch database for this run.',
        'max_attempts': 3,
        'max_execute_rows': 25000,
        'allow_execute': False,
        'job_timeout_secs': 300,
        'async_after_ms': 5000,
    },
    'parameters': {},
}


@pytest.fixture(autouse=True)
def _registered():
    """The engine serves this tree's definition of the node."""
    definition = rocketlib.getServiceDefinition(_LOGICAL_TYPE)
    assert definition is not None, f'{_LOGICAL_TYPE} is not registered with the engine'
    assert {k: v for k, v in definition.get('credentials').items() if k not in ('label', 'description')} == {
        'type': 'hotdata',
        'properties': ['hotdata.apikey', 'hotdata.workspace', 'hotdata.customEndpoint', 'hotdata.caCertificate'],
    }, 'the engine reads another tree'


def _convert(config):
    """Convert one db_hotdata component through the engine's schema: ``(result, its config as it stands)``."""
    pipe = {
        'name': 'Test',
        'project_id': 'test',
        'components': [{'id': 'db_hotdata_1', 'provider': _LOGICAL_TYPE, 'name': 'Hotdata', 'config': config}],
    }
    result = convert_pipeline(pipe)
    return result, result.pipeline['components'][0]['config']


def _messages(entries):
    return [entry['message'] for entry in entries]


def test_the_example_converts_without_its_key_workspace_or_endpoint_and_names_its_workspace():
    result, converted = _convert(json.loads(json.dumps(_EXAMPLE)))

    assert not result.errors and result.touched
    stored = json.dumps(converted)
    for gone in ('apikey', 'workspace_id', 'api_url', 'ROCKETRIDE_DB_HOTDATA_KEY'):
        assert gone not in stored
    # The rest is kept: the lifetime, the table and the caps are the node's
    assert converted.get('db_description') == 'Scratch database for this run.'
    assert (
        'this pipe worked in the Hotdata workspace ${ROCKETRIDE_DB_HOTDATA_WORKSPACE_ID}: choose a Hotdata '
        'connection for that workspace in Settings > Agent Connections'
    ) in _messages(result.warnings)
    # An empty API URL was the default endpoint: nothing to name
    assert not any('reached Hotdata at' in message for message in _messages(result.warnings))


def test_an_endpoint_of_its_own_is_named_for_the_connections_custom_endpoint_never_refused():
    config = {
        'profile': 'default',
        'default': {'apikey': _KEY, 'workspace_id': 'ws-1', 'api_url': 'https://alt.hotdata.example/'},
    }
    result, converted = _convert(config)

    assert not result.errors
    assert 'api_url' not in json.dumps(converted)
    assert (
        'this pipe reached Hotdata at https://alt.hotdata.example/: choose a Hotdata connection whose Custom '
        'endpoint is that address in Settings > Agent Connections. An http:// address is reached exactly as '
        'written: the node no longer follows a redirect from it to https (that would leave the connection), so '
        'give its https:// address'
    ) in _messages(result.warnings)


def test_an_http_endpoint_is_named_with_the_sentence_to_give_its_https_address():
    # requests followed http -> https; the converted node follows a redirect on its own connection only
    config = {'profile': 'default', 'default': {'apikey': _KEY, 'workspace_id': 'ws-1', 'api_url': 'http://hd.lan/'}}
    result, _ = _convert(config)

    (notice,) = [m for m in _messages(result.warnings) if 'reached Hotdata at' in m]
    assert notice.startswith('this pipe reached Hotdata at http://hd.lan/: ')
    assert 'no longer follows a redirect from it to https' in notice and 'give its https:// address' in notice


def test_a_current_pipe_written_with_the_three_fields_loses_them_and_keeps_the_rest():
    config = {'apikey': _KEY, 'workspace_id': 'ws-1', 'api_url': '', 'ttl': '7d', 'database_id': 'db-x'}
    result, converted = _convert(config)

    assert not result.errors
    assert converted == {'ttl': '7d', 'database_id': 'db-x'}
    assert any('which db_hotdata no longer takes' in message for message in _messages(result.warnings))


@pytest.mark.parametrize(
    'config',
    [
        {'apikey': _KEY, 'workspace_id': 'ws-1'},
        {'profile': 'default', 'default': {'apikey': _KEY, 'workspace_id': 'ws-1'}},
    ],
)
def test_a_literal_key_is_never_named(config):
    result, converted = _convert(config)

    assert _KEY not in json.dumps([result.warnings, result.errors, converted])


#: Entry 4 (a): the notice naming the variables the key came from, both spellings, for one workspace.
_KEY_VARIABLES = (
    "this pipe's Hotdata API key is the Hotdata connection's now: if the pipe took it from "
    '${ROCKETRIDE_DB_HOTDATA_APIKEY} or ${ROCKETRIDE_DB_HOTDATA_KEY}, put that key in the connection for the '
    'workspace {workspace}'
)


@pytest.mark.parametrize(
    'config, workspace',
    [
        # The example: the key from ${ROCKETRIDE_DB_HOTDATA_KEY}, the workspace from its own variable
        (_EXAMPLE, '${ROCKETRIDE_DB_HOTDATA_WORKSPACE_ID}'),
        # A current pipe whose key the field's own marker supplied
        ({'apikey': '${ROCKETRIDE_DB_HOTDATA_APIKEY}', 'workspace_id': 'ws-1'}, 'ws-1'),
        # A literal key: the variables are named, the key never is
        ({'profile': 'default', 'default': {'apikey': _KEY, 'workspace_id': 'ws-2'}}, 'ws-2'),
    ],
)
def test_the_convert_names_both_variables_the_key_may_have_come_from(config, workspace):
    result, _ = _convert(json.loads(json.dumps(config)))

    assert not result.errors
    # replace, not format: the message's ${...} would read as format fields
    assert _KEY_VARIABLES.replace('{workspace}', workspace) in _messages(result.warnings)
    assert _KEY not in json.dumps(result.warnings)
