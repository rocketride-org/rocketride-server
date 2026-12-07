# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The Qdrant node reaches its server through its connection, never through its own config.

The node's service declares a ``qdrant`` credential whose scope is the
collection, chosen per call (``perCall``): the collection is a parameter, as
before the connection existed, the node is granted every collection its
connection lists, and it holds no host, port or API key. ``IGlobal.beginGlobal``
builds one client per control from ``self.server.credential()``: REST only,
aimed at the egress proxy, with the proxy's httpx hooks and no key of its own;
every store the control opens shares it, whatever its collection, and
``endGlobal`` closes it. The server's version is checked on that client in
the background, and only warns.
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
    # The node's warnings land in rocketlib.warned
    rocketlib = types.ModuleType('rocketlib')
    rocketlib.warned = []
    rocketlib.warning = rocketlib.warned.append
    egress_client = types.ModuleType('ai.egress.client')
    egress_client.EgressAuth = _EgressAuth
    package = types.ModuleType(PACKAGE)
    package.__path__ = []
    driver = types.ModuleType(f'{PACKAGE}.qdrant')
    driver.QdrantClient = MagicMock(name='QdrantClient')
    driver.Store = MagicMock(name='Store')
    stubs = {
        'rocketlib': rocketlib,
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
    # The module rides along for its version check
    driver.module = module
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
    # ``server`` and ``process`` are properties of the engine's base class; the stand-in base has neither
    iglobal.server = server
    iglobal.process = MagicMock(name='process')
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


def test_the_service_declares_a_qdrant_credential_scoped_by_its_collection_per_call():
    service = _service()

    # Per call: the grant is the connection's whole list, and the proxy judges each request's collection
    assert service['credentials'] == {'type': 'qdrant', 'scopes': [{'field': 'collection', 'perCall': True}]}


def test_the_collection_is_a_per_call_parameter_and_the_node_holds_no_address_or_key():
    service = _service()
    text = json.dumps([service['properties'], service['propertyDefinitions']])

    # As before the connection existed: a parameter a call may set, never a tool argument
    assert {'base': 'vector.collection', 'param': True, 'tool': False} in service['properties']
    assert 'vector.collection' not in service['properties']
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

    # The default collection is among what the connection allows; the local test Qdrant takes no key, so it holds none
    assert 'ROCKETRIDE' in connection['fields']['scopes'] and connection['fields']['url']
    assert 'secretFields' not in connection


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
        # The SDK's own version check sends a bare httpx.get with none of these settings
        'check_compatibility': False,
        'verify': credential.verify,
        'trust_env': False,
    }
    # No key of the node's own: the proxy writes the connection's in
    assert driver.QdrantClient.call_args.args == ()
    # The node's own version check runs on this client, on a metered thread, and the start does not wait on it
    iglobal.process.thread.assert_called_once_with(
        driver.module.warn_if_incompatible, iglobal.client, name='qdrant-version-check', daemon=True
    )


def _version_check(monkeypatch, server_version, client_version='1.17.1', compatible=True, info_error=None):
    """Run the node's version check on a stand-in client; returns the warnings it gave."""
    IGlobal, driver, stubs = _load_iglobal()
    version_check = types.ModuleType('qdrant_client.common.version_check')
    version_check.is_compatible = MagicMock(name='is_compatible', return_value=compatible)
    import importlib.metadata

    monkeypatch.setattr(importlib.metadata, 'version', lambda name: client_version if name == 'qdrant-client' else None)
    client = MagicMock(name='client')
    if info_error is not None:
        client.info.side_effect = info_error
    else:
        client.info.return_value = types.SimpleNamespace(version=server_version)
    warned = stubs['rocketlib'].warned
    saved = {name: sys.modules.get(name) for name in ('qdrant_client.common.version_check',)}
    sys.modules['qdrant_client.common.version_check'] = version_check
    try:
        driver.module.warn_if_incompatible(client)
    finally:
        _restore(saved)
    return warned, version_check.is_compatible


def test_a_compatible_server_gives_no_warning(monkeypatch):
    warned, is_compatible = _version_check(monkeypatch, '1.17.0')

    assert warned == []
    is_compatible.assert_called_once_with('1.17.1', '1.17.0')


def test_an_incompatible_server_is_warned_of_in_the_sdks_words(monkeypatch):
    warned, _ = _version_check(monkeypatch, '1.9.0', compatible=False)

    assert warned == [
        'Qdrant client version 1.17.1 is incompatible with server version 1.9.0. '
        'Major versions should match and minor version difference must not exceed 1.'
    ]


def test_a_server_that_does_not_answer_or_names_no_version_is_reported_and_never_raises(monkeypatch):
    unreachable, _ = _version_check(monkeypatch, None, info_error=RuntimeError('403 from the proxy'))
    unnamed, _ = _version_check(monkeypatch, '')

    message = 'Failed to obtain server version. Unable to check client-server compatibility.'
    assert unreachable == [message] and unnamed == [message]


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


def test_a_fixed_collection_and_a_per_call_one_open_stores_on_the_same_client():
    """A pipe that fixed its collection in config, and a call that names another, each get a store; one client serves both."""
    iglobal, driver, _, stubs = _begun()
    saved = {name: sys.modules.get(name) for name in stubs}
    sys.modules.update(stubs)
    try:
        iglobal._open_store('qdrant', {'collection': 'ROCKETRIDE', 'score': 0.7}, {})
        iglobal._open_store('qdrant', {'collection': 'invoices', 'score': 0.7}, {})
    finally:
        _restore(saved)

    assert [call.args[1]['collection'] for call in driver.Store.call_args_list] == ['ROCKETRIDE', 'invoices']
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
