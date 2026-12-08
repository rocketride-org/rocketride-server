# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
A saved Landing.ai Parse or Extract pipe converts onto its connection, naming the region it used.

Both nodes now reach Landing.ai on a ``landing_ai`` connection, which holds the
key and the region. A pipe's ``api_key`` is dropped (the accepted loss: it is
not carried into a connection, the person chooses one), with a fixed notice
that names nothing of it (a ``"secret": true`` warn rule), and so is its
``region``, whose value the conversion names (``legacy.warn``), in a current
config and an old one alike, so the person who picks the node's connection
picks one of that region. Nothing is refused: both regions are Landing.ai's
own. These run the real converter over the nodes' real schemas and
definitions (the engine's, read from this tree's services files).
"""

import base64
import json

import pytest
import rocketlib

from ai.modules.task.task_convert import convert_pipeline

_SCHEMA_FILE = 'data:application/json;base64,' + base64.b64encode(json.dumps({'type': 'object'}).encode()).decode()

#: Each node's logical type and the config it keeps (a converted config is otherwise written as stored).
_NODES = [
    ('landing_ai_parse', {'model': 'dpt-2-latest'}),
    ('landing_ai_extract', {'schema_file': _SCHEMA_FILE, 'strict': True}),
]


@pytest.fixture(autouse=True)
def _registered():
    """The engine serves this tree's definitions of both nodes."""
    for logical_type, _ in _NODES:
        definition = rocketlib.getServiceDefinition(logical_type)
        assert definition is not None, f'{logical_type} is not registered with the engine'
        assert {k: v for k, v in definition.get('credentials').items() if k not in ('label', 'description')} == {
            'type': 'landing_ai',
            'properties': ['landing_ai.apikey', 'landing_ai.region'],
        }, 'the engine reads another tree'


def _convert(logical_type, config):
    """Convert one component through the engine's schema: ``(result, its config as it stands)``."""
    pipe = {
        'name': 'Test',
        'project_id': 'test',
        'components': [{'id': 'node_1', 'provider': logical_type, 'name': 'Landing.ai', 'config': config}],
    }
    result = convert_pipeline(pipe)
    return result, result.pipeline['components'][0]['config']


def _messages(entries):
    return [entry['message'] for entry in entries]


def _names_the_region(messages, region):
    """Whether a warning names the region and tells the person to choose a connection of it."""
    return any(
        f'used Landing.ai region {region} ' in message
        and f'choose a Landing.ai connection of the {region} region' in message
        for message in messages
    )


def _tells_the_key_is_not_read(messages, logical_type):
    """How many warnings tell the person the node holds no key now, and to choose a connection for it."""
    return sum(
        message.startswith(f'{logical_type} no longer holds a Landing.ai API key')
        and 'Create a Landing.ai connection with that key and choose it for this node' in message
        for message in messages
    )


@pytest.mark.parametrize(('logical_type', 'kept'), _NODES)
@pytest.mark.parametrize('region', ['production', 'eu'])
def test_a_current_pipe_drops_its_key_and_names_the_region_it_used(logical_type, kept, region):
    result, converted = _convert(logical_type, {**kept, 'api_key': 'ade-key', 'region': region})

    assert not result.errors
    assert converted == kept
    assert _names_the_region(_messages(result.warnings), region)
    # The key is never named, only that it was dropped and is not read
    assert _tells_the_key_is_not_read(_messages(result.warnings), logical_type) == 1
    assert not any('ade-key' in message for message in _messages(result.warnings))


@pytest.mark.parametrize(('logical_type', 'kept'), _NODES)
def test_a_key_held_in_a_variable_is_dropped_too(logical_type, kept):
    result, converted = _convert(logical_type, {**kept, 'api_key': '${ROCKETRIDE_LANDING_AI_APIKEY}'})

    assert not result.errors
    assert converted == kept
    # No region was stored, so none is named
    assert not any('Landing.ai region' in message for message in _messages(result.warnings))


@pytest.mark.parametrize(('logical_type', 'kept'), _NODES)
def test_an_old_pipe_names_the_region_it_used_too(logical_type, kept):
    # An old profile's dropped keys otherwise go without a word
    stored = {'profile': 'default', 'default': {**kept, 'region': 'eu', 'api_key': 'k'}}
    result, converted = _convert(logical_type, stored)

    assert not result.errors
    assert 'region' not in json.dumps(converted) and 'api_key' not in json.dumps(converted)
    assert _names_the_region(_messages(result.warnings), 'eu')


@pytest.mark.parametrize(('logical_type', 'kept'), _NODES)
def test_an_old_pipe_with_a_key_and_no_region_is_told_its_key_is_not_read(logical_type, kept):
    # An old profile's dropped keys go without a word, and with no stored region none is named:
    # the key's secret rule is the one notice such a pipe gets, and it names nothing of the key
    stored = {'profile': 'default', 'default': {**kept, 'api_key': 'ade-key'}}
    result, converted = _convert(logical_type, stored)

    assert not result.errors
    assert 'api_key' not in json.dumps(converted)
    messages = _messages(result.warnings)
    assert _tells_the_key_is_not_read(messages, logical_type) == 1, messages
    assert not any('ade-key' in message for message in messages)


@pytest.mark.parametrize(('logical_type', 'kept'), _NODES)
def test_a_current_pipe_with_neither_converts_untouched(logical_type, kept):
    result, converted = _convert(logical_type, dict(kept))

    assert not result.errors and not result.warnings
    assert converted == kept
