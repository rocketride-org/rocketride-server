# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
OpenSearch's ``connection`` authentication reaches its cluster on a connection; basic and no authentication are unchanged.

services.opensearch.json adds one value to its Authentication selector,
``connection``, and declares an ``opensearch`` credential with ``when:
{"auth": ["connection"]}``: in that mode the node reads no host, user name
or password, and ``IGlobal`` builds its client from
``self.server.credential()``. Basic authentication (the node's own user name
and password, ``ROCKETRIDE_OPENSEARCH_PASSWORD`` included) and no
authentication run exactly as before: the same client, TLS, host upgrade,
retries and sentences, and they ask for no connection. Nothing is dropped
from a saved pipe, so a pipe saved before converts to itself.

The schema and conversion tests resolve THIS tree's definition through the
engine as a custom service (its ``credentials`` block left out: the schema
does not depend on it), so they hold whichever tree the engine serves; the
declaration tests read the file itself.
"""

import json
import sys
import types
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from rocketlib import IJson, getServiceDefinitions
from rocketlib.config import resolveConfig

from ai.modules.task.task_convert import convert_pipeline
from ai.modules.task.task_credentials import read_when, when_holds

import nodes.store_elasticsearch.IValidator as search_validator
from nodes.store_elasticsearch.constants import OPENSEARCH_CONNECTION_AUTH
from nodes.store_elasticsearch.IGlobal import IGlobal

from ..framework.discovery import _parse_service_json

NODE = Path(__file__).parent.parent.parent / 'src' / 'nodes' / 'store_elasticsearch'

#: The protocol this tree's definition is resolved under, beside the engine's own opensearch.
_TEST_TYPE = 'opensearch_connection_test'

#: A password a pipe in basic authentication holds.
PASSWORD = 'os-basic-password-0123'  # gitleaks:allow (a fixture: a password a basic-auth pipe holds)


def _service() -> dict:
    """The OpenSearch services file, read as the node test framework reads it: its comments dropped."""
    service = _parse_service_json(str(NODE / 'services.opensearch.json'))
    assert service is not None, 'store_elasticsearch/services.opensearch.json does not parse'
    return service


@pytest.fixture(scope='module')
def node():
    """``(resolved schema, definition)`` of this tree's OpenSearch service, resolved by the engine."""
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


def _auth(service: dict) -> dict:
    (selector,) = [p for p in service['properties'] if isinstance(p, dict) and p.get('name') == 'auth']
    return selector


def test_the_connection_value_declares_an_opensearch_connection():
    service = _service()

    assert service['credentials'] == {'type': 'opensearch', 'when': {'auth': ['connection']}}
    # The node's code decides by the same value
    assert tuple(service['credentials']['when']['auth']) == OPENSEARCH_CONNECTION_AUTH


def test_basic_and_no_authentication_keep_every_field_they_had():
    service = _service()
    auth = _auth(service)

    # One value added; basic stays the default and keeps its user name and password
    assert list(auth['enum']) == ['basic', 'none', 'connection']
    assert auth['default'] == 'basic'
    assert auth['enum']['basic']['properties'] == ['opensearch.username', 'opensearch.password']
    assert 'properties' not in auth['enum']['none'] and 'properties' not in auth['enum']['connection']
    # The host stays at the root, the password secret, required and env-backed, as before
    assert service['properties'][0] == 'opensearch.host'
    definitions = service['propertyDefinitions']
    assert definitions['opensearch.username'] == {'title': 'Username', 'type': 'string', 'default': 'admin'}
    assert definitions['opensearch.password'] == {
        'title': 'Password',
        'type': 'string',
        'secret': True,
        'env': 'ROCKETRIDE_OPENSEARCH_PASSWORD',
        'required': True,
    }
    assert service['tile'] == ['Host: ${parameters.opensearch.host}']


def test_nothing_is_dropped_or_warned_for_a_saved_pipe():
    legacy = _service()['legacy']

    assert legacy['dropped'] == ['index_label', 'provider', 'vstore_label']
    assert 'warn' not in legacy and 'refuse' not in legacy
    assert legacy['renamed']['auth.username'] == 'basic.username'
    assert legacy['renamed']['auth.password'] == 'basic.password'


def test_the_test_runs_with_no_authentication_only():
    test = _service()['test']

    assert test['profiles'] == ['none']
    assert 'connection' not in test


# =============================================================================
# when: only the connection value asks for a connection
# =============================================================================


@pytest.mark.parametrize(
    'stored, needs',
    [
        ({}, False),
        ({'basic': {'password': PASSWORD}}, False),
        ({'basic': {'password': '${ROCKETRIDE_OPENSEARCH_PASSWORD}'}}, False),
        ({'auth': 'basic', 'basic': {'username': 'admin', 'password': PASSWORD}}, False),
        ({'auth': 'none'}, False),
        ({'auth': 'none', 'host': 'http://os.internal:9201'}, False),
        ({'auth': 'connection'}, True),
        ({'auth': 'connection', 'collection': 'docs'}, True),
    ],
    ids=['default', 'basic', 'basic-variable', 'basic-explicit', 'none', 'none-host', 'connection', 'connection-docs'],
)
def test_only_the_connection_value_asks_for_a_connection(node, stored, needs):
    schema, definition = node
    when = read_when(definition['credentials']['when'], schema)

    assert when_holds(when, 'opensearch', stored, schema) is needs


# =============================================================================
# The schema
# =============================================================================


def test_a_basic_config_resolves_as_before(node):
    schema, _ = node

    config = resolveConfig(schema, {'basic': {'password': PASSWORD}}).to_dict()

    assert (config['auth'], config['username'], config['password']) == ('basic', 'admin', PASSWORD)
    assert config['host'] == 'http://localhost:9200'


def test_a_connection_config_resolves_with_no_user_or_password(node):
    schema, _ = node

    config = resolveConfig(schema, {'auth': 'connection', 'collection': 'docs'}).to_dict()

    assert (config['auth'], config['collection']) == ('connection', 'docs')
    assert not {'username', 'password'} & set(config)


# =============================================================================
# Saved pipes: nothing changes
# =============================================================================


def _convert(node, config):
    """Convert one component through this tree's schema: ``(result, its config as it stands)``."""
    schema, definition = node
    pipe = {
        'name': 'Test',
        'project_id': 'test',
        'components': [{'id': 'os_1', 'provider': 'opensearch', 'name': 'OpenSearch', 'config': config}],
    }
    result = convert_pipeline(pipe, lambda provider: (schema, definition) if provider == 'opensearch' else (None, None))
    return result, result.pipeline['components'][0]['config']


@pytest.mark.parametrize(
    'config',
    [
        {'basic': {'password': PASSWORD}},
        {'host': 'https://search.example.internal:9200', 'basic': {'username': 'ops', 'password': PASSWORD}},
        {'basic': {'password': '${ROCKETRIDE_OPENSEARCH_PASSWORD}'}, 'collection': 'docs'},
        {'auth': 'none', 'host': 'http://os.internal:9201'},
        {'auth': 'connection', 'collection': 'docs'},
    ],
    ids=['basic', 'basic-host', 'basic-variable', 'none', 'connection'],
)
def test_a_current_pipe_is_untouched_and_never_named(node, config):
    result, kept = _convert(node, config)

    assert result.errors == [] and result.warnings == []
    assert kept == config


def test_an_old_shape_basic_pipe_converts_as_before(node):
    """The old auth group still renames into the basic branch: its user and password are kept."""
    old = {'auth.enabled': True, 'auth.username': 'u', 'auth.password': PASSWORD}

    result, kept = _convert(node, old)

    assert result.errors == []
    assert kept == {'basic': {'username': 'u', 'password': PASSWORD}}


# =============================================================================
# The start: field set means the old path, the connection value means the connection
# =============================================================================


class _Global(IGlobal):
    """The node's IGlobal with ``server`` settable: the engine's base makes it a read-only property."""

    server = None


def _begin(monkeypatch, config, error=None):
    """
    Start the OpenSearch backend on ``config`` with both client builders stood in.

    Returns:
        ``(glb, module)``: the IGlobal (its ``server`` a mock) and the stand-in client module, whose
        ``connection_client`` and ``OpenSearchClient`` each hand out the store's client, then the probe.
    """
    module = types.ModuleType('nodes.store_elasticsearch.opensearch_client')
    probe_client = MagicMock(info=MagicMock(side_effect=error)) if error is not None else MagicMock()
    module.connection_client = MagicMock(side_effect=[MagicMock(), MagicMock(client=probe_client)])
    module.OpenSearchClient = MagicMock(side_effect=[MagicMock(), MagicMock(client=probe_client)])
    monkeypatch.setitem(sys.modules, 'nodes.store_elasticsearch.opensearch_client', module)
    glb = _Global.__new__(_Global)
    glb.glb = SimpleNamespace(logicalType='opensearch', connConfig={})
    glb.IEndpoint = MagicMock()
    glb.server = MagicMock()
    if config.get('auth') == 'basic':
        # The basic path names the provider in its unfilled-password check (self.config.node.provider, as on
        # the tip); the resolved config is handed in, so only the provider is stood in
        node = SimpleNamespace(node=SimpleNamespace(provider='opensearch'))
        monkeypatch.setattr(_Global, 'config', property(lambda _self: node))
    glb._begin_opensearch(config)
    return glb, module


def _config(auth, **more):
    """A resolved config as the node reads it: the active branch flattened, the defaults in."""
    config = {'auth': auth, 'host': 'http://localhost:9200', 'collection': 'docs', 'mode': 'index', 'search': False}
    if auth == 'basic':
        config.update(username='admin', password=PASSWORD)
    config.update(more)
    return config


def test_basic_authentication_runs_the_old_path_and_asks_for_no_connection(monkeypatch):
    """The field set: the client as on the tip (https upgrade, the node's own user and password, no TLS check)."""
    glb, module = _begin(monkeypatch, _config('basic', host='os.internal:9200'))

    glb.server.credential.assert_not_called()
    module.connection_client.assert_not_called()
    store_call, probe_call = module.OpenSearchClient.call_args_list
    assert store_call.kwargs == {
        'host': 'https://os.internal:9200',
        'username': 'admin',
        'password': PASSWORD,
        'verify_certs': False,
        'ssl_show_warn': False,
    }
    assert probe_call.kwargs == {
        **store_call.kwargs,
        'max_retries': 0,
        'retry_on_status': (),
        'retry_on_timeout': False,
    }
    assert glb.host == 'https://os.internal:9200'


def test_no_authentication_runs_the_old_path_and_asks_for_no_connection(monkeypatch):
    glb, module = _begin(monkeypatch, _config('none'))

    glb.server.credential.assert_not_called()
    module.connection_client.assert_not_called()
    store_call, _ = module.OpenSearchClient.call_args_list
    assert store_call.kwargs == {
        'host': 'http://localhost:9200',
        'username': None,
        'password': None,
        'verify_certs': False,
        'ssl_show_warn': False,
    }


def test_the_connection_value_opens_its_client_on_the_nodes_connection(monkeypatch):
    """The connection value: the client is the connection's, and the root Host is never read."""
    glb, module = _begin(monkeypatch, _config('connection', host='http://never-read:1'))

    credential = glb.server.credential.return_value
    glb.server.credential.assert_called_once_with()
    store_call, probe_call = module.connection_client.call_args_list
    assert store_call.args == (credential,) and store_call.kwargs == {}
    # The start check's own client: one attempt, closed after it
    assert probe_call.args == (credential,)
    assert probe_call.kwargs == {'max_retries': 0, 'retry_on_status': (), 'retry_on_timeout': False}
    module.OpenSearchClient.assert_not_called()
    assert glb.host == ''


class _AuthenticationException(Exception):
    """Stands in for opensearch-py's 401."""

    status_code = 401


class _ConnectionError(Exception):
    """Stands in for the transport's refused connection."""


class _TransportError(Exception):
    """Stands in for opensearch-py's TransportError, with the headers the node's connection keeps on it."""

    def __init__(self, status, headers, info):
        super().__init__(status, 'error', info)
        self.status_code = status
        self.info = info
        self.answer_headers = {name.lower(): value for name, value in headers.items()}


#: The proxy's refusal sentence, as http_relay.refusal writes it.
REFUSAL = 'the opensearch connection does not allow this request'


@pytest.mark.parametrize(
    'error',
    [
        _TransportError(403, {'X-RR-Proxy': 'refused'}, {'error': 'not_allowed', 'message': REFUSAL}),
        _TransportError(403, {'x-rr-proxy': 'refused', 'x-rr-proxy-error': f'not_allowed: {REFUSAL}'}, None),
    ],
    ids=['body', 'header'],
)
def test_the_proxys_refusal_stops_the_start_in_its_own_words(monkeypatch, error):
    with pytest.raises(RuntimeError) as raised:
        _begin(monkeypatch, _config('connection'), error)

    assert str(raised.value) == (
        f"OpenSearch: the egress proxy refused the request ({REFUSAL}): check the node's OpenSearch connection"
    )
    assert raised.value.__cause__ is error


def test_a_clusters_own_403_lets_the_start_go_on(monkeypatch):
    """A user whose role lacks cluster:monitor/main gets a 403 on the root from the cluster: it starts."""
    error = _TransportError(403, {}, {'error': {'type': 'security_exception'}, 'status': 403})

    glb, _ = _begin(monkeypatch, _config('connection'), error)

    assert glb.client is not None


@pytest.mark.parametrize(
    'error, words',
    [
        (_AuthenticationException('401'), 'OpenSearch: OpenSearch refused the sign-in: '),
        (_ConnectionError('Connection refused'), 'OpenSearch: could not reach OpenSearch (unreachable): '),
    ],
    ids=['401', 'unreachable'],
)
def test_a_connection_failure_names_the_connection_never_a_host_or_password(monkeypatch, error, words):
    with pytest.raises(RuntimeError) as raised:
        _begin(monkeypatch, _config('connection'), error)

    assert str(raised.value) == words + "check the node's OpenSearch connection"


@pytest.mark.parametrize(
    'auth, words',
    [
        ('basic', "OpenSearch: OpenSearch refused the sign-in: check the node's Username and Password"),
        ('none', "OpenSearch: OpenSearch refused the sign-in: check the node's Authentication"),
    ],
)
def test_the_old_modes_keep_their_sentences_and_never_read_a_proxy_header(monkeypatch, auth, words):
    with pytest.raises(RuntimeError) as raised:
        _begin(monkeypatch, _config(auth), _AuthenticationException('401'))

    assert str(raised.value) == words
    # A 403 carrying the proxy's header is the server's there: the start goes on
    glb, _ = _begin(monkeypatch, _config(auth), _TransportError(403, {'x-rr-proxy': 'refused'}, {'message': REFUSAL}))
    assert glb.client is not None


def test_no_password_reaches_the_node_on_the_connection(monkeypatch):
    """The connection value: neither the config, the client builder's arguments nor the logs hold a password."""
    logged = []
    monkeypatch.setattr('nodes.store_elasticsearch.IGlobal.debug', logged.append)

    glb, module = _begin(monkeypatch, _config('connection'))

    for call in module.connection_client.call_args_list:
        assert not {'username', 'password', 'http_auth'} & set(call.kwargs)
    assert PASSWORD not in json.dumps([str(call) for call in module.connection_client.call_args_list])
    assert not any('password' in line.lower() for line in logged)


# =============================================================================
# The save
# =============================================================================


@pytest.fixture
def warnings(monkeypatch):
    """The validator's warnings."""
    captured = []
    monkeypatch.setattr(search_validator, 'warning', captured.append)
    return captured


def test_a_connection_save_needs_no_host(warnings):
    search_validator.check_opensearch({'auth': 'connection', 'host': '', 'collection': 'docs'})

    assert warnings == []


@pytest.mark.parametrize('collection', ['.hidden', '_internal', '-dash'])
def test_a_connection_collection_must_start_with_a_letter_or_digit(warnings, collection):
    search_validator.check_opensearch({'auth': 'connection', 'host': '', 'collection': collection})

    assert warnings == [
        'Collection name must start with a lowercase letter or a digit on an OpenSearch connection: '
        'the connection reaches no hidden or system index'
    ]


@pytest.mark.parametrize(
    'config',
    [
        {'auth': 'basic', 'host': 'localhost:9200', 'collection': '.hidden', 'username': 'admin'},
        {'auth': 'none', 'host': 'localhost:9200', 'collection': '.hidden'},
    ],
    ids=['basic', 'none'],
)
def test_the_old_modes_may_still_name_a_dot_collection(warnings, config):
    search_validator.check_opensearch(config)

    assert warnings == []


def test_the_old_modes_still_require_a_host(warnings):
    search_validator.check_opensearch({'auth': 'none', 'host': '', 'collection': 'docs'})

    assert warnings == ['Host is required for OpenSearch']
