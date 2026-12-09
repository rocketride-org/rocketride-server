# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The HTTP Request tool on an HTTP API connection: the credential the server holds, sent only to its origin.

``authType`` "connection" asks the server for the node's ``http`` connection when the control starts, keeps its
credential and origin on the IGlobal, and holds every call's final URL to that origin before the credential is
attached (``ai.common.utils.ConnectionOrigin``). Every other ``authType``, and every stored configuration from
before, asks for no connection and runs exactly as before.

Each refused URL is shown twice: the node refuses it with the connection's origin, and the same request without the
origin (what the node did before the check) sends the credential there. Nothing reaches a network: the transport
is captured (``_capture_transport``).
"""

from __future__ import annotations

import json
import types
from pathlib import Path

import pytest

from .test_config_auth import _capture_transport, _control, _instance

SERVICES = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'tool_http_request' / 'services.json'

#: The connection the server hands the node in these tests: a bearer token for one API, under /v2
CONNECTION = {
    'apiUrl': 'https://api.example.com/v2',
    'apiAuth': 'bearer',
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


def test_the_service_declares_an_http_connection_for_the_connection_mode_only():
    services = _services()
    block = services['credentials']
    assert block['type'] == 'http' and block['label'] and block['description']
    assert block['when'] == {'authType': ['connection']}
    definitions = services['propertyDefinitions']
    assert all(name in definitions for name in block['properties'])
    assert definitions['http_request.apiToken']['secret'] is True
    assert definitions['http_request.apiPassword']['secret'] is True
    assert definitions['http_request.apiUrl']['required'] is True
    # The selector gains the connection; every mode a stored pipeline can hold keeps its fields and the default
    [selector] = [p for p in services['properties'] if isinstance(p, dict) and p.get('name') == 'authType']
    assert selector['default'] == 'none'
    assert selector['enum']['connection'] == {'title': 'HTTP API connection (Settings > Agent Connections)'}
    assert selector['enum']['bearer']['properties'] == ['http_request.authToken']
    assert selector['enum']['basic']['properties'] == ['http_request.authUsername', 'http_request.authPassword']
    assert selector['enum']['api_key']['properties'] == ['http_request.authHeaderName', 'http_request.authHeaderValue']


# ==== Every stored configuration runs as before ======================================


@pytest.mark.parametrize(
    'cfg, auth_type',
    [
        ({}, None),
        ({'authType': 'none'}, None),
        (
            {
                'authType': 'bearer',
                'authToken': 'ghp_config',
                'urlWhitelist': [{'whitelistPattern': r'^https://api\.github\.com(?:/|$)'}],
            },
            'bearer',
        ),
        (
            {
                'authType': 'basic',
                'authUsername': 'u',
                'authPassword': 'p',
                'urlWhitelist': [{'whitelistPattern': r'^https://api\.github\.com(?:/|$)'}],
            },
            'basic',
        ),
        (
            {
                'authType': 'api_key',
                'authHeaderName': 'X-API-Key',
                'authHeaderValue': 'k',
                'urlWhitelist': [{'whitelistPattern': r'^https://api\.github\.com(?:/|$)'}],
            },
            'api_key',
        ),
    ],
)
def test_an_untouched_stored_configuration_asks_for_no_connection_and_starts_as_before(
    node_modules, monkeypatch, cfg, auth_type
):
    _http_client, iglobal, _iinstance = node_modules
    asked = _server(monkeypatch, iglobal, refusal=AssertionError('no connection may be asked for'))
    control = _control(iglobal, cfg)
    assert asked == []
    assert control.origin is None and 'origin' not in control.__dict__
    assert (control.config_auth or {}).get('type') == auth_type


def test_a_key_mode_still_needs_its_pinned_whitelist(node_modules, monkeypatch):
    _http_client, iglobal, _iinstance = node_modules
    _server(monkeypatch, iglobal, refusal=AssertionError('no connection may be asked for'))
    with pytest.raises(ValueError, match='URL whitelist is empty'):
        _control(iglobal, {'authType': 'bearer', 'authToken': 't'})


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
    basic = {'apiUrl': 'https://api.example.com', 'apiAuth': 'basic', 'apiUsername': 'svc', 'apiPassword': 'pw'}
    control, _asked = _connected(monkeypatch, iglobal, basic)
    _call(iinstance, control, 'https://api.example.com/anything')
    assert sent['auth'] is not None and (sent['auth'].username, sent['auth'].password) == ('svc', 'pw')
    sent.clear()
    keyed = {'apiUrl': 'https://api.example.com', 'apiAuth': 'api_key', 'apiHeaderName': 'X-API-Key', 'apiToken': 'k1'}
    control, _asked = _connected(monkeypatch, iglobal, keyed)
    _call(iinstance, control, 'https://api.example.com/anything')
    assert sent['headers']['X-API-Key'] == 'k1'


@pytest.mark.parametrize(
    'url, why',
    [
        ('https://other.example.com/v2/users', "connection's server"),
        ('https://eu.api.example.com/v2/users', "connection's server"),
        ('https://api.example.com.evil.test/v2/users', "connection's server"),
        ('https://аpi.example.com/v2/users', "connection's server"),
        ('https://api.example.com:8443/v2/users', "connection's server"),
        ('http://api.example.com/v2/users', 'https'),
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
    # connection's token to that URL
    if url.startswith('https://'):
        http_client.execute_request(url=url, method='GET', auth=control.config_auth)
        assert sent and sent['headers']['Authorization'] == 'Bearer conn-token-1234'


def test_a_path_parameter_cannot_climb_out_of_the_connections_path(node_modules, monkeypatch):
    http_client, iglobal, iinstance = node_modules
    sent = _capture_transport(monkeypatch, http_client)
    control, _asked = _connected(monkeypatch, iglobal)
    with pytest.raises(ValueError):
        _call(iinstance, control, 'https://api.example.com/v2/{part}', path_params={'part': '../admin'})
    assert sent == {}


def test_per_call_credentials_are_refused_on_the_connection(node_modules, monkeypatch):
    http_client, iglobal, iinstance = node_modules
    sent = _capture_transport(monkeypatch, http_client)
    control, _asked = _connected(monkeypatch, iglobal)
    with pytest.raises(ValueError, match='per-call credentials'):
        _call(iinstance, control, 'https://api.example.com/v2/x', auth={'type': 'bearer', 'bearer': {'token': 'own'}})
    assert sent == {}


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
        ({**CONNECTION, 'apiUrl': 'http://api.example.com'}, 'https'),
        ({**CONNECTION, 'apiUrl': 'https://user:pw@api.example.com'}, 'user name or password'),
        ({**CONNECTION, 'apiUrl': ''}, 'not a URL'),
        ({**CONNECTION, 'apiToken': ''}, 'token is empty'),
        ({**CONNECTION, 'apiAuth': 'digest'}, 'credential type must be one of'),
        ({**CONNECTION, 'apiAuth': 'basic'}, 'user name is empty'),
        ({**CONNECTION, 'apiAuth': 'api_key'}, 'names no header'),
        ({**CONNECTION, 'apiAuth': 'api_key', 'apiHeaderName': 'Host'}, 'cannot be Host'),
        ({**CONNECTION, 'apiAuth': 'api_key', 'apiHeaderName': 'Connection'}, 'cannot be Connection'),
        ({**CONNECTION, 'apiAuth': 'api_key', 'apiHeaderName': 'transfer-encoding'}, 'cannot be transfer-encoding'),
        ({**CONNECTION, 'apiAuth': 'api_key', 'apiHeaderName': 'Upgrade'}, 'cannot be Upgrade'),
        ({**CONNECTION, 'apiAuth': 'api_key', 'apiHeaderName': 'Proxy-Authorization'}, 'cannot be Proxy'),
        ({**CONNECTION, 'apiAuth': 'api_key', 'apiHeaderName': 'X Bad'}, 'not a valid HTTP header name'),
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
