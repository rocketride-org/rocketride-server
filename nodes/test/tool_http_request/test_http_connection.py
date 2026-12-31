# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The HTTP Request tool on an HTTP API connection: the credential the server holds, sent only to its origin.

``authType`` "connection" asks the server for the node's ``http`` connection when the control starts, keeps its
credential and origin on the IGlobal, and holds every call's final URL to that origin before the credential is
attached (``ai.common.utils.ConnectionOrigin``). ``authType`` "none" (the default) holds no credential and asks for no
connection. The node holds no credential of its own: a stored bearer, Basic or API key setting is refused.

Each refused URL is shown twice: the node refuses it with the connection's origin, and the same request without the
origin (what the node did before the check) sends the credential there. Nothing reaches a network: the transport
is captured (``_capture_transport``).
"""

from __future__ import annotations

import json
import ssl
import types
from pathlib import Path

import pytest
from rocketlib.config import ConfigError, NodeInfo, resolveConfig
from rocketlib.process import ProcessApi

from test_config_auth import _capture_transport, _control, _instance

SERVICES = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'tool_http_request' / 'services.json'

#: The connection the server hands the node in these tests: a bearer token for one API, under /v2
CONNECTION = {
    'apiUrl': 'https://api.example.com/v2',
    'credentialMode': 'bearer',
    'apiToken': 'conn-token-1234',
}


def _services() -> dict:
    """The node's services.json: JSON with ``//`` comment lines."""
    lines = [line for line in SERVICES.read_text(encoding='utf-8').splitlines() if not line.strip().startswith('//')]
    return json.loads('\n'.join(lines))


def _server(monkeypatch, iglobal, fields=None, *, refusal=None):
    """The node's server: hands ``fields`` as its connection (or raises ``refusal``); returns the calls it got."""
    asked: list = []

    def credentials(type, scopes=()):  # noqa: A002 - rocketlib's own name
        asked.append(type)
        if refusal is not None:
            raise refusal
        return types.SimpleNamespace(type=type, fields=dict(fields if fields is not None else CONNECTION))

    monkeypatch.setattr(iglobal.IGlobal, 'server', types.SimpleNamespace(credentials=credentials), raising=False)
    return asked


def _connected(monkeypatch, iglobal, fields=None, **cfg):
    """A control started on the connection mode; returns it and the server's calls."""
    asked = _server(monkeypatch, iglobal, fields)
    return _control(iglobal, {'authType': 'connection', **cfg}), asked


def _call(iinstance, control, url, **args):
    guardrails = control.guardrails(control.config.overlay(None))
    return _instance(iinstance, guardrails).http_request({'url': url, 'method': 'GET', **args})


# ==== The service file ==============================================================


def _resolve(stored: dict):
    """The engine's resolution of a stored config of the node, through its services file."""
    import rocketlib

    schema = rocketlib.getServiceSchema('rocketride.tool_http_request')
    assert schema is not None, 'rocketride.tool_http_request is not registered with the engine'
    node = NodeInfo(
        id='node_1',
        name='node_1',
        provider='rocketride.tool_http_request',
        physicalType='python',
        capabilities=0,
        controlId='control-1',
    )
    return resolveConfig(schema, dict(stored), node=node)


def test_the_service_offers_no_authentication_or_an_http_connection_and_no_credential_of_its_own():
    services = _services()
    block = services['credentials']
    assert block['type'] == 'http' and block['label'] == 'HTTP API' and block['description']
    assert block['when'] == {'authType': ['connection']}
    definitions = services['propertyDefinitions']
    assert all(name in definitions for name in block['properties'])
    # The URL, the secret headers and the CA every credential mode shares; the mode holds the credential itself
    assert block['properties'] == [
        'http_request.apiUrl',
        'http_request.credentialMode',
        'http_request.apiHeaders',
        'http_request.caCertificate',
    ]
    selector = definitions['http_request.credentialMode']
    assert selector['name'] == 'credentialMode' and selector['default'] == 'bearer'
    assert {mode: branch['properties'] for mode, branch in selector['enum'].items()} == {
        'bearer': ['http_request.bearer.apiToken'],
        'basic': ['http_request.apiUsername', 'http_request.apiPassword'],
        'apiKey': ['http_request.apiHeaderName', 'http_request.apiKey.apiToken'],
    }
    mode_fields = [name for branch in selector['enum'].values() for name in branch['properties']]
    assert all(name in definitions for name in mode_fields)
    # The old flat selector and its shared token field are gone
    assert 'http_request.apiAuth' not in definitions and 'http_request.apiToken' not in definitions
    for name in ('bearer.apiToken', 'apiKey.apiToken', 'apiPassword'):
        assert definitions[f'http_request.{name}']['secret'] is True, name
    assert definitions['http_request.apiPassword']['trim'] is False
    assert definitions['http_request.apiUrl']['required'] is True
    # The connection's own CA: plain, optional, the last of its fields
    assert block['properties'][-1] == 'http_request.caCertificate'
    assert definitions['http_request.caCertificate'].get('secret') is not True
    assert not definitions['http_request.caCertificate'].get('required')
    # The selector keeps no authentication (the default) and the connection; no credential is the node's own
    [selector] = [p for p in services['properties'] if isinstance(p, dict) and p.get('name') == 'authType']
    assert selector['default'] == 'none'
    assert list(selector['enum']) == ['none', 'connection']
    assert selector['enum']['connection'] == {'title': 'HTTP API connection (Settings > Agent Connections)'}
    removed = ('authToken', 'authUsername', 'authPassword', 'authHeaderName', 'authHeaderValue')
    assert [name for name in removed if f'http_request.{name}' in definitions] == []
    # The connection's secret headers: secret, optional, one "Name: value" per line
    assert 'http_request.apiHeaders' in block['properties']
    headers = definitions['http_request.apiHeaders']
    assert headers['secret'] is True and headers['format'] == 'textarea' and not headers.get('required')
    # The plain default headers hold no secret: the description says so, points to the connection, shows no key
    said = definitions['http_request.defaultHeaders']['description']
    assert 'not secret' in said and 'HTTP API connection' in said and 'X-API-Key' in said
    connection_fields = {*block['properties'], *mode_fields}
    own_secrets = [name for name, field in definitions.items() if field.get('secret') and name not in connection_fields]
    assert own_secrets == []


@pytest.mark.parametrize(
    'stale',
    [
        {'authType': 'bearer', 'bearer': {'authToken': 'own-token-1234'}},
        {'authType': 'basic', 'basic': {'authUsername': 'u', 'authPassword': 'own-password'}},
        {'authType': 'api_key', 'api_key': {'authHeaderName': 'X-API-Key', 'authHeaderValue': 'own-key'}},
    ],
    ids=['bearer', 'basic', 'api-key'],
)
def test_a_stored_credential_of_the_nodes_own_is_refused_by_the_schema(stale):
    """Red on the services file that offered the three modes: the engine resolved each, credential and all."""
    with pytest.raises(ConfigError) as refused:
        _resolve({**stale, 'urlWhitelist': [{'whitelistPattern': r'^https://api\.github\.com(?:/|$)'}]})
    message = str(refused.value)
    assert 'own-token-1234' not in message and 'own-password' not in message and 'own-key' not in message


def test_the_stored_shape_names_the_connection():
    config = _resolve({'connection': 'HTTP API', 'authType': 'connection'})
    assert config.authType == 'connection'


# ==== No authentication ==============================================================


@pytest.mark.parametrize('cfg', [{}, {'authType': 'none'}])
def test_no_authentication_asks_for_no_connection(node_modules, monkeypatch, cfg):
    _http_client, iglobal, _iinstance = node_modules
    asked = _server(monkeypatch, iglobal, refusal=AssertionError('no connection may be asked for'))
    control = _control(iglobal, cfg)
    assert asked == []
    assert control.origin is None and 'origin' not in control.__dict__
    assert control.config_auth is None


@pytest.mark.parametrize(
    'resolved',
    [
        {'authType': 'bearer', 'authToken': 'own-token-1234'},
        {'authType': 'basic', 'authUsername': 'u', 'authPassword': 'own-password'},
        {'authType': 'api_key', 'authHeaderName': 'X-API-Key', 'authHeaderValue': 'own-key'},
    ],
    ids=['bearer', 'basic', 'api-key'],
)
def test_an_auth_type_the_node_does_not_offer_is_refused_at_start_and_nothing_is_sent(
    node_modules, monkeypatch, resolved
):
    """Red on the code that started on the node's own credential and sent it on every call."""
    _http_client, iglobal, _iinstance = node_modules
    asked = _server(monkeypatch, iglobal, refusal=AssertionError('no connection may be asked for'))
    control = object.__new__(iglobal.IGlobal)
    # A resolved config written by hand: the engine's resolution cannot hold a setting the services file dropped
    control._config_restricted = _HandConfig(
        {**resolved, 'urlWhitelist': [{'whitelistPattern': r'^https://api\.github\.com(?:/|$)'}]}
    )
    with pytest.raises(ValueError, match='authType must be one of none, connection') as refused:
        control.beginGlobal()
    message = str(refused.value)
    assert 'own-token-1234' not in message and 'own-password' not in message and 'own-key' not in message
    assert asked == [] and control.config_auth is None


class _HandConfig(dict):
    """A control's resolved config as the node reads it (``cfg.get``, ``cfg.name``), built by hand."""

    def __getattr__(self, name):
        try:
            return self[name]
        except KeyError:
            raise AttributeError(name) from None


# ==== The connection mode ============================================================


def test_the_connection_is_asked_for_once_and_held_on_the_global_until_it_ends(node_modules, monkeypatch):
    _http_client, iglobal, _iinstance = node_modules
    control, asked = _connected(monkeypatch, iglobal)
    assert asked == ['http']
    assert control.origin.url == 'https://api.example.com/v2'
    assert control.config_auth == {'type': 'bearer', 'bearer': {'token': 'conn-token-1234'}}
    # Held on the instance only, so the class (shared by every control) holds nothing
    assert iglobal.IGlobal.config_auth is None and iglobal.IGlobal.origin is None
    control.endGlobal()
    assert control.config_auth is None and control.origin is None
    assert asked == ['http']


def test_a_call_on_the_connection_reaches_its_server_with_its_bearer_token(node_modules, monkeypatch):
    http_client, iglobal, iinstance = node_modules
    sent = _capture_transport(monkeypatch, http_client)
    control, _asked = _connected(monkeypatch, iglobal)
    assert _call(iinstance, control, 'https://api.example.com/v2/users/7', query_params={'a': '1'}) == {
        'status_code': 200
    }
    assert sent['url'].startswith('https://api.example.com/v2/users/7')
    assert sent['headers']['Authorization'] == 'Bearer conn-token-1234'


def test_a_basic_connection_and_an_api_key_connection_are_sent_as_their_types(node_modules, monkeypatch):
    http_client, iglobal, iinstance = node_modules
    sent = _capture_transport(monkeypatch, http_client)
    basic = {'apiUrl': 'https://api.example.com', 'credentialMode': 'basic', 'apiUsername': 'svc', 'apiPassword': 'pw'}
    control, _asked = _connected(monkeypatch, iglobal, basic)
    _call(iinstance, control, 'https://api.example.com/anything')
    assert sent['auth'] is not None and (sent['auth'].username, sent['auth'].password) == ('svc', 'pw')
    sent.clear()
    keyed = {
        'apiUrl': 'https://api.example.com',
        'credentialMode': 'apiKey',
        'apiHeaderName': 'X-API-Key',
        'apiToken': 'k1',
    }
    control, _asked = _connected(monkeypatch, iglobal, keyed)
    _call(iinstance, control, 'https://api.example.com/anything')
    assert sent['headers']['X-API-Key'] == 'k1'


def test_a_basic_connections_password_is_sent_with_its_spaces(node_modules, monkeypatch):
    # Failing first: the password was read stripped, so ' p w ' went out as 'p w' and a password whose spaces are
    # part of it could not sign in, though the connection keeps it as typed ("trim": false)
    http_client, iglobal, iinstance = node_modules
    sent = _capture_transport(monkeypatch, http_client)
    basic = {
        'apiUrl': 'https://api.example.com',
        'credentialMode': 'basic',
        'apiUsername': 'svc',
        'apiPassword': ' p w ',
    }
    control, _asked = _connected(monkeypatch, iglobal, basic)
    _call(iinstance, control, 'https://api.example.com/anything')
    assert (sent['auth'].username, sent['auth'].password) == ('svc', ' p w ')
    # An empty password is still a password the connection may hold
    sent.clear()
    control, _asked = _connected(monkeypatch, iglobal, {**basic, 'apiPassword': ''})
    _call(iinstance, control, 'https://api.example.com/anything')
    assert (sent['auth'].username, sent['auth'].password) == ('svc', '')


@pytest.mark.parametrize(
    'url, why',
    [
        ('https://other.example.com/v2/users', "connection's server"),
        ('https://eu.api.example.com/v2/users', "connection's server"),
        ('https://api.example.com.evil.test/v2/users', "connection's server"),
        ('https://аpi.example.com/v2/users', "connection's server"),
        ('https://api.example.com:8443/v2/users', "connection's server"),
        ('http://api.example.com/v2/users', "connection's server"),
        ('https://api.example.com/v1/users', "connection's path"),
        ('https://api.example.com/v20/users', "connection's path"),
        ('https://api.example.com/admin', "connection's path"),
    ],
)
def test_a_url_off_the_connections_origin_is_refused_before_anything_is_sent(node_modules, monkeypatch, url, why):
    http_client, iglobal, iinstance = node_modules
    sent = _capture_transport(monkeypatch, http_client)
    resolved: list = []
    monkeypatch.setattr(http_client, '_validate_public_url', lambda u: resolved.append(u) or ())
    control, _asked = _connected(monkeypatch, iglobal)
    with pytest.raises(ValueError, match=why):
        _call(iinstance, control, url)
    assert sent == {} and resolved == []

    # The red half: the same request without the origin, as the sender ran before the check, carries the
    # connection's token to that URL (plain http included: the key of an https connection would travel unencrypted)
    http_client.execute_request(url=url, method='GET', auth=control.config_auth, process=ProcessApi())
    assert sent and sent['headers']['Authorization'] == 'Bearer conn-token-1234'


def test_an_http_connections_token_goes_only_to_its_http_origin(node_modules, monkeypatch):
    http_client, iglobal, iinstance = node_modules
    sent = _capture_transport(monkeypatch, http_client)
    control, _asked = _connected(monkeypatch, iglobal, {**CONNECTION, 'apiUrl': 'http://api.example.com:8080/v2'})
    assert control.origin.url == 'http://api.example.com:8080/v2'
    _call(iinstance, control, 'http://api.example.com:8080/v2/users')
    assert sent['url'].startswith('http://api.example.com:8080/v2/users')
    assert sent['headers']['Authorization'] == 'Bearer conn-token-1234'
    # The same host and port over https, and http on its own port 80, are other origins: nothing is sent there
    for url in ('https://api.example.com:8080/v2/users', 'http://api.example.com/v2/users'):
        sent.clear()
        with pytest.raises(ValueError, match="connection's server"):
            _call(iinstance, control, url)
        assert sent == {}


def test_a_login_in_the_connections_url_is_accepted_and_never_shown(node_modules, monkeypatch):
    http_client, iglobal, iinstance = node_modules
    sent = _capture_transport(monkeypatch, http_client)
    control, _asked = _connected(
        monkeypatch, iglobal, {**CONNECTION, 'apiUrl': 'https://svc:hunter2-login@api.example.com/v2'}
    )
    # The login is no part of the origin: the origin's URL leaves it out, and a call on the server is sent
    assert control.origin.url == 'https://api.example.com/v2'
    _call(iinstance, control, 'https://api.example.com/v2/users')
    assert sent['headers']['Authorization'] == 'Bearer conn-token-1234'
    # A refusal names the origin, never the login
    sent.clear()
    with pytest.raises(ValueError, match="connection's server") as refused:
        _call(iinstance, control, 'https://other.example.com/v2/users')
    assert 'https://api.example.com/v2' in str(refused.value)
    assert 'hunter2-login' not in str(refused.value) and 'svc:' not in str(refused.value)
    assert sent == {}


def test_a_call_url_with_a_login_is_still_refused_on_the_connection_without_quoting_it(node_modules, monkeypatch):
    # The tool's own rule for every mode: a call's URL carries no user name or password (requests would turn one into
    # an Authorization header in place of the connection's). The origin check accepts a login; this rule still holds
    http_client, iglobal, iinstance = node_modules
    sent = _capture_transport(monkeypatch, http_client)
    control, _asked = _connected(monkeypatch, iglobal)
    with pytest.raises(ValueError, match='userinfo') as refused:
        _call(iinstance, control, 'https://eve:hunter2-call@api.example.com/v2/users')
    assert 'hunter2-call' not in str(refused.value)
    assert sent == {}


def test_a_path_parameter_cannot_climb_out_of_the_connections_path(node_modules, monkeypatch):
    http_client, iglobal, iinstance = node_modules
    sent = _capture_transport(monkeypatch, http_client)
    control, _asked = _connected(monkeypatch, iglobal)
    with pytest.raises(ValueError):
        _call(iinstance, control, 'https://api.example.com/v2/:part', path_params={'part': '../admin'})
    assert sent == {}


def test_per_call_credentials_are_refused_on_the_connection(node_modules, monkeypatch):
    http_client, iglobal, iinstance = node_modules
    sent = _capture_transport(monkeypatch, http_client)
    control, _asked = _connected(monkeypatch, iglobal)
    with pytest.raises(ValueError, match='per-call credentials'):
        _call(iinstance, control, 'https://api.example.com/v2/x', auth={'type': 'bearer', 'bearer': {'token': 'own'}})
    assert sent == {}


#: A bearer connection that also holds two secret headers
HEADERS_CONNECTION = {**CONNECTION, 'apiHeaders': 'X-Tenant-Key: conn-hdr-secret-5\nX-Region:  eu \n'}


def test_a_secret_header_from_the_connection_reaches_its_server_and_no_other(node_modules, monkeypatch):
    """Red on the code whose connection held one credential: a second key could only be a plain default header."""
    http_client, iglobal, iinstance = node_modules
    sent = _capture_transport(monkeypatch, http_client)
    control, _asked = _connected(
        monkeypatch,
        iglobal,
        HEADERS_CONNECTION,
        defaultHeaders=[
            {'headerName': 'x-region', 'headerValue': 'us'},
            {'headerName': 'Accept', 'headerValue': '*/*'},
        ],
    )
    _call(iinstance, control, 'https://api.example.com/v2/users')
    # A name in both is the connection's, whatever its case; the plain default stays beside it
    assert sent['headers'].get('X-Tenant-Key') == 'conn-hdr-secret-5'
    assert sent['headers'].get('X-Region') == 'eu' and 'x-region' not in sent['headers']
    assert sent['headers']['Accept'] == '*/*'
    assert sent['headers']['Authorization'] == 'Bearer conn-token-1234'
    # Off the connection's origin, nothing is sent at all
    sent.clear()
    with pytest.raises(ValueError, match="connection's server"):
        _call(iinstance, control, 'https://other.example.com/v2/users')
    assert sent == {}


def test_a_call_cannot_replace_a_secret_header_of_the_connection(node_modules, monkeypatch):
    """Red on the code that let a call's own header of that name travel in place of the connection's."""
    http_client, iglobal, iinstance = node_modules
    sent = _capture_transport(monkeypatch, http_client)
    control, _asked = _connected(monkeypatch, iglobal, HEADERS_CONNECTION)
    with pytest.raises(ValueError, match='per-call credentials'):
        _call(iinstance, control, 'https://api.example.com/v2/users', headers={'x-tenant-key': 'own-call-key'})
    assert sent == {}


@pytest.mark.parametrize(
    'text, why',
    [
        ('X-Tenant-Key conn-hdr-secret-5', 'line 1'),
        ('X-Ok: 1\nBad Name: conn-hdr-secret-5', 'line 2'),
        ('Authorization: Basic conn-hdr-secret-5', 'Authorization'),
        ('Host: conn-hdr-secret-5.example', 'Host'),
    ],
)
def test_malformed_or_reserved_secret_headers_fail_the_start_naming_no_value(node_modules, monkeypatch, text, why):
    _http_client, iglobal, _iinstance = node_modules
    with pytest.raises(ValueError, match=why) as refused:
        _connected(monkeypatch, iglobal, {**CONNECTION, 'apiHeaders': text})
    assert 'conn-hdr-secret-5' not in str(refused.value)


@pytest.mark.parametrize('name', ['Proxy-Authorization', 'Cookie', 'X-API-Key', 'api-key', 'X-Auth-Token'])
def test_a_plain_default_header_named_as_a_credential_is_refused_pointing_to_the_connection(node_modules, name):
    """Red on the code that kept an X-API-Key, Api-Key or X-Auth-Token default header in the pipeline's settings."""
    _http_client, iglobal, _iinstance = node_modules
    with pytest.raises(ValueError, match='HTTP API connection') as refused:
        iglobal.IGlobal._build_default_headers(
            {'defaultHeaders': [{'headerName': name, 'headerValue': 'own-hdr-secret'}]}
        )
    assert 'own-hdr-secret' not in str(refused.value)


def test_a_whitelist_on_the_connection_narrows_it_and_default_headers_need_no_pinned_whitelist(
    node_modules, monkeypatch
):
    http_client, iglobal, iinstance = node_modules
    sent = _capture_transport(monkeypatch, http_client)
    control, _asked = _connected(
        monkeypatch, iglobal, urlWhitelist=[{'whitelistPattern': r'^https://api\.example\.com/v2/users(?:/|$)'}]
    )
    _call(iinstance, control, 'https://api.example.com/v2/users/1')
    assert sent['headers']['Authorization'] == 'Bearer conn-token-1234'
    sent.clear()
    with pytest.raises(ValueError, match='does not match'):
        _call(iinstance, control, 'https://api.example.com/v2/orders/1')
    assert sent == {}


def test_no_connection_is_refused_naming_what_to_do(node_modules, monkeypatch):
    _http_client, iglobal, _iinstance = node_modules
    _server(monkeypatch, iglobal, refusal=RuntimeError('this node has no connection of type http'))
    with pytest.raises(ValueError, match='Agent Connections') as refused:
        _control(iglobal, {'authType': 'connection'})
    assert 'no connection of type http' in str(refused.value)


@pytest.mark.parametrize(
    'fields, why',
    [
        ({**CONNECTION, 'apiUrl': 'ftp://api.example.com'}, 'http or https'),
        ({**CONNECTION, 'apiUrl': ''}, 'not a URL'),
        ({**CONNECTION, 'apiToken': ''}, 'token is empty'),
        ({**CONNECTION, 'credentialMode': 'digest'}, 'credential type must be one of'),
        # The mode is stored on the connection, never taken from a default; the old selector's value is no mode
        ({k: v for k, v in CONNECTION.items() if k != 'credentialMode'}, 'credential type must be one of'),
        ({**CONNECTION, 'credentialMode': 'api_key', 'apiHeaderName': 'X-API-Key'}, 'credential type must be one of'),
        ({**CONNECTION, 'credentialMode': None, 'apiAuth': 'bearer'}, 'credential type must be one of'),
        ({**CONNECTION, 'credentialMode': 'basic'}, 'user name is empty'),
        ({**CONNECTION, 'credentialMode': 'apiKey'}, 'names no header'),
        ({**CONNECTION, 'credentialMode': 'apiKey', 'apiHeaderName': 'Host'}, 'cannot be Host'),
        ({**CONNECTION, 'credentialMode': 'apiKey', 'apiHeaderName': 'Connection'}, 'cannot be Connection'),
        (
            {**CONNECTION, 'credentialMode': 'apiKey', 'apiHeaderName': 'transfer-encoding'},
            'cannot be transfer-encoding',
        ),
        ({**CONNECTION, 'credentialMode': 'apiKey', 'apiHeaderName': 'Upgrade'}, 'cannot be Upgrade'),
        ({**CONNECTION, 'credentialMode': 'apiKey', 'apiHeaderName': 'Proxy-Authorization'}, 'cannot be Proxy'),
        ({**CONNECTION, 'credentialMode': 'apiKey', 'apiHeaderName': 'X Bad'}, 'not a valid HTTP header name'),
    ],
)
def test_a_connection_that_cannot_be_used_fails_the_start_without_quoting_its_secret(
    node_modules, monkeypatch, fields, why
):
    _http_client, iglobal, _iinstance = node_modules
    _server(monkeypatch, iglobal, fields)
    with pytest.raises(ValueError, match=why) as refused:
        _control(iglobal, {'authType': 'connection'})
    assert 'conn-token-1234' not in str(refused.value)


# ==== A connection that gives its own CA ============================================

#: A connection's CA in these tests (never parsed: the trust helper is a stand-in here)
CA_PEM = '-----BEGIN CERTIFICATE-----\nMIIBszCCAVmgAwIBAgIUQ2E=\n-----END CERTIFICATE-----\n'


def _outbound_stand_in(monkeypatch):
    """The trust helper as the node imports it: the pinned roots' text, and the sentence for an untrusted chain."""
    outbound = types.ModuleType('ai.common.utils.outbound')
    outbound.asked = []

    def connection_roots_pem(ca_pem='', *, base='certifi', pinned=False):
        outbound.asked.append((ca_pem, pinned))
        return f'PINNED ROOTS\n{ca_pem}'

    outbound.connection_roots_pem = connection_roots_pem
    # As the real helper writes a call's keywords: the file to verify against, or nothing without one
    outbound.connection_requests_kwargs = lambda ca_file: {'verify': ca_file} if ca_file else {}

    def connection_context(ca_pem='', *, base='system', pinned=False):
        # A context of the real type, recorded with what it was asked for (the real helper's is test_ssl_pinned's)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        outbound.contexts.append((ca_pem, pinned, context))
        return context

    outbound.contexts = []
    outbound.connection_context = connection_context
    outbound.pinned_refusal = lambda error, ca_pem: 'NOT SIGNED BY THE CONNECTION CA' if ca_pem.strip() else None
    monkeypatch.setitem(__import__('sys').modules, 'ai.common.utils.outbound', outbound)
    return outbound


def test_a_connection_with_its_own_ca_verifies_every_call_against_it_and_the_operators_only(node_modules, monkeypatch):
    http_client, iglobal, iinstance = node_modules
    outbound = _outbound_stand_in(monkeypatch)
    sent = _capture_transport(monkeypatch, http_client)
    control, _asked = _connected(monkeypatch, iglobal, {**CONNECTION, 'caCertificate': CA_PEM})
    # The pinned roots, written once for this control: the connection's CA and the operator's, no public root
    assert outbound.asked == [(CA_PEM, True)]
    bundle = Path(control.ca_bundle)
    assert bundle.read_text(encoding='ascii') == f'PINNED ROOTS\n{CA_PEM}'
    assert iglobal.IGlobal.ca_bundle is None
    _call(iinstance, control, 'https://api.example.com/v2/users')
    assert sent['verify'] == str(bundle)
    # And the session verifies with a context pinned to the same CA: one urllib3 built from the file would trust the
    # machine's store beside it once the process has switched to the OS trust store
    [(asked_ca, pinned, context)] = outbound.contexts
    assert (asked_ca, pinned) == (CA_PEM, True) and sent['context'] is context
    # Gone with the control
    control.endGlobal()
    assert not bundle.exists() and control.ca_bundle is None and control.ca_pem == ''


def test_a_start_that_fails_after_the_ca_file_is_written_removes_it(node_modules, monkeypatch, tmp_path):
    # Failing first: a step after the connection was fetched failed the start after the CA file was written (a rate
    # limit _limit refuses, such as an empty one the resolver lets through; stood in for here so the case does not
    # rest on what the resolver passes), and since a failed start gets no endGlobal, each retry left another file
    _http_client, iglobal, _iinstance = node_modules
    _outbound_stand_in(monkeypatch)
    real = iglobal.tempfile.NamedTemporaryFile
    created: list = []

    def in_tmp(*args, **kwargs):
        out = real(*args, dir=tmp_path, **kwargs)
        created.append(Path(out.name))
        return out

    def refused_limit(self, config):
        raise ValueError('rateLimitPerSecond must be a whole number of zero or more')

    monkeypatch.setattr(iglobal.tempfile, 'NamedTemporaryFile', in_tmp)
    monkeypatch.setattr(iglobal.IGlobal, '_build_rate_limits', refused_limit)
    with pytest.raises(ValueError, match='rateLimitPerSecond'):
        _connected(monkeypatch, iglobal, {**CONNECTION, 'caCertificate': CA_PEM})
    assert len(created) == 1 and not created[0].exists()


def test_a_ca_file_that_cannot_be_written_fails_the_start_and_is_not_left_behind(node_modules, monkeypatch, tmp_path):
    _http_client, iglobal, _iinstance = node_modules
    _outbound_stand_in(monkeypatch)
    real = iglobal.tempfile.NamedTemporaryFile
    created: list = []

    def full_disk(*args, **kwargs):
        """A real file on disk whose write fails, as on a full disk."""
        out = real(*args, dir=tmp_path, **kwargs)
        created.append(Path(out.name))

        def write(text):
            raise OSError(28, 'No space left on device')

        out.write = write
        return out

    monkeypatch.setattr(iglobal.tempfile, 'NamedTemporaryFile', full_disk)
    with pytest.raises(OSError, match='No space left on device'):
        _connected(monkeypatch, iglobal, {**CONNECTION, 'caCertificate': CA_PEM})
    # The start failed, so no endGlobal runs: the node removed the file it created itself
    assert len(created) == 1 and not created[0].exists()


def test_a_connection_with_no_ca_and_every_other_mode_verify_as_before(node_modules, monkeypatch):
    http_client, iglobal, iinstance = node_modules
    outbound = _outbound_stand_in(monkeypatch)
    sent = _capture_transport(monkeypatch, http_client)
    control, _asked = _connected(monkeypatch, iglobal)
    assert outbound.asked == [] and control.ca_bundle is None
    _call(iinstance, control, 'https://api.example.com/v2/users')
    assert 'verify' not in sent and 'context' not in sent and outbound.contexts == []


def test_a_server_not_signed_by_the_connections_ca_is_refused_in_words(node_modules, monkeypatch):
    import requests

    http_client, iglobal, iinstance = node_modules
    _outbound_stand_in(monkeypatch)
    monkeypatch.setattr(http_client, '_validate_public_url', lambda url: ())

    def untrusted(req_kwargs, addresses, max_body_bytes, process, context=None):
        raise requests.exceptions.SSLError('certificate verify failed: unable to get local issuer certificate')

    monkeypatch.setattr(http_client, '_request_with_validated_addresses', untrusted)
    control, _asked = _connected(monkeypatch, iglobal, {**CONNECTION, 'caCertificate': CA_PEM})
    try:
        with pytest.raises(requests.ConnectionError, match='NOT SIGNED BY THE CONNECTION CA'):
            _call(iinstance, control, 'https://api.example.com/v2/users')
    finally:
        control.endGlobal()
