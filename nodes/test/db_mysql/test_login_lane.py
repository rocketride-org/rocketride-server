# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The MySQL node and its MariaDB entry reach their database through their connection, never their own config.

``db_mysql`` declares a ``mysql`` credential and ``db_mariadb`` (the same
package, ``services.mariadb.json``, as Supabase rides on db_postgres) a
``mariadb`` one, each scoped by the node's database; neither holds a host,
user or password. The one IGlobal opens its engine on the egress proxy's
login lane with the dialect its connection's listener greets as:
``mysql+pymysql`` for a MySQL connection, ``mariadb+pymysql`` for a MariaDB
one. No password is in the URL; under spawn the engine's token is added as
each connection opens, and only there. With no connection it is refused (D4).
"""

import json

import pytest
from rocketlib.config import CREDENTIAL_KEY

from ai.common.database import NO_CONNECTION
from ai.egress.label import NO_BINDING

from .._login_lane import (
    BINDING,
    HEX,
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
PACKAGE = '_db_mysql_login_lane'

#: The node's two entries: (services file, provider, credential type).
ENTRIES = [('services.json', 'db_mysql', 'mysql'), ('services.mariadb.json', 'db_mariadb', 'mariadb')]


@pytest.fixture(scope='module')
def IGlobal():
    """The node's IGlobal, loaded from source with ``depends`` stood in."""
    return load_module('db_mysql', 'IGlobal', PACKAGE).IGlobal


def _on(IGlobal, conn_config):
    """
    The IGlobal of a control whose config is ``conn_config``.

    Resolved through the engine's db_mysql schema for both entries: db_mariadb
    declares the same fields (see the declaration tests), and what tells the
    two apart at run time is the connection's protocol.
    """
    return bound(IGlobal, 'db_mysql', conn_config)


# =============================================================================
# The declaration
# =============================================================================


@pytest.mark.parametrize('file, provider, kind', ENTRIES)
def test_each_entry_declares_its_credential_scoped_by_its_database(file, provider, kind):
    assert service('db_mysql', file)['credentials'] == {'type': kind, 'scopes': ['write', {'field': 'database'}]}


@pytest.mark.parametrize('file, provider, kind', ENTRIES)
def test_each_entry_holds_no_host_port_user_or_password(file, provider, kind):
    definition = service('db_mysql', file)
    keys = [*definition['propertyDefinitions'], *definition['properties']]

    assert 'mysql.database' in definition['properties']
    assert not [key for key in keys if key.split('.')[-1] in ('host', 'port', 'user', 'password')]
    assert 'secret' not in json.dumps(definition['propertyDefinitions'])


def test_mysql_drops_the_old_login_fields_when_a_pipe_converts():
    assert {'host', 'port', 'user', 'password'} <= set(service('db_mysql')['legacy']['dropped'])


def test_mariadb_is_the_mysql_node_under_its_own_entry():
    mysql, mariadb = service('db_mysql'), service('db_mysql', 'services.mariadb.json')

    # Its own protocol and prefix, the MySQL package, icon and fields
    assert (mariadb['protocol'], mariadb['prefix'], mariadb['title']) == ('db_mariadb://', 'mariadb', 'MariaDB')
    assert mariadb['path'] == mysql['path'] == 'nodes.db_mysql'
    assert mariadb['icon'] == mysql['icon'] == 'mysql.svg'
    assert mariadb['properties'] == mysql['properties']
    assert mariadb['propertyDefinitions'] == mysql['propertyDefinitions']
    for key in ('classType', 'capabilities', 'register', 'node', 'invoke', 'lanes'):
        assert mariadb[key] == mysql[key], key
    # No pipe was ever saved with it, so it has nothing to convert
    assert 'legacy' not in mariadb


# =============================================================================
# The converter
# =============================================================================


def test_a_current_config_loses_its_login_with_one_warning_and_keeps_the_rest():
    stored = {'host': 'db', 'user': 'root', 'password': 'pw-REAL', 'database': 'crm', 'table': 'leads'}
    result = converted('db_mysql', 'services.json', 'db_mysql', stored)

    assert result.ok and result.touched
    assert result.pipeline['components'][0]['config'] == {'database': 'crm', 'table': 'leads'}
    (warning,) = result.warnings
    assert all(name in warning['message'] for name in ('host', 'user', 'password'))
    assert 'pw-REAL' not in json.dumps(result.warnings)


def test_an_old_profile_config_converts_without_its_login():
    stored = {
        'profile': 'default',
        'default': {'host': 'localhost', 'user': 'root', 'password': 'pw-REAL', 'database': 'rocketride'},
    }
    result = converted('db_mysql', 'services.json', 'db_mysql', stored)

    assert result.ok and result.touched
    assert result.pipeline['components'][0]['config'] == {'database': 'rocketride'}


# =============================================================================
# The engine, on the login lane
# =============================================================================


@pytest.mark.parametrize('kind, driver', [('mysql', 'mysql+pymysql'), ('mariadb', 'mariadb+pymysql')])
def test_the_dialect_follows_the_connections_type(IGlobal, kind, driver):
    node = _on(IGlobal, {CREDENTIAL_KEY: login(kind), 'database': 'crm', 'table': 'leads'})
    with gateway():
        engine = node._open_engine(node._connection_params(node.config))

    assert engine.url.drivername == driver
    assert engine.url.username == f'{kind}/{HEX}~db_1~write'
    assert (engine.url.host, engine.url.port, engine.url.database) == ('127.0.0.1', PORTS[kind], 'crm')
    # No TLS parameter: the proxy's MySQL listeners never offer it on the loopback hop
    assert dict(engine.url.query) == {}
    assert engine.url.password is None
    assert TOKEN not in engine.url.render_as_string(hide_password=False)


@pytest.mark.parametrize('kind', ['mysql', 'mariadb'])
def test_under_spawn_the_token_is_the_password_of_each_connection(IGlobal, kind):
    node = _on(IGlobal, {CREDENTIAL_KEY: login(kind), 'database': 'crm'})
    with gateway('spawn'):
        engine = node._open_engine(node._connection_params(node.config))

    handed = handed_to_the_driver(engine)
    assert handed['password'] == TOKEN
    # Outside a request the login names the explicit none (R396)
    assert handed['user'] == f'{kind}/{HEX}~db_1~write/{NO_BINDING}' and handed['database'] == 'crm'

    # Inside one it names the request's binding
    with request_current():
        handed = handed_to_the_driver(engine)
    assert handed['password'] == TOKEN
    assert handed['user'] == f'{kind}/{HEX}~db_1~write/{BINDING}'


def test_under_docker_no_password_is_sent_and_the_user_names_the_binding_part(IGlobal):
    node = _on(IGlobal, {CREDENTIAL_KEY: login('mariadb'), 'database': 'crm'})
    with gateway('docker'):
        engine = node._open_engine(node._connection_params(node.config))

    # The engine's one listener names the binding and sends no password: the proxy knows the engine by its address
    assert len(engine.dialect.dispatch.do_connect) == 1
    handed = handed_to_the_driver(engine)
    assert 'password' not in handed and 'passwd' not in handed and TOKEN not in repr(handed)
    assert handed['user'] == f'mariadb/{HEX}~db_1~write/{NO_BINDING}'
    with request_current():
        handed = handed_to_the_driver(engine)
    assert 'password' not in handed and TOKEN not in repr(handed)
    assert handed['user'] == f'mariadb/{HEX}~db_1~write/{BINDING}'


@pytest.mark.parametrize('conn_config', [{}, {'database': 'crm'}])
def test_with_no_connection_chosen_the_node_is_refused_and_never_falls_back(IGlobal, conn_config):
    node = _on(IGlobal, conn_config)
    with gateway():
        with pytest.raises(RuntimeError) as raised:
            node.beginGlobal()

    assert str(raised.value) == NO_CONNECTION
    assert node.engine is None
