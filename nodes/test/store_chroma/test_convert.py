# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
A saved Chroma pipe converts naming the server it used, never its key, and is never refused (R121).

``store_chroma`` reaches Chroma on a ``chroma`` connection, which holds the
server's URL, its token and its TLS. A pipe's host type, host, port and Use
TLS switch are dropped and the conversion names each (``legacy.warn``), so
the connection is made for that server; a self-hosted server is not refused;
the API key is dropped without its value ever being named; the tenant and
database are kept, at the root, as the node's scopes. These run the real
converter over the node's real schema and definition (the engine's, read
from this tree's services files), on the shapes a pipe was saved in: the
current one before the conversion (selector and branch blocks), the old
profile blocks, and flat keys.
"""

import json

import pytest
import rocketlib
from rocketlib.config import resolveConfig

from ai.modules.task.task_convert import convert_pipeline

#: The key a saved pipe held, which no warning or error may name.
KEY = 'ck-SAVED-chroma-key'  # gitleaks:allow (a fixture: a key a saved pipe held)


@pytest.fixture(autouse=True)
def _registered():
    """The engine serves this tree's definition of the node."""
    definition = rocketlib.getServiceDefinition('chroma')
    assert definition is not None, 'chroma is not registered with the engine'
    assert {k: v for k, v in definition.get('credentials').items() if k not in ('label', 'description')} == {
        'type': 'chroma',
        'properties': ['chroma.url', 'chroma.apikey', 'chroma.bearerToken', 'chroma.caCertificate', 'chroma.scopes'],
        'scopes': [{'field': 'tenant'}, {'field': 'database'}],
    }, 'the engine reads another tree'


def _convert(config):
    """Convert one component through the engine's schema: ``(result, its config as it stands)``."""
    pipe = {
        'name': 'Test',
        'project_id': 'test',
        'components': [{'id': 'chroma_1', 'provider': 'chroma', 'name': 'Chroma', 'config': config}],
    }
    result = convert_pipeline(pipe)
    return result, result.pipeline['components'][0]['config']


def _messages(entries):
    return [entry['message'] for entry in entries]


def _no_key_named(result):
    """Neither the converted pipe nor any message holds the saved key."""
    assert KEY not in json.dumps(result.pipeline)
    assert not any(KEY in message for message in _messages(result.warnings) + _messages(result.errors))


def test_a_cloud_pipe_names_its_server_keeps_its_tenant_and_database_and_drops_its_key():
    config = {
        'profile': 'cloud',
        'cloud': {
            'host': 'api.trychroma.com',
            'port': 443,
            'apikey': KEY,
            'tenant': 'c0ffee00-0000-4000-8000-000000000001',
            'database': 'docs-db',
            'ssl': True,
        },
        'collection': 'docs',
        'score': 0.6,
    }
    result, kept = _convert(config)

    assert not result.errors
    assert kept == {
        'tenant': 'c0ffee00-0000-4000-8000-000000000001',
        'database': 'docs-db',
        'collection': 'docs',
        'score': 0.6,
    }
    messages = _messages(result.warnings)
    assert any('connected to the Chroma server api.trychroma.com:' in m for m in messages)
    assert any('connected to Chroma on port 443:' in m for m in messages)
    assert any('used the Chroma host type cloud ' in m for m in messages)
    assert any("Use TLS was True: the Chroma connection's URL starts with https://" in m for m in messages)
    _no_key_named(result)


def test_a_cloud_pipe_over_plain_http_names_its_tls_switch():
    """A self-hosted server reached over plain HTTP with a token: the connection's URL is http://."""
    result, kept = _convert(
        {'profile': 'cloud', 'cloud': {'host': 'chroma.lan', 'port': 8000, 'apikey': KEY, 'ssl': False}}
    )

    assert not result.errors
    assert 'ssl' not in json.dumps(kept)
    assert any('Use TLS was False' in m for m in _messages(result.warnings))
    _no_key_named(result)


def test_a_self_hosted_pipe_names_its_server_and_is_never_refused():
    config = {'profile': 'local', 'local': {'host': 'chroma.lan', 'port': 8001}, 'collection': 'docs'}
    result, kept = _convert(config)

    assert not result.errors
    assert kept == {'collection': 'docs'}
    messages = _messages(result.warnings)
    assert any('connected to the Chroma server chroma.lan:' in m for m in messages)
    assert any('connected to Chroma on port 8001:' in m for m in messages)
    assert any('used the Chroma host type local ' in m for m in messages)


def test_a_local_pipe_that_kept_the_defaults_is_named_by_its_host_type():
    """It stored no host: the host type says it ran on localhost:8000, so nothing is lost."""
    result, kept = _convert({'profile': 'local', 'collection': 'docs'})

    assert not result.errors
    assert kept == {'collection': 'docs'}
    assert any(
        'host type local (local: your own server, at http://localhost:8000' in m for m in _messages(result.warnings)
    )


def test_a_pipe_that_named_no_tenant_or_database_takes_the_defaults():
    """An empty tenant or database meant chromadb's defaults before; the node's defaults are the same two names."""
    result, kept = _convert({'profile': 'cloud', 'cloud': {'host': 'chroma.lan', 'tenant': '', 'database': ''}})

    assert not result.errors
    assert 'tenant' not in kept and 'database' not in kept
    resolved = resolveConfig(rocketlib.getServiceSchema('chroma'), kept)
    assert (resolved['tenant'], resolved['database']) == ('default_tenant', 'default_database')


def test_an_old_pipe_with_profile_blocks_and_flat_keys_converts_the_same():
    for config in (
        # The old editor's flat keys
        {'host': 'https://chroma.example.com', 'port': 8443, 'apikey': KEY, 'mode': 'cloud'},
        # The old format's profile-named block
        {'profile': 'cloud', 'cloud': {'host': 'chroma.example.com', 'apikey': KEY}},
    ):
        result, kept = _convert(config)

        assert not result.errors, config
        assert not {'host', 'port', 'apikey', 'ssl', 'profile'} & set(kept), config
        assert any('chroma.example.com' in m for m in _messages(result.warnings)), config
        _no_key_named(result)


def test_a_named_server_never_carries_credentials_written_into_it():
    result, _ = _convert({'profile': 'local', 'local': {'host': f'http://admin:{KEY}@chroma.lan:8000'}})

    assert not result.errors
    assert any('connected to the Chroma server http://chroma.lan:8000:' in m for m in _messages(result.warnings))
    _no_key_named(result)


def test_a_key_left_as_a_variable_is_dropped():
    result, kept = _convert(
        {'profile': 'cloud', 'cloud': {'host': 'api.trychroma.com', 'apikey': '${ROCKETRIDE_CHROMA_APIKEY}'}}
    )

    assert not result.errors
    assert 'apikey' not in json.dumps(kept)


#: The notice that names the variable (R121 entry 4, option (a)), as it reads for a server.
VARIABLE_NOTICE = (
    "if this pipe's key for {} was the variable ROCKETRIDE_CHROMA_APIKEY, give its value to that Chroma "
    'connection: the pipe no longer reads the variable'
)


def test_the_variable_the_key_may_have_come_from_is_named_by_the_server_never_by_the_key():
    """Entry 4 (a): the notice hangs on the host, so a key stored as is is never echoed while the variable is named."""
    for apikey in ('${ROCKETRIDE_CHROMA_APIKEY}', KEY):
        result, _ = _convert({'profile': 'cloud', 'cloud': {'host': 'api.trychroma.com', 'apikey': apikey}})

        assert not result.errors
        messages = _messages(result.warnings)
        assert VARIABLE_NOTICE.format('api.trychroma.com') in messages
        assert any('key for its cloud Chroma server was the variable ROCKETRIDE_CHROMA_APIKEY' in m for m in messages)
        _no_key_named(result)


def test_a_local_pipe_that_stored_no_host_is_named_by_its_host_type():
    result, _ = _convert({'profile': 'local', 'collection': 'docs'})

    assert not result.errors
    assert any(
        "if this pipe's key for its local Chroma server was the variable ROCKETRIDE_CHROMA_APIKEY" in m
        for m in _messages(result.warnings)
    )


def test_a_current_pipe_is_left_as_it_is():
    result, kept = _convert({'tenant': 't1', 'database': 'db1', 'collection': 'docs', 'score': 0.8})

    assert not result.errors and not result.touched
    assert kept == {'tenant': 't1', 'database': 'db1', 'collection': 'docs', 'score': 0.8}
