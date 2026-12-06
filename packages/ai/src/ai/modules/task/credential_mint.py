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

"""
The HTTP client a credential fetch mints OAuth tokens through (credential call design §2 step 5, D49).

A type with a token flow (Google's service-account JWT, Microsoft's client credentials) is answered with a
token the server mints from the connection's secret, never the secret itself. The mint is an outbound
request from the server, so it is held to what the egress proxy holds its own upstream requests to: the
operator's outbound proxy (R368), the operator's CA bundles, and the address check that refuses the
metadata address, link-local addresses and, unless the workspace allows them, private ones (R98). The
client is built as the proxy builds its upstream client (``create_upstream_client``), on the server's own
loop, where the fetch is answered.
"""

import asyncio
from typing import Dict, Iterable, Optional, Tuple

import httpx

#: What the server set when its egress settings were read: private addresses allowed, and the ranges refused
_allow_private = False
_extra_refused: Tuple[str, ...] = ()

#: One client per event loop: an httpx client belongs to the loop it was first used on
_clients: Dict[int, httpx.AsyncClient] = {}


def configure(*, allow_private: bool, extra_refused: Iterable[str]) -> None:
    """
    Take the server's egress settings, the ones its proxy's upstream client is built with.

    Args:
        allow_private: Whether the workspace's connections may reach private addresses.
        extra_refused: The cluster's own ranges, refused as well.
    """
    global _allow_private, _extra_refused
    _allow_private = bool(allow_private)
    _extra_refused = tuple(extra_refused)


def mint_client() -> httpx.AsyncClient:
    """
    The mint's client on the running loop, built on first use.

    Returns:
        A client that checks every address it connects to, through the operator's outbound proxy, trusting
        the operator's CA bundles beside its own roots.
    """
    loop_id = id(asyncio.get_running_loop())
    client: Optional[httpx.AsyncClient] = _clients.get(loop_id)
    if client is None:
        from ai.egress.http_relay import create_upstream_client
        from ai.egress.trust import http_context, operator_roots
        from ai.egress.upstream_proxy import proxy_settings

        roots = operator_roots()
        client = create_upstream_client(
            public_only=True,
            allow_private=_allow_private,
            extra_refused=_extra_refused,
            verify=http_context(roots),
            proxy=proxy_settings(),
            roots=roots,
        )
        _clients[loop_id] = client
    return client


async def aclose() -> None:
    """Close the mint's clients (the server's shutdown)."""
    clients = list(_clients.values())
    _clients.clear()
    for client in clients:
        await client.aclose()
