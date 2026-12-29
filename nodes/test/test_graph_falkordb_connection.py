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
FalkorDB on its FalkorDB connection: the node always runs on the address and login the server holds.

The node asks the server for its ``falkordb`` connection when the control starts, holds it on the IGlobal instance,
and opens its client with the connection's values only: its host and port (with username, password and TLS), or its
URL, as the connection's credential mode (``server`` or ``url``) says. The node has no code path for a host, port, username, password, TLS switch or URL of its own. The node is loaded
as test_graph_falkordb loads it; its client is a recording stand-in, so nothing reaches a network.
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

#: A connection in the host-and-port mode, as the node is handed it: its mode, that mode's fields and the password
HOST_CONNECTION = {
    'credentialMode': 'server',
    'host': 'db.example.com',
    'port': 6380,
    'username': 'default',
    'password': SECRET,
    'tls': True,
}

#: A URL carrying its login, for a connection in the URL mode
URL = f'falkors://default:{SECRET}@db.example.com:6380'

#: The node's resolved config: its own settings hold no address and no login
ON_CONNECTION: dict = {}

#: An address and login of the node's own, written by hand: the node declares none, and the server refuses a
#: stored pipeline holding one
REMOVED_HOST = {
    'profile': 'default',
    'mode': 'manual',
    'host': 'own.example.com',
    'port': 6390,
    'username': 'me',
    'password': 'own-password',
    'tls': False,
}

#: A URL and password of the node's own, written by hand as above
REMOVED_URL = {'profile': 'url', 'mode': 'url', 'url': 'falkor://me:own-password@own.example.com:6390', 'password': ''}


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


def test_the_service_always_takes_a_falkordb_connection():
    services = _services()
    block = services['credentials']
    assert block['type'] == 'falkordb' and block['label'] == 'FalkorDB' and block['description']
    assert 'when' not in block and 'oneOf' not in block and 'credentialModes' not in block
    # The connection states its mode in its one selector; the password goes with either mode
    assert block['properties'] == ['graph_falkordb_connection.credentialMode', 'graph_falkordb_connection.password']
    definitions = services['propertyDefinitions']
    selector = definitions['graph_falkordb_connection.credentialMode']
    assert selector['name'] == 'credentialMode' and selector['default'] == 'server'
    assert {mode: branch['properties'] for mode, branch in selector['enum'].items()} == {
        'server': [
            'graph_falkordb_connection.host',
            'graph_falkordb_connection.port',
            'graph_falkordb_connection.username',
            'graph_falkordb_connection.tls',
        ],
        'url': ['graph_falkordb_connection.url'],
    }
    fields = [
        'graph_falkordb_connection.password',
        *(name for b in selector['enum'].values() for name in b['properties']),
    ]
    for name in ('password', 'url'):
        assert definitions[f'graph_falkordb_connection.{name}']['secret'] is True, name
    # What a oneOf group asked for is required in its mode; the password, username and TLS never are
    assert sorted(name for name in fields if definitions[name].get('required')) == [
        'graph_falkordb_connection.host',
        'graph_falkordb_connection.port',
        'graph_falkordb_connection.url',
    ]
    # The password keeps its whitespace
    assert definitions['graph_falkordb_connection.password']['trim'] is False
    # The address and the login are the connection's only: the node declares none of its own, and no secret
    for own in ('host', 'port', 'username', 'password', 'tls', 'url'):
        assert f'graph_falkordb.{own}' not in definitions, own
    own_secrets = [name for name, field in definitions.items() if field.get('secret') and name not in fields]
    assert own_secrets == []
    # No setting reads the environment
    assert [name for name, definition in definitions.items() if 'env' in definition] == []


def test_the_settings_are_the_graph_and_the_query_settings_at_the_root():
    """No connection-method selector is left: the graph and the query settings sit at the root, as they were stored."""
    assert _services()['properties'] == [
        'type',
        'graph_falkordb.graph',
        'graph_falkordb.db_description',
        'graph_falkordb.allow_writes',
        'graph_falkordb.allow_execute',
        'graph_falkordb.max_attempts',
        'graph_falkordb.max_rows',
        'graph_falkordb.max_execute_rows',
        'graph_falkordb.query_timeout_ms',
        'graph_falkordb.extra_read_procedures',
    ]


# ==== The connection ======================================================================


def test_the_node_asks_once_and_connects_with_the_connections_host(opened):
    """Red on the code that read the login from the node's own settings unless its profile named the connection."""
    served = StandInServer({'falkordb': HOST_CONNECTION})
    node = _node(ON_CONNECTION, served)
    node.beginGlobal()
    assert served.fetches == ['falkordb']
    assert opened == [
        ('kwargs', {'host': 'db.example.com', 'port': 6380, 'username': 'default', 'password': SECRET, 'ssl': True})
    ]
    assert node.graph_name == 'agent'
    # Held on the instance, never the class, and let go when the control ends
    assert node.__dict__['connection']['host'] == 'db.example.com' and _glb_mod.IGlobal.connection is None
    node.endGlobal()
    assert node.connection is None and node.client is None


@pytest.mark.parametrize('stored', [REMOVED_HOST, REMOVED_URL], ids=['host-and-port', 'url'])
def test_the_node_has_no_code_path_for_an_address_or_login_of_its_own(opened, stored):
    """Red on the code that connected with the node's own host, URL and password and asked for no connection."""
    served = StandInServer({'falkordb': HOST_CONNECTION})
    node = _node(stored, served)
    node.beginGlobal()
    assert served.fetches == ['falkordb']
    assert opened == [
        ('kwargs', {'host': 'db.example.com', 'port': 6380, 'username': 'default', 'password': SECRET, 'ssl': True})
    ]
    assert 'own-password' not in repr(opened) and 'own.example.com' not in repr(opened)
    node.endGlobal()


def test_a_connection_with_a_url_is_opened_from_its_url(opened):
    served = StandInServer({'falkordb': {'credentialMode': 'url', 'url': f'  {URL}  '}})
    node = _node(ON_CONNECTION, served)
    node.beginGlobal()
    assert served.fetches == ['falkordb']
    assert opened == [('url', URL, {})]
    node.endGlobal()


def test_a_connections_password_replaces_the_one_its_url_carries(opened):
    served = StandInServer(
        {'falkordb': {'credentialMode': 'url', 'url': 'falkor://default:stale@db.example.com:6380', 'password': SECRET}}
    )
    node = _node(ON_CONNECTION, served)
    node.beginGlobal()
    assert opened == [('url', 'falkor://default@db.example.com:6380', {'password': SECRET})]
    node.endGlobal()


@pytest.mark.parametrize('stored', [ON_CONNECTION, REMOVED_HOST, REMOVED_URL], ids=['own', 'host-and-port', 'url'])
def test_the_save_time_probe_opens_no_client(monkeypatch, opened, stored):
    """Red on the code that probed the node's own host or URL: the address is the connection's, which a start fetches."""
    messages: list = []
    monkeypatch.setattr(_glb_mod, 'warning', messages.append)
    served = StandInServer({'falkordb': HOST_CONNECTION})
    node = _node(stored, served)
    node._probe_connection(_Config({'graph': 'agent', **stored}))
    assert messages == [] and opened == [] and served.fetches == []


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
        ({'host': 'db.example.com', 'port': 6380, 'password': SECRET}, 'states no connection mode the node knows'),
        ({'credentialMode': 'cluster', 'url': URL}, 'states no connection mode the node knows'),
        ({'credentialMode': 'server', 'username': 'default'}, 'connects with a host and port but holds no host'),
        ({'credentialMode': 'url', 'password': SECRET}, 'connects with a URL but holds none'),
    ],
    ids=['no-mode', 'unknown-mode', 'server-without-host', 'url-without-url'],
)
def test_a_connection_without_a_known_mode_or_its_modes_address_is_refused(opened, fields, words):
    """Red on the code that took a host or a URL by which field held a value, with no mode read."""
    served = StandInServer({'falkordb': fields})
    node = _node(ON_CONNECTION, served)
    with pytest.raises(ValueError, match=words):
        node.beginGlobal()
    assert opened == [] and node.client is None


@pytest.mark.parametrize(
    ('fields', 'expected'),
    [
        (
            {**HOST_CONNECTION, 'url': 'falkor://other.example.com:6390'},
            (
                'kwargs',
                {'host': 'db.example.com', 'port': 6380, 'username': 'default', 'password': SECRET, 'ssl': True},
            ),
        ),
        ({'credentialMode': 'url', 'url': URL, 'host': 'other.example.com', 'port': 6390}, ('url', URL, {})),
    ],
    ids=['server', 'url'],
)
def test_the_mode_decides_how_the_node_connects(opened, fields, expected):
    """Red on the code that refused a connection holding both a host and a URL: the mode says which is read.

    The server hands the node its connection's mode's fields only; a stand-in that hands it another
    mode's field as well shows the node reads the mode, never which fields hold a value.
    """
    node = _node(ON_CONNECTION, StandInServer({'falkordb': fields}))
    node.beginGlobal()
    assert opened == [expected]
    assert 'other.example.com' not in repr(opened)
    node.endGlobal()


@pytest.mark.parametrize(
    'host', [f'default:{SECRET}@db.example.com', 'default@db.example.com'], ids=['user-and-password', 'user-only']
)
def test_a_login_in_the_connections_host_is_refused_at_start(opened, host):
    """Red on the code that took the host as it was: the client quotes it, login and all, when it cannot connect.

    The URL field is secret, and may carry a login; the host field is plain.
    """
    served = StandInServer({'falkordb': {**HOST_CONNECTION, 'host': host, 'password': 'another'}})
    node = _node(ON_CONNECTION, served)
    with pytest.raises(ValueError, match="graph_falkordb: the FalkorDB connection's host holds a login") as refused:
        node.beginGlobal()
    assert SECRET not in str(refused.value) and 'db.example.com' not in str(refused.value)
    assert opened == [] and node.client is None


@pytest.mark.parametrize(
    'fields',
    [
        {'credentialMode': 'server', 'username': 'default', 'password': SECRET},
        {'credentialMode': 'cluster', 'url': URL, 'password': SECRET},
        {'credentialMode': 'url', 'url': f'http://default:{SECRET}@db.example.com:6380'},
        {'credentialMode': 'url', 'url': f'unknown://db.example.com:6380?password={SECRET}'},
    ],
    ids=['no-host', 'unknown-mode', 'http-scheme', 'unknown-scheme'],
)
def test_no_error_names_a_secret_value(opened, fields):
    served = StandInServer({'falkordb': fields})
    node = _node(ON_CONNECTION, served)
    with pytest.raises(Exception) as refused:
        node.beginGlobal()
    assert SECRET not in str(refused.value)
    assert opened == []
