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
from typing import Any, Dict, Iterable, Optional, Tuple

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


#: The handler's own token flows, one per flow name and event loop, and the loop each belongs to. The egress
#: proxy's flows (``ai.egress.flows.FLOWS``) run on the proxy's own loop and thread, and a flow keeps loop-bound
#: state (each mint's slot holds an ``asyncio.Lock``), so the handler never shares them
_flows: Dict[Tuple[int, str], Any] = {}
_flow_loops: Dict[int, asyncio.AbstractEventLoop] = {}


def handler_flow(flow: Any) -> Any:
    """
    The handler's own instance of a type's token flow, on the running loop: built on first use from the flow's class.

    Args:
        flow: The type's flow, as its credential type names it (the proxy's instance).

    Returns:
        A flow of the same class and name that only the handler uses.
    """
    loop = asyncio.get_running_loop()
    key = (id(loop), flow.name)
    own = _flows.get(key)
    if own is None:
        cls = type(flow)
        try:
            # A flow named per scope set (Google's service-account flows) takes its name; others take none
            own = cls(flow.name)
        except TypeError:
            own = cls()
        _flows[key] = own
        _flow_loops[id(loop)] = loop
    return own


def forget_row(row_id: str) -> None:
    """
    Drop what the handler's flows kept from a keyring row that was deleted or changed (as the proxy's flows do, R320).

    Called from the keyring command's worker thread and the server bus's thread, never from a flow's loop, so each
    forget is handed to the loop its flow belongs to.

    Args:
        row_id: The row's id.
    """
    for (loop_id, _name), flow in list(_flows.items()):
        loop = _flow_loops.get(loop_id)
        if loop is None or loop.is_closed():
            continue
        try:
            loop.call_soon_threadsafe(flow.forget_row, row_id)
        except RuntimeError:
            # The loop is closing: nothing it kept outlives it
            pass


async def aclose() -> None:
    """Close the mint's clients and drop the handler's flows (the server's shutdown)."""
    clients = list(_clients.values())
    _clients.clear()
    _flows.clear()
    _flow_loops.clear()
    for client in clients:
        await client.aclose()
