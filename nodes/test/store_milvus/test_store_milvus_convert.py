# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
A saved Milvus pipe converts naming the server it used, never its key, and is never refused (E4).

``store_milvus`` reaches Milvus on a ``milvus`` connection, which holds the
server's URL and key. A pipe's host type, host and port are dropped and the
conversion names each (``legacy.warn``), so the connection is made for that
server; a self-hosted server is not refused; the API key is dropped without
a word. These run the real converter over the node's real schema and
definition (the engine's, read from this tree's services files), on the
shapes a pipe was saved in: the current one (selector and branch blocks),
the old profile blocks, and flat keys.
"""

import json

import pytest
import rocketlib

from ai.modules.task.task_convert import convert_pipeline

#: The key a saved pipe held, which no warning or error may name.
KEY = 'sk-SAVED-milvus-key'  # gitleaks:allow (a fixture: a key a saved pipe held)


@pytest.fixture(autouse=True)
def _registered():
    """The engine serves this tree's definition of the node."""
    definition = rocketlib.getServiceDefinition('milvus')
    assert definition is not None, 'milvus is not registered with the engine'
    assert {k: v for k, v in definition.get('credentials').items() if k not in ('label', 'description')} == {
        'type': 'milvus',
        'properties': ['milvus.url', 'milvus.apikey', 'milvus.caCertificate'],
    }, 'the engine reads another tree'


def _convert(config):
    """Convert one component through the engine's schema: ``(result, its config as it stands)``."""
    pipe = {
        'name': 'Test',
        'project_id': 'test',
        'components': [{'id': 'milvus_1', 'provider': 'milvus', 'name': 'Milvus', 'config': config}],
    }
    result = convert_pipeline(pipe)
    return result, result.pipeline['components'][0]['config']


def _messages(entries):
    return [entry['message'] for entry in entries]


def _no_key_named(result):
    """Neither the converted pipe nor any message holds the saved key."""
    assert KEY not in json.dumps(result.pipeline)
    assert not any(KEY in message for message in _messages(result.warnings) + _messages(result.errors))


def test_a_cloud_pipe_names_its_zilliz_server_and_drops_its_key():
    config = {
        'profile': 'cloud',
        'cloud': {'host': 'in03-abc.serverless.gcp-us-west1.cloud.zilliz.com', 'port': 443, 'apikey': KEY},
        'collection': 'docs',
        'score': 0.6,
    }
    result, kept = _convert(config)

    assert not result.errors
    assert kept == {'collection': 'docs', 'score': 0.6}
    messages = _messages(result.warnings)
    assert any(
        'connected to the Milvus server in03-abc.serverless.gcp-us-west1.cloud.zilliz.com:' in m for m in messages
    )
    assert any('connected to Milvus on port 443:' in m for m in messages)
    assert any('used the Milvus host type cloud ' in m for m in messages)
    _no_key_named(result)


def test_a_self_hosted_pipe_names_its_server_and_is_never_refused():
    config = {'profile': 'local', 'local': {'host': 'milvus.lan', 'port': 19531}, 'collection': 'docs'}
    result, kept = _convert(config)

    assert not result.errors
    assert kept == {'collection': 'docs'}
    messages = _messages(result.warnings)
    assert any('connected to the Milvus server milvus.lan:' in m for m in messages)
    assert any('connected to Milvus on port 19531:' in m for m in messages)
    assert any('used the Milvus host type local ' in m for m in messages)


def test_a_local_pipe_that_kept_the_defaults_is_named_by_its_host_type():
    """It stored no host: the host type says it ran on localhost:19530, so nothing is lost."""
    result, kept = _convert({'profile': 'local', 'collection': 'docs'})

    assert not result.errors
    assert kept == {'collection': 'docs'}
    assert any('host type local (local: your own server, at localhost:19530' in m for m in _messages(result.warnings))


def test_an_old_pipe_with_profile_blocks_and_flat_keys_converts_the_same():
    for config in (
        # The old editor's flat keys, on the default (cloud) profile
        {
            'host': 'https://in01-x.aws-us-west-2.vectordb.zillizcloud.com',
            'port': 19538,
            'apikey': KEY,
            'mode': 'cloud',
        },
        # The old format's profile-named block
        {'profile': 'cloud', 'cloud': {'host': 'in01-x.aws-us-west-2.vectordb.zillizcloud.com', 'apikey': KEY}},
    ):
        result, kept = _convert(config)

        assert not result.errors, config
        assert 'host' not in kept and 'port' not in kept and 'apikey' not in kept, config
        assert any('in01-x.aws-us-west-2.vectordb.zillizcloud.com' in m for m in _messages(result.warnings)), config
        _no_key_named(result)


def test_a_named_server_never_carries_credentials_written_into_it():
    result, _ = _convert({'profile': 'local', 'local': {'host': f'http://root:{KEY}@milvus.lan:19530'}})

    assert not result.errors
    assert any('connected to the Milvus server http://milvus.lan:19530:' in m for m in _messages(result.warnings))
    _no_key_named(result)


def test_a_key_left_as_a_variable_is_dropped_unnamed():
    result, kept = _convert(
        {'profile': 'cloud', 'cloud': {'host': 'x.zillizcloud.com', 'apikey': '${ROCKETRIDE_MILVUS_APIKEY}'}}
    )

    assert not result.errors
    assert 'apikey' not in json.dumps(kept)
    assert not any('ROCKETRIDE_MILVUS_APIKEY' in m for m in _messages(result.warnings))


def test_a_current_pipe_is_left_as_it_is():
    result, kept = _convert({'collection': 'docs', 'score': 0.8})

    assert not result.errors and not result.touched
    assert kept == {'collection': 'docs', 'score': 0.8}
