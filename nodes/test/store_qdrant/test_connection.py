# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The Qdrant node reaches its server through its connection, never through its own config.

The node's service declares a ``qdrant`` credential whose scope is the
collection, so the collection is configuration (never a per-call parameter)
and the node holds no host, port or API key. ``IGlobal.beginGlobal`` builds
one client per control from ``self.server.credential()``: REST only, aimed at
the egress proxy, with the proxy's httpx hooks and no key of its own; every
store the control opens shares it, and ``endGlobal`` closes it.
"""

import importlib.util
import json
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock

from ..framework.discovery import _parse_service_json

NODE = Path(__file__).parent.parent.parent / 'src' / 'nodes' / 'store_qdrant'

#: The package the node's modules are loaded under, so their relative imports resolve to the stubs.
PACKAGE = '_store_qdrant_under_test'


def _service() -> dict:
    """The node's services.json, read as the node test framework reads it: its comments dropped, trailing ones too."""
    service = _parse_service_json(str(NODE / 'services.json'))
    assert service is not None, 'store_qdrant/services.json does not parse'
    return service


class _StoreGlobalBase:
    """The store base as the node's IGlobal uses it: the two hooks it extends."""

    began = ended = 0

    def beginGlobal(self):
        self.began += 1

    def endGlobal(self):
        self.ended += 1


class _EgressAuth:
    """The proxy's httpx hook, as the node hands it on."""

    def __init__(self, credential):
        self.credential = credential

    def on_request(self, request):
        return None


def _load_iglobal():
    """
    Load the node's IGlobal with the store base, the driver and the egress client stood in.

    Returns:
        ``(IGlobal, QdrantClient, Store)``: the class, and the recorders the driver module holds.
    """
    store_base = types.ModuleType('ai.common.store')
    store_base.StoreGlobalBase = _StoreGlobalBase
    egress_client = types.ModuleType('ai.egress.client')
    egress_client.EgressAuth = _EgressAuth
    package = types.ModuleType(PACKAGE)
    package.__path__ = []
    driver = types.ModuleType(f'{PACKAGE}.qdrant')
    driver.QdrantClient = MagicMock(name='QdrantClient')
    driver.Store = MagicMock(name='Store')
    stubs = {
        'ai': MagicMock(),
        'ai.common': MagicMock(),
        'ai.common.store': store_base,
        'ai.egress': MagicMock(),
        'ai.egress.client': egress_client,
        PACKAGE: package,
        f'{PACKAGE}.qdrant': driver,
    }

    # The stubs are in place only while the module loads and its lazy imports
    # run (see _with_stubs); sibling tests in the process never meet them
    saved = {name: sys.modules.get(name) for name in stubs}
    sys.modules.update(stubs)
    try:
        spec = importlib.util.spec_from_file_location(f'{PACKAGE}.IGlobal', str(NODE / 'IGlobal.py'))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        _restore(saved)
    return module.IGlobal, driver, stubs


def _restore(saved: dict) -> None:
    for name, module in saved.items():
        if module is None:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = module


def _begun():
    """An IGlobal past ``beginGlobal``, on a credential the server resolved: ``(iglobal, driver, credential)``."""
    IGlobal, driver, stubs = _load_iglobal()
    credential = types.SimpleNamespace(url='http://127.0.0.1:7480/h/qdrant', key='label', verify=object())
    server = MagicMock()
    server.credential.return_value = credential

    iglobal = object.__new__(IGlobal)
    # ``server`` is a property of the engine's base class; the stand-in base has none
    iglobal.server = server
    saved = {name: sys.modules.get(name) for name in stubs}
    sys.modules.update(stubs)
    try:
        iglobal.beginGlobal()
    finally:
        _restore(saved)
    return iglobal, driver, credential, stubs


# =============================================================================
# The declaration
# =============================================================================


def test_the_service_declares_a_qdrant_credential_scoped_by_its_collection():
    service = _service()

    assert service['credentials'] == {'type': 'qdrant', 'scopes': [{'field': 'collection'}]}


def test_the_collection_is_configuration_and_the_node_holds_no_address_or_key():
    service = _service()
    text = json.dumps([service['properties'], service['propertyDefinitions']])

    # A scope field cannot change per call: the collection is a plain reference, no parameter
    assert 'vector.collection' in service['properties']
    assert {'base': 'vector.score', 'param': True} in service['properties']
    # Where the server is and its key are the connection's
    for gone in ('host', 'port', 'apikey', 'profile'):
        assert gone not in text


def test_an_old_config_loses_the_address_and_key_it_carried():
    """A pipe written before the connection existed converts: its host, port and key are dropped, not refused."""
    legacy = _service()['legacy']

    assert {'host', 'port', 'apikey'} <= set(legacy['dropped'])
    assert set(legacy['profiles']) == {'local', 'cloud'}


def test_the_test_connection_lists_the_collection_the_test_node_reaches():
    connection = _service()['test']['connection']

    # The default collection is among what the connection allows, and its one secret field is the key
    assert 'ROCKETRIDE' in connection['fields']['scopes'] and connection['fields']['url']
    assert list(connection['secretFields']) == ['apikey']


# =============================================================================
# The client
# =============================================================================


def test_begin_global_builds_one_rest_client_on_the_connection_through_the_proxy():
    iglobal, driver, credential, _ = _begun()

    assert iglobal.began == 1
    iglobal.server.credential.assert_called_once_with()
    driver.QdrantClient.assert_called_once()
    assert iglobal.client is driver.QdrantClient.return_value
    kwargs = driver.QdrantClient.call_args.kwargs
    auth = kwargs.pop('auth')
    assert isinstance(auth, _EgressAuth) and auth.credential is credential
    # The request hook is that same hook's: it strips the proxy's headers off any other origin
    assert kwargs.pop('event_hooks') == {'request': [auth.on_request]}
    assert kwargs == {
        # The proxy's URL for the connection, with no port of Qdrant's own added to it
        'url': 'http://127.0.0.1:7480/h/qdrant',
        'port': None,
        # REST only: the proxy allows a request by the collection in its path
        'prefer_grpc': False,
        'timeout': 60,
        # The version check asks for "/", which is no collection's path
        'check_compatibility': False,
        'verify': credential.verify,
        'trust_env': False,
    }
    # No key of the node's own: the proxy writes the connection's in
    assert driver.QdrantClient.call_args.args == ()


def test_every_store_the_control_opens_shares_the_controls_client():
    iglobal, driver, _, stubs = _begun()
    saved = {name: sys.modules.get(name) for name in stubs}
    sys.modules.update(stubs)
    try:
        first = iglobal._open_store('qdrant', {'collection': 'docs', 'score': 0.7}, {})
        iglobal._open_store('qdrant', {'collection': 'docs', 'score': 0.4}, {})
    finally:
        _restore(saved)

    assert first is driver.Store.return_value
    assert [call.args[3] for call in driver.Store.call_args_list] == [iglobal.client, iglobal.client]
    driver.QdrantClient.assert_called_once()


def test_end_global_closes_the_client_once_and_survives_one_that_will_not_close():
    iglobal, driver, _, _ = _begun()
    client = driver.QdrantClient.return_value
    client.close.side_effect = RuntimeError('already closed')

    iglobal.endGlobal()
    iglobal.endGlobal()

    assert iglobal.ended == 2 and iglobal.client is None
    client.close.assert_called_once_with()


# =============================================================================
# The validator
# =============================================================================


def _load_validator(warnings: list):
    """Load the node's IValidator with rocketlib stood in; its warnings land in ``warnings``."""
    rocketlib = types.ModuleType('rocketlib')
    rocketlib.IValidatorBase = type('IValidatorBase', (), {})
    rocketlib.warning = warnings.append
    saved = {'rocketlib': sys.modules.get('rocketlib')}
    sys.modules['rocketlib'] = rocketlib
    try:
        spec = importlib.util.spec_from_file_location(f'{PACKAGE}_validator', str(NODE / 'IValidator.py'))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        _restore(saved)
    return module


def test_a_save_checks_the_collections_name_and_probes_no_server():
    warnings: list = []
    module = _load_validator(warnings)

    for name in ('ROCKETRIDE', 'invoices-2026.v2', 'a_b'):
        module.check_collection({'collection': name})
    assert warnings == []

    for name in ('', 'my collection', 'a/b', 'x' * 256, None):
        module.check_collection({'collection': name})
    assert len(warnings) == 5 and all('Collection name is invalid' in text for text in warnings)
    # Nothing here builds a client: the connection is the keyring's, which a save does not open
    assert not hasattr(module, 'probe_connection')
