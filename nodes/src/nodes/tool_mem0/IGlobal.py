# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Mem0 node - global (per-pipe) state.

Reads the Mem0 API key and endpoint from the resolved node config and opens
the HTTP session every request goes through. The two instance tools reuse this state; the default memory scope and the store/recall
options are each call's settings (``IInstance._call_options``).
"""

from __future__ import annotations

from typing import Any

import requests
from requests.adapters import HTTPAdapter
from rocketlib import IGlobalBase

from ai.common.utils import no_cookie_session, refuse_key_in_clear


class _SystemTrustAdapter(HTTPAdapter):
    """An HTTPS adapter that checks the server against the system's trust store.

    The base URL can name a self-hosted Mem0, often behind a CA its machines
    trust; requests would check it against its bundled roots alone. Every pool
    gets the system's store (``ssl_context(system_store=True)``, with the operator's
    outbound CA beside it) and no CA file is loaded into it. Checking stays on.
    """

    def init_poolmanager(self, connections: int, maxsize: int, block: bool = False, **pool_kwargs: Any) -> None:
        """Build the pool manager on a context of the system's trust store, with the operator's CA beside it."""
        # deferred: an engine-path import (a test may stand in for ai while the node loads)
        from ai.common.utils.outbound import ssl_context

        pool_kwargs['ssl_context'] = ssl_context(system_store=True)
        super().init_poolmanager(connections, maxsize, block, **pool_kwargs)

    def proxy_manager_for(self, proxy: str, **proxy_kwargs: Any) -> Any:
        """
        The proxy's pools on the same trust (requests builds them apart from the direct ones).

        The connections through the operator's outbound proxy verify the Mem0 server with the system's
        store and the operator's CA, as the direct pools do; an https:// proxy's own certificate is
        checked with the same context.
        """
        # deferred: an engine-path import (a test may stand in for ai while the node loads)
        from ai.common.utils.outbound import ssl_context

        context = ssl_context(system_store=True)
        proxy_kwargs.setdefault('ssl_context', context)
        if proxy.lower().startswith('https://'):
            proxy_kwargs.setdefault('proxy_ssl_context', context)
        return super().proxy_manager_for(proxy, **proxy_kwargs)

    def cert_verify(self, conn: Any, url: str, verify: Any, cert: Any) -> None:
        """Keep requests' checks, but load no CA bundle into the system context."""
        super().cert_verify(conn, url, verify, cert)
        if url.lower().startswith('https'):
            conn.ca_certs = None
            conn.ca_cert_dir = None


class IGlobal(IGlobalBase):
    """Global state for tool_mem0: the account key, the endpoint and the HTTP session."""

    api_key: str = ''
    base_url: str = 'https://api.mem0.ai'
    session: requests.Session | None = None

    def beginGlobal(self) -> None:
        """Load the Mem0 connection config (once per pipe)."""
        # The resolved config: defaults applied, bounds validated, the key a
        # required secret (a ${ROCKETRIDE_MEM0_APIKEY} reference resolved per
        # call, no process-env fallback)
        cfg = self.config

        # Required by the schema, but a whitespace-only value passes `required` and
        # would only fail later on the first remember/recall call: refuse it here.
        self.api_key = str(cfg.api_key or '').strip()
        if not self.api_key:
            raise ValueError(
                'tool_mem0: api_key is required - set it in the node config (a ${ROCKETRIDE_MEM0_APIKEY} reference)'
            )
        # Optional override for self-hosted / enterprise deployments; the
        # default is the hosted endpoint (https://api.mem0.ai).
        self.base_url = cfg.base_url.strip().rstrip('/')

        # Every request carries the key as a Token header, readable in transit on plain http://: refused before the
        # session that sends it is opened, a Mem0 server on this machine excepted
        refuse_key_in_clear(self.base_url, sender='The Mem0 node', secret='its API key', field='base URL')

        # The one HTTP session every request of this configuration goes through;
        # the engine's environment never decides where the key is sent
        # The session may serve several callers: it keeps no cookie, so nothing of one call reaches
        # the next, and nothing a redirect sets reaches the host it redirects to
        # (no_cookie_session reads nothing from the environment and carries the operator's proxy)
        self.session = no_cookie_session()
        # A self-hosted Mem0's certificate is checked against the system's trust store
        self.session.mount('https://', _SystemTrustAdapter())

    def endGlobal(self) -> None:
        """Close the HTTP session and clear the cached API key when the pipe tears down."""
        if self.session is not None:
            self.session.close()
        self.session = None
        self.api_key = ''
