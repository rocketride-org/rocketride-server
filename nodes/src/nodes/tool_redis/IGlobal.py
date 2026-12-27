# MIT License
# Copyright (c) 2026 Aparavi Software AG

"""Per-control Redis connection pool, built from the node's Redis connection and the control's configuration.

The connection leaves build one client and its pool when the control starts;
every call of the control shares them. The host, port, username, password and
TLS switch are the Redis connection's, fetched when the control starts and
held on the instance until it ends; the database, socket timeouts and pool
size are the control's configuration. The namespace and the write gate are the
control's configuration too, read here once, so a call cannot widen them. The
limits are parameters of the call: ``IInstance`` reads them from
``self.settings`` and builds each call's store over this client, in this
control's namespace and under its write gate.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Any, Dict, Mapping, Optional

from depends import depends
from hosting import is_hosted, is_shared_host

from rocketlib import IGlobalBase, warning

from ai.common.utils.outbound import roots_pem
from ai.common.utils import parse_bool, refuse_login

from .host_policy import public_connection, validate_public_host
from .IValidator import CONNECTION_FIELDS, CONNECTION_KEYS, redis_settings
from .redis_client import RedisNodeError, Settings, redis_call

# create_client, host_policy and redis_call import redis where they run, so the
# requirement is installed here, before any of them can. The editor validates
# the node through IValidator alone and never imports this module.
depends(os.path.dirname(os.path.realpath(__file__)) + '/requirements.txt')

if TYPE_CHECKING:
    from redis import ConnectionPool, Redis

#: The credential type the node asks the server for (services.json "credentials")
CONNECTION_TYPE = 'redis'


def create_client(settings: Settings) -> tuple[Redis, ConnectionPool]:
    """Create a bounded Redis client and its owned pool, without connecting.

    Args:
        settings: Validated connection settings.
    Returns:
        The Redis client and the connection pool its caller must close.
    Raises:
        RedisNodeError: If hosted settings lack TLS or resolve privately.
    """
    import redis
    from redis.backoff import NoBackoff
    from redis.retry import Retry

    kwargs = dict(
        host=settings.host,
        port=settings.port,
        db=settings.db,
        username=settings.username or None,
        password=settings.password or None,
        socket_connect_timeout=settings.socket_connect_timeout,
        socket_timeout=settings.socket_timeout,
        max_connections=settings.max_connections,
        decode_responses=False,
        retry=Retry(NoBackoff(), 0),
    )
    if settings.use_tls:
        kwargs.update(connection_class=redis.SSLConnection, ssl_cert_reqs='required', ssl_check_hostname=True)
        # The operator's CA (RR_OUTBOUND_CA_FILE) beside the system's roots, which redis-py loads first
        operator_ca = roots_pem(public=False).strip()
        if operator_ca:
            kwargs['ssl_ca_data'] = operator_ca
    if is_hosted() or is_shared_host():
        if not settings.use_tls:
            raise RedisNodeError(
                'invalid_host', 'Hosted Redis requires TLS with certificate and hostname verification.'
            )
        validate_public_host(settings.host, settings.port)
        kwargs['connection_class'] = public_connection(kwargs.get('connection_class', redis.Connection))
    pool = redis.ConnectionPool(**kwargs)
    try:
        return redis.Redis(connection_pool=pool), pool
    except Exception:
        pool.disconnect()
        raise


class IGlobal(IGlobalBase):
    """Own one reusable client and pool for every call of the control."""

    client = None
    pool = None
    #: The key namespace every call of the control reads and writes in (the node's setting)
    key_prefix: str = Settings.key_prefix
    #: Whether a call may SET, EXPIRE, INCR or DELETE (the node's setting)
    allow_writes: bool = False
    #: The Redis connection's fields, held while the control runs
    connection: Optional[Dict[str, Any]] = None

    def beginGlobal(self) -> None:
        """Read the namespace and the write gate, fetch the Redis connection, build the pool, and check it with PING.

        Returns:
            None after the client is connected.
        Raises:
            RedisNodeError: If configuration, connectivity or authentication fails.
            ValueError: No connection could be had, or it holds no host. The message never quotes a credential.
        """
        config = self.config

        # The namespace and the write gate are the node's settings, not params: a call cannot widen
        # them. Fail safe: only an explicit true turns writes on; an absent or None value keeps them
        # off. An absent or None prefix is the schema's default namespace; a prefix the node's checks
        # refuse fails the start
        prefix = config.get('key_prefix')
        self.key_prefix = Settings.from_config({} if prefix is None else {'key_prefix': prefix}).key_prefix
        self.allow_writes = config.get('allow_writes') is True

        self.connection = self._fetch_connection()
        try:
            view = self._connection_view(config, self.connection)

            # The connection leaves only: the limits are each call's own. The connection's host goes through the
            # node's checks and the hosted engine's host policy (create_client)
            settings = redis_settings(view, CONNECTION_KEYS)
            self.client, self.pool = redis_call(lambda: create_client(settings))
            redis_call(self.client.ping)
        except Exception:
            self.endGlobal()
            raise

    def _fetch_connection(self) -> Dict[str, Any]:
        """
        The Redis connection's fields, fetched from the server for this control.

        Returns:
            A copy of the connection's fields: ``host``, and the optional ``port``, ``username``, ``password`` and
            ``use_tls``. Its login goes only to its host.

        Raises:
            ValueError: No connection could be had (the server's words, and what to do), or the connection holds no
                host, or a login in its host. Never quotes a credential or the host.
        """
        try:
            fields = dict(self.server.credentials(CONNECTION_TYPE).fields)
        except Exception as e:
            raise ValueError(
                f'tool_redis signs in with a Redis connection, but none could be had ({e}); choose a connection for '
                'this node in its settings, or add one under Settings > Agent Connections'
            ) from None
        # Without a host the settings' default (localhost) would be used, and the login sent where nobody chose
        if not str(fields.get('host') or '').strip():
            raise ValueError("tool_redis: the Redis connection's host is empty")
        # The host is a plain field: a login belongs in the connection's username and password
        refuse_login(fields.get('host'), "tool_redis: the Redis connection's host")
        return fields

    @staticmethod
    def _connection_view(config: Mapping[str, Any], fields: Mapping[str, Any]) -> Dict[str, Any]:
        """
        The connection leaves the pool is built from.

        The host, port, username, password and TLS switch are the connection's: one it leaves out keeps the
        settings' default. The database, timeouts and pool size are the node's.

        Args:
            config: The control's resolved config.
            fields: The Redis connection's fields.

        Returns:
            ``{leaf: value}`` for ``redis_settings``.
        """
        view = {key: config[key] for key in CONNECTION_KEYS if key not in CONNECTION_FIELDS and key in config}
        view.update({key: fields[key] for key in CONNECTION_FIELDS if fields.get(key) is not None})
        # A row an API or CLI client saved may hold the TLS flag as a string or a number ("true", 1): read as the
        # flag. One that reads as neither is left as it is, so the settings check refuses it rather than take it for off
        if 'use_tls' in view and not isinstance(view['use_tls'], bool):
            flag = parse_bool(view['use_tls'], default=None)
            if flag is not None:
                view['use_tls'] = flag
        return view

    def endGlobal(self) -> None:
        """Attempt both closes, including after partial initialization, and let the connection go."""
        client, pool = self.client, self.pool
        self.client = self.pool = None
        self.connection = None
        try:
            if client is not None:
                client.close()
        except Exception:
            warning('Redis client cleanup failed.')
        finally:
            if pool is not None:
                try:
                    pool.disconnect()
                except Exception:
                    warning('Redis pool cleanup failed.')
