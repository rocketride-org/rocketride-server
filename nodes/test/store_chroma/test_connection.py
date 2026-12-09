# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The Chroma node reaches its server through its connection, never through its own config.

The node's service declares a ``chroma`` credential whose scopes are the
node's tenant and database, so both are configuration, the collection stays a
per-call parameter, and the node holds no host, port, TLS switch or key.
``beginGlobal`` is served the caller's connection and builds ONE client from
it; every store that caller opens shares the client, and ``endGlobal`` closes
it.
"""

import importlib.util
import json
import re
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
        'properties': ['chroma.url', 'chroma.apikey', 'chroma.bearerToken', 'chroma.caCertificate', 'chroma.scopes'],
        'scopes': [{'field': 'tenant'}, {'field': 'database'}],
    }


def test_the_node_holds_no_server_tls_switch_or_key():
    service = _service()
    # The node's own settings, the connection form's fields aside: those are the connection's
    connection = set(service['credentials']['properties'])
    own = {name: spec for name, spec in service['propertyDefinitions'].items() if name not in connection}
    form = json.dumps([service['properties'], own])

    for name in ('host', 'port', 'apikey', 'ssl', 'profile', 'ROCKETRIDE_CHROMA_APIKEY'):
        assert not re.search(rf'\b{name}\b', form), name
    # The connection's key is a secret of the connection, never a setting of the node
    assert service['propertyDefinitions']['chroma.apikey']['secret'] is True
    assert not connection & {name for name in service['properties'] if isinstance(name, str)}


# =============================================================================
# The client
# =============================================================================


class _StoreGlobalBase:
    """The store base as the node's IGlobal uses it: it fetches the caller's connection and builds one client."""

    CREDENTIAL_TYPE = ''
    began = 0

    def beginGlobal(self):
        self.began += 1
        self.client = self._build_client(self.server.credentials(self.CREDENTIAL_TYPE))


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
    # run (see _begin); sibling tests in the process never meet them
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


def test_begin_global_builds_one_client_on_the_callers_connection():
    """The connection is fetched once and the client opened from it, for the node's tenant and database."""
    iglobal, stubs = _load()
    connect = stubs[f'{PACKAGE}.client'].connect

    _begin(iglobal, stubs)

    assert iglobal.server.fetches == [('chroma', ())]
    assert connect.call_count == 1
    served, tenant, database = connect.call_args.args
    assert served.fields['url'] == FIELDS['url']
    assert (tenant, database) == ('t1', 'db1')
    assert iglobal.client is connect.return_value
