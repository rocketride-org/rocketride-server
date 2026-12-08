# =============================================================================
# MIT License
# Copyright (c) 2024 RocketRide Inc.
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
# =============================================================================

"""
Which engine is calling, and the fields a keyring row grants.

- :class:`EngineRef`: an engine recognised by its per-launch token
  (:class:`Identity`, answered by ``task_identity.TaskIdentity``), as the
  database doors' listener asks. That listener's code is present but not
  wired by default: the egress service opens no doors listener.
- :class:`Grant`: one keyring row's fields, secrets and the scopes and
  targets it allows, as the credential call hands them to a node.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Mapping, Optional, Protocol, Tuple


class IdentityError(Exception):
    """
    A refusal, with an HTTP-like status and a stable error code.

    Attributes:
        status: 401 when the caller is not known, 403 when it is known but not allowed.
        code: A stable code the engine's rocketlib maps to a node error.
    """

    def __init__(self, status: int, code: str, message: str) -> None:
        """
        Args:
            status: The HTTP status to answer with.
            code: The error code.
            message: A sentence for the user; never a key or a label.
        """
        super().__init__(message)
        self.status = status
        self.code = code


@dataclass(frozen=True)
class EngineRef:
    """
    A calling engine, as its token proved it.

    Attributes:
        engine_id: The engine's id on this server.
    """

    engine_id: str


@dataclass(frozen=True)
class Grant:
    """
    What one keyring row grants a node: the connection's fields and secrets, and the scopes and targets it allows.

    Attributes:
        control_id: The control the grant is for (``=control/<hex>``).
        account: The node whose credential it is.
        provider: The connection's credential type.
        origin: Where the connection's requests go (``https://host[:port]``,
            a connection's own origin with its base path; a login type's
            ``<protocol>://host:port``).
        secrets: The connection's secret fields by short name (``{"apikey": ...}``).
            They never print.
        scopes: The scope names granted: what the node asked for, within
            what it declares and the connection allows.
        fields: The connection's plain fields by short name.
        targets: The node's targets the connection allows (its collections).
        row_id: The keyring row the grant was read from, or empty when it came from none.
        whole_list: Its targets are every one its connection lists (a
            per-call node), not the node's own configured ones.
    """

    control_id: str
    account: str
    provider: str
    origin: str
    # Not hashed: a mapping is not hashable, and the other parts tell two grants apart
    secrets: Mapping[str, str] = field(repr=False, hash=False)
    scopes: Tuple[str, ...] = ()
    fields: Mapping[str, str] = field(default_factory=dict, hash=False)
    targets: Tuple[str, ...] = ()
    row_id: str = field(default='', hash=False)
    whole_list: bool = field(default=False, hash=False)

    def __post_init__(self) -> None:
        """Freeze the fields and secrets."""
        object.__setattr__(self, 'secrets', MappingProxyType(dict(self.secrets)))
        object.__setattr__(self, 'fields', MappingProxyType(dict(self.fields)))
        object.__setattr__(self, 'scopes', tuple(self.scopes))
        object.__setattr__(self, 'targets', tuple(self.targets))

    def value(self, name: str) -> Optional[str]:
        """
        A field's value: the secret field of that name, else the plain one.

        Args:
            name: The field's short name.

        Returns:
            The value, or None when the connection holds no such field.
        """
        found = self.secrets.get(name)
        return found if found is not None else self.fields.get(name)


class Identity(Protocol):
    """What recognises a calling engine by its token."""

    async def engine_for(self, token: Optional[str], peer: Optional[str]) -> EngineRef:
        """
        Recognise the calling engine.

        Args:
            token: The engine's per-launch token, or None when the request carries none.
            peer: The address the connection comes from.

        Returns:
            The engine.

        Raises:
            IdentityError: 401 when neither proves an engine of this server.
        """
        ...
