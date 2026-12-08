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

Reads the resolved config, fetches the node's ``hydradb`` connection when the
pipeline starts and builds the HydraDB REST client from its key: HydraDB's
public API, or a private deployment at the connection's Custom endpoint (with
its CA, when it names one). Building the client performs no network I/O.
"""

from __future__ import annotations

import ssl
from typing import Any, Optional

import httpx

from rocketlib import IGlobalBase

from .hydradb_client import DEFAULT_BASE_URL, HydraDBClient


class IGlobal(IGlobalBase):
    """HydraDB-specific global connection state."""

    client: Optional[HydraDBClient] = None
    database: str = ''
    _http_client: Any = None

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def beginGlobal(self) -> None:
        """Fetch the node's HydraDB connection and build the client from its key (no network I/O here).

        The schema marks the database required, so the resolver has refused a
        config without one. The collection and the result count are per-call
        parameters: every client method takes the collection per call, so the
        instance passes its own.

        The node reads no environment variable (R427). An engine whose
        environment still names a private deployment in HYDRA_DB_BASE_URL, which
        chose this node's endpoint before, is refused before launch by the
        server (task_engine ``CONST_ENGINE_ENV_REFUSALS``), never here.
        """
        # deferred: an engine-path import; a client one caller shares keeps no cookies
        from ai.common.utils import no_cookies

        config = self.config

        self.database = config.database.strip()

        # The connection's key, and its private deployment and that deployment's CA when it names them
        creds = self.server.credentials('hydradb')
        fields = creds.fields
        verify: Any = True
        if fields.get('caCertificate'):
            # The deployment's CA is trusted beside the usual roots, never instead of them
            verify = ssl.create_default_context()
            verify.load_verify_locations(cadata=fields['caCertificate'])

        # One httpx client, its base URL the connection's endpoint and the key on every request, shared by every
        # call of this control
        self._http_client = httpx.Client(
            trust_env=False,
            cookies=no_cookies(),
            base_url=(fields.get('customEndpoint') or DEFAULT_BASE_URL).rstrip('/'),
            headers={'Authorization': f'Bearer {fields["apikey"]}'},
            verify=verify,
        )
        self.client = HydraDBClient(self.database, self._http_client)

    def endGlobal(self) -> None:
        """Drop the client and close the HTTP client it sent through."""
        self.client = None
        http, self._http_client = self._http_client, None
        if http is not None:
            http.close()
