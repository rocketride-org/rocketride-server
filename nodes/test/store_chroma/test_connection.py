# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The Chroma node reaches its server through its connection, never through its own config.

The node's service declares a ``chroma`` credential whose scopes are the
node's tenant and database, so both are configuration, the collection stays a
per-call parameter, and the node holds no host, port, TLS switch or key.
``IGlobal`` opens one client per control, from ``self.server.credential()``,
when its first store opens; every store after it shares the client, and
``endGlobal`` closes it.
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

    assert service['credentials'] == {'type': 'chroma', 'scopes': [{'field': 'tenant'}, {'field': 'database'}]}


def test_the_tenant_and_database_are_configuration_and_the_collection_a_parameter():
    service = _service()
    definitions = service['propertyDefinitions']

    # A scope field cannot change per call: the tenant and database are plain references, no parameters
    assert service['properties'][:2] == ['chroma.tenant', 'chroma.database']
    for name, default in (('chroma.tenant', 'default_tenant'), ('chroma.database', 'default_database')):
        assert definitions[name]['default'] == default
        assert not definitions[name].get('param')
    # The collection is no scope (Chroma names it by id), so a call may still choose it
    assert {'base': 'vector.collection', 'param': True, 'tool': False} in service['properties']


def test_the_node_holds_no_server_tls_switch_or_key():
    service = _service()
    form = json.dumps([service['properties'], service['propertyDefinitions']])

    for name in ('host', 'port', 'apikey', 'ssl', 'profile', 'ROCKETRIDE_CHROMA_APIKEY'):
        assert not re.search(rf'\b{name}\b', form), name


def test_an_old_config_loses_the_server_and_key_it_carried_and_names_where_it_went():
    """A pipe written before the connection existed converts: its server is named, its key dropped, nothing refused."""
    legacy = _service()['legacy']

    assert {'host', 'port', 'apikey', 'ssl'} <= set(legacy['dropped'])
    assert not {'tenant', 'database', 'collection'} & set(legacy['dropped'])
    # The last two name the variable the key may have come from (entry 4), by the server: never by the key
    assert [rule['key'] for rule in legacy['warn']] == ['profile', 'host', 'port', 'ssl', 'host', 'profile']
    assert all('apikey' not in rule['key'] for rule in legacy['warn'])
    assert 'refuse' not in legacy
    assert set(legacy['profiles']) == {'local', 'cloud'}


def test_the_test_connection_lists_the_tenant_and_database_the_test_node_names():
    connection = _service()['test']['connection']

    # The local test Chroma takes no token, so the connection holds no secret
    assert connection['fields']['url'] == 'http://localhost:8000'
    assert {'default_tenant', 'default_database'} <= set(connection['fields']['scopes'])
    assert 'secretFields' not in connection


def test_the_node_source_reads_no_key_no_server_and_no_environment():
    """No config, environment or file read of a key or a server anywhere in the node's code."""
    source = '\n'.join(path.read_text(encoding='utf-8') for path in sorted(NODE.glob('*.py')))

    for read in (
        r"""\[\s*['"](apikey|token|password|host|port|ssl)['"]\s*\]""",
        r"""\.get\(\s*['"](apikey|token|password|host|port|ssl)['"]""",
        r'os\.environ|getenv|ROCKETRIDE_CHROMA',
        r'\bopen\(',
    ):
        assert not re.search(read, source), read
    assert not (NODE / 'mode.py').exists()


def test_the_sdk_is_pinned_to_the_version_the_type_allows():
    """The type's allow list and the client's session swap are written for chromadb-client 1.5.9."""
    lines = [line.strip() for line in (NODE / 'requirements.txt').read_text(encoding='utf-8').splitlines()]

    assert 'chromadb-client==1.5.9' in lines


# =============================================================================
# The client
# =============================================================================


class _StoreGlobalBase:
    """The store base as the node's IGlobal uses it: the hook it extends."""

    ended = 0

    def endGlobal(self):
        self.ended += 1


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

    iglobal = object.__new__(module.IGlobal)
    # ``server`` is a property of the engine's base class; the stand-in base has none
    iglobal.server = MagicMock()
    iglobal.server.credential.return_value = types.SimpleNamespace(url='http://127.0.0.1:7480/h/chroma', key='label')
    return iglobal, stubs


def _open(iglobal, stubs, config):
    """Open one store, as ``store_for`` does, with the stubs in place for the lazy imports."""
    saved = {name: sys.modules.get(name) for name in stubs}
    sys.modules.update(stubs)
    try:
        return iglobal._open_store('chroma', config, {'bag': 1})
    finally:
        _restore(saved)


def test_no_client_is_opened_before_a_store_is():
    iglobal, _ = _load()

    assert iglobal.client is None
    iglobal.server.credential.assert_not_called()


def test_the_first_store_opens_the_controls_client_on_its_connection_and_the_rest_share_it():
    iglobal, stubs = _load()
    connect = stubs[f'{PACKAGE}.client'].connect
    Store = stubs[f'{PACKAGE}.chroma'].Store

    first = _open(iglobal, stubs, {'tenant': 't1', 'database': 'db1', 'collection': 'docs', 'score': 0.5})
    _open(iglobal, stubs, {'tenant': 't1', 'database': 'db1', 'collection': 'notes', 'score': 0.7})

    # One client, opened on the node's connection for its tenant and database
    connect.assert_called_once_with(iglobal.server.credential.return_value, 't1', 'db1')
    assert iglobal.client is connect.return_value
    # Every store is the driver's, on that one client
    assert first is Store.return_value
    assert [call.args[3] for call in Store.call_args_list] == [iglobal.client, iglobal.client]
    assert [call.args[2] for call in Store.call_args_list] == [{'bag': 1}, {'bag': 1}]


def test_a_client_that_did_not_open_is_opened_again_by_the_next_store():
    """Opening is a call's failure, as it was: the next call tries again rather than finding no client."""
    iglobal, stubs = _load()
    connect = stubs[f'{PACKAGE}.client'].connect
    connect.side_effect = [Exception('Failed to connect to Chroma'), MagicMock(name='client')]
    config = {'tenant': 't1', 'database': 'db1', 'collection': 'docs', 'score': 0.5}

    try:
        _open(iglobal, stubs, config)
    except Exception as error:
        assert 'Failed to connect to Chroma' in str(error)
    else:
        raise AssertionError('the failed open was swallowed')
    assert iglobal.client is None

    _open(iglobal, stubs, config)
    assert connect.call_count == 2 and iglobal.client is not None


def test_end_global_closes_the_client_once_and_survives_one_that_will_not_close():
    iglobal, stubs = _load()
    _open(iglobal, stubs, {'tenant': 't1', 'database': 'db1', 'collection': 'docs', 'score': 0.5})
    client = iglobal.client
    client.close.side_effect = RuntimeError('already closed')

    iglobal.endGlobal()
    iglobal.endGlobal()

    assert iglobal.ended == 2 and iglobal.client is None
    client.close.assert_called_once_with()
