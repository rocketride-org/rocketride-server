# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The two Elastic Cloud deployment types reach their cluster on a connection; a self-managed cluster takes none.

services.elasticsearch.json declares an ``elasticsearch`` credential with
``when: {"profile": ["cloud-hosted", "cloud-serverless"]}``: in those two
deployment types the node holds no host, port or key, and ``IGlobal`` builds
its client from ``self.server.credentials('elasticsearch')``; a self-managed cluster is
reached at the node's own host and port with no key, exactly as before, and
the node asks for no connection. OpenSearch (its own registration) is
untouched. A pipe saved with an Elastic Cloud type converts: its host, port
and key are dropped by their qualified names, the host and port named so the
connection is made for that deployment, the key never named.

The schema and conversion tests resolve THIS tree's definition through the
engine as a custom service (its ``credentials`` block left out: the schema
does not depend on it), so they hold whichever tree the engine serves; the
declaration tests read the file itself.
"""

import json
import re
import sys
import types
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from rocketlib import IJson, getServiceDefinitions
from rocketlib.config import ConfigError, resolveConfig

from ai.modules.task.task_convert import convert_pipeline
from ai.modules.task.task_credentials import read_when, when_holds

import nodes.store_elasticsearch.IValidator as search_validator
from nodes.store_elasticsearch.constants import CONNECTION_PROFILES
from nodes.store_elasticsearch.IGlobal import IGlobal

from ..framework.discovery import _parse_service_json

NODE = Path(__file__).parent.parent.parent / 'src' / 'nodes' / 'store_elasticsearch'

#: The protocol this tree's definition is resolved under, beside the engine's own elasticsearch.
_TEST_TYPE = 'elasticsearch_connection_test'

#: The key a saved pipe held, which no warning, error or converted pipe may name.
KEY = 'ZXMtU0FWRUQta2V5LWlkOmVzLVNBVkVELWtleQ=='  # gitleaks:allow (a fixture: an encoded key a saved pipe held)

#: The Elastic Cloud hosts saved pipes named.
HOSTED = 'my-deployment.es.us-east-1.aws.found.io'
SERVERLESS = 'my-project.es.eu-west-1.aws.elastic.cloud'


def _service(name: str = 'services.elasticsearch.json') -> dict:
    """A services file of the node, read as the node test framework reads it: its comments dropped."""
    service = _parse_service_json(str(NODE / name))
    assert service is not None, f'store_elasticsearch/{name} does not parse'
    return service


@pytest.fixture(scope='module')
def node():
    """``(resolved schema, definition)`` of this tree's Elasticsearch service, resolved by the engine."""
    definition = _service()
    custom = {key: value for key, value in definition.items() if key not in ('icon', 'credentials')}
    custom['protocol'] = f'{_TEST_TYPE}://'
    try:
        listed = IJson.toDict(getServiceDefinitions([custom], True))
    except Exception as error:  # registered by an earlier module in this process
        if 'already registered' not in str(error):
            raise
        listed = IJson.toDict(getServiceDefinitions([], True))
    entry = listed['services'][_TEST_TYPE]
    schema = {key: entry[key] for key in ('properties', 'params', 'capabilities') if key in entry}
    return schema, definition


# =============================================================================
# The declaration
# =============================================================================


def test_the_two_elastic_cloud_types_declare_an_elasticsearch_connection():
    service = _service()

    assert {k: v for k, v in service['credentials'].items() if k not in ('label', 'description')} == {
        'type': 'elasticsearch',
        'when': {'profile': ['cloud-hosted', 'cloud-serverless']},
        'properties': ['elasticsearch.url', 'elasticsearch.apikey'],
    }
    # The node's code decides by the same two
    assert tuple(service['credentials']['when']['profile']) == CONNECTION_PROFILES


def test_opensearch_declares_no_connection():
    assert 'credentials' not in _service('services.opensearch.json')


def _branches(service: dict) -> dict:
    (selector,) = [p for p in service['properties'] if isinstance(p, dict) and p.get('name') == 'profile']
    return {name: branch['properties'] for name, branch in selector['enum'].items()}


def test_the_elastic_cloud_types_hold_no_host_port_or_key_and_self_managed_keeps_its_own():
    service = _service()
    branches = _branches(service)

    assert set(branches) == {'self-managed', 'cloud-hosted', 'cloud-serverless'}
    assert branches['self-managed'][:2] == ['elasticsearch.local.host', 'elasticsearch.local.port']
    for name in CONNECTION_PROFILES:
        assert not [p for p in branches[name] if re.search(r'host|port|apikey', str(p))], name
        # Everything else the deployment type configured, it still does
        assert branches[name] == branches['self-managed'][2:]
    definitions = service['propertyDefinitions']
    # The only key defined is the connection's form field, a secret
    form = set(service['credentials']['properties'])
    assert not [name for name in definitions if name not in form and ('cloud' in name or name.endswith('apikey'))]
    assert definitions['elasticsearch.apikey']['secret'] is True
    assert 'ROCKETRIDE_ELASTICSEARCH_APIKEY' not in json.dumps([service['properties'], definitions])


def test_the_tile_names_no_host():
    tile = ' '.join(_service()['tile'])

    assert 'host' not in tile and 'port' not in tile
    assert '${parameters.elasticsearch.profile}' in tile


def test_the_test_runs_self_managed_only():
    test = _service()['test']

    assert test['profiles'] == ['self-managed']
    assert 'connection' not in test


def test_the_cloud_host_port_and_key_are_dropped_by_qualified_name_and_named():
    legacy = _service()['legacy']
    dropped = set(legacy['dropped'])

    qualified = {f'{profile}.{key}' for profile in CONNECTION_PROFILES for key in ('host', 'port', 'apikey')}
    assert qualified <= dropped
    # Bare names would drop a self-managed cluster's host and port too
    assert not {'host', 'port', 'apikey'} & dropped
    assert {'index_label', 'provider', 'store_enabled', 'type', 'vstore_label'} <= dropped
    assert 'refuse' not in legacy
    assert set(legacy['profiles']) == {'self-managed', 'cloud-hosted', 'cloud-serverless'}

    rules = legacy['warn']
    assert [rule['key'] for rule in rules] == [
        'cloud-hosted.host',
        'cloud-hosted.port',
        'cloud-serverless.host',
        'cloud-serverless.port',
        'apikey',
        'cloud-hosted.host',
        'cloud-serverless.host',
    ]
    # The key's rule is a secret's: a fixed message that names nothing of it
    (secret,) = [rule for rule in rules if rule.get('secret')]
    assert secret['key'] == 'apikey' and '{value}' not in secret['message']
    # No rule reads the self-managed branch, so a self-managed pipe is never named
    assert not [rule for rule in rules if rule['key'].startswith('self-managed')]


# =============================================================================
# when: which deployment types ask for a connection
# =============================================================================


@pytest.mark.parametrize(
    'stored, needs',
    [
        ({}, False),
        ({'profile': 'self-managed'}, False),
        ({'profile': 'self-managed', 'self-managed': {'host': 'es.internal', 'port': 9200}}, False),
        ({'profile': 'cloud-hosted'}, True),
        ({'profile': 'cloud-serverless', 'index': 'docs'}, True),
        # Saved before the conversion (the config does not resolve): read as stored
        ({'profile': 'cloud-hosted', 'cloud-hosted': {'host': HOSTED, 'apikey': KEY}}, True),
        ({'profile': 'self-managed', 'cloud-hosted': {'host': HOSTED, 'apikey': KEY}}, False),
    ],
    ids=['default', 'self-managed', 'self-managed-host', 'hosted', 'serverless', 'hosted-saved', 'leftover-block'],
)
def test_only_an_elastic_cloud_type_asks_for_a_connection(node, stored, needs):
    schema, definition = node
    when = read_when(definition['credentials']['when'], schema)

    assert when_holds(when, 'elasticsearch', stored, schema) is needs


# =============================================================================
# The schema
# =============================================================================


def test_a_self_managed_config_resolves_as_before(node):
    schema, _ = node

    config = resolveConfig(schema, {}).to_dict()

    assert (config['profile'], config['host'], config['port']) == ('self-managed', 'localhost', 9200)
    assert 'apikey' not in config


@pytest.mark.parametrize('profile', CONNECTION_PROFILES)
def test_an_elastic_cloud_config_resolves_with_no_host_port_or_key(node, profile):
    schema, _ = node

    config = resolveConfig(schema, {'profile': profile, 'index': 'docs'}).to_dict()

    assert config['profile'] == profile and config['index'] == 'docs'
    assert not {'host', 'port', 'apikey'} & set(config)


@pytest.mark.parametrize('key', ['host', 'port', 'apikey'])
def test_an_elastic_cloud_config_that_still_holds_a_host_port_or_key_does_not_resolve(node, key):
    schema, _ = node

    with pytest.raises(ConfigError, match=key):
        resolveConfig(schema, {'profile': 'cloud-hosted', 'cloud-hosted': {key: 'x'}})


# =============================================================================
# Saved pipes
# =============================================================================


def _convert(node, config):
    """Convert one component through this tree's schema: ``(result, its config as it stands)``."""
    schema, definition = node
    pipe = {
        'name': 'Test',
        'project_id': 'test',
        'components': [{'id': 'es_1', 'provider': 'elasticsearch', 'name': 'Elasticsearch', 'config': config}],
    }
    result = convert_pipeline(
        pipe, lambda provider: (schema, definition) if provider == 'elasticsearch' else (None, None)
    )
    return result, result.pipeline['components'][0]['config']


def _messages(entries):
    return [entry['message'] for entry in entries]


def _no_key_named(result):
    assert KEY not in json.dumps(result.pipeline)
    assert not any(KEY in message for message in _messages(result.warnings) + _messages(result.errors))


def test_a_hosted_pipe_drops_its_host_port_and_key_naming_the_host_and_port(node):
    config = {
        'profile': 'cloud-hosted',
        'cloud-hosted': {'host': HOSTED, 'port': 9243, 'apikey': KEY},
        'index': 'docs',
        'mode': 'index',
    }

    result, kept = _convert(node, config)

    assert result.errors == []
    assert kept == {'profile': 'cloud-hosted', 'cloud-hosted': {}, 'index': 'docs', 'mode': 'index'}
    messages = ' '.join(_messages(result.warnings))
    assert f'Elastic Cloud Hosted deployment was {HOSTED}' in messages
    assert 'on port 9243' in messages
    assert "this pipe's Elastic Cloud API key was removed" in messages
    assert 'ROCKETRIDE_ELASTICSEARCH_APIKEY' in messages
    _no_key_named(result)


def test_a_hosted_pipe_on_the_default_port_is_told_its_port(node):
    """The 9243 default was never written: the host's notice names it, or the connection's URL goes to 443."""
    result, kept = _convert(node, {'profile': 'cloud-hosted', 'cloud-hosted': {'host': HOSTED, 'apikey': KEY}})

    assert result.errors == [] and kept == {'profile': 'cloud-hosted', 'cloud-hosted': {}}
    (host,) = [m for m in _messages(result.warnings) if 'deployment was' in m]
    assert HOSTED in host and '9243' in host
    _no_key_named(result)


def test_a_serverless_pipe_drops_its_host_and_key_naming_the_host(node):
    result, kept = _convert(
        node, {'profile': 'cloud-serverless', 'cloud-serverless': {'host': f'https://{SERVERLESS}', 'apikey': KEY}}
    )

    assert result.errors == [] and kept == {'profile': 'cloud-serverless', 'cloud-serverless': {}}
    messages = ' '.join(_messages(result.warnings))
    assert f'Elastic Cloud Serverless project was https://{SERVERLESS}' in messages
    assert "this pipe's Elastic Cloud API key was removed" in messages
    _no_key_named(result)


def test_a_key_from_the_variable_is_dropped_and_the_variable_named(node):
    stored = {
        'profile': 'cloud-hosted',
        'cloud-hosted': {'host': HOSTED, 'apikey': '${ROCKETRIDE_ELASTICSEARCH_APIKEY}'},
    }

    result, kept = _convert(node, stored)

    assert result.errors == [] and kept == {'profile': 'cloud-hosted', 'cloud-hosted': {}}
    messages = _messages(result.warnings)
    assert any(f'API key for {HOSTED} was the variable ROCKETRIDE_ELASTICSEARCH_APIKEY' in m for m in messages)
    assert any('Elastic Cloud API key was removed' in m for m in messages)


def test_an_old_shape_hosted_pipe_converts_dropping_its_host_port_and_key(node):
    """A profile block as the old format stored it (store_mode before its rename): the key goes unnamed."""
    old = {
        'profile': 'cloud-hosted',
        'cloud-hosted': {'host': HOSTED, 'port': 9243, 'apikey': KEY, 'index': 'legacy-docs', 'store_mode': False},
    }

    result, kept = _convert(node, old)

    assert result.errors == []
    assert kept == {'profile': 'cloud-hosted', 'index': 'legacy-docs', 'mode': 'index'}
    messages = _messages(result.warnings)
    assert any(f'deployment was {HOSTED}' in m for m in messages)
    assert any('on port 9243' in m for m in messages)
    assert any('Elastic Cloud API key was removed' in m for m in messages)
    _no_key_named(result)


@pytest.mark.parametrize(
    'config',
    [
        {},
        {'profile': 'self-managed', 'index': 'docs'},
        {'profile': 'self-managed', 'self-managed': {'host': 'es.internal', 'port': 9201}},
    ],
    ids=['default', 'index', 'own-host'],
)
def test_a_self_managed_pipe_is_untouched_and_never_named(node, config):
    result, kept = _convert(node, config)

    assert result.errors == [] and result.warnings == []
    assert kept == config


def test_a_self_managed_pipe_keeps_its_host_and_loses_a_leftover_cloud_block(node):
    """A cloud block left by an earlier selection is never read; its host, port and key go all the same."""
    config = {
        'profile': 'self-managed',
        'self-managed': {'host': 'es.internal', 'port': 9201},
        'cloud-hosted': {'host': HOSTED, 'apikey': KEY},
    }

    result, kept = _convert(node, config)

    assert result.errors == []
    assert kept == {
        'profile': 'self-managed',
        'self-managed': {'host': 'es.internal', 'port': 9201},
        'cloud-hosted': {},
    }
    # The key is in no block that takes effect: removed with the converter's own words, never named
    assert not any('API key was removed' in m for m in _messages(result.warnings))
    _no_key_named(result)


def test_an_old_shape_self_managed_pipe_keeps_its_host_and_port(node):
    old = {
        'profile': 'self-managed',
        'self-managed': {'host': 'es.internal', 'port': 9201, 'index': 'rocketride', 'store_mode': False},
    }

    result, kept = _convert(node, old)

    assert result.errors == []
    # The default deployment type is not written
    assert kept.get('profile', 'self-managed') == 'self-managed'
    assert kept['self-managed']['host'] == 'es.internal' and kept['self-managed']['port'] == 9201
    assert not any('Elastic Cloud' in m for m in _messages(result.warnings))


# =============================================================================
# The start
# =============================================================================


class _Global(IGlobal):
    """The node's IGlobal with ``server`` settable: the engine's base makes it a read-only property."""

    server = None


def _begin(monkeypatch, config, error=None):
    """
    Start the Elasticsearch backend on ``config`` with the store stood in.

    Returns:
        ``(glb, Store)``: the IGlobal (its ``server`` a mock) and the stand-in store class.
    """
    stub = types.ModuleType('nodes.store_elasticsearch.elasticsearch_store')
    stub.Store = MagicMock()
    if error is not None:
        stub.Store.return_value.client.options.return_value.info.side_effect = error
    monkeypatch.setitem(sys.modules, 'nodes.store_elasticsearch.elasticsearch_store', stub)
    glb = _Global.__new__(_Global)
    # The config the node reads is the one handed in; its provider is the registration's
    glb.glb = SimpleNamespace(logicalType='elasticsearch', connConfig={})
    glb.IEndpoint = MagicMock()
    glb.server = MagicMock()
    glb._begin_elasticsearch(config, {'bag': 1})
    return glb, stub.Store


def _config(profile, **more):
    """A resolved config as the node reads it: the active branch flattened, the defaults in."""
    config = {'profile': profile, 'index': 'docs', 'mode': 'vstore', 'score': 0.5, 'search': False}
    if profile == 'self-managed':
        config.update(host='localhost', port=9200)
    config.update(more)
    return config


@pytest.mark.parametrize('profile', CONNECTION_PROFILES)
def test_an_elastic_cloud_type_opens_its_store_on_the_nodes_connection(monkeypatch, profile):
    glb, Store = _begin(monkeypatch, _config(profile))

    glb.server.credentials.assert_called_once_with('elasticsearch')
    Store.assert_called_once_with('elasticsearch', _config(profile), {'bag': 1}, glb.server.credentials.return_value)
    assert glb.store is Store.return_value


def test_the_cloud_client_is_built_from_the_connections_url_and_key():
    """The URL is the host it sends to, and the key rides as Elastic Cloud takes it: Authorization ApiKey."""
    # The driver's own requirement, which the engine installs for a run and a test environment may lack
    pytest.importorskip('elasticsearch')

    from rocketlib.testing.credentials import Credential

    from nodes.store_elasticsearch.elasticsearch_store import connection_client

    creds = Credential(
        {
            'type': 'elasticsearch',
            'fields': {'url': 'https://my-deployment.es.eu-west-1.aws.found.io:9243/', 'apikey': 'the-key'},
        }
    )
    with pytest.MonkeyPatch.context() as monkeypatch:
        built = MagicMock(name='Elasticsearch')
        monkeypatch.setattr('nodes.store_elasticsearch.elasticsearch_store.Elasticsearch', built)

        connection_client(creds)

    host = built.call_args.args[0][0]
    assert (host['scheme'], host['host'], host['port']) == ('https', 'my-deployment.es.eu-west-1.aws.found.io', 9243)
    assert built.call_args.kwargs['headers'] == {'authorization': 'ApiKey the-key'}


def test_a_self_managed_cluster_asks_for_no_connection(monkeypatch):
    glb, Store = _begin(monkeypatch, _config('self-managed'))

    glb.server.credentials.assert_not_called()
    Store.assert_called_once_with('elasticsearch', _config('self-managed'), {'bag': 1}, None)


class _AuthenticationException(Exception):
    """Stands in for elasticsearch-py's 401."""

    status_code = 401


class _ConnectionError(Exception):
    """Stands in for the transport's refused connection."""


class _HttpHeaders(dict):
    """elastic-transport's response headers: read case-insensitively."""

    def get(self, name, default=None):
        return super().get(name.lower(), default)


class _ApiError(Exception):
    """Stands in for elasticsearch-py's ApiError: the answer's headers in ``meta``, its parsed body in ``body``."""

    def __init__(self, status, headers, body):
        super().__init__(f'ApiError({status})')
        self.meta = SimpleNamespace(status=status, headers=_HttpHeaders({k.lower(): v for k, v in headers.items()}))
        self.body = body

    @property
    def status_code(self):
        return self.meta.status


def test_a_clusters_own_403_lets_the_start_go_on(monkeypatch):
    """A key scoped to an index gets a 403 on the root: the cluster is there, so the start goes on."""
    error = _ApiError(403, {'X-Elastic-Product': 'Elasticsearch'}, {'error': {'type': 'security_exception'}})

    glb, Store = _begin(monkeypatch, _config('cloud-serverless'), error)

    assert glb.store is Store.return_value


@pytest.mark.parametrize(
    'error, words',
    [
        (_AuthenticationException('401'), 'Elasticsearch: Elasticsearch refused the key: '),
        (_ConnectionError('Connection refused'), 'Elasticsearch: could not reach Elasticsearch (unreachable): '),
    ],
    ids=['401', 'unreachable'],
)
def test_an_elastic_cloud_failure_names_the_connection_never_a_host_or_key(monkeypatch, error, words):
    with pytest.raises(RuntimeError) as raised:
        _begin(monkeypatch, _config('cloud-hosted'), error)

    assert str(raised.value) == words + "check the node's Elasticsearch connection"


def test_a_self_managed_failure_still_names_the_host_and_port(monkeypatch):
    """A self-managed node's own sentences, unchanged."""
    with pytest.raises(RuntimeError) as raised:
        _begin(monkeypatch, _config('self-managed'), _ConnectionError('Connection refused'))

    assert str(raised.value) == (
        "Elasticsearch: could not reach Elasticsearch (unreachable): check the node's Host and Port"
    )


# =============================================================================
# The save
# =============================================================================


@pytest.fixture
def warnings(monkeypatch):
    """The validator's warnings."""
    captured = []
    monkeypatch.setattr(search_validator, 'warning', captured.append)
    return captured


def test_an_elastic_cloud_save_checks_no_port(warnings):
    search_validator.check_elasticsearch({'index': 'docs'}, on_connection=True)

    assert warnings == []


@pytest.mark.parametrize('index', ['.hidden', '_internal', '-dash'])
def test_an_elastic_cloud_index_must_start_with_a_letter_or_digit(warnings, index):
    search_validator.check_elasticsearch({'index': index}, on_connection=True)

    assert warnings == [
        'Index name must start with a lowercase letter or a digit on Elastic Cloud: '
        "Elasticsearch refuses a name starting with '_' or '-', and reserves a leading '.' for "
        'its own hidden and system indices'
    ]


def test_a_self_managed_index_may_still_start_with_a_dot(warnings):
    search_validator.check_elasticsearch({'index': '.hidden', 'port': 9200})

    assert warnings == []


def test_the_node_reads_its_elastic_cloud_key_from_the_connection_alone():
    """The cloud key comes from the fetched connection: never from the node's config or the environment."""
    source = '\n'.join(path.read_text(encoding='utf-8') for path in sorted(NODE.glob('*.py')))

    for read in (
        # the node's own config, which an Elastic Cloud deployment's key never lived in
        r"""config\s*\[\s*['"]apikey['"]""",
        r"""config\.get\(\s*['"]apikey['"]""",
        r'api_key\s*=',
        r'os\.environ|getenv|ROCKETRIDE_ELASTICSEARCH',
    ):
        assert not re.search(read, source), read
    # What it does read it from
    assert re.search(r"creds\.fields\[['\"]apikey['\"]\]", source)
