# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Aparavi AQL on its Aparavi connection: the server URL and the login are the connection's, never the node's.

The node asks the server for its ``aparavi`` connection when the control starts and builds its client, held on the
IGlobal instance, on the connection's server and login: the login goes only to that server. The node has no code
path for a URL, username or password of its own. Nothing reaches a network: the session's ``post`` is recorded.
"""

from __future__ import annotations

import json
import types
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from .test_aparavi_aql_client import CONNECTION, _iglobal_module, _ok_response, _serve

SERVICES = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'aparavi_aql' / 'services.json'
IGlobal = _iglobal_module.IGlobal


def _services() -> dict:
    """The node's services.json: JSON with ``//`` comment lines."""
    lines = [line for line in SERVICES.read_text(encoding='utf-8').splitlines() if not line.strip().startswith('//')]
    return json.loads('\n'.join(lines))


def _started(**config) -> IGlobal:
    """A control started on a resolved config holding ``config`` (the description at least)."""
    glb = IGlobal()
    glb.config = types.SimpleNamespace(db_description='', **config)
    glb.beginGlobal()
    return glb


# ==== The service file ================================================================


def test_the_node_always_takes_its_aparavi_connection_and_holds_no_login_of_its_own():
    services = _services()
    block = services['credentials']
    assert block['type'] == 'aparavi' and block['label'] == 'Aparavi' and block['description']
    assert 'when' not in block
    assert block['properties'] == ['aparavi_connection.url', 'aparavi_connection.user', 'aparavi_connection.password']
    definitions = services['propertyDefinitions']
    # The Aparavi REST API has no anonymous mode: a connection holds its server and its whole login
    for name in ('url', 'user', 'password'):
        assert definitions[f'aparavi_connection.{name}'].get('required') is True, name
    assert definitions['aparavi_connection.password']['secret'] is True
    # Saved exactly as typed: a password's spaces are its own
    assert definitions['aparavi_connection.password']['trim'] is False
    assert not {'aparavi.url', 'aparavi.user', 'aparavi.password'} & set(definitions)
    assert services['properties'] == ['aparavi.db_description']


# ==== The connection ===================================================================


def test_the_node_asks_once_and_holds_the_connection_on_the_instance(monkeypatch):
    asked = _serve(monkeypatch)
    glb = _started()
    assert asked == ['aparavi']
    client = glb.__dict__['client']
    assert client._base == 'https://aql.connection.example'
    # The connection's password as it holds it: not trimmed
    assert client._session.auth == ('conn-user', ' conn pass ')
    # The class holds nothing of it, and the control's end lets it go
    assert IGlobal.client is None
    glb.endGlobal()
    assert glb.client is None


@pytest.mark.parametrize(
    'stored',
    [
        {'url': 'https://own.example', 'user': 'own-user', 'password': 'own-password'},
        {'url': 'https://own.example', 'user': '', 'password': None},
        {'url': '', 'user': 'own-user', 'password': 'own-password'},
    ],
    ids=['url-and-login', 'url-only', 'login-only'],
)
def test_the_node_has_no_code_path_for_a_url_or_login_of_its_own(monkeypatch, stored):
    asked = _serve(monkeypatch)
    glb = _started(**stored)
    assert asked == ['aparavi']
    assert glb.client._base == 'https://aql.connection.example'
    assert glb.client._session.auth == ('conn-user', ' conn pass ')
    glb.endGlobal()


def test_a_query_reaches_the_connections_server_carrying_its_login(monkeypatch):
    _serve(monkeypatch)
    glb = _started()
    session = glb.client._session
    with patch.object(session, 'post', return_value=_ok_response()) as post:
        assert glb.client.execute('SELECT name')['count'] == 1
    assert post.call_args.args[0].startswith('https://aql.connection.example/')
    assert session.auth == ('conn-user', ' conn pass ')
    glb.endGlobal()


def test_no_connection_is_refused_naming_the_remedy(monkeypatch):
    _serve(monkeypatch, refusal=RuntimeError('this node has no connection yet: pick one in its settings, or add one'))
    with pytest.raises(Exception) as refused:
        _started()
    message = str(refused.value)
    assert 'has no connection yet' in message and 'Settings > Agent Connections' in message


def test_a_connection_with_no_url_is_refused_without_quoting_its_password(monkeypatch):
    _serve(monkeypatch, {'url': ' ', 'user': 'conn-user', 'password': 'conn-secret'})
    with pytest.raises(Exception, match="connection's server URL is empty") as refused:
        _started()
    assert 'conn-secret' not in str(refused.value)


@pytest.fixture
def clients(monkeypatch) -> list:
    """Every client the node builds, as the keyword arguments it was built with: none sends anything."""
    built: list = []
    monkeypatch.setattr(_iglobal_module, 'AqlClient', lambda **kwargs: built.append(kwargs) or MagicMock())
    return built


@pytest.mark.parametrize(
    'fields, said',
    [
        (
            {'url': 'https://aql.connection.example', 'password': 'conn-secret'},
            "Aparavi connection's username is empty",
        ),
        (
            {'url': 'https://aql.connection.example', 'user': ' ', 'password': 'conn-secret'},
            "Aparavi connection's username is empty",
        ),
        ({'url': 'https://aql.connection.example', 'user': 'conn-user'}, "Aparavi connection's password is empty"),
        (
            {'url': 'https://aql.connection.example', 'user': 'conn-user', 'password': ''},
            "Aparavi connection's password is empty",
        ),
    ],
    ids=['no-user', 'blank-user', 'no-password', 'empty-password'],
)
def test_a_connection_missing_its_login_is_refused_at_start_and_nothing_is_sent(monkeypatch, clients, fields, said):
    """Red on the code that started with an empty Basic login, refused by the server on the first question."""
    asked = _serve(monkeypatch, fields)
    with pytest.raises(Exception, match=said) as refused:
        _started()
    assert 'conn-secret' not in str(refused.value)
    assert asked == ['aparavi'] and clients == []


def test_a_login_in_the_connections_url_is_refused_at_start(monkeypatch, clients):
    """The URL is a plain field: a password written into it is shown and quoted wherever the URL is."""
    _serve(monkeypatch, {'url': 'https://admin:url-secret@aql.connection.example', 'user': 'u', 'password': 'p'})
    with pytest.raises(Exception, match="Aparavi connection's server URL holds a login") as refused:
        _started()
    assert 'url-secret' not in str(refused.value) and 'aql.connection.example' not in str(refused.value)
    assert clients == []


def test_the_client_is_closed_at_the_end(monkeypatch):
    _serve(monkeypatch)
    glb = _started()
    with patch.object(glb.client._session, 'close', MagicMock()) as close:
        glb.endGlobal()
    close.assert_called_once_with()


def test_two_controls_on_two_connections_hold_two_clients(monkeypatch):
    """A started control's client is its own instance's, on its own connection."""
    _serve(monkeypatch, dict(CONNECTION, url='https://one.example'))
    first = _started()
    _serve(monkeypatch, dict(CONNECTION, url='https://two.example'))
    second = _started()
    assert (first.client._base, second.client._base) == ('https://one.example', 'https://two.example')
    first.endGlobal()
    second.endGlobal()
