# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Masky on a Masky connection: a node with no API key of its own runs on the key the server holds.

A node whose key is absent, or empty once resolved, asks the server for its ``masky`` connection when the control
starts and builds its client, held by the IGlobal instance's driver, on the connection's key and endpoint (Masky's
own API when it names none): the key goes only there, and the account's name for a caller's state is the
connection's. A base URL of the node's own beside a connection is refused. Every stored configuration with a key of
its own asks for no connection and runs exactly as before. Nothing reaches a network: ``requests`` is recorded.
"""

from __future__ import annotations

import hashlib
import json
import types

import pytest

from .test_tool_masky import KEY, IGlobalMod, FakeResp, _iglobal, _load_services, http, stubs  # noqa: F401

#: The connection the server hands the node in these tests: another key, on Masky's own API
CONNECTION = {'apikey': 'mky_CONNECTION_KEY_456'}  # gitleaks:allow -- fake key


def _server(monkeypatch, fields=None, *, refusal=None):
    """The node's server: hands ``fields`` as its connection (or raises ``refusal``); returns the types it was asked."""
    asked: list = []

    def credentials(type, scopes=()):  # noqa: A002 - rocketlib's own name
        asked.append(type)
        if refusal is not None:
            raise refusal
        return types.SimpleNamespace(type=type, fields=dict(fields if fields is not None else CONNECTION))

    monkeypatch.setattr(IGlobalMod.IGlobal, 'server', types.SimpleNamespace(credentials=credentials), raising=False)
    return asked


def _account(endpoint: str, key: str) -> str:
    return hashlib.sha256(json.dumps([endpoint, key]).encode('utf-8')).hexdigest()[:16]


# ==== The service file ================================================================


def test_the_service_declares_a_masky_connection_for_a_node_with_no_key_only():
    services = _load_services()
    block = services['credentials']
    assert block['type'] == 'masky' and block['label'] and block['description']
    assert block['when'] == {'apikey': [None]}
    assert block['properties'] == ['tool_masky_connection.apikey', 'tool_masky_connection.endpoint']
    definitions = services['propertyDefinitions']
    assert definitions['tool_masky_connection.apikey']['secret'] is True
    assert definitions['tool_masky_connection.apikey']['required'] is True
    assert 'required' not in definitions['tool_masky_connection.endpoint']
    # The node keeps its own key, secret, declaring no variable it is filled from, and its hidden base URL with
    # its default
    own = definitions['tool_masky.apikey']
    assert own['secret'] is True and 'env' not in own and own.get('optional') is True
    assert definitions['tool_masky.baseUrl']['default'] == 'https://masky.ai/api'


# ==== Every stored configuration with a key runs as before ================================


def test_a_node_with_its_own_key_asks_for_no_connection_and_starts_as_before(stubs, http, monkeypatch):  # noqa: F811
    asked = _server(monkeypatch, refusal=AssertionError('no connection may be asked for'))
    ig = _iglobal({'apikey': KEY})
    ig.beginGlobal()
    assert asked == []
    assert ig.account == _account('https://masky.ai/api', KEY)
    http['resp'] = FakeResp(200, {'voices': []})
    ig.driver._client.list_voices()
    assert http['calls'][-1]['headers']['Authorization'] == f'Bearer {KEY}'
    ig.endGlobal()


# ==== The connection mode ===============================================================


def test_a_node_with_no_key_asks_once_and_holds_the_connection_on_the_instance(stubs, http, monkeypatch):  # noqa: F811
    asked = _server(monkeypatch)
    ig = _iglobal({})
    ig.beginGlobal()
    assert asked == ['masky']
    # The client is the instance's driver's, on the connection's key; the account is named by the connection's
    assert ig.__dict__['driver'] is not None
    assert ig.__dict__['account'] == _account('https://masky.ai/api', CONNECTION['apikey'])
    assert IGlobalMod.IGlobal.driver is None and IGlobalMod.IGlobal.account == ''
    ig.endGlobal()
    assert ig.driver is None


def test_a_request_reaches_the_connections_endpoint_carrying_its_key(stubs, http, monkeypatch):  # noqa: F811
    _server(monkeypatch, {**CONNECTION, 'endpoint': 'https://staging.masky.example/api/'})
    ig = _iglobal({})
    ig.beginGlobal()
    assert ig.account == _account('https://staging.masky.example/api', CONNECTION['apikey'])
    http['resp'] = FakeResp(200, {'voices': []})
    ig.driver._client.list_voices()
    call = http['calls'][-1]
    assert call['url'] == 'https://staging.masky.example/api/voices'
    assert call['headers']['Authorization'] == f'Bearer {CONNECTION["apikey"]}'
    ig.endGlobal()


@pytest.mark.parametrize('same', ['https://masky.ai/api/', 'HTTPS://Masky.AI/api', 'https://masky.ai:443/api'])
def test_the_nodes_default_base_url_in_any_spelling_is_no_setting_of_its_own(stubs, http, monkeypatch, same):  # noqa: F811
    _server(monkeypatch)
    ig = _iglobal({'baseUrl': same})
    ig.beginGlobal()
    assert ig.account == _account('https://masky.ai/api', CONNECTION['apikey'])
    ig.endGlobal()


def test_a_base_url_of_the_nodes_own_beside_a_connection_is_refused(stubs, http, monkeypatch):  # noqa: F811
    asked = _server(monkeypatch)
    ig = _iglobal({'baseUrl': 'https://staging.masky.example/api'})
    with pytest.raises(ValueError, match="its endpoint is the connection's") as refused:
        ig.beginGlobal()
    assert asked == [] and CONNECTION['apikey'] not in str(refused.value)
    assert ig.driver is None


def test_no_connection_is_refused_naming_the_remedy(stubs, http, monkeypatch):  # noqa: F811
    _server(monkeypatch, refusal=RuntimeError('this node has no connection chosen'))
    ig = _iglobal({})
    with pytest.raises(ValueError) as refused:
        ig.beginGlobal()
    message = str(refused.value)
    assert 'no connection chosen' in message and 'Settings > Agent Connections' in message


@pytest.mark.parametrize(
    'fields, refused',
    [
        ({'apikey': ' '}, 'not configured'),
        ({'apikey': '${ROCKETRIDE_MASKY_KEY}'}, "the Masky connection's API key holds a placeholder no pipeline takes"),
        ({**CONNECTION, 'endpoint': 'http://masky.example/api'}, 'https://'),
    ],
)
def test_an_unusable_connection_is_refused_without_quoting_its_key(stubs, http, monkeypatch, fields, refused):  # noqa: F811
    _server(monkeypatch, fields)
    ig = _iglobal({})
    with pytest.raises(ValueError, match=refused) as caught:
        ig.beginGlobal()
    assert CONNECTION['apikey'] not in str(caught.value)


def test_a_connection_key_placeholder_names_the_connection_never_a_variable(stubs, http, monkeypatch):  # noqa: F811
    _server(monkeypatch, {'apikey': '${ROCKETRIDE_MASKY_KEY}'})
    ig = _iglobal({})
    with pytest.raises(ValueError) as refused:
        ig.beginGlobal()
    message = str(refused.value)
    assert "the Masky connection's API key" in message and 'Settings > Agent Connections' in message
    assert 'ROCKETRIDE_' not in message and 'variable' not in message.lower()


def test_config_warnings_are_silent_on_an_empty_key():
    """An empty key is the connection mode, which the server checks; a placeholder key still warns (test_tool_masky)."""
    from .test_tool_masky import _config_warnings

    assert _config_warnings({'apikey': ''}) == []
