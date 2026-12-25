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
the caller's connection and builds ONE Pinecone client from its key. The type
of index the node creates (the connection's credential mode: a serverless
index on AWS, Google Cloud or Azure with its region, or a pod-based index with
its environment and pod type) is the connection's too; the collection, the
score and the tool name stay the node's, in a flat config. A stored config
that still carries ``apikey`` or the former ``profile`` no longer resolves:
neither is a setting of the node.

The client tests load the node's IGlobal with the store base and the driver
stood in, so they run without Pinecone: what is checked is which key reaches
the client and what the store is handed. The refusal of an unlisted
collection runs the real store base.
"""

import importlib
import importlib.util
import json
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

#: A connection as the server serves it, by short field names: a serverless index on AWS.
FIELDS = {'apikey': 'pcsk_the-key', 'credentialMode': 'serverlessAws', 'region': 'us-east-1'}

#: What that connection allows: the node's default collection.
SCOPES = {'collection': ['rocketride']}

#: The sentence a connection holding a blank key is refused with.
NO_KEY = 'Pinecone: no API key: check the connection chosen for this node in Agent Connections'

#: The sentence a connection that states no type of index is refused with.
NO_INDEX_TYPE = (
    'Pinecone: the connection states no type of Pinecone index: check the connection chosen for this node in '
    'Agent Connections'
)


def _service() -> dict:
    """The node's services.json, read as the node test framework reads it: its comments dropped, trailing ones too."""
    service = _parse_service_json(str(NODE / 'services.json'))
    assert service is not None, 'store_pinecone/services.json does not parse'
    return service


def _modes(service: dict) -> dict:
    """The connection's credential modes: value -> the fields it lists."""
    selector = service['propertyDefinitions']['pinecone.credentialMode']
    return {value: branch['properties'] for value, branch in selector['enum'].items()}


# =============================================================================
# The declaration
# =============================================================================


def test_the_service_declares_a_pinecone_credential_scoped_by_its_collection():
    """The collection is scoped: each call's is checked against what the node's connection allows."""
    declared = _service().get('credentials') or {}

    assert {k: v for k, v in declared.items() if k != 'description'} == {
        'type': 'pinecone',
        'label': 'Pinecone',
        'properties': ['pinecone.apikey', 'pinecone.credentialMode'],
        'scopes': [{'field': 'collection', 'segment': True}],
    }


def test_the_node_config_is_flat_and_holds_no_key_or_index_type():
    """The key and the type of index are the connection's: the node keeps the score, the collection and the tool name."""
    service = _service()

    assert service['properties'] == [
        {'base': 'vector.score', 'param': True},
        'pinecone.collection',
        'pinecone.serverName',
    ]
    assert 'profile' not in json.dumps(service['properties'])
    assert 'profile' not in ' '.join(service['tile'])


def test_the_connection_holds_a_secret_key_and_no_field_for_what_it_allows():
    """The connection's form is the key (a required secret, by its base); what it allows is kept beside its fields."""
    definitions = _service()['propertyDefinitions']

    assert definitions['pinecone.apikey'] == {'base': 'vector.apikey', 'required': True}
    assert 'pinecone.scopes' not in definitions


def test_the_type_of_index_is_the_connections_credential_mode():
    """Three serverless clouds, each with its own region field, and the pod-based index with its environment and type."""
    service = _service()
    definitions = service['propertyDefinitions']

    assert definitions['pinecone.credentialMode']['name'] == 'credentialMode'
    assert definitions['pinecone.credentialMode']['default'] == 'serverlessAws'
    assert _modes(service) == {
        'serverlessAws': ['pinecone.serverlessAws.region'],
        'serverlessGcp': ['pinecone.serverlessGcp.region'],
        'serverlessAzure': ['pinecone.serverlessAzure.region'],
        'pod': ['pinecone.pod.environment', 'pinecone.pod.podType'],
    }
    # AWS inherits the common AWS Region list; its sentence is Pinecone's
    assert definitions['pinecone.serverlessAws.region']['base'] == 'aws.region'
    assert set(definitions['pinecone.serverlessAws.region']) == {'base', 'description'}
    # Google Cloud's and Azure's are the regions Pinecone documents
    regions = {
        name: [value for value, _label in definitions[f'pinecone.{name}.region']['enum']]
        for name in ('serverlessGcp', 'serverlessAzure')
    }
    assert regions == {'serverlessGcp': ['us-central1', 'europe-west4'], 'serverlessAzure': ['eastus2']}
    # What the node created before the type moved: AWS us-east-1, or one p1.x1 pod in us-east1-gcp
    assert definitions['pinecone.pod.environment']['default'] == 'us-east1-gcp'
    assert definitions['pinecone.pod.podType']['default'] == 'p1.x1'
    for name in ('serverlessGcp.region', 'serverlessAzure.region', 'pod.environment', 'pod.podType'):
        assert definitions[f'pinecone.{name}']['required'] is True, name


def test_the_services_file_has_no_legacy_section():
    """No old-format section converts a saved pipeline: a stored key is refused, not carried over."""
    assert 'legacy' not in _service()


def test_the_test_connection_lists_the_collection_the_test_node_uses():
    """The live test's connection must cover the collection the cases write to: the node's default."""
    service = _service()
    connection = service['test'].get('connection') or {}
    collection = service['propertyDefinitions']['pinecone.collection']['default']

    assert collection in connection.get('scopes', {}).get('collection', [])
    assert set(connection.get('secretFields', {})) == {'apikey'}
    # A serverless index on AWS in us-east-1, as the node always created; stored keys, as the server takes them
    assert connection.get('fields') == {'credentialMode': 'serverlessAws', 'serverlessAws.region': 'us-east-1'}
    assert 'profiles' not in service['test']


# =============================================================================
# The client, from the connection the server served
# =============================================================================


class _StoreGlobalBase:
    """The store base as the node's IGlobal uses it: it fetches the node's connection, when it names one, and builds one client."""

    CREDENTIAL_TYPE = ''
    SCOPED_SETTINGS = ()
    connection = None

    def beginGlobal(self):
        creds = None
        if self.CREDENTIAL_TYPE:
            creds = self.server.credentials(self.CREDENTIAL_TYPE)
            self.connection = creds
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
    # The driver's types of index and its refusal, as the real module defines them
    driver.INDEX_TYPES = ('serverlessAws', 'serverlessGcp', 'serverlessAzure', 'pod')
    driver.NO_INDEX_TYPE = NO_INDEX_TYPE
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
    server = StandInServer({'pinecone': dict(FIELDS if fields is None else fields)}, scopes={'pinecone': SCOPES})
    if refuse is not None:
        server.refuse('pinecone', *refuse)

    iglobal = object.__new__(IGlobal)
    # ``server`` and ``config`` are properties of the engine's base class; the stand-in base has neither
    iglobal.server = server
    iglobal.config = _NodeConfig(score=0.7, collection='rocketride', serverName='pinecone')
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

    assert server.fetches == ['pinecone']
    driver.Pinecone.assert_called_once_with(api_key=FIELDS['apikey'])
    assert iglobal.client is driver.Pinecone.return_value
    assert iglobal.connection.allows('collection', 'rocketride')


@pytest.mark.parametrize('apikey', ['', '   '], ids=['empty', 'spaces'])
def test_a_blank_key_in_the_connection_is_refused_before_any_client_is_built(apikey):
    """A key of nothing, or of blanks, never reaches the SDK, whose own complaint would name no connection."""
    with pytest.MonkeyPatch.context() as monkeypatch:
        iglobal, driver, server = _prepared(monkeypatch, fields={**FIELDS, 'apikey': apikey})
        with pytest.raises(ValueError) as refused:
            iglobal.beginGlobal()

    assert str(refused.value) == NO_KEY
    assert server.fetches == ['pinecone']
    assert driver.Pinecone.call_count == 0
    assert iglobal.client is None


@pytest.mark.parametrize(
    'mode', [None, '', 'serverless-dense', 'pod-based'], ids=['absent', 'empty', 'old-dense', 'old-pod']
)
def test_a_connection_that_states_no_type_of_index_is_refused_before_any_client_is_built(mode):
    """The type of index is the connection's alone: one that states none of its four is refused at start."""
    fields = {k: v for k, v in FIELDS.items() if k != 'credentialMode'}
    if mode is not None:
        fields['credentialMode'] = mode
    with pytest.MonkeyPatch.context() as monkeypatch:
        iglobal, driver, _server = _prepared(monkeypatch, fields=fields)
        with pytest.raises(ValueError) as refused:
            iglobal.beginGlobal()

    assert str(refused.value) == NO_INDEX_TYPE
    assert driver.Pinecone.call_count == 0
    assert iglobal.client is None


def test_a_refused_connection_fails_the_start_with_the_servers_own_code():
    """A refusal is the start's failure: no client is built, and the refusal's code is kept."""
    from rocketlib.testing.credentials import CredentialRefused

    with pytest.MonkeyPatch.context() as monkeypatch:
        with pytest.raises(CredentialRefused) as refusal:
            _begun(monkeypatch, refuse=('connection_not_chosen', 'No Pinecone connection is chosen'))

    assert refusal.value.code == 'connection_not_chosen'


@pytest.mark.parametrize(
    'fields, index',
    [
        (FIELDS, {'credentialMode': 'serverlessAws', 'region': 'us-east-1'}),
        (
            {'apikey': 'pcsk_the-key', 'credentialMode': 'pod', 'environment': 'eu-west1-gcp', 'podType': 's1.x2'},
            {'credentialMode': 'pod', 'environment': 'eu-west1-gcp', 'podType': 's1.x2'},
        ),
    ],
    ids=['serverless', 'pod'],
)
def test_a_store_is_opened_on_the_callers_client_with_the_connections_type_of_index(fields, index):
    """The store sends on the IGlobal's client and is handed the connection's type of index and its fields, never the key."""
    with pytest.MonkeyPatch.context() as monkeypatch:
        iglobal, driver, _server = _begun(monkeypatch, fields=fields)

        store = iglobal._open_store('rocketride.pinecone', {'collection': 'docs', 'score': 0.5}, {}, iglobal.client)

    assert store is driver.Store.return_value
    assert driver.Store.call_args.args[3] is iglobal.client
    assert driver.Store.call_args.args[4] == index


# =============================================================================
# A stored key or index type, and a collection the connection does not list
# =============================================================================


def test_a_config_that_still_holds_the_key_does_not_resolve():
    """The key is no setting of the node: a saved pipe that stores one is refused, naming it."""
    schema = rocketlib.getServiceSchema('rocketride.pinecone')

    with pytest.raises(ConfigError, match='apikey'):
        resolveConfig(schema, {'apikey': 'pcsk_a-saved-key', 'collection': 'docs'})


@pytest.mark.parametrize('stored', [{'profile': 'serverless-dense'}, {'profile': 'pod-based'}], ids=['dense', 'pod'])
def test_a_config_that_still_holds_the_index_type_does_not_resolve(stored):
    """The type of index is the connection's: a saved pipe that stores the former profile is refused, naming it."""
    schema = rocketlib.getServiceSchema('rocketride.pinecone')

    with pytest.raises(ConfigError, match='unknown config key "profile"'):
        resolveConfig(schema, {**stored, 'collection': 'docs'})


def test_a_call_naming_a_collection_the_connection_does_not_allow_is_refused(monkeypatch):
    """The real store base: an allowed collection opens its store on the caller's client; another is refused first."""
    from rocketlib.credentials import CredentialRefused
    from rocketlib.testing.credentials import StandInServer

    from nodes.store_pinecone.IGlobal import IGlobal

    # What makes the store base judge a call's collection against the connection
    assert (IGlobal.CREDENTIAL_TYPE, IGlobal.SCOPED_SETTINGS) == ('pinecone', ('collection',))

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
    glb.server = StandInServer(
        {'pinecone': dict(FIELDS)},
        scopes={'pinecone': {'collection': ['docs']}},
        names={'pinecone': 'Docs'},
    )
    schema = rocketlib.getServiceSchema('rocketride.pinecone')

    glb.beginGlobal()
    try:
        listed = glb.store_for(resolveConfig(schema, {'collection': 'docs'}))
        with pytest.raises(CredentialRefused) as refused:
            glb.store_for(resolveConfig(schema, {'collection': 'other'}))
    finally:
        glb.endGlobal()

    assert isinstance(listed, driver.Store) and listed.client is pinecone.return_value
    assert str(refused.value) == 'Docs (yours) does not allow other'
    pinecone.assert_called_once_with(api_key=FIELDS['apikey'])
