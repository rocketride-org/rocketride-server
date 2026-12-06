# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
xTrace Memory node - global (per-pipe) state.

Holds the control's HTTP client on the node's xTrace connection. The two
instance tools reuse it; the default memory scope and the ingest/recall
options are each call's settings (``IInstance._call_options``).

The node holds no key, no org id and no endpoint: its service declares an
``xtrace`` credential, so the server resolves the connection the caller's
levels chose, and the client reaches xTrace through the egress proxy, which
sends each request to the connection's endpoint (its region, production or
staging, or its custom endpoint: another deployment) and writes the connection's key into
``x-api-key`` and its org id into ``X-Org-Id``.
"""

from __future__ import annotations

from typing import Optional

import httpx

from rocketlib import IGlobalBase

from ai.egress.client import http_client


class IGlobal(IGlobalBase):
    """Global state for xtrace_memory: the connection's HTTP client."""

    client: Optional[httpx.Client] = None

    def beginGlobal(self) -> None:
        """
        Build the control's HTTP client on the node's connection at the egress proxy.

        Raises:
            ConfigError: The stored config does not fit the schema (an ingest
                timeout or recall limit out of range, a recall mode not listed).
            GatewayError: This engine has no egress proxy, or the node has no connection.
        """
        # The resolved config, read first and only for its check: a stored value
        # off the schema stops the node at start, as it did before the connection
        self.config

        # The connection's URL and label at the proxy; no key or org id is in either
        credential = self.server.credential()

        # The client's base URL is the connection's xTrace endpoint at the proxy
        # (the type has no clientBase: the calls name /v1/...), and its hook
        # adds the label and the engine's token to each request. Each request
        # sends its own timeout (IInstance._REQUEST_TIMEOUT)
        self.client = http_client(credential)

    def endGlobal(self) -> None:
        """Close the control's HTTP client and let it go."""
        client, self.client = self.client, None
        if client is not None:
            client.close()
