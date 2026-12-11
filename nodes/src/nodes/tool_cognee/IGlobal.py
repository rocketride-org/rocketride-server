# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Cognee node - global (per-pipe) state.

Holds the control's HTTP client, built from the node's Cognee connection:
the server's URL, its API key in ``X-Api-Key`` (none for a keyless server) and
its CA certificate, if it has one. The three instance tools reuse it. It holds
the dataset scope and its override gate too, read from the node's config, so a
call cannot widen them; the recall defaults and the request timeout are each
call's settings.
"""

from __future__ import annotations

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
    """Global state for tool_cognee: the connection's HTTP client and the node's dataset scope."""

    client: Optional[httpx.Client] = None
    #: The operator's dataset every call uses unless the override gate is on ('' when none is configured)
    dataset: str = ''
    #: Whether a call may name another dataset than ``dataset`` (the node's setting)
    allow_dataset_override: bool = False

    def beginGlobal(self) -> None:
        """
        Read the dataset scope, fetch the node's Cognee connection and build the control's HTTP client from it.

        Raises:
            ConfigError: The stored config does not fit the schema (a top_k or
                request_timeout out of range, a recall strategy not listed).
            ValueError: The dataset is blank once trimmed; nothing is fetched or built.
            CleartextCredentialError: The connection has a key and its URL is http:// to a server that is not this
                machine; no client is built.
        """
        # deferred: an engine-path import; a client one caller shares keeps no cookies
        from ai.common.utils import no_cookies, refuse_key_in_clear
        from ai.common.utils.outbound import connection_httpx_kwargs

        # The resolved config, read first: a stored value off the schema stops
        # the node at start, as it did before the connection
        config = self.config

        # The dataset and its override gate are the node's settings, not params: a call cannot
        # widen them. Fail safe: only an explicit true lets a call name another dataset; an absent
        # or None value keeps every call in the configured one
        self.dataset = str(config.get('dataset') or '').strip()
        self.allow_dataset_override = config.get('allow_dataset_override') is True

        # A dataset that is blank once trimmed (whitespace passes the schema's minLength) is none
        # at all: the node does not start, rather than widen every call to the server's default
        if not self.dataset:
            raise ValueError(
                "tool_cognee: dataset is required: the node's Dataset is blank, which would widen "
                "every call to the Cognee server's default; set the node's Dataset"
            )

        creds = self.server.credentials('cognee')
        fields = creds.fields

        # A keyless Cognee gets no X-Api-Key at all
        headers = {'X-Api-Key': fields['apikey']} if fields.get('apikey') else {}
        if headers:
            # Every call carries the key in a header: over plain http:// it is readable in transit, so only a
            # Cognee on this machine (how the node is run in development) may take it unencrypted
            refuse_key_in_clear(fields['url'], sender='This Cognee connection', secret='its API key')

        # A connection that names its private CA trusts it and the server's outbound CA only; one naming none
        # trusts httpx's own roots (verify=True), as before
        ca_pem = fields.get('caCertificate') or ''

        # The calls name /api/v1/...; each sends its own timeout (the call's request_timeout)
        self.client = httpx.Client(
            **connection_httpx_kwargs(ca_pem, base='system' if ca_pem else 'certifi', pinned=True, verify=True),
            cookies=no_cookies(),
            base_url=fields['url'],
            headers=headers,
        )

    def endGlobal(self) -> None:
        """Close the control's HTTP client and let it go."""
        client, self.client = self.client, None
        if client is not None:
            client.close()
