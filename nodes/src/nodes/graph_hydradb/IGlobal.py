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

from typing import Any, Optional

import httpx

from rocketlib import IGlobalBase

from .hydradb_client import DEFAULT_BASE_URL, HydraDBClient


class IGlobal(IGlobalBase):
    """HydraDB-specific global connection state."""

    client: Optional[HydraDBClient] = None
    database: str = ''
    #: The collection every call reads and writes in, trimmed (the node's setting, never a call's)
    collection: str = ''
    _http_client: Any = None

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def beginGlobal(self) -> None:
        """Fetch the node's HydraDB connection and build the client from its key (no network I/O here).

        The schema marks the database required, so the resolver has refused a
        config without one. The collection is the node's setting too, read here
        once, so a call cannot point the node at another collection; the
        instance passes it to every client method. The result count is a
        per-call parameter.

        The node reads no environment variable (R427). An engine whose
        environment still names a private deployment in HYDRA_DB_BASE_URL, which
        chose this node's endpoint before, is refused before launch by the
        server (task_engine ``CONST_ENGINE_ENV_REFUSALS``), never here.

        Raises:
            ValueError: The configured collection is absent or blank after
                trimming; the start fails before the connection is fetched.
            CleartextCredentialError: The connection's key would go over plain
                http:// to a server that is not this machine.
        """
        # deferred: engine-path imports; a client one caller shares keeps no cookies, and trusts the usual
        # roots, the server's outbound CA and the connection's own CA
        from ai.common.utils import no_cookies, refuse_key_in_clear
        from ai.common.utils.outbound import connection_httpx_kwargs

        config = self.config

        self.database = config.database.strip()

        # The collection is the node's setting, not a param: a call cannot widen the node to
        # another collection. An absent, None or blank value fails the start rather than let the
        # client fall back to HydraDB's 'default' collection
        collection = config.get('collection')
        self.collection = collection.strip() if isinstance(collection, str) else ''
        if not self.collection:
            raise ValueError('graph_hydradb: the Collection setting is required: name the collection every call uses')

        # The connection's key, and its private deployment and that deployment's CA when it names them
        creds = self.server.credentials('hydradb')
        fields = creds.fields
        # A deployment that names its CA is trusted through it and the server's outbound CA only; one naming none
        # through certifi's roots and the server's outbound CA
        ca = str(fields.get('caCertificate') or '')
        base_url = (fields.get('customEndpoint') or DEFAULT_BASE_URL).rstrip('/')
        if str(fields.get('apikey') or '').strip():
            # Every request carries the key as a Bearer header; refused before the client holding it is built
            # when it would cross a network unencrypted, a HydraDB on this machine excepted
            refuse_key_in_clear(
                base_url, sender='This HydraDB connection', secret='its API key', field='custom endpoint'
            )

        # One httpx client, its base URL the connection's endpoint and the key on every request, shared by every
        # call of this control
        self._http_client = httpx.Client(
            # Nothing from the environment, the operator's outbound proxy, and those roots
            **connection_httpx_kwargs(ca, base='system' if ca else 'certifi', pinned=True),
            cookies=no_cookies(),
            base_url=base_url,
            headers={'Authorization': f'Bearer {fields["apikey"]}'},
        )
        self.client = HydraDBClient(self.database, self._http_client)

    def endGlobal(self) -> None:
        """Drop the client and close the HTTP client it sent through."""
        self.client = None
        http, self._http_client = self._http_client, None
        if http is not None:
            http.close()
