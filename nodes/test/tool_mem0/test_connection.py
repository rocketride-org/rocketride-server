# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Mem0 on its Mem0 connection: the node holds no API key or base URL of its own.

The node asks the server for its ``mem0`` connection when the control starts, keeps the connection's key and base
URL (the hosted Mem0 Platform when it names none) on the IGlobal instance until the control ends, and sends the key
only to that base URL.

Pure-Python, on the stand-ins test_tools imports the node under, with rocketlib's stand-in server. Nothing reaches
a network.
"""

from __future__ import annotations

import json
import types
from pathlib import Path

import pytest
from rocketlib.testing.credentials import StandInServer

from .test_tools import IGlobalMod, IInstanceMod, _instance, captured  # noqa: F401

SERVICES = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'tool_mem0' / 'services.json'

#: The key the server's connection holds in these tests
CONNECTION_KEY = 'm0-connection-key-placeholder-7'

#: A key of the node's own, written by hand: the node declares none
OWN_KEY = 'm0-own-key-placeholder-3'

#: The connection the server hands the node in these tests: a key, on the hosted Mem0 Platform
CONNECTION = {'api_key': CONNECTION_KEY}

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


@pytest.fixture
def sessions(monkeypatch):
    """Every HTTP session the node opens, on a stand-in for requests.Session that sends nothing."""
    opened: list = []

    class _Cookies:
        policy = None

        def set_policy(self, policy):
            self.policy = policy

    class _Session:
        trust_env = True

        def __init__(self):
            self.cookies = _Cookies()
            self.adapters = {}
            opened.append(self)

        def mount(self, prefix, adapter):
            self.adapters[prefix] = adapter

        def close(self):
            pass

    monkeypatch.setattr(IInstanceMod.requests, 'Session', _Session, raising=False)
    return opened


def _served(monkeypatch, fields=None) -> StandInServer:
    """The node's server, serving ``fields`` (CONNECTION when None) as its ``mem0`` connection; it records each fetch."""
    served = StandInServer({'mem0': CONNECTION if fields is None else fields})
    # The stand-in base carries no server: set on the class, which monkeypatch restores
    monkeypatch.setattr(IGlobalMod.IGlobal, 'server', served, raising=False)
    return served


def _begin(**stored):
    """An IGlobal started on a resolved config holding ``stored`` (none: the node names only its connection)."""
    glb = IGlobalMod.IGlobal()
    glb.config = types.SimpleNamespace(**stored)
    glb.beginGlobal()
    return glb


# ==== The service file ================================================================


def test_the_service_always_takes_a_mem0_connection():
    services = _services()
    block = services['credentials']
    assert block['type'] == 'mem0' and block['label'] == 'Mem0' and block['description']
    assert 'when' not in block
    assert block['properties'] == ['mem0_connection.api_key', 'mem0_connection.base_url']
    definitions = services['propertyDefinitions']
    key = definitions['mem0_connection.api_key']
    assert key['secret'] is True and key['required'] is True
    address = definitions['mem0_connection.base_url']
    assert address['format'] == 'url' and address['default'] == 'https://api.mem0.ai'
    assert 'required' not in address and not address.get('secret')
    # The key and base URL are the connection's only: the node declares none of its own, and no secret
    for name in ('mem0.api_key', 'mem0.base_url'):
        assert name not in definitions, name
    own_secrets = [
        name for name, field in definitions.items() if field.get('secret') and name not in block['properties']
    ]
    assert own_secrets == []
    # The connection's fields are the connection's: none is in the node's own settings
    assert not set(block['properties']) & set(services['properties'])


# ==== The connection ======================================================================


def test_the_node_asks_once_and_its_session_gets_the_connections_key(monkeypatch, sessions):
    served = _served(monkeypatch)

    glb = _begin()

    assert served.fetches == ['mem0']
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


def test_a_login_in_the_base_url_never_reaches_a_request(monkeypatch, sessions, captured):  # noqa: F811
    """Failing first: requests made the URL's login a Basic header in place of the Token the node sends."""
    _served(monkeypatch, {**CONNECTION, 'base_url': 'https://url-user:url-password@mem0.self.example/'})
    glb = _begin()
    glb.call_settings = dict(CALL_SETTINGS)
    captured['search'] = []

    _instance(glb).recall({'query': 'diet'})

    call = captured['calls'][-1]
    assert call['url'] == 'https://mem0.self.example/v1/memories/search/'
    assert call['headers']['Authorization'] == f'Token {CONNECTION_KEY}'
    glb.endGlobal()


@pytest.mark.parametrize('blank', ['', '   ', None])
def test_a_connection_naming_no_base_url_goes_to_the_hosted_platform(monkeypatch, sessions, blank):
    _served(monkeypatch, {**CONNECTION, 'base_url': blank})

    glb = _begin()

    assert glb.base_url == 'https://api.mem0.ai'
    glb.endGlobal()


# ==== No code path for a setting the node does not declare ===============================


@pytest.mark.parametrize(
    'stored',
    [
        {'api_key': OWN_KEY, 'base_url': 'https://api.mem0.ai'},
        {'api_key': OWN_KEY, 'base_url': 'https://mem0.self.example/'},
        {'api_key': '', 'base_url': 'https://mem0.self.example/'},
    ],
    ids=['key', 'key-and-url', 'url-only'],
)
def test_the_node_has_no_code_path_for_a_key_or_base_url_of_its_own(monkeypatch, sessions, stored):
    """Red on the code that used the node's own key, or refused its own base URL, and asked for no connection."""
    served = _served(monkeypatch)

    try:
        glb = _begin(**stored)
    except Exception as refused:
        pytest.fail(f'the start failed: {refused}')

    assert served.fetches == ['mem0']
    assert glb.base_url == 'https://api.mem0.ai'
    assert IInstanceMod._headers(glb)['Authorization'] == f'Token {CONNECTION_KEY}'
    glb.endGlobal()


# ==== A refused fetch ===================================================================


def test_a_refused_fetch_reaches_the_person_in_the_servers_words_and_no_session_opens(monkeypatch, sessions):
    served = _served(monkeypatch)
    served.refuse('mem0', 'unavailable', 'this node has no connection chosen')
    glb = IGlobalMod.IGlobal()
    glb.config = types.SimpleNamespace()

    with pytest.raises(ValueError) as refused:
        glb.beginGlobal()

    message = str(refused.value)
    assert 'this node has no connection chosen' in message and 'Settings > Agent Connections' in message
    assert served.fetches == ['mem0']
    assert sessions == [] and glb.session is None and glb.api_key == ''


def test_a_server_with_no_connection_for_the_node_is_refused_in_its_own_words(monkeypatch, sessions):
    served = StandInServer()
    monkeypatch.setattr(IGlobalMod.IGlobal, 'server', served, raising=False)

    with pytest.raises(ValueError, match='the node has no connection of this type in this run'):
        _begin()

    assert served.fetches == ['mem0'] and sessions == []


@pytest.mark.parametrize('blank', ['', '   ', None])
def test_a_connection_with_no_key_is_refused_before_a_session_opens(monkeypatch, sessions, blank):
    _served(monkeypatch, {'api_key': blank, 'base_url': 'https://api.mem0.ai'})

    with pytest.raises(ValueError, match="connection's API key is empty") as refused:
        _begin()

    assert CONNECTION_KEY not in str(refused.value)
    assert sessions == []
