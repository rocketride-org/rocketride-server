# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
A saved Astra DB pipe converts naming where it sent its requests, never its token, and is never refused (R121).

``store_astra`` reaches the Data API on an ``astra`` connection, which holds
the endpoint, the application token and the collections. A pipe's host type
and endpoint are dropped and the conversion names each (``legacy.warn``), so
the connection is made for that database; a self-hosted Data API is not
refused; the token is dropped. The collection and the score stay as written.
These run the real converter over the node's real schema and definition (the
engine's, read from this tree's services files), on the shapes a pipe was
saved in: the current one (selector and branch blocks), the old profile
blocks, and flat keys.
"""

import json

import pytest
import rocketlib

from ai.modules.task.task_convert import convert_pipeline

#: The token a saved pipe held, which no warning or error may name.
TOKEN = 'AstraCS:SAVED-astra-token'  # gitleaks:allow (a fixture: a token a saved pipe held)

#: An Astra DB endpoint a saved pipe named.
ENDPOINT = 'https://01234567-89ab-cdef-0123-456789abcdef-us-east1.apps.astra.datastax.com'


@pytest.fixture(autouse=True)
def _registered():
    """The engine serves this tree's definition of the node."""
    definition = rocketlib.getServiceDefinition('astra_db')
    assert definition is not None, 'astra_db is not registered with the engine'
    assert {k: v for k, v in definition.get('credentials').items() if k not in ('label', 'description')} == {
        'type': 'astra',
        'properties': ['astra.url', 'astra.applicationToken', 'astra.scopes'],
        'scopes': [{'field': 'collection', 'perCall': True}],
    }, 'the engine reads another tree'


def _convert(config):
    """Convert one component through the engine's schema: ``(result, its config as it stands)``."""
    pipe = {
        'name': 'Test',
        'project_id': 'test',
        'components': [{'id': 'astra_1', 'provider': 'astra_db', 'name': 'Astra DB', 'config': config}],
    }
    result = convert_pipeline(pipe)
    return result, result.pipeline['components'][0]['config']


def _messages(entries):
    return [entry['message'] for entry in entries]


def _no_token_named(result):
    """Neither the converted pipe nor any message holds the saved token."""
    assert TOKEN not in json.dumps(result.pipeline)
    assert not any(TOKEN in message for message in _messages(result.warnings) + _messages(result.errors))


def test_a_cloud_pipe_names_its_endpoint_and_drops_its_token():
    config = {
        'profile': 'cloud',
        'cloud': {'api_endpoint': ENDPOINT, 'application_token': TOKEN},
        'collection': 'docs',
        'score': 0.6,
    }
    result, kept = _convert(config)

    assert not result.errors
    assert kept == {'collection': 'docs', 'score': 0.6}
    messages = _messages(result.warnings)
    assert any(f'reached the Astra DB Data API at {ENDPOINT}:' in m for m in messages)
    assert any('used the Astra DB host type cloud ' in m for m in messages)
    _no_token_named(result)


def test_a_self_hosted_pipe_names_its_server_and_is_never_refused():
    config = {
        'profile': 'local',
        'local': {'api_endpoint': 'http://astra.lan:8181', 'application_token': 'test-token'},
        'collection': 'docs',
    }
    result, kept = _convert(config)

    assert not result.errors
    assert kept == {'collection': 'docs'}
    messages = _messages(result.warnings)
    assert any('reached the Astra DB Data API at http://astra.lan:8181:' in m for m in messages)
    assert any('used the Astra DB host type local ' in m for m in messages)


def test_a_local_pipe_that_kept_the_defaults_is_named_by_its_host_type():
    """It stored no endpoint: the host type says it ran on http://localhost:8080, so nothing is lost."""
    result, kept = _convert({'profile': 'local', 'collection': 'docs'})

    assert not result.errors
    assert kept == {'collection': 'docs'}
    assert any(
        'host type local (local: your own Data API server, at http://localhost:8080' in m
        for m in _messages(result.warnings)
    )


def test_an_old_pipe_with_profile_blocks_and_flat_keys_converts_the_same():
    for config in (
        # The old editor's flat keys, on the default (cloud) profile
        {'api_endpoint': ENDPOINT, 'application_token': TOKEN, 'mode': 'cloud', 'collection': 'docs'},
        # The old format's profile-named block
        {'profile': 'cloud', 'cloud': {'api_endpoint': ENDPOINT, 'application_token': TOKEN}},
    ):
        result, kept = _convert(config)

        assert not result.errors, config
        assert 'api_endpoint' not in json.dumps(kept) and 'application_token' not in json.dumps(kept), config
        assert any(ENDPOINT in m for m in _messages(result.warnings)), config
        _no_token_named(result)


def test_a_named_endpoint_never_carries_credentials_written_into_it():
    result, _ = _convert({'profile': 'local', 'local': {'api_endpoint': f'http://admin:{TOKEN}@astra.lan:8181'}})

    assert not result.errors
    assert any('reached the Astra DB Data API at http://astra.lan:8181:' in m for m in _messages(result.warnings))
    _no_token_named(result)


def test_a_token_left_as_a_variable_is_dropped():
    result, kept = _convert(
        {
            'profile': 'cloud',
            'cloud': {'api_endpoint': ENDPOINT, 'application_token': '${ROCKETRIDE_ASTRA_DB_APPLICATION_TOKEN}'},
        }
    )

    assert not result.errors
    assert 'application_token' not in json.dumps(kept)
    assert 'ROCKETRIDE_ASTRA_DB_APPLICATION_TOKEN' not in json.dumps(kept)


def test_the_notice_names_the_variable_a_pipes_token_may_have_come_from():
    """Entry 4 (a): the variable is named beside the endpoint it went with, so its value reaches the connection."""
    for token in ('${ROCKETRIDE_ASTRA_DB_APPLICATION_TOKEN}', TOKEN):
        result, _ = _convert({'profile': 'cloud', 'cloud': {'api_endpoint': ENDPOINT, 'application_token': token}})

        assert not result.errors
        assert any(
            f'application token for {ENDPOINT} was the variable ROCKETRIDE_ASTRA_DB_APPLICATION_TOKEN' in m
            for m in _messages(result.warnings)
        )
        _no_token_named(result)


def test_a_local_pipe_that_kept_the_defaults_is_not_told_of_the_variable():
    """The local branch's token had no variable, and such a pipe stored no endpoint."""
    result, _ = _convert({'profile': 'local', 'collection': 'docs'})

    assert not any('ROCKETRIDE_ASTRA_DB_APPLICATION_TOKEN' in m for m in _messages(result.warnings))


def test_a_current_pipe_is_left_as_it_is():
    result, kept = _convert({'collection': 'docs', 'score': 0.8})

    assert not result.errors and not result.touched
    assert kept == {'collection': 'docs', 'score': 0.8}
