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
Luxor Sandbox on a Luxor Sandbox connection: a node with no API key of its own runs on the key the server holds.

A node whose key is absent, or empty once resolved, asks the server for its ``tenki`` connection when the control
starts and builds its client, held on the IGlobal instance, on the connection's key, API URL (Luxor's public API when
it names none) and sandbox gateway (derived from that API URL when it names none): the key goes only there. An API URL
or gateway of the node's own beside a connection is refused. Every stored configuration with a key of its own asks for
no connection and runs exactly as before. The SDK is faked and the server is rocketlib's stand-in: nothing reaches a
network.
"""

from __future__ import annotations

import pytest
from rocketlib.testing.credentials import StandInServer

from .test_tool_tenki import _KEY, _SERVICES, _global, _no_control_plane, logs, mod  # noqa: F401

#: The key the server's connection holds in these tests: another workspace's than the node's own (_KEY)
CONNECTION_KEY = 'lx_connection-placeholder-for-tests'

#: The connection the server hands the node in these tests: a key, on Luxor's public API
CONNECTION = {'apikey': CONNECTION_KEY}


def _served(monkeypatch, fields=None) -> StandInServer:
    """The node's server, serving ``fields`` (CONNECTION when None) as its ``tenki`` connection; it records each fetch."""
    served = StandInServer({'tenki': CONNECTION if fields is None else fields})
    # server is a read-only property on the base: replaced on the class, which monkeypatch restores
    monkeypatch.setattr(mod.IGlobal, 'server', served)
    return served


# ==== The service file ================================================================


def test_the_service_declares_a_luxor_sandbox_connection_for_a_node_with_no_key_only():
    block = _SERVICES['credentials']
    assert block['type'] == 'tenki' and block['label'] == 'Luxor Sandbox' and block['description']
    assert block['when'] == {'apikey': [None]}
    assert block['properties'] == [
        'tenki_connection.apikey',
        'tenki_connection.base_url',
        'tenki_connection.gateway_url',
    ]
    definitions = _SERVICES['propertyDefinitions']
    key = definitions['tenki_connection.apikey']
    assert key['secret'] is True and key['required'] is True
    for address in ('base_url', 'gateway_url'):
        field = definitions[f'tenki_connection.{address}']
        assert field['format'] == 'url' and 'required' not in field and not field.get('secret'), address
    assert definitions['tenki_connection.base_url']['default'] == 'https://api.luxor.ai'
    # The node keeps its own key, secret and optional now, with no environment name; no setting names one
    own = definitions['tenki.apikey']
    assert own['secret'] is True and own.get('optional') is True and 'required' not in own
    assert [name for name, field in definitions.items() if 'env' in field] == []
    # The connection's fields are the connection's: none is in the node's own settings
    assert not set(block['properties']) & set(_SERVICES['properties'])


# ==== The connection mode ===============================================================


def test_a_node_with_no_key_asks_once_and_its_client_gets_the_connections_key(monkeypatch, logs):  # noqa: F811
    """Fails on a node with no connection: it stops with its missing-key error instead of asking."""
    served = _served(monkeypatch)
    glb, built = _global(monkeypatch, {})
    opened = _no_control_plane(monkeypatch)

    glb.beginGlobal()

    assert served.fetches == [('tenki', ())]
    assert [(kwargs['auth_token'], kwargs['base_url'], kwargs['gateway_url']) for kwargs in built] == [
        (CONNECTION_KEY, 'https://api.luxor.ai', 'wss://sandbox-gateway.luxor.ai')
    ]
    assert [(kwargs['auth_token'], kwargs['base_url']) for kwargs in opened] == [
        (CONNECTION_KEY, 'https://api.luxor.ai')
    ]
    # The client is the instance's, not the class's, and the control's end lets it go
    assert glb.__dict__['client'] is not None and mod.IGlobal.client is None
    glb.endGlobal()
    assert glb.client is None


def test_the_connections_api_url_and_gateway_are_where_the_key_goes(monkeypatch, logs):  # noqa: F811
    _served(
        monkeypatch,
        {**CONNECTION, 'base_url': ' https://luxor.corp.example ', 'gateway_url': ' wss://gw.corp.example:8443 '},
    )
    glb, built = _global(monkeypatch, {})
    opened = _no_control_plane(monkeypatch)

    glb.beginGlobal()

    assert [(kwargs['auth_token'], kwargs['base_url'], kwargs['gateway_url']) for kwargs in built] == [
        (CONNECTION_KEY, 'https://luxor.corp.example', 'wss://gw.corp.example:8443')
    ]
    assert [kwargs['base_url'] for kwargs in opened] == ['https://luxor.corp.example']
    glb.endGlobal()


def test_a_connection_naming_no_gateway_takes_the_one_derived_from_its_api_url(monkeypatch, logs):  # noqa: F811
    _served(monkeypatch, {**CONNECTION, 'base_url': 'https://api.luxor.example', 'gateway_url': ''})
    glb, built = _global(monkeypatch, {})

    glb.beginGlobal()

    assert built[0]['gateway_url'] == 'wss://sandbox-gateway.luxor.example'
    glb.endGlobal()


def test_a_caller_keeps_a_session_per_account_so_the_connections_key_names_its_own(monkeypatch, logs):  # noqa: F811
    _served(monkeypatch)
    on_connection, _ = _global(monkeypatch, {})
    on_connection.beginGlobal()
    own, _ = _global(monkeypatch, {'apikey': _KEY})
    own.beginGlobal()
    assert on_connection.area != own.area


@pytest.mark.parametrize(
    'same', ['https://api.luxor.ai/', 'HTTPS://API.Luxor.AI', 'https://api.luxor.ai:443', 'https://api.tenki.cloud']
)
def test_the_nodes_default_api_url_in_any_spelling_is_no_setting_of_its_own(monkeypatch, logs, same):  # noqa: F811
    served = _served(monkeypatch)
    glb, built = _global(monkeypatch, {'base_url': same})

    glb.beginGlobal()

    assert served.fetches == [('tenki', ())]
    assert built[0]['auth_token'] == CONNECTION_KEY and built[0]['base_url'] == 'https://api.luxor.ai'
    glb.endGlobal()


@pytest.mark.parametrize(
    'own',
    [
        {'base_url': 'https://luxor.self.example'},
        {'base_url': 'https://api.luxor.ai/v2'},
        {'gateway_url': 'wss://gw.self.example'},
    ],
)
def test_an_api_url_or_gateway_of_the_nodes_own_beside_a_connection_is_refused(monkeypatch, logs, own):  # noqa: F811
    served = _served(monkeypatch)
    glb, built = _global(monkeypatch, own)
    opened = _no_control_plane(monkeypatch)

    with pytest.raises(ValueError, match="sandbox gateway are the connection's") as refused:
        glb.beginGlobal()

    assert served.fetches == [] and built == [] and opened == []
    assert 'self.example' not in str(refused.value) and CONNECTION_KEY not in str(refused.value)


# ==== A refused fetch ===================================================================


def test_a_refused_fetch_reaches_the_person_in_the_servers_words_and_no_client_is_built(monkeypatch, logs):  # noqa: F811
    served = _served(monkeypatch)
    served.refuse('tenki', 'unavailable', 'this node has no connection chosen')
    glb, built = _global(monkeypatch, {})
    opened = _no_control_plane(monkeypatch)

    with pytest.raises(ValueError) as refused:
        glb.beginGlobal()

    message = str(refused.value)
    assert 'this node has no connection chosen' in message and 'Settings > Agent Connections' in message
    assert served.fetches == [('tenki', ())]
    assert built == [] and opened == [] and glb.client is None


def test_a_server_with_no_connection_for_the_node_is_refused_in_its_own_words(monkeypatch, logs):  # noqa: F811
    served = StandInServer()
    monkeypatch.setattr(mod.IGlobal, 'server', served)
    glb, built = _global(monkeypatch, {})

    with pytest.raises(ValueError, match='the node has no connection of this type in this run'):
        glb.beginGlobal()

    assert served.fetches == [('tenki', ())] and built == []


@pytest.mark.parametrize('blank', ['', '   ', None])
def test_a_connection_with_no_key_is_refused_before_a_client_exists(monkeypatch, logs, blank):  # noqa: F811
    _served(monkeypatch, {'apikey': blank, 'base_url': 'https://api.luxor.ai'})
    glb, built = _global(monkeypatch, {})
    opened = _no_control_plane(monkeypatch)

    with pytest.raises(ValueError, match="connection's API key is empty"):
        glb.beginGlobal()

    assert built == [] and opened == []


# ==== Every stored configuration with a key runs as before ================================


def test_a_node_with_its_own_key_asks_for_no_connection_and_uses_its_own_settings(monkeypatch, logs):  # noqa: F811
    served = _served(monkeypatch)
    glb, built = _global(
        monkeypatch,
        {'apikey': _KEY, 'base_url': 'https://luxor.self.example', 'gateway_url': 'wss://gw.self.example'},
    )
    opened = _no_control_plane(monkeypatch)

    glb.beginGlobal()

    assert served.fetches == []
    assert [(kwargs['auth_token'], kwargs['base_url'], kwargs['gateway_url']) for kwargs in built] == [
        (_KEY, 'https://luxor.self.example', 'wss://gw.self.example')
    ]
    assert [kwargs['auth_token'] for kwargs in opened] == [_KEY]
    glb.endGlobal()


@pytest.mark.parametrize('stored_key', ['', '   ', '\t', _KEY], ids=['empty', 'spaces', 'tab', 'own-key'])
def test_the_node_fetches_a_connection_exactly_when_the_servers_when_holds(monkeypatch, logs, stored_key):  # noqa: F811
    """
    The node asks for a connection exactly when the server's "when" holds for its key, a whitespace-only one too.

    Red on the code that decided on the key as stored: a whitespace-only key, which the server reads as empty (and so
    holds a connection for), skipped the fetch and failed the start.
    """
    from ai.modules.task.task_credentials import _empty

    served = _served(monkeypatch)
    glb, built = _global(monkeypatch, {'apikey': stored_key})
    _no_control_plane(monkeypatch)

    try:
        glb.beginGlobal()
    except Exception as refused:
        pytest.fail(f'the start failed: {refused}')

    on_connection = served.fetches == [('tenki', ())]
    assert on_connection is _empty(stored_key)
    assert [kwargs['auth_token'] for kwargs in built] == [CONNECTION_KEY if on_connection else _KEY]
    glb.endGlobal()


# ==== The http rule on the connection path ===============================================


@pytest.mark.parametrize(
    ('fields', 'field'),
    [
        ({'base_url': 'http://luxor.example:9000'}, 'API URL'),
        ({'base_url': 'http://0.0.0.0:9000'}, 'API URL'),
        ({'base_url': 'https://luxor.example', 'gateway_url': 'ws://luxor.example:9001'}, 'sandbox gateway URL'),
    ],
)
def test_the_connections_key_over_http_to_another_machine_is_refused_in_words(monkeypatch, logs, fields, field):  # noqa: F811
    """http:// (or ws://) to another machine is refused naming the setting, before the key's channel opens."""
    _served(monkeypatch, {**CONNECTION, **fields})
    glb, built = _global(monkeypatch, {})
    opened = _no_control_plane(monkeypatch)

    with pytest.raises(ValueError) as refused:
        glb.beginGlobal()

    message = str(refused.value)
    assert 'This Luxor Sandbox connection' in message and 'clear text' in message and field in message
    assert CONNECTION_KEY not in message
    assert 'luxor.example' not in message and '0.0.0.0' not in message
    assert opened == [] and built == []


@pytest.mark.parametrize(
    'fields',
    [
        {'base_url': 'http://localhost:9000'},
        {'base_url': 'http://127.0.0.1:9000'},
        {'base_url': 'http://[::1]:9000', 'gateway_url': 'ws://localhost:9001'},
    ],
)
def test_the_connections_key_over_http_to_this_machine_is_sent(monkeypatch, logs, fields):  # noqa: F811
    """A Luxor on this machine (how the node runs in development) still gets the connection's key over http://."""
    _served(monkeypatch, {**CONNECTION, **fields})
    glb, built = _global(monkeypatch, {})
    opened = _no_control_plane(monkeypatch)

    glb.beginGlobal()

    assert [(kwargs['auth_token'], kwargs['base_url']) for kwargs in built] == [(CONNECTION_KEY, fields['base_url'])]
    assert [kwargs['auth_token'] for kwargs in opened] == [CONNECTION_KEY]
    if 'gateway_url' in fields:
        assert built[0]['gateway_url'] == fields['gateway_url']
    glb.endGlobal()


# ==== No error names a secret ===========================================================


@pytest.mark.parametrize(
    ('fields', 'node'),
    [
        ({**CONNECTION, 'base_url': 'http://luxor.example'}, {}),
        ({**CONNECTION, 'gateway_url': 'ws://gw.luxor.example'}, {}),
        ({**CONNECTION, 'base_url': 'https://[luxor.example'}, {}),
        (CONNECTION, {'base_url': 'https://luxor.self.example'}),
        (CONNECTION, {'label': 'Not A Label'}),
        (CONNECTION, {'secret_policies': ['GITHUB']}),
    ],
)
def test_no_refusal_on_a_connection_quotes_its_key(monkeypatch, logs, fields, node):  # noqa: F811
    _served(monkeypatch, fields)
    glb, built = _global(monkeypatch, node)

    with pytest.raises(Exception) as refused:
        glb.beginGlobal()

    assert CONNECTION_KEY not in str(refused.value) and CONNECTION_KEY not in repr(refused.value)
    assert built == []
    assert not any(CONNECTION_KEY in line for line in logs)


# ==== A login written into an address =================================================

#: A user name and password written into an address, which no refusal or log line may quote
URL_USER, URL_PASSWORD = 'url-user-not-for-the-message', 'url-password-not-for-the-message'

#: The login as it is written before a host
URL_LOGIN = f'{URL_USER}:{URL_PASSWORD}@'


@pytest.mark.parametrize(
    ('fields', 'node', 'words'),
    [
        ({**CONNECTION, 'base_url': f'https://{URL_LOGIN}luxor.corp.example'}, {}, "connection's API URL"),
        ({**CONNECTION, 'gateway_url': f'wss://{URL_LOGIN}gw.corp.example'}, {}, "connection's sandbox gateway URL"),
        (CONNECTION, {'apikey': _KEY, 'base_url': f'https://{URL_LOGIN}luxor.self.example'}, "node's API URL"),
        (
            CONNECTION,
            {'apikey': _KEY, 'gateway_url': f'wss://{URL_LOGIN}gw.self.example'},
            "node's sandbox gateway URL",
        ),
    ],
    ids=['connection-api', 'connection-gateway', 'own-api', 'own-gateway'],
)
def test_an_address_with_a_login_before_its_host_is_refused_naming_neither(monkeypatch, logs, fields, node, words):  # noqa: F811
    """Red on the code before the check: the start built a client on the address, its login included."""
    _served(monkeypatch, fields)
    glb, built = _global(monkeypatch, node)
    opened = _no_control_plane(monkeypatch)

    with pytest.raises(ValueError) as refused:
        glb.beginGlobal()

    message = str(refused.value)
    assert words in message and 'user name or password' in message, message
    assert URL_USER not in message and URL_PASSWORD not in message and 'example' not in message
    assert built == [] and opened == []
    assert not any(URL_PASSWORD in line for line in logs)
