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
The server's HTTP client to upstream services: public addresses only, through the operator's proxy and roots.

:func:`create_upstream_client` builds the ``httpx.AsyncClient`` the server sends to an upstream service
with. Built ``public_only``, every host is resolved once, checked as the CONNECT listener checks a
destination (:func:`ai.egress.destination.resolve_destination`), and connected to at an address that
passed, so a name cannot be re-pointed between the check and the connection. The one exception: with
``RR_EGRESS_PROXY_RESOLVES`` on, a TLS request through the operator's proxy names the host to the proxy,
which resolves it (and may when local DNS gives no address), so that connection is not pinned to a locally
checked address. A public address is reached
over TLS only; where private addresses are allowed, loopback and the private ranges pass as well (plain
http to those only), and link-local and metadata addresses never do. Each checked address is reached
through the operator's outbound proxy where one is set (:mod:`ai.egress.upstream_proxy`), and an
``https://`` proxy is verified against the operator's CA bundles (:mod:`ai.egress.trust`).

The egress proxy's HTTP relay sends upstream with this client, and so does any server-side caller that
must reach a provider under the same destination rules.
"""

from __future__ import annotations

import asyncio
import contextvars
import ipaddress
import socket
from typing import Any, Iterable, List, Optional

import httpcore
import httpx

from ai.egress.destination import (
    DestinationRefused,
    IPAddress,
    Resolver,
    check_proxy_name,
    is_private,
    resolve_destination,
)
from ai.egress.trust import OperatorRoots
from ai.egress.upstream_proxy import (
    ADDRESS_REFUSALS,
    ProxyTunnelError,
    UpstreamProxy,
    UpstreamProxyError,
    bypasses,
    through_proxy,
    tunnel_httpcore,
    tunnels_by_name,
)

#: The scheme of the request a connection is opened for, set by the public
#: transport around each request and read where the connection is opened.
_SCHEME: contextvars.ContextVar[str] = contextvars.ContextVar('egress_upstream_scheme', default='https')

#: Connect, read (no byte for this long), write and pool-wait limits, in seconds.
DEFAULT_TIMEOUT = httpx.Timeout(connect=10.0, read=300.0, write=300.0, pool=30.0)


def _is_address(host: str) -> bool:
    """Whether a URL's host is an address literal (``10.0.0.5``, ``::1``), which is never tunnelled by name."""
    try:
        ipaddress.ip_address(host.strip('[]'))
    except ValueError:
        return False
    return True


class _PublicBackend(httpcore.AsyncNetworkBackend):
    """
    Opens upstream connections to public addresses only, and to the very address it checked.

    Each name is resolved once, here, and checked as the CONNECT listener
    checks a destination (:func:`resolve_destination`); the connection opens
    to an address that passed, so a name cannot be re-pointed between the
    check and the connection. TLS still names and verifies the URL's host:
    httpcore starts it on the returned stream with that name. The exception:
    with ``RR_EGRESS_PROXY_RESOLVES`` on, a TLS connection through the
    operator's proxy names the host to the proxy, which resolves it, so that
    connection is not pinned to a locally checked address.

    Where private addresses are allowed, loopback and the private ranges pass
    as well, and a request in plain http (which the transport then lets
    through) is connected only when every address the name resolves to is
    one of those: a key never crosses a public network in the clear.
    """

    def __init__(
        self,
        extra_refused: Iterable[str] = (),
        *,
        resolver: Resolver = socket.getaddrinfo,
        inner: Optional[httpcore.AsyncNetworkBackend] = None,
        allow_private: bool = False,
        proxy: Optional[UpstreamProxy] = None,
        roots: Optional[OperatorRoots] = None,
    ) -> None:
        """
        Args:
            extra_refused: The cluster's pod and service ranges, refused as well.
            resolver: ``socket.getaddrinfo`` or a stand-in.
            inner: The backend that opens the connection; httpcore's anyio one by default.
            allow_private: Let loopback and the private ranges through (never
                link-local or a metadata address).
            proxy: The operator's outbound proxy (``upstream_proxy.proxy_settings``):
                a checked address is reached through it; None goes direct.
            roots: The operator's CA bundles, for an ``https://`` proxy.
        """
        self._refused = tuple(extra_refused)
        self._resolver = resolver
        self._inner = inner or httpcore.AnyIOBackend()
        self._allow_private = allow_private
        self._proxy = proxy
        self._roots = roots or OperatorRoots()

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: Optional[float] = None,
        local_address: Optional[str] = None,
        socket_options: Optional[Iterable[Any]] = None,
    ) -> httpcore.AsyncNetworkStream:
        """
        Resolve and check the host, then connect to the first address that answers.

        Args:
            host: The upstream's host, as the URL names it.
            port: The upstream's port.
            timeout: The connect timeout, one clock from this call: it bounds
                the name's resolution (its by-name check included), and each
                address's connect gets what remains of it.
            local_address: The local address to connect from.
            socket_options: Options for the socket.

        Returns:
            The connected stream.

        Raises:
            DestinationRefused: The host does not resolve, an address it
                resolves to is refused, or a plain-http request would reach a
                public address.
            httpcore.ConnectTimeout: The host did not resolve within the timeout,
                or the last address tried did not answer within what remained.
            httpcore.ConnectError: No address answered.
        """
        # Step 0: where only the operator's proxy resolves public names, its
        # opt-in sends a TLS connection's CONNECT by name (the proxy then
        # decides where the key goes). What this server can tell it still refuses (check_proxy_name: a metadata name,
        # a name never public, one resolving here to a refused address), and a
        # name resolving here meets NO_PROXY's address entries; cleartext is
        # still resolved here, private only. One clock for the whole connect,
        # from here, and one lookup: a name the check resolved here that does
        # not go by name (NO_PROXY names an address of it) is connected to at
        # the addresses it checked, never resolved again
        proxy = self._proxy
        loop = asyncio.get_running_loop()
        started = loop.time()
        checked: Optional[List[IPAddress]] = None

        def left() -> Optional[float]:
            return None if timeout is None else max(timeout - (loop.time() - started), 0.0)

        if (
            proxy is not None
            and proxy.by_name
            and _SCHEME.get() not in ('http', 'ws')
            and not _is_address(host)
            and not bypasses(proxy, host, port)
        ):
            try:
                host, checked = await asyncio.wait_for(
                    loop.run_in_executor(
                        None,
                        lambda: check_proxy_name(
                            host,
                            port,
                            extra_refused=self._refused,
                            resolver=self._resolver,
                            allow_private=self._allow_private,
                        ),
                    ),
                    timeout,
                )
            except asyncio.TimeoutError:
                raise httpcore.ConnectTimeout(f'{host} did not resolve within the connect timeout') from None
            if tunnels_by_name(proxy, host, port, checked):
                try:
                    through_proxy(proxy, host, port, None)
                except UpstreamProxyError as error:
                    raise ProxyTunnelError(str(error)) from None
                return await tunnel_httpcore(proxy, self._inner, host, port, left(), self._roots, socket_options)

        # Step 1: resolve and check, on the proxy's worker pool (resolution
        # blocks), unless Step 0's check already did (the same check, on the
        # same resolver). The connect timeout bounds the lookup as well:
        # httpcore sets no deadline of its own around this call, so a stalled
        # resolver would otherwise hold the request past it
        if checked:
            addresses = list(checked)
        else:
            try:
                addresses = await asyncio.wait_for(
                    loop.run_in_executor(
                        None,
                        lambda: resolve_destination(
                            host,
                            port,
                            extra_refused=self._refused,
                            resolver=self._resolver,
                            allow_private=self._allow_private,
                        ),
                    ),
                    left(),
                )
            except asyncio.TimeoutError:
                raise httpcore.ConnectTimeout(f'{host} did not resolve within the connect timeout') from None
        remaining = left()

        # Step 2: plain http only to a private address, never across a public network
        if _SCHEME.get() in ('http', 'ws') and not all(is_private(address) for address in addresses):
            raise DestinationRefused(
                f'The proxy sends a key to a public address over TLS only, not to http://{host}',
                'the proxy sends a key to a public address over TLS only, not over plain http',
                'plain_http_public',
            )

        # Step 3: connect to a checked address, never to the name again: direct,
        # or through the operator's proxy with CONNECT to that very address
        # Each address gets what is left of the one connect timeout, not the whole of it
        # again: n dead addresses take the timeout, never n times it, as httpcore's own
        # backend bounds every address of a name within one timeout
        failure: Optional[Exception] = None
        for address in addresses:
            if timeout is not None:
                remaining = timeout - (loop.time() - started)
                if remaining <= 0:
                    raise failure or httpcore.ConnectTimeout(f'{host} could not be reached within the connect timeout')
            try:
                tunnelled = through_proxy(proxy, host, port, address)
            except UpstreamProxyError as error:
                raise ProxyTunnelError(str(error)) from None
            try:
                if tunnelled:
                    return await tunnel_httpcore(
                        proxy, self._inner, str(address), port, remaining, self._roots, socket_options
                    )
                return await self._inner.connect_tcp(
                    str(address), port, timeout=remaining, local_address=local_address, socket_options=socket_options
                )
            except (httpcore.ConnectError, httpcore.ConnectTimeout) as error:
                # A tunnel through the operator's proxy that fails for any reason
                # but a refusal about this address (ADDRESS_REFUSALS) ends the
                # attempt, as in the gRPC and CONNECT lanes: the proxy refusing
                # for its own reasons (407, 403), failing with no status (its TLS
                # not verifying) or not answering in time (ProxyTunnelTimeout).
                # A later address could otherwise be one that goes direct (a
                # private one), round the proxy. A direct connection's own
                # error still tries the next address
                if tunnelled and not (isinstance(error, ProxyTunnelError) and error.status in ADDRESS_REFUSALS):
                    raise
                failure = error
        raise failure or httpcore.ConnectError(f'{host} has no address to connect to')

    async def connect_unix_socket(
        self, path: str, timeout: Optional[float] = None, socket_options: Optional[Iterable[Any]] = None
    ) -> httpcore.AsyncNetworkStream:
        """
        Refused: an upstream is reached over TCP only.

        Raises:
            DestinationRefused: Always.
        """
        raise DestinationRefused(
            'The proxy reaches an upstream over TCP only', 'the proxy reaches an upstream over TCP only', 'not_tcp'
        )

    async def sleep(self, seconds: float) -> None:
        """Wait between connection retries, as the inner backend waits."""
        await self._inner.sleep(seconds)


class _PublicTransport(httpx.AsyncHTTPTransport):
    """The upstream transport when only public addresses may be reached (or private ones, where allowed), and a public one only over TLS."""

    def __init__(
        self,
        *,
        http2: bool,
        verify: object,
        limits: httpx.Limits,
        extra_refused: Iterable[str],
        allow_private: bool = False,
        proxy: Optional[UpstreamProxy] = None,
        roots: Optional[OperatorRoots] = None,
    ) -> None:
        """
        Args:
            http2: Use HTTP/2 where the provider offers it.
            verify: TLS verification: True, or an ``ssl.SSLContext``.
            limits: The pool's limits.
            extra_refused: The cluster's pod and service ranges, refused as well.
            allow_private: Let loopback and the private ranges through, plain
                http included; never link-local or a metadata address.
            proxy: The operator's outbound proxy, or None.
            roots: The operator's CA bundles, for an ``https://`` proxy.
        """
        super().__init__(verify=verify, http2=http2, limits=limits, trust_env=False)
        self._allow_private = allow_private
        # httpx's transport takes no network backend: its pool is built again,
        # with the same settings and the checking backend
        self._pool = httpcore.AsyncConnectionPool(
            ssl_context=httpx.create_ssl_context(verify=verify, trust_env=False),
            max_connections=limits.max_connections,
            max_keepalive_connections=limits.max_keepalive_connections,
            keepalive_expiry=limits.keepalive_expiry,
            http1=True,
            http2=http2,
            network_backend=_PublicBackend(extra_refused, allow_private=allow_private, proxy=proxy, roots=roots),
        )

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        """
        Send a request over TLS; plain http would carry the real key in the clear.

        Where private addresses are allowed, plain http goes on to the backend,
        which connects it only to a private address.

        Raises:
            DestinationRefused: The URL is not https (or wss), and private addresses are not allowed.
        """
        scheme = request.url.scheme
        if scheme not in ('https', 'wss') and not self._allow_private:
            raise DestinationRefused(
                f'The proxy sends a key over TLS only, not to {scheme}://{request.url.host}',
                f'the proxy sends a key over TLS only, not over {scheme}',
                'plain_http',
            )
        # The backend opens this request's connection in this task: it reads the scheme here
        token = _SCHEME.set(scheme)
        try:
            return await super().handle_async_request(request)
        finally:
            _SCHEME.reset(token)


def create_upstream_client(
    *,
    http2: bool = True,
    verify: object = True,
    public_only: bool = False,
    extra_refused: Iterable[str] = (),
    allow_private: bool = False,
    proxy: Optional[UpstreamProxy] = None,
    roots: Optional[OperatorRoots] = None,
) -> httpx.AsyncClient:
    """
    The client the relay sends upstream with, one per proxy.

    Args:
        http2: Use HTTP/2 where the provider offers it (needs the ``h2`` package).
        verify: TLS verification: True, or an ``ssl.SSLContext`` shared by the process.
        public_only: Check every upstream address: the server's service turns
            it on, since a connection may name its own origin and the proxy
            can reach the metadata address and its own network. Each host is
            resolved once, checked as the CONNECT listener checks one, and
            connected to at an address that passed; a refusal reaches the
            engine as ``403 destination_refused``. Public addresses only,
            over TLS, unless ``allow_private``. With ``RR_EGRESS_PROXY_RESOLVES``
            on, a TLS request through the operator's proxy names the host to
            the proxy, which resolves it: that connection is not pinned to a
            locally checked address.
        extra_refused: With ``public_only``, the cluster's pod and service
            ranges, refused as well.
        allow_private: With ``public_only``, let loopback and the private
            ranges through too, in plain http as well (a local model server,
            a Qdrant on the LAN): where the workspace's doors allow its
            connections its own network. Link-local and metadata addresses
            are refused all the same, and plain http to a public address.
        proxy: With ``public_only``, the operator's outbound proxy
            (``upstream_proxy.proxy_settings``): each checked address is
            reached through it with CONNECT; None goes direct.
        roots: With ``proxy``, the operator's CA bundles, for an ``https://`` proxy.

    Returns:
        The client.
    """
    try:
        import h2  # noqa: F401
    except ImportError:
        http2 = False
    limits = httpx.Limits(max_connections=None, max_keepalive_connections=200, keepalive_expiry=60.0)
    transport = (
        _PublicTransport(
            http2=http2,
            verify=verify,
            limits=limits,
            extra_refused=extra_refused,
            allow_private=allow_private,
            proxy=proxy,
            roots=roots,
        )
        if public_only
        else None
    )
    return httpx.AsyncClient(
        http2=http2,
        verify=verify,
        follow_redirects=False,
        timeout=DEFAULT_TIMEOUT,
        limits=limits,
        trust_env=False,
        transport=transport,
    )
