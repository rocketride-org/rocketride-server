# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Masky on its Masky connection: the node always runs on the API key the server holds.

The node asks the server for its ``masky`` connection when the control starts and builds its client, held by the
IGlobal instance's driver, on the connection's key and endpoint (Masky's own API when it names none): the key goes
only there, and the account's name for a caller's state is the connection's. The node has no code path for a key or
a base URL of its own. Nothing reaches a network: ``requests`` is recorded.
"""

from __future__ import annotations

import hashlib
import json

import pytest
from rocketlib.testing.credentials import StandInServer

from .test_tool_masky import (  # noqa: F401
    KEY,
    ON_CONNECTION,
    FakeResp,
    IGlobalMod,
    _begun,
    _iglobal,
    _load_services,
    _View,
    http,
    stubs,
)

#: The connection the server hands the node in these tests: the key, on Masky's own API
CONNECTION = {'apikey': KEY}


def _served(fields=None):
    """A stand-in server holding the node's Masky connection (``CONNECTION`` unless ``fields`` names another)."""
    return StandInServer({'masky': CONNECTION if fields is None else fields})


def _account(endpoint: str, key: str) -> str:
    return hashlib.sha256(json.dumps([endpoint, key]).encode('utf-8')).hexdigest()[:16]


# ==== The service file ================================================================


def test_the_service_always_takes_a_masky_connection():
    """Red on the services file that declared the key and a hidden base URL as node settings, under a ``when``."""
    services = _load_services()
    block = services['credentials']
    assert block['type'] == 'masky' and block['label'] == 'Masky' and block['description']
    assert 'when' not in block
    assert block['properties'] == ['tool_masky_connection.apikey', 'tool_masky_connection.endpoint']
    definitions = services['propertyDefinitions']
    assert definitions['tool_masky_connection.apikey']['secret'] is True
    assert definitions['tool_masky_connection.apikey']['required'] is True
    assert 'required' not in definitions['tool_masky_connection.endpoint']
    # The key and the endpoint are the connection's only: the node declares neither, and no secret
    for name in ('tool_masky.apikey', 'tool_masky.baseUrl'):
        assert name not in definitions, name
        assert name not in services['properties'], name
    own_secrets = [
        name for name, field in definitions.items() if field.get('secret') and name not in block['properties']
    ]
    assert own_secrets == []


# ==== The connection ======================================================================


def test_the_node_asks_once_and_holds_the_connection_on_the_instance(stubs, http):  # noqa: F811
    served = _served()
    ig = _iglobal(ON_CONNECTION, served)
    ig.beginGlobal()
    assert served.fetches == ['masky']
    # The client is the instance's driver's, on the connection's key; the account is named by the connection's
    assert ig.__dict__['driver'] is not None
    assert ig.__dict__['account'] == _account('https://masky.ai/api', KEY)
    assert IGlobalMod.IGlobal.driver is None and IGlobalMod.IGlobal.account == ''
    http['resp'] = FakeResp(200, {'voices': []})
    ig.driver._client.list_voices()
    assert http['calls'][-1]['headers']['Authorization'] == f'Bearer {KEY}'
    ig.endGlobal()
    assert ig.driver is None


def test_a_request_reaches_the_connections_endpoint_carrying_its_key(stubs, http):  # noqa: F811
    ig = _iglobal(ON_CONNECTION, _served({**CONNECTION, 'endpoint': 'https://staging.masky.example/api/'}))
    ig.beginGlobal()
    assert ig.account == _account('https://staging.masky.example/api', KEY)
    http['resp'] = FakeResp(200, {'voices': []})
    ig.driver._client.list_voices()
    call = http['calls'][-1]
    assert call['url'] == 'https://staging.masky.example/api/voices'
    assert call['headers']['Authorization'] == f'Bearer {KEY}'
    ig.endGlobal()


def test_no_connection_is_refused_naming_the_remedy(stubs, http):  # noqa: F811
    served = _served()
    served.refuse('masky', 'unavailable', 'this node has no connection chosen')
    ig = _iglobal(ON_CONNECTION, served)
    with pytest.raises(ValueError) as refused:
        ig.beginGlobal()
    message = str(refused.value)
    assert 'no connection chosen' in message and 'Settings > Agent Connections' in message
    assert ig.driver is None


@pytest.mark.parametrize(
    'fields, refused',
    [
        ({'apikey': ' '}, 'not configured'),
        ({'apikey': '<REDACTED>'}, "the Masky connection's API key holds <REDACTED> in place of a key"),
        ({**CONNECTION, 'endpoint': 'ftp://masky.example/api'}, 'https://'),
    ],
)
def test_an_unusable_connection_is_refused_without_quoting_its_key(stubs, http, fields, refused):  # noqa: F811
    ig = _iglobal(ON_CONNECTION, _served(fields))
    with pytest.raises(ValueError, match=refused) as caught:
        ig.beginGlobal()
    assert KEY not in str(caught.value)
    assert ig.driver is None and http['calls'] == []


def test_a_connection_key_holding_dollar_brace_is_taken_as_written(stubs, http):  # noqa: F811
    """A ${...} in the key is its text: the node starts, and Masky's own reply is what the author sees."""
    ig = _iglobal(ON_CONNECTION, _served({'apikey': '${ROCKETRIDE_MASKY_KEY}'}))
    try:
        ig.beginGlobal()
    except ValueError as refused:
        pytest.fail(f'the connection key was refused: {refused}')


# ==== No code path for a setting the node does not declare ===============================


@pytest.mark.parametrize(
    'stored',
    [
        {'apikey': 'mky_OWN_KEY_789', 'baseUrl': 'https://masky.ai/api'},
        {'apikey': 'mky_OWN_KEY_789', 'baseUrl': 'https://staging.masky.example/api'},
        {'apikey': None, 'baseUrl': 'https://staging.masky.example/api'},
    ],
    ids=['key', 'key-and-base-url', 'base-url'],
)
def test_the_node_has_no_code_path_for_a_key_or_base_url_of_its_own(stubs, http, monkeypatch, stored):  # noqa: F811
    """
    Red on the code that ran on the node's own key and base URL and asked for no connection, or refused its own
    base URL beside the connection.
    """
    served = _served()
    try:
        ig = _begun(stubs, monkeypatch, view=_View({'serverName': 'masky', **stored}), served=served)
    except ValueError as refused:
        pytest.fail(f'the start was refused: {refused}')
    assert served.fetches == ['masky']
    assert ig.account == _account('https://masky.ai/api', KEY)
    http['resp'] = FakeResp(200, {'voices': []})
    ig.driver._client.list_voices()
    call = http['calls'][-1]
    assert call['url'] == 'https://masky.ai/api/voices'
    assert call['headers']['Authorization'] == f'Bearer {KEY}'
    ig.endGlobal()
