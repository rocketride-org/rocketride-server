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
the node asks for no connection. OpenSearch (its own registration) declares
its own connection, for its "basic" authentication only
(test_opensearch_connection.py).

The schema tests resolve THIS tree's definition through the
engine as a custom service (its ``credentials`` block left out: the schema
does not depend on it), so they hold whichever tree the engine serves; the
declaration tests read the file itself.
"""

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
        'properties': ['elasticsearch.url', 'elasticsearch.caCertificate', 'elasticsearch.apikey'],
    }
    # The node's code decides by the same two
    assert tuple(service['credentials']['when']['profile']) == CONNECTION_PROFILES


def test_opensearch_declares_its_connection_for_basic_authentication_only():
    """OpenSearch's own connection (test_opensearch_connection.py) is asked for only when its auth signs in."""
    block = _service('services.opensearch.json')['credentials']
    assert {k: v for k, v in block.items() if k not in ('label', 'description')} == {
        'type': 'opensearch',
        'when': {'auth': ['basic']},
        'properties': [
            'opensearch_connection.url',
            'opensearch_connection.username',
            'opensearch_connection.password',
            'opensearch_connection.caCertificate',
        ],
    }


# =============================================================================
# when: which deployment types ask for a connection
# =============================================================================


@pytest.mark.parametrize(
    'stored, needs',
    [
        ({}, False),
        ({'profile': 'cloud-hosted'}, True),
        # Saved before the conversion (the config does not resolve): read as stored
        ({'profile': 'self-managed', 'cloud-hosted': {'host': HOSTED, 'apikey': KEY}}, False),
    ],
    ids=['default', 'hosted', 'leftover-block'],
)
def test_only_an_elastic_cloud_type_asks_for_a_connection(node, stored, needs):
    schema, definition = node
    when = read_when(definition['credentials']['when'], schema)

    assert when_holds(when, 'elasticsearch', stored, schema) is needs


# =============================================================================
# The schema
# =============================================================================


@pytest.mark.parametrize('key', ['apikey'])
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


def _begin(monkeypatch, config, error=None, stub=None, fields=None):
    """
    Start the Elasticsearch backend on ``config`` with the store stood in.

    Args:
        monkeypatch: The test's monkeypatch.
        config: The resolved config.
        error: What the store's first call raises, if anything.
        stub: The stand-in store module to start on; a new one when None.
        fields: The Elasticsearch connection's fields the server hands over; a mock connection when None.

    Returns:
        ``(glb, Store)``: the IGlobal (its ``server`` a mock) and the stand-in store class.
    """
    if stub is None:
        stub = _store_stub(monkeypatch)
    if error is not None:
        stub.Store.return_value.client.options.return_value.info.side_effect = error
    glb = _Global.__new__(_Global)
    # The config the node reads is the one handed in; its provider is the registration's
    glb.glb = SimpleNamespace(logicalType='rocketride.elasticsearch', connConfig={})
    glb.IEndpoint = MagicMock()
    glb.server = MagicMock()
    if fields is not None:
        glb.server.credentials.return_value = SimpleNamespace(type='elasticsearch', fields=fields)
    glb._begin_elasticsearch(config, {'bag': 1})
    return glb, stub.Store


def _store_stub(monkeypatch):
    """A stand-in for the store's module, installed where the node imports it."""
    stub = types.ModuleType('nodes.store_elasticsearch.elasticsearch_store')
    stub.Store = MagicMock()
    monkeypatch.setitem(sys.modules, 'nodes.store_elasticsearch.elasticsearch_store', stub)
    return stub


def _config(profile, **more):
    """A resolved config as the node reads it: the active branch flattened, the defaults in."""
    config = {'profile': profile, 'index': 'docs', 'mode': 'vstore', 'score': 0.5, 'search': False}
    if profile == 'self-managed':
        config.update(host='localhost', port=9200)
    config.update(more)
    return config


@pytest.mark.parametrize('profile', CONNECTION_PROFILES[:1])
def test_an_elastic_cloud_type_opens_its_store_on_the_nodes_connection(monkeypatch, profile):
    glb, Store = _begin(monkeypatch, _config(profile))

    glb.server.credentials.assert_called_once_with('elasticsearch')
    Store.assert_called_once_with(
        'rocketride.elasticsearch', _config(profile), {'bag': 1}, glb.server.credentials.return_value
    )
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


def test_the_cloud_client_trusts_the_connections_ca_beside_the_usual_roots_and_is_built_as_before_without_one():
    """A connection's CA reaches the client's context beside certifi's roots; with none, no context is given."""
    pytest.importorskip('elasticsearch')

    from rocketlib.testing.credentials import Credential

    from nodes.store_elasticsearch.elasticsearch_store import connection_client, connection_context

    from .._operator_ca import common_names, private_ca

    ca = private_ca('Elasticsearch connection test CA')
    fields = {'url': 'https://my-deployment.es.eu-west-1.aws.found.io:443', 'apikey': 'the-key'}
    with pytest.MonkeyPatch.context() as monkeypatch:
        # No operator CA, so the client with no connection CA keeps elasticsearch-py's own roots
        monkeypatch.setitem(connection_context.__globals__, '_current', None)
        built = MagicMock(name='Elasticsearch')
        monkeypatch.setattr('nodes.store_elasticsearch.elasticsearch_store.Elasticsearch', built)

        connection_client(Credential({'type': 'elasticsearch', 'fields': {**fields, 'caCertificate': ca}}))
        trusted = common_names(built.call_args.kwargs['ssl_context'])
        connection_client(Credential({'type': 'elasticsearch', 'fields': fields}))

    assert 'Elasticsearch connection test CA' in trusted and len(trusted) > 1
    assert 'ssl_context' not in built.call_args.kwargs


def test_a_self_managed_cluster_asks_for_no_connection(monkeypatch):
    glb, Store = _begin(monkeypatch, _config('self-managed'))

    glb.server.credentials.assert_not_called()
    Store.assert_called_once_with('rocketride.elasticsearch', _config('self-managed'), {'bag': 1}, None)


#: A password a person wrote into an address, which no error may hold
TYPED_PASSWORD = 'S3cret-typed-into-host'


@pytest.mark.parametrize(
    'host',
    [f'elastic:{TYPED_PASSWORD}@es.local', f'https://elastic:{TYPED_PASSWORD}@es.local', 'elastic@es.local'],
    ids=['no-scheme', 'with-scheme', 'user-only'],
)
def test_a_login_in_a_self_managed_host_is_refused_at_start_and_no_store_is_opened(monkeypatch, host):
    """The client would make the URL's login a Basic header: a password in a plain setting of the node."""
    stub = _store_stub(monkeypatch)
    with pytest.raises(ValueError, match='Elasticsearch: the Host holds a login') as refused:
        _begin(monkeypatch, _config('self-managed', host=host), stub=stub)
    assert TYPED_PASSWORD not in str(refused.value) and 'es.local' not in str(refused.value)
    stub.Store.assert_not_called()


@pytest.mark.parametrize(
    'fields, said',
    [
        ({'url': ' ', 'apikey': KEY}, "Elasticsearch: the Elasticsearch connection's URL is empty"),
        ({'url': f'https://{HOSTED}:9243'}, "Elasticsearch: the Elasticsearch connection's API key is empty"),
        (
            {'url': f'https://{HOSTED}:9243', 'apikey': ' '},
            "Elasticsearch: the Elasticsearch connection's API key is empty",
        ),
        (
            {'url': f'https://elastic:{TYPED_PASSWORD}@{HOSTED}:9243', 'apikey': KEY},
            "Elasticsearch: the Elasticsearch connection's URL holds a login",
        ),
    ],
    ids=['no-url', 'no-key', 'blank-key', 'login-in-url'],
)
def test_an_elastic_cloud_connection_missing_what_the_node_needs_is_refused_by_name(monkeypatch, fields, said):
    """Never sent as an empty ``Authorization: ApiKey`` header: refused at the start, no store opened."""
    stub = _store_stub(monkeypatch)
    with pytest.raises(ValueError, match=said) as refused:
        _begin(monkeypatch, _config('cloud-hosted'), stub=stub, fields=fields)
    assert KEY not in str(refused.value) and TYPED_PASSWORD not in str(refused.value)
    assert HOSTED not in str(refused.value)
    stub.Store.assert_not_called()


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
