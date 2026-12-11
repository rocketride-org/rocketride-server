# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Guild's trigger API key goes over plain http:// only to a Guild server on this machine.

Every call carries the key as HTTP Basic auth. A Guild Base URL of the node's own, or a Guild connection's custom
endpoint, on http:// to another machine is refused when the control starts, before the HTTP session holding the key
is built. A Guild server on this machine, https://, and a node whose key is only whitespace (it sends nothing) start
as before. Nothing reaches a network.
"""

from __future__ import annotations

import pytest

from .test_tool_guild import _run_begin_global
from .test_tool_guild_connection import _server, _sessions

#: The node's own key halves, which no refusal may quote
OWN_KEY = {'apiKeyId': 'own-kid-3', 'apiKeySecret': 'own-ksec-3'}

#: The connection's key halves, which no refusal may quote
CONNECTION = {'keyId': 'conn-kid-3', 'keySecret': 'conn-ksec-3'}

#: The node's place, which every configuration needs
PLACE = {'owner': 'acme', 'workspace': 'ws'}

#: The remote host no refusal may name
REMOTE_HOST = 'guild.corp.example'


def _assert_refusal_in_words(message: str, field: str, key: tuple) -> None:
    """The refusal says why and names the setting, never a key half or the host."""
    assert 'clear text' in message and field in message
    assert REMOTE_HOST not in message
    for half in key:
        assert half not in message


# ==== (a) http:// to another machine with the key is refused ==========================


@pytest.mark.parametrize('base_url', [f'http://{REMOTE_HOST}', f'http://{REMOTE_HOST}:8080/guild/'])
def test_the_nodes_own_key_on_an_http_base_url_on_another_machine_is_refused(monkeypatch, base_url):
    _server(monkeypatch, refusal=AssertionError('no connection may be asked for'))
    opened = _sessions(monkeypatch)
    with pytest.raises(ValueError) as refused:
        _run_begin_global({**PLACE, **OWN_KEY, 'baseUrl': base_url})
    _assert_refusal_in_words(str(refused.value), 'Guild base URL', tuple(OWN_KEY.values()))
    assert opened == []


def test_a_connections_key_on_an_http_endpoint_on_another_machine_is_refused(monkeypatch):
    _server(monkeypatch, {**CONNECTION, 'endpoint': f'http://{REMOTE_HOST}/'})
    opened = _sessions(monkeypatch)
    with pytest.raises(ValueError) as refused:
        _run_begin_global(dict(PLACE))
    _assert_refusal_in_words(str(refused.value), 'custom endpoint', tuple(CONNECTION.values()))
    assert 'Guild connection' in str(refused.value)
    assert opened == []


# ==== (b) a Guild server on this machine gets the key over http:// ======================


@pytest.mark.parametrize('base_url', ['http://localhost:8080', 'http://127.0.0.1:8080', 'http://[::1]:8080'])
def test_the_nodes_own_key_on_an_http_base_url_on_this_machine_starts(monkeypatch, base_url):
    _server(monkeypatch, refusal=AssertionError('no connection may be asked for'))
    opened = _sessions(monkeypatch)
    g = _run_begin_global({**PLACE, **OWN_KEY, 'baseUrl': base_url})
    assert opened == [('own-kid-3', 'own-ksec-3', '')]
    assert g.base_url == base_url and g.http.auth == ('own-kid-3', 'own-ksec-3')
    g.endGlobal()


def test_a_connections_key_on_an_http_endpoint_on_this_machine_starts(monkeypatch):
    _server(monkeypatch, {**CONNECTION, 'endpoint': 'http://127.0.0.1:8080/'})
    opened = _sessions(monkeypatch)
    g = _run_begin_global(dict(PLACE))
    assert opened == [('conn-kid-3', 'conn-ksec-3', '')]
    assert g.base_url == 'http://127.0.0.1:8080' and g.http.auth == ('conn-kid-3', 'conn-ksec-3')
    g.endGlobal()


# ==== (c) with no key to send, http:// to another machine is not refused =================


def test_a_whitespace_only_key_on_an_http_base_url_on_another_machine_starts(monkeypatch):
    """A whitespace-only key sends nothing (each call fails by name), so there is nothing to refuse."""
    _server(monkeypatch, refusal=AssertionError('no connection may be asked for'))
    g = _run_begin_global({**PLACE, 'apiKeyId': ' ', 'apiKeySecret': ' ', 'baseUrl': f'http://{REMOTE_HOST}'})
    assert g.base_url == f'http://{REMOTE_HOST}'
    g.endGlobal()


# ==== (d) https:// to another machine gets the key ======================================


def test_the_nodes_own_key_on_an_https_base_url_starts(monkeypatch):
    _server(monkeypatch, refusal=AssertionError('no connection may be asked for'))
    opened = _sessions(monkeypatch)
    g = _run_begin_global({**PLACE, **OWN_KEY, 'baseUrl': f'https://{REMOTE_HOST}'})
    assert opened == [('own-kid-3', 'own-ksec-3', '')] and g.http.auth == ('own-kid-3', 'own-ksec-3')
    g.endGlobal()


def test_a_connections_key_on_an_https_endpoint_starts(monkeypatch):
    _server(monkeypatch, {**CONNECTION, 'endpoint': f'https://{REMOTE_HOST}'})
    opened = _sessions(monkeypatch)
    g = _run_begin_global(dict(PLACE))
    assert opened == [('conn-kid-3', 'conn-ksec-3', '')] and g.base_url == f'https://{REMOTE_HOST}'
    g.endGlobal()
