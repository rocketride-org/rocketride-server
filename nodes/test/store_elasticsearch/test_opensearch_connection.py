# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
OpenSearch always reaches its server on its OpenSearch connection, whose credential mode says how it signs in.

Every start asks the server for the node's ``opensearch`` connection and builds the client, held on the IGlobal
instance, on the connection's URL, trusting the connection's own CA beside the usual roots. In the connection's
``basic`` mode the client signs in with the mode's user and password, over HTTPS; in its ``none`` mode it sends no
login. The node holds no host, no authentication choice and no login. Nothing reaches a network: the client is a
stand-in.
"""

from __future__ import annotations

import ssl
import sys
import types
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import rocketlib
from rocketlib.config import ConfigError, resolveConfig

from nodes.store_elasticsearch.backend import normalize_opensearch_host
from nodes.store_elasticsearch.IGlobal import IGlobal

from ..framework.discovery import _parse_service_json
from .test_connection import NODE

#: The connection the server hands the node in these tests, in its basic mode. Fields are given as the node is
#: handed them: the mode, the URL every mode shares, and the mode's own fields by short name
CONNECTION = {
    'url': 'search.corp.example:9200',
    'credentialMode': 'basic',
    'username': 'svc',
    'password': ' conn pass ',
}

#: A connection in its none mode: a URL and no login, for a server that takes none
NO_LOGIN = {'url': 'localhost:9200', 'credentialMode': 'none'}


def _resolve(conn_config):
    """Resolve a node config exactly as IGlobal.beginGlobal() would."""
    return resolveConfig(rocketlib.getServiceSchema('rocketride.opensearch'), conn_config)


def _resolved(**more):
    """A resolved config written by hand: the resolver refuses a host, an authentication or a login the node holds."""
    config = {'collection': 'docs', 'mode': 'index'}
    config.update(search=False, **more)
    return config


def _iglobal(conn_config=None):
    glb = IGlobal.__new__(IGlobal)
    glb.glb = SimpleNamespace(logicalType='rocketride.opensearch', connConfig=conn_config or {})
    glb.IEndpoint = MagicMock()
    return glb


def _server(monkeypatch, fields=None, *, refusal=None):
    """The node's server: hands ``fields`` as its connection (or raises ``refusal``); returns the types it was asked."""
    asked: list = []

    def credentials(type, scopes=()):  # noqa: A002 - rocketlib's own name
        asked.append(type)
        if refusal is not None:
            raise refusal
        return types.SimpleNamespace(type=type, fields=dict(fields if fields is not None else CONNECTION))

    monkeypatch.setattr(IGlobal, 'server', types.SimpleNamespace(credentials=credentials), raising=False)
    return asked


@pytest.fixture
def opensearch_client(monkeypatch):
    """A stand-in OpenSearchClient class, installed where the node imports it."""
    client = MagicMock()
    module = types.ModuleType('nodes.store_elasticsearch.opensearch_client')
    module.OpenSearchClient = client
    monkeypatch.setitem(sys.modules, 'nodes.store_elasticsearch.opensearch_client', module)
    return client


def _store_client(opensearch_client):
    """What the store's own client (the first built; the second is the one-attempt probe) was built with."""
    return opensearch_client.call_args_list[0].kwargs


# ==== The service file ================================================================


def test_the_node_holds_no_host_or_authentication_and_its_connection_holds_both():
    service = _parse_service_json(str(NODE / 'services.opensearch.json'))
    # The node's one selector is its store mode: no authentication choice, no host
    assert [p['name'] for p in service['properties'] if isinstance(p, dict)] == ['mode']
    assert 'opensearch.host' not in service['properties'] and 'opensearch.host' not in service['propertyDefinitions']
    assert 'host' not in ' '.join(service['tile']) and '${parameters.opensearch.collection}' in ' '.join(
        service['tile']
    )
    definitions = service['propertyDefinitions']
    # The connection: the URL and CA every mode shares, beside its credential mode, always asked for
    block = service['credentials']
    assert 'when' not in block and 'credentialModes' not in block
    assert block['properties'] == [
        'opensearch_connection.url',
        'opensearch_connection.credentialMode',
        'opensearch_connection.caCertificate',
    ]
    mode = definitions['opensearch_connection.credentialMode']
    assert (mode['name'], mode['type'], mode['default']) == ('credentialMode', 'string', 'basic')
    assert {value: choice.get('properties', []) for value, choice in mode['enum'].items()} == {
        'basic': ['opensearch_connection.username', 'opensearch_connection.password'],
        'none': [],
    }
    # The only secret is the connection's basic mode's password
    assert [name for name, field in definitions.items() if field.get('secret')] == ['opensearch_connection.password']
    assert not {'opensearch.username', 'opensearch.password'} & set(definitions)
    for required in ('url', 'username', 'password'):
        assert definitions[f'opensearch_connection.{required}']['required'] is True, required
    assert 'required' not in definitions['opensearch_connection.caCertificate']
    # The test runs on a local server that takes no login, on a connection in the none mode
    test = service['test']
    assert 'profiles' not in test
    assert test['connection'] == {'fields': {'url': 'http://localhost:9200', 'credentialMode': 'none'}}


def test_the_node_decides_by_the_same_modes_its_service_names():
    from nodes.store_elasticsearch.constants import OPENSEARCH_MODE_BASIC, OPENSEARCH_MODE_NONE

    service = _parse_service_json(str(NODE / 'services.opensearch.json'))
    mode = service['propertyDefinitions']['opensearch_connection.credentialMode']
    assert list(mode['enum']) == [OPENSEARCH_MODE_BASIC, OPENSEARCH_MODE_NONE]


@pytest.mark.parametrize(
    'stored, named',
    [
        # The node has no basic branch any more: a stored login under it is an unknown key
        ({'basic': {'password': 'own-pass'}}, 'basic'),
        ({'basic': {'username': 'admin'}}, 'basic'),
        ({'password': 'own-pass'}, 'password'),
        ({'auth': 'basic'}, 'auth'),
        ({'auth': 'none'}, 'auth'),
        ({'host': 'http://localhost:9200'}, 'host'),
    ],
    ids=['own-password', 'own-username', 'flat-password', 'auth-basic', 'auth-none', 'host'],
)
def test_a_host_login_or_authentication_the_node_no_longer_has_does_not_resolve(stored, named):
    """No conversion: a pipe saved before the move is refused, the old key named."""
    with pytest.raises(ConfigError, match=named):
        _resolve(stored)


# ==== Basic authentication: the connection's basic mode =================================


def test_basic_authentication_reads_its_login_from_the_connection_never_from_the_config(opensearch_client, monkeypatch):
    asked = _server(monkeypatch)
    glb = _iglobal({})
    # Written by hand: a host, an authentication choice and a login the node holds are never read
    glb._begin_opensearch(_resolved(host='http://node-host.example:9200', auth='none', username='admin', password='x'))
    assert asked == ['opensearch']
    built = _store_client(opensearch_client)
    # The connection's server, reached over HTTPS; its login as it holds it; never a host or login of the node's
    assert built['host'] == 'https://search.corp.example:9200' and glb.host == 'https://search.corp.example:9200'
    assert (built['username'], built['password']) == ('svc', ' conn pass ')


@pytest.mark.parametrize('stored', [{'connection': 'OpenSearch'}, {'connection': 'OpenSearch', 'collection': 'docs'}])
def test_a_stored_pipeline_naming_its_connection_asks_once_and_signs_in_only_to_its_server(
    opensearch_client, monkeypatch, stored
):
    asked = _server(monkeypatch)
    glb = _iglobal(stored)
    glb._begin_opensearch(_resolve(stored))
    assert asked == ['opensearch']
    built = _store_client(opensearch_client)
    assert built['host'] == 'https://search.corp.example:9200'
    assert (built['username'], built['password']) == ('svc', ' conn pass ')
    # The client is the instance's, not the class's, and the control's end closes and drops it
    assert glb.__dict__['client'] is opensearch_client.return_value and IGlobal.client is None
    glb._close_opensearch()
    assert glb.client is None


def test_the_connections_ca_is_trusted_beside_the_usual_roots(opensearch_client, monkeypatch):
    import nodes.store_elasticsearch.IGlobal as iglobal_module

    made = []

    def ssl_context(*, system_store=False, extra_pem=''):
        made.append(extra_pem)
        return ssl.create_default_context()

    monkeypatch.setattr(iglobal_module, 'ssl_context', ssl_context)
    ca = '-----BEGIN CERTIFICATE-----\nplaceholder\n-----END CERTIFICATE-----\n'
    _server(monkeypatch, {**CONNECTION, 'caCertificate': ca})
    stored = {}
    _iglobal(stored)._begin_opensearch(_resolve(stored))
    assert made == [ca]
    assert isinstance(_store_client(opensearch_client)['ssl_context'], ssl.SSLContext)


def test_no_connection_is_refused_naming_the_remedy(opensearch_client, monkeypatch):
    _server(monkeypatch, refusal=RuntimeError('this node has no connection chosen'))
    stored = {}
    with pytest.raises(ValueError) as refused:
        _iglobal(stored)._begin_opensearch(_resolve(stored))
    message = str(refused.value)
    assert 'no connection chosen' in message and 'Settings > Agent Connections' in message
    opensearch_client.assert_not_called()


@pytest.mark.parametrize(
    'fields, refused',
    [
        ({**CONNECTION, 'url': ' '}, "connection's URL is empty"),
        ({**CONNECTION, 'username': ''}, 'username is empty'),
        ({**CONNECTION, 'password': ''}, "OpenSearch connection's password is empty"),
    ],
    ids=['no-url', 'no-username', 'no-password'],
)
def test_an_unusable_connection_is_refused_without_quoting_its_password(
    opensearch_client, monkeypatch, fields, refused
):
    _server(monkeypatch, fields)
    stored = {}
    with pytest.raises(ValueError, match=refused) as caught:
        _iglobal(stored)._begin_opensearch(_resolve(stored))
    assert 'conn pass' not in str(caught.value)
    opensearch_client.assert_not_called()


@pytest.mark.parametrize('mode', [None, '', 'connection', 'Basic'], ids=['absent', 'empty', 'unknown', 'case'])
def test_a_connection_stating_no_authentication_the_node_knows_is_refused(opensearch_client, monkeypatch, mode):
    """No fallback: a connection with no mode is neither signed in with nor reached with no login."""
    fields = {key: value for key, value in CONNECTION.items() if key != 'credentialMode'}
    if mode is not None:
        fields['credentialMode'] = mode
    _server(monkeypatch, fields)
    with pytest.raises(ValueError, match='states no authentication this node knows') as caught:
        _iglobal({})._begin_opensearch(_resolve({}))
    assert 'conn pass' not in str(caught.value)
    opensearch_client.assert_not_called()


# ==== No authentication: the connection's none mode =====================================


def test_no_authentication_reaches_the_connections_server_with_no_login(opensearch_client, monkeypatch):
    asked = _server(monkeypatch, NO_LOGIN)
    stored = {}
    _iglobal(stored)._begin_opensearch(_resolve(stored))
    assert asked == ['opensearch']
    built = _store_client(opensearch_client)
    # A URL with no scheme is reached with http: no password travels, so nothing upgrades it
    assert (built['host'], built['username'], built['password']) == ('http://localhost:9200', None, None)


def test_no_authentication_trusts_the_connections_ca_over_https(opensearch_client, monkeypatch):
    import nodes.store_elasticsearch.IGlobal as iglobal_module

    made = []

    def ssl_context(*, system_store=False, extra_pem=''):
        made.append(extra_pem)
        return ssl.create_default_context()

    monkeypatch.setattr(iglobal_module, 'ssl_context', ssl_context)
    ca = '-----BEGIN CERTIFICATE-----\nplaceholder\n-----END CERTIFICATE-----\n'
    _server(monkeypatch, {**NO_LOGIN, 'url': 'https://search.corp.example:9200', 'caCertificate': ca})
    _iglobal({})._begin_opensearch(_resolve({}))
    assert made == [ca]
    built = _store_client(opensearch_client)
    assert (built['username'], built['password']) == (None, None)
    assert isinstance(built['ssl_context'], ssl.SSLContext)


#: A password a person wrote into an address, which no log line or error may hold
TYPED_PASSWORD = 'S3cret-typed-into-host'


def _logged(monkeypatch) -> list:
    """Every debug line the node's IGlobal writes, as text."""
    import nodes.store_elasticsearch.IGlobal as iglobal_module

    lines: list = []
    monkeypatch.setattr(iglobal_module, 'debug', lambda *args, **kwargs: lines.append(' '.join(map(str, args))))
    return lines


@pytest.mark.parametrize(
    'host',
    [
        f'https://admin:{TYPED_PASSWORD}@search.example:9200',
        f'admin:{TYPED_PASSWORD}@search.example:9200',
        f'http://admin:pa/ss{TYPED_PASSWORD}@search.example:9200',
    ],
    ids=['with-scheme', 'no-scheme', 'slash-in-password'],
)
def test_a_login_in_the_url_of_a_connection_with_no_authentication_is_refused_and_never_logged(
    opensearch_client, monkeypatch, host
):
    """No authentication sends no login: a login written into the connection's URL would be signed in with."""
    _server(monkeypatch, {**NO_LOGIN, 'url': host})
    logged = _logged(monkeypatch)
    stored = {}
    with pytest.raises(ValueError, match="OpenSearch: the OpenSearch connection's URL holds a login") as refused:
        _iglobal(stored)._begin_opensearch(_resolve(stored))
    assert "a login belongs in the connection's own user and password fields" in str(refused.value)
    assert TYPED_PASSWORD not in str(refused.value) and 'search.example' not in str(refused.value)
    assert [line for line in logged if TYPED_PASSWORD in line] == []
    opensearch_client.assert_not_called()


def test_a_login_in_the_connections_url_is_refused_at_start_and_never_logged(opensearch_client, monkeypatch):
    _server(monkeypatch, {**CONNECTION, 'url': f'https://admin:{TYPED_PASSWORD}@search.corp.example:9200'})
    logged = _logged(monkeypatch)
    stored = {}
    with pytest.raises(ValueError, match="OpenSearch: the OpenSearch connection's URL holds a login") as refused:
        _iglobal(stored)._begin_opensearch(_resolve(stored))
    assert TYPED_PASSWORD not in str(refused.value) and 'conn pass' not in str(refused.value)
    assert [line for line in logged if TYPED_PASSWORD in line] == []
    opensearch_client.assert_not_called()


# ==== The host's scheme =================================================================


@pytest.mark.parametrize('host', ['HTTP://search.example:9200', 'Http://x:9200', 'http://x:9200', 'x:9200'])
def test_with_authentication_on_an_http_host_in_any_case_is_upgraded_to_https(host):
    # A password must never travel over plain HTTP: the scheme is read in any case, and a host without one is upgraded
    assert normalize_opensearch_host(host, True).startswith('https://')


@pytest.mark.parametrize(
    'host, expected',
    [
        ('HTTP://search.example:9200', 'http://search.example:9200'),
        ('Http://x:9200', 'http://x:9200'),
        ('x:9200', 'http://x:9200'),
        ('HTTPS://x:9200', 'https://x:9200'),
    ],
)
def test_without_authentication_the_scheme_is_kept_and_lowercased(host, expected):
    assert normalize_opensearch_host(host, False) == expected


@pytest.mark.parametrize('use_auth', [True, False])
def test_a_scheme_other_than_http_or_https_is_refused_naming_the_setting_not_the_host(use_auth):
    with pytest.raises(ValueError, match="OpenSearch connection's URL must start with http:// or https://") as refused:
        normalize_opensearch_host('ftp://secret-host.example', use_auth)
    assert 'secret-host' not in str(refused.value)


def test_an_uppercase_http_connection_url_reaches_the_client_as_https(opensearch_client, monkeypatch):
    _server(monkeypatch, {**CONNECTION, 'url': 'HTTP://search.corp.example:9200'})
    stored = {}
    _iglobal(stored)._begin_opensearch(_resolve(stored))
    assert _store_client(opensearch_client)['host'] == 'https://search.corp.example:9200'


def test_a_connection_url_with_another_scheme_is_refused_naming_the_connections_url(opensearch_client, monkeypatch):
    _server(monkeypatch, {**CONNECTION, 'url': 'ftp://search.corp.example'})
    stored = {}
    with pytest.raises(ValueError, match="OpenSearch connection's URL must start with") as refused:
        _iglobal(stored)._begin_opensearch(_resolve(stored))
    assert 'search.corp' not in str(refused.value) and 'conn pass' not in str(refused.value)
    opensearch_client.assert_not_called()
