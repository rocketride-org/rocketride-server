# MIT License
#
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

# =============================================================================
# CMD PUBLIC — DAP router for rrext_public_* commands
#
# These commands bypass the auth gate (task_conn.on_receive allows any
# command whose name starts with 'rrext_public_'). They are available on
# both authenticated and unauthenticated connections.
#
#   - rrext_public_probe   — server metadata (replaces the infoOnly auth hack)
#   - rrext_public_catalog — browse the app catalog with pagination/filtering,
#                            or (kind "pipe", signed in) the pipe picker feed
# =============================================================================

"""
PublicCommands: DAP router for ``rrext_public_*`` commands.

Available before authentication — the server's prefix-based gate allows
any command starting with ``rrext_public_`` without requiring a prior
``auth`` handshake. This enables unauthenticated app catalog browsing
and server probing.
"""

import os
import sys
from typing import TYPE_CHECKING, Dict, Any

from rocketlib import debug, getVersion, warning
from ai.common.dap import DAPConn, TransportBase
from ai.account import account
from ai.constants import CONST_WIRE_PROTOCOL

if TYPE_CHECKING:
    from ..task_server import TaskServer


# =============================================================================
# PUBLIC COMMANDS MIXIN
# =============================================================================


class PublicCommands(DAPConn):
    """
    DAP router for ``rrext_public_*`` commands.

    These are available on both authenticated and unauthenticated connections.
    The ``conn`` (``TaskConn`` instance) is passed through so handlers can
    check ``_authenticated`` to optionally enrich responses for logged-in users.
    """

    def __init__(
        self,
        connection_id: int,
        server: 'TaskServer',
        transport: TransportBase,
        **kwargs,
    ) -> None:
        """No-op — all state lives on TaskConn via the other mixins."""
        pass

    # ── rrext_public_probe ──────────────────────────────────────────────────

    async def on_rrext_public_probe(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """
        Return server metadata without requiring authentication.

        Replaces the former ``auth { infoOnly: true }`` hack. Returns
        version, wire protocol, capabilities, platform, and public apps list.

        Also carries the Stripe publishable key (``pk_*`` — public by
        design) when the server has one configured, so browser and
        extension clients receive the key matching THIS server's Stripe
        account instead of a value baked into their bundles at build time.
        The PostHog project token (``phc_*``, same public-by-design class)
        rides along under the same contract: served at runtime, omitted
        entirely when unset, so telemetry is structurally off on servers
        that configure none (OSS) and no key is ever baked into an app
        bundle.

        Args:
            request: Raw DAP request dict.

        Returns:
            DAP response with server info in the body.
        """
        # Local import: the shell module loads the account layer
        from ai.modules.shell.data_sources import public_apps

        acct = self._server._server.account
        info = {
            'version': getVersion(),
            # The wire protocol major. It alone decides compatibility: a
            # client sends the one it speaks at login and the server refuses
            # a value it does not speak (plan 11.2)
            'protocol': CONST_WIRE_PROTOCOL,
            'capabilities': acct.capabilities,
            'platform': sys.platform,
            # Server features a client checks before using them: an SDK's
            # submit() refuses clearly against a server without it (plan 3.1).
            # custom_nodes: this server is set up to run published nodes
            'features': ['submit', *(['custom_nodes'] if self._server.custom_nodes_available() else [])],
            'apps': await public_apps(acct),
            # The server's public addresses. ALWAYS present, both keys, so no
            # client ever branches on absence: each value is an absolute URL
            # or the literal 'origin' = "the address you probed me at" (the
            # SDK substitutes it client-side; a server behind a proxy cannot
            # know its public name). Managed deployments declare both
            # explicitly; RR_BACKEND_ORIGIN only carries a real URL when the
            # API is reachable somewhere OTHER than where the UI is served
            # (CDN split) — clients then bypass the edge after this probe.
            'endpoints': {
                'api': os.environ.get('RR_BACKEND_ORIGIN', '').strip() or 'origin',
                'ui': os.environ.get('RR_FRONTEND_ORIGIN', '').strip() or 'origin',
            },
        }
        # Publishable key only — the secret key (sk_*) must never leave the
        # server. Omitted entirely when unset (OSS / no billing). Enforce the
        # pk_ prefix before returning: if a secret key (sk_*) or a restricted
        # key (rk_*) is misconfigured into this env var, publishing it to every
        # client would leak a server credential — refuse to emit it and warn.
        stripe_pk = os.environ.get('RR_STRIPE_PUBLISHABLE_KEY', '').strip()
        if stripe_pk.startswith('pk_'):
            info['stripePublishableKey'] = stripe_pk
        elif stripe_pk:
            debug('[public] RR_STRIPE_PUBLISHABLE_KEY is not a pk_ publishable key — omitting it from the public probe')
        # PostHog project token only — a personal/server key (phx_*, anything
        # without the phc_ prefix) would hand a real credential to every
        # browser, so refuse to emit it and warn. The host is NEVER defaulted:
        # a self-hosted engine with only a key set must not route its users'
        # events, IPs and user agents through our managed proxy, so the pair
        # is served only when the operator set both, and our own deployments
        # set RR_POSTHOG_HOST explicitly.
        posthog_key = os.environ.get('RR_POSTHOG_PUBLISHABLE_KEY', '').strip()
        posthog_host = os.environ.get('RR_POSTHOG_HOST', '').strip()
        if posthog_key and not posthog_key.startswith('phc_'):
            debug('[public] RR_POSTHOG_PUBLISHABLE_KEY is not a phc_ project token — omitting it from the public probe')
        elif posthog_key and not posthog_host:
            debug(
                '[public] RR_POSTHOG_PUBLISHABLE_KEY is set without RR_POSTHOG_HOST — omitting telemetry from the public probe'
            )
        elif posthog_key:
            info['posthogPublishableKey'] = posthog_key
            info['posthogHost'] = posthog_host
        return self.build_response(request, body=info)

    # ── rrext_public_catalog ────────────────────────────────────────────────

    async def on_rrext_public_catalog(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """
        Browse the catalog with pagination and filtering.

        ``kind`` picks what is browsed. ``'app'`` (the default) is the
        Catalog: available to both authenticated and unauthenticated
        connections, enriched with subscription status per app for a
        signed-in caller, and delegated to ``account.handle_public()``
        (SaaS: the catalog DB; OSS: the public publish rung). A signed-in
        caller's Catalog also lists the agents: every listed pipe they reach
        as a ``kind: 'pipe'`` entry carrying ``pipe`` (the address) and
        ``hostAppId`` (the app that opens it), plan 9.1. The Catalog is
        answered by name, ascending and whatever the case, apps and agents
        as one list, sorted before the page is cut.

        ``'pipe'`` is the pipe picker's feed (plan 3.6), edition-neutral
        over the one publish table and signed-in only. Without a search
        term it lists the caller's OWN-ORG publications, ``@me`` then
        ``@team`` in team order, each pipe at the rung that answers it. With
        one it searches the store's ``@public`` rung. The store is never
        listed: there is no request that answers the whole public rung.

        ``'search'`` is the MCP ``search`` tool's mode (MCP plan 4.2), signed-in
        only: the functions and pipes matching ``query`` that the caller may
        see, best first, at most ``count`` (``catalog_search``). Who the
        caller is, and so what they may see, comes from the session alone.

        Args:
            request: Raw DAP request dict with optional arguments:
                kind (str): "app" (default), "pipe" or "search"
                query (str): the search text ("search")
                count (int): the most hits, 1 to 20 (default 5; "search")
                action (str): "list" or "get" (default "list"; apps)
                offset (int): pagination offset (default 0)
                limit (int): page size (default 20, max 100)
                search (str): name/description substring filter; for pipes,
                    the store search (blank = the caller's own publications)
                category (str): category filter (apps)
                shell (str): shell compatibility filter (apps)
                appId (str): specific app ID (for "get" action)

        Returns:
            DAP response with ``{ apps, total, offset, limit }`` in the body;
            a pipe entry carries ``kind: 'pipe'``, ``pipe`` (the address) and
            ``rung``. A search answers ``{ results, count, match }``.
        """
        args = request.get('arguments') or {}
        kind = args.get('kind') or 'app'
        if kind == 'pipe':
            return await self._pipe_catalog(request, args)
        if kind == 'search':
            return await self._search(request, args)
        if kind != 'app':
            return self.build_error(request, f'Unknown catalog kind {kind!r} (use "app", "pipe" or "search")')
        return await account.handle_public(self, request)

    async def _search(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """
        The MCP search: what the signed-in caller may find for ``query``.

        Args:
            request: Raw DAP request dict.
            args: Its arguments (``query``, ``count``); any other is ignored.

        Returns:
            DAP response with ``{ results, count, match }``, or the refusal
            (not signed in, a bad argument, the index unreachable).
        """
        from ai.modules.task.catalog_search import MAX_COUNT, search_catalog

        # Step 1: a signed-in caller and well-formed arguments
        info = getattr(self, '_account_info', None)
        if info is None or not getattr(info, 'userId', None):
            return self.build_error(request, 'Sign in to search')
        query = args.get('query')
        if not isinstance(query, str) or not query.strip():
            return self.build_error(request, 'query must be a non-empty string')
        count = args.get('count', 5)
        if isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= MAX_COUNT:
            return self.build_error(request, f'count must be an integer from 1 to {MAX_COUNT}')

        # Step 2: the search, on this engine's own address
        engine_uri = f'http://localhost:{self._server._server.get_port()}'
        try:
            found = await search_catalog(account, info, query.strip(), count, engine_uri)
        except PermissionError as exc:
            return self.build_error(request, str(exc))
        except Exception as exc:
            warning(f'[public] catalog search failed: {type(exc).__name__}: {exc}')
            return self.build_error(request, 'Search is unavailable right now')
        return self.build_response(request, body={**found, 'count': len(found['results'])})

    async def _pipe_catalog(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """
        The pipe picker's page: own-org publications, or a store search.

        Args:
            request: Raw DAP request dict.
            args: Its arguments (``search``, ``offset``, ``limit``).

        Returns:
            DAP response with ``{ apps, total, offset, limit }``, or the
            refusal (not signed in, a non-string search term).
        """
        from ai.account.pipe_deploy import own_pipe_publications, search_public_pipes

        # Step 1: a signed-in caller and well-formed paging
        info = getattr(self, '_account_info', None)
        if info is None or not getattr(info, 'userId', None):
            return self.build_error(request, 'Sign in to list pipelines')
        search = args.get('search')
        if search is not None and not isinstance(search, str):
            return self.build_error(request, 'search must be a string')
        try:
            offset = max(int(args.get('offset') or 0), 0)
            limit = min(max(int(args.get('limit') or 20), 1), 100)
        except (TypeError, ValueError):
            return self.build_error(request, 'offset and limit must be integers')

        # Step 2: the store when searched, else the caller's own rungs
        try:
            if search and search.strip():
                entries = await search_public_pipes(account, info, search)
            else:
                entries = await own_pipe_publications(account, info)
        except PermissionError as exc:
            return self.build_error(request, str(exc))

        # Step 3: the page
        return self.build_response(
            request,
            body={'apps': entries[offset : offset + limit], 'total': len(entries), 'offset': offset, 'limit': limit},
        )
