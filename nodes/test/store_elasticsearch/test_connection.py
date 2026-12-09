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
untouched.

The schema tests resolve THIS tree's definition through the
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

from ai.modules.task.task_credentials import read_when, when_holds

import nodes.store_elasticsearch.IValidator as search_validator
from nodes.store_elasticsearch.constants import CONNECTION_PROFILES
from nodes.store_elasticsearch.IGlobal import IGlobal

from ..framework.discovery import _parse_service_json

NODE = Path(__file__).parent.parent.parent / 'src' / 'nodes' / 'store_elasticsearch'

#: The protocol this tree's definition is resolved under, beside the engine's own elasticsearch.
_TEST_TYPE = 'elasticsearch_connection_test'

#: A key a saved config held, which no warning or error may name.
KEY = 'ZXMtU0FWRUQta2V5LWlkOmVzLVNBVkVELWtleQ=='  # gitleaks:allow (a fixture: an encoded key a saved pipe held)

#: An Elastic Cloud host a saved config named.
HOSTED = 'my-deployment.es.us-east-1.aws.found.io'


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


# =============================================================================
# when: which deployment types ask for a connection
# =============================================================================


@pytest.mark.parametrize(
    'stored, needs',
    [
        ({}, False),
        ({'profile': 'cloud-hosted'}, True),
        ({'profile': 'cloud-serverless', 'index': 'docs'}, True),
        # Saved before the conversion (the config does not resolve): read as stored
        ({'profile': 'cloud-hosted', 'cloud-hosted': {'host': HOSTED, 'apikey': KEY}}, True),
        ({'profile': 'self-managed', 'cloud-hosted': {'host': HOSTED, 'apikey': KEY}}, False),
    ],
    ids=['default', 'hosted', 'serverless', 'hosted-saved', 'leftover-block'],
)
def test_only_an_elastic_cloud_type_asks_for_a_connection(node, stored, needs):
    schema, definition = node
    when = read_when(definition['credentials']['when'], schema)

    assert when_holds(when, 'elasticsearch', stored, schema) is needs


# =============================================================================
# The schema
# =============================================================================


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


class _ConnectionError(Exception):
    """Stands in for the transport's refused connection."""


@pytest.mark.parametrize(
    'error, words',
    [
        (_ConnectionError('Connection refused'), 'Elasticsearch: could not reach Elasticsearch (unreachable): '),
    ],
    ids=['unreachable'],
)
def test_an_elastic_cloud_failure_names_the_connection_never_a_host_or_key(monkeypatch, error, words):
    with pytest.raises(RuntimeError) as raised:
        _begin(monkeypatch, _config('cloud-hosted'), error)

    assert str(raised.value) == words + "check the node's Elasticsearch connection"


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


@pytest.mark.parametrize('index', ['.hidden'])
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
