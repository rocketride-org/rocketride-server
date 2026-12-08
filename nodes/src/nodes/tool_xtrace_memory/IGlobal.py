# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
xTrace Memory node - global (per-pipe) state.

Holds the control's HTTP client on the node's xTrace connection. The two
instance tools reuse it; the default memory scope and the ingest/recall
options are each call's settings (``IInstance._call_options``).

The node fetches its key, org id and endpoint when the pipeline starts.
"""

from __future__ import annotations

from typing import Optional

import httpx

from rocketlib import IGlobalBase

#: xTrace's regions; a connection's custom endpoint is used in their place
XTRACE_REGIONS = {
    'production': 'https://api.production.xtrace.ai',
    'staging': 'https://api.staging.xtrace.ai',
}


class IGlobal(IGlobalBase):
    """Global state for xtrace_memory: the connection's HTTP client."""

    client: Optional[httpx.Client] = None

    def beginGlobal(self) -> None:
        """
        Fetch the node's xTrace connection and build the HTTP client from its fields.

        Raises:
            ConfigError: The stored config does not fit the schema (an ingest
                timeout or recall limit out of range, a recall mode not listed).
        """
        # deferred: an engine-path import; a client one caller shares keeps no cookies
        from ai.common.utils import no_cookies

        # The resolved config, read first and only for its check: a stored value
        # off the schema stops the node at start, as it did before the connection
        self.config

        # The key and org id go on every request; each request sends its own
        # timeout (IInstance._REQUEST_TIMEOUT)
        creds = self.server.credentials('xtrace')
        fields = creds.fields
        base_url = fields.get('customEndpoint') or XTRACE_REGIONS[fields.get('region') or 'production']
        self.client = httpx.Client(
            trust_env=False,
            cookies=no_cookies(),
            base_url=base_url.rstrip('/'),
            headers={'x-api-key': fields['apikey'], 'X-Org-Id': fields['orgId']},
        )

    def endGlobal(self) -> None:
        """Close the control's HTTP client and let it go."""
        client, self.client = self.client, None
        if client is not None:
            client.close()
