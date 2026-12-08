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
    # The node's own settings, the connection form's fields aside: those are the connection's
    connection = set(service['credentials']['properties'])
    own = {name: spec for name, spec in service['propertyDefinitions'].items() if name not in connection}
    form = json.dumps([service['properties'], own])

    for name in ('host', 'port', 'apikey', 'ssl', 'profile', 'ROCKETRIDE_CHROMA_APIKEY'):
        assert not re.search(rf'\b{name}\b', form), name
    # The connection's key is a secret of the connection, never a setting of the node
    assert service['propertyDefinitions']['chroma.apikey']['secret'] is True
    assert not connection & {name for name in service['properties'] if isinstance(name, str)}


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


def test_the_node_reads_its_key_and_server_from_the_connection_alone():
    """The key and the address come from the fetched connection: never from the node's config, the environment or a file."""
    source = '\n'.join(path.read_text(encoding='utf-8') for path in sorted(NODE.glob('*.py')))

    for read in (
        # the node's own config, which is where the key and the server used to live
        r"""config\s*\[\s*['"](apikey|token|password|host|port|ssl)['"]""",
        r"""config\.get\(\s*['"](apikey|token|password|host|port|ssl)['"]""",
        r'os\.environ|getenv|ROCKETRIDE_CHROMA',
        r'\bopen\(',
    ):
        assert not re.search(read, source), read
    # What it does read them from
    assert re.search(r'creds\.fields|fields\s*=\s*creds\.fields', source)
    assert not (NODE / 'mode.py').exists()


def test_the_sdk_is_pinned_to_the_version_the_type_allows():
    """The type's allow list and the client's session swap are written for chromadb-client 1.5.9."""
    lines = [line.strip() for line in (NODE / 'requirements.txt').read_text(encoding='utf-8').splitlines()]

    assert 'chromadb-client==1.5.9' in lines


# =============================================================================
# The client
# =============================================================================


class _StoreGlobalBase:
    """The store base as the node's IGlobal uses it: it fetches the caller's connection and builds one client."""

    CREDENTIAL_TYPE = ''
    began = ended = 0

    def beginGlobal(self):
        self.began += 1
        self.client = self._build_client(self.server.credentials(self.CREDENTIAL_TYPE))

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

    assert iglobal.server.fetches == [('chroma', ())]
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


def test_a_chroma_that_cannot_be_opened_fails_the_start():
    """Opening asks Chroma for its identity, tenant and database, so a failure is now the start's, not a call's."""
    iglobal, stubs = _load()
    stubs[f'{PACKAGE}.client'].connect.side_effect = Exception('Failed to connect to Chroma')

    try:
        _begin(iglobal, stubs)
    except Exception as error:
        assert 'Failed to connect to Chroma' in str(error)
    else:
        raise AssertionError('the failed open was swallowed')


def test_end_global_closes_the_client_once_and_survives_one_that_will_not_close():
    """The client the caller's control opened is closed when it ends, and a close that fails is let go."""
    iglobal, stubs = _load()
    _begin(iglobal, stubs)
    client = iglobal.client
    client.close.side_effect = RuntimeError('already closed')

    iglobal.endGlobal()
    iglobal.endGlobal()

    assert iglobal.ended == 2 and iglobal.client is None
    client.close.assert_called_once_with()
