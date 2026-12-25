# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Telegram Bot on its Telegram connection: the bot token is always the one the server holds.

The endpoint asks the server for the node's ``telegram`` connection in ``beginEndpoint`` (the control's own work, for
a self-driven source), keeps its token on the IEndpoint instance until ``endEndpoint``, and sends it only to the
Telegram Bot API. The node has no code path for a bot token of its own. Nothing reaches a network: the bot's session is recorded.
"""

from __future__ import annotations

import asyncio
import json
import threading
import types
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from rocketlib.config import ConfigError

from ..framework.controls import resolved_config
from .test_endpoint import _make_endpoint, _scheduled, _shared_server_mock

SERVICES = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'telegram' / 'services.json'

#: The connection the server hands the endpoint in these tests
CONNECTION = {'token': '123456:connection-token-placeholder'}

#: The node's stored config: it names its connection, and holds no token
STORED = {'connection': 'Telegram bot', 'parameters': {'mode': 'polling', 'webhookUrl': ''}}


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


def _endpoint(root=None, parameters=None):
    """An endpoint whose stored config has ``root`` at its root and ``parameters`` in its bot group."""
    ep = _make_endpoint()
    # No token until beginEndpoint takes the connection's
    del ep._bot_token
    ep.endpoint.serviceConfig = dict(root or {})
    ep._get_telegram_config = MagicMock(return_value=dict(parameters or {'mode': 'polling', 'webhookUrl': ''}))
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


def test_the_service_always_takes_a_telegram_connection_and_declares_no_token_of_its_own():
    services = _services()
    block = services['credentials']
    assert block['type'] == 'telegram' and block['label'] == 'Telegram bot' and block['description']
    assert 'when' not in block
    assert block['properties'] == ['telegram_connection.token']
    definitions = services['propertyDefinitions']
    assert definitions['telegram_connection.token']['secret'] is True
    assert definitions['telegram_connection.token']['required'] is True
    # No sign-in selector, and no token of the node's own
    assert 'telegram.authMode' not in definitions and 'telegram.botToken' not in definitions
    own_secrets = [
        name for name, field in definitions.items() if field.get('secret') and name not in block['properties']
    ]
    assert own_secrets == []
    assert services['properties'][:1] == ['type']
    [group] = [p for p in services['properties'] if isinstance(p, dict) and p.get('name') == 'parameters']
    assert group['properties'] == ['telegram.mode', 'telegram.webhookUrl']


def test_the_stored_config_names_its_connection_and_a_sign_in_choice_or_token_is_refused():
    """The engine resolves the stored shape; a stored sign-in choice or bot token is an unknown key."""
    for stale in ({'authMode': 'settings'}, {'parameters': {'botToken': 'own-token-abcdef'}}):
        with pytest.raises(ConfigError) as refused:
            resolved_config('rocketride.telegram', {**stale, 'parameters': {**stale.get('parameters', {})}})
        assert 'own-token-abcdef' not in str(refused.value)
    config = resolved_config('rocketride.telegram', STORED)
    assert config.mode == 'polling'


# ==== The endpoint takes its token from its connection ===================================


def test_the_endpoint_asks_once_and_holds_the_connections_token_on_the_instance(monkeypatch):
    """Red on the code whose stored config with no sign-in choice ran on the node's own token and asked nothing."""
    from telegram.IEndpoint import IEndpoint

    asked = _server(monkeypatch)
    ep = _endpoint()
    ep.beginEndpoint()
    assert asked == ['telegram']
    assert _run_token(ep) == CONNECTION['token']
    # The class holds nothing of it, and the endpoint's end lets it go
    assert IEndpoint._bot_token == ''
    ep.endEndpoint()
    assert '_bot_token' not in ep.__dict__
    assert ep._bot_token == ''


@pytest.mark.parametrize('root', [{'authMode': 'settings'}, {}], ids=['settings-choice', 'no-choice'])
def test_the_node_has_no_code_path_for_a_bot_token_of_its_own(monkeypatch, root):
    """Red on the code that ran on the node's own Bot Token and fetched nothing."""
    asked = _server(monkeypatch)
    ep = _endpoint(root, {'botToken': 'own-token-abcdef', 'mode': 'polling', 'webhookUrl': ''})
    ep.beginEndpoint()
    assert asked == ['telegram']
    assert _run_token(ep) == CONNECTION['token']


def test_a_reply_goes_to_the_bot_api_carrying_the_connections_token(monkeypatch):
    _server(monkeypatch)
    ep = _endpoint()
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


# ==== Refusals ========================================================================


def test_no_connection_is_refused_naming_the_remedy(monkeypatch):
    _server(monkeypatch, refusal=RuntimeError('this node has no connection chosen'))
    ep = _endpoint()
    with pytest.raises(RuntimeError) as refused:
        ep.beginEndpoint()
    message = str(refused.value)
    assert 'no connection chosen' in message and 'Settings > Agent Connections' in message


def test_a_connection_with_an_empty_token_is_refused(monkeypatch):
    _server(monkeypatch, {'token': ' '})
    ep = _endpoint()
    with pytest.raises(RuntimeError, match="connection's bot token is empty"):
        ep.beginEndpoint()
