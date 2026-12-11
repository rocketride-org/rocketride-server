# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Guild on a Guild connection: a node with neither half of a trigger API key runs on the key the server holds.

Such a node asks the server for its ``guild`` connection when the control starts and opens its HTTP session, held on
the IGlobal instance, with the connection's key as Basic auth, on the connection's endpoint (Guild Cloud when it names
none), trusting the connection's own CA beside the usual roots. A base URL of the node's own beside a connection is
refused. Every stored configuration with a key of its own asks for no connection and runs exactly as before. Nothing
reaches a network.
"""

from __future__ import annotations

import types

import pytest
from ai.common.utils.outbound import MAX_CONNECTION_CA

from .test_tool_guild import _FULL_CONFIG, _gmod, _run_begin_global, _services

#: The connection the server hands the node in these tests
CONNECTION = {'keyId': 'conn-kid', 'keySecret': 'conn-ksec'}

#: The node's own settings a connection-mode node still has: where its agent lives
_PLACE = {'owner': 'acme', 'workspace': 'ws'}


def _server(monkeypatch, fields=None, *, refusal=None):
    """The node's server: hands ``fields`` as its connection (or raises ``refusal``); returns the types it was asked."""
    asked: list = []

    def credentials(type, scopes=()):  # noqa: A002 - rocketlib's own name
        asked.append(type)
        if refusal is not None:
            raise refusal
        return types.SimpleNamespace(type=type, fields=dict(fields if fields is not None else CONNECTION))

    monkeypatch.setattr(_gmod.IGlobal, 'server', types.SimpleNamespace(credentials=credentials), raising=False)
    return asked


def _sessions(monkeypatch):
    """Record what every HTTP session the node opens is opened with (key and CA), opening it as before."""
    opened: list = []
    real = _gmod.guild_client.open_http_session

    def open_http_session(key_id, key_secret, ca_pem=''):
        opened.append((key_id, key_secret, ca_pem))
        return real(key_id, key_secret)

    monkeypatch.setattr(_gmod.guild_client, 'open_http_session', open_http_session)
    return opened


# ==== The service file ================================================================


def test_the_service_declares_a_guild_connection_for_a_node_with_no_key_only():
    services = _services()
    block = services['credentials']
    assert block['type'] == 'guild' and block['label'] and block['description']
    assert block['when'] == {'apiKeyId': [None], 'apiKeySecret': [None]}
    assert block['properties'] == [
        'tool_guild_connection.keyId',
        'tool_guild_connection.keySecret',
        'tool_guild_connection.endpoint',
        'tool_guild_connection.caCertificate',
    ]
    definitions = services['propertyDefinitions']
    for half in ('keyId', 'keySecret'):
        field = definitions[f'tool_guild_connection.{half}']
        assert field['secret'] is True and field['required'] is True, half
    for optional in ('endpoint', 'caCertificate'):
        assert 'required' not in definitions[f'tool_guild_connection.{optional}'], optional
    # The node's own settings are unchanged but for the key halves, optional now
    assert definitions['tool_guild.baseUrl']['default'] == 'https://app.guild.ai'
    assert definitions['tool_guild.owner']['required'] is True and definitions['tool_guild.workspace']['required']


# ==== Every stored configuration with a key runs as before ================================


def test_a_node_with_its_own_key_asks_for_no_connection_and_starts_as_before(monkeypatch):
    asked = _server(monkeypatch, refusal=AssertionError('no connection may be asked for'))
    opened = _sessions(monkeypatch)
    g = _run_begin_global({**_FULL_CONFIG, 'baseUrl': 'https://self.example.com/'})
    assert asked == []
    assert opened == [('kid', 'ksec', '')]
    assert g.base_url == 'https://self.example.com' and g.http.auth == ('kid', 'ksec')
    g.endGlobal()


@pytest.mark.parametrize('stored', [{'apiKeyId': 'kid', 'apiKeySecret': '   '}, {'apiKeyId': ' ', 'apiKeySecret': ' '}])
def test_a_whitespace_only_key_half_starts_as_it_did_and_each_call_fails_by_name(monkeypatch, stored):
    """It passed the schema's two required halves before the connection existed: it starts, and each call fails."""
    asked = _server(monkeypatch, refusal=AssertionError('no connection may be asked for'))
    g = _run_begin_global({**_PLACE, **stored})
    assert asked == [] and g.base_url == 'https://app.guild.ai'
    with pytest.raises(ValueError, match='Guild API key is required'):
        _gmod.guild_client.call(g.http, g.base_url, 'GET', '/api/sessions/x')
    g.endGlobal()


# ==== The connection mode ===============================================================


def test_a_node_with_no_key_asks_once_and_holds_the_session_on_the_instance(monkeypatch):
    asked = _server(monkeypatch)
    opened = _sessions(monkeypatch)
    g = _run_begin_global(dict(_PLACE))
    assert asked == ['guild']
    assert opened == [('conn-kid', 'conn-ksec', '')]
    assert g.__dict__['http'].auth == ('conn-kid', 'conn-ksec')
    assert g.base_url == 'https://app.guild.ai'
    # The class holds nothing of it, and the control's end lets it go
    assert _gmod.IGlobal.http is None
    g.endGlobal()
    assert g.http is None


def test_the_connections_endpoint_and_ca_are_where_the_key_goes(monkeypatch):
    ca = '-----BEGIN CERTIFICATE-----\nplaceholder\n-----END CERTIFICATE-----\n'
    _server(monkeypatch, {**CONNECTION, 'endpoint': 'https://guild.corp.example/', 'caCertificate': ca})
    opened = _sessions(monkeypatch)
    g = _run_begin_global(dict(_PLACE))
    assert g.base_url == 'https://guild.corp.example'
    assert opened == [('conn-kid', 'conn-ksec', ca)]
    g.endGlobal()


@pytest.mark.parametrize('same', ['https://app.guild.ai/', 'HTTPS://App.Guild.AI', 'https://app.guild.ai:443'])
def test_the_nodes_default_base_url_in_any_spelling_is_no_setting_of_its_own(monkeypatch, same):
    _server(monkeypatch)
    g = _run_begin_global({**_PLACE, 'baseUrl': same})
    assert g.base_url == 'https://app.guild.ai' and g.http.auth == ('conn-kid', 'conn-ksec')
    g.endGlobal()


def test_a_base_url_of_the_nodes_own_beside_a_connection_is_refused(monkeypatch):
    asked = _server(monkeypatch)
    with pytest.raises(ValueError, match="its endpoint is the connection's") as refused:
        _run_begin_global({**_PLACE, 'baseUrl': 'https://self.example.com'})
    assert asked == [] and 'conn-ksec' not in str(refused.value)


def test_no_connection_is_refused_naming_the_remedy(monkeypatch):
    _server(monkeypatch, refusal=RuntimeError('this node has no connection chosen'))
    with pytest.raises(ValueError) as refused:
        _run_begin_global(dict(_PLACE))
    message = str(refused.value)
    assert 'no connection chosen' in message and 'Settings > Agent Connections' in message


@pytest.mark.parametrize('fields', [{'keyId': 'conn-kid', 'keySecret': ' '}, {'keyId': '', 'keySecret': 'conn-ksec'}])
def test_a_connection_with_an_incomplete_key_is_refused_without_quoting_it(monkeypatch, fields):
    _server(monkeypatch, fields)
    with pytest.raises(ValueError, match='API key is incomplete') as refused:
        _run_begin_global(dict(_PLACE))
    assert 'conn-ksec' not in str(refused.value)


# ==== The connection's CA is bounded =====================================================

#: A connection CA's frame around ``size`` characters of body, as a row saved before the save-time check can hold
_CA_FRAME = ('-----BEGIN CERTIFICATE-----\n', '\n-----END CERTIFICATE-----\n')


def _ca_of(size):
    """PEM-framed text exactly ``size`` characters long."""
    head, tail = _CA_FRAME
    return head + 'A' * (size - len(head) - len(tail)) + tail


def test_a_connection_ca_over_the_limit_is_refused_at_start_without_quoting_it(monkeypatch):
    _server(monkeypatch, {**CONNECTION, 'caCertificate': _ca_of(MAX_CONNECTION_CA + 1)})
    opened = _sessions(monkeypatch)
    with pytest.raises(ValueError, match='caCertificate is over 64 KB') as refused:
        _run_begin_global(dict(_PLACE))
    # The same sentence every other connection client gives, naming the field, never its text or the key
    assert 'AAAA' not in str(refused.value) and 'conn-ksec' not in str(refused.value)
    assert opened == []


def test_a_connection_ca_at_the_limit_is_still_handed_to_the_session(monkeypatch):
    ca = _ca_of(MAX_CONNECTION_CA)
    _server(monkeypatch, {**CONNECTION, 'caCertificate': ca})
    opened = _sessions(monkeypatch)
    g = _run_begin_global(dict(_PLACE))
    assert opened == [('conn-kid', 'conn-ksec', ca)]
    g.endGlobal()
