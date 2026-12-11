# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Mem0 node - global (per-pipe) state.

Reads the Mem0 API key and endpoint from the resolved node config (or, with no
key of the node's own, from its Mem0 connection) and opens the HTTP session every
request goes through. The two instance tools reuse this state; the default memory scope and the store/recall
options are each call's settings (``IInstance._call_options``).
"""

from __future__ import annotations

import urllib.parse
from typing import Any

import requests
from requests.adapters import HTTPAdapter
from rocketlib import IGlobalBase

from ai.common.utils import no_cookie_session

#: The credential type a node with no API key of its own asks the server for (services.json "credentials")
CONNECTION_TYPE = 'mem0'

#: The hosted Mem0 Platform: the node's default base URL, and a connection's when it names none
MEM0_BASE_URL = 'https://api.mem0.ai'


def _endpoint_of(base_url: str) -> tuple:
    """
    The API a base URL names, for comparing two spellings: scheme and host in any case, the default port as none,
    the path without its trailing slash; empty is the hosted Mem0 Platform.
    """
    url = base_url.strip() or MEM0_BASE_URL
    try:
        parts = urllib.parse.urlsplit(url)
        port = parts.port
    except ValueError:
        return (url,)
    scheme = parts.scheme.lower()
    if port == {'https': 443, 'http': 80}.get(scheme):
        port = None
    return (scheme, (parts.hostname or '').lower(), port, parts.path.rstrip('/'))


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


def _without_login(url: str) -> str:
    """*url* with any user name and password before its host left out: the node's own credential signs each request.

    requests turns a login in a URL into a Basic header, which would take the place of the token the node sends
    itself. Split by hand, so an address urlsplit could not read is passed on as it is, never raised on here.
    """
    scheme, sep, rest = url.partition('://')
    if not sep:
        return url
    end = min((i for i in (rest.find(c) for c in '/?#') if i >= 0), default=len(rest))
    return f'{scheme}{sep}{rest[:end].rpartition("@")[2]}{rest[end:]}'


class IGlobal(IGlobalBase):
    """Global state for tool_mem0: the account key, the endpoint and the HTTP session."""

    api_key: str = ''
    base_url: str = 'https://api.mem0.ai'
    session: requests.Session | None = None

    def beginGlobal(self) -> None:
        """Load the Mem0 connection config (once per pipe)."""
        # The resolved config: defaults applied, bounds validated, the key a
        # secret written in the node's API Key setting, or its Mem0
        # connection's (no process-env fallback)
        cfg = self.config
        api_key = str(cfg.api_key or '').strip()
        base_url = str(cfg.base_url or '')
        # Decided on the stripped key, as the services.json "when" decides it (the server reads a whitespace-only
        # setting as empty): absent, empty or whitespace is the connection mode, so the node fetches exactly when
        # the server holds a connection for it
        on_connection = not api_key
        if on_connection:
            # No key of the node's own: the key and base URL of its Mem0 connection (never empty: the fetch refuses
            # an empty one), held by this instance until endGlobal
            api_key, base_url = self._fetch_connection(base_url)
        self.api_key = api_key
        # Optional override for self-hosted / enterprise deployments; the
        # default is the hosted endpoint (https://api.mem0.ai). On a connection it is the connection's.
        # A login written into it is not the node's: requests would make it a Basic header in place of the
        # 'Authorization: Token' the node sends, so the requests are built on the URL without one
        self.base_url = _without_login(base_url.strip().rstrip('/'))

        # The one HTTP session every request of this configuration goes through;
        # the engine's environment never decides where the key is sent
        # The session may serve several callers: it keeps no cookie, so nothing of one call reaches
        # the next, and nothing a redirect sets reaches the host it redirects to
        # (no_cookie_session reads nothing from the environment and carries the operator's proxy)
        self.session = no_cookie_session()
        # A self-hosted Mem0's certificate is checked against the system's trust store
        self.session.mount('https://', _SystemTrustAdapter())

    def _fetch_connection(self, node_base_url: str) -> tuple[str, str]:
        """
        The Mem0 connection's API key and base URL, fetched from the server for this control.

        The key goes only to the connection's base URL (the hosted Mem0 Platform when it names none). A base URL set
        on the node beside a connection is refused rather than either one silently deciding where the key goes; the
        node's default (the hosted Mem0 Platform, in any spelling) is no setting of its own.

        Args:
            node_base_url: The node's base URL as resolved (its default when unset).

        Returns:
            ``(api_key, base_url)``, each stripped.

        Raises:
            ValueError: A base URL of the node's own beside the connection, no connection to be had (the server's
                words, and what to do), or a connection whose key is empty. Never quotes the key.
        """
        if _endpoint_of(node_base_url) != _endpoint_of(MEM0_BASE_URL):
            raise ValueError(
                "tool_mem0 runs on a Mem0 connection, so its base URL is the connection's; clear the node's base URL "
                '(or set it back to https://api.mem0.ai), and set it on the connection instead'
            )
        try:
            fields = self.server.credentials(CONNECTION_TYPE).fields
        except Exception as e:
            raise ValueError(
                f'tool_mem0 has no API key of its own, and no Mem0 connection could be had ({e}); set its API key, '
                'or choose a connection for this node in its settings, or add one under Settings > Agent Connections'
            ) from None
        api_key = str(fields.get('api_key') or '').strip()
        if not api_key:
            raise ValueError("tool_mem0: the Mem0 connection's API key is empty")
        return api_key, str(fields.get('base_url') or '').strip() or MEM0_BASE_URL

    def endGlobal(self) -> None:
        """Close the HTTP session and clear the cached API key when the pipe tears down."""
        if self.session is not None:
            self.session.close()
        self.session = None
        self.api_key = ''
