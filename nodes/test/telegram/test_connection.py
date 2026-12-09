# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Telegram Bot on a Telegram connection: with Sign in with set to a connection, the bot token is the one the server holds.

``authMode`` "connection" asks the server for the node's ``telegram`` connection in ``beginEndpoint`` (the control's
own work, for a self-driven source), keeps its token on the IEndpoint instance until ``endEndpoint``, and sends it
only to the Telegram Bot API. Every stored configuration (no authMode) and the "settings" mode ask for no connection
and run exactly as before. Nothing reaches a network: the bot's session is recorded.
"""

from __future__ import annotations

import asyncio
import json
import threading
import types
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from .test_endpoint import _make_endpoint, _scheduled, _shared_server_mock

SERVICES = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'telegram' / 'services.json'

#: The connection the server hands the endpoint in these tests
CONNECTION = {'token': '123456:connection-token-placeholder'}


def _services() -> dict:
    """The node's services.json: JSON with ``//`` comment lines."""
    lines = [line for line in SERVICES.read_text(encoding='utf-8').splitlines() if not line.strip().startswith('//')]
    return json.loads('\n'.join(lines))


def _server(monkeypatch, fields=None, *, refusal=None):
    """The endpoint's server: hands ``fields`` as its connection (or raises ``refusal``); returns the types asked."""
    from telegram.IEndpoint import IEndpoint

    asked: list = []

    def credentials(type, scopes=()):  # noqa: A002 - rocketlib's own name
        asked.append(type)
        if refusal is not None:
            raise refusal
        return types.SimpleNamespace(type=type, fields=dict(fields if fields is not None else CONNECTION))

    monkeypatch.setattr(IEndpoint, 'server', types.SimpleNamespace(credentials=credentials), raising=False)
    return asked


def _endpoint(auth_mode=None, bot_token=''):
    """An endpoint whose stored config has ``auth_mode`` at its root (None: absent) and ``bot_token`` in its bot."""
    ep = _make_endpoint()
    ep.endpoint.serviceConfig = {} if auth_mode is None else {'authMode': auth_mode}
    ep._get_telegram_config = MagicMock(return_value={'botToken': bot_token, 'mode': 'polling', 'webhookUrl': ''})
    return ep


def _run_token(ep) -> str:
    """Run the endpoint's ``_run`` as the engine's scan does, and return the bot token its start was given."""
    started = []
    ep._start_on_loop = lambda loop, timeout=None: started.append(ep._bot_token)
    pre_set = threading.Event()
    pre_set.set()
    with (
        patch('ai.node.shared_web_server', _shared_server_mock()),
        patch('telegram.IEndpoint.threading.Event', return_value=pre_set),
        patch('telegram.IEndpoint.asyncio.run_coroutine_threadsafe', side_effect=_scheduled),
    ):
        ep._run()
    assert len(started) == 1
    return started[0]


# ==== The service file ================================================================


def test_the_service_declares_a_telegram_connection_for_the_connection_mode_only():
    services = _services()
    block = services['credentials']
    assert block['type'] == 'telegram' and block['label'] and block['description']
    assert block['when'] == {'authMode': ['connection']}
    assert block['properties'] == ['telegram_connection.token']
    definitions = services['propertyDefinitions']
    assert definitions['telegram_connection.token']['secret'] is True
    assert definitions['telegram_connection.token']['required'] is True
    # authMode is a root setting (a "when" names root settings only), today's behaviour by default
    assert services['properties'][1] == 'telegram.authMode'
    assert definitions['telegram.authMode']['default'] == 'settings'
    assert [value for value, _title in definitions['telegram.authMode']['enum']] == ['settings', 'connection']
    # The bot keeps its own token, secret, with its environment name, in its group; optional now
    own = definitions['telegram.botToken']
    assert own['secret'] is True and own['env'] == 'ROCKETRIDE_TELEGRAM_BOT_TOKEN'
    assert own.get('optional') is True and 'required' not in own
    [group] = [p for p in services['properties'] if isinstance(p, dict) and p.get('name') == 'parameters']
    assert group['properties'] == ['telegram.botToken', 'telegram.mode', 'telegram.webhookUrl']


# ==== Every stored configuration runs as before ==========================================


@pytest.mark.parametrize('auth_mode', [None, 'settings', 'something-else'])
def test_the_settings_mode_asks_for_no_connection_and_runs_on_the_nodes_token(monkeypatch, auth_mode):
    asked = _server(monkeypatch, refusal=AssertionError('no connection may be asked for'))
    ep = _endpoint(auth_mode, bot_token='own-token-abcdef')
    ep.beginEndpoint()
    assert asked == [] and '_connection_token' not in ep.__dict__
    assert _run_token(ep) == 'own-token-abcdef'


# ==== The connection mode ===============================================================


def test_the_connection_mode_asks_once_and_holds_the_token_on_the_instance(monkeypatch):
    from telegram.IEndpoint import IEndpoint

    asked = _server(monkeypatch)
    ep = _endpoint('connection')
    ep.beginEndpoint()
    assert asked == ['telegram']
    assert ep.__dict__['_connection_token'] == CONNECTION['token']
    assert _run_token(ep) == CONNECTION['token']
    # The class holds nothing of it, and the endpoint's end lets it go
    assert IEndpoint._connection_token == '' and IEndpoint._bot_token == ''
    ep.endEndpoint()
    assert '_connection_token' not in ep.__dict__ and '_bot_token' not in ep.__dict__
    assert ep._connection_token == '' and ep._bot_token == ''


def test_a_reply_goes_to_the_bot_api_carrying_the_connections_token(monkeypatch):
    _server(monkeypatch)
    ep = _endpoint('connection')
    ep.beginEndpoint()
    _run_token(ep)
    sent = []

    class _Reply:
        async def __aenter__(self):
            return types.SimpleNamespace(json=lambda: asyncio.sleep(0, result={'ok': True}))

        async def __aexit__(self, *exc):
            return False

    ep._http_session = types.SimpleNamespace(post=lambda url, **kwargs: sent.append((url, kwargs)) or _Reply())
    ep._outbound = {}
    asyncio.run(ep._send_message(42, 'hello'))
    assert sent == [
        (f'https://api.telegram.org/bot{CONNECTION["token"]}/sendMessage', {'json': {'chat_id': 42, 'text': 'hello'}})
    ]
    ep.endEndpoint()


def test_a_bot_token_of_the_nodes_own_beside_a_connection_is_refused(monkeypatch):
    asked = _server(monkeypatch)
    ep = _endpoint('connection', bot_token='own-token-abcdef')
    with pytest.raises(RuntimeError, match='its own Bot Token must be empty') as refused:
        ep.beginEndpoint()
    assert asked == [] and 'own-token-abcdef' not in str(refused.value)


def test_no_connection_is_refused_naming_the_remedy(monkeypatch):
    _server(monkeypatch, refusal=RuntimeError('this node has no connection chosen'))
    ep = _endpoint('connection')
    with pytest.raises(RuntimeError) as refused:
        ep.beginEndpoint()
    message = str(refused.value)
    assert 'no connection chosen' in message and 'Settings > Agent Connections' in message


def test_a_connection_with_an_empty_token_is_refused(monkeypatch):
    _server(monkeypatch, {'token': ' '})
    ep = _endpoint('connection')
    with pytest.raises(RuntimeError, match="connection's bot token is empty"):
        ep.beginEndpoint()
