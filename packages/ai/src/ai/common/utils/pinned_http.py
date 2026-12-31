# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
# =============================================================================

"""DNS-pinned HTTP for public-Internet-only clients (SSRF guard without a rebinding gap).

``validate_public_url`` resolves a host and checks the addresses, but a client
that then hands the URL to ``requests`` resolves it *again* at connect time;
a hostile DNS server can answer the second lookup with a private address.
This module closes that gap:

* :func:`resolve_public_addresses` resolves once and returns the validated
  ``(family, socktype, proto, sockaddr)`` tuples (or raises ``ValueError``);
* :func:`pinned_session` returns a ``requests.Session`` whose connections go
  only to those addresses, while Host / SNI / certificate checks still use
  the URL's hostname. Proxies and environment settings are disabled.

Resolve and open a new pinned session for every hop (including each
redirect target). ``tool_http_request`` and ``scraper_beautifulsoup`` both
send their requests through this module, so the address rules and the
pinned transport exist once.

No engine imports: safe to load standalone in node unit tests.
"""

from __future__ import annotations

import ipaddress
import socket
import ssl
import sys
import threading
import time
from contextlib import contextmanager
from typing import Any, Callable, Iterator, Optional, Tuple
from urllib.parse import urlsplit

import requests
import urllib3
from requests.adapters import HTTPAdapter
from requests.exceptions import ProxyError
from requests.utils import select_proxy
from urllib3.connection import HTTPConnection, HTTPSConnection
from urllib3.connectionpool import HTTPConnectionPool, HTTPSConnectionPool
from urllib3.exceptions import ConnectTimeoutError, NewConnectionError
from urllib3.poolmanager import SSL_KEYWORDS

ResolvedAddress = Tuple[int, int, int, tuple]

_NAT64_WELL_KNOWN_NETWORK = ipaddress.IPv6Network('64:ff9b::/96')
_NAT64_LOCAL_USE_NETWORK = ipaddress.IPv6Network('64:ff9b:1::/48')
_IPV4_COMPATIBLE_NETWORK = ipaddress.IPv6Network('::/96')
_MINIMUM_SAFE_IPADDRESS_PATCH = {
    (3, 10): 15,
    (3, 11): 10,
    (3, 12): 4,
}


class HostResolutionError(ValueError):
    """The URL's host did not resolve to usable addresses (DNS failure, empty or invalid answer).

    A ``ValueError`` like every other rejection here; a caller that reports
    transport failures differently from policy rejections catches this first.
    """


def has_safe_ipaddress_runtime(version_info: tuple) -> bool:
    """Whether this CPython has the patched special-address tables ``is_public_address`` relies on.

    Args:
        version_info: A ``sys.version_info``-like tuple.

    Returns:
        False for 3.x below 3.10, and for 3.10-3.12 patch levels before the
        ``ipaddress`` classification fixes.
    """
    major, minor, patch = version_info[:3]
    if major != 3 or minor < 10:
        return False
    minimum_patch = _MINIMUM_SAFE_IPADDRESS_PATCH.get((major, minor))
    return minimum_patch is None or patch >= minimum_patch


def _check_runtime() -> None:
    """Fail closed when the installed stack lacks the hooks or fixes pinning relies on."""
    if not all(
        hasattr(HTTPAdapter, method)
        for method in ('get_connection_with_tls_context', 'build_connection_pool_key_attributes')
    ):
        raise RuntimeError('DNS-pinned HTTP requires requests>=2.32.3')
    if not (
        HTTPConnectionPool.ConnectionCls is HTTPConnection
        and HTTPSConnectionPool.ConnectionCls is HTTPSConnection
        and hasattr(HTTPConnection, '_new_conn')
        and hasattr(HTTPSConnection, '_new_conn')
    ):
        raise RuntimeError('DNS-pinned HTTP requires the supported urllib3 connection hooks')
    if not has_safe_ipaddress_runtime(sys.version_info):
        raise RuntimeError(
            'DNS-pinned HTTP requires a Python security patch level with corrected IP address classification: '
            'Python >=3.10.15, >=3.11.10, >=3.12.4, or >=3.13'
        )


def is_public_address(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Return whether an address is safe for an Internet-only HTTP client.

    Besides ``is_global``, IPv6 forms that embed an IPv4 address (mapped,
    6to4, Teredo, NAT64) must embed a public one.
    """
    if not address.is_global or address.is_multicast:
        return False
    if isinstance(address, ipaddress.IPv4Address):
        return True
    if address.is_site_local or address in _IPV4_COMPATIBLE_NETWORK or address in _NAT64_LOCAL_USE_NETWORK:
        return False

    embedded = []
    if address.ipv4_mapped is not None:
        embedded.append(address.ipv4_mapped)
    if address.sixtofour is not None:
        embedded.append(address.sixtofour)
    if address.teredo is not None:
        embedded.extend(address.teredo)
    if address in _NAT64_WELL_KNOWN_NETWORK:
        embedded.append(ipaddress.IPv4Address(address.packed[-4:]))
    return all(item.is_global and not item.is_multicast for item in embedded)


def resolve_addresses(
    url: str,
    *,
    is_allowed: Callable[[ipaddress.IPv4Address | ipaddress.IPv6Address], bool] = is_public_address,
) -> Tuple[ResolvedAddress, ...]:
    """Resolve ``url``'s host once; every address must pass ``is_allowed``.

    Raises ``ValueError`` for a malformed URL, userinfo in the URL, or any
    disallowed address, and :class:`HostResolutionError` (a ``ValueError``)
    when the host does not resolve to usable addresses.
    """
    parsed = urlsplit(url)
    scheme = parsed.scheme.lower()
    if scheme not in ('http', 'https'):
        raise ValueError('URL scheme must be http or https')
    if not parsed.hostname:
        raise ValueError('URL must include a hostname')
    if parsed.username is not None:
        raise ValueError('URL must not include userinfo')
    try:
        port = parsed.port
    except ValueError:
        raise ValueError(f'URL port is invalid for host {parsed.hostname}') from None
    if port == 0:
        raise ValueError(f'URL port is invalid for host {parsed.hostname}')
    port = port or (443 if scheme == 'https' else 80)

    try:
        resolved = socket.getaddrinfo(
            parsed.hostname, port, family=socket.AF_UNSPEC, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP
        )
    except socket.gaierror as e:
        raise HostResolutionError(f'Unresolved URL host: {parsed.hostname}') from e
    if not resolved:
        raise HostResolutionError(f'Unresolved URL host: {parsed.hostname}')

    validated = []
    for family, socktype, proto, _canonname, sockaddr in resolved:
        try:
            address = ipaddress.ip_address(sockaddr[0].split('%', 1)[0])
        except ValueError:
            raise HostResolutionError(f'URL host {parsed.hostname!r} resolved to an invalid address') from None
        if not is_allowed(address):
            raise ValueError(f'Blocked non-public URL host: {parsed.hostname}')
        validated.append((family, socktype, proto, sockaddr))
    return tuple(validated)


def resolve_public_addresses(url: str) -> Tuple[ResolvedAddress, ...]:
    """Resolve ``url``'s host once, rejecting any non-public address (see :func:`resolve_addresses`)."""
    return resolve_addresses(url)


class _PinnedConnectionMixin:
    """Open a socket only to addresses that passed validation."""

    validated_addresses: Tuple[ResolvedAddress, ...]

    def __init__(
        self,
        *args,
        validated_addresses: Tuple[ResolvedAddress, ...],
        on_socket: Optional[Callable[['_PinnedConnectionMixin', socket.socket], bool]] = None,
        on_connected: Optional[Callable[['_PinnedConnectionMixin', socket.socket], bool]] = None,
        on_connect_end: Optional[Callable[['_PinnedConnectionMixin'], None]] = None,
        **kwargs,
    ):
        self.validated_addresses = validated_addresses
        # Called with each new socket before it connects; True means the
        # session was aborted and the socket must not be used.
        self.on_socket = on_socket
        # Called with the socket once it has connected, before TLS wraps it;
        # True means the session was aborted while it connected. Otherwise the
        # session keeps its own handle on the socket until ``on_connect_end``
        # (see PinnedAddressAdapter.abort).
        self.on_connected = on_connected
        # Called when ``connect`` returns or fails.
        self.on_connect_end = on_connect_end
        # The socket ``connect`` ended with (the SSLSocket for HTTPS). Kept
        # because http.client drops ``self.sock`` on a ``Connection: close``
        # response while the response still reads through it.
        self.pinned_live_sock: Optional[socket.socket] = None
        super().__init__(*args, **kwargs)

    def connect(self):
        try:
            super().connect()
            self.pinned_live_sock = self.sock
        finally:
            # The TLS wrap no longer holds the socket's descriptor out of
            # reach: ``self.sock`` is the live object, or connecting failed.
            if self.on_connect_end is not None:
                self.on_connect_end(self)

    def _new_conn(self):
        last_error: Optional[OSError] = None
        # The connect timeout is one budget for the whole address list, not a
        # fresh interval per address (a host with many dead addresses would
        # otherwise multiply it).
        timeout = self.timeout if isinstance(self.timeout, (int, float)) else None
        deadline = time.monotonic() + timeout if timeout is not None else None
        for family, socktype, proto, sockaddr in self.validated_addresses:
            sock = None
            try:
                if deadline is not None:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        last_error = socket.timeout('connect budget exhausted')
                        break
                sock = socket.socket(family, socktype, proto)
                if self.on_socket is not None and self.on_socket(self, sock):
                    sock.close()
                    raise NewConnectionError(self, 'The request was aborted before it connected')
                for option in self.socket_options or ():
                    sock.setsockopt(*option)
                if deadline is not None:
                    sock.settimeout(remaining)
                elif self.timeout is not None:
                    sock.settimeout(self.timeout)
                if self.source_address:
                    sock.bind(self.source_address)
                sock.connect(sockaddr)
                if self.on_connected is not None and self.on_connected(self, sock):
                    sock.close()
                    raise NewConnectionError(self, 'The request was aborted while it connected')
                sys.audit('http.client.connect', self, self.host, self.port)
                return sock
            except OSError as error:
                last_error = error
                if sock is not None:
                    sock.close()

        if isinstance(last_error, socket.timeout):
            raise ConnectTimeoutError(
                self, f'Connection to {self.host} timed out. (connect timeout={self.timeout})'
            ) from last_error
        raise NewConnectionError(self, f'Failed to connect to a validated address: {last_error}') from last_error


class _PinnedHTTPConnection(_PinnedConnectionMixin, HTTPConnection):
    pass


class _PinnedHTTPSConnection(_PinnedConnectionMixin, HTTPSConnection):
    pass


class _PinnedHTTPConnectionPool(HTTPConnectionPool):
    ConnectionCls = _PinnedHTTPConnection


class _PinnedHTTPSConnectionPool(HTTPSConnectionPool):
    ConnectionCls = _PinnedHTTPSConnection


class PinnedAddressAdapter(HTTPAdapter):
    """Use the URL's hostname for HTTP/TLS while connecting only to validated addresses."""

    def __init__(self, validated_addresses: Tuple[ResolvedAddress, ...], ssl_context: Optional[ssl.SSLContext] = None):
        """Connect only to ``validated_addresses``; verify TLS with ``ssl_context`` when given, else as requests does."""
        self.validated_addresses = validated_addresses
        self.ssl_context = ssl_context
        self._pinned_pools = []
        # (connection, raw socket) for every socket opened.
        self._connections: list = []
        # connection -> this adapter's own duplicate of its connected socket,
        # held until the connection's ``connect`` returns or fails.
        self._handles: dict = {}
        # Guards ``_aborted``, ``_connections`` and ``_handles``; a handle is
        # used and released only under it.
        self._connections_lock = threading.Lock()
        self._aborted = False
        super().__init__()

    def abort(self) -> None:
        """End every connection this adapter opened, now and from here on.

        Called from another thread to end a request that is blocked in the
        TLS handshake, on response headers or on the body: the blocked read
        returns and the request fails. A per-socket timeout cannot do this,
        because each byte that arrives restarts it. A connection opened after
        ``abort()`` is refused before it connects, and one that was connecting
        is refused once its connect returns.
        """
        with self._connections_lock:
            self._aborted = True
            for connection, raw in self._connections:
                _abort_connection(connection, raw, self._handles.get(connection))

    def _track_socket(self, connection: _PinnedConnectionMixin, sock: socket.socket) -> bool:
        """Record a new socket; returns True when the adapter was already aborted."""
        with self._connections_lock:
            if self._aborted:
                return True
            self._connections.append((connection, sock))
            return False

    def _hold_handle(self, connection: _PinnedConnectionMixin, sock: socket.socket) -> bool:
        """Re-check the abort once ``sock`` has connected; returns True when the adapter was aborted meanwhile.

        Otherwise keeps a duplicate of ``sock`` for ``connection`` until
        :meth:`_release_handle`: the TLS wrap is about to take the socket's
        descriptor out of reach, and the duplicate still shuts it down.
        """
        with self._connections_lock:
            if self._aborted:
                return True
            self._handles[connection] = sock.dup()
            return False

    def _release_handle(self, connection: _PinnedConnectionMixin) -> None:
        """Close the handle :meth:`_hold_handle` kept for ``connection``, whose ``connect`` has ended."""
        with self._connections_lock:
            handle = self._handles.pop(connection, None)
            if handle is not None:
                handle.close()

    def get_connection_with_tls_context(self, request, verify, proxies=None, cert=None):
        if select_proxy(request.url, proxies):
            raise ProxyError('Proxies are not supported by DNS-pinned HTTP')

        host_params, pool_kwargs = self.build_connection_pool_key_attributes(request, verify, cert)
        scheme = host_params.pop('scheme')
        if scheme != 'https':
            # Requests passes TLS-only pool options even for HTTP; urllib3's
            # PoolManager strips them, and this adapter builds pools directly.
            for keyword in SSL_KEYWORDS:
                pool_kwargs.pop(keyword, None)
        elif self.ssl_context is not None:
            # The caller's own context; the request's verify (a CA file) is loaded into it as well, as urllib3 does
            pool_kwargs['ssl_context'] = self.ssl_context
        pool_class = _PinnedHTTPSConnectionPool if scheme == 'https' else _PinnedHTTPConnectionPool
        pool = pool_class(
            **host_params,
            **pool_kwargs,
            maxsize=1,
            block=True,
            validated_addresses=self.validated_addresses,
            on_socket=self._track_socket,
            on_connected=self._hold_handle,
            on_connect_end=self._release_handle,
        )
        self._pinned_pools.append(pool)
        return pool

    def close(self):
        for pool in self._pinned_pools:
            pool.close()
        self._pinned_pools.clear()
        super().close()


def _shutdown(sock: socket.socket) -> None:
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass  # not connected yet, or already closed


def _abort_connection(connection: _PinnedConnectionMixin, raw: socket.socket, handle: Optional[socket.socket]) -> None:
    """Shut down the live socket of one connection, whichever object holds it now.

    Called with the adapter's lock held. TLS wrapping detaches the raw socket
    and moves its descriptor into a new ``SSLSocket`` that nothing can reach
    until the handshake ends, so:

    * from the moment the socket connects until ``connect`` returns or fails,
      ``handle`` is the adapter's own duplicate of it. Shutting it down ends
      the connection whichever object holds the original descriptor (the raw
      socket, the wrap, or no one after a failed handshake closed it), and it
      can never name a socket that another owner opened since;
    * after that, the live ``SSLSocket`` is ``connection.sock``, or
      ``pinned_live_sock`` once http.client has dropped ``sock`` for a
      ``Connection: close`` response it is still reading;
    * before the socket connects, the raw socket is live, and nothing wraps
      it until the adapter holds a handle.

    A closed object reports ``fileno() == -1`` and is skipped.
    """
    if handle is not None:
        _shutdown(handle)
        return
    for candidate in (getattr(connection, 'sock', None), connection.pinned_live_sock, raw):
        if candidate is not None and candidate.fileno() != -1:
            _shutdown(candidate)
            return


class PinnedSession(requests.Session):
    """A ``requests.Session`` over one :class:`PinnedAddressAdapter`, with :meth:`abort`."""

    def __init__(self, adapter: PinnedAddressAdapter):
        super().__init__()
        self.trust_env = False
        # certifi's roots with the operator's CA (RR_OUTBOUND_CA_FILE) beside them; no CA variable is read.
        # Deferred and absolute: this module is also loaded on its own, outside its package
        from ai.common.utils.outbound import requests_kwargs

        self.verify = requests_kwargs().get('verify', True)
        self._pinned_adapter = adapter
        self.mount('http://', adapter)
        self.mount('https://', adapter)

    def abort(self) -> None:
        """End any request in flight on this session (safe to call from another thread)."""
        self._pinned_adapter.abort()

    def get_redirect_target(self, resp):
        """Never follow, or prepare, a redirect here.

        Even with ``allow_redirects=False``, ``Session.send`` prepares
        ``Response.next`` through ``resolve_redirects``, which reads the whole
        redirect body into memory first, past any cap the caller applies to a
        streamed body. Callers that follow redirects do it themselves, after
        validating the target.
        """
        return None


def pinned_session(
    addresses: Tuple[ResolvedAddress, ...], ssl_context: Optional[ssl.SSLContext] = None
) -> PinnedSession:
    """A session that connects only to ``addresses`` (from :func:`resolve_public_addresses`).

    Environment proxies, ``.netrc`` credentials and CA variables are ignored;
    the operator's CA (``RR_OUTBOUND_CA_FILE``) is trusted beside certifi's roots. Use one
    session per validated URL and close it after the response is read.
    ``session.abort()`` from another thread ends a request in flight, so a
    caller can enforce a deadline that a per-read socket timeout cannot.

    ``ssl_context`` is the context every https connection verifies with, for a caller pinned to a connection's own
    CA (``ai.common.ssl.pinned_context``): urllib3 otherwise builds one from the process's class, which after the
    switch to the OS trust store trusts the machine's roots beside any CA file a request names. None verifies as
    requests does.
    """
    _check_runtime()
    if not addresses:
        raise ValueError('pinned_session needs at least one validated address')
    return PinnedSession(PinnedAddressAdapter(addresses, ssl_context))


@contextmanager
def abort_after(session: PinnedSession, seconds: float, *, process: Any) -> Iterator[threading.Event]:
    """Call ``session.abort()`` once ``seconds`` have passed inside the block; yields the event set when it fired.

    A socket timeout restarts with every byte, so a server that sends its body a byte at a time holds a read open
    far past it. ``process`` (the node's ``self.process``) starts the timer thread; leaving the block cancels it.
    """
    timed_out = threading.Event()
    cancelled = threading.Event()

    def fire() -> None:
        if not cancelled.wait(seconds):
            timed_out.set()
            session.abort()

    process.thread(fire, daemon=True)
    try:
        yield timed_out
    finally:
        cancelled.set()


def read_capped(resp: requests.Response, max_bytes: int) -> Tuple[bytes, bool]:
    """Read a streamed body up to ``max_bytes``, then close the response; returns the bytes and whether more was left.

    The read stops one byte past the cap, so a larger body is never held whole.
    """
    body = bytearray()
    try:
        # Each read asks for at most the room left plus one byte: a server that stalls past the cap is not waited on
        while len(body) <= max_bytes:
            chunk = _read_raw(resp, min(64 * 1024, max_bytes + 1 - len(body)))
            if not chunk:
                break
            body += chunk
    finally:
        resp.close()
    return bytes(body[:max_bytes]), len(body) > max_bytes


def _read_raw(resp: requests.Response, amt: int) -> bytes:
    """Read up to ``amt`` decoded bytes, raising what ``iter_content`` raises for the same failure."""
    if not hasattr(resp.raw, 'stream'):
        return resp.raw.read(amt)
    try:
        return resp.raw.read(amt, decode_content=True)
    except urllib3.exceptions.ProtocolError as error:
        raise requests.exceptions.ChunkedEncodingError(error)
    except urllib3.exceptions.DecodeError as error:
        raise requests.exceptions.ContentDecodingError(error)
    except urllib3.exceptions.ReadTimeoutError as error:
        raise requests.ConnectionError(error)
    except urllib3.exceptions.SSLError as error:
        raise requests.exceptions.SSLError(error)
