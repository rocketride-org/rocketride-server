# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
store_pinecone reaches Pinecone on the caller's own connection, holding no key of its own.

The node's service declares a ``pinecone`` credential whose scope is the
collection (the Pinecone index), per call: the collection stays a parameter
and the node is granted every collection its connection lists, and a call
naming another is refused before anything is sent. ``beginGlobal`` is served
the caller's connection and builds ONE Pinecone client from its key; the
index type (``profile``), the collection, the score and the tool name stay
the node's. A stored config that still carries ``apikey`` no longer resolves:
the key is no setting of the node.

The client tests load the node's IGlobal with the store base and the driver
stood in, so they run without Pinecone: what is checked is which key reaches
the client. The refusal of an unlisted collection runs the real store base.
"""

import importlib
import importlib.util
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import rocketlib
from rocketlib.config import ConfigError, resolveConfig

from ..framework.discovery import _parse_service_json

NODE = Path(__file__).parent.parent.parent / 'src' / 'nodes' / 'store_pinecone'

#: The package the node's modules are loaded under, so their relative imports resolve to the stubs.
PACKAGE = '_store_pinecone_under_test'

#: A connection as the server serves it, by short field names.
FIELDS = {'apikey': 'pcsk_the-key', 'scopes': ['rocketride']}

#: The sentence a connection holding a blank key is refused with.
NO_KEY = 'Pinecone: no API key: check the connection chosen for this node in Agent Connections'


def _service() -> dict:
    """The node's services.json, read as the node test framework reads it: its comments dropped, trailing ones too."""
    service = _parse_service_json(str(NODE / 'services.json'))
    assert service is not None, 'store_pinecone/services.json does not parse'
    return service


def _branches(service: dict) -> dict:
    """The index-type selector's branches: value -> the properties it lists."""
    selector = next(prop for prop in service['properties'] if isinstance(prop, dict) and prop.get('name') == 'profile')
    return {value: branch['properties'] for value, branch in selector['enum'].items()}


# =============================================================================
# The declaration
# =============================================================================


def test_the_service_declares_a_pinecone_credential_scoped_by_its_collection_per_call():
    """The collection is per call: the node is granted every collection its connection lists."""
    declared = _service().get('credentials') or {}

    assert {k: v for k, v in declared.items() if k != 'description'} == {
        'type': 'pinecone',
        'label': 'Pinecone',
        'properties': ['pinecone.apikey', 'pinecone.scopes'],
        'scopes': [{'field': 'collection', 'perCall': True}],
    }


def test_neither_index_type_holds_the_key():
    """The key is the connection's: no branch of the node's form lists it, and the rest of the form stays."""
    branches = _branches(_service())

    assert set(branches) == {'serverless-dense', 'pod-based'}
    for value, properties in branches.items():
        assert 'pinecone.apikey' not in properties, value
        assert properties == [
            {'base': 'vector.score', 'param': True},
            'pinecone.collection',
            'pinecone.serverName',
            'vector.expose_tools',
            'vector.allow_write',
        ]


def test_the_connection_holds_a_secret_key_and_the_collections_it_may_reach():
    """The connection's form: the key (a required secret, by its base) and the collections, modelled on astra's."""
    definitions = _service()['propertyDefinitions']

    assert definitions['pinecone.apikey'] == {'base': 'vector.apikey', 'required': True}
    assert definitions.get('pinecone.scopes') == {
        'type': 'array',
        'title': 'Collections',
        'description': 'The collections this connection may reach. With none listed it reaches none.',
        'item': {'name': 'collection', 'type': 'string', 'title': 'Collection'},
        'default': [],
    }


def test_the_services_file_has_no_legacy_section():
    """No old-format section converts a saved pipeline: a stored key is refused, not carried over."""
    assert 'legacy' not in _service()


def test_the_test_connection_lists_the_collection_the_test_node_uses():
    """The live test's connection must cover the collection the cases write to: the node's default."""
    service = _service()
    connection = service['test'].get('connection') or {}
    collection = service['propertyDefinitions']['pinecone.collection']['default']

    assert collection in connection.get('fields', {}).get('scopes', [])
    assert set(connection.get('secretFields', {})) == {'apikey'}


# =============================================================================
# The client, from the connection the server served
# =============================================================================


class _StoreGlobalBase:
    """The store base as the node's IGlobal uses it: it fetches the node's connection, when it names one, and builds one client."""

    CREDENTIAL_TYPE = ''
    CREDENTIAL_TARGET = ''
    scopes = ()

    def beginGlobal(self):
        creds = None
        if self.CREDENTIAL_TYPE:
            creds = self.server.credentials(self.CREDENTIAL_TYPE)
            self.scopes = tuple(creds.fields.get('scopes') or ())
        self.client = self._build_client(creds)

    def endGlobal(self):
        client, self.client = self.client, None
        if client is not None:
            client.close()


class _NodeConfig(dict):
    """The node's resolved config, which holds no key: an IGlobal reading one from it is the defect under test."""

    def get(self, key, default=None):
        assert key != 'apikey', "the IGlobal read the key from the node's own config, not from its connection"
        return super().get(key, default)

    def __getitem__(self, key):
        assert key != 'apikey', "the IGlobal read the key from the node's own config, not from its connection"
        return super().__getitem__(key)


def _load_iglobal(monkeypatch):
    """
    Load the node's IGlobal with the store base and the driver stood in.

    Returns:
        ``(IGlobal, driver)``: the class, and the driver module holding the recorders.
    """
    store_base = types.ModuleType('ai.common.store')
    store_base.StoreGlobalBase = _StoreGlobalBase
    package = types.ModuleType(PACKAGE)
    package.__path__ = []
    driver = types.ModuleType(f'{PACKAGE}.pinecone')
    driver.Pinecone = MagicMock(name='Pinecone')
    driver.Store = MagicMock(name='Store')
    for name, module in {
        'ai': MagicMock(),
        'ai.common': MagicMock(),
        'ai.common.store': store_base,
        PACKAGE: package,
        f'{PACKAGE}.pinecone': driver,
    }.items():
        monkeypatch.setitem(sys.modules, name, module)

    spec = importlib.util.spec_from_file_location(f'{PACKAGE}.IGlobal', str(NODE / 'IGlobal.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.IGlobal, driver


def _prepared(monkeypatch, fields=None, refuse=None):
    """An IGlobal before ``beginGlobal``, its server serving the connection: ``(iglobal, driver, server)``."""
    from rocketlib.testing.credentials import StandInServer

    IGlobal, driver = _load_iglobal(monkeypatch)
    server = StandInServer({'pinecone': dict(FIELDS if fields is None else fields)})
    if refuse is not None:
        server.refuse('pinecone', *refuse)

    iglobal = object.__new__(IGlobal)
    # ``server`` and ``config`` are properties of the engine's base class; the stand-in base has neither
    iglobal.server = server
    iglobal.config = _NodeConfig(profile='serverless-dense', score=0.7, collection='rocketride', serverName='pinecone')
    iglobal.client = None
    return iglobal, driver, server


def _begun(monkeypatch, fields=None, refuse=None):
    """An IGlobal past ``beginGlobal`` on a connection the server served: ``(iglobal, driver, server)``."""
    iglobal, driver, server = _prepared(monkeypatch, fields, refuse)
    iglobal.beginGlobal()
    return iglobal, driver, server


def test_begin_global_fetches_the_connection_once_and_builds_one_client_from_its_key():
    """The connection's key, trimmed, reaches the one Pinecone client; the node's config is not where it comes from."""
    with pytest.MonkeyPatch.context() as monkeypatch:
        iglobal, driver, server = _begun(monkeypatch, fields={**FIELDS, 'apikey': f'  {FIELDS["apikey"]} '})

    assert server.fetches == [('pinecone', ())]
    driver.Pinecone.assert_called_once_with(api_key=FIELDS['apikey'])
    assert iglobal.client is driver.Pinecone.return_value
    assert iglobal.scopes == ('rocketride',)


@pytest.mark.parametrize('apikey', ['', '   '], ids=['empty', 'spaces'])
def test_a_blank_key_in_the_connection_is_refused_before_any_client_is_built(apikey):
    """A key of nothing, or of blanks, never reaches the SDK, whose own complaint would name no connection."""
    with pytest.MonkeyPatch.context() as monkeypatch:
        iglobal, driver, server = _prepared(monkeypatch, fields={**FIELDS, 'apikey': apikey})
        with pytest.raises(ValueError) as refused:
            iglobal.beginGlobal()

    assert str(refused.value) == NO_KEY
    assert server.fetches == [('pinecone', ())]
    assert driver.Pinecone.call_count == 0
    assert iglobal.client is None


def test_a_refused_connection_fails_the_start_with_the_servers_own_code():
    """A refusal is the start's failure: no client is built, and the refusal's code is kept."""
    from rocketlib.testing.credentials import CredentialRefused

    with pytest.MonkeyPatch.context() as monkeypatch:
        with pytest.raises(CredentialRefused) as refusal:
            _begun(monkeypatch, refuse=('connection_not_chosen', 'No Pinecone connection is chosen'))

    assert refusal.value.code == 'connection_not_chosen'


def test_a_store_is_opened_on_the_callers_client():
    """The store sends on the IGlobal's client: it holds no client, and no key, of its own."""
    with pytest.MonkeyPatch.context() as monkeypatch:
        iglobal, driver, _server = _begun(monkeypatch)

        store = iglobal._open_store('rocketride.pinecone', {'collection': 'docs', 'score': 0.5}, {}, iglobal.client)

    assert store is driver.Store.return_value
    assert driver.Store.call_args.args[3] is iglobal.client


# =============================================================================
# A stored key, and a collection the connection does not list
# =============================================================================


@pytest.mark.parametrize('profile', ['serverless-dense', 'pod-based'])
def test_a_config_that_still_holds_the_key_does_not_resolve(profile):
    """The key is no setting of the node in either index type: a saved pipe that stores one is refused, naming it."""
    schema = rocketlib.getServiceSchema('rocketride.pinecone')

    with pytest.raises(ConfigError, match='apikey'):
        resolveConfig(schema, {'profile': profile, 'apikey': 'pcsk_a-saved-key', 'collection': 'docs'})


def test_a_call_naming_a_collection_the_connection_does_not_list_is_refused(monkeypatch):
    """The real store base: a listed collection opens its store on the caller's client; another is refused first."""
    from ai.common.targets import TargetRefused
    from rocketlib.testing.credentials import StandInServer

    from nodes.store_pinecone.IGlobal import IGlobal

    # What makes the store base judge a call's collection against the connection's list
    assert (IGlobal.CREDENTIAL_TYPE, IGlobal.CREDENTIAL_TARGET) == ('pinecone', 'collection')

    # The driver's requirements are installed in the engine; the check that installs them is not run here
    monkeypatch.setitem(sys.modules, 'depends', types.SimpleNamespace(depends=lambda *_args: None))
    driver = importlib.import_module('nodes.store_pinecone.pinecone')
    pinecone = MagicMock(name='Pinecone')
    monkeypatch.setattr(driver, 'Pinecone', pinecone)

    class _Global(IGlobal):
        """The node's IGlobal with ``server`` settable: the engine's base makes it a read-only property."""

        server = None

    glb = _Global()
    glb.glb = types.SimpleNamespace(logicalType='rocketride.pinecone', connConfig={}, id='store_1', name='store_1')
    glb.IEndpoint = types.SimpleNamespace(endpoint=types.SimpleNamespace(bag={}))
    glb.server = StandInServer({'pinecone': {'apikey': FIELDS['apikey'], 'scopes': ['docs']}})
    schema = rocketlib.getServiceSchema('rocketride.pinecone')

    glb.beginGlobal()
    try:
        listed = glb.store_for(resolveConfig(schema, {'collection': 'docs'}))
        with pytest.raises(TargetRefused) as refused:
            glb.store_for(resolveConfig(schema, {'collection': 'other'}))
    finally:
        glb.endGlobal()

    assert isinstance(listed, driver.Store) and listed.client is pinecone.return_value
    assert str(refused.value) == "This connection does not cover the collection 'other': it covers 'docs'"
    pinecone.assert_called_once_with(api_key=FIELDS['apikey'])
