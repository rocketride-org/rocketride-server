# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
MongoDB Atlas on a MongoDB Atlas connection: a node with no connection string of its own signs in with the server's.

A node whose connection string is absent, or empty once resolved, asks the server for its ``atlas`` connection when
the control starts and builds its one MongoClient, held on the IGlobal instance until ``endGlobal``, on the
connection's string. The connection's string takes the sign-in checks the node's own takes
(``IValidator.auth_refusal``) and the plain-text rule in its MongoDB form: a ``mongodb://`` string that leaves TLS off
is refused unless it names this machine. Every stored configuration with a string of its own asks for no connection
and runs exactly as before. The server is rocketlib's stand-in and the driver's MongoClient a mock: nothing reaches a
network.
"""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from rocketlib.testing.credentials import StandInServer

import nodes.store_atlas.IValidator as atlas_validator
from nodes.store_atlas.IGlobal import IGlobal

from .test_engine_identity import REFUSED, _assert_names_nothing_of

SERVICES = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'store_atlas' / 'services.json'

USER = 'conn-user'
PASSWORD = 'conn-PASSWORD-secret'
CLUSTER = 'connection0.xyz98.mongodb.net'

#: The string the server's connection holds in these tests: another cluster's than the node's own (OWN)
CONNECTION_STRING = f'mongodb+srv://{USER}:{PASSWORD}@{CLUSTER}/?retryWrites=true'

#: A string of the node's own, as a stored pipeline holds one
OWN = 'mongodb+srv://own-user:own-pw-secret@own0.abc12.mongodb.net/?retryWrites=true'

#: What no message may carry: the sign-in and the cluster of either string
HIDDEN = (USER, PASSWORD, CLUSTER, 'own-user', 'own-pw-secret', 'own0.abc12', 'db.example.com')


def _services() -> dict:
    """The node's services.json: JSON with ``//`` comment lines."""
    lines = [line for line in SERVICES.read_text(encoding='utf-8').splitlines() if not line.strip().startswith('//')]
    return json.loads('\n'.join(lines))


def _served(monkeypatch, fields=None) -> StandInServer:
    """The node's server, serving ``fields`` (the connection's string when None) as its ``atlas`` connection."""
    served = StandInServer({'atlas': {'host': CONNECTION_STRING} if fields is None else fields})
    # server is a read-only property on the base: replaced on the class, which monkeypatch restores
    monkeypatch.setattr(IGlobal, 'server', served)
    return served


def _start(monkeypatch, stored):
    """
    An IGlobal over the stored config ``stored``, with the driver's MongoClient stood in.

    Returns:
        ``(glb, MongoClient)``: the IGlobal, not yet started, and the stand-in client class.
    """
    mongo_client = MagicMock(name='MongoClient')
    driver = types.ModuleType('nodes.store_atlas.atlas')
    driver.MongoClient = mongo_client
    monkeypatch.setitem(sys.modules, 'nodes.store_atlas.atlas', driver)
    glb = IGlobal.__new__(IGlobal)
    glb.glb = SimpleNamespace(logicalType='mongodb+srv', connConfig=dict(stored))
    glb.IEndpoint = SimpleNamespace(endpoint=SimpleNamespace(bag={}))
    return glb, mongo_client


def _refused(monkeypatch, stored) -> tuple:
    """Start a node expected to be refused; returns ``(message, MongoClient, glb)`` after checking no client exists."""
    glb, mongo_client = _start(monkeypatch, stored)
    with pytest.raises(ValueError) as refused:
        glb.beginGlobal()
    mongo_client.assert_not_called()
    assert glb.client is None
    message = str(refused.value)
    for word in HIDDEN:
        assert word not in message, word
    return message, mongo_client, glb


# ==== The service file ================================================================


def test_the_service_declares_an_atlas_connection_for_a_node_with_no_connection_string_only():
    services = _services()
    block = services['credentials']
    assert block['type'] == 'atlas' and block['label'] == 'MongoDB Atlas' and block['description']
    # The string is a root setting (stored flat) and was always required, so no stored pipeline ran without one
    assert block['when'] == {'host': [None]}
    assert block['properties'] == ['atlas_connection.host']
    definitions = services['propertyDefinitions']
    field = definitions['atlas_connection.host']
    assert field['secret'] is True and field['required'] is True and field['format'] == 'url'
    # The node keeps its own string, secret, at the root; optional now, so it can be left empty
    own = definitions['atlas.host']
    assert own['secret'] is True and own.get('optional') is True and 'required' not in own
    assert services['properties'][0] == 'atlas.host'
    # The database, collection and tool name stay the node's: the connection holds the string alone
    assert not [
        name for name in definitions if name.startswith('atlas_connection.') and name != 'atlas_connection.host'
    ]


# ==== Every stored configuration with a string runs as before =============================


def test_a_node_with_its_own_string_asks_for_no_connection_and_builds_its_client_from_it(monkeypatch):
    served = _served(monkeypatch)
    glb, mongo_client = _start(monkeypatch, {'host': f' {OWN} '})
    glb.beginGlobal()
    assert served.fetches == []
    mongo_client.assert_called_once_with(OWN)
    glb.endGlobal()


def test_a_mongodb_string_of_the_nodes_own_runs_as_it_always_did(monkeypatch):
    # The plain-text rule is the connection's: a stored string of the node's own is not judged by it
    served = _served(monkeypatch)
    own = 'mongodb://u:p@cluster/'
    glb, mongo_client = _start(monkeypatch, {'host': own})
    glb.beginGlobal()
    assert served.fetches == []
    mongo_client.assert_called_once_with(own)


# ==== The connection mode ===============================================================


@pytest.mark.parametrize('stored', [{}, {'host': ''}, {'host': '   '}], ids=['absent', 'empty', 'whitespace'])
def test_a_node_with_no_string_asks_once_and_its_client_gets_the_connections_string(monkeypatch, stored):
    # On the code before the connection existed the string was required: no connection was asked for, and the
    # start failed on the missing setting
    served = _served(monkeypatch)
    glb, mongo_client = _start(monkeypatch, stored)
    glb.beginGlobal()
    assert served.fetches == [('atlas', ())]
    mongo_client.assert_called_once_with(CONNECTION_STRING)
    assert glb.__dict__['client'] is mongo_client.return_value
    # Every store opens on that one client, and no second fetch is made
    store_module = sys.modules['nodes.store_atlas.atlas']
    store_module.Store = MagicMock(name='Store')
    glb.store_for({'database': 'db', 'collection': 'one', 'score': 0.5})
    assert store_module.Store.call_args.args[3] is mongo_client.return_value
    assert served.fetches == [('atlas', ())]


def test_the_client_is_held_on_the_instance_and_closed_at_the_end(monkeypatch):
    _served(monkeypatch)
    glb, mongo_client = _start(monkeypatch, {})
    glb.beginGlobal()
    # The class holds nothing of it, and the control's end closes it and lets it go
    assert IGlobal.client is None
    glb.endGlobal()
    mongo_client.return_value.close.assert_called_once_with()
    assert glb.client is None


def test_a_refused_fetch_reaches_the_person_in_the_servers_words_and_no_client_is_built(monkeypatch):
    served = _served(monkeypatch)
    served.refuse('atlas', 'unavailable', 'this node has no connection chosen')
    message, _client, _glb = _refused(monkeypatch, {})
    assert 'this node has no connection chosen' in message and 'Settings > Agent Connections' in message
    assert served.fetches == [('atlas', ())]


def test_a_server_with_no_connection_for_the_node_is_refused_in_its_own_words(monkeypatch):
    served = StandInServer({})
    monkeypatch.setattr(IGlobal, 'server', served)
    message, _client, _glb = _refused(monkeypatch, {})
    assert 'the node has no connection of this type in this run' in message
    assert served.fetches == [('atlas', ())]


@pytest.mark.parametrize('fields', [{'host': '  '}, {'host': None}, {'url': CONNECTION_STRING}])
def test_a_connection_with_no_string_is_refused_before_a_client_exists(monkeypatch, fields):
    _served(monkeypatch, fields)
    message, _client, _glb = _refused(monkeypatch, {})
    assert "the MongoDB Atlas connection's connection string is empty" in message


# ==== The connection's string takes the node's own checks =================================


@pytest.mark.parametrize('uri, words', REFUSED)
def test_a_connections_string_that_signs_in_as_the_engine_is_refused_at_the_start(monkeypatch, uri, words):
    _served(monkeypatch, {'host': uri})
    message, _client, _glb = _refused(monkeypatch, {})
    assert message.startswith('MongoDB Atlas: ' + words)
    # The person is told the string is the connection's, and where to change it
    assert "The string is the MongoDB Atlas connection's" in message and 'Settings > Agent Connections' in message
    _assert_names_nothing_of(message, uri)


# ==== The plain-text rule on the connection's string =====================================


@pytest.mark.parametrize(
    'uri',
    [
        pytest.param('mongodb://conn-user:conn-PASSWORD-secret@db.example.com:27017/', id='remote'),
        pytest.param('mongodb://conn-user:conn-PASSWORD-secret@db.example.com/?tls=false', id='tls-false'),
        pytest.param('mongodb://conn-user:conn-PASSWORD-secret@db.example.com/?retryWrites=true', id='no-tls-option'),
        pytest.param('mongodb://conn-user:conn-PASSWORD-secret@localhost:27017,db.example.com:27017/', id='one-remote'),
        pytest.param('MONGODB://conn-user:conn-PASSWORD-secret@db.example.com/', id='scheme-upper-case'),
        # An empty value is no value to pymongo: it turns no TLS on
        pytest.param(
            'mongodb://conn-user:conn-PASSWORD-secret@db.example.com/?tlsCertificateKeyFilePassword=',
            id='empty-tls-option',
        ),
    ],
)
def test_a_connections_string_without_tls_to_another_machine_is_refused_in_words(monkeypatch, uri):
    _served(monkeypatch, {'host': uri})
    message, _client, _glb = _refused(monkeypatch, {})
    assert message.startswith('MongoDB Atlas: ')
    if 'tls=false' in uri:
        # tls=false is refused for every string, by the sign-in checks that run first (IValidator.TLS_OFF_REFUSED)
        assert "the connection string's tls option is false" in message and 'unencrypted' in message
    else:
        assert 'TLS off' in message and 'unencrypted' in message
    assert uri not in message


@pytest.mark.parametrize(
    'uri',
    [
        pytest.param(CONNECTION_STRING, id='srv'),
        pytest.param('mongodb://conn-user:conn-PASSWORD-secret@db.example.com:27017/?tls=true', id='tls-true'),
        pytest.param('mongodb://conn-user:conn-PASSWORD-secret@db.example.com/?ssl=true', id='ssl-true'),
        pytest.param('mongodb://conn-user:conn-PASSWORD-secret@localhost:27017/', id='localhost'),
        pytest.param('mongodb://conn-user:conn-PASSWORD-secret@127.0.0.1:27017,localhost/', id='loopback-hosts'),
        pytest.param('mongodb://conn-user:conn-PASSWORD-secret@[::1]:27017/', id='ipv6-loopback'),
        pytest.param('mongodb://conn-user:conn-PASSWORD-secret@%2Ftmp%2Fmongodb-27017.sock/', id='unix-socket'),
    ],
)
def test_a_connections_string_with_tls_or_to_this_machine_builds_the_client(monkeypatch, uri):
    served = _served(monkeypatch, {'host': uri})
    glb, mongo_client = _start(monkeypatch, {})
    glb.beginGlobal()
    assert served.fetches == [('atlas', ())]
    mongo_client.assert_called_once_with(uri)


def _refusal_of(glb) -> str | None:
    """Build the node's client as its start does; return the refusal's words, or None when the client was built."""
    try:
        glb.client = glb._build_client(None)
    except ValueError as refused:
        return str(refused)
    return None


@pytest.mark.parametrize(
    'option',
    ['tlsAllowInvalidCertificates', 'tlsAllowInvalidHostnames', 'tlsInsecure', 'tlsDisableOCSPEndpointCheck'],
)
def test_a_remote_mongodb_string_whose_tls_option_is_false_has_tls_on_and_builds_the_client(monkeypatch, option):
    """Red on the code that read only tls and ssl: pymongo turns TLS on for each of these options set to false."""
    uri = f'mongodb://conn-user:conn-PASSWORD-secret@db.example.com:27017/?{option}=false'
    _served(monkeypatch, {'host': uri})
    glb, mongo_client = _start(monkeypatch, {})

    assert _refusal_of(glb) is None
    mongo_client.assert_called_once_with(uri)


def test_a_remote_mongodb_string_with_the_nodes_ca_certificate_has_tls_on_and_builds_the_client(monkeypatch):
    """Red on the code that refused before reading the CA setting, which pymongo takes as tlsCAFile (TLS on)."""
    from .._operator_ca import private_ca

    uri = 'mongodb://conn-user:conn-PASSWORD-secret@db.example.com:27017/'
    served = _served(monkeypatch, {'host': uri})
    glb, mongo_client = _start(monkeypatch, {})
    # The resolved config as the node reads it, as test_client_lifecycle sets it: no string of its own, a CA
    glb._config_restricted = {'host': '', 'caCertificate': private_ca('MongoDB Atlas connection test CA')}
    try:
        assert _refusal_of(glb) is None
        assert served.fetches == [('atlas', ())]
        assert mongo_client.call_args.args == (uri,)
        assert mongo_client.call_args.kwargs['tlsCAFile']
    finally:
        glb._remove_ca_file()


# ==== The save ==========================================================================


def test_the_save_of_a_node_with_no_string_names_no_problem_with_it(monkeypatch):
    # The string is the connection's, which only a start fetches and checks; the node's names are still checked
    warnings = []
    monkeypatch.setattr(atlas_validator, 'warning', warnings.append)
    validator = atlas_validator.IValidator()
    validator.glb = SimpleNamespace(logicalType='mongodb+srv', connConfig={}, id='atlas_1', name='atlas_1')
    validator.validateConfig()
    assert warnings == []

    validator = atlas_validator.IValidator()
    validator.glb = SimpleNamespace(
        logicalType='mongodb+srv', connConfig={'database': 'bad/name'}, id='atlas_1', name='atlas_1'
    )
    validator.validateConfig()
    assert len(warnings) == 1 and warnings[0].startswith('Database name contains invalid characters')


# ==== A string pymongo cannot read ===================================================================


@pytest.mark.parametrize('on_connection', [True, False], ids=['connection', 'own-string'])
def test_a_string_pymongo_cannot_parse_is_refused_in_fixed_words_never_its_own(monkeypatch, on_connection):
    """A password holding an unescaped / ends the host inside it: pymongo's words quote that part of the password.

    The server masks whole values only, so a fragment would reach the caller; the node says, in fixed words, that the
    string could not be read and what to check.
    """
    fragment = 'conn-pw-start'
    uri = f'mongodb+srv://{USER}:{fragment}/rest-of-it@{CLUSTER}/?retryWrites=true'
    _served(monkeypatch, {'host': uri})
    glb, mongo_client = _start(monkeypatch, {} if on_connection else {'host': uri})
    # pymongo's own wording for a port it cannot read (uri_parser.parse_host)
    mongo_client.side_effect = ValueError(f"Port must be an integer between 0 and 65535: '{fragment}'")

    with pytest.raises(ValueError) as refused:
        glb.beginGlobal()

    message = str(refused.value)
    assert message.startswith('MongoDB Atlas: ') and 'could not be read' in message
    assert fragment not in message and 'rest-of-it' not in message and CLUSTER not in message
    assert glb.client is None
