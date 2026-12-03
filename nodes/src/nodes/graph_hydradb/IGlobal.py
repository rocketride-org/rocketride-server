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

Reads the resolved config, builds the HydraDB REST client, and clears the API
key on teardown. Building the client performs no network I/O.
"""

from __future__ import annotations

import os
from typing import Optional

from rocketlib import IGlobalBase

from .hydradb_client import DEFAULT_BASE_URL, HydraDBClient


class IGlobal(IGlobalBase):
    """HydraDB-specific global connection state."""

    client: Optional[HydraDBClient] = None
    database: str = ''

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def beginGlobal(self) -> None:
        """Build the HydraDB client from the resolved config (no network I/O here).

        The schema marks the API key and database required, so the resolver
        has refused anything this cannot run with. The collection and the
        result count are per-call parameters: every client method takes the
        collection per call, so the instance passes its own. The API endpoint is
        the control's own config, never the engine process's environment, which
        belongs to no caller.
        """
        config = self.config

        self.database = config.database.strip()

        # An API URL of spaces passes the schema's length check: refuse it rather than
        # quietly calling the default endpoint the caller did not ask for
        base_url = config.base_url.strip()
        if not base_url:
            raise ValueError('hydradb.base_url is blank: set the API URL, or leave it at its default')

        # Upgrade guard: the node used to take its endpoint from HYDRA_DB_BASE_URL in the
        # engine's environment. An engine that still sets it to another endpoint, under a
        # control left at the public default, means a private deployment this control would
        # now leave for the public API, key and memories included. Refuse instead, naming
        # the field to set. The variable is read only to refuse, never to route a call
        legacy = os.environ.get('HYDRA_DB_BASE_URL', '').strip().rstrip('/')
        if legacy and legacy != DEFAULT_BASE_URL and base_url.rstrip('/') == DEFAULT_BASE_URL:
            raise ValueError(
                'HYDRA_DB_BASE_URL is set on this engine, but the node no longer reads it: set the '
                "node's API URL (hydradb.base_url) to that endpoint, or unset the variable to use "
                'the public HydraDB API'
            )

        self.client = HydraDBClient(config.api_key.strip(), self.database, base_url=base_url)

    def endGlobal(self) -> None:
        """Clear the API key from memory and drop the client."""
        if self.client is not None:
            self.client.api_key = ''
        self.client = None
