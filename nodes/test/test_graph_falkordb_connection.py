# =============================================================================
# RocketRide Engine
# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
# =============================================================================

"""
FalkorDB on a FalkorDB connection: a node on the "connection" profile runs on the address and login the server holds.

Such a node asks the server for its ``falkordb`` connection when the control starts, holds it on the IGlobal
instance, and opens its client with the connection's values only: its host and port (with username, password and
TLS), or its URL. The host and port profile (an empty password included: a server with no auth) and the URL profile
ask for no connection and run exactly as before. The node is loaded as test_graph_falkordb loads it; its client is a
recording stand-in, so nothing reaches a network.
"""

from __future__ import annotations

import json
import types
from pathlib import Path

import pytest
from rocketlib.testing.credentials import CredentialRefused, StandInServer

from .test_graph_falkordb import _FakeGraph, _glb_mod

SERVICES = Path(__file__).resolve().parents[1] / 'src' / 'nodes' / 'graph_falkordb' / 'services.json'

#: The password every connection in these tests holds: no error may name it
SECRET = 'conn-secret-placeholder'

#: A connection that holds a host and port
HOST_CONNECTION = {'host': 'db.example.com', 'port': 6380, 'username': 'default', 'password': SECRET, 'tls': True}

#: A connection that holds a URL carrying its login
URL = f'falkors://default:{SECRET}@db.example.com:6380'

#: The node's resolved config on the connection profile: its branch holds no host, port, username, TLS or URL
ON_CONNECTION = {'profile': 'connection', 'mode': 'connection', 'password': ''}

#: The node's resolved config on the host and port profile with no password: a server with no auth
NO_AUTH = {'profile': 'default', 'mode': 'manual', 'host': 'localhost', 'port': 6379, 'username': '', 'password': ''}


class _Config(dict):
    """The control's resolved config as the node reads it: ``get``, and the ``node`` record the base logs with."""

    node = types.SimpleNamespace(provider='rocketride.graph_falkordb')


def _services() -> dict:
    """The node's services.json: JSON with ``//`` comment lines."""
    lines = [line for line in SERVICES.read_text(encoding='utf-8').splitlines() if not line.strip().startswith('//')]
    return json.loads('\n'.join(lines))


def _node(stored: dict, served: StandInServer):
    """The real IGlobal on ``stored`` as its resolved config, served by ``served``: not yet started."""
    node_class = type('_Node', (_glb_mod.IGlobal,), {'config': _Config({'graph': 'agent', **stored}), 'server': served})
    return node_class()


@pytest.fixture
def opened(monkeypatch):
    """Every FalkorDB client the node opens, as ``('kwargs', kwargs)`` or ``('url', url, kwargs)``."""
    record: list = []

    class _Client:
        """A FalkorDB client that records how it was opened, on a server holding the graph "agent"."""

        def __init__(self, **kwargs):
            record.append(('kwargs', kwargs))

        @classmethod
        def from_url(cls, url, **kwargs):
            record.append(('url', url, kwargs))
            return cls.__new__(cls)

        def list_graphs(self):
            return ['agent']

        def select_graph(self, name):
            return _FakeGraph()

        def close(self):
            pass

    monkeypatch.setattr(_glb_mod, 'FalkorDB', _Client)
    return record


# ==== The service file ================================================================


def test_the_service_declares_a_falkordb_connection_for_the_connection_profile_only():
    services = _services()
    block = services['credentials']
    assert block['type'] == 'falkordb' and block['label'] == 'FalkorDB' and block['description']
    assert block['when'] == {'profile': ['connection']}
    assert block['oneOf'] == [['host', 'port'], ['url']]
    assert block['properties'] == [
        'graph_falkordb_connection.host',
        'graph_falkordb_connection.port',
        'graph_falkordb_connection.username',
        'graph_falkordb_connection.password',
        'graph_falkordb_connection.tls',
        'graph_falkordb_connection.url',
    ]
    definitions = services['propertyDefinitions']
    for name in ('password', 'url'):
        assert definitions[f'graph_falkordb_connection.{name}']['secret'] is True, name
    # A field of a oneOf group is never required, and the password keeps its whitespace
    assert not any(definitions[name].get('required') for name in block['properties'])
    assert definitions['graph_falkordb_connection.password']['trim'] is False
    # The node keeps its own settings, and no setting reads the environment
    for own in ('host', 'port', 'username', 'password', 'tls', 'url', 'graph'):
        assert f'graph_falkordb.{own}' in definitions, own
    assert [name for name, definition in definitions.items() if 'env' in definition] == []


def test_the_connection_profile_shows_no_address_of_the_nodes_own():
    profile = _services()['properties'][1]
    assert profile['name'] == 'profile' and list(profile['enum']) == ['default', 'url', 'connection']
    listed = [entry for entry in profile['enum']['connection']['properties'] if isinstance(entry, str)]
    assert 'graph_falkordb.graph' in listed
    for own in ('host', 'port', 'username', 'tls', 'url'):
        assert f'graph_falkordb.{own}' not in listed, own
    # Listed in every branch, so it keeps its stored path beside the selector; the node does not read it there
    for branch in profile['enum'].values():
        assert 'graph_falkordb.password' in branch['properties']


# ==== The connection profile ============================================================


def test_the_connection_profile_asks_once_and_connects_with_the_connections_host(opened):
    served = StandInServer({'falkordb': HOST_CONNECTION})
    node = _node(ON_CONNECTION, served)
    node.beginGlobal()
    assert served.fetches == [('falkordb', ())]
    assert opened == [
        ('kwargs', {'host': 'db.example.com', 'port': 6380, 'username': 'default', 'password': SECRET, 'ssl': True})
    ]
    assert node.graph_name == 'agent'
    # Held on the instance, never the class, and let go when the control ends
    assert node.__dict__['connection']['host'] == 'db.example.com' and _glb_mod.IGlobal.connection is None
    node.endGlobal()
    assert node.connection is None and node.client is None


@pytest.mark.parametrize('password', ['own-password', ' '])
def test_a_password_of_the_nodes_own_beside_a_connection_is_refused_before_any_fetch(opened, password):
    """Red on the code that dropped the node's own password unseen and connected with the connection's."""
    served = StandInServer({'falkordb': {**HOST_CONNECTION, 'password': ''}})
    node = _node({**ON_CONNECTION, 'password': password}, served)
    with pytest.raises(ValueError, match='its own Password must be empty') as refused:
        node.beginGlobal()
    assert 'own-password' not in str(refused.value)
    assert served.fetches == []
    assert opened == [] and node.client is None and node.connection is None


@pytest.mark.parametrize('password', ['', None])
def test_an_empty_password_of_the_nodes_own_keeps_the_connection_profile_valid(opened, password):
    served = StandInServer({'falkordb': HOST_CONNECTION})
    node = _node({**ON_CONNECTION, 'password': password}, served)
    node.beginGlobal()
    assert served.fetches == [('falkordb', ())]
    assert opened == [
        ('kwargs', {'host': 'db.example.com', 'port': 6380, 'username': 'default', 'password': SECRET, 'ssl': True})
    ]
    node.endGlobal()


def test_a_connection_with_a_url_is_opened_from_its_url(opened):
    served = StandInServer({'falkordb': {'url': f'  {URL}  '}})
    node = _node(ON_CONNECTION, served)
    node.beginGlobal()
    assert served.fetches == [('falkordb', ())]
    assert opened == [('url', URL, {})]
    node.endGlobal()


def test_a_connections_password_replaces_the_one_its_url_carries(opened):
    served = StandInServer({'falkordb': {'url': 'falkor://default:stale@db.example.com:6380', 'password': SECRET}})
    node = _node(ON_CONNECTION, served)
    node.beginGlobal()
    assert opened == [('url', 'falkor://default@db.example.com:6380', {'password': SECRET})]
    node.endGlobal()


# ==== The host and port and the URL profiles run as before =================================


@pytest.mark.parametrize(
    'stored',
    [NO_AUTH, {'host': 'localhost', 'port': 6379}],
    ids=['empty-password', 'saved-before-profiles'],
)
def test_a_server_with_no_auth_asks_for_no_connection_and_connects_to_the_own_host(opened, stored):
    served = StandInServer({'falkordb': HOST_CONNECTION})
    node = _node(stored, served)
    node.beginGlobal()
    assert served.fetches == []
    assert opened == [('kwargs', {'host': 'localhost', 'port': 6379})]
    assert node.connection is None
    node.endGlobal()


def test_a_node_with_its_own_password_asks_for_no_connection_and_connects_as_before(opened):
    served = StandInServer({'falkordb': HOST_CONNECTION})
    node = _node({**NO_AUTH, 'host': 'own.example.com', 'username': 'me', 'password': 'own-password'}, served)
    node.beginGlobal()
    assert served.fetches == []
    assert opened == [
        ('kwargs', {'host': 'own.example.com', 'port': 6379, 'username': 'me', 'password': 'own-password'})
    ]
    assert node.connection is None
    node.endGlobal()


@pytest.mark.parametrize('password', ['', 'own-password'])
def test_a_node_on_the_url_profile_asks_for_no_connection(opened, password):
    served = StandInServer({'falkordb': HOST_CONNECTION})
    stored = {'profile': 'url', 'mode': 'url', 'url': 'falkor://default@own.example.com:6379', 'password': password}
    node = _node(stored, served)
    node.beginGlobal()
    assert served.fetches == []
    assert opened == [('url', 'falkor://default@own.example.com:6379', {'password': password} if password else {})]
    node.endGlobal()


def test_an_empty_url_on_the_url_profile_still_fails_by_name(opened):
    served = StandInServer({'falkordb': HOST_CONNECTION})
    node = _node({'profile': 'url', 'mode': 'url', 'url': '', 'password': ''}, served)
    with pytest.raises(ValueError, match='FalkorDB URL is required'):
        node.beginGlobal()
    assert served.fetches == [] and opened == []


def test_the_save_time_probe_skips_the_connection_profile(monkeypatch, opened):
    messages: list = []
    monkeypatch.setattr(_glb_mod, 'warning', messages.append)
    node = _node(ON_CONNECTION, StandInServer({'falkordb': HOST_CONNECTION}))
    node._probe_connection(_Config(ON_CONNECTION))
    assert messages == [] and opened == []


# ==== Refusals ==========================================================================


def test_a_refused_fetch_reaches_the_person_in_the_servers_words_and_no_client_is_built(opened):
    served = StandInServer({'falkordb': HOST_CONNECTION})
    served.refuse('falkordb', 'unavailable', 'no FalkorDB connection is chosen for this node')
    node = _node(ON_CONNECTION, served)
    with pytest.raises(ValueError) as refused:
        node.beginGlobal()
    message = str(refused.value)
    assert 'no FalkorDB connection is chosen for this node' in message
    assert 'Settings > Agent Connections' in message
    assert not isinstance(refused.value, CredentialRefused)
    assert opened == [] and node.client is None and node.connection is None


def test_a_start_that_fails_after_the_client_opened_closes_it_and_lets_the_login_go(opened, monkeypatch):
    """Red on the code that left the client and the connection set when the graph list failed after the connect."""
    closed: list = []

    def unreachable(client):
        raise ConnectionError('the server went away')

    monkeypatch.setattr(_glb_mod.FalkorDB, 'list_graphs', unreachable)
    monkeypatch.setattr(_glb_mod.FalkorDB, 'close', lambda client: closed.append(client))
    node = _node(ON_CONNECTION, StandInServer({'falkordb': HOST_CONNECTION}))
    with pytest.raises(ConnectionError):
        node.beginGlobal()
    assert len(opened) == 1 and len(closed) == 1
    assert node.client is None and node.connection is None


@pytest.mark.parametrize(
    ('fields', 'words'),
    [
        ({'username': 'default', 'password': SECRET}, 'neither a host nor a URL'),
        ({**HOST_CONNECTION, 'url': URL}, 'both a host and a URL'),
    ],
    ids=['neither', 'both'],
)
def test_a_connection_holding_neither_or_both_addresses_is_refused(opened, fields, words):
    served = StandInServer({'falkordb': fields})
    node = _node(ON_CONNECTION, served)
    with pytest.raises(ValueError, match=words):
        node.beginGlobal()
    assert opened == [] and node.client is None


@pytest.mark.parametrize(
    'fields',
    [
        {'username': 'default', 'password': SECRET},
        {**HOST_CONNECTION, 'url': URL},
        {'url': f'http://default:{SECRET}@db.example.com:6380'},
        {'url': f'unknown://db.example.com:6380?password={SECRET}'},
    ],
    ids=['neither', 'both', 'http-scheme', 'unknown-scheme'],
)
def test_no_error_names_a_secret_value(opened, fields):
    served = StandInServer({'falkordb': fields})
    node = _node(ON_CONNECTION, served)
    with pytest.raises(Exception) as refused:
        node.beginGlobal()
    assert SECRET not in str(refused.value)
    assert opened == []
