# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Aparavi AQL on an Aparavi connection: a node with no server URL and no password runs on the login the server holds.

Such a node asks the server for its ``aparavi`` connection when the control starts and builds its client, held on
the IGlobal instance, on the connection's server and login: the login goes only to that server. Every stored
configuration with a URL or a password of its own asks for no connection and runs exactly as before. Nothing reaches
a network: the session's ``post`` is recorded.
"""

from __future__ import annotations

import json
import types
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from .test_aparavi_aql_client import _iglobal_module, _ok_response

SERVICES = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'aparavi_aql' / 'services.json'
IGlobal = _iglobal_module.IGlobal

#: The connection the server hands the node in these tests
CONNECTION = {'url': 'https://aql.connection.example/', 'user': 'conn-user', 'password': ' conn pass '}


def _services() -> dict:
    """The node's services.json: JSON with ``//`` comment lines."""
    lines = [line for line in SERVICES.read_text(encoding='utf-8').splitlines() if not line.strip().startswith('//')]
    return json.loads('\n'.join(lines))


def _server(monkeypatch, fields=None, *, refusal=None):
    """The node's server: hands ``fields`` as its connection (or raises ``refusal``); returns the types it was asked."""
    asked: list = []

    def credentials(type, scopes=()):  # noqa: A002 - rocketlib's own name
        asked.append(type)
        if refusal is not None:
            raise refusal
        return types.SimpleNamespace(type=type, fields=dict(fields if fields is not None else CONNECTION))

    monkeypatch.setattr(IGlobal, 'server', types.SimpleNamespace(credentials=credentials), raising=False)
    return asked


def _started(url='', user='', password=None) -> IGlobal:
    """A control started on a stored config of these values (the resolver's view: user defaults to '')."""
    glb = IGlobal()
    glb.config = types.SimpleNamespace(url=url, user=user, password=password)
    glb.beginGlobal()
    return glb


# ==== The service file ================================================================


def test_the_service_declares_an_aparavi_connection_for_a_node_with_no_url_and_no_password_only():
    services = _services()
    block = services['credentials']
    assert block['type'] == 'aparavi' and block['label'] and block['description']
    assert block['when'] == {'url': [None], 'password': [None]}
    assert block['properties'] == ['aparavi_connection.url', 'aparavi_connection.user', 'aparavi_connection.password']
    definitions = services['propertyDefinitions']
    assert definitions['aparavi_connection.url']['required'] is True
    assert definitions['aparavi_connection.password']['secret'] is True
    # Saved exactly as typed, as the node's own password is: a password's spaces are its own
    assert definitions['aparavi_connection.password']['trim'] is False
    # The node keeps its own fields; its URL is optional now, so it can be left empty for the connection
    assert definitions['aparavi.url'].get('optional') is True and 'required' not in definitions['aparavi.url']
    assert definitions['aparavi.password']['secret'] is True
    # No field declares a variable: the password is written in the setting, or the connection holds it
    assert 'env' not in definitions['aparavi.password']
    assert services['properties'] == ['aparavi.db_description', 'aparavi.url', 'aparavi.user', 'aparavi.password']


# ==== Every stored configuration with a URL runs as before ================================


@pytest.mark.parametrize('password', ['p', '', None])
def test_a_node_with_its_own_url_asks_for_no_connection_and_starts_as_before(monkeypatch, password):
    asked = _server(monkeypatch, refusal=AssertionError('no connection may be asked for'))
    glb = _started(' https://aql.example/ ', 'u', password)
    assert asked == []
    assert glb.client._base == 'https://aql.example'
    assert glb.client._session.auth == ('u', password or '')
    glb.endGlobal()


def test_a_password_with_no_url_is_refused_as_before(monkeypatch):
    asked = _server(monkeypatch, refusal=AssertionError('no connection may be asked for'))
    with pytest.raises(Exception, match='Server URL is required') as refused:
        _started('', 'u', 'secret-password')
    assert asked == [] and 'secret-password' not in str(refused.value)


# ==== The connection mode ===============================================================


def test_a_whitespace_only_url_starts_as_it_did_and_asks_for_no_connection(monkeypatch):
    """It passed the schema's required URL before the connection existed and started; it still does, unchanged."""
    asked = _server(monkeypatch, refusal=AssertionError('no connection may be asked for'))
    glb = _started('   ', 'u', None)
    assert asked == []
    assert glb.client._base == '' and glb.client._session.auth == ('u', '')
    glb.endGlobal()


@pytest.mark.parametrize('url, password', [('', None), ('', ''), (None, None)])
def test_a_node_with_no_url_and_no_password_asks_once_and_holds_the_connection_on_the_instance(
    monkeypatch, url, password
):
    asked = _server(monkeypatch)
    glb = _started(url, '', password)
    assert asked == ['aparavi']
    client = glb.__dict__['client']
    assert client._base == 'https://aql.connection.example'
    # The connection's password as it holds it: not trimmed
    assert client._session.auth == ('conn-user', ' conn pass ')
    # The class holds nothing of it, and the control's end lets it go
    assert IGlobal.client is None
    glb.endGlobal()
    assert glb.client is None


def test_a_query_reaches_the_connections_server_carrying_its_login(monkeypatch):
    _server(monkeypatch)
    glb = _started()
    session = glb.client._session
    with patch.object(session, 'post', return_value=_ok_response()) as post:
        assert glb.client.execute('SELECT name')['count'] == 1
    assert post.call_args.args[0].startswith('https://aql.connection.example/')
    assert session.auth == ('conn-user', ' conn pass ')
    glb.endGlobal()


def test_the_nodes_own_username_must_be_the_connections(monkeypatch):
    _server(monkeypatch)
    glb = _started(user='conn-user')
    assert glb.client._session.auth[0] == 'conn-user'
    glb.endGlobal()
    with pytest.raises(Exception, match="login is the connection's") as refused:
        _started(user='someone-else')
    assert ' conn pass ' not in str(refused.value)


def test_no_connection_is_refused_naming_the_remedy(monkeypatch):
    _server(monkeypatch, refusal=RuntimeError('this node has no connection chosen'))
    with pytest.raises(Exception) as refused:
        _started()
    message = str(refused.value)
    assert 'no connection chosen' in message and 'Settings > Agent Connections' in message


def test_a_connection_with_no_url_is_refused(monkeypatch):
    _server(monkeypatch, {'url': ' ', 'user': 'conn-user', 'password': 'p'})
    with pytest.raises(Exception, match="connection's server URL is empty"):
        _started()


def test_the_client_is_closed_at_the_end(monkeypatch):
    _server(monkeypatch)
    glb = _started()
    with patch.object(glb.client._session, 'close', MagicMock()) as close:
        glb.endGlobal()
    close.assert_called_once_with()
