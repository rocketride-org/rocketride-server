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
Daytona on a Daytona connection: a node with no API key of its own runs on the key the server holds.

A node whose key is absent, or empty once resolved, asks the server for its ``daytona`` connection when the control
starts and builds its client, held on the IGlobal instance, on the connection's key, API URL (Daytona's cloud API when
it names none) and region (the node's own Target Region when it names none): the key goes only there. An API URL of
the node's own beside a connection, or a Target Region other than the connection's, is refused. Every stored
configuration with a key of its own asks for no connection and runs exactly as before. The SDK is faked and the server
is rocketlib's stand-in: nothing reaches a network.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from rocketlib.testing.credentials import StandInServer

from ._real_utils import real_utils
from .test_tool_daytona import _CFG, _NODE_DIR, _FakeClient, _FakeToolbox, glb_mod

#: The node's services file as written (comments stripped: the file is JSON with // comment lines)
_SERVICES = json.loads(
    re.sub(r'^\s*//.*$', '', (Path(_NODE_DIR) / 'services.json').read_text(encoding='utf-8'), flags=re.MULTILINE)
)

#: The key the server's connection holds in these tests: another account's than the node's own (_CFG's)
CONNECTION_KEY = 'dtn-connection-placeholder-for-tests'

#: The connection the server hands the node in these tests: a key, on Daytona's cloud API, no region
CONNECTION = {'apikey': CONNECTION_KEY}

#: Daytona's cloud API, where a key goes when neither the node nor the connection names an API URL
CLOUD = 'https://app.daytona.io/api'


def _served(monkeypatch, fields=None) -> StandInServer:
    """The node's server, serving ``fields`` (CONNECTION when None) as its ``daytona`` connection; records each fetch."""
    served = StandInServer({'daytona': CONNECTION if fields is None else fields})
    # server is a read-only property on the base: replaced on the class, which monkeypatch restores
    monkeypatch.setattr(glb_mod.IGlobal, 'server', served, raising=False)
    return served


def _global(monkeypatch, cfg):
    """
    An IGlobal over the node config ``cfg`` (no key of its own unless ``cfg`` sets one), not yet begun.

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
    # The real http rule, whatever stands in for ai.common.utils in this session
    monkeypatch.setattr(glb_mod, 'refuse_key_in_clear', real_utils('cleartext').refuse_key_in_clear)
    monkeypatch.setattr(glb_mod, 'refuse_url_userinfo', real_utils('cleartext').refuse_url_userinfo)
    glb = type('_Global', (glb_mod.IGlobal,), {'config': None})()
    glb.config = SimpleNamespace(**{**_CFG, 'apikey': '', **cfg})
    return glb, built


# ==== The service file ================================================================


def test_the_service_declares_a_daytona_connection_for_a_node_with_no_key_only():
    block = _SERVICES['credentials']
    assert block['type'] == 'daytona' and block['label'] == 'Daytona' and block['description']
    assert block['when'] == {'apikey': [None]}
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
    # The node keeps its own key, secret and optional now: it is empty on a connection
    own = definitions['tool_daytona.apikey']
    assert own['secret'] is True and own.get('optional') is True and 'required' not in own
    # The key is a root setting, so the "when" can read it
    assert 'tool_daytona.apikey' in _SERVICES['properties']
    # The connection's fields are the connection's: none is in the node's own settings
    assert not set(block['properties']) & set(_SERVICES['properties'])


# ==== The connection mode ===============================================================


def test_a_node_with_no_key_asks_once_and_its_client_gets_the_connections_key(monkeypatch):
    """Fails on a node with no connection: it stops with its missing-key error instead of asking."""
    served = _served(monkeypatch)
    glb, built = _global(monkeypatch, {})

    glb.beginGlobal()

    assert served.fetches == [('daytona', ())]
    assert built == [{'api_key': CONNECTION_KEY, 'api_url': CLOUD}]
    # The client is the instance's, not the class's, and the control's end lets it go
    assert glb.__dict__['client'] is not None and glb_mod.IGlobal.client is None
    glb.endGlobal()
    assert glb.client is None


def test_the_connections_api_url_and_region_are_where_the_key_goes(monkeypatch):
    _served(monkeypatch, {**CONNECTION, 'api_url': ' https://daytona.corp.example/api ', 'target': ' eu '})
    glb, built = _global(monkeypatch, {})

    glb.beginGlobal()

    assert built == [{'api_key': CONNECTION_KEY, 'api_url': 'https://daytona.corp.example/api', 'target': 'eu'}]
    glb.endGlobal()


def test_a_connection_naming_no_region_takes_the_nodes_own(monkeypatch):
    _served(monkeypatch, {**CONNECTION, 'target': ''})
    glb, built = _global(monkeypatch, {'target': 'us'})

    glb.beginGlobal()

    assert built == [{'api_key': CONNECTION_KEY, 'api_url': CLOUD, 'target': 'us'}]


def test_the_nodes_region_naming_the_connections_in_another_case_is_the_same_region(monkeypatch):
    _served(monkeypatch, {**CONNECTION, 'target': 'eu'})
    glb, built = _global(monkeypatch, {'target': 'EU'})

    glb.beginGlobal()

    assert built[0]['target'] == 'eu'


def test_a_region_of_the_nodes_own_other_than_the_connections_is_refused(monkeypatch):
    served = _served(monkeypatch, {**CONNECTION, 'target': 'eu'})
    glb, built = _global(monkeypatch, {'target': 'us'})

    with pytest.raises(ValueError, match="clear the node's Target Region") as refused:
        glb.beginGlobal()

    assert served.fetches == [('daytona', ())] and built == [] and glb.client is None
    assert CONNECTION_KEY not in str(refused.value)


def test_a_caller_keeps_a_sandbox_per_account_so_the_connections_key_names_its_own(monkeypatch):
    _served(monkeypatch)
    on_connection, _ = _global(monkeypatch, {})
    on_connection.beginGlobal()
    own, _ = _global(monkeypatch, {'apikey': _CFG['apikey']})
    own.beginGlobal()
    assert on_connection.area != own.area


@pytest.mark.parametrize(
    'same', ['', 'https://app.daytona.io/api/', 'HTTPS://APP.Daytona.IO/api', 'https://app.daytona.io:443/api']
)
def test_the_nodes_default_api_url_in_any_spelling_is_no_setting_of_its_own(monkeypatch, same):
    served = _served(monkeypatch)
    glb, built = _global(monkeypatch, {'api_url': same})

    glb.beginGlobal()

    assert served.fetches == [('daytona', ())]
    assert built == [{'api_key': CONNECTION_KEY, 'api_url': CLOUD}]


@pytest.mark.parametrize('own', ['https://daytona.self.example/api', 'https://app.daytona.io/api/v2'])
def test_an_api_url_of_the_nodes_own_beside_a_connection_is_refused(monkeypatch, own):
    served = _served(monkeypatch)
    glb, built = _global(monkeypatch, {'api_url': own})

    with pytest.raises(ValueError, match="its API URL is the connection's") as refused:
        glb.beginGlobal()

    assert served.fetches == [] and built == [] and glb.client is None
    assert 'self.example' not in str(refused.value) and CONNECTION_KEY not in str(refused.value)


# ==== A refused fetch ===================================================================


def test_a_refused_fetch_reaches_the_person_in_the_servers_words_and_no_client_is_built(monkeypatch):
    served = _served(monkeypatch)
    served.refuse('daytona', 'unavailable', 'this node has no connection chosen')
    glb, built = _global(monkeypatch, {})

    with pytest.raises(ValueError) as refused:
        glb.beginGlobal()

    message = str(refused.value)
    assert 'this node has no connection chosen' in message and 'Settings > Agent Connections' in message
    assert served.fetches == [('daytona', ())]
    assert built == [] and glb.client is None


def test_a_server_with_no_connection_for_the_node_is_refused_in_its_own_words(monkeypatch):
    served = StandInServer()
    monkeypatch.setattr(glb_mod.IGlobal, 'server', served, raising=False)
    glb, built = _global(monkeypatch, {})

    with pytest.raises(ValueError, match='the node has no connection of this type in this run'):
        glb.beginGlobal()

    assert served.fetches == [('daytona', ())] and built == []


@pytest.mark.parametrize('blank', ['', '   ', None])
def test_a_connection_with_no_key_is_refused_before_a_client_exists(monkeypatch, blank):
    _served(monkeypatch, {'apikey': blank, 'api_url': CLOUD})
    glb, built = _global(monkeypatch, {})

    with pytest.raises(ValueError, match="connection's API key is empty"):
        glb.beginGlobal()

    assert built == [] and glb.client is None


# ==== Every stored configuration with a key runs as before ================================


def test_a_node_with_its_own_key_asks_for_no_connection_and_uses_its_own_settings(monkeypatch):
    served = _served(monkeypatch, {**CONNECTION, 'api_url': 'https://daytona.corp.example/api', 'target': 'eu'})
    glb, built = _global(
        monkeypatch, {'apikey': _CFG['apikey'], 'api_url': 'https://daytona.self.example/api', 'target': 'us'}
    )

    glb.beginGlobal()

    assert served.fetches == []
    assert built == [{'api_key': _CFG['apikey'], 'api_url': 'https://daytona.self.example/api', 'target': 'us'}]
    glb.endGlobal()


def test_a_whitespace_only_key_is_no_key_and_asks_for_the_connection(monkeypatch):
    """The "when" reads a key of whitespace as empty (it never ran: the node always refused it), so it asks."""
    served = _served(monkeypatch)
    glb, built = _global(monkeypatch, {'apikey': '   '})

    glb.beginGlobal()

    assert served.fetches == [('daytona', ())] and built[0]['api_key'] == CONNECTION_KEY


# ==== The http rule on the connection path ===============================================


@pytest.mark.parametrize('api_url', ['http://daytona.example:3000/api', 'http://0.0.0.0:3000/api'])
def test_the_connections_key_over_http_to_another_machine_is_refused_in_words(monkeypatch, api_url):
    """http:// to another machine is refused naming the setting, before the SDK is handed the key."""
    _served(monkeypatch, {**CONNECTION, 'api_url': api_url})
    glb, built = _global(monkeypatch, {})

    with pytest.raises(ValueError) as refused:
        glb.beginGlobal()

    message = str(refused.value)
    assert 'This Daytona connection' in message and 'clear text' in message and 'API URL' in message
    assert CONNECTION_KEY not in message
    assert 'daytona.example' not in message and '0.0.0.0' not in message
    assert built == [] and glb.client is None


@pytest.mark.parametrize('api_url', ['http://localhost:3000/api', 'http://127.0.0.1:3000/api', 'http://[::1]:3000/api'])
def test_the_connections_key_over_http_to_this_machine_is_sent(monkeypatch, api_url):
    """A Daytona on this machine (how the node runs in development) still gets the connection's key over http://."""
    _served(monkeypatch, {**CONNECTION, 'api_url': api_url})
    glb, built = _global(monkeypatch, {})

    glb.beginGlobal()

    assert built == [{'api_key': CONNECTION_KEY, 'api_url': api_url}]
    glb.endGlobal()


# ==== No error names a secret ===========================================================


@pytest.mark.parametrize(
    ('fields', 'node'),
    [
        ({**CONNECTION, 'api_url': 'http://daytona.example/api'}, {}),
        ({**CONNECTION, 'target': 'eu'}, {'target': 'us'}),
        (CONNECTION, {'api_url': 'https://daytona.self.example/api'}),
        ({'apikey': ''}, {}),
    ],
)
def test_no_refusal_on_a_connection_quotes_its_key(monkeypatch, fields, node):
    _served(monkeypatch, fields)
    glb, built = _global(monkeypatch, node)

    with pytest.raises(Exception) as refused:
        glb.beginGlobal()

    assert CONNECTION_KEY not in str(refused.value) and CONNECTION_KEY not in repr(refused.value)
    assert built == []


def test_a_refused_fetch_never_quotes_the_nodes_settings(monkeypatch):
    served = _served(monkeypatch)
    served.refuse('daytona', 'unavailable', 'the keyring did not answer')
    glb, _ = _global(monkeypatch, {'target': 'us'})

    with pytest.raises(ValueError) as refused:
        glb.beginGlobal()

    assert CONNECTION_KEY not in str(refused.value) and _CFG['apikey'] not in str(refused.value)


# ==== A login written into the API URL ==================================================

#: A user name and password written into an API URL, which no refusal may quote
URL_USER, URL_PASSWORD = 'url-user-not-for-the-message', 'url-password-not-for-the-message'


@pytest.mark.parametrize(
    ('fields', 'node', 'words'),
    [
        (
            {**CONNECTION, 'api_url': f'https://{URL_USER}:{URL_PASSWORD}@daytona.corp.example/api'},
            {},
            "This Daytona connection's API URL",
        ),
        (
            CONNECTION,
            {'apikey': _CFG['apikey'], 'api_url': f'https://{URL_USER}:{URL_PASSWORD}@daytona.self.example/api'},
            "The Daytona node's API URL",
        ),
    ],
    ids=['connection', 'own settings'],
)
def test_an_api_url_with_a_login_before_its_host_is_refused_naming_neither(monkeypatch, fields, node, words):
    """Red on the node before the check: the SDK was handed the API URL, its login included."""
    _served(monkeypatch, fields)
    glb, built = _global(monkeypatch, node)

    with pytest.raises(ValueError) as refused:
        glb.beginGlobal()

    message = str(refused.value)
    assert message.startswith(words) and 'user name or password' in message, message
    assert URL_USER not in message and URL_PASSWORD not in message and 'example' not in message
    assert built == []
