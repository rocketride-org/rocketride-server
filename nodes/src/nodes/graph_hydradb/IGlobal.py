# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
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
Global (connection-level) state for the HydraDB database node.

Reads the resolved config and builds the HydraDB REST client on the node's
connection at the egress proxy. Building the client performs no network I/O.

The node holds no key: its service declares a ``hydradb`` credential, so the
server resolves the connection the caller's levels chose, and the client
reaches HydraDB through the egress proxy, which writes the connection's key
into each request. The endpoint is the connection's too: HydraDB's public API,
or a private deployment at the connection's Custom endpoint.
"""

from __future__ import annotations

import os
from typing import Any, Optional
from urllib.parse import urlsplit, urlunsplit

from rocketlib import IGlobalBase

from ai.egress.client import http_client

from .hydradb_client import DEFAULT_BASE_URL, HydraDBClient

#: The variable that once chose this node's HydraDB endpoint (a private deployment).
BASE_URL_ENV = 'HYDRA_DB_BASE_URL'

#: Why the node will not start while that variable names another endpoint: it names the address, never a secret.
BASE_URL_REFUSED = (
    'HYDRA_DB_BASE_URL is set on this engine ({value}), but the node no longer reads it: set that endpoint as '
    "the Custom endpoint of the node's HydraDB connection (Settings > Agent Connections), then unset the "
    'variable; or unset it to use the public HydraDB API (https://api.hydradb.com)'
)


def _address(value: str) -> str:
    """
    An endpoint as the refusal names it: without userinfo, query or fragment, which could hold a secret.

    Args:
        value: The variable's value, trimmed.

    Returns:
        ``scheme://host[:port][/path]``; the value as written when it is no URL
        with a host and holds none of ``@``, ``?`` or ``#``; else a fixed marker.
    """
    try:
        parts = urlsplit(value)
    except ValueError:
        return '(an address that could not be parsed)'
    if parts.scheme and parts.netloc:
        return urlunsplit((parts.scheme, parts.netloc.rsplit('@', 1)[-1], parts.path, '', ''))
    if '@' in value or '?' in value or '#' in value:
        return '(an address that could not be parsed)'
    return value


class IGlobal(IGlobalBase):
    """HydraDB-specific global connection state."""

    client: Optional[HydraDBClient] = None
    database: str = ''
    _http_client: Any = None

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def beginGlobal(self) -> None:
        """Build the HydraDB client on the node's connection at the egress proxy (no network I/O here).

        The schema marks the database required, so the resolver has refused a
        config without one. The collection and the result count are per-call
        parameters: every client method takes the collection per call, so the
        instance passes its own.

        Raises:
            ValueError: HYDRA_DB_BASE_URL names an endpoint other than the public one.
            GatewayError: This engine has no egress proxy, or the node has no connection.
        """
        config = self.config

        self.database = config.database.strip()

        # Step 1: upgrade guard. The variable chose a private deployment before;
        # the connection's Custom endpoint does now. The node cannot see which
        # endpoint its connection names, so while the variable names another
        # endpoint it refuses rather than risk sending the key's memories to the
        # public API (as the node refused before, at its default API URL). The
        # variable is read only to refuse, never to route a call
        legacy = os.environ.get(BASE_URL_ENV, '').strip()
        if legacy and legacy.rstrip('/') != DEFAULT_BASE_URL:
            raise ValueError(BASE_URL_REFUSED.format(value=_address(legacy)))

        # Step 2: the connection's URL and label at the proxy; no key is in either
        credential = self.server.credential()

        # Step 3: one httpx client carrying the proxy's hooks, its base URL the
        # connection's at the proxy, shared by every call of this control
        self._http_client = http_client(credential)
        self.client = HydraDBClient(self.database, self._http_client)

    def endGlobal(self) -> None:
        """Drop the client and close the HTTP client it sent through."""
        self.client = None
        http, self._http_client = self._http_client, None
        if http is not None:
            http.close()
