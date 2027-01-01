# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
store_weaviate reaches Weaviate on the caller's own connection, holding no address or key of its own.

The node's service declares a ``weaviate`` credential whose scope is the
collection, per call: the collection stays a parameter and the node is
granted every collection its connection lists. The connection holds
everything about the server: the URL, its host type (its credential mode,
``own`` or ``cloud``), which says how the client connects, the gRPC port of
an own server and the key. The node's config is flat: the score, the
collection and the tool name. ``beginGlobal`` is served the caller's
connection and opens ONE Weaviate client from it.

The config is the real resolver's view of the registered ``weaviate``
schema (the engine serves this tree's nodes), and the IGlobal is the node's
own on the real store base; the weaviate library and gRPC are stand-ins, so
what is checked is which values reach the client's connect function, not
what Weaviate answers.
"""

from __future__ import annotations

import importlib
import importlib.util
import json
import re
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from rocketlib.config import ConfigError

from ..framework.discovery import _parse_service_json

NODE = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'store_weaviate'

#: What the driver imports from the weaviate library, and gRPC, all stood in for.
_STUBBED = (
    'depends',
    'grpc',
    'weaviate',
    'weaviate.client',
    'weaviate.classes',
    'weaviate.classes.init',
    'weaviate.classes.query',
    'weaviate.classes.config',
    'weaviate.collections',
    'weaviate.collections.collection',
    'weaviate.util',
    'weaviate.exceptions',
)

#: An own server's connection as the server serves it, by the fields' short names: no key.
OWN = {'credentialMode': 'own', 'url': 'http://weaviate.internal:8081/', 'grpcPort': 50052}

#: A Weaviate Cloud connection: the cluster URL and its key.
CLOUD = {'credentialMode': 'cloud', 'url': 'https://my-cluster.weaviate.cloud', 'apikey': 'wv-the-key'}

#: What either connection allows: the collection the tests' calls name.
SCOPES = {'collection': ['ROCKETRIDE']}

#: The sentence a Weaviate Cloud connection with no key is refused with.
NO_CLOUD_KEY = (
    'Weaviate: Weaviate Cloud needs an API key: check the connection chosen for this node in Agent Connections'
)

#: The sentence a connection that states no host type is refused with.
NO_HOST_TYPE = (
    'Weaviate: the connection states no type of Weaviate host (your own server or Weaviate Cloud): '
    'check the connection chosen for this node in Agent Connections'
)


def _service() -> dict:
    """The node's services.json, read as the node test framework reads it: its comments dropped."""
    service = _parse_service_json(str(NODE / 'services.json'))
    assert service is not None, 'store_weaviate/services.json does not parse'
    return service


def _modes(service: dict) -> dict:
    """The connection's credential modes: name -> the fields it lists."""
    selector = service['propertyDefinitions']['weaviate.credentialMode']
    return {name: branch['properties'] for name, branch in selector['enum'].items()}


def _load(monkeypatch):
    """Load the driver over the stand-ins where the IGlobal imports it from (restored after); return its library stand-ins."""
    for name in _STUBBED:
        monkeypatch.setitem(sys.modules, name, MagicMock(name=name))
    spec = importlib.util.spec_from_file_location('nodes.store_weaviate.weaviate', NODE / 'weaviate.py')
    driver = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(driver)
    monkeypatch.setitem(sys.modules, 'nodes.store_weaviate.weaviate', driver)
    return sys.modules['weaviate'], sys.modules['weaviate.classes.init']


def _global(monkeypatch, stored, fields=None, refuse=None):
    """
    The node's IGlobal on the stored config ``stored``, its server serving ``fields`` as the weaviate connection.

    Returns:
        ``(glb, weaviate, init, server)``: the IGlobal (not begun), the library stand-ins and the server.
    """
    from rocketlib.testing.credentials import StandInServer

    weaviate, init = _load(monkeypatch)
    base = importlib.import_module('nodes.store_weaviate.IGlobal').IGlobal
    served = StandInServer({'weaviate': dict(OWN if fields is None else fields)}, scopes={'weaviate': SCOPES})
    if refuse is not None:
        served.refuse('weaviate', *refuse)

    class _Global(base):
        """The node's IGlobal with the server, control and endpoint the engine would give it."""

        # ``server`` is a read-only property of the engine's base: a class attribute shadows it
        server = served

    glb = _Global()
    glb.glb = SimpleNamespace(logicalType='rocketride.weaviate', connConfig=dict(stored))
    glb.IEndpoint = SimpleNamespace(endpoint=SimpleNamespace(bag={}))
    return glb, weaviate, init, served


def _begun(monkeypatch, stored=None, fields=None):
    """An IGlobal past ``beginGlobal``: ``(glb, weaviate, init, server)``."""
    glb, weaviate, init, served = _global(monkeypatch, {} if stored is None else stored, fields)
    glb.beginGlobal()
    return glb, weaviate, init, served


# =============================================================================
# The declaration
# =============================================================================


def test_the_service_declares_a_weaviate_credential_scoped_by_its_collection():
    """The collection is scoped: each call's is checked against what the node's connection allows."""
    assert {k: v for k, v in _service().get('credentials', {}).items() if k != 'description'} == {
        'type': 'weaviate',
        'label': 'Weaviate',
        'properties': ['weaviate.url', 'weaviate.credentialMode'],
        'scopes': [{'field': 'collection', 'segment': True}],
    }


def test_the_node_config_is_flat_and_holds_nothing_about_the_server():
    """No host type selector: the score, the collection and the tool name, the same whatever hosts Weaviate."""
    service = _service()

    assert service['properties'] == [
        {'base': 'vector.score', 'param': True},
        {'base': 'vector.collection', 'param': True, 'tool': False},
        'weaviate.serverName',
    ]
    assert 'profile' not in json.dumps(service['properties'])


def test_the_host_type_is_the_connections_credential_mode():
    """Your own server takes a gRPC port and an optional key; Weaviate Cloud a required key; the URL is shared."""
    service = _service()
    definitions = service['propertyDefinitions']
    mode = definitions['weaviate.credentialMode']

    assert (mode['name'], mode['default']) == ('credentialMode', 'own')
    assert _modes(service) == {
        'own': ['weaviate.own.grpcPort', 'weaviate.own.apikey'],
        'cloud': ['weaviate.cloud.apikey'],
    }
    assert definitions['weaviate.url']['format'] == 'url' and definitions['weaviate.url']['required'] is True
    assert definitions['weaviate.own.grpcPort']['default'] == 50051
    # Both keys are secret by their base; only Weaviate Cloud's is required: an own server may take none
    assert definitions['weaviate.own.apikey']['base'] == definitions['weaviate.cloud.apikey']['base'] == 'vector.apikey'
    assert 'required' not in definitions['weaviate.own.apikey']
    assert definitions['weaviate.cloud.apikey']['required'] is True
    for gone in ('weaviate.apikey', 'weaviate.grpcPort'):
        assert gone not in definitions, gone


def test_the_tile_names_no_host_type_and_no_host():
    tile = ' '.join(_service()['tile'])

    assert 'host' not in tile and 'port' not in tile and 'profile' not in tile
    assert '${parameters.weaviate.collection}' in tile


def test_the_test_connects_to_the_local_server_with_no_key():
    test = _service()['test']

    assert 'profiles' not in test
    assert test.get('connection') == {
        'fields': {'url': 'http://localhost:8080', 'credentialMode': 'own'},
        'scopes': {'collection': ['ROCKETRIDE']},
    }
    assert 'ROCKETRIDE_WEAVIATE' not in json.dumps(_service())


def test_the_services_file_has_no_legacy_section():
    """No old-format section: no pipeline is converted."""
    assert 'legacy' not in _service()


# =============================================================================
# The client, from the connection the server served
# =============================================================================


def test_an_own_server_is_opened_at_the_connections_url_and_grpc_port_with_no_key(monkeypatch):
    """The host and HTTP port come from the URL, the gRPC port from the connection; no key, no auth."""
    glb, weaviate, _init, served = _begun(monkeypatch)

    kwargs = weaviate.connect_to_local.call_args.kwargs
    assert (kwargs['host'], kwargs['port'], kwargs['grpc_port']) == ('weaviate.internal', 8081, 50052)
    assert 'auth_credentials' not in kwargs
    assert served.fetches == ['weaviate']
    assert weaviate.connect_to_local.call_count == 1
    assert not weaviate.connect_to_weaviate_cloud.called
    assert glb.client is weaviate.connect_to_local.return_value


def test_an_own_server_whose_connection_holds_a_key_is_sent_it(monkeypatch):
    """The own server that takes a key: the key is the connection's, stripped, sent as Auth.api_key."""
    _glb, weaviate, init, _served = _begun(monkeypatch, fields={**OWN, 'apikey': ' wv-own-key '})

    kwargs = weaviate.connect_to_local.call_args.kwargs
    assert (kwargs['host'], kwargs['port'], kwargs['grpc_port']) == ('weaviate.internal', 8081, 50052)
    assert kwargs.get('auth_credentials') is init.Auth.api_key.return_value
    init.Auth.api_key.assert_called_once_with('wv-own-key')


@pytest.mark.parametrize(
    'url, host, port',
    [
        ('http://weaviate.internal', 'weaviate.internal', 8080),
        (' http://10.0.0.5:9090// ', '10.0.0.5', 9090),
        ('weaviate.internal:8082', 'weaviate.internal', 8082),
    ],
    ids=['no-port', 'spaces-and-slashes', 'no-scheme'],
)
def test_a_url_with_no_port_is_reached_on_8080(monkeypatch, url, host, port):
    _glb, weaviate, _init, _served = _begun(monkeypatch, fields={'credentialMode': 'own', 'url': url})

    kwargs = weaviate.connect_to_local.call_args.kwargs
    assert (kwargs['host'], kwargs['port']) == (host, port)
    # A connection naming no gRPC port takes the usual one
    assert kwargs['grpc_port'] == 50051


@pytest.mark.parametrize(
    'url, host, port, apikey',
    [
        ('https://weaviate.example.com:8443/', 'weaviate.example.com', 8443, ' wv-own-key '),
        ('https://weaviate.internal/', 'weaviate.internal', 8080, None),
    ],
    ids=['with-key', 'no-key-no-port'],
)
def test_an_own_server_whose_url_says_https_is_reached_over_tls_for_rest_and_grpc(monkeypatch, url, host, port, apikey):
    """connect_to_local only speaks plain HTTP and insecure gRPC: an https URL must never reach it, least of all with a key."""
    fields = {'credentialMode': 'own', 'url': url, 'grpcPort': 50052}
    if apikey is not None:
        fields['apikey'] = apikey
    _glb, weaviate, init, _served = _begun(monkeypatch, fields=fields)

    assert not weaviate.connect_to_local.called
    kwargs = weaviate.connect_to_custom.call_args.kwargs
    assert (kwargs['http_host'], kwargs['http_port'], kwargs['http_secure']) == (host, port, True)
    assert (kwargs['grpc_host'], kwargs['grpc_port'], kwargs['grpc_secure']) == (host, 50052, True)
    if apikey is None:
        assert kwargs['auth_credentials'] is None
    else:
        assert kwargs['auth_credentials'] is init.Auth.api_key.return_value
        init.Auth.api_key.assert_called_once_with('wv-own-key')


def test_weaviate_cloud_is_opened_at_the_cluster_with_the_connections_key(monkeypatch):
    """A Weaviate Cloud connection: the cluster host as written, its key as Auth.api_key, no local connect."""
    glb, weaviate, init, served = _begun(monkeypatch, fields=CLOUD)

    kwargs = weaviate.connect_to_weaviate_cloud.call_args.kwargs
    assert kwargs['cluster_url'] == 'my-cluster.weaviate.cloud'
    assert kwargs['auth_credentials'] is init.Auth.api_key.return_value
    init.Auth.api_key.assert_called_once_with('wv-the-key')
    assert not weaviate.connect_to_local.called
    assert served.fetches == ['weaviate']
    assert glb.client is weaviate.connect_to_weaviate_cloud.return_value


@pytest.mark.parametrize('apikey', [None, '', '   '], ids=['absent', 'empty', 'blank'])
def test_weaviate_cloud_on_a_connection_with_no_key_is_refused_before_any_client(monkeypatch, apikey):
    fields = {k: v for k, v in CLOUD.items() if k != 'apikey'}
    if apikey is not None:
        fields['apikey'] = apikey
    glb, weaviate, _init, _served = _global(monkeypatch, {}, fields)

    with pytest.raises((RuntimeError, ValueError)) as raised:
        glb.beginGlobal()

    assert str(raised.value) == NO_CLOUD_KEY
    assert not weaviate.connect_to_weaviate_cloud.called and not weaviate.connect_to_local.called


@pytest.mark.parametrize('mode', [None, '', 'local'], ids=['absent', 'empty', 'unknown'])
def test_a_connection_that_states_no_host_type_is_refused_before_any_client(monkeypatch, mode):
    """The host type is the connection's alone: nothing guesses it from the URL or from which fields are filled."""
    fields = {k: v for k, v in OWN.items() if k != 'credentialMode'}
    if mode is not None:
        fields['credentialMode'] = mode
    glb, weaviate, _init, _served = _global(monkeypatch, {}, fields)

    with pytest.raises(ValueError) as raised:
        glb.beginGlobal()

    assert str(raised.value) == NO_HOST_TYPE
    assert not weaviate.connect_to_weaviate_cloud.called and not weaviate.connect_to_local.called
    assert not weaviate.connect_to_custom.called


def test_a_refused_connection_fails_the_start_with_the_servers_own_code(monkeypatch):
    """A refusal is the start's failure: no client is opened, and the refusal's code is kept."""
    from rocketlib.testing.credentials import CredentialRefused

    glb, weaviate, _init, served = _global(
        monkeypatch, {}, refuse=('connection_not_chosen', 'No Weaviate connection is chosen')
    )

    with pytest.raises(CredentialRefused) as refusal:
        glb.beginGlobal()

    assert refusal.value.code == 'connection_not_chosen'
    assert served.fetches == ['weaviate']
    assert not weaviate.connect_to_local.called


# =============================================================================
# A stored config that still holds the host type, the address or the key
# =============================================================================


@pytest.mark.parametrize(
    'stored, key',
    [
        ({'profile': 'local'}, 'profile'),
        ({'profile': 'cloud'}, 'profile'),
        ({'cloud': {'host': 'x'}}, 'cloud'),
        ({'cloud': {'apikey': 'x'}}, 'cloud'),
        ({'local': {'host': 'x'}}, 'local'),
        ({'local': {'grpc_port': 50051}}, 'local'),
        ({'url': 'http://x:8080'}, 'url'),
        ({'grpcPort': 50051}, 'grpcPort'),
        ({'apikey': 'x'}, 'apikey'),
    ],
    ids=[
        'profile-local',
        'profile-cloud',
        'cloud-host',
        'cloud-apikey',
        'local-host',
        'local-grpc',
        'url',
        'grpc',
        'key',
    ],
)
def test_a_config_that_still_holds_a_host_type_host_port_or_key_does_not_resolve(monkeypatch, stored, key):
    """Nothing converts it: the resolver refuses the key as unknown, before any connection is fetched."""
    glb, weaviate, _init, served = _global(monkeypatch, stored)

    with pytest.raises(ConfigError, match=re.escape(f'unknown config key "{key}')):
        glb.beginGlobal()

    assert served.fetches == []
    assert not weaviate.connect_to_local.called and not weaviate.connect_to_weaviate_cloud.called


# =============================================================================
# The collections the connection allows
# =============================================================================


def test_a_call_naming_a_collection_the_connection_does_not_allow_is_refused(monkeypatch):
    from rocketlib.credentials import CredentialRefused

    glb, _weaviate, _init, _served = _begun(monkeypatch)

    with pytest.raises(CredentialRefused):
        glb.store_for(glb._resolved().overlay({'collection': 'Invoices'}))


def test_a_call_naming_an_allowed_collection_opens_its_store_on_the_callers_client(monkeypatch):
    glb, weaviate, _init, _served = _begun(monkeypatch)

    store = glb.store_for(glb._resolved().overlay({'collection': 'ROCKETRIDE'}))

    assert store.client is weaviate.connect_to_local.return_value
    glb.endGlobal()
    weaviate.connect_to_local.return_value.close.assert_called_once_with()
