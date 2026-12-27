# MIT License
# Copyright (c) 2026 Aparavi Software AG

"""What the editor is told when the node is saved, and the one reader of the node's values.

The engine imports this module alone in CONFIG mode, so it imports no redis:
``redis_client`` imports only the standard library at module scope. The schema
check is the resolver (``self.config``). The semantic check is the node's own,
offline: ``Settings.from_config`` checks the node's values again (the key
prefix grammar, the timeouts, the pool size). It never resolves DNS and never
connects.

``redis_settings`` builds those settings for the three readers: ``IGlobal``
builds the connection pool from ``CONNECTION_KEYS`` (the Redis connection's
``CONNECTION_FIELDS`` and the control's own pool leaves) and reads the
namespace and the write gate (``CONTROL_KEYS``) from the control's config,
and ``IInstance`` builds each call's store from those and the call's settings,
which add the ``CALL_KEYS`` parameters. The host, login and TLS switch are the
connection's, which only a start fetches and checks.
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from rocketlib import IValidatorBase, warning

from .redis_client import RedisNodeError, Settings

#: The leaves the connection pool is built from: the Redis connection's fields and the control's own.
CONNECTION_KEYS = (
    'host',
    'port',
    'db',
    'username',
    'password',
    'use_tls',
    'socket_connect_timeout',
    'socket_timeout',
    'max_connections',
)

#: The connection leaves the Redis connection holds (services.json "credentials"); the node declares none of them.
CONNECTION_FIELDS = ('host', 'port', 'username', 'password', 'use_tls')

#: The namespace and the write gate: the control's configuration, never a call's, so a call cannot widen them.
CONTROL_KEYS = ('key_prefix', 'allow_writes')

#: The leaves each call reads: parameters of the call ("param": true) that an agent cannot set ("tool": false).
CALL_KEYS = ('default_ttl_seconds', 'max_value_bytes')


def redis_settings(
    view: Mapping[str, Any], keys: Sequence[str] = CONNECTION_KEYS + CONTROL_KEYS + CALL_KEYS
) -> Settings:
    """
    Validated settings from the node's resolved values.

    Args:
        view: The control's ``config``, one call's ``settings``, or the full resolved view.
        keys: The leaves to read; a leaf the view does not hold keeps its default.

    Returns:
        Settings: the values, checked again; an empty password reads as no password.

    Raises:
        RedisNodeError: A value fails the node's own checks; the message never echoes a credential.
    """
    cfg = {key: view[key] for key in keys if key in view}
    cfg['password'] = cfg.get('password') or None
    return Settings.from_config(cfg)


class IValidator(IValidatorBase):
    """Schema check through the resolver, then the node's offline checks."""

    def validateConfig(self, syntaxOnly: bool = False) -> None:
        """
        Validate the stored config, then warn about a value of the node's own that the node would refuse.

        The host, login and TLS switch are the Redis connection's, which only a start fetches and checks.

        Args:
            syntaxOnly (bool): True checks the shape only.

        Raises:
            ConfigError: The stored configuration does not fit the schema.
        """
        self.config
        if syntaxOnly:
            return
        try:
            # The call's leaves are parameters, which self.config refuses: their stored values are in the full view
            view = self._resolved()
            keys = tuple(key for key in CONNECTION_KEYS + CONTROL_KEYS + CALL_KEYS if key not in CONNECTION_FIELDS)
            redis_settings(view, keys)
        except RedisNodeError as exc:
            warning(str(exc))
