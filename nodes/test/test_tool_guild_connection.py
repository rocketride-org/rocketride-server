# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Guild on its Guild connection: the node always runs on the workspace and trigger API key the server holds.

The node asks the server for its ``guild`` connection when the control starts, addresses the connection's workspace
(its owner and name), and opens its HTTP session, held on the IGlobal instance, with the connection's key as Basic auth, on the connection's endpoint (Guild Cloud when it names
none), trusting the connection's own CA beside the usual roots, and checking certificates unless the connection turns
that off. The node has no code path for a key or a base URL of its own. Nothing reaches a network.
"""

from __future__ import annotations

import pytest
from ai.common.utils.outbound import MAX_CONNECTION_CA

from .test_tool_guild import _FULL_CONFIG, CONNECTION, _begin_on_view, _gmod, _run_begin_global, _served, _services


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


def test_the_service_always_takes_a_guild_connection():
    """Red on the services file that declared the key halves and a base URL as node settings, under a ``when``."""
    services = _services()
    block = services['credentials']
    assert block['type'] == 'guild' and block['label'] == 'Guild' and block['description']
    assert 'when' not in block
    assert block['properties'] == [
        'tool_guild_connection.owner',
        'tool_guild_connection.workspace',
        'tool_guild_connection.keyId',
        'tool_guild_connection.keySecret',
        'tool_guild_connection.endpoint',
        'tool_guild_connection.caCertificate',
        'tool_guild_connection.verifyTls',
    ]
    definitions = services['propertyDefinitions']
    # Certificate checking is the connection's: on by default, and no switch of the node's own
    verify = definitions['tool_guild_connection.verifyTls']
    assert verify['type'] == 'boolean' and verify['default'] is True and 'secret' not in verify
    assert 'tool_guild.verifyTls' not in definitions and 'tool_guild.verifyTls' not in services['properties']
    for half in ('keyId', 'keySecret'):
        field = definitions[f'tool_guild_connection.{half}']
        assert field['secret'] is True and field['required'] is True, half
    for optional in ('endpoint', 'caCertificate'):
        assert 'required' not in definitions[f'tool_guild_connection.{optional}'], optional
    # The key and the endpoint are the connection's only: the node declares neither, and no secret
    for name in ('tool_guild.apiKeyId', 'tool_guild.apiKeySecret', 'tool_guild.baseUrl'):
        assert name not in definitions, name
    own_secrets = [
        name for name, field in definitions.items() if field.get('secret') and name not in block['properties']
    ]
    assert own_secrets == []
    # The workspace is the connection's too: required there, and no field of the node's own
    for name in ('owner', 'workspace'):
        field = definitions[f'tool_guild_connection.{name}']
        assert field['required'] is True and 'secret' not in field, name
        assert f'tool_guild.{name}' not in definitions and f'tool_guild.{name}' not in services['properties'], name


# ==== The connection ======================================================================


def test_the_node_asks_once_and_holds_the_session_on_the_instance(monkeypatch):
    served = _served()
    opened = _sessions(monkeypatch)
    g = _run_begin_global(_FULL_CONFIG, served)
    assert served.fetches == ['guild']
    assert opened == [('kid', 'ksec', '')]
    assert g.__dict__['http'].auth == ('kid', 'ksec')
    assert g.base_url == 'https://app.guild.ai'
    # The class holds nothing of it, and the control's end lets it go
    assert _gmod.IGlobal.http is None
    g.endGlobal()
    assert g.http is None


def test_the_connections_endpoint_and_ca_are_where_the_key_goes(monkeypatch):
    ca = '-----BEGIN CERTIFICATE-----\nplaceholder\n-----END CERTIFICATE-----\n'
    opened = _sessions(monkeypatch)
    g = _run_begin_global(
        _FULL_CONFIG, _served({**CONNECTION, 'endpoint': 'https://guild.corp.example/', 'caCertificate': ca})
    )
    assert g.base_url == 'https://guild.corp.example'
    assert opened == [('kid', 'ksec', ca)]
    g.endGlobal()


def test_no_connection_is_refused_naming_the_remedy():
    served = _served()
    served.refuse('guild', 'unavailable', 'this node has no connection chosen')
    with pytest.raises(ValueError) as refused:
        _run_begin_global(_FULL_CONFIG, served)
    message = str(refused.value)
    assert 'no connection chosen' in message and 'Settings > Agent Connections' in message


@pytest.mark.parametrize('fields', [{'keyId': 'kid', 'keySecret': ' '}, {'keyId': '', 'keySecret': 'ksec'}])
def test_a_connection_with_an_incomplete_key_is_refused_without_quoting_it(fields):
    with pytest.raises(ValueError, match='API key is incomplete') as refused:
        _run_begin_global(_FULL_CONFIG, _served({**CONNECTION, **fields}))
    assert 'ksec' not in str(refused.value)


# ==== TLS verification is the connection's ===============================================


def test_tls_verification_in_the_nodes_settings_is_refused_by_the_schema():
    """Red on the services file whose node setting let a pipeline turn certificate checks off for the key."""
    from rocketlib.config import ConfigError

    with pytest.raises(ConfigError):
        _run_begin_global({**_FULL_CONFIG, 'verifyTls': False})


@pytest.mark.parametrize(
    'fields, verify',
    [
        ({}, True),
        ({'verifyTls': None}, True),
        ({'verifyTls': True}, True),
        ({'verifyTls': False}, False),
        ({'verifyTls': 'false'}, False),
    ],
    ids=['unset', 'none', 'on', 'off', 'off-as-text'],
)
def test_the_connection_decides_whether_tls_is_verified(fields, verify):
    """Red on the code that read the node's own setting: the connection's off verified anyway."""
    g = _run_begin_global(_FULL_CONFIG, _served({**CONNECTION, **fields}))
    assert g.verify_tls is verify
    g.endGlobal()


# ==== No code path for a setting the node does not declare ===============================


@pytest.mark.parametrize(
    'stored',
    [
        {'apiKeyId': 'own-kid', 'apiKeySecret': 'own-ksec', 'baseUrl': 'https://app.guild.ai'},
        {'apiKeyId': 'own-kid', 'apiKeySecret': 'own-ksec', 'baseUrl': 'https://self.example.com/'},
        {'apiKeyId': None, 'apiKeySecret': None, 'baseUrl': 'https://self.example.com/'},
    ],
    ids=['key', 'key-and-base-url', 'base-url'],
)
def test_the_node_has_no_code_path_for_a_key_or_base_url_of_its_own(monkeypatch, stored):
    """
    Red on the code that ran on the node's own key and base URL and asked for no connection, or refused its own
    base URL beside the connection.

    The server refuses a stored pipeline holding these settings; the config here is written by hand to show the node
    never reads one.
    """
    served = _served()
    opened = _sessions(monkeypatch)
    try:
        g = _begin_on_view(served, **stored)
    except ValueError as refused:
        pytest.fail(f'the start was refused: {refused}')
    assert served.fetches == ['guild']
    assert opened == [('kid', 'ksec', '')]
    assert g.base_url == 'https://app.guild.ai'
    g.endGlobal()


# ==== The connection's CA is bounded =====================================================

#: A connection CA's frame around ``size`` characters of body, as a row saved before the save-time check can hold
_CA_FRAME = ('-----BEGIN CERTIFICATE-----\n', '\n-----END CERTIFICATE-----\n')


def _ca_of(size):
    """PEM-framed text exactly ``size`` characters long."""
    head, tail = _CA_FRAME
    return head + 'A' * (size - len(head) - len(tail)) + tail


def test_a_connection_ca_over_the_limit_is_refused_at_start_without_quoting_it(monkeypatch):
    opened = _sessions(monkeypatch)
    with pytest.raises(ValueError, match='caCertificate is over 64 KB') as refused:
        _run_begin_global(_FULL_CONFIG, _served({**CONNECTION, 'caCertificate': _ca_of(MAX_CONNECTION_CA + 1)}))
    # The same sentence every other connection client gives, naming the field, never its text or the key
    assert 'AAAA' not in str(refused.value) and 'ksec' not in str(refused.value)
    assert opened == []


def test_a_connection_ca_at_the_limit_is_still_handed_to_the_session(monkeypatch):
    ca = _ca_of(MAX_CONNECTION_CA)
    opened = _sessions(monkeypatch)
    g = _run_begin_global(_FULL_CONFIG, _served({**CONNECTION, 'caCertificate': ca}))
    assert opened == [('kid', 'ksec', ca)]
    g.endGlobal()
