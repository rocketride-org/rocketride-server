# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The PostgreSQL node (and its Supabase entry) reaches its database through its connection, never its own config.

Both entries declare a ``postgres`` credential scoped by the node's
database, and hold no host, user or password. With a login bound to
``self.server`` the IGlobal opens its engine on the egress proxy's login
lane: ``postgresql+psycopg2``, the login the server resolved, no password in
the URL, the engine's token added as each connection opens under spawn and
only there. With none it is refused, and never falls back to a config of its
own (D4). A pipe saved before connections existed converts: its host, port,
user and password are dropped.
"""

import json
import os

import pytest
from rocketlib.config import CREDENTIAL_KEY

from ai.common.database import NO_CONNECTION
from ai.egress.label import NO_BINDING

from .._login_lane import (
    BINDING,
    HEX,
    NODES_SRC,
    PORTS,
    TOKEN,
    bound,
    converted,
    gateway,
    handed_to_the_driver,
    load_module,
    login,
    request_current,
    service,
)

#: The package the node's modules are loaded under.
PACKAGE = '_db_postgres_login_lane'

#: The node's two entries: (services file, provider).
ENTRIES = [('services.json', 'db_postgres'), ('services.supabase.json', 'db_supabase')]


@pytest.fixture(scope='module')
def IGlobal():
    """The node's IGlobal, loaded from source with ``depends`` stood in."""
    return load_module('db_postgres', 'IGlobal', PACKAGE).IGlobal


def _on(IGlobal, conn_config):
    """The IGlobal of a control whose config is ``conn_config``, resolved through the engine's db_postgres schema."""
    return bound(IGlobal, 'db_postgres', conn_config)


# =============================================================================
# The declaration
# =============================================================================


@pytest.mark.parametrize('file, provider', ENTRIES)
def test_each_entry_declares_a_postgres_credential_scoped_by_its_database(file, provider):
    assert service('db_postgres', file)['credentials'] == {
        'type': 'postgres',
        'scopes': ['write', {'field': 'database'}],
    }


@pytest.mark.parametrize('file, provider', ENTRIES)
def test_each_entry_holds_no_host_port_user_or_password(file, provider):
    definition = service('db_postgres', file)
    keys = [*definition['propertyDefinitions'], *definition['properties']]

    assert 'postgresdb.database' in definition['properties']
    assert not [key for key in keys if key.split('.')[-1] in ('host', 'port', 'user', 'password')]
    assert 'secret' not in json.dumps(definition['propertyDefinitions'])


@pytest.mark.parametrize('file, provider', ENTRIES)
def test_each_entry_drops_the_old_login_fields_when_a_pipe_converts(file, provider):
    assert {'host', 'port', 'user', 'password'} <= set(service('db_postgres', file)['legacy']['dropped'])


def test_both_entries_ride_on_the_one_implementation():
    assert (
        service('db_postgres')['path']
        == service('db_postgres', 'services.supabase.json')['path']
        == 'nodes.db_postgres'
    )


def test_the_example_pipe_holds_no_login_and_a_literal_database():
    pipe = json.loads((NODES_SRC / 'db_postgres' / 'example.pipe').read_text())
    (component,) = [c for c in pipe['components'] if c['provider'] == 'db_postgres']

    assert not {'host', 'port', 'user', 'password', 'profile', 'default'} & set(component['config'])
    # A scope field is a literal of the .pipe, never ${...} (rule 6)
    assert component['config']['database'] == 'postgres'


# =============================================================================
# The converter
# =============================================================================


@pytest.mark.parametrize('file, provider', ENTRIES)
def test_a_current_config_loses_its_login_with_one_warning_and_keeps_the_rest(file, provider):
    stored = {
        'host': 'db.example.com:5433',
        'user': 'app',
        'password': 'pw-REAL',
        'database': 'sales',
        'table': 'orders',
        'allow_execute': True,
    }
    result = converted('db_postgres', file, provider, stored)

    assert result.ok and result.touched
    assert result.pipeline['components'][0]['config'] == {'database': 'sales', 'table': 'orders', 'allow_execute': True}
    (warning,) = result.warnings
    assert warning['id'] == 'db_1' and all(name in warning['message'] for name in ('host', 'user', 'password'))
    assert 'pw-REAL' not in json.dumps(result.warnings)


def test_an_old_profile_config_converts_without_its_login():
    stored = {
        'profile': 'default',
        'default': {'host': 'h', 'user': 'u', 'password': 'pw-REAL', 'database': 'sales', 'table': 'orders'},
        'parameters': {},
    }
    result = converted('db_postgres', 'services.json', 'db_postgres', stored)

    assert result.ok and result.touched
    config = result.pipeline['components'][0]['config']
    assert config == {'database': 'sales', 'table': 'orders'}
    assert 'pw-REAL' not in json.dumps(result.pipeline)


# =============================================================================
# The engine, on the login lane
# =============================================================================


def test_a_login_opens_the_engine_on_the_lane_for_the_nodes_database(IGlobal):
    node = _on(IGlobal, {CREDENTIAL_KEY: login(), 'database': 'sales', 'table': 'orders'})
    with gateway():
        engine = node._open_engine(node._connection_params(node.config))

    assert engine.url.drivername == 'postgresql+psycopg2'
    assert engine.url.username == f'postgres/{HEX}~db_1~write'
    assert (engine.url.host, engine.url.port, engine.url.database) == ('127.0.0.1', PORTS['postgres'], 'sales')
    assert dict(engine.url.query) == {
        'hostaddr': '127.0.0.1',
        'sslmode': 'disable',
        'gssencmode': 'disable',
        'options': '',
        'passfile': os.devnull,
    }
    # No password in the URL, ever
    assert engine.url.password is None
    assert TOKEN not in engine.url.render_as_string(hide_password=False)


def test_under_spawn_the_token_is_the_password_of_each_connection(IGlobal):
    node = _on(IGlobal, {CREDENTIAL_KEY: login(), 'database': 'sales'})
    with gateway('spawn'):
        engine = node._open_engine(node._connection_params(node.config))

    handed = handed_to_the_driver(engine)
    assert handed['password'] == TOKEN
    # Outside a request the login names the explicit none (R396)
    assert handed['user'] == f'postgres/{HEX}~db_1~write/{NO_BINDING}' and handed['dbname'] == 'sales'

    # Inside one it names the request's binding
    with request_current():
        handed = handed_to_the_driver(engine)
    assert handed['password'] == TOKEN
    assert handed['user'] == f'postgres/{HEX}~db_1~write/{BINDING}'


def test_under_docker_no_password_is_sent_and_the_user_names_the_binding_part(IGlobal):
    node = _on(IGlobal, {CREDENTIAL_KEY: login(), 'database': 'sales'})
    with gateway('docker'):
        engine = node._open_engine(node._connection_params(node.config))

    # The engine's one listener names the binding and sends no password: the proxy knows the engine by its address
    assert len(engine.dialect.dispatch.do_connect) == 1
    handed = handed_to_the_driver(engine)
    assert 'password' not in handed and TOKEN not in repr(handed)
    assert handed['user'] == f'postgres/{HEX}~db_1~write/{NO_BINDING}'
    with request_current():
        handed = handed_to_the_driver(engine)
    assert 'password' not in handed and TOKEN not in repr(handed)
    assert handed['user'] == f'postgres/{HEX}~db_1~write/{BINDING}'


@pytest.mark.parametrize('conn_config', [{}, {'database': 'sales'}, None])
def test_with_no_connection_chosen_the_node_is_refused_and_never_falls_back(IGlobal, conn_config):
    node = _on(IGlobal, conn_config)
    with gateway():
        with pytest.raises(RuntimeError) as raised:
            node.beginGlobal()

    assert str(raised.value) == NO_CONNECTION
    assert node.engine is None
