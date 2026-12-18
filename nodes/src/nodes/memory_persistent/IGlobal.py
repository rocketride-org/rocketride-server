# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Persistent Memory node — global (per-control) state.

The backend is the control's: on the ``redis`` branch the IGlobal holds the
connection pool to the configured Redis, and on the ``connection`` branch the
pool to the Redis of its Redis connection (held on the instance); on the
``memory`` branch it holds nothing, because the sessions live in each
binding's ``self.state``, which the server keeps in the caller's scope so any
replica serves the next call. The history
cap, the summarization and the session time to live are per-call parameters
the instance reads from its settings.
"""

from __future__ import annotations

import os
from typing import Any, Dict, Optional

from rocketlib import IGlobalBase

from ai.common.utils import parse_bool

from .memory_store import RedisBackend

#: The credential type the connection backend asks the server for (services.json "credentials")
CONNECTION_TYPE = 'memory_redis'

#: The backend whose Redis address and login are the node's Redis connection (services.json "when")
CONNECTION_BACKEND = 'connection'

#: The port a Redis connection that names none is reached on
DEFAULT_PORT = 6379


def _connection_port(value: Any) -> int:
    """Read the Redis connection's port: the default only when it names none, else a whole number in range.

    An explicit 0 is a value, not an absence, so it is refused rather than replaced by the default; a fractional
    number is refused rather than truncated to a port the person did not give.

    Args:
        value: The connection's ``port`` field as served: None, a number, or a string.

    Returns:
        The port, ``DEFAULT_PORT`` when the field is None or an empty string.

    Raises:
        ValueError: The port is not a whole number from 1 to 65535. Never quotes the value.
    """
    if value is None or (isinstance(value, str) and not value.strip()):
        return DEFAULT_PORT
    port = None
    # bool is an int to Python, but a switch is no port
    if isinstance(value, int) and not isinstance(value, bool):
        port = value
    elif isinstance(value, float) and value.is_integer():
        port = int(value)
    elif isinstance(value, str):
        try:
            port = int(value.strip())
        except ValueError:
            port = None
    if port is None or not 1 <= port <= 65535:
        raise ValueError("memory_persistent: the Redis connection's port is not a port number (1 to 65535)")
    return port


class IGlobal(IGlobalBase):
    """Global state for memory_persistent: the Redis pool on either Redis branch, else nothing."""

    redis = None
    # The Redis connection's values, as RedisBackend takes them, for a node on
    # the connection backend; None for a node on its own settings
    connection: Optional[Dict[str, Any]] = None

    def beginGlobal(self) -> None:
        """Connect to the control's Redis: its own on the ``redis`` backend, its connection's on ``connection``."""
        # The memory branch keeps its sessions in each binding's self.state: nothing to hold here
        config = self.config
        backend = config.backend
        if backend not in ('redis', CONNECTION_BACKEND):
            return

        # The same rule as the services.json "when": the connection backend, and nothing else
        if backend == CONNECTION_BACKEND:
            self.connection = self._fetch_connection()

        from depends import depends  # type: ignore

        # Load the requirements (the redis client is imported by the redis backend)
        requirements = os.path.join(os.path.dirname(os.path.realpath(__file__)), 'requirements.txt')
        depends(requirements)

        # A node on a connection connects with the connection's values only
        if backend == CONNECTION_BACKEND:
            self.redis = RedisBackend(**self.connection)
            return

        self.redis = RedisBackend(
            host=config.redis_host,
            port=config.redis_port,
            password=config.get('redis_password') or None,
        )

    def _fetch_connection(self) -> Dict[str, Any]:
        """
        The Redis connection, fetched from the server for this control, as ``RedisBackend`` takes it.

        The login goes only to the connection's server. The node's own host,
        port and password are not read beside it; the session and history
        settings stay the node's.

        Returns:
            ``{'host', 'port', 'password', 'username', 'ssl'}``; an empty
            password or username is None (a server with no authentication, or
            a login with the password alone).

        Raises:
            ValueError: No connection could be had (the server's words, and
                what to do), or one with no host or an unusable port. Never
                quotes a secret.
        """
        try:
            fields = self.server.credentials(CONNECTION_TYPE).fields
        except Exception as e:
            raise ValueError(
                f'memory_persistent keeps its sessions in a Redis connection, but none could be had ({e}); choose '
                'a connection for this node in its settings, or add one under Settings > Agent Connections'
            ) from None
        host = str(fields.get('host') or '').strip()
        if not host:
            raise ValueError('memory_persistent: the Redis connection holds no host')
        port = _connection_port(fields.get('port'))
        # Do NOT strip the password: whitespace is valid in passwords
        return {
            'host': host,
            'port': port,
            'password': str(fields.get('password') or '') or None,
            'username': str(fields.get('username') or '').strip() or None,
            # A row saved by an API or CLI client may hold the flag as a string, and "false" or "0" is truthy
            'ssl': parse_bool(fields.get('tls')),
        }

    def endGlobal(self) -> None:
        """Release the Redis pool and let the connection go.

        Uses ``try/finally`` to guarantee the backend is released even if
        ``close()`` raises (e.g. transient Redis error during disconnect),
        preventing connection leaks in long-running pipelines.
        """
        try:
            if self.redis is not None:
                self.redis.close()
        finally:
            self.redis = None
            self.connection = None
