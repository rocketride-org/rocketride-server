# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Every Elasticsearch deployment reaches its cluster on the node's Elasticsearch connection.

services.elasticsearch.json declares an ``elasticsearch`` credential with no
``when``: whatever the deployment (self-managed, Elastic Cloud Hosted or
Serverless), the node holds no host, port, key or deployment type, and
``IGlobal`` builds its client from ``self.server.credentials('elasticsearch')``,
whose URL, CA and optional API key name the cluster. OpenSearch (its own
registration) declares its own connection, also with no ``when``: its URL and
CA, and its credential mode, basic or none (test_opensearch_connection.py).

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

import nodes.store_elasticsearch.IValidator as search_validator
from nodes.store_elasticsearch.constants import ELASTICSEARCH_CONNECTION_TYPE
from nodes.store_elasticsearch.IGlobal import IGlobal

from ..framework.discovery import _parse_service_json

NODE = Path(__file__).parent.parent.parent / 'src' / 'nodes' / 'store_elasticsearch'

#: The protocol this tree's definition is resolved under, beside the engine's own elasticsearch.
_TEST_TYPE = 'elasticsearch_connection_test'

#: A key a connection holds, which no warning or error may name.
KEY = 'ZXMtU0FWRUQta2V5LWlkOmVzLVNBVkVELWtleQ=='  # gitleaks:allow (a fixture: an encoded key)

#: An Elastic Cloud host a connection names.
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


def test_every_deployment_declares_an_elasticsearch_connection():
    """No ``when``: the node asks for its connection whatever its config holds."""
    service = _service()

    assert {k: v for k, v in service['credentials'].items() if k not in ('label', 'description')} == {
        'type': 'elasticsearch',
        'properties': ['elasticsearch.url', 'elasticsearch.caCertificate', 'elasticsearch.apikey'],
    }
    # The node's code asks for the same type
    assert service['credentials']['type'] == ELASTICSEARCH_CONNECTION_TYPE


def test_opensearch_always_declares_its_connection():
    """OpenSearch's own connection (test_opensearch_connection.py) is asked for whatever its config holds."""
    block = _service('services.opensearch.json')['credentials']
    assert {k: v for k, v in block.items() if k not in ('label', 'description')} == {
        'type': 'opensearch',
        'properties': [
            'opensearch_connection.url',
            'opensearch_connection.credentialMode',
            'opensearch_connection.caCertificate',
        ],
    }


def test_the_node_holds_no_deployment_type_host_port_or_key():
    """The config is flat: no selector, and nothing that names the cluster or signs in to it."""
    service = _service()

    assert all(isinstance(p, str) for p in service['properties']), service['properties']
    assert not [p for p in service['properties'] if re.search(r'host|port|apikey|url|profile', p)]
    definitions = service['propertyDefinitions']
    form = set(service['credentials']['properties'])
    # The only address, CA and key defined are the connection's form fields
    assert not [
        name for name in definitions if name not in form and re.search(r'host|port|url|apikey|caCertificate', name)
    ]
    assert definitions['elasticsearch.apikey']['secret'] is True
    # The key is optional: a cluster that takes none is reached with none
    assert 'required' not in definitions['elasticsearch.apikey']
    assert definitions['elasticsearch.url']['required'] is True
    assert 'ROCKETRIDE_ELASTICSEARCH_APIKEY' not in json.dumps([service['properties'], definitions])


def test_the_tile_names_no_host():
    tile = ' '.join(_service()['tile'])

    assert 'host' not in tile and 'port' not in tile and 'profile' not in tile
    assert '${parameters.elasticsearch.index}' in tile


def test_the_test_runs_on_a_connection_to_the_local_cluster():
    test = _service()['test']

    assert 'profiles' not in test
    assert test['connection'] == {'fields': {'url': 'http://localhost:9200'}}


def test_the_services_file_has_no_legacy_section():
    """The old-format section is gone: no pipeline is converted any more."""
    assert 'legacy' not in _service()


# =============================================================================
# The schema
# =============================================================================


def test_a_config_resolves_with_no_deployment_type_host_port_or_key(node):
    schema, _ = node

    config = resolveConfig(schema, {'index': 'docs'}).to_dict()

    assert config['index'] == 'docs'
    assert not {'profile', 'host', 'port', 'apikey', 'url'} & set(config)


@pytest.mark.parametrize(
    'stored, key',
    [
        ({'profile': 'self-managed'}, 'profile'),
        ({'profile': 'cloud-hosted'}, 'profile'),
        ({'self-managed': {'host': 'es.internal', 'port': 9200}}, 'self-managed'),
        ({'host': 'es.internal'}, 'host'),
        ({'port': 9200}, 'port'),
        ({'apikey': KEY}, 'apikey'),
        ({'url': f'https://{HOSTED}'}, 'url'),
    ],
    ids=['self-managed-profile', 'cloud-profile', 'self-managed-branch', 'host', 'port', 'apikey', 'url'],
)
def test_a_config_that_still_holds_a_deployment_type_host_port_or_key_does_not_resolve(node, stored, key):
    """No conversion: a pipe saved before the move is refused, the old key named."""
    schema, _ = node

    with pytest.raises(ConfigError, match=key):
        resolveConfig(schema, stored)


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
        fields: The Elasticsearch connection's fields the server hands over; ``http://localhost:9200`` with no key
            when None.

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
    if fields is None:
        fields = {'url': 'http://localhost:9200'}
    glb.server.credentials.return_value = SimpleNamespace(type='elasticsearch', fields=fields)
    glb._begin_elasticsearch(config, {'bag': 1})
    return glb, stub.Store


def _store_stub(monkeypatch):
    """A stand-in for the store's module, installed where the node imports it."""
    stub = types.ModuleType('nodes.store_elasticsearch.elasticsearch_store')
    stub.Store = MagicMock()
    monkeypatch.setitem(sys.modules, 'nodes.store_elasticsearch.elasticsearch_store', stub)
    return stub


def _config(**more):
    """A resolved config as the node reads it: the defaults in."""
    config = {'index': 'docs', 'mode': 'vstore', 'score': 0.5, 'search': False}
    config.update(more)
    return config


@pytest.mark.parametrize(
    'fields',
    [
        {'url': 'http://localhost:9200'},
        {'url': f'https://{HOSTED}:9243', 'apikey': KEY},
    ],
    ids=['self-managed-no-key', 'elastic-cloud-key'],
)
def test_every_deployment_opens_its_store_on_the_nodes_connection(monkeypatch, fields):
    glb, Store = _begin(monkeypatch, _config(), fields=fields)

    glb.server.credentials.assert_called_once_with('elasticsearch')
    Store.assert_called_once_with(
        'rocketride.elasticsearch', _config(), {'bag': 1}, glb.server.credentials.return_value
    )
    assert glb.store is Store.return_value


def test_the_client_is_built_from_the_connections_url_and_key():
    """The URL is the host it sends to, and the key rides as Elasticsearch takes it: Authorization ApiKey."""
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


@pytest.mark.parametrize('apikey', [None, '', '   '], ids=['absent', 'empty', 'blank'])
def test_a_connection_with_no_key_sends_no_authorization(apikey):
    """A self-managed cluster with security off takes no key: none is sent, never an empty ``ApiKey``."""
    pytest.importorskip('elasticsearch')

    from rocketlib.testing.credentials import Credential

    from nodes.store_elasticsearch.elasticsearch_store import connection_client

    fields = {'url': 'http://es.internal:9201'}
    if apikey is not None:
        fields['apikey'] = apikey
    with pytest.MonkeyPatch.context() as monkeypatch:
        built = MagicMock(name='Elasticsearch')
        monkeypatch.setattr('nodes.store_elasticsearch.elasticsearch_store.Elasticsearch', built)

        connection_client(Credential({'type': 'elasticsearch', 'fields': fields}))

    host = built.call_args.args[0][0]
    assert (host['scheme'], host['host'], host['port']) == ('http', 'es.internal', 9201)
    assert built.call_args.kwargs['headers'] == {}
    assert 'api_key' not in built.call_args.kwargs


def test_the_client_trusts_the_connections_ca_beside_the_usual_roots_and_is_built_as_before_without_one():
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


#: A password a person wrote into an address, which no error may hold
TYPED_PASSWORD = 'S3cret-typed-into-host'

#: The refusal of a URL that is no http or https URL with a host
NOT_HTTP = "Elasticsearch: the Elasticsearch connection's URL must start with http:// or https:// and name a host"


@pytest.mark.parametrize(
    'fields, said',
    [
        ({'url': ' ', 'apikey': KEY}, "Elasticsearch: the Elasticsearch connection's URL is empty"),
        ({'apikey': KEY}, "Elasticsearch: the Elasticsearch connection's URL is empty"),
        (
            {'url': f'https://elastic:{TYPED_PASSWORD}@{HOSTED}:9243', 'apikey': KEY},
            "Elasticsearch: the Elasticsearch connection's URL holds a login",
        ),
        (
            {'url': f'http://elastic@{HOSTED}:9200'},
            "Elasticsearch: the Elasticsearch connection's URL holds a login",
        ),
        # No scheme: urlsplit reads localhost as the scheme and finds no host
        ({'url': 'localhost:9200', 'apikey': KEY}, NOT_HTTP),
        ({'url': 'ftp://es:9200', 'apikey': KEY}, NOT_HTTP),
    ],
    ids=['blank-url', 'no-url', 'login-in-url', 'user-in-url', 'no-scheme', 'ftp'],
)
def test_a_connection_missing_what_the_node_needs_is_refused_by_name(monkeypatch, fields, said):
    """The client would make a login in the URL its own Basic header: refused at the start, no store opened."""
    stub = _store_stub(monkeypatch)
    with pytest.raises(ValueError, match=said) as refused:
        _begin(monkeypatch, _config(), stub=stub, fields=fields)
    assert KEY not in str(refused.value) and TYPED_PASSWORD not in str(refused.value)
    assert HOSTED not in str(refused.value)
    stub.Store.assert_not_called()


@pytest.mark.parametrize('apikey', [None, '', ' '], ids=['absent', 'empty', 'blank'])
def test_a_connection_with_no_key_starts(monkeypatch, apikey):
    """The key is optional: a cluster that takes none is reached with none."""
    fields = {'url': 'http://localhost:9200'}
    if apikey is not None:
        fields['apikey'] = apikey

    glb, Store = _begin(monkeypatch, _config(), fields=fields)

    assert glb.store is Store.return_value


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

    glb, Store = _begin(monkeypatch, _config(), error)

    assert glb.store is Store.return_value


@pytest.mark.parametrize(
    'error, words',
    [
        (_AuthenticationException('401'), 'Elasticsearch: Elasticsearch refused the key: '),
        (_ConnectionError('Connection refused'), 'Elasticsearch: could not reach Elasticsearch (unreachable): '),
    ],
    ids=['401', 'unreachable'],
)
def test_a_failure_names_the_connection_never_a_host_or_key(monkeypatch, error, words):
    with pytest.raises(RuntimeError) as raised:
        _begin(monkeypatch, _config(), error)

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


def test_a_save_checks_no_host_or_port(warnings):
    search_validator.check_elasticsearch({'index': 'docs'})

    assert warnings == []


@pytest.mark.parametrize('index', ['_internal', '-dash'])
def test_an_index_must_start_with_a_letter_or_digit(warnings, index):
    search_validator.check_elasticsearch({'index': index})

    assert warnings == [
        "Index name must start with a lowercase letter or a digit: Elasticsearch refuses a name starting with '_' "
        "or '-'"
    ]


@pytest.mark.parametrize('index', ['.my_index', '.hidden'])
def test_a_dotted_index_is_discouraged_with_no_claim_it_is_hidden_or_system(warnings, index):
    """Elasticsearch deprecates a leading '.', and a user's dotted index is neither hidden nor system by its name."""
    search_validator.check_elasticsearch({'index': index})

    assert warnings == [
        "Index name should not start with '.': Elasticsearch deprecates names starting with '.', except for "
        'hidden indices and internal indices managed by plugins; start it with a lowercase letter or a digit'
    ]
    assert 'must start' not in warnings[0] and 'system' not in warnings[0]


@pytest.mark.parametrize('index', ['.', '..'])
def test_the_two_names_elasticsearch_refuses_outright_are_called_invalid_not_discouraged(warnings, index):
    """Elasticsearch refuses '.' and '..' whatever else is set: they are not merely deprecated dotted names."""
    search_validator.check_elasticsearch({'index': index})

    assert warnings == ["Index name is invalid: Elasticsearch refuses the names '.' and '..'"]


def test_the_node_reads_its_key_from_the_connection_alone():
    """The key comes from the fetched connection: never from the node's config or the environment."""
    source = '\n'.join(path.read_text(encoding='utf-8') for path in sorted(NODE.glob('*.py')))

    for read in (
        # the node's own config, which an Elasticsearch key never lived in
        r"""config\s*\[\s*['"]apikey['"]""",
        r"""config\.get\(\s*['"]apikey['"]""",
        r'api_key\s*=',
        r'os\.environ|getenv|ROCKETRIDE_ELASTICSEARCH',
        # nor any deployment type, host or port of the node's own
        r"""config\s*\[\s*['"](profile|port)['"]""",
    ):
        assert not re.search(read, source), read
    # What it does read it from
    assert re.search(r"creds\.fields\.get\(['\"]apikey['\"]\)", source)
