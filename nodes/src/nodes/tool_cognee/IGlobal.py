# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Cognee node - global (per-pipe) state.

Holds the control's HTTP client on the node's Cognee connection. The three
instance tools reuse it; the dataset scope, its override gate, the recall
defaults and the request timeout are each call's settings.

The node holds no URL and no key: its service declares a ``cognee``
credential, so the server resolves the connection the caller's levels chose
(the Cognee server's URL and its API key, if it takes one), and the client
reaches that server through the egress proxy, which writes the connection's
key into the ``X-Api-Key`` header of each request (none for a keyless server).
"""

from __future__ import annotations

from typing import Optional

import httpx

from rocketlib import IGlobalBase

from ai.egress.client import http_client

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
        Build the control's HTTP client on the node's connection at the egress proxy.

        Raises:
            ConfigError: The stored config does not fit the schema (a top_k or
                request_timeout out of range, a recall strategy not listed).
            GatewayError: This engine has no egress proxy, or the node has no connection.
        """
        # The resolved config, read first and only for its check: a stored value
        # off the schema stops the node at start, as it did before the connection
        self.config

        # The connection's URL and label at the proxy; no key is in either
        credential = self.server.credential()

        # The client's base URL is the Cognee server at the proxy (the type has
        # no clientBase: the calls name /api/v1/...), and its hook adds the
        # label and the engine's token to each request. Each call sends its
        # own timeout (the call's request_timeout)
        self.client = http_client(credential)

    def endGlobal(self) -> None:
        """Close the control's HTTP client and let it go."""
        client, self.client = self.client, None
        if client is not None:
            client.close()
