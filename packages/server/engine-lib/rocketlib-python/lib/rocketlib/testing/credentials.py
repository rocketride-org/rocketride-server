# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
A stand-in for a node's credential call, for tests only.

rocketlib's own stand-in replaces this file in place, with the same names, once the
credential call lands in the engine.

- ``server.credentials(type, scopes=())`` returns a read-only ``Credentials``
  (``.type``, ``.fields`` by short name, ``.targets``);
- ``server.credentials_async`` is the asyncio form;
- a refusal is ``CredentialRefused`` with ``.code`` (queue one with :meth:`StandInServer.refuse`).

``Credentials`` and ``CredentialRefused`` are rocketlib's own where the base has them, and a
copy with the same shape where it does not yet.
"""

from __future__ import annotations

import threading
from types import MappingProxyType
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

try:  # rocketlib's own classes, where the base has them
    from rocketlib import CredentialRefused, Credentials  # type: ignore[attr-defined]
except ImportError:  # pragma: no cover - removed with this module

    class CredentialRefused(RuntimeError):  # type: ignore[no-redef]
        """A credential was not served, with the server's reason in ``code``."""

        def __init__(self, message: str, code: str = '') -> None:
            super().__init__(message)
            self.code = code

    class Credentials:  # type: ignore[no-redef]
        """What the server served: read-only, its repr masked to the field names."""

        __slots__ = ('_type', '_fields', '_targets', '_connection', '_expires', '_destination')

        def __init__(
            self,
            type: str,
            fields: Mapping[str, Any],
            targets: Iterable[str] = (),
            connection: str = '',
            expires: Optional[float] = None,
            destination: Optional[Mapping[str, Any]] = None,
        ) -> None:
            object.__setattr__(self, '_type', str(type))
            object.__setattr__(self, '_fields', MappingProxyType(dict(fields or {})))
            object.__setattr__(self, '_targets', tuple(targets or ()))
            object.__setattr__(self, '_connection', str(connection or ''))
            object.__setattr__(self, '_expires', None if expires is None else float(expires))
            object.__setattr__(
                self, '_destination', None if destination is None else MappingProxyType(dict(destination))
            )

        def __setattr__(self, name: str, value: Any) -> None:
            raise AttributeError('a credential is read-only')

        type = property(lambda self: self._type)
        fields = property(lambda self: self._fields)
        targets = property(lambda self: self._targets)
        connection = property(lambda self: self._connection)
        expires = property(lambda self: self._expires)
        destination = property(lambda self: self._destination)

        def __repr__(self) -> str:
            return f'<Credentials {self._type} fields={",".join(sorted(self._fields))}>'

        __str__ = __repr__


__all__ = ['StandInServer', 'Credentials', 'CredentialRefused']


class StandInServer:
    """
    A node's server whose credential call answers from what the test set.

    Args:
        grants: ``{type: fields}`` served by ``credentials``.
        targets: ``{type: targets}`` served with each grant.
        connections: ``{type: connection id}``; by default ``conn-<type>``.

    Attributes:
        fetches: Every ``credentials`` call, as ``(type, scopes)``.
    """

    def __init__(
        self,
        grants: Mapping[str, Mapping[str, Any]],
        *,
        targets: Optional[Mapping[str, Iterable[str]]] = None,
        connections: Optional[Mapping[str, str]] = None,
    ) -> None:
        self._grants: Dict[str, Dict[str, Any]] = {k: dict(v) for k, v in grants.items()}
        self._targets: Dict[str, Tuple[str, ...]] = {k: tuple(v) for k, v in (targets or {}).items()}
        self._connections: Dict[str, str] = dict(connections or {})
        self._refusals: Dict[str, List[Tuple[str, str]]] = {}
        self._lock = threading.Lock()
        self.fetches: List[Tuple[str, Tuple[str, ...]]] = []

    def refuse(self, type: str, code: str, message: str = 'This connection may not be used') -> None:
        """The next fetch of ``type`` is refused with ``code``; call it more than once to queue several."""
        with self._lock:
            self._refusals.setdefault(type, []).append((code, message))

    def credentials(self, type: str, scopes: Iterable[str] = ()) -> Credentials:
        """Serve the grant for ``type``, or raise the next queued refusal."""
        with self._lock:
            self.fetches.append((type, tuple(scopes or ())))
            queued = self._refusals.get(type)
            if queued:
                code, message = queued.pop(0)
                raise CredentialRefused(message, code)
            if type not in self._grants:
                raise CredentialRefused(f'This component has no {type} connection', 'no_binding')
            return Credentials(
                type=type,
                fields=self._grants[type],
                targets=self._targets.get(type, ()),
                connection=self._connections.get(type, f'conn-{type}'),
            )

    async def credentials_async(self, type: str, scopes: Iterable[str] = ()) -> Credentials:
        """The asyncio form of :meth:`credentials`."""
        return self.credentials(type, scopes)
