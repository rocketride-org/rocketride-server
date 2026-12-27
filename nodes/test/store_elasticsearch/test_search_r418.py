# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Saving an Elasticsearch or OpenSearch node checks its shape and its local fields, and calls nothing (R418).

``IValidator.validateConfig`` runs on the server's event loop, so it keeps the
schema check (a config that does not fit is a hard ``ConfigError``) and the
local checks with their words (index or collection name), and
no longer asks Elasticsearch for its cluster health
or pings OpenSearch. A refused key or password, or an unreachable host, is
named when the node starts (``IGlobal.beginGlobal``), in one fixed sentence
that carries neither the host, the credential nor the client's text.
"""

import socket
import sys
import types
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import pytest
import rocketlib
from rocketlib.config import ConfigError, resolveConfig

import nodes.store_elasticsearch.IValidator as search_validator
from nodes.store_elasticsearch.IGlobal import IGlobal

_HOST = '10.0.0.5'
_KEY = 'es-REAL-secret-key'


def _forbid(*_args, **_kwargs):
    """Anything that would leave the process fails the test."""
    raise AssertionError('validateConfig left the process')


@pytest.fixture
def no_network(monkeypatch):
    """Every way out of the process raises: both clients, httpx, a socket and depends."""
    monkeypatch.setitem(sys.modules, 'elasticsearch', types.SimpleNamespace(Elasticsearch=_forbid))
    monkeypatch.setitem(sys.modules, 'opensearchpy', types.SimpleNamespace(OpenSearch=_forbid))
    monkeypatch.setitem(
        sys.modules,
        'nodes.store_elasticsearch.opensearch_client',
        types.SimpleNamespace(OpenSearchClient=_forbid),
    )
    monkeypatch.setitem(sys.modules, 'depends', types.SimpleNamespace(depends=_forbid))
    monkeypatch.setattr(httpx.Client, 'send', _forbid)
    monkeypatch.setattr(socket, 'create_connection', _forbid)
    monkeypatch.setattr(socket.socket, 'connect', _forbid)


@pytest.fixture
def warnings(monkeypatch):
    """The validator's warnings."""
    captured = []
    monkeypatch.setattr(search_validator, 'warning', captured.append)
    return captured


def _validator(logical_type, **config):
    """The validator over a stored config, as the engine builds it in CONFIG mode."""
    instance = search_validator.IValidator()
    instance.glb = SimpleNamespace(logicalType=logical_type, connConfig=config, id='search_1', name='search_1')
    return instance


# =============================================================================
# The validator
# =============================================================================


@pytest.mark.parametrize(
    'logical_type, config',
    [
        ('rocketride.elasticsearch', {}),
        # Elasticsearch holds no host or key: they are its connection's
        ('rocketride.elasticsearch', {'connection': 'Elasticsearch'}),
        # OpenSearch holds no host, authentication or login: they are its OpenSearch connection's
        ('rocketride.opensearch', {'connection': 'OpenSearch'}),
        ('rocketride.opensearch', {}),
    ],
    ids=['es-default', 'es-connection', 'os-connection', 'os-default'],
)
@pytest.mark.parametrize('syntax_only', [False, True])
def test_validate_calls_nothing_outside_the_process(no_network, warnings, logical_type, config, syntax_only):
    _validator(logical_type, **config).validateConfig(syntaxOnly=syntax_only)

    assert warnings == []


@pytest.mark.parametrize(
    'logical_type, config, name',
    [
        ('rocketride.elasticsearch', {'bogus': 1}, 'bogus'),
        ('rocketride.opensearch', {'bogus': 1}, 'bogus'),
    ],
)
def test_a_config_that_does_not_fit_the_schema_is_a_hard_error(no_network, logical_type, config, name):
    with pytest.raises(ConfigError, match=name):
        _validator(logical_type, **config).validateConfig()


@pytest.mark.parametrize(
    'logical_type, config, words',
    [
        (
            'rocketride.elasticsearch',
            {'index': 'Bad/Index'},
            "Index name is invalid. Use 1-255 lowercase chars: letters, digits, '_', '-', '.'; no '/' or spaces",
        ),
        (
            'rocketride.opensearch',
            {'collection': 'bad/name'},
            "Collection name is invalid. Use 1-255 chars: letters, digits, '_', '-', '.'; no '/' or spaces",
        ),
    ],
    ids=['es-index', 'os-collection'],
)
def test_a_local_check_still_warns_with_its_words(no_network, warnings, logical_type, config, words):
    _validator(logical_type, **config).validateConfig()

    assert warnings == [words]


@pytest.mark.parametrize(
    'config, key',
    [
        ({'self-managed': {'port': 9200}}, 'self-managed'),
        ({'port': 9200}, 'port'),
        ({'profile': 'self-managed'}, 'profile'),
    ],
    ids=['branch-port', 'port', 'profile'],
)
def test_a_port_or_deployment_type_the_node_no_longer_holds_is_refused_by_the_schema(no_network, config, key):
    """The cluster's address is the connection's: a pipe that still stores it is refused, the key named."""
    with pytest.raises(ConfigError, match=key):
        _validator('rocketride.elasticsearch', **config).validateConfig()


@pytest.mark.parametrize(
    'config, key',
    [
        ({'host': 'http://localhost:9200'}, 'host'),
        ({'auth': 'basic'}, 'auth'),
        ({'auth': 'none'}, 'auth'),
    ],
    ids=['host', 'auth-basic', 'auth-none'],
)
def test_a_host_or_authentication_the_opensearch_node_no_longer_holds_is_refused_by_the_schema(no_network, config, key):
    """The server's URL and how the node signs in are the connection's: a pipe that still stores either is refused."""
    with pytest.raises(ConfigError, match=key):
        _validator('rocketride.opensearch', **config).validateConfig()


@pytest.mark.parametrize(
    'logical_type, config, field',
    [
        ('rocketride.elasticsearch', {'index': ['${ROCKETRIDE_ES_INDEX}']}, 'index'),
        ('rocketride.opensearch', {'collection': ['${ROCKETRIDE_OS_COLLECTION}']}, 'collection'),
    ],
    ids=['es-index', 'os-collection'],
)
def test_a_list_holding_a_placeholder_is_refused_by_the_schema(no_network, warnings, logical_type, config, field):
    """A value holding ${...} is type-checked as written: the schema refuses a list, naming the field."""
    with pytest.raises(ConfigError, match=f'"{field}" expects string, got list'):
        _validator(logical_type, **config).validateConfig()

    assert warnings == []


@pytest.mark.parametrize(
    'index', [['${ROCKETRIDE_ES_INDEX}'], {'name': '${ROCKETRIDE_ES_INDEX}'}], ids=['list', 'dict']
)
def test_an_index_that_is_not_text_is_a_warning_not_an_exception(warnings, index):
    search_validator.check_elasticsearch({'index': index})

    assert warnings == ['Index name must be text']


def test_an_opensearch_dict_holding_a_placeholder_is_a_warning(warnings):
    search_validator.check_opensearch({'collection': {'name': '${ROCKETRIDE_OS_VALUE}'}})

    assert warnings == ['Collection name must be text']


def test_an_opensearch_save_checks_no_host(warnings):
    """The node holds no host: its server's URL is the connection's, which no save reads."""
    search_validator.check_opensearch({'collection': 'docs'})

    assert warnings == []


def test_the_validator_imports_no_client_or_probe_helper():
    """The probes' imports and helpers are gone with them."""
    source = Path(search_validator.__file__).read_text(encoding='utf-8')
    for gone in ('from elasticsearch', 'opensearch_client', 'probe_', '_format_error', 'ping(', 'health('):
        assert gone not in source, gone


# =============================================================================
# The first use
# =============================================================================


class _AuthenticationException(Exception):
    """Stands in for the clients' 401."""

    status_code = 401


class _AuthorizationException(Exception):
    """Stands in for the clients' 403: a key that signed in but lacks a privilege."""

    status_code = 403


class _ConnectionTimeout(Exception):
    """Stands in for the transports' timeout."""


class _TlsError(Exception):
    """Stands in for elastic_transport's TLS failure."""


class _ConnectionError(Exception):
    """Stands in for the transports' refused connection."""


def _resolve(logical_type, conn_config):
    """Resolve a node config exactly as IGlobal.beginGlobal() would."""
    return resolveConfig(rocketlib.getServiceSchema(logical_type), conn_config)


def _iglobal(logical_type, conn_config):
    """The node's IGlobal over a stored config, as the engine sets ``glb``."""
    glb = IGlobal.__new__(IGlobal)
    glb.glb = SimpleNamespace(logicalType=logical_type, connConfig=conn_config)
    glb.IEndpoint = MagicMock()
    return glb


def _serve_elasticsearch(monkeypatch, fields=None):
    """Serve the node's Elasticsearch connection, which every start fetches; return the recorded fetches."""
    fields = fields if fields is not None else {'url': f'http://{_HOST}:9200'}
    fetched = []

    def credentials(kind, scopes=()):
        fetched.append(kind)
        return SimpleNamespace(type=kind, fields=fields)

    monkeypatch.setattr(IGlobal, 'server', SimpleNamespace(credentials=credentials), raising=False)
    return fetched


def _begin_elasticsearch(monkeypatch, conn_config, error):
    """Start the Elasticsearch backend with a store whose first call raises ``error``; return what the start raised."""
    stub = types.ModuleType('nodes.store_elasticsearch.elasticsearch_store')
    stub.Store = MagicMock()
    stub.Store.return_value.client.options.return_value.info.side_effect = error
    monkeypatch.setitem(sys.modules, 'nodes.store_elasticsearch.elasticsearch_store', stub)
    _serve_elasticsearch(monkeypatch)
    with pytest.raises(Exception) as raised:
        _iglobal('rocketride.elasticsearch', conn_config)._begin_elasticsearch(
            _resolve('rocketride.elasticsearch', conn_config), {}
        )
    return raised.value


#: The OpenSearch connection every start fetches unless a test names another: a server that takes no login
_NO_LOGIN = {'url': f'http://{_HOST}:9200', 'credentialMode': 'none'}


def _serve_opensearch(monkeypatch, fields=None):
    """Serve the node's OpenSearch connection, which every start fetches; return the recorded fetches."""
    fields = fields if fields is not None else _NO_LOGIN
    fetched = []

    def credentials(kind, scopes=()):
        fetched.append(kind)
        return SimpleNamespace(type=kind, fields=fields)

    monkeypatch.setattr(IGlobal, 'server', SimpleNamespace(credentials=credentials), raising=False)
    return fetched


def _begin_opensearch(monkeypatch, conn_config, error, fields=None):
    """Start the OpenSearch backend on its connection (``fields``), its client's first call raising ``error``."""
    _serve_opensearch(monkeypatch, fields)
    client = MagicMock()
    client.return_value.client.info.side_effect = error
    module = types.ModuleType('nodes.store_elasticsearch.opensearch_client')
    module.OpenSearchClient = client
    monkeypatch.setitem(sys.modules, 'nodes.store_elasticsearch.opensearch_client', module)
    with pytest.raises(Exception) as raised:
        _iglobal('rocketride.opensearch', conn_config)._begin_opensearch(_resolve('rocketride.opensearch', conn_config))
    return raised.value


def test_an_unreachable_elasticsearch_names_the_connection_without_the_host(monkeypatch):
    cause = _ConnectionError(f'Connection refused: http://{_HOST}:9200')
    error = _begin_elasticsearch(monkeypatch, {}, cause)

    assert str(error) == (
        "Elasticsearch: could not reach Elasticsearch (unreachable): check the node's Elasticsearch connection"
    )
    assert _HOST not in str(error)
    assert error.__cause__ is cause


def test_a_refused_key_names_the_connection_without_the_key(monkeypatch):
    """The key is the node's Elasticsearch connection's: the sentence sends the person there."""
    stub = types.ModuleType('nodes.store_elasticsearch.elasticsearch_store')
    stub.Store = MagicMock()
    stub.Store.return_value.client.options.return_value.info.side_effect = _AuthenticationException(f'401 for {_KEY}')
    monkeypatch.setitem(sys.modules, 'nodes.store_elasticsearch.elasticsearch_store', stub)
    fetched = _serve_elasticsearch(monkeypatch, {'url': f'https://{_HOST}:9243', 'apikey': _KEY})

    with pytest.raises(RuntimeError) as raised:
        _iglobal('rocketride.elasticsearch', {})._begin_elasticsearch(_resolve('rocketride.elasticsearch', {}), {})

    assert (
        str(raised.value) == "Elasticsearch: Elasticsearch refused the key: check the node's Elasticsearch connection"
    )
    assert _KEY not in str(raised.value)
    assert fetched == ['elasticsearch']


def test_a_cluster_that_wants_a_key_the_connection_lacks_names_the_connection(monkeypatch):
    error = _begin_elasticsearch(monkeypatch, {}, _AuthenticationException('401'))

    assert str(error) == "Elasticsearch: Elasticsearch refused the key: check the node's Elasticsearch connection"


def test_a_tls_failure_is_named_as_such(monkeypatch):
    error = _begin_elasticsearch(monkeypatch, {}, _TlsError('certificate verify failed'))

    assert str(error) == (
        "Elasticsearch: could not reach Elasticsearch (TLS refused): check the node's Elasticsearch connection"
    )


def test_a_refused_opensearch_sign_in_names_the_connection_never_its_password(monkeypatch):
    fields = {'url': f'https://{_HOST}:9200', 'credentialMode': 'basic', 'username': 'svc', 'password': 'pw-REAL'}
    error = _begin_opensearch(monkeypatch, {}, _AuthenticationException('401'), fields)

    assert str(error) == "OpenSearch: OpenSearch refused the sign-in: check the node's OpenSearch connection"
    assert 'pw-REAL' not in str(error) and _HOST not in str(error)


def test_an_opensearch_server_that_wants_a_login_names_the_connection(monkeypatch):
    """The connection's none mode sent no login: its authentication is what to change."""
    error = _begin_opensearch(monkeypatch, {}, _AuthenticationException('401'))

    assert str(error) == "OpenSearch: OpenSearch refused the sign-in: check the node's OpenSearch connection"


def test_an_opensearch_timeout_names_the_connection_without_the_host(monkeypatch):
    error = _begin_opensearch(monkeypatch, {}, _ConnectionTimeout(f'timed out: {_HOST}'))

    assert str(error) == "OpenSearch: could not reach OpenSearch (timed out): check the node's OpenSearch connection"
    assert _HOST not in str(error)


def test_a_refused_connection_under_urllib3_is_unreachable_not_timed_out(monkeypatch):
    """urllib3 2's NewConnectionError subclasses ConnectTimeoutError; the transports chain it under their own error."""
    from urllib3.exceptions import NameResolutionError, NewConnectionError

    for cause in (NewConnectionError(None, 'Connection refused'), NameResolutionError(_HOST, None, OSError())):
        error = _ConnectionError('Connection error caused by: NewConnectionError')
        error.__cause__ = cause
        raised = _begin_elasticsearch(monkeypatch, {}, error)

        assert str(raised) == (
            "Elasticsearch: could not reach Elasticsearch (unreachable): check the node's Elasticsearch connection"
        )


def test_the_elasticsearch_start_check_is_bounded_at_ten_seconds(monkeypatch):
    """The store client waits 60 seconds for a bulk write; the start check gives up after the probe's 10."""
    stub = types.ModuleType('nodes.store_elasticsearch.elasticsearch_store')
    stub.Store = MagicMock()
    monkeypatch.setitem(sys.modules, 'nodes.store_elasticsearch.elasticsearch_store', stub)
    _serve_elasticsearch(monkeypatch)

    _iglobal('rocketride.elasticsearch', {})._begin_elasticsearch(_resolve('rocketride.elasticsearch', {}), {})

    client = stub.Store.return_value.client
    # One attempt: the timeout bounds an attempt, and the transport retries 3 times by default
    client.options.assert_called_once_with(
        request_timeout=10, max_retries=0, retry_on_status=(), retry_on_timeout=False
    )
    client.options.return_value.info.assert_called_once_with()
    client.info.assert_not_called()


def test_the_opensearch_start_check_is_bounded_at_ten_seconds(monkeypatch):
    """opensearch-py has no per-call retry setting: the probe is a client of its own that makes one attempt."""
    client = MagicMock()
    store_client, probe = MagicMock(), MagicMock()
    client.side_effect = [store_client, probe]
    module = types.ModuleType('nodes.store_elasticsearch.opensearch_client')
    module.OpenSearchClient = client
    monkeypatch.setitem(sys.modules, 'nodes.store_elasticsearch.opensearch_client', module)
    _serve_opensearch(monkeypatch)

    glb = _iglobal('rocketride.opensearch', {})
    glb._begin_opensearch(_resolve('rocketride.opensearch', {}))

    store_kwargs, probe_kwargs = (call.kwargs for call in client.call_args_list)
    assert 'max_retries' not in store_kwargs
    assert probe_kwargs == {**store_kwargs, 'max_retries': 0, 'retry_on_status': (), 'retry_on_timeout': False}
    probe.client.info.assert_called_once_with(request_timeout=10)
    probe.close.assert_called_once_with()
    # The store keeps its client, with the transport's retries, open
    assert glb.client is store_client
    store_client.client.info.assert_not_called()
    store_client.close.assert_not_called()


def test_the_opensearch_probe_client_is_closed_when_the_start_check_fails(monkeypatch):
    client = MagicMock()
    store_client, probe = MagicMock(), MagicMock()
    client.side_effect = [store_client, probe]
    probe.client.info.side_effect = _ConnectionError('Connection refused')
    module = types.ModuleType('nodes.store_elasticsearch.opensearch_client')
    module.OpenSearchClient = client
    monkeypatch.setitem(sys.modules, 'nodes.store_elasticsearch.opensearch_client', module)
    _serve_opensearch(monkeypatch)

    with pytest.raises(RuntimeError, match='could not reach OpenSearch'):
        _iglobal('rocketride.opensearch', {})._begin_opensearch(_resolve('rocketride.opensearch', {}))

    probe.close.assert_called_once_with()


@pytest.mark.parametrize(
    'error', [_AuthorizationException('403: no monitor privilege'), KeyError('version')], ids=['403', 'other']
)
def test_a_server_that_answers_lets_the_start_go_on(monkeypatch, error):
    """A key scoped to an index gets a 403 on the root: the server is there, so the node starts as before R418."""
    stub = types.ModuleType('nodes.store_elasticsearch.elasticsearch_store')
    stub.Store = MagicMock()
    stub.Store.return_value.client.options.return_value.info.side_effect = error
    monkeypatch.setitem(sys.modules, 'nodes.store_elasticsearch.elasticsearch_store', stub)
    _serve_elasticsearch(monkeypatch)
    glb = _iglobal('rocketride.elasticsearch', {})

    glb._begin_elasticsearch(_resolve('rocketride.elasticsearch', {}), {})

    assert glb.store is stub.Store.return_value
