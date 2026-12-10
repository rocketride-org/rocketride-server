# MIT License
# Copyright (c) 2026 Aparavi Software AG
# Tests for rocketride_mcp.sse_server.

"""The SSE server builds its RocketRide client from the same settings the stdio server reads."""

from unittest.mock import MagicMock

import pytest

import rocketride_mcp.sse_server as sse_server_mod


def test_the_sse_client_is_built_from_the_settings_key_and_uri(
    env_rocketride: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Settings names the key apikey: reading another attribute raised AttributeError on every SSE tool call
    made = MagicMock(name='RocketRideClient')
    monkeypatch.setattr(sse_server_mod, 'RocketRideClient', made)

    client = sse_server_mod._get_client()

    made.assert_called_once_with(uri='wss://test.example.com', auth='test-api-key')
    assert client is made.return_value


def test_the_sse_client_takes_the_apikey_spelling_too(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv('ROCKETRIDE_AUTH', raising=False)
    monkeypatch.setenv('ROCKETRIDE_APIKEY', 'fallback-key')
    monkeypatch.setenv('ROCKETRIDE_URI', 'wss://fallback.example.com')
    made = MagicMock(name='RocketRideClient')
    monkeypatch.setattr(sse_server_mod, 'RocketRideClient', made)

    sse_server_mod._get_client()

    made.assert_called_once_with(uri='wss://fallback.example.com', auth='fallback-key')
