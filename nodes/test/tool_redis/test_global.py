# MIT License
# Copyright (c) 2026 Aparavi Software AG

"""Global contracts and regressions."""

import ast
import importlib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from redis.exceptions import (
    ConnectionError,
)
from rocketlib.testing.credentials import StandInServer
from nodes.tool_redis.IGlobal import IGlobal
from nodes.tool_redis.redis_client import (
    RedisNodeError,
    Settings,
)

from .._operator_ca import private_ca

global_module = importlib.import_module('nodes.tool_redis.IGlobal')
validator_module = importlib.import_module('nodes.tool_redis.IValidator')


def serve(monkeypatch, fields=None):
    """Serve the node its Redis connection: ``fields``, or a local server with no authentication."""
    monkeypatch.setattr(IGlobal, 'server', StandInServer({'redis': fields or {'host': 'localhost'}}), raising=False)


def make_global(monkeypatch):
    """A control on a local Redis connection, its config every leaf at its default (an empty stored config)."""
    serve(monkeypatch)
    node = IGlobal.__new__(IGlobal)
    node._config_restricted = {}
    return node


def started_global(config):
    """An IGlobal started on ``config`` (the stored, path-addressed tree), resolved by the engine's schema."""
    node = IGlobal()
    node.glb = SimpleNamespace(connConfig=config, logicalType='rocketride.tool_redis', id='redis_1')
    node.beginGlobal()
    return node


def _imports_at_load(path: Path) -> set:
    """The modules a file imports when it is loaded: its top-level import statements."""
    names = set()
    for node in ast.parse(path.read_text(encoding='utf-8')).body:
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            names.add('.' * node.level + (node.module or ''))
    return names


def test_config_mode_no_dependency_or_network():
    """CONFIG mode loads the validator alone, so opening the node's settings installs nothing and connects nowhere.

    The validator and the one sibling it imports load neither redis, nor ``depends`` (which
    installs the requirement), nor the modules that connect (IGlobal, IInstance, host_policy).
    """
    node_dir = Path(validator_module.__file__).parent
    assert _imports_at_load(node_dir / 'IValidator.py') == {
        '__future__',
        'typing',
        'rocketlib',
        '.redis_client',
    }
    assert _imports_at_load(node_dir / 'redis_client.py') == {
        '__future__',
        'ipaddress',
        'json',
        'math',
        're',
        'dataclasses',
        'typing',
        'urllib.parse',
    }


def test_startup_and_cleanup(monkeypatch, client):
    node = make_global(monkeypatch)
    pool = MagicMock()
    monkeypatch.setattr(global_module, 'create_client', lambda _: (client, pool))
    node.beginGlobal()
    client.ping.assert_called_once()
    assert node.client is client
    node.endGlobal()
    node.endGlobal()
    client.close.assert_called_once()
    pool.disconnect.assert_called_once()
    assert node.client is node.pool is None


def test_failed_startup_cleans_resources(monkeypatch, client):
    node = make_global(monkeypatch)
    pool = MagicMock()
    client.ping.side_effect = ConnectionError('secret')
    monkeypatch.setattr(global_module, 'create_client', lambda _: (client, pool))
    with pytest.raises(RedisNodeError, match='could not complete'):
        node.beginGlobal()
    pool.disconnect.assert_called_once()
    assert node.client is None


def test_close_failure_still_disconnects_pool(monkeypatch, client):
    node = make_global(monkeypatch)
    node.client = client
    node.pool = pool = MagicMock()
    client.close.side_effect = RuntimeError('secret')
    node.endGlobal()
    pool.disconnect.assert_called_once()
    assert node.client is node.pool is None


def test_pool_configuration(monkeypatch):
    import redis

    pool = MagicMock()
    factory = MagicMock(return_value=pool)
    monkeypatch.setattr(redis, 'ConnectionPool', factory)
    client = MagicMock()
    monkeypatch.setattr(redis, 'Redis', MagicMock(return_value=client))
    actual, actual_pool = global_module.create_client(Settings(use_tls=True, username='u', password='secret'))
    assert (actual, actual_pool) == (client, pool)
    kwargs = factory.call_args.kwargs
    assert kwargs['retry'].get_retries() == 0
    assert kwargs['max_connections'] == 10
    assert kwargs['socket_connect_timeout'] == 3
    assert kwargs['socket_timeout'] == 5
    assert kwargs['connection_class'] is redis.SSLConnection
    assert kwargs['ssl_cert_reqs'] == 'required' and kwargs['ssl_check_hostname']
    assert kwargs['decode_responses'] is False


def test_a_tls_pool_trusts_the_operator_ca_beside_the_system_roots(monkeypatch):
    # Proves a TLS pool is given the operator's CA (RR_OUTBOUND_CA_FILE) as ssl_ca_data, and nothing without one
    import redis
    from ai.common.utils import outbound

    factory = MagicMock(return_value=MagicMock())
    monkeypatch.setattr(redis, 'ConnectionPool', factory)
    monkeypatch.setattr(redis, 'Redis', MagicMock(return_value=MagicMock()))
    # The node bound roots_pem from this module when it was imported, so the CA is set where that function reads it
    pem = private_ca('Redis test operator CA')
    monkeypatch.setattr(outbound, '_current', outbound.Outbound(ca_pem=pem))
    global_module.create_client(Settings(use_tls=True))
    assert factory.call_args.kwargs['ssl_ca_data'] == pem.strip()

    monkeypatch.setattr(outbound, '_current', None)
    global_module.create_client(Settings(use_tls=True))
    assert 'ssl_ca_data' not in factory.call_args.kwargs


@pytest.mark.parametrize('host_mode', ['is_hosted', 'is_shared_host'])
def test_hosted_pool_uses_guarded_tls_connection(monkeypatch, host_mode):
    import redis

    monkeypatch.setattr(global_module, 'is_hosted', lambda: host_mode == 'is_hosted')
    monkeypatch.setattr(global_module, 'is_shared_host', lambda: host_mode == 'is_shared_host')
    dns = MagicMock(return_value=[(0, 0, 0, '', ('8.8.8.8', 6379))])
    monkeypatch.setattr('socket.getaddrinfo', dns)
    guard = MagicMock(wraps=global_module.public_connection)
    monkeypatch.setattr(global_module, 'public_connection', guard)
    client, pool = global_module.create_client(Settings(host='redis.example', use_tls=True))
    try:
        guard.assert_called_once_with(redis.SSLConnection)
        assert pool.connection_class is not redis.SSLConnection
        assert issubclass(pool.connection_class, redis.SSLConnection)
        assert pool.connection_kwargs['ssl_cert_reqs'] == 'required'
        assert pool.connection_kwargs['ssl_check_hostname'] is True
        dns.assert_called_once()
        # Exercise the class selected by create_client, not a separately
        # constructed guard: a new connection must re-check DNS before TCP/TLS.
        dns.return_value = [(0, 0, 0, '', ('127.0.0.1', 6379))]
        tcp = MagicMock()
        monkeypatch.setattr(redis.Connection, '_connect', tcp)
        with pytest.raises(RedisNodeError, match='exclusively to public'):
            pool.connection_class(**pool.connection_kwargs)._connect()
        assert dns.call_count == 2
        tcp.assert_not_called()
    finally:
        client.close()
        pool.disconnect()


def test_the_password_is_the_connections_only(monkeypatch, client):
    # No variable of the engine's environment is read for it: a connection with none is a server with no password
    monkeypatch.setenv('REDIS_PASSWORD', 'environment-secret')
    monkeypatch.setenv('ROCKETRIDE_REDIS_PASSWORD', 'environment-secret')
    built = []
    monkeypatch.setattr(
        global_module, 'create_client', lambda settings: built.append(settings) or (client, MagicMock())
    )
    serve(monkeypatch)
    started_global({})
    assert built[-1].password is None
    serve(monkeypatch, {'host': 'localhost', 'password': 'connection-secret'})
    started_global({})
    assert built[-1].password == 'connection-secret'


def test_real_pool_retry_configuration():
    module = importlib.import_module('nodes.tool_redis.IGlobal')
    client, pool = module.create_client(Settings())
    try:
        assert pool.connection_kwargs['retry'].get_retries() == 0
    finally:
        client.close()
        pool.disconnect()
