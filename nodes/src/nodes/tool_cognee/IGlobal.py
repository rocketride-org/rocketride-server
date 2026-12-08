# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Cognee node - global (per-pipe) state.

Holds the control's HTTP client, built from the node's Cognee connection:
the server's URL, its API key in ``X-Api-Key`` (none for a keyless server) and
its CA certificate, if it has one. The three instance tools reuse it; the
dataset scope, its override gate, the recall defaults and the request timeout
are each call's settings.
"""

from __future__ import annotations

import ssl
from typing import Optional

import httpx

from rocketlib import IGlobalBase

# Bounds the instance tools apply to per-call overrides (the schema bounds the
# configured default the same way).
MAX_TOP_K = 100

# Search types cognee's REST API accepts; the schema enum pins the configured
# default to this set, the instance checks per-call overrides against it.
SEARCH_TYPES = frozenset(
    {
        'GRAPH_COMPLETION',
        'GRAPH_COMPLETION_DECOMPOSITION',
        'RAG_COMPLETION',
        'CHUNKS',
        'SUMMARIES',
        'TEMPORAL',
        'FEELING_LUCKY',
    }
)


class IGlobal(IGlobalBase):
    """Global state for tool_cognee: the connection's HTTP client."""

    client: Optional[httpx.Client] = None

    def beginGlobal(self) -> None:
        """
        Fetch the node's Cognee connection and build the control's HTTP client from it.

        Raises:
            ConfigError: The stored config does not fit the schema (a top_k or
                request_timeout out of range, a recall strategy not listed).
        """
        # deferred: an engine-path import; a client one caller shares keeps no cookies
        from ai.common.utils import no_cookies

        # The resolved config, read first and only for its check: a stored value
        # off the schema stops the node at start, as it did before the connection
        self.config

        creds = self.server.credentials('cognee')
        fields = creds.fields

        # A keyless Cognee gets no X-Api-Key at all
        headers = {'X-Api-Key': fields['apikey']} if fields.get('apikey') else {}

        # A private CA is trusted beside the usual roots, never instead of them
        verify = True
        if fields.get('caCertificate'):
            verify = ssl.create_default_context()
            verify.load_verify_locations(cadata=fields['caCertificate'])

        # The calls name /api/v1/...; each sends its own timeout (the call's request_timeout)
        self.client = httpx.Client(
            trust_env=False, cookies=no_cookies(), base_url=fields['url'], headers=headers, verify=verify
        )

    def endGlobal(self) -> None:
        """Close the control's HTTP client and let it go."""
        client, self.client = self.client, None
        if client is not None:
            client.close()
