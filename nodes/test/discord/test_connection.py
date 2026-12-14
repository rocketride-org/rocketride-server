# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Discord Bot on a Discord connection: with Sign in with set to a connection, the bot token is the one the server holds.

``authMode`` "connection" asks the server for the node's ``discord`` connection in ``beginEndpoint`` (the control's
own work, for a self-driven source), keeps its bot token on the IEndpoint instance until ``endEndpoint``, and hands
it only to the Gateway client, which talks to Discord's fixed https and wss addresses. Every stored configuration
(no authMode) and the "settings" mode ask for no connection and run exactly as before. Nothing reaches a network:
the shared web server is a stand-in that ends ``_run`` before the bot starts, and the Gateway client is a mock.
"""

from __future__ import annotations

import asyncio
import sys
import threading
import types
from unittest import mock

import pytest
from rocketlib.testing.credentials import StandInServer

from .test_process_message import _ENDPOINT_MODULE, IEndpoint, _load_services_json

#: The connection the server hands the endpoint in these tests
CONNECTION = {'botToken': 'connection-bot-token-placeholder-abcdef'}

#: A bot token of the node's own, as a stored pipeline holds one
OWN_TOKEN = 'own-bot-token-placeholder-123456'


class _Stop(Exception):
    """Raised in place of the shared web server, to end ``_run`` once its config block has run."""


@pytest.fixture(autouse=True)
def _endpoint_base(monkeypatch):
    """The real IEndpointBase's begin and end hooks, which the module's stand-in base does not carry."""
    base = IEndpoint.__mro__[1]
    monkeypatch.setattr(base, 'beginEndpoint', lambda self: None, raising=False)
    monkeypatch.setattr(base, 'endEndpoint', lambda self: None, raising=False)


def _serve(monkeypatch, grants=None) -> StandInServer:
    """The endpoint's ``self.server``: serves ``grants`` (the Discord connection by default)."""
    served = StandInServer({'discord': CONNECTION} if grants is None else grants)
    monkeypatch.setattr(IEndpoint, 'server', served, raising=False)
    return served


def _endpoint(auth_mode=None, bot_token=''):
    """An endpoint whose stored config has ``auth_mode`` at its root (None: absent) and ``bot_token`` in its bot."""
    endpoint = IEndpoint.__new__(IEndpoint)
    config = {'parameters': {'botToken': bot_token}}
    if auth_mode is not None:
        config['authMode'] = auth_mode
    endpoint.endpoint = types.SimpleNamespace(serviceConfig=config)
    endpoint.target = None
    return endpoint


def _run_config(endpoint) -> None:
    """Run ``_run``'s config block, as the engine's scan does, and stop before it touches the engine."""
    node = types.ModuleType('ai.node')
    node.require_shared_web_server = mock.Mock(side_effect=_Stop())
    node.server_loop = None
    ai = types.ModuleType('ai')
    ai.__path__ = []
    ai.node = node
    with mock.patch.dict(sys.modules, {'ai': ai, 'ai.node': node}), pytest.raises(_Stop):
        endpoint._run()


def _gateway_token(endpoint) -> str:
    """Run ``_run``'s config and the Gateway runner with a mock client; return the token the client was started with."""
    _run_config(endpoint)
    endpoint._bot = mock.Mock()
    endpoint._bot.start = mock.AsyncMock(return_value=None)
    endpoint._closing = True
    endpoint._fatal_error = None
    endpoint._shutdown_event = threading.Event()
    asyncio.run(endpoint._bot_runner())
    endpoint._bot.start.assert_awaited_once()
    return endpoint._bot.start.await_args.args[0]


# ==== The service file ================================================================


def test_the_service_declares_a_discord_connection_for_the_connection_mode_only():
    services = _load_services_json()
    block = services['credentials']
    assert block['type'] == 'discord' and block['label'] == 'Discord' and block['description']
    assert block['when'] == {'authMode': ['connection']}
    assert block['properties'] == ['discord_connection.botToken']
    definitions = services['propertyDefinitions']
    assert definitions['discord_connection.botToken']['secret'] is True
    assert definitions['discord_connection.botToken']['required'] is True
    # authMode is a root setting (a "when" names root settings only), today's behaviour by default
    assert services['properties'][1] == 'discord.authMode'
    assert definitions['discord.authMode']['default'] == 'settings'
    assert [value for value, _title in definitions['discord.authMode']['enum']] == ['settings', 'connection']
    # The bot keeps its own token, secret, in its group; optional now, and no setting names a server variable
    own = definitions['discord.botToken']
    assert own['secret'] is True and own.get('optional') is True and 'required' not in own
    assert not [name for name, field in definitions.items() if 'env' in field]


def test_the_connection_carries_no_address_so_the_token_goes_only_to_discord():
    # discord.py fixes Discord's API and Gateway addresses (https and wss): no setting of the node, and no field of
    # its connection, names an address the token could reach over plain http
    definitions = _load_services_json()['propertyDefinitions']
    assert not [name for name, field in definitions.items() if field.get('format') == 'url']
    assert not [
        name for name in definitions if name.startswith('discord_connection.') and name != 'discord_connection.botToken'
    ]


# ==== Every stored configuration runs as before ==========================================


@pytest.mark.parametrize('auth_mode', [None, 'settings', 'something-else'])
def test_the_settings_mode_asks_for_no_connection_and_runs_on_the_nodes_token(monkeypatch, auth_mode):
    served = _serve(monkeypatch)
    endpoint = _endpoint(auth_mode, bot_token=OWN_TOKEN)
    endpoint.beginEndpoint()
    assert served.fetches == [] and '_connection_token' not in endpoint.__dict__
    assert _gateway_token(endpoint) == OWN_TOKEN


# ==== The connection mode ===============================================================


def test_the_connection_mode_asks_once_and_the_gateway_client_gets_the_connections_token(monkeypatch):
    # The node's own Bot Token is empty: on the code before the connection existed no connection was asked for,
    # and the start failed with "missing bot token"
    served = _serve(monkeypatch)
    endpoint = _endpoint('connection')
    endpoint.beginEndpoint()
    assert served.fetches == [('discord', ())]
    assert endpoint.__dict__['_connection_token'] == CONNECTION['botToken']
    assert _gateway_token(endpoint) == CONNECTION['botToken']
    assert served.fetches == [('discord', ())]


def test_the_token_is_held_on_the_instance_and_goes_at_the_end(monkeypatch):
    _serve(monkeypatch)
    endpoint = _endpoint('connection')
    endpoint.beginEndpoint()
    _run_config(endpoint)
    # The class holds nothing of it, and the endpoint's end lets it go
    assert IEndpoint._connection_token == '' and IEndpoint._bot_token == ''
    endpoint.endEndpoint()
    assert '_connection_token' not in endpoint.__dict__ and '_bot_token' not in endpoint.__dict__
    assert endpoint._connection_token == '' and endpoint._bot_token == ''


def test_a_bot_token_of_the_nodes_own_beside_a_connection_is_refused(monkeypatch):
    served = _serve(monkeypatch)
    endpoint = _endpoint('connection', bot_token=OWN_TOKEN)
    with pytest.raises(RuntimeError, match='its own Bot Token must be empty') as refused:
        endpoint.beginEndpoint()
    assert served.fetches == []
    assert OWN_TOKEN not in str(refused.value) and CONNECTION['botToken'] not in str(refused.value)


def test_a_refused_fetch_reaches_the_person_in_the_servers_words_and_no_client_is_built(monkeypatch):
    served = _serve(monkeypatch)
    served.refuse('discord', 'unavailable', 'this node has no connection chosen')
    endpoint = _endpoint('connection')
    with pytest.raises(RuntimeError) as refused:
        endpoint.beginEndpoint()
    message = str(refused.value)
    assert 'this node has no connection chosen' in message and 'Settings > Agent Connections' in message
    assert served.fetches == [('discord', ())]
    # Nothing was held, and no Gateway client exists
    assert '_connection_token' not in endpoint.__dict__ and endpoint._bot is None
    assert CONNECTION['botToken'] not in message


def test_a_connection_with_an_empty_token_is_refused(monkeypatch):
    _serve(monkeypatch, {'discord': {'botToken': ' '}})
    endpoint = _endpoint('connection')
    with pytest.raises(RuntimeError, match="connection's bot token is empty"):
        endpoint.beginEndpoint()
    assert '_connection_token' not in endpoint.__dict__ and endpoint._bot is None


def test_a_connection_of_the_wrong_shape_names_no_secret(monkeypatch):
    # A connection whose fields hold the token under another name is an empty token here, and the refusal quotes
    # none of the values it was handed
    _serve(monkeypatch, {'discord': {'token': CONNECTION['botToken']}})
    endpoint = _endpoint('connection')
    with pytest.raises(RuntimeError) as refused:
        endpoint.beginEndpoint()
    assert CONNECTION['botToken'] not in str(refused.value)


def test_the_monitor_shows_no_part_of_the_bot_token(monkeypatch):
    """Red on the code that showed the token's last 6 characters: the monitor masks whole secret values only."""
    _serve(monkeypatch)
    endpoint = _endpoint('connection')
    endpoint.beginEndpoint()
    _run_config(endpoint)
    handlers = {}

    class _Bot:
        """A Gateway client that records the handlers the endpoint registers and connects to nothing."""

        user = 'bot#0001'

        def __init__(self, **kwargs):
            pass

        def event(self, handler):
            handlers[handler.__name__] = handler
            return handler

    shown = mock.Mock()
    monkeypatch.setattr(_ENDPOINT_MODULE, 'commands', types.SimpleNamespace(Bot=_Bot))
    monkeypatch.setattr(_ENDPOINT_MODULE, 'monitorUser', shown)
    monkeypatch.setattr(_ENDPOINT_MODULE, '_config_warning', mock.Mock())
    endpoint._bot_runner = mock.AsyncMock()
    endpoint._backfill_limit = 0

    async def _ready():
        await endpoint._startup()
        await handlers['on_ready']()

    try:
        asyncio.run(_ready())
    finally:
        endpoint._pipeline_executor.shutdown(wait=False)

    shown.assert_called_once()
    [info] = shown.call_args.args[0]
    token = CONNECTION['botToken']
    # The key shown says only that one is set; the label ("Bot Token") is left out of the search, since the stand-in
    # token's own words would match it
    assert info['auth-key'] == '(set)'
    shown_values = repr({name: value for name, value in info.items() if name != 'auth-text'})
    leaked = [token[i : i + 4] for i in range(len(token) - 3) if token[i : i + 4] in shown_values]
    assert leaked == []
