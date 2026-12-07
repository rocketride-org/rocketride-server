# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The Qdrant node reaches its server through its connection, never through its own config.

The node's service declares a ``qdrant`` credential whose scope is the
collection, chosen per call (``perCall``): the collection is a parameter, as
before the connection existed, the node is granted every collection its
connection lists, and it holds no host, port or API key. Each request fetches
the credential in the instance, builds its own vendor client and store and
keeps them in the binding's store (test_request_connection.py); the control
keeps only collection facts and fetches nothing. The server's version is
checked once per connection, inside a request, and only warns.
"""

import importlib.util
import json
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock

import pytest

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


def _load_iglobal():
    """
    Load the node's IGlobal with the store base and rocketlib stood in, and its connection module real.

    Returns:
        ``(module, stubs)``: the IGlobal module, and the stubs to put back while its lazy imports run.
    """
    store_base = types.ModuleType('ai.common.store')
    store_base.StoreGlobalBase = _StoreGlobalBase
    # The node's warnings land in rocketlib.warned
    rocketlib = types.ModuleType('rocketlib')
    rocketlib.warned = []
    rocketlib.warning = rocketlib.warned.append
    package = types.ModuleType(PACKAGE)
    package.__path__ = []
    stubs = {
        'rocketlib': rocketlib,
        'ai': MagicMock(),
        'ai.common': MagicMock(),
        'ai.common.store': store_base,
        PACKAGE: package,
    }

    # The stubs are in place only while the modules load (see _restore); sibling tests never meet them
    saved = {name: sys.modules.get(name) for name in (*stubs, f'{PACKAGE}.connection')}
    sys.modules.update(stubs)
    try:
        for name in ('connection', 'IGlobal'):
            spec = importlib.util.spec_from_file_location(f'{PACKAGE}.{name}', str(NODE / f'{name}.py'))
            module = importlib.util.module_from_spec(spec)
            sys.modules[f'{PACKAGE}.{name}'] = module
            spec.loader.exec_module(module)
    finally:
        _restore(saved)
    return module, stubs


def _restore(saved: dict) -> None:
    for name, module in saved.items():
        if module is None:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = module


class _RefusingServer:
    """A server whose every credential call fails the test: the control must fetch nothing."""

    def credentials(self, *args, **kwargs):
        raise AssertionError('the control fetched a credential')

    credentials_async = credentials

    def credential(self, *args, **kwargs):
        raise AssertionError('the control asked for the proxy credential')


def _begun():
    """An IGlobal past ``beginGlobal``: ``(iglobal, module)``."""
    module, _ = _load_iglobal()
    iglobal = object.__new__(module.IGlobal)
    # ``server`` is a property of the engine's base class; the stand-in base has none
    iglobal.server = _RefusingServer()
    iglobal.beginGlobal()
    return iglobal, module


# =============================================================================
# The declaration
# =============================================================================


def test_the_service_declares_a_qdrant_credential_scoped_by_its_collection_per_call():
    service = _service()

    # Per call: the grant is the connection's whole list, and the node keeps each request to it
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
# The control: collection facts, nothing credentialed
# =============================================================================


def test_begin_global_fetches_nothing_and_starts_an_empty_facts_cache():
    iglobal, module = _begun()

    assert iglobal.began == 1
    assert iglobal.facts is not None and iglobal.facts.get(('fake-qdrant', 'docs')) is None
    # No client, no store, no credential on the control
    for name in ('client', 'creds', 'credential', 'store'):
        assert getattr(iglobal, name, None) is None
    assert not hasattr(module, 'EgressAuth')


def test_the_control_never_opens_a_store_itself():
    iglobal, module = _begun()

    with pytest.raises(Exception, match='opened per request'):
        iglobal._open_store('qdrant', {'collection': 'docs', 'score': 0.7}, {})


def test_end_global_drops_the_facts():
    iglobal, _ = _begun()

    iglobal.endGlobal()

    assert iglobal.ended == 1 and iglobal.facts is None


def test_no_node_source_builds_a_client_through_the_proxy():
    """The proxy path is gone: no EgressAuth, no proxy credential, no proxy verify, no proxy refusal mapping."""
    for path in sorted(NODE.glob('*.py')):
        source = path.read_text(encoding='utf-8')
        for gone in ('EgressAuth', 'server.credential(', 'ai.egress', 'trust_env', 'GatewayError'):
            assert gone not in source, f'{path.name} still names {gone}'


# =============================================================================
# The version check
# =============================================================================


def _version_check(monkeypatch, server_version, client_version='1.17.1', compatible=True, info_error=None):
    """Run the node's version check on a stand-in client; returns the warnings it gave."""
    module, stubs = _load_iglobal()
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
        module.warn_if_incompatible(client)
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
    unreachable, _ = _version_check(monkeypatch, None, info_error=RuntimeError('connection refused'))
    unnamed, _ = _version_check(monkeypatch, '')

    message = 'Failed to obtain server version. Unable to check client-server compatibility.'
    assert unreachable == [message] and unnamed == [message]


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
