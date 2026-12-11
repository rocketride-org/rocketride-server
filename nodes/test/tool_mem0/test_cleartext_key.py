# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Mem0's API key goes over plain http:// only to a Mem0 server on this machine.

Every request carries the key as a ``Token`` Authorization header. A Base URL on http:// to another machine is
refused when the control starts, before the HTTP session that sends the key is opened. A Mem0 server on this machine
and https:// start as before. A key is always sent, so there is no keyless start to compare: an empty or blank key
runs on a Mem0 connection, as the server's "when" reads it, whose base URL takes the same rule (test_connection.py).

Pure-Python, on the stand-ins test_tools imports the node under; the clear-text check is the real one, which
test_tools binds from its own file.
"""

from __future__ import annotations

import types

import pytest

from .test_tools import IInstanceMod, _make_global

#: The node's API key, which no refusal may quote
API_KEY = 'm0-secret-key-4'

#: The remote host no refusal may name
REMOTE_HOST = 'mem0.corp.example'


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


def _begin(base_url: str, api_key: str = API_KEY):
    """An IGlobal started on ``base_url`` and ``api_key``."""
    glb = _make_global()
    glb.config = types.SimpleNamespace(api_key=api_key, base_url=base_url)
    glb.beginGlobal()
    return glb


# ==== (a) http:// to another machine with the key is refused ==========================


@pytest.mark.parametrize('base_url', [f'http://{REMOTE_HOST}', f'http://{REMOTE_HOST}:8888/', 'http://10.0.0.5:8888'])
def test_the_key_on_an_http_base_url_on_another_machine_is_refused(sessions, base_url):
    with pytest.raises(ValueError) as refused:
        _begin(base_url)
    message = str(refused.value)
    assert 'clear text' in message and 'base URL' in message
    assert API_KEY not in message and REMOTE_HOST not in message and '10.0.0.5' not in message
    assert sessions == []


# ==== (b) a Mem0 server on this machine gets the key over http:// =======================


@pytest.mark.parametrize('base_url', ['http://localhost:8888', 'http://127.0.0.1:8888', 'http://[::1]:8888'])
def test_the_key_on_an_http_base_url_on_this_machine_is_sent(sessions, base_url):
    glb = _begin(base_url + '/')
    assert len(sessions) == 1 and glb.base_url == base_url
    # Every request's headers, as the instance builds them from the global
    assert IInstanceMod._headers(glb)['Authorization'] == f'Token {API_KEY}'
    glb.endGlobal()


# ==== (c) a blank key is refused for that, not for clear text ================================


def test_no_key_on_an_http_base_url_on_another_machine_is_refused_for_the_base_url_beside_a_connection(sessions):
    # A blank key is the connection mode, as the server's "when" reads it: the node's own base URL beside it is
    # refused before any connection is asked for, never for clear text
    with pytest.raises(ValueError, match="its base URL is the connection's") as refused:
        _begin(f'http://{REMOTE_HOST}', api_key='  ')
    assert 'clear text' not in str(refused.value) and REMOTE_HOST not in str(refused.value)
    assert sessions == []


# ==== (d) https:// to another machine gets the key ====================================


def test_the_key_on_an_https_base_url_on_another_machine_is_sent(sessions):
    glb = _begin(f'https://{REMOTE_HOST}/')
    assert len(sessions) == 1 and glb.base_url == f'https://{REMOTE_HOST}'
    assert IInstanceMod._headers(glb)['Authorization'] == f'Token {API_KEY}'
    glb.endGlobal()
