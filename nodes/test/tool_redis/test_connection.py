# MIT License
# Copyright (c) 2026 Aparavi Software AG

"""Redis signing in with a Redis connection: ``authMode`` "connection" runs on the host and login the server holds.

Such a node asks the server for its ``redis`` connection when the control starts, holds the connection's fields on
the IGlobal instance until it ends, and builds its pool from the connection's host, port, username, password and TLS
switch, through the same checks and hosted-engine host policy as its own host; the key prefix, database, write gate,
timeouts and limits stay the node's. A stored configuration with no ``authMode`` (or "settings"), an empty password
included (a server with no authentication), asks for no connection and runs exactly as before. The config resolves
through the engine's schema; the server is rocketlib's ``StandInServer`` and the pool is recorded rather than built
(or built without connecting), so nothing reaches a network.
"""

import importlib
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from redis.exceptions import AuthenticationError
from rocketlib.testing.credentials import CredentialRefused, StandInServer
from nodes.tool_redis.IGlobal import IGlobal
from nodes.tool_redis.IValidator import IValidator
from nodes.tool_redis.redis_client import RedisNodeError

global_module = importlib.import_module('nodes.tool_redis.IGlobal')
validator_module = importlib.import_module('nodes.tool_redis.IValidator')
SERVICE = Path(__file__).parents[2] / 'src' / 'nodes' / 'tool_redis' / 'services.json'

#: The password every connection in these tests holds: no error may name it
SECRET = 'redis-connection-password-not-for-the-message'

#: The node's own password, where a test sets one: no error may name it either
OWN_SECRET = 'redis-own-password-not-for-the-message'

#: A Redis connection elsewhere, over TLS, with an ACL user and a password
CONNECTION = {'host': 'redis.example.com', 'port': 6380, 'username': 'app', 'password': SECRET, 'use_tls': True}

#: Signing in with the connection
ON_CONNECTION = {'authMode': 'connection'}


def _services() -> dict:
    """The node's services.json, without its // comment lines."""
    text = SERVICE.read_text(encoding='utf-8')
    return json.loads('\n'.join(line for line in text.splitlines() if not line.lstrip().startswith('//')))


def _serve(monkeypatch, grants=None) -> StandInServer:
    """Give the node's IGlobal a server that serves ``grants`` (the Redis connection by default)."""
    served = StandInServer({'redis': CONNECTION} if grants is None else grants)
    # ``server`` is a read-only property on the base: replaced on the class, which monkeypatch undoes
    monkeypatch.setattr(IGlobal, 'server', served, raising=False)
    return served


@pytest.fixture
def built(monkeypatch):
    """Every pool the node asks for, as the Settings it was built from; each client answers PING."""
    record: list = []

    def create_client(settings):
        record.append(settings)
        return MagicMock(), MagicMock()

    monkeypatch.setattr(global_module, 'create_client', create_client)
    return record


def _node(stored: dict) -> IGlobal:
    """The node's IGlobal on ``stored`` (the stored, path-addressed tree), resolved by the engine's schema."""
    node = IGlobal()
    node.glb = SimpleNamespace(connConfig=stored, logicalType='rocketride.tool_redis', id='redis_1')
    return node


def _refusal(stored: dict, kind=ValueError) -> Exception:
    """Start the node, which must refuse; the refusal, checked to name no secret value."""
    node = _node(stored)
    with pytest.raises(kind) as caught:
        node.beginGlobal()
    for secret in (SECRET, OWN_SECRET):
        assert secret not in str(caught.value) and secret not in repr(caught.value)
    assert node.client is None and node.pool is None and node.connection is None
    return caught.value


# ==== The service file ================================================================


def test_the_service_declares_a_redis_connection_for_the_connection_mode_only():
    services = _services()
    block = services['credentials']
    assert block['type'] == 'redis' and block['label'] == 'Redis' and block['description']
    assert block['when'] == {'authMode': ['connection']}
    assert block['properties'] == [
        'tool_redis_connection.host',
        'tool_redis_connection.port',
        'tool_redis_connection.username',
        'tool_redis_connection.password',
        'tool_redis_connection.use_tls',
    ]
    definitions = services['propertyDefinitions']
    assert definitions['tool_redis_connection.host']['required'] is True
    password = definitions['tool_redis_connection.password']
    assert password['secret'] is True and password['trim'] is False and 'required' not in password
    for name in ('host', 'port', 'username', 'use_tls'):
        assert 'secret' not in definitions[f'tool_redis_connection.{name}'], name
    # The mode is a root setting, the node's own settings by default; the node keeps every setting of its own
    mode = definitions['tool_redis.authMode']
    assert mode['default'] == 'settings' and [value for value, _title in mode['enum']] == ['settings', 'connection']
    assert services['properties'][0] == 'tool_redis.authMode'
    for own in ('host', 'port', 'username', 'password', 'use_tls', 'db', 'key_prefix', 'allow_writes'):
        assert f'tool_redis.{own}' in services['properties'], own


# ==== The connection mode ===============================================================


def test_a_node_signing_in_with_a_connection_asks_once_and_its_pool_gets_the_connections_values(monkeypatch, built):
    """Fails before the connection mode existed: no authMode setting, so the config does not resolve."""
    served = _serve(monkeypatch)
    node = _node({**ON_CONNECTION, 'db': 2, 'socket_timeout': 9, 'key_prefix': 'app:'})
    node.beginGlobal()
    assert served.fetches == [('redis', ())]
    settings = built[-1]
    assert (settings.host, settings.port, settings.username, settings.password, settings.use_tls) == (
        'redis.example.com',
        6380,
        'app',
        SECRET,
        True,
    )
    # The database, the timeouts and the namespace stay the node's
    assert (settings.db, settings.socket_timeout, node.key_prefix) == (2, 9, 'app:')
    # Held on the instance, never the class, and let go when the control ends
    assert node.__dict__['connection']['host'] == 'redis.example.com' and IGlobal.connection is None
    node.endGlobal()
    assert node.connection is None and node.client is None


def test_the_nodes_own_host_and_login_are_not_read_beside_a_connection(monkeypatch, built):
    served = _serve(monkeypatch, {'redis': {'host': 'redis.example.com'}})
    stored = {**ON_CONNECTION, 'host': 'own.example.com', 'port': 7000, 'username': 'me', 'use_tls': True}
    _node(stored).beginGlobal()
    assert served.fetches == [('redis', ())]
    settings = built[-1]
    # A field the connection leaves out keeps the node's default, never the node's own value
    assert (settings.host, settings.port, settings.username, settings.password, settings.use_tls) == (
        'redis.example.com',
        6379,
        None,
        None,
        False,
    )


def test_a_rediss_host_on_the_connection_uses_tls_and_its_own_port(monkeypatch, built):
    _serve(monkeypatch, {'redis': {'host': 'rediss://redis.example.com:6390', 'password': SECRET}})
    _node(ON_CONNECTION).beginGlobal()
    settings = built[-1]
    assert (settings.host, settings.port, settings.use_tls, settings.password) == (
        'redis.example.com',
        6390,
        True,
        SECRET,
    )


@pytest.mark.parametrize(
    ('tls', 'expected'), [('true', True), (1, True), ('1', True), ('false', False), (0, False), ('off', False)]
)
def test_a_connections_tls_flag_saved_as_a_string_or_a_number_is_read_as_a_flag(monkeypatch, built, tls, expected):
    """Failing first: a row an API or CLI client saved with "true" or 1 was refused as not a boolean."""
    _serve(monkeypatch, {'redis': {'host': 'redis.example.com', 'use_tls': tls}})
    _node(ON_CONNECTION).beginGlobal()
    assert built[-1].use_tls is expected


def test_a_connections_tls_flag_that_reads_as_neither_is_still_refused(monkeypatch, built):
    """An unreadable flag is never taken for off: the start is refused, and nothing is built."""
    _serve(monkeypatch, {'redis': {'host': 'redis.example.com', 'use_tls': 'maybe'}})
    with pytest.raises(ValueError, match='use_tls must be a boolean'):
        _node(ON_CONNECTION).beginGlobal()
    assert built == []


# ==== The node's own settings run as before ===============================================


@pytest.mark.parametrize('stored', [{}, {'authMode': 'settings'}], ids=['no-mode', 'settings'])
def test_a_server_with_no_password_asks_for_no_connection_and_runs_on_the_own_host(monkeypatch, built, stored):
    served = _serve(monkeypatch)
    node = _node(stored)
    node.beginGlobal()
    assert served.fetches == []
    settings = built[-1]
    assert (settings.host, settings.port, settings.password, settings.use_tls) == ('localhost', 6379, None, False)
    assert node.connection is None
    node.endGlobal()


@pytest.mark.parametrize('mode', [{}, {'authMode': 'settings'}], ids=['no-mode', 'settings'])
def test_a_node_with_its_own_password_asks_for_no_connection_and_uses_its_own_values(monkeypatch, built, mode):
    served = _serve(monkeypatch)
    stored = {**mode, 'host': 'own.example.com', 'port': 7000, 'username': 'me', 'password': OWN_SECRET}
    stored['use_tls'] = True
    _node(stored).beginGlobal()
    assert served.fetches == []
    settings = built[-1]
    assert (settings.host, settings.port, settings.username, settings.password, settings.use_tls) == (
        'own.example.com',
        7000,
        'me',
        OWN_SECRET,
        True,
    )


# ==== Refusals ==========================================================================


def test_a_refused_fetch_reaches_the_person_in_the_servers_words_and_no_client_is_built(monkeypatch, built):
    served = _serve(monkeypatch)
    served.refuse('redis', 'unavailable', 'no Redis connection is chosen for this node')
    refused = _refusal(ON_CONNECTION)
    message = str(refused)
    assert 'no Redis connection is chosen for this node' in message
    assert 'Settings > Agent Connections' in message
    assert not isinstance(refused, CredentialRefused)
    assert built == []


def test_no_connection_of_the_type_is_refused_in_the_servers_words(monkeypatch, built):
    _serve(monkeypatch, {})
    assert 'no connection of this type' in str(_refusal(ON_CONNECTION))
    assert built == []


@pytest.mark.parametrize('host', ['', '   ', None], ids=['empty', 'blank', 'absent'])
def test_a_connection_with_no_host_is_refused_rather_than_sent_to_localhost(monkeypatch, built, host):
    fields = {'password': SECRET} if host is None else {'host': host, 'password': SECRET}
    _serve(monkeypatch, {'redis': fields})
    assert "the Redis connection's host is empty" in str(_refusal(ON_CONNECTION))
    assert built == []


def test_an_own_password_beside_a_connection_is_refused_before_any_fetch(monkeypatch, built):
    served = _serve(monkeypatch)
    message = str(_refusal({**ON_CONNECTION, 'password': OWN_SECRET}))
    assert 'its own password must be empty' in message
    assert served.fetches == [] and built == []


# ==== The host policy on the connection's host ===========================================


@pytest.mark.parametrize('host', ['localhost', '127.0.0.1', 'redis.example.com'])
def test_a_password_goes_to_the_connections_host(monkeypatch, built, host):
    _serve(monkeypatch, {'redis': {'host': host, 'password': SECRET}})
    _node(ON_CONNECTION).beginGlobal()
    assert (built[-1].host, built[-1].password) == (host, SECRET)


@pytest.fixture
def hosted(monkeypatch):
    """A hosted engine whose DNS answers ``answers[host]``; the pool is built for real and never connects."""
    import redis

    monkeypatch.setattr(global_module, 'is_hosted', lambda: True)
    monkeypatch.setattr(global_module, 'is_shared_host', lambda: False)
    answers = {'redis.example.com': '8.8.8.8', 'redis.internal': '10.0.0.5'}
    lookups: list = []

    def getaddrinfo(host, port, *args, **kwargs):
        lookups.append(host)
        return [(0, 0, 0, '', (answers[host], port))]

    monkeypatch.setattr('socket.getaddrinfo', getaddrinfo)
    pools: list = []
    monkeypatch.setattr(redis, 'ConnectionPool', lambda **kwargs: pools.append(kwargs) or MagicMock())
    monkeypatch.setattr(redis, 'Redis', MagicMock())
    return SimpleNamespace(lookups=lookups, pools=pools)


def _own_or_connection(monkeypatch, source, values):
    """The stored config that puts ``values`` on the node's own settings, or on its Redis connection."""
    if source == 'connection':
        _serve(monkeypatch, {'redis': values})
        return dict(ON_CONNECTION)
    _serve(monkeypatch, {})
    return dict(values)


@pytest.mark.parametrize('source', ['own', 'connection'])
def test_the_host_policy_holds_for_the_connections_host_as_for_the_nodes_own(monkeypatch, hosted, source):
    import redis

    # A public host over TLS: the pool is built with the guarded connection class, after a lookup of that host
    stored = _own_or_connection(monkeypatch, source, {'host': 'redis.example.com', 'use_tls': True})
    _node(stored).beginGlobal()
    assert hosted.lookups == ['redis.example.com']
    connection_class = hosted.pools[-1]['connection_class']
    assert issubclass(connection_class, redis.SSLConnection) and connection_class is not redis.SSLConnection


@pytest.mark.parametrize('source', ['own', 'connection'])
@pytest.mark.parametrize(
    ('values', 'words'),
    [
        ({'host': 'redis.internal', 'use_tls': True}, 'exclusively to public'),
        ({'host': 'redis.example.com', 'use_tls': False}, 'Hosted Redis requires TLS'),
    ],
    ids=['private-address', 'no-tls'],
)
def test_the_host_policy_refuses_the_connections_host_as_the_nodes_own(monkeypatch, hosted, source, values, words):
    stored = _own_or_connection(monkeypatch, source, values)
    refused = _refusal(stored, RedisNodeError)
    assert words in str(refused) and refused.code == 'invalid_host'
    assert hosted.pools == []


# ==== No message names a secret ==========================================================


@pytest.mark.parametrize(
    'fields',
    [
        {'host': '', 'password': SECRET},
        {'host': 'http://redis.example.com', 'password': SECRET},
        {'host': f'rediss://user:{SECRET}@redis.example.com', 'password': SECRET},
        {'host': 'redis.example.com', 'port': SECRET, 'password': SECRET},
        {'host': 'redis.example.com', 'use_tls': SECRET, 'password': SECRET},
    ],
    ids=['no-host', 'http-host', 'login-in-url', 'bad-port', 'bad-tls'],
)
def test_no_refusal_names_a_secret_value(monkeypatch, built, fields):
    _serve(monkeypatch, {'redis': fields})
    _refusal(ON_CONNECTION, Exception)
    assert built == []


def test_a_failed_sign_in_on_the_connection_names_no_secret_and_releases_it(monkeypatch):
    _serve(monkeypatch)
    client, pool = MagicMock(), MagicMock()
    client.ping.side_effect = AuthenticationError(f'WRONGPASS {SECRET}')
    monkeypatch.setattr(global_module, 'create_client', lambda settings: (client, pool))
    refused = _refusal(ON_CONNECTION, RedisNodeError)
    assert refused.code == 'authentication_error'
    pool.disconnect.assert_called_once()


# ==== The save-time check ================================================================


def test_the_save_time_check_leaves_the_connections_host_and_tls_to_the_start(monkeypatch):
    """On a connection the node's own checks of its host and TLS are not made: the connection's are, when the control starts.

    The host's form is the leaf's schema, which the resolver holds in every mode; an empty host passes it and is the
    case the node's own check would refuse.
    """
    warnings: list = []
    monkeypatch.setattr(validator_module, 'warning', warnings.append)
    monkeypatch.setattr(validator_module, 'is_hosted', lambda: True)
    validator = IValidator()
    validator.glb = SimpleNamespace(
        connConfig={**ON_CONNECTION, 'host': '', 'use_tls': False},
        logicalType='rocketride.tool_redis',
    )
    validator.validateConfig()
    assert warnings == []


@pytest.mark.parametrize('host', ['rediss://user:secret@redis.example', 'redis://redis.example', 'localhost:6379'])
def test_a_leftover_host_the_node_refuses_is_refused_on_a_connection_too(monkeypatch, host):
    """A Host value left from before the connection still has to fit the leaf's schema, which holds in every mode.

    It is refused in the schema's words, which never repeat the value (a login in the URL included).
    """
    from rocketlib import ConfigError

    monkeypatch.setattr(validator_module, 'is_hosted', lambda: True)
    validator = IValidator()
    validator.glb = SimpleNamespace(connConfig={**ON_CONNECTION, 'host': host}, logicalType='rocketride.tool_redis')
    with pytest.raises(ConfigError, match='"host" must be a hostname or IP address with no port') as refused:
        validator.validateConfig()
    assert 'secret' not in str(refused.value)
