# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Mem0 on a Mem0 connection: a node with no API key of its own runs on the key the server holds.

A node whose key is absent, or empty once resolved, asks the server for its ``mem0`` connection when the control
starts, keeps the connection's key and base URL (the hosted Mem0 Platform when it names none) on the IGlobal instance
until the control ends, and sends the key only to that base URL. A base URL of the node's own beside a connection is
refused. Every stored configuration with a key of its own asks for no connection and runs exactly as before.

Pure-Python, on the stand-ins test_tools imports the node under, with rocketlib's stand-in server; the clear-text
check is the real one, which test_tools binds from its own file. Nothing reaches a network.
"""

from __future__ import annotations

import json
import types
from pathlib import Path

import pytest
from rocketlib.testing.credentials import StandInServer

from .test_cleartext_key import sessions  # noqa: F401
from .test_tools import IGlobalMod, IInstanceMod, _instance, captured  # noqa: F401

SERVICES = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'tool_mem0' / 'services.json'

#: The key the server's connection holds in these tests: another account's than the node's own (OWN_KEY)
CONNECTION_KEY = 'm0-connection-key-placeholder-7'

#: A key of the node's own, as a stored pipeline holds one
OWN_KEY = 'm0-own-key-placeholder-3'

#: The connection the server hands the node in these tests: a key, on the hosted Mem0 Platform
CONNECTION = {'api_key': CONNECTION_KEY}

#: The remote host no refusal may name
REMOTE_HOST = 'mem0.corp.example'

#: Every call's settings, as the instance reads them (test_tools' defaults)
CALL_SETTINGS = {
    'user_id': 'alice',
    'agent_id': '',
    'run_id': '',
    'app_id': '',
    'infer': True,
    'wait': True,
    'ingest_timeout': 30,
    'search_limit': 10,
}


def _services() -> dict:
    """The node's services.json: JSON with ``//`` comment lines."""
    lines = [line for line in SERVICES.read_text(encoding='utf-8').splitlines() if not line.strip().startswith('//')]
    return json.loads('\n'.join(lines))


def _served(monkeypatch, fields=None) -> StandInServer:
    """The node's server, serving ``fields`` (CONNECTION when None) as its ``mem0`` connection; it records each fetch."""
    served = StandInServer({'mem0': CONNECTION if fields is None else fields})
    # The stand-in base carries no server: set on the class, which monkeypatch restores
    monkeypatch.setattr(IGlobalMod.IGlobal, 'server', served, raising=False)
    return served


def _begin(api_key: str = '', base_url: str = 'https://api.mem0.ai'):
    """An IGlobal started on a stored ``api_key`` (empty: the connection mode) and ``base_url``."""
    glb = IGlobalMod.IGlobal()
    glb.config = types.SimpleNamespace(api_key=api_key, base_url=base_url)
    glb.beginGlobal()
    return glb


# ==== The service file ================================================================


def test_the_service_declares_a_mem0_connection_for_a_node_with_no_key_only():
    services = _services()
    block = services['credentials']
    assert block['type'] == 'mem0' and block['label'] == 'Mem0' and block['description']
    assert block['when'] == {'api_key': [None]}
    assert block['properties'] == ['mem0_connection.api_key', 'mem0_connection.base_url']
    definitions = services['propertyDefinitions']
    key = definitions['mem0_connection.api_key']
    assert key['secret'] is True and key['required'] is True
    address = definitions['mem0_connection.base_url']
    assert address['format'] == 'url' and address['default'] == 'https://api.mem0.ai'
    assert 'required' not in address and not address.get('secret')
    # The node keeps its own key, secret and optional now, so it can be left empty
    own = definitions['mem0.api_key']
    assert own['secret'] is True and own.get('optional') is True and 'required' not in own
    # The connection's fields are the connection's: none is in the node's own settings
    assert not set(block['properties']) & set(services['properties'])


# ==== The connection mode ===============================================================


def test_a_node_with_no_key_asks_once_and_its_session_gets_the_connections_key(monkeypatch, sessions):  # noqa: F811
    """Fails on a node with no connection: it stops with its missing-key error instead of asking."""
    served = _served(monkeypatch)

    glb = _begin()

    assert served.fetches == [('mem0', ())]
    assert len(sessions) == 1 and glb.base_url == 'https://api.mem0.ai'
    assert IInstanceMod._headers(glb)['Authorization'] == f'Token {CONNECTION_KEY}'
    # The key is the instance's, not the class's, and the control's end lets it go
    assert glb.__dict__['api_key'] == CONNECTION_KEY and IGlobalMod.IGlobal.api_key == ''
    glb.endGlobal()
    assert glb.api_key == '' and glb.session is None


def test_a_call_reaches_the_connections_base_url_carrying_its_key(monkeypatch, sessions, captured):  # noqa: F811
    _served(monkeypatch, {**CONNECTION, 'base_url': ' https://mem0.self.example/ '})
    glb = _begin()
    glb.call_settings = dict(CALL_SETTINGS)
    captured['search'] = []

    _instance(glb).recall({'query': 'diet'})

    call = captured['calls'][-1]
    assert call['url'] == 'https://mem0.self.example/v1/memories/search/'
    assert call['headers']['Authorization'] == f'Token {CONNECTION_KEY}'
    glb.endGlobal()


@pytest.mark.parametrize('same', ['https://api.mem0.ai/', 'HTTPS://API.Mem0.AI', 'https://api.mem0.ai:443', ''])
def test_the_nodes_default_base_url_in_any_spelling_is_no_setting_of_its_own(monkeypatch, sessions, same):  # noqa: F811
    served = _served(monkeypatch)

    glb = _begin(base_url=same)

    assert served.fetches == [('mem0', ())]
    assert glb.api_key == CONNECTION_KEY and glb.base_url == 'https://api.mem0.ai'
    glb.endGlobal()


@pytest.mark.parametrize('own', ['https://mem0.self.example', 'https://api.mem0.ai/v2', 'http://localhost:8888'])
def test_a_base_url_of_the_nodes_own_beside_a_connection_is_refused(monkeypatch, sessions, own):  # noqa: F811
    served = _served(monkeypatch)

    with pytest.raises(ValueError, match="its base URL is the connection's") as refused:
        _begin(base_url=own)

    assert served.fetches == [] and sessions == []
    assert 'self.example' not in str(refused.value) and CONNECTION_KEY not in str(refused.value)


# ==== A refused fetch ===================================================================


def test_a_refused_fetch_reaches_the_person_in_the_servers_words_and_no_session_opens(monkeypatch, sessions):  # noqa: F811
    served = _served(monkeypatch)
    served.refuse('mem0', 'unavailable', 'this node has no connection chosen')
    glb = IGlobalMod.IGlobal()
    glb.config = types.SimpleNamespace(api_key='', base_url='https://api.mem0.ai')

    with pytest.raises(ValueError) as refused:
        glb.beginGlobal()

    message = str(refused.value)
    assert 'this node has no connection chosen' in message and 'Settings > Agent Connections' in message
    assert served.fetches == [('mem0', ())]
    assert sessions == [] and glb.session is None and glb.api_key == ''


def test_a_server_with_no_connection_for_the_node_is_refused_in_its_own_words(monkeypatch, sessions):  # noqa: F811
    served = StandInServer()
    monkeypatch.setattr(IGlobalMod.IGlobal, 'server', served, raising=False)

    with pytest.raises(ValueError, match='the node has no connection of this type in this run'):
        _begin()

    assert served.fetches == [('mem0', ())] and sessions == []


@pytest.mark.parametrize('blank', ['', '   ', None])
def test_a_connection_with_no_key_is_refused_before_a_session_opens(monkeypatch, sessions, blank):  # noqa: F811
    _served(monkeypatch, {'api_key': blank, 'base_url': 'https://api.mem0.ai'})

    with pytest.raises(ValueError, match="connection's API key is empty"):
        _begin()

    assert sessions == []


# ==== Every stored configuration with a key runs as before ================================


def test_a_node_with_its_own_key_asks_for_no_connection_and_uses_its_own_settings(monkeypatch, sessions):  # noqa: F811
    served = _served(monkeypatch)

    glb = _begin(api_key=OWN_KEY, base_url='https://mem0.self.example/')

    assert served.fetches == []
    assert len(sessions) == 1 and glb.base_url == 'https://mem0.self.example'
    assert IInstanceMod._headers(glb)['Authorization'] == f'Token {OWN_KEY}'
    glb.endGlobal()


@pytest.mark.parametrize('stored_key', ['', '   ', '\t', OWN_KEY], ids=['empty', 'spaces', 'tab', 'own-key'])
def test_the_node_fetches_a_connection_exactly_when_the_servers_when_holds(monkeypatch, sessions, stored_key):  # noqa: F811
    """
    The node asks for a connection exactly when the server's "when" holds for its key, a whitespace-only one too.

    Red on the code that decided on the key as stored: a whitespace-only key, which the server reads as empty (and so
    holds a connection for), skipped the fetch and failed the start.
    """
    from ai.modules.task.task_credentials import _empty

    served = _served(monkeypatch)

    try:
        glb = _begin(api_key=stored_key)
    except ValueError as refused:
        pytest.fail(f'the start failed: {refused}')

    on_connection = served.fetches == [('mem0', ())]
    assert on_connection is _empty(stored_key)
    assert IInstanceMod._headers(glb)['Authorization'] == f'Token {CONNECTION_KEY if on_connection else OWN_KEY}'
    glb.endGlobal()


# ==== The http rule on the connection path ===============================================


@pytest.mark.parametrize('base_url', [f'http://{REMOTE_HOST}', f'http://{REMOTE_HOST}:8888/', 'http://0.0.0.0:8888'])
def test_the_connections_key_over_http_to_another_machine_is_refused_in_words(monkeypatch, sessions, base_url):  # noqa: F811
    """http:// to another machine is refused naming the setting, before the session that sends the key opens."""
    _served(monkeypatch, {**CONNECTION, 'base_url': base_url})

    with pytest.raises(ValueError) as refused:
        _begin()

    message = str(refused.value)
    assert 'This Mem0 connection' in message and 'clear text' in message and 'base URL' in message
    assert CONNECTION_KEY not in message and REMOTE_HOST not in message and '0.0.0.0' not in message
    assert sessions == []


@pytest.mark.parametrize('base_url', ['http://localhost:8888', 'http://127.0.0.1:8888', 'http://[::1]:8888'])
def test_the_connections_key_over_http_to_this_machine_is_sent(monkeypatch, sessions, base_url):  # noqa: F811
    """A Mem0 on this machine (how the node runs in development) still gets the connection's key over http://."""
    _served(monkeypatch, {**CONNECTION, 'base_url': base_url + '/'})

    glb = _begin()

    assert len(sessions) == 1 and glb.base_url == base_url
    assert IInstanceMod._headers(glb)['Authorization'] == f'Token {CONNECTION_KEY}'
    glb.endGlobal()


# ==== No error names a secret ===========================================================


@pytest.mark.parametrize(
    ('fields', 'node_base_url'),
    [
        ({**CONNECTION, 'base_url': f'http://{REMOTE_HOST}'}, 'https://api.mem0.ai'),
        ({**CONNECTION, 'base_url': 'http://10.0.0.5:8888'}, 'https://api.mem0.ai'),
        (CONNECTION, 'https://mem0.self.example'),
        ({'api_key': '  '}, 'https://api.mem0.ai'),
    ],
)
def test_no_refusal_on_a_connection_quotes_its_key(monkeypatch, sessions, fields, node_base_url):  # noqa: F811
    _served(monkeypatch, fields)

    with pytest.raises(Exception) as refused:
        _begin(base_url=node_base_url)

    assert CONNECTION_KEY not in str(refused.value) and CONNECTION_KEY not in repr(refused.value)
    assert sessions == []


def test_an_own_key_over_http_to_another_machine_is_refused_as_before_unquoted(monkeypatch, sessions):  # noqa: F811
    """An own key on plain http:// to another machine is refused as before; the refusal quotes no key."""
    served = _served(monkeypatch)

    with pytest.raises(ValueError) as refused:
        _begin(api_key=OWN_KEY, base_url=f'http://{REMOTE_HOST}')

    assert served.fetches == []
    assert 'The Mem0 node' in str(refused.value) and OWN_KEY not in str(refused.value)
    assert sessions == []


# ==== A login written into the base URL =================================================

#: A user name and password written into a base URL, which no refusal may quote
URL_USER, URL_PASSWORD = 'url-user-not-for-the-message', 'url-password-not-for-the-message'


@pytest.mark.parametrize(
    ('fields', 'own', 'words'),
    [
        ({**CONNECTION, 'base_url': f'https://{URL_USER}:{URL_PASSWORD}@{REMOTE_HOST}'}, {}, "This Mem0 connection's"),
        (
            CONNECTION,
            {'api_key': OWN_KEY, 'base_url': f'https://{URL_USER}:{URL_PASSWORD}@{REMOTE_HOST}'},
            "The Mem0 node's",
        ),
    ],
    ids=['connection', 'own settings'],
)
def test_a_base_url_with_a_login_before_its_host_is_refused_naming_neither(monkeypatch, sessions, fields, own, words):  # noqa: F811
    """Red on the code before the check: the session opened on a base URL that carries a login."""
    _served(monkeypatch, fields)

    with pytest.raises(ValueError) as refused:
        _begin(**own)

    message = str(refused.value)
    assert message.startswith(f'{words} base URL holds a user name or password'), message
    assert URL_USER not in message and URL_PASSWORD not in message and REMOTE_HOST not in message
    assert sessions == []
