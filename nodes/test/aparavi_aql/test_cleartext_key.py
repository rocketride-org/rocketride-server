# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Aparavi AQL sends its login over plain http:// only to a server on this machine.

Every query carries the username and password as HTTP Basic auth, readable by anyone on the path when the Server URL
is http://. With a password set, the node refuses such a URL to another machine when the control starts, before the
session holding the login is built, on both paths: the node's own URL and password, and its Aparavi connection's.
The refusal names the setting and never the password or the host. A server on this machine (localhost, 127.0.0.1)
and any https:// server are reached as before, and with no password nothing is refused. Nothing reaches a network.
"""

from __future__ import annotations

import types

import pytest

from .test_connection import IGlobal, _server, _started

#: The password the node or its connection holds, which no refusal may quote.
PASSWORD = 'aql-SECRET-password'

#: A server that is not this machine, which no refusal may name.
REMOTE_HOST = 'aql.remote.example'


def _refusal(error: BaseException) -> str:
    """The refusal's sentence, checked for what it must and must not say."""
    message = str(error)
    assert 'clear text' in message and 'Aparavi Server URL' in message
    assert PASSWORD not in message and REMOTE_HOST not in message
    return message


# ==== The node's own URL and password ====================================================


def test_the_nodes_password_to_a_remote_http_server_is_refused_before_a_session_is_built(monkeypatch):
    asked = _server(monkeypatch, refusal=AssertionError('no connection may be asked for'))
    glb = IGlobal()
    glb.config = types.SimpleNamespace(url=f'http://{REMOTE_HOST}:8080/', user='u', password=PASSWORD)
    with pytest.raises(ValueError) as refused:
        glb.beginGlobal()
    assert _refusal(refused.value).startswith('The Aparavi AQL node would send its password in clear text')
    assert asked == [] and glb.__dict__.get('client') is None


@pytest.mark.parametrize('url', ['http://localhost:8080/', 'http://127.0.0.1:8080/'])
def test_the_nodes_password_to_a_server_on_this_machine_is_sent_over_http(monkeypatch, url):
    _server(monkeypatch, refusal=AssertionError('no connection may be asked for'))
    glb = _started(url, 'u', PASSWORD)
    assert glb.client._base == url.rstrip('/')
    assert glb.client._session.auth == ('u', PASSWORD)
    glb.endGlobal()


@pytest.mark.parametrize('password', ['', None])
def test_a_remote_http_server_with_no_password_is_reached_as_before(monkeypatch, password):
    _server(monkeypatch, refusal=AssertionError('no connection may be asked for'))
    glb = _started(f'http://{REMOTE_HOST}/', 'u', password)
    assert glb.client._base == f'http://{REMOTE_HOST}'
    assert glb.client._session.auth == ('u', '')
    glb.endGlobal()


def test_the_nodes_password_to_a_remote_https_server_is_sent(monkeypatch):
    _server(monkeypatch, refusal=AssertionError('no connection may be asked for'))
    glb = _started(f'https://{REMOTE_HOST}/', 'u', PASSWORD)
    assert glb.client._base == f'https://{REMOTE_HOST}'
    assert glb.client._session.auth == ('u', PASSWORD)
    glb.endGlobal()


# ==== The Aparavi connection ===============================================================


def test_the_connections_password_to_a_remote_http_server_is_refused_before_a_session_is_built(monkeypatch):
    asked = _server(monkeypatch, {'url': f'http://{REMOTE_HOST}/', 'user': 'conn-user', 'password': PASSWORD})
    glb = IGlobal()
    glb.config = types.SimpleNamespace(url='', user='', password=None)
    with pytest.raises(ValueError) as refused:
        glb.beginGlobal()
    assert _refusal(refused.value).startswith('This Aparavi connection would send its password in clear text')
    assert asked == ['aparavi'] and glb.__dict__.get('client') is None


def test_the_connections_password_to_a_server_on_this_machine_is_sent_over_http(monkeypatch):
    _server(monkeypatch, {'url': 'http://127.0.0.1:8080/', 'user': 'conn-user', 'password': PASSWORD})
    glb = _started()
    assert glb.client._base == 'http://127.0.0.1:8080'
    assert glb.client._session.auth == ('conn-user', PASSWORD)
    glb.endGlobal()


def test_a_connection_with_no_password_reaches_a_remote_http_server_as_before(monkeypatch):
    _server(monkeypatch, {'url': f'http://{REMOTE_HOST}/', 'user': 'conn-user', 'password': ''})
    glb = _started()
    assert glb.client._base == f'http://{REMOTE_HOST}'
    assert glb.client._session.auth == ('conn-user', '')
    glb.endGlobal()


def test_the_connections_password_to_a_remote_https_server_is_sent(monkeypatch):
    _server(monkeypatch, {'url': f'https://{REMOTE_HOST}/', 'user': 'conn-user', 'password': PASSWORD})
    glb = _started()
    assert glb.client._base == f'https://{REMOTE_HOST}'
    assert glb.client._session.auth == ('conn-user', PASSWORD)
    glb.endGlobal()
