# MIT License
# Copyright (c) 2026 Aparavi Software AG

"""Redis on its Redis connection: the host and login are always the connection's, never the node's.

The node asks the server for its ``redis`` connection when the control starts, holds the connection's fields on the
IGlobal instance until it ends, and builds its pool from the connection's host, port, username, password and TLS
switch, through the same checks and hosted-engine host policy; the key prefix, database, write gate, timeouts and
limits stay the node's. The config resolves through the engine's schema; the server is rocketlib's ``StandInServer``
and the pool is recorded rather than built (or built without connecting), so nothing reaches a network.
"""

import importlib
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from redis.exceptions import AuthenticationError
from rocketlib.config import ConfigError
from rocketlib.testing.credentials import CredentialRefused, StandInServer
from nodes.tool_redis.IGlobal import IGlobal
from nodes.tool_redis.IValidator import IValidator
from nodes.tool_redis.redis_client import RedisNodeError

global_module = importlib.import_module('nodes.tool_redis.IGlobal')
validator_module = importlib.import_module('nodes.tool_redis.IValidator')
SERVICE = Path(__file__).parents[2] / 'src' / 'nodes' / 'tool_redis' / 'services.json'

#: The password every connection in these tests holds: no error may name it
SECRET = 'redis-connection-password-not-for-the-message'

#: A Redis connection elsewhere, over TLS, with an ACL user and a password
CONNECTION = {'host': 'redis.example.com', 'port': 6380, 'username': 'app', 'password': SECRET, 'use_tls': True}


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
    assert SECRET not in str(caught.value) and SECRET not in repr(caught.value)
    assert node.client is None and node.pool is None and node.connection is None
    return caught.value


# ==== The service file ================================================================


def test_the_node_always_takes_its_redis_connection_and_holds_no_host_or_login_of_its_own():
    services = _services()
    block = services['credentials']
    assert block['type'] == 'redis' and block['label'] == 'Redis' and block['description']
    assert 'when' not in block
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
    # No selector, and no host or login of the node's own: the node keeps its database, namespace, gate and limits
    for gone in ('authMode', 'host', 'port', 'username', 'password', 'use_tls'):
        assert f'tool_redis.{gone}' not in definitions, gone
    assert services['properties'] == [
        'tool_redis.db',
        'tool_redis.key_prefix',
        'tool_redis.allow_writes',
        'tool_redis.default_ttl_seconds',
        'tool_redis.socket_connect_timeout',
        'tool_redis.socket_timeout',
        'tool_redis.max_connections',
        'tool_redis.max_value_bytes',
    ]


@pytest.mark.parametrize(
    'stored',
    [
        {'authMode': 'settings'},
        {'host': 'own.example.com'},
        {'port': 7000},
        {'username': 'me'},
        {'password': 'own-password'},
        {'use_tls': True},
    ],
    ids=['authMode', 'host', 'port', 'username', 'password', 'use_tls'],
)
def test_a_stored_host_or_login_of_the_nodes_own_is_refused_by_name(stored):
    (name,) = stored
    with pytest.raises(ConfigError, match=f'unknown config key "{name}"'):
        _node(stored).config


# ==== The connection ===================================================================


def test_the_node_asks_once_and_its_pool_gets_the_connections_values(monkeypatch, built):
    served = _serve(monkeypatch)
    node = _node({'db': 2, 'socket_timeout': 9, 'key_prefix': 'app:'})
    node.beginGlobal()
    assert served.fetches == ['redis']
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


def test_a_node_with_no_settings_of_its_own_asks_for_its_connection(monkeypatch, built):
    served = _serve(monkeypatch, {'redis': {'host': 'localhost'}})
    _node({}).beginGlobal()
    assert served.fetches == ['redis']
    settings = built[-1]
    # A field the connection leaves out keeps the default: a server with no authentication
    assert (settings.host, settings.port, settings.username, settings.password, settings.use_tls) == (
        'localhost',
        6379,
        None,
        None,
        False,
    )


def test_a_rediss_host_on_the_connection_uses_tls_and_its_own_port(monkeypatch, built):
    _serve(monkeypatch, {'redis': {'host': 'rediss://redis.example.com:6390', 'password': SECRET}})
    _node({}).beginGlobal()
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
    _serve(monkeypatch, {'redis': {'host': 'redis.example.com', 'use_tls': tls}})
    _node({}).beginGlobal()
    assert built[-1].use_tls is expected


def test_a_connections_tls_flag_that_reads_as_neither_is_still_refused(monkeypatch, built):
    """An unreadable flag is never taken for off: the start is refused, and nothing is built."""
    _serve(monkeypatch, {'redis': {'host': 'redis.example.com', 'use_tls': 'maybe'}})
    with pytest.raises(ValueError, match='use_tls must be a boolean'):
        _node({}).beginGlobal()
    assert built == []


# ==== Refusals ==========================================================================


def test_a_refused_fetch_reaches_the_person_in_the_servers_words_and_no_client_is_built(monkeypatch, built):
    served = _serve(monkeypatch)
    served.refuse('redis', 'unavailable', 'no Redis connection is named for this node')
    refused = _refusal({})
    message = str(refused)
    assert 'no Redis connection is named for this node' in message
    assert 'Settings > Agent Connections' in message
    assert not isinstance(refused, CredentialRefused)
    assert built == []


def test_no_connection_of_the_type_is_refused_in_the_servers_words(monkeypatch, built):
    _serve(monkeypatch, {})
    assert 'no connection of this type' in str(_refusal({}))
    assert built == []


@pytest.mark.parametrize('host', ['', '   ', None], ids=['empty', 'blank', 'absent'])
def test_a_connection_with_no_host_is_refused_rather_than_sent_to_localhost(monkeypatch, built, host):
    fields = {'password': SECRET} if host is None else {'host': host, 'password': SECRET}
    _serve(monkeypatch, {'redis': fields})
    assert "the Redis connection's host is empty" in str(_refusal({}))
    assert built == []


@pytest.mark.parametrize(
    'host',
    [f'app:{SECRET}@redis.example.com', 'app@redis.example.com'],
    ids=['user-and-password', 'user-only'],
)
def test_a_login_in_the_connections_host_is_refused_at_start(monkeypatch, built, host):
    """Red on the code that took the host as it was: a password in a plain field, and in the client's own errors."""
    _serve(monkeypatch, {'redis': {'host': host, 'password': 'another'}})
    refused = str(_refusal({}))
    assert "tool_redis: the Redis connection's host holds a login" in refused
    assert 'redis.example.com' not in refused
    assert built == []


# ==== The host policy on the connection's host ===========================================


@pytest.mark.parametrize('host', ['localhost', '127.0.0.1', 'redis.example.com'])
def test_a_password_goes_to_the_connections_host(monkeypatch, built, host):
    _serve(monkeypatch, {'redis': {'host': host, 'password': SECRET}})
    _node({}).beginGlobal()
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


def test_the_host_policy_holds_for_the_connections_host(monkeypatch, hosted):
    import redis

    # A public host over TLS: the pool is built with the guarded connection class, after a lookup of that host
    _serve(monkeypatch, {'redis': {'host': 'redis.example.com', 'use_tls': True}})
    _node({}).beginGlobal()
    assert hosted.lookups == ['redis.example.com']
    connection_class = hosted.pools[-1]['connection_class']
    assert issubclass(connection_class, redis.SSLConnection) and connection_class is not redis.SSLConnection


@pytest.mark.parametrize(
    ('values', 'words'),
    [
        ({'host': 'redis.internal', 'use_tls': True}, 'exclusively to public'),
        ({'host': 'redis.example.com', 'use_tls': False}, 'Hosted Redis requires TLS'),
    ],
    ids=['private-address', 'no-tls'],
)
def test_the_host_policy_refuses_the_connections_host(monkeypatch, hosted, values, words):
    _serve(monkeypatch, {'redis': values})
    refused = _refusal({}, RedisNodeError)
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
    _refusal({}, Exception)
    assert built == []


def test_a_failed_sign_in_on_the_connection_names_no_secret_and_releases_it(monkeypatch):
    _serve(monkeypatch)
    client, pool = MagicMock(), MagicMock()
    client.ping.side_effect = AuthenticationError(f'WRONGPASS {SECRET}')
    monkeypatch.setattr(global_module, 'create_client', lambda settings: (client, pool))
    refused = _refusal({}, RedisNodeError)
    assert refused.code == 'authentication_error'
    pool.disconnect.assert_called_once()


# ==== The save-time check ================================================================


@pytest.mark.parametrize('host_mode', ['is_hosted', 'is_shared_host'])
def test_the_save_time_check_leaves_the_connections_host_and_tls_to_the_start(monkeypatch, host_mode):
    """The host and TLS are the connection's, which only a start fetches: saving on a hosted engine warns of nothing."""
    warnings: list = []
    monkeypatch.setattr(validator_module, 'warning', warnings.append)
    monkeypatch.setattr(validator_module, 'is_hosted', lambda: host_mode == 'is_hosted', raising=False)
    monkeypatch.setattr(validator_module, 'is_shared_host', lambda: host_mode == 'is_shared_host', raising=False)
    validator = IValidator()
    validator.glb = SimpleNamespace(connConfig={}, logicalType='rocketride.tool_redis')
    validator.validateConfig()
    assert warnings == []


# ==== The connection's host form =========================================================


def test_the_connections_host_field_carries_the_hosts_rule_in_words():
    """The rule the start holds is the host field's ``pattern`` too, said in words; the form refuses by it."""
    host = _services()['propertyDefinitions']['tool_redis_connection.host']
    assert host['pattern'].startswith('^') and host['pattern'].endswith('$')
    assert host['patternDescription'].startswith('must be a host name or IP address with no port')


def test_the_engine_hands_the_connection_form_the_hosts_rule():
    """The connection screens draw the form from the type the engine resolves: it must keep the pattern and words."""
    import rocketlib

    host = next(field for field in rocketlib.getCredentialTypes()['redis']['properties'] if field['name'] == 'host')
    definition = _services()['propertyDefinitions']['tool_redis_connection.host']
    assert (host['pattern'], host['patternDescription']) == (definition['pattern'], definition['patternDescription'])


def test_every_node_declaring_the_redis_type_declares_the_same_host_rule():
    """The engine refuses differing forms of one type, so a node that declares ``redis`` must carry the same rule."""
    from ..framework.discovery import _parse_service_json

    declarers = {}
    for path in sorted(SERVICE.parents[1].glob('*/services.json')):
        service = _parse_service_json(str(path)) or {}
        block = service.get('credentials')
        if isinstance(block, dict) and block.get('type') == 'redis' and 'properties' in block:
            host = service['propertyDefinitions'][block['properties'][0]]
            declarers[path.parent.name] = (host.get('pattern'), host.get('patternDescription'))
    assert 'tool_redis' in declarers
    assert len(set(declarers.values())) == 1, declarers


@pytest.mark.parametrize(
    ('host', 'words'),
    [
        ('redis://redis.example.com', 'not a URL'),
        ('127.0.0.1/x', 'not a URL'),
        ('redis host', 'printable ASCII'),
        ('localhost:6379', 'set the port in the Port field'),
        ('1:2:3', 'not an IPv6 address'),
        ('[::1]', 'not a URL'),
        ('rediss://[v1.localhost]', 'rediss://host:port'),
        ('rediss://redis.example.com?', 'rediss://host:port'),
        ('h\u00e9llo.example', 'xn-- form'),
        ('localhost\u00a0', 'printable ASCII'),
    ],
)
def test_a_connection_host_the_node_cannot_use_is_refused_at_start_before_any_lookup(monkeypatch, hosted, host, words):
    """Red on the code that took such a host as written and looked it up (or a name read out of it, ``v1.localhost``)."""
    _serve(monkeypatch, {'redis': {'host': host, 'use_tls': True, 'password': SECRET}})
    refused = _refusal({}, RedisNodeError)
    assert words in str(refused) and refused.code == 'invalid_input'
    assert hosted.lookups == [] and hosted.pools == []


@pytest.mark.parametrize(
    ('host', 'expected'),
    [
        ('fe80::1%en0', 'fe80::1%en0'),
        ('::ffff:10.0.0.1', '::ffff:10.0.0.1'),
        ('2001:db8::1', '2001:db8::1'),
        ('rediss://[2001:db8::1]:6380', '2001:db8::1'),
        ('xn--hllo-bpa.example', 'xn--hllo-bpa.example'),
    ],
)
def test_a_connection_host_the_resolver_reads_still_builds_the_pool(monkeypatch, built, host, expected):
    _serve(monkeypatch, {'redis': {'host': host}})
    _node({}).beginGlobal()
    assert built[-1].host == expected
