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

from typing import Any, Optional

from rocketlib import IGlobalBase

from ai.egress.client import http_client

from .hydradb_client import HydraDBClient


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

        The node reads no environment variable (R427). An engine whose
        environment still names a private deployment in HYDRA_DB_BASE_URL, which
        chose this node's endpoint before, is refused before launch by the
        server (task_engine ``CONST_ENGINE_ENV_REFUSALS``), never here.

        Raises:
            GatewayError: This engine has no egress proxy, or the node has no connection.
        """
        config = self.config

        self.database = config.database.strip()

        # Step 1: the connection's URL and label at the proxy; no key is in either
        credential = self.server.credential()

        # Step 2: one httpx client carrying the proxy's hooks, its base URL the
        # connection's at the proxy, shared by every call of this control
        self._http_client = http_client(credential)
        self.client = HydraDBClient(self.database, self._http_client)

    def endGlobal(self) -> None:
        """Drop the client and close the HTTP client it sent through."""
        self.client = None
        http, self._http_client = self._http_client, None
        if http is not None:
            http.close()
