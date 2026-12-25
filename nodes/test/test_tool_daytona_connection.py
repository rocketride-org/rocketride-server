# =============================================================================
# RocketRide Engine
# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
# =============================================================================

"""
Daytona on its Daytona connection: the node always runs on the key the server holds.

The node asks the server for its ``daytona`` connection when the control starts and builds its client, held on the
IGlobal instance, on the connection's key, API URL (Daytona's cloud API when it names none) and region (the
organization default when it names none): the key goes only there. The node has no code path for a key, an API URL
or a region of its own. The SDK is faked and the server is rocketlib's stand-in: nothing reaches a network.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from rocketlib.testing.credentials import StandInServer

from .test_tool_daytona import _CFG, _NODE_DIR, _FakeClient, _FakeToolbox, glb_mod

#: The node's services file as written (comments stripped: the file is JSON with // comment lines)
_SERVICES = json.loads(
    re.sub(r'^\s*//.*$', '', (Path(_NODE_DIR) / 'services.json').read_text(encoding='utf-8'), flags=re.MULTILINE)
)

#: The key the server's connection holds in these tests
CONNECTION_KEY = 'dtn-connection-placeholder-for-tests'

#: The connection the server hands the node in these tests: a key, on Daytona's cloud API, no region
CONNECTION = {'apikey': CONNECTION_KEY}

#: Daytona's cloud API, where a key goes when the connection names no API URL
CLOUD = 'https://app.daytona.io/api'


def _served(monkeypatch, fields=None) -> StandInServer:
    """The node's server, serving ``fields`` (CONNECTION when None) as its ``daytona`` connection; records each fetch."""
    served = StandInServer({'daytona': CONNECTION if fields is None else fields})
    # server is a read-only property on the base: replaced on the class, which monkeypatch restores
    monkeypatch.setattr(glb_mod.IGlobal, 'server', served, raising=False)
    return served


def _global(monkeypatch, cfg):
    """
    An IGlobal over the node config ``cfg``, not yet begun.

    Returns:
        ``(glb, built)``: ``built`` collects the keyword arguments of every DaytonaConfig a client was built on.
    """
    built = []
    monkeypatch.setattr(glb_mod, 'DaytonaConfig', lambda **kwargs: kwargs)
    monkeypatch.setattr(glb_mod, 'Daytona', lambda config: built.append(config) or _FakeClient())
    monkeypatch.setattr(
        glb_mod,
        '_TOOLBOXES',
        {name: (lambda n=name: _FakeToolbox(n)) for name in ('python', 'javascript', 'typescript')},
    )
    glb = type('_Global', (glb_mod.IGlobal,), {'config': None})()
    glb.config = SimpleNamespace(**{**_CFG, **cfg})
    return glb, built


# ==== The service file ================================================================


def test_the_service_always_takes_a_daytona_connection():
    """Red on the service that asked for a connection only when the node had no key of its own."""
    block = _SERVICES['credentials']
    assert block['type'] == 'daytona' and block['label'] == 'Daytona' and block['description']
    assert 'when' not in block
    assert block['properties'] == [
        'tool_daytona_connection.apikey',
        'tool_daytona_connection.api_url',
        'tool_daytona_connection.target',
    ]
    definitions = _SERVICES['propertyDefinitions']
    key = definitions['tool_daytona_connection.apikey']
    assert key['secret'] is True and key['required'] is True
    api_url = definitions['tool_daytona_connection.api_url']
    assert api_url['format'] == 'url' and api_url['default'] == CLOUD and not api_url.get('secret')
    target = definitions['tool_daytona_connection.target']
    assert 'required' not in target and not target.get('secret')
    # The key, the API URL and the region are the connection's only: the node declares none, and no secret of its own
    for name in ('tool_daytona.apikey', 'tool_daytona.api_url', 'tool_daytona.target'):
        assert name not in definitions and name not in _SERVICES['properties'], name
    own_secrets = [
        name for name, field in definitions.items() if field.get('secret') and name not in block['properties']
    ]
    assert own_secrets == []
    # The connection's fields are the connection's: none is in the node's own settings
    assert not set(block['properties']) & set(_SERVICES['properties'])


def test_a_stored_target_region_is_refused_by_the_schema():
    """Red on the services file whose node setting duplicated the connection's region: a stored one is unknown now."""
    import rocketlib
    from rocketlib.config import ConfigError, resolveConfig

    schema = rocketlib.getServiceSchema('rocketride.tool_daytona')
    assert schema is not None, 'rocketride.tool_daytona is not registered with the engine'
    with pytest.raises(ConfigError, match='target'):
        resolveConfig(schema, {'target': 'us'})


# ==== The connection ======================================================================


def test_the_node_asks_once_and_its_client_gets_the_connections_key(monkeypatch):
    served = _served(monkeypatch)
    glb, built = _global(monkeypatch, {})

    glb.beginGlobal()

    assert served.fetches == ['daytona']
    assert built == [{'api_key': CONNECTION_KEY, 'api_url': CLOUD}]
    # The client is the instance's, not the class's, and the control's end lets it go
    assert glb.__dict__['client'] is not None and glb_mod.IGlobal.client is None
    glb.endGlobal()
    assert glb.client is None


@pytest.mark.parametrize(
    'stored',
    [
        {'apikey': 'dtn-own-key'},
        {'apikey': 'dtn-own-key', 'api_url': 'https://daytona.self.example/api'},
        {'api_url': 'https://daytona.self.example/api'},
    ],
    ids=['key', 'key-and-api-url', 'api-url'],
)
def test_the_node_has_no_code_path_for_a_key_or_api_url_of_its_own(monkeypatch, stored):
    """Red on the code that built its client on the node's own key, or refused an API URL of its own."""
    served = _served(monkeypatch)
    glb, built = _global(monkeypatch, stored)

    glb.beginGlobal()

    assert served.fetches == ['daytona']
    assert built == [{'api_key': CONNECTION_KEY, 'api_url': CLOUD}]


def test_the_connections_api_url_and_region_are_where_the_key_goes(monkeypatch):
    _served(monkeypatch, {**CONNECTION, 'api_url': ' https://daytona.corp.example/api ', 'target': ' eu '})
    glb, built = _global(monkeypatch, {})

    glb.beginGlobal()

    assert built == [{'api_key': CONNECTION_KEY, 'api_url': 'https://daytona.corp.example/api', 'target': 'eu'}]
    glb.endGlobal()


@pytest.mark.parametrize('blank', ['', '   ', None])
def test_a_connection_naming_no_region_leaves_it_to_the_organization_default(monkeypatch, blank):
    _served(monkeypatch, {**CONNECTION, 'target': blank})
    glb, built = _global(monkeypatch, {})

    glb.beginGlobal()

    assert built == [{'api_key': CONNECTION_KEY, 'api_url': CLOUD}]


def test_the_node_has_no_code_path_for_a_region_of_its_own(monkeypatch):
    """Red on the code that took the node's own Target Region, beside or in place of the connection's."""
    _served(monkeypatch, {**CONNECTION, 'target': 'eu'})
    # A view written by hand: the schema refuses a stored target before the node starts
    glb, built = _global(monkeypatch, {'target': 'us'})

    glb.beginGlobal()

    assert built == [{'api_key': CONNECTION_KEY, 'api_url': CLOUD, 'target': 'eu'}]
    _served(monkeypatch, {**CONNECTION, 'target': ''})
    glb, built = _global(monkeypatch, {'target': 'us'})
    glb.beginGlobal()
    assert built == [{'api_key': CONNECTION_KEY, 'api_url': CLOUD}]


def test_a_caller_keeps_a_sandbox_per_account(monkeypatch):
    """Two connections' keys name two sandboxes: the key is part of the configuration's digest."""
    _served(monkeypatch)
    first, _ = _global(monkeypatch, {})
    first.beginGlobal()
    _served(monkeypatch, {'apikey': 'dtn-another-account'})
    second, _ = _global(monkeypatch, {})
    second.beginGlobal()
    assert first.area != second.area


# ==== A refused fetch ===================================================================


def test_a_refused_fetch_reaches_the_person_in_the_servers_words_and_no_client_is_built(monkeypatch):
    served = _served(monkeypatch)
    served.refuse('daytona', 'unavailable', 'this node has no connection chosen')
    glb, built = _global(monkeypatch, {})

    with pytest.raises(ValueError) as refused:
        glb.beginGlobal()

    message = str(refused.value)
    assert 'this node has no connection chosen' in message and 'Settings > Agent Connections' in message
    assert served.fetches == ['daytona']
    assert built == [] and glb.client is None


def test_a_server_with_no_connection_for_the_node_is_refused_in_its_own_words(monkeypatch):
    served = StandInServer()
    monkeypatch.setattr(glb_mod.IGlobal, 'server', served, raising=False)
    glb, built = _global(monkeypatch, {})

    with pytest.raises(ValueError, match='the node has no connection of this type in this run'):
        glb.beginGlobal()

    assert served.fetches == ['daytona'] and built == []


@pytest.mark.parametrize('blank', ['', '   ', None])
def test_a_connection_with_no_key_is_refused_before_a_client_exists(monkeypatch, blank):
    _served(monkeypatch, {'apikey': blank, 'api_url': CLOUD})
    glb, built = _global(monkeypatch, {})

    with pytest.raises(ValueError, match="connection's API key is empty"):
        glb.beginGlobal()

    assert built == [] and glb.client is None


# ==== No error names a secret ===========================================================


@pytest.mark.parametrize('fields', [{'apikey': ''}])
def test_no_refusal_on_a_connection_quotes_its_key(monkeypatch, fields):
    _served(monkeypatch, fields)
    glb, built = _global(monkeypatch, {})

    with pytest.raises(Exception) as refused:
        glb.beginGlobal()

    assert CONNECTION_KEY not in str(refused.value) and CONNECTION_KEY not in repr(refused.value)
    assert built == []
