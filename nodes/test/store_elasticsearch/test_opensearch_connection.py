# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
OpenSearch on an OpenSearch connection: with Authentication set to a connection, the server and login are its own.

``auth`` "connection" asks the server for the node's ``opensearch`` connection when the control starts and builds the
client, held on the IGlobal instance, on the connection's URL (over HTTPS, as basic authentication is), user and
password, trusting the connection's own CA beside the usual roots. The node's Host is not used. basic and none, and
every stored pipeline, ask for no connection and run as before. Nothing reaches a network: the client is a stand-in.
"""

from __future__ import annotations

import ssl
import sys
import types
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import rocketlib
from rocketlib.config import resolveConfig

from nodes.store_elasticsearch.backend import normalize_opensearch_host
from nodes.store_elasticsearch.IGlobal import IGlobal

from ..framework.discovery import _parse_service_json
from .test_connection import NODE

#: The connection the server hands the node in these tests
CONNECTION = {'url': 'search.corp.example:9200', 'username': 'svc', 'password': ' conn pass '}


def _resolve(conn_config):
    """Resolve a node config exactly as IGlobal.beginGlobal() would."""
    return resolveConfig(rocketlib.getServiceSchema('rocketride.opensearch'), conn_config)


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


def test_the_auth_selector_gains_the_connection_and_keeps_its_other_modes():
    service = _parse_service_json(str(NODE / 'services.opensearch.json'))
    [selector] = [p for p in service['properties'] if isinstance(p, dict) and p.get('name') == 'auth']
    assert selector['default'] == 'basic'
    assert selector['enum']['basic']['properties'] == ['opensearch.username', 'opensearch.password']
    assert 'properties' not in selector['enum']['none'] and 'properties' not in selector['enum']['connection']
    definitions = service['propertyDefinitions']
    assert definitions['opensearch_connection.password']['secret'] is True
    for required in ('url', 'username', 'password'):
        assert definitions[f'opensearch_connection.{required}']['required'] is True, required
    assert 'required' not in definitions['opensearch_connection.caCertificate']


# ==== Every stored configuration runs as before ==========================================


@pytest.mark.parametrize('stored', [{'auth': 'none'}, {'basic': {'password': 'own-pass'}}])
def test_basic_and_none_ask_for_no_connection_and_start_as_before(opensearch_client, monkeypatch, stored):
    asked = _server(monkeypatch, refusal=AssertionError('no connection may be asked for'))
    glb = _iglobal(stored)
    glb._begin_opensearch(_resolve(stored))
    assert asked == []
    built = _store_client(opensearch_client)
    if 'basic' in stored:
        assert (built['host'], built['username'], built['password']) == ('https://localhost:9200', 'admin', 'own-pass')
    else:
        assert (built['host'], built['username'], built['password']) == ('http://localhost:9200', None, None)


# ==== The connection mode ===============================================================


def test_the_connection_mode_asks_once_and_signs_in_only_to_the_connections_server(opensearch_client, monkeypatch):
    asked = _server(monkeypatch)
    stored = {'auth': 'connection', 'host': 'http://node-host.example:9200'}
    glb = _iglobal(stored)
    glb._begin_opensearch(_resolve(stored))
    assert asked == ['opensearch']
    built = _store_client(opensearch_client)
    # The connection's server, reached over HTTPS; its password as it holds it; never the node's Host
    assert built['host'] == 'https://search.corp.example:9200' and glb.host == 'https://search.corp.example:9200'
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
    stored = {'auth': 'connection'}
    _iglobal(stored)._begin_opensearch(_resolve(stored))
    assert made == [ca]
    assert isinstance(_store_client(opensearch_client)['ssl_context'], ssl.SSLContext)


def test_no_connection_is_refused_naming_the_remedy(opensearch_client, monkeypatch):
    _server(monkeypatch, refusal=RuntimeError('this node has no connection chosen'))
    stored = {'auth': 'connection'}
    with pytest.raises(ValueError) as refused:
        _iglobal(stored)._begin_opensearch(_resolve(stored))
    message = str(refused.value)
    assert 'no connection chosen' in message and 'Settings > Agent Connections' in message
    opensearch_client.assert_not_called()


@pytest.mark.parametrize(
    'fields, refused',
    [({**CONNECTION, 'url': ' '}, "connection's URL is empty"), ({**CONNECTION, 'username': ''}, 'username is empty')],
)
def test_an_unusable_connection_is_refused_without_quoting_its_password(
    opensearch_client, monkeypatch, fields, refused
):
    _server(monkeypatch, fields)
    stored = {'auth': 'connection'}
    with pytest.raises(ValueError, match=refused) as caught:
        _iglobal(stored)._begin_opensearch(_resolve(stored))
    assert 'conn pass' not in str(caught.value)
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
    with pytest.raises(ValueError, match='Host must start with http:// or https://') as refused:
        normalize_opensearch_host('ftp://secret-host.example', use_auth)
    assert 'secret-host' not in str(refused.value)


def test_an_uppercase_http_connection_url_reaches_the_client_as_https(opensearch_client, monkeypatch):
    _server(monkeypatch, {**CONNECTION, 'url': 'HTTP://search.corp.example:9200'})
    stored = {'auth': 'connection'}
    _iglobal(stored)._begin_opensearch(_resolve(stored))
    assert _store_client(opensearch_client)['host'] == 'https://search.corp.example:9200'


def test_an_uppercase_http_host_with_basic_authentication_reaches_the_client_as_https(opensearch_client, monkeypatch):
    _server(monkeypatch, refusal=AssertionError('no connection may be asked for'))
    stored = {'host': 'Http://node-host.example:9200', 'basic': {'password': 'own-pass'}}
    _iglobal(stored)._begin_opensearch(_resolve(stored))
    assert _store_client(opensearch_client)['host'] == 'https://node-host.example:9200'


def test_a_connection_url_with_another_scheme_is_refused_naming_the_connections_url(opensearch_client, monkeypatch):
    _server(monkeypatch, {**CONNECTION, 'url': 'ftp://search.corp.example'})
    stored = {'auth': 'connection'}
    with pytest.raises(ValueError, match="OpenSearch connection's URL must start with") as refused:
        _iglobal(stored)._begin_opensearch(_resolve(stored))
    assert 'search.corp' not in str(refused.value) and 'conn pass' not in str(refused.value)
    opensearch_client.assert_not_called()
