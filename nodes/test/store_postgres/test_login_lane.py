# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The pgvector store reaches PostgreSQL through its connection, never its own config.

The node's service declares a ``postgres`` credential scoped by its
database, and holds no host, port, user or password. Each store the control
opens connects with ``self.server.db_connect(psycopg2.connect, database)``:
the egress proxy's login lane, the login the server resolved, and under
spawn the engine's token as the password, which the node never holds; then
``register_vector`` as before. The validator probes only when the node's
connection is bound to it. psycopg2 and pgvector are stood in, so no
database is needed.
"""

import importlib.util
import json
import os
import sys
import types
from unittest.mock import MagicMock

import pytest
import rocketlib
from rocketlib.config import CREDENTIAL_KEY, resolveConfig
from rocketlib.gateway import NodeServer

from .._login_lane import HEX, NODES_SRC, PORTS, TOKEN, bound, converted, gateway, login, service

#: The package the node's modules are loaded under.
PACKAGE = '_store_postgres_login_lane'

#: The service's logical type: store_postgres registers as "postgres".
LOGICAL_TYPE = 'postgres'


@pytest.fixture
def node(monkeypatch):
    """
    The node's modules loaded from source, psycopg2, pgvector and ``depends`` stood in for the test.

    Returns:
        ``(postgres, IGlobal, IValidator, psycopg2)``: the driver module, the two classes, and the psycopg2 stand-in.
    """
    psycopg2 = MagicMock(name='psycopg2')
    pgvector = MagicMock(name='pgvector')
    for name, module in (
        ('psycopg2', psycopg2),
        ('pgvector', pgvector),
        ('pgvector.psycopg2', pgvector.psycopg2),
        ('depends', MagicMock(name='depends')),
    ):
        monkeypatch.setitem(sys.modules, name, module)
    package = types.ModuleType(PACKAGE)
    package.__path__ = [str(NODES_SRC / 'store_postgres')]
    monkeypatch.setitem(sys.modules, PACKAGE, package)
    loaded = {}
    for name in ('IValidator', 'postgres', 'IGlobal'):
        spec = importlib.util.spec_from_file_location(f'{PACKAGE}.{name}', NODES_SRC / 'store_postgres' / f'{name}.py')
        module = importlib.util.module_from_spec(spec)
        monkeypatch.setitem(sys.modules, spec.name, module)
        spec.loader.exec_module(module)
        loaded[name] = module
    return loaded['postgres'], loaded['IGlobal'].IGlobal, loaded['IValidator'], psycopg2


def _settings(**config):
    """A call's settings, resolved through the engine's schema."""
    return resolveConfig(
        rocketlib.getServiceSchema(LOGICAL_TYPE), {'collection': 'docs', 'database': 'sales', **config}
    )


# =============================================================================
# The declaration
# =============================================================================


def test_the_service_declares_a_postgres_credential_scoped_by_its_database():
    assert service('store_postgres')['credentials'] == {'type': 'postgres', 'scopes': ['write', {'field': 'database'}]}


def test_the_node_holds_no_host_port_user_or_password():
    definition = service('store_postgres')
    names = [entry if isinstance(entry, str) else entry.get('base', '') for entry in definition['properties']]

    assert 'postgres.database' in names
    assert not [
        key
        for key in [*definition['propertyDefinitions'], *names]
        if key.split('.')[-1] in ('host', 'port', 'user', 'password')
    ]
    assert not [line for line in definition['tile'] if 'host' in line or 'port' in line]
    assert {'host', 'port', 'user', 'password'} <= set(definition['legacy']['dropped'])


def test_the_test_connection_allows_the_write_tier_and_the_default_database():
    connection = service('store_postgres')['test']['connection']

    assert {'write', 'postgres'} <= set(connection['fields']['scopes'])
    assert list(connection['secretFields']) == ['password']


# =============================================================================
# The converter
# =============================================================================


def test_a_current_config_loses_its_login_with_one_warning_and_keeps_the_rest():
    stored = {'host': 'h', 'port': 5433, 'user': 'u', 'password': 'pw-REAL', 'database': 'sales', 'collection': 'docs'}
    result = converted('store_postgres', 'services.json', LOGICAL_TYPE, stored)

    assert result.ok and result.touched
    assert result.pipeline['components'][0]['config'] == {'database': 'sales', 'collection': 'docs'}
    (warning,) = result.warnings
    assert all(name in warning['message'] for name in ('host', 'port', 'user', 'password'))


def test_an_old_profile_config_converts_without_its_login():
    stored = {
        'profile': 'local',
        'local': {'host': 'h', 'port': 5432, 'user': 'u', 'password': 'pw-REAL', 'collection': 'docs', 'score': 0.8},
    }
    result = converted('store_postgres', 'services.json', LOGICAL_TYPE, stored)

    assert result.ok and result.touched
    config = result.pipeline['components'][0]['config']
    assert not {'host', 'port', 'user', 'password', 'profile', 'local'} & set(config)
    assert config['collection'] == 'docs' and config['score'] == 0.8
    assert 'pw-REAL' not in json.dumps(result.pipeline)


def test_the_local_profiles_score_is_one_the_score_field_takes():
    # The profile kept results from 0.5 up, which the enum has no value for; 0.6 keeps the possibly related ones
    enum = [
        value
        for value, _ in service('core', 'services.common.vector.json')['propertyDefinitions']['vector.score']['enum']
    ]

    assert service('store_postgres')['legacy']['profiles']['local']['score'] == 0.6
    assert 0.6 in enum and 0.5 not in enum


def test_an_old_pipe_in_the_local_profile_shape_takes_the_profiles_values_and_converts():
    """A pipe saved with only ``profile: local`` ran on that profile's values: they convert, the login dropped."""
    stored = {
        'profile': 'local',
        'local': {'host': 'db.example.com', 'user': 'app', 'password': 'pw-REAL'},
        'parameters': {},
    }
    result = converted('store_postgres', 'services.json', LOGICAL_TYPE, stored)

    assert result.ok and result.touched and not result.errors
    config = result.pipeline['components'][0]['config']
    # Where the profile's values differ from today's defaults the old run used them, so they are written
    assert (config['database'], config['score']) == ('rocketride', 0.6)
    assert not {'host', 'port', 'user', 'password', 'profile', 'local', 'mode'} & set(config)
    assert 'pw-REAL' not in json.dumps(result.pipeline)


# =============================================================================
# The store, on the login lane
# =============================================================================


def test_a_store_connects_through_db_connect_then_registers_the_vector_type(node):
    postgres, _, _, psycopg2 = node
    server = MagicMock(name='server')

    store = postgres.Store(LOGICAL_TYPE, _settings(), {}, server)

    server.db_connect.assert_called_once_with(psycopg2.connect, 'sales')
    assert store.client is server.db_connect.return_value
    assert store.client.autocommit is True
    postgres.register_vector.assert_called_once_with(store.client)
    # Nothing of the login is the node's
    assert store.database == 'sales'
    assert not [name for name in ('host', 'port', 'user', 'password') if hasattr(store, name)]


class _ProgrammingError(Exception):
    """psycopg2.ProgrammingError, a real exception class for the stand-in driver."""


def test_a_database_without_pgvector_is_named_with_the_fix_and_its_connection_closed(node):
    postgres, _, _, psycopg2 = node
    psycopg2.ProgrammingError = _ProgrammingError
    postgres.register_vector.side_effect = _ProgrammingError('vector type not found in the database')
    server = MagicMock(name='server')

    with pytest.raises(RuntimeError) as refused:
        postgres.Store(LOGICAL_TYPE, _settings(), {}, server)

    message = str(refused.value)
    assert "'sales'" in message and 'CREATE EXTENSION vector' in message and 'Agent Connections' in message
    server.db_connect.return_value.close.assert_called_once_with()


def test_another_driver_error_at_registration_is_raised_as_it_is(node):
    postgres, _, _, psycopg2 = node
    psycopg2.ProgrammingError = _ProgrammingError
    postgres.register_vector.side_effect = _ProgrammingError('permission denied for table pg_type')

    with pytest.raises(_ProgrammingError, match='permission denied'):
        postgres.Store(LOGICAL_TYPE, _settings(), {}, MagicMock(name='server'))


def test_through_the_real_gateway_psycopg2_gets_the_login_and_under_spawn_the_token(node):
    postgres, _, _, psycopg2 = node
    with gateway():
        postgres.Store(LOGICAL_TYPE, _settings(), {}, NodeServer(login()))

    psycopg2.connect.assert_called_once_with(
        host='127.0.0.1',
        port=PORTS['postgres'],
        user=f'postgres/{HEX}~db_1~write',
        dbname='sales',
        # Every libpq parameter the environment could set to change the target or the login, given explicitly
        hostaddr='127.0.0.1',
        sslmode='disable',
        gssencmode='disable',
        options='',
        passfile=os.devnull,
        password=TOKEN,
    )


def test_under_docker_psycopg2_gets_no_password(node):
    postgres, _, _, psycopg2 = node
    with gateway('docker'):
        postgres.Store(LOGICAL_TYPE, _settings(), {}, NodeServer(login()))

    assert 'password' not in psycopg2.connect.call_args.kwargs


def test_the_iglobal_opens_each_store_on_its_own_connection(node):
    _, IGlobal, _, psycopg2 = node
    iglobal = bound(IGlobal, LOGICAL_TYPE, {CREDENTIAL_KEY: login(), 'collection': 'docs', 'database': 'sales'})
    with gateway():
        store = iglobal._open_store(LOGICAL_TYPE, _settings(), {})

    assert store.server.account == login()
    assert psycopg2.connect.call_args.kwargs['user'] == f'postgres/{HEX}~db_1~write'
    assert psycopg2.connect.call_args.kwargs['password'] == TOKEN


def test_with_no_connection_chosen_the_store_is_refused(node):
    _, IGlobal, _, psycopg2 = node
    iglobal = bound(IGlobal, LOGICAL_TYPE, {'collection': 'docs'})
    with gateway():
        with pytest.raises(rocketlib.GatewayError, match='no credential'):
            iglobal._open_store(LOGICAL_TYPE, _settings(), {})

    psycopg2.connect.assert_not_called()


# =============================================================================
# The validator
# =============================================================================


def _validate(node, monkeypatch, conn_config):
    """Run the validator over ``conn_config``; return its warnings."""
    _, _, validator, _ = node
    warnings = []
    monkeypatch.setattr(validator, 'warning', warnings.append)
    with gateway():
        bound(validator.IValidator, LOGICAL_TYPE, conn_config).validateConfig()
    return warnings


def test_a_save_with_no_connection_checks_the_table_and_probes_nothing(node, monkeypatch):
    _, _, _, psycopg2 = node

    assert _validate(node, monkeypatch, {'collection': 'docs'}) == []
    psycopg2.connect.assert_not_called()


def test_a_bad_table_name_is_reported_and_nothing_is_probed(node, monkeypatch):
    _, _, _, psycopg2 = node

    warnings = _validate(node, monkeypatch, {CREDENTIAL_KEY: login(), 'collection': 'bad name'})

    assert len(warnings) == 1 and warnings[0].startswith('Table name must be')
    psycopg2.connect.assert_not_called()


def test_with_the_connection_bound_the_probe_logs_in_through_the_lane(node, monkeypatch):
    _, _, _, psycopg2 = node

    assert _validate(node, monkeypatch, {CREDENTIAL_KEY: login(), 'collection': 'docs', 'database': 'sales'}) == []
    kwargs = psycopg2.connect.call_args.kwargs
    assert (kwargs['dbname'], kwargs['connect_timeout'], kwargs['password']) == ('sales', 3, TOKEN)
    cursor = psycopg2.connect.return_value.cursor.return_value.__enter__.return_value
    assert [call.args[0] for call in cursor.execute.call_args_list] == ['SELECT 1', 'SELECT NULL::vector']
    psycopg2.connect.return_value.close.assert_called_once_with()
