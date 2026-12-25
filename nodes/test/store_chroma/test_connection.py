# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The Chroma node reaches its server through its connection, never through its own config.

The node's service declares a ``chroma`` credential that scopes the node's
tenant and database, both configuration; the collection stays a per-call
parameter, and the node holds no host, port, TLS switch or key.
``beginGlobal`` is served the caller's connection and builds ONE client from
it; every store that caller opens shares the client, and ``endGlobal`` closes
it.
"""

import importlib.util
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock

from ..framework.discovery import _parse_service_json

NODE = Path(__file__).parent.parent.parent / 'src' / 'nodes' / 'store_chroma'

#: A connection as the server serves it, by short field names.
FIELDS = {'url': 'https://chroma.example:8000', 'apikey': 'the-token'}

#: The package the node's modules are loaded under, so their relative imports resolve to the stubs.
PACKAGE = '_store_chroma_under_test'


def _service() -> dict:
    """The node's services.json, read as the node test framework reads it: its comments dropped, trailing ones too."""
    service = _parse_service_json(str(NODE / 'services.json'))
    assert service is not None, 'store_chroma/services.json does not parse'
    return service


# =============================================================================
# The declaration
# =============================================================================


def test_the_service_declares_a_chroma_credential_scoped_by_its_tenant_and_database():
    service = _service()

    assert {k: v for k, v in service['credentials'].items() if k not in ('label', 'description')} == {
        'type': 'chroma',
        'properties': ['chroma.url', 'chroma.apikey', 'chroma.bearerToken', 'chroma.caCertificate'],
        # chromadb puts both in its request paths (/tenants/<tenant>/databases/<database>): one segment each
        'scopes': [{'field': 'tenant', 'segment': True}, {'field': 'database', 'segment': True}],
    }


def test_the_tenant_and_database_are_configuration_and_the_collection_a_parameter():
    service = _service()
    definitions = service['propertyDefinitions']

    # The tenant and database are plain references, no parameters, and may be left empty: the node then
    # takes the one its connection allows
    assert service['properties'][:2] == ['chroma.tenant', 'chroma.database']
    for name in ('chroma.tenant', 'chroma.database'):
        assert 'default' not in definitions[name]
        assert not definitions[name].get('param')
    # The collection is no scope (Chroma names it by id), so a call may still choose it
    assert {'base': 'vector.collection', 'param': True, 'tool': False} in service['properties']


# =============================================================================
# The client
# =============================================================================


class _StoreGlobalBase:
    """The store base as the node's IGlobal uses it: it fetches the connection, keeps the scoped values, builds one client."""

    CREDENTIAL_TYPE = ''
    SCOPED_SETTINGS = ()
    began = ended = 0

    def beginGlobal(self):
        self.began += 1
        creds = self.server.credentials(self.CREDENTIAL_TYPE)
        self.scoped = {name: self.config[name] for name in self.SCOPED_SETTINGS}
        self.client = self._build_client(creds)

    def endGlobal(self):
        self.ended += 1
        client, self.client = self.client, None
        if client is not None:
            try:
                client.close()
            except Exception:
                # The base reports a client that will not close and lets it go
                pass


def _restore(saved: dict) -> None:
    for name, module in saved.items():
        if module is None:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = module


def _load():
    """
    Load the node's IGlobal with the store base, the driver and the client module stood in.

    Returns:
        ``(iglobal, stubs)``: an IGlobal on a credential the server resolved,
        and the stubs its lazy imports must find.
    """
    store_base = types.ModuleType('ai.common.store')
    store_base.StoreGlobalBase = _StoreGlobalBase
    package = types.ModuleType(PACKAGE)
    package.__path__ = []
    driver = types.ModuleType(f'{PACKAGE}.chroma')
    driver.Store = MagicMock(name='Store')
    client = types.ModuleType(f'{PACKAGE}.client')
    client.connect = MagicMock(name='connect')
    stubs = {
        'ai': MagicMock(),
        'ai.common': MagicMock(),
        'ai.common.store': store_base,
        PACKAGE: package,
        f'{PACKAGE}.chroma': driver,
        f'{PACKAGE}.client': client,
    }

    # The stubs are in place only while the module loads and its lazy imports
    # run (see _open); sibling tests in the process never meet them
    saved = {name: sys.modules.get(name) for name in stubs}
    sys.modules.update(stubs)
    try:
        spec = importlib.util.spec_from_file_location(f'{PACKAGE}.IGlobal', str(NODE / 'IGlobal.py'))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        _restore(saved)

    from rocketlib.testing.credentials import StandInServer

    iglobal = object.__new__(module.IGlobal)
    # ``server`` and ``config`` are properties of the engine's base class; the stand-in base has neither
    iglobal.server = StandInServer({'chroma': dict(FIELDS)})
    iglobal.config = {'tenant': 't1', 'database': 'db1'}
    return iglobal, stubs


def _begin(iglobal, stubs):
    """Start the caller's control, as the base does, with the stubs in place for the lazy imports."""
    saved = {name: sys.modules.get(name) for name in stubs}
    sys.modules.update(stubs)
    try:
        iglobal.beginGlobal()
    finally:
        _restore(saved)


def _open(iglobal, stubs, config):
    """Open one store, as ``store_for`` does, with the stubs in place for the lazy imports."""
    saved = {name: sys.modules.get(name) for name in stubs}
    sys.modules.update(stubs)
    try:
        return iglobal._open_store('chroma', config, {'bag': 1}, iglobal.client)
    finally:
        _restore(saved)


def test_begin_global_builds_one_client_on_the_callers_connection():
    """The connection is fetched once and the client opened from it, for the node's tenant and database."""
    iglobal, stubs = _load()
    connect = stubs[f'{PACKAGE}.client'].connect

    _begin(iglobal, stubs)

    assert iglobal.server.fetches == ['chroma']
    assert connect.call_count == 1
    served, tenant, database = connect.call_args.args
    assert served.fields['url'] == FIELDS['url']
    assert (tenant, database) == ('t1', 'db1')
    assert iglobal.client is connect.return_value


def test_every_store_of_that_caller_shares_the_one_client():
    """Two collections, one client: a store holds no client of its own."""
    iglobal, stubs = _load()
    connect = stubs[f'{PACKAGE}.client'].connect
    Store = stubs[f'{PACKAGE}.chroma'].Store
    _begin(iglobal, stubs)

    first = _open(iglobal, stubs, {'tenant': 't1', 'database': 'db1', 'collection': 'docs', 'score': 0.5})
    _open(iglobal, stubs, {'tenant': 't1', 'database': 'db1', 'collection': 'notes', 'score': 0.7})

    assert connect.call_count == 1
    assert first is Store.return_value
    assert [call.args[3] for call in Store.call_args_list] == [iglobal.client, iglobal.client]
    assert [call.args[2] for call in Store.call_args_list] == [{'bag': 1}, {'bag': 1}]
