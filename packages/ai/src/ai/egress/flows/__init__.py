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
The proxy's token trades: a credential type whose provider takes a short-lived access token minted from what the keyring keeps (plan §6.1).

A type names one by name in its ``token`` member
(``microsoft-client-credentials``). The keyring keeps the long-lived secret (a
client secret, a service-account key); before each request the relay asks
the flow for the fields it mints (:meth:`TokenFlow.fields`), adds them to the
connection's secret fields for that request, and the type's placements
write them as they write any field (``"Bearer $accessToken"``). The engine
never holds either the secret or the token.

A flow mints from the provider's token endpoint over the relay's own
upstream client, so the destination checks apply to it too, and keeps each
token until shortly before it expires, one mint at a time per connection.
A provider that answers 401 to a request makes the relay forget that
connection's token (:meth:`TokenFlow.forget`), so the next request mints a
new one; a keyring row deleted or changed makes the service forget what was
kept for it (:meth:`TokenFlow.forget_row`).

:data:`FLOWS` holds every token flow the proxy runs, by name; a type naming
any other is refused when it loads (``credential_types``). The other named
OAuth flows a type may declare (``authorize``, ``refresh``: a person's
sign-in and its refresh) are not run yet.
"""

from __future__ import annotations

from typing import Any, Dict, FrozenSet, Mapping, Optional

import httpx

from ..identity import Grant

__all__ = ['FLOWS', 'FlowError', 'TokenFlow', 'register']


class FlowError(Exception):
    """
    A token the flow could not mint.

    Attributes:
        status: The status the engine gets: 502 when the provider's token
            endpoint failed or could not be reached, 401 when it refused the
            connection's secret (the connection needs a person's attention).
        code: The error code the engine gets.
    """

    def __init__(self, status: int, code: str, message: str) -> None:
        """
        Args:
            status: The status the engine gets.
            code: The error code the engine gets.
            message: A sentence for the user, naming no secret.
        """
        super().__init__(message)
        self.status = status
        self.code = code


class TokenFlow:
    """
    One way a provider trades the keyring's secret for an access token: a subclass per flow, registered by name.

    Attributes:
        name: The name a type's ``token`` member gives.
        required: The type's fields the flow reads: a type naming it declares every one.
        secret: Those of :attr:`required` it reads from the connection's
            secret fields only (a client secret, a key file): a type naming it
            declares each one ``secret: true``, so the value is kept sealed
            and never listed.
        provides: The fields it mints for each request: a type naming it
            declares every one, so its placements may write them.
    """

    name: str = ''
    required: FrozenSet[str] = frozenset()
    secret: FrozenSet[str] = frozenset()
    provides: FrozenSet[str] = frozenset()

    async def fields(self, grant: Grant, client: httpx.AsyncClient) -> Mapping[str, str]:
        """
        The fields minted for one request on a connection: a token kept from before, or a new one.

        Args:
            grant: The connection's grant: its fields and secrets.
            client: The relay's upstream client, which the mint goes through.

        Returns:
            Every field in :attr:`provides`.

        Raises:
            FlowError: No token could be minted.
        """
        raise NotImplementedError

    def forget(self, grant: Grant) -> None:
        """
        Drop the token kept for a connection, which its provider just refused: the next request mints a new one.

        Args:
            grant: The connection's grant.
        """

    def forget_row(self, row_id: str) -> None:
        """
        Drop everything kept for a keyring row's connection, which was deleted or changed: its next request mints anew.

        The default keeps nothing, so drops nothing.

        Args:
            row_id: The row's id (``Grant.row_id``).
        """

    def check(self, secrets: Mapping[str, Any]) -> Optional[str]:
        """
        Why a connection's secret fields cannot be used by this flow, asked as they are saved; None when they can.

        A flow that reads a secret's structure (a key file) refuses one it
        could never mint with here, as a field error, rather than at every
        request. The default checks nothing.

        Args:
            secrets: The secret fields given, by name.

        Returns:
            A sentence naming the field and what is wrong, never a value; or None.
        """
        return None


#: Every token flow the proxy runs, by name.
FLOWS: Dict[str, TokenFlow] = {}


def register(flow: TokenFlow) -> TokenFlow:
    """
    Add a token flow to :data:`FLOWS`, under its name.

    Args:
        flow: The flow.

    Returns:
        The flow.
    """
    FLOWS[flow.name] = flow
    return flow


# The token flows the proxy runs, registered as the package loads: a credential
# type is read against this table, so it is full before any type is
from . import google, microsoft  # noqa: E402

register(microsoft.FLOW)
for _flow in google.FLOWS:
    register(_flow)
