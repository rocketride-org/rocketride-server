# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Persistent Memory on a Redis connection: the "redis" backend keeps sessions in the Redis the server holds.

On the ``redis`` backend the node asks the server for its ``memory_redis`` connection when the control starts, holds
it on the IGlobal instance, and opens its Redis pool with the connection's host, port, username, password and TLS
only. The node has no code path for a Redis host, port or password of its own. The ``memory`` backend needs no
secret and asks for no connection. The control's config is the engine's resolution of the node's services file,
except where a test writes a config by hand; the Redis pool is a recording stand-in, so nothing reaches a network.
"""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from rocketlib.testing.credentials import StandInServer

from nodes.memory_persistent.IGlobal import IGlobal

from ..framework.controls import control_config, resolved_config

SERVICES = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'memory_persistent' / 'services.json'

#: The password every connection in these tests holds: no error may name it
SECRET = 'conn-secret-placeholder'

#: A Redis connection as the server serves it
CONNECTION = {'host': 'cache.example.com', 'port': 6380, 'username': 'agent', 'password': SECRET, 'tls': True}

#: The node's stored config on the Redis backend: it names its connection, and holds no host, port or password
ON_CONNECTION = {'connection': 'Persistent memory Redis', 'backend': 'redis'}


class _Config(dict):
    """
    A control's resolved config as the node reads it (``config.backend``, ``config.get``), built by hand.

    It stands a setting the services file no longer declares beside the backend, which the engine's resolution
    cannot hold.
    """

    def __getattr__(self, name):
        try:
            return self[name]
        except KeyError:
            raise AttributeError(name) from None


def _services() -> dict:
    """The node's services.json: JSON with ``//`` comment lines."""
    lines = [line for line in SERVICES.read_text(encoding='utf-8').splitlines() if not line.strip().startswith('//')]
    return json.loads('\n'.join(lines))


def _node(stored: dict, served: StandInServer) -> IGlobal:
    """The real IGlobal on ``stored`` as the engine resolves it, served by ``served``: not yet started."""
    node = type('_Node', (IGlobal,), {'server': served})()
    node._config_restricted = control_config('rocketride.memory_persistent', stored)
    return node


def _node_on(resolved: dict, served: StandInServer) -> IGlobal:
    """The real IGlobal on a resolved config written by hand, served by ``served``: not yet started."""
    node = type('_Node', (IGlobal,), {'server': served})()
    node._config_restricted = _Config(resolved)
    return node


@pytest.fixture
def built(monkeypatch) -> list:
    """Every Redis pool the node opens, as the keyword arguments it was opened with."""
    monkeypatch.setitem(sys.modules, 'depends', types.SimpleNamespace(depends=lambda *_: None))
    record: list = []
    monkeypatch.setattr(
        'nodes.memory_persistent.IGlobal.RedisBackend', lambda **kwargs: record.append(kwargs) or MagicMock()
    )
    return record


# ==== The service file ================================================================


def test_the_service_declares_a_redis_connection_for_the_redis_backend_only():
    services = _services()
    block = services['credentials']
    assert block['type'] == 'memory_redis' and block['label'] == 'Persistent memory (Redis)' and block['description']
    assert block['when'] == {'backend': ['redis']}
    assert block['properties'] == [
        'memory_persistent_connection.host',
        'memory_persistent_connection.port',
        'memory_persistent_connection.username',
        'memory_persistent_connection.password',
        'memory_persistent_connection.tls',
    ]
    definitions = services['propertyDefinitions']
    assert definitions['memory_persistent_connection.password']['secret'] is True
    assert definitions['memory_persistent_connection.password']['trim'] is False
    assert definitions['memory_persistent_connection.host']['required'] is True
    # Redis with no password is a valid server: the password is never required
    assert not definitions['memory_persistent_connection.password'].get('required')
    # The Redis address and login are the connection's only: the node declares none of its own, and no secret
    for own in ('redis_host', 'redis_port', 'redis_password'):
        assert f'memory_persistent.{own}' not in definitions, own
    own_secrets = [
        name for name, field in definitions.items() if field.get('secret') and name not in block['properties']
    ]
    assert own_secrets == []


def test_the_backends_are_memory_and_redis_and_keep_the_session_and_history_settings_where_they_were():
    """The history settings stay listed in every branch, so they stay hoisted at their stored root paths."""
    branches = _services()['properties'][0]['enum']
    assert list(branches) == ['memory', 'redis']
    assert branches['redis']['properties'] == [
        'memory_persistent.session_id',
        'memory_persistent.max_exchanges',
        'memory_persistent.redis.session_ttl_hours',
        'memory_persistent.max_history',
        'memory_persistent.auto_summarize',
    ]
    # The engine resolves it: the Redis TTL default, and a stored history setting read at its root path
    config = resolved_config('rocketride.memory_persistent', {**ON_CONNECTION, 'max_history': 7})
    assert config.backend == 'redis'
    assert config.session_ttl_hours == 24
    assert config.max_history == 7


# ==== The Redis backend ===============================================================


def test_the_redis_backend_fetches_its_type_once_and_opens_the_pool_with_its_values(built):
    """Red on the code whose redis backend read the node's own host, port and password and fetched nothing."""
    served = StandInServer({'memory_redis': CONNECTION})
    node = _node(ON_CONNECTION, served)
    node.beginGlobal()

    assert served.fetches == ['memory_redis']
    assert built == [{'host': 'cache.example.com', 'port': 6380, 'password': SECRET, 'username': 'agent', 'ssl': True}]
    assert node.connection is not None

    # The pool is closed and the connection let go when the control ends
    redis = node.redis
    node.endGlobal()
    redis.close.assert_called_once()
    assert node.redis is None and node.connection is None


def test_a_connection_with_no_login_reaches_a_server_with_no_authentication_on_the_default_port(built):
    served = StandInServer({'memory_redis': {'host': 'cache.example.com'}})
    _node(ON_CONNECTION, served).beginGlobal()
    assert built == [{'host': 'cache.example.com', 'port': 6379, 'password': None, 'username': None, 'ssl': False}]


@pytest.mark.parametrize(('port', 'expected'), [(None, 6379), ('', 6379), (6380, 6380), (6380.0, 6380), ('6380', 6380)])
def test_a_connection_port_is_the_default_only_when_absent_and_else_its_whole_number(built, port, expected):
    served = StandInServer({'memory_redis': {'host': 'cache.example.com', 'port': port}})
    _node(ON_CONNECTION, served).beginGlobal()
    assert built[0]['port'] == expected


def test_the_connection_password_keeps_its_whitespace(built):
    served = StandInServer({'memory_redis': {'host': 'cache.example.com', 'password': f' {SECRET} '}})
    _node(ON_CONNECTION, served).beginGlobal()
    assert built[0]['password'] == f' {SECRET} '


@pytest.mark.parametrize(('tls', 'ssl'), [('false', False), ('0', False), ('true', True), ('1', True), (1, True)])
def test_a_tls_flag_saved_as_a_string_or_a_number_is_read_as_a_flag(built, tls, ssl):
    """Red on the code that read the flag by truthiness: "false" and "0" turned TLS on."""
    served = StandInServer({'memory_redis': {'host': 'cache.example.com', 'tls': tls}})
    _node(ON_CONNECTION, served).beginGlobal()
    assert built[0]['ssl'] is ssl


# ==== No code path for a setting the node does not declare ===============================


def test_the_node_has_no_code_path_for_a_redis_host_port_or_password_of_its_own(built):
    """Red on the code that opened the pool on the node's own Redis host, port and password and fetched nothing."""
    served = StandInServer({'memory_redis': CONNECTION})
    resolved = {
        'backend': 'redis',
        'redis_host': 'own-cache',
        'redis_port': 6390,
        'redis_password': 'own-password',
        'session_ttl_hours': 24,
        'max_history': 100,
        'auto_summarize': True,
    }
    _node_on(resolved, served).beginGlobal()
    assert served.fetches == ['memory_redis']
    assert built == [{'host': 'cache.example.com', 'port': 6380, 'password': SECRET, 'username': 'agent', 'ssl': True}]
    assert 'own-password' not in repr(built) and 'own-cache' not in repr(built)


# ==== The memory backend ================================================================


def test_the_memory_backend_fetches_nothing_and_opens_no_pool(built):
    served = StandInServer({'memory_redis': CONNECTION})
    node = _node({}, served)
    node.beginGlobal()
    assert served.fetches == [] and built == []
    assert node.redis is None and node.connection is None


# ==== Refusals ========================================================================


def test_a_refused_fetch_reaches_the_person_in_the_servers_words_and_opens_no_pool(built):
    served = StandInServer({'memory_redis': CONNECTION})
    served.refuse('memory_redis', 'unavailable', 'the keyring did not answer')
    node = _node(ON_CONNECTION, served)
    with pytest.raises(ValueError) as raised:
        node.beginGlobal()
    message = str(raised.value)
    assert 'the keyring did not answer' in message
    assert 'Settings > Agent Connections' in message
    assert SECRET not in message
    assert built == [] and node.redis is None and node.connection is None


@pytest.mark.parametrize(
    'fields, words',
    [
        ({'password': SECRET}, 'holds no host'),
        ({'host': '  ', 'password': SECRET}, 'holds no host'),
        ({'host': 'cache.example.com', 'port': 70000, 'password': SECRET}, 'not a port number'),
        ({'host': 'cache.example.com', 'port': 'six', 'password': SECRET}, 'not a port number'),
        # Red on the code that read a falsy port as absent and truncated a fraction: 0 became 6379, 6379.5 6379
        ({'host': 'cache.example.com', 'port': 0, 'password': SECRET}, 'not a port number'),
        ({'host': 'cache.example.com', 'port': '0', 'password': SECRET}, 'not a port number'),
        ({'host': 'cache.example.com', 'port': -1, 'password': SECRET}, 'not a port number'),
        ({'host': 'cache.example.com', 'port': 65536, 'password': SECRET}, 'not a port number'),
        ({'host': 'cache.example.com', 'port': 6379.5, 'password': SECRET}, 'not a port number'),
        ({'host': 'cache.example.com', 'port': True, 'password': SECRET}, 'not a port number'),
        ({'host': f'agent:{SECRET}@cache.example.com', 'password': 'another'}, "Redis connection's host holds a login"),
        ({'host': 'agent@cache.example.com', 'password': SECRET}, "Redis connection's host holds a login"),
    ],
    ids=[
        'no-host',
        'blank-host',
        'port-out-of-range',
        'port-not-a-number',
        'port-zero',
        'port-zero-string',
        'port-negative',
        'port-above-range',
        'port-fractional',
        'port-a-switch',
        'login-in-host',
        'user-in-host',
    ],
)
def test_an_unusable_connection_is_refused_without_quoting_its_password(built, fields, words):
    node = _node(ON_CONNECTION, StandInServer({'memory_redis': fields}))
    with pytest.raises(ValueError) as raised:
        node.beginGlobal()
    assert words in str(raised.value)
    assert SECRET not in str(raised.value)
    assert built == [] and node.redis is None
